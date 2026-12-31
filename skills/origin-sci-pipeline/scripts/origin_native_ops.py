"""
origin_native_ops.py - Native OriginPro Project, Template, Extension & LayoutPage Operations.

Implements the four project-level headless OriginPro operations extracted from `origin_renderer.py`:
  1. `apply_origin_extension_plan` — transactional L3 safe LabTalk/Python `before_export` patch execution
  2. `render_template_origin`      — `.otpu`/`.otp`/`.oth` template reuse with strict row-preserving bindings
  3. `update_existing_origin`      — copy-first `.opju`/`.opj` worksheet refresh & gated writeback
  4. `compose_figure_origin`       — cross-OPJU native `LayoutPage` composition (`opju_graph`, `image`, `inline_chart_grammar`)

Layering invariants:
- Layer 2 module (0/6 optional discipline-pack imports; 0 matplotlib imports).
- Calls `ob.<fn>` via module attribute lookup so `mock.patch.object(origin_builder, ...)` test seams
  intercept identically.
- Resolves `render_figure_spec_origin` for `inline_chart_grammar` sub-panels via `_ordr`
  (`bind_renderer_namespace`, ADR-3) with zero cyclic import back to `origin_renderer`.
"""
from __future__ import annotations

import contextlib
import errno
import functools
import hashlib
import hmac
import io
import json
import math
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import numpy as np

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import chart_grammar as cg
import origin_builder as ob
import origin_compat as oc
import origin_project_io as pio
import origin_theme as ot
import tabular_core as tc


class _RendererNamespaceProxy:
    """Live attribute proxy bound to `origin_renderer` without creating a cyclic AST import."""

    def __init__(self) -> None:
        self._mod: Any = None

    def bind(self, mod: Any) -> None:
        self._mod = mod

    def __getattr__(self, name: str) -> Any:
        mod = self._mod or sys.modules.get("origin_renderer")
        if mod is None:
            raise RuntimeError(
                f"origin_native_ops requires origin_renderer to be imported before accessing {name!r}."
            )
        return getattr(mod, name)


_ordr = _RendererNamespaceProxy()


def bind_renderer_namespace(mod: Any) -> None:
    """Bind the live `origin_renderer` module namespace (ADR-3 downward callback injection)."""
    _ordr.bind(mod)


_sanitize_file_stem = pio.sanitize_file_stem
_norm_axis_target = pio.norm_axis_target


_EXT_AXIS_PREFIXES: Tuple[str, ...] = ("layer.x.", "layer.x2.", "layer.y.", "layer.y2.")

_EXT_AXIS_PROPERTY_RULES: Dict[str, Dict[str, Any]] = {
    "thickness": {"kind": "float", "min": 0.25, "max": 12.0},
    "showAxes": {"kind": "int_set", "allowed": {0, 1, 2, 3}},
    "ticks": {"kind": "int_set", "allowed": set(range(16))},
    "minorTicks": {"kind": "int_range", "min": 0, "max": 19},
    "showMinorTicks": {"kind": "int_set", "allowed": {0, 1}},
    "showLabels": {"kind": "int_set", "allowed": {0, 1, 2, 3}},
    "color": {"kind": "color"},
    "grid.show": {"kind": "int_set", "allowed": {0, 1}},
    "grid.minorShow": {"kind": "int_set", "allowed": {0, 1}},
    "grid.majorStyle": {"kind": "int_range", "min": 0, "max": 8},
    "grid.majorWidth": {"kind": "float", "min": 0.25, "max": 6.0},
    "label.rotate": {"kind": "float", "min": -90.0, "max": 90.0},
    "label.pt": {"kind": "float", "min": 4.0, "max": 48.0},
    "label.bold": {"kind": "int_set", "allowed": {0, 1}},
    "label.color": {"kind": "color"},
}

_EXT_LAYER_PROPERTY_RULES: Dict[str, Dict[str, Any]] = {
    "layer.frame": {"kind": "int_set", "allowed": {0, 1}},
    "layer.color": {"kind": "color"},
}

_EXT_MAX_PATCHES = 128


def _validate_and_reconstruct_extension_patch(
    raw_prop: Any,
    raw_value: Any,
) -> Tuple[str, int | float, str]:
    """
    Host-side defense-in-depth validation of a single L3 `origin_extension` property assignment
    against the exact 17-property safe allowlist. Returns `(canonical_prop, clean_val, lt_statement)`.
    """
    prop = str(raw_prop or "").strip()
    if not prop or any(ch in prop for ch in (" ", "\t", "\r", "\n", ";", "%", "$", "(", ")", '"', "'")):
        raise ValueError(f"ERR_EXTENSION_COMMAND: Invalid or unsafe property name {raw_prop!r}.")

    rule: Optional[Dict[str, Any]] = None
    if prop in _EXT_LAYER_PROPERTY_RULES:
        rule = _EXT_LAYER_PROPERTY_RULES[prop]
    else:
        for pref in _EXT_AXIS_PREFIXES:
            if prop.startswith(pref):
                suffix = prop[len(pref):]
                rule = _EXT_AXIS_PROPERTY_RULES.get(suffix)
                break
    if rule is None:
        raise ValueError(f"ERR_EXTENSION_COMMAND: Property {prop!r} is not in the L3 origin_extension allowlist.")

    kind = rule["kind"]
    if isinstance(raw_value, bool):
        raise ValueError(f"ERR_EXTENSION_COMMAND: Boolean value not permitted for {prop!r}; supply int/float/hex.")

    clean_val: int | float
    if kind == "color":
        if isinstance(raw_value, str):
            s_col = raw_value.strip()
            if re.fullmatch(r"#[0-9A-Fa-f]{6}", s_col):
                clean_val = int(ot.hex_to_origin_rgb_int(s_col))
            elif re.fullmatch(r"\d+", s_col):
                clean_val = int(s_col)
            else:
                raise ValueError(
                    f"ERR_EXTENSION_COMMAND: Color for {prop!r} must be #RRGGBB or Origin color int, got {raw_value!r}."
                )
        elif isinstance(raw_value, (int, np.integer)):
            clean_val = int(raw_value)
        else:
            raise ValueError(
                f"ERR_EXTENSION_COMMAND: Color for {prop!r} must be #RRGGBB or Origin color int, got {raw_value!r}."
            )
        # Accept both raw 24-bit int [0, 0xFFFFFF] and Origin OCLR_RGB-flagged int [0x01000000, 0x01FFFFFF]
        if clean_val < 0 or clean_val > 0x01FFFFFF:
            raise ValueError(
                f"ERR_EXTENSION_COMMAND: Color int {clean_val} out of valid Origin color range [0, {0x01FFFFFF}] for {prop!r}."
            )
    elif kind == "int_set":
        if isinstance(raw_value, str):
            s_iv = raw_value.strip()
            if not re.fullmatch(r"[+-]?\d+", s_iv):
                raise ValueError(f"ERR_EXTENSION_COMMAND: Expected integer for {prop!r}, got {raw_value!r}.")
            clean_val = int(s_iv)
        elif isinstance(raw_value, (int, np.integer)):
            clean_val = int(raw_value)
        elif isinstance(raw_value, (float, np.floating)) and math.isfinite(float(raw_value)) and float(raw_value).is_integer():
            clean_val = int(round(float(raw_value)))
        else:
            raise ValueError(f"ERR_EXTENSION_COMMAND: Expected integer for {prop!r}, got {raw_value!r}.")
        if clean_val not in rule["allowed"]:
            raise ValueError(
                f"ERR_EXTENSION_COMMAND: Value {clean_val} not allowed for {prop!r}; expected one of {sorted(rule['allowed'])}."
            )
    elif kind == "int_range":
        if isinstance(raw_value, str):
            s_ir = raw_value.strip()
            if not re.fullmatch(r"[+-]?\d+", s_ir):
                raise ValueError(f"ERR_EXTENSION_COMMAND: Expected integer for {prop!r}, got {raw_value!r}.")
            clean_val = int(s_ir)
        elif isinstance(raw_value, (int, np.integer)):
            clean_val = int(raw_value)
        elif isinstance(raw_value, (float, np.floating)) and math.isfinite(float(raw_value)) and float(raw_value).is_integer():
            clean_val = int(round(float(raw_value)))
        else:
            raise ValueError(f"ERR_EXTENSION_COMMAND: Expected integer for {prop!r}, got {raw_value!r}.")
        if clean_val < int(rule["min"]) or clean_val > int(rule["max"]):
            raise ValueError(
                f"ERR_EXTENSION_COMMAND: Value {clean_val} out of range [{rule['min']}, {rule['max']}] for {prop!r}."
            )
    else:  # float
        try:
            fv = float(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"ERR_EXTENSION_COMMAND: Expected finite float for {prop!r}, got {raw_value!r}.") from exc
        if not math.isfinite(fv) or fv < float(rule["min"]) or fv > float(rule["max"]):
            raise ValueError(
                f"ERR_EXTENSION_COMMAND: Value {fv} out of range [{rule['min']}, {rule['max']}] for {prop!r}."
            )
        clean_val = round(fv, 6)

    lt_stmt = f"{prop}={clean_val};"
    return prop, clean_val, lt_stmt


def _extension_property_kind(prop: str) -> str:
    if prop in _EXT_LAYER_PROPERTY_RULES:
        return str(_EXT_LAYER_PROPERTY_RULES[prop]["kind"])
    for pref in _EXT_AXIS_PREFIXES:
        if prop.startswith(pref):
            rule = _EXT_AXIS_PROPERTY_RULES.get(prop[len(pref):])
            if rule is not None:
                return str(rule["kind"])
    return "float"


_require_strict_bool = functools.partial(tc.validate_strict_bool, err_prefix="ERR_INVALID_CONFIG")


_build_axis_targets_from_graph_snap = pio.build_axis_targets_from_graph_snap


