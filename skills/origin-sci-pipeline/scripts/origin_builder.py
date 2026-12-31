from __future__ import annotations

import io
import math
import os
import re
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import layout_solver as ls
import origin_compat as oc
import origin_project_io as pio
import origin_theme as ot

# Re-export version-compatibility helpers
safe_new_graph = oc.safe_new_graph
get_session_capabilities = oc.get_session_capabilities

# Active runtime style specification (Preset 1 TNR Bold by default; switchable to Preset 2 Arial Regular)
_ACTIVE_SPEC: Dict[str, Any] = ot.resolve_runtime_spec()
_ACTIVE_EXPORT_SPEC: Optional[Dict[str, Any]] = None


@dataclass
class OriginSessionContext:
    """
    Encapsulated per-session OriginPro overlay, page-target, font-face, and graph-render metadata.
    Mutated in-place on `reset()` so external references (`_PENDING_LEGENDS`, `_PENDING_TEXT_ITEMS`,
    `_PAGE_TARGET_INCHES`, `_GRAPH_RENDER_META`) preserve dict identity across sessions.
    """

    font_face_cache: Dict[Tuple[int, str], int] = field(default_factory=dict)
    pending_axis_titles: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    pending_text_items: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    pending_data_text_items: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    pending_legends: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    custom_y_label_layers: Dict[Tuple[str, int], float] = field(default_factory=dict)
    tilted_cat_x_layers: set[Tuple[str, int]] = field(default_factory=set)
    horiz_cat_x_layers: set[Tuple[str, int]] = field(default_factory=set)
    cat_x_max_em: Dict[Tuple[str, int], float] = field(default_factory=dict)
    flushed_pages: set[str] = field(default_factory=set)
    page_target_inches: Dict[str, Tuple[float, float]] = field(default_factory=dict)
    graph_render_meta: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def reset(self, *, preserve_live_op: Optional[Any] = None) -> None:
        oc.reset_session_compat_state(preserve_live_op=preserve_live_op)
        self.font_face_cache.clear()
        self.pending_axis_titles.clear()
        self.pending_text_items.clear()
        self.pending_data_text_items.clear()
        self.pending_legends.clear()
        self.custom_y_label_layers.clear()
        self.tilted_cat_x_layers.clear()
        self.horiz_cat_x_layers.clear()
        self.cat_x_max_em.clear()
        self.flushed_pages.clear()
        self.page_target_inches.clear()
        self.graph_render_meta.clear()


_SESSION_CTX = OriginSessionContext()


def get_session_context() -> OriginSessionContext:
    """Return the active encapsulated `OriginSessionContext`."""
    return _SESSION_CTX


# Backward-compatible in-place aliases (preserves dict identity for external callers & examples)
_FONT_FACE_CACHE = _SESSION_CTX.font_face_cache
_PENDING_AXIS_TITLES = _SESSION_CTX.pending_axis_titles
_PENDING_TEXT_ITEMS = _SESSION_CTX.pending_text_items
_PENDING_DATA_TEXT_ITEMS = _SESSION_CTX.pending_data_text_items
_PENDING_LEGENDS = _SESSION_CTX.pending_legends
_CUSTOM_Y_LABEL_LAYERS = _SESSION_CTX.custom_y_label_layers
_TILTED_CAT_X_LAYERS = _SESSION_CTX.tilted_cat_x_layers
_HORIZ_CAT_X_LAYERS = _SESSION_CTX.horiz_cat_x_layers
_CAT_X_MAX_EM = _SESSION_CTX.cat_x_max_em
_FLUSHED_PAGES = _SESSION_CTX.flushed_pages
_PAGE_TARGET_INCHES = _SESSION_CTX.page_target_inches
_GRAPH_RENDER_META = _SESSION_CTX.graph_render_meta


def set_active_export_spec(export_spec: Optional[Dict[str, Any]] = None) -> None:
    """Set or clear the active resolved export specification for native domain builders."""
    global _ACTIVE_EXPORT_SPEC
    _ACTIVE_EXPORT_SPEC = dict(export_spec) if isinstance(export_spec, dict) else None


def set_active_style(
    theme_or_name: Optional[Dict[str, Any] | str | Path] = None,
    *,
    paper_style: Optional[Dict[str, Any] | str | Path] = None,
    style_overrides: Optional[Dict[str, Any]] = None,
    journal_spec: Optional[str] = None,
) -> Dict[str, Any]:
    """Set the active style preset (`style_publication_minimal` TNR Bold or `style_arial_clean` Arial Regular) with optional paper_style/L2/L3 overrides."""
    global _ACTIVE_SPEC, _ACTIVE_EXPORT_SPEC
    _ACTIVE_EXPORT_SPEC = None
    _ACTIVE_SPEC = ot.resolve_runtime_spec(
        theme_or_name,
        paper_style=paper_style,
        style_overrides=style_overrides,
        journal_spec=journal_spec,
    )
    return _ACTIVE_SPEC


def get_active_spec() -> Dict[str, Any]:
    """Return the active resolved runtime layout, stroke, and font specification."""
    return _ACTIVE_SPEC


def _active_ink_int() -> int:
    """Return the active Origin RGB integer for ink text/axis elements."""
    return ot.hex_to_origin_rgb_int(str(_ACTIVE_SPEC.get("ink_color") or "#111111"))


def _origin_units_per_inch(spec: Optional[Dict[str, Any]] = None) -> float:
    """
    Calibrated Origin `tr.Label.Size` em-units per physical inch (`Size=19` -> `69 px` cap-height @ 300 DPI,
    corresponding to `~61.5` em-units/in for `Times New Roman` and `~57.5` em-units/in for wider `Arial`).
    """
    s = spec if spec is not None else _ACTIVE_SPEC
    fam = str(s.get("font_family", "Times New Roman")).lower()
    return 57.5 if "arial" in fam else 61.5


def register_custom_y_label_layer(gp: Any, layer_num_1based: int, extra_gap: float = 0.0) -> None:
    """Mark `(gp.name, layer_num_1based)` as carrying wide/categorical Y-tick labels needing extra `YL` clearance."""
    if gp is not None:
        key = (gp.name, int(layer_num_1based))
        _CUSTOM_Y_LABEL_LAYERS[key] = max(_CUSTOM_Y_LABEL_LAYERS.get(key, 0.0), float(extra_gap))


def register_categorical_x_layer(
    gp: Any, layer_num_1based: int, *, tilted: bool = False, max_em: float = 0.0
) -> None:
    """Record native categorical X-axis label orientation and max em span on `(gp.name, layer_num_1based)` for `XB` clearance."""
    if gp is None:
        return
    key = (gp.name, int(layer_num_1based))
    if tilted:
        _TILTED_CAT_X_LAYERS.add(key)
        _HORIZ_CAT_X_LAYERS.discard(key)
    else:
        _HORIZ_CAT_X_LAYERS.add(key)
        _TILTED_CAT_X_LAYERS.discard(key)
    if math.isfinite(float(max_em)) and float(max_em) > 0.0:
        _CAT_X_MAX_EM[key] = max(_CAT_X_MAX_EM.get(key, 0.0), float(max_em))


def compute_nice_linear_step(lo: float, hi: float, max_ticks: int = 6) -> Optional[float]:
    """Choose a clean `1 / 2 / 2.5 / 5 × 10^k` major tick increment so `24 pt` tick labels never crowd."""
    a, b = min(float(lo), float(hi)), max(float(lo), float(hi))
    span = b - a
    if not math.isfinite(span) or span <= 1e-12:
        return None
    raw = span / max(2, int(max_ticks) - 1)
    exp10 = 10.0 ** math.floor(math.log10(raw))
    mults = (1.0, 2.0, 2.5, 5.0, 10.0, 20.0, 25.0, 50.0)
    for m in mults:
        if m in (2.5, 25.0) and span >= 15.0:
            continue
        step = m * exp10
        if step <= 0:
            continue
        first_i = math.ceil((a - 1e-7 * span) / step)
        last_i = math.floor((b + 1e-7 * span) / step)
        n_tks = max(0, last_i - first_i + 1)
        if n_tks <= int(max_ticks):
            return float(round(step, 10))
    return float(round(50.0 * exp10, 10))


def _compute_nyquist_4_3_bounds(
    max_zr: float,
    max_nzi: float,
) -> Tuple[Tuple[float, float], Tuple[float, float], float]:
    """Compute physical 1:1 Ohm/inch `4:3` bounds `((0, 4*step), (0, 3*step), step)` for standard `6.40 x 4.80 in` frame."""
    if max_nzi > 2.2 * max(max_zr, 1.0):
        req_y = min(max_nzi * 1.08, max(900.0, max_zr * 1.45))
        req_x = max(max_zr * 1.08, 1.0)
    else:
        req_x = max(max_zr * 1.08, 1.0)
        req_y = max(max_nzi * 1.08, 1.0)
    step = ls.pick_iso_4_3_step(req_x, req_y)
    return (0.0, round(4.0 * step, 6)), (0.0, round(3.0 * step, 6)), step


def _reset_session_overlay_state(*, preserve_live_op: Optional[Any] = None) -> None:
    _SESSION_CTX.reset(preserve_live_op=preserve_live_op)


_SHARED_ORIGIN_STATE: Dict[str, Any] = {
    "active": False,
    "op": None,
    "strict_isolation": False,
    "healthy": True,
    "cold_starts": 0,
    "reuses": 0,
    "recoveries": 0,
    "owned_pids": set(),
    "watchdog": None,
}


def get_shared_origin_session_stats() -> Dict[str, Any]:
    """Return a snapshot of shared Origin session lifecycle counters."""
    return {
        "active": bool(_SHARED_ORIGIN_STATE.get("active")),
        "healthy": bool(_SHARED_ORIGIN_STATE.get("healthy")),
        "strict_isolation": bool(_SHARED_ORIGIN_STATE.get("strict_isolation")),
        "cold_starts": int(_SHARED_ORIGIN_STATE.get("cold_starts") or 0),
        "reuses": int(_SHARED_ORIGIN_STATE.get("reuses") or 0),
        "recoveries": int(_SHARED_ORIGIN_STATE.get("recoveries") or 0),
    }


_ORIGIN_COM_YIELD_FILE = Path(tempfile.gettempdir()) / "sciorigin_origin_com.yield"


def signal_origin_lock_yield() -> None:
    """Signal any idle persistent Origin worker that another process is waiting for the COM lock."""
    try:
        _ORIGIN_COM_YIELD_FILE.write_text(f"{os.getpid()}:{time.time_ns()}\n", encoding="utf-8")
    except OSError:
        pass


def get_origin_lock_yield_mtime_ns() -> int:
    """Return the latest mtime_ns of the inter-process COM lock yield signal file (0 if absent)."""
    try:
        return int(_ORIGIN_COM_YIELD_FILE.stat().st_mtime_ns)
    except OSError:
        return 0


@contextmanager
def _interprocess_origin_lock(timeout_s: float = 120.0) -> Iterator[None]:
    """Serialize headless OriginPro COM sessions across parallel processes/subagents on Windows."""
    lock_file = Path(tempfile.gettempdir()) / "sciorigin_origin_com.lock"
    fh = open(lock_file, "a+b")
    acquired = False
    t0 = time.time()
    signaled_yield = False
    try:
        if os.name == "nt":
            import msvcrt

            while time.time() - t0 < timeout_s:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    if not signaled_yield:
                        signal_origin_lock_yield()
                        signaled_yield = True
                    time.sleep(0.25)
            if not acquired:
                raise TimeoutError(f"Timed out waiting {timeout_s}s for OriginPro COM inter-process lock.")
        yield
    finally:
        if acquired and os.name == "nt":
            import msvcrt

            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        fh.close()


def _safe_origin_exit(op: Any, *, owned_pids: Optional[set[int]] = None, drain_timeout_sec: float = 5.0) -> Optional[BaseException]:
    """
    Safely tear down an active `originpro` COM session without spawning a new `Origin64.exe`
    when `op.po._app` is already None, and always clear `op.po._app = None` on exit error so
    retry attempts get a fresh COM handle and `atexit`'s `po.Detach()` never hits a dead pointer.
    When `owned_pids` is provided, waits briefly (up to `drain_timeout_sec`) for owned headless
    Origin64.exe process handles to finish exiting so callers never observe transient ghost PIDs.
    """
    po_obj = getattr(op, "po", None)
    if po_obj is not None and not bool(po_obj):
        return None
    exit_err: Optional[BaseException] = None
    try:
        try:
            op.lt_exec("doc -s;")
        except Exception:
            pass
        try:
            import gc as _gc

            _gc.collect()
        except Exception:
            pass
        op.exit()
    except Exception as exc:
        exit_err = exc
    finally:
        if po_obj is not None and getattr(po_obj, "_app", None) is not None:
            try:
                po_obj._app = None
            except Exception:
                pass
        if owned_pids and drain_timeout_sec > 0.0:
            deadline = time.monotonic() + float(drain_timeout_sec)
            while time.monotonic() < deadline:
                try:
                    live = set(oc.list_origin_process_pids())
                except (Exception, StopIteration):
                    break
                if not (live & set(owned_pids)):
                    break
                time.sleep(0.1)
    return exit_err


def _cleanup_shared_session_labtalk_vars(op: Any) -> None:
    """Clear known SciOrigin temporary LabTalk variables before reusing a live Origin session."""
    if op is None or not hasattr(op, "lt_exec"):
        return
    str_vars = (
        "__LASTEXP",
        "__so_exp_dir$",
        "__so_sh_cd$",
        "__so_lres$",
        "__so_dr_plain$",
        "__so_dr_rows$",
        "__so_dr_nonauto$",
        "__so_dl_fmt$",
        "__so_dl_coln$",
        "__so_ql_fmt$",
        "__sciorigin_oc_src$",
        "__so_comp_oc$",
    )
    num_vars = (
        "__so_ql_en",
        "__so_ql_form",
        "__so_ql_f3d",
        "__so_ql_col",
        "__so_ql_yo",
    )
    try:
        op.lt_exec(f"del -vs {' '.join(str_vars)};")
    except Exception:
        pass
    try:
        op.lt_exec(f"del -v {' '.join(num_vars)};")
    except Exception:
        pass


def _assert_shared_session_isolated(op: Any, stage: str) -> None:
    """Verify strict inter-case isolation inside `shared_origin_session(strict_isolation=True)`."""
    if hasattr(op, "pages"):
        for kind_lbl, kind_code in (("graph", "g"), ("matrix", "m"), ("layout", "l")):
            pages_k = list(op.pages(kind_code))
            if pages_k:
                names = [str(getattr(p, "name", p)) for p in pages_k]
                raise AssertionError(
                    f"Shared Origin session isolation violation at {stage}: leftover {kind_lbl} page(s) after op.new(): {names}"
                )
        wbooks = list(op.pages("w"))
        if len(wbooks) > 1:
            names = [str(getattr(wb, "name", wb)) for wb in wbooks]
            raise AssertionError(
                f"Shared Origin session isolation violation at {stage}: multiple workbooks after op.new(): {names}"
            )
        for wb in wbooks:
            try:
                sheets = list(wb)
            except TypeError:
                sheets = []
            for ws in sheets:
                if int(getattr(ws, "rows", 0) or 0) > 0:
                    raise AssertionError(
                        f"Shared Origin session isolation violation at {stage}: non-empty workbook "
                        f"'{getattr(wb, 'name', wb)}'[{getattr(ws, 'name', ws)}] rows={getattr(ws, 'rows', 0)}"
                    )
    non_empty_ctx = [
        name
        for name in (
            "pending_axis_titles",
            "pending_text_items",
            "pending_data_text_items",
            "pending_legends",
            "custom_y_label_layers",
            "tilted_cat_x_layers",
            "horiz_cat_x_layers",
            "cat_x_max_em",
            "flushed_pages",
            "page_target_inches",
            "graph_render_meta",
        )
        if getattr(_SESSION_CTX, name)
    ]
    if non_empty_ctx:
        raise AssertionError(
            f"Shared Origin session isolation violation at {stage}: non-empty _SESSION_CTX fields: {non_empty_ctx}"
        )
    leftover_compat = []
    if oc.get_session_compat_warnings():
        leftover_compat.append("warnings")
    if oc.get_session_diagnostics():
        leftover_compat.append("diagnostics")
    if oc.get_session_export_receipts():
        leftover_compat.append("export_receipts")
    if leftover_compat:
        raise AssertionError(
            f"Shared Origin session isolation violation at {stage}: non-empty compat state: {leftover_compat}"
        )


def _is_fatal_origin_com_error(exc: BaseException, op: Any) -> bool:
    po_obj = getattr(op, "po", None)
    if po_obj is not None and not bool(po_obj):
        return True
    cls_name = type(exc).__name__.lower()
    if "com_error" in cls_name:
        return True
    msg = str(exc or "").lower()
    if isinstance(exc, SystemError) and ("exception set" in msg or "originext" in msg):
        return True
    return any(
        tok in msg
        for tok in (
            "rpc server",
            "0x800",
            "disconnected",
            "originpro com",
            "coinitialize",
            "the object invoked has disconnected",
            "unknown interface",
            "returned a result with an exception set",
            "接口未知",
            "远程过程调用失败",
        )
    )


def _open_fresh_origin_handle(
    op: Any,
    *,
    operation: str = "origin_session",
    uff_guard: Optional[Any] = None,
    out_creation_times: Optional[Dict[int, int]] = None,
) -> Set[int]:
    last_err: Optional[BaseException] = None
    owned_pids: Set[int] = set()
    guard_captured = bool(uff_guard is not None and getattr(uff_guard, "captured", False))
    for attempt in range(3):
        inv_before = oc.inspect_origin_process_inventory()
        pids_before = set(inv_before.pids)
        if uff_guard is not None:
            if not guard_captured:
                uff_guard.capture_before(pre_inventory=inv_before)
                guard_captured = True
            elif inv_before.status != "complete" or inv_before.pids:
                uff_guard.mark_foreign_origin_seen()
        try:
            op.set_show(False)
            op.new()
            if inv_before.status != "complete":
                # Initial inventory unverified: never claim pre-existing GUI PIDs via set difference!
                if uff_guard is not None:
                    uff_guard.mark_foreign_origin_seen()
                owned_pids = set()
            else:
                inv_after = oc.inspect_origin_process_inventory()
                if inv_after.status != "complete":
                    if uff_guard is not None:
                        uff_guard.mark_foreign_origin_seen()
                    owned_pids = set()
                else:
                    cand_pids = inv_after.pids - pids_before
                    if len(cand_pids) > 1:
                        # Multiple Origin PIDs appeared in the launch window -> ambiguous ownership!
                        if uff_guard is not None:
                            uff_guard.mark_foreign_origin_seen()
                        owned_pids = set()
                    else:
                        owned_pids = cand_pids
                        if out_creation_times is not None:
                            out_creation_times.clear()
                            for proc in inv_after.processes:
                                if int(proc.pid) in owned_pids and proc.creation_time_100ns is not None:
                                    out_creation_times[int(proc.pid)] = int(proc.creation_time_100ns)
                        if uff_guard is not None and (
                            not owned_pids
                            or (
                                os.name == "nt"
                                and (
                                    out_creation_times is None
                                    or any(int(p) not in out_creation_times for p in owned_pids)
                                )
                            )
                        ):
                            uff_guard.mark_foreign_origin_seen()
            break
        except Exception as exc:
            last_err = exc
            _safe_origin_exit(op)
            time.sleep(1.5 * (attempt + 1))
    else:
        diag = oc.format_origin_failure_report(
            last_err or RuntimeError("OriginPro COM initialization failed"),
            stage="session_start",
            operation=operation,
        )
        oc.record_session_diagnostic(diag)
        raise RuntimeError(
            f"Failed to initialize OriginPro COM session after 3 attempts [{diag.code}]: {last_err}"
        )
    try:
        oc.detect_live_session_capabilities(op)
    except Exception:
        pass
    return owned_pids


def _stop_session_watchdog(wd: Optional[Any]) -> None:
    if wd is not None:
        try:
            wd.stop()
        except Exception:
            pass


@contextmanager
def shared_origin_session(*, strict_isolation: bool = False) -> Iterator[Any]:
    """
    Hold one headless OriginPro COM session open across multiple `origin_session()` blocks
    (test suites / batch gallery rendering). Single-CLI behavior is unchanged when unused.
    Supports nested re-entry and automatic COM recovery on session corruption.
    """
    if _SHARED_ORIGIN_STATE.get("active") and _SHARED_ORIGIN_STATE.get("op") is not None:
        yield _SHARED_ORIGIN_STATE["op"]
        return

    with _interprocess_origin_lock():
        _reset_session_overlay_state()
        uff_guard = oc.OriginUffHygieneGuard()
        try:
            import originpro as op
        except Exception as exc:
            oc.record_session_diagnostic(
                oc.format_origin_failure_report(exc, stage="session_start", operation="import_originpro")
            )
            raise

        _SHARED_ORIGIN_STATE.update(
            {
                "active": False,
                "op": None,
                "strict_isolation": bool(strict_isolation),
                "healthy": True,
                "cold_starts": 0,
                "reuses": 0,
                "recoveries": 0,
                "owned_pids": set(),
                "watchdog": None,
                "uff_guard": uff_guard,
                "foreign_origin_seen": False,
            }
        )
        owned_cts: Dict[int, int] = {}
        try:
            owned_pids = _open_fresh_origin_handle(
                op, operation="shared_origin_session", uff_guard=uff_guard, out_creation_times=owned_cts
            )
        except BaseException:
            uff_guard.restore_after()
            raise
        wd = oc.OriginModalWatchdog(owned_pids, owned_creation_times=owned_cts).start() if owned_pids else None
        _SHARED_ORIGIN_STATE["active"] = True
        _SHARED_ORIGIN_STATE["op"] = op
        _SHARED_ORIGIN_STATE["cold_starts"] = 1
        _SHARED_ORIGIN_STATE["owned_pids"] = set(owned_pids)
        _SHARED_ORIGIN_STATE["watchdog"] = wd

        try:
            yield op
        except BaseException as exc:
            cur_wd = _SHARED_ORIGIN_STATE.get("watchdog")
            blk = cur_wd.blocked_error if cur_wd is not None else None
            if blk is not None and not isinstance(exc, oc.OriginModalBlockedError):
                raise blk from exc
            raise
        finally:
            cur_op = _SHARED_ORIGIN_STATE.get("op") or op
            cur_wd = _SHARED_ORIGIN_STATE.get("watchdog")
            cur_owned = set(_SHARED_ORIGIN_STATE.get("owned_pids") or ())
            prev_foreign = bool(_SHARED_ORIGIN_STATE.get("foreign_origin_seen"))
            _SHARED_ORIGIN_STATE["active"] = False
            _SHARED_ORIGIN_STATE["op"] = None
            _SHARED_ORIGIN_STATE["strict_isolation"] = False
            _SHARED_ORIGIN_STATE["owned_pids"] = set()
            _SHARED_ORIGIN_STATE["watchdog"] = None
            _SHARED_ORIGIN_STATE["uff_guard"] = None
            _SHARED_ORIGIN_STATE["foreign_origin_seen"] = False
            _reset_session_overlay_state()
            try:
                exc_exit = _safe_origin_exit(cur_op, owned_pids=cur_owned)
                if exc_exit is not None:
                    oc.record_session_diagnostic(
                        oc.format_origin_failure_report(
                            exc_exit, stage="session_cleanup", operation="op.exit"
                        )
                    )
            finally:
                _stop_session_watchdog(cur_wd)
                foreign_seen = prev_foreign or bool(getattr(cur_wd, "foreign_origin_seen", False))
                uff_guard.restore_after(foreign_origin_seen=foreign_seen)


@contextmanager
def origin_session() -> Iterator[Any]:
    """Context-managed headless OriginPro COM session with inter-process mutex, optional shared reuse & retry backoff."""
    if _SHARED_ORIGIN_STATE.get("active") and _SHARED_ORIGIN_STATE.get("op") is not None:
        op = _SHARED_ORIGIN_STATE["op"]
        need_recover = not bool(_SHARED_ORIGIN_STATE.get("healthy", True))
        po_obj = getattr(op, "po", None)
        if po_obj is not None and not bool(po_obj):
            need_recover = True
        cur_wd = _SHARED_ORIGIN_STATE.get("watchdog")
        if cur_wd is not None and cur_wd.blocked_error is not None:
            need_recover = True

        if not need_recover:
            _reset_session_overlay_state(preserve_live_op=op)
            try:
                op.set_show(False)
                op.new()
                _cleanup_shared_session_labtalk_vars(op)
                if oc.get_session_capabilities().detected_via == "default_unprobed":
                    try:
                        oc.detect_live_session_capabilities(op)
                    except Exception:
                        pass
                _SHARED_ORIGIN_STATE["reuses"] = int(_SHARED_ORIGIN_STATE.get("reuses") or 0) + 1
            except Exception:
                need_recover = True

        if need_recover:
            old_wd = _SHARED_ORIGIN_STATE.get("watchdog")
            _stop_session_watchdog(old_wd)
            if bool(getattr(old_wd, "foreign_origin_seen", False)):
                _SHARED_ORIGIN_STATE["foreign_origin_seen"] = True
            _SHARED_ORIGIN_STATE["watchdog"] = None
            old_owned = set(_SHARED_ORIGIN_STATE.get("owned_pids") or ())
            _SHARED_ORIGIN_STATE["owned_pids"] = set()
            _safe_origin_exit(op, owned_pids=old_owned)
            _reset_session_overlay_state()
            outer_uff_guard = _SHARED_ORIGIN_STATE.get("uff_guard")
            new_cts: Dict[int, int] = {}
            new_pids = _open_fresh_origin_handle(
                op, operation="shared_origin_recover", uff_guard=outer_uff_guard, out_creation_times=new_cts
            )
            if outer_uff_guard is not None and getattr(outer_uff_guard, "_foreign_seen", False):
                _SHARED_ORIGIN_STATE["foreign_origin_seen"] = True
            _SHARED_ORIGIN_STATE["owned_pids"] = set(new_pids)
            _SHARED_ORIGIN_STATE["watchdog"] = (
                oc.OriginModalWatchdog(new_pids, owned_creation_times=new_cts).start() if new_pids else None
            )
            _SHARED_ORIGIN_STATE["healthy"] = True
            _SHARED_ORIGIN_STATE["cold_starts"] = int(_SHARED_ORIGIN_STATE.get("cold_starts") or 0) + 1
            _SHARED_ORIGIN_STATE["recoveries"] = int(_SHARED_ORIGIN_STATE.get("recoveries") or 0) + 1
            _SHARED_ORIGIN_STATE["reuses"] = int(_SHARED_ORIGIN_STATE.get("reuses") or 0) + 1

        if _SHARED_ORIGIN_STATE.get("strict_isolation"):
            _assert_shared_session_isolated(op, stage="before_yield")

        try:
            yield op
        except BaseException as exc:
            cur_wd = _SHARED_ORIGIN_STATE.get("watchdog")
            blk = cur_wd.blocked_error if cur_wd is not None else None
            if blk is not None:
                _SHARED_ORIGIN_STATE["healthy"] = False
                if not isinstance(exc, oc.OriginModalBlockedError):
                    raise blk from exc
            if _is_fatal_origin_com_error(exc, op):
                _SHARED_ORIGIN_STATE["healthy"] = False
            raise
        finally:
            _reset_session_overlay_state(preserve_live_op=op)
            if _SHARED_ORIGIN_STATE.get("healthy", True):
                try:
                    # Release any active .opju file lock held by Origin64.exe before callers promote/move saved outputs.
                    op.new()
                except Exception:
                    _SHARED_ORIGIN_STATE["healthy"] = False
        return

    with _interprocess_origin_lock():
        _reset_session_overlay_state()
        uff_guard = oc.OriginUffHygieneGuard()
        try:
            import originpro as op
        except Exception as exc:
            oc.record_session_diagnostic(
                oc.format_origin_failure_report(exc, stage="session_start", operation="import_originpro")
            )
            raise

        owned_cts: Dict[int, int] = {}
        try:
            owned_pids = _open_fresh_origin_handle(
                op, operation="origin_session", uff_guard=uff_guard, out_creation_times=owned_cts
            )
        except BaseException:
            uff_guard.restore_after()
            raise
        wd = oc.OriginModalWatchdog(owned_pids, owned_creation_times=owned_cts).start() if owned_pids else None

        try:
            yield op
        except BaseException as exc:
            if wd is not None and wd.blocked_error is not None and not isinstance(exc, oc.OriginModalBlockedError):
                raise wd.blocked_error from exc
            raise
        finally:
            _reset_session_overlay_state()
            try:
                exc_exit = _safe_origin_exit(op, owned_pids=owned_pids)
                if exc_exit is not None:
                    oc.record_session_diagnostic(
                        oc.format_origin_failure_report(
                            exc_exit, stage="session_cleanup", operation="op.exit"
                        )
                    )
            finally:
                _stop_session_watchdog(wd)
                foreign_seen = bool(getattr(wd, "foreign_origin_seen", False))
                uff_guard.restore_after(foreign_origin_seen=foreign_seen)


