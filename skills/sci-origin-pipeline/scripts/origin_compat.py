"""
origin_compat.py - Cross-Version OriginPro Compatibility & Multi-Install Discovery Layer.

Supports OriginPro 2018-2026+ natively (full_native >= 9.8 / 2021+, compat_native 9.5-9.75 / 2018-2020b)
and provides automatic legacy `.opj` / `gp.save_fig` + Pillow fallback for Origin 9.0-2017 (< 9.5),
plus non-intrusive Windows COM/registry discovery (`doctor` / `check-origin`) with zero Origin64.exe spawn.
"""
from __future__ import annotations

import importlib.util
try:
    import importlib.metadata as _importlib_metadata
except ImportError:  # Python < 3.8
    _importlib_metadata = None  # type: ignore[assignment]
import math
import os
import re
import shlex
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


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
    originpro_version: str = ""
    originext_version: str = ""
    com_exe: str = ""
    ui_language: str = ""
    detected_via: str = "default"
    verification_status: str = "unknown"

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
        expgraph_margin_cascade=(3, 1, 0, 2) if is_modern else (1, 0, 2),
        supports_tif_lzw_str=(vf >= 9.6 or vf <= 0.0),
        supports_pdf_expgraph=(vf >= 9.6 or vf <= 0.0),
        supports_violin_template=(vf >= 9.7 or vf <= 0.0),
        supports_heatmap_labels_template=(vf >= 9.65 or vf <= 0.0),
        supports_theme_treenode_gradient=bool(is_modern and has_theme_api),
        supports_layer_unit_7=(vf >= 9.6 or vf <= 0.0),
        supports_layadd_userdef=(vf >= 9.7 or vf <= 0.0),
        supports_make_datarange=bool(has_make_datarange),
        originpro_version=str(originpro_version or ""),
        originext_version=str(originext_version or ""),
        com_exe=str(com_exe or ""),
        ui_language=str(ui_language or ""),
        detected_via=str(detected_via or "default"),
        verification_status=v_status,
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


def detect_installed_origins() -> Dict[str, Any]:
    """
    Inspect Windows registry, OriginLab install folders, and Python package metadata
    WITHOUT importing `originpro` or launching `Origin64.exe`.
    """
    op_spec = importlib.util.find_spec("originpro")
    ox_spec = importlib.util.find_spec("OriginExt")
    w32_spec = importlib.util.find_spec("win32com")
    op_ver = _pkg_version_safe("originpro")
    ox_ver = _pkg_version_safe("OriginExt")

    env_ver = parse_origin_version(os.environ.get("SCIORIGIN_ORIGIN_VERSION"))

    if sys.platform != "win32":
        caps = build_capabilities(
            env_ver,
            originpro_version=op_ver,
            originext_version=ox_ver,
            detected_via=("env:SCIORIGIN_ORIGIN_VERSION" if env_ver > 0 else "non_windows"),
        )
        return {
            "platform": sys.platform,
            "python_executable": sys.executable,
            "originpro_installed": bool(op_spec is not None),
            "originpro_version": op_ver,
            "originext_installed": bool(ox_spec is not None),
            "originext_version": ox_ver,
            "win32com_installed": bool(w32_spec is not None),
            "active_com_server": None,
            "registry_versions": [],
            "installed_folders": [],
            "capabilities": caps.to_dict(),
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
    if detected_ver <= 0.0 and active_exe:
        detected_ver = parse_origin_version(Path(active_exe).parent.name)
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
    )

    switch_hint = None
    if len(installed_folders) > 1:
        switch_hint = 'Run as Administrator to switch COM server: "<OriginInstallFolder>\\Origin64.exe" /regserver'

    return {
        "platform": sys.platform,
        "python_executable": sys.executable,
        "originpro_installed": bool(op_spec is not None),
        "originpro_version": op_ver,
        "originext_installed": bool(ox_spec is not None),
        "originext_version": ox_ver,
        "win32com_installed": bool(w32_spec is not None),
        "active_com_server": active_exe or None,
        "com_servers": com_servers,
        "registry_versions": reg_versions,
        "installed_folders": installed_folders,
        "capabilities": caps.to_dict(),
        "switch_version_hint": switch_hint,
    }


_SESSION_CAPS: Optional[OriginCapabilities] = None
_SESSION_COMPAT_WARNINGS: List[str] = []


def reset_session_compat_state() -> None:
    global _SESSION_CAPS
    _SESSION_CAPS = None
    _SESSION_COMPAT_WARNINGS.clear()


def record_compat_warning(msg: str) -> None:
    text = str(msg or "").strip()
    if text and text not in _SESSION_COMPAT_WARNINGS:
        _SESSION_COMPAT_WARNINGS.append(text)


def get_session_compat_warnings() -> List[str]:
    return list(_SESSION_COMPAT_WARNINGS)


def get_session_capabilities() -> OriginCapabilities:
    if _SESSION_CAPS is not None:
        return _SESSION_CAPS
    return build_capabilities(0.0, detected_via="default_unprobed")


