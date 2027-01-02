"""Tests for OriginSci integration with the bundled 253-journal SciFigureAtlas SSOT catalog."""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "origin-sci-pipeline" / "scripts"
MCP_DIR = REPO_ROOT / "integrations" / "originsci_mcp"
SERVER_PY = MCP_DIR / "server.py"
for _p in (SCRIPTS_DIR, MCP_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import native_workflows as nw  # noqa: E402
import origin_theme as ot  # noqa: E402
import run_pipeline as rp  # noqa: E402


def _load_mcp_validate_journal_spec():
    """Load `_validate_journal_spec` directly from server.py AST so tests never skip when `mcp` SDK is absent."""
    try:
        import server as mcp_server  # noqa: E402

        return mcp_server._validate_journal_spec, mcp_server.McpToolError
    except ModuleNotFoundError:
        class _StubMcpToolError(Exception):
            def __init__(self, code: str, message: str) -> None:
                super().__init__(f"{code}: {message}")
                self.code = code

        tree = ast.parse(SERVER_PY.read_text(encoding="utf-8"))
        wanted_assigns = {"_JOURNAL_SPEC_RAW_CTRL_RE", "_JOURNAL_SPEC_UNSAFE_RE", "_JOURNAL_SPEC_IEEE_CVF_RE"}
        nodes = []
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id in wanted_assigns:
                        nodes.append(node)
            elif isinstance(node, ast.FunctionDef) and node.name == "_validate_journal_spec":
                nodes.append(node)
        ns: dict[str, Any] = {"re": re, "Any": Any, "McpToolError": _StubMcpToolError}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SERVER_PY), "exec"), ns)
        return ns["_validate_journal_spec"], _StubMcpToolError


def test_builtin_journal_specs_keep_exact_backward_compatibility() -> None:
    specs = ot.load_journal_specs()
    gr_ps = ot.load_paper_style({"paper_id": "gr_base", "journal_spec": "genome-research"})
    for key in ot.VALID_JOURNAL_SPECS:
        resolved_key, entry = ot.resolve_journal_spec_entry(key)
        assert resolved_key == key
        assert entry == specs[key]
        # Built-in presets MUST NOT inject a synthetic panel_tag_pt or provenance entry
        rt = ot.resolve_runtime_spec("style_arial_clean", journal_spec=key)
        assert "panel_tag_pt" not in rt, f"Built-in {key} unexpectedly injected panel_tag_pt={rt.get('panel_tag_pt')}"
        assert "panel_tag_pt" not in rt["_provenance"]
        # Overriding a dynamic paper_style (genome-research 12 pt) with ANY built-in preset clears stale panel_tag_pt
        rt_over = ot.resolve_runtime_spec("style_arial_clean", paper_style=gr_ps, journal_spec=key)
        assert "panel_tag_pt" not in rt_over, f"Stale panel_tag_pt leaked into {key}: {rt_over.get('panel_tag_pt')}"
        assert "panel_tag_pt" not in rt_over["_provenance"]

    rk, entry = ot.resolve_journal_spec_entry("nature_single")
    assert rk == "nature_single_89mm"
    assert entry is not None and entry["width_mm"] == 89.0


