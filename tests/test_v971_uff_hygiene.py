"""
v9.7.1 UFF Hygiene Guard, Export Path Binding, Static Guard, and Backup-Vault Cleanup/Rollback Tests.

Covers:
1. `bound_origin_export_dir` hard-fails on missing/mismatched LabTalk binding (no raw-path fallback).
2. `inspect_active_origin_readonly` fails safely with `ERR_ACTIVE_ORIGIN_STATE_UNKNOWN` when `doc.modified` is unreadable.
3. `origin_extension` rejects `template_saveas`, `window_saveas`, and `changeUFF` with explicit UFF mutation diagnostics.
4. `tools/repo_guard.py` `COM-15` & `COM-16` turn RED on historical bad cases and stay GREEN on safe patterns.
5. `OriginUffHygieneGuard` restores guarded UFF files bit-for-bit in exclusive mode and skips restore on concurrent GUI / unverified inventory / env opt-out.
6. `OriginModalWatchdog` detects foreign concurrent Origin PIDs and `_terminate_owned_origin_pid` refuses mismatched creation times.
7. `clean_origin_uff` & `rollback_origin_uff`: vault-outside-UFF validation, running-Origin refusal, byte-preserving XML `<T>` splice, UTF-16 LE BOM + CRLF `MRFiles.ini`, UTF-8 BOM + CRLF `OriginProjHistory.txt`, stray mangled export quarantine, idempotent rollback, and 3-state `ERR_UFF_ROLLBACK_CONFLICT`.
8. Zero-numpy CLI fast paths (`doctor --uff-audit`, `uff-clean --dry-run`, `uff-rollback --dry-run`).
9. Host live OriginPro gate proving zero UFF pollution across a real `origin_session()` render/export/save (runs when OriginPro is available and no pre-existing interactive Origin is open).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
TOOLS_DIR = REPO_ROOT / "tools"
for _p in (SCRIPTS_DIR, TOOLS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import origin_builder as ob
import origin_compat as oc
import origin_extension as oe
import repo_guard


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _make_sample_uff(base: Path) -> dict:
    """Create a realistic OriginPro 2024 synthetic UFF matching exact real encodings (UTF-8 XML, UTF-16 LE INI, UTF-8 BOM History)."""
    uff = base / "OriginUFF"
    (uff / "模板").mkdir(parents=True, exist_ok=True)
    (uff / "Themes" / "AnalysisAndReportTable").mkdir(parents=True, exist_ok=True)

    # Personal native templates inside UFF
    (uff / "GITTnew.otpu").write_bytes(b"OTPU_USER_1")
    (uff / "模板" / "XPS-C1S模板.otpu").write_bytes(b"OTPU_USER_2")

    # Existing external personal template (should be KEPT by default!)
    ext_personal = base / "MyPersonalLabTemplates"
    ext_personal.mkdir(parents=True, exist_ok=True)
    (ext_personal / "PersonalExternal.otpu").write_bytes(b"OTPU_PERSONAL_EXT")

    # External confirmed automation batch root
    ext_batch = base / "SciOrigin_Template_Batch" / "P01"
    ext_batch.mkdir(parents=True, exist_ok=True)
    (ext_batch / "P01_Rate.otpu").write_bytes(b"OTPU_BATCH_1")

    # Dead external directory (file missing, drive exists)
    dead_dir = base / "DeletedKit"

    xml_text = (
        '<?xml version="1.0"?>\n'
        '<OriginStorage><Graph DataID="3" Init="1">'
        '<T Label="XPS-C1S模板.otpu"><Path>.\\模板\\</Path><Category>C1S</Category>'
        '<E><DisplayName/><Description>XPS C1s模板</Description></E><ShowInMenu>1</ShowInMenu></T>'
        '<T Label="GITTnew.otpu"><Category>UserDefined</Category><ShowInMenu>1</ShowInMenu></T>'
        f'<T Label="PersonalExternal.otpu"><Path>{ext_personal}\\</Path><Category>UserDefined</Category><ShowInMenu>1</ShowInMenu></T>'
        '<T Label="NetShare.otpu"><Path>\\\\offline-server-nonexistent\\share\\</Path><Category>UserDefined</Category><ShowInMenu>1</ShowInMenu></T>'
        f'<T Label="P01_Rate.otpu"><Path>{ext_batch}\\</Path><Category>UserDefined</Category><ShowInMenu>1</ShowInMenu></T>'
        f'<T Label="DeadTpl.otpu"><Path>{dead_dir}\\</Path><Category>LabTemplates</Category><ShowInMenu>1</ShowInMenu></T>'
        '</Graph><Workbook DataID="2" Init="1"/><Matrixbook DataID="5" Init="1"/></OriginStorage>'
    )
    xml_path = uff / "user_templates.xml"
    xml_path.write_bytes(xml_text.encode("utf-8"))

    # Real user .opju on disk
    user_opju = base / "Thesis_Fig1.opju"
    user_opju.write_bytes(b"CPYUA_USER_PROJ")

    # UTF-16 LE BOM + CRLF MRFiles.ini (matches real OriginPro 2024!)
    mr_text = (
        "\r\n[Recent Exports]\r\n"
        "File1=expGraph: <上次使用的>\r\n"
        "[Recent Graphs]\r\n"
        f"File1={ext_batch}\\P01_Rate.otpu\r\n"
        f"File2={uff}\\GITTnew.otpu\r\n"
        "[Recent File List]\r\n"
        "File1=C:\\Users\\demo\\AppData\\Local\\Temp\\sciorigin_compose_abc\\staged.opju\r\n"
        "File2=D:\\Work\\fig\\_staging\\.tx_work_1234_abcd\\tmp.opju\r\n"
        f"File3={user_opju}\r\n"
    )
    mr_path = uff / "MRFiles.ini"
    mr_path.write_bytes(b"\xff\xfe" + mr_text.encode("utf-16-le"))

    # UTF-8 BOM + CRLF OriginProjHistory.txt (matches real OriginPro 2024!)
    hist_text = (
        f"2026-12-27 {user_opju}\r\n"
        "2026-12-28 C:\\Users\\demo\\AppData\\Local\\Temp\\sciorigin_v97_live\\tmp.opju\r\n"
        "2026-12-28 D:\\Work\\xrd\\_staging\\.tx_work_999_aa\\xrd.opju\r\n"
    )
    hist_path = uff / "OriginProjHistory.txt"
    hist_path.write_bytes(b"\xef\xbb\xbf" + hist_text.encode("utf-8"))

    # OIMG.INI & CustomColors.ini
    (uff / "OIMG.INI").write_text("[TIF]\r\nDotsPerInch=600\r\n", encoding="utf-8")
    (uff / "CustomColors.ini").write_text("[Colors]\r\nColor0=255\r\n", encoding="utf-8")

    # Stray backslash-eaten export file + real user figure (real figure MUST NOT be touched!)
    stray_pdf = uff / "CUsersdemoDesktopplot_20261116_tafel.pdf"
    stray_pdf.write_bytes(b"%PDF-1.4 STRAY_MANGLED")
    real_tif = uff / "FGS-1-6 FTIR.tif"
    real_tif.write_bytes(b"II*\x00REAL_USER_TIF")

    return {
        "uff": uff,
        "xml_path": xml_path,
        "mr_path": mr_path,
        "hist_path": hist_path,
        "ext_personal": ext_personal,
        "ext_batch": ext_batch.parent,
        "user_opju": user_opju,
        "stray_pdf": stray_pdf,
        "real_tif": real_tif,
    }


class TestV971UffHygiene(unittest.TestCase):
    def test_01_bound_origin_export_dir_forbids_raw_path_fallback(self):
        with tempfile.TemporaryDirectory(prefix="sciorigin_test_expdir_") as td:
            out_dir = Path(td) / "sub_dir"

            # 1. Missing set_lt_str must fail closed (never fall back to raw Windows path)
            class _NoSetOp:
                def lt_exec(self, _cmd: str) -> None:
                    pass

            with self.assertRaisesRegex(RuntimeError, "ERR_EXPORT_DIR_BIND_FAILED"):
                with oc.bound_origin_export_dir(_NoSetOp(), out_dir):
                    pass

            # 2. Mismatched readback must fail closed
            class _BadReadbackOp:
                def set_lt_str(self, _k: str, _v: str) -> None:
                    pass

                def get_lt_str(self, _k: str) -> str:
                    return "C:\\Wrong\\Dir"

                def lt_exec(self, _cmd: str) -> None:
                    pass

            with self.assertRaisesRegex(RuntimeError, "ERR_EXPORT_DIR_BIND_FAILED"):
                with oc.bound_origin_export_dir(_BadReadbackOp(), out_dir):
                    pass

            # 3. Valid op binds, verifies, yields %(__so_exp_dir$), and cleans up in finally
            class _GoodOp:
                def __init__(self) -> None:
                    self.vars: dict[str, str] = {}
                    self.cmds: list[str] = []

                def set_lt_str(self, k: str, v: str) -> None:
                    self.vars[k] = v

                def get_lt_str(self, k: str) -> str:
                    return self.vars.get(k, "")

                def lt_exec(self, cmd: str) -> None:
                    self.cmds.append(cmd)

            good = _GoodOp()
            with oc.bound_origin_export_dir(good, out_dir) as arg:
                self.assertEqual(arg, "%(__so_exp_dir$)")
                self.assertEqual(Path(good.vars["__so_exp_dir$"]).resolve(), out_dir.resolve())
            self.assertIn("del -vs __so_exp_dir$;", good.cmds)

    def test_02_inspect_active_origin_readonly_rejects_unknown_modified_state(self):
        if os.name != "nt":
            self.skipTest("Windows-only COM inspection test")

        class _FakeApp:
            def LTStr(self, expr: str) -> str:
                return {"%X": "D:\\Proj", "%G": "Fig1.opju", "%H": "Graph1"}.get(expr, "")

            def LTVar(self, _expr: str):
                return None  # unreadable doc.modified

        fake_pythoncom = types.SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None)
        fake_w32_client = types.SimpleNamespace(GetActiveObject=lambda _progid: _FakeApp())
        fake_w32 = types.SimpleNamespace(client=fake_w32_client)
        with mock.patch.dict(
            sys.modules,
            {"pythoncom": fake_pythoncom, "win32com": fake_w32, "win32com.client": fake_w32_client},
        ):
            res = oc.inspect_active_origin_readonly()
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error_code"], "ERR_ACTIVE_ORIGIN_STATE_UNKNOWN")

    def test_03_origin_extension_rejects_global_uff_mutation_commands(self):
        bad_scripts = [
            'template_saveas pg:=[Graph1] template:="P01" filepath:="D:\\tmp";',
            'window_saveas pg:=Graph1 fname:="X" filepath:="D:\\tmp";',
            'changeUFF path:="C:\\tmp" copy:=0;',
            'layer.frame = 1;\ntemplate_saveas template:="Sneak";',
        ]
        for src in bad_scripts:
            with self.assertRaises(oe.OriginExtensionError) as ctx:
                oe.parse_origin_extension_labtalk(src)
            self.assertEqual(ctx.exception.code, "ERR_EXTENSION_COMMAND")
            self.assertIn("user_templates.xml", str(ctx.exception))

    def test_04_repo_guard_com15_and_com16_fail_red_on_historical_bad_cases(self):
        rules = {code: rx for code, rx, _msg in repo_guard.COM_STRING_RULES}
        self.assertIn("COM-15", rules)
        self.assertIn("COM-16", rules)

        # Historical bad cases MUST trigger RED
        for bad_lt in (
            'template_saveas pg:=[Graph1] category:="UserDefined" template:="P01";',
            'template_saveas;',
            'window_saveas pg:=Graph1 fname:="Foo" filepath:="C:\\tmp";',
            'changeUFF path:="C:\\tmp" copy:=0;',
        ):
            self.assertIsNotNone(rules["COM-15"].search(bad_lt), f"COM-15 must reject: {bad_lt}")

        for bad_exp in (
            'expGraph type:=pdf filename:="a" path:="C:\\Users\\demo\\out" -sw;',
            'expGraph type:=tif filename:="a" path:="__EXPR__" overwrite:=replace -sw;',
            "expGraph type:=png filename:='a' path:='C:\\Users\\demo\\out' -sw;",
            'expGraph type:=tif filename:="a" path:= "C:\\Users\\demo\\out" -sw;',
            'expGraph type:=tif filename:="a" path:=C:\\Users\\demo\\out -sw;',
        ):
            self.assertIsNotNone(rules["COM-16"].search(bad_exp), f"COM-16 must reject: {bad_exp}")

        # Safe patterns MUST stay GREEN
        self.assertIsNone(rules["COM-15"].search("template_saveas"))  # plain registry key name, not LabTalk cmd
        self.assertIsNone(
            rules["COM-16"].search('expGraph type:=tif filename:="tmp" path:="%(__so_exp_dir$)" overwrite:=replace -sw;')
        )

    def test_05_uff_hygiene_guard_exclusive_capture_and_restore_roundtrip(self):
        with tempfile.TemporaryDirectory(prefix="sciorigin_test_guard_") as td:
            fx = _make_sample_uff(Path(td))
            uff = fx["uff"]
            orig_hashes = {
                name: _sha(uff / name)
                for name in ("user_templates.xml", "MRFiles.ini", "OriginProjHistory.txt", "OIMG.INI", "CustomColors.ini")
            }
            opdf = uff / "OPDF.INI"
            self.assertFalse(opdf.exists())

            empty_inv = lambda: oc.OriginProcessInventory(status="complete", processes=(), errors=())
            guard = oc.OriginUffHygieneGuard(uff_dir=uff, enabled=True, guard_registry=False, inventory_fn=empty_inv)
            cap = guard.capture_before()
            self.assertEqual(cap["status"], "captured")
            self.assertTrue(cap["exclusive_eligible"])

            # Simulate headless OriginPro mutating every guarded file + creating OPDF.INI
            (uff / "user_templates.xml").write_bytes(b"<OriginStorage><Graph/></OriginStorage>")
            (uff / "MRFiles.ini").write_bytes(b"\xff\xfe" + "[Recent File List]\r\nFile1=C:\\temp\\bad.opju\r\n".encode("utf-16-le"))
            (uff / "OriginProjHistory.txt").write_bytes(b"\xef\xbb\xbf2026-12-28 C:\\temp\\bad.opju\r\n")
            (uff / "OIMG.INI").write_text("[PNG]\r\nDotsPerInch=120\r\n", encoding="utf-8")
            (uff / "CustomColors.ini").write_text("[Colors]\r\nColor0=999\r\n", encoding="utf-8")
            opdf.write_text("[pdf]\r\nEmbed=1\r\n", encoding="utf-8")

            rep = guard.restore_after(foreign_origin_seen=False)
            self.assertEqual(rep["status"], "restored")
            self.assertEqual(len(rep["restored_files"]), 6)
            for name, expected_sha in orig_hashes.items():
                self.assertEqual(_sha(uff / name), expected_sha, f"{name} must be restored bit-for-bit")
            self.assertFalse(opdf.exists(), "Newly created OPDF.INI should be removed on restore")

    def test_06_uff_hygiene_guard_skips_on_concurrent_gui_or_unverified_inventory(self):
        with tempfile.TemporaryDirectory(prefix="sciorigin_test_conc_") as td:
            fx = _make_sample_uff(Path(td))
            uff = fx["uff"]
            oimg = uff / "OIMG.INI"

            # Case A: Pre-existing GUI Origin before launch -> NEVER overwrite
            busy_inv = lambda: oc.OriginProcessInventory(
                status="complete", processes=(oc.OriginProcessInfo(pid=4242),), errors=()
            )
            g_a = oc.OriginUffHygieneGuard(uff_dir=uff, enabled=True, guard_registry=False, inventory_fn=busy_inv)
            cap_a = g_a.capture_before()
            self.assertEqual(cap_a["reason"], "concurrent_gui_before")
            oimg.write_text("[TIF]\r\nDotsPerInch=300\r\n", encoding="utf-8")
            rep_a = g_a.restore_after()
            self.assertEqual(rep_a["status"], "skipped")
            self.assertIn("DotsPerInch=300", oimg.read_text(encoding="utf-8"))

            # Case B: Zero PIDs before, but user opens GUI mid-session (foreign_origin_seen=True) -> NEVER overwrite!
            empty_inv = lambda: oc.OriginProcessInventory(status="complete", processes=(), errors=())
            g_b = oc.OriginUffHygieneGuard(uff_dir=uff, enabled=True, guard_registry=False, inventory_fn=empty_inv)
            self.assertEqual(g_b.capture_before()["status"], "captured")
            oimg.write_text("[TIF]\r\nDotsPerInch=450\r\n", encoding="utf-8")
            rep_b = g_b.restore_after(foreign_origin_seen=True)
            self.assertEqual(rep_b["status"], "skipped_concurrent_gui")
            self.assertIn("DotsPerInch=450", oimg.read_text(encoding="utf-8"))

            # Case C: Unknown inventory -> NEVER overwrite
            unk_inv = lambda: oc.OriginProcessInventory(status="unknown", processes=(), errors=("access denied",))
            g_c = oc.OriginUffHygieneGuard(uff_dir=uff, enabled=True, guard_registry=False, inventory_fn=unk_inv)
            self.assertEqual(g_c.capture_before()["reason"], "inventory_unverified_before")

            # Case D: Env opt-out
            with mock.patch.dict(os.environ, {"SCIORIGIN_DISABLE_UFF_GUARD": "1"}):
                g_d = oc.OriginUffHygieneGuard(uff_dir=uff, guard_registry=False, inventory_fn=empty_inv)
                self.assertEqual(g_d.capture_before()["status"], "disabled")
                self.assertEqual(g_d.restore_after()["status"], "disabled")

    def test_07_modal_watchdog_foreign_pid_tracking_and_creation_time_guard(self):
        # Watchdog sees foreign PID 999 while scoped to target_pids=[200]
        wd = oc.OriginModalWatchdog(
            [200],
            poll_interval_s=0.02,
            confirm_s=1.0,
            enabled=True,
            dialog_finder=lambda _pids: [],
            process_lister=lambda: {200, 999},
            track_foreign_pids=True,
        )
        wd.start()
        try:
            import time

            deadline = time.monotonic() + 1.0
            while not wd.foreign_origin_seen and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(wd.foreign_origin_seen)
        finally:
            wd.stop()

        # Creation-time mismatch must refuse TerminateProcess on the single pinned Win32 handle
        if os.name == "nt":
            import ctypes

            class _FakeFn:
                def __init__(self, impl):
                    self._impl = impl
                    self.restype = None
                    self.argtypes = None

                def __call__(self, *args):
                    return self._impl(*args)

            calls: list[tuple] = []

            def _make_fake_k32(ct_val: int, exe_path: str):
                def _open(access, inherit, pid):
                    calls.append(("OpenProcess", access, pid))
                    return 0xBEEF

                def _get_times(h, ct_ptr, _et, _kt, _ut):
                    calls.append(("GetProcessTimes", h))
                    ct_struct = ct_ptr._obj
                    ct_struct.dwLowDateTime = ct_val & 0xFFFFFFFF
                    ct_struct.dwHighDateTime = (ct_val >> 32) & 0xFFFFFFFF
                    return 1

                def _query_img(h, _flags, buf, size_ptr):
                    calls.append(("QueryFullProcessImageNameW", h))
                    buf.value = exe_path
                    size_ptr._obj.value = len(exe_path)
                    return 1

                def _term(h, code):
                    calls.append(("TerminateProcess", h, code))
                    return 1

                def _close(h):
                    calls.append(("CloseHandle", h))
                    return 1

                return types.SimpleNamespace(
                    OpenProcess=_FakeFn(_open),
                    GetProcessTimes=_FakeFn(_get_times),
                    QueryFullProcessImageNameW=_FakeFn(_query_img),
                    TerminateProcess=_FakeFn(_term),
                    CloseHandle=_FakeFn(_close),
                )

            with mock.patch.object(ctypes, "WinDLL", return_value=_make_fake_k32(999999, "C:\\Origin64.exe")):
                self.assertFalse(oc._terminate_owned_origin_pid(12345, expected_creation_time=111111))
            self.assertIn(("OpenProcess", 0x1001, 12345), calls)
            self.assertIn(("GetProcessTimes", 0xBEEF), calls)
            self.assertIn(("CloseHandle", 0xBEEF), calls)
            self.assertFalse(any(c[0] == "TerminateProcess" for c in calls))

    def test_08_clean_origin_uff_byte_preserving_and_3state_rollback(self):
        with tempfile.TemporaryDirectory(prefix="uff_hyg_fixture_") as td:
            base = Path(td)
            fx = _make_sample_uff(base)
            uff = fx["uff"]
            vault = base / "ExternalVault"
            empty_inv = lambda: oc.OriginProcessInventory(status="complete", processes=(), errors=())
            busy_inv = lambda: oc.OriginProcessInventory(
                status="complete", processes=(oc.OriginProcessInfo(pid=777),), errors=()
            )
            unk_inv = lambda: oc.OriginProcessInventory(status="unknown", processes=(), errors=("enum fail",))

            # 1. Vault inside UFF must be rejected
            with self.assertRaisesRegex(ValueError, "ERR_UFF_VAULT_INSIDE_SCAN_ROOT"):
                oc.clean_origin_uff(uff_dir=uff, vault_dir=uff / "Backups", apply=False, clean_registry=False)

            # 2. Running Origin or unknown inventory must refuse apply
            with self.assertRaisesRegex(RuntimeError, "ERR_ORIGIN_RUNNING"):
                oc.clean_origin_uff(uff_dir=uff, vault_dir=vault, apply=True, clean_registry=False, inventory_fn=busy_inv)
            with self.assertRaisesRegex(RuntimeError, "ERR_PROCESS_INVENTORY_UNVERIFIED"):
                oc.clean_origin_uff(uff_dir=uff, vault_dir=vault, apply=True, clean_registry=False, inventory_fn=unk_inv)

            orig_xml = fx["xml_path"].read_bytes()
            orig_mr = fx["mr_path"].read_bytes()
            orig_hist = fx["hist_path"].read_bytes()
            orig_stray = fx["stray_pdf"].read_bytes()

            # 3. Dry-run classifies accurately without mutating a single byte
            dry = oc.clean_origin_uff(
                uff_dir=uff,
                vault_dir=vault,
                apply=False,
                include_external_roots=[fx["ext_batch"]],
                prune_stray_exports=True,
                clean_registry=False,
                inventory_fn=empty_inv,
            )
            self.assertEqual(dry["status"], "dry_run")
            self.assertEqual(dry["templates"]["uff_native_protected"], 2)
            # P01_Rate (confirmed external root) + DeadTpl (missing) removed; PersonalExternal (other) + NetShare (UNC unverified) KEPT!
            self.assertEqual(dry["templates"]["removing"], 2)
            self.assertEqual(dry["templates"]["kept_external"], 2)
            self.assertEqual(dry["recent_files"]["removing"], 3)
            self.assertEqual(dry["project_history"]["removing"], 2)
            self.assertEqual(dry["stray_exports"]["quarantining"], 1)
            self.assertEqual(fx["xml_path"].read_bytes(), orig_xml)

            # 4. Apply writes external .blob vault and performs byte-preserving edits
            res = oc.clean_origin_uff(
                uff_dir=uff,
                vault_dir=vault,
                apply=True,
                include_external_roots=[fx["ext_batch"]],
                prune_stray_exports=True,
                clean_registry=False,
                inventory_fn=empty_inv,
            )
            self.assertEqual(res["status"], "applied")
            backup_id = res["backup_id"]
            b_dir = Path(res["backup_dir"])
            self.assertTrue((b_dir / "manifest.json").is_file())
            self.assertFalse(any(p.suffix == ".otpu" for p in b_dir.rglob("*")))

            # Verify user_templates.xml preserves exact Chinese XML nodes + PersonalExternal + NetShare, removes P01 & DeadTpl
            new_xml = fx["xml_path"].read_text(encoding="utf-8")
            self.assertIn('Label="XPS-C1S模板.otpu"><Path>.\\模板\\</Path>', new_xml)
            self.assertIn('Label="GITTnew.otpu"', new_xml)
            self.assertIn('Label="PersonalExternal.otpu"', new_xml)
            self.assertIn('Label="NetShare.otpu"', new_xml)
            self.assertNotIn("P01_Rate.otpu", new_xml)
            self.assertNotIn("DeadTpl.otpu", new_xml)
            # Entity files on disk MUST remain untouched
            self.assertTrue((fx["ext_batch"] / "P01" / "P01_Rate.otpu").is_file())

            # Verify MRFiles.ini kept UTF-16 LE BOM + CRLF + renumbered File1 cleanly
            new_mr_raw = fx["mr_path"].read_bytes()
            self.assertTrue(new_mr_raw.startswith(b"\xff\xfe"), "MRFiles.ini must keep UTF-16 LE BOM")
            new_mr_txt = new_mr_raw[2:].decode("utf-16-le")
            self.assertIn("\r\n", new_mr_txt)
            self.assertIn("File1=expGraph: <上次使用的>", new_mr_txt)
            self.assertIn(f"File1={fx['user_opju']}", new_mr_txt)
            self.assertNotIn("sciorigin_compose", new_mr_txt)
            self.assertNotIn(".tx_work_", new_mr_txt)

            # Verify OriginProjHistory.txt kept UTF-8 BOM + CRLF + user project
            new_hist_raw = fx["hist_path"].read_bytes()
            self.assertTrue(new_hist_raw.startswith(b"\xef\xbb\xbf"), "OriginProjHistory.txt must keep UTF-8 BOM")
            new_hist_txt = new_hist_raw[3:].decode("utf-8")
            self.assertIn("\r\n", new_hist_txt)
            self.assertIn(str(fx["user_opju"]), new_hist_txt)
            self.assertNotIn("sciorigin_v97_live", new_hist_txt)

            # Verify stray quarantined, real user TIF untouched
            self.assertFalse(fx["stray_pdf"].exists())
            self.assertTrue(fx["real_tif"].is_file())

            # 5. Rollback restores EVERYTHING byte-for-byte
            rb = oc.rollback_origin_uff(backup_id=backup_id, uff_dir=uff, vault_dir=vault, apply=True, inventory_fn=empty_inv)
            self.assertEqual(rb["status"], "restored")
            self.assertEqual(fx["xml_path"].read_bytes(), orig_xml)
            self.assertEqual(fx["mr_path"].read_bytes(), orig_mr)
            self.assertEqual(fx["hist_path"].read_bytes(), orig_hist)
            self.assertEqual(fx["stray_pdf"].read_bytes(), orig_stray)

            # 6. Second rollback is idempotent
            rb2 = oc.rollback_origin_uff(backup_id=backup_id, uff_dir=uff, vault_dir=vault, apply=True, inventory_fn=empty_inv)
            self.assertEqual(rb2["status"], "restored")
            self.assertEqual(len(rb2["files_to_restore"]), 0)
            self.assertEqual(len(rb2["files_already_restored"]), 3)

            # 7. Re-apply then simulate post-clean user edit -> 3-state rollback MUST refuse with ERR_UFF_ROLLBACK_CONFLICT
            res2 = oc.clean_origin_uff(
                uff_dir=uff,
                vault_dir=vault,
                apply=True,
                include_external_roots=[fx["ext_batch"]],
                clean_registry=False,
                inventory_fn=empty_inv,
            )
            post_edit_xml = fx["xml_path"].read_text(encoding="utf-8").replace(
                "</Graph>",
                '<T Label="UserAddedAfterClean.otpu"><Category>UserDefined</Category><ShowInMenu>1</ShowInMenu></T></Graph>',
            )
            fx["xml_path"].write_text(post_edit_xml, encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "ERR_UFF_ROLLBACK_CONFLICT"):
                oc.rollback_origin_uff(backup_id=res2["backup_id"], uff_dir=uff, vault_dir=vault, apply=True, inventory_fn=empty_inv)
            self.assertIn("UserAddedAfterClean.otpu", fx["xml_path"].read_text(encoding="utf-8"))

    def test_09_xml_xxe_and_corrupt_uff_fail_closed_in_clean_but_never_crash_doctor(self):
        with tempfile.TemporaryDirectory(prefix="uff_hyg_xxe_") as td:
            uff = Path(td) / "UFF"
            uff.mkdir()
            vault = Path(td) / "Vault"
            (uff / "user_templates.xml").write_text(
                '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "bad">]><OriginStorage><Graph/></OriginStorage>',
                encoding="utf-8",
            )
            (uff / "MRFiles.ini").write_bytes(b"\xff\xfe\x00")  # truncated invalid UTF-16
            # clean_origin_uff MUST stay strictly fail-closed
            with self.assertRaisesRegex(ValueError, "ERR_UFF_XML_UNSAFE"):
                oc.clean_origin_uff(uff_dir=uff, vault_dir=vault, apply=False, clean_registry=False)
            # audit_origin_uff_hygiene & doctor MUST degrade cleanly without crashing
            aud = oc.audit_origin_uff_hygiene(uff_dir=uff)
            self.assertEqual(aud["status"], "partial_unreadable")
            self.assertEqual(aud["templates"]["status"], "unreadable")
            self.assertEqual(aud["recent_files"]["status"], "unreadable")
            self.assertTrue(any("ERR_UFF_XML_UNSAFE" in e for e in aud["audit_errors"]))
            with mock.patch.object(oc, "discover_origin_user_files_dirs", return_value=([uff], [])):
                doc = oc.detect_installed_origins()
                codes = [d["code"] for d in doc["diagnostics"]]
                self.assertIn("WARN_ORIGIN_UFF_AUDIT_FAILED", codes)

    def test_12_relative_parent_path_resolved_against_uff_root_not_cwd(self):
        with tempfile.TemporaryDirectory(prefix="uff_hyg_relparent_") as td:
            base = Path(td)
            uff = base / "OriginUFF"
            shared = base / "SharedLabTemplates"
            uff.mkdir()
            shared.mkdir()
            (shared / "LabShared.otpu").write_bytes(b"OTPU_SHARED_VALID")
            (uff / "Own.otpu").write_bytes(b"OTPU_OWN")
            xml_text = (
                '<?xml version="1.0"?>\n'
                '<OriginStorage><Graph DataID="3" Init="1">'
                '<T Label="Own.otpu"><Category>UserDefined</Category><ShowInMenu>1</ShowInMenu></T>'
                '<T Label="LabShared.otpu"><Path>..\\SharedLabTemplates\\</Path><Category>UserDefined</Category><ShowInMenu>1</ShowInMenu></T>'
                '</Graph></OriginStorage>'
            )
            (uff / "user_templates.xml").write_text(xml_text, encoding="utf-8")
            empty_inv = lambda: oc.OriginProcessInventory(status="complete", processes=(), errors=())
            dry = oc.clean_origin_uff(
                uff_dir=uff,
                vault_dir=base / "Vault",
                apply=False,
                clean_registry=False,
                inventory_fn=empty_inv,
            )
            # Must classify ..\SharedLabTemplates\LabShared.otpu as existing external_other (KEPT!), never external_missing!
            self.assertEqual(dry["templates"]["uff_native_protected"], 1)
            self.assertEqual(dry["templates"]["removing"], 0)
            self.assertEqual(dry["templates"]["kept_external"], 1)

    def test_13_watchdog_unknown_inventory_creation_time_and_shared_recovery_foreign_seen(self):
        # 1. Watchdog conservatively flags foreign_origin_seen when process inventory is unknown
        unk = oc.OriginProcessInventory(status="unknown", processes=(), errors=("denied",))
        with mock.patch.object(oc, "inspect_origin_process_inventory", return_value=unk):
            wd = oc.OriginModalWatchdog(
                [200],
                poll_interval_s=0.02,
                confirm_s=1.0,
                enabled=True,
                dialog_finder=lambda _pids: [],
                track_foreign_pids=True,
            )
            wd.start()
            try:
                import time

                deadline = time.monotonic() + 1.0
                while not wd.foreign_origin_seen and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(wd.foreign_origin_seen)
            finally:
                wd.stop()

        # 2. Watchdog forwards owned_creation_times + require_creation_time=True to _terminate_owned_origin_pid on confirmed modal block
        term_calls: list[tuple[int, int | None, bool]] = []

        def _spy_term(pid: int, *, expected_creation_time: int | None = None, require_creation_time: bool = False) -> bool:
            term_calls.append((pid, expected_creation_time, bool(require_creation_time)))
            return True

        with mock.patch.object(oc, "_terminate_owned_origin_pid", side_effect=_spy_term):
            wd2 = oc.OriginModalWatchdog(
                [200],
                poll_interval_s=0.01,
                confirm_s=0.0,
                enabled=True,
                dialog_finder=lambda _pids: [{"pid": 200, "title": "Alert", "body_text": "Blocked"}],
                terminator=oc._terminate_owned_origin_pid,
                owned_creation_times={200: 123456789},
                track_foreign_pids=False,
            )
            wd2.start()
            try:
                import time

                deadline = time.monotonic() + 1.0
                while wd2.blocked_error is None and time.monotonic() < deadline:
                    time.sleep(0.01)
            finally:
                wd2.stop()
        self.assertEqual(term_calls, [(200, 123456789, True)])

        # 3. _open_fresh_origin_handle during shared recovery marks foreign_origin_seen if pre-existing PID appears
        with tempfile.TemporaryDirectory(prefix="uff_hyg_rec_") as td:
            uff = Path(td)
            empty_inv = oc.OriginProcessInventory(status="complete", processes=(), errors=())
            busy_inv = oc.OriginProcessInventory(
                status="complete", processes=(oc.OriginProcessInfo(pid=999),), errors=()
            )
            guard = oc.OriginUffHygieneGuard(uff_dir=uff, enabled=True, guard_registry=False, inventory_fn=lambda: empty_inv)
            self.assertEqual(guard.capture_before(pre_inventory=empty_inv)["status"], "captured")
            self.assertTrue(guard.captured)

            class _TinyOp:
                def set_show(self, _v: bool) -> None:
                    pass

                def new(self) -> None:
                    pass

            with (
                mock.patch.object(oc, "inspect_origin_process_inventory", return_value=busy_inv),
                mock.patch.object(oc, "list_origin_process_pids", return_value={999, 1001}),
                mock.patch.object(oc, "detect_live_session_capabilities", return_value=None),
            ):
                ob._open_fresh_origin_handle(_TinyOp(), operation="shared_origin_recover", uff_guard=guard)
            rep = guard.restore_after()
            self.assertEqual(rep["status"], "skipped_concurrent_gui")

    def test_14_rollback_path_containment_toctou_and_mrfiles_comment_order(self):
        with tempfile.TemporaryDirectory(prefix="uff_hyg_sec_") as td:
            base = Path(td)
            fx = _make_sample_uff(base)
            uff = fx["uff"]
            vault = base / "Vault"
            empty_inv = lambda: oc.OriginProcessInventory(status="complete", processes=(), errors=())

            # 1. Path traversal in backup_id must be rejected
            with self.assertRaisesRegex(ValueError, "ERR_INVALID_BACKUP_ID"):
                oc.rollback_origin_uff(backup_id="../escape", vault_dir=vault, apply=False)

            # 2. Tampered manifest blob escape must be rejected
            bad_bdir = vault / "bad_backup"
            bad_bdir.mkdir(parents=True)
            (vault / "outside.blob").write_bytes(b"SECRET")
            (bad_bdir / "manifest.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "backup_id": "bad_backup",
                        "uff_dir": str(uff),
                        "files": [
                            {
                                "label": "user_templates.xml",
                                "target_path": str(fx["xml_path"]),
                                "backup_blob": "../outside.blob",
                                "before_sha256": _sha(vault / "outside.blob"),
                                "after_sha256": _sha(fx["xml_path"]),
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "ERR_UFF_BACKUP_PATH_ESCAPE"):
                oc.rollback_origin_uff(backup_id="bad_backup", uff_dir=uff, vault_dir=vault, apply=False)

            # 3. MRFiles.ini comment/non-File line ordering must remain intact
            mr_with_comment = (
                "[Recent File List]\r\n"
                "; keep this comment above user file\r\n"
                "File1=C:\\Users\\demo\\AppData\\Local\\Temp\\sciorigin_tmp\\a.opju\r\n"
                f"File2={fx['user_opju']}\r\n"
                "; trailing comment stays at bottom\r\n"
            )
            fx["mr_path"].write_bytes(b"\xff\xfe" + mr_with_comment.encode("utf-16-le"))
            mr_plan = oc._analyze_and_patch_mrfiles_ini(
                fx["mr_path"],
                uff_root=uff,
                include_external_roots=[],
                remove_all_external=False,
            )
            patched_mr = mr_plan["patched_bytes"][2:].decode("utf-16-le")
            self.assertLess(
                patched_mr.index("; keep this comment"),
                patched_mr.index(f"File1={fx['user_opju']}"),
            )
            self.assertLess(
                patched_mr.index(f"File1={fx['user_opju']}"),
                patched_mr.index("; trailing comment stays at bottom"),
            )

            # 4. TOCTOU disk modification between backup and commit must abort & protect new content
            orig_write = oc._atomic_write_bytes
            mutated_once = {"done": False}

            def _tamper_on_manifest(target: Path, data: bytes, **kw) -> None:
                orig_write(target, data, **kw)
                if target.name == "manifest.json" and not mutated_once["done"]:
                    mutated_once["done"] = True
                    fx["xml_path"].write_bytes(fx["xml_path"].read_bytes() + b"<!-- concurrent edit -->")

            with mock.patch.object(oc, "_atomic_write_bytes", side_effect=_tamper_on_manifest):
                with self.assertRaisesRegex(RuntimeError, "ERR_UFF_TOCTOU_MODIFIED"):
                    oc.clean_origin_uff(
                        uff_dir=uff,
                        vault_dir=vault,
                        apply=True,
                        include_external_roots=[fx["ext_batch"]],
                        clean_registry=False,
                        inventory_fn=empty_inv,
                    )
            self.assertIn("<!-- concurrent edit -->", fx["xml_path"].read_text(encoding="utf-8"))

    def test_15_round2_blockers_unknown_xml_codec_mixed_eol_posix_anonymize_and_target_escape(self):
        # 1. Blocker #1 + #6: Unknown XML encoding (LookupError) never crashes doctor/audit, AND anonymized report strips paths
        with tempfile.TemporaryDirectory(prefix="uff_hyg_r2_") as td:
            base = Path(td)
            uff = base / "OriginUFF"
            uff.mkdir()
            vault = base / "Vault"
            (uff / "user_templates.xml").write_bytes(
                b'<?xml version="1.0" encoding="NOT-A-CODEC"?><OriginStorage><Graph/></OriginStorage>'
            )
            with self.assertRaisesRegex(ValueError, "ERR_UFF_XML_ENCODING_UNSUPPORTED"):
                oc.clean_origin_uff(uff_dir=uff, vault_dir=vault, apply=False, clean_registry=False)
            aud_full = oc.audit_origin_uff_hygiene(uff_dir=uff, include_details=True)
            self.assertEqual(aud_full["status"], "partial_unreadable")
            self.assertEqual(aud_full["templates"]["status"], "unreadable")

            # DOCTYPE XML error message contains absolute path in detail mode, MUST be redacted in anonymized report!
            (uff / "user_templates.xml").write_text(
                '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY x "1">]><OriginStorage><Graph/></OriginStorage>',
                encoding="utf-8",
            )
            aud_anon_direct = oc.audit_origin_uff_hygiene(uff_dir=uff, include_details=False)
            self.assertNotIn(str(uff), json.dumps(aud_anon_direct, ensure_ascii=False))
            aud_det = oc.audit_origin_uff_hygiene(uff_dir=uff, include_details=True)
            aud_anon_from_det = oc.anonymize_uff_audit_report(aud_det)
            self.assertNotIn(str(uff), json.dumps(aud_anon_from_det, ensure_ascii=False))

            # 2. Blocker #5: Mixed CRLF + LF must NOT merge/delete valid history or MRU lines
            user_opju = base / "RealWork.opju"
            user_opju.write_bytes(b"CPYUA_REAL")
            user_opju2 = base / "RealWork2.opju"
            user_opju2.write_bytes(b"CPYUA_REAL2")
            mixed_hist = (
                f"2026-12-26 {user_opju}\r\n"
                f"2026-12-27 {user_opju2}\n"
                "2026-12-28 C:\\Users\\demo\\AppData\\Local\\Temp\\sciorigin_mix\\tmp.opju\r\n"
            )
            (uff / "OriginProjHistory.txt").write_bytes(b"\xef\xbb\xbf" + mixed_hist.encode("utf-8"))
            hp = oc._analyze_and_patch_proj_history(uff / "OriginProjHistory.txt", include_external_roots=[])
            self.assertEqual(hp["total_lines"], 3)
            self.assertEqual(hp["polluted_count"], 1)
            patched_hist = hp["patched_bytes"][3:].decode("utf-8")
            self.assertIn(f"2026-12-26 {user_opju}\r\n", patched_hist)
            self.assertIn(f"2026-12-27 {user_opju2}\n", patched_hist)
            self.assertNotIn("sciorigin_mix", patched_hist)

            mixed_mr = (
                "[Recent File List]\r\n"
                f"File1={user_opju}\n"
                "File2=C:\\Users\\demo\\AppData\\Local\\Temp\\sciorigin_mix\\tmp.opju\r\n"
                f"File3={user_opju2}\n"
            )
            (uff / "MRFiles.ini").write_bytes(b"\xff\xfe" + mixed_mr.encode("utf-16-le"))
            mp = oc._analyze_and_patch_mrfiles_ini(
                uff / "MRFiles.ini", uff_root=uff, include_external_roots=[], remove_all_external=False
            )
            self.assertEqual(mp["total_entries"], 3)
            self.assertEqual(mp["polluted_count"], 1)
            patched_mr = mp["patched_bytes"][2:].decode("utf-16-le")
            self.assertIn(f"File1={user_opju}\n", patched_mr)
            self.assertIn(f"File2={user_opju2}\n", patched_mr)

            # 3. Blocker #3: Rollback manifest write-target escape (files, quarantine, registry) MUST be rejected
            evil_dir = vault / "evil_targets"
            (evil_dir / "before").mkdir(parents=True)
            (evil_dir / "quarantine").mkdir(parents=True)
            b_data = b"SAFE_BLOB"
            (evil_dir / "before" / "0001.blob").write_bytes(b_data)
            (evil_dir / "quarantine" / "0001.blob").write_bytes(b_data)
            b_sha = hashlib.sha256(b_data).hexdigest()

            # 3a. target_path outside UFF
            outside_target = base / "outside_target.xml"
            (evil_dir / "manifest.json").write_text(
                json.dumps({
                    "schema_version": 1, "backup_id": "evil_targets", "uff_dir": str(uff),
                    "files": [{"label": "user_templates.xml", "target_path": str(outside_target), "backup_blob": "before/0001.blob", "before_sha256": b_sha, "after_sha256": b_sha}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "ERR_UFF_ROLLBACK_TARGET_ESCAPE"):
                oc.rollback_origin_uff(backup_id="evil_targets", uff_dir=uff, vault_dir=vault, apply=False)

            # 3b. quarantined original_path outside UFF
            outside_quar = base / "CUsersdemoDesktopevil.pdf"
            (evil_dir / "manifest.json").write_text(
                json.dumps({
                    "schema_version": 1, "backup_id": "evil_targets", "uff_dir": str(uff),
                    "quarantined_files": [{"name": outside_quar.name, "original_path": str(outside_quar), "quarantine_blob": "quarantine/0001.blob", "before_sha256": b_sha}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "ERR_UFF_ROLLBACK_TARGET_ESCAPE"):
                oc.rollback_origin_uff(backup_id="evil_targets", uff_dir=uff, vault_dir=vault, apply=False)

            # 3c. disallowed registry subkey
            (evil_dir / "manifest.json").write_text(
                json.dumps({
                    "schema_version": 1, "backup_id": "evil_targets", "uff_dir": str(uff),
                    "registry_values": [{"subkey": r"Software\Microsoft\Windows\CurrentVersion\Run", "value_name": "Evil", "reg_type": 1, "before_value": "a", "after_value": "b"}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "ERR_UFF_ROLLBACK_TARGET_ESCAPE"):
                oc.rollback_origin_uff(backup_id="evil_targets", uff_dir=uff, vault_dir=vault, apply=False)

        # 4. Blocker #7: Cross-platform POSIX _path_under_root containment
        self.assertTrue(oc._path_under_root("/vault/backup_1", "/vault", _is_windows=False))
        self.assertTrue(oc._path_under_root("/vault/backup_1/before/0001.blob", "/vault/backup_1", _is_windows=False))
        self.assertFalse(oc._path_under_root("/vault2/backup_1", "/vault", _is_windows=False))
        self.assertTrue(oc._path_under_root("C:\\Vault\\id", "C:\\Vault", _is_windows=True))
        self.assertFalse(oc._path_under_root("C:\\Vault2\\id", "C:\\Vault", _is_windows=True))

    def test_16_round2_blockers_pid_unknown_no_claim_no_unverified_term_and_partial_rollback_conflict(self):
        # 1. Blocker #2a: Unknown inv_before MUST yield empty owned_pids (never claim pre-existing GUI!)
        with tempfile.TemporaryDirectory(prefix="uff_hyg_r2b_") as td:
            uff = Path(td) / "UFF"
            uff.mkdir()
            unk_inv = oc.OriginProcessInventory(status="unknown", processes=(), errors=("enum fail",))
            guard = oc.OriginUffHygieneGuard(uff_dir=uff, enabled=True, guard_registry=False, inventory_fn=lambda: unk_inv)

            class _MiniOp:
                def set_show(self, _v: bool) -> None:
                    pass

                def new(self) -> None:
                    pass

            with (
                mock.patch.object(oc, "inspect_origin_process_inventory", return_value=unk_inv),
                mock.patch.object(oc, "detect_live_session_capabilities", return_value=None),
            ):
                claimed = ob._open_fresh_origin_handle(_MiniOp(), operation="origin_session", uff_guard=guard)
            self.assertEqual(claimed, set())
            self.assertTrue(guard._foreign_seen)

            # 1b. Multiple PIDs appearing in launch window -> ambiguous ownership -> empty owned_pids
            empty_inv = oc.OriginProcessInventory(status="complete", processes=(), errors=())
            two_inv = oc.OriginProcessInventory(
                status="complete",
                processes=(oc.OriginProcessInfo(pid=101), oc.OriginProcessInfo(pid=202)),
                errors=(),
            )
            inv_seq = iter([empty_inv, two_inv])
            guard2 = oc.OriginUffHygieneGuard(uff_dir=uff, enabled=True, guard_registry=False, inventory_fn=lambda: empty_inv)
            with (
                mock.patch.object(oc, "inspect_origin_process_inventory", side_effect=lambda: next(inv_seq)),
                mock.patch.object(oc, "detect_live_session_capabilities", return_value=None),
            ):
                claimed2 = ob._open_fresh_origin_handle(_MiniOp(), operation="origin_session", uff_guard=guard2)
            self.assertEqual(claimed2, set())
            self.assertTrue(guard2._foreign_seen)

        # 2. Blocker #2b: Watchdog with real terminator MUST NOT terminate when owned_creation_times is missing
        term_called = []
        with mock.patch.object(oc, "_terminate_owned_origin_pid", side_effect=lambda *a, **kw: term_called.append((a, kw)) or True):
            wd = oc.OriginModalWatchdog(
                [200],
                poll_interval_s=0.01,
                confirm_s=0.0,
                enabled=True,
                dialog_finder=lambda _pids: [{"pid": 200, "title": "Pop", "body_text": "Wait"}],
                terminator=oc._terminate_owned_origin_pid,
                owned_creation_times={},
                track_foreign_pids=False,
            )
            wd.start()
            try:
                import time

                deadline = time.monotonic() + 1.0
                while wd.blocked_error is None and time.monotonic() < deadline:
                    time.sleep(0.01)
            finally:
                wd.stop()
        self.assertIsNotNone(wd.blocked_error)
        self.assertEqual(term_called, [])

        # 3. Blocker #2c: origin_session reads foreign_origin_seen AFTER wd.stop() completes
        with tempfile.TemporaryDirectory(prefix="uff_hyg_stoporder_") as td:
            uff = Path(td) / "UFF"
            uff.mkdir()
            (uff / "OIMG.INI").write_text("[TIF]\r\nDotsPerInch=600\r\n", encoding="utf-8")
            empty_inv = oc.OriginProcessInventory(status="complete", processes=(), errors=())
            one_inv = oc.OriginProcessInventory(
                status="complete", processes=(oc.OriginProcessInfo(pid=555, creation_time_100ns=100),), errors=()
            )
            inv_calls = [empty_inv, one_inv, empty_inv]

            class _LateForeignWd:
                def __init__(self, _pids, **_kw):
                    self.blocked_error = None
                    self.foreign_origin_seen = False

                def start(self):
                    return self

                def stop(self):
                    # Simulate final poll tick observing foreign GUI right as stop() joins!
                    self.foreign_origin_seen = True

            import importlib.machinery

            class _FakeOpExit:
                __spec__ = importlib.machinery.ModuleSpec("originpro", None)

                def set_show(self, _v: bool) -> None:
                    pass

                def new(self) -> None:
                    pass

                def lt_exec(self, _cmd: str) -> None:
                    pass

                def exit(self) -> None:
                    (uff / "OIMG.INI").write_text("[TIF]\r\nDotsPerInch=300\r\n", encoding="utf-8")

            with (
                mock.patch.object(oc, "discover_origin_user_files_dirs", return_value=([uff], [])),
                mock.patch.object(oc, "inspect_origin_process_inventory", side_effect=lambda: inv_calls.pop(0) if inv_calls else empty_inv),
                mock.patch.object(oc, "list_origin_process_pids", return_value=set()),
                mock.patch.object(oc, "OriginModalWatchdog", _LateForeignWd),
                mock.patch.object(oc, "detect_live_session_capabilities", return_value=None),
                mock.patch.dict(sys.modules, {"originpro": _FakeOpExit()}),
            ):
                with ob.origin_session():
                    pass
            # Because stop() ran BEFORE reading foreign_origin_seen, OIMG.INI edit (DPI=300) MUST NOT be overwritten!
            self.assertIn("DotsPerInch=300", (uff / "OIMG.INI").read_text(encoding="utf-8"))
            self.assertEqual(oc.get_last_uff_guard_report()["status"], "skipped_concurrent_gui")

        # 4. Blocker #4: Partial commit failure inverse rollback MUST NOT overwrite concurrent edit on File 1
        with tempfile.TemporaryDirectory(prefix="uff_hyg_invrb_") as td:
            base = Path(td)
            fx = _make_sample_uff(base)
            uff = fx["uff"]
            vault = base / "Vault"
            empty_inv = lambda: oc.OriginProcessInventory(status="complete", processes=(), errors=())
            orig_write = oc._atomic_write_bytes
            state = {"xml_written": False}

            def _tamper_after_first_file(target: Path, data: bytes, **kw) -> None:
                orig_write(target, data, **kw)
                if target.name == "user_templates.xml" and not state["xml_written"]:
                    state["xml_written"] = True
                    # Simulate user concurrently editing File 1 AND File 2 changing (triggering TOCTOU on File 2)
                    fx["xml_path"].write_bytes(fx["xml_path"].read_bytes() + b"<!-- user concurrent edit -->")
                    fx["mr_path"].write_bytes(fx["mr_path"].read_bytes() + b"\r\x00\n\x00")

            with mock.patch.object(oc, "_atomic_write_bytes", side_effect=_tamper_after_first_file):
                with self.assertRaisesRegex(RuntimeError, "file_conflict:user_templates.xml"):
                    oc.clean_origin_uff(
                        uff_dir=uff,
                        vault_dir=vault,
                        apply=True,
                        include_external_roots=[fx["ext_batch"]],
                        clean_registry=False,
                        inventory_fn=empty_inv,
                    )
            self.assertIn("<!-- user concurrent edit -->", fx["xml_path"].read_text(encoding="utf-8"))

    def test_17_round3_blockers_all_7_astra_counterexamples(self):
        # 1. Blocker #1: Creation time bound directly from inv_after.processes (ZERO re-query PID-reuse gap!)
        with tempfile.TemporaryDirectory(prefix="uff_hyg_r3_pid_") as td:
            uff = Path(td) / "UFF"
            uff.mkdir()
            empty_inv = oc.OriginProcessInventory(status="complete", processes=(), errors=())
            after_inv = oc.OriginProcessInventory(
                status="complete",
                processes=(oc.OriginProcessInfo(pid=200, creation_time_100ns=100),),
                errors=(),
            )
            inv_iter = iter([empty_inv, after_inv])

            class _TinyOp:
                def set_show(self, _v: bool) -> None:
                    pass

                def new(self) -> None:
                    pass

            ct_out: dict[int, int] = {}
            with (
                mock.patch.object(oc, "inspect_origin_process_inventory", side_effect=lambda: next(inv_iter)),
                mock.patch.object(oc, "_query_win32_process_creation_time_and_exe", return_value=(999, "C:\\Origin64.exe")),
                mock.patch.object(oc, "detect_live_session_capabilities", return_value=None),
            ):
                claimed = ob._open_fresh_origin_handle(_TinyOp(), operation="origin_session", out_creation_times=ct_out)
            self.assertEqual(claimed, {200})
            self.assertEqual(ct_out, {200: 100})  # MUST be 100 from inv_after, NOT 999 from a second query!

        # 2. Blocker #2: Watchdog stop() timeout conservatively sets foreign_origin_seen=True
        import threading

        release_evt = threading.Event()
        entered_evt = threading.Event()

        def _stuck_finder(_pids):
            entered_evt.set()
            release_evt.wait(timeout=2.0)
            return []

        wd = oc.OriginModalWatchdog(
            [200],
            poll_interval_s=0.02,
            confirm_s=1.0,
            enabled=True,
            dialog_finder=_stuck_finder,
            process_lister=lambda: {200},
            track_foreign_pids=True,
        )
        wd.start()
        try:
            self.assertTrue(entered_evt.wait(timeout=1.0))
            orig_th = wd._thread
            with mock.patch.object(orig_th, "join", lambda timeout=None: None):
                wd.stop()
            self.assertTrue(wd.foreign_origin_seen)
        finally:
            release_evt.set()
            if orig_th is not None:
                orig_th.join(timeout=2.0)

        # 3. Blocker #3: Rollback rejects unauthorized manifest uff_dir AND filename/label mismatch (e.g. symlink target bypass)
        with tempfile.TemporaryDirectory(prefix="uff_hyg_r3_rb_") as td:
            base = Path(td)
            real_uff = base / "RealUFF"
            other_dir = base / "ArbitraryDir"
            real_uff.mkdir()
            other_dir.mkdir()
            vault = base / "Vault"
            bdir = vault / "tampered_rb"
            (bdir / "before").mkdir(parents=True)
            b_data = b"BEFORE_BYTES"
            (bdir / "before" / "0001.blob").write_bytes(b_data)
            b_sha = hashlib.sha256(b_data).hexdigest()

            # 3a. Manifest pointing uff_dir to ArbitraryDir while authorized UFF is RealUFF -> REJECTED!
            (other_dir / "MRFiles.ini").write_bytes(b_data)
            (bdir / "manifest.json").write_text(
                json.dumps({
                    "schema_version": 1, "backup_id": "tampered_rb", "uff_dir": str(other_dir),
                    "files": [{"label": "MRFiles.ini", "target_path": str(other_dir / "MRFiles.ini"), "backup_blob": "before/0001.blob", "before_sha256": b_sha, "after_sha256": b_sha}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "ERR_UFF_ROLLBACK_TARGET_ESCAPE"):
                oc.rollback_origin_uff(backup_id="tampered_rb", uff_dir=real_uff, vault_dir=vault, apply=False)

            # 3b. Manifest with label="MRFiles.ini" but target_path pointing to private.opju inside RealUFF -> REJECTED!
            priv = real_uff / "private.opju"
            priv.write_bytes(b_data)
            (bdir / "manifest.json").write_text(
                json.dumps({
                    "schema_version": 1, "backup_id": "tampered_rb", "uff_dir": str(real_uff),
                    "files": [{"label": "MRFiles.ini", "target_path": str(priv), "backup_blob": "before/0001.blob", "before_sha256": b_sha, "after_sha256": b_sha}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "ERR_UFF_ROLLBACK_TARGET_ESCAPE"):
                oc.rollback_origin_uff(backup_id="tampered_rb", uff_dir=real_uff, vault_dir=vault, apply=False)

        # 4. Blocker #4: Kernel-exclusive CAS write detects concurrent edits across retries AND must_not_exist uses atomic link
        with tempfile.TemporaryDirectory(prefix="uff_hyg_r3_atom_") as td:
            t_file = Path(td) / "target.ini"
            t_file.write_bytes(b"INITIAL_V1")
            init_sha = _sha(t_file)

            if os.name == "nt":
                import ctypes
                from ctypes import wintypes

                # Hold a REAL exclusive Windows kernel handle on t_file, edit its contents, then release
                # while _atomic_write_bytes is retrying past ERROR_SHARING_VIOLATION!
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CreateFileW.restype = wintypes.HANDLE
                k32.CreateFileW.argtypes = [
                    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                    wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
                ]
                k32.SetFilePointerEx.restype = wintypes.BOOL
                k32.SetFilePointerEx.argtypes = [
                    wintypes.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD,
                ]
                k32.WriteFile.restype = wintypes.BOOL
                k32.WriteFile.argtypes = [
                    wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
                    ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
                ]
                k32.SetEndOfFile.restype = wintypes.BOOL
                k32.SetEndOfFile.argtypes = [wintypes.HANDLE]
                k32.CloseHandle.restype = wintypes.BOOL
                k32.CloseHandle.argtypes = [wintypes.HANDLE]

                lock_held = threading.Event()

                def _concurrent_editor():
                    h = k32.CreateFileW(str(t_file), 0xC0000000, 0, None, 3, 0x80, None)
                    lock_held.set()
                    try:
                        import time as _t

                        _t.sleep(0.06)
                        payload = b"CONCURRENT_USER_EDIT"
                        n_out = wintypes.DWORD(0)
                        k32.SetFilePointerEx(h, 0, None, 0)
                        k32.WriteFile(h, payload, len(payload), ctypes.byref(n_out), None)
                        k32.SetEndOfFile(h)
                    finally:
                        k32.CloseHandle(h)

                ed_th = threading.Thread(target=_concurrent_editor)
                ed_th.start()
                self.assertTrue(lock_held.wait(timeout=2.0))
                try:
                    with self.assertRaisesRegex(RuntimeError, "ERR_UFF_TOCTOU_MODIFIED"):
                        oc._atomic_write_bytes(t_file, b"STALE_CLEAN", retries=8, expected_existing_sha256=init_sha)
                finally:
                    ed_th.join(timeout=2.0)
                self.assertEqual(t_file.read_bytes(), b"CONCURRENT_USER_EDIT")
            else:
                t_file.write_bytes(b"CONCURRENT_USER_EDIT")
                with self.assertRaisesRegex(RuntimeError, "ERR_UFF_TOCTOU_MODIFIED"):
                    oc._atomic_write_bytes(t_file, b"STALE_CLEAN", retries=3, expected_existing_sha256=init_sha)
                self.assertEqual(t_file.read_bytes(), b"CONCURRENT_USER_EDIT")

            # must_not_exist=True refuses overwriting existing file atomically via os.link
            with self.assertRaisesRegex(RuntimeError, "ERR_UFF_TOCTOU_MODIFIED"):
                oc._atomic_write_bytes(t_file, b"RESTORE_QUAR", must_not_exist=True)
            self.assertEqual(t_file.read_bytes(), b"CONCURRENT_USER_EDIT")
            new_file = Path(td) / "fresh.pdf"
            oc._atomic_write_bytes(new_file, b"FRESH_RESTORED", must_not_exist=True)
            self.assertEqual(new_file.read_bytes(), b"FRESH_RESTORED")

        # 5. Blocker #5: Lone CR (\r) inside line is preserved verbatim (REAL Path.exists, zero mock!)
        with tempfile.TemporaryDirectory(prefix="uff_hyg_r3_cr_") as td:
            base = Path(td)
            uff = base / "UFF"
            uff.mkdir()
            real_opju = base / "real.opju"
            real_opju.write_bytes(b"CPYUA_REAL")
            hist_raw = (
                f"2026-12-20 {real_opju}\rnote_after_cr\n"
                "2026-12-28 C:\\Users\\demo\\AppData\\Local\\Temp\\sciorigin_cr\\tmp.opju\r\n"
            )
            (uff / "OriginProjHistory.txt").write_bytes(b"\xef\xbb\xbf" + hist_raw.encode("utf-8"))
            hp = oc._analyze_and_patch_proj_history(uff / "OriginProjHistory.txt", include_external_roots=[])
            self.assertEqual(hp["total_lines"], 2)
            self.assertEqual(hp["polluted_count"], 1)
            patched_hist = hp["patched_bytes"][3:].decode("utf-8")
            self.assertEqual(patched_hist, f"2026-12-20 {real_opju}\rnote_after_cr\n")

            mr_raw = (
                "[Recent File List]\r\n"
                f"File1={real_opju}\rtag\n"
                "File2=\rkeep\n"
                "File3=C:\\Users\\demo\\AppData\\Local\\Temp\\sciorigin_cr\\tmp.opju\r\n"
            )
            (uff / "MRFiles.ini").write_bytes(b"\xff\xfe" + mr_raw.encode("utf-16-le"))
            mp = oc._analyze_and_patch_mrfiles_ini(
                uff / "MRFiles.ini", uff_root=uff, include_external_roots=[], remove_all_external=False
            )
            self.assertEqual(mp["polluted_count"], 1)
            patched_mr = mp["patched_bytes"][2:].decode("utf-16-le")
            self.assertIn(f"File1={real_opju}\rtag\n", patched_mr)
            self.assertIn("File2=\rkeep\n", patched_mr)

            # Trailing horizontal tab (\t) must NOT mask a real missing_target entry
            missing_tab = base / "DoesNotExist_R5.opju"
            mr_tab = (
                "[Recent File List]\r\n"
                f"File1={missing_tab}\t\r\n"
                f"File2={real_opju}\r\n"
            )
            (uff / "MRFiles.ini").write_bytes(b"\xff\xfe" + mr_tab.encode("utf-16-le"))
            mp_tab = oc._analyze_and_patch_mrfiles_ini(
                uff / "MRFiles.ini", uff_root=uff, include_external_roots=[], remove_all_external=False
            )
            self.assertEqual(mp_tab["polluted_count"], 1)
            self.assertNotIn("DoesNotExist_R5.opju", mp_tab["patched_bytes"][2:].decode("utf-16-le"))

        # 6. Blocker #6: Anonymized audit strips spaced/UNC/repr-escaped OS paths (verified on parsed JSON values!)
        def _collect_strings(obj):
            if isinstance(obj, str):
                yield obj
            elif isinstance(obj, dict):
                for v in obj.values():
                    yield from _collect_strings(v)
            elif isinstance(obj, list):
                for v in obj:
                    yield from _collect_strings(v)

        with tempfile.TemporaryDirectory(prefix="uff_hyg_r3_anon_") as td:
            uff = Path(td) / "Private Lab" / "OriginUFF"
            uff.mkdir(parents=True)
            (uff / "user_templates.xml").write_text("<OriginStorage><Graph/></OriginStorage>", encoding="utf-8")
            spaced_err = PermissionError(13, "Permission denied", str(uff / "user_templates.xml"))
            unc_err = PermissionError(13, "Permission denied", r"\\fileserver\Private Lab\OriginUFF\MRFiles.ini")
            with (
                mock.patch.object(oc, "_analyze_and_patch_user_templates_xml", side_effect=spaced_err),
                mock.patch.object(oc, "_analyze_and_patch_mrfiles_ini", side_effect=unc_err),
            ):
                anon_direct = json.loads(json.dumps(oc.audit_origin_uff_hygiene(uff_dir=uff, include_details=False)))
                det_report = oc.audit_origin_uff_hygiene(uff_dir=uff, include_details=True)
                anon_derived = json.loads(json.dumps(oc.anonymize_uff_audit_report(det_report)))
            for payload in (anon_direct, anon_derived):
                all_strs = list(_collect_strings(payload))
                for s in all_strs:
                    for forbidden in ("Private Lab", "OriginUFF", "fileserver", "\\\\", str(uff)):
                        self.assertNotIn(forbidden, s, f"Leaked path token {forbidden!r} in anonymized string {s!r}")

        # 7. Blocker #7: Lexical `..` collapse prevents `/batch/../real/work.opju` from matching `/batch`
        self.assertFalse(oc._path_under_root("/batch/../real/work.opju", "/batch", _is_windows=False))
        self.assertTrue(oc._path_under_root("/batch/sub/../inside/work.opju", "/batch", _is_windows=False))
        self.assertFalse(oc._path_under_root(r"C:\batch\..\real\work.opju", r"C:\batch", _is_windows=True))
        self.assertTrue(oc._path_under_root(r"C:\batch\sub\..\inside\work.opju", r"C:\batch", _is_windows=True))
        with tempfile.TemporaryDirectory(prefix="uff_hyg_r3_dotdot_") as td:
            base = Path(td)
            uff = base / "UFF"
            uff.mkdir()
            batch_root = base / "batch"
            batch_root.mkdir()
            esc_path = f"{batch_root}\\..\\real\\work.opju"
            in_path = f"{batch_root}\\sub\\gen.opju"
            (uff / "OriginProjHistory.txt").write_bytes(
                b"\xef\xbb\xbf" + f"2026-12-27 {esc_path}\r\n2026-12-28 {in_path}\r\n".encode("utf-8")
            )
            hp = oc._analyze_and_patch_proj_history(uff / "OriginProjHistory.txt", include_external_roots=[batch_root])
            self.assertEqual(hp["polluted_count"], 1)
            patched = hp["patched_bytes"][3:].decode("utf-8")
            self.assertIn(esc_path, patched)
            self.assertNotIn(in_path, patched)

    def test_18_round4_blockers_all_5_astra_counterexamples_and_pinned_handle_mock(self):
        # 1a. Blocker #1a: Unicode Kelvin sign 'K' (U+212A) & non-BMP surrogate pairs MUST NOT bypass path containment!
        self.assertFalse(oc._path_under_root("D:\\Work\\\u212a\\MRFiles.ini", "D:\\Work\\K", _is_windows=True))
        self.assertTrue(oc._path_under_root("D:\\Work\\k\\MRFiles.ini", "D:\\Work\\K", _is_windows=True))
        # Non-BMP emoji + drive-letter case difference must NOT truncate trailing separator in CompareStringOrdinal!
        self.assertFalse(oc._path_under_root("d:\\\U0001f4c1\\UFF_EVIL\\foo.ini", "D:\\\U0001f4c1\\UFF", _is_windows=True))
        self.assertFalse(oc._path_under_root("d:\\\U0001f4c1\U0001f52c\\UFF_EVIL\\foo.ini", "D:\\\U0001f4c1\U0001f52c\\UFF", _is_windows=True))
        self.assertTrue(oc._path_under_root("d:\\\U0001f4c1\\UFF\\sub\\foo.ini", "D:\\\U0001f4c1\\UFF", _is_windows=True))
        with tempfile.TemporaryDirectory(prefix="uff_hyg_r4_kelvin_") as td:
            base = Path(td)
            dir_k = base / "K"
            dir_kelvin = base / "\u212a"
            dir_k.mkdir()
            dir_kelvin.mkdir()
            vault = base / "Vault"
            bdir = vault / "kelvin_escape"
            (bdir / "before").mkdir(parents=True)
            b_data = b"BEFORE_KELVIN"
            (bdir / "before" / "0001.blob").write_bytes(b_data)
            b_sha = hashlib.sha256(b_data).hexdigest()
            (dir_kelvin / "MRFiles.ini").write_bytes(b_data)
            (bdir / "manifest.json").write_text(
                json.dumps({
                    "schema_version": 1, "backup_id": "kelvin_escape", "uff_dir": str(dir_kelvin),
                    "files": [{"label": "MRFiles.ini", "target_path": str(dir_kelvin / "MRFiles.ini"), "backup_blob": "before/0001.blob", "before_sha256": b_sha, "after_sha256": b_sha}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "ERR_UFF_ROLLBACK_TARGET_ESCAPE"):
                oc.rollback_origin_uff(backup_id="kelvin_escape", uff_dir=dir_k, vault_dir=vault, apply=False)

        # 1b. Blocker #1b: Legitimate Windows uppercase MRFILES.INI round-trips through clean -> rollback cleanly!
        if os.name == "nt":
            with tempfile.TemporaryDirectory(prefix="uff_hyg_r4_upper_") as td:
                base = Path(td)
                uff = base / "UFF"
                uff.mkdir()
                vault = base / "Vault"
                user_opju = base / "RealProj.opju"
                user_opju.write_bytes(b"CPYUA_REAL")
                upper_mr = uff / "MRFILES.INI"
                orig_mr_bytes = b"\xff\xfe" + (
                    "[Recent File List]\r\n"
                    "File1=C:\\Users\\demo\\AppData\\Local\\Temp\\sciorigin_up\\bad.opju\r\n"
                    f"File2={user_opju}\r\n"
                ).encode("utf-16-le")
                upper_mr.write_bytes(orig_mr_bytes)
                empty_inv = lambda: oc.OriginProcessInventory(status="complete", processes=(), errors=())
                cl = oc.clean_origin_uff(uff_dir=uff, vault_dir=vault, apply=True, clean_registry=False, inventory_fn=empty_inv)
                self.assertEqual(cl["status"], "applied")
                rb = oc.rollback_origin_uff(backup_id=cl["backup_id"], uff_dir=uff, vault_dir=vault, apply=True, inventory_fn=empty_inv)
                self.assertEqual(rb["status"], "restored")
                self.assertEqual(upper_mr.read_bytes(), orig_mr_bytes)

        # 2. Blocker #2: Kernel-exclusive CAS write truncates cleanly AND must_not_exist fallback never blind-unlinks target
        with tempfile.TemporaryDirectory(prefix="uff_hyg_r4_cas_") as td:
            p = Path(td) / "cas.txt"
            p.write_bytes(b"LONG_ORIGINAL_CONTENT_1234567890")
            sha0 = _sha(p)
            oc._atomic_write_bytes(p, b"SHORT", expected_existing_sha256=sha0)
            self.assertEqual(p.read_bytes(), b"SHORT")

            # Simulate os.link write-failure / FileExistsError: NEVER touches concurrent target!
            p2 = Path(td) / "concurrent.pdf"
            p2.write_bytes(b"OTHER_PROCESS_FILE")
            with self.assertRaisesRegex(RuntimeError, "ERR_UFF_TOCTOU_MODIFIED"):
                oc._atomic_write_bytes(p2, b"STALE_QUAR", must_not_exist=True)
            self.assertEqual(p2.read_bytes(), b"OTHER_PROCESS_FILE")

            # Fallback Win32 CREATE_NEW exclusive write: verify FileDispositionInfo called on WriteFile failure
            if os.name == "nt":
                import ctypes

                fb_target = Path(td) / "fb_new.pdf"
                oc._win32_create_new_exclusive_write(fb_target, b"FB_OK_DATA")
                self.assertEqual(fb_target.read_bytes(), b"FB_OK_DATA")
                with self.assertRaisesRegex(RuntimeError, "ERR_UFF_TOCTOU_MODIFIED"):
                    oc._win32_create_new_exclusive_write(fb_target, b"OVERWRITE_ATTEMPT")
                self.assertEqual(fb_target.read_bytes(), b"FB_OK_DATA")

                # Verify WriteFile failure marks handle for deletion BEFORE CloseHandle (zero path unlink!)
                fb_fail = Path(td) / "fb_fail.pdf"
                orig_windll = ctypes.WinDLL
                disp_called = {"called": False}

                class _SpyFn:
                    def __init__(self, real_fn):
                        self._real = real_fn

                    @property
                    def restype(self):
                        return self._real.restype

                    @restype.setter
                    def restype(self, v):
                        self._real.restype = v

                    @property
                    def argtypes(self):
                        return self._real.argtypes

                    @argtypes.setter
                    def argtypes(self, v):
                        self._real.argtypes = v

                    def __call__(self, *a):
                        disp_called["called"] = True
                        return self._real(*a)

                class _WrapK32:
                    def __init__(self, real_k32):
                        self._real = real_k32
                        self._spy_disp = _SpyFn(real_k32.SetFileInformationByHandle)

                    def __getattr__(self, name):
                        if name == "WriteFile":
                            def _fail_write(*_a):
                                ctypes.set_last_error(112)  # ERROR_DISK_FULL
                                return 0
                            _fail_write.restype = None
                            _fail_write.argtypes = None
                            return _fail_write
                        if name == "SetFileInformationByHandle":
                            return self._spy_disp
                        return getattr(self._real, name)

                with mock.patch.object(ctypes, "WinDLL", side_effect=lambda *a, **kw: _WrapK32(orig_windll(*a, **kw))):
                    with self.assertRaises(OSError):
                        oc._win32_create_new_exclusive_write(fb_fail, b"WILL_FAIL")
                self.assertTrue(disp_called["called"])
                self.assertFalse(fb_fail.exists())

        # 3. Blocker #3: Watchdog detects PID reuse (200, 100) -> (200, 999) and flags foreign_origin_seen=True!
        import time as _time

        same_proc_inv = oc.OriginProcessInventory(
            status="complete", processes=(oc.OriginProcessInfo(pid=200, creation_time_100ns=100),), errors=()
        )
        reused_proc_inv = oc.OriginProcessInventory(
            status="complete", processes=(oc.OriginProcessInfo(pid=200, creation_time_100ns=999),), errors=()
        )
        with mock.patch.object(oc, "inspect_origin_process_inventory", return_value=same_proc_inv):
            wd_ok = oc.OriginModalWatchdog(
                [200],
                poll_interval_s=0.02,
                confirm_s=1.0,
                enabled=True,
                dialog_finder=lambda _p: [],
                owned_creation_times={200: 100},
                track_foreign_pids=True,
            ).start()
            try:
                _time.sleep(0.08)
            finally:
                wd_ok.stop()
            self.assertFalse(wd_ok.foreign_origin_seen)

        with mock.patch.object(oc, "inspect_origin_process_inventory", return_value=reused_proc_inv):
            wd_reused = oc.OriginModalWatchdog(
                [200],
                poll_interval_s=0.02,
                confirm_s=1.0,
                enabled=True,
                dialog_finder=lambda _p: [],
                owned_creation_times={200: 100},
                track_foreign_pids=True,
            ).start()
            try:
                deadline = _time.monotonic() + 1.0
                while not wd_reused.foreign_origin_seen and _time.monotonic() < deadline:
                    _time.sleep(0.02)
            finally:
                wd_reused.stop()
            self.assertTrue(wd_reused.foreign_origin_seen)

        # 4. Blocker #5: UNC server name matching ERR_* (and even allowlisted code names!) NEVER leaks in anonymized reports!
        def _collect_strings(obj):
            if isinstance(obj, str):
                yield obj
            elif isinstance(obj, dict):
                for v in obj.values():
                    yield from _collect_strings(v)
            elif isinstance(obj, list):
                for v in obj:
                    yield from _collect_strings(v)

        with tempfile.TemporaryDirectory(prefix="uff_hyg_r4_unc_err_") as td:
            uff = Path(td) / "UFF"
            uff.mkdir()
            unc_err1 = PermissionError(13, "Permission denied", r"\\ERR_LAB42\Private Share\MRFiles.ini")
            unc_err2 = PermissionError(13, "Permission denied", r"\\ERR_UFF_XML_UNSAFE\SecretVault\OriginProjHistory.txt")
            with (
                mock.patch.object(oc, "_analyze_and_patch_mrfiles_ini", side_effect=unc_err1),
                mock.patch.object(oc, "_analyze_and_patch_proj_history", side_effect=unc_err2),
            ):
                anon_direct = json.loads(json.dumps(oc.audit_origin_uff_hygiene(uff_dir=uff, include_details=False)))
                det = oc.audit_origin_uff_hygiene(uff_dir=uff, include_details=True)
                anon_derived = json.loads(json.dumps(oc.anonymize_uff_audit_report(det)))
            for payload in (anon_direct, anon_derived):
                self.assertEqual(payload["recent_files"]["error"], "MRFiles.ini: PermissionError")
                self.assertEqual(payload["project_history"]["error"], "OriginProjHistory.txt: PermissionError")
                for s in _collect_strings(payload):
                    for secret in ("ERR_LAB42", "ERR_UFF_XML_UNSAFE", "Private Share", "SecretVault", "\\\\"):
                        self.assertNotIn(secret, s, f"Leaked {secret!r} in anonymized value {s!r}")

        # 5. Suggestion: Direct WinDLL mock testing single pinned-handle verification & termination for match vs non-Origin
        if os.name == "nt":
            import ctypes

            class _FakeFn:
                def __init__(self, impl):
                    self._impl = impl
                    self.restype = None
                    self.argtypes = None

                def __call__(self, *args):
                    return self._impl(*args)

            def _run_pinned_case(ct_val: int, exe_path: str, exp_ct: int):
                log: list[tuple] = []

                def _open(access, _inh, pid):
                    log.append(("OpenProcess", access, pid))
                    return 0xCAFE

                def _times(h, ct_ptr, _et, _kt, _ut):
                    log.append(("GetProcessTimes", h))
                    ct_ptr._obj.dwLowDateTime = ct_val & 0xFFFFFFFF
                    ct_ptr._obj.dwHighDateTime = (ct_val >> 32) & 0xFFFFFFFF
                    return 1

                def _img(h, _f, buf, sz_ptr):
                    log.append(("QueryFullProcessImageNameW", h))
                    buf.value = exe_path
                    sz_ptr._obj.value = len(exe_path)
                    return 1

                def _term(h, code):
                    log.append(("TerminateProcess", h, code))
                    return 1

                def _close(h):
                    log.append(("CloseHandle", h))
                    return 1

                fk = types.SimpleNamespace(
                    OpenProcess=_FakeFn(_open),
                    GetProcessTimes=_FakeFn(_times),
                    QueryFullProcessImageNameW=_FakeFn(_img),
                    TerminateProcess=_FakeFn(_term),
                    CloseHandle=_FakeFn(_close),
                )
                with mock.patch.object(ctypes, "WinDLL", return_value=fk):
                    ok = oc._terminate_owned_origin_pid(777, expected_creation_time=exp_ct, require_creation_time=True)
                return ok, log

            # Non-Origin executable on same handle -> refuse termination, close handle
            ok_bad_exe, log_bad_exe = _run_pinned_case(55555, r"C:\Windows\System32\notepad.exe", 55555)
            self.assertFalse(ok_bad_exe)
            self.assertFalse(any(c[0] == "TerminateProcess" for c in log_bad_exe))
            self.assertIn(("CloseHandle", 0xCAFE), log_bad_exe)

            # Matching Origin64.exe + creation time -> terminates THAT EXACT SAME pinned handle
            ok_good, log_good = _run_pinned_case(55555, r"C:\Program Files\OriginLab\Origin2024\Origin64.exe", 55555)
            self.assertTrue(ok_good)
            self.assertEqual(
                log_good,
                [
                    ("OpenProcess", 0x1001, 777),
                    ("GetProcessTimes", 0xCAFE),
                    ("QueryFullProcessImageNameW", 0xCAFE),
                    ("TerminateProcess", 0xCAFE, 1),
                    ("CloseHandle", 0xCAFE),
                ],
            )

    def test_10_cli_fast_path_uff_commands_zero_numpy(self):
        with tempfile.TemporaryDirectory(prefix="uff_hyg_cli_") as td:
            fx = _make_sample_uff(Path(td))
            vault = Path(td) / "Vault"
            probe = (
                "import sys, runpy\n"
                f"sys.argv=['run_pipeline.py','uff-clean','--dry-run','--uff-root',r'{fx['uff']}','--vault-dir',r'{vault}','--no-registry']\n"
                f"try:\n runpy.run_path(r'{SCRIPTS_DIR / 'run_pipeline.py'}', run_name='__main__')\n"
                "except SystemExit as e:\n assert e.code == 0, e.code\n"
                "assert 'numpy' not in sys.modules, 'uff-clean must not import numpy'\n"
                "assert not any(m.startswith('packs') for m in sys.modules), 'uff-clean must not import packs'\n"
            )
            env = dict(os.environ)
            env["PYTHONUTF8"] = "1"
            proc = subprocess.run([sys.executable, "-B", "-c", probe], capture_output=True, text=True, encoding="utf-8", env=env, timeout=30, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "dry_run")
            self.assertEqual(payload["templates"]["uff_native_protected"], 2)


class TestV971LiveOriginUffHygiene(unittest.TestCase):
    """Host live OriginPro gate verifying zero UFF pollution across a real headless render/export/save."""

    def test_11_live_origin_session_leaves_uff_bit_for_bit_identical(self):
        if os.name != "nt":
            self.skipTest("Windows-only live OriginPro test")
        if not oc.detect_installed_origins().get("ready_for_native_run"):
            self.skipTest("OriginPro not available on host")
        inv_pre = oc.inspect_origin_process_inventory()
        if inv_pre.status != "complete" or inv_pre.processes:
            self.skipTest(
                f"Skipping exclusive UFF live gate because OriginPro is currently running (status={inv_pre.status}, pids={sorted(inv_pre.pids)})"
            )

        u_dirs, _ = oc.discover_origin_user_files_dirs()
        self.assertTrue(u_dirs, "Origin User Files Folder must exist")
        uff = u_dirs[0]

        before_files = {
            rel: ((uff / rel).exists(), _sha(uff / rel) if (uff / rel).is_file() else None)
            for rel in oc._UFF_GUARDED_REL_FILES
        }
        before_reg = {
            (r["subkey"], r["value_name"]): (r["existed"], r["reg_type"], r["value"])
            for r in oc._discover_origin_dialog_registry_targets()
        }

        with tempfile.TemporaryDirectory(prefix="sciorigin_v971_live_uff_") as td:
            td_p = Path(td)
            with ob.origin_session() as op:
                wks = op.new_sheet("w")
                wks.from_list(0, [1.0, 2.0, 3.0, 4.0], "X")
                wks.from_list(1, [2.0, 4.5, 6.0, 8.2], "Y")
                gp = oc.safe_new_graph(op, template="ORIGIN", lname="UffHygieneLive")
                gp[0].add_plot(wks, coly=1, colx=0, type="l")
                oc.safe_set_page_inches(gp, 3.5, 2.5)
                out_res = oc.safe_expgraph_tif_and_png(
                    op,
                    gp,
                    td_p,
                    "uff_live_check",
                    width_in=3.5,
                    tif_dpi=300,
                    margin_mode=2,
                    export_tif=True,
                    export_png=False,
                )
                out_png = oc.safe_expgraph_tif_and_png(
                    op,
                    gp,
                    td_p,
                    "uff_live_draft",
                    width_in=3.5,
                    tif_dpi=120,
                    margin_mode=2,
                    export_tif=False,
                    export_png=True,
                )
                out_pdf = oc.safe_expgraph_pdf(
                    op,
                    gp,
                    td_p,
                    "uff_live_pdf",
                    width_in=3.5,
                    margin_mode=2,
                )
                self.assertTrue(Path(out_res["tif"]).is_file())
                self.assertTrue(Path(out_png["png"]).is_file())
                self.assertTrue(Path(out_pdf).is_file())
                self.assertTrue(op.save(str(td_p / "uff_live_check.opju")))

        guard_rep = oc.get_last_uff_guard_report()
        self.assertIsNotNone(guard_rep)
        self.assertEqual(guard_rep["status"], "restored", guard_rep)

        for rel, (ex_b, sha_b) in before_files.items():
            fp = uff / rel
            self.assertEqual(fp.exists(), ex_b, f"UFF file existence changed for {rel}")
            if ex_b:
                self.assertEqual(_sha(fp), sha_b, f"UFF file content drifted for {rel}")

        after_reg = {
            (r["subkey"], r["value_name"]): (r["existed"], r["reg_type"], r["value"])
            for r in oc._discover_origin_dialog_registry_targets()
        }
        self.assertEqual(after_reg, before_reg, "HKCU Origin Dialog PathTrack drifted after guarded session")


if __name__ == "__main__":
    unittest.main()
