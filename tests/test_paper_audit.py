"""Offline contract tests for the paper-wide consistency audit."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from examples.paper_gallery import build_paper
_SCRIPT_DIR = ROOT / "skills" / "origin-sci-pipeline" / "scripts"
sys.path.insert(0, str(_SCRIPT_DIR))
import validator


def _make(tmp_path):
    paper = tmp_path / "paper"
    build_paper(paper)
    return paper


def _audit(paper, name="paper_manifest.json"):
    import run_pipeline
    _compile_paper_source = run_pipeline._compile_paper_source
    return validator.audit_paper_manifest(paper / name, _compile_paper_source)


def test_valid_three_figure_manifest_is_consistent(tmp_path):
    report = _audit(_make(tmp_path))
    assert report["status"] == "success"
    assert report["affected_figures"] == []
    assert len(report["figures"]) == 3
    assert report["execution_mode"] == "offline_audit"


@pytest.mark.parametrize(
    ("fixture", "figure", "code"),
    [("ambiguous.json", "Fig2", "AMBIGUOUS_SAMPLE"),
     ("inconsistent.json", "Fig2", "STYLE_MISMATCH"),
     ("drift.json", "Fig1", "SOURCE_DRIFT")],
)
def test_known_findings_are_precisely_reported(tmp_path, fixture, figure, code):
    report = _audit(_make(tmp_path), fixture)
    assert report["status"] == "review"
    assert figure in report["affected_figures"]
    assert any(item["figure_id"] == figure and item["code"] == code
               for item in report["findings"])


def test_snapshot_is_required_and_stale_snapshot_is_rejected(tmp_path):
    paper = _make(tmp_path)
    manifest = json.loads((paper / "paper_manifest.json").read_text(encoding="utf8"))
    entry = manifest["figures"][0]
    entry["source"] = "fake.opju"
    (paper / "fake.opju").write_bytes(b"synthetic")
    entry["source_sha256"] = hashlib.sha256(b"synthetic").hexdigest()
    (paper / "paper_manifest.json").write_text(json.dumps(manifest), encoding="utf8")
    report = _audit(paper)
    assert any(item["code"] == "NEEDS_SNAPSHOT" and item["figure_id"] == "Fig1"
               for item in report["findings"])


def test_cli_emits_structured_json_without_writing_manifest(tmp_path):
    paper = _make(tmp_path)
    manifest = paper / "paper_manifest.json"
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paper.rglob("*") if p.is_file()}
    proc = subprocess.run(
        [sys.executable, "-B", "skills/origin-sci-pipeline/scripts/run_pipeline.py",
         "audit-paper", str(manifest)], cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["status"] == "success"
    assert set(payload) >= {"summary", "findings", "affected_figures", "figures"}
    after = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paper.rglob("*") if p.is_file()}
    assert before == after


def test_existing_manual_edit_is_protected_by_delivery_guard(tmp_path):
    import run_pipeline

    target = tmp_path / "generated"
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "mode": "chart_grammar",
        "title": "GuardFixture",
        "output_dir": str(target),
        "panels": [{"panel_id": "p", "layers": [{
            "layer_id": "l", "mark": "line_scatter",
            "series": [{"name": "S", "x": [0, 1, 2], "y": [1, 2, 3]}],
        }]}],
        "export": {"formats": ["png"], "dpi": 72},
    }), encoding="utf8")
    first = run_pipeline.cmd_run_config(config, skip_origin=True)
    assert first["status"] == "success"
    emitted = next(target.rglob("*.png"))
    emitted.write_bytes(emitted.read_bytes() + b"manual-edit")
    second = run_pipeline.cmd_run_config(config, skip_origin=True)
    assert second["status"] == "error"
    assert second["error_code"] == "ERR_TARGET_EXISTS_PROTECTED"
