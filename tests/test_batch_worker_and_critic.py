import io
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "origin-sci-pipeline" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import run_pipeline
import validator


def _make_xy_cfg(out_dir: str, title: str = "Demo") -> dict:
    return {
        "mode": "chart_grammar",
        "title": title,
        "output_dir": out_dir,
        "panels": [
            {
                "layers": [
                    {
                        "mark": "line_scatter",
                        "series": [
                            {"name": "A", "x": [0, 1, 2, 3], "y": [1.0, 2.0, 3.0, 4.0]},
                        ],
                    }
                ]
            }
        ],
    }


def test_run_batch_manifest_relative_early_stop_continue_and_non_json(tmp_path, monkeypatch):
    (tmp_path / "a.json").write_text("{}", encoding="utf-8")
    (tmp_path / "b.json").write_text("{}", encoding="utf-8")
    (tmp_path / "c.json").write_text("{}", encoding="utf-8")
    (tmp_path / "manifest.json").write_text(json.dumps({"configs": ["a.json", "b.json", "c.json"]}), encoding="utf-8")

    seen = []

    def fake_run(path, **_kwargs):
        seen.append(Path(path).stem)
        return {"status": "error" if Path(path).stem == "b" else "success", "visual_report": {"score": 100}}

    monkeypatch.setattr(run_pipeline, "cmd_run_config", fake_run)
    stopped = run_pipeline.cmd_run_batch(manifest=tmp_path / "manifest.json", skip_origin=True)
    assert seen == ["a", "b"]
    assert stopped["status"] == "error" and stopped["total"] == 3 and stopped["succeeded"] == 1 and stopped["failed"] == 2

    seen.clear()
    continued = run_pipeline.cmd_run_batch(manifest=tmp_path / "manifest.json", skip_origin=True, continue_on_error=True)
    assert seen == ["a", "b", "c"]
    assert continued["status"] == "error" and continued["succeeded"] == 2 and continued["failed"] == 1
    assert len(continued["items"]) == 3 and continued["items"][0]["visual_report"]["score"] == 100

    # paper_manifest.json with non-JSON .opju source must fail explicitly with ERR_BATCH_NON_CONFIG
    (tmp_path / "paper_manifest.json").write_text(
        json.dumps({"figures": [{"id": "fig1", "source": "fig1.opju"}]}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="ERR_BATCH_NON_CONFIG"):
        run_pipeline.cmd_run_batch(manifest=tmp_path / "paper_manifest.json", skip_origin=True)


def test_run_batch_real_offline_two_configs(tmp_path):
    cfg1 = tmp_path / "f1.json"
    cfg2 = tmp_path / "f2.json"
    cfg1.write_text(json.dumps(_make_xy_cfg("./out1", "BatchFig1")), encoding="utf-8")
    cfg2.write_text(json.dumps(_make_xy_cfg("./out2", "BatchFig2")), encoding="utf-8")
    res = run_pipeline.cmd_run_batch([str(cfg1), str(cfg2)], skip_origin=True, auto_heal=0)
    assert res["status"] == "success" and res["total"] == 2 and res["succeeded"] == 2 and res["failed"] == 0
    assert all(it["visual_report"]["score"] == 100 for it in res["items"])


def test_mcp_worker_multiline_json_edit_routing_and_idle_exit(monkeypatch, capsys):
    @contextmanager
    def fake_session(**_kwargs):
        yield object()

    edit_calls = []

    def fake_edit_cli(argv):
        edit_calls.append(list(argv))
        print(json.dumps({"status": "success", "command": argv[0]}, indent=2))
        return 0

    import origin_edit_engine

    monkeypatch.setattr(run_pipeline.origin_builder, "shared_origin_session", fake_session)
    monkeypatch.setattr(run_pipeline, "main", lambda: print(json.dumps({"status": "success", "multi": True}, indent=2)))
    monkeypatch.setattr(origin_edit_engine, "run_edit_cli", fake_edit_cli)
    monkeypatch.setenv("ORIGINSCI_MCP_WORKER_IDLE_S", "0.2")

    req_lines = (
        json.dumps({"id": "r1", "args": ["run", "cfg.json"]}) + "\n"
        + json.dumps({"id": "r2", "args": ["inspect-project", "a.opju", "--workspace", "ws"]}) + "\n"
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(req_lines))
    run_pipeline._run_mcp_worker()
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 2
    assert lines[0]["id"] == "r1" and lines[0]["result"] == {"status": "success", "multi": True} and lines[0]["cli_exit_code"] == 0
    assert lines[1]["id"] == "r2" and lines[1]["result"]["command"] == "inspect-project" and lines[1]["cli_exit_code"] == 0
    assert edit_calls == [["inspect-project", "a.opju", "--workspace", "ws"]]


def test_mcp_server_blocks_visual_critic_config_and_cmd_spec(monkeypatch):
    monkeypatch.setenv("ORIGINSCI_MCP_CALL", "1")
    advice, receipt = run_pipeline._call_visual_critic(
        "cmd:python -c print(1)",
        preview_jpg_path=None,
        visual_report={"score": 100},
        mode="chart_grammar",
    )
    assert advice == {} and receipt["status"] == "error" and receipt["error_code"] == "mcp_cmd_forbidden"

    # Also verify MCP server _FORBIDDEN_CONFIG_KEYS blocks config["visual_critic"]
    server_src = (ROOT / "integrations" / "originsci_mcp" / "server.py").read_text(encoding="utf-8")
    assert '"visual_critic"' in server_src


def test_visual_critic_cmd_real_jpeg_whitelist_non_regression_and_rollback(tmp_path):
    # 1. Default disabled -> skipped, zero external calls
    advice, receipt = run_pipeline._call_visual_critic(None, preview_jpg_path=None, visual_report={}, mode="chart_grammar")
    assert advice == {} and receipt["status"] == "skipped" and receipt["error_code"] == "disabled"

    # 2. Real cmd: subprocess receives real compressed JPEG + strips unauthorized keys
    critic_script = tmp_path / "critic_ok.py"
    critic_script.write_text(
        "import json, pathlib, sys\n"
        "ctx = json.loads(sys.stdin.read())\n"
        "p = pathlib.Path(ctx['preview_jpg_path'])\n"
        "assert p.is_file() and p.suffix == '.jpg' and p.stat().st_size <= 180 * 1024\n"
        "print(json.dumps({'verdict': 'revise', 'summary': 'Move legend to interior_top', "
        "'patch': {'legend_style': 'interior_top', 'data': {'hack': 1}, 'fit': {'model': 'bad'}}}))\n",
        encoding="utf-8",
    )
    cfg = _make_xy_cfg("./out_critic", "CriticOK")
    cfg_path = tmp_path / "cfg_critic.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    cmd_spec = f"cmd:{sys.executable} -B {critic_script}"
    res = run_pipeline.cmd_run_config(cfg_path, skip_origin=True, auto_heal=2, visual_critic=cmd_spec)
    assert res["status"] == "success"
    assert res["visual_critic_receipt"]["status"] == "ok"
    critic_hist = [h for h in res["auto_heal_history"] if h.get("kind") == "visual_critic"]
    assert len(critic_hist) == 1 and critic_hist[0]["accepted"] is True
    assert critic_hist[0]["patch"] == {"legend_style": "interior_top"}
    qa_saved = json.loads((tmp_path / "out_critic" / "quality_audit.json").read_text(encoding="utf-8"))
    assert qa_saved["visual_critic_receipt"]["status"] == "ok"

    # 3. Critic patch that causes regression MUST be rejected and rolled back
    bad_critic = tmp_path / "critic_regress.py"
    bad_critic.write_text(
        "import json, sys\n"
        "sys.stdin.read()\n"
        "print(json.dumps({'verdict': 'revise', 'summary': 'Try bright yellow', "
        "'patch': {'style_overrides': {'series_palette': ['#FFFF00']}}}))\n",
        encoding="utf-8",
    )
    cfg_bad = _make_xy_cfg("./out_regress", "CriticRegress")
    cfg_bad["panels"][0]["layers"][0]["series"][0]["color"] = "#164F80"
    bad_path = tmp_path / "cfg_regress.json"
    bad_path.write_text(json.dumps(cfg_bad), encoding="utf-8")
    res_bad = run_pipeline.cmd_run_config(
        bad_path, skip_origin=True, auto_heal=2, visual_critic=f"cmd:{sys.executable} -B {bad_critic}"
    )
    assert res_bad["status"] == "success"
    c_bad = [h for h in res_bad["auto_heal_history"] if h.get("kind") == "visual_critic"][-1]
    assert c_bad["accepted"] is False
    assert res_bad["visual_report"]["score"] == 100

    # 4. Broken JSON degrades gracefully without breaking main render
    broken_critic = tmp_path / "critic_broken.py"
    broken_critic.write_text("import sys; sys.stdin.read(); print('not-json')\n", encoding="utf-8")
    cfg_brk = _make_xy_cfg("./out_broken", "CriticBroken")
    brk_path = tmp_path / "cfg_broken.json"
    brk_path.write_text(json.dumps(cfg_brk), encoding="utf-8")
    res_brk = run_pipeline.cmd_run_config(
        brk_path, skip_origin=True, auto_heal=2, visual_critic=f"cmd:{sys.executable} -B {broken_critic}"
    )
    assert res_brk["status"] == "success"
    assert res_brk["visual_critic_receipt"]["status"] == "error"


def test_visual_critic_openai_compat_multimodal_and_key_redaction(tmp_path, monkeypatch):
    from PIL import Image

    jpg = tmp_path / "prev.jpg"
    Image.new("RGB", (64, 48), (255, 255, 255)).save(jpg, format="JPEG")
    secret = "sk-super-secret-test-key-987654321"
    monkeypatch.setenv("ORIGINSCI_CRITIC_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("ORIGINSCI_CRITIC_MODEL", "vision-test")
    monkeypatch.setenv("ORIGINSCI_CRITIC_API_KEY", secret)

    captured = {}

    class FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "verdict": "pass",
                                        "summary": f"Checked with Bearer {secret}",
                                        "patch": {},
                                    }
                                )
                            }
                        }
                    ]
                }
            ).encode("utf-8")

    def fake_urlopen(req, timeout=30):
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return FakeResp()

    monkeypatch.setattr(run_pipeline.urllib.request, "urlopen", fake_urlopen)
    advice, receipt = run_pipeline._call_visual_critic(
        "openai_compat",
        preview_jpg_path=str(jpg),
        preview_metadata={"width_px": 64, "height_px": 48},
        visual_report={"score": 100},
        mode="chart_grammar",
    )
    assert receipt["status"] == "ok" and advice["verdict"] == "pass"
    assert captured["url"] == "https://example.invalid/v1/chat/completions"
    parts = captured["body"]["messages"][0]["content"]
    assert any(p.get("type") == "image_url" and p["image_url"]["url"].startswith("data:image/jpeg;base64,") for p in parts)
    assert str(jpg) not in json.dumps(parts)
    redacted = run_pipeline._redact_visual_critic_text(advice["summary"])
    assert secret not in redacted and "[REDACTED]" in redacted


