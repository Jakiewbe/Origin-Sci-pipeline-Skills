"""MCP tests for 18-tool upgrade: render_batch, export_compose, sync_layout, starter path rewrite, and static caching."""
from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_PY = REPO_ROOT / "integrations" / "originsci_mcp" / "server.py"
TEST_EDIT_DIR = REPO_ROOT / "tests" / "originsci_edit"
if str(TEST_EDIT_DIR) not in sys.path:
    sys.path.insert(0, str(TEST_EDIT_DIR))

from mcp_stdio_client import StdioMcpClient, text_payload  # noqa: E402


def _find_mcp_python() -> str | None:
    env_p = os.environ.get("ORIGINSCI_MCP_PYTHON", "").strip()
    if env_p and Path(env_p).is_file():
        return env_p
    for cand in (
        REPO_ROOT / "integrations" / "originsci_mcp" / ".venv" / "Scripts" / "python.exe",
        REPO_ROOT / "integrations" / "originsci_mcp" / ".venv" / "bin" / "python",
    ):
        if cand.is_file():
            return str(cand)
    try:
        import mcp  # noqa: F401
        return sys.executable
    except Exception:
        return None


def _load_rewrite_fn() -> Any:
    """Load pure `_rewrite_starter_data_paths` directly from server.py AST without requiring `mcp` SDK in test venv."""
    src = SERVER_PY.read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_rewrite_starter_data_paths":
            mod = ast.Module(body=[node], type_ignores=[])
            ns: dict[str, Any] = {"Any": Any}
            exec(compile(mod, str(SERVER_PY), "exec"), ns)
            return ns["_rewrite_starter_data_paths"]
    raise AssertionError("_rewrite_starter_data_paths not found in server.py")


def test_rewrite_starter_data_paths_covers_top_level_and_nested_band_fields():
    rewrite_fn = _load_rewrite_fn()
    cfg = {
        "mode": "band_structure",
        "input_file": "C:/abs/secret/bands.csv",
        "band_groups": [{"name": "Up", "file": "C:/abs/secret/up.csv", "cols": ["b1"]}],
        "dos": {"input_file": "C:/abs/secret/dos.csv"},
    }
    rewrite_fn(cfg, "sub/bands.csv")
    assert cfg["input_file"] == "sub/bands.csv"
    assert cfg["band_groups"][0]["file"] == "sub/bands.csv"
    assert cfg["dos"]["input_file"] == "sub/bands.csv"


def test_server_static_contracts_18_tools_and_safe_worker_routing():
    src = SERVER_PY.read_text(encoding="utf-8")
    assert src.count("@server.tool(") == 18
    assert 'SERVER_VERSION = "0.4.0"' in src
    for tok in (
        'name="export_compose"',
        'name="sync_layout"',
        'name="render_batch"',
        '"export-compose"',
        '"sync-layout"',
        '"run-batch"',
        "_STATIC_CLI_CACHE",
        "_recover_committed_sync_payload",
        "stage_dir_created",
        "_verify_open_fd_under_roots",
        "_stage_verified_opju_copy",
        '"--expected-src-sha256"',
        '"ERR_REVISION_TAMPERED"',
        "not (0 <= auto_heal <= 3)",
        "duplicate target panel key",
    ):
        assert tok in src
    # Ensure wildcard rev_dir.glob("*.opju") is gone from _resolve_opju_source_arg and export_ppt!
    assert 'rev_dir.glob("*.opju")' not in src

    rp_src = (REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts" / "run_pipeline.py").read_text(encoding="utf-8")
    # Ensure writable `sync-layout` is NOT blindly retried in persistent worker loop
    idx = rp_src.index("_retryable_cmds = {")
    block = rp_src[idx : idx + 320]
    assert '"sync-layout"' not in block
    assert '"run-batch"' not in block


def test_mcp_propose_band_render_batch_and_guardrails(tmp_path: Path):
    mcp_py = _find_mcp_python()
    if mcp_py is None:
        pytest.skip("ORIGINSCI_MCP_PYTHON (mcp>=2.3 interpreter) is not configured")

    in_root = tmp_path / "inputs"
    ws_root = tmp_path / "ws"
    in_root.mkdir()
    ws_root.mkdir()

    k = np.linspace(0.0, 1.5, 25)
    df_b = pd.DataFrame(
        {
            "k": k,
            **{f"band_{i}": -2.0 + 0.5 * i + 0.25 * np.cos(3.0 * k + i) for i in range(1, 7)},
        }
    )
    df_b.to_csv(in_root / "si_bands.csv", index=False)

    env = dict(os.environ)
    env["ORIGINSCI_MCP_INPUT_ROOT"] = str(in_root)
    env["ORIGINSCI_MCP_WORKSPACE_ROOT"] = str(ws_root)
    env["ORIGINSCI_MCP_PERSISTENT_WORKER"] = "0"
    env.setdefault("ORIGINSCI_PYTHON", sys.executable)

    c = StdioMcpClient([mcp_py, "-B", str(SERVER_PY)], env=env, cwd=str(REPO_ROOT))
    try:
        c.initialize()

        # 1. Static cache works across repeated list_plot_catalog calls and includes band_structure
        r_cat1 = c.call_tool("list_plot_catalog", {"query": "band_structure"})
        assert not r_cat1.get("isError"), r_cat1
        p_cat1 = text_payload(r_cat1)
        assert "band_structure" in p_cat1.get("grammar_modes", [])
        r_cat2 = c.call_tool("list_plot_catalog", {"query": "band_structure"})
        assert not r_cat2.get("isError")

        # 2. propose_plot on wide band CSV returns portable relative input_file ready for validate & render_batch!
        r_prop = c.call_tool("propose_plot", {"data_path": "si_bands.csv"})
        assert not r_prop.get("isError"), r_prop
        p_prop = text_payload(r_prop)
        starter = p_prop["starter_config"]
        assert starter["mode"] == "band_structure"
        assert starter["input_file"] == "si_bands.csv"

        r_val = c.call_tool("validate_plot_config", {"config": starter})
        assert not r_val.get("isError"), r_val

        # 3. render_batch executes 2 offline configs in isolated item dirs and reports exact counts
        cfg2 = {
            "mode": "band_structure",
            "title": "Inline_Band_Test",
            "energy_reference": "fermi_relative",
            "k": [0.0, 0.5, 1.0, 1.5],
            "bands": [[-1.0, -0.5, -0.3, -1.0], [1.0, 0.8, 1.1, 1.0]],
            "k_path": {"tick_positions": [0.0, 0.5, 1.0, 1.5], "tick_labels": ["Γ", "M", "K", "Γ"]},
        }
        r_batch = c.call_tool(
            "render_batch",
            {"configs": [starter, cfg2], "batch_id": "test-batch-01", "skip_origin": True, "auto_heal": 0},
        )
        assert not r_batch.get("isError"), r_batch
        p_batch = text_payload(r_batch)
        assert p_batch["batch_id"] == "test-batch-01"
        assert p_batch["total"] == 2
        assert p_batch["succeeded"] == 2
        assert p_batch["failed"] == 0
        assert p_batch["not_run"] == 0
        assert (ws_root / "_plots" / "test-batch-01" / "batch_manifest.json").is_file()

        # 4. Guardrails on render_batch, export_compose, sync_layout
        r_over = c.call_tool("render_batch", {"configs": [cfg2] * 17, "skip_origin": True})
        assert r_over.get("isError")
        assert text_payload(r_over)["error_code"] == "ERR_INVALID_ARGUMENT"

        bad_cfg = dict(cfg2, writeback={"enabled": True})
        r_forb = c.call_tool("render_batch", {"configs": [bad_cfg], "skip_origin": True})
        assert r_forb.get("isError")
        assert text_payload(r_forb)["error_code"] == "ERR_FORBIDDEN_CONFIG_KEY"

        r_ec_bad = c.call_tool("export_compose", {"project_path": "../escape.opju"})
        assert r_ec_bad.get("isError")
        assert text_payload(r_ec_bad)["error_code"] in ("ERR_PATH_OUTSIDE_ROOT", "ERR_INVALID_ARGUMENT")

        r_ec_fmt = c.call_tool("export_compose", {"project_path": "a.opju", "format": "bmp"})
        assert r_ec_fmt.get("isError")
        assert text_payload(r_ec_fmt)["error_code"] == "ERR_INVALID_ARGUMENT"

        r_sl_dup = c.call_tool(
            "sync_layout",
            {
                "reference_project_path": "ref.opju",
                "target_project_path": "tgt.opju",
                "panel_map": {"Panel_A": "Panel_1", "Panel_B": "Panel_1"},
            },
        )
        assert r_sl_dup.get("isError")
        assert text_payload(r_sl_dup)["error_code"] == "ERR_INVALID_ARGUMENT"
    finally:
        c.close()


def _import_server_module_for_offline_tests():
    """Import `integrations/originsci_mcp/server.py` directly even in a Python env without `mcp` installed."""
    import importlib.util
    import types

    injected: dict[str, Any] = {}
    need_stubs = importlib.util.find_spec("mcp") is None
    if need_stubs:
        class _TextContent:
            def __init__(self, *, type: str = "text", text: str = ""):
                self.type = type
                self.text = text

        class _CallToolResult:
            def __init__(self, *, content: list[Any], is_error: bool = False):
                self.content = content
                self.is_error = is_error

        class _Image:
            def __init__(self, *, path: str = ""):
                self.path = path

            def to_image_content(self):
                return {"type": "image", "path": self.path}

        class _MCPServer:
            def __init__(self, *a, **kw):
                pass

            def tool(self, *a, **kw):
                def _dec(fn):
                    return fn
                return _dec

            def resource(self, *a, **kw):
                def _dec(fn):
                    return fn
                return _dec

            def prompt(self, *a, **kw):
                def _dec(fn):
                    return fn
                return _dec

        mcp_mod = types.ModuleType("mcp")
        types_mod = types.ModuleType("mcp.types")
        types_mod.CallToolResult = _CallToolResult
        types_mod.TextContent = _TextContent
        srv_pkg = types.ModuleType("mcp.server")
        mcpsrv_mod = types.ModuleType("mcp.server.mcpserver")
        mcpsrv_mod.Image = _Image
        mcpsrv_mod.MCPServer = _MCPServer
        for k, v in (
            ("mcp", mcp_mod),
            ("mcp.types", types_mod),
            ("mcp.server", srv_pkg),
            ("mcp.server.mcpserver", mcpsrv_mod),
        ):
            injected[k] = sys.modules.get(k)
            sys.modules[k] = v

    if importlib.util.find_spec("pydantic") is None:
        pyd_mod = types.ModuleType("pydantic")
        pyd_mod.BaseModel = object
        pyd_mod.ConfigDict = dict
        pyd_mod.Field = lambda *a, **kw: None
        injected["pydantic"] = sys.modules.get("pydantic")
        sys.modules["pydantic"] = pyd_mod

    try:
        spec = importlib.util.spec_from_file_location("_test_originsci_mcp_server", SERVER_PY)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, prev in injected.items():
            if prev is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = prev


def test_sync_layout_preserves_committed_opju_on_worker_crash_timeout_and_bad_json(tmp_path: Path, monkeypatch):
    import hashlib
    import json as _json

    srv = _import_server_module_for_offline_tests()
    in_root = tmp_path / "inputs"
    ws_root = tmp_path / "ws"
    in_root.mkdir()
    ws_root.mkdir()
    (in_root / "ref.opju").write_bytes(b"REF_OPJU_BYTES_12345")
    (in_root / "tgt.opju").write_bytes(b"TGT_OPJU_BYTES_67890")
    monkeypatch.setenv("ORIGINSCI_MCP_INPUT_ROOT", str(in_root))
    monkeypatch.setenv("ORIGINSCI_MCP_WORKSPACE_ROOT", str(ws_root))

    for idx, err_code in enumerate(("ERR_MCP_WORKER", "ERR_MCP_TIMEOUT", "ERR_MCP_BAD_CLI_OUTPUT")):
        def _fake_run_cli_post_opju(cli_args, **kw):
            out_opju = Path(cli_args[cli_args.index("-o") + 1])
            out_opju.write_bytes(b"COMMITTED_SYNCED_OPJU_CONTENT")
            return {"status": "error", "error_code": err_code, "detail": f"simulated {err_code}"}

        monkeypatch.setattr(srv, "_run_cli", _fake_run_cli_post_opju)
        eid = f"sync-crash-{idx}"
        res = srv.sync_layout(
            reference_project_path="ref.opju",
            target_project_path="tgt.opju",
            export_tif=True,
            export_id=eid,
        )
        pay = _json.loads(res.content[0].text)
        assert res.is_error is True
        assert pay["opju_committed"] is None
        assert pay["commit_status"] == "unknown_artifact_present"
        assert pay["partial_success"] is False
        assert pay["export_id"] == eid
        preserved = ws_root / pay["existing_opju_rel"]
        assert preserved.is_file()
        assert preserved.read_bytes() == b"COMMITTED_SYNCED_OPJU_CONTENT"

    # Explicit export_failed preserves committed .opju, never claims tif_committed, and cleans ONLY verified SciOrigin hidden .tmp
    def _fake_export_failed(cli_args, **kw):
        out_opju = Path(cli_args[cli_args.index("-o") + 1])
        out_tif = Path(cli_args[cli_args.index("--export-tif") + 1])
        opju_b_ef = b"COMMITTED_OPJU_EXPFAIL"
        out_opju.write_bytes(opju_b_ef)
        out_tif.write_bytes(b"PROTECTED_OR_EXISTING_TIF")
        (out_opju.parent / ".tgt_synced.12345.a1b2c3d4.tmp.tif").write_bytes(b"OWNED_STAGED_TMP")
        (out_opju.parent / "user.tmp.keep").write_bytes(b"USER_FILE_WITH_DOT_TMP")
        return {
            "status": "error",
            "execution_mode": "origin_native",
            "error_code": "ERR_SYNC_LAYOUT_EXPORT_FAILED",
            "opju_committed": True,
            "output_sha256": hashlib.sha256(opju_b_ef).hexdigest(),
            "export_failed": True,
        }

    monkeypatch.setattr(srv, "_run_cli", _fake_export_failed)
    res_ef = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_tif=True,
        export_id="sync-expfail",
    )
    pay_ef = _json.loads(res_ef.content[0].text)
    assert pay_ef["opju_committed"] is True and pay_ef["commit_status"] == "committed" and pay_ef["partial_success"] is True
    assert pay_ef["tif_committed"] is False and "export_tif_rel" not in pay_ef
    assert (ws_root / pay_ef["output_opju_rel"]).is_file()
    assert (ws_root / pay_ef["output_opju_rel"]).with_suffix(".tif").read_bytes() == b"PROTECTED_OR_EXISTING_TIF"
    # MCP server MUST NEVER unlink files it did not exclusively create (native ops clean their own temp files)
    assert ((ws_root / pay_ef["output_opju_rel"]).parent / ".tgt_synced.12345.a1b2c3d4.tmp.tif").read_bytes() == b"OWNED_STAGED_TMP"
    assert ((ws_root / pay_ef["output_opju_rel"]).parent / "user.tmp.keep").read_bytes() == b"USER_FILE_WITH_DOT_TMP"

    # Unstructured crash after files appear preserves both files untouched & honestly reports unknown_artifact_present
    def _fake_crash_after_both_committed(cli_args, **kw):
        out_opju = Path(cli_args[cli_args.index("-o") + 1])
        out_tif = Path(cli_args[cli_args.index("--export-tif") + 1])
        out_opju.write_bytes(b"COMMITTED_OPJU_BOTH")
        out_tif.write_bytes(b"COMMITTED_ATOMIC_TIF")
        return {"status": "error", "error_code": "ERR_MCP_WORKER", "detail": "worker exited after atomic tif commit"}

    monkeypatch.setattr(srv, "_run_cli", _fake_crash_after_both_committed)
    res_both = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_tif=True,
        export_id="sync-both-committed",
    )
    pay_both = _json.loads(res_both.content[0].text)
    assert pay_both["opju_committed"] is None and pay_both["tif_committed"] is None
    assert pay_both["commit_status"] == "unknown_artifact_present" and pay_both["partial_success"] is False
    assert (ws_root / pay_both["existing_opju_rel"]).read_bytes() == b"COMMITTED_OPJU_BOTH"
    assert (ws_root / pay_both["existing_tif_rel"]).read_bytes() == b"COMMITTED_ATOMIC_TIF"

    # Unexpected Python exception raised AFTER file appears preserves file and reports unknown_artifact_present
    def _fake_raise_after_commit(cli_args, **kw):
        out_opju = Path(cli_args[cli_args.index("-o") + 1])
        out_opju.write_bytes(b"COMMITTED_BEFORE_RAISE")
        raise RuntimeError("boom after commit")

    monkeypatch.setattr(srv, "_run_cli", _fake_raise_after_commit)
    res_exc = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_tif=True,
        export_id="sync-exc-after-commit",
    )
    pay_exc = _json.loads(res_exc.content[0].text)
    assert res_exc.is_error is True
    assert pay_exc["error_code"] == "ERR_MCP_INTERNAL"
    assert pay_exc["opju_committed"] is None
    assert pay_exc["commit_status"] == "unknown_artifact_present"
    assert pay_exc["partial_success"] is False
    assert pay_exc["export_id"] == "sync-exc-after-commit"
    assert (ws_root / pay_exc["existing_opju_rel"]).read_bytes() == b"COMMITTED_BEFORE_RAISE"

    # Stage directory ownership guard: pre-existing colliding stage_dir MUST NOT be deleted by finally
    eroot = ws_root / "_exports"
    eroot.mkdir(parents=True, exist_ok=True)
    fixed_hex = "aabbccddeeff00112233445566778899"
    for prefix, fn_call in (
        (".stage_compose_", lambda: srv.export_compose(project_path="ref.opju", export_id="ec-stage-collide")),
        (".stage_sync_", lambda: srv.sync_layout(reference_project_path="ref.opju", target_project_path="tgt.opju", export_id="sl-stage-collide")),
        (".stage_ppt_", lambda: srv.export_ppt(project_path="ref.opju", export_id="pp-stage-collide")),
    ):
        colliding = eroot / f"{prefix}{fixed_hex[:10]}"
        colliding.mkdir(parents=False, exist_ok=True)
        sentinel = colliding / "do_not_delete.txt"
        sentinel.write_text("owned-by-other", encoding="utf-8")
        monkeypatch.setattr(srv.uuid, "uuid4", lambda: type("U", (), {"hex": fixed_hex})())
        res_col = fn_call()
        assert res_col.is_error is True
        assert sentinel.is_file() and sentinel.read_text(encoding="utf-8") == "owned-by-other"

    # Pre-commit failure (no .opju written) MUST clean up empty export directory
    monkeypatch.setattr(srv.uuid, "uuid4", __import__("uuid").uuid4)
    monkeypatch.setattr(srv, "_run_cli", lambda args, **kw: {"status": "error", "error_code": "ERR_MCP_WORKER"})
    res_pre = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_id="sync-precommit-fail",
    )
    assert res_pre.is_error is True
    assert not (ws_root / "_exports" / "sync-precommit-fail").exists()


