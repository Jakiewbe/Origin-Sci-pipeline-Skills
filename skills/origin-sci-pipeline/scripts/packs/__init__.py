"""
Pluggable 6-Domain Scientific Pack Architecture (`packs/`).

Unifies lazy file-format sniffing and domain-specific parsing across:
  1. `materials_electrochem` — Materials Characterization & Electrochemistry
  2. `biomed_omics`          — Biomedicine, Clinical Survival & Multi-Omics
  3. `chem_catalysis`        — Chemical Spectroscopy & Catalysis
  4. `physics_optics_mech`   — Physics, Optics/Photonics & Mechanics
  5. `geo_env`               — Earth, Ocean, Atmospheric & Environmental Science
  6. `ml_ai4s`               — Machine Learning, AI4Science & Benchmarks
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
from pathlib import Path
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple


_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)


@dataclass(frozen=True)
class DomainPack:
    pack_id: str
    display_name_zh: str
    display_name_en: str
    modalities: Tuple[str, ...]
    extensions: Tuple[str, ...]
    recommended_modes: Tuple[str, ...]
    sniff_fn: Callable[[str | Path], Optional[Dict[str, Any]]]
    parse_fn: Callable[[str | Path], Dict[str, Any]]


@dataclass(frozen=True)
class _PackDescriptor:
    pack_id: str
    display_name_zh: str
    display_name_en: str
    modalities: Tuple[str, ...]
    extensions: Tuple[str, ...]
    recommended_modes: Tuple[str, ...]
    sniff_attr: str
    parse_attr: str


PACK_ORDER: Tuple[str, ...] = (
    "materials_electrochem",
    "biomed_omics",
    "chem_catalysis",
    "physics_optics_mech",
    "geo_env",
    "ml_ai4s",
)

_PACK_SPECS: Dict[str, _PackDescriptor] = {
    "materials_electrochem": _PackDescriptor(
        pack_id="materials_electrochem",
        display_name_zh="材料表征与电化学储能",
        display_name_en="Materials Characterization & Electrochemistry",
        modalities=(
            "xps",
            "raman",
            "xrd",
            "ftir",
            "epr",
            "bet",
            "eis",
            "neware",
            "particle_size",
            "conductivity",
        ),
        extensions=(
            ".vgd",
            ".vgp",
            ".vms",
            ".rasx",
            ".asc",
            ".raw",
            ".spa",
            ".z60",
            ".cor",
            ".ndax",
            ".nda",
            ".cex",
            ".dsc",
            ".dta",
            ".qps",
            ".xls",
            ".xlsx",
            ".csv",
            ".txt",
        ),
        recommended_modes=(
            "deconvolve",
            "waterfall",
            "nyquist",
            "bode_dual_panel",
            "bet_porosity",
            "epr_spectrum",
            "neware_galvanostatic",
            "electrochem_kinetics",
            "particle_size",
            "conductivity",
            "contour_pseudocolor_2d",
            "matrix_heatmap",
            "surface_4d_colormap",
            "lshape_operando_triple",
            "parity_residual_plot",
            "dumbbell_slope_plot",
            "bubble_4d_scatter",
        ),
        sniff_attr="sniff_materials_file",
        parse_attr="parse_materials_file",
    ),
    "biomed_omics": _PackDescriptor(
        pack_id="biomed_omics",
        display_name_zh="生物医学、临床统计与多组学",
        display_name_en="Biomedicine, Clinical Survival & Multi-Omics",
        modalities=(
            "survival_km",
            "volcano_deg",
            "dose_response",
            "roc_diagnostic",
            "flow_cytometry_fcs",
            "mass_spec_mzml",
            "single_cell_h5ad",
        ),
        extensions=(
            ".fcs",
            ".mzml",
            ".h5ad",
            ".csv",
            ".tsv",
            ".xlsx",
        ),
        recommended_modes=(
            "kaplan_meier_plot",
            "volcano_plot",
            "dose_response_4pl",
            "roc_pr_curve",
            "stat_bar_dot_sig",
            "stat_violin_raincloud",
            "marginal_joint_lshape",
            "bubble_4d_scatter",
            "dumbbell_slope_plot",
            "parity_residual_plot",
        ),
        sniff_attr="sniff_biomed_file",
        parse_attr="parse_biomed_file",
    ),
    "chem_catalysis": _PackDescriptor(
        pack_id="chem_catalysis",
        display_name_zh="化学谱学与催化反应机理",
        display_name_en="Chemical Spectroscopy & Catalysis",
        modalities=(
            "jcamp_dx",
            "nmr_spectrum",
            "free_energy_pathway",
            "arrhenius_kinetics",
        ),
        extensions=(
            ".jdx",
            ".dx",
            ".jcamp",
            ".csv",
            ".tsv",
            ".xlsx",
        ),
        recommended_modes=(
            "nmr_spectrum",
            "free_energy_diagram",
            "xy_fit_and_band",
            "deconvolve",
            "dual_x_optical_spectrum",
            "waterfall",
            "surface_4d_colormap",
            "lshape_operando_triple",
            "ridge_joyplot",
            "bubble_4d_scatter",
            "parity_residual_plot",
        ),
        sniff_attr="sniff_chem_file",
        parse_attr="parse_chem_file",
    ),
    "physics_optics_mech": _PackDescriptor(
        pack_id="physics_optics_mech",
        display_name_zh="物理、光学光子学与固体力学",
        display_name_en="Physics, Optics/Photonics & Mechanics",
        modalities=(
            "touchstone_rf",
            "optical_uv_vis_pl",
            "stress_strain_mechanics",
            "polar_radiation",
        ),
        extensions=(
            ".s1p",
            ".s2p",
            ".csv",
            ".tsv",
            ".txt",
            ".xlsx",
        ),
        recommended_modes=(
            "dual_x_optical_spectrum",
            "polar_radar_plot",
            "broken_axis_plot",
            "xy_fit_and_band",
            "waterfall",
        ),
        sniff_attr="sniff_physics_file",
        parse_attr="parse_physics_file",
    ),
    "geo_env": _PackDescriptor(
        pack_id="geo_env",
        display_name_zh="地球科学、海洋大气与环境工程",
        display_name_en="Earth, Ocean, Atmospheric & Environmental Science",
        modalities=(
            "ternary_composition",
            "depth_age_profile",
            "vector_field_2d",
        ),
        extensions=(
            ".csv",
            ".tsv",
            ".xlsx",
        ),
        recommended_modes=(
            "ternary_diagram",
            "multi_track_profile",
            "vector_quiver_field",
            "contour_pseudocolor_2d",
            "surface_4d_colormap",
            "lshape_operando_triple",
            "ridge_joyplot",
        ),
        sniff_attr="sniff_geo_file",
        parse_attr="parse_geo_file",
    ),
    "ml_ai4s": _PackDescriptor(
        pack_id="ml_ai4s",
        display_name_zh="机器学习、AI4Science 与模型评测",
        display_name_en="Machine Learning, AI4Science & Benchmarks",
        modalities=(
            "training_jsonl",
            "ablation_ci",
            "roc_scores",
            "radar_benchmark",
        ),
        extensions=(
            ".jsonl",
            ".csv",
            ".tsv",
            ".xlsx",
        ),
        recommended_modes=(
            "roc_pr_curve",
            "forest_ablation_plot",
            "polar_radar_plot",
            "xy_fit_and_band",
            "surface_4d_colormap",
            "marginal_joint_lshape",
            "bubble_4d_scatter",
            "ridge_joyplot",
            "dumbbell_slope_plot",
            "parity_residual_plot",
        ),
        sniff_attr="sniff_ml_file",
        parse_attr="parse_ml_file",
    ),
}

_LOADED_PACKS: Dict[str, DomainPack] = {}


def _is_candidate_for_path(pid: str, spec: _PackDescriptor, p: Path, ext: str) -> bool:
    if ext in spec.extensions:
        return True
    if pid == "materials_electrochem":
        low_path = str(p).lower()
        if ext == ".xy" and "xrd" in low_path:
            return True
        if ext == "" and "epr" in low_path:
            return True
    return False


def list_domain_packs() -> List[Dict[str, Any]]:
    """Return JSON-serializable metadata for all 6 registered domain packs without importing subpacks."""
    out: List[Dict[str, Any]] = []
    for pid in PACK_ORDER:
        spec = _PACK_SPECS[pid]
        out.append(
            {
                "pack_id": spec.pack_id,
                "display_name_zh": spec.display_name_zh,
                "display_name_en": spec.display_name_en,
                "modalities": list(spec.modalities),
                "extensions": list(spec.extensions),
                "recommended_modes": list(spec.recommended_modes),
            }
        )
    return out


def get_domain_pack(pack_id: str) -> DomainPack:
    """Lazily import and return a registered `DomainPack` by `pack_id`."""
    key = str(pack_id or "").strip().lower()
    if key not in _PACK_SPECS:
        raise KeyError(f"Unknown domain pack {pack_id!r}; expected one of {PACK_ORDER}.")
    cached = _LOADED_PACKS.get(key)
    if cached is not None:
        return cached

    spec = _PACK_SPECS[key]
    pkg_name = __package__ or "packs"
    mod = importlib.import_module(f".{key}", pkg_name)
    pk = DomainPack(
        pack_id=str(getattr(mod, "PACK_ID", spec.pack_id)),
        display_name_zh=str(getattr(mod, "DISPLAY_NAME_ZH", spec.display_name_zh)),
        display_name_en=str(getattr(mod, "DISPLAY_NAME_EN", spec.display_name_en)),
        modalities=tuple(getattr(mod, "MODALITIES", spec.modalities)),
        extensions=tuple(getattr(mod, "EXTENSIONS", spec.extensions)),
        recommended_modes=tuple(getattr(mod, "RECOMMENDED_MODES", spec.recommended_modes)),
        sniff_fn=getattr(mod, spec.sniff_attr),
        parse_fn=getattr(mod, spec.parse_attr),
    )
    _LOADED_PACKS[key] = pk
    return pk


def sniff_domain_file(filepath: str | Path) -> Optional[Dict[str, Any]]:
    """
    Sniff a file across candidate domain packs in `PACK_ORDER`, lazily importing
    only pack(s) matching `filepath`'s extension.
    """
    p = Path(filepath)
    ext = p.suffix.lower()
    for pid in PACK_ORDER:
        spec = _PACK_SPECS[pid]
        if not _is_candidate_for_path(pid, spec, p, ext):
            continue
        pk = get_domain_pack(pid)
        hit = pk.sniff_fn(p)
        if hit is not None:
            res = dict(hit)
            res.setdefault("pack_id", pk.pack_id)
            res.setdefault("file", str(p))
            return res
    return None


def parse_domain_file(filepath: str | Path) -> Dict[str, Any]:
    """Sniff and parse `filepath` via its matching `DomainPack`."""
    p = Path(filepath)
    if not p.exists():
        raise FileNotFoundError(f"Domain file not found: {p}")

    hit = sniff_domain_file(p)
    if hit is None:
        raise ValueError(
            f"Could not match {p.name!r} to any registered domain pack ({', '.join(PACK_ORDER)})."
        )
    pk = get_domain_pack(hit["pack_id"])
    parsed = dict(pk.parse_fn(p))
    parsed.setdefault("pack_id", pk.pack_id)
    parsed.setdefault("file", str(p))
    return parsed


__all__ = [
    "DomainPack",
    "PACK_ORDER",
    "list_domain_packs",
    "get_domain_pack",
    "sniff_domain_file",
    "parse_domain_file",
]