def test_dynamic_253_journal_roundtrip_and_zero_builtin_collision() -> None:
    summary = ot.scifigure_catalog_summary()
    assert summary["available"] is True
    assert summary["total_journals"] == 253
    assert summary["total_publishers"] == 12

    # Round-trip stability: science_3col emits sf_science_3col (never collides with built-in science_double_184mm)
    k1, e1 = ot.resolve_journal_spec_entry("science_3col")
    assert k1 == "sf_science_3col" and e1 is not None
    k2, e2 = ot.resolve_journal_spec_entry(k1)
    assert k2 == k1 and e2 == e1
    assert e1["height_mm"] == e2["height_mm"]

    # Built-in science_double_184mm still keeps exact legacy 124.0 mm
    kb, eb = ot.resolve_journal_spec_entry("science_double_184mm")
    assert kb == "science_double_184mm" and eb is not None and eb["height_mm"] == 124.0

    # Nature 2col round-trip does not collide with built-in nature_double_183mm
    kn1, en1 = ot.resolve_journal_spec_entry("nature_2col")
    assert kn1 == "sf_nature_double" and en1 is not None
    kn2, en2 = ot.resolve_journal_spec_entry(kn1)
    assert kn2 == kn1 and en2 == en1

    # Science 2col -> 121 mm, Nature 1.5col -> 136 mm, ACS JACS -> 177.8 mm, Wiley AM -> 80 mm, RSC EES -> 171 mm
    _, entry_sci2 = ot.resolve_journal_spec_entry("science_2col")
    _, entry_nat15 = ot.resolve_journal_spec_entry("nature_1.5col")
    _, entry_jacs = ot.resolve_journal_spec_entry("JACS_double")
    _, entry_am = ot.resolve_journal_spec_entry("AM_single")
    _, entry_ees = ot.resolve_journal_spec_entry("EES_double")
    _, entry_cvpr = ot.resolve_journal_spec_entry("CVPR_double")
    _, entry_zh = ot.resolve_journal_spec_entry("自然_double")
    assert entry_sci2 is not None and entry_sci2["width_mm"] == 121.0
    assert entry_nat15 is not None and entry_nat15["width_mm"] == 136.0
    assert entry_jacs is not None and entry_jacs["width_mm"] == 177.8
    assert entry_am is not None and entry_am["width_mm"] == 80.0
    assert entry_ees is not None and entry_ees["width_mm"] == 171.0
    assert entry_cvpr is not None and entry_cvpr["width_mm"] == 174.6
    assert entry_zh is not None and entry_zh["width_mm"] == 183.0


def test_panel_tag_case_size_and_export_dpi_propagation() -> None:
    # Science 2col / Science Advances: uppercase 10 pt (with positive _provenance tracking)
    rt_sci = ot.resolve_runtime_spec("style_arial_clean", journal_spec="science_2col")
    assert rt_sci["panel_tag_case"] == "upper_bold"
    assert rt_sci["panel_tag_pt"] == 10.0
    assert rt_sci["_provenance"]["panel_tag_pt"] == "journal_spec:sf_science_2col"

    rt_sa = ot.resolve_runtime_spec("style_arial_clean", journal_spec="Science Advances")
    assert rt_sa["panel_tag_case"] == "upper_bold"
    assert rt_sa["panel_tag_pt"] == 10.0

    # Genome Research: uppercase 12 pt
    rt_gr = ot.resolve_runtime_spec("style_arial_clean", journal_spec="genome-research")
    assert rt_gr["panel_tag_case"] == "upper_bold"
    assert rt_gr["panel_tag_pt"] == 12.0

    # Communications Chemistry: lowercase 8 pt (explicit)
    rt_cc = ot.resolve_runtime_spec("style_arial_clean", journal_spec="communications-chemistry")
    assert rt_cc["panel_tag_case"] == "lower_bold"
    assert rt_cc["panel_tag_pt"] == 8.0

    # Export DPI automatically honors mandatory >300 DPI floor (PNAS Nexus >= 350 DPI)
    exp_pnas = ot.resolve_export_spec({}, journal_spec="pnas-nexus")
    assert exp_pnas["dpi"] == 350
    # Built-in nature_single_89mm retains legacy 300 DPI default
    exp_nat = ot.resolve_export_spec({}, journal_spec="nature_single_89mm")
    assert exp_nat["dpi"] == 300
    # Explicit under-floor DPI raises advisory for BOTH >300 mandatory (pnas-nexus) and 300 mandatory (jacs_double)
    exp_low = ot.resolve_export_spec({"export": {"dpi": 300}}, journal_spec="pnas-nexus")
    assert any("350 DPI" in a for a in exp_low["advisories"])
    exp_jacs_low = ot.resolve_export_spec({"export": {"dpi": 150}}, journal_spec="jacs_double")
    assert any("300 DPI" in a for a in exp_jacs_low["advisories"])
    # MDPI recommended 600 DPI advisory at 300 DPI, while default stays 300 DPI (advisory, not hard floor)
    exp_mdpi = ot.resolve_export_spec({}, journal_spec="nanomaterials-mdpi")
    assert exp_mdpi["dpi"] == 300
    assert any("600 DPI" in a for a in exp_mdpi["advisories"])