def test_revision_toctou_manifest_validation_and_native_hash_guards(tmp_path: Path, monkeypatch):
    import hashlib
    import json as _json

    scripts_dir = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import origin_native_ops as ono

    srv = _import_server_module_for_offline_tests()
    in_root = tmp_path / "inputs"
    ws_root = tmp_path / "ws"
    in_root.mkdir()
    ws_root.mkdir()
    monkeypatch.setenv("ORIGINSCI_MCP_INPUT_ROOT", str(in_root))
    monkeypatch.setenv("ORIGINSCI_MCP_WORKSPACE_ROOT", str(ws_root))

    def _make_edit_ws(wid: str, *, cur_rev: str = "r0", rev_key: str = "r0", drop_man_sha: bool = False):
        wdir = ws_root / wid
        rdir = wdir / "revisions" / rev_key
        rdir.mkdir(parents=True, exist_ok=True)
        opju = rdir / "project.opju"
        man = rdir / "manifest.json"
        opju.write_bytes(b"VERIFIED_REVISION_OPJU_BYTES")
        man.write_text('{"schema_version": 1}', encoding="utf-8")
        p_sha = hashlib.sha256(opju.read_bytes()).hexdigest()
        m_sha = hashlib.sha256(man.read_bytes()).hexdigest()
        rec = {
            "project_rel": f"revisions/{rev_key}/project.opju",
            "project_sha256": p_sha,
            "manifest_rel": f"revisions/{rev_key}/manifest.json",
        }
        if not drop_man_sha:
            rec["manifest_sha256"] = m_sha
        (wdir / "workspace.json").write_text(
            _json.dumps({"schema_version": 1, "current_revision": cur_rev, "revisions": {rev_key: rec}}),
            encoding="utf-8",
        )
        return opju, p_sha

    # 1. Invalid default current_revision rejected by _validate_rev
    _make_edit_ws("ws_badrev", cur_rev="../escape", rev_key="r0")
    res_badrev = srv.export_compose(workspace_id="ws_badrev", export_id="ec-badrev")
    assert res_badrev.is_error is True
    assert _json.loads(res_badrev.content[0].text)["error_code"] == "ERR_INVALID_ARGUMENT"

    # 2. Missing manifest_sha256 rejected (cannot silently skip manifest verification)
    _make_edit_ws("ws_noman", drop_man_sha=True)
    res_noman = srv.export_compose(workspace_id="ws_noman", export_id="ec-noman")
    assert res_noman.is_error is True
    assert _json.loads(res_noman.content[0].text)["error_code"] == "ERR_WORKSPACE_CORRUPT"

    # 3. Single-pass staged copy isolates CLI from post-staging live revision replacement & passes expected SHA
    live_opju, verified_sha = _make_edit_ws("ws_toctou")
    seen_cli: dict[str, Any] = {}

    def _inspect_cli(cli_args, **kw):
        staged_p = Path(cli_args[1])
        # Simulate adversarial overwrite of live revision file AFTER staging!
        live_opju.write_bytes(b"TAMPERED_LIVE_BYTES_AFTER_STAGE")
        seen_cli["staged_path"] = staged_p
        seen_cli["staged_bytes"] = staged_p.read_bytes()
        seen_cli["exp_sha"] = cli_args[cli_args.index("--expected-src-sha256") + 1]
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        out_p.write_bytes(b"OK_TIF")
        return {
            "status": "success",
            "execution_mode": "origin_native",
            "output_sha256": hashlib.sha256(b"OK_TIF").hexdigest(),
        }

    monkeypatch.setattr(srv, "_run_cli", _inspect_cli)
    res_ok = srv.export_compose(workspace_id="ws_toctou", export_id="ec-toctou")
    assert res_ok.is_error is False
    assert seen_cli["staged_path"] != live_opju
    assert seen_cli["staged_bytes"] == b"VERIFIED_REVISION_OPJU_BYTES"
    assert seen_cli["exp_sha"] == verified_sha
    assert not seen_cli["staged_path"].exists()  # private stage dir cleaned up!

    # 4. Subsequent call sees tampered live revision inside _native_lock and rejects with ERR_REVISION_TAMPERED
    res_tamp = srv.export_compose(workspace_id="ws_toctou", export_id="ec-tamp")
    assert res_tamp.is_error is True
    assert _json.loads(res_tamp.content[0].text)["error_code"] == "ERR_REVISION_TAMPERED"

    # 5. Native ops reject working-copy SHA mismatch BEFORE launching OriginPro
    ref_p = tmp_path / "ref_native.opju"
    tgt_p = tmp_path / "tgt_native.opju"
    ref_p.write_bytes(b"NATIVE_REF_1")
    tgt_p.write_bytes(b"NATIVE_TGT_2")
    r_ec = ono.export_compose_opju(ref_p, tmp_path / "out.tif", expected_src_sha256="0" * 64)
    assert r_ec["status"] == "error" and r_ec["error_code"] == "ERR_REVISION_TAMPERED"
    r_sl = ono.sync_compose_layout(ref_p, tgt_p, output_opju=tmp_path / "out.opju", expected_tgt_sha256="0" * 64)
    assert r_sl["status"] == "error" and r_sl["error_code"] == "ERR_REVISION_TAMPERED"

    # 6. render_batch missing `config` key does NOT assign positional item_id/opju_rel fallback
    monkeypatch.setattr(
        srv,
        "_run_cli",
        lambda args, **kw: {"status": "success", "items": [{"status": "success"}]},
    )
    res_rb = srv.render_batch(
        configs=[{"mode": "line_scatter", "title": "A", "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]}],
        batch_id="batch-no-cfg-key",
        skip_origin=True,
        auto_heal=0,
    )
    pay_rb = _json.loads(res_rb.content[0].text)
    assert "item_id" not in pay_rb["items"][0]
    assert "opju_rel" not in pay_rb["items"][0]

    # 7. sync_layout recovers committed .opju even if _run_cli raises McpToolError post-commit
    ref_sync = in_root / "ref_s.opju"
    tgt_sync = in_root / "tgt_s.opju"
    ref_sync.write_bytes(b"REF_SYNC_OPJU")
    tgt_sync.write_bytes(b"TGT_SYNC_OPJU")

    def _commit_then_mcp_err(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        out_p.write_bytes(b"COMMITTED_SYNCED_OPJU")
        raise srv.McpToolError("ERR_CLI_TIMEOUT", "post-commit timeout after opju save")

    monkeypatch.setattr(srv, "_run_cli", _commit_then_mcp_err)
    res_rec = srv.sync_layout(
        reference_project_path="ref_s.opju",
        target_project_path="tgt_s.opju",
        export_id="sync-postcommit-mcperr",
        export_tif=False,
    )
    assert res_rec.is_error is True
    pay_rec = _json.loads(res_rec.content[0].text)
    assert pay_rec["opju_committed"] is None
    assert pay_rec["commit_status"] == "unknown_artifact_present"
    assert pay_rec["partial_success"] is False
    assert pay_rec["error_code"] == "ERR_CLI_TIMEOUT"
    assert (ws_root / pay_rec["existing_opju_rel"]).is_file()

    # 8. Blocker #1: sync_layout MUST preserve explicit opju_committed=False on concurrent protected file & never delete it
    def _concurrent_opju_protected(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        out_p.write_bytes(b"CONCURRENT_OTHER_PROCESS_OPJU")
        return {
            "status": "error",
            "error_code": "ERR_TARGET_EXISTS_PROTECTED",
            "detail": "concurrent file appeared",
            "opju_committed": False,
        }

    monkeypatch.setattr(srv, "_run_cli", _concurrent_opju_protected)
    res_prot = srv.sync_layout(
        reference_project_path="ref_s.opju",
        target_project_path="tgt_s.opju",
        export_id="sync-concurrent-opju",
        export_tif=False,
    )
    assert res_prot.is_error is True
    pay_prot = _json.loads(res_prot.content[0].text)
    assert pay_prot["opju_committed"] is False
    assert pay_prot.get("partial_success") is not True
    prot_opju_p = ws_root / "_exports" / "sync-concurrent-opju" / "tgt_s_synced.opju"
    assert prot_opju_p.is_file() and prot_opju_p.read_bytes() == b"CONCURRENT_OTHER_PROCESS_OPJU"

    # 9. Blocker #1: sync_layout export_failed=True with concurrent protected TIFF MUST NOT delete that TIFF
    def _concurrent_tif_protected(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        tif_p = Path(cli_args[cli_args.index("--export-tif") + 1])
        out_p.write_bytes(b"OUR_SYNCED_OPJU")
        tif_p.write_bytes(b"PROTECTED_CONCURRENT_TIFF")
        return {
            "status": "error",
            "execution_mode": "origin_native",
            "error_code": "ERR_SYNC_LAYOUT_EXPORT_FAILED",
            "export_error_code": "ERR_TARGET_EXISTS_PROTECTED",
            "detail": "protected tif existed",
            "opju_committed": True,
            "output_sha256": hashlib.sha256(b"OUR_SYNCED_OPJU").hexdigest(),
            "export_failed": True,
        }

    monkeypatch.setattr(srv, "_run_cli", _concurrent_tif_protected)
    res_ptif = srv.sync_layout(
        reference_project_path="ref_s.opju",
        target_project_path="tgt_s.opju",
        export_id="sync-concurrent-tif",
        export_tif=True,
    )
    assert res_ptif.is_error is True
    pay_ptif = _json.loads(res_ptif.content[0].text)
    assert pay_ptif["opju_committed"] is True
    assert pay_ptif.get("tif_committed") is not True
    assert "export_tif_rel" not in pay_ptif
    prot_tif_p = ws_root / "_exports" / "sync-concurrent-tif" / "tgt_s_synced.tif"
    assert prot_tif_p.is_file() and prot_tif_p.read_bytes() == b"PROTECTED_CONCURRENT_TIFF"

    # 10. Blocker #1: export_compose & export_ppt MUST NOT delete concurrently created protected target files
    def _concurrent_export_protected(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        out_p.write_bytes(b"PROTECTED_EXPORT_ARTIFACT")
        return {"status": "error", "error_code": "ERR_TARGET_EXISTS_PROTECTED", "detail": "exists"}

    monkeypatch.setattr(srv, "_run_cli", _concurrent_export_protected)
    res_ec_p = srv.export_compose(project_path="ref_s.opju", export_id="ec-concurrent-prot")
    assert res_ec_p.is_error is True
    assert (ws_root / "_exports" / "ec-concurrent-prot" / "ref_s.tif").read_bytes() == b"PROTECTED_EXPORT_ARTIFACT"
    res_ppt_p = srv.export_ppt(project_path="ref_s.opju", export_id="ppt-concurrent-prot")
    assert res_ppt_p.is_error is True
    assert (ws_root / "_exports" / "ppt-concurrent-prot" / "ref_s.pptx").read_bytes() == b"PROTECTED_EXPORT_ARTIFACT"

    # 11. Blocker #2: band_structure MCP scaffold_plot_config MUST NOT inject blank energy_unit=""
    b_csv = in_root / "bands_tpl.csv"
    b_csv.write_text("k,VB (meV),CB (meV)\n0,-100,200\n1,-50,250\n", encoding="utf-8")
    monkeypatch.setattr(
        srv,
        "_run_cli",
        lambda args, **kw: {
            "mode": "band_structure",
            "energy_reference": "fermi_relative",
            "energy_unit": "eV",
            "k": [0.0, 1.0],
            "bands": [[-1.0, -0.5]],
        },
    )
    tpl_res = srv.scaffold_plot_config(mode="band_structure", data_path="bands_tpl.csv")
    assert tpl_res.is_error is False
    tpl_pay = _json.loads(tpl_res.content[0].text)
    tpl_cfg = tpl_pay.get("config") or tpl_pay.get("template") or {}
    assert tpl_cfg.get("input_file") == "bands_tpl.csv"
    assert "energy_unit" not in tpl_cfg and "y_unit" not in tpl_cfg

    # 12. Round-6 Blocker #1 [critical]: legitimate target names containing `.tmp` (e.g. cell.tmp.opju -> cell.tmp_synced.opju/tif) MUST NEVER be unlinked!
    tmp_tgt = in_root / "cell.tmp.opju"
    tmp_tgt.write_bytes(b"CELL_TMP_SOURCE")

    def _dot_tmp_protected(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        tif_p = Path(cli_args[cli_args.index("--export-tif") + 1])
        out_p.write_bytes(b"PROTECTED_CELL_TMP_OPJU")
        tif_p.write_bytes(b"PROTECTED_CELL_TMP_TIF")
        return {
            "status": "error",
            "error_code": "ERR_TARGET_EXISTS_PROTECTED",
            "detail": "exists",
            "opju_committed": False,
        }

    monkeypatch.setattr(srv, "_run_cli", _dot_tmp_protected)
    res_dtmp = srv.sync_layout(
        reference_project_path="ref_s.opju",
        target_project_path="cell.tmp.opju",
        export_id="sync-dot-tmp-name",
        export_tif=True,
    )
    assert res_dtmp.is_error is True
    dt_dir = ws_root / "_exports" / "sync-dot-tmp-name"
    assert (dt_dir / "cell.tmp_synced.opju").read_bytes() == b"PROTECTED_CELL_TMP_OPJU"
    assert (dt_dir / "cell.tmp_synced.tif").read_bytes() == b"PROTECTED_CELL_TMP_TIF"

    # 13. Round-6 Blocker #2 [high]: ERR_MCP_CLI_SPAWN (CLI never started!) MUST NOT claim committed even if concurrent files exist
    def _cli_spawn_failed_with_concurrent(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        tif_p = Path(cli_args[cli_args.index("--export-tif") + 1])
        out_p.write_bytes(b"CONCURRENT_BEFORE_SPAWN_OPJU")
        tif_p.write_bytes(b"CONCURRENT_BEFORE_SPAWN_TIF")
        return {"status": "error", "error_code": "ERR_MCP_CLI_SPAWN", "detail": "python not found"}

    monkeypatch.setattr(srv, "_run_cli", _cli_spawn_failed_with_concurrent)
    res_spw = srv.sync_layout(
        reference_project_path="ref_s.opju",
        target_project_path="tgt_s.opju",
        export_id="sync-spawn-fail-concurrent",
        export_tif=True,
    )
    assert res_spw.is_error is True
    pay_spw = _json.loads(res_spw.content[0].text)
    assert pay_spw.get("opju_committed") is not True
    assert pay_spw.get("tif_committed") is not True
    assert pay_spw.get("partial_success") is not True
    spw_dir = ws_root / "_exports" / "sync-spawn-fail-concurrent"
    assert (spw_dir / "tgt_s_synced.opju").read_bytes() == b"CONCURRENT_BEFORE_SPAWN_OPJU"
    assert (spw_dir / "tgt_s_synced.tif").read_bytes() == b"CONCURRENT_BEFORE_SPAWN_TIF"


def test_round7_mcp_zero_unowned_unlink_receipt_hash_and_native_opju_guards(tmp_path: Path, monkeypatch):
    import hashlib
    import json as _json

    srv = _import_server_module_for_offline_tests()
    in_root = tmp_path / "inputs"
    ws_root = tmp_path / "ws"
    in_root.mkdir()
    ws_root.mkdir()
    (in_root / "ref.opju").write_bytes(b"R7_REF_OPJU")
    (in_root / "tgt.opju").write_bytes(b"R7_TGT_OPJU")
    monkeypatch.setenv("ORIGINSCI_MCP_INPUT_ROOT", str(in_root))
    monkeypatch.setenv("ORIGINSCI_MCP_WORKSPACE_ROOT", str(ws_root))

    # 1. Blocker #1 [critical]: ERR_MCP_CLI_SPAWN MUST NOT unlink hidden PID+hex temp files owned by another process!
    def _spawn_fail_with_unrelated_hidden_tmp(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        (out_p.parent / ".unrelated.98765.aabbccdd.tmp.opju").write_bytes(b"OTHER_PROC_TEMP")
        (out_p.parent / ".sciorigin_delivery.lock").write_bytes(b"LOCK")
        return {"status": "error", "error_code": "ERR_MCP_CLI_SPAWN", "detail": "spawn failed"}

    monkeypatch.setattr(srv, "_run_cli", _spawn_fail_with_unrelated_hidden_tmp)
    res_r7_spw = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_id="r7-spawn-keep-hidden",
        export_tif=False,
    )
    assert res_r7_spw.is_error is True
    spw_d = ws_root / "_exports" / "r7-spawn-keep-hidden"
    assert (spw_d / ".unrelated.98765.aabbccdd.tmp.opju").read_bytes() == b"OTHER_PROC_TEMP"
    assert (spw_d / ".sciorigin_delivery.lock").read_bytes() == b"LOCK"

    # 2. Blocker #1 [critical]: render_batch validates ALL configs in memory BEFORE creating any directory or file!
    orig_sanitize = srv._sanitize_plot_config
    call_count = {"n": 0}

    def _sanitize_fail_second(raw_cfg, *, job_dir, pending_writes=None):
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise srv.McpToolError("ERR_FORBIDDEN_CONFIG_KEY", "simulated item_02 failure")
        return orig_sanitize(raw_cfg, job_dir=job_dir, pending_writes=pending_writes)

    monkeypatch.setattr(srv, "_sanitize_plot_config", _sanitize_fail_second)
    res_rb_race = srv.render_batch(
        configs=[
            {"mode": "line_scatter", "title": "A", "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]},
            {"mode": "line_scatter", "title": "B", "series": [{"name": "s", "x": [0, 1], "y": [1, 2]}]},
        ],
        batch_id="r7-batch-race",
        skip_origin=True,
        auto_heal=0,
    )
    assert res_rb_race.is_error is True
    assert not (ws_root / "_plots" / "r7-batch-race").exists()
    monkeypatch.setattr(srv, "_sanitize_plot_config", orig_sanitize)

    # 3. Blocker #2a [high]: opju_committed=True with MISMATCHED output_sha256 MUST return opju_committed=False + ERR_SYNC_LAYOUT_HASH_MISMATCH
    def _sha_mismatch_err(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        out_p.write_bytes(b"DIFFERENT_BYTES_ON_DISK")
        return {
            "status": "error",
            "execution_mode": "origin_native",
            "error_code": "ERR_SYNC_LAYOUT_EXPORT_FAILED",
            "opju_committed": True,
            "export_failed": True,
            "output_sha256": "0" * 64,
        }

    monkeypatch.setattr(srv, "_run_cli", _sha_mismatch_err)
    res_hm = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_id="r7-hash-mismatch",
        export_tif=True,
    )
    assert res_hm.is_error is True
    pay_hm = _json.loads(res_hm.content[0].text)
    assert pay_hm["opju_committed"] is False
    assert pay_hm["commit_status"] == "hash_mismatch"
    assert pay_hm["error_code"] == "ERR_SYNC_LAYOUT_HASH_MISMATCH"
    assert pay_hm["partial_success"] is False
    assert "output_opju_rel" not in pay_hm
    assert (ws_root / pay_hm["existing_opju_rel"]).read_bytes() == b"DIFFERENT_BYTES_ON_DISK"

    # Missing disk file with opju_committed=True MUST also return opju_committed=False (never fall through with True)
    monkeypatch.setattr(
        srv,
        "_run_cli",
        lambda args, **kw: {
            "status": "error",
            "execution_mode": "origin_native",
            "error_code": "ERR_SYNC_LAYOUT",
            "opju_committed": True,
        },
    )
    res_miss = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_id="r7-missing-opju",
        export_tif=False,
    )
    pay_miss = _json.loads(res_miss.content[0].text)
    assert pay_miss["opju_committed"] is False
    assert pay_miss["error_code"] == "ERR_SYNC_LAYOUT_MISSING_OUTPUT"

    # 4. Blocker #2b [high]: concurrent TIFF on disk without explicit tif_committed=True MUST NOT be claimed tif_committed=True
    opju_bytes = b"VERIFIED_COMMITTED_OPJU_R7"
    opju_sha = hashlib.sha256(opju_bytes).hexdigest()

    def _opju_ok_concurrent_tif_no_receipt(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        tif_p = Path(cli_args[cli_args.index("--export-tif") + 1])
        out_p.write_bytes(opju_bytes)
        tif_p.write_bytes(b"CONCURRENT_UNVERIFIED_TIF")
        return {
            "status": "error",
            "execution_mode": "origin_native",
            "error_code": "ERR_SYNC_LAYOUT",
            "opju_committed": True,
            "output_sha256": opju_sha,
        }

    monkeypatch.setattr(srv, "_run_cli", _opju_ok_concurrent_tif_no_receipt)
    res_ctif = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_id="r7-concurrent-tif-unverified",
        export_tif=True,
    )
    pay_ctif = _json.loads(res_ctif.content[0].text)
    assert pay_ctif["opju_committed"] is True
    assert pay_ctif["tif_committed"] is None
    assert pay_ctif["export_tif_present"] is True
    assert "export_tif_rel" not in pay_ctif
    assert (ws_root / pay_ctif["existing_tif_rel"]).read_bytes() == b"CONCURRENT_UNVERIFIED_TIF"

    # Explicit native tif_committed=True + matching export_sha256 IS honored cleanly
    tif_bytes = b"VERIFIED_NATIVE_TIF_R7"
    tif_sha = hashlib.sha256(tif_bytes).hexdigest()

    def _opju_and_tif_verified_receipt(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        tif_p = Path(cli_args[cli_args.index("--export-tif") + 1])
        out_p.write_bytes(opju_bytes)
        tif_p.write_bytes(tif_bytes)
        return {
            "status": "error",
            "execution_mode": "origin_native",
            "error_code": "ERR_POST_CLEANUP",
            "opju_committed": True,
            "output_sha256": opju_sha,
            "tif_committed": True,
            "export_sha256": tif_sha,
        }

    monkeypatch.setattr(srv, "_run_cli", _opju_and_tif_verified_receipt)
    res_vtif = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_id="r7-verified-tif-receipt",
        export_tif=True,
    )
    pay_vtif = _json.loads(res_vtif.content[0].text)
    assert pay_vtif["opju_committed"] is True and pay_vtif["tif_committed"] is True
    assert (ws_root / pay_vtif["export_tif_rel"]).read_bytes() == tif_bytes

    # 5. Blocker #2c [high]: render_batch & render_plot MUST NEVER glob stray .opju or claim opju_rel unless execution_mode=='origin_native'
    def _fake_batch_offline_with_stray_opju(cli_args, **kw):
        cfg_p = Path(cli_args[1])
        stray = cfg_p.parent / "stray_concurrent.opju"
        stray.write_bytes(b"STRAY_OPJU")
        return {
            "status": "success",
            "execution_mode": "offline_preview",
            "items": [
                {"config": str(cfg_p), "status": "success", "execution_mode": "offline_preview", "opju": str(stray)}
            ],
        }

    monkeypatch.setattr(srv, "_run_cli", _fake_batch_offline_with_stray_opju)
    res_boff = srv.render_batch(
        configs=[{"mode": "line_scatter", "title": "Off", "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]}],
        batch_id="r7-batch-offline-stray",
        skip_origin=True,
        auto_heal=0,
    )
    pay_boff = _json.loads(res_boff.content[0].text)
    assert pay_boff["items"][0]["opju_rel"] is None

    def _fake_plot_offline_with_stray_opju(cli_args, **kw):
        cfg_p = Path(cli_args[1])
        (cfg_p.parent / "stray_plot.opju").write_bytes(b"STRAY_PLOT_OPJU")
        return {"status": "success", "execution_mode": "offline_preview", "opju": None}

    monkeypatch.setattr(srv, "_run_cli", _fake_plot_offline_with_stray_opju)
    res_poff = srv.render_plot(
        config={"mode": "line_scatter", "title": "OffPlot", "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]},
        job_id="r7-plot-offline-stray",
        skip_origin=True,
        auto_heal=0,
        include_preview=False,
    )
    pay_poff = _json.loads(res_poff.content[0].text)
    assert pay_poff["opju_rel"] is None

    def _fake_plot_native_no_opju_stray_present(cli_args, **kw):
        cfg_p = Path(cli_args[1])
        (cfg_p.parent / "stray_native.opju").write_bytes(b"STRAY_NATIVE_OPJU")
        return {"status": "success", "execution_mode": "origin_native", "opju": None}

    monkeypatch.setattr(srv, "_run_cli", _fake_plot_native_no_opju_stray_present)
    res_pnat_none = srv.render_plot(
        config={"mode": "line_scatter", "title": "NatNone", "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]},
        job_id="r7-plot-native-no-opju",
        skip_origin=True,
        auto_heal=0,
        include_preview=False,
    )
    assert _json.loads(res_pnat_none.content[0].text)["opju_rel"] is None

    def _fake_plot_native_exact_opju(cli_args, **kw):
        cfg_p = Path(cli_args[1])
        real_opju = cfg_p.parent / "NatExact.opju"
        real_opju.write_bytes(b"REAL_NATIVE_OPJU")
        return {"status": "success", "execution_mode": "origin_native", "opju": str(real_opju)}

    monkeypatch.setattr(srv, "_run_cli", _fake_plot_native_exact_opju)
    res_pnat_ok = srv.render_plot(
        config={"mode": "line_scatter", "title": "NatOk", "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]},
        job_id="r7-plot-native-ok",
        skip_origin=True,
        auto_heal=0,
        include_preview=False,
    )
    pay_pnat_ok = _json.loads(res_pnat_ok.content[0].text)
    assert pay_pnat_ok["opju_rel"] == "_plots/r7-plot-native-ok/NatExact.opju"


def test_round8_mcp_kernel_pinned_staging_o_excl_manifests_and_receipt_verification(tmp_path: Path, monkeypatch):
    import hashlib
    import json as _json

    scripts_dir = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import origin_native_ops as ono

    srv = _import_server_module_for_offline_tests()
    in_root = tmp_path / "inputs"
    ws_root = tmp_path / "ws"
    in_root.mkdir()
    ws_root.mkdir()
    (in_root / "ref.opju").write_bytes(b"R8_REF_OPJU_BYTES")
    (in_root / "tgt.opju").write_bytes(b"R8_TGT_OPJU_BYTES")
    (in_root / "custom_theme.json").write_text('{"font_family": "Arial"}', encoding="utf-8")
    monkeypatch.setenv("ORIGINSCI_MCP_INPUT_ROOT", str(in_root))
    monkeypatch.setenv("ORIGINSCI_MCP_WORKSPACE_ROOT", str(ws_root))

    # 1. Blocker #1 + R11 Blocker #2: validate_plot_config runs 100% zero-disk via stdin (`validate -`) with inline sanitized theme!
    seen_val_call: dict[str, Any] = {}

    def _inspect_validate_cli(cli_args, **kw):
        seen_val_call["args"] = list(cli_args)
        seen_val_call["stdin_text"] = kw.get("stdin_text")
        return {"status": "success", "valid": True}

    monkeypatch.setattr(srv, "_run_cli", _inspect_validate_cli)
    res_val = srv.validate_plot_config(
        config={
            "mode": "line_scatter",
            "title": "ValClean",
            "theme_file": "custom_theme.json",
            "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}],
        }
    )
    assert res_val.is_error is False
    assert seen_val_call["args"] == ["validate", "-"]
    val_sent = _json.loads(seen_val_call["stdin_text"])
    assert val_sent["style_preset"]["font_family"] == "Arial"
    assert not (ws_root / "_plots").exists()

    # 2. Blocker #1 [critical]: export_compose/sync_layout/export_ppt pin staged copies in kernel (no rmtree -> preserves concurrent file in stage_dir!)
    stage_checks: dict[str, Any] = {}

    def _probe_stage_pin_and_concurrent(cli_args, **kw):
        staged_p = Path(cli_args[1])
        # Drop a concurrent file into stage_dir (MUST NOT be deleted on exit!)
        concur = staged_p.parent / "concurrent_in_stage.keep"
        concur.write_bytes(b"CONCURRENT_STAGE_FILE")
        stage_checks["concur"] = concur
        stage_checks["staged_p"] = staged_p
        if os.name == "nt":
            # Kernel handle blocks concurrent overwrite/unlink/rename of staged file while CLI is running!
            stage_checks["blocked_write"] = False
            try:
                staged_p.write_bytes(b"TAMPER")
            except PermissionError:
                stage_checks["blocked_write"] = True
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        out_bytes = b"OK_EXPORT_TIF_BYTES"
        out_p.write_bytes(out_bytes)
        return {
            "status": "success",
            "execution_mode": "origin_native",
            "output_sha256": hashlib.sha256(out_bytes).hexdigest(),
        }

    monkeypatch.setattr(srv, "_run_cli", _probe_stage_pin_and_concurrent)
    res_ec_pin = srv.export_compose(project_path="ref.opju", export_id="r8-ec-stage-pin", include_preview=False)
    assert res_ec_pin.is_error is False
    assert not stage_checks["staged_p"].exists()
    assert stage_checks["concur"].read_bytes() == b"CONCURRENT_STAGE_FILE"
    if os.name == "nt":
        assert stage_checks["blocked_write"] is True

    # 3. Blocker #1 [critical]: render_batch Phase-1 fails before mkdir (zero *_sanitized_*.json residue) & batch_manifest.json uses O_EXCL!
    res_b_p1 = srv.render_batch(
        configs=[
            {"mode": "line_scatter", "title": "A", "theme_file": "custom_theme.json", "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]},
            {"mode": "line_scatter", "title": "B", "writeback": {"enabled": True}},
        ],
        batch_id="r8-batch-phase1-fail",
        skip_origin=True,
        auto_heal=0,
    )
    assert res_b_p1.is_error is True
    assert not (ws_root / "_plots" / "r8-batch-phase1-fail").exists()

    def _race_create_batch_manifest(cli_args, **kw):
        cfg_p = Path(cli_args[1])
        bdir = cfg_p.parent.parent
        (bdir / "batch_manifest.json").write_text('{"other_owner": true}', encoding="utf-8")
        return {"status": "success", "execution_mode": "offline_preview", "items": [{"config": str(cfg_p), "status": "success"}]}

    monkeypatch.setattr(srv, "_run_cli", _race_create_batch_manifest)
    res_bm_race = srv.render_batch(
        configs=[{"mode": "line_scatter", "title": "A", "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]}],
        batch_id="r8-batch-manifest-race",
        skip_origin=True,
        auto_heal=0,
    )
    assert res_bm_race.is_error is True
    assert _json.loads(res_bm_race.content[0].text)["error_code"] == "ERR_TARGET_EXISTS_PROTECTED"
    assert (ws_root / "_plots" / "r8-batch-manifest-race" / "batch_manifest.json").read_text(encoding="utf-8") == '{"other_owner": true}'

    # 4. Blocker #2 [high]: sync_layout success path MUST fail if OPJU missing (even without output_sha256), TIFF removed, or TIFF hash tampered!
    opju_b = b"R8_SYNCED_OPJU_OK"
    opju_h = hashlib.sha256(opju_b).hexdigest()
    tif_b = b"R8_SYNCED_TIF_OK"
    tif_h = hashlib.sha256(tif_b).hexdigest()

    # 4a: Missing OPJU without output_sha256
    monkeypatch.setattr(
        srv,
        "_run_cli",
        lambda args, **kw: {"status": "success", "execution_mode": "origin_native", "opju_committed": True},
    )
    r_miss_opju = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_id="r8-ok-miss-opju",
        export_tif=False,
    )
    assert r_miss_opju.is_error is True
    p_mo = _json.loads(r_miss_opju.content[0].text)
    assert p_mo["error_code"] == "ERR_SYNC_LAYOUT_MISSING_OUTPUT" and p_mo["opju_committed"] is False

    # 4b: Success receipt claims tif_committed=True, but TIFF was removed from disk
    def _ok_then_tif_missing(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        out_p.write_bytes(opju_b)
        return {
            "status": "success",
            "execution_mode": "origin_native",
            "opju_committed": True,
            "output_sha256": opju_h,
            "tif_committed": True,
            "export_sha256": tif_h,
        }

    monkeypatch.setattr(srv, "_run_cli", _ok_then_tif_missing)
    r_miss_tif = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_id="r8-ok-miss-tif",
        export_tif=True,
    )
    assert r_miss_tif.is_error is True
    p_mt = _json.loads(r_miss_tif.content[0].text)
    assert p_mt["error_code"] == "ERR_SYNC_LAYOUT_MISSING_EXPORT" and p_mt["tif_committed"] is False

    # 4c: Success receipt claims tif_committed=True, but TIFF bytes were replaced (hash mismatch)
    def _ok_then_tif_tampered(cli_args, **kw):
        out_p = Path(cli_args[cli_args.index("-o") + 1])
        tif_p = Path(cli_args[cli_args.index("--export-tif") + 1])
        out_p.write_bytes(opju_b)
        tif_p.write_bytes(b"TAMPERED_TIF_BYTES")
        return {
            "status": "success",
            "execution_mode": "origin_native",
            "opju_committed": True,
            "output_sha256": opju_h,
            "tif_committed": True,
            "export_sha256": tif_h,
        }

    monkeypatch.setattr(srv, "_run_cli", _ok_then_tif_tampered)
    r_bad_tif = srv.sync_layout(
        reference_project_path="ref.opju",
        target_project_path="tgt.opju",
        export_id="r8-ok-bad-tif",
        export_tif=True,
    )
    assert r_bad_tif.is_error is True
    p_bt = _json.loads(r_bad_tif.content[0].text)
    assert p_bt["error_code"] == "ERR_SYNC_LAYOUT_EXPORT_HASH_MISMATCH" and p_bt["tif_committed"] is False

    # 5. Blocker #2 (native pre-commit SHA): _atomic_copy_verified_derived_file returns pre-commit source SHA
    src_f = tmp_path / "src_atom.bin"
    dst_f = tmp_path / "dst_atom.bin"
    src_bytes = b"EXACT_PRECOMMIT_STREAM_BYTES"
    src_f.write_bytes(src_bytes)
    dst_ret, pre_sha = ono._atomic_copy_verified_derived_file(src_f, dst_f, label="test_atom", overwrite=False, return_sha256=True)
    assert dst_ret == dst_f and pre_sha == hashlib.sha256(src_bytes).hexdigest()

    # 6. Blocker #3 [medium]: sync_compose_layout pre-copy PermissionError returns structured error (NO UnboundLocalError!)
    ref_n = tmp_path / "ref_perm.opju"
    tgt_n = tmp_path / "tgt_perm.opju"
    ref_n.write_bytes(b"REF")
    tgt_n.write_bytes(b"TGT")
    monkeypatch.setattr(ono, "_copy_verified_source_to_work", lambda *a, **kw: (_ for _ in ()).throw(PermissionError("sharing violation")))
    r_perm = ono.sync_compose_layout(ref_n, tgt_n, output_opju=tmp_path / "out_perm.opju")
    assert r_perm["status"] == "error"
    assert r_perm["opju_committed"] is False
    assert r_perm["tif_committed"] is False
    assert "sharing violation" in r_perm["detail"]


def test_round9_mcp_pinned_configs_root_verified_parent_zero_unlink_and_strict_native_receipts(tmp_path: Path, monkeypatch):
    import hashlib
    import json as _json

    srv = _import_server_module_for_offline_tests()
    in_root = tmp_path / "inputs"
    ws_root = tmp_path / "ws"
    out_outside = tmp_path / "outside"
    in_root.mkdir()
    ws_root.mkdir()
    out_outside.mkdir()
    (in_root / "ref.opju").write_bytes(b"R9_REF_OPJU")
    (in_root / "tgt.opju").write_bytes(b"R9_TGT_OPJU")
    (in_root / "custom_theme.json").write_text('{"font_family": "Arial"}', encoding="utf-8")
    monkeypatch.setenv("ORIGINSCI_MCP_INPUT_ROOT", str(in_root))
    monkeypatch.setenv("ORIGINSCI_MCP_WORKSPACE_ROOT", str(ws_root))

    # 1. Blocker #3 [high] + R10 Blocker #7 [medium]: Static guard ensuring ZERO Path.unlink() or shutil.rmtree()
    # anywhere in server.py, and any POSIX os.unlink() is strictly dir_fd + owner-dir + inode verified (never Windows).
    srv_src = SERVER_PY.read_text(encoding="utf-8")
    assert ".unlink(" not in srv_src.replace("os.unlink(", "")
    assert "shutil.rmtree(" not in srv_src
    for ln in srv_src.splitlines():
        if "os.unlink(" in ln:
            assert "dir_fd=" in ln, f"Unpinned os.unlink found in server.py: {ln}"

    # 2. Blocker #2 [critical]: _create_pinned_exclusive_text & _write_file_exclusive_only reject targets outside allowed_root BEFORE writing bytes
    plots_root = ws_root / "_plots"
    plots_root.mkdir(parents=True, exist_ok=True)
    with pytest.raises(srv.McpToolError) as exc_p1:
        srv._create_pinned_exclusive_text(out_outside / "escape1.json", '{"bad": true}', allowed_root=plots_root)
    assert exc_p1.value.code == "ERR_PATH_OUTSIDE_ROOT"
    assert not (out_outside / "escape1.json").exists()

    with pytest.raises(srv.McpToolError) as exc_p2:
        srv._write_file_exclusive_only(out_outside / "escape2.json", '{"bad": true}', allowed_root=plots_root)
    assert exc_p2.value.code == "ERR_PATH_OUTSIDE_ROOT"
    assert not (out_outside / "escape2.json").exists()

    if os.name == "nt":
        pin_sub = plots_root / "pin_parent_test"
        pin_sub.mkdir()
        with srv._pin_verified_parent_dir(pin_sub, plots_root, "pin_test"):
            with pytest.raises(PermissionError):
                pin_sub.rename(plots_root / "pin_parent_renamed")
        pin_sub.rmdir()

    # 3. Blocker #1 [critical]: render_plot AND render_batch keep task_config.json & *_sanitized_*.json kernel-pinned across _run_cli, then release handles!
    plot_pin_obs: dict[str, Any] = {}

    def _probe_plot_pins(cli_args, **kw):
        cfg_p = Path(cli_args[1])
        san_files = [p for p in cfg_p.parent.iterdir() if "_sanitized_" in p.name]
        assert len(san_files) == 1
        san_p = san_files[0]
        plot_pin_obs["cfg_p"] = cfg_p
        plot_pin_obs["san_p"] = san_p
        # Readable by CLI child
        assert _json.loads(cfg_p.read_text(encoding="utf-8"))["mode"] == "line_scatter"
        assert _json.loads(san_p.read_text(encoding="utf-8"))["font_family"] == "Arial"
        if os.name == "nt":
            for target_p in (cfg_p, san_p):
                with pytest.raises(PermissionError):
                    target_p.write_text("TAMPER", encoding="utf-8")
                with pytest.raises(PermissionError):
                    target_p.unlink()
                with pytest.raises(PermissionError):
                    target_p.rename(target_p.with_suffix(".swapped"))
        return {"status": "success", "execution_mode": "offline_preview", "opju": None}

    monkeypatch.setattr(srv, "_run_cli", _probe_plot_pins)
    res_rp = srv.render_plot(
        config={
            "mode": "line_scatter",
            "title": "PinPlot",
            "theme_file": "custom_theme.json",
            "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}],
        },
        job_id="r9-pin-plot",
        skip_origin=True,
        auto_heal=0,
        include_preview=False,
    )
    assert res_rp.is_error is False
    # Handles MUST be released cleanly after render_plot returns (no leaked Windows file handles!)
    if os.name == "nt":
        for released_p in (plot_pin_obs["cfg_p"], plot_pin_obs["san_p"]):
            with open(released_p, "r+b"):
                pass

    batch_pin_obs: dict[str, Any] = {}

    def _probe_batch_pins(cli_args, **kw):
        cfg_list = [Path(a) for a in cli_args[1:] if str(a).endswith("task_config.json")]
        assert len(cfg_list) == 2
        san_files = [p for p in cfg_list[0].parent.iterdir() if "_sanitized_" in p.name]
        assert len(san_files) == 1
        all_pinned = cfg_list + san_files
        batch_pin_obs["files"] = all_pinned
        for p in all_pinned:
            assert p.read_text(encoding="utf-8").strip().startswith("{")
            if os.name == "nt":
                with pytest.raises(PermissionError):
                    p.write_text("TAMPER", encoding="utf-8")
                with pytest.raises(PermissionError):
                    p.unlink()
                with pytest.raises(PermissionError):
                    p.rename(p.with_suffix(".swapped"))
        return {
            "status": "success",
            "execution_mode": "offline_preview",
            "items": [{"config": str(c), "status": "success"} for c in cfg_list],
        }

    monkeypatch.setattr(srv, "_run_cli", _probe_batch_pins)
    res_rb = srv.render_batch(
        configs=[
            {"mode": "line_scatter", "title": "B1", "theme_file": "custom_theme.json", "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]},
            {"mode": "line_scatter", "title": "B2", "series": [{"name": "s", "x": [0, 1], "y": [1, 2]}]},
        ],
        batch_id="r9-pin-batch",
        skip_origin=True,
        auto_heal=0,
    )
    assert res_rb.is_error is False
    if os.name == "nt":
        for released_p in batch_pin_obs["files"]:
            with open(released_p, "r+b"):
                pass

    # 4. Blocker #4 [high]: Strict origin_native + mandatory streaming SHA-256 receipts in export_compose, sync_layout, and export_ppt
    ok_b = b"R9_NATIVE_OUTPUT_BYTES"
    ok_h = hashlib.sha256(ok_b).hexdigest()
    tif_b = b"R9_NATIVE_TIF_BYTES"
    tif_h = hashlib.sha256(tif_b).hexdigest()

    # 4a. export_compose rejects missing execution_mode, missing output_sha256, and mismatched output_sha256
    for idx_ec, (pay_ret, exp_err) in enumerate(
        (
            ({"status": "success", "output_sha256": ok_h}, "ERR_EXPORT_NOT_NATIVE"),
            ({"status": "success", "execution_mode": "origin_native"}, "ERR_EXPORT_MISSING_DIGEST"),
            ({"status": "success", "execution_mode": "origin_native", "output_sha256": "0" * 64}, "ERR_EXPORT_HASH_MISMATCH"),
        )
    ):
        def _ec_mock(cli_args, _r=pay_ret, **kw):
            Path(cli_args[cli_args.index("-o") + 1]).write_bytes(ok_b)
            return dict(_r)

        monkeypatch.setattr(srv, "_run_cli", _ec_mock)
        r_ec = srv.export_compose(project_path="ref.opju", export_id=f"r9-ec-strict-{idx_ec}", include_preview=False)
        assert r_ec.is_error is True
        assert _json.loads(r_ec.content[0].text)["error_code"] == exp_err

    # 4b. sync_layout rejects non-native, missing output_sha256, nested export.status=='success' with tif_committed=False, and missing export_sha256
    for idx_sl, (pay_ret, exp_err, use_tif) in enumerate(
        (
            ({"status": "success", "opju_committed": True, "output_sha256": ok_h}, "ERR_SYNC_LAYOUT_NOT_NATIVE", False),
            ({"status": "success", "execution_mode": "origin_native", "opju_committed": True}, "ERR_SYNC_LAYOUT_MISSING_DIGEST", False),
            (
                {
                    "status": "success",
                    "execution_mode": "origin_native",
                    "opju_committed": True,
                    "output_sha256": ok_h,
                    "tif_committed": False,
                    "export": {"status": "success", "output_sha256": tif_h},
                },
                "ERR_SYNC_LAYOUT_EXPORT_UNVERIFIED",
                True,
            ),
            (
                {
                    "status": "success",
                    "execution_mode": "origin_native",
                    "opju_committed": True,
                    "output_sha256": ok_h,
                    "tif_committed": True,
                },
                "ERR_SYNC_LAYOUT_EXPORT_MISSING_DIGEST",
                True,
            ),
            (
                {
                    "status": "error",
                    "error_code": "ERR_POST",
                    "opju_committed": True,
                    "output_sha256": ok_h,
                },
                "ERR_SYNC_LAYOUT_NOT_NATIVE",
                False,
            ),
            (
                {
                    "status": "error",
                    "execution_mode": "origin_native",
                    "error_code": "ERR_POST",
                    "opju_committed": True,
                },
                "ERR_SYNC_LAYOUT_MISSING_DIGEST",
                False,
            ),
        )
    ):
        def _sl_mock(cli_args, _r=pay_ret, _t=use_tif, **kw):
            Path(cli_args[cli_args.index("-o") + 1]).write_bytes(ok_b)
            if _t:
                Path(cli_args[cli_args.index("--export-tif") + 1]).write_bytes(tif_b)
            return dict(_r)

        monkeypatch.setattr(srv, "_run_cli", _sl_mock)
        r_sl = srv.sync_layout(
            reference_project_path="ref.opju",
            target_project_path="tgt.opju",
            export_tif=use_tif,
            export_id=f"r9-sl-strict-{idx_sl}",
        )
        assert r_sl.is_error is True
        p_sl = _json.loads(r_sl.content[0].text)
        assert p_sl["error_code"] == exp_err
        if exp_err == "ERR_SYNC_LAYOUT_EXPORT_UNVERIFIED":
            assert p_sl["tif_committed"] is False
            assert "export_tif_rel" not in p_sl

    # 4c. export_ppt rejects non-native, missing pptx_sha256, and mismatched pptx_sha256, and succeeds with valid receipt
    for idx_pp, (pay_ret, exp_err) in enumerate(
        (
            ({"status": "success", "pptx_sha256": ok_h}, "ERR_EXPORT_NOT_NATIVE"),
            ({"status": "success", "execution_mode": "origin_native"}, "ERR_EXPORT_MISSING_DIGEST"),
            ({"status": "success", "execution_mode": "origin_native", "pptx_sha256": "0" * 64}, "ERR_EXPORT_HASH_MISMATCH"),
        )
    ):
        def _pp_mock(cli_args, _r=pay_ret, **kw):
            Path(cli_args[cli_args.index("-o") + 1]).write_bytes(ok_b)
            return dict(_r)

        monkeypatch.setattr(srv, "_run_cli", _pp_mock)
        r_pp = srv.export_ppt(project_path="ref.opju", export_id=f"r9-ppt-strict-{idx_pp}")
        assert r_pp.is_error is True
        assert _json.loads(r_pp.content[0].text)["error_code"] == exp_err

    def _pp_ok(cli_args, **kw):
        Path(cli_args[cli_args.index("-o") + 1]).write_bytes(ok_b)
        return {"status": "success", "execution_mode": "origin_native", "pptx_sha256": ok_h}

    monkeypatch.setattr(srv, "_run_cli", _pp_ok)
    r_pp_ok = srv.export_ppt(project_path="ref.opju", export_id="r9-ppt-ok")
    assert r_pp_ok.is_error is False
    assert _json.loads(r_pp_ok.content[0].text)["pptx_rel"] == "_exports/r9-ppt-ok/ref.pptx"


def test_round10_mcp_stepdown_tamper_detection_parent_change_and_posix_cleanup(tmp_path: Path, monkeypatch):
    srv = _import_server_module_for_offline_tests()
    ws_root = tmp_path / "ws"
    plots_root = ws_root / "_plots"
    plots_root.mkdir(parents=True, exist_ok=True)

    # 1. Blocker #1 [critical] + Low Suggestion #1: Concurrent modification during Windows h_m1 step-down window
    # MUST be caught by post-h_pin ReadFile SHA-256 verification, delete the file by handle, and raise ERR_STAGED_FILE_TAMPERED!
    if os.name == "nt":
        sub_step = plots_root / "step_race"
        sub_step.mkdir()
        target_f = sub_step / "task_config.json"
        k32_real = srv._get_win32_k32()

        class _K32TamperProxy:
            def __init__(self, real_k32):
                self._real = real_k32
                self._reopen_calls = 0

            def __getattr__(self, name):
                return getattr(self._real, name)

            def ReOpenFile(self, h_in, access, share, flags):
                self._reopen_calls += 1
                # Call #2 is ReOpenFile(h_m1, GENERIC_READ, FILE_SHARE_READ, 0) — right after CloseHandle(h_w)!
                if self._reopen_calls == 2:
                    # Adversarial concurrent writer modifies the file while h_m1 holds FILE_SHARE_WRITE!
                    with open(target_f, "r+b") as fh_adv:
                        fh_adv.seek(0)
                        fh_adv.write(b'{"tampered": true}')
                        fh_adv.truncate()
                return self._real.ReOpenFile(h_in, access, share, flags)

        proxy_k32 = _K32TamperProxy(k32_real)
        monkeypatch.setattr(srv, "_get_win32_k32", lambda: proxy_k32)
        with pytest.raises(srv.McpToolError) as exc_tamp:
            srv._create_pinned_exclusive_text(target_f, '{"safe": true}', allowed_root=plots_root)
        assert exc_tamp.value.code == "ERR_STAGED_FILE_TAMPERED"
        assert not target_f.exists()
        monkeypatch.setattr(srv, "_get_win32_k32", lambda: k32_real)

        # Low Suggestion #1: Parent chain pinning blocks concurrent rename of BOTH intermediate & leaf directories!
        mid_dir = plots_root / "mid_chain"
        leaf_dir = mid_dir / "leaf_chain"
        leaf_dir.mkdir(parents=True)
        with srv._pin_verified_parent_dir(leaf_dir, plots_root, "chain_test"):
            with pytest.raises(PermissionError):
                leaf_dir.rename(mid_dir / "leaf_swapped")
            with pytest.raises(PermissionError):
                mid_dir.rename(plots_root / "mid_swapped")
        leaf_dir.rmdir()
        mid_dir.rmdir()
        sub_step.rmdir()

    # 2. Blocker #7 [medium]: POSIX _OwnedPinnedFile.delete_and_close() performs deterministic owner-dir + inode-verified dir_fd unlink,
    # and refuses to unlink if directory is group/world-writable or inode changed!
    unlinked_calls: list[tuple[str, int]] = []
    closed_fds: list[int] = []

    class _FakeStat:
        def __init__(self, st_dev, st_ino, st_uid=1000, st_mode=0o040700):
            self.st_dev = st_dev
            self.st_ino = st_ino
            self.st_uid = st_uid
            self.st_mode = st_mode

    monkeypatch.setattr(srv.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(srv.os, "close", lambda fd: closed_fds.append(fd))
    monkeypatch.setattr(srv.os, "unlink", lambda nm, dir_fd=None: unlinked_calls.append((nm, dir_fd)))

    # 2a. Matching owner-only 0o700 dir + matching (dev, ino) -> unlinks deterministically via dir_fd and closes both fds!
    monkeypatch.setattr(
        srv.os,
        "fstat",
        lambda fd: _FakeStat(1, 555, st_uid=1000, st_mode=0o100400) if fd == 11 else _FakeStat(1, 10, st_uid=1000, st_mode=0o040700),
    )
    monkeypatch.setattr(srv.os, "stat", lambda nm, dir_fd=None, follow_symlinks=True: _FakeStat(1, 555))
    pf_ok = srv._OwnedPinnedFile(Path("/tmp/v/task_config.json"), posix_fd=11, posix_dir_fd=12, posix_dev_ino=(1, 555))
    pf_ok.delete_and_close()
    assert unlinked_calls == [("task_config.json", 12)]
    assert set(closed_fds) == {11, 12}

    # 2b. Group/world-writable directory (0o777) -> refuses to unlink, still closes both fds!
    unlinked_calls.clear()
    closed_fds.clear()
    monkeypatch.setattr(
        srv.os,
        "fstat",
        lambda fd: _FakeStat(1, 555, st_uid=1000, st_mode=0o100400) if fd == 21 else _FakeStat(1, 10, st_uid=1000, st_mode=0o040777),
    )
    pf_bad_dir = srv._OwnedPinnedFile(Path("/tmp/v/task_config.json"), posix_fd=21, posix_dir_fd=22, posix_dev_ino=(1, 555))
    pf_bad_dir.delete_and_close()
    assert unlinked_calls == []
    assert set(closed_fds) == {21, 22}

    # 2c. Swapped inode on directory entry -> refuses to unlink, still closes both fds!
    unlinked_calls.clear()
    closed_fds.clear()
    monkeypatch.setattr(
        srv.os,
        "fstat",
        lambda fd: _FakeStat(1, 555, st_uid=1000, st_mode=0o100400) if fd == 31 else _FakeStat(1, 10, st_uid=1000, st_mode=0o040700),
    )
    monkeypatch.setattr(srv.os, "stat", lambda nm, dir_fd=None, follow_symlinks=True: _FakeStat(1, 999))
    pf_bad_ino = srv._OwnedPinnedFile(Path("/tmp/v/task_config.json"), posix_fd=31, posix_dir_fd=32, posix_dev_ino=(1, 555))
    pf_bad_ino.delete_and_close()
    assert unlinked_calls == []
    assert set(closed_fds) == {31, 32}


def test_round11_mcp_data_file_recursion_stdin_validate_sha_cli_and_no_export_retry(tmp_path: Path, monkeypatch):
    import io
    import json as _json

    scripts_dir = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import run_pipeline as rp

    srv = _import_server_module_for_offline_tests()
    in_root = tmp_path / "inputs"
    ws_root = tmp_path / "ws"
    outside = tmp_path / "outside"
    (in_root / "sub").mkdir(parents=True)
    ws_root.mkdir()
    outside.mkdir()
    secret_csv = outside / "secret.csv"
    secret_csv.write_text("x,y\n0,1\n1,2\n", encoding="utf-8")
    good_csv = in_root / "sub" / "ok.csv"
    good_csv.write_text("x,y\n0,1\n1,2\n", encoding="utf-8")

    # Malicious JSONs inside authorized input_root attempting secondary-load escape or forbidden key injection
    (in_root / "evil_abs.json").write_text(
        _json.dumps({"panels": [{"layers": [{"input_file": str(secret_csv)}]}]}),
        encoding="utf-8",
    )
    (in_root / "evil_rel.json").write_text(
        _json.dumps({"series": [{"name": "S", "file": "../outside/secret.csv"}]}),
        encoding="utf-8",
    )
    (in_root / "evil_forb.json").write_text(
        _json.dumps({"series": [{"name": "S", "x": [0, 1], "y": [1, 2]}], "writeback": {"enabled": True}}),
        encoding="utf-8",
    )
    (in_root / "good_data.json").write_text(
        _json.dumps({"series": [{"name": "S", "file": "sub/ok.csv"}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIGINSCI_MCP_INPUT_ROOT", str(in_root))
    monkeypatch.setenv("ORIGINSCI_MCP_WORKSPACE_ROOT", str(ws_root))

    # 1. Blocker #1 [critical]: render_batch, render_plot, AND validate_plot_config ALL reject outside-root / forbidden nested refs inside data_file JSON!
    for bad_name, exp_code in (
        ("evil_abs.json", "ERR_PATH_OUTSIDE_ROOT"),
        ("evil_rel.json", "ERR_PATH_OUTSIDE_ROOT"),
        ("evil_forb.json", "ERR_FORBIDDEN_CONFIG_KEY"),
    ):
        cfg_bad = {"mode": "chart_grammar", "title": "Esc", "data_file": bad_name}
        r_rb = srv.render_batch(configs=[cfg_bad], batch_id=f"r11-rb-{bad_name[:-5]}", skip_origin=True, auto_heal=0)
        assert r_rb.is_error is True and _json.loads(r_rb.content[0].text)["error_code"] == exp_code
        assert not (ws_root / "_plots" / f"r11-rb-{bad_name[:-5]}").exists()

        r_rp = srv.render_plot(config=cfg_bad, job_id=f"r11-rp-{bad_name[:-5]}", skip_origin=True, auto_heal=0, include_preview=False)
        assert r_rp.is_error is True and _json.loads(r_rp.content[0].text)["error_code"] == exp_code
        assert not (ws_root / "_plots" / f"r11-rp-{bad_name[:-5]}").exists()

        r_val = srv.validate_plot_config(config=cfg_bad)
        assert r_val.is_error is True and _json.loads(r_val.content[0].text)["error_code"] == exp_code

    # Authorized nested data_file JSON succeeds cleanly in render_plot & render_batch (passing expected SHA-256!)
    seen_rp_args: dict[str, Any] = {}

    def _capture_rp(cli_args, **kw):
        seen_rp_args["args"] = list(cli_args)
        cfg_p = Path(cli_args[1])
        cfg_obj = _json.loads(cfg_p.read_text(encoding="utf-8"))
        seen_rp_args["cfg"] = cfg_obj
        return {"status": "success", "execution_mode": "offline_preview", "opju": None}

    monkeypatch.setattr(srv, "_run_cli", _capture_rp)
    r_rp_ok = srv.render_plot(
        config={"mode": "line_scatter", "title": "GoodDF", "data_file": "good_data.json"},
        job_id="r11-rp-gooddf",
        skip_origin=True,
        auto_heal=0,
        include_preview=False,
    )
    assert r_rp_ok.is_error is False
    assert "--expected-config-sha256" in seen_rp_args["args"]
    staged_df_p = Path(seen_rp_args["cfg"]["data_file"])
    assert "_sanitized_" in staged_df_p.name
    assert str(staged_df_p.resolve()) in seen_rp_args["cfg"]["_mcp_staged_sha256s"]
    assert _json.loads(staged_df_p.read_text(encoding="utf-8"))["series"][0]["file"] == str(good_csv.resolve())

    # CLI defense-in-depth: _resolve_config_data_path rejects outside-root path under ORIGINSCI_MCP_ALLOWED_ROOTS
    monkeypatch.setenv("ORIGINSCI_MCP_CALL", "1")
    monkeypatch.setenv("ORIGINSCI_MCP_ALLOWED_ROOTS", str(in_root.resolve()))
    with pytest.raises(PermissionError, match="ERR_PATH_OUTSIDE_ROOT"):
        rp._resolve_config_data_path(str(secret_csv), in_root)
    monkeypatch.delenv("ORIGINSCI_MCP_CALL", raising=False)
    monkeypatch.delenv("ORIGINSCI_MCP_ALLOWED_ROOTS", raising=False)

    # 2. Blocker #2 [high]: CLI rejects tampered task_config.json via --expected-config-sha256 & --expected-config-sha256s;
    # stdin `validate -` works with zero disk file; POSIX _verify_open_fd_under_roots enforces containment!
    cfg_tamper = tmp_path / "tamper_cfg.json"
    cfg_tamper.write_text(
        _json.dumps({"mode": "line_scatter", "title": "T", "output_dir": str(tmp_path / "o"), "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="ERR_CONFIG_TAMPERED"):
        rp.cmd_run_config(cfg_tamper, skip_origin=True, expected_config_sha256="0" * 64)
    res_b_tamp = rp.cmd_run_batch([str(cfg_tamper)], skip_origin=True, expected_sha256_map={str(cfg_tamper): "0" * 64})
    assert res_b_tamp["status"] == "error"
    assert res_b_tamp["items"][0].get("error_code") == "ERR_CONFIG_TAMPERED"

    monkeypatch.setattr(
        rp.sys,
        "stdin",
        io.StringIO(
            _json.dumps(
                {
                    "mode": "chart_grammar",
                    "title": "StdinVal",
                    "output_dir": str(tmp_path / "o_st"),
                    "panels": [
                        {
                            "panel_id": "p1",
                            "layers": [{"mark": "line_scatter", "series": [{"name": "s", "x": [0.0, 1.0], "y": [0.0, 1.0]}]}],
                        }
                    ],
                }
            )
        ),
    )
    res_stdin_v = rp.cmd_validate_config("-")
    assert res_stdin_v["status"] == "valid", res_stdin_v

    # POSIX _verify_posix_open_fd_under_roots enforcement (without mutating global os.name; direct os.readlink handles unlinked deleted fds)
    monkeypatch.setattr(srv.os, "readlink", lambda p: str(outside / "secret.csv"), raising=False)
    with pytest.raises(srv.McpToolError) as exc_pos_out:
        srv._verify_posix_open_fd_under_roots(99, (in_root.resolve(),), "posix_out")
    assert exc_pos_out.value.code == "ERR_PATH_OUTSIDE_ROOT"

    monkeypatch.setattr(srv.os, "readlink", lambda p: f"{in_root / 'sub' / 'ok.csv'} (deleted)", raising=False)
    with pytest.raises(srv.McpToolError) as exc_pos_del:
        srv._verify_posix_open_fd_under_roots(99, (in_root.resolve(),), "posix_del")
    assert exc_pos_del.value.code == "ERR_PATH_OUTSIDE_ROOT"

    monkeypatch.setattr(srv.os, "readlink", lambda p: str(good_csv.resolve()), raising=False)
    srv._verify_posix_open_fd_under_roots(99, (in_root.resolve(),), "posix_ok")

    # End-to-end real stdin `validate -` with external .json style_preset + paper_style(base_theme=.json) + data_file=.json (zero temp files on disk!)
    (in_root / "custom_base.json").write_text(_json.dumps({"preset_id": "custom_base", "font_family": "Arial"}), encoding="utf-8")
    (in_root / "custom_paper.json").write_text(
        _json.dumps({"paper_id": "p_r11", "base_theme": "custom_base.json", "journal_spec": "nature_single"}),
        encoding="utf-8",
    )
    (in_root / "inline_data.json").write_text(
        _json.dumps({"panels": [{"panel_id": "p1", "layers": [{"mark": "line_scatter", "series": [{"name": "s", "x": [0, 1], "y": [1, 2]}]}]}], "ignored_extra": "nope"}),
        encoding="utf-8",
    )
    monkeypatch.undo()
    monkeypatch.setenv("ORIGINSCI_MCP_WORKSPACE_ROOT", str(ws_root))
    monkeypatch.setenv("ORIGINSCI_MCP_INPUT_ROOT", str(in_root))
    r_val_e2e = srv.validate_plot_config(
        config={"mode": "chart_grammar", "title": "E2EStdin", "paper_style": "custom_paper.json", "data_file": "inline_data.json"}
    )
    assert r_val_e2e.is_error is False, r_val_e2e.content[0].text
    assert not ((ws_root / "_plots").exists() and [p for p in (ws_root / "_plots").iterdir() if p.name.startswith("_val_")])
    # Caller-supplied `_mcp_staged_sha256s` is forbidden!
    r_forb_sha = srv.validate_plot_config(
        config={"mode": "line_scatter", "title": "BadSha", "_mcp_staged_sha256s": {"x": "y"}, "series": [{"name": "s", "x": [0, 1], "y": [0, 1]}]}
    )
    assert r_forb_sha.is_error is True and _json.loads(r_forb_sha.content[0].text)["error_code"] == "ERR_FORBIDDEN_CONFIG_KEY"

    # 3. Low Suggestion #2: writable commands MUST NOT be auto-retried on persistent worker fault
    assert srv._PERSISTENT_RETRY_READONLY_CMDS == frozenset({"inspect-project", "audit-opju"})
    rp_src = (REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts" / "run_pipeline.py").read_text(encoding="utf-8")
    idx_rt = rp_src.index("_retryable_cmds = {")
    rt_blk = rp_src[idx_rt : idx_rt + 220]
    assert '"export-compose"' not in rt_blk
    assert '"export-ppt"' not in rt_blk
    assert '"extract-style"' not in rt_blk
    assert '"run"' not in rt_blk


def test_round12_verified_cache_panel_mode_preset_file_recursive_data_file_and_propose_guard(tmp_path: Path, monkeypatch):
    """Regression suite for Round-12 blockers #1/#2, Low #2, and stock `propose -o` overwrite guard."""
    import hashlib
    import json as _json

    scripts_dir = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import chart_grammar as cg
    import domain_workflows as dw
    import run_pipeline as rp

    srv = _import_server_module_for_offline_tests()
    in_root = tmp_path / "inputs"
    ws_root = tmp_path / "ws"
    in_root.mkdir()
    ws_root.mkdir()

    # 1. Blocker #2 [high]: Recursive `A.json -> data_file: B.json -> panels` works identically across validate, render_plot, AND render_batch!
    (in_root / "b.json").write_text(
        _json.dumps(
            {
                "panels": [
                    {
                        "panel_id": "p1",
                        "layers": [{"mark": "line_scatter", "series": [{"name": "CurveB", "x": [0.0, 1.0, 2.0], "y": [1.0, 2.0, 3.0]}]}],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (in_root / "a.json").write_text(_json.dumps({"data_file": "b.json"}), encoding="utf-8")
    monkeypatch.setenv("ORIGINSCI_MCP_INPUT_ROOT", str(in_root))
    monkeypatch.setenv("ORIGINSCI_MCP_WORKSPACE_ROOT", str(ws_root))
    monkeypatch.setenv("ORIGINSCI_MCP_PERSISTENT_WORKER", "0")

    cfg_rec = {"mode": "chart_grammar", "title": "RecDF", "data_file": "a.json"}
    r_v = srv.validate_plot_config(config=cfg_rec)
    assert r_v.is_error is False, r_v.content[0].text
    r_rp = srv.render_plot(config=cfg_rec, job_id="r12-rec-rp", skip_origin=True, auto_heal=0, include_preview=False)
    assert r_rp.is_error is False, r_rp.content[0].text
    r_rb = srv.render_batch(configs=[cfg_rec], batch_id="r12-rec-rb", skip_origin=True, auto_heal=0)
    assert r_rb.is_error is False, r_rb.content[0].text
    rb_payload = _json.loads(r_rb.content[0].text)
    assert rb_payload.get("succeeded") == 1

    # 2. Blocker #1 [high]: Single-open verified cache flows through `panel_mode` AND `preset_file` (top-level + composite) with ZERO second disk open!
    pm_b = tmp_path / "pm_b.json"
    pm_a = tmp_path / "pm_a.json"
    pm_b_txt = _json.dumps({"series": [{"name": "PMCurve", "x": [0.0, 1.0, 2.0], "y": [2.0, 4.0, 6.0]}]})
    pm_b.write_text(pm_b_txt, encoding="utf-8")
    pm_a_txt = _json.dumps({"data_file": str(pm_b.resolve())})
    pm_a.write_text(pm_a_txt, encoding="utf-8")
    sha_pmb = hashlib.sha256(pm_b_txt.encode("utf-8")).hexdigest()
    sha_pma = hashlib.sha256(pm_a_txt.encode("utf-8")).hexdigest()

    preset_p = tmp_path / "custom_xps_preset.json"
    preset_txt = _json.dumps(
        {"regions": {"C 1s": {"components": [{"name": "C-C", "center": 284.8, "fwhm": 1.2}]}}}
    )
    preset_p.write_text(preset_txt, encoding="utf-8")
    sha_preset = hashlib.sha256(preset_txt.encode("utf-8")).hexdigest()

    cfg_pm_p = tmp_path / "cfg_pm.json"
    cfg_pm_txt = _json.dumps(
        {
            "mode": "chart_grammar",
            "title": "PanelModeCache",
            "output_dir": str(tmp_path / "o_pm"),
            "panels": [{"panel_id": "p1", "panel_mode": "xy_fit_and_band", "data_file": str(pm_a.resolve())}],
            "_mcp_staged_sha256s": {str(pm_a.resolve()): sha_pma, str(pm_b.resolve()): sha_pmb},
        }
    )
    cfg_pm_p.write_text(cfg_pm_txt, encoding="utf-8")
    cfg_loaded, _, _ = rp._load_preflight_config(cfg_pm_p, expected_sha256=hashlib.sha256(cfg_pm_txt.encode("utf-8")).hexdigest())
    # Delete BOTH secondary files from disk AFTER single-open preflight verification — downstream MUST still succeed purely from memory!
    pm_a.unlink()
    pm_b.unlink()
    pre_pm, lt_pm, _, _ = rp._preload_grammar_config_data(cfg_loaded, [])
    fig_pm = cg.compile_config_to_figure_spec(pre_pm, loaded_tables=lt_pm)
    assert len(fig_pm.panels) == 1
    assert fig_pm.panels[0].layers[0].series[0].name == "PMCurve"

    # Same single-open proof for `preset_file` in both top-level `deconvolve` and `composite_figure` panels
    dummy_csv = tmp_path / "xps.csv"
    dummy_csv.write_text("BE,Int\n284,10\n285,50\n", encoding="utf-8")
    cfg_dom_p = tmp_path / "cfg_dom.json"
    cfg_dom_txt = _json.dumps(
        {
            "mode": "deconvolve",
            "input_file": str(dummy_csv),
            "output_dir": str(tmp_path / "o_dom"),
            "preset_file": str(preset_p.resolve()),
            "_mcp_staged_sha256s": {str(preset_p.resolve()): sha_preset},
        }
    )
    cfg_dom_p.write_text(cfg_dom_txt, encoding="utf-8")
    dom_loaded, _, _ = rp._load_preflight_config(cfg_dom_p, expected_sha256=hashlib.sha256(cfg_dom_txt.encode("utf-8")).hexdigest())
    preset_p.unlink()
    pdata_mem, regs_mem = dw._load_explicit_preset_and_regions(dom_loaded)
    assert "C 1s" in regs_mem and isinstance(pdata_mem, dict)
    assert dw.validate_domain_mode_config(dom_loaded, "deconvolve")["checked_files"] >= 1

    # Also verify `validate_plot_config` via stdin with an authorized `.json` preset_file leaves ZERO `_val_*` files
    (in_root / "xps_in.csv").write_text("BE,Int\n284,10\n285,50\n", encoding="utf-8")
    (in_root / "xps_pre.json").write_text(preset_txt, encoding="utf-8")
    r_v_dom = srv.validate_plot_config(
        config={"mode": "deconvolve", "input_file": "xps_in.csv", "preset_file": "xps_pre.json"}
    )
    assert r_v_dom.is_error is False, r_v_dom.content[0].text
    assert not ((ws_root / "_plots").exists() and [p for p in (ws_root / "_plots").iterdir() if p.name.startswith("_val_")])

    # 3. Stock high observation: `propose -o` MUST refuse to overwrite the raw input data file!
    raw_csv = tmp_path / "raw_data.csv"
    orig_body = "x,y\n0,1\n1,2\n2,3\n"
    raw_csv.write_text(orig_body, encoding="utf-8")
    ns_ow = type("Args", (), {"target": str(raw_csv), "output": str(raw_csv), "journal_spec": None, "style_preset": None, "sheet": 0, "output_dir": None})()
    with pytest.raises(ValueError, match="ERR_OVERWRITE_INPUT"):
        rp.cmd_propose(ns_ow)
    assert raw_csv.read_text(encoding="utf-8") == orig_body


def test_round13_propose_hardlink_preset_strict_data_file_parity_and_posix_flock(tmp_path: Path, monkeypatch):
    """Focused regression tests for Round-13 blockers #1, #2, #3, #8, and Low #3."""
    import json as _json

    scripts_dir = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import chart_grammar as cg
    import domain_workflows as dw
    import run_pipeline as rp

    srv = _import_server_module_for_offline_tests()

    # 1. Blocker #1 [high] + Stock Obs #2: `propose -o` rejects NTFS hardlink to raw CSV AND existing `.opju` without truncating!
    raw_csv = tmp_path / "raw_hl.csv"
    raw_body = "x,y\n0,1\n1,2\n2,3\n"
    raw_csv.write_text(raw_body, encoding="utf-8")
    hl_json = tmp_path / "hardlink_out.json"
    os.link(raw_csv, hl_json)
    ns_hl = type("Args", (), {"target": str(raw_csv), "output": str(hl_json), "journal_spec": None, "style_preset": None, "sheet": 0, "output_dir": None})()
    with pytest.raises(ValueError, match="ERR_OVERWRITE_INPUT"):
        rp.cmd_propose(ns_hl)
    assert raw_csv.read_text(encoding="utf-8") == raw_body

    opju_prot = tmp_path / "existing.opju"
    opju_prot.write_bytes(b"PROTECTED_OPJU")
    ns_opju = type("Args", (), {"target": str(raw_csv), "output": str(opju_prot), "journal_spec": None, "style_preset": None, "sheet": 0, "output_dir": None})()
    with pytest.raises(ValueError, match="ERR_OVERWRITE_PROTECTED"):
        rp.cmd_propose(ns_opju)
    assert opju_prot.read_bytes() == b"PROTECTED_OPJU"

    # 2. Blocker #2 [high]: Non-dict JSON (`[1,2,3]`) and `.txt` external `preset_file` rejected by MCP; domain_workflows rejects unstaged MCP external preset_file even with empty staged_map!
    in_root = tmp_path / "inputs"
    ws_root = tmp_path / "ws"
    in_root.mkdir()
    ws_root.mkdir()
    (in_root / "xps.csv").write_text("BE,Int\n284,10\n285,50\n", encoding="utf-8")
    (in_root / "arr_preset.json").write_text("[1, 2, 3]", encoding="utf-8")
    (in_root / "txt_preset.txt").write_text('{"regions": {}}', encoding="utf-8")
    monkeypatch.setenv("ORIGINSCI_MCP_INPUT_ROOT", str(in_root))
    monkeypatch.setenv("ORIGINSCI_MCP_WORKSPACE_ROOT", str(ws_root))
    monkeypatch.setenv("ORIGINSCI_MCP_PERSISTENT_WORKER", "0")

    for bad_pre in ("arr_preset.json", "txt_preset.txt"):
        r_bad_pre = srv.render_plot(
            config={"mode": "deconvolve", "input_file": "xps.csv", "preset_file": bad_pre},
            job_id=f"r13-badpre-{bad_pre.split('.')[0]}",
            skip_origin=True,
            auto_heal=0,
            include_preview=False,
        )
        assert r_bad_pre.is_error is True
        assert _json.loads(r_bad_pre.content[0].text)["error_code"] == "ERR_INVALID_ARGUMENT"

    monkeypatch.setenv("ORIGINSCI_MCP_CALL", "1")
    with pytest.raises(ValueError, match="ERR_CONFIG_TAMPERED"):
        dw._load_explicit_preset_and_regions({"preset_file": str((in_root / "txt_preset.txt").resolve())})
    monkeypatch.delenv("ORIGINSCI_MCP_CALL", raising=False)

    # 3. Blocker #3 [high]: Validate/render parity for (a) top-level `data_file` supplying `panels` WITHOUT explicit `mode`, AND (b) regular `panels[i].data_file` supplying `layers`!
    (in_root / "layers_only.json").write_text(
        _json.dumps({"layers": [{"mark": "line_scatter", "series": [{"name": "P0", "x": [0.0, 1.0], "y": [1.0, 2.0]}]}]}),
        encoding="utf-8",
    )
    (in_root / "top_panels.json").write_text(
        _json.dumps({"panels": [{"panel_id": "p1", "data_file": "layers_only.json"}]}),
        encoding="utf-8",
    )
    cfg_no_mode = {"title": "NoModeDF", "data_file": "top_panels.json"}
    r_v_nm = srv.validate_plot_config(config=cfg_no_mode)
    assert r_v_nm.is_error is False, r_v_nm.content[0].text
    r_rp_nm = srv.render_plot(config=cfg_no_mode, job_id="r13-nomode-rp", skip_origin=True, auto_heal=0, include_preview=False)
    assert r_rp_nm.is_error is False, r_rp_nm.content[0].text
    r_rb_nm = srv.render_batch(configs=[cfg_no_mode], batch_id="r13-nomode-rb", skip_origin=True, auto_heal=0)
    assert r_rb_nm.is_error is False and _json.loads(r_rb_nm.content[0].text).get("succeeded") == 1

    # Low #3: Mechanical SSOT parity between server._DATA_FILE_HYDRATE_KEYS and chart_grammar._DATA_FILE_HYDRATE_KEYS
    assert srv._DATA_FILE_HYDRATE_KEYS == cg._DATA_FILE_HYDRATE_KEYS

    # 4. Round-14 Helium Blocker #2 + Low #1/#3 (before monkeypatching global os.stat for POSIX tests!):
    # (a) Subdirectory top-level `data_file` (`sub_df/top_sub.json`) resolves relative panel `data_file` against `sub_df/` (NOT root decoy!),
    #     and self-referential panel `data_file` raises cyclic error (NOT depth 6)!
    sub_df_dir = in_root / "sub_df"
    sub_df_dir.mkdir()
    (in_root / "panel_layers.json").write_text(
        _json.dumps({"layers": [{"mark": "line_scatter", "series": [{"name": "DECOY_ROOT", "x": [0, 1], "y": [0, 0]}]}]}),
        encoding="utf-8",
    )
    (sub_df_dir / "panel_layers.json").write_text(
        _json.dumps({"layers": [{"mark": "line_scatter", "series": [{"name": "SUB_REAL", "x": [0, 1], "y": [5, 6]}]}]}),
        encoding="utf-8",
    )
    (sub_df_dir / "top_sub.json").write_text(
        _json.dumps({"panels": [{"panel_id": "p1", "data_file": "panel_layers.json"}]}),
        encoding="utf-8",
    )
    cli_sub_cfg: dict[str, Any] = {"_config_dir": str(in_root), "data_file": "sub_df/top_sub.json"}
    cg.hydrate_cfg_from_data_file(cli_sub_cfg)
    assert cli_sub_cfg["panels"][0]["layers"][0]["series"][0]["name"] == "SUB_REAL"
    # Full chained CLI path (_load_preflight_config -> _preload_grammar_config_data -> compile_config_to_figure_spec)
    # MUST be strictly idempotent and NEVER fail or fall back to root decoy `in_root/panel_layers.json`!
    chain_cfg_p = in_root / "chain_sub_cfg.json"
    chain_cfg_p.write_text(
        _json.dumps({"title": "ChainSub", "output_dir": str(tmp_path / "o_chain_sub"), "data_file": "sub_df/top_sub.json"}),
        encoding="utf-8",
    )
    ch_cfg, ch_mode, _ = rp._load_preflight_config(chain_cfg_p)
    assert ch_mode == "chart_grammar"
    ch_pre, ch_lt, _, _ = rp._preload_grammar_config_data(ch_cfg, [])
    ch_fig = cg.compile_config_to_figure_spec(ch_pre, loaded_tables=ch_lt)
    assert ch_fig.panels[0].layers[0].series[0].name == "SUB_REAL"
    # Also verify no root decoy case (delete root decoy so any second-pass root lookup would raise FileNotFoundError!)
    (in_root / "panel_layers.json").unlink()
    ch_cfg2, _, _ = rp._load_preflight_config(chain_cfg_p)
    ch_pre2, ch_lt2, _, _ = rp._preload_grammar_config_data(ch_cfg2, [])
    ch_fig2 = cg.compile_config_to_figure_spec(ch_pre2, loaded_tables=ch_lt2)
    assert ch_fig2.panels[0].layers[0].series[0].name == "SUB_REAL"
    # Portable repro config must strip nested `_data_file_hydrated_key` (never leak host paths / break MCP)
    repro_sub = rp._build_portable_repro_config(ch_cfg2, tmp_path / "o_chain_repro")
    assert "_data_file_hydrated_key" not in repro_sub
    assert "_data_file_hydrated_key" not in repro_sub["panels"][0]

    cyc_df = in_root / "cyc_panel.json"
    cyc_df.write_text(_json.dumps({"panels": [{"panel_id": "p1", "data_file": "cyc_panel.json"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="cyclic JSON reference"):
        cg.hydrate_cfg_from_data_file({"_config_dir": str(in_root), "data_file": "cyc_panel.json"})

    # (b) Low #1: non-JSON `theme` rejects `.txt` (restricted to _ALLOWED_STYLE_SOURCE_EXTS)
    (in_root / "bad_theme.txt").write_text("not a theme", encoding="utf-8")
    r_bad_th = srv.validate_plot_config(
        config={"mode": "line_scatter", "title": "BadTheme", "theme": "bad_theme.txt", "series": [{"name": "s", "x": [0, 1], "y": [1, 2]}]}
    )
    assert r_bad_th.is_error is True and _json.loads(r_bad_th.content[0].text)["error_code"] == "ERR_INVALID_ARGUMENT"

    # (c) Low #3: `propose -o` rejects nonexistent non-.json output path too
    ns_nonjson = type("Args", (), {"target": str(raw_csv), "output": str(tmp_path / "new_notes.txt"), "journal_spec": None, "style_preset": None, "sheet": 0, "output_dir": None})()
    with pytest.raises(ValueError, match="ERR_OVERWRITE_PROTECTED"):
        rp.cmd_propose(ns_nonjson)

    # 5. Blocker #8 [medium]: POSIX cleanup enforces strict 0o700 (`& 0o077 == 0`, rejecting 0o750/0o755) AND `st_nlink == 1`!
    unlinked_p: list[tuple[str, int]] = []
    closed_p: list[int] = []

    class _FSt13:
        def __init__(self, st_dev, st_ino, st_uid=1000, st_mode=0o040700, st_nlink=1):
            self.st_dev = st_dev
            self.st_ino = st_ino
            self.st_uid = st_uid
            self.st_mode = st_mode
            self.st_nlink = st_nlink

    monkeypatch.setattr(srv.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(srv.os, "close", lambda fd: closed_p.append(fd))
    monkeypatch.setattr(srv.os, "unlink", lambda nm, dir_fd=None: unlinked_p.append((nm, dir_fd)))
    monkeypatch.setattr(srv.os, "stat", lambda nm, dir_fd=None, follow_symlinks=True: _FSt13(1, 777))

    # 0o750 (group-readable dir!) must be refused under strict 0o077 check
    monkeypatch.setattr(
        srv.os,
        "fstat",
        lambda fd: _FSt13(1, 777, st_mode=0o100400, st_nlink=1) if fd == 41 else _FSt13(1, 10, st_mode=0o040750),
    )
    srv._OwnedPinnedFile(Path("/tmp/v/a.json"), posix_fd=41, posix_dir_fd=42, posix_dev_ino=(1, 777)).delete_and_close()
    assert unlinked_p == [] and set(closed_p) == {41, 42}

    # st_nlink == 2 (unexpected hardlink) must be refused
    closed_p.clear()
    monkeypatch.setattr(
        srv.os,
        "fstat",
        lambda fd: _FSt13(1, 777, st_mode=0o100400, st_nlink=2) if fd == 51 else _FSt13(1, 10, st_mode=0o040700),
    )
    srv._OwnedPinnedFile(Path("/tmp/v/a.json"), posix_fd=51, posix_dir_fd=52, posix_dev_ino=(1, 777)).delete_and_close()
    assert unlinked_p == [] and set(closed_p) == {51, 52}



