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
        'payload.get("opju_committed")',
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