def test_compose_figure_accepts_dynamic_journals_and_honors_panel_tag_case(tmp_path: Path) -> None:
    from PIL import Image

    img_p = tmp_path / "p1.png"
    Image.new("RGB", (600, 450), (255, 255, 255)).save(img_p, dpi=(300, 300))
    expected_styles = {
        "science_2col": ("upper", True, 10.0, "Arial"),
        "communications-chemistry": ("lower", True, 8.0, "Arial"),
        "nature_1.5col": ("lower", True, 8.0, "Arial"),
        "tpami_double": ("paren_lower", True, None, "Times New Roman"),
        "jacs_double": ("lower", True, None, "Helvetica"),
        "am_single": ("lower", True, None, "Arial"),
    }
    for js, (exp_style, exp_bold, exp_pt, exp_font) in expected_styles.items():
        cfg = {
            "mode": "compose_figure",
            "title": "Demo",
            "journal_spec": js,
            "layout": {"rows": 1, "cols": 1},
            "panels": [{"panel_id": "A", "kind": "image", "source_image": str(img_p), "row": 0, "col": 0}],
        }
        norm, _, _, _ = nw.validate_compose_figure_config(cfg, base_dir=tmp_path, out_dir=tmp_path / "out")
        assert norm["journal_spec"].startswith("sf_")
        assert norm["panel_tags"]["style"] == exp_style, f"{js}: got {norm['panel_tags']}"
        assert norm["panel_tags"]["bold"] is exp_bold
        assert norm["panel_tags"]["font"] == exp_font, f"{js}: got font {norm['panel_tags']['font']!r}"
        if exp_pt is not None:
            assert norm["panel_tags"]["size_pt"] == exp_pt

    # Pure control-char journal_spec ("\t\n") MUST fail closed even when paper_style provides a fallback journal
    bad_ctrl_cfg = {
        "mode": "compose_figure",
        "title": "CtrlReject",
        "paper_style": {"paper_id": "ps_tpami", "journal_spec": "tpami_double"},
        "journal_spec": "\t\n",
        "layout": {"rows": 1, "cols": 1},
        "panels": [{"panel_id": "A", "kind": "image", "source_image": str(img_p), "row": 0, "col": 0}],
    }
    with pytest.raises(ValueError, match="journal_spec"):
        nw.validate_compose_figure_config(bad_ctrl_cfg, base_dir=tmp_path, out_dir=tmp_path / "out_ctrl")


