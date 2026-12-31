"""
origin_compat.py - Cross-Version OriginPro Compatibility & Multi-Install Discovery Layer.

Supports OriginPro 2018-2026+ natively (full_native >= 9.8 / 2021+, compat_native 9.5-9.75 / 2018-2020b)
and provides automatic legacy `.opj` / `gp.save_fig` + Pillow fallback for Origin 9.0-2017 (< 9.5),
plus non-intrusive Windows COM/registry discovery (`doctor` / `check-origin`) with zero Origin64.exe spawn.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
try:
    import importlib.metadata as _importlib_metadata
except ImportError:  # Python < 3.8
    _importlib_metadata = None  # type: ignore[assignment]
import json
import math
import ntpath
import os
import posixpath
import re
import shlex
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import shutil
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Set, Tuple, Union
import xml.etree.ElementTree as ET


_YEAR_TO_VERSION: Dict[str, float] = {
    "2015": 9.2,
    "2016": 9.3,
    "2017": 9.4,
    "2018": 9.5,
    "2018b": 9.55,
    "2019": 9.6,
    "2019b": 9.65,
    "2020": 9.7,
    "2020b": 9.75,
    "2021": 9.8,
    "2021b": 9.85,
    "2022": 9.9,
    "2022b": 9.95,
}

_VERSION_TO_RELEASE_EXACT: Dict[float, str] = {
    9.0: "Origin 9.0",
    9.1: "Origin 9.1",
    9.2: "Origin 2015",
    9.3: "Origin 2016",
    9.4: "Origin 2017",
    9.5: "Origin 2018",
    9.55: "Origin 2018b",
    9.6: "Origin 2019",
    9.65: "Origin 2019b",
    9.7: "Origin 2020",
    9.75: "Origin 2020b",
    9.8: "Origin 2021",
    9.85: "Origin 2021b",
    9.9: "Origin 2022",
    9.95: "Origin 2022b",
}

TEMPLATE_FALLBACK_CHAINS: Dict[str, Tuple[str, ...]] = {
    "STACKCOLUMN": ("STACKCOLUMN", "StackCol", "COLUMN", "ORIGIN"),
    "StackColP": ("StackColP", "STACKCOLUMN", "COLUMN", "ORIGIN"),
    "COLUMN": ("COLUMN", "ORIGIN"),
    "ViolinBox": ("ViolinBox", "Violin", "BOX+DATA+OVERLAP", "Box", "ORIGIN"),
    "BOX+DATA+OVERLAP": ("BOX+DATA+OVERLAP", "Box", "ORIGIN"),
    "Heat_Map_With_Labels": ("Heat_Map_With_Labels", "HeatMap", "CONTOUR", "ORIGIN"),
    "CONTOUR": ("CONTOUR", "Contour", "ORIGIN"),
    "TriContour": ("TriContour", "CONTOUR", "ORIGIN"),
    "Ternary": ("Ternary", "TERNARY", "ORIGIN"),
    "Polar": ("Polar", "POLAR", "ORIGIN"),
    "VECTXYXY": ("VECTXYXY", "Vector", "ORIGIN"),
}


def parse_origin_version(raw: Any) -> float:
    """Parse Origin version floats, dotted builds (`10.1.0.178`), or release years (`OriginPro 2025b`)."""
    if raw is None or isinstance(raw, bool):
        return 0.0
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val) or val <= 0.0:
            return 0.0
        if val >= 2000.0:
            yr_key = str(int(round(val)))
            return _YEAR_TO_VERSION.get(yr_key, round(10.0 + 0.1 * (int(round(val)) - 2023), 2))
        return round(val, 4)

    text = str(raw).strip()
    if not text:
        return 0.0

    m_year = re.search(r"(?<!\d)(20\d{2})(b?)(?!\d)", text, flags=re.IGNORECASE)
    if m_year:
        yr_str = m_year.group(1)
        is_b = m_year.group(2).lower() == "b"
        key = f"{yr_str}{'b' if is_b else ''}"
        if key in _YEAR_TO_VERSION:
            return _YEAR_TO_VERSION[key]
        yr_int = int(yr_str)
        if yr_int >= 2023:
            return round(10.0 + 0.1 * (yr_int - 2023) + (0.05 if is_b else 0.0), 2)

    m_num = re.search(r"(\d+)\.(\d+)", text)
    if m_num:
        try:
            ver_f = float(f"{int(m_num.group(1))}.{m_num.group(2)}")
            if ver_f > 0.0:
                return round(ver_f, 4)
        except ValueError:
            pass

    m_int = re.search(r"\b(\d+)\b", text)
    if m_int:
        num = int(m_int.group(1))
        if num >= 2000:
            return parse_origin_version(num)
        if num > 0:
            return float(num)
    return 0.0


def version_float_to_release_name(v: float) -> str:
    """Convert numeric Origin version (`9.5`, `10.1`, `10.25`) to marketing release name."""
    if not math.isfinite(float(v)) or float(v) <= 0.0:
        return "Origin (unknown)"
    vf = float(v)
    if vf < 10.0:
        best_k = min(_VERSION_TO_RELEASE_EXACT.keys(), key=lambda k: abs(k - vf))
        if abs(best_k - vf) <= 0.03:
            return _VERSION_TO_RELEASE_EXACT[best_k]
        return f"Origin {vf:.2f}".rstrip("0").rstrip(".")

    base_year = 2023 + int(math.floor((vf - 10.0) * 10.0 + 1e-6))
    frac_hundredths = int(round((vf * 100.0) % 10.0))
    is_b = 4 <= frac_hundredths <= 7
    return f"Origin {base_year}{'b' if is_b else ''}"


CAPABILITY_MATRIX_KEYS: Tuple[str, ...] = (
    "native_python",
    "legacy_com",
    "save_opju",
    "save_opj",
    "linked_layers",
    "tiff_lzw",
    "template_otpu",
    "theme_oth",
    "layout_compose",
)


@dataclass(frozen=True)
class CapabilityProbe:
    state: Literal["available", "unavailable", "unknown"]
    evidence: Literal["static", "inferred", "live", "none"]
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "state": self.state,
            "evidence": self.evidence,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class RemediationHint:
    action: str
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class OriginDiagnostic:
    code: str
    severity: Literal["warning", "error"]
    stage: str
    operation: str
    detail: str
    hresult: Optional[str] = None
    hints: Tuple[RemediationHint, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "stage": self.stage,
            "operation": self.operation,
            "detail": self.detail,
            "hresult": self.hresult,
            "hints": [h.to_dict() for h in self.hints],
        }


def build_capability_matrix(
    version_float: float,
    *,
    originpro_installed: Optional[bool] = None,
    originext_installed: Optional[bool] = None,
    win32com_installed: Optional[bool] = None,
    com_exe: str = "",
    com_servers: Optional[Dict[str, Dict[str, str]]] = None,
    has_pillow: Optional[bool] = None,
    supports_layer_unit_7: Optional[bool] = None,
    supports_layadd_userdef: Optional[bool] = None,
    supports_tif_lzw_str: Optional[bool] = None,
    live_session: bool = False,
    detected_via: str = "default",
) -> Dict[str, Dict[str, Any]]:
    """Build the canonical 9-key Origin capability matrix with honest static/inferred/live evidence."""
    vf = float(version_float) if (version_float and math.isfinite(float(version_float))) else 0.0
    rel = version_float_to_release_name(vf)

    op_inst = (
        bool(originpro_installed)
        if originpro_installed is not None
        else (importlib.util.find_spec("originpro") is not None)
    )
    ox_inst = (
        bool(originext_installed)
        if originext_installed is not None
        else (importlib.util.find_spec("OriginExt") is not None)
    )
    w32_inst = (
        bool(win32com_installed)
        if win32com_installed is not None
        else (importlib.util.find_spec("win32com") is not None)
    )
    pil_ok = bool(has_pillow) if has_pillow is not None else (importlib.util.find_spec("PIL") is not None)

    exe_str = str(com_exe or "").strip()
    exe_exists = bool(exe_str and Path(exe_str).exists())

    # 1. native_python
    if live_session:
        p_native = CapabilityProbe(
            "available",
            "live",
            f"Live Origin COM session active ({rel}, via {detected_via}).",
        )
    elif sys.platform != "win32":
        p_native = CapabilityProbe(
            "unavailable",
            "static",
            f"Native Origin COM requires Windows (platform={sys.platform}).",
        )
    elif not op_inst or not ox_inst:
        p_native = CapabilityProbe(
            "unavailable",
            "static",
            f"Python bridge incomplete in {sys.executable} (originpro={op_inst}, OriginExt={ox_inst}).",
        )
    elif not exe_str:
        p_native = CapabilityProbe(
            "unavailable",
            "static",
            "No registered Origin COM LocalServer32 executable found in Windows registry.",
        )
    elif not exe_exists:
        p_native = CapabilityProbe(
            "unavailable",
            "static",
            f"Registered Origin COM executable does not exist on disk: {exe_str}.",
        )
    elif 0.0 < vf < 9.5:
        p_native = CapabilityProbe(
            "unavailable",
            "inferred",
            f"{rel} (< 9.5 / Origin 2018) predates native originpro support; use legacy_com.",
        )
    else:
        p_native = CapabilityProbe(
            "available",
            "static",
            f"originpro + OriginExt installed and COM server present ({exe_str}).",
        )

    # 2. legacy_com
    app_entry = (com_servers or {}).get("Origin.Application") if isinstance(com_servers, dict) else None
    app_exe = str((app_entry or {}).get("exe") or exe_str).strip()
    app_exe_ok = bool(app_exe and Path(app_exe).exists())
    if sys.platform != "win32":
        p_legacy = CapabilityProbe(
            "unavailable",
            "static",
            f"Legacy win32com automation requires Windows (platform={sys.platform}).",
        )
    elif not w32_inst:
        p_legacy = CapabilityProbe(
            "unavailable",
            "static",
            "win32com (pywin32) is not installed in active Python environment.",
        )
    elif app_exe_ok:
        p_legacy = CapabilityProbe(
            "available",
            "static",
            f"win32com installed and Origin.Application COM server present ({app_exe}).",
        )
    else:
        p_legacy = CapabilityProbe(
            "unavailable",
            "static",
            "Origin.Application ProgID is unregistered or its executable is missing.",
        )

    # 3. save_opju
    if vf >= 9.5:
        p_opju = CapabilityProbe(
            "available",
            "inferred",
            f"{rel} (>= 9.5 / Origin 2018) supports Unicode .opju projects.",
        )
    elif 0.0 < vf < 9.5:
        p_opju = CapabilityProbe(
            "unavailable",
            "inferred",
            f"{rel} (< 9.5) cannot save Unicode .opju; automatically redirects to .opj.",
        )
    else:
        p_opju = CapabilityProbe(
            "unknown",
            "none",
            "Origin version unknown; .opju save support not yet verified.",
        )

    # 4. save_opj
    if 0.0 < vf < 10.0:
        p_opj = CapabilityProbe(
            "available",
            "inferred",
            f"{rel} (< 10.0 / Origin 2023) supports saving legacy .opj projects.",
        )
    elif vf >= 10.0:
        p_opj = CapabilityProbe(
            "unavailable",
            "inferred",
            f"{rel} (>= 10.0 / Origin 2023) removed saving legacy .opj; use .opju.",
        )
    else:
        p_opj = CapabilityProbe(
            "unknown",
            "none",
            "Origin version unknown; legacy .opj save support not yet verified.",
        )

    # 5. linked_layers
    u7 = bool(supports_layer_unit_7) if supports_layer_unit_7 is not None else (vf >= 9.6 or vf <= 0.0)
    lu = bool(supports_layadd_userdef) if supports_layadd_userdef is not None else (vf >= 9.7 or vf <= 0.0)
    if vf <= 0.0:
        p_linked = CapabilityProbe(
            "unknown",
            "none",
            "Origin version unknown; layer.unit=7 / layadd -u linked-layer support unverified.",
        )
    elif u7 and lu:
        p_linked = CapabilityProbe(
            "available",
            "inferred",
            f"{rel} supports layer.unit=7 and layadd -u linked layers.",
        )
    else:
        p_linked = CapabilityProbe(
            "unavailable",
            "inferred",
            f"{rel} lacks full linked-layer support (layer_unit_7={u7}, layadd_userdef={lu}).",
        )

    # 6. tiff_lzw
    lzw_str = bool(supports_tif_lzw_str) if supports_tif_lzw_str is not None else (vf >= 9.6 or vf <= 0.0)
    if vf > 0.0 and lzw_str:
        p_tiff = CapabilityProbe(
            "available",
            "inferred",
            f"{rel} supports native expGraph LZW TIFF (Pillow fallback={'available' if pil_ok else 'unavailable'}).",
        )
    elif pil_ok:
        p_tiff = CapabilityProbe(
            "available",
            "inferred" if vf > 0.0 else "static",
            f"LZW TIFF supported via gp.save_fig + Pillow fallback (native expGraph LZW string={lzw_str}).",
        )
    else:
        p_tiff = CapabilityProbe(
            "unavailable",
            "static",
            "Neither native expGraph LZW string nor Pillow fallback is available.",
        )

    # 7. template_otpu
    if vf >= 9.5:
        p_tpl = CapabilityProbe(
            "available",
            "inferred",
            f"{rel} (>= 9.5) natively loads Unicode .otpu and legacy .otp templates.",
        )
    elif 0.0 < vf < 9.5:
        p_tpl = CapabilityProbe(
            "unavailable",
            "inferred",
            f"{rel} (< 9.5) cannot load .otpu; supply legacy .otp via template.legacy_path.",
        )
    else:
        p_tpl = CapabilityProbe(
            "unknown",
            "none",
            "Origin version unknown; .otpu template support not yet verified.",
        )

    # 8. theme_oth
    if vf >= 9.5:
        p_thm = CapabilityProbe(
            "available",
            "inferred",
            f"{rel} supports .oth Graph Themes via GraphPage.ApplyFormat / themeApply2g.",
        )
    elif 0.0 < vf < 9.5:
        p_thm = CapabilityProbe(
            "unknown",
            "inferred",
            f"{rel} (< 9.5) .oth theme application requires live GraphPage.ApplyFormat verification.",
        )
    else:
        p_thm = CapabilityProbe(
            "unknown",
            "none",
            "Origin version unknown; .oth theme support not yet verified.",
        )

    # 9. layout_compose
    if vf >= 9.5:
        p_layout = CapabilityProbe(
            "available",
            "inferred",
            f"{rel} (>= 9.5) supports native LayoutPage composition (Layout::InsertGraph + insertImg2g + doc -a).",
        )
    elif 0.0 < vf < 9.5:
        p_layout = CapabilityProbe(
            "unavailable",
            "inferred",
            f"{rel} (< 9.5) predates verified OriginPro 2018+ LayoutPage insertImg2g/.opju composition.",
        )
    else:
        p_layout = CapabilityProbe(
            "unknown",
            "none",
            "Origin version unknown; native LayoutPage composition support not yet verified.",
        )

    return {
        "native_python": p_native.to_dict(),
        "legacy_com": p_legacy.to_dict(),
        "save_opju": p_opju.to_dict(),
        "save_opj": p_opj.to_dict(),
        "linked_layers": p_linked.to_dict(),
        "tiff_lzw": p_tiff.to_dict(),
        "template_otpu": p_tpl.to_dict(),
        "theme_oth": p_thm.to_dict(),
        "layout_compose": p_layout.to_dict(),
    }


@dataclass
class OriginCapabilities:
    version_float: float
    release_name: str
    tier: str
    preferred_project_ext: str
    supports_opju: bool
    supports_save_opj: bool
    supports_originpro_native: bool
    supports_tight_in_page_margin: bool
    default_expgraph_margin: int
    expgraph_margin_cascade: Tuple[int, ...]
    supports_tif_lzw_str: bool
    supports_pdf_expgraph: bool
    supports_violin_template: bool
    supports_heatmap_labels_template: bool
    supports_theme_treenode_gradient: bool
    supports_layer_unit_7: bool
    supports_layadd_userdef: bool
    supports_make_datarange: bool
    supports_layout_compose: bool = True
    supports_custom_quantitative_ticks: bool = True
    supports_grouped_line_plotxy: bool = True
    supports_missing_row_line_break: bool = True
    originpro_version: str = ""
    originext_version: str = ""
    com_exe: str = ""
    ui_language: str = ""
    edition: str = ""
    needs_com_text_shield: bool = True
    detected_via: str = "default"
    verification_status: str = "unknown"
    matrix: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["expgraph_margin_cascade"] = list(self.expgraph_margin_cascade)
        return d


def build_capabilities(
    version_float: float,
    *,
    has_theme_api: bool = True,
    has_make_datarange: bool = True,
    originpro_version: str = "",
    originext_version: str = "",
    com_exe: str = "",
    ui_language: str = "",
    edition: str = "",
    needs_com_text_shield: bool = True,
    detected_via: str = "default",
    verification_status: Optional[str] = None,
    originpro_installed: Optional[bool] = None,
    originext_installed: Optional[bool] = None,
    win32com_installed: Optional[bool] = None,
    com_servers: Optional[Dict[str, Dict[str, str]]] = None,
    live_session: bool = False,
) -> OriginCapabilities:
    """Build version-gated Origin capability matrix across 9.0–2026+."""
    vf = float(version_float) if (version_float and math.isfinite(float(version_float))) else 0.0
    rel = version_float_to_release_name(vf)

    if vf <= 0.0:
        tier = "unknown"
    elif vf >= 9.8:
        tier = "full_native"
    elif vf >= 9.5:
        tier = "compat_native"
    else:
        tier = "legacy_opj"

    if verification_status is not None:
        v_status = str(verification_status)
    elif vf <= 0.0:
        v_status = "unknown"
    elif abs(vf - 10.1) < 0.025:
        v_status = "live_verified"
    elif vf >= 9.8:
        v_status = "docs_inferred"
    else:
        v_status = "unverified_legacy"

    is_modern = vf <= 0.0 or vf >= 9.8
    sup_tif_lzw = vf >= 9.6 or vf <= 0.0
    sup_u7 = vf >= 9.6 or vf <= 0.0
    sup_layadd = vf >= 9.7 or vf <= 0.0
    mat = build_capability_matrix(
        vf,
        originpro_installed=originpro_installed,
        originext_installed=originext_installed,
        win32com_installed=win32com_installed,
        com_exe=str(com_exe or ""),
        com_servers=com_servers,
        supports_layer_unit_7=sup_u7,
        supports_layadd_userdef=sup_layadd,
        supports_tif_lzw_str=sup_tif_lzw,
        live_session=bool(live_session),
        detected_via=str(detected_via or "default"),
    )
    return OriginCapabilities(
        version_float=round(vf, 4) if vf > 0.0 else 0.0,
        release_name=rel,
        tier=tier,
        preferred_project_ext=".opju" if (vf >= 9.5 or vf <= 0.0) else ".opj",
        supports_opju=(vf >= 9.5 or vf <= 0.0),
        supports_save_opj=(0.0 < vf < 10.0),
        supports_originpro_native=is_modern,
        supports_tight_in_page_margin=is_modern,
        default_expgraph_margin=3 if is_modern else 1,
        expgraph_margin_cascade=(3, 1, 2, 0) if is_modern else (1, 2, 0),
        supports_tif_lzw_str=sup_tif_lzw,
        supports_pdf_expgraph=(vf >= 9.6 or vf <= 0.0),
        supports_violin_template=(vf >= 9.7 or vf <= 0.0),
        supports_heatmap_labels_template=(vf >= 9.65 or vf <= 0.0),
        supports_theme_treenode_gradient=bool(is_modern and has_theme_api),
        supports_layer_unit_7=sup_u7,
        supports_layadd_userdef=sup_layadd,
        supports_make_datarange=bool(has_make_datarange),
        supports_layout_compose=(vf >= 9.5 or vf <= 0.0),
        supports_custom_quantitative_ticks=(vf >= 9.6 or vf <= 0.0),
        supports_grouped_line_plotxy=(vf >= 9.5 or vf <= 0.0),
        supports_missing_row_line_break=(vf >= 9.5 or vf <= 0.0),
        originpro_version=str(originpro_version or ""),
        originext_version=str(originext_version or ""),
        com_exe=str(com_exe or ""),
        ui_language=str(ui_language or ""),
        edition=str(edition or ""),
        needs_com_text_shield=bool(needs_com_text_shield),
        detected_via=str(detected_via or "default"),
        verification_status=v_status,
        matrix=mat,
    )


def _pkg_version_safe(dist_name: str) -> str:
    if _importlib_metadata is None:
        return ""
    try:
        return str(_importlib_metadata.version(dist_name))
    except Exception:
        return ""


def get_template_candidates(
    template_name: Optional[str],
    caps: Optional[OriginCapabilities] = None,
) -> Tuple[str, ...]:
    """Return ordered fallback template candidates filtered for the active Origin version."""
    if not template_name:
        return ("ORIGIN",)
    t_str = str(template_name).strip()
    raw_chain = TEMPLATE_FALLBACK_CHAINS.get(t_str)
    if raw_chain is None:
        raw_chain = (t_str, "ORIGIN")
    elif t_str not in raw_chain:
        raw_chain = (t_str,) + raw_chain

    c = caps if caps is not None else get_session_capabilities()
    filtered: List[str] = []
    for cand in raw_chain:
        if not c.supports_violin_template and cand in ("ViolinBox", "Violin"):
            continue
        if not c.supports_heatmap_labels_template and cand == "Heat_Map_With_Labels":
            continue
        if cand not in filtered:
            filtered.append(cand)
    if "ORIGIN" not in filtered:
        filtered.append("ORIGIN")
    return tuple(filtered)


def _clean_com_server_exe(raw_cmd: str) -> str:
    """Strip quotes/switches from COM LocalServer32 string and resolve Windows 8.3 short paths."""
    s = str(raw_cmd or "").strip()
    if not s:
        return ""
    if s.startswith('"'):
        parts = s.split('"')
        exe = parts[1] if len(parts) > 1 else s.strip('"')
    else:
        try:
            exe = shlex.split(s, posix=False)[0].strip('"')
        except Exception:
            exe = s.split()[0].strip('"')
    m_exe = re.search(r"(.+?\.exe)\b", s, flags=re.IGNORECASE)
    if m_exe:
        exe = m_exe.group(1).strip('"')
    try:
        p = Path(exe)
        if p.exists():
            return str(p.resolve())
    except Exception:
        pass
    return exe


def _extract_hresult_hex(exc: BaseException) -> Optional[str]:
    """Extract a Windows COM HRESULT formatted as `0x8XXXXXXX` from exception attributes or message."""
    for attr in ("hresult", "winerror"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and not isinstance(val, bool) and val < 0:
            return f"0x{val & 0xFFFFFFFF:08X}"

    candidates: List[str] = [str(exc or "")]
    for arg in getattr(exc, "args", ()):
        if isinstance(arg, int) and not isinstance(arg, bool) and (-2147483648 <= arg < 0):
            return f"0x{arg & 0xFFFFFFFF:08X}"
        candidates.append(str(arg))

    blob = " ".join(candidates)
    m_hex = re.search(r"0x([0-9a-fA-F]{8})", blob)
    if m_hex:
        return f"0x{m_hex.group(1).upper()}"
    m_neg = re.search(r"(?<!\d)(-214\d{7})(?!\d)", blob)
    if m_neg:
        try:
            return f"0x{int(m_neg.group(1)) & 0xFFFFFFFF:08X}"
        except ValueError:
            pass
    return None


def format_origin_failure_report(
    exc: BaseException,
    *,
    stage: str,
    operation: str,
    caps: Optional[OriginCapabilities] = None,
) -> OriginDiagnostic:
    """Classify an Origin/COM exception into a stable `OriginDiagnostic` with HRESULT and remediation hints."""
    msg = str(exc or "").strip() or exc.__class__.__name__
    msg_low = msg.lower()
    st_low = str(stage or "runtime").strip().lower()
    op_low = str(operation or "").strip().lower()
    hr = _extract_hresult_hex(exc)
    rel = (caps.release_name if caps is not None else get_session_capabilities().release_name)

    if isinstance(exc, OriginModalBlockedError):
        return OriginDiagnostic(
            code="ERR_ORIGIN_MODAL_BLOCKED",
            severity="error",
            stage=str(stage),
            operation=str(operation),
            detail=msg,
            hresult=hr,
            hints=(
                RemediationHint(
                    "resolve_origin_modal_dialog",
                    "OriginPro displayed a blocking modal dialog (e.g. license, activation, or corrupt-file prompt). Inspect the reported dialog title/text and resolve it in OriginPro GUI before retrying.",
                ),
            ),
        )

    if isinstance(exc, (ModuleNotFoundError, ImportError)) and (
        "originpro" in msg_low or "originext" in msg_low
    ):
        return OriginDiagnostic(
            code="ERR_ORIGIN_PYTHON_MISSING",
            severity="error",
            stage=str(stage),
            operation=str(operation),
            detail=f"Python Origin bridge import failed during {operation}: {msg}",
            hresult=hr,
            hints=(
                RemediationHint(
                    "select_python",
                    "Run with the Python interpreter that has originpro and OriginExt installed (e.g. conda env py311).",
                ),
                RemediationHint(
                    "install_python_bridge",
                    "Install matching OriginLab Python packages (`pip install originpro`) for your installed Origin release.",
                ),
            ),
        )

    if hr in ("0x800401F3", "0x80040154") or "invalid class string" in msg_low or "class not registered" in msg_low:
        return OriginDiagnostic(
            code="ERR_ORIGIN_COM_UNREGISTERED",
            severity="error",
            stage=str(stage),
            operation=str(operation),
            detail=f"Origin COM ProgID/CLSID is not registered ({operation}): {msg}",
            hresult=hr,
            hints=(
                RemediationHint(
                    "repair_com_registration",
                    'Run as Administrator: "<OriginInstallFolder>\\Origin64.exe" /regserver',
                ),
            ),
        )

    if hr == "0x80070002" or "cannot find the file" in msg_low or "com server missing" in msg_low:
        return OriginDiagnostic(
            code="ERR_ORIGIN_COM_SERVER_MISSING",
            severity="error",
            stage=str(stage),
            operation=str(operation),
            detail=f"Registered Origin COM server executable could not be found ({operation}): {msg}",
            hresult=hr,
            hints=(
                RemediationHint(
                    "repair_com_registration",
                    'Re-register a valid Origin64.exe installation as Administrator using /regserver.',
                ),
            ),
        )

    if (
        hr in ("0x80010108", "0x800706BA", "0x800401FD", "0x800706BE")
        or "rpc server" in msg_low
        or "disconnected" in msg_low
        or "remote procedure call failed" in msg_low
    ):
        return OriginDiagnostic(
            code="ERR_ORIGIN_COM_DISCONNECTED",
            severity="error",
            stage=str(stage),
            operation=str(operation),
            detail=f"Origin COM server disconnected during {operation} on {rel}: {msg}",
            hresult=hr,
            hints=(
                RemediationHint(
                    "check_origin_startup",
                    "Headless Origin64.exe exited or dropped COM RPC; verify license state, antivirus exclusions, and retry.",
                ),
            ),
        )

    if st_low in ("cleanup", "session_cleanup") or "exit" in op_low:
        return OriginDiagnostic(
            code="ERR_ORIGIN_SESSION_CLEANUP",
            severity="warning",
            stage=str(stage),
            operation=str(operation),
            detail=f"Origin COM session cleanup encountered an error during {operation}: {msg}",
            hresult=hr,
            hints=(
                RemediationHint(
                    "check_origin_startup",
                    "Verify no modal dialog blocked headless Origin teardown.",
                ),
            ),
        )

    if st_low == "export" or "expgraph" in op_low or "export" in op_low:
        return OriginDiagnostic(
            code="ERR_ORIGIN_EXPORT",
            severity="error",
            stage=str(stage),
            operation=str(operation),
            detail=f"Origin figure export failed during {operation} on {rel}: {msg}",
            hresult=hr,
            hints=(
                RemediationHint(
                    "check_output_permissions",
                    "Check output directory write permissions, path length, and off-canvas GraphObjects.",
                ),
            ),
        )

    if st_low == "save" or "save" in op_low:
        return OriginDiagnostic(
            code="ERR_ORIGIN_SAVE",
            severity="error",
            stage=str(stage),
            operation=str(operation),
            detail=f"Origin project save failed during {operation} on {rel}: {msg}",
            hresult=hr,
            hints=(
                RemediationHint(
                    "check_output_permissions",
                    "Ensure target project path is writable and not exclusively locked by another Origin window.",
                ),
            ),
        )

    return OriginDiagnostic(
        code="ERR_ORIGIN_COM_START",
        severity="error",
        stage=str(stage),
        operation=str(operation),
        detail=f"Origin COM initialization/call failed during {operation} on {rel}: {msg}",
        hresult=hr,
        hints=(
            RemediationHint(
                "check_origin_startup",
                "Verify OriginPro launches cleanly without license/activation dialogs and matches Python UAC elevation.",
            ),
            RemediationHint(
                "repair_com_registration",
                'If Origin was upgraded or moved, run "<OriginInstallFolder>\\Origin64.exe" /regserver as Administrator.',
            ),
        ),
    )


def _paths_equal_ci(a: Path, b: Path) -> bool:
    try:
        sa = os.path.normcase(os.path.normpath(str(a.resolve() if a.exists() else a)))
        sb = os.path.normcase(os.path.normpath(str(b.resolve() if b.exists() else b)))
        return sa == sb
    except Exception:
        return str(a).strip().lower() == str(b).strip().lower()


def _resolve_live_profile_cache_path() -> Path:
    """Resolve `%LOCALAPPDATA%\\OriginSci\\live_profile_v1.json` (overridable via `ORIGINSCI_PROFILE_CACHE`)."""
    override = os.environ.get("ORIGINSCI_PROFILE_CACHE", "").strip()
    if override:
        p = Path(override)
        if p.exists() and p.is_dir():
            return p / "live_profile_v1.json"
        if override.endswith(("/", "\\")) or p.suffix.lower() != ".json":
            return p / "live_profile_v1.json"
        return p
    if sys.platform == "win32" or os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            return Path(local_app) / "OriginSci" / "live_profile_v1.json"
        return Path.home() / "AppData" / "Local" / "OriginSci" / "live_profile_v1.json"
    return Path.home() / ".originsci" / "live_profile_v1.json"


def _make_live_profile_cache_key(
    com_exe: str = "",
    version_float: float = 0.0,
    originpro_version: str = "",
) -> str:
    raw_exe = str(com_exe or "").strip()
    if raw_exe:
        try:
            p_ex = Path(raw_exe)
            if p_ex.exists():
                raw_exe = str(p_ex.resolve())
        except Exception:
            pass
        exe_norm = os.path.normcase(os.path.normpath(raw_exe))
    else:
        exe_norm = ""
    try:
        vf_num = float(version_float or 0.0)
        if not math.isfinite(vf_num) or vf_num < 0.0:
            vf_num = 0.0
    except (TypeError, ValueError):
        vf_num = 0.0
    ver_r = round(vf_num, 2)
    op_v = str(originpro_version or "").strip()
    return f"{exe_norm}|{ver_r:.2f}|{op_v}"


def load_cached_live_profile(
    com_exe: str = "",
    version_float: float = 0.0,
    originpro_version: str = "",
) -> Optional[Dict[str, Any]]:
    """
    Load a cached live doctor capability profile keyed by `(com_exe_norm, round(version_float, 2), originpro_version)`.
    Returns `None` on missing cache, corrupt JSON, or version/executable mismatch.
    """
    cache_path = _resolve_live_profile_cache_path()
    if not cache_path.is_file():
        return None
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict) or int(payload.get("schema_version") or 0) != 1:
        return None
    entries = payload.get("entries")
    if not isinstance(entries, dict):
        return None
    key = _make_live_profile_cache_key(
        com_exe=com_exe,
        version_float=version_float,
        originpro_version=originpro_version,
    )
    entry = entries.get(key)
    if not isinstance(entry, dict):
        return None
    try:
        stored_vf = round(float(entry.get("version_float") or 0.0), 2)
        req_vf = round(float(version_float or 0.0), 2)
        if stored_vf != req_vf:
            return None
        if str(entry.get("originpro_version") or "").strip() != str(originpro_version or "").strip():
            return None
    except Exception:
        return None
    return json.loads(json.dumps(entry))


def save_cached_live_profile(profile: Dict[str, Any]) -> Optional[Path]:
    """Atomically persist a live doctor capability profile to the local JSON cache."""
    if not isinstance(profile, dict):
        return None
    cache_path = _resolve_live_profile_cache_path()
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None

    existing_entries: Dict[str, Any] = {}
    if cache_path.is_file():
        try:
            old_payload = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(old_payload, dict) and isinstance(old_payload.get("entries"), dict):
                existing_entries = dict(old_payload["entries"])
        except Exception:
            existing_entries = {}

    com_exe = str(profile.get("com_exe") or profile.get("active_com_server") or "").strip()
    try:
        vf_val = float(profile.get("version_float") or 0.0)
    except (TypeError, ValueError):
        vf_val = 0.0
    op_ver = str(profile.get("originpro_version") or "").strip()
    key = _make_live_profile_cache_key(
        com_exe=com_exe,
        version_float=vf_val,
        originpro_version=op_ver,
    )
    entry = dict(profile)
    entry["com_exe"] = com_exe
    entry["version_float"] = round(vf_val, 4) if vf_val > 0.0 else 0.0
    entry["originpro_version"] = op_ver
    entry["cache_key"] = key
    existing_entries[key] = entry

    doc = {
        "schema_version": 1,
        "updated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "entries": existing_entries,
    }
    tmp_path = cache_path.with_name(f".{cache_path.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, cache_path)
        return cache_path
    except OSError:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return None


def _apply_cached_profile_to_matrix(
    matrix: Dict[str, Dict[str, Any]],
    cached_profile: Dict[str, Any],
) -> None:
    """Upgrade matching capability matrix rows with cached live probe evidence."""
    probes = cached_profile.get("probes")
    if not isinstance(probes, dict):
        return
    ts = str(cached_profile.get("probed_at_utc") or "").strip()
    suffix = f" (live probe {ts})" if ts else " (cached live probe)"

    probe_to_matrix = (
        ("save_opju", "save_opju"),
        ("export_lzw_tiff_pdf", "tiff_lzw"),
        ("theme_gradient", "theme_oth"),
        ("layout_compose", "layout_compose"),
    )
    for p_key, m_key in probe_to_matrix:
        pdata = probes.get(p_key)
        if not isinstance(pdata, dict) or m_key not in matrix:
            continue
        pst = str(pdata.get("status") or "").lower()
        if pst == "pass":
            matrix[m_key] = CapabilityProbe(
                "available",
                "live",
                f"{str(pdata.get('detail') or p_key + ' passed')}{suffix}",
            ).to_dict()
        elif pst == "fail":
            matrix[m_key] = CapabilityProbe(
                "unavailable",
                "live",
                f"{str(pdata.get('detail') or p_key + ' failed')}{suffix}",
            ).to_dict()

    if str(cached_profile.get("verification_status") or "") == "live_verified" and "native_python" in matrix:
        matrix["native_python"] = CapabilityProbe(
            "available",
            "live",
            f"Native Origin COM session verified by live 6-probe check{suffix}.",
        ).to_dict()


def _format_origin_ui_lang(ui_lang: str, *, lang: str = "zh") -> str:
    code = str(ui_lang or "").strip()
    if not code:
        return ""
    up = code.upper()
    zh_map = {
        "C": "中文界面 C",
        "CHS": "中文界面 C",
        "ZH": "中文界面 C",
        "CHINESE": "中文界面 C",
        "E": "英文界面 E",
        "EN": "英文界面 E",
        "ENU": "英文界面 E",
        "ENGLISH": "英文界面 E",
        "J": "日文界面 J",
        "JPN": "日文界面 J",
        "JAPANESE": "日文界面 J",
        "G": "德文界面 G",
        "DEU": "德文界面 G",
        "GERMAN": "德文界面 G",
        "K": "韩文界面 K",
        "KOR": "韩文界面 K",
        "KOREAN": "韩文界面 K",
    }
    en_map = {
        "C": "Chinese UI C",
        "CHS": "Chinese UI C",
        "ZH": "Chinese UI C",
        "CHINESE": "Chinese UI C",
        "E": "English UI E",
        "EN": "English UI E",
        "ENU": "English UI E",
        "ENGLISH": "English UI E",
        "J": "Japanese UI J",
        "JPN": "Japanese UI J",
        "JAPANESE": "Japanese UI J",
        "G": "German UI G",
        "DEU": "German UI G",
        "GERMAN": "German UI G",
        "K": "Korean UI K",
        "KOR": "Korean UI K",
        "KOREAN": "Korean UI K",
    }
    if lang == "zh":
        return zh_map.get(up, f"界面语言 {code}")
    return en_map.get(up, f"UI language {code}")


def _infer_origin_edition(
    folder_path: Optional[Path] = None,
    reg_entries: Sequence[Dict[str, Any]] = (),
    active_exe: str = "",
) -> str:
    """Infer Origin edition (`OriginPro` / `Origin` / `Learning Edition` / ``) prioritizing folder & active_exe over registry."""
    local_tokens: List[str] = []
    if folder_path is not None:
        local_tokens.append(str(folder_path))
        local_tokens.append(folder_path.name)
        try:
            if folder_path.is_dir():
                for p_exe in folder_path.glob("Origin*.exe"):
                    local_tokens.append(p_exe.name)
        except OSError:
            pass
    if active_exe:
        local_tokens.append(str(active_exe))

    local_blob = " ".join(local_tokens).lower()
    if any(k in local_blob for k in ("learning edition", "learning_edition", "originle", "student edition", "learning")):
        return "Learning Edition"
    if "originpro" in local_blob:
        return "OriginPro"

    reg_tokens: List[str] = []
    explicit_pro: Optional[bool] = None
    for ent in reg_entries:
        if not isinstance(ent, dict):
            continue
        reg_tokens.append(str(ent.get("key") or ""))
        vals = ent.get("values")
        if isinstance(vals, dict):
            for k, v in vals.items():
                kl = str(k).strip().lower()
                sv = str(v or "").strip()
                if kl in ("edition", "product", "productname", "licensetype", "executable path", "installdir", "path", "exe"):
                    reg_tokens.append(sv)
                if kl in ("ispro", "pro"):
                    sv_l = sv.lower()
                    if sv_l in ("1", "true", "yes", "pro", "originpro"):
                        explicit_pro = True
                    elif sv_l in ("0", "false", "no", "standard"):
                        explicit_pro = False

    reg_blob = " ".join(reg_tokens).lower()
    if any(k in reg_blob for k in ("learning edition", "learning_edition", "originle", "student edition", "learning")):
        return "Learning Edition"
    if explicit_pro is True or "originpro" in reg_blob:
        return "OriginPro"
    if explicit_pro is False or "origin standard" in reg_blob:
        return "Origin"
    for ent in reg_entries:
        vals = ent.get("values") if isinstance(ent, dict) else None
        if isinstance(vals, dict):
            for k, v in vals.items():
                if str(k).strip().lower() in ("edition", "product", "productname"):
                    sv_l = str(v or "").strip().lower()
                    if sv_l in ("origin", "standard"):
                        return "Origin"
                    if "pro" in sv_l:
                        return "OriginPro"
    return ""


def _detect_bundled_python_in_folder(folder: Path) -> Optional[str]:
    """Detect Origin's own bundled Python (`<OriginDir>\\Python\\python.exe` or nested `Python3*`)."""
    try:
        if not folder.is_dir():
            return None
        direct = folder / "Python" / "python.exe"
        if direct.is_file():
            return str(direct.resolve())
        py_root = folder / "Python"
        if py_root.is_dir():
            for child in sorted(py_root.glob("Python3*"), reverse=True):
                cand = child / "python.exe"
                if cand.is_file():
                    return str(cand.resolve())
    except OSError:
        return None
    return None


def _default_origin_scan_roots() -> List[Path]:
    """Return standard OriginLab installation roots across C: and D: drives."""
    return [
        Path(r"C:\Program Files\OriginLab"),
        Path(r"C:\Program Files (x86)\OriginLab"),
        Path(r"D:\Program Files\OriginLab"),
        Path(r"D:\Program Files (x86)\OriginLab"),
    ]


def _collect_registry_install_dirs(reg_versions: Sequence[Dict[str, Any]]) -> List[Path]:
    """Extract candidate Origin installation directories from registry `Path`/`InstallDir`/`Exe`/`Executable Path` values."""
    out: List[Path] = []
    seen: set[str] = set()

    def _add_dir(raw_path: Path) -> None:
        key = os.path.normcase(os.path.normpath(str(raw_path)))
        if key not in seen:
            seen.add(key)
            out.append(raw_path)

    for ent in reg_versions:
        if not isinstance(ent, dict):
            continue
        vals = ent.get("values")
        if not isinstance(vals, dict):
            continue
        for k, v in vals.items():
            kl = str(k).strip().lower()
            if kl not in (
                "path",
                "installdir",
                "installpath",
                "dir",
                "exe",
                "originexe",
                "executable",
                "executable path",
                "programfolder",
            ):
                continue
            raw_s = str(v or "").strip().strip('"').strip("'")
            if not raw_s:
                continue
            if kl in ("exe", "originexe", "executable") or raw_s.lower().endswith(".exe"):
                cleaned = _clean_com_server_exe(raw_s)
                if not cleaned:
                    continue
                cand_dir = Path(cleaned).parent
            else:
                cand_dir = Path(raw_s)
            try:
                if not cand_dir.is_dir():
                    continue
                if any(p.is_file() for p in cand_dir.glob("Origin*.exe")):
                    _add_dir(cand_dir)
                else:
                    for sub in sorted(cand_dir.iterdir()):
                        if sub.is_dir() and any(p.is_file() for p in sub.glob("Origin*.exe")):
                            _add_dir(sub)
            except OSError:
                continue
    return out


def _read_active_com_server_exe() -> str:
    """Lightweight Windows registry read of active Origin COM LocalServer32 executable."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg
    except Exception:
        return ""

    def _rd(subkey: str) -> str:
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, subkey) as k:
                val, _ = winreg.QueryValueEx(k, "")
                return str(val or "")
        except OSError:
            return ""

    for progid in ("Origin.ApplicationSI", "Origin.Application"):
        clsid = _rd(f"{progid}\\CLSID")
        srv_raw = _rd(f"CLSID\\{clsid}\\LocalServer32") if clsid else ""
        exe_clean = _clean_com_server_exe(srv_raw)
        if exe_clean:
            return exe_clean
    return ""


def _scan_windows_origin_registry() -> Tuple[Dict[str, Dict[str, str]], str, List[Dict[str, Any]]]:
    """Read Origin COM servers and HKLM/HKCU OriginLab version keys without spawning Origin64.exe."""
    import winreg

    def _read_default(root: Any, subkey: str) -> str:
        try:
            with winreg.OpenKey(root, subkey) as k:
                val, _ = winreg.QueryValueEx(k, "")
                return str(val or "")
        except OSError:
            return ""

    com_servers: Dict[str, Dict[str, str]] = {}
    active_exe = ""
    for progid in ("Origin.ApplicationSI", "Origin.Application"):
        clsid = _read_default(winreg.HKEY_CLASSES_ROOT, f"{progid}\\CLSID")
        srv_raw = _read_default(winreg.HKEY_CLASSES_ROOT, f"CLSID\\{clsid}\\LocalServer32") if clsid else ""
        exe_clean = _clean_com_server_exe(srv_raw)
        if exe_clean and not active_exe:
            active_exe = exe_clean
        if clsid or exe_clean:
            com_servers[progid] = {"clsid": clsid, "raw": srv_raw, "exe": exe_clean}

    allowed_val_names = {
        "language",
        "path",
        "installdir",
        "installpath",
        "dir",
        "exe",
        "originexe",
        "executable",
        "executable path",
        "programfolder",
        "version",
        "edition",
        "product",
        "productname",
        "licensetype",
        "ispro",
        "pro",
    }
    intl_allowed = {"language", "executable path", "installdir", "installpath", "edition", "productname"}

    reg_versions: List[Dict[str, Any]] = []
    for root_name, root_key in (("HKLM", winreg.HKEY_LOCAL_MACHINE), ("HKCU", winreg.HKEY_CURRENT_USER)):
        for base in (r"SOFTWARE\OriginLab", r"SOFTWARE\WOW6432Node\OriginLab"):
            try:
                with winreg.OpenKey(root_key, base) as k:
                    idx = 0
                    while True:
                        try:
                            sub = winreg.EnumKey(k, idx)
                            idx += 1
                        except OSError:
                            break
                        if not sub.lower().startswith("origin"):
                            continue
                        vals: Dict[str, Any] = {}
                        try:
                            with winreg.OpenKey(k, sub) as sk:
                                j = 0
                                while True:
                                    try:
                                        vn, vv, _ = winreg.EnumValue(sk, j)
                                        j += 1
                                        if vn.lower() in allowed_val_names:
                                            vals[vn] = vv
                                    except OSError:
                                        break
                                try:
                                    with winreg.OpenKey(sk, "International") as ik:
                                        j2 = 0
                                        while True:
                                            try:
                                                ivn, ivv, _ = winreg.EnumValue(ik, j2)
                                                j2 += 1
                                                if ivn.lower() in intl_allowed and ivn not in vals:
                                                    vals[ivn] = ivv
                                            except OSError:
                                                break
                                except OSError:
                                    pass
                        except OSError:
                            pass
                        vf_sub = parse_origin_version(sub)
                        if vf_sub <= 0.0 and vals.get("Version"):
                            vf_sub = parse_origin_version(vals.get("Version"))
                        reg_versions.append(
                            {
                                "hive": root_name,
                                "key": f"{base}\\{sub}",
                                "version_float": vf_sub,
                                "release_name": version_float_to_release_name(vf_sub),
                                "values": vals,
                            }
                        )
            except OSError:
                pass
    return com_servers, active_exe, reg_versions


def _build_doctor_summaries(
    *,
    platform_name: str,
    caps: OriginCapabilities,
    ready_native: bool,
    op_inst: bool,
    ox_inst: bool,
    active_exe: str,
    bundled_pythons: Sequence[str],
    live_profile_cached: bool,
    live_probes_executed: bool = False,
    passed_probes: Optional[int] = None,
    total_probes: int = 6,
) -> Tuple[str, str]:
    """Build plain-language Chinese (`summary_zh`) and English (`summary_en`) doctor summaries with copy-pasteable fixes."""
    mat = caps.matrix or {}
    total_caps = len(mat) or len(CAPABILITY_MATRIX_KEYS)
    avail_caps = sum(1 for v in mat.values() if isinstance(v, dict) and v.get("state") == "available")

    if platform_name != "win32":
        zh = (
            f"当前系统为 {platform_name}，不支持本机 Windows OriginPro COM；"
            f"可用 --skip-origin 生成 300 DPI 离线预览、Source_Data.xlsx 与 *_repro_config.json，带回 Windows 重建 .opju。"
        )
        en = (
            f"Current platform is {platform_name} (Windows is required for native OriginPro COM). "
            "Pass --skip-origin to export 300 DPI offline previews, Source_Data.xlsx, and *_repro_config.json for Windows .opju rebuild."
        )
        return zh, en

    display_brand = caps.edition or "Origin"
    rel_clean = caps.release_name
    if display_brand == "OriginPro" and rel_clean.startswith("Origin "):
        rel_display = "OriginPro " + rel_clean[len("Origin "):]
    elif display_brand == "Learning Edition" and "Learning" not in rel_clean:
        rel_display = f"{rel_clean} (Learning Edition)"
    else:
        rel_display = rel_clean

    lang_zh = _format_origin_ui_lang(caps.ui_language, lang="zh")
    lang_en = _format_origin_ui_lang(caps.ui_language, lang="en")
    ver_tag_zh = f"{caps.version_float:g}" if caps.version_float > 0 else "版本未知"
    ver_tag_en = f"{caps.version_float:g}" if caps.version_float > 0 else "version unknown"
    meta_zh = f"{ver_tag_zh}，{lang_zh}" if lang_zh else ver_tag_zh
    meta_en = f"{ver_tag_en}, {lang_en}" if lang_en else ver_tag_en

    if caps.tier == "full_native":
        tier_zh = "属于 2021–2026+ 一等支持档位 (full_native)"
        tier_en = "in the 2021–2026+ first-class tier (full_native)"
    elif caps.tier == "compat_native":
        tier_zh = "属于 2018–2020b 旧版兼容档位 (compat_native，仍可用，推荐 2021–2026+ 获得完整体验)"
        tier_en = "in the 2018–2020b legacy compatibility tier (compat_native; 2021–2026+ recommended)"
    elif caps.tier == "legacy_opj":
        tier_zh = "属于 9.0–2017 旧版 .opj 兼容档位 (legacy_opj)"
        tier_en = "in the 9.0–2017 legacy .opj tier (legacy_opj)"
    else:
        tier_zh = "版本暂未识别 (unknown)"
        tier_en = "version not yet identified (unknown)"

    fix_zh = ""
    fix_en = ""
    if not op_inst or not ox_inst:
        py_cmd = f'"{sys.executable}" -m pip install originpro'
        alt_zh = f'；或改用 Origin 内置 Python：$env:SCIORIGIN_PYTHON = "{bundled_pythons[0]}"' if bundled_pythons else ""
        alt_en = f' (or use Origin bundled Python: $env:SCIORIGIN_PYTHON = "{bundled_pythons[0]}")' if bundled_pythons else ""
        fix_zh = f"当前 Python 缺少 originpro/OriginExt，一行修复：{py_cmd}{alt_zh}。"
        fix_en = f"Active Python lacks originpro/OriginExt. Fix: {py_cmd}{alt_en}."
    elif not active_exe or not Path(active_exe).exists():
        exe_hint = active_exe or r"<OriginInstallDir>\Origin64.exe"
        fix_zh = f'未检测到可用 Origin COM 服务，请以管理员身份运行："{exe_hint}" /regserver（或先加 --skip-origin 出离线预览）。'
        fix_en = f'Origin COM server is unregistered/missing. Run as Administrator: "{exe_hint}" /regserver (or pass --skip-origin for offline preview).'
    elif live_probes_executed and passed_probes is not None:
        shield_zh = "已开启" if caps.needs_com_text_shield else "无需开启"
        shield_en = "enabled" if caps.needs_com_text_shield else "not needed"
        fix_zh = f"本机实测完成：{passed_probes}/{total_probes} 项探针通过（状态：{caps.verification_status}，COM 文本防横线保护：{shield_zh}）。"
        fix_en = f"Live self-check complete: {passed_probes}/{total_probes} probes passed (status: {caps.verification_status}, COM text overline shield: {shield_en})."
    elif live_profile_cached:
        shield_zh = "已开启" if caps.needs_com_text_shield else "无需开启"
        shield_en = "enabled" if caps.needs_com_text_shield else "not needed"
        fix_zh = f"已命中本机实测缓存档案（状态：{caps.verification_status}，COM 文本防横线保护：{shield_zh}），可直接原生出图。"
        fix_en = f"Cached live verification profile active (status: {caps.verification_status}, COM text shield: {shield_en}); ready for native rendering."
    elif ready_native:
        fix_zh = (
            "尚未运行本机 6 项实测缓存，可运行 5 秒自检："
            "powershell -ExecutionPolicy Bypass -File skills/origin-sci-pipeline/scripts/invoke_sciorigin.ps1 doctor --live"
        )
        fix_en = (
            "No cached live profile yet; run a 5-second local check: "
            "powershell -ExecutionPolicy Bypass -File skills/origin-sci-pipeline/scripts/invoke_sciorigin.ps1 doctor --live"
        )

    if active_exe or caps.version_float > 0:
        zh = f"已检测到 {rel_display} ({meta_zh})，{tier_zh}；{avail_caps}/{total_caps} 项接口可用。{fix_zh}"
        en = f"Detected {rel_display} ({meta_en}), {tier_en}; {avail_caps}/{total_caps} capabilities ready. {fix_en}"
    else:
        zh = f"未检测到已安装的 OriginPro（{avail_caps}/{total_caps} 项接口可用）。{fix_zh}"
        en = f"No installed OriginPro detected ({avail_caps}/{total_caps} capabilities ready). {fix_en}"
    return zh.strip(), en.strip()


def detect_installed_origins() -> Dict[str, Any]:
    """
    Inspect Windows registry, OriginLab install folders, and Python package metadata
    WITHOUT importing `originpro` or launching `Origin64.exe`.
    """
    op_spec = importlib.util.find_spec("originpro")
    ox_spec = importlib.util.find_spec("OriginExt")
    w32_spec = importlib.util.find_spec("win32com")
    op_inst = bool(op_spec is not None)
    ox_inst = bool(ox_spec is not None)
    w32_inst = bool(w32_spec is not None)
    op_ver = _pkg_version_safe("originpro")
    ox_ver = _pkg_version_safe("OriginExt")
    python_packages: Dict[str, bool] = {
        "numpy": bool(importlib.util.find_spec("numpy") is not None),
        "pandas": bool(importlib.util.find_spec("pandas") is not None),
        "openpyxl": bool(importlib.util.find_spec("openpyxl") is not None),
        "pillow": bool(importlib.util.find_spec("PIL") is not None),
        "matplotlib": bool(importlib.util.find_spec("matplotlib") is not None),
        "scipy": bool(importlib.util.find_spec("scipy") is not None),
    }

    env_ver = parse_origin_version(os.environ.get("SCIORIGIN_ORIGIN_VERSION"))
    diagnostics: List[OriginDiagnostic] = []

    if not op_inst or not ox_inst:
        missing_pkgs = [p for p, ok in (("originpro", op_inst), ("OriginExt", ox_inst)) if not ok]
        diagnostics.append(
            OriginDiagnostic(
                code="ERR_ORIGIN_PYTHON_MISSING",
                severity="error",
                stage="doctor",
                operation="check_python_bridge",
                detail=f"Active Python interpreter ({sys.executable}) is missing: {', '.join(missing_pkgs)}.",
                hints=(
                    RemediationHint(
                        "select_python",
                        "Switch to the Python environment where originpro/OriginExt are installed (e.g. py311).",
                    ),
                    RemediationHint(
                        "install_python_bridge",
                        f'Run: "{sys.executable}" -m pip install originpro',
                    ),
                ),
            )
        )

    if sys.platform != "win32":
        diagnostics.append(
            OriginDiagnostic(
                code="ERR_ORIGIN_COM_UNREGISTERED",
                severity="error",
                stage="doctor",
                operation="check_platform",
                detail=f"OriginPro COM automation is only supported on Windows (current platform: {sys.platform}).",
                hints=(
                    RemediationHint(
                        "repair_com_registration",
                        "Run native Origin rendering on a Windows host with OriginPro installed.",
                    ),
                ),
            )
        )
        caps = build_capabilities(
            env_ver,
            originpro_version=op_ver,
            originext_version=ox_ver,
            detected_via=("env:SCIORIGIN_ORIGIN_VERSION" if env_ver > 0 else "non_windows"),
            originpro_installed=op_inst,
            originext_installed=ox_inst,
            win32com_installed=w32_inst,
        )
        uff_snap = discover_local_origin_assets(max_items=0)
        summary_zh, summary_en = _build_doctor_summaries(
            platform_name=sys.platform,
            caps=caps,
            ready_native=False,
            op_inst=op_inst,
            ox_inst=ox_inst,
            active_exe="",
            bundled_pythons=(),
            live_profile_cached=False,
        )
        return {
            "schema_version": 1,
            "probe_mode": "static",
            "live_session_executed": False,
            "platform": sys.platform,
            "python_executable": sys.executable,
            "originpro_installed": op_inst,
            "originpro_version": op_ver,
            "originext_installed": ox_inst,
            "originext_version": ox_ver,
            "win32com_installed": w32_inst,
            "python_packages": python_packages,
            "active_com_server": None,
            "registry_versions": [],
            "installed_folders": [],
            "bundled_pythons": [],
            "user_files_dir": uff_snap["user_files_dir"],
            "user_asset_counts": uff_snap["counts"],
            "live_profile_cached": False,
            "cached_live_profile": None,
            "capabilities": caps.to_dict(),
            "capability_matrix": caps.matrix,
            "diagnostics": [d.to_dict() for d in diagnostics],
            "ready_for_native_run": False,
            "recommended_execution_mode": "offline_preview",
            "switch_version_hint": None,
            "summary_zh": summary_zh,
            "summary_en": summary_en,
        }

    com_servers, active_exe, reg_versions = _scan_windows_origin_registry()

    ui_lang = ""
    for rv in reg_versions:
        vals = rv.get("values") if isinstance(rv, dict) else None
        if isinstance(vals, dict):
            for k, v in vals.items():
                if str(k).strip().lower() == "language" and str(v or "").strip():
                    ui_lang = str(v).strip()
                    break
        if ui_lang:
            break

    scan_dirs: List[Path] = []
    for base_dir in _default_origin_scan_roots():
        try:
            if base_dir.exists() and base_dir.is_dir():
                for child in sorted(base_dir.iterdir()):
                    if child.is_dir():
                        scan_dirs.append(child)
        except OSError:
            pass
    for reg_dir in _collect_registry_install_dirs(reg_versions):
        scan_dirs.append(reg_dir)
    for srv_info in com_servers.values():
        srv_exe = str((srv_info or {}).get("exe") or "").strip()
        if srv_exe:
            p_srv = Path(srv_exe).parent
            if p_srv.exists():
                scan_dirs.append(p_srv)
    if active_exe:
        p_act = Path(active_exe).parent
        if p_act.exists():
            scan_dirs.append(p_act)

    installed_folders: List[Dict[str, Any]] = []
    bundled_pythons: List[str] = []
    seen_dirs: set[str] = set()
    for d in scan_dirs:
        try:
            d_use = d.resolve() if d.exists() else d
        except OSError:
            d_use = d
        key_d = os.path.normcase(os.path.normpath(str(d_use)))
        if key_d in seen_dirs:
            continue
        seen_dirs.add(key_d)
        try:
            exes = sorted(
                [str(p) for p in d_use.glob("Origin*.exe") if p.is_file()],
                key=lambda s: ("64" not in Path(s).name, Path(s).name),
            )
        except OSError:
            exes = []
        if not exes:
            continue
        vf_dir = parse_origin_version(d_use.name)
        is_act = bool(active_exe and _paths_equal_ci(Path(active_exe).parent, d_use))
        bundled_py = _detect_bundled_python_in_folder(d_use)
        folder_ed = _infer_origin_edition(
            d_use,
            reg_versions if is_act else (),
            active_exe if is_act else "",
        )
        installed_folders.append(
            {
                "folder": str(d_use),
                "executables": exes,
                "inferred_version": vf_dir,
                "release_name": version_float_to_release_name(vf_dir),
                "edition": folder_ed,
                "bundled_python": bundled_py,
                "is_active_com": is_act,
            }
        )
        if bundled_py:
            if is_act:
                bundled_pythons.insert(0, bundled_py)
            else:
                bundled_pythons.append(bundled_py)

    # Deduplicate bundled_pythons while preserving active-COM-first priority
    dedup_bundled: List[str] = []
    seen_py: set[str] = set()
    for bp in bundled_pythons:
        k_bp = os.path.normcase(os.path.normpath(bp))
        if k_bp not in seen_py:
            seen_py.add(k_bp)
            dedup_bundled.append(bp)
    bundled_pythons = dedup_bundled

    detected_ver = env_ver
    detected_via = "env:SCIORIGIN_ORIGIN_VERSION" if env_ver > 0 else "none"
    com_folder_ver = parse_origin_version(Path(active_exe).parent.name) if active_exe else 0.0
    if detected_ver <= 0.0 and active_exe:
        detected_ver = com_folder_ver
        if detected_ver > 0.0:
            detected_via = "com_server_folder"
    if detected_ver <= 0.0 and reg_versions:
        best_reg = max((r["version_float"] for r in reg_versions if r["version_float"] > 0.0), default=0.0)
        if best_reg > 0.0:
            detected_ver = best_reg
            detected_via = "registry_key"
    if detected_ver <= 0.0 and installed_folders:
        best_dir = max((f["inferred_version"] for f in installed_folders if f["inferred_version"] > 0.0), default=0.0)
        if best_dir > 0.0:
            detected_ver = best_dir
            detected_via = "install_folder"

    active_folder_path = Path(active_exe).parent if active_exe else (
        Path(installed_folders[0]["folder"]) if installed_folders else None
    )
    matched_reg_entries = [
        rv for rv in reg_versions
        if isinstance(rv, dict)
        and (
            (detected_ver > 0.0 and abs(float(rv.get("version_float") or 0.0) - detected_ver) < 0.03)
            or (
                active_folder_path is not None
                and any(
                    str(active_folder_path).lower() in str(v or "").lower()
                    for v in (rv.get("values") or {}).values()
                )
            )
        )
    ]
    edition_val = _infer_origin_edition(
        active_folder_path,
        matched_reg_entries or reg_versions,
        active_exe,
    )

    cached_profile = load_cached_live_profile(
        com_exe=active_exe,
        version_float=detected_ver,
        originpro_version=op_ver,
    )
    needs_shield_val = True
    v_status_override: Optional[str] = None
    if cached_profile is not None:
        needs_shield_val = bool(cached_profile.get("needs_com_text_shield", True))
        if str(cached_profile.get("verification_status") or "") == "live_verified":
            v_status_override = "live_verified"
        if not edition_val and cached_profile.get("edition"):
            edition_val = str(cached_profile["edition"])
        if not ui_lang and cached_profile.get("ui_language"):
            ui_lang = str(cached_profile["ui_language"])

    caps = build_capabilities(
        detected_ver,
        originpro_version=op_ver,
        originext_version=ox_ver,
        com_exe=active_exe,
        ui_language=ui_lang,
        edition=edition_val,
        needs_com_text_shield=needs_shield_val,
        detected_via=detected_via,
        verification_status=v_status_override,
        originpro_installed=op_inst,
        originext_installed=ox_inst,
        win32com_installed=w32_inst,
        com_servers=com_servers,
    )
    if cached_profile is not None:
        _apply_cached_profile_to_matrix(caps.matrix, cached_profile)

    switch_hint = None
    if len(installed_folders) > 1:
        switch_hint = 'Run as Administrator to switch COM server: "<OriginInstallFolder>\\Origin64.exe" /regserver'

    active_exe_exists = bool(active_exe and Path(active_exe).exists())
    if not active_exe:
        diagnostics.append(
            OriginDiagnostic(
                code="ERR_ORIGIN_COM_UNREGISTERED",
                severity="error",
                stage="doctor",
                operation="check_com_registration",
                detail="Neither Origin.ApplicationSI nor Origin.Application has a registered LocalServer32 executable.",
                hints=(
                    RemediationHint(
                        "repair_com_registration",
                        'Run as Administrator: "<OriginInstallFolder>\\Origin64.exe" /regserver',
                    ),
                ),
            )
        )
    elif not active_exe_exists:
        diagnostics.append(
            OriginDiagnostic(
                code="ERR_ORIGIN_COM_SERVER_MISSING",
                severity="error",
                stage="doctor",
                operation="check_com_server_exe",
                detail=f"Registered COM server executable does not exist on disk: {active_exe}",
                hints=(
                    RemediationHint(
                        "repair_com_registration",
                        'Re-register a valid Origin64.exe installation as Administrator using /regserver.',
                    ),
                ),
            )
        )

    if len(installed_folders) > 1:
        diagnostics.append(
            OriginDiagnostic(
                code="WARN_ORIGIN_MULTI_VERSION",
                severity="warning",
                stage="doctor",
                operation="check_multi_install",
                detail=f"Detected {len(installed_folders)} Origin installations; active COM server is '{active_exe or 'none'}'.",
                hints=(
                    RemediationHint(
                        "switch_origin_version",
                        switch_hint or 'Run "<OriginInstallFolder>\\Origin64.exe" /regserver as Administrator.',
                    ),
                ),
            )
        )

    si_exe = str((com_servers.get("Origin.ApplicationSI") or {}).get("exe") or "").strip()
    app_exe = str((com_servers.get("Origin.Application") or {}).get("exe") or "").strip()
    if (env_ver > 0.0 and com_folder_ver > 0.0 and abs(env_ver - com_folder_ver) >= 0.04) or (
        si_exe and app_exe and not _paths_equal_ci(Path(si_exe).parent, Path(app_exe).parent)
    ):
        diagnostics.append(
            OriginDiagnostic(
                code="WARN_ORIGIN_VERSION_MISMATCH",
                severity="warning",
                stage="doctor",
                operation="check_version_consistency",
                detail=(
                    f"Version mismatch detected (SCIORIGIN_ORIGIN_VERSION={env_ver or 'unset'}, "
                    f"COM folder={com_folder_ver or 'unknown'}, SI={si_exe or 'none'}, App={app_exe or 'none'})."
                ),
                hints=(
                    RemediationHint(
                        "switch_origin_version",
                        'Align SCIORIGIN_ORIGIN_VERSION or re-register the intended Origin64.exe with /regserver.',
                    ),
                ),
            )
        )

    if detected_ver >= 10.0:
        diagnostics.append(
            OriginDiagnostic(
                code="WARN_ORIGIN_OPJ_SAVE_REMOVED",
                severity="warning",
                stage="doctor",
                operation="check_project_format",
                detail=f"{caps.release_name} (>= 2023) cannot save legacy .opj files; projects save as .opju.",
                hints=(),
            )
        )
    elif 0.0 < detected_ver < 9.5:
        diagnostics.append(
            OriginDiagnostic(
                code="WARN_ORIGIN_LEGACY_FORMAT_ONLY",
                severity="warning",
                stage="doctor",
                operation="check_project_format",
                detail=f"{caps.release_name} (< 2018) supports only legacy .opj/.otp formats (no Unicode .opju/.otpu).",
                hints=(
                    RemediationHint(
                        "switch_origin_version",
                        "Upgrade or register Origin 2018+ (2021+ recommended) for native .opju/.otpu support.",
                    ),
                ),
            )
        )

    has_blocking_err = any(d.severity == "error" for d in diagnostics)
    ready_native = bool(op_inst and ox_inst and active_exe_exists and not has_blocking_err)
    uff_snap = discover_local_origin_assets(
        max_items=0,
        preferred_version=detected_ver,
        active_exe=active_exe,
    )
    try:
        uff_hygiene = audit_origin_uff_hygiene(
            uff_dir=uff_snap["user_files_dir"],
            include_details=False,
        )
    except Exception as exc_uff:
        uff_hygiene = {
            "status": "audit_error",
            "has_pollution": False,
            "total_polluted_items": 0,
            "audit_errors": [str(exc_uff)],
        }
    if uff_hygiene.get("audit_errors"):
        diagnostics.append(
            OriginDiagnostic(
                code="WARN_ORIGIN_UFF_AUDIT_FAILED",
                severity="warning",
                stage="doctor",
                operation="check_uff_hygiene",
                detail=f"Some Origin UFF hygiene files could not be parsed cleanly: {uff_hygiene['audit_errors'][:3]}",
                hints=(
                    RemediationHint(
                        "inspect_uff_files",
                        "Inspect Origin User Files XML/INI encoding or syntax with: invoke_sciorigin.ps1 doctor --uff-audit",
                    ),
                ),
            )
        )
    if uff_hygiene.get("has_pollution"):
        pol_cnt = int(uff_hygiene.get("total_polluted_items") or 0)
        tpl_act = int((uff_hygiene.get("templates") or {}).get("actionable_count") or 0)
        tpl_miss = int((uff_hygiene.get("templates") or {}).get("external_missing") or 0)
        mru_bad = int((uff_hygiene.get("recent_files") or {}).get("polluted_count") or 0)
        stray_cnt = int((uff_hygiene.get("stray_exports") or {}).get("count") or 0)
        diagnostics.append(
            OriginDiagnostic(
                code="WARN_ORIGIN_UFF_POLLUTED",
                severity="warning",
                stage="doctor",
                operation="check_uff_hygiene",
                detail=(
                    f"Detected {pol_cnt} actionable UFF hygiene issue(s) in Origin User Files "
                    f"(actionable_templates={tpl_act}, dead_template_links={tpl_miss}, "
                    f"temp_or_stale_mru={mru_bad}, stray_mangled_exports={stray_cnt})."
                ),
                hints=(
                    RemediationHint(
                        "audit_and_clean_uff",
                        "Preview safely with: invoke_sciorigin.ps1 uff-clean --dry-run (or doctor --uff-audit).",
                    ),
                ),
            )
        )
    summary_zh, summary_en = _build_doctor_summaries(
        platform_name=sys.platform,
        caps=caps,
        ready_native=ready_native,
        op_inst=op_inst,
        ox_inst=ox_inst,
        active_exe=active_exe,
        bundled_pythons=bundled_pythons,
        live_profile_cached=bool(cached_profile is not None),
    )

    return {
        "schema_version": 1,
        "probe_mode": "static",
        "live_session_executed": False,
        "platform": sys.platform,
        "python_executable": sys.executable,
        "originpro_installed": op_inst,
        "originpro_version": op_ver,
        "originext_installed": ox_inst,
        "originext_version": ox_ver,
        "win32com_installed": w32_inst,
        "python_packages": python_packages,
        "active_com_server": active_exe or None,
        "com_servers": com_servers,
        "registry_versions": reg_versions,
        "installed_folders": installed_folders,
        "bundled_pythons": bundled_pythons,
        "user_files_dir": uff_snap["user_files_dir"],
        "user_asset_counts": uff_snap["counts"],
        "uff_hygiene": uff_hygiene,
        "live_profile_cached": bool(cached_profile is not None),
        "cached_live_profile": cached_profile,
        "capabilities": caps.to_dict(),
        "capability_matrix": caps.matrix,
        "diagnostics": [d.to_dict() for d in diagnostics],
        "ready_for_native_run": ready_native,
        "recommended_execution_mode": "origin_native" if ready_native else "offline_preview",
        "switch_version_hint": switch_hint,
        "summary_zh": summary_zh,
        "summary_en": summary_en,
    }


_ASSET_SCAN_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        "_sciorigin_uff_backups",
        "apps",
        "autosave",
        "backup",
        "filters",
        "fitfunc",
        "originc",
        "pyworkflow",
    }
)


def discover_origin_user_files_dirs(
    *,
    preferred_version: float = 0.0,
    active_exe: str = "",
) -> Tuple[List[Path], List[Path]]:
    """
    Zero-COM static discovery of Origin User Files Folder(s) and System Install Folder(s).
    Priority: `SCIORIGIN_USER_FILES_DIR` env > HKCU Origin International/UserPath registry
    (ordered by `preferred_version` / highest Origin version) > `~/Documents/OriginLab/User Files`.
    Returns `(user_dirs, system_dirs)`.
    """
    user_dirs: List[Path] = []
    system_dirs: List[Path] = []
    seen_u: set[str] = set()
    seen_s: set[str] = set()

    def _add_u(raw_p: Optional[str | Path]) -> None:
        if not raw_p:
            return
        s = str(raw_p).strip().strip('"')
        if not s:
            return
        p = Path(s)
        try:
            if p.is_dir():
                rp = p.resolve()
                k = str(rp).lower()
                if k not in seen_u:
                    seen_u.add(k)
                    user_dirs.append(rp)
        except OSError:
            pass

    def _add_s(raw_p: Optional[str | Path]) -> None:
        if not raw_p:
            return
        s = str(raw_p).strip().strip('"')
        if not s:
            return
        p = Path(s)
        try:
            if p.is_dir():
                rp = p.resolve()
                k = str(rp).lower()
                if k not in seen_s:
                    seen_s.add(k)
                    system_dirs.append(rp)
        except OSError:
            pass

    env_uff = os.environ.get("SCIORIGIN_USER_FILES_DIR", "").strip()
    if env_uff:
        for part in env_uff.split(os.pathsep):
            _add_u(part)

    if active_exe:
        try:
            _add_s(Path(active_exe).parent)
        except OSError:
            pass

    if sys.platform == "win32":
        try:
            import winreg

            eff_pref = float(preferred_version or 0.0)
            if eff_pref <= 0.0 and not active_exe:
                for progid in ("Origin.ApplicationSI", "Origin.Application"):
                    try:
                        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, f"{progid}\\CLSID") as kc:
                            clsid, _ = winreg.QueryValueEx(kc, "")
                        if clsid:
                            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, f"CLSID\\{clsid}\\LocalServer32") as ks:
                                srv_raw, _ = winreg.QueryValueEx(ks, "")
                            exe_c = _clean_com_server_exe(str(srv_raw or ""))
                            if exe_c:
                                _add_s(Path(exe_c).parent)
                                eff_pref = parse_origin_version(Path(exe_c).parent.name)
                                break
                    except OSError:
                        pass

            reg_hits: List[Tuple[Tuple[int, float], str, str]] = []
            for base in (r"Software\OriginLab", r"Software\WOW6432Node\OriginLab"):
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as k_base:
                        idx = 0
                        while True:
                            try:
                                sub = winreg.EnumKey(k_base, idx)
                                idx += 1
                            except OSError:
                                break
                            if not sub.lower().startswith("origin"):
                                continue
                            vf = parse_origin_version(sub)
                            is_pref = 1 if (eff_pref > 0.0 and abs(vf - eff_pref) < 0.06) else 0
                            u_cand = ""
                            e_cand = ""
                            for rel_sk in (f"{base}\\{sub}\\International", f"{base}\\{sub}"):
                                try:
                                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rel_sk) as sk:
                                        j = 0
                                        while True:
                                            try:
                                                vn, vv, _ = winreg.EnumValue(sk, j)
                                                j += 1
                                            except OSError:
                                                break
                                            vnl = str(vn).strip().lower()
                                            vvs = str(vv or "").strip()
                                            if not vvs:
                                                continue
                                            if vnl in ("path", "userpath", "userfilesfolder") and not u_cand:
                                                u_cand = vvs
                                            elif vnl in ("executable path", "installdir", "exepath") and not e_cand:
                                                e_cand = vvs
                                except OSError:
                                    pass
                            if u_cand or e_cand:
                                reg_hits.append(((is_pref, vf), u_cand, e_cand))
                except OSError:
                    pass

            for _prio, u_cand, e_cand in sorted(reg_hits, key=lambda item: item[0], reverse=True):
                _add_u(u_cand)
                _add_s(e_cand)
        except Exception:
            pass

    try:
        doc_ol = Path.home() / "Documents" / "OriginLab"
        if doc_ol.is_dir():
            _add_u(doc_ol / "User Files")
            for sub_d in sorted(doc_ol.iterdir(), reverse=True):
                if sub_d.is_dir():
                    _add_u(sub_d / "User Files")
    except OSError:
        pass

    return user_dirs, system_dirs


def _walk_origin_asset_root(
    root_dir: Path,
    *,
    scope: str,
    max_depth: int = 3,
) -> Dict[str, List[Dict[str, Any]]]:
    buckets: Dict[str, List[Dict[str, Any]]] = {
        "templates": [],
        "themes": [],
        "palettes": [],
        "projects": [],
    }
    ext_to_bucket = {
        ".otpu": "templates",
        ".otp": "templates",
        ".oth": "themes",
        ".pal": "palettes",
        ".opu": "palettes",
        ".opju": "projects",
        ".opj": "projects",
    }

    def _recurse(cur: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            entries = sorted(cur.iterdir(), key=lambda p: (not p.is_file(), p.name.lower()))
        except OSError:
            return
        for entry in entries:
            try:
                if entry.is_dir():
                    if entry.name.lower() in _ASSET_SCAN_SKIP_DIRS:
                        continue
                    _recurse(entry, depth + 1)
                elif entry.is_file():
                    ext = entry.suffix.lower()
                    b_key = ext_to_bucket.get(ext)
                    if b_key is None:
                        continue
                    if b_key == "projects" and (scope == "system" or depth > 1):
                        continue
                    sz = entry.stat().st_size
                    if sz <= 0:
                        continue
                    rel = entry.relative_to(root_dir).as_posix()
                    buckets[b_key].append(
                        {
                            "name": entry.name,
                            "stem": entry.stem,
                            "ext": ext,
                            "rel_path": rel,
                            "path": str(entry.resolve()),
                            "scope": scope,
                            "size_bytes": int(sz),
                        }
                    )
            except OSError:
                continue

    _recurse(root_dir, 0)
    return buckets


def discover_local_origin_assets(
    *,
    query: Optional[str] = None,
    kind: str = "all",
    include_system: bool = False,
    max_items: int = 200,
    user_files_dir: Optional[str | Path] = None,
    preferred_version: float = 0.0,
    active_exe: str = "",
) -> Dict[str, Any]:
    """
    Enumerate local Origin templates (`.otpu`/`.otp`), graph themes (`.oth`), color palettes
    (`.pal`/`.opu`), and top-level User Files reference projects (`.opju`/`.opj`) without COM.
    """
    if user_files_dir is not None and str(user_files_dir).strip():
        u_cand = Path(str(user_files_dir).strip())
        user_dirs = [u_cand.resolve()] if u_cand.is_dir() else []
        _, sys_dirs = discover_origin_user_files_dirs(preferred_version=preferred_version, active_exe=active_exe)
    else:
        user_dirs, sys_dirs = discover_origin_user_files_dirs(
            preferred_version=preferred_version,
            active_exe=active_exe,
        )

    kind_norm = str(kind or "all").strip().lower()
    kind_map = {
        "all": ("templates", "themes", "palettes", "projects"),
        "template": ("templates",),
        "templates": ("templates",),
        "theme": ("themes",),
        "themes": ("themes",),
        "palette": ("palettes",),
        "palettes": ("palettes",),
        "project": ("projects",),
        "projects": ("projects",),
    }
    if kind_norm not in kind_map:
        raise ValueError(
            f"Unsupported asset kind {kind!r}; expected one of ('all', 'template', 'theme', 'palette', 'project')."
        )
    active_buckets = set(kind_map[kind_norm])
    q_norm = str(query or "").strip().lower()

    merged: Dict[str, List[Dict[str, Any]]] = {
        "templates": [],
        "themes": [],
        "palettes": [],
        "projects": [],
    }
    seen_paths: set[str] = set()

    scan_plan: List[Tuple[Path, str]] = [(d, "user") for d in user_dirs]
    if include_system:
        scan_plan.extend((d, "system") for d in sys_dirs)

    for r_dir, sc in scan_plan:
        found = _walk_origin_asset_root(r_dir, scope=sc, max_depth=(2 if sc == "system" else 3))
        for bk, items in found.items():
            for it in items:
                pk = it["path"].lower()
                if pk in seen_paths:
                    continue
                seen_paths.add(pk)
                merged[bk].append(it)

    total_counts = {bk: len(items) for bk, items in merged.items()}

    filtered: Dict[str, List[Dict[str, Any]]] = {}
    cap = max(0, int(max_items))
    for bk in ("templates", "themes", "palettes", "projects"):
        if bk not in active_buckets:
            filtered[bk] = []
            continue
        items_b = merged[bk]
        if q_norm:
            items_b = [
                it
                for it in items_b
                if q_norm in it["name"].lower() or q_norm in it["rel_path"].lower()
            ]
        filtered[bk] = items_b[:cap] if cap > 0 else []

    primary_uff = str(user_dirs[0]) if user_dirs else None
    return {
        "status": "ok",
        "user_files_dir": primary_uff,
        "user_search_roots": [str(d) for d in user_dirs],
        "system_search_roots": [str(d) for d in sys_dirs] if include_system else [],
        "query": query if q_norm else None,
        "kind": kind_norm,
        "include_system": bool(include_system),
        "counts": total_counts,
        "matched_counts": {
            bk: (
                len([it for it in merged[bk] if (not q_norm or q_norm in it["name"].lower() or q_norm in it["rel_path"].lower())])
                if bk in active_buckets
                else 0
            )
            for bk in ("templates", "themes", "palettes", "projects")
        },
        **filtered,
    }


def resolve_local_origin_asset(
    raw_path: Optional[str | Path],
    *,
    base_dir: Optional[str | Path] = None,
    expected_exts: Optional[Sequence[str]] = None,
    user_files_dir: Optional[str | Path] = None,
    include_system: bool = False,
) -> Optional[Path]:
    """
    Resolve a local Origin template/theme/palette/project path:
      1. Explicit absolute path, `base_dir`-relative path, or CWD-relative path.
      2. If `raw_path` is a non-absolute name/subpath not found locally, search Origin
         `User Files` (and optional system folder when `include_system=True`), failing fast
         with `ERR_ASSET_AMBIGUOUS` when multiple files match the same bare name.
    """
    if raw_path is None:
        return None
    s = str(raw_path).strip()
    if not s:
        return None
    cand = Path(s)
    exts_norm = tuple(str(e).lower() for e in (expected_exts or ()) if str(e).strip())

    # 1. Explicit / relative local filesystem checks first (zero accidental UFF hijacking)
    local_bases: List[Path] = []
    if cand.is_absolute():
        if cand.is_file():
            return cand.resolve()
        if not cand.suffix and exts_norm:
            for ext in exts_norm:
                with_ext = cand.with_name(cand.name + ext)
                if with_ext.is_file():
                    return with_ext.resolve()
        return cand
    if base_dir is not None:
        local_bases.append(Path(base_dir))
    local_bases.append(Path.cwd())

    for b_dir in local_bases:
        direct = b_dir / cand
        if direct.is_file():
            return direct.resolve()
        if not cand.suffix and exts_norm:
            for ext in exts_norm:
                with_ext = direct.with_name(direct.name + ext)
                if with_ext.is_file():
                    return with_ext.resolve()

    # 2. Origin User Files (and optional system folder) lookup for bare names / relative subpaths
    if user_files_dir is not None and str(user_files_dir).strip():
        u_p = Path(str(user_files_dir).strip())
        u_roots = [u_p.resolve()] if u_p.is_dir() else []
        _, s_roots = discover_origin_user_files_dirs()
    else:
        u_roots, s_roots = discover_origin_user_files_dirs()

    roots_to_check = list(u_roots) + (list(s_roots) if include_system else [])
    for r_dir in roots_to_check:
        # Exact relative path under UFF (including standard subfolders Themes/Graph and Palettes)
        for sub_prefix in (Path("."), Path("Themes/Graph"), Path("Palettes")):
            probe = r_dir / sub_prefix / cand
            if probe.is_file():
                return probe.resolve()
            if not cand.suffix and exts_norm:
                for ext in exts_norm:
                    p_ext = probe.with_name(probe.name + ext)
                    if p_ext.is_file():
                        return p_ext.resolve()

    # Bare filename search across discovered UFF assets (strict ambiguity check)
    if len(cand.parts) == 1:
        inv = discover_local_origin_assets(
            include_system=include_system,
            max_items=5000,
            user_files_dir=user_files_dir,
        )
        target_low = cand.name.lower()
        acceptable_names = {target_low}
        if not cand.suffix and exts_norm:
            acceptable_names = {f"{target_low}{ext}" for ext in exts_norm}
        hits: List[Path] = []
        seen_h: set[str] = set()
        for bk in ("templates", "themes", "palettes", "projects"):
            for it in inv.get(bk, ()):
                if exts_norm and it["ext"] not in exts_norm:
                    continue
                if it["name"].lower() in acceptable_names:
                    hp = Path(it["path"])
                    hk = str(hp).lower()
                    if hk not in seen_h:
                        seen_h.add(hk)
                        hits.append(hp)
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            rels = [str(p) for p in hits[:6]]
            raise ValueError(
                f"ERR_ASSET_AMBIGUOUS: Bare name {s!r} matched {len(hits)} files in Origin folders ({rels}); "
                "specify a relative subpath (e.g. 'Themes/Graph/...') or full path."
            )

    # Not found anywhere: return base_dir-anchored candidate path so existing ERR_ASSET_NOT_FOUND callers format cleanly
    return ((Path(base_dir) / cand).resolve() if base_dir is not None else cand.resolve())


@dataclass
class OriginCompatSessionState:
    """Session-scoped OriginPro compatibility, diagnostic, export-receipt, and OC-bridge state."""

    caps: Optional[OriginCapabilities] = None
    warnings: List[str] = field(default_factory=list)
    diagnostics: List[OriginDiagnostic] = field(default_factory=list)
    export_receipts: List[Dict[str, Any]] = field(default_factory=list)
    oc_bridge_state: Dict[Tuple[int, str], bool] = field(default_factory=dict)
    oc_temp_files: List[str] = field(default_factory=list)


_COMPAT_STATE = OriginCompatSessionState()
_LAST_SESSION_COMPAT_SNAPSHOT: Optional[Dict[str, Any]] = None


def snapshot_session_compat_state() -> Dict[str, Any]:
    """Capture a detached, read-only snapshot of active session capabilities, warnings, diagnostics, and receipts."""
    caps_obj = _COMPAT_STATE.caps or build_capabilities(0.0, detected_via="default_unprobed")
    return {
        "capabilities": caps_obj.to_dict(),
        "warnings": list(_COMPAT_STATE.warnings),
        "diagnostics": [d.to_dict() for d in _COMPAT_STATE.diagnostics],
        "export_receipts": [dict(r) for r in _COMPAT_STATE.export_receipts],
    }


def get_last_session_compat_snapshot() -> Optional[Dict[str, Any]]:
    """Return the most recently completed session snapshot preserved prior to `reset_session_compat_state()`."""
    if _LAST_SESSION_COMPAT_SNAPSHOT is None:
        return None
    return {
        "capabilities": dict(_LAST_SESSION_COMPAT_SNAPSHOT["capabilities"]),
        "warnings": list(_LAST_SESSION_COMPAT_SNAPSHOT["warnings"]),
        "diagnostics": [dict(d) for d in _LAST_SESSION_COMPAT_SNAPSHOT["diagnostics"]],
        "export_receipts": [dict(r) for r in _LAST_SESSION_COMPAT_SNAPSHOT["export_receipts"]],
    }


def reset_session_compat_state(*, preserve_live_op: Optional[Any] = None) -> None:
    global _LAST_SESSION_COMPAT_SNAPSHOT
    if (
        _COMPAT_STATE.caps is not None
        or _COMPAT_STATE.warnings
        or _COMPAT_STATE.diagnostics
        or _COMPAT_STATE.export_receipts
    ):
        _LAST_SESSION_COMPAT_SNAPSHOT = snapshot_session_compat_state()
    _COMPAT_STATE.warnings.clear()
    _COMPAT_STATE.diagnostics.clear()
    _COMPAT_STATE.export_receipts.clear()
    if preserve_live_op is not None:
        live_id = id(preserve_live_op)
        kept = {
            k: v
            for k, v in _COMPAT_STATE.oc_bridge_state.items()
            if isinstance(k, tuple) and len(k) >= 1 and k[0] == live_id and v is True
        }
        _COMPAT_STATE.oc_bridge_state.clear()
        _COMPAT_STATE.oc_bridge_state.update(kept)
        return
    _COMPAT_STATE.caps = None
    _COMPAT_STATE.oc_bridge_state.clear()
    for fpath in list(_COMPAT_STATE.oc_temp_files):
        try:
            p = Path(fpath)
            if p.exists():
                p.unlink()
        except OSError:
            pass
    _COMPAT_STATE.oc_temp_files.clear()


def record_compat_warning(msg: str) -> None:
    text = str(msg or "").strip()
    if text and text not in _COMPAT_STATE.warnings:
        _COMPAT_STATE.warnings.append(text)


def get_session_compat_warnings() -> List[str]:
    return list(_COMPAT_STATE.warnings)


def record_session_diagnostic(diag: OriginDiagnostic) -> None:
    key = (diag.code, diag.severity, diag.stage, diag.operation, diag.detail)
    for existing in _COMPAT_STATE.diagnostics:
        if (existing.code, existing.severity, existing.stage, existing.operation, existing.detail) == key:
            return
    _COMPAT_STATE.diagnostics.append(diag)


def get_session_diagnostics() -> List[Dict[str, Any]]:
    return [d.to_dict() for d in _COMPAT_STATE.diagnostics]


def mark_capability_live(cap_key: str, *, state: str = "available", detail: str = "") -> None:
    """Update a capability entry in the active session's matrix with `evidence='live'`."""
    if _COMPAT_STATE.caps is None or cap_key not in CAPABILITY_MATRIX_KEYS:
        return
    st_norm: Literal["available", "unavailable", "unknown"] = (
        state if state in ("available", "unavailable", "unknown") else "available"  # type: ignore[assignment]
    )
    prev_detail = str((_COMPAT_STATE.caps.matrix.get(cap_key) or {}).get("detail") or "")
    eff_detail = str(detail or "").strip() or prev_detail
    _COMPAT_STATE.caps.matrix[cap_key] = CapabilityProbe(
        state=st_norm,
        evidence="live",
        detail=eff_detail,
    ).to_dict()


def clear_session_export_receipts() -> None:
    _COMPAT_STATE.export_receipts.clear()


def record_export_receipt(receipt: Dict[str, Any]) -> None:
    _COMPAT_STATE.export_receipts.append(dict(receipt))


def get_session_export_receipts() -> List[Dict[str, Any]]:
    return [dict(r) for r in _COMPAT_STATE.export_receipts]


def get_session_capabilities() -> OriginCapabilities:
    if _COMPAT_STATE.caps is not None:
        return _COMPAT_STATE.caps
    return build_capabilities(0.0, detected_via="default_unprobed")


def detect_live_session_capabilities(op: Any, *, use_cache: bool = True) -> OriginCapabilities:
    """Probe the running Origin COM session (`@V`, `make_DataRange`), consult cached live profile, and cache `OriginCapabilities`."""
    vf = 0.0
    via = "default"
    try:
        if hasattr(op, "po") and hasattr(op.po, "LT_evaluate"):
            v_eval = float(op.po.LT_evaluate("@V"))
            vf = parse_origin_version(v_eval)
            if vf > 0.0:
                via = "live_lt_evaluate:@V"
    except Exception:
        pass

    if vf <= 0.0:
        try:
            if hasattr(op, "lt_float"):
                v_eval = float(op.lt_float("@V"))
                vf = parse_origin_version(v_eval)
                if vf > 0.0:
                    via = "live_lt_float:@V"
        except Exception:
            pass

    if vf <= 0.0 and os.environ.get("SCIORIGIN_ORIGIN_VERSION"):
        vf = parse_origin_version(os.environ.get("SCIORIGIN_ORIGIN_VERSION"))
        if vf > 0.0:
            via = "env:SCIORIGIN_ORIGIN_VERSION"

    reg_info = detect_installed_origins() if vf <= 0.0 else None
    if vf <= 0.0 and reg_info:
        vf = float(reg_info["capabilities"]["version_float"])
        via = f"registry:{reg_info['capabilities']['detected_via']}"

    op_ver = _pkg_version_safe("originpro")
    ox_ver = _pkg_version_safe("OriginExt")
    com_exe_val = (
        str(reg_info.get("active_com_server") or "")
        if reg_info
        else _read_active_com_server_exe()
    )
    ui_lang_val = str((reg_info or {}).get("capabilities", {}).get("ui_language") or "")
    edition_val = str((reg_info or {}).get("capabilities", {}).get("edition") or "")
    if not edition_val and com_exe_val:
        edition_val = _infer_origin_edition(Path(com_exe_val).parent, (), com_exe_val)

    cached_profile: Optional[Dict[str, Any]] = None
    if use_cache:
        cached_profile = load_cached_live_profile(
            com_exe=com_exe_val,
            version_float=vf,
            originpro_version=op_ver,
        )
        if cached_profile is None and com_exe_val:
            cached_profile = load_cached_live_profile(
                com_exe="",
                version_float=vf,
                originpro_version=op_ver,
            )

    needs_shield_val = True
    v_status_override: Optional[str] = None
    if cached_profile is not None:
        needs_shield_val = bool(cached_profile.get("needs_com_text_shield", True))
        if str(cached_profile.get("verification_status") or "") == "live_verified":
            v_status_override = "live_verified"
        if not edition_val and cached_profile.get("edition"):
            edition_val = str(cached_profile["edition"])
        if not ui_lang_val and cached_profile.get("ui_language"):
            ui_lang_val = str(cached_profile["ui_language"])

    has_dr = bool(hasattr(op, "make_DataRange"))
    is_live = via.startswith("live_")
    caps = build_capabilities(
        vf,
        has_theme_api=True,
        has_make_datarange=has_dr,
        originpro_version=op_ver,
        originext_version=ox_ver,
        com_exe=com_exe_val,
        ui_language=ui_lang_val,
        edition=edition_val,
        needs_com_text_shield=needs_shield_val,
        detected_via=via,
        verification_status=v_status_override,
        live_session=is_live,
    )
    if cached_profile is not None:
        _apply_cached_profile_to_matrix(caps.matrix, cached_profile)
    _COMPAT_STATE.caps = caps
    if is_live:
        mark_capability_live(
            "native_python",
            state="available",
            detail=f"Live Origin COM session responded to @V={vf} ({caps.release_name}).",
        )
    return caps


# Origin standard 1-based 24-color indexed LabTalk palette (`color(1)`..`color(24)`)
ORIGIN_INDEXED_COLORS_24: Dict[int, str] = {
    1: "#000000",   # Black
    2: "#FF0000",   # Red
    3: "#00FF00",   # Green
    4: "#0000FF",   # Blue
    5: "#00FFFF",   # Cyan
    6: "#FF00FF",   # Magenta
    7: "#FFFF00",   # Yellow
    8: "#808000",   # Dark Yellow
    9: "#000080",   # Navy
    10: "#800080",  # Purple
    11: "#800000",  # Wine
    12: "#008000",  # Olive
    13: "#008080",  # Dark Cyan
    14: "#0000A0",  # Royal
    15: "#FF8000",  # Orange
    16: "#8000FF",  # Violet
    17: "#FF0080",  # Pink
    18: "#FFFFFF",  # White
    19: "#C0C0C0",  # LT Gray
    20: "#808080",  # Gray
    21: "#FFFF80",  # LT Yellow
    22: "#80FFFF",  # LT Cyan
    23: "#FF80FF",  # LT Magenta
    24: "#404040",  # Dark Gray
}


def decode_origin_color_hex(
    val: Any,
    *,
    zero_hex: str = "#000000",
    nonpos_default: Optional[str] = None,
    decode_indexed: bool = True,
) -> Optional[str]:
    """
    Decode an Origin LabTalk ocolor (`1..24` indexed palette or `0x01BBGGRR` custom RGB)
    or raw `COLORREF` integer into uppercase `#RRGGBB`. Negative codes (`-1` None, `-4` Auto
    border, `-9` Auto) return `nonpos_default` (`None` by default).
    """
    if isinstance(val, bool) or val is None:
        return nonpos_default
    try:
        fv = float(val)
        if not math.isfinite(fv):
            return nonpos_default
        iv = int(round(fv))
    except (TypeError, ValueError):
        return nonpos_default
    if iv < 0:
        return nonpos_default
    if iv == 0:
        return nonpos_default if nonpos_default is not None else zero_hex
    if decode_indexed and (iv & 0xFF000000) == 0 and 1 <= iv <= 24:
        return ORIGIN_INDEXED_COLORS_24[iv]
    rgb = iv & 0xFFFFFF
    r = rgb & 0xFF
    g = (rgb >> 8) & 0xFF
    b = (rgb >> 16) & 0xFF
    if r == 0 and g == 0 and b == 0:
        return zero_hex
    return f"#{r:02X}{g:02X}{b:02X}"


def set_lt_str_safe(op: Any, var_name: str, value: str, *, quiet: bool = False) -> bool:
    """Bind a LabTalk string variable safely via `set_lt_str` or `po.LT_set_str` without raw string interpolation."""
    if hasattr(op, "set_lt_str"):
        op.set_lt_str(var_name, value)
        return True
    if hasattr(op, "po") and hasattr(op.po, "LT_set_str"):
        op.po.LT_set_str(var_name, value)
        return True
    if quiet:
        return False
    raise RuntimeError("Origin session object lacks set_lt_str / po.LT_set_str")


def get_lt_str_safe(op: Any, var_name: str) -> str:
    """Read a LabTalk string variable safely via `get_lt_str` or `po.LT_get_str`."""
    if hasattr(op, "get_lt_str"):
        return str(op.get_lt_str(var_name) or "")
    if hasattr(op, "po") and hasattr(op.po, "LT_get_str"):
        return str(op.po.LT_get_str(var_name) or "")
    return ""


def _normalize_export_dir_cmp(raw: str) -> str:
    s = str(raw or "").strip().replace("/", "\\").rstrip("\\")
    return s.lower() if os.name == "nt" else s


@contextmanager
def bound_origin_export_dir(op: Any, output_dir: Union[str, Path]):
    """
    Strictly bind `output_dir` into LabTalk string variable `__so_exp_dir$` and verify readback.
    Never falls back to raw string interpolation into `expGraph` (which lets LabTalk eat Windows
    backslashes and drop mangled files into Origin's User Files Folder).
    """
    resolved = Path(output_dir).resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    resolved_str = str(resolved)
    try:
        bound = set_lt_str_safe(op, "__so_exp_dir$", resolved_str, quiet=False)
    except Exception as exc:
        raise RuntimeError(
            f"ERR_EXPORT_DIR_BIND_FAILED: Failed to bind LabTalk export directory '__so_exp_dir$' to '{resolved_str}': {exc}"
        ) from exc
    if not bound:
        raise RuntimeError(
            f"ERR_EXPORT_DIR_BIND_FAILED: LabTalk string binding returned False for '{resolved_str}'."
        )
    if hasattr(op, "get_lt_str") or (hasattr(op, "po") and hasattr(op.po, "LT_get_str")):
        actual = get_lt_str_safe(op, "__so_exp_dir$")
        if _normalize_export_dir_cmp(actual) != _normalize_export_dir_cmp(resolved_str):
            raise RuntimeError(
                f"ERR_EXPORT_DIR_BIND_FAILED: Readback mismatch for '__so_exp_dir$': "
                f"expected '{resolved_str}', got '{actual}'."
            )
    try:
        yield "%(__so_exp_dir$)"
    finally:
        try:
            if hasattr(op, "lt_exec"):
                op.lt_exec("del -vs __so_exp_dir$;")
        except Exception:
            pass


def lt_float_safe(op: Any, expr: str, default: float = float("nan")) -> float:
    """Evaluate a numeric LabTalk expression safely via `lt_float` or `po.LT_evaluate`."""
    try:
        val = float("nan")
        if hasattr(op, "lt_float"):
            val = float(op.lt_float(expr))
        elif hasattr(op, "po") and hasattr(op.po, "LT_evaluate"):
            val = float(op.po.LT_evaluate(expr))
        if math.isfinite(val):
            return val
    except Exception:
        pass
    return float(default)


_set_lt_str_safe = set_lt_str_safe
_get_lt_str_safe = get_lt_str_safe
_lt_float_safe = lt_float_safe


def safe_new_graph(
    op: Any,
    lname: Optional[str] = None,
    template: Optional[str] = None,
    caps: Optional[OriginCapabilities] = None,
) -> Any:
    """Create a GraphPage safely across Origin versions using template fallback chains."""
    if not template:
        try:
            return op.new_graph(lname=lname) if lname is not None else op.new_graph()
        except TypeError:
            gp = op.new_graph()
            if lname is not None:
                try:
                    gp.lname = str(lname)
                except Exception:
                    pass
            return gp

    c = caps if caps is not None else get_session_capabilities()
    candidates = get_template_candidates(template, c)
    last_exc: Optional[Exception] = None
    for cand in candidates:
        try:
            if cand == "ORIGIN":
                gp = op.new_graph(lname=lname) if lname is not None else op.new_graph()
            else:
                gp = op.new_graph(lname=lname, template=cand) if lname is not None else op.new_graph(template=cand)
            if gp is not None and len(gp) >= 1:
                if cand != template:
                    record_compat_warning(
                        f"Template '{template}' unavailable on {c.release_name}; fell back to '{cand}'."
                    )
                return gp
        except Exception as exc:
            last_exc = exc

    gp_fb = op.new_graph(lname=lname) if lname is not None else op.new_graph()
    if gp_fb is not None:
        record_compat_warning(
            f"Template '{template}' failed ({last_exc}); used blank default GraphPage."
        )
        return gp_fb
    raise RuntimeError(f"Failed to create graph page for template {template!r}: {last_exc}")


def safe_set_page_inches(gp: Any, width_in: float, height_in: float) -> None:
    """Set GraphPage physical dimensions in inches (`Units=0`) with LabTalk `page.unit=0` fallback."""
    w_f, h_f = float(width_in), float(height_in)
    try:
        gp.obj.Units = 0
        gp.obj.Width = w_f
        gp.obj.Height = h_f
        return
    except (AttributeError, TypeError, RuntimeError):
        pass
    try:
        gp.lt_exec(f"page.unit=0; page.width={w_f}; page.height={h_f};")
    except Exception as exc:
        record_compat_warning(f"Page inch sizing fallback warning for '{getattr(gp, 'name', gp)}': {exc}")


def _resolve_owned_expgraph_file(last_exp: str, tmp_file: Path, tmp_stem: str) -> Optional[Path]:
    """Accept only a non-empty export file owned by this call (`tmp_file` or matching `tmp_stem` in the same dir)."""
    expected_dir = tmp_file.parent.resolve()
    stem_lo = tmp_stem.lower()
    if last_exp:
        try:
            cand = Path(last_exp).resolve()
            if (
                cand.parent == expected_dir
                and cand.suffix.lower() == tmp_file.suffix.lower()
                and (cand.stem.lower() == stem_lo or cand.stem.lower().startswith(f"{stem_lo}_"))
                and cand.exists()
                and cand.stat().st_size > 0
            ):
                return cand
        except OSError:
            pass
    if tmp_file.exists() and tmp_file.stat().st_size > 0:
        return tmp_file.resolve()
    return None


def _graph_page_width_in_safe(gp: Any, fallback_in: float = 8.0) -> float:
    try:
        gobj = getattr(gp, "obj", None)
        u_raw = int(getattr(gobj, "Units", 0) or 0)
        w_raw = float(getattr(gobj, "Width", fallback_in) or fallback_in)
        if w_raw > 0:
            if u_raw == 2:
                return w_raw / 2.54
            if u_raw == 3:
                return w_raw / 25.4
            if u_raw == 5:
                return w_raw / 72.0
            return w_raw
    except Exception:
        pass
    return float(fallback_in)


def _resize_raster_to_exact_width_px(
    image_path: Path,
    target_width_px: int,
    *,
    expected_dpi: int,
    tif_compression: str = "lzw",
) -> List[int]:
    from PIL import Image

    tgt_w = max(1, int(target_width_px))
    raw_b = image_path.read_bytes()
    with Image.open(io.BytesIO(raw_b)) as im_in:
        orig_fmt = str(im_in.format or "").upper()
        rgb = im_in.convert("RGB")
        cw, ch = rgb.size
        if cw == tgt_w:
            return [cw, ch]
        tgt_h = max(1, int(round(float(ch) * (float(tgt_w) / max(float(cw), 1.0)))))
        resized = rgb.resize((tgt_w, tgt_h), resample=Image.Resampling.LANCZOS)
    is_tif = image_path.suffix.lower() in (".tif", ".tiff") or orig_fmt == "TIFF"
    save_kw: Dict[str, Any] = {
        "format": "TIFF" if is_tif else "PNG",
        "dpi": (int(expected_dpi), int(expected_dpi)),
    }
    if is_tif:
        comp_low = str(tif_compression or "lzw").strip().lower()
        if comp_low == "lzw":
            save_kw["compression"] = "tiff_lzw"
        elif comp_low == "packbits":
            save_kw["compression"] = "packbits"
    tmp_rs = image_path.parent / f"_sciorigin_rsz_{os.getpid()}_{uuid.uuid4().hex[:8]}{image_path.suffix}"
    try:
        resized.save(tmp_rs, **save_kw)
        os.replace(tmp_rs, image_path)
    finally:
        if tmp_rs.exists():
            try:
                tmp_rs.unlink()
            except OSError:
                pass
    return [tgt_w, tgt_h]


def _export_via_save_fig_and_pillow(
    gp: Any,
    tif_path: Optional[Path],
    png_path: Optional[Path],
    tif_dpi: int,
    tif_compression: str = "lzw",
    *,
    target_width_px: Optional[int] = None,
) -> None:
    """Universal legacy/OpenGL WGL fallback: render PNG via `gp.save_fig` and atomically write RGB TIFF/PNG."""
    from PIL import Image

    anchor_p = tif_path if tif_path is not None else png_path
    if anchor_p is None:
        return
    uid = f"{os.getpid()}_{uuid.uuid4().hex[:8]}"
    tmp_stem = f"__compat_tmp_{anchor_p.stem}_{uid}"
    tmp_png = anchor_p.parent / f"{tmp_stem}.png"
    tmp_out_tif = tif_path.parent / f".{tif_path.stem}.{uid}.sf_tmp.tif" if tif_path is not None else None
    tmp_out_png = png_path.parent / f".{png_path.stem}.{uid}.sf_tmp.png" if png_path is not None else None
    src_png: Optional[Path] = None
    try:
        pw_in = _graph_page_width_in_safe(gp, fallback_in=8.0)
        req_target_px = (
            max(1, int(target_width_px))
            if (target_width_px is not None and int(target_width_px) > 0)
            else None
        )
        wgl_render_px = (
            max(64, req_target_px)
            if req_target_px is not None
            else max(1200, int(round(float(tif_dpi) * pw_in)))
        )
        res_p = gp.save_fig(str(tmp_png), width=wgl_render_px)
        src_png = _resolve_owned_expgraph_file(str(res_p or ""), tmp_png, tmp_stem)
        if src_png is None:
            raise RuntimeError(f"Legacy gp.save_fig fallback failed to create non-empty PNG at {tmp_png}")

        comp_map = {"lzw": "tiff_lzw", "packbits": "packbits", "none": None, "uncompressed": None}
        pil_comp = comp_map.get(str(tif_compression or "lzw").strip().lower(), "tiff_lzw")
        with Image.open(io.BytesIO(src_png.read_bytes())) as im:
            im_rgb = im.convert("RGB")
            if req_target_px is not None and im_rgb.width != req_target_px:
                tw = req_target_px
                th = max(1, int(round(float(im_rgb.height) * (float(tw) / max(float(im_rgb.width), 1.0)))))
                im_rgb = im_rgb.resize((tw, th), resample=Image.Resampling.LANCZOS)
            if tif_path is not None and tmp_out_tif is not None:
                save_kw: Dict[str, Any] = {"format": "TIFF", "dpi": (int(tif_dpi), int(tif_dpi))}
                if pil_comp is not None:
                    save_kw["compression"] = pil_comp
                im_rgb.save(tmp_out_tif, **save_kw)
                os.replace(tmp_out_tif, tif_path)
            if png_path is not None and tmp_out_png is not None:
                im_rgb.save(tmp_out_png, format="PNG", dpi=(int(tif_dpi), int(tif_dpi)))
                os.replace(tmp_out_png, png_path)
    finally:
        for stale_p in (tmp_png, src_png, tmp_out_tif, tmp_out_png):
            if stale_p is not None and stale_p.exists():
                try:
                    stale_p.unlink()
                except OSError:
                    pass


def ensure_rgb_lzw_tiff(
    tif_path: str | Path,
    *,
    expected_dpi: Optional[int] = None,
    compression: str = "lzw",
) -> Dict[str, Any]:
    """
    Guarantee a publication-grade 24-bit `RGB` TIFF (converting Origin LayoutPage paletted
    `mode='P'` or alpha `RGBA` outputs losslessly onto a white background while preserving DPI).
    """
    import io
    from PIL import Image

    tp = Path(tif_path).resolve()
    if not tp.exists() or tp.stat().st_size == 0:
        raise FileNotFoundError(f"ERR_COMPOSE_EXPORT: Exported TIFF not found or empty: {tp}")

    comp_norm = str(compression or "lzw").strip().lower()
    if comp_norm in ("none", "uncompressed", "raw"):
        pil_comp = "raw"
    elif comp_norm in ("packbits", "tiff_packbits"):
        pil_comp = "packbits"
    else:
        pil_comp = "tiff_lzw"

    rgb_im = None
    # Read via BytesIO so Pillow/libtiff never holds an OS file handle on `tp` on Windows
    with Image.open(io.BytesIO(tp.read_bytes())) as im:
        orig_mode = str(im.mode)
        w_px, h_px = im.size
        raw_dpi = im.info.get("dpi")
        if isinstance(raw_dpi, (tuple, list)) and len(raw_dpi) >= 2:
            dpi_pair = (float(raw_dpi[0]), float(raw_dpi[1]))
        elif isinstance(raw_dpi, (int, float)) and float(raw_dpi) > 0:
            dpi_pair = (float(raw_dpi), float(raw_dpi))
        elif expected_dpi and int(expected_dpi) > 0:
            dpi_pair = (float(expected_dpi), float(expected_dpi))
        else:
            dpi_pair = (300.0, 300.0)
        orig_comp = str(im.info.get("compression") or "").lower()
        comp_mismatch = (
            (pil_comp == "tiff_lzw" and orig_comp not in ("tiff_lzw", "lzw"))
            or (pil_comp == "packbits" and orig_comp not in ("packbits", "tiff_packbits"))
            or (pil_comp == "raw" and orig_comp not in ("raw", "none", ""))
        )
        needs_resave = (orig_mode != "RGB") or comp_mismatch
        if needs_resave:
            if orig_mode in ("RGBA", "LA") or (orig_mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                rgb_im = bg
            else:
                rgb_im = im.convert("RGB")
            rgb_im.load()

    if needs_resave and rgb_im is not None:
        import uuid

        buf = io.BytesIO()
        rgb_im.save(buf, format="TIFF", compression=pil_comp, dpi=dpi_pair)
        tmp_out = tp.with_name(f".{tp.stem}.{os.getpid()}.{uuid.uuid4().hex[:8]}.rgb_tmp{tp.suffix}")
        try:
            tmp_out.write_bytes(buf.getvalue())
            os.replace(tmp_out, tp)
        finally:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass

    with Image.open(io.BytesIO(tp.read_bytes())) as im_v:
        fin_mode = str(im_v.mode)
        fin_comp = str(im_v.info.get("compression") or "")
        fin_dpi = im_v.info.get("dpi")
        dpi_out = (
            [round(float(fin_dpi[0]), 2), round(float(fin_dpi[1]), 2)]
            if isinstance(fin_dpi, (tuple, list)) and len(fin_dpi) >= 2
            else [round(dpi_pair[0], 2), round(dpi_pair[1], 2)]
        )
    return {
        "converted": bool(needs_resave),
        "original_mode": orig_mode,
        "final_mode": fin_mode,
        "size_px": [int(w_px), int(h_px)],
        "dpi": dpi_out,
        "compression": fin_comp or pil_comp,
    }


def _build_expgraph_margin_cascade(
    margin_mode: Optional[int],
    caps: OriginCapabilities,
    *,
    warn_unsupported_tight_in_page: bool = False,
) -> List[int]:
    """Build ordered `tr.Margin` fallback sequence (`0=Border, 1=Tight, 2=Page, 3=Tight-in-Page`)."""
    margins: List[int] = []
    if margin_mode is not None:
        m0 = int(margin_mode)
        if not caps.supports_tight_in_page_margin and m0 == 3:
            margins.extend([1, 2, 0])
            if warn_unsupported_tight_in_page:
                record_compat_warning(
                    f"{caps.release_name} does not support Tight-in-Page (tr.Margin:=3); using Tight (tr.Margin:=1) first."
                )
        else:
            margins.append(m0)
    for mc in caps.expgraph_margin_cascade:
        if int(mc) not in margins:
            margins.append(int(mc))
    return margins


def has_3d_opengl_layer(op: Any, gp: Any) -> bool:
    """
    Detect whether `gp` contains any 3D OpenGL `GLayer` (`layer.is3D == 1`) while restoring the
    originally active layer index. Used to bypass 2D overlay injection and route headless COM export
    through visible WGL framebuffer `save_fig`.
    """
    if op is None or gp is None:
        return False
    gname = str(getattr(gp, "name", "") or "").strip()
    if not gname:
        return False
    n_layers = 0
    try:
        if hasattr(gp, "obj") and hasattr(gp.obj, "Layers"):
            n_layers = int(gp.obj.Layers.Count)
        elif hasattr(gp, "__len__"):
            n_layers = len(gp)
    except Exception:
        n_layers = 0
    if n_layers <= 0:
        return False
    prev_act = lt_float_safe(op, "page.active")
    found_3d = False
    try:
        for idx_1 in range(1, n_layers + 1):
            op.lt_exec(f'win -a "{gname}"; page.active = {idx_1};')
            v3 = lt_float_safe(op, "layer.is3D")
            if v3 is not None and math.isfinite(v3) and int(round(v3)) == 1:
                found_3d = True
                break
    except Exception:
        found_3d = False
    finally:
        if prev_act is not None and math.isfinite(prev_act) and int(round(prev_act)) >= 1:
            try:
                op.lt_exec(f'win -a "{gname}"; page.active = {int(round(prev_act))};')
            except Exception:
                pass
    return found_3d


def trim_raster_uniform_pad(
    image_path: str | Path,
    pad_px: int,
    *,
    expected_dpi: int = 300,
    tif_compression: str = "lzw",
    bg_threshold: int = 252,
) -> Dict[str, Any]:
    """
    Losslessly trim excess uniform outer white margins (`RGB >= bg_threshold`) from a `.tif` or `.png`,
    leaving an exact `pad_px` uniform border while preserving 24-bit RGB, DPI metadata, and LZW
    compression (zero `numpy` dependency, lock-safe memory read + atomic `os.replace`).

    Returns exact affine crop telemetry `{trimmed, pre_trim_size_px, post_trim_size_px, trim_crop_box_px, trim_pad_px}`
    for downstream `validator.audit_rendered_deliverables` page-% -> pixel projections.
    """
    from PIL import Image

    p = Path(image_path).resolve()
    pad_i = max(0, int(pad_px))
    thr_i = max(1, min(255, int(bg_threshold)))
    raw_bytes = p.read_bytes()
    with Image.open(io.BytesIO(raw_bytes)) as im_in:
        orig_fmt = str(im_in.format or "").upper()
        rgb = im_in.convert("RGB")
        w, h = rgb.size
        corners = [
            rgb.getpixel((0, 0)),
            rgb.getpixel((max(0, w - 1), 0)),
            rgb.getpixel((0, max(0, h - 1))),
            rgb.getpixel((max(0, w - 1), max(0, h - 1))),
        ]
        if all(min(px) < thr_i for px in corners):
            return {
                "trimmed": False,
                "trim_skip_reason": "non_white_canvas_background",
                "pre_trim_size_px": [w, h],
                "post_trim_size_px": [w, h],
                "trim_crop_box_px": [0, 0, w, h],
                "trim_pad_px": pad_i,
            }
        lut = [255 if v < thr_i else 0 for v in range(256)]
        fg_bbox = rgb.point(lut * 3).convert("L").getbbox()
        if fg_bbox is None:
            return {
                "trimmed": False,
                "trim_skip_reason": "uniform_white_canvas",
                "pre_trim_size_px": [w, h],
                "post_trim_size_px": [w, h],
                "trim_crop_box_px": [0, 0, w, h],
                "trim_pad_px": pad_i,
            }
        bx0, by0, bx1, by1 = fg_bbox
        x0 = max(0, int(bx0) - pad_i)
        y0 = max(0, int(by0) - pad_i)
        x1 = min(w, int(bx1) + pad_i)
        y1 = min(h, int(by1) + pad_i)
        if (x0, y0, x1, y1) == (0, 0, w, h):
            return {
                "trimmed": False,
                "trim_skip_reason": "already_within_pad",
                "pre_trim_size_px": [w, h],
                "post_trim_size_px": [w, h],
                "trim_crop_box_px": [0, 0, w, h],
                "trim_pad_px": pad_i,
            }
        cropped = rgb.crop((x0, y0, x1, y1))
        nw, nh = cropped.size
        ext_low = p.suffix.lower()
        is_tif = ext_low in (".tif", ".tiff") or orig_fmt == "TIFF"
        save_kw: Dict[str, Any] = {
            "format": "TIFF" if is_tif else "PNG",
            "dpi": (int(expected_dpi), int(expected_dpi)),
        }
        if is_tif:
            comp_low = str(tif_compression or "lzw").strip().lower()
            if comp_low == "lzw":
                save_kw["compression"] = "tiff_lzw"
            elif comp_low == "packbits":
                save_kw["compression"] = "packbits"
        tmp_out = p.parent / f"_sciorigin_trim_{os.getpid()}_{uuid.uuid4().hex[:8]}{p.suffix}"
        try:
            cropped.save(tmp_out, **save_kw)
            os.replace(tmp_out, p)
        finally:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass
        return {
            "trimmed": True,
            "pre_trim_size_px": [w, h],
            "post_trim_size_px": [nw, nh],
            "trim_crop_box_px": [x0, y0, x1, y1],
            "trim_pad_px": pad_i,
        }


def _trim_and_fit_raster_exact_pad(
    image_path: str | Path,
    pad_px: int,
    *,
    target_width_px: Optional[int] = None,
    expected_dpi: int = 300,
    tif_compression: str = "lzw",
    bg_threshold: int = 252,
) -> Dict[str, Any]:
    """
    Trim outer white margins from `image_path` while guaranteeing BOTH an exact `pad_px` uniform
    white border on all 4 sides AND (when `target_width_px` is explicitly requested) exact total
    output width `target_width_px` (`inner_w = target_width_px - 2 * pad`).
    """
    from PIL import Image

    p = Path(image_path).resolve()
    if target_width_px is None:
        return trim_raster_uniform_pad(
            p,
            pad_px,
            expected_dpi=expected_dpi,
            tif_compression=tif_compression,
            bg_threshold=bg_threshold,
        )

    tgt_w = int(target_width_px)
    pad_i = max(0, int(pad_px))
    if tgt_w <= 2 * pad_i:
        raise ValueError(
            f"ERR_EXPORT_TRIM_PAD_TOO_LARGE: trim_pad_px={pad_i} requires target_width_px > {2 * pad_i}, got {tgt_w}."
        )
    thr_i = max(1, min(255, int(bg_threshold)))
    raw_bytes = p.read_bytes()
    with Image.open(io.BytesIO(raw_bytes)) as im_in:
        orig_fmt = str(im_in.format or "").upper()
        rgb = im_in.convert("RGB")
        w, h = rgb.size
        corners = [
            rgb.getpixel((0, 0)),
            rgb.getpixel((max(0, w - 1), 0)),
            rgb.getpixel((0, max(0, h - 1))),
            rgb.getpixel((max(0, w - 1), max(0, h - 1))),
        ]
        non_white_bg = all(min(px) < thr_i for px in corners)
        lut = [255 if v < thr_i else 0 for v in range(256)]
        fg_bbox = None if non_white_bg else rgb.point(lut * 3).convert("L").getbbox()
        if non_white_bg or fg_bbox is None:
            final_sz = _resize_raster_to_exact_width_px(
                p,
                tgt_w,
                expected_dpi=expected_dpi,
                tif_compression=tif_compression,
            )
            return {
                "trimmed": False,
                "trim_skip_reason": "non_white_canvas_background" if non_white_bg else "uniform_white_canvas",
                "pre_trim_size_px": [w, h],
                "post_trim_size_px": final_sz,
                "trim_crop_box_px": [0, 0, w, h],
                "trim_pad_px": pad_i,
            }

        bx0, by0, bx1, by1 = fg_bbox
        fg_crop = rgb.crop((bx0, by0, bx1, by1))
        fg_w, fg_h = fg_crop.size
        eff_pad = pad_i
        inner_w = tgt_w - 2 * eff_pad
        inner_h = max(1, int(round(float(fg_h) * (float(inner_w) / max(float(fg_w), 1.0)))))
        fg_resized = (
            fg_crop.resize((inner_w, inner_h), resample=Image.Resampling.LANCZOS)
            if (fg_w, fg_h) != (inner_w, inner_h)
            else fg_crop
        )
        inner_bb = fg_resized.point(lut * 3).convert("L").getbbox()
        if inner_bb is not None and inner_bb != (0, 0, inner_w, inner_h):
            def _clamp_px(px_rgb: Tuple[int, int, int]) -> Tuple[int, int, int]:
                c_cap = thr_i - 1
                return (min(px_rgb[0], c_cap), min(px_rgb[1], c_cap), min(px_rgb[2], c_cap))

            if inner_bb[0] > 0:
                ye = min(range(inner_h), key=lambda yy: min(fg_resized.getpixel((0, yy))))
                fg_resized.putpixel((0, ye), _clamp_px(fg_resized.getpixel((0, ye))))
            if inner_bb[2] < inner_w:
                ye = min(range(inner_h), key=lambda yy: min(fg_resized.getpixel((inner_w - 1, yy))))
                fg_resized.putpixel((inner_w - 1, ye), _clamp_px(fg_resized.getpixel((inner_w - 1, ye))))
            if inner_bb[1] > 0:
                xe = min(range(inner_w), key=lambda xx: min(fg_resized.getpixel((xx, 0))))
                fg_resized.putpixel((xe, 0), _clamp_px(fg_resized.getpixel((xe, 0))))
            if inner_bb[3] < inner_h:
                xe = min(range(inner_w), key=lambda xx: min(fg_resized.getpixel((xx, inner_h - 1))))
                fg_resized.putpixel((xe, inner_h - 1), _clamp_px(fg_resized.getpixel((xx_last := xe, inner_h - 1))))
                _ = xx_last

        out_w = inner_w + 2 * eff_pad
        out_h = inner_h + 2 * eff_pad
        out_im = Image.new("RGB", (out_w, out_h), (255, 255, 255))
        out_im.paste(fg_resized, (eff_pad, eff_pad))

    is_tif = p.suffix.lower() in (".tif", ".tiff") or orig_fmt == "TIFF"
    save_kw: Dict[str, Any] = {
        "format": "TIFF" if is_tif else "PNG",
        "dpi": (int(expected_dpi), int(expected_dpi)),
    }
    if is_tif:
        comp_low = str(tif_compression or "lzw").strip().lower()
        if comp_low == "lzw":
            save_kw["compression"] = "tiff_lzw"
        elif comp_low == "packbits":
            save_kw["compression"] = "packbits"
    tmp_out = p.parent / f"_sciorigin_trimfit_{os.getpid()}_{uuid.uuid4().hex[:8]}{p.suffix}"
    try:
        out_im.save(tmp_out, **save_kw)
        os.replace(tmp_out, p)
    finally:
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass
    return {
        "trimmed": True,
        "pre_trim_size_px": [w, h],
        "post_trim_size_px": [out_w, out_h],
        "trim_crop_box_px": [
            max(0, int(bx0) - eff_pad),
            max(0, int(by0) - eff_pad),
            min(w, int(bx1) + eff_pad),
            min(h, int(by1) + eff_pad),
        ],
        "trim_pad_px": eff_pad,
    }


def _apply_dataplot_label_twopass_oc(
    op: Any,
    graph_name: str,
    layer_idx_0based: int,
    plot_idx_0based: int,
    *,
    enable: bool = True,
    form: int = 1,
    format_string: str = "",
    font_face_dword: int = 0,
    size_pt: float = 19.0,
    bold: int = 1,
    color_int: int = 16843009,
    pos_scatter: Optional[int] = None,
    eff_pos_col: Optional[int] = None,
    y_offset: Optional[int] = None,
    x_offset: Optional[int] = None,
    angle_deg: Optional[int] = None,
    custom_col_name: Optional[str] = None,
) -> bool:
    if op is None or not graph_name or not ensure_origin_c_bridge(op):
        return False
    safe_gn = str(graph_name).replace('"', "").strip()
    if not safe_gn:
        return False
    lay0 = max(0, int(layer_idx_0based))
    plt0 = max(0, int(plot_idx_0based))
    tmp_num_vars = (
        "__so_dl_en",
        "__so_dl_form",
        "__so_dl_face",
        "__so_dl_sz",
        "__so_dl_bold",
        "__so_dl_col",
        "__so_dl_has_ps",
        "__so_dl_ps",
        "__so_dl_has_pc",
        "__so_dl_pc",
        "__so_dl_has_yo",
        "__so_dl_yo",
        "__so_dl_has_xo",
        "__so_dl_xo",
        "__so_dl_has_ang",
        "__so_dl_ang",
    )
    try:
        op.lt_exec(
            f"__so_dl_en={1 if enable else 0}; "
            f"__so_dl_form={int(form)}; "
            f"__so_dl_face={int(font_face_dword)}; "
            f"__so_dl_sz={float(size_pt):.4f}; "
            f"__so_dl_bold={int(bold)}; "
            f"__so_dl_col={int(color_int)}; "
            f"__so_dl_has_ps={1 if pos_scatter is not None else 0}; "
            f"__so_dl_ps={int(pos_scatter) if pos_scatter is not None else 0}; "
            f"__so_dl_has_pc={1 if eff_pos_col is not None else 0}; "
            f"__so_dl_pc={int(eff_pos_col) if eff_pos_col is not None else 0}; "
            f"__so_dl_has_yo={1 if y_offset is not None else 0}; "
            f"__so_dl_yo={int(y_offset) if y_offset is not None else 0}; "
            f"__so_dl_has_xo={1 if x_offset is not None else 0}; "
            f"__so_dl_xo={int(x_offset) if x_offset is not None else 0}; "
            f"__so_dl_has_ang={1 if angle_deg is not None else 0}; "
            f"__so_dl_ang={int(angle_deg) if angle_deg is not None else 0};"
        )
        set_lt_str_safe(op, "__so_dl_fmt$", str(format_string or ""))
        set_lt_str_safe(op, "__so_dl_coln$", str(custom_col_name or ""))
        rc = lt_float_safe(op, f'sciorigin_set_dataplot_label("{safe_gn}", {lay0}, {plt0})')
        return bool(math.isfinite(rc) and int(round(rc)) == 1)
    except Exception:
        return False
    finally:
        try:
            op.lt_exec("del -vs __so_dl_fmt$ __so_dl_coln$ " + " ".join(tmp_num_vars) + ";")
        except Exception:
            pass


def query_dataplot_label_state(
    op: Any,
    graph_name: str,
    layer_idx_0based: int,
    plot_idx_0based: int,
) -> Optional[Dict[str, Any]]:
    """
    Read back `DataPlot` label state (`enable`, `form`, `form3d`, `color`, `y_offset`, `format_string`)
    via Origin C `dp.GetFormat(...) -> tr.Root.GetNode("Label")` (works even on grouped `plot:=203/213`
    plots where `OriginExt.DataPlot.Theme.Children` is empty), with `OriginExt` fallback.
    """
    if op is None or not graph_name:
        return None
    safe_gn = str(graph_name).replace('"', "").strip()
    lay0 = max(0, int(layer_idx_0based))
    plt0 = max(0, int(plot_idx_0based))
    if safe_gn and ensure_origin_c_bridge(op):
        try:
            rc = lt_float_safe(op, f'sciorigin_query_dataplot_label("{safe_gn}", {lay0}, {plt0})')
            if math.isfinite(rc) and int(round(rc)) == 1:
                en_v = int(round(lt_float_safe(op, "__so_ql_en", 0.0)))
                fm_v = int(round(lt_float_safe(op, "__so_ql_form", 0.0)))
                f3_v = int(round(lt_float_safe(op, "__so_ql_f3d", 0.0)))
                cl_v = int(round(lt_float_safe(op, "__so_ql_col", 0.0)))
                yo_v = int(round(lt_float_safe(op, "__so_ql_yo", 0.0)))
                fmt_s = get_lt_str_safe(op, "__so_ql_fmt$")
                return {
                    "enable": en_v,
                    "form": fm_v,
                    "form3d": f3_v,
                    "color": cl_v,
                    "y_offset": yo_v,
                    "format_string": fmt_s,
                }
        except Exception:
            pass
        finally:
            try:
                op.lt_exec("del -vs __so_ql_en __so_ql_form __so_ql_f3d __so_ql_col __so_ql_yo __so_ql_fmt$;")
            except Exception:
                pass
    try:
        gp = op.find_graph(safe_gn)
        if gp is None:
            return None
        plist = gp[lay0].plot_list()
        if plt0 >= len(plist):
            return None
        lb = getattr(plist[plt0].obj.Theme, "Label", None)
        if lb is None:
            return None
        f3d_val = 0
        try:
            if any(getattr(c, "Name", "") == "Form3D" for c in (getattr(lb, "Children", ()) or ())):
                f3d_val = int(lb.GetIntValue("Form3D"))
        except Exception:
            pass
        yo_val = 0
        for k_yo in ("YOffset", "OffsetY"):
            try:
                yo_val = int(lb.GetIntValue(k_yo))
                if yo_val != 0:
                    break
            except Exception:
                pass
        fmt_val = ""
        try:
            fmt_val = str(lb.GetStrValue("FormatString") or "")
        except Exception:
            pass
        return {
            "enable": int(lb.GetIntValue("Enable")),
            "form": int(lb.GetIntValue("Form")),
            "form3d": f3d_val,
            "color": int(lb.GetIntValue("Color")),
            "y_offset": yo_val,
            "format_string": fmt_val,
        }
    except Exception:
        return None


def apply_dataplot_label_twopass(
    dp_or_plot: Any,
    *,
    enable: bool = True,
    form: int = 1,
    format_string: str = "",
    font_face_dword: int = 0,
    size_pt: float = 19.0,
    bold: int = 1,
    color_int: int = 16843009,
    pos_scatter: Optional[int] = None,
    pos_column: Optional[int] = None,
    pos_bar: Optional[int] = None,
    y_offset: Optional[int] = None,
    x_offset: Optional[int] = None,
    angle_deg: Optional[int] = None,
    custom_col_name: Optional[str] = None,
    op: Any = None,
    graph_name: Optional[str] = None,
    layer_idx_0based: Optional[int] = None,
    plot_idx_0based: Optional[int] = None,
) -> bool:
    """
    Atomic two-pass `OriginExt.DataPlot.Theme.Label` committer for OriginPro 2024+ (with automatic
    Origin C `dp.GetFormat(...)` fallback when `gl.group()` / `plotxy` empties `OriginExt.Theme`):
      - Pass 1 commits `Enable=1` + `Form` (`1`=Y value, `4`=Custom/bound worksheet column; plus `Form3D=2`
        when `Form3D` is present on 2D matrix heatmaps) so Origin materializes form-dependent `TreeNode`s.
      - Pass 2 commits typography, `0x01000000` direct RGB (or `-9` auto-contrast), and offsets.
    """
    if isinstance(color_int, int) and (color_int & 0xFF000000) == 0x02000000:
        raise ValueError(
            f"Invalid Origin ocolor mask {hex(color_int)} (0x02000000 renders black in Origin 2024); "
            "use origin_theme.hex_to_origin_rgb_int (0x01000000) or -9 for auto-contrast."
        )
    eff_pos_col = pos_column if pos_column is not None else pos_bar

    def _try_oc_fallback() -> bool:
        if (
            op is not None
            and graph_name
            and layer_idx_0based is not None
            and plot_idx_0based is not None
        ):
            return _apply_dataplot_label_twopass_oc(
                op,
                graph_name,
                int(layer_idx_0based),
                int(plot_idx_0based),
                enable=enable,
                form=form,
                format_string=format_string,
                font_face_dword=font_face_dword,
                size_pt=size_pt,
                bold=bold,
                color_int=color_int,
                pos_scatter=pos_scatter,
                eff_pos_col=eff_pos_col,
                y_offset=y_offset,
                x_offset=x_offset,
                angle_deg=angle_deg,
                custom_col_name=custom_col_name,
            )
        return False

    raw_obj = getattr(dp_or_plot, "obj", None)
    dp_obj = raw_obj if (raw_obj is not None and hasattr(raw_obj, "Theme")) else dp_or_plot
    if dp_obj is None or not hasattr(dp_obj, "Theme"):
        return _try_oc_fallback()
    try:
        tr1 = dp_obj.Theme
        lb1 = getattr(tr1, "Label", None) if tr1 is not None else None
        if lb1 is None:
            return _try_oc_fallback()
        if not enable:
            lb1.SetIntValue(0, "Enable")
            dp_obj.Theme = tr1
            return True
        lb1.SetIntValue(1, "Enable")
        lb1.SetIntValue(int(form), "Form")
        has_f3d_1 = any(getattr(c, "Name", "") == "Form3D" for c in (getattr(lb1, "Children", ()) or ()))
        if has_f3d_1 or int(form) == 1:
            try:
                lb1.SetIntValue(2 if int(form) == 1 else int(form), "Form3D")
            except Exception:
                pass
        if custom_col_name and int(form) == 4:
            try:
                lb1.SetStrValue(str(custom_col_name), "ColName")
            except Exception:
                pass
        dp_obj.Theme = tr1

        tr2 = dp_obj.Theme
        lb2 = getattr(tr2, "Label", None) if tr2 is not None else None
        if lb2 is None:
            return _try_oc_fallback()
        lb2.SetIntValue(1, "Enable")
        lb2.SetIntValue(int(form), "Form")
        has_f3d_2 = any(getattr(c, "Name", "") == "Form3D" for c in (getattr(lb2, "Children", ()) or ()))
        if has_f3d_2 or int(form) == 1:
            try:
                lb2.SetIntValue(2 if int(form) == 1 else int(form), "Form3D")
            except Exception:
                pass
        if custom_col_name and int(form) == 4:
            try:
                lb2.SetStrValue(str(custom_col_name), "ColName")
            except Exception:
                pass
        if format_string:
            lb2.SetStrValue(str(format_string), "FormatString")
        if int(font_face_dword) != 0:
            try:
                lb2.SetIntValue(int(font_face_dword), "Face")
            except Exception:
                pass
        lb2.SetDoubleValue(float(size_pt), "Size")
        lb2.SetIntValue(int(bold), "Bold")
        lb2.SetIntValue(int(color_int), "Color")
        for z_key in ("FrameType", "WhiteOut"):
            try:
                lb2.SetIntValue(0, z_key)
            except Exception:
                pass
        if pos_scatter is not None:
            try:
                lb2.SetIntValue(int(pos_scatter), "PosScatter")
            except Exception:
                pass
        if eff_pos_col is not None:
            for k_col in ("PosColumn", "PosBar", "Position"):
                try:
                    lb2.SetIntValue(int(eff_pos_col), k_col)
                except Exception:
                    pass
        if y_offset is not None:
            for k_yo in ("YOffset", "OffsetY"):
                try:
                    lb2.SetIntValue(int(y_offset), k_yo)
                except Exception:
                    pass
        if x_offset is not None:
            for k_xo in ("XOffset", "OffsetX"):
                try:
                    lb2.SetIntValue(int(x_offset), k_xo)
                except Exception:
                    pass
        if angle_deg is not None:
            for k_ang in ("Rotate", "Angle"):
                try:
                    lb2.SetIntValue(int(angle_deg), k_ang)
                except Exception:
                    pass
        dp_obj.Theme = tr2
        return True
    except Exception:
        return _try_oc_fallback()


def destroy_layer_graph_objects(
    gl: Any,
    *,
    names: Optional[Sequence[str]] = None,
    prefixes: Optional[Sequence[str]] = None,
    keep_names: Sequence[str] = ("3D", "__FRAMESRCDATAINFOS", "__BCO2", "SPECTRUM1", "COLORSCALE"),
) -> List[str]:
    """
    Deterministically destroy matching `GraphObject`s on `gl` via COM `go.Destroy()` (replacing
    unreliable LabTalk `if (exist(name)) label -r`), returning the destroyed object names.
    """
    if gl is None:
        return []
    gl_obj = getattr(gl, "obj", gl)
    grobjs = getattr(gl_obj, "GraphObjects", None)
    if grobjs is None:
        return []
    exact_low = {str(n).strip().lower() for n in (names or ()) if str(n).strip()}
    pref_low = tuple(str(p).strip().lower() for p in (prefixes or ()) if str(p).strip())
    keep_low = {str(k).strip().lower() for k in keep_names if str(k).strip()}
    removed: List[str] = []
    for go in list(grobjs):
        nm = str(getattr(go, "Name", "") or "").strip()
        if not nm or nm.lower() in keep_low:
            continue
        nm_l = nm.lower()
        match = (nm_l in exact_low) or (bool(pref_low) and nm_l.startswith(pref_low))
        if match:
            try:
                go.Destroy()
                removed.append(nm)
            except Exception:
                pass
    return removed


def _has_native_colorscale_obj(gp: Any) -> bool:
    """Return True if any layer on `gp` carries a native `SPECTRUM1` / `ColorScale` object."""
    try:
        if gp is not None and hasattr(gp, "obj") and hasattr(gp.obj, "Layers"):
            n_lay = int(gp.obj.Layers.Count)
            for li in range(n_lay):
                lay = gp.obj.Layers(li)
                for go in lay.GraphObjects:
                    if str(getattr(go, "Name", "") or "").strip().upper() in ("SPECTRUM1", "COLORSCALE"):
                        return True
    except Exception:
        pass
    return False


def safe_expgraph_tif_and_png(
    op: Any,
    gp: Any,
    out_dir: str | Path,
    stem: str,
    *,
    width_in: float = 0.0,
    tif_dpi: int = 300,
    margin_mode: Optional[int] = None,
    export_tif: bool = True,
    tif_compression: str = "lzw",
    export_png: bool = False,
    caps: Optional[OriginCapabilities] = None,
    record_receipt: bool = True,
    enforce_rgb_tif: bool = True,
    trim_pad_px: Optional[int] = None,
) -> Dict[str, str]:
    """
    Export DPI-controlled RGB `.tif` (and/or `.png`) across Origin 9.0–2026+
    using margin cascade (`3 -> 1 -> 2 -> 0` or `1 -> 2 -> 0`), automatic visible WGL framebuffer
    routing for 3D OpenGL layers (`layer.is3D == 1`), optional lossless uniform outer margin trim
    (`trim_pad_px`) with affine crop receipts, and `gp.save_fig` + Pillow fallback.
    """
    from PIL import Image

    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    c = caps if caps is not None else get_session_capabilities()
    gp_name = str(getattr(gp, "name", "") or "")
    req_margin: Optional[int] = int(margin_mode) if margin_mode is not None else int(c.default_expgraph_margin)
    req_width_in: Optional[float] = float(width_in) if (width_in and float(width_in) > 0.0) else None
    # Origin 2024 `expGraph tr.Margin:=3` / `1` omits `SPECTRUM1` rotated axis titles from its tight bbox when no
    # 0..100% shield layer exists (slicing vertical colorbar titles in half). Export full page (`Margin:=2`) and
    # apply Pillow's pixel-accurate tight trim post-export so 100% of title ink and tight-crop semantics are preserved.
    colorscale_margin_bypass = bool(req_margin in (1, 3) and _has_native_colorscale_obj(gp))
    if colorscale_margin_bypass:
        margins = [2, 0]
    else:
        margins = _build_expgraph_margin_cascade(margin_mode, c, warn_unsupported_tight_in_page=True)

    dpi_val = int(tif_dpi)
    req_w_px: Optional[int] = (
        max(1, int(round(float(req_width_in) * float(dpi_val))))
        if (req_width_in is not None and req_width_in > 0.0)
        else None
    )
    if colorscale_margin_bypass and req_width_in is not None and req_width_in > 0.0:
        pw_in_cs = _graph_page_width_in_safe(gp, fallback_in=8.0)
        exp_w_in_cs = max(pw_in_cs, float(req_width_in))
        size_clause = f"tr1.Unit:=0 tr1.Width:={exp_w_in_cs} "
    else:
        size_clause = f"tr1.Unit:=0 tr1.Width:={float(width_in)} " if (width_in and float(width_in) > 0.0) else ""
    if trim_pad_px is not None and req_width_in is not None and req_width_in > 0.0:
        req_w_px_guard = int(round(float(req_width_in) * float(dpi_val)))
        if req_w_px_guard <= 2 * max(0, int(trim_pad_px)):
            raise ValueError(
                f"ERR_EXPORT_TRIM_PAD_TOO_LARGE: trim_pad_px={int(trim_pad_px)} requires target_width_px > "
                f"{2 * max(0, int(trim_pad_px))}, got {req_w_px_guard} ({float(req_width_in) * 25.4:.3g} mm @ {dpi_val} DPI)."
            )
    comp_key = str(tif_compression or "lzw").strip().lower()
    tif_path = out_p / f"{stem}.tif"
    png_path = out_p / f"{stem}.png"

    res: Dict[str, str] = {}
    png_pre_exported_backend: Optional[str] = None
    png_pre_exported_margin: Optional[int] = None

    # First-class 3D OpenGL path: headless `expGraph -sw` skips WGL framebuffer and renders blank white;
    # briefly activate visible window + `gp.save_fig` and restore prior visibility state in `finally`.
    if (export_tif or export_png) and has_3d_opengl_layer(op, gp):
        is_page_3d = req_margin == 2
        has_explicit_w_3d = req_width_in is not None and req_width_in > 0.0
        pw_in_3d = _graph_page_width_in_safe(gp, fallback_in=8.0)
        page_px_w_3d = max(1, int(round(pw_in_3d * float(dpi_val))))
        req_px_w_3d = (
            max(1, int(round(float(req_width_in) * float(dpi_val))))
            if has_explicit_w_3d
            else (page_px_w_3d if is_page_3d else None)
        )
        do_trim_3d = (not is_page_3d) or (trim_pad_px is not None)
        eff_3d_pad = (
            max(0, int(trim_pad_px))
            if trim_pad_px is not None
            else (min(36, max(1, int(req_px_w_3d) // 6)) if (has_explicit_w_3d and req_px_w_3d is not None) else 36)
        )
        if not do_trim_3d:
            capture_px_3d = req_px_w_3d
        elif not has_explicit_w_3d:
            capture_px_3d = page_px_w_3d
        else:
            capture_px_3d = max(1200, page_px_w_3d, int(req_px_w_3d or 1))
        was_shown = False
        try:
            get_sh = getattr(op, "get_show", None)
            if callable(get_sh):
                was_shown = bool(get_sh())
        except Exception:
            was_shown = False
        try:
            if not was_shown:
                op.set_show(True)
            op.lt_exec(f'win -a "{gp_name}"; doc -uw; sec -p 0.5;')
            if export_tif:
                _export_via_save_fig_and_pillow(
                    gp,
                    tif_path,
                    png_path if export_png else None,
                    dpi_val,
                    tif_compression=comp_key,
                    target_width_px=capture_px_3d,
                )
            elif export_png:
                _export_via_save_fig_and_pillow(
                    gp,
                    None,
                    png_path,
                    dpi_val,
                    tif_compression=comp_key,
                    target_width_px=capture_px_3d,
                )
        finally:
            if not was_shown:
                try:
                    op.set_show(False)
                except Exception:
                    pass

        def _finalize_3d_raster(rp_3d: Path, fmt_3d: str) -> None:
            if fmt_3d == "tif" and enforce_rgb_tif:
                ensure_rgb_lzw_tiff(rp_3d, expected_dpi=dpi_val, compression=comp_key)
            if do_trim_3d:
                t_meta = _trim_and_fit_raster_exact_pad(
                    rp_3d,
                    eff_3d_pad,
                    target_width_px=(req_px_w_3d if has_explicit_w_3d else None),
                    expected_dpi=dpi_val,
                    tif_compression=comp_key,
                )
                final_sz = list(t_meta["post_trim_size_px"])
            else:
                with Image.open(io.BytesIO(rp_3d.read_bytes())) as im_ut:
                    uw, uh = im_ut.size
                t_meta = {
                    "trimmed": False,
                    "pre_trim_size_px": [uw, uh],
                    "post_trim_size_px": [uw, uh],
                    "trim_crop_box_px": [0, 0, uw, uh],
                    "trim_pad_px": None,
                }
                final_sz = [uw, uh]
                if req_px_w_3d is not None and final_sz[0] != req_px_w_3d:
                    final_sz = _resize_raster_to_exact_width_px(
                        rp_3d,
                        req_px_w_3d,
                        expected_dpi=dpi_val,
                        tif_compression=comp_key,
                    )
                    t_meta["post_trim_size_px"] = final_sz
            res[fmt_3d] = str(rp_3d.resolve())
            if record_receipt:
                record_export_receipt(
                    {
                        "graph_name": gp_name,
                        "format": fmt_3d,
                        "path": str(rp_3d.resolve()),
                        "requested": True,
                        "backend": "save_fig_opengl_3d",
                        "requested_margin": req_margin,
                        "effective_margin": 2 if is_page_3d else None,
                        "requested_width_in": req_width_in,
                        "requested_dpi": dpi_val,
                        "image_size_px": final_sz,
                        **t_meta,
                    }
                )

        if export_tif and tif_path.exists():
            _finalize_3d_raster(tif_path, "tif")
        if export_png and png_path.exists():
            _finalize_3d_raster(png_path, "png")
        return res

    if export_tif:
        comp_key = str(tif_compression or "lzw").strip().lower()
        if comp_key in ("none", "uncompressed"):
            comp_clauses = ("tr2.TIF.compression:=None ", "")
        elif comp_key == "packbits":
            comp_clauses = ("tr2.TIF.compression:=PackBits ", "")
        else:
            comp_clauses = ("tr2.TIF.compression:=LZW ", "") if c.supports_tif_lzw_str else ("",)

        exported_tif: Optional[Path] = None
        tif_backend: str = "expgraph"
        eff_tif_margin: Optional[int] = None
        rgb_already_enforced: bool = False
        for m_val in margins:
            for ow_val in ("replace", "1"):
                for lzw_cl in comp_clauses:
                    tmp_stem = f"_sciorigin_tif_{os.getpid()}_{uuid.uuid4().hex[:8]}"
                    tmp_tif = out_p / f"{tmp_stem}.tif"
                    cand: Optional[Path] = None
                    try:
                        with bound_origin_export_dir(op, out_p):
                            set_lt_str_safe(op, "__LASTEXP", "", quiet=True)
                            op.lt_exec(
                                f'expGraph type:=tif filename:="{tmp_stem}" path:="%(__so_exp_dir$)" overwrite:={ow_val} '
                                f"tr.Margin:={m_val} {size_clause}"
                                f"tr2.TIF.dotsperinch:={dpi_val} {lzw_cl}-sw;"
                            )
                            last_exp = get_lt_str_safe(op, "__LASTEXP")
                        cand = _resolve_owned_expgraph_file(last_exp, tmp_tif, tmp_stem)
                        if cand is not None:
                            with Image.open(io.BytesIO(cand.read_bytes())) as it:
                                tw, th = it.size
                            if max(tw, th) <= 12000:
                                if enforce_rgb_tif:
                                    rgb_meta = ensure_rgb_lzw_tiff(
                                        cand,
                                        expected_dpi=dpi_val,
                                        compression=comp_key,
                                    )
                                    rgb_already_enforced = True
                                    if rgb_meta.get("converted"):
                                        record_compat_warning(
                                            f"Converted TIFF from {rgb_meta.get('original_mode')!r} to 24-bit RGB ({rgb_meta.get('compression')})."
                                        )
                                if cand.resolve() != tif_path.resolve():
                                    os.replace(cand, tif_path)
                                exported_tif = tif_path.resolve()
                                tif_backend = "expgraph"
                                eff_tif_margin = int(m_val)
                                if m_val != req_margin and not (colorscale_margin_bypass and m_val == 2):
                                    record_compat_warning(
                                        f"expGraph TIFF fell back to tr.Margin:={m_val} (overwrite:={ow_val}) on {c.release_name}."
                                    )
                                break
                    except RuntimeError as exc:
                        if "ERR_EXPORT_DIR_BIND_FAILED" in str(exc):
                            raise
                        continue
                    except Exception:
                        continue
                    finally:
                        for stale_t in (tmp_tif, cand):
                            if stale_t is not None and stale_t != tif_path.resolve() and stale_t.exists():
                                try:
                                    stale_t.unlink()
                                except OSError:
                                    pass
                if exported_tif is not None:
                    break
            if exported_tif is not None:
                break

        if exported_tif is None:
            try:
                _export_via_save_fig_and_pillow(
                    gp, tif_path, png_path if export_png else None, dpi_val, tif_compression=comp_key
                )
            except Exception as exc:
                record_session_diagnostic(
                    format_origin_failure_report(exc, stage="export", operation="expGraph:tif", caps=c)
                )
                raise
            exported_tif = tif_path.resolve()
            tif_backend = "save_fig_pillow"
            eff_tif_margin = None
            if export_png and png_path.exists() and png_path.stat().st_size > 0:
                png_pre_exported_backend = "save_fig_pillow"
                png_pre_exported_margin = None
            record_compat_warning(
                f"expGraph TIFF unavailable on {c.release_name}; used gp.save_fig + Pillow {comp_key} fallback."
            )

        if enforce_rgb_tif and not rgb_already_enforced:
            rgb_meta = ensure_rgb_lzw_tiff(
                exported_tif,
                expected_dpi=dpi_val,
                compression=comp_key,
            )
            if rgb_meta.get("converted"):
                record_compat_warning(
                    f"Converted TIFF from {rgb_meta.get('original_mode')!r} to 24-bit RGB ({rgb_meta.get('compression')})."
                )

        with Image.open(io.BytesIO(exported_tif.read_bytes())) as it_final:
            fw, fh = it_final.size
            if max(fw, fh) > 12000:
                err_dim = RuntimeError(
                    f"Exported TIFF dimensions exploded unexpectedly ({fw}x{fh}); check off-canvas objects!"
                )
                record_session_diagnostic(
                    format_origin_failure_report(err_dim, stage="export", operation="expGraph:tif", caps=c)
                )
                raise err_dim

        tif_trim_meta: Dict[str, Any] = {}
        if colorscale_margin_bypass:
            eff_cs_pad = (
                max(0, int(trim_pad_px))
                if trim_pad_px is not None
                else (min(36, max(1, int(req_w_px) // 6)) if req_w_px is not None else 36)
            )
            tif_trim_meta = _trim_and_fit_raster_exact_pad(
                exported_tif,
                eff_cs_pad,
                target_width_px=req_w_px,
                expected_dpi=dpi_val,
                tif_compression=comp_key,
            )
            fw, fh = int(tif_trim_meta["post_trim_size_px"][0]), int(tif_trim_meta["post_trim_size_px"][1])
            eff_tif_margin = None
        elif trim_pad_px is not None:
            tif_trim_meta = trim_raster_uniform_pad(
                exported_tif,
                int(trim_pad_px),
                expected_dpi=dpi_val,
                tif_compression=comp_key,
            )
            fw, fh = int(tif_trim_meta["post_trim_size_px"][0]), int(tif_trim_meta["post_trim_size_px"][1])
            if eff_tif_margin == 2 and req_margin != 2:
                eff_tif_margin = None

        res["tif"] = str(exported_tif)
        if comp_key == "lzw":
            mark_capability_live(
                "tiff_lzw",
                state="available",
                detail=f"Exported LZW TIFF via {tif_backend} ({fw}x{fh} @ {dpi_val} DPI).",
            )
        if record_receipt:
            record_export_receipt(
                {
                    "graph_name": gp_name,
                    "format": "tif",
                    "path": str(exported_tif),
                    "requested": True,
                    "backend": tif_backend,
                    "requested_margin": req_margin,
                    "effective_margin": eff_tif_margin,
                    "requested_width_in": req_width_in,
                    "requested_dpi": dpi_val,
                    "image_size_px": [fw, fh],
                    **tif_trim_meta,
                }
            )

    if export_png:
        exported_png: Optional[Path] = (
            png_path.resolve()
            if (png_pre_exported_backend is not None and png_path.exists() and png_path.stat().st_size > 0)
            else None
        )
        png_backend: str = png_pre_exported_backend or "expgraph"
        eff_png_margin: Optional[int] = png_pre_exported_margin
        if exported_png is None:
            for m_val in margins:
                for ow_val in ("replace", "1"):
                    tmp_stem_p = f"_sciorigin_png_{os.getpid()}_{uuid.uuid4().hex[:8]}"
                    tmp_png = out_p / f"{tmp_stem_p}.png"
                    cand_p: Optional[Path] = None
                    try:
                        with bound_origin_export_dir(op, out_p):
                            set_lt_str_safe(op, "__LASTEXP", "", quiet=True)
                            op.lt_exec(
                                f'expGraph type:=png filename:="{tmp_stem_p}" path:="%(__so_exp_dir$)" overwrite:={ow_val} '
                                f"tr.Margin:={m_val} {size_clause}tr2.PNG.dotsperinch:={dpi_val} -sw;"
                            )
                            last_p = get_lt_str_safe(op, "__LASTEXP")
                        cand_p = _resolve_owned_expgraph_file(last_p, tmp_png, tmp_stem_p)
                        if cand_p is not None:
                            if cand_p.resolve() != png_path.resolve():
                                os.replace(cand_p, png_path)
                            exported_png = png_path.resolve()
                            png_backend = "expgraph"
                            eff_png_margin = int(m_val)
                            break
                    except RuntimeError as exc:
                        if "ERR_EXPORT_DIR_BIND_FAILED" in str(exc):
                            raise
                        continue
                    except Exception:
                        continue
                    finally:
                        for stale_p in (tmp_png, cand_p):
                            if stale_p is not None and stale_p != png_path.resolve() and stale_p.exists():
                                try:
                                    stale_p.unlink()
                                except OSError:
                                    pass
                if exported_png is not None:
                    break
        if exported_png is None:
            tmp_sf_stem = f"_sciorigin_sfpng_{os.getpid()}_{uuid.uuid4().hex[:8]}"
            tmp_sf_png = out_p / f"{tmp_sf_stem}.png"
            cand_sf: Optional[Path] = None
            try:
                res_p = gp.save_fig(str(tmp_sf_png), width=max(1800, int(round(dpi_val * 8.0))))
                cand_sf = _resolve_owned_expgraph_file(str(res_p or ""), tmp_sf_png, tmp_sf_stem)
                if cand_sf is None:
                    err_png = RuntimeError(
                        f"Origin expGraph failed to export {dpi_val} DPI PNG for '{gp.name}' -> {png_path}"
                    )
                    record_session_diagnostic(
                        format_origin_failure_report(err_png, stage="export", operation="expGraph:png", caps=c)
                    )
                    raise err_png
                os.replace(cand_sf, png_path)
                exported_png = png_path.resolve()
                png_backend = "save_fig_pillow"
                eff_png_margin = None
            finally:
                for stale_sf in (tmp_sf_png, cand_sf):
                    if stale_sf is not None and stale_sf != png_path.resolve() and stale_sf.exists():
                        try:
                            stale_sf.unlink()
                        except OSError:
                            pass
        png_trim_meta: Dict[str, Any] = {}
        if colorscale_margin_bypass:
            eff_cs_pad_p = (
                max(0, int(trim_pad_px))
                if trim_pad_px is not None
                else (min(36, max(1, int(req_w_px) // 6)) if req_w_px is not None else 36)
            )
            png_trim_meta = _trim_and_fit_raster_exact_pad(
                exported_png,
                eff_cs_pad_p,
                target_width_px=req_w_px,
                expected_dpi=dpi_val,
                tif_compression=comp_key,
            )
            pw_px, ph_px = int(png_trim_meta["post_trim_size_px"][0]), int(png_trim_meta["post_trim_size_px"][1])
            eff_png_margin = None
        elif trim_pad_px is not None:
            png_trim_meta = trim_raster_uniform_pad(
                exported_png,
                int(trim_pad_px),
                expected_dpi=dpi_val,
                tif_compression=comp_key,
            )
            pw_px, ph_px = int(png_trim_meta["post_trim_size_px"][0]), int(png_trim_meta["post_trim_size_px"][1])
            if eff_png_margin == 2 and req_margin != 2:
                eff_png_margin = None
        else:
            with Image.open(io.BytesIO(exported_png.read_bytes())) as ip_final:
                pw_px, ph_px = ip_final.size
        res["png"] = str(exported_png)
        if record_receipt:
            record_export_receipt(
                {
                    "graph_name": gp_name,
                    "format": "png",
                    "path": str(exported_png),
                    "requested": True,
                    "backend": png_backend,
                    "requested_margin": req_margin,
                    "effective_margin": eff_png_margin,
                    "requested_width_in": req_width_in,
                    "requested_dpi": dpi_val,
                    "image_size_px": [pw_px, ph_px],
                    **png_trim_meta,
                }
            )

    return res


def safe_expgraph_pdf(
    op: Any,
    gp: Any,
    out_dir: str | Path,
    stem: str,
    *,
    width_in: float = 0.0,
    margin_mode: Optional[int] = None,
    caps: Optional[OriginCapabilities] = None,
    record_receipt: bool = True,
    trim_pad_px: Optional[int] = None,
) -> str:
    """Export vector PDF via `expGraph` with margin and overwrite syntax cascade."""
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    c = caps if caps is not None else get_session_capabilities()
    gp_name = str(getattr(gp, "name", "") or "")
    req_margin: Optional[int] = int(margin_mode) if margin_mode is not None else int(c.default_expgraph_margin)
    req_width_in: Optional[float] = float(width_in) if (width_in and float(width_in) > 0.0) else None
    # Preserve rotated `SPECTRUM1` colorbar titles on vector PDF export (Origin `tr.Margin:=3`/`1` clips them).
    colorscale_margin_bypass_pdf = bool(req_margin in (1, 3) and _has_native_colorscale_obj(gp))
    if colorscale_margin_bypass_pdf:
        margins = [2, 0]
    else:
        margins = _build_expgraph_margin_cascade(margin_mode, c, warn_unsupported_tight_in_page=False)

    size_clause = f"tr1.Unit:=0 tr1.Width:={float(width_in)} " if (width_in and float(width_in) > 0.0) else ""
    if trim_pad_px is not None and req_width_in is not None and req_width_in > 0.0:
        req_w_pdf_guard = int(round(float(req_width_in) * 300.0))
        if req_w_pdf_guard <= 2 * max(0, int(trim_pad_px)):
            raise ValueError(
                f"ERR_EXPORT_TRIM_PAD_TOO_LARGE: trim_pad_px={int(trim_pad_px)} requires 300-DPI target_width_px > "
                f"{2 * max(0, int(trim_pad_px))}, got {req_w_pdf_guard} ({float(req_width_in) * 25.4:.3g} mm)."
            )
    pdf_p = out_p / f"{stem}.pdf"

    if has_3d_opengl_layer(op, gp):
        from PIL import Image

        is_page_pdf = req_margin == 2
        has_explicit_w_pdf = req_width_in is not None and req_width_in > 0.0
        pw_in_pdf = _graph_page_width_in_safe(gp, fallback_in=8.0)
        eff_w_in_pdf = req_width_in if has_explicit_w_pdf else pw_in_pdf
        page_px_w_pdf = max(1, int(round(pw_in_pdf * 300.0)))
        target_px_pdf = max(1, int(round(eff_w_in_pdf * 300.0)))
        do_trim_pdf = (not is_page_pdf) or (trim_pad_px is not None)
        eff_pdf_pad = (
            max(0, int(trim_pad_px))
            if trim_pad_px is not None
            else (min(36, max(1, int(target_px_pdf) // 6)) if has_explicit_w_pdf else 36)
        )
        if not do_trim_pdf:
            wgl_render_px_pdf = max(64, target_px_pdf)
        elif not has_explicit_w_pdf:
            wgl_render_px_pdf = max(64, page_px_w_pdf)
        else:
            wgl_render_px_pdf = max(1200, page_px_w_pdf, target_px_pdf)
        was_shown_pdf = False
        try:
            get_sh = getattr(op, "get_show", None)
            if callable(get_sh):
                was_shown_pdf = bool(get_sh())
        except Exception:
            was_shown_pdf = False
        tmp_3d_stem = f"_sciorigin_3dpdf_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        tmp_3d_png = out_p / f"{tmp_3d_stem}.png"
        tmp_3d_pdf = out_p / f"{tmp_3d_stem}.pdf"
        cand_3d_png: Optional[Path] = None
        try:
            if not was_shown_pdf:
                op.set_show(True)
            op.lt_exec(f'win -a "{gp_name}"; doc -uw; sec -p 0.5;')
            res_3d = gp.save_fig(str(tmp_3d_png), width=wgl_render_px_pdf)
            cand_3d_png = _resolve_owned_expgraph_file(str(res_3d or ""), tmp_3d_png, tmp_3d_stem)
            if cand_3d_png is None or not cand_3d_png.is_file():
                raise RuntimeError(f"Origin 3D save_fig failed during PDF export for '{gp_name}'")
            if do_trim_pdf:
                if has_explicit_w_pdf:
                    _trim_and_fit_raster_exact_pad(
                        cand_3d_png,
                        eff_pdf_pad,
                        target_width_px=target_px_pdf,
                        expected_dpi=300,
                    )
                else:
                    _resize_raster_to_exact_width_px(cand_3d_png, page_px_w_pdf, expected_dpi=300)
                    trim_raster_uniform_pad(cand_3d_png, eff_pdf_pad, expected_dpi=300)
            with Image.open(io.BytesIO(cand_3d_png.read_bytes())) as im_3d:
                rgb_3d = im_3d.convert("RGB")
                if not do_trim_pdf and rgb_3d.width != target_px_pdf:
                    tgt_h_pdf = max(1, int(round(float(rgb_3d.height) * (float(target_px_pdf) / max(float(rgb_3d.width), 1.0)))))
                    rgb_3d = rgb_3d.resize((target_px_pdf, tgt_h_pdf), resample=Image.Resampling.LANCZOS)
                if do_trim_pdf and not has_explicit_w_pdf:
                    eff_pdf_res = 300.0
                else:
                    eff_pdf_res = float(rgb_3d.width) / max(1.0 / 25.4, float(eff_w_in_pdf))
                rgb_3d.save(tmp_3d_pdf, format="PDF", resolution=eff_pdf_res)
            os.replace(tmp_3d_pdf, pdf_p)
            resolved_pdf_3d = str(pdf_p.resolve())
            if record_receipt:
                record_export_receipt(
                    {
                        "graph_name": gp_name,
                        "format": "pdf",
                        "path": resolved_pdf_3d,
                        "requested": True,
                        "backend": "save_fig_opengl_3d_pdf",
                        "requested_margin": req_margin,
                        "effective_margin": 2 if req_margin == 2 else None,
                        "requested_width_in": req_width_in,
                        "requested_dpi": round(eff_pdf_res, 2),
                        "fonts_embed_requested": False,
                    }
                )
            return resolved_pdf_3d
        finally:
            if not was_shown_pdf:
                try:
                    op.set_show(False)
                except Exception:
                    pass
            for stale_3d_f in (tmp_3d_png, tmp_3d_pdf, cand_3d_png):
                if stale_3d_f is not None and stale_3d_f != pdf_p.resolve() and stale_3d_f.exists():
                    try:
                        stale_3d_f.unlink()
                    except OSError:
                        pass

    for m_val in margins:
        for ow_val in ("replace", "1"):
            for embed_cl in ("tr2.PDF.Fonts.Embed:=1 ", ""):
                tmp_stem = f"_sciorigin_pdf_{os.getpid()}_{uuid.uuid4().hex[:8]}"
                tmp_pdf = out_p / f"{tmp_stem}.pdf"
                cand: Optional[Path] = None
                try:
                    with bound_origin_export_dir(op, out_p):
                        set_lt_str_safe(op, "__LASTEXP", "", quiet=True)
                        op.lt_exec(
                            f'expGraph type:=pdf filename:="{tmp_stem}" path:="%(__so_exp_dir$)" overwrite:={ow_val} '
                            f"tr.Margin:={m_val} {size_clause}{embed_cl}-sw;"
                        )
                        last_exp = get_lt_str_safe(op, "__LASTEXP")
                    cand = _resolve_owned_expgraph_file(last_exp, tmp_pdf, tmp_stem)
                    if cand is not None:
                        if cand.resolve() != pdf_p.resolve():
                            os.replace(cand, pdf_p)
                        resolved_pdf = str(pdf_p.resolve())
                        if record_receipt:
                            record_export_receipt(
                                {
                                    "graph_name": gp_name,
                                    "format": "pdf",
                                    "path": resolved_pdf,
                                    "requested": True,
                                    "backend": "expgraph",
                                    "requested_margin": req_margin,
                                    "effective_margin": int(m_val),
                                    "requested_width_in": req_width_in,
                                    "requested_dpi": None,
                                    "fonts_embed_requested": bool(embed_cl),
                                }
                            )
                        return resolved_pdf
                except RuntimeError as exc:
                    if "ERR_EXPORT_DIR_BIND_FAILED" in str(exc):
                        raise
                    continue
                except Exception:
                    continue
                finally:
                    for stale_f in (tmp_pdf, cand):
                        if stale_f is not None and stale_f != pdf_p.resolve() and stale_f.exists():
                            try:
                                stale_f.unlink()
                            except OSError:
                                pass

    err_pdf = RuntimeError(
        f"Origin expGraph failed to export vector PDF on {c.release_name} for '{gp.name}' -> {pdf_p}"
    )
    record_session_diagnostic(
        format_origin_failure_report(err_pdf, stage="export", operation="expGraph:pdf", caps=c)
    )
    raise err_pdf


# ---------------------------------------------------------------------------
# v8.5 Native Template (`.otpu`/`.otp`), Theme (`.oth`), & Origin C Bridge
# ---------------------------------------------------------------------------

def _compat_sha256_file(path: str | Path) -> str:
    """Compute lowercase 64-hex SHA-256 digest of a file in streaming 64 KB chunks (zero sibling imports)."""
    p = Path(path)
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


sha256_file = _compat_sha256_file


@dataclass(frozen=True)
class ThemeReceipt:
    theme_path: str
    theme_sha256: str
    method: str
    applied: bool
    warnings: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "theme_path": self.theme_path,
            "theme_sha256": self.theme_sha256,
            "method": self.method,
            "applied": bool(self.applied),
            "warnings": list(self.warnings),
        }


_ORIGIN_C_BRIDGE_SOURCE = r"""#include <Origin.h>
#include <OperationBase.h>

int sciorigin_apply_graph_theme(string strGraph, string strPath)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    Tree tr;
    if (tr.Load(strPath))
    {
        if (gp.ApplyFormat(tr, TRUE, FALSE, FALSE))
            return 1;
    }
    if (gp.ApplyFormat(strPath, TRUE, FALSE, FALSE))
        return 2;
    return 0;
}

int sciorigin_dp_range(string strGraph, int nLayer, int nPlot)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer);
    if (!gl.IsValid()) return -2;
    DataPlot dp = gl.DataPlots(nPlot);
    if (!dp.IsValid()) return -3;
    string sPlain = "";
    string sRows = "";
    string sNonAuto = "";
    dp.GetRangeString(sPlain, NTYPE_BOOKSHEET_XY_RANGE);
    dp.GetRangeString(sRows, NTYPE_BOOKSHEET_XY_RANGE | NTYPE_ADD_ROW_RANGE);
    dp.GetRangeString(sNonAuto, NTYPE_BOOKSHEET_XY_RANGE | NTYPE_ADD_NON_AUTO_ROW_RANGE);
    LT_set_str("__so_dr_plain$", sPlain);
    LT_set_str("__so_dr_rows$", sRows);
    LT_set_str("__so_dr_nonauto$", sNonAuto);
    return 1;
}

int sciorigin_enum_operations()
{
    OperationManager& om = Project.Operations;
    int n = om.GetCount();
    string sOut = "";
    for (int i = 0; i < n; i++)
    {
        OPERATIONINFO info;
        memset(&info, 0, sizeof(info));
        DWORD uid = om.GetOperationInfo(i, &info);
        string sName = "";
        string sClass = "";
        string sIn = "";
        string sOutRng = "";
        OperationBase& opb = om.GetOperation(i);
        if (opb.IsValid())
        {
            if (uid == 0) uid = opb.GetUID(TRUE);
            opb.GetInfo(&info);
            sName = opb.GetName();
            sClass = opb.GetClassName();
            opb.GetInputsInfo(sIn, ";");
            opb.GetOutputsInfo(sOutRng, ";");
        }
        string sDesc = info.szDescription;
        if (sName.GetLength() == 0) sName = sDesc;
        if (sOutRng.GetLength() == 0 && sDesc.Find("!") >= 0) sOutRng = sDesc;
        sName.Replace("|", "/"); sName.Replace("\r", " "); sName.Replace("\n", " ");
        sClass.Replace("|", "/"); sClass.Replace("\r", " "); sClass.Replace("\n", " ");
        sDesc.Replace("|", "/"); sDesc.Replace("\r", " "); sDesc.Replace("\n", " ");
        sIn.Replace("|", "/"); sIn.Replace("\r", " "); sIn.Replace("\n", ";");
        sOutRng.Replace("|", "/"); sOutRng.Replace("\r", " "); sOutRng.Replace("\n", ";");
        string sLine;
        sLine.Format("%u|%d|%d|%s|%s|%s|%s|%s\n", uid, info.nRecalcMode, info.nState, sName, sClass, sDesc, sIn, sOutRng);
        sOut += sLine;
    }
    LT_set_str("__so_ops_list$", sOut);
    return n;
}

int sciorigin_truncate_col(string strBook, int nSheetIdx, int nCol, int nNewLen)
{
    WorksheetPage wp(strBook);
    if (!wp.IsValid()) return -1;
    Worksheet wks = wp.Layers(nSheetIdx);
    if (!wks.IsValid()) return -2;
    if (nCol < 0 || nCol >= wks.GetNumCols()) return -3;
    Column col(wks, nCol);
    if (!col.IsValid()) return -4;
    wks.ClearData(0, nCol, nCol, nNewLen);
    col.SetUpperBound(nNewLen - 1);
    return 1;
}

int sciorigin_col_cell_formulas(string strBook, int nSheetIdx, int nCol, int nRowStart, int nRowEnd)
{
    WorksheetPage wp(strBook);
    if (!wp.IsValid()) return -1;
    Worksheet wks = wp.Layers(nSheetIdx);
    if (!wks.IsValid()) return -2;
    if (nCol < 0 || nCol >= wks.GetNumCols()) return -3;
    string sRows = "";
    int nFound = 0;
    for (int r = nRowStart; r <= nRowEnd; r++)
    {
        string sCell = wks.TCell(r, nCol, TCELL_EDIT);
        if (sCell.GetLength() == 0) sCell = wks.TCell(r, nCol, TCELL_RAW);
        sCell.TrimLeft();
        if (sCell.GetLength() > 0 && sCell[0] == '=')
        {
            if (nFound < 64)
            {
                if (sRows.GetLength() > 0) sRows += ",";
                string sIdx;
                sIdx.Format("%d", r);
                sRows += sIdx;
            }
            nFound++;
        }
    }
    LT_set_str("__so_cf_rows$", sRows);
    return nFound;
}

int sciorigin_hide_axis_end_ticks(string strGraph, int nLayer0, int nAxisSide, int bHideBegin, int bHideEnd)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer0);
    if (!gl.IsValid()) return -2;

    vector<int> vnTypes;
    if (bHideBegin) vnTypes.Add(0x10); // SAT_POS_BEGIN | SAT_HIDE
    if (bHideEnd)   vnTypes.Add(0x11); // SAT_POS_END | SAT_HIDE
    int nNeed = vnTypes.GetSize();

    Tree tr1;
    tr1 = gl.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode tnSpec1;
    if (nAxisSide == 0) tnSpec1 = tr1.Root.Axes.X.Specials.BottomSpecials;
    else if (nAxisSide == 2) tnSpec1 = tr1.Root.Axes.Y.Specials.RightSpecials;
    else if (nAxisSide == 3) {
        TreeNode tnZS1 = tr1.Root.GetNode("Axes").GetNode("Z").GetNode("Specials");
        tnSpec1 = tnZS1.GetNode("FrontSpecials");
        if (!tnSpec1.IsValid()) tnSpec1 = tnZS1.GetNode("BottomSpecials");
        if (!tnSpec1.IsValid()) tnSpec1 = tnZS1.FirstNode;
    }
    else tnSpec1 = tr1.Root.Axes.Y.Specials.LeftSpecials;
    if (!tnSpec1) return -3;
    tnSpec1.SpecialCount.nVal = nNeed;
    if (!gl.ApplyFormat(tr1, FALSE, TRUE)) return -4;
    if (nNeed == 0) {
        gp.Refresh(TRUE);
        return 1;
    }

    Tree tr2;
    tr2 = gl.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode tnSpec2;
    if (nAxisSide == 0) tnSpec2 = tr2.Root.Axes.X.Specials.BottomSpecials;
    else if (nAxisSide == 2) tnSpec2 = tr2.Root.Axes.Y.Specials.RightSpecials;
    else if (nAxisSide == 3) {
        TreeNode tnZS2 = tr2.Root.GetNode("Axes").GetNode("Z").GetNode("Specials");
        tnSpec2 = tnZS2.GetNode("FrontSpecials");
        if (!tnSpec2.IsValid()) tnSpec2 = tnZS2.GetNode("BottomSpecials");
        if (!tnSpec2.IsValid()) tnSpec2 = tnZS2.FirstNode;
    }
    else tnSpec2 = tr2.Root.Axes.Y.Specials.LeftSpecials;
    if (!tnSpec2 || !tnSpec2.Specials) return -5;
    int idx = 0;
    foreach (TreeNode tnOne in tnSpec2.Specials.Children)
    {
        if (idx >= nNeed) break;
        if (tnOne.Type) tnOne.Type.nVal = vnTypes[idx];
        if (tnOne.Value) tnOne.Value.dVal = 0.0;
        idx++;
    }
    if (idx < nNeed) return -6;
    BOOL ok = gl.ApplyFormat(tr2, TRUE, TRUE);
    gp.Refresh(TRUE);
    return ok ? 1 : 0;
}

static void _so_set_int_child(TreeNode& parent, LPCSTR name, int val)
{
    if (!parent.IsValid()) return;
    TreeNode ch = parent.GetNode(name);
    if (ch.IsValid()) ch.nVal = val;
}

static void _so_set_dbl_child(TreeNode& parent, LPCSTR name, double val)
{
    if (!parent.IsValid()) return;
    TreeNode ch = parent.GetNode(name);
    if (ch.IsValid()) ch.dVal = val;
}

static void _so_set_str_child(TreeNode& parent, LPCSTR name, LPCSTR val)
{
    if (!parent.IsValid()) return;
    TreeNode ch = parent.GetNode(name);
    if (ch.IsValid()) ch.strVal = val;
}

int sciorigin_style_colorscale(string strGraph, int nLayer0)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer0);
    if (!gl.IsValid()) return -2;
    GraphObject go = gl.GraphObjects("SPECTRUM1");
    if (!go.IsValid()) go = gl.GraphObjects("ColorScale");
    if (!go.IsValid()) return -3;

    double dFace = 0, dFontId = 0, dTkPt = 20, dTitPt = 25, dBold = 1, dInk = 16843009, dBdrW = 1.6;
    double dLeft = 105.0, dTop = 0.0, dH = 100.0, dThick = 130.0, dShowTit = 0, dDec = -1;
    LT_get_var("__so_cs_face", &dFace);
    LT_get_var("__so_cs_fid", &dFontId);
    LT_get_var("__so_cs_tkpt", &dTkPt);
    LT_get_var("__so_cs_titpt", &dTitPt);
    LT_get_var("__so_cs_bold", &dBold);
    LT_get_var("__so_cs_ink", &dInk);
    LT_get_var("__so_cs_bdrw", &dBdrW);
    LT_get_var("__so_cs_left", &dLeft);
    LT_get_var("__so_cs_top", &dTop);
    LT_get_var("__so_cs_h", &dH);
    LT_get_var("__so_cs_thick", &dThick);
    LT_get_var("__so_cs_showtit", &dShowTit);
    LT_get_var("__so_cs_dec", &dDec);
    char szTit[512];
    szTit[0] = '\0';
    LT_get_str("__so_cs_tit$", szTit, 510);

    int nFaceUse = (dFace < 0) ? (int)dFace : (int)(DWORD)dFace;
    if ((int)dFontId > 0)
    {
        int nFromIdx = (int)FontFaceIndex_to_DWORD((int)dFontId);
        if (nFromIdx != 0) nFaceUse = nFromIdx;
    }
    Tree trGl;
    trGl = gl.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    if (trGl.Root.IsValid())
    {
        TreeNode tnYFace = trGl.Root.GetNode("Axes").GetNode("Y").GetNode("Labels").GetNode("LeftLabels").GetNode("Font").GetNode("Face");
        if (!tnYFace.IsValid())
            tnYFace = trGl.Root.GetNode("Axes").GetNode("X").GetNode("Labels").GetNode("BottomLabels").GetNode("Font").GetNode("Face");
        if (tnYFace.IsValid() && tnYFace.nVal != 0) nFaceUse = tnYFace.nVal;
    }

    Tree tr;
    tr = go.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode rt = tr.Root;
    if (!rt.IsValid()) return -4;

    TreeNode tnLay = rt.GetNode("Layout");
    _so_set_int_child(tnLay, "Background", 0);
    _so_set_dbl_child(tnLay, "Thickness", dThick);

    TreeNode tnExt = rt.GetNode("Extends");
    _so_set_int_child(tnExt, "ShowBorder", 1);
    _so_set_int_child(tnExt, "BorderColor", (int)dInk);
    _so_set_dbl_child(tnExt, "BorderWidth", dBdrW);
    _so_set_int_child(tnExt, "HideHeadLevel", 1);
    _so_set_int_child(tnExt, "HideTailLevel", 1);
    _so_set_int_child(tnExt, "LabelsDisplayAuto", ((int)dDec >= 0) ? 0 : 1);
    _so_set_int_child(tnExt, "FollowPgTxtCorrection", 1);
    _so_set_int_child(tnExt, "Position", 3); // 3 = Right ("Top|Bottom|Left|Right")

    TreeNode tnDim = rt.GetNode("Dimension");
    _so_set_int_child(tnDim, "Units", 6); // 6 = % of Linked Layer
    _so_set_dbl_child(tnDim, "Left", dLeft);
    _so_set_dbl_child(tnDim, "Top", dTop);
    _so_set_dbl_child(tnDim, "Height", dH);
    _so_set_dbl_child(tnDim, "PosX", dLeft);
    _so_set_dbl_child(tnDim, "PosY", dTop);

    TreeNode tnNewAxes = rt.GetNode("DimAxes").GetNode("DimAxis2").GetNode("NewAxes");
    if (tnNewAxes.IsValid())
    {
        TreeNode ax1 = tnNewAxes.GetNode("NewAxis1");
        if (ax1.IsValid())
        {
            TreeNode ln1 = ax1.GetNode("Line");
            _so_set_int_child(ln1, "Show", 1);
            _so_set_int_child(ln1, "Color", (int)dInk);
            _so_set_dbl_child(ln1, "Width", dBdrW);
            TreeNode tk1 = ax1.GetNode("Ticks");
            if (tk1.IsValid())
            {
                _so_set_int_child(tk1.GetNode("MajorTicks"), "Type", 2);
                _so_set_int_child(tk1.GetNode("MinorTicks"), "Type", 0);
            }
            TreeNode ml = ax1.GetNode("Labels").GetNode("MajorLabels");
            if (ml.IsValid())
            {
                TreeNode mf = ml.GetNode("Font");
                if (nFaceUse != 0) _so_set_int_child(mf, "Face", nFaceUse);
                _so_set_dbl_child(mf, "Size", dTkPt);
                _so_set_int_child(mf, "Bold", (int)dBold);
                _so_set_int_child(ml, "Color", (int)dInk);
                if ((int)dDec >= 0)
                {
                    _so_set_int_child(ml, "NumericFormat", 0);
                    _so_set_str_child(ml, "CustomFormat", "");
                    TreeNode tnMan = ml.GetNode("ManualDec");
                    if (!tnMan.IsValid()) tnMan = ml.AddNode("ManualDec", 0x05af);
                    tnMan.nVal = 1;
                    TreeNode tnDig = ml.GetNode("DecimalPlaces");
                    if (!tnDig.IsValid()) tnDig = ml.AddNode("DecimalPlaces", 0x05b0);
                    tnDig.nVal = (int)dDec;
                }
            }
            TreeNode tit = ax1.GetNode("Title");
            if (tit.IsValid())
            {
                _so_set_int_child(tit, "Show", (int)dShowTit);
                if ((int)dShowTit && szTit[0] != '\0') _so_set_str_child(tit, "Text", szTit);
                else if (!(int)dShowTit) _so_set_str_child(tit, "Text", "");
                TreeNode tf = tit.GetNode("Font");
                if (nFaceUse != 0) _so_set_int_child(tf, "Face", nFaceUse);
                _so_set_dbl_child(tf, "Size", dTitPt);
                _so_set_int_child(tf, "Bold", (int)dBold);
                _so_set_int_child(tit, "Color", (int)dInk);
                _so_set_dbl_child(tit, "Angle", 90.0);
            }
        }
        TreeNode ax2 = tnNewAxes.GetNode("NewAxis2");
        if (ax2.IsValid())
        {
            TreeNode ln2 = ax2.GetNode("Line");
            _so_set_int_child(ln2, "Show", 1);
            _so_set_int_child(ln2, "Color", (int)dInk);
            _so_set_dbl_child(ln2, "Width", dBdrW);
            TreeNode tk2 = ax2.GetNode("Ticks");
            if (tk2.IsValid())
            {
                _so_set_int_child(tk2.GetNode("MajorTicks"), "Type", 0);
                _so_set_int_child(tk2.GetNode("MinorTicks"), "Type", 0);
            }
            TreeNode ml2 = ax2.GetNode("Labels").GetNode("MajorLabels");
            if (ml2.IsValid())
            {
                TreeNode mf2 = ml2.GetNode("Font");
                if (nFaceUse != 0) _so_set_int_child(mf2, "Face", nFaceUse);
                _so_set_dbl_child(mf2, "Size", dTkPt);
                _so_set_int_child(mf2, "Bold", (int)dBold);
                _so_set_int_child(ml2, "Show", 0);
                _so_set_int_child(ml2, "ShowEx", 0);
            }
            TreeNode tit2 = ax2.GetNode("Title");
            if (tit2.IsValid())
            {
                _so_set_int_child(tit2, "Show", (int)dShowTit);
                if ((int)dShowTit && szTit[0] != '\0') _so_set_str_child(tit2, "Text", szTit);
                else if (!(int)dShowTit) _so_set_str_child(tit2, "Text", "");
                TreeNode tf2 = tit2.GetNode("Font");
                if (nFaceUse != 0) _so_set_int_child(tf2, "Face", nFaceUse);
                _so_set_dbl_child(tf2, "Size", dTitPt);
                _so_set_int_child(tf2, "Bold", (int)dBold);
                _so_set_int_child(tit2, "Color", (int)dInk);
                _so_set_dbl_child(tit2, "Angle", 90.0);
            }
        }
    }
    gl.UpdateThemeIDs(rt);
    BOOL ok = go.ApplyFormat(tr, FALSE, TRUE);
    gp.Refresh(TRUE);
    return ok ? 1 : 0;
}

int sciorigin_grobj_page_pct(string strGraph, int nLayer0, string strObj)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer0);
    if (!gl.IsValid()) return -2;
    GraphObject go = gl.GraphObjects(strObj);
    if (!go.IsValid()) return -3;

    Tree tr;
    tr = go.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode tnDim = tr.Root.GetNode("Dimension");
    if (!tnDim.IsValid()) return -4;
    TreeNode tnU = tnDim.GetNode("Units");
    TreeNode tnX;
    TreeNode tnY;
    if (strObj.CompareNoCase("Legend") == 0 || strObj.CompareNoCase("SPECTRUM1") == 0 || strObj.CompareNoCase("ColorScale") == 0)
    {
        if (strObj.CompareNoCase("Legend") == 0 && tnU.IsValid() && tnU.nVal == UNITS_PAGE && tnDim.GetNode("PosX").IsValid())
            tnX = tnDim.GetNode("PosX");
        else
            tnX = tnDim.GetNode("Left");
        if (!tnX.IsValid()) tnX = tnDim.GetNode("PosX");
        tnY = tnDim.GetNode("Top");
        if (!tnY.IsValid()) tnY = tnDim.GetNode("PosY");
    }
    else
    {
        tnX = tnDim.GetNode("PosX");
        if (!tnX.IsValid()) tnX = tnDim.GetNode("Left");
        tnY = tnDim.GetNode("PosY");
        if (!tnY.IsValid()) tnY = tnDim.GetNode("Top");
    }
    if (!tnU.IsValid() || !tnX.IsValid() || !tnY.IsValid())
    {
        fpoint fptCur(go.X, go.Y);
        fpoint fptPageFallback = go.UnitsConvert(fptCur, UNITS_SCALE, UNITS_PAGE);
        LT_set_var("__so_go_xp", fptPageFallback.x);
        LT_set_var("__so_go_yp", fptPageFallback.y);
        return 1;
    }

    fpoint fptOld(tnX.dVal, tnY.dVal);
    fpoint fptPage = go.UnitsConvert(fptOld, tnU.nVal, UNITS_PAGE);
    LT_set_var("__so_go_xp", fptPage.x);
    LT_set_var("__so_go_yp", fptPage.y);
    return 1;
}

int sciorigin_style_polar_radial(string strGraph, int nLayer0)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer0);
    if (!gl.IsValid()) return -2;

    double dFontId = 0, dTkPt = 20, dBold = 1, dInk = 16843009, dLw = 1.4;
    LT_get_var("__so_pr_fid", &dFontId);
    LT_get_var("__so_pr_tkpt", &dTkPt);
    LT_get_var("__so_pr_bold", &dBold);
    LT_get_var("__so_pr_ink", &dInk);
    LT_get_var("__so_pr_lw", &dLw);

    int nFaceUse = ((int)dFontId > 0) ? (int)FontFaceIndex_to_DWORD((int)dFontId) : 0;
    Tree tr;
    tr = gl.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode rt = tr.Root;
    if (!rt.IsValid()) return -3;

    TreeNode ax1 = rt.GetNode("DimAxes").GetNode("DimAxis2").GetNode("NewAxes").GetNode("NewAxis1");
    if (!ax1.IsValid()) return -4;
    TreeNode pos1 = ax1.GetNode("Position");
    if (pos1.IsValid())
    {
        TreeNode tnOff = pos1.GetNode("Offset");
        if (tnOff.IsValid()) tnOff.dVal = 28.0;
    }
    TreeNode ax2 = rt.GetNode("DimAxes").GetNode("DimAxis2").GetNode("NewAxes").GetNode("NewAxis2");
    if (ax2.IsValid())
    {
        _so_set_int_child(ax2.GetNode("Line"), "Show", 0);
        TreeNode tk2p = ax2.GetNode("Ticks");
        if (tk2p.IsValid())
        {
            _so_set_int_child(tk2p.GetNode("MajorTicks"), "Type", 0);
            _so_set_int_child(tk2p.GetNode("MinorTicks"), "Type", 0);
        }
        TreeNode ml2p = ax2.GetNode("Labels").GetNode("MajorLabels");
        if (ml2p.IsValid())
        {
            _so_set_int_child(ml2p, "Show", 0);
            _so_set_int_child(ml2p, "ShowEx", 0);
        }
    }
    TreeNode ln1 = ax1.GetNode("Line");
    _so_set_int_child(ln1, "Show", 1);
    _so_set_int_child(ln1, "Color", (int)dInk);
    _so_set_dbl_child(ln1, "Width", dLw);
    TreeNode tk1 = ax1.GetNode("Ticks");
    if (tk1.IsValid())
    {
        _so_set_int_child(tk1.GetNode("MajorTicks"), "Type", 1);
        _so_set_int_child(tk1.GetNode("MinorTicks"), "Type", 0);
    }
    TreeNode ml1 = ax1.GetNode("Labels").GetNode("MajorLabels");
    if (ml1.IsValid())
    {
        _so_set_int_child(ml1, "Show", 1);
        _so_set_int_child(ml1, "ShowEx", 1);
        _so_set_int_child(ml1, "Color", (int)dInk);
        TreeNode mf1 = ml1.GetNode("Font");
        if (nFaceUse != 0) _so_set_int_child(mf1, "Face", nFaceUse);
        _so_set_dbl_child(mf1, "Size", dTkPt);
        _so_set_int_child(mf1, "Bold", (int)dBold);
    }
    gl.UpdateThemeIDs(rt);
    BOOL ok = gl.ApplyFormat(tr, FALSE, TRUE);
    gp.Refresh(TRUE);
    return ok ? 1 : 0;
}

int sciorigin_set_axis_ticks_dataset(string strGraph, int nLayer0, int nAxisCode, string strDataset)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer0);
    if (!gl.IsValid()) return -2;

    Tree tr;
    tr = gl.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode rt = tr.Root;
    if (!rt.IsValid()) return -3;
    // Note: In Origin's GraphLayer format tree, Axes.Y.Scale governs BOTH Left (showAxes=1) and Right (showAxes=2) Y axes of the layer.
    TreeNode tnAx = (nAxisCode == 0) ? rt.GetNode("Axes").GetNode("X") : rt.GetNode("Axes").GetNode("Y");
    if (!tnAx.IsValid()) return -4;
    TreeNode tnSc = tnAx.GetNode("Scale");
    if (!tnSc.IsValid() || !tnSc.GetNode("IncrementBy").IsValid() || !tnSc.GetNode("MajorTicksFromDataset").IsValid()) return -5;
    _so_set_int_child(tnSc, "IncrementBy", 2);
    _so_set_str_child(tnSc, "MajorTicksFromDataset", strDataset);
    gl.UpdateThemeIDs(rt);
    BOOL ok = gl.ApplyFormat(tr, FALSE, TRUE);
    gp.Refresh(TRUE);
    return ok ? 1 : 0;
}

int sciorigin_get_axis_ticks_dataset(string strGraph, int nLayer0, int nAxisCode)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer0);
    if (!gl.IsValid()) return -2;

    Tree tr;
    tr = gl.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode rt = tr.Root;
    if (!rt.IsValid()) return -3;
    TreeNode tnAx = (nAxisCode == 0) ? rt.GetNode("Axes").GetNode("X") : rt.GetNode("Axes").GetNode("Y");
    if (!tnAx.IsValid()) return -4;
    TreeNode tnSc = tnAx.GetNode("Scale");
    if (!tnSc.IsValid()) return -5;
    TreeNode tnInc = tnSc.GetNode("IncrementBy");
    TreeNode tnDs = tnSc.GetNode("MajorTicksFromDataset");
    LT_set_var("__so_gtk_inc", tnInc.IsValid() ? (double)tnInc.nVal : -1.0);
    string sDs = tnDs.IsValid() ? tnDs.strVal : "";
    LT_set_str("__so_gtk_ds$", sDs);
    return 1;
}

int sciorigin_set_grobj_page_pct(string strGraph, int nLayer0, string strObj, double dLeftPct, double dPosXPct, double dYPct)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer0);
    if (!gl.IsValid()) return -2;
    GraphObject go = gl.GraphObjects(strObj);
    if (!go.IsValid()) return -3;

    go.Attach = 1;
    Tree tr;
    tr = go.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode rt = tr.Root;
    if (!rt.IsValid()) return -4;
    TreeNode dm = rt.GetNode("Dimension");
    BOOL hasLT = dm.IsValid() && dm.GetNode("Left").IsValid() && dm.GetNode("Top").IsValid();
    BOOL hasPos = dm.IsValid() && dm.GetNode("PosX").IsValid() && dm.GetNode("PosY").IsValid();
    if (!dm.IsValid() || !dm.GetNode("Units").IsValid() || (!hasLT && !hasPos))
    {
        fpoint fptIn(dPosXPct, dYPct);
        fpoint fptScale = go.UnitsConvert(fptIn, UNITS_PAGE, UNITS_SCALE);
        go.X = fptScale.x;
        go.Y = fptScale.y;
        gp.Refresh(TRUE);
        return 1;
    }
    _so_set_int_child(dm, "Units", UNITS_PAGE);
    _so_set_dbl_child(dm, "Left", dLeftPct);
    _so_set_dbl_child(dm, "Top", dYPct);
    _so_set_dbl_child(dm, "PosX", dPosXPct);
    _so_set_dbl_child(dm, "PosY", dYPct);
    gl.UpdateThemeIDs(rt);
    BOOL ok = go.ApplyFormat(tr, FALSE, TRUE);
    gp.Refresh(TRUE);
    return ok ? 1 : 0;
}

int sciorigin_is_2d_cartesian_layer(string strGraph, int nLayer0)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer0);
    if (!gl.IsValid()) return -2;
    Tree tr;
    tr = gl.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode rt = tr.Root;
    if (!rt.IsValid()) return -3;
    if (rt.GetNode("Planes").IsValid() || rt.GetNode("Lighting").IsValid()) return 0;
    if (rt.GetNode("DimAxes").IsValid()) return 0;
    if (rt.GetNode("NewAxes").IsValid()) return 0;
    if (rt.GetNode("Pies").IsValid()) return 0;
    TreeNode tnAxes = rt.GetNode("Axes");
    if (!tnAxes.IsValid()) return 0;
    if (tnAxes.GetNode("Z").IsValid()) return 0;
    if (!tnAxes.GetNode("X").IsValid() || !tnAxes.GetNode("Y").IsValid()) return 0;
    return 1;
}

int sciorigin_set_dataplot_label(string strGraph, int nLayer0, int nPlot0)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer0);
    if (!gl.IsValid()) return -2;
    DataPlot dp = gl.DataPlots(nPlot0);
    if (!dp.IsValid()) return -3;

    double dEn = 1, dForm = 1, dFace = 0, dSz = 18.0, dBold = 1, dCol = 16843009;
    double dHasPs = 0, dPs = 0, dHasPc = 0, dPc = 0, dHasYo = 0, dYo = 0, dHasXo = 0, dXo = 0, dHasAng = 0, dAng = 0;
    LT_get_var("__so_dl_en", &dEn);
    LT_get_var("__so_dl_form", &dForm);
    LT_get_var("__so_dl_face", &dFace);
    LT_get_var("__so_dl_sz", &dSz);
    LT_get_var("__so_dl_bold", &dBold);
    LT_get_var("__so_dl_col", &dCol);
    LT_get_var("__so_dl_has_ps", &dHasPs);
    LT_get_var("__so_dl_ps", &dPs);
    LT_get_var("__so_dl_has_pc", &dHasPc);
    LT_get_var("__so_dl_pc", &dPc);
    LT_get_var("__so_dl_has_yo", &dHasYo);
    LT_get_var("__so_dl_yo", &dYo);
    LT_get_var("__so_dl_has_xo", &dHasXo);
    LT_get_var("__so_dl_xo", &dXo);
    LT_get_var("__so_dl_has_ang", &dHasAng);
    LT_get_var("__so_dl_ang", &dAng);
    char szFmt[512];
    szFmt[0] = '\0';
    LT_get_str("__so_dl_fmt$", szFmt, 510);
    char szColN[256];
    szColN[0] = '\0';
    LT_get_str("__so_dl_coln$", szColN, 254);

    int nForm = (int)dForm;
    Tree tr1;
    tr1 = dp.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode rt1 = tr1.Root;
    if (!rt1.IsValid() || !rt1.GetNode("Label").IsValid())
    {
        Tree trgl;
        trgl = gl.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
        TreeNode rtgl = trgl.Root;
        if (!rtgl.IsValid()) return -4;
        TreeNode tnGrps = rtgl.GetNode("Groups");
        if (!tnGrps.IsValid()) return -5;
        TreeNode tnG1 = tnGrps.FirstNode;
        if (!tnG1.IsValid()) return -5;
        TreeNode lbG = tnG1.GetNode("Label");
        if (!lbG.IsValid()) return -5;

        int nDpCnt = gl.DataPlots.Count();
        int nTargetSz = (nDpCnt > (nPlot0 + 1)) ? nDpCnt : (nPlot0 + 1);

        TreeNode tnEnG = lbG.GetNode("Enable");
        if (tnEnG.IsValid())
        {
            vector<int> vEn;
            vEn = tnEnG.nVals;
            int nNeedEn = (vEn.GetSize() > nTargetSz) ? vEn.GetSize() : nTargetSz;
            while (vEn.GetSize() < nNeedEn) vEn.Add(0);
            vEn[nPlot0] = ((int)dEn) ? 1 : 0;
            tnEnG.nVals = vEn;
        }
        TreeNode tnFmG = lbG.GetNode("Form");
        if (tnFmG.IsValid())
        {
            vector<int> vFm;
            vFm = tnFmG.nVals;
            int nNeedFm = (vFm.GetSize() > nTargetSz) ? vFm.GetSize() : nTargetSz;
            while (vFm.GetSize() < nNeedFm) vFm.Add(0);
            vFm[nPlot0] = ((int)dEn) ? nForm : 0;
            tnFmG.nVals = vFm;
        }
        TreeNode tnFsG = lbG.GetNode("FormatString");
        if (tnFsG.IsValid() && szFmt[0] != '\0')
        {
            vector<string> vFs;
            vFs = tnFsG.strVals;
            int nNeedFs = (vFs.GetSize() > nTargetSz) ? vFs.GetSize() : nTargetSz;
            while (vFs.GetSize() < nNeedFs) vFs.Add("");
            vFs[nPlot0] = szFmt;
            tnFsG.strVals = vFs;
        }
        if ((int)dEn)
        {
            if (nForm == 4 && szColN[0] != '\0') _so_set_str_child(lbG, "ColName", szColN);
            int nFaceG = (dFace < 0) ? (int)dFace : (int)(DWORD)dFace;
            if (nFaceG != 0) _so_set_int_child(lbG, "Face", nFaceG);
            _so_set_dbl_child(lbG, "Size", dSz);
            _so_set_int_child(lbG, "Bold", (int)dBold);
            int nColG = (dCol < 0) ? (int)dCol : (int)(DWORD)dCol;
            _so_set_int_child(lbG, "Color", nColG);
            _so_set_int_child(lbG, "FrameType", 0);
            _so_set_int_child(lbG, "WhiteOut", 0);
            if ((int)dHasPs) _so_set_int_child(lbG, "PosScatter", (int)dPs);
            if ((int)dHasPc)
            {
                _so_set_int_child(lbG, "PosColumn", (int)dPc);
                _so_set_int_child(lbG, "PosBar", (int)dPc);
                _so_set_int_child(lbG, "Position", (int)dPc);
            }
            if ((int)dHasYo)
            {
                _so_set_int_child(lbG, "YOffset", (int)dYo);
                _so_set_int_child(lbG, "OffsetY", (int)dYo);
            }
            if ((int)dHasXo)
            {
                _so_set_int_child(lbG, "XOffset", (int)dXo);
                _so_set_int_child(lbG, "OffsetX", (int)dXo);
            }
            if ((int)dHasAng)
            {
                _so_set_int_child(lbG, "Rotate", (int)dAng);
                _so_set_int_child(lbG, "Angle", (int)dAng);
            }
        }
        gl.UpdateThemeIDs(rtgl);
        BOOL okG = gl.ApplyFormat(trgl, FALSE, TRUE);
        gp.Refresh(TRUE);
        return okG ? 1 : 0;
    }
    TreeNode lb1 = rt1.GetNode("Label");
    if (!lb1.IsValid()) return -5;
    if (!((int)dEn))
    {
        _so_set_int_child(lb1, "Enable", 0);
        gl.UpdateThemeIDs(rt1);
        BOOL ok0 = dp.ApplyFormat(tr1, FALSE, TRUE);
        gp.Refresh(TRUE);
        return ok0 ? 1 : 0;
    }
    _so_set_int_child(lb1, "Enable", 1);
    _so_set_int_child(lb1, "Form", nForm);
    TreeNode tnF3D1 = lb1.GetNode("Form3D");
    if (tnF3D1.IsValid()) tnF3D1.nVal = (nForm == 1) ? 2 : nForm;
    if (nForm == 4 && szColN[0] != '\0') _so_set_str_child(lb1, "ColName", szColN);
    gl.UpdateThemeIDs(rt1);
    dp.ApplyFormat(tr1, FALSE, TRUE);

    Tree tr2;
    tr2 = dp.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode rt2 = tr2.Root;
    if (!rt2.IsValid()) return -6;
    TreeNode lb2 = rt2.GetNode("Label");
    if (!lb2.IsValid()) return -7;
    _so_set_int_child(lb2, "Enable", 1);
    _so_set_int_child(lb2, "Form", nForm);
    TreeNode tnF3D2 = lb2.GetNode("Form3D");
    if (tnF3D2.IsValid()) tnF3D2.nVal = (nForm == 1) ? 2 : nForm;
    if (nForm == 4 && szColN[0] != '\0') _so_set_str_child(lb2, "ColName", szColN);
    if (szFmt[0] != '\0') _so_set_str_child(lb2, "FormatString", szFmt);
    int nFace = (dFace < 0) ? (int)dFace : (int)(DWORD)dFace;
    if (nFace != 0) _so_set_int_child(lb2, "Face", nFace);
    _so_set_dbl_child(lb2, "Size", dSz);
    _so_set_int_child(lb2, "Bold", (int)dBold);
    int nCol = (dCol < 0) ? (int)dCol : (int)(DWORD)dCol;
    _so_set_int_child(lb2, "Color", nCol);
    _so_set_int_child(lb2, "FrameType", 0);
    _so_set_int_child(lb2, "WhiteOut", 0);
    if ((int)dHasPs) _so_set_int_child(lb2, "PosScatter", (int)dPs);
    if ((int)dHasPc)
    {
        _so_set_int_child(lb2, "PosColumn", (int)dPc);
        _so_set_int_child(lb2, "PosBar", (int)dPc);
        _so_set_int_child(lb2, "Position", (int)dPc);
    }
    if ((int)dHasYo)
    {
        _so_set_int_child(lb2, "YOffset", (int)dYo);
        _so_set_int_child(lb2, "OffsetY", (int)dYo);
    }
    if ((int)dHasXo)
    {
        _so_set_int_child(lb2, "XOffset", (int)dXo);
        _so_set_int_child(lb2, "OffsetX", (int)dXo);
    }
    if ((int)dHasAng)
    {
        _so_set_int_child(lb2, "Rotate", (int)dAng);
        _so_set_int_child(lb2, "Angle", (int)dAng);
    }
    gl.UpdateThemeIDs(rt2);
    BOOL ok2 = dp.ApplyFormat(tr2, FALSE, TRUE);
    gp.Refresh(TRUE);
    return ok2 ? 1 : 0;
}

int sciorigin_query_dataplot_label(string strGraph, int nLayer0, int nPlot0)
{
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -1;
    GraphLayer gl = gp.Layers(nLayer0);
    if (!gl.IsValid()) return -2;
    DataPlot dp = gl.DataPlots(nPlot0);
    if (!dp.IsValid()) return -3;

    Tree tr;
    tr = dp.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    TreeNode rt = tr.Root;
    if (!rt.IsValid() || !rt.GetNode("Label").IsValid())
    {
        Tree trgl;
        trgl = gl.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
        TreeNode rtgl = trgl.Root;
        if (!rtgl.IsValid()) return -4;
        TreeNode tnGrps = rtgl.GetNode("Groups");
        if (!tnGrps.IsValid()) return -5;
        TreeNode tnG1 = tnGrps.FirstNode;
        if (!tnG1.IsValid()) return -5;
        TreeNode lbG = tnG1.GetNode("Label");
        if (!lbG.IsValid()) return -5;

        int nEnVal = 0;
        TreeNode tnEnG = lbG.GetNode("Enable");
        if (tnEnG.IsValid())
        {
            vector<int> vEn;
            vEn = tnEnG.nVals;
            if (vEn.GetSize() > nPlot0) nEnVal = vEn[nPlot0];
            else if (vEn.GetSize() > 0) nEnVal = vEn[0];
            else nEnVal = tnEnG.nVal;
        }
        int nFmVal = 0;
        TreeNode tnFmG = lbG.GetNode("Form");
        if (tnFmG.IsValid())
        {
            vector<int> vFm;
            vFm = tnFmG.nVals;
            if (vFm.GetSize() > nPlot0) nFmVal = vFm[nPlot0];
            else if (vFm.GetSize() > 0) nFmVal = vFm[0];
            else nFmVal = tnFmG.nVal;
        }
        string sFmtG = "";
        TreeNode tnFsG = lbG.GetNode("FormatString");
        if (tnFsG.IsValid())
        {
            vector<string> vFs;
            vFs = tnFsG.strVals;
            if (vFs.GetSize() > nPlot0) sFmtG = vFs[nPlot0];
            else if (vFs.GetSize() > 0) sFmtG = vFs[0];
            else sFmtG = tnFsG.strVal;
        }
        TreeNode tnF3G = lbG.GetNode("Form3D");
        TreeNode tnClG = lbG.GetNode("Color");
        TreeNode tnYoG = lbG.GetNode("YOffset");
        if (!tnYoG.IsValid()) tnYoG = lbG.GetNode("OffsetY");

        LT_set_var("__so_ql_en", (double)nEnVal);
        LT_set_var("__so_ql_form", (double)nFmVal);
        LT_set_var("__so_ql_f3d", tnF3G.IsValid() ? (double)tnF3G.nVal : 0.0);
        LT_set_var("__so_ql_col", tnClG.IsValid() ? (double)tnClG.nVal : 0.0);
        LT_set_var("__so_ql_yo", tnYoG.IsValid() ? (double)tnYoG.nVal : 0.0);
        LT_set_str("__so_ql_fmt$", sFmtG);
        return 1;
    }
    TreeNode lb = rt.GetNode("Label");
    if (!lb.IsValid()) return -5;

    TreeNode tnEn = lb.GetNode("Enable");
    TreeNode tnFm = lb.GetNode("Form");
    TreeNode tnF3 = lb.GetNode("Form3D");
    TreeNode tnCl = lb.GetNode("Color");
    TreeNode tnYo = lb.GetNode("YOffset");
    if (!tnYo.IsValid()) tnYo = lb.GetNode("OffsetY");
    TreeNode tnFs = lb.GetNode("FormatString");

    LT_set_var("__so_ql_en", tnEn.IsValid() ? (double)tnEn.nVal : 0.0);
    LT_set_var("__so_ql_form", tnFm.IsValid() ? (double)tnFm.nVal : 0.0);
    LT_set_var("__so_ql_f3d", tnF3.IsValid() ? (double)tnF3.nVal : 0.0);
    LT_set_var("__so_ql_col", tnCl.IsValid() ? (double)tnCl.nVal : 0.0);
    LT_set_var("__so_ql_yo", tnYo.IsValid() ? (double)tnYo.nVal : 0.0);
    string sFmt = tnFs.IsValid() ? tnFs.strVal : "";
    LT_set_str("__so_ql_fmt$", sFmt);
    return 1;
}
"""


def ensure_origin_c_bridge(op: Any) -> bool:
    """Compile and load the narrow session-scoped Origin C helper bridge once per Origin session."""
    key = (id(op), "core")
    if key in _COMPAT_STATE.oc_bridge_state:
        return _COMPAT_STATE.oc_bridge_state[key]

    try:
        fd, tmp_name = tempfile.mkstemp(prefix="sciorigin_oc_bridge_", suffix=".c")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(_ORIGIN_C_BRIDGE_SOURCE)
        _COMPAT_STATE.oc_temp_files.append(tmp_name)
        set_lt_str_safe(op, "__sciorigin_oc_src$", tmp_name)
        rc = lt_float_safe(op, 'run.LoadOC("%(__sciorigin_oc_src$)", 16)')
        try:
            op.lt_exec("del -vs __sciorigin_oc_src$;")
        except Exception:
            pass
        # Unlink temp .c immediately after compilation when safe (reset_session_compat_state cleans any remainder)
        try:
            p_tmp = Path(tmp_name)
            if p_tmp.exists():
                p_tmp.unlink()
            if tmp_name in _COMPAT_STATE.oc_temp_files:
                _COMPAT_STATE.oc_temp_files.remove(tmp_name)
        except OSError:
            pass
        ok = math.isfinite(rc) and int(round(rc)) == 0
        _COMPAT_STATE.oc_bridge_state[key] = ok
        return ok
    except Exception:
        _COMPAT_STATE.oc_bridge_state[key] = False
        return False


def query_dataplot_range_strings(
    op: Any,
    gp_name: str,
    layer_idx_0based: int,
    plot_idx_0based: int,
) -> Dict[str, str]:
    """
    Query exact Origin DataRange strings for `(gp_name, layer_idx_0based, plot_idx_0based)`:
      - `plain`: book/sheet/columns (`[Book]Sheet!(A,B)`)
      - `with_rows`: includes `[r1:r2]` row bounds
      - `non_auto_rows`: includes `[r1:r2]` ONLY when plot has a fixed non-auto row window
    """
    if ensure_origin_c_bridge(op):
        try:
            _set_lt_str_safe(op, "__so_dr_plain$", "")
            _set_lt_str_safe(op, "__so_dr_rows$", "")
            _set_lt_str_safe(op, "__so_dr_nonauto$", "")
            safe_gn = str(gp_name).replace('"', "")
            rc = _lt_float_safe(
                op,
                f'sciorigin_dp_range("{safe_gn}", {int(layer_idx_0based)}, {int(plot_idx_0based)})',
            )
            if math.isfinite(rc) and int(round(rc)) == 1:
                plain = _get_lt_str_safe(op, "__so_dr_plain$").strip()
                with_rows = _get_lt_str_safe(op, "__so_dr_rows$").strip()
                non_auto = _get_lt_str_safe(op, "__so_dr_nonauto$").strip()
                if plain or with_rows:
                    return {
                        "plain": plain or with_rows,
                        "with_rows": with_rows or plain,
                        "non_auto_rows": non_auto,
                        "method": "origin_c",
                    }
        except Exception:
            pass

    # Pure LabTalk fallback
    try:
        p1 = int(plot_idx_0based) + 1
        l1 = int(layer_idx_0based) + 1
        op.lt_exec(
            f'win -a "{gp_name}"; page.active={l1}; '
            f'string __so_lt_r$ = %({p1}, @R);'
        )
        raw_r = _get_lt_str_safe(op, "__so_lt_r$").strip()
        if raw_r and not raw_r.startswith("%"):
            return {
                "plain": raw_r,
                "with_rows": raw_r,
                "non_auto_rows": "",
                "method": "labtalk",
            }
    except Exception:
        pass
    return {"plain": "", "with_rows": "", "non_auto_rows": "", "method": "unavailable"}


def query_project_operations(op: Any) -> List[Dict[str, Any]]:
    """Enumerate Origin Project.Operations (UID, recalc_mode, state, inputs, outputs)."""
    recalc_names = {0: "none", 1: "auto", 2: "manual"}
    state_names = {0: "clean", 1: "dirty", 2: "invalid"}
    if not ensure_origin_c_bridge(op):
        return []
    try:
        _set_lt_str_safe(op, "__so_ops_list$", "")
        rc = _lt_float_safe(op, "sciorigin_enum_operations()")
        if not math.isfinite(rc) or rc < 0:
            return []
        raw = _get_lt_str_safe(op, "__so_ops_list$")
        ops_out: List[Dict[str, Any]] = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split("|", 7)
            if len(parts) < 8:
                continue
            uid = int(parts[0]) if parts[0].isdigit() else 0
            rec_code = int(parts[1]) if parts[1].lstrip("-").isdigit() else -1
            st_code = int(parts[2]) if parts[2].lstrip("-").isdigit() else -1
            ops_out.append(
                {
                    "uid": uid,
                    "recalc_mode": recalc_names.get(rec_code, "unknown"),
                    "recalc_mode_code": rec_code,
                    "state": state_names.get(st_code, "unknown"),
                    "state_code": st_code,
                    "name": parts[3].strip(),
                    "class_name": parts[4].strip(),
                    "description": parts[5].strip(),
                    "inputs": parts[6].strip(),
                    "outputs": parts[7].strip(),
                }
            )
        return ops_out
    except Exception:
        return []


def query_column_cell_formulas(
    op: Any,
    book_name: str,
    sheet_idx_0based: int,
    col_idx_0based: int,
    row_start: int,
    row_end: int,
    wks_obj: Optional[Any] = None,
) -> List[int]:
    """Return 0-based row indices in `[row_start..row_end]` whose cell text starts with `'='`."""
    if row_end < row_start or row_end < 0:
        return []
    if ensure_origin_c_bridge(op):
        try:
            _set_lt_str_safe(op, "__so_cf_rows$", "")
            safe_bn = str(book_name).replace('"', "")
            rc = _lt_float_safe(
                op,
                f'sciorigin_col_cell_formulas("{safe_bn}", {int(sheet_idx_0based)}, '
                f"{int(col_idx_0based)}, {int(row_start)}, {int(row_end)})",
            )
            if math.isfinite(rc) and int(round(rc)) >= 0:
                if int(round(rc)) == 0:
                    return []
                raw = _get_lt_str_safe(op, "__so_cf_rows$").strip()
                return [int(tok) for tok in raw.split(",") if tok.strip().isdigit()]
        except Exception:
            pass

    # Pure COM fallback (bounded to avoid slow loops on huge sheets without OC bridge)
    if wks_obj is not None and hasattr(wks_obj, "GetCell"):
        found: List[int] = []
        cap_end = min(int(row_end), int(row_start) + 2000)
        for r in range(max(0, int(row_start)), cap_end + 1):
            try:
                val = wks_obj.GetCell(r, int(col_idx_0based))
                if isinstance(val, str) and val.lstrip().startswith("="):
                    found.append(r)
                    if len(found) >= 64:
                        break
            except Exception:
                continue
        return found
    return []


def truncate_worksheet_column(
    op: Any,
    book_name: str,
    sheet_idx_0based: int,
    col_idx_0based: int,
    new_len: int,
) -> bool:
    """Clear rows `>= new_len` and set upper bound to `new_len - 1` ONLY on `col_idx_0based` (leaving sibling columns untouched)."""
    if not ensure_origin_c_bridge(op):
        return False
    try:
        safe_bn = str(book_name).replace('"', "")
        rc = _lt_float_safe(
            op,
            f'sciorigin_truncate_col("{safe_bn}", {int(sheet_idx_0based)}, {int(col_idx_0based)}, {int(new_len)})',
        )
        return math.isfinite(rc) and int(round(rc)) == 1
    except Exception:
        return False


def hide_axis_end_tick_labels(
    op: Any,
    graph_name: str,
    layer_idx_0based: int,
    *,
    axis: str = "y",
    hide_begin: bool = False,
    hide_end: bool = False,
) -> bool:
    """
    Hide Begin and/or End tick label on a graph layer axis via Origin native Special Ticks
    (`SAT_POS_BEGIN | SAT_HIDE` / `SAT_POS_END | SAT_HIDE`) to eliminate tick-label overlap at
    touching `gap_mm == 0` panel seams without changing axis limits or tick increments.
    `axis`: `"x"` (BottomSpecials), `"y"` (LeftSpecials), or `"y2"` (RightSpecials).
    """
    if not hide_begin and not hide_end:
        return True
    if not ensure_origin_c_bridge(op):
        return False
    ax_k = str(axis or "y").strip().lower()
    side_code = 0 if ax_k == "x" else (2 if ax_k == "y2" else (3 if ax_k == "z" else 1))
    try:
        safe_gn = str(graph_name).replace('"', "")
        rc = _lt_float_safe(
            op,
            f'sciorigin_hide_axis_end_ticks("{safe_gn}", {int(layer_idx_0based)}, {side_code}, {1 if hide_begin else 0}, {1 if hide_end else 0})',
        )
        return math.isfinite(rc) and int(round(rc)) == 1
    except Exception:
        return False


def style_native_colorscale(
    op: Any,
    graph_name: str,
    layer_idx_0based: int = 0,
    *,
    left_pct_of_layer: float = 105.0,
    top_pct_of_layer: float = 0.0,
    height_pct_of_layer: float = 100.0,
    bar_thickness_pct: float = 130.0,
    tick_pt: float = 20.0,
    title_pt: float = 25.0,
    face_dword: int = 0,
    font_id: int = 0,
    bold_int: int = 1,
    ink_int: int = 16843009,
    border_width: float = 1.6,
    title_rich: str = "",
    dec_places: int = -1,
    gl_fallback: Optional[Any] = None,
) -> bool:
    """
    Style Origin's genuine native `SPECTRUM1` (`ColorScale`) object directly via `GetFormat`/`ApplyFormat`
    (with SWIG `sp.Theme` fallback if Origin C is unavailable), preserving full double-click GUI editability.
    """
    clean_title = (title_rich or "").strip()
    show_tit = 1 if clean_title else 0
    if ensure_origin_c_bridge(op):
        try:
            op.lt_exec(
                f"__so_cs_face={int(face_dword)}; __so_cs_fid={int(font_id)}; __so_cs_tkpt={float(tick_pt):.4f}; "
                f"__so_cs_titpt={float(title_pt):.4f}; __so_cs_bold={int(bold_int)}; "
                f"__so_cs_ink={int(ink_int)}; __so_cs_bdrw={float(border_width):.4f}; "
                f"__so_cs_left={float(left_pct_of_layer):.4f}; __so_cs_top={float(top_pct_of_layer):.4f}; "
                f"__so_cs_h={float(height_pct_of_layer):.4f}; __so_cs_thick={float(bar_thickness_pct):.4f}; "
                f"__so_cs_showtit={show_tit}; __so_cs_dec={int(dec_places)};"
            )
            set_lt_str_safe(op, "__so_cs_tit$", clean_title)
            safe_gn = str(graph_name).replace('"', "")
            rc = lt_float_safe(op, f'sciorigin_style_colorscale("{safe_gn}", {int(layer_idx_0based)})')
            try:
                op.lt_exec(
                    "del -v __so_cs_face; del -v __so_cs_fid; del -v __so_cs_tkpt; del -v __so_cs_titpt; del -v __so_cs_bold; "
                    "del -v __so_cs_ink; del -v __so_cs_bdrw; del -v __so_cs_left; del -v __so_cs_top; "
                    "del -v __so_cs_h; del -v __so_cs_thick; del -v __so_cs_showtit; del -v __so_cs_dec; "
                    "del -vs __so_cs_tit$;"
                )
            except Exception:
                pass
            if math.isfinite(rc) and int(round(rc)) == 1:
                return True
        except Exception:
            pass

    if gl_fallback is not None:
        try:
            sp = gl_fallback.obj.GraphObjects["SPECTRUM1"]
            if sp is not None:
                tr = sp.Theme
                if getattr(tr, "Layout", None) is not None:
                    tr.Layout.SetIntValue(0, "Background")
                    tr.Layout.SetDoubleValue(float(bar_thickness_pct), "Thickness")
                if getattr(tr, "Extends", None) is not None:
                    tr.Extends.SetIntValue(1, "ShowBorder")
                    tr.Extends.SetIntValue(int(ink_int), "BorderColor")
                    tr.Extends.SetDoubleValue(float(border_width), "BorderWidth")
                    tr.Extends.SetIntValue(1, "HideHeadLevel")
                    tr.Extends.SetIntValue(1, "HideTailLevel")
                    tr.Extends.SetIntValue(3, "Position")
                if getattr(tr, "Dimension", None) is not None:
                    tr.Dimension.SetIntValue(6, "Units")
                    tr.Dimension.SetDoubleValue(float(left_pct_of_layer), "Left")
                    tr.Dimension.SetDoubleValue(float(top_pct_of_layer), "Top")
                    tr.Dimension.SetDoubleValue(float(height_pct_of_layer), "Height")
                sp.Theme = tr
                return True
        except Exception:
            pass
    return False


def query_grobj_page_pct(
    op: Any,
    graph_name: str,
    layer_idx_0based: int,
    obj_name: str,
) -> Optional[Tuple[float, float]]:
    """
    Convert any `GraphObject`'s anchor (`PosX`, `PosY`) into Page-% coordinates (`0..100`) via
    Origin C `go.UnitsConvert(fpt, Units, UNITS_PAGE)` without mutating `.attach` or `Dimension.Units`.
    """
    if not ensure_origin_c_bridge(op):
        return None
    try:
        safe_gn = str(graph_name).replace('"', "")
        safe_on = str(obj_name).replace('"', "")
        rc = lt_float_safe(op, f'sciorigin_grobj_page_pct("{safe_gn}", {int(layer_idx_0based)}, "{safe_on}")')
        if not (math.isfinite(rc) and int(round(rc)) == 1):
            return None
        xp = lt_float_safe(op, "__so_go_xp")
        yp = lt_float_safe(op, "__so_go_yp")
        try:
            op.lt_exec("del -v __so_go_xp; del -v __so_go_yp;")
        except Exception:
            pass
        if xp is not None and yp is not None and math.isfinite(xp) and math.isfinite(yp):
            return (float(xp), float(yp))
    except Exception:
        pass
    return None


def style_polar_radial_axis(
    op: Any,
    graph_name: str,
    layer_idx_0based: int = 0,
    *,
    tick_pt: float = 20.0,
    font_id: int = 0,
    bold_int: int = 1,
    ink_int: int = 16843009,
    line_width: float = 1.4,
) -> bool:
    """Enable and style native Polar radial axis ticks & scale labels (`DimAxes.DimAxis2.NewAxes.NewAxis1`)."""
    if not ensure_origin_c_bridge(op):
        return False
    try:
        op.lt_exec(
            f"__so_pr_fid={int(font_id)}; __so_pr_tkpt={float(tick_pt):.4f}; "
            f"__so_pr_bold={int(bold_int)}; __so_pr_ink={int(ink_int)}; __so_pr_lw={float(line_width):.4f};"
        )
        safe_gn = str(graph_name).replace('"', "")
        rc = lt_float_safe(op, f'sciorigin_style_polar_radial("{safe_gn}", {int(layer_idx_0based)})')
        try:
            op.lt_exec("del -v __so_pr_fid; del -v __so_pr_tkpt; del -v __so_pr_bold; del -v __so_pr_ink; del -v __so_pr_lw;")
        except Exception:
            pass
        return bool(math.isfinite(rc) and int(round(rc)) == 1)
    except Exception:
        return False


def set_axis_ticks_dataset(
    op: Any,
    graph_name: str,
    layer_idx_0based: int,
    *,
    axis: str = "y",
    dataset_range: str,
) -> bool:
    """Bind native `Scale.MajorTicksFromDataset` (`IncrementBy=2`) so major ticks stop at `dataset_range`."""
    if not dataset_range or not ensure_origin_c_bridge(op):
        return False
    ax_code = 0 if str(axis).strip().lower() == "x" else 1
    try:
        safe_gn = str(graph_name).replace('"', "")
        set_lt_str_safe(op, "__so_tk_ds$", str(dataset_range))
        rc = lt_float_safe(
            op,
            f'sciorigin_set_axis_ticks_dataset("{safe_gn}", {int(layer_idx_0based)}, {ax_code}, "%(__so_tk_ds$)")',
        )
        try:
            op.lt_exec("del -vs __so_tk_ds$;")
        except Exception:
            pass
        return bool(math.isfinite(rc) and int(round(rc)) == 1)
    except Exception:
        return False


def get_axis_ticks_dataset(
    op: Any,
    graph_name: str,
    layer_idx_0based: int,
    *,
    axis: str = "x",
) -> Optional[Dict[str, Any]]:
    """Read back native `Scale.IncrementBy` and `Scale.MajorTicksFromDataset` from a GraphLayer format tree."""
    if not ensure_origin_c_bridge(op):
        return None
    ax_code = 0 if str(axis).strip().lower() == "x" else 1
    try:
        safe_gn = str(graph_name).replace('"', "")
        set_lt_str_safe(op, "__so_gtk_ds$", "", quiet=True)
        rc = lt_float_safe(
            op,
            f'sciorigin_get_axis_ticks_dataset("{safe_gn}", {int(layer_idx_0based)}, {ax_code})',
        )
        if not (math.isfinite(rc) and int(round(rc)) == 1):
            return None
        inc_by = int(round(lt_float_safe(op, "__so_gtk_inc", -1.0)))
        ds_rng = get_lt_str_safe(op, "__so_gtk_ds$").strip()
        try:
            op.lt_exec("del -v __so_gtk_inc; del -vs __so_gtk_ds$;")
        except Exception:
            pass
        return {"increment_by": inc_by, "dataset_range": ds_rng}
    except Exception:
        return None


def is_2d_cartesian_layer(
    op: Any,
    graph_name: Optional[str] = None,
    layer_idx_0based: int = 0,
) -> bool:
    """
    Determine directly from the target `(graph_name, layer_idx_0based)` Origin C `GraphLayer`
    format tree (with target-activated LabTalk fallback) whether a layer is strictly 2D Cartesian
    (`Axes.X` + `Axes.Y`, no `Planes` / `Lighting` / `Axes.Z` / `DimAxes` / `NewAxes` / `Pies`,
    even when 2D Cartesian axis spines are hidden with `showAxes == 0`).

    Excludes 3D OpenGL (`gl3D`), Ternary (`Axes.Z`), Polar (`DimAxes`), Radar (`NewAxes`),
    and 2D/3D Pie (`Pies`), where `attach=0` evaluates in top-down `[0..1]` Layer-Frame fraction
    rather than bottom-up 2D Cartesian data scale.
    """
    if op is None:
        return False
    safe_gn = str(graph_name or "").replace('"', "").strip()
    lay_idx = max(0, int(layer_idx_0based))
    if safe_gn:
        try:
            op.lt_exec(f'win -o "{safe_gn}" {{ __so_cart_tpl$ = page.info.system.plotting.template$; }};')
            tpl_pre = get_lt_str_safe(op, "__so_cart_tpl$").strip().lower()
            op.lt_exec("del -vs __so_cart_tpl$;")
            if tpl_pre in ("pie", "piecolor", "ternary", "polar", "radar"):
                return False
        except Exception:
            pass
    if safe_gn and ensure_origin_c_bridge(op):
        try:
            rc = lt_float_safe(
                op,
                f'sciorigin_is_2d_cartesian_layer("{safe_gn}", {lay_idx})',
            )
            if rc is not None and math.isfinite(rc) and int(round(rc)) in (0, 1):
                return int(round(rc)) == 1
        except Exception:
            pass
    if safe_gn:
        try:
            op.lt_exec(f'win -a "{safe_gn}"; page.active={lay_idx + 1};')
        except Exception:
            pass
    is3d = lt_float_safe(op, "layer.is3D")
    if is3d is not None and math.isfinite(is3d) and int(round(is3d)) != 0:
        return False
    z_show = lt_float_safe(op, "layer.z.showAxes")
    if z_show is not None and math.isfinite(z_show):
        return False
    x_show = lt_float_safe(op, "layer.x.showAxes")
    y_show = lt_float_safe(op, "layer.y.showAxes")
    if x_show is None or not math.isfinite(x_show) or y_show is None or not math.isfinite(y_show):
        return False
    try:
        op.lt_exec("__so_cart_tpl$ = page.info.system.plotting.template$;")
        tpl_s = get_lt_str_safe(op, "__so_cart_tpl$").strip().lower()
        op.lt_exec("del -vs __so_cart_tpl$;")
        if tpl_s in ("pie", "piecolor", "ternary", "polar", "radar"):
            return False
    except Exception:
        pass
    return True


def set_grobj_page_pct(
    op: Any,
    graph_name: str,
    layer_idx_0based: int,
    obj_name: str,
    x_pct: float,
    y_pct: float,
    *,
    left_pct: Optional[float] = None,
) -> bool:
    """Place a `GraphObject` (such as `Legend`) in exact `UNITS_PAGE` (`0..100%`) coordinates without grid quantization."""
    if not ensure_origin_c_bridge(op):
        return False
    try:
        safe_gn = str(graph_name).replace('"', "")
        safe_on = str(obj_name).replace('"', "")
        lf_use = float(x_pct if left_pct is None else left_pct)
        rc = lt_float_safe(
            op,
            f'sciorigin_set_grobj_page_pct("{safe_gn}", {int(layer_idx_0based)}, "{safe_on}", {lf_use:.4f}, {float(x_pct):.4f}, {float(y_pct):.4f})',
        )
        return bool(math.isfinite(rc) and int(round(rc)) == 1)
    except Exception:
        return False


def _resolve_template_path_strict(
    template_path: str | Path,
    *,
    legacy_path: Optional[str | Path] = None,
    caps: Optional[OriginCapabilities] = None,
) -> Path:
    """Validate template extension, Origin <9.5 `.otpu` legacy rule, existence, and non-empty size."""
    tpl_p = Path(template_path)
    ext = tpl_p.suffix.lower()
    if ext not in (".otpu", ".otp"):
        raise ValueError(
            f"ERR_TEMPLATE_LOAD_FAILED: Unsupported graph template extension {ext!r} for '{tpl_p}'; expected .otpu or .otp."
        )

    leg_p: Optional[Path] = None
    if legacy_path is not None and str(legacy_path).strip():
        leg_p = Path(legacy_path)
        if leg_p.suffix.lower() != ".otp":
            raise ValueError(
                f"ERR_TEMPLATE_LOAD_FAILED: legacy_path must have .otp extension, got {leg_p.suffix!r} for '{leg_p}'."
            )

    c = caps if caps is not None else get_session_capabilities()
    is_legacy_origin = (0.0 < float(c.version_float) < 9.5) or (not c.supports_opju)
    if is_legacy_origin and ext == ".otpu":
        if leg_p is None:
            raise RuntimeError(
                f"ERR_LEGACY_OTPU_UNSUPPORTED: {c.release_name} (< 9.5) cannot open Unicode .otpu template '{tpl_p}'; "
                "supply a .otp file via template.legacy_path."
            )
        if not leg_p.exists() or not leg_p.is_file():
            raise FileNotFoundError(
                f"ERR_ASSET_NOT_FOUND: Legacy .otp template file not found: {leg_p}"
            )
        resolved = leg_p.resolve()
    else:
        if not tpl_p.exists() or not tpl_p.is_file():
            raise FileNotFoundError(
                f"ERR_ASSET_NOT_FOUND: Graph template file not found: {tpl_p}"
            )
        resolved = tpl_p.resolve()

    if resolved.stat().st_size == 0:
        raise RuntimeError(f"ERR_TEMPLATE_LOAD_FAILED: Graph template file is 0 bytes: {resolved}")
    return resolved


def open_graph_template_exact(
    op: Any,
    template_path: Path,
    *,
    lname: str = "",
    legacy_path: Optional[Path] = None,
    caps: Optional[OriginCapabilities] = None,
) -> Any:
    """
    Strictly open a user `.otpu`/`.otp` Graph Template WITHOUT blank `ORIGIN` fallback.
    Raises `FileNotFoundError(ERR_ASSET_NOT_FOUND)` or `RuntimeError(ERR_LEGACY_OTPU_UNSUPPORTED | ERR_TEMPLATE_LOAD_FAILED)`.
    """
    resolved = _resolve_template_path_strict(template_path, legacy_path=legacy_path, caps=caps)
    try:
        gp = op.new_graph(lname=str(lname), template=str(resolved)) if lname else op.new_graph(template=str(resolved))
    except Exception as exc:
        raise RuntimeError(
            f"ERR_TEMPLATE_LOAD_FAILED: Origin failed to create graph from template '{resolved}': {exc}"
        ) from exc

    if gp is None:
        raise RuntimeError(
            f"ERR_TEMPLATE_LOAD_FAILED: Origin returned None for graph template '{resolved}'."
        )
    try:
        n_layers = len(gp)
    except Exception as exc:
        raise RuntimeError(
            f"ERR_TEMPLATE_LOAD_FAILED: Loaded graph page from '{resolved}' is invalid: {exc}"
        ) from exc
    if n_layers == 0:
        raise RuntimeError(
            f"ERR_TEMPLATE_LOAD_FAILED: Graph template '{resolved}' produced a GraphPage with 0 layers."
        )

    if lname:
        try:
            gp.lname = str(lname)
        except Exception:
            pass
    mark_capability_live(
        "template_otpu",
        state="available",
        detail=f"Opened graph template '{resolved.name}' ({resolved.suffix.lower()}) cleanly.",
    )
    return gp


def plot_cloneable_exact(
    op: Any,
    wks: Any,
    template_path: Path,
    *,
    lname: str = "",
    legacy_path: Optional[Path] = None,
    caps: Optional[OriginCapabilities] = None,
) -> Any:
    """
    Plot an active worksheet into a cloneable `.otpu`/`.otp` template via Unicode-safe LabTalk string variable
    `%(sciorigin_tpl$)`, asserting that EXACTLY 1 new GraphPage is created.
    """
    resolved = _resolve_template_path_strict(template_path, legacy_path=legacy_path, caps=caps)
    before = {g.name for g in op.pages("g")}
    _set_lt_str_safe(op, "sciorigin_tpl$", str(resolved))
    try:
        try:
            wb = wks.get_book()
            if wb is not None and hasattr(wb, "activate"):
                wb.activate()
        except Exception:
            pass
        if hasattr(wks, "activate"):
            wks.activate()
        wks.lt_exec('worksheet -pa ? "%(sciorigin_tpl$)"; win -rp %H;')
    except Exception as exc:
        raise RuntimeError(
            f"ERR_TEMPLATE_LOAD_FAILED: Cloneable template execution failed for '{resolved}': {exc}"
        ) from exc
    finally:
        try:
            op.lt_exec("del -vs sciorigin_tpl$;")
        except Exception:
            pass

    after_map = {g.name: g for g in op.pages("g")}
    created = sorted(set(after_map.keys()) - before)
    if len(created) == 0:
        raise RuntimeError(
            f"ERR_CLONEABLE_NO_GRAPH: Cloneable template '{resolved}' did not create any graph page "
            f"from worksheet '{wks}'."
        )
    if len(created) > 1:
        raise RuntimeError(
            f"ERR_CLONEABLE_AMBIGUOUS: Cloneable template '{resolved}' created {len(created)} graph pages "
            f"({created}); expected exactly 1."
        )

    gp = after_map[created[0]]
    if gp is None or len(gp) == 0:
        raise RuntimeError(
            f"ERR_TEMPLATE_LOAD_FAILED: Cloneable template '{resolved}' created invalid/empty graph '{created[0]}'."
        )
    if lname:
        try:
            gp.lname = str(lname)
        except Exception:
            pass
    mark_capability_live(
        "template_otpu",
        state="available",
        detail=f"Opened graph template '{resolved.name}' ({resolved.suffix.lower()}) cleanly.",
    )
    return gp


def apply_graph_theme_file(
    op: Any,
    gp: Any,
    theme_path: Path,
    *,
    caps: Optional[OriginCapabilities] = None,
) -> ThemeReceipt:
    """
    Apply a `.oth` Origin Graph Theme file to `gp` using native `GraphPage.ApplyFormat` (COM or
    session-scoped Origin C bridge) with structured `ThemeReceipt` readback.
    """
    tp = Path(theme_path)
    if tp.suffix.lower() != ".oth":
        raise ValueError(
            f"ERR_THEME_APPLY_FAILED: Theme file must have .oth extension, got {tp.suffix!r} for '{tp}'."
        )
    if not tp.exists() or not tp.is_file():
        raise FileNotFoundError(f"ERR_ASSET_NOT_FOUND: Graph theme file not found: {tp}")
    resolved = tp.resolve()
    if resolved.stat().st_size == 0:
        raise RuntimeError(f"ERR_THEME_APPLY_FAILED: Graph theme file is 0 bytes: {resolved}")

    head_bytes = resolved.read_bytes()[:512]
    if b"<OriginStorage" not in head_bytes and b"<?xml" not in head_bytes:
        raise RuntimeError(
            f"ERR_THEME_APPLY_FAILED: File '{resolved}' is not a valid Origin XML Graph Theme (.oth)."
        )

    theme_hash = _compat_sha256_file(resolved)
    c = caps if caps is not None else get_session_capabilities()
    warns: List[str] = []
    method = ""
    applied = False

    _set_lt_str_safe(op, "sciorigin_oth$", str(resolved))
    try:
        # 1. Direct COM ApplyFormat if exposed by this OriginExt build
        gp_raw = getattr(gp, "obj", None)
        if gp_raw is not None and hasattr(gp_raw, "ApplyFormat"):
            try:
                ok_com = gp_raw.ApplyFormat(str(resolved), True, False, False)
                if bool(ok_com):
                    applied = True
                    method = "com:GraphPage.ApplyFormat"
            except Exception as exc:
                warns.append(f"Direct COM GraphPage.ApplyFormat failed ({exc}); trying Origin C bridge.")

        # 2. Primary native path: Origin C bridge `GraphPage::ApplyFormat`
        if not applied and ensure_origin_c_bridge(op):
            safe_gn = str(gp.name).replace('"', "")
            rc = _lt_float_safe(op, f'sciorigin_apply_graph_theme("{safe_gn}", "%(sciorigin_oth$)")')
            if math.isfinite(rc) and int(round(rc)) in (1, 2):
                applied = True
                method = (
                    "origin_c:GraphPage.ApplyFormat(Tree)"
                    if int(round(rc)) == 1
                    else "origin_c:GraphPage.ApplyFormat(path)"
                )
            else:
                raise RuntimeError(
                    f"ERR_THEME_APPLY_FAILED: Native GraphPage.ApplyFormat returned rc={rc} "
                    f"for theme '{resolved}' on graph '{gp.name}'."
                )

        # 3. Secondary verified fallback ONLY when Origin C bridge could not load on target Origin
        if not applied:
            if c.version_float <= 0.0 or c.version_float >= 9.5:
                before_layers = len(gp)
                op.lt_exec(f'win -a "{gp.name}"; themeApply2g theme:="%(sciorigin_oth$)";')
                if len(gp) != before_layers:
                    raise RuntimeError(
                        f"ERR_THEME_APPLY_FAILED: themeApply2g altered layer count ({before_layers} -> {len(gp)}) on '{gp.name}'."
                    )
                applied = True
                method = "labtalk:themeApply2g"
                w_msg = (
                    f"Origin C ApplyFormat bridge unavailable on {c.release_name}; "
                    f"applied theme '{resolved.name}' via LabTalk themeApply2g."
                )
                warns.append(w_msg)
                record_compat_warning(w_msg)
            else:
                raise RuntimeError(
                    f"ERR_THEME_APPLY_FAILED: Unable to apply .oth theme '{resolved}' on {c.release_name}."
                )
    finally:
        try:
            op.lt_exec("del -vs sciorigin_oth$;")
        except Exception:
            pass

    if not applied:
        raise RuntimeError(
            f"ERR_THEME_APPLY_FAILED: Failed to apply graph theme '{resolved}' to '{gp.name}'."
        )

    mark_capability_live(
        "theme_oth",
        state="available",
        detail=f"Applied .oth graph theme '{resolved.name}' via {method}.",
    )
    return ThemeReceipt(
        theme_path=str(resolved),
        theme_sha256=theme_hash,
        method=method,
        applied=True,
        warnings=tuple(warns),
    )


# ---------------------------------------------------------------------------
# v9.0 Native LayoutPage Composition Bridge (Origin C `#include <Origin.h>` only)
# ---------------------------------------------------------------------------

_COMPOSE_LAYOUT_OC_SOURCE = r"""#include <Origin.h>

int sciorigin_bfs_pages(string strOutFile)
{
    stdioFile ff;
    if (!ff.Open(strOutFile, file::modeCreate | file::modeWrite | file::typeText))
        return -1;
    Folder fRoot = Project.RootFolder;
    vector<string> vsPaths;
    vsPaths.Add(fRoot.GetPath());
    for (int i = 0; i < vsPaths.GetSize(); i++)
    {
        Folder fCur(vsPaths[i]);
        if (!fCur.IsValid()) continue;
        string sFPath = fCur.GetPath();
        foreach (Folder fSub in fCur.Subfolders)
        {
            vsPaths.Add(fSub.GetPath());
        }
        foreach (PageBase pb in fCur.Pages)
        {
            int nType = pb.GetType();
            string sPName = pb.GetName();
            double dPW = 0.0, dPH = 0.0;
            if (nType == 3 || nType == 11)
            {
                Page pg(sPName);
                if (pg.IsValid())
                {
                    pg.LT_get_var("page.width", &dPW);
                    pg.LT_get_var("page.height", &dPH);
                }
            }
            string sLine;
            sLine.Format("%d|%s|%s|%.6f|%.6f\n", nType, sPName, sFPath, dPW, dPH);
            ff.WriteString(sLine);
        }
    }
    ff.Close();
    return 1;
}

int sciorigin_layout_insert_graph(string strLayout, string strGraph, string strObjName, double dLeft, double dTop, double dWidth, double dHeight)
{
    LayoutPage lp(strLayout);
    if (!lp.IsValid()) return -1;
    GraphPage gp(strGraph);
    if (!gp.IsValid()) return -2;
    Layout ly(strLayout);
    if (!ly.IsValid())
        ly = (Layout)lp.Layers(0);
    if (!ly.IsValid()) return -3;

    GraphObject go = ly.InsertGraph(gp, strObjName);
    if (!go.IsValid()) return -4;
    go.Left = (int)(dLeft + 0.5);
    go.Top = (int)(dTop + 0.5);
    go.Width = (int)(dWidth + 0.5);
    go.Height = (int)(dHeight + 0.5);
    return 1;
}

int sciorigin_layout_set_obj_rect(string strLayout, string strObjName, double dLeft, double dTop, double dWidth, double dHeight)
{
    LayoutPage lp(strLayout);
    if (!lp.IsValid()) return -1;
    Layout ly(strLayout);
    if (!ly.IsValid())
        ly = (Layout)lp.Layers(0);
    if (!ly.IsValid()) return -2;
    GraphObject go = ly.GraphObjects(strObjName);
    if (!go.IsValid()) return -3;
    go.Left = (int)(dLeft + 0.5);
    go.Top = (int)(dTop + 0.5);
    go.Width = (int)(dWidth + 0.5);
    go.Height = (int)(dHeight + 0.5);
    return 1;
}

int sciorigin_layout_get_obj_rect(string strLayout, string strObjName, string strOutFile)
{
    LayoutPage lp(strLayout);
    if (!lp.IsValid()) return -1;
    Layout ly(strLayout);
    if (!ly.IsValid())
        ly = (Layout)lp.Layers(0);
    if (!ly.IsValid()) return -2;
    GraphObject go = ly.GraphObjects(strObjName);
    if (!go.IsValid()) return -3;
    stdioFile ff;
    if (!ff.Open(strOutFile, file::modeCreate | file::modeWrite | file::typeText))
        return -4;
    string sLine;
    sLine.Format("%d|%d|%d|%d\n", (int)go.Left, (int)go.Top, (int)go.Width, (int)go.Height);
    ff.WriteString(sLine);
    ff.Close();
    return 1;
}

int sciorigin_layout_bring_to_front(string strLayout, string strObjName)
{
    LayoutPage lp(strLayout);
    if (!lp.IsValid()) return -1;
    Layout ly(strLayout);
    if (!ly.IsValid())
        ly = (Layout)lp.Layers(0);
    if (!ly.IsValid()) return -2;
    GraphObject go = ly.GraphObjects(strObjName);
    if (!go.IsValid()) return -3;
    go.MoveObject(MO_TOP);
    return 1;
}

int sciorigin_layout_finalize_svg_tag(string strLayout, string strOrigObj, string strNewName, string strMeta, double dLeft, double dTop, double dWidth, double dHeight)
{
    LayoutPage lp(strLayout);
    if (!lp.IsValid()) return -1;
    Layout ly(strLayout);
    if (!ly.IsValid())
        ly = (Layout)lp.Layers(0);
    if (!ly.IsValid()) return -2;
    GraphObject go = ly.GraphObjects(strOrigObj);
    if (!go.IsValid()) return -3;
    go.SetName(strNewName);
    go.Attach = 1; // ATTACH_TO_PAGE
    go.Left = (int)(dLeft + 0.5);
    go.Top = (int)(dTop + 0.5);
    go.Width = (int)(dWidth + 0.5);
    go.Height = (int)(dHeight + 0.5);
    go.MoveObject(MO_TOP);
    Tree tr;
    tr = go.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
    tr.Root.Script.strVal = "// " + strMeta;
    go.ApplyFormat(tr, true, true);
    return 1;
}

int sciorigin_layout_dump(string strLayout, string strOutFile)
{
    stdioFile ff;
    if (!ff.Open(strOutFile, file::modeCreate | file::modeWrite | file::typeText))
        return -1;
    LayoutPage lp(strLayout);
    if (!lp.IsValid()) { ff.Close(); return -2; }
    Layout ly(strLayout);
    if (!ly.IsValid())
        ly = (Layout)lp.Layers(0);
    if (!ly.IsValid()) { ff.Close(); return -3; }

    double dU = -99.0, dW = -1.0, dH = -1.0;
    lp.LT_get_var("page.unit", &dU);
    lp.LT_get_var("page.width", &dW);
    lp.LT_get_var("page.height", &dH);

    string sHdr;
    sHdr.Format("PAGE|%s|%d|%.4f|%.4f|%d\n", strLayout, (int)dU, dW, dH, ly.GraphObjects.Count());
    ff.WriteString(sHdr);

    foreach (GraphObject go in ly.GraphObjects)
    {
        int nType = -1;
        string sDet = go.GetObjectType(&nType, TRUE);
        string sObjName = go.GetName();
        int nL = go.Left;
        int nT = go.Top;
        int nW = go.Width;
        int nH = go.Height;
        int nAttach = go.Attach;

        string sLinked = "";
        int bLive = 0;
        if (nType == 18) // GROBJ_TN_LINK
        {
            int iOpen = sDet.ReverseFind('[');
            int iClose = sDet.ReverseFind(']');
            if (iOpen >= 0 && iClose > iOpen + 1)
            {
                sLinked = sDet.Mid(iOpen + 1, iClose - iOpen - 1);
                GraphPage gpChk(sLinked);
                if (gpChk.IsValid() && lp.Contains(gpChk))
                    bLive = 1;
            }
        }

        string sTxt = "";
        int bBold = 0;
        if (nType == 2) // GROBJ_TN_TEXT (NEVER access .Text on GROBJ_TN_LINK / GROBJ_TN_OIMG!)
        {
            string sRaw = go.Text;
            if (sRaw.Find("\\b(") >= 0)
                bBold = 1;
            sTxt = go.DisplayText;
            if (sTxt.IsEmpty())
                sTxt = sRaw;
            sTxt.Replace("|", "/");
            sTxt.Replace("\r", " ");
            sTxt.Replace("\n", "\\n");
        }
        else if (nType == 34 || sObjName.Left(4).CompareNoCase("Tag_") == 0)
        {
            Tree tr;
            tr = go.GetFormat(FPB_ALL, FOB_ALL, TRUE, TRUE);
            string sSc = tr.Root.Script.strVal;
            sSc.TrimLeft();
            if (sSc.Left(2) == "//")
            {
                sSc = sSc.Mid(2);
                sSc.TrimLeft();
            }
            if (sSc.Left(7) == "SCITAG;")
            {
                sTxt = sSc;
                sTxt.Replace("|", "/");
                sTxt.Replace("\r", " ");
                sTxt.Replace("\n", "");
            }
        }

        string sLine;
        sLine.Format("OBJ|%s|%d|%d|%d|%d|%d|%d|%s|%d|%d|%s\n",
            sObjName, nType, nL, nT, nW, nH, nAttach, sLinked, bLive, bBold, sTxt);
        ff.WriteString(sLine);
    }
    ff.Close();
    return 1;
}
"""


def ensure_compose_oc_loaded(op: Any, work_dir: str | Path) -> Path:
    """
    Write & compile the minimal `#include <Origin.h>` Origin C LayoutPage bridge into the
    active Origin session via `run.LoadOC(..., 16)` once per session (`id(op)`) and mark
    `layout_compose` live capability.
    """
    wd = Path(work_dir).resolve()
    wd.mkdir(parents=True, exist_ok=True)
    c_path = wd / "sciorigin_compose_oc_v90.c"
    key = (id(op), "compose_v90")
    if _COMPAT_STATE.oc_bridge_state.get(key) is True:
        if not c_path.exists():
            c_path.write_text(_COMPOSE_LAYOUT_OC_SOURCE, encoding="utf-8")
        mark_capability_live(
            "layout_compose",
            state="available",
            detail="Origin C LayoutPage bridge (#include <Origin.h>) compiled and verified live.",
        )
        return c_path

    if not c_path.exists() or c_path.read_text(encoding="utf-8") != _COMPOSE_LAYOUT_OC_SOURCE:
        c_path.write_text(_COMPOSE_LAYOUT_OC_SOURCE, encoding="utf-8")

    set_lt_str_safe(op, "__so_comp_oc$", str(c_path))
    rc = lt_float_safe(op, 'run.LoadOC("%(__so_comp_oc$)", 16)')
    try:
        op.lt_exec("del -vs __so_comp_oc$;")
    except Exception:
        pass
    if not math.isfinite(rc) or int(round(rc)) != 0:
        _COMPAT_STATE.oc_bridge_state[key] = False
        mark_capability_live(
            "layout_compose",
            state="unavailable",
            detail=f"Origin C LayoutPage bridge failed to compile (LoadOC rc={rc}).",
        )
        raise RuntimeError(
            f"ERR_COMPOSE_CAPABILITY: Failed to compile Origin C LayoutPage bridge (LoadOC rc={rc})."
        )
    _COMPAT_STATE.oc_bridge_state[key] = True
    mark_capability_live(
        "layout_compose",
        state="available",
        detail="Origin C LayoutPage bridge (#include <Origin.h>) compiled and verified live.",
    )
    return c_path


def run_compose_bfs_pages(op: Any, work_dir: str | Path) -> List[Dict[str, Any]]:
    """Return project-wide PE page inventory via Origin C BFS across all folders."""
    wd = Path(work_dir).resolve()
    ensure_compose_oc_loaded(op, wd)
    out_file = wd / "sciorigin_bfs_pages.txt"
    if out_file.exists():
        out_file.unlink()
    _set_lt_str_safe(op, "__so_bfs_out$", str(out_file))
    op.lt_exec("__so_bfs_rc = sciorigin_bfs_pages(__so_bfs_out$);")
    rc = _lt_float_safe(op, "__so_bfs_rc")
    try:
        op.lt_exec("del -vs __so_bfs_out$; del -v __so_bfs_rc;")
    except Exception:
        pass
    if not out_file.exists() or (math.isfinite(rc) and int(round(rc)) != 1):
        raise RuntimeError(
            f"ERR_COMPOSE_IMPORT: Project-wide PE BFS enumeration failed (rc={rc})."
        )
    kind_map = {1: "matrix", 2: "worksheet", 3: "graph", 5: "notes", 11: "layout"}
    rows: List[Dict[str, Any]] = []
    for raw_ln in out_file.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = raw_ln.split("|")
        if len(parts) < 5:
            continue
        try:
            oc_t = int(parts[0])
            pw = float(parts[3])
            ph = float(parts[4])
        except ValueError:
            continue
        rows.append(
            {
                "oc_type": oc_t,
                "kind": kind_map.get(oc_t, f"type_{oc_t}"),
                "name": parts[1].strip(),
                "pe_folder": parts[2].strip() or "/",
                "page_width": pw,
                "page_height": ph,
            }
        )
    rows.sort(key=lambda r: (r["pe_folder"].lower(), r["name"].lower()))
    return rows


def compose_layout_insert_graph(
    op: Any,
    layout_name: str,
    graph_name: str,
    obj_name: str,
    rect_lu: Sequence[int | float],
    work_dir: str | Path,
) -> None:
    """Insert a live-linked GraphPage (`oc_type_id == 18`) onto `layout_name` at exact logical bounds."""
    if len(rect_lu) != 4:
        raise ValueError(f"ERR_COMPOSE_LAYOUT: rect_lu must have 4 elements, got {rect_lu!r}")
    l_v, t_v, w_v, h_v = [float(x) for x in rect_lu]
    ensure_compose_oc_loaded(op, work_dir)
    _set_lt_str_safe(op, "__so_cl_ln$", str(layout_name))
    _set_lt_str_safe(op, "__so_cl_gn$", str(graph_name))
    _set_lt_str_safe(op, "__so_cl_on$", str(obj_name))
    op.lt_exec(
        f"__so_cl_rc = sciorigin_layout_insert_graph(__so_cl_ln$, __so_cl_gn$, __so_cl_on$, "
        f"{l_v:.4f}, {t_v:.4f}, {w_v:.4f}, {h_v:.4f});"
    )
    rc = _lt_float_safe(op, "__so_cl_rc")
    try:
        op.lt_exec("del -vs __so_cl_ln$; del -vs __so_cl_gn$; del -vs __so_cl_on$; del -v __so_cl_rc;")
    except Exception:
        pass
    if not math.isfinite(rc) or int(round(rc)) != 1:
        raise RuntimeError(
            f"ERR_COMPOSE_LAYOUT: Layout::InsertGraph failed for graph '{graph_name}' -> '{layout_name}.{obj_name}' (rc={rc})."
        )


def compose_layout_set_obj_rect(
    op: Any,
    layout_name: str,
    obj_name: str,
    rect_lu: Sequence[int | float],
    work_dir: str | Path,
) -> None:
    """Position and size an existing LayoutPage GraphObject (`CVIMG`, `SVG`, etc.) in exact logical units."""
    if len(rect_lu) != 4:
        raise ValueError(f"ERR_COMPOSE_LAYOUT: rect_lu must have 4 elements, got {rect_lu!r}")
    l_v, t_v, w_v, h_v = [float(x) for x in rect_lu]
    ensure_compose_oc_loaded(op, work_dir)
    _set_lt_str_safe(op, "__so_cl_ln$", str(layout_name))
    _set_lt_str_safe(op, "__so_cl_on$", str(obj_name))
    op.lt_exec(
        f"__so_cl_rc = sciorigin_layout_set_obj_rect(__so_cl_ln$, __so_cl_on$, "
        f"{l_v:.4f}, {t_v:.4f}, {w_v:.4f}, {h_v:.4f});"
    )
    rc = _lt_float_safe(op, "__so_cl_rc")
    try:
        op.lt_exec("del -vs __so_cl_ln$; del -vs __so_cl_on$; del -v __so_cl_rc;")
    except Exception:
        pass
    if not math.isfinite(rc) or int(round(rc)) != 1:
        raise RuntimeError(
            f"ERR_COMPOSE_LAYOUT: Failed to position LayoutPage object '{layout_name}.{obj_name}' (rc={rc})."
        )


def compose_layout_get_obj_rect(
    op: Any,
    layout_name: str,
    obj_name: str,
    work_dir: str | Path,
) -> Tuple[int, int, int, int]:
    """Read natural `(left, top, width, height)` in logical units of a LayoutPage object."""
    wd = Path(work_dir).resolve()
    ensure_compose_oc_loaded(op, wd)
    out_file = wd / f"sciorigin_rect_{re.sub(r'[^A-Za-z0-9_]+', '_', obj_name)}.txt"
    if out_file.exists():
        out_file.unlink()
    _set_lt_str_safe(op, "__so_cl_ln$", str(layout_name))
    _set_lt_str_safe(op, "__so_cl_on$", str(obj_name))
    _set_lt_str_safe(op, "__so_cl_rf$", str(out_file))
    op.lt_exec("__so_cl_rc = sciorigin_layout_get_obj_rect(__so_cl_ln$, __so_cl_on$, __so_cl_rf$);")
    rc = _lt_float_safe(op, "__so_cl_rc")
    try:
        op.lt_exec("del -vs __so_cl_ln$; del -vs __so_cl_on$; del -vs __so_cl_rf$; del -v __so_cl_rc;")
    except Exception:
        pass
    if not out_file.exists() or not math.isfinite(rc) or int(round(rc)) != 1:
        raise RuntimeError(
            f"ERR_COMPOSE_IMAGE: Failed to read bounding box for '{layout_name}.{obj_name}' (rc={rc})."
        )
    parts = out_file.read_text(encoding="utf-8", errors="replace").strip().split("|")
    if len(parts) < 4:
        raise RuntimeError(f"ERR_COMPOSE_IMAGE: Malformed rect dump for '{layout_name}.{obj_name}': {parts!r}")
    return (int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3]))


def compose_layout_dump_raw(
    op: Any,
    layout_name: str,
    work_dir: str | Path,
) -> Dict[str, Any]:
    """Dump raw LayoutPage dimensions and object geometry/links via Origin C."""
    wd = Path(work_dir).resolve()
    ensure_compose_oc_loaded(op, wd)
    out_file = wd / f"sciorigin_ldump_{re.sub(r'[^A-Za-z0-9_]+', '_', layout_name)}.txt"
    if out_file.exists():
        out_file.unlink()
    _set_lt_str_safe(op, "__so_cl_ln$", str(layout_name))
    _set_lt_str_safe(op, "__so_cl_df$", str(out_file))
    op.lt_exec("__so_cl_rc = sciorigin_layout_dump(__so_cl_ln$, __so_cl_df$);")
    rc = _lt_float_safe(op, "__so_cl_rc")
    try:
        op.lt_exec("del -vs __so_cl_ln$; del -vs __so_cl_df$; del -v __so_cl_rc;")
    except Exception:
        pass
    if not out_file.exists() or not math.isfinite(rc) or int(round(rc)) != 1:
        raise RuntimeError(
            f"ERR_COMPOSE_REOPEN: Failed to inspect LayoutPage '{layout_name}' (rc={rc})."
        )

    page_info: Dict[str, Any] = {
        "name": str(layout_name),
        "page_unit": None,
        "width_lu": 0,
        "height_lu": 0,
        "objects": [],
    }
    for raw_ln in out_file.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = raw_ln.split("|")
        if not parts:
            continue
        if parts[0] == "PAGE" and len(parts) >= 6:
            page_info["name"] = parts[1].strip() or str(layout_name)
            page_info["page_unit"] = int(parts[2])
            page_info["width_lu"] = int(round(float(parts[3])))
            page_info["height_lu"] = int(round(float(parts[4])))
        elif parts[0] == "OBJ" and len(parts) >= 12:
            oc_tid = int(parts[2])
            obj_name_s = parts[1].strip()
            txt_raw = "|".join(parts[11:])
            txt_clean = txt_raw.replace("\\n", "\n")
            is_bold_oc: Optional[bool] = bool(int(parts[10])) if oc_tid == 2 else None
            font_oc: Optional[str] = None
            size_oc: Optional[float] = None
            color_oc: Optional[str] = None
            tag_backend: Optional[str] = None

            if txt_clean.startswith("SCITAG;"):
                # Persisted zero-overline vector SVG tag metadata: SCITAG;<text>;<font>;<bold>;<size_pt>;<color>
                t_parts = txt_clean.split(";")
                kind_str = "tag"
                tag_backend = "svg_vector"
                txt_clean = t_parts[1] if len(t_parts) > 1 else ""
                font_oc = t_parts[2] if len(t_parts) > 2 else "Arial"
                is_bold_oc = (t_parts[3] == "1") if len(t_parts) > 3 else True
                try:
                    size_oc = round(float(t_parts[4]), 3) if len(t_parts) > 4 else None
                except ValueError:
                    size_oc = None
                color_oc = t_parts[5] if len(t_parts) > 5 else "#000000"
            elif oc_tid == 18:
                kind_str = "graph"
            elif oc_tid == 2:
                kind_str = "tag"
                tag_backend = "grobj_text"
                m_b = re.fullmatch(r"\\b\((.*)\)", txt_clean.strip())
                if m_b:
                    is_bold_oc = True
                    txt_clean = m_b.group(1)
            else:
                kind_str = "image"

            obj_entry: Dict[str, Any] = {
                "name": obj_name_s,
                "kind": kind_str,
                "oc_type_id": oc_tid,
                "rect_lu": [int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6])],
                "attach": int(parts[7]),
                "linked_graph": parts[8].strip(),
                "live_link": bool(int(parts[9])),
                "bold": is_bold_oc,
                "text": txt_clean,
            }
            if font_oc is not None:
                obj_entry["font"] = font_oc
            if size_oc is not None:
                obj_entry["size_pt"] = size_oc
            if color_oc is not None:
                obj_entry["color"] = color_oc
            if tag_backend is not None:
                obj_entry["tag_backend"] = tag_backend
            page_info["objects"].append(obj_entry)
    return page_info


def compose_layout_bring_to_front(
    op: Any,
    layout_name: str,
    obj_name: str,
    work_dir: str | Path,
) -> None:
    """Raise a LayoutPage GraphObject strictly to top z-order via Origin C `MoveObject(MO_TOP)`."""
    ensure_compose_oc_loaded(op, work_dir)
    _set_lt_str_safe(op, "__so_cl_ln$", str(layout_name))
    _set_lt_str_safe(op, "__so_cl_on$", str(obj_name))
    op.lt_exec("__so_cl_rc = sciorigin_layout_bring_to_front(__so_cl_ln$, __so_cl_on$);")
    rc = _lt_float_safe(op, "__so_cl_rc")
    try:
        op.lt_exec("del -vs __so_cl_ln$; del -vs __so_cl_on$; del -v __so_cl_rc;")
    except Exception:
        pass
    if not math.isfinite(rc) or int(round(rc)) != 1:
        raise RuntimeError(
            f"ERR_COMPOSE_LAYOUT: Failed to bring '{layout_name}.{obj_name}' to front (rc={rc})."
        )


def compose_layout_finalize_svg_tag(
    op: Any,
    layout_name: str,
    orig_obj_name: str,
    new_tag_name: str,
    meta_str: str,
    rect_lu: Sequence[int | float],
    work_dir: str | Path,
) -> None:
    """
    Rename an inserted zero-overline vector SVG tag object (`oc_type_id == 34`), set `attach = 1`
    (`ATTACH_TO_PAGE`), exact logical rect, `MoveObject(MO_TOP)` front z-order, and persist
    harmless comment metadata (`// SCITAG;...`) for lossless readonly reopen verification.
    """
    if len(rect_lu) != 4:
        raise ValueError(f"ERR_COMPOSE_LAYOUT: rect_lu must have 4 elements, got {rect_lu!r}")
    l_v, t_v, w_v, h_v = [float(x) for x in rect_lu]
    ensure_compose_oc_loaded(op, work_dir)
    _set_lt_str_safe(op, "__so_cl_ln$", str(layout_name))
    _set_lt_str_safe(op, "__so_cl_oo$", str(orig_obj_name))
    _set_lt_str_safe(op, "__so_cl_nn$", str(new_tag_name))
    _set_lt_str_safe(op, "__so_cl_mt$", str(meta_str))
    op.lt_exec(
        f"__so_cl_rc = sciorigin_layout_finalize_svg_tag(__so_cl_ln$, __so_cl_oo$, __so_cl_nn$, __so_cl_mt$, "
        f"{l_v:.4f}, {t_v:.4f}, {w_v:.4f}, {h_v:.4f});"
    )
    rc = _lt_float_safe(op, "__so_cl_rc")
    try:
        op.lt_exec("del -vs __so_cl_ln$; del -vs __so_cl_oo$; del -vs __so_cl_nn$; del -vs __so_cl_mt$; del -v __so_cl_rc;")
    except Exception:
        pass
    if not math.isfinite(rc) or int(round(rc)) != 1:
        raise RuntimeError(
            f"ERR_COMPOSE_LAYOUT: Failed to finalize vector SVG tag '{layout_name}.{new_tag_name}' (rc={rc})."
        )


# ---------------------------------------------------------------------------
# v9.5 Live 6-Probe Doctor Verification & Anonymized Compatibility Report
# ---------------------------------------------------------------------------

_COMPAT_PRIVATE_PATH_RE = re.compile(
    r"(?:[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/)"
)


def _detect_text_overline_in_png(png_bytes: bytes) -> Dict[str, Any]:
    """
    Pure Pillow + stdlib pixel check on an exported `GROBJ_TN_TEXT` PNG (`"I   I   I   I   I"` on white canvas).
    Detects Origin COM's spurious continuous horizontal overline bar above separated glyph stems.
    """
    from PIL import Image

    if not png_bytes:
        return {
            "status": "unknown",
            "overline_detected": None,
            "needs_com_text_shield": True,
            "detail": "Exported PNG payload was empty; keeping needs_com_text_shield=True safely.",
        }

    with Image.open(io.BytesIO(png_bytes)) as im_raw:
        gray = im_raw.convert("L")
        w, h = gray.size
        pixels = gray.tobytes()

    if w <= 0 or h <= 0 or len(pixels) != w * h:
        return {
            "status": "unknown",
            "overline_detected": None,
            "needs_com_text_shield": True,
            "detail": "Invalid PNG dimensions; keeping needs_com_text_shield=True safely.",
        }

    dark_thresh = 180
    x0, y0, x1, y1 = w, h, -1, -1
    dark_count = 0
    for y in range(h):
        row_off = y * w
        for x in range(w):
            if pixels[row_off + x] < dark_thresh:
                dark_count += 1
                if x < x0:
                    x0 = x
                if x > x1:
                    x1 = x
                if y < y0:
                    y0 = y
                if y > y1:
                    y1 = y

    ink_w = x1 - x0 + 1
    ink_h = y1 - y0 + 1
    if dark_count < 15 or ink_w < 20 or ink_h < 6:
        return {
            "status": "unknown",
            "overline_detected": None,
            "needs_com_text_shield": True,
            "ink_bbox": [int(x0), int(y0), int(x1), int(y1)] if dark_count > 0 else None,
            "detail": f"Rendered text ink too sparse to classify (dark_px={dark_count}, bbox={ink_w}x{ink_h}); keeping shield enabled.",
        }

    row_covs: List[float] = []
    row_runs: List[float] = []
    for y in range(y0, y1 + 1):
        row_off = y * w
        dark_in_row = 0
        best_run = 0
        cur_run = 0
        gap_allow = 0
        for x in range(x0, x1 + 1):
            if pixels[row_off + x] < dark_thresh:
                dark_in_row += 1
                cur_run += 1 + gap_allow if cur_run > 0 else 1
                gap_allow = 0
                if cur_run > best_run:
                    best_run = cur_run
            else:
                if cur_run > 0 and gap_allow == 0:
                    gap_allow = 1
                else:
                    cur_run = 0
                    gap_allow = 0
        row_covs.append(float(dark_in_row) / float(ink_w))
        row_runs.append(float(best_run) / float(ink_w))

    top_n = min(len(row_covs), max(3, int(round(ink_h * 0.35))))
    body_start = min(len(row_covs) - 1, max(top_n, int(round(ink_h * 0.40))))
    top_runs = row_runs[:top_n]
    top_covs = row_covs[:top_n]
    body_covs = row_covs[body_start:]
    body_runs = row_runs[body_start:]

    best_top_idx = max(range(len(top_runs)), key=lambda i: (top_runs[i], top_covs[i]))
    max_top_run = top_runs[best_top_idx]
    max_top_cov = top_covs[best_top_idx]
    body_covs_sorted = sorted(body_covs) if body_covs else [0.0]
    median_body_cov = body_covs_sorted[len(body_covs_sorted) // 2]
    max_body_run = max(body_runs) if body_runs else 0.0

    gap_search_end = min(len(row_covs), max(body_start + 1, int(round(ink_h * 0.55))))
    has_gap_below_top = any(row_covs[i] <= 0.15 for i in range(best_top_idx + 1, gap_search_end))

    overline = bool(
        (max_top_run >= 0.72 and max_top_cov >= 0.72 and (has_gap_below_top or median_body_cov <= 0.55))
        or (max_top_run >= 0.85 and max_body_run <= 0.55)
    )
    return {
        "status": "pass",
        "overline_detected": overline,
        "needs_com_text_shield": overline,
        "ink_size_px": [int(ink_w), int(ink_h)],
        "max_top_run_ratio": round(float(max_top_run), 3),
        "max_top_cov_ratio": round(float(max_top_cov), 3),
        "median_body_cov_ratio": round(float(median_body_cov), 3),
        "has_gap_below_top": bool(has_gap_below_top),
        "detail": (
            "COM overline detected on GROBJ_TN_TEXT; needs_com_text_shield=True (automatic shield stays enabled)."
            if overline
            else "Zero COM overline detected on GROBJ_TN_TEXT; needs_com_text_shield=False (shield can be bypassed safely)."
        ),
    }


def _safe_teardown_probe_op(
    op: Any,
    *,
    owned_pids: Optional[Set[int]] = None,
    drain_timeout_sec: float = 5.0,
) -> None:
    """Close only the COM handle opened by live doctor probes; never terminates existing Origin64.exe processes."""
    if op is None:
        return
    po_obj = getattr(op, "po", None)
    if po_obj is not None and not bool(po_obj):
        return
    try:
        if hasattr(op, "new"):
            op.new()
    except Exception:
        pass
    try:
        if hasattr(op, "exit"):
            op.exit()
    except Exception:
        pass
    if po_obj is not None and getattr(po_obj, "_app", None) is not None:
        try:
            po_obj._app = None
        except Exception:
            pass
    if owned_pids and drain_timeout_sec > 0.0:
        deadline = time.monotonic() + float(drain_timeout_sec)
        while time.monotonic() < deadline:
            try:
                live = set(list_origin_process_pids())
            except Exception:
                break
            if not (live & set(owned_pids)):
                break
            time.sleep(0.1)


def _probe_live_save_opju(op: Any, tmp_dir: Path, caps: OriginCapabilities) -> Dict[str, Any]:
    opju_path = tmp_dir / "doctor_probe_save.opju"
    try:
        if opju_path.exists():
            opju_path.unlink()
        op.new()
        wks = op.new_sheet("w")
        wks.from_list(0, [1.0, 2.0, 3.0], "X")
        wks.from_list(1, [2.0, 4.0, 6.0], "Y")
        gp = safe_new_graph(op, template="ORIGIN", lname="DocProbeOpju", caps=caps)
        gl = gp[0]
        gl.add_plot(wks, coly=1, colx=0, type="l")
        op.save(str(opju_path))
        op.new()
        if not opju_path.is_file() or opju_path.stat().st_size <= 0:
            mark_capability_live("save_opju", state="unavailable", detail="save_opju probe produced no file.")
            return {
                "status": "fail",
                "header_ok": False,
                "size_bytes": 0,
                "detail": "op.save() did not produce a non-empty .opju file.",
            }
        raw_head = opju_path.read_bytes()[:64]
        header_ok = b"CPYUA" in raw_head
        sz = int(opju_path.stat().st_size)
        if header_ok:
            mark_capability_live(
                "save_opju",
                state="available",
                detail=f"Verified live .opju save with CPYUA Unicode header ({sz} B).",
            )
            return {
                "status": "pass",
                "header_ok": True,
                "size_bytes": sz,
                "detail": f"Saved .opju verified with CPYUA header ({sz} bytes).",
            }
        mark_capability_live(
            "save_opju",
            state="unavailable",
            detail="Saved .opju file missing CPYUA header.",
        )
        return {
            "status": "fail",
            "header_ok": False,
            "size_bytes": sz,
            "detail": "Saved file did not contain expected CPYUA Unicode .opju header.",
        }
    except Exception as exc:
        mark_capability_live("save_opju", state="unavailable", detail=f"save_opju probe failed: {exc}")
        return {
            "status": "fail",
            "header_ok": False,
            "size_bytes": 0,
            "detail": f"save_opju probe error: {exc}",
        }
    finally:
        try:
            op.new()
        except Exception:
            pass


def _probe_live_origin_c_bridge(op: Any) -> Dict[str, Any]:
    try:
        _COMPAT_STATE.oc_bridge_state.pop((id(op), "core"), None)
        compiled = bool(ensure_origin_c_bridge(op))
        if not compiled:
            return {
                "status": "fail",
                "compiled": False,
                "executed": False,
                "detail": "ensure_origin_c_bridge(op) failed to compile Origin C bridge.",
            }
        rc = lt_float_safe(op, "sciorigin_enum_operations()")
        try:
            op.lt_exec("del -vs __so_ops_list$;")
        except Exception:
            pass
        executed = math.isfinite(rc) and int(round(rc)) >= 0
        if executed:
            return {
                "status": "pass",
                "compiled": True,
                "executed": True,
                "detail": f"Origin C bridge compiled and executed cleanly (ops={int(round(rc))}).",
            }
        return {
            "status": "fail",
            "compiled": True,
            "executed": False,
            "detail": f"Origin C bridge compiled but runtime call returned unexpected rc={rc}.",
        }
    except Exception as exc:
        return {
            "status": "fail",
            "compiled": False,
            "executed": False,
            "detail": f"origin_c_bridge probe error: {exc}",
        }


def _probe_live_com_text_overline(op: Any, tmp_dir: Path, caps: OriginCapabilities) -> Dict[str, Any]:
    if importlib.util.find_spec("PIL") is None:
        return {
            "status": "unknown",
            "overline_detected": None,
            "needs_com_text_shield": True,
            "detail": "Pillow (PIL) is not installed; skipping PNG pixel inspection and keeping needs_com_text_shield=True safely.",
        }
    try:
        op.new()
        gp = safe_new_graph(op, template="ORIGIN", lname="DocProbeOvl", caps=caps)
        safe_set_page_inches(gp, 4.0, 2.0)
        gl = gp[0]
        destroy_layer_graph_objects(gl, names=("XB", "YL", "YR", "XT", "Legend"))
        gn = str(getattr(gp, "name", "") or "DocProbeOvl")
        op.lt_exec(
            f'win -a "{gn}"; page.active=1; '
            "layer.x.showAxes=0; layer.y.showAxes=0; layer.x2.showAxes=0; layer.y2.showAxes=0; "
            "layer.x.showLabels=0; layer.y.showLabels=0; "
            "layer.x.ticks=0; layer.y.ticks=0; layer.x2.ticks=0; layer.y2.ticks=0; "
            "layer.x.grid.show=0; layer.y.grid.show=0; layer.clip=0; "
            'label -s -n DocOvl "I   I   I   I   I"; '
            "DocOvl.attach=1; DocOvl.x=0.20; DocOvl.y=0.45; "
            "DocOvl.box=0; DocOvl.background=0; DocOvl.fsize=28; DocOvl.color=color(1); "
            "doc -uw;"
        )
        exp = safe_expgraph_tif_and_png(
            op,
            gp,
            tmp_dir,
            "doctor_probe_overline",
            width_in=4.0,
            tif_dpi=150,
            margin_mode=2,
            export_tif=False,
            export_png=True,
            caps=caps,
            record_receipt=False,
            enforce_rgb_tif=False,
        )
        png_str = str((exp or {}).get("png") or "")
        png_path = Path(png_str) if png_str else (tmp_dir / "doctor_probe_overline.png")
        if not png_path.is_file() or png_path.stat().st_size <= 0:
            return {
                "status": "fail",
                "overline_detected": None,
                "needs_com_text_shield": True,
                "detail": "Failed to export PNG for COM text overline probe; keeping needs_com_text_shield=True safely.",
            }
        return _detect_text_overline_in_png(png_path.read_bytes())
    except Exception as exc:
        return {
            "status": "fail",
            "overline_detected": None,
            "needs_com_text_shield": True,
            "detail": f"com_text_overline probe error ({exc}); keeping needs_com_text_shield=True safely.",
        }
    finally:
        try:
            op.new()
        except Exception:
            pass


def _probe_live_theme_gradient(op: Any, caps: OriginCapabilities) -> Dict[str, Any]:
    try:
        op.new()
        wks = op.new_sheet("w")
        wks.from_list(0, [1.0, 2.0], "Cat")
        wks.from_list(1, [3.0, 5.0], "Val")
        gp = safe_new_graph(op, template="COLUMN", lname="DocProbeBar", caps=caps)
        gl = gp[0]
        p = gl.add_plot(wks, coly=1, colx=0, type="c")
        dp_obj = getattr(p, "obj", None)
        if dp_obj is None or not hasattr(dp_obj, "Theme"):
            dp_obj = p
        tr = getattr(dp_obj, "Theme", None)
        pat = getattr(tr, "Pattern", None) if tr is not None else None
        fill = getattr(pat, "Fill", None) if pat is not None else None
        theme_ok = False
        if tr is not None and fill is not None and hasattr(fill, "SetIntValue"):
            fill.SetIntValue(1, "ShadingMode")
            dp_obj.Theme = tr
            theme_ok = True
        gp_raw = getattr(gp, "obj", None)
        has_apply_fmt = bool(
            (gp_raw is not None and hasattr(gp_raw, "ApplyFormat"))
            or _COMPAT_STATE.oc_bridge_state.get((id(op), "core")) is True
        )
        if theme_ok:
            mark_capability_live(
                "theme_oth",
                state="available",
                detail=f"Verified DataPlot Theme gradient commit (ApplyFormat={'available' if has_apply_fmt else 'bridge_only'}).",
            )
            return {
                "status": "pass",
                "theme_treenode_ok": True,
                "apply_format_available": has_apply_fmt,
                "detail": f"Bar plot Theme TreeNode gradient verified (ApplyFormat={has_apply_fmt}).",
            }
        mark_capability_live(
            "theme_oth",
            state="unavailable",
            detail="Bar plot Theme/Pattern/Fill TreeNode API unavailable.",
        )
        return {
            "status": "fail",
            "theme_treenode_ok": False,
            "apply_format_available": has_apply_fmt,
            "detail": "DataPlot Theme.Pattern.Fill.SetIntValue unavailable on bar plot.",
        }
    except Exception as exc:
        mark_capability_live("theme_oth", state="unavailable", detail=f"theme_gradient probe failed: {exc}")
        return {
            "status": "fail",
            "theme_treenode_ok": False,
            "apply_format_available": False,
            "detail": f"theme_gradient probe error: {exc}",
        }
    finally:
        try:
            op.new()
        except Exception:
            pass


def _probe_live_layout_compose(op: Any, tmp_dir: Path) -> Dict[str, Any]:
    try:
        op.new()
        _COMPAT_STATE.oc_bridge_state.pop((id(op), "compose_v90"), None)
        oc_dir = tmp_dir / "compose_oc"
        ensure_compose_oc_loaded(op, oc_dir)
        op.lt_exec('win -t layout Layout "DocProbeLay";')
        lay_name = get_lt_str_safe(op, "%H").strip()
        if not lay_name:
            mark_capability_live(
                "layout_compose",
                state="unavailable",
                detail="LayoutPage creation returned empty active window name.",
            )
            return {
                "status": "fail",
                "compose_oc_loaded": True,
                "layout_created": False,
                "detail": "compose_oc loaded, but LayoutPage creation returned empty %H.",
            }
        mark_capability_live(
            "layout_compose",
            state="available",
            detail="Verified LayoutPage creation and compose_oc Origin C bridge live.",
        )
        return {
            "status": "pass",
            "compose_oc_loaded": True,
            "layout_created": True,
            "detail": "LayoutPage creation and compose_oc bridge verified cleanly.",
        }
    except Exception as exc:
        mark_capability_live(
            "layout_compose",
            state="unavailable",
            detail=f"layout_compose probe failed: {exc}",
        )
        return {
            "status": "fail",
            "compose_oc_loaded": False,
            "layout_created": False,
            "detail": f"layout_compose probe error: {exc}",
        }
    finally:
        try:
            op.new()
        except Exception:
            pass


def _probe_live_export_lzw_tiff_pdf(op: Any, tmp_dir: Path, caps: OriginCapabilities) -> Dict[str, Any]:
    tif_ok = False
    tif_mode = ""
    tif_comp = ""
    pdf_ok = False
    has_pil = importlib.util.find_spec("PIL") is not None
    try:
        op.new()
        wks = op.new_sheet("w")
        wks.from_list(0, [1.0, 2.0, 3.0], "X")
        wks.from_list(1, [2.0, 3.5, 5.0], "Y")
        gp = safe_new_graph(op, template="ORIGIN", lname="DocProbeExp", caps=caps)
        gl = gp[0]
        gl.add_plot(wks, coly=1, colx=0, type="l")
        safe_set_page_inches(gp, 3.0, 2.0)

        tif_path: Optional[Path] = None
        if has_pil:
            exp_tif = safe_expgraph_tif_and_png(
                op,
                gp,
                tmp_dir,
                "doctor_probe_export",
                width_in=2.0,
                tif_dpi=150,
                margin_mode=2,
                export_tif=True,
                tif_compression="lzw",
                export_png=False,
                caps=caps,
                record_receipt=False,
                enforce_rgb_tif=True,
            )
            tif_str = str((exp_tif or {}).get("tif") or "")
            tif_path = Path(tif_str) if tif_str else (tmp_dir / "doctor_probe_export.tif")
            if tif_path.is_file() and tif_path.stat().st_size > 0:
                from PIL import Image

                with Image.open(io.BytesIO(tif_path.read_bytes())) as im_t:
                    tif_mode = str(im_t.mode)
                    tif_comp = str(im_t.info.get("compression") or "")
                tif_ok = (tif_mode == "RGB") and ("lzw" in tif_comp.lower())
        else:
            gn = str(getattr(gp, "name", "") or "DocProbeExp")
            with bound_origin_export_dir(op, tmp_dir):
                op.lt_exec(
                    f'win -a "{gn}"; '
                    'expGraph type:=tif filename:="doctor_probe_export" path:="%(__so_exp_dir$)" overwrite:=replace '
                    'tr.Margin:=2 tr1.Unit:=0 tr1.Width:=2 tr2.TIF.dotsperinch:=150 tr2.TIF.compression:=LZW -sw;'
                )
            tif_path = tmp_dir / "doctor_probe_export.tif"
            if tif_path.is_file() and tif_path.stat().st_size > 4:
                magic = tif_path.read_bytes()[:4]
                tif_ok = magic in (b"II*\x00", b"MM\x00*")
                tif_mode = "unverified_no_pil"
                tif_comp = "unverified_no_pil"

        pdf_str = safe_expgraph_pdf(
            op,
            gp,
            tmp_dir,
            "doctor_probe_export",
            width_in=2.0,
            margin_mode=2,
            caps=caps,
            record_receipt=False,
        )
        pdf_path = Path(pdf_str) if pdf_str else (tmp_dir / "doctor_probe_export.pdf")
        if pdf_path.is_file() and pdf_path.stat().st_size > 16:
            pdf_raw = pdf_path.read_bytes()
            pdf_ok = pdf_raw.startswith(b"%PDF-") and (b"%%EOF" in pdf_raw[-1024:])

        both_ok = bool(tif_ok and pdf_ok)
        mark_capability_live(
            "tiff_lzw",
            state="available" if tif_ok else "unavailable",
            detail=f"Live TIFF export checked (mode={tif_mode}, compression={tif_comp}, pdf_ok={pdf_ok}).",
        )
        return {
            "status": "pass" if both_ok else "fail",
            "tiff_ok": bool(tif_ok),
            "tiff_mode": tif_mode,
            "tiff_compression": tif_comp,
            "pdf_ok": bool(pdf_ok),
            "detail": (
                f"Verified 24-bit {tif_mode} {tif_comp} TIFF and %PDF-/%%EOF vector PDF."
                if both_ok
                else f"Export verification incomplete (tiff_ok={tif_ok}, mode={tif_mode}, comp={tif_comp}, pdf_ok={pdf_ok})."
            ),
        }
    except Exception as exc:
        mark_capability_live("tiff_lzw", state="unavailable", detail=f"export_lzw_tiff_pdf probe failed: {exc}")
        return {
            "status": "fail",
            "tiff_ok": bool(tif_ok),
            "tiff_mode": tif_mode,
            "tiff_compression": tif_comp,
            "pdf_ok": bool(pdf_ok),
            "detail": f"export_lzw_tiff_pdf probe error: {exc}",
        }
    finally:
        try:
            op.new()
        except Exception:
            pass


def _build_anonymized_compat_report(result: Dict[str, Any]) -> Dict[str, Any]:
    """
    Build a strictly anonymized compatibility report with ZERO user paths, hostnames, or usernames.
    Only includes Origin release/version/edition/ui_language, originpro/python versions, 6 probe statuses,
    and `needs_com_text_shield`.
    """
    caps = result.get("capabilities") if isinstance(result.get("capabilities"), dict) else {}
    raw_probes = result.get("probes") if isinstance(result.get("probes"), dict) else {}

    safe_probe_fields = {
        "save_opju": ("status", "header_ok"),
        "origin_c_bridge": ("status", "compiled", "executed"),
        "com_text_overline": ("status", "overline_detected", "needs_com_text_shield"),
        "theme_gradient": ("status", "theme_treenode_ok", "apply_format_available"),
        "layout_compose": ("status", "compose_oc_loaded", "layout_created"),
        "export_lzw_tiff_pdf": ("status", "tiff_ok", "tiff_mode", "tiff_compression", "pdf_ok"),
    }
    clean_probes: Dict[str, Dict[str, Any]] = {}
    for pname, allowed_keys in safe_probe_fields.items():
        pdata = raw_probes.get(pname) if isinstance(raw_probes.get(pname), dict) else {}
        entry: Dict[str, Any] = {}
        for ak in allowed_keys:
            val = pdata.get(ak)
            if isinstance(val, str):
                val = _COMPAT_PRIVATE_PATH_RE.sub("<redacted>", val)
            entry[ak] = val if ak in pdata else ("unknown" if ak == "status" else None)
        clean_probes[pname] = entry

    def _clean_str(val: Any) -> str:
        s = str(val or "").strip()
        return _COMPAT_PRIVATE_PATH_RE.sub("<redacted>", s)

    return {
        "schema_version": 1,
        "report_type": "originsci_anonymized_compat_report",
        "generated_at_utc": _clean_str(result.get("probed_at_utc") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
        "platform": _clean_str(result.get("platform") or sys.platform),
        "python_version": ".".join(str(x) for x in sys.version_info[:3]),
        "origin_release": _clean_str(caps.get("release_name")),
        "version_float": round(float(caps.get("version_float") or 0.0), 4),
        "tier": _clean_str(caps.get("tier")),
        "edition": _clean_str(caps.get("edition")),
        "ui_language": _clean_str(caps.get("ui_language")),
        "originpro_version": _clean_str(result.get("originpro_version")),
        "originext_version": _clean_str(result.get("originext_version")),
        "verification_status": _clean_str(caps.get("verification_status")),
        "needs_com_text_shield": bool(result.get("needs_com_text_shield", True)),
        "passed_probes": int(result.get("passed_probes") or 0),
        "total_probes": int(result.get("total_probes") or 6),
        "probes": clean_probes,
    }


def _write_anonymized_report_file(report_path: Union[str, Path], report: Dict[str, Any]) -> str:
    rp = Path(report_path).expanduser().resolve()
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(rp)


def run_live_doctor_probes(
    op_factory: Optional[Callable[[], Any]] = None,
    *,
    report_path: Optional[Union[str, Path]] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Execute 6 lightweight atomic OriginPro live probes (`save_opju`, `origin_c_bridge`,
    `com_text_overline`, `theme_gradient`, `layout_compose`, `export_lzw_tiff_pdf`),
    persist the local capability profile cache, and optionally write an anonymized report JSON.
    """
    static_info = detect_installed_origins()
    static_caps = static_info.get("capabilities") or {}
    static_exe = str(static_info.get("active_com_server") or "").strip()
    static_vf = float(static_caps.get("version_float") or 0.0)
    static_op_ver = str(static_info.get("originpro_version") or "").strip()

    # Fast cache hit when not forced and static identity is populated
    if (not force_refresh) and (static_vf > 0.0 or static_exe):
        cached = load_cached_live_profile(
            com_exe=static_exe,
            version_float=static_vf,
            originpro_version=static_op_ver,
        )
        if isinstance(cached, dict) and isinstance(cached.get("probes"), dict):
            probes_c = dict(cached["probes"])
            passed_c = sum(1 for p in probes_c.values() if isinstance(p, dict) and p.get("status") == "pass")
            needs_shield_c = bool(cached.get("needs_com_text_shield", True))
            result_cached = dict(static_info)
            result_cached.update(
                {
                    "status": "ok" if cached.get("verification_status") == "live_verified" else "partial",
                    "probe_mode": "live_cached",
                    "live_session_executed": False,
                    "from_cache": True,
                    "probed_at_utc": str(cached.get("probed_at_utc") or ""),
                    "cache_key": str(cached.get("cache_key") or _make_live_profile_cache_key(static_exe, static_vf, static_op_ver)),
                    "cache_path": str(_resolve_live_profile_cache_path()),
                    "needs_com_text_shield": needs_shield_c,
                    "probes": probes_c,
                    "passed_probes": passed_c,
                    "total_probes": 6,
                }
            )
            anon_c = _build_anonymized_compat_report(result_cached)
            result_cached["anonymized_report"] = anon_c
            result_cached["report_path"] = (
                _write_anonymized_report_file(report_path, anon_c) if report_path is not None else None
            )
            return result_cached

    op: Any = None
    cm_handle: Any = None
    owned_com_session = False
    probe_owned_pids: Set[int] = set()
    probe_uff_guard: Optional["OriginUffHygieneGuard"] = None
    probe_wd: Optional["OriginModalWatchdog"] = None
    diagnostics_extra: List[Dict[str, Any]] = []

    try:
        if op_factory is not None:
            created = op_factory()
            if hasattr(created, "__enter__") and hasattr(created, "__exit__") and not hasattr(created, "lt_exec"):
                cm_handle = created
                op = cm_handle.__enter__()
            else:
                op = created
        else:
            probe_uff_guard = OriginUffHygieneGuard()
            inv_before_probe = inspect_origin_process_inventory()
            probe_uff_guard.capture_before(pre_inventory=inv_before_probe)
            import originpro as op_mod

            op = op_mod
            owned_com_session = True
            op.set_show(False)
            op.new()
            if inv_before_probe.status == "complete":
                inv_after_probe = inspect_origin_process_inventory()
                if inv_after_probe.status == "complete":
                    probe_owned_pids = inv_after_probe.pids - inv_before_probe.pids
                    if len(probe_owned_pids) > 1:
                        # Ambiguous concurrent GUI launch inside launch window: do not claim terminable ownership
                        probe_uff_guard.mark_foreign_origin_seen()
                        probe_owned_pids = set()
                else:
                    probe_uff_guard.mark_foreign_origin_seen()
                    probe_owned_pids = set()
            else:
                probe_uff_guard.mark_foreign_origin_seen()
                probe_owned_pids = set()
            if probe_owned_pids:
                probe_cts: Dict[int, int] = {
                    int(p.pid): int(p.creation_time_100ns)
                    for p in inv_after_probe.processes
                    if int(p.pid) in probe_owned_pids and p.creation_time_100ns is not None
                }
                if os.name == "nt" and any(int(p) not in probe_cts for p in probe_owned_pids):
                    probe_uff_guard.mark_foreign_origin_seen()
                probe_wd = OriginModalWatchdog(probe_owned_pids, owned_creation_times=probe_cts).start()
            else:
                probe_uff_guard.mark_foreign_origin_seen()
    except Exception as exc:
        if owned_com_session:
            _safe_teardown_probe_op(op, owned_pids=probe_owned_pids)
        if probe_wd is not None:
            try:
                probe_wd.stop()
            except Exception:
                pass
        probe_foreign_err = bool(getattr(probe_wd, "foreign_origin_seen", False))
        if probe_uff_guard is not None:
            probe_uff_guard.restore_after(foreign_origin_seen=probe_foreign_err)
        diag = format_origin_failure_report(exc, stage="doctor_live", operation="open_origin_session")
        diagnostics_extra.append(diag.to_dict())
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        empty_probes = {
            name: {"status": "skipped", "detail": f"Origin session unavailable: {exc}"}
            for name in (
                "save_opju",
                "origin_c_bridge",
                "com_text_overline",
                "theme_gradient",
                "layout_compose",
                "export_lzw_tiff_pdf",
            )
        }
        err_res = dict(static_info)
        err_res["diagnostics"] = list(static_info.get("diagnostics") or []) + diagnostics_extra
        err_res.update(
            {
                "status": "error",
                "probe_mode": "live",
                "live_session_executed": False,
                "from_cache": False,
                "probed_at_utc": now_utc,
                "cache_key": _make_live_profile_cache_key(static_exe, static_vf, static_op_ver),
                "cache_path": None,
                "needs_com_text_shield": True,
                "probes": empty_probes,
                "passed_probes": 0,
                "total_probes": 6,
                "summary_zh": f"实测启动 Origin COM 会话失败（{diag.code}），已跳过 6 项探针。{static_info.get('summary_zh', '')}".strip(),
                "summary_en": f"Failed to open live Origin COM session ({diag.code}); 6 probes skipped. {static_info.get('summary_en', '')}".strip(),
            }
        )
        anon_e = _build_anonymized_compat_report(err_res)
        err_res["anonymized_report"] = anon_e
        err_res["report_path"] = (
            _write_anonymized_report_file(report_path, anon_e) if report_path is not None else None
        )
        return err_res

    probes: Dict[str, Dict[str, Any]] = {}
    live_caps: Optional[OriginCapabilities] = None
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        reset_session_compat_state(preserve_live_op=op)
        live_caps = detect_live_session_capabilities(op, use_cache=False)

        with tempfile.TemporaryDirectory(prefix="originsci_doctor_") as td_str:
            tmp_dir = Path(td_str)
            probes["save_opju"] = _probe_live_save_opju(op, tmp_dir, live_caps)
            probes["origin_c_bridge"] = _probe_live_origin_c_bridge(op)
            probes["com_text_overline"] = _probe_live_com_text_overline(op, tmp_dir, live_caps)
            probes["theme_gradient"] = _probe_live_theme_gradient(op, live_caps)
            probes["layout_compose"] = _probe_live_layout_compose(op, tmp_dir)
            probes["export_lzw_tiff_pdf"] = _probe_live_export_lzw_tiff_pdf(op, tmp_dir, live_caps)
            try:
                op.new()
            except Exception:
                pass
    finally:
        if cm_handle is not None:
            try:
                cm_handle.__exit__(None, None, None)
            except Exception:
                pass
        elif owned_com_session:
            _safe_teardown_probe_op(op, owned_pids=probe_owned_pids)
        if probe_wd is not None:
            try:
                probe_wd.stop()
            except Exception:
                pass
        probe_foreign_seen = bool(getattr(probe_wd, "foreign_origin_seen", False))
        if probe_uff_guard is not None:
            probe_uff_guard.restore_after(foreign_origin_seen=probe_foreign_seen)

    ovl_probe = probes.get("com_text_overline") or {}
    needs_shield = bool(ovl_probe.get("needs_com_text_shield", True))

    functional_keys = (
        "save_opju",
        "origin_c_bridge",
        "theme_gradient",
        "layout_compose",
        "export_lzw_tiff_pdf",
    )
    all_func_passed = all((probes.get(k) or {}).get("status") == "pass" for k in functional_keys)
    ovl_not_failed = (ovl_probe.get("status") in ("pass", "unknown"))
    v_status = "live_verified" if (all_func_passed and ovl_not_failed) else "live_partial"
    passed_count = sum(1 for p in probes.values() if isinstance(p, dict) and p.get("status") == "pass")

    eff_vf = float(live_caps.version_float) if (live_caps and live_caps.version_float > 0.0) else static_vf
    eff_exe = str((live_caps.com_exe if live_caps else "") or static_exe).strip()
    eff_ui = str((live_caps.ui_language if live_caps else "") or static_caps.get("ui_language") or "").strip()
    eff_ed = str((live_caps.edition if live_caps else "") or static_caps.get("edition") or "").strip()
    eff_op_ver = str((live_caps.originpro_version if live_caps else "") or static_op_ver).strip()
    eff_ox_ver = str((live_caps.originext_version if live_caps else "") or static_info.get("originext_version") or "").strip()

    final_caps = build_capabilities(
        eff_vf,
        has_theme_api=(probes.get("theme_gradient") or {}).get("theme_treenode_ok", True),
        has_make_datarange=bool(live_caps.supports_make_datarange if live_caps else True),
        originpro_version=eff_op_ver,
        originext_version=eff_ox_ver,
        com_exe=eff_exe,
        ui_language=eff_ui,
        edition=eff_ed,
        needs_com_text_shield=needs_shield,
        detected_via=(live_caps.detected_via if live_caps else "live_doctor_probes"),
        verification_status=v_status,
        originpro_installed=bool(static_info.get("originpro_installed") or op_factory is not None),
        originext_installed=bool(static_info.get("originext_installed") or op_factory is not None),
        win32com_installed=bool(static_info.get("win32com_installed")),
        com_servers=static_info.get("com_servers"),
        live_session=True,
    )

    profile_payload: Dict[str, Any] = {
        "schema_version": 1,
        "com_exe": eff_exe,
        "version_float": final_caps.version_float,
        "release_name": final_caps.release_name,
        "tier": final_caps.tier,
        "edition": final_caps.edition,
        "ui_language": final_caps.ui_language,
        "originpro_version": eff_op_ver,
        "originext_version": eff_ox_ver,
        "verification_status": v_status,
        "needs_com_text_shield": needs_shield,
        "all_critical_passed": bool(all_func_passed and ovl_not_failed),
        "passed_probes": passed_count,
        "total_probes": 6,
        "probed_at_utc": now_utc,
        "probes": probes,
    }
    _apply_cached_profile_to_matrix(final_caps.matrix, profile_payload)
    _COMPAT_STATE.caps = final_caps

    saved_path = save_cached_live_profile(profile_payload)
    cache_key = _make_live_profile_cache_key(eff_exe, final_caps.version_float, eff_op_ver)

    summary_zh, summary_en = _build_doctor_summaries(
        platform_name=str(static_info.get("platform") or sys.platform),
        caps=final_caps,
        ready_native=bool(v_status == "live_verified" or static_info.get("ready_for_native_run")),
        op_inst=bool(static_info.get("originpro_installed") or op_factory is not None),
        ox_inst=bool(static_info.get("originext_installed") or op_factory is not None),
        active_exe=eff_exe or (str(Path(sys.executable)) if op_factory is not None else ""),
        bundled_pythons=static_info.get("bundled_pythons") or (),
        live_profile_cached=bool(saved_path is not None),
        live_probes_executed=True,
        passed_probes=passed_count,
        total_probes=6,
    )

    result: Dict[str, Any] = dict(static_info)
    result.update(
        {
            "status": "ok" if v_status == "live_verified" else "partial",
            "probe_mode": "live",
            "live_session_executed": True,
            "from_cache": False,
            "probed_at_utc": now_utc,
            "cache_key": cache_key,
            "cache_path": str(saved_path) if saved_path is not None else None,
            "live_profile_cached": bool(saved_path is not None),
            "cached_live_profile": profile_payload,
            "needs_com_text_shield": needs_shield,
            "capabilities": final_caps.to_dict(),
            "capability_matrix": final_caps.matrix,
            "probes": probes,
            "passed_probes": passed_count,
            "total_probes": 6,
            "ready_for_native_run": bool(v_status == "live_verified" or static_info.get("ready_for_native_run")),
            "recommended_execution_mode": (
                "origin_native"
                if (v_status == "live_verified" or static_info.get("ready_for_native_run"))
                else "offline_preview"
            ),
            "summary_zh": summary_zh,
            "summary_en": summary_en,
        }
    )
    anon = _build_anonymized_compat_report(result)
    result["anonymized_report"] = anon
    result["report_path"] = (
        _write_anonymized_report_file(report_path, anon) if report_path is not None else None
    )
    return result


# =============================================================================
# Win32 Modal Dialog Watchdog (scoped strictly to newly spawned owned Origin PIDs)
# =============================================================================

_ORIGIN_EXE_NAMES: Tuple[str, ...] = ("origin64.exe", "origin.exe")


class OriginModalBlockedError(RuntimeError):
    """Raised when a blocking Win32 modal dialog stalls an owned headless OriginPro process."""

    code: str = "ERR_ORIGIN_MODAL_BLOCKED"

    def __init__(
        self,
        message: str,
        *,
        pid: Optional[int] = None,
        dialogs: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> None:
        super().__init__(message)
        self.pid = int(pid) if pid is not None else None
        self.dialogs: List[Dict[str, Any]] = [dict(d) for d in (dialogs or ())]


@dataclass(frozen=True)
class OriginProcessInfo:
    pid: int
    creation_time_100ns: Optional[int] = None
    executable: Optional[str] = None


@dataclass(frozen=True)
class OriginProcessInventory:
    status: Literal["complete", "partial", "unknown"]
    processes: Tuple[OriginProcessInfo, ...] = ()
    errors: Tuple[str, ...] = ()

    @property
    def pids(self) -> Set[int]:
        return {int(p.pid) for p in self.processes}


def _query_win32_process_info_from_handle(kernel32: Any, handle: Any) -> Tuple[Optional[int], Optional[str]]:
    import ctypes
    from ctypes import wintypes

    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    ct = wintypes.FILETIME()
    et = wintypes.FILETIME()
    kt = wintypes.FILETIME()
    ut = wintypes.FILETIME()
    c_ticks: Optional[int] = None
    if bool(kernel32.GetProcessTimes(handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut))):
        c_ticks = (int(ct.dwHighDateTime) << 32) | int(ct.dwLowDateTime)
    exe_path: Optional[str] = None
    buf_len = wintypes.DWORD(1024)
    buf = ctypes.create_unicode_buffer(1024)
    if bool(kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len))):
        exe_path = str(buf.value or "").strip() or None
    return c_ticks, exe_path


def _query_win32_process_creation_time_and_exe(pid: int) -> Tuple[Optional[int], Optional[str]]:
    """Query Win32 process creation time (100ns FILETIME ticks) and full executable path for a PID."""
    if os.name != "nt" or not isinstance(pid, int) or pid <= 0:
        return None, None
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None, None
        try:
            return _query_win32_process_info_from_handle(kernel32, handle)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None, None


def _enumerate_origin_pids_win32_with_status() -> Tuple[Literal["complete", "unknown"], Set[int], List[str]]:
    """Enumerate running Origin64.exe / Origin.exe PIDs with explicit completeness status."""
    if os.name != "nt":
        return "complete", set(), []
    errors: List[str] = []
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class _PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap and snap != INVALID_HANDLE_VALUE:
            pids: Set[int] = set()
            try:
                entry = _PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                ok = bool(kernel32.Process32FirstW(snap, ctypes.byref(entry)))
                while ok:
                    exe_name = str(entry.szExeFile or "").strip().lower()
                    if exe_name in _ORIGIN_EXE_NAMES:
                        pids.add(int(entry.th32ProcessID))
                    ok = bool(kernel32.Process32NextW(snap, ctypes.byref(entry)))
            finally:
                kernel32.CloseHandle(snap)
            return "complete", pids, []
        errors.append("CreateToolhelp32Snapshot returned INVALID_HANDLE_VALUE")
    except Exception as exc:
        errors.append(f"Toolhelp32 failed: {exc}")

    # Fallback: tasklist CSV (locale-independent numeric PID in column 2)
    try:
        import csv
        import subprocess

        pids_fb: Set[int] = set()
        for img in ("Origin64.exe", "Origin.exe"):
            proc = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {img}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            if proc.returncode != 0:
                errors.append(f"tasklist({img}) returned exit code {proc.returncode}")
                return "unknown", set(), errors
            for row in csv.reader((proc.stdout or "").splitlines()):
                if len(row) >= 2 and row[0].strip().lower() == img.lower():
                    try:
                        pids_fb.add(int(row[1].strip()))
                    except ValueError:
                        pass
        return "complete", pids_fb, errors
    except Exception as exc:
        errors.append(f"tasklist fallback failed: {exc}")
        return "unknown", set(), errors


def list_origin_process_pids() -> Set[int]:
    """Return currently running Origin64.exe / Origin.exe PIDs on Windows (empty set on non-Windows)."""
    _status, pids, _errs = _enumerate_origin_pids_win32_with_status()
    return pids


_DEFAULT_LIST_ORIGIN_PROCESS_PIDS = list_origin_process_pids


def inspect_origin_process_inventory() -> OriginProcessInventory:
    """
    Enumerate running Origin processes with explicit completeness status (`complete` | `partial` | `unknown`)
    and Win32 creation-time identity (for safe PID-reuse checks and UFF maintenance exclusivity).
    Respects monkeypatched `list_origin_process_pids` in unit tests.
    """
    if list_origin_process_pids is not _DEFAULT_LIST_ORIGIN_PROCESS_PIDS:
        try:
            mocked_pids = sorted({int(p) for p in list_origin_process_pids() if isinstance(p, int) and p > 0})
            return OriginProcessInventory(
                status="complete",
                processes=tuple(OriginProcessInfo(pid=p) for p in mocked_pids),
                errors=(),
            )
        except Exception as exc:
            return OriginProcessInventory(status="unknown", processes=(), errors=(str(exc),))

    status, pids, errs = _enumerate_origin_pids_win32_with_status()
    if status != "complete":
        return OriginProcessInventory(status="unknown", processes=(), errors=tuple(errs))
    procs: List[OriginProcessInfo] = []
    for pid in sorted(pids):
        ct, exe = _query_win32_process_creation_time_and_exe(pid)
        procs.append(OriginProcessInfo(pid=pid, creation_time_100ns=ct, executable=exe))
    return OriginProcessInventory(status="complete", processes=tuple(procs), errors=tuple(errs))


def find_modal_dialogs_for_pids(target_pids: Sequence[int]) -> List[Dict[str, Any]]:
    """
    Enumerate visible Win32 modal dialog windows (`#32770`) belonging strictly to `target_pids`.
    Returns a list of dicts `{hwnd, pid, class_name, title, body_text}`.
    """
    pid_set = {int(p) for p in target_pids if isinstance(p, int) and p > 0}
    if os.name != "nt" or not pid_set:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        user32.EnumWindows.restype = wintypes.BOOL
        user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
        user32.EnumChildWindows.restype = wintypes.BOOL
        user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        # InternalGetWindowText reads kernel window text buffer directly without sending WM_GETTEXT (zero cross-process re-entrancy/hang)
        user32.InternalGetWindowText.restype = ctypes.c_int
        user32.InternalGetWindowText.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

        def _get_text(hwnd: int, max_chars: int = 256) -> str:
            buf = ctypes.create_unicode_buffer(max_chars)
            n = int(user32.InternalGetWindowText(hwnd, buf, max_chars) or 0)
            return buf.value[:n].strip() if n > 0 else ""

        def _get_class(hwnd: int) -> str:
            buf = ctypes.create_unicode_buffer(128)
            n = int(user32.GetClassNameW(hwnd, buf, 128) or 0)
            return buf.value[:n].strip() if n > 0 else ""

        dialogs: List[Dict[str, Any]] = []

        def _enum_top(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            pid_out = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_out))
            pid_val = int(pid_out.value)
            if pid_val not in pid_set:
                return True
            cls_name = _get_class(hwnd)
            if cls_name != "#32770":
                return True
            title = _get_text(hwnd, 256)
            child_texts: List[str] = []

            def _enum_child(chwnd: int, _clparam: int) -> bool:
                if len(child_texts) >= 8:
                    return False
                c_cls = _get_class(chwnd).lower()
                if c_cls in ("static", "edit", "directuihwnd"):
                    txt = _get_text(chwnd, 256)
                    if txt and txt not in child_texts:
                        child_texts.append(txt)
                return True

            child_cb = WNDENUMPROC(_enum_child)
            user32.EnumChildWindows(hwnd, child_cb, 0)
            body = " | ".join(child_texts)[:300]
            dialogs.append(
                {
                    "hwnd": int(hwnd),
                    "pid": pid_val,
                    "class_name": cls_name,
                    "title": title,
                    "body_text": body,
                }
            )
            return True

        top_cb = WNDENUMPROC(_enum_top)
        user32.EnumWindows(top_cb, 0)
        return dialogs
    except Exception:
        return []


def _terminate_owned_origin_pid(
    pid: int,
    *,
    expected_creation_time: Optional[int] = None,
    require_creation_time: bool = False,
) -> bool:
    """
    Terminate a single strictly owned Origin64.exe PID using a single pinned Win32 HANDLE
    (`PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION`), verifying creation time and
    executable image on that exact handle before calling `TerminateProcess` (zero PID-reuse gap).
    """
    if os.name != "nt" or not isinstance(pid, int) or pid <= 0:
        return False
    if require_creation_time and expected_creation_time is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_TERMINATE = 0x0001
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        access = PROCESS_TERMINATE | (PROCESS_QUERY_LIMITED_INFORMATION if expected_creation_time is not None else 0)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.TerminateProcess.restype = wintypes.BOOL
        kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        handle = kernel32.OpenProcess(access, False, int(pid))
        if not handle:
            return False
        try:
            if expected_creation_time is not None:
                cur_ct, cur_exe = _query_win32_process_info_from_handle(kernel32, handle)
                if cur_ct is None or int(cur_ct) != int(expected_creation_time):
                    return False
                if not cur_exe or Path(cur_exe).name.lower() not in _ORIGIN_EXE_NAMES:
                    return False
            return bool(kernel32.TerminateProcess(handle, 1))
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _modal_watchdog_env_enabled() -> bool:
    raw = str(os.environ.get("SCIORIGIN_MODAL_WATCHDOG", "1") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


class OriginModalWatchdog:
    """
    Background Win32 modal-dialog watchdog scoped strictly to newly spawned owned Origin PIDs.
    Never inspects or terminates pre-existing user Origin64.exe processes, and records whether
    any foreign (concurrent user GUI) Origin process appears during the session.
    """

    def __init__(
        self,
        target_pids: Sequence[int],
        *,
        poll_interval_s: float = 0.5,
        confirm_s: float = 2.0,
        terminate_on_block: bool = True,
        enabled: Optional[bool] = None,
        dialog_finder: Optional[Callable[[Sequence[int]], List[Dict[str, Any]]]] = None,
        terminator: Optional[Callable[[int], bool]] = None,
        owned_creation_times: Optional[Dict[int, int]] = None,
        track_foreign_pids: bool = True,
        process_lister: Optional[Callable[[], Set[int]]] = None,
    ) -> None:
        self._target_pids: Tuple[int, ...] = tuple(sorted({int(p) for p in target_pids if isinstance(p, int) and p > 0}))
        self._poll_interval_s = max(0.02, float(poll_interval_s))
        self._confirm_s = max(0.0, float(confirm_s))
        self._terminate_on_block = bool(terminate_on_block)
        self._enabled = _modal_watchdog_env_enabled() if enabled is None else bool(enabled)
        self._dialog_finder = dialog_finder or find_modal_dialogs_for_pids
        self._terminator = terminator or _terminate_owned_origin_pid
        self._owned_creation_times: Dict[int, int] = {
            int(k): int(v) for k, v in (owned_creation_times or {}).items() if isinstance(k, int) and isinstance(v, int)
        }
        self._track_foreign_pids = bool(track_foreign_pids)
        self._process_lister = process_lister
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._blocked_error: Optional[OriginModalBlockedError] = None
        self._terminated_pids: List[int] = []
        self._foreign_origin_seen: bool = False

    @property
    def blocked_error(self) -> Optional[OriginModalBlockedError]:
        with self._lock:
            return self._blocked_error

    @property
    def terminated_pids(self) -> List[int]:
        with self._lock:
            return list(self._terminated_pids)

    @property
    def foreign_origin_seen(self) -> bool:
        with self._lock:
            return bool(self._foreign_origin_seen)

    def check_blocked(self) -> None:
        err = self.blocked_error
        if err is not None:
            raise err

    def start(self) -> "OriginModalWatchdog":
        if not self._enabled or not self._target_pids:
            return self
        if self._dialog_finder is find_modal_dialogs_for_pids and os.name != "nt":
            return self
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="sciorigin-modal-watchdog", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop_event.set()
        th = self._thread
        self._thread = None
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=max(1.0, self._poll_interval_s * 3.0))
            if th.is_alive():
                # Conservatively treat an unjoined watchdog thread as potential concurrent-GUI race
                with self._lock:
                    self._foreign_origin_seen = True

    def __enter__(self) -> "OriginModalWatchdog":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.stop()
        return False

    def _run(self) -> None:
        first_seen_mono: Optional[float] = None
        target_set = set(self._target_pids)
        while not self._stop_event.is_set():
            if self._track_foreign_pids:
                try:
                    if self._process_lister is not None:
                        cur_pids = set(self._process_lister() or ())
                        if cur_pids - target_set:
                            with self._lock:
                                self._foreign_origin_seen = True
                    else:
                        inv_poll = inspect_origin_process_inventory()
                        if inv_poll.status != "complete":
                            with self._lock:
                                self._foreign_origin_seen = True
                        else:
                            for proc in inv_poll.processes:
                                p_id = int(proc.pid)
                                if p_id not in target_set:
                                    with self._lock:
                                        self._foreign_origin_seen = True
                                    break
                                if os.name == "nt" or self._owned_creation_times:
                                    exp_ct = self._owned_creation_times.get(p_id)
                                    if (
                                        exp_ct is None
                                        or proc.creation_time_100ns is None
                                        or int(proc.creation_time_100ns) != int(exp_ct)
                                    ):
                                        with self._lock:
                                            self._foreign_origin_seen = True
                                        break
                except Exception:
                    with self._lock:
                        self._foreign_origin_seen = True
            try:
                dialogs = self._dialog_finder(self._target_pids) or []
            except Exception:
                dialogs = []
            if dialogs:
                now = time.monotonic()
                if first_seen_mono is None:
                    first_seen_mono = now
                if now - first_seen_mono >= self._confirm_s:
                    first_dlg = dialogs[0]
                    blk_pid = int(first_dlg.get("pid") or self._target_pids[0])
                    summary_parts: List[str] = []
                    for d in dialogs[:3]:
                        t = str(d.get("title") or "").strip()
                        b = str(d.get("body_text") or "").strip()
                        seg = f"title={t!r}" if t else "title=''"
                        if b:
                            seg += f" text={b[:160]!r}"
                        summary_parts.append(seg)
                    msg = (
                        f"ERR_ORIGIN_MODAL_BLOCKED: Owned OriginPro process (PID {blk_pid}) blocked by modal dialog "
                        f"for >= {self._confirm_s:.1f}s: {'; '.join(summary_parts)}"
                    )
                    err = OriginModalBlockedError(msg, pid=blk_pid, dialogs=dialogs)
                    with self._lock:
                        if self._blocked_error is None:
                            self._blocked_error = err
                    try:
                        record_session_diagnostic(
                            format_origin_failure_report(err, stage="runtime", operation="modal_watchdog")
                        )
                    except Exception:
                        pass
                    if self._terminate_on_block and blk_pid in self._target_pids:
                        try:
                            if self._terminator is _terminate_owned_origin_pid:
                                exp_ct = self._owned_creation_times.get(blk_pid)
                                if exp_ct is not None:
                                    ok_term = self._terminator(
                                        blk_pid,
                                        expected_creation_time=exp_ct,
                                        require_creation_time=True,
                                    )
                                else:
                                    ok_term = False
                            else:
                                ok_term = self._terminator(blk_pid)
                            if ok_term:
                                with self._lock:
                                    self._terminated_pids.append(blk_pid)
                        except Exception:
                            pass
                    return
            else:
                first_seen_mono = None
            self._stop_event.wait(self._poll_interval_s)


# =============================================================================
# Read-only Active OriginPro Window Discovery & PowerPoint COM Probing (v9.6)
# =============================================================================

def is_powerpoint_com_available() -> bool:
    """Return True when Microsoft PowerPoint COM (`PowerPoint.Application`) is registered on Windows."""
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"PowerPoint.Application\CLSID"):
            return True
    except OSError:
        return False


def inspect_active_origin_readonly() -> Dict[str, Any]:
    """
    Read-only inspection of a currently open interactive OriginPro window via
    `win32com.client.GetActiveObject("Origin.ApplicationSI")`.

    Hard safety guarantees:
    - Never launches a new Origin64.exe process.
    - Never calls `op.new()`, `op.exit()`, `Save`, or mutates any window/project state.
    - Refuses projects with unsaved in-memory changes (`ERR_ACTIVE_ORIGIN_UNSAVED`) instead of
      touching the user's live window, guiding the user to press Ctrl+S first.
    """
    if os.name != "nt":
        return {
            "status": "error",
            "error_code": "ERR_ACTIVE_ORIGIN_UNSUPPORTED_OS",
            "detail": "Active OriginPro window inspection is only supported on Windows.",
        }
    try:
        import pythoncom
        import win32com.client
    except Exception as exc:
        return {
            "status": "error",
            "error_code": "ERR_PYWIN32_MISSING",
            "detail": f"pywin32 is required for active Origin window inspection: {exc}",
        }

    co_init = False
    app = None
    try:
        try:
            pythoncom.CoInitialize()
            co_init = True
        except Exception:
            pass
        try:
            app = win32com.client.GetActiveObject("Origin.ApplicationSI")
        except Exception as exc:
            return {
                "status": "error",
                "error_code": "ERR_ACTIVE_ORIGIN_NOT_FOUND",
                "detail": f"No running OriginPro GUI instance found via Origin.ApplicationSI: {exc}",
            }

        def _lt_str(expr: str) -> str:
            try:
                val = app.LTStr(expr)
                return str(val or "").strip()
            except Exception:
                return ""

        def _lt_num(expr: str) -> Optional[float]:
            try:
                val = app.LTVar(expr)
                if val is None:
                    return None
                f = float(val)
                return f if math.isfinite(f) else None
            except Exception:
                return None

        proj_dir = _lt_str("%X")
        proj_name = _lt_str("%G")
        active_win = _lt_str("%H")
        mod_val = _lt_num("doc.modified")
        if mod_val is None:
            return {
                "status": "error",
                "error_code": "ERR_ACTIVE_ORIGIN_STATE_UNKNOWN",
                "detail": (
                    "Could not read `doc.modified` from the active OriginPro window; refusing to assume "
                    "the open project has no unsaved edits. Save in OriginPro (Ctrl+S) and retry."
                ),
                "active_window": active_win or None,
                "modified": None,
            }
        modified = bool(mod_val != 0.0)

        resolved_path: Optional[Path] = None
        if proj_dir and proj_name:
            cand_dir = Path(proj_dir)
            base_name = proj_name
            candidates = [cand_dir / base_name]
            if not Path(base_name).suffix:
                candidates.extend([cand_dir / f"{base_name}.opju", cand_dir / f"{base_name}.opj"])
            for cand in candidates:
                try:
                    if cand.is_file():
                        resolved_path = cand.resolve()
                        break
                except OSError:
                    continue

        if resolved_path is None:
            return {
                "status": "error",
                "error_code": "ERR_ACTIVE_ORIGIN_UNSAVED",
                "detail": (
                    "The active OriginPro project has not been saved to disk yet. "
                    "Please press Ctrl+S in OriginPro to save an .opju file, then retry."
                ),
                "active_window": active_win or None,
                "modified": True,
            }
        if modified:
            return {
                "status": "error",
                "error_code": "ERR_ACTIVE_ORIGIN_UNSAVED",
                "detail": (
                    f"Active OriginPro project '{resolved_path.name}' has unsaved changes. "
                    "To protect your live OriginPro window, please press Ctrl+S in OriginPro first and retry."
                ),
                "project_path": str(resolved_path),
                "active_window": active_win or None,
                "modified": True,
            }
        return {
            "status": "ok",
            "project_path": str(resolved_path),
            "active_window": active_win or None,
            "modified": False,
        }
    finally:
        app = None
        if co_init:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass






# =============================================================================
# UFF Hygiene Guard, Static Audit, Byte-Preserving Cleanup & 3-State Rollback (v9.7.1)
# =============================================================================

_UFF_GUARDED_REL_FILES: Tuple[str, ...] = (
    "user_templates.xml",
    "MRFiles.ini",
    "OriginProjHistory.txt",
    "OIMG.INI",
    "OPDF.INI",
    "CustomColors.ini",
    "MenuCmdRecent_C.txt",
    "Themes/AnalysisAndReportTable/0-expGraph-Last used.ois",
)

_UFF_GUARDED_DIALOG_NAMES: Tuple[str, ...] = (
    "expGraph",
    "expG2img",
    "template_saveas",
)

_UFF_AUTOMATION_PATH_MARKERS: Tuple[str, ...] = (
    "\\_staging\\.tx_work_",
    "/_staging/.tx_work_",
    "\\appdata\\local\\temp\\sciorigin_",
    "/appdata/local/temp/sciorigin_",
    "\\appdata\\local\\temp\\originsci_",
    "/appdata/local/temp/originsci_",
    "\\temp\\sciorigin_",
    "/temp/sciorigin_",
    "\\temp\\originsci_",
    "/temp/originsci_",
)

_STRAY_MANGLED_EXPORT_RE = re.compile(
    r"^[A-Za-z]Users.+?(?:Desktop|AppData|Documents|gemini|scratch|Temp).+?\.(?:pdf|png|tif|tiff|jpg|jpeg|bmp)$",
    re.IGNORECASE,
)

_XML_SECTION_RE_TEMPLATE = r"(<{tag}\b[^>]*>)(.*?)(</{tag}>)"
_XML_T_NODE_RE = re.compile(r"<T\b[^>]*?(?:/>|>.*?</T>)", re.DOTALL)
_INI_FILE_ENTRY_RE = re.compile(r"^(File\d+)([ \t]*=[ \t]*)(.*)$", re.IGNORECASE)
_HISTORY_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}[ \t]+)(.+)$")

_LAST_UFF_GUARD_REPORT: Optional[Dict[str, Any]] = None


def get_last_uff_guard_report() -> Optional[Dict[str, Any]]:
    """Return a copy of the most recent `OriginUffHygieneGuard` telemetry report, if any."""
    return dict(_LAST_UFF_GUARD_REPORT) if isinstance(_LAST_UFF_GUARD_REPORT, dict) else None


def _uff_guard_env_enabled() -> bool:
    raw_dis = str(os.environ.get("SCIORIGIN_DISABLE_UFF_GUARD", "0") or "0").strip().lower()
    if raw_dis in ("1", "true", "yes", "on"):
        return False
    raw_en = str(os.environ.get("SCIORIGIN_UFF_GUARD", "1") or "1").strip().lower()
    return raw_en not in ("0", "false", "no", "off")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _win32_long_path(target: Path) -> str:
    s = str(target)
    if os.name == "nt" and len(s) >= 248 and not s.startswith("\\\\?\\"):
        if s.startswith("\\\\"):
            return "\\\\?\\UNC\\" + s[2:]
        return "\\\\?\\" + s
    return s


def _win32_create_new_exclusive_write(target: Path, data: bytes) -> None:
    """
    Fallback for filesystems without hardlink support (e.g., FAT32/exFAT):
    opens `target` with `CREATE_NEW` and `dwShareMode=0` (exclusive kernel lock).
    If writing fails, marks the open handle `FileDispositionInfo(DeleteFile=True)` BEFORE closing,
    deleting that exact file object with zero close-then-unlink race window.
    """
    import ctypes
    from ctypes import wintypes

    GENERIC_WRITE = 0x40000000
    DELETE = 0x00010000
    CREATE_NEW = 1
    FILE_ATTRIBUTE_NORMAL = 0x00000080
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    ERROR_FILE_EXISTS = 80
    ERROR_ALREADY_EXISTS = 183
    FILE_DISPOSITION_INFO_CLASS = 4

    class _FILE_DISPOSITION_INFO(ctypes.Structure):
        _fields_ = [("DeleteFile", wintypes.BOOLEAN)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.WriteFile.restype = wintypes.BOOL
    kernel32.WriteFile.argtypes = [
        wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    ]
    kernel32.FlushFileBuffers.restype = wintypes.BOOL
    kernel32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.SetFileInformationByHandle.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    ]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.CreateFileW(
        _win32_long_path(target), GENERIC_WRITE | DELETE, 0, None, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, None
    )
    if handle in (None, 0, INVALID_HANDLE_VALUE):
        err = ctypes.get_last_error()
        if err in (ERROR_FILE_EXISTS, ERROR_ALREADY_EXISTS):
            raise RuntimeError(
                f"ERR_UFF_TOCTOU_MODIFIED: Target '{target.name}' was created concurrently before restore."
            )
        raise ctypes.WinError(err)

    write_ok = False
    try:
        written = 0
        total = len(data)
        while written < total:
            chunk = data[written : written + 65536]
            n_out = wintypes.DWORD(0)
            if not kernel32.WriteFile(handle, chunk, len(chunk), ctypes.byref(n_out), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if n_out.value == 0:
                raise OSError(f"Short write to '{target.name}'")
            written += int(n_out.value)
        if not kernel32.FlushFileBuffers(handle):
            raise ctypes.WinError(ctypes.get_last_error())
        write_ok = True
    finally:
        if not write_ok:
            disp = _FILE_DISPOSITION_INFO(1)
            kernel32.SetFileInformationByHandle(
                handle, FILE_DISPOSITION_INFO_CLASS, ctypes.byref(disp), ctypes.sizeof(disp)
            )
        kernel32.CloseHandle(handle)


def _win32_exclusive_cas_write(
    target: Path,
    data: bytes,
    expected_existing_sha256: str,
    *,
    retries: int = 8,
) -> None:
    """
    Windows kernel-exclusive compare-and-swap file overwrite:
    opens `target` with `dwShareMode=0` (`OPEN_EXISTING | FILE_FLAG_OPEN_REPARSE_POINT`) so NO
    other process can open, read, write, rename, or delete `target` while we verify its exact
    on-disk SHA-256 and commit the replacement bytes + `SetEndOfFile` + `FlushFileBuffers`.
    """
    import ctypes
    from ctypes import wintypes

    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x00000080
    FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    FILE_BEGIN = 0
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    ERROR_FILE_NOT_FOUND = 2
    ERROR_PATH_NOT_FOUND = 3
    ERROR_SHARING_VIOLATION = 32
    ERROR_LOCK_VIOLATION = 33

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _FILETIME),
            ("ftLastAccessTime", _FILETIME),
            ("ftLastWriteTime", _FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION),
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    ]
    kernel32.SetFilePointerEx.restype = wintypes.BOOL
    kernel32.SetFilePointerEx.argtypes = [
        wintypes.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD,
    ]
    kernel32.WriteFile.restype = wintypes.BOOL
    kernel32.WriteFile.argtypes = [
        wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    ]
    kernel32.SetEndOfFile.restype = wintypes.BOOL
    kernel32.SetEndOfFile.argtypes = [wintypes.HANDLE]
    kernel32.FlushFileBuffers.restype = wintypes.BOOL
    kernel32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    path_str = _win32_long_path(target)
    handle = INVALID_HANDLE_VALUE
    last_err = 0
    for attempt in range(max(1, int(retries))):
        handle = kernel32.CreateFileW(
            path_str,
            GENERIC_READ | GENERIC_WRITE,
            0,  # exclusive kernel lock (no read/write/delete sharing)
            None,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        if handle not in (None, 0, INVALID_HANDLE_VALUE):
            break
        last_err = ctypes.get_last_error()
        if last_err in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND):
            raise RuntimeError(
                f"ERR_UFF_TOCTOU_MODIFIED: File '{target.name}' disappeared before exclusive commit."
            )
        if last_err in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION):
            time.sleep(min(0.25, 0.04 * (attempt + 1)))
            continue
        raise ctypes.WinError(last_err)
    else:
        raise ctypes.WinError(last_err)

    try:
        info = _BY_HANDLE_FILE_INFORMATION()
        if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if info.dwFileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DIRECTORY):
            raise RuntimeError(
                f"ERR_UFF_TOCTOU_MODIFIED: Target '{target.name}' is a symlink/reparse point or directory."
            )

        buf = ctypes.create_string_buffer(65536)
        existing = bytearray()
        while True:
            n_read = wintypes.DWORD(0)
            if not kernel32.ReadFile(handle, buf, len(buf), ctypes.byref(n_read), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if n_read.value == 0:
                break
            existing.extend(buf.raw[: n_read.value])

        cur_sha = _sha256_bytes(bytes(existing))
        if cur_sha != expected_existing_sha256:
            raise RuntimeError(
                f"ERR_UFF_TOCTOU_MODIFIED: File '{target.name}' changed on disk before exclusive write "
                f"(expected {expected_existing_sha256}, got {cur_sha})."
            )

        def _rewrite_locked(payload: bytes) -> None:
            if not kernel32.SetFilePointerEx(handle, 0, None, FILE_BEGIN):
                raise ctypes.WinError(ctypes.get_last_error())
            written = 0
            total = len(payload)
            while written < total:
                chunk = payload[written : written + 65536]
                n_out = wintypes.DWORD(0)
                if not kernel32.WriteFile(handle, chunk, len(chunk), ctypes.byref(n_out), None):
                    raise ctypes.WinError(ctypes.get_last_error())
                if n_out.value == 0:
                    raise OSError(f"Short write to '{target.name}'")
                written += int(n_out.value)
            if not kernel32.SetEndOfFile(handle):
                raise ctypes.WinError(ctypes.get_last_error())
            if not kernel32.FlushFileBuffers(handle):
                raise ctypes.WinError(ctypes.get_last_error())

        try:
            _rewrite_locked(data)
        except Exception:
            try:
                _rewrite_locked(bytes(existing))
            except Exception:
                pass
            raise
    finally:
        kernel32.CloseHandle(handle)


def _atomic_write_bytes(
    target: Path,
    data: bytes,
    *,
    retries: int = 8,
    expected_existing_sha256: Optional[str] = None,
    must_not_exist: bool = False,
) -> None:
    """
    Concurrency-safe write of `data` to `target`:
    - When `must_not_exist=True`, writes complete bytes to a sibling temp file and publishes
      via kernel-atomic `os.link(tmp, target)` (NTFS `CreateHardLinkW` / POSIX `link`), never
      overwriting a concurrently created file and never unlinking `target` on failure; falls back
      on non-hardlink filesystems to Win32 `CREATE_NEW` (`dwShareMode=0`) with in-handle
      `FileDispositionInfo` delete-on-failure.
    - When `expected_existing_sha256` is provided on Windows, holds a single exclusive kernel
      handle (`dwShareMode=0`) across SHA-256 verification, rewrite, truncation, and flush (zero
      check-then-replace TOCTOU window). On POSIX, coordinates with `fcntl.flock(LOCK_EX)`.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    if must_not_exist:
        tmp = target.parent / f".{target.name}.sciorigin_tmp_{os.getpid()}_{uuid.uuid4().hex[:8]}"
        try:
            tmp.write_bytes(data)
            try:
                os.link(str(tmp), str(target))
                return
            except FileExistsError as exc:
                raise RuntimeError(
                    f"ERR_UFF_TOCTOU_MODIFIED: Target '{target.name}' was created concurrently before restore."
                ) from exc
            except OSError as exc:
                winerr = getattr(exc, "winerror", None)
                if winerr in (80, 183):
                    raise RuntimeError(
                        f"ERR_UFF_TOCTOU_MODIFIED: Target '{target.name}' was created concurrently before restore."
                    ) from exc
                import errno as _errno

                hardlink_unsupported = (winerr in (1, 50, 1142)) or (
                    exc.errno in (_errno.EOPNOTSUPP, _errno.EXDEV, _errno.EMLINK, _errno.EPERM)
                )
                if not hardlink_unsupported:
                    raise
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

        if os.name == "nt":
            _win32_create_new_exclusive_write(target, data)
            return

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(str(target), flags, 0o600)
        except FileExistsError as exc:
            raise RuntimeError(
                f"ERR_UFF_TOCTOU_MODIFIED: Target '{target.name}' was created concurrently before restore."
            ) from exc
        write_ok = False
        try:
            view = memoryview(data)
            written = 0
            while written < len(view):
                n = os.write(fd, view[written:])
                if n <= 0:
                    raise OSError(f"Short write to '{target.name}'")
                written += n
            os.fsync(fd)
            write_ok = True
        finally:
            if not write_ok:
                try:
                    st_fd = os.fstat(fd)
                    st_path = os.lstat(str(target))
                    if (st_fd.st_dev, st_fd.st_ino) == (st_path.st_dev, st_path.st_ino):
                        os.unlink(str(target))
                except OSError:
                    pass
            os.close(fd)
        return

    if expected_existing_sha256 is not None:
        if os.name == "nt":
            _win32_exclusive_cas_write(target, data, expected_existing_sha256, retries=retries)
            return
        # POSIX: lock existing inode exclusively before verifying SHA-256 and rewriting
        import fcntl

        fd = os.open(str(target), os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            existing_buf = bytearray()
            offset = 0
            while True:
                chunk = os.pread(fd, 65536, offset)
                if not chunk:
                    break
                existing_buf.extend(chunk)
                offset += len(chunk)
            existing = bytes(existing_buf)
            cur_sha = _sha256_bytes(existing)
            if cur_sha != expected_existing_sha256:
                raise RuntimeError(
                    f"ERR_UFF_TOCTOU_MODIFIED: File '{target.name}' changed on disk before exclusive write "
                    f"(expected {expected_existing_sha256}, got {cur_sha})."
                )

            def _posix_rewrite_locked(payload: bytes) -> None:
                os.lseek(fd, 0, os.SEEK_SET)
                view = memoryview(payload)
                written = 0
                while written < len(view):
                    n = os.write(fd, view[written:])
                    if n <= 0:
                        raise OSError(f"Short write to '{target.name}'")
                    written += n
                os.ftruncate(fd, len(payload))
                os.fsync(fd)

            try:
                _posix_rewrite_locked(data)
            except Exception:
                try:
                    _posix_rewrite_locked(existing)
                except Exception:
                    pass
                raise
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(fd)
        return

    tmp = target.parent / f".{target.name}.sciorigin_tmp_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    tmp.write_bytes(data)
    last_exc: Optional[BaseException] = None
    try:
        for attempt in range(max(1, int(retries))):
            try:
                os.replace(tmp, target)
                return
            except OSError as exc:
                last_exc = exc
                time.sleep(min(0.25, 0.04 * (attempt + 1)))
        if last_exc is not None:
            raise last_exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _decode_text_preserving_meta(raw: bytes, *, label: str = "file") -> Tuple[str, str, bytes, str, bool]:
    """
    Strictly decode raw file bytes without `errors='ignore'`, preserving exact encoding, BOM,
    newline style (`\\r\\n` vs `\\n`), and trailing newline presence.
    Returns `(text, encoding, bom_bytes, newline, has_trailing_newline)`.
    """
    if raw.startswith(b"\xff\xfe"):
        bom = b"\xff\xfe"
        enc = "utf-16-le"
        text = raw[2:].decode(enc, errors="strict")
    elif raw.startswith(b"\xfe\xff"):
        bom = b"\xfe\xff"
        enc = "utf-16-be"
        text = raw[2:].decode(enc, errors="strict")
    elif raw.startswith(b"\xef\xbb\xbf"):
        bom = b"\xef\xbb\xbf"
        enc = "utf-8"
        text = raw[3:].decode(enc, errors="strict")
    else:
        bom = b""
        text = ""
        enc = ""
        for cand_enc in ("utf-8", "gb18030"):
            try:
                text = raw.decode(cand_enc, errors="strict")
                enc = cand_enc
                break
            except UnicodeDecodeError:
                continue
        if not enc:
            raise UffHygieneError(
                "ERR_UFF_ENCODING_UNSUPPORTED",
                f"Cannot strictly decode {label} (unsupported byte encoding).",
            )
    newline = "\r\n" if "\r\n" in text else "\n"
    has_trailing = text.endswith("\r\n") or text.endswith("\n")
    return text, enc, bom, newline, has_trailing


def _encode_text_preserving_meta(text: str, encoding: str, bom: bytes) -> bytes:
    return bom + text.encode(encoding, errors="strict")


class UffHygieneError(ValueError):
    """Typed UFF hygiene error carrying a trusted machine code (never scraped from OS paths)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)
        super().__init__(f"{self.code}: {message}")


_STRICT_LINE_EOL_RE = re.compile(r"((?:[^\r\n]|\r(?!\n))*)(\r\n|\n|$)")
_ALLOWED_UFF_CLEAN_FILE_NAMES = frozenset({"user_templates.xml", "MRFiles.ini", "OriginProjHistory.txt"})
_ALLOWED_UFF_REG_SUBKEY_RE = re.compile(
    r"^Software\\(?:WOW6432Node\\)?OriginLab\\Origin[^\\]+\\International\\Dialogs\\(?:expGraph|expG2img|template_saveas)$",
    re.IGNORECASE,
)
_KNOWN_UFF_AUDIT_ERROR_CODES = frozenset(
    {
        "ERR_UFF_XML_UNSAFE",
        "ERR_UFF_XML_ENCODING_UNSUPPORTED",
        "ERR_UFF_ENCODING_UNSUPPORTED",
        "ERR_UFF_XML_SPAN_MISMATCH",
        "ERR_UFF_XML_VERIFY_FAILED",
        "ERR_UFF_UNREADABLE",
    }
)
_KNOWN_UFF_AUDIT_EXC_TYPES = frozenset(
    {
        "PermissionError",
        "FileNotFoundError",
        "IsADirectoryError",
        "OSError",
        "UnicodeDecodeError",
        "LookupError",
        "ParseError",
        "ValueError",
    }
)
_SAFE_ANON_CODES = _KNOWN_UFF_AUDIT_ERROR_CODES | _KNOWN_UFF_AUDIT_EXC_TYPES


def _classify_uff_audit_exc(exc: BaseException) -> str:
    """Return a strictly allowlisted error code or exception type name; never inspects raw exception text."""
    if isinstance(exc, UffHygieneError) and exc.code in _KNOWN_UFF_AUDIT_ERROR_CODES:
        return exc.code
    tname = type(exc).__name__
    if tname in _KNOWN_UFF_AUDIT_EXC_TYPES:
        return tname
    return "ERR_UFF_UNREADABLE"


def _safe_anonymized_code(raw_code: Optional[str]) -> str:
    s = str(raw_code or "").strip()
    return s if s in _SAFE_ANON_CODES else "ERR_UFF_UNREADABLE"


def anonymize_uff_audit_report(audit: Dict[str, Any]) -> Dict[str, Any]:
    """
    Derive a strictly path-free anonymized report from an existing `audit_origin_uff_hygiene` snapshot.
    Never scrapes raw exception messages or OS paths; reads only closed-allowlist `error_code` fields.
    """
    sec_files = {
        "templates": "user_templates.xml",
        "recent_files": "MRFiles.ini",
        "project_history": "OriginProjHistory.txt",
    }
    out: Dict[str, Any] = {
        "status": audit.get("status"),
        "audit_mode": audit.get("audit_mode", "static"),
        "uff_dir": None,
        "process_inventory_status": audit.get("process_inventory_status"),
        "origin_running": audit.get("origin_running"),
        "maintenance_safe_now": audit.get("maintenance_safe_now"),
        "has_pollution": audit.get("has_pollution"),
        "total_polluted_items": audit.get("total_polluted_items"),
        "informational_external_items": audit.get("informational_external_items"),
        "audit_errors": [],
    }
    anon_errors: List[str] = []
    for sec in ("templates", "recent_files", "project_history", "stray_exports", "registry_pathtrack"):
        src = audit.get(sec)
        if not isinstance(src, dict):
            continue
        clean_sec: Dict[str, Any] = {}
        fname = sec_files.get(sec)
        has_err = (src.get("status") == "unreadable") or ("error" in src) or ("error_code" in src)
        safe_code = _safe_anonymized_code(src.get("error_code")) if has_err else None
        for k, v in src.items():
            if k in ("removed_samples", "kept_external_samples", "files", "plans", "error", "error_code"):
                continue
            clean_sec[k] = v
        if has_err and safe_code is not None:
            clean_sec["error_code"] = safe_code
            err_entry = f"{fname}: {safe_code}" if fname else safe_code
            clean_sec["error"] = err_entry
            anon_errors.append(err_entry)
        out[sec] = clean_sec
    if not anon_errors and (audit.get("audit_errors") or []):
        anon_errors = ["ERR_UFF_UNREADABLE"] * len(audit.get("audit_errors") or [])
    out["audit_errors"] = anon_errors
    return out


def _win_ordinal_equal(a: str, b: str) -> bool:
    """
    Windows NTFS ordinal case-insensitive string equality via Win32 `CompareStringOrdinal`
    (treats `'K'` == `'k'` and `'K'` != `'K'` U+212A, matching Windows kernel rules).
    Uses UTF-16 `WCHAR` unit counts (`len(s.encode('utf-16-le', errors='surrogatepass')) // 2`)
    so non-BMP characters (surrogate pairs) never truncate trailing characters.
    Falls back to pure-ASCII case-folding when simulating Windows paths on non-Windows hosts.
    """
    if a == b:
        return True
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            cch_a = len(a.encode("utf-16-le", errors="surrogatepass")) // 2
            cch_b = len(b.encode("utf-16-le", errors="surrogatepass")) // 2
            if cch_a != cch_b:
                return False
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CompareStringOrdinal.restype = ctypes.c_int
            kernel32.CompareStringOrdinal.argtypes = [
                wintypes.LPCWSTR, ctypes.c_int, wintypes.LPCWSTR, ctypes.c_int, wintypes.BOOL,
            ]
            return int(kernel32.CompareStringOrdinal(a, cch_a, b, cch_b, True)) == 2
        except Exception:
            pass
    if len(a) != len(b):
        return False
    # Pure ASCII case-fold fallback (never folds non-ASCII like U+212A Kelvin sign into 'k')
    for ca, cb in zip(a, b):
        if ca == cb:
            continue
        oa = ord(ca)
        ob = ord(cb)
        if 65 <= oa <= 90:
            oa += 32
        if 65 <= ob <= 90:
            ob += 32
        if oa != ob:
            return False
    return True


def _norm_path_for_prefix(raw: Union[str, Path], *, _is_windows: Optional[bool] = None) -> str:
    """
    Lexically normalize a path (collapsing `..` and `.` segments via `ntpath`/`posixpath`)
    preserving original Unicode characters (never using Python `.lower()`, which falsely folds
    non-ASCII characters such as Kelvin sign `K` U+212A into `'k'`).
    """
    win = (os.name == "nt") if _is_windows is None else bool(_is_windows)
    s = str(raw or "").strip()
    if not s:
        return ""
    if win:
        s = ntpath.normpath(s.replace("/", "\\"))
        if len(s) > 3:
            s = s.rstrip("\\")
        return s
    s = posixpath.normpath(s)
    if len(s) > 1:
        s = s.rstrip("/")
    return s


def _path_under_root(
    candidate: Union[str, Path],
    root: Union[str, Path],
    *,
    _is_windows: Optional[bool] = None,
) -> bool:
    win = (os.name == "nt") if _is_windows is None else bool(_is_windows)
    c_norm = _norm_path_for_prefix(candidate, _is_windows=win)
    r_norm = _norm_path_for_prefix(root, _is_windows=win)
    if not c_norm or not r_norm:
        return False
    if win:
        if _win_ordinal_equal(c_norm, r_norm):
            return True
        prefix = r_norm if r_norm.endswith("\\") else (r_norm + "\\")
        return len(c_norm) >= len(prefix) and _win_ordinal_equal(c_norm[: len(prefix)], prefix)
    if c_norm == r_norm:
        return True
    if r_norm == "/":
        return c_norm.startswith("/")
    return c_norm.startswith(r_norm.rstrip("/") + "/")


def _is_unc_or_unmounted_path(raw_path: str) -> bool:
    s = str(raw_path or "").strip()
    if s.startswith("\\\\") or s.startswith("//"):
        return True
    if len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        drive_root = Path(f"{s[0]}:\\")
        try:
            return not drive_root.exists()
        except OSError:
            return True
    return False


def _is_automation_temp_path(raw_path: str) -> bool:
    low = str(raw_path or "").strip().lower().replace("/", "\\")
    if not low:
        return False
    for mk in _UFF_AUTOMATION_PATH_MARKERS:
        if mk.replace("/", "\\") in low:
            return True
    if "\\.gemini\\antigravity\\brain\\" in low and "\\_staging\\" in low:
        return True
    return False


def _expand_external_roots(raw_roots: Sequence[Union[str, Path]]) -> List[Path]:
    out: List[Path] = []
    seen: Set[str] = set()
    for raw in (raw_roots or ()):
        s = str(raw or "").strip()
        if not s:
            continue
        for cand in (Path(s), Path(s).resolve()):
            k = _norm_path_for_prefix(cand)
            if k and k not in seen:
                seen.add(k)
                out.append(cand)
    return out


def _matches_any_external_root(raw_path: str, roots: Sequence[Path]) -> bool:
    if not roots or not str(raw_path or "").strip():
        return False
    cands = [str(raw_path)]
    try:
        p = Path(str(raw_path))
        if p.exists():
            cands.append(str(p.resolve()))
    except OSError:
        pass
    for c_str in cands:
        for rt in roots:
            if _path_under_root(c_str, rt):
                return True
    return False


def _discover_origin_dialog_registry_targets(
    *,
    dialog_names: Sequence[str] = _UFF_GUARDED_DIALOG_NAMES,
) -> List[Dict[str, Any]]:
    """
    Enumerate HKCU `Software\\OriginLab\\Origin *\\International\\Dialogs\\<dlg>` `PathTrack`
    values across installed Origin versions without creating or mutating any registry key.
    """
    if os.name != "nt":
        return []
    try:
        import winreg
    except Exception:
        return []

    out: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, str]] = set()
    for base in (r"Software\OriginLab", r"Software\WOW6432Node\OriginLab"):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as k_base:
                idx = 0
                while True:
                    try:
                        ver_sub = winreg.EnumKey(k_base, idx)
                    except OSError:
                        break
                    idx += 1
                    if not ver_sub.lower().startswith("origin"):
                        continue
                    for dlg in dialog_names:
                        subkey = f"{base}\\{ver_sub}\\International\\Dialogs\\{dlg}"
                        key_id = (subkey.lower(), "pathtrack")
                        if key_id in seen:
                            continue
                        try:
                            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as k_dlg:
                                try:
                                    val, vtype = winreg.QueryValueEx(k_dlg, "PathTrack")
                                    existed = True
                                except FileNotFoundError:
                                    val, vtype, existed = None, winreg.REG_SZ, False
                        except OSError:
                            continue
                        if existed and (int(vtype) not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not isinstance(val, str)):
                            continue
                        seen.add(key_id)
                        out.append(
                            {
                                "subkey": subkey,
                                "dialog": dlg,
                                "version_key": ver_sub,
                                "value_name": "PathTrack",
                                "existed": existed,
                                "reg_type": int(vtype),
                                "value": val if existed else None,
                            }
                        )
        except OSError:
            continue
    return out


def _read_single_hkcu_value(subkey: str, value_name: str) -> Tuple[bool, Optional[int], Optional[Any]]:
    if os.name != "nt":
        return False, None, None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as k:
            try:
                val, vtype = winreg.QueryValueEx(k, value_name)
                return True, int(vtype), val
            except FileNotFoundError:
                return False, None, None
    except OSError:
        return False, None, None


def _write_single_hkcu_value(
    subkey: str,
    value_name: str,
    *,
    existed: bool,
    reg_type: Optional[int],
    value: Optional[Any],
) -> None:
    if os.name != "nt":
        return
    import winreg

    if not existed:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE) as k:
                try:
                    winreg.DeleteValue(k, value_name)
                except FileNotFoundError:
                    pass
        except OSError:
            pass
        return
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, value_name, 0, int(reg_type if reg_type is not None else winreg.REG_SZ), value)


class OriginUffHygieneGuard:
    """
    Concurrency-safe session guard preventing headless OriginPro COM sessions from polluting the
    user's Origin User Files Folder (`user_templates.xml`, `MRFiles.ini`, `OriginProjHistory.txt`,
    `OIMG.INI`, `OPDF.INI`, `CustomColors.ini`, `MenuCmdRecent_C.txt`, `0-expGraph-Last used.ois`)
    and HKCU dialog `PathTrack` values.

    Safety invariants:
    - Never modifies `HKCU\\...\\International\\Path` or `Origin.ini` (zero risk of hijacking UFF).
    - Captures snapshots ONLY when `inspect_origin_process_inventory()` proves zero running Origin
      processes (`status == 'complete'` and `len == 0`) BEFORE session launch.
    - Restores AFTER session exit ONLY when zero foreign Origin processes appeared during the
      session AND `inspect_origin_process_inventory()` proves zero running Origin processes AFTER
      owned PIDs have exited — so concurrent user GUI template/DPI edits are NEVER overwritten.
    """

    def __init__(
        self,
        *,
        uff_dir: Optional[Union[str, Path]] = None,
        enabled: Optional[bool] = None,
        guard_registry: bool = True,
        inventory_fn: Optional[Callable[[], OriginProcessInventory]] = None,
    ) -> None:
        self._enabled = _uff_guard_env_enabled() if enabled is None else bool(enabled)
        self._guard_registry = bool(guard_registry and os.name == "nt")
        self._inventory_fn = inventory_fn or inspect_origin_process_inventory
        self._uff_dir: Optional[Path] = None
        if uff_dir is not None and str(uff_dir).strip():
            cand = Path(str(uff_dir).strip())
            if cand.is_dir():
                self._uff_dir = cand.resolve()
        else:
            try:
                u_dirs, _ = discover_origin_user_files_dirs()
                if u_dirs:
                    self._uff_dir = u_dirs[0].resolve()
            except Exception:
                self._uff_dir = None

        self._captured: bool = False
        self._exclusive_eligible: bool = False
        self._skip_reason: Optional[str] = None
        self._foreign_seen: bool = False
        self._file_snapshots: Dict[Path, Tuple[bool, Optional[bytes], Optional[str]]] = {}
        self._reg_snapshots: List[Dict[str, Any]] = []
        self._report: Optional[Dict[str, Any]] = None

    @property
    def captured(self) -> bool:
        return bool(self._captured)

    @property
    def report(self) -> Optional[Dict[str, Any]]:
        return dict(self._report) if isinstance(self._report, dict) else None

    def mark_foreign_origin_seen(self) -> None:
        self._foreign_seen = True

    def capture_before(self, *, pre_inventory: Optional[OriginProcessInventory] = None) -> Dict[str, Any]:
        global _LAST_UFF_GUARD_REPORT
        _LAST_UFF_GUARD_REPORT = None
        if not self._enabled:
            self._skip_reason = "disabled_by_env"
            return {"status": "disabled", "exclusive_eligible": False}
        if self._uff_dir is None or not self._uff_dir.is_dir():
            self._skip_reason = "uff_not_found"
            return {"status": "skipped", "reason": self._skip_reason, "exclusive_eligible": False}

        inv = pre_inventory if pre_inventory is not None else self._inventory_fn()
        if inv.status != "complete":
            self._skip_reason = "inventory_unverified_before"
            return {"status": "skipped", "reason": self._skip_reason, "exclusive_eligible": False}
        if inv.processes:
            self._skip_reason = "concurrent_gui_before"
            self._foreign_seen = True
            return {
                "status": "skipped",
                "reason": self._skip_reason,
                "exclusive_eligible": False,
                "preexisting_pids": sorted(inv.pids),
            }

        self._file_snapshots.clear()
        read_errors: List[str] = []
        for rel in _UFF_GUARDED_REL_FILES:
            fp = self._uff_dir / rel
            if fp.is_file():
                try:
                    raw = fp.read_bytes()
                    self._file_snapshots[fp] = (True, raw, _sha256_bytes(raw))
                except OSError as exc:
                    read_errors.append(f"{rel}: {exc}")
            else:
                self._file_snapshots[fp] = (False, None, None)

        if read_errors:
            self._file_snapshots.clear()
            self._skip_reason = "capture_read_error"
            self._captured = False
            self._exclusive_eligible = False
            return {
                "status": "skipped",
                "reason": self._skip_reason,
                "exclusive_eligible": False,
                "errors": read_errors,
            }

        self._reg_snapshots = _discover_origin_dialog_registry_targets() if self._guard_registry else []
        self._captured = True
        self._exclusive_eligible = True
        return {
            "status": "captured",
            "uff_dir": str(self._uff_dir),
            "exclusive_eligible": True,
            "guarded_files": len(self._file_snapshots),
            "guarded_registry_values": len(self._reg_snapshots),
        }

    def restore_after(self, *, foreign_origin_seen: bool = False) -> Dict[str, Any]:
        global _LAST_UFF_GUARD_REPORT
        if not self._enabled:
            rep = {"status": "disabled", "restored_files": [], "restored_registry": []}
            self._report = rep
            _LAST_UFF_GUARD_REPORT = rep
            return rep

        if foreign_origin_seen:
            self._foreign_seen = True

        if not self._captured or not self._exclusive_eligible:
            rep = {
                "status": "skipped",
                "reason": self._skip_reason or "not_captured",
                "restored_files": [],
                "restored_registry": [],
            }
            self._report = rep
            _LAST_UFF_GUARD_REPORT = rep
            return rep

        if self._foreign_seen:
            rep = {
                "status": "skipped_concurrent_gui",
                "reason": "foreign_origin_seen_during_session",
                "restored_files": [],
                "restored_registry": [],
            }
            record_compat_warning(
                "Detected concurrent interactive OriginPro process during headless run; skipped automatic UFF restore to protect GUI edits."
            )
            self._report = rep
            _LAST_UFF_GUARD_REPORT = rep
            return rep

        inv_after = self._inventory_fn()
        if inv_after.status != "complete":
            rep = {
                "status": "skipped_inventory_unverified",
                "reason": "inventory_unverified_after",
                "restored_files": [],
                "restored_registry": [],
            }
            self._report = rep
            _LAST_UFF_GUARD_REPORT = rep
            return rep
        if inv_after.processes:
            rep = {
                "status": "skipped_concurrent_gui",
                "reason": "origin_still_running_after_exit",
                "remaining_pids": sorted(inv_after.pids),
                "restored_files": [],
                "restored_registry": [],
            }
            record_compat_warning(
                "OriginPro process remained active after session exit; skipped automatic UFF restore to avoid racing live Origin."
            )
            self._report = rep
            _LAST_UFF_GUARD_REPORT = rep
            return rep

        restored_files: List[str] = []
        errors: List[str] = []
        for fp, (existed_before, orig_bytes, orig_sha) in self._file_snapshots.items():
            try:
                if existed_before and orig_bytes is not None:
                    cur_same = False
                    if fp.is_file():
                        cur_raw = fp.read_bytes()
                        cur_same = _sha256_bytes(cur_raw) == orig_sha
                    if not cur_same:
                        _atomic_write_bytes(fp, orig_bytes)
                        restored_files.append(str(fp.relative_to(self._uff_dir)) if self._uff_dir else fp.name)
                elif (not existed_before) and fp.is_file():
                    fp.unlink()
                    restored_files.append(str(fp.relative_to(self._uff_dir)) if self._uff_dir else fp.name)
            except OSError as exc:
                errors.append(f"{fp.name}: {exc}")

        restored_reg: List[str] = []
        if self._guard_registry and self._reg_snapshots:
            for item in self._reg_snapshots:
                subkey = str(item["subkey"])
                vname = str(item["value_name"])
                try:
                    cur_ex, cur_tp, cur_val = _read_single_hkcu_value(subkey, vname)
                    orig_ex = bool(item["existed"])
                    orig_tp = item["reg_type"]
                    orig_val = item["value"]
                    if (cur_ex != orig_ex) or (orig_ex and (cur_tp != orig_tp or cur_val != orig_val)):
                        _write_single_hkcu_value(
                            subkey,
                            vname,
                            existed=orig_ex,
                            reg_type=orig_tp,
                            value=orig_val,
                        )
                        restored_reg.append(f"{item['version_key']}:{item['dialog']}:{vname}")
                except OSError as exc:
                    errors.append(f"registry:{subkey}: {exc}")

        rep = {
            "status": "restored" if not errors else "partial_error",
            "uff_dir": str(self._uff_dir) if self._uff_dir else None,
            "restored_files": restored_files,
            "restored_registry": restored_reg,
            "errors": errors,
        }
        self._report = rep
        _LAST_UFF_GUARD_REPORT = rep
        return rep


def _default_uff_vault_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return (base / "OriginSci" / "UffVault").resolve()


def _validate_vault_outside_uff(vault_dir: Path, uff_root: Path) -> Path:
    """Verify backup vault path does not overlap UFF or Origin install directories (following symlinks/junctions)."""
    v_res = Path(os.path.realpath(str(vault_dir))).resolve()
    u_dirs, s_dirs = discover_origin_user_files_dirs()
    forbidden: List[Path] = [Path(os.path.realpath(str(uff_root))).resolve()]
    for d in list(u_dirs) + list(s_dirs):
        try:
            forbidden.append(Path(os.path.realpath(str(d))).resolve())
        except OSError:
            continue
    for f_dir in forbidden:
        if _path_under_root(v_res, f_dir):
            raise ValueError(
                f"ERR_UFF_VAULT_INSIDE_SCAN_ROOT: Backup vault '{v_res}' must live outside Origin User Files / install folder '{f_dir}'."
            )
    return v_res


def _classify_user_template_entry(
    *,
    label: str,
    raw_path: str,
    uff_root: Path,
    include_external_roots: Sequence[Path],
) -> Tuple[str, str]:
    """
    Classify one `<T>` entry from `user_templates.xml` into:
      - `uff_native` (PROTECTED: empty `<Path>` or relative path inside UFF)
      - `external_confirmed` (outside UFF AND matches temp/automation markers or explicit `include_external_roots`)
      - `external_missing` (outside UFF, local mounted drive, target file does not exist)
      - `external_unverified` (outside UFF on UNC/unmounted drive; never auto-deleted)
      - `external_other` (existing external template outside UFF; kept unless `--remove-all-external`)
    Returns `(classification, resolved_display_path)`.
    """
    p_str = str(raw_path or "").strip()
    if not p_str:
        return "uff_native", str(uff_root / label)
    if p_str.startswith(".\\") or p_str.startswith("./") or not Path(p_str).is_absolute():
        cand = uff_root / p_str / label
        try:
            cand_res = cand.resolve()
        except OSError:
            return "external_unverified", str(cand)
        if _path_under_root(cand_res, uff_root):
            return "uff_native", str(cand_res)
        full_str = str(cand_res)
    else:
        full_str = str(Path(p_str) / label)
    if _path_under_root(full_str, uff_root):
        return "uff_native", full_str
    if _is_automation_temp_path(full_str) or _matches_any_external_root(full_str, include_external_roots):
        return "external_confirmed", full_str
    if _is_unc_or_unmounted_path(full_str):
        return "external_unverified", full_str
    try:
        exists = Path(full_str).exists()
    except OSError:
        return "external_unverified", full_str
    if not exists:
        return "external_missing", full_str
    return "external_other", full_str


def _analyze_and_patch_user_templates_xml(
    xml_path: Path,
    *,
    uff_root: Path,
    include_external_roots: Sequence[Path],
    remove_all_external: bool,
) -> Dict[str, Any]:
    """
    Read-only parse + byte-preserving `<T>` splice planner for `user_templates.xml`.
    Never re-serializes kept `<T>` nodes; verifies 1:1 ET structural parity before and after splicing.
    """
    if not xml_path.is_file():
        return {
            "exists": False,
            "total": 0,
            "uff_native": 0,
            "external_confirmed": 0,
            "external_missing": 0,
            "external_unverified": 0,
            "external_other": 0,
            "external_total": 0,
            "to_remove_count": 0,
            "removed_samples": [],
            "kept_external_samples": [],
            "patched_bytes": None,
            "before_sha256": None,
        }

    raw_bytes = xml_path.read_bytes()
    before_sha = _sha256_bytes(raw_bytes)
    text, enc, bom, _nl, _trail = _decode_text_preserving_meta(raw_bytes, label=xml_path.name)
    if re.search(r"<!(?:DOCTYPE|ENTITY)\b", text, re.IGNORECASE):
        raise UffHygieneError(
            "ERR_UFF_XML_UNSAFE",
            f"Refusing XML containing DOCTYPE/ENTITY declarations: {xml_path}",
        )

    try:
        root = ET.fromstring(raw_bytes)
    except LookupError as exc:
        raise UffHygieneError(
            "ERR_UFF_XML_ENCODING_UNSUPPORTED",
            f"Unknown XML encoding in {xml_path.name}: {exc}",
        ) from exc
    counts = {
        "total": 0,
        "uff_native": 0,
        "external_confirmed": 0,
        "external_missing": 0,
        "external_unverified": 0,
        "external_other": 0,
    }
    removed_entries: List[Dict[str, str]] = []
    kept_external_entries: List[Dict[str, str]] = []
    spans_to_delete: List[Tuple[int, int]] = []
    expected_kept_canonical: Dict[str, List[bytes]] = {}

    for sec_tag in ("Graph", "Workbook", "Matrixbook"):
        sec_el = root.find(sec_tag)
        if sec_el is None:
            continue
        et_nodes = list(sec_el.findall("T"))
        if not et_nodes:
            continue

        sec_rx = re.compile(_XML_SECTION_RE_TEMPLATE.format(tag=re.escape(sec_tag)), re.DOTALL)
        m_sec = sec_rx.search(text)
        if m_sec is None:
            raise UffHygieneError(
                "ERR_UFF_XML_SPAN_MISMATCH",
                f"Could not locate <{sec_tag}> section span in {xml_path.name}.",
            )
        body_start = m_sec.start(2)
        body_text = m_sec.group(2)
        t_matches = list(_XML_T_NODE_RE.finditer(body_text))
        if len(t_matches) != len(et_nodes):
            raise UffHygieneError(
                "ERR_UFF_XML_SPAN_MISMATCH",
                f"Section <{sec_tag}> regex matched {len(t_matches)} <T> nodes vs ET {len(et_nodes)}.",
            )

        kept_canon: List[bytes] = []
        for et_node, m_t in zip(et_nodes, t_matches):
            span_txt = m_t.group(0)
            reparsed_t = ET.fromstring(span_txt.encode("utf-8"))
            label = str(et_node.attrib.get("Label") or "")
            raw_p = str(et_node.findtext("Path") or "").strip()
            if str(reparsed_t.attrib.get("Label") or "") != label or str(reparsed_t.findtext("Path") or "").strip() != raw_p:
                raise UffHygieneError(
                    "ERR_UFF_XML_SPAN_MISMATCH",
                    f"Span/ET node mismatch for Label={label!r} in <{sec_tag}>.",
                )
            cls, full_disp = _classify_user_template_entry(
                label=label,
                raw_path=raw_p,
                uff_root=uff_root,
                include_external_roots=include_external_roots,
            )
            counts["total"] += 1
            counts[cls] += 1

            should_remove = (
                cls in ("external_confirmed", "external_missing")
                or (remove_all_external and cls == "external_other")
            )
            if should_remove:
                s_abs = body_start + m_t.start()
                e_abs = body_start + m_t.end()
                # Also consume a single trailing newline/indent if present on pretty-printed XML
                if e_abs < len(text) and text[e_abs : e_abs + 2] == "\r\n":
                    e_abs += 2
                elif e_abs < len(text) and text[e_abs : e_abs + 1] == "\n":
                    e_abs += 1
                spans_to_delete.append((s_abs, e_abs))
                removed_entries.append(
                    {
                        "section": sec_tag,
                        "label": label,
                        "category": str(et_node.findtext("Category") or ""),
                        "reason": cls,
                        "path": full_disp,
                    }
                )
            else:
                kept_canon.append(ET.tostring(et_node, encoding="utf-8"))
                if cls != "uff_native":
                    kept_external_entries.append(
                        {
                            "section": sec_tag,
                            "label": label,
                            "category": str(et_node.findtext("Category") or ""),
                            "classification": cls,
                            "path": full_disp,
                        }
                    )
        expected_kept_canonical[sec_tag] = kept_canon

    patched_bytes: Optional[bytes] = None
    if spans_to_delete:
        chunks: List[str] = []
        cursor = 0
        for s_i, e_i in sorted(spans_to_delete):
            if s_i < cursor:
                raise UffHygieneError("ERR_UFF_XML_SPAN_MISMATCH", "Overlapping XML deletion spans.")
            chunks.append(text[cursor:s_i])
            cursor = e_i
        chunks.append(text[cursor:])
        patched_text = "".join(chunks)
        patched_bytes = _encode_text_preserving_meta(patched_text, enc, bom)

        # Strict post-patch XML round-trip verification: every kept <T> node MUST match 1:1 in exact order!
        verify_root = ET.fromstring(patched_bytes)
        for sec_tag, exp_list in expected_kept_canonical.items():
            sec_v = verify_root.find(sec_tag)
            got_list = [ET.tostring(t, encoding="utf-8") for t in (sec_v.findall("T") if sec_v is not None else [])]
            if got_list != exp_list:
                raise UffHygieneError(
                    "ERR_UFF_XML_VERIFY_FAILED",
                    f"Post-splice verification failed for <{sec_tag}> "
                    f"(expected {len(exp_list)} kept nodes, got {len(got_list)}).",
                )

    external_total = (
        counts["external_confirmed"]
        + counts["external_missing"]
        + counts["external_unverified"]
        + counts["external_other"]
    )
    return {
        "exists": True,
        "path": str(xml_path),
        "before_sha256": before_sha,
        "before_bytes": raw_bytes,
        **counts,
        "external_total": external_total,
        "to_remove_count": len(removed_entries),
        "removed_samples": removed_entries[:15],
        "removed_all": removed_entries,
        "kept_external_count": len(kept_external_entries),
        "kept_external_samples": kept_external_entries[:10],
        "patched_bytes": patched_bytes,
    }


def _split_lines_keep_eol(text: str) -> List[Tuple[str, str]]:
    """Split text strictly on CRLF/LF (never Unicode LS/PS/FF), preserving each line's exact terminator."""
    if not text:
        return []
    out: List[Tuple[str, str]] = []
    n = len(text)
    for m in _STRICT_LINE_EOL_RE.finditer(text):
        if m.start() >= n:
            break
        out.append((m.group(1), m.group(2)))
    return out


def _analyze_and_patch_mrfiles_ini(
    ini_path: Path,
    *,
    uff_root: Path,
    include_external_roots: Sequence[Path],
    remove_all_external: bool,
) -> Dict[str, Any]:
    """Encoding- & newline-preserving surgical cleaner for `MRFiles.ini` (`[Recent File List]` & `[Recent Graphs]`)."""
    if not ini_path.is_file():
        return {
            "exists": False,
            "total_entries": 0,
            "polluted_count": 0,
            "removed_samples": [],
            "patched_bytes": None,
            "before_sha256": None,
            "before_bytes": None,
        }

    raw_bytes = ini_path.read_bytes()
    before_sha = _sha256_bytes(raw_bytes)
    text, enc, bom, _nl, _has_trail = _decode_text_preserving_meta(raw_bytes, label=ini_path.name)
    line_pairs = _split_lines_keep_eol(text)

    target_sections = {"[recent file list]", "[recent graphs]"}
    cur_sec_low = ""
    sec_file_idx = 0
    out_chunks: List[str] = []
    total_entries = 0
    removed: List[Dict[str, str]] = []

    for ln, eol in line_pairs:
        s_strip = ln.strip()
        if s_strip.startswith("[") and s_strip.endswith("]"):
            cur_sec_low = s_strip.lower()
            sec_file_idx = 0
            out_chunks.append(ln + eol)
            continue
        if cur_sec_low in target_sections:
            m_f = _INI_FILE_ENTRY_RE.match(ln)
            if m_f:
                total_entries += 1
                eq_sep = m_f.group(2)
                raw_rhs = m_f.group(3)
                val = raw_rhs.strip(" \t")
                has_ctrl = any(ord(ch) < 32 for ch in val)
                reason: Optional[str] = None
                if _is_automation_temp_path(val) or _matches_any_external_root(val, include_external_roots):
                    reason = "automation_or_selected_external"
                elif cur_sec_low == "[recent graphs]" and remove_all_external and (not has_ctrl) and Path(val).is_absolute() and not _path_under_root(val, uff_root):
                    reason = "external_graph_template"
                elif val and (not has_ctrl) and not _is_unc_or_unmounted_path(val) and Path(val).is_absolute():
                    try:
                        if not Path(val).exists():
                            reason = "missing_target"
                    except OSError:
                        pass
                if reason is not None:
                    removed.append({"section": cur_sec_low, "path": val, "reason": reason})
                else:
                    sec_file_idx += 1
                    out_chunks.append(f"File{sec_file_idx}{eq_sep}{raw_rhs}{eol}")
                continue
        out_chunks.append(ln + eol)

    patched_bytes: Optional[bytes] = None
    if removed:
        patched_text = "".join(out_chunks)
        patched_bytes = _encode_text_preserving_meta(patched_text, enc, bom)

    return {
        "exists": True,
        "path": str(ini_path),
        "before_sha256": before_sha,
        "before_bytes": raw_bytes,
        "encoding": enc,
        "total_entries": total_entries,
        "polluted_count": len(removed),
        "removed_samples": removed[:15],
        "patched_bytes": patched_bytes,
    }


def _analyze_and_patch_proj_history(
    hist_path: Path,
    *,
    include_external_roots: Sequence[Path],
) -> Dict[str, Any]:
    """Encoding- & newline-preserving surgical cleaner for `OriginProjHistory.txt`."""
    if not hist_path.is_file():
        return {
            "exists": False,
            "total_lines": 0,
            "polluted_count": 0,
            "removed_samples": [],
            "patched_bytes": None,
            "before_sha256": None,
            "before_bytes": None,
        }

    raw_bytes = hist_path.read_bytes()
    before_sha = _sha256_bytes(raw_bytes)
    text, enc, bom, _nl, _has_trail = _decode_text_preserving_meta(raw_bytes, label=hist_path.name)
    line_pairs = _split_lines_keep_eol(text)
    kept_chunks: List[str] = []
    removed: List[str] = []
    for ln, eol in line_pairs:
        ln_trim = ln.strip(" \t")
        m = _HISTORY_LINE_RE.match(ln_trim)
        path_part = m.group(2).strip(" \t") if m else ln_trim
        if _is_automation_temp_path(path_part) or _matches_any_external_root(path_part, include_external_roots):
            removed.append(ln_trim)
        else:
            kept_chunks.append(ln + eol)

    patched_bytes: Optional[bytes] = None
    if removed:
        patched_text = "".join(kept_chunks)
        patched_bytes = _encode_text_preserving_meta(patched_text, enc, bom)

    return {
        "exists": True,
        "path": str(hist_path),
        "before_sha256": before_sha,
        "before_bytes": raw_bytes,
        "encoding": enc,
        "total_lines": len(line_pairs),
        "polluted_count": len(removed),
        "removed_samples": removed[:10],
        "patched_bytes": patched_bytes,
    }


def _analyze_stray_mangled_exports(uff_root: Path) -> Dict[str, Any]:
    """Detect top-level UFF files created when LabTalk ate Windows backslashes (e.g. `CUsers...pdf`)."""
    hits: List[Dict[str, Any]] = []
    if uff_root.is_dir():
        for entry in sorted(uff_root.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file() or entry.is_symlink():
                continue
            if _STRAY_MANGLED_EXPORT_RE.match(entry.name):
                try:
                    sz = entry.stat().st_size
                except OSError:
                    sz = 0
                hits.append({"name": entry.name, "path": str(entry.resolve()), "size_bytes": int(sz)})
    return {"count": len(hits), "files": hits}


def _analyze_registry_pathtracks(
    *,
    uff_root: Path,
    include_external_roots: Sequence[Path],
    remove_all_external: bool,
) -> Dict[str, Any]:
    """Inspect HKCU Origin dialog `PathTrack` entries for automation temp or approved external paths."""
    targets = _discover_origin_dialog_registry_targets()
    plans: List[Dict[str, Any]] = []
    total_removed = 0
    for item in targets:
        if not item.get("existed") or not isinstance(item.get("value"), str):
            continue
        raw_val = str(item["value"])
        segs = [s for s in raw_val.split("|") if s != ""]
        kept_segs: List[str] = []
        rem_segs: List[str] = []
        dlg_low = str(item.get("dialog") or "").lower()
        for seg in segs:
            drop = _is_automation_temp_path(seg) or _matches_any_external_root(seg, include_external_roots)
            if (not drop) and dlg_low == "template_saveas" and remove_all_external and Path(seg).is_absolute() and not _path_under_root(seg, uff_root):
                drop = True
            if drop:
                rem_segs.append(seg)
            else:
                kept_segs.append(seg)
        if rem_segs:
            total_removed += len(rem_segs)
            plans.append(
                {
                    "subkey": item["subkey"],
                    "dialog": item["dialog"],
                    "version_key": item["version_key"],
                    "value_name": item["value_name"],
                    "reg_type": item["reg_type"],
                    "before_value": raw_val,
                    "after_value": "|".join(kept_segs),
                    "removed_segments": rem_segs,
                    "kept_count": len(kept_segs),
                }
            )
    return {
        "checked_keys": len(targets),
        "polluted_keys": len(plans),
        "polluted_segments": total_removed,
        "plans": plans,
    }


def audit_origin_uff_hygiene(
    *,
    uff_dir: Optional[Union[str, Path]] = None,
    include_external_roots: Sequence[Union[str, Path]] = (),
    remove_all_external: bool = False,
    include_details: bool = True,
) -> Dict[str, Any]:
    """
    Zero-COM, strictly read-only audit of Origin User Files Folder hygiene:
    `user_templates.xml`, `MRFiles.ini`, `OriginProjHistory.txt`, stray mangled exports,
    and HKCU dialog `PathTrack` registry values.
    """
    resolved_uff: Optional[Path] = None
    if uff_dir is not None and str(uff_dir).strip():
        cand = Path(str(uff_dir).strip())
        if cand.is_dir():
            resolved_uff = cand.resolve()
    else:
        u_dirs, _ = discover_origin_user_files_dirs()
        if u_dirs:
            resolved_uff = u_dirs[0].resolve()

    if resolved_uff is None:
        return {
            "status": "not_found",
            "uff_dir": None,
            "has_pollution": False,
            "total_polluted_items": 0,
        }

    ext_roots = _expand_external_roots(include_external_roots)
    inv = inspect_origin_process_inventory()
    audit_errors: List[str] = []

    try:
        tpl_info = _analyze_and_patch_user_templates_xml(
            resolved_uff / "user_templates.xml",
            uff_root=resolved_uff,
            include_external_roots=ext_roots,
            remove_all_external=bool(remove_all_external),
        )
    except (ValueError, ET.ParseError, LookupError, OSError) as exc:
        safe_code = _classify_uff_audit_exc(exc)
        err_s = str(exc) if include_details else f"user_templates.xml: {safe_code}"
        audit_errors.append(f"user_templates.xml: {err_s}" if include_details else err_s)
        tpl_info = {"exists": True, "status": "unreadable", "error": err_s, "error_code": safe_code}

    try:
        mru_info = _analyze_and_patch_mrfiles_ini(
            resolved_uff / "MRFiles.ini",
            uff_root=resolved_uff,
            include_external_roots=ext_roots,
            remove_all_external=bool(remove_all_external),
        )
    except (ValueError, LookupError, OSError) as exc:
        safe_code = _classify_uff_audit_exc(exc)
        err_s = str(exc) if include_details else f"MRFiles.ini: {safe_code}"
        audit_errors.append(f"MRFiles.ini: {err_s}" if include_details else err_s)
        mru_info = {"exists": True, "status": "unreadable", "error": err_s, "error_code": safe_code}

    try:
        hist_info = _analyze_and_patch_proj_history(
            resolved_uff / "OriginProjHistory.txt",
            include_external_roots=ext_roots,
        )
    except (ValueError, LookupError, OSError) as exc:
        safe_code = _classify_uff_audit_exc(exc)
        err_s = str(exc) if include_details else f"OriginProjHistory.txt: {safe_code}"
        audit_errors.append(f"OriginProjHistory.txt: {err_s}" if include_details else err_s)
        hist_info = {"exists": True, "status": "unreadable", "error": err_s, "error_code": safe_code}

    stray_info = _analyze_stray_mangled_exports(resolved_uff)
    reg_info = _analyze_registry_pathtracks(
        uff_root=resolved_uff,
        include_external_roots=ext_roots,
        remove_all_external=bool(remove_all_external),
    )

    tpl_actionable = int(tpl_info.get("to_remove_count") or 0)
    tpl_informational = int(tpl_info.get("external_other") or 0) + int(tpl_info.get("external_unverified") or 0)
    total_polluted = (
        tpl_actionable
        + int(mru_info.get("polluted_count") or 0)
        + int(hist_info.get("polluted_count") or 0)
        + int(stray_info.get("count") or 0)
        + int(reg_info.get("polluted_segments") or 0)
    )

    tpl_summary: Dict[str, Any] = {
        "exists": bool(tpl_info.get("exists")),
        "status": str(tpl_info.get("status") or "ok"),
        "total": int(tpl_info.get("total") or 0),
        "uff_native": int(tpl_info.get("uff_native") or 0),
        "external_confirmed": int(tpl_info.get("external_confirmed") or 0),
        "external_missing": int(tpl_info.get("external_missing") or 0),
        "external_unverified": int(tpl_info.get("external_unverified") or 0),
        "external_other": int(tpl_info.get("external_other") or 0),
        "external_total": int(tpl_info.get("external_total") or 0),
        "actionable_count": tpl_actionable,
        "informational_external_count": tpl_informational,
        "removable_with_current_flags": tpl_actionable,
    }
    if tpl_info.get("error"):
        tpl_summary["error"] = str(tpl_info["error"])
    if tpl_info.get("error_code"):
        tpl_summary["error_code"] = str(tpl_info["error_code"])
    mru_summary: Dict[str, Any] = {
        "exists": bool(mru_info.get("exists")),
        "status": str(mru_info.get("status") or "ok"),
        "total_entries": int(mru_info.get("total_entries") or 0),
        "polluted_count": int(mru_info.get("polluted_count") or 0),
    }
    if mru_info.get("error"):
        mru_summary["error"] = str(mru_info["error"])
    if mru_info.get("error_code"):
        mru_summary["error_code"] = str(mru_info["error_code"])
    hist_summary: Dict[str, Any] = {
        "exists": bool(hist_info.get("exists")),
        "status": str(hist_info.get("status") or "ok"),
        "total_lines": int(hist_info.get("total_lines") or 0),
        "polluted_count": int(hist_info.get("polluted_count") or 0),
    }
    if hist_info.get("error"):
        hist_summary["error"] = str(hist_info["error"])
    if hist_info.get("error_code"):
        hist_summary["error_code"] = str(hist_info["error_code"])
    stray_summary: Dict[str, Any] = {"count": int(stray_info.get("count") or 0)}
    reg_summary: Dict[str, Any] = {
        "checked_keys": int(reg_info.get("checked_keys") or 0),
        "polluted_keys": int(reg_info.get("polluted_keys") or 0),
        "polluted_segments": int(reg_info.get("polluted_segments") or 0),
    }

    if include_details:
        tpl_summary["removed_samples"] = tpl_info.get("removed_samples") or []
        tpl_summary["kept_external_samples"] = tpl_info.get("kept_external_samples") or []
        mru_summary["removed_samples"] = mru_info.get("removed_samples") or []
        hist_summary["removed_samples"] = hist_info.get("removed_samples") or []
        stray_summary["files"] = stray_info.get("files") or []
        reg_summary["plans"] = [
            {
                "version_key": p["version_key"],
                "dialog": p["dialog"],
                "removed_count": len(p["removed_segments"]),
                "removed_samples": p["removed_segments"][:8],
                "kept_count": p["kept_count"],
            }
            for p in (reg_info.get("plans") or [])
        ]

    return {
        "status": "ok" if not audit_errors else "partial_unreadable",
        "audit_mode": "static",
        "uff_dir": str(resolved_uff) if include_details else None,
        "process_inventory_status": inv.status,
        "origin_running": bool(inv.processes),
        "maintenance_safe_now": bool(inv.status == "complete" and not inv.processes),
        "has_pollution": bool(total_polluted > 0),
        "total_polluted_items": total_polluted,
        "informational_external_items": tpl_informational,
        "audit_errors": audit_errors,
        "templates": tpl_summary,
        "recent_files": mru_summary,
        "project_history": hist_summary,
        "stray_exports": stray_summary,
        "registry_pathtrack": reg_summary,
    }


def _require_no_running_origin_for_maintenance(
    inventory_fn: Callable[[], OriginProcessInventory] = inspect_origin_process_inventory,
) -> None:
    inv = inventory_fn()
    if inv.status != "complete":
        raise RuntimeError(
            "ERR_PROCESS_INVENTORY_UNVERIFIED: Could not verify Origin process inventory cleanly; "
            "refusing to modify Origin User Files Folder."
        )
    if inv.processes:
        raise RuntimeError(
            f"ERR_ORIGIN_RUNNING: OriginPro is currently running (PIDs: {sorted(inv.pids)}). "
            "Close all OriginPro windows first so in-memory XML/INI caches do not overwrite changes."
        )


def clean_origin_uff(
    *,
    uff_dir: Optional[Union[str, Path]] = None,
    apply: bool = False,
    include_external_roots: Sequence[Union[str, Path]] = (),
    remove_all_external: bool = False,
    prune_stray_exports: bool = False,
    clean_registry: bool = True,
    vault_dir: Optional[Union[str, Path]] = None,
    inventory_fn: Callable[[], OriginProcessInventory] = inspect_origin_process_inventory,
) -> Dict[str, Any]:
    """
    Safe, backup-vault-backed cleaner for Origin User Files Folder pollution.
    - Defaults to read-only dry-run (`apply=False`).
    - Never deletes any `.otpu` template file on disk; only removes targeted XML registrations.
    - Preserves all UFF-native personal templates (`uff_native`) byte-for-byte.
    - Stores `.blob` backups + SHA-256 manifest strictly OUTSIDE UFF before any write.
    - Refuses to write if any OriginPro process is running or process inventory is unverified.
    """
    if uff_dir is not None and str(uff_dir).strip():
        resolved_uff = Path(str(uff_dir).strip()).resolve()
        if not resolved_uff.is_dir():
            raise FileNotFoundError(f"ERR_UFF_NOT_FOUND: Origin User Files directory does not exist: {resolved_uff}")
    else:
        u_dirs, _ = discover_origin_user_files_dirs()
        if not u_dirs:
            raise FileNotFoundError("ERR_UFF_NOT_FOUND: Could not discover Origin User Files Folder.")
        resolved_uff = u_dirs[0].resolve()

    ext_roots = _expand_external_roots(include_external_roots)
    vault_root_raw = Path(str(vault_dir)).resolve() if (vault_dir is not None and str(vault_dir).strip()) else _default_uff_vault_dir()
    vault_root = _validate_vault_outside_uff(vault_root_raw, resolved_uff)

    if apply:
        _require_no_running_origin_for_maintenance(inventory_fn)

    tpl_plan = _analyze_and_patch_user_templates_xml(
        resolved_uff / "user_templates.xml",
        uff_root=resolved_uff,
        include_external_roots=ext_roots,
        remove_all_external=bool(remove_all_external),
    )
    mru_plan = _analyze_and_patch_mrfiles_ini(
        resolved_uff / "MRFiles.ini",
        uff_root=resolved_uff,
        include_external_roots=ext_roots,
        remove_all_external=bool(remove_all_external),
    )
    hist_plan = _analyze_and_patch_proj_history(
        resolved_uff / "OriginProjHistory.txt",
        include_external_roots=ext_roots,
    )
    stray_plan = _analyze_stray_mangled_exports(resolved_uff)
    reg_plan = (
        _analyze_registry_pathtracks(
            uff_root=resolved_uff,
            include_external_roots=ext_roots,
            remove_all_external=bool(remove_all_external),
        )
        if clean_registry
        else {"checked_keys": 0, "polluted_keys": 0, "polluted_segments": 0, "plans": []}
    )

    file_ops: List[Tuple[str, Path, bytes, str, bytes]] = []
    for label_k, plan_d in (
        ("user_templates.xml", tpl_plan),
        ("MRFiles.ini", mru_plan),
        ("OriginProjHistory.txt", hist_plan),
    ):
        if plan_d.get("patched_bytes") is not None:
            fp = Path(str(plan_d["path"]))
            before_raw = bytes(plan_d["before_bytes"])
            file_ops.append((label_k, fp, before_raw, str(plan_d["before_sha256"]), bytes(plan_d["patched_bytes"])))

    quarantine_ops: List[Path] = [Path(it["path"]) for it in (stray_plan.get("files") or [])] if prune_stray_exports else []
    reg_ops: List[Dict[str, Any]] = list(reg_plan.get("plans") or [])

    summary = {
        "mode": "apply" if apply else "dry_run",
        "uff_dir": str(resolved_uff),
        "vault_root": str(vault_root),
        "templates": {
            "total": int(tpl_plan.get("total") or 0),
            "uff_native_protected": int(tpl_plan.get("uff_native") or 0),
            "removing": int(tpl_plan.get("to_remove_count") or 0),
            "kept_external": int(tpl_plan.get("kept_external_count") or 0),
            "removed_samples": tpl_plan.get("removed_samples") or [],
            "kept_external_samples": tpl_plan.get("kept_external_samples") or [],
        },
        "recent_files": {
            "total_entries": int(mru_plan.get("total_entries") or 0),
            "removing": int(mru_plan.get("polluted_count") or 0),
            "removed_samples": mru_plan.get("removed_samples") or [],
        },
        "project_history": {
            "total_lines": int(hist_plan.get("total_lines") or 0),
            "removing": int(hist_plan.get("polluted_count") or 0),
            "removed_samples": hist_plan.get("removed_samples") or [],
        },
        "stray_exports": {
            "detected": int(stray_plan.get("count") or 0),
            "quarantining": len(quarantine_ops),
            "files": [p.name for p in quarantine_ops],
        },
        "registry_pathtrack": {
            "keys_modifying": len(reg_ops),
            "segments_removing": int(reg_plan.get("polluted_segments") or 0),
            "keys": [f"{r['version_key']}:{r['dialog']}" for r in reg_ops],
        },
        "unrecoverable_note": (
            "Cleaning removes confirmed pollution entries cleanly, but previously evicted MRU history "
            "or overwritten INI preferences cannot be reconstructed without a pre-incident backup."
        ),
    }

    if not apply:
        return {"status": "dry_run", **summary}

    if not file_ops and not quarantine_ops and not reg_ops:
        return {"status": "noop", "detail": "No matching pollution entries to clean.", **summary}

    # Re-check Origin exclusivity immediately before staging backups & committing writes
    _require_no_running_origin_for_maintenance(inventory_fn)

    backup_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:8]
    b_dir = vault_root / backup_id
    before_dir = b_dir / "before"
    quar_dir = b_dir / "quarantine"
    before_dir.mkdir(parents=True, exist_ok=True)
    if quarantine_ops:
        quar_dir.mkdir(parents=True, exist_ok=True)

    # Phase 1: Write ALL backup blobs and verify readback SHA-256 BEFORE modifying any UFF file or registry value
    manifest_files: List[Dict[str, Any]] = []
    for idx, (label_k, fp, before_raw, before_sha, after_raw) in enumerate(file_ops, start=1):
        blob_rel = f"before/{idx:04d}.blob"
        blob_p = b_dir / blob_rel
        blob_p.write_bytes(before_raw)
        if _sha256_bytes(blob_p.read_bytes()) != before_sha:
            raise RuntimeError(f"ERR_UFF_BACKUP_VERIFY_FAILED: Backup readback hash mismatch for {fp.name}.")
        manifest_files.append(
            {
                "label": label_k,
                "target_path": str(fp.resolve()),
                "backup_blob": blob_rel,
                "before_sha256": before_sha,
                "after_sha256": _sha256_bytes(after_raw),
                "before_size": len(before_raw),
                "after_size": len(after_raw),
            }
        )

    manifest_quar: List[Dict[str, Any]] = []
    for idx, qp in enumerate(quarantine_ops, start=1):
        raw_q = qp.read_bytes()
        q_sha = _sha256_bytes(raw_q)
        q_rel = f"quarantine/{idx:04d}.blob"
        q_blob = b_dir / q_rel
        q_blob.write_bytes(raw_q)
        if _sha256_bytes(q_blob.read_bytes()) != q_sha:
            raise RuntimeError(f"ERR_UFF_BACKUP_VERIFY_FAILED: Quarantine readback hash mismatch for {qp.name}.")
        manifest_quar.append(
            {
                "name": qp.name,
                "original_path": str(qp.resolve()),
                "quarantine_blob": q_rel,
                "before_sha256": q_sha,
                "size_bytes": len(raw_q),
            }
        )

    manifest_reg: List[Dict[str, Any]] = [
        {
            "subkey": r["subkey"],
            "dialog": r["dialog"],
            "version_key": r["version_key"],
            "value_name": r["value_name"],
            "reg_type": int(r["reg_type"]),
            "before_value": r["before_value"],
            "after_value": r["after_value"],
        }
        for r in reg_ops
    ]

    manifest_doc: Dict[str, Any] = {
        "schema_version": 1,
        "backup_id": backup_id,
        "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "uff_dir": str(resolved_uff),
        "files": manifest_files,
        "quarantined_files": manifest_quar,
        "registry_values": manifest_reg,
    }
    _atomic_write_bytes(
        b_dir / "manifest.json",
        (json.dumps(manifest_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )

    # Phase 2: Commit writes with per-attempt TOCTOU hash/type verification & conflict-safe inverse rollback
    applied_files: List[Tuple[Path, bytes, str]] = []
    applied_quar: List[Tuple[Path, bytes, str]] = []
    applied_reg: List[Dict[str, Any]] = []
    try:
        _require_no_running_origin_for_maintenance(inventory_fn)
        for _lbl, fp, before_raw, bsha, after_raw in file_ops:
            _atomic_write_bytes(fp, after_raw, expected_existing_sha256=bsha)
            applied_files.append((fp, before_raw, _sha256_bytes(after_raw)))
        for item_q in manifest_quar:
            orig_p = Path(item_q["original_path"])
            cur_q_sha = _sha256_bytes(orig_p.read_bytes()) if orig_p.is_file() else None
            if cur_q_sha != str(item_q["before_sha256"]):
                raise RuntimeError(
                    f"ERR_UFF_TOCTOU_MODIFIED: Stray file '{orig_p.name}' changed on disk between backup and unlink; aborting."
                )
            raw_q = (b_dir / item_q["quarantine_blob"]).read_bytes()
            orig_p.unlink()
            applied_quar.append((orig_p, raw_q, str(item_q["before_sha256"])))
        for item_r in manifest_reg:
            cur_ex, cur_tp, cur_val = _read_single_hkcu_value(item_r["subkey"], item_r["value_name"])
            if (not cur_ex) or cur_tp != int(item_r["reg_type"]) or cur_val != item_r["before_value"]:
                raise RuntimeError(
                    f"ERR_UFF_TOCTOU_MODIFIED: Registry value '{item_r['subkey']}\\{item_r['value_name']}' changed before commit."
                )
            _write_single_hkcu_value(
                item_r["subkey"],
                item_r["value_name"],
                existed=True,
                reg_type=item_r["reg_type"],
                value=item_r["after_value"],
            )
            applied_reg.append(item_r)
    except Exception as exc:
        rb_errs: List[str] = []
        for item_r in reversed(applied_reg):
            try:
                cur_ex, cur_tp, cur_val = _read_single_hkcu_value(item_r["subkey"], item_r["value_name"])
                if cur_ex and cur_tp == int(item_r["reg_type"]) and cur_val == item_r["after_value"]:
                    _write_single_hkcu_value(
                        item_r["subkey"],
                        item_r["value_name"],
                        existed=True,
                        reg_type=item_r["reg_type"],
                        value=item_r["before_value"],
                    )
                else:
                    rb_errs.append(f"reg_conflict:{item_r['subkey']} (modified concurrently; preserved current value)")
            except Exception as re_exc:
                rb_errs.append(f"reg:{item_r['subkey']}: {re_exc}")
        for orig_p, raw_q, q_bsha in reversed(applied_quar):
            try:
                if not orig_p.exists():
                    try:
                        _atomic_write_bytes(orig_p, raw_q, must_not_exist=True)
                    except RuntimeError:
                        rb_errs.append(f"quar_conflict:{orig_p.name} (new file created concurrently; preserved current file)")
                elif orig_p.is_file() and _sha256_bytes(orig_p.read_bytes()) == q_bsha:
                    pass
                else:
                    rb_errs.append(f"quar_conflict:{orig_p.name} (new file created concurrently; preserved current file)")
            except Exception as re_exc:
                rb_errs.append(f"quar:{orig_p.name}: {re_exc}")
        for fp, before_raw, after_sha in reversed(applied_files):
            try:
                _atomic_write_bytes(fp, before_raw, expected_existing_sha256=after_sha)
            except RuntimeError as re_exc:
                if "ERR_UFF_TOCTOU_MODIFIED" in str(re_exc):
                    rb_errs.append(f"file_conflict:{fp.name} (modified concurrently; preserved current file)")
                else:
                    rb_errs.append(f"file:{fp.name}: {re_exc}")
            except Exception as re_exc:
                rb_errs.append(f"file:{fp.name}: {re_exc}")
        raise RuntimeError(
            f"ERR_UFF_CLEAN_COMMIT_FAILED: Cleanup failed and rolled back clean applied changes: {exc}"
            + (f" (rollback notes: {rb_errs})" if rb_errs else "")
        ) from exc

    return {
        "status": "applied",
        "backup_id": backup_id,
        "backup_dir": str(b_dir),
        "manifest_path": str(b_dir / "manifest.json"),
        **summary,
    }


def rollback_origin_uff(
    *,
    backup_id: Optional[str] = None,
    backup_dir: Optional[Union[str, Path]] = None,
    uff_dir: Optional[Union[str, Path]] = None,
    apply: bool = False,
    vault_dir: Optional[Union[str, Path]] = None,
    inventory_fn: Callable[[], OriginProcessInventory] = inspect_origin_process_inventory,
) -> Dict[str, Any]:
    """
    3-state conflict-protected rollback from an OriginSci UFF backup vault entry.
    - Binds `manifest["uff_dir"]` strictly to the explicit `--uff-root` or discovered Origin UFF.
    - Rejects symlink indirection on both vault blobs and destination UFF filenames.
    - If current target matches `after_sha256` -> restores `before.blob` (re-checking hash on retries).
    - If current target already matches `before_sha256` -> idempotent skip.
    - If current target matches NEITHER (post-clean user edits!) -> aborts with
      `ERR_UFF_ROLLBACK_CONFLICT` before modifying anything.
    """
    if backup_dir is not None and str(backup_dir).strip():
        b_dir = Path(str(backup_dir).strip()).resolve()
    elif backup_id is not None and str(backup_id).strip():
        bid_clean = str(backup_id).strip()
        if any(sep in bid_clean for sep in ("/", "\\", ":")) or bid_clean in (".", "..") or ".." in bid_clean:
            raise ValueError(f"ERR_INVALID_BACKUP_ID: Invalid backup_id {bid_clean!r} (path separators/traversal forbidden).")
        v_root = Path(str(vault_dir)).resolve() if (vault_dir is not None and str(vault_dir).strip()) else _default_uff_vault_dir()
        b_dir = (v_root / bid_clean).resolve()
        if b_dir == v_root or not _path_under_root(b_dir, v_root):
            raise ValueError(f"ERR_INVALID_BACKUP_ID: Resolved backup path escapes vault root '{v_root}'.")
    else:
        raise ValueError("ERR_INVALID_ARGUMENT: rollback_origin_uff requires backup_id or backup_dir.")

    man_path = b_dir / "manifest.json"
    if not man_path.is_file():
        raise FileNotFoundError(f"ERR_UFF_BACKUP_NOT_FOUND: Backup manifest not found: {man_path}")

    def _safe_vault_blob(rel_blob: str) -> Path:
        cand_raw = b_dir / str(rel_blob)
        if cand_raw.is_symlink():
            raise ValueError(f"ERR_UFF_BACKUP_PATH_ESCAPE: Backup blob cannot be a symlink: {rel_blob!r}")
        cand_res = cand_raw.resolve()
        if cand_res == b_dir or not _path_under_root(cand_res, b_dir):
            raise ValueError(f"ERR_UFF_BACKUP_PATH_ESCAPE: Manifest blob path escapes backup dir: {rel_blob!r}")
        return cand_res

    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    man_uff_raw = str(manifest.get("uff_dir") or "").strip()
    if not man_uff_raw:
        raise ValueError("ERR_UFF_MANIFEST_INVALID: Manifest missing required 'uff_dir'.")
    man_uff_p = Path(man_uff_raw)
    if not man_uff_p.is_dir():
        raise FileNotFoundError(f"ERR_UFF_MANIFEST_INVALID: Manifest uff_dir does not exist: {man_uff_raw}")
    man_uff_real = Path(os.path.realpath(str(man_uff_p))).resolve()

    # Bind manifest uff_dir strictly against explicit --uff-root or discovered Origin User Files folders
    # via kernel file identity (`os.path.samefile`, immune to Unicode Kelvin `K` vs `K` & case differences).
    allowed_uff_reals: List[Path] = []
    if uff_dir is not None and str(uff_dir).strip():
        cand_au = Path(str(uff_dir).strip())
        if cand_au.is_dir():
            allowed_uff_reals.append(Path(os.path.realpath(str(cand_au))).resolve())
    else:
        disc_u, _ = discover_origin_user_files_dirs()
        for du in disc_u:
            try:
                if du.is_dir():
                    allowed_uff_reals.append(Path(os.path.realpath(str(du))).resolve())
            except OSError:
                continue

    def _same_dir_identity(p1: Path, p2: Path) -> bool:
        try:
            return p1.is_dir() and p2.is_dir() and os.path.samefile(p1, p2)
        except OSError:
            return False

    if not allowed_uff_reals or not any(_same_dir_identity(man_uff_real, au) for au in allowed_uff_reals):
        raise ValueError(
            f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Manifest uff_dir '{man_uff_real}' does not match any authorized Origin UFF directory."
        )

    if apply:
        _require_no_running_origin_for_maintenance(inventory_fn)

    conflicts: List[Dict[str, Any]] = []
    file_actions: List[Tuple[str, Path, bytes, str]] = []
    quar_actions: List[Tuple[str, Path, bytes]] = []
    reg_actions: List[Tuple[str, Dict[str, Any]]] = []

    for item in manifest.get("files") or []:
        lbl = str(item.get("label") or "")
        if lbl not in _ALLOWED_UFF_CLEAN_FILE_NAMES:
            raise ValueError(f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Disallowed rollback target label {lbl!r}.")
        expected_raw = man_uff_real / lbl
        if expected_raw.is_symlink():
            raise ValueError(f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Managed UFF file slot is a symlink: {expected_raw}")
        fp_raw = Path(str(item["target_path"]))
        if fp_raw.is_symlink():
            raise ValueError(f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Rollback target cannot be a symlink: {fp_raw}")
        # All managed filenames are pure ASCII; allow Windows ASCII case variants (e.g. MRFILES.INI)
        # while strictly rejecting non-ASCII homoglyphs or arbitrary filenames.
        name_ok = (
            (fp_raw.name.isascii() and fp_raw.name.lower() == lbl.lower())
            if os.name == "nt"
            else (fp_raw.name == lbl)
        )
        if not name_ok:
            raise ValueError(f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Rollback target must match managed filename {lbl!r}: {fp_raw}")
        if not _same_dir_identity(fp_raw.parent, man_uff_real):
            raise ValueError(
                f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Rollback target '{fp_raw}' escapes authorized UFF '{man_uff_real}'."
            )
        fp = man_uff_real / fp_raw.name
        if fp.is_symlink():
            raise ValueError(f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Managed UFF file slot is a symlink: {fp}")
        if fp.exists() and expected_raw.exists():
            try:
                if not os.path.samefile(fp, expected_raw):
                    raise ValueError(
                        f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Rollback target '{fp}' does not match managed slot '{expected_raw}'."
                    )
            except OSError as exc:
                raise ValueError(f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Cannot verify rollback target identity: {exc}") from exc
        blob_p = _safe_vault_blob(str(item["backup_blob"]))
        if not blob_p.is_file():
            raise FileNotFoundError(f"ERR_UFF_BACKUP_CORRUPT: Missing backup blob {blob_p}")
        before_raw = blob_p.read_bytes()
        if _sha256_bytes(before_raw) != str(item["before_sha256"]):
            raise RuntimeError(f"ERR_UFF_BACKUP_CORRUPT: Backup blob SHA-256 mismatch for {fp.name}")
        cur_sha = _sha256_bytes(fp.read_bytes()) if fp.is_file() else None
        if cur_sha == str(item["after_sha256"]):
            file_actions.append(("restore", fp, before_raw, str(item["after_sha256"])))
        elif cur_sha == str(item["before_sha256"]):
            file_actions.append(("already_restored", fp, before_raw, str(item["after_sha256"])))
        else:
            conflicts.append(
                {
                    "kind": "file",
                    "path": str(fp),
                    "expected_after_sha256": item["after_sha256"],
                    "expected_before_sha256": item["before_sha256"],
                    "actual_sha256": cur_sha,
                }
            )

    for item in manifest.get("quarantined_files") or []:
        orig_raw = Path(str(item["original_path"]))
        if orig_raw.is_symlink() or not _STRAY_MANGLED_EXPORT_RE.match(orig_raw.name):
            raise ValueError(f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Quarantined restore target is invalid or a symlink: {orig_raw}")
        if not _same_dir_identity(orig_raw.parent, man_uff_real):
            raise ValueError(
                f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Quarantined restore target '{orig_raw}' escapes authorized UFF '{man_uff_real}'."
            )
        orig_p = man_uff_real / orig_raw.name
        if orig_p.is_symlink():
            raise ValueError(f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Quarantined restore slot is a symlink: {orig_p}")
        q_blob = _safe_vault_blob(str(item["quarantine_blob"]))
        if not q_blob.is_file():
            raise FileNotFoundError(f"ERR_UFF_BACKUP_CORRUPT: Missing quarantine blob {q_blob}")
        before_raw = q_blob.read_bytes()
        if _sha256_bytes(before_raw) != str(item["before_sha256"]):
            raise RuntimeError(f"ERR_UFF_BACKUP_CORRUPT: Quarantine blob SHA-256 mismatch for {orig_p.name}")
        if not orig_p.exists():
            quar_actions.append(("restore", orig_p, before_raw))
        else:
            cur_sha = _sha256_bytes(orig_p.read_bytes()) if orig_p.is_file() else None
            if cur_sha == str(item["before_sha256"]):
                quar_actions.append(("already_restored", orig_p, before_raw))
            else:
                conflicts.append({"kind": "quarantined_file", "path": str(orig_p), "actual_sha256": cur_sha})

    for item in manifest.get("registry_values") or []:
        subk = str(item.get("subkey") or "")
        vnm = str(item.get("value_name") or "")
        rtp = int(item.get("reg_type") or 0)
        if not _ALLOWED_UFF_REG_SUBKEY_RE.match(subk) or vnm != "PathTrack" or rtp not in (1, 2):
            raise ValueError(
                f"ERR_UFF_ROLLBACK_TARGET_ESCAPE: Disallowed registry rollback target '{subk}\\{vnm}' (type={rtp})."
            )
        cur_ex, cur_tp, cur_val = _read_single_hkcu_value(subk, vnm)
        if cur_ex and cur_tp == rtp and cur_val == item["after_value"]:
            reg_actions.append(("restore", item))
        elif cur_ex and cur_tp == rtp and cur_val == item["before_value"]:
            reg_actions.append(("already_restored", item))
        else:
            conflicts.append(
                {
                    "kind": "registry",
                    "subkey": subk,
                    "value_name": vnm,
                }
            )

    if conflicts:
        raise RuntimeError(
            f"ERR_UFF_ROLLBACK_CONFLICT: Refusing rollback because {len(conflicts)} target(s) changed after cleanup "
            f"(protecting post-clean user edits): {conflicts[:5]}"
        )

    plan_summary = {
        "backup_id": manifest.get("backup_id"),
        "backup_dir": str(b_dir),
        "files_to_restore": [str(fp) for act, fp, _, _ in file_actions if act == "restore"],
        "files_already_restored": [str(fp) for act, fp, _, _ in file_actions if act == "already_restored"],
        "quarantined_to_restore": [str(qp) for act, qp, _ in quar_actions if act == "restore"],
        "registry_to_restore": [f"{r['version_key']}:{r['dialog']}" for act, r in reg_actions if act == "restore"],
    }
    if not apply:
        return {"status": "dry_run", **plan_summary}

    _require_no_running_origin_for_maintenance(inventory_fn)
    for act, fp, before_raw, after_sha in file_actions:
        if act == "restore":
            _atomic_write_bytes(fp, before_raw, expected_existing_sha256=after_sha)
    for act, qp, before_raw in quar_actions:
        if act == "restore":
            _atomic_write_bytes(qp, before_raw, must_not_exist=True)
    for act, r in reg_actions:
        if act == "restore":
            subk = str(r["subkey"])
            vnm = str(r["value_name"])
            rtp = int(r["reg_type"])
            cur_ex, cur_tp, cur_val = _read_single_hkcu_value(subk, vnm)
            if (not cur_ex) or cur_tp != rtp or cur_val != r["after_value"]:
                raise RuntimeError(f"ERR_UFF_TOCTOU_MODIFIED: Registry '{subk}\\{vnm}' changed before rollback write.")
            _write_single_hkcu_value(
                subk,
                vnm,
                existed=True,
                reg_type=rtp,
                value=r["before_value"],
            )
    return {"status": "restored", **plan_summary}