def apply_origin_extension_plan(
    op: Any,
    gp_list: Sequence[Any],
    ext_plan: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Execute a validated L3 `origin_extension` plan strictly at stage `'before_export'` on
    targeted non-overlay data layers of selected graphs, re-validating every property against
    the host allowlist before executing any LabTalk statement, and reading back applied values.
    """
    kind = str(ext_plan.get("kind") or "").strip().lower()
    path_str = str(ext_plan.get("path") or "")
    sha_str = str(ext_plan.get("sha256") or "")
    stage = str(ext_plan.get("stage") or "before_export").strip().lower()
    graphs_scope = str(ext_plan.get("graphs") or "primary").strip().lower()

    def _receipt(
        status: str,
        applied_count: int = 0,
        error_code: Optional[str] = None,
        details: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        return {
            "schema_version": 1,
            "kind": kind,
            "path": path_str,
            "sha256": sha_str,
            "stage": "before_export",
            "graphs": graphs_scope,
            "status": status,
            "applied_count": int(applied_count),
            "error_code": error_code,
            "details": list(details or []),
        }

    if stage != "before_export":
        return _receipt(
            "rejected",
            error_code="ERR_EXTENSION_SCHEMA",
            details=[{"error": f"Unsupported origin_extension stage {stage!r}; expected 'before_export'."}],
        )
    if graphs_scope not in ("primary", "all"):
        return _receipt(
            "rejected",
            error_code="ERR_EXTENSION_SCHEMA",
            details=[{"error": f"Unsupported origin_extension graphs scope {graphs_scope!r}; expected 'primary' or 'all'."}],
        )

    valid_gps = [g for g in gp_list if g is not None]
    target_gps = valid_gps[:1] if graphs_scope == "primary" else list(valid_gps)
    if not target_gps:
        return _receipt("applied", applied_count=0, error_code=None, details=[])

    # Identify non-overlay data layers for each target graph
    graph_layers_map: Dict[str, List[int]] = {}
    graph_by_name: Dict[str, Any] = {}
    ctx_graphs: List[Dict[str, Any]] = []
    for idx_g, gp_item in enumerate(target_gps):
        gname = str(getattr(gp_item, "name", "") or "")
        graph_by_name[gname] = gp_item
        non_overlay: List[int] = []
        try:
            snap_g = ob.snapshot_graph_bindings(op, gp_item)
            non_overlay = [
                int(ly["layer_num"])
                for ly in (snap_g.get("layers") or [])
                if not ly.get("is_typography_overlay")
            ]
        except Exception:
            non_overlay = []
        if not non_overlay:
            try:
                non_overlay = list(range(1, len(gp_item) + 1))
            except Exception:
                non_overlay = [1]
        graph_layers_map[gname] = non_overlay
        ctx_graphs.append(
            {
                "name": gname,
                "role": "primary" if idx_g == 0 else "secondary",
                "layers": list(non_overlay),
                "primary_layer": non_overlay[0],
            }
        )

    context = {
        "schema_version": 1,
        "stage": "before_export",
        "graphs": ctx_graphs,
    }

    # Resolve patches (invoking isolated Python hook if `resolve_patches` callable is provided)
    try:
        resolver = ext_plan.get("resolve_patches")
        if callable(resolver):
            raw_patches = list(resolver(context) or [])
        else:
            raw_patches = list(ext_plan.get("patches") or [])
    except Exception as exc:
        err_code = str(getattr(exc, "error_code", None) or _extract_error_code(exc, "ERR_EXTENSION_EXECUTION"))
        st = (
            "rejected"
            if err_code
            in (
                "ERR_EXTENSION_COMMAND",
                "ERR_EXTENSION_SCHEMA",
                "ERR_EXTENSION_OPT_IN_REQUIRED",
                "ERR_EXTENSION_ORIGIN_REQUIRED",
                "ERR_EXTENSION_WRITEBACK_CONFLICT",
                "ERR_EXTENSION_PATH",
                "ERR_EXTENSION_HASH",
            )
            else "failed"
        )
        return _receipt(st, error_code=err_code, details=[{"error": str(exc)}])

    if len(raw_patches) > _EXT_MAX_PATCHES:
        return _receipt(
            "rejected",
            error_code="ERR_EXTENSION_COMMAND",
            details=[{"error": f"Extension produced {len(raw_patches)} patches; max allowed is {_EXT_MAX_PATCHES}."}],
        )

    # Phase 1: Transactional host-side validation of ALL patches before mutating any graph
    exec_plan: List[Tuple[Any, str, int, str, int | float, str]] = []
    try:
        for p_idx, p_item in enumerate(raw_patches):
            if not isinstance(p_item, dict):
                raise ValueError(f"ERR_EXTENSION_COMMAND: Patch #{p_idx} must be a dict, got {type(p_item).__name__}.")
            prop, clean_val, lt_stmt = _validate_and_reconstruct_extension_patch(
                p_item.get("property"), p_item.get("value")
            )
            p_graph = str(p_item.get("graph") or "*").strip()
            p_graph_low = p_graph.lower()
            if p_graph in ("", "*") or p_graph_low == "all":
                matched_names = [str(getattr(g, "name", "")) for g in target_gps]
            elif p_graph_low == "primary":
                matched_names = [str(getattr(target_gps[0], "name", ""))]
            elif p_graph in graph_by_name:
                matched_names = [p_graph]
            else:
                raise ValueError(
                    f"ERR_EXTENSION_COMMAND: Patch #{p_idx} targets unknown/out-of-scope graph {p_graph!r} "
                    f"(allowed: {list(graph_by_name.keys())})."
                )
            p_layer = p_item.get("layer")
            if p_layer is not None:
                if isinstance(p_layer, bool) or not isinstance(p_layer, (int, np.integer)):
                    raise ValueError(
                        f"ERR_EXTENSION_COMMAND: Patch #{p_idx} layer must be a 1-based int or None, got {p_layer!r}."
                    )
                lay_req = int(p_layer)
            else:
                lay_req = None

            for gn in matched_names:
                allowed_layers = graph_layers_map[gn]
                eff_lay = allowed_layers[0] if lay_req is None else lay_req
                if eff_lay not in allowed_layers:
                    raise ValueError(
                        f"ERR_EXTENSION_COMMAND: Patch #{p_idx} targets non-data/overlay or missing layer {eff_lay} "
                        f"on graph '{gn}' (allowed data layers: {allowed_layers})."
                    )
                exec_plan.append((graph_by_name[gn], gn, eff_lay, prop, clean_val, lt_stmt))
    except Exception as exc:
        err_code = str(getattr(exc, "error_code", None) or _extract_error_code(exc, "ERR_EXTENSION_COMMAND"))
        return _receipt("rejected", error_code=err_code, details=[{"error": str(exc)}])

    # Phase 2: Execute reconstructed LabTalk statements and verify readable readback values
    details_out: List[Dict[str, Any]] = []
    applied_count = 0
    try:
        for gp_t, gn, lay_1, prop, clean_val, lt_stmt in exec_plan:
            ob.activate_layer(op, gp_t, lay_1)
            gl_t = gp_t[lay_1 - 1]
            gl_t.lt_exec(lt_stmt)
            rb_raw: Optional[float] = None
            rb_val: Optional[int | float] = None
            try:
                if hasattr(op, "po") and hasattr(op.po, "LT_evaluate"):
                    cand_raw = float(op.po.LT_evaluate(prop))
                    if math.isfinite(cand_raw) and abs(cand_raw) < 1e290:
                        rb_raw = cand_raw
                        rb_val = int(round(cand_raw)) if isinstance(clean_val, int) else round(cand_raw, 6)
            except Exception:
                rb_raw = None
                rb_val = None

            if rb_raw is None or rb_val is None:
                rb_status = "unreadable"
            else:
                p_kind = _extension_property_kind(prop)
                if p_kind == "color":
                    if abs(rb_raw - round(rb_raw)) <= 1e-6:
                        rb_matched = (int(round(rb_raw)) & 0xFFFFFF) == (int(clean_val) & 0xFFFFFF)
                    else:
                        rb_val = round(rb_raw, 6)
                        rb_matched = False
                elif p_kind in ("int_set", "int_range"):
                    if abs(rb_raw - round(rb_raw)) <= 1e-6:
                        rb_matched = int(round(rb_raw)) == int(clean_val)
                    else:
                        rb_val = round(rb_raw, 6)
                        rb_matched = False
                else:
                    # OriginPro quantizes axis thickness to 0.1 pt (e.g. 2.75 -> 2.8)
                    rb_matched = abs(float(rb_raw) - float(clean_val)) <= 0.15
                rb_status = "matched" if rb_matched else "mismatch"

            rec_item: Dict[str, Any] = {
                "graph": gn,
                "layer": lay_1,
                "property": prop,
                "value": clean_val,
                "lt_statement": lt_stmt,
                "readback": rb_val,
                "readback_status": rb_status,
            }
            if rb_status == "mismatch":
                rec_item["error"] = (
                    f"ERR_EXTENSION_EXECUTION: Readback mismatch for {prop} on {gn}.L{lay_1}: "
                    f"expected {clean_val}, got {rb_val}."
                )
                details_out.append(rec_item)
                return _receipt(
                    "failed",
                    applied_count=applied_count,
                    error_code="ERR_EXTENSION_EXECUTION",
                    details=details_out,
                )

            details_out.append(rec_item)
            applied_count += 1
    except Exception as exc:
        err_code = _extract_error_code(exc, "ERR_EXTENSION_EXECUTION")
        details_out.append({"error": str(exc)})
        return _receipt("failed", applied_count=applied_count, error_code=err_code, details=details_out)

    return _receipt("applied", applied_count=applied_count, error_code=None, details=details_out)


_build_opju_snapshot = pio.build_opju_snapshot


@contextlib.contextmanager
def _tracked_origin_session(state: Dict[str, bool]):
    """
    Enter `ob.origin_session()` and flip `state["entered"] = True` the moment the live Origin
    session yields. Any exception leaving the block is tagged with `_origin_session_entered`
    so callers can tell pre-session failures (Origin never ran) from in-session failures.
    """
    try:
        with ob.origin_session() as op:
            state["entered"] = True
            yield op
    except BaseException as exc:
        setattr(exc, "_origin_session_entered", bool(state.get("entered")))
        raise


# ---------------------------------------------------------------------------
# v8.5 Native Workflows: `render_template_origin` & `update_existing_origin`
# (ZERO optional discipline-pack imports)
# ---------------------------------------------------------------------------

_extract_error_code = pio.extract_error_code


def _apply_axis_overrides_preserve(op: Any, gp: Any, axes_cfg: Sequence[Dict[str, Any]]) -> None:
    """Apply explicit `axes` overrides onto a template/theme graph without altering template styling."""
    seen: set[Tuple[int, str]] = set()
    for ax_item in axes_cfg:
        lay_1 = int(ax_item.get("layer", 1))
        ax_nm = str(ax_item.get("axis", "")).strip().lower()
        if ax_nm not in ("x", "x2", "y", "y2"):
            raise ValueError(f"ERR_TEMPLATE_LAYER_MISMATCH: Unsupported axis {ax_nm!r}; expected x|x2|y|y2.")
        if lay_1 < 1 or lay_1 > len(gp):
            raise ValueError(
                f"ERR_TEMPLATE_LAYER_MISMATCH: Axis override references layer {lay_1}, but graph has {len(gp)} layer(s)."
            )
        if (lay_1, ax_nm) in seen:
            raise ValueError(f"Duplicate axis override for (layer={lay_1}, axis={ax_nm!r}).")
        seen.add((lay_1, ax_nm))

        gl = gp[lay_1 - 1]
        ob.activate_layer(op, gp, lay_1)
        ax_obj = gl.axis(ax_nm)
        if ax_item.get("limits") is not None:
            lims = ax_item["limits"]
            if not isinstance(lims, (list, tuple)) or len(lims) != 2:
                raise ValueError(f"Axis override limits must be [lo, hi], got {lims!r}.")
            lo, hi = float(lims[0]), float(lims[1])
            if not (math.isfinite(lo) and math.isfinite(hi)) or lo >= hi:
                raise ValueError(f"Axis override limits must be strictly ascending finite [lo, hi], got [{lo}, {hi}].")
            scale_code = int(ax_obj.scale)
            if scale_code in (2, 8, 9) and lo <= 0.0:
                raise ValueError(f"Log axis ({ax_nm}) limits require lo > 0, got [{lo}, {hi}].")
            cur_from, cur_to = float(ax_obj.sfrom), float(ax_obj.sto)
            is_inverted = cur_from > cur_to
            if is_inverted:
                ax_obj.set_limits(hi, lo)
            else:
                ax_obj.set_limits(lo, hi)
        if ax_item.get("title") is not None:
            ax_obj.title = str(ax_item["title"])


def _verify_cloneable_bindings(
    snap: Dict[str, Any],
    bindings: Sequence[Dict[str, Any]],
    wb_report: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Verify readback plot DataRanges on a cloneable template graph against the `bindings` contract."""
    results: List[Dict[str, Any]] = []
    sheets_rep = wb_report.get("sheets") or {}
    layers = snap.get("layers") or []

    # Assign sequential default plot indices per layer when `plot` is omitted
    next_slot_per_layer: Dict[int, int] = {}
    for b in bindings:
        lay_1 = int(b["layer"])
        if lay_1 < 1 or lay_1 > len(layers):
            raise RuntimeError(
                f"ERR_CLONEABLE_BINDING_MISMATCH: Binding expects layer {lay_1}, but cloned graph has {len(layers)} layer(s)."
            )
        ly = layers[lay_1 - 1]
        prim_plots = [p for p in (ly.get("plots") or []) if not p.get("is_error_bar")]
        slot_1 = int(b["plot"]) if b.get("plot") is not None else next_slot_per_layer.get(lay_1, 1)
        next_slot_per_layer[lay_1] = max(next_slot_per_layer.get(lay_1, 1), slot_1 + 1)

        if slot_1 < 1 or slot_1 > len(prim_plots):
            raise RuntimeError(
                f"ERR_CLONEABLE_BINDING_MISMATCH: Binding expects plot slot {slot_1} on layer {lay_1}, "
                f"but layer {lay_1} has only {len(prim_plots)} primary plot(s)."
            )
        actual_p = prim_plots[slot_1 - 1]
        sh_id = str(b["sheet"])
        sh_info = sheets_rep.get(sh_id)
        if not sh_info:
            raise RuntimeError(f"ERR_CLONEABLE_BINDING_MISMATCH: Unknown sheet {sh_id!r} in binding.")
        exp_sheet = str(sh_info["sheet_name"])
        col_by_id = {c["requested_id"]: c for c in sh_info["columns"]}
        exp_x = str(col_by_id[b["x"]]["short_name"]) if b.get("x") in col_by_id else str(b.get("x") or "")
        exp_y = str(col_by_id[b["y"]]["short_name"]) if b.get("y") in col_by_id else str(b.get("y") or "")

        act_sheet = str(actual_p.get("sheet") or "")
        act_x = str(actual_p.get("x_col") or "")
        act_y = str(actual_p.get("y_col") or "")
        valid_pts = int(actual_p.get("valid_point_count") or 0)

        sheet_ok = (act_sheet.lower() == exp_sheet.lower()) if act_sheet else False
        y_ok = (act_y.lower() == exp_y.lower()) if exp_y else True
        x_ok = (act_x.lower() == exp_x.lower()) if (exp_x and act_x) else (not exp_x)

        rec = {
            "layer": lay_1,
            "plot": slot_1,
            "expected": {"sheet": exp_sheet, "x": exp_x, "y": exp_y},
            "actual": {
                "sheet": act_sheet,
                "x": act_x,
                "y": act_y,
                "range_string": actual_p.get("range_string", ""),
                "valid_point_count": valid_pts,
            },
            "matched": bool(sheet_ok and x_ok and y_ok and valid_pts > 0),
        }
        results.append(rec)
        if not rec["matched"]:
            raise RuntimeError(
                f"ERR_CLONEABLE_BINDING_MISMATCH: Layer {lay_1} plot {slot_1} expected "
                f"{exp_sheet}!({exp_x},{exp_y}) with >0 valid pts, got "
                f"{act_sheet}!({act_x},{act_y}) (range={actual_p.get('range_string')!r}, valid_pts={valid_pts})."
            )
    return results


def render_template_origin(
    cfg: Dict[str, Any],
    loaded_tables: Dict[str, Any],
    out_dir: str | Path,
    *,
    out_opju: Optional[str | Path] = None,
    export_spec: Optional[Dict[str, Any]] = None,
    origin_extension: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    v8.5/v8.7 Native `.otpu`/`.otp` Graph Template (`standard` or `cloneable`) & `.oth` Graph Theme
    workflow with strict data injection, optional validated L3 `origin_extension`, non-destructive
    `prepare_page="preserve"` export, uniform `opju_snapshot`, and in-session read-only reopen
    verification. Imports ZERO optional discipline packs.
    """
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    base_dir = Path(cfg["_config_dir"]).resolve() if cfg.get("_config_dir") else None

    title = str(cfg.get("title") or "SciOrigin_Template").strip() or "SciOrigin_Template"
    stem = _sanitize_file_stem(title, default="SciOrigin_Template")
    opju_target = Path(out_opju).resolve() if out_opju is not None else (out_p / f"{stem}.opju")

    exp_spec = (
        dict(export_spec)
        if isinstance(export_spec, dict)
        else ot.resolve_export_spec(cfg, journal_spec=cfg.get("journal_spec"))
    )
    exp_kw: Dict[str, Any] = {
        "width_in": float(exp_spec.get("target_width_in", 0.0)),
        "make_qa_preview": bool(exp_spec.get("make_qa_preview", True)),
        "export_pdf": bool(exp_spec.get("export_pdf", False)),
        "tif_dpi": int(exp_spec.get("dpi", 300)),
        "margin_mode": int(exp_spec.get("margin_mode", 3)),
        "trim_pad_px": exp_spec.get("trim_pad_px"),
        "export_tif": bool(exp_spec.get("export_tif", True)),
        "tif_compression": str(exp_spec.get("compression", "lzw")),
        "export_png": bool(exp_spec.get("export_png", False)),
        "prepare_page": "preserve",
    }

    findings: List[Dict[str, Any]] = []
    blocking_errors: List[Dict[str, Any]] = []
    warnings_out: List[Dict[str, Any]] = []
    template_sha256: Optional[str] = None
    template_kind: str = "theme_only"
    tpl_path: Optional[Path] = None
    legacy_path: Optional[Path] = None
    theme_path: Optional[Path] = None
    theme_receipt_dict: Optional[Dict[str, Any]] = None
    pre_export_snapshot: Optional[Dict[str, Any]] = None
    reopen_snapshot: Optional[Dict[str, Any]] = None
    reopen_verified = False
    binding_verification: List[Dict[str, Any]] = []
    primary_figures: Dict[str, str] = {}
    figures_by_graph: Dict[str, Dict[str, str]] = {}
    all_exported_files: List[str] = []
    graph_pages: List[str] = []
    saved_opju: Optional[str] = None
    style_provenance: Dict[str, Any] = {}
    ext_receipt: Optional[Dict[str, Any]] = None
    opju_snapshot: Optional[Dict[str, Any]] = None
    session_diags: List[Dict[str, Any]] = []
    session_state: Dict[str, bool] = {"entered": False}

    def _fail(code: str, detail: str, caps_dict: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        err_item = {"level": code, "code": code, "detail": detail}
        blocking_errors.append(err_item)
        findings.append(err_item)
        out_f: Dict[str, Any] = {
            "status": "error",
            "error_code": code,
            "session_entered": bool(session_state["entered"]),
            "opju": saved_opju,
            "primary_figures": primary_figures,
            "figures": figures_by_graph,
            "graph_pages": graph_pages,
            "all_exported_files": all_exported_files,
            "template_kind": template_kind,
            "template_path": str(tpl_path) if tpl_path else None,
            "template_sha256": template_sha256,
            "theme_receipt": theme_receipt_dict,
            "pre_export_snapshot": pre_export_snapshot,
            "reopen_snapshot": reopen_snapshot,
            "reopen_verified": reopen_verified,
            "opju_snapshot": opju_snapshot,
            "binding_verification": binding_verification,
            "style_provenance": style_provenance,
            "export_spec": exp_spec,
            "findings": findings,
            "blocking_errors": blocking_errors,
            "warnings": warnings_out,
            "origin_compat": caps_dict or {
                **oc.get_session_capabilities().to_dict(),
                "diagnostics": session_diags or oc.get_session_diagnostics(),
            },
        }
        if ext_receipt is not None:
            out_f["origin_extension"] = ext_receipt
        return out_f

    # --- Preflight validation & hashing before launching Origin ---
    raw_tpl = cfg.get("template")
    raw_thm = cfg.get("theme")
    if raw_tpl is None and raw_thm is None:
        return _fail(
            "ERR_TEMPLATE_OR_THEME_REQUIRED",
            "render_template requires at least one of 'template' (.otpu/.otp) or 'theme' (.oth).",
        )

    if raw_tpl is not None:
        if isinstance(raw_tpl, (str, Path)):
            tpl_cfg = {"path": str(raw_tpl), "kind": "standard", "legacy_path": None}
        elif isinstance(raw_tpl, dict):
            tpl_cfg = dict(raw_tpl)
        else:
            return _fail("ERR_TEMPLATE_LOAD_FAILED", f"Invalid template config type: {type(raw_tpl).__name__}")
        template_kind = str(tpl_cfg.get("kind") or "standard").strip().lower()
        if template_kind not in ("standard", "cloneable"):
            return _fail(
                "ERR_TEMPLATE_LOAD_FAILED",
                f"Unsupported template.kind {template_kind!r}; expected 'standard' or 'cloneable'.",
            )
        tpl_path = tc.resolve_asset_path(tpl_cfg.get("path"), base_dir=base_dir)
        if tpl_path is not None and not tpl_path.exists():
            tpl_path = oc.resolve_local_origin_asset(
                tpl_cfg.get("path"), base_dir=base_dir, expected_exts=(".otpu", ".otp")
            ) or tpl_path
        legacy_path = tc.resolve_asset_path(tpl_cfg.get("legacy_path"), base_dir=base_dir)
        if legacy_path is not None and not legacy_path.exists():
            legacy_path = oc.resolve_local_origin_asset(
                tpl_cfg.get("legacy_path"), base_dir=base_dir, expected_exts=(".otp",)
            ) or legacy_path
        if tpl_path is None:
            return _fail("ERR_ASSET_NOT_FOUND", "template.path is required when template is specified.")
        if tpl_path.exists() and tpl_path.is_file():
            template_sha256 = tc.sha256_file(tpl_path)

    if raw_thm is not None:
        theme_path = tc.resolve_asset_path(raw_thm, base_dir=base_dir)
        if theme_path is not None and not theme_path.exists():
            theme_path = oc.resolve_local_origin_asset(
                raw_thm, base_dir=base_dir, expected_exts=(".oth",)
            ) or theme_path
        if theme_path is None or not theme_path.exists():
            return _fail("ERR_ASSET_NOT_FOUND", f"Graph theme file not found: {raw_thm}")

    # Optional paper_style resolution via single style center (only applied when explicitly requested)
    paper_style_norm: Optional[Dict[str, Any]] = None
    if cfg.get("paper_style") is not None:
        try:
            paper_style_norm = ot.load_paper_style(cfg["paper_style"], base_dir=base_dir)
        except Exception as exc:
            return _fail("ERR_ASSET_NOT_FOUND", f"Failed to load paper_style: {exc}")

    if any(cfg.get(k) is not None for k in ("style_preset", "paper_style", "journal_spec", "style_overrides")):
        rt_spec = ot.resolve_runtime_spec(
            cfg.get("style_preset"),
            paper_style=paper_style_norm,
            style_overrides=cfg.get("style_overrides"),
            journal_spec=cfg.get("journal_spec"),
        )
        style_provenance = dict(rt_spec.get("_provenance") or {})

    data_block = cfg.get("data") if isinstance(cfg.get("data"), dict) else {}
    sheets_spec = list(data_block.get("sheets") or [])
    bindings = list(cfg.get("bindings") or [])
    plots_per_layer = cfg.get("plots_per_layer")
    rescale_mode = str(cfg.get("rescale") or "auto").strip().lower()
    missing_policy = str(cfg.get("missing") or "error").strip().lower()
    axes_cfg = list(cfg.get("axes") or [])
    verify_reopen = _require_strict_bool(cfg.get("verify_reopen"), "verify_reopen", True)
    verify_bindings = _require_strict_bool(cfg.get("verify_bindings"), "verify_bindings", True)
    apply_ps_colors = _require_strict_bool(cfg.get("apply_paper_style_colors"), "apply_paper_style_colors", False)

    if template_kind in ("standard", "theme_only") and not bindings:
        return _fail(
            "ERR_TEMPLATE_LAYER_MISMATCH",
            f"render_template ({template_kind}) requires non-empty 'bindings'.",
        )

    try:
        with _tracked_origin_session(session_state) as op:
            wb, wb_report = ob.populate_template_workbook(
                op,
                sheets_spec,
                loaded_tables,
                book_lname=f"{stem}_Data",
                missing=missing_policy,
            )
            wks_by_id: Dict[str, Any] = {}
            for s_idx, sh_sp in enumerate(sheets_spec):
                wks_by_id[str(sh_sp["id"]).strip()] = wb[s_idx]

            # --- Create / Populate Graph ---
            if template_kind == "cloneable":
                assert tpl_path is not None
                first_sh_id = str(bindings[0]["sheet"]) if bindings else str(sheets_spec[0]["id"]).strip()
                if first_sh_id not in wks_by_id:
                    raise KeyError(f"ERR_WORKSHEET_NOT_FOUND: Cloneable source sheet {first_sh_id!r} not in data.sheets.")
                gp = oc.plot_cloneable_exact(
                    op,
                    wks_by_id[first_sh_id],
                    tpl_path,
                    lname=title,
                    legacy_path=legacy_path,
                )
                clone_snap = ob.snapshot_graph_bindings(op, gp)
                if plots_per_layer is not None:
                    if clone_snap["layer_count"] != len(plots_per_layer):
                        raise RuntimeError(
                            f"ERR_TEMPLATE_LAYER_MISMATCH: Expected {len(plots_per_layer)} layer(s) via plots_per_layer, "
                            f"but cloneable template produced {clone_snap['layer_count']}."
                        )
                    for i_l, exp_cnt in enumerate(plots_per_layer):
                        act_cnt = int(clone_snap["layers"][i_l]["primary_plot_count"])
                        if act_cnt != int(exp_cnt):
                            raise RuntimeError(
                                f"ERR_TEMPLATE_LAYER_MISMATCH: Layer {i_l + 1} expected {exp_cnt} primary plot(s), got {act_cnt}."
                            )
                if bindings and verify_bindings:
                    binding_verification = _verify_cloneable_bindings(clone_snap, bindings, wb_report)
            else:
                if tpl_path is not None:
                    gp = oc.open_graph_template_exact(op, tpl_path, lname=title, legacy_path=legacy_path)
                else:
                    gp = op.new_graph(lname=title)
                    if gp is None or len(gp) == 0:
                        raise RuntimeError("ERR_TEMPLATE_LOAD_FAILED: Failed to create blank native graph for theme-only mode.")
                    try:
                        gp.lname = title
                    except Exception:
                        pass

                n_layers = len(gp)
                if plots_per_layer is not None:
                    if n_layers != len(plots_per_layer):
                        raise RuntimeError(
                            f"ERR_TEMPLATE_LAYER_MISMATCH: Template has {n_layers} layer(s), "
                            f"but plots_per_layer specifies {len(plots_per_layer)}."
                        )
                max_b_layer = max(int(b["layer"]) for b in bindings)
                if max_b_layer > n_layers:
                    raise RuntimeError(
                        f"ERR_TEMPLATE_LAYER_MISMATCH: Binding targets layer {max_b_layer}, "
                        f"but template has only {n_layers} layer(s)."
                    )

                # Bind slots in deterministic `(layer, plot)` order
                ordered_bindings = [
                    b
                    for _orig_i, b in sorted(
                        enumerate(bindings),
                        key=lambda pair: (
                            int(pair[1]["layer"]),
                            int(pair[1]["plot"]) if pair[1].get("plot") is not None else (pair[0] + 1),
                            pair[0],
                        ),
                    )
                ]
                sheets_rep = wb_report["sheets"]
                for b_item in ordered_bindings:
                    lay_1 = int(b_item["layer"])
                    sh_id = str(b_item["sheet"])
                    if sh_id not in wks_by_id:
                        raise KeyError(f"ERR_WORKSHEET_NOT_FOUND: Binding references unknown sheet {sh_id!r}.")
                    wks_b = wks_by_id[sh_id]
                    col_map = sheets_rep[sh_id]["col_map"]
                    x_id = str(b_item["x"])
                    y_id = str(b_item["y"])
                    if x_id not in col_map:
                        raise KeyError(f"ERR_COLUMN_NOT_FOUND: Binding x={x_id!r} not found in sheet {sh_id!r}.")
                    if y_id not in col_map:
                        raise KeyError(f"ERR_COLUMN_NOT_FOUND: Binding y={y_id!r} not found in sheet {sh_id!r}.")
                    x_idx = col_map[x_id]
                    y_idx = col_map[y_id]
                    yerr_idx = -1
                    xerr_idx = -1
                    if b_item.get("y_error") is not None:
                        ye_id = str(b_item["y_error"])
                        if ye_id not in col_map:
                            raise KeyError(f"ERR_COLUMN_NOT_FOUND: Binding y_error={ye_id!r} not found in sheet {sh_id!r}.")
                        yerr_idx = col_map[ye_id]
                    if b_item.get("x_error") is not None:
                        xe_id = str(b_item["x_error"])
                        if xe_id not in col_map:
                            raise KeyError(f"ERR_COLUMN_NOT_FOUND: Binding x_error={xe_id!r} not found in sheet {sh_id!r}.")
                        xerr_idx = col_map[xe_id]

                    p_type = b_item.get("plot_type", b_item.get("type", "?"))
                    if p_type is None or p_type == "":
                        p_type = "?"

                    gl = gp[lay_1 - 1]
                    ob.activate_layer(op, gp, lay_1)
                    if yerr_idx >= 0 and xerr_idx >= 0:
                        dp = gl.add_plot(wks_b.to_xy_range(x_idx, y_idx, yerr_idx, xerr_idx), type=p_type)
                    elif yerr_idx >= 0:
                        dp = gl.add_plot(wks_b.to_xy_range(x_idx, y_idx, yerr_idx), type=p_type)
                    elif xerr_idx >= 0:
                        dp = gl.add_plot(wks_b, coly=y_idx, colx=x_idx, colxerr=xerr_idx, type=p_type)
                    else:
                        dp = gl.add_plot(wks_b, coly=y_idx, colx=x_idx, type=p_type)
                    if dp is None:
                        raise RuntimeError(
                            f"ERR_TEMPLATE_LOAD_FAILED: Failed to bind ({sh_id}!{x_id},{y_id}) into layer {lay_1} (type={p_type!r})."
                        )

                    # Apply explicit requested color leaf only (preserving template styling by default)
                    req_color = b_item.get("color")
                    if not req_color and apply_ps_colors and paper_style_norm is not None and b_item.get("name"):
                        sv = ot.resolve_sample_visual_spec(str(b_item["name"]), paper_style_norm)
                        if sv and sv.get("color"):
                            req_color = sv["color"]
                    if req_color:
                        dp.color = ob._hex_to_origin_color(op, ot.normalize_hex(str(req_color)))

                if plots_per_layer is not None:
                    post_bind_snap = ob.snapshot_graph_bindings(op, gp)
                    for i_l, exp_cnt in enumerate(plots_per_layer):
                        act_cnt = int(post_bind_snap["layers"][i_l]["primary_plot_count"])
                        if act_cnt != int(exp_cnt):
                            raise RuntimeError(
                                f"ERR_TEMPLATE_LAYER_MISMATCH: Layer {i_l + 1} expected {exp_cnt} primary plot(s) after binding, got {act_cnt}."
                            )

            # --- Apply optional .oth Graph Theme ---
            if theme_path is not None:
                receipt = oc.apply_graph_theme_file(op, gp, theme_path)
                theme_receipt_dict = receipt.to_dict()
                for w_msg in receipt.warnings:
                    w_it = {"code": "WARN_THEME_COMPAT", "detail": w_msg}
                    warnings_out.append(w_it)
                    findings.append(w_it)

            # --- Apply Rescale ---
            # Note: `GLayer.rescale(skip)` skips the named axis (`"y"` rescales X only; `"x"` rescales Y only).
            if rescale_mode in ("auto", "x", "y"):
                for l_idx in range(len(gp)):
                    gl_r = gp[l_idx]
                    if len(gl_r.plot_list()) == 0:
                        continue
                    ob.activate_layer(op, gp, l_idx + 1)
                    if rescale_mode == "auto":
                        gl_r.rescale()
                    elif rescale_mode == "x":
                        gl_r.rescale("y")
                    elif rescale_mode == "y":
                        gl_r.rescale("x")

            # --- Apply explicit axes overrides ---
            if axes_cfg:
                _apply_axis_overrides_preserve(op, gp, axes_cfg)

            # --- Controlled L3 extension strictly at stage='before_export' ---
            if origin_extension is not None:
                ext_receipt = apply_origin_extension_plan(op, [gp], origin_extension)
                if ext_receipt.get("status") in ("rejected", "failed"):
                    err_ext_code = str(ext_receipt.get("error_code") or "ERR_EXTENSION_EXECUTION")
                    err_ext_detail = "; ".join(
                        str(d.get("error") or d) for d in (ext_receipt.get("details") or [])
                    ) or f"origin_extension failed ({err_ext_code})."
                    caps_final = oc.get_session_capabilities()
                    compat_warns = oc.get_session_compat_warnings()
                    session_diags = oc.get_session_diagnostics()
                    return _fail(
                        err_ext_code,
                        err_ext_detail,
                        caps_dict={
                            **caps_final.to_dict(),
                            "warnings": compat_warns,
                            "diagnostics": session_diags,
                        },
                    )

            # --- Snapshot & non-empty plot validation ---
            oc.clear_session_export_receipts()
            gp_short_name = gp.name
            graph_pages.append(gp_short_name)
            pre_export_snapshot = ob.snapshot_graph_bindings(op, gp)
            for ly_s in pre_export_snapshot["layers"]:
                for pt_s in ly_s["plots"]:
                    if not pt_s.get("is_error_bar") and int(pt_s.get("valid_point_count") or 0) <= 0:
                        raise RuntimeError(
                            f"ERR_MISSING_VALUE: Plot {pt_s['plot_num']} on layer {ly_s['layer_num']} has 0 valid finite points."
                        )

            # --- Non-destructive native export (`prepare_page="preserve"`) ---
            primary_figures = ob.export_origin_publication_figures(op, gp, out_p, stem, **exp_kw)
            figures_by_graph[gp_short_name] = dict(primary_figures)
            all_exported_files.extend(primary_figures.values())

            # --- Save `.opju` (or `.opj`) ---
            if bool(exp_spec.get("build_opju", True)):
                saved_opju = ob._safe_save_opju(op, opju_target)

            # --- In-session read-only reopen verification ---
            if verify_reopen and saved_opju:
                pio.reopen_project_readonly(op, saved_opju, open_fn=ob.open_working_project)
                gp_re = op.find_graph(gp_short_name)
                if gp_re is None:
                    raise RuntimeError(
                        f"ERR_REOPEN_VERIFY_FAILED: Reopened project '{saved_opju}' missing graph '{gp_short_name}'."
                    )
                reopen_snapshot = ob.snapshot_graph_bindings(op, gp_re)
                reopen_ok, reopen_err = pio.verify_graph_layers_unbroken(
                    pre_export_snapshot,
                    reopen_snapshot,
                    require_positive_points=True,
                )
                if not reopen_ok:
                    raise RuntimeError(reopen_err or "ERR_REOPEN_VERIFY_FAILED: Reopened graph verification failed.")
                reopen_verified = True

            # --- Assemble uniform post-render `opju_snapshot` inside the same COM session ---
            tpl_axis_targets: List[Dict[str, Any]] = []
            for ax_it in axes_cfg:
                if ax_it.get("limits") is not None:
                    tpl_axis_targets.append(
                        _norm_axis_target(
                            int(ax_it.get("layer", 1)),
                            str(ax_it.get("axis", "")).strip().lower(),
                            limits=ax_it.get("limits"),
                        )
                    )
            if reopen_verified and reopen_snapshot is not None:
                snap_g_tpl = dict(reopen_snapshot)
                cap_mode_tpl = "reopen_verified"
            else:
                gp_live_tpl = op.find_graph(gp_short_name)
                snap_g_tpl = ob.snapshot_graph_bindings(op, gp_live_tpl) if gp_live_tpl is not None else dict(pre_export_snapshot)
                cap_mode_tpl = "live_post_render"
            opju_snapshot = _build_opju_snapshot(
                capture=cap_mode_tpl,
                project_path=saved_opju,
                reopen_verified=reopen_verified,
                primary_graph=gp_short_name,
                graph_entries=[
                    {
                        **snap_g_tpl,
                        "role": "primary",
                        "panel_layers": {},
                        "axis_targets": tpl_axis_targets,
                    }
                ],
                exports=oc.get_session_export_receipts(),
            )

            caps_final = oc.get_session_capabilities()
            compat_warns = list(oc.get_session_compat_warnings())
            session_diags = list(oc.get_session_diagnostics())
    except Exception as exc:
        code = _extract_error_code(exc, "ERR_TEMPLATE_LOAD_FAILED")
        return _fail(code, str(exc))

    for _pw in oc.get_session_compat_warnings():
        if _pw not in compat_warns:
            compat_warns.append(_pw)
    for _pd in oc.get_session_diagnostics():
        if _pd not in session_diags:
            session_diags.append(_pd)
    uff_guard_rep = oc.get_last_uff_guard_report()

    out_ok: Dict[str, Any] = {
        "status": "ok",
        "error_code": None,
        "session_entered": bool(session_state["entered"]),
        "opju": saved_opju,
        "primary_figures": primary_figures,
        "figures": figures_by_graph,
        "graph_pages": graph_pages,
        "all_exported_files": all_exported_files,
        "template_kind": template_kind,
        "template_path": str(tpl_path) if tpl_path else None,
        "template_sha256": template_sha256,
        "theme_receipt": theme_receipt_dict,
        "pre_export_snapshot": pre_export_snapshot,
        "reopen_snapshot": reopen_snapshot,
        "reopen_verified": reopen_verified,
        "opju_snapshot": opju_snapshot,
        "binding_verification": binding_verification,
        "style_provenance": style_provenance,
        "export_spec": exp_spec,
        "findings": findings,
        "blocking_errors": blocking_errors,
        "warnings": warnings_out,
        "origin_compat": {
            **caps_final.to_dict(),
            "warnings": compat_warns,
            "diagnostics": session_diags,
            "uff_hygiene_guard": uff_guard_rep,
        },
    }
    if ext_receipt is not None:
        out_ok["origin_extension"] = ext_receipt
    return out_ok


def _select_graphs_to_export(
    after_state: Dict[str, Any],
    graphs_cfg: Any,
    affected_graphs: Sequence[str],
) -> List[str]:
    """Resolve `graphs` selector (`"affected"` | `"all"` | list of page names or `{folder, page}` dicts)."""
    all_graphs = after_state.get("graphs") or {}
    if graphs_cfg is None or graphs_cfg == "affected":
        return [g for g in affected_graphs if g in all_graphs]
    if graphs_cfg == "all":
        return list(all_graphs.keys())
    if isinstance(graphs_cfg, str):
        return [graphs_cfg] if graphs_cfg in all_graphs else []
    if isinstance(graphs_cfg, (list, tuple)):
        selected: List[str] = []
        for entry in graphs_cfg:
            if isinstance(entry, str):
                if entry in all_graphs and entry not in selected:
                    selected.append(entry)
            elif isinstance(entry, dict):
                pg = str(entry.get("page") or entry.get("graph") or "").strip()
                fld = str(entry.get("folder") or "").strip()
                if pg in all_graphs:
                    if fld:
                        actual_fld = str(all_graphs[pg].get("folder") or "").rstrip("/")
                        want_fld = fld.rstrip("/")
                        if not (actual_fld == want_fld or actual_fld.endswith(want_fld)):
                            continue
                    if pg not in selected:
                        selected.append(pg)
        return selected
    return list(affected_graphs)


def update_existing_origin(
    cfg: Dict[str, Any],
    loaded_tables: Dict[str, Any],
    out_dir: str | Path,
    *,
    export_spec: Optional[Dict[str, Any]] = None,
    origin_extension: Optional[Dict[str, Any]] = None,
    defer_writeback_to_commit: bool = False,
) -> Dict[str, Any]:
    """
    v8.5/v8.7 Copy-First Safe `.opju`/`.opj` Data Refresh Engine:
      1. Hash + `samefile` guard + clone `source_opju` -> `working_opju` inside `out_dir` (NEVER opens source rw).
      2. Open ONLY `working_opju` -> capture `before_state` -> transactional `apply_worksheet_column_updates`
         (`formula_policy="protect"`, `strategy="replace_truncate"`, metadata preserved).
      3. Run `recalc` policy (`auto_only` | `listed` | `none`) & `rescale` (`preserve` | `fit_affected`).
      4. Capture `after_state` -> run `validator.audit_project_update` (or equivalent built-in audit).
      5. Apply optional validated L3 `origin_extension` (mutually exclusive with `writeback.enabled=true`),
         export selected graphs with `prepare_page="preserve"`, save `working_opju`, reopen read-only to verify,
         and build uniform `opju_snapshot`.
      6. Run `validator.audit_rendered_deliverables(...)` BEFORE optional gated atomic `writeback`;
         refuse writeback on any blocking deliverable/visual QA error while preserving `source_opju` SHA-256.
    """
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    base_dir = Path(cfg["_config_dir"]).resolve() if cfg.get("_config_dir") else None

    exp_spec = (
        dict(export_spec)
        if isinstance(export_spec, dict)
        else ot.resolve_export_spec(cfg, journal_spec=cfg.get("journal_spec"))
    )
    exp_kw: Dict[str, Any] = {
        "width_in": float(exp_spec.get("target_width_in", 0.0)),
        "make_qa_preview": bool(exp_spec.get("make_qa_preview", True)),
        "export_pdf": bool(exp_spec.get("export_pdf", False)),
        "tif_dpi": int(exp_spec.get("dpi", 300)),
        "margin_mode": int(exp_spec.get("margin_mode", 3)),
        "trim_pad_px": exp_spec.get("trim_pad_px"),
        "export_tif": bool(exp_spec.get("export_tif", True)),
        "tif_compression": str(exp_spec.get("compression", "lzw")),
        "export_png": bool(exp_spec.get("export_png", False)),
        "prepare_page": "preserve",
    }

    source_raw = cfg.get("source_opju")
    source_path = tc.resolve_asset_path(source_raw, base_dir=base_dir)
    if (
        source_path is not None
        and not source_path.exists()
        and isinstance(source_raw, str)
        and Path(source_raw.strip()).parent == Path(".")
    ):
        uf_src = oc.resolve_local_origin_asset(
            source_raw.strip(),
            base_dir=base_dir,
            expected_exts=(".opju", ".opj"),
        )
        if uf_src is not None:
            source_path = uf_src
    formula_policy = str(cfg.get("formula_policy") or "protect").strip().lower()
    missing_policy = str(cfg.get("missing") or "error").strip().lower()
    recalc_cfg = cfg.get("recalc") if isinstance(cfg.get("recalc"), dict) else {"policy": "auto_only"}
    recalc_policy = str(recalc_cfg.get("policy") or "auto_only").strip().lower()
    rescale_mode = str(cfg.get("rescale") or "preserve").strip().lower()
    clipping_mode = str(cfg.get("clipping") or "warn").strip().lower()
    graphs_cfg = cfg.get("graphs", "affected")
    verify_reopen = _require_strict_bool(cfg.get("verify_reopen"), "verify_reopen", True)
    raw_wb_cfg = cfg.get("writeback")
    if raw_wb_cfg is None:
        writeback_cfg: Dict[str, Any] = {"enabled": False}
    elif isinstance(raw_wb_cfg, dict):
        writeback_cfg = dict(raw_wb_cfg)
    else:
        raise TypeError(
            f"ERR_INVALID_CONFIG: Field 'writeback' must be a JSON object, got {type(raw_wb_cfg).__name__}."
        )
    wb_enabled = _require_strict_bool(writeback_cfg.get("enabled"), "writeback.enabled", False)
    allow_clipped_wb = _require_strict_bool(
        writeback_cfg.get("allow_clipped_writeback"), "writeback.allow_clipped_writeback", False
    )
    allow_fixed_row_wb = _require_strict_bool(
        writeback_cfg.get("allow_fixed_row_window_writeback"),
        "writeback.allow_fixed_row_window_writeback",
        False,
    )
    allow_fixed_alias_wb = _require_strict_bool(
        writeback_cfg.get("allow_fixed_window_writeback"),
        "writeback.allow_fixed_window_writeback",
        False,
    )

    findings: List[Dict[str, Any]] = []
    blocking_errors: List[Dict[str, Any]] = []
    warnings_out: List[Dict[str, Any]] = []
    source_sha256: Optional[str] = None
    source_unchanged: Optional[bool] = None
    working_opju_str: Optional[str] = None
    saved_working_opju: Optional[str] = None
    before_state: Optional[Dict[str, Any]] = None
    after_state: Optional[Dict[str, Any]] = None
    update_report: Optional[Dict[str, Any]] = None
    audit_res: Optional[Dict[str, Any]] = None
    rendered_audit: Optional[Dict[str, Any]] = None
    reopen_snapshot: Optional[Dict[str, Any]] = None
    opju_snapshot: Optional[Dict[str, Any]] = None
    ext_receipt: Optional[Dict[str, Any]] = None
    session_diags: List[Dict[str, Any]] = []
    session_state: Dict[str, bool] = {"entered": False}
    reopen_verified = False
    figures_by_graph: Dict[str, Dict[str, str]] = {}
    primary_figures: Dict[str, str] = {}
    all_exported_files: List[str] = []
    graph_pages: List[str] = []
    writeback_res: Dict[str, Any] = {
        "enabled": wb_enabled,
        "performed": False,
        "backup_path": None,
        "backup_sha256": None,
        "pre_swap_sha256": None,
        "post_swap_sha256": None,
        "error_code": None,
        "detail": "Writeback disabled (copy-first default); original source project untouched.",
    }

    pending_wb_spec: Optional[Dict[str, Any]] = None

    def _build_payload(status: str, error_code: Optional[str], caps_dict: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        out_p_dict: Dict[str, Any] = {
            "status": status,
            "error_code": error_code,
            "session_entered": bool(session_state["entered"]),
            "opju": saved_working_opju or working_opju_str,
            "working_opju": saved_working_opju or working_opju_str,
            "source_opju": str(source_path) if source_path else str(source_raw or ""),
            "source_sha256": source_sha256,
            "source_unchanged": source_unchanged,
            "figures": figures_by_graph,
            "primary_figures": primary_figures,
            "graph_pages": graph_pages,
            "all_exported_files": all_exported_files,
            "before_state": before_state,
            "after_state": after_state,
            "update_report": update_report,
            "audit": audit_res,
            "rendered_audit": rendered_audit,
            "reopen_verified": reopen_verified,
            "reopen_snapshot": reopen_snapshot,
            "opju_snapshot": opju_snapshot,
            "writeback": writeback_res,
            "export_spec": exp_spec,
            "findings": findings,
            "blocking_errors": blocking_errors,
            "warnings": warnings_out,
            "origin_compat": caps_dict or {
                **oc.get_session_capabilities().to_dict(),
                "diagnostics": session_diags or oc.get_session_diagnostics(),
            },
        }
        if ext_receipt is not None:
            out_p_dict["origin_extension"] = ext_receipt
        if pending_wb_spec is not None and status == "ok":
            out_p_dict["_pending_writeback"] = pending_wb_spec
        return out_p_dict

    def _fail(code: str, detail: str, caps_dict: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        err_it = {"level": code, "code": code, "detail": detail}
        blocking_errors.append(err_it)
        findings.append(err_it)
        if source_path and source_path.exists() and source_sha256:
            try:
                nonlocal source_unchanged
                source_unchanged = tc.sha256_file(source_path) == source_sha256
            except OSError:
                pass
        return _build_payload("error", code, caps_dict=caps_dict)

    if origin_extension is not None and wb_enabled:
        return _fail(
            "ERR_EXTENSION_WRITEBACK_CONFLICT",
            "origin_extension is mutually exclusive with update_existing writeback.enabled=true.",
        )

    if wb_enabled and not verify_reopen:
        writeback_res["error_code"] = "ERR_WRITEBACK_AUDIT_FAILED"
        writeback_res["detail"] = "Refused writeback: writeback.enabled=true requires verify_reopen=true."
        return _fail(
            "ERR_WRITEBACK_AUDIT_FAILED",
            "writeback.enabled=true is forbidden when verify_reopen=false; post-save reopen verification is mandatory.",
        )

    if source_path is None:
        return _fail("ERR_SOURCE_NOT_FOUND", "update_existing requires 'source_opju'.")

    # 1. Copy-first clone & hash guard (BEFORE launching Origin)
    try:
        copy_info = ob.prepare_working_opju_copy(
            source_path,
            out_p,
            output_opju_name=cfg.get("output_opju_name"),
        )
    except Exception as exc:
        return _fail(_extract_error_code(exc, "ERR_SOURCE_BUSY"), str(exc))

    source_sha256 = copy_info["source_sha256"]
    working_opju_str = copy_info["working_opju"]
    working_path = Path(working_opju_str)

    # 2. Resolve bindings plan with concrete values from `loaded_tables` BEFORE opening Origin
    bindings_plan: List[Dict[str, Any]] = []
    target_sheets: List[Tuple[str, str]] = []
    try:
        for b_cfg in (cfg.get("bindings") or ()):
            src_key = str(b_cfg.get("source") or "")
            if src_key not in loaded_tables:
                raise KeyError(f"ERR_WORKSHEET_NOT_FOUND: Loaded table missing for data source key {src_key!r}.")
            tbl = loaded_tables[src_key]
            book_n = str(b_cfg["book"]).strip()
            sheet_n = str(b_cfg["sheet"]).strip()
            if (book_n, sheet_n) not in target_sheets:
                target_sheets.append((book_n, sheet_n))
            resolved_cols: List[Dict[str, Any]] = []
            for c_cfg in (b_cfg.get("columns") or ()):
                raw_tgt = c_cfg.get("target")
                if not isinstance(raw_tgt, str) or not raw_tgt.strip():
                    raise ValueError(
                        f"ERR_COLUMN_NOT_FOUND: Target column in '[{book_n}]{sheet_n}' must be a non-empty short-name string, got {raw_tgt!r}."
                    )
                vals = ob._extract_strict_column_values(tbl, c_cfg["from"])
                resolved_cols.append(
                    {
                        "target": raw_tgt.strip(),
                        "from": c_cfg["from"],
                        "values": vals,
                        "missing": str(c_cfg.get("missing") or b_cfg.get("missing") or missing_policy),
                    }
                )
            bindings_plan.append(
                {
                    "book": book_n,
                    "sheet": sheet_n,
                    "source": src_key,
                    "strategy": b_cfg.get("strategy", "replace_truncate"),
                    "preserve_metadata": b_cfg.get("preserve_metadata", True),
                    "update_metadata": b_cfg.get("update_metadata", False),
                    "missing": b_cfg.get("missing", missing_policy),
                    "columns": resolved_cols,
                }
            )
    except Exception as exc:
        return _fail(_extract_error_code(exc, "ERR_COLUMN_NOT_FOUND"), str(exc))

    # 3. Execute all Origin operations strictly inside working_path
    ext_fail_tuple: Optional[Tuple[str, str, Dict[str, Any]]] = None
    try:
        with _tracked_origin_session(session_state) as op:
            ob.open_working_project(op, working_path, readonly=False)
            before_state = ob.snapshot_origin_project(op, target_sheets=target_sheets)

            update_report = ob.apply_worksheet_column_updates(
                op,
                bindings_plan,
                formula_policy=formula_policy,
            )

            # Recalc policy
            ran_uids: List[int] = []
            if recalc_policy == "auto_only":
                op.wait("r")
            elif recalc_policy == "listed":
                req_uids = [int(u) for u in (recalc_cfg.get("operation_uids") or ())]
                known_uids = {int(o["uid"]) for o in (before_state.get("operations") or ())}
                for uid in req_uids:
                    if known_uids and uid not in known_uids:
                        raise RuntimeError(
                            f"ERR_RECALC_FAILED: Listed operation UID {uid} does not exist in project operations."
                        )
                    op.lt_exec(f"run -p aui {uid};")
                    ran_uids.append(uid)
                op.wait("r")
            elif recalc_policy == "none":
                pass
            else:
                raise ValueError(f"ERR_RECALC_FAILED: Unsupported recalc policy {recalc_policy!r}.")

            update_report["recalc_policy"] = recalc_policy
            update_report["recalc_ran_uids"] = ran_uids

            # Rescale policy (`preserve` leaves limits untouched; `fit_affected` fits affected non-overlay layers preserving scale & invert)
            if rescale_mode == "fit_affected":
                before_graphs_map = (before_state.get("graphs") or {}) if isinstance(before_state, dict) else {}
                for gname in update_report.get("affected_graphs") or ():
                    gp_aff = op.find_graph(gname)
                    if gp_aff is None:
                        continue
                    g_bef_snap = before_graphs_map.get(gname)
                    if g_bef_snap is None and isinstance(before_graphs_map, dict):
                        g_bef_snap = next(
                            (v for k, v in before_graphs_map.items() if str(k).lower() == str(gname).lower()),
                            None,
                        )
                    if g_bef_snap is None:
                        g_bef_snap = pio.snapshot_graph_bindings(op, gp_aff)
                    overlay_layer_nums = {
                        int(ly_b.get("layer_num", idx_b + 1))
                        for idx_b, ly_b in enumerate(
                            (g_bef_snap.get("layers") or ()) if isinstance(g_bef_snap, dict) else ()
                        )
                        if isinstance(ly_b, dict) and bool(ly_b.get("is_typography_overlay"))
                    }
                    for l_idx in range(len(gp_aff)):
                        if (l_idx + 1) in overlay_layer_nums:
                            continue
                        gl_a = gp_aff[l_idx]
                        if len(gl_a.plot_list()) == 0:
                            continue
                        ob.activate_layer(op, gp_aff, l_idx + 1)
                        try:
                            x_ax = gl_a.axis("x")
                            y_ax = gl_a.axis("y")
                            x_inv = float(x_ax.sfrom) > float(x_ax.sto)
                            y_inv = float(y_ax.sfrom) > float(y_ax.sto)
                        except Exception:
                            x_inv, y_inv = False, False
                        gl_a.rescale()
                        if x_inv:
                            xf, xt = float(gl_a.axis("x").sfrom), float(gl_a.axis("x").sto)
                            if xf < xt:
                                gl_a.axis("x").set_limits(xt, xf)
                        if y_inv:
                            yf, yt = float(gl_a.axis("y").sfrom), float(gl_a.axis("y").sto)
                            if yf < yt:
                                gl_a.axis("y").set_limits(yt, yf)

            after_state = ob.snapshot_origin_project(op, target_sheets=target_sheets)

            import validator as _val_mod

            audit_res = _val_mod.audit_project_update(
                before_state,
                after_state,
                update_report,
                rescale=rescale_mode,
                clipping=clipping_mode,
            )

            for be in (audit_res.get("blocking_errors") or ()):
                be_dict = dict(be) if isinstance(be, dict) else {"code": "ERR_WRITEBACK_AUDIT_FAILED", "detail": str(be)}
                blocking_errors.append(be_dict)
                findings.append(be_dict)
            for wa in (audit_res.get("warnings") or ()):
                wa_dict = dict(wa) if isinstance(wa, dict) else {"code": "WARN_UPDATE_AUDIT", "detail": str(wa)}
                warnings_out.append(wa_dict)
                findings.append(wa_dict)

            # Export requested graphs using `prepare_page="preserve"`
            oc.clear_session_export_receipts()
            export_graphs = _select_graphs_to_export(
                after_state, graphs_cfg, update_report.get("affected_graphs") or ()
            )

            # Controlled L3 extension strictly at stage='before_export' (fail-fast before export on error)
            if origin_extension is not None:
                ext_target_gps = [op.find_graph(gn) for gn in export_graphs if op.find_graph(gn) is not None]
                if not ext_target_gps:
                    ext_target_gps = list(op.pages("g"))
                ext_receipt = apply_origin_extension_plan(op, ext_target_gps, origin_extension)
                if ext_receipt.get("status") in ("rejected", "failed"):
                    err_ext_code = str(ext_receipt.get("error_code") or "ERR_EXTENSION_EXECUTION")
                    err_ext_detail = "; ".join(
                        str(d.get("error") or d) for d in (ext_receipt.get("details") or [])
                    ) or f"origin_extension failed ({err_ext_code})."
                    if isinstance(audit_res, dict):
                        audit_res["passed"] = False
                    caps_final = oc.get_session_capabilities()
                    compat_warns = oc.get_session_compat_warnings()
                    session_diags = oc.get_session_diagnostics()
                    ext_fail_tuple = (
                        err_ext_code,
                        err_ext_detail,
                        {
                            **caps_final.to_dict(),
                            "warnings": compat_warns,
                            "diagnostics": session_diags,
                        },
                    )

            if ext_fail_tuple is None:
                title_prefix = _sanitize_file_stem(str(cfg.get("title") or source_path.stem), default="Updated")
                for gname in export_graphs:
                    gp_ex = op.find_graph(gname)
                    if gp_ex is None:
                        continue
                    g_stem = _sanitize_file_stem(f"{title_prefix}_{gname}", default=gname)
                    figs = ob.export_origin_publication_figures(op, gp_ex, out_p, g_stem, **exp_kw)
                    figures_by_graph[gname] = dict(figs)
                    if not primary_figures:
                        primary_figures = dict(figs)
                    all_exported_files.extend(figs.values())
                    graph_pages.append(gname)

                # Save working copy directly (without self-lock rename), enforcing source non-alias after redirect
                saved_working_opju = ob.save_working_project(op, working_path, forbidden_paths=(source_path,))

                # In-session read-only reopen verification (preserves `ob.*` mock seams)
                if verify_reopen and saved_working_opju:
                    pio.reopen_project_readonly(op, saved_working_opju, open_fn=ob.open_working_project)
                    reopen_snapshot = ob.snapshot_origin_project(op, target_sheets=target_sheets)
                    reopen_ok = pio.verify_updated_columns_on_reopen(
                        update_report.get("updated_columns") or (),
                        reopen_snapshot,
                    )
                    if reopen_ok:
                        for gname, g_after in (after_state.get("graphs") or {}).items():
                            g_re = (reopen_snapshot.get("graphs") or {}).get(gname)
                            g_ok, _ = pio.verify_graph_layers_unbroken(
                                g_after,
                                g_re,
                                check_object_count=True,
                                check_bindings_and_axes=True,
                            )
                            if not g_ok:
                                reopen_ok = False
                                break
                    reopen_verified = reopen_ok
                    if not reopen_verified:
                        err_re = {
                            "level": "ERR_REOPEN_VERIFY_FAILED",
                            "code": "ERR_REOPEN_VERIFY_FAILED",
                            "detail": f"Post-save read-only reopen verification failed for '{saved_working_opju}'.",
                        }
                        blocking_errors.append(err_re)
                        findings.append(err_re)
                        if isinstance(audit_res, dict):
                            audit_res["passed"] = False

                # Build uniform `opju_snapshot` inside the same COM session
                snap_graphs_upd: List[Dict[str, Any]] = []
                after_graphs_map = (after_state.get("graphs") or {}) if isinstance(after_state, dict) else {}
                if reopen_verified and isinstance(reopen_snapshot, dict):
                    src_g_map = reopen_snapshot.get("graphs") or {}
                    cap_mode_upd = "reopen_verified"
                    ordered_gnames = list(graph_pages) if graph_pages else list(src_g_map.keys())
                    for g_i, gn_u in enumerate(ordered_gnames):
                        g_snap_u = src_g_map.get(gn_u)
                        if isinstance(g_snap_u, dict):
                            snap_graphs_upd.append(
                                {
                                    **g_snap_u,
                                    "role": ("primary" if g_i == 0 else "selected"),
                                    "panel_layers": {},
                                    "axis_targets": _build_axis_targets_from_graph_snap(after_graphs_map.get(gn_u)),
                                }
                            )
                else:
                    cap_mode_upd = "live_post_render"
                    ordered_gnames = list(graph_pages) if graph_pages else list(after_graphs_map.keys())
                    for g_i, gn_u in enumerate(ordered_gnames):
                        gp_lu = op.find_graph(gn_u)
                        g_snap_u = (
                            ob.snapshot_graph_bindings(op, gp_lu)
                            if gp_lu is not None
                            else after_graphs_map.get(gn_u)
                        )
                        if isinstance(g_snap_u, dict):
                            snap_graphs_upd.append(
                                {
                                    **g_snap_u,
                                    "role": ("primary" if g_i == 0 else "selected"),
                                    "panel_layers": {},
                                    "axis_targets": _build_axis_targets_from_graph_snap(after_graphs_map.get(gn_u)),
                                }
                            )
                opju_snapshot = _build_opju_snapshot(
                    capture=cap_mode_upd,
                    project_path=(saved_working_opju or working_opju_str),
                    reopen_verified=reopen_verified,
                    primary_graph=(graph_pages[0] if graph_pages else (snap_graphs_upd[0]["graph_name"] if snap_graphs_upd else None)),
                    graph_entries=snap_graphs_upd,
                    exports=oc.get_session_export_receipts(),
                )

                caps_final = oc.get_session_capabilities()
                compat_warns = oc.get_session_compat_warnings()
                session_diags = oc.get_session_diagnostics()
    except Exception as exc:
        return _fail(_extract_error_code(exc, "ERR_RECALC_FAILED"), str(exc))

    # Cleanly remove unsaved working clone AFTER Origin COM exited if L3 extension failed before save
    if ext_fail_tuple is not None:
        try:
            if working_path.exists():
                working_path.unlink()
                working_opju_str = None
        except OSError:
            pass
        return _fail(ext_fail_tuple[0], ext_fail_tuple[1], caps_dict=ext_fail_tuple[2])

    # 4. Pre-writeback rendered deliverable & visual QA closed-loop audit (ZERO extra COM sessions)
    # Include `saved_working_opju` so `.opju` header integrity is always audited even with 0 exported images.
    audit_rendered_fn = None
    try:
        import validator as _val_mod_r

        audit_rendered_fn = getattr(_val_mod_r, "audit_rendered_deliverables", None)
    except Exception:
        audit_rendered_fn = None

    pre_wb_files: List[str] = list(all_exported_files)
    if saved_working_opju and saved_working_opju not in pre_wb_files:
        pre_wb_files.append(saved_working_opju)

    if callable(audit_rendered_fn):
        try:
            rendered_audit = audit_rendered_fn(
                pre_wb_files,
                export_spec=exp_spec,
                opju_snapshot=opju_snapshot,
            )
        except Exception as aud_exc:
            aud_err = {
                "level": "ERR_WRITEBACK_AUDIT_FAILED",
                "code": "ERR_RENDER_AUDIT_EXCEPTION",
                "detail": str(aud_exc),
            }
            rendered_audit = {
                "status": "error",
                "passed": False,
                "passed_file_integrity": False,
                "blocking_errors": [aud_err],
                "findings": [aud_err],
            }
        if isinstance(rendered_audit, dict):
            for be_r in (rendered_audit.get("blocking_errors") or ()):
                be_rd = dict(be_r) if isinstance(be_r, dict) else {"code": "ERR_WRITEBACK_AUDIT_FAILED", "detail": str(be_r)}
                blocking_errors.append(be_rd)
                findings.append(be_rd)
            for wa_r in (rendered_audit.get("warnings") or ()):
                wa_rd = dict(wa_r) if isinstance(wa_r, dict) else {"code": "WARN_RENDERED_AUDIT", "detail": str(wa_r)}
                warnings_out.append(wa_rd)
                findings.append(wa_rd)

    # 5. Post-session source immutability check & optional gated atomic writeback
    try:
        source_unchanged = tc.sha256_file(source_path) == source_sha256
    except OSError:
        source_unchanged = False

    merged_warns = list(compat_warns)
    for _pw in oc.get_session_compat_warnings():
        if _pw not in merged_warns:
            merged_warns.append(_pw)
    merged_diags = list(session_diags)
    for _pd in oc.get_session_diagnostics():
        if _pd not in merged_diags:
            merged_diags.append(_pd)
    caps_payload = {
        **caps_final.to_dict(),
        "warnings": merged_warns,
        "diagnostics": merged_diags,
        "uff_hygiene_guard": oc.get_last_uff_guard_report(),
    }

    if wb_enabled:
        effective_audit = dict(audit_res or {"passed": False, "blocking_errors": []})
        eff_errs = list(effective_audit.get("blocking_errors") or [])
        if not reopen_verified:
            effective_audit["passed"] = False
            eff_errs.append(
                {
                    "code": "ERR_REOPEN_VERIFY_FAILED",
                    "detail": "Writeback refused: post-save read-only reopen verification did not succeed.",
                }
            )
        if isinstance(rendered_audit, dict) and (
            not rendered_audit.get("passed", True) or len(rendered_audit.get("blocking_errors") or ()) > 0
        ):
            effective_audit["passed"] = False
            eff_errs.extend(rendered_audit.get("blocking_errors") or [])
        effective_audit["blocking_errors"] = eff_errs

        work_wb_p = Path(saved_working_opju or working_opju_str)
        if defer_writeback_to_commit:
            # Validate all pre-swap writeback gates WITHOUT mutating `source_path` inside the sandbox;
            # actual atomic `source_path` swap runs during target delivery commit AFTER target-collision checks pass.
            exp_hash = str(writeback_cfg.get("expected_sha256") or "").strip()
            waive_fixed_win = bool(allow_fixed_row_wb or allow_fixed_alias_wb)
            has_unwaived_fixed_win = (not waive_fixed_win) and any(
                "WARN_FIXED_PLOT_ROW_WINDOW"
                in (str(w.get("code") or w.get("level") or "") if isinstance(w, dict) else str(w))
                for w in (effective_audit.get("warnings") or ())
            )
            clip_items_wb = [
                c
                for c in (effective_audit.get("clipping_report") or ())
                if isinstance(c, dict) and (int(c.get("clipped_x_count", 0)) > 0 or int(c.get("clipped_y_count", 0)) > 0)
            ]
            wb_pre_err: Optional[Tuple[str, str]] = None
            if not re.fullmatch(r"[0-9a-f]{64}", exp_hash):
                wb_pre_err = ("ERR_WRITEBACK_HASH_REQUIRED", "writeback.enabled=true requires a 64-char lowercase hex expected_sha256.")
            elif source_path.suffix.lower() != work_wb_p.suffix.lower():
                wb_pre_err = (
                    "ERR_WRITEBACK_EXT_MISMATCH",
                    f"Refused writeback: working file extension {work_wb_p.suffix!r} differs from source {source_path.suffix!r}.",
                )
            elif effective_audit.get("passed") is not True or len(eff_errs) > 0:
                wb_pre_err = ("ERR_WRITEBACK_AUDIT_FAILED", "Refused writeback: project update audit did not pass cleanly.")
            elif has_unwaived_fixed_win:
                wb_pre_err = (
                    "ERR_WRITEBACK_AUDIT_FAILED",
                    "Refused writeback: WARN_FIXED_PLOT_ROW_WINDOW detected (set allow_fixed_row_window_writeback=true to waive).",
                )
            elif clip_items_wb and not allow_clipped_wb:
                wb_pre_err = (
                    "ERR_AXIS_CLIPPED_AFTER_UPDATE",
                    f"Refused writeback: {len(clip_items_wb)} plot(s) clipped after update (set allow_clipped_writeback=true to override).",
                )
            else:
                try:
                    live_sha_pre = tc.sha256_file(source_path)
                    if exp_hash != source_sha256 or live_sha_pre != exp_hash:
                        wb_pre_err = (
                            "ERR_SOURCE_MODIFIED_CONCURRENTLY",
                            f"Source SHA-256 mismatch (expected={exp_hash}, preflight={source_sha256}, live={live_sha_pre}).",
                        )
                except OSError as exc_wb_io:
                    wb_pre_err = ("ERR_WRITEBACK_SOURCE_LOCKED", f"Source file unreadable before writeback: {exc_wb_io}")

            if wb_pre_err is not None:
                wb_code, wb_detail = wb_pre_err
                writeback_res = {
                    "enabled": True,
                    "performed": False,
                    "source_path": str(source_path.resolve()),
                    "working_path": str(work_wb_p.resolve()),
                    "backup_path": None,
                    "backup_sha256": None,
                    "pre_swap_sha256": None,
                    "post_swap_sha256": None,
                    "error_code": wb_code,
                    "detail": wb_detail,
                }
                err_wb = {"level": wb_code, "code": wb_code, "detail": wb_detail}
                blocking_errors.append(err_wb)
                findings.append(err_wb)
            else:
                writeback_res = {
                    "enabled": True,
                    "performed": False,
                    "deferred_to_commit": True,
                    "source_path": str(source_path.resolve()),
                    "working_path": str(work_wb_p.resolve()),
                    "backup_path": None,
                    "backup_sha256": None,
                    "pre_swap_sha256": source_sha256,
                    "post_swap_sha256": None,
                    "error_code": None,
                    "detail": "Writeback pre-validated; awaiting target delivery commit.",
                }
                pending_wb_spec = {
                    "source_opju": str(source_path.resolve()),
                    "working_opju": str(work_wb_p.resolve()),
                    "expected_sha256": writeback_cfg.get("expected_sha256"),
                    "preflight_sha256": source_sha256,
                    "audit": effective_audit,
                    "allow_clipped_writeback": allow_clipped_wb,
                    "allow_fixed_row_window_writeback": waive_fixed_win,
                }
        else:
            writeback_res = ob.execute_safe_opju_writeback(
                source_path,
                work_wb_p,
                expected_sha256=writeback_cfg.get("expected_sha256"),
                preflight_sha256=source_sha256,
                audit=effective_audit,
                allow_clipped_writeback=allow_clipped_wb,
                allow_fixed_row_window_writeback=(allow_fixed_row_wb or allow_fixed_alias_wb),
            )
            if writeback_res.get("performed"):
                source_unchanged = False
            else:
                wb_code = str(writeback_res.get("error_code") or "ERR_WRITEBACK_AUDIT_FAILED")
                err_wb = {"level": wb_code, "code": wb_code, "detail": str(writeback_res.get("detail") or "")}
                blocking_errors.append(err_wb)
                findings.append(err_wb)

    if blocking_errors:
        first_code = str(blocking_errors[0].get("code") or blocking_errors[0].get("level") or "ERR_WRITEBACK_AUDIT_FAILED")
        return _build_payload("error", first_code, caps_dict=caps_payload)

    return _build_payload("ok", None, caps_dict=caps_payload)


# ---------------------------------------------------------------------------
# v9.0 Cross-OPJU Native LayoutPage Composition (`compose_figure_origin`)
# ---------------------------------------------------------------------------


class _ComposeLayoutPageAdapter:
    """Thin adapter exposing `.name` and `.obj` so `oc.safe_expgraph_*` can export an Origin LayoutPage."""

    def __init__(self, name: str, com_obj: Any):
        self.name = str(name)
        self.obj = com_obj


def _parse_svg_intrinsic_wh(svg_path: Path) -> Optional[Tuple[float, float]]:
    """Parse positive `(width, height)` from an SVG's root attributes or `viewBox` (stdlib XML only)."""
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(svg_path.read_text(encoding="utf-8", errors="strict"))
    except Exception as exc:
        raise ValueError(f"ERR_COMPOSE_IMAGE: Invalid SVG file '{svg_path}': {exc}") from exc

    tag_local = root.tag.split("}")[-1].lower() if isinstance(root.tag, str) else ""
    if tag_local != "svg":
        raise ValueError(f"ERR_COMPOSE_IMAGE: SVG root element must be <svg>, got <{tag_local}> in '{svg_path}'.")

    def _num_attr(raw: Optional[str]) -> Optional[float]:
        if not raw:
            return None
        s = str(raw).strip()
        if s.endswith("%"):
            return None
        m = re.match(r"^([0-9]+(?:\.[0-9]+)?)", s)
        if not m:
            return None
        v = float(m.group(1))
        return v if (math.isfinite(v) and v > 0.0) else None

    w_a = _num_attr(root.attrib.get("width"))
    h_a = _num_attr(root.attrib.get("height"))
    if w_a is not None and h_a is not None:
        return (w_a, h_a)

    vb = str(root.attrib.get("viewBox") or root.attrib.get("viewbox") or "").strip()
    if vb:
        toks = [t for t in re.split(r"[\s,]+", vb) if t]
        if len(toks) == 4:
            try:
                vw, vh = float(toks[2]), float(toks[3])
                if math.isfinite(vw) and math.isfinite(vh) and vw > 0.0 and vh > 0.0:
                    return (vw, vh)
            except ValueError:
                pass
    return None


def _read_image_intrinsic_wh(img_path: Path) -> Optional[Tuple[float, float]]:
    """Validate an image panel file via handle-lock-safe `io.BytesIO` and return `(w, h)` (or `None` only for dimensionless SVGs)."""
    suf = img_path.suffix.lower()
    if suf not in (".png", ".tif", ".tiff", ".jpg", ".jpeg", ".bmp", ".svg"):
        raise ValueError(f"ERR_COMPOSE_IMAGE: Unsupported image format {suf!r} for '{img_path}'.")
    if suf == ".svg":
        return _parse_svg_intrinsic_wh(img_path)
    from PIL import Image

    try:
        with Image.open(io.BytesIO(img_path.read_bytes())) as im:
            im.load()
            w, h = im.size
    except Exception as exc:
        raise ValueError(f"ERR_COMPOSE_IMAGE: Corrupt or unreadable raster image '{img_path}': {exc}") from exc
    if w <= 0 or h <= 0:
        raise ValueError(f"ERR_COMPOSE_IMAGE: Image '{img_path}' has non-positive size ({w}x{h}).")
    return (float(w), float(h))


_sanitize_origin_short_name = functools.partial(ob.sanitize_origin_short_name, allow_underscore=True)


def _resolve_graph_selector(
    pre_graphs: Sequence[Dict[str, Any]],
    panel: Dict[str, Any],
    source_label: str,
) -> Dict[str, Any]:
    """Deterministically resolve a panel's target GraphPage against sorted pre-import source graphs."""
    pid = str(panel.get("panel_id") or "")
    g_name = panel.get("graph_name")
    g_idx = panel.get("graph_index")

    if g_name is not None and g_idx is not None:
        raise ValueError(
            f"ERR_COMPOSE_CONFIG: Panel '{pid}' cannot specify both graph_name and graph_index."
        )
    if not pre_graphs:
        raise RuntimeError(
            f"ERR_COMPOSE_GRAPH_SELECT: Source '{source_label}' contains 0 GraphPages (cannot satisfy panel '{pid}')."
        )

    if g_name is not None:
        g_name_s = str(g_name).strip()
        for g in pre_graphs:
            if str(g.get("name") or "").strip().lower() == g_name_s.lower():
                return dict(g)
        avail = [str(g.get("name") or "") for g in pre_graphs]
        raise KeyError(
            f"ERR_COMPOSE_GRAPH_SELECT: Panel '{pid}' requested graph_name={g_name_s!r} not found in "
            f"'{source_label}' (available: {avail})."
        )

    if g_idx is not None:
        if isinstance(g_idx, bool) or not isinstance(g_idx, (int, np.integer)) or int(g_idx) < 0:
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: Panel '{pid}' graph_index must be a non-negative integer, got {g_idx!r}."
            )
        idx_i = int(g_idx)
        if idx_i >= len(pre_graphs):
            avail = [str(g.get("name") or "") for g in pre_graphs]
            raise IndexError(
                f"ERR_COMPOSE_GRAPH_SELECT: Panel '{pid}' graph_index={idx_i} out of range for "
                f"'{source_label}' ({len(pre_graphs)} graphs: {avail})."
            )
        return dict(pre_graphs[idx_i])

    if len(pre_graphs) == 1:
        return dict(pre_graphs[0])

    avail = [str(g.get("name") or "") for g in pre_graphs]
    raise ValueError(
        f"ERR_COMPOSE_GRAPH_SELECT: Source '{source_label}' has {len(pre_graphs)} GraphPages ({avail}); "
        f"panel '{pid}' must specify explicit graph_name or graph_index."
    )


_format_graph_snap_for_compose = pio.format_graph_snap_for_compose


def detect_image_plot_frame_and_ink_frac(img_path: str | Path) -> Optional[Dict[str, List[float]]]:
    """Detect outer ink bbox and primary black plot-frame rectangle in normalized `[0..1]` fractions.

    Handles both rectangular Cartesian panels and square heatmaps with a right-side colorbar by
    clustering vertical border runs; falls back cleanly to the ink bbox when no crisp dark plot
    frame exists (e.g., SEM/TEM micrographs or borderless schematics).
    """
    from PIL import Image as _PILImage

    p = Path(img_path)
    if not p.is_file() or p.suffix.lower() == ".svg":
        return None
    try:
        with _PILImage.open(p) as im:
            arr = np.asarray(im.convert("RGB"))
    except Exception:
        return None
    if arr.ndim != 3 or arr.shape[0] < 16 or arr.shape[1] < 16:
        return None

    h, w = int(arr.shape[0]), int(arr.shape[1])
    nonwhite = np.any(arr < 248, axis=2)
    ys_ink, xs_ink = np.where(nonwhite)
    if len(xs_ink) == 0 or len(ys_ink) == 0:
        return {
            "ink_rect_frac": [0.0, 0.0, 1.0, 1.0],
            "frame_rect_frac": [0.0, 0.0, 1.0, 1.0],
        }
    ix0, iy0 = int(xs_ink.min()), int(ys_ink.min())
    ix1, iy1 = int(xs_ink.max()) + 1, int(ys_ink.max()) + 1
    ink_frac = [ix0 / float(w), iy0 / float(h), max(1, ix1 - ix0) / float(w), max(1, iy1 - iy0) / float(h)]

    dark = (arr[:, :, 0] < 65) & (arr[:, :, 1] < 65) & (arr[:, :, 2] < 65)
    row_cov = dark.sum(axis=1)
    h_rows = np.where(row_cov >= max(12, int(0.32 * (ix1 - ix0))))[0]
    if len(h_rows) >= 2:
        # Cluster contiguous dark horizontal rows and keep thin spine bands (ignoring thick text/tick blocks)
        h_bands: List[Tuple[int, int]] = []
        b0 = int(h_rows[0])
        bp = b0
        for r_val in h_rows[1:]:
            ri = int(r_val)
            if ri > bp + 2:
                h_bands.append((b0, bp))
                b0 = ri
            bp = ri
        h_bands.append((b0, bp))
        max_spine_thick = max(12, int(0.03 * h))
        thin_h_bands = [b for b in h_bands if (b[1] - b[0] + 1) <= max_spine_thick]
        cand_h_bands = thin_h_bands if len(thin_h_bands) >= 2 else h_bands
        fy0, fy1 = int(cand_h_bands[0][0]), int(cand_h_bands[-1][1])
        if (fy1 - fy0) >= max(12, int(0.25 * h)):
            sub = dark[fy0 : fy1 + 1, :]
            col_cov = sub.sum(axis=0)
            v_cols = np.where(col_cov >= max(10, int(0.68 * (fy1 - fy0 + 1))))[0]
            if len(v_cols) >= 2:
                clusters: List[Tuple[int, int]] = []
                c_start = int(v_cols[0])
                c_prev = c_start
                for c_val in v_cols[1:]:
                    ci = int(c_val)
                    if ci > c_prev + max(8, int(0.01 * w)):
                        clusters.append((c_start, c_prev))
                        c_start = ci
                    c_prev = ci
                clusters.append((c_start, c_prev))
                if len(clusters) >= 2:
                    fx0 = clusters[0][0]
                    # Pick the first right border forming a frame width >= 25% of image width
                    fx1 = clusters[-1][1]
                    for cl_l, cl_r in clusters[1:]:
                        if (cl_r - fx0) >= max(16, int(0.25 * w)):
                            fx1 = cl_r
                            break
                    if (fx1 - fx0) >= max(16, int(0.25 * w)):
                        frame_frac = [
                            fx0 / float(w),
                            fy0 / float(h),
                            max(1, fx1 - fx0 + 1) / float(w),
                            max(1, fy1 - fy0 + 1) / float(h),
                        ]
                        return {"ink_rect_frac": ink_frac, "frame_rect_frac": frame_frac}

    return {"ink_rect_frac": ink_frac, "frame_rect_frac": list(ink_frac)}


def _measure_live_graph_content_metrics(
    op: Any,
    gp: Any,
    pe_folder: str,
) -> Optional[Dict[str, List[float]]]:
    """Measure primary Layer-1 plot-frame and outer ink fractions `[0..1]` on a live Origin GraphPage."""
    if op is None or gp is None:
        return None
    try:
        oc.set_lt_str_safe(op, "__so_cm_cd$", str(pe_folder or "/"))
        op.lt_exec('pe_cd "%(__so_cm_cd$)";')
        lp, tp, wp, hp, _uc, _ysl = ob._query_layer_rect_page_pct(op, gp, 1, {})
        if wp <= 1.0 or hp <= 1.0:
            return None
        fx0 = max(0.0, min(0.95, lp / 100.0))
        fy0 = max(0.0, min(0.95, tp / 100.0))
        fw = max(0.05, min(1.0 - fx0, wp / 100.0))
        fh = max(0.05, min(1.0 - fy0, hp / 100.0))

        ix0, iy0 = fx0, fy0
        ix1, iy1 = fx0 + fw, fy0 + fh

        ob.activate_layer(op, gp, 1)
        y_show_lbl = int(round(oc.lt_float_safe(op, "layer.y.showLabels") or 0))
        x_show_lbl = int(round(oc.lt_float_safe(op, "layer.x.showLabels") or 0))
        if y_show_lbl != 0:
            ix0 = min(ix0, max(0.0, fx0 - 0.065))
        if x_show_lbl != 0:
            iy1 = max(iy1, min(1.0, fy0 + fh + 0.075))

        for gobj_nm in ("XB", "YL", "YR", "XT", "SPECTRUM1", "COLORSCALE"):
            bb = ob._query_grobj_lt_bbox_page_pct(op, gp, 1, gobj_nm, refresh=False)
            if bb is None:
                continue
            bl, bt, bw, bh = bb
            if bw <= 0.0 or bh <= 0.0:
                continue
            if -5.0 <= bl <= 105.0 and -5.0 <= bt <= 105.0:
                ix0 = min(ix0, max(0.0, bl / 100.0))
                iy0 = min(iy0, max(0.0, bt / 100.0))
                ix1 = max(ix1, min(1.0, (bl + bw) / 100.0))
                iy1 = max(iy1, min(1.0, (bt + bh) / 100.0))

        # Ensure minimal symmetric padding around frame when axis titles are present
        ix0 = max(0.0, ix0 - 0.008)
        iy0 = max(0.0, iy0 - 0.008)
        ix1 = min(1.0, ix1 + 0.008)
        iy1 = min(1.0, iy1 + 0.008)
        return {
            "frame_rect_frac": [round(fx0, 6), round(fy0, 6), round(fw, 6), round(fh, 6)],
            "ink_rect_frac": [round(ix0, 6), round(iy0, 6), round(max(0.05, ix1 - ix0), 6), round(max(0.05, iy1 - iy0), 6)],
        }
    except Exception:
        return None
    finally:
        try:
            op.lt_exec("del -vs __so_cm_cd$;")
        except Exception:
            pass


def _load_pil_font_for_compose_tag(font_name: str, bold: bool, size_px: int) -> Any:
    """Resolve a crisp TrueType font for EMF-free compose panel tags (`Times New Roman` / `Arial` + fallbacks)."""
    from PIL import ImageFont as _PILFont

    px = max(8, int(round(size_px)))
    fl = str(font_name or "Times New Roman").strip().lower()
    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    is_serif = any(tok in fl for tok in ("times", "serif", "georgia", "cambria", "garamond"))
    if is_serif:
        cands = (
            ["timesbd.ttf", "Times New Roman Bold.ttf", "times.ttf", "georgiab.ttf", "DejaVuSerif-Bold.ttf"]
            if bold
            else ["times.ttf", "Times New Roman.ttf", "georgia.ttf", "DejaVuSerif.ttf"]
        )
    else:
        cands = (
            ["arialbd.ttf", "Arial Bold.ttf", "arial.ttf", "calibrib.ttf", "DejaVuSans-Bold.ttf"]
            if bold
            else ["arial.ttf", "Arial.ttf", "calibri.ttf", "DejaVuSans.ttf"]
        )
    for fn in cands:
        fp = win_fonts / fn
        if fp.is_file():
            try:
                return _PILFont.truetype(str(fp), size=px)
            except Exception:
                continue
        try:
            return _PILFont.truetype(fn, size=px)
        except Exception:
            continue
    return _PILFont.load_default()


def _composite_panel_patch_zorder(
    canvas: Any,
    sub_im: Any,
    dst_x0: int,
    dst_y0: int,
    *,
    opaque: bool = False,
) -> None:
    """Composite a single RGB panel patch onto `canvas` in deterministic top-over-bottom z-order.

    - `opaque=True`: full opaque paste (for true overlapping insets/images so white background
      covers underlying curves cleanly, matching Origin LayoutPage z-order).
    - `opaque=False`: transparent pure-white outer margin (`dist <= 2 -> alpha=0`, smooth ramp
      `dist >= 12 -> alpha=1`) so adjacent panels' white margins never clip neighbor axis labels
      while overlapping ink/fills still honor explicit panel z-order without darker-channel mixing.
    """
    if opaque:
        canvas.paste(sub_im, (dst_x0, dst_y0))
        return
    import numpy as np
    from PIL import Image as _PILImZ

    dst_x1 = dst_x0 + sub_im.width
    dst_y1 = dst_y0 + sub_im.height
    base_arr = np.asarray(canvas.crop((dst_x0, dst_y0, dst_x1, dst_y1)), dtype=np.float32)
    sub_arr = np.asarray(sub_im, dtype=np.float32)
    dist_white = np.max(255.0 - sub_arr, axis=2)
    alpha = np.clip((dist_white - 2.0) / 10.0, 0.0, 1.0)
    # Preserve bit-exact pale pixels (e.g. colormap light ends) wherever the canvas underneath is pure white;
    # only apply the white-margin transparency ramp over already-painted non-white neighbor regions.
    base_is_white = np.all(base_arr >= 254.5, axis=2)
    alpha = np.where(base_is_white, 1.0, alpha)[:, :, None]
    blended = np.rint(base_arr * (1.0 - alpha) + sub_arr * alpha).clip(0.0, 255.0).astype(np.uint8)
    canvas.paste(_PILImZ.fromarray(blended, mode="RGB"), (dst_x0, dst_y0))


def _export_compose_layout_emf_free(
    op: Any,
    layout_name: str,
    out_dir: Path,
    file_stem: str,
    oc_dir: Path,
    *,
    target_w_mm: float,
    tif_dpi: int = 300,
    margin_mode: int = 2,
    trim_pad_px: Optional[int] = None,
    export_tif: bool = True,
    tif_compression: str = "lzw",
    export_png: bool = False,
    make_qa_preview: bool = True,
    qa_jpeg_quality: int = 82,
    image_panel_paths: Optional[Dict[str, Path]] = None,
    tag_size_pt_override: Optional[float] = None,
    tag_font_default: str = "Times New Roman",
    tag_bold_default: bool = True,
    record_receipt: bool = True,
    reject_real_overlap: bool = False,
    reject_extra_annotations: bool = False,
    allowed_margin_pairs: Optional[Sequence[Sequence[str]]] = None,
) -> Dict[str, Any]:
    """
    EMF-free 1:1 WYSIWYG rasterizer for Origin `LayoutPage` compositions containing live-linked
    `opju_graph` panels (optionally mixed with raster `image` panels).

    Bypasses Origin 2024 headless COM `LayoutPage` `expGraph` Windows EMF metafile replay
    (which causes hatched area fills, legend drift, horizontal text clipping, and vertical XB shifts)
    by exporting each linked `GraphPage` directly at full-page 300/600 dpi and compositing onto a
    high-resolution RGB canvas at exact `ComposeFig` logical-unit coordinates in explicit panel
    z-order, followed by physical-pt `(a)-(f)` tags and exact `page` or `tight_in_page` cropping.
    Note: `reject_extra_annotations` defaults to `False` (symmetric with `reject_real_overlap`);
    `layout_backend="auto"` callers MUST pass `reject_extra_annotations=True` so LayoutPages with
    extra GUI-drawn annotations (arrows/lines/non-tag text) fall back cleanly to `native_expgraph`.
    """
    from PIL import Image as _PILImage, ImageChops as _PILChops, ImageDraw as _PILDraw

    snap = ob.dump_layout_page_state(op, layout_name, oc_dir)
    page_w_lu = int(snap.get("width_lu") or 0)
    page_h_lu = int(snap.get("height_lu") or 0)
    if page_w_lu <= 0 or page_h_lu <= 0:
        raise RuntimeError(f"ERR_COMPOSE_EXPORT: LayoutPage '{layout_name}' has invalid dimensions ({page_w_lu}x{page_h_lu}).")

    bfs = ob.list_project_pages_bfs(op, oc_dir)
    folder_by_graph = {
        str(r["name"]).lower(): str(r.get("pe_folder") or "/")
        for r in bfs
        if int(r.get("oc_type") or 0) == 3
    }

    objs = list(snap.get("objects") or [])
    panels_all = [o for o in objs if o.get("kind") in ("graph", "image")]
    tags_all = [o for o in objs if o.get("kind") == "tag"]
    extra_objs = [o for o in objs if o.get("kind") not in ("graph", "image", "tag")]
    if extra_objs and reject_extra_annotations:
        return {"supported": False, "reason": f"extra_layout_annotations:{len(extra_objs)}"}
    if not panels_all:
        raise RuntimeError(f"ERR_COMPOSE_EXPORT: LayoutPage '{layout_name}' contains no panel objects to export.")

    img_map_ci = {str(k).lower(): Path(v) for k, v in (image_panel_paths or {}).items()}
    # Validate all image objects can be resolved (if any embedded image lacks a raster path, signal caller to fallback)
    for po_chk in panels_all:
        if po_chk.get("kind") == "image":
            p_nm_ci = str(po_chk.get("name") or "").lower()
            src_img = img_map_ci.get(p_nm_ci)
            if src_img is None or not src_img.is_file() or src_img.suffix.lower() == ".svg":
                return {"supported": False, "reason": f"embedded_or_svg_image:{po_chk.get('name')}"}

    panel_dir = oc_dir / f"emf_free_panels_{uuid.uuid4().hex[:6]}"
    panel_dir.mkdir(parents=True, exist_ok=True)
    panel_rasters: Dict[str, Path] = {}
    exported_graphs_cache: Dict[str, Path] = {}

    # Preserve prior session export receipts so temporary per-panel exports inside `panel_dir`
    # (which is deleted with `oc_dir`) never pollute `opju_snapshot['exports']` during audit.
    prev_export_receipts = oc.get_session_export_receipts()
    try:
        for p_obj in panels_all:
            obj_nm = str(p_obj.get("name") or "")
            if p_obj.get("kind") == "image":
                panel_rasters[obj_nm] = img_map_ci[obj_nm.lower()]
                continue
            gnm = str(p_obj.get("linked_graph") or "").strip()
            if not gnm:
                raise RuntimeError(f"ERR_COMPOSE_EXPORT: Graph panel '{obj_nm}' has empty linked_graph.")
            g_key = gnm.lower()
            if g_key in exported_graphs_cache:
                panel_rasters[obj_nm] = exported_graphs_cache[g_key]
                continue
            fld = folder_by_graph.get(g_key, "/")
            oc.set_lt_str_safe(op, "__so_ef_cd$", fld)
            op.lt_exec('pe_cd "%(__so_ef_cd$)";')
            gp = op.find_graph(gnm)
            if gp is None:
                raise RuntimeError(f"ERR_COMPOSE_EXPORT: Linked GraphPage '{gnm}' not found in folder '{fld}'.")

            # Normalize GUI-saved `\l(1.1)\b( Text)` spacing strictly transiently (restored after export!)
            lg_restore_pair: Optional[Tuple[Any, str]] = None
            try:
                lg_i = gp[0].label("Legend")
                if lg_i is not None:
                    t_raw = str(getattr(lg_i, "text", "") or "")
                    t_fix = ob._normalize_legend_swatch_spacing(t_raw)
                    if t_fix != t_raw:
                        lg_i.text = t_fix
                        lg_restore_pair = (lg_i, t_raw)
            except Exception:
                pass

            # Read real page width in inches so direct GraphPage export preserves exact physical typography!
            pw_g_in = float(getattr(getattr(gp, "obj", None), "Width", 0.0) or 0.0)
            if pw_g_in <= 0.5 or pw_g_in > 40.0:
                pw_lt = oc.lt_float_safe(op, "page.width")
                if pw_lt and math.isfinite(float(pw_lt)) and float(pw_lt) > 100.0:
                    pw_g_in = float(pw_lt) / 1000.0
                else:
                    pw_g_in = 10.4
            # Export direct panel at high enough resolution for crisp downsampling (min 300 dpi, or target dpi)
            panel_dpi = max(300, int(tif_dpi))
            try:
                figs_p = ob.export_origin_publication_figures(
                    op,
                    gp,
                    panel_dir,
                    f"ef_{_sanitize_file_stem(gnm, default='Graph')}",
                    width_in=pw_g_in,
                    tif_dpi=panel_dpi,
                    margin_mode=2,  # Exact full GraphPage bounds -> 1:1 match with LayoutPage rect_lu!
                    export_tif=True,
                    tif_compression="lzw",
                    export_png=False,
                    export_pdf=False,
                    make_qa_preview=False,
                    export_spec={
                        "formats": ["tif"],
                        "dpi": panel_dpi,
                        "compression": "lzw",
                        "crop": "page",
                        "target_width_mm": pw_g_in * 25.4,
                        "build_opju": False,
                        "make_qa_preview": False,
                    },
                    prepare_page="preserve",
                    activate_cmd=f'pe_cd "{fld}"; win -a "{gnm}";',
                    linked_graphs=None,  # CRITICAL: Direct standalone GraphPage export (ZERO LayoutPage EMF!)
                )
            finally:
                if lg_restore_pair is not None:
                    try:
                        lg_restore_pair[0].text = lg_restore_pair[1]
                    except Exception:
                        pass
            p_tif = Path(str(figs_p.get("tif") or ""))
            if not p_tif.is_file():
                raise RuntimeError(f"ERR_COMPOSE_EXPORT: Direct GraphPage export produced no TIFF for '{gnm}'.")
            exported_graphs_cache[g_key] = p_tif
            panel_rasters[obj_nm] = p_tif
    finally:
        oc.clear_session_export_receipts()
        for _rec_prev in prev_export_receipts:
            oc.record_export_receipt(_rec_prev)
        try:
            op.lt_exec("del -vs __so_ef_cd$;")
        except Exception:
            pass

    # Detect real (non-margin) panel overlaps so `auto` can fall back cleanly to `native_expgraph`
    # for opaque insets/dragged overlaps, and explicit `emf_free_direct` uses opaque paste on overlapping top panels.
    allowed_margin_set: set[Tuple[str, str]] = set()
    for pair in (allowed_margin_pairs or ()):
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            a_k = str(pair[0] or "").strip().casefold()
            b_k = str(pair[1] or "").strip().casefold()
            if a_k and b_k:
                allowed_margin_set.add((min(a_k, b_k), max(a_k, b_k)))

    panel_ink_lu: Dict[str, Tuple[float, float, float, float]] = {}
    for p_obj in panels_all:
        obj_nm = str(p_obj.get("name") or "")
        rx, ry, rw, rh = [float(v) for v in p_obj["rect_lu"]]
        if p_obj.get("kind") == "image":
            panel_ink_lu[obj_nm] = (rx, ry, rx + rw, ry + rh)
        else:
            m_ef = detect_image_plot_frame_and_ink_frac(panel_rasters[obj_nm])
            if m_ef and m_ef.get("ink_rect_frac"):
                ix, iy, iw, ih = [float(v) for v in m_ef["ink_rect_frac"]]
                panel_ink_lu[obj_nm] = (rx + ix * rw, ry + iy * rh, rx + (ix + iw) * rw, ry + (iy + ih) * rh)
            else:
                panel_ink_lu[obj_nm] = (rx, ry, rx + rw, ry + rh)

    opaque_panel_names: set[str] = set()
    for i_p in range(len(panels_all)):
        pi_o = panels_all[i_p]
        nm_i = str(pi_o.get("name") or "")
        ri_x, ri_y, ri_w, ri_h = [float(v) for v in pi_o["rect_lu"]]
        bi = panel_ink_lu[nm_i]
        for j_p in range(i_p + 1, len(panels_all)):
            pj_o = panels_all[j_p]
            nm_j = str(pj_o.get("name") or "")
            rj_x, rj_y, rj_w, rj_h = [float(v) for v in pj_o["rect_lu"]]
            rect_ov = ri_x < (rj_x + rj_w) and rj_x < (ri_x + ri_w) and ri_y < (rj_y + rj_h) and rj_y < (ri_y + ri_h)
            if not rect_ov:
                continue
            pk_ci = (min(nm_i.casefold(), nm_j.casefold()), max(nm_i.casefold(), nm_j.casefold()))
            if pk_ci in allowed_margin_set:
                continue
            bj = panel_ink_lu[nm_j]
            ink_ov = (
                bi[0] < bj[2] and bj[0] < bi[2] and bi[1] < bj[3] and bj[1] < bi[3]
            ) or (pi_o.get("kind") == "image" or pj_o.get("kind") == "image")
            if ink_ov:
                if reject_real_overlap:
                    return {"supported": False, "reason": f"real_panel_overlap:{nm_i},{nm_j}"}
                opaque_panel_names.add(nm_j)

    # Supersampled internal raster canvas mapped 1:1 from LayoutPage LU (`1/1000 inch`).
    dpi_eff = max(72, int(tif_dpi))
    target_w_px = max(64, int(round((float(target_w_mm) / 25.4) * float(dpi_eff))))
    # Compute internal scale (~2x final target resolution, capped cleanly for memory safety)
    lu_to_px = max(0.30, min(0.75, (target_w_px * 1.8) / max(1.0, float(page_w_lu))))

    is_page_crop = int(margin_mode) == 2
    if is_page_crop:
        min_x_lu, min_y_lu = 0, 0
        max_x_lu, max_y_lu = page_w_lu, page_h_lu
    else:
        all_rects = [list(o["rect_lu"]) for o in panels_all + tags_all if o.get("rect_lu")]
        min_x_lu = min(0, min(int(r[0]) for r in all_rects) - 80)
        min_y_lu = min(0, min(int(r[1]) for r in all_rects) - 80)
        max_x_lu = max(page_w_lu, max(int(r[0]) + int(r[2]) for r in all_rects) + 80)
        max_y_lu = max(page_h_lu, max(int(r[1]) + int(r[3]) for r in all_rects) + 80)

    cw = max(16, int(round((max_x_lu - min_x_lu) * lu_to_px)))
    ch = max(16, int(round((max_y_lu - min_y_lu) * lu_to_px)))
    canvas = _PILImage.new("RGB", (cw, ch), (255, 255, 255))

    # Composite in explicit panel z-order: opaque paste for true overlapping insets/images,
    # smooth white-margin-transparent z-order alpha blend for adjacent/margin-only overlaps.
    for p_obj in panels_all:
        obj_nm = str(p_obj.get("name") or "")
        rx, ry, rw, rh = [int(v) for v in p_obj["rect_lu"]]
        if rw <= 0 or rh <= 0:
            continue
        px = int(round((rx - min_x_lu) * lu_to_px))
        py = int(round((ry - min_y_lu) * lu_to_px))
        pw = max(1, int(round(rw * lu_to_px)))
        ph = max(1, int(round(rh * lu_to_px)))
        with _PILImage.open(panel_rasters[obj_nm]) as im_p:
            if im_p.mode in ("RGBA", "LA") or (im_p.mode == "P" and "transparency" in im_p.info):
                im_rgba = im_p.convert("RGBA")
                bg_w = _PILImage.new("RGBA", im_rgba.size, (255, 255, 255, 255))
                im_rgb = _PILImage.alpha_composite(bg_w, im_rgba).convert("RGB")
            else:
                im_rgb = im_p.convert("RGB")
            im_rgb = im_rgb.resize((pw, ph), _PILImage.Resampling.LANCZOS)
        # Clip patch safely if panel extends slightly past canvas edge
        dst_x0 = max(0, px)
        dst_y0 = max(0, py)
        dst_x1 = min(cw, px + pw)
        dst_y1 = min(ch, py + ph)
        if dst_x1 <= dst_x0 or dst_y1 <= dst_y0:
            continue
        sub_im = im_rgb.crop((dst_x0 - px, dst_y0 - py, dst_x1 - px, dst_y1 - py))
        _composite_panel_patch_zorder(
            canvas,
            sub_im,
            dst_x0,
            dst_y0,
            opaque=(obj_nm in opaque_panel_names),
        )

    # Determine final scaling ratio from internal pixels -> final 300/600 dpi pixels,
    # unioning horizontal tag bounds so tags sitting outside panel ink do not shrink requested pt.
    pad_eff = 0 if is_page_crop else (24 if trim_pad_px is None else max(0, int(trim_pad_px)))
    if is_page_crop:
        ref_content_w = float(cw)
        inner_target_w = float(target_w_px)
    else:
        inv0 = _PILChops.invert(canvas)
        bb0 = inv0.getbbox()
        x_lo_est = float(bb0[0]) if bb0 else 0.0
        x_hi_est = float(bb0[2]) if bb0 else float(cw)
        for t_est in tags_all:
            if not str(t_est.get("text") or "").strip():
                continue
            rl_e = list(t_est.get("rect_lu") or [0, 0, 0, 0])
            tx_e = max(0.0, (float(rl_e[0]) - min_x_lu) * lu_to_px)
            tw_e = max(0.0, float(rl_e[2]) * lu_to_px)
            x_lo_est = min(x_lo_est, tx_e)
            x_hi_est = max(x_hi_est, min(float(cw), tx_e + tw_e))
        ref_content_w = max(1.0, x_hi_est - x_lo_est)
        inner_target_w = max(16.0, float(target_w_px - 2 * pad_eff))

    scale_hi_to_final = inner_target_w / max(1.0, ref_content_w)

    # Render crisp native-equivalent `(a)-(f)` tags at exact physical point size!
    draw = _PILDraw.Draw(canvas)
    for t_obj in tags_all:
        txt = str(t_obj.get("text") or "").strip()
        if not txt:
            continue
        rx, ry, _rw, _rh = [int(v) for v in t_obj["rect_lu"]]
        tx = int(round((rx - min_x_lu) * lu_to_px))
        ty = int(round((ry - min_y_lu) * lu_to_px))
        t_pt = float(tag_size_pt_override) if tag_size_pt_override is not None else float(t_obj.get("size_pt") or 10.0)
        t_font_nm = str(t_obj.get("font") or tag_font_default or "Times New Roman").strip()
        t_bold = bool(t_obj.get("bold")) if t_obj.get("bold") is not None else bool(tag_bold_default)
        t_col_hex = str(t_obj.get("color") or "#000000").strip()
        try:
            t_rgb = ot.parse_hex_rgb(t_col_hex)
        except Exception:
            t_rgb = (0, 0, 0)
        tag_px_final = max(6.0, t_pt * (float(dpi_eff) / 72.0))
        tag_px_hi = max(10, int(round(tag_px_final / max(1e-6, scale_hi_to_final))))
        pil_fnt = _load_pil_font_for_compose_tag(t_font_nm, t_bold, tag_px_hi)
        draw.text((max(0, tx), max(0, ty)), txt, fill=t_rgb, font=pil_fnt)

    if is_page_crop:
        final_w_px = target_w_px
        final_h_px = max(16, int(round(ch * (final_w_px / float(cw)))))
        final_im = canvas.resize((final_w_px, final_h_px), _PILImage.Resampling.LANCZOS)
    else:
        inv2 = _PILChops.invert(canvas)
        bb2 = inv2.getbbox()
        cropped = canvas.crop(bb2) if bb2 else canvas
        inner_w = max(16, target_w_px - 2 * pad_eff)
        inner_h = max(16, int(round(cropped.height * (inner_w / float(cropped.width)))))
        resized = cropped.resize((inner_w, inner_h), _PILImage.Resampling.LANCZOS)
        final_im = _PILImage.new("RGB", (target_w_px, inner_h + 2 * pad_eff), (255, 255, 255))
        final_im.paste(resized, (pad_eff, pad_eff))

    out_dir.mkdir(parents=True, exist_ok=True)
    res_figs: Dict[str, str] = {}
    req_w_in = round(float(target_w_mm) / 25.4, 6)
    trim_meta = (
        {"trimmed_margin": True, "post_trim_size_px": [int(final_im.width), int(final_im.height)]}
        if not is_page_crop
        else {}
    )
    if export_tif:
        tif_path = (out_dir / f"{file_stem}.tif").resolve()
        comp_arg = "tiff_lzw" if str(tif_compression or "lzw").strip().lower() == "lzw" else None
        save_kw: Dict[str, Any] = {"format": "TIFF", "dpi": (dpi_eff, dpi_eff)}
        if comp_arg:
            save_kw["compression"] = comp_arg
        final_im.save(tif_path, **save_kw)
        res_figs["tif"] = str(tif_path)
        if record_receipt:
            oc.record_export_receipt(
                {
                    "graph_name": layout_name,
                    "format": "tif",
                    "path": str(tif_path),
                    "requested": True,
                    "backend": "emf_free_direct",
                    "requested_margin": int(margin_mode),
                    "effective_margin": 2 if is_page_crop else None,
                    "requested_width_in": req_w_in,
                    "requested_dpi": dpi_eff,
                    "image_size_px": [int(final_im.width), int(final_im.height)],
                    **trim_meta,
                }
            )
    if export_png:
        png_path = (out_dir / f"{file_stem}.png").resolve()
        final_im.save(png_path, format="PNG", dpi=(dpi_eff, dpi_eff))
        res_figs["png"] = str(png_path)
        if record_receipt:
            oc.record_export_receipt(
                {
                    "graph_name": layout_name,
                    "format": "png",
                    "path": str(png_path),
                    "requested": True,
                    "backend": "emf_free_direct",
                    "requested_margin": int(margin_mode),
                    "effective_margin": 2 if is_page_crop else None,
                    "requested_width_in": req_w_in,
                    "requested_dpi": dpi_eff,
                    "image_size_px": [int(final_im.width), int(final_im.height)],
                    **trim_meta,
                }
            )
    if make_qa_preview:
        qa_src = res_figs.get("png") or res_figs.get("tif")
        if qa_src:
            res_figs["qa_preview_jpg"] = ob._save_qa_preview_jpeg_locksafe(
                Path(qa_src),
                out_dir,
                file_stem,
                graph_name=layout_name,
                margin_mode=margin_mode,
                quality=qa_jpeg_quality,
            )

    return {
        "supported": True,
        "backend": "emf_free_direct",
        "figures": res_figs,
        "size_px": [int(final_im.width), int(final_im.height)],
        "dpi": dpi_eff,
        "panels_exported": len(panels_all),
        "tags_drawn": len(tags_all),
    }


def _evaluate_and_run_compose_emf_free_backend(
    op: Any,
    layout_name: str,
    out_dir: Path,
    file_stem: str,
    oc_dir: Path,
    *,
    layout_backend_req: str,
    prefer_emf_free_on_auto: bool,
    has_raster_request: bool,
    has_real_overlap: bool = False,
    target_w_mm: float,
    tif_dpi: int,
    margin_mode: int,
    trim_pad_px: Optional[int],
    export_tif: bool,
    tif_compression: str = "lzw",
    export_png: bool = False,
    make_qa_preview: bool = False,
    qa_jpeg_quality: int = 82,
    image_panel_paths: Optional[Mapping[str, Path]] = None,
    tag_font_default: str = "Times New Roman",
    tag_bold_default: bool = True,
    tag_size_pt_override: Optional[float] = None,
    record_receipt: bool = True,
    allowed_margin_pairs: Optional[Sequence[Sequence[str]]] = None,
    emf_free_runner: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Single-source backend decision & runner for LayoutPage raster export shared across:
    1) `compose_figure_origin` (first compose),
    2) `export_compose_opju` (post-GUI hand-edit re-export),
    3) `export_opju_to_ppt_ole` (`image_300dpi` LayoutPage slide export).

    Returns `{backend_used, backend_reason, supported, figures, size_px, error_detail}`.
    """
    req = str(layout_backend_req or "auto").strip().lower()
    if req not in ("auto", "emf_free_direct", "native_expgraph"):
        req = "auto"

    if not has_raster_request:
        return {
            "backend_used": "native_expgraph",
            "backend_reason": "no_raster_requested",
            "supported": False,
            "figures": {},
            "size_px": None,
            "error_detail": None,
        }

    if req == "native_expgraph":
        return {
            "backend_used": "native_expgraph",
            "backend_reason": "requested_native_expgraph",
            "supported": False,
            "figures": {},
            "size_px": None,
            "error_detail": None,
        }

    if req == "auto":
        if has_real_overlap:
            return {
                "backend_used": "native_expgraph",
                "backend_reason": "auto_fallback_real_overlap",
                "supported": False,
                "figures": {},
                "size_px": None,
                "error_detail": None,
            }
        if not prefer_emf_free_on_auto:
            return {
                "backend_used": "native_expgraph",
                "backend_reason": "auto_native_preferred",
                "supported": False,
                "figures": {},
                "size_px": None,
                "error_detail": None,
            }

    runner = emf_free_runner or _export_compose_layout_emf_free
    ef_res = runner(
        op,
        layout_name,
        out_dir,
        file_stem,
        oc_dir,
        target_w_mm=target_w_mm,
        tif_dpi=tif_dpi,
        margin_mode=margin_mode,
        trim_pad_px=trim_pad_px,
        export_tif=export_tif,
        tif_compression=tif_compression,
        export_png=export_png,
        make_qa_preview=make_qa_preview,
        qa_jpeg_quality=qa_jpeg_quality,
        image_panel_paths=image_panel_paths,
        tag_font_default=tag_font_default,
        tag_bold_default=tag_bold_default,
        tag_size_pt_override=tag_size_pt_override,
        record_receipt=record_receipt,
        reject_real_overlap=(req == "auto"),
        reject_extra_annotations=(req == "auto"),
        allowed_margin_pairs=allowed_margin_pairs,
    )
    if ef_res.get("supported"):
        return {
            "backend_used": "emf_free_direct",
            "backend_reason": "requested_emf_free_direct" if req == "emf_free_direct" else "auto_emf_free_supported",
            "supported": True,
            "figures": dict(ef_res.get("figures") or {}),
            "size_px": ef_res.get("size_px"),
            "error_detail": None,
        }

    fb_reason = str(ef_res.get("reason") or "unsupported")
    if req == "emf_free_direct":
        return {
            "backend_used": "emf_free_direct",
            "backend_reason": f"emf_free_rejected:{fb_reason}",
            "supported": False,
            "figures": {},
            "size_px": None,
            "error_detail": fb_reason,
        }
    return {
        "backend_used": "native_expgraph",
        "backend_reason": f"auto_fallback:{fb_reason}",
        "supported": False,
        "figures": {},
        "size_px": None,
        "error_detail": None,
    }


def _build_svg_tag_markup(
    tag_text: str,
    *,
    font: str = "Arial",
    bold: bool = True,
    size_pt: float = 10.0,
    color: str = "#000000",
) -> Tuple[str, int, int]:
    """
    Build a tight, zero-overline vector SVG panel tag (`GROBJ_TN_PATHS`, oc_type_id=34) with
    exact physical logical-unit dimensions (`1/1000 in`) and generous descender / parentheses
    breathing room so `(a), (b), (g), (m)` in Times New Roman Bold and `A, B, M, W` in Arial Bold
    render crisply with zero clipping.

    Returns `(svg_body, tag_w_lu, tag_h_lu)`.
    """
    import xml.sax.saxutils as _saxutils

    clean_txt = str(tag_text or "").strip()
    clean_font = str(font or "Arial").strip() or "Arial"
    pt_val = max(4.0, float(size_pt or 10.0))
    pt_to_lu = 1000.0 / 72.0
    vb_font = 100.0
    vb_h = 136.0
    baseline_y = 100.0

    def _char_em(ch: str) -> float:
        if ch in "MW":
            return 1.00
        if ch in "mw":
            return 0.90
        if ch.isupper():
            return 0.80
        if ch in "()[]":
            return 0.42
        if ch in "ilI1.,;:!| ":
            return 0.38
        return 0.64

    w_em = sum(_char_em(ch) for ch in clean_txt) + 0.28
    vb_w = max(96.0, round(vb_font * w_em, 2))
    tag_h_lu = max(40, int(round(pt_val * pt_to_lu * (vb_h / vb_font))))
    tag_w_lu = max(30, int(round(tag_h_lu * (vb_w / vb_h))))

    font_xml = _saxutils.escape(clean_font, {'"': "&quot;", "'": "&apos;"})
    txt_xml = _saxutils.escape(clean_txt)
    weight_xml = "bold" if bold else "normal"
    fl = clean_font.lower()
    if any(tok in fl for tok in ("times", "serif", "georgia", "garamond", "palatino", "cambria", "book")):
        font_stack = f"{font_xml}, serif"
    elif fl == "arial":
        font_stack = f"{font_xml}, sans-serif"
    else:
        font_stack = f"{font_xml}, Arial, sans-serif"

    svg_body = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{vb_w:.2f}" height="{vb_h:.2f}" '
        f'viewBox="0 0 {vb_w:.2f} {vb_h:.2f}">'
        f'<text x="6" y="{baseline_y:.1f}" font-family="{font_stack}" '
        f'font-size="{vb_font:.1f}" font-weight="{weight_xml}" '
        f'fill="{color}">{txt_xml}</text></svg>'
    )
    return svg_body, tag_w_lu, tag_h_lu


@contextlib.contextmanager
def _shield_layout_native_tags_for_com_export(
    op: Any,
    layout_name: str,
    lay_com: Any,
    tag_shield_items: Sequence[Dict[str, Any]],
    tag_svg_dir: Path,
    oc_dir: Path,
):
    """
    Transiently shield native editable `GROBJ_TN_TEXT` panel tags (`Tag_<pid>`) on a `LayoutPage`
    during external COM `expGraph` when `ob._needs_com_text_shield()` is True, substituting
    temporary zero-overline SVG overlays at identical logical-unit rectangles and unconditionally
    destroying the temporary SVGs + restoring the native text tags (`show=1`, `MO_TOP`) in `finally`.
    The saved `.opju` therefore ALWAYS contains pure editable native `GROBJ_TN_TEXT` tags (zero SVG paths).
    """
    if not tag_shield_items or not ob._needs_com_text_shield():
        yield
        return

    hidden_tags: List[str] = []
    created_tmp_objs: List[str] = []
    try:
        tag_svg_dir.mkdir(parents=True, exist_ok=True)
        for idx_s, item in enumerate(tag_shield_items, start=1):
            t_name = str(item["tag_object_name"])
            tmp_name = f"_TmpShTag_{idx_s}"
            svg_path = tag_svg_dir / f"{tmp_name}.svg"
            svg_path.write_text(str(item["svg_body"]), encoding="utf-8")

            oc.set_lt_str_safe(op, "__so_tsvg$", str(svg_path))
            op.lt_exec(
                f'win -a "{layout_name}"; string __so_tso$ = ""; '
                f'insertImg2g ipg:="{layout_name}" fname:="%(__so_tsvg$)" type:=img xyp:=page oname:=__so_tso$;'
            )
            raw_svg_obj = oc.get_lt_str_safe(op, "__so_tso$").strip()
            try:
                op.lt_exec("del -vs __so_tsvg$; del -vs __so_tso$;")
            except Exception:
                pass
            if not raw_svg_obj:
                continue
            oc.compose_layout_finalize_svg_tag(
                op,
                layout_name,
                raw_svg_obj,
                tmp_name,
                str(item["meta_str"]),
                list(item["shield_rect_lu"]),
                oc_dir,
            )
            created_tmp_objs.append(tmp_name)
            op.lt_exec(f'win -a "{layout_name}"; {t_name}.show = 0;')
            hidden_tags.append(t_name)
        yield
    finally:
        restore_errs: List[str] = []
        for tmp_name in reversed(created_tmp_objs):
            destroyed = False
            try:
                if lay_com is not None and hasattr(lay_com, "Layers"):
                    lay0 = lay_com.Layers(0)
                    g_objs = getattr(lay0, "GraphObjects", None)
                    if g_objs is not None:
                        for go_i in list(g_objs):
                            if str(getattr(go_i, "Name", "") or "").strip().lower() == tmp_name.lower():
                                go_i.Destroy()
                                destroyed = True
                                break
            except Exception:
                pass
            try:
                op.lt_exec(f'win -a "{layout_name}"; if (exist({tmp_name}, 16)) {{ label -r {tmp_name}; }};')
                destroyed = True
            except Exception as exc_d:
                if not destroyed:
                    restore_errs.append(f"Failed to remove temp tag shield '{tmp_name}': {exc_d}")
        for t_name in hidden_tags:
            try:
                op.lt_exec(f'win -a "{layout_name}"; {t_name}.show = 1;')
                oc.compose_layout_bring_to_front(op, layout_name, t_name, oc_dir)
            except Exception as exc_r:
                restore_errs.append(f"Failed to restore native tag '{t_name}': {exc_r}")
        if restore_errs:
            raise RuntimeError("ERR_EXPORT_RESTORE_FAILED: " + "; ".join(restore_errs))


def compose_figure_origin(
    cfg: Dict[str, Any],
    out_dir: str | Path,
    *,
    out_opju: Optional[str | Path] = None,
    export_spec: Optional[Dict[str, Any]] = None,
    layout_plan: Optional[Dict[str, Any]] = None,
    inline_specs: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    OriginPro native cross-OPJU figure composition engine (`mode == 'compose_figure'`).

    Assembles live-linked external `.opju`/`.opj` `GraphPage`s, optional `inline_chart_grammar`
    panels, and external raster/SVG images onto a single Origin `LayoutPage` with zero mutation
    of source projects, exact `page.unit=1` (1/1000 in) shared-edge quantized geometry,
    `ATTACH_TO_PAGE` (`attach=1`) panel tags, 24-bit RGB LZW TIFF export enforcement, and
    closed-loop `readonly=True` reopen verification.
    """
    import tempfile as _tf

    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)

    title = str(cfg.get("title") or "ComposeFig").strip() or "ComposeFig"
    file_stem = _sanitize_file_stem(title, default="ComposeFig")
    layout_name_req = _sanitize_origin_short_name(
        str(cfg.get("layout_name") or title or "ComposeFig"),
        default="ComposeFig",
        max_len=13,
    )

    verify_reopen = _require_strict_bool(cfg.get("verify_reopen", True), "verify_reopen", True)

    panels_cfg = list(cfg.get("panels") or [])
    canvas_cfg = dict(cfg.get("canvas") or {})
    layout_cfg = dict(cfg.get("layout") or {})
    panel_tags_cfg = dict(cfg.get("panel_tags") or {})

    # Resolve export specification with compose defaults
    if export_spec is not None:
        exp_spec = dict(export_spec)
    else:
        exp_spec = ot.resolve_export_spec(cfg, journal_spec=cfg.get("journal_spec"))
        raw_exp = cfg.get("export") or cfg.get("export_spec") or {}
        if isinstance(raw_exp, dict) and "crop" not in raw_exp and "margin_mode" not in raw_exp and "margin_mode" not in cfg:
            exp_spec["crop"] = "page"
            exp_spec["margin_mode"] = 2
        if not exp_spec.get("target_width_mm") and canvas_cfg.get("width_mm"):
            exp_spec["target_width_mm"] = float(canvas_cfg["width_mm"])
    exp_formats = [str(f).strip().lower() for f in (exp_spec.get("formats") or ["tif"])]
    export_tif = "tif" in exp_formats
    export_png = "png" in exp_formats
    export_pdf = "pdf" in exp_formats
    tif_dpi = int(exp_spec.get("dpi") or 300)
    tif_compression = str(exp_spec.get("compression") or "lzw").strip().lower()
    make_qa_preview = bool(exp_spec.get("make_qa_preview", True))
    build_opju_flag = bool(exp_spec.get("build_opju", True))
    crop_mode = str(exp_spec.get("crop") or "page").strip().lower()
    margin_mode = 2 if crop_mode == "page" else int(exp_spec.get("margin_mode", 2))
    layout_backend_req = str(exp_spec.get("layout_backend") or "auto").strip().lower()
    if layout_backend_req not in ("auto", "emf_free_direct", "native_expgraph"):
        layout_backend_req = "auto"
    align_mode_req = str(layout_cfg.get("align_mode") or "slot_outer").strip().lower()

    # Determine output `.opju` path
    if out_opju is not None:
        out_opju_path = Path(out_opju).resolve()
    else:
        custom_nm = str(cfg.get("output_opju_name") or "").strip()
        if custom_nm:
            if not custom_nm.lower().endswith((".opju", ".opj")):
                custom_nm = f"{custom_nm}.opju"
            out_opju_path = (out_p / custom_nm).resolve()
        else:
            out_opju_path = (out_p / f"{file_stem}.opju").resolve()

    blocking_errors: List[Dict[str, Any]] = []
    warnings_out: List[Dict[str, Any]] = []
    findings: List[Dict[str, Any]] = []
    session_state: Dict[str, bool] = {"entered": False}

    def _fail(code: str, detail: str, *, caps_dict: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        err_item = {"level": "error", "code": code, "detail": detail}
        blocking_errors.append(err_item)
        findings.append(err_item)
        return {
            "status": "error",
            "error_code": code,
            "session_entered": bool(session_state["entered"]),
            "mode": "compose_figure",
            "title": title,
            "opju": None,
            "figures": {},
            "primary_figures": {},
            "all_exported_files": [],
            "opju_snapshot": None,
            "compose_receipt": None,
            "origin_compat": caps_dict or oc.get_session_capabilities().to_dict(),
            "reopen_verified": False,
            "blocking_errors": list(blocking_errors),
            "warnings": list(warnings_out),
            "findings": list(findings),
        }

    # --- 1. Stage & Deduplicate External Sources + Guard Output Aliasing ---
    try:
        # F7 defense-in-depth for direct `compose_figure_origin()` callers
        raw_exp_in = cfg.get("export") if isinstance(cfg.get("export"), dict) else (
            cfg.get("export_spec") if isinstance(cfg.get("export_spec"), dict) else {}
        )
        for bk in ("build_opju", "make_qa_preview", "preview_png", "export_pdf", "export_png"):
            if bk in raw_exp_in and raw_exp_in[bk] is not None and not isinstance(raw_exp_in[bk], bool):
                raise ValueError(
                    f"ERR_COMPOSE_CONFIG: export.{bk} must be a strict boolean, got {raw_exp_in[bk]!r}."
                )
            if bk in cfg and cfg[bk] is not None and not isinstance(cfg[bk], bool):
                raise ValueError(
                    f"ERR_COMPOSE_CONFIG: {bk} must be a strict boolean, got {cfg[bk]!r}."
                )
        if export_tif and tif_compression != "lzw":
            raise ValueError(
                f"ERR_COMPOSE_CONFIG: compose_figure TIFF export requires compression='lzw', got {tif_compression!r}."
            )
        if not panels_cfg:
            raise ValueError("ERR_COMPOSE_CONFIG: compose_figure requires at least one panel in panels[].")
        if layout_plan is None:
            layout_plan = cg.solve_compose_layout_mm(
                canvas_cfg,
                layout_cfg,
                panels_cfg,
                panel_tags=panel_tags_cfg,
            )
    except Exception as exc:
        return _fail(_extract_error_code(exc, "ERR_COMPOSE_CONFIG"), str(exc))

    with _tf.TemporaryDirectory(prefix="sciorigin_compose_") as tmp_root_s:
        tmp_root = Path(tmp_root_s).resolve()
        stage_dir = tmp_root / "staged_sources"
        inline_dir = tmp_root / "inline_renders"
        oc_dir = tmp_root / "oc_work"
        stage_dir.mkdir(parents=True, exist_ok=True)
        inline_dir.mkdir(parents=True, exist_ok=True)
        oc_dir.mkdir(parents=True, exist_ok=True)

        try:
            stage_info = ob.deduplicate_and_stage_compose_sources(panels_cfg, stage_dir)
        except Exception as exc:
            return _fail(_extract_error_code(exc, "ERR_COMPOSE_SOURCE"), str(exc))

        all_source_opjus: List[str] = list(stage_info["all_source_opju_paths"])

        # Validate & read image intrinsic dimensions + pre-session SHA-256 up front (F1)
        intrinsic_sizes: Dict[str, Tuple[float, float]] = {}
        panel_content_metrics: Dict[str, Dict[str, Any]] = {}
        svg_needs_post_insert_size: set[str] = set()
        all_source_images: List[str] = []
        image_source_records: List[Dict[str, Any]] = []
        seen_img_keys: set[str] = set()
        for p in panels_cfg:
            pid = str(p.get("panel_id") or "")
            if str(p.get("kind") or "").strip().lower() == "image":
                img_p = Path(str(p.get("source_image") or "")).resolve()
                try:
                    wh = _read_image_intrinsic_wh(img_p)
                    img_sha = tc.sha256_file(img_p)
                except Exception as exc:
                    return _fail(_extract_error_code(exc, "ERR_COMPOSE_IMAGE"), str(exc))
                img_s = str(img_p)
                all_source_images.append(img_s)
                img_k = img_s.lower()
                if img_k not in seen_img_keys:
                    seen_img_keys.add(img_k)
                    image_source_records.append(
                        {
                            "source_id": f"IMG{len(image_source_records) + 1:02d}",
                            "kind": "image",
                            "path": img_s,
                            "sha256_before": img_sha,
                            "sha256_after": None,
                            "import_folder": None,
                            "graph_map": {},
                            "pruned_graphs": [],
                        }
                    )
                if wh is not None:
                    intrinsic_sizes[pid] = wh
                    if align_mode_req == "plot_frame" or str(panel_tags_cfg.get("anchor") or "").lower() in (
                        "frame_top_left",
                        "column_left_above_frame",
                    ):
                        im_cm = detect_image_plot_frame_and_ink_frac(img_p)
                        if im_cm is not None:
                            panel_content_metrics[pid] = im_cm
                else:
                    svg_needs_post_insert_size.add(pid)

        # F1: Block ALL candidate output artifacts (.opju/.opj + tif/tiff/png/pdf + qa preview)
        # against EVERY protected external source (.opju AND source_image)!
        all_protected_sources: List[str] = list(all_source_opjus) + list(all_source_images)
        out_candidates = [
            out_opju_path,
            out_opju_path.with_suffix(".opju"),
            out_opju_path.with_suffix(".opj"),
            (out_p / f"{file_stem}.tif").resolve(),
            (out_p / f"{file_stem}.tiff").resolve(),
            (out_p / f"{file_stem}.png").resolve(),
            (out_p / f"{file_stem}.pdf").resolve(),
            (out_p / "_qa_previews" / f"{file_stem}_preview.jpg").resolve(),
        ]
        for cand_out in out_candidates:
            aliased = ob._path_aliases_any(cand_out, all_protected_sources)
            if aliased is not None:
                return _fail(
                    "ERR_COMPOSE_SOURCE_ALIAS",
                    f"ERR_COMPOSE_SOURCE_ALIAS: Output artifact '{cand_out}' aliases protected source '{aliased}'.",
                )

        # F5: Preflight collision check on normalized Origin object & tag names across all panels
        preflight_panel_objs: Dict[str, str] = {}
        preflight_tag_objs: Dict[str, str] = {}
        for p in panels_cfg:
            pid = str(p.get("panel_id") or "")
            p_obj_norm = _sanitize_origin_short_name(f"Panel_{pid}", default="Panel", max_len=24).lower()
            t_obj_norm = _sanitize_origin_short_name(f"Tag_{pid}", default="Tag", max_len=24).lower()
            if p_obj_norm in preflight_panel_objs:
                return _fail(
                    "ERR_COMPOSE_CONFIG",
                    (
                        f"ERR_COMPOSE_CONFIG: panel_id {pid!r} collides with {preflight_panel_objs[p_obj_norm]!r} "
                        f"on normalized Origin object name '{p_obj_norm}'."
                    ),
                )
            if t_obj_norm in preflight_tag_objs:
                return _fail(
                    "ERR_COMPOSE_CONFIG",
                    (
                        f"ERR_COMPOSE_CONFIG: panel_id {pid!r} collides with {preflight_tag_objs[t_obj_norm]!r} "
                        f"on normalized Origin tag name '{t_obj_norm}'."
                    ),
                )
            preflight_panel_objs[p_obj_norm] = pid
            preflight_tag_objs[t_obj_norm] = pid

        # --- 2. Pre-Render `inline_chart_grammar` Panels into Isolated Temp `.opju`s ---
        staged_sources: List[Dict[str, Any]] = list(stage_info["sources"])
        panel_to_source_id: Dict[str, str] = dict(stage_info["panel_to_source_id"])
        inline_pre_rendered: Dict[str, Dict[str, Any]] = {}

        for p in panels_cfg:
            pid = str(p.get("panel_id") or "")
            if str(p.get("kind") or "").strip().lower() != "inline_chart_grammar":
                continue
            try:
                spec_obj = (inline_specs or {}).get(pid)
                if spec_obj is None:
                    raw_spec = p.get("spec")
                    if not isinstance(raw_spec, dict):
                        raise ValueError(
                            f"ERR_COMPOSE_INLINE: Inline panel '{pid}' requires a dict 'spec'."
                        )
                    if str(raw_spec.get("mode") or "").strip().lower() == "compose_figure":
                        raise ValueError(
                            f"ERR_COMPOSE_INLINE: Inline panel '{pid}' cannot nest mode='compose_figure'."
                        )
                    if raw_spec.get("save_standalone_opju") is True:
                        raise ValueError(
                            f"ERR_COMPOSE_INLINE: Inline panel '{pid}' cannot set save_standalone_opju=true."
                        )
                    sub_cfg = dict(raw_spec)
                    if "paper_style" not in sub_cfg and cfg.get("paper_style") is not None:
                        sub_cfg["paper_style"] = cfg.get("paper_style")
                    if "style_preset" not in sub_cfg and cfg.get("style_preset") is not None:
                        sub_cfg["style_preset"] = cfg.get("style_preset")
                    if "locale" not in sub_cfg and cfg.get("locale") is not None:
                        sub_cfg["locale"] = cfg.get("locale")
                    # F6: Internal temp .opju is a required transport artifact for `doc -a`
                    sub_cfg["build_opju"] = True
                    if isinstance(sub_cfg.get("export"), dict):
                        sub_cfg["export"] = {**sub_cfg["export"], "build_opju": True}
                    if isinstance(sub_cfg.get("export_spec"), dict):
                        sub_cfg["export_spec"] = {**sub_cfg["export_spec"], "build_opju": True}
                    spec_obj = cg.compile_config_to_figure_spec(sub_cfg)
                elif isinstance(spec_obj, dict):
                    sub_cfg = dict(spec_obj)
                    sub_cfg["build_opju"] = True
                    if isinstance(sub_cfg.get("export"), dict):
                        sub_cfg["export"] = {**sub_cfg["export"], "build_opju": True}
                    if isinstance(sub_cfg.get("export_spec"), dict):
                        sub_cfg["export_spec"] = {**sub_cfg["export_spec"], "build_opju": True}
                    spec_obj = cg.compile_config_to_figure_spec(sub_cfg)

                # F6: Always force build_opju=True on the compiled FigureSpec before internal temp pre-render
                spec_obj.build_opju = True
                if isinstance(getattr(spec_obj, "meta", None), dict) and isinstance(
                    spec_obj.meta.get("export_spec"), dict
                ):
                    spec_obj.meta["export_spec"] = {**spec_obj.meta["export_spec"], "build_opju": True}

                p_in_dir = inline_dir / f"in_{pid}"
                p_in_dir.mkdir(parents=True, exist_ok=True)
                p_in_opju = p_in_dir / f"inline_{pid}.opju"
                in_res = _ordr.render_figure_spec_origin(
                    spec_obj,
                    p_in_dir,
                    out_opju=p_in_opju,
                    export_images=False,
                )
                session_state["entered"] = True
                in_opju_actual = Path(str(in_res.get("opju") or p_in_opju)).resolve()
                if not in_opju_actual.exists():
                    raise RuntimeError(
                        f"ERR_COMPOSE_INLINE: Pre-render for inline panel '{pid}' did not produce .opju."
                    )
                in_sha = tc.sha256_file(in_opju_actual)
                s_idx = len(staged_sources) + 1
                source_id = f"S{s_idx:02d}"
                safe_sub = f"{source_id}_Inline_{pid}"[:28]
                src_rec = {
                    "source_id": source_id,
                    "kind": "inline_chart_grammar",
                    "original_path": str(in_opju_actual),
                    "staged_path": str(in_opju_actual),
                    "sha256_before": in_sha,
                    "pe_subfolder": safe_sub,
                    "prune_unselected_graphs": True,
                    "panel_ids": [pid],
                }
                staged_sources.append(src_rec)
                panel_to_source_id[pid] = source_id
                inline_pre_rendered[pid] = {"opju": str(in_opju_actual), "source_id": source_id}
            except Exception as exc:
                if getattr(exc, "_origin_session_entered", False):
                    session_state["entered"] = True
                return _fail(_extract_error_code(exc, "ERR_COMPOSE_INLINE"), str(exc))

        # --- 3. Master OriginPro Native LayoutPage Session ---
        source_by_id: Dict[str, Dict[str, Any]] = {s["source_id"]: s for s in staged_sources}
        panel_by_id: Dict[str, Dict[str, Any]] = {str(p["panel_id"]): dict(p) for p in panels_cfg}

        saved_opju: Optional[str] = None
        figures_out: Dict[str, str] = {}
        all_exported_files: List[str] = []
        reopen_verified = False
        layout_snap: Optional[Dict[str, Any]] = None
        graph_snaps: List[Dict[str, Any]] = []
        compose_receipt: Optional[Dict[str, Any]] = None
        opju_snapshot: Optional[Dict[str, Any]] = None
        caps_final: Optional[oc.OriginCapabilities] = None
        compat_warns: List[str] = []
        session_diags: List[Dict[str, Any]] = []
        export_receipts: List[Dict[str, Any]] = []
        panel_runtime_meta: Dict[str, Dict[str, Any]] = {}
        source_receipts: List[Dict[str, Any]] = []

        try:
            with _tracked_origin_session(session_state) as op:
                oc.clear_session_export_receipts()
                caps_live = oc.get_session_capabilities()
                if not caps_live.supports_layout_compose:
                    raise RuntimeError(
                        f"ERR_COMPOSE_CAPABILITY: {caps_live.release_name} does not support native LayoutPage composition."
                    )

                # Load Origin C LayoutPage bridge once and verify compilation
                oc.ensure_compose_oc_loaded(op, oc_dir)

                # 3a. Pre-inspect each unique staged source (readonly=True) to lock deterministic graph inventory
                pre_graphs_by_sid: Dict[str, List[Dict[str, Any]]] = {}
                selected_orig_by_panel: Dict[str, Dict[str, Any]] = {}

                for srec in staged_sources:
                    sid = srec["source_id"]
                    ob.open_working_project(op, Path(srec["staged_path"]), readonly=True)
                    bfs_src = ob.list_project_pages_bfs(op, oc_dir)
                    src_graphs = [r for r in bfs_src if int(r["oc_type"]) == 3]
                    pre_graphs_by_sid[sid] = src_graphs

                    for pid in srec["panel_ids"]:
                        p_cfg = panel_by_id[pid]
                        sel_g = _resolve_graph_selector(
                            src_graphs,
                            p_cfg,
                            Path(srec["original_path"]).name,
                        )
                        selected_orig_by_panel[pid] = sel_g
                        # Capture live intrinsic aspect ratio of source GraphPage
                        pw_g = float(sel_g.get("page_width") or 0.0)
                        ph_g = float(sel_g.get("page_height") or 0.0)
                        if pw_g > 0.0 and ph_g > 0.0:
                            intrinsic_sizes[pid] = (pw_g, ph_g)
                        if align_mode_req == "plot_frame" or str(panel_tags_cfg.get("anchor") or "").lower() in (
                            "frame_top_left",
                            "column_left_above_frame",
                        ):
                            g_fld_pre = str(sel_g.get("pe_folder") or "/")
                            g_nm_pre = str(sel_g.get("name") or "")
                            try:
                                oc.set_lt_str_safe(op, "__so_pre_cd$", g_fld_pre)
                                op.lt_exec('pe_cd "%(__so_pre_cd$)";')
                                gp_pre = op.find_graph(g_nm_pre)
                                g_cm = _measure_live_graph_content_metrics(op, gp_pre, g_fld_pre)
                                if g_cm is not None:
                                    panel_content_metrics[pid] = g_cm
                            except Exception:
                                pass
                            finally:
                                try:
                                    op.lt_exec("del -vs __so_pre_cd$;")
                                except Exception:
                                    pass

                # 3b. Create clean master composite project and import each unique source into `/Panels/<sid>_<stem>`
                op.new()
                oc.ensure_compose_oc_loaded(op, oc_dir)

                imported_graph_records: List[Dict[str, Any]] = []
                imported_graph_seen_ci: set[str] = set()

                for srec in staged_sources:
                    sid = srec["source_id"]
                    pre_gs = pre_graphs_by_sid[sid]
                    imp = ob.import_staged_opju_into_pe_folder(
                        op,
                        srec["staged_path"],
                        srec["pe_subfolder"],
                        oc_dir,
                        pre_import_graphs=pre_gs,
                        bfs_fn=ob.list_project_pages_bfs,
                    )
                    g_details = imp["graph_details_by_orig"]
                    keep_imported_names_ci: set[str] = set()

                    for pid in srec["panel_ids"]:
                        orig_g_name = str(selected_orig_by_panel[pid]["name"])
                        mapped_g = g_details.get(orig_g_name)
                        if mapped_g is None:
                            raise RuntimeError(
                                f"ERR_COMPOSE_IMPORT: Imported graph mapping missing for '{orig_g_name}' (panel '{pid}')."
                            )
                        imp_gname = str(mapped_g["name"])
                        imp_gfolder = str(mapped_g.get("pe_folder") or imp["import_folder"])
                        keep_imported_names_ci.add(imp_gname.lower())
                        panel_runtime_meta[pid] = {
                            "source_id": sid,
                            "orig_graph_name": orig_g_name,
                            "graph_name": imp_gname,
                            "graph_pe_folder": imp_gfolder,
                            "object_name": _sanitize_origin_short_name(f"Panel_{pid}", default="Panel", max_len=24),
                        }
                        if imp_gname.lower() not in imported_graph_seen_ci:
                            imported_graph_seen_ci.add(imp_gname.lower())
                            imported_graph_records.append(
                                {"graph_name": imp_gname, "pe_folder": imp_gfolder, "source_id": sid}
                            )

                        # Fallback intrinsic aspect ratio if pre-inspect returned 0
                        if pid not in intrinsic_sizes:
                            pw_i = float(mapped_g.get("page_width") or 0.0)
                            ph_i = float(mapped_g.get("page_height") or 0.0)
                            if pw_i > 0.0 and ph_i > 0.0:
                                intrinsic_sizes[pid] = (pw_i, ph_i)

                    pruned_graphs: List[str] = []
                    if srec["prune_unselected_graphs"]:
                        for ag in imp["added_graphs"]:
                            agn = str(ag["name"])
                            if agn.lower() not in keep_imported_names_ci:
                                agf = str(ag.get("pe_folder") or "/")
                                oc.set_lt_str_safe(op, "__so_pcd$", agf)
                                op.lt_exec(f'pe_cd "%(__so_pcd$)"; win -c "{agn}";')
                                pruned_graphs.append(agn)
                        try:
                            op.lt_exec("del -vs __so_pcd$;")
                        except Exception:
                            pass

                    source_receipts.append(
                        {
                            "source_id": sid,
                            "kind": srec["kind"],
                            "path": srec["original_path"],
                            "sha256_before": srec["sha256_before"],
                            "sha256_after": None,
                            "import_folder": imp["import_folder"],
                            "graph_map": imp["graph_map"],
                            "pruned_graphs": pruned_graphs,
                        }
                    )

                # 3c. Create root LayoutPage & set exact `page.unit=1` logical 1/1000-inch dimensions
                op.lt_exec("pe_cd /;")
                op.lt_exec(f'win -t layout Layout "{layout_name_req}";')
                actual_layout_name = oc.get_lt_str_safe(op, "%H").strip() or layout_name_req

                # Ensure initial canvas_lu from layout_plan
                plan_canvas_lu = layout_plan["canvas_lu"]
                page_w_lu = int(plan_canvas_lu["width_lu"])
                page_h_lu = int(plan_canvas_lu["height_lu"])
                op.lt_exec(
                    f'win -a "{actual_layout_name}"; '
                    f"page.unit = 1; "
                    f"page.width = {page_w_lu}; "
                    f"page.height = {page_h_lu};"
                )

                # 3d. Insert dimensionless SVGs first if any so we can read their post-insert natural rect
                pre_inserted_image_objs: Dict[str, str] = {}
                for pid in sorted(svg_needs_post_insert_size):
                    img_p = Path(str(panel_by_id[pid]["source_image"])).resolve()
                    oc.set_lt_str_safe(op, "__so_imgf$", str(img_p))
                    op.lt_exec(
                        f'win -a "{actual_layout_name}"; string __so_imgo$ = ""; '
                        f'insertImg2g ipg:="{actual_layout_name}" fname:="%(__so_imgf$)" type:=img xyp:=page oname:=__so_imgo$;'
                    )
                    imgo = oc.get_lt_str_safe(op, "__so_imgo$").strip()
                    try:
                        op.lt_exec("del -vs __so_imgf$; del -vs __so_imgo$;")
                    except Exception:
                        pass
                    if not imgo:
                        raise RuntimeError(
                            f"ERR_COMPOSE_IMAGE: Origin insertImg2g failed for SVG '{img_p}' (panel '{pid}')."
                        )
                    _, _, nat_w, nat_h = oc.compose_layout_get_obj_rect(op, actual_layout_name, imgo, oc_dir)
                    if nat_w <= 0 or nat_h <= 0:
                        raise RuntimeError(
                            f"ERR_COMPOSE_IMAGE: SVG '{img_p}' inserted with non-positive bounds ({nat_w}x{nat_h})."
                        )
                    intrinsic_sizes[pid] = (float(nat_w), float(nat_h))
                    pre_inserted_image_objs[pid] = imgo

                # 3e. Pass 2 Layout Geometry Solve with COMPLETE live intrinsic_sizes & plot-frame metrics
                final_plan = cg.solve_compose_layout_mm(
                    canvas_cfg,
                    layout_cfg,
                    panels_cfg,
                    panel_tags=panel_tags_cfg,
                    intrinsic_sizes=intrinsic_sizes,
                    panel_content_metrics=(panel_content_metrics or None),
                )
                for adv in (final_plan.get("advisories") or ()):
                    w_item = {"level": "warning", "code": "WARN_COMPOSE_ADVISORY", "detail": str(adv)}
                    warnings_out.append(w_item)
                    findings.append(w_item)

                # Re-assert exact final page_w_lu / page_h_lu (guaranteed identical to Pass 1)
                page_w_lu = int(final_plan["canvas_lu"]["width_lu"])
                page_h_lu = int(final_plan["canvas_lu"]["height_lu"])
                op.lt_exec(
                    f'win -a "{actual_layout_name}"; '
                    f"page.unit = 1; "
                    f"page.width = {page_w_lu}; "
                    f"page.height = {page_h_lu};"
                )

                # 3f. Pass 1: Insert & position ALL panels in `panels[]` order (deterministic z-order!)
                placements_by_id = final_plan["placements_by_id"]
                panel_receipts: List[Dict[str, Any]] = []
                deferred_tags: List[Dict[str, Any]] = []
                used_obj_names_ci: set[str] = set()
                used_tag_names_ci: set[str] = set()

                pt_eff = dict(final_plan.get("panel_tags") or {}) if isinstance(final_plan.get("panel_tags"), dict) else {}
                pt_eff.update({k: v for k, v in panel_tags_cfg.items() if v is not None})
                tag_enabled_global = bool(pt_eff.get("enabled", True))
                tag_font = str(pt_eff.get("font") or "Arial").strip() or "Arial"
                tag_bold = bool(pt_eff.get("bold", True))
                tag_size_pt = float(pt_eff.get("size_pt") or 10.0)
                tag_color_hex = str(pt_eff.get("color") or "#000000").strip()
                try:
                    tag_r, tag_g, tag_b = ot.parse_hex_rgb(tag_color_hex or "#000000")
                except ValueError:
                    tag_r, tag_g, tag_b = (0, 0, 0)
                tag_color_norm = f"#{tag_r:02X}{tag_g:02X}{tag_b:02X}"
                tag_font_id = ob.get_font_id(op, tag_font)

                for p_cfg in panels_cfg:
                    pid = str(p_cfg["panel_id"])
                    p_kind = str(p_cfg["kind"]).strip().lower()
                    pl = placements_by_id[pid]
                    obj_lu = [int(x) for x in pl["object_lu"]]

                    if p_kind in ("opju_graph", "inline_chart_grammar"):
                        rt = panel_runtime_meta[pid]
                        obj_name = rt["object_name"]
                        if obj_name.lower() in used_obj_names_ci:
                            raise ValueError(
                                f"ERR_COMPOSE_CONFIG: Duplicate LayoutPage object name '{obj_name}' for panel '{pid}'."
                            )
                        used_obj_names_ci.add(obj_name.lower())
                        g_name = rt["graph_name"]
                        g_fld = rt["graph_pe_folder"]
                        sid = rt["source_id"]
                        oc.compose_layout_insert_graph(
                            op,
                            actual_layout_name,
                            g_name,
                            obj_name,
                            obj_lu,
                            oc_dir,
                        )
                    elif p_kind == "image":
                        img_p = Path(str(p_cfg["source_image"])).resolve()
                        if pid in pre_inserted_image_objs:
                            obj_name = pre_inserted_image_objs[pid]
                        else:
                            oc.set_lt_str_safe(op, "__so_imgf$", str(img_p))
                            op.lt_exec(
                                f'win -a "{actual_layout_name}"; string __so_imgo$ = ""; '
                                f'insertImg2g ipg:="{actual_layout_name}" fname:="%(__so_imgf$)" type:=img xyp:=page oname:=__so_imgo$;'
                            )
                            obj_name = oc.get_lt_str_safe(op, "__so_imgo$").strip()
                            try:
                                op.lt_exec("del -vs __so_imgf$; del -vs __so_imgo$;")
                            except Exception:
                                pass
                            if not obj_name:
                                raise RuntimeError(
                                    f"ERR_COMPOSE_IMAGE: Origin insertImg2g failed for '{img_p}' (panel '{pid}')."
                                )
                        if obj_name.lower() in used_obj_names_ci:
                            raise ValueError(
                                f"ERR_COMPOSE_CONFIG: Duplicate LayoutPage image object name '{obj_name}' for panel '{pid}'."
                            )
                        used_obj_names_ci.add(obj_name.lower())
                        oc.compose_layout_set_obj_rect(
                            op,
                            actual_layout_name,
                            obj_name,
                            obj_lu,
                            oc_dir,
                        )
                        # F4: Pre-inserted dimensionless SVGs were created before earlier panels;
                        # raise them at their exact `panels[]` z-order position!
                        if pid in pre_inserted_image_objs:
                            oc.compose_layout_bring_to_front(op, actual_layout_name, obj_name, oc_dir)
                        g_name = None
                        g_fld = None
                        sid = None
                    else:
                        raise ValueError(f"ERR_COMPOSE_CONFIG: Unsupported panel kind {p_kind!r} for '{pid}'.")

                    tag_text = str(pl.get("tag") or "").strip() if tag_enabled_global else ""
                    tag_obj_name: Optional[str] = None
                    tag_anchor_lu = pl.get("tag_anchor_lu")
                    p_rec: Dict[str, Any] = {
                        "panel_id": pid,
                        "kind": p_kind,
                        "source_id": sid,
                        "object_name": obj_name,
                        "graph_name": g_name,
                        "graph_pe_folder": g_fld,
                        "slot_mm": list(pl["slot_mm"]),
                        "slot_lu": list(pl["slot_lu"]),
                        "object_mm": list(pl["object_mm"]),
                        "object_lu": obj_lu,
                        "intrinsic_size": list(intrinsic_sizes[pid]) if pid in intrinsic_sizes else None,
                        "fit_mode": pl.get("fit_mode", "contain"),
                        "align": pl.get("align", "center"),
                        "distortion_ratio": pl.get("distortion_ratio", 1.0),
                        "tag": tag_text,
                        "tag_object_name": None,
                        "tag_anchor_lu": list(tag_anchor_lu) if tag_anchor_lu else None,
                        "tag_bold": bool(tag_bold) if tag_text else None,
                    }
                    panel_receipts.append(p_rec)
                    if tag_text:
                        deferred_tags.append(
                            {
                                "panel_id": pid,
                                "tag_text": tag_text,
                                "tag_anchor_lu": tag_anchor_lu,
                                "obj_lu": obj_lu,
                                "receipt_ref": p_rec,
                            }
                        )

                # 3f-Pass 2: Create ALL panel tags strictly AFTER all panels & raise via MoveObject(MO_TOP).
                # Default backend is true editable native `GraphObject` text (`GROBJ_TN_TEXT`, `oc_type_id=2`)
                # so users can double-click edit `(a)/(b)` directly in Origin GUI; transient SVG shielding
                # is applied ONLY during COM `expGraph` when `ob._needs_com_text_shield()` is True and
                # unconditionally removed before `.opju` save. Legacy `"svg_vector"` remains opt-in only.
                tag_backend_req = str(pt_eff.get("backend") or "grobj_text").strip().lower()
                tag_svg_dir = oc_dir / "tag_svgs"
                tag_svg_dir.mkdir(parents=True, exist_ok=True)
                lay_com = op.po.Pages(actual_layout_name)
                native_tag_shield_items: List[Dict[str, Any]] = []

                for td_item in deferred_tags:
                    pid = td_item["panel_id"]
                    tag_text = td_item["tag_text"]
                    tag_anchor_lu = td_item["tag_anchor_lu"]
                    obj_lu = td_item["obj_lu"]
                    p_rec = td_item["receipt_ref"]

                    tag_obj_name = _sanitize_origin_short_name(f"Tag_{pid}", default="Tag", max_len=24)
                    if tag_obj_name.lower() in used_tag_names_ci or tag_obj_name.lower() in used_obj_names_ci:
                        raise ValueError(
                            f"ERR_COMPOSE_CONFIG: Duplicate LayoutPage tag object name '{tag_obj_name}' for panel '{pid}'."
                        )
                    used_tag_names_ci.add(tag_obj_name.lower())
                    svg_body, tag_w_lu, tag_h_lu = _build_svg_tag_markup(
                        tag_text,
                        font=tag_font,
                        bold=tag_bold,
                        size_pt=tag_size_pt,
                        color=tag_color_norm,
                    )

                    tx_lu = int(tag_anchor_lu[0]) if tag_anchor_lu else int(obj_lu[0])
                    ty_lu = int(tag_anchor_lu[1]) if tag_anchor_lu else int(obj_lu[1])
                    tx_lu = max(0, min(tx_lu, max(0, page_w_lu - tag_w_lu)))
                    ty_lu = max(0, min(ty_lu, max(0, page_h_lu - tag_h_lu)))

                    safe_meta_txt = tag_text.replace(";", ",")
                    safe_meta_font = tag_font.replace(";", ",")
                    meta_str = f"SCITAG;{safe_meta_txt};{safe_meta_font};{1 if tag_bold else 0};{tag_size_pt:.3f};{tag_color_norm}"

                    svg_inserted = False
                    if tag_backend_req == "svg_vector":
                        try:
                            svg_path = tag_svg_dir / f"{tag_obj_name}.svg"
                            svg_path.write_text(svg_body, encoding="utf-8")

                            oc.set_lt_str_safe(op, "__so_tsvg$", str(svg_path))
                            op.lt_exec(
                                f'win -a "{actual_layout_name}"; string __so_tso$ = ""; '
                                f'insertImg2g ipg:="{actual_layout_name}" fname:="%(__so_tsvg$)" type:=img xyp:=page oname:=__so_tso$;'
                            )
                            raw_svg_obj = oc.get_lt_str_safe(op, "__so_tso$").strip()
                            try:
                                op.lt_exec("del -vs __so_tsvg$; del -vs __so_tso$;")
                            except Exception:
                                pass
                            if raw_svg_obj:
                                oc.compose_layout_finalize_svg_tag(
                                    op,
                                    actual_layout_name,
                                    raw_svg_obj,
                                    tag_obj_name,
                                    meta_str,
                                    [tx_lu, ty_lu, tag_w_lu, tag_h_lu],
                                    oc_dir,
                                )
                                svg_inserted = True
                        except Exception:
                            svg_inserted = False

                    if not svg_inserted:
                        # Primary path: native editable `GraphObject` text (`GROBJ_TN_TEXT`, `oc_type_id=2`) + MO_TOP
                        safe_tag_lt = tag_text.replace('"', '""')
                        tag_payload_lt = f"\\b({safe_tag_lt})" if tag_bold else safe_tag_lt
                        font_clause = f"{tag_obj_name}.font = {tag_font_id}; " if tag_font_id > 0 else ""
                        op.lt_exec(
                            f'win -a "{actual_layout_name}"; '
                            f'label -s -n {tag_obj_name} "{tag_payload_lt}"; '
                            f"{font_clause}"
                            f"{tag_obj_name}.fsize = {tag_size_pt:.3f}; "
                            f"{tag_obj_name}.color = color({tag_r},{tag_g},{tag_b}); "
                            f"{tag_obj_name}.box = 0; "
                            f"{tag_obj_name}.background = 0; "
                            f"{tag_obj_name}.attach = 1; "
                            f"{tag_obj_name}.left = {tx_lu}; "
                            f"{tag_obj_name}.top = {ty_lu};"
                        )
                        try:
                            if lay_com is not None and hasattr(lay_com, "Layers"):
                                go_tag = lay_com.Layers(0).GraphObjects(tag_obj_name)
                                if go_tag is not None:
                                    tr_t = go_tag.Theme
                                    tr_t.SetIntValue(0, "Event")
                                    tr_t.SetStrValue(f"// {meta_str}", "Script")
                                    go_tag.Theme = tr_t
                        except Exception:
                            pass
                        try:
                            oc.compose_layout_bring_to_front(op, actual_layout_name, tag_obj_name, oc_dir)
                        except Exception:
                            pass
                        shield_rect_lu = [tx_lu, ty_lu, tag_w_lu, tag_h_lu]
                        try:
                            rx_lu, ry_lu, rw_lu, rh_lu = oc.compose_layout_get_obj_rect(
                                op, actual_layout_name, tag_obj_name, oc_dir
                            )
                            if rw_lu > 0 and rh_lu > 0:
                                tx_lu, ty_lu = int(rx_lu), int(ry_lu)
                                shield_rect_lu = [int(rx_lu), int(ry_lu), max(int(rw_lu), tag_w_lu), max(int(rh_lu), tag_h_lu)]
                        except Exception:
                            pass
                        native_tag_shield_items.append(
                            {
                                "tag_object_name": tag_obj_name,
                                "svg_body": svg_body,
                                "meta_str": meta_str,
                                "shield_rect_lu": shield_rect_lu,
                            }
                        )

                    p_rec["tag_object_name"] = tag_obj_name
                    p_rec["tag_anchor_lu"] = [tx_lu, ty_lu]
                    p_rec["tag_backend"] = "svg_vector" if svg_inserted else "grobj_text"
                    p_rec["tag_metadata"] = meta_str

                # 3g. Export Publication Figures from LayoutPage.
                # On Windows COM with live-linked `opju_graph` panels, default `layout_backend='auto'`
                # uses EMF-Free Direct GraphPage Compositing for raster TIFF/PNG (1:1 WYSIWYG, zero
                # LayoutPage EMF swatch-hatching / XB-shift / legend-drift) while preserving the 100%
                # native live-linked `ComposeFig` `.opju` and native vector PDF export when requested.
                lay_adapter = _ComposeLayoutPageAdapter(actual_layout_name, lay_com)
                target_w_mm = float(exp_spec.get("target_width_mm") or final_plan["canvas_mm"]["width_mm"])
                target_w_in = target_w_mm / 25.4
                image_panel_paths_by_obj: Dict[str, Path] = {}
                for pr_i in panel_receipts:
                    if pr_i.get("kind") == "image":
                        p_src_cfg = panel_by_id.get(str(pr_i.get("panel_id") or ""))
                        if p_src_cfg and p_src_cfg.get("source_image"):
                            image_panel_paths_by_obj[str(pr_i["object_name"])] = Path(str(p_src_cfg["source_image"])).resolve()

                obj_by_pid_ci = {
                    str(pr_m.get("panel_id") or "").strip().casefold(): str(pr_m.get("object_name") or "")
                    for pr_m in panel_receipts
                }
                margin_pairs_raw = list(final_plan.get("margin_overlap_pairs") or [])
                all_pairs_raw = list(final_plan.get("overlap_pairs") or [])
                margin_pair_keys = {
                    (min(str(p[0]).casefold(), str(p[1]).casefold()), max(str(p[0]).casefold(), str(p[1]).casefold()))
                    for p in margin_pairs_raw
                    if isinstance(p, (list, tuple)) and len(p) == 2
                }
                real_overlap_pairs = [
                    p
                    for p in all_pairs_raw
                    if isinstance(p, (list, tuple))
                    and len(p) == 2
                    and (min(str(p[0]).casefold(), str(p[1]).casefold()), max(str(p[0]).casefold(), str(p[1]).casefold()))
                    not in margin_pair_keys
                ]
                allowed_margin_obj_pairs = [
                    [obj_by_pid_ci.get(str(p[0]).casefold(), str(p[0])), obj_by_pid_ci.get(str(p[1]).casefold(), str(p[1]))]
                    for p in margin_pairs_raw
                    if isinstance(p, (list, tuple)) and len(p) == 2
                ]

                exp_figs: Dict[str, str] = {}
                be_res = _evaluate_and_run_compose_emf_free_backend(
                    op,
                    actual_layout_name,
                    out_p,
                    file_stem,
                    oc_dir,
                    layout_backend_req=layout_backend_req,
                    prefer_emf_free_on_auto=(bool(imported_graph_records) and ob._needs_com_text_shield()),
                    has_raster_request=bool(export_tif or export_png),
                    has_real_overlap=bool(real_overlap_pairs),
                    target_w_mm=target_w_mm,
                    tif_dpi=tif_dpi,
                    margin_mode=margin_mode,
                    trim_pad_px=exp_spec.get("trim_pad_px"),
                    export_tif=export_tif,
                    tif_compression=tif_compression,
                    export_png=export_png,
                    make_qa_preview=make_qa_preview,
                    qa_jpeg_quality=82,
                    image_panel_paths=image_panel_paths_by_obj,
                    tag_font_default=tag_font,
                    tag_bold_default=tag_bold,
                    allowed_margin_pairs=allowed_margin_obj_pairs,
                )
                if be_res.get("error_detail") is not None:
                    raise RuntimeError(
                        f"ERR_COMPOSE_EXPORT: layout_backend='emf_free_direct' unavailable ({be_res['error_detail']})."
                    )
                layout_backend_used = str(be_res["backend_used"])
                layout_backend_reason = str(be_res["backend_reason"])
                need_native_raster = bool((export_tif or export_png) and (not be_res["supported"]))
                if be_res["supported"]:
                    exp_figs.update(be_res.get("figures") or {})

                if need_native_raster or export_pdf:
                    with _shield_layout_native_tags_for_com_export(
                        op,
                        actual_layout_name,
                        lay_com,
                        native_tag_shield_items,
                        tag_svg_dir,
                        oc_dir,
                    ):
                        nat_figs = ob.export_origin_publication_figures(
                            op,
                            lay_adapter,
                            out_p,
                            file_stem,
                            width_in=target_w_in,
                            make_qa_preview=(make_qa_preview and "qa_preview_jpg" not in exp_figs),
                            export_pdf=export_pdf,
                            tif_dpi=tif_dpi,
                            margin_mode=margin_mode,
                            trim_pad_px=exp_spec.get("trim_pad_px"),
                            export_tif=(export_tif and need_native_raster),
                            tif_compression=tif_compression,
                            export_png=(export_png and need_native_raster),
                            prepare_page="preserve",
                            activate_cmd=f'pe_cd /; win -a "{actual_layout_name}";',
                            qa_jpeg_quality=82,
                            linked_graphs=[
                                (str(r.get("pe_folder") or "/"), str(r["graph_name"]))
                                for r in imported_graph_records
                            ],
                        )
                    exp_figs.update(nat_figs)
                    if layout_backend_used == "emf_free_direct" and export_pdf:
                        layout_backend_used = "emf_free_direct+native_pdf"
                figures_out.update(exp_figs)
                for fk in ("tif", "png", "pdf"):
                    if exp_figs.get(fk):
                        all_exported_files.append(exp_figs[fk])

                overlap_pairs_eff = list(final_plan.get("overlap_pairs") or [])

                # 3h. Save composed project & perform closed-loop readonly reopen verification!
                if build_opju_flag:
                    saved_opju = ob.save_working_project(
                        op,
                        out_opju_path,
                        forbidden_paths=all_protected_sources,
                    )

                if verify_reopen and saved_opju:
                    pio.reopen_project_readonly(op, saved_opju, open_fn=ob.open_working_project)
                    oc.ensure_compose_oc_loaded(op, oc_dir)
                    reopen_bfs = ob.list_project_pages_bfs(op, oc_dir)
                    reopen_folder_by_graph = {
                        str(r["name"]).lower(): str(r["pe_folder"])
                        for r in reopen_bfs
                        if int(r["oc_type"]) == 3
                    }
                    reopen_lay_entry = next(
                        (
                            r
                            for r in reopen_bfs
                            if int(r["oc_type"]) == 11 and str(r["name"]).lower() == actual_layout_name.lower()
                        ),
                        None,
                    )
                    if reopen_lay_entry is None:
                        raise RuntimeError(
                            f"ERR_COMPOSE_REOPEN: Primary LayoutPage '{actual_layout_name}' missing after readonly reopen."
                        )
                    layout_snap = ob.dump_layout_page_state(
                        op,
                        actual_layout_name,
                        oc_dir,
                        pe_folder=str(reopen_lay_entry.get("pe_folder") or "/"),
                        overlap_pairs=overlap_pairs_eff,
                    )
                    graph_snaps.extend(
                        pio.capture_compose_graphs_snapshot(
                            op,
                            imported_graph_records,
                            folder_by_graph=reopen_folder_by_graph,
                            snapshot_graph_fn=ob.snapshot_graph_bindings,
                            strict_missing=True,
                        )
                    )
                    reopen_verified = True
                else:
                    layout_snap = ob.dump_layout_page_state(
                        op,
                        actual_layout_name,
                        oc_dir,
                        pe_folder="/",
                        overlap_pairs=overlap_pairs_eff,
                    )
                    graph_snaps.extend(
                        pio.capture_compose_graphs_snapshot(
                            op,
                            imported_graph_records,
                            snapshot_graph_fn=ob.snapshot_graph_bindings,
                            strict_missing=False,
                        )
                    )

                caps_final = oc.get_session_capabilities()
                compat_warns = list(oc.get_session_compat_warnings())
                session_diags = list(oc.get_session_diagnostics())
                export_receipts = oc.get_session_export_receipts()

        except Exception as exc:
            err_c = _extract_error_code(exc, "ERR_COMPOSE_IMPORT")
            caps_err = {
                **oc.get_session_capabilities().to_dict(),
                "warnings": oc.get_session_compat_warnings(),
                "diagnostics": oc.get_session_diagnostics(),
                "uff_hygiene_guard": oc.get_last_uff_guard_report(),
            }
            return _fail(err_c, str(exc), caps_dict=caps_err)

        for _pw in oc.get_session_compat_warnings():
            if _pw not in compat_warns:
                compat_warns.append(_pw)
        for _pd in oc.get_session_diagnostics():
            if _pd not in session_diags:
                session_diags.append(_pd)
        uff_guard_rep = oc.get_last_uff_guard_report()

        # --- 4. Post-Session Source Immutability Verification (SHA-256 on ALL external .opju AND source_image) ---
        source_receipts.extend(image_source_records)
        source_hashes_unchanged = True
        for sr in source_receipts:
            if sr["kind"] not in ("opju_graph", "image"):
                sr["sha256_after"] = sr["sha256_before"]
                continue
            sp = Path(sr["path"])
            try:
                sha_now = tc.sha256_file(sp)
            except OSError:
                sha_now = ""
            sr["sha256_after"] = sha_now
            if sha_now != sr["sha256_before"]:
                source_hashes_unchanged = False
                err_mut = {
                    "level": "error",
                    "code": "ERR_COMPOSE_SOURCE_MUTATED",
                    "detail": (
                        f"ERR_COMPOSE_SOURCE_MUTATED: Protected source '{sp}' ({sr['kind']}) hash changed "
                        f"({sr['sha256_before'][:12]} -> {sha_now[:12]})."
                    ),
                }
                blocking_errors.append(err_mut)
                findings.append(err_mut)

        # Build backward-compatible v1 `opju_snapshot` + `compose_receipt`
        prim_layout_entry = {
            "name": str((layout_snap or {}).get("name") or actual_layout_name),
            "pe_folder": str((layout_snap or {}).get("pe_folder") or "/"),
        }
        opju_snapshot = _build_opju_snapshot(
            capture=("reopen_readonly" if reopen_verified else "in_session"),
            project_path=saved_opju,
            reopen_verified=(True if reopen_verified else (False if verify_reopen else None)),
            primary_graph=None,
            graph_entries=graph_snaps,
            exports=export_receipts,
            primary_layout=prim_layout_entry,
            layouts=([layout_snap] if layout_snap is not None else []),
        )
        compose_receipt = {
            "schema_version": 1,
            "layout_name": prim_layout_entry["name"],
            "align_mode": str(final_plan.get("align_mode") or "slot_outer"),
            "layout_backend_used": layout_backend_used,
            "layout_backend_reason": layout_backend_reason,
            "canvas_mm": dict(final_plan["canvas_mm"]),
            "canvas_lu": dict(final_plan["canvas_lu"]),
            "journal_spec": cfg.get("journal_spec"),
            "overlap_pairs": list(final_plan.get("overlap_pairs") or []),
            "margin_overlap_pairs": list(final_plan.get("margin_overlap_pairs") or []),
            "sources": source_receipts,
            "panels": panel_receipts,
            "reopen_verified": bool(reopen_verified),
            "source_hashes_unchanged": bool(source_hashes_unchanged),
        }

        caps_payload = {
            **(caps_final.to_dict() if caps_final is not None else oc.get_session_capabilities().to_dict()),
            "warnings": compat_warns,
            "diagnostics": session_diags,
            "uff_hygiene_guard": uff_guard_rep,
        }

        if blocking_errors:
            first_code = str(blocking_errors[0].get("code") or "ERR_COMPOSE_SOURCE_MUTATED")
            return {
                "status": "error",
                "error_code": first_code,
                "session_entered": bool(session_state["entered"]),
                "mode": "compose_figure",
                "title": title,
                "opju": saved_opju,
                "figures": figures_out,
                "primary_figures": dict(figures_out),
                "all_exported_files": list(all_exported_files),
                "opju_snapshot": opju_snapshot,
                "compose_receipt": compose_receipt,
                "origin_compat": caps_payload,
                "reopen_verified": bool(reopen_verified),
                "blocking_errors": list(blocking_errors),
                "warnings": list(warnings_out),
                "findings": list(findings),
            }

        return {
            "status": "ok",
            "error_code": None,
            "session_entered": bool(session_state["entered"]),
            "mode": "compose_figure",
            "title": title,
            "opju": saved_opju,
            "figures": figures_out,
            "primary_figures": dict(figures_out),
            "all_exported_files": list(all_exported_files),
            "opju_snapshot": opju_snapshot,
            "compose_receipt": compose_receipt,
            "origin_compat": caps_payload,
            "reopen_verified": bool(reopen_verified),
            "blocking_errors": [],
            "warnings": list(warnings_out),
            "findings": list(findings),
        }


@contextlib.contextmanager
def _pin_verified_directory_chain(
    target_dir: Path,
    *,
    label: str,
    anchor_dir: Optional[Path] = None,
) -> Iterator[Tuple[Path, Optional[int]]]:
    """
    Create missing segments of `target_dir` safely and pin every directory from `anchor_dir`
    down to `target_dir` at the OS level so no external process can delete, rename, or swap any
    pinned segment to a symlink/junction during staging, commit, or temp-file cleanup.
    Yields `(pinned_dir_path, posix_dir_fd)` (`posix_dir_fd` is `None` on Windows).
    """
    abs_dir = pio.assert_no_symlink_lineage(target_dir, label=label)
    anchor_norm = (
        os.path.normcase(str(pio.assert_no_symlink_lineage(anchor_dir, label=label)))
        if anchor_dir is not None
        else os.path.normcase(str(abs_dir))
    )
    if os.name != "nt":
        # POSIX: step segment-by-segment using dir_fd + O_NOFOLLOW + O_DIRECTORY and yield leaf dir_fd.
        o_dir = getattr(os, "O_DIRECTORY", 0)
        o_nof = getattr(os, "O_NOFOLLOW", 0)
        parts = abs_dir.parts
        cur_p = Path(parts[0])
        dir_fd = os.open(str(cur_p), os.O_RDONLY | o_dir)
        fds: List[int] = [dir_fd]
        try:
            for seg_name in parts[1:]:
                cur_p = cur_p / seg_name
                if pio.is_symlink_or_junction(cur_p):
                    raise ValueError(f"ERR_TARGET_SYMLINK_FORBIDDEN: Symlink or junction in {label} is forbidden: {cur_p}")
                try:
                    os.mkdir(seg_name, dir_fd=dir_fd)
                except FileExistsError:
                    pass
                try:
                    next_fd = os.open(seg_name, os.O_RDONLY | o_dir | o_nof, dir_fd=dir_fd)
                except OSError as exc:
                    raise ValueError(
                        f"ERR_TARGET_SYMLINK_FORBIDDEN: Symlink or invalid directory in {label}: {cur_p}"
                    ) from exc
                fds.append(next_fd)
                dir_fd = next_fd
            yield abs_dir, dir_fd
        finally:
            for fd_i in reversed(fds):
                try:
                    os.close(fd_i)
                except OSError:
                    pass
        return

    import ctypes
    from ctypes import wintypes

    k32, _BY_HANDLE_FILE_INFORMATION = _get_win32_kernel32_and_info_cls()
    FILE_LIST_DIRECTORY = 0x0001
    FILE_READ_ATTRIBUTES = 0x0080
    FILE_SHARE_READ = 0x00000001
    FILE_SHARE_WRITE = 0x00000002
    FILE_SHARE_DELETE = 0x00000004
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    def _get_final_path(handle: Any) -> str:
        buf_len = 512
        for _ in range(4):
            buf = ctypes.create_unicode_buffer(buf_len)
            n = int(k32.GetFinalPathNameByHandleW(handle, buf, buf_len, 0))
            if n == 0:
                raise OSError(ctypes.get_last_error(), f"GetFinalPathNameByHandleW failed for {label}")
            if n < buf_len:
                return buf.value[:n]
            buf_len = n + 16
        raise OSError(f"GetFinalPathNameByHandleW exceeded buffer for {label}")

    chain: List[Path] = []
    cur = abs_dir
    while True:
        chain.append(cur)
        par = cur.parent
        if par == cur:
            break
        cur = par
    chain.reverse()

    handles: List[Any] = []
    prev_final: Optional[str] = None
    reached_anchor = False
    try:
        for idx, seg in enumerate(chain):
            seg_norm = os.path.normcase(str(seg))
            if seg_norm == anchor_norm:
                reached_anchor = True
            if idx == 0:
                # Drive/UNC root: record canonical final path if possible, no rename possible on drive root.
                continue
            if pio.is_symlink_or_junction(seg):
                raise ValueError(f"ERR_TARGET_SYMLINK_FORBIDDEN: Symlink or junction in {label} is forbidden: {seg}")
            if not seg.exists():
                try:
                    os.mkdir(str(seg))
                except FileExistsError:
                    pass
            # Strictly omit FILE_SHARE_DELETE on anchor_dir and all derived subdirectories so NTFS blocks
            # any concurrent rename/delete/junction-swap for the entire lifetime of the handle.
            strict_pin = reached_anchor or (idx == len(chain) - 1)
            access = (FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES) if strict_pin else FILE_READ_ATTRIBUTES
            share_no_del = FILE_SHARE_READ | FILE_SHARE_WRITE
            h = k32.CreateFileW(
                str(seg),
                access,
                share_no_del,
                None,
                OPEN_EXISTING,
                FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            if h == INVALID_HANDLE_VALUE and not strict_pin:
                err_open = ctypes.get_last_error()
                if err_open in (5, 32):  # ACCESS_DENIED / SHARING_VIOLATION on OS ancestor above anchor_dir
                    h = k32.CreateFileW(
                        str(seg),
                        FILE_READ_ATTRIBUTES,
                        share_no_del | FILE_SHARE_DELETE,
                        None,
                        OPEN_EXISTING,
                        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
                        None,
                    )
            if h == INVALID_HANDLE_VALUE:
                err_c = ctypes.get_last_error()
                raise OSError(err_c, f"Failed to pin verified directory {seg} ({label})")
            handles.append(h)

            info = _BY_HANDLE_FILE_INFORMATION()
            if not k32.GetFileInformationByHandle(h, ctypes.byref(info)):
                raise OSError(ctypes.get_last_error(), f"GetFileInformationByHandle failed for {seg}")
            attrs = int(info.dwFileAttributes)
            if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) or not (attrs & FILE_ATTRIBUTE_DIRECTORY):
                raise ValueError(
                    f"ERR_TARGET_SYMLINK_FORBIDDEN: Directory {seg} ({label}) is a reparse point/junction or non-directory."
                )
            if pio.is_symlink_or_junction(seg):
                raise ValueError(f"ERR_TARGET_SYMLINK_FORBIDDEN: Symlink or junction in {label} is forbidden: {seg}")

            cur_final = _get_final_path(h).rstrip("\\")
            if prev_final is not None:
                cur_parent_final = os.path.dirname(cur_final).rstrip("\\")
                if os.path.normcase(cur_parent_final) != os.path.normcase(prev_final):
                    raise ValueError(
                        f"ERR_TARGET_SYMLINK_FORBIDDEN: Directory {seg} ({label}) resolved outside pinned parent "
                        f"({cur_parent_final!r} != {prev_final!r})."
                    )
            prev_final = cur_final

        yield abs_dir, None
    finally:
        for h in reversed(handles):
            try:
                k32.CloseHandle(h)
            except Exception:
                pass


_WIN32_K32_CACHE: Optional[Tuple[Any, Any]] = None


def _get_win32_kernel32_and_info_cls() -> Tuple[Any, Any]:
    """Initialize Win32 kernel32 directory/move prototypes once per process."""
    global _WIN32_K32_CACHE
    if _WIN32_K32_CACHE is not None:
        return _WIN32_K32_CACHE
    import ctypes
    from ctypes import wintypes

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)]
    k32.GetFileInformationByHandle.restype = wintypes.BOOL
    k32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.MoveFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    k32.MoveFileExW.restype = wintypes.BOOL
    _WIN32_K32_CACHE = (k32, _BY_HANDLE_FILE_INFORMATION)
    return _WIN32_K32_CACHE


