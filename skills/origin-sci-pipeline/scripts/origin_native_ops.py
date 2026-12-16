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
import functools
import hashlib
import io
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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


def _sanitize_file_stem(name: str, default: str = "SciOrigin_Figure") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "").strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")
    return cleaned or default


def _norm_axis_target(
    layer_num: int,
    axis: str,
    *,
    invert: Optional[bool] = None,
    scale: Optional[str] = None,
    limits: Optional[Sequence[float]] = None,
    auto_padded: bool = False,
) -> Dict[str, Any]:
    lim_out: Optional[List[float]] = None
    if limits is not None and len(limits) == 2 and not auto_padded:
        lo, hi = float(limits[0]), float(limits[1])
        if math.isfinite(lo) and math.isfinite(hi):
            lim_out = [min(lo, hi), max(lo, hi)]
    rec: Dict[str, Any] = {
        "layer_num": int(layer_num),
        "axis": str(axis).strip().lower(),
        "invert": (bool(invert) if invert is not None else None),
        "scale": (str(scale) if scale is not None else None),
        "limits": lim_out,
    }
    if auto_padded:
        rec["auto_padded"] = True
    return rec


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


def _build_axis_targets_from_graph_snap(g_snap: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Derive non-None `axis_targets` (`scale`, `invert`) from non-overlay layers of a graph snapshot."""
    if not isinstance(g_snap, dict):
        return []
    targets: List[Dict[str, Any]] = []
    for ly in (g_snap.get("layers") or []):
        if not isinstance(ly, dict) or ly.get("is_typography_overlay"):
            continue
        lnum = int(ly.get("layer_num", 1))
        axes_m = ly.get("axes") if isinstance(ly.get("axes"), dict) else {}
        for ax_nm in ("x", "y"):
            ax_d = axes_m.get(ax_nm) if isinstance(axes_m.get(ax_nm), dict) else {}
            sc = ax_d.get("scale")
            inv = ax_d.get("invert")
            if sc is not None or inv is not None:
                targets.append(
                    _norm_axis_target(
                        lnum,
                        ax_nm,
                        invert=(bool(inv) if inv is not None else None),
                        scale=(str(sc) if sc is not None else None),
                        limits=None,
                    )
                )
    return targets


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


def _build_opju_snapshot(
    *,
    capture: str,
    project_path: Optional[str],
    reopen_verified: Optional[bool],
    primary_graph: Optional[str],
    graph_entries: Sequence[Dict[str, Any]],
    exports: Sequence[Dict[str, Any]],
    primary_layout: Optional[Dict[str, Any]] = None,
    layouts: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Assemble the uniform v8.7/v9.0 `opju_snapshot` payload consumed by `validator.audit_rendered_deliverables`."""
    snap: Dict[str, Any] = {
        "schema_version": 1,
        "capture": str(capture),
        "project_path": str(project_path) if project_path else None,
        "reopen_verified": reopen_verified,
        "primary_graph": str(primary_graph) if primary_graph else None,
        "graphs": [dict(g) for g in graph_entries],
        "exports": [dict(e) for e in exports],
    }
    if primary_layout is not None:
        snap["primary_layout"] = dict(primary_layout)
    if layouts is not None:
        snap["layouts"] = [dict(ly) for ly in layouts]
    return snap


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

def _extract_error_code(exc: BaseException, default_code: str) -> str:
    msg = str(exc or "").strip()
    m = re.match(r"^(ERR_[A-Z0-9_]+)\b", msg)
    if m:
        return m.group(1)
    m_any = re.search(r"\b(ERR_[A-Z0-9_]+)\b", msg)
    return m_any.group(1) if m_any else default_code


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
            compat_warns = oc.get_session_compat_warnings()
            session_diags = oc.get_session_diagnostics()
    except Exception as exc:
        code = _extract_error_code(exc, "ERR_TEMPLATE_LOAD_FAILED")
        return _fail(code, str(exc))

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

    caps_payload = {**caps_final.to_dict(), "warnings": compat_warns, "diagnostics": session_diags}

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

                # 3e. Pass 2 Layout Geometry Solve with COMPLETE live intrinsic_sizes
                final_plan = cg.solve_compose_layout_mm(
                    canvas_cfg,
                    layout_cfg,
                    panels_cfg,
                    panel_tags=panel_tags_cfg,
                    intrinsic_sizes=intrinsic_sizes,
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

                # 3f-Pass 2: Create ALL panel tags strictly AFTER all panels & raise via MoveObject(MO_TOP)
                # Use crisp zero-overline native vector SVG (`GROBJ_TN_PATHS`, oc_type_id=34) so panel tags
                # never inherit OriginPro 2024's `GROBJ_TN_TEXT` horizontal overline artifact and always
                # render cleanly ON TOP of `insertImg2g` PNG/TIFF images!
                tag_svg_dir = oc_dir / "tag_svgs"
                tag_svg_dir.mkdir(parents=True, exist_ok=True)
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

                    svg_inserted = False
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
                            safe_meta_txt = tag_text.replace(";", ",")
                            safe_meta_font = tag_font.replace(";", ",")
                            meta_str = f"SCITAG;{safe_meta_txt};{safe_meta_font};{1 if tag_bold else 0};{tag_size_pt:.3f};{tag_color_norm}"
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
                        # Fallback for older Origin versions without SVG `insertImg2g`: native `label -s` + MO_TOP
                        safe_tag_lt = tag_text.replace('"', '""')
                        tag_payload_lt = f"\\b({safe_tag_lt})" if tag_bold else safe_tag_lt
                        font_clause = f"{tag_obj_name}.font = {tag_font_id}; " if tag_font_id > 0 else ""
                        op.lt_exec(
                            f'win -a "{actual_layout_name}"; '
                            f'label -s -n {tag_obj_name} "{tag_payload_lt}"; '
                            f"{font_clause}"
                            f"{tag_obj_name}.fsize = {tag_size_pt:.3f}; "
                            f"{tag_obj_name}.color = color({tag_r},{tag_g},{tag_b}); "
                            f"{tag_obj_name}.background = 0; "
                            f"{tag_obj_name}.attach = 1; "
                            f"{tag_obj_name}.left = {tx_lu}; "
                            f"{tag_obj_name}.top = {ty_lu};"
                        )
                        try:
                            oc.compose_layout_bring_to_front(op, actual_layout_name, tag_obj_name, oc_dir)
                        except Exception:
                            pass

                    p_rec["tag_object_name"] = tag_obj_name
                    p_rec["tag_anchor_lu"] = [tx_lu, ty_lu]
                    p_rec["tag_backend"] = "svg_vector" if svg_inserted else "grobj_text"

                # 3g. Export Publication Figures from LayoutPage (`ob.export_origin_publication_figures` + 24-bit RGB LZW TIFF guard!)
                lay_com = op.po.Pages(actual_layout_name)
                lay_adapter = _ComposeLayoutPageAdapter(actual_layout_name, lay_com)
                target_w_mm = float(exp_spec.get("target_width_mm") or final_plan["canvas_mm"]["width_mm"])
                target_w_in = target_w_mm / 25.4
                exp_figs = ob.export_origin_publication_figures(
                    op,
                    lay_adapter,
                    out_p,
                    file_stem,
                    width_in=target_w_in,
                    make_qa_preview=make_qa_preview,
                    export_pdf=export_pdf,
                    tif_dpi=tif_dpi,
                    margin_mode=margin_mode,
                    trim_pad_px=exp_spec.get("trim_pad_px"),
                    export_tif=export_tif,
                    tif_compression=tif_compression,
                    export_png=export_png,
                    prepare_page="preserve",
                    activate_cmd=f'pe_cd /; win -a "{actual_layout_name}";',
                    qa_jpeg_quality=82,
                    linked_graphs=[
                        (str(r.get("pe_folder") or "/"), str(r["graph_name"]))
                        for r in imported_graph_records
                    ],
                )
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
                compat_warns = oc.get_session_compat_warnings()
                session_diags = oc.get_session_diagnostics()
                export_receipts = oc.get_session_export_receipts()

        except Exception as exc:
            err_c = _extract_error_code(exc, "ERR_COMPOSE_IMPORT")
            caps_err = {
                **oc.get_session_capabilities().to_dict(),
                "warnings": oc.get_session_compat_warnings(),
                "diagnostics": oc.get_session_diagnostics(),
            }
            return _fail(err_c, str(exc), caps_dict=caps_err)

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
            "canvas_mm": dict(final_plan["canvas_mm"]),
            "canvas_lu": dict(final_plan["canvas_lu"]),
            "journal_spec": cfg.get("journal_spec"),
            "overlap_pairs": list(final_plan.get("overlap_pairs") or []),
            "sources": source_receipts,
            "panels": panel_receipts,
            "reopen_verified": bool(reopen_verified),
            "source_hashes_unchanged": bool(source_hashes_unchanged),
        }

        caps_payload = {
            **(caps_final.to_dict() if caps_final is not None else oc.get_session_capabilities().to_dict()),
            "warnings": compat_warns,
            "diagnostics": session_diags,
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


# ---------------------------------------------------------------------------
# v9.4 Edit Workspace Engine: object inventory, edit plans, native apply & undo
# ---------------------------------------------------------------------------
# Contract (single source shared by CLI and MCP adapter):
#   * Object refs are issued per revision: `<rev>-g<pageIndex>-l<layerNum>-p<plotNum>`
#     (all indices 1-based; page index follows the deterministic PE BFS order stored in the manifest).
#   * First supported property set: `line_color` (hex) and `line_width_pt` (Origin `-w` units = 1/500 pt).
#   * Only plain 2D, ungrouped, solid line plots bound to unlocked worksheet columns are editable.
#   * Every mutation runs on a staged copy, is saved, the project handle is released, the candidate is
#     reopened read-only from disk, re-inspected, structurally diffed against the base revision and audited.

EDIT_INVENTORY_SCHEMA = 1
EDIT_PLAN_SCHEMA = 1
EDIT_REQUEST_SCHEMA = 1
_EDIT_ALLOWED_PROPERTIES = ("line_color", "line_width_pt")
_EDIT_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_EDIT_LINE_WIDTH_MIN_PT = 0.25
_EDIT_LINE_WIDTH_MAX_PT = 20.0
_EDIT_PREVIEW_STEM_FALLBACK = "Graph"

_EDIT_DIFF_PAGE_KEYS = ("short_name", "long_name", "pe_folder", "width_in", "height_in", "layer_count")
_EDIT_DIFF_LAYER_KEYS = (
    "layer_num",
    "is_2d_cartesian",
    "is_typography_overlay",
    "plot_count",
    "axis_titles",
    "legend",
    "visual_objects",
    "axes",
    "xlim",
    "ylim",
    "x_scale",
    "y_scale",
    "x_invert",
    "y_invert",
)
_EDIT_DIFF_PLOT_KEYS = (
    "plot_num",
    "name",
    "dataset_name",
    "kind",
    "range_string",
    "range_with_rows",
    "book",
    "sheet",
    "x_col",
    "y_col",
    "err_cols",
    "fixed_row_window",
    "data_kind",
    "binding_status",
    "broken",
    "is_error_bar",
    "valid_point_count",
    "x_data_bounds",
    "y_data_bounds",
    "line_color",
    "line_width_pt",
    "line_width_raw_units",
    "primary_color",
    "fill_color",
    "border_color",
    "shading_mode",
    "line_style_code",
    "symbol_code",
    "symbol_size_pt",
    "group_state",
    "colorinc",
    "colormap",
    "source_column",
)


def _edit_canon_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _edit_sha(obj: Any) -> str:
    return hashlib.sha256(_edit_canon_json(obj).encode("utf-8")).hexdigest()


def _edit_now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _edit_workspace_scope_token(ws: Dict[str, Any], ws_root: Optional[str | Path] = None) -> str:
    """Short deterministic scope token binding object refs to one workspace instance + source project digest."""
    wid = str(ws.get("workspace_id") or "")
    ws_uid = str(ws.get("workspace_uuid") or "")
    if not ws_uid and ws_root is not None:
        ws_uid = os.path.normcase(str(Path(ws_root).resolve()))
    src_sha = str((ws.get("source") or {}).get("sha256") or "")
    return "w" + hashlib.sha256(f"{wid}|{ws_uid}|{src_sha}".encode("utf-8")).hexdigest()[:8]


def _edit_compute_binding_fingerprint(
    *,
    page_short: str,
    layer_num: int,
    plot_num: int,
    range_string: str,
    book: str,
    sheet: str,
    x_col: str,
    y_col: str,
    dataset_name: str,
) -> str:
    return _edit_sha(
        {
            "page": page_short,
            "layer_num": int(layer_num),
            "plot_num": int(plot_num),
            "range_string": str(range_string or ""),
            "book": str(book or ""),
            "sheet": str(sheet or ""),
            "x_col": str(x_col or ""),
            "y_col": str(y_col or ""),
            "dataset_name": str(dataset_name or ""),
        }
    )[:16]


def _edit_value_token(v: Any) -> Any:
    """Stable exact token for raw worksheet cells (float hex avoids rounding collisions)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        if math.isfinite(v):
            return float(v).hex()
        return "nan" if v != v else ("inf" if v > 0 else "-inf")
    if isinstance(v, int):
        return int(v)
    s = str(v)
    return s if s != "" else None


def _edit_plot_theme_nodes(dp: Any) -> List[str]:
    nodes: List[str] = []
    try:
        th = dp.obj.Theme
        kids = th.GetChildren()
        if kids:
            for k in kids:
                try:
                    nm = str(k.GetName() or "")
                except Exception:
                    nm = ""
                if nm:
                    nodes.append(nm)
    except Exception:
        pass
    return nodes


def _edit_theme_child(node: Any, name: str) -> Any:
    try:
        kids = node.GetChildren()
    except Exception:
        return None
    if not kids:
        return None
    for k in kids:
        try:
            if str(k.GetName() or "") == name:
                return k
        except Exception:
            continue
    return None


def _edit_theme_line_color_int(dp: Any) -> Optional[int]:
    """Direct solid RGB/indexed color carried by `Line.Color` theme node (None when color-list driven)."""
    try:
        line_node = _edit_theme_child(dp.obj.Theme, "Line")
        if line_node is None:
            return None
        col_node = _edit_theme_child(line_node, "Color")
        if col_node is None:
            return None
        val = line_node.GetIntValue("Color")
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return None
        fv = float(val)
        if not math.isfinite(fv):
            return None
        iv = int(round(fv))
        if iv < 0:
            return None
        return iv
    except Exception:
        return None


def _edit_plot_kind_from_nodes(nodes: Sequence[str]) -> str:
    ns = {str(n).lower() for n in nodes}
    if not ns:
        return "unknown"
    if "line" in ns and "symbol" in ns:
        return "line_symbol"
    if "line" in ns:
        return "line"
    if "symbol" in ns:
        return "scatter"
    if "pattern" in ns:
        return "pattern"
    if ns & {"contour", "contourlines", "colormap"}:
        return "contour"
    if ns & {"surface", "mesh", "3d"}:
        return "surface"
    if "vector" in ns:
        return "vector"
    return "other"


def _edit_plot_live_state(dp: Any) -> Dict[str, Any]:
    st: Dict[str, Any] = {
        "kind": "unknown",
        "theme_nodes": [],
        "group_state": None,
        "colorinc": None,
        "colormap": None,
        "color_rgb": None,
        "theme_line_color_int": None,
        "solid_color_hex": None,
    }
    nodes = _edit_plot_theme_nodes(dp)
    st["theme_nodes"] = nodes
    st["kind"] = _edit_plot_kind_from_nodes(nodes)
    try:
        st["group_state"] = int(dp.group)
    except Exception:
        st["group_state"] = None
    try:
        st["colorinc"] = int(dp.colorinc)
    except Exception:
        st["colorinc"] = None
    try:
        cm = dp.colormap
        st["colormap"] = str(cm or "")
    except Exception:
        st["colormap"] = None
    try:
        c = dp.color
        if isinstance(c, (tuple, list)) and len(c) >= 3:
            st["color_rgb"] = ot.rgb_to_hex(int(c[0]), int(c[1]), int(c[2]))
    except Exception:
        st["color_rgb"] = None
    st["theme_line_color_int"] = _edit_theme_line_color_int(dp)
    st["solid_color_hex"] = None
    if st["theme_line_color_int"] is not None:
        try:
            st["solid_color_hex"] = oc.decode_origin_color_hex(st["theme_line_color_int"])
        except Exception:
            st["solid_color_hex"] = None
    return st


def _edit_find_graph(op: Any, short_name: str, pe_folder: str = "") -> Any:
    gp = None
    try:
        gp = op.find_graph(short_name)
    except Exception:
        gp = None
    if gp is not None:
        return gp
    if pe_folder:
        try:
            oc.set_lt_str_safe(op, "__so_edg$", pe_folder)
            op.lt_exec('pe_cd "%(__so_edg$)";')
            gp = op.find_graph(short_name)
        except Exception:
            gp = None
        finally:
            try:
                op.lt_exec("pe_cd /; del -vs __so_edg$;")
            except Exception:
                pass
    return gp


def _edit_capture_project_state(op: Any, work_dir: str | Path, revision: str) -> Dict[str, Any]:
    """Capture raw project inventory inside an open Origin session (read-only: snapshots + style reads only)."""
    snap = ob.snapshot_origin_project(op)
    graphs_snap = snap.get("graphs") or {}
    workbooks_snap = snap.get("workbooks") or {}
    data_digests: Dict[str, Dict[str, Any]] = {}
    for wb in op.pages("w"):
        bname = str(getattr(wb, "name", "") or "")
        for wks in wb:
            sname = str(getattr(wks, "name", "") or "")
            sh_rec = ((workbooks_snap.get(bname) or {}).get("sheets") or {}).get(sname) or {}
            col_digests: Dict[str, Any] = {}
            for ci, col in enumerate(sh_rec.get("columns") or []):
                sn = str(col.get("short_name") or f"C{ci + 1}")
                if bool(col.get("bounds_error")):
                    raise RuntimeError(
                        f"ERR_CAPTURE_INCOMPLETE: Failed to read row bounds for worksheet column '{bname}!{sname}!{sn}'."
                    )
                try:
                    raw_vals = list(wks.to_list(ci))
                except Exception as exc:
                    raise RuntimeError(
                        f"ERR_CAPTURE_INCOMPLETE: Failed to read worksheet column '{bname}!{sname}!{sn}': {exc}"
                    ) from exc
                row_n = int(col.get("row_count") or 0)
                tokens_all = [_edit_value_token(v) for v in raw_vals]
                while tokens_all and tokens_all[-1] is None:
                    tokens_all.pop()
                if row_n > 0:
                    vals_tok = tokens_all if len(tokens_all) > row_n else [_edit_value_token(v) for v in raw_vals[:row_n]]
                else:
                    vals_tok = tokens_all
                col_digests[sn] = {
                    "short_name": sn,
                    "long_name": str(col.get("long_name") or ""),
                    "units": str(col.get("units") or ""),
                    "designation": str(col.get("designation") or ""),
                    "formula": str(col.get("formula") or ""),
                    "has_cell_formula": bool(col.get("has_cell_formula")),
                    "locked_by_op": bool(col.get("locked_by_op")),
                    "connector_locked": bool(col.get("connector_locked")),
                    "row_count": max(row_n, len(vals_tok)),
                    "data_sha256": _edit_sha(vals_tok),
                }
            data_digests[f"{bname}::{sname}"] = col_digests

    bfs_pages: List[Dict[str, Any]] = []
    try:
        bfs_pages = ob.list_project_pages_bfs(op, work_dir)
    except Exception:
        bfs_pages = []
    bfs_graphs = [p for p in bfs_pages if int(p.get("oc_type") or 0) == 3]
    names: List[Tuple[str, str]] = []
    if bfs_graphs:
        for bp in bfs_graphs:
            names.append((str(bp.get("name") or ""), str(bp.get("pe_folder") or "/")))
    else:
        for n in sorted(graphs_snap):
            names.append((str(n), str((graphs_snap.get(n) or {}).get("folder") or "/")))

    graphs_out: List[Dict[str, Any]] = []
    for gi, (gn, g_fld) in enumerate(names):
        gp = _edit_find_graph(op, gn, g_fld if bfs_graphs else "")
        if gp is None:
            raise RuntimeError(
                f"ERR_CAPTURE_INCOMPLETE: Graph page '{gn}' (folder '{g_fld}') could not be located during capture."
            )
        g_snap = graphs_snap.get(gn)
        if not isinstance(g_snap, dict):
            g_snap = pio.snapshot_graph_bindings(op, gp)
        lname_val = str(g_snap.get("long_name") or "")
        if not lname_val:
            try:
                lname_val = str(getattr(gp, "lname", "") or "")
            except Exception:
                lname_val = ""
        layers_out: List[Dict[str, Any]] = []
        for l_idx, lay_snap in enumerate(g_snap.get("layers") or []):
            lay_num = int(lay_snap.get("layer_num", l_idx + 1))
            try:
                plots_style = pio._read_layer_plots_style(op, gp, gp[l_idx], lay_num)
            except Exception as exc:
                raise RuntimeError(
                    f"ERR_CAPTURE_INCOMPLETE: Failed to read plot styles on '{gn}' layer {lay_num}: {exc}"
                ) from exc
            try:
                dp_list = gp[l_idx].plot_list()
            except Exception as exc:
                raise RuntimeError(
                    f"ERR_CAPTURE_INCOMPLETE: Failed to enumerate plots on '{gn}' layer {lay_num}: {exc}"
                ) from exc
            plots_live: List[Dict[str, Any]] = []
            for p_i, dp in enumerate(dp_list):
                st = _edit_plot_live_state(dp)
                st["plot_num"] = p_i + 1
                plots_live.append(st)
            layers_out.append(
                {
                    "layer_num": lay_num,
                    "is_2d_cartesian": bool(lay_snap.get("is_2d_cartesian")),
                    "is_typography_overlay": bool(lay_snap.get("is_typography_overlay")),
                    "plot_count": int(lay_snap.get("plot_count") or len(lay_snap.get("plots") or [])),
                    "rect_page_pct": lay_snap.get("rect_page_pct"),
                    "rect_in": lay_snap.get("rect_in"),
                    "axis_titles": lay_snap.get("axis_titles") or {},
                    "legend": lay_snap.get("legend"),
                    "visual_objects": lay_snap.get("visual_objects") or [],
                    "axes": lay_snap.get("axes") or {},
                    "xlim": lay_snap.get("xlim") or [],
                    "ylim": lay_snap.get("ylim") or [],
                    "x_scale": lay_snap.get("x_scale") or "linear",
                    "y_scale": lay_snap.get("y_scale") or "linear",
                    "x_invert": bool(lay_snap.get("x_invert")),
                    "y_invert": bool(lay_snap.get("y_invert")),
                    "plots_binding": lay_snap.get("plots") or [],
                    "plots_style": plots_style,
                    "plots_live": plots_live,
                }
            )
        graphs_out.append(
            {
                "page_index": gi + 1,
                "short_name": gn,
                "long_name": lname_val,
                "pe_folder": str(g_snap.get("folder") or g_fld or "/"),
                "width_in": g_snap.get("page_width_in"),
                "height_in": g_snap.get("page_height_in"),
                "layers": layers_out,
            }
        )
    return {
        "revision": revision,
        "workbooks": workbooks_snap,
        "operations": snap.get("operations") or [],
        "graph_snaps": graphs_snap,
        "data_digests": data_digests,
        "graphs": graphs_out,
    }


def _edit_plot_gates(
    plot_out: Dict[str, Any],
    *,
    layer_is_2d: bool,
    layer_is_overlay: bool,
) -> List[Dict[str, str]]:
    reasons: List[Dict[str, str]] = []
    if not layer_is_2d or layer_is_overlay:
        reasons.append(
            {
                "code": "ERR_LAYER_NOT_2D_CARTESIAN",
                "detail": "Layer is not a 2D Cartesian data layer (3D/ternary/polar/overlay layers are not editable in v1).",
            }
        )
    kind = str(plot_out.get("kind") or "unknown")
    if kind == "unknown":
        reasons.append({"code": "ERR_PLOT_KIND_UNKNOWN", "detail": "Curve type could not be read from the plot theme."})
    elif kind != "line":
        reasons.append(
            {
                "code": "ERR_PLOT_NOT_LINE",
                "detail": f"Only plain line plots are editable; this curve is '{kind}'.",
            }
        )
    if bool(plot_out.get("is_error_bar")):
        reasons.append({"code": "ERR_PLOT_ERROR_BAR", "detail": "Error-bar plot objects are not editable."})
    unknown = [k for k in ("line_color", "line_width_pt", "group_state", "colorinc", "colormap") if plot_out.get(k) is None]
    if unknown:
        reasons.append(
            {
                "code": "ERR_PLOT_READBACK_UNKNOWN",
                "detail": f"Unreadable style/state properties: {', '.join(unknown)}; modification disabled for safety.",
            }
        )
    group_state = plot_out.get("group_state")
    if isinstance(group_state, int) and group_state != 0:
        reasons.append(
            {
                "code": "ERR_PLOT_GROUPED",
                "detail": f"Plot is part of a plot group (group_state={group_state}); grouped properties are linked.",
            }
        )
    colorinc = plot_out.get("colorinc")
    if isinstance(colorinc, int) and colorinc != 0:
        reasons.append(
            {
                "code": "ERR_PLOT_COLOR_INCREMENT",
                "detail": f"Plot uses color increment/point-wise coloring (colorinc={colorinc}).",
            }
        )
    cmap = plot_out.get("colormap")
    if isinstance(cmap, str) and cmap.strip() and cmap.strip().lower() != "classic":
        reasons.append(
            {
                "code": "ERR_PLOT_COLOR_MAPPED",
                "detail": f"Plot carries a non-default color list/map ('{cmap}').",
            }
        )
    if plot_out.get("theme_line_color_int") is None:
        reasons.append(
            {
                "code": "ERR_PLOT_COLOR_NOT_SOLID",
                "detail": "Line color is not a direct solid RGB value (color-list or group driven).",
            }
        )
    elif isinstance(plot_out.get("line_color"), str) and plot_out.get("solid_color_hex"):
        try:
            if ot.normalize_hex(plot_out["line_color"]) != plot_out["solid_color_hex"]:
                reasons.append(
                    {
                        "code": "ERR_PLOT_COLOR_MISMATCH",
                        "detail": (
                            f"Solid line color {plot_out['line_color']} disagrees with theme Line.Color "
                            f"{plot_out['solid_color_hex']}."
                        ),
                    }
                )
        except Exception:
            reasons.append(
                {
                    "code": "ERR_PLOT_COLOR_UNREADABLE",
                    "detail": "Line color could not be normalized for verification.",
                }
            )
    if (
        str(plot_out.get("binding_status") or "") != "ok"
        or str(plot_out.get("data_kind") or "") != "worksheet"
        or bool(plot_out.get("broken"))
        or not plot_out.get("book")
        or not plot_out.get("y_col")
        or plot_out.get("fixed_row_window") is not None
    ):
        reasons.append(
            {
                "code": "ERR_PLOT_BINDING_UNKNOWN",
                "detail": "Curve binding is not a simple full-column worksheet binding to one Y column.",
            }
        )
    src = plot_out.get("source_column") or {}
    if (
        str(src.get("formula") or "").strip()
        or bool(src.get("has_cell_formula"))
        or bool(src.get("locked_by_op"))
        or bool(src.get("connector_locked"))
    ):
        reasons.append(
            {
                "code": "ERR_PLOT_SOURCE_FORMULA_OR_LOCKED",
                "detail": "Source Y column has a formula, cell formula, operation lock, or Data Connector lock.",
            }
        )
    return reasons


def _edit_build_inventory(revision: str, capture: Dict[str, Any], *, scope_token: str = "") -> Dict[str, Any]:
    """Normalize a raw capture into the revision inventory (pages/layers/plots + scoped refs + digests)."""
    wbs = capture.get("workbooks") or {}
    col_index: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for bname, wb_rec in wbs.items():
        for sname, sh_rec in ((wb_rec or {}).get("sheets") or {}).items():
            for col in (sh_rec or {}).get("columns") or []:
                col_index[(str(bname), str(sname), str(col.get("short_name") or ""))] = col
    ref_prefix = f"{scope_token}-{revision}" if scope_token else revision
    refs: Dict[str, Dict[str, Any]] = {}
    pages_out: List[Dict[str, Any]] = []
    for page in capture.get("graphs") or []:
        pidx = int(page.get("page_index") or 0)
        p_ref = f"{ref_prefix}-g{pidx}"
        page_short = str(page.get("short_name") or "")
        page_long = str(page.get("long_name") or "")
        layers_out: List[Dict[str, Any]] = []
        refs[p_ref] = {
            "kind": "page",
            "scope_token": scope_token,
            "revision": revision,
            "page_index": pidx,
            "short_name": page_short,
            "long_name": page_long,
        }
        for layer in page.get("layers") or []:
            lnum = int(layer.get("layer_num") or 0)
            bindings = layer.get("plots_binding") or []
            styles = layer.get("plots_style") or []
            lives = layer.get("plots_live") or []
            legend = layer.get("legend") if isinstance(layer.get("legend"), dict) else {}
            legend_raw = str(legend.get("raw_text") or "")
            plots_out: List[Dict[str, Any]] = []
            n_plots = max(len(bindings), len(styles), len(lives))
            for i in range(n_plots):
                b = bindings[i] if i < len(bindings) and isinstance(bindings[i], dict) else {}
                s = styles[i] if i < len(styles) and isinstance(styles[i], dict) else {}
                lv = lives[i] if i < len(lives) and isinstance(lives[i], dict) else {}
                pnum = i + 1
                pref = f"{p_ref}-l{lnum}-p{pnum}"
                book = str(b.get("book") or "")
                sheet = str(b.get("sheet") or "")
                y_col = str(b.get("y_col") or "")
                x_col = str(b.get("x_col") or "")
                col_rec = col_index.get((book, sheet, y_col)) or {}
                src_prot = {
                    "book": book,
                    "sheet": sheet,
                    "y_col": y_col,
                    "formula": str(col_rec.get("formula") or ""),
                    "has_cell_formula": bool(col_rec.get("has_cell_formula")),
                    "locked_by_op": bool(col_rec.get("locked_by_op")),
                    "connector_locked": bool(col_rec.get("connector_locked")),
                }
                line_color = s.get("line_color") if isinstance(s.get("line_color"), str) else None
                line_w = s.get("line_width_pt")
                if not isinstance(line_w, (int, float)) or isinstance(line_w, bool):
                    line_w = None
                live_color = lv.get("color_rgb") if isinstance(lv.get("color_rgb"), str) else None
                if line_color is None and live_color is not None:
                    line_color = live_color
                dataset_name = str(b.get("dataset_name") or b.get("name") or "")
                range_string = str(b.get("range_string") or "")
                binding_fp = _edit_compute_binding_fingerprint(
                    page_short=page_short,
                    layer_num=lnum,
                    plot_num=pnum,
                    range_string=range_string,
                    book=book,
                    sheet=sheet,
                    x_col=x_col,
                    y_col=y_col,
                    dataset_name=dataset_name,
                )
                plot_out: Dict[str, Any] = {
                    "plot_num": pnum,
                    "ref": pref,
                    "name": b.get("name"),
                    "dataset_name": dataset_name,
                    "kind": lv.get("kind") or "unknown",
                    "theme_nodes": lv.get("theme_nodes") or [],
                    "plot_type_code": b.get("plot_type_code"),
                    "plot_type_known": bool(b.get("plot_type_code")),
                    "range_string": range_string,
                    "range_with_rows": str(b.get("range_with_rows") or ""),
                    "binding_fingerprint": binding_fp,
                    "book": book,
                    "sheet": sheet,
                    "x_col": x_col,
                    "y_col": y_col,
                    "err_cols": b.get("err_cols") or [],
                    "fixed_row_window": b.get("fixed_row_window"),
                    "data_kind": b.get("data_kind"),
                    "binding_status": b.get("binding_status"),
                    "broken": bool(b.get("broken")),
                    "is_error_bar": bool(b.get("is_error_bar")),
                    "valid_point_count": b.get("valid_point_count"),
                    "x_data_bounds": b.get("x_data_bounds"),
                    "y_data_bounds": b.get("y_data_bounds"),
                    "line_color": line_color,
                    "line_width_pt": line_w,
                    "line_width_raw_units": (round(float(line_w) * 500.0, 3) if line_w is not None else None),
                    "x_long_name": str(col_index.get((book, sheet, x_col), {}).get("long_name") or ""),
                    "y_long_name": str(col_rec.get("long_name") or ""),
                    "primary_color": s.get("primary_color"),
                    "fill_color": s.get("fill_color"),
                    "border_color": s.get("border_color"),
                    "shading_mode": s.get("shading_mode"),
                    "line_style_code": s.get("line_style_code"),
                    "symbol_code": s.get("symbol_code"),
                    "symbol_size_pt": s.get("symbol_size_pt"),
                    "group_state": lv.get("group_state"),
                    "colorinc": lv.get("colorinc"),
                    "colormap": lv.get("colormap"),
                    "theme_line_color_int": lv.get("theme_line_color_int"),
                    "solid_color_hex": lv.get("solid_color_hex"),
                    "legend_swatch": (f"\\l({pnum})" in legend_raw),
                    "source_column": src_prot,
                }
                reasons = _edit_plot_gates(
                    plot_out,
                    layer_is_2d=bool(layer.get("is_2d_cartesian")),
                    layer_is_overlay=bool(layer.get("is_typography_overlay")),
                )
                if (
                    str(layer.get("x_scale") or "linear").strip().lower() != "linear"
                    or str(layer.get("y_scale") or "linear").strip().lower() != "linear"
                ):
                    reasons.append(
                        {
                            "code": "ERR_LAYER_AXIS_NONLINEAR",
                            "detail": "Logarithmic or custom axis scales are not editable in v1 (pixel localization assumes linear axes).",
                        }
                    )
                plot_out["editable"] = len(reasons) == 0
                plot_out["reject_reasons"] = reasons
                plots_out.append(plot_out)
                refs[pref] = {
                    "kind": "plot",
                    "scope_token": scope_token,
                    "revision": revision,
                    "page_index": pidx,
                    "page_short_name": page_short,
                    "page_long_name": page_long,
                    "layer_num": lnum,
                    "plot_num": pnum,
                    "dataset_name": dataset_name,
                    "binding_fingerprint": binding_fp,
                    "range_string": range_string,
                    "line_color": line_color,
                    "line_width_pt": line_w,
                    "editable": bool(plot_out["editable"]),
                    "reject_reasons": [r["code"] for r in reasons],
                }
            layers_out.append(
                {
                    "layer_num": lnum,
                    "is_2d_cartesian": bool(layer.get("is_2d_cartesian")),
                    "is_typography_overlay": bool(layer.get("is_typography_overlay")),
                    "plot_count": int(layer.get("plot_count") or n_plots),
                    "rect_page_pct": layer.get("rect_page_pct"),
                    "rect_in": layer.get("rect_in"),
                    "axis_titles": layer.get("axis_titles") or {},
                    "legend": legend,
                    "visual_objects": layer.get("visual_objects") or [],
                    "axes": layer.get("axes") or {},
                    "xlim": layer.get("xlim") or [],
                    "ylim": layer.get("ylim") or [],
                    "x_scale": layer.get("x_scale") or "linear",
                    "y_scale": layer.get("y_scale") or "linear",
                    "x_invert": bool(layer.get("x_invert")),
                    "y_invert": bool(layer.get("y_invert")),
                    "plots": plots_out,
                }
            )
        pages_out.append(
            {
                "page_index": pidx,
                "ref": p_ref,
                "short_name": page_short,
                "long_name": page_long,
                "pe_folder": str(page.get("pe_folder") or "/"),
                "width_in": page.get("width_in"),
                "height_in": page.get("height_in"),
                "layer_count": len(layers_out),
                "layers": layers_out,
            }
        )
    inv: Dict[str, Any] = {
        "schema_version": EDIT_INVENTORY_SCHEMA,
        "scope_token": scope_token,
        "revision": revision,
        "index_bases": {
            "page_index": 1,
            "layer_num": 1,
            "plot_num": 1,
            "note": "page_index follows PE BFS order; layer_num and plot_num are 1-based LabTalk indices.",
        },
        "pages": pages_out,
        "refs": refs,
        "data_digests": capture.get("data_digests") or {},
        "workbooks": wbs,
        "operations": capture.get("operations") or [],
    }
    inv["content_sha256"] = _edit_sha(_edit_comparable(inv))
    return inv


def _edit_comparable(inv: Dict[str, Any]) -> Dict[str, Any]:
    pages: Dict[str, Any] = {}
    for p in inv.get("pages") or []:
        layers: Dict[str, Any] = {}
        for ly in p.get("layers") or []:
            plots: Dict[str, Any] = {}
            for pl in ly.get("plots") or []:
                plots[str(pl.get("plot_num"))] = {k: pl.get(k) for k in _EDIT_DIFF_PLOT_KEYS}
            lay_cmp = {k: ly.get(k) for k in _EDIT_DIFF_LAYER_KEYS}
            lay_cmp["plots"] = plots
            layers[str(ly.get("layer_num"))] = lay_cmp
        page_cmp = {k: p.get(k) for k in _EDIT_DIFF_PAGE_KEYS}
        page_cmp["layers"] = layers
        pages[str(p.get("page_index"))] = page_cmp
    return {
        "pages": pages,
        "data": inv.get("data_digests") or {},
        "operations": inv.get("operations") or [],
    }


def _edit_deep_diff(a: Any, b: Any, path: str, out: List[Dict[str, Any]], float_tol: float = 1e-9) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a.keys()) | set(b.keys())):
            sub = f"{path}.{k}" if path else str(k)
            if k not in a:
                out.append({"path": sub, "base": None, "candidate": b[k]})
            elif k not in b:
                out.append({"path": sub, "base": a[k], "candidate": None})
            else:
                _edit_deep_diff(a[k], b[k], sub, out, float_tol=float_tol)
        return
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append({"path": path, "base": f"<len {len(a)}>", "candidate": f"<len {len(b)}>"})
        for i in range(min(len(a), len(b))):
            _edit_deep_diff(a[i], b[i], f"{path}[{i}]", out, float_tol=float_tol)
        return
    if isinstance(a, bool) != isinstance(b, bool):
        out.append({"path": path, "base": a, "candidate": b})
        return
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        if math.isfinite(float(a)) and math.isfinite(float(b)):
            try:
                if math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=float_tol):
                    return
            except Exception:
                pass
    if a != b:
        out.append({"path": path, "base": a, "candidate": b})


def _edit_diff_inventories(base_inv: Dict[str, Any], cand_inv: Dict[str, Any]) -> List[Dict[str, Any]]:
    diffs: List[Dict[str, Any]] = []
    _edit_deep_diff(_edit_comparable(base_inv), _edit_comparable(cand_inv), "", diffs)
    return diffs


def _edit_parse_plot_diff_path(path: str) -> Optional[Tuple[int, int, int, str]]:
    m = re.fullmatch(r"pages\.(\d+)\.layers\.(\d+)\.plots\.(\d+)\.([A-Za-z0-9_]+)", str(path))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)


def _edit_expected_target_diff_values(plan: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for ch in plan.get("changes") or []:
        prop = str(ch.get("property") or "")
        val = ch.get("value")
        if prop == "line_color":
            out["line_color"] = val
            out["primary_color"] = val
        elif prop == "line_width_pt":
            out["line_width_pt"] = val
            out["line_width_raw_units"] = round(float(val) * 500.0, 3)
    return out


def _edit_diff_allowed(diff_item: Dict[str, Any], plan: Dict[str, Any], target_meta: Dict[str, Any]) -> bool:
    parsed = _edit_parse_plot_diff_path(str(diff_item.get("path") or ""))
    if parsed is None:
        return False
    p_idx, l_num, p_num, field = parsed
    if (p_idx, l_num, p_num) != (
        int(target_meta.get("page_index") or 0),
        int(target_meta.get("layer_num") or 0),
        int(target_meta.get("plot_num") or 0),
    ):
        return False
    exp = _edit_expected_target_diff_values(plan)
    if field not in exp:
        return False
    cand = diff_item.get("candidate")
    want = exp[field]
    if isinstance(want, (int, float)) and isinstance(cand, (int, float)) and not isinstance(cand, bool):
        return math.isclose(float(cand), float(want), rel_tol=0.0, abs_tol=0.02)
    return cand == want


def _edit_normalize_hex(raw: Any, field: str, *, allow_pure_black: bool = False) -> Tuple[Optional[str], Optional[str]]:
    if not isinstance(raw, str) or not _EDIT_HEX_RE.fullmatch(raw.strip()):
        return None, f"ERR_INVALID_COLOR: '{field}' must be a '#RRGGBB' hex string, got {raw!r}."
    norm = ot.normalize_hex(raw.strip())
    if norm == "#000000" and not allow_pure_black:
        return None, (
            "ERR_UNSUPPORTED_COLOR: Target pure black (#000000) is remapped to #010101 by hex_to_origin_rgb_int, "
            "so it cannot round-trip; pick #000001..#FFFFFF."
        )
    return norm, None


def _edit_number_pt(raw: Any, field: str) -> Tuple[Optional[float], Optional[str]]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, f"ERR_INVALID_NUMBER: '{field}' must be a number (pt), got {raw!r}."
    fv = float(raw)
    if not math.isfinite(fv):
        return None, f"ERR_INVALID_NUMBER: '{field}' must be finite, got {raw!r}."
    if fv < _EDIT_LINE_WIDTH_MIN_PT or fv > _EDIT_LINE_WIDTH_MAX_PT:
        return None, (
            f"ERR_OUT_OF_RANGE: '{field}'={fv} pt is outside the supported range "
            f"[{_EDIT_LINE_WIDTH_MIN_PT}, {_EDIT_LINE_WIDTH_MAX_PT}] pt."
        )
    if abs(fv * 500.0 - round(fv * 500.0)) > 1e-6:
        return None, (
            f"ERR_OUT_OF_RANGE: '{field}'={fv} pt is not representable in Origin's 1/500 pt line-width steps."
        )
    return round(fv, 4), None


def _edit_validate_changes(
    raw_changes: Any,
    target_ref: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Validate & normalize a change list against a revision-scoped target ref. Returns (changes, error)."""
    if not isinstance(raw_changes, list) or not raw_changes:
        return [], {
            "code": "ERR_INVALID_CHANGES",
            "detail": "'changes' must be a non-empty array of change objects.",
        }
    allowed_keys = {"property", "expected", "value"}
    norm: List[Dict[str, Any]] = []
    seen_props: set[str] = set()
    for idx, ch in enumerate(raw_changes):
        if not isinstance(ch, dict):
            return [], {"code": "ERR_INVALID_CHANGES", "detail": f"changes[{idx}] must be an object."}
        unknown = sorted(set(ch.keys()) - allowed_keys)
        if unknown:
            return [], {
                "code": "ERR_UNKNOWN_FIELD",
                "detail": f"changes[{idx}] has unknown field(s): {', '.join(unknown)}.",
            }
        missing = sorted(allowed_keys - set(ch.keys()))
        if missing:
            return [], {
                "code": "ERR_MISSING_FIELD",
                "detail": f"changes[{idx}] is missing required field(s): {', '.join(missing)}.",
            }
        prop = ch.get("property")
        if prop not in _EDIT_ALLOWED_PROPERTIES:
            return [], {
                "code": "ERR_UNSUPPORTED_PROPERTY",
                "detail": f"Unsupported property {prop!r}; allowed: {', '.join(_EDIT_ALLOWED_PROPERTIES)}.",
            }
        if prop in seen_props:
            return [], {"code": "ERR_DUPLICATE_CHANGE", "detail": f"Property {prop!r} appears more than once."}
        seen_props.add(str(prop))
        if prop == "line_color":
            exp_n, err_e = _edit_normalize_hex(ch.get("expected"), "expected", allow_pure_black=True)
            if err_e:
                return [], {"code": err_e.split(":", 1)[0], "detail": err_e}
            val_n, err_v = _edit_normalize_hex(ch.get("value"), "value", allow_pure_black=False)
            if err_v:
                return [], {"code": err_v.split(":", 1)[0], "detail": err_v}
            assert exp_n is not None and val_n is not None
            if exp_n == val_n:
                return [], {"code": "ERR_NO_OP", "detail": "line_color expected value equals requested value (no-op)."}
            observed = target_ref.get("line_color")
            if not isinstance(observed, str) or ot.normalize_hex(observed) != exp_n:
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"line_color expected={exp_n} does not match the inspected value "
                        f"{observed if observed is not None else 'unknown'} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "line_color", "expected": exp_n, "value": val_n})
        else:
            exp_w, err_we = _edit_number_pt(ch.get("expected"), "expected")
            if err_we:
                return [], {"code": err_we.split(":", 1)[0], "detail": err_we}
            val_w, err_wv = _edit_number_pt(ch.get("value"), "value")
            if err_wv:
                return [], {"code": err_wv.split(":", 1)[0], "detail": err_wv}
            assert exp_w is not None and val_w is not None
            if math.isclose(exp_w, val_w, rel_tol=0.0, abs_tol=1e-9):
                return [], {"code": "ERR_NO_OP", "detail": "line_width_pt expected value equals requested value (no-op)."}
            observed_w = target_ref.get("line_width_pt")
            if not isinstance(observed_w, (int, float)) or isinstance(observed_w, bool) or abs(float(observed_w) - exp_w) > 0.005:
                return [], {
                    "code": "ERR_EXPECTED_VALUE_MISMATCH",
                    "detail": (
                        f"line_width_pt expected={exp_w} does not match the inspected value "
                        f"{observed_w if observed_w is not None else 'unknown'} of {target_ref.get('ref')}."
                    ),
                }
            norm.append({"property": "line_width_pt", "expected": exp_w, "value": val_w})
    return norm, None


def _edit_find_plot_entry(inventory: Dict[str, Any], ref_rec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for p in inventory.get("pages") or []:
        if int(p.get("page_index") or 0) != int(ref_rec.get("page_index") or 0):
            continue
        for ly in p.get("layers") or []:
            if int(ly.get("layer_num") or 0) != int(ref_rec.get("layer_num") or 0):
                continue
            for pl in ly.get("plots") or []:
                if int(pl.get("plot_num") or 0) == int(ref_rec.get("plot_num") or 0):
                    return pl
    return None


def _edit_find_layer_entry(inventory: Dict[str, Any], page_index: int, layer_num: int) -> Optional[Dict[str, Any]]:
    for p in inventory.get("pages") or []:
        if int(p.get("page_index") or 0) != int(page_index):
            continue
        for ly in p.get("layers") or []:
            if int(ly.get("layer_num") or 0) == int(layer_num):
                return ly
    return None


def _edit_plan_target_from_ref(inventory: Dict[str, Any], target_ref: str) -> Optional[Dict[str, Any]]:
    rec = (inventory.get("refs") or {}).get(target_ref)
    if not isinstance(rec, dict) or rec.get("kind") != "plot":
        return None
    plot = _edit_find_plot_entry(inventory, rec)
    if plot is None:
        return None
    return {
        "ref": target_ref,
        "revision": rec.get("revision"),
        "page_index": rec.get("page_index"),
        "page_short_name": rec.get("page_short_name"),
        "page_long_name": rec.get("page_long_name"),
        "layer_num": rec.get("layer_num"),
        "plot_num": rec.get("plot_num"),
        "dataset_name": rec.get("dataset_name"),
        "kind": plot.get("kind"),
        "binding_fingerprint": rec.get("binding_fingerprint"),
        "range_string": rec.get("range_string"),
        "book": plot.get("book"),
        "sheet": plot.get("sheet"),
        "x_col": plot.get("x_col"),
        "y_col": plot.get("y_col"),
        "line_color": plot.get("line_color"),
        "line_width_pt": plot.get("line_width_pt"),
        "group_state": plot.get("group_state"),
        "colorinc": plot.get("colorinc"),
        "colormap": plot.get("colormap"),
        "editable": bool(plot.get("editable")),
        "reject_reasons": plot.get("reject_reasons") or [],
    }


def _edit_export_previews(op: Any, graphs: Sequence[Dict[str, Any]], out_dir: Path) -> Dict[str, Dict[str, Any]]:
    """Export fixed-parameter before/after thumbnails (`<=960 px` QA JPEG + full page PNG) for each graph page."""
    prev_dir = Path(out_dir) / "previews"
    prev_dir.mkdir(parents=True, exist_ok=True)
    previews: Dict[str, Dict[str, Any]] = {}
    for pg in graphs:
        gname = str(pg.get("short_name") or "")
        if not gname:
            continue
        pidx = int(pg.get("page_index") or 0)
        gp = _edit_find_graph(op, gname, str(pg.get("pe_folder") or ""))
        if gp is None:
            previews[gname] = {"error": "graph page not found in live session", "page_index": pidx}
            continue
        stem = f"{pidx:02d}_{_sanitize_file_stem(gname, default=_EDIT_PREVIEW_STEM_FALLBACK)}"
        try:
            figs = ob.export_origin_publication_figures(
                op,
                gp,
                prev_dir,
                stem,
                width_in=0.0,
                make_qa_preview=True,
                export_pdf=False,
                tif_dpi=300,
                margin_mode=2,
                export_tif=False,
                export_png=True,
                prepare_page="preserve",
                qa_jpeg_quality=80,
            )
        except Exception as exc:
            previews[gname] = {"error": f"preview export failed: {exc}", "page_index": pidx}
            continue
        rec: Dict[str, Any] = {"page_index": pidx}
        pv_jpg = figs.get("qa_preview_jpg")
        if pv_jpg and Path(pv_jpg).is_file():
            p_jpg = Path(pv_jpg)
            rec["preview_rel"] = p_jpg.relative_to(out_dir).as_posix()
            rec["preview_sha256"] = tc.sha256_file(p_jpg)
        else:
            rec["error"] = "QA preview JPEG was not produced"
        png_p = figs.get("png")
        if png_p and Path(png_p).is_file():
            p_png = Path(png_p)
            rec["png_rel"] = p_png.relative_to(out_dir).as_posix()
            rec["png_sha256"] = tc.sha256_file(p_png)
        previews[gname] = rec
    return previews


def _edit_build_manifest(
    revision: str,
    *,
    kind: str,
    parent: Optional[str],
    ws: Dict[str, Any],
    inventory: Dict[str, Any],
    previews: Dict[str, Any],
    edit_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    src = ws.get("source") or {}
    manifest: Dict[str, Any] = {
        "schema_version": 1,
        "revision": revision,
        "kind": kind,
        "parent": parent,
        "created_at": _edit_now_iso(),
        "source": {"path": src.get("path"), "sha256": src.get("sha256")},
        "inventory": inventory,
        "previews": previews,
        "binding_digest": _edit_sha(
            {r: e.get("binding_fingerprint") for r, e in (inventory.get("refs") or {}).items() if e.get("kind") == "plot"}
        ),
    }
    if edit_info:
        manifest["edit"] = edit_info
    return manifest


def _edit_compact_plot(pl: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "ref": pl.get("ref"),
        "plot_num": pl.get("plot_num"),
        "kind": pl.get("kind"),
        "dataset_name": pl.get("dataset_name"),
        "y_long_name": pl.get("y_long_name"),
        "x_long_name": pl.get("x_long_name"),
        "source": {
            "book": pl.get("book"),
            "sheet": pl.get("sheet"),
            "x_col": pl.get("x_col"),
            "y_col": pl.get("y_col"),
            "range_string": pl.get("range_string"),
            "binding_status": pl.get("binding_status"),
            "binding_fingerprint": pl.get("binding_fingerprint"),
        },
        "line_color": pl.get("line_color"),
        "line_width_pt": pl.get("line_width_pt"),
        "line_width_unit": "pt (Origin LabTalk set -w uses 1/500 pt steps)",
        "group_state": pl.get("group_state"),
        "colorinc": pl.get("colorinc"),
        "colormap": pl.get("colormap"),
        "editable": bool(pl.get("editable")),
        "reject_reasons": pl.get("reject_reasons") or [],
    }


def _edit_preview_payload(ws_root: Path, revision: str, page: Dict[str, Any], pv: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "page_index": page.get("page_index"),
        "page_short_name": page.get("short_name"),
        "page_long_name": page.get("long_name"),
        "available": False,
    }
    rel = pv.get("preview_rel") if isinstance(pv, dict) else None
    if rel:
        ws_rel = f"revisions/{revision}/{rel}"
        try:
            p_abs = pio.edit_ws_member_path(ws_root, ws_rel)
        except Exception:
            p_abs = None
        if p_abs is not None and p_abs.is_file():
            out.update(
                {
                    "available": True,
                    "preview_rel": ws_rel,
                    "preview_path": str(p_abs),
                    "preview_sha256": pv.get("preview_sha256"),
                }
            )
    return out


def _edit_build_inspect_payload(
    ws_root: Path,
    ws: Dict[str, Any],
    manifest: Dict[str, Any],
    *,
    inspected_fresh: bool,
    source_unchanged: bool,
) -> Dict[str, Any]:
    rev = str(manifest.get("revision") or ws.get("current_revision") or "")
    inv = manifest.get("inventory") or {}
    previews = manifest.get("previews") or {}
    pages_view: List[Dict[str, Any]] = []
    objects: List[Dict[str, Any]] = []
    for p in inv.get("pages") or []:
        pv = _edit_preview_payload(ws_root, rev, p, previews.get(p.get("short_name")) or {})
        layers_view: List[Dict[str, Any]] = []
        for ly in p.get("layers") or []:
            legend = ly.get("legend") if isinstance(ly.get("legend"), dict) else {}
            plots_view: List[Dict[str, Any]] = []
            for pl in ly.get("plots") or []:
                cp = _edit_compact_plot(pl)
                plots_view.append(cp)
                objects.append(
                    {
                        "ref": cp["ref"],
                        "kind": "plot",
                        "page_short_name": p.get("short_name"),
                        "page_long_name": p.get("long_name"),
                        "layer_num": ly.get("layer_num"),
                        "plot_num": pl.get("plot_num"),
                        "display_name": pl.get("y_long_name") or pl.get("dataset_name"),
                        "curve_kind": pl.get("kind"),
                        "line_color": pl.get("line_color"),
                        "editable": cp["editable"],
                        "reject_reasons": cp["reject_reasons"],
                    }
                )
            layers_view.append(
                {
                    "layer_num": ly.get("layer_num"),
                    "is_2d_cartesian": ly.get("is_2d_cartesian"),
                    "is_typography_overlay": ly.get("is_typography_overlay"),
                    "plot_count": ly.get("plot_count"),
                    "xlim": ly.get("xlim"),
                    "ylim": ly.get("ylim"),
                    "legend": {
                        "show": legend.get("show"),
                        "plain_text": legend.get("plain_text"),
                        "raw_text": legend.get("raw_text"),
                    },
                    "plots": plots_view,
                }
            )
        pages_view.append(
            {
                "ref": p.get("ref"),
                "page_index": p.get("page_index"),
                "short_name": p.get("short_name"),
                "long_name": p.get("long_name"),
                "pe_folder": p.get("pe_folder"),
                "width_in": p.get("width_in"),
                "height_in": p.get("height_in"),
                "layer_count": p.get("layer_count"),
                "preview": pv,
                "layers": layers_view,
            }
        )
    workbooks_view: List[Dict[str, Any]] = []
    for bname, wb_rec in (inv.get("workbooks") or {}).items():
        for sname, sh_rec in ((wb_rec or {}).get("sheets") or {}).items():
            cols = []
            for col in (sh_rec or {}).get("columns") or []:
                cols.append(
                    {
                        "short_name": col.get("short_name"),
                        "long_name": col.get("long_name"),
                        "units": col.get("units"),
                        "designation": col.get("designation"),
                        "formula": col.get("formula"),
                        "has_cell_formula": col.get("has_cell_formula"),
                        "locked_by_op": col.get("locked_by_op"),
                        "connector_locked": col.get("connector_locked"),
                        "row_count": col.get("row_count"),
                    }
                )
            workbooks_view.append({"book": bname, "sheet": sname, "columns": cols})
    revisions_view = {
        rid: {
            "parent": rec.get("parent"),
            "kind": rec.get("kind"),
            "created_at": rec.get("created_at"),
            "project_rel": rec.get("project_rel"),
            "project_sha256": rec.get("project_sha256"),
        }
        for rid, rec in (ws.get("revisions") or {}).items()
    }
    return {
        "status": "success",
        "execution_mode": "origin_native",
        "workspace_id": ws.get("workspace_id"),
        "workspace_path": str(ws_root),
        "source": {
            "path": (ws.get("source") or {}).get("path"),
            "sha256": (ws.get("source") or {}).get("sha256"),
            "unchanged_since_inspection": bool(source_unchanged),
        },
        "revision": rev,
        "current_revision": ws.get("current_revision"),
        "revisions": revisions_view,
        "inspected_fresh": bool(inspected_fresh),
        "index_bases": inv.get("index_bases"),
        "pages": pages_view,
        "objects": objects,
        "workbooks": workbooks_view,
        "selection_policy": (
            "Display names and colors only help filtering. Object refs are revision-scoped; multiple objects may match "
            "a name/color description, in which case list the candidates for the user instead of choosing one."
        ),
    }


def inspect_edit_project(
    project_path: str | Path,
    workspace_dir: str | Path,
    *,
    workspace_id: Optional[str] = None,
    timeout_sec: float = 5.0,
) -> Dict[str, Any]:
    """Copy-first inspection of a user Origin project into a workspace revision `r0` (read-only on the source)."""
    src = pio.assert_no_symlink_lineage(project_path, label="source_project")
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    if not src.is_file():
        raise FileNotFoundError(f"ERR_SOURCE_NOT_FOUND: Origin project not found: {src}")
    if src.suffix.lower() not in (".opju", ".opj"):
        raise ValueError(f"ERR_SOURCE_NOT_FOUND: Expected .opju or .opj project, got '{src.suffix}' for '{src}'.")
    if not (ws_root / "workspace.json").is_file():
        pio.edit_ws_create(ws_root, src, workspace_id=workspace_id)
    with pio.edit_ws_lock(ws_root, timeout_sec=timeout_sec):
        ws = pio.edit_ws_load(ws_root, verify_files=False)
        ws, _recovered_r0 = pio.edit_ws_recover_pending_r0(ws_root, ws)
        cur_pre = ws.get("current_revision")
        if cur_pre:
            ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[cur_pre])
        src_rec = ws.get("source") or {}
        recorded_path = str(src_rec.get("path") or "")
        if recorded_path and os.path.normcase(str(Path(recorded_path).resolve())) != os.path.normcase(str(src)):
            raise ValueError(
                f"ERR_WORKSPACE_SOURCE_MISMATCH: Workspace '{ws.get('workspace_id')}' is bound to source "
                f"'{recorded_path}', not '{src}'. Use a new workspace directory for a different project."
            )
        recorded_sha = str(src_rec.get("sha256") or "")
        live_sha = tc.sha256_file(src)
        cur = ws.get("current_revision")
        if cur and cur in (ws.get("revisions") or {}):
            if recorded_sha and live_sha != recorded_sha:
                raise ValueError(
                    f"ERR_SOURCE_CHANGED: Source project changed since it was inspected "
                    f"(recorded {recorded_sha[:12]}..., live {live_sha[:12]}...). "
                    "Use a new workspace to inspect the updated file."
                )
            manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, cur)
            expected_scope = _edit_workspace_scope_token(ws, ws_root)
            inv_scope = str((manifest.get("inventory") or {}).get("scope_token") or "")
            if inv_scope != expected_scope:
                raise ValueError(
                    f"ERR_TARGET_SCOPE_MISMATCH: Existing workspace '{ws.get('workspace_id')}' has a legacy or "
                    f"incompatible scope ({inv_scope!r} != {expected_scope!r}); inspect the project into a fresh workspace."
                )
            return _edit_build_inspect_payload(ws_root, ws, manifest, inspected_fresh=False, source_unchanged=True)
        if ws.get("revisions"):
            raise ValueError("ERR_WORKSPACE_CORRUPT: workspace.json has revisions but no valid current_revision pointer.")

        pio.edit_ws_purge_staging(ws_root, "r0")
        staged_dir = pio.edit_ws_paths(ws_root)["staging"] / "r0"
        staged_dir.mkdir(parents=True, exist_ok=False)
        staged_proj = staged_dir / "project.opju"
        shutil.copy2(src, staged_proj)
        copied_sha = tc.sha256_file(staged_proj)
        if copied_sha != live_sha:
            pio.edit_ws_purge_staging(ws_root, "r0")
            raise RuntimeError("ERR_SOURCE_BUSY: Copy hash mismatch while staging the source project.")
        try:
            with _tracked_origin_session({"entered": False}) as op:
                ob.open_working_project(op, staged_proj, readonly=True)
                capture = _edit_capture_project_state(op, staged_dir, "r0")
                if not (capture.get("graphs") or []):
                    raise RuntimeError(
                        "ERR_NO_GRAPH_PAGES: The project contains no graph pages to inspect or edit."
                    )
                previews = _edit_export_previews(op, capture.get("graphs") or [], staged_dir)
        except Exception:
            pio.edit_ws_purge_staging(ws_root, "r0")
            raise
        inventory = _edit_build_inventory("r0", capture, scope_token=_edit_workspace_scope_token(ws, ws_root))
        manifest = _edit_build_manifest(
            "r0", kind="source_snapshot", parent=None, ws=ws, inventory=inventory, previews=previews
        )
        ws = pio.edit_ws_commit_revision(
            ws_root,
            ws,
            rev_id="r0",
            staged_project=staged_proj,
            manifest=manifest,
            kind="source_snapshot",
            parent=None,
            set_current=True,
        )
        return _edit_build_inspect_payload(ws_root, ws, manifest, inspected_fresh=True, source_unchanged=(tc.sha256_file(src) == live_sha))


def edit_preview_graph(workspace_dir: str | Path, revision: str, page_ref: str) -> Dict[str, Any]:
    """Return the stored thumbnail for one graph page of an existing revision (no COM, no mutation)."""
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    rev = pio.edit_ws_validate_revision_id(revision)
    ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[rev])
    manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, rev)
    inv = manifest.get("inventory") or {}
    refs = inv.get("refs") or {}
    ref = str(page_ref or "").strip()
    expected_scope = _edit_workspace_scope_token(ws, ws_root)
    inv_scope = str(inv.get("scope_token") or "")
    m_scope = re.match(r"^(w[0-9a-f]{8})-", ref)
    if m_scope and m_scope.group(1) != expected_scope:
        raise ValueError(
            f"ERR_TARGET_SCOPE_MISMATCH: Page ref '{ref}' belongs to a different workspace/source scope "
            f"(expected prefix '{expected_scope}-')."
        )
    if (not m_scope) and re.fullmatch(r"r\d+-g\d+(-l\d+-p\d+)?", ref):
        raise ValueError(
            f"ERR_TARGET_SCOPE_MISMATCH: Page ref '{ref}' lacks a workspace scope prefix "
            f"(expected '{expected_scope}-...')."
        )
    if inv_scope != expected_scope:
        raise ValueError(
            f"ERR_TARGET_SCOPE_MISMATCH: Revision {rev} inventory scope {inv_scope!r} is missing or does not match "
            f"workspace scope {expected_scope!r}; inspect the project into a fresh workspace."
        )
    page_idx: Optional[int] = None
    if ref in refs and isinstance(refs[ref], dict):
        page_idx = int(refs[ref].get("page_index") or 0) or None
    if page_idx is None:
        for p in inv.get("pages") or []:
            if str(p.get("short_name") or "").lower() == ref.lower():
                page_idx = int(p.get("page_index") or 0)
                break
    if page_idx is None:
        raise ValueError(
            f"ERR_PAGE_NOT_FOUND: '{page_ref}' is not a page/plot ref of revision {rev} or a page short name."
        )
    page = next((p for p in inv.get("pages") or [] if int(p.get("page_index") or 0) == page_idx), None)
    if page is None:
        raise ValueError(f"ERR_PAGE_NOT_FOUND: Page index {page_idx} is missing from revision {rev}.")
    pv = _edit_preview_payload(ws_root, rev, page, (manifest.get("previews") or {}).get(page.get("short_name")) or {})
    if not pv.get("available"):
        raise FileNotFoundError(
            f"ERR_PREVIEW_MISSING: No preview image recorded for page '{page.get('short_name')}' in revision {rev}."
        )
    return {
        "status": "success",
        "execution_mode": "offline_preview",
        "workspace_id": ws.get("workspace_id"),
        "revision": rev,
        "page_ref": page.get("ref"),
        "page_index": page.get("page_index"),
        "page_short_name": page.get("short_name"),
        "page_long_name": page.get("long_name"),
        "preview_rel": pv.get("preview_rel"),
        "preview_path": pv.get("preview_path"),
        "preview_sha256": pv.get("preview_sha256"),
        "image_included": False,
    }