def detect_live_session_capabilities(op: Any) -> OriginCapabilities:
    """Probe the running Origin COM session (`@V`, `make_DataRange`) and cache `OriginCapabilities`."""
    global _SESSION_CAPS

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
    caps = build_capabilities(
        vf,
        has_theme_api=True,
        has_make_datarange=has_dr,
        originpro_version=_pkg_version_safe("originpro"),
        originext_version=_pkg_version_safe("OriginExt"),
        com_exe=(reg_info.get("active_com_server") or "") if reg_info else "",
        detected_via=via,
    )
    _SESSION_CAPS = caps
    return caps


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


def _export_via_save_fig_and_pillow(
    gp: Any,
    tif_path: Optional[Path],
    png_path: Optional[Path],
    tif_dpi: int,
    tif_compression: str = "lzw",
) -> None:
    """Universal legacy fallback: render high-res PNG via `gp.save_fig` and convert to RGB TIFF/PNG."""
    from PIL import Image

    anchor_p = tif_path if tif_path is not None else png_path
    if anchor_p is None:
        return
    tmp_png = anchor_p.parent / f"__compat_tmp_{anchor_p.stem}.png"
    target_px = max(1800, int(round(float(tif_dpi) * 8.0)))
    res_p = gp.save_fig(str(tmp_png), width=target_px)
    src_png = Path(res_p) if (res_p and Path(res_p).exists()) else tmp_png
    if not src_png.exists() or src_png.stat().st_size == 0:
        raise RuntimeError(f"Legacy gp.save_fig fallback failed to create non-empty PNG at {tmp_png}")

    comp_map = {"lzw": "tiff_lzw", "packbits": "packbits", "none": None, "uncompressed": None}
    pil_comp = comp_map.get(str(tif_compression or "lzw").strip().lower(), "tiff_lzw")
    with Image.open(src_png) as im:
        im_rgb = im.convert("RGB")
        if tif_path is not None:
            save_kw: Dict[str, Any] = {"format": "TIFF", "dpi": (int(tif_dpi), int(tif_dpi))}
            if pil_comp is not None:
                save_kw["compression"] = pil_comp
            im_rgb.save(tif_path, **save_kw)
        if png_path is not None:
            im_rgb.save(png_path, format="PNG", dpi=(int(tif_dpi), int(tif_dpi)))
    try:
        if src_png.exists():
            src_png.unlink()
    except OSError:
        pass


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
) -> Dict[str, str]:
    """
    Export DPI-controlled RGB `.tif` (and/or `.png`) across Origin 9.0–2026+
    using margin cascade (`3 -> 1 -> 0 -> 2` or `1 -> 0 -> 2`), `overwrite` fallback,
    and `gp.save_fig` + Pillow conversion if `expGraph` fails on older Origin releases.
    """
    from PIL import Image

    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    c = caps if caps is not None else get_session_capabilities()

    margins: List[int] = []
    if margin_mode is not None:
        m0 = int(margin_mode)
        if not c.supports_tight_in_page_margin and m0 == 3:
            margins.extend([1, 3, 0, 2])
            record_compat_warning(
                f"{c.release_name} does not support Tight-in-Page (tr.Margin:=3); using Tight (tr.Margin:=1) first."
            )
        else:
            margins.append(m0)
    for mc in c.expgraph_margin_cascade:
        if int(mc) not in margins:
            margins.append(int(mc))

    size_clause = f"tr1.Unit:=0 tr1.Width:={float(width_in)} " if (width_in and float(width_in) > 0.0) else ""
    dpi_val = int(tif_dpi)
    tif_path = out_p / f"{stem}.tif"
    png_path = out_p / f"{stem}.png"

    res: Dict[str, str] = {}

    if export_tif:
        comp_key = str(tif_compression or "lzw").strip().lower()
        if comp_key in ("none", "uncompressed"):
            comp_clauses = ("tr2.TIF.compression:=None ", "")
        elif comp_key == "packbits":
            comp_clauses = ("tr2.TIF.compression:=PackBits ", "")
        else:
            comp_clauses = ("tr2.TIF.compression:=LZW ", "") if c.supports_tif_lzw_str else ("",)

        exported_tif: Optional[Path] = None
        for m_val in margins:
            for ow_val in ("replace", "1"):
                for lzw_cl in comp_clauses:
                    try:
                        if hasattr(op, "po") and hasattr(op.po, "LT_set_str"):
                            op.po.LT_set_str("__LASTEXP", "")
                        op.lt_exec(
                            f'expGraph type:=tif filename:="{stem}" path:="{out_p}" overwrite:={ow_val} '
                            f"tr.Margin:={m_val} {size_clause}"
                            f"tr2.TIF.dotsperinch:={dpi_val} tr2.TIF.BitsPerPixel:=24 {lzw_cl}-sw;"
                        )
                        last_exp = op.po.LT_get_str("__LASTEXP") if (hasattr(op, "po") and hasattr(op.po, "LT_get_str")) else ""
                        cand = Path(last_exp) if last_exp else tif_path
                        if not cand.exists() or cand.stat().st_size == 0:
                            cand = tif_path
                        if cand.exists() and cand.stat().st_size > 0:
                            with Image.open(cand) as it:
                                tw, th = it.size
                            if max(tw, th) <= 12000:
                                exported_tif = cand.resolve()
                                if m_val != (margin_mode if margin_mode is not None else c.default_expgraph_margin):
                                    record_compat_warning(
                                        f"expGraph TIFF fell back to tr.Margin:={m_val} (overwrite:={ow_val}) on {c.release_name}."
                                    )
                                break
                    except Exception:
                        continue
                if exported_tif is not None:
                    break
            if exported_tif is not None:
                break

        if exported_tif is None:
            _export_via_save_fig_and_pillow(
                gp, tif_path, png_path if export_png else None, dpi_val, tif_compression=comp_key
            )
            exported_tif = tif_path.resolve()
            record_compat_warning(
                f"expGraph TIFF unavailable on {c.release_name}; used gp.save_fig + Pillow {comp_key} fallback."
            )

        with Image.open(exported_tif) as it_final:
            fw, fh = it_final.size
            assert max(fw, fh) <= 12000, f"Exported TIFF dimensions exploded unexpectedly ({fw}x{fh}); check off-canvas objects!"

        res["tif"] = str(exported_tif)

    if export_png:
        exported_png: Optional[Path] = png_path.resolve() if (png_path.exists() and png_path.stat().st_size > 0) else None
        if exported_png is None:
            for m_val in margins:
                for ow_val in ("replace", "1"):
                    try:
                        if hasattr(op, "po") and hasattr(op.po, "LT_set_str"):
                            op.po.LT_set_str("__LASTEXP", "")
                        op.lt_exec(
                            f'expGraph type:=png filename:="{stem}" path:="{out_p}" overwrite:={ow_val} '
                            f"tr.Margin:={m_val} {size_clause}tr2.PNG.dotsperinch:={dpi_val} -sw;"
                        )
                        last_p = op.po.LT_get_str("__LASTEXP") if (hasattr(op, "po") and hasattr(op.po, "LT_get_str")) else ""
                        cand_p = Path(last_p) if last_p else png_path
                        if not cand_p.exists() or cand_p.stat().st_size == 0:
                            cand_p = png_path
                        if cand_p.exists() and cand_p.stat().st_size > 0:
                            exported_png = cand_p.resolve()
                            break
                    except Exception:
                        continue
                if exported_png is not None:
                    break
        if exported_png is None:
            res_p = gp.save_fig(str(png_path), width=max(1800, int(round(dpi_val * 8.0))))
            cand_p = Path(res_p) if (res_p and Path(res_p).exists()) else png_path
            if not cand_p.exists() or cand_p.stat().st_size == 0:
                raise RuntimeError(f"Origin expGraph failed to export {dpi_val} DPI PNG for '{gp.name}' -> {png_path}")
            exported_png = cand_p.resolve()
        res["png"] = str(exported_png)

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
) -> str:
    """Export vector PDF via `expGraph` with margin and overwrite syntax cascade."""
    out_p = Path(out_dir).resolve()
    out_p.mkdir(parents=True, exist_ok=True)
    c = caps if caps is not None else get_session_capabilities()

    margins: List[int] = []
    if margin_mode is not None:
        m0 = int(margin_mode)
        if not c.supports_tight_in_page_margin and m0 == 3:
            margins.extend([1, 3, 0, 2])
        else:
            margins.append(m0)
    for mc in c.expgraph_margin_cascade:
        if int(mc) not in margins:
            margins.append(int(mc))

    size_clause = f"tr1.Unit:=0 tr1.Width:={float(width_in)} " if (width_in and float(width_in) > 0.0) else ""
    pdf_p = out_p / f"{stem}.pdf"

    for m_val in margins:
        for ow_val in ("replace", "1"):
            try:
                if hasattr(op, "po") and hasattr(op.po, "LT_set_str"):
                    op.po.LT_set_str("__LASTEXP", "")
                op.lt_exec(
                    f'expGraph type:=pdf filename:="{stem}" path:="{out_p}" overwrite:={ow_val} '
                    f"tr.Margin:={m_val} {size_clause}-sw;"
                )
                last_exp = op.po.LT_get_str("__LASTEXP") if (hasattr(op, "po") and hasattr(op.po, "LT_get_str")) else ""
                cand = Path(last_exp) if last_exp else pdf_p
                if not cand.exists() or cand.stat().st_size == 0:
                    cand = pdf_p
                if cand.exists() and cand.stat().st_size > 0:
                    return str(cand.resolve())
            except Exception:
                continue

    raise RuntimeError(
        f"Origin expGraph failed to export vector PDF on {c.release_name} for '{gp.name}' -> {pdf_p}"
    )
