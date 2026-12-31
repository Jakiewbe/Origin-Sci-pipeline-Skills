"""OriginSci v9.5.0 Track A tests: Native Objects, Real Legend Readback, WYSIWYG Shield,
Native Editable Compose Tags, Colorbar/Bar/Categorical Hardening, and Edit-Engine Parity.

Run offline only:
    SCIO_SKIP_LIVE=1 python -B -m unittest tests/test_v95_native_objects.py -v
Run full (offline + live OriginPro 2024 COM):
    python -B -m unittest tests/test_v95_native_objects.py -v
"""
from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import chart_grammar as cg
import origin_builder as ob
import origin_compat as oc
import origin_domain_builders as odb
import origin_edit_engine as oee
import origin_native_ops as ono
import origin_project_io as pio
import origin_renderer as ordr
import origin_theme as ot


def _has_originpro() -> bool:
    if os.environ.get("SCIO_SKIP_LIVE", "").strip().lower() in ("1", "true", "yes"):
        return False
    return importlib.util.find_spec("originpro") is not None


def _get_origin64_pids() -> list[int]:
    if os.name != "nt":
        return []
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-Process Origin64 -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id",
            ],
            text=True,
            timeout=15,
        )
        return sorted(int(line.strip()) for line in out.splitlines() if line.strip().isdigit())
    except Exception:
        return []