def edit_plan_change(
    workspace_dir: str | Path,
    base_revision: str,
    target_ref: str,
    changes: Any,
    *,
    timeout_sec: float = 5.0,
) -> Dict[str, Any]:
    """Validate an edit request against a revision-scoped object ref and persist a bound edit plan (no COM, no writes)."""
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    base_rev = pio.edit_ws_validate_revision_id(base_revision)
    with pio.edit_ws_lock(ws_root, timeout_sec=timeout_sec):
        ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[base_rev])
        base_out: Dict[str, Any] = {
            "execution_mode": "offline_plan",
            "workspace_id": ws.get("workspace_id"),
            "base_revision": base_rev,
            "target_ref": target_ref,
            "current_revision": ws.get("current_revision"),
        }
        if base_rev not in (ws.get("revisions") or {}):
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_REVISION_MISSING",
                "detail": (
                    f"base_revision {base_rev!r} is not registered in this workspace "
                    f"(known revisions: {sorted((ws.get('revisions') or {}).keys())})."
                ),
            }
        manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, base_rev)
        if ws.get("current_revision") != base_rev:
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_PLAN_STALE",
                "detail": (
                    f"base_revision {base_rev} is not the current revision ({ws.get('current_revision')}); "
                    "refresh object refs with inspect-project."
                ),
            }
        inv = manifest.get("inventory") or {}
        refs = inv.get("refs") or {}
        ref_s = str(target_ref or "").strip()
        expected_scope = _edit_workspace_scope_token(ws, ws_root)
        inv_scope = str(inv.get("scope_token") or "")
        if inv_scope != expected_scope:
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_SCOPE_MISMATCH",
                "detail": (
                    f"Revision {base_rev} inventory scope {inv_scope!r} is missing or does not match workspace scope "
                    f"{expected_scope!r}; re-inspect the project into a fresh workspace."
                ),
            }
        m_scope = re.match(r"^(w[0-9a-f]{8})-", ref_s)
        if not m_scope or m_scope.group(1) != expected_scope:
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_SCOPE_MISMATCH",
                "detail": (
                    f"Object ref '{ref_s}' is not bound to this workspace/source scope "
                    f"(expected prefix '{expected_scope}-{base_rev}-...')."
                ),
            }
        if ref_s not in refs or not isinstance(refs.get(ref_s), dict):
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_NOT_FOUND",
                "detail": f"Object ref '{ref_s}' is unknown in revision {base_rev} (refs are workspace- and revision-scoped; index base is 1).",
            }
        if refs[ref_s].get("kind") != "plot":
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_NOT_EDITABLE",
                "detail": f"'{ref_s}' is a page ref, not an editable curve; use a plot ref like '{base_rev}-g2-l1-p2'.",
            }
        target = _edit_plan_target_from_ref(inv, ref_s)
        if target is None:
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_NOT_FOUND",
                "detail": f"Object ref '{ref_s}' could not be resolved against the revision inventory.",
            }
        if not target.get("editable"):
            reasons = target.get("reject_reasons") or []
            return {
                **base_out,
                "status": "rejected",
                "error_code": "ERR_TARGET_NOT_EDITABLE",
                "detail": "; ".join(f"{r.get('code')}: {r.get('detail')}" for r in reasons) or "Target is not editable.",
                "reasons": reasons,
                "target": target,
            }
        norm_changes, err = _edit_validate_changes(changes, target)
        if err is not None:
            return {
                **base_out,
                "status": "rejected",
                "error_code": err["code"],
                "detail": err["detail"],
                "target": target,
            }
        linked: List[Dict[str, Any]] = []
        layer_entry = _edit_find_layer_entry(inv, int(target["page_index"]), int(target["layer_num"])) or {}
        legend = layer_entry.get("legend") if isinstance(layer_entry.get("legend"), dict) else {}
        legend_raw = str(legend.get("raw_text") or "")
        for ch in norm_changes:
            if f"\\l({int(target['plot_num'])})" in legend_raw:
                linked.append(
                    {
                        "type": "legend_line_swatch",
                        "layer_num": target["layer_num"],
                        "plot_num": target["plot_num"],
                        "note": (
                            f"Legend line sample \\l({int(target['plot_num'])}) follows the plot style automatically; "
                            "legend text and position stay unchanged."
                        ),
                    }
                )
                break
        old_values = {ch["property"]: ch["expected"] for ch in norm_changes}
        new_values = {ch["property"]: ch["value"] for ch in norm_changes}
        digest_src = {
            "workspace_id": ws.get("workspace_id"),
            "base_revision": base_rev,
            "target_ref": ref_s,
            "binding_fingerprint": target.get("binding_fingerprint"),
            "changes": norm_changes,
        }
        digest = _edit_sha(digest_src)
        plan_id = "pl-" + digest[:16]
        plan: Dict[str, Any] = {
            "schema_version": EDIT_PLAN_SCHEMA,
            "plan_id": plan_id,
            "workspace_id": ws.get("workspace_id"),
            "workspace_path": str(ws_root),
            "base_revision": base_rev,
            "target_ref": ref_s,
            "target": target,
            "changes": norm_changes,
            "old_values": old_values,
            "new_values": new_values,
            "linked_objects": linked,
            "status": "ready",
            "created_at": _edit_now_iso(),
            "request_digest": digest,
        }
        plan_path = pio.edit_ws_save_plan(ws_root, plan)
        return {
            **base_out,
            "status": "success",
            "plan_id": plan_id,
            "plan_path": str(plan_path),
            "plan_digest": digest,
            "target": target,
            "changes": norm_changes,
            "old_values": old_values,
            "new_values": new_values,
            "linked_objects": linked,
        }