def _atomic_move_no_overwrite(
    staged_src: Path,
    dst_path: Path,
    *,
    dir_fd: Optional[int] = None,
) -> None:
    """Atomically move `staged_src` to `dst_path`, failing with `FileExistsError` if `dst_path` already exists."""
    if os.name == "nt":
        import ctypes

        k32, _ = _get_win32_kernel32_and_info_cls()
        ok = bool(k32.MoveFileExW(str(staged_src), str(dst_path), 0))
        if not ok:
            err = ctypes.get_last_error()
            if err in (80, 183):  # ERROR_FILE_EXISTS / ERROR_ALREADY_EXISTS
                raise FileExistsError(
                    f"ERR_TARGET_EXISTS_PROTECTED: Destination already exists ({dst_path.name}); refusing overwrite."
                )
            raise OSError(err, f"MoveFileExW failed for {dst_path.name}")
        return
    if dir_fd is not None:
        os.link(staged_src.name, dst_path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        try:
            os.unlink(staged_src.name, dir_fd=dir_fd)
        except OSError as exc:
            oc.record_compat_warning(
                f"Committed {dst_path.name} atomically, but failed to unlink temp hardlink {staged_src.name}: {exc}"
            )
        return
    os.link(str(staged_src), str(dst_path))
    try:
        os.unlink(str(staged_src))
    except OSError as exc:
        oc.record_compat_warning(
            f"Committed {dst_path.name} atomically, but failed to unlink temp hardlink {staged_src.name}: {exc}"
        )


_UNSUPPORTED_FSYNC_ERRNOS = frozenset(
    e
    for e in (
        getattr(errno, "EINVAL", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
    )
    if e is not None
)


def _atomic_copy_verified_derived_file(
    src_file: Path,
    dst_file: Path,
    *,
    label: str,
    overwrite: bool = True,
    anchor_dir: Optional[Path] = None,
    return_sha256: bool = False,
) -> Any:
    """
    Pin the full verified directory chain (blocking concurrent junction swaps in kernel),
    stage bytes via `O_CREAT | O_EXCL` (never following symlinks) while computing pre-commit
    SHA-256 directly from the exact written byte stream, and commit atomically:
    - `overwrite=False`: OS-atomic no-overwrite move (`MoveFileExW(..., 0)` / `os.link`) raising `FileExistsError`.
    - `overwrite=True`: rejects leaf reparse point/symlink, then atomically `os.replace`s inside the pinned dir.
    Temp cleanup executes while the directory handles remain pinned.
    """
    import hashlib as _hashlib

    dst_checked = pio.assert_no_symlink_lineage(dst_file, label=label)
    eff_anchor = anchor_dir if anchor_dir is not None else dst_checked.parent
    h_pre = _hashlib.sha256()
    with _pin_verified_directory_chain(dst_checked.parent, label=label, anchor_dir=eff_anchor) as (
        pinned_dir,
        posix_fd,
    ):
        dst_final = pinned_dir / dst_checked.name
        if pio.is_symlink_or_junction(dst_final):
            raise ValueError(f"ERR_TARGET_SYMLINK_FORBIDDEN: Symlink or junction in {label} is forbidden: {dst_final}")
        staged_name = f".{dst_checked.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp{dst_checked.suffix}"
        staged_d = pinned_dir / staged_name
        staged_created = False
        try:
            open_flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            if posix_fd is not None:
                fd_out = os.open(staged_name, open_flags, 0o600, dir_fd=posix_fd)
            else:
                fd_out = os.open(str(staged_d), open_flags, 0o600)
            staged_created = True
            class _HashingWriter:
                __slots__ = ("_fh", "_h")

                def __init__(self, fh: Any, h_obj: Any) -> None:
                    self._fh = fh
                    self._h = h_obj

                def write(self, data: Any) -> int:
                    self._h.update(data)
                    return int(self._fh.write(data))

            with os.fdopen(fd_out, "wb") as f_out, open(src_file, "rb") as f_in:
                shutil.copyfileobj(f_in, _HashingWriter(f_out, h_pre), length=1024 * 1024)
                f_out.flush()
                try:
                    os.fsync(f_out.fileno())
                except OSError as fsync_exc:
                    if getattr(fsync_exc, "errno", None) not in _UNSUPPORTED_FSYNC_ERRNOS:
                        raise
            try:
                st_src = os.stat(src_file)
                if posix_fd is not None:
                    os.utime(staged_name, ns=(st_src.st_atime_ns, st_src.st_mtime_ns), dir_fd=posix_fd)
                else:
                    os.utime(staged_d, ns=(st_src.st_atime_ns, st_src.st_mtime_ns))
            except OSError:
                pass

            if pio.is_symlink_or_junction(dst_final):
                raise ValueError(
                    f"ERR_TARGET_SYMLINK_FORBIDDEN: Symlink or junction in {label} is forbidden: {dst_final}"
                )
            if overwrite:
                if posix_fd is not None:
                    os.replace(staged_name, dst_checked.name, src_dir_fd=posix_fd, dst_dir_fd=posix_fd)
                else:
                    os.replace(str(staged_d), str(dst_final))
            else:
                _atomic_move_no_overwrite(staged_d, dst_final, dir_fd=posix_fd)
            staged_created = False
            if posix_fd is not None:
                try:
                    os.fsync(posix_fd)
                except OSError as dir_fsync_exc:
                    if getattr(dir_fsync_exc, "errno", None) not in _UNSUPPORTED_FSYNC_ERRNOS:
                        raise
        finally:
            if staged_created:
                try:
                    if posix_fd is not None:
                        os.unlink(staged_name, dir_fd=posix_fd)
                    else:
                        os.unlink(str(staged_d))
                except OSError:
                    pass
    if return_sha256:
        return dst_checked, h_pre.hexdigest().lower()
    return dst_checked


def _copy_verified_source_to_work(
    src_path: Path,
    dst_path: Path,
    *,
    expected_sha256: Optional[str] = None,
    label: str = "source",
) -> str:
    """Single-pass symlink-checked copy + SHA-256 verification so the opened working copy matches the verified hash."""
    checked_src = pio.assert_no_symlink_lineage(src_path, label=label)
    in_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    out_flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    h = hashlib.sha256()
    fd_in = os.open(str(checked_src), in_flags)
    dst_created = False
    try:
        st = os.fstat(fd_in)
        if not stat.S_ISREG(st.st_mode):
            raise FileNotFoundError(f"{label} is not a regular file: {checked_src}")
        fd_out = os.open(str(dst_path), out_flags, 0o600)
        dst_created = True
        with os.fdopen(fd_in, "rb") as fin, os.fdopen(fd_out, "wb") as fout:
            fd_in = -1
            for chunk in iter(lambda: fin.read(262144), b""):
                h.update(chunk)
                fout.write(chunk)
    except Exception:
        if fd_in >= 0:
            try:
                os.close(fd_in)
            except OSError:
                pass
        if dst_created:
            try:
                dst_path.unlink()
            except OSError:
                pass
        raise
    actual_sha = h.hexdigest().lower()
    if expected_sha256 is not None and str(expected_sha256).strip():
        exp = str(expected_sha256).strip().lower()
        if not hmac.compare_digest(actual_sha, exp):
            try:
                dst_path.unlink()
            except OSError:
                pass
            raise ValueError(
                f"ERR_REVISION_TAMPERED: {label} working-copy hash mismatch ({actual_sha[:12]} != {exp[:12]})."
            )
    return actual_sha


def export_compose_opju(
    source_opju: str | Path,
    output_path: str | Path,
    *,
    layout_name: Optional[str] = None,
    dpi: int = 300,
    crop: str = "tight_in_page",
    trim_pad_px: Optional[int] = 24,
    target_width_mm: Optional[float] = None,
    tag_size_pt: Optional[float] = None,
    layout_backend: str = "auto",
    make_qa_preview: bool = False,
    overwrite: bool = False,
    expected_src_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Strictly read-only copy-first re-exporter for a live-linked OriginPro `compose_figure` `.opju`
    (e.g., after the user hand-tunes panel positions, legends, or annotations in Origin GUI).

    Never modifies `source_opju`; exports 24-bit RGB LZW `.tif` or `.png` using the EMF-free direct
    GraphPage compositor by default so hand-tuned layouts render 1:1 WYSIWYG.
    """
    src_p = Path(source_opju).resolve()
    if not src_p.is_file() or src_p.suffix.lower() not in (".opju", ".opj"):
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_SOURCE_NOT_FOUND",
            "detail": f"Source Origin project not found or unsupported extension: {src_p}",
        }
    try:
        out_p = pio.assert_no_symlink_lineage(output_path, label="output_path")
    except ValueError as exc:
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
            "detail": str(exc),
        }
    ext_l = out_p.suffix.lower()
    if ext_l not in (".tif", ".tiff", ".png"):
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_INVALID_ARGUMENT",
            "detail": f"Output path must end with .tif/.tiff or .png: {out_p}",
        }
    if out_p.exists() and not overwrite:
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_TARGET_EXISTS_PROTECTED",
            "detail": f"Target output already exists ({out_p.name}); pass --overwrite or choose a fresh path.",
        }
    try:
        if out_p.exists() and overwrite:
            pio.assert_no_symlink_lineage(out_p.parent / "_backups", label="backup_dir")
        if make_qa_preview:
            pio.assert_no_symlink_lineage(
                out_p.parent / "_qa_previews" / f"{out_p.stem}_preview.jpg",
                label="qa_preview_jpg",
            )
    except ValueError as exc:
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
            "detail": str(exc),
        }
    lb_norm = str(layout_backend or "auto").strip().lower()
    if lb_norm not in ("auto", "emf_free_direct", "native_expgraph"):
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_INVALID_ARGUMENT",
            "detail": f"Unsupported layout_backend {layout_backend!r}; expected 'auto'|'emf_free_direct'|'native_expgraph'.",
        }
    crop_norm = str(crop or "tight_in_page").strip().lower().replace("-", "_")
    margin_mode = 2 if crop_norm == "page" else (1 if crop_norm == "tight" else 3)
    dpi_eff = max(72, int(dpi or 300))
    s_state: Dict[str, bool] = {"entered": False}
    tmp_dir = Path(tempfile.mkdtemp(prefix="sciorigin_exp_compose_"))
    try:
        work_opju = tmp_dir / f"ro_{src_p.name}"
        try:
            src_sha_before = _copy_verified_source_to_work(
                src_p, work_opju, expected_sha256=expected_src_sha256, label="source_opju"
            )
        except ValueError as exc:
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": _extract_error_code(exc, "ERR_REVISION_TAMPERED"),
                "detail": str(exc),
            }
        oc_dir = tmp_dir / "oc"
        oc_dir.mkdir(parents=True, exist_ok=True)
        out_stage = tmp_dir / "out"
        out_stage.mkdir(parents=True, exist_ok=True)
        is_tif = ext_l in (".tif", ".tiff")
        stem = out_p.stem

        with _tracked_origin_session(s_state) as op:
            ob.open_working_project(op, work_opju, readonly=True)
            oc.ensure_compose_oc_loaded(op, oc_dir)
            avail_layouts = ob.list_layout_pages_in_project(op, oc_dir)
            if not avail_layouts:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_LAYOUT_NOT_FOUND",
                    "detail": f"No LayoutPage found in {src_p.name}.",
                }
            if layout_name and str(layout_name).strip():
                req_ln = str(layout_name).strip()
                hit_ln = next((n for n in avail_layouts if n.casefold() == req_ln.casefold()), None)
                if hit_ln is None:
                    return {
                        "status": "error",
                        "execution_mode": "origin_native",
                        "error_code": "ERR_LAYOUT_NOT_FOUND",
                        "detail": f"LayoutPage {req_ln!r} not found in {src_p.name}; available: {avail_layouts}",
                    }
                lay_nm = hit_ln
            else:
                lay_nm = avail_layouts[0]

            snap = ob.dump_layout_page_state(op, lay_nm, oc_dir)
            eff_w_mm = float(target_width_mm) if (target_width_mm and float(target_width_mm) > 0.0) else (
                float(snap.get("width_lu") or 7205) / 1000.0 * 25.4
            )
            be_re = _evaluate_and_run_compose_emf_free_backend(
                op,
                lay_nm,
                out_stage,
                stem,
                oc_dir,
                layout_backend_req=lb_norm,
                prefer_emf_free_on_auto=True,
                has_raster_request=True,
                has_real_overlap=False,
                target_w_mm=eff_w_mm,
                tif_dpi=dpi_eff,
                margin_mode=margin_mode,
                trim_pad_px=(None if margin_mode == 2 else trim_pad_px),
                export_tif=is_tif,
                tif_compression="lzw",
                export_png=(not is_tif),
                make_qa_preview=bool(make_qa_preview),
                tag_size_pt_override=tag_size_pt,
                record_receipt=False,
            )
            if be_re.get("error_detail") is not None:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_COMPOSE_EXPORT",
                    "detail": f"EMF-free export unsupported for {src_p.name}: {be_re['error_detail']}",
                }
            backend_used = str(be_re["backend_used"])
            backend_reason = str(be_re["backend_reason"])
            figs_out: Dict[str, str] = dict(be_re.get("figures") or {}) if be_re["supported"] else {}
            size_px: Optional[List[int]] = be_re.get("size_px") if be_re["supported"] else None

            if not figs_out:
                bfs = ob.list_project_pages_bfs(op, oc_dir)
                linked = [
                    (str(r.get("pe_folder") or "/"), str(r["name"]))
                    for r in bfs
                    if int(r.get("oc_type") or 0) == 3
                ]
                op.lt_exec(f'pe_cd /; win -a "{lay_nm}";')
                lay_com = op.po.Pages(lay_nm)
                lay_adapter = _ComposeLayoutPageAdapter(lay_nm, lay_com)
                tag_items: List[Dict[str, Any]] = []
                for tob in snap.get("objects") or []:
                    if tob.get("kind") == "tag":
                        t_txt = str(tob.get("text") or "").strip()
                        rl = list(tob.get("rect_lu") or [0, 0, 120, 120])
                        t_pt = float(tag_size_pt) if tag_size_pt is not None else float(tob.get("size_pt") or 10.0)
                        svg_b, tw, th = _build_svg_tag_markup(
                            t_txt,
                            font=str(tob.get("font") or "Times New Roman"),
                            bold=(bool(tob.get("bold")) if tob.get("bold") is not None else True),
                            size_pt=t_pt,
                            color=str(tob.get("color") or "#000000"),
                        )
                        tag_items.append(
                            {
                                "tag_object_name": str(tob["name"]),
                                "svg_body": svg_b,
                                "meta_str": f"tag:{t_txt}",
                                "shield_rect_lu": [int(rl[0]), int(rl[1]), int(tw), int(th)],
                            }
                        )
                with _shield_layout_native_tags_for_com_export(
                    op, lay_nm, lay_com, tag_items, oc_dir / "tag_svgs", oc_dir
                ):
                    figs_out = ob.export_origin_publication_figures(
                        op,
                        lay_adapter,
                        out_stage,
                        stem,
                        width_in=eff_w_mm / 25.4,
                        tif_dpi=dpi_eff,
                        margin_mode=margin_mode,
                        trim_pad_px=(None if margin_mode == 2 else trim_pad_px),
                        export_tif=is_tif,
                        tif_compression="lzw",
                        export_png=(not is_tif),
                        export_pdf=False,
                        make_qa_preview=bool(make_qa_preview),
                        prepare_page="preserve",
                        activate_cmd=f'pe_cd /; win -a "{lay_nm}";',
                        linked_graphs=linked,
                    )
                backend_used = "native_expgraph"

        produced = Path(str(figs_out.get("tif" if is_tif else "png") or ""))
        if not produced.is_file():
            return {
                "status": "error",
                "execution_mode": "origin_native",
                "error_code": "ERR_COMPOSE_EXPORT",
                "detail": f"Export did not produce expected image file from {src_p.name}.",
            }
        backup_img: Optional[str] = None
        qa_dst: Optional[str] = None
        qa_src_p: Optional[Path] = None
        if make_qa_preview and figs_out.get("qa_preview_jpg"):
            cand_qa = Path(figs_out["qa_preview_jpg"])
            if cand_qa.is_file():
                qa_src_p = cand_qa
        try:
            pio.assert_no_symlink_lineage(out_p, label="output_path")
        except ValueError as exc:
            return {
                "status": "error",
                "execution_mode": "origin_native",
                "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
                "detail": str(exc),
                "uff_hygiene_guard": oc.get_last_uff_guard_report(),
            }
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with pio.delivery_dir_lock(out_p.parent):
            try:
                pio.assert_no_symlink_lineage(out_p, label="output_path")
                if qa_src_p is not None:
                    qa_target = out_p.parent / "_qa_previews" / f"{out_p.stem}_preview.jpg"
                    pio.assert_no_symlink_lineage(qa_target, label="qa_preview_jpg")
                if out_p.exists() and not overwrite:
                    return {
                        "status": "error",
                        "execution_mode": "origin_native",
                        "error_code": "ERR_TARGET_EXISTS_PROTECTED",
                        "detail": f"Target output appeared concurrently ({out_p.name}); pass --overwrite or choose a fresh path.",
                        "uff_hygiene_guard": oc.get_last_uff_guard_report(),
                    }
                if out_p.exists() and overwrite:
                    b_dst_i = (
                        out_p.parent
                        / "_backups"
                        / f"export_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
                        / out_p.name
                    )
                    backup_img = str(
                        _atomic_copy_verified_derived_file(
                            out_p, b_dst_i, label="backup_output", overwrite=False, anchor_dir=out_p.parent
                        )
                    )
                if size_px is None:
                    try:
                        from PIL import Image as _PILImCheck

                        with _PILImCheck.open(produced) as im_c:
                            size_px = [int(im_c.width), int(im_c.height)]
                    except Exception:
                        size_px = None
                _, out_sha256 = _atomic_copy_verified_derived_file(
                    produced, out_p, label="output_path", overwrite=overwrite, anchor_dir=out_p.parent, return_sha256=True
                )
                if qa_src_p is not None:
                    qa_target = out_p.parent / "_qa_previews" / f"{out_p.stem}_preview.jpg"
                    qa_dst = str(
                        _atomic_copy_verified_derived_file(
                            qa_src_p, qa_target, label="qa_preview_jpg", overwrite=True, anchor_dir=out_p.parent
                        )
                    )
            except FileExistsError as exc:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_TARGET_EXISTS_PROTECTED",
                    "detail": str(exc),
                    "uff_hygiene_guard": oc.get_last_uff_guard_report(),
                }
            except ValueError as exc:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
                    "detail": str(exc),
                    "uff_hygiene_guard": oc.get_last_uff_guard_report(),
                }

        src_sha_after = tc.sha256_file(src_p)
        return {
            "status": "success",
            "execution_mode": "origin_native",
            "layout_name": lay_nm,
            "layout_backend_used": backend_used,
            "layout_backend_reason": backend_reason,
            "source_opju": str(src_p),
            "source_unchanged": bool(src_sha_after == src_sha_before),
            "output": str(out_p),
            "output_sha256": out_sha256,
            "backup_output": backup_img,
            "dpi": dpi_eff,
            "crop": crop_norm,
            "size_px": size_px,
            "qa_preview_jpg": qa_dst,
            "session_entered": bool(s_state["entered"]),
            "uff_hygiene_guard": oc.get_last_uff_guard_report(),
        }
    except Exception as exc:
        return {
            "status": "error",
            "execution_mode": "origin_native" if s_state["entered"] else "error",
            "error_code": _extract_error_code(exc, "ERR_COMPOSE_EXPORT"),
            "detail": str(exc),
            "session_entered": bool(s_state["entered"]),
            "uff_hygiene_guard": oc.get_last_uff_guard_report(),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def resolve_sync_layout_object_mapping(
    ref_objs: Sequence[Mapping[str, Any]],
    tgt_objs: Sequence[Mapping[str, Any]],
    *,
    kind: str = "panel",
    explicit_map: Optional[Mapping[str, str]] = None,
) -> Tuple[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]]:
    """
    Strict 1-to-1 bijection / injection resolver for `sync_compose_layout` (zero collision).

    Rules:
    - Duplicate case-insensitive object names on either side are rejected (`ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING`)
      unless resolved cleanly without collisions.
    - When `explicit_map` (`{target_name: ref_name}`) is supplied, every target & ref name must exist
      uniquely, no two targets may map to the same reference object, and `kind == 'panel'` must cover
      all target panels (`ERR_SYNC_LAYOUT_PANEL_MAP_INVALID` on violation).
    - In automatic mode (`explicit_map is None`):
      1) All target names exist uniquely in ref -> exact 1-to-1 `by_name`;
      2) Zero target names match ref AND counts match -> exact 1-to-1 `by_position`;
      3) Partial name overlap (e.g., ref `[Panel_A, Panel_B]` vs target `[Panel_B, Panel_C]`) or
         mismatched unmatched counts -> REFUSE with `ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING` (never fall back
         to positional indexing that would map two targets onto the same reference object!).
    """
    ref_list = [dict(o) for o in ref_objs]
    tgt_list = [dict(o) for o in tgt_objs]
    if not tgt_list:
        if explicit_map is not None:
            raise ValueError(
                f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Explicit {kind} mapping cannot be applied when target has 0 {kind}(s)."
            )
        return "empty", []

    ref_by_ci: Dict[str, Dict[str, Any]] = {}
    ref_dups: List[str] = []
    for o in ref_list:
        nm = str(o.get("name") or "")
        k = nm.casefold()
        if k in ref_by_ci:
            ref_dups.append(nm)
        else:
            ref_by_ci[k] = o

    tgt_by_ci: Dict[str, Dict[str, Any]] = {}
    tgt_dups: List[str] = []
    for o in tgt_list:
        nm = str(o.get("name") or "")
        k = nm.casefold()
        if k in tgt_by_ci:
            tgt_dups.append(nm)
        else:
            tgt_by_ci[k] = o

    if ref_dups or tgt_dups:
        raise ValueError(
            f"ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING: Duplicate {kind} name(s) prevent unambiguous 1:1 mapping "
            f"(ref_dups={ref_dups}, target_dups={tgt_dups})."
        )

    if explicit_map is not None:
        if not isinstance(explicit_map, Mapping) or not explicit_map:
            raise ValueError(
                f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Explicit {kind} mapping must be a non-empty target->reference dict."
            )
        norm_map: Dict[str, str] = {}
        for raw_t, raw_r in explicit_map.items():
            t_s = str(raw_t or "").strip()
            r_s = str(raw_r or "").strip()
            if not t_s or not r_s:
                raise ValueError(
                    f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Empty {kind} name in explicit mapping ({raw_t!r} -> {raw_r!r})."
                )
            t_ci = t_s.casefold()
            if t_ci in norm_map:
                raise ValueError(
                    f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Duplicate target {kind} key in explicit mapping: {t_s!r}."
                )
            if t_ci not in tgt_by_ci:
                raise ValueError(
                    f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Unknown target {kind} {t_s!r}; available: {[str(o['name']) for o in tgt_list]}."
                )
            r_ci = r_s.casefold()
            if r_ci not in ref_by_ci:
                raise ValueError(
                    f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Unknown reference {kind} {r_s!r}; available: {[str(o['name']) for o in ref_list]}."
                )
            norm_map[t_ci] = r_ci

        used_refs: Dict[str, str] = {}
        pairs_exp: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        for t_obj in tgt_list:
            t_nm = str(t_obj["name"])
            t_ci = t_nm.casefold()
            if t_ci not in norm_map:
                if kind == "panel":
                    raise ValueError(
                        f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Explicit panel mapping missing target panel {t_nm!r}."
                    )
                continue
            r_ci = norm_map[t_ci]
            if r_ci in used_refs:
                raise ValueError(
                    f"ERR_SYNC_LAYOUT_PANEL_MAP_INVALID: Collision — both {used_refs[r_ci]!r} and {t_nm!r} map to reference {kind} {ref_by_ci[r_ci]['name']!r}."
                )
            used_refs[r_ci] = t_nm
            pairs_exp.append((t_obj, ref_by_ci[r_ci]))
        return "explicit", pairs_exp

    matched_tgt = [t for t in tgt_list if str(t.get("name") or "").casefold() in ref_by_ci]
    if len(matched_tgt) == len(tgt_list):
        return "by_name", [(t, ref_by_ci[str(t["name"]).casefold()]) for t in tgt_list]

    if len(matched_tgt) == 0:
        if len(ref_list) != len(tgt_list):
            raise ValueError(
                f"ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING: Cannot map {len(tgt_list)} target {kind}(s) to "
                f"{len(ref_list)} reference {kind}(s) by position when counts differ."
            )
        return "by_position", list(zip(tgt_list, ref_list))

    # Partial name overlap -> refuse ambiguous fallback (prevents duplicate-target collision!)
    matched_ci = {str(t["name"]).casefold() for t in matched_tgt}
    unmatched_tgt = [str(t["name"]) for t in tgt_list if str(t["name"]).casefold() not in matched_ci]
    unmatched_ref = [str(r["name"]) for r in ref_list if str(r["name"]).casefold() not in matched_ci]
    raise ValueError(
        f"ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING: Partial {kind} name overlap detected "
        f"(matched={[str(t['name']) for t in matched_tgt]}, unmatched_target={unmatched_tgt}, "
        f"unmatched_ref={unmatched_ref}); refusing positional fallback to prevent panel collision. "
        f"Pass explicit --panel-map (e.g. JSON target->reference dict) to disambiguate."
    )


def sync_compose_layout(
    reference_opju: str | Path,
    target_opju: str | Path,
    *,
    output_opju: Optional[str | Path] = None,
    layout_name: Optional[str] = None,
    sync_tags: bool = True,
    tag_size_pt: Optional[float] = None,
    panel_map: Optional[Mapping[str, str]] = None,
    export_output: Optional[str | Path] = None,
    dpi: int = 300,
    crop: str = "tight_in_page",
    trim_pad_px: Optional[int] = 24,
    overwrite: bool = False,
    expected_ref_sha256: Optional[str] = None,
    expected_tgt_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Strict 1:1 copy-first layout synchronizer between two live-linked OriginPro `compose_figure` `.opju`s.

    Guarantees:
    - Enforces strict 1-to-1 bijection on panels and tags (`ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING` on partial overlap).
    - Never modifies `reference_opju`; verifies reference & target SHA-256 fingerprints inside `delivery_dir_lock`.
    - Distinguishes pre-commit errors (`opju_committed=False`) from post-commit export failures
      (`opju_committed=True`, `export_failed=True`, `ERR_SYNC_LAYOUT_EXPORT_FAILED`).
    """
    ref_p = Path(reference_opju).resolve()
    tgt_p = Path(target_opju).resolve()
    if not ref_p.is_file() or ref_p.suffix.lower() not in (".opju", ".opj"):
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_SOURCE_NOT_FOUND",
            "detail": f"Reference Origin project not found: {ref_p}",
            "opju_committed": False,
        }
    if not tgt_p.is_file() or tgt_p.suffix.lower() not in (".opju", ".opj"):
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_SOURCE_NOT_FOUND",
            "detail": f"Target Origin project not found: {tgt_p}",
            "opju_committed": False,
        }
    out_raw = Path(output_opju) if (output_opju and str(output_opju).strip()) else Path(target_opju)
    try:
        out_p = pio.assert_no_symlink_lineage(out_raw, label="output_opju")
    except ValueError as exc:
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
            "detail": str(exc),
            "opju_committed": False,
        }
    in_place = (
        os.path.normcase(str(out_p)) == os.path.normcase(str(tgt_p))
        or (out_p.exists() and os.path.samefile(out_p, tgt_p))
    )
    if out_p.exists() and not overwrite:
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_TARGET_EXISTS_PROTECTED",
            "detail": (
                f"Output .opju already exists ({out_p.name}); pass --overwrite (auto-backs up to _backups/) "
                "or specify a fresh -o <output.opju>."
            ),
            "opju_committed": False,
        }
    if (
        os.path.normcase(str(out_p)) == os.path.normcase(str(ref_p))
        or (out_p.exists() and os.path.samefile(out_p, ref_p))
    ):
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_COMPOSE_SOURCE_ALIAS",
            "detail": "Output .opju cannot overwrite reference_opju.",
            "opju_committed": False,
        }

    if out_p.exists() and overwrite:
        try:
            pio.assert_no_symlink_lineage(out_p.parent / "_backups", label="backup_dir")
        except ValueError as exc:
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
                "detail": str(exc),
                "opju_committed": False,
            }

    # When overwrite=False, never adopt a concurrently created file into out_sha_before!
    if not overwrite:
        out_sha_before: Optional[str] = None
    elif out_p.exists():
        if not out_p.is_file():
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": "ERR_TARGET_EXISTS_PROTECTED",
                "detail": f"Output path '{out_p.name}' exists and is not a regular file.",
                "opju_committed": False,
            }
        out_sha_before = tc.sha256_file(out_p)
    else:
        out_sha_before = None
    s_state: Dict[str, bool] = {"entered": False}
    opju_committed = False
    output_sha256: Optional[str] = None
    tif_committed = False
    export_sha256: Optional[str] = None
    tmp_dir = Path(tempfile.mkdtemp(prefix="sciorigin_sync_layout_"))
    try:
        work_ref = tmp_dir / f"ref_{ref_p.name}"
        work_tgt = tmp_dir / f"tgt_{tgt_p.name}"
        try:
            ref_sha_before = _copy_verified_source_to_work(
                ref_p, work_ref, expected_sha256=expected_ref_sha256, label="reference_opju"
            )
            tgt_sha_before = _copy_verified_source_to_work(
                tgt_p, work_tgt, expected_sha256=expected_tgt_sha256, label="target_opju"
            )
        except ValueError as exc:
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": _extract_error_code(exc, "ERR_REVISION_TAMPERED"),
                "detail": str(exc),
                "opju_committed": False,
            }
        oc_dir = tmp_dir / "oc"
        oc_dir.mkdir(parents=True, exist_ok=True)

        applied_panels: List[Dict[str, Any]] = []
        applied_tags: List[Dict[str, Any]] = []
        panel_mapping_mode = "unknown"
        tag_mapping_mode = "skipped"
        ref_lay_nm = ""
        tgt_lay_nm = ""

        with _tracked_origin_session(s_state) as op:
            # 1. Inspect reference LayoutPage read-only
            ob.open_working_project(op, work_ref, readonly=True)
            oc.ensure_compose_oc_loaded(op, oc_dir)
            ref_layouts = ob.list_layout_pages_in_project(op, oc_dir)
            if not ref_layouts:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_LAYOUT_NOT_FOUND",
                    "detail": f"No LayoutPage found in reference project {ref_p.name}.",
                    "opju_committed": False,
                }
            ref_lay_nm = (
                next((n for n in ref_layouts if n.casefold() == str(layout_name).strip().casefold()), None)
                if (layout_name and str(layout_name).strip())
                else ref_layouts[0]
            ) or ""
            if not ref_lay_nm:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_LAYOUT_NOT_FOUND",
                    "detail": f"LayoutPage {layout_name!r} not found in reference {ref_p.name}; available: {ref_layouts}",
                    "opju_committed": False,
                }
            ref_snap = ob.dump_layout_page_state(op, ref_lay_nm, oc_dir)
            ref_w_lu = int(ref_snap.get("width_lu") or 0)
            ref_h_lu = int(ref_snap.get("height_lu") or 0)
            ref_objs = list(ref_snap.get("objects") or [])
            ref_panels = sorted(
                [o for o in ref_objs if o.get("kind") in ("graph", "image")],
                key=lambda o: str(o.get("name") or "").casefold(),
            )
            ref_tags = sorted(
                [o for o in ref_objs if o.get("kind") == "tag"],
                key=lambda o: str(o.get("name") or "").casefold(),
            )
            op.new()

            # 2. Open target working copy, verify topology parity & strict 1-to-1 bijection
            ob.open_working_project(op, work_tgt, readonly=False)
            oc.ensure_compose_oc_loaded(op, oc_dir)
            tgt_layouts = ob.list_layout_pages_in_project(op, oc_dir)
            if not tgt_layouts:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_LAYOUT_NOT_FOUND",
                    "detail": f"No LayoutPage found in target project {tgt_p.name}.",
                    "opju_committed": False,
                }
            tgt_lay_nm = (
                next((n for n in tgt_layouts if n.casefold() == str(layout_name).strip().casefold()), None)
                if (layout_name and str(layout_name).strip())
                else tgt_layouts[0]
            ) or ""
            if not tgt_lay_nm:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_LAYOUT_NOT_FOUND",
                    "detail": f"LayoutPage {layout_name!r} not found in target {tgt_p.name}; available: {tgt_layouts}",
                    "opju_committed": False,
                }
            tgt_snap = ob.dump_layout_page_state(op, tgt_lay_nm, oc_dir)
            tgt_objs = list(tgt_snap.get("objects") or [])
            tgt_panels = sorted(
                [o for o in tgt_objs if o.get("kind") in ("graph", "image")],
                key=lambda o: str(o.get("name") or "").casefold(),
            )
            tgt_tags = sorted(
                [o for o in tgt_objs if o.get("kind") == "tag"],
                key=lambda o: str(o.get("name") or "").casefold(),
            )
            if len(ref_panels) != len(tgt_panels):
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_SYNC_LAYOUT_MISMATCH",
                    "detail": (
                        f"Panel count mismatch between reference '{ref_p.name}' ({len(ref_panels)} panels) "
                        f"and target '{tgt_p.name}' ({len(tgt_panels)} panels)."
                    ),
                    "opju_committed": False,
                }

            panel_mapping_mode, panel_pairs = resolve_sync_layout_object_mapping(
                ref_panels, tgt_panels, kind="panel", explicit_map=panel_map
            )
            tag_pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
            if sync_tags and (ref_tags or tgt_tags):
                if len(ref_tags) != len(tgt_tags):
                    raise ValueError(
                        "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING: Tag count mismatch between reference "
                        f"({len(ref_tags)} tags) and target ({len(tgt_tags)} tags) while sync_tags=True. "
                        "Pass --no-sync-tags to sync panels only."
                    )

                def _bind_panels_to_tags_strict(
                    panel_names: Sequence[str], tag_objs: Sequence[Mapping[str, Any]]
                ) -> Dict[str, str]:
                    tag_map_ci = {str(o["name"]).casefold(): str(o["name"]) for o in tag_objs}
                    if len(tag_map_ci) != len(tag_objs):
                        raise ValueError(
                            "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING: Duplicate tag names prevent unambiguous 1:1 panel-tag binding."
                        )
                    panel_to_tag: Dict[str, str] = {}
                    claimed_ci: set[str] = set()
                    unbound: List[str] = []
                    # Pass 1: exact `Tag_<stem>` bindings claim their tags first so shorter panels can never steal them.
                    for p_nm in panel_names:
                        p_stem = (p_nm[6:] if p_nm.casefold().startswith("panel_") else p_nm).casefold()
                        exact_k = f"tag_{p_stem}"
                        if exact_k in tag_map_ci and exact_k not in claimed_ci:
                            panel_to_tag[p_nm] = tag_map_ci[exact_k]
                            claimed_ci.add(exact_k)
                        else:
                            unbound.append(p_nm)
                    # Pass 2: Origin truncates object names at exactly 24 chars (`Panel_` len 6 vs `Tag_` len 4 -> delta 1..2).
                    trunc_cands: Dict[str, List[str]] = {}
                    tag_claimers: Dict[str, List[str]] = {}
                    for p_nm in unbound:
                        if not (p_nm.casefold().startswith("panel_") and len(p_nm) == 24):
                            continue
                        exact_k = f"tag_{p_nm[6:].casefold()}"
                        hits = [
                            k_ci
                            for k_ci in tag_map_ci
                            if k_ci not in claimed_ci
                            and k_ci.startswith(exact_k)
                            and 1 <= (len(k_ci) - len(exact_k)) <= 2
                        ]
                        if hits:
                            trunc_cands[p_nm] = hits
                            for hk in hits:
                                tag_claimers.setdefault(hk, []).append(p_nm)
                    for p_nm, hits in trunc_cands.items():
                        if len(hits) == 1 and len(tag_claimers.get(hits[0], [])) == 1:
                            hk = hits[0]
                            panel_to_tag[p_nm] = tag_map_ci[hk]
                            claimed_ci.add(hk)
                    return panel_to_tag

                tgt_p2t = _bind_panels_to_tags_strict([str(o["name"]) for o in tgt_panels], tgt_tags)
                ref_p2t = _bind_panels_to_tags_strict([str(o["name"]) for o in ref_panels], ref_tags)
                derived_tag_map: Optional[Dict[str, str]] = None
                if panel_map is not None or bool(tgt_p2t) or bool(ref_p2t):
                    cand_tag_map: Dict[str, str] = {}
                    for tp_o, rp_o in panel_pairs:
                        t_hit = tgt_p2t.get(str(tp_o["name"]))
                        r_hit = ref_p2t.get(str(rp_o["name"]))
                        if (t_hit is None) != (r_hit is None):
                            raise ValueError(
                                "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING: Panel mapping paired a tagged panel "
                                f"with an untagged panel ({tp_o['name']} -> {rp_o['name']}). Pass --no-sync-tags to sync panels only."
                            )
                        if t_hit is not None and r_hit is not None:
                            cand_tag_map[t_hit] = r_hit
                    if len(cand_tag_map) != len(tgt_tags):
                        raise ValueError(
                            "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING: Could not unambiguously bind all LayoutPage tags to "
                            f"their mapped panels ({len(cand_tag_map)}/{len(tgt_tags)} matched; truncated panel IDs or "
                            "custom tag names cannot safely fall back to independent positional matching). "
                            "Pass --no-sync-tags to sync panels only."
                        )
                    derived_tag_map = cand_tag_map
                elif panel_mapping_mode == "by_name":
                    ref_tag_ci_set = {str(o["name"]).casefold() for o in ref_tags}
                    tgt_tag_ci_set = {str(o["name"]).casefold() for o in tgt_tags}
                    if ref_tag_ci_set != tgt_tag_ci_set:
                        raise ValueError(
                            "ERR_SYNC_LAYOUT_AMBIGUOUS_MAPPING: Panels matched by name, but custom tag names differ "
                            "between reference and target; refusing independent positional tag sync. "
                            "Pass --no-sync-tags to sync panels only."
                        )

                tag_mapping_mode, tag_pairs = resolve_sync_layout_object_mapping(
                    ref_tags, tgt_tags, kind="tag", explicit_map=derived_tag_map
                )
                if panel_map is None and derived_tag_map is not None:
                    tag_mapping_mode = panel_mapping_mode

            op.lt_exec(
                f'pe_cd /; win -a "{tgt_lay_nm}"; '
                f"page.unit = 1; page.width = {ref_w_lu}; page.height = {ref_h_lu};"
            )
            for tp_obj, rp_obj in panel_pairs:
                t_nm = str(tp_obj["name"])
                rect_lu = [int(v) for v in rp_obj["rect_lu"]]
                oc.compose_layout_set_obj_rect(op, tgt_lay_nm, t_nm, rect_lu, oc_dir)
                applied_panels.append({"target": t_nm, "from": str(rp_obj["name"]), "rect_lu": rect_lu})

            for tt_obj, rt_obj in tag_pairs:
                t_nm = str(tt_obj["name"])
                rect_lu = [int(v) for v in rt_obj["rect_lu"]]
                eff_pt = (
                    float(tag_size_pt)
                    if tag_size_pt is not None
                    else (float(rt_obj["size_pt"]) if rt_obj.get("size_pt") else None)
                )
                if eff_pt is not None and eff_pt > 0.0 and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", t_nm):
                    try:
                        op.lt_exec(f'win -a "{tgt_lay_nm}"; {t_nm}.fsize = {eff_pt:.3f};')
                    except Exception:
                        pass
                oc.compose_layout_set_obj_rect(op, tgt_lay_nm, t_nm, rect_lu, oc_dir)
                applied_tags.append(
                    {"target": t_nm, "from": str(rt_obj["name"]), "rect_lu": rect_lu, "size_pt": eff_pt}
                )

            saved_tmp = tmp_dir / f"synced_{out_p.name}"
            ob.save_working_project(op, saved_tmp, forbidden_paths=[str(ref_p)])

        uff_guard_sync = oc.get_last_uff_guard_report()

        # Commit inside shared delivery directory lock with strict independent SHA-256 verification
        # of reference, target, AND output (catching save-as stale target, deleted output, and split hardlinks).
        try:
            pio.assert_no_symlink_lineage(out_p, label="output_opju")
        except ValueError as exc:
            return {
                "status": "error",
                "execution_mode": "origin_native",
                "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
                "detail": str(exc),
                "opju_committed": False,
                "uff_hygiene_guard": uff_guard_sync,
            }
        out_p.parent.mkdir(parents=True, exist_ok=True)
        backup_path: Optional[str] = None
        with pio.delivery_dir_lock(out_p.parent):
            try:
                pio.assert_no_symlink_lineage(out_p, label="output_opju")
            except ValueError as exc:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
                    "detail": str(exc),
                    "opju_committed": False,
                    "uff_hygiene_guard": uff_guard_sync,
                }
            if not ref_p.is_file() or tc.sha256_file(ref_p) != ref_sha_before:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_COMPOSE_SOURCE_MUTATED",
                    "detail": f"Reference project '{ref_p.name}' changed during sync; aborting commit.",
                    "opju_committed": False,
                    "uff_hygiene_guard": uff_guard_sync,
                }
            if not tgt_p.is_file() or tc.sha256_file(tgt_p) != tgt_sha_before:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_SYNC_LAYOUT_TARGET_MODIFIED",
                    "detail": (
                        f"Target project '{tgt_p.name}' changed on disk during sync; "
                        "refusing to commit against stale target state."
                    ),
                    "opju_committed": False,
                    "uff_hygiene_guard": uff_guard_sync,
                }
            if out_p.exists() and not overwrite:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_TARGET_EXISTS_PROTECTED",
                    "detail": (
                        f"Output '{out_p.name}' appeared concurrently during sync; "
                        "refusing to overwrite without --overwrite."
                    ),
                    "opju_committed": False,
                    "uff_hygiene_guard": uff_guard_sync,
                }
            if out_sha_before is not None:
                if not out_p.is_file() or tc.sha256_file(out_p) != out_sha_before:
                    return {
                        "status": "error",
                        "execution_mode": "origin_native",
                        "error_code": "ERR_SYNC_LAYOUT_TARGET_MODIFIED",
                        "detail": (
                            f"Output '{out_p.name}' changed or was removed concurrently during sync; "
                            "refusing to overwrite concurrent changes."
                        ),
                        "opju_committed": False,
                        "uff_hygiene_guard": uff_guard_sync,
                    }
            elif out_p.exists():
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_SYNC_LAYOUT_TARGET_MODIFIED",
                    "detail": f"Output '{out_p.name}' appeared concurrently during sync; refusing overwrite.",
                    "opju_committed": False,
                    "uff_hygiene_guard": uff_guard_sync,
                }

            try:
                if out_p.exists() and overwrite:
                    b_dst = (
                        out_p.parent
                        / "_backups"
                        / f"sync_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
                        / out_p.name
                    )
                    backup_path = str(
                        _atomic_copy_verified_derived_file(
                            out_p, b_dst, label="backup_opju", overwrite=False, anchor_dir=out_p.parent
                        )
                    )
                _, output_sha256 = _atomic_copy_verified_derived_file(
                    saved_tmp, out_p, label="output_opju", overwrite=overwrite, anchor_dir=out_p.parent, return_sha256=True
                )
                opju_committed = True
            except FileExistsError as exc:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_TARGET_EXISTS_PROTECTED",
                    "detail": str(exc),
                    "opju_committed": False,
                    "uff_hygiene_guard": uff_guard_sync,
                }
            except ValueError as exc:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
                    "detail": str(exc),
                    "opju_committed": bool(opju_committed),
                    "uff_hygiene_guard": uff_guard_sync,
                }

        export_res: Optional[Dict[str, Any]] = None
        if export_output is not None and str(export_output).strip():
            exp_tok = str(export_output).strip()
            exp_dst_raw = out_p.with_suffix(".tif") if exp_tok.lower() == "auto" else Path(exp_tok)
            try:
                export_res = export_compose_opju(
                    out_p,
                    exp_dst_raw,
                    layout_name=tgt_lay_nm,
                    dpi=dpi,
                    crop=crop,
                    trim_pad_px=trim_pad_px,
                    tag_size_pt=tag_size_pt,
                    layout_backend="auto",
                    overwrite=overwrite,
                    expected_src_sha256=output_sha256,
                )
            except Exception as exp_exc:
                export_res = {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": _extract_error_code(exp_exc, "ERR_COMPOSE_EXPORT"),
                    "detail": str(exp_exc),
                }
            if not isinstance(export_res, dict) or export_res.get("status") != "success":
                exp_err_code = str((export_res or {}).get("error_code") or "ERR_COMPOSE_EXPORT")
                exp_detail = str((export_res or {}).get("detail") or "unknown export failure")
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_SYNC_LAYOUT_EXPORT_FAILED",
                    "export_error_code": exp_err_code,
                    "detail": (
                        f"Layout synced and committed to {out_p.name}, but post-commit export failed: {exp_detail}"
                    ),
                    "opju_committed": True,
                    "tif_committed": False,
                    "export_failed": True,
                    "output_opju": str(out_p),
                    "output_sha256": output_sha256,
                    "export_sha256": None,
                    "backup_opju": backup_path,
                    "mapping_mode": panel_mapping_mode,
                    "panel_mappings": applied_panels,
                    "export": export_res,
                    "uff_hygiene_guard": oc.get_last_uff_guard_report() or uff_guard_sync,
                }
            tif_committed = True
            export_sha256 = str(export_res.get("output_sha256") or "") or None

        return {
            "status": "success",
            "execution_mode": "origin_native",
            "reference_opju": str(ref_p),
            "reference_unchanged": bool(tc.sha256_file(ref_p) == ref_sha_before),
            "target_opju": str(tgt_p),
            "output_opju": str(out_p),
            "output_sha256": output_sha256,
            "opju_committed": True,
            "tif_committed": bool(tif_committed),
            "export_sha256": export_sha256,
            "export_failed": False,
            "in_place": in_place,
            "backup_opju": backup_path,
            "layout_name": tgt_lay_nm,
            "canvas_lu": [ref_w_lu, ref_h_lu],
            "mapping_mode": panel_mapping_mode,
            "tag_mapping_mode": tag_mapping_mode,
            "panels_synced": len(applied_panels),
            "tags_synced": len(applied_tags),
            "panel_mappings": applied_panels,
            "tag_mappings": applied_tags,
            "export": export_res,
            "session_entered": bool(s_state["entered"]),
            "uff_hygiene_guard": oc.get_last_uff_guard_report() or uff_guard_sync,
        }
    except Exception as exc:
        return {
            "status": "error",
            "execution_mode": "origin_native" if s_state["entered"] else "error",
            "error_code": _extract_error_code(exc, "ERR_SYNC_LAYOUT"),
            "detail": str(exc),
            "opju_committed": bool(opju_committed),
            "output_sha256": (output_sha256 if opju_committed else None),
            "tif_committed": bool(tif_committed),
            "export_sha256": (export_sha256 if tif_committed else None),
            "session_entered": bool(s_state["entered"]),
            "uff_hygiene_guard": oc.get_last_uff_guard_report(),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def export_opju_to_ppt_ole(
    source_opju: str | Path,
    output_pptx: str | Path,
    *,
    pages: Optional[Sequence[str]] = None,
    slide_size: str = "16:9",
    template_pptx: Optional[str | Path] = None,
    overwrite: bool = False,
    margin_pt: float = 48.0,
    prefer_layout: bool = False,
    insert_into_pptx: Optional[str | Path] = None,
    slide_index: Optional[int] = None,
    ppt_mode: str = "origin_ole",
    expected_src_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Copy-first export of OriginPro graph/layout pages into a Microsoft PowerPoint `.pptx`
    deck as native editable OLE objects (`op.po.CopyPage(name, 4)` + `PasteSpecial(DataType=10)`).

    Guarantees:
    - Never modifies `source_opju` or `template_pptx`.
    - Refuses to overwrite an existing `output_pptx` unless `overwrite=True`.
    - Verifies `Shape.Type == 7` (msoEmbeddedOLEObject), `OLEFormat.ProgID`, and `ppt/embeddings/oleObject*.bin`
      inside the saved `.pptx` zip before claiming `ppt_mode == "origin_ole"`.
    """
    import zipfile

    src_p = Path(source_opju).resolve()
    if not src_p.is_file() or src_p.suffix.lower() not in (".opju", ".opj"):
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_SOURCE_NOT_FOUND",
            "detail": f"Source Origin project not found or unsupported extension: {src_p}",
        }

    try:
        out_p = pio.assert_no_symlink_lineage(output_pptx, label="output_pptx")
    except ValueError as exc:
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
            "detail": str(exc),
        }
    if out_p.suffix.lower() != ".pptx":
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_INVALID_ARGUMENT",
            "detail": f"Output path must end with .pptx: {out_p}",
        }
    if out_p.exists() and not overwrite:
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_TARGET_EXISTS_PROTECTED",
            "detail": f"Target PPTX already exists ({out_p.name}); pass overwrite=True or choose a fresh path.",
        }
    if out_p.exists() and overwrite:
        try:
            pio.assert_no_symlink_lineage(out_p.parent / "_backups", label="backup_dir")
        except ValueError as exc:
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
                "detail": str(exc),
            }

    tpl_p: Optional[Path] = None
    eff_tpl_raw = insert_into_pptx if (insert_into_pptx is not None and str(insert_into_pptx).strip()) else template_pptx
    if eff_tpl_raw is not None and str(eff_tpl_raw).strip():
        tpl_p = Path(eff_tpl_raw).resolve()
        if not tpl_p.is_file() or tpl_p.suffix.lower() not in (".pptx", ".potx"):
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": "ERR_SOURCE_NOT_FOUND",
                "detail": f"Template/target PPTX not found: {tpl_p}",
            }
    if slide_index is not None:
        if tpl_p is None:
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": "ERR_INVALID_ARGUMENT",
                "detail": "--slide requires --insert-into <existing.pptx> or --template-pptx <existing.pptx>.",
            }
        if isinstance(slide_index, bool) or int(slide_index) < 1:
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": "ERR_INVALID_ARGUMENT",
                "detail": f"slide_index must be a 1-based positive integer, got {slide_index!r}.",
            }
    eff_ppt_mode = str(ppt_mode or "origin_ole").strip().lower()
    if eff_ppt_mode not in ("origin_ole", "image_300dpi"):
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_INVALID_ARGUMENT",
            "detail": f"Unsupported ppt_mode {ppt_mode!r}; expected 'origin_ole' or 'image_300dpi'.",
        }

    norm_size = str(slide_size or "16:9").strip()
    if norm_size == "16:9":
        slide_w_pt, slide_h_pt = 960.0, 540.0
    elif norm_size == "4:3":
        slide_w_pt, slide_h_pt = 720.0, 540.0
    else:
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_INVALID_ARGUMENT",
            "detail": f"Unsupported slide_size {slide_size!r}; expected '16:9' or '4:3'.",
        }

    if os.name != "nt":
        return {
            "status": "error",
            "execution_mode": "error",
            "error_code": "ERR_POWERPOINT_UNSUPPORTED_OS",
            "detail": "OriginPro PowerPoint export requires Windows with OriginPro.",
        }

    use_python_pptx_img = False
    if eff_ppt_mode == "image_300dpi" and not (tpl_p is not None and tpl_p.suffix.lower() == ".potx"):
        try:
            import pptx as _pptx_lib  # type: ignore
            from pptx.util import Pt as _PptxPt  # type: ignore

            use_python_pptx_img = True
        except Exception:
            _pptx_lib = None
            _PptxPt = None

    pythoncom = None
    win32com = None
    if not use_python_pptx_img:
        if not oc.is_powerpoint_com_available():
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": "ERR_POWERPOINT_NOT_INSTALLED",
                "detail": "Microsoft PowerPoint COM (PowerPoint.Application) is not registered on this host.",
            }
        try:
            import pythoncom as _pythoncom
            import win32com.client as _win32com_client

            pythoncom = _pythoncom
            win32com = _win32com_client
        except Exception as exc:
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": "ERR_PYWIN32_MISSING",
                "detail": f"pywin32 is required for PowerPoint OLE automation: {exc}",
            }

    requested_pages = [str(p).strip() for p in (pages or ()) if str(p).strip()]
    margin = max(12.0, min(120.0, float(margin_pt)))
    tmp_dir = Path(tempfile.mkdtemp(prefix="sciorigin_ppt_ole_"))
    work_opju = tmp_dir / f"copy_{src_p.name}"
    tmp_pptx = tmp_dir / "staged_export.pptx"
    slides_receipt: List[Dict[str, Any]] = []
    session_entered = False

    try:
        try:
            _copy_verified_source_to_work(
                src_p, work_opju, expected_sha256=expected_src_sha256, label="source_opju"
            )
        except ValueError as exc:
            return {
                "status": "error",
                "execution_mode": "error",
                "error_code": _extract_error_code(exc, "ERR_REVISION_TAMPERED"),
                "detail": str(exc),
            }
        work_tpl: Optional[Path] = None
        if tpl_p is not None:
            work_tpl = tmp_dir / f"tpl_{tpl_p.name}"
            shutil.copy2(tpl_p, work_tpl)

        ppt = None
        pres = None
        s_state: Dict[str, Any] = {"entered": False}
        with _tracked_origin_session(s_state) as op:
            session_entered = bool(s_state.get("entered"))
            ob.open_working_project(op, work_opju)
            oc_dir_ppt = tmp_dir / "oc_ppt"
            oc_dir_ppt.mkdir(parents=True, exist_ok=True)
            oc.ensure_compose_oc_loaded(op, oc_dir_ppt)
            graph_pages = [str(getattr(p, "name", "") or "").strip() for p in op.pages("g")]
            layout_pages = ob.list_layout_pages_in_project(op, oc_dir_ppt)
            graph_pages = [n for n in graph_pages if n]
            layout_pages = [n for n in layout_pages if n]
            all_available = graph_pages + [n for n in layout_pages if n.casefold() not in {g.casefold() for g in graph_pages}]
            layout_ci_set = {n.casefold() for n in layout_pages}

            if requested_pages:
                avail_ci = {n.casefold(): n for n in all_available}
                selected_pages: List[str] = []
                missing_pages: List[str] = []
                for req in requested_pages:
                    hit = avail_ci.get(req.casefold())
                    if hit:
                        if hit not in selected_pages:
                            selected_pages.append(hit)
                    else:
                        missing_pages.append(req)
                if missing_pages:
                    return {
                        "status": "error",
                        "execution_mode": "origin_native",
                        "error_code": "ERR_PAGE_NOT_FOUND",
                        "detail": f"Requested page(s) not found in {src_p.name}: {missing_pages}; available: {all_available}",
                    }
            elif prefer_layout and layout_pages:
                selected_pages = list(layout_pages)
            else:
                selected_pages = graph_pages if graph_pages else layout_pages

            if not selected_pages:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_NO_GRAPH_PAGES",
                    "detail": f"No GraphPage or LayoutPage found in {src_p.name}.",
                }

            # Pre-export 300 dpi EMF-free images when `ppt_mode == "image_300dpi"`
            pre_exported_imgs: Dict[str, Path] = {}
            pre_exported_meta: Dict[str, Dict[str, str]] = {}
            if eff_ppt_mode == "image_300dpi":
                img_stage = tmp_dir / "ppt_imgs"
                img_stage.mkdir(parents=True, exist_ok=True)
                oc.ensure_compose_oc_loaded(op, oc_dir_ppt)
                for p_nm_img in selected_pages:
                    if p_nm_img.casefold() in layout_ci_set:
                        snap_l = ob.dump_layout_page_state(op, p_nm_img, oc_dir_ppt)
                        w_mm_l = float(snap_l.get("width_lu") or 7205) / 1000.0 * 25.4
                        be_l = _evaluate_and_run_compose_emf_free_backend(
                            op,
                            p_nm_img,
                            img_stage,
                            f"slide_{_sanitize_file_stem(p_nm_img, default='Layout')}",
                            oc_dir_ppt,
                            layout_backend_req="auto",
                            prefer_emf_free_on_auto=True,
                            has_raster_request=True,
                            has_real_overlap=False,
                            target_w_mm=w_mm_l,
                            tif_dpi=300,
                            margin_mode=3,
                            trim_pad_px=24,
                            export_tif=False,
                            export_png=True,
                            make_qa_preview=False,
                            record_receipt=False,
                        )
                        pre_exported_meta[p_nm_img] = {
                            "layout_backend_used": str(be_l["backend_used"]),
                            "layout_backend_reason": str(be_l["backend_reason"]),
                        }
                        if be_l.get("supported") and be_l.get("figures", {}).get("png"):
                            pre_exported_imgs[p_nm_img] = Path(be_l["figures"]["png"])
                        else:
                            # Fallback to native LayoutPage export with tag shield & linked_graphs parity
                            bfs_ppt = ob.list_project_pages_bfs(op, oc_dir_ppt)
                            linked_ppt = [
                                (str(r.get("pe_folder") or "/"), str(r["name"]))
                                for r in bfs_ppt
                                if int(r.get("oc_type") or 0) == 3
                            ]
                            op.lt_exec(f'pe_cd /; win -a "{p_nm_img}";')
                            lay_com_p = op.po.Pages(p_nm_img)
                            lay_ad_p = _ComposeLayoutPageAdapter(p_nm_img, lay_com_p)
                            ppt_tag_items: List[Dict[str, Any]] = []
                            for tob_p in snap_l.get("objects") or []:
                                if tob_p.get("kind") == "tag":
                                    t_txt_p = str(tob_p.get("text") or "").strip()
                                    rl_p = list(tob_p.get("rect_lu") or [0, 0, 120, 120])
                                    t_pt_p = float(tob_p.get("size_pt") or 10.0)
                                    svg_p, tw_p, th_p = _build_svg_tag_markup(
                                        t_txt_p,
                                        font=str(tob_p.get("font") or "Times New Roman"),
                                        bold=(bool(tob_p.get("bold")) if tob_p.get("bold") is not None else True),
                                        size_pt=t_pt_p,
                                        color=str(tob_p.get("color") or "#000000"),
                                    )
                                    ppt_tag_items.append(
                                        {
                                            "tag_object_name": str(tob_p["name"]),
                                            "svg_body": svg_p,
                                            "meta_str": f"tag:{t_txt_p}",
                                            "shield_rect_lu": [int(rl_p[0]), int(rl_p[1]), int(tw_p), int(th_p)],
                                        }
                                    )
                            with _shield_layout_native_tags_for_com_export(
                                op, p_nm_img, lay_com_p, ppt_tag_items, oc_dir_ppt / "tag_svgs", oc_dir_ppt
                            ):
                                f_nat_l = ob.export_origin_publication_figures(
                                    op,
                                    lay_ad_p,
                                    img_stage,
                                    f"slide_{_sanitize_file_stem(p_nm_img, default='Layout')}",
                                    width_in=w_mm_l / 25.4,
                                    tif_dpi=300,
                                    margin_mode=3,
                                    trim_pad_px=24,
                                    export_tif=False,
                                    export_png=True,
                                    export_pdf=False,
                                    make_qa_preview=False,
                                    prepare_page="preserve",
                                    activate_cmd=f'pe_cd /; win -a "{p_nm_img}";',
                                    linked_graphs=linked_ppt,
                                )
                            if f_nat_l.get("png"):
                                pre_exported_imgs[p_nm_img] = Path(f_nat_l["png"])
                    if p_nm_img not in pre_exported_imgs:
                        gp_i = op.find_graph(p_nm_img)
                        if gp_i is not None:
                            f_i = ob.export_origin_publication_figures(
                                op,
                                gp_i,
                                img_stage,
                                f"slide_{_sanitize_file_stem(p_nm_img, default='Graph')}",
                                tif_dpi=300,
                                margin_mode=3,
                                trim_pad_px=24,
                                export_tif=False,
                                export_png=True,
                                export_pdf=False,
                                make_qa_preview=False,
                                prepare_page="preserve",
                            )
                            if f_i.get("png"):
                                pre_exported_imgs[p_nm_img] = Path(f_i["png"])

            if use_python_pptx_img and _pptx_lib is not None and _PptxPt is not None:
                from PIL import Image as _PILImagePpt

                prs_py = _pptx_lib.Presentation(str(work_tpl)) if work_tpl is not None else _pptx_lib.Presentation()
                if work_tpl is not None:
                    slide_w_pt = float(prs_py.slide_width) / 12700.0
                    slide_h_pt = float(prs_py.slide_height) / 12700.0
                else:
                    prs_py.slide_width = _PptxPt(slide_w_pt)
                    prs_py.slide_height = _PptxPt(slide_h_pt)

                if slide_index is not None and int(slide_index) > len(prs_py.slides):
                    return {
                        "status": "error",
                        "execution_mode": "origin_native",
                        "error_code": "ERR_SLIDE_OUT_OF_RANGE",
                        "detail": f"Requested --slide {slide_index} exceeds deck slide count ({len(prs_py.slides)}).",
                    }

                max_w = max(120.0, slide_w_pt - 2.0 * margin)
                max_h = max(100.0, slide_h_pt - 2.0 * margin)
                blank_layout = (
                    prs_py.slide_layouts[6]
                    if len(prs_py.slide_layouts) > 6
                    else prs_py.slide_layouts[-1]
                )

                for pg_i, page_name in enumerate(selected_pages):
                    img_p_s = pre_exported_imgs.get(page_name)
                    if img_p_s is None or not img_p_s.is_file():
                        raise RuntimeError(
                            f"ERR_PPT_IMAGE_EXPORT_FAILED: 300 dpi raster export failed for {page_name!r}."
                        )
                    upd_existing = bool(slide_index is not None and (int(slide_index) + pg_i) <= len(prs_py.slides))
                    box_l, box_t, box_w, box_h = margin, margin, max_w, max_h
                    if upd_existing:
                        s_idx_1b = int(slide_index) + pg_i
                        sl_py = prs_py.slides[s_idx_1b - 1]
                        old_pics = [
                            sh
                            for sh in list(sl_py.shapes)
                            if int(getattr(sh, "shape_type", 0) or 0) in (7, 13)
                        ]
                        if old_pics:
                            prim_old = max(old_pics, key=lambda sh: float(sh.width) * float(sh.height))
                            box_l = float(prim_old.left) / 12700.0
                            box_t = float(prim_old.top) / 12700.0
                            box_w = max(120.0, float(prim_old.width) / 12700.0)
                            box_h = max(100.0, float(prim_old.height) / 12700.0)
                            for sh_rm in old_pics:
                                try:
                                    sp_el = sh_rm._element
                                    sp_el.getparent().remove(sp_el)
                                except Exception:
                                    pass
                        elif any(getattr(sh, "has_text_frame", False) for sh in sl_py.shapes):
                            box_t = max(margin, slide_h_pt * 0.14)
                            box_h = max(100.0, slide_h_pt * 0.74)
                    else:
                        sl_py = prs_py.slides.add_slide(blank_layout)
                        s_idx_1b = len(prs_py.slides)

                    with _PILImagePpt.open(img_p_s) as im_sz:
                        iw_px, ih_px = max(1, im_sz.width), max(1, im_sz.height)
                    scale_f = min(box_w / float(iw_px), box_h / float(ih_px))
                    pic_w = float(iw_px) * scale_f
                    pic_h = float(ih_px) * scale_f
                    pic_l = box_l + 0.5 * (box_w - pic_w)
                    pic_t = box_t + 0.5 * (box_h - pic_h)

                    sl_py.shapes.add_picture(
                        str(img_p_s),
                        _PptxPt(pic_l),
                        _PptxPt(pic_t),
                        width=_PptxPt(pic_w),
                        height=_PptxPt(pic_h),
                    )
                    slide_entry_py: Dict[str, Any] = {
                        "slide_index": s_idx_1b,
                        "page_name": page_name,
                        "shape_type": 13,
                        "ole_progid": None,
                        "width_pt": round(pic_w, 2),
                        "height_pt": round(pic_h, 2),
                        "updated_existing_slide": upd_existing,
                    }
                    if page_name in pre_exported_meta:
                        slide_entry_py.update(pre_exported_meta[page_name])
                    slides_receipt.append(slide_entry_py)
                prs_py.save(str(tmp_pptx))
            else:
                try:
                    # Reuse the active Origin STA COM apartment (never call CoUninitialize inside origin_session).
                    try:
                        ppt = win32com.DispatchEx("PowerPoint.Application")
                    except Exception as exc_disp:
                        if "-2147221008" in str(exc_disp):
                            pythoncom.CoInitialize()
                            ppt = win32com.DispatchEx("PowerPoint.Application")
                        else:
                            raise
                    if work_tpl is not None:
                        pres = ppt.Presentations.Open(str(work_tpl), ReadOnly=0, Untitled=-1, WithWindow=0)
                        slide_w_pt = float(pres.PageSetup.SlideWidth)
                        slide_h_pt = float(pres.PageSetup.SlideHeight)
                    else:
                        pres = ppt.Presentations.Add(WithWindow=0)
                        pres.PageSetup.SlideWidth = slide_w_pt
                        pres.PageSetup.SlideHeight = slide_h_pt

                    if slide_index is not None:
                        n_existing = int(pres.Slides.Count)
                        if int(slide_index) > n_existing:
                            return {
                                "status": "error",
                                "execution_mode": "origin_native",
                                "error_code": "ERR_SLIDE_OUT_OF_RANGE",
                                "detail": f"Requested --slide {slide_index} exceeds deck slide count ({n_existing}).",
                            }

                    max_w = max(120.0, slide_w_pt - 2.0 * margin)
                    max_h = max(100.0, slide_h_pt - 2.0 * margin)

                    def _clipboard_seq_num() -> Optional[int]:
                        try:
                            import ctypes

                            u32 = ctypes.WinDLL("user32", use_last_error=True)
                            u32.GetClipboardSequenceNumber.argtypes = []
                            u32.GetClipboardSequenceNumber.restype = ctypes.c_uint32
                            return int(u32.GetClipboardSequenceNumber())
                        except Exception:
                            return None

                    def _fit_shape_into_box(shp_obj: Any, bx_l: float, bx_t: float, bx_w: float, bx_h: float) -> Tuple[float, float]:
                        shp_obj.LockAspectRatio = -1
                        cur_w = max(1.0, float(shp_obj.Width))
                        cur_h = max(1.0, float(shp_obj.Height))
                        sc = min(bx_w / cur_w, bx_h / cur_h)
                        nw = cur_w * sc
                        nh = cur_h * sc
                        shp_obj.Width = nw
                        shp_obj.Left = bx_l + (bx_w - nw) / 2.0
                        shp_obj.Top = bx_t + (bx_h - nh) / 2.0
                        return nw, nh

                    for p_offset, page_name in enumerate(selected_pages):
                        target_existing_slide = (
                            int(slide_index) + p_offset
                            if (slide_index is not None and (int(slide_index) + p_offset) <= int(pres.Slides.Count))
                            else None
                        )
                        box_l, box_t, box_w, box_h = margin, margin, max_w, max_h
                        slide = None
                        if target_existing_slide is not None:
                            slide = pres.Slides(target_existing_slide)
                            slide_idx = target_existing_slide
                            # Locate existing figure shape (Picture=13 or EmbeddedOLE=7) to replace cleanly while preserving titles/captions
                            old_media = [
                                sh
                                for sh in list(slide.Shapes)
                                if int(getattr(sh, "Type", 0) or 0) in (7, 13)
                            ]
                            if old_media:
                                primary_old = max(old_media, key=lambda sh: float(sh.Width) * float(sh.Height))
                                box_l = float(primary_old.Left)
                                box_t = float(primary_old.Top)
                                box_w = max(120.0, float(primary_old.Width))
                                box_h = max(100.0, float(primary_old.Height))
                                for sh_rm in old_media:
                                    try:
                                        sh_rm.Delete()
                                    except Exception:
                                        pass
                            else:
                                # Keep clear of top title band (~14%) and bottom caption band (~12%)
                                box_t = max(margin, slide_h_pt * 0.14)
                                box_h = max(100.0, slide_h_pt * 0.74)

                        if eff_ppt_mode == "image_300dpi" and page_name in pre_exported_imgs:
                            if slide is None:
                                slide_idx = int(pres.Slides.Count) + 1
                                slide = pres.Slides.Add(slide_idx, 12)
                            shp = slide.Shapes.AddPicture(
                                str(pre_exported_imgs[page_name]),
                                LinkToFile=0,
                                SaveWithDocument=-1,
                                Left=box_l,
                                Top=box_t,
                            )
                            new_w, new_h = _fit_shape_into_box(shp, box_l, box_t, box_w, box_h)
                            slide_entry_com: Dict[str, Any] = {
                                "slide_index": slide_idx,
                                "page_name": page_name,
                                "shape_type": int(shp.Type),
                                "ole_progid": None,
                                "width_pt": round(new_w, 2),
                                "height_pt": round(new_h, 2),
                                "updated_existing_slide": target_existing_slide is not None,
                            }
                            if page_name in pre_exported_meta:
                                slide_entry_com.update(pre_exported_meta[page_name])
                            slides_receipt.append(slide_entry_com)
                            continue

                        last_paste_err: Optional[Exception] = None
                        shp = None
                        created_slide_this_iter = False
                        for _attempt in range(2):
                            try:
                                copied = bool(op.po.CopyPage(page_name, 4))
                                if not copied:
                                    raise RuntimeError(
                                        f"ERR_ORIGIN_OLE_COPY_FAILED: CopyPage({page_name!r}, 4) returned False."
                                    )
                                seq_after_copy = _clipboard_seq_num()
                                if slide is None:
                                    slide_idx = int(pres.Slides.Count) + 1
                                    slide = pres.Slides.Add(slide_idx, 12)  # ppLayoutBlank = 12
                                    created_slide_this_iter = True
                                shp_range = slide.Shapes.PasteSpecial(DataType=10)  # ppPasteOLEObject = 10
                                seq_after_paste = _clipboard_seq_num()
                                if (
                                    seq_after_copy is not None
                                    and seq_after_paste is not None
                                    and seq_after_paste != seq_after_copy
                                    and _attempt == 0
                                ):
                                    if created_slide_this_iter and slide is not None:
                                        try:
                                            slide.Delete()
                                        except Exception:
                                            pass
                                        slide = None
                                    else:
                                        try:
                                            shp_range.Item(1).Delete()
                                        except Exception:
                                            pass
                                    time.sleep(0.15)
                                    continue
                                shp = shp_range.Item(1)
                                break
                            except Exception as exc_paste:
                                last_paste_err = exc_paste
                                if created_slide_this_iter and slide is not None:
                                    try:
                                        slide.Delete()
                                    except Exception:
                                        pass
                                    slide = None
                                if _attempt == 0:
                                    time.sleep(0.15)
                                    continue
                                raise
                        if shp is None:
                            raise RuntimeError(
                                f"ERR_PPT_OLE_PASTE_FAILED: Failed to paste {page_name!r} after retries: {last_paste_err}"
                            )
                        shp_type = int(shp.Type)
                        prog_id = str(shp.OLEFormat.ProgID or "")
                        if shp_type != 7 or not prog_id:
                            raise RuntimeError(
                                f"ERR_PPT_OLE_VERIFY_FAILED: Inserted shape for {page_name!r} is not an embedded OLE object "
                                f"(Type={shp_type}, ProgID={prog_id!r})."
                            )
                        new_w, new_h = _fit_shape_into_box(shp, box_l, box_t, box_w, box_h)
                        slides_receipt.append(
                            {
                                "slide_index": slide_idx,
                                "page_name": page_name,
                                "shape_type": shp_type,
                                "ole_progid": prog_id,
                                "width_pt": round(new_w, 2),
                                "height_pt": round(new_h, 2),
                                "updated_existing_slide": target_existing_slide is not None,
                            }
                        )

                    pres.SaveAs(str(tmp_pptx))
                finally:
                    if pres is not None:
                        try:
                            pres.Close()
                        except Exception:
                            pass
                        pres = None
                    if ppt is not None:
                        try:
                            ppt.Quit()
                        except Exception:
                            pass
                        ppt = None
                    # Clear clipboard OLE DataObject so Origin64.exe holds zero external COM references on op.exit().
                    try:
                        import win32clipboard

                        win32clipboard.OpenClipboard()
                        try:
                            win32clipboard.EmptyClipboard()
                        finally:
                            win32clipboard.CloseClipboard()
                    except Exception:
                        pass

        # Independent zip-level verification when exporting native OLE objects
        ole_bins: List[str] = []
        with zipfile.ZipFile(tmp_pptx, "r") as zf:
            ole_bins = sorted(n for n in zf.namelist() if n.startswith("ppt/embeddings/") and n.endswith(".bin"))
        if eff_ppt_mode == "origin_ole":
            expected_ole = sum(1 for s in slides_receipt if s.get("shape_type") == 7)
            if len(ole_bins) < expected_ole:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_PPT_OLE_VERIFY_FAILED",
                    "detail": (
                        f"Expected at least {expected_ole} embedded OLE binaries in PPTX, found {len(ole_bins)}: {ole_bins}"
                    ),
                }

        backup_pptx: Optional[str] = None
        try:
            pio.assert_no_symlink_lineage(out_p, label="output_pptx")
        except ValueError as exc:
            return {
                "status": "error",
                "execution_mode": "origin_native",
                "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
                "detail": str(exc),
                "session_entered": session_entered,
                "uff_hygiene_guard": oc.get_last_uff_guard_report(),
            }
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with pio.delivery_dir_lock(out_p.parent):
            try:
                pio.assert_no_symlink_lineage(out_p, label="output_pptx")
                if out_p.exists() and not overwrite:
                    return {
                        "status": "error",
                        "execution_mode": "origin_native",
                        "error_code": "ERR_TARGET_EXISTS_PROTECTED",
                        "detail": f"Target PPTX appeared concurrently ({out_p.name}); pass overwrite=True or choose a fresh path.",
                        "session_entered": session_entered,
                        "uff_hygiene_guard": oc.get_last_uff_guard_report(),
                    }
                if out_p.exists() and overwrite:
                    b_dst_p = (
                        out_p.parent
                        / "_backups"
                        / f"ppt_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
                        / out_p.name
                    )
                    backup_pptx = str(
                        _atomic_copy_verified_derived_file(
                            out_p, b_dst_p, label="backup_pptx", overwrite=False, anchor_dir=out_p.parent
                        )
                    )
                pptx_size_bytes = int(tmp_pptx.stat().st_size)
                _, pptx_sha256 = _atomic_copy_verified_derived_file(
                    tmp_pptx, out_p, label="output_pptx", overwrite=overwrite, anchor_dir=out_p.parent, return_sha256=True
                )
            except FileExistsError as exc:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_TARGET_EXISTS_PROTECTED",
                    "detail": str(exc),
                    "session_entered": session_entered,
                    "uff_hygiene_guard": oc.get_last_uff_guard_report(),
                }
            except ValueError as exc:
                return {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_TARGET_SYMLINK_FORBIDDEN",
                    "detail": str(exc),
                    "session_entered": session_entered,
                    "uff_hygiene_guard": oc.get_last_uff_guard_report(),
                }

        return {
            "status": "success",
            "execution_mode": "origin_native",
            "ppt_mode": eff_ppt_mode,
            "pptx": str(out_p),
            "pptx_size_bytes": pptx_size_bytes,
            "pptx_sha256": pptx_sha256,
            "backup_pptx": backup_pptx,
            "slide_size": norm_size if tpl_p is None else f"{round(slide_w_pt)}x{round(slide_h_pt)}pt",
            "slides_added": sum(1 for s in slides_receipt if not s.get("updated_existing_slide")),
            "slides_updated": sum(1 for s in slides_receipt if s.get("updated_existing_slide")),
            "embedded_ole_count": len(ole_bins),
            "slides": slides_receipt,
            "session_entered": session_entered,
            "uff_hygiene_guard": oc.get_last_uff_guard_report(),
        }
    except Exception as exc:
        return {
            "status": "error",
            "execution_mode": "origin_native" if session_entered else "error",
            "error_code": "ERR_PPT_OLE_EXPORT",
            "detail": str(exc),
            "session_entered": session_entered,
            "uff_hygiene_guard": oc.get_last_uff_guard_report(),
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
# ---------------------------------------------------------------------------
# Backward-compatible Edit Workspace re-exports (SSOT lives in origin_edit_engine.py)
# ---------------------------------------------------------------------------
import origin_edit_engine as _oee

EDIT_INVENTORY_SCHEMA = _oee.EDIT_INVENTORY_SCHEMA
EDIT_PLAN_SCHEMA = _oee.EDIT_PLAN_SCHEMA
EDIT_REQUEST_SCHEMA = _oee.EDIT_REQUEST_SCHEMA
inspect_edit_project = _oee.inspect_edit_project
edit_preview_graph = _oee.edit_preview_graph
edit_plan_change = _oee.edit_plan_change
edit_apply_plan = _oee.edit_apply_plan
edit_undo_change = _oee.edit_undo_change
