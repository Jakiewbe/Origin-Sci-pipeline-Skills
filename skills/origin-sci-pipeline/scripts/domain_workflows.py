"""
Procedural domain characterization workflows (14 modes):
  - Spectroscopy & Deconvolution: `raw_preview`, `deconvolve`, `model_sensitivity`, `replot_deconv`, `batch_deconvolve`
  - Diffraction / Vibrational / Resonance / Porosity / Sizing: `waterfall`, `epr_spectrum`, `bet_porosity`, `particle_size`
  - Electrochemistry & Powder Transport: `nyquist`, `conductivity`, `neware_galvanostatic`, `xy_trend`
  - Multi-Modal Characterization Grid: `composite_figure`

Layering invariants:
- Importing `domain_workflows` at module top-level loads **0/6** `FORBIDDEN_DISCIPLINE_MODULES`
  (`packs`, `parsers`, `fitting`, `electrochem_transforms`, `stat_engine`, `curve_models`) and **0** `matplotlib`.
- `parsers`, `fitting`, and `plotter` are imported lazily inside functions only when a mode executes.
- Single-panel preparation helpers (`_fit_single_deconv_region`, `_load_waterfall_raw_series`,
  `_load_nyquist_series`, `_load_neware_discharge_items`) are shared across standalone modes and `composite_figure`.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
PRESET_DIR = SKILL_ROOT / "presets"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import excel_exporter
import origin_builder
import origin_project_io
import origin_theme
import tabular_core as tc
import validator


DOMAIN_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "raw_preview": {
        "mode": "raw_preview",
        "style_preset": "style_publication_minimal",
        "modality": "XPS",
        "sample_name": "Sample_A",
        "input_file": "path/to/Spectrum.xls",
        "output_dir": "path/to/new_output_folder",
        "regions": ["O1s"],
        "auto_charge_ref": False,
        "build_opju": True,
    },
    "deconvolve": {
        "mode": "deconvolve",
        "style_preset": "style_publication_minimal",
        "modality": "XPS",
        "sample_name": "Sample_A",
        "method_rationale": "State why this preset or inline regions_config matches the sample system and research question.",
        "input_file": "path/to/Avantage_Export.xls",
        "output_dir": "path/to/new_output_folder",
        "preset_file": "<REQUIRED: choose matching preset (e.g. xps_deconvolution_presets.json for C/O/N 1s) or omit and provide inline regions_config>",
        "regions": ["C1s"],
        "auto_charge_ref": True,
    },
    "model_sensitivity": {
        "mode": "model_sensitivity",
        "style_preset": "style_publication_minimal",
        "modality": "XPS",
        "sample_name": "Sample_1",
        "method_rationale": "Compare multiple candidate models on an overlapped region before batch execution.",
        "input_file": "path/to/Avantage_Export.xls",
        "output_dir": "path/to/new_output_folder",
        "preset_file": "xps_deconvolution_presets.json",
        "region": "O1s",
        "auto_charge_ref": True,
        "build_opju": True,
    },
    "replot_deconv": {
        "mode": "replot_deconv",
        "style_preset": "style_publication_minimal",
        "sample_name": "Sample_1",
        "input_file": "path/to/Existing_Fitted_Workbook.xlsx",
        "output_dir": "path/to/new_output_folder",
        "sheets": ["C1s", "O1s"],
        "invert_x": True,
        "build_opju": True,
    },
    "batch_deconvolve": {
        "mode": "batch_deconvolve",
        "style_preset": "style_publication_minimal",
        "modality": "Raman",
        "title": "Batch1_Raman_Cohort",
        "method_rationale": "State why the chosen preset matches all samples in this cohort.",
        "output_dir": "path/to/new_output_folder",
        "preset_file": "<REQUIRED: choose matching preset or provide inline region_config>",
        "region": "FirstOrder",
        "grid_ncols": 3,
        "samples": [
            {"id": "S1", "name": "Sample 1", "replicates": ["S1_spot1.txt", "S1_spot2.txt", "S1_spot3.txt"]},
            {"id": "S2", "name": "Sample 2", "replicates": ["S2_spot1.txt", "S2_spot2.txt", "S2_spot3.txt"]},
        ],
        "comparisons": [{"label": "S2 - S1", "from": "S1", "to": "S2"}],
    },
    "waterfall": {
        "mode": "waterfall",
        "style_preset": "style_publication_minimal",
        "journal_spec": "nature_single_89mm",
        "modality": "XRD",
        "title": "XRD_Waterfall_Comparison",
        "output_dir": "path/to/new_output_folder",
        "x_label": "2theta (°)",
        "y_label": "Normalized intensity (a.u.)",
        "x_window": [10.0, 80.0],
        "invert_x": False,
        "normalize_each": True,
        "markers": [{"pos": 28.4, "label": "Si (111)"}],
        "reference_sticks": [
            {"name": "Ref. Phase 1", "peaks": [28.4, 47.3, 56.1], "color": "#2B6CB0"}
        ],
        "series": [{"name": "Sample A", "file": "A.csv"}],
        "export": {
            "formats": ["tif", "pdf"],
            "dpi": 300,
            "compression": "lzw",
            "crop": "page",
            "build_opju": True,
        },
    },
    "nyquist": {
        "mode": "nyquist",
        "style_preset": "style_publication_minimal",
        "modality": "EIS",
        "title": "EIS_Nyquist",
        "output_dir": "path/to/new_output_folder",
        "add_hf_inset": True,
        "series": [{"name": "Cell 1", "file": "eis_1.txt"}],
    },
    "bet_porosity": {
        "mode": "bet_porosity",
        "style_preset": "style_publication_minimal",
        "title": "BET_and_BJH",
        "output_dir": "path/to/new_output_folder",
        "isotherm_file": "Isotherm.csv",
        "psd_file": "BJH_Adsorption.csv",
        "bet_surface_area_m2_g": 150.0,
    },
    "particle_size": {
        "mode": "particle_size",
        "style_preset": "style_publication_minimal",
        "title": "Mastersizer_PSD",
        "sample_name": "Sample",
        "input_file": "Mastersizer.xls",
        "output_dir": "path/to/new_output_folder",
        "x_limits": [0.5, 200.0],
    },
    "epr_spectrum": {
        "mode": "epr_spectrum",
        "style_preset": "style_publication_minimal",
        "title": "EPR_Derivative",
        "sample_name": "Sample",
        "input_file": "sample_epr.asc",
        "output_dir": "path/to/new_output_folder",
    },
    "conductivity": {
        "mode": "conductivity",
        "style_preset": "style_publication_minimal",
        "title": "Conductivity_vs_Pressure",
        "sample_name": "Sample",
        "input_file": "powder_conductivity.xlsx",
        "output_dir": "path/to/new_output_folder",
        "log_conductivity": True,
    },
    "xy_trend": {
        "mode": "xy_trend",
        "style_preset": "style_publication_minimal",
        "title": "XY_Trend_Comparison",
        "output_dir": "path/to/new_output_folder",
        "x_label": "X",
        "y_label": "Y",
        "log_x": False,
        "log_y": False,
        "invert_x": False,
        "series": [{"name": "Series 1", "file": "data.xlsx", "sheet": 0, "x_col": 0, "y_col": 1}],
    },
    "neware_galvanostatic": {
        "mode": "neware_galvanostatic",
        "style_preset": "style_publication_minimal",
        "title": "Neware_Rate_Discharge",
        "output_dir": "path/to/new_output_folder",
        "capacity_basis": "auto",
        "voltage_cutoff": 1.5,
        "series": [
            {"name": "0.1 C", "file": "cell_0.1C.ndax"},
            {"name": "0.5 C", "file": "cell_0.5C.ndax"},
        ],
    },
    "composite_figure": {
        "mode": "composite_figure",
        "style_preset": "style_publication_minimal",
        "title": "Fig_MultiModal_Characterization",
        "output_dir": "path/to/new_output_folder",
        "ncols": 2,
        "panels": [
            {
                "panel_id": "Panel_a",
                "panel_title": "Panel A",
                "type": "waterfall",
                "modality": "XRD",
                "x_label": "$2\\theta$ (deg.)",
                "x_window": [8, 72],
                "series": [{"name": "Sample A", "file": "A.rasx"}],
            },
            {
                "panel_id": "Panel_b",
                "panel_title": "EIS Nyquist",
                "type": "nyquist",
                "series": [{"name": "Cell #1", "file": "eis.txt"}],
            },
        ],
    },
}

_DOMAIN_SCALAR_PATH_KEYS = frozenset(
    {"input_file", "matrix_file", "file_path", "file", "isotherm_file", "psd_file"}
)
_DOMAIN_LIST_PATH_KEYS = frozenset({"files", "replicates"})
_DOMAIN_NESTED_DICT_KEYS = frozenset({"left_y", "right_y", "main", "inset", "sub_spec", "side_panel", "data"})
_DOMAIN_NESTED_LIST_KEYS = frozenset({"panels", "layers", "insets", "tracks", "series", "curves", "samples", "groups", "datasets"})
_RAW_NAME_EXT_RE = re.compile(r"\.(ndax|nda|bin|mpt|dta)$", flags=re.IGNORECASE)


def _lazy_parsers() -> Any:
    import parsers

    return parsers


def _lazy_fitting() -> Any:
    import fitting

    return fitting


def _lazy_plotter() -> Any:
    import plotter

    return plotter


def _is_domain_placeholder_path(raw: str) -> bool:
    s = raw.strip()
    return (not s) or s.startswith("<") or ("<REQUIRED" in s.upper())


def _safe_stem(raw_val: Any, default: str) -> str:
    return origin_project_io.sanitize_delivery_file_stem(raw_val, default=default)


def _resolve_safe_domain_title(cfg: Mapping[str, Any], default: str) -> str:
    raw_t = cfg.get("title")
    if raw_t is None or not str(raw_t).strip():
        raw_t = cfg.get("project_title")
    return _safe_stem(raw_t, default=default)


def collect_domain_config_file_refs(node: Any, *, prefix: str = "") -> List[Tuple[str, str]]:
    """Collect `(field_path, raw_path_or_placeholder)` pairs for dry-run `validate` checks on domain modes."""
    refs: List[Tuple[str, str]] = []
    if not isinstance(node, dict):
        return refs

    for k in _DOMAIN_SCALAR_PATH_KEYS:
        val = node.get(k)
        if isinstance(val, str) and val.strip():
            refs.append((f"{prefix}.{k}" if prefix else k, val.strip()))

    pf_val = node.get("preset_file")
    if isinstance(pf_val, str) and pf_val.strip():
        refs.append((f"{prefix}.preset_file" if prefix else "preset_file", pf_val.strip()))

    for lk in _DOMAIN_LIST_PATH_KEYS:
        lv = node.get(lk)
        if isinstance(lv, list):
            for idx, it in enumerate(lv):
                if isinstance(it, str) and it.strip():
                    refs.append((f"{prefix}.{lk}[{idx}]" if prefix else f"{lk}[{idx}]", it.strip()))

    for dk in _DOMAIN_NESTED_DICT_KEYS:
        sub = node.get(dk)
        if isinstance(sub, dict):
            refs.extend(collect_domain_config_file_refs(sub, prefix=(f"{prefix}.{dk}" if prefix else dk)))

    for lst_k in _DOMAIN_NESTED_LIST_KEYS:
        sub_l = node.get(lst_k)
        if isinstance(sub_l, list):
            for idx, item in enumerate(sub_l):
                if isinstance(item, dict):
                    refs.extend(
                        collect_domain_config_file_refs(
                            item, prefix=(f"{prefix}.{lst_k}[{idx}]" if prefix else f"{lst_k}[{idx}]")
                        )
                    )
    return refs


def _load_explicit_preset_and_regions(
    cfg: Dict[str, Any],
    *,
    parent_cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Require an explicit `preset_file` (inline verified dict or path) or inline `regions_config`/`region_config`."""
    import copy
    import os
    import stat

    preset_spec = cfg.get("preset_file")
    inline_regions = cfg.get("regions_config")
    if inline_regions is None and "region_config" in cfg and "region" in cfg:
        inline_regions = {cfg["region"]: cfg["region_config"]}

    preset_data: Dict[str, Any] = {}
    if isinstance(preset_spec, dict) and preset_spec:
        preset_data = copy.deepcopy(preset_spec)
    elif preset_spec and not str(preset_spec).startswith("<REQUIRED"):
        pf = Path(str(preset_spec))
        if not pf.is_absolute():
            pf = PRESET_DIR / pf
        pf_res = pf.resolve()
        pf_norm = os.path.normcase(str(pf_res))
        verified_cache = cfg.get("_mcp_verified_json_cache") or (parent_cfg or {}).get("_mcp_verified_json_cache")
        if isinstance(verified_cache, dict) and pf_norm in verified_cache and isinstance(verified_cache[pf_norm], dict):
            preset_data = copy.deepcopy(verified_cache[pf_norm])
        else:
            staged_map = cfg.get("_mcp_staged_sha256s") or (parent_cfg or {}).get("_mcp_staged_sha256s")
            is_builtin_preset = False
            try:
                pf_res.relative_to(PRESET_DIR.resolve())
                is_builtin_preset = True
            except ValueError:
                is_builtin_preset = False
            if os.environ.get("ORIGINSCI_MCP_CALL") == "1" and isinstance(staged_map, dict) and staged_map and not is_builtin_preset:
                raise ValueError(
                    f"ERR_CONFIG_TAMPERED: unstaged preset_file '{pf_res.name}' missing from verified MCP cache."
                )
            if not pf_res.exists():
                raise FileNotFoundError(f"Configured preset_file not found: {pf}")
            open_flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(str(pf_res), open_flags)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError(f"ERR_CONFIG_TAMPERED: preset_file '{pf_res.name}' must be a regular file.")
                with os.fdopen(fd, "rb") as fh:
                    fd = -1
                    raw_b = fh.read()
            finally:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            preset_data = json.loads(raw_b.decode("utf-8-sig"))
            if not isinstance(preset_data, dict):
                raise ValueError(f"Configured preset_file must contain a JSON object: {pf_res}")

    merged_regions = dict(preset_data.get("regions", {}))
    if isinstance(inline_regions, dict):
        merged_regions.update(inline_regions)

    if not merged_regions:
        raise ValueError(
            "No deconvolution preset or inline region_config selected. "
            "Follow Work Card 1 & 2: inspect your file (`inspect`) or run `raw_preview` first, "
            "then explicitly specify a matching `preset_file` or custom `regions_config`."
        )
    return preset_data, merged_regions


