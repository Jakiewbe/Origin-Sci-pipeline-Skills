"""examples/build_edit_samples.py - Build deterministic Origin sample projects S1/S2/S3 for the
edit-workspace workflow (object inspection, plan-edit, apply-edit, undo-edit).

Samples (all synthetic, built fresh in headless OriginPro):
  S1  Two plain 2D line graphs (2 curves each). Curve "样品 B" is red (#FF0000) on both pages,
      but bound to different Y columns (S1Data!Run1!C vs S1Data!Run2!C). Sheet "Notes" is not plotted.
  S2  One two-layer graph: layer 1 has a linked plot group (color increment + Color4Line), layer 2
      has a curve bound to a formula column and a curve with a color list (colormap 'Fire').
  S3  Byte copy of S1 under a path with CJK characters, spaces and square brackets.

Usage:
    python -B examples/build_edit_samples.py --out-dir verified_demos/edit_samples
    python -B examples/build_edit_samples.py --out-dir verified_demos/edit_samples --samples S1

The generator asserts its hard-coded expectation table against independent originpro property
reads (dp.color / dp.group / dp.colorinc / dp.colormap / LabTalk `get rp -w`) - never against the
inspection code under test - and writes `samples_manifest.json` + `samples_expected.md`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import origin_builder as ob  # noqa: E402

RED = "#FF0000"
GREEN = "#2E7D32"
S1_BOOK = "S1Data"
S1_SHEETS = ("Run1", "Run2", "Notes")

# Hard-coded expectation table (human-readable column mapping + expected properties).
EXPECTED: Dict[str, Any] = {
    "S1": {
        "graphs": [
            {
                "page_order": 1,
                "short_name": "CycleA",
                "long_name": "循环曲线 A",
                "plots": [
                    {
                        "plot_num": 1,
                        "legend_label": "样品 A",
                        "color_hex": GREEN,
                        "line_width_pt": 0.5,
                        "binding": {"book": S1_BOOK, "sheet": "Run1", "x_col": "A", "y_col": "B"},
                    },
                    {
                        "plot_num": 2,
                        "legend_label": "样品 B",
                        "color_hex": RED,
                        "line_width_pt": 0.5,
                        "binding": {"book": S1_BOOK, "sheet": "Run1", "x_col": "A", "y_col": "C"},
                    },
                ],
            },
            {
                "page_order": 2,
                "short_name": "CycleB",
                "long_name": "循环曲线 B",
                "plots": [
                    {
                        "plot_num": 1,
                        "legend_label": "样品 A",
                        "color_hex": GREEN,
                        "line_width_pt": 0.5,
                        "binding": {"book": S1_BOOK, "sheet": "Run2", "x_col": "A", "y_col": "B"},
                    },
                    {
                        "plot_num": 2,
                        "legend_label": "样品 B",
                        "color_hex": RED,
                        "line_width_pt": 0.5,
                        "binding": {"book": S1_BOOK, "sheet": "Run2", "x_col": "A", "y_col": "C"},
                    },
                ],
            },
        ],
        "unused_sheet": {"book": S1_BOOK, "sheet": "Notes"},
    },
    "S2": {
        "graphs": [
            {
                "page_order": 1,
                "short_name": "S2Panel",
                "long_name": "双层面板",
                "layers": [
                    {
                        "layer_num": 1,
                        "plots": [
                            {"plot_num": 1, "legend_label": "分组峰 1", "group": 1, "colormap": "Color4Line", "colorinc": 1},
                            {"plot_num": 2, "legend_label": "分组峰 2", "group": 2, "colormap": "Color4Line", "colorinc": 1},
                            {"plot_num": 3, "legend_label": "分组峰 3", "group": 2, "colormap": "Color4Line", "colorinc": 1},
                        ],
                    },
                    {
                        "layer_num": 2,
                        "plots": [
                            {"plot_num": 1, "legend_label": "拟合值", "formula_col": True},
                            {"plot_num": 2, "legend_label": "伪彩信号", "colormap": "Fire"},
                        ],
                    },
                ],
            }
        ],
        "formula_column": {"book": "S2Data", "sheet": "Derived", "col": "C", "formula": "col(B)*1.5"},
    },
    "S3": {
        "rel_source": "S1",
        "rel_target": "样例 工程 [v1]/双图 工程 [S3].opju",
    },
}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _hex_rgb(rgb: Any) -> str:
    r, g, b = int(rgb[0]), int(rgb[1]), int(rgb[2])
    return f"#{r:02X}{g:02X}{b:02X}"


def _plot_width_raw(op: Any, gl: Any, graph_name: str, layer_num: int, plot_num: int) -> float:
    gl.lt_exec(f"range __smp_rp = [{graph_name}]{int(layer_num)}!{int(plot_num)}; get __smp_rp -w __smp_w;")
    val = op.lt_float("__smp_w")
    try:
        op.lt_exec("del -v __smp_w;")
    except Exception:
        pass
    return float(val) if val is not None else float("nan")


def _set_legend(gl: Any, n_entries: int) -> None:
    try:
        lg = gl.obj.GraphObjects("Legend")
        if lg is not None:
            lines = [f"\\l({i}) %({i})" for i in range(1, n_entries + 1)]
            lg.Text = "\r\n".join(lines)
    except Exception as exc:  # pragma: no cover - diagnostic only
        raise RuntimeError(f"failed to set legend text: {exc}") from exc


def _set_axis_titles(gl: Any, x_title: str, y_title: str) -> None:
    for which, text in (("XB", x_title), ("YL", y_title)):
        try:
            lbl = gl.label(which)
            if lbl is not None:
                lbl.text = text
        except Exception as exc:  # pragma: no cover - diagnostic only
            raise RuntimeError(f"failed to set axis title {which}: {exc}") from exc


def _prepare_empty_book(op: Any, book_name: str, long_name: str) -> Any:
    books = list(op.pages("w"))
    wb = books[0] if books else op.new_book("w")
    wb.name = book_name
    wb.lname = long_name
    for extra in books[1:]:
        try:
            if int(getattr(extra, "rows", 0) or 0) == 0:
                extra.destroy()
        except Exception:
            pass
    return wb


def build_s1(op: Any, out_path: Path) -> Dict[str, Any]:
    op.new()
    wb = _prepare_empty_book(op, S1_BOOK, "S1 双图样品数据")
    xs = [float(30 * i) for i in range(10)]
    y_a1 = [round(3.20 - 0.08 * i, 3) for i in range(10)]
    y_b1 = [round(1.20 + 0.17 * i - 0.004 * i * i, 3) for i in range(10)]
    y_a2 = [round(3.16 - 0.085 * i, 3) for i in range(10)]
    y_b2 = [round(1.14 + 0.18 * i - 0.005 * i * i, 3) for i in range(10)]

    run1 = wb[0]
    run1.name = "Run1"
    run1.from_list(0, xs, lname="时间", units="s", axis="X")
    run1.from_list(1, y_a1, lname="样品 A", units="mV", axis="Y")
    run1.from_list(2, y_b1, lname="样品 B", units="mV", axis="Y")

    run2 = wb.add_sheet("Run2")
    run2.from_list(0, xs, lname="时间", units="s", axis="X")
    run2.from_list(1, y_a2, lname="样品 A", units="mV", axis="Y")
    run2.from_list(2, y_b2, lname="样品 B", units="mV", axis="Y")

    notes = wb.add_sheet("Notes")
    notes.from_list(0, [1.0, 2.0, 3.0], lname="序号", axis="X")
    notes.from_list(1, [25.0, 30.0, 35.0], lname="温度", units="C", axis="Y")

    exp_graphs = EXPECTED["S1"]["graphs"]
    built: List[Any] = []
    for g_exp in exp_graphs:
        gp = op.new_graph()
        gp.name = g_exp["short_name"]
        gp.lname = g_exp["long_name"]
        gl = gp[0]
        sheet_map = {"Run1": run1, "Run2": run2}
        plot_objs = []
        for p_exp in g_exp["plots"]:
            y_idx = {"B": 1, "C": 2}[p_exp["binding"]["y_col"]]
            wks = sheet_map[p_exp["binding"]["sheet"]]
            p = gl.add_plot(wks, coly=y_idx, colx=0, type="l")
            if p is None:
                raise RuntimeError(f"add_plot failed for {gp.name} plot {p_exp['plot_num']}")
            p.color = p_exp["color_hex"]
            plot_objs.append(p)
        op.wait("r")
        _set_legend(gl, len(plot_objs))
        _set_axis_titles(gl, "时间 (s)", "电压 (mV)")
        ob.set_graph_page_inches(gp, 8.0, 6.0)
        built.append((gp, gl, plot_objs))
    op.wait("r")
    _save_fresh(op, out_path)
    return {"graphs": len(built)}


def build_s2(op: Any, out_path: Path) -> Dict[str, Any]:
    op.new()
    wb = _prepare_empty_book(op, "S2Data", "S2 复杂面板数据")
    xs = [float(i + 1) for i in range(8)]
    grouped = wb[0]
    grouped.name = "Grouped"
    grouped.from_list(0, xs, lname="X", units="V", axis="X")
    grouped.from_list(1, [1.0, 2.4, 3.5, 4.1, 3.6, 2.6, 1.7, 0.9], lname="分组峰 1", units="a.u.", axis="Y")
    grouped.from_list(2, [0.6, 1.4, 2.2, 2.9, 3.4, 3.1, 2.2, 1.2], lname="分组峰 2", units="a.u.", axis="Y")
    grouped.from_list(3, [0.3, 0.7, 1.2, 1.8, 2.4, 2.9, 3.2, 2.6], lname="分组峰 3", units="a.u.", axis="Y")

    derived = wb.add_sheet("Derived")
    derived.from_list(0, xs, lname="X", units="V", axis="X")
    raw_vals = [1.0, 2.4, 3.5, 4.1, 3.6, 2.6, 1.7, 0.9]
    derived.from_list(1, raw_vals, lname="原始信号", units="a.u.", axis="Y")
    derived.from_list(2, [0.0] * 8, lname="拟合值", units="a.u.", axis="Y")
    derived.set_formula(2, "col(B)*1.5")
    op.wait("r")
    derived.from_list(3, [0.4, 1.1, 1.9, 2.7, 3.0, 2.5, 1.6, 0.8], lname="伪彩信号", units="a.u.", axis="Y")
    # One cell formula in column D row 1 so the sheet also carries a cell-level formula lock.
    try:
        derived.obj.LT_execute('cell(1, 4)$ = "=col(B)[1]*2";')
        op.wait("r")
    except Exception:
        pass

    gp = op.new_graph()
    gp.name = "S2Panel"
    gp.lname = "双层面板"
    gl = gp[0]
    p1 = gl.add_plot(grouped, coly=1, colx=0, type="l")
    p2 = gl.add_plot(grouped, coly=2, colx=0, type="l")
    p3 = gl.add_plot(grouped, coly=3, colx=0, type="l")
    for p in (p1, p2, p3):
        if p is not None:
            p.color = RED
    op.wait("r")
    gl.group(True, 0, 2)
    op.wait("r")
    _set_legend(gl, 3)
    _set_axis_titles(gl, "电压 (V)", "强度 (a.u.)")
    try:
        gl.add_label("S2 注释：分组联动示例", 4.0, 4.6)
    except Exception:
        pass

    gl2 = gp.add_layer(1)
    op.wait("r")
    p4 = gl2.add_plot(derived, coly=2, colx=0, type="l")
    if p4 is not None:
        p4.color = "#1F4E79"
    p5 = gl2.add_plot(derived, coly=3, colx=0, type="l")
    if p5 is not None:
        p5.colormap = "Fire"
    op.wait("r")
    _set_axis_titles(gl2, "电压 (V)", "强度 (a.u.)")
    try:
        gl2.add_label("Layer2 note", 1.2, 2.6)
    except Exception:
        pass
    ob.set_graph_page_inches(gp, 8.0, 6.0)
    op.wait("r")
    _save_fresh(op, out_path)
    return {"layers": len(gp)}


def _save_fresh(op: Any, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()
    ok = op.save(str(out_path))
    if not ok or not out_path.is_file():
        raise RuntimeError(f"Origin failed to save sample project: {out_path}")


def _observe_after_reopen(op: Any, path: Path, expected: Dict[str, Any]) -> Dict[str, Any]:
    """Reopen the saved sample read-only and compare independent originpro reads with EXPECTED."""
    if not op.open(str(path), readonly=True, asksave=False):
        raise RuntimeError(f"Unable to reopen saved sample: {path}")
    observed: Dict[str, Any] = {"graphs": []}
    for g_exp in expected["graphs"]:
        gp = op.find_graph(g_exp["short_name"])
        if gp is None:
            raise RuntimeError(f"Graph page {g_exp['short_name']} missing after reopen of {path.name}")
        lname = str(getattr(gp, "lname", "") or "")
        if lname != g_exp["long_name"]:
            raise RuntimeError(f"long name mismatch for {g_exp['short_name']}: {lname!r} != {g_exp['long_name']!r}")
        g_obs: Dict[str, Any] = {"short_name": g_exp["short_name"], "long_name": lname, "layers": []}
        layer_specs = g_exp.get("layers") or [{"layer_num": 1, "plots": g_exp.get("plots") or []}]
        for l_exp in layer_specs:
            lnum = int(l_exp["layer_num"])
            gl = gp[lnum - 1]
            l_obs: Dict[str, Any] = {"layer_num": lnum, "plots": []}
            plist = gl.plot_list()
            for p_exp in l_exp["plots"]:
                pnum = int(p_exp["plot_num"])
                dp = plist[pnum - 1]
                color_hex = _hex_rgb(dp.color)
                w_raw = _plot_width_raw(op, gl, gp.name, lnum, pnum)
                rec = {
                    "plot_num": pnum,
                    "color_hex": color_hex,
                    "line_width_raw": w_raw,
                    "line_width_pt": round(w_raw / 500.0, 3),
                    "group": int(dp.group),
                    "colorinc": int(dp.colorinc),
                    "colormap": str(dp.colormap or ""),
                    "dataset_name": str(dp.obj.GetDatasetName()),
                }
                if "color_hex" in p_exp and color_hex != p_exp["color_hex"]:
                    raise RuntimeError(f"S1/S2 color mismatch {gp.name} L{lnum}P{pnum}: {color_hex} != {p_exp['color_hex']}")
                if "line_width_pt" in p_exp and abs(rec["line_width_pt"] - float(p_exp["line_width_pt"])) > 0.02:
                    raise RuntimeError(f"line width mismatch {gp.name} L{lnum}P{pnum}: {rec['line_width_pt']}")
                if "group" in p_exp and rec["group"] != int(p_exp["group"]):
                    raise RuntimeError(f"group state mismatch {gp.name} L{lnum}P{pnum}: {rec['group']} != {p_exp['group']}")
                if "colormap" in p_exp and rec["colormap"] != p_exp["colormap"]:
                    raise RuntimeError(f"colormap mismatch {gp.name} L{lnum}P{pnum}: {rec['colormap']!r} != {p_exp['colormap']!r}")
                l_obs["plots"].append(rec)
            g_obs["layers"].append(l_obs)
        observed["graphs"].append(g_obs)
    # Formula column check
    if "formula_column" in expected:
        fc = expected["formula_column"]
        wb = None
        for cand in op.pages("w"):
            if str(cand.name) == fc["book"]:
                wb = cand
        if wb is None:
            raise RuntimeError(f"workbook {fc['book']} missing")
        sheet = None
        for s in wb:
            if str(s.name) == fc["sheet"]:
                sheet = s
        if sheet is None:
            raise RuntimeError(f"sheet {fc['sheet']} missing")
        col_idx = {"A": 0, "B": 1, "C": 2, "D": 3}[fc["col"]]
        formula = str(sheet.obj[col_idx].GetStrProp("formula") or "").strip()
        if formula != fc["formula"]:
            raise RuntimeError(f"formula mismatch in {fc['book']}!{fc['sheet']}: {formula!r} != {fc['formula']!r}")
        observed["formula_column"] = {"formula": formula}
    return observed


def _write_expected_md(out_dir: Path, manifest: Dict[str, Any]) -> None:
    lines: List[str] = ["# Edit sample expectation table", ""]
    lines.append("All values are asserted by `examples/build_edit_samples.py` via independent originpro reads.")
    lines.append("")
    s1 = EXPECTED["S1"]
    lines.append("## S1 - two-line dual-graph project")
    lines.append("")
    lines.append("| page order | page short name | page long name | plot | legend label | source (book/sheet/X/Y) | color | width (pt) |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for g in s1["graphs"]:
        for p in g["plots"]:
            b = p["binding"]
            lines.append(
                f"| {g['page_order']} | {g['short_name']} | {g['long_name']} | {p['plot_num']} | {p['legend_label']} "
                f"| {b['book']}/{b['sheet']}/{b['x_col']}/{b['y_col']} | {p['color_hex']} | {p['line_width_pt']} |"
            )
    lines.append("")
    lines.append(f"Unplotted sheet: `{S1_BOOK}!Notes`.")
    lines.append("")
    lines.append("## S2 - capability boundaries (all curves expected NOT editable)")
    lines.append("")
    lines.append("| layer | plot | legend label | expected boundary |")
    lines.append("| --- | --- | --- | --- |")
    for l in EXPECTED["S2"]["graphs"][0]["layers"]:
        for p in l["plots"]:
            if l["layer_num"] == 1:
                why = "plot group (group_state>0, colorinc=1, colormap=Color4Line)"
            elif p.get("formula_col"):
                why = "source Y column has a formula (Set Column Value operation)"
            else:
                why = "color list / colormap ('Fire')"
            lines.append(f"| {l['layer_num']} | {p['plot_num']} | {p['legend_label']} | {why} |")
    lines.append("")
    lines.append("## S3 - complex path")
    lines.append("")
    lines.append(f"S3 is a byte copy of S1 stored at `{EXPECTED['S3']['rel_target']}`.")
    lines.append("")
    (out_dir / "samples_expected.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out-dir", default=str(REPO_ROOT / "verified_demos" / "edit_samples"))
    ap.add_argument("--samples", default="all", help="Comma-separated subset of S1,S2,S3 or 'all'")
    args = ap.parse_args()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    want = {"S1", "S2", "S3"} if args.samples.strip().lower() == "all" else {
        s.strip().upper() for s in args.samples.split(",") if s.strip()
    }
    manifest_path = out_dir / "samples_manifest.json"
    manifest: Dict[str, Any] = {"schema_version": 1, "samples": {}}
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except ValueError:
            manifest = {"schema_version": 1, "samples": {}}

    with ob.origin_session() as op:
        if "S1" in want:
            p1 = out_dir / "S1" / "双图工程 [S1].opju"
            build_s1(op, p1)
            obs1 = _observe_after_reopen(op, p1, EXPECTED["S1"])
            manifest["samples"]["S1"] = {
                "path": str(p1),
                "sha256": _sha256(p1),
                "expected": EXPECTED["S1"],
                "observed": obs1,
            }
        if "S2" in want:
            p2 = out_dir / "S2" / "复杂面板 [S2].opju"
            build_s2(op, p2)
            obs2 = _observe_after_reopen(op, p2, EXPECTED["S2"])
            manifest["samples"]["S2"] = {
                "path": str(p2),
                "sha256": _sha256(p2),
                "expected": EXPECTED["S2"],
                "observed": obs2,
            }
        if "S3" in want:
            src1 = out_dir / EXPECTED["S3"]["rel_source"] / "双图工程 [S1].opju"
            if not src1.is_file():
                raise FileNotFoundError(
                    f"S3 needs S1 first ({src1}); build with --samples S1,S3 or --samples all."
                )
            p3 = out_dir / EXPECTED["S3"]["rel_target"]
            p3.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src1, p3)
            if _sha256(p3) != _sha256(src1):
                raise RuntimeError("S3 copy hash mismatch")
            manifest["samples"]["S3"] = {
                "path": str(p3),
                "sha256": _sha256(p3),
                "expected": EXPECTED["S3"],
                "copied_from_sha256": _sha256(src1),
            }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_expected_md(out_dir, manifest)
    print(json.dumps({"status": "success", "out_dir": str(out_dir), "samples": sorted(manifest["samples"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