def _edit_apply_live_change(op: Any, gp: Any, layer_num: int, plot_num: int, change: Dict[str, Any]) -> None:
    ob.activate_layer(op, gp, layer_num)
    gl = gp[layer_num - 1]
    prop = str(change.get("property") or "")
    cmd = f"range __so_ed_rp = [{gp.name}]{int(layer_num)}!{int(plot_num)};"
    if prop == "line_color":
        cmd += f" set __so_ed_rp -c {int(ot.hex_to_origin_rgb_int(str(change['value'])))};"
    elif prop == "line_width_pt":
        cmd += f" set __so_ed_rp -w {int(round(float(change['value']) * 500.0))};"
    else:
        raise ValueError(f"ERR_UNSUPPORTED_PROPERTY: Unsupported edit property {prop!r}.")
    cmd += " del -v __so_ed_rp;"
    gl.lt_exec(cmd)


def _edit_verify_readback(plan: Dict[str, Any], style_rec: Dict[str, Any], live: Dict[str, Any]) -> Tuple[bool, List[Dict[str, Any]]]:
    checks: List[Dict[str, Any]] = []
    ok = True
    for ch in plan.get("changes") or []:
        prop = str(ch.get("property") or "")
        if prop == "line_color":
            got = style_rec.get("line_color") if isinstance(style_rec.get("line_color"), str) else live.get("color_rgb")
            good = isinstance(got, str) and ot.normalize_hex(got) == ch.get("value")
            checks.append({"property": "line_color", "expected": ch.get("value"), "observed": got, "ok": bool(good)})
        else:
            got = style_rec.get("line_width_pt")
            good = (
                isinstance(got, (int, float))
                and not isinstance(got, bool)
                and abs(float(got) - float(ch.get("value"))) <= 0.02
            )
            checks.append({"property": "line_width_pt", "expected": ch.get("value"), "observed": got, "ok": bool(good)})
        ok = ok and bool(good)
    return ok, checks