class TestV95NativeObjectsOffline(unittest.TestCase):
    """Fast deterministic unit tests for v9.5 native object geometry, shield gating, and edit parity."""

    def test_01_needs_com_text_shield_capability_gate(self):
        c_true = types.SimpleNamespace(needs_com_text_shield=True)
        c_false = types.SimpleNamespace(needs_com_text_shield=False)
        c_default = types.SimpleNamespace()
        self.assertTrue(ob._needs_com_text_shield(c_true))
        self.assertFalse(ob._needs_com_text_shield(c_false))
        self.assertTrue(ob._needs_com_text_shield(c_default))

        # Verify export_origin_publication_figures skips shield when needs_com_text_shield=False
        with tempfile.TemporaryDirectory(prefix="v95_shield_gate_") as td:
            gp_fake = types.SimpleNamespace(name="G1", obj=types.SimpleNamespace(Units=0, Width=7.2, Height=4.8))
            op_fake = types.SimpleNamespace(lt_exec=lambda _s: None)
            shield_entered = {"called": False}

            from contextlib import contextmanager

            @contextmanager
            def _fake_shield(*_a, **_kw):
                shield_entered["called"] = True
                yield

            with (
                mock.patch.object(oc, "get_session_capabilities", return_value=c_false),
                mock.patch.object(ob, "_shield_native_grobj_texts_for_com_export", side_effect=_fake_shield),
                mock.patch.object(oc, "safe_expgraph_tif_and_png", return_value={"png": str(Path(td) / "x.png")}),
            ):
                ob.export_origin_publication_figures(
                    op_fake,
                    gp_fake,
                    td,
                    "gate_test",
                    export_tif=False,
                    export_png=True,
                    make_qa_preview=False,
                    prepare_page="preserve",
                )
            self.assertFalse(shield_entered["called"])

    def test_02_compute_real_measured_legend_placement_centering_and_clamping(self):
        # Forensics regression case: real horizontal legend width = 54.82% inside frame [12.0%, 10.0%, 70.21%, 74.0%]
        frame = (12.0, 10.0, 70.21, 74.0)
        left_p, top_p = ob.compute_real_measured_legend_placement(
            real_w_pct=54.82,
            real_h_pct=4.2,
            frame_rect_pct=frame,
            pos_mode="interior_top",
            horizontal=True,
            is_interior_leg=True,
            is_grid_hdr=False,
            is_shared_band=False,
            use_explicit_rect=False,
        )
        # Centered at 12.0 + 35.105 = 47.105 -> left = 47.105 - 27.41 = 19.695 -> right = 74.515 <= 82.21!
        self.assertGreaterEqual(left_p, frame[0] + 1.2)
        self.assertLessEqual(left_p + 54.82, frame[0] + frame[2] - 1.2)
        self.assertAlmostEqual(left_p + 0.5 * 54.82, frame[0] + 0.5 * frame[2], delta=0.05)
        self.assertGreaterEqual(top_p, frame[1] + 1.0)
        self.assertLessEqual(top_p + 4.2, frame[1] + frame[3] - 1.0)

        # Corner vertical placements stay strictly inside interior frame
        for pm in ("corner_upper_left", "corner_upper_right", "corner_lower_left", "corner_lower_right"):
            lx, ty = ob.compute_real_measured_legend_placement(
                real_w_pct=24.0,
                real_h_pct=16.0,
                frame_rect_pct=frame,
                pos_mode=pm,
                horizontal=False,
                is_interior_leg=True,
                is_grid_hdr=False,
                is_shared_band=False,
                use_explicit_rect=False,
            )
            self.assertGreaterEqual(lx, frame[0] + 1.2, pm)
            self.assertLessEqual(lx + 24.0, frame[0] + frame[2] - 1.2, pm)
            self.assertGreaterEqual(ty, frame[1] + 1.0, pm)
            self.assertLessEqual(ty + 16.0, frame[1] + frame[3] - 1.0, pm)

        # Narrow secondary panel (e.g., PDOS w_p=27%, Origin under-reported Legend.width=6.45%):
        # right-anchored vertical legend must keep >= 1.6% margin even after ~1.25x visual swatch width.
        narrow = (69.5, 9.9, 27.0, 68.8)
        lx_n, _ty_n = ob.compute_real_measured_legend_placement(
            real_w_pct=6.45,
            real_h_pct=15.0,
            frame_rect_pct=narrow,
            pos_mode="corner_lower_right",
            horizontal=False,
            is_interior_leg=True,
            is_grid_hdr=False,
            is_shared_band=False,
            use_explicit_rect=False,
        )
        self.assertLessEqual(lx_n + 6.45 * 1.25, narrow[0] + narrow[2] - 1.5)

    def test_03_prepare_plot_label_rich_text_strips_any_inline_font_override(self):
        samples = [
            r"\f:Helvetica(\b(Wavenumber (cm\-(1))))",
            r"\f:Arial(Current Density (mA cm\+(-2)))",
            r"\b(\f:Times New Roman(Specific Capacity (mAh g\+(-1))))",
            r"\f:Calibri(R\-(ct) (Ohm))",
        ]
        for raw in samples:
            cleaned = ob.prepare_plot_label_rich_text(raw, format_math=True)
            self.assertIsNone(
                oee._EDIT_LEGEND_INLINE_FONT_RE.search(cleaned),
                f"Inline font override leaked in {cleaned!r}",
            )
            self.assertNotIn("\\b(", cleaned)
        # Math subscripts/superscripts & Greek Ohm must be preserved
        self.assertIn("\\-(", ob.prepare_plot_label_rich_text(r"\f:Helvetica(R\-(ct) (Ohm))", format_math=True))
        self.assertIn("\\g(W)", ob.prepare_plot_label_rich_text(r"\f:Helvetica(R\-(ct) (Ohm))", format_math=True))

    def test_04_colorbar_right_margin_and_error_bar_label_offset(self):
        for jspec in ("nature_single_89mm", "nature_double_183mm", "presentation_4_3"):
            sp = ot.resolve_runtime_spec(journal_spec=jspec)
            m_no_tit = ordr._compute_colorbar_right_margin_in(
                has_title=False,
                tick_pt=float(sp["tick_label_pt"]),
                title_pt=float(sp["axis_title_pt"]),
            )
            m_with_tit = ordr._compute_colorbar_right_margin_in(
                has_title=True,
                tick_pt=float(sp["tick_label_pt"]),
                title_pt=float(sp["axis_title_pt"]),
            )
            self.assertGreater(m_with_tit, m_no_tit + 0.15, jspec)
            self.assertLess(m_with_tit, float(sp["page_rect_w_in"]) * 0.45, jspec)

        off_small = ordr._compute_error_bar_label_y_offset(1.0, y_span=100.0, box_h_in=4.8, eff_phys_pt=18.0)
        off_tall = ordr._compute_error_bar_label_y_offset(20.0, y_span=100.0, box_h_in=4.8, eff_phys_pt=18.0)
        self.assertGreater(off_tall, off_small + 80)
        self.assertLessEqual(off_tall, 320)

    def test_05_edit_engine_centered_legend_partial_editability(self):
        rect = [12.0, 10.0, 70.0, 74.0]
        base_leg = {
            "present": True,
            "legend_count": 1,
            "legend_names": ["Legend"],
            "extra_swatch_names": [],
            "show": True,
            "raw_text": "\\l(1.1) Sample A   \\l(1.2) Sample B",
            "plain_text": "Sample A Sample B",
            "has_live_swatch": True,
            "font_size_pt": 12.0,
            "anchor_page_pct": [47.0, 12.5],
            "lt_bbox_pct": [25.0, 12.5, 69.0, 17.5],
            "size_page_pct": [44.0, 5.0],
            "attach": 1,
            "layer_fixed": 0,
            "layer_scale_k": 1.0,
            "rotate_deg": 0,
            "h_align": 1,
            "v_align": 0,
        }
        reasons = oee._edit_legend_gates(base_leg, layer_is_2d=True, layer_is_overlay=False, rect_page_pct=rect)
        # Gate preserves ERR_LEGEND_UNSUPPORTED_ALIGNMENT for anchor_page_pct while enabling partial editability
        self.assertEqual([r["code"] for r in reasons], ["ERR_LEGEND_UNSUPPORTED_ALIGNMENT"])
        props = oee._edit_legend_editable_properties(base_leg, reasons)
        self.assertEqual(props, ["position_preset", "font_size_pt"])

        # Right-aligned or bottom-aligned remain strictly non-editable
        for bad_patch in ({"h_align": 2}, {"v_align": 2}, {"raw_text": "\\l(1) \\f:Arial(A)"}):
            g_bad = dict(base_leg, **bad_patch)
            rs_bad = oee._edit_legend_gates(g_bad, layer_is_2d=True, layer_is_overlay=False, rect_page_pct=rect)
            self.assertEqual(oee._edit_legend_editable_properties(g_bad, rs_bad), [], bad_patch)

        # Validation allows font_size_pt / position_preset and rejects anchor_page_pct with ERR_LEGEND_UNSUPPORTED_ALIGNMENT
        tgt = {
            "ref": "w00000001-r0-g1-l1-legend",
            "kind": "legend",
            "page_index": 1,
            "layer_num": 1,
            "font_size_pt": 12.0,
            "position_preset": "custom",
            "anchor_page_pct": [47.0, 12.5],
            "lt_bbox_pct": [25.0, 12.5, 69.0, 17.5],
            "size_page_pct": [44.0, 5.0],
            "rect_page_pct": rect,
            "h_align": 1,
            "v_align": 0,
            "layer_scale_k": 1.0,
            "editable": True,
            "editable_properties": ["position_preset", "font_size_pt"],
            "reject_reasons": reasons,
        }
        norm_ok, err_ok = oee._edit_validate_changes(
            [{"property": "font_size_pt", "expected": 12.0, "value": 10.5}],
            tgt,
        )
        self.assertIsNone(err_ok)
        self.assertEqual(len(norm_ok), 1)
        _norm_bad, err_bad = oee._edit_validate_changes(
            [{"property": "anchor_page_pct", "expected": [47.0, 12.5], "value": [20.0, 20.0]}],
            tgt,
        )
        self.assertIsNotNone(err_bad)
        self.assertEqual(err_bad["code"], "ERR_LEGEND_UNSUPPORTED_ALIGNMENT")

        # Diff whitelist permits symmetric lt_bbox_pct[0] shift when resizing font on h_align=1 legend
        plan_fs = {"changes": norm_ok}
        self.assertTrue(
            oee._edit_legend_diff_allowed("pages.1.layers.1.legend.lt_bbox_pct[0]", 26.5, plan_fs, tgt)
        )
        # But rejects lt_bbox_pct[1] vertical drift on font-only resize
        self.assertFalse(
            oee._edit_legend_diff_allowed("pages.1.layers.1.legend.lt_bbox_pct[1]", 15.0, plan_fs, tgt)
        )

    def test_06_edit_engine_decorative_zero_plot_border_layer_axis_link(self):
        # Single data layer L1 + decorative 0-plot straight-linked top/right border layer L2 -> L1 editable, L2 locked
        layers_dec = [
            {"layer_num": 1, "plot_count": 2, "is_typography_overlay": False, "axis_live": {"layer_link": 0, "x_link": 0, "y_link": 0}},
            {"layer_num": 2, "plot_count": 0, "is_typography_overlay": False, "axis_live": {"layer_link": 1, "x_link": 1, "y_link": 1}},
        ]
        oee._edit_annotate_page_axis_links(layers_dec)
        self.assertFalse(layers_dec[0]["axis_live"]["x_linked"])
        self.assertFalse(layers_dec[0]["axis_live"]["y_linked"])
        self.assertEqual(layers_dec[0]["axis_live"]["x_decorative_linked_layers"], [2])
        self.assertEqual(layers_dec[0]["axis_live"]["y_decorative_linked_layers"], [2])
        self.assertTrue(layers_dec[1]["axis_live"]["x_linked"])
        self.assertTrue(layers_dec[1]["axis_live"]["y_linked"])

        # True multi-data linked sibling (L2 has 1 data plot) MUST remain bidirectionally locked!
        layers_multi = [
            {"layer_num": 1, "plot_count": 2, "is_typography_overlay": False, "axis_live": {"layer_link": 0, "x_link": 0, "y_link": 0}},
            {"layer_num": 2, "plot_count": 1, "is_typography_overlay": False, "axis_live": {"layer_link": 1, "x_link": 1, "y_link": 0}},
        ]
        oee._edit_annotate_page_axis_links(layers_multi)
        self.assertTrue(layers_multi[0]["axis_live"]["x_linked"])
        self.assertTrue(layers_multi[1]["axis_live"]["x_linked"])
        self.assertFalse(layers_multi[0]["axis_live"]["y_linked"])

        # Formula-linked 0-plot top axis (x_link=2) MUST remain bidirectionally locked!
        layers_formula = [
            {"layer_num": 1, "plot_count": 1, "is_typography_overlay": False, "axis_live": {"layer_link": 0, "x_link": 0, "y_link": 0}},
            {"layer_num": 2, "plot_count": 0, "is_typography_overlay": False, "axis_live": {"layer_link": 1, "x_link": 2, "y_link": 0}},
        ]
        oee._edit_annotate_page_axis_links(layers_formula)
        self.assertTrue(layers_formula[0]["axis_live"]["x_linked"])

        # Diff whitelist permits synced limits on decorative sibling L2 only, rejecting unrelated L3
        plan_lim = {"changes": [{"property": "limits", "expected": [0.0, 10.0], "value": [0.0, 20.0]}]}
        tgt_ax = {
            "page_index": 1,
            "layer_num": 1,
            "axis": "x",
            "title_name": "XB",
            "opposite_synced": True,
            "decorative_linked_layers": [2],
            "layer_scale_k": 1.0,
        }
        self.assertTrue(oee._edit_axis_diff_allowed("pages.1.layers.2.xlim[1]", 20.0, plan_lim, tgt_ax))
        self.assertFalse(oee._edit_axis_diff_allowed("pages.1.layers.2.xlim[1]", 15.0, plan_lim, tgt_ax))
        self.assertFalse(oee._edit_axis_diff_allowed("pages.1.layers.3.xlim[1]", 20.0, plan_lim, tgt_ax))

    def test_07_compose_native_tag_shield_context_manager_mock(self):
        with tempfile.TemporaryDirectory(prefix="v95_layout_shield_") as td:
            td_p = Path(td)
            cmds: list[str] = []
            destroyed: list[str] = []

            class _FakeGO:
                def __init__(self, nm: str):
                    self.Name = nm

                def Destroy(self):
                    destroyed.append(self.Name)

            fake_gos = [_FakeGO("Tag_a"), _FakeGO("_TmpShTag_1")]
            fake_lay_com = types.SimpleNamespace(Layers=lambda _i: types.SimpleNamespace(GraphObjects=fake_gos))
            fake_op = types.SimpleNamespace(lt_exec=lambda s: cmds.append(str(s)))
            items = [
                {
                    "tag_object_name": "Tag_a",
                    "svg_body": "<svg/>",
                    "meta_str": "SCITAG;(a);Arial;1;10.000;#000000",
                    "shield_rect_lu": [100, 100, 200, 150],
                }
            ]

            # 1. Bypass when needs_com_text_shield == False
            with mock.patch.object(ob, "_needs_com_text_shield", return_value=False):
                with ono._shield_layout_native_tags_for_com_export(fake_op, "Layout1", fake_lay_com, items, td_p, td_p):
                    pass
            self.assertEqual(cmds, [])

            # 2. Active shield unconditionally restores native Tag_a and removes _TmpShTag_1 even on exception
            with (
                mock.patch.object(ob, "_needs_com_text_shield", return_value=True),
                mock.patch.object(oc, "set_lt_str_safe", return_value=True),
                mock.patch.object(oc, "get_lt_str_safe", return_value="IMG1"),
                mock.patch.object(oc, "compose_layout_finalize_svg_tag") as m_fin,
                mock.patch.object(oc, "compose_layout_bring_to_front") as m_front,
            ):
                with self.assertRaises(RuntimeError):
                    with ono._shield_layout_native_tags_for_com_export(fake_op, "Layout1", fake_lay_com, items, td_p, td_p):
                        raise RuntimeError("simulated expGraph failure")
                m_fin.assert_called_once()
                m_front.assert_called_once_with(fake_op, "Layout1", "Tag_a", td_p)
                self.assertIn("_TmpShTag_1", destroyed)
                self.assertTrue(any("Tag_a.show = 0;" in c for c in cmds))
                self.assertTrue(any("Tag_a.show = 1;" in c for c in cmds))

    def test_08_peak_callout_metadata_recorded_in_graph_render_meta(self):
        ob._GRAPH_RENDER_META.clear()
        ob._PENDING_TEXT_ITEMS.clear()
        ob.set_active_style("style_arial_clean", journal_spec="nature_single_89mm")
        try:
            fake_gp = types.SimpleNamespace(name="PeakMetaG")
            fake_gl = types.SimpleNamespace(lt_exec=lambda _s: None)
            with mock.patch.object(ob, "activate_layer", return_value=None):
                recs = odb.solve_and_render_repulsive_peak_arrows(
                    None,
                    fake_gp,
                    fake_gl,
                    1,
                    [
                        {"x": 284.8, "y": 80.0, "label": "C-C", "color": "#3E86DE"},
                        {"x": 286.2, "y": 55.0, "label": "C-O", "color": "#D84B5C"},
                        {"x": 288.5, "y": 42.0, "label": "C=O", "color": "#2F855A"},
                    ],
                    x_bounds=(280.0, 294.0),
                    y_bounds=(0.0, 100.0),
                    rect_pct=(16.0, 10.0, 74.0, 70.0),
                    invert_x=True,
                )
            self.assertEqual(len(recs), 3)
            saved = ob._GRAPH_RENDER_META.get("PeakMetaG", {}).get("peak_callouts", [])
            self.assertEqual(len(saved), 3)
            self.assertEqual(saved[0]["arrow_prefix"], "PeakArr_1_1")
            self.assertEqual(saved[0]["label_name"], "PeakLbl_1_1")
            self.assertEqual(len(saved[0]["bbox_page_pct"]), 4)
            # style_arial_clean has bold_int=0 so callout text must not force \b(...)
            for item in ob._PENDING_TEXT_ITEMS.get("PeakMetaG", []):
                self.assertNotIn("\\b(", item["text"])
        finally:
            ob.set_active_style()
            ob._GRAPH_RENDER_META.clear()
            ob._PENDING_TEXT_ITEMS.clear()


