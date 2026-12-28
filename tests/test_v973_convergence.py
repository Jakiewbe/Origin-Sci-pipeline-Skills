"""
v9.7.3 Convergence Regression Suite (Data/Session Boundaries, Single-Source Layout & Export, Safe Subtraction).

Covers:
1. `resolve_sync_layout_object_mapping`: strict 1-to-1 bijection closing Astra's partial-overlap collision bug
   (`[Panel_A, Panel_B]` -> `[Panel_B, Panel_C]`), duplicate-name refusal, zero-overlap positional match,
   explicit `--panel-map` validation & collision rejection, and tag partial-overlap rejection.
2. `sync_compose_layout`: delivery-dir lock + target SHA-256 fingerprint TOCTOU guard (`ERR_SYNC_LAYOUT_TARGET_MODIFIED`),
   and explicit post-commit export failure distinction (`opju_committed=True`, `export_failed=True`, `ERR_SYNC_LAYOUT_EXPORT_FAILED`).
3. `_parse_sync_panel_map_arg`: JSON & `Tgt=Ref` CLI parsing, rejecting exact/case-insensitive duplicate keys & non-string values.
4. `expand_visual_top_headroom_bounds` SSOT in `layout_solver` consumed identically by `origin_renderer` & `plotter`:
   normal Y, data-ordered inverted Y (`invert=True`), already-inverted Matplotlib `ylim`, log10 no-op,
   and `origin_renderer._resolve_panel_axis_bounds` inverted-Y `y_headroom_pct` + `interior_top` legend headroom!
5. `_evaluate_and_run_compose_emf_free_backend`: single-source backend policy & `layout_backend_reason` across
   first-compose, post-GUI `export_compose_opju`, and PPT LayoutPage export.
6. `_apply_visual_patch` single-source delegation to `validator.apply_extended_visual_patch` (no dead fallback).
7. Post-session `uff_hygiene_guard` telemetry (reset on new `capture_before`, surfaced on `origin_compat` & delivery report)
   + `preview_fidelity: "approximate_offline"` on offline preview runs.
8. Live OriginPro 2024 golden gate: inverted-Y + dual-Y + compose + `sync-layout --panel-map` + zero UFF drift.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chart_grammar as cg
import layout_solver as ls
import origin_builder as ob
import origin_compat as oc
import origin_native_ops as ono
import origin_renderer as ornd
import plotter as plt_off
import run_pipeline as rp
import validator as val_mod


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class TestV973ConvergenceUnit(unittest.TestCase):
    def test_01_sync_layout_strict_1to1_blocks_partial_name_collision(self):
        ref = [
            {"name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]},
            {"name": "Panel_B", "rect_lu": [3200, 100, 3000, 2000]},
        ]
        # 1a. Exact Astra counterexample: [Panel_A, Panel_B] -> [Panel_B, Panel_C] MUST NOT map both to Panel_B!
        tgt_partial = [
            {"name": "Panel_B", "rect_lu": [0, 0, 100, 100]},
            {"name": "Panel_C", "rect_lu": [0, 0, 100, 100]},
        ]
        with self.assertRaisesRegex(ValueError, "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING"):
            ono.resolve_sync_layout_object_mapping(ref, tgt_partial, kind="panel")

        # 1b. Explicit 1-to-1 panel_map resolves partial overlap cleanly
        mode, pairs = ono.resolve_sync_layout_object_mapping(
            ref, tgt_partial, kind="panel", explicit_map={"Panel_B": "Panel_B", "Panel_C": "Panel_A"}
        )
        self.assertEqual(mode, "explicit")
        self.assertEqual([(t["name"], r["name"]) for t, r in pairs], [("Panel_B", "Panel_B"), ("Panel_C", "Panel_A")])

        # 1c. Explicit map collision (two targets -> same ref) MUST be rejected
        with self.assertRaisesRegex(ValueError, "ERR_SYNC_LAYOUT_PANEL_MAP_INVALID"):
            ono.resolve_sync_layout_object_mapping(
                ref, tgt_partial, kind="panel", explicit_map={"Panel_B": "Panel_B", "Panel_C": "Panel_B"}
            )

        # 1d. Explicit map missing a target panel MUST be rejected
        with self.assertRaisesRegex(ValueError, "ERR_SYNC_LAYOUT_PANEL_MAP_INVALID"):
            ono.resolve_sync_layout_object_mapping(ref, tgt_partial, kind="panel", explicit_map={"Panel_B": "Panel_B"})

        # 1e. Full name match -> by_name (case-insensitive)
        tgt_same = [{"name": "panel_b", "rect_lu": [0, 0, 1, 1]}, {"name": "panel_a", "rect_lu": [0, 0, 1, 1]}]
        mode_n, pairs_n = ono.resolve_sync_layout_object_mapping(ref, tgt_same, kind="panel")
        self.assertEqual(mode_n, "by_name")
        self.assertEqual([(t["name"], r["name"]) for t, r in pairs_n], [("panel_b", "Panel_B"), ("panel_a", "Panel_A")])

        # 1f. Zero name overlap + equal counts -> by_position
        tgt_diff = [{"name": "Fig2_Left", "rect_lu": [0, 0, 1, 1]}, {"name": "Fig2_Right", "rect_lu": [0, 0, 1, 1]}]
        mode_p, pairs_p = ono.resolve_sync_layout_object_mapping(ref, tgt_diff, kind="panel")
        self.assertEqual(mode_p, "by_position")
        self.assertEqual([(t["name"], r["name"]) for t, r in pairs_p], [("Fig2_Left", "Panel_A"), ("Fig2_Right", "Panel_B")])

        # 1g. Duplicate names on either side -> refused
        ref_dup = [{"name": "Panel_A"}, {"name": "panel_a"}]
        with self.assertRaisesRegex(ValueError, "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING"):
            ono.resolve_sync_layout_object_mapping(ref_dup, tgt_diff, kind="panel")

        # 1h. Partial tag overlap also refused (never stack two tags onto same slot)
        ref_tags = [{"name": "Tag_a"}, {"name": "Tag_b"}]
        tgt_tags = [{"name": "Tag_b"}, {"name": "Tag_c"}]
        with self.assertRaisesRegex(ValueError, "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING"):
            ono.resolve_sync_layout_object_mapping(ref_tags, tgt_tags, kind="tag")

    def test_02_parse_sync_panel_map_cli_arg_strict(self):
        self.assertIsNone(rp._parse_sync_panel_map_arg(None))
        self.assertIsNone(rp._parse_sync_panel_map_arg("   "))
        self.assertEqual(
            rp._parse_sync_panel_map_arg('{"Panel_B": "Panel_B", "Panel_C": "Panel_A"}'),
            {"Panel_B": "Panel_B", "Panel_C": "Panel_A"},
        )
        self.assertEqual(
            rp._parse_sync_panel_map_arg("Panel_B=Panel_B, Panel_C=Panel_A"),
            {"Panel_B": "Panel_B", "Panel_C": "Panel_A"},
        )
        for bad in (
            '{"Panel_B": "Panel_B", "Panel_B": "Panel_A"}',  # exact duplicate JSON key
            '{"Panel_B": "Panel_B", "panel_b": "Panel_A"}',  # case-insensitive dup JSON key
            '{"Panel_B": 123}',  # non-string value
            '{"Panel_B": null}',  # null value
            "{}",  # empty object
            "Panel_B=Panel_B,panel_b=Panel_A",  # dup kv
            "Panel_B",  # missing '='
            "Panel_B=",  # empty rhs
        ):
            with self.assertRaisesRegex(ValueError, "ERR_SYNC_LAYOUT_PANEL_MAP_INVALID", msg=f"Must reject {bad!r}"):
                rp._parse_sync_panel_map_arg(bad)

    def test_03_sync_compose_layout_toctou_lock_and_post_commit_export_failure(self):
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_sync_") as td:
            base = Path(td)
            ref_p = base / "ref.opju"
            tgt_p = base / "tgt.opju"
            ref_p.write_bytes(b"REF_OPJU_V1")
            tgt_p.write_bytes(b"TGT_OPJU_V1")

            fake_snap = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Tag_a", "rect_lu": [120, 120, 200, 150], "size_pt": 10.0},
                ],
            }

            class _FakeOp:
                def new(self):
                    pass

                def lt_exec(self, _cmd):
                    pass

            @contextlib.contextmanager
            def _fake_sess(s_state):
                s_state["entered"] = True
                yield _FakeOp()

            # 3a. Concurrent modification of target during COM session MUST abort with ERR_SYNC_LAYOUT_TARGET_MODIFIED & opju_committed=False
            def _save_and_tamper(_op, dst_path, **_kw):
                Path(dst_path).write_bytes(b"SYNCED_NEW")
                tgt_p.write_bytes(b"CONCURRENT_USER_EDIT")

            lock_entered = {"count": 0}
            orig_lock = ono.pio.delivery_dir_lock

            @contextlib.contextmanager
            def _spy_lock(d, **kw):
                lock_entered["count"] += 1
                with orig_lock(d, **kw) as lk:
                    yield lk

            with (
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", return_value=fake_snap),
                mock.patch.object(ono.oc, "compose_layout_set_obj_rect", return_value=None),
                mock.patch.object(ono.ob, "save_working_project", side_effect=_save_and_tamper),
                mock.patch.object(ono.pio, "delivery_dir_lock", _spy_lock),
            ):
                res_toctou = ono.sync_compose_layout(ref_p, tgt_p, overwrite=True)

            self.assertEqual(res_toctou["status"], "error")
            self.assertEqual(res_toctou["error_code"], "ERR_SYNC_LAYOUT_TARGET_MODIFIED")
            self.assertFalse(res_toctou["opju_committed"])
            self.assertEqual(lock_entered["count"], 1)
            self.assertEqual(tgt_p.read_bytes(), b"CONCURRENT_USER_EDIT")

            # 3b. Target committed cleanly, then follow-up export fails -> opju_committed=True, export_failed=True, ERR_SYNC_LAYOUT_EXPORT_FAILED!
            tgt_p.write_bytes(b"TGT_OPJU_V2")

            def _save_clean(_op, dst_path, **_kw):
                Path(dst_path).write_bytes(b"SYNCED_COMMITTED_V2")

            with (
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", return_value=fake_snap),
                mock.patch.object(ono.oc, "compose_layout_set_obj_rect", return_value=None),
                mock.patch.object(ono.ob, "save_working_project", side_effect=_save_clean),
                mock.patch.object(
                    ono,
                    "export_compose_opju",
                    return_value={"status": "error", "error_code": "ERR_COMPOSE_EXPORT", "detail": "disk full"},
                ),
            ):
                res_exp_fail = ono.sync_compose_layout(
                    ref_p, tgt_p, export_output=base / "out.tif", overwrite=True
                )

            self.assertEqual(res_exp_fail["status"], "error")
            self.assertEqual(res_exp_fail["error_code"], "ERR_SYNC_LAYOUT_EXPORT_FAILED")
            self.assertEqual(res_exp_fail["export_error_code"], "ERR_COMPOSE_EXPORT")
            self.assertTrue(res_exp_fail["opju_committed"])
            self.assertTrue(res_exp_fail["export_failed"])
            self.assertEqual(tgt_p.read_bytes(), b"SYNCED_COMMITTED_V2")
            self.assertEqual(res_exp_fail["output_sha256"], _sha(tgt_p))
            self.assertTrue(Path(res_exp_fail["backup_opju"]).is_file())

    def test_04_single_source_visual_top_headroom_normal_and_inverted_y(self):
        # 4a. Normal ascending Y (0..100, +25%) -> (0, 125)
        self.assertEqual(ls.expand_visual_top_headroom_bounds(0.0, 100.0, headroom_frac=0.25), (0.0, 125.0))
        # 4b. Data-ordered inverted Y (0..100, invert=True, +25%) -> visual top is 0 -> (-25, 100)!
        self.assertEqual(
            ls.expand_visual_top_headroom_bounds(0.0, 100.0, data_min=0.0, data_max=100.0, headroom_frac=0.25, invert=True),
            (-25.0, 100.0),
        )
        # 4c. Already-inverted Matplotlib ylim (100..0, +25%) -> (100, -25)!
        self.assertEqual(ls.expand_visual_top_headroom_bounds(100.0, 0.0, headroom_frac=0.25), (100.0, -25.0))
        # 4d. Log scale -> unchanged no-op
        self.assertEqual(ls.expand_visual_top_headroom_bounds(1.0, 100.0, headroom_frac=0.25, is_log=True), (1.0, 100.0))

        # 4e. Verify `origin_renderer._resolve_panel_axis_bounds` expands visual TOP (`y_bounds[0] < 0`)
        #     on an inverted Y axis with `y_headroom_pct=25` + `interior_top` legend!
        cfg_inv = {
            "mode": "chart_grammar",
            "title": "InvY_Headroom_SSOT",
            "legend_style": "interior_top",
            "y_headroom_pct": 25.0,
            "x_axis": {"label": "Temp"},
            "y_axis": {"label": "Depth", "invert": True},
            "layers": [
                {
                    "mark": "line_scatter",
                    "series": [
                        {"name": "S1", "x": [1.0, 2.0, 3.0], "y": [0.0, 50.0, 100.0]},
                        {"name": "S2", "x": [1.0, 2.0, 3.0], "y": [10.0, 60.0, 90.0]},
                    ],
                }
            ],
        }
        fig = cg.compile_config_to_figure_spec(cfg_inv)
        pnl = fig.panels[0]
        # 4e-1: chart_grammar compiled limits MUST expand visual TOP (`lo < -15`) on inverted Y!
        self.assertIsNotNone(pnl.y1_axis.limits)
        self.assertLess(pnl.y1_axis.limits[0], -15.0, f"chart_grammar inverted Y top headroom missing: {pnl.y1_axis.limits}")
        self.assertGreaterEqual(pnl.y1_axis.limits[1], 100.0)
        # 4e-2: origin_renderer._infer_panel_xy_bounds with limits=None MUST ALSO expand visual TOP!
        pnl.y1_axis.limits = None
        _xb, yb = ornd._infer_panel_xy_bounds(
            pnl,
            y_axis_filter="y1",
            reserve_top_legend_space=True,
        )
        self.assertLess(yb[0], -15.0, f"origin_renderer inverted Y visual top headroom missing: y_bounds={yb}")
        self.assertGreaterEqual(yb[1], 100.0, f"origin_renderer inverted Y bottom clipped data: y_bounds={yb}")

    def test_05_unified_compose_export_backend_policy_and_reasons(self):
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_be_") as td:
            out_d = Path(td)
            # 1. Explicit native_expgraph -> skips runner, reports requested_native_expgraph
            called = {"n": 0}

            def _stub_ok(*_a, **_kw):
                called["n"] += 1
                return {"supported": True, "figures": {"tif": str(out_d / "a.tif")}, "size_px": [100, 80]}

            r_nat = ono._evaluate_and_run_compose_emf_free_backend(
                None, "L", out_d, "f", out_d,
                layout_backend_req="native_expgraph", prefer_emf_free_on_auto=True,
                has_raster_request=True, target_w_mm=89.0, tif_dpi=300, margin_mode=3, trim_pad_px=24,
                export_tif=True, emf_free_runner=_stub_ok,
            )
            self.assertEqual(called["n"], 0)
            self.assertEqual(r_nat["backend_used"], "native_expgraph")
            self.assertEqual(r_nat["backend_reason"], "requested_native_expgraph")

            # 2. auto + real_overlap -> falls back to native_expgraph with explicit reason
            r_ovl = ono._evaluate_and_run_compose_emf_free_backend(
                None, "L", out_d, "f", out_d,
                layout_backend_req="auto", prefer_emf_free_on_auto=True,
                has_raster_request=True, has_real_overlap=True, target_w_mm=89.0, tif_dpi=300, margin_mode=3, trim_pad_px=24,
                export_tif=True, emf_free_runner=_stub_ok,
            )
            self.assertEqual(called["n"], 0)
            self.assertEqual(r_ovl["backend_used"], "native_expgraph")
            self.assertEqual(r_ovl["backend_reason"], "auto_fallback_real_overlap")

            # 3. auto + supported -> uses emf_free_direct with auto_emf_free_supported
            r_auto = ono._evaluate_and_run_compose_emf_free_backend(
                None, "L", out_d, "f", out_d,
                layout_backend_req="auto", prefer_emf_free_on_auto=True,
                has_raster_request=True, target_w_mm=89.0, tif_dpi=300, margin_mode=3, trim_pad_px=24,
                export_tif=True, emf_free_runner=_stub_ok,
            )
            self.assertEqual(called["n"], 1)
            self.assertEqual(r_auto["backend_used"], "emf_free_direct")
            self.assertEqual(r_auto["backend_reason"], "auto_emf_free_supported")
            self.assertTrue(r_auto["supported"])

            # 4. auto + extra annotations rejected -> graceful fallback with explicit reason
            r_fb = ono._evaluate_and_run_compose_emf_free_backend(
                None, "L", out_d, "f", out_d,
                layout_backend_req="auto", prefer_emf_free_on_auto=True,
                has_raster_request=True, target_w_mm=89.0, tif_dpi=300, margin_mode=3, trim_pad_px=24,
                export_tif=True, emf_free_runner=lambda *_a, **_kw: {"supported": False, "reason": "extra_annotations"},
            )
            self.assertEqual(r_fb["backend_used"], "native_expgraph")
            self.assertEqual(r_fb["backend_reason"], "auto_fallback:extra_annotations")
            self.assertIsNone(r_fb["error_detail"])

            # 5. explicit emf_free_direct + unsupported -> hard error_detail
            r_err = ono._evaluate_and_run_compose_emf_free_backend(
                None, "L", out_d, "f", out_d,
                layout_backend_req="emf_free_direct", prefer_emf_free_on_auto=False,
                has_raster_request=True, target_w_mm=89.0, tif_dpi=300, margin_mode=3, trim_pad_px=24,
                export_tif=True, emf_free_runner=lambda *_a, **_kw: {"supported": False, "reason": "no_panels"},
            )
            self.assertEqual(r_err["error_detail"], "no_panels")
            self.assertEqual(r_err["backend_reason"], "emf_free_rejected:no_panels")

    def test_06_single_source_visual_patch_delegation_and_offline_fidelity_marker(self):
        cfg = {"mode": "chart_grammar", "title": "PatchDelegation", "output_dir": "./out"}
        hint = {"legend_style": "interior_top", "y_headroom_pct": 20}
        with mock.patch.object(val_mod, "apply_extended_visual_patch", wraps=val_mod.apply_extended_visual_patch) as spy:
            trial, applied = rp._apply_visual_patch(cfg, hint)
        spy.assert_called_once_with(cfg, hint)
        self.assertEqual(applied.get("legend_style"), "interior_top")
        self.assertEqual(trial.get("y_headroom_pct"), 20.0)

        # Offline preview sets `preview_fidelity == "approximate_offline"`
        fig = cg.compile_config_to_figure_spec(
            {
                "mode": "chart_grammar",
                "title": "OfflineMarker",
                "x_axis": {"label": "X"},
                "y_axis": {"label": "Y"},
                "layers": [{"mark": "line", "series": [{"name": "S1", "x": [1, 2, 3], "y": [2, 4, 6]}]}],
            }
        )
        snap: dict = {}
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_off_") as td:
            plt_off.render_figure_spec_offline_preview(fig, td, qa_snapshot=snap, draft=True)
        self.assertEqual(snap.get("preview_fidelity"), "approximate_offline")

    def test_07_uff_guard_capture_resets_stale_report(self):
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_uff_") as td:
            uff = Path(td) / "UFF"
            uff.mkdir()
            empty_inv = lambda: oc.OriginProcessInventory(status="complete", processes=(), errors=())
            g1 = oc.OriginUffHygieneGuard(uff_dir=uff, enabled=True, guard_registry=False, inventory_fn=empty_inv)
            g1.capture_before()
            g1.restore_after()
            self.assertEqual(oc.get_last_uff_guard_report()["status"], "restored")

            # Starting a new guard's capture_before MUST clear the stale previous report
            g2 = oc.OriginUffHygieneGuard(uff_dir=uff, enabled=True, guard_registry=False, inventory_fn=empty_inv)
            g2.capture_before()
            self.assertIsNone(oc.get_last_uff_guard_report())
            g2.restore_after(foreign_origin_seen=True)
            self.assertEqual(oc.get_last_uff_guard_report()["status"], "skipped_concurrent_gui")

    def test_09_round2_astra_blockers_1_to_7_counterexamples(self):
        # Blocker #1: Save-as stale target, deleted output, AND hardlink-split concurrent replace MUST all abort!
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r2_b1_") as td:
            base = Path(td)
            ref_p = base / "ref.opju"
            tgt_p = base / "tgt.opju"
            ref_p.write_bytes(b"REF_V1")
            tgt_p.write_bytes(b"TGT_V1")
            fake_snap = {
                "width_lu": 7205, "height_lu": 4800,
                "objects": [{"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]}],
            }

            class _FakeOp:
                def new(self):
                    pass
                def lt_exec(self, _cmd):
                    pass

            @contextlib.contextmanager
            def _fake_sess(s_state):
                s_state["entered"] = True
                yield _FakeOp()

            def _run_sync_with_tamper(out_path: Path, tamper_fn, **kw):
                def _save(_op, dst_p, **_k):
                    Path(dst_p).write_bytes(b"SYNCED_BYTES")
                    tamper_fn()

                with (
                    mock.patch.object(ono, "_tracked_origin_session", _fake_sess),
                    mock.patch.object(ono.ob, "open_working_project", return_value=None),
                    mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                    mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                    mock.patch.object(ono.ob, "dump_layout_page_state", return_value=fake_snap),
                    mock.patch.object(ono.oc, "compose_layout_set_obj_rect", return_value=None),
                    mock.patch.object(ono.ob, "save_working_project", side_effect=_save),
                ):
                    return ono.sync_compose_layout(ref_p, tgt_p, output_opju=out_path, **kw)

            # 1a. Save-as new file while tgt_p is modified concurrently -> MUST abort
            out_new = base / "new_out.opju"
            res_1a = _run_sync_with_tamper(out_new, lambda: tgt_p.write_bytes(b"TGT_MODIFIED"))
            self.assertEqual(res_1a["error_code"], "ERR_SYNC_LAYOUT_TARGET_MODIFIED")
            self.assertFalse(res_1a["opju_committed"])
            self.assertFalse(out_new.exists())

            # 1b. Existing output deleted concurrently during sync -> MUST abort
            tgt_p.write_bytes(b"TGT_V2")
            out_del = base / "existing_out.opju"
            out_del.write_bytes(b"OUT_OLD")
            res_1b = _run_sync_with_tamper(out_del, lambda: out_del.unlink(), overwrite=True)
            self.assertEqual(res_1b["error_code"], "ERR_SYNC_LAYOUT_TARGET_MODIFIED")
            self.assertFalse(res_1b["opju_committed"])
            self.assertFalse(out_del.exists())

            # 1c. Hardlinked output split & replaced independently while tgt_p unchanged -> MUST abort!
            out_hl = base / "hardlink_out.opju"
            os.link(str(tgt_p), str(out_hl))

            def _split_hardlink():
                tmp_r = base / "other_edit.tmp"
                tmp_r.write_bytes(b"CONCURRENT_SPLIT_EDIT")
                os.replace(tmp_r, out_hl)

            res_1c = _run_sync_with_tamper(out_hl, _split_hardlink, overwrite=True)
            self.assertEqual(res_1c["error_code"], "ERR_SYNC_LAYOUT_TARGET_MODIFIED")
            self.assertFalse(res_1c["opju_committed"])
            self.assertEqual(out_hl.read_bytes(), b"CONCURRENT_SPLIT_EDIT")

            # Blocker #6: Uncaught OSError from export_compose_opju -> unified ERR_SYNC_LAYOUT_EXPORT_FAILED + opju_committed=True!
            out_exp_exc = base / "exp_exc_out.opju"
            with (
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", return_value=fake_snap),
                mock.patch.object(ono.oc, "compose_layout_set_obj_rect", return_value=None),
                mock.patch.object(ono.ob, "save_working_project", side_effect=lambda _op, dst_p, **_k: Path(dst_p).write_bytes(b"COMMITTED_OK")),
                mock.patch.object(ono, "export_compose_opju", side_effect=OSError("tempdir disk full")),
            ):
                res_b6 = ono.sync_compose_layout(ref_p, tgt_p, output_opju=out_exp_exc, export_output=base / "x.tif")
            self.assertEqual(res_b6["error_code"], "ERR_SYNC_LAYOUT_EXPORT_FAILED")
            self.assertTrue(res_b6["opju_committed"])
            self.assertTrue(res_b6["export_failed"])
            self.assertEqual(res_b6["output_opju"], str(out_exp_exc))
            self.assertEqual(out_exp_exc.read_bytes(), b"COMMITTED_OK")

        # Blocker #2: Symlink / junction ancestor in output_opju or export output_path MUST be rejected BEFORE resolve()!
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r2_b2_") as td:
            base = Path(td)
            ref_p = base / "ref.opju"
            tgt_p = base / "tgt.opju"
            ref_p.write_bytes(b"REF")
            tgt_p.write_bytes(b"TGT")
            real_dir = base / "real_dir"
            real_dir.mkdir()
            link_dir = base / "link_dir"
            with mock.patch.object(ono.pio, "is_symlink_or_junction", side_effect=lambda p: Path(p).name == "link_dir"):
                res_s1 = ono.sync_compose_layout(ref_p, tgt_p, output_opju=link_dir / "out.opju", overwrite=True)
                res_s2 = ono.export_compose_opju(ref_p, link_dir / "out.tif", overwrite=True)
            self.assertEqual(res_s1["error_code"], "ERR_TARGET_SYMLINK_FORBIDDEN")
            self.assertFalse(res_s1["opju_committed"])
            self.assertEqual(res_s2["error_code"], "ERR_TARGET_SYMLINK_FORBIDDEN")

        # Blocker #3: Empty panels + invalid explicit_map rejected; long-ID truncated panels cannot silently leave tags unswapped!
        with self.assertRaisesRegex(ValueError, "ERR_SYNC_LAYOUT_PANEL_MAP_INVALID"):
            ono.resolve_sync_layout_object_mapping([], [], kind="panel", explicit_map={"Ghost": "Ghost"})

        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r2_b3_") as td:
            base = Path(td)
            ref_p = base / "ref.opju"
            tgt_p = base / "tgt.opju"
            ref_p.write_bytes(b"REF")
            tgt_p.write_bytes(b"TGT")
            # Ambiguous long truncated panel names sharing same prefix -> MUST fail closed (never keep unswapped tags!)
            long_snap = {
                "width_lu": 7205, "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_VeryLongSampleNam1", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_VeryLongSampleNam2", "rect_lu": [3200, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Tag_CustomAlpha", "rect_lu": [120, 120, 200, 150], "size_pt": 10.0},
                    {"kind": "tag", "name": "Tag_CustomBeta", "rect_lu": [3220, 120, 200, 150], "size_pt": 10.0},
                ],
            }

            class _FakeOp2:
                def new(self):
                    pass
                def lt_exec(self, _cmd):
                    pass

            @contextlib.contextmanager
            def _fake_sess2(s_state):
                s_state["entered"] = True
                yield _FakeOp2()

            with (
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess2),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", return_value=long_snap),
            ):
                res_b3 = ono.sync_compose_layout(
                    ref_p,
                    tgt_p,
                    output_opju=base / "out.opju",
                    panel_map={
                        "Panel_VeryLongSampleNam1": "Panel_VeryLongSampleNam2",
                        "Panel_VeryLongSampleNam2": "Panel_VeryLongSampleNam1",
                    },
                    sync_tags=True,
                )
            self.assertEqual(res_b3["error_code"], "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING")
            self.assertFalse(res_b3["opju_committed"])

        # Blocker #4: Inverted positive bar zero baseline, inverted Y2 bar, and inverted 100% stacked bar!
        cfg_inv_bar = {
            "mode": "chart_grammar",
            "title": "InvBarZeroBaseline",
            "y_headroom_pct": 20.0,
            "x_axis": {"label": "Sample", "axis_kind": "categorical", "categories": ["A", "B"]},
            "y_axis": {"label": "Val", "invert": True},
            "layers": [{"mark": "bar_grouped_gradient", "series": [{"name": "S1", "x": [1, 2], "y": [90.0, 100.0]}]}],
        }
        fig_ib = cg.compile_config_to_figure_spec(cfg_inv_bar)
        lo_ib, hi_ib = fig_ib.panels[0].y1_axis.limits
        self.assertLess(lo_ib, -10.0, f"Inverted positive bar lost visual top headroom above 0: {(lo_ib, hi_ib)}")
        self.assertGreaterEqual(hi_ib, 100.0)

        # Inverted Y2 bar + inverted 100% stacked bar MUST expand visual TOP (`lo < 0`), NEVER bottom (`hi > 110 / 100`)!
        cfg_dual_inv = {
            "mode": "chart_grammar",
            "title": "DualInvY2Bar",
            "legend_style": "interior_top",
            "x_axis": {"label": "Cat", "axis_kind": "categorical", "categories": ["A", "B"]},
            "y1_axis": {"label": "Pct", "invert": True},
            "y2_axis": {"label": "RightBar", "invert": True},
            "layers": [
                {"mark": "bar_stacked_100pct", "y_axis": "y1", "series": [{"name": "P1", "x": [1, 2], "y": [40, 60]}, {"name": "P2", "x": [1, 2], "y": [60, 40]}]},
                {"mark": "bar_grouped_gradient", "y_axis": "y2", "series": [{"name": "R1", "x": [1, 2], "y": [50, 110]}]},
            ],
        }
        fig_di = cg.compile_config_to_figure_spec(cfg_dual_inv)
        pnl_di = fig_di.panels[0]
        _x1, yb1 = ornd._infer_panel_xy_bounds(pnl_di, y_axis_filter="y1", reserve_top_legend_space=True)
        _x2, yb2 = ornd._infer_panel_xy_bounds(pnl_di, y_axis_filter="y2", reserve_top_legend_space=True)
        self.assertLess(yb1[0], 0.0, f"Inverted 100% stacked expanded wrong end: {yb1}")
        self.assertEqual(yb1[1], 100.0, f"Inverted 100% stacked bloated bottom: {yb1}")
        self.assertLess(yb2[0], 0.0, f"Inverted Y2 bar expanded wrong end: {yb2}")
        self.assertLessEqual(yb2[1], 120.0, f"Inverted Y2 bar bloated visual bottom: {yb2}")

        # Blocker #5: Shared session (default auto_heal=2) attaches post-exit UFF guard report + preserves in-session warnings!
        fake_guard_rep = {"status": "restored", "restored_files": ["MRFiles.ini"]}

        @contextlib.contextmanager
        def _fake_shared_sess():
            yield None
            oc._LAST_UFF_GUARD_REPORT = dict(fake_guard_rep)
            oc.record_compat_warning("post_exit_uff_warn")

        with (
            mock.patch.object(rp.origin_builder, "shared_origin_session", _fake_shared_sess),
            mock.patch.object(rp.origin_builder, "get_shared_origin_session_stats", return_value={"reuses": 1}),
            mock.patch.object(
                rp,
                "_preload_grammar_config_data",
                return_value=({"mode": "chart_grammar", "title": "AH"}, {}, {}, []),
            ),
            mock.patch.object(
                rp,
                "_choose_visual_config",
                return_value=({"mode": "chart_grammar", "title": "AH"}, []),
            ),
            mock.patch.object(
                rp,
                "_render_grammar_pass",
                return_value={
                    "status": "success",
                    "visual_report": {"score": 95, "issues": []},
                    "origin_compat": {"warnings": ["in_session_warn"], "uff_hygiene_guard": None},
                },
            ),
        ):
            oc._LAST_UFF_GUARD_REPORT = None
            oc.reset_session_compat_state()
            ah_res = rp._run_grammar_mode(
                {"mode": "chart_grammar", "title": "AH", "auto_heal": 2},
                Path(tempfile.gettempdir()),
                Path(tempfile.gettempdir()),
                skip_origin=False,
                findings=[],
                auto_heal=2,
            )
        self.assertEqual(ah_res["uff_hygiene_guard"]["status"], "restored")
        self.assertEqual(ah_res["origin_compat"]["uff_hygiene_guard"]["status"], "restored")
        self.assertIn("in_session_warn", ah_res["origin_compat"]["warnings"])
        self.assertIn("post_exit_uff_warn", ah_res["origin_compat"]["warnings"])

        # Blocker #7a: PPT image_300dpi LayoutPage slide receipt MUST record layout_backend_used & layout_backend_reason!
        if os.name == "nt":
            with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r2_b7a_") as td:
                from PIL import Image as _PILIm7a

                base = Path(td)
                src_p = base / "deck_src.opju"
                src_p.write_bytes(b"OPJU_SRC")
                out_pptx = base / "deck_out.pptx"
                fake_png = base / "slide_layout.png"
                _PILIm7a.new("RGB", (64, 48), (255, 255, 255)).save(fake_png)

                class _FakeOpPpt:
                    def pages(self, _t):
                        return []

                @contextlib.contextmanager
                def _fake_sess_ppt(s_state):
                    s_state["entered"] = True
                    yield _FakeOpPpt()

                with (
                    mock.patch.object(ono, "_tracked_origin_session", _fake_sess_ppt),
                    mock.patch.object(ono.ob, "open_working_project", return_value=None),
                    mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                    mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                    mock.patch.object(ono.ob, "dump_layout_page_state", return_value={"width_lu": 7205, "height_lu": 4800, "objects": []}),
                    mock.patch.object(
                        ono,
                        "_evaluate_and_run_compose_emf_free_backend",
                        return_value={
                            "supported": True,
                            "backend_used": "emf_free_direct",
                            "backend_reason": "auto_emf_free_supported",
                            "figures": {"png": str(fake_png)},
                            "size_px": [64, 48],
                        },
                    ),
                ):
                    ppt_res = ono.export_opju_to_ppt_ole(
                        src_p, out_pptx, prefer_layout=True, ppt_mode="image_300dpi"
                    )
                self.assertEqual(ppt_res["status"], "success", ppt_res)
                self.assertEqual(len(ppt_res["slides"]), 1)
                self.assertEqual(ppt_res["slides"][0].get("layout_backend_used"), "emf_free_direct")
                self.assertEqual(ppt_res["slides"][0].get("layout_backend_reason"), "auto_emf_free_supported")

        # Blocker #7b: Domain mode (raw_preview --skip-origin) gets `preview_fidelity: "approximate_offline"`!
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r2_b7_") as td:
            base = Path(td)
            csv_p = base / "raw.csv"
            csv_p.write_text(
                "X,Y\n" + "\n".join(f"{i},{i * 2.5 + 1.0}" for i in range(1, 15)) + "\n",
                encoding="utf-8",
            )
            cfg_p = base / "raw_cfg.json"
            cfg_p.write_text(
                json.dumps({"mode": "raw_preview", "title": "RawOff", "input_file": str(csv_p), "output_dir": str(base / "out")}),
                encoding="utf-8",
            )
            rp_res = rp.cmd_run_config(cfg_p, skip_origin=True)
            self.assertEqual(rp_res["status"], "success", rp_res)
            self.assertEqual(rp_res.get("preview_fidelity"), "approximate_offline")

    def test_10_round3_astra_blockers_1_to_4_and_suggestions(self):
        # Round-3 Blocker #1: Concurrent file creation between initial exists() check and out_sha_before with overwrite=False MUST NOT overwrite!
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r3_b1_") as td:
            base = Path(td)
            ref_p = base / "ref.opju"
            tgt_p = base / "tgt.opju"
            out_race = base / "race_new.opju"
            ref_p.write_bytes(b"REF")
            tgt_p.write_bytes(b"TGT")
            fake_snap = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [{"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]}],
            }

            class _FakeOp:
                def new(self):
                    pass

                def lt_exec(self, _cmd):
                    pass

            @contextlib.contextmanager
            def _fake_sess(s_state):
                s_state["entered"] = True
                yield _FakeOp()

            orig_sha = ono.tc.sha256_file
            created_flag = {"done": False}

            def _sha_with_race(p):
                if Path(p) == tgt_p and not created_flag["done"]:
                    created_flag["done"] = True
                    out_race.write_bytes(b"FOREIGN_CREATED_IN_RACE")
                return orig_sha(p)

            with (
                mock.patch.object(ono.tc, "sha256_file", side_effect=_sha_with_race),
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", return_value=fake_snap),
                mock.patch.object(ono.oc, "compose_layout_set_obj_rect", return_value=None),
                mock.patch.object(ono.ob, "save_working_project", side_effect=lambda _op, dst, **_k: Path(dst).write_bytes(b"NEW_DATA")),
            ):
                res_r1 = ono.sync_compose_layout(ref_p, tgt_p, output_opju=out_race, overwrite=False)
            self.assertEqual(res_r1["error_code"], "ERR_TARGET_EXISTS_PROTECTED")
            self.assertFalse(res_r1["opju_committed"])
            self.assertEqual(out_race.read_bytes(), b"FOREIGN_CREATED_IN_RACE")

        # Round-3 Blocker #2: Derived delivery paths (_backups junction & _qa_previews symlink/junction) MUST be blocked!
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r3_b2_") as td:
            base = Path(td)
            ref_p = base / "ref.opju"
            tgt_p = base / "tgt.opju"
            out_ex = base / "existing.opju"
            ref_p.write_bytes(b"REF")
            tgt_p.write_bytes(b"TGT")
            out_ex.write_bytes(b"KEEP_EXISTING")

            # 2a. sync_compose_layout with _backups junction -> blocked cleanly pre-commit
            with mock.patch.object(ono.pio, "is_symlink_or_junction", side_effect=lambda p: Path(p).name == "_backups"):
                res_bk = ono.sync_compose_layout(ref_p, tgt_p, output_opju=out_ex, overwrite=True)
            self.assertEqual(res_bk["error_code"], "ERR_TARGET_SYMLINK_FORBIDDEN")
            self.assertFalse(res_bk["opju_committed"])
            self.assertEqual(out_ex.read_bytes(), b"KEEP_EXISTING")

            # 2b. export_compose_opju --qa-preview with leaf symlink target (even with overwrite=False!) -> blocked cleanly
            with mock.patch.object(
                ono.pio, "is_symlink_or_junction", side_effect=lambda p: Path(p).name == "out_preview.jpg"
            ):
                res_qa_leaf = ono.export_compose_opju(ref_p, base / "out.tif", make_qa_preview=True, overwrite=False)
            self.assertEqual(res_qa_leaf["error_code"], "ERR_TARGET_SYMLINK_FORBIDDEN")

            # 2c. export_compose_opju mid-flight _qa_previews junction swapped during Origin export -> blocked inside lock before writing out.tif!
            fake_tif = base / "stage_prod.tif"
            fake_jpg = base / "stage_prev.jpg"
            fake_tif.write_bytes(b"TIF_DATA")
            fake_jpg.write_bytes(b"JPG_DATA")
            qa_flipped = {"on": False}

            def _is_link_midflight(p):
                return qa_flipped["on"] and Path(p).name == "_qa_previews"

            def _run_be_flip(*_a, **_k):
                qa_flipped["on"] = True
                return {
                    "supported": True,
                    "backend_used": "emf_free_direct",
                    "backend_reason": "auto_emf_free_supported",
                    "figures": {"tif": str(fake_tif), "qa_preview_jpg": str(fake_jpg)},
                    "size_px": [10, 10],
                }

            with (
                mock.patch.object(ono.pio, "is_symlink_or_junction", side_effect=_is_link_midflight),
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", return_value={"width_lu": 7205, "height_lu": 4800, "objects": []}),
                mock.patch.object(ono, "_evaluate_and_run_compose_emf_free_backend", side_effect=_run_be_flip),
            ):
                res_qa_mid = ono.export_compose_opju(ref_p, base / "mid_out.tif", make_qa_preview=True, overwrite=False)
            self.assertEqual(res_qa_mid["error_code"], "ERR_TARGET_SYMLINK_FORBIDDEN")
            self.assertFalse((base / "mid_out.tif").exists())

            # 2d. export_opju_to_ppt_ole with _backups junction -> blocked cleanly
            ppt_ex = base / "deck.pptx"
            ppt_ex.write_bytes(b"OLD_PPTX")
            with mock.patch.object(ono.pio, "is_symlink_or_junction", side_effect=lambda p: Path(p).name == "_backups"):
                res_ppt_bk = ono.export_opju_to_ppt_ole(ref_p, ppt_ex, overwrite=True)
            self.assertEqual(res_ppt_bk["error_code"], "ERR_TARGET_SYMLINK_FORBIDDEN")
            self.assertEqual(ppt_ex.read_bytes(), b"OLD_PPTX")

        # Round-3 Blocker #3: Exact Astra counterexamples on tag binding!
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r3_b3_") as td:
            base = Path(td)
            ref_p = base / "ref.opju"
            tgt_p = base / "tgt.opju"
            ref_p.write_bytes(b"REF")
            tgt_p.write_bytes(b"TGT")

            # 3a. 20-char untagged panel MUST NOT steal 21-char sibling's exact tag!
            ref_snap_3a = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_B", "rect_lu": [3200, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Tag_A", "rect_lu": [120, 120, 200, 150], "size_pt": 10.0},
                ],
            }
            tgt_snap_3a = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_ABCDEFGHIJKLMN", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_ABCDEFGHIJKLMNZ", "rect_lu": [3200, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Tag_ABCDEFGHIJKLMNZ", "rect_lu": [3220, 120, 200, 150], "size_pt": 10.0},
                ],
            }
            snaps_iter = iter([ref_snap_3a, tgt_snap_3a])
            with (
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", side_effect=lambda *_a, **_k: next(snaps_iter)),
            ):
                res_3a = ono.sync_compose_layout(
                    ref_p,
                    tgt_p,
                    output_opju=base / "out_3a.opju",
                    panel_map={"Panel_ABCDEFGHIJKLMN": "Panel_A", "Panel_ABCDEFGHIJKLMNZ": "Panel_B"},
                    sync_tags=True,
                )
            self.assertEqual(res_3a["error_code"], "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING")
            self.assertFalse(res_3a["opju_committed"])

            # 3b. Ref has 0 tags, target has 2 tags -> sync_tags=True MUST fail closed (never leave stale tags unswapped!)
            ref_snap_no_tag = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_B", "rect_lu": [3200, 100, 3000, 2000]},
                ],
            }
            tgt_snap_with_tags = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_B", "rect_lu": [3200, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Tag_A", "rect_lu": [120, 120, 200, 150], "size_pt": 10.0},
                    {"kind": "tag", "name": "Tag_B", "rect_lu": [3220, 120, 200, 150], "size_pt": 10.0},
                ],
            }
            snaps_3b = iter([ref_snap_no_tag, tgt_snap_with_tags])
            with (
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", side_effect=lambda *_a, **_k: next(snaps_3b)),
            ):
                res_3b = ono.sync_compose_layout(
                    ref_p,
                    tgt_p,
                    output_opju=base / "out_3b.opju",
                    panel_map={"Panel_A": "Panel_B", "Panel_B": "Panel_A"},
                    sync_tags=True,
                )
            self.assertEqual(res_3b["error_code"], "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING")
            self.assertFalse(res_3b["opju_committed"])

            # 3c. Legitimate 24-char Origin-truncated panel names pair cleanly 1:1 with their truncated tags!
            ref_snap_24 = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_RefConditionOne_01", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_RefConditionTwo_02", "rect_lu": [3200, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Tag_RefConditionOne_01AB", "rect_lu": [120, 120, 200, 150], "size_pt": 10.0},
                    {"kind": "tag", "name": "Tag_RefConditionTwo_02CD", "rect_lu": [3220, 120, 200, 150], "size_pt": 10.0},
                ],
            }
            tgt_snap_24 = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_TgtConditionOne_01", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_TgtConditionTwo_02", "rect_lu": [3200, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Tag_TgtConditionOne_01XY", "rect_lu": [120, 120, 200, 150], "size_pt": 10.0},
                    {"kind": "tag", "name": "Tag_TgtConditionTwo_02ZW", "rect_lu": [3220, 120, 200, 150], "size_pt": 10.0},
                ],
            }
            snaps_3c = iter([ref_snap_24, tgt_snap_24])
            with (
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", side_effect=lambda *_a, **_k: next(snaps_3c)),
                mock.patch.object(ono.oc, "compose_layout_set_obj_rect", return_value=None),
                mock.patch.object(ono.ob, "save_working_project", side_effect=lambda _op, dst, **_k: Path(dst).write_bytes(b"OK24")),
            ):
                res_3c = ono.sync_compose_layout(
                    ref_p,
                    tgt_p,
                    output_opju=base / "out_3c.opju",
                    panel_map={
                        "Panel_TgtConditionOne_01": "Panel_RefConditionTwo_02",
                        "Panel_TgtConditionTwo_02": "Panel_RefConditionOne_01",
                    },
                    sync_tags=True,
                )
            self.assertEqual(res_3c["status"], "success", res_3c)
            self.assertEqual(res_3c["tags_synced"], 2)
            tmap_3c = {m["target"]: m["from"] for m in res_3c["tag_mappings"]}
            self.assertEqual(
                tmap_3c,
                {
                    "Tag_TgtConditionOne_01XY": "Tag_RefConditionTwo_02CD",
                    "Tag_TgtConditionTwo_02ZW": "Tag_RefConditionOne_01AB",
                },
            )

        # Round-3 Blocker #4a: Single-axis chart_grammar bar_stacked_100pct + invert=True MUST NOT call apply_clamped_0_100_y_ticks and MUST preserve (100, lo<0)!
        cfg_inv_100 = {
            "mode": "chart_grammar",
            "title": "Inv100Single",
            "legend_style": "interior_top",
            "x_axis": {"label": "Cat", "axis_kind": "categorical", "categories": ["A", "B"]},
            "y_axis": {"label": "Share (%)", "invert": True},
            "layers": [
                {
                    "mark": "bar_stacked_100pct",
                    "series": [
                        {"name": "S1", "x": [1, 2], "y": [40, 60]},
                        {"name": "S2", "x": [1, 2], "y": [60, 40]},
                    ],
                }
            ],
        }
        fig_inv100 = cg.compile_config_to_figure_spec(cfg_inv_100)
        ylim_calls: list[tuple[float, float]] = []

        class _FakeGL:
            def set_xlim(self, *_a, **_k):
                pass

            def set_ylim(self, y0, y1):
                ylim_calls.append((float(y0), float(y1)))

            def lt_exec(self, _cmd):
                pass

            def rescale(self):
                pass

        class _FakeGP:
            name = "GInv100"

            def __getitem__(self, _i):
                return _FakeGL()

        class _FakeOp100:
            def new_book(self, *_a, **_k):
                return mock.MagicMock()

        with (
            mock.patch.object(ornd.oc, "safe_new_graph", return_value=_FakeGP()),
            mock.patch.object(ornd.ob, "set_graph_page_inches", return_value=None),
            mock.patch.object(ornd.ob, "activate_layer", return_value=None),
            mock.patch.object(ornd, "_plot_layer_into_glayer", return_value=[("S1", 0, "#111111"), ("S2", 1, "#222222")]),
            mock.patch.object(ornd, "_apply_single_axis_layer_style", return_value=((0.4, 2.6), (-30.0, 100.0))),
            mock.patch.object(ornd.ob, "apply_clamped_0_100_y_ticks", side_effect=AssertionError("MUST NOT call positive 0-100 clamp on inverted Y!")),
            mock.patch.object(ornd, "_configure_panel_main_legend", return_value="interior_top"),
            mock.patch.object(ornd, "_apply_axis_breaks_if_any", return_value=None),
            mock.patch.object(ornd, "_record_graph_render_meta", return_value=None),
        ):
            ornd._render_single_panel_page(
                _FakeOp100(),
                fig_inv100.panels[0],
                "GInv100",
                Path(tempfile.gettempdir()),
            )
        self.assertTrue(ylim_calls, "Re-lock set_ylim was skipped on inverted bar_stacked_100pct!")
        self.assertEqual(ylim_calls[-1], (100.0, -30.0))

        # Round-3 Blocker #4b: dual_y_combo with inverted bar_stacked_100pct & align_zero
        cfg_dy_one_inv = {
            "mode": "dual_y_combo",
            "title": "DualYOneInv",
            "categories": ["C1", "C2"],
            "legend_style": "interior_top",
            "left_y": {"geom": "bar_stacked_100pct", "invert": True, "label": "Frac", "series": [{"name": "A", "y": [30, 70]}, {"name": "B", "y": [70, 30]}]},
            "right_y": {"geom": "line_scatter", "invert": False, "label": "Rate", "series": [{"name": "R", "y": [10, 20]}]},
        }
        fig_dy1 = cg.compile_config_to_figure_spec(cfg_dy_one_inv)
        self.assertFalse(fig_dy1.panels[0].align_zero)
        self.assertIsNone(fig_dy1.panels[0].y1_axis.limits)
        _x_dy1, yb_dy1 = ornd._infer_panel_xy_bounds(fig_dy1.panels[0], y_axis_filter="y1", reserve_top_legend_space=True)
        self.assertLess(yb_dy1[0], 0.0)
        self.assertEqual(yb_dy1[1], 100.0)

        # Explicit align_zero=True with single-side inversion MUST raise ValueError!
        with self.assertRaisesRegex(ValueError, "align_zero"):
            cg.compile_config_to_figure_spec({**cfg_dy_one_inv, "align_zero": True})

        # Both sides inverted with y_headroom_pct -> preserves visual-top expansion on BOTH axes!
        cfg_dy_both_inv = {
            "mode": "dual_y_combo",
            "title": "DualYBothInv",
            "categories": ["C1", "C2"],
            "y_headroom_pct": 20.0,
            "left_y": {"geom": "bar_stacked_100pct", "invert": True, "label": "Frac", "series": [{"name": "A", "y": [30, 70]}, {"name": "B", "y": [70, 30]}]},
            "right_y": {"geom": "line_scatter", "invert": True, "label": "Rate", "series": [{"name": "R", "y": [10, 50]}]},
        }
        fig_dy2 = cg.compile_config_to_figure_spec(cfg_dy_both_inv)
        self.assertTrue(fig_dy2.panels[0].align_zero)
        self.assertEqual(fig_dy2.panels[0].y1_axis.limits, (-20.0, 100.0))
        y2_lo, y2_hi = fig_dy2.panels[0].y2_axis.limits
        self.assertLess(y2_lo, 0.0, f"Right inverted axis lost zero anchor: {(y2_lo, y2_hi)}")
        self.assertGreater(y2_hi, 50.0)
        frac_y1 = -(-20.0) / (100.0 - (-20.0))
        frac_y2 = -y2_lo / (y2_hi - y2_lo)
        self.assertAlmostEqual(frac_y1, frac_y2, places=5)

        # Round-3 Suggestion #2: Shared session exit diagnostics (even with uff_after_shared=None) merged into origin_compat["diagnostics"]!
        @contextlib.contextmanager
        def _fake_shared_sess_diag():
            yield None
            oc._LAST_UFF_GUARD_REPORT = None
            oc.record_session_diagnostic(
                oc.format_origin_failure_report(RuntimeError("mock exit glitch"), stage="session_cleanup", operation="op.exit")
            )

        with (
            mock.patch.object(rp.origin_builder, "shared_origin_session", _fake_shared_sess_diag),
            mock.patch.object(rp.origin_builder, "get_shared_origin_session_stats", return_value={"reuses": 1}),
            mock.patch.object(rp, "_preload_grammar_config_data", return_value=({"mode": "chart_grammar", "title": "AH"}, {}, {}, [])),
            mock.patch.object(rp, "_choose_visual_config", return_value=({"mode": "chart_grammar", "title": "AH"}, [])),
            mock.patch.object(
                rp,
                "_render_grammar_pass",
                return_value={
                    "status": "success",
                    "visual_report": {"score": 95, "issues": []},
                    "origin_compat": {"warnings": [], "diagnostics": [{"stage": "in_session", "operation": "plot"}]},
                },
            ),
        ):
            oc._LAST_UFF_GUARD_REPORT = None
            oc.reset_session_compat_state()
            ah_diag_res = rp._run_grammar_mode(
                {"mode": "chart_grammar", "title": "AH", "auto_heal": 2},
                Path(tempfile.gettempdir()),
                Path(tempfile.gettempdir()),
                skip_origin=False,
                findings=[],
                auto_heal=2,
            )
        diag_ops = [d.get("operation") for d in ah_diag_res["origin_compat"]["diagnostics"]]
        self.assertIn("plot", diag_ops)
        self.assertIn("op.exit", diag_ops)

    def test_11_round4_astra_kernel_atomic_pin_autotag_and_dualy_counterexamples(self):
        # Round-4 Blocker #1: Concurrent file creation DURING staging copy with overwrite=False MUST fail atomically!
        class _FakeOp4:
            def new(self):
                pass

            def lt_exec(self, _cmd):
                pass

            def pages(self, _t):
                return []

        @contextlib.contextmanager
        def _fake_sess4(s_state):
            s_state["entered"] = True
            yield _FakeOp4()

        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r4_b1_") as td:
            base = Path(td)
            ref_p = base / "ref.opju"
            tgt_p = base / "tgt.opju"
            ref_p.write_bytes(b"REF")
            tgt_p.write_bytes(b"TGT")
            out_sync = base / "sync_race.opju"
            fake_snap = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [{"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]}],
            }
            orig_copyfileobj = ono.shutil.copyfileobj

            def _copy_with_race_target(target_path: Path, payload: bytes):
                fired = {"done": False}

                def _hook(fsrc, fdst, length=0):
                    if not fired["done"]:
                        fired["done"] = True
                        target_path.write_bytes(payload)
                    return orig_copyfileobj(fsrc, fdst, length)

                return _hook

            # 1a. sync_compose_layout overwrite=False race during staging copy -> ERR_TARGET_EXISTS_PROTECTED, external file untouched!
            with (
                mock.patch.object(ono.shutil, "copyfileobj", side_effect=_copy_with_race_target(out_sync, b"EXT_OPJU")),
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess4),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", return_value=fake_snap),
                mock.patch.object(ono.oc, "compose_layout_set_obj_rect", return_value=None),
                mock.patch.object(ono.ob, "save_working_project", side_effect=lambda _op, dst, **_k: Path(dst).write_bytes(b"SYNCED_NEW")),
            ):
                res_s = ono.sync_compose_layout(ref_p, tgt_p, output_opju=out_sync, overwrite=False)
            self.assertEqual(res_s["error_code"], "ERR_TARGET_EXISTS_PROTECTED")
            self.assertFalse(res_s["opju_committed"])
            self.assertEqual(out_sync.read_bytes(), b"EXT_OPJU")
            self.assertFalse(any(p.name.startswith(".") and ".tmp" in p.name for p in base.iterdir()))

            # 1b. export_compose_opju overwrite=False race during staging copy -> ERR_TARGET_EXISTS_PROTECTED, external tif untouched!
            out_tif = base / "exp_race.tif"
            fake_tif = base / "prod.tif"
            fake_tif.write_bytes(b"NEW_TIF")
            with (
                mock.patch.object(ono.shutil, "copyfileobj", side_effect=_copy_with_race_target(out_tif, b"EXT_TIF")),
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess4),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", return_value={"width_lu": 7205, "height_lu": 4800, "objects": []}),
                mock.patch.object(
                    ono,
                    "_evaluate_and_run_compose_emf_free_backend",
                    return_value={
                        "supported": True,
                        "backend_used": "emf_free_direct",
                        "backend_reason": "auto_emf_free_supported",
                        "figures": {"tif": str(fake_tif)},
                        "size_px": [10, 10],
                    },
                ),
            ):
                res_e = ono.export_compose_opju(ref_p, out_tif, overwrite=False)
            self.assertEqual(res_e["error_code"], "ERR_TARGET_EXISTS_PROTECTED")
            self.assertEqual(out_tif.read_bytes(), b"EXT_TIF")

            # 1c. export_opju_to_ppt_ole overwrite=False race during staging copy -> ERR_TARGET_EXISTS_PROTECTED, external pptx untouched!
            if os.name == "nt":
                from PIL import Image as _PILIm4

                out_ppt = base / "deck_race.pptx"
                fake_png = base / "slide4.png"
                _PILIm4.new("RGB", (32, 32), (255, 255, 255)).save(fake_png)
                with (
                    mock.patch.object(ono.shutil, "copyfileobj", side_effect=_copy_with_race_target(out_ppt, b"EXT_PPTX")),
                    mock.patch.object(ono, "_tracked_origin_session", _fake_sess4),
                    mock.patch.object(ono.ob, "open_working_project", return_value=None),
                    mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                    mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                    mock.patch.object(ono.ob, "dump_layout_page_state", return_value={"width_lu": 7205, "height_lu": 4800, "objects": []}),
                    mock.patch.object(
                        ono,
                        "_evaluate_and_run_compose_emf_free_backend",
                        return_value={
                            "supported": True,
                            "backend_used": "emf_free_direct",
                            "backend_reason": "auto_emf_free_supported",
                            "figures": {"png": str(fake_png)},
                            "size_px": [32, 32],
                        },
                    ),
                ):
                    res_p = ono.export_opju_to_ppt_ole(ref_p, out_ppt, prefer_layout=True, ppt_mode="image_300dpi", overwrite=False)
                self.assertEqual(res_p["error_code"], "ERR_TARGET_EXISTS_PROTECTED")
                self.assertEqual(out_ppt.read_bytes(), b"EXT_PPTX")

        # Round-4 Blocker #2: Kernel NTFS directory pinning MUST block rename/junction swap of _backups & subdirs DURING staging & cleanup!
        if os.name == "nt":
            with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r4_b2_") as td:
                base = Path(td)
                src_f = base / "src.bin"
                src_f.write_bytes(b"PAYLOAD_12345")
                bk_sub = base / "_backups" / "sync_pin_test"
                dst_bk = bk_sub / "out.opju"
                rename_blocked = {"parent": False, "leaf": False}

                def _try_swap_during_copy(fsrc, fdst, length=0):
                    try:
                        (base / "_backups").rename(base / "_backups_hijacked")
                    except PermissionError:
                        rename_blocked["parent"] = True
                    try:
                        bk_sub.rename(base / "_backups" / "sync_hijacked")
                    except PermissionError:
                        rename_blocked["leaf"] = True
                    return orig_copyfileobj(fsrc, fdst, length)

                with mock.patch.object(ono.shutil, "copyfileobj", side_effect=_try_swap_during_copy):
                    ono._atomic_copy_verified_derived_file(
                        src_f, dst_bk, label="backup_opju", overwrite=False, anchor_dir=base
                    )
                self.assertTrue(rename_blocked["parent"], "_backups was NOT pinned against rename/junction swap!")
                self.assertTrue(rename_blocked["leaf"], "backup subdir was NOT pinned against rename/junction swap!")
                self.assertEqual(dst_bk.read_bytes(), b"PAYLOAD_12345")

                # Verify failed copy cleans up temp file BEFORE unpinning!
                dst_fail = bk_sub / "fail.opju"
                with mock.patch.object(ono.shutil, "copyfileobj", side_effect=OSError("injected write fail")):
                    with self.assertRaises(OSError):
                        ono._atomic_copy_verified_derived_file(
                            src_f, dst_fail, label="backup_opju", overwrite=False, anchor_dir=base
                        )
                self.assertFalse(dst_fail.exists())
                self.assertFalse(any(p.name.startswith(".") and ".tmp" in p.name for p in bk_sub.iterdir()))

        # Round-4 Blocker #3: Auto `by_name` panel mapping MUST NOT move Tag_B onto Panel_A when panel_map is omitted!
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r4_b3_") as td:
            base = Path(td)
            ref_p = base / "ref.opju"
            tgt_p = base / "tgt.opju"
            ref_p.write_bytes(b"REF")
            tgt_p.write_bytes(b"TGT")

            ref_snap_auto = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_B", "rect_lu": [3200, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Tag_A", "rect_lu": [120, 120, 200, 150], "size_pt": 10.0},
                ],
            }
            tgt_snap_auto = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_B", "rect_lu": [3200, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Tag_B", "rect_lu": [3220, 120, 200, 150], "size_pt": 10.0},
                ],
            }
            snaps_b3 = iter([ref_snap_auto, tgt_snap_auto])
            with (
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess4),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", side_effect=lambda *_a, **_k: next(snaps_b3)),
            ):
                res_auto_bad = ono.sync_compose_layout(
                    ref_p, tgt_p, output_opju=base / "out_auto_bad.opju", panel_map=None, sync_tags=True
                )
            self.assertEqual(res_auto_bad["error_code"], "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING")
            self.assertFalse(res_auto_bad["opju_committed"])

            # Custom non-panel tag mismatch under by_name MUST ALSO fail closed!
            ref_custom = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_B", "rect_lu": [3200, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Note_Alpha", "rect_lu": [120, 120, 200, 150], "size_pt": 10.0},
                ],
            }
            tgt_custom = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [
                    {"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]},
                    {"kind": "graph", "name": "Panel_B", "rect_lu": [3200, 100, 3000, 2000]},
                    {"kind": "tag", "name": "Note_Beta", "rect_lu": [3220, 120, 200, 150], "size_pt": 10.0},
                ],
            }
            snaps_cust = iter([ref_custom, tgt_custom])
            with (
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess4),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", side_effect=lambda *_a, **_k: next(snaps_cust)),
            ):
                res_cust_bad = ono.sync_compose_layout(
                    ref_p, tgt_p, output_opju=base / "out_cust_bad.opju", panel_map=None, sync_tags=True
                )
            self.assertEqual(res_cust_bad["error_code"], "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING")
            self.assertFalse(res_cust_bad["opju_committed"])

        # Round-4 Blocker #4: Descending limits in dual_y_combo derive invert=True BEFORE single-side check & preserve direction!
        cfg_desc_both = {
            "mode": "dual_y_combo",
            "title": "DualYDescBoth",
            "categories": ["C1", "C2"],
            "align_zero": True,
            "left_y": {"geom": "line_scatter", "limits": [0, -100], "label": "LeftNeg", "series": [{"name": "L", "y": [-10, -80]}]},
            "right_y": {"geom": "line_scatter", "limits": [-50, 0], "invert": True, "label": "RightNeg", "series": [{"name": "R", "y": [-5, -40]}]},
        }
        fig_desc = cg.compile_config_to_figure_spec(cfg_desc_both)
        self.assertTrue(fig_desc.panels[0].y1_axis.invert)
        self.assertTrue(fig_desc.panels[0].y2_axis.invert)
        self.assertTrue(fig_desc.panels[0].align_zero)
        self.assertEqual(fig_desc.panels[0].y1_axis.limits, (0.0, -100.0))
        self.assertEqual(fig_desc.panels[0].y2_axis.limits, (-50.0, 0.0))

        # Descending positive limits [100, 10] & [50, 5] with align_zero=True MUST anchor 0.0 while staying descending!
        cfg_desc_pos = {
            "mode": "dual_y_combo",
            "title": "DualYDescPos",
            "categories": ["C1", "C2"],
            "align_zero": True,
            "left_y": {"geom": "line_scatter", "limits": [100, 10], "label": "LPos", "series": [{"name": "L", "y": [20, 80]}]},
            "right_y": {"geom": "line_scatter", "limits": [50, 5], "label": "RPos", "series": [{"name": "R", "y": [10, 40]}]},
        }
        fig_dpos = cg.compile_config_to_figure_spec(cfg_desc_pos)
        self.assertTrue(fig_dpos.panels[0].y1_axis.invert)
        self.assertTrue(fig_dpos.panels[0].y2_axis.invert)
        self.assertEqual(fig_dpos.panels[0].y1_axis.limits, (100.0, 0.0))
        self.assertEqual(fig_dpos.panels[0].y2_axis.limits, (50.0, 0.0))

    def test_12_round5_astra_fsync_limits_validation_and_joint_zero_solver(self):
        import errno

        def _zero_frac(lims):
            lo, hi = min(float(lims[0]), float(lims[1])), max(float(lims[0]), float(lims[1]))
            return (-lo) / (hi - lo)

        # Blocker #1: Real os.fsync() I/O failure (EIO) MUST abort commit & preserve original file!
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r5_b1_") as td:
            base = Path(td)
            ref_p = base / "ref.opju"
            tgt_p = base / "tgt.opju"
            out_ex = base / "target_keep.opju"
            ref_p.write_bytes(b"REF_DATA")
            tgt_p.write_bytes(b"TGT_DATA")
            out_ex.write_bytes(b"ORIGINAL_SACRED_OPJU")
            fake_snap = {
                "width_lu": 7205,
                "height_lu": 4800,
                "objects": [{"kind": "graph", "name": "Panel_A", "rect_lu": [100, 100, 3000, 2000]}],
            }

            class _FakeOp5:
                def new(self):
                    pass

                def lt_exec(self, _cmd):
                    pass

            @contextlib.contextmanager
            def _fake_sess5(s_state):
                s_state["entered"] = True
                yield _FakeOp5()

            with (
                mock.patch.object(ono.os, "fsync", side_effect=OSError(errno.EIO, "Simulated disk EIO")),
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess5),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", return_value=fake_snap),
                mock.patch.object(ono.oc, "compose_layout_set_obj_rect", return_value=None),
                mock.patch.object(ono.ob, "save_working_project", side_effect=lambda _op, dst, **_k: Path(dst).write_bytes(b"NEW_OPJU")),
            ):
                res_eio = ono.sync_compose_layout(ref_p, tgt_p, output_opju=out_ex, overwrite=True)
            self.assertEqual(res_eio["status"], "error")
            self.assertFalse(res_eio["opju_committed"])
            self.assertEqual(out_ex.read_bytes(), b"ORIGINAL_SACRED_OPJU")
            self.assertFalse(any(p.name.startswith(".") and ".tmp" in p.name for p in base.rglob("*")))

            # Suggestion #1: First fsync (backup) succeeds, SECOND fsync (main .opju) raises EIO -> MUST abort & preserve original + leave zero recursive .tmp files!
            fsync_calls = {"n": 0}
            orig_fsync = ono.os.fsync

            def _fsync_fail_second(fd):
                fsync_calls["n"] += 1
                if fsync_calls["n"] == 2:
                    raise OSError(errno.EIO, "Simulated main output disk EIO after backup")
                return orig_fsync(fd)

            with (
                mock.patch.object(ono.os, "fsync", side_effect=_fsync_fail_second),
                mock.patch.object(ono, "_tracked_origin_session", _fake_sess5),
                mock.patch.object(ono.ob, "open_working_project", return_value=None),
                mock.patch.object(ono.oc, "ensure_compose_oc_loaded", return_value=None),
                mock.patch.object(ono.ob, "list_layout_pages_in_project", return_value=["ComposeFig"]),
                mock.patch.object(ono.ob, "dump_layout_page_state", return_value=fake_snap),
                mock.patch.object(ono.oc, "compose_layout_set_obj_rect", return_value=None),
                mock.patch.object(ono.ob, "save_working_project", side_effect=lambda _op, dst, **_k: Path(dst).write_bytes(b"NEW_OPJU_2")),
            ):
                res_eio2 = ono.sync_compose_layout(ref_p, tgt_p, output_opju=out_ex, overwrite=True)
            self.assertEqual(fsync_calls["n"], 2)
            self.assertEqual(res_eio2["status"], "error")
            self.assertFalse(res_eio2["opju_committed"])
            self.assertEqual(out_ex.read_bytes(), b"ORIGINAL_SACRED_OPJU")
            self.assertFalse(any(p.name.startswith(".") and ".tmp" in p.name for p in base.rglob("*")))

            # Unsupported EINVAL on fsync still commits cleanly
            src_ok = base / "src_ok.bin"
            dst_ok = base / "dst_ok.bin"
            src_ok.write_bytes(b"SYNC_OK")
            with mock.patch.object(ono.os, "fsync", side_effect=OSError(errno.EINVAL, "fsync unsupported")):
                ono._atomic_copy_verified_derived_file(src_ok, dst_ok, label="test_einval", overwrite=False, anchor_dir=base)
            self.assertEqual(dst_ok.read_bytes(), b"SYNC_OK")

            # Suggestion #1: POSIX post-link unlink failure records compat warning instead of silent swallow
            oc.reset_session_compat_state()
            with (
                mock.patch.object(ono.os, "name", "posix"),
                mock.patch.object(ono.os, "link", return_value=None),
                mock.patch.object(ono.os, "unlink", side_effect=OSError(errno.EACCES, "mock unlink fail")),
            ):
                ono._atomic_move_no_overwrite(base / ".tmp_staged", base / "final.opju", dir_fd=None)
            warns_after = oc.get_session_compat_warnings()
            self.assertTrue(any("temp hardlink" in w for w in warns_after), warns_after)

        # Blocker #2: Invalid limits length & NaN/Inf MUST raise ValueError in dual_y_combo (never silently drop/clamp!)
        base_dy = {
            "mode": "dual_y_combo",
            "title": "BadLims",
            "categories": ["C1", "C2"],
            "align_zero": True,
            "left_y": {"geom": "line_scatter", "label": "L", "series": [{"name": "L", "y": [20, 80]}]},
            "right_y": {"geom": "line_scatter", "label": "R", "series": [{"name": "R", "y": [10, 50]}]},
        }
        for bad_lims in ([-5, 1, 2], [1, float("nan")], [float("-inf"), 10], [True, 10], [5]):
            cfg_bad = json.loads(json.dumps(base_dy))
            cfg_bad["left_y"]["limits"] = bad_lims
            with self.assertRaises(ValueError, msg=f"Must reject invalid limits={bad_lims!r}"):
                cg.compile_config_to_figure_spec(cfg_bad)

        # Blocker #3: ALL 3 Astra dual-Y align_zero=True counterexamples + negative/mixed regimes!
        # Case 3a: Left explicit [100, 10], Right auto [10, 50], invert=True, y_headroom_pct=20
        cfg_3a = {
            "mode": "dual_y_combo",
            "title": "Astra3a",
            "categories": ["C1", "C2"],
            "align_zero": True,
            "y_headroom_pct": 20.0,
            "left_y": {"geom": "line_scatter", "limits": [100, 10], "label": "L", "series": [{"name": "L", "y": [20, 80]}]},
            "right_y": {"geom": "line_scatter", "invert": True, "label": "R", "series": [{"name": "R", "y": [10, 50]}]},
        }
        fig_3a = cg.compile_config_to_figure_spec(cfg_3a)
        self.assertAlmostEqual(_zero_frac(fig_3a.panels[0].y1_axis.limits), _zero_frac(fig_3a.panels[0].y2_axis.limits), places=5)
        self.assertEqual(fig_3a.panels[0].y1_axis.limits, (100.0, -20.0))

        # Case 3b: Left data [20, 80], Right mixed data [-10, 50], both invert=True, y_headroom_pct=20
        cfg_3b = {
            "mode": "dual_y_combo",
            "title": "Astra3b",
            "categories": ["C1", "C2"],
            "align_zero": True,
            "y_headroom_pct": 20.0,
            "left_y": {"geom": "line_scatter", "invert": True, "label": "L", "series": [{"name": "L", "y": [20, 80]}]},
            "right_y": {"geom": "line_scatter", "invert": True, "label": "R", "series": [{"name": "R", "y": [-10, 50]}]},
        }
        fig_3b = cg.compile_config_to_figure_spec(cfg_3b)
        self.assertAlmostEqual(_zero_frac(fig_3b.panels[0].y1_axis.limits), _zero_frac(fig_3b.panels[0].y2_axis.limits), places=5)
        self.assertLessEqual(min(fig_3b.panels[0].y2_axis.limits), -10.0)
        self.assertGreaterEqual(max(fig_3b.panels[0].y1_axis.limits), 80.0)

        # Case 3c: Asymmetric headroom (left 20%, right 10%), both invert=True
        cfg_3c = {
            "mode": "dual_y_combo",
            "title": "Astra3c",
            "categories": ["C1", "C2"],
            "align_zero": True,
            "left_y": {"geom": "line_scatter", "invert": True, "y_headroom_pct": 20.0, "label": "L", "series": [{"name": "L", "y": [20, 80]}]},
            "right_y": {"geom": "line_scatter", "invert": True, "y_headroom_pct": 10.0, "label": "R", "series": [{"name": "R", "y": [10, 50]}]},
        }
        fig_3c = cg.compile_config_to_figure_spec(cfg_3c)
        self.assertAlmostEqual(_zero_frac(fig_3c.panels[0].y1_axis.limits), _zero_frac(fig_3c.panels[0].y2_axis.limits), places=5)

        # Case 3d: Joint solver negative-only vs positive-only / mixed-sign regimes
        nb1, nb2 = ls.align_dual_y_zero_bounds((-50.0, 0.0), (0.0, 50.0))
        self.assertAlmostEqual(_zero_frac(nb1), 0.5, places=5)
        self.assertAlmostEqual(_zero_frac(nb2), 0.5, places=5)
        mb1, mb2 = ls.align_dual_y_zero_bounds((-50.0, 0.0), (-10.0, 50.0))
        self.assertAlmostEqual(_zero_frac(mb1), _zero_frac(mb2), places=5)
        self.assertEqual(mb2, (-10.0, 50.0))

        # Case 3e: Offline preview dual-Y aligns zero even when legend_style="none" & verifies BOTH rendered Matplotlib axes!
        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_r5_plt_") as td:
            cfg_off_dy = {
                **cfg_3b,
                "legend_style": "none",
                "output_dir": td,
            }
            fig_off = cg.compile_config_to_figure_spec(cfg_off_dy)
            qa_snap_dy: dict = {}
            captured_ylims: list[tuple[float, float]] = []
            import matplotlib.pyplot as _mpl_plt

            orig_close = _mpl_plt.close

            def _capture_before_close(fig_arg=None):
                if fig_arg is not None and hasattr(fig_arg, "axes"):
                    for ax_c in fig_arg.axes:
                        captured_ylims.append(tuple(float(v) for v in ax_c.get_ylim()))
                return orig_close(fig_arg)

            with mock.patch.object(_mpl_plt, "close", side_effect=_capture_before_close):
                out_files = plt_off.render_figure_spec_offline_preview(fig_off, Path(td), qa_snapshot=qa_snap_dy)
            self.assertTrue(out_files)
            self.assertEqual(qa_snap_dy.get("preview_fidelity"), "approximate_offline")
            self.assertGreaterEqual(len(captured_ylims), 2)
            mpl_y1, mpl_y2 = captured_ylims[0], captured_ylims[1]
            # Both inverted: mpl_y[0] > mpl_y[1], contains all data, exact matching zero fraction!
            self.assertGreater(mpl_y1[0], mpl_y1[1])
            self.assertGreater(mpl_y2[0], mpl_y2[1])
            self.assertGreaterEqual(mpl_y1[0], 80.0)
            self.assertLessEqual(mpl_y2[1], -10.0)
            self.assertAlmostEqual(_zero_frac(mpl_y1), _zero_frac(mpl_y2), places=5)

        # Round-6 Blocker #1: Micro-scale scientific ranges (1e-6 / 1e-7) MUST preserve full float precision without 6-decimal truncation!
        cfg_micro = {
            "mode": "dual_y_combo",
            "title": "MicroScale",
            "categories": ["C1", "C2"],
            "align_zero": True,
            "left_y": {"geom": "line_scatter", "limits": [-1.4e-6, 4.2e-6], "label": "Current (A)", "series": [{"name": "I", "y": [-1.2e-6, 4.0e-6]}]},
            "right_y": {"geom": "line_scatter", "limits": [-1.0, 3.0], "label": "Potential (V)", "series": [{"name": "V", "y": [-0.8, 2.5]}]},
        }
        fig_micro = cg.compile_config_to_figure_spec(cfg_micro)
        ml1 = fig_micro.panels[0].y1_axis.limits
        ml2 = fig_micro.panels[0].y2_axis.limits
        self.assertAlmostEqual(ml1[0], -1.4e-6, places=12)
        self.assertAlmostEqual(ml1[1], 4.2e-6, places=12)
        self.assertAlmostEqual(_zero_frac(ml1), 0.25, places=6)
        self.assertAlmostEqual(_zero_frac(ml2), 0.25, places=6)

        nano_b1, nano_b2 = ls.align_dual_y_zero_bounds((-1e-7, 3e-7), (-1.0, 3.0))
        self.assertGreater(nano_b1[1] - nano_b1[0], 3.9e-7)
        self.assertAlmostEqual(nano_b1[0], -1e-7, places=14)
        self.assertAlmostEqual(nano_b1[1], 3e-7, places=14)
        self.assertAlmostEqual(_zero_frac(nano_b1), _zero_frac(nano_b2), places=6)

        # Round-6 Blocker #2: Shared Y group (grid 1x2, share_y="all") solves unified y1 across ALL panels with ZERO ERR_SHARED_AXIS_CONFLICT!
        cfg_share_y = {
            "mode": "chart_grammar",
            "title": "SharedYDualY",
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {
                    "panel_id": "P1",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                    "y2_axis": {"label": "R1", "limits": [-10.0, 50.0]},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L1", "x": [1, 2], "y": [10, 90]}]},
                        {"mark": "line", "y_axis": "y2", "series": [{"name": "R1", "x": [1, 2], "y": [-5, 45]}]},
                    ],
                },
                {
                    "panel_id": "P2",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                    "y2_axis": {"label": "R2", "limits": [-25.0, 50.0]},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L2", "x": [1, 2], "y": [20, 80]}]},
                        {"mark": "line", "y_axis": "y2", "series": [{"name": "R2", "x": [1, 2], "y": [-20, 40]}]},
                    ],
                },
            ],
        }
        fig_sy = cg.compile_config_to_figure_spec(cfg_share_y)
        self.assertEqual(fig_sy.panels[0].y1_axis.limits, fig_sy.panels[1].y1_axis.limits)
        self.assertEqual(fig_sy.panels[0].y1_axis.limits, (-50.0, 100.0))
        for p_sy in fig_sy.panels:
            self.assertAlmostEqual(_zero_frac(p_sy.y1_axis.limits), _zero_frac(p_sy.y2_axis.limits), places=6)
        # Re-solving layout MUST NOT raise ERR_SHARED_AXIS_CONFLICT and layout_plan MUST match final unified y1!
        re_plan_sy = ls.solve_figure_layout_inches(fig_sy, ob.get_active_spec())
        self.assertEqual(re_plan_sy.placements[0].y1_plan.limits, (-50.0, 100.0))
        self.assertEqual(re_plan_sy.placements[1].y1_plan.limits, (-50.0, 100.0))
        self.assertEqual(fig_sy.meta["layout_plan"]["placements"][0]["y1_plan"]["limits"], [-50.0, 100.0])

        # Round-6 Blocker #3: Explicit grid 1x1 with auto y2 [-10, 50] & explicit y1 [0, 100] aligns BOTH in LayoutPlan AND in _render_multi_panel_page!
        cfg_grid1x1 = {
            "mode": "chart_grammar",
            "title": "Grid1x1AutoY2",
            "layout": {"type": "grid", "nrows": 1, "ncols": 1},
            "panels": [
                {
                    "panel_id": "P1",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                    "y2_axis": {"label": "Right"},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L", "x": [1, 2], "y": [10, 90]}]},
                        {"mark": "line", "y_axis": "y2", "series": [{"name": "R", "x": [1, 2], "y": [-10.0, 50.0]}]},
                    ],
                }
            ],
        }
        fig_g11 = cg.compile_config_to_figure_spec(cfg_grid1x1)
        plan_g11 = ls.solve_figure_layout_inches(fig_g11, ob.get_active_spec())
        y1_pl_g11 = plan_g11.placements[0].y1_plan.limits
        _, y2_inf_g11 = ornd._infer_panel_xy_bounds(fig_g11.panels[0], y_axis_filter="y2", reserve_top_legend_space=False)
        self.assertLess(y1_pl_g11[0], 0.0, f"LayoutPlan failed to expand y1 for auto y2: {y1_pl_g11}")
        self.assertAlmostEqual(_zero_frac(y1_pl_g11), _zero_frac(y2_inf_g11), places=5)

        # Shared-Y + y_headroom_pct with differing panel data ranges MUST unify cleanly without ERR_SHARED_AXIS_CONFLICT!
        cfg_sy_hr = {
            "mode": "chart_grammar",
            "title": "SharedYHeadroom",
            "y_headroom_pct": 20.0,
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {"panel_id": "A", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y"}, "layers": [{"mark": "line", "series": [{"name": "S1", "x": [1, 2], "y": [0, 100]}]}]},
                {"panel_id": "B", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y"}, "layers": [{"mark": "line", "series": [{"name": "S2", "x": [1, 2], "y": [0, 50]}]}]},
            ],
        }
        fig_sy_hr = cg.compile_config_to_figure_spec(cfg_sy_hr)
        self.assertEqual(fig_sy_hr.panels[0].y1_axis.limits, fig_sy_hr.panels[1].y1_axis.limits)
        self.assertGreaterEqual(fig_sy_hr.panels[0].y1_axis.limits[1], 120.0)

        # Round-7 Blocker #1: Sub-micro auto y2 [-1e-7, 3e-7] MUST NOT collapse to (-0.0, 0.0); [0, 3e-7] vs [0, 6e-7] MUST conflict!
        cfg_g11_nano = {
            "mode": "chart_grammar",
            "title": "Grid1x1NanoY2",
            "layout": {"type": "grid", "nrows": 1, "ncols": 1},
            "panels": [
                {
                    "panel_id": "P1",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                    "y2_axis": {"label": "Nano"},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L", "x": [1, 2], "y": [10, 90]}]},
                        {"mark": "line", "y_axis": "y2", "series": [{"name": "R", "x": [1, 2], "y": [-1e-7, 3e-7]}]},
                    ],
                }
            ],
        }
        fig_g11_n = cg.compile_config_to_figure_spec(cfg_g11_nano)
        plan_g11_n = ls.solve_figure_layout_inches(fig_g11_n, ob.get_active_spec())
        _, y2_inf_n = ornd._infer_panel_xy_bounds(fig_g11_n.panels[0], y_axis_filter="y2", reserve_top_legend_space=False)
        self.assertLessEqual(y2_inf_n[0], -1e-7)
        self.assertGreaterEqual(y2_inf_n[1], 3e-7)
        self.assertAlmostEqual(_zero_frac(plan_g11_n.placements[0].y1_plan.limits), _zero_frac(y2_inf_n), places=5)

        cfg_nano_conflict = {
            "mode": "chart_grammar",
            "title": "NanoConflict",
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {"panel_id": "A", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "limits": [0.0, 3e-7]}, "layers": [{"mark": "line", "series": [{"name": "S1", "x": [1, 2], "y": [0, 2.8e-7]}]}]},
                {"panel_id": "B", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "limits": [0.0, 6e-7]}, "layers": [{"mark": "line", "series": [{"name": "S2", "x": [1, 2], "y": [0, 5.8e-7]}]}]},
            ],
        }
        with self.assertRaisesRegex(ValueError, "ERR_SHARED_AXIS_CONFLICT"):
            cg.compile_config_to_figure_spec(cfg_nano_conflict)

        # Round-7 Blocker #2: Partial headroom on B only MUST NOT clip A [0,100]; explicit A + global headroom & log10 shared-Y MUST NOT conflict!
        cfg_partial_hr = {
            "mode": "chart_grammar",
            "title": "PartialHR",
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {"panel_id": "A", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y"}, "layers": [{"mark": "line", "series": [{"name": "S1", "x": [1, 2], "y": [0, 100]}]}]},
                {"panel_id": "B", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "y_headroom_pct": 20.0}, "layers": [{"mark": "line", "series": [{"name": "S2", "x": [1, 2], "y": [0, 50]}]}]},
            ],
        }
        fig_phr = cg.compile_config_to_figure_spec(cfg_partial_hr)
        self.assertGreaterEqual(fig_phr.panels[0].y1_axis.limits[1], 100.0)
        self.assertEqual(fig_phr.panels[0].y1_axis.limits, fig_phr.panels[1].y1_axis.limits)

        cfg_exp_hr = {
            "mode": "chart_grammar",
            "title": "ExplicitPlusGlobalHR",
            "y_headroom_pct": 20.0,
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {"panel_id": "A", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "limits": [0.0, 150.0]}, "layers": [{"mark": "line", "series": [{"name": "S1", "x": [1, 2], "y": [0, 100]}]}]},
                {"panel_id": "B", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y"}, "layers": [{"mark": "line", "series": [{"name": "S2", "x": [1, 2], "y": [0, 50]}]}]},
            ],
        }
        fig_ehr = cg.compile_config_to_figure_spec(cfg_exp_hr)
        self.assertEqual(fig_ehr.meta["layout_plan"]["placements"][0]["y1_plan"]["limits"], [0.0, 150.0])
        self.assertEqual(fig_ehr.meta["layout_plan"]["placements"][1]["y1_plan"]["limits"], [0.0, 150.0])

        cfg_log_hr = {
            "mode": "chart_grammar",
            "title": "LogSharedHR",
            "y_headroom_pct": 20.0,
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {"panel_id": "A", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "scale": "log10"}, "layers": [{"mark": "line", "series": [{"name": "S1", "x": [1, 2], "y": [1, 100]}]}]},
                {"panel_id": "B", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "scale": "log10"}, "layers": [{"mark": "line", "series": [{"name": "S2", "x": [1, 2], "y": [1, 50]}]}]},
            ],
        }
        fig_lhr = cg.compile_config_to_figure_spec(cfg_log_hr)
        self.assertEqual(fig_lhr.panels[0].y1_axis.limits, fig_lhr.panels[1].y1_axis.limits)

        # Round-7 Blockers #3 & #4 + Suggestion #2: Composite _render_multi_panel_page pre-aligns shared-Y with below-label y2
        # AND records aligned y2 audit targets so validator.audit_rendered_deliverables returns ZERO ERR_RENDER_AXIS_LIMITS!
        cfg_comp_audit = {
            "mode": "chart_grammar",
            "title": "CompDualYAudit",
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {
                    "panel_id": "P1",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                    "y2_axis": {"label": "Right1"},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L1", "x": [1, 2], "y": [10, 90]}]},
                        {"mark": "line", "y_axis": "y2", "show_value_labels": True, "label_placement": "below", "series": [{"name": "R1", "x": [1, 2], "y": [-10.0, 50.0]}]},
                    ],
                },
                {
                    "panel_id": "P2",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                    "y2_axis": {"label": "Right2", "limits": [0.0, 100.0]},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L2", "x": [1, 2], "y": [20, 80]}]},
                        {"mark": "line", "y_axis": "y2", "series": [{"name": "R2", "x": [1, 2], "y": [5.0, 90.0]}]},
                    ],
                },
            ],
        }
        fig_ca = cg.compile_config_to_figure_spec(cfg_comp_audit)
        plan_ca = ls.solve_figure_layout_inches(fig_ca, ob.get_active_spec())

        class _MockGLComp:
            def __init__(self, idx):
                self.idx = idx
                self.xlim = (0.0, 1.0)
                self.ylim = (0.0, 1.0)

            def set_xlim(self, a, b):
                self.xlim = (float(a), float(b))

            def set_ylim(self, a, b):
                self.ylim = (float(a), float(b))

            def lt_exec(self, _cmd):
                pass

            def rescale(self):
                pass

        class _MockGPComp:
            name = "GCompAudit"

            def __init__(self):
                self.layers = [_MockGLComp(1)]

            def __getitem__(self, i):
                return self.layers[i]

            def add_layer(self, *_a, **_k):
                gl_n = _MockGLComp(len(self.layers) + 1)
                self.layers.append(gl_n)
                return gl_n

        mock_gp_c = _MockGPComp()

        class _MockOpComp:
            def new_graph(self, **_k):
                return mock_gp_c

            def new_book(self, *_a, **_k):
                return mock.MagicMock()

            def lt_exec(self, _cmd):
                pass

        def _fake_apply_style(_op, _gp, gl_t, _ln, _pnl, **kw):
            xp = kw.get("x_plan")
            yp = kw.get("y1_plan")
            xb_r = xp.limits if (xp is not None and xp.limits is not None) else (0.0, 3.0)
            yb_r = yp.limits if (yp is not None and yp.limits is not None) else (0.0, 100.0)
            gl_t.set_xlim(xb_r[0], xb_r[1])
            gl_t.set_ylim(yb_r[0], yb_r[1])
            return xb_r, yb_r

        captured_meta: dict = {}

        def _cap_meta(gn, pls, targets):
            captured_meta["panel_layers"] = pls
            captured_meta["axis_targets"] = targets

        with (
            mock.patch.object(ornd.ob, "set_graph_page_inches", return_value=None),
            mock.patch.object(ornd.ob, "activate_layer", return_value=None),
            mock.patch.object(ornd.ob, "get_font_id", return_value=0),
            mock.patch.object(ornd.ob, "style_origin_native_axis_title", return_value=None),
            mock.patch.object(ornd.ob, "sanitize_layer_frames_and_grids", return_value=None),
            mock.patch.object(ornd.ob, "configure_custom_legend", return_value=None),
            mock.patch.object(ornd.ob, "add_page_text_label", return_value=None),
            mock.patch.object(ornd, "_plot_layer_into_glayer", return_value=[]),
            mock.patch.object(ornd, "_apply_single_axis_layer_style", side_effect=_fake_apply_style),
            mock.patch.object(ornd, "_record_graph_render_meta", side_effect=_cap_meta),
        ):
            ornd._render_multi_panel_composite_page(
                _MockOpComp(), fig_ca, "GCompAudit", Path(tempfile.gettempdir()), layout_plan=plan_ca
            )

        # Verify ALL 4 layers: shared y1 (layers 1 & 3) identical AND match their y2 (layers 2 & 4) zero fraction!
        self.assertEqual(len(mock_gp_c.layers), 4)
        self.assertEqual(mock_gp_c.layers[0].ylim, mock_gp_c.layers[2].ylim)
        self.assertAlmostEqual(_zero_frac(mock_gp_c.layers[0].ylim), _zero_frac(mock_gp_c.layers[1].ylim), places=5)
        self.assertAlmostEqual(_zero_frac(mock_gp_c.layers[2].ylim), _zero_frac(mock_gp_c.layers[3].ylim), places=5)
        # Verify synthetic readback passes REAL validator.audit_rendered_deliverables with ZERO ERR_RENDER_AXIS_LIMITS!
        synth_snap = {
            "graphs": [
                {
                    "graph_name": "GCompAudit",
                    "axis_targets": captured_meta["axis_targets"],
                    "layers": [
                        {
                            "layer_num": idx_l + 1,
                            "axes": {
                                "x": {"from": gl_i.xlim[0], "to": gl_i.xlim[1], "scale": "linear"},
                                "y": {"from": gl_i.ylim[0], "to": gl_i.ylim[1], "scale": "linear"},
                            },
                            "visual_objects": [],
                        }
                        for idx_l, gl_i in enumerate(mock_gp_c.layers)
                    ],
                }
            ]
        }
        aud_comp = val_mod.audit_rendered_deliverables(
            [], fig_spec=fig_ca, opju_snapshot=synth_snap, layout_plan=plan_ca, offline_mode=True
        )
        axis_errs = [e for e in (aud_comp.get("blocking_errors") or []) if e.get("code") == "ERR_RENDER_AXIS_LIMITS"]
        self.assertEqual(axis_errs, [], f"Composite dual-Y alignment triggered audit error: {axis_errs}")

        # Round-8 Blocker #2: Verify LayoutPlan limits & major_step match rendered composite bounds BIT-FOR-BIT!
        self.assertEqual(plan_ca.placements[0].y1_plan.limits, mock_gp_c.layers[0].ylim)
        self.assertEqual(plan_ca.placements[1].y1_plan.limits, mock_gp_c.layers[2].ylim)

        # Round-8 Blocker #3 + Suggestion #1 (Negative control): Tampering auto y2 readback MUST trigger ERR_RENDER_AXIS_LIMITS!
        tampered_snap = json.loads(json.dumps(synth_snap))
        tampered_snap["graphs"][0]["layers"][1]["axes"]["y"] = {"from": -10.0, "to": 60.0, "scale": "linear"}
        aud_tampered = val_mod.audit_rendered_deliverables(
            [], fig_spec=fig_ca, opju_snapshot=tampered_snap, layout_plan=plan_ca, offline_mode=True
        )
        tampered_errs = [
            e for e in (aud_tampered.get("blocking_errors") or [])
            if e.get("code") == "ERR_RENDER_AXIS_LIMITS" and e.get("layer_num") == 2
        ]
        self.assertTrue(tampered_errs, f"Tampered auto y2 readback bypassed audit! {aud_tampered}")

        # Round-8 Blocker #1: Large-offset narrow span [1e6, 1e6+0.2] vs [1e6, 1e6+0.4] MUST conflict in layout_solver, chart_grammar, AND validator!
        cfg_offset_conflict = {
            "mode": "chart_grammar",
            "title": "LargeOffsetConflict",
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {"panel_id": "A", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "limits": [1000000.0, 1000000.2]}, "layers": [{"mark": "line", "series": [{"name": "S1", "x": [1, 2], "y": [1000000.05, 1000000.15]}]}]},
                {"panel_id": "B", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "limits": [1000000.0, 1000000.4]}, "layers": [{"mark": "line", "series": [{"name": "S2", "x": [1, 2], "y": [1000000.05, 1000000.39]}]}]},
            ],
        }
        with self.assertRaisesRegex(ValueError, "ERR_SHARED_AXIS_CONFLICT"):
            cg.compile_config_to_figure_spec(cfg_offset_conflict)
        val_off_finds = val_mod.audit_figure_layout(cfg_offset_conflict)
        self.assertTrue(
            any(f.get("level") == "ERROR_LAYOUT_SHARED_AXIS_CONFLICT" for f in val_off_finds),
            f"validator.audit_figure_layout missed large-offset shared-Y conflict: {val_off_finds}",
        )

        # Round-8 Blocker #2 + Suggestion #1: Shared major_step=10 on Panel 1 MUST be preserved in real LabTalk on BOTH Panel 1 & Panel 2!
        cfg_step_shared = {
            "mode": "chart_grammar",
            "title": "SharedStep10",
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {
                    "panel_id": "P1",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0], "major_step": 10.0},
                    "y2_axis": {"label": "R1", "limits": [0.0, 50.0]},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L1", "x": [1, 2], "y": [10, 90]}]},
                        {"mark": "line", "y_axis": "y2", "series": [{"name": "R1", "x": [1, 2], "y": [5, 45]}]},
                    ],
                },
                {
                    "panel_id": "P2",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                    "y2_axis": {"label": "R2", "limits": [0.0, 80.0]},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L2", "x": [1, 2], "y": [20, 80]}]},
                        {"mark": "line", "y_axis": "y2", "series": [{"name": "R2", "x": [1, 2], "y": [10, 70]}]},
                    ],
                },
            ],
        }
        fig_st = cg.compile_config_to_figure_spec(cfg_step_shared)
        plan_st = ls.solve_figure_layout_inches(fig_st, ob.get_active_spec())
        lt_cmds_by_layer: dict[int, list[str]] = {}

        class _MockGLStep:
            def __init__(self, idx):
                self.idx = idx
                self.xlim = (0.0, 1.0)
                self.ylim = (0.0, 1.0)

            def set_xlim(self, a, b):
                self.xlim = (float(a), float(b))

            def set_ylim(self, a, b):
                self.ylim = (float(a), float(b))

            def lt_exec(self, cmd):
                lt_cmds_by_layer.setdefault(self.idx, []).append(str(cmd))

            def rescale(self):
                pass

        class _MockGPStep:
            name = "GSharedStep"

            def __init__(self):
                self.layers = [_MockGLStep(1)]

            def __getitem__(self, i):
                return self.layers[i]

            def add_layer(self, *_a, **_k):
                g = _MockGLStep(len(self.layers) + 1)
                self.layers.append(g)
                return g

        mock_gp_st = _MockGPStep()

        class _MockOpStep:
            def new_graph(self, **_k):
                return mock_gp_st

            def new_book(self, *_a, **_k):
                return mock.MagicMock()

            def lt_exec(self, _cmd):
                pass

        with (
            mock.patch.object(ornd.ob, "set_graph_page_inches", return_value=None),
            mock.patch.object(ornd.ob, "activate_layer", return_value=None),
            mock.patch.object(ornd.ob, "get_font_id", return_value=0),
            mock.patch.object(ornd.ob, "style_origin_native_axis_title", return_value=None),
            mock.patch.object(ornd.ob, "sanitize_layer_frames_and_grids", return_value=None),
            mock.patch.object(ornd.ob, "configure_custom_legend", return_value=None),
            mock.patch.object(ornd.ob, "add_page_text_label", return_value=None),
            mock.patch.object(ornd, "_plot_layer_into_glayer", return_value=[]),
            mock.patch.object(ornd, "_record_graph_render_meta", return_value=None),
        ):
            ornd._render_multi_panel_composite_page(
                _MockOpStep(), fig_st, "GSharedStep", Path(tempfile.gettempdir()), layout_plan=plan_st
            )
        # Real _apply_single_axis_layer_style ran on BOTH Panel 1 (L1) and Panel 2 (L3) -> BOTH MUST emit layer.y.inc=10.0!
        self.assertTrue(any("layer.y.inc=10.0;" in c for c in lt_cmds_by_layer.get(1, [])), lt_cmds_by_layer.get(1))
        self.assertTrue(any("layer.y.inc=10.0;" in c for c in lt_cmds_by_layer.get(3, [])), lt_cmds_by_layer.get(3))

        # Round-9 Blocker #1: Shared log10 [1, 1e6] vs [1e-6, 1e6] AND 1e12-offset [1e12, 1e12+0.2] vs [1e12, 1e12+0.4] MUST conflict!
        cfg_log_conflict = {
            "mode": "chart_grammar",
            "title": "LogSharedConflict",
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {"panel_id": "A", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "scale": "log10", "limits": [1.0, 1e6]}, "layers": [{"mark": "line", "series": [{"name": "S1", "x": [1, 2], "y": [10.0, 1e5]}]}]},
                {"panel_id": "B", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "scale": "log10", "limits": [1e-6, 1e6]}, "layers": [{"mark": "line", "series": [{"name": "S2", "x": [1, 2], "y": [1e-5, 1e5]}]}]},
            ],
        }
        with self.assertRaisesRegex(ValueError, "ERR_SHARED_AXIS_CONFLICT"):
            cg.compile_config_to_figure_spec(cfg_log_conflict)
        self.assertTrue(
            any(f.get("level") == "ERROR_LAYOUT_SHARED_AXIS_CONFLICT" for f in val_mod.audit_figure_layout(cfg_log_conflict))
        )

        cfg_1e12_conflict = {
            "mode": "chart_grammar",
            "title": "Offset1e12Conflict",
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {"panel_id": "A", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "limits": [1e12, 1e12 + 0.2]}, "layers": [{"mark": "line", "series": [{"name": "S1", "x": [1, 2], "y": [1e12 + 0.05, 1e12 + 0.15]}]}]},
                {"panel_id": "B", "x_axis": {"label": "X"}, "y1_axis": {"label": "Y", "limits": [1e12, 1e12 + 0.4]}, "layers": [{"mark": "line", "series": [{"name": "S2", "x": [1, 2], "y": [1e12 + 0.05, 1e12 + 0.39]}]}]},
            ],
        }
        with self.assertRaisesRegex(ValueError, "ERR_SHARED_AXIS_CONFLICT"):
            cg.compile_config_to_figure_spec(cfg_1e12_conflict)
        self.assertTrue(
            any(f.get("level") == "ERROR_LAYOUT_SHARED_AXIS_CONFLICT" for f in val_mod.audit_figure_layout(cfg_1e12_conflict))
        )

        # Round-9 Blocker #2: slope_triangle(axis="y2", value=-15) derived endpoint -14 MUST match between LayoutPlan and renderer!
        cfg_slope_y2 = {
            "mode": "chart_grammar",
            "title": "SlopeY2Parity",
            "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
            "panels": [
                {
                    "panel_id": "P1",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                    "y2_axis": {"label": "R1"},
                    "guides": [{"kind": "slope_triangle", "axis": "y2", "x": 1.0, "x2": 2.0, "y": 1.0, "value": -15.0}],
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L1", "x": [1, 2], "y": [10, 90]}]},
                        {"mark": "line", "y_axis": "y2", "show_value_labels": True, "label_placement": "below", "series": [{"name": "R1", "x": [1, 2], "y": [-13.0, 1.0]}]},
                    ],
                },
                {
                    "panel_id": "P2",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                    "y2_axis": {"label": "R2", "limits": [0.0, 100.0]},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L2", "x": [1, 2], "y": [20, 80]}]},
                        {"mark": "line", "y_axis": "y2", "series": [{"name": "R2", "x": [1, 2], "y": [5, 90]}]},
                    ],
                },
            ],
        }
        fig_sl = cg.compile_config_to_figure_spec(cfg_slope_y2)
        plan_sl = ls.solve_figure_layout_inches(fig_sl, ob.get_active_spec())
        _, y2_inf_sl = ornd._infer_panel_xy_bounds(fig_sl.panels[0], y_axis_filter="y2", reserve_top_legend_space=False)
        self.assertAlmostEqual(_zero_frac(plan_sl.placements[0].y1_plan.limits), _zero_frac(y2_inf_sl), places=5)
        self.assertEqual(plan_sl.placements[0].y1_plan.limits, (-600.0, 100.0))

        # Round-9 Blocker #3: Sub-nanoscale auto y2 [-5e-10, 1.5e-9] tampered to [0, 1.8e-9] MUST fail audit (never swallowed by 1e-9 floor)!
        cfg_subnano = {
            "mode": "chart_grammar",
            "title": "SubNanoAudit",
            "layout": {"type": "grid", "nrows": 1, "ncols": 1},
            "panels": [
                {
                    "panel_id": "P1",
                    "align_zero": True,
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                    "y2_axis": {"label": "SubNano"},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "L", "x": [1, 2], "y": [10, 90]}]},
                        {"mark": "line", "y_axis": "y2", "series": [{"name": "R", "x": [1, 2], "y": [-5e-10, 1.5e-9]}]},
                    ],
                }
            ],
        }
        fig_sn = cg.compile_config_to_figure_spec(cfg_subnano)
        plan_sn = ls.solve_figure_layout_inches(fig_sn, ob.get_active_spec())
        _, y2_sn = ornd._infer_panel_xy_bounds(fig_sn.panels[0], y_axis_filter="y2", reserve_top_legend_space=False)
        self.assertLess(y2_sn[0], -4e-10)
        sn_snap_tampered = {
            "graphs": [
                {
                    "graph_name": "GSubNano",
                    "axis_targets": [
                        {"layer_num": 1, "axis": "x", "scale": "linear", "invert": False, "limits": list(plan_sn.placements[0].x_plan.limits)},
                        {"layer_num": 1, "axis": "y", "scale": "linear", "invert": False, "limits": list(plan_sn.placements[0].y1_plan.limits)},
                        {"layer_num": 2, "axis": "y", "scale": "linear", "invert": False, "limits": list(y2_sn)},
                    ],
                    "layers": [
                        {"layer_num": 1, "axes": {"x": {"from": plan_sn.placements[0].x_plan.limits[0], "to": plan_sn.placements[0].x_plan.limits[1], "scale": "linear"}, "y": {"from": plan_sn.placements[0].y1_plan.limits[0], "to": plan_sn.placements[0].y1_plan.limits[1], "scale": "linear"}}, "visual_objects": []},
                        {"layer_num": 2, "axes": {"x": {"from": 1.0, "to": 2.0, "scale": "linear"}, "y": {"from": 0.0, "to": y2_sn[1], "scale": "linear"}}, "visual_objects": []},
                    ],
                }
            ]
        }
        aud_sn = val_mod.audit_rendered_deliverables([], fig_spec=fig_sn, opju_snapshot=sn_snap_tampered, layout_plan=plan_sn, offline_mode=True)
        sn_errs = [e for e in (aud_sn.get("blocking_errors") or []) if e.get("code") == "ERR_RENDER_AXIS_LIMITS" and e.get("layer_num") == 2]
        self.assertTrue(sn_errs, f"Sub-nanoscale tampered y2=0 bypassed validator audit! {aud_sn}")

    def test_13_full_review_submicro_span_and_chart_grammar_desc_limits(self):
        import origin_theme as ot

        # Blocker #1a: expand_visual_top_headroom_bounds on sub-micro (1e-7) & sub-nano (1e-10) MUST preserve +25% (never +250% via 1e-6 floor)!
        lo_n, hi_n = ls.expand_visual_top_headroom_bounds(0.0, 1e-7, headroom_frac=0.25)
        self.assertAlmostEqual(lo_n, 0.0, places=15)
        self.assertAlmostEqual(hi_n, 1.25e-7, places=15)

        lo_i, hi_i = ls.expand_visual_top_headroom_bounds(0.0, 1e-7, headroom_frac=0.25, invert=True)
        self.assertAlmostEqual(lo_i, -2.5e-8, places=15)
        self.assertAlmostEqual(hi_i, 1e-7, places=15)

        lo_m, hi_m = ls.expand_visual_top_headroom_bounds(1e-7, 0.0, headroom_frac=0.25)
        self.assertAlmostEqual(lo_m, 1e-7, places=15)
        self.assertAlmostEqual(hi_m, -2.5e-8, places=15)

        # Blocker #1b: compute_quantitative_y_nice_bounds on negative sub-micro bar [-1e-7, 0.5e-7] MUST NOT blow up via 1e-6 floor!
        fig_nb = cg.compile_config_to_figure_spec(
            {
                "mode": "chart_grammar",
                "title": "SubMicroNegBar",
                "x_axis": {"label": "Cat", "axis_kind": "categorical", "categories": ["A", "B"]},
                "y_axis": {"label": "Val"},
                "layers": [{"mark": "bar_grouped_gradient", "series": [{"name": "S1", "x": [1, 2], "y": [-1e-7, 0.5e-7]}]}],
            }
        )
        ylo_nb, yhi_nb = ls.compute_quantitative_y_nice_bounds(fig_nb.panels[0], "y1", -1e-7, 0.5e-7)
        self.assertGreater(ylo_nb, -1.8e-7, f"Negative sub-micro bar blew up lower bound: {(ylo_nb, yhi_nb)}")
        self.assertLessEqual(ylo_nb, -1e-7)
        self.assertGreaterEqual(yhi_nb, 0.5e-7)

        # Blocker #1c: sig_bracket on 1e-7 scale MUST NOT blow up via 1e-6 floor!
        fig_sb = cg.compile_config_to_figure_spec(
            {
                "mode": "chart_grammar",
                "title": "SubMicroSigBracket",
                "x_axis": {"label": "Cat", "axis_kind": "categorical", "categories": ["A", "B"]},
                "y_axis": {"label": "Val"},
                "guides": [{"kind": "sig_bracket", "axis": "y1", "x": 1.0, "x2": 2.0, "value": 1e-7, "label": "*"}],
                "layers": [{"mark": "bar_grouped_gradient", "series": [{"name": "S1", "x": [1, 2], "y": [0.4e-7, 0.8e-7]}]}],
            }
        )
        _, (_, sb_ymax) = ls.compute_panel_data_bounds(fig_sb.panels[0], "y1")
        self.assertLess(sb_ymax, 1.5e-7, f"sig_bracket blew up 1e-7 data bound: {sb_ymax}")

        # Blocker #1d: chart_grammar y_headroom_pct=25 on sub-nano [0, 1e-10] (normal & inverted) MUST NOT blow up 10x via 1e-9 floor!
        for inv_flag in (False, True):
            fig_hr10 = cg.compile_config_to_figure_spec(
                {
                    "mode": "chart_grammar",
                    "title": f"SubNanoHR_{inv_flag}",
                    "y_headroom_pct": 25.0,
                    "x_axis": {"label": "X"},
                    "y_axis": {"label": "I", "invert": inv_flag},
                    "layers": [{"mark": "line", "series": [{"name": "S", "x": [1, 2], "y": [0.0, 1e-10]}]}],
                }
            )
            l0, l1 = fig_hr10.panels[0].y1_axis.limits
            self.assertLess(l1 - l0, 2.0e-10, f"Sub-nano y_headroom_pct blew up (invert={inv_flag}): {(l0, l1)}")

        # Stock observation + Suggestion #5: origin_theme.compute_nice_axis_range preserves 1e-10 AND 1e-17 scales cleanly!
        r_1e10 = ot.compute_nice_axis_range(0.0, 1e-10)
        self.assertLess(r_1e10["to"] - r_1e10["from"], 2.0e-10, r_1e10)
        r_1e17 = ot.compute_nice_axis_range(-1e-17, 3e-17)
        self.assertLess(r_1e17["from"], 0.0, r_1e17)
        self.assertGreater(r_1e17["to"], 2.9e-17, r_1e17)

        # Blocker #2: General mode="chart_grammar" MUST derive invert=True from descending limits BEFORE single-side align_zero check!
        cfg_cg_single_desc = {
            "mode": "chart_grammar",
            "title": "CGDescSingleSide",
            "align_zero": True,
            "x_axis": {"label": "X"},
            "y1_axis": {"label": "L", "limits": [100.0, 0.0]},
            "y2_axis": {"label": "R", "limits": [0.0, 50.0]},
            "layers": [
                {"mark": "line", "y_axis": "y1", "series": [{"name": "L", "x": [1, 2], "y": [10, 90]}]},
                {"mark": "line", "y_axis": "y2", "series": [{"name": "R", "x": [1, 2], "y": [5, 45]}]},
            ],
        }
        with self.assertRaisesRegex(ValueError, "align_zero"):
            cg.compile_config_to_figure_spec(cfg_cg_single_desc)

        # Default (no explicit align_zero) with single-side descending limits derives y1.invert=True & disables align_zero!
        cfg_cg_desc_default = {k: v for k, v in cfg_cg_single_desc.items() if k != "align_zero"}
        fig_cg_def = cg.compile_config_to_figure_spec(cfg_cg_desc_default)
        self.assertTrue(fig_cg_def.panels[0].y1_axis.invert)
        self.assertFalse(fig_cg_def.panels[0].y2_axis.invert)
        self.assertFalse(fig_cg_def.panels[0].align_zero)

        # Both sides descending in general mode="chart_grammar" with align_zero=True derives invert=True on BOTH & aligns zero!
        cfg_cg_both_desc = {
            "mode": "chart_grammar",
            "title": "CGDescBoth",
            "align_zero": True,
            "x_axis": {"label": "X"},
            "y1_axis": {"label": "L", "limits": [100.0, 10.0]},
            "y2_axis": {"label": "R", "limits": [50.0, 5.0]},
            "layers": [
                {"mark": "line", "y_axis": "y1", "series": [{"name": "L", "x": [1, 2], "y": [20, 80]}]},
                {"mark": "line", "y_axis": "y2", "series": [{"name": "R", "x": [1, 2], "y": [10, 40]}]},
            ],
        }
        fig_cg_both = cg.compile_config_to_figure_spec(cfg_cg_both_desc)
        self.assertTrue(fig_cg_both.panels[0].y1_axis.invert)
        self.assertTrue(fig_cg_both.panels[0].y2_axis.invert)
        self.assertTrue(fig_cg_both.panels[0].align_zero)
        self.assertEqual(fig_cg_both.panels[0].y1_axis.limits, (100.0, 0.0))
        self.assertEqual(fig_cg_both.panels[0].y2_axis.limits, (50.0, 0.0))

        # Round-2 Full-Review Blocker #1: bubble_4d on sub-unit [0, 0.1] and sub-micro [0, 1e-7] MUST NOT inflate via 1.0 floor!
        for scale_max in (0.1, 1e-7):
            fig_b4d = cg.compile_config_to_figure_spec(
                {
                    "mode": "chart_grammar",
                    "title": f"Bubble4D_{scale_max}",
                    "x_axis": {"label": "X"},
                    "y_axis": {"label": "Y"},
                    "layers": [
                        {
                            "mark": "bubble_4d",
                            "series": [
                                {
                                    "name": "B1",
                                    "x": [0.0, scale_max],
                                    "y": [0.0, scale_max],
                                    "meta": {"size": [10.0, 20.0], "color_val": [1.0, 2.0]},
                                }
                            ],
                        }
                    ],
                }
            )
            (bx_lo, bx_hi), (by_lo, by_hi) = ls.compute_panel_data_bounds(fig_b4d.panels[0], "y1")
            self.assertAlmostEqual(bx_lo, -0.08 * scale_max, delta=1e-12 * scale_max)
            self.assertAlmostEqual(bx_hi, 1.08 * scale_max, delta=1e-12 * scale_max)
            self.assertAlmostEqual(by_lo, -0.08 * scale_max, delta=1e-12 * scale_max)
            self.assertAlmostEqual(by_hi, 1.08 * scale_max, delta=1e-12 * scale_max)
            ox_b, oy_b = ornd._infer_panel_xy_bounds(fig_b4d.panels[0], y_axis_filter="y1", reserve_top_legend_space=False)
            self.assertLess(ox_b[1] - ox_b[0], 2.5 * scale_max, f"Renderer bubble_4d X blew up: {ox_b}")
            self.assertLess(oy_b[1] - oy_b[0], 2.5 * scale_max, f"Renderer bubble_4d Y blew up: {oy_b}")

        # Constant sub-micro zero-span data (1e-7) MUST scale by magnitude rather than +1.0!
        ylo_const, yhi_const = ls.compute_quantitative_y_nice_bounds(fig_nb.panels[0], "y1", 1e-7, 1e-7)
        self.assertLess(yhi_const - ylo_const, 5e-7, f"Constant 1e-7 data blew up to +1.0: {(ylo_const, yhi_const)}")

        # Unified _validate_limits_pair rejects None element cleanly with ValueError (not TypeError)!
        with self.assertRaisesRegex(ValueError, "y1_axis.limits"):
            cg.compile_config_to_figure_spec(
                {
                    "mode": "chart_grammar",
                    "title": "NoneLimit",
                    "x_axis": {"label": "X"},
                    "y1_axis": {"label": "L", "limits": [None, 10.0]},
                    "layers": [{"mark": "line", "series": [{"name": "L", "x": [1, 2], "y": [1, 2]}]}],
                }
            )


class TestV973LiveOriginConvergence(unittest.TestCase):
    """Host live OriginPro 2024 gate validating inverted-Y headroom, sync-layout --panel-map, and UFF telemetry."""

    def test_08_live_compose_sync_panel_map_and_uff_guard_telemetry(self):
        if os.name != "nt":
            self.skipTest("Windows-only live OriginPro test")
        if not oc.detect_installed_origins().get("ready_for_native_run"):
            self.skipTest("OriginPro not available on host")
        inv_pre = oc.inspect_origin_process_inventory()
        if inv_pre.status != "complete" or inv_pre.processes:
            self.skipTest(f"OriginPro currently running (pids={sorted(inv_pre.pids)}); skipping exclusive live gate.")

        with tempfile.TemporaryDirectory(prefix="sciorigin_v973_live_") as td:
            base = Path(td)
            # 1. Build 2 single-panel source .opju files (one with inverted Y + y_headroom_pct + interior_top!)
            fig_a = cg.compile_config_to_figure_spec(
                {
                    "mode": "chart_grammar",
                    "title": "V973_InvY_Depth",
                    "output_dir": str(base / "src_a"),
                    "journal_spec": "nature_single_89mm",
                    "legend_style": "interior_top",
                    "y_headroom_pct": 20.0,
                    "x_axis": {"label": "Conc", "unit": "mmol/L"},
                    "y_axis": {"label": "Depth", "unit": "m", "invert": True},
                    "layers": [
                        {
                            "mark": "line_scatter",
                            "series": [
                                {"name": "Site A", "x": [1.0, 2.0, 3.0, 4.0], "y": [0.0, 25.0, 60.0, 100.0]},
                                {"name": "Site B", "x": [1.0, 2.0, 3.0, 4.0], "y": [5.0, 30.0, 55.0, 95.0]},
                            ],
                        }
                    ],
                }
            )
            res_a = ornd.render_figure_spec_origin(fig_a, base / "src_a")
            self.assertTrue(Path(res_a["opju"]).is_file())
            self.assertEqual(res_a["origin_compat"]["uff_hygiene_guard"]["status"], "restored")

            fig_b = cg.compile_config_to_figure_spec(
                {
                    "mode": "chart_grammar",
                    "title": "V973_NormalY",
                    "output_dir": str(base / "src_b"),
                    "journal_spec": "nature_single_89mm",
                    "x_axis": {"label": "Time", "unit": "h"},
                    "y_axis": {"label": "Signal", "unit": "a.u."},
                    "layers": [
                        {"mark": "line", "series": [{"name": "Run 1", "x": [0, 1, 2, 3], "y": [1.0, 3.2, 5.1, 4.8]}]}
                    ],
                }
            )
            res_b = ornd.render_figure_spec_origin(fig_b, base / "src_b")
            self.assertTrue(Path(res_b["opju"]).is_file())

            # 2. Compose reference plate (Panel_A, Panel_B) & target plate with partial overlap (Panel_B, Panel_C)!
            comp_ref = ono.compose_figure_origin(
                {
                    "mode": "compose_figure",
                    "title": "V973_RefPlate",
                    "output_dir": str(base / "comp_ref"),
                    "journal_spec": "nature_double_183mm",
                    "canvas": {"width_mm": 183.0, "height_mm": 75.0, "margin_mm": 2.0, "gap_x_mm": 3.0, "gap_y_mm": 3.0},
                    "layout": {"type": "grid", "rows": 1, "cols": 2},
                    "panel_tags": {"enabled": True, "auto": True, "style": "paren_lower"},
                    "panels": [
                        {"panel_id": "Panel_A", "kind": "opju_graph", "source_opju": res_a["opju"], "graph_index": 0, "row": 0, "col": 0},
                        {"panel_id": "Panel_B", "kind": "opju_graph", "source_opju": res_b["opju"], "graph_index": 0, "row": 0, "col": 1},
                    ],
                },
                base / "comp_ref",
            )
            self.assertEqual(comp_ref["status"], "ok", comp_ref)
            self.assertEqual(comp_ref["compose_receipt"]["layout_backend_used"], "emf_free_direct")
            self.assertEqual(comp_ref["compose_receipt"]["layout_backend_reason"], "auto_emf_free_supported")
            self.assertEqual(comp_ref["origin_compat"]["uff_hygiene_guard"]["status"], "restored")

            comp_tgt = ono.compose_figure_origin(
                {
                    "mode": "compose_figure",
                    "title": "V973_TgtPlate",
                    "output_dir": str(base / "comp_tgt"),
                    "journal_spec": "nature_double_183mm",
                    "canvas": {"width_mm": 183.0, "height_mm": 75.0, "margin_mm": 2.0, "gap_x_mm": 3.0, "gap_y_mm": 3.0},
                    "layout": {"type": "grid", "rows": 1, "cols": 2},
                    "panel_tags": {"enabled": True, "auto": True, "style": "paren_lower"},
                    "panels": [
                        {"panel_id": "Panel_B", "kind": "opju_graph", "source_opju": res_b["opju"], "graph_index": 0, "row": 0, "col": 0},
                        {"panel_id": "Panel_C", "kind": "opju_graph", "source_opju": res_a["opju"], "graph_index": 0, "row": 0, "col": 1},
                    ],
                },
                base / "comp_tgt",
            )
            self.assertEqual(comp_tgt["status"], "ok", comp_tgt)

            # 3. Sync without --panel-map on partial overlap (Panel_A, Panel_B -> Panel_B, Panel_C) MUST fail closed!
            bad_sync = ono.sync_compose_layout(comp_ref["opju"], comp_tgt["opju"], output_opju=base / "synced_bad.opju")
            self.assertEqual(bad_sync["status"], "error")
            self.assertEqual(bad_sync["error_code"], "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING")
            self.assertFalse(bad_sync["opju_committed"])
            self.assertFalse((base / "synced_bad.opju").exists())

            # 4. Sync WITH explicit 1:1 panel_map succeeds cleanly & re-exports via unified backend!
            # Note: compose_figure names layout objects `Panel_<panel_id>` -> inspect exact names from snapshot
            ref_objs = [o["name"] for o in comp_ref["opju_snapshot"]["layouts"][0]["objects"] if o.get("kind") == "graph"]
            tgt_objs = [o["name"] for o in comp_tgt["opju_snapshot"]["layouts"][0]["objects"] if o.get("kind") == "graph"]
            t_b = next(n for n in tgt_objs if "panel_b" in n.lower())
            t_c = next(n for n in tgt_objs if "panel_c" in n.lower())
            r_a = next(n for n in ref_objs if "panel_a" in n.lower())
            r_b = next(n for n in ref_objs if "panel_b" in n.lower())

            good_sync = ono.sync_compose_layout(
                comp_ref["opju"],
                comp_tgt["opju"],
                output_opju=base / "synced_ok.opju",
                panel_map={t_b: r_b, t_c: r_a},
                export_output=base / "synced_ok.tif",
                dpi=300,
            )
            self.assertEqual(good_sync["status"], "success", good_sync)
            self.assertTrue(good_sync["opju_committed"])
            self.assertFalse(good_sync["export_failed"])
            self.assertEqual(good_sync["mapping_mode"], "explicit")
            self.assertEqual(good_sync["export"]["layout_backend_used"], "emf_free_direct")
            self.assertEqual(good_sync["export"]["layout_backend_reason"], "auto_emf_free_supported")
            self.assertEqual(good_sync["uff_hygiene_guard"]["status"], "restored")
            self.assertTrue((base / "synced_ok.opju").is_file())
            self.assertTrue((base / "synced_ok.tif").is_file())

            # Suggestion: Verify inverted-Y readback limits on src_a AND swapped Panel/Tag rects on synced_ok.opju!
            src_a_ax_y = res_a["opju_snapshot"]["graphs"][0]["layers"][0]["axes"]["y"]
            self.assertGreater(src_a_ax_y["from"], src_a_ax_y["to"], f"Live src_a Y axis not inverted: {src_a_ax_y}")
            self.assertLess(src_a_ax_y["to"], -5.0, f"Live src_a inverted Y missing visual-top headroom: {src_a_ax_y}")
            self.assertEqual(good_sync["tag_mapping_mode"], "explicit")
            self.assertEqual(good_sync["tags_synced"], 2)
            p_map_applied = {m["target"]: m["from"] for m in good_sync["panel_mappings"]}
            self.assertEqual(p_map_applied, {t_b: r_b, t_c: r_a})
            tag_rects = [tuple(m["rect_lu"]) for m in good_sync["tag_mappings"]]
            self.assertEqual(len(set(tag_rects)), 2, f"Swapped tags collapsed to same rect: {good_sync['tag_mappings']}")

            # Round-3 Suggestion #1: Reopen synced_ok.opju on disk and verify actual LayoutPage panel & tag rects match reference!
            ref_objs_by_nm = {o["name"]: o["rect_lu"] for o in comp_ref["opju_snapshot"]["layouts"][0]["objects"]}
            ref_tag_a = next(n for n in ref_objs_by_nm if n.lower().startswith("tag_") and "panel_a" in n.lower())
            ref_tag_b = next(n for n in ref_objs_by_nm if n.lower().startswith("tag_") and "panel_b" in n.lower())
            oc_verify_dir = base / "oc_reopen"
            oc_verify_dir.mkdir(parents=True, exist_ok=True)
            with ob.origin_session() as op_chk:
                ob.open_working_project(op_chk, base / "synced_ok.opju", readonly=True)
                oc.ensure_compose_oc_loaded(op_chk, oc_verify_dir)
                reopen_lays = ob.list_layout_pages_in_project(op_chk, oc_verify_dir)
                reopen_snap = ob.dump_layout_page_state(op_chk, reopen_lays[0], oc_verify_dir)
            reopen_by_nm = {o["name"]: o["rect_lu"] for o in reopen_snap["objects"]}
            tgt_tag_b = next(n for n in reopen_by_nm if n.lower().startswith("tag_") and "panel_b" in n.lower())
            tgt_tag_c = next(n for n in reopen_by_nm if n.lower().startswith("tag_") and "panel_c" in n.lower())
            for got_k, exp_k in ((t_b, r_b), (t_c, r_a)):
                got_r = reopen_by_nm[got_k]
                exp_r = ref_objs_by_nm[exp_k]
                for idx_c in range(4):
                    self.assertLessEqual(
                        abs(int(got_r[idx_c]) - int(exp_r[idx_c])),
                        4,
                        f"Reopened on-disk panel rect mismatch for {got_k} <- {exp_k}: got={got_r}, exp={exp_r}",
                    )
            for got_k, exp_k in ((tgt_tag_b, ref_tag_b), (tgt_tag_c, ref_tag_a)):
                got_r = reopen_by_nm[got_k]
                exp_r = ref_objs_by_nm[exp_k]
                # Tag (x, y) anchor must match reference within <=4 LU; text bbox width/height auto-fits glyph ("(a)" vs "(b)").
                for idx_c in range(2):
                    self.assertLessEqual(
                        abs(int(got_r[idx_c]) - int(exp_r[idx_c])),
                        4,
                        f"Reopened on-disk tag anchor mismatch for {got_k} <- {exp_k}: got={got_r}, exp={exp_r}",
                    )
                self.assertLessEqual(abs(int(got_r[2]) - int(exp_r[2])), 30, f"Tag width drift: {got_r} vs {exp_r}")
                self.assertLessEqual(abs(int(got_r[3]) - int(exp_r[3])), 15, f"Tag height drift: {got_r} vs {exp_r}")

            # Live OriginPro proof for Blocker #4a: single-axis inverted bar_stacked_100pct preserves (100 -> negative headroom)!
            fig_inv100_live = cg.compile_config_to_figure_spec(
                {
                    "mode": "chart_grammar",
                    "title": "V973_Inv100Stack",
                    "output_dir": str(base / "src_inv100"),
                    "journal_spec": "nature_single_89mm",
                    "legend_style": "interior_top",
                    "x_axis": {"label": "Sample", "axis_kind": "categorical", "categories": ["S1", "S2"]},
                    "y_axis": {"label": "Composition", "unit": "%", "invert": True},
                    "layers": [
                        {
                            "mark": "bar_stacked_100pct",
                            "series": [
                                {"name": "Phase A", "x": [1, 2], "y": [35, 65]},
                                {"name": "Phase B", "x": [1, 2], "y": [65, 35]},
                            ],
                        }
                    ],
                }
            )
            res_inv100 = ornd.render_figure_spec_origin(fig_inv100_live, base / "src_inv100")
            self.assertTrue(Path(res_inv100["opju"]).is_file())
            self.assertEqual(res_inv100["origin_compat"]["uff_hygiene_guard"]["status"], "restored")
            inv100_y = res_inv100["opju_snapshot"]["graphs"][0]["layers"][0]["axes"]["y"]
            self.assertGreater(inv100_y["from"], inv100_y["to"], f"Live inverted 100% stack overwritten: {inv100_y}")
            self.assertLess(inv100_y["to"], -5.0, f"Live inverted 100% stack missing visual-top headroom: {inv100_y}")

            # Verify live dual-Y inverted plot renders cleanly with aligned zero lines & zero UFF drift (Suggestion #2)
            fig_dual = cg.compile_config_to_figure_spec(
                {
                    "mode": "chart_grammar",
                    "title": "V973_DualY_Inv",
                    "output_dir": str(base / "src_dual"),
                    "journal_spec": "nature_single_89mm",
                    "legend_style": "interior_top",
                    "align_zero": True,
                    "x_axis": {"label": "Step"},
                    "y1_axis": {"label": "Depth", "invert": True},
                    "y2_axis": {"label": "Temp", "invert": True},
                    "layers": [
                        {"mark": "line", "y_axis": "y1", "series": [{"name": "D1", "x": [1, 2, 3], "y": [0, 40, 100]}]},
                        {"mark": "line", "y_axis": "y2", "series": [{"name": "T1", "x": [1, 2, 3], "y": [10, 25, 50]}]},
                    ],
                }
            )
            res_dual = ornd.render_figure_spec_origin(fig_dual, base / "src_dual")
            self.assertTrue(Path(res_dual["opju"]).is_file())
            self.assertEqual(res_dual["origin_compat"]["uff_hygiene_guard"]["status"], "restored")
            dual_layers = res_dual["opju_snapshot"]["graphs"][0]["layers"]
            self.assertGreaterEqual(len(dual_layers), 2)
            y1_ax_live = dual_layers[0]["axes"]["y"]
            y2_ax_live = dual_layers[1]["axes"]["y"]
            self.assertGreater(y1_ax_live["from"], y1_ax_live["to"])
            self.assertGreater(y2_ax_live["from"], y2_ax_live["to"])
            self.assertLessEqual(y1_ax_live["to"], 0.0)
            self.assertGreaterEqual(y1_ax_live["from"], 100.0)
            self.assertLessEqual(y2_ax_live["to"], 0.0)
            self.assertGreaterEqual(y2_ax_live["from"], 50.0)
            zf1_live = (0.0 - y1_ax_live["to"]) / (y1_ax_live["from"] - y1_ax_live["to"])
            zf2_live = (0.0 - y2_ax_live["to"]) / (y2_ax_live["from"] - y2_ax_live["to"])
            self.assertAlmostEqual(
                zf1_live,
                zf2_live,
                places=3,
                msg=f"Live OriginPro dual-Y zero lines misaligned: y1={y1_ax_live} ({zf1_live:.4f}), y2={y2_ax_live} ({zf2_live:.4f})",
            )

            # Live OriginPro 2024 composite dual-Y (grid 1x2, share_y="all") + real audit_rendered_deliverables!
            fig_comp_live = cg.compile_config_to_figure_spec(
                {
                    "mode": "chart_grammar",
                    "title": "V973_CompDualY_Live",
                    "output_dir": str(base / "src_comp_dy"),
                    "journal_spec": "nature_double_183mm",
                    "layout": {"type": "grid", "nrows": 1, "ncols": 2, "share_y": "all"},
                    "panels": [
                        {
                            "panel_id": "P1",
                            "align_zero": True,
                            "x_axis": {"label": "Time", "unit": "h"},
                            "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                            "y2_axis": {"label": "Right A"},
                            "layers": [
                                {"mark": "line", "y_axis": "y1", "series": [{"name": "L1", "x": [1, 2, 3], "y": [10, 50, 90]}]},
                                {"mark": "line", "y_axis": "y2", "series": [{"name": "R1", "x": [1, 2, 3], "y": [-10.0, 20.0, 50.0]}]},
                            ],
                        },
                        {
                            "panel_id": "P2",
                            "align_zero": True,
                            "x_axis": {"label": "Time", "unit": "h"},
                            "y1_axis": {"label": "Left", "limits": [0.0, 100.0]},
                            "y2_axis": {"label": "Right B", "limits": [0.0, 100.0]},
                            "layers": [
                                {"mark": "line", "y_axis": "y1", "series": [{"name": "L2", "x": [1, 2, 3], "y": [20, 60, 80]}]},
                                {"mark": "line", "y_axis": "y2", "series": [{"name": "R2", "x": [1, 2, 3], "y": [10.0, 45.0, 85.0]}]},
                            ],
                        },
                    ],
                }
            )
            plan_comp_live = ls.solve_figure_layout_inches(fig_comp_live, ob.get_active_spec())
            res_comp_live = ornd.render_figure_spec_origin(fig_comp_live, base / "src_comp_dy")
            self.assertTrue(Path(res_comp_live["opju"]).is_file())
            self.assertEqual(res_comp_live["origin_compat"]["uff_hygiene_guard"]["status"], "restored")
            comp_lyrs = res_comp_live["opju_snapshot"]["graphs"][0]["layers"]
            self.assertGreaterEqual(len(comp_lyrs), 4)
            cy1_a = comp_lyrs[0]["axes"]["y"]
            cy2_a = comp_lyrs[1]["axes"]["y"]
            cy1_b = comp_lyrs[2]["axes"]["y"]
            cy2_b = comp_lyrs[3]["axes"]["y"]
            self.assertAlmostEqual(cy1_a["from"], cy1_b["from"], places=2)
            self.assertAlmostEqual(cy1_a["to"], cy1_b["to"], places=2)
            zfa1 = (0.0 - cy1_a["from"]) / (cy1_a["to"] - cy1_a["from"])
            zfa2 = (0.0 - cy2_a["from"]) / (cy2_a["to"] - cy2_a["from"])
            zfb1 = (0.0 - cy1_b["from"]) / (cy1_b["to"] - cy1_b["from"])
            zfb2 = (0.0 - cy2_b["from"]) / (cy2_b["to"] - cy2_b["from"])
            self.assertAlmostEqual(zfa1, zfa2, places=3)
            self.assertAlmostEqual(zfb1, zfb2, places=3)
            aud_comp_live = val_mod.audit_rendered_deliverables(
                res_comp_live["all_exported_files"],
                fig_spec=fig_comp_live,
                opju_snapshot=res_comp_live["opju_snapshot"],
                layout_plan=plan_comp_live,
                offline_mode=False,
            )
            comp_lim_errs = [
                e for e in (aud_comp_live.get("blocking_errors") or []) if e.get("code") == "ERR_RENDER_AXIS_LIMITS"
            ]
            self.assertEqual(comp_lim_errs, [], f"Live composite dual-Y failed axis audit: {comp_lim_errs}")


if __name__ == "__main__":
    unittest.main()
