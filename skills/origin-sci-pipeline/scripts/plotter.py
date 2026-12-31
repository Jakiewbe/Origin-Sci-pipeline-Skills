from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
from PIL import Image

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import origin_theme as ot
import tabular_core as tc
from layout_solver import (
    _format_compose_panel_tag,
    align_dual_y_zero_bounds,
    compose_axis_title_unit,
    expand_visual_top_headroom_bounds,
)


DEFAULT_STYLE_PATH = ot.PRESET_DIR / f"{ot.DEFAULT_STYLE_PRESET}.json"


def load_style(style_path: Optional[str | Path] = None) -> Dict[str, Any]:
    return ot.load_theme(style_path)


_UNICODE_SUB_TO_ASCII: Dict[str, str] = {
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
    "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9",
    "₊": "+", "₋": "-", "₌": "=",
    "ₐ": "a", "ₑ": "e", "ₒ": "o", "ₓ": "x", "ₕ": "h",
    "ₖ": "k", "ₗ": "l", "ₘ": "m", "ₙ": "n", "ₚ": "p",
    "ₛ": "s", "ₜ": "t",
}
_UNICODE_SUP_TO_ASCII: Dict[str, str] = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
    "⁺": "+", "⁻": "-", "⁼": "=", "ⁿ": "n", "ⁱ": "i",
}


def _unicode_sub_sup_to_mathtext(text: str) -> str:
    """Convert Unicode sub/superscript runs into Matplotlib mathtext so fonts like Windows Arial emit 0 missing-glyph warnings."""
    if not text or "$" in text:
        return text
    if not any((ch in _UNICODE_SUB_TO_ASCII or ch in _UNICODE_SUP_TO_ASCII) for ch in text):
        return text
    out: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in _UNICODE_SUB_TO_ASCII:
            sub_buf: List[str] = []
            while i < n and text[i] in _UNICODE_SUB_TO_ASCII:
                sub_buf.append(_UNICODE_SUB_TO_ASCII[text[i]])
                i += 1
            sup_buf: List[str] = []
            while i < n and text[i] in _UNICODE_SUP_TO_ASCII:
                sup_buf.append(_UNICODE_SUP_TO_ASCII[text[i]])
                i += 1
            expr = f"_{{\\mathregular{{{''.join(sub_buf)}}}}}"
            if sup_buf:
                expr += f"^{{\\mathregular{{{''.join(sup_buf)}}}}}"
            out.append(f"${expr}$")
        elif ch in _UNICODE_SUP_TO_ASCII:
            sup_buf = []
            while i < n and text[i] in _UNICODE_SUP_TO_ASCII:
                sup_buf.append(_UNICODE_SUP_TO_ASCII[text[i]])
                i += 1
            sub_buf = []
            while i < n and text[i] in _UNICODE_SUB_TO_ASCII:
                sub_buf.append(_UNICODE_SUB_TO_ASCII[text[i]])
                i += 1
            expr = f"^{{\\mathregular{{{''.join(sup_buf)}}}}}"
            if sub_buf:
                expr += f"_{{\\mathregular{{{''.join(sub_buf)}}}}}"
            out.append(f"${expr}$")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _clean_mpl_text(text: Any) -> str:
    """Strip Origin rich-text escapes and render Unicode sub/superscript runs via Matplotlib mathtext."""
    return _unicode_sub_sup_to_mathtext(ot.strip_origin_rich_text(str(text or "")))


def _resolve_mpl_tick_params(
    tick_dir_raw: Any,
    major_len: float,
    minor_len: float,
) -> Tuple[str, float, float]:
    """Map canonical Origin/SciOrigin `tick_direction` (`in|out|both|none`) to legal Matplotlib rcParams."""
    try:
        td = ot.normalize_tick_direction(tick_dir_raw) if tick_dir_raw is not None else "in"
    except ValueError:
        td = "in"
    if td == "both":
        return ("inout", float(major_len), float(minor_len))
    if td == "none":
        return ("in", 0.0, 0.0)
    if td == "out":
        return ("out", float(major_len), float(minor_len))
    return ("in", float(major_len), float(minor_len))


def apply_rcparams(style: Dict[str, Any]) -> None:
    bw = float(style.get("figure_box_linewidth", 1.8))
    font_fam = str(style.get("font_family") or "Times New Roman").strip()
    is_sans = any(tok in font_fam.lower() for tok in ("arial", "helvetica", "calibri", "sans"))
    mpl_tdir, mpl_maj, mpl_min = _resolve_mpl_tick_params(
        style.get("tick_direction", "in"),
        float(style.get("major_tick_length", 5.5)),
        float(style.get("minor_tick_length", 3.0)),
    )
    raw_fw = str(style.get("font_weight") or "bold").strip().lower()
    mpl_fw = "normal" if raw_fw in ("regular", "normal") else "bold"
    cfg: Dict[str, Any] = {
        "font.family": "sans-serif" if is_sans else "serif",
        "font.sans-serif": [font_fam, "Arial", "DejaVu Sans", "Microsoft YaHei"],
        "font.serif": [font_fam, "SimSun", "Microsoft YaHei", "DejaVu Serif"],
        "axes.unicode_minus": False,
        "mathtext.fontset": style.get("mathtext_fontset", "dejavusans" if is_sans else "stix"),
        "mathtext.default": "regular",
        "axes.linewidth": bw,
        "xtick.direction": mpl_tdir,
        "ytick.direction": mpl_tdir,
        "xtick.top": bool(style.get("tick_top", False)),
        "ytick.right": bool(style.get("tick_right", False)),
        "xtick.major.size": mpl_maj,
        "ytick.major.size": mpl_maj,
        "xtick.minor.size": mpl_min,
        "ytick.minor.size": mpl_min,
        "xtick.major.width": float(style.get("tick_width", 1.5)),
        "ytick.major.width": float(style.get("tick_width", 1.5)),
        "xtick.minor.width": float(style.get("tick_width", 1.5)) * 0.8,
        "axes.labelsize": float(style.get("axis_label_size", 15)),
        "axes.labelweight": mpl_fw,
        "xtick.labelsize": float(style.get("tick_label_size", 13)),
        "ytick.labelsize": float(style.get("tick_label_size", 13)),
    }
    if style.get("font_weight"):
        cfg["font.weight"] = mpl_fw
    plt.rcParams.update(cfg)


def _configure_axis_ticks(
    ax: plt.Axes,
    style: Dict[str, Any],
    *,
    has_y_ticks: bool = True,
    log_x: bool = False,
    log_y: bool = False,
) -> None:
    if not style.get("show_minor_ticks", True):
        ax.xaxis.set_minor_locator(ticker.NullLocator())
        ax.yaxis.set_minor_locator(ticker.NullLocator())
        ax.tick_params(axis="x", top=bool(style.get("tick_top", False)), bottom=True)
        if has_y_ticks:
            ax.tick_params(axis="y", right=bool(style.get("tick_right", False)), left=True)
        else:
            ax.set_yticks([])
        return

    if not log_x:
        ax.xaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    if has_y_ticks:
        if not log_y:
            ax.yaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    else:
        ax.set_yticks([])