def test_invalid_explicit_widths_unsafe_queries_and_mcp_validator() -> None:
    for bad in (
        "not_a_real_journal_xyz",
        "science_single_-57mm",
        "science_single_999mm",
        "science_2col_121.59mm",
        "nature_single_89.05mm",
        "acs_single_3.26in",
        "acs_single_3.335in",
        "acs_single_3.35in",
        "elife_single_99.5mm",
        "../jacs_double",
        "\tcell_single\n",
        "nature\x80",
        "C:ell_single",
        "C: ell_single",
        "Frontiers",
    ):
        assert ot.is_valid_journal_spec(bad) is False, f"Expected False for {bad!r}"
        base_theme = ot.load_theme("style_arial_clean")
        with pytest.raises(ValueError, match="Unsupported journal_spec"):
            ot.apply_journal_spec(base_theme, bad)

    # Real entrypoints reject raw control characters & invalid drive prefixes BEFORE stripping
    with pytest.raises(ValueError):
        ot.resolve_style_bundle({"style_preset": "style_arial_clean"}, cli_journal_spec="\tcell_single\n")
    with pytest.raises(ValueError):
        ot.load_paper_style({"journal_spec": "\tcell_single\n"})
    with pytest.raises(ValueError):
        ot.resolve_export_spec({}, journal_spec="\tcell_single\n")
    with pytest.raises(ValueError):
        ot.resolve_export_spec({}, journal_spec="C: ell_single")
    # Already-applied theme still rejects control-char re-application of the same journal
    cell_theme = ot.apply_journal_spec(ot.load_theme("style_arial_clean"), "cell_single")
    with pytest.raises(ValueError):
        ot.resolve_runtime_spec(cell_theme, journal_spec="\tcell_single\n")

    # Real & / : / IEEE/CVF journals resolve cleanly
    for ok_q in (
        "Energy & Environmental Science",
        "ES&T",
        "Light: Science & Applications",
        "CVPR (IEEE/CVF Computer Vision and Pattern Recognition)",
    ):
        assert ot.is_valid_journal_spec(ok_q) is True, f"Expected True for {ok_q!r}"

    # MCP validator ALWAYS tested (never skipped even without mcp SDK installed)
    validate_js, tool_err = _load_mcp_validate_journal_spec()
    tpami_key, _ = ot.resolve_journal_spec_entry("TPAMI_double")
    assert tpami_key is not None and len(tpami_key) > 64
    for ok_v in (
        tpami_key,
        "Science Advances",
        "自然_double",
        "Energy & Environmental Science",
        "ES&T",
        "Light: Science & Applications",
        "CVPR (IEEE/CVF Computer Vision and Pattern Recognition)",
    ):
        assert validate_js(ok_v) == ok_v
    for bad_v in ("../jacs_double", "\tcell_single\n", "nature\x80", "C:ell_single", "C: ell_single", "/etc/passwd"):
        with pytest.raises(tool_err):
            validate_js(bad_v)


def test_propose_accepts_dynamic_journal_spec_and_band_dpi_and_valid_values(tmp_path: Path) -> None:
    csv_p = tmp_path / "sample.csv"
    csv_p.write_text("x,y\n1,2\n2,4\n3,6\n", encoding="utf-8")
    ns = type(
        "Args",
        (),
        {"target": str(csv_p), "output": None, "journal_spec": "JACS_double", "style_preset": None, "sheet": 0},
    )()
    res = rp.cmd_propose(ns)
    rec = res["chart_recommendation"]
    assert rec["journal_spec"] == "sf_journal-of-the-american-chemical-society_double"
    assert rec["starter_config"]["journal_spec"] == rec["journal_spec"]

    # Band-structure starter config inherits pnas-nexus 350 DPI (never hardcoded 300)
    band_csv = tmp_path / "bands.csv"
    rows = ["k_path,b1,b2,b3,b4,b5,b6,b7,b8"] + [
        f"{i * 0.1:.2f}," + ",".join(f"{-2.0 + 0.5 * b + 0.05 * i:.3f}" for b in range(8))
        for i in range(20)
    ]
    band_csv.write_text("\n".join(rows) + "\n", encoding="utf-8")
    ns_band = type(
        "Args",
        (),
        {"target": str(band_csv), "output": None, "journal_spec": "pnas-nexus", "style_preset": None, "sheet": 0},
    )()
    res_band = rp.cmd_propose(ns_band)
    assert res_band["chart_recommendation"]["starter_config"]["mode"] == "band_structure"
    assert res_band["chart_recommendation"]["starter_config"]["export"]["dpi"] == 350

    # Propose entrypoint rejects raw control characters BEFORE stripping
    ns_bad = type(
        "Args",
        (),
        {"target": str(csv_p), "output": None, "journal_spec": "\tcell_single\n", "style_preset": None, "sheet": 0},
    )()
    with pytest.raises(ValueError, match="Invalid journal_spec"):
        rp.cmd_propose(ns_bad)

    # Structured error valid_values for a genuinely invalid/ambiguous input ('Frontiers') exercises dynamic sf_* hits
    assert ot.is_valid_journal_spec("Frontiers") is False
    err_info = rp._format_cli_exception(ValueError("Unsupported journal_spec 'Frontiers'"))
    assert err_info["valid_values"]
    assert any(c.startswith("sf_") for c in err_info["valid_values"]), f"Expected dynamic sf_* suggestion: {err_info['valid_values']}"
    for cand in err_info["valid_values"]:
        assert ot.is_valid_journal_spec(cand), f"Suggested valid_value not parseable: {cand!r}"


