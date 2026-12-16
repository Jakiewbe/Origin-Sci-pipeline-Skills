"""Runner for the OriginSci edit-workspace special test matrix (offline / CLI / native / MCP protocol).

Usage:
    <py311> -B tests/originsci_edit/run_edit_tests.py --suite all --json-out report.json
    <py311> -B tests/originsci_edit/run_edit_tests.py --suite offline,cli
    <py311> -B tests/originsci_edit/run_edit_tests.py --suite native --json-out native.json
Suites: offline (COM-free state machine + fault injection), cli (subcommands), native (real OriginPro),
        protocol (MCP stdio protocol client; requires `mcp` SDK only for the adapter itself, not for the client).
Returns non-zero when any test fails or errors.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
for p in (str(HERE), str(REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

SUITE_MODULES = {
    "offline": ["test_edit_offline"],
    "cli": ["test_edit_cli"],
    "native": ["test_edit_native"],
    "protocol": ["test_originsci_mcp_protocol"],
    "hermes": ["test_originsci_mcp_hermes"],
}


def _flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _flatten(item)
        else:
            yield item


def run_suite(name: str) -> dict:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for mod in SUITE_MODULES[name]:
        try:
            suite.addTests(loader.loadTestsFromName(mod))
        except Exception as exc:  # module missing -> explicit error record
            failed = unittest.TestSuite()
            failed.addTest(unittest.FunctionTestCase(lambda e=exc: (_ for _ in ()).throw(e)))
            suite.addTests(failed)
    t0 = time.time()
    result = unittest.TextTestRunner(verbosity=2, stream=sys.stdout).run(suite)
    elapsed = round(time.time() - t0, 2)
    skipped = [str(getattr(t, "id", lambda: t)()) for t, _ in result.skipped]
    return {
        "suite": name,
        "tests_run": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "skipped_ids": skipped,
        "passed": result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped),
        "ok": result.wasSuccessful(),
        "elapsed_s": elapsed,
        "failure_details": [{"test": str(t), "trace": str(tb)[-1500:]} for t, tb in (result.failures + result.errors)],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="OriginSci edit-workspace special test runner")
    ap.add_argument("--suite", default="all", help="Comma list: offline,cli,native,protocol,hermes or 'all'")
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()
    if args.suite.strip().lower() == "all":
        names = ["offline", "cli", "native"]
        if (HERE / "test_originsci_mcp_protocol.py").exists():
            names.append("protocol")
    else:
        names = [s.strip().lower() for s in args.suite.split(",") if s.strip()]
    report = {"suites": [], "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    exit_code = 0
    for n in names:
        if n not in SUITE_MODULES:
            print(f"unknown suite: {n}")
            exit_code = 2
            continue
        print(f"\n===== suite: {n} =====")
        res = run_suite(n)
        report["suites"].append(res)
        if not res["ok"]:
            exit_code = 1
    report["total"] = {
        "tests_run": sum(s["tests_run"] for s in report["suites"]),
        "passed": sum(s["passed"] for s in report["suites"]),
        "failures": sum(s["failures"] for s in report["suites"]),
        "errors": sum(s["errors"] for s in report["suites"]),
        "skipped": sum(s["skipped"] for s in report["suites"]),
    }
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\nSUMMARY:", json.dumps(report["total"], ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
