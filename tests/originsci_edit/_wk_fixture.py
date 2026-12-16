"""COM-free synthetic workspace fixtures for edit-engine state-machine tests.

Builds a real workspace on disk (same ledger / manifest / preview layout as `inspect-project` produces)
with one or two fake graph pages, a single editable line plot per page and generated preview JPEGs.
The native COM step is replaced by a stub (`make_stub_execute`) that mimics `_edit_execute_staged_change`
outputs so commit / receipt / recovery / undo logic can be exercised deterministically without Origin.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from PIL import Image  # noqa: E402

import origin_edit_engine as ono  # noqa: E402
import origin_project_io as pio  # noqa: E402

IMG_W, IMG_H = 200, 150
# Layer frame: [left, top, width, height] in page % -> x 10..70 %, y 10..70 %.
# Plot data y-bounds [2, 3] under ylim [0, 10] -> band y 52..58 % (+ stroke pad).
BAND_ROWS = (79, 87)  # 52.6 % .. 58 % of 150 px
BAND_X = (24, 136)  # 12 % .. 68 %
OUTSIDE_X = (150, 190)  # 75 % .. 95 % (outside the layer frame)
OUTSIDE_ROWS = (100, 112)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_preview(path: Path, *, w: int = IMG_W, h: int = IMG_H, draw_band: bool = False,
                  band_rows: Tuple[int, int] = BAND_ROWS, band_x: Tuple[int, int] = BAND_X,
                  color=(220, 40, 40), extra_bands: Optional[List[Tuple[int, int, int, int]]] = None) -> None:
    im = Image.new("RGB", (w, h), (255, 255, 255))
    px = im.load()
    bands: List[Tuple[int, int, int, int]] = []
    if draw_band:
        bands.append((band_rows[0], band_rows[1], band_x[0], band_x[1]))
    for eb in extra_bands or []:
        bands.append(eb)
    for r0, r1, x0, x1 in bands:
        for y in range(r0, min(r1, h)):
            for x in range(x0, min(x1, w)):
                px[x, y] = color
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="JPEG", quality=92)


def fake_inventory(
    rev: str = "r0",
    *,
    color: str = "#FF0000",
    pages: int = 1,
    scope_token: str = "",
    curve_kind: str = "line",
    line_style: str = "solid",
    symbol_color: Optional[str] = None,
    symbol_size_pt: float = 9.0,
    theme_symbol_edge_color_int: Optional[int] = None,
    legend_editable: bool = False,
    legend_fsize_pt: float = 18.0,
    legend_anchor: Tuple[float, float] = (52.0, 14.0),
    axes_editable: bool = False,
    xlim: Tuple[float, float] = (0.0, 10.0),
    ylim: Tuple[float, float] = (0.0, 10.0),
    x_scale: str = "linear",
    y_scale: str = "linear",
    x_title: str = "%(?X)",
    y_title: str = "%(?Y)",
    x_title_fsize: float = 22.0,
    y_title_fsize: float = 22.0,
) -> Dict[str, Any]:
    pages_out: List[Dict[str, Any]] = []
    refs: Dict[str, Dict[str, Any]] = {}
    ref_prefix = f"{scope_token}-{rev}" if scope_token else rev
    has_line = curve_kind in ("line", "line_symbol")
    has_symbol = curve_kind in ("scatter", "line_symbol")
    eff_sym_color = (symbol_color if symbol_color is not None else color) if has_symbol else None
    eff_line_color = color if has_line else None
    theme_int = (0 if color.upper() == "#000000" else 0x010000FF) if has_line else None
    sym_edge_int = (
        theme_symbol_edge_color_int
        if theme_symbol_edge_color_int is not None
        else ((0 if (eff_sym_color or "").upper() == "#000000" else 0x010000FF) if has_symbol else None)
    )
    ls_code = ono._EDIT_LINE_STYLE_TO_CODE.get(line_style, 0) if has_line else None
    theme_nodes = (
        ["Line", "Symbol"]
        if curve_kind == "line_symbol"
        else (["Symbol"] if curve_kind == "scatter" else ["Line"])
    )
    for pidx in range(1, pages + 1):
        short = "FakePage" if pidx == 1 else f"FakePage{pidx}"
        long_name = "循环曲线 A" if pidx == 1 else f"循环曲线 {pidx}"
        pref = f"{ref_prefix}-g{pidx}"
        plot_ref = f"{pref}-l1-p1"
        plot = {
            "plot_num": 1,
            "ref": plot_ref,
            "name": "Fake_B",
            "dataset_name": "Fake_B",
            "kind": curve_kind,
            "theme_nodes": list(theme_nodes),
            "plot_type_code": 0,
            "range_string": "[FakeBook]Sheet1!(A,B)",
            "range_with_rows": "[FakeBook]Sheet1!(A,B)[1*:10*]",
            "binding_fingerprint": f"fp-{pidx}",
            "book": "FakeBook",
            "sheet": "Sheet1",
            "x_col": "A",
            "y_col": "B",
            "err_cols": [],
            "fixed_row_window": None,
            "data_kind": "worksheet",
            "binding_status": "ok",
            "broken": False,
            "is_error_bar": False,
            "valid_point_count": 10,
            "x_data_bounds": [0.0, 270.0],
            "y_data_bounds": [2.0, 3.0],
            "line_color": eff_line_color,
            "line_width_pt": 0.5 if has_line else None,
            "line_width_raw_units": 250.0 if has_line else None,
            "line_style": line_style if has_line else None,
            "x_long_name": "X",
            "y_long_name": "样品 B",
            "primary_color": eff_sym_color if curve_kind == "scatter" else eff_line_color,
            "fill_color": "#000000",
            "border_color": None,
            "shading_mode": None,
            "line_style_code": ls_code,
            "symbol_color": eff_sym_color,
            "symbol_code": 1 if has_symbol else 0,
            "symbol_size_pt": symbol_size_pt if has_symbol else None,
            "symbol_interior": 0 if has_symbol else None,
            "symbol_shape": 1 if has_symbol else None,
            "group_state": 0,
            "colorinc": 0,
            "colormap": "Classic",
            "theme_line_color_int": theme_int,
            "theme_line_connect": 1 if has_line else None,
            "solid_color_hex": eff_line_color,
            "theme_symbol_edge_color_int": sym_edge_int,
            "theme_symbol_fill_color_int": -9 if has_symbol else None,
            "theme_symbol_type": 0 if has_symbol else None,
            "theme_symbol_size_unit": 0 if has_symbol else None,
            "solid_symbol_color_hex": eff_sym_color,
            "legend_swatch": False,
            "source_column": {"book": "FakeBook", "sheet": "Sheet1", "y_col": "B", "formula": "",
                              "has_cell_formula": False, "locked_by_op": False, "connector_locked": False},
            "editable": True,
            "editable_properties": list(ono._EDIT_KIND_PROPERTIES.get(curve_kind, ())),
            "reject_reasons": [],
        }
        rect_pct = [10.0, 10.0, 60.0, 60.0]
        if legend_editable:
            leg_ref = f"{pref}-l1-legend"
            lx0, ly0 = float(legend_anchor[0]), float(legend_anchor[1])
            lt_bb = [lx0, ly0, round(lx0 + 14.0, 3), round(ly0 + 8.0, 3)]
            pos_p = ono._edit_infer_legend_position_preset(rect_pct, lt_bb)
            leg_fp = f"legfp-{pidx}"
            leg_dict: Dict[str, Any] = {
                "present": True,
                "legend_count": 1,
                "legend_names": ["Legend"],
                "extra_swatch_names": [],
                "show": True,
                "raw_text": "\\l(1) %(1)",
                "plain_text": "%(1)",
                "has_live_swatch": True,
                "box_frame": True,
                "font_size_pt": legend_fsize_pt,
                "effective_physical_pt": legend_fsize_pt,
                "fsize": legend_fsize_pt,
                "layer_fixed": 0,
                "layer_scale_k": 1.0,
                "attach": 0,
                "dim_units": 6,
                "h_align": 0,
                "v_align": 0,
                "rotate_deg": 0,
                "anchor_page_pct": [lx0, ly0],
                "lt_bbox_pct": lt_bb,
                "size_page_pct": [14.0, 8.0],
                "bbox_page_pct": lt_bb,
                "is_interior": True,
                "position_preset": pos_p,
                "binding_fingerprint": leg_fp,
                "ref": leg_ref,
                "editable": True,
                "editable_properties": list(ono._EDIT_LEGEND_PROPERTIES),
                "reject_reasons": [],
            }
            vos = [
                {
                    "name": "Legend",
                    "kind": "legend",
                    "layer_num": 1,
                    "plain_text": "%(1)",
                    "fsize_pt": legend_fsize_pt,
                    "angle_deg": 0,
                    "box_frame": True,
                    "horizontal": False,
                    "is_interior": True,
                    "anchor_page_pct": [lx0, ly0],
                    "bbox_page_pct": lt_bb,
                }
            ]
            refs[leg_ref] = {
                "kind": "legend",
                "scope_token": scope_token,
                "revision": rev,
                "page_index": pidx,
                "page_short_name": short,
                "page_long_name": long_name,
                "layer_num": 1,
                "binding_fingerprint": leg_fp,
                "raw_text": "\\l(1) %(1)",
                "plain_text": "%(1)",
                "show": True,
                "font_size_pt": legend_fsize_pt,
                "effective_physical_pt": legend_fsize_pt,
                "anchor_page_pct": [lx0, ly0],
                "lt_bbox_pct": lt_bb,
                "size_page_pct": [14.0, 8.0],
                "position_preset": pos_p,
                "editable": True,
                "editable_properties": list(ono._EDIT_LEGEND_PROPERTIES),
                "reject_reasons": [],
            }
        else:
            leg_dict = {"show": False, "raw_text": "", "plain_text": "", "bbox_page_pct": None}
            vos = []
        xl = [float(xlim[0]), float(xlim[1])]
        yl = [float(ylim[0]), float(ylim[1])]
        x_inv = xl[0] > xl[1]
        y_inv = yl[0] > yl[1]
        axes_snap: Dict[str, Any] = {}
        axis_titles_snap: Dict[str, Any] = {}
        axis_objs_snap: Dict[str, Any] = {}
        if axes_editable:
            axes_snap = {
                "x": {"from": xl[0], "to": xl[1], "scale": x_scale, "invert": x_inv},
                "x2": {"from": xl[0], "to": xl[1], "scale": x_scale, "invert": x_inv},
                "y": {"from": yl[0], "to": yl[1], "scale": y_scale, "invert": y_inv},
                "y2": {"from": yl[0], "to": yl[1], "scale": y_scale, "invert": y_inv},
            }
            axis_titles_snap = {
                "XB": {"show": True, "raw_text": x_title, "plain_text": x_title, "fsize": x_title_fsize, "angle": 0, "color": 0},
                "YL": {"show": True, "raw_text": y_title, "plain_text": y_title, "fsize": y_title_fsize, "angle": 90, "color": 0},
            }
            for ax_nm, gnm, lims, sc, inv, tt, tf, rot in (
                ("x", "XB", xl, x_scale, x_inv, x_title, x_title_fsize, 0),
                ("y", "YL", yl, y_scale, y_inv, y_title, y_title_fsize, 90),
            ):
                ax_ref = f"{pref}-l1-axis-{ax_nm}"
                ax_fp = f"axfp-{pidx}-{ax_nm}"
                ax_entry: Dict[str, Any] = {
                    "ref": ax_ref,
                    "axis": ax_nm,
                    "title_name": gnm,
                    "limits": lims,
                    "scale": sc,
                    "invert": inv,
                    "opposite_synced": True,
                    "linked": False,
                    "linked_unknown": False,
                    "layer_fixed": 0,
                    "layer_scale_k": 1.0,
                    "title_present": True,
                    "title_show": True,
                    "title_raw_text": tt,
                    "title_plain_text": tt,
                    "title_font_size_pt": tf,
                    "title_effective_physical_pt": tf,
                    "title_rotate_deg": rot,
                    "binding_fingerprint": ax_fp,
                    "editable": True,
                    "editable_properties": list(ono._EDIT_AXIS_PROPERTIES),
                    "reject_reasons": [],
                }
                axis_objs_snap[ax_nm] = ax_entry
                refs[ax_ref] = {
                    "kind": "axis",
                    "scope_token": scope_token,
                    "revision": rev,
                    "page_index": pidx,
                    "page_short_name": short,
                    "page_long_name": long_name,
                    "layer_num": 1,
                    "axis": ax_nm,
                    "title_name": gnm,
                    "binding_fingerprint": ax_fp,
                    "limits": lims,
                    "scale": sc,
                    "invert": inv,
                    "opposite_synced": True,
                    "linked": False,
                    "layer_scale_k": 1.0,
                    "title_show": True,
                    "title_raw_text": tt,
                    "title_plain_text": tt,
                    "title_font_size_pt": tf,
                    "title_effective_physical_pt": tf,
                    "editable": True,
                    "editable_properties": list(ono._EDIT_AXIS_PROPERTIES),
                    "reject_reasons": [],
                }
        layer = {
            "layer_num": 1,
            "is_2d_cartesian": True,
            "is_typography_overlay": False,
            "plot_count": 1,
            "rect_page_pct": rect_pct,
            "rect_in": [0.8, 0.6, 4.8, 3.6],
            "axis_titles": axis_titles_snap,
            "legend": leg_dict,
            "visual_objects": vos,
            "axes": axes_snap,
            "xlim": xl,
            "ylim": yl,
            "x_scale": x_scale,
            "y_scale": y_scale,
            "x_invert": x_inv,
            "y_invert": y_inv,
            "plots": [plot],
        }
        if axes_editable:
            layer["axis_objects"] = axis_objs_snap
        pages_out.append(
            {
                "page_index": pidx,
                "ref": pref,
                "short_name": short,
                "long_name": long_name,
                "pe_folder": "/",
                "width_in": 8.0,
                "height_in": 6.0,
                "layer_count": 1,
                "layers": [layer],
            }
        )
        refs[pref] = {"kind": "page", "scope_token": scope_token, "revision": rev, "page_index": pidx, "short_name": short, "long_name": long_name}
        refs[plot_ref] = {
            "kind": "plot",
            "scope_token": scope_token,
            "revision": rev,
            "page_index": pidx,
            "page_short_name": short,
            "page_long_name": long_name,
            "layer_num": 1,
            "plot_num": 1,
            "dataset_name": "Fake_B",
            "binding_fingerprint": f"fp-{pidx}",
            "range_string": "[FakeBook]Sheet1!(A,B)",
            "curve_kind": curve_kind,
            "line_color": eff_line_color,
            "line_width_pt": 0.5 if has_line else None,
            "line_style": line_style if has_line else None,
            "symbol_color": eff_sym_color,
            "symbol_size_pt": symbol_size_pt if has_symbol else None,
            "editable": True,
            "editable_properties": list(ono._EDIT_KIND_PROPERTIES.get(curve_kind, ())),
            "reject_reasons": [],
        }
    inv: Dict[str, Any] = {
        "schema_version": 1,
        "scope_token": scope_token,
        "revision": rev,
        "index_bases": {"page_index": 1, "layer_num": 1, "plot_num": 1},
        "pages": pages_out,
        "refs": refs,
        "data_digests": {},
        "workbooks": {},
        "operations": [],
    }
    inv["content_sha256"] = ono._edit_sha(ono._edit_comparable(inv))
    return inv


def _preview_entries_for(staged_dir: Path, pages: int) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for pidx in range(1, pages + 1):
        short = "FakePage" if pidx == 1 else f"FakePage{pidx}"
        rel = f"previews/_qa_previews/{pidx:02d}_{short}_preview.jpg"
        p = staged_dir / rel
        write_preview(p)
        out[short] = {"page_index": pidx, "preview_rel": rel, "preview_sha256": _sha(p)}
    return out


def make_workspace(
    root: Path,
    *,
    pages: int = 1,
    color: str = "#FF0000",
    source_bytes: bytes = b"FAKE-OPJU-BASE",
    workspace_id: str = "fakews",
    curve_kind: str = "line",
    line_style: str = "solid",
    symbol_color: Optional[str] = None,
    symbol_size_pt: float = 9.0,
    theme_symbol_edge_color_int: Optional[int] = None,
    legend_editable: bool = False,
    legend_fsize_pt: float = 18.0,
    legend_anchor: Tuple[float, float] = (52.0, 14.0),
    axes_editable: bool = False,
    xlim: Tuple[float, float] = (0.0, 10.0),
    ylim: Tuple[float, float] = (0.0, 10.0),
    x_scale: str = "linear",
    y_scale: str = "linear",
    x_title: str = "%(?X)",
    y_title: str = "%(?Y)",
    x_title_fsize: float = 22.0,
    y_title_fsize: float = 22.0,
) -> Tuple[Path, Path]:
    """Create `<root>/source.opju` + `<root>/ws` with a committed r0 revision. Returns (ws_dir, source_path)."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    src = root / "source.opju"
    src.write_bytes(source_bytes)
    ws_dir = root / "ws"
    ws = pio.edit_ws_create(ws_dir, src, workspace_id=workspace_id)
    scope = ono._edit_workspace_scope_token(ws, ws_dir)
    staged = ws_dir / "staging" / "r0"
    staged.mkdir(parents=True)
    (staged / "project.opju").write_bytes(source_bytes)
    inv = fake_inventory(
        "r0",
        color=color,
        pages=pages,
        scope_token=scope,
        curve_kind=curve_kind,
        line_style=line_style,
        symbol_color=symbol_color,
        symbol_size_pt=symbol_size_pt,
        theme_symbol_edge_color_int=theme_symbol_edge_color_int,
        legend_editable=legend_editable,
        legend_fsize_pt=legend_fsize_pt,
        legend_anchor=legend_anchor,
        axes_editable=axes_editable,
        xlim=xlim,
        ylim=ylim,
        x_scale=x_scale,
        y_scale=y_scale,
        x_title=x_title,
        y_title=y_title,
        x_title_fsize=x_title_fsize,
        y_title_fsize=y_title_fsize,
    )
    previews = _preview_entries_for(staged, pages)
    manifest = ono._edit_build_manifest(
        "r0", kind="source_snapshot", parent=None, ws=ws, inventory=inv, previews=previews
    )
    pio.edit_ws_commit_revision(
        ws_dir,
        ws,
        rev_id="r0",
        staged_project=staged / "project.opju",
        manifest=manifest,
        kind="source_snapshot",
        parent=None,
        set_current=True,
    )
    return ws_dir, src