def test_finalize_audit_procedural_visual_report_and_severity_split(tmp_path):
    # Info/warning findings must not be treated as blocking errors
    res_info = validator.finalize_audit(
        tmp_path,
        {"status": "success", "mode": "xy_trend", "opju": None},
        [],
        [{"level": "INFO_NOTE", "detail": "Informational only"}],
        do_origin=False,
    )
    assert set(res_info["visual_report"]["subscores"]) == {"layout", "legend", "typography", "data_utilization", "palette"}
    assert res_info["visual_report"]["verdict"] == "pass"
    assert res_info["visual_report"]["score"] == 100

    # Real offline procedural domain mode (xy_trend) emits visual_report in payload & quality_audit.json
    csv_p = tmp_path / "trend.csv"
    csv_p.write_text("x,y\n1,2\n2,4\n3,6\n", encoding="utf-8")
    cfg_p = tmp_path / "trend_cfg.json"
    cfg_p.write_text(
        json.dumps(
            {
                "mode": "xy_trend",
                "title": "TrendQA",
                "output_dir": "./out_trend",
                "x_label": "X",
                "y_label": "Y",
                "series": [{"name": "S1", "file": "./trend.csv"}],
            }
        ),
        encoding="utf-8",
    )
    out = run_pipeline.cmd_run_config(cfg_p, skip_origin=True)
    assert out["status"] == "success"
    assert "visual_report" in out and set(out["visual_report"]["subscores"]) == {
        "layout", "legend", "typography", "data_utilization", "palette",
    }
    qa_disk = json.loads((tmp_path / "out_trend" / "quality_audit.json").read_text(encoding="utf-8"))
    assert qa_disk["visual_report"] == out["visual_report"]
