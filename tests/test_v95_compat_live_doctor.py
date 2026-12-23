"""
Offline unit tests for OriginSci v9.5.0 Track D:
- OriginPro 2021-2026+ installation discovery (non-C drives, registry Path/InstallDir/Exe,
  bundled Python, edition & Chinese UI language, plain Chinese/English summaries)
- Live 6-probe doctor verification (`run_live_doctor_probes`) using clean fake `op`
- COM text overline pixel detector (overline present vs zero-overline vs missing PIL)
- Local capability profile cache round-trip, auto-consultation & version invalidation
- Strictly anonymized `--report` privacy verification (0 private paths / hostnames / usernames)
- L0 leaf architecture invariant (`origin_compat.py`: 0 sibling imports, 0 numpy/pandas)
- PowerShell AST/syntax, ASCII purity, and CLI routing checks for `invoke_sciorigin.ps1`
"""
from __future__ import annotations

import ast
import importlib.util
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
PS1_PATH = SCRIPTS_DIR / "invoke_sciorigin.ps1"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import origin_compat as oc


def _make_probe_png_bytes(*, with_overline: bool) -> bytes:
    """Synthesize a crisp white-background PNG mimicking `"I   I   I   I   I"` with or without COM overline."""
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (480, 180), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    # Draw 5 vertical "I" stems separated by generous white gaps
    stem_xs = [80, 155, 230, 305, 380]
    for sx in stem_xs:
        draw.rectangle([sx - 3, 72, sx + 3, 128], fill=(10, 10, 10))
        draw.rectangle([sx - 8, 72, sx + 8, 75], fill=(10, 10, 10))
        draw.rectangle([sx - 8, 125, sx + 8, 128], fill=(10, 10, 10))
    if with_overline:
        # OriginPro 2024 COM spurious solid black overline spanning the full text run width
        draw.rectangle([72, 62, 388, 65], fill=(0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_rgb_lzw_tiff_bytes() -> bytes:
    from PIL import Image

    im = Image.new("RGB", (300, 200), (255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, format="TIFF", compression="tiff_lzw", dpi=(150, 150))
    return buf.getvalue()


class _FakeFillNode:
    def __init__(self) -> None:
        self.ints: Dict[str, int] = {}

    def SetIntValue(self, val: int, key: str) -> None:
        assert isinstance(val, int) and isinstance(key, str)
        self.ints[key] = val


class _FakePatternNode:
    def __init__(self) -> None:
        self.Fill = _FakeFillNode()


class _FakeThemeNode:
    def __init__(self) -> None:
        self.Pattern = _FakePatternNode()


class _FakePlotObj:
    def __init__(self) -> None:
        self.Theme = _FakeThemeNode()
        self.theme_commits = 0

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "Theme" and hasattr(self, "theme_commits"):
            super().__setattr__("theme_commits", self.theme_commits + 1)
        super().__setattr__(name, value)


class _FakePlot:
    def __init__(self) -> None:
        self.obj = _FakePlotObj()


class _FakeGraphLayerObj:
    def __init__(self) -> None:
        self.GraphObjects: List[Any] = []


class _FakeGraphLayer:
    def __init__(self) -> None:
        self.obj = _FakeGraphLayerObj()
        self.plots: List[_FakePlot] = []

    def add_plot(self, wks: Any, coly: int = 1, colx: int = 0, type: str = "l") -> _FakePlot:
        p = _FakePlot()
        self.plots.append(p)
        return p


class _FakeGraphPageObj:
    def __init__(self) -> None:
        self.Units = 0
        self.Width = 4.0
        self.Height = 2.0

    def ApplyFormat(self, path: str, b1: bool, b2: bool, b3: bool) -> bool:
        return True


class _FakeGraphPage:
    def __init__(self, name: str) -> None:
        self.name = name
        self.obj = _FakeGraphPageObj()
        self._layers = [_FakeGraphLayer()]

    def __getitem__(self, idx: int) -> _FakeGraphLayer:
        return self._layers[idx]

    def __len__(self) -> int:
        return len(self._layers)


class _FakeWorksheet:
    def __init__(self) -> None:
        self.cols: Dict[int, List[Any]] = {}

    def from_list(self, col: int, vals: List[Any], lname: str = "") -> None:
        self.cols[col] = list(vals)


class _FakeOriginPO:
    def __init__(self, app: "_FakeOriginApp") -> None:
        self._app = app

    def __bool__(self) -> bool:
        return True

    def LT_evaluate(self, expr: str) -> float:
        return self._app.lt_float(expr)

    def LT_get_str(self, var: str) -> str:
        return self._app.lt_str(var)

    def LT_set_str(self, var: str, val: str) -> None:
        self._app.lt_vars[var] = str(val)


class _FakeOriginApp:
    """Clean pure-Python OriginPro fake supporting all 6 live doctor probes."""

    def __init__(
        self,
        *,
        version_float: float = 10.2,
        with_overline: bool = False,
        fail_probes: Optional[set[str]] = None,
    ) -> None:
        self.version_float = float(version_float)
        self.with_overline = bool(with_overline)
        self.fail_probes = set(fail_probes or ())
        self.lt_vars: Dict[str, str] = {}
        self.active_window = "Graph1"
        self.po = _FakeOriginPO(self)
        self.new_calls = 0
        self.exit_calls = 0
        self.commands: List[str] = []

    def set_show(self, show: bool = False) -> None:
        pass

    def new(self) -> None:
        self.new_calls += 1
        self.active_window = ""

    def exit(self) -> None:
        self.exit_calls += 1

    def new_sheet(self, kind: str = "w") -> _FakeWorksheet:
        return _FakeWorksheet()

    def new_graph(self, template: str = "ORIGIN", lname: str = "Graph1") -> _FakeGraphPage:
        self.active_window = lname
        return _FakeGraphPage(lname)

    def make_DataRange(self) -> object:
        return object()

    def save(self, path: str) -> bool:
        if "save_opju" in self.fail_probes:
            return False
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        # Valid Origin Unicode .opju magic header starts with CPYUA
        p.write_bytes(b"CPYUA\x00\x01\x02MOCK_ORIGIN_OPJU_PAYLOAD_FOR_DOCTOR_PROBE")
        return True

    def lt_str(self, var: str) -> str:
        if var == "%H":
            return self.active_window
        return self.lt_vars.get(var, "")

    def lt_float(self, expr: str) -> float:
        ex = str(expr).strip()
        if ex == "@V":
            return self.version_float
        if "run.LoadOC" in ex:
            src_var = "__so_comp_oc$" if "__so_comp_oc$" in ex else "__sciorigin_oc_src$"
            if src_var == "__so_comp_oc$" and "layout_compose" in self.fail_probes:
                return -1.0
            if src_var == "__sciorigin_oc_src$" and "origin_c_bridge" in self.fail_probes:
                return -1.0
            return 0.0
        if "sciorigin_enum_operations" in ex:
            if "origin_c_bridge" in self.fail_probes:
                return -1.0
            return 0.0
        if "layer.is3D" in ex:
            return 0.0
        if "page.width" in ex:
            return 4.0
        return 0.0

    def lt_exec(self, cmd: str) -> None:
        self.commands.append(cmd)
        if "win -t layout" in cmd:
            m = re.search(r'win\s+-t\s+layout\s+\S+\s+"([^"]+)"', cmd)
            self.active_window = m.group(1) if m else "Layout1"
            return
        if "expGraph" in cmd:
            m_type = re.search(r"type:=(\w+)", cmd)
            m_fn = re.search(r'filename:="([^"]+)"', cmd)
            m_path = re.search(r'path:="([^"]+)"', cmd)
            if not (m_type and m_fn and m_path):
                return
            fmt = m_type.group(1).lower()
            stem = m_fn.group(1)
            raw_dir = m_path.group(1)
            if raw_dir.startswith("%(") and raw_dir.endswith(")"):
                var_nm = raw_dir[2:-1]
                out_dir = Path(self.lt_vars.get(var_nm, ""))
            else:
                out_dir = Path(raw_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            if fmt == "png":
                if "com_text_overline" in self.fail_probes:
                    return
                out_f = out_dir / f"{stem}.png"
                out_f.write_bytes(_make_probe_png_bytes(with_overline=self.with_overline))
                self.lt_vars["__LASTEXP"] = str(out_f)
            elif fmt == "tif":
                if "export_lzw_tiff_pdf" in self.fail_probes:
                    return
                out_f = out_dir / f"{stem}.tif"
                out_f.write_bytes(_make_rgb_lzw_tiff_bytes())
                self.lt_vars["__LASTEXP"] = str(out_f)
            elif fmt == "pdf":
                if "export_lzw_tiff_pdf" in self.fail_probes:
                    return
                out_f = out_dir / f"{stem}.pdf"
                out_f.write_bytes(b"%PDF-1.4\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF\n")
                self.lt_vars["__LASTEXP"] = str(out_f)


class TestV95CompatLiveDoctor(unittest.TestCase):
    def test_l0_leaf_invariant_zero_sibling_and_zero_numpy_pandas(self) -> None:
        src = (SCRIPTS_DIR / "origin_compat.py").read_text(encoding="utf-8")
        tree = ast.parse(src, filename="origin_compat.py")
        sibling_names = {
            p.stem
            for p in SCRIPTS_DIR.glob("*.py")
            if p.stem != "origin_compat"
        } | {"packs"}
        forbidden_heavy = {"numpy", "pandas"}
        found_bad: List[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in sibling_names or root in forbidden_heavy:
                        found_bad.append(f"import {alias.name} (line {node.lineno})")
            elif isinstance(node, ast.ImportFrom):
                mod = (node.module or "").split(".")[0]
                if mod in sibling_names or mod in forbidden_heavy:
                    found_bad.append(f"from {node.module} import ... (line {node.lineno})")
        self.assertEqual(found_bad, [], f"origin_compat.py violated L0 leaf invariant: {found_bad}")

    def test_registry_non_c_drive_bundled_python_edition_and_summary_zh(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            custom_install = td_p / "OriginPro2025"
            custom_install.mkdir(parents=True)
            exe_p = custom_install / "Origin64.exe"
            exe_p.write_bytes(b"MZ")
            py_dir = custom_install / "Python"
            py_dir.mkdir()
            bundled_py = py_dir / "python.exe"
            bundled_py.write_bytes(b"MZ")

            le_install = td_p / "Origin2022_Learning"
            le_install.mkdir()
            (le_install / "OriginLE64.exe").write_bytes(b"MZ")

            fake_com = {
                "Origin.ApplicationSI": {
                    "clsid": "{TEST-CLSID}",
                    "raw": f'"{exe_p}" /Automation',
                    "exe": str(exe_p),
                }
            }
            fake_reg = [
                {
                    "hive": "HKCU",
                    "key": r"SOFTWARE\OriginLab\Origin 10.2",
                    "version_float": 10.2,
                    "release_name": "Origin 2025",
                    "values": {
                        "Language": "C",
                        "InstallDir": str(custom_install),
                        "Edition": "OriginPro",
                    },
                },
                {
                    "hive": "HKLM",
                    "key": r"SOFTWARE\OriginLab\Origin 9.9",
                    "version_float": 9.9,
                    "release_name": "Origin 2022",
                    "values": {
                        "Path": str(le_install),
                    },
                },
            ]
            cache_file = td_p / "empty_cache.json"

            with (
                mock.patch.object(oc, "_scan_windows_origin_registry", return_value=(fake_com, str(exe_p), fake_reg)),
                mock.patch.object(oc, "_default_origin_scan_roots", return_value=[]),
                mock.patch.object(oc, "discover_local_origin_assets", return_value={"user_files_dir": None, "counts": {}}),
                mock.patch.object(sys, "platform", "win32"),
                mock.patch.dict(os.environ, {"ORIGINSCI_PROFILE_CACHE": str(cache_file)}, clear=False),
            ):
                info = oc.detect_installed_origins()

            self.assertEqual(info["capabilities"]["version_float"], 10.2)
            self.assertEqual(info["capabilities"]["edition"], "OriginPro")
            self.assertEqual(info["capabilities"]["ui_language"], "C")
            self.assertTrue(info["capabilities"]["needs_com_text_shield"])
            self.assertEqual(len(info["installed_folders"]), 2)
            self.assertIn(str(bundled_py.resolve()), info["bundled_pythons"])

            editions = {Path(f["folder"]).name: f["edition"] for f in info["installed_folders"]}
            self.assertEqual(editions["OriginPro2025"], "OriginPro")
            self.assertEqual(editions["Origin2022_Learning"], "Learning Edition")

            self.assertIn("OriginPro 2025", info["summary_zh"])
            self.assertIn("中文界面", info["summary_zh"])
            self.assertIn("2021–2026+ 一等支持", info["summary_zh"])
            self.assertIn("OriginPro 2025", info["summary_en"])

    def test_overline_detector_present_and_absent(self) -> None:
        res_with = oc._detect_text_overline_in_png(_make_probe_png_bytes(with_overline=True))
        self.assertEqual(res_with["status"], "pass")
        self.assertTrue(res_with["overline_detected"])
        self.assertTrue(res_with["needs_com_text_shield"])

        res_clean = oc._detect_text_overline_in_png(_make_probe_png_bytes(with_overline=False))
        self.assertEqual(res_clean["status"], "pass")
        self.assertFalse(res_clean["overline_detected"])
        self.assertFalse(res_clean["needs_com_text_shield"])

    def test_live_6_probes_zero_overline_cache_roundtrip_invalidation_and_auto_consult(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            install_dir = td_p / "OriginPro2025"
            install_dir.mkdir()
            exe_p = install_dir / "Origin64.exe"
            exe_p.write_bytes(b"MZ")
            cache_file = td_p / "live_profile_v1.json"
            report_file = td_p / "compat_report.json"

            fake_com = {"Origin.ApplicationSI": {"clsid": "{X}", "raw": str(exe_p), "exe": str(exe_p)}}
            fake_reg = [
                {
                    "hive": "HKCU",
                    "key": r"SOFTWARE\OriginLab\Origin 10.2",
                    "version_float": 10.2,
                    "release_name": "Origin 2025",
                    "values": {"Language": "C", "InstallDir": str(install_dir)},
                }
            ]
            factory_calls = {"n": 0}

            def _make_op() -> _FakeOriginApp:
                factory_calls["n"] += 1
                return _FakeOriginApp(version_float=10.2, with_overline=False)

            with (
                mock.patch.object(oc, "_scan_windows_origin_registry", return_value=(fake_com, str(exe_p), fake_reg)),
                mock.patch.object(oc, "_read_active_com_server_exe", return_value=str(exe_p)),
                mock.patch.object(oc, "_default_origin_scan_roots", return_value=[]),
                mock.patch.object(oc, "discover_local_origin_assets", return_value={"user_files_dir": None, "counts": {}}),
                mock.patch.object(oc, "_pkg_version_safe", side_effect=lambda n: "1.1.15" if n == "originpro" else "1.2.5"),
                mock.patch.object(sys, "platform", "win32"),
                mock.patch.dict(os.environ, {"ORIGINSCI_PROFILE_CACHE": str(cache_file)}, clear=False),
            ):
                # 1. Fresh run executes all 6 probes and writes cache + anonymized report
                res = oc.run_live_doctor_probes(op_factory=_make_op, report_path=report_file, force_refresh=False)
                self.assertEqual(factory_calls["n"], 1)
                self.assertEqual(res["status"], "ok")
                self.assertTrue(res["live_session_executed"])
                self.assertFalse(res["from_cache"])
                self.assertEqual(res["passed_probes"], 6)
                self.assertFalse(res["needs_com_text_shield"])
                self.assertEqual(res["capabilities"]["verification_status"], "live_verified")
                self.assertFalse(res["capabilities"]["needs_com_text_shield"])
                for pname in (
                    "save_opju",
                    "origin_c_bridge",
                    "com_text_overline",
                    "theme_gradient",
                    "layout_compose",
                    "export_lzw_tiff_pdf",
                ):
                    self.assertEqual(res["probes"][pname]["status"], "pass", f"Probe {pname} failed: {res['probes'][pname]}")

                # 2. Cache file exists & round-trips cleanly
                self.assertTrue(cache_file.is_file())
                loaded = oc.load_cached_live_profile(
                    com_exe=str(exe_p),
                    version_float=10.2,
                    originpro_version="1.1.15",
                )
                self.assertIsNotNone(loaded)
                assert loaded is not None
                self.assertFalse(loaded["needs_com_text_shield"])
                self.assertEqual(loaded["verification_status"], "live_verified")

                # 3. Cache invalidates on version, originpro_version, or com_exe change
                self.assertIsNone(oc.load_cached_live_profile(com_exe=str(exe_p), version_float=10.3, originpro_version="1.1.15"))
                self.assertIsNone(oc.load_cached_live_profile(com_exe=str(exe_p), version_float=10.2, originpro_version="1.2.0"))
                self.assertIsNone(oc.load_cached_live_profile(com_exe=r"E:\Other\Origin64.exe", version_float=10.2, originpro_version="1.1.15"))

                # 4. Second call without force_refresh hits cache (0 extra factory calls)
                res_cached = oc.run_live_doctor_probes(op_factory=_make_op, force_refresh=False)
                self.assertEqual(factory_calls["n"], 1)
                self.assertTrue(res_cached["from_cache"])
                self.assertFalse(res_cached["live_session_executed"])
                self.assertFalse(res_cached["needs_com_text_shield"])

                # 5. force_refresh=True bypasses cache
                res_refreshed = oc.run_live_doctor_probes(op_factory=_make_op, force_refresh=True)
                self.assertEqual(factory_calls["n"], 2)
                self.assertFalse(res_refreshed["from_cache"])
                self.assertTrue(res_refreshed["live_session_executed"])

                # 6. Static detect_installed_origins() automatically consults cache -> upgrades 10.2 to live_verified + shield=False
                static_after = oc.detect_installed_origins()
                self.assertTrue(static_after["live_profile_cached"])
                self.assertEqual(static_after["capabilities"]["verification_status"], "live_verified")
                self.assertFalse(static_after["capabilities"]["needs_com_text_shield"])
                self.assertEqual(static_after["capability_matrix"]["save_opju"]["evidence"], "live")
                self.assertIn("已命中本机实测缓存档案", static_after["summary_zh"])

                # 7. detect_live_session_capabilities() also consults cache -> live_verified + shield=False
                caps_live = oc.detect_live_session_capabilities(_FakeOriginApp(version_float=10.2))
                self.assertEqual(caps_live.verification_status, "live_verified")
                self.assertFalse(caps_live.needs_com_text_shield)

                # 8. Anonymized report privacy check: ZERO private user paths, hostnames, usernames, or com_exe!
                self.assertTrue(report_file.is_file())
                raw_report_txt = report_file.read_text(encoding="utf-8")
                rep_obj = json.loads(raw_report_txt)
                self.assertEqual(rep_obj["origin_release"], "Origin 2025")
                self.assertEqual(rep_obj["version_float"], 10.2)
                self.assertEqual(rep_obj["ui_language"], "C")
                self.assertEqual(rep_obj["edition"], "OriginPro")
                self.assertEqual(rep_obj["originpro_version"], "1.1.15")
                self.assertFalse(rep_obj["needs_com_text_shield"])
                self.assertEqual(len(rep_obj["probes"]), 6)

                priv_re = re.compile(r"(?:[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/)")
                self.assertIsNone(priv_re.search(raw_report_txt), f"Private path leaked in anonymized report: {raw_report_txt}")
                self.assertNotIn(str(exe_p), raw_report_txt)
                self.assertNotIn(str(td_p), raw_report_txt)
                host = socket.gethostname()
                if len(host) >= 4:
                    self.assertNotIn(host.lower(), raw_report_txt.lower())
                user_env = os.environ.get("USERNAME") or os.environ.get("USER") or ""
                if len(user_env) >= 4 and user_env.lower() not in {"origin", "python", "pass", "true", "false"}:
                    self.assertNotIn(user_env.lower(), raw_report_txt.lower())

    def test_live_probes_overline_detected_and_missing_pil_safe_default(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache_file = Path(td) / "ovl_cache.json"
            with (
                mock.patch.object(oc, "_scan_windows_origin_registry", return_value=({}, "", [])),
                mock.patch.object(oc, "_read_active_com_server_exe", return_value=""),
                mock.patch.object(oc, "_default_origin_scan_roots", return_value=[]),
                mock.patch.object(oc, "discover_local_origin_assets", return_value={"user_files_dir": None, "counts": {}}),
                mock.patch.dict(os.environ, {"ORIGINSCI_PROFILE_CACHE": str(cache_file)}, clear=False),
            ):
                # Case A: COM overline present -> probe passes, needs_com_text_shield=True
                res_ovl = oc.run_live_doctor_probes(
                    op_factory=lambda: _FakeOriginApp(version_float=10.1, with_overline=True),
                    force_refresh=True,
                )
                self.assertEqual(res_ovl["probes"]["com_text_overline"]["status"], "pass")
                self.assertTrue(res_ovl["probes"]["com_text_overline"]["overline_detected"])
                self.assertTrue(res_ovl["needs_com_text_shield"])
                self.assertTrue(res_ovl["capabilities"]["needs_com_text_shield"])

                # Case B: Pillow (PIL) missing -> com_text_overline is 'unknown' and defaults needs_com_text_shield=True
                real_find_spec = importlib.util.find_spec

                def _no_pil_find_spec(name: str, *args: Any, **kwargs: Any) -> Any:
                    if name == "PIL":
                        return None
                    return real_find_spec(name, *args, **kwargs)

                with mock.patch.object(importlib.util, "find_spec", side_effect=_no_pil_find_spec):
                    res_nopil = oc.run_live_doctor_probes(
                        op_factory=lambda: _FakeOriginApp(version_float=10.1, with_overline=False),
                        force_refresh=True,
                    )
                self.assertEqual(res_nopil["probes"]["com_text_overline"]["status"], "unknown")
                self.assertIsNone(res_nopil["probes"]["com_text_overline"]["overline_detected"])
                self.assertTrue(res_nopil["needs_com_text_shield"])

                # Case C: Single probe failure is isolated; remaining 5 probes still pass cleanly
                res_part = oc.run_live_doctor_probes(
                    op_factory=lambda: _FakeOriginApp(version_float=10.2, with_overline=False, fail_probes={"layout_compose"}),
                    force_refresh=True,
                )
                self.assertEqual(res_part["status"], "partial")
                self.assertEqual(res_part["capabilities"]["verification_status"], "live_partial")
                self.assertEqual(res_part["probes"]["layout_compose"]["status"], "fail")
                self.assertEqual(res_part["passed_probes"], 5)

    def test_summary_zh_missing_originpro_and_non_windows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            install_dir = td_p / "OriginPro2024"
            install_dir.mkdir()
            exe_p = install_dir / "Origin64.exe"
            exe_p.write_bytes(b"MZ")
            py_dir = install_dir / "Python"
            py_dir.mkdir()
            bundled_py = py_dir / "python.exe"
            bundled_py.write_bytes(b"MZ")

            fake_com = {"Origin.ApplicationSI": {"clsid": "{X}", "raw": str(exe_p), "exe": str(exe_p)}}
            fake_reg = [
                {
                    "hive": "HKCU",
                    "key": r"SOFTWARE\OriginLab\Origin 10.1",
                    "version_float": 10.1,
                    "release_name": "Origin 2024",
                    "values": {"Language": "C", "InstallDir": str(install_dir)},
                }
            ]
            real_find_spec = importlib.util.find_spec

            def _no_op_spec(name: str, *args: Any, **kwargs: Any) -> Any:
                if name in ("originpro", "OriginExt"):
                    return None
                return real_find_spec(name, *args, **kwargs)

            with (
                mock.patch.object(oc, "_scan_windows_origin_registry", return_value=(fake_com, str(exe_p), fake_reg)),
                mock.patch.object(oc, "_default_origin_scan_roots", return_value=[]),
                mock.patch.object(oc, "discover_local_origin_assets", return_value={"user_files_dir": None, "counts": {}}),
                mock.patch.object(importlib.util, "find_spec", side_effect=_no_op_spec),
                mock.patch.object(sys, "platform", "win32"),
                mock.patch.dict(os.environ, {"ORIGINSCI_PROFILE_CACHE": str(td_p / "c.json")}, clear=False),
            ):
                info = oc.detect_installed_origins()
            self.assertFalse(info["ready_for_native_run"])
            self.assertIn("-m pip install originpro", info["summary_zh"])
            self.assertIn("$env:SCIORIGIN_PYTHON", info["summary_zh"])

            # Non-Windows fallback includes summary_zh / summary_en / bundled_pythons / live_profile_cached
            with (
                mock.patch.object(sys, "platform", "darwin"),
                mock.patch.object(oc, "discover_local_origin_assets", return_value={"user_files_dir": None, "counts": {}}),
            ):
                info_mac = oc.detect_installed_origins()
            self.assertEqual(info_mac["recommended_execution_mode"], "offline_preview")
            self.assertIn("--skip-origin", info_mac["summary_zh"])
            self.assertIn("--skip-origin", info_mac["summary_en"])
            self.assertEqual(info_mac["bundled_pythons"], [])
            self.assertFalse(info_mac["live_profile_cached"])

    def test_ps1_launcher_ast_parse_ascii_and_routing_contracts(self) -> None:
        ps1_text = PS1_PATH.read_text(encoding="utf-8")
        # 1. Strictly 100% ASCII for PowerShell 5.1 locale safety
        non_ascii = [(i + 1, ch) for i, ch in enumerate(ps1_text) if ord(ch) >= 128]
        self.assertEqual(non_ascii, [], f"invoke_sciorigin.ps1 contains non-ASCII characters: {non_ascii[:5]}")

        # 2. Subcommand & routing checks
        m_known = re.search(r"\$KnownSubCmds\s*=\s*@\(([^)]+)\)", ps1_text)
        self.assertIsNotNone(m_known)
        assert m_known is not None
        known_cmds = set(re.findall(r'"([^"]+)"', m_known.group(1)))
        self.assertIn("propose", known_cmds)
        self.assertIn("doctor", known_cmds)
        self.assertIn("check-origin", known_cmds)

        # propose must NOT be inside the $NeedsOriginPro subcommand array
        m_needs = re.search(r"\$NeedsOriginPro\s*=\s*.*?\)", ps1_text, flags=re.DOTALL)
        self.assertIsNotNone(m_needs)
        assert m_needs is not None
        self.assertNotIn('"propose"', m_needs.group(0))
        self.assertIn("$DoctorLive", ps1_text)
        self.assertIn("--live", ps1_text)
        self.assertIn("Add-OriginBundledPythonCandidates", ps1_text)
        self.assertIn("-m pip install originpro", ps1_text)
        self.assertIn("SCIORIGIN_PYTHON", ps1_text)

        # 3. Real PowerShell AST syntax parse check on Windows
        if sys.platform == "win32":
            ps_cmd = (
                "$errs = $null; $toks = $null; "
                f"$null = [System.Management.Automation.Language.Parser]::ParseFile('{PS1_PATH}', [ref]$toks, [ref]$errs); "
                "if ($errs -and $errs.Count -gt 0) { $errs | ForEach-Object { Write-Error $_.Message }; exit 1 } "
                "Write-Output 'AST_OK'"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"PS1 AST parse failed: {proc.stdout} {proc.stderr}")
            self.assertIn("AST_OK", proc.stdout)

            # 4. Verify ERR_PYTHON_INVALID emits copy-pasteable hint JSON
            env_bad = dict(os.environ, SCIORIGIN_PYTHON=r"Z:\__nonexistent_originsci_py__\python.exe")
            proc_err = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS1_PATH), "doctor"],
                capture_output=True,
                text=True,
                env=env_bad,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc_err.returncode, 2)
            err_json = json.loads(proc_err.stdout)
            self.assertEqual(err_json["error_code"], "ERR_PYTHON_INVALID")
            self.assertIn("$env:SCIORIGIN_PYTHON", err_json["hint"])


if __name__ == "__main__":
    unittest.main()
