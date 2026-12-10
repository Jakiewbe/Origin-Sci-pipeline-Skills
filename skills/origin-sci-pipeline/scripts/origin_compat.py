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
import math
import os
import re
import shlex
import sys
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple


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
    originpro_version: str = ""
    originext_version: str = ""
    com_exe: str = ""
    ui_language: str = ""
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
        originpro_version=str(originpro_version or ""),
        originext_version=str(originext_version or ""),
        com_exe=str(com_exe or ""),
        ui_language=str(ui_language or ""),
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
                        "Install OriginLab Python packages (`pip install originpro`) in the target environment.",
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
            "user_files_dir": uff_snap["user_files_dir"],
            "user_asset_counts": uff_snap["counts"],
            "capabilities": caps.to_dict(),
            "capability_matrix": caps.matrix,
            "diagnostics": [d.to_dict() for d in diagnostics],
            "ready_for_native_run": False,
            "recommended_execution_mode": "offline_preview",
            "switch_version_hint": None,
        }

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

    reg_versions: List[Dict[str, Any]] = []
    ui_lang = ""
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
                                        if vn.lower() in ("language", "path", "installdir", "dir", "exe", "version"):
                                            vals[vn] = vv
                                    except OSError:
                                        break
                        except OSError:
                            pass
                        vf_sub = parse_origin_version(sub)
                        if not ui_lang and vals.get("Language"):
                            ui_lang = str(vals["Language"])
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

    scan_dirs: List[Path] = []
    for base_dir in (Path(r"C:\Program Files\OriginLab"), Path(r"C:\Program Files (x86)\OriginLab")):
        if base_dir.exists():
            for child in sorted(base_dir.iterdir()):
                if child.is_dir():
                    scan_dirs.append(child)
    if active_exe:
        p_act = Path(active_exe).parent
        if p_act.exists() and all(str(p_act).lower() != str(d).lower() for d in scan_dirs):
            scan_dirs.append(p_act)

    installed_folders: List[Dict[str, Any]] = []
    seen_dirs: set[str] = set()
    for d in scan_dirs:
        key_d = str(d).lower()
        if key_d in seen_dirs:
            continue
        seen_dirs.add(key_d)
        exes = sorted(
            [str(p) for p in d.glob("Origin*.exe") if p.is_file()],
            key=lambda s: ("64" not in Path(s).name, Path(s).name),
        )
        if not exes:
            continue
        vf_dir = parse_origin_version(d.name)
        installed_folders.append(
            {
                "folder": str(d),
                "executables": exes,
                "inferred_version": vf_dir,
                "release_name": version_float_to_release_name(vf_dir),
                "is_active_com": bool(active_exe and Path(active_exe).parent == d),
            }
        )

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

    caps = build_capabilities(
        detected_ver,
        originpro_version=op_ver,
        originext_version=ox_ver,
        com_exe=active_exe,
        ui_language=ui_lang,
        detected_via=detected_via,
        originpro_installed=op_inst,
        originext_installed=ox_inst,
        win32com_installed=w32_inst,
        com_servers=com_servers,
    )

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
        si_exe and app_exe and Path(si_exe).parent != Path(app_exe).parent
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
        "user_files_dir": uff_snap["user_files_dir"],
        "user_asset_counts": uff_snap["counts"],
        "capabilities": caps.to_dict(),
        "capability_matrix": caps.matrix,
        "diagnostics": [d.to_dict() for d in diagnostics],
        "ready_for_native_run": ready_native,
        "recommended_execution_mode": "origin_native" if ready_native else "offline_preview",
        "switch_version_hint": switch_hint,
    }


_ASSET_SCAN_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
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


def detect_live_session_capabilities(op: Any) -> OriginCapabilities:
    """Probe the running Origin COM session (`@V`, `make_DataRange`) and cache `OriginCapabilities`."""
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

    has_dr = bool(hasattr(op, "make_DataRange"))
    is_live = via.startswith("live_")
    caps = build_capabilities(
        vf,
        has_theme_api=True,
        has_make_datarange=has_dr,
        originpro_version=_pkg_version_safe("originpro"),
        originext_version=_pkg_version_safe("OriginExt"),
        com_exe=(reg_info.get("active_com_server") or "") if reg_info else "",
        detected_via=via,
        live_session=is_live,
    )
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
                        has_exp_dir = set_lt_str_safe(op, "__so_exp_dir$", str(out_p), quiet=True)
                        exp_path_arg = "%(__so_exp_dir$)" if has_exp_dir else str(out_p)
                        set_lt_str_safe(op, "__LASTEXP", "", quiet=True)
                        op.lt_exec(
                            f'expGraph type:=tif filename:="{tmp_stem}" path:="{exp_path_arg}" overwrite:={ow_val} '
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
                        has_exp_dir = set_lt_str_safe(op, "__so_exp_dir$", str(out_p), quiet=True)
                        exp_path_arg = "%(__so_exp_dir$)" if has_exp_dir else str(out_p)
                        set_lt_str_safe(op, "__LASTEXP", "", quiet=True)
                        op.lt_exec(
                            f'expGraph type:=png filename:="{tmp_stem_p}" path:="{exp_path_arg}" overwrite:={ow_val} '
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
                    has_exp_dir = set_lt_str_safe(op, "__so_exp_dir$", str(out_p), quiet=True)
                    exp_path_arg = "%(__so_exp_dir$)" if has_exp_dir else str(out_p)
                    set_lt_str_safe(op, "__LASTEXP", "", quiet=True)
                    op.lt_exec(
                        f'expGraph type:=pdf filename:="{tmp_stem}" path:="{exp_path_arg}" overwrite:={ow_val} '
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