def _resolve_xps_charge_referencing(
    input_path: Path,
    cfg: Dict[str, Any],
    preset_data: Dict[str, Any],
    findings: List[Dict[str, str]],
    finding_region: str = "C1s",
    override_manual_shift: Optional[float] = None,
    default_auto: bool = True,
) -> Tuple[float, str, Optional[Dict[str, Any]]]:
    anchor_cfg = cfg.get("charge_anchor") or preset_data.get("charge_referencing", {}).get("primary_anchor")
    manual_raw = override_manual_shift if override_manual_shift is not None else cfg.get("charge_shift_eV")
    has_manual = manual_raw is not None
    manual_val = float(manual_raw) if has_manual else 0.0

    auto_setting = cfg.get("auto_charge_ref")
    use_auto = default_auto if auto_setting is None else bool(auto_setting)
    if override_manual_shift is not None or (auto_setting is False) or (has_manual and auto_setting is None):
        note = f"ManualShift({manual_val:+.2f}eV)" if has_manual else "ManualShift(+0.00eV, zero)"
        return manual_val, note, anchor_cfg

    if not use_auto:
        return manual_val, (f"ManualShift({manual_val:+.2f}eV)" if has_manual else "manual_or_zero"), anchor_cfg

    if not anchor_cfg:
        note = f"校正未确认(无锚点配置; 保留手动校正 {manual_val:+.2f}eV)" if has_manual else "校正未确认(无锚点配置; 保持 0.00eV)"
        findings.append({"level": "WARN_CHARGE_REF_UNCONFIRMED", "region": finding_region, "detail": note})
        return manual_val, note, None

    anc_raw = _lazy_parsers().parse_xps_avantage(input_path, anchor_cfg["region"])
    fb_ev = anchor_cfg.get("fallback_target_eV")
    fb_win = tuple(anchor_cfg.get("fallback_window_eV", [286.8, 293.5]))
    shift, raw_note = _lazy_fitting().auto_estimate_xps_charge_shift(
        anc_raw["x"],
        anc_raw["y"],
        target_eV=float(anchor_cfg["target_eV"]),
        search_window=tuple(anchor_cfg["search_window_eV"]),
        fallback_target_eV=float(fb_ev) if fb_ev is not None else None,
        fallback_window=fb_win,
    )

    if raw_note.startswith("PrimaryAnchor("):
        return shift, raw_note, anchor_cfg
    if raw_note.startswith("FALLBACK_Anchor("):
        findings.append({"level": "INFO_CHARGE_ANCHOR_FALLBACK", "region": finding_region, "detail": raw_note})
        return shift, raw_note, anchor_cfg

    if has_manual:
        note = f"校正未确认({raw_note}; 保留手动校正 {manual_val:+.2f}eV)"
        shift_out = manual_val
    else:
        note = f"校正未确认({raw_note}; 保持 0.00eV)"
        shift_out = 0.0
    findings.append({"level": "WARN_CHARGE_REF_UNCONFIRMED", "region": finding_region, "detail": note})
    return shift_out, note, anchor_cfg


def _resolve_capacity_axis_label(
    requested_label: Optional[str],
    cap_basis: str,
    findings: List[Dict[str, str]],
    origin_plain: bool = False,
) -> str:
    if cap_basis == "specific_mAh_g":
        canonical = "Specific Capacity (mAh g^-1)" if origin_plain else "Specific Capacity ($\\mathrm{mAh\\ g^{-1}}$)"
    else:
        canonical = "Capacity (mAh)"

    if requested_label:
        req_norm = requested_label.strip().lower()
        per_gram_tokens = ("/g", "g^-1", "g^{-1}", "g⁻¹")
        has_mah = "mah" in req_norm
        has_per_gram = any(tok in req_norm for tok in per_gram_tokens)
        is_compatible = (has_mah and has_per_gram) if cap_basis == "specific_mAh_g" else (
            has_mah and not has_per_gram and "specific" not in req_norm and "比容量" not in req_norm
        )
        if not is_compatible:
            findings.append(
                {
                    "level": "WARN_UNIT_LABEL_OVERRIDDEN",
                    "region": "Neware_Axis",
                    "detail": f"Configured x_label '{requested_label}' does not match calculation basis '{cap_basis}'; enforced '{canonical}'.",
                }
            )
            return canonical
        return canonical if origin_plain else requested_label
    return canonical


def _fit_single_deconv_region(
    input_path: Path,
    modality: str,
    reg_name: str,
    reg_cfg: Dict[str, Any],
    shift_eV: float,
    shift_note: str,
    findings: List[Dict[str, str]],
    audit_label: str,
    *,
    laser_nm: float = 532.0,
) -> Dict[str, Any]:
    """Shared spectrum parser + Pseudo-Voigt fitter + region sanity auditor."""
    parsers_mod = _lazy_parsers()
    parsed = (
        parsers_mod.parse_xps_avantage(input_path, reg_name)
        if modality == "XPS"
        else parsers_mod.parse_xy_text(input_path, despike=True)
    )
    fit_res = _lazy_fitting().deconvolve_spectrum(
        parsed["x"],
        parsed["y"],
        reg_cfg,
        charge_shift_eV=(shift_eV if modality == "XPS" else 0.0),
        laser_nm=float(laser_nm),
    )
    fit_res["charge_anchor_note"] = shift_note if modality == "XPS" else "non_xps"
    findings.extend(validator.audit_deconv_region(audit_label, fit_res, reg_cfg))
    return fit_res