def _needs_com_text_shield(caps: Optional[Any] = None) -> bool:
    """Return True when the active OriginPro build requires transient COM text shielding during `expGraph`."""
    c = caps if caps is not None else oc.get_session_capabilities()
    return bool(getattr(c, "needs_com_text_shield", True))


def _refresh_graph_for_measure(op: Any, gp: Any) -> None:
    """Force OriginPro to recompute `GraphObject` bounding boxes before LabTalk `left/top/width/height` reads."""
    if op is None or gp is None:
        return
    gn = str(getattr(gp, "name", "") or "").strip()
    if gn:
        try:
            op.lt_exec(f'win -a "{gn}"; doc -uw; sec -p 0.05;')
        except Exception:
            pass


def _query_grobj_lt_bbox_page_pct(
    op: Any,
    gp: Any,
    layer_num_1based: int,
    obj_name: str,
    *,
    refresh: bool = False,
) -> Optional[Tuple[float, float, float, float]]:
    """
    Read REAL Origin rendered bounding box `(left_pct, top_pct, width_pct, height_pct)` in Page-%
    directly from LabTalk `{obj_name}.left/top/width/height` divided by `page.width`/`page.height`
    (both in Origin logical units). Returns `None` when live LabTalk metrics are unavailable.
    """
    if op is None or gp is None or not obj_name:
        return None
    for attempt in range(3):
        try:
            if attempt > 0:
                time.sleep(0.05)
            activate_layer(op, gp, int(layer_num_1based))
            if refresh or attempt > 0:
                _refresh_graph_for_measure(op, gp)
                activate_layer(op, gp, int(layer_num_1based))
            pw_lt = oc.lt_float_safe(op, "page.width")
            ph_lt = oc.lt_float_safe(op, "page.height")
            lf = oc.lt_float_safe(op, f"{obj_name}.left")
            tp = oc.lt_float_safe(op, f"{obj_name}.top")
            wd = oc.lt_float_safe(op, f"{obj_name}.width")
            ht = oc.lt_float_safe(op, f"{obj_name}.height")
            if not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
                for v in (pw_lt, ph_lt, lf, tp, wd, ht)
            ):
                continue
            pw_f, ph_f = float(pw_lt), float(ph_lt)
            wd_f, ht_f = float(wd), float(ht)
            if pw_f <= 0.0 or ph_f <= 0.0 or wd_f <= 0.0 or ht_f <= 0.0:
                continue
            l_pct = (float(lf) / pw_f) * 100.0
            t_pct = (float(tp) / ph_f) * 100.0
            w_pct = (wd_f / pw_f) * 100.0
            h_pct = (ht_f / ph_f) * 100.0
            if not (-50.0 <= l_pct <= 150.0 and -50.0 <= t_pct <= 150.0 and 0.0 < w_pct <= 180.0 and 0.0 < h_pct <= 180.0):
                continue
            return (l_pct, t_pct, w_pct, h_pct)
        except Exception:
            continue
    return None


def _set_grobj_lt_left_top_page_pct(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    obj_name: str,
    left_pct: float,
    top_pct: float,
) -> bool:
    """
    Pin a native `GraphObject`'s top-left corner (`attach=1`) to exact Page-% coordinates using
    Origin's live logical units (`page.width` / `page.height`), avoiding `Dimension.Units` drift.
    Returns True if applied via LabTalk LU, False when caller should fall back to `oc.set_grobj_page_pct`.
    """
    if op is None or gp is None or gl is None or not obj_name:
        return False
    try:
        activate_layer(op, gp, int(layer_num_1based))
        pw_lt = oc.lt_float_safe(op, "page.width")
        ph_lt = oc.lt_float_safe(op, "page.height")
        if (
            pw_lt is None
            or ph_lt is None
            or not (math.isfinite(float(pw_lt)) and math.isfinite(float(ph_lt)))
            or float(pw_lt) <= 0.0
            or float(ph_lt) <= 0.0
        ):
            return False
        left_lu = (float(left_pct) / 100.0) * float(pw_lt)
        top_lu = (float(top_pct) / 100.0) * float(ph_lt)
        gl.lt_exec(f"{obj_name}.attach=1; {obj_name}.left={left_lu:.2f}; {obj_name}.top={top_lu:.2f};")
        return True
    except Exception:
        return False


def compute_real_measured_legend_placement(
    *,
    real_w_pct: float,
    real_h_pct: float,
    frame_rect_pct: Tuple[float, float, float, float],
    pos_mode: str,
    horizontal: bool,
    is_interior_leg: bool,
    is_grid_hdr: bool,
    is_shared_band: bool,
    use_explicit_rect: bool,
    has_box_sw: bool = False,
    n_rows: int = 1,
) -> Tuple[float, float]:
    """
    Compute exact `(left_pct, top_pct)` for a native `Legend` from Origin's REAL measured
    `(real_w_pct, real_h_pct)` bounding box so centered horizontal and corner vertical legends
    stay strictly inside their plot frame / band / page bounds.
    """
    l_p, t_p, w_p, h_p = [float(v) for v in frame_rect_pct]
    rw = max(0.5, float(real_w_pct))
    rh = max(0.5, float(real_h_pct))
    pmode = str(pos_mode or "corner_upper_left")

    if horizontal or is_grid_hdr or is_shared_band:
        cx_target = l_p + 0.5 * w_p
        left_pct = cx_target - 0.5 * rw
        if is_grid_hdr:
            top_pct = max(1.2, t_p - rh - 1.8)
            left_pct = max(1.2, min(98.8 - rw, left_pct))
        elif is_shared_band:
            top_pct = max(1.0, t_p + 0.5 * max(0.0, h_p - rh))
            left_pct = max(1.2, min(98.8 - rw, left_pct))
        elif is_interior_leg:
            pad_x = 1.25 if w_p >= 35.0 else 0.9
            top_pad = (2.0 if n_rows == 1 else 1.6) if has_box_sw else (1.8 if h_p < 42.0 else 2.4)
            top_pct = t_p + top_pad
            min_l = l_p + pad_x
            max_l = l_p + w_p - pad_x - rw
            if max_l >= min_l:
                left_pct = max(min_l, min(max_l, left_pct))
            else:
                left_pct = cx_target - 0.5 * rw
            min_t = t_p + 1.0
            max_t = t_p + h_p - 1.2 - rh
            if max_t >= min_t:
                top_pct = max(min_t, min(max_t, top_pct))
        elif use_explicit_rect:
            min_l = max(1.0, l_p + 0.5)
            max_l = min(99.0 - rw, l_p + w_p - 0.5 - rw)
            left_pct = max(min_l, min(max_l, left_pct)) if max_l >= min_l else max(1.0, min(99.0 - rw, left_pct))
            top_pct = max(1.0, t_p + 0.5 * max(0.0, h_p - rh))
        else:
            top_pct = t_p + 2.0
            left_pct = max(1.2, min(98.8 - rw, left_pct))
    else:
        r_pad = 1.6 if w_p < 40.0 else 2.2
        # OriginPro `Legend.width` systematically under-reports `\l(...)` line-swatch width by ~25% on
        # right-anchored vertical legends; reserve extra right padding so labels never graze the right border.
        r_pad_eff = r_pad + min(2.4, 0.28 * rw)
        l_pad = 1.6 if w_p < 40.0 else 2.4
        t_pad = 1.8 if h_p < 45.0 else 2.8
        b_pad = 2.0 if h_p < 45.0 else 3.0
        if pmode == "page_upper_right":
            left_pct = max(l_p, min(98.2 - rw, l_p + w_p - rw - 0.8))
            top_pct = max(1.6, t_p)
        elif pmode == "corner_upper_right":
            left_pct = l_p + w_p - rw - r_pad_eff
            top_pct = t_p + t_pad
        elif pmode == "corner_lower_left":
            left_pct = l_p + l_pad
            top_pct = t_p + h_p - rh - b_pad
        elif pmode == "corner_lower_right":
            left_pct = l_p + w_p - rw - r_pad_eff
            top_pct = t_p + h_p - rh - b_pad
        else:
            left_pct = l_p + l_pad
            top_pct = t_p + t_pad

        if is_interior_leg:
            pad_x = 1.25 if w_p >= 35.0 else 0.9
            min_l = l_p + pad_x
            max_l = l_p + w_p - pad_x - rw
            if max_l >= min_l:
                left_pct = max(min_l, min(max_l, left_pct))
            else:
                left_pct = l_p + 0.5 * (w_p - rw)
            min_t = t_p + 1.0
            max_t = t_p + h_p - 1.2 - rh
            if max_t >= min_t:
                top_pct = max(min_t, min(max_t, top_pct))

    left_pct = max(0.8, min(max(0.8, 99.2 - rw), left_pct))
    top_pct = max(0.8, min(max(0.8, 99.2 - rh), top_pct))
    return (round(left_pct, 3), round(top_pct, 3))


def _unwrap_origin_cmd_balanced(s: str, prefix: str) -> str:
    """Unwrap balanced Origin escape wrappers like `\\b(...)` or `\\f:Times New Roman(...)`."""
    out = s
    while True:
        idx = out.find(prefix)
        if idx < 0:
            break
        start_inner = idx + len(prefix)
        depth = 1
        pos = start_inner
        while pos < len(out) and depth > 0:
            if out[pos] == "(" and (pos == 0 or out[pos - 1] != "\\"):
                depth += 1
            elif out[pos] == ")" and (pos == 0 or out[pos - 1] != "\\"):
                depth -= 1
            pos += 1
        if depth == 0:
            out = out[:idx] + out[start_inner : pos - 1] + out[pos:]
        else:
            break
    return out


def _unwrap_any_origin_font_override(s: str) -> str:
    """Unwrap any balanced `\\f:<Family>(...)` inline font override while keeping rich math escapes intact."""
    out = s
    while True:
        m = re.search(r"\\f:[^()]+\(", out, flags=re.IGNORECASE)
        if not m:
            break
        out = _unwrap_origin_cmd_balanced(out, m.group(0))
    return out


def prepare_plot_label_rich_text(raw_text: str, format_math: bool = True) -> str:
    """
    Prepare clean Origin `tr.Label` / native `GraphObject` rich text (`\\i(...)`, `\\-(...)`, `\\+(...)`, `\\g(...)`)
    without inline `\\f:...(...)` font overrides or full-text `\\b(...)` wrappers so Theme/property-level
    `Face` and `Bold` control typography cleanly and self-generated `.opju` passes `origin_edit_engine` gates.
    """
    s = str(raw_text or "").strip()
    if not s:
        return ""
    s = _unwrap_any_origin_font_override(s)
    s = _unwrap_origin_cmd_balanced(s, "\\b(")
    if format_math:
        s = ot.format_origin_axis_title(s, bold=False)
    s = ot.convert_unicode_scripts_to_origin(s)
    s = re.sub(r"\bOhm\b", lambda _: "\\g(W)", s)
    s = s.replace("-CF2-", "-CF\\-(2)-").replace("-CF3", "-CF\\-(3)")
    s = _unwrap_any_origin_font_override(s)
    s = _unwrap_origin_cmd_balanced(s, "\\b(")
    return s.strip()


def sanitize_origin_short_name(
    name: str,
    default: Optional[str] = None,
    max_len: Optional[int] = None,
    *,
    allow_underscore: bool = False,
) -> str:
    """
    Canonical Origin short/object name sanitizer:
    - `allow_underscore=False` (default for worksheets/books/graphs): strict ASCII `[A-Za-z0-9]`,
      default `'Sheet1'`, `max_len=24`, prefixing leading digits with `'S'` (Origin silently strips `'_'`).
    - `allow_underscore=True` (for LayoutPage `GraphObject` names such as `Panel_<id>` / `Tag_<id>`):
      collapses non-`[A-Za-z0-9_]` runs into `'_'`, strips edge `'_'`, default `'ComposeFig'`, `max_len=13`,
      and prefixes `default` if empty or not starting with an ASCII letter.
    """
    if allow_underscore:
        eff_def = "ComposeFig" if default is None else str(default)
        eff_max = 13 if max_len is None else int(max_len)
        clean = re.sub(r"[^A-Za-z0-9_]+", "_", str(name or "").strip()).strip("_")
        if not clean or not clean[0].isalpha():
            clean = f"{eff_def}_{clean}" if clean else eff_def
        return clean[:eff_max]
    eff_def = "Sheet1" if default is None else str(default)
    eff_max = 24 if max_len is None else int(max_len)
    cleaned = "".join(ch for ch in str(name or "") if ch.isascii() and ch.isalnum())
    if not cleaned:
        cleaned = "".join(ch for ch in eff_def if ch.isascii() and ch.isalnum()) or "Sheet1"
    if cleaned[0].isdigit():
        cleaned = f"S{cleaned}"
    return cleaned[:eff_max]


def unique_origin_short_name(name: str, used: set[str], default: str = "Sheet", max_len: int = 24) -> str:
    """Return an Origin short name unique within `used` (alphanumeric only, no underscores)."""
    base = sanitize_origin_short_name(name, default=default, max_len=max_len)
    cand = base
    idx = 2
    while cand in used:
        suffix = str(idx)
        cand = f"{base[: max(1, max_len - len(suffix))]}{suffix}"
        idx += 1
    used.add(cand)
    return cand


def _hex_to_origin_color(op: Any, hex_str: str) -> Any:
    r, g, b = ot.parse_hex_rgb(hex_str or "#3E86DE")
    if r == 0 and g == 0 and b == 0:
        r, g, b = 1, 1, 1
    return op.ocolor((r, g, b))


def get_font_id(op: Any, family: Optional[str] = None) -> int:
    """Resolve Origin's runtime LabTalk integer Font ID for `family` (defaults to active preset font)."""
    fam = str(family or get_active_spec()["font_family"]).strip()
    try:
        return int(op.po.LT_evaluate(f'font("{fam}")'))
    except Exception:
        return 0


def get_font_face_dword(op: Any, family: Optional[str] = None) -> int:
    """Resolve Origin's internal `TreeNode` `Font.Face` DWORD for `family` (used by `tr.Label.Face`)."""
    fam = str(family or get_active_spec()["font_family"]).strip()
    key = (id(op), fam)
    if key in _FONT_FACE_CACHE:
        return _FONT_FACE_CACHE[key]
    dword = 1852392883
    try:
        prev_pe = op.pe.cd()
        f_lt = get_font_id(op, fam)
        gp_tmp = op.new_graph()
        if f_lt > 0:
            gp_tmp[0].lt_exec(f"YL.font = {f_lt};")
        val = int(gp_tmp[0].obj.GraphObjects["YL"].Theme.Font.GetIntValue("Face"))
        if val != 0:
            dword = val
        gp_tmp.destroy()
        op.pe.cd(prev_pe)
    except Exception:
        pass
    _FONT_FACE_CACHE[key] = dword
    return dword


def get_tnr_face_dword(op: Any) -> int:
    """Backward-compatible alias resolving the active preset's `Font.Face` DWORD (`Times New Roman` or `Arial`)."""
    return get_font_face_dword(op)


activate_layer = pio.activate_layer


def set_graph_page_inches(gp: Any, width_in: float = 8.0, height_in: float = 6.0) -> None:
    """
    Set GraphPage physical canvas dimensions in inches (`Units = 0`) and record exact target
    dimensions so `export_origin_publication_figures` re-locks them right before `expGraph`.
    NEVER use `page.unit=2` in LabTalk (which is pixels on Page and shrinks canvas to 7x5 px).
    """
    w_f, h_f = float(width_in), float(height_in)
    oc.safe_set_page_inches(gp, w_f, h_f)
    try:
        _PAGE_TARGET_INCHES[gp.name] = (w_f, h_f)
    except Exception:
        pass


def build_origin_grid_lt_clause(
    spec: Optional[Dict[str, Any]] = None,
    *,
    allow_x: bool = True,
    allow_y: bool = True,
) -> str:
    """Return OriginPro LabTalk major gridline configuration honoring active spec opt-in settings."""
    sp = spec if isinstance(spec, dict) else get_active_spec()
    gx = bool(allow_x and sp.get("grid_x", False))
    gy = bool(allow_y and sp.get("grid_y", False))
    if not gx and not gy:
        return "layer.x.grid.show=0; layer.y.grid.show=0; "
    g_col = ot.hex_to_origin_rgb_int(str(sp.get("grid_color") or "#D8E0EA"))
    g_st_tok = str(sp.get("grid_style") or "dashed").strip().lower()
    g_type = 0 if g_st_tok == "solid" else (3 if g_st_tok == "dotted" else 2)
    g_w = max(0.3, float(sp.get("grid_lw_pt", 0.8)))
    parts: List[str] = [f"layer.x.grid.show={1 if gx else 0}; layer.y.grid.show={1 if gy else 0}; "]
    if gx:
        parts.append(
            f"layer.x.grid.majorColor={g_col}; layer.x.grid.majorType={g_type}; "
            f"layer.x.grid.majorWidth={g_w}; layer.x.grid.minorShow=0; layer.x.grid.opposite=0; "
        )
    if gy:
        parts.append(
            f"layer.y.grid.majorColor={g_col}; layer.y.grid.majorType={g_type}; "
            f"layer.y.grid.majorWidth={g_w}; layer.y.grid.minorShow=0; layer.y.grid.opposite=0; "
        )
    return "".join(parts)


def sanitize_layer_frames_and_grids(
    gl: Any,
    remove_default_legend: bool = True,
    *,
    op: Optional[Any] = None,
    gp: Optional[Any] = None,
    layer_num_1based: Optional[int] = None,
    allow_grid_x: bool = False,
    allow_grid_y: bool = False,
) -> None:
    """
    Suppress `Light Grids` system theme box/grid clutter while preserving active native axis titles,
    legends, and opt-in modern gridlines (`allow_grid_x` / `allow_grid_y`):
    - Apply active spec's gridline state (default off)
    - Clear box/background on native axis titles (`XB`, `YL`, `YR`, `XT`, `ZF`, `ZB`), hiding only unconfigured ones
    - Remove default `Legend` only when no native legend has been configured on `(gp.name, layer_num_1based)`
    """
    lay_n = int(layer_num_1based or 1)
    if op is not None and gp is not None and layer_num_1based is not None:
        activate_layer(op, gp, lay_n)
    gl.lt_exec(build_origin_grid_lt_clause(allow_x=allow_grid_x, allow_y=allow_grid_y))

    active_ax_on_layer: set[str] = set()
    has_cfg_legend = False
    if gp is not None:
        gname = str(getattr(gp, "name", "") or "")
        active_ax_on_layer = {
            str(it.get("obj_name") or "")
            for it in _PENDING_AXIS_TITLES.get(gname, ())
            if int(it.get("layer_num") or 1) == lay_n and str(it.get("text") or "").strip()
        }
        has_cfg_legend = any(
            int(it.get("layer_num") or 1) == lay_n for it in _PENDING_LEGENDS.get(gname, ())
        )

    for nm in ("XB", "YL", "YR", "XT"):
        try:
            if nm in active_ax_on_layer:
                gl.lt_exec(f"if (exist({nm}, 16)) {{ {nm}.box=0; {nm}.background=0; }};")
            else:
                gl.lt_exec(f"if (exist({nm}, 16)) {{ {nm}.show=0; {nm}.box=0; {nm}.background=0; }};")
        except Exception:
            pass
    if remove_default_legend and not has_cfg_legend:
        gl.lt_exec("label -r Legend;")


def _split_balanced_two_lines(text: str, max_chars: int = 12) -> List[str]:
    s = ot.clean_semantic_sample_name(str(text or "").strip(), True)
    if len(s) <= max_chars or " " not in s:
        return [s]
    # Keep short "Sample N" / "State N" tokens on one crisp line
    if re.match(r"^(?:Sample|State|Group|Cell)\s+#?\d+$", s, flags=re.IGNORECASE):
        return [s]
    mid = len(s) // 2
    spaces = [i for i, ch in enumerate(s) if ch == " "]
    best = min(spaces, key=lambda i: abs(i - mid))
    l1, l2 = s[:best].strip(), s[best + 1 :].strip()
    if not l1 or not l2:
        return [s]
    return [l1, l2]


def render_categorical_x_labels_clean(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    categories: Sequence[str],
    *,
    xlim_lo: float = 0.4,
    xlim_hi: Optional[float] = None,
    tick_label_pt: Optional[float] = None,
    color_int: Optional[int] = None,
    show_outward_ticks: bool = False,
    dataset_range: Optional[str] = None,
) -> bool:
    """
    Configure 100% native Origin X-axis categorical labels (`layer.x.showLabels=1`, optional 1-based
    `Text from dataset` `layer.x.label.type=2; dataset$=...` when `dataset_range` is given, horizontal when
    fitting slot width or `28°` tilted otherwise). Returns `True` when tilted (`rotate > 0`), `False` otherwise.
    """
    _ = (xlim_lo, xlim_hi, show_outward_ticks)
    n_cats = len(categories)
    if n_cats == 0:
        return False
    spec = get_active_spec()
    c_use = int(color_int) if color_int is not None else _active_ink_int()
    pt_full = float(spec["tick_label_pt"] if tick_label_pt is None else tick_label_pt)
    bold_i = int(spec["bold_int"])
    f_id = get_font_id(op) if op is not None else 0
    f_clause = f"layer.x.label.font={f_id}; " if f_id > 0 else ""

    activate_layer(op, gp, layer_num_1based)
    tgt_wh = _PAGE_TARGET_INCHES.get(gp.name)
    pw_in = tgt_wh[0] if tgt_wh else max(1.5, float(getattr(gp.obj, "Width", spec["page_rect_w_in"])))
    ph_in = tgt_wh[1] if tgt_wh else max(1.2, float(getattr(gp.obj, "Height", spec["page_rect_h_in"])))
    rect_c: Dict[int, Tuple[float, float, float, float, int, int]] = {}
    _lp, _tp, w_p, h_p, _uc, _ysl = _query_layer_rect_page_pct(op, gp, layer_num_1based, rect_c)
    lw_in = max(0.5, pw_in * (w_p / 100.0))
    lh_in = max(0.5, ph_in * (h_p / 100.0))

    is_fixed = int(round(oc.lt_float_safe(op, "layer.fixed") or 0)) == 1
    fac = float(oc.lt_float_safe(op, "layer.factor") or 1.0)
    upi = _origin_units_per_inch(spec)
    slot_in = lw_in / max(float(n_cats), 1.0)
    vis_lens: List[int] = []
    vis_ems: List[float] = []
    for raw_cat in categories:
        vis_s = re.sub(r"\\[A-Za-z+-]+\(([^()]*)\)", r"\1", ot.clean_semantic_sample_name(str(raw_cat), True))
        vis_lens.append(len(vis_s))
        vis_ems.append(
            sum(
                0.24
                if ch in " .,'|!"
                else (0.31 if ch in "iltfr1()-/" else (0.56 if (ch.isupper() or ch in "%+*=#") else 0.42))
                for ch in vis_s
            )
        )
    max_single_len = max(vis_lens, default=4)
    max_em_cat = max(vis_ems, default=2.5)
    fits_horiz = (
        (n_cats <= 6 and max_single_len <= 6)
        or (n_cats <= 4 and max_single_len <= 7)
        or (n_cats <= 6 and ((1.38 * max_em_cat * pt_full) / upi) <= 0.84 * slot_in)
    )
    is_tilted = not fits_horiz
    rot_deg = 45 if (is_tilted and n_cats >= 9) else (28 if is_tilted else 0)
    eff_pt = (min(pt_full, 20.5 if max_single_len <= 11 else 19.0) if is_tilted else pt_full)
    comp_pt = (eff_pt / max(fac, 0.1)) if is_fixed else ot.compensate_origin_layer_pt(eff_pt, lw_in, lh_in, pw_in, ph_in)

    ds_clause = f'layer.x.label.type=2; layer.x.label.dataset$="{dataset_range}"; ' if dataset_range else ""
    lim_lo_eff = float(xlim_lo) if xlim_lo is not None else 0.4
    lim_hi_eff = float(xlim_hi) if xlim_hi is not None else (float(n_cats) + 0.6)
    gl.lt_exec(
        f"layer.x.showLabels=1; layer.x.ticks=0; layer.x2.ticks=0; layer.x.minorTicks=0; layer.x.showMinorTicks=0; "
        f"layer.x.from={lim_lo_eff}; layer.x.to={lim_hi_eff}; layer.x.inc=1; layer.x.firstTick=1; "
        f"{ds_clause}{f_clause}"
        f"layer.x.label.pt={comp_pt:.4f}; layer.x.label.bold={bold_i}; "
        f"layer.x.label.color={c_use}; layer.x.label.rotate={rot_deg};"
    )
    register_categorical_x_layer(gp, layer_num_1based, tilted=is_tilted, max_em=max_em_cat)
    return is_tilted


def add_page_text_label(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    obj_name: str,
    rich_text: str,
    x_page_pct: float,
    y_page_pct: float,
    *,
    fontsize: float = 19.0,
    color_int: Optional[int] = None,
    rotate: int = 0,
    pos_scatter: int = 2,
    format_math: bool = True,
) -> None:
    """
    Queue a native borderless `GraphObject` text label in Page-% coordinates (`x_page_pct` from left,
    `y_page_pct` from top) to be materialized onto its owning `GLayer` (`attach=0`).
    `pos_scatter`: `0` = Center (`Horizontal=1`), `1` = Right-aligned (`Horizontal=2`), `2` = Left-aligned (`Horizontal=0`).
    """
    _ = (op, gl)
    txt = str(rich_text or "").strip()
    if not txt or gp is None:
        return
    c_use = int(color_int) if color_int is not None else _active_ink_int()
    _PENDING_TEXT_ITEMS.setdefault(gp.name, []).append(
        {
            "layer_num": int(layer_num_1based or 1),
            "obj_name": str(obj_name or "TxtLbl"),
            "x_pct": float(x_page_pct),
            "y_top_pct": float(y_page_pct),
            "text": txt,
            "format_math": bool(format_math),
            "fontsize": float(fontsize),
            "color_int": c_use,
            "rotate": int(rotate),
            "pos_scatter": int(pos_scatter),
        }
    )


def queue_overlay_data_text(
    op: Any,
    gp: Any,
    layer_num_1based: int,
    data_x: float,
    data_y: float,
    x_bounds: Tuple[float, float],
    y_bounds: Tuple[float, float],
    *,
    rich_text: str,
    fontsize: float = 18.0,
    color_int: Optional[int] = None,
    invert_x: bool = False,
    log_x: bool = False,
    log_y: bool = False,
    pos_scatter: int = 0,
    rotate: int = 0,
    dx_pct: float = 0.0,
    dy_top_pct: float = 0.0,
    format_math: bool = True,
    no_repel: bool = False,
    obj_name: str = "Callout",
) -> None:
    """Queue a data-anchored explanatory callout label to be materialized as a native `GraphObject` on `layer_num_1based`."""
    _ = op
    txt = str(rich_text or "").strip()
    if not txt or gp is None:
        return
    c_use = int(color_int) if color_int is not None else _active_ink_int()
    _PENDING_DATA_TEXT_ITEMS.setdefault(gp.name, []).append(
        {
            "layer_num": int(layer_num_1based),
            "obj_name": str(obj_name or "Callout"),
            "mode": "data_xy",
            "data_x": float(data_x),
            "data_y": float(data_y),
            "x_bounds": (float(x_bounds[0]), float(x_bounds[1])),
            "y_bounds": (float(y_bounds[0]), float(y_bounds[1])),
            "invert_x": bool(invert_x),
            "log_x": bool(log_x),
            "log_y": bool(log_y),
            "dx_pct": float(dx_pct),
            "dy_top_pct": float(dy_top_pct),
            "text": txt,
            "format_math": bool(format_math),
            "fontsize": float(fontsize),
            "color_int": c_use,
            "rotate": int(rotate),
            "pos_scatter": int(pos_scatter),
            "no_repel": bool(no_repel),
        }
    )


