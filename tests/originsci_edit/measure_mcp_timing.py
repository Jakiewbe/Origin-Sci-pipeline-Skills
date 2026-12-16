"""Measure MCP adapter timing for three identical edit tasks (startup, inspect, preview, plan, apply/reopen, undo).

Usage:
    ORIGINSCI_MCP_PYTHON=<mcp venv python> ORIGINSCI_PYTHON=<science python> \
    <science python> -B tests/originsci_edit/measure_mcp_timing.py \
        --input-root <dir with S1/双图工程 [S1].opju> --ws-root <work dir> --json-out timing.json
Prints raw per-run values and medians.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from mcp_stdio_client import StdioMcpClient, text_payload  # noqa: E402

SERVER_PY = REPO_ROOT / "integrations" / "originsci_mcp" / "server.py"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input-root", required=True)
    ap.add_argument("--ws-root", required=True)
    ap.add_argument("--project-rel", default="S1/双图工程 [S1].opju")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()
    mcp_py = os.environ.get("ORIGINSCI_MCP_PYTHON", "").strip()
    if not mcp_py:
        print("ORIGINSCI_MCP_PYTHON is required", file=sys.stderr)
        return 2
    cli_py = os.environ.get("ORIGINSCI_PYTHON", "").strip() or sys.executable
    env = dict(os.environ)
    env["ORIGINSCI_MCP_INPUT_ROOT"] = str(Path(args.input_root).resolve())
    env["ORIGINSCI_MCP_WORKSPACE_ROOT"] = str(Path(args.ws_root).resolve())
    env["ORIGINSCI_PYTHON"] = cli_py
    Path(args.ws_root).mkdir(parents=True, exist_ok=True)
    raw = []
    for i in range(args.runs):
        rec = {"run": i + 1}
        t0 = time.perf_counter()
        client = StdioMcpClient([mcp_py, "-B", str(SERVER_PY)], env=env, cwd=str(REPO_ROOT))
        try:
            client.initialize()
            rec["server_startup_s"] = round(time.perf_counter() - t0, 3)
            wid = f"timing{i + 1}"
            t = time.perf_counter()
            r = client.call_tool("inspect_project", {"project_path": args.project_rel, "workspace_id": wid}, timeout=300)
            rec["inspect_s"] = round(time.perf_counter() - t, 3)
            ins_p = text_payload(r)
            rec["inspect_status"] = ins_p.get("status")
            g2_ref = (ins_p.get("pages") or [{}])[-1].get("ref", "r0-g2")
            t_ref = next(
                (o["ref"] for o in (ins_p.get("objects") or []) if o.get("page_short_name") == "CycleA" and o.get("plot_num") == 2),
                "r0-g1-l1-p2",
            )
            t = time.perf_counter()
            rv = client.call_tool("preview_graph", {"workspace_id": wid, "revision": "r0", "page_ref": g2_ref})
            rec["preview_s"] = round(time.perf_counter() - t, 3)
            rec["preview_status"] = text_payload(rv).get("status")
            t = time.perf_counter()
            rp = client.call_tool("plan_edit", {
                "workspace_id": wid, "base_revision": "r0", "target_ref": t_ref,
                "changes": [{"property": "line_color", "expected": "#FF0000", "value": "#174A83"}],
            })
            rec["plan_s"] = round(time.perf_counter() - t, 3)
            pl = text_payload(rp)
            rec["plan_status"] = pl.get("status")
            t = time.perf_counter()
            ra = client.call_tool("apply_edit", {"workspace_id": wid, "plan_id": pl.get("plan_id"), "request_id": f"timing-req-{i + 1}"}, timeout=300)
            rec["apply_edit_reopen_audit_s"] = round(time.perf_counter() - t, 3)
            ap = text_payload(ra)
            rec["apply_status"] = ap.get("status")
            rec["apply_revision"] = ap.get("revision")
            if ap.get("status") == "success":
                t = time.perf_counter()
                ru = client.call_tool("undo_edit", {"workspace_id": wid, "expect_current_revision": "r1", "request_id": f"timing-undo-{i + 1}"})
                rec["undo_s"] = round(time.perf_counter() - t, 3)
                rec["undo_status"] = text_payload(ru).get("status")
        finally:
            client.close()
        raw.append(rec)
    keys = ["server_startup_s", "inspect_s", "preview_s", "plan_s", "apply_edit_reopen_audit_s", "undo_s"]
    med = {k: round(statistics.median([r[k] for r in raw if k in r]), 3) for k in keys}
    out = {"runs": raw, "medians_s": med}
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