@unittest.skipUnless(_has_originpro(), "OriginPro COM (originpro) not available or SCIO_SKIP_LIVE=1")
class TestV95NativeObjectsLive(unittest.TestCase):
    """Live OriginPro 2024 end-to-end reopen-without-shield & edit-engine acceptance tests."""

    @classmethod
    def setUpClass(cls):
        cls.pids_before = _get_origin64_pids()
        cls.tmp_obj = tempfile.TemporaryDirectory(prefix="v95_native_live_")
        cls.tmp_dir = Path(cls.tmp_obj.name)
        cls._shared_cm = ob.shared_origin_session()
        cls._shared_cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        try:
            if getattr(cls, "_shared_cm", None) is not None:
                cls._shared_cm.__exit__(None, None, None)
        finally:
            cls.tmp_obj.cleanup()
        pids_after = _get_origin64_pids()
        if cls.pids_before != pids_after:
            raise AssertionError(
                f"Origin64.exe PID leak or user process altered! before={cls.pids_before}, after={pids_after}"
            )

    def test_10_live_legend_inside_frame_xb_yl_clearance_no_rescale_drift_and_wysiwyg_shield(self):
        """Verify Legend real-width placement inside frame, XB/YL tick clearance, rescale stability, & 1:1 shield."""
        x = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]
        y1 = [10.0, 22.0, 31.0, 38.0, 44.0, 49.0, 53.0, 56.0, 58.0]
        y2 = [8.0, 16.0, 23.0, 29.0, 34.0, 38.0, 41.0, 43.0, 44.0]
        y3 = [5.0, 11.0, 15.0, 19.0, 22.0, 25.0, 27.0, 28.5, 30.0]

        for jspec in ("nature_double_183mm", "nature_single_89mm"):
            panel = cg.PanelSpec(
                panel_id="main",
                x_axis=cg.AxisSpec(which="x", label="Wavenumber", unit="cm^-1", limits=(0.0, 8.0)),
                y1_axis=cg.AxisSpec(which="y1", label="Intensity", unit="a.u.", limits=(0.0, 85.0)),
                layers=[
                    cg.LayerSpec(
                        mark="line_scatter",
                        series=[
                            cg.SeriesSpec(name="Pristine Catalyst Control", x=x, y=y1, color="#0072B2", marker_style="none"),
                            cg.SeriesSpec(name="Annealed 500C Sample", x=x, y=y2, color="#D55E00", marker_style="none"),
                            cg.SeriesSpec(name="Doped Composite Reference", x=x, y=y3, color="#009E73", marker_style="none"),
                        ],
                    )
                ],
                legend_style="interior_top",
            )
            fig = cg.FigureSpec(
                title=f"V95_{jspec}",
                mode="xy_line_multi",
                panels=[panel],
                style_preset="style_arial_clean",
                journal_spec=jspec,
                meta={"export_spec": {"formats": ["png"], "dpi": 150, "make_qa_preview": False}},
            )
            out_sub = self.tmp_dir / f"leg_{jspec}"
            out_sub.mkdir(parents=True, exist_ok=True)
            res = ordr.render_figure_spec_origin(
                fig,
                out_sub,
                out_opju=out_sub / f"{jspec}.opju",
            )
            opju_p = Path(res["opju"])
            self.assertTrue(opju_p.exists())
            shielded_png = Path(res["primary_figures"]["png"])
            self.assertTrue(shielded_png.exists())

            # Reopen read-only WITHOUT shield and measure REAL Origin bounding boxes!
            with ob.origin_session() as op:
                ob.open_working_project(op, opju_p)
                gp = next(iter(op.pages("g")))
                rcache = {}
                fl, ft, fw, fh, _u, _ysl = ob._query_layer_rect_page_pct(op, gp, 1, rcache)

                leg_bb = ob._query_grobj_lt_bbox_page_pct(op, gp, 1, "Legend", refresh=True)
                self.assertIsNotNone(leg_bb, jspec)
                ll, lt, lw, lh = leg_bb
                # Legend MUST sit strictly inside plot frame (fixing the 83.79% > 82.21% legend flying bug!)
                self.assertGreaterEqual(ll, fl - 0.1, (jspec, leg_bb, (fl, ft, fw, fh)))
                self.assertLessEqual(ll + lw, fl + fw + 0.1, (jspec, leg_bb, (fl, ft, fw, fh)))
                self.assertGreaterEqual(lt, ft - 0.1, (jspec, leg_bb, (fl, ft, fw, fh)))
                self.assertLessEqual(lt + lh, ft + fh + 0.1, (jspec, leg_bb, (fl, ft, fw, fh)))

                # XB must sit cleanly below X ticks (never on top of ticks!) and YL cleanly left of Y ticks
                xb_bb = ob._query_grobj_lt_bbox_page_pct(op, gp, 1, "XB", refresh=False)
                yl_bb = ob._query_grobj_lt_bbox_page_pct(op, gp, 1, "YL", refresh=False)
                self.assertIsNotNone(xb_bb, jspec)
                self.assertIsNotNone(yl_bb, jspec)
                self.assertGreater(xb_bb[1], ft + fh + 3.0, (jspec, xb_bb, (fl, ft, fw, fh)))
                self.assertLess(xb_bb[1] + xb_bb[3], 99.6, (jspec, xb_bb))
                self.assertLess(yl_bb[0] + yl_bb[2], fl - 2.5, (jspec, yl_bb, (fl, ft, fw, fh)))
                self.assertGreater(yl_bb[0], 0.4, (jspec, yl_bb))

                # WYSIWYG Shield vs Unshielded check on pristine reopened graph: XB aligns within 2.2% page height!
                gp_name = gp.name
                u_res = oc.safe_expgraph_tif_and_png(
                    op,
                    gp,
                    out_sub,
                    f"{jspec}_unshielded",
                    tif_dpi=150,
                    margin_mode=2,
                    export_tif=False,
                    export_png=True,
                )
                unsh_png = Path(u_res["png"])
                gp = op.find_graph(gp_name) or gp
                # Also export shielded at identical tr.Margin:=2 for 1:1 centroid comparison
                with ob._shield_native_grobj_texts_for_com_export(op, gp):
                    s_res = oc.safe_expgraph_tif_and_png(
                        op,
                        gp,
                        out_sub,
                        f"{jspec}_shielded_m2",
                        tif_dpi=150,
                        margin_mode=2,
                        export_tif=False,
                        export_png=True,
                    )
                sh_m2_png = Path(s_res["png"])
                arr_u = np.array(Image.open(unsh_png).convert("RGB"))
                arr_s = np.array(Image.open(sh_m2_png).convert("RGB"))
                shot_dir = os.environ.get("V95_SCREENSHOT_DIR", "").strip()
                if shot_dir:
                    sd = Path(shot_dir)
                    sd.mkdir(parents=True, exist_ok=True)
                    (sd / f"v95_{jspec}_shielded.png").write_bytes(sh_m2_png.read_bytes())
                    (sd / f"v95_{jspec}_unshielded.png").write_bytes(unsh_png.read_bytes())

                # Rescale stability: changing xlim/ylim MUST NOT drift XB or YL!
                gp = op.find_graph(gp_name) or gp
                gl = gp[0]
                gl.set_xlim(1.0, 6.0)
                gl.set_ylim(0.0, 40.0)
                op.lt_exec(f'win -a "{gp_name}"; doc -uw; sec -p 0.08;')
                xb_after = ob._query_grobj_lt_bbox_page_pct(op, gp, 1, "XB", refresh=True)
                yl_after = ob._query_grobj_lt_bbox_page_pct(op, gp, 1, "YL", refresh=False)
                self.assertIsNotNone(xb_after, (jspec, xb_bb))
                self.assertIsNotNone(yl_after, (jspec, yl_bb))
                self.assertAlmostEqual(xb_after[0], xb_bb[0], delta=0.25, msg=(jspec, xb_bb, xb_after))
                self.assertAlmostEqual(xb_after[1], xb_bb[1], delta=0.25, msg=(jspec, xb_bb, xb_after))
                self.assertAlmostEqual(yl_after[0], yl_bb[0], delta=0.25, msg=(jspec, yl_bb, yl_after))
                self.assertAlmostEqual(yl_after[1], yl_bb[1], delta=0.25, msg=(jspec, yl_bb, yl_after))
                self.assertEqual(arr_u.shape, arr_s.shape)
                h_px, w_px = arr_u.shape[:2]
                # Measure vertical centroid of XB-only ink (strictly below X ticks)
                y_cut = int(round(max(ft + fh + 2.5, xb_bb[1] - 0.5) / 100.0 * h_px))
                x0_c, x1_c = int(0.30 * w_px), int(0.70 * w_px)
                ys_u = np.where(arr_u[y_cut:, x0_c:x1_c].mean(axis=2) < 200)[0]
                ys_s = np.where(arr_s[y_cut:, x0_c:x1_c].mean(axis=2) < 200)[0]
                self.assertGreater(len(ys_u), 20, jspec)
                self.assertGreater(len(ys_s), 20, jspec)
                cy_delta_pct = abs(float(ys_u.mean()) - float(ys_s.mean())) / float(h_px) * 100.0
                self.assertLess(cy_delta_pct, 2.2, f"Shield XB drifted from .opju XB by {cy_delta_pct:.2f}% on {jspec}")
        ob.set_active_style()

    def test_11_live_compose_panel_tags_are_native_editable_text(self):
        """Verify compose_figure_origin stores (a)/(b) as true native GROBJ_TN_TEXT (oc_type_id=2) with zero overline on export."""
        ob.set_active_style("style_arial_clean", journal_spec="nature_single_89mm")
        out_c = self.tmp_dir / "compose_native_tags"
        out_c.mkdir(parents=True, exist_ok=True)
        src_a = out_c / "panel_a.opju"
        src_b = out_c / "panel_b.opju"
        odb.build_xy_trend_opju(
            [{"name": "Series A", "x": [0, 1, 2, 3], "y": [1, 3, 2, 4], "plot_type": "l"}],
            src_a,
            x_label="Time (s)",
            y_label="Signal A",
            title="PanelA",
        )
        odb.build_xy_trend_opju(
            [{"name": "Series B", "x": [0, 1, 2, 3], "y": [4, 2, 3, 1], "plot_type": "l"}],
            src_b,
            x_label="Time (s)",
            y_label="Signal B",
            title="PanelB",
        )
        cfg = {
            "mode": "compose_figure",
            "title": "V95ComposeTags",
            "journal_spec": "nature_double_183mm",
            "canvas": {"width_mm": 183.0, "height_mm": 85.0, "margins_mm": [4.0, 4.0, 4.0, 4.0], "gap_mm": 5.0},
            "layout": {"type": "grid", "rows": 1, "cols": 2},
            "panel_tags": {"enabled": True, "font": "Arial", "bold": True, "size_pt": 11.0, "color": "#000000"},
            "panels": [
                {"panel_id": "a", "kind": "opju_graph", "source_opju": str(src_a), "tag": "(a)"},
                {"panel_id": "b", "kind": "opju_graph", "source_opju": str(src_b), "tag": "(b)"},
            ],
            "export": {"formats": ["png"], "dpi": 150, "make_qa_preview": False, "build_opju": True},
        }
        res = ono.compose_figure_origin(cfg, out_c, out_opju=out_c / "composed_tags.opju")
        self.assertEqual(res["status"], "ok", res)
        self.assertTrue(res["reopen_verified"])
        shot_dir = os.environ.get("V95_SCREENSHOT_DIR", "").strip()
        if shot_dir and res.get("figures", {}).get("png"):
            sd = Path(shot_dir)
            sd.mkdir(parents=True, exist_ok=True)
            (sd / "v95_compose_native_tags.png").write_bytes(Path(res["figures"]["png"]).read_bytes())

        # Verify rotated YL ("Signal A") inside composed LayoutPage has clean white separation from Y ticks (no EMF shift collision)
        if res.get("figures", {}).get("png"):
            arr_c = np.array(Image.open(res["figures"]["png"]).convert("RGB"))
            ch, cw = arr_c.shape[:2]
            band = arr_c[int(0.36 * ch) : int(0.54 * ch), int(0.03 * cw) : int(0.11 * cw)].mean(axis=2) < 180
            col_hits = band.sum(axis=0) > 2
            # Must contain at least two separated dark runs (YL title run and Y-tick run) with >=4 white columns between them
            nz = np.where(col_hits)[0]
            self.assertGreater(len(nz), 10, "Expected YL + Y-tick ink in Panel A left margin")
            max_white_gap = int(np.max(np.diff(nz))) - 1 if len(nz) > 1 else 0
            self.assertGreaterEqual(max_white_gap, 4, f"Rotated YL collided with Y ticks in composed layout (gap={max_white_gap}px)")

        # Receipt reports native grobj_text backend
        for pr in res["compose_receipt"]["panels"]:
            self.assertEqual(pr["tag_backend"], "grobj_text", pr)

        # Reopened layout snapshot MUST show oc_type_id == 2 (GROBJ_TN_TEXT), zero SVG paths (34), zero _TmpShTag_*
        layouts = res["opju_snapshot"]["layouts"]
        self.assertEqual(len(layouts), 1)
        objs = layouts[0]["objects"]
        tag_objs = [o for o in objs if o["kind"] == "tag"]
        self.assertEqual(len(tag_objs), 2, objs)
        for to in tag_objs:
            self.assertEqual(to["oc_type_id"], 2, to)
            self.assertEqual(to["tag_backend"], "grobj_text", to)
            self.assertEqual(to["attach"], 1, to)
            self.assertTrue(to["bold"], to)
            self.assertIn(to["text"], ("(a)", "(b)"), to)
        self.assertFalse(any(o["oc_type_id"] == 34 for o in objs), objs)
        self.assertFalse(any(str(o["name"]).startswith("_TmpShTag_") for o in objs), objs)

        # Verify tag is directly editable native text on LayoutPage after reopen!
        with ob.origin_session() as op:
            ob.open_working_project(op, res["opju"])
            lay_name = layouts[0]["name"]
            op.lt_exec(f'win -a "{lay_name}"; string __so_tb$ = Tag_a.text$;')
            before_txt = oc.get_lt_str_safe(op, "__so_tb$")
            self.assertIn("(a)", before_txt)
            op.lt_exec(f'win -a "{lay_name}"; Tag_a.text$ = "\\b((a-edited))"; string __so_ta$ = Tag_a.text$;')
            after_txt = oc.get_lt_str_safe(op, "__so_ta$")
            self.assertEqual(after_txt, "\\b((a-edited))")
        ob.set_active_style()

    def test_12_live_self_produced_opju_edits_cleanly_in_edit_engine(self):
        """Verify self-produced .opju (including multi-line h_align=1 legend & math XB/YL) edits cleanly end-to-end."""
        ob.set_active_style("style_arial_clean", journal_spec="nature_double_183mm")
        out_e = self.tmp_dir / "self_edit"
        out_e.mkdir(parents=True, exist_ok=True)
        opju_p = out_e / "self_prod.opju"

        # Generate a self-produced 5-series XY chart with math axis titles & interior horizontal legend
        x = [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]
        series = [
            {"name": "Control A", "x": x, "y": [10, 18, 25, 31, 36, 40], "plot_type": "l", "color": "#0072B2"},
            {"name": "Sample B", "x": x, "y": [8, 15, 21, 27, 32, 35], "plot_type": "l", "color": "#D55E00"},
            {"name": "Sample C", "x": x, "y": [6, 12, 18, 22, 26, 29], "plot_type": "l", "color": "#009E73"},
            {"name": "Sample D", "x": x, "y": [4, 9, 13, 17, 20, 22], "plot_type": "l", "color": "#CC79A7"},
            {"name": "Sample E", "x": x, "y": [2, 5, 8, 11, 13, 15], "plot_type": "l", "color": "#E69F00"},
        ]
        odb.build_xy_trend_opju(
            series,
            opju_p,
            x_label="Wavenumber (cm^-1)",
            y_label="Capacity (mAh g^-1)",
            title="SelfEdit",
        )
        self.assertTrue(opju_p.exists())

        ws = out_e / "ws_self"
        ins = oee.inspect_edit_project(opju_p, ws)
        self.assertEqual(ins["status"], "success", ins)

        # Curve, Legend, X axis, and Y axis must ALL be editable (zero inline font / alignment false blocks!)
        self.assertGreaterEqual(len(ins["objects"]), 5)
        curve1 = ins["objects"][0]
        self.assertTrue(curve1["editable"], curve1)
        leg1 = ins["legends"][0]
        self.assertTrue(leg1["editable"], leg1)
        self.assertIn("font_size_pt", leg1["editable_properties"])
        self.assertIn("position_preset", leg1["editable_properties"])
        ax_x = next(a for a in ins["axes"] if a["axis"] == "x")
        ax_y = next(a for a in ins["axes"] if a["axis"] == "y")
        self.assertTrue(ax_x["editable"], ax_x)
        self.assertEqual(set(ax_x["editable_properties"]), {"limits", "title_text", "title_font_size_pt"})
        self.assertTrue(ax_y["editable"], ax_y)
        self.assertEqual(set(ax_y["editable_properties"]), {"limits", "title_text", "title_font_size_pt"})

        # Apply 3 live edits on self-produced .opju: curve color, legend size+preset, X axis limits+title!
        p1 = oee.edit_plan_change(
            ws,
            "r0",
            curve1["ref"],
            [{"property": "line_color", "expected": curve1["line_color"], "value": "#1B4F72"}],
        )
        self.assertEqual(p1["status"], "success", p1)
        a1 = oee.edit_apply_plan(ws, p1["plan_id"], "self-e1")
        self.assertEqual(a1["status"], "success", a1)
        self.assertTrue(a1["reopen_verified"])
        self.assertTrue(a1["audit"]["passed"], a1["audit"])

        p2 = oee.edit_plan_change(
            ws,
            "r1",
            leg1["ref"].replace("-r0-", "-r1-"),
            [
                {"property": "font_size_pt", "expected": leg1["font_size_pt"], "value": round(max(6.0, float(leg1["font_size_pt"]) - 1.5), 2)},
                {"property": "position_preset", "expected": leg1["position_preset"], "value": "bottom_right"},
            ],
        )
        self.assertEqual(p2["status"], "success", p2)
        a2 = oee.edit_apply_plan(ws, p2["plan_id"], "self-e2")
        self.assertEqual(a2["status"], "success", a2)
        self.assertTrue(a2["reopen_verified"])
        self.assertTrue(a2["audit"]["passed"], a2["audit"])

        p3 = oee.edit_plan_change(
            ws,
            "r2",
            ax_x["ref"].replace("-r0-", "-r2-"),
            [
                {"property": "limits", "expected": ax_x["limits"], "value": [0.0, 12.0]},
                {"property": "title_text", "expected": ax_x["title_raw_text"], "value": "Shift (cm\\-(1))"},
            ],
        )
        self.assertEqual(p3["status"], "success", p3)
        a3 = oee.edit_apply_plan(ws, p3["plan_id"], "self-e3")
        self.assertEqual(a3["status"], "success", a3)
        self.assertTrue(a3["reopen_verified"])
        self.assertTrue(a3["audit"]["passed"], a3["audit"])
        ob.set_active_style()

    def test_13_live_bar_error_labels_categorical_x_and_colorbar_title_margin(self):
        """Verify grouped bar+error labels, native dataset-bound categorical X ticks, and SPECTRUM1 colorbar margin."""
        ob.set_active_style("style_arial_clean", journal_spec="nature_single_89mm")
        out_b = self.tmp_dir / "bar_and_cb"
        out_b.mkdir(parents=True, exist_ok=True)

        bar_panel = cg.PanelSpec(
            panel_id="bar",
            x_axis=cg.AxisSpec(which="x", label="Catalyst", axis_kind="categorical", categories=["Cat-A", "Cat-B", "Cat-C"]),
            y1_axis=cg.AxisSpec(which="y1", label="Activity", unit="mmol g^-1 h^-1", limits=(0.0, 120.0)),
            layers=[
                cg.LayerSpec(
                    mark="bar_grouped_gradient",
                    categories=["Cat-A", "Cat-B", "Cat-C"],
                    show_value_labels=True,
                    series=[
                        cg.SeriesSpec(name="Fresh", y=[45.0, 72.0, 61.0], y_err=[5.0, 8.0, 6.0], color="#0072B2"),
                        cg.SeriesSpec(name="Aged", y=[38.0, 64.0, 52.0], y_err=[4.0, 7.0, 5.0], color="#D55E00"),
                    ],
                )
            ],
            legend_style="interior_top",
        )
        bar_fig = cg.FigureSpec(
            title="V95BarErr",
            mode="bar_grouped",
            panels=[bar_panel],
            style_preset="style_arial_clean",
            journal_spec="nature_single_89mm",
            meta={"export_spec": {"formats": ["png"], "dpi": 150, "make_qa_preview": False}},
        )
        res_bar = ordr.render_figure_spec_origin(
            bar_fig,
            out_b,
            out_opju=out_b / "bar_err.opju",
        )
        self.assertTrue(Path(res_bar["opju"]).exists())
        self.assertTrue(Path(res_bar["primary_figures"]["png"]).exists())
        shot_dir = os.environ.get("V95_SCREENSHOT_DIR", "").strip()
        if shot_dir:
            sd = Path(shot_dir)
            sd.mkdir(parents=True, exist_ok=True)
            (sd / "v95_bar_err.png").write_bytes(Path(res_bar["primary_figures"]["png"]).read_bytes())

        with ob.origin_session() as op:
            ob.open_working_project(op, res_bar["opju"])
            gp_b = next(iter(op.pages("g")))
            ob.activate_layer(op, gp_b, 1)
            # Categorical X labels must be natively bound (`type == 2`, dataset-attached!)
            x_lbl_type = oc.lt_float_safe(op, "layer.x.label.type")
            self.assertEqual(int(round(x_lbl_type)), 2)
            # Primary grouped bar plots must have DataPlot labels enabled
            st_p0 = oc.query_dataplot_label_state(op, gp_b.name, 0, 0)
            self.assertIsNotNone(st_p0)
            self.assertEqual(st_p0["enable"], 1, st_p0)

        # 2D heatmap with rotated SPECTRUM1 colorbar title on compact nature_single_89mm
        z_mat = [[10.0, 25.0, 40.0], [30.0, 55.0, 75.0], [50.0, 80.0, 95.0]]
        hm_panel = cg.PanelSpec(
            panel_id="hm",
            x_axis=cg.AxisSpec(which="x", label="Temp", unit="C", categories=["300", "400", "500"], axis_kind="categorical"),
            y1_axis=cg.AxisSpec(which="y1", label="Time", unit="h", categories=["1h", "2h", "4h"], axis_kind="categorical"),
            z_axis=cg.AxisSpec(which="z", label="Conversion", unit="%"),
            layers=[
                cg.LayerSpec(
                    mark="matrix_heatmap",
                    show_value_labels=True,
                    series=[cg.SeriesSpec(name="Z", matrix_x=[1, 2, 3], matrix_y=[1, 2, 3], matrix_z=z_mat)],
                )
            ],
        )
        hm_fig = cg.FigureSpec(
            title="V95HeatmapCB",
            mode="matrix_heatmap",
            panels=[hm_panel],
            style_preset="style_arial_clean",
            journal_spec="nature_single_89mm",
            meta={"export_spec": {"formats": ["png"], "dpi": 150, "make_qa_preview": False}},
        )
        res_hm = ordr.render_figure_spec_origin(
            hm_fig,
            out_b,
            out_opju=out_b / "hm_cb.opju",
        )
        self.assertTrue(Path(res_hm["opju"]).exists())
        hm_png = Path(res_hm["primary_figures"]["png"])
        self.assertTrue(hm_png.exists())
        if shot_dir:
            sd = Path(shot_dir)
            sd.mkdir(parents=True, exist_ok=True)
            (sd / "v95_heatmap_cb.png").write_bytes(hm_png.read_bytes())
        arr_hm = np.array(Image.open(hm_png).convert("RGB"))
        # Rightmost column of pixels must not be hard-clipped dark text (clean right margin!)
        right_edge_dark = int((arr_hm[:, -1, :].mean(axis=1) < 160).sum())
        self.assertEqual(right_edge_dark, 0, f"Colorbar title clipped at right edge ({right_edge_dark} dark px)")
        ob.set_active_style()

    def test_14_live_marker_every_display_only_preserves_all_opju_error_data(self) -> None:
        """`marker_every` must thin Origin display via `set rm -sk <N>` without dropping any `.opju` error cells."""
        out_m = self.tmp_dir / "marker_every_live"
        out_m.mkdir(parents=True, exist_ok=True)
        n_pts = 150
        xs = [float(i + 1) for i in range(n_pts)]
        ys = [200.0 - 0.35 * i for i in range(n_pts)]
        es = [2.25 + 0.01 * i for i in range(n_pts)]

        panel = cg.PanelSpec(
            panel_id="a",
            x_axis=cg.AxisSpec(which="x", label="Cycle Number"),
            y1_axis=cg.AxisSpec(which="y1", label="Capacity", unit="mAh/g"),
            layers=[
                cg.LayerSpec(
                    mark="line_scatter",
                    marker_every=8,
                    series=[
                        cg.SeriesSpec(
                            name="PureLineErr",
                            x=xs,
                            y=ys,
                            y_err=es,
                            marker_style="none",
                            marker_every=8,
                        ),
                        cg.SeriesSpec(
                            name="SparseMarkerErr",
                            x=xs,
                            y=[v - 20.0 for v in ys],
                            y_err=es,
                            marker_style="circle_solid",
                            marker_every=8,
                        ),
                    ],
                )
            ],
            legend_style="corner_lower_left",
        )
        fig = cg.FigureSpec(
            title="V95MarkerEveryPreserve",
            mode="chart_grammar",
            panels=[panel],
            style_preset="style_electrochem",
            journal_spec="nature_single_89mm",
            meta={"export_spec": {"formats": ["png"], "dpi": 150, "make_qa_preview": False}},
        )
        opju_p = out_m / "marker_every.opju"
        res = ordr.render_figure_spec_origin(fig, out_m, out_opju=opju_p)
        self.assertTrue(opju_p.is_file())
        self.assertTrue(Path(res["primary_figures"]["png"]).is_file())

        # Reopen `.opju` and verify EVERY error column preserves all 150 finite raw values (0 NaNs dropped!)
        with ob.origin_session() as op:
            self.assertTrue(op.open(str(opju_p.resolve()), readonly=True))
            err_cols_checked = 0
            for wb_item in list(op.pages("w")):
                for ws_item in wb_item:
                    for col_i in range(int(ws_item.cols)):
                        lname = str(ws_item.get_label(col_i, "L") or "")
                        if lname.endswith("_Err"):
                            vals = ws_item.to_list(col_i)
                            self.assertEqual(len(vals), n_pts, f"{lname} length drifted")
                            finite_vals = [float(v) for v in vals if isinstance(v, (int, float)) and np.isfinite(v)]
                            self.assertEqual(len(finite_vals), n_pts, f"{lname} dropped cells to NaN!")
                            self.assertAlmostEqual(finite_vals[1], es[1], places=5)
                            self.assertAlmostEqual(finite_vals[7], es[7], places=5)
                            err_cols_checked += 1
            self.assertEqual(err_cols_checked, 2, "Expected both PureLineErr_Err and SparseMarkerErr_Err intact")
        ob.set_active_style()


if __name__ == "__main__":
    unittest.main()