def score_box_corners(
    series_xy_list: Sequence[Dict[str, Any]],
    xlim: Tuple[float, float],
    ylim: Tuple[float, float],
    invert_x: bool = False,
    box_w_frac: float = 0.36,
    box_h_frac: float = 0.28,
    exclude_corners: Sequence[str] = (),
    *,
    invert_y: bool = False,
    log_x: bool = False,
    log_y: bool = False,
    obstacle_rects_pct: Sequence[Sequence[float]] = (),
    hline_ys: Sequence[float] = (),
    guide_points_frac: Sequence[Tuple[float, float]] = (),
    explicit_corner: Optional[str] = None,
    corner_priors: Optional[Dict[str, float]] = None,
    max_points_per_series: Optional[int] = None,
) -> Tuple[str, Dict[str, float]]:
    """
    Unified log/invert/bar-body/error-bar/guide/obstacle/hline-aware interior corner occupancy scorer.
    Returns `(chosen_corner, corner_scores_dict)` across `'corner_upper_left'`, `'corner_lower_right'`,
    `'corner_upper_right'`, and `'corner_lower_left'`.
    """
    x_lo, x_hi = min(xlim), max(xlim)
    y_lo, y_hi = min(ylim), max(ylim)
    bw = min(0.95, max(0.05, float(box_w_frac)))
    bh = min(0.95, max(0.05, float(box_h_frac)))

    excluded = set(exclude_corners)
    all_corners = [
        (0.0, 1.0 - bh, "corner_upper_left"),
        (1.0 - bw, 0.0, "corner_lower_right"),
        (1.0 - bw, 1.0 - bh, "corner_upper_right"),
        (0.0, 0.0, "corner_lower_left"),
    ]
    corners = [c for c in all_corners if c[2] not in excluded] or all_corners
    priors = corner_priors or {}
    scores: Dict[str, float] = {c[2]: float(priors.get(c[2], 0.0)) for c in corners}

    for obs in obstacle_rects_pct:
        if len(obs) < 4:
            continue
        il, it, iw, ih = float(obs[0]), float(obs[1]), float(obs[2]), float(obs[3])
        ix0, ix1 = il / 100.0, (il + iw) / 100.0
        iy1, iy0 = 1.0 - it / 100.0, 1.0 - (it + ih) / 100.0
        for cx, cy, label in corners:
            if min(ix1, cx + bw) > max(ix0, cx) and min(iy1, cy + bh) > max(iy0, cy):
                scores[label] += 1000.0

    for series in series_xy_list:
        raw_x = series.get("x")
        raw_y = series.get("y")
        if raw_x is None or raw_y is None or len(raw_x) == 0 or len(raw_y) == 0:
            continue
        is_bar_s = bool(series.get("is_bar", False))
        raw_yerr = series.get("y_err")
        has_yerr = raw_yerr is not None and (
            isinstance(raw_yerr, (int, float, np.number))
            or (hasattr(raw_yerr, "__len__") and len(raw_yerr) > 0)
        )
        step = max(1, len(raw_y) // int(max_points_per_series)) if max_points_per_series else 1
        xs_iter = raw_x[::step] if step > 1 else raw_x
        ys_iter = raw_y[::step] if step > 1 else raw_y
        yerr_iter: Optional[Any] = None
        if has_yerr:
            if isinstance(raw_yerr, (int, float, np.number)) and not isinstance(raw_yerr, bool):
                yerr_iter = [float(raw_yerr)] * len(ys_iter)
            elif hasattr(raw_yerr, "__getitem__") and hasattr(raw_yerr, "__len__"):
                yerr_iter = raw_yerr[::step] if step > 1 else raw_yerr

        if (
            not is_bar_s
            and not has_yerr
            and not log_x
            and not log_y
            and isinstance(xs_iter, np.ndarray)
            and isinstance(ys_iter, np.ndarray)
        ):
            x_span = max(x_hi - x_lo, 1e-9)
            y_span = max(y_hi - y_lo, 1e-9)
            xf = (xs_iter - x_lo) / x_span
            if invert_x:
                xf = 1.0 - xf
            yf = (ys_iter - y_lo) / y_span
            if invert_y:
                yf = 1.0 - yf
            for cx, cy, label in corners:
                mask = (xf >= cx) & (xf <= cx + bw) & (yf >= cy) & (yf <= cy + bh)
                scores[label] += float(int(np.sum(mask)))
            continue

        fy_base = 0.0
        bar_half_w = 0.0
        if is_bar_s:
            raw_base = series.get("bar_baseline", 0.0)
            base_y = (
                float(raw_base)
                if (raw_base is not None and not isinstance(raw_base, bool) and isinstance(raw_base, (int, float, np.number)))
                else 0.0
            )
            eff_base_y = max(y_lo, 1e-12) if (log_y and base_y <= 0.0) else base_y
            fy_base_raw = _map_data_to_frac(eff_base_y, y_lo, y_hi, False, log_y)
            fy_base = max(0.0, min(1.0, (1.0 - fy_base_raw) if invert_y else fy_base_raw))
            bar_half_w = min(0.055, max(0.015, 0.30 / max(len(xs_iter), 2)))

        for idx_pt, (xv, yv) in enumerate(zip(xs_iter, ys_iter)):
            if (
                isinstance(xv, bool)
                or isinstance(yv, bool)
                or not isinstance(xv, (int, float, np.number))
                or not isinstance(yv, (int, float, np.number))
                or not (math.isfinite(float(xv)) and math.isfinite(float(yv)))
            ):
                continue
            fx = _map_data_to_frac(float(xv), x_lo, x_hi, invert_x, log_x)
            fy_raw = _map_data_to_frac(float(yv), y_lo, y_hi, False, log_y)
            fy = (1.0 - fy_raw) if invert_y else fy_raw

            if is_bar_s:
                y_seg_lo = min(fy_base, fy)
                y_seg_hi = max(fy_base, fy)
                n_sub = max(6, int(math.ceil((y_seg_hi - y_seg_lo) / 0.05)) + 1)
                bx0, bx1 = fx - bar_half_w, fx + bar_half_w
                for cx, cy, label in corners:
                    if min(bx1, cx + bw) < max(bx0, cx):
                        continue
                    for k_sub in range(n_sub):
                        t_sub = k_sub / float(max(1, n_sub - 1))
                        fy_s = y_seg_lo + t_sub * (y_seg_hi - y_seg_lo)
                        if cy <= fy_s <= cy + bh:
                            scores[label] += 1.0
            else:
                for cx, cy, label in corners:
                    if cx <= fx <= cx + bw and cy <= fy <= cy + bh:
                        scores[label] += 1.0

            if yerr_iter is not None and idx_pt < len(yerr_iter):
                raw_ey = yerr_iter[idx_pt]
                if (
                    raw_ey is not None
                    and not isinstance(raw_ey, bool)
                    and isinstance(raw_ey, (int, float, np.number))
                    and math.isfinite(float(raw_ey))
                    and abs(float(raw_ey)) > 0.0
                ):
                    ey = abs(float(raw_ey))
                    for y_tip in (float(yv) + ey, float(yv) - ey, float(yv) + 0.5 * ey, float(yv) - 0.5 * ey):
                        if log_y and y_tip <= 0.0:
                            continue
                        fy_t_raw = _map_data_to_frac(y_tip, y_lo, y_hi, False, log_y)
                        fy_t = (1.0 - fy_t_raw) if invert_y else fy_t_raw
                        x_lo_chk = (fx - bar_half_w) if is_bar_s else fx
                        x_hi_chk = (fx + bar_half_w) if is_bar_s else fx
                        for cx, cy, label in corners:
                            if min(x_hi_chk, cx + bw) >= max(x_lo_chk, cx) and cy <= fy_t <= cy + bh:
                                scores[label] += 1.0

    for hy in hline_ys:
        fy_raw = _map_data_to_frac(float(hy), y_lo, y_hi, False, log_y)
        fy = (1.0 - fy_raw) if invert_y else fy_raw
        for _cx, cy, label in corners:
            if cy <= fy <= cy + bh:
                scores[label] += 6.0 if "right" in label else 2.0

    for gpt in guide_points_frac:
        if not isinstance(gpt, (list, tuple)) or len(gpt) < 2:
            continue
        gx, gy = float(gpt[0]), float(gpt[1])
        if not (math.isfinite(gx) and math.isfinite(gy)):
            continue
        for cx, cy, label in corners:
            if (cx - 0.02) <= gx <= (cx + bw + 0.02) and (cy - 0.02) <= gy <= (cy + bh + 0.02):
                scores[label] += 8.0

    best_corner = min(scores.keys(), key=lambda k: scores[k])
    chosen = best_corner
    if explicit_corner is not None and explicit_corner in scores:
        if scores[explicit_corner] >= 5.0 and scores[best_corner] < 1.0:
            chosen = best_corner
        else:
            chosen = explicit_corner
    return chosen, scores


def pick_cleanest_box_corner(
    series_xy_list: Sequence[Dict[str, Any]],
    xlim: Tuple[float, float],
    ylim: Tuple[float, float],
    invert_x: bool = False,
    box_w_frac: float = 0.36,
    box_h_frac: float = 0.28,
    exclude_corners: Sequence[str] = (),
    *,
    invert_y: bool = False,
    log_x: bool = False,
    log_y: bool = False,
    obstacle_rects_pct: Sequence[Sequence[float]] = (),
    hline_ys: Sequence[float] = (),
    guide_points_frac: Sequence[Tuple[float, float]] = (),
    explicit_corner: Optional[str] = None,
    corner_priors: Optional[Dict[str, float]] = None,
    max_points_per_series: Optional[int] = None,
) -> str:
    """
    Unified log/invert/bar-body/error-bar/guide/obstacle/hline-aware interior corner occupancy selector.
    Returns one of: `'corner_upper_left'`, `'corner_upper_right'`, `'corner_lower_left'`, `'corner_lower_right'`.
    """
    return score_box_corners(
        series_xy_list,
        xlim,
        ylim,
        invert_x=invert_x,
        box_w_frac=box_w_frac,
        box_h_frac=box_h_frac,
        exclude_corners=exclude_corners,
        invert_y=invert_y,
        log_x=log_x,
        log_y=log_y,
        obstacle_rects_pct=obstacle_rects_pct,
        hline_ys=hline_ys,
        guide_points_frac=guide_points_frac,
        explicit_corner=explicit_corner,
        corner_priors=corner_priors,
        max_points_per_series=max_points_per_series,
    )[0]


def configure_custom_legend(
    gl: Any,
    entries: Sequence[Tuple[Any, ...]],
    *,
    fontsize: float = 18.0,
    horizontal: bool = False,
    pos_mode: str = "corner_upper_left",
    layer_rect_pct: Tuple[float, float, float, float] = (16.0, 10.0, 76.0, 74.0),
    use_explicit_rect: bool = False,
    op: Optional[Any] = None,
    gp: Optional[Any] = None,
    layer_num_1based: int = 1,
) -> None:
    """
    Configure Origin's native `Legend` `GraphObject` on `gl` with live `\\l(layer.plot)` plot swatches,
    zero border (`box=0`), transparent background (`background=0`), and clean interior/band placement.
    `entries` accepts `(plot_idx_or_ref, label)` 2-tuples or `(plot_idx_or_ref, label, color_hex, swatch_kind)` 4-tuples.
    """
    lay_n = int(layer_num_1based or 1)
    if op is not None and gp is not None:
        activate_layer(op, gp, lay_n)

    if not entries or pos_mode == "none" or gp is None:
        gl.lt_exec("label -r Legend;")
        return

    norm_entries: List[Tuple[str, str, str, str]] = []
    for idx_e, item in enumerate(entries, start=1):
        raw_ref = item[0] if len(item) >= 1 else idx_e
        if isinstance(raw_ref, str) and raw_ref.strip():
            ref_s = raw_ref.strip()
            p_tok = ref_s if "." in ref_s else f"{lay_n}.{ref_s}"
        elif isinstance(raw_ref, (int, float)) and int(raw_ref) >= 1:
            p_tok = f"{lay_n}.{int(raw_ref)}"
        else:
            p_tok = f"{lay_n}.{idx_e}"

        if len(item) >= 4:
            lbl, c_hex, sw_kind = str(item[1]), str(item[2] or "#3E86DE"), str(item[3] or "line")
        elif len(item) == 3:
            lbl, c_hex, sw_kind = str(item[1]), str(item[2] or "#3E86DE"), "line_sphere"
        else:
            lbl = str(item[1])
            c_hex = "#3E86DE"
            sw_kind = "line_sphere"
        norm_entries.append((p_tok, lbl, c_hex, sw_kind))

    lst_leg = _PENDING_LEGENDS.setdefault(gp.name, [])
    lst_leg[:] = [
        it
        for it in lst_leg
        if not (int(it.get("layer_num") or 1) == lay_n and str(it.get("pos_mode")) == str(pos_mode))
    ]
    lst_leg.append(
        {
            "layer_num": lay_n,
            "entries": norm_entries,
            "fontsize": float(fontsize),
            "horizontal": bool(horizontal),
            "pos_mode": str(pos_mode),
            "fallback_rect_pct": tuple(float(v) for v in layer_rect_pct),
            "use_explicit_rect": bool(use_explicit_rect or str(pos_mode) == "shared_band"),
        }
    )


def _compute_compensated_layer_pt(
    op: Any,
    gp: Any,
    layer_num_1based: int,
    target_pt: float,
    rect_cache: Optional[Dict[int, Tuple[float, float, float, float, int, int]]] = None,
) -> float:
    """Convert desired physical point size into Origin layer-compensated `.fsize` for `GraphObject`s on `layer_num_1based`."""
    if op is None or gp is None:
        return float(target_pt)
    cache_use = rect_cache if rect_cache is not None else {}
    _lp, _tp, w_p, h_p, _uc, _ysl = _query_layer_rect_page_pct(op, gp, layer_num_1based, cache_use)
    activate_layer(op, gp, layer_num_1based)
    is_fixed = int(round(oc.lt_float_safe(op, "layer.fixed") or 0)) == 1
    fac = float(oc.lt_float_safe(op, "layer.factor") or 1.0)
    if is_fixed:
        return float(target_pt) / max(fac, 0.1)
    tgt_wh = _PAGE_TARGET_INCHES.get(gp.name)
    pw_in = tgt_wh[0] if tgt_wh else max(1.5, float(getattr(gp.obj, "Width", 8.0)))
    ph_in = tgt_wh[1] if tgt_wh else max(1.2, float(getattr(gp.obj, "Height", 6.0)))
    lw_in = max(0.3, pw_in * (w_p / 100.0))
    lh_in = max(0.3, ph_in * (h_p / 100.0))
    return ot.compensate_origin_layer_pt(float(target_pt), lw_in, lh_in, pw_in, ph_in)


def _read_physical_layer_pt(
    op: Any,
    gp: Any,
    layer_num_1based: int,
    raw_fsize: float,
    rect_cache: Optional[Dict[int, Tuple[float, float, float, float, int, int]]] = None,
    *,
    attach: Optional[int] = None,
) -> float:
    """
    Inverse of `_compute_compensated_layer_pt`: recover rendered physical point size from `GraphObject.fsize`.
    Empirically verified on OriginPro 2024: Origin scales `GraphObject.fsize` by the owning layer's
    `layer.factor` / `compute_origin_layer_scale` identically for both `attach == 0` and `attach == 1`.
    """
    _ = attach
    if op is None or gp is None:
        return float(raw_fsize)
    cache_use = rect_cache if rect_cache is not None else {}
    _lp, _tp, w_p, h_p, _uc, _ysl = _query_layer_rect_page_pct(op, gp, layer_num_1based, cache_use)
    activate_layer(op, gp, layer_num_1based)
    is_fixed = int(round(oc.lt_float_safe(op, "layer.fixed") or 0)) == 1
    fac = float(oc.lt_float_safe(op, "layer.factor") or 1.0)
    if is_fixed:
        return float(raw_fsize) * (fac if fac > 0.0 else 1.0)
    tgt_wh = _PAGE_TARGET_INCHES.get(gp.name)
    pw_in = tgt_wh[0] if tgt_wh else max(1.5, float(getattr(gp.obj, "Width", 8.0)))
    ph_in = tgt_wh[1] if tgt_wh else max(1.2, float(getattr(gp.obj, "Height", 6.0)))
    lw_in = max(0.3, pw_in * (w_p / 100.0))
    lh_in = max(0.3, ph_in * (h_p / 100.0))
    return float(raw_fsize) * ot.compute_origin_layer_scale(lw_in, lh_in, pw_in, ph_in)


def _apply_native_grobj_on_layer(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    obj_name: str,
    rich_text: str,
    *,
    physical_pt: float,
    color_int: int,
    rotate_deg: int = 0,
    x_lf: Optional[float] = None,
    y_lf: Optional[float] = None,
    h_align: int = 1,
    v_align: int = 1,
    box_frame: bool = False,
    rect_cache: Optional[Dict[int, Tuple[float, float, float, float, int, int]]] = None,
) -> None:
    """
    Create or update a native `GraphObject` under the canonical dual-anchor contract:
      - 2D Cartesian axis titles (`XB`, `XT`, `YL`, `YR`): strip template-born `AutoPos` (`label -r` + recreate)
        and bind exact `attach=0` layer data coordinates via `ls.frac_to_axis_data` (linear/inverted/log10) when
        both axes have non-degenerate spans, or bind exact `attach=1` (`UNITS_PAGE`) Page-% coordinates when an
        axis span is degenerate (never emitting `attach=0` layer-fraction on a 2D Cartesian layer).
      - Non-Cartesian axis titles (Polar / RADAR / Ternary / PIE): bind `attach=0` `[0..1]` Layer-Frame fraction.
      - Floating annotations (`Callout*`, `Note*`, `PnlTitle*`, `SigBrk_*`, etc.): place via `oc.set_grobj_page_pct`
        (`attach=1`, `UNITS_PAGE`) with horizontal margin clamping to eliminate LabTalk grid quantization.
    """
    lay_n = int(layer_num_1based or 1)
    face_dw = get_font_face_dword(op) if op is not None else 0
    if op is not None and gp is not None:
        activate_layer(op, gp, lay_n)

    def _find_layer_grobj(lay_wrapper: Any, target_name: str) -> Any:
        try:
            found = lay_wrapper.obj.GraphObjects[target_name]
            if found is not None:
                return found
        except Exception:
            pass
        t_low = target_name.lower()
        try:
            for item_go in lay_wrapper.obj.GraphObjects:
                if str(getattr(item_go, "Name", "") or "").lower() == t_low:
                    return item_go
        except Exception:
            pass
        return None

    # Resolve canonical anchor contract when explicit layer-fraction `(x_lf, y_lf)` placement is requested:
    # - 2D Cartesian axis titles (`XB`, `XT`, `YL`, `YR`): strip template-born `AutoPos` (`label -r` + recreate)
    #   and pin via `attach=1` (Page coordinates) so titles NEVER drift on rescale / axis-limit edits or reopen!
    # - Non-Cartesian axis titles (Polar / RADAR / Ternary / PIE): bind `attach=0` `[0..1]` Layer-Frame fraction.
    # - Floating annotations (`Callout*`, `Note*`, `PnlTitle*`, etc.): pin via `attach=1` Page-% coordinates.
    use_axis_data_anchor = False
    axis_xy_data: Tuple[float, float] = (0.0, 0.0)
    use_page_pct_anchor = False
    is_2d_cart_axis_title = False
    is_page_attached_legend = bool(obj_name == "Legend" and x_lf is not None and y_lf is not None and op is not None and gp is not None)
    if x_lf is not None and y_lf is not None and op is not None and gp is not None and obj_name not in ("Legend", "ZF", "ZB"):
        if obj_name in ("XB", "XT", "YL", "YR"):
            if oc.is_2d_cartesian_layer(op, getattr(gp, "name", ""), lay_n - 1):
                is_2d_cart_axis_title = True
                gl.lt_exec(f"if (exist({obj_name}, 16)) {{ label -r {obj_name}; }};")
                gl.lt_exec(f'label -{obj_name.lower()} "_";')
                use_page_pct_anchor = True
        else:
            use_page_pct_anchor = True

    go = _find_layer_grobj(gl, obj_name)

    if go is None:
        if obj_name == "Legend":
            gl.lt_exec("legend -r;")
        elif obj_name in ("XB", "YL", "YR", "XT", "ZF", "ZB"):
            gl.lt_exec(f'label -{obj_name.lower()} "_";')
        else:
            gl.lt_exec(f'label -s -n {obj_name} "_";')
        go = _find_layer_grobj(gl, obj_name)
        if go is None and obj_name == "Legend":
            oc.record_compat_warning(
                f"Native 'legend -r' did not create Legend on '{getattr(gp, 'name', '')}' L{lay_n}; falling back to named label."
            )
            gl.lt_exec('label -s -n Legend "_";')
            go = _find_layer_grobj(gl, obj_name)

    if go is not None:
        try:
            go.Text = str(rich_text)
        except Exception:
            pass
        if op is not None:
            try:
                tr_g = go.Theme
                if getattr(tr_g, "Font", None) is not None:
                    tr_g.Font.SetIntValue(int(face_dw), "Face")
                    tr_g.Font.SetIntValue(0, "AutoFace")
                if getattr(tr_g, "Alignment", None) is not None:
                    tr_g.Alignment.SetIntValue(int(h_align), "Horizontal")
                    tr_g.Alignment.SetIntValue(int(v_align), "Vertical")
                tr_g.SetIntValue(1, "Show")
                tr_g.SetIntValue(int(color_int), "Color")
                tr_g.SetIntValue(int(rotate_deg), "Angle")
                go.Theme = tr_g
            except Exception:
                pass

    # Origin scales `GraphObject.fsize` by owning layer scale even when `attach=1`, so always compensate
    # `comp_fs` AND set `attach=1` BEFORE any LabTalk width/height measurement so measured dimensions match `.opju` 1:1!
    will_attach_page = bool(use_page_pct_anchor or is_page_attached_legend)
    comp_fs = _compute_compensated_layer_pt(op, gp, lay_n, float(physical_pt), rect_cache)
    f_id = get_font_id(op) if op is not None else 0
    font_cl = f"{obj_name}.font={f_id}; " if f_id > 0 else ""
    if use_axis_data_anchor:
        pos_cl = f"{obj_name}.attach=0; {obj_name}.x={axis_xy_data[0]:.17g}; {obj_name}.y={axis_xy_data[1]:.17g};"
    elif will_attach_page:
        pos_cl = f"{obj_name}.attach=1;"
    elif x_lf is not None and y_lf is not None and not use_page_pct_anchor and not is_2d_cart_axis_title:
        pos_cl = f"{obj_name}.attach=0; {obj_name}.x={float(x_lf):.6f}; {obj_name}.y={float(y_lf):.6f};"
    else:
        pos_cl = ""
    bg_val = 1 if box_frame else 0
    gl.lt_exec(
        f"{obj_name}.show=1; {font_cl}{obj_name}.fsize={comp_fs:.4f}; {obj_name}.color={int(color_int)}; "
        f"{obj_name}.rotate={int(rotate_deg)}; {obj_name}.box=0; {obj_name}.background={bg_val}; {pos_cl}"
    )

    if use_page_pct_anchor and x_lf is not None and y_lf is not None:
        rcache = rect_cache if rect_cache is not None else {}
        l_p, t_p, w_p, h_p, u_c_cur, y_sl_cur = _query_layer_rect_page_pct(op, gp, lay_n, rcache)
        xp_pct = l_p + float(x_lf) * w_p
        y_top_pct = t_p + float(y_lf) * h_p
        active_spec = get_active_spec()
        tgt_wh = _PAGE_TARGET_INCHES.get(gp.name)
        pw_in = tgt_wh[0] if tgt_wh else max(1.5, float(getattr(gp.obj, "Width", 8.0)))
        ph_in = tgt_wh[1] if tgt_wh else max(1.5, float(getattr(gp.obj, "Height", 6.0)))
        upi = _origin_units_per_inch(active_spec)
        if is_2d_cart_axis_title:
            y_page_use = float(y_top_pct)
            meas_ax = _query_grobj_lt_bbox_page_pct(op, gp, lay_n, obj_name, refresh=True)
            if meas_ax is not None:
                _ml, _mt, obj_w_pct, obj_h_pct = meas_ax
                tk_pt_est = float(active_spec.get("tick_label_pt", max(5.0, float(physical_pt) * 0.85)))
                tgt_l_pct = xp_pct - 0.5 * obj_w_pct
                tgt_t_pct = y_page_use - 0.5 * obj_h_pct
                if obj_name == "XB" and u_c_cur != 7:
                    x_rot_deg = abs(float(oc.lt_float_safe(op, "layer.x.label.rotate") or 0.0))
                    x_tk_raw = oc.lt_float_safe(op, "layer.x.label.pt")
                    x_tk_pt = (
                        _read_physical_layer_pt(op, gp, lay_n, float(x_tk_raw), rcache)
                        if (x_tk_raw is not None and math.isfinite(float(x_tk_raw)) and float(x_tk_raw) > 0.0)
                        else tk_pt_est
                    )
                    x_tk_eff = max(tk_pt_est, min(28.0, float(x_tk_pt)))
                    x_tcode = oc.lt_float_safe(op, "layer.x.ticks")
                    x_out_add = 0.75 if (x_tcode is not None and math.isfinite(float(x_tcode)) and int(round(float(x_tcode))) in (2, 3)) else 0.0
                    if x_rot_deg >= 10.0:
                        cat_em = float(_CAT_X_MAX_EM.get((gp.name, int(lay_n)), 0.0))
                        if cat_em > 0.0:
                            rad_x = math.radians(x_rot_deg)
                            rot_drop_em = 1.25 * cat_em * math.sin(rad_x) + 1.85 * math.cos(rad_x) + 1.35
                            x_mult = max(2.15, min(9.2, rot_drop_em))
                        else:
                            x_mult = 2.15
                    else:
                        x_mult = 1.48
                    min_gap_in = ((x_mult + x_out_add) * x_tk_eff + 0.35 * float(physical_pt)) / 72.0
                    min_xb_top = (t_p + h_p) + (min_gap_in / max(ph_in, 1.0)) * 100.0
                    tgt_t_pct = max(tgt_t_pct, min_xb_top)
                elif obj_name == "XT" and u_c_cur != 7:
                    min_gap_in = (1.35 * tk_pt_est + 0.30 * float(physical_pt)) / 72.0
                    max_xt_bot = t_p - (min_gap_in / max(ph_in, 1.0)) * 100.0
                    tgt_t_pct = min(tgt_t_pct, max_xt_bot - obj_h_pct)
                elif obj_name == "YL" and u_c_cur != 7 and y_sl_cur != 0:
                    y_tk_raw = oc.lt_float_safe(op, "layer.y.label.pt")
                    y_tk_pt = (
                        _read_physical_layer_pt(op, gp, lay_n, float(y_tk_raw), rcache)
                        if (y_tk_raw is not None and math.isfinite(float(y_tk_raw)) and float(y_tk_raw) > 0.0)
                        else tk_pt_est
                    )
                    y_tk_eff = max(tk_pt_est, min(28.0, float(y_tk_pt)))
                    y_tcode = oc.lt_float_safe(op, "layer.y.ticks")
                    y_out_add = 0.90 if (y_tcode is not None and math.isfinite(float(y_tcode)) and int(round(float(y_tcode))) in (2, 3)) else 0.0
                    y_mult = (3.15 if pw_in < 5.0 else 2.25) + y_out_add
                    min_gap_in = (y_mult * y_tk_eff + 0.45 * float(physical_pt)) / 72.0
                    max_yl_r = l_p - (min_gap_in / max(pw_in, 1.0)) * 100.0
                    tgt_l_pct = min(tgt_l_pct, max_yl_r - obj_w_pct)
                elif obj_name == "YR" and u_c_cur != 7:
                    y2_tcode = oc.lt_float_safe(op, "layer.y2.ticks")
                    y2_out_add = 0.90 if (y2_tcode is not None and math.isfinite(float(y2_tcode)) and int(round(float(y2_tcode))) in (2, 3)) else 0.0
                    min_gap_in = (((2.55 if pw_in < 5.0 else 2.05) + y2_out_add) * tk_pt_est + 0.40 * float(physical_pt)) / 72.0
                    min_yr_l = (l_p + w_p) + (min_gap_in / max(pw_in, 1.0)) * 100.0
                    tgt_l_pct = max(tgt_l_pct, min_yr_l)
                tgt_l_pct = max(0.6, min(max(0.6, 99.4 - obj_w_pct), tgt_l_pct))
                tgt_t_pct = max(0.6, min(max(0.6, 99.4 - obj_h_pct), tgt_t_pct))
                if _set_grobj_lt_left_top_page_pct(op, gp, gl, lay_n, obj_name, tgt_l_pct, tgt_t_pct):
                    return
        else:
            xp_pct, y_page_use = _clamp_grobj_page_pct(
                xp_pct,
                y_top_pct,
                rich_text=str(rich_text),
                physical_pt=float(physical_pt),
                pw_in=pw_in,
                ph_in=ph_in,
                upi=upi,
                h_align=int(h_align),
                rotate_deg=int(rotate_deg),
            )
            meas_fl = _query_grobj_lt_bbox_page_pct(op, gp, lay_n, obj_name, refresh=True)
            if meas_fl is not None:
                _ml, _mt, obj_w_pct, obj_h_pct = meas_fl
                if int(h_align) == 1:
                    tgt_l_pct = xp_pct - 0.5 * obj_w_pct
                elif int(h_align) == 2:
                    tgt_l_pct = xp_pct - obj_w_pct
                else:
                    tgt_l_pct = xp_pct
                if int(v_align) == 1:
                    tgt_t_pct = y_page_use - 0.5 * obj_h_pct
                elif int(v_align) == 2:
                    tgt_t_pct = y_page_use - obj_h_pct
                else:
                    tgt_t_pct = y_page_use
                tgt_l_pct = max(0.6, min(max(0.6, 99.4 - obj_w_pct), tgt_l_pct))
                tgt_t_pct = max(0.6, min(max(0.6, 99.4 - obj_h_pct), tgt_t_pct))
                if _set_grobj_lt_left_top_page_pct(op, gp, gl, lay_n, obj_name, tgt_l_pct, tgt_t_pct):
                    return
        ok_set = oc.set_grobj_page_pct(
            op,
            gp.name,
            lay_n - 1,
            obj_name,
            float(xp_pct),
            y_page_use,
            left_pct=float(xp_pct),
        )
        if not ok_set:
            if is_2d_cart_axis_title:
                gl.lt_exec(f"{obj_name}.attach=1;")
            else:
                gl.lt_exec(
                    f"{obj_name}.attach=1; {obj_name}.x={float(xp_pct) / 100.0:.6f}; {obj_name}.y={y_page_use / 100.0:.6f};"
                )


def _clamp_grobj_page_pct(
    xp_pct: float,
    y_top_pct: float,
    *,
    rich_text: str,
    physical_pt: float,
    pw_in: float,
    ph_in: float,
    upi: float,
    h_align: int,
    rotate_deg: int = 0,
    margin_pct: float = 1.5,
) -> Tuple[float, float]:
    """
    Clamp a page-% text anchor `(xp_pct, y_top_pct)` inside `[margin_pct, 100 - margin_pct]` using
    rotation-aware bounding-box extents (so 90°/270° rotated labels like `CBarTitle` clamp horizontally
    by perpendicular line thickness instead of unrotated horizontal string length, and vertically by
    rotated string span).
    """
    pw_use = max(1.5, float(pw_in))
    ph_use = max(1.5, float(ph_in))
    upi_use = max(1.0, float(upi))
    pt_use = max(1.0, float(physical_pt))
    lo = float(margin_pct)
    hi = 100.0 - lo
    half_cap = 0.5 * (hi - lo)

    lines = str(rich_text or "").splitlines() or [str(rich_text or "")]
    n_lines = max(1, len(lines))
    em_len = max(1.5, max((ls.estimate_origin_rich_text_em(ln) for ln in lines), default=1.5))
    text_len_in = (em_len + 0.35) * pt_use / upi_use
    text_h_in = (1.35 * n_lines) * pt_use / upi_use

    rot_norm = int(rotate_deg) % 360
    rot_rad = math.radians(float(rot_norm))
    cos_a = abs(math.cos(rot_rad))
    sin_a = abs(math.sin(rot_rad))

    bbox_w_pct = ((cos_a * text_len_in + sin_a * text_h_in) / pw_use) * 100.0
    bbox_h_pct = ((sin_a * text_len_in + cos_a * text_h_in) / ph_use) * 100.0

    xp = float(xp_pct)
    yp = float(y_top_pct)

    if sin_a >= cos_a:
        half_w = min(half_cap, 0.5 * bbox_w_pct)
        if xp - half_w < lo:
            xp = lo + half_w
        elif xp + half_w > hi:
            xp = hi - half_w

        span_h = min(hi - lo, bbox_h_pct)
        half_h = 0.5 * span_h
        is_ccw = 0 < rot_norm < 180
        if int(h_align) == 0:
            yp = min(hi, max(lo + span_h, yp)) if is_ccw else max(lo, min(hi - span_h, yp))
        elif int(h_align) == 2:
            yp = max(lo, min(hi - span_h, yp)) if is_ccw else min(hi, max(lo + span_h, yp))
        else:
            if yp - half_h < lo:
                yp = lo + half_h
            elif yp + half_h > hi:
                yp = hi - half_h
    else:
        est_w = min(hi - lo, bbox_w_pct)
        if int(h_align) == 0:
            if xp + est_w > hi:
                xp = max(lo, hi - est_w)
            xp = max(lo, xp)
        elif int(h_align) == 2:
            if xp - est_w < lo:
                xp = min(hi, lo + est_w)
            xp = min(hi, xp)
        else:
            half_w = min(half_cap, 0.5 * est_w)
            if xp - half_w < lo:
                xp = lo + half_w
            elif xp + half_w > hi:
                xp = hi - half_w
        yp = float(max(lo, min(hi, yp)))

    return float(xp), float(yp)


def style_origin_native_axis_title(
    gl: Any,
    obj_name: str,
    text: str,
    fontsize: float = 25.0,
    color_int: Optional[int] = None,
    *,
    offset_in: Optional[float] = None,
    align_group: Optional[str] = None,
    rotate: Optional[int] = None,
    pos_page_pct: Optional[Tuple[float, float]] = None,
    allow_oversize: bool = False,
    op: Optional[Any] = None,
    gp: Optional[Any] = None,
    layer_num_1based: Optional[int] = None,
) -> bool:
    """
    Populate and style Origin's true native `XB`/`YL`/`YR`/`XT`/`ZF` `GraphObject` directly on `gl`
    (`show=1`, `box=0`, `background=0`, rich text, font, compensated size), and record geometry hints
    so `flush_page_overlays` finalizes exact Layer-Frame (`attach=0`) placement.
    """
    lay_n = int(layer_num_1based or 1)
    if op is not None and gp is not None and layer_num_1based is not None:
        activate_layer(op, gp, lay_n)

    if gp is not None:
        lst = _PENDING_AXIS_TITLES.setdefault(gp.name, [])
        lst[:] = [it for it in lst if not (it["layer_num"] == lay_n and it["obj_name"] == obj_name)]

    clean_txt = (text or "").strip()
    if not clean_txt:
        try:
            go_empty = gl.obj.GraphObjects[obj_name]
            if go_empty is not None:
                go_empty.Text = ""
        except Exception:
            pass
        try:
            if obj_name in ("XT", "YR", "ZB", "ZF"):
                gl.lt_exec(f"if (exist({obj_name}, 16)) {{ label -r {obj_name}; }};")
            else:
                gl.lt_exec(f"if (exist({obj_name}, 16)) {{ {obj_name}.show=0; {obj_name}.box=0; {obj_name}.background=0; }};")
        except Exception:
            pass
        return False

    c_use = int(color_int) if color_int is not None else _active_ink_int()
    ag_clean = (str(align_group).strip() or None) if align_group is not None else None
    off_clean = float(offset_in) if offset_in is not None else None
    if rotate is not None:
        rot_use = int(rotate)
    elif obj_name in ("YL", "YR"):
        rot_use = 90
    elif obj_name == "ZF":
        rot_use = 60
    else:
        rot_use = 0

    rich = prepare_plot_label_rich_text(clean_txt, format_math=True)
    _apply_native_grobj_on_layer(
        op,
        gp,
        gl,
        lay_n,
        obj_name,
        rich,
        physical_pt=float(fontsize),
        color_int=c_use,
        rotate_deg=rot_use,
    )

    if gp is not None:
        lst = _PENDING_AXIS_TITLES.setdefault(gp.name, [])
        lst.append(
            {
                "layer_num": lay_n,
                "obj_name": obj_name,
                "text": clean_txt,
                "fontsize": float(fontsize),
                "color_int": c_use,
                "offset_in": off_clean,
                "align_group": ag_clean,
                "rotate": rot_use,
                "allow_oversize": bool(allow_oversize),
                "pos_page_pct": (
                    (float(pos_page_pct[0]), float(pos_page_pct[1]))
                    if (pos_page_pct is not None and len(pos_page_pct) >= 2)
                    else None
                ),
            }
        )
    return True


def _query_layer_rect_page_pct(
    op: Any,
    gp: Any,
    layer_num_1based: int,
    cache: Dict[int, Tuple[float, float, float, float, int, int]],
    fallback: Tuple[float, float, float, float] = (16.0, 10.0, 76.0, 74.0),
) -> Tuple[float, float, float, float, int, int]:
    """Return `(l_pct, t_pct, w_pct, h_pct, unit_code, y_show_labels)` for `layer_num_1based`."""
    if layer_num_1based in cache:
        return cache[layer_num_1based]

    pw = max(1.0, float(getattr(gp.obj, "Width", 8.0)))
    ph = max(1.0, float(getattr(gp.obj, "Height", 6.0)))
    try:
        activate_layer(op, gp, layer_num_1based)
        u = int(round(float(op.po.LT_evaluate("layer.unit"))))
        ll = float(op.po.LT_evaluate("layer.left"))
        lt = float(op.po.LT_evaluate("layer.top"))
        lw = float(op.po.LT_evaluate("layer.width"))
        lh = float(op.po.LT_evaluate("layer.height"))
        y_sl = int(round(float(op.po.LT_evaluate("layer.y.showLabels"))))
    except Exception:
        res = (fallback[0], fallback[1], fallback[2], fallback[3], 1, 1)
        cache[layer_num_1based] = res
        return res

    if u == 2:
        l_p, t_p, w_p, h_p = (ll / pw) * 100.0, (lt / ph) * 100.0, (lw / pw) * 100.0, (lh / ph) * 100.0
    elif u == 7 and layer_num_1based > 1:
        pl, pt, pw_p, ph_p, _pu, _psl = _query_layer_rect_page_pct(op, gp, 1, cache, fallback)
        l_p = pl + (ll / 100.0) * pw_p
        t_p = pt + (lt / 100.0) * ph_p
        w_p = (lw / 100.0) * pw_p
        h_p = (lh / 100.0) * ph_p
    else:
        l_p, t_p, w_p, h_p = ll, lt, lw, lh

    res = (l_p, t_p, w_p, h_p, u, y_sl)
    cache[layer_num_1based] = res
    return res


_map_data_to_frac = ls.axis_data_to_frac


def compute_axis_title_offset_in(
    obj_name: str,
    *,
    pw_in: float,
    ph_in: float,
    w_p: float,
    h_p: float,
    t_p: float = 10.0,
    u_code: int = 1,
    axis_title_pt: float = 28.0,
    orig_fs: Optional[float] = None,
    has_vis_y_lbl: bool = True,
    w_extra: float = 0.0,
    has_cat2: bool = False,
    has_cat1: bool = False,
    explicit_offset_in: Optional[float] = None,
) -> Tuple[float, float]:
    """
    Compute `(offset_in, edge_pad_in)` for axis titles (`XB`, `XT`, `YL`, `YR`) scaled smoothly from
    `s_font = max(0.22, axis_title_pt / 28.0)`. Replaces the brittle `ph_in < 4.8` / `pw_in < 5.5`
    thresholds (which misclassified `nature_double_183mm` 4.803 in and `science_double_184mm` 4.882 in
    as 28 pt slides), while keeping `presentation_4_3` (`axis_title_pt=28.0`, `s_font=1.0`) exact.
    """
    ax_pt = float(axis_title_pt)
    s_font = max(0.22, ax_pt / 28.0)
    is_slide_scale = (s_font >= 0.95) and (ph_in >= 4.8) and (pw_in >= 5.5)
    eff_fs = float(orig_fs) if orig_fs is not None else ax_pt

    if explicit_offset_in is not None:
        pad = max(0.06, min(0.36, 0.34 * s_font))
        return (max(0.04, float(explicit_offset_in)), pad)

    if obj_name == "XB":
        if is_slide_scale:
            if u_code == 7:
                return (0.44, 0.0)
            if h_p < 48.0 and t_p < 12.0:
                return (0.78 * (ph_in / 7.80), 0.36)
            if h_p < 42.0 and eff_fs < 24.0:
                return (0.68, 0.26)
            if has_cat2:
                return (1.44, 0.36)
            if has_cat1:
                return (0.98, 0.36)
            return (0.98, 0.36)
        edge_pad = 0.34 * s_font
        if u_code == 7:
            return (0.44 * s_font, 0.0)
        if has_cat2:
            return (1.44 * s_font, edge_pad)
        if h_p < 48.0 and t_p < 12.0:
            return (0.78 * s_font, edge_pad)
        if h_p < 42.0:
            return (0.98 * s_font, 0.26 * s_font)
        return (0.98 * s_font, edge_pad)

    if obj_name == "XT":
        scale = (ph_in / 7.80) if is_slide_scale else s_font
        return (0.88 * scale, 0.36 * scale)

    if obj_name == "YL":
        if is_slide_scale:
            if u_code == 7 or (eff_fs <= 17.0 and w_p < 36.0):
                return (0.74, 0.24)
            if not has_vis_y_lbl:
                return (0.42 if w_p < 42.0 else 0.56, 0.32)
            if w_p < 42.0:
                return (0.90 + 0.08 * w_extra, 0.32)
            return (1.36 + 0.09 * w_extra, 0.38)
        if u_code == 7:
            return (0.74 * s_font, 0.22 * s_font)
        if not has_vis_y_lbl:
            return ((0.42 if w_p < 42.0 else 0.56) * s_font, 0.28 * s_font)
        # Journal specs render true physical 6.5-7.5 pt ticks even in multi-column grids (`w_p < 42%`),
        # so keep full `(1.36 + 0.09 * w_extra) * s_font` clearance to avoid touching 3-4 digit ticks!
        return ((1.36 + 0.09 * w_extra) * s_font, 0.30 * s_font)

    # YR
    if is_slide_scale:
        return (0.86 if w_p < 42.0 else 1.30, 0.38)
    return ((1.15 if w_p < 42.0 else 1.58) * s_font, 0.20 * s_font)


def resolve_yl_align_group_x_in(
    group_records: Sequence[Dict[str, Any]],
    *,
    pw_in: float,
    ph_in: float,
    axis_title_pt: float,
) -> float:
    """
    Compute a single unified `x_in` for all `YL` titles sharing an `align_group` (e.g., stacked panels
    in the same column) by taking `max(w_extra)`, `any(has_vis_y_lbl)`, and `min(l_in)` across the group.
    """
    max_w_extra = max((float(r.get("w_extra", 0.0)) for r in group_records), default=0.0)
    any_vis_y = any(bool(r.get("has_vis_y_lbl", True)) for r in group_records)
    min_l_in = min((float(r["l_in"]) for r in group_records), default=0.5)
    chosen_x = min_l_in
    first = True
    for r in group_records:
        off_in, edge_pad = compute_axis_title_offset_in(
            "YL",
            pw_in=pw_in,
            ph_in=ph_in,
            w_p=float(r.get("w_p", 50.0)),
            h_p=float(r.get("h_p", 50.0)),
            t_p=float(r.get("t_p", 10.0)),
            u_code=int(r.get("u_code", 1)),
            axis_title_pt=axis_title_pt,
            orig_fs=r.get("orig_fs"),
            has_vis_y_lbl=any_vis_y,
            w_extra=max_w_extra,
            explicit_offset_in=r.get("explicit_offset_in"),
        )
        cand_x = max(edge_pad, min_l_in - off_in)
        if first or cand_x < chosen_x:
            chosen_x = cand_x
            first = False
    return float(chosen_x)


def flush_page_overlays(op: Any, gp: Any) -> None:
    """
    Finalize all queued axis titles (`XB`, `YL`, `YR`, `XT`, `ZF`), legends (`Legend` with live `\\l(lay.plot)`),
    and explanatory annotations directly as 100% NATIVE Origin `GraphObject`s on their owning `GLayer`s
    (`attach=0` Layer-Frame coordinates). Creates ZERO `_Typography_Overlay` books or `Anchors` layers.
    """
    gname = gp.name
    if gname in _FLUSHED_PAGES:
        return

    ax_items = _PENDING_AXIS_TITLES.get(gname, [])
    txt_items = _PENDING_TEXT_ITEMS.get(gname, [])
    dtxt_items = _PENDING_DATA_TEXT_ITEMS.get(gname, [])
    leg_items = _PENDING_LEGENDS.get(gname, [])

    tgt_ov_wh = _PAGE_TARGET_INCHES.get(gname)
    if getattr(gp.obj, "Units", 0) != 0:
        w_cur = float(getattr(gp.obj, "Width", 8.0))
        h_cur = float(getattr(gp.obj, "Height", 6.0))
        gp.obj.Units = 0
        gp.obj.Width = tgt_ov_wh[0] if tgt_ov_wh else (8.0 if (w_cur > 30.0 or w_cur < 1.2) else w_cur)
        gp.obj.Height = tgt_ov_wh[1] if tgt_ov_wh else (6.0 if (h_cur > 30.0 or h_cur < 1.0) else h_cur)

    if not ax_items and not txt_items and not dtxt_items and not leg_items:
        _FLUSHED_PAGES.add(gname)
        return

    rect_cache: Dict[int, Tuple[float, float, float, float, int, int]] = {}
    layers_with_cat2: set[int] = {
        ln for (gn, ln) in _TILTED_CAT_X_LAYERS if gn == gname
    } | {
        int(it["layer_num"])
        for it in dtxt_items
        if it.get("mode") in ("cat_x_90", "cat_x_tilt")
        or (it.get("mode") == "cat_x_horiz" and float(it.get("dy_below_pct", 0.0)) > 5.2)
    }
    layers_with_cat1: set[int] = {
        ln for (gn, ln) in _HORIZ_CAT_X_LAYERS if gn == gname
    } | {
        int(it["layer_num"])
        for it in dtxt_items
        if it.get("mode") == "cat_x_horiz"
    }

    # Also detect tilted native X tick labels set directly via `layer.x.label.rotate`
    n_tot_layers = int(gp.obj.Layers.Count)
    for l_chk in range(1, n_tot_layers + 1):
        try:
            activate_layer(op, gp, l_chk)
            x_rot = abs(float(oc.lt_float_safe(op, "layer.x.label.rotate") or 0.0))
            if x_rot >= 15.0:
                layers_with_cat2.add(l_chk)
        except Exception:
            pass

    pw_in = tgt_ov_wh[0] if tgt_ov_wh else max(1.5, float(getattr(gp.obj, "Width", 8.0)))
    ph_in = tgt_ov_wh[1] if tgt_ov_wh else max(1.2, float(getattr(gp.obj, "Height", 6.0)))

    active_spec = get_active_spec()
    upi = _origin_units_per_inch(active_spec)
    active_ax_pt = float(active_spec.get("axis_title_pt", 28.0))
    active_leg_pt = float(active_spec.get("legend_pt", 22.0))
    s_font = max(0.22, active_ax_pt / 28.0)
    is_slide_scale = (s_font >= 0.95) and (ph_in >= 4.8) and (pw_in >= 5.5)

    # Query Y-axis tick width profile per layer so YL never collides with scientific/4-digit/categorical ticks
    y_wide_layers: Dict[int, float] = {}
    for ax in ax_items:
        ln = int(ax["layer_num"])
        if ax["obj_name"] == "YL" and ln not in y_wide_layers:
            extra_gap = _CUSTOM_Y_LABEL_LAYERS.get((gname, ln), 0.0)
            try:
                activate_layer(op, gp, ln)
                y_tp = int(round(float(op.po.LT_evaluate("layer.y.type"))))
                y_lt = int(round(float(op.po.LT_evaluate("layer.y.label.type"))))
                y_f = abs(float(op.po.LT_evaluate("layer.y.from")))
                y_t = abs(float(op.po.LT_evaluate("layer.y.to")))
                ym = max(y_f, y_t)
                if y_lt == 8:
                    extra_gap = max(extra_gap, 4.0)
                elif y_tp == 2:
                    extra_gap = max(extra_gap, 3.0)
                elif ym >= 1000.0 or (0.0 < ym < 0.01):
                    extra_gap = max(extra_gap, 2.8)
                elif pw_in < 5.0 and 0.01 <= ym < 10.0:
                    extra_gap = max(extra_gap, 1.6)
            except Exception:
                pass
            y_wide_layers[ln] = extra_gap

    # Pre-solve unified `x_in` for YL titles grouped by `align_group` (e.g., stacked column panels)
    yl_group_buckets: Dict[str, List[Dict[str, Any]]] = {}
    for ax in ax_items:
        if ax["obj_name"] != "YL":
            continue
        ag = ax.get("align_group")
        if not ag:
            continue
        ln = int(ax["layer_num"])
        l_p, t_p, w_p, h_p, u_code, y_sl = _query_layer_rect_page_pct(op, gp, ln, rect_cache)
        yl_group_buckets.setdefault(str(ag), []).append(
            {
                "l_in": pw_in * (l_p / 100.0),
                "w_p": w_p,
                "h_p": h_p,
                "t_p": t_p,
                "u_code": u_code,
                "orig_fs": ax["fontsize"],
                "has_vis_y_lbl": (y_sl != 0) or ((gname, ln) in _CUSTOM_Y_LABEL_LAYERS),
                "w_extra": y_wide_layers.get(ln, 0.0),
                "explicit_offset_in": ax.get("offset_in"),
            }
        )
    yl_align_group_x_in: Dict[str, float] = {
        ag: resolve_yl_align_group_x_in(recs, pw_in=pw_in, ph_in=ph_in, axis_title_pt=active_ax_pt)
        for ag, recs in yl_group_buckets.items()
    }

    # 1. Finalize Native Axis Titles (`XB`, `XT`, `YL`, `YR`, `ZF`) directly on their owning `GLayer`
    for ax in ax_items:
        ln = int(ax["layer_num"])
        if ln < 1 or ln > n_tot_layers:
            continue
        gl_ln = gp[ln - 1]
        onm = str(ax["obj_name"])
        fs = float(ax["fontsize"])
        col_i = int(ax["color_int"])
        rot_use = int(ax.get("rotate", 90 if onm in ("YL", "YR") else (60 if onm == "ZF" else 0)))
        explicit_off = ax.get("offset_in")
        explicit_pos = ax.get("pos_page_pct")
        rich = prepare_plot_label_rich_text(ax["text"], format_math=True)
        if not rich:
            continue
        l_p, t_p, w_p, h_p, u_code, y_sl = _query_layer_rect_page_pct(op, gp, ln, rect_cache)

        if explicit_pos is not None:
            xp = float(explicit_pos[0])
            y_top = float(explicit_pos[1])
        elif onm == "XB":
            xp = l_p + 0.5 * w_p
            bot_in = ph_in * ((t_p + h_p) / 100.0)
            off_in, edge_pad = compute_axis_title_offset_in(
                "XB",
                pw_in=pw_in,
                ph_in=ph_in,
                w_p=w_p,
                h_p=h_p,
                t_p=t_p,
                u_code=u_code,
                axis_title_pt=active_ax_pt,
                orig_fs=fs,
                has_cat2=(ln in layers_with_cat2),
                has_cat1=(ln in layers_with_cat1),
                explicit_offset_in=explicit_off,
            )
            y_in = (bot_in + off_in) if edge_pad <= 0.0 else min(ph_in - edge_pad, bot_in + off_in)
            y_top = (y_in / ph_in) * 100.0
        elif onm == "XT":
            xp = l_p + 0.5 * w_p
            top_in = ph_in * (t_p / 100.0)
            off_in, edge_pad = compute_axis_title_offset_in(
                "XT",
                pw_in=pw_in,
                ph_in=ph_in,
                w_p=w_p,
                h_p=h_p,
                t_p=t_p,
                u_code=u_code,
                axis_title_pt=active_ax_pt,
                orig_fs=fs,
                explicit_offset_in=explicit_off,
            )
            y_in = max(edge_pad, top_in - off_in)
            y_top = (y_in / ph_in) * 100.0
        elif onm in ("YL", "YR"):
            orig_fs = fs
            vis_txt = rich
            for _ in range(4):
                nxt = re.sub(r"\\(?:f:[^()]+|[a-zA-Z+-]+\d*)\(([^()]*)\)", r"\1", vis_txt)
                if nxt == vis_txt:
                    break
                vis_txt = nxt
            n_ch = max(1, len(vis_txt.strip()))
            sy_j = 1.0 if is_slide_scale else s_font
            layer_h_in = max(0.65 * sy_j, ph_in * (h_p / 100.0))
            cy_in = ph_in * ((t_p + 0.5 * h_p) / 100.0)
            edge_safe_span_in = max(0.55 * sy_j, 2.0 * min(cy_in - 0.30 * sy_j, ph_in - cy_in - 0.30 * sy_j))
            if ax.get("allow_oversize"):
                max_span_in = edge_safe_span_in
            else:
                max_span_in = min(edge_safe_span_in, layer_h_in * (0.94 if h_p < 42.0 else 1.22))
            max_pts_fit = (max_span_in * upi) / (0.55 * n_ch)
            min_fs_floor = 12.5 if is_slide_scale else max(5.0, min(12.5, 0.55 * active_ax_pt))
            fs = min(fs, max(min_fs_floor, max_pts_fit))
            y_top = t_p + 0.5 * h_p
            l_in = pw_in * (l_p / 100.0)
            w_in = pw_in * (w_p / 100.0)
            has_vis_y_lbl = (y_sl != 0) or ((gname, ln) in _CUSTOM_Y_LABEL_LAYERS)
            if onm == "YL":
                ag = ax.get("align_group")
                if ag and str(ag) in yl_align_group_x_in:
                    x_in = yl_align_group_x_in[str(ag)]
                else:
                    w_extra = y_wide_layers.get(ln, 0.0)
                    off_in, edge_pad = compute_axis_title_offset_in(
                        "YL",
                        pw_in=pw_in,
                        ph_in=ph_in,
                        w_p=w_p,
                        h_p=h_p,
                        t_p=t_p,
                        u_code=u_code,
                        axis_title_pt=active_ax_pt,
                        orig_fs=orig_fs,
                        has_vis_y_lbl=has_vis_y_lbl,
                        w_extra=w_extra,
                        explicit_offset_in=explicit_off,
                    )
                    x_in = max(edge_pad, l_in - off_in)
                xp = (x_in / pw_in) * 100.0
            else:
                off_in, edge_pad = compute_axis_title_offset_in(
                    "YR",
                    pw_in=pw_in,
                    ph_in=ph_in,
                    w_p=w_p,
                    h_p=h_p,
                    t_p=t_p,
                    u_code=u_code,
                    axis_title_pt=active_ax_pt,
                    orig_fs=orig_fs,
                    explicit_offset_in=explicit_off,
                )
                x_in = min(pw_in - edge_pad, l_in + w_in + off_in)
                xp = (x_in / pw_in) * 100.0
        else:
            xp = l_p + 0.5 * w_p
            y_top = t_p + 0.5 * h_p

        x_coord = (xp - l_p) / max(w_p, 1e-6)
        y_coord = (y_top - t_p) / max(h_p, 1e-6)
        _apply_native_grobj_on_layer(
            op,
            gp,
            gl_ln,
            ln,
            onm,
            rich,
            physical_pt=fs,
            color_int=col_i,
            rotate_deg=rot_use,
            x_lf=x_coord,
            y_lf=y_coord,
            h_align=1,
            v_align=1,
            rect_cache=rect_cache,
        )

    # 2. Finalize Native `Legend` `GraphObject`(s) with live `\l(layer.plot)` swatches
    ink_int = _active_ink_int()
    layers_with_legend: set[int] = set()
    # Merge Dual-Y `interior_top_row2` onto Layer 1's `interior_top` Legend as a second row so user edits 1 unified Legend!
    merged_leg_items: List[Dict[str, Any]] = []
    for lg in leg_items:
        if str(lg.get("pos_mode")) == "interior_top_row2" and merged_leg_items:
            prev_lg = merged_leg_items[-1]
            prev_lg.setdefault("extra_rows", []).append(list(lg["entries"]))
        else:
            merged_leg_items.append(dict(lg))

    for lg in merged_leg_items:
        ln = int(lg["layer_num"])
        if ln < 1 or ln > n_tot_layers:
            ln = 1
        gl_leg = gp[ln - 1]
        lay_l_p, lay_t_p, lay_w_p, lay_h_p, _uc, _ysl = _query_layer_rect_page_pct(op, gp, ln, rect_cache)
        fb = lg["fallback_rect_pct"]
        pmode = str(lg["pos_mode"])
        is_shared_band = pmode == "shared_band"
        is_grid_hdr = pmode == "above_frame_grid"
        if pmode == "page_upper_right" or is_shared_band or is_grid_hdr or lg.get("use_explicit_rect"):
            l_p, t_p, w_p, h_p = fb
        else:
            l_p, t_p, w_p, h_p = lay_l_p, lay_t_p, lay_w_p, lay_h_p

        def _norm_leg_tuple4(raw_it: Sequence[Any], idx_fallback: int = 1) -> Tuple[str, str, str, str]:
            r0 = raw_it[0] if len(raw_it) >= 1 else idx_fallback
            p_t = str(r0).strip() if isinstance(r0, str) and "." in str(r0) else f"{ln}.{r0}"
            lb = str(raw_it[1]) if len(raw_it) >= 2 else str(r0)
            ch = str(raw_it[2] or "#3E86DE") if len(raw_it) >= 3 else "#3E86DE"
            sk = str(raw_it[3] or "line_sphere") if len(raw_it) >= 4 else "line_sphere"
            return (p_t, lb, ch, sk)

        fs = float(lg["fontsize"])
        ents: List[Tuple[str, str, str, str]] = [
            _norm_leg_tuple4(it, i_e) for i_e, it in enumerate(lg["entries"], start=1)
        ]
        extra_row_groups: List[List[Tuple[str, str, str, str]]] = [
            [_norm_leg_tuple4(it, i_e) for i_e, it in enumerate(grp, start=1)]
            for grp in (lg.get("extra_rows") or [])
        ]
        n_e = len(ents)
        if n_e == 0:
            continue
        pref_leg_layout = str(active_spec.get("legend_layout") or "auto").strip().lower()
        horiz = (
            True
            if (is_shared_band or is_grid_hdr or (pref_leg_layout == "horizontal" and n_e >= 2))
            else (False if pref_leg_layout == "vertical" else bool(lg["horizontal"]))
        )

        if pmode in ("above_frame", "above_frame_right"):
            pmode = "interior_top"

        has_box_sw = any(str(e_it[3]).lower() in ("bar", "box") for e_it in ents) or any(
            str(ex_it[3]).lower() in ("bar", "box") for ex_g in extra_row_groups for ex_it in ex_g
        )
        leg_m = ls.compute_legend_swatch_metrics_pct(
            fs,
            pw_in=pw_in,
            ph_in=ph_in,
            units_per_in=upi,
            w_pct=w_p,
            h_pct=h_p,
            has_box_swatch=has_box_sw,
            is_slide_scale=is_slide_scale,
        )
        step_mult = leg_m["step_mult"]
        unit_to_pct_w = leg_m["unit_to_pct_w"]
        cap_to_pct_h = leg_m["cap_to_pct_h"]
        sw_w = leg_m["sw_w"]
        txt_gap = leg_m["txt_gap"]
        row_step = leg_m["row_step"]

        is_interior_leg = (
            (not is_grid_hdr)
            and (not is_shared_band)
            and (pmode != "page_upper_right")
            and (not bool(lg.get("use_explicit_rect")))
        )
        lock_leg_pt = bool(active_spec.get("lock_legend_pt", False))
        leg_ncols_spec = active_spec.get("legend_ncols")
        eff_leg_ncols: Optional[int] = int(leg_ncols_spec) if leg_ncols_spec is not None and int(leg_ncols_spec) >= 1 else None
        raw_leg_ls = active_spec.get("legend_linespace")
        eff_leg_linespace: Optional[int] = int(raw_leg_ls) if raw_leg_ls is not None else None

        min_leg_fs = (
            fs
            if lock_leg_pt
            else (
                (11.5 if w_p >= 40.0 else 9.5)
                if is_slide_scale
                else max(5.0, min(13.5, (0.62 if w_p >= 40.0 else 0.52) * active_leg_pt))
            )
        )
        max_interior_w_pct = max(6.0, w_p - 3.2)

        if horiz:
            if not lock_leg_pt:
                if not is_grid_hdr and not is_shared_band and w_p >= 40.0 and n_e >= 6 and fs > 19.0:
                    fs = 19.0
                    row_step = max(3.9, fs * step_mult * cap_to_pct_h)
                elif not is_grid_hdr and not is_shared_band and w_p >= 40.0 and n_e >= 4 and fs > 20.0:
                    fs = 20.0
                    row_step = max(4.1, fs * step_mult * cap_to_pct_h)

            inter_gap = 3.0 if is_grid_hdr else (2.2 if is_shared_band else (1.6 if w_p < 40.0 else (1.9 if n_e >= 5 else 2.7)))
            txt_w_floor = 3.0 if is_slide_scale else 2.0
            max_row_span = (
                min(90.0, max(w_p + 8.0, 74.0))
                if is_grid_hdr
                else (
                    max(16.0, w_p - 1.5)
                    if is_shared_band
                    else max(6.0, max_interior_w_pct)
                )
            )

            def _pack_horiz_group_at_fs(
                grp_ents: Sequence[Tuple[str, str, str, str]],
                cur_fs: float,
                cur_sw_w: float,
                cur_txt_gap: float,
            ) -> Tuple[List[str], float]:
                rich_pairs = [
                    (p_tok, prepare_plot_label_rich_text(raw_l, format_math=True))
                    for p_tok, raw_l, _chx, _sk in grp_ents
                ]
                return ls.pack_horizontal_legend_rows(
                    rich_pairs,
                    fs_pt=cur_fs,
                    sw_w_pct=cur_sw_w,
                    txt_gap_pct=cur_txt_gap,
                    inter_gap_pct=inter_gap,
                    max_row_span_pct=max_row_span,
                    unit_to_pct_w=unit_to_pct_w,
                    txt_w_floor_pct=txt_w_floor,
                    ncols=eff_leg_ncols,
                    balanced=True,
                )

            packed_lines: List[str] = []
            max_packed_row_w = 0.0
            for _attempt in range(6):
                leg_m_cur = ls.compute_legend_swatch_metrics_pct(
                    fs,
                    pw_in=pw_in,
                    ph_in=ph_in,
                    units_per_in=upi,
                    w_pct=w_p,
                    h_pct=h_p,
                    has_box_swatch=has_box_sw,
                    is_slide_scale=is_slide_scale,
                )
                sw_w = leg_m_cur["sw_w"]
                txt_gap = leg_m_cur["txt_gap"]
                row_step = leg_m_cur["row_step"]
                packed_lines, max_packed_row_w = _pack_horiz_group_at_fs(ents, fs, sw_w, txt_gap)
                for ex_grp in extra_row_groups:
                    ex_lines, ex_max_w = _pack_horiz_group_at_fs(ex_grp, fs, sw_w, txt_gap)
                    packed_lines.extend(ex_lines)
                    max_packed_row_w = max(max_packed_row_w, ex_max_w)
                need_1row_shrink = (
                    is_interior_leg
                    and len(ents) == 2
                    and not extra_row_groups
                    and len(packed_lines) > 1
                    and fs > min_leg_fs + 0.05
                )
                if (
                    (not is_interior_leg)
                    or ((not need_1row_shrink) and max_packed_row_w <= max_interior_w_pct + 1e-6)
                    or fs <= min_leg_fs + 1e-6
                ):
                    break
                if need_1row_shrink:
                    fs = max(min_leg_fs, round(fs * 0.88, 2))
                else:
                    shrink_k = min(0.88, max_interior_w_pct / max(max_packed_row_w, 1e-6))
                    fs = max(min_leg_fs, round(fs * shrink_k, 2))

            n_rows_p = max(1, len(packed_lines))
            if is_grid_hdr:
                avail_top = max(2.5, t_p - 6.8 - 2.6)
                eff_step = max(3.2, min(row_step, avail_top / max(1, n_rows_p - 1)) if n_rows_p > 1 else row_step)
                y_bot_row = max(3.0 + (n_rows_p - 1) * eff_step, t_p - 6.8)
                y_top_leg = max(2.2, y_bot_row - (n_rows_p - 1) * eff_step - 0.45 * row_step)
                x_leg_pct = l_p + 0.5 * w_p
                left_leg_pct = max(1.5, x_leg_pct - 0.5 * max_packed_row_w)
            elif is_shared_band:
                eff_step = min(row_step, max(2.0, (h_p * 0.85) / max(1, n_rows_p - 1))) if n_rows_p > 1 else row_step
                tot_h_band = (n_rows_p - 1) * eff_step
                y_top_leg = max(1.4, t_p + 0.5 * max(0.0, h_p - tot_h_band) - 0.45 * row_step)
                x_leg_pct = l_p + 0.5 * w_p
                left_leg_pct = max(1.5, x_leg_pct - 0.5 * max_packed_row_w)
            else:
                y_top_leg = t_p + ((2.2 if n_rows_p == 1 else 1.8) if has_box_sw else (2.0 if h_p < 42.0 else 2.8))
                cand_left = (l_p + 0.5 * w_p) - 0.5 * max_packed_row_w
                if is_interior_leg:
                    left_leg_pct = min(cand_left, (l_p + w_p - 2.0) - max_packed_row_w)
                    left_leg_pct = max(l_p + 1.2, left_leg_pct)
                    x_leg_pct = left_leg_pct + 0.5 * max_packed_row_w
                else:
                    x_leg_pct = l_p + 0.5 * w_p
                    left_leg_pct = max(1.5, x_leg_pct - 0.5 * max_packed_row_w)
            leg_text = "\r\n".join(packed_lines)
            # Single-line horizontal legends render identically with left-align when centered by exact real width,
            # keeping native (h_align=0, v_align=0) edit-engine parity; multi-line rows stay mutually centered.
            h_al, v_al = (1 if len(packed_lines) >= 2 else 0), 0
        else:
            max_em_v = 3.4
            for _ptk, raw_e, _ce, _ske in ents:
                rl_e = prepare_plot_label_rich_text(raw_e, format_math=True)
                em_e = ls.estimate_origin_rich_text_em(rl_e, upper_em=0.65, lower_em=0.51)
                max_em_v = max(max_em_v, em_e)
            r_pad = max(2.0, 1.4 if w_p < 40.0 else 2.2)
            pad_blk = 1.2 if w_p < 40.0 else 1.8
            block_w = sw_w + txt_gap + (max_em_v + 0.20) * fs * unit_to_pct_w + pad_blk

            if pmode == "page_upper_right":
                max_allow_w = max(14.0, w_p - 1.2)
                if block_w > max_allow_w:
                    avail_txt = max(6.0, max_allow_w - sw_w - txt_gap - pad_blk)
                    fs = max(min_leg_fs, min(fs, avail_txt / max((max_em_v + 0.20) * unit_to_pct_w, 1e-6)))
                    leg_m_v = ls.compute_legend_swatch_metrics_pct(
                        fs, pw_in=pw_in, ph_in=ph_in, units_per_in=upi, w_pct=w_p, h_pct=h_p,
                        has_box_swatch=has_box_sw, is_slide_scale=is_slide_scale,
                    )
                    sw_w, txt_gap, row_step = leg_m_v["sw_w"], leg_m_v["txt_gap"], leg_m_v["row_step"]
                    block_w = sw_w + txt_gap + (max_em_v + 0.20) * fs * unit_to_pct_w + pad_blk
                x_leg_pct = max(l_p, min(97.2 - block_w, l_p + w_p - block_w - 0.8))
                y_top_leg = max(2.4, t_p - 0.35 * row_step)
            else:
                max_inbox_w = min(max_interior_w_pct, 0.56 * w_p if w_p >= 35.0 else max_interior_w_pct)
                if block_w > max_inbox_w:
                    for _attempt_v in range(4):
                        avail_txt = max(3.0, max_inbox_w - sw_w - txt_gap - pad_blk)
                        fs_next = max(min_leg_fs, min(fs, avail_txt / max((max_em_v + 0.20) * unit_to_pct_w, 1e-6)))
                        fs = fs_next
                        leg_m_v = ls.compute_legend_swatch_metrics_pct(
                            fs, pw_in=pw_in, ph_in=ph_in, units_per_in=upi, w_pct=w_p, h_pct=h_p,
                            has_box_swatch=has_box_sw, is_slide_scale=is_slide_scale,
                        )
                        sw_w, txt_gap, row_step = leg_m_v["sw_w"], leg_m_v["txt_gap"], leg_m_v["row_step"]
                        block_w = sw_w + txt_gap + (max_em_v + 0.20) * fs * unit_to_pct_w + pad_blk
                        if block_w <= max_inbox_w + 1e-6 or fs <= min_leg_fs + 1e-6:
                            break

                left_in_pad = 1.8 if w_p < 40.0 else 2.6
                if pmode == "corner_upper_right":
                    x_leg_pct = l_p + w_p - block_w - r_pad
                    y_top_leg = t_p + (2.2 if h_p < 45.0 else 3.2)
                elif pmode == "corner_lower_left":
                    x_leg_pct = l_p + left_in_pad
                    y_top_leg = max(t_p + 3.0, t_p + h_p - max(0, n_e - 1) * row_step - 6.8)
                elif pmode == "corner_lower_right":
                    x_leg_pct = l_p + w_p - block_w - r_pad
                    y_top_leg = max(t_p + 3.0, t_p + h_p - max(0, n_e - 1) * row_step - 6.8)
                else:
                    x_leg_pct = l_p + left_in_pad
                    y_top_leg = t_p + (2.2 if h_p < 45.0 else 3.2)

                if is_interior_leg:
                    x_leg_pct = min(x_leg_pct, (l_p + w_p - 2.0) - block_w)
                    x_leg_pct = max(l_p + 1.2, x_leg_pct)

            leg_lines = [
                f"\\l({p_tok}) {prepare_plot_label_rich_text(raw_l, format_math=True)}"
                for p_tok, raw_l, _ce, _ske in ents
            ]
            leg_text = "\r\n".join(leg_lines)
            left_leg_pct = x_leg_pct
            h_al, v_al = 0, 0

        x_leg_coord = (x_leg_pct - lay_l_p) / max(lay_w_p, 1e-6)
        y_leg_coord = (y_top_leg - lay_t_p) / max(lay_h_p, 1e-6)
        leg_box_flag = bool(active_spec.get("legend_box", False))
        _apply_native_grobj_on_layer(
            op,
            gp,
            gl_leg,
            ln,
            "Legend",
            leg_text,
            physical_pt=fs,
            color_int=ink_int,
            rotate_deg=0,
            x_lf=x_leg_coord,
            y_lf=y_leg_coord,
            h_align=h_al,
            v_align=v_al,
            box_frame=leg_box_flag,
            rect_cache=rect_cache,
        )
        if op is not None:
            ls_pre_set = (
                eff_leg_linespace
                if eff_leg_linespace is not None
                else (145 if (has_box_sw and len(leg_text.splitlines()) >= 2 and (lock_leg_pt or eff_leg_ncols is not None)) else None)
            )
            if ls_pre_set is not None:
                try:
                    activate_layer(op, gp, ln)
                    gl_leg.lt_exec(f"Legend.linespace={int(ls_pre_set)};")
                except Exception:
                    pass
            # Pin initial `attach=1` LU coordinates BEFORE measuring so Origin flushes `Legend`'s true
            # post-attach/post-fsize bounding box instead of returning a stale pre-layout box.
            _set_grobj_lt_left_top_page_pct(op, gp, gl_leg, ln, "Legend", left_leg_pct, y_top_leg)
            # Closed-loop REAL Origin rendered width/height readback: wrap/shrink if Legend overflows frame,
            # then recenter/clamp using Origin's exact measured dimensions instead of pure-Python width estimates!
            meas_leg = _query_grobj_lt_bbox_page_pct(op, gp, ln, "Legend", refresh=True)
            if meas_leg is not None:
                _rl, _rt, real_w_pct, real_h_pct = meas_leg
                if is_interior_leg:
                    max_real_w_pct = max(6.0, w_p - 2.5)
                    max_real_h_pct = max(4.0, h_p - 2.5)
                elif is_shared_band:
                    max_real_w_pct = max(12.0, min(96.0, w_p - 1.2))
                    max_real_h_pct = max(4.0, h_p)
                elif is_grid_hdr:
                    max_real_w_pct = min(95.0, max(w_p + 8.0, 74.0))
                    max_real_h_pct = max(4.0, t_p - 2.0)
                elif pmode == "page_upper_right":
                    max_real_w_pct = max(14.0, min(97.0 - l_p, w_p - 1.0))
                    max_real_h_pct = 90.0
                else:
                    max_real_w_pct = max(8.0, min(97.0, w_p - 1.5))
                    max_real_h_pct = max(4.0, h_p - 1.5)

                cur_n_rows = max(1, len(leg_text.splitlines()))
                cur_horiz = horiz
                cur_max_span = max_row_span if horiz else max_real_w_pct
                total_leg_ents = n_e + sum(len(g) for g in extra_row_groups)
                min_leg_fs_fit = (
                    min_leg_fs
                    if (is_slide_scale or lock_leg_pt)
                    else max(4.0, min(min_leg_fs, 0.50 * active_leg_pt))
                )
                for _ref_it in range(7):
                    w_over = real_w_pct > max_real_w_pct + 0.15
                    h_over = is_interior_leg and (real_h_pct > max_real_h_pct + 0.15)
                    if not (w_over or h_over):
                        break
                    changed_leg = False
                    # If a single-row interior_top legend only mildly overflows width (<=1.28x), gently shrink
                    # font size first before wrapping to 2 rows (wrapping doubles height and risks hitting top peaks).
                    if (
                        cur_horiz
                        and is_interior_leg
                        and cur_n_rows == 1
                        and w_over
                        and real_w_pct <= max_real_w_pct * 1.28
                        and fs > min_leg_fs + 0.05
                    ):
                        sk_w_1r = (max_real_w_pct * 0.96) / max(real_w_pct, 1e-6)
                        new_fs_1r = max(min_leg_fs, round(fs * min(0.92, sk_w_1r), 2))
                        if new_fs_1r < fs - 0.02:
                            fs = new_fs_1r
                            changed_leg = True
                    if not changed_leg and cur_horiz and w_over and total_leg_ents >= 2:
                        # Step A: try wrapping horizontal legend into additional row(s) using real width ratio
                        ratio_cal = max(1.08, real_w_pct / max(max_real_w_pct, 1e-6))
                        tighter_span = max(4.0, cur_max_span / ratio_cal * 0.94)
                        leg_m_ref = ls.compute_legend_swatch_metrics_pct(
                            fs,
                            pw_in=pw_in,
                            ph_in=ph_in,
                            units_per_in=upi,
                            w_pct=w_p,
                            h_pct=h_p,
                            has_box_swatch=has_box_sw,
                            is_slide_scale=is_slide_scale,
                        )
                        rich_main_ref = [
                            (p_tok, prepare_plot_label_rich_text(raw_l, format_math=True))
                            for p_tok, raw_l, _chx, _sk in ents
                        ]
                        cand_lines, _cand_w = ls.pack_horizontal_legend_rows(
                            rich_main_ref,
                            fs_pt=fs,
                            sw_w_pct=leg_m_ref["sw_w"],
                            txt_gap_pct=leg_m_ref["txt_gap"],
                            inter_gap_pct=inter_gap,
                            max_row_span_pct=tighter_span,
                            unit_to_pct_w=unit_to_pct_w,
                            txt_w_floor_pct=txt_w_floor,
                            ncols=eff_leg_ncols,
                            balanced=True,
                        )
                        for ex_grp in extra_row_groups:
                            rich_ex_ref = [
                                (p_tok, prepare_plot_label_rich_text(raw_l, format_math=True))
                                for p_tok, raw_l, _chx, _sk in ex_grp
                            ]
                            ex_lns_ref, _ = ls.pack_horizontal_legend_rows(
                                rich_ex_ref,
                                fs_pt=fs,
                                sw_w_pct=leg_m_ref["sw_w"],
                                txt_gap_pct=leg_m_ref["txt_gap"],
                                inter_gap_pct=inter_gap,
                                max_row_span_pct=tighter_span,
                                unit_to_pct_w=unit_to_pct_w,
                                txt_w_floor_pct=txt_w_floor,
                                ncols=eff_leg_ncols,
                                balanced=True,
                            )
                            cand_lines.extend(ex_lns_ref)
                        cand_text = "\r\n".join(cand_lines)
                        cur_max_span = tighter_span
                        if cand_text != leg_text and len(cand_lines) > cur_n_rows:
                            leg_text = cand_text
                            cur_n_rows = len(cand_lines)
                            h_al = 1 if cur_n_rows >= 2 else 0
                            changed_leg = True
                    eff_fs_floor = (
                        min_leg_fs
                        if (cur_horiz and cur_n_rows < total_leg_ents)
                        else min_leg_fs_fit
                    )
                    if not changed_leg and fs > eff_fs_floor + 0.05:
                        # Step B: gently shrink font size respecting readability floor (`min_leg_fs_fit` once wrapped/vertical)
                        sk_w = (max_real_w_pct * 0.96) / max(real_w_pct, 1e-6) if w_over else 1.0
                        sk_h = (max_real_h_pct * 0.96) / max(real_h_pct, 1e-6) if h_over else 1.0
                        sk_use = min(0.92, sk_w, sk_h)
                        new_fs = max(eff_fs_floor, round(fs * sk_use, 2))
                        if new_fs < fs - 0.02:
                            fs = new_fs
                            changed_leg = True
                    if not changed_leg and cur_horiz and w_over and n_e >= 2:
                        # Step C: last-resort vertical layout if horizontal still overflows at readability floor
                        all_v_ents = list(ents) + [it for g in extra_row_groups for it in g]
                        leg_text = "\r\n".join(
                            f"\\l({p_tok}) {prepare_plot_label_rich_text(raw_l, format_math=True)}"
                            for p_tok, raw_l, _chx, _sk in all_v_ents
                        )
                        cur_horiz = False
                        cur_n_rows = len(all_v_ents)
                        h_al = 0
                        changed_leg = True
                    if not changed_leg:
                        break
                    _apply_native_grobj_on_layer(
                        op,
                        gp,
                        gl_leg,
                        ln,
                        "Legend",
                        leg_text,
                        physical_pt=fs,
                        color_int=ink_int,
                        rotate_deg=0,
                        x_lf=x_leg_coord,
                        y_lf=y_leg_coord,
                        h_align=h_al,
                        v_align=v_al,
                        box_frame=leg_box_flag,
                        rect_cache=rect_cache,
                    )
                    _set_grobj_lt_left_top_page_pct(op, gp, gl_leg, ln, "Legend", left_leg_pct, y_top_leg)
                    meas_next = _query_grobj_lt_bbox_page_pct(op, gp, ln, "Legend", refresh=True)
                    if meas_next is None:
                        break
                    _rl, _rt, real_w_pct, real_h_pct = meas_next

                left_leg_pct, y_top_leg = compute_real_measured_legend_placement(
                    real_w_pct=real_w_pct,
                    real_h_pct=real_h_pct,
                    frame_rect_pct=(l_p, t_p, w_p, h_p),
                    pos_mode=pmode,
                    horizontal=cur_horiz,
                    is_interior_leg=is_interior_leg,
                    is_grid_hdr=is_grid_hdr,
                    is_shared_band=is_shared_band,
                    use_explicit_rect=bool(lg.get("use_explicit_rect")),
                    has_box_sw=has_box_sw,
                    n_rows=cur_n_rows,
                )
                x_leg_pct = left_leg_pct + (0.5 * real_w_pct if h_al == 1 else 0.0)
                if not _set_grobj_lt_left_top_page_pct(op, gp, gl_leg, ln, "Legend", left_leg_pct, y_top_leg):
                    oc.set_grobj_page_pct(op, gp.name, ln - 1, "Legend", x_leg_pct, y_top_leg, left_pct=left_leg_pct)
                else:
                    post_bb = _query_grobj_lt_bbox_page_pct(op, gp, ln, "Legend", refresh=True)
                    if post_bb is not None and (abs(post_bb[2] - real_w_pct) > 0.25 or abs(post_bb[0] - left_leg_pct) > 0.25):
                        left_leg_pct2, y_top_leg2 = compute_real_measured_legend_placement(
                            real_w_pct=post_bb[2],
                            real_h_pct=post_bb[3],
                            frame_rect_pct=(l_p, t_p, w_p, h_p),
                            pos_mode=pmode,
                            horizontal=cur_horiz,
                            is_interior_leg=is_interior_leg,
                            is_grid_hdr=is_grid_hdr,
                            is_shared_band=is_shared_band,
                            use_explicit_rect=bool(lg.get("use_explicit_rect")),
                            has_box_sw=has_box_sw,
                            n_rows=cur_n_rows,
                        )
                        _set_grobj_lt_left_top_page_pct(op, gp, gl_leg, ln, "Legend", left_leg_pct2, y_top_leg2)
                        _refresh_graph_for_measure(op, gp)
            else:
                oc.set_grobj_page_pct(op, gp.name, ln - 1, "Legend", x_leg_pct, y_top_leg, left_pct=left_leg_pct)
                ls_off_set = (
                    eff_leg_linespace
                    if eff_leg_linespace is not None
                    else (145 if (has_box_sw and len(leg_text.splitlines()) >= 2 and (lock_leg_pt or eff_leg_ncols is not None)) else None)
                )
                if ls_off_set is not None:
                    try:
                        activate_layer(op, gp, ln)
                        gl_leg.lt_exec(f"Legend.linespace={int(ls_off_set)};")
                    except Exception:
                        pass
        layers_with_legend.add(ln)

    # Remove default `Legend` ONLY from layers that do NOT own a configured native Legend
    for l_idx in range(n_tot_layers):
        lay_num_chk = l_idx + 1
        if lay_num_chk in layers_with_legend:
            continue
        try:
            activate_layer(op, gp, lay_num_chk)
            op.lt_exec("label -r Legend;")
            lay_obj = gp[l_idx].obj
            for go in list(lay_obj.GraphObjects):
                if getattr(go, "Name", "").lower() == "legend":
                    go.Destroy()
        except Exception:
            pass

    # 3. Materialize Necessary Explanatory / Indicative Text Annotations as Native `GraphObject`s
    used_grobj_names: set[str] = {"xb", "yl", "yr", "xt", "zf", "zb", "legend", "spectrum1", "colorscale"}
    for l_idx in range(n_tot_layers):
        try:
            for go_ex in gp[l_idx].obj.GraphObjects:
                used_grobj_names.add(str(getattr(go_ex, "Name", "") or "").lower())
        except Exception:
            pass

    def _alloc_grobj_name(raw_nm: str, fallback_prefix: str = "Note") -> str:
        base = sanitize_origin_short_name(raw_nm, fallback_prefix)[:20]
        if base.lower() not in used_grobj_names:
            used_grobj_names.add(base.lower())
            return base
        k = 2
        while True:
            cand = f"{base[:18]}{k}"
            if cand.lower() not in used_grobj_names:
                used_grobj_names.add(cand.lower())
                return cand
            k += 1

    def _pos_scatter_to_h_align(ps: int) -> int:
        # PosScatter: 0 = Center (Horizontal=1), 1 = Left of pt / Right-aligned (Horizontal=2), 2 = Right of pt / Left-aligned (Horizontal=0)
        if ps == 2:
            return 0
        if ps == 1:
            return 2
        return 1

    # Direct page-% annotations (panel tags `(a)`/`(b)`, sample headers, `S_BET`, `g=2.0023`)
    for idx_ti, ti in enumerate(txt_items, start=1):
        rich = prepare_plot_label_rich_text(ti["text"], format_math=ti["format_math"])
        if not rich:
            continue
        ln_t = int(ti.get("layer_num") or 1)
        if ln_t < 1 or ln_t > n_tot_layers:
            ln_t = 1
        lay_lp, lay_tp, lay_wp, lay_hp, _u, _ysl = _query_layer_rect_page_pct(op, gp, ln_t, rect_cache)
        xp = max(0.8, min(99.2, float(ti["x_pct"])))
        y_top = max(1.2, min(98.8, float(ti["y_top_pct"])))
        gnm_u = _alloc_grobj_name(str(ti.get("obj_name") or f"Note{idx_ti}"), f"Note{idx_ti}")
        _apply_native_grobj_on_layer(
            op,
            gp,
            gp[ln_t - 1],
            ln_t,
            gnm_u,
            rich,
            physical_pt=float(ti["fontsize"]),
            color_int=int(ti["color_int"]),
            rotate_deg=int(ti["rotate"]),
            x_lf=(xp - lay_lp) / max(lay_wp, 1e-6),
            y_lf=(y_top - lay_tp) / max(lay_hp, 1e-6),
            h_align=_pos_scatter_to_h_align(int(ti["pos_scatter"])),
            v_align=1,
            rect_cache=rect_cache,
        )

    # Data-anchored callout annotations (with vertical collision repulsion!)
    resolved_callouts: List[List[Any]] = []
    immediate_dtxt: List[Tuple[int, str, float, float, str, float, int, int, int]] = []
    for idx_di, di in enumerate(dtxt_items, start=1):
        ln_d = int(di["layer_num"])
        if ln_d < 1 or ln_d > n_tot_layers:
            ln_d = 1
        l_p, t_p, w_p, h_p, _u, _ysl = _query_layer_rect_page_pct(op, gp, ln_d, rect_cache)
        rich = prepare_plot_label_rich_text(di["text"], format_math=di["format_math"])
        if not rich:
            continue
        mode = str(di.get("mode") or "data_xy")
        raw_dnm = str(di.get("obj_name") or f"Callout{idx_di}")
        if mode in ("cat_x_horiz", "cat_x_90", "cat_x_tilt"):
            xp = l_p + float(di["x_frac"]) * w_p + float(di.get("dx_shift_pct", 0.0))
            y_top = min(97.5, t_p + h_p + float(di["dy_below_pct"]))
            immediate_dtxt.append((ln_d, raw_dnm, xp, y_top, rich, float(di["fontsize"]), int(di["color_int"]), int(di["rotate"]), int(di["pos_scatter"])))
        else:
            xf = _map_data_to_frac(di["data_x"], di["x_bounds"][0], di["x_bounds"][1], di["invert_x"], di["log_x"])
            yf = _map_data_to_frac(di["data_y"], di["y_bounds"][0], di["y_bounds"][1], False, di["log_y"])
            xp = l_p + max(0.03, min(0.97, xf)) * w_p + float(di["dx_pct"])
            y_top = t_p + (1.0 - max(0.04, min(0.96, yf))) * h_p + float(di["dy_top_pct"])
            y_lo_clamp = t_p + 3.8
            y_hi_clamp = t_p + h_p - 3.8
            y_top = max(y_lo_clamp, min(y_hi_clamp, y_top))
            if di.get("no_repel"):
                immediate_dtxt.append((ln_d, raw_dnm, xp, y_top, rich, float(di["fontsize"]), int(di["color_int"]), int(di["rotate"]), int(di["pos_scatter"])))
            else:
                est_w = max(8.0, len(rich) * (float(di["fontsize"]) * 0.055))
                pos_sc = int(di["pos_scatter"])
                x_center = xp + (0.5 * est_w if pos_sc == 2 else (-0.5 * est_w if pos_sc == 1 else 0.0))
                resolved_callouts.append([xp, y_top, rich, float(di["fontsize"]), int(di["color_int"]), int(di["rotate"]), pos_sc, x_center, est_w, y_lo_clamp, y_hi_clamp, ln_d, raw_dnm])

    if len(resolved_callouts) >= 2:
        for _pass in range(12):
            moved = False
            resolved_callouts.sort(key=lambda r: r[1])
            for i in range(len(resolved_callouts)):
                for j in range(i + 1, len(resolved_callouts)):
                    a, b = resolved_callouts[i], resolved_callouts[j]
                    x_dist = abs(a[7] - b[7])
                    x_thresh = 0.58 * (a[8] + b[8]) + 4.0
                    min_dy = max(6.4, (a[3] + b[3]) * 0.21)
                    cur_dy = b[1] - a[1]
                    if x_dist < x_thresh and cur_dy < min_dy:
                        push = 0.52 * (min_dy - cur_dy)
                        a[1] = max(a[9], a[1] - push)
                        b[1] = min(b[10], b[1] + push)
                        if b[1] - a[1] < min_dy * 0.92:
                            if a[1] <= a[9] + 0.2:
                                b[1] = min(b[10], a[1] + min_dy)
                            else:
                                a[1] = max(a[9], b[1] - min_dy)
                        moved = True
            if not moved:
                break

    for c_it in resolved_callouts:
        immediate_dtxt.append((c_it[11], c_it[12], c_it[0], c_it[1], c_it[2], c_it[3], c_it[4], c_it[5], c_it[6]))

    for idx_im, (ln_im, raw_nm_im, xp_im, ytop_im, rich_im, fs_im, col_im, rot_im, psc_im) in enumerate(immediate_dtxt, start=1):
        lay_lp, lay_tp, lay_wp, lay_hp, _u, _ysl = _query_layer_rect_page_pct(op, gp, ln_im, rect_cache)
        gnm_im = _alloc_grobj_name(raw_nm_im, f"Callout{idx_im}")
        _apply_native_grobj_on_layer(
            op,
            gp,
            gp[ln_im - 1],
            ln_im,
            gnm_im,
            rich_im,
            physical_pt=fs_im,
            color_int=col_im,
            rotate_deg=rot_im,
            x_lf=(xp_im - lay_lp) / max(lay_wp, 1e-6),
            y_lf=(ytop_im - lay_tp) / max(lay_hp, 1e-6),
            h_align=_pos_scatter_to_h_align(psc_im),
            v_align=1,
            rect_cache=rect_cache,
        )

    activate_layer(op, gp, 1)
    _FLUSHED_PAGES.add(gname)


def apply_clamped_0_100_y_ticks(
    op: Any,
    gp: Any,
    gl: Any,
    layer_num_1based: int,
    wb: Any,
    used_sheets: set[str],
    xlim_lo: float,
    xlim_hi: float,
    *,
    ylim_top: float = 126.0,
    max_tick_val: float = 100.0,
    step_val: float = 20.0,
    side: str = "left",
    color_hex: str = "#111111",
    tick_pt: Optional[float] = None,
) -> float:
    """
    Configure a 100% NATIVE Origin Y / Y2 axis with interior top headroom (`eff_top = min(ylim_top, max_tick_val + 0.96 * step_val)`)
    so ticks & labels render natively at `0 .. max_tick_val` with ZERO spurious `120%` tick and ZERO fake line/text plots.
    Returns `eff_top` so callers can synchronize `y_bounds`.
    """
    _ = (xlim_lo, xlim_hi)
    spec = get_active_spec()
    pt_use = float(spec["tick_label_pt"] if tick_pt is None else tick_pt)
    bold_i = int(spec["bold_int"])
    c_int = ot.hex_to_origin_rgb_int(color_hex)
    f_id = get_font_id(op) if op is not None else 0
    clamped_fallback_top = min(float(ylim_top), float(max_tick_val) + 0.96 * float(step_val))
    want_ds_headroom = (
        wb is not None
        and op is not None
        and gp is not None
        and float(step_val) > 0.0
        and float(ylim_top) > float(max_tick_val) + 0.96 * float(step_val)
    )
    eff_top = float(ylim_top) if want_ds_headroom else clamped_fallback_top
    comp_pt = _compute_compensated_layer_pt(op, gp, layer_num_1based, pt_use)

    tk_ds_rng = ""
    if want_ds_headroom:
        n_steps = max(1, int(math.floor((float(max_tick_val) + 1e-9) / float(step_val))))
        raw_tks = [round(i * float(step_val), 8) for i in range(n_steps + 1)]
        if raw_tks[-1] < float(max_tick_val) - 1e-6:
            raw_tks.append(round(float(max_tick_val), 8))
        tk_vals = [int(round(v)) if abs(v - round(v)) < 1e-7 else v for v in raw_tks]
        tk_sh = unique_origin_short_name(f"YTkL{layer_num_1based}", used_sheets, default="YTk")
        wks_tk = wb.add_sheet(tk_sh)
        wks_tk.cols = 1
        wks_tk.from_list(0, tk_vals, lname="MajorTicks", axis="N")
        tk_ds_rng = f"[{wb.name}]{wks_tk.name}!A"

    activate_layer(op, gp, layer_num_1based)
    gl.set_ylim(0.0, eff_top)
    if side == "right":
        # Note: Dual-Y right layer (`gp.add_layer(2)`) renders its primary `layer.y` scale on the right spine (`showAxes=2; showLabels=2`),
        # and setting `layer.y2.from/to` in parallel also keeps unlinked `y2` axes synchronized.
        f_cl = f"layer.y.label.font={f_id}; layer.y2.label.font={f_id}; " if f_id > 0 else ""
        gl.lt_exec(
            f"layer.y.from=0; layer.y.to={eff_top}; layer.y2.from=0; layer.y2.to={eff_top}; "
            f"layer.y.inc={step_val}; layer.y2.inc={step_val}; "
            f"layer.y.ticks=0; layer.y2.ticks=1; layer.y.showLabels=2; "
            f"layer.y.minorTicks=0; layer.y.showMinorTicks=0; layer.y2.minorTicks=0; layer.y2.showMinorTicks=0; "
            f"{f_cl}layer.y.label.pt={comp_pt:.4f}; layer.y2.label.pt={comp_pt:.4f}; "
            f"layer.y.label.bold={bold_i}; layer.y2.label.bold={bold_i}; "
            f"layer.y.label.color={c_int}; layer.y2.label.color={c_int};"
        )
    else:
        f_cl = f"layer.y.label.font={f_id}; " if f_id > 0 else ""
        gl.lt_exec(
            f"layer.y.from=0; layer.y.to={eff_top}; layer.y.inc={step_val}; "
            f"layer.y.ticks=1; layer.y2.ticks=0; layer.y.showLabels=1; "
            f"layer.y.minorTicks=0; layer.y.showMinorTicks=0; "
            f"{f_cl}layer.y.label.pt={comp_pt:.4f}; layer.y.label.bold={bold_i}; layer.y.label.color={c_int};"
        )
    if tk_ds_rng:
        ok_tk = oc.set_axis_ticks_dataset(op, gp.name, layer_num_1based - 1, axis="y", dataset_range=tk_ds_rng)
        if not ok_tk:
            eff_top = clamped_fallback_top
            activate_layer(op, gp, layer_num_1based)
            gl.set_ylim(0.0, eff_top)
            gl.lt_exec(f"layer.y.from=0; layer.y.to={eff_top}; layer.y.inc={step_val};")
    return eff_top


def _flush_all_pending_pages(op: Any) -> None:
    all_names = (
        set(_PENDING_AXIS_TITLES.keys())
        | set(_PENDING_TEXT_ITEMS.keys())
        | set(_PENDING_DATA_TEXT_ITEMS.keys())
        | set(_PENDING_LEGENDS.keys())
    )
    prev_pe = op.pe.cd()
    for gname in list(all_names):
        if gname in _FLUSHED_PAGES:
            continue
        gp = op.find_graph(gname)
        if gp is not None:
            flush_page_overlays(op, gp)
    op.pe.cd(prev_pe)


def _safe_save_opju(op: Any, out_p: Path) -> str:
    """Flush any un-exported graph overlays and save `.opju` (or `.opj` on Origin < 9.5) via canonical `save_working_project`."""
    return pio.save_working_project(
        op,
        out_p,
        allow_locked_rename=True,
        strict_verify=False,
        pre_save_hook=_flush_all_pending_pages,
    )


def _apply_solid_fill_fallback_any(
    dp_or_plot: Any,
    c_prim: int,
    border_color: int,
    *,
    gl: Optional[Any] = None,
    plot_idx_1based: Optional[int] = None,
) -> None:
    """Apply solid fill + border fallback safely on either `originpro.Plot` or raw `OriginExt.DataPlot`."""
    if gl is not None and plot_idx_1based is not None:
        gl.lt_exec(
            f"range rr = !{int(plot_idx_1based)}; set rr -pf 1; set rr -pfb {int(c_prim)}; set rr -pbc {int(border_color)};"
        )
        return
    if hasattr(dp_or_plot, "set_cmd"):
        dp_or_plot.set_cmd("-pf 1")
        dp_or_plot.set_cmd(f"-pfb {int(c_prim)}")
        dp_or_plot.set_cmd(f"-pbc {int(border_color)}")
        return
    try:
        idx_1 = int(dp_or_plot.GetIndex()) + 1 if hasattr(dp_or_plot, "GetIndex") else 1
        parent_gl = dp_or_plot.GetParent() if hasattr(dp_or_plot, "GetParent") else None
        lt_cmd = f"range rr = !{idx_1}; set rr -pf 1; set rr -pfb {int(c_prim)}; set rr -pbc {int(border_color)};"
        if parent_gl is not None and hasattr(parent_gl, "LT_execute"):
            parent_gl.LT_execute(lt_cmd)
            return
        if hasattr(dp_or_plot, "LT_execute"):
            dp_or_plot.LT_execute(lt_cmd)
    except Exception:
        pass


def apply_origin_bar_gradient_and_label(
    p: Any,
    c_prim: int,
    c_bottom: Optional[int] = None,
    *,
    shading_mode: int = 2,
    grad_lightness: int = 90,
    grad_dir: int = 0,
    gap: int = 24,
    border_color: int = -4,
    border_width: float = 1.0,
    label_color: Optional[int] = None,
    label_size: float = 21.0,
    label_fmt: str = ".2",
    has_yerr: bool = True,
    label_y_offset: Optional[int] = None,
    label_angle: int = 0,
    gl: Optional[Any] = None,
    plot_idx_1based: Optional[int] = None,
    tnr_font_id: int = 0,
    tnr_face_dword: int = 1852392883,
) -> None:
    """
    Polymorphic two-step OriginExt.TreeNode commit for vertical bar gradient (`ShadingMode=2` explicit
    two-color soft-white gradient, `ShadingMode=1` lightness gradient, or `ShadingMode=0` solid/colorlist)
    + top bold value labels. Accepts either `originpro.Plot` (`p.obj`) or raw `OriginExt.DataPlot`.
    """
    _ = tnr_font_id
    raw_obj = getattr(p, "obj", None)
    dp_obj = raw_obj if (raw_obj is not None and hasattr(raw_obj, "Theme")) else p
    is_raw_dp = dp_obj is p and not hasattr(p, "set_cmd")
    y_off = int(label_y_offset) if label_y_offset is not None else ((20 if has_yerr else 10) if is_raw_dp else (18 if has_yerr else 8))

    caps = oc.get_session_capabilities()
    if caps.supports_theme_treenode_gradient:
        try:
            tr = dp_obj.Theme
            pat = getattr(tr, "Pattern", None)
            fill = getattr(pat, "Fill", None) if pat is not None else None
            if fill is not None:
                fill.SetIntValue(int(c_prim), "FillColor")
                fill.SetIntValue(int(shading_mode), "ShadingMode")
                dp_obj.Theme = tr

                tr = dp_obj.Theme
                pat = getattr(tr, "Pattern", None)
                fill = getattr(pat, "Fill", None) if pat is not None else None
                if fill is not None:
                    fill.SetIntValue(int(c_prim), "FillColor")
                    fill.SetIntValue(int(shading_mode), "ShadingMode")
                    fill.SetIntValue(int(grad_dir), "GradDirection")
                    if shading_mode == 2 and c_bottom is not None:
                        fill.SetIntValue(int(c_bottom), "GradColor")
                    elif shading_mode == 1:
                        fill.SetIntValue(int(grad_lightness), "GradLightness")

            bdr = getattr(pat, "Border", None) if pat is not None else None
            if bdr is not None:
                eff_bw = max(0.0, float(border_width))
                eff_bc = int(c_prim) if eff_bw <= 0.01 else int(border_color)
                bdr.SetIntValue(eff_bc, "Color")
                bdr.SetDoubleValue(eff_bw, "Width")
            if getattr(tr, "Spacing", None) is not None:
                tr.Spacing.SetIntValue(int(gap), "Gap")

            if label_color is not None:
                lbl = getattr(tr, "Label", None)
                if lbl is not None:
                    lbl.SetIntValue(1, "Enable")
                    lbl.SetIntValue(3, "PosColumn")
                    lbl.SetDoubleValue(float(label_size), "Size")
                    lbl.SetIntValue(int(get_active_spec()["bold_int"]), "Bold")
                    lbl.SetIntValue(int(label_color), "Color")
                    lbl.SetIntValue(0, "FrameType")
                    lbl.SetIntValue(0, "WhiteOut")
                    lbl.SetIntValue(1, "Form")
                    lbl.SetStrValue(str(label_fmt), "FormatString")
                    lbl.SetIntValue(y_off, "YOffset")
                    if label_angle:
                        lbl.SetIntValue(int(label_angle), "Angle")
                    if tnr_face_dword:
                        lbl.SetIntValue(int(tnr_face_dword), "Face")
                else:
                    oc.record_compat_warning(
                        f"Bar Theme TreeNode lacked 'Label' node on plot {plot_idx_1based or '?'}; caller must apply OC two-pass label fallback."
                    )

            dp_obj.Theme = tr
            if gl is not None and plot_idx_1based is not None:
                gl.lt_exec(f"range rr = !{int(plot_idx_1based)}; set rr -pbc {int(border_color)};")
            elif hasattr(p, "set_cmd"):
                p.set_cmd(f"-pbc {int(border_color)}")
            elif fill is None:
                try:
                    idx_1 = int(dp_obj.GetIndex()) + 1 if hasattr(dp_obj, "GetIndex") else 1
                    parent_gl = dp_obj.GetParent() if hasattr(dp_obj, "GetParent") else None
                    if parent_gl is not None and hasattr(parent_gl, "LT_execute"):
                        parent_gl.LT_execute(f"range rr = !{idx_1}; set rr -pbc {int(border_color)};")
                except Exception:
                    pass
            return
        except (AttributeError, TypeError, RuntimeError) as exc:
            oc.record_compat_warning(
                f"Bar Theme TreeNode gradient unavailable on {caps.release_name} ({exc}); applied solid fill fallback."
            )
    else:
        oc.record_compat_warning(
            f"Bar Theme TreeNode gradient skipped on {caps.release_name} (< 9.8); applied LabTalk solid fill fallback."
        )

    _apply_solid_fill_fallback_any(p, c_prim, border_color, gl=gl, plot_idx_1based=plot_idx_1based)


def _strip_hidden_offcanvas_axis_titles(gp: Any) -> None:
    """
    Delete unused hidden axis titles (`XT`, `YR`) with `label -r` BEFORE `expGraph`
    so Tight / Tight-in-Page cropping (`tr.Margin:=1` or `3`) never expands to off-canvas coordinates.
    """
    try:
        for ly in gp:
            ly.activate()
            ly.lt_exec(
                "if (exist(XT, 16) && XT.show==0) { label -r XT; }; "
                "if (exist(YR, 16) && YR.show==0) { label -r YR; };"
            )
    except Exception:
        pass


def _resolve_placeholder_axis_text(op: Any, gp: Any, lay_num: int, gnm: str, raw_txt: str) -> str:
    """Resolve `%(?X)` / `%(?Y)` placeholders from the layer's primary plot worksheet column labels if present."""
    if "%(?" not in raw_txt:
        return raw_txt
    try:
        snap_g = pio.snapshot_graph_bindings(op, gp)
        layers_s = snap_g.get("layers") or []
        if lay_num - 1 < len(layers_s):
            ly_s = layers_s[lay_num - 1]
            plots_s = ly_s.get("plots") or []
            if plots_s:
                pt0 = plots_s[0]
                wks = pio._find_exact_sheet(op, str(pt0.get("book") or ""), str(pt0.get("sheet") or ""))
                col_tok = pt0.get("x_col") if "X" in gnm.upper() else pt0.get("y_col")
                if wks is not None and col_tok:
                    _sn, ci = pio._resolve_col_short_name_and_idx(wks, str(col_tok))
                    if ci >= 0:
                        ln_v = str(wks.get_label(ci, "L") or _sn or "").strip()
                        un_v = str(wks.get_label(ci, "U") or "").strip()
                        lbl = f"{ln_v} ({un_v})" if (ln_v and un_v and un_v not in ln_v) else (ln_v or un_v)
                        if lbl:
                            return prepare_plot_label_rich_text(lbl, format_math=True)
    except Exception:
        pass
    return ""


def _normalize_legend_swatch_spacing(txt: str) -> str:
    """Normalize Origin GUI-saved `\\l(1.1)\\b( Text)` or `\\l(1.1)Text` so swatch splitting always matches cleanly."""
    s = re.sub(r"(\\l\(\d+(?:\.\d+)?\))\\b\(\s+", r"\1 \\b(", str(txt or ""))
    s = re.sub(r"(\\l\(\d+(?:\.\d+)?\))(?=\S)", r"\1 ", s)
    return s


def list_layout_pages_in_project(
    op: Any,
    oc_dir: Optional[str | Path] = None,
) -> List[str]:
    """Enumerate all Origin LayoutPage short names (`GetType() == 11`) across the active project.

    `originpro.pages('l')` is unsupported in originpro (its internal `_PO_PAGE_TYPES` only maps
    `'w'`, `'m'`, `'g'`, `'i'` and silently drops `LayoutPage` type 11 via `KeyError`).
    """
    names: List[str] = []
    seen_ci: set[str] = set()

    def _add(nm: Any) -> None:
        s = str(nm or "").strip()
        if s and s.casefold() not in seen_ci:
            seen_ci.add(s.casefold())
            names.append(s)

    try:
        po = getattr(op, "po", None)
        get_pages = getattr(po, "GetPages", None)
        if callable(get_pages):
            for pg in get_pages():
                try:
                    if int(pg.GetType()) == 11:
                        pg_nm = getattr(pg, "Name", None)
                        if not pg_nm and callable(getattr(pg, "GetName", None)):
                            pg_nm = pg.GetName()
                        _add(pg_nm)
                except Exception:
                    continue
    except Exception:
        pass

    if not names and oc_dir is not None:
        try:
            bfs = list_project_pages_bfs(op, oc_dir)
            for row in bfs:
                if int(row.get("oc_type") or 0) == 11:
                    _add(row.get("name"))
        except Exception:
            pass

    if not names:
        try:
            for p_l in op.pages("l"):
                _add(getattr(p_l, "name", ""))
        except Exception:
            pass

    return names


@contextmanager
def _shield_native_grobj_texts_for_com_export(
    op: Any,
    primary_gp: Any,
    linked_graphs: Optional[Sequence[Tuple[str, str]]] = None,
    *,
    preserve_user_objects: bool = False,
) -> Iterator[None]:
    """
    Transiently shield visible `GROBJ_TN_TEXT` objects (`XB`, `YL`, `YR`, `XT`, `ZF`, `Legend`, text notes)
    during external COM `expGraph` (which draws spurious overlines on `GROBJ_TN_TEXT` in OriginPro 2024 COM),
    substituting crisp zero-overline `tr.Label` items on a temporary layer and unconditionally restoring
    100% of native `GraphObject`s and layer/workbook state in `finally`.
    """
    if not _needs_com_text_shield():
        yield
        return

    skip_names_upper = {
        "SPECTRUM1",
        "COLORSCALE",
        "3D",
        "__BCO2",
        "__FRAMESRCDATAINFOS",
        "BBUTN1",
        "RANGE",
    }
    target_records: List[Tuple[str, Any]] = []
    prev_pe = "/"
    try:
        prev_pe = str(op.pe.cd() or "/")
    except Exception:
        prev_pe = "/"

    if linked_graphs:
        seen_ci: set[Tuple[str, str]] = set()
        for pe_fld, gn_link in linked_graphs:
            key_ci = (str(pe_fld or "/").lower(), str(gn_link or "").lower())
            if not gn_link or key_ci in seen_ci:
                continue
            seen_ci.add(key_ci)
            try:
                oc.set_lt_str_safe(op, "__so_sh_cd$", str(pe_fld or "/"))
                op.lt_exec('pe_cd "%(__so_sh_cd$)";')
                gp_found = op.find_graph(str(gn_link))
                if gp_found is not None and hasattr(gp_found, "obj") and hasattr(gp_found.obj, "Layers"):
                    target_records.append((str(pe_fld or "/"), gp_found))
            except Exception:
                pass
        try:
            op.lt_exec("del -vs __so_sh_cd$;")
        except Exception:
            pass
    elif (
        primary_gp is not None
        and hasattr(primary_gp, "add_layer")
        and hasattr(primary_gp, "__getitem__")
        and hasattr(primary_gp, "obj")
        and hasattr(primary_gp.obj, "Layers")
    ):
        target_records.append((prev_pe, primary_gp))

    if not target_records:
        yield
        return

    created_tmp_layers: List[Tuple[str, Any, Any, int]] = []
    created_tmp_books: List[Any] = []
    hidden_grobjs: List[Tuple[str, Any, int, str, Any]] = []

    try:
        active_spec = get_active_spec()
        default_face_dw = get_font_face_dword(op)
        default_bold = int(active_spec.get("bold_int", 1))
        upi = _origin_units_per_inch(active_spec)

        for pe_fld, g_item in target_records:
            try:
                oc.set_lt_str_safe(op, "__so_sh_cd$", pe_fld)
                op.lt_exec('pe_cd "%(__so_sh_cd$)";')
            except Exception:
                pass

            orig_layer_cnt = int(g_item.obj.Layers.Count)
            _refresh_graph_for_measure(op, g_item)
            tgt_wh = _PAGE_TARGET_INCHES.get(g_item.name)
            pw_in = tgt_wh[0] if tgt_wh else max(1.5, float(getattr(g_item.obj, "Width", 8.0)))
            ph_in = tgt_wh[1] if tgt_wh else max(1.2, float(getattr(g_item.obj, "Height", 6.0)))
            unit_to_pct_w = 100.0 / (pw_in * upi)
            cap_to_pct_h = 100.0 / (ph_in * 78.0)
            rect_cache: Dict[int, Tuple[float, float, float, float, int, int]] = {}

            # Tuple: (xp_pct, yb_pct, rich_str, fs_pt, col_i, rot_deg, pos_sc, face_dw, bold_i)
            shield_primitives: List[Tuple[float, float, str, float, int, int, int, int, int]] = []
            # Tuple: (x_left_pct, yb_bottom_pct, x_right_pct, yb_top_pct, border_col_i)
            shield_frame_boxes: List[Tuple[float, float, float, float, int]] = []
            to_hide_on_graph: List[Tuple[int, str, Any]] = []

            for l_idx in range(orig_layer_cnt):
                lay_num = l_idx + 1
                gl_cur = g_item[l_idx]
                # Skip legacy `_Typography_Overlay` `Anchors` layers (already `tr.Label`, zero `GROBJ_TN_TEXT`)
                try:
                    plist_cur = gl_cur.plot_list()
                    if plist_cur and all("anchors" in str(dp.obj.GetDatasetName() or "").lower() for dp in plist_cur):
                        continue
                except Exception:
                    pass

                l_p, t_p, w_p, h_p, _uc, _ysl = _query_layer_rect_page_pct(op, g_item, lay_num, rect_cache)
                activate_layer(op, g_item, lay_num)
                _is3d_sh = oc.lt_float_safe(op, "layer.is3D")
                if _is3d_sh is not None and math.isfinite(_is3d_sh) and int(round(_is3d_sh)) == 1:
                    continue
                is_2d_cart_sh = oc.is_2d_cartesian_layer(op, g_item.name, l_idx)

                def _is_fin(val_f: Any) -> bool:
                    return isinstance(val_f, (int, float)) and not isinstance(val_f, bool) and math.isfinite(float(val_f))

                x_from_lt = oc.lt_float_safe(op, "layer.x.from")
                x_to_lt = oc.lt_float_safe(op, "layer.x.to")
                y_from_lt = oc.lt_float_safe(op, "layer.y.from")
                y_to_lt = oc.lt_float_safe(op, "layer.y.to")
                x_type_lt = oc.lt_float_safe(op, "layer.x.type")
                y_type_lt = oc.lt_float_safe(op, "layer.y.type")
                x_is_log_s = _is_fin(x_type_lt) and int(round(float(x_type_lt))) == 2
                y_is_log_s = _is_fin(y_type_lt) and int(round(float(y_type_lt))) == 2
                has_x_scale = ls.has_valid_axis_span(x_from_lt, x_to_lt, is_log=x_is_log_s)
                has_y_scale = ls.has_valid_axis_span(y_from_lt, y_to_lt, is_log=y_is_log_s)

                for go in list(gl_cur.obj.GraphObjects):
                    gnm = str(getattr(go, "Name", "") or "").strip()
                    if not gnm or gnm.startswith("_") or gnm.upper() in skip_names_upper or "BUTN" in gnm.upper():
                        continue
                    try:
                        tr_go = go.Theme
                        if int(tr_go.GetIntValue("Show")) == 0:
                            continue
                    except Exception:
                        sh_lt = oc.lt_float_safe(op, f"{gnm}.show")
                        if sh_lt is None or int(round(sh_lt)) == 0:
                            continue

                    try:
                        raw_txt = str(go.Text or "")
                    except Exception:
                        continue
                    if not raw_txt.strip():
                        continue
                    gnm_u = gnm.upper()
                    is_leg_obj = gnm_u == "LEGEND"
                    box_lt = oc.lt_float_safe(op, f"{gnm}.box")
                    bg_lt = oc.lt_float_safe(op, f"{gnm}.background")
                    box_int = int(round(box_lt)) if (box_lt is not None and math.isfinite(box_lt)) else 0
                    bg_int = int(round(bg_lt)) if (bg_lt is not None and math.isfinite(bg_lt)) else 0
                    has_frame_or_bg = (box_int != 0) or (bg_int != 0)
                    is_framed_legend = is_leg_obj and ((bg_int == 1 and box_int in (0, 1)) or (box_int == 1 and bg_int in (0, 1)))
                    # Never alter arbitrary shaded/framed user callouts (`UserNote` with box/shadow/whiteout);
                    # framed `Legend` (`background == 1` black border) is shielded with an explicit crisp frame box!
                    if has_frame_or_bg and not is_framed_legend:
                        continue
                    raw_txt_clean = raw_txt.strip("\r\n")
                    if not raw_txt_clean.strip():
                        continue
                    if "%(?" in raw_txt_clean:
                        raw_txt_clean = _resolve_placeholder_axis_text(op, g_item, lay_num, gnm, raw_txt_clean)
                        if not raw_txt_clean:
                            continue
                    # Resolve live `%(k)` / `%(lay.k)` plot-name macros on `Legend` before `tr.Label` shielding
                    if is_leg_obj and "%(" in raw_txt_clean:
                        def _sub_leg_macro(m_leg: re.Match[str]) -> str:
                            tok_m = m_leg.group(0)
                            try:
                                op.lt_exec(f'__so_lres$ = "{tok_m}";')
                                val_m = oc.get_lt_str_safe(op, "__so_lres$").strip()
                                return val_m if val_m and val_m != tok_m else tok_m
                            except Exception:
                                return tok_m
                        raw_txt_clean = re.sub(r"%\(\d+(?:\.\d+)?(?:,@[A-Za-z]+)?\)", _sub_leg_macro, raw_txt_clean)
                        try:
                            op.lt_exec("del -vs __so_lres$;")
                        except Exception:
                            pass

                    # Upgrade bare `\l(k)` swatch refs to `\l(lay_num.k)` so `tr.Label` on `gl_tmp` binds the exact plot!
                    txt_upgraded = re.sub(r"\\l\((\d+)\)", rf"\\l({lay_num}.\1)", raw_txt_clean)
                    if is_leg_obj:
                        txt_upgraded = _normalize_legend_swatch_spacing(txt_upgraded)

                    att_lt = oc.lt_float_safe(op, f"{gnm}.attach")
                    orig_att = int(round(float(att_lt))) if _is_fin(att_lt) else 0

                    raw_fs = oc.lt_float_safe(op, f"{gnm}.fsize")
                    if raw_fs is None or not math.isfinite(raw_fs) or raw_fs <= 0:
                        try:
                            raw_fs = float(go.Theme.Font.GetDoubleValue("Size"))
                        except Exception:
                            raw_fs = 20.0
                    phys_fs = max(4.5, _read_physical_layer_pt(op, g_item, lay_num, float(raw_fs), rect_cache, attach=orig_att))

                    col_lt = oc.lt_float_safe(op, f"{gnm}.color")
                    col_i = int(round(col_lt)) if (col_lt is not None and math.isfinite(col_lt)) else 16843009
                    if col_i in (0, 1):
                        col_i = 16843009
                    elif 2 <= col_i <= 24:
                        hx_idx = oc.decode_origin_color_hex(col_i)
                        if hx_idx:
                            col_i = ot.hex_to_origin_rgb_int(hx_idx)
                    rot_lt = oc.lt_float_safe(op, f"{gnm}.rotate")
                    rot_deg = int(round(rot_lt)) if (rot_lt is not None and math.isfinite(rot_lt)) else 0

                    face_dw = default_face_dw
                    h_al, v_al = 1, 1
                    dim_u: Optional[int] = None
                    try:
                        tr_go = go.Theme
                        if getattr(tr_go, "Font", None) is not None:
                            fd_v = int(tr_go.Font.GetIntValue("Face"))
                            if fd_v != 0:
                                face_dw = fd_v
                        if getattr(tr_go, "Alignment", None) is not None:
                            h_al = int(tr_go.Alignment.GetIntValue("Horizontal"))
                            v_al = int(tr_go.Alignment.GetIntValue("Vertical"))
                        if getattr(tr_go, "Dimension", None) is not None:
                            dim_u = int(tr_go.Dimension.GetIntValue("Units"))
                    except Exception:
                        pass

                    x_raw = oc.lt_float_safe(op, f"{gnm}.x")
                    y_raw = oc.lt_float_safe(op, f"{gnm}.y")
                    coords_resolved = False
                    xp_pct = l_p + 0.5 * w_p
                    y_top_pct = t_p + 0.5 * h_p

                    # Full-bleed [0,0,100,100] overlay layers (Layer >= 2) share Layer 1's visual frame;
                    # inset sub-layers (`_uc == 7`, small rect) preserve their own independent layer rect.
                    box_l_p, box_t_p, box_w_p, box_h_p = l_p, t_p, w_p, h_p
                    if lay_num > 1 and (w_p >= 98.0 and h_p >= 98.0):
                        l1_p, t1_p, w1_p, h1_p, _, _ = _query_layer_rect_page_pct(op, g_item, 1, rect_cache)
                        if w1_p < 98.0 or h1_p < 98.0:
                            box_l_p, box_t_p, box_w_p, box_h_p = l1_p, t1_p, w1_p, h1_p

                    # WYSIWYG 1:1 primary path: read Origin's REAL rendered bounding box `(lt_l, lt_t, lt_w, lt_h)`
                    # in Page-% directly from LabTalk so exported raster matches `.opju` 1:1 (fixing `XB`/`YL`
                    # tick collision and Legend horizontal drift on all journal specs).
                    # Skip LabTalk bbox on raw Origin-template `attach == 2` AutoPos axis titles (whose LabTalk
                    # `left`/`top` report un-laid-out coordinates) and reject off-page/uninitialized boxes.
                    real_lt_bbox = (
                        None
                        if (gnm_u in {"XB", "YL", "YR", "XT"} and orig_att == 2)
                        else _query_grobj_lt_bbox_page_pct(op, g_item, lay_num, gnm, refresh=False)
                    )
                    if real_lt_bbox is not None:
                        rl_p, rt_p, rw_p, rh_p = real_lt_bbox
                        if (
                            -2.0 <= rl_p <= 102.0
                            and -2.0 <= rt_p <= 102.0
                            and 0.0 < rw_p <= 104.0
                            and 0.0 < rh_p <= 104.0
                            and (rl_p + rw_p) <= 102.0
                            and (rt_p + rh_p) <= 102.0
                        ):
                            coords_resolved = True
                            xp_pct = rl_p + (0.5 * rw_p if h_al == 1 else (rw_p if h_al == 2 else 0.0))
                            y_top_pct = rt_p + (0.5 * rh_p if v_al == 1 else (rh_p if v_al == 2 else 0.0))
                        else:
                            real_lt_bbox = None

                    if not coords_resolved and orig_att == 1:
                        _refresh_graph_for_measure(op, g_item)
                        pg_xy_1 = oc.query_grobj_page_pct(op, g_item.name, l_idx, gnm)
                        if pg_xy_1 is not None:
                            xp_pct, y_top_pct = pg_xy_1
                            coords_resolved = True
                        elif (
                            not (is_2d_cart_sh and gnm_u in {"XB", "XT", "YL", "YR"})
                            and x_raw is not None
                            and y_raw is not None
                            and math.isfinite(x_raw)
                            and math.isfinite(y_raw)
                        ):
                            if -1.0 <= float(x_raw) <= 2.0 and -1.0 <= float(y_raw) <= 2.0:
                                xp_pct = float(x_raw) * 100.0
                                y_top_pct = float(y_raw) * 100.0
                                coords_resolved = True
                            elif -10.0 <= float(x_raw) <= 110.0 and -10.0 <= float(y_raw) <= 110.0:
                                xp_pct = float(x_raw)
                                y_top_pct = float(y_raw)
                                coords_resolved = True
                    elif (
                        not coords_resolved
                        and orig_att == 0
                        and is_2d_cart_sh
                        and has_x_scale
                        and has_y_scale
                        and x_raw is not None
                        and y_raw is not None
                        and math.isfinite(x_raw)
                        and math.isfinite(y_raw)
                        and (
                            gnm_u in {"XB", "XT", "YL", "YR"}
                            or (gnm_u == "LEGEND" and (float(x_raw) > 1.2 or float(y_raw) > 1.2 or float(x_raw) < -0.2))
                        )
                    ):
                        fx_ax = ls.axis_data_to_frac(float(x_raw), float(x_from_lt), float(x_to_lt), is_log=x_is_log_s)
                        fy_ax = ls.axis_data_to_frac(float(y_raw), float(y_from_lt), float(y_to_lt), is_log=y_is_log_s)
                        if -1.5 <= fx_ax <= 2.5 and -1.5 <= fy_ax <= 2.5:
                            xp_pct = box_l_p + fx_ax * box_w_p
                            y_top_pct = box_t_p + (1.0 - fy_ax) * box_h_p
                            coords_resolved = True
                    if (
                        not coords_resolved
                        and orig_att == 0
                        and not (is_2d_cart_sh and gnm_u in {"XB", "XT", "YL", "YR"})
                        and x_raw is not None
                        and y_raw is not None
                        and math.isfinite(x_raw)
                        and math.isfinite(y_raw)
                        and -3.5 <= float(x_raw) <= 4.5
                        and -3.5 <= float(y_raw) <= 4.5
                    ):
                        xp_pct = box_l_p + float(x_raw) * box_w_p
                        y_top_pct = box_t_p + float(y_raw) * box_h_p
                        coords_resolved = True

                    if not coords_resolved:
                        _refresh_graph_for_measure(op, g_item)
                        pg_xy = oc.query_grobj_page_pct(op, g_item.name, l_idx, gnm)
                        if pg_xy is not None and (
                            gnm_u not in {"XB", "YL", "YR", "XT"}
                            or (-10.0 <= float(pg_xy[0]) <= 110.0 and -10.0 <= float(pg_xy[1]) <= 110.0)
                        ):
                            xp_pct, y_top_pct = pg_xy
                            coords_resolved = True
                        elif (
                            orig_att == 2
                            and gnm_u not in {"XB", "YL", "YR", "XT", "ZF", "ZB"}
                            and has_x_scale
                            and has_y_scale
                            and x_raw is not None
                            and y_raw is not None
                            and math.isfinite(x_raw)
                            and math.isfinite(y_raw)
                        ):
                            fx_d = _map_data_to_frac(
                                float(x_raw),
                                min(x_from_lt, x_to_lt),
                                max(x_from_lt, x_to_lt),
                                x_from_lt > x_to_lt,
                                x_is_log_s,
                            )
                            fy_d = _map_data_to_frac(
                                float(y_raw),
                                min(y_from_lt, y_to_lt),
                                max(y_from_lt, y_to_lt),
                                y_from_lt > y_to_lt,
                                y_is_log_s,
                            )
                            cand_xp = box_l_p + fx_d * box_w_p
                            cand_yp = box_t_p + (1.0 - fy_d) * box_h_p
                            if -10.0 <= cand_xp <= 110.0 and -10.0 <= cand_yp <= 110.0:
                                xp_pct, y_top_pct = cand_xp, cand_yp
                                coords_resolved = True

                    if gnm_u in {"XB", "YL", "YR", "XT"} and (not coords_resolved or orig_att == 2):
                        l_in = (box_l_p / 100.0) * pw_in
                        t_in = (box_t_p / 100.0) * ph_in
                        w_in = (box_w_p / 100.0) * pw_in
                        h_in = (box_h_p / 100.0) * ph_in
                        eff_u_code = 1 if (lay_num > 1 and _uc == 7) else _uc
                        off_in, edge_pad = compute_axis_title_offset_in(
                            gnm_u,
                            pw_in=pw_in,
                            ph_in=ph_in,
                            w_p=box_w_p,
                            h_p=box_h_p,
                            t_p=box_t_p,
                            u_code=eff_u_code,
                            axis_title_pt=phys_fs,
                            orig_fs=phys_fs,
                            has_vis_y_lbl=(_ysl != 0),
                        )
                        if gnm_u == "XB":
                            safe_xp = box_l_p + 0.5 * box_w_p
                            safe_yp = (min(ph_in - edge_pad, t_in + h_in + off_in) / ph_in) * 100.0
                            xp_pct = safe_xp
                            y_top_pct = (
                                safe_yp
                                if (not coords_resolved or y_top_pct > 99.0 or y_top_pct < safe_yp)
                                else y_top_pct
                            )
                        elif gnm_u == "XT":
                            safe_xp = box_l_p + 0.5 * box_w_p
                            safe_yp = (max(edge_pad, t_in - off_in) / ph_in) * 100.0
                            xp_pct = safe_xp
                            y_top_pct = (
                                safe_yp
                                if (not coords_resolved or y_top_pct < 1.0 or y_top_pct > safe_yp)
                                else y_top_pct
                            )
                        elif gnm_u == "YL":
                            safe_xp = (max(edge_pad, l_in - off_in) / pw_in) * 100.0
                            safe_yp = box_t_p + 0.5 * box_h_p
                            y_top_pct = safe_yp
                            xp_pct = (
                                safe_xp
                                if (not coords_resolved or xp_pct < 1.0 or xp_pct > safe_xp)
                                else xp_pct
                            )
                        else:
                            yr_s = max(0.35, phys_fs / 28.0)
                            yr_pad = max(edge_pad, 0.34 * yr_s)
                            safe_xp = (min(pw_in - yr_pad, l_in + w_in + off_in + 0.32 * yr_s) / pw_in) * 100.0
                            safe_yp = box_t_p + 0.5 * box_h_p
                            y_top_pct = safe_yp
                            xp_pct = (
                                safe_xp
                                if (not coords_resolved or xp_pct > 99.0 or xp_pct < safe_xp)
                                else xp_pct
                            )
                        coords_resolved = True
                    elif not coords_resolved and preserve_user_objects:
                        # Unknown custom attachment on a preserved user object: leave untouched rather than guessing center
                        continue

                    bd_lt = oc.lt_float_safe(op, f"{gnm}.bold")
                    if "\\b(" in txt_upgraded:
                        bold_i = 1
                    elif _is_fin(bd_lt):
                        bold_i = 1 if int(round(float(bd_lt))) != 0 else 0
                    else:
                        lay_bd_lt = oc.lt_float_safe(op, "layer.x.label.bold")
                        bold_i = (
                            (1 if int(round(float(lay_bd_lt))) != 0 else 0)
                            if _is_fin(lay_bd_lt)
                            else default_bold
                        )
                    pos_sc = 0 if h_al == 1 else (1 if h_al == 2 else 2)

                    lines_split = [ln_s.strip() for ln_s in txt_upgraded.splitlines()]
                    while lines_split and not lines_split[0]:
                        lines_split.pop(0)
                    while lines_split and not lines_split[-1]:
                        lines_split.pop()
                    if not lines_split:
                        continue
                    sh_mult = 1.84 if ("\\l(" in txt_upgraded and is_leg_obj) else 1.46
                    row_step_pct = max(2.0, phys_fs * sh_mult * cap_to_pct_h)
                    n_lns = len(lines_split)
                    leg_min_x = 100.0
                    leg_max_x = 0.0
                    leg_min_top = 100.0
                    leg_max_top = 0.0
                    leg_m_box = (
                        ls.compute_legend_swatch_metrics_pct(
                            phys_fs,
                            pw_in=pw_in,
                            ph_in=ph_in,
                            units_per_in=upi,
                            w_pct=box_w_p,
                            h_pct=box_h_p,
                        )
                        if is_leg_obj
                        else None
                    )
                    pad_x_b = 1.15
                    if real_lt_bbox is not None:
                        # Direct 1:1 WYSIWYG placement from Origin's real measured bounding box `(rl_p, rt_p, rw_p, rh_p)`.
                        rl_p, rt_p, rw_p, rh_p = real_lt_bbox
                        rot_norm_sh = int(rot_deg) % 360
                        is_vert_rot_sh = rot_norm_sh in (90, 270)
                        if is_framed_legend:
                            shield_frame_boxes.append(
                                (
                                    max(0.4, rl_p),
                                    100.0 - min(99.6, rt_p + rh_p),
                                    min(99.6, rl_p + rw_p),
                                    100.0 - max(0.4, rt_p),
                                    col_i,
                                )
                            )
                        use_leg_grid_align = bool(is_leg_obj and active_spec.get("legend_grid_align", True))
                        row_split_cache = [
                            ls.split_horizontal_legend_swatch_segments(
                                ln_s,
                                phys_fs_pt=phys_fs,
                                w_pct=box_w_p,
                                unit_to_pct_w=unit_to_pct_w,
                                inter_gap_pct=2.7,
                            )
                            for ln_s in lines_split
                        ]
                        grid_aligned_rows = (
                            ls.align_horizontal_legend_grid(row_split_cache, inter_gap_pct=2.7)
                            if use_leg_grid_align
                            else row_split_cache
                        )
                        is_grid_aligned_multi = (
                            use_leg_grid_align
                            and sum(1 for sw_p, _sws, _trw in grid_aligned_rows if len(sw_p) >= 2) >= 2
                        )
                        row_split_cache = grid_aligned_rows
                        max_est_multi_w = max(
                            (tot_rw for sw_p, _seg_ws, tot_rw in row_split_cache if len(sw_p) >= 2),
                            default=0.0,
                        )
                        multi_w_scale = (rw_p / max_est_multi_w) if (max_est_multi_w > 1e-6) else 1.0
                        grid_scaled_tot = max_est_multi_w * multi_w_scale
                        for idx_ln, (ln_str, (sw_parts, seg_widths, tot_row_w)) in enumerate(
                            zip(lines_split, row_split_cache)
                        ):
                            if not ln_str:
                                continue
                            if is_vert_rot_sh:
                                x_ln = rl_p + ((idx_ln + 0.5) / max(1, n_lns)) * rw_p
                                if linked_graphs:
                                    # Origin LayoutPage EMF metafile replay shifts 90-deg rotated `tr.Label`
                                    # rightward by +1*line_height (+rw_p); compensate to preserve 1:1 parity!
                                    x_ln = max(0.5, min(99.5, x_ln + (-rw_p if rot_norm_sh == 90 else rw_p)))
                                yb_ln = 100.0 - (rt_p + 0.5 * rh_p)
                                shield_primitives.append((x_ln, yb_ln, ln_str, phys_fs, col_i, rot_deg, 0, face_dw, bold_i))
                                continue

                            if n_lns == 1 and v_al == 1 and not is_leg_obj:
                                # Origin `tr.Label` (`PosScatter=0`) renders single-line `v_al=1` axis titles
                                # ~0.28*rh higher than native `GROBJ_TN_TEXT`; align vertically 1:1.
                                y_ln_top = rt_p + 0.78 * rh_p
                            else:
                                y_ln_top = rt_p + ((idx_ln + 0.5) / max(1, n_lns)) * rh_p
                            yb_ln = 100.0 - y_ln_top
                            if len(sw_parts) >= 2:
                                scaled_segs = [sw_w_i * multi_w_scale for sw_w_i in seg_widths]
                                scaled_tot = grid_scaled_tot if is_grid_aligned_multi else sum(scaled_segs)
                                if h_al == 1:
                                    cur_xp = rl_p + 0.5 * (rw_p - scaled_tot)
                                elif h_al == 2:
                                    cur_xp = rl_p + rw_p - scaled_tot
                                else:
                                    cur_xp = rl_p
                                cur_xp = max(0.6, min(max(0.6, 99.4 - scaled_tot), cur_xp))
                                for sp_s, sw_seg_w in zip(sw_parts, scaled_segs):
                                    _m_sp = re.match(r"^(\\l\(\d+(?:\.\d+)?\))\s+(.+)$", sp_s) if (linked_graphs and is_leg_obj) else None
                                    if _m_sp and leg_m_box is not None:
                                        _sw_w_h = leg_m_box["sw_w"]
                                        _gap_h = leg_m_box["txt_gap"]
                                        _em_h = ls.estimate_origin_rich_text_em(_m_sp.group(2)) * (1.08 if bold_i else 1.0)
                                        _tw_h = (_em_h + 0.15) * phys_fs * unit_to_pct_w
                                        shield_primitives.append((cur_xp + 0.5 * _sw_w_h, yb_ln - 0.74 * row_step_pct, _m_sp.group(1), phys_fs, col_i, rot_deg, 0, face_dw, bold_i))
                                        shield_primitives.append((cur_xp + _sw_w_h + _gap_h + 0.5 * _tw_h, yb_ln, _m_sp.group(2), phys_fs, col_i, rot_deg, 0, face_dw, bold_i))
                                    else:
                                        sw_x_adj = (
                                            0.38 * leg_m_box["sw_w"]
                                            if (is_leg_obj and leg_m_box is not None and sp_s.startswith("\\l("))
                                            else 0.0
                                        )
                                        shield_primitives.append((cur_xp + sw_x_adj, yb_ln, sp_s, phys_fs, col_i, rot_deg, 2, face_dw, bold_i))
                                    cur_xp += sw_seg_w
                            else:
                                if h_al == 1:
                                    x_ln_use, psc_ln_use = rl_p + 0.5 * rw_p, 0
                                elif h_al == 2:
                                    x_ln_use, psc_ln_use = rl_p + rw_p, 1
                                else:
                                    x_ln_use, psc_ln_use = rl_p, 2
                                _m_ln = re.match(r"^(\\l\(\d+(?:\.\d+)?\))\s+(.+)$", ln_str) if (linked_graphs and is_leg_obj) else None
                                if _m_ln and leg_m_box is not None:
                                    _sw_w_v = leg_m_box["sw_w"]
                                    _gap_v = leg_m_box["txt_gap"]
                                    _em_v = ls.estimate_origin_rich_text_em(_m_ln.group(2)) * (1.08 if bold_i else 1.0)
                                    _tw_v = (_em_v + 0.15) * phys_fs * unit_to_pct_w
                                    _tot_v = _sw_w_v + _gap_v + _tw_v
                                    _rx0_v = (
                                        x_ln_use - 0.5 * _tot_v
                                        if psc_ln_use == 0
                                        else (x_ln_use - _tot_v if psc_ln_use == 1 else x_ln_use)
                                    )
                                    _rx0_v = max(0.6, min(max(0.6, 99.4 - _tot_v), _rx0_v))
                                    shield_primitives.append((_rx0_v + 0.5 * _sw_w_v, yb_ln - 0.74 * row_step_pct, _m_ln.group(1), phys_fs, col_i, rot_deg, 0, face_dw, bold_i))
                                    shield_primitives.append((_rx0_v + _sw_w_v + _gap_v + 0.5 * _tw_v, yb_ln, _m_ln.group(2), phys_fs, col_i, rot_deg, 0, face_dw, bold_i))
                                else:
                                    shield_primitives.append((x_ln_use, yb_ln, ln_str, phys_fs, col_i, rot_deg, psc_ln_use, face_dw, bold_i))
                        to_hide_on_graph.append((lay_num, gnm, go))
                        continue

                    # Legacy fallback when LabTalk bounding boxes are unavailable (e.g. unit-test mocks).
                    # In `sciorigin_grobj_page_pct`, `Legend` returns `PosX` when `Dimension.Units == UNITS_PAGE (1)`
                    # (which is center when `h_al == 1`, right when `h_al == 2`, left when `h_al == 0`), and `Left` when `dim_u != 1`.
                    leg_xp_is_left = bool(is_leg_obj and orig_att != 0 and (h_al == 0 or (dim_u is not None and dim_u != 1)))
                    if is_leg_obj and leg_m_box is not None:
                        eff_psc_pre = 2 if leg_xp_is_left else pos_sc
                        max_single_w = 0.0
                        for ln_pre in lines_split:
                            if not ln_pre:
                                continue
                            sw_pre = [
                                sp.strip()
                                for sp in re.split(r"(?=\\l\(\d+(?:\.\d+)?\))", ln_pre)
                                if sp.strip()
                            ]
                            if len(sw_pre) >= 2:
                                continue
                            ln_vis_pre = re.sub(r"\\l\(\d+(?:\.\d+)?\)\s*", "", ln_pre)
                            em_pre = ls.estimate_origin_rich_text_em(ln_vis_pre) * (1.08 if bold_i else 1.0)
                            sw_add_pre = (leg_m_box["sw_w"] + leg_m_box["txt_gap"]) if "\\l(" in ln_pre else 0.0
                            max_single_w = max(
                                max_single_w,
                                sw_add_pre + (em_pre + 0.35) * phys_fs * unit_to_pct_w,
                            )
                        if max_single_w > 0.0:
                            r_guard = (98.8 - pad_x_b) if is_framed_legend else 98.8
                            l_guard = (1.2 + pad_x_b) if is_framed_legend else 1.2
                            if eff_psc_pre == 2:
                                if xp_pct + max_single_w > r_guard:
                                    xp_pct = max(l_guard, r_guard - max_single_w)
                                elif xp_pct < l_guard:
                                    xp_pct = l_guard
                            elif eff_psc_pre == 0:
                                if xp_pct + 0.5 * max_single_w > r_guard:
                                    xp_pct = max(l_guard + 0.5 * max_single_w, r_guard - 0.5 * max_single_w)
                                elif xp_pct - 0.5 * max_single_w < l_guard:
                                    xp_pct = l_guard + 0.5 * max_single_w
                            elif eff_psc_pre == 1 and xp_pct > r_guard:
                                xp_pct = r_guard

                    for idx_ln, ln_str in enumerate(lines_split):
                        if not ln_str:
                            continue
                        if v_al == 0:
                            top_off_mult = 0.50 if is_leg_obj else 0.45
                            y_ln_top = y_top_pct + (idx_ln + top_off_mult) * row_step_pct
                        elif v_al == 2:
                            y_ln_top = y_top_pct - (n_lns - 1 - idx_ln + 0.45) * row_step_pct
                        else:
                            y_ln_top = y_top_pct + (idx_ln - 0.5 * (n_lns - 1)) * row_step_pct
                        yb_ln = 100.0 - y_ln_top
                        leg_min_top = min(leg_min_top, y_ln_top)
                        leg_max_top = max(leg_max_top, y_ln_top)

                        # Split multi-swatch horizontal legend rows into individual `\l(lay.p)` items for crisp spacing
                        sw_parts, seg_widths, tot_row_w = ls.split_horizontal_legend_swatch_segments(
                            ln_str,
                            phys_fs_pt=phys_fs,
                            w_pct=box_w_p,
                            unit_to_pct_w=unit_to_pct_w,
                            inter_gap_pct=2.7,
                        )
                        if len(sw_parts) >= 2:
                            if leg_xp_is_left:
                                cur_xp = xp_pct
                            else:
                                cur_xp = (
                                    xp_pct - 0.5 * tot_row_w
                                    if h_al == 1
                                    else (xp_pct - tot_row_w if h_al == 2 else xp_pct)
                                )
                            cur_xp = max(1.2, min(98.8 - tot_row_w, cur_xp))
                            leg_min_x = min(leg_min_x, cur_xp)
                            leg_max_x = max(leg_max_x, cur_xp + tot_row_w)
                            for sp_s, sw_seg_w in zip(sw_parts, seg_widths):
                                _m_sp = re.match(r"^(\\l\(\d+(?:\.\d+)?\))\s+(.+)$", sp_s) if (linked_graphs and is_leg_obj) else None
                                if _m_sp and leg_m_box is not None:
                                    _sw_w_h = leg_m_box["sw_w"]
                                    _gap_h = leg_m_box["txt_gap"]
                                    _em_h = ls.estimate_origin_rich_text_em(_m_sp.group(2)) * (1.08 if bold_i else 1.0)
                                    _tw_h = (_em_h + 0.15) * phys_fs * unit_to_pct_w
                                    shield_primitives.append((cur_xp + 0.5 * _sw_w_h, yb_ln - 0.74 * row_step_pct, _m_sp.group(1), phys_fs, col_i, rot_deg, 0, face_dw, bold_i))
                                    shield_primitives.append((cur_xp + _sw_w_h + _gap_h + 0.5 * _tw_h, yb_ln, _m_sp.group(2), phys_fs, col_i, rot_deg, 0, face_dw, bold_i))
                                else:
                                    shield_primitives.append((cur_xp, yb_ln, sp_s, phys_fs, col_i, rot_deg, 2, face_dw, bold_i))
                                cur_xp += sw_seg_w
                        else:
                            eff_psc = 2 if leg_xp_is_left else pos_sc
                            _m_ln = re.match(r"^(\\l\(\d+(?:\.\d+)?\))\s+(.+)$", ln_str) if (linked_graphs and is_leg_obj) else None
                            if _m_ln and leg_m_box is not None:
                                _sw_w_v = leg_m_box["sw_w"]
                                _gap_v = leg_m_box["txt_gap"]
                                _em_v = ls.estimate_origin_rich_text_em(_m_ln.group(2)) * (1.08 if bold_i else 1.0)
                                _tw_v = (_em_v + 0.15) * phys_fs * unit_to_pct_w
                                _tot_v = _sw_w_v + _gap_v + _tw_v
                                _rx0_v = (
                                    xp_pct - 0.5 * _tot_v
                                    if eff_psc == 0
                                    else (xp_pct - _tot_v if eff_psc == 1 else xp_pct)
                                )
                                _rx0_v = max(1.2, min(98.8 - _tot_v, _rx0_v))
                                shield_primitives.append((_rx0_v + 0.5 * _sw_w_v, yb_ln - 0.74 * row_step_pct, _m_ln.group(1), phys_fs, col_i, rot_deg, 0, face_dw, bold_i))
                                shield_primitives.append((_rx0_v + _sw_w_v + _gap_v + 0.5 * _tw_v, yb_ln, _m_ln.group(2), phys_fs, col_i, rot_deg, 0, face_dw, bold_i))
                            else:
                                xp_emit = xp_pct
                                rot_norm_leg = int(rot_deg) % 360
                                if linked_graphs and rot_norm_leg in (90, 270):
                                    est_lh_pct = max(2.0, (1.45 * phys_fs / 72.0) / max(pw_in, 1.0) * 100.0)
                                    xp_emit = max(
                                        0.5,
                                        min(99.5, xp_pct + (-est_lh_pct if rot_norm_leg == 90 else est_lh_pct)),
                                    )
                                shield_primitives.append((xp_emit, yb_ln, ln_str, phys_fs, col_i, rot_deg, eff_psc, face_dw, bold_i))
                            if is_framed_legend and leg_m_box is not None:
                                ln_vis_s = re.sub(r"\\l\(\d+(?:\.\d+)?\)\s*", "", ln_str)
                                em_est = ls.estimate_origin_rich_text_em(ln_vis_s) * (1.08 if bold_i else 1.0)
                                sw_add = (leg_m_box["sw_w"] + leg_m_box["txt_gap"]) if "\\l(" in ln_str else 0.0
                                row_w_est = sw_add + (em_est + 0.35) * phys_fs * unit_to_pct_w
                                rx0 = xp_pct - 0.5 * row_w_est if eff_psc == 0 else (xp_pct - row_w_est if eff_psc == 1 else xp_pct)
                                leg_min_x = min(leg_min_x, rx0)
                                leg_max_x = max(leg_max_x, rx0 + row_w_est)

                    if is_framed_legend and leg_max_x > leg_min_x and leg_max_top >= leg_min_top:
                        pad_y_b = max(1.1, 0.52 * row_step_pct)
                        bx_l = max(0.5, leg_min_x - pad_x_b)
                        bx_r = min(99.5, leg_max_x + pad_x_b)
                        by_top = 100.0 - max(0.5, leg_min_top - pad_y_b)
                        by_bot = 100.0 - min(99.5, leg_max_top + pad_y_b)
                        shield_frame_boxes.append((bx_l, by_bot, bx_r, by_top, col_i))

                    to_hide_on_graph.append((lay_num, gnm, go))

            if not shield_primitives:
                continue

            wb_tmp = op.new_book("w", lname="__SciOrigin_TmpShield")
            created_tmp_books.append(wb_tmp)
            wks_tmp = wb_tmp[0]
            wks_tmp.name = "TmpSh"
            wks_tmp.cols = 2 * (len(shield_primitives) + len(shield_frame_boxes))

            op.lt_exec(f'win -a "{g_item.name}";')
            gl_tmp = g_item.add_layer(0)
            tmp_lay_num = int(g_item.obj.Layers.Count)
            created_tmp_layers.append((pe_fld, g_item, gl_tmp, orig_layer_cnt))
            activate_layer(op, g_item, tmp_lay_num)
            try:
                tr_ltmp = gl_tmp.obj.Theme
                if tr_ltmp.Misc is not None and tr_ltmp.Misc.Legend is not None:
                    tr_ltmp.Misc.Legend.SetIntValue(0, "AutoUpdateLegend")
                    tr_ltmp.Misc.Legend.SetIntValue(0, "Type")
                gl_tmp.obj.Theme = tr_ltmp
            except Exception:
                pass

            # Draw any shielded framed-legend border rectangles first (behind text labels)
            n_prim_plots = len(shield_primitives)
            for idx_b, (bx_l, by_bot, bx_r, by_top, b_col_i) in enumerate(shield_frame_boxes):
                cb0 = 2 * (n_prim_plots + idx_b)
                wks_tmp.from_list(cb0, [bx_l, bx_r, bx_r, bx_l, bx_l], axis="X")
                wks_tmp.from_list(cb0 + 1, [by_bot, by_bot, by_top, by_top, by_bot], axis="Y")
                p_bx = gl_tmp.add_plot(wks_tmp, coly=cb0 + 1, colx=cb0, type="l")
                b_pn = int(gl_tmp.obj.DataPlots.Count)
                gl_tmp.lt_exec(f"range __so_rbx = !{b_pn}; set __so_rbx -c {int(b_col_i)} -w 500 -d 0;")

            for idx_p, (xp_p, yb_p, r_str_p, fs_p, col_p, rot_p, psc_p, fdw_p, bld_p) in enumerate(shield_primitives):
                c0 = 2 * idx_p
                wks_tmp.from_list(c0, [float(xp_p)], axis="X")
                wks_tmp.from_list(c0 + 1, [float(yb_p)], lname=r_str_p, axis="Y")
                p_tx = gl_tmp.add_plot(wks_tmp, coly=c0 + 1, colx=c0, type="s")
                p_tx.symbol_size = 0
                tr = p_tx.obj.Theme
                tr.Label.SetIntValue(1, "Enable")
                tr.Label.SetIntValue(4, "Form")
                p_tx.obj.Theme = tr
                tr = p_tx.obj.Theme
                lb = tr.Label
                lb.SetIntValue(1, "Enable")
                lb.SetIntValue(4, "Form")
                lb.SetStrValue("%(?,@LL)", "FormatString")
                lb.SetIntValue(int(fdw_p), "Face")
                lb.SetDoubleValue(float(fs_p), "Size")
                lb.SetIntValue(int(bld_p), "Bold")
                lb.SetIntValue(int(col_p), "Color")
                lb.SetIntValue(int(rot_p), "Rotate")
                lb.SetIntValue(int(psc_p), "PosScatter")
                lb.SetIntValue(0, "FrameType")
                lb.SetIntValue(0, "WhiteOut")
                p_tx.obj.Theme = tr

            activate_layer(op, g_item, tmp_lay_num)
            gl_tmp.lt_exec(
                "layer.unit=1; layer.left=0; layer.top=0; layer.width=100; layer.height=100; "
                "layer.x.showAxes=0; layer.y.showAxes=0; layer.x.showLabels=0; layer.y.showLabels=0; "
                "layer.x.ticks=0; layer.y.ticks=0; layer.x2.ticks=0; layer.y2.ticks=0; "
                "layer.x.grid.show=0; layer.y.grid.show=0; layer.clip=0; "
                "XB.show=0; YL.show=0; YR.show=0; XT.show=0; label -r Legend;"
            )
            gl_tmp.set_xlim(0.0, 100.0)
            gl_tmp.set_ylim(0.0, 100.0)
            for go_t in list(gl_tmp.obj.GraphObjects):
                if getattr(go_t, "Name", "").lower() == "legend":
                    try:
                        go_t.Destroy()
                    except Exception:
                        pass

            for lay_h, gnm_h, go_h in to_hide_on_graph:
                activate_layer(op, g_item, lay_h)
                g_item[lay_h - 1].lt_exec(f"{gnm_h}.show=0;")
                hidden_grobjs.append((pe_fld, g_item, lay_h, gnm_h, go_h))

            activate_layer(op, g_item, 1)

        try:
            oc.set_lt_str_safe(op, "__so_sh_cd$", prev_pe)
            op.lt_exec('pe_cd "%(__so_sh_cd$)"; del -vs __so_sh_cd$;')
        except Exception:
            pass

        yield
    finally:
        restore_errors: List[str] = []
        for pe_fld, g_item, gl_tmp, orig_cnt in reversed(created_tmp_layers):
            try:
                oc.set_lt_str_safe(op, "__so_sh_cd$", pe_fld)
                op.lt_exec('pe_cd "%(__so_sh_cd$)";')
                gl_tmp.destroy()
            except Exception as exc_l:
                restore_errors.append(f"Failed to destroy temp shield layer on '{g_item.name}': {exc_l}")
            try:
                if int(g_item.obj.Layers.Count) > orig_cnt:
                    try:
                        op.lt_exec(f'win -a "{g_item.name}"; layer -d {int(g_item.obj.Layers.Count)};')
                    except Exception:
                        pass
                if int(g_item.obj.Layers.Count) != orig_cnt:
                    restore_errors.append(
                        f"Layer count mismatch after shield cleanup on '{g_item.name}': "
                        f"expected {orig_cnt}, got {int(g_item.obj.Layers.Count)}."
                    )
            except Exception as exc_c:
                restore_errors.append(f"Failed to verify layer count on '{g_item.name}': {exc_c}")

        for wb_tmp in reversed(created_tmp_books):
            try:
                wb_tmp.destroy()
            except Exception as exc_b:
                restore_errors.append(f"Failed to destroy temp shield workbook: {exc_b}")

        for pe_fld, g_item, lay_h, gnm_h, go_h in hidden_grobjs:
            try:
                oc.set_lt_str_safe(op, "__so_sh_cd$", pe_fld)
                op.lt_exec('pe_cd "%(__so_sh_cd$)";')
                activate_layer(op, g_item, lay_h)
                g_item[lay_h - 1].lt_exec(f"{gnm_h}.show=1;")
                if go_h is not None:
                    try:
                        if int(go_h.Theme.GetIntValue("Show")) == 0:
                            tr_r = go_h.Theme
                            tr_r.SetIntValue(1, "Show")
                            go_h.Theme = tr_r
                    except Exception:
                        pass
            except Exception as exc_g:
                restore_errors.append(f"Failed to restore native '{gnm_h}' on '{g_item.name}' L{lay_h}: {exc_g}")

        try:
            oc.set_lt_str_safe(op, "__so_sh_cd$", prev_pe)
            op.lt_exec('pe_cd "%(__so_sh_cd$)"; del -vs __so_sh_cd$;')
        except Exception:
            pass

        if restore_errors:
            raise RuntimeError("ERR_EXPORT_RESTORE_FAILED: " + "; ".join(restore_errors))


def _save_qa_preview_jpeg_locksafe(
    src_raster: Path,
    out_p: Path,
    stem: str,
    *,
    graph_name: str,
    margin_mode: int,
    quality: int = 80,
) -> str:
    """Read `src_raster` via `io.BytesIO` (Windows handle-lock safe) and emit `<=960 px` QA preview JPEG + receipt."""
    from PIL import Image

    qa_dir = out_p / "_qa_previews"
    qa_dir.mkdir(parents=True, exist_ok=True)
    qa_path = (qa_dir / f"{stem}_preview.jpg").resolve()
    with Image.open(io.BytesIO(src_raster.read_bytes())) as im:
        im_rgb = im.convert("RGB")
        im_rgb.thumbnail((960, 960), Image.Resampling.LANCZOS)
        im_rgb.save(qa_path, format="JPEG", quality=int(quality), optimize=True)
    resolved_qa = str(qa_path)
    oc.record_export_receipt(
        {
            "graph_name": str(graph_name or ""),
            "format": "qa_preview_jpg",
            "path": resolved_qa,
            "requested": True,
            "backend": "preview",
            "requested_margin": int(margin_mode),
            "effective_margin": None,
            "requested_width_in": None,
            "requested_dpi": None,
        }
    )
    return resolved_qa


def draft_export_options(export_spec: Dict[str, Any]) -> Dict[str, Any]:
    """Keep page geometry/crop, but never save a project or publication files in QA passes."""
    return ot.resolve_export_spec({
        "formats": ["png"], "dpi": 120, "make_qa_preview": False, "build_opju": False,
        "crop": export_spec["crop"], "target_width_mm": export_spec.get("target_width_mm"),
    })


def export_origin_publication_figures(
    op: Any,
    gp: Any,
    out_dir: str | Path,
    stem: str,
    width_in: Optional[float] = None,
    make_qa_preview: Optional[bool] = None,
    export_pdf: Optional[bool] = None,
    *,
    tif_dpi: Optional[int] = None,
    margin_mode: Optional[int] = None,
    trim_pad_px: Optional[int] = None,
    export_tif: Optional[bool] = None,
    tif_compression: Optional[str] = None,
    export_png: Optional[bool] = None,
    export_spec: Optional[Dict[str, Any]] = None,
    prepare_page: str = "generated",
    activate_cmd: Optional[str] = None,
    qa_jpeg_quality: int = 80,
    linked_graphs: Optional[Sequence[Tuple[str, str]]] = None,
    skip_text_shield: bool = False,
) -> Dict[str, str]:
    """
    Canonical publication figure exporter across procedural domain builders, declarative `FigureSpec`
    renderers, `.otpu`/`.oth` templates, `update_existing`, and `compose_figure` `LayoutPage`s:
    - Exports 300/600 DPI lossless LZW RGB `.tif` (`tr.Margin:=3` Tight-in-Page by default),
      optional `.png`, optional vector `.pdf`, and `<=960 px` `_qa_previews/*_preview.jpg`
      (including PDF-only temp-PNG -> JPEG QA preview fallback).
    - `prepare_page="generated"` (default): inch guard, `flush_page_overlays`,
      `_strip_hidden_offcanvas_axis_titles`, and `_PAGE_TARGET_INCHES` re-assertion.
    - `prepare_page="preserve"`: non-destructive export for user `.otpu`/`.oth`/`.opju` and `LayoutPage`.
    """
    prep_mode = str(prepare_page or "generated").strip().lower()
    if prep_mode not in ("generated", "preserve"):
        raise ValueError(f"Unsupported prepare_page={prepare_page!r}; expected 'generated' or 'preserve'.")

    es = (
        export_spec
        if isinstance(export_spec, dict)
        else (_ACTIVE_EXPORT_SPEC if (isinstance(_ACTIVE_EXPORT_SPEC, dict) and prep_mode == "generated") else {})
    )
    eff_width_in = float(width_in) if width_in is not None else float(es.get("target_width_in") or 0.0)
    eff_make_qa_preview = bool(make_qa_preview) if make_qa_preview is not None else bool(es.get("make_qa_preview", True))
    eff_tif_dpi = int(tif_dpi) if tif_dpi is not None else int(es.get("dpi") or 300)
    eff_margin_mode = int(margin_mode) if margin_mode is not None else int(es.get("margin_mode", 3))
    raw_es_trim = es.get("trim_pad_px")
    eff_trim_pad_px = int(trim_pad_px) if trim_pad_px is not None else (int(raw_es_trim) if raw_es_trim is not None else None)
    eff_export_tif = bool(export_tif) if export_tif is not None else bool(es.get("export_tif", True))
    eff_tif_compression = str(tif_compression) if tif_compression is not None else str(es.get("compression", "lzw"))
    eff_export_png = bool(export_png) if export_png is not None else bool(es.get("export_png", False))
    eff_export_pdf = bool(export_pdf) if export_pdf is not None else bool(es.get("export_pdf", False))

    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    gp_name = str(getattr(gp, "name", "") or "")
    win_cmd = activate_cmd if activate_cmd is not None else f'win -a "{gp_name}";'

    tgt_wh = _PAGE_TARGET_INCHES.get(gp_name)
    if prep_mode == "generated":
        if getattr(gp.obj, "Units", 0) != 0:
            w_cur = float(getattr(gp.obj, "Width", 8.0))
            h_cur = float(getattr(gp.obj, "Height", 6.0))
            gp.obj.Units = 0
            if w_cur > 30.0 or w_cur < 1.5:
                gp.obj.Width = 8.0
                gp.obj.Height = 6.0
            else:
                gp.obj.Width = w_cur
                gp.obj.Height = h_cur

        flush_page_overlays(op, gp)
        _strip_hidden_offcanvas_axis_titles(gp)

        if tgt_wh is not None:
            oc.safe_set_page_inches(gp, float(tgt_wh[0]), float(tgt_wh[1]))
            if eff_width_in <= 0.0 and eff_margin_mode == 2 and float(tgt_wh[0]) < 10.0:
                eff_width_in = float(tgt_wh[0])

    op.lt_exec(win_cmd)
    caps_cur = oc.get_session_capabilities()
    res: Dict[str, str] = {}
    need_any_export = bool(eff_export_tif or eff_export_png or eff_export_pdf)
    if not need_any_export:
        return res

    shield_cm = (
        _shield_native_grobj_texts_for_com_export(
            op,
            gp,
            linked_graphs=linked_graphs,
            preserve_user_objects=(prep_mode == "preserve" and not linked_graphs),
        )
        if (not skip_text_shield and _needs_com_text_shield(caps_cur))
        else nullcontext()
    )
    with shield_cm:
        if prep_mode == "generated" and tgt_wh is not None:
            oc.safe_set_page_inches(gp, float(tgt_wh[0]), float(tgt_wh[1]))
        op.lt_exec(win_cmd)
        if eff_export_tif or eff_export_png:
            res = oc.safe_expgraph_tif_and_png(
                op,
                gp,
                out_p,
                stem,
                width_in=eff_width_in,
                tif_dpi=eff_tif_dpi,
                margin_mode=eff_margin_mode,
                export_tif=eff_export_tif,
                tif_compression=eff_tif_compression,
                export_png=eff_export_png,
                caps=caps_cur,
                trim_pad_px=eff_trim_pad_px,
            )
        if eff_export_pdf:
            if prep_mode == "generated" and tgt_wh is not None:
                oc.safe_set_page_inches(gp, float(tgt_wh[0]), float(tgt_wh[1]))
            op.lt_exec(win_cmd)
            res["pdf"] = oc.safe_expgraph_pdf(
                op,
                gp,
                out_p,
                stem,
                width_in=eff_width_in,
                margin_mode=eff_margin_mode,
                caps=caps_cur,
                trim_pad_px=eff_trim_pad_px,
            )

        qa_src_raw = res.get("png") or res.get("tif")
        if eff_make_qa_preview:
            if qa_src_raw:
                res["qa_preview_jpg"] = _save_qa_preview_jpeg_locksafe(
                    Path(qa_src_raw),
                    out_p,
                    stem,
                    graph_name=gp_name,
                    margin_mode=eff_margin_mode,
                    quality=qa_jpeg_quality,
                )
            elif "pdf" in res:
                with tempfile.TemporaryDirectory(prefix="sciorigin_pdfqa_") as qa_tmp_str:
                    op.lt_exec(win_cmd)
                    tmp_png_res = oc.safe_expgraph_tif_and_png(
                        op,
                        gp,
                        Path(qa_tmp_str),
                        stem,
                        width_in=eff_width_in,
                        tif_dpi=min(int(eff_tif_dpi), 300),
                        margin_mode=eff_margin_mode,
                        export_tif=False,
                        export_png=True,
                        caps=caps_cur,
                        record_receipt=False,
                        trim_pad_px=eff_trim_pad_px,
                    )
                    tmp_png_raw = tmp_png_res.get("png")
                    if tmp_png_raw and Path(tmp_png_raw).exists():
                        res["qa_preview_jpg"] = _save_qa_preview_jpeg_locksafe(
                            Path(tmp_png_raw),
                            out_p,
                            stem,
                            graph_name=gp_name,
                            margin_mode=eff_margin_mode,
                            quality=qa_jpeg_quality,
                        )

    return res


def _style_origin_layer_boxed(
    gl: Any,
    x_title: str,
    y_title: str,
    log_x: bool = False,
    log_y: bool = False,
    hide_y_labels: bool = False,
    minimal_ticks: bool = True,
    box_thickness: Optional[float] = None,
    x_tick_mode: str = "auto",
    tick_label_pt: Optional[float] = None,
    axis_title_pt: Optional[float] = None,
    layer_rect_pct: Optional[Tuple[float, float, float, float]] = None,
    layer_rect_in: Optional[Tuple[float, float, float, float]] = None,
    remove_legend: bool = True,
    op: Optional[Any] = None,
    gp: Optional[Any] = None,
    layer_num_1based: int = 1,
) -> None:
    spec = get_active_spec()
    if op is not None and gp is not None:
        activate_layer(op, gp, layer_num_1based)

    tgt_wh = (
        _PAGE_TARGET_INCHES.get(gp.name, (float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"])))
        if gp is not None
        else (float(spec["page_rect_w_in"]), float(spec["page_rect_h_in"]))
    )
    pw_in, ph_in = tgt_wh

    if layer_rect_in is not None:
        li, ti, wi, hi = layer_rect_in
        gl.lt_exec(f"layer.unit=2; layer.left={li}; layer.top={ti}; layer.width={wi}; layer.height={hi};")
        lw_in, lh_in = float(wi), float(hi)
    elif layer_rect_pct is not None:
        l_p, t_p, w_p, h_p = layer_rect_pct
        gl.lt_exec(f"layer.unit=1; layer.left={l_p}; layer.top={t_p}; layer.width={w_p}; layer.height={h_p};")
        lw_in, lh_in = pw_in * (float(w_p) / 100.0), ph_in * (float(h_p) / 100.0)
    else:
        li, ti, wi, hi = (
            float(spec["box_rect_left_in"]),
            float(spec["box_rect_top_in"]),
            float(spec["box_rect_w_in"]),
            float(spec["box_rect_h_in"]),
        )
        gl.lt_exec(f"layer.unit=2; layer.left={li}; layer.top={ti}; layer.width={wi}; layer.height={hi};")
        lw_in, lh_in = wi, hi

    if box_thickness is None or abs(float(box_thickness) - 3.0) < 0.05:
        bt = float(spec["box_lw_pt"])
    else:
        bt = float(box_thickness)
    tk_pt_req = float(spec["tick_label_pt"] if tick_label_pt is None else tick_label_pt)
    ax_pt_req = float(spec["axis_title_pt"] if axis_title_pt is None else axis_title_pt)
    comp_tick_pt = ot.compensate_origin_layer_pt(tk_pt_req, lw_in, lh_in, pw_in, ph_in)
    ink_int = _active_ink_int()
    f_id = get_font_id(op) if op is not None else 0
    font_clause = f"layer.x.label.font={f_id}; layer.y.label.font={f_id}; " if f_id > 0 else ""
    bold_i = int(spec["bold_int"])

    axis_frame = str(spec.get("axis_frame", "box")).strip().lower()
    is_open_l = axis_frame in ("open_l", "l_frame", "open")
    x_show_axes = 1 if is_open_l else 3
    y_show_axes = 1 if is_open_l else 3
    mirror_ticks = bool(spec.get("mirror_ticks", False))
    minor_log = max(0, int(spec.get("minor_ticks_log", 8)))

    gl.lt_exec(
        f"layer.x.grid.show=0; layer.y.grid.show=0; "
        f"layer.x.showAxes={x_show_axes}; layer.y.showAxes={y_show_axes}; "
        f"layer.x.thickness={bt}; layer.y.thickness={bt}; "
        f"layer.x2.thickness={bt}; layer.y2.thickness={bt}; "
        f"layer.x.color={ink_int}; layer.y.color={ink_int}; "
        f"layer.x2.color={ink_int}; layer.y2.color={ink_int}; "
        f"{font_clause}"
        f"layer.x.label.color={ink_int}; layer.y.label.color={ink_int}; "
        f"layer.x.label.pt={comp_tick_pt}; layer.y.label.pt={comp_tick_pt}; "
        f"layer.x.label.bold={bold_i}; layer.y.label.bold={bold_i};"
    )

    if log_x:
        gl.lt_exec(f"layer.x.type=2; layer.x.minorTicks={minor_log}; layer.x.label.numFormat=2;")
    if log_y:
        gl.lt_exec(f"layer.y.type=2; layer.y.minorTicks={minor_log}; layer.y.label.numFormat=2;")

    mode = x_tick_mode if x_tick_mode != "auto" else ("minimal" if minimal_ticks else "full")
    tk_dir = spec.get("tick_direction", "in")
    tk_with_min = ot.resolve_origin_tick_bitmask(tk_dir, show_minor=True)
    tk_maj_only = ot.resolve_origin_tick_bitmask(tk_dir, show_minor=False)
    if mode in ("minimal", "continuous_minor1"):
        x_tick_code = tk_with_min if log_x else tk_maj_only
    elif mode == "none":
        x_tick_code = 0
    else:
        x_tick_code = tk_with_min

    if hide_y_labels:
        y_tick_code = 0
        y_show_lbl = 0
    elif mode != "full":
        y_tick_code = tk_with_min if log_y else tk_maj_only
        y_show_lbl = 1
    else:
        y_tick_code = tk_with_min
        y_show_lbl = 1

    x2_tick_code = x_tick_code if (mirror_ticks and x_show_axes == 3) else 0
    y2_tick_code = y_tick_code if (mirror_ticks and y_show_axes == 3 and y_tick_code > 0) else 0

    gl.lt_exec(
        f"layer.x.ticks={x_tick_code}; layer.x2.ticks={x2_tick_code}; "
        f"layer.y.ticks={y_tick_code}; layer.y2.ticks={y2_tick_code}; "
        f"layer.y.showLabels={y_show_lbl};"
    )

    style_origin_native_axis_title(
        gl, "XB", x_title, fontsize=ax_pt_req, color_int=ink_int, op=op, gp=gp, layer_num_1based=layer_num_1based
    )
    style_origin_native_axis_title(
        gl, "YL", y_title, fontsize=ax_pt_req, color_int=ink_int, op=op, gp=gp, layer_num_1based=layer_num_1based
    )
    sanitize_layer_frames_and_grids(
        gl, remove_default_legend=True, op=op, gp=gp, layer_num_1based=layer_num_1based
    )
    if not remove_legend:
        gl.lt_exec("label -r Legend;")


# ---------------------------------------------------------------------------
# Re-exported Procedural Domain Characterization `.opju` Builders
# (Canonical implementation in `origin_domain_builders.py`; bound here via
# attribute assignment so 0 duplicate `def`s exist and `ob.<fn>` contracts hold.)
# ---------------------------------------------------------------------------

import origin_domain_builders as _odb

_odb.bind_builder_namespace(sys.modules[__name__])

_populate_deconv_layer = _odb._populate_deconv_layer
_create_deconv_sheet = _odb._create_deconv_sheet
_populate_deconv_book_and_graph = _odb._populate_deconv_book_and_graph
build_deconv_opju = _odb.build_deconv_opju
build_deconv_grid_opju = _odb.build_deconv_grid_opju
build_batch_deconv_opju = _odb.build_batch_deconv_opju
build_waterfall_opju = _odb.build_waterfall_opju
build_nyquist_opju = _odb.build_nyquist_opju
build_bet_opju = _odb.build_bet_opju
build_particle_size_opju = _odb.build_particle_size_opju
build_epr_opju = _odb.build_epr_opju
build_conductivity_opju = _odb.build_conductivity_opju
build_xy_trend_opju = _odb.build_xy_trend_opju
build_raw_preview_opju = _odb.build_raw_preview_opju
build_composite_opju = _odb.build_composite_opju


# ---------------------------------------------------------------------------
# Re-exported Project Lifecycle, Template, Writeback & Compose Staging APIs
# (Canonical implementation in origin_project_io.py; kept on origin_builder
# for caller compatibility and mock.patch.object(ob, ...) test seams.)
# ---------------------------------------------------------------------------

extract_strict_column_values = pio.extract_strict_column_values
_extract_strict_column_values = pio.extract_strict_column_values
_is_missing_cell = pio._is_missing_cell
_prepare_origin_column_values = pio._prepare_origin_column_values
populate_template_workbook = pio.populate_template_workbook
_page_dimensions_inches = pio._page_dimensions_inches
_layer_rect_inches_verified = pio._layer_rect_inches_verified
_layer_rect_inches = pio._layer_rect_inches
snapshot_graph_bindings = pio.snapshot_graph_bindings
open_working_project = pio.open_working_project
path_aliases_any = pio.path_aliases_any
_path_aliases_any = pio.path_aliases_any
save_working_project = pio.save_working_project
snapshot_origin_project = pio.snapshot_origin_project
prepare_working_opju_copy = pio.prepare_working_opju_copy
apply_worksheet_column_updates = pio.apply_worksheet_column_updates
execute_safe_opju_writeback = pio.execute_safe_opju_writeback
list_project_pages_bfs = pio.list_project_pages_bfs
dump_layout_page_state = pio.dump_layout_page_state
deduplicate_and_stage_compose_sources = pio.deduplicate_and_stage_compose_sources
import_staged_opju_into_pe_folder = pio.import_staged_opju_into_pe_folder
inspect_origin_template_or_theme = pio.inspect_origin_template_or_theme
scaffold_render_template_config = pio.scaffold_render_template_config
scaffold_update_existing_config = pio.scaffold_update_existing_config
assert_no_symlink_lineage = pio.assert_no_symlink_lineage
snapshot_dir_file_signatures = pio.snapshot_dir_file_signatures
sync_emitted_deliverable_hashes = pio.sync_emitted_deliverable_hashes
evaluate_delivery_target_guard = pio.evaluate_delivery_target_guard
prepare_staging_batch_dir = pio.prepare_staging_batch_dir
build_1to1_visual_diff_image = pio.build_1to1_visual_diff_image
finalize_staged_batch_run = pio.finalize_staged_batch_run
snapshot_pre_overwrite_backup = pio.snapshot_pre_overwrite_backup
finalize_overwrite_deploy_receipt = pio.finalize_overwrite_deploy_receipt
validate_safe_batch_id = pio.validate_safe_batch_id
deploy_staged_batch = pio.deploy_staged_batch
rollback_deployed_batch = pio.rollback_deployed_batch


def audit_opju_origin(target_path: str | Path, *, skip_origin: bool = False, strict: bool = False) -> Dict[str, Any]:
    """Read-only native health & pre-redraw triage auditor preserving ob.origin_session mock seam."""
    return pio.audit_opju_project_or_dir(
        target_path,
        session_fn=origin_session,
        skip_origin=skip_origin,
        strict=strict,
    )


def build_run_1to1_visual_diff(
    cfg: Dict[str, Any],
    run_payload: Dict[str, Any],
    *,
    exec_out_dir: Path,
    target_out_dir: Path,
    base_dir: Path,
    skip_origin: bool = False,
) -> Optional[Dict[str, Any]]:
    """Build `_qa_previews/<stem>_diff_1to1.jpg` preserving ob.origin_session mock seam for `source_opju` snapshots."""
    return pio.maybe_build_1to1_visual_diff(
        cfg,
        run_payload,
        exec_out_dir=exec_out_dir,
        target_out_dir=target_out_dir,
        base_dir=base_dir,
        skip_origin=skip_origin,
        session_fn=origin_session,
    )


def inspect_opju_origin(source_path: str | Path) -> Dict[str, Any]:
    """Copy-first read-only .opju/.opj project inspector preserving ob.* mock seams."""
    return pio.inspect_opju_project(
        source_path,
        session_fn=origin_session,
        open_fn=open_working_project,
        snapshot_fn=snapshot_origin_project,
        bfs_fn=list_project_pages_bfs,
    )


def inspect_template_origin(
    source_path: str | Path,
    *,
    graph_selector: Optional[str | int] = None,
    skip_origin: bool = False,
    base_dir: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Copy-first read-only .otpu/.otp/.oth/.pal/.opju style & structure inspector preserving ob.origin_session seam."""
    return pio.inspect_origin_template_or_theme(
        source_path,
        session_fn=origin_session,
        graph_selector=graph_selector,
        skip_origin=skip_origin,
        base_dir=base_dir,
    )
