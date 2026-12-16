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


if __name__ == "__main__":
    unittest.main(verbosity=2)