def save_publication_figure(
    fig: plt.Figure,
    out_stem: str | Path,
    style: Dict[str, Any],
    *,
    export_spec: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Save publication raster/vector figures + lightweight <=960px JPEG QA preview (honors optional export_spec)."""
    stem = Path(out_stem)
    stem.parent.mkdir(parents=True, exist_ok=True)
    qa_dir = stem.parent / "_qa_previews"

    exp_cfg = style.get("export", {})
    eff_es = (
        export_spec
        if (isinstance(export_spec, dict) and export_spec)
        else (style.get("_offline_export_spec") if isinstance(style, dict) and isinstance(style.get("_offline_export_spec"), dict) else None)
    )
    if isinstance(eff_es, dict) and eff_es:
        explicit_dpi = eff_es.get("dpi")
        if explicit_dpi is not None:
            png_dpi = int(explicit_dpi)
            tif_dpi = int(explicit_dpi)
        else:
            png_dpi = int(exp_cfg.get("png_dpi", 300))
            tif_dpi = int(exp_cfg.get("tif_dpi", 300))
        want_png = bool(eff_es.get("export_png", False))
        want_tif = bool(eff_es.get("export_tif", True))
        want_pdf = bool(eff_es.get("export_pdf", False))
        want_qa = bool(eff_es.get("make_qa_preview", True))
        comp_k = str(eff_es.get("compression") or "lzw").strip().lower()
        pil_comp = "raw" if comp_k in ("none", "uncompressed", "raw") else ("packbits" if comp_k in ("packbits", "tiff_packbits") else "tiff_lzw")
    else:
        png_dpi = int(exp_cfg.get("png_dpi", 300))
        tif_dpi = int(exp_cfg.get("tif_dpi", 300))
        want_png = True
        want_tif = True
        want_pdf = False
        want_qa = True
        pil_comp = "tiff_lzw"
    if want_qa:
        qa_dir.mkdir(parents=True, exist_ok=True)
    max_px = int(exp_cfg.get("qa_preview_max_px", 960))
    jpg_q = int(exp_cfg.get("qa_preview_jpeg_quality", 82))

    png_path = stem.with_suffix(".png")
    tif_path = stem.with_suffix(".tif")
    pdf_path = stem.with_suffix(".pdf")
    qa_path = qa_dir / f"{stem.name}_preview.jpg"

    out_paths: Dict[str, str] = {}
    if want_png:
        fig.savefig(png_path, dpi=png_dpi, bbox_inches="tight", facecolor="white")
        out_paths["png"] = str(png_path)
    if want_pdf:
        fig.savefig(pdf_path, dpi=tif_dpi, bbox_inches="tight", facecolor="white")
        out_paths["pdf"] = str(pdf_path)

    if want_tif or want_qa:
        import io as _io_plt

        buf = _io_plt.BytesIO()
        fig.savefig(buf, format="png", dpi=tif_dpi if want_tif else png_dpi, bbox_inches="tight", facecolor="white")
        buf.seek(0)
        with Image.open(buf) as im_tmp:
            im_rgb = im_tmp.convert("RGB")
            if want_tif:
                im_rgb.save(tif_path, format="TIFF", compression=pil_comp, dpi=(tif_dpi, tif_dpi))
                out_paths["tif"] = str(tif_path)
            if want_qa:
                im_prev = im_rgb.copy()
                im_prev.thumbnail((max_px, max_px))
                im_prev.save(qa_path, format="JPEG", quality=jpg_q)
                out_paths["qa_preview_jpg"] = str(qa_path)

    plt.close(fig)
    return out_paths


def _bold_ticks(ax: plt.Axes) -> None:
    for lbl in list(ax.get_xticklabels()) + list(ax.get_yticklabels()):
        lbl.set_fontweight("bold")


def _draw_deconv_on_ax(
    ax: plt.Axes,
    fit_result: Dict[str, Any],
    left_title: str,
    right_title: str,
    style: Dict[str, Any],
    show_legend: bool = True,
    compact_panel: bool = False,
) -> None:
    dc = style["deconv_colors"]
    x = fit_result["x"]
    y_raw = fit_result["y_raw"]
    bg = fit_result["baseline"]
    y_fit = fit_result["y_fit"]
    comps = fit_result["components"]
    curves_bg = fit_result["comp_curves_with_bg"]

    ax.plot(x, bg, color=dc["baseline"], lw=1.05, zorder=2)

    palette = dc["components"]
    alpha = float(dc.get("fill_alpha", 0.56))
    for i, (m, c_bg) in enumerate(zip(comps, curves_bg)):
        col = m.get("color") or palette[i % len(palette)]
        ax.fill_between(x, bg, c_bg, color=col, alpha=alpha, lw=0.85, edgecolor=col, zorder=3 + i * 0.1)

    step = max(1, len(x) // (65 if compact_panel else 85))
    ax.scatter(
        x[::step],
        y_raw[::step],
        s=12 if compact_panel else 18,
        color=dc["raw_scatter"],
        alpha=0.86,
        label="Raw",
        zorder=8,
    )
    ax.plot(x, y_fit, color=dc["envelope_fit"], lw=1.8 if compact_panel else 2.1, label="Fitting", zorder=9)

    ymin = float(np.min(np.minimum(y_raw, bg)))
    ymax = float(np.max(np.maximum(y_raw, y_fit)))
    yrange = max(ymax - ymin, 1e-6)
    has_flags = bool(fit_result.get("audit_flags"))
    ax.set_ylim(ymin - (0.14 if has_flags else 0.06) * yrange, ymax + 0.26 * yrange)

    invert_x = bool(fit_result.get("invert_x", False))
    if invert_x:
        ax.set_xlim(float(np.max(x)), float(np.min(x)))
    else:
        ax.set_xlim(float(np.min(x)), float(np.max(x)))

    ax.set_xlabel(fit_result.get("x_label", "Binding Energy (eV)"))
    ax.set_ylabel(fit_result.get("y_label", "Intensity (a.u.)"))
    _configure_axis_ticks(ax, style, has_y_ticks=False)
    _bold_ticks(ax)

    title_fs = 11.8 if compact_panel else 14.0
    if left_title:
        ax.text(0.04, 0.94, left_title, transform=ax.transAxes, fontsize=title_fs, fontweight="bold", va="top", ha="left")
    if right_title:
        ax.text(0.96, 0.94, right_title, transform=ax.transAxes, fontsize=title_fs, fontweight="bold", va="top", ha="right")

    ratios = fit_result.get("extra_ratios", {})
    if "I_D_I_G_raw_net" in ratios and "A_D_A_G_area" in ratios:
        r_y = 0.94 if not right_title else 0.83
        ax.text(
            0.96,
            r_y,
            f"$I_\\mathrm{{D}}/I_\\mathrm{{G}}$ = {ratios['I_D_I_G_raw_net']:.2f}\n"
            f"$A_\\mathrm{{D}}/A_\\mathrm{{G}}$ = {ratios['A_D_A_G_area']:.2f}",
            transform=ax.transAxes,
            fontsize=10.5 if compact_panel else 11.5,
            fontweight="bold",
            color="#2E5B88",
            va="top",
            ha="right",
        )

    if show_legend:
        leg = ax.legend(
            loc="upper left",
            bbox_to_anchor=(0.02, 0.85),
            frameon=False,
            prop={"weight": "bold", "size": 10.5 if compact_panel else 12.5},
        )
        for txt in leg.get_texts():
            txt.set_fontweight("bold")

    audit_flags = fit_result.get("audit_flags") or []
    if audit_flags:
        badge_txt = " | ".join(audit_flags[:2])
        ax.text(
            0.97,
            0.035,
            badge_txt,
            transform=ax.transAxes,
            fontsize=8.2 if compact_panel else 9.0,
            fontweight="bold",
            color="#9B2C2C",
            ha="right",
            va="bottom",
            bbox=dict(boxstyle="round,pad=0.18", fc="#FFF5F5", ec="#E2A3A3", alpha=0.88),
            zorder=14,
        )

    _place_smart_callouts(ax, x, bg, y_fit, comps, curves_bg, ymin, ymax, yrange, invert_x, style, compact_panel=compact_panel)


def plot_deconvolution(
    fit_result: Dict[str, Any],
    out_stem: str | Path,
    region_title: str = "C 1s",
    sample_title: str = "Sample",
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Render single-panel publication XPS/Raman deconvoluted spectrum."""
    st = style or load_style()
    apply_rcparams(st)
    fig, ax = plt.subplots(figsize=(6.4, 4.9))
    _draw_deconv_on_ax(ax, fit_result, region_title, sample_title, st, show_legend=True, compact_panel=False)
    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


def plot_deconv_grid(
    panel_items: List[Dict[str, Any]],
    out_stem: str | Path,
    ncols: int = 3,
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Render multi-panel (a)-(f) deconvolution composite grid for cohort comparisons."""
    st = style or load_style()
    apply_rcparams(st)
    n_panels = len(panel_items)
    ncols = max(1, min(ncols, n_panels))
    nrows = math.ceil(n_panels / ncols)

    fig, axes = plt.subplots(nrows, ncols, figsize=(5.2 * ncols, 4.3 * nrows), squeeze=False)
    flat_axes = axes.flatten()

    for idx, p_item in enumerate(panel_items):
        ax = flat_axes[idx]
        letter = chr(ord("a") + idx)
        p_title = f"({letter}) {p_item['name']}"
        _draw_deconv_on_ax(
            ax,
            p_item["fit"],
            left_title=p_title,
            right_title="",
            style=st,
            show_legend=(idx == 0),
            compact_panel=True,
        )

    for extra_idx in range(n_panels, len(flat_axes)):
        flat_axes[extra_idx].axis("off")

    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


def _place_smart_callouts(
    ax: plt.Axes,
    x: np.ndarray,
    bg: np.ndarray,
    y_fit: np.ndarray,
    comps: List[Dict[str, Any]],
    curves_bg: List[np.ndarray],
    ymin: float,
    ymax: float,
    yrange: float,
    invert_x: bool,
    style: Dict[str, Any],
    compact_panel: bool = False,
) -> None:
    x_span = float(np.max(x) - np.min(x))
    visual_items = []
    for m, c_bg in zip(comps, curves_bg):
        if m["area_pct"] < 1.2:
            continue
        idx = int(np.argmin(np.abs(x - m["center"])))
        vis_x = (float(np.max(x)) - m["center"]) / x_span if invert_x else (m["center"] - float(np.min(x))) / x_span
        visual_items.append((vis_x, idx, m, c_bg))

    visual_items.sort(key=lambda t: t[0])
    placed_boxes: List[Tuple[float, float]] = []

    for rank, (vis_x, idx, m, c_bg) in enumerate(visual_items):
        peak_x = float(x[idx])
        peak_top_y = float(c_bg[idx])
        rel_h = (peak_top_y - float(bg[idx])) / yrange
        anchor_y = float(bg[idx]) + 0.82 * (peak_top_y - float(bg[idx]))

        step_vis = 0.13 if rel_h > 0.55 else 0.07
        cand_vis_options = [
            float(np.clip(vis_x + step_vis, 0.10, 0.90)),
            float(np.clip(vis_x - step_vis, 0.10, 0.90)),
            float(np.clip(vis_x, 0.10, 0.90)),
        ]
        best_cand = None
        best_cost = float("inf")
        for cvx in cand_vis_options:
            lx = (float(np.max(x)) - cvx * x_span) if invert_x else (float(np.min(x)) + cvx * x_span)
            w_mask = np.abs(x - lx) <= 0.065 * x_span
            env_top = float(np.max(y_fit[w_mask])) if np.any(w_mask) else float(np.interp(lx, x, y_fit))
            env_norm = (env_top - ymin) / yrange
            req_norm_y = max(env_norm + 0.07, (anchor_y - ymin) / yrange + 0.04) + 0.05 * (rank % 2)
            req_norm_y = float(np.clip(req_norm_y, 0.20, 1.06))
            cost = env_norm * 0.6 + abs(cvx - vis_x) * 1.2
            if cvx < 0.34 and req_norm_y > 0.68:
                cost += 2.2
            if cvx > 0.70 and req_norm_y > 0.74:
                cost += 1.8
            for px, py in placed_boxes:
                if abs(cvx - px) < 0.18 and abs(req_norm_y - py) < 0.12:
                    cost += 1.5
            if cost < best_cost:
                best_cost = cost
                best_cand = (cvx, req_norm_y)

        cand_vis_x, cand_norm_y = best_cand if best_cand is not None else (vis_x, 0.85)

        for _ in range(8):
            collision = False
            for px, py in placed_boxes:
                if abs(cand_vis_x - px) < 0.17 and abs(cand_norm_y - py) < 0.115:
                    collision = True
                    cand_norm_y = min(1.08, py + 0.125)
            if not collision:
                break

        placed_boxes.append((cand_vis_x, cand_norm_y))
        label_x = (float(np.max(x)) - cand_vis_x * x_span) if invert_x else (float(np.min(x)) + cand_vis_x * x_span)
        label_y = ymin + cand_norm_y * yrange

        fs = float(style.get("callout_font_size", 11.2)) - (1.2 if compact_panel else 0.0)
        ax.annotate(
            m["label"],
            xy=(peak_x, anchor_y),
            xytext=(label_x, label_y),
            ha="center",
            va="bottom",
            fontsize=fs,
            fontweight="bold",
            color=m["color"],
            bbox=dict(boxstyle="round,pad=0.06", fc="white", ec="none", alpha=0.72),
            arrowprops=dict(
                arrowstyle="-|>",
                color=m["color"],
                lw=1.2 if compact_panel else 1.35,
                shrinkA=1,
                shrinkB=2,
                mutation_scale=9 if compact_panel else 10,
            ),
            zorder=12,
        )


def plot_stacked_bar(
    sample_labels: List[str],
    comp_labels: List[str],
    comp_colors: List[str],
    pct_matrix: np.ndarray,
    out_stem: str | Path,
    y_label: str = "Area Fraction (%)",
    x_label: str = "Sample",
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Render 0-100% stacked composition bar chart (n_samples x n_components)."""
    st = style or load_style()
    apply_rcparams(st)

    fig_w = max(6.8, min(14.0, 0.78 * len(sample_labels) + 1.6))
    fig, ax = plt.subplots(figsize=(fig_w, 5.0))
    x_pos = np.arange(len(sample_labels))
    bottoms = np.zeros(len(sample_labels), dtype=float)

    for c_i in range(pct_matrix.shape[1]):
        vals = pct_matrix[:, c_i]
        ax.bar(
            x_pos,
            vals,
            width=0.56,
            bottom=bottoms,
            color=comp_colors[c_i % len(comp_colors)],
            edgecolor="#222222",
            linewidth=0.9,
            label=comp_labels[c_i],
            zorder=3,
        )
        bottoms += vals

    ax.set_xticks(x_pos)
    ax.set_xticklabels(sample_labels, rotation=15 if max((len(s) for s in sample_labels), default=0) > 6 else 0)
    ax.set_ylim(0.0, 108.0)
    ax.set_yticks([0, 20, 40, 60, 80, 100])
    ax.set_xlabel(x_label)
    ax.set_ylabel(y_label)
    _bold_ticks(ax)

    ncol_leg = min(3, max(2, len(comp_labels)))
    leg = ax.legend(
        loc="lower center",
        bbox_to_anchor=(0.5, 1.02),
        ncol=ncol_leg,
        frameon=False,
        prop={"weight": "bold", "size": 10.8},
    )
    for txt in leg.get_texts():
        txt.set_fontweight("bold")

    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


def plot_waterfall(
    series_list: List[Dict[str, Any]],
    out_stem: str | Path,
    x_label: str,
    y_label: str = "Intensity (a.u.)",
    invert_x: bool = False,
    x_window: Optional[Tuple[float, float]] = None,
    markers: Optional[List[Dict[str, Any]]] = None,
    reference_sticks: Optional[List[Dict[str, Any]]] = None,
    normalize_each: bool = True,
    offset_step: float = 1.18,
    norm_exclude_windows: Optional[List[List[float]]] = None,
    clip_top_factor: Optional[float] = None,
    style: Optional[Dict[str, Any]] = None,
    export_spec: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """Render stacked waterfall multi-sample comparison (with optional substrate-peak exclusion normalization)."""
    st = style or load_style()
    apply_rcparams(st)
    pal = st["series_palette"]
    curve_lw = float(st.get("curve_linewidth", 1.85))
    guide_lw = float(st.get("guide_linewidth", 1.1))
    guide_alpha = float(st.get("guide_alpha", 0.82))
    guide_ls_raw = st.get("guide_linestyle", "--")
    if isinstance(guide_ls_raw, list) and len(guide_ls_raw) == 2 and isinstance(guide_ls_raw[1], list):
        guide_ls: Any = (guide_ls_raw[0], tuple(guide_ls_raw[1]))
    else:
        guide_ls = guide_ls_raw
    use_corner_legend = st.get("legend_style") == "corner_upper_left"
    minimal_mode = bool(st.get("minimal_axes", False))

    fig_h = max(5.6, min(11.0, 0.72 * len(series_list) + 1.2))
    fig, ax = plt.subplots(figsize=(6.8, fig_h))
    prepared = tc.prepare_waterfall_curves(
        series_list,
        st,
        x_window=x_window,
        normalize_each=normalize_each,
        offset_step=offset_step,
        norm_exclude_windows=norm_exclude_windows,
        clip_top_factor=clip_top_factor,
    )
    processed_curves: List[Dict[str, Any]] = []

    all_xmin, all_xmax = [], []
    top_y_max = float("-inf")
    bottom_y_min = float("inf")
    step_vals_seen: List[float] = []

    for idx, cur in enumerate(prepared):
        x = cur["x"]
        y = cur["y_raw"]
        y_off = cur["y_offset"]
        span_raw = max(float(np.max(y) - np.min(y)), 1e-9)
        step_val = offset_step if normalize_each else offset_step * span_raw
        step_vals_seen.append(abs(float(step_val)))

        col = cur.get("color") or pal[idx % len(pal)]
        clean_cur_name = _clean_mpl_text(cur["name"])
        ax.plot(x, y_off, color=col, lw=curve_lw, label=clean_cur_name, zorder=4 + idx)

        if not use_corner_legend:
            n_pts = len(x)
            seg_slice = slice(0, max(6, int(0.26 * n_pts))) if invert_x else slice(min(n_pts - 6, int(0.72 * n_pts)), n_pts)
            x_seg = x[seg_slice]
            y_seg = y_off[seg_slice]
            win_w = max(3, len(y_seg) // 5)
            best_pos = 0
            best_score = float("inf")
            for s_i in range(0, max(1, len(y_seg) - win_w)):
                sub = y_seg[s_i : s_i + win_w]
                score = float(np.max(sub) - np.min(sub)) + 0.35 * float(np.mean(sub) - idx * step_val)
                if score < best_score:
                    best_score = score
                    best_pos = s_i + win_w // 2
            ax.text(
                float(x_seg[best_pos]),
                float(y_seg[best_pos]) + 0.14 * step_val,
                clean_cur_name,
                color=col,
                fontsize=11.0,
                fontweight="bold",
                ha="center",
                va="bottom",
                bbox=dict(boxstyle="round,pad=0.08", fc="white", ec="none", alpha=0.72),
                zorder=10,
            )

        all_xmin.append(float(np.min(x)))
        all_xmax.append(float(np.max(x)))
        top_y_max = max(top_y_max, float(np.max(y_off)))
        bottom_y_min = min(bottom_y_min, float(np.min(y_off)))
        processed_curves.append(
            {
                "name": cur["name"],
                "color": col,
                "x": x,
                "y_raw": y,
                "y_offset": y_off,
            }
        )

    xmin_g, xmax_g = min(all_xmin), max(all_xmax)
    if invert_x:
        ax.set_xlim(xmax_g, xmin_g)
    else:
        ax.set_xlim(xmin_g, xmax_g)

    if not np.isfinite(top_y_max):
        top_y_max = 1.0
    if not np.isfinite(bottom_y_min):
        bottom_y_min = 0.0
    yspan_plt = max(top_y_max - bottom_y_min, 1e-6)
    step_ref = max(max(step_vals_seen) if step_vals_seen else abs(float(offset_step)), 1e-6)

    has_floating_top_marker = bool(markers and any("y_frac" not in mk for mk in markers))
    top_pad_mult = 0.96 if (has_floating_top_marker or not minimal_mode) else 0.32

    valid_refs = []
    ref_pal = ["#2B6CB0", "#D84B5C", "#4A5568", "#2E7D32", "#8E44AD"]
    for r_i, rc in enumerate(reference_sticks or []):
        if not isinstance(rc, dict):
            continue
        raw_pks = rc.get("peaks", rc.get("positions", []))
        raw_ins = rc.get("intensities")
        pks_in = []
        for pk_i, pv in enumerate(raw_pks or []):
            try:
                px = float(pv)
            except (TypeError, ValueError):
                continue
            if not np.isfinite(px) or px < xmin_g or px > xmax_g:
                continue
            if isinstance(raw_ins, (list, tuple)) and pk_i < len(raw_ins):
                try:
                    rv = float(raw_ins[pk_i])
                except (TypeError, ValueError):
                    continue
                if not np.isfinite(rv) or rv <= 0.0:
                    continue
                ri = rv
            else:
                ri = 1.0
            pks_in.append((px, ri))
        if pks_in:
            mx_ri = max(ri for _, ri in pks_in) or 1.0
            valid_refs.append(
                {
                    "name": str(rc.get("name") or rc.get("label") or f"Ref. {r_i + 1}").strip(),
                    "peaks": [(px, max(0.28, min(1.0, ri / mx_ri))) for px, ri in pks_in],
                    "color": rc.get("color") or ref_pal[r_i % len(ref_pal)],
                }
            )

    y_lo_plt = bottom_y_min - max(0.06 * yspan_plt, 0.14 * step_ref)
    if valid_refs:
        band_h = max(0.095 * yspan_plt, 0.24 * step_ref)
        band_gap = max(0.035 * yspan_plt, 0.09 * step_ref)
        for rc_i, rc in enumerate(valid_refs):
            yt = y_lo_plt - band_gap - rc_i * (band_h + band_gap)
            yb = yt - band_h
            for px, rel_h in rc["peaks"]:
                ax.plot([px, px], [yb, yb + rel_h * band_h], color=rc["color"], lw=max(1.0, guide_lw), zorder=3)
            x_lbl_ref = xmax_g - 0.02 * (xmax_g - xmin_g) if invert_x else xmin_g + 0.02 * (xmax_g - xmin_g)
            ax.text(
                x_lbl_ref,
                0.5 * (yb + yt),
                _clean_mpl_text(rc["name"]),
                color=rc["color"],
                fontsize=max(7.5, float(st.get("tick_label_size", 10.0)) * 0.85),
                fontweight="bold",
                ha="left",
                va="center",
                zorder=9,
            )
        y_lo_plt = y_lo_plt - (len(valid_refs) * band_h + (len(valid_refs) + 1) * band_gap + max(0.085 * yspan_plt, 0.10 * step_ref))

    ax.set_ylim(y_lo_plt, top_y_max + top_pad_mult * step_ref)

    if markers:
        annot_fs = float(st.get("title_annot_size", 20.0)) if minimal_mode else 9.8
        for m_idx, mk in enumerate(markers):
            pos = float(mk["pos"])
            if xmin_g <= pos <= xmax_g:
                mk_col = mk.get("color", "#6E6E6E")
                mk_dx = float(mk.get("dx", 0.0))
                ax.axvline(pos, color=mk_col, ls=guide_ls, lw=guide_lw, alpha=guide_alpha, zorder=2)
                if "y_frac" in mk:
                    y_annot = top_y_max * float(mk["y_frac"])
                    va_annot = "center"
                else:
                    y_annot = top_y_max + (0.18 + 0.32 * (m_idx % 2)) * step_ref
                    va_annot = "bottom"
                txt_kwargs: Dict[str, Any] = {
                    "fontsize": annot_fs,
                    "fontweight": "bold",
                    "color": mk.get("text_color", mk.get("color", "#333333")),
                    "ha": "center",
                    "va": va_annot,
                    "zorder": 12,
                }
                if not minimal_mode:
                    txt_kwargs["bbox"] = dict(boxstyle="round,pad=0.12", fc="white", ec="none", alpha=0.82)
                ax.text(pos + mk_dx, y_annot, _clean_mpl_text(mk["label"]), **txt_kwargs)

    if use_corner_legend and series_list:
        leg = ax.legend(
            loc="upper left",
            bbox_to_anchor=(0.012, 0.985),
            frameon=False,
            handlelength=1.5,
            handletextpad=0.45,
            borderaxespad=0.2,
            prop={"weight": "bold", "size": float(st.get("callout_font_size", 18.5))},
        )
        for txt in leg.get_texts():
            txt.set_fontweight("bold")

    ax.set_xlabel(_clean_mpl_text(x_label))
    ax.set_ylabel(_clean_mpl_text(y_label))
    _configure_axis_ticks(ax, st, has_y_ticks=False)
    _bold_ticks(ax)

    fig.tight_layout()
    paths = save_publication_figure(fig, out_stem, st, export_spec=export_spec)
    return paths, processed_curves


def plot_nyquist(
    eis_series: List[Dict[str, Any]],
    out_stem: str | Path,
    add_hf_inset: bool = True,
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Render isometric 1:1 Ohm/inch EIS Nyquist plot inside a standard 4:3 frame (`X_span : Y_span = 4 : 3`)."""
    st = style or load_style()
    apply_rcparams(st)
    pal = st["series_palette"]

    fig, ax = plt.subplots(figsize=(6.8, 5.1))

    max_zr = 0.0
    max_nzi = 0.0
    hf_zr = 0.0
    hf_nzi = 0.0
    for idx, item in enumerate(eis_series):
        zr = np.asarray(item["z_real"], dtype=float)
        nzi = np.asarray(item["neg_z_imag"], dtype=float)
        col = item.get("color") or pal[idx % len(pal)]
        ax.plot(
            zr,
            nzi,
            marker="o",
            ms=5.0,
            mfc=col,
            mec=col,
            mew=1.2,
            lw=1.6,
            color=col,
            label=item["name"],
            zorder=5 + idx,
        )
        max_zr = max(max_zr, float(np.max(zr)))
        max_nzi = max(max_nzi, float(np.max(nzi)))
        n_hf = max(6, len(zr) // 3)
        hf_zr = max(hf_zr, float(np.max(zr[:n_hf])))
        hf_nzi = max(hf_nzi, float(np.max(nzi[:n_hf])))

    if max_nzi > 2.2 * max(max_zr, 1.0):
        req_y = min(max_nzi * 1.08, max(900.0, max_zr * 1.45))
        req_x = max(max_zr * 1.08, 1.0)
    else:
        req_x = max(max_zr * 1.08, 1.0)
        req_y = max(max_nzi * 1.08, 1.0)
    need_step = max(req_x / 4.0, req_y / 3.0, 1e-6)
    step = float(math.ceil(need_step / 5000.0) * 5000.0)
    for cand in (0.1, 0.2, 0.25, 0.5, 1.0, 2.0, 2.5, 3.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 50.0, 75.0, 100.0, 150.0, 200.0, 250.0, 300.0, 500.0, 750.0, 1000.0, 1500.0, 2000.0, 2500.0, 3000.0, 5000.0):
        if cand + 1e-9 >= need_step:
            step = float(cand)
            break
    xlim_top = 4.0 * step
    ylim_top = 3.0 * step

    ax.set_xlim(0.0, xlim_top)
    ax.set_ylim(0.0, ylim_top)
    ax.set_aspect("equal", adjustable="box")
    ax.xaxis.set_major_locator(ticker.MultipleLocator(step))
    ax.yaxis.set_major_locator(ticker.MultipleLocator(step))

    ax.set_xlabel("$Z'$ ($\\Omega$)")
    ax.set_ylabel("$-Z''$ ($\\Omega$)")
    ax.xaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    ax.yaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    _bold_ticks(ax)

    leg = ax.legend(loc="upper right", frameon=False, prop={"weight": "bold", "size": 11.5})
    for txt in leg.get_texts():
        txt.set_fontweight("bold")

    if add_hf_inset and 0 < max(hf_zr, hf_nzi) < 0.42 * xlim_top:
        ax_in = ax.inset_axes([0.51, 0.14, 0.42, 0.42])
        for idx, item in enumerate(eis_series):
            zr = np.asarray(item["z_real"], dtype=float)
            nzi = np.asarray(item["neg_z_imag"], dtype=float)
            col = item.get("color") or pal[idx % len(pal)]
            ax_in.plot(zr, nzi, marker="o", ms=3.6, mfc=col, mec=col, lw=1.2, color=col)
        in_u = max((hf_zr * 1.15) / 4.0, (hf_nzi * 1.15) / 3.0, 0.5)
        ax_in.set_xlim(0.0, 4.0 * in_u)
        ax_in.set_ylim(0.0, 3.0 * in_u)
        ax_in.set_aspect("equal", adjustable="box")
        ax_in.tick_params(labelsize=9.5, direction="out")
        for sp in ax_in.spines.values():
            sp.set_linewidth(1.2)
        _bold_ticks(ax_in)

    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


def plot_bet_dual(
    isotherm: Dict[str, Any],
    psd: Dict[str, Any],
    out_stem: str | Path,
    bet_surface_area_m2_g: Optional[float] = None,
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Render two-panel BET characterization: (a) N2 Adsorption-Desorption Isotherm + (b) Pore Size Distribution."""
    st = style or load_style()
    apply_rcparams(st)

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.2, 4.7))

    col_iso = "#1F4E79"
    ax1.plot(
        isotherm["ads_p_p0"],
        isotherm["ads_vol"],
        marker="o",
        ms=5.2,
        mfc=col_iso,
        mec=col_iso,
        lw=1.8,
        color=col_iso,
        label="Adsorption",
    )
    ax1.plot(
        isotherm["des_p_p0"],
        isotherm["des_vol"],
        marker="o",
        ms=5.2,
        mfc="white",
        mec="#C0392B",
        mew=1.5,
        lw=1.8,
        color="#C0392B",
        label="Desorption",
    )
    ax1.set_xlim(-0.02, 1.03)
    ax1.set_xlabel("Relative Pressure ($P/P_0$)")
    ax1.set_ylabel("Quantity Adsorbed ($\\mathrm{cm^3\\ g^{-1}}$ STP)")
    ax1.xaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    ax1.yaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    ax1.text(0.04, 0.94, "(a)", transform=ax1.transAxes, fontsize=13.5, fontweight="bold", va="top")
    if bet_surface_area_m2_g is not None:
        ax1.text(
            0.06,
            0.66,
            f"$S_\\mathrm{{BET}}$ = {bet_surface_area_m2_g:.1f} $\\mathrm{{m^2\\ g^{{-1}}}}$",
            transform=ax1.transAxes,
            fontsize=11.5,
            fontweight="bold",
            color="#1F4E79",
        )
    leg1 = ax1.legend(loc="upper left", bbox_to_anchor=(0.04, 0.87), frameon=False, prop={"weight": "bold", "size": 11.5})
    for t in leg1.get_texts():
        t.set_fontweight("bold")
    _bold_ticks(ax1)

    col_psd = "#2E8B57"
    d_nm = psd["diameter_nm"]
    dv = psd["diff_vol"]
    ax2.plot(d_nm, dv, marker="s", ms=4.8, mfc=col_psd, mec=col_psd, lw=1.8, color=col_psd)
    ax2.fill_between(d_nm, 0.0, dv, color=col_psd, alpha=0.22)
    ax2.set_xlabel("Pore Diameter (nm)")
    ax2.set_ylabel(psd["y_label"])
    ax2.set_ylim(0.0, float(np.max(dv)) * 1.18)
    ax2.xaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    ax2.yaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    ax2.text(0.04, 0.94, "(b)", transform=ax2.transAxes, fontsize=13.5, fontweight="bold", va="top")
    _bold_ticks(ax2)

    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


def plot_particle_size_log(
    ps_data: Dict[str, Any],
    out_stem: str | Path,
    sample_title: str = "Sample 1",
    x_limits: Tuple[float, float] = (0.5, 200.0),
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Render Mastersizer Log10-X Dual-Y (Differential Vol% + Cumulative Vol%) particle size distribution."""
    st = style or load_style()
    apply_rcparams(st)

    fig, ax1 = plt.subplots(figsize=(6.5, 4.9))
    ax2 = ax1.twinx()

    sz = ps_data["size_um"]
    diff_v = ps_data["diff_vol_pct"]
    cum_v = ps_data["cum_vol_pct"]

    c1 = "#1F4E79"
    c2 = "#C0392B"

    ax1.set_xscale("log")
    ax1.plot(sz, diff_v, color=c1, lw=2.1, label="Differential Volume (%)")
    ax1.fill_between(sz, 0.0, diff_v, color="#4A8DB7", alpha=0.35)
    ax2.plot(sz, cum_v, color=c2, lw=2.0, ls="--", label="Cumulative Volume (%)")

    ax1.set_xlim(x_limits[0], x_limits[1])
    ax1.set_ylim(0.0, float(np.max(diff_v)) * 1.24)
    ax2.set_ylim(0.0, 108.0)

    ax1.set_xlabel("Particle Size ($\\mu$m)")
    ax1.set_ylabel("Volume Density (%)", color=c1)
    ax2.set_ylabel("Cumulative Volume (%)", color=c2)
    ax1.tick_params(axis="x", pad=5)
    ax1.tick_params(axis="y", colors=c1, pad=4)
    ax2.tick_params(axis="y", colors=c2, direction="in", pad=5)

    meta = ps_data.get("metrics", {})
    if "D50_um" in meta:
        info_txt = (
            f"$D_{{10}}$ = {meta.get('D10_um', 0):.2f} $\\mu$m\n"
            f"$D_{{50}}$ = {meta.get('D50_um', 0):.2f} $\\mu$m\n"
            f"$D_{{90}}$ = {meta.get('D90_um', 0):.2f} $\\mu$m"
        )
        ax1.text(
            0.05,
            0.93,
            f"{sample_title}\n{info_txt}",
            transform=ax1.transAxes,
            fontsize=11.2,
            fontweight="bold",
            va="top",
            ha="left",
            bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="#CCCCCC", alpha=0.9),
        )

    _bold_ticks(ax1)
    _bold_ticks(ax2)
    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


def plot_epr_derivative(
    x: np.ndarray,
    epr_metrics: Dict[str, Any],
    out_stem: str | Path,
    x_label: str = "$g$-factor",
    sample_title: str = "Sample 1",
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Render first-derivative EPR spectrum with zero-crossing g-factor marker."""
    st = style or load_style()
    apply_rcparams(st)

    y_corr = epr_metrics["y_corrected"]
    g0 = epr_metrics["center_zero_crossing"]

    fig, ax = plt.subplots(figsize=(6.2, 4.7))
    ax.axhline(0.0, color="#888888", lw=1.0, ls=":", zorder=2)
    ax.axvline(g0, color="#C0392B", lw=1.2, ls="--", zorder=3)
    ax.plot(x, y_corr, color="#1F4E79", lw=2.0, zorder=5)

    span_y = max(float(np.max(np.abs(y_corr))), 1e-9)
    ax.set_ylim(-1.22 * span_y, 1.26 * span_y)
    # Invert g-axis if x is g-factor (standard EPR magnetic field increases left-to-right => g decreases left-to-right)
    if "g" in x_label.lower():
        ax.set_xlim(float(np.max(x)), float(np.min(x)))
        lbl_str = f"$g$ = {g0:.4f}"
    else:
        ax.set_xlim(float(np.min(x)), float(np.max(x)))
        lbl_str = f"$B_0$ = {g0:.1f} G"

    ax.text(0.05, 0.93, sample_title, transform=ax.transAxes, fontsize=13.5, fontweight="bold", va="top")
    ax.text(
        0.95,
        0.93,
        lbl_str,
        transform=ax.transAxes,
        fontsize=12.5,
        fontweight="bold",
        color="#C0392B",
        va="top",
        ha="right",
    )
    ax.set_xlabel(x_label)
    ax.set_ylabel("EPR Intensity (a.u.)")
    ax.set_yticks([])
    ax.xaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    _bold_ticks(ax)

    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


def plot_conductivity_pressure(
    cond_data: Dict[str, Any],
    out_stem: str | Path,
    sample_title: str = "Sample 1",
    log_conductivity: bool = True,
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Render Powder Conductivity & Compact Density vs Pressure Dual-Y curve."""
    st = style or load_style()
    apply_rcparams(st)

    fig, ax1 = plt.subplots(figsize=(6.4, 4.8))
    pr = cond_data["pressure_MPa"]
    cond = cond_data["conductivity"]
    dens = cond_data["density_g_cm3"]

    c1 = "#1F4E79"
    c2 = "#2E8B57"

    if log_conductivity and np.all(cond > 0):
        ax1.set_yscale("log")
    ax1.plot(pr, cond, marker="o", ms=6.0, mfc=c1, mec=c1, lw=2.0, color=c1, label="Conductivity")
    ax1.set_xlabel("Compaction Pressure (MPa)")
    ax1.set_ylabel(cond_data["conductivity_label"], color=c1)
    ax1.tick_params(axis="y", colors=c1)
    ax1.xaxis.set_minor_locator(ticker.AutoMinorLocator(5))

    if np.isfinite(dens).sum() >= 3:
        ax2 = ax1.twinx()
        ax2.plot(pr, dens, marker="s", ms=5.5, mfc="white", mec=c2, mew=1.5, lw=1.8, ls="--", color=c2, label="Compact Density")
        ax2.set_ylabel("Compact Density ($\\mathrm{g\\ cm^{-3}}$)", color=c2)
        ax2.tick_params(axis="y", colors=c2, direction="in")
        _bold_ticks(ax2)

    ax1.text(0.05, 0.93, sample_title, transform=ax1.transAxes, fontsize=13.0, fontweight="bold", va="top")
    _bold_ticks(ax1)

    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


def plot_xy_multi_series(
    series_list: List[Dict[str, Any]],
    out_stem: str | Path,
    x_label: str,
    y_label: str,
    log_x: bool = False,
    log_y: bool = False,
    invert_x: bool = False,
    show_markers: bool = True,
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Render publication multi-series XY curves (Galvanostatic Rate, Short-Pulse XYXY, Ragone, GITT D_Li+)."""
    st = style or load_style()
    apply_rcparams(st)
    pal = st["series_palette"]
    mks = ["o", "s", "^", "D", "v", "P"]

    fig, ax = plt.subplots(figsize=(6.4, 4.9))
    if log_x:
        ax.set_xscale("log")
    if log_y:
        ax.set_yscale("log")

    xmin_all, xmax_all = [], []
    for idx, s in enumerate(series_list):
        x = np.asarray(s["x"], dtype=float)
        y = np.asarray(s["y"], dtype=float)
        col = s.get("color") or pal[idx % len(pal)]
        mk = mks[idx % len(mks)] if (show_markers and len(x) <= 80) else None
        ax.plot(
            x,
            y,
            color=col,
            lw=2.0,
            marker=mk,
            ms=5.2 if mk else 0,
            mfc="white" if idx % 2 == 1 else col,
            mec=col,
            mew=1.4,
            label=s["name"],
        )
        xmin_all.append(float(np.min(x)))
        xmax_all.append(float(np.max(x)))

    if invert_x:
        ax.set_xlim(max(xmax_all), min(xmin_all))

    ax.set_xlabel(x_label)
    ax.set_ylabel(y_label)
    if not log_x:
        ax.xaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    if not log_y:
        ax.yaxis.set_minor_locator(ticker.AutoMinorLocator(5))
    _bold_ticks(ax)

    if len(series_list) > 1 or series_list[0].get("name"):
        leg = ax.legend(loc="best", frameon=False, prop={"weight": "bold", "size": 11.5})
        for t in leg.get_texts():
            t.set_fontweight("bold")

    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


def plot_composite_figure(
    panels_rendered: List[Dict[str, Any]],
    out_stem: str | Path,
    ncols: int = 2,
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """
    Render a journal-grade Multi-Modal Paper Composite Figure ((a)-(d) / (a)-(f)),
    combining heterogeneous modalities (XPS/Raman deconvolutions, XRD/FTIR waterfalls,
    1:1 EIS Nyquist with HF inset, EPR derivative, or Neware rate discharge curves).
    """
    st = style or load_style()
    apply_rcparams(st)
    pal = st["series_palette"]

    n_panels = len(panels_rendered)
    ncols = max(1, min(ncols, n_panels))
    nrows = math.ceil(n_panels / ncols)

    fig, axes = plt.subplots(nrows, ncols, figsize=(6.1 * ncols, 4.9 * nrows), squeeze=False)
    flat_axes = axes.flatten()

    for idx, p in enumerate(panels_rendered):
        ax = flat_axes[idx]
        letter = chr(ord("a") + idx)
        p_label = f"({letter}) {p.get('panel_title', '')}".strip()
        ptype = p["panel_type"]

        if ptype == "deconvolve":
            _draw_deconv_on_ax(
                ax,
                p["fit_result"],
                left_title=p_label,
                right_title=p.get("right_title", ""),
                style=st,
                show_legend=True,
                compact_panel=True,
            )

        elif ptype == "waterfall":
            proc = p["processed_curves"]
            invert_x = bool(p.get("invert_x", False))
            offset_step = float(p.get("offset_step", 1.18))
            top_y_max = 0.0
            xmin_l, xmax_l = [], []
            for s_i, c_item in enumerate(proc):
                xv, y_off = c_item["x"], c_item["y_offset"]
                col = c_item["color"]
                ax.plot(xv, y_off, color=col, lw=1.65, zorder=4 + s_i)
                n_pts = len(xv)
                seg_slice = slice(0, max(6, int(0.26 * n_pts))) if invert_x else slice(min(n_pts - 6, int(0.72 * n_pts)), n_pts)
                x_seg, y_seg = xv[seg_slice], y_off[seg_slice]
                win_w = max(3, len(y_seg) // 5)
                best_pos, best_sc = 0, float("inf")
                for k_i in range(0, max(1, len(y_seg) - win_w)):
                    sub = y_seg[k_i : k_i + win_w]
                    sc = float(np.max(sub) - np.min(sub)) + 0.35 * float(np.mean(sub) - s_i * offset_step)
                    if sc < best_sc:
                        best_sc, best_pos = sc, k_i + win_w // 2
                ax.text(
                    float(x_seg[best_pos]),
                    float(y_seg[best_pos]) + 0.13 * offset_step,
                    c_item["name"],
                    color=col,
                    fontsize=9.8,
                    fontweight="bold",
                    ha="center",
                    va="bottom",
                    bbox=dict(boxstyle="round,pad=0.06", fc="white", ec="none", alpha=0.72),
                    zorder=10,
                )
                xmin_l.append(float(np.min(xv)))
                xmax_l.append(float(np.max(xv)))
                top_y_max = max(top_y_max, float(np.max(y_off)))

            xmin_g, xmax_g = min(xmin_l), max(xmax_l)
            ax.set_xlim(xmax_g, xmin_g) if invert_x else ax.set_xlim(xmin_g, xmax_g)
            ax.set_ylim(-0.14 * offset_step, top_y_max + 1.05 * offset_step)
            for m_i, mk in enumerate(p.get("markers", [])):
                pos = float(mk["pos"])
                if xmin_g <= pos <= xmax_g:
                    ax.axvline(pos, color="#6E6E6E", ls="--", lw=1.0, alpha=0.82, zorder=2)
                    ax.text(
                        pos,
                        top_y_max + (0.16 + 0.30 * (m_i % 2)) * offset_step,
                        mk["label"],
                        fontsize=8.8,
                        fontweight="bold",
                        color="#333333",
                        ha="center",
                        va="bottom",
                        bbox=dict(boxstyle="round,pad=0.08", fc="white", ec="none", alpha=0.8),
                    )
            ax.text(0.03, 0.96, p_label, transform=ax.transAxes, fontsize=11.8, fontweight="bold", va="top", ha="left")
            ax.set_xlabel(p.get("x_label", "X"))
            ax.set_ylabel(p.get("y_label", "Intensity (a.u.)"))
            ax.set_yticks([])
            ax.xaxis.set_minor_locator(ticker.AutoMinorLocator(5))
            _bold_ticks(ax)

        elif ptype == "nyquist":
            eis_series = p["eis_series"]
            mks = ["o", "s", "^", "D"]
            max_zr, max_nzi, hf_zr, hf_nzi = 0.0, 0.0, 0.0, 0.0
            for s_i, item in enumerate(eis_series):
                zr = np.asarray(item["z_real"], dtype=float)
                nzi = np.asarray(item["neg_z_imag"], dtype=float)
                col = item.get("color") or pal[s_i % len(pal)]
                mk = mks[s_i % len(mks)]
                ax.plot(zr, nzi, marker=mk, ms=4.5, mfc="white" if s_i % 2 == 1 else col, mec=col, lw=1.5, color=col, label=item["name"])
                max_zr = max(max_zr, float(np.max(zr)))
                max_nzi = max(max_nzi, float(np.max(nzi)))
                n_hf = max(6, len(zr) // 3)
                hf_zr = max(hf_zr, float(np.max(zr[:n_hf])))
                hf_nzi = max(hf_nzi, float(np.max(nzi[:n_hf])))
            req_x = max(max_zr * 1.08, 1.0)
            req_y = min(max_nzi * 1.08, max(900.0, max_zr * 1.45)) if max_nzi > 2.2 * max(max_zr, 1.0) else max(max_nzi * 1.08, 1.0)
            need_step = max(req_x / 4.0, req_y / 3.0, 1e-6)
            step = float(math.ceil(need_step / 5000.0) * 5000.0)
            for cand in (0.1, 0.2, 0.25, 0.5, 1.0, 2.0, 2.5, 3.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0, 50.0, 75.0, 100.0, 150.0, 200.0, 250.0, 300.0, 500.0, 750.0, 1000.0, 1500.0, 2000.0, 2500.0, 3000.0, 5000.0):
                if cand + 1e-9 >= need_step:
                    step = float(cand)
                    break
            xlim_top, ylim_top = 4.0 * step, 3.0 * step
            ax.set_xlim(0.0, xlim_top)
            ax.set_ylim(0.0, ylim_top)
            ax.set_aspect("equal", adjustable="box")
            ax.xaxis.set_major_locator(ticker.MultipleLocator(step))
            ax.yaxis.set_major_locator(ticker.MultipleLocator(step))
            ax.set_xlabel("$Z'$ ($\\Omega$)")
            ax.set_ylabel("$-Z''$ ($\\Omega$)")
            ax.xaxis.set_minor_locator(ticker.AutoMinorLocator(5))
            ax.yaxis.set_minor_locator(ticker.AutoMinorLocator(5))
            ax.text(0.04, 0.95, p_label, transform=ax.transAxes, fontsize=11.8, fontweight="bold", va="top")
            leg = ax.legend(loc="upper right", frameon=False, prop={"weight": "bold", "size": 10.2})
            for t in leg.get_texts():
                t.set_fontweight("bold")
            if p.get("add_hf_inset", True) and 0 < max(hf_zr, hf_nzi) < 0.42 * xlim_top:
                ax_in = ax.inset_axes([0.51, 0.14, 0.42, 0.42])
                for s_i, item in enumerate(eis_series):
                    col = item.get("color") or pal[s_i % len(pal)]
                    ax_in.plot(item["z_real"], item["neg_z_imag"], marker=mks[s_i % len(mks)], ms=3.2, mfc="white" if s_i % 2 == 1 else col, mec=col, lw=1.1, color=col)
                in_u = max((hf_zr * 1.15) / 4.0, (hf_nzi * 1.15) / 3.0, 0.5)
                ax_in.set_xlim(0.0, 4.0 * in_u)
                ax_in.set_ylim(0.0, 3.0 * in_u)
                ax_in.set_aspect("equal", adjustable="box")
                ax_in.tick_params(labelsize=8.5, direction="in")
                _bold_ticks(ax_in)
            _bold_ticks(ax)

        elif ptype == "xy_series":
            series_list = p["series_list"]
            if p.get("log_x"):
                ax.set_xscale("log")
            if p.get("log_y"):
                ax.set_yscale("log")
            for s_i, s in enumerate(series_list):
                col = s.get("color") or pal[s_i % len(pal)]
                ax.plot(s["x"], s["y"], color=col, lw=1.9, label=s["name"])
            if p.get("invert_x"):
                xmin_all = min(float(np.min(s["x"])) for s in series_list)
                xmax_all = max(float(np.max(s["x"])) for s in series_list)
                ax.set_xlim(xmax_all, xmin_all)
            if p.get("y_limits"):
                ax.set_ylim(p["y_limits"][0], p["y_limits"][1])
            ax.set_xlabel(p.get("x_label", "X"))
            ax.set_ylabel(p.get("y_label", "Y"))
            if not p.get("log_x"):
                ax.xaxis.set_minor_locator(ticker.AutoMinorLocator(5))
            if not p.get("log_y"):
                ax.yaxis.set_minor_locator(ticker.AutoMinorLocator(5))
            ax.text(0.08, 0.95, p_label, transform=ax.transAxes, fontsize=11.8, fontweight="bold", va="top")
            leg = ax.legend(loc=p.get("legend_loc", "upper right"), frameon=False, prop={"weight": "bold", "size": 10.2})
            for t in leg.get_texts():
                t.set_fontweight("bold")
            _bold_ticks(ax)

    for extra_i in range(n_panels, len(flat_axes)):
        flat_axes[extra_i].axis("off")

    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


def plot_raw_spectrum(
    x: np.ndarray,
    y: np.ndarray,
    out_stem: str | Path,
    region_title: str = "Raw Spectrum",
    sample_title: str = "Sample",
    x_label: str = "Binding Energy (eV)",
    y_label: str = "Intensity (Counts / s)",
    invert_x: bool = True,
    snr: Optional[float] = None,
    peak_x: Optional[float] = None,
    style: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Render clean raw spectrum preview (for unfamiliar material systems or unmodeled regions prior to fitting)."""
    st = style or load_style()
    apply_rcparams(st)

    fig, ax = plt.subplots(figsize=(6.4, 4.7))
    col = st["series_palette"][0]
    ax.plot(x, y, color=col, lw=1.9, label="Raw Signal", zorder=4)
    k = max(1, min(6, len(y) // 8))
    y_bg = np.linspace(float(np.mean(y[:k])), float(np.mean(y[-k:])), len(x))
    ax.plot(x, y_bg, color="#666666", lw=1.05, ls="--", label="Endpoint Guide", zorder=3)

    if peak_x is None and len(x) > 0:
        peak_x = float(x[int(np.argmax(y - y_bg))])
    if peak_x is not None:
        pk_idx = int(np.argmin(np.abs(x - peak_x)))
        ax.axvline(peak_x, color="#C0392B", lw=1.1, ls=":", alpha=0.85, zorder=2)
        ax.scatter([peak_x], [float(y[pk_idx])], color="#C0392B", s=34, zorder=6)

    ymin, ymax = float(np.min(y)), float(np.max(y))
    yrange = max(ymax - ymin, 1e-6)
    ax.set_ylim(ymin - 0.16 * yrange, ymax + 0.22 * yrange)
    ax.set_xlim(float(np.max(x)), float(np.min(x))) if invert_x else ax.set_xlim(float(np.min(x)), float(np.max(x)))

    ax.set_xlabel(x_label)
    ax.set_ylabel(y_label)
    _configure_axis_ticks(ax, st, has_y_ticks=False)
    _bold_ticks(ax)

    ax.text(0.04, 0.94, f"{region_title} (Raw Preview)", transform=ax.transAxes, fontsize=13.0, fontweight="bold", va="top")
    ax.text(0.96, 0.94, sample_title, transform=ax.transAxes, fontsize=13.0, fontweight="bold", va="top", ha="right")
    info_lines = []
    if peak_x is not None:
        info_lines.append(f"Max Peak: {peak_x:.2f}")
    if snr is not None:
        info_lines.append(f"Est. SNR: {snr:.1f}" + (" (Trace < 3.5)" if snr < 3.5 else ""))
    info_lines.append("Unfitted Raw Preview")
    ax.text(
        0.96,
        0.05,
        "\n".join(info_lines),
        transform=ax.transAxes,
        fontsize=9.5,
        fontweight="bold",
        color="#2E5B88" if (snr is None or snr >= 3.5) else "#9B2C2C",
        va="bottom",
        ha="right",
        bbox=dict(boxstyle="round,pad=0.22", fc="white", ec="#CCCCCC", alpha=0.88),
        zorder=10,
    )
    leg = ax.legend(loc="upper left", bbox_to_anchor=(0.03, 0.85), frameon=False, prop={"weight": "bold", "size": 11.0})
    for txt in leg.get_texts():
        txt.set_fontweight("bold")

    fig.tight_layout()
    return save_publication_figure(fig, out_stem, st)


_DEFAULT_OFFLINE_PALETTE = tuple(ot.resolve_series_colors(8, scheme="paired_semantic"))

_OFFLINE_LINESTYLE_MAP = {
    "solid": "-",
    "dash": "--",
    "dashed": "--",
    "dot": ":",
    "dotted": ":",
    "dashdot": "-.",
    "dash_dot": "-.",
    "none": "None",
}

_OFFLINE_MARKER_MAP = {
    "none": None,
    "circle": "o",
    "circle_solid": "o",
    "solid_circle": "o",
    "circle_open": "o",
    "open_circle": "o",
    "dot": ".",
    "square": "s",
    "square_solid": "s",
    "square_open": "s",
    "open_square": "s",
    "triangle": "^",
    "triangle_up": "^",
    "triangle_solid": "^",
    "triangle_open": "^",
    "triangle_down": "v",
    "diamond": "D",
    "diamond_solid": "D",
    "diamond_open": "D",
    "star": "*",
    "cross": "x",
    "plus": "+",
}


def _resolve_offline_marker(raw_marker: Any) -> Tuple[Optional[str], bool]:
    tok = str(raw_marker or "none").strip().lower()
    is_open = "open" in tok or "hollow" in tok
    mk = _OFFLINE_MARKER_MAP.get(tok)
    if mk is None and tok not in ("", "none"):
        mk = "o"
    return mk, is_open


def _eval_linked_axis_formula(formula: str, x_val: float) -> Optional[float]:
    """Safely evaluate a numeric top-axis formula in `x` (e.g. '1239.84193/x' or '1e7/x') using AST only."""
    import ast
    import operator as _op

    bin_ops = {
        ast.Add: _op.add,
        ast.Sub: _op.sub,
        ast.Mult: _op.mul,
        ast.Div: _op.truediv,
        ast.Pow: _op.pow,
    }
    un_ops = {ast.UAdd: _op.pos, ast.USub: _op.neg}
    funcs = {"abs": abs, "sqrt": math.sqrt, "log10": math.log10, "log": math.log, "exp": math.exp}

    def _eval_node(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval_node(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name) and node.id.lower() == "x":
            return float(x_val)
        if isinstance(node, ast.UnaryOp) and type(node.op) in un_ops:
            return float(un_ops[type(node.op)](_eval_node(node.operand)))
        if isinstance(node, ast.BinOp) and type(node.op) in bin_ops:
            lv = _eval_node(node.left)
            rv = _eval_node(node.right)
            if isinstance(node.op, ast.Div) and abs(rv) <= 1e-15:
                raise ZeroDivisionError("division by zero")
            return float(bin_ops[type(node.op)](lv, rv))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in funcs and len(node.args) == 1:
            return float(funcs[node.func.id](_eval_node(node.args[0])))
        raise ValueError(f"Unsupported formula AST: {type(node).__name__}")

    try:
        tree = ast.parse(str(formula).strip(), mode="eval")
        val = _eval_node(tree)
        return val if math.isfinite(val) else None
    except Exception:
        return None


def _draw_simple_layers_for_subax(
    sub_ax: plt.Axes,
    layers: Sequence[Any],
    palette: Sequence[str],
    *,
    lw_scale: float = 0.55,
    ms_scale: float = 0.55,
) -> None:
    """Lightweight layer drawer for zoomed/subchart insets and secondary broken-axis halves."""
    c_idx = 0
    for ly in layers or []:
        mark = str(getattr(ly, "mark", "line_scatter") or "line_scatter").strip().lower()
        ly_pal = list(getattr(ly, "palette_colors", []) or [])
        ly_ser = list(getattr(ly, "series", []) or [])
        if mark in ("bar_grouped_gradient", "bar_stacked", "bar_stacked_100pct", "bar_dot_error"):
            cats = list(getattr(ly, "categories", None) or (getattr(ly_ser[0], "x", None) if ly_ser else []) or [])
            max_l = max((len(s.y or []) for s in ly_ser), default=0)
            if not cats and max_l > 0:
                cats = [str(i + 1) for i in range(max_l)]
            n_c = len(cats)
            xp = np.arange(n_c, dtype=float)
            n_s = max(1, len(ly_ser))
            if mark in ("bar_stacked", "bar_stacked_100pct"):
                ym = np.zeros((len(ly_ser), n_c), dtype=float)
                for si, s in enumerate(ly_ser):
                    rv = np.asarray(s.y or [], dtype=float)
                    nc = min(n_c, rv.size)
                    if nc > 0:
                        ym[si, :nc] = np.nan_to_num(rv[:nc], nan=0.0)
                if mark == "bar_stacked_100pct" and ym.size > 0:
                    tot = np.where(np.sum(np.abs(ym), axis=0) > 0, np.sum(ym, axis=0), 1.0)
                    ym = 100.0 * ym / tot
                bot = np.zeros(n_c, dtype=float)
                for si, s in enumerate(ly_ser):
                    ch = s.color or (ly_pal[si % len(ly_pal)] if ly_pal else palette[c_idx % len(palette)])
                    c_idx += 1
                    sub_ax.bar(xp, ym[si], width=0.62, bottom=bot, color=ch, edgecolor="#1F2937", linewidth=0.6)
                    bot = bot + ym[si]
            else:
                bw = 0.72 / n_s
                for si, s in enumerate(ly_ser):
                    ch = s.color or (ly_pal[si % len(ly_pal)] if ly_pal else palette[c_idx % len(palette)])
                    c_idx += 1
                    yv = np.asarray(s.y or [], dtype=float)
                    nu = min(n_c, yv.size)
                    sub_ax.bar(xp[:nu] + (si - (n_s - 1) / 2.0) * bw, yv[:nu], width=bw * 0.9, color=ch, edgecolor="#1F2937", linewidth=0.6)
            continue
        for si, s in enumerate(ly_ser):
            ch = s.color or (ly_pal[si % len(ly_pal)] if ly_pal else palette[c_idx % len(palette)])
            c_idx += 1
            raw_y = getattr(s, "y", None)
            if raw_y is None:
                continue
            yv = np.asarray(raw_y, dtype=float)
            raw_x = getattr(s, "x", None)
            if raw_x is None:
                xv = np.arange(len(yv), dtype=float)
            else:
                try:
                    xv = np.asarray(raw_x, dtype=float)
                except (TypeError, ValueError):
                    xv = np.arange(len(raw_x), dtype=float)
            ls = _OFFLINE_LINESTYLE_MAP.get(str(getattr(s, "line_style", "solid")).lower(), "-")
            mk_s, is_open = _resolve_offline_marker(getattr(s, "marker_style", "none"))
            lw = max(0.8, min(2.0, float(getattr(s, "line_width_pt", 2.0) or 2.0) * lw_scale))
            ms = max(2.5, min(5.5, float(getattr(s, "marker_size_pt", 5.0) or 5.0) * ms_scale))
            if getattr(s, "y_low", None) is not None and getattr(s, "y_high", None) is not None:
                sub_ax.fill_between(xv, np.asarray(s.y_low, dtype=float), np.asarray(s.y_high, dtype=float), color=ch, alpha=0.18, lw=0)
            if mark == "scatter":
                sub_ax.scatter(xv, yv, s=ms * ms, facecolors=("white" if is_open else ch), edgecolors=ch, marker=mk_s or "o")
            elif mark in ("step_line", "km_step", "energy_step"):
                sub_ax.step(xv, yv, where="post", color=ch, linestyle=ls, linewidth=lw)
            else:
                use_mk = mk_s or ("o" if ls == "None" else None)
                sub_ax.plot(xv, yv, color=ch, linestyle=ls, linewidth=lw, marker=use_mk, markersize=ms, markerfacecolor=("white" if is_open else ch))


def _fmt_axis_label(ax_spec: Any, *, use_shared_unit_composer: bool = False) -> str:
    if ax_spec is None:
        return ""
    raw_lbl = getattr(ax_spec, "label", "") or getattr(ax_spec, "origin_rich_label", "") or ""
    lbl = ot.strip_origin_rich_text(str(raw_lbl)).strip()
    unit = ot.strip_origin_rich_text(str(getattr(ax_spec, "unit", "") or "")).strip()
    if use_shared_unit_composer:
        combined = compose_axis_title_unit(lbl, unit)
    else:
        combined = f"{lbl} ({unit})" if (lbl and unit and (f"({unit})" not in lbl) and (f"[{unit}]" not in lbl)) else lbl
    return _unicode_sub_sup_to_mathtext(combined)


def render_figure_spec_offline_preview(
    fig_spec: Any,
    out_dir: str | Path,
    *,
    stem: Optional[str] = None,
    export_spec: Optional[Dict[str, Any]] = None,
    layout_plan: Optional[Any] = None,
    style: Optional[Dict[str, Any]] = None,
    qa_snapshot: Optional[Dict[str, Any]] = None,
    draft: bool = False,
) -> Dict[str, str]:
    """
    Render a clean publication-styled offline Matplotlib preview directly from a compiled `FigureSpec`
    (zero discipline-pack imports, zero OriginPro COM). Used when `--skip-origin` runs on macOS/Linux/cloud
    agents (e.g. Doubao/Coze/CI) so users still inspect a visual draft + QA preview alongside `repro_config.json`.
    """
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    qa_dir = out_root / "_qa_previews"
    qa_dir.mkdir(parents=True, exist_ok=True)

    base_st = (
        dict(fig_spec.theme)
        if isinstance(getattr(fig_spec, "theme", None), dict) and fig_spec.theme
        else load_style(getattr(fig_spec, "style_preset", None))
    )
    st = {**base_st, **style} if isinstance(style, dict) else base_st
    font_fam = str(st.get("font_family") or "Times New Roman").strip()
    is_sans = any(tok in font_fam.lower() for tok in ("arial", "helvetica", "calibri", "sans"))
    so_dict = st.get("style_overrides") if isinstance(st.get("style_overrides"), dict) else {}
    axes_so = so_dict.get("axes") if isinstance(so_dict.get("axes"), dict) else {}
    raw_frame = None
    if isinstance(style, dict):
        s_so = style.get("style_overrides") if isinstance(style.get("style_overrides"), dict) else {}
        s_axes = s_so.get("axes") if isinstance(s_so.get("axes"), dict) else {}
        raw_frame = (
            style.get("axis_frame")
            or style.get("frame_style")
            or s_axes.get("frame")
            or s_axes.get("axis_frame")
            or s_so.get("axis_frame")
        )
    if not raw_frame:
        raw_frame = (
            st.get("axis_frame")
            or axes_so.get("frame")
            or axes_so.get("axis_frame")
            or so_dict.get("axis_frame")
            or st.get("frame_style")
            or (getattr(fig_spec, "meta", None) or {}).get("axis_frame")
            or ot.UNIFIED_SPEC.get("axis_frame", "box")
        )
    frame_tok = str(raw_frame).strip().lower()
    frame_style = "open_l" if frame_tok in ("open_l", "l_frame", "open", "l") else "box"
    palette = list(st.get("series_palette") or st.get("palette") or _DEFAULT_OFFLINE_PALETTE)
    if not palette:
        palette = list(_DEFAULT_OFFLINE_PALETTE)

    exp_d = dict(export_spec) if isinstance(export_spec, dict) else {}
    dpi_raw = exp_d.get("dpi") or 300
    try:
        preview_dpi = max(150, min(300, int(round(float(dpi_raw)))))
    except (TypeError, ValueError):
        preview_dpi = 300

    panels = list(getattr(fig_spec, "panels", []) or [])
    if not panels:
        raise ValueError("render_figure_spec_offline_preview requires a FigureSpec with at least one panel.")

    # Resolve grid geometry
    nrows = max(int(getattr(p, "row", 0)) + max(1, int(getattr(p, "row_span", 1))) for p in panels)
    ncols = max(int(getattr(p, "col", 0)) + max(1, int(getattr(p, "col_span", 1))) for p in panels)
    if nrows == 1 and ncols == 1 and len(panels) > 1:
        ncols = min(2, len(panels))
        nrows = int(math.ceil(len(panels) / float(ncols)))
        auto_grid = True
    else:
        auto_grid = False

    # Resolve physical figure size (inches)
    fig_w_in: Optional[float] = None
    fig_h_in: Optional[float] = None
    if layout_plan is not None:
        pw = getattr(layout_plan, "page_w_in", None)
        ph = getattr(layout_plan, "page_h_in", None)
        if pw and ph and float(pw) > 0 and float(ph) > 0:
            fig_w_in, fig_h_in = float(pw), float(ph)
    if fig_w_in is None:
        w_mm = exp_d.get("target_width_mm") or st.get("width_mm")
        if w_mm is not None and float(w_mm) > 0:
            fig_w_in = float(w_mm) / 25.4
        else:
            fig_w_in = 3.5 * ncols if ncols > 1 else 5.2
    fig_w_in = max(3.2, min(12.5, fig_w_in))
    if fig_h_in is None:
        h_mm = st.get("height_mm")
        if h_mm is not None and float(h_mm) > 0 and st.get("width_mm"):
            fig_h_in = fig_w_in * (float(h_mm) / max(1.0, float(st["width_mm"])))
        else:
            fig_h_in = fig_w_in * (0.72 * nrows / max(1.0, float(ncols)))
    fig_h_in = max(2.6, min(11.0, fig_h_in))

    font_scale = max(0.72, min(1.08, fig_w_in / 6.2))
    raw_prev_tdir = (
        (style.get("tick_direction") if isinstance(style, dict) else None)
        or st.get("tick_direction")
        or axes_so.get("tick_direction")
        or "in"
    )
    prev_tdir, prev_maj, prev_min = _resolve_mpl_tick_params(
        raw_prev_tdir,
        4.2 * font_scale,
        2.4 * font_scale,
    )
    raw_prev_fw = str(
        (style.get("font_weight") if isinstance(style, dict) else None)
        or st.get("font_weight")
        or ("normal" if is_sans else "bold")
    ).strip().lower()
    prev_fw = "normal" if raw_prev_fw in ("regular", "normal") else "bold"
    rc_override: Dict[str, Any] = {
        "font.family": "sans-serif" if is_sans else "serif",
        "font.sans-serif": [font_fam, "Arial", "DejaVu Sans", "Microsoft YaHei"],
        "font.serif": [font_fam, "Times New Roman", "DejaVu Serif", "SimSun"],
        "axes.unicode_minus": False,
        "mathtext.fontset": "dejavusans" if is_sans else "stix",
        "mathtext.default": "regular",
        "axes.linewidth": max(0.85, min(1.6, 1.15 * font_scale)),
        "axes.labelsize": 10.5 * font_scale,
        "axes.labelweight": prev_fw,
        "xtick.labelsize": 9.0 * font_scale,
        "ytick.labelsize": 9.0 * font_scale,
        "xtick.direction": prev_tdir,
        "ytick.direction": prev_tdir,
        "xtick.major.size": prev_maj,
        "ytick.major.size": prev_maj,
        "xtick.minor.size": prev_min,
        "ytick.minor.size": prev_min,
        "xtick.major.width": max(0.8, 1.0 * font_scale),
        "ytick.major.width": max(0.8, 1.0 * font_scale),
        "legend.fontsize": 8.5 * font_scale,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
    }

    safe_stem = str(stem or getattr(fig_spec, "title", "") or f"SciOrigin_{getattr(fig_spec, 'mode', 'preview')}").strip()
    safe_stem = "".join(ch if (ch.isalnum() or ch in ("_", "-", ".")) else "_" for ch in safe_stem).strip("._") or "SciOrigin_preview"
    png_path = out_root / f"{safe_stem}_offline_preview.png"
    qa_path = qa_dir / f"{safe_stem}_preview.jpg"

    typography = so_dict.get("typography") or {}
    if typography.get("tick_label_pt"):
        rc_override["xtick.labelsize"] = rc_override["ytick.labelsize"] = float(typography["tick_label_pt"])
    if typography.get("legend_pt"):
        rc_override["legend.fontsize"] = float(typography["legend_pt"])
    with plt.rc_context(rc_override):
        fig = plt.figure(figsize=(fig_w_in, fig_h_in), facecolor="white", constrained_layout=True)
        lay_obj = getattr(fig_spec, "layout", None)
        w_rats = getattr(fig_spec, "width_ratios", None) or (getattr(lay_obj, "width_ratios", None) if lay_obj is not None else None)
        h_rats = getattr(fig_spec, "height_ratios", None) or (getattr(lay_obj, "height_ratios", None) if lay_obj is not None else None)
        gs_kw: Dict[str, Any] = {}
        if w_rats and len(w_rats) == ncols:
            gs_kw["width_ratios"] = list(w_rats)
        if h_rats and len(h_rats) == nrows:
            gs_kw["height_ratios"] = list(h_rats)
        gs = fig.add_gridspec(nrows=nrows, ncols=ncols, **gs_kw)
        placements_by_pid = {
            str(pl_i.panel_id): pl_i
            for pl_i in (getattr(layout_plan, "placements", None) or [])
        } if layout_plan is not None else {}

        qa_axes = []
        for p_idx, panel in enumerate(panels):
            if auto_grid:
                r0, c0, rs, cs = p_idx // ncols, p_idx % ncols, 1, 1
            else:
                r0 = int(getattr(panel, "row", 0))
                c0 = int(getattr(panel, "col", 0))
                rs = max(1, int(getattr(panel, "row_span", 1)))
                cs = max(1, int(getattr(panel, "col_span", 1)))
            coord = str(getattr(panel, "coord", "cartesian") or "cartesian").strip().lower()
            if coord == "3d_surface":
                subplot_kw: Dict[str, Any] = {"projection": "3d"}
            elif coord in ("polar", "radar"):
                subplot_kw = {"projection": "polar"}
            else:
                subplot_kw = {}
            x_spec_pre = getattr(panel, "x_axis", None)
            y1_spec_pre = getattr(panel, "y1_axis", None)
            x_breaks = list(getattr(x_spec_pre, "breaks", None) or []) if coord == "cartesian" else []
            y_breaks = list(getattr(y1_spec_pre, "breaks", None) or []) if coord == "cartesian" else []
            ax_brk: Optional[plt.Axes] = None
            ax_brk_quads: Dict[str, plt.Axes] = {}
            brk_axis: Optional[str] = None
            brk_spec: Optional[Dict[str, Any]] = None
            brk_spec_y: Optional[Dict[str, Any]] = None

            if x_breaks and y_breaks:
                bx0, by0 = x_breaks[0], y_breaks[0]
                x_pct = max(15.0, min(85.0, float(bx0.get("position_pct", 50.0))))
                y_pct = max(15.0, min(85.0, float(by0.get("position_pct", 50.0))))
                sub_gs = gs[r0 : r0 + rs, c0 : c0 + cs].subgridspec(
                    2,
                    2,
                    width_ratios=[x_pct, 100.0 - x_pct],
                    height_ratios=[100.0 - y_pct, y_pct],
                    wspace=0.07,
                    hspace=0.08,
                )
                ax_tl = fig.add_subplot(sub_gs[0, 0])
                ax_tr = fig.add_subplot(sub_gs[0, 1], sharey=ax_tl)
                ax = fig.add_subplot(sub_gs[1, 0], sharex=ax_tl)
                ax_br = fig.add_subplot(sub_gs[1, 1], sharex=ax_tr, sharey=ax)
                ax_brk = ax_br
                ax_brk_quads = {"tl": ax_tl, "tr": ax_tr, "bl": ax, "br": ax_br}
                brk_axis = "xy"
                brk_spec = bx0
                brk_spec_y = by0
            elif x_breaks:
                b0 = x_breaks[0]
                pos_pct = max(15.0, min(85.0, float(b0.get("position_pct", 50.0))))
                sub_gs = gs[r0 : r0 + rs, c0 : c0 + cs].subgridspec(
                    1, 2, width_ratios=[pos_pct, 100.0 - pos_pct], wspace=0.07
                )
                ax = fig.add_subplot(sub_gs[0, 0])
                ax_brk = fig.add_subplot(sub_gs[0, 1], sharey=ax)
                brk_axis = "x"
                brk_spec = b0
            elif y_breaks:
                b0 = y_breaks[0]
                pos_pct = max(15.0, min(85.0, float(b0.get("position_pct", 50.0))))
                sub_gs = gs[r0 : r0 + rs, c0 : c0 + cs].subgridspec(
                    2, 1, height_ratios=[100.0 - pos_pct, pos_pct], hspace=0.08
                )
                ax_brk = fig.add_subplot(sub_gs[0, 0])
                ax = fig.add_subplot(sub_gs[1, 0], sharex=ax_brk)
                brk_axis = "y"
                brk_spec = b0
            else:
                ax = fig.add_subplot(gs[r0 : r0 + rs, c0 : c0 + cs], **subplot_kw)
            ax2: Optional[plt.Axes] = None
            has_y2 = getattr(panel, "y2_axis", None) is not None or any(
                str(getattr(ly, "y_axis", "y1")).lower() == "y2" for ly in (getattr(panel, "layers", []) or [])
            )
            if has_y2 and coord == "cartesian" and ax_brk is None:
                ax2 = ax.twinx()

            color_idx = 0
            legend_handles: List[Any] = []
            legend_labels: List[str] = []
            x_cat_labels: Optional[List[str]] = None
            has_bar_layer = False
            qa_plots = []

            # Dedicated ternary simplex frame setup
            if coord == "ternary":
                h_tri = math.sqrt(3.0) / 2.0
                ax.plot([0.0, 1.0, 0.5, 0.0], [0.0, 0.0, h_tri, 0.0], color="#1F2937", linewidth=1.2, zorder=2)
                for frac in (0.2, 0.4, 0.6, 0.8):
                    ax.plot([0.5 * frac, 1.0 - 0.5 * frac], [h_tri * frac, h_tri * frac], color="#E5E7EB", lw=0.6, zorder=1)
                    ax.plot([frac, 0.5 * frac], [0.0, h_tri * frac], color="#E5E7EB", lw=0.6, zorder=1)
                    ax.plot([1.0 - frac, 1.0 - 0.5 * frac], [0.0, h_tri * frac], color="#E5E7EB", lw=0.6, zorder=1)
                comp_lbls = list((getattr(panel, "meta", None) or {}).get("component_labels") or [])
                if len(comp_lbls) < 3:
                    comp_lbls = [
                        str(getattr(getattr(panel, "x_axis", None), "label", "A") or "A"),
                        str(getattr(getattr(panel, "y1_axis", None), "label", "B") or "B"),
                        str(getattr(getattr(panel, "z_axis", None), "label", "C") or "C"),
                    ]
                ax.text(0.5, h_tri + 0.04, _clean_mpl_text(comp_lbls[0]), ha="center", va="bottom", fontweight="bold")
                ax.text(-0.04, -0.03, _clean_mpl_text(comp_lbls[1]), ha="right", va="top", fontweight="bold")
                ax.text(1.04, -0.03, _clean_mpl_text(comp_lbls[2]), ha="left", va="top", fontweight="bold")
                ax.set_xlim(-0.14, 1.14)
                ax.set_ylim(-0.12, h_tri + 0.14)
                ax.set_aspect("equal", adjustable="box")
                ax.axis("off")

            for ly in getattr(panel, "layers", []) or []:
                mark = str(getattr(ly, "mark", "line_scatter") or "line_scatter").strip().lower()
                if mark in ("bar_grouped_gradient", "bar_stacked", "bar_stacked_100pct", "bar_dot_error"):
                    has_bar_layer = True
                target_ax = ax2 if (ax2 is not None and str(getattr(ly, "y_axis", "y1")).lower() == "y2") else ax
                ly_series = list(getattr(ly, "series", []) or [])
                ly_palette = list(getattr(ly, "palette_colors", []) or [])

                if mark == "ternary_scatter" or coord == "ternary":
                    h_tri = math.sqrt(3.0) / 2.0
                    for s_i, s in enumerate(ly_series):
                        c_hex = s.color or (ly_palette[s_i % len(ly_palette)] if ly_palette else palette[color_idx % len(palette)])
                        color_idx += 1
                        s_meta = getattr(s, "meta", None) or {}
                        a_raw = s_meta.get("ternary_a") if s_meta.get("ternary_a") is not None else getattr(s, "x", None)
                        b_raw = s_meta.get("ternary_b") if s_meta.get("ternary_b") is not None else getattr(s, "y", None)
                        c_raw = s_meta.get("ternary_c")
                        if a_raw is None or b_raw is None:
                            continue
                        a_arr = np.asarray(a_raw, dtype=float)
                        b_arr = np.asarray(b_raw, dtype=float)
                        if c_raw is not None:
                            c_arr = np.asarray(c_raw, dtype=float)
                        else:
                            tot_guess = 100.0 if float(np.nanmax(a_arr + b_arr)) > 1.5 else 1.0
                            c_arr = np.maximum(0.0, tot_guess - a_arr - b_arr)
                        denom = np.where((a_arr + b_arr + c_arr) > 0, a_arr + b_arr + c_arr, 1.0)
                        fa, fc = a_arr / denom, c_arr / denom
                        px = 0.5 * fa + fc
                        py = h_tri * fa
                        mk_s, is_open = _resolve_offline_marker(getattr(s, "marker_style", "circle_solid"))
                        ms = max(3.5, min(7.0, float(getattr(s, "marker_size_pt", 6.0) or 6.0) * 0.8))
                        h = target_ax.scatter(
                            px,
                            py,
                            s=ms * ms,
                            marker=mk_s or "o",
                            facecolors=("white" if is_open else c_hex),
                            edgecolors=c_hex,
                            linewidths=1.1,
                            label=s.name,
                            zorder=4,
                        )
                        legend_handles.append(h)
                        legend_labels.append(s.name)
                    continue

                if coord in ("polar", "radar") or mark == "polar_line":
                    if coord == "radar":
                        cats_r = list(
                            (getattr(panel, "meta", None) or {}).get("categories")
                            or getattr(ly, "categories", None)
                            or (getattr(ly_series[0], "x", None) if ly_series else [])
                            or []
                        )
                        n_spokes = max(3, len(cats_r))
                        angles = np.linspace(0.0, 2.0 * np.pi, n_spokes, endpoint=False)
                        angles_c = np.append(angles, angles[0])
                        for s_i, s in enumerate(ly_series):
                            c_hex = s.color or (ly_palette[s_i % len(ly_palette)] if ly_palette else palette[color_idx % len(palette)])
                            color_idx += 1
                            yv = np.asarray(getattr(s, "y", None) or [], dtype=float)
                            if yv.size != n_spokes:
                                continue
                            yv_c = np.append(yv, yv[0])
                            mk_s, is_open = _resolve_offline_marker(getattr(s, "marker_style", "circle_solid"))
                            lw = max(1.0, min(2.4, float(getattr(s, "line_width_pt", 2.0) or 2.0) * 0.65))
                            (h,) = target_ax.plot(
                                angles_c,
                                yv_c,
                                color=c_hex,
                                linewidth=lw,
                                marker=mk_s or "o",
                                markersize=4.5,
                                markerfacecolor=("white" if is_open else c_hex),
                                label=s.name,
                            )
                            target_ax.fill(angles_c, yv_c, color=c_hex, alpha=float(getattr(s, "fill_alpha", None) or 0.15))
                            legend_handles.append(h)
                            legend_labels.append(s.name)
                        if cats_r:
                            target_ax.set_xticks(angles)
                            target_ax.set_xticklabels([str(c) for c in cats_r])
                    else:
                        for s_i, s in enumerate(ly_series):
                            c_hex = s.color or (ly_palette[s_i % len(ly_palette)] if ly_palette else palette[color_idx % len(palette)])
                            color_idx += 1
                            s_meta = getattr(s, "meta", None) or {}
                            th_raw = s_meta.get("theta_deg") if s_meta.get("theta_deg") is not None else getattr(s, "x", None)
                            rv_raw = getattr(s, "y", None)
                            if th_raw is None or rv_raw is None:
                                continue
                            th_rad = np.deg2rad(np.asarray(th_raw, dtype=float))
                            rv = np.asarray(rv_raw, dtype=float)
                            ls = _OFFLINE_LINESTYLE_MAP.get(str(getattr(s, "line_style", "solid")).lower(), "-")
                            mk_s, is_open = _resolve_offline_marker(getattr(s, "marker_style", "none"))
                            lw = max(1.0, min(2.4, float(getattr(s, "line_width_pt", 2.0) or 2.0) * 0.65))
                            (h,) = target_ax.plot(
                                th_rad,
                                rv,
                                color=c_hex,
                                linestyle=ls,
                                linewidth=lw,
                                marker=mk_s,
                                markersize=4.5,
                                markerfacecolor=("white" if is_open else c_hex),
                                label=s.name,
                            )
                            legend_handles.append(h)
                            legend_labels.append(s.name)
                    y1_p = getattr(panel, "y1_axis", None)
                    if y1_p is not None and getattr(y1_p, "limits", None) is not None:
                        target_ax.set_ylim(float(y1_p.limits[0]), float(y1_p.limits[1]))
                    continue

                if mark == "vector_quiver":
                    for s_i, s in enumerate(ly_series):
                        c_hex = s.color or (ly_palette[s_i % len(ly_palette)] if ly_palette else palette[color_idx % len(palette)])
                        color_idx += 1
                        s_meta = getattr(s, "meta", None) or {}
                        xv = np.asarray(getattr(s, "x", None) or [], dtype=float)
                        yv = np.asarray(getattr(s, "y", None) or [], dtype=float)
                        u_raw = s_meta.get("u")
                        v_raw = s_meta.get("v")
                        if xv.size == 0 or yv.size == 0 or u_raw is None or v_raw is None:
                            continue
                        u_arr = np.asarray(u_raw, dtype=float)
                        v_arr = np.asarray(v_raw, dtype=float)
                        h = target_ax.quiver(xv, yv, u_arr, v_arr, color=c_hex, angles="xy", zorder=5)
                        legend_handles.append(h)
                        legend_labels.append(s.name)
                    continue

                if mark in ("surface_4d", "waterfall_3d") or coord == "3d_surface":
                    s0 = ly_series[0] if ly_series else None
                    mz = getattr(s0, "matrix_z", None) if s0 is not None else None
                    if s0 is not None and mz is not None:
                        z_arr = np.asarray(mz, dtype=float)
                        mx = np.asarray(getattr(s0, "matrix_x", None) or np.arange(z_arr.shape[1]), dtype=float)
                        my = np.asarray(getattr(s0, "matrix_y", None) or np.arange(z_arr.shape[0]), dtype=float)
                        Xg, Yg = np.meshgrid(mx, my)
                        mc_raw = (getattr(s0, "meta", None) or {}).get("matrix_c")
                        c_arr = np.asarray(mc_raw, dtype=float) if mc_raw is not None else z_arr
                        c_lo, c_hi = float(np.nanmin(c_arr)), float(np.nanmax(c_arr))
                        norm_c = plt.Normalize(vmin=c_lo, vmax=(c_hi if c_hi > c_lo else c_lo + 1.0))
                        cmap_mpl = plt.get_cmap("viridis")
                        facecolors = cmap_mpl(norm_c(c_arr))
                        target_ax.plot_surface(Xg, Yg, z_arr, facecolors=facecolors, linewidth=0.25, antialiased=True)
                        sm = plt.cm.ScalarMappable(cmap=cmap_mpl, norm=norm_c)
                        sm.set_array([])
                        cb3 = fig.colorbar(sm, ax=target_ax, pad=0.08, shrink=0.72)
                        c_lbl = (getattr(s0, "meta", None) or {}).get("c_label") or _fmt_axis_label(getattr(panel, "z_axis", None))
                        if c_lbl:
                            cb3.set_label(str(c_lbl))
                        z_lbl3 = _fmt_axis_label(getattr(panel, "z_axis", None))
                        if z_lbl3 and hasattr(target_ax, "set_zlabel"):
                            target_ax.set_zlabel(z_lbl3)
                    continue

                if mark == "ridge_joyplot":
                    for s_i, s in enumerate(ly_series):
                        xv = np.asarray(getattr(s, "x", None) or [], dtype=float)
                        yv = np.asarray(getattr(s, "y", None) or [], dtype=float)
                        by = float((getattr(s, "meta", None) or {}).get("baseline_y", 0.0))
                        if xv.size == 0 or yv.size != xv.size:
                            continue
                        c_hex = s.color or palette[s_i % len(palette)]
                        alpha_r = float(getattr(s, "fill_alpha", None) or 0.80)
                        target_ax.fill_between(xv, by, yv, color="white", alpha=1.0, zorder=2 + 2 * s_i)
                        target_ax.fill_between(xv, by, yv, color=c_hex, alpha=alpha_r, zorder=2 + 2 * s_i + 1)
                        target_ax.plot(xv, yv, color="#1E293B", linewidth=1.1, zorder=2 + 2 * s_i + 1)
                    cats_rj = list(getattr(ly, "categories", None) or [])
                    if cats_rj:
                        target_ax.set_yticks([float(i + 1) for i in range(len(cats_rj))])
                        target_ax.set_yticklabels([str(c) for c in cats_rj])
                    continue

                if mark == "bubble_4d":
                    s0 = ly_series[0] if ly_series else None
                    if s0 is not None:
                        s_meta = getattr(s0, "meta", None) or {}
                        xv = np.asarray(getattr(s0, "x", None) or [], dtype=float)
                        yv = np.asarray(getattr(s0, "y", None) or [], dtype=float)
                        sz_a = np.asarray(s_meta.get("sizes") or np.ones_like(xv), dtype=float)
                        c_a = np.asarray(s_meta.get("color_values") or np.arange(len(xv)), dtype=float)
                        if xv.size > 0 and yv.size == xv.size:
                            s_min, s_max = float(np.min(sz_a)), float(np.max(sz_a))
                            s_norm = (sz_a - s_min) / max(s_max - s_min, 1e-12)
                            areas = (6.0 + 18.0 * np.sqrt(np.clip(s_norm, 0.0, 1.0))) ** 2
                            sc = target_ax.scatter(xv, yv, s=areas, c=c_a, cmap="viridis", alpha=0.82, edgecolors="#1E293B", linewidths=0.7, zorder=5)
                            cb_b = fig.colorbar(sc, ax=target_ax, pad=0.02, fraction=0.048)
                            z_lbl_b = str(s_meta.get("c_label") or _fmt_axis_label(getattr(panel, "z_axis", None)) or "")
                            if z_lbl_b:
                                cb_b.set_label(z_lbl_b)
                    cats_b = list(getattr(ly, "categories", None) or [])
                    if cats_b:
                        target_ax.set_yticks([float(i + 1) for i in range(len(cats_b))])
                        target_ax.set_yticklabels([str(c) for c in cats_b])
                    continue

                if mark == "dumbbell_slope" and ly_series:
                    s0 = ly_series[0]
                    s_meta = getattr(s0, "meta", None) or {}
                    var_d = str(s_meta.get("variant") or "dumbbell").lower()
                    xv = np.asarray(getattr(s0, "x", None) or [], dtype=float)
                    yv = np.asarray(getattr(s0, "y", None) or np.arange(1, len(xv) + 1), dtype=float)
                    if var_d == "lollipop":
                        bv = float(s_meta.get("baseline", 0.0))
                        pos_c = s_meta.get("positive_color", "#D84B5C")
                        neg_c = s_meta.get("negative_color", "#2B6CB0")
                        for xi, yi in zip(xv, yv):
                            col_i = pos_c if xi >= bv else neg_c
                            target_ax.hlines(yi, bv, xi, color=col_i, linewidth=1.6, zorder=3)
                            target_ax.scatter([xi], [yi], color=col_i, s=42, zorder=4)
                    else:
                        x_aft = np.asarray(s_meta.get("x_after") or (getattr(ly_series[1], "x", None) if len(ly_series) > 1 else xv), dtype=float)
                        c_b = s0.color or "#2B6CB0"
                        c_a = (ly_series[1].color if len(ly_series) > 1 else None) or "#D84B5C"
                        target_ax.hlines(yv, xv, x_aft, color="#64748B", linewidth=1.5, zorder=3)
                        hb = target_ax.scatter(xv, yv, color=c_b, s=44, label=s0.name, zorder=4)
                        legend_handles.append(hb)
                        legend_labels.append(s0.name)
                        if len(ly_series) > 1:
                            ha = target_ax.scatter(x_aft, yv, color=c_a, s=44, label=ly_series[1].name, zorder=4)
                            legend_handles.append(ha)
                            legend_labels.append(ly_series[1].name)
                    cats_d = list(getattr(ly, "categories", None) or [])
                    if cats_d:
                        target_ax.set_yticks([float(i + 1) for i in range(len(cats_d))])
                        target_ax.set_yticklabels([str(c) for c in cats_d])
                    continue

                if mark == "forest_ci":
                    for s_i, s in enumerate(ly_series):
                        s_meta = getattr(s, "meta", None) or {}
                        xv = np.asarray(getattr(s, "x", None) or [], dtype=float)
                        yv = np.asarray(getattr(s, "y", None) or np.arange(1, len(xv) + 1), dtype=float)
                        if xv.size == 0:
                            continue
                        ci_lo = s_meta.get("ci_low")
                        ci_hi = s_meta.get("ci_high")
                        item_names = list(s_meta.get("item_names") or getattr(ly, "categories", None) or [])
                        item_colors = list(s_meta.get("item_colors") or ly_palette or [])
                        for idx_f in range(len(xv)):
                            fc = item_colors[idx_f % len(item_colors)] if item_colors else (s.color or palette[idx_f % len(palette)])
                            if ci_lo is not None and ci_hi is not None and idx_f < len(ci_lo) and idx_f < len(ci_hi):
                                err_l = max(0.0, float(xv[idx_f]) - float(ci_lo[idx_f]))
                                err_r = max(0.0, float(ci_hi[idx_f]) - float(xv[idx_f]))
                                target_ax.errorbar(
                                    [float(xv[idx_f])],
                                    [float(yv[idx_f])],
                                    xerr=[[err_l], [err_r]],
                                    fmt="o",
                                    color=fc,
                                    ecolor=fc,
                                    elinewidth=1.2,
                                    capsize=3.0,
                                    markersize=5.5,
                                    zorder=4,
                                )
                            else:
                                target_ax.scatter([float(xv[idx_f])], [float(yv[idx_f])], color=fc, s=30, zorder=4)
                        if item_names and len(item_names) == len(yv):
                            target_ax.set_yticks(yv)
                            target_ax.set_yticklabels([str(nm) for nm in item_names])
                    continue

                if mark in ("contour_pseudocolor", "matrix_heatmap"):
                    s0 = ly_series[0] if ly_series else None
                    mz = getattr(s0, "matrix_z", None) if s0 is not None else None
                    if mz is not None:
                        z_arr = np.asarray(mz, dtype=float)
                        mx = getattr(s0, "matrix_x", None)
                        my = getattr(s0, "matrix_y", None)
                        if mark == "contour_pseudocolor" and mx is not None and my is not None:
                            try:
                                im = target_ax.contourf(
                                    np.asarray(mx, dtype=float),
                                    np.asarray(my, dtype=float),
                                    z_arr,
                                    levels=max(8, min(32, int(getattr(ly, "z_levels_count", 20) or 20))),
                                    cmap="viridis",
                                )
                            except Exception:
                                im = target_ax.imshow(z_arr, aspect="auto", origin="lower", cmap="viridis")
                        else:
                            from matplotlib.colors import LinearSegmentedColormap
                            hm_stops = list(getattr(ly, "palette_colors", None) or [])
                            if not hm_stops and getattr(ly, "color_scheme", None):
                                try:
                                    hm_stops = ot.get_scheme_color_stops(str(ly.color_scheme))
                                except Exception:
                                    hm_stops = []
                            hm_cmap = (
                                LinearSegmentedColormap.from_list("so_hm", hm_stops, N=256)
                                if len(hm_stops) >= 2
                                else "viridis"
                            )
                            z_ax_hm = getattr(panel, "z_axis", None)
                            z_lim_hm = getattr(z_ax_hm, "limits", None) if z_ax_hm is not None else None
                            vmin_hm = float(min(z_lim_hm)) if z_lim_hm is not None else None
                            vmax_hm = float(max(z_lim_hm)) if z_lim_hm is not None else None
                            im = target_ax.imshow(
                                z_arr, aspect="auto", origin="upper", cmap=hm_cmap, vmin=vmin_hm, vmax=vmax_hm
                            )
                            if mx is not None and len(mx) == z_arr.shape[1]:
                                target_ax.set_xticks(range(len(mx)))
                                target_ax.set_xticklabels([_clean_mpl_text(str(v)) for v in mx], rotation=30, ha="right")
                            if my is not None and len(my) == z_arr.shape[0]:
                                target_ax.set_yticks(range(len(my)))
                                target_ax.set_yticklabels([_clean_mpl_text(str(v)) for v in my])
                            if bool(getattr(ly, "show_value_labels", False) or getattr(s0, "show_value_labels", False)):
                                vfmt_hm = str(getattr(s0, "label_format", None) or getattr(ly, "label_format", None) or getattr(s0, "value_format", None) or "{:.2f}")
                                if not vfmt_hm.startswith("{"):
                                    vfmt_hm = "{:" + vfmt_hm + "}"
                                norm_hm = im.norm
                                cmap_obj = im.cmap
                                cell_fs = max(6.5, min(11.0, 48.0 / max(z_arr.shape[0], z_arr.shape[1], 4)))
                                for r_i in range(z_arr.shape[0]):
                                    for c_i in range(z_arr.shape[1]):
                                        zv_c = float(z_arr[r_i, c_i])
                                        if not math.isfinite(zv_c):
                                            continue
                                        rgba_c = cmap_obj(norm_hm(zv_c))
                                        lum_c = 0.2126 * rgba_c[0] + 0.7152 * rgba_c[1] + 0.0722 * rgba_c[2]
                                        txt_c = "#FFFFFF" if lum_c < 0.45 else "#111111"
                                        try:
                                            txt_s = vfmt_hm.format(zv_c)
                                        except Exception:
                                            txt_s = f"{zv_c:.2f}"
                                        target_ax.text(c_i, r_i, txt_s, ha="center", va="center", color=txt_c, fontsize=cell_fs)
                        cb = fig.colorbar(im, ax=target_ax, pad=0.02, fraction=0.048)
                        z_lbl = _fmt_axis_label(getattr(panel, "z_axis", None))
                        if z_lbl:
                            cb.set_label(z_lbl)
                    continue

                if mark in ("bar_grouped_gradient", "bar_stacked", "bar_stacked_100pct", "bar_dot_error"):
                    cats = list(getattr(ly, "categories", None) or (getattr(ly_series[0], "x", None) if ly_series else []) or [])
                    max_y_len = max((len(s.y or []) for s in ly_series), default=0)
                    if not cats and max_y_len > 0:
                        cats = [str(i + 1) for i in range(max_y_len)]
                    n_cats = len(cats)
                    x_pos = np.arange(n_cats, dtype=float)
                    x_cat_labels = [str(c) for c in cats]
                    n_s = max(1, len(ly_series))
                    if mark in ("bar_stacked", "bar_stacked_100pct"):
                        y_mat = np.zeros((len(ly_series), n_cats), dtype=float)
                        for s_i, s in enumerate(ly_series):
                            raw_yv = np.asarray(s.y or [], dtype=float)
                            n_copy = min(n_cats, raw_yv.size)
                            if n_copy > 0:
                                y_mat[s_i, :n_copy] = np.nan_to_num(raw_yv[:n_copy], nan=0.0)
                        if mark == "bar_stacked_100pct" and y_mat.size > 0:
                            totals = np.where(np.sum(np.abs(y_mat), axis=0) > 0, np.sum(y_mat, axis=0), 1.0)
                            y_mat = 100.0 * y_mat / totals
                        bdr_lw_mpl = float((st.get("origin_native") or {}).get("bar_border_linewidth_pt", 1.2))
                        st_ec = "#FFFFFF" if bdr_lw_mpl <= 0.01 else "#1F2937"
                        st_lw = 0.6 if bdr_lw_mpl <= 0.01 else 0.7
                        bottom = np.zeros(n_cats, dtype=float)
                        for s_i, s in enumerate(ly_series):
                            c_hex = s.color or (ly_palette[s_i % len(ly_palette)] if ly_palette else palette[color_idx % len(palette)])
                            color_idx += 1
                            yv = y_mat[s_i]
                            bar_c = target_ax.bar(
                                x_pos,
                                yv,
                                width=min(0.75, float(getattr(ly, "bar_width_ratio", 0.62) or 0.62)),
                                bottom=bottom,
                                color=c_hex,
                                edgecolor=st_ec,
                                linewidth=st_lw,
                                label=s.name,
                            )
                            bottom = bottom + yv
                            legend_handles.append(bar_c)
                            legend_labels.append(s.name)
                    else:
                        bdr_lw_mpl = float((st.get("origin_native") or {}).get("bar_border_linewidth_pt", 1.2))
                        grp_ec = "none" if bdr_lw_mpl <= 0.01 else "#1F2937"
                        grp_lw = 0.0 if bdr_lw_mpl <= 0.01 else 0.7
                        total_w = min(0.82, float(getattr(ly, "bar_width_ratio", 0.68) or 0.68))
                        bar_w = total_w / n_s
                        for s_i, s in enumerate(ly_series):
                            c_hex = s.color or (ly_palette[s_i % len(ly_palette)] if ly_palette else palette[color_idx % len(palette)])
                            color_idx += 1
                            yv = np.asarray(s.y or [], dtype=float)
                            n_use = min(n_cats, yv.size)
                            yerr = np.asarray(s.y_err[:n_use], dtype=float) if getattr(s, "y_err", None) is not None else None
                            offset = (s_i - (n_s - 1) / 2.0) * bar_w
                            bar_c = target_ax.bar(
                                x_pos[:n_use] + offset,
                                yv[:n_use],
                                width=bar_w * 0.92,
                                yerr=yerr,
                                capsize=2.5 if yerr is not None else 0.0,
                                color=c_hex,
                                edgecolor=grp_ec,
                                linewidth=grp_lw,
                                error_kw={"elinewidth": 0.9, "ecolor": "#1F2937"},
                                label=s.name,
                            )
                            legend_handles.append(bar_c)
                            legend_labels.append(s.name)
                    continue

                if mark in ("stat_distribution", "stat_box_jitter", "violin_box"):
                    data_groups: List[np.ndarray] = []
                    g_names: List[str] = []
                    g_colors: List[str] = []
                    for s_i, s in enumerate(ly_series):
                        yv = np.asarray(s.y or [], dtype=float)
                        yv = yv[np.isfinite(yv)]
                        if yv.size > 0:
                            data_groups.append(yv)
                            g_names.append(s.name)
                            g_colors.append(
                                s.color or (ly_palette[s_i % len(ly_palette)] if ly_palette else palette[color_idx % len(palette)])
                            )
                            color_idx += 1
                    if data_groups:
                        pos = np.arange(1, len(data_groups) + 1)
                        if mark == "violin_box":
                            vp = target_ax.violinplot(
                                data_groups,
                                positions=pos,
                                widths=0.66,
                                showmeans=False,
                                showmedians=False,
                                showextrema=False,
                            )
                            for body, c_hex in zip(vp["bodies"], g_colors):
                                body.set_facecolor(c_hex)
                                body.set_edgecolor("#1F2937")
                                body.set_linewidth(0.8)
                                body.set_alpha(0.35)
                        bp = target_ax.boxplot(
                            data_groups,
                            positions=pos,
                            widths=(0.18 if mark == "violin_box" else 0.48),
                            patch_artist=True,
                            showfliers=False,
                            medianprops={"color": "#111827", "linewidth": 1.3},
                            boxprops={"linewidth": 0.9, "edgecolor": "#1F2937"},
                            whiskerprops={"linewidth": 0.9, "color": "#1F2937"},
                            capprops={"linewidth": 0.9, "color": "#1F2937"},
                        )
                        for patch, c_hex in zip(bp["boxes"], g_colors):
                            patch.set_facecolor(c_hex)
                            patch.set_alpha(0.65 if mark == "violin_box" else 0.55)
                        rng = np.random.default_rng(42)
                        for p_x, vals, c_hex in zip(pos, data_groups, g_colors):
                            jitter = rng.uniform(-0.10, 0.10, size=vals.size)
                            target_ax.scatter(p_x + jitter, vals, s=14, color=c_hex, edgecolor="white", linewidth=0.4, zorder=4)
                        target_ax.set_xticks(pos)
                        target_ax.set_xticklabels(g_names)
                    continue

                baseline_default_xy: Optional[Tuple[np.ndarray, np.ndarray]] = None
                baseline_by_name: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
                baseline_by_group: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
                for _sb in ly_series:
                    if str(getattr(_sb, "role", "") or "").strip().lower() == "baseline" and getattr(_sb, "y", None) is not None:
                        _by = np.asarray(_sb.y, dtype=float)
                        _rx = getattr(_sb, "x", None)
                        if _rx is None:
                            _bx = np.arange(len(_by), dtype=float)
                        else:
                            try:
                                _bx = np.asarray(_rx, dtype=float)
                            except (TypeError, ValueError):
                                _bx = np.arange(len(_rx), dtype=float)
                        if len(_bx) == len(_by) and len(_bx) > 0:
                            _bxy = (_bx, _by)
                            if baseline_default_xy is None:
                                baseline_default_xy = _bxy
                            _bnm = str(getattr(_sb, "name", "") or "").strip().casefold()
                            if _bnm:
                                baseline_by_name[_bnm] = _bxy
                            _bgrp = str(getattr(_sb, "stack_group", None) or "").strip().casefold()
                            if _bgrp:
                                baseline_by_group[_bgrp] = _bxy
                active_baseline_xy: Optional[Tuple[np.ndarray, np.ndarray]] = baseline_default_xy

                for s_i, s in enumerate(ly_series):
                    c_hex = s.color or (ly_palette[s_i % len(ly_palette)] if ly_palette else palette[color_idx % len(palette)])
                    color_idx += 1
                    raw_x = getattr(s, "x", None)
                    raw_y = getattr(s, "y", None)
                    if raw_y is None:
                        continue
                    yv = np.asarray(raw_y, dtype=float)
                    if raw_x is None:
                        xv = np.arange(len(yv), dtype=float)
                    else:
                        try:
                            xv = np.asarray(raw_x, dtype=float)
                        except (TypeError, ValueError):
                            x_cat_labels = [str(v) for v in raw_x]
                            xv = np.arange(len(raw_x), dtype=float)
                    is_baseline_role = str(getattr(s, "role", "") or "").strip().lower() == "baseline"
                    if is_baseline_role and len(xv) == len(yv) and len(xv) > 0:
                        active_baseline_xy = (xv, yv)
                    ls = _OFFLINE_LINESTYLE_MAP.get(str(getattr(s, "line_style", "solid")).lower(), "-")
                    mk_s, is_open = _resolve_offline_marker(getattr(s, "marker_style", "none"))
                    lw = max(0.9, min(2.4, float(getattr(s, "line_width_pt", 2.0) or 2.0) * 0.65))
                    ms = max(3.0, min(6.5, float(getattr(s, "marker_size_pt", 5.0) or 5.0) * 0.72))

                    raw_stride = getattr(s, "marker_every", None)
                    if raw_stride is None:
                        raw_stride = getattr(ly, "marker_every", None)
                    stride = (
                        int(raw_stride)
                        if isinstance(raw_stride, int) and not isinstance(raw_stride, bool) and raw_stride > 1
                        else None
                    )

                    y_err_arr = np.asarray(s.y_err, dtype=float) if getattr(s, "y_err", None) is not None else None
                    y_low_arr = np.asarray(s.y_low, dtype=float) if getattr(s, "y_low", None) is not None else None
                    y_high_arr = np.asarray(s.y_high, dtype=float) if getattr(s, "y_high", None) is not None else None

                    raw_bbr = getattr(s, "break_before_rows", None)
                    if raw_bbr and len(xv) == len(yv) and len(xv) >= 2:
                        bset = {int(b) for b in raw_bbr if 0 < int(b) < len(xv)}
                        if bset:
                            def _ins_nan(arr_in: np.ndarray) -> np.ndarray:
                                out_seg: List[float] = []
                                for idx_pt in range(len(arr_in)):
                                    if idx_pt in bset:
                                        out_seg.append(float("nan"))
                                    out_seg.append(float(arr_in[idx_pt]))
                                return np.asarray(out_seg, dtype=float)

                            orig_n = len(xv)
                            xv = _ins_nan(xv)
                            yv = _ins_nan(yv)
                            if y_err_arr is not None and len(y_err_arr) == orig_n:
                                y_err_arr = _ins_nan(y_err_arr)
                            if y_low_arr is not None and len(y_low_arr) == orig_n:
                                y_low_arr = _ins_nan(y_low_arr)
                            if y_high_arr is not None and len(y_high_arr) == orig_n:
                                y_high_arr = _ins_nan(y_high_arr)

                    if y_low_arr is not None and y_high_arr is not None:
                        target_ax.fill_between(
                            xv,
                            y_low_arr,
                            y_high_arr,
                            color=c_hex,
                            alpha=float(getattr(s, "fill_alpha", None) or 0.18),
                            linewidth=0.0,
                        )

                    has_line_offline = (mark != "scatter") and (ls != "None")
                    raw_fill_alpha_s = getattr(s, "fill_alpha", None)
                    has_pos_fill_alpha = raw_fill_alpha_s is not None and float(raw_fill_alpha_s) > 0.0
                    want_fill_base_s = bool(getattr(s, "fill_to_baseline", False))
                    if (
                        (want_fill_base_s or has_pos_fill_alpha)
                        and (not is_baseline_role)
                        and has_line_offline
                        and not (y_low_arr is not None and y_high_arr is not None)
                    ):
                        fill_ax_s = str(getattr(s, "fill_axis", None) or "y").strip().lower()
                        eff_fa_s = float(raw_fill_alpha_s) if has_pos_fill_alpha else 0.22
                        if fill_ax_s == "x":
                            fb_x = float(getattr(s, "fill_baseline", None) if getattr(s, "fill_baseline", None) is not None else 0.0)
                            target_ax.fill_betweenx(
                                yv,
                                fb_x,
                                xv,
                                color=c_hex,
                                alpha=eff_fa_s,
                                linewidth=0.0,
                            )
                        else:
                            # Mirror origin_renderer.py baseline priority:
                            # baseline_ref -> explicit fill_baseline scalar -> stack_group -> active_baseline -> 0.0
                            y_base_arg: Any = 0.0
                            eff_base_curve: Optional[Tuple[np.ndarray, np.ndarray]] = None
                            if want_fill_base_s:
                                b_ref_tok = str(getattr(s, "baseline_ref", None) or "").strip().casefold()
                                s_grp_tok = str(getattr(s, "stack_group", None) or "").strip().casefold()
                                if b_ref_tok and b_ref_tok in baseline_by_name:
                                    eff_base_curve = baseline_by_name[b_ref_tok]
                                elif getattr(s, "fill_baseline", None) is not None:
                                    y_base_arg = float(getattr(s, "fill_baseline"))
                                elif s_grp_tok and s_grp_tok in baseline_by_group:
                                    eff_base_curve = baseline_by_group[s_grp_tok]
                                elif active_baseline_xy is not None:
                                    eff_base_curve = active_baseline_xy
                            elif getattr(s, "fill_baseline", None) is not None:
                                y_base_arg = float(getattr(s, "fill_baseline"))

                            if eff_base_curve is not None:
                                bx_c, by_c = eff_base_curve
                                bx_fin = bx_c[np.isfinite(bx_c)]
                                bx_span = float(np.max(bx_fin) - np.min(bx_fin)) if bx_fin.size else 0.0
                                bx_mag = float(np.max(np.abs(bx_fin))) if bx_fin.size else 0.0
                                x_eq_tol = max(1e-12 * bx_span, 1e-14 * bx_mag) if bx_span > 0.0 else 0.0
                                same_grid = (
                                    len(bx_c) == len(xv)
                                    and bool(np.array_equal(np.isfinite(bx_c), np.isfinite(xv)))
                                    and (
                                        (not bool(np.any(np.isfinite(bx_c))))
                                        or float(np.max(np.abs(bx_c[np.isfinite(bx_c)] - xv[np.isfinite(xv)]))) <= x_eq_tol
                                    )
                                )
                                if same_grid:
                                    y_base_arg = by_c
                                else:
                                    fin_m = np.isfinite(bx_c) & np.isfinite(by_c)
                                    if np.any(fin_m):
                                        bx_f = bx_c[fin_m]
                                        by_f = by_c[fin_m]
                                        ord_b = np.argsort(bx_f)
                                        bx_s = bx_f[ord_b]
                                        by_s = by_f[ord_b]
                                        fin_x = np.isfinite(xv)
                                        interp_b = np.full_like(xv, np.nan, dtype=float)
                                        if np.any(fin_x):
                                            interp_b[fin_x] = np.interp(xv[fin_x], bx_s, by_s)
                                        y_base_arg = interp_b
                            target_ax.fill_between(
                                xv,
                                y_base_arg,
                                yv,
                                color=c_hex,
                                alpha=eff_fa_s,
                                linewidth=0.0,
                            )

                    if mark == "scatter":
                        xv_s = xv[::stride] if stride else xv
                        yv_s = yv[::stride] if stride else yv
                        h = target_ax.scatter(
                            xv_s,
                            yv_s,
                            s=ms * ms * 0.9,
                            facecolors=("white" if is_open else c_hex),
                            edgecolors=c_hex,
                            marker=mk_s or "o",
                            label=s.name,
                            zorder=4,
                        )
                        if y_err_arr is not None:
                            ye_s = y_err_arr[::stride] if stride else y_err_arr
                            target_ax.errorbar(
                                xv_s, yv_s, yerr=ye_s, fmt="none", ecolor=c_hex, elinewidth=0.9, capsize=2.5, zorder=3
                            )
                    elif mark in ("step_line", "km_step", "energy_step"):
                        (h,) = target_ax.step(xv, yv, where="post", color=c_hex, linestyle=ls, linewidth=lw, label=s.name)
                    elif y_err_arr is not None:
                        use_mk = mk_s or ("o" if len(xv) <= 25 or ls == "None" else None)
                        eb_kw: Dict[str, Any] = {
                            "yerr": y_err_arr,
                            "color": c_hex,
                            "linestyle": ls,
                            "linewidth": lw,
                            "marker": use_mk,
                            "markersize": ms,
                            "markerfacecolor": ("white" if is_open else c_hex),
                            "capsize": 2.5,
                            "elinewidth": 0.9,
                            "label": s.name,
                        }
                        if stride is not None:
                            eb_kw["errorevery"] = stride
                            if use_mk is not None:
                                eb_kw["markevery"] = stride
                        h = target_ax.errorbar(xv, yv, **eb_kw)
                    else:
                        use_mk = mk_s
                        explicit_no_mk = str(getattr(s, "marker_style", "") or "").strip().lower() == "none"
                        if use_mk is None and (ls == "None" or (mark == "line_scatter" and not explicit_no_mk and len(xv) <= 20)):
                            use_mk = "o"
                        pl_kw: Dict[str, Any] = {
                            "color": c_hex,
                            "linestyle": ls,
                            "linewidth": lw,
                            "marker": use_mk,
                            "markersize": ms,
                            "markerfacecolor": ("white" if is_open else c_hex),
                            "label": s.name,
                        }
                        if stride is not None and use_mk is not None:
                            pl_kw["markevery"] = stride
                        (h,) = target_ax.plot(xv, yv, **pl_kw)
                    if qa_snapshot is not None and target_ax is ax and mark not in ("step_line", "km_step", "energy_step"):
                        qa_plots.append({"name": s.name, "x": xv, "y": yv,
                                         "connect": mark != "scatter" and ls != "None"})
                    if (
                        str(getattr(s, "role", "") or "").lower() not in ("band", "ci", "helper")
                        and not bool((getattr(s, "meta", None) or {}).get("skip_legend", False))
                    ):
                        legend_handles.append(h)
                        legend_labels.append(s.name)

            # Guides (vlines, hlines, sig_bracket, peak_tag, text)
            extra_brk_axes: List[plt.Axes] = (
                [a for k, a in ax_brk_quads.items() if k != "bl"]
                if ax_brk_quads
                else ([ax_brk] if ax_brk is not None else [])
            )
            sig_max_y: Optional[float] = None
            for gd in getattr(panel, "guides", []) or []:
                gk = str(getattr(gd, "kind", "")).lower()
                gc = getattr(gd, "color", "#111827") or "#111827"
                gls = _OFFLINE_LINESTYLE_MAP.get(str(getattr(gd, "line_style", "dashed")).lower(), "--")
                if gk == "vline" and getattr(gd, "value", None) is not None:
                    ax.axvline(float(gd.value), color=gc, linestyle=gls, linewidth=0.9, alpha=0.8)
                    for ab in extra_brk_axes:
                        ab.axvline(float(gd.value), color=gc, linestyle=gls, linewidth=0.9, alpha=0.8)
                elif gk == "hline" and getattr(gd, "value", None) is not None:
                    ax.axhline(float(gd.value), color=gc, linestyle=gls, linewidth=0.9, alpha=0.8)
                    for ab in extra_brk_axes:
                        ab.axhline(float(gd.value), color=gc, linestyle=gls, linewidth=0.9, alpha=0.8)
                elif gk == "span_v" and getattr(gd, "start", None) is not None and getattr(gd, "end", None) is not None:
                    xp_sv = float(
                        gd.anchor_pos
                        if getattr(gd, "anchor_pos", None) is not None
                        else (gd.x if getattr(gd, "x", None) is not None else 0.5 * sum(ax.get_xlim()))
                    )
                    ys0_sv, ys1_sv = float(gd.start), float(gd.end)
                    ax.annotate(
                        "",
                        xy=(xp_sv, ys1_sv),
                        xytext=(xp_sv, ys0_sv),
                        arrowprops={"arrowstyle": "<->", "color": gc, "lw": 1.15},
                        zorder=6,
                    )
                    lbl_sv = _clean_mpl_text(getattr(gd, "label", "") or "").strip()
                    if lbl_sv:
                        xlo_sv, xhi_sv = ax.get_xlim()
                        x_rel_sv = (xp_sv - min(xlo_sv, xhi_sv)) / max(abs(xhi_sv - xlo_sv), 1e-6)
                        dx_sv = (-0.03 if x_rel_sv > 0.55 else 0.03) * abs(xhi_sv - xlo_sv)
                        ax.text(
                            xp_sv + dx_sv,
                            0.5 * (ys0_sv + ys1_sv),
                            lbl_sv,
                            color=gc,
                            ha=("right" if x_rel_sv > 0.55 else "left"),
                            va="center",
                            fontsize=8.5 * font_scale,
                            fontweight="bold",
                            zorder=7,
                        )
                elif gk == "sig_bracket" and getattr(gd, "x", None) is not None and getattr(gd, "x2", None) is not None and getattr(gd, "value", None) is not None:
                    x1_b = float(gd.x)
                    x2_b = float(gd.x2)
                    y_bar = float(gd.value)
                    cur_lo, cur_hi = ax.get_ylim()
                    y_span = max(abs(cur_hi - cur_lo), 1e-6)
                    drop = float(gd.tip_drop) if getattr(gd, "tip_drop", None) is not None else (0.03 * y_span)
                    ax.plot(
                        [x1_b, x1_b, x2_b, x2_b],
                        [y_bar - drop, y_bar, y_bar, y_bar - drop],
                        color="#111827",
                        linewidth=1.0,
                        solid_capstyle="butt",
                        zorder=6,
                    )
                    lbl_s = _clean_mpl_text(getattr(gd, "label", "") or "").strip()
                    if lbl_s:
                        ax.text(
                            0.5 * (x1_b + x2_b),
                            y_bar + 0.015 * y_span,
                            lbl_s,
                            ha="center",
                            va="bottom",
                            fontsize=9.0 * font_scale,
                            fontweight="bold",
                            color="#111827",
                            zorder=7,
                        )
                    sig_max_y = y_bar + 0.10 * y_span if sig_max_y is None else max(sig_max_y, y_bar + 0.10 * y_span)
                elif gk in ("text", "peak_tag") and getattr(gd, "x", None) is not None and getattr(gd, "y", None) is not None:
                    lbl_s = _clean_mpl_text(getattr(gd, "label", "") or "").strip()
                    if lbl_s:
                        ax.text(float(gd.x), float(gd.y), lbl_s, fontsize=8.0 * font_scale, color=gc, ha="center", va="bottom", zorder=6)

            raw_pcalls = (getattr(panel, "meta", None) or {}).get("point_callouts")
            if isinstance(raw_pcalls, list):
                for pc_it in raw_pcalls:
                    if not isinstance(pc_it, dict) or pc_it.get("x") is None or pc_it.get("y") is None:
                        continue
                    pc_txt = _clean_mpl_text(str(pc_it.get("text") or pc_it.get("label") or "")).strip()
                    if not pc_txt:
                        continue
                    pc_col = str(pc_it.get("color") or "#111827")
                    ax.text(
                        float(pc_it["x"]),
                        float(pc_it["y"]),
                        pc_txt,
                        fontsize=8.5 * font_scale,
                        fontweight="bold",
                        color=pc_col,
                        ha="center",
                        va="center",
                        zorder=7,
                    )

            if coord == "cartesian":
                x_spec = getattr(panel, "x_axis", None)
                y1_spec = getattr(panel, "y1_axis", None)
                y2_spec = getattr(panel, "y2_axis", None)
                x_inv = bool(getattr(x_spec, "invert", False)) if x_spec is not None else False
                y_inv = bool(getattr(y1_spec, "invert", False)) if y1_spec is not None else False
                x_tp = getattr(x_spec, "tick_policy", None) if x_spec is not None else None
                raw_x_rot = x_tp.get("rotation") if isinstance(x_tp, dict) else None
                try:
                    x_rot = float(raw_x_rot) if raw_x_rot is not None else 0.0
                    if not math.isfinite(x_rot):
                        x_rot = 0.0
                except (TypeError, ValueError):
                    x_rot = 0.0
                if x_cat_labels is not None:
                    ax.set_xticks(np.arange(len(x_cat_labels)))
                    if abs(x_rot) >= 1.0:
                        x_ha = "right" if 0.0 < x_rot < 90.0 else ("left" if -90.0 < x_rot < 0.0 else "center")
                        ax.set_xticklabels(
                            [_clean_mpl_text(c) for c in x_cat_labels],
                            rotation=x_rot,
                            ha=x_ha,
                            rotation_mode="anchor",
                        )
                    else:
                        ax.set_xticklabels([_clean_mpl_text(c) for c in x_cat_labels])
                elif abs(x_rot) >= 1.0:
                    ax.tick_params(axis="x", labelrotation=x_rot)
                    x_ha = "right" if 0.0 < x_rot < 90.0 else ("left" if -90.0 < x_rot < 0.0 else "center")
                    for _tl in ax.get_xticklabels():
                        _tl.set_rotation(x_rot)
                        _tl.set_ha(x_ha)
                        _tl.set_rotation_mode("anchor")
                fig_mode_str = str(getattr(fig_spec, "mode", "") or "").strip().lower()
                is_general_cart = (
                    (y2_spec is None)
                    and (getattr(x_spec, "linked_top", None) is None)
                    and (fig_mode_str not in ("multi_track_profile", "bode_dual_panel"))
                )
                if coord == "3d_surface":
                    if x_spec is not None:
                        ax.set_xlabel(_fmt_axis_label(x_spec, use_shared_unit_composer=is_general_cart))
                    if y1_spec is not None:
                        ax.set_ylabel(_fmt_axis_label(y1_spec, use_shared_unit_composer=is_general_cart))
                    continue
                def _apply_mpl_axis_limits_and_invert(
                    axis_obj: Any,
                    which_dim: str,
                    limits: Optional[Sequence[float]],
                    invert: bool,
                    *,
                    min_upper: Optional[float] = None,
                    tick_positions: Optional[Sequence[float]] = None,
                ) -> None:
                    if limits is not None:
                        lo_v = min(float(limits[0]), float(limits[1]))
                        hi_v = max(float(limits[0]), float(limits[1]))
                        if min_upper is not None and min_upper > hi_v:
                            hi_v = float(min_upper)
                        a_eff, b_eff = (hi_v, lo_v) if invert else (lo_v, hi_v)
                        if which_dim == "x":
                            axis_obj.set_xlim(a_eff, b_eff)
                        else:
                            axis_obj.set_ylim(a_eff, b_eff)
                    else:
                        c0, c1 = axis_obj.get_xlim() if which_dim == "x" else axis_obj.get_ylim()
                        lo_v, hi_v = min(float(c0), float(c1)), max(float(c0), float(c1))
                        orig_lo, orig_hi = lo_v, hi_v
                        if tick_positions:
                            is_log_ax = (
                                (axis_obj.get_xscale() == "log")
                                if which_dim == "x"
                                else (axis_obj.get_yscale() == "log")
                            )
                            tp_fin = [
                                float(v)
                                for v in tick_positions
                                if v is not None and math.isfinite(float(v)) and (not is_log_ax or float(v) > 0.0)
                            ]
                            if tp_fin:
                                lo_v = min(lo_v, min(tp_fin))
                                hi_v = max(hi_v, max(tp_fin))
                        if min_upper is not None and min_upper > hi_v:
                            hi_v = float(min_upper)
                        if invert or lo_v < orig_lo or hi_v > orig_hi:
                            a_eff, b_eff = (hi_v, lo_v) if invert else (lo_v, hi_v)
                            if which_dim == "x":
                                axis_obj.set_xlim(a_eff, b_eff)
                            else:
                                axis_obj.set_ylim(a_eff, b_eff)

                pl_cur = placements_by_pid.get(str(getattr(panel, "panel_id", "") or ""))
                x_plan_cur = getattr(pl_cur, "x_plan", None) if pl_cur is not None else None
                y_plan_cur = getattr(pl_cur, "y1_plan", None) if pl_cur is not None else None
                x_lbl_mode_cur = str(getattr(x_plan_cur, "label_mode", "show") or "show")
                y_lbl_mode_cur = str(getattr(y_plan_cur, "label_mode", "show") or "show")
                show_x_title_cur = bool(getattr(x_plan_cur, "show_title", True)) and x_lbl_mode_cur == "show"
                show_y_title_cur = bool(getattr(y_plan_cur, "show_title", True)) and y_lbl_mode_cur == "show"

                if x_spec is not None:
                    if show_x_title_cur:
                        ax.set_xlabel(_fmt_axis_label(x_spec, use_shared_unit_composer=is_general_cart))
                    if str(getattr(x_spec, "scale", "linear")).startswith("log"):
                        ax.set_xscale("log")
                    if brk_axis not in ("x", "xy"):
                        x_tpos = (getattr(x_plan_cur, "tick_positions", None) if x_plan_cur is not None else None) or getattr(x_spec, "tick_positions", None)
                        x_tlbl = (getattr(x_plan_cur, "tick_labels", None) if x_plan_cur is not None else None) or getattr(x_spec, "tick_labels", None)
                        if x_tpos:
                            from matplotlib.ticker import FixedFormatter, FixedLocator
                            ax.xaxis.set_major_locator(FixedLocator(list(x_tpos)))
                            if x_tlbl:
                                ax.xaxis.set_major_formatter(FixedFormatter([_clean_mpl_text(str(lbl)) for lbl in x_tlbl]))
                        x_lim_eff = (getattr(x_plan_cur, "limits", None) if x_plan_cur is not None else None) or getattr(x_spec, "limits", None)
                        _apply_mpl_axis_limits_and_invert(
                            ax, "x", x_lim_eff, bool(x_inv), tick_positions=x_tpos
                        )
                    if x_lbl_mode_cur == "ticks_only":
                        ax.tick_params(axis="x", labelbottom=False)
                    elif x_lbl_mode_cur == "hide":
                        ax.tick_params(axis="x", bottom=False, top=False, labelbottom=False)
                    if getattr(x_spec, "show_ticks", None) is False:
                        # Hide tick protrusions while preserving custom high-symmetry tick_labels (e.g. Γ/M/K/Γ)
                        ax.tick_params(axis="x", bottom=False, top=False)
                if y1_spec is not None:
                    if show_y_title_cur:
                        ax.set_ylabel(_fmt_axis_label(y1_spec, use_shared_unit_composer=is_general_cart))
                    if str(getattr(y1_spec, "scale", "linear")).startswith("log"):
                        ax.set_yscale("log")
                    if brk_axis not in ("y", "xy"):
                        y_tpos = (getattr(y_plan_cur, "tick_positions", None) if y_plan_cur is not None else None) or getattr(y1_spec, "tick_positions", None)
                        y_tlbl = (getattr(y_plan_cur, "tick_labels", None) if y_plan_cur is not None else None) or getattr(y1_spec, "tick_labels", None)
                        if y_tpos:
                            from matplotlib.ticker import FixedFormatter, FixedLocator
                            ax.yaxis.set_major_locator(FixedLocator(list(y_tpos)))
                            if y_tlbl:
                                ax.yaxis.set_major_formatter(FixedFormatter([_clean_mpl_text(str(lbl)) for lbl in y_tlbl]))
                        y_lim_eff = (getattr(y_plan_cur, "limits", None) if y_plan_cur is not None else None) or getattr(y1_spec, "limits", None)
                        _apply_mpl_axis_limits_and_invert(
                            ax,
                            "y",
                            y_lim_eff,
                            bool(y_inv),
                            min_upper=sig_max_y,
                            tick_positions=y_tpos,
                        )
                    elif sig_max_y is not None:
                        ylo, yhi = ax.get_ylim()
                        if sig_max_y > yhi:
                            ax.set_ylim(ylo, sig_max_y)
                    if y_lbl_mode_cur == "ticks_only":
                        ax.tick_params(axis="y", labelleft=False)
                    elif y_lbl_mode_cur == "hide":
                        ax.tick_params(axis="y", left=False, right=False, labelleft=False)
                    if getattr(y1_spec, "show_ticks", None) is False:
                        ax.tick_params(axis="y", left=False, right=False)
                elif sig_max_y is not None:
                    ylo, yhi = ax.get_ylim()
                    if sig_max_y > yhi:
                        ax.set_ylim(ylo, sig_max_y)

                p_meta_g = getattr(panel, "meta", None) or {}
                for ax_g_key, meta_g_key in (("x", "x_major_grid"), ("y", "y_major_grid")):
                    mg = p_meta_g.get(meta_g_key)
                    if isinstance(mg, dict) and mg.get("show"):
                        mg_ls = {"solid": "-", "dashed": "--", "dotted": ":"}.get(str(mg.get("style", "solid")).lower(), "-")
                        ax.grid(
                            True,
                            axis=ax_g_key,
                            which="major",
                            color=str(mg.get("color", "#94A3B8")),
                            linestyle=mg_ls,
                            linewidth=float(mg.get("lw_pt", 0.75)),
                            alpha=float(mg.get("alpha", 0.85)),
                            zorder=0,
                        )
                if ax2 is not None and y2_spec is not None:
                    ax2.set_ylabel(_fmt_axis_label(y2_spec), color=getattr(y2_spec, "color", "#111111"))
                    ax2.tick_params(axis="y", colors=getattr(y2_spec, "color", "#111111"), direction=prev_tdir, length=prev_maj)
                    if str(getattr(y2_spec, "scale", "linear")).startswith("log"):
                        ax2.set_yscale("log")
                    y2_tpos = getattr(y2_spec, "tick_positions", None)
                    y2_tlbl = getattr(y2_spec, "tick_labels", None)
                    if y2_tpos:
                        from matplotlib.ticker import FixedFormatter, FixedLocator
                        ax2.yaxis.set_major_locator(FixedLocator([float(v) for v in y2_tpos]))
                        if y2_tlbl and len(y2_tlbl) == len(y2_tpos):
                            ax2.yaxis.set_major_formatter(FixedFormatter([_clean_mpl_text(str(lbl)) for lbl in y2_tlbl]))
                        ax2.minorticks_off()
                    if getattr(y2_spec, "show_ticks", None) is False:
                        ax2.tick_params(axis="y", right=False)
                    _apply_mpl_axis_limits_and_invert(
                        ax2,
                        "y",
                        getattr(y2_spec, "limits", None),
                        bool(getattr(y2_spec, "invert", False)),
                        tick_positions=y2_tpos,
                    )

                # Broken-axis split rendering (`x`, `y`, or simultaneous `xy` with diagonal '//' break slash marks)
                if ax_brk is not None and brk_spec is not None:
                    for ab in extra_brk_axes:
                        _draw_simple_layers_for_subax(ab, getattr(panel, "layers", []) or [], palette, lw_scale=0.65, ms_scale=0.72)
                    d_slash = 0.018

                    def _compute_break_lims(
                        cur_lims: Tuple[float, float],
                        spec_obj: Any,
                        b_dict: Dict[str, Any],
                    ) -> Tuple[float, float, float, float]:
                        bf = float(b_dict["from"])
                        bt = float(b_dict["to"])
                        b_lo_v, b_hi_v = min(bf, bt), max(bf, bt)
                        all_lo, all_hi = min(cur_lims[0], cur_lims[1]), max(cur_lims[0], cur_lims[1])
                        if spec_obj is not None and getattr(spec_obj, "limits", None) is not None:
                            all_lo = min(float(spec_obj.limits[0]), float(spec_obj.limits[1]))
                            all_hi = max(float(spec_obj.limits[0]), float(spec_obj.limits[1]))
                        return min(all_lo, b_lo_v - 1e-6), b_lo_v, b_hi_v, max(all_hi, b_hi_v + 1e-6)

                    if brk_axis == "x":
                        sc_after = str(brk_spec.get("scale_after", "linear")).strip().lower()
                        if sc_after.startswith("log"):
                            ax_brk.set_xscale("log")
                        x_low, bx_lo, bx_hi, x_high = _compute_break_lims(ax.get_xlim(), x_spec, brk_spec)
                        if x_inv:
                            ax.set_xlim(x_high, bx_hi)
                            ax_brk.set_xlim(bx_lo, x_low)
                        else:
                            ax.set_xlim(x_low, bx_lo)
                            ax_brk.set_xlim(bx_hi, x_high)
                        ax.spines["right"].set_visible(False)
                        ax_brk.spines["left"].set_visible(False)
                        ax_brk.tick_params(labelleft=False, left=False)
                        if frame_style != "box":
                            ax.spines["top"].set_visible(False)
                            ax_brk.spines["top"].set_visible(False)
                            ax_brk.spines["right"].set_visible(False)
                        kw_l = dict(transform=ax.transAxes, color="#111827", clip_on=False, linewidth=1.1)
                        kw_r = dict(transform=ax_brk.transAxes, color="#111827", clip_on=False, linewidth=1.1)
                        ax.plot((1 - d_slash, 1 + d_slash), (-d_slash, +d_slash), **kw_l)
                        ax_brk.plot((-d_slash, +d_slash), (-d_slash, +d_slash), **kw_r)
                        if frame_style == "box":
                            ax.plot((1 - d_slash, 1 + d_slash), (1 - d_slash, 1 + d_slash), **kw_l)
                            ax_brk.plot((-d_slash, +d_slash), (1 - d_slash, 1 + d_slash), **kw_r)
                    elif brk_axis == "y":
                        sc_after = str(brk_spec.get("scale_after", "linear")).strip().lower()
                        if sc_after.startswith("log"):
                            ax_brk.set_yscale("log")
                        y_low, by_lo, by_hi, y_high = _compute_break_lims(ax.get_ylim(), y1_spec, brk_spec)
                        if y_inv:
                            ax_brk.set_ylim(by_lo, y_low)
                            ax.set_ylim(y_high, by_hi)
                        else:
                            ax.set_ylim(y_low, by_lo)
                            ax_brk.set_ylim(by_hi, y_high)
                        ax.spines["top"].set_visible(False)
                        ax_brk.spines["bottom"].set_visible(False)
                        ax_brk.tick_params(labelbottom=False, bottom=False)
                        if frame_style != "box":
                            ax.spines["right"].set_visible(False)
                            ax_brk.spines["top"].set_visible(False)
                            ax_brk.spines["right"].set_visible(False)
                        kw_b = dict(transform=ax.transAxes, color="#111827", clip_on=False, linewidth=1.1)
                        kw_t = dict(transform=ax_brk.transAxes, color="#111827", clip_on=False, linewidth=1.1)
                        ax.plot((-d_slash, +d_slash), (1 - d_slash, 1 + d_slash), **kw_b)
                        ax_brk.plot((-d_slash, +d_slash), (-d_slash, +d_slash), **kw_t)
                    elif brk_axis == "xy" and ax_brk_quads and brk_spec_y is not None:
                        ax_tl = ax_brk_quads["tl"]
                        ax_tr = ax_brk_quads["tr"]
                        ax_br = ax_brk_quads["br"]
                        sc_x_after = str(brk_spec.get("scale_after", "linear")).strip().lower()
                        sc_y_after = str(brk_spec_y.get("scale_after", "linear")).strip().lower()
                        if sc_x_after.startswith("log"):
                            ax_tr.set_xscale("log")
                        if sc_y_after.startswith("log"):
                            ax_tl.set_yscale("log")
                        x_low, bx_lo, bx_hi, x_high = _compute_break_lims(ax.get_xlim(), x_spec, brk_spec)
                        y_low, by_lo, by_hi, y_high = _compute_break_lims(ax.get_ylim(), y1_spec, brk_spec_y)
                        if x_inv:
                            ax.set_xlim(x_high, bx_hi)
                            ax_br.set_xlim(bx_lo, x_low)
                        else:
                            ax.set_xlim(x_low, bx_lo)
                            ax_br.set_xlim(bx_hi, x_high)
                        if y_inv:
                            ax_tl.set_ylim(by_lo, y_low)
                            ax.set_ylim(y_high, by_hi)
                        else:
                            ax.set_ylim(y_low, by_lo)
                            ax_tl.set_ylim(by_hi, y_high)
                        ax.spines["right"].set_visible(False)
                        ax.spines["top"].set_visible(False)
                        ax_br.spines["left"].set_visible(False)
                        ax_br.spines["top"].set_visible(False)
                        ax_tl.spines["right"].set_visible(False)
                        ax_tl.spines["bottom"].set_visible(False)
                        ax_tr.spines["left"].set_visible(False)
                        ax_tr.spines["bottom"].set_visible(False)
                        ax_br.tick_params(labelleft=False, left=False)
                        ax_tl.tick_params(labelbottom=False, bottom=False)
                        ax_tr.tick_params(labelleft=False, left=False, labelbottom=False, bottom=False)
                        if frame_style != "box":
                            ax_tl.spines["top"].set_visible(False)
                            ax_tr.spines["top"].set_visible(False)
                            ax_tr.spines["right"].set_visible(False)
                            ax_br.spines["right"].set_visible(False)
                        kw_bl = dict(transform=ax.transAxes, color="#111827", clip_on=False, linewidth=1.1)
                        kw_br = dict(transform=ax_br.transAxes, color="#111827", clip_on=False, linewidth=1.1)
                        kw_tl = dict(transform=ax_tl.transAxes, color="#111827", clip_on=False, linewidth=1.1)
                        kw_tr = dict(transform=ax_tr.transAxes, color="#111827", clip_on=False, linewidth=1.1)
                        # X break marks on bottom seam
                        ax.plot((1 - d_slash, 1 + d_slash), (-d_slash, +d_slash), **kw_bl)
                        ax_br.plot((-d_slash, +d_slash), (-d_slash, +d_slash), **kw_br)
                        # Y break marks on left seam
                        ax.plot((-d_slash, +d_slash), (1 - d_slash, 1 + d_slash), **kw_bl)
                        ax_tl.plot((-d_slash, +d_slash), (-d_slash, +d_slash), **kw_tl)
                        if frame_style == "box":
                            ax_tl.plot((1 - d_slash, 1 + d_slash), (1 - d_slash, 1 + d_slash), **kw_tl)
                            ax_tr.plot((-d_slash, +d_slash), (1 - d_slash, 1 + d_slash), **kw_tr)
                            ax_br.plot((1 - d_slash, 1 + d_slash), (1 - d_slash, 1 + d_slash), **kw_br)
                            ax_tr.plot((1 - d_slash, 1 + d_slash), (-d_slash, +d_slash), **kw_tr)
                else:
                    # Secondary linked top X axis (`dual_x_optical_spectrum`)
                    linked_top = getattr(x_spec, "linked_top", None) if x_spec is not None else None
                    if isinstance(linked_top, dict) and linked_top.get("formula"):
                        ax_top = ax.twiny()
                        ax_top.set_xlim(ax.get_xlim())
                        if str(getattr(x_spec, "scale", "linear")).startswith("log"):
                            ax_top.set_xscale("log")
                        lo_x, hi_x = sorted(ax.get_xlim())
                        raw_ticks = [float(t) for t in ax.get_xticks() if (lo_x - 1e-9) <= float(t) <= (hi_x + 1e-9)]
                        valid_t_pos: List[float] = []
                        valid_t_lbl: List[str] = []
                        for tv in raw_ticks:
                            fv = _eval_linked_axis_formula(str(linked_top["formula"]), tv)
                            if fv is not None:
                                valid_t_pos.append(tv)
                                valid_t_lbl.append(f"{fv:.2f}" if abs(fv) < 10.0 else f"{fv:.1f}")
                        if valid_t_pos:
                            ax_top.set_xticks(valid_t_pos)
                            ax_top.set_xticklabels(valid_t_lbl)
                        else:
                            ax_top.set_xticks([])
                            ax_top.set_xticklabels([])
                        if linked_top.get("label"):
                            ax_top.set_xlabel(_clean_mpl_text(linked_top["label"]))
                        ax_top.tick_params(axis="x", direction=prev_tdir, length=prev_maj, top=True)
                        ax_top.spines["top"].set_visible(True)
                        if frame_style != "box" and ax2 is None:
                            ax_top.spines["right"].set_visible(False)
                    elif frame_style != "box":
                        ax.spines["top"].set_visible(False)
                        if ax2 is None:
                            ax.spines["right"].set_visible(False)
                        else:
                            ax2.spines["top"].set_visible(False)
                    mirror_t = bool(st.get("mirror_ticks", False))
                    ax.tick_params(
                        top=(
                            frame_style == "box"
                            and (mirror_t or bool(st.get("tick_top", False)))
                            and not (isinstance(linked_top, dict) and linked_top.get("formula"))
                        ),
                        right=(
                            frame_style == "box"
                            and (mirror_t or bool(st.get("tick_right", False)))
                            and ax2 is None
                        ),
                    )
                    _is_cat_x_m = bool(getattr(panel.x_axis, "axis_kind", "") == "categorical")
                    _has_2d_mat_m = any(ly.mark in ("contour_pseudocolor", "matrix_heatmap") for ly in (panel.layers or []))
                    gx_m = bool(st.get("grid_x", False)) and not _is_cat_x_m and not _has_2d_mat_m
                    gy_m = bool(st.get("grid_y", False)) and not _has_2d_mat_m
                    if gx_m or gy_m:
                        g_ax = "both" if (gx_m and gy_m) else ("x" if gx_m else "y")
                        g_col_m = str(st.get("grid_color") or "#D8E0EA")
                        g_st_m = str(st.get("grid_style") or "dashed").strip().lower()
                        g_ls_m = "-" if g_st_m == "solid" else (":" if g_st_m == "dotted" else "--")
                        ax.set_axisbelow(True)
                        ax.grid(True, which="major", axis=g_ax, color=g_col_m, linestyle=g_ls_m, linewidth=float(st.get("grid_lw_pt", 0.8)), alpha=0.9)

                # Insets (`curve_with_inset`: zoom or independent subchart)
                for ins in getattr(panel, "insets", []) or []:
                    bbox_pct = getattr(ins, "bbox_pct", None) or (50.0, 12.0, 42.0, 38.0)
                    l_f = max(0.02, min(0.85, float(bbox_pct[0]) / 100.0))
                    t_f = max(0.02, min(0.85, float(bbox_pct[1]) / 100.0))
                    w_f = max(0.12, min(0.90, float(bbox_pct[2]) / 100.0))
                    h_f = max(0.12, min(0.90, float(bbox_pct[3]) / 100.0))
                    b_f = max(0.03, min(0.95 - h_f, 1.0 - t_f - h_f))
                    ax_ins = ax.inset_axes([l_f, b_f, w_f, h_f])
                    ax_ins.set_facecolor(str(getattr(ins, "background_color", "#FFFFFF") or "#FFFFFF"))
                    ins_mode = str(getattr(ins, "mode", "zoom") or "zoom").strip().lower()
                    if ins_mode == "subchart" and getattr(ins, "layers", None):
                        _draw_simple_layers_for_subax(ax_ins, ins.layers, palette)
                        ix_sp = getattr(ins, "x_axis", None)
                        iy_sp = getattr(ins, "y_axis", None)
                        if ix_sp is not None:
                            if getattr(ix_sp, "label", ""):
                                ax_ins.set_xlabel(_fmt_axis_label(ix_sp), fontsize=7.5 * font_scale)
                            if str(getattr(ix_sp, "scale", "linear")).startswith("log"):
                                ax_ins.set_xscale("log")
                            _apply_mpl_axis_limits_and_invert(
                                ax_ins, "x", getattr(ix_sp, "limits", None), bool(getattr(ix_sp, "invert", False))
                            )
                        if iy_sp is not None:
                            if getattr(iy_sp, "label", ""):
                                ax_ins.set_ylabel(_fmt_axis_label(iy_sp), fontsize=7.5 * font_scale)
                            if str(getattr(iy_sp, "scale", "linear")).startswith("log"):
                                ax_ins.set_yscale("log")
                            _apply_mpl_axis_limits_and_invert(
                                ax_ins, "y", getattr(iy_sp, "limits", None), bool(getattr(iy_sp, "invert", False))
                            )
                    else:
                        parent_y1 = [ly for ly in (getattr(panel, "layers", []) or []) if str(getattr(ly, "y_axis", "y1")).lower() != "y2"]
                        _draw_simple_layers_for_subax(ax_ins, parent_y1, palette)
                        if getattr(ins, "xlim", None) is not None:
                            ax_ins.set_xlim(float(ins.xlim[0]), float(ins.xlim[1]))
                        if getattr(ins, "ylim", None) is not None:
                            ax_ins.set_ylim(float(ins.ylim[0]), float(ins.ylim[1]))
                        if bool(getattr(ins, "show_zoom_box", True)) and getattr(ins, "xlim", None) is not None and getattr(ins, "ylim", None) is not None:
                            from matplotlib.patches import Rectangle

                            z_rect = Rectangle(
                                (float(ins.xlim[0]), float(ins.ylim[0])),
                                float(ins.xlim[1]) - float(ins.xlim[0]),
                                float(ins.ylim[1]) - float(ins.ylim[0]),
                                fill=False,
                                edgecolor=str(getattr(ins, "zoom_box_color", "#333333") or "#333333"),
                                linestyle="--",
                                linewidth=0.85,
                                zorder=5,
                            )
                            ax.add_patch(z_rect)
                    ax_ins.tick_params(labelsize=7.2 * font_scale, direction="in", length=2.8)
                    for sp_n in ax_ins.spines.values():
                        sp_n.set_linewidth(0.75)

            p_tag = getattr(panel, "tag", None)
            if not p_tag and len(panels) > 1:
                tag_case = str(st.get("panel_tag_case") or ("upper" if is_sans else "paren_lower")).strip().lower()
                p_tag = _format_compose_panel_tag(p_idx, tag_case)
            if p_tag and coord == "cartesian":
                tag_ax = ax_brk_quads["tl"] if ax_brk_quads else (ax_brk if brk_axis == "y" else ax)
                tag_ax.text(
                    -0.14,
                    1.05,
                    _clean_mpl_text(p_tag),
                    transform=tag_ax.transAxes,
                    fontsize=11.0 * font_scale,
                    fontweight="normal" if is_sans else "bold",
                    va="bottom",
                    ha="left",
                )

            if ax.name == "rectilinear" and not getattr(panel, "y2_axis", None):
                qa_axes.append((ax, panel, qa_plots))
            if len(legend_labels) >= 2 and str(getattr(panel, "legend_style", "") or "").lower() != "none":
                clean_leg_labels = [_clean_mpl_text(lb) for lb in legend_labels]
                if has_bar_layer or panel.meta.get("lshape_role") or str(getattr(panel, "legend_style", "") or "").lower() in ("above_frame", "shared_band"):
                    ax.legend(
                        legend_handles,
                        clean_leg_labels,
                        frameon=False,
                        loc="lower center",
                        bbox_to_anchor=(0.5, 1.02),
                        ncol=min(len(clean_leg_labels), 3),
                        handlelength=1.4,
                        columnspacing=1.0,
                    )
                else:
                    ax.legend(
                        legend_handles,
                        clean_leg_labels,
                        frameon=True,
                        facecolor="white",
                        framealpha=0.88,
                        edgecolor="none",
                        loc={"corner_upper_left": "upper left", "corner_upper_right": "upper right",
                             "corner_lower_left": "lower left", "corner_lower_right": "lower right",
                             "interior_top": "upper center"}.get(panel.legend_style, "best"),
                        ncol=min(len(legend_labels), 3) if panel.legend_style == "interior_top" else 1,
                    )

                    if panel.legend_style == "interior_top" and not panel.y1_axis.limits and ax.get_yscale() == "linear":
                        low, high = ax.get_ylim()
                        # Single-source visual-top headroom expansion shared with Origin native renderer.
                        new_lo, new_hi = expand_visual_top_headroom_bounds(low, high, headroom_frac=0.25)
                        ax.set_ylim(new_lo, new_hi)

            if (
                ax2 is not None
                and y1_spec is not None
                and y2_spec is not None
                and bool(getattr(panel, "align_zero", False))
                and ax.get_yscale() == "linear"
                and ax2.get_yscale() == "linear"
                and bool(getattr(y1_spec, "invert", False)) == bool(getattr(y2_spec, "invert", False))
            ):
                inv_dual = bool(getattr(y1_spec, "invert", False))
                (al1_lo, al1_hi), (al2_lo, al2_hi) = align_dual_y_zero_bounds(ax.get_ylim(), ax2.get_ylim())
                ax.set_ylim((al1_hi, al1_lo) if inv_dual else (al1_lo, al1_hi))
                ax2.set_ylim((al2_hi, al2_lo) if inv_dual else (al2_lo, al2_hi))

        if draft:
            preview_dpi = 120
        if qa_snapshot is not None:
            qa_snapshot["preview_fidelity"] = "approximate_offline"
        if qa_snapshot is not None and qa_axes:
            fig.set_dpi(preview_dpi)
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            layers = []
            for num, (axis, pnl, plots) in enumerate(qa_axes, 1):
                pos = axis.get_position()
                objects = []
                for artist in [axis.get_legend(), *axis.texts]:
                    if artist is None or not artist.get_visible():
                        continue
                    is_leg = artist is axis.get_legend()
                    bb = artist.get_window_extent(renderer).transformed(fig.transFigure.inverted())
                    objects.append({"name": "Legend" if is_leg else artist.get_text(), "kind": "legend" if is_leg else "text",
                                    "box_frame": is_leg and artist.get_frame_on(),
                                    "bbox_page_pct": [100*bb.x0, 100*(1-bb.y1), 100*bb.x1, 100*(1-bb.y0)]})
                axes = {}
                for key, dim in (("x", axis.xaxis), ("y", axis.yaxis)):
                    a, b = dim.get_view_interval()
                    labels = [t for t in dim.get_ticklabels() if t.get_visible() and min(a,b) <= t.get_position()[0 if key == "x" else 1] <= max(a,b)]
                    axes[key] = {"from": float(a), "to": float(b), "invert": bool(a>b), "scale": dim.get_scale(),
                                 "tick_labels": [t.get_text() for t in labels],
                                 "tick_label_pt": labels[0].get_fontsize() if labels else 9.,
                                 "rotation": labels[0].get_rotation() if labels else 0.}
                layers.append({"panel_id": pnl.panel_id, "layer_num": num, "axes": axes, "visual_objects": objects, "plots": plots,
                               "rect_page_pct": [100*pos.x0, 100*(1-pos.y1), 100*pos.width, 100*pos.height]})
            qa_snapshot["graphs"] = [{"graph_name": "Preview", "role": "preview", "page_width_in": fig.get_figwidth(),
                                      "page_height_in": fig.get_figheight(), "layers": layers}]
        fig.savefig(png_path, dpi=preview_dpi, facecolor="white")
        plt.close(fig)

    if draft:
        return {"png": str(png_path)}
    with Image.open(png_path) as im_p:
        im_rgb = im_p.convert("RGB")
        im_prev = im_rgb.copy()
        im_prev.thumbnail((960, 960))
        im_prev.save(qa_path, format="JPEG", quality=82)

    return {
        "png": str(png_path),
        "qa_preview_jpg": str(qa_path),
    }