def _edit_target_applied(plan: Dict[str, Any], cand_inv: Dict[str, Any]) -> bool:
    target = plan.get("target") or {}
    found = None
    for p in cand_inv.get("pages") or []:
        if int(p.get("page_index") or 0) != int(target.get("page_index") or 0):
            continue
        for ly in p.get("layers") or []:
            if int(ly.get("layer_num") or 0) != int(target.get("layer_num") or 0):
                continue
            for pl in ly.get("plots") or []:
                if int(pl.get("plot_num") or 0) == int(target.get("plot_num") or 0):
                    found = pl
    if found is None:
        return False
    for ch in plan.get("changes") or []:
        prop = str(ch.get("property") or "")
        if prop == "line_color":
            got = found.get("line_color")
            if not isinstance(got, str) or ot.normalize_hex(got) != ch.get("value"):
                return False
        else:
            got = found.get("line_width_pt")
            if not isinstance(got, (int, float)) or abs(float(got) - float(ch.get("value"))) > 0.02:
                return False
    return True


def _edit_audit_reopened(
    cand_inv: Dict[str, Any],
    capture: Dict[str, Any],
    saved_path: str | Path,
    previews: Dict[str, Any],
) -> Dict[str, Any]:
    try:
        import validator as _val_mod

        audit_fn = getattr(_val_mod, "audit_rendered_deliverables", None)
    except Exception as exc:
        return {
            "passed": False,
            "status": "error",
            "blocking_errors": [{"code": "ERR_AUDIT_UNAVAILABLE", "detail": str(exc)}],
            "warnings": [],
            "warning_count": 0,
        }
    if not callable(audit_fn):
        return {
            "passed": False,
            "status": "error",
            "blocking_errors": [{"code": "ERR_AUDIT_UNAVAILABLE", "detail": "audit_rendered_deliverables is unavailable."}],
            "warnings": [],
            "warning_count": 0,
        }
    graph_snaps = capture.get("graph_snaps") or {}
    entries: List[Dict[str, Any]] = []
    for gi, pg in enumerate(cand_inv.get("pages") or []):
        gsnap = graph_snaps.get(pg.get("short_name"))
        if not isinstance(gsnap, dict):
            continue
        entries.append(
            {
                **gsnap,
                "role": ("primary" if gi == 0 else "selected"),
                "panel_layers": {},
                "axis_targets": _build_axis_targets_from_graph_snap(gsnap),
            }
        )
    files: List[str] = [str(saved_path)]
    for pv in (previews or {}).values():
        if not isinstance(pv, dict):
            continue
        for key in ("png", "preview"):
            if pv.get(key):
                files.append(str(pv[key]))
    snap = _build_opju_snapshot(
        capture="reopen_verified",
        project_path=str(saved_path),
        reopen_verified=True,
        primary_graph=(entries[0].get("graph_name") if entries else None),
        graph_entries=entries,
        exports=[],
    )
    try:
        res = audit_fn(files, opju_snapshot=snap)
    except Exception as exc:
        return {
            "passed": False,
            "status": "error",
            "blocking_errors": [{"code": "ERR_AUDIT_EXCEPTION", "detail": str(exc)}],
            "warnings": [],
            "warning_count": 0,
        }
    blocking = [
        dict(b) if isinstance(b, dict) else {"code": "ERR_AUDIT", "detail": str(b)}
        for b in (res.get("blocking_errors") or [])
    ]
    warnings_l = [
        dict(w) if isinstance(w, dict) else {"code": "WARN_AUDIT", "detail": str(w)}
        for w in (res.get("warnings") or [])
    ]
    passed = bool(res.get("passed")) and not blocking
    return {
        "passed": passed,
        "status": str(res.get("status") or ("ok" if passed else "error")),
        "blocking_errors": blocking[:20],
        "warnings": warnings_l[:20],
        "warning_count": len(warnings_l),
    }


