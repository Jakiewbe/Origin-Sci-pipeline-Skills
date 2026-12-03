"""
Materials Characterization & Electrochemistry Domain Pack (`materials_electrochem`).

Wraps the suite's spectroscopy, diffraction, porosity, impedance, and battery cycler
parsers (`parsers.py`) into the unified pluggable `DomainPack` interface.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from tabular_core import load_dataframe_sheet


PACK_ID = "materials_electrochem"
DISPLAY_NAME_ZH = "材料表征与电化学储能"
DISPLAY_NAME_EN = "Materials Characterization & Electrochemistry"
MODALITIES = (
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
)
EXTENSIONS = (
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
)
RECOMMENDED_MODES = (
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
)


def sniff_materials_file(filepath: str | Path) -> Optional[Dict[str, Any]]:
    """Identify materials characterization or electrochemistry vendor/tabular files."""
    p = Path(filepath)
    ext = p.suffix.lower()
    low_fn = p.name.lower()
    low_path = str(p).lower()

    if ext in (".vgd", ".vgp", ".vms") or ("xps" in low_path and ext in (".xls", ".xlsx")):
        return {
            "pack_id": PACK_ID,
            "modality": "xps",
            "recommended_mode": "deconvolve",
            "extension": ext,
            "confidence": "high",
        }
    if ext in (".rasx", ".asc", ".raw") or ("xrd" in low_path and ext in (".txt", ".csv", ".xy")):
        return {
            "pack_id": PACK_ID,
            "modality": "xrd",
            "recommended_mode": "waterfall",
            "extension": ext,
            "confidence": "high",
        }
    if ext == ".spa" or ("ftir" in low_path and ext in (".csv", ".txt")):
        return {
            "pack_id": PACK_ID,
            "modality": "ftir",
            "recommended_mode": "waterfall",
            "extension": ext,
            "confidence": "high",
        }
    if ext in (".z60", ".cor") or (("eis" in low_path or "nyquist" in low_fn or "阻抗" in str(p)) and ext in (".txt", ".csv")):
        return {
            "pack_id": PACK_ID,
            "modality": "eis",
            "recommended_mode": "nyquist",
            "extension": ext,
            "confidence": "high",
        }
    if ext in (".ndax", ".nda", ".cex"):
        return {
            "pack_id": PACK_ID,
            "modality": "neware",
            "recommended_mode": "neware_galvanostatic",
            "extension": ext,
            "confidence": "high",
        }
    if ext in (".dsc", ".dta") or ("epr" in low_path and ext in ("", ".txt", ".csv")):
        return {
            "pack_id": PACK_ID,
            "modality": "epr",
            "recommended_mode": "epr_spectrum",
            "extension": ext,
            "confidence": "high",
        }
    if ext == ".qps" or (
        any(tok in low_fn for tok in ("isotherm", "bjh", "dft")) and ext in (".csv", ".xlsx", ".txt")
    ):
        return {
            "pack_id": PACK_ID,
            "modality": "bet",
            "recommended_mode": "bet_porosity",
            "extension": ext,
            "confidence": "high",
        }
    if ("mastersizer" in low_fn or "粒度" in str(p)) and ext in (".xls", ".xlsx"):
        return {
            "pack_id": PACK_ID,
            "modality": "particle_size",
            "recommended_mode": "particle_size",
            "extension": ext,
            "confidence": "medium",
        }
    if ("conductivity" in low_fn or "电导" in str(p)) and ext in (".xls", ".xlsx"):
        return {
            "pack_id": PACK_ID,
            "modality": "conductivity",
            "recommended_mode": "conductivity",
            "extension": ext,
            "confidence": "medium",
        }
    if "raman" in low_path and ext in (".txt", ".csv"):
        return {
            "pack_id": PACK_ID,
            "modality": "raman",
            "recommended_mode": "deconvolve",
            "extension": ext,
            "confidence": "medium",
        }
    return None


def parse_materials_file(filepath: str | Path) -> Dict[str, Any]:
    """Dispatch a materials/electrochem file to its canonical parser in `parsers.py`."""
    p = Path(filepath)
    if not p.exists():
        raise FileNotFoundError(f"Materials data file not found: {p}")

    import parsers as parsers_mod

    sniff = sniff_materials_file(p)
    mod = sniff["modality"] if sniff else None
    ext = p.suffix.lower()

    if mod == "xps":
        out = parsers_mod.parse_xps_vamas(p) if ext == ".vms" else parsers_mod.parse_xps_avantage(p)
    elif mod == "xrd":
        out = parsers_mod.parse_xrd(p)
    elif mod == "ftir":
        out = parsers_mod.parse_ftir(p)
    elif mod == "eis":
        out = parsers_mod.parse_eis(p)
    elif mod == "neware":
        out = parsers_mod.parse_neware_auto(p)
    elif mod == "epr":
        out = parsers_mod.parse_epr(p)
    elif mod == "bet":
        out = parsers_mod.parse_bet_isotherm(p)
    elif mod == "particle_size":
        out = parsers_mod.parse_mastersizer_xls(p)
    elif mod == "conductivity":
        out = parsers_mod.parse_conductivity_xlsx(p)
    elif mod == "raman":
        out = parsers_mod.parse_xy_text(p, despike=True)
        out["modality"] = "raman"
    elif ext in (".xls", ".xlsx", ".xlsm", ".csv", ".tsv"):
        df = load_dataframe_sheet(p)
        out = {
            "modality": "materials_table",
            "recommended_mode": "xy_trend",
            "n_rows": int(len(df)),
            "columns": [str(c) for c in df.columns],
            "head_preview": df.head(5).to_dict(orient="records"),
        }
    else:
        out = parsers_mod.parse_xy_text(p, despike=False)

    res = dict(out)
    res.setdefault("pack_id", PACK_ID)
    res.setdefault("file", str(p))
    return res


__all__ = [
    "PACK_ID",
    "DISPLAY_NAME_ZH",
    "DISPLAY_NAME_EN",
    "MODALITIES",
    "EXTENSIONS",
    "RECOMMENDED_MODES",
    "sniff_materials_file",
    "parse_materials_file",
]