def _load_waterfall_raw_series(
    series_specs: Sequence[Dict[str, Any]],
    modality: str,
    *,
    markers: Optional[Sequence[Dict[str, Any]]] = None,
    palette: Optional[Sequence[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Parse raw 1D curves (XRD/FTIR/XY) and optional XRD marker peak metrics."""
    parsers_mod = _lazy_parsers()
    raw_series: List[Dict[str, Any]] = []
    feature_rows: List[Dict[str, Any]] = []
    for idx, s_item in enumerate(series_specs):
        fp = Path(s_item["file"])
        if modality == "XRD":
            parsed = parsers_mod.parse_xrd(fp)
            if markers:
                for ft in _lazy_fitting().analyze_xrd_features(parsed["x"], parsed["y"], list(markers)):
                    feature_rows.append({"Sample": s_item["name"], **ft})
        elif modality == "FTIR":
            parsed = parsers_mod.parse_ftir(fp)
        else:
            parsed = parsers_mod.parse_xy_text(fp)
        col = s_item.get("color") or (palette[idx % len(palette)] if palette else None)
        raw_series.append({"name": s_item["name"], "x": parsed["x"], "y": parsed["y"], "color": col})
    return raw_series, feature_rows


def _load_nyquist_series(
    series_specs: Sequence[Dict[str, Any]],
    palette: Sequence[str],
) -> List[Dict[str, Any]]:
    """Parse EIS files and attach palette colors for Nyquist/composite rendering."""
    parsers_mod = _lazy_parsers()
    out: List[Dict[str, Any]] = []
    for idx, s_item in enumerate(series_specs):
        parsed = parsers_mod.parse_eis(s_item["file"])
        out.append({"name": s_item["name"], "color": s_item.get("color") or palette[idx % len(palette)], **parsed})
    return out


def _load_neware_discharge_items(
    series_specs: Sequence[Dict[str, Any]],
    palette: Sequence[str],
    voltage_cutoff: Optional[float],
    *,
    strip_file_ext_in_name: bool = True,
) -> List[Dict[str, Any]]:
    """Parse Neware `.ndax`/`.nda`/`.csv` files and extract primary discharge curves."""
    parsers_mod = _lazy_parsers()
    items: List[Dict[str, Any]] = []
    for idx, s_spec in enumerate(series_specs):
        fp = Path(s_spec["file"])
        nd = parsers_mod.parse_neware_auto(fp, mass_mg_override=s_spec.get("mass_mg"))
        dc = parsers_mod.extract_primary_discharge_curve(nd, voltage_cutoff=voltage_cutoff)
        nm = _RAW_NAME_EXT_RE.sub("", s_spec["name"]) if strip_file_ext_in_name else s_spec["name"]
        col = s_spec.get("color") or palette[idx % len(palette)]
        items.append({"name": nm, "color": col, "source_file": fp.name, **dc})
    return items


def validate_domain_mode_config(
    cfg: Dict[str, Any],
    mode: str,
) -> Dict[str, Any]:
    """
    Zero-Origin structural, style-cascade, placeholder & file-existence validator for all 14
    procedural domain modes (`0/6` discipline imports).
    """
    style_d, _, exp_spec_d, ps_norm = origin_theme.resolve_style_bundle(
        cfg, base_dir=cfg.get("_config_dir"), validate_overrides=True
    )
    eff_js = style_d.get("journal_spec") or cfg.get("journal_spec") or (ps_norm.get("journal_spec") if ps_norm else None)

    def _require_nonempty_str(d_obj: Any, k: str, label: str) -> str:
        if not isinstance(d_obj, dict) or not isinstance(d_obj.get(k), str) or not d_obj[k].strip():
            raise ValueError(f"ERR_CONFIG_VALIDATION: '{label}' requires a non-empty string '{k}'.")
        return d_obj[k].strip()

    def _validate_series_list(s_list: Any, owner_lbl: str, *, allow_inline_xy: bool = False) -> None:
        if not isinstance(s_list, list) or not s_list:
            raise ValueError(f"ERR_CONFIG_VALIDATION: '{owner_lbl}' requires a non-empty 'series' list.")
        for idx_s, s_it in enumerate(s_list):
            if not isinstance(s_it, dict):
                raise ValueError(f"ERR_CONFIG_VALIDATION: {owner_lbl}.series[{idx_s}] must be an object.")
            _require_nonempty_str(s_it, "name", f"{owner_lbl}.series[{idx_s}]")
            has_file = isinstance(s_it.get("file"), str) and bool(s_it["file"].strip())
            has_xy = allow_inline_xy and (s_it.get("x") is not None and s_it.get("y") is not None)
            if not has_file and not has_xy:
                raise ValueError(
                    f"ERR_CONFIG_VALIDATION: {owner_lbl}.series[{idx_s}] requires non-empty 'file'"
                    + (" (or inline 'x' and 'y')." if allow_inline_xy else ".")
                )

    if mode in ("waterfall", "nyquist", "xy_trend", "neware_galvanostatic"):
        _validate_series_list(cfg.get("series"), mode, allow_inline_xy=False)
    elif mode == "batch_deconvolve":
        s_samples = cfg.get("samples")
        if not isinstance(s_samples, list) or not s_samples:
            raise ValueError("ERR_CONFIG_VALIDATION: Mode 'batch_deconvolve' requires a non-empty 'samples' list.")
        for idx_sm, sm in enumerate(s_samples):
            if not isinstance(sm, dict):
                raise ValueError(f"ERR_CONFIG_VALIDATION: batch_deconvolve.samples[{idx_sm}] must be an object.")
            _require_nonempty_str(sm, "id", f"batch_deconvolve.samples[{idx_sm}]")
            reps = sm.get("replicates")
            has_file = isinstance(sm.get("file"), str) and bool(sm["file"].strip())
            if reps is not None and reps != []:
                if not (isinstance(reps, list) and all(isinstance(r, str) and r.strip() for r in reps)):
                    raise ValueError(
                        f"ERR_CONFIG_VALIDATION: batch_deconvolve.samples[{idx_sm}].replicates must be a list of non-empty file path strings."
                    )
                has_reps = True
            else:
                has_reps = False
            if not has_reps and not has_file:
                raise ValueError(
                    f"ERR_CONFIG_VALIDATION: batch_deconvolve.samples[{idx_sm}] requires non-empty 'replicates' list or 'file'."
                )
    elif mode == "bet_porosity":
        _require_nonempty_str(cfg, "isotherm_file", "bet_porosity")
    elif mode == "composite_figure":
        c_panels = cfg.get("panels")
        if not isinstance(c_panels, list) or not c_panels:
            raise ValueError("ERR_CONFIG_VALIDATION: Mode 'composite_figure' requires a non-empty 'panels' list.")
        valid_comp_types = ("deconvolve", "waterfall", "nyquist", "neware_galvanostatic")
        for idx_p, p_it in enumerate(c_panels):
            if not isinstance(p_it, dict):
                raise ValueError(f"ERR_CONFIG_VALIDATION: composite_figure.panels[{idx_p}] must be an object.")
            raw_pt = p_it.get("type")
            if not isinstance(raw_pt, str) or raw_pt not in valid_comp_types:
                raise ValueError(
                    f"ERR_CONFIG_VALIDATION: composite_figure.panels[{idx_p}].type={raw_pt!r} must be one of {list(valid_comp_types)}."
                )
            if raw_pt == "deconvolve":
                _require_nonempty_str(p_it, "input_file", f"composite_figure.panels[{idx_p}]")
                _require_nonempty_str(p_it, "region", f"composite_figure.panels[{idx_p}]")
                if not (p_it.get("regions_config") or p_it.get("region_config")):
                    pf_raw_p = p_it.get("preset_file")
                    if isinstance(pf_raw_p, dict):
                        if not pf_raw_p:
                            raise ValueError(
                                f"ERR_CONFIG_PLACEHOLDER: composite_figure.panels[{idx_p}] ('deconvolve') requires 'preset_file' or inline 'regions_config'."
                            )
                    else:
                        pf_p = str(pf_raw_p or "").strip()
                        if not pf_p or _is_domain_placeholder_path(pf_p):
                            raise ValueError(
                                f"ERR_CONFIG_PLACEHOLDER: composite_figure.panels[{idx_p}] ('deconvolve') requires 'preset_file' or inline 'regions_config'."
                            )
            else:
                _validate_series_list(p_it.get("series"), f"composite_figure.panels[{idx_p}]({raw_pt})")
    elif mode in ("raw_preview", "deconvolve", "replot_deconv", "model_sensitivity", "particle_size", "epr_spectrum", "conductivity"):
        _require_nonempty_str(cfg, "input_file", mode)

    if mode in ("deconvolve", "batch_deconvolve", "model_sensitivity"):
        has_inline_reg = bool(cfg.get("regions_config") or cfg.get("region_config"))
        pf_val_top = cfg.get("preset_file")
        if isinstance(pf_val_top, dict):
            has_valid_pf_top = bool(pf_val_top)
        else:
            pf_raw = str(pf_val_top or "").strip()
            has_valid_pf_top = bool(pf_raw) and not _is_domain_placeholder_path(pf_raw)
        if not has_inline_reg and not has_valid_pf_top:
            raise ValueError(
                f"ERR_CONFIG_PLACEHOLDER: Mode '{mode}' requires a valid 'preset_file' (or inline 'regions_config'/'region_config')."
            )

    checked_refs = collect_domain_config_file_refs(cfg)
    for field_p, raw_ref in checked_refs:
        if _is_domain_placeholder_path(raw_ref):
            raise ValueError(
                f"ERR_CONFIG_PLACEHOLDER: Field '{field_p}' still contains an unfilled template placeholder: {raw_ref!r}."
            )
        if field_p.endswith("preset_file"):
            if not (PRESET_DIR / raw_ref).exists() and not Path(raw_ref).exists():
                raise FileNotFoundError(f"Configured {field_p} not found: {raw_ref}")
        else:
            if not Path(raw_ref).exists():
                raise FileNotFoundError(f"Configured {field_p} not found: {raw_ref}")

    return {
        "title": str(cfg.get("title") or cfg.get("project_title") or cfg.get("sample_name") or f"SciOrigin_{mode}"),
        "journal_spec": eff_js,
        "paper_id": ps_norm["paper_id"] if ps_norm else None,
        "style_preset": style_d.get("preset_id") or style_d.get("name") or cfg.get("style_preset") or origin_theme.DEFAULT_STYLE_PRESET,
        "export_spec": exp_spec_d,
        "checked_files": len(checked_refs),
    }


def _collect_domain_deliverable_files(
    payload: Mapping[str, Any],
    expected_files: Sequence[str],
) -> List[str]:
    """Flatten figure outputs and deliverable paths for unified `validator.audit_rendered_deliverables`."""
    collected: List[str] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        if isinstance(val, (str, Path)):
            s = str(val).strip()
            if s:
                k = s.lower()
                if k not in seen:
                    seen.add(k)
                    collected.append(s)
        elif isinstance(val, Mapping):
            for v in val.values():
                _add(v)
        elif isinstance(val, (list, tuple)):
            for v in val:
                _add(v)

    _add(payload.get("figures"))
    _add(payload.get("opju"))
    for fp in expected_files:
        _add(fp)
    return collected


def _capture_domain_opju_snapshot(saved_opju: Optional[str]) -> Optional[Dict[str, Any]]:
    """Best-effort read-only Origin snapshot for procedural domain modes after native Origin build."""
    if not saved_opju or not isinstance(saved_opju, (str, Path)):
        return None
    opju_p = Path(saved_opju)
    if not opju_p.is_file():
        return None
    try:
        sz = opju_p.stat().st_size
        head = opju_p.read_bytes()[:8]
    except OSError:
        return None
    if sz < 512 or not (head.startswith(b"CPYUA") or head.startswith(b"CPY")):
        return None
    sess_fn = getattr(origin_builder, "origin_session", None)
    open_fn = getattr(origin_builder, "open_working_project", None)
    snap_fn = getattr(origin_builder, "snapshot_origin_project", None)
    if not (callable(sess_fn) and callable(open_fn) and callable(snap_fn)):
        return None
    try:
        with sess_fn() as op:
            open_fn(op, opju_p, readonly=True)
            snap = snap_fn(op)
        return dict(snap) if isinstance(snap, Mapping) else None
    except Exception:
        return None


def _finalize_domain_mode(
    out_dir: Path,
    payload: Dict[str, Any],
    expected_files: List[str],
    findings: List[Dict[str, str]],
    *,
    want_opju_saved: bool,
    use_origin_native: bool,
    export_spec: Mapping[str, Any],
    offline_export_spec: Mapping[str, Any],
    saved_opju: Optional[str] = None,
    style: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Run unified visual QA (`validator.audit_rendered_deliverables`) before `validator.finalize_audit`."""
    deliv_files = _collect_domain_deliverable_files(payload, expected_files)
    domain_fig_hint: Dict[str, Any] = {
        "mode": str(payload.get("mode") or ""),
        "theme": dict(style) if isinstance(style, Mapping) else {},
    }
    audit_deliv_fn = getattr(validator, "audit_rendered_deliverables", None)
    rendered_audit: Optional[Dict[str, Any]] = None
    offline_preview_audit: Optional[Dict[str, Any]] = None

    if use_origin_native:
        opju_snapshot = _capture_domain_opju_snapshot(saved_opju)
        if callable(audit_deliv_fn) and (deliv_files or opju_snapshot):
            try:
                rendered_audit = audit_deliv_fn(
                    deliv_files,
                    fig_spec=domain_fig_hint,
                    export_spec=export_spec,
                    opju_snapshot=opju_snapshot,
                    offline_mode=False,
                )
            except Exception as aud_exc:
                aud_err = {
                    "level": "ERROR_RENDER_AUDIT",
                    "code": "ERR_RENDER_AUDIT_EXCEPTION",
                    "region": "Rendered_Audit",
                    "detail": str(aud_exc),
                }
                findings.append(aud_err)
                rendered_audit = {
                    "status": "error",
                    "passed": False,
                    "passed_file_integrity": False,
                    "blocking_errors": [aud_err],
                    "findings": [aud_err],
                }
    else:
        preview_files = [
            fp
            for fp in deliv_files
            if Path(fp).suffix.lower() in (".png", ".tif", ".tiff", ".jpg", ".jpeg", ".pdf")
        ]
        if callable(audit_deliv_fn) and preview_files:
            offline_exp_for_audit: Dict[str, Any] = {
                "crop": "tight",
                "compression": str(offline_export_spec.get("compression") or "lzw"),
            }
            if offline_export_spec.get("dpi") is not None:
                try:
                    d_val = int(round(float(offline_export_spec["dpi"])))
                    if d_val > 0:
                        offline_exp_for_audit["dpi"] = d_val
                except (TypeError, ValueError):
                    pass
            try:
                offline_preview_audit = audit_deliv_fn(
                    preview_files,
                    fig_spec=domain_fig_hint,
                    export_spec=offline_exp_for_audit,
                    opju_snapshot=None,
                    offline_mode=True,
                )
            except Exception as aud_exc:
                aud_err = {
                    "level": "ERROR_RENDER_AUDIT",
                    "code": "ERR_RENDER_AUDIT_EXCEPTION",
                    "region": "Offline_Preview_Audit",
                    "detail": str(aud_exc),
                }
                findings.append(aud_err)
                offline_preview_audit = {
                    "status": "error",
                    "passed": False,
                    "passed_file_integrity": False,
                    "blocking_errors": [aud_err],
                    "findings": [aud_err],
                }
        if offline_preview_audit is not None:
            payload["offline_preview_audit"] = offline_preview_audit
        rendered_audit = validator.skipped_rendered_audit(
            reason="offline_preview",
            offline_preview=offline_preview_audit,
        )

    return validator.finalize_audit(
        out_dir,
        payload,
        expected_files,
        findings,
        do_origin=want_opju_saved,
        rendered_audit=rendered_audit,
        native_origin_used=use_origin_native,
    )


def run_domain_mode(
    cfg: Dict[str, Any],
    mode: str,
    out_dir: Path,
    raw_out_dir: Path,
    *,
    skip_origin: bool,
    findings: List[Dict[str, str]],
) -> Dict[str, Any]:
    """Execute one of the 14 procedural domain characterization modes."""
    style, _, exp_spec_dom, ps_norm = origin_theme.resolve_style_bundle(
        cfg, base_dir=cfg.get("_config_dir"), validate_overrides=True
    )
    eff_js = style.get("journal_spec") or cfg.get("journal_spec") or (ps_norm.get("journal_spec") if ps_norm else None)
    origin_builder.set_active_style(style)
    origin_builder.set_active_export_spec(exp_spec_dom)

    minimal_ticks = bool(style.get("minimal_axes", True))
    box_thickness = float(style.get("figure_box_linewidth", 3.0))

    raw_exp_dom = (
        cfg.get("export")
        if isinstance(cfg.get("export"), dict)
        else (cfg.get("export_spec") if isinstance(cfg.get("export_spec"), dict) else {})
    )
    has_explicit_fmt = any(
        k in raw_exp_dom for k in ("formats", "export_png", "export_pdf", "export_tif")
    ) or any(k in cfg for k in ("export_png", "export_pdf", "export_tif"))
    has_explicit_dpi = (
        any(k in raw_exp_dom for k in ("dpi", "tif_dpi", "png_dpi"))
        or ("tif_dpi" in cfg)
        or bool(eff_js)
    )
    offline_exp_spec_dom = dict(exp_spec_dom)
    if not has_explicit_fmt:
        offline_exp_spec_dom["formats"] = ["png", "tif"]
        offline_exp_spec_dom["export_png"] = True
        offline_exp_spec_dom["export_tif"] = True
        offline_exp_spec_dom["export_pdf"] = False
    if not has_explicit_dpi:
        offline_exp_spec_dom["dpi"] = None
    style["_offline_export_spec"] = offline_exp_spec_dom

    use_origin_native = not bool(skip_origin)
    want_opju_saved = use_origin_native and bool(exp_spec_dom["build_opju"])
    expected_files: List[str] = []
    saved_opju: Optional[str] = None

    def _finish(payload_dict: Dict[str, Any]) -> Dict[str, Any]:
        return _finalize_domain_mode(
            out_dir,
            payload_dict,
            expected_files,
            findings,
            want_opju_saved=want_opju_saved,
            use_origin_native=use_origin_native,
            export_spec=exp_spec_dom,
            offline_export_spec=offline_exp_spec_dom,
            saved_opju=saved_opju if use_origin_native else None,
            style=style,
        )

    if mode == "deconvolve":
        preset_data, merged_regions = _load_explicit_preset_and_regions(cfg)
        raw_sample_name = str(cfg.get("sample_name") if cfg.get("sample_name") is not None else "Sample")
        sample_stem = _safe_stem(raw_sample_name, default="Sample")
        modality = str(cfg.get("modality", "XPS")).strip().upper() or "XPS"
        mod_stem = _safe_stem(modality, default="XPS")
        input_path = Path(cfg["input_file"])

        regions_to_run = cfg.get("regions", list(merged_regions.keys()))
        missing_regs = [r for r in regions_to_run if r not in merged_regions]
        if missing_regs:
            raise KeyError(
                f"Region(s) {missing_regs} have no model definition in chosen preset/regions_config. "
                "Do not force-fit unmodeled regions; use mode='raw_preview' first or provide explicit `regions_config`."
            )

        charge_shift, charge_anchor_note, anchor_cfg = (
            _resolve_xps_charge_referencing(input_path, cfg, preset_data, findings, finding_region="C1s")
            if modality == "XPS"
            else (0.0, "non_xps", None)
        )

        regions_results: Dict[str, Dict[str, Any]] = {}
        figure_outputs: Dict[str, Dict[str, str]] = {}
        metrics_digest: Dict[str, Any] = {}
        laser_nm = float(preset_data.get("laser_wavelength_nm", 532.0))

        for reg in regions_to_run:
            reg_cfg = merged_regions[reg]
            shift_use = charge_shift if modality == "XPS" else 0.0
            fit_res = _fit_single_deconv_region(
                input_path, modality, reg, reg_cfg, shift_use, charge_anchor_note, findings, reg, laser_nm=laser_nm
            )
            regions_results[reg] = fit_res
            metrics_digest[reg] = {
                "nrmse_pct": round(fit_res["nrmse_pct"], 3),
                "r_squared": round(fit_res["r_squared"], 5),
                "snr": fit_res.get("snr"),
                "audit_summary": fit_res.get("audit_summary"),
                "charge_shift_eV": round(shift_use, 4),
                "charge_anchor": fit_res["charge_anchor_note"],
                "components": [
                    {
                        "name": m["name"],
                        "center": round(m["center"], 3),
                        "fwhm": round(m["fwhm"], 3),
                        "area_pct": round(m["area_pct"], 2),
                        "subgroup_pct": round(m["subgroup_pct"], 2) if m["subgroup_pct"] is not None else None,
                    }
                    for m in fit_res["components"]
                ],
                "extra_ratios": {k: round(v, 3) for k, v in fit_res["extra_ratios"].items()},
            }

        if modality == "XPS":
            cross_cfg = preset_data.get("charge_referencing", {}).get("cross_check_anchor")
            findings.extend(
                validator.audit_xps_inter_region_charging(
                    regions_results, cross_check_cfg=cross_cfg, primary_anchor_cfg=anchor_cfg
                )
            )

        xlsx_path = excel_exporter.export_deconv_workbook(
            regions_results, raw_out_dir / f"{sample_stem}_{mod_stem}拟合数据汇总.xlsx", sample_name=raw_sample_name
        )
        expected_files.append(xlsx_path)

        used_reg_stems: set[str] = set()
        reg_to_stem = {
            reg: origin_project_io.allocate_unique_file_stem(reg, used_reg_stems, default="Region")
            for reg in regions_results.keys()
        }
        if use_origin_native:
            stem_to_raw_reg = {st_v: r_k for r_k, st_v in reg_to_stem.items()}
            native_reg_results = {reg_to_stem[r_k]: r_v for r_k, r_v in regions_results.items()}
            raw_reg_titles = cfg.get("region_titles") if isinstance(cfg.get("region_titles"), dict) else {}
            native_reg_titles = {reg_to_stem[r_k]: raw_reg_titles.get(r_k, r_k) for r_k in regions_results.keys()}
            native_fig_out: Dict[str, Dict[str, str]] = {}
            opju_dest = (out_dir / f"{sample_stem}_{mod_stem}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{sample_stem}_{mod_stem}.opju")
            saved_opju = origin_builder.build_deconv_opju(
                native_reg_results,
                opju_dest,
                sample_name=sample_stem,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                stem_template=f"{{sample}}_{{reg}}_{mod_stem}",
                region_titles=native_reg_titles,
                exported_figures_out=native_fig_out,
            )
            for st_k, fg in native_fig_out.items():
                figure_outputs[stem_to_raw_reg.get(st_k, st_k)] = fg
            opju_path = saved_opju if want_opju_saved else None
            for fg in figure_outputs.values():
                expected_files.extend(fg.values())
            if opju_path:
                expected_files.append(opju_path)
        else:
            plt_mod = _lazy_plotter()
            for reg, fit_res in regions_results.items():
                reg_title = cfg.get("region_titles", {}).get(reg, reg)
                reg_stem = reg_to_stem[reg]
                figure_outputs[reg] = plt_mod.plot_deconvolution(
                    fit_res, out_dir / f"{sample_stem}_{reg_stem}_{mod_stem}", region_title=reg_title, sample_title=raw_sample_name, style=style
                )
                expected_files.extend(figure_outputs[reg].values())
            opju_path = None

        return _finish(
            {
                "status": "success",
                "mode": mode,
                "sample": raw_sample_name,
                "charge_anchor": charge_anchor_note,
                "xlsx": xlsx_path,
                "opju": opju_path,
                "figures": figure_outputs,
                "metrics": metrics_digest,
            }
        )

    if mode == "batch_deconvolve":
        preset_data, merged_regions = _load_explicit_preset_and_regions(cfg)
        modality = str(cfg.get("modality", "Raman")).strip().upper() or "Raman"
        mod_stem = _safe_stem(modality, default="Raman")
        title = _resolve_safe_domain_title(cfg, default=f"Batch_{mod_stem}")
        reg_name = cfg["region"]
        if reg_name not in merged_regions:
            raise KeyError(f"Region '{reg_name}' not found in chosen preset/regions_config.")
        reg_cfg = merged_regions[reg_name]
        laser_nm = float(preset_data.get("laser_wavelength_nm", 532.0))

        cohort_aggregates: List[Dict[str, Any]] = []
        all_individual_rows: List[Dict[str, Any]] = []
        panel_items: List[Dict[str, Any]] = []
        used_sample_stems: set[str] = set()

        for idx_sm, s_spec in enumerate(cfg["samples"]):
            sid = str(s_spec["id"])
            sid_stem = origin_project_io.allocate_unique_file_stem(
                sid, used_sample_stems, default=f"Sample_{idx_sm + 1}"
            )
            sname = s_spec.get("name", sid)
            rep_files = s_spec.get("replicates") or [s_spec["file"]]
            rep_fits: List[Tuple[str, Dict[str, Any]]] = []

            for rf in rep_files:
                rf_p = Path(rf)
                if modality == "XPS":
                    shift, anc_note, _ = _resolve_xps_charge_referencing(
                        rf_p, cfg, preset_data, findings, finding_region=f"{sid}:C1s", override_manual_shift=s_spec.get("charge_shift_eV")
                    )
                else:
                    shift, anc_note = 0.0, "non_xps"

                f_res = _fit_single_deconv_region(
                    rf_p, modality, reg_name, reg_cfg, shift, anc_note, findings, f"{sid}:{rf_p.name}", laser_nm=laser_nm
                )
                rep_fits.append((str(rf_p), f_res))

                ind_row: Dict[str, Any] = {
                    "Sample_ID": sid,
                    "Sample_Name": sname,
                    "Spot_File": rf_p.name,
                    "NRMSE_pct": round(f_res["nrmse_pct"], 3),
                    "R_squared": round(f_res["r_squared"], 5),
                }
                for rk, rv in f_res["extra_ratios"].items():
                    ind_row[rk] = round(rv, 4)
                for m in f_res["components"]:
                    ind_row[f"{m['name']}_Center"] = round(m["center"], 3)
                    ind_row[f"{m['name']}_FWHM"] = round(m["fwhm"], 3)
                    ind_row[f"{m['name']}_AreaPct"] = round(m["area_pct"], 3)
                all_individual_rows.append(ind_row)

            agg = _lazy_fitting().aggregate_replicate_deconvolutions(rep_fits)
            cohort_aggregates.append({"id": sid, "name": sname, "agg": agg})
            panel_items.append({"name": sname, "fit": agg["representative_fit"]})

            sub_raw = raw_out_dir / "单样品代表谱"
            rep_xlsx = excel_exporter.export_deconv_workbook(
                {reg_name: agg["representative_fit"]}, sub_raw / f"{sid_stem}_{mod_stem}_代表谱数据.xlsx", sample_name=sid
            )
            expected_files.append(rep_xlsx)

        comp_defs = reg_cfg["components"]
        comp_labels = [c.get("label", c["name"]) for c in comp_defs]
        comp_names_plain = [c["name"] for c in comp_defs]
        comp_colors = [c.get("color", "#3E86DE") for c in comp_defs]
        sample_short_labels = [e["id"] for e in cohort_aggregates]
        pct_matrix = np.array(
            [[e["agg"]["component_stats"][cn]["area_pct_mean"] for cn in comp_names_plain] for e in cohort_aggregates],
            dtype=float,
        )

        master_xlsx = excel_exporter.export_batch_deconv_master_workbook(
            cohort_aggregates,
            all_individual_rows,
            raw_out_dir / f"全部样品_{title}_分峰统计总表.xlsx",
            comparisons=cfg.get("comparisons"),
        )
        expected_files.append(master_xlsx)

        if use_origin_native:
            batch_figs: Dict[str, Dict[str, str]] = {}
            opju_dest = (out_dir / f"{title}_Master.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}_Master.opju")
            saved_opju = origin_builder.build_batch_deconv_opju(
                cohort_aggregates,
                reg_name,
                comp_names_plain,
                comp_colors,
                pct_matrix,
                opju_dest,
                project_title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                grid_ncols=int(cfg.get("grid_ncols", 3)),
                export_dir=out_dir,
                exported_figures_out=batch_figs,
            )
            opju_path = saved_opju if want_opju_saved else None
            grid_figs = batch_figs["panel_grid"]
            bar_figs = batch_figs["stacked_bar"]
            expected_files.extend([*grid_figs.values(), *bar_figs.values()])
            if opju_path:
                expected_files.append(opju_path)
        else:
            plt_mod = _lazy_plotter()
            grid_figs = plt_mod.plot_deconv_grid(
                panel_items, out_dir / f"{title}_PanelGrid", ncols=int(cfg.get("grid_ncols", 3)), style=style
            )
            bar_figs = plt_mod.plot_stacked_bar(
                sample_short_labels, comp_labels, comp_colors, pct_matrix, out_dir / f"{title}_StackedBar", y_label=f"{reg_name} Area Fraction (%)", style=style
            )
            expected_files.extend([*grid_figs.values(), *bar_figs.values()])
            opju_path = None

        cohort_summary = [
            {
                "id": e["id"],
                "representative_spot": Path(e["agg"]["representative_source"]).name,
                "ratios_mean": {k: round(v["mean"], 3) for k, v in e["agg"]["ratio_stats"].items()},
                "area_pct_mean": {k: round(v["area_pct_mean"], 2) for k, v in e["agg"]["component_stats"].items()},
            }
            for e in cohort_aggregates
        ]
        return _finish(
            {
                "status": "success",
                "mode": mode,
                "n_samples": len(cohort_aggregates),
                "total_spectra_fitted": len(all_individual_rows),
                "master_xlsx": master_xlsx,
                "opju": opju_path,
                "figures": {"panel_grid": grid_figs, "stacked_bar": bar_figs},
                "cohort_summary": cohort_summary,
            }
        )

    if mode == "waterfall":
        modality = str(cfg.get("modality", "XRD")).strip().upper() or "XRD"
        mod_stem = _safe_stem(modality, default="XRD")
        title = _resolve_safe_domain_title(cfg, default=f"{mod_stem}_Waterfall")
        invert_x = bool(cfg.get("invert_x", modality in ("FTIR", "XPS")))
        x_label = cfg.get("x_label", "$2\\theta$ (deg.)" if modality == "XRD" else "Wavenumber (cm$^{-1}$)")
        y_label = cfg.get("y_label", "Intensity (a.u.)")
        x_win = tuple(cfg["x_window"]) if "x_window" in cfg else None
        markers = cfg.get("markers", [])
        reference_sticks = cfg.get("reference_sticks", [])
        norm_each_wf = bool(cfg.get("normalize_each", True))

        raw_series, feature_rows = _load_waterfall_raw_series(cfg["series"], modality, markers=markers)

        if use_origin_native:
            n_s = len(raw_series)
            if norm_each_wf:
                default_step = 1.24 if n_s <= 3 else (1.18 if n_s <= 5 else 1.12)
            else:
                default_step = 0.58 if n_s <= 2 else (0.52 if n_s <= 4 else 0.46)
            proc_curves = tc.prepare_waterfall_curves(
                raw_series,
                style,
                x_window=x_win,
                normalize_each=norm_each_wf,
                offset_step=float(cfg.get("offset_step", default_step)),
                norm_exclude_windows=cfg.get("norm_exclude_windows"),
                clip_top_factor=cfg.get("clip_top_factor"),
            )
            fig_paths: Dict[str, str] = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_waterfall_opju(
                proc_curves,
                opju_dest,
                x_label=x_label,
                y_label=y_label,
                invert_x=invert_x,
                project_title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                markers=markers,
                reference_sticks=reference_sticks,
                export_spec=exp_spec_dom,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            plt_mod = _lazy_plotter()
            fig_paths, proc_curves = plt_mod.plot_waterfall(
                raw_series,
                out_dir / title,
                x_label=x_label,
                y_label=y_label,
                invert_x=invert_x,
                x_window=x_win,
                markers=markers,
                reference_sticks=reference_sticks,
                normalize_each=norm_each_wf,
                offset_step=float(cfg.get("offset_step", 1.24 if len(raw_series) <= 3 else 1.18)),
                norm_exclude_windows=cfg.get("norm_exclude_windows"),
                clip_top_factor=cfg.get("clip_top_factor"),
                style=style,
                export_spec=offline_exp_spec_dom,
            )
            opju_path = None

        xlsx_path = excel_exporter.export_waterfall_workbook(
            proc_curves, raw_out_dir / f"{title}_原始与偏移汇总.xlsx", x_header=modality, feature_rows=feature_rows or None
        )
        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finish(
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths, "feature_count": len(feature_rows)}
        )

    if mode == "nyquist":
        title = _resolve_safe_domain_title(cfg, default="EIS_Nyquist")
        add_inset = bool(cfg.get("add_hf_inset", True))
        eis_series = _load_nyquist_series(cfg["series"], style["series_palette"])

        xlsx_path = excel_exporter.export_nyquist_workbook(eis_series, raw_out_dir / f"{title}_阻抗数据汇总.xlsx")
        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_nyquist_opju(
                eis_series,
                opju_dest,
                project_title=title,
                add_hf_inset=add_inset,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _lazy_plotter().plot_nyquist(eis_series, out_dir / title, add_hf_inset=add_inset, style=style)
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finish(
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths}
        )

    if mode == "bet_porosity":
        title = _resolve_safe_domain_title(cfg, default="BET_Porosity")
        parsers_mod = _lazy_parsers()
        iso = parsers_mod.parse_bet_isotherm(cfg["isotherm_file"])
        psd = parsers_mod.parse_bet_psd(cfg["psd_file"])
        bet_sa = cfg.get("bet_surface_area_m2_g")
        xlsx_path = excel_exporter.export_bet_workbook(iso, psd, raw_out_dir / f"{title}_吸脱附与孔径汇总.xlsx", bet_area=bet_sa)

        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_bet_opju(
                iso,
                psd,
                opju_dest,
                title=title,
                bet_surface_area_m2_g=bet_sa,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _lazy_plotter().plot_bet_dual(iso, psd, out_dir / title, bet_surface_area_m2_g=bet_sa, style=style)
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finish(
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths, "max_adsorbed_cm3_g": round(iso["max_vol_cm3_g"], 2)}
        )

    if mode == "particle_size":
        title = _resolve_safe_domain_title(cfg, default="Particle_Size_Distribution")
        sample_name = str(cfg.get("sample_name") if cfg.get("sample_name") is not None else "Sample")
        ps = _lazy_parsers().parse_mastersizer_xls(cfg["input_file"])
        xlims = tuple(cfg["x_limits"]) if "x_limits" in cfg else None
        xlsx_path = excel_exporter.export_particle_size_workbook(ps, raw_out_dir / f"{title}_粒度分布汇总.xlsx", sample_name=sample_name)

        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_particle_size_opju(
                ps,
                opju_dest,
                title=title,
                x_limits=xlims,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _lazy_plotter().plot_particle_size_log(
                ps, out_dir / title, sample_title=sample_name, x_limits=xlims or (0.5, 200.0), style=style
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finish(
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths, "metrics": ps["metrics"]}
        )

    if mode == "epr_spectrum":
        title = _resolve_safe_domain_title(cfg, default="EPR_Derivative")
        sample_name = str(cfg.get("sample_name") if cfg.get("sample_name") is not None else "Sample")
        parsed = _lazy_parsers().parse_epr(cfg["input_file"])
        epr_m = _lazy_fitting().analyze_epr_derivative(parsed["x"], parsed["y"])
        xlsx_path = excel_exporter.export_epr_workbook(
            parsed["x"], parsed["y"], epr_m, raw_out_dir / f"{title}_顺磁数据汇总.xlsx", x_label=parsed.get("x_label", "g-factor").replace("$", "")
        )

        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_epr_opju(
                parsed["x"],
                epr_m,
                opju_dest,
                x_label=parsed.get("x_label", "g-factor"),
                title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _lazy_plotter().plot_epr_derivative(
                parsed["x"], epr_m, out_dir / title, x_label=parsed.get("x_label", "$g$-factor"), sample_title=sample_name, style=style
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finish(
            {
                "status": "success",
                "mode": mode,
                "xlsx": xlsx_path,
                "opju": opju_path,
                "figures": fig_paths,
                "zero_crossing_center": round(epr_m["center_zero_crossing"], 5),
                "peak_to_peak_width": round(epr_m["peak_to_peak_width"], 5),
            }
        )

    if mode == "conductivity":
        title = _resolve_safe_domain_title(cfg, default="Powder_Conductivity")
        sample_name = str(cfg.get("sample_name") if cfg.get("sample_name") is not None else "Sample")
        log_cond = bool(cfg.get("log_conductivity", True))
        cond = _lazy_parsers().parse_conductivity_xlsx(cfg["input_file"])
        xlsx_path = excel_exporter.export_conductivity_workbook(cond, raw_out_dir / f"{title}_电导与压实汇总.xlsx")

        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_conductivity_opju(
                cond,
                opju_dest,
                title=title,
                log_conductivity=log_cond,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _lazy_plotter().plot_conductivity_pressure(
                cond, out_dir / title, sample_title=sample_name, log_conductivity=log_cond, style=style
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finish(
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths}
        )

    if mode == "xy_trend":
        import pandas as pd

        title = _resolve_safe_domain_title(cfg, default="XY_Trend")
        x_label = cfg.get("x_label", "X")
        y_label = cfg.get("y_label", "Y")
        log_x = bool(cfg.get("log_x", False))
        log_y = bool(cfg.get("log_y", False))
        invert_x = bool(cfg.get("invert_x", False))
        show_mk = bool(cfg.get("show_markers", True))
        pal = style["series_palette"]

        series_list: List[Dict[str, Any]] = []
        for idx, s_spec in enumerate(cfg["series"]):
            fp = Path(s_spec["file"])
            xc = s_spec.get("x_col", 0)
            yc = s_spec.get("y_col", 1)
            if fp.suffix.lower() in (".xlsx", ".xlsm", ".xls", ".csv", ".tsv"):
                df = tc.load_dataframe_sheet(
                    fp, sheet=s_spec.get("sheet", 0), header_row=s_spec.get("header", 0 if isinstance(xc, str) else None)
                )
                xc_n = tc.resolve_column(df, xc)
                yc_n = tc.resolve_column(df, yc)
                xv = pd.to_numeric(df[xc_n], errors="coerce").to_numpy(dtype=float)
                yv = pd.to_numeric(df[yc_n], errors="coerce").to_numpy(dtype=float)
                mask = np.isfinite(xv) & np.isfinite(yv)
                xv, yv = xv[mask], yv[mask]
            else:
                parsed = _lazy_parsers().parse_xy_text(fp, despike=False, x_col=int(xc), y_col=int(yc))
                xv, yv = parsed["x"], parsed["y"]
            series_list.append(
                {
                    "name": _RAW_NAME_EXT_RE.sub("", s_spec["name"]),
                    "x": xv,
                    "y": yv,
                    "color": s_spec.get("color") or pal[idx % len(pal)],
                }
            )

        xlsx_path = excel_exporter.export_xy_series_workbook(series_list, raw_out_dir / f"{title}_曲线数据汇总.xlsx")
        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_xy_trend_opju(
                series_list,
                opju_dest,
                x_label=x_label,
                y_label=y_label,
                log_x=log_x,
                log_y=log_y,
                invert_x=invert_x,
                show_markers=show_mk,
                title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _lazy_plotter().plot_xy_multi_series(
                series_list,
                out_dir / title,
                x_label=x_label,
                y_label=y_label,
                log_x=log_x,
                log_y=log_y,
                invert_x=invert_x,
                show_markers=show_mk,
                style=style,
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finish(
            {"status": "success", "mode": mode, "xlsx": xlsx_path, "opju": opju_path, "figures": fig_paths}
        )

    if mode == "neware_galvanostatic":
        title = _resolve_safe_domain_title(cfg, default="Neware_Rate_Discharge")
        v_cut = cfg.get("voltage_cutoff")
        req_basis = cfg.get("capacity_basis", "auto")
        rate_items = _load_neware_discharge_items(cfg["series"], style["series_palette"], v_cut)

        all_have_mass = all(bool(it["has_active_mass"]) for it in rate_items)
        if req_basis == "specific_mAh_g" and not all_have_mass:
            missing_l = [it["source_file"] for it in rate_items if not it["has_active_mass"]]
            raise ValueError(f"capacity_basis='specific_mAh_g' requested, but active mass (mg) is missing for: {missing_l}")
        cap_basis = "raw_mAh" if (req_basis == "raw_mAh" or not all_have_mass) else "specific_mAh_g"
        findings.extend(validator.audit_neware_mass(rate_items, cap_basis))

        q_key = "specific_capacity_mAh_g" if cap_basis == "specific_mAh_g" else "capacity_mAh"
        plot_x_label = _resolve_capacity_axis_label(cfg.get("x_label"), cap_basis, findings, origin_plain=False)
        origin_xl = _resolve_capacity_axis_label(cfg.get("x_label"), cap_basis, [], origin_plain=True)

        plot_series = [
            {
                "name": it["name"],
                "x": it[q_key],
                "y": it["voltage_V"],
                "color": it["color"],
                "plot_type": "l",
            }
            for it in rate_items
        ]
        xlsx_path = excel_exporter.export_neware_rate_workbook(
            rate_items, raw_out_dir / f"{title}_倍率放电与能量汇总.xlsx", capacity_basis=cap_basis
        )

        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_xy_trend_opju(
                plot_series,
                opju_dest,
                x_label=origin_xl,
                y_label=cfg.get("y_label", "Voltage (V vs. Li/Li^+)").replace("$", ""),
                show_markers=False,
                title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _lazy_plotter().plot_xy_multi_series(
                plot_series,
                out_dir / title,
                x_label=plot_x_label,
                y_label=cfg.get("y_label", "Voltage (V vs. Li/Li$^+$)"),
                show_markers=False,
                style=style,
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        metrics_out = [
            {
                "name": it["name"],
                "has_active_mass": it["has_active_mass"],
                "mass_mg": it["mass_mg"],
                "capacity_mAh": round(it["max_capacity_mAh"], 4),
                "specific_capacity_mAh_g": round(it["max_capacity_mAh_g"], 2) if it.get("max_capacity_mAh_g") is not None else None,
                "median_voltage_V": round(it["median_voltage_V"], 4),
                "energy_mWh": round(it["max_energy_mWh"], 4),
                "specific_energy_Wh_kg": round(it["max_energy_Wh_kg"], 1) if it.get("max_energy_Wh_kg") is not None else None,
            }
            for it in rate_items
        ]
        return _finish(
            {
                "status": "success",
                "mode": mode,
                "capacity_basis": cap_basis,
                "xlsx": xlsx_path,
                "opju": opju_path,
                "figures": fig_paths,
                "electrochem_metrics": metrics_out,
            }
        )

    if mode == "raw_preview":
        raw_sample_name = str(cfg.get("sample_name") if cfg.get("sample_name") is not None else "Sample")
        sample_stem = _safe_stem(raw_sample_name, default="Sample")
        modality = str(cfg.get("modality", "XPS")).strip().upper() or "XPS"
        mod_stem = _safe_stem(modality, default="XPS")
        input_path = Path(cfg["input_file"])
        regions = cfg.get("regions", ["C1s"])
        shift_use, shift_note, _ = (
            _resolve_xps_charge_referencing(input_path, cfg, {}, findings, finding_region="C1s", default_auto=False)
            if modality == "XPS"
            else (0.0, "non_xps", None)
        )

        parsers_mod = _lazy_parsers()
        fitting_mod = _lazy_fitting()
        raw_regions: Dict[str, Dict[str, Any]] = {}
        fig_outputs: Dict[str, Dict[str, str]] = {}
        preview_metrics: Dict[str, Any] = {}
        for reg in regions:
            parsed = (
                parsers_mod.parse_xps_avantage(input_path, reg)
                if modality == "XPS"
                else parsers_mod.parse_xy_text(input_path, despike=True)
            )
            xv = parsed["x"] + (shift_use if modality == "XPS" else 0.0)
            yv = parsed["y"]
            if "x_window" in cfg:
                wlo, whi = min(cfg["x_window"]), max(cfg["x_window"])
                m = (xv >= wlo) & (xv <= whi)
                if np.sum(m) >= 5:
                    xv, yv = xv[m], yv[m]
            snr_val = parsers_mod._estimate_snr_quick(yv)
            pk_x = float(xv[int(np.argmax(yv - fitting_mod.linear_baseline(xv, yv)))])
            inv_x = bool(cfg.get("invert_x", modality in ("XPS", "FTIR")))
            xl = cfg.get("x_label", "Binding Energy (eV)" if modality == "XPS" else "Wavenumber (cm$^{-1}$)")
            yl = cfg.get("y_label", "Intensity (Counts / s)" if modality == "XPS" else "Intensity (a.u.)")
            raw_regions[reg] = {
                "x": xv,
                "y": yv,
                "invert_x": inv_x,
                "x_label": xl,
                "y_label": yl,
                "snr": snr_val,
                "peak_x": pk_x,
            }
            preview_metrics[reg] = {
                "x_range": [round(float(xv.min()), 2), round(float(xv.max()), 2)],
                "max_peak_pos": round(pk_x, 2),
                "approx_snr": snr_val,
                "trace_signal_flag": snr_val < 3.5,
            }
            if snr_val < 3.5:
                findings.append({"level": "INFO_TRACE_SIGNAL", "region": reg, "detail": f"Raw spectrum SNR={snr_val:.1f} < 3.5 (near background/noise)."})

        xlsx_path = excel_exporter.export_raw_preview_workbook(
            raw_regions, raw_out_dir / f"{sample_stem}_{mod_stem}_RawPreview.xlsx", sample_name=raw_sample_name
        )
        expected_files.append(xlsx_path)

        used_raw_reg_stems: set[str] = set()
        raw_reg_to_stem = {
            reg: origin_project_io.allocate_unique_file_stem(reg, used_raw_reg_stems, default="Region")
            for reg in raw_regions.keys()
        }
        if use_origin_native:
            stem_to_raw_reg_rp = {st_v: r_k for r_k, st_v in raw_reg_to_stem.items()}
            native_raw_regions = {raw_reg_to_stem[r_k]: r_v for r_k, r_v in raw_regions.items()}
            native_fig_rp: Dict[str, Dict[str, str]] = {}
            opju_dest = (out_dir / f"{sample_stem}_{mod_stem}_RawPreview.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{sample_stem}_{mod_stem}_RawPreview.opju")
            saved_opju = origin_builder.build_raw_preview_opju(
                native_raw_regions,
                opju_dest,
                sample_name=sample_stem,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                exported_figures_out=native_fig_rp,
            )
            for st_k, fg in native_fig_rp.items():
                fig_outputs[stem_to_raw_reg_rp.get(st_k, st_k)] = fg
            opju_path = saved_opju if want_opju_saved else None
            for fg in fig_outputs.values():
                expected_files.extend(fg.values())
            if opju_path:
                expected_files.append(opju_path)
        else:
            plt_mod = _lazy_plotter()
            for reg, d in raw_regions.items():
                reg_stem = raw_reg_to_stem[reg]
                fig_outputs[reg] = plt_mod.plot_raw_spectrum(
                    d["x"],
                    d["y"],
                    out_dir / f"{sample_stem}_{reg_stem}_RawPreview",
                    region_title=cfg.get("region_titles", {}).get(reg, reg),
                    sample_title=raw_sample_name,
                    x_label=d["x_label"],
                    y_label=d["y_label"],
                    invert_x=d["invert_x"],
                    snr=d["snr"],
                    peak_x=d["peak_x"],
                    style=style,
                )
                expected_files.extend(fig_outputs[reg].values())
            opju_path = None

        return _finish(
            {
                "status": "success",
                "mode": mode,
                "sample": raw_sample_name,
                "charge_anchor": shift_note,
                "xlsx": xlsx_path,
                "opju": opju_path,
                "figures": fig_outputs,
                "preview_metrics": preview_metrics,
            }
        )

    if mode == "model_sensitivity":
        preset_data, _ = _load_explicit_preset_and_regions(cfg)
        raw_sample_name = str(cfg.get("sample_name") if cfg.get("sample_name") is not None else "Sample")
        sample_stem = _safe_stem(raw_sample_name, default="Sample")
        modality = cfg.get("modality", "XPS").upper()
        reg_name = cfg["region"]
        input_path = Path(cfg["input_file"])

        cand_models = cfg.get("models") or preset_data.get("candidate_models", {}).get(reg_name)
        if not cand_models or not isinstance(cand_models, dict):
            raise KeyError(f"No candidate_models defined for region '{reg_name}' in preset or config.")

        shift_use, shift_note, _ = (
            _resolve_xps_charge_referencing(input_path, cfg, preset_data, findings, finding_region="C1s")
            if modality == "XPS"
            else (0.0, "non_xps", None)
        )
        parsers_mod = _lazy_parsers()
        parsed = (
            parsers_mod.parse_xps_avantage(input_path, reg_name)
            if modality == "XPS"
            else parsers_mod.parse_xy_text(input_path, despike=True)
        )

        panel_items = []
        model_rows: List[Dict[str, Any]] = []
        comp_pct_collector: Dict[str, Dict[str, Any]] = {}
        model_summaries: Dict[str, Any] = {}

        for mid, rcfg in cand_models.items():
            f_res = _lazy_fitting().deconvolve_spectrum(parsed["x"], parsed["y"], rcfg, charge_shift_eV=shift_use)
            f_res["charge_anchor_note"] = shift_note
            findings.extend(validator.audit_deconv_region(f"{reg_name}:{mid}", f_res, rcfg))
            panel_items.append({"name": mid, "fit": f_res})
            model_summaries[mid] = {
                "title": rcfg.get("title", mid),
                "rationale": rcfg.get("rationale", ""),
                "nrmse_pct": round(f_res["nrmse_pct"], 3),
                "r_squared": round(f_res["r_squared"], 5),
                "audit_summary": f_res.get("audit_summary"),
                "components": [
                    {
                        "name": m["name"],
                        "center": round(m["center"], 3),
                        "fwhm": round(m["fwhm"], 3),
                        "area_pct": round(m["area_pct"], 2),
                        "subgroup_pct": round(m["subgroup_pct"], 2) if m["subgroup_pct"] is not None else None,
                    }
                    for m in f_res["components"]
                ],
            }
            for m in f_res["components"]:
                model_rows.append(
                    {
                        "Model_ID": mid,
                        "NRMSE_pct": round(f_res["nrmse_pct"], 3),
                        "R_squared": round(f_res["r_squared"], 5),
                        "Component": m["name"],
                        "Center_eV": round(m["center"], 3),
                        "FWHM_eV": round(m["fwhm"], 3),
                        "Area_pct": round(m["area_pct"], 2),
                        "Subgroup_pct": round(m["subgroup_pct"], 2) if m["subgroup_pct"] is not None else None,
                        "Audit_Flags": f_res.get("audit_summary"),
                        "Rationale": rcfg.get("rationale", ""),
                    }
                )
                comp_pct_collector.setdefault(m["name"], {"total": [], "sub": []})
                comp_pct_collector[m["name"]]["total"].append((mid, round(m["area_pct"], 2)))
                if m["subgroup_pct"] is not None:
                    comp_pct_collector[m["name"]]["sub"].append((mid, round(m["subgroup_pct"], 2)))

        comp_ranges = []
        for cname, bucket in comp_pct_collector.items():
            tot_vals = [v for _, v in bucket["total"]]
            sub_vals = [v for _, v in bucket["sub"]]
            comp_ranges.append(
                {
                    "Component": cname,
                    "Models_Present": len(tot_vals),
                    "AreaPct_Min": min(tot_vals),
                    "AreaPct_Max": max(tot_vals),
                    "AreaPct_Swing": round(max(tot_vals) - min(tot_vals), 2),
                    "SubgroupPct_Min": min(sub_vals) if sub_vals else None,
                    "SubgroupPct_Max": max(sub_vals) if sub_vals else None,
                    "Sensitivity_Note": "MODEL_SENSITIVE (>10% swing)" if (max(tot_vals) - min(tot_vals) > 10.0) else "ROBUST (<=10% swing)",
                }
            )

        reg_stem = _safe_stem(reg_name, default="Region")
        title = _resolve_safe_domain_title(cfg, default=f"{sample_stem}_{reg_stem}_CandidateModels")
        xlsx_path = excel_exporter.export_model_sensitivity_workbook(
            model_rows, comp_ranges, raw_out_dir / f"{title}_模型敏感性与触界对比.xlsx"
        )
        expected_files.append(xlsx_path)

        if use_origin_native:
            grid_figs = {}
            opju_dest = (out_dir / f"{title}.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}.opju")
            saved_opju = origin_builder.build_deconv_grid_opju(
                panel_items,
                opju_dest,
                ncols=int(cfg.get("grid_ncols", 2)),
                project_title=title,
                minimal_ticks=minimal_ticks,
                box_thickness=2.2,
                export_dir=out_dir,
                export_stem=f"{title}_Grid",
                exported_figures_out=grid_figs,
            )
            opju_path = saved_opju if want_opju_saved else None
            expected_files.extend(grid_figs.values())
            if opju_path:
                expected_files.append(opju_path)
        else:
            grid_figs = _lazy_plotter().plot_deconv_grid(
                panel_items, out_dir / f"{title}_Grid", ncols=int(cfg.get("grid_ncols", 2)), style=style
            )
            expected_files.extend(grid_figs.values())
            opju_path = None

        return _finish(
            {
                "status": "success",
                "mode": mode,
                "sample": raw_sample_name,
                "region": reg_name,
                "charge_anchor": shift_note,
                "xlsx": xlsx_path,
                "opju": opju_path,
                "figures": {"comparison_grid": grid_figs},
                "model_summaries": model_summaries,
                "component_sensitivity_ranges": comp_ranges,
            }
        )

    if mode == "replot_deconv":
        raw_sample_name = str(cfg.get("sample_name") if cfg.get("sample_name") is not None else "Sample")
        sample_stem = _safe_stem(raw_sample_name, default="Sample")
        input_path = Path(cfg["input_file"])
        sheets = cfg["sheets"]
        pal = style["deconv_colors"]["components"]
        regions_results = {}
        fig_outputs = {}
        replot_digest: Dict[str, Any] = {}
        parsers_mod = _lazy_parsers()

        for sh_name in sheets:
            fit_res = parsers_mod.parse_fitted_deconv_excel(input_path, sh_name, palette=pal, invert_x=cfg.get("invert_x"))
            regions_results[sh_name] = fit_res
            replot_digest[sh_name] = {
                "nrmse_pct": round(fit_res["nrmse_pct"], 4),
                "r_squared": round(fit_res["r_squared"], 5),
                "components": [
                    {"name": m["name"], "peak_at_x": round(m["center"], 3), "area_pct": round(m["area_pct"], 2)}
                    for m in fit_res["components"]
                ],
            }

        used_sh_stems: set[str] = set()
        sh_to_stem = {
            sh_n: origin_project_io.allocate_unique_file_stem(sh_n, used_sh_stems, default="Sheet")
            for sh_n in regions_results.keys()
        }
        if use_origin_native:
            stem_to_raw_sh = {st_v: s_k for s_k, st_v in sh_to_stem.items()}
            native_sh_results = {sh_to_stem[s_k]: s_v for s_k, s_v in regions_results.items()}
            raw_sh_titles = cfg.get("region_titles") if isinstance(cfg.get("region_titles"), dict) else {}
            native_sh_titles = {sh_to_stem[s_k]: raw_sh_titles.get(s_k, s_k) for s_k in regions_results.keys()}
            native_fig_sh: Dict[str, Dict[str, str]] = {}
            opju_dest = (out_dir / f"{sample_stem}_Replotted.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{sample_stem}_Replotted.opju")
            saved_opju = origin_builder.build_deconv_opju(
                native_sh_results,
                opju_dest,
                sample_name=sample_stem,
                minimal_ticks=minimal_ticks,
                box_thickness=box_thickness,
                export_dir=out_dir,
                stem_template="{sample}_{reg}_Replot",
                region_titles=native_sh_titles,
                exported_figures_out=native_fig_sh,
            )
            for st_k, fg in native_fig_sh.items():
                fig_outputs[stem_to_raw_sh.get(st_k, st_k)] = fg
            opju_path = saved_opju if want_opju_saved else None
            for fg in fig_outputs.values():
                expected_files.extend(fg.values())
            if opju_path:
                expected_files.append(opju_path)
        else:
            plt_mod = _lazy_plotter()
            for sh_name, fit_res in regions_results.items():
                reg_title = cfg.get("region_titles", {}).get(sh_name, sh_name)
                sh_stem = sh_to_stem[sh_name]
                fig_outputs[sh_name] = plt_mod.plot_deconvolution(
                    fit_res, out_dir / f"{sample_stem}_{sh_stem}_Replot", region_title=reg_title, sample_title=raw_sample_name, style=style
                )
                expected_files.extend(fig_outputs[sh_name].values())
            opju_path = None

        return _finish(
            {
                "status": "success",
                "mode": mode,
                "sample": raw_sample_name,
                "source_table": str(input_path),
                "opju": opju_path,
                "figures": fig_outputs,
                "replot_metrics": replot_digest,
            }
        )

    if mode == "composite_figure":
        title = _resolve_safe_domain_title(cfg, default="Paper_Composite_Figure")
        pal = style["series_palette"]
        panels_rendered: List[Dict[str, Any]] = []
        panel_charge_refs: Dict[str, Dict[str, Any]] = {}

        for p_cfg in cfg["panels"]:
            ptype = p_cfg["type"]
            pid = p_cfg.get("panel_id", ptype)
            ptitle = p_cfg.get("panel_title", "")

            if ptype == "deconvolve":
                mod = p_cfg.get("modality", "XPS").upper()
                pdata, merged_regs = _load_explicit_preset_and_regions(p_cfg, parent_cfg=cfg)
                reg = p_cfg["region"]
                if reg not in merged_regs:
                    raise KeyError(
                        f"Region '{reg}' in composite panel '{pid}' has no model definition in chosen preset/regions_config."
                    )
                rcfg = merged_regs[reg]
                inp = Path(p_cfg["input_file"])
                if mod == "XPS":
                    shift, shift_note, _ = _resolve_xps_charge_referencing(inp, p_cfg, pdata, findings, finding_region=f"{pid}:{reg}")
                else:
                    shift, shift_note = 0.0, "non_xps"
                f_res = _fit_single_deconv_region(
                    inp,
                    mod,
                    reg,
                    rcfg,
                    shift,
                    shift_note,
                    findings,
                    f"{pid}:{reg}",
                    laser_nm=float(pdata.get("laser_wavelength_nm", 532.0)),
                )
                if mod == "XPS":
                    panel_charge_refs[pid] = {
                        "region": reg,
                        "charge_shift_eV": round(shift, 4),
                        "charge_anchor": shift_note,
                    }
                panels_rendered.append(
                    {
                        "panel_id": pid,
                        "panel_title": ptitle,
                        "panel_type": "deconvolve",
                        "fit_result": f_res,
                        "right_title": p_cfg.get("right_title", ""),
                    }
                )

            elif ptype == "waterfall":
                mod = p_cfg.get("modality", "XRD").upper()
                inv_x = bool(p_cfg.get("invert_x", mod in ("FTIR", "XPS")))
                x_win = tuple(p_cfg["x_window"]) if "x_window" in p_cfg else None
                off_step = float(p_cfg.get("offset_step", 1.18))
                norm_each_p = bool(p_cfg.get("normalize_each", True))
                raw_s, _ = _load_waterfall_raw_series(p_cfg["series"], mod, palette=pal)
                if norm_each_p:
                    proc_c = tc.prepare_waterfall_curves(
                        raw_s,
                        style,
                        x_window=x_win,
                        normalize_each=True,
                        offset_step=off_step,
                        norm_exclude_windows=p_cfg.get("norm_exclude_windows"),
                        clip_top_factor=p_cfg.get("clip_top_factor"),
                    )
                else:
                    proc_c = []
                    for s_i, rs in enumerate(raw_s):
                        xv, yv = np.asarray(rs["x"], dtype=float), np.asarray(rs["y"], dtype=float)
                        if x_win is not None:
                            m = (xv >= min(x_win)) & (xv <= max(x_win))
                            xv, yv = xv[m], yv[m]
                        yn = tc.normalize_with_exclusions(xv, yv, False, p_cfg.get("norm_exclude_windows"), p_cfg.get("clip_top_factor"))
                        proc_c.append({"name": rs["name"], "color": rs["color"], "x": xv, "y_raw": yv, "y_offset": yn + s_i * off_step})
                panels_rendered.append(
                    {
                        "panel_id": pid,
                        "panel_title": ptitle,
                        "panel_type": "waterfall",
                        "processed_curves": proc_c,
                        "invert_x": inv_x,
                        "offset_step": off_step,
                        "x_label": p_cfg.get("x_label", "$2\\theta$ (deg.)" if mod == "XRD" else "Wavenumber (cm$^{-1}$)"),
                        "y_label": p_cfg.get("y_label", "Intensity (a.u.)"),
                        "markers": p_cfg.get("markers", []),
                    }
                )

            elif ptype == "nyquist":
                eis_s = _load_nyquist_series(p_cfg["series"], pal)
                panels_rendered.append(
                    {
                        "panel_id": pid,
                        "panel_title": ptitle,
                        "panel_type": "nyquist",
                        "eis_series": eis_s,
                        "add_hf_inset": bool(p_cfg.get("add_hf_inset", True)),
                    }
                )

            elif ptype == "neware_galvanostatic":
                dcs = _load_neware_discharge_items(
                    p_cfg["series"], pal, p_cfg.get("voltage_cutoff"), strip_file_ext_in_name=False
                )
                all_m = all(dc["has_active_mass"] for dc in dcs)
                q_k = "specific_capacity_mAh_g" if all_m else "capacity_mAh"
                p_basis = "specific_mAh_g" if all_m else "raw_mAh"
                if not all_m:
                    findings.extend(validator.audit_neware_mass(dcs, p_basis))
                s_list = [{"name": dc["name"], "x": dc[q_k], "y": dc["voltage_V"], "color": dc["color"]} for dc in dcs]
                p_xl = _resolve_capacity_axis_label(p_cfg.get("x_label"), p_basis, findings, origin_plain=False)
                panels_rendered.append(
                    {
                        "panel_id": pid,
                        "panel_title": ptitle,
                        "panel_type": "xy_series",
                        "series_list": s_list,
                        "x_label": p_xl,
                        "y_label": p_cfg.get("y_label", "Voltage (V vs. Li/Li$^+$)"),
                        "legend_loc": p_cfg.get("legend_loc", "upper right"),
                    }
                )

        xlsx_path = excel_exporter.export_composite_source_data_workbook(panels_rendered, raw_out_dir / f"Source_Data_{title}.xlsx")
        if use_origin_native:
            fig_paths = {}
            opju_dest = (out_dir / f"{title}_Composite.opju") if want_opju_saved else (Path(tempfile.gettempdir()) / f"_tmp_{title}_Composite.opju")
            saved_opju = origin_builder.build_composite_opju(
                panels_rendered,
                opju_dest,
                title=title,
                ncols=int(cfg.get("ncols", 2)),
                minimal_ticks=minimal_ticks,
                box_thickness=2.2,
                export_dir=out_dir,
                export_stem=title,
                exported_figures_out=fig_paths,
            )
            opju_path = saved_opju if want_opju_saved else None
        else:
            fig_paths = _lazy_plotter().plot_composite_figure(
                panels_rendered, out_dir / title, ncols=int(cfg.get("ncols", 2)), style=style
            )
            opju_path = None

        expected_files.extend([*fig_paths.values(), xlsx_path, *([opju_path] if opju_path else [])])
        return _finish(
            {
                "status": "success",
                "mode": mode,
                "n_panels": len(panels_rendered),
                "source_data_xlsx": xlsx_path,
                "opju": opju_path,
                "figures": fig_paths,
                "panel_charge_refs": panel_charge_refs,
            }
        )

    raise ValueError(f"Unsupported domain mode: {mode}")


__all__ = [
    "DOMAIN_TEMPLATES",
    "collect_domain_config_file_refs",
    "validate_domain_mode_config",
    "run_domain_mode",
]