def test_publisher_family_fallback_roundtrip_and_safety(tmp_path: Path) -> None:
    import scifigure_registry as sf_reg

    pubs = sf_reg.list_publishers()
    assert len(pubs) == 12
    for pub in pubs:
        pid = pub["id"]
        k1, e1 = ot.resolve_journal_spec_entry(f"publisher:{pid}_double")
        assert k1 == f"publisher:{pid}_double" and e1 is not None
        assert e1["is_publisher_fallback"] is True
        assert e1["spec_scope"] == "publisher_family_fallback"
        assert e1["fallback_disclaimer"] and "not individually verified" in e1["fallback_disclaimer"]
        k2, e2 = ot.resolve_journal_spec_entry(k1)
        assert k2 == k1 and e2 == e1

    # Shorthand publisher aliases work cleanly and preserve exact publisher default widths
    k_el, e_el = ot.resolve_journal_spec_entry("publisher:elsevier_double")
    assert k_el == "publisher:elsevier_double" and e_el is not None and e_el["width_mm"] == 190.0
    k_ie, e_ie = ot.resolve_journal_spec_entry("publisher:ieee_double")
    assert k_ie == "publisher:ieee-cs_double" and e_ie is not None and e_ie["width_mm"] == 181.4
    k_aps, e_aps = ot.resolve_journal_spec_entry("publisher:aps_single")
    assert k_aps == "publisher:physics-optics_single" and e_aps is not None and e_aps["width_mm"] == 86.5
    # Exact width validation still fails closed on publisher fallback
    assert ot.is_valid_journal_spec("publisher:elsevier_double_190mm") is True
    assert ot.is_valid_journal_spec("publisher:elsevier_double_999mm") is False

    # Unsafe publisher queries MUST fail closed everywhere (registry + MCP validator)
    validate_js, tool_err = _load_mcp_validate_journal_spec()
    for ok_pub in ("publisher:elsevier_double", "publisher:wiley_single", "publisher:ieee-cs_double"):
        assert validate_js(ok_pub) == ok_pub
    for bad_pub in (
        "publisher:",
        "publisher: elsevier",
        "publisher:unknown_pub_xyz",
        "publisher:../elsevier",
        "publisher:C:ell",
        "publisher:a:b",
        "publisher:elsevier/bad",
    ):
        assert ot.is_valid_journal_spec(bad_pub) is False, f"Expected False for {bad_pub!r}"
        if bad_pub != "publisher:unknown_pub_xyz":
            with pytest.raises(tool_err):
                validate_js(bad_pub)

    # Export spec emits explicit publisher-fallback advisory
    exp_fb = ot.resolve_export_spec({}, journal_spec="publisher:elsevier_double")
    assert any("Publisher-family default" in a for a in exp_fb["advisories"])

    # Unlisted journal error surfaces publisher fallback candidates that are valid specs
    err_unlisted = rp._format_cli_exception(ValueError("Unsupported journal_spec 'My Unlisted Regional Journal'"))
    assert "publisher:elsevier_double" in err_unlisted["fix_hint"]
    assert any(c.startswith("publisher:") for c in err_unlisted["valid_values"])
    for cand in err_unlisted["valid_values"]:
        assert ot.is_valid_journal_spec(cand)


