"""Real OriginPro (origin_native) integration tests for the edit workspace engine.

Run:  <py311> -B -m unittest tests.originsci_edit.test_edit_native -v
Skips cleanly (with an explicit marker) when `originpro`/OriginPro COM is unavailable.
"""
from __future__ import annotations

import hashlib
import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import origin_edit_engine as ono  # noqa: E402
import origin_project_io as pio  # noqa: E402

try:
    import originpro  # noqa: F401

    _HAVE_ORIGINPRO = True
except Exception:  # pragma: no cover - environment gate
    _HAVE_ORIGINPRO = False


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_sample_builder():
    spec = importlib.util.spec_from_file_location("build_edit_samples", REPO_ROOT / "examples" / "build_edit_samples.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


@unittest.skipUnless(_HAVE_ORIGINPRO, "originpro / OriginPro COM not available on this machine")
class TestNativeEditChain(unittest.TestCase):
    samples_dir: Path
    s1: Path
    s2: Path
    s3: Path

    @classmethod
    def setUpClass(cls):
        import origin_builder as ob

        cls.tmp_root = Path(tempfile.mkdtemp(prefix="originsci_edit_native_"))
        cls.samples_dir = cls.tmp_root / "samples"
        cls.samples_dir.mkdir(parents=True, exist_ok=True)
        builder = _load_sample_builder()
        cls.s1 = cls.samples_dir / "S1" / "双图工程 [S1].opju"
        cls.s2 = cls.samples_dir / "S2" / "复杂面板 [S2].opju"
        with ob.origin_session() as op:
            builder.build_s1(op, cls.s1)
            builder.build_s2(op, cls.s2)
        cls.s3 = cls.samples_dir / "样例 工程 [v1]" / "双图 工程 [S3].opju"
        cls.s3.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cls.s1, cls.s3)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def test_01_inspect_s1_objects_and_source_untouched(self):
        sha_before = _sha(self.s1)
        ws = self.tmp_root / "ws_s1_inspect"
        res = ono.inspect_edit_project(self.s1, ws)
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["revision"], "r0")
        self.assertTrue(res["inspected_fresh"])
        self.assertEqual(_sha(self.s1), sha_before)
        self.assertEqual(len(res["pages"]), 2)
        self.assertEqual([p["short_name"] for p in res["pages"]], ["CycleA", "CycleB"])
        self.assertEqual(len(res["objects"]), 4)
        for obj in res["objects"]:
            self.assertTrue(obj["editable"], obj)
        self.assertTrue(res["pages"][0]["preview"]["available"])
        self.assertTrue(Path(res["pages"][0]["preview"]["preview_path"]).is_file())
        # R0 project bytes equal the source bytes (copy-first)
        self.assertEqual(_sha(ws / "revisions" / "r0" / "project.opju"), sha_before)
        # repeat inspect returns cached r0 with identical refs
        res2 = ono.inspect_edit_project(self.s1, ws)
        self.assertFalse(res2["inspected_fresh"])
        self.assertEqual([o["ref"] for o in res2["objects"]], [o["ref"] for o in res["objects"]])

    def test_02_preview_graph_returns_existing_thumbnail(self):
        ws = self.tmp_root / "ws_s1_preview"
        ins = ono.inspect_edit_project(self.s1, ws)
        g1_ref = ins["pages"][0]["ref"]
        g2_ref = ins["pages"][1]["ref"]
        p12_ref = ins["objects"][1]["ref"]
        pv = ono.edit_preview_graph(ws, "r0", g2_ref)
        self.assertEqual(pv["status"], "success")
        self.assertEqual(pv["page_short_name"], "CycleB")
        self.assertTrue(Path(pv["preview_path"]).is_file())
        pv2 = ono.edit_preview_graph(ws, "r0", p12_ref)
        self.assertEqual(pv2["page_ref"], g1_ref)
        with self.assertRaises(ValueError):
            ono.edit_preview_graph(ws, "r0", g1_ref[:-1] + "9")

    def test_03_full_chain_color_width_undo_and_sha_protection(self):
        sha_before = _sha(self.s1)
        ws = self.tmp_root / "ws_s1_chain"
        ins = ono.inspect_edit_project(self.s1, ws)
        self.assertEqual(ins["status"], "success")
        r0_target = next(o["ref"] for o in ins["objects"] if o["page_short_name"] == "CycleA" and o["plot_num"] == 2)

        # color edit on page 1 curve 2 (样品 B, #FF0000 -> #174A83)
        plan1 = ono.edit_plan_change(
            ws, "r0", r0_target, [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]
        )
        self.assertEqual(plan1["status"], "success", plan1)
        self.assertEqual(plan1["linked_objects"][0]["type"], "legend_line_swatch")
        r1 = ono.edit_apply_plan(ws, plan1["plan_id"], "native-color-1")
        self.assertEqual(r1["status"], "success", r1)
        self.assertEqual(r1["execution_mode"], "origin_native")
        self.assertEqual(r1["revision"], "r1")
        self.assertTrue(r1["reopen_verified"])
        self.assertTrue(r1["audit"]["passed"])
        diff_paths = sorted(d["path"] for d in r1["diff"])
        self.assertEqual(diff_paths, ["pages.1.layers.1.plots.2.line_color", "pages.1.layers.1.plots.2.primary_color"])
        cmp1 = r1["preview_comparison"]
        self.assertTrue(cmp1["CycleA"]["region_audit"]["ok"])
        self.assertEqual(cmp1["CycleA"]["region_audit"]["outside_allowed_pixels"], 0)
        self.assertTrue(cmp1["CycleB"]["byte_identical"])
        self.assertEqual(cmp1["CycleB"]["changed_pixels"], 0)
        # replay is idempotent
        r1b = ono.edit_apply_plan(ws, plan1["plan_id"], "native-color-1")
        self.assertTrue(r1b["idempotent_replay"])
        self.assertEqual(r1b["revision"], "r1")

        # width edit on r1 (0.5 pt -> 2.0 pt)
        r1_target = r0_target.replace("-r0-", "-r1-")
        plan2 = ono.edit_plan_change(
            ws, "r1", r1_target, [{"property": "line_width_pt", "expected": 0.5, "value": 2.0}]
        )
        self.assertEqual(plan2["status"], "success", plan2)
        r2 = ono.edit_apply_plan(ws, plan2["plan_id"], "native-width-1")
        self.assertEqual(r2["status"], "success", r2)
        self.assertEqual(r2["revision"], "r2")
        self.assertEqual(
            sorted(d["path"] for d in r2["diff"]),
            ["pages.1.layers.1.plots.2.line_width_pt", "pages.1.layers.1.plots.2.line_width_raw_units"],
        )
        self.assertTrue(r2["preview_comparison"]["CycleA"]["region_audit"]["ok"])
        self.assertTrue(r2["preview_comparison"]["CycleB"]["byte_identical"])

        # undo chain
        u1 = ono.edit_undo_change(ws, "r2", "native-undo-1")
        self.assertEqual(u1["status"], "success")
        self.assertEqual(u1["revision"], "r1")
        u1b = ono.edit_undo_change(ws, "r2", "native-undo-1")
        self.assertTrue(u1b["idempotent_replay"])
        self.assertEqual(pio.edit_ws_load(ws)["current_revision"], "r1")
        u2 = ono.edit_undo_change(ws, "r1", "native-undo-2")
        self.assertEqual(u2["revision"], "r0")
        no_parent = ono.edit_undo_change(ws, "r0", "native-undo-3")
        self.assertEqual(no_parent["error_code"], "ERR_UNDO_NO_PARENT")
        for rev in ("r0", "r1", "r2"):
            self.assertTrue((ws / "revisions" / rev / "project.opju").is_file())
        # original user project untouched; r0 ledger matches original
        self.assertEqual(_sha(self.s1), sha_before)
        self.assertEqual(_sha(ws / "revisions" / "r0" / "project.opju"), sha_before)

        # independent raw originpro readback of r2 (target + other curves + workbook data)
        import origin_builder as ob

        with ob.origin_session() as op:
            op.open(str(ws / "revisions" / "r2" / "project.opju"), readonly=True, asksave=False)
            gp = op.find_graph("CycleA")
            gl = gp[0]
            plist = gl.plot_list()
            c1 = tuple(int(v) for v in plist[0].color)
            c2 = tuple(int(v) for v in plist[1].color)
            self.assertEqual(c1, (0x2E, 0x7D, 0x32))
            self.assertEqual(c2, (0x17, 0x4A, 0x83))
            gl.lt_exec("range p=[CycleA]1!2; get p -w ww;")
            self.assertAlmostEqual(op.lt_float("ww"), 1000.0, places=1)
            gp2 = op.find_graph("CycleB")
            c3 = tuple(int(v) for v in gp2[0].plot_list()[1].color)
            self.assertEqual(c3, (255, 0, 0))
            wb = next(w for w in op.pages("w") if str(w.name) == "S1Data")
            run1 = next(s for s in wb if str(s.name) == "Run1")
            self.assertAlmostEqual(float(run1.to_list(2)[0]), 1.2, places=3)

    def test_04_s2_boundaries_rejected_without_new_revisions(self):
        ws = self.tmp_root / "ws_s2"
        sha_before = _sha(self.s2)
        ins = ono.inspect_edit_project(self.s2, ws)
        self.assertEqual(ins["status"], "success")
        self.assertEqual(len(ins["pages"]), 1)
        self.assertEqual(ins["pages"][0]["short_name"], "S2Panel")
        self.assertEqual(ins["pages"][0]["layer_count"], 2)
        by_loc = {(o["layer_num"], o["plot_num"]): o for o in ins["objects"]}
        self.assertEqual(len(by_loc), 5)
        for obj in by_loc.values():
            self.assertFalse(obj["editable"], obj)
        grouped = [r["code"] for r in by_loc[(1, 1)]["reject_reasons"]]
        self.assertIn("ERR_PLOT_GROUPED", grouped)
        self.assertIn("ERR_PLOT_COLOR_MAPPED", grouped)
        self.assertIn("ERR_PLOT_COLOR_NOT_SOLID", grouped)
        l2_codes = [r["code"] for r in by_loc[(2, 1)]["reject_reasons"]]
        self.assertIn("ERR_PLOT_SOURCE_FORMULA_OR_LOCKED", l2_codes)
        # plan attempts are rejected; nothing written
        for loc, code in (
            ((1, 1), "ERR_TARGET_NOT_EDITABLE"),
            ((2, 1), "ERR_TARGET_NOT_EDITABLE"),
            ((2, 2), "ERR_TARGET_NOT_EDITABLE"),
        ):
            rej = ono.edit_plan_change(
                ws, "r0", by_loc[loc]["ref"], [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]
            )
            self.assertEqual(rej["status"], "rejected")
            self.assertEqual(rej["error_code"], code)
        self.assertEqual(sorted(p.name for p in (ws / "revisions").iterdir()), ["r0"])
        self.assertEqual(_sha(self.s2), sha_before)
        # formula column still intact in r0 snapshot
        import origin_builder as ob

        with ob.origin_session() as op:
            op.open(str(ws / "revisions" / "r0" / "project.opju"), readonly=True, asksave=False)
            wb = next(w for w in op.pages("w") if str(w.name) == "S2Data")
            derived = next(s for s in wb if str(s.name) == "Derived")
            self.assertEqual(str(derived.obj[2].GetStrProp("formula") or "").strip(), "col(B)*1.5")

    def test_05_s3_chinese_complex_path_end_to_end(self):
        sha_before = _sha(self.s3)
        ws = self.tmp_root / "ws_s3"
        ins = ono.inspect_edit_project(self.s3, ws)
        self.assertEqual(ins["status"], "success")
        self.assertEqual(len(ins["objects"]), 4)
        self.assertTrue(all(o["ref"].startswith("w") and "-r0-g" in o["ref"] for o in ins["objects"]))
        g2_p2_ref = next(o["ref"] for o in ins["objects"] if o["page_short_name"] == "CycleB" and o["plot_num"] == 2)
        plan = ono.edit_plan_change(
            ws, "r0", g2_p2_ref, [{"property": "line_color", "expected": "#FF0000", "value": "#C00000"}]
        )
        self.assertEqual(plan["status"], "success", plan)
        res = ono.edit_apply_plan(ws, plan["plan_id"], "s3-color-1")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["revision"], "r1")
        pc = res["preview_comparison"]
        self.assertTrue(pc["CycleA"]["byte_identical"])
        self.assertTrue(pc["CycleB"]["region_audit"]["ok"])
        self.assertEqual(_sha(self.s3), sha_before)
        undone = ono.edit_undo_change(ws, "r1", "s3-undo-1")
        self.assertEqual(undone["status"], "success")
        self.assertEqual(undone["revision"], "r0")
        self.assertTrue((ws / "revisions" / "r1" / "project.opju").is_file())

    def test_06_pure_black_indexed_curve_recolor_native(self):
        import origin_builder as ob

        blk_opju = self.tmp_root / "black_line.opju"
        with ob.origin_session() as op:
            op.new()
            wb = op.new_book("w", "BlkData")
            wks = wb[0]
            wks.from_list(0, [0.0, 2.0, 4.0, 6.0, 8.0, 10.0])
            wks.from_list(1, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
            wks.set_label(0, "Time", "L")
            wks.set_label(1, "BlackSample", "L")
            gp = op.new_graph("BlkGraph")
            gl = gp[0]
            gl.add_plot(wks, coly=1, colx=0, type="l")
            gl.set_xlim(0.0, 10.0)
            gl.set_ylim(0.0, 10.0)
            gl.lt_exec("range __b = [BlkGraph]1!1; set __b -c 1; del -v __b;")
            op.save(str(blk_opju))
        ws = self.tmp_root / "ws_blk"
        ins = ono.inspect_edit_project(blk_opju, ws)
        self.assertEqual(ins["status"], "success", ins)
        obj = ins["objects"][0]
        self.assertTrue(obj["editable"], obj)
        self.assertEqual(obj["line_color"], "#000000")
        plan = ono.edit_plan_change(
            ws, "r0", obj["ref"], [{"property": "line_color", "expected": "#000000", "value": "#174A83"}]
        )
        self.assertEqual(plan["status"], "success", plan)
        res = ono.edit_apply_plan(ws, plan["plan_id"], "blk-recolor-1")
        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["revision"], "r1")
        self.assertTrue(res["reopen_verified"])
        self.assertTrue(res["preview_comparison"]["BlkGraph"]["region_audit"]["ok"])

    def test_07_d1_multiturn_line_style_scatter_and_line_symbol_native(self):
        """D1 exit gate: 5 consecutive edits (line_style, open scatter, black scatter, decoupled line_symbol),
        2 undos, then branch re-edit, verifying reopen diff, pixel audit, parent chain, and untouched SHA-256."""
        import origin_builder as ob
        import origin_theme as ot

        d1_opju = self.tmp_root / "d1_multiturn.opju"
        with ob.origin_session() as op:
            op.new()
            wb = op.new_book("w", "D1Data")
            wks = wb[0]
            xs = [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]
            wks.from_list(0, xs, lname="时间", units="s", axis="X")
            wks.from_list(1, [8.2, 8.6, 8.4, 8.9, 8.7, 9.1], lname="纯折线", units="mV", axis="Y")
            wks.from_list(2, [5.4, 5.8, 5.6, 6.1, 5.9, 6.2], lname="空心散点", units="mV", axis="Y")
            wks.from_list(3, [3.1, 3.5, 3.3, 3.8, 3.6, 3.9], lname="黑散点", units="mV", axis="Y")
            wks.from_list(4, [0.9, 1.3, 1.1, 1.6, 1.4, 1.8], lname="点线图", units="mV", axis="Y")

            gp = op.new_graph("D1Mix")
            gp.lname = "D1 混合图"
            gl = gp[0]
            p1 = gl.add_plot(wks, coly=1, colx=0, type="l")
            p1.color = "#FF0000"
            p2 = gl.add_plot(wks, coly=2, colx=0, type="s")
            p2.color = "#2E7D32"
            gl.lt_exec("range __p2 = [D1Mix]1!2; set __p2 -k 2; set __p2 -kf 2; set __p2 -z 9; del -v __p2;")
            gl.add_plot(wks, coly=3, colx=0, type="s")  # default pure black scatter
            p4 = gl.add_plot(wks, coly=4, colx=0, type="y")
            p4.color = "#AA3377"
            gl.set_xlim(-0.5, 10.5)
            gl.set_ylim(0.0, 10.5)
            ob.set_graph_page_inches(gp, 8.0, 6.0)
            op.wait("r")
            ob.save_working_project(op, d1_opju)

        sha_src = _sha(d1_opju)
        ws = self.tmp_root / "ws_d1_multi"
        ins = ono.inspect_edit_project(d1_opju, ws)
        self.assertEqual(ins["status"], "success", ins)
        by_p = {o["plot_num"]: o for o in ins["objects"]}
        self.assertEqual([by_p[i]["curve_kind"] for i in (1, 2, 3, 4)], ["line", "scatter", "scatter", "line_symbol"])
        for i in (1, 2, 3, 4):
            self.assertTrue(by_p[i]["editable"], by_p[i])
        self.assertEqual(by_p[1]["line_style"], "solid")
        self.assertEqual(by_p[2]["symbol_color"], "#2E7D32")
        self.assertEqual(by_p[3]["symbol_color"], "#000000")
        self.assertEqual(by_p[4]["line_color"], "#AA3377")
        self.assertEqual(by_p[4]["symbol_color"], "#AA3377")

        def _ref(rev: str, pnum: int) -> str:
            return by_p[pnum]["ref"].replace("-r0-", f"-{rev}-")

        # Turn 1 (r0 -> r1): line_style solid -> dash on plot 1
        pl1 = ono.edit_plan_change(ws, "r0", _ref("r0", 1), [{"property": "line_style", "expected": "solid", "value": "dash"}])
        self.assertEqual(pl1["status"], "success", pl1)
        r1 = ono.edit_apply_plan(ws, pl1["plan_id"], "d1-t1")
        self.assertEqual(r1["status"], "success", r1)
        self.assertEqual(sorted(d["path"] for d in r1["diff"]), ["pages.1.layers.1.plots.1.line_style", "pages.1.layers.1.plots.1.line_style_code"])
        self.assertTrue(r1["preview_comparison"]["D1Mix"]["region_audit"]["ok"], r1["preview_comparison"])

        # Turn 2 (r1 -> r2): open scatter (plot 2) symbol_color + fractional symbol_size_pt (must preserve open interior=2)
        pl2 = ono.edit_plan_change(
            ws, "r1", _ref("r1", 2),
            [
                {"property": "symbol_color", "expected": "#2E7D32", "value": "#174A83"},
                {"property": "symbol_size_pt", "expected": 9.0, "value": 13.5},
            ],
        )
        self.assertEqual(pl2["status"], "success", pl2)
        r2 = ono.edit_apply_plan(ws, pl2["plan_id"], "d1-t2")
        self.assertEqual(r2["status"], "success", r2)
        self.assertEqual(
            sorted(d["path"] for d in r2["diff"]),
            [
                "pages.1.layers.1.plots.2.primary_color",
                "pages.1.layers.1.plots.2.symbol_color",
                "pages.1.layers.1.plots.2.symbol_size_pt",
            ],
        )
        self.assertTrue(r2["preview_comparison"]["D1Mix"]["region_audit"]["ok"], r2["preview_comparison"])

        # Turn 3 (r2 -> r3): default pure-black scatter (plot 3) #000000 -> #00796B
        pl3 = ono.edit_plan_change(
            ws, "r2", _ref("r2", 3), [{"property": "symbol_color", "expected": "#000000", "value": "#00796B"}]
        )
        self.assertEqual(pl3["status"], "success", pl3)
        r3 = ono.edit_apply_plan(ws, pl3["plan_id"], "d1-t3")
        self.assertEqual(r3["status"], "success", r3)
        self.assertTrue(r3["preview_comparison"]["D1Mix"]["region_audit"]["ok"], r3["preview_comparison"])

        # Turn 4 (r3 -> r4): line_symbol (plot 4) ONLY symbol_color -> #D95F02 (line_color MUST stay #AA3377!)
        pl4 = ono.edit_plan_change(
            ws, "r3", _ref("r3", 4), [{"property": "symbol_color", "expected": "#AA3377", "value": "#D95F02"}]
        )
        self.assertEqual(pl4["status"], "success", pl4)
        r4 = ono.edit_apply_plan(ws, pl4["plan_id"], "d1-t4")
        self.assertEqual(r4["status"], "success", r4)
        self.assertEqual(sorted(d["path"] for d in r4["diff"]), ["pages.1.layers.1.plots.4.symbol_color"])
        self.assertTrue(r4["preview_comparison"]["D1Mix"]["region_audit"]["ok"], r4["preview_comparison"])

        # Turn 5 (r4 -> r5): line_symbol (plot 4) ONLY line_color -> #174A83 + line_style -> dash_dot (symbol_color stays #D95F02!)
        pl5 = ono.edit_plan_change(
            ws, "r4", _ref("r4", 4),
            [
                {"property": "line_color", "expected": "#AA3377", "value": "#174A83"},
                {"property": "line_style", "expected": "solid", "value": "dash_dot"},
            ],
        )
        self.assertEqual(pl5["status"], "success", pl5)
        r5 = ono.edit_apply_plan(ws, pl5["plan_id"], "d1-t5")
        self.assertEqual(r5["status"], "success", r5)
        self.assertEqual(
            sorted(d["path"] for d in r5["diff"]),
            [
                "pages.1.layers.1.plots.4.line_color",
                "pages.1.layers.1.plots.4.line_style",
                "pages.1.layers.1.plots.4.line_style_code",
                "pages.1.layers.1.plots.4.primary_color",
            ],
        )
        self.assertTrue(r5["preview_comparison"]["D1Mix"]["region_audit"]["ok"], r5["preview_comparison"])

        # Record r0..r5 project hashes before undo + branch re-edit
        rev_hashes = {rv: _sha(ws / "revisions" / rv / "project.opju") for rv in ("r0", "r1", "r2", "r3", "r4", "r5")}

        # Undo 2 times: r5 -> r4 -> r3, then branch edit r3 -> r6 (line_width_pt + line_style on plot 1)
        u1 = ono.edit_undo_change(ws, "r5", "d1-u1")
        self.assertEqual(u1["revision"], "r4")
        u2 = ono.edit_undo_change(ws, "r4", "d1-u2")
        self.assertEqual(u2["revision"], "r3")
        pl6 = ono.edit_plan_change(
            ws, "r3", _ref("r3", 1),
            [
                {"property": "line_width_pt", "expected": 0.5, "value": 2.0},
                {"property": "line_style", "expected": "dash", "value": "dot"},
            ],
        )
        self.assertEqual(pl6["status"], "success", pl6)
        r6 = ono.edit_apply_plan(ws, pl6["plan_id"], "d1-t6")
        self.assertEqual(r6["status"], "success", r6)
        self.assertEqual(r6["revision"], "r6")
        self.assertEqual(r6["parent_revision"], "r3")
        self.assertTrue(r6["preview_comparison"]["D1Mix"]["region_audit"]["ok"], r6["preview_comparison"])

        # Source and every historical revision file are byte-unchanged
        self.assertEqual(_sha(d1_opju), sha_src)
        for rv, old_h in rev_hashes.items():
            self.assertEqual(_sha(ws / "revisions" / rv / "project.opju"), old_h)

        # Independent raw originpro verification on r5 (decoupled line_symbol + open scatter interior preserved)
        with ob.origin_session() as op:
            ob.open_working_project(op, ws / "revisions" / "r5" / "project.opju", readonly=True)
            gp = op.find_graph("D1Mix")
            gl = gp[0]
            plist = gl.plot_list()
            # plot 2: open circle interior=2 preserved, size=13.5
            self.assertEqual(int(plist[1].symbol_interior), 2)
            self.assertAlmostEqual(float(plist[1].symbol_size), 13.5, places=1)
            # plot 4: Line.Color = #174A83, Line.Style = 3 (dash_dot), Symbol.EdgeColor = #D95F02
            th4 = plist[3].obj.Theme
            ln4 = ono._edit_theme_child(th4, "Line")
            sn4 = ono._edit_theme_child(th4, "Symbol")
            self.assertEqual(int(ln4.GetIntValue("Color")), int(ot.hex_to_origin_rgb_int("#174A83")))
            self.assertEqual(int(ln4.GetIntValue("Style")), 3)
            self.assertEqual(int(sn4.GetIntValue("EdgeColor")), int(ot.hex_to_origin_rgb_int("#D95F02")))

    def test_08_d1_scatter_boundaries_rejected_native(self):
        """S2 D1 boundaries: grouped scatter, colormap scatter, independent FillColor scatter, and formula scatter."""
        import origin_builder as ob
        import origin_theme as ot

        b_opju = self.tmp_root / "d1_boundaries.opju"
        with ob.origin_session() as op:
            op.new()
            wb = op.new_book("w", "D1BData")
            wks = wb[0]
            xs = [1.0, 2.0, 3.0, 4.0, 5.0]
            wks.from_list(0, xs, lname="X", axis="X")
            wks.from_list(1, [1.0, 2.0, 3.0, 2.5, 4.0], lname="Grp1", axis="Y")
            wks.from_list(2, [1.5, 2.5, 3.5, 3.0, 4.5], lname="Grp2", axis="Y")
            wks.from_list(3, [2.0, 3.0, 4.0, 3.5, 5.0], lname="CmapScat", axis="Y")
            wks.from_list(4, [2.5, 3.5, 4.5, 4.0, 5.5], lname="CustomFillScat", axis="Y")
            wks.from_list(5, [0.0] * 5, lname="FormulaScat", axis="Y")
            wks.set_formula(5, "col(B)*2")
            op.wait("r")

            gp = op.new_graph("D1Bound")
            gl = gp[0]
            gl.add_plot(wks, coly=1, colx=0, type="s")
            gl.add_plot(wks, coly=2, colx=0, type="s")
            gl.group(True, 0, 1)

            p3 = gl.add_plot(wks, coly=3, colx=0, type="s")
            p3.colormap = "Fire"

            p4 = gl.add_plot(wks, coly=4, colx=0, type="s")
            th4 = p4.obj.Theme
            sn4 = ono._edit_theme_child(th4, "Symbol")
            sn4.SetIntValue(int(ot.hex_to_origin_rgb_int("#174A83")), "EdgeColor")
            sn4.SetIntValue(int(ot.hex_to_origin_rgb_int("#FF0000")), "FillColor")
            p4.obj.Theme = th4

            p5 = gl.add_plot(wks, coly=5, colx=0, type="s")
            p5.color = "#174A83"
            op.wait("r")
            ob.save_working_project(op, b_opju)

        ws = self.tmp_root / "ws_d1_bound"
        ins = ono.inspect_edit_project(b_opju, ws)
        self.assertEqual(ins["status"], "success", ins)
        by_p = {o["plot_num"]: o for o in ins["objects"]}
        self.assertEqual(len(by_p), 5)
        for pnum in (1, 2, 3, 4, 5):
            self.assertFalse(by_p[pnum]["editable"], by_p[pnum])
        self.assertIn("ERR_PLOT_GROUPED", [r["code"] for r in by_p[1]["reject_reasons"]])
        self.assertIn("ERR_PLOT_COLOR_MAPPED", [r["code"] for r in by_p[3]["reject_reasons"]])
        self.assertIn("ERR_PLOT_SYMBOL_CUSTOM_FILL", [r["code"] for r in by_p[4]["reject_reasons"]])
        self.assertIn("ERR_PLOT_SOURCE_FORMULA_OR_LOCKED", [r["code"] for r in by_p[5]["reject_reasons"]])
        self.assertEqual(sorted(p.name for p in (ws / "revisions").iterdir()), ["r0"])

    def test_09_d2_legend_position_fsize_undo_replay_native(self):
        """D2 native e2e: legend position_preset, fractional font_size_pt, combined anchor+fsize, replay, undo & raw readback."""
        import origin_builder as ob

        d2_opju = self.tmp_root / "d2_legend.opju"
        with ob.origin_session() as op:
            op.new()
            wb = op.new_book("w", "D2LegData")
            wks = wb[0]
            wks.from_list(0, [0.0, 1.0, 2.0, 3.0, 4.0], lname="X", units="s", axis="X")
            wks.from_list(1, [1.0, 2.0, 1.9, 3.1, 2.8], lname="Alpha", units="mV", axis="Y")
            wks.from_list(2, [0.6, 1.3, 2.2, 2.6, 3.6], lname="Beta", units="mV", axis="Y")
            gp = op.new_graph("D2Leg")
            gl = gp[0]
            p1 = gl.add_plot(wks, coly=1, colx=0, type="l")
            p1.color = "#174A83"
            p2 = gl.add_plot(wks, coly=2, colx=0, type="l")
            p2.color = "#D95F02"
            gl.rescale()
            orig_leg_text = "\\l(1) %(1)\r\n\\l(2) %(2)"
            gl.obj.GraphObjects("Legend").Text = orig_leg_text
            ob.set_graph_page_inches(gp, 8.0, 6.0)
            op.wait("r")
            ob.save_working_project(op, d2_opju)

        sha_src = _sha(d2_opju)
        ws = self.tmp_root / "ws_d2_leg"
        ins = ono.inspect_edit_project(d2_opju, ws)
        self.assertEqual(ins["status"], "success", ins)
        self.assertEqual(len(ins["objects"]), 2)
        self.assertEqual(len(ins["legends"]), 1)
        leg0 = ins["legends"][0]
        self.assertTrue(leg0["editable"], leg0)
        self.assertEqual(leg0["raw_text"], orig_leg_text)
        self.assertEqual(leg0["editable_properties"], ["position_preset", "anchor_page_pct", "font_size_pt"])

        def _lref(rev: str) -> str:
            return leg0["ref"].replace("-r0-", f"-{rev}-")

        # Turn 1 (r0 -> r1): position_preset -> bottom_right
        pl1 = ono.edit_plan_change(
            ws, "r0", _lref("r0"),
            [{"property": "position_preset", "expected": leg0["position_preset"], "value": "bottom_right"}],
        )
        self.assertEqual(pl1["status"], "success", pl1)
        r1 = ono.edit_apply_plan(ws, pl1["plan_id"], "d2-t1")
        self.assertEqual(r1["status"], "success", r1)
        self.assertTrue(r1["reopen_verified"])
        self.assertTrue(r1["audit"]["passed"], r1["audit"])
        self.assertTrue(r1["preview_comparison"]["D2Leg"]["region_audit"]["ok"], r1["preview_comparison"])
        self.assertEqual(r1["preview_comparison"]["D2Leg"]["region_audit"]["outside_allowed_pixels"], 0)
        man1 = pio.edit_ws_read_revision_manifest(ws, pio.edit_ws_load(ws), "r1")
        leg1 = man1["inventory"]["pages"][0]["layers"][0]["legend"]
        self.assertEqual(leg1["position_preset"], "bottom_right")
        self.assertEqual(leg1["raw_text"], orig_leg_text)

        # Turn 2 (r1 -> r2): fractional font_size_pt -> 14.5
        pl2 = ono.edit_plan_change(
            ws, "r1", _lref("r1"),
            [{"property": "font_size_pt", "expected": leg1["font_size_pt"], "value": 14.5}],
        )
        self.assertEqual(pl2["status"], "success", pl2)
        r2 = ono.edit_apply_plan(ws, pl2["plan_id"], "d2-t2")
        self.assertEqual(r2["status"], "success", r2)
        self.assertTrue(r2["audit"]["passed"], r2["audit"])
        self.assertTrue(r2["preview_comparison"]["D2Leg"]["region_audit"]["ok"], r2["preview_comparison"])
        self.assertEqual(r2["preview_comparison"]["D2Leg"]["region_audit"]["outside_allowed_pixels"], 0)
        man2 = pio.edit_ws_read_revision_manifest(ws, pio.edit_ws_load(ws), "r2")
        leg2 = man2["inventory"]["pages"][0]["layers"][0]["legend"]
        self.assertAlmostEqual(float(leg2["font_size_pt"]), 14.5, places=2)
        self.assertEqual(leg2["raw_text"], orig_leg_text)

        # Turn 3 (r2 -> r3): combined anchor_page_pct + font_size_pt
        pl3 = ono.edit_plan_change(
            ws, "r2", _lref("r2"),
            [
                {"property": "anchor_page_pct", "expected": leg2["anchor_page_pct"], "value": [22.0, 20.0]},
                {"property": "font_size_pt", "expected": 14.5, "value": 16.0},
            ],
        )
        self.assertEqual(pl3["status"], "success", pl3)
        r3 = ono.edit_apply_plan(ws, pl3["plan_id"], "d2-t3")
        self.assertEqual(r3["status"], "success", r3)
        self.assertTrue(r3["audit"]["passed"], r3["audit"])
        self.assertTrue(r3["preview_comparison"]["D2Leg"]["region_audit"]["ok"], r3["preview_comparison"])
        self.assertEqual(r3["preview_comparison"]["D2Leg"]["region_audit"]["outside_allowed_pixels"], 0)

        # Idempotent replay
        r3b = ono.edit_apply_plan(ws, pl3["plan_id"], "d2-t3")
        self.assertTrue(r3b["idempotent_replay"])
        self.assertEqual(r3b["revision"], "r3")

        # Undo r3 -> r2 and verify hashes preserved
        rev_hashes = {rv: _sha(ws / "revisions" / rv / "project.opju") for rv in ("r0", "r1", "r2", "r3")}
        u1 = ono.edit_undo_change(ws, "r3", "d2-undo-1")
        self.assertEqual(u1["status"], "success")
        self.assertEqual(u1["revision"], "r2")
        self.assertEqual(_sha(d2_opju), sha_src)
        for rv, old_h in rev_hashes.items():
            self.assertEqual(_sha(ws / "revisions" / rv / "project.opju"), old_h)

        # Independent raw originpro verification on r3
        with ob.origin_session() as op:
            pio.reopen_project_readonly(op, ws / "revisions" / "r3" / "project.opju", open_fn=ob.open_working_project)
            gp = op.find_graph("D2Leg")
            gl = gp[0]
            ob.activate_layer(op, gp, 1)
            go = gl.obj.GraphObjects("Legend")
            self.assertEqual(str(go.Text), orig_leg_text)
            self.assertAlmostEqual(float(op.lt_float("Legend.fsize")), 16.0, places=2)
            self.assertEqual(int(round(float(op.lt_float("Legend.attach")))), 1)

    def test_10_d2_legend_boundaries_rejected_native(self):
        """D2 native boundaries: hidden legend, multiple legends, inline font override, and polar non-2D layer."""
        import origin_builder as ob

        b_opju = self.tmp_root / "d2_leg_boundaries.opju"
        with ob.origin_session() as op:
            op.new()
            wb = op.new_book("w", "D2BData")
            wks = wb[0]
            wks.from_list(0, [1.0, 2.0, 3.0, 4.0], lname="X", axis="X")
            wks.from_list(1, [1.5, 2.5, 2.0, 3.5], lname="Y", axis="Y")

            g1 = op.new_graph("HidLeg")
            g1[0].add_plot(wks, coly=1, colx=0, type="l")
            ob.activate_layer(op, g1, 1)
            g1[0].lt_exec("Legend.show=0;")

            g2 = op.new_graph("MulLeg")
            g2[0].add_plot(wks, coly=1, colx=0, type="l")
            ob.activate_layer(op, g2, 1)
            g2[0].lt_exec('label -s -n ExtraLeg "\\l(1) Extra";')

            g3 = op.new_graph("RichLeg")
            g3[0].add_plot(wks, coly=1, colx=0, type="l")
            g3[0].obj.GraphObjects("Legend").Text = "\\l(1) \\f:Times New Roman(%(1))"

            g4 = op.new_graph("PolarLeg", template="polar")
            g4[0].add_plot(wks, coly=1, colx=0, type="l")
            op.wait("r")
            ob.save_working_project(op, b_opju)

        ws = self.tmp_root / "ws_d2_bound"
        ins = ono.inspect_edit_project(b_opju, ws)
        self.assertEqual(ins["status"], "success", ins)
        by_g = {lg["page_short_name"]: lg for lg in ins["legends"]}
        self.assertEqual(set(by_g.keys()), {"HidLeg", "MulLeg", "RichLeg", "PolarLeg"})
        expected_codes = {
            "HidLeg": "ERR_LEGEND_HIDDEN",
            "MulLeg": "ERR_LEGEND_MULTIPLE",
            "RichLeg": "ERR_LEGEND_INLINE_FONT_OVERRIDE",
            "PolarLeg": "ERR_LAYER_NOT_2D_CARTESIAN",
        }
        for gname, want_code in expected_codes.items():
            lg = by_g[gname]
            self.assertFalse(lg["editable"], lg)
            self.assertIn(want_code, [r["code"] for r in lg["reject_reasons"]], (gname, lg))
            rej = ono.edit_plan_change(
                ws, "r0", lg["ref"], [{"property": "font_size_pt", "expected": 18.0, "value": 14.0}]
            )
            self.assertEqual(rej["status"], "rejected")
            self.assertEqual(rej["error_code"], "ERR_TARGET_NOT_EDITABLE")
        self.assertEqual(sorted(p.name for p in (ws / "revisions").iterdir()), ["r0"])

    def test_11_d3_axis_limits_titles_undo_replay_native(self):
        """D3 native e2e: linear xlim/ylim, XB/YL CJK+subscript titles + fsize, log10 xlim, undo, replay & raw readback."""
        import origin_builder as ob

        d3_opju = self.tmp_root / "d3_axes.opju"
        orig_leg_text = "\\l(1) %(1)"
        with ob.origin_session() as op:
            op.new()
            wb = op.new_book("w", "D3Data")
            wks = wb[0]
            wks.from_list(0, [1.0, 2.0, 5.0, 10.0, 50.0, 100.0], lname="Time", units="s", axis="X")
            wks.from_list(1, [5.0, 12.0, 20.0, 32.0, 44.0, 55.0], lname="Voltage", units="mV", axis="Y")

            g1 = op.new_graph("D3Lin")
            gl1 = g1[0]
            p1 = gl1.add_plot(wks, coly=1, colx=0, type="l")
            p1.color = "#174A83"
            gl1.rescale()
            gl1.axis("x").limits = (-1.0, 110.0)
            gl1.axis("y").limits = (0.0, 60.0)
            gl1.obj.GraphObjects("Legend").Text = orig_leg_text
            ob.set_graph_page_inches(g1, 8.0, 6.0)

            g2 = op.new_graph("D3Log")
            gl2 = g2[0]
            p2 = gl2.add_plot(wks, coly=1, colx=0, type="l")
            p2.color = "#D95F02"
            ob.activate_layer(op, g2, 1)
            gl2.lt_exec("layer.x.type=2;")
            gl2.axis("x").limits = (0.5, 500.0)
            gl2.axis("y").limits = (0.0, 60.0)
            ob.set_graph_page_inches(g2, 8.0, 6.0)
            op.wait("r")
            ob.save_working_project(op, d3_opju)

        sha_src = _sha(d3_opju)
        ws = self.tmp_root / "ws_d3_axes"
        ins = ono.inspect_edit_project(d3_opju, ws)
        self.assertEqual(ins["status"], "success", ins)
        g1_ax_x = next(a for a in ins["axes"] if a["page_short_name"] == "D3Lin" and a["axis"] == "x")
        g1_ax_y = next(a for a in ins["axes"] if a["page_short_name"] == "D3Lin" and a["axis"] == "y")
        g2_ax_x = next(a for a in ins["axes"] if a["page_short_name"] == "D3Log" and a["axis"] == "x")
        self.assertTrue(g1_ax_x["editable"] and "limits" in g1_ax_x["editable_properties"], g1_ax_x)
        self.assertTrue(g1_ax_y["editable"] and "limits" in g1_ax_y["editable_properties"], g1_ax_y)
        self.assertEqual(g2_ax_x["scale"], "log10")
        self.assertIn("limits", g2_ax_x["editable_properties"])

        def _ref(base_ref: str, rev: str) -> str:
            return base_ref.replace("-r0-", f"-{rev}-")

        # Turn 1 (r0 -> r1): G1 X limits
        pl1 = ono.edit_plan_change(
            ws, "r0", _ref(g1_ax_x["ref"], "r0"),
            [{"property": "limits", "expected": g1_ax_x["limits"], "value": [-5.0, 120.0]}],
        )
        self.assertEqual(pl1["status"], "success", pl1)
        r1 = ono.edit_apply_plan(ws, pl1["plan_id"], "d3-t1")
        self.assertEqual(r1["status"], "success", r1)
        self.assertTrue(r1["reopen_verified"] and r1["audit"]["passed"], r1)
        self.assertEqual(r1["preview_comparison"]["D3Lin"]["region_audit"]["outside_allowed_pixels"], 0, r1["preview_comparison"])
        self.assertTrue(r1["preview_comparison"]["D3Log"]["byte_identical"])

        # Turn 2 (r1 -> r2): G1 Y limits
        pl2 = ono.edit_plan_change(
            ws, "r1", _ref(g1_ax_y["ref"], "r1"),
            [{"property": "limits", "expected": g1_ax_y["limits"], "value": [-10.0, 80.0]}],
        )
        self.assertEqual(pl2["status"], "success", pl2)
        r2 = ono.edit_apply_plan(ws, pl2["plan_id"], "d3-t2")
        self.assertEqual(r2["status"], "success", r2)
        self.assertTrue(r2["audit"]["passed"], r2)
        self.assertEqual(r2["preview_comparison"]["D3Lin"]["region_audit"]["outside_allowed_pixels"], 0, r2["preview_comparison"])
        self.assertTrue(r2["preview_comparison"]["D3Log"]["byte_identical"])

        # Turn 3 (r2 -> r3): G1 XB CJK+subscript title_text + title_font_size_pt
        xb_txt = r"时间 Time (cm\-(2) s)"
        pl3 = ono.edit_plan_change(
            ws, "r2", _ref(g1_ax_x["ref"], "r2"),
            [
                {"property": "title_text", "expected": g1_ax_x["title_raw_text"], "value": xb_txt},
                {"property": "title_font_size_pt", "expected": g1_ax_x["title_font_size_pt"], "value": 16.5},
            ],
        )
        self.assertEqual(pl3["status"], "success", pl3)
        self.assertIn("axis_title_auto_link_decoupling", [it.get("type") for it in pl3["linked_objects"]])
        r3 = ono.edit_apply_plan(ws, pl3["plan_id"], "d3-t3")
        self.assertEqual(r3["status"], "success", r3)
        self.assertTrue(r3["audit"]["passed"], r3)
        self.assertEqual(r3["preview_comparison"]["D3Lin"]["region_audit"]["outside_allowed_pixels"], 0, r3["preview_comparison"])
        self.assertTrue(r3["preview_comparison"]["D3Log"]["byte_identical"])

        # Turn 4 (r3 -> r4): G1 YL CJK+subscript title_text + title_font_size_pt
        yl_txt = r"电流密度 (mA cm\-(2))"
        pl4 = ono.edit_plan_change(
            ws, "r3", _ref(g1_ax_y["ref"], "r3"),
            [
                {"property": "title_text", "expected": g1_ax_y["title_raw_text"], "value": yl_txt},
                {"property": "title_font_size_pt", "expected": g1_ax_y["title_font_size_pt"], "value": 15.5},
            ],
        )
        self.assertEqual(pl4["status"], "success", pl4)
        r4 = ono.edit_apply_plan(ws, pl4["plan_id"], "d3-t4")
        self.assertEqual(r4["status"], "success", r4)
        self.assertTrue(r4["audit"]["passed"], r4)
        self.assertEqual(r4["preview_comparison"]["D3Lin"]["region_audit"]["outside_allowed_pixels"], 0, r4["preview_comparison"])
        self.assertTrue(r4["preview_comparison"]["D3Log"]["byte_identical"])

        # Turn 5 (r4 -> r5): G2 log10 X limits
        pl5 = ono.edit_plan_change(
            ws, "r4", _ref(g2_ax_x["ref"], "r4"),
            [{"property": "limits", "expected": g2_ax_x["limits"], "value": [0.2, 2000.0]}],
        )
        self.assertEqual(pl5["status"], "success", pl5)
        r5 = ono.edit_apply_plan(ws, pl5["plan_id"], "d3-t5")
        self.assertEqual(r5["status"], "success", r5)
        self.assertTrue(r5["audit"]["passed"], r5)
        self.assertEqual(r5["preview_comparison"]["D3Log"]["region_audit"]["outside_allowed_pixels"], 0, r5["preview_comparison"])
        self.assertTrue(r5["preview_comparison"]["D3Lin"]["byte_identical"])

        # Idempotent replay & undo
        r5b = ono.edit_apply_plan(ws, pl5["plan_id"], "d3-t5")
        self.assertTrue(r5b["idempotent_replay"])
        rev_hashes = {rv: _sha(ws / "revisions" / rv / "project.opju") for rv in ("r0", "r1", "r2", "r3", "r4", "r5")}
        u1 = ono.edit_undo_change(ws, "r5", "d3-undo-1")
        self.assertEqual(u1["status"], "success")
        self.assertEqual(u1["revision"], "r4")
        self.assertEqual(_sha(d3_opju), sha_src)
        for rv, old_h in rev_hashes.items():
            self.assertEqual(_sha(ws / "revisions" / rv / "project.opju"), old_h)

        # Independent raw originpro verification on r4 and r5
        with ob.origin_session() as op:
            pio.reopen_project_readonly(op, ws / "revisions" / "r5" / "project.opju", open_fn=ob.open_working_project)
            gp1 = op.find_graph("D3Lin")
            gl1 = gp1[0]
            ob.activate_layer(op, gp1, 1)
            self.assertAlmostEqual(float(gl1.axis("x").sfrom), -5.0, places=3)
            self.assertAlmostEqual(float(gl1.axis("x").sto), 120.0, places=3)
            self.assertAlmostEqual(float(gl1.axis("y").sfrom), -10.0, places=3)
            self.assertAlmostEqual(float(gl1.axis("y").sto), 80.0, places=3)
            self.assertEqual(str(gl1.obj.GraphObjects("Legend").Text), orig_leg_text)
            self.assertEqual(str(gl1.obj.GraphObjects("XB").Text), xb_txt)
            self.assertEqual(str(gl1.obj.GraphObjects("YL").Text), yl_txt)
            self.assertAlmostEqual(float(op.lt_float("XB.fsize")), 16.5, places=2)
            self.assertAlmostEqual(float(op.lt_float("YL.fsize")), 15.5, places=2)
            gp2 = op.find_graph("D3Log")
            gl2 = gp2[0]
            ob.activate_layer(op, gp2, 1)
            self.assertEqual(int(gl2.axis("x").scale), 2)
            self.assertAlmostEqual(float(gl2.axis("x").sfrom), 0.2, places=3)
            self.assertAlmostEqual(float(gl2.axis("x").sto), 2000.0, places=2)

    def test_12_d3_axis_boundaries_rejected_native(self):
        """D3 native boundaries: linked L1/L2 X axes, hidden XB, non-linear scale, rotated YL, inline font YL, log10 <= 0."""
        import origin_builder as ob

        b_opju = self.tmp_root / "d3_ax_boundaries.opju"
        with ob.origin_session() as op:
            op.new()
            wb = op.new_book("w", "D3BData")
            wks = wb[0]
            wks.from_list(0, [1.0, 2.0, 4.0, 8.0], lname="X", axis="X")
            wks.from_list(1, [1.5, 2.5, 3.0, 4.5], lname="Y1", axis="Y")
            wks.from_list(2, [2.0, 3.5, 4.0, 5.0], lname="Y2", axis="Y")

            # Graph 1: 2 layers with Layer 2 X linked to Layer 1; Y stays unlinked
            g_lnk = op.new_graph("LnkAx")
            g_lnk[0].add_plot(wks, coly=1, colx=0, type="l")
            g_lnk[0].rescale()
            gl_b = g_lnk.add_layer()
            gl_b.add_plot(wks, coly=2, colx=0, type="l")
            gl_b.rescale()
            ob.activate_layer(op, g_lnk, 2)
            gl_b.lt_exec("layer.link=1; layer.x.link=1;")

            # Graph 2: Hidden XB (limits stay editable), inline font YL (limits stay editable)
            g_mix = op.new_graph("MixAx")
            gl_m = g_mix[0]
            gl_m.add_plot(wks, coly=1, colx=0, type="l")
            gl_m.rescale()
            ob.activate_layer(op, g_mix, 1)
            gl_m.lt_exec("XB.show=0;")
            gl_m.obj.GraphObjects("YL").Text = r"\f:Arial(Signal)"

            # Graph 3: Non-linear probability X scale + rotated YL (0 deg instead of 90 deg)
            g_non = op.new_graph("NonLinAx")
            gl_n = g_non[0]
            gl_n.add_plot(wks, coly=1, colx=0, type="l")
            gl_n.rescale()
            ob.activate_layer(op, g_non, 1)
            gl_n.lt_exec("layer.x.type=3; YL.rotate=0;")

            # Graph 4: Log10 X axis
            g_log = op.new_graph("LogAx")
            gl_g = g_log[0]
            gl_g.add_plot(wks, coly=1, colx=0, type="l")
            ob.activate_layer(op, g_log, 1)
            gl_g.lt_exec("layer.x.type=2;")
            gl_g.axis("x").limits = (1.0, 10.0)
            op.wait("r")
            ob.save_working_project(op, b_opju)

        ws = self.tmp_root / "ws_d3_bound"
        ins = ono.inspect_edit_project(b_opju, ws)
        self.assertEqual(ins["status"], "success", ins)
        by_key = {(a["page_short_name"], a["layer_num"], a["axis"]): a for a in ins["axes"]}

        # Bidirectional ERR_AXIS_LINKED on both L1 and L2 X axes, while L1 Y remains editable
        for lnum in (1, 2):
            ax_lx = by_key[("LnkAx", lnum, "x")]
            self.assertIn("ERR_AXIS_LINKED", [r["code"] for r in ax_lx["reject_reasons"]], ax_lx)
            self.assertNotIn("limits", ax_lx["editable_properties"], ax_lx)
            rej_lx = ono.edit_plan_change(
                ws, "r0", ax_lx["ref"], [{"property": "limits", "expected": ax_lx["limits"], "value": [0.0, 9.0]}]
            )
            self.assertEqual(rej_lx["status"], "rejected")
            self.assertIn(rej_lx["error_code"], ("ERR_AXIS_LINKED", "ERR_TARGET_NOT_EDITABLE"))
        self.assertIn("limits", by_key[("LnkAx", 1, "y")]["editable_properties"])

        # MixAx: partial editability keeps limits editable when title is hidden / has inline font override
        mx_x = by_key[("MixAx", 1, "x")]
        self.assertIn("ERR_AXIS_TITLE_HIDDEN", [r["code"] for r in mx_x["reject_reasons"]])
        self.assertEqual(mx_x["editable_properties"], ["limits"])
        rej_mx_t = ono.edit_plan_change(
            ws, "r0", mx_x["ref"], [{"property": "title_text", "expected": mx_x["title_raw_text"], "value": "Time"}]
        )
        self.assertEqual(rej_mx_t["status"], "rejected")
        self.assertEqual(rej_mx_t["error_code"], "ERR_AXIS_TITLE_HIDDEN")

        mx_y = by_key[("MixAx", 1, "y")]
        self.assertIn("ERR_AXIS_TITLE_INLINE_FONT_OVERRIDE", [r["code"] for r in mx_y["reject_reasons"]])
        self.assertEqual(mx_y["editable_properties"], ["limits"])

        # NonLinAx: unsupported probability scale on X, unsupported 0-deg rotation on YL
        nl_x = by_key[("NonLinAx", 1, "x")]
        self.assertIn("ERR_AXIS_SCALE_UNSUPPORTED", [r["code"] for r in nl_x["reject_reasons"]])
        self.assertNotIn("limits", nl_x["editable_properties"])
        nl_y = by_key[("NonLinAx", 1, "y")]
        self.assertIn("ERR_AXIS_TITLE_UNSUPPORTED_ANGLE", [r["code"] for r in nl_y["reject_reasons"]])
        self.assertEqual(nl_y["editable_properties"], ["limits"])

        # LogAx X: log10 rejects [0.0, 100.0] at plan-edit
        lg_x = by_key[("LogAx", 1, "x")]
        rej_log = ono.edit_plan_change(
            ws, "r0", lg_x["ref"], [{"property": "limits", "expected": lg_x["limits"], "value": [0.0, 100.0]}]
        )
        self.assertEqual(rej_log["status"], "rejected")
        self.assertEqual(rej_log["error_code"], "ERR_OUT_OF_RANGE")
        self.assertEqual(sorted(p.name for p in (ws / "revisions").iterdir()), ["r0"])

    def test_13_d4_cross_graph_and_cross_project_style_copy_and_5_edits_2_undos_native(self):
        """D4 exit gate: 5 consecutive edits, 2 undos + branch edit, cross-graph & cross-project style copy."""
        import origin_builder as ob

        main_opju = self.tmp_root / "d4_main.opju"
        ext_opju = self.tmp_root / "d4_ext_ref.opju"
        raw_x = [0.0, 2.0, 4.0, 6.0, 8.0]
        raw_y1 = [1.0, 4.0, 3.0, 5.0, 4.5]
        raw_y2 = [2.0, 2.5, 4.0, 3.5, 5.5]
        with ob.origin_session() as op:
            op.new()
            wb = op.new_book("w", "D4MainData")
            wks = wb[0]
            wks.from_list(0, raw_x, lname="Time", axis="X")
            wks.from_list(1, raw_y1, lname="SampleA", axis="Y")
            wks.from_list(2, raw_y2, lname="SampleB", axis="Y")

            for gname, coly in (("D4G1", 1), ("D4G2", 2)):
                gp = op.new_graph(gname)
                gl = gp[0]
                gl.add_plot(wks, coly=coly, colx=0, type="l")
                gl.rescale()
                ob.activate_layer(op, gp, 1)
                gl.lt_exec(
                    f"range rp=[{gname}]1!1; set rp -c color(#FF0000); set rp -w 250; set rp -d 0; del -v rp; "
                    "XB.fsize=22; YL.fsize=22; legend -r; Legend.fsize=18;"
                )
            op.wait("r")
            ob.save_working_project(op, main_opju)

            # Separate reference project B for cross-project style copy
            op.new()
            wb2 = op.new_book("w", "D4ExtData")
            wks2 = wb2[0]
            wks2.from_list(0, [10.0, 20.0, 30.0], lname="Voltage", axis="X")
            wks2.from_list(1, [0.1, 0.5, 0.9], lname="Current", axis="Y")
            gp_ext = op.new_graph("ExtStyle")
            gl_ext = gp_ext[0]
            gl_ext.add_plot(wks2, coly=1, colx=0, type="l")
            gl_ext.rescale()
            ob.activate_layer(op, gp_ext, 1)
            gl_ext.lt_exec(
                "range rp=[ExtStyle]1!1; set rp -c color(#2E7D32); set rp -w 1250; set rp -d 1; del -v rp; "
                "XB.fsize=16; Legend.fsize=14;"
            )
            op.wait("r")
            ob.save_working_project(op, ext_opju)

        sha_main_src = _sha(main_opju)
        sha_ext_src = _sha(ext_opju)
        ws_main = self.tmp_root / "ws_d4_main"
        ws_ext = self.tmp_root / "ws_d4_ext"
        ins_ext = ono.inspect_edit_project(ext_opju, ws_ext)
        ins_main = ono.inspect_edit_project(main_opju, ws_main)
        self.assertEqual(ins_ext["status"], "success", ins_ext)
        self.assertEqual(ins_main["status"], "success", ins_main)

        g1_p = next(o for o in ins_main["objects"] if o["page_short_name"] == "D4G1" and o["plot_num"] == 1)
        g2_p = next(o for o in ins_main["objects"] if o["page_short_name"] == "D4G2" and o["plot_num"] == 1)
        g1_leg = next(lg for lg in ins_main["legends"] if lg["page_short_name"] == "D4G1")
        g2_leg = next(lg for lg in ins_main["legends"] if lg["page_short_name"] == "D4G2")
        g1_ax = next(ax for ax in ins_main["axes"] if ax["page_short_name"] == "D4G1" and ax["axis"] == "x")
        g2_ax = next(ax for ax in ins_main["axes"] if ax["page_short_name"] == "D4G2" and ax["axis"] == "x")
        g2_xlim_orig = list(g2_ax["limits"])
        g2_xtitle_orig = str(g2_ax["title_raw_text"])

        def _commit_plan(plan_res, req_id):
            self.assertEqual(plan_res.get("status"), "success", (req_id, plan_res))
            ap = ono.edit_apply_plan(ws_main, plan_res["plan_id"], req_id)
            self.assertEqual(ap.get("status"), "success", (req_id, ap))
            self.assertTrue(ap.get("reopen_verified"))
            self.assertTrue((ap.get("audit") or {}).get("passed"), ap.get("audit"))
            return ap

        # 5 consecutive edits r0 -> r5 (D1 curve, D2 legend, D3 axis fsize, D4 cross-graph copy)
        ap1 = _commit_plan(
            ono.edit_plan_change(ws_main, "r0", g1_p["ref"], [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}]),
            "d4-e1",
        )
        self.assertEqual(ap1["revision"], "r1")

        ap2 = _commit_plan(
            ono.edit_plan_change(
                ws_main,
                "r1",
                g1_p["ref"].replace("-r0-", "-r1-"),
                [
                    {"property": "line_width_pt", "expected": 0.5, "value": 2.0},
                    {"property": "line_style", "expected": "solid", "value": "dash"},
                ],
            ),
            "d4-e2",
        )
        self.assertEqual(ap2["revision"], "r2")

        ap3 = _commit_plan(
            ono.edit_plan_change(
                ws_main,
                "r2",
                g1_leg["ref"].replace("-r0-", "-r2-"),
                [
                    {"property": "position_preset", "expected": g1_leg["position_preset"], "value": "bottom_right"},
                    {"property": "font_size_pt", "expected": g1_leg["font_size_pt"], "value": 15.0},
                ],
            ),
            "d4-e3",
        )
        self.assertEqual(ap3["revision"], "r3")

        ap4 = _commit_plan(
            ono.edit_plan_change(
                ws_main,
                "r3",
                g1_ax["ref"].replace("-r0-", "-r3-"),
                [{"property": "title_font_size_pt", "expected": g1_ax["title_font_size_pt"], "value": 18.0}],
            ),
            "d4-e4",
        )
        self.assertEqual(ap4["revision"], "r4")

        # Edit 5: Same-project cross-graph copy D4G1 curve style -> D4G2 curve style
        ap5 = _commit_plan(
            ono.edit_plan_change(
                ws_main,
                "r4",
                g2_p["ref"].replace("-r0-", "-r4-"),
                copy_from={"source_ref": g1_p["ref"].replace("-r0-", "-r4-")},
            ),
            "d4-e5",
        )
        self.assertEqual(ap5["revision"], "r5")
        self.assertTrue(ap5["preview_comparison"]["D4G1"]["byte_identical"])
        self.assertEqual(ap5["preview_comparison"]["D4G2"]["region_audit"]["outside_allowed_pixels"], 0)

        # Undo 2 steps: r5 -> r4 -> r3, verifying all revision hashes stay intact
        rev_hashes_5 = {rv: _sha(ws_main / "revisions" / rv / "project.opju") for rv in ("r0", "r1", "r2", "r3", "r4", "r5")}
        u1 = ono.edit_undo_change(ws_main, "r5", "d4-u1")
        self.assertEqual((u1["status"], u1["revision"]), ("success", "r4"))
        u2 = ono.edit_undo_change(ws_main, "r4", "d4-u2")
        self.assertEqual((u2["status"], u2["revision"]), ("success", "r3"))

        # Branch edits after 2 undos: cross-project style copy from ext_opju -> D4G2 curve (r6), legend (r7), axis fsize (r8)
        ext_p = ins_ext["objects"][0]
        ext_leg = ins_ext["legends"][0]
        ext_ax = next(a for a in ins_ext["axes"] if a["axis"] == "x")

        pl6 = ono.edit_plan_change(
            ws_main,
            "r3",
            g2_p["ref"].replace("-r0-", "-r3-"),
            copy_from={"source_ref": ext_p["ref"], "source_workspace": str(ws_ext)},
        )
        self.assertEqual(pl6["new_values"], {"line_color": "#2E7D32", "line_width_pt": 2.5, "line_style": "dash"})
        ap6 = _commit_plan(pl6, "d4-b6")
        self.assertEqual(ap6["revision"], "r6")

        pl7 = ono.edit_plan_change(
            ws_main,
            "r6",
            g2_leg["ref"].replace("-r0-", "-r6-"),
            copy_from={"source_ref": ext_leg["ref"], "source_workspace": str(ws_ext), "properties": ["font_size_pt"]},
        )
        ap7 = _commit_plan(pl7, "d4-b7")
        self.assertEqual(ap7["revision"], "r7")

        pl8 = ono.edit_plan_change(
            ws_main,
            "r7",
            g2_ax["ref"].replace("-r0-", "-r7-"),
            copy_from={"source_ref": ext_ax["ref"], "source_workspace": str(ws_ext)},
        )
        self.assertEqual(pl8["new_values"], {"title_font_size_pt": 16.0})
        ap8 = _commit_plan(pl8, "d4-b8")
        self.assertEqual(ap8["revision"], "r8")

        for rv, old_h in rev_hashes_5.items():
            self.assertEqual(_sha(ws_main / "revisions" / rv / "project.opju"), old_h)
        self.assertEqual(_sha(main_opju), sha_main_src)
        self.assertEqual(_sha(ext_opju), sha_ext_src)

        # Independent raw originpro verification on r5 (cross-graph branch) and r8 (cross-project branch)
        with ob.origin_session() as op:
            pio.reopen_project_readonly(op, ws_main / "revisions" / "r5" / "project.opju", open_fn=ob.open_working_project)
            st_r5 = pio._read_layer_plots_style(op, op.find_graph("D4G2"), op.find_graph("D4G2")[0], 1)[0]
            self.assertEqual(ono.ot.normalize_hex(st_r5["line_color"]), "#174A83")
            self.assertAlmostEqual(float(st_r5["line_width_pt"]), 2.0, places=2)
            self.assertEqual(int(st_r5["line_style_code"]), 1)

            pio.reopen_project_readonly(op, ws_main / "revisions" / "r8" / "project.opju", open_fn=ob.open_working_project)
            gp2 = op.find_graph("D4G2")
            gl2 = gp2[0]
            ob.activate_layer(op, gp2, 1)
            st_r8 = pio._read_layer_plots_style(op, gp2, gl2, 1)[0]
            self.assertEqual(ono.ot.normalize_hex(st_r8["line_color"]), "#2E7D32")
            self.assertAlmostEqual(float(st_r8["line_width_pt"]), 2.5, places=2)
            self.assertEqual(int(st_r8["line_style_code"]), 1)
            self.assertAlmostEqual(float(op.lt_float("XB.fsize")), 16.0, places=2)
            self.assertAlmostEqual(float(op.lt_float("Legend.fsize")), 14.0, places=2)
            # Target data, limits, and title text remain strictly untouched
            self.assertAlmostEqual(float(gl2.axis("x").sfrom), g2_xlim_orig[0], places=4)
            self.assertAlmostEqual(float(gl2.axis("x").sto), g2_xlim_orig[1], places=4)
            self.assertEqual(str(gl2.obj.GraphObjects("XB").Text), g2_xtitle_orig)
            wks_rb = op.find_sheet("w", "D4MainData")
            self.assertEqual(wks_rb.to_list(0), raw_x)
            self.assertEqual(wks_rb.to_list(1), raw_y1)
            self.assertEqual(wks_rb.to_list(2), raw_y2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