_EDIT_PREVIEW_DIFF_THRESHOLD = 16
_EDIT_PREVIEW_REGION_PAD_PCT = 0.8


def _edit_load_preview_rgb(path: Any) -> Tuple[Optional[Any], Optional[str]]:
    try:
        from PIL import Image

        with Image.open(path) as im:
            im.load()
            arr = np.asarray(im.convert("RGB"), dtype=np.int16)
        return arr, None
    except Exception as exc:
        return None, f"unreadable preview image ({type(exc).__name__}: {exc})"


def _edit_compare_preview_images(before_path: Any, after_path: Any) -> Dict[str, Any]:
    """Compare two full-page (margin=2) preview images. Any unreadable/missing/shape-changed case is explicit."""
    out: Dict[str, Any] = {"comparable": False}
    b_p = Path(before_path) if before_path is not None else None
    a_p = Path(after_path) if after_path is not None else None
    if b_p is None or not b_p.is_file():
        out["error"] = f"before preview image is missing: {before_path}"
        return out
    if a_p is None or not a_p.is_file():
        out["error"] = f"after preview image is missing: {after_path}"
        return out
    a, err_a = _edit_load_preview_rgb(b_p)
    if err_a is not None:
        out["error"] = f"before {err_a}"
        return out
    b, err_b = _edit_load_preview_rgb(a_p)
    if err_b is not None:
        out["error"] = f"after {err_b}"
        return out
    assert a is not None and b is not None
    out["comparable"] = True
    out["shape_before"] = [int(a.shape[0]), int(a.shape[1])]
    out["shape_after"] = [int(b.shape[0]), int(b.shape[1])]
    if a.shape != b.shape:
        out.update(
            {
                "shape_changed": True,
                "byte_identical": False,
                "changed_pixels": None,
                "changed_fraction": None,
                "note": "preview image dimensions changed; cannot compare or localize pixel changes",
            }
        )
        return out
    out["shape_changed"] = False
    if tc.sha256_file(b_p) == tc.sha256_file(a_p):
        out.update(
            {
                "byte_identical": True,
                "changed_pixels": 0,
                "total_pixels": int(a.shape[0]) * int(a.shape[1]),
                "changed_fraction": 0.0,
                "max_abs_diff": 0,
                "mean_abs_diff": 0.0,
                "changed_bbox_px": None,
                "changed_bbox_pct": None,
            }
        )
        return out
    diff = np.abs(a - b)
    dmax = diff.max(axis=2)
    changed = dmax > _EDIT_PREVIEW_DIFF_THRESHOLD
    h, w = changed.shape
    rec: Dict[str, Any] = {
        "byte_identical": False,
        "changed_pixels": int(changed.sum()),
        "total_pixels": int(h * w),
        "changed_fraction": round(float(changed.mean()), 6),
        "max_abs_diff": int(dmax.max()),
        "mean_abs_diff": round(float(diff.mean()), 4),
        "changed_bbox_px": None,
        "changed_bbox_pct": None,
    }
    ys, xs = np.nonzero(changed)
    if len(xs):
        rec["changed_bbox_px"] = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]
        rec["changed_bbox_pct"] = [
            round(float(xs.min()) / w * 100.0, 3),
            round(float(ys.min()) / h * 100.0, 3),
            round(float(xs.max()) / w * 100.0, 3),
            round(float(ys.max()) / h * 100.0, 3),
        ]
    out.update(rec)
    return out