def scope_token(ws_dir: Path) -> str:
    ws = pio.edit_ws_load(ws_dir, verify_files=False)
    return ono._edit_workspace_scope_token(ws, ws_dir)


def page_ref(ws_dir: Path, rev: str = "r0", page: int = 1) -> str:
    return f"{scope_token(ws_dir)}-{rev}-g{page}"


def plot_ref(ws_dir: Path, rev: str = "r0", page: int = 1, layer: int = 1, plot: int = 1) -> str:
    return f"{scope_token(ws_dir)}-{rev}-g{page}-l{layer}-p{plot}"


def legend_ref(ws_dir: Path, rev: str = "r0", page: int = 1, layer: int = 1) -> str:
    return f"{scope_token(ws_dir)}-{rev}-g{page}-l{layer}-legend"


def axis_ref(ws_dir: Path, rev: str = "r0", page: int = 1, layer: int = 1, axis: str = "x") -> str:
    return f"{scope_token(ws_dir)}-{rev}-g{page}-l{layer}-axis-{axis}"


def make_stub_execute(
    pages: int = 1,
    *,
    target_page_index: int = 1,
    fail: Optional[Tuple[str, str]] = None,
    audit: Optional[Dict[str, Any]] = None,
    preview_mode: str = "changed_band",
    non_target_changed: bool = False,
    outside_change: bool = False,
    target_page_index_for_pixels: Optional[int] = None,
    fail_stage: str = "apply",
) -> Any:
    """Return a stub for `origin_native_ops._edit_execute_staged_change`.

    preview_mode: 'changed_band' (normal), 'size_change', 'error', 'missing'.
    """

    def stub(*, ws_root, ws, base_manifest, plan, new_rev, staged_proj):  # noqa: ANN001
        staged_proj = Path(staged_proj)
        if fail is not None:
            return {"ok": False, "error_code": fail[0], "detail": fail[1], "stage": fail_stage}
        staged_dir = staged_proj.parent
        base_inv = base_manifest.get("inventory") or {}
        cand_inv = json.loads(json.dumps(base_inv))
        cand_inv["revision"] = new_rev
        target = plan.get("target") or {}
        applied = False
        for pg in cand_inv.get("pages") or []:
            for ly in pg.get("layers") or []:
                for pl in ly.get("plots") or []:
                    if (
                        int(pg.get("page_index") or 0) == int(target.get("page_index") or 0)
                        and int(ly.get("layer_num") or 0) == int(target.get("layer_num") or 0)
                        and int(pl.get("plot_num") or 0) == int(target.get("plot_num") or 0)
                    ):
                        for ch in plan.get("changes") or []:
                            if ch["property"] == "line_color":
                                pl["line_color"] = ch["value"]
                                pl["primary_color"] = ch["value"]
                                pl["solid_color_hex"] = ch["value"]
                            elif ch["property"] == "line_width_pt":
                                pl["line_width_pt"] = ch["value"]
                                pl["line_width_raw_units"] = round(float(ch["value"]) * 500.0, 3)
                            elif ch["property"] == "line_style":
                                pl["line_style"] = ch["value"]
                                pl["line_style_code"] = ono._EDIT_LINE_STYLE_TO_CODE[str(ch["value"])]
                            elif ch["property"] == "symbol_color":
                                pl["symbol_color"] = ch["value"]
                                pl["solid_symbol_color_hex"] = ch["value"]
                                if pl.get("kind") == "scatter":
                                    pl["primary_color"] = ch["value"]
                            elif ch["property"] == "symbol_size_pt":
                                pl["symbol_size_pt"] = ch["value"]
                            for rk, rv in (cand_inv.get("refs") or {}).items():
                                if isinstance(rv, dict) and rv.get("kind") == "plot" and rk.endswith(
                                    f"-g{pg.get('page_index')}-l{ly.get('layer_num')}-p{pl.get('plot_num')}"
                                ):
                                    rv[ch["property"]] = ch["value"]
                        applied = True
        if not applied:
            return {"ok": False, "error_code": "ERR_TARGET_NOT_FOUND", "detail": "stub target missing", "stage": "precheck"}
        old_rev = str(base_manifest.get("revision") or "r0")
        scope = str(cand_inv.get("scope_token") or "")
        old_prefix = f"{scope}-{old_rev}-g" if scope else f"{old_rev}-g"
        new_prefix = f"{scope}-{new_rev}-g" if scope else f"{new_rev}-g"

        def _reroute(value):
            if isinstance(value, str) and value.startswith(old_prefix):
                return new_prefix + value[len(old_prefix):]
            return value

        new_refs = {}
        for rk, rv in (cand_inv.get("refs") or {}).items():
            nv = dict(rv) if isinstance(rv, dict) else rv
            if isinstance(nv, dict):
                nv["revision"] = new_rev
            new_refs[_reroute(rk)] = nv
        cand_inv["refs"] = new_refs
        for pg in cand_inv.get("pages") or []:
            pg["ref"] = _reroute(pg.get("ref"))
            for ly in pg.get("layers") or []:
                if isinstance(ly.get("legend"), dict) and "ref" in ly["legend"]:
                    ly["legend"]["ref"] = _reroute(ly["legend"]["ref"])
                if isinstance(ly.get("axis_objects"), dict):
                    for axv in ly["axis_objects"].values():
                        if isinstance(axv, dict) and "ref" in axv:
                            axv["ref"] = _reroute(axv["ref"])
                for pl in ly.get("plots") or []:
                    pl["ref"] = _reroute(pl.get("ref"))
        cand_inv["content_sha256"] = ono._edit_sha(ono._edit_comparable(cand_inv))
        staged_proj.write_bytes(staged_proj.read_bytes() + b"-cand")
        base_previews = base_manifest.get("previews") or {}
        previews: Dict[str, Dict[str, Any]] = {}
        pix_page = target_page_index_for_pixels if target_page_index_for_pixels is not None else target_page_index
        for gname, bpv in base_previews.items():
            pidx = int(bpv.get("page_index") or 0)
            rel = bpv["preview_rel"]
            out_p = staged_dir / rel
            if preview_mode == "error" and pidx == pix_page:
                previews[gname] = {"page_index": pidx, "error": "preview export failed: stub"}
                continue
            if preview_mode == "missing" and pidx == pix_page:
                previews[gname] = {"page_index": pidx}
                continue
            if preview_mode == "size_change" and pidx == pix_page:
                write_preview(out_p, w=IMG_W + 10, h=IMG_H)
            elif pidx == pix_page:
                extras = [(OUTSIDE_ROWS[0], OUTSIDE_ROWS[1], OUTSIDE_X[0], OUTSIDE_X[1])] if outside_change else None
                is_width = any(ch.get("property") == "line_width_pt" for ch in plan.get("changes") or [])
                rows = (BAND_ROWS[0] - 1, BAND_ROWS[1] + 1) if is_width else BAND_ROWS
                band_color = (220, 40, 40)
                for ch in plan.get("changes") or []:
                    if ch.get("property") == "line_color" and isinstance(ch.get("value"), str):
                        hx = str(ch["value"]).lstrip("#")
                        band_color = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
                write_preview(out_p, draw_band=True, band_rows=rows, color=band_color, extra_bands=extras)
            elif non_target_changed:
                write_preview(out_p, draw_band=True)
            else:
                write_preview(out_p)

            previews[gname] = {"page_index": pidx, "preview_rel": rel, "preview_sha256": _sha(out_p)}
        audit_res = audit if audit is not None else {
            "passed": True, "status": "pass", "blocking_errors": [], "warnings": [], "warning_count": 0,
        }
        return {
            "ok": True,
            "candidate_inventory": cand_inv,
            "candidate_previews": previews,
            "audit": audit_res,
            "reopen_verified": True,
            "saved_project": str(staged_proj),
            "diff": [{"path": f"pages.{pix_page}.layers.1.plots.1.line_color", "base": "#FF0000", "candidate": "#174A83"}],
            "in_session_readback": [],
        }

    return stub


def plan_color(ws_dir: Path, *, base_rev: str = "r0", target_ref: Optional[str] = None,
               expected: str = "#FF0000", value: str = "#174A83") -> Dict[str, Any]:
    ref = target_ref if target_ref is not None else plot_ref(ws_dir, base_rev, 1, 1, 1)
    return ono.edit_plan_change(
        ws_dir, base_rev, ref, [{"property": "line_color", "expected": expected, "value": value}]
    )


def plan_width(ws_dir: Path, *, base_rev: str, target_ref: Optional[str] = None, expected: float = 0.5, value: float = 2.0) -> Dict[str, Any]:
    ref = target_ref if target_ref is not None else plot_ref(ws_dir, base_rev, 1, 1, 1)
    return ono.edit_plan_change(
        ws_dir, base_rev, ref, [{"property": "line_width_pt", "expected": expected, "value": value}]
    )