def test_compose_template_retargeting_and_validate_provenance_conflicts(tmp_path: Path) -> None:
    import copy
    import json
    from PIL import Image

    img_p = tmp_path / "panel.png"
    Image.new("RGB", (600, 450), (255, 255, 255)).save(img_p, dpi=(300, 300))

    # 1. Clean NATIVE_TEMPLATES['compose_figure'] must NOT hardcode journal-derived width/height/tag style/dpi
    tpl = copy.deepcopy(nw.NATIVE_TEMPLATES["compose_figure"])
    assert "width_mm" not in tpl["canvas"]
    assert "height_mm" not in tpl["canvas"]
    assert "style" not in tpl["panel_tags"]
    assert "font" not in tpl["panel_tags"]
    assert "size_pt" not in tpl["panel_tags"]
    assert "dpi" not in tpl["export"]

    tpl["output_dir"] = str(tmp_path / "out_compose")
    tpl["panels"] = [
        {"panel_id": "panel_a", "kind": "image", "source_image": str(img_p), "row": 0, "col": 0},
        {"panel_id": "panel_b", "kind": "image", "source_image": str(img_p), "row": 0, "col": 1},
        {"panel_id": "panel_c", "kind": "image", "source_image": str(img_p), "row": 1, "col": 0},
        {"panel_id": "panel_d", "kind": "image", "source_image": str(img_p), "row": 1, "col": 1},
    ]
    cfg_p = tmp_path / "compose_tpl.json"
    cfg_p.write_text(json.dumps(tpl, indent=2), encoding="utf-8")

    # Default Nature double -> Science 2col -> JACS double -> PNAS Nexus -> publisher:elsevier_double
    v_nat = rp.cmd_validate_config(cfg_p)
    assert v_nat["status"] == "valid" and v_nat["warning_count"] == 0
    rep_nat = v_nat["summary"]["journal_spec_report"]
    assert rep_nat["spec_id"] == "nature_double_183mm"
    assert rep_nat["scope"] == "builtin_preset"
    assert v_nat["summary"]["panel_tags"]["style"] == "lower"
    assert v_nat["summary"]["panel_tags"]["bold"] is True
    assert rep_nat["conflicts"] == []
    assert rep_nat["locked_fields"] == []
    assert "canvas.width_mm" in rep_nat["inherited_fields"]

    v_sci = rp.cmd_validate_config(cfg_p, journal_spec="science_2col")
    assert v_sci["status"] == "valid" and v_sci["warning_count"] == 0
    rep_sci = v_sci["summary"]["journal_spec_report"]
    assert rep_sci["spec_id"] == "sf_science_2col"
    assert rep_sci["fields"]["canvas.width_mm"]["effective"] == 121.0
    assert v_sci["summary"]["panel_tags"]["style"] == "upper"
    assert v_sci["summary"]["panel_tags"]["size_pt"] == 10.0
    assert rep_sci["conflicts"] == []
    assert rep_sci["locked_fields"] == []

    v_jacs = rp.cmd_validate_config(cfg_p, journal_spec="jacs_double")
    assert v_jacs["status"] == "valid" and v_jacs["warning_count"] == 0
    rep_jacs = v_jacs["summary"]["journal_spec_report"]
    assert rep_jacs["fields"]["canvas.width_mm"]["effective"] == 177.8
    assert v_jacs["summary"]["panel_tags"]["style"] == "lower"
    assert v_jacs["summary"]["panel_tags"]["font"] == "Helvetica"
    assert rep_jacs["conflicts"] == []

    v_pnas = rp.cmd_validate_config(cfg_p, journal_spec="pnas-nexus")
    assert v_pnas["status"] == "valid" and v_pnas["warning_count"] == 0
    assert v_pnas["summary"]["export_spec"]["dpi"] == 350

    v_pub = rp.cmd_validate_config(cfg_p, journal_spec="publisher:elsevier_double")
    assert v_pub["status"] == "valid" and v_pub["warning_count"] == 0
    rep_pub = v_pub["summary"]["journal_spec_report"]
    assert rep_pub["spec_id"] == "publisher:elsevier_double"
    assert rep_pub["scope"] == "publisher_family_fallback"
    assert rep_pub["is_publisher_fallback"] is True
    assert rep_pub["fields"]["canvas.width_mm"]["effective"] == 190.0
    assert any(f.get("level") == "INFO_JOURNAL_SPEC_FALLBACK" for f in v_pub["findings"])

    # 2. Locked fields conflicting with target journal MUST be reported cleanly as non-blocking warnings
    locked_tpl = copy.deepcopy(tpl)
    locked_tpl["canvas"]["width_mm"] = 183.0
    locked_tpl["canvas"]["height_mm"] = 250.0
    locked_tpl["panel_tags"]["style"] = "paren_lower"
    locked_tpl["panel_tags"]["size_pt"] = 12.0
    locked_tpl["export"]["dpi"] = 200
    locked_p = tmp_path / "compose_locked.json"
    locked_p.write_text(json.dumps(locked_tpl, indent=2), encoding="utf-8")

    v_conf = rp.cmd_validate_config(locked_p, journal_spec="science_2col")
    assert v_conf["status"] == "valid"
    rep_conf = v_conf["summary"]["journal_spec_report"]
    assert set(["canvas.width_mm", "canvas.height_mm", "panel_tags.style", "panel_tags.size_pt", "export.dpi"]).issubset(
        set(rep_conf["locked_fields"])
    )
    conflict_codes = {c["code"] for c in rep_conf["conflicts"]}
    assert "exceeds_max_width" in conflict_codes
    assert "exceeds_max_height" in conflict_codes
    assert "panel_tag_case_mismatch" in conflict_codes
    assert "panel_tag_size_mismatch" in conflict_codes
    assert "below_min_dpi" in conflict_codes
    assert v_conf["warning_count"] >= 5
    assert any(w.get("level") == "WARN_JOURNAL_SPEC_CONFLICT" for w in v_conf["warnings"])

    # 3. `either_bold` journal policy (JACS / Elsevier): upper+bold and lower+bold pass; bold=False MUST warn
    either_tpl = copy.deepcopy(tpl)
    either_tpl["panel_tags"]["style"] = "upper"
    either_tpl["panel_tags"]["bold"] = True
    either_p = tmp_path / "compose_either.json"
    either_p.write_text(json.dumps(either_tpl, indent=2), encoding="utf-8")
    v_either = rp.cmd_validate_config(either_p, journal_spec="jacs_double")
    assert v_either["summary"]["journal_spec_report"]["conflicts"] == []

    nobold_tpl = copy.deepcopy(tpl)
    nobold_tpl["panel_tags"]["style"] = "upper"
    nobold_tpl["panel_tags"]["bold"] = False
    nobold_p = tmp_path / "compose_nobold.json"
    nobold_p.write_text(json.dumps(nobold_tpl, indent=2), encoding="utf-8")
    v_nobold = rp.cmd_validate_config(nobold_p, journal_spec="jacs_double")
    assert any(c["code"] == "panel_tag_bold_mismatch" for c in v_nobold["summary"]["journal_spec_report"]["conflicts"])

    # 3b. Legal width inside JACS double interval [105.8, 177.8] mm (e.g. 150 mm) MUST NOT raise false conflict
    jacs_mid = copy.deepcopy(tpl)
    jacs_mid["canvas"]["width_mm"] = 150.0
    jacs_mid_p = tmp_path / "compose_jacs_150.json"
    jacs_mid_p.write_text(json.dumps(jacs_mid, indent=2), encoding="utf-8")
    v_j150 = rp.cmd_validate_config(jacs_mid_p, journal_spec="jacs_double")
    assert v_j150["warning_count"] == 0
    assert "canvas.width_mm" in v_j150["summary"]["journal_spec_report"]["locked_fields"]
    assert v_j150["summary"]["journal_spec_report"]["conflicts"] == []

    # 4. `width_bound_mode == 'min'` (eLife >= 200 mm double): checks BOTH canvas.width_mm AND explicit export.target_width_mm
    elife_low = copy.deepcopy(tpl)
    elife_low["canvas"]["width_mm"] = 180.0
    elife_low_p = tmp_path / "compose_elife_low.json"
    elife_low_p.write_text(json.dumps(elife_low, indent=2), encoding="utf-8")
    v_el_low = rp.cmd_validate_config(elife_low_p, journal_spec="elife_double")
    assert any(c["code"] == "below_min_width" for c in v_el_low["summary"]["journal_spec_report"]["conflicts"])

    elife_exp_low = copy.deepcopy(tpl)
    elife_exp_low["export"]["target_width_mm"] = 180.0
    elife_exp_low_p = tmp_path / "compose_elife_exp_low.json"
    elife_exp_low_p.write_text(json.dumps(elife_exp_low, indent=2), encoding="utf-8")
    v_el_exp = rp.cmd_validate_config(elife_exp_low_p, journal_spec="elife_double")
    rep_el_exp = v_el_exp["summary"]["journal_spec_report"]
    assert "export.target_width_mm" in rep_el_exp["locked_fields"]
    assert any(c["field"] == "export.target_width_mm" and c["code"] == "below_min_width" for c in rep_el_exp["conflicts"])

    elife_ok = copy.deepcopy(tpl)
    elife_ok["canvas"]["width_mm"] = 210.0
    elife_ok_p = tmp_path / "compose_elife_ok.json"
    elife_ok_p.write_text(json.dumps(elife_ok, indent=2), encoding="utf-8")
    v_el_ok = rp.cmd_validate_config(elife_ok_p, journal_spec="elife_double")
    assert v_el_ok["summary"]["journal_spec_report"]["conflicts"] == []

    # 5. File-based vs inline `paper_style` font provenance must match identically, and presentation_4_3 uses theme_default
    ps_file = tmp_path / "my_paper_style.json"
    ps_file.write_text(json.dumps({"paper_id": "p_arial", "style_overrides": {"font_family": "Arial"}}), encoding="utf-8")
    ps_tpl = copy.deepcopy(tpl)
    ps_tpl["paper_style"] = str(ps_file)
    ps_tpl_p = tmp_path / "compose_ps_file.json"
    ps_tpl_p.write_text(json.dumps(ps_tpl, indent=2), encoding="utf-8")
    v_ps_file = rp.cmd_validate_config(ps_tpl_p, journal_spec="jacs_double")
    assert v_ps_file["summary"]["panel_tags"]["font"] == "Arial"
    assert v_ps_file["summary"]["journal_spec_report"]["fields"]["panel_tags.font"]["source"] == "paper_style"

    v_pres = rp.cmd_validate_config(cfg_p, journal_spec="presentation_4_3")
    rep_pres = v_pres["summary"]["journal_spec_report"]
    assert rep_pres["conflicts"] == []
    assert rep_pres["fields"]["panel_tags.font"]["source"] == "theme_default"


def test_propose_default_is_journal_neutral_while_explicit_flag_binds(tmp_path: Path) -> None:
    csv_p = tmp_path / "plain.csv"
    csv_p.write_text("x,y\n1,2\n2,4\n3,6\n", encoding="utf-8")

    # Default propose: no journal_spec bound
    ns_def = type("Args", (), {"target": str(csv_p), "output": None, "journal_spec": None, "style_preset": None, "sheet": 0})()
    res_def = rp.cmd_propose(ns_def)
    rec_def = res_def["chart_recommendation"]
    assert rec_def["journal_spec"] is None
    assert "journal_spec" not in rec_def["starter_config"]

    # Explicit publisher fallback via propose --journal-spec
    ns_pub = type("Args", (), {"target": str(csv_p), "output": None, "journal_spec": "publisher:elsevier_double", "style_preset": None, "sheet": 0})()
    res_pub = rp.cmd_propose(ns_pub)
    rec_pub = res_pub["chart_recommendation"]
    assert rec_pub["journal_spec"] == "publisher:elsevier_double"
    assert rec_pub["starter_config"]["journal_spec"] == "publisher:elsevier_double"