def _edit_target_page_allowed_regions(
    page: Dict[str, Any],
    target_layer: Dict[str, Any],
    target_plot: Dict[str, Any],
    changes: Sequence[Dict[str, Any]],
) -> Tuple[Optional[List[List[float]]], Optional[str]]:
    """Allowed changed-pixel regions (page %, [x0, y0, x1, y1]) on the edited page:
    the target curve band inside its layer frame plus the linked legend swatch zone."""
    rect = target_layer.get("rect_page_pct")
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None, "target layer has no verified rect_page_pct; cannot localize pixel changes"
    try:
        left, top, width, height = [float(v) for v in rect]
    except (TypeError, ValueError):
        return None, "target layer rect_page_pct is not numeric"
    if width <= 0.0 or height <= 0.0:
        return None, "target layer rect_page_pct is degenerate"
    # snapshot_graph_bindings stores rect_page_pct as [left_pct, top_pct, width_pct, height_pct]
    x0, y0, x1, y1 = left, top, left + width, top + height
    if x0 < 0.0 or y0 < 0.0 or x1 > 100.0 or y1 > 100.0:
        return None, f"target layer rect_page_pct is outside the page: {[x0, y0, x1, y1]}"
    page_h_in = float(page.get("height_in") or 0.0)
    if not math.isfinite(page_h_in) or page_h_in <= 0.0:
        page_h_in = 6.0
    max_w_pt = float(target_plot.get("line_width_pt") or 0.5)
    for ch in changes:
        if ch.get("property") == "line_width_pt":
            try:
                max_w_pt = max(max_w_pt, float(ch.get("value")))
            except (TypeError, ValueError):
                pass
    pad_pct = (max_w_pt * 0.5 + 2.5) / 72.0 / page_h_in * 100.0 + 0.4
    ylim = target_layer.get("ylim")
    y_bounds = target_plot.get("y_data_bounds")
    band: List[float]
    if (
        isinstance(ylim, (list, tuple))
        and len(ylim) == 2
        and isinstance(y_bounds, (list, tuple))
        and len(y_bounds) == 2
        and math.isfinite(float(ylim[0]))
        and math.isfinite(float(ylim[1]))
        and float(ylim[1]) != float(ylim[0])
        and math.isfinite(float(y_bounds[0]))
        and math.isfinite(float(y_bounds[1]))
    ):
        lo, hi = float(ylim[0]), float(ylim[1])
        v_lo, v_hi = sorted((float(y_bounds[0]), float(y_bounds[1])))

        def _y_pct(val: float) -> float:
            frac = (val - lo) / (hi - lo)
            if bool(target_layer.get("y_invert")):
                return y0 + frac * (y1 - y0)
            return y1 - frac * (y1 - y0)

        ya, yb = sorted((_y_pct(v_lo), _y_pct(v_hi)))
        band = [x0 - 0.3, ya - pad_pct, x1 + 0.3, yb + pad_pct]
    else:
        return None, "target layer ylim or plot y_data_bounds missing/degenerate; cannot localize curve band"
    regions: List[List[float]] = [[max(0.0, band[0]), max(0.0, band[1]), min(100.0, band[2]), min(100.0, band[3])]]
    legend = target_layer.get("legend") if isinstance(target_layer.get("legend"), dict) else {}
    bbox = legend.get("bbox_page_pct")
    if bool(legend.get("show")) and bool(target_plot.get("legend_swatch")) and isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        try:
            lx0, ly0, lx1, ly1 = [float(v) for v in bbox]
            # Legend bbox readback can drift slightly (~0.6% empirically) against the exported raster;
            # pad by 3.0% of the page so only the legend swatch zone is permitted without opening a wide band.
            regions.append([max(0.0, lx0 - 3.0), max(0.0, ly0 - 3.0), min(100.0, lx1 + 3.0), min(100.0, ly1 + 3.0)])
        except (TypeError, ValueError):
            pass
    return regions, None


def _edit_preview_region_audit(
    before_path: Any,
    after_path: Any,
    allowed_regions: Sequence[Sequence[float]],
    *,
    pad_pct: float = _EDIT_PREVIEW_REGION_PAD_PCT,
) -> Dict[str, Any]:
    """Count changed pixels outside the allowed curve band / legend swatch (page coordinates, margin=2 export)."""
    a, err_a = _edit_load_preview_rgb(before_path) if before_path is not None and Path(before_path).is_file() else (None, "before preview image is missing")
    if err_a is not None:
        return {"ok": False, "error": f"before {err_a}"}
    b, err_b = _edit_load_preview_rgb(after_path) if after_path is not None and Path(after_path).is_file() else (None, "after preview image is missing")
    if err_b is not None:
        return {"ok": False, "error": f"after {err_b}"}
    assert a is not None and b is not None
    if a.shape != b.shape:
        return {"ok": False, "error": "preview image dimensions changed"}
    mask = np.abs(a - b).max(axis=2) > _EDIT_PREVIEW_DIFF_THRESHOLD
    h, w = mask.shape
    allowed = np.zeros((h, w), dtype=bool)
    for r in allowed_regions:
        rx0 = max(0, int(math.floor((float(r[0]) - pad_pct) / 100.0 * w)))
        ry0 = max(0, int(math.floor((float(r[1]) - pad_pct) / 100.0 * h)))
        rx1 = min(w, int(math.ceil((float(r[2]) + pad_pct) / 100.0 * w)))
        ry1 = min(h, int(math.ceil((float(r[3]) + pad_pct) / 100.0 * h)))
        if rx1 > rx0 and ry1 > ry0:
            allowed[ry0:ry1, rx0:rx1] = True
    changed_total = int(mask.sum())
    inside = int((mask & allowed).sum())
    outside = int((mask & ~allowed).sum())
    out: Dict[str, Any] = {
        "ok": outside == 0 and changed_total > 0,
        "changed_pixels": changed_total,
        "inside_allowed_pixels": inside,
        "outside_allowed_pixels": outside,
        "allowed_regions_pct": [[round(float(v), 3) for v in r] for r in allowed_regions],
        "region_pad_pct": pad_pct,
    }
    if changed_total == 0:
        out["error"] = "no visible pixel change on the edited page (edit not rendered?)"
        return out
    if outside > 0:
        ys, xs = np.nonzero(mask & ~allowed)
        out["error"] = (
            f"{outside} changed pixel(s) outside the target curve band / legend swatch "
            f"(bbox_pct={[round(float(xs.min())/w*100,2), round(float(ys.min())/h*100,2), round(float(xs.max())/w*100,2), round(float(ys.max())/h*100,2)]})"
        )
    return out


def _edit_execute_staged_change(
    *,
    ws_root: Path,
    ws: Dict[str, Any],
    base_manifest: Dict[str, Any],
    plan: Dict[str, Any],
    new_rev: str,
    staged_proj: Path,
) -> Dict[str, Any]:
    base_inv = base_manifest.get("inventory") or {}
    previews_base = base_manifest.get("previews") or {}
    target = plan.get("target") or {}
    gname = str(target.get("page_short_name") or "")
    g_fld = ""
    for p in base_inv.get("pages") or []:
        if int(p.get("page_index") or 0) == int(target.get("page_index") or 0):
            g_fld = str(p.get("pe_folder") or "")
            break
    lnum = int(target.get("layer_num") or 0)
    pnum = int(target.get("plot_num") or 0)
    staged_dir = staged_proj.parent
    base_rev = str(plan.get("base_revision") or "")
    out: Dict[str, Any] = {"ok": False, "error_code": None, "detail": "", "stage": "init"}
    forbidden = [str((ws.get("source") or {}).get("path") or "")]
    for rec in (ws.get("revisions") or {}).values():
        try:
            forbidden.append(str(pio.edit_ws_member_path(ws_root, str(rec.get("project_rel") or ""))))
        except Exception:
            pass
    try:
        with _tracked_origin_session({"entered": False}) as op:
            out["stage"] = "open"
            ob.open_working_project(op, staged_proj, readonly=False)
            gp = _edit_find_graph(op, gname, g_fld)
            if gp is None:
                out["error_code"] = "ERR_TARGET_NOT_FOUND"
                out["detail"] = f"Graph page '{gname}' was not found in the staged project copy."
                return out
            if lnum < 1 or lnum > len(gp) or pnum < 1 or pnum > len(gp[lnum - 1].plot_list()):
                out["error_code"] = "ERR_TARGET_NOT_FOUND"
                out["detail"] = f"Layer {lnum} / plot {pnum} does not exist on graph '{gname}'."
                return out
            out["stage"] = "precheck"
            gl = gp[lnum - 1]
            live_gsnap = pio.snapshot_graph_bindings(op, gp)
            live_layers = live_gsnap.get("layers") or []
            live_lay = live_layers[lnum - 1] if lnum - 1 < len(live_layers) and isinstance(live_layers[lnum - 1], dict) else {}
            live_plots_b = live_lay.get("plots") or []
            live_b = live_plots_b[pnum - 1] if pnum - 1 < len(live_plots_b) and isinstance(live_plots_b[pnum - 1], dict) else {}
            live_fp = _edit_compute_binding_fingerprint(
                page_short=str(gp.name or gname),
                layer_num=lnum,
                plot_num=pnum,
                range_string=str(live_b.get("range_string") or ""),
                book=str(live_b.get("book") or ""),
                sheet=str(live_b.get("sheet") or ""),
                x_col=str(live_b.get("x_col") or ""),
                y_col=str(live_b.get("y_col") or ""),
                dataset_name=str(live_b.get("dataset_name") or live_b.get("name") or ""),
            )
            if target.get("binding_fingerprint") and live_fp != str(target.get("binding_fingerprint")):
                out["error_code"] = "ERR_PLAN_STALE"
                out["detail"] = (
                    f"Live binding fingerprint on staged copy ({live_fp}) disagrees with planned fingerprint "
                    f"({target.get('binding_fingerprint')}); refusing to edit."
                )
                return out
            live = _edit_plot_live_state(gl.plot_list()[pnum - 1])
            try:
                style_now = pio._read_layer_plots_style(op, gp, gl, lnum)
            except Exception:
                style_now = []
            cur_style = style_now[pnum - 1] if pnum - 1 < len(style_now) and isinstance(style_now[pnum - 1], dict) else {}
            cur_color = cur_style.get("line_color") if isinstance(cur_style.get("line_color"), str) else live.get("color_rgb")
            cur_w = cur_style.get("line_width_pt")
            pre_err: Optional[Tuple[str, str]] = None
            colormap_low = str(live.get("colormap") or "").strip().lower()
            if (
                live.get("group_state") not in (0,)
                or live.get("colorinc") not in (0,)
                or colormap_low not in ("", "classic")
                or live.get("theme_line_color_int") is None
            ):
                pre_err = (
                    "ERR_TARGET_NOT_EDITABLE",
                    "Live project state is not an ungrouped solid line "
                    f"(group={live.get('group_state')}, colorinc={live.get('colorinc')}, "
                    f"colormap={live.get('colormap')!r}, solid_color={live.get('theme_line_color_int')!r}).",
                )
            elif live.get("kind") != "line":
                pre_err = ("ERR_TARGET_NOT_EDITABLE", f"Live curve kind is '{live.get('kind')}', expected 'line'.")
            else:
                for ch in plan.get("changes") or []:
                    if ch.get("property") == "line_color":
                        if not isinstance(cur_color, str) or ot.normalize_hex(cur_color) != ch.get("expected"):
                            pre_err = (
                                "ERR_EXPECTED_VALUE_MISMATCH",
                                f"Live line_color {cur_color!r} differs from expected {ch.get('expected')!r} before editing.",
                            )
                            break
                    else:
                        if not isinstance(cur_w, (int, float)) or abs(float(cur_w) - float(ch.get("expected"))) > 0.005:
                            pre_err = (
                                "ERR_EXPECTED_VALUE_MISMATCH",
                                f"Live line_width_pt {cur_w!r} differs from expected {ch.get('expected')!r} before editing.",
                            )
                            break
            if pre_err is not None:
                out["error_code"], out["detail"] = pre_err
                return out
            out["stage"] = "apply"
            for ch in plan.get("changes") or []:
                _edit_apply_live_change(op, gp, lnum, pnum, ch)
            op.wait("r")
            try:
                rb = pio._read_layer_plots_style(op, gp, gl, lnum)
            except Exception:
                rb = []
            rb_rec = rb[pnum - 1] if pnum - 1 < len(rb) and isinstance(rb[pnum - 1], dict) else {}
            live_after = _edit_plot_live_state(gl.plot_list()[pnum - 1])
            rb_ok, rb_checks = _edit_verify_readback(plan, rb_rec, live_after)
            if not rb_ok:
                out["error_code"] = "ERR_EDIT_READBACK_MISMATCH"
                out["detail"] = "In-session readback after the native edit did not match the requested value."
                out["readback_checks"] = rb_checks
                return out
            out["in_session_readback"] = rb_checks
            out["stage"] = "save"
            saved = ob.save_working_project(op, staged_proj, forbidden_paths=tuple(f for f in forbidden if f))
            out["stage"] = "reopen"
            try:
                op.new()
            except Exception:
                pass
            pio.reopen_project_readonly(op, saved, open_fn=ob.open_working_project)
            out["stage"] = "reopen_capture"
            capture2 = _edit_capture_project_state(op, staged_dir, new_rev)
            cand_inv = _edit_build_inventory(new_rev, capture2, scope_token=_edit_workspace_scope_token(ws, ws_root))
            diffs = _edit_diff_inventories(base_inv, cand_inv)
            unexpected = [d for d in diffs if not _edit_diff_allowed(d, plan, target)]
            out["diff"] = diffs
            if unexpected:
                out["error_code"] = "ERR_UNEXPECTED_SIDE_EFFECT"
                out["detail"] = (
                    f"{len(unexpected)} unexpected difference(s) between base and reopened candidate; "
                    f"promotion refused (first: {unexpected[:3]})."
                )
                return out
            if not _edit_target_applied(plan, cand_inv):
                out["error_code"] = "ERR_EDIT_NOT_APPLIED"
                out["detail"] = "Reopened candidate does not read back the requested value on the target curve."
                return out
            out["stage"] = "previews"
            previews2 = _edit_export_previews(op, cand_inv.get("pages") or [], staged_dir)
            out["stage"] = "audit"
            audit = _edit_audit_reopened(cand_inv, capture2, saved, previews2)
            out["stage"] = "done"
            out.update(
                {
                    "ok": True,
                    "candidate_inventory": cand_inv,
                    "candidate_previews": previews2,
                    "audit": audit,
                    "reopen_verified": True,
                    "saved_project": str(saved),
                }
            )
            return out
    except Exception as exc:
        out["error_code"] = _extract_error_code(exc, "ERR_EDIT_EXECUTION")
        out["detail"] = str(exc)
        out["exception_stage"] = out.get("stage")
        return out


def _edit_build_apply_receipt(
    ws_root: Path,
    ws: Dict[str, Any],
    rev_id: str,
    manifest: Dict[str, Any],
    rid: str,
    effective_digest: str,
) -> Dict[str, Any]:
    """Canonical committed receipt for an apply revision (shared by first commit and crash recovery)."""
    rec = (ws.get("revisions") or {}).get(rev_id) or {}
    edit = manifest.get("edit") or {}
    base_rev = str(manifest.get("parent") or edit.get("base_revision") or "")
    parent_manifest: Dict[str, Any] = {}
    if base_rev and base_rev in (ws.get("revisions") or {}):
        try:
            parent_manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, base_rev)
        except Exception:
            parent_manifest = {}

    def _public_previews(m: Dict[str, Any], rev_label: str) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for g, pv in (m.get("previews") or {}).items():
            if isinstance(pv, dict):
                out[g] = {
                    "page_index": pv.get("page_index"),
                    "preview_rel": f"revisions/{rev_label}/{pv['preview_rel']}" if pv.get("preview_rel") else None,
                    "preview_sha256": pv.get("preview_sha256"),
                }
        return out

    return {
        "schema_version": EDIT_REQUEST_SCHEMA,
        "kind": "apply",
        "workspace_id": ws.get("workspace_id"),
        "workspace_path": str(ws_root),
        "request_id": rid,
        "request_digest": effective_digest,
        "plan_id": edit.get("plan_id"),
        "plan_digest": edit.get("plan_digest"),
        "status": "committed",
        "execution_mode": "origin_native",
        "base_revision": base_rev,
        "revision": rev_id,
        "parent_revision": base_rev,
        "target": edit.get("target"),
        "changes": edit.get("changes"),
        "old_values": edit.get("old_values"),
        "new_values": edit.get("new_values"),
        "diff": edit.get("diff") or [],
        "reopen_verified": bool(edit.get("reopen_verified")),
        "audit": edit.get("audit") or {},
        "preview_comparison": edit.get("preview_comparison") or {},
        "previews": {
            "before": _public_previews(parent_manifest, base_rev),
            "after": _public_previews(manifest, rev_id),
        },
        "project_rel": rec.get("project_rel"),
        "project_sha256": rec.get("project_sha256"),
        "manifest_rel": rec.get("manifest_rel"),
        "executed_at": edit.get("executed_at"),
        "committed_at": _edit_now_iso(),
    }


def _edit_recover_apply_request(
    ws_root: Path,
    ws: Dict[str, Any],
    rid: str,
    effective_digest: str,
    base_out: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Recover a committed apply whose receipt was not written (crash between ledger update and receipt).

    Handles two interrupted windows:
      (a) `workspace.json` already registers a revision carrying this `request_id`;
      (b) `revisions/<rev>/` was renamed into place but the ledger update never happened.
    Returns a replay payload, an explicit error payload, or None to continue as a fresh attempt.
    """
    # (a) registered revision for this request
    for rev_id, rec in sorted((ws.get("revisions") or {}).items()):
        if not isinstance(rec, dict) or rec.get("request_id") != rid:
            continue
        try:
            pio.edit_ws_verify_revision_files(ws_root, rev_id, rec)
            manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, rev_id)
            pio.edit_ws_verify_preview_files(ws_root, rev_id, manifest.get("previews") or {})
        except Exception as exc:
            return {
                **base_out,
                "status": "error",
                "error_code": _extract_error_code(exc, "ERR_RECEIPT_ARTIFACTS_MISSING"),
                "detail": f"Revision {rev_id} recorded for request {rid!r} no longer verifies: {exc}",
            }
        edit = manifest.get("edit") or {}
        if str(edit.get("request_digest") or "") != effective_digest:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_REQUEST_ID_CONFLICT",
                "detail": (
                    f"request_id {rid!r} already produced revision {rev_id} for a different effective request; "
                    "use a new request_id."
                ),
            }
        receipt = _edit_build_apply_receipt(ws_root, ws, rev_id, manifest, rid, effective_digest)
        pio.edit_ws_save_request(ws_root, rid, receipt)
        payload = dict(receipt)
        payload.update(
            {
                "status": "success",
                "idempotent_replay": True,
                "recovered": "registered_revision_receipt_rebuilt",
                "current_revision": ws.get("current_revision"),
            }
        )
        return payload

    # (b) revision directory renamed into place before the ledger update — MUST verify against pre-promotion seal
    rev_root = pio.edit_ws_paths(ws_root)["revisions"]
    if not rev_root.is_dir():
        return None
    registered = set((ws.get("revisions") or {}).keys())
    orphan_ids = sorted(
        d.name
        for d in rev_root.iterdir()
        if d.is_dir() and d.name not in registered and pio._EDIT_WS_REV_RE.fullmatch(d.name)
    )
    for rev_id in orphan_ids:
        seal = pio.edit_ws_load_pending_commit(ws_root, rev_id)
        if seal is None:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_WORKSPACE_CORRUPT",
                "detail": (
                    f"Unregistered revision directory {rev_id} exists without a pre-promotion commit seal; "
                    "refusing to trust unverified disk files."
                ),
            }
        if str(seal.get("request_id") or "") != rid:
            continue
        if str(seal.get("request_digest") or "") != effective_digest:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_REQUEST_ID_CONFLICT",
                "detail": f"request_id {rid!r} matches pending commit {rev_id} with a different request digest.",
            }
        try:
            verified = pio.edit_ws_verify_pending_commit_dir(ws_root, rev_id, seal)
        except Exception as exc:
            return {
                **base_out,
                "status": "error",
                "error_code": _extract_error_code(exc, "ERR_WORKSPACE_CORRUPT"),
                "detail": str(exc),
            }
        manifest = verified["manifest"]
        edit = manifest.get("edit") or {}
        if str(edit.get("request_id") or "") != rid or str(edit.get("request_digest") or "") != effective_digest:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_WORKSPACE_CORRUPT",
                "detail": f"Orphan manifest in {rev_id} disagrees with pre-promotion seal for request {rid!r}.",
            }
        parent = str(seal.get("parent") or manifest.get("parent") or "")
        if str(ws.get("current_revision") or "") != parent:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_WORKSPACE_CORRUPT",
                "detail": (
                    f"Unregistered revision {rev_id} exists but the current revision is {ws.get('current_revision')!r} "
                    f"(expected parent {parent!r}); manual inspection required."
                ),
            }
        ws["revisions"][rev_id] = {
            "parent": parent,
            "request_id": rid,
            "plan_id": seal.get("plan_id") or edit.get("plan_id"),
            "kind": str(seal.get("kind") or "edit"),
            "project_rel": f"revisions/{rev_id}/{pio._EDIT_WS_PROJECT_NAME}",
            "project_sha256": verified["project_sha256"],
            "manifest_rel": f"revisions/{rev_id}/manifest.json",
            "manifest_sha256": verified["manifest_sha256"],
            "created_at": str(seal.get("created_at") or manifest.get("created_at") or _edit_now_iso()),
        }
        ws["current_revision"] = rev_id
        try:
            ws["next_revision"] = max(int(ws.get("next_revision") or 0), int(rev_id[1:]) + 1)
        except ValueError:
            pass
        ws["updated_at"] = _edit_now_iso()
        pio.edit_ws_atomic_write_json(pio.edit_ws_paths(ws_root)["workspace_json"], ws)
        pio.edit_ws_clear_pending_commit(ws_root, rev_id)
        pio.edit_ws_verify_revision_files(ws_root, rev_id, ws["revisions"][rev_id])
        receipt = _edit_build_apply_receipt(ws_root, ws, rev_id, manifest, rid, effective_digest)
        pio.edit_ws_save_request(ws_root, rid, receipt)
        payload = dict(receipt)
        payload.update(
            {
                "status": "success",
                "idempotent_replay": True,
                "recovered": "orphan_revision_registered",
                "current_revision": rev_id,
            }
        )
        return payload
    return None


def _edit_find_unique_legacy_stage_dir(
    ws_root: Path,
    rid: str,
    existing: Dict[str, Any],
) -> Optional[Path]:
    """Locate a pre-upgrade `staging/r<n>__<...>` directory ONLY if uniquely owned by `rid`.

    Normalizes Windows trailing-dot directory names (`r1__req-a.` -> `r1__req-a`), checks exact on-disk
    casing, and scans `requests/*.json` to fail-safe (return None, leaving disk untouched) whenever
    another request_id maps to the same legacy staging directory or any receipt file cannot be verified.
    """
    raw_skey = existing.get("stage_key")
    if not isinstance(raw_skey, str):
        return None
    rec_skey = raw_skey.strip()
    if not rec_skey or not pio._EDIT_WS_LEGACY_STAGE_RE.fullmatch(rec_skey):
        return None
    norm_skey = rec_skey.rstrip(".") if os.name == "nt" else rec_skey
    if not norm_skey or norm_skey.endswith(".") or not pio._EDIT_WS_LEGACY_STAGE_RE.fullmatch(norm_skey):
        return None
    try:
        cand_dir = pio.edit_ws_member_path(ws_root, f"staging/{norm_skey}")
    except ValueError:
        return None
    if not cand_dir.is_dir() or cand_dir.resolve().name != norm_skey:
        return None
    req_dir = pio.edit_ws_paths(ws_root)["requests"]
    if not req_dir.is_dir():
        return None
    target_cmp = norm_skey.lower() if os.name == "nt" else norm_skey
    for entry in req_dir.iterdir():
        if entry.suffix.lower() != ".json":
            continue
        if pio.is_symlink_or_junction(entry):
            return None
        try:
            other = pio.edit_ws_read_json(entry, label=f"request receipt {entry.name}")
        except Exception:
            return None
        if other.get("request_id") == rid:
            continue
        other_raw = other.get("stage_key")
        if not isinstance(other_raw, str) or not other_raw.strip():
            continue
        other_norm = other_raw.strip().rstrip(".") if os.name == "nt" else other_raw.strip()
        other_cmp = other_norm.lower() if os.name == "nt" else other_norm
        if other_cmp == target_cmp:
            return None
    return cand_dir


def edit_apply_plan(
    workspace_dir: str | Path,
    plan_id: str,
    request_id: str,
    *,
    timeout_sec: float = 5.0,
) -> Dict[str, Any]:
    """Apply a bound edit plan on a staged copy, reopen-verify, diff, audit and commit a new revision."""
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    with pio.edit_ws_lock(ws_root, timeout_sec=timeout_sec):
        rid = pio.edit_ws_validate_request_id(request_id)
        plan = pio.edit_ws_load_plan(ws_root, plan_id)
        base_rev = str(plan.get("base_revision") or "")
        ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[base_rev] if base_rev else None)
        if plan.get("schema_version") != EDIT_PLAN_SCHEMA or plan.get("status") != "ready":
            raise ValueError(f"ERR_INVALID_PLAN: Plan {plan_id!r} is not a ready schema v{EDIT_PLAN_SCHEMA} plan.")
        if plan.get("workspace_id") != ws.get("workspace_id"):
            raise ValueError(
                f"ERR_INVALID_PLAN: Plan {plan_id!r} belongs to workspace {plan.get('workspace_id')!r}, "
                f"not {ws.get('workspace_id')!r}."
            )
        norm_changes = plan.get("changes") or []
        expected_plan_digest = _edit_sha(
            {
                "workspace_id": ws.get("workspace_id"),
                "base_revision": base_rev,
                "target_ref": plan.get("target_ref"),
                "binding_fingerprint": (plan.get("target") or {}).get("binding_fingerprint"),
                "changes": norm_changes,
            }
        )
        if plan.get("request_digest") != expected_plan_digest or plan_id != "pl-" + expected_plan_digest[:16]:
            raise ValueError(
                f"ERR_INVALID_PLAN: Plan {plan_id!r} digest verification failed (plan file may have been tampered with)."
            )
        effective_digest = _edit_sha(
            {
                "base_revision": base_rev,
                "target_ref": plan.get("target_ref"),
                "changes": norm_changes,
            }
        )
        base_out: Dict[str, Any] = {
            "execution_mode": "origin_native",
            "workspace_id": ws.get("workspace_id"),
            "workspace_path": str(ws_root),
            "request_id": rid,
            "plan_id": plan_id,
        }
        existing = pio.edit_ws_load_request(ws_root, rid)
        attempt_count = 1
        if existing is not None:
            if existing.get("request_digest") != effective_digest:
                return {
                    **base_out,
                    "status": "error",
                    "error_code": "ERR_REQUEST_ID_CONFLICT",
                    "detail": (
                        f"request_id {rid!r} was already used for a different effective request; "
                        "use a new request_id for a new edit."
                    ),
                }
            if existing.get("status") == "committed":
                rev_ex = str(existing.get("revision") or "")
                rec_ex = (ws.get("revisions") or {}).get(rev_ex)
                if not isinstance(rec_ex, dict):
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": "ERR_RECEIPT_ARTIFACTS_MISSING",
                        "detail": f"Receipt {rid!r} references missing revision {rev_ex!r}.",
                    }
                try:
                    pio.edit_ws_verify_revision_files(ws_root, rev_ex, rec_ex)
                    precs = existing.get("previews") or {}
                    pio.edit_ws_verify_preview_files(ws_root, rev_ex, precs.get("after") or {})
                except Exception as exc:
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": _extract_error_code(exc, "ERR_RECEIPT_ARTIFACTS_MISSING"),
                        "detail": f"Committed artifacts for receipt {rid!r} no longer verify: {exc}",
                    }
                payload = dict(existing)
                payload["status"] = "success"
                payload["idempotent_replay"] = True
                payload["current_revision"] = ws.get("current_revision")
                return payload
            if existing.get("status") in ("failed", "in_progress"):
                recovered_first = _edit_recover_apply_request(ws_root, ws, rid, effective_digest, base_out)
                if recovered_first is not None:
                    return recovered_first
                prev_attempts = int(existing.get("attempt_count") or 1)
                if prev_attempts >= 2:
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": "ERR_RETRY_LIMIT_EXCEEDED",
                        "detail": (
                            f"request_id {rid!r} already exhausted its single automatic recovery retry "
                            f"(attempts={prev_attempts}); inspect failure details and issue a new request_id."
                        ),
                        "last_error_code": existing.get("error_code"),
                        "preserved_staging_rel": existing.get("preserved_staging_rel"),
                        "current_revision": ws.get("current_revision"),
                    }
                attempt_count = prev_attempts + 1

        recovered_payload = _edit_recover_apply_request(ws_root, ws, rid, effective_digest, base_out)
        if recovered_payload is not None:
            return recovered_payload

        # Fresh attempt (no receipt, or previous attempt recorded as failed/aborted without promotion).
        if ws.get("current_revision") != base_rev:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_PLAN_STALE",
                "detail": (
                    f"Plan {plan_id!r} is bound to base revision {base_rev!r} but the workspace current revision is "
                    f"{ws.get('current_revision')!r}; re-run plan-edit against the current revision."
                ),
            }
        manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, base_rev)
        inv = manifest.get("inventory") or {}
        refs = inv.get("refs") or {}
        ref_s = str(plan.get("target_ref") or "")
        ref_rec = refs.get(ref_s)
        target_now = _edit_plan_target_from_ref(inv, ref_s) if isinstance(ref_rec, dict) else None
        if target_now is None:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_TARGET_NOT_FOUND",
                "detail": f"Plan target ref '{ref_s}' no longer resolves in base revision {base_rev}.",
            }
        planned_target = plan.get("target") or {}
        if (
            target_now.get("binding_fingerprint") != planned_target.get("binding_fingerprint")
            or not target_now.get("editable")
            or {k: target_now.get(k) for k in ("line_color", "line_width_pt")}
            != {k: planned_target.get(k) for k in ("line_color", "line_width_pt")}
        ):
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_PLAN_STALE",
                "detail": "Target object or its observed values no longer match the plan; re-run plan-edit.",
            }
        src_rec = ws.get("source") or {}
        src_path = Path(str(src_rec.get("path") or ""))
        src_recorded = str(src_rec.get("sha256") or "")
        try:
            src_live = tc.sha256_file(src_path)
        except OSError as exc:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_SOURCE_CHANGED",
                "detail": f"Original project is unreadable or was removed ({src_path}): {exc}; re-run inspect-project.",
            }
        if src_recorded and src_live != src_recorded:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_SOURCE_CHANGED",
                "detail": (
                    "Original project changed after it was inspected "
                    f"(recorded {src_recorded[:12]}..., live {src_live[:12]}...); re-run inspect-project in a new workspace."
                ),
            }

        new_rev = pio.edit_ws_next_revision_id(ws)
        stage_key = pio.edit_ws_stage_key(new_rev, rid)
        prior_staged_dir = pio.edit_ws_member_path(ws_root, f"staging/{stage_key}")
        preserved_interrupted_rel: Optional[str] = None
        if attempt_count > 1 and existing is not None and existing.get("status") == "in_progress":
            keep_int = f"_interrupted_{stage_key}_try{attempt_count - 1}"
            keep_int_dir = pio.edit_ws_member_path(ws_root, f"staging/{keep_int}")
            if prior_staged_dir.is_dir():
                if keep_int_dir.exists():
                    shutil.rmtree(keep_int_dir, ignore_errors=True)
                try:
                    os.rename(str(prior_staged_dir), str(keep_int_dir))
                    preserved_interrupted_rel = f"staging/{keep_int}"
                except OSError:
                    pio.edit_ws_purge_staging(ws_root, stage_key)
            else:
                legacy_dir = _edit_find_unique_legacy_stage_dir(ws_root, rid, existing)
                if legacy_dir is not None:
                    if keep_int_dir.exists():
                        shutil.rmtree(keep_int_dir, ignore_errors=True)
                    try:
                        os.rename(str(legacy_dir), str(keep_int_dir))
                        preserved_interrupted_rel = f"staging/{keep_int}"
                    except OSError:
                        pass
                pio.edit_ws_purge_staging(ws_root, stage_key)
        else:
            pio.edit_ws_purge_staging(ws_root, stage_key)
        in_prog_receipt: Dict[str, Any] = {
            "schema_version": EDIT_REQUEST_SCHEMA,
            "kind": "apply",
            "workspace_id": ws.get("workspace_id"),
            "request_id": rid,
            "request_digest": effective_digest,
            "plan_id": plan_id,
            "status": "in_progress",
            "attempt_count": attempt_count,
            "execution_mode": "origin_native",
            "base_revision": base_rev,
            "target_revision": new_rev,
            "stage_key": stage_key,
            "preserved_staging_rel": preserved_interrupted_rel,
            "started_at": _edit_now_iso(),
        }
        pio.edit_ws_save_request(ws_root, rid, in_prog_receipt)
        staged_proj = pio.edit_ws_stage_project(ws_root, ws, base_rev, new_rev, stage_key=stage_key)
        res = _edit_execute_staged_change(
            ws_root=ws_root,
            ws=ws,
            base_manifest=manifest,
            plan=plan,
            new_rev=new_rev,
            staged_proj=staged_proj,
        )
        if not res.get("ok"):
            failed_stage = str(res.get("exception_stage") or res.get("stage") or "")
            preserved_rel: Optional[str] = None
            if failed_stage in ("save", "reopen", "reopen_capture", "previews", "audit"):
                staged_dir_cur = pio.edit_ws_member_path(ws_root, f"staging/{stage_key}")
                if staged_dir_cur.is_dir():
                    keep_name = f"_failed_{stage_key}_try{attempt_count}"
                    keep_dir = pio.edit_ws_member_path(ws_root, f"staging/{keep_name}")
                    if keep_dir.exists():
                        shutil.rmtree(keep_dir, ignore_errors=True)
                    try:
                        os.rename(str(staged_dir_cur), str(keep_dir))
                        preserved_rel = f"staging/{keep_name}"
                    except OSError:
                        pio.edit_ws_purge_staging(ws_root, stage_key)
            else:
                pio.edit_ws_purge_staging(ws_root, stage_key)
            fail_receipt = {
                "schema_version": EDIT_REQUEST_SCHEMA,
                "kind": "apply",
                "workspace_id": ws.get("workspace_id"),
                "request_id": rid,
                "request_digest": effective_digest,
                "plan_id": plan_id,
                "status": "failed",
                "attempt_count": attempt_count,
                "execution_mode": "origin_native",
                "base_revision": base_rev,
                "revision": None,
                "parent_revision": base_rev,
                "error_code": res.get("error_code"),
                "detail": res.get("detail"),
                "failed_stage": failed_stage,
                "preserved_staging_rel": preserved_rel,
                "readback_checks": res.get("in_session_readback") or res.get("readback_checks"),
                "diff": res.get("diff"),
                "attempted_at": _edit_now_iso(),
                "current_revision": ws.get("current_revision"),
            }
            pio.edit_ws_save_request(ws_root, rid, fail_receipt)
            return {
                **base_out,
                "status": "error",
                "error_code": res.get("error_code"),
                "detail": res.get("detail"),
                "failed_stage": fail_receipt["failed_stage"],
                "attempt_count": attempt_count,
                "preserved_staging_rel": preserved_rel,
                "promoted": False,
                "current_revision": ws.get("current_revision"),
                "readback_checks": fail_receipt.get("readback_checks"),
                "diff": res.get("diff"),
            }
        cand_inv = res["candidate_inventory"]
        previews2 = res["candidate_previews"] or {}
        previews_base = manifest.get("previews") or {}
        base_previews_abs: Dict[str, Path] = {}
        for gname_k, bpv in previews_base.items():
            if isinstance(bpv, dict) and bpv.get("preview_rel"):
                base_previews_abs[gname_k] = pio.edit_ws_member_path(ws_root, f"revisions/{base_rev}/{bpv['preview_rel']}")
        target_meta = plan.get("target") or {}
        target_page_idx = int(target_meta.get("page_index") or 0)
        target_page = next(
            (p for p in cand_inv.get("pages") or [] if int(p.get("page_index") or 0) == target_page_idx),
            None,
        )
        target_layer = _edit_find_layer_entry(cand_inv, target_page_idx, int(target_meta.get("layer_num") or 0)) or {}
        target_plot = None
        for pl in target_layer.get("plots") or []:
            if int(pl.get("plot_num") or 0) == int(target_meta.get("plot_num") or 0):
                target_plot = pl
        comparisons: Dict[str, Any] = {}
        unexplained: List[str] = []
        allowed_regions: Optional[List[List[float]]] = None
        region_error: Optional[str] = None
        if target_page is None or target_plot is None:
            region_error = "target page/layer/plot missing from the reopened candidate inventory"
        else:
            allowed_regions, region_error = _edit_target_page_allowed_regions(
                target_page, target_layer, target_plot, norm_changes
            )
        if region_error:
            unexplained.append(f"pixel localization unavailable: {region_error}")
        for gname_k, cpv in previews2.items():
            b_abs = base_previews_abs.get(gname_k)
            if not isinstance(cpv, dict):
                unexplained.append(f"{gname_k}: preview record is malformed")
                comparisons[gname_k] = {"comparable": False, "error": "malformed preview record"}
                continue
            if cpv.get("error") or not cpv.get("preview_rel"):
                err = cpv.get("error") or "preview export produced no image"
                unexplained.append(f"{gname_k}: {err}")
                comparisons[gname_k] = {"comparable": False, "error": err}
                continue
            c_abs = pio.edit_ws_member_path(ws_root, f"staging/{stage_key}/{cpv['preview_rel']}")
            stats = _edit_compare_preview_images(b_abs, c_abs)
            is_target_page = int(cpv.get("page_index") or 0) == target_page_idx
            stats["target_page"] = is_target_page
            if not stats.get("comparable"):
                unexplained.append(f"{gname_k}: {stats.get('error') or 'preview comparison failed'}")
            elif stats.get("shape_changed"):
                unexplained.append(
                    f"{gname_k}: preview dimensions changed {stats.get('shape_before')} -> {stats.get('shape_after')}"
                )
            elif is_target_page:
                if allowed_regions is not None:
                    reg = _edit_preview_region_audit(b_abs, c_abs, allowed_regions)
                    stats["region_audit"] = reg
                    if not reg.get("ok"):
                        unexplained.append(f"{gname_k}: {reg.get('error') or 'region audit failed'}")
            else:
                if int(stats.get("changed_pixels") or 0) != 0:
                    unexplained.append(
                        f"{gname_k}: non-target page preview changed ({stats.get('changed_pixels')} pixel(s), "
                        f"fraction={stats.get('changed_fraction')})"
                    )
            comparisons[gname_k] = stats
        for gname_k in base_previews_abs:
            if gname_k not in previews2:
                unexplained.append(f"{gname_k}: after-preview missing")
        audit = res.get("audit") or {}
        audit_ok = bool(audit.get("passed"))
        if unexplained or not audit_ok:
            preserved_rel2: Optional[str] = None
            staged_dir_cur2 = pio.edit_ws_member_path(ws_root, f"staging/{stage_key}")
            if staged_dir_cur2.is_dir():
                keep_name2 = f"_failed_{stage_key}_try{attempt_count}"
                keep_dir2 = pio.edit_ws_member_path(ws_root, f"staging/{keep_name2}")
                if keep_dir2.exists():
                    shutil.rmtree(keep_dir2, ignore_errors=True)
                try:
                    os.rename(str(staged_dir_cur2), str(keep_dir2))
                    preserved_rel2 = f"staging/{keep_name2}"
                except OSError:
                    pio.edit_ws_purge_staging(ws_root, stage_key)
            code = "ERR_UNEXPECTED_PREVIEW_CHANGE" if unexplained else "ERR_EDIT_AUDIT_FAILED"
            detail = (
                "Preview verification failed: " + "; ".join(unexplained[:4])
                if unexplained
                else f"Post-edit audit failed: {(audit.get('blocking_errors') or [{}])[0]}"
            )
            fail_receipt = {
                "schema_version": EDIT_REQUEST_SCHEMA,
                "kind": "apply",
                "workspace_id": ws.get("workspace_id"),
                "request_id": rid,
                "request_digest": effective_digest,
                "plan_id": plan_id,
                "status": "failed",
                "attempt_count": attempt_count,
                "execution_mode": "origin_native",
                "base_revision": base_rev,
                "revision": None,
                "parent_revision": base_rev,
                "error_code": code,
                "detail": detail,
                "preserved_staging_rel": preserved_rel2,
                "audit": audit,
                "preview_comparison": comparisons,
                "diff": res.get("diff"),
                "attempted_at": _edit_now_iso(),
                "current_revision": ws.get("current_revision"),
            }
            pio.edit_ws_save_request(ws_root, rid, fail_receipt)
            return {
                **base_out,
                "status": "error",
                "error_code": code,
                "detail": detail,
                "attempt_count": attempt_count,
                "preserved_staging_rel": preserved_rel2,
                "promoted": False,
                "audit": audit,
                "preview_comparison": comparisons,
                "current_revision": ws.get("current_revision"),
            }
        edit_info = {
            "request_id": rid,
            "request_digest": effective_digest,
            "plan_id": plan_id,
            "plan_digest": plan.get("request_digest"),
            "base_revision": base_rev,
            "target_ref": ref_s,
            "target": plan.get("target"),
            "changes": norm_changes,
            "old_values": plan.get("old_values"),
            "new_values": plan.get("new_values"),
            "diff": res.get("diff") or [],
            "reopen_verified": True,
            "audit": audit,
            "preview_comparison": comparisons,
            "pixel_values": {
                "origin_native": True,
                "readback": res.get("in_session_readback") or [],
            },
            "executed_at": _edit_now_iso(),
        }
        manifest2 = _edit_build_manifest(
            new_rev,
            kind="edit",
            parent=base_rev,
            ws=ws,
            inventory=cand_inv,
            previews=previews2,
            edit_info=edit_info,
        )
        ws = pio.edit_ws_commit_revision(
            ws_root,
            ws,
            rev_id=new_rev,
            staged_project=staged_proj,
            manifest=manifest2,
            kind="edit",
            parent=base_rev,
            request_id=rid,
            plan_id=plan_id,
            set_current=True,
        )
        receipt = _edit_build_apply_receipt(ws_root, ws, new_rev, manifest2, rid, effective_digest)
        pio.edit_ws_save_request(ws_root, rid, receipt)
        payload = dict(receipt)
        payload.update({"status": "success", "idempotent_replay": False, "current_revision": new_rev})
        return payload


def _edit_finalize_undo_receipt(
    ws_root: Path,
    ws: Dict[str, Any],
    target_rev: str,
    undid_rev: str,
    rid: str,
    eff_digest: str,
) -> Dict[str, Any]:
    manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, target_rev)
    recs = ws.get("revisions") or {}
    previews_public = {
        gname_k: {
            "page_index": pv.get("page_index"),
            "preview_rel": f"revisions/{target_rev}/{pv['preview_rel']}" if isinstance(pv, dict) and pv.get("preview_rel") else None,
            "preview_sha256": pv.get("preview_sha256") if isinstance(pv, dict) else None,
        }
        for gname_k, pv in (manifest.get("previews") or {}).items()
        if isinstance(pv, dict)
    }
    return {
        "schema_version": EDIT_REQUEST_SCHEMA,
        "kind": "undo",
        "already_current": False,
        "workspace_id": ws.get("workspace_id"),
        "workspace_path": str(ws_root),
        "request_id": rid,
        "request_digest": eff_digest,
        "status": "committed",
        "execution_mode": "offline_undo",
        "undid_revision": undid_rev,
        "revision": target_rev,
        "previous_revision": undid_rev,
        "revisions_preserved": sorted(recs.keys()),
        "previews": previews_public,
        "project_rel": (recs.get(target_rev) or {}).get("project_rel"),
        "project_sha256": (recs.get(target_rev) or {}).get("project_sha256"),
        "undo_at": _edit_now_iso(),
    }


def edit_undo_change(
    workspace_dir: str | Path,
    expected_revision: str,
    request_id: str,
    *,
    timeout_sec: float = 5.0,
) -> Dict[str, Any]:
    """Repoint the workspace current revision to the verified parent revision of `expected_revision`.

    A write-ahead `pending` receipt is persisted before the pointer switch, so a crash between the
    switch and the final receipt is finalized on retry instead of stepping back a second time.
    """
    ws_root = pio.assert_no_symlink_lineage(workspace_dir, label="edit_workspace")
    exp_s = pio.edit_ws_validate_revision_id(expected_revision)
    rid = pio.edit_ws_validate_request_id(request_id)
    with pio.edit_ws_lock(ws_root, timeout_sec=timeout_sec):
        ws = pio.edit_ws_load(ws_root, verify_files=True, verify_revisions=[exp_s])
        eff_digest = _edit_sha({"kind": "undo", "workspace_id": ws.get("workspace_id"), "expected_revision": exp_s})
        base_out: Dict[str, Any] = {
            "execution_mode": "offline_undo",
            "workspace_id": ws.get("workspace_id"),
            "workspace_path": str(ws_root),
            "request_id": rid,
            "expected_revision": exp_s,
        }
        existing = pio.edit_ws_load_request(ws_root, rid)
        if existing is not None:
            if existing.get("request_digest") != eff_digest:
                return {
                    **base_out,
                    "status": "error",
                    "error_code": "ERR_REQUEST_ID_CONFLICT",
                    "detail": f"request_id {rid!r} was already used for a different effective request.",
                }
            if existing.get("status") == "committed":
                tgt = str(existing.get("revision") or "")
                rec_t = (ws.get("revisions") or {}).get(tgt)
                if not isinstance(rec_t, dict):
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": "ERR_RECEIPT_ARTIFACTS_MISSING",
                        "detail": f"Undo receipt {rid!r} references missing revision {tgt!r}.",
                    }
                pio.edit_ws_verify_revision_files(ws_root, tgt, rec_t)
                pio.edit_ws_verify_preview_files(ws_root, tgt, existing.get("previews") or {})
                payload = dict(existing)
                payload["status"] = "success"
                payload["idempotent_replay"] = True
                payload["current_revision"] = ws.get("current_revision")
                payload["already_current"] = ws.get("current_revision") == tgt
                return payload
            if existing.get("status") == "pending":
                tgt = str(existing.get("revision") or "")
                recs_now = ws.get("revisions") or {}
                if tgt not in recs_now:
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": "ERR_UNDO_PARENT_MISSING",
                        "detail": f"Pending undo {rid!r} references unregistered revision {tgt!r}.",
                    }
                cur_now = ws.get("current_revision")
                if cur_now not in (exp_s, tgt):
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": "ERR_REVISION_CONFLICT",
                        "detail": (
                            f"Pending undo {rid!r} expected current revision {exp_s!r} or {tgt!r}, "
                            f"but the workspace is at {cur_now!r}; manual inspection required."
                        ),
                        "current_revision": cur_now,
                    }
                try:
                    pio.edit_ws_verify_revision_files(ws_root, tgt, recs_now[tgt])
                    tgt_manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, tgt)
                    pio.edit_ws_verify_preview_files(ws_root, tgt, tgt_manifest.get("previews") or {})
                except Exception as exc:
                    return {
                        **base_out,
                        "status": "error",
                        "error_code": _extract_error_code(exc, "ERR_RECEIPT_ARTIFACTS_MISSING"),
                        "detail": f"Pending undo target revision {tgt!r} failed artifact verification: {exc}",
                        "current_revision": cur_now,
                    }
                if cur_now == exp_s:
                    pio.edit_ws_switch_current(ws_root, ws, tgt)
                    already = False
                else:
                    already = True
                receipt = _edit_finalize_undo_receipt(ws_root, ws, tgt, exp_s, rid, eff_digest)
                pio.edit_ws_save_request(ws_root, rid, receipt)
                payload = dict(receipt)
                payload.update(
                    {
                        "status": "success",
                        "idempotent_replay": True,
                        "recovered": "pending_undo_receipt_finalized",
                        "current_revision": tgt,
                        "already_current": already,
                    }
                )
                return payload
        cur = ws.get("current_revision")
        if exp_s != cur:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_REVISION_CONFLICT",
                "detail": f"expected current revision {exp_s!r}, but the workspace current revision is {cur!r}.",
                "current_revision": cur,
            }
        recs = ws.get("revisions") or {}
        cur_rec = recs.get(exp_s) or {}
        parent = cur_rec.get("parent")
        if not parent:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_UNDO_NO_PARENT",
                "detail": f"Revision {exp_s!r} has no parent revision to undo to (already at the initial snapshot).",
                "current_revision": cur,
            }
        if parent not in recs:
            return {
                **base_out,
                "status": "error",
                "error_code": "ERR_UNDO_PARENT_MISSING",
                "detail": f"Parent revision {parent!r} of {exp_s!r} is not registered in the workspace ledger.",
                "current_revision": cur,
            }
        parent_manifest = pio.edit_ws_read_revision_manifest(ws_root, ws, parent)
        try:
            pio.edit_ws_verify_preview_files(ws_root, parent, parent_manifest.get("previews") or {})
        except Exception as exc:
            return {
                **base_out,
                "status": "error",
                "error_code": _extract_error_code(exc, "ERR_RECEIPT_ARTIFACTS_MISSING"),
                "detail": f"Parent revision {parent!r} failed preview verification: {exc}",
                "current_revision": cur,
            }
        pending_receipt: Dict[str, Any] = {
            "schema_version": EDIT_REQUEST_SCHEMA,
            "kind": "undo",
            "workspace_id": ws.get("workspace_id"),
            "workspace_path": str(ws_root),
            "request_id": rid,
            "request_digest": eff_digest,
            "status": "pending",
            "execution_mode": "offline_undo",
            "undid_revision": exp_s,
            "revision": parent,
            "previous_revision": exp_s,
            "started_at": _edit_now_iso(),
        }
        pio.edit_ws_save_request(ws_root, rid, pending_receipt)
        ws = pio.edit_ws_switch_current(ws_root, ws, parent)
        receipt = _edit_finalize_undo_receipt(ws_root, ws, parent, exp_s, rid, eff_digest)
        pio.edit_ws_save_request(ws_root, rid, receipt)
        payload = dict(receipt)
        payload.update({"status": "success", "idempotent_replay": False, "current_revision": parent, "already_current": False})
        return payload
