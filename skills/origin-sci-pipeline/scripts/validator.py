from __future__ import annotations

import copy
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import layout_solver as ls
import origin_theme as ot
import tabular_core as tc


def read_paper_json(path: Path) -> Dict[str, Any]:
    """Reject duplicate IDs before json.loads can silently discard the first record."""
    def unique(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise ValueError(f"Duplicate key {name!r} in {path.name}")
            result[name] = value
        return result

    obj = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return obj


def paper_style_fields(theme, runtime, export, width_mm=None):
    """Nominal dimensions, not a measurement of a saved project or a cropped export."""
    fields = {key: runtime[key] for key in (
        "font_family", "axis_title_pt", "tick_label_pt", "legend_pt", "curve_lw_pt")}
    fields["width_mm"] = (export.get("target_width_mm") or width_mm or theme.get("width_mm")
                          or runtime["page_rect_w_in"] * 25.4)
    return fields


def audit_paper_manifest(path: Path, compile_source) -> Dict[str, Any]:
    """Compare read-only evidence with the paper's reference, never with the first figure."""
    doc = read_paper_json(path)
    root = path.parent
    figures = doc["figures"]
    registry = doc["sample_registry"]
    if not isinstance(figures, list) or not figures or not isinstance(registry, dict) or not registry:
        raise ValueError("Require nonempty figures[] and sample_registry{}")
    ids = [f["figure_id"] for f in figures]
    if any(not isinstance(x, str) or not x.strip() for x in ids) or len(set(ids)) != len(ids):
        raise ValueError("figure_id must be nonempty and unique")
    ps = doc["paper_style"]
    if isinstance(ps, str):
        read_paper_json(root / ps)
    reference = {"paper_style": ps, "journal_spec": doc["journal_spec"]}
    if doc.get("style_preset"):
        reference["style_preset"] = doc["style_preset"]
    theme, runtime, export, paper = ot.resolve_style_bundle(reference, base_dir=root)
    expected = paper_style_fields(theme, runtime, export)
    samples = ot.load_paper_style({"paper_id": paper["paper_id"], "samples": registry})["samples"]
    index = {}
    issues = []
    reports = []

    def issue(fid, code, field, want, got, **context):
        issues.append(dict(figure_id=fid, code=code, field=field, expected=want, actual=got, **context))

    def compare(fid, field, want, got, **context):
        if isinstance(want, (int, float)):
            if type(got) in (int, float) and math.isclose(want, got, abs_tol=0.01 if field == "width_mm" else 1e-6):
                return
        elif want == got:
            return
        issue(fid, "STYLE_MISMATCH", field, want, got, **context)

    def names_for(value):
        return {value.strip().casefold(), ot.clean_semantic_sample_name(value, True).strip().casefold()} - {""}

    for sid, sample in samples.items():
        if not all(sample.get(k) for k in ("color", "line_style", "marker_style")):
            raise ValueError(f"{sid}: require color, line_style and marker_style")
        for token in [sid, sample["canonical_name"], *sample["aliases"]]:
            for key in names_for(token):
                index.setdefault(key, set()).add(sid)
    for name, matches in sorted(index.items()):
        if len(matches) > 1:
            issue(None, "AMBIGUOUS_SAMPLE", name, "unique sample_id", sorted(matches))
    for sid, spec in paper["samples"].items():
        if sid in samples:
            for field in ("canonical_name", "color", "line_style", "marker_style"):
                if spec.get(field):
                    compare(None, field, samples[sid][field], spec[field], sample_id=sid)

    def identify(fid, name):
        matches = set().union(*(index.get(k, set()) for k in names_for(name)))
        if len(matches) != 1:
            issue(fid, "AMBIGUOUS_SAMPLE" if matches else "UNKNOWN_SAMPLE", "name",
                  "unique sample_id", name, candidates=sorted(matches))
            return None
        return next(iter(matches))

    def check_hash(fid, source, digest):
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-fA-F]{64}", digest):
            raise ValueError(f"Invalid SHA-256 for {source.name}")
        actual = tc.sha256_file(source)
        if actual != digest.lower():
            issue(fid, "SOURCE_DRIFT", "sha256", digest, actual, source=str(source))
        return actual

    for entry in figures:
        fid = entry["figure_id"]
        report = {"figure_id": fid, "page": entry.get("page"), "samples": []}
        reports.append(report)
        try:
            for key in ("page", "kind", "source", "style_preset"):
                if not isinstance(entry.get(key), str) or not entry[key].strip():
                    raise ValueError(f"Missing {key}")
            src = (root / entry["source"]).resolve()
            actual = check_hash(fid, src, entry["source_sha256"])
            report["source_sha256"] = actual
            tracked = set()
            for name, digest in entry.get("data_sha256", {}).items():
                data_path = (root / name).resolve()
                check_hash(fid, data_path, digest)
                tracked.add(data_path)
            if src.suffix.lower() == ".opju":
                report["evidence"] = "declared_snapshot"
                if not entry.get("snapshot"):
                    issue(fid, "NEEDS_SNAPSHOT", "snapshot", "hash-bound page snapshot", None)
                    continue
                evidence = read_paper_json(root / entry["snapshot"])
                if evidence["source_sha256"] != actual or evidence["page"] != entry["page"]:
                    issue(fid, "STALE_SNAPSHOT", "snapshot", [actual, entry["page"]],
                          [evidence["source_sha256"], evidence["page"]])
                    continue
            elif src.suffix.lower() == ".json":
                report["evidence"] = "compiled_config"
                evidence = compile_source(src, tracked)
            else:
                raise ValueError("Use a .json config with data.source, or .opju with snapshot")
            for field in ("kind", "page", "style_preset"):
                compare(fid, field, entry[field], evidence.get(field))
            compare(fid, "journal_spec", doc["journal_spec"], evidence.get("journal_spec"))
            report["style"] = evidence["style"]
            for key, value in expected.items():
                compare(fid, key, value, evidence["style"].get(key))
            if not evidence["series"]:
                raise ValueError("No auditable sample series")
            seen = set()
            for item in evidence["series"]:
                name = item.get("raw_name", item["name"])
                sid = identify(fid, name)
                if sid is None:
                    continue
                sample = samples[sid]
                loc = item.get("layer", entry["page"])
                context = dict(sample_id=sid, layer=loc)
                if (loc, sid) in seen:
                    issue(fid, "AMBIGUOUS_SAMPLE", "series", "one occurrence per layer", name, **context)
                seen.add((loc, sid))
                report["samples"].append(dict(item, sample_id=sid))
                compare(fid, "canonical_name", sample["canonical_name"], item["name"], **context)
                compare(fid, "color", sample["color"], item.get("color"), **context)
                if item.get("mark") not in ("bar_grouped_gradient", "bar_stacked", "bar_stacked_100pct"):
                    for key in ("line_style", "marker_style"):
                        compare(fid, key, sample[key], item.get(key), **context)
                    compare(fid, "line_width_pt", sample["line_width_pt"] or expected["curve_lw_pt"],
                            item.get("line_width_pt"), **context)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            issue(fid, "INVALID_SOURCE", "source", "readable and supported", str(exc))

    affected = [fid for fid in ids if any(i["figure_id"] == fid for i in issues)]
    summary = [f"{len(ids)} figures, {len(issues)} findings"]
    for i in issues:
        summary.append(f"{i['figure_id'] or 'registry'} {i['code']} {i.get('sample_id', '')} "
                       f"{i['field']}: {i['actual']} (expected {i['expected']})")
    return dict(status="review" if issues else "success", execution_mode="offline_audit",
                paper_id=paper["paper_id"], expected_style=expected, figures=reports,
                findings=issues, affected_figures=affected, summary="\n".join(summary))


def classify_finding(finding: Any) -> Tuple[str, str, str]:
    """
    Canonical finding schema classifier unifying legacy (`level: 'ERROR_X'|'WARN_X'|'INFO_X'`)
    and modern (`level: 'error'|'warning'|'info'`, `code: 'ERR_X'|'WARN_X'`) finding dicts.

    Returns `(severity, code, message)` where `severity` is `'error' | 'warning' | 'info'`.
    """
    if not isinstance(finding, Mapping):
        txt = str(finding or "").strip()
        if txt.startswith(("ERR_", "ERROR_")):
            return ("error", txt.split(":", 1)[0].strip(), txt)
        if txt.startswith("WARN_"):
            return ("warning", txt.split(":", 1)[0].strip(), txt)
        return ("info", "INFO_NOTE", txt)

    lvl_raw = str(finding.get("level") or "").strip()
    lvl_up = lvl_raw.upper()
    code_raw = str(finding.get("code") or "").strip()
    code_up = code_raw.upper()
    msg = str(finding.get("detail") or finding.get("message") or "").strip()

    if (
        lvl_up == "ERROR"
        or lvl_up.startswith(("ERROR_", "ERR_"))
        or code_up.startswith(("ERR_", "ERROR_"))
    ):
        eff_code = code_raw or (lvl_raw if lvl_up != "ERROR" else "ERR_SEMANTIC_VALIDATION")
        return ("error", eff_code, msg)

    if (
        lvl_up in ("WARN", "WARNING")
        or lvl_up.startswith("WARN_")
        or code_up.startswith("WARN_")
    ):
        eff_code = code_raw or (lvl_raw if lvl_up not in ("WARN", "WARNING") else "WARN_VALIDATION")
        return ("warning", eff_code, msg)

    eff_code = code_raw or lvl_raw or "INFO_VALIDATION"
    return ("info", eff_code, msg)


def audit_deconv_region(
    reg_name: str,
    fit_res: Dict[str, Any],
    reg_cfg: Dict[str, Any],
) -> List[Dict[str, str]]:
    """Run physical sanity checks (SNR, NRMSE, Center & FWHM bound-pinning) and store flags on fit_res."""
    findings: List[Dict[str, str]] = []
    flag_tags: List[str] = []

    dy_noise = float((fit_res["y_raw"][1:] - fit_res["y_raw"][:-1]).std() / 1.4142) if len(fit_res["y_raw"]) > 5 else 1.0
    net_max = float((fit_res["y_fit"] - fit_res["baseline"]).max())
    snr = net_max / max(dy_noise, 1e-9)
    fit_res["snr"] = round(snr, 2)

    if snr < 3.5:
        findings.append(
            {
                "level": "INFO_TRACE_SIGNAL",
                "region": reg_name,
                "detail": f"Low peak SNR ({snr:.1f} < 3.5): spectrum is near background/detection limit; treat fitted peak area as trace or absent.",
            }
        )
        flag_tags.append(f"TRACE_SIGNAL(SNR={snr:.1f})")
    elif fit_res["nrmse_pct"] > 3.8:
        findings.append(
            {
                "level": "WARN_HIGH_NRMSE",
                "region": reg_name,
                "detail": f"NRMSE = {fit_res['nrmse_pct']:.2f}% (> 3.8%): check baseline window or missing component.",
            }
        )
        flag_tags.append(f"HIGH_NRMSE({fit_res['nrmse_pct']:.2f}%)")

    cfg_by_name = {c["name"]: c for c in reg_cfg.get("components", [])}
    bound_hits_cen: List[str] = []
    bound_hits_fwhm: List[str] = []
    if snr >= 3.5:
        for m in fit_res["components"]:
            c_spec = cfg_by_name.get(m["name"])
            if not c_spec or m["area_pct"] < 0.2:
                continue
            c_lo, c_hi = float(c_spec["center_bounds"][0]), float(c_spec["center_bounds"][1])
            c_tol = max(0.015 * max(c_hi - c_lo, 0.05), 0.005)
            hit_side_c = "lower" if abs(m["center"] - c_lo) <= c_tol else ("upper" if abs(m["center"] - c_hi) <= c_tol else None)
            if hit_side_c:
                m_bound_str = f"{m['name']}@{hit_side_c}({m['center']:.2f})"
                bound_hits_cen.append(m_bound_str)
                findings.append(
                    {
                        "level": "WARN_CENTER_AT_BOUND",
                        "region": reg_name,
                        "detail": (
                            f"Component '{m['name']}' center pinned at {hit_side_c} bound "
                            f"({m['center']:.3f} in [{c_lo:.2f}, {c_hi:.2f}], area={m['area_pct']:.2f}%); "
                            "overlapped neighbor may distort area ratios."
                        ),
                    }
                )

            if m["area_pct"] >= 2.0:
                w_lo, w_hi = float(c_spec["fwhm_bounds"][0]), float(c_spec["fwhm_bounds"][1])
                w_tol = 0.015 * max(w_hi - w_lo, 0.05)
                if abs(m["fwhm"] - w_hi) <= w_tol:
                    bound_hits_fwhm.append(f"{m['name']}@upper({m['fwhm']:.2f})")
                    findings.append(
                        {
                            "level": "WARN_FWHM_UPPER_BOUND",
                            "region": reg_name,
                            "detail": f"Component '{m['name']}' hit upper FWHM bound ({m['fwhm']:.3f} vs {w_hi:.3f}); check if it is absorbing adjacent shoulder/background.",
                        }
                    )
                elif abs(m["fwhm"] - w_lo) <= w_tol:
                    bound_hits_fwhm.append(f"{m['name']}@lower({m['fwhm']:.2f})")
                    findings.append(
                        {
                            "level": "WARN_FWHM_LOWER_BOUND",
                            "region": reg_name,
                            "detail": f"Component '{m['name']}' hit lower FWHM bound ({m['fwhm']:.3f} vs {w_lo:.3f}).",
                        }
                    )

    if bound_hits_cen:
        flag_tags.append("CEN_BOUND:" + ",".join(bound_hits_cen))
    if bound_hits_fwhm:
        flag_tags.append("FWHM_BOUND:" + ",".join(bound_hits_fwhm))
    if "校正未确认" in str(fit_res.get("charge_anchor_note", "")):
        flag_tags.append("CHARGE_REF_UNCONFIRMED")

    fit_res["audit_flags"] = flag_tags
    fit_res["audit_summary"] = "; ".join(flag_tags) if flag_tags else "PASS"
    return findings


def audit_xps_inter_region_charging(
    regions_results: Dict[str, Dict[str, Any]],
    cross_check_cfg: Optional[Dict[str, Any]] = None,
    primary_anchor_cfg: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, str]]:
    """
    Cross-check inter-region BE separation ONLY when a domain-specific cross_check_anchor rule
    is supplied by the selected preset (prevents hardcoding system-specific chemical rules on unrelated materials).
    """
    findings: List[Dict[str, str]] = []
    if not cross_check_cfg:
        return findings

    ref_reg = (primary_anchor_cfg or {}).get("region", "C1s")
    ref_comp = (primary_anchor_cfg or {}).get("component", "C-C/C=C")
    tgt_reg = cross_check_cfg.get("region")
    tgt_comp = cross_check_cfg.get("component")
    if not tgt_reg or not tgt_comp or ref_reg not in regions_results or tgt_reg not in regions_results:
        return findings

    ref_map = {m["name"]: m for m in regions_results[ref_reg]["components"]}
    tgt_map = {m["name"]: m for m in regions_results[tgt_reg]["components"]}
    r_m = ref_map.get(ref_comp)
    t_m = tgt_map.get(tgt_comp)
    min_r = float(cross_check_cfg.get("min_cc_pct", 5.0))
    min_t = float(cross_check_cfg.get("min_target_pct", 8.0))
    exp_sep = float(cross_check_cfg.get("expected_separation_from_CC_eV", 400.2))
    tol = float(cross_check_cfg.get("tolerance_eV", 0.65))

    if r_m and t_m and r_m["area_pct"] >= min_r and t_m["area_pct"] >= min_t:
        delta_be = t_m["center"] - r_m["center"]
        if abs(delta_be - exp_sep) > tol:
            findings.append(
                {
                    "level": "WARN_DIFFERENTIAL_CHARGING",
                    "region": f"{ref_reg}+{tgt_reg}",
                    "detail": (
                        f"BE({tgt_reg} {tgt_comp}) - BE({ref_reg} {ref_comp}) = {delta_be:.2f} eV "
                        f"(expected {exp_sep:.1f} ± {tol:.2f} eV). Possible differential charging."
                    ),
                }
            )
    return findings


def audit_neware_mass(rate_items: List[Dict[str, Any]], capacity_basis: str) -> List[Dict[str, str]]:
    """Report missing active mass explicitly whenever any cell lacks mass_mg and cannot use mAh/g."""
    missing_names = [it.get("source_file") or it.get("name", "unknown") for it in rate_items if not it.get("has_active_mass")]
    if not missing_names:
        return []
    return [
        {
            "level": "WARN_MISSING_ACTIVE_MASS",
            "region": "Neware_Mass",
            "detail": (
                f"Active mass (mg) is missing for {len(missing_names)}/{len(rate_items)} series ({', '.join(missing_names)}). "
                f"Specific capacity (mAh/g) and specific energy (Wh/kg) cannot be computed without the mass denominator; "
                f"pipeline enforced '{capacity_basis}' basis (raw Capacity mAh / Energy mWh)."
            ),
        }
    ]


def verify_deliverable_files(paths_list: List[str]) -> List[Dict[str, str]]:
    """Verify generated .opju, .xlsx, .tif, .png, and .jpg deliverables exist and pass binary/structural checks."""
    issues: List[Dict[str, str]] = []
    for p_str in paths_list:
        if not p_str:
            continue
        p = Path(p_str)
        if not p.exists():
            issues.append({"level": "ERROR_MISSING_FILE", "file": str(p), "detail": "Expected output file does not exist."})
            continue
        sz = p.stat().st_size
        ext = p.suffix.lower()
        if sz == 0:
            issues.append({"level": "ERROR_EMPTY_FILE", "file": str(p), "detail": "Output file is 0 bytes."})
            continue

        if ext == ".opju":
            head = p.read_bytes()[:8]
            if not head.startswith(b"CPYUA") or sz < 512:
                issues.append({"level": "ERROR_INVALID_OPJU", "file": str(p), "detail": f"Invalid .opju header/size ({head!r}, {sz} B)."})
        elif ext == ".opj":
            head = p.read_bytes()[:8]
            if not head.startswith(b"CPY") or sz < 512:
                issues.append({"level": "ERROR_INVALID_OPJ", "file": str(p), "detail": f"Invalid .opj header/size ({head!r}, {sz} B)."})
        elif ext in (".png", ".tif", ".tiff", ".jpg", ".jpeg"):
            try:
                from PIL import Image
                with Image.open(p) as im:
                    im.verify()
                if ext == ".jpg" and "_preview" in p.name and sz > 180 * 1024:
                    issues.append({"level": "WARN_PREVIEW_LARGE", "file": str(p), "detail": f"QA preview is {sz//1024} KB (>180 KB)."})
            except Exception as exc:
                issues.append({"level": "ERROR_CORRUPT_IMAGE", "file": str(p), "detail": f"Image verification failed ({ext}): {exc}"})
        elif ext == ".pdf":
            head = p.read_bytes()[:8]
            if not head.startswith(b"%PDF-") or sz < 512:
                issues.append({"level": "ERROR_INVALID_PDF", "file": str(p), "detail": f"Invalid .pdf header/size ({head!r}, {sz} B)."})
        elif ext == ".xlsx":
            try:
                import openpyxl
                wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
                n_sheets = len(wb.sheetnames)
                wb.close()
                if n_sheets == 0:
                    issues.append({"level": "ERROR_INVALID_XLSX", "file": str(p), "detail": "Workbook contains 0 sheets."})
            except Exception as exc:
                issues.append({"level": "ERROR_CORRUPT_XLSX", "file": str(p), "detail": f"Excel workbook verification failed: {exc}"})
    return issues


_ERROR_BAR_TOKEN_RE = re.compile(
    r"(?:\bSD\b|\bSEM\b|S\.D\.|S\.E\.M\.|\b95%\s*CI\b|\bCI95\b|\bCI\b|\bIQR\b|\bSE\b)",
    re.IGNORECASE,
)


def audit_statistical_rigor(fig_spec_or_report: Any) -> List[Dict[str, str]]:
    """
    Audit cross-discipline statistical reporting rigor on a `FigureSpec` (or its dict)
    or a standalone `stat_engine.run_group_comparisons` report dictionary:
      1. Small-sample (`n < 5`) pure bar charts without individual replicate dot overlay.
      2. Plotted error bars without explicit error-bar type declaration (`SD`, `SEM`, `95% CI`).
      3. Multiple pairwise comparisons (`>= 2` tests) without multiplicity adjustment.
    """
    findings: List[Dict[str, str]] = []
    if fig_spec_or_report is None:
        return findings

    if hasattr(fig_spec_or_report, "to_dict") and callable(fig_spec_or_report.to_dict):
        obj: Dict[str, Any] = fig_spec_or_report.to_dict()
    elif isinstance(fig_spec_or_report, dict):
        obj = fig_spec_or_report
    else:
        return findings

    is_figure = "panels" in obj and isinstance(obj.get("panels"), list)
    fig_meta: Dict[str, Any] = obj.get("meta") if isinstance(obj.get("meta"), dict) else {}
    stat_reports: List[Dict[str, Any]] = []

    if not is_figure and ("comparisons" in obj or "summary" in obj):
        stat_reports.append(obj)
        # Standalone report check for pure-bar hint if supplied
        summary_rows = obj.get("summary") or []
        small_grps = [
            f"{r.get('group', '?')} (n={r.get('n')})"
            for r in summary_rows
            if isinstance(r, dict) and r.get("n") is not None and 0 < int(r["n"]) < 5
        ]
        mark_hint = str(obj.get("mark") or obj.get("chart_mark") or "").strip().lower()
        if small_grps and mark_hint in ("bar", "bar_grouped_gradient", "bar_stacked", "pure_bar"):
            findings.append(
                {
                    "level": "WARN_SMALL_SAMPLE_BAR_NO_DOTS",
                    "region": "Statistical_Rigor",
                    "detail": (
                        f"Small sample size detected ({', '.join(small_grps)}) on a pure bar chart without replicate dots; "
                        "use 'stat_bar_dot_sig' (mark='bar_dot_error') to overlay individual data points."
                    ),
                }
            )
    else:
        if isinstance(fig_meta.get("stat_report"), dict):
            stat_reports.append(fig_meta["stat_report"])

        pure_bar_marks = {"bar_grouped_gradient", "bar_stacked", "bar_stacked_100pct"}
        dot_capable_marks = {"bar_dot_error", "violin_box", "stat_distribution", "stat_box_jitter", "scatter", "line_scatter"}

        for p_idx, panel in enumerate(obj.get("panels", [])):
            if not isinstance(panel, dict):
                continue
            pid = str(panel.get("panel_id") or f"panel_{p_idx + 1}")
            p_meta = panel.get("meta") if isinstance(panel.get("meta"), dict) else {}
            if isinstance(p_meta.get("stat_report"), dict) and p_meta["stat_report"] not in stat_reports:
                stat_reports.append(p_meta["stat_report"])

            layers = panel.get("layers") or []
            marks_in_panel = {str(ly.get("mark", "")).lower() for ly in layers if isinstance(ly, dict)}
            has_pure_bar = bool(marks_in_panel & pure_bar_marks)
            has_dot_overlay = bool(marks_in_panel & dot_capable_marks)

            # Collect group sample sizes from series metadata or attached stat_report
            small_sample_labels: List[str] = []
            p_stat = p_meta.get("stat_report") if isinstance(p_meta.get("stat_report"), dict) else fig_meta.get("stat_report")
            if isinstance(p_stat, dict):
                for s_row in p_stat.get("summary") or []:
                    if isinstance(s_row, dict) and s_row.get("n") is not None and 0 < int(s_row["n"]) < 5:
                        small_sample_labels.append(f"{s_row.get('group', '?')} (n={int(s_row['n'])})")

            has_error_bars = False
            declared_err_type = bool(
                fig_meta.get("error_bar_type")
                or fig_meta.get("error_type")
                or p_meta.get("error_bar_type")
                or p_meta.get("error_type")
            )

            y1_lbl = str((panel.get("y1_axis") or {}).get("label") or "")
            y2_lbl = str((panel.get("y2_axis") or {}).get("label") or "")
            notes_blob = " ".join(str(x) for x in (obj.get("audit_notes") or []))
            if _ERROR_BAR_TOKEN_RE.search(f"{y1_lbl} {y2_lbl} {notes_blob}"):
                declared_err_type = True

            for ly in layers:
                if not isinstance(ly, dict):
                    continue
                ly_mark = str(ly.get("mark", "")).lower()
                st_ov = ly.get("style_overrides") if isinstance(ly.get("style_overrides"), dict) else {}
                if st_ov.get("error_type") or st_ov.get("error_bar_type"):
                    declared_err_type = True

                for s in ly.get("series") or []:
                    if not isinstance(s, dict):
                        continue
                    s_meta = s.get("meta") if isinstance(s.get("meta"), dict) else {}
                    if s_meta.get("error_type") or s_meta.get("error_bar_type"):
                        declared_err_type = True

                    y_err = s.get("y_err")
                    if isinstance(y_err, list) and any(isinstance(v, (int, float)) and abs(float(v)) > 0.0 for v in y_err):
                        has_error_bars = True
                    elif ly_mark == "bar_dot_error" and y_err is not None:
                        has_error_bars = True

                    n_val: Optional[int] = None
                    if s_meta.get("n") is not None:
                        try:
                            n_val = int(s_meta["n"])
                        except (TypeError, ValueError):
                            n_val = None
                    elif isinstance(s_meta.get("raw_points"), list):
                        n_val = len(s_meta["raw_points"])
                    if n_val is not None and 0 < n_val < 5:
                        lbl = f"{s.get('name', 'series')} (n={n_val})"
                        if lbl not in small_sample_labels:
                            small_sample_labels.append(lbl)
                    if isinstance(s_meta.get("group_ns"), list):
                        for g_idx, gn in enumerate(s_meta["group_ns"]):
                            try:
                                gni = int(gn)
                            except (TypeError, ValueError):
                                continue
                            if 0 < gni < 5:
                                small_sample_labels.append(f"group_{g_idx + 1} (n={gni})")

            if has_pure_bar and not has_dot_overlay and small_sample_labels:
                findings.append(
                    {
                        "level": "WARN_SMALL_SAMPLE_BAR_NO_DOTS",
                        "region": pid,
                        "detail": (
                            f"Small sample size ({', '.join(small_sample_labels)}) plotted as pure bars without individual "
                            "replicate points; journals (Nature/Cell/PLOS) require dot-overlaid bars ('stat_bar_dot_sig')."
                        ),
                    }
                )

            if has_error_bars and not declared_err_type:
                findings.append(
                    {
                        "level": "WARN_UNDECLARED_ERROR_BAR_TYPE",
                        "region": pid,
                        "detail": (
                            "Error bars are present without an explicit definition (SD, SEM, or 95% CI); "
                            "declare `error_bar` in config/metadata or state `(mean ± SD)` in the axis/caption."
                        ),
                    }
                )

    # Check multiple-comparison adjustment across all collected stat reports
    builtin_posthoc_tokens = ("tukey", "dunnett", "games-howell", "games_howell", "scheffe", "sidak")
    for rep in stat_reports:
        comps = rep.get("comparisons") or []
        if len(comps) >= 2:
            p_adj_method = str(rep.get("p_adjust_method") or "").strip().lower()
            all_builtin_posthoc = all(
                any(tok in str(c.get("test", "")).lower() for tok in builtin_posthoc_tokens)
                for c in comps
                if isinstance(c, dict)
            )
            if p_adj_method in ("", "none", "unadjusted", "raw") and not all_builtin_posthoc:
                findings.append(
                    {
                        "level": "WARN_UNADJUSTED_MULTIPLE_COMPARISONS",
                        "region": "Statistical_Rigor",
                        "detail": (
                            f"{len(comps)} pairwise hypothesis tests were evaluated without multiple-comparison "
                            f"correction (p_adjust_method={p_adj_method or 'none'!r}); use 'fdr_bh', 'holm', 'bonferroni', or Tukey HSD."
                        ),
                    }
                )

    return findings


def audit_survival_and_roc(payload: Any) -> List[Dict[str, str]]:
    """
    Audit clinical survival (Kaplan-Meier) and diagnostic ROC/PR payloads for statistical pitfalls:
      1. Censored-only KM arm (0 observed events -> undefined median survival & singular HR).
      2. Underpowered KM arm (< 5 total events -> unstable Greenwood log-log CI & Log-Rank approximation).
      3. Negative survival times in raw KM arm inputs.
      4. ROC single-class degeneracy (all y_true == 0 or all y_true == 1 -> undefined TPR/FPR).
      5. Small minority-class sample count (< 5 positive or negative cases) in ROC evaluation.
    """
    import numpy as np

    findings: List[Dict[str, str]] = []
    if payload is None:
        return findings

    if hasattr(payload, "to_dict") and callable(payload.to_dict):
        obj: Dict[str, Any] = payload.to_dict()
    elif isinstance(payload, dict):
        obj = payload
    else:
        return findings

    km_arms = obj.get("arms") or obj.get("groups") or []
    if isinstance(km_arms, list):
        for idx, arm in enumerate(km_arms):
            if not isinstance(arm, dict):
                continue
            has_km_keys = ("event" in arm) or ("n_events" in arm) or ("censored_time" in arm)
            if not has_km_keys:
                continue
            arm_name = str(arm.get("name") or f"Arm_{idx + 1}")

            if arm.get("time") is not None and "event" in arm:
                t_arr = np.asarray(arm["time"], dtype=float).ravel()
                t_fin = t_arr[np.isfinite(t_arr)]
                if t_fin.size > 0 and np.any(t_fin < 0.0):
                    findings.append(
                        {
                            "level": "ERROR_KM_NEGATIVE_TIME",
                            "region": arm_name,
                            "detail": f"Survival arm '{arm_name}' contains negative follow-up time(s).",
                        }
                    )

            n_events: Optional[int] = None
            if arm.get("n_events") is not None:
                n_events = int(arm["n_events"])
            elif arm.get("event") is not None:
                ev_arr = np.asarray(arm["event"], dtype=float).ravel()
                ev_fin = ev_arr[np.isfinite(ev_arr)]
                n_events = int(np.sum(ev_fin == 1.0))

            if n_events is not None:
                if n_events == 0:
                    findings.append(
                        {
                            "level": "ERROR_KM_CENSORED_ONLY_ARM",
                            "region": arm_name,
                            "detail": (
                                f"Kaplan-Meier arm '{arm_name}' has 0 observed events (100% right-censored); "
                                "median survival and Pike hazard ratio are undefined."
                            ),
                        }
                    )
                elif 0 < n_events < 5:
                    findings.append(
                        {
                            "level": "WARN_KM_LOW_EVENTS",
                            "region": arm_name,
                            "detail": (
                                f"Kaplan-Meier arm '{arm_name}' has only {n_events} observed event(s) (< 5); "
                                "Greenwood 95% CIs and asymptotic Mantel-Cox Log-Rank p-values have low power."
                            ),
                        }
                    )

    roc_items: List[Dict[str, Any]] = []
    if isinstance(obj.get("models"), list):
        roc_items.extend(it for it in obj["models"] if isinstance(it, dict))
    if isinstance(obj.get("curves"), list):
        roc_items.extend(it for it in obj["curves"] if isinstance(it, dict))
    if "y_true" in obj and ("y_score" in obj or "fpr" in obj):
        roc_items.append(obj)

    for idx, mdl in enumerate(roc_items):
        mdl_name = str(mdl.get("name") or f"Model_{idx + 1}")
        n_pos: Optional[int] = None
        n_neg: Optional[int] = None

        if mdl.get("y_true") is not None:
            yt = np.asarray(mdl["y_true"], dtype=float).ravel()
            yt_fin = yt[np.isfinite(yt)]
            n_pos = int(np.sum(yt_fin == 1.0))
            n_neg = int(np.sum(yt_fin == 0.0))
            uniq = np.unique(yt_fin)
            if uniq.size < 2 or n_pos == 0 or n_neg == 0:
                findings.append(
                    {
                        "level": "ERROR_ROC_SINGLE_CLASS",
                        "region": mdl_name,
                        "detail": (
                            f"ROC model '{mdl_name}' exhibits single-class degeneracy "
                            f"(n_pos={n_pos}, n_neg={n_neg}); both positive and negative cases are required."
                        ),
                    }
                )
                continue
        elif mdl.get("n_pos") is not None and mdl.get("n_neg") is not None:
            n_pos = int(mdl["n_pos"])
            n_neg = int(mdl["n_neg"])
            if n_pos <= 0 or n_neg <= 0:
                findings.append(
                    {
                        "level": "ERROR_ROC_SINGLE_CLASS",
                        "region": mdl_name,
                        "detail": (
                            f"ROC model '{mdl_name}' has non-positive class count "
                            f"(n_pos={n_pos}, n_neg={n_neg}); ROC curve is degenerate."
                        ),
                    }
                )
                continue

        if n_pos is not None and n_neg is not None and min(n_pos, n_neg) < 5:
            findings.append(
                {
                    "level": "WARN_ROC_SMALL_CLASS_COUNT",
                    "region": mdl_name,
                    "detail": (
                        f"ROC model '{mdl_name}' has < 5 samples in minority class "
                        f"(n_pos={n_pos}, n_neg={n_neg}); Hanley-McNeil analytic CI may be coarse."
                    ),
                }
            )

    return findings


def audit_figure_axes(fig_spec_or_dict: Any) -> List[Dict[str, str]]:
    """
    Audit FigureSpec panels against the 6 empirical axis rules, log10 monotonicity,
    and dynamic series/legend label hygiene (no empty placeholders or duplicated series labels).
    """
    findings: List[Dict[str, str]] = []
    if fig_spec_or_dict is None:
        return findings

    if hasattr(fig_spec_or_dict, "to_dict") and callable(fig_spec_or_dict.to_dict):
        obj: Dict[str, Any] = fig_spec_or_dict.to_dict()
    elif isinstance(fig_spec_or_dict, dict):
        obj = fig_spec_or_dict
    else:
        return findings

    panels = obj.get("panels") or []
    for p_idx, pnl in enumerate(panels):
        if not isinstance(pnl, dict):
            continue
        pid = str(pnl.get("panel_id") or f"panel_{p_idx + 1}")
        layers = [ly for ly in (pnl.get("layers") or []) if isinstance(ly, dict)]
        leg_style = str(pnl.get("legend_style") or "corner_upper_left").strip().lower()
        has_top_leg = leg_style not in ("none", "above_frame", "outside_right")
        has_100 = any(str(ly.get("mark") or "") == "bar_stacked_100pct" for ly in layers)

        for ax_key in ("x_axis", "y1_axis", "y2_axis"):
            ax = pnl.get(ax_key)
            if not isinstance(ax, dict):
                continue
            sc = str(ax.get("scale") or "linear").strip().lower()
            if sc == "log":
                sc = "log10"
            inv = bool(ax.get("invert", False))
            lims = ax.get("limits")
            step = ax.get("major_step")
            ax_kind = str(ax.get("axis_kind") or "quantitative").strip().lower()
            is_cat = ax_kind == "categorical"
            y_filter = "y2" if ax_key == "y2_axis" else "y1"
            ax_is_100 = has_100 and ax_key in ("y1_axis", "y2_axis") and any(
                str(ly.get("mark") or "") == "bar_stacked_100pct" and str(ly.get("y_axis") or "y1") == y_filter
                for ly in layers
            )

            if isinstance(lims, (list, tuple)) and len(lims) == 2:
                lo_raw, hi_raw = float(lims[0]), float(lims[1])
                if sc == "log10":
                    for msg in ot.audit_axis_range(lo_raw, hi_raw, 1.0, scale="log10", invert=inv):
                        findings.append({"level": "WARN_AXIS_AUDIT", "region": f"{pid}.{ax_key}", "detail": msg})
                elif step is not None or ax_is_100:
                    ax_from, ax_to = (max(lo_raw, hi_raw), min(lo_raw, hi_raw)) if inv else (lo_raw, hi_raw)
                    inc_eff = float(step) if step is not None else (20.0 if ax_is_100 else 1.0)
                    d_vals: List[float] = []
                    for ly in layers:
                        if ax_key != "x_axis" and str(ly.get("y_axis") or "y1") != y_filter:
                            continue
                        for s in (ly.get("series") or []):
                            if not isinstance(s, dict):
                                continue
                            seq = s.get("x") if ax_key == "x_axis" else s.get("y")
                            if isinstance(seq, (list, tuple)):
                                for v in seq:
                                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                                        d_vals.append(float(v))
                    d_min = min(d_vals) if d_vals else None
                    d_max = max(d_vals) if d_vals else None
                    for msg in ot.audit_axis_range(
                        ax_from,
                        ax_to,
                        inc_eff,
                        d_min,
                        d_max,
                        scale="linear",
                        is_categorical=is_cat,
                        is_100pct_stacked=ax_is_100,
                        has_top_legend=has_top_leg,
                    ):
                        findings.append({"level": "WARN_AXIS_AUDIT", "region": f"{pid}.{ax_key}", "detail": msg})

        for ly in layers:
            ly_id = str(ly.get("layer_id") or ly.get("mark") or "layer")
            series_list = [s for s in (ly.get("series") or []) if isinstance(s, dict)]
            if len(series_list) >= 2:
                seen_names: Dict[str, int] = {}
                seen_roles_by_name: Dict[str, List[str]] = {}
                seen_buckets_by_name: Dict[str, set[str]] = {}
                exp_roles = {"raw", "experimental", "exp", "data", "measured", "scatter", "exp_scatter"}
                fit_roles = {"fit", "fitted", "model", "trend", "baseline", "fit_line"}
                band_roles = {"ci", "ci_band", "envelope", "band", "ribbon", "uncertainty"}

                def _role_bucket(r: str) -> str:
                    if r in exp_roles:
                        return "exp"
                    if r in fit_roles:
                        return "fit"
                    if r in band_roles:
                        return "band"
                    return ""

                for s_idx, s in enumerate(series_list):
                    nm = str(s.get("name") or "").strip()
                    if not nm or nm.upper() in ("TODO", "TBD", "PLACEHOLDER"):
                        findings.append(
                            {
                                "level": "WARN_SERIES_LABEL_HYGIENE",
                                "region": f"{pid}.{ly_id}[{s_idx}]",
                                "detail": f"Series #{s_idx + 1} has empty or placeholder legend name {nm!r}; bind labels dynamically from data.",
                            }
                        )
                    else:
                        role_raw = str(s.get("role") or "").strip().lower()
                        lstyle = str(s.get("line_style") or "solid").strip().lower()
                        mstyle = str(s.get("marker_style") or "none").strip().lower()
                        meta = s.get("meta") if isinstance(s.get("meta"), dict) else {}
                        if not role_raw:
                            if meta.get("is_fit") or str(meta.get("legend_role") or "").strip().lower() in ("fit", "model"):
                                role_raw = "fit"
                            elif str(meta.get("legend_role") or "").strip().lower() in ("ci", "ci_band", "envelope", "band"):
                                role_raw = "ci_band"
                            elif mstyle != "none" and lstyle == "none":
                                role_raw = "exp_scatter"
                            elif lstyle != "none" and mstyle == "none":
                                role_raw = "fit_line"
                        bucket = _role_bucket(role_raw)
                        prev_idx = seen_names.get(nm)
                        if prev_idx is not None:
                            prev_roles = seen_roles_by_name.get(nm, [])
                            prev_buckets = seen_buckets_by_name.get(nm, set())
                            is_comp_role = (
                                (bool(bucket) and bucket not in prev_buckets and bool(prev_buckets))
                                or (
                                    bool(role_raw)
                                    and bool(meta.get("legend_group") or meta.get("suppress_legend"))
                                    and role_raw not in prev_roles
                                )
                            )
                            if not is_comp_role:
                                findings.append(
                                    {
                                        "level": "WARN_DUPLICATE_SERIES_LABEL",
                                        "region": f"{pid}.{ly_id}",
                                        "detail": f"Duplicate legend label {nm!r} across series #{prev_idx + 1} and #{s_idx + 1}; ensure dynamic per-series naming.",
                                    }
                                )
                            seen_roles_by_name[nm].append(role_raw)
                            if bucket:
                                seen_buckets_by_name[nm].add(bucket)
                        else:
                            seen_names[nm] = s_idx
                            seen_roles_by_name[nm] = [role_raw]
                            seen_buckets_by_name[nm] = {bucket} if bucket else set()

    return findings


def validate_plot_data_contract(
    cfg_or_fig: Any,
    fig_spec_or_dict: Any = None,
) -> List[Dict[str, str]]:
    """
    Read-only, mark-aware validation of lightweight `data` contract metadata and
    compiled `FigureSpec` series shapes/types/bounds. Never mutates input coordinates.
    """
    findings: List[Dict[str, str]] = []

    def _to_obj(x: Any) -> Any:
        if x is None:
            return None
        if hasattr(x, "to_dict") and callable(x.to_dict):
            return x.to_dict()
        return x if isinstance(x, dict) else None

    if fig_spec_or_dict is None:
        raw_obj = _to_obj(cfg_or_fig)
        if isinstance(raw_obj, dict) and "panels" in raw_obj:
            cfg_obj: Dict[str, Any] = raw_obj
            fig_obj: Optional[Dict[str, Any]] = raw_obj
        else:
            cfg_obj = cfg_or_fig if isinstance(cfg_or_fig, dict) else {}
            fig_obj = None
    else:
        cfg_obj = cfg_or_fig if isinstance(cfg_or_fig, dict) else {}
        fig_obj = _to_obj(fig_spec_or_dict)

    data_blk = cfg_obj.get("data")
    if isinstance(data_blk, dict):
        src = data_blk.get("source")
        has_inline = bool(cfg_obj.get("series") or cfg_obj.get("panels"))
        if not src and not has_inline:
            findings.append(
                {
                    "level": "WARN_CONTRACT_FIELD_MISSING",
                    "region": "data.source",
                    "detail": "Data contract block is missing `source` file path and no inline `series`/`panels` were provided.",
                }
            )
        for req_k in ("x", "y"):
            if data_blk.get(req_k) is None and not has_inline:
                findings.append(
                    {
                        "level": "WARN_CONTRACT_FIELD_MISSING",
                        "region": f"data.{req_k}",
                        "detail": f"Data contract is missing required column mapping `{req_k}`.",
                    }
                )
        if data_blk.get("y_error") is not None and not str(data_blk.get("error_type") or "").strip():
            findings.append(
                {
                    "level": "WARN_CONTRACT_ERROR_TYPE_MISSING",
                    "region": "data.error_type",
                    "detail": "`data.y_error` is specified without `data.error_type` (declare 'sd', 'sem', 'ci95', or 'custom').",
                }
            )
        for bad_flag in ("auto_sort", "auto_smooth", "auto_interpolate", "auto_drop_outliers", "auto_normalize"):
            if bool(data_blk.get(bad_flag, False)):
                findings.append(
                    {
                        "level": "WARN_CONTRACT_SILENT_TRANSFORM",
                        "region": f"data.{bad_flag}",
                        "detail": f"Silent transform flag `{bad_flag}=True` in data contract is disallowed; perform explicit data prep before plotting.",
                    }
                )

    if not isinstance(fig_obj, dict):
        return findings

    def _is_num(v: Any) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    def _count_nonfinite(seq: Any) -> int:
        if not isinstance(seq, (list, tuple)):
            return 0
        return sum(1 for v in seq if _is_num(v) and not math.isfinite(float(v)))

    panels = fig_obj.get("panels") or []
    for p_idx, pnl in enumerate(panels):
        if not isinstance(pnl, dict):
            continue
        pid = str(pnl.get("panel_id") or f"panel_{p_idx + 1}")
        x_scale = str((pnl.get("x_axis") or {}).get("scale") or "linear").strip().lower()
        y1_scale = str((pnl.get("y1_axis") or {}).get("scale") or "linear").strip().lower()
        y2_scale = str((pnl.get("y2_axis") or {}).get("scale") or "linear").strip().lower()

        for l_idx, ly in enumerate(pnl.get("layers") or []):
            if not isinstance(ly, dict):
                continue
            mark = str(ly.get("mark") or "line_scatter").strip().lower()
            ly_id = str(ly.get("layer_id") or f"{mark}_{l_idx + 1}")
            y_axis_name = str(ly.get("y_axis") or "y1").strip().lower()
            y_scale = y2_scale if y_axis_name == "y2" else y1_scale

            for s_idx, s in enumerate(ly.get("series") or []):
                if not isinstance(s, dict):
                    continue
                sname = str(s.get("name") or f"series_{s_idx + 1}")
                sreg = f"{pid}.{ly_id}[{sname}]"

                mz = s.get("matrix_z")
                if mz is not None or mark in ("contour_pseudocolor", "heatmap", "matrix_heatmap", "surface_4d", "waterfall_3d"):
                    if not isinstance(mz, (list, tuple)) or len(mz) == 0 or not isinstance(mz[0], (list, tuple)):
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_EMPTY_MATRIX",
                                "region": sreg,
                                "detail": f"Matrix mark `{mark}` requires a non-empty 2D `matrix_z` grid.",
                            }
                        )
                        continue
                    ny = len(mz)
                    nx = len(mz[0])
                    if any(not isinstance(row, (list, tuple)) or len(row) != nx for row in mz):
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_RAGGED_MATRIX",
                                "region": sreg,
                                "detail": f"`matrix_z` rows must have uniform length {nx}.",
                            }
                        )
                    mx = s.get("matrix_x")
                    my = s.get("matrix_y")
                    if isinstance(mx, (list, tuple)) and len(mx) != nx:
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_LENGTH_MISMATCH",
                                "region": sreg,
                                "detail": f"len(matrix_x)={len(mx)} != matrix_z cols={nx}.",
                            }
                        )
                    if isinstance(my, (list, tuple)) and len(my) != ny:
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_LENGTH_MISMATCH",
                                "region": sreg,
                                "detail": f"len(matrix_y)={len(my)} != matrix_z rows={ny}.",
                            }
                        )
                    bad_z = sum(_count_nonfinite(row) for row in mz if isinstance(row, (list, tuple)))
                    if bad_z > 0:
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_NONFINITE",
                                "region": sreg,
                                "detail": f"Matrix `{sname}` contains {bad_z} non-finite cells.",
                            }
                        )
                    continue

                xs = s.get("x")
                ys = s.get("y") if s.get("y") is not None else s.get("values")
                y_err = s.get("y_err")
                y_low = s.get("y_low")
                y_high = s.get("y_high")

                if isinstance(ys, (list, tuple)):
                    if len(ys) == 0:
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_EMPTY_SERIES",
                                "region": sreg,
                                "detail": f"Series `{sname}` has empty `y` array.",
                            }
                        )
                    if mark in (
                        "stat_distribution",
                        "violin_box",
                        "bar_dot_error",
                        "stat_box_jitter",
                        "box",
                        "violin",
                        "box_dot",
                        "stat_violin_raincloud",
                    ):
                        s_meta = s.get("meta") if isinstance(s.get("meta"), dict) else {}
                        raw_pts = s_meta.get("raw_points")
                        if isinstance(raw_pts, (list, tuple)):
                            fin_n = sum(1 for v in raw_pts if _is_num(v) and math.isfinite(float(v)))
                        elif _is_num(s_meta.get("n")) and math.isfinite(float(s_meta["n"])):
                            fin_n = int(s_meta["n"])
                        else:
                            fin_n = sum(1 for v in ys if _is_num(v) and math.isfinite(float(v)))
                        if fin_n < 3:
                            findings.append(
                                {
                                    "level": "WARN_CONTRACT_SMALL_DISTRIBUTION_N",
                                    "region": sreg,
                                    "detail": f"Distribution mark `{mark}` has only {fin_n} finite points (< 3).",
                                }
                            )
                    if isinstance(xs, (list, tuple)) and len(xs) != len(ys):
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_LENGTH_MISMATCH",
                                "region": sreg,
                                "detail": f"len(x)={len(xs)} != len(y)={len(ys)}.",
                            }
                        )
                    if isinstance(y_err, (list, tuple)) and len(y_err) != len(ys):
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_LENGTH_MISMATCH",
                                "region": sreg,
                                "detail": f"len(y_err)={len(y_err)} != len(y)={len(ys)}.",
                            }
                        )

                for arr_name, arr in (("x", xs), ("y", ys), ("y_err", y_err), ("y_low", y_low), ("y_high", y_high)):
                    nf = _count_nonfinite(arr)
                    if nf > 0:
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_NONFINITE",
                                "region": sreg,
                                "detail": f"Series `{sname}` has {nf} non-finite entries in `{arr_name}`.",
                            }
                        )

                if isinstance(y_err, (list, tuple)):
                    neg_err = sum(1 for v in y_err if _is_num(v) and float(v) < 0.0)
                    if neg_err > 0:
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_NEGATIVE_ERROR",
                                "region": sreg,
                                "detail": f"Series `{sname}` has {neg_err} negative `y_err` entries.",
                            }
                        )

                if isinstance(y_low, (list, tuple)) and isinstance(y_high, (list, tuple)) and len(y_low) == len(y_high):
                    inv_env = sum(
                        1
                        for lo, hi in zip(y_low, y_high)
                        if _is_num(lo) and _is_num(hi) and math.isfinite(float(lo)) and math.isfinite(float(hi)) and float(lo) > float(hi)
                    )
                    if inv_env > 0:
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_ENVELOPE_INVERTED",
                                "region": sreg,
                                "detail": f"Band envelope has {inv_env} points with `y_low > y_high`.",
                            }
                        )

                if x_scale in ("log", "log10") and isinstance(xs, (list, tuple)):
                    nonpos_x = sum(1 for v in xs if _is_num(v) and float(v) <= 0.0)
                    if nonpos_x > 0:
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_LOG_NONPOSITIVE",
                                "region": sreg,
                                "detail": f"Log10 x-axis has {nonpos_x} non-positive x values (<= 0).",
                            }
                        )
                if y_scale in ("log", "log10") and isinstance(ys, (list, tuple)):
                    nonpos_y = sum(1 for v in ys if _is_num(v) and float(v) <= 0.0)
                    if nonpos_y > 0:
                        findings.append(
                            {
                                "level": "WARN_CONTRACT_LOG_NONPOSITIVE",
                                "region": sreg,
                                "detail": f"Log10 {y_axis_name}-axis has {nonpos_y} non-positive y values (<= 0).",
                            }
                        )

    return findings


# Targeted grammar typo table: `{misspelled_key: canonical hint}` per JSON scope. Each entry is a key the
# compiler silently ignores (verified per scope); deliberately NOT a generic dataclass-field walker.
_GRAMMAR_DATA_TYPO_KEYS: Dict[str, Tuple[str, str]] = {
    "file": ("source", "use `data.source` (the `data` contract loader reads only `source`)"),
    "input_file": ("source", "use `data.source` (the `data` contract loader reads only `source`)"),
    "path": ("source", "use `data.source` (the `data` contract loader reads only `source`)"),
    "csv": ("source", "use `data.source` (the `data` contract loader reads only `source`)"),
    "yerr": ("y_error", "use `data.y_error` (error column name) plus `data.error_type`"),
    "err": ("y_error", "use `data.y_error` (error column name) plus `data.error_type`"),
    "error": ("y_error", "use `data.y_error` (error column name) plus `data.error_type`"),
    "y_err": ("y_error", "use `data.y_error` (error column name) plus `data.error_type`"),
    "y_err_low": ("y_error", "the `data` contract supports symmetric `y_error` only; use `layers[].series[].y_low`/`y_high` for asymmetric bands"),
    "y_err_high": ("y_error", "the `data` contract supports symmetric `y_error` only; use `layers[].series[].y_low`/`y_high` for asymmetric bands"),
    "ci_low": ("y_error", "the `data` contract supports symmetric `y_error` only; use `layers[].series[].y_low`/`y_high` for asymmetric bands"),
    "ci_high": ("y_error", "the `data` contract supports symmetric `y_error` only; use `layers[].series[].y_low`/`y_high` for asymmetric bands"),
    "xlabel": ("x_unit", "use `data.x` (column name) with `data.x_unit`; the axis title derives from them"),
    "ylabel": ("y_unit", "use `data.y` (column name) with `data.y_unit`; the axis title derives from them"),
}
_GRAMMAR_AXIS_TYPO_KEYS: Dict[str, Tuple[str, str]] = {
    "lims": ("limits", "use `limits: [lo, hi]`"),
    "lim": ("limits", "use `limits: [lo, hi]`"),
    "range": ("limits", "use `limits: [lo, hi]`"),
    "bounds": ("limits", "use `limits: [lo, hi]`"),
    "title": ("label", "use `label` for the axis title"),
    "log": ("scale", "use `scale: \"log10\"`"),
}
_GRAMMAR_LAYER_TYPO_KEYS: Dict[str, Tuple[str, str]] = {
    "errorbar": ("", "put per-point errors in `series[].y_err`"),
    "error_bars": ("", "put per-point errors in `series[].y_err`"),
    "yerr": ("", "put per-point errors in `series[].y_err`"),
}
_GRAMMAR_SERIES_TYPO_KEYS: Dict[str, Tuple[str, str]] = {
    "yerr": ("y_err", "use `y_err`"),
    "y_error": ("y_err", "use `y_err` (`y_error` is the `data` contract column key)"),
    "error": ("y_err", "use `y_err`"),
}


def audit_grammar_config_key_typos(cfg: Any) -> List[Dict[str, str]]:
    """Path-aware `WARN_CONFIG_UNKNOWN_KEY` findings for known misspellings the grammar compiler silently drops.

    Scopes: `data` contract block, `panels[].x_axis|y1_axis|y2_axis` (and a stray panel-level `y_axis`
    dict), `panels[].layers[]`, and `panels[].layers[].series[]` of layer-built panels. A typo is reported
    only when its canonical key is absent from the same dict.
    """
    findings: List[Dict[str, str]] = []
    if not isinstance(cfg, Mapping):
        return findings

    def _scan(node: Any, path: str, table: Mapping[str, Tuple[str, str]]) -> None:
        if not isinstance(node, Mapping):
            return
        for bad_k, (canon_k, hint) in table.items():
            if bad_k in node and not (canon_k and canon_k in node):
                findings.append(
                    {
                        "level": "WARN_CONFIG_UNKNOWN_KEY",
                        "region": f"{path}.{bad_k}",
                        "detail": f"Key `{path}.{bad_k}` is ignored by the grammar compiler; {hint}.",
                    }
                )

    _scan(cfg.get("data"), "data", _GRAMMAR_DATA_TYPO_KEYS)
    panels = cfg.get("panels")
    if not isinstance(panels, list):
        return findings
    for p_idx, pnl in enumerate(panels):
        if not isinstance(pnl, Mapping) or pnl.get("panel_mode") or not isinstance(pnl.get("layers"), list):
            continue
        p_path = f"panels[{p_idx}]"
        if isinstance(pnl.get("y_axis"), Mapping) and "y1_axis" not in pnl:
            findings.append(
                {
                    "level": "WARN_CONFIG_UNKNOWN_KEY",
                    "region": f"{p_path}.y_axis",
                    "detail": f"Key `{p_path}.y_axis` is ignored by the grammar compiler; use `y1_axis` (and `y2_axis` for the right axis).",
                }
            )
        for ax_k in ("x_axis", "y1_axis", "y2_axis"):
            _scan(pnl.get(ax_k), f"{p_path}.{ax_k}", _GRAMMAR_AXIS_TYPO_KEYS)
        for l_idx, ly in enumerate(pnl["layers"]):
            l_path = f"{p_path}.layers[{l_idx}]"
            _scan(ly, l_path, _GRAMMAR_LAYER_TYPO_KEYS)
            if isinstance(ly, Mapping) and isinstance(ly.get("series"), list):
                for s_idx, s_item in enumerate(ly["series"]):
                    _scan(s_item, f"{l_path}.series[{s_idx}]", _GRAMMAR_SERIES_TYPO_KEYS)
    return findings


_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_ORIGIN_RANGE_PREFIX_RE = re.compile(r"^\[([^\]]+)\](?:\"([^\"]+)\"|([^!]+))!(.*)$")
_ORIGIN_FIXED_WINDOW_RE = re.compile(
    r"(?:col\(\s*([^)]+?)\s*\)|(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9_]*|\d+))\s*\[\s*(\d+)\s*:\s*(\d+|end|\*)\s*\]",
    re.IGNORECASE,
)


def _norm_sheet_key(book: Any, sheet: Any) -> str:
    b = str(book or "").strip()
    s = str(sheet or "").strip().strip('"')
    return f"[{b}]{s}".lower()


def _extract_worksheets_index(state: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Index worksheets by normalized `[book]sheet` key from flexible list/dict snapshots."""
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(state, dict):
        return out

    raw_ws = state.get("worksheets")
    if raw_ws is None:
        raw_ws = state.get("sheets")

    entries: List[Dict[str, Any]] = []
    if isinstance(raw_ws, list):
        entries.extend(w for w in raw_ws if isinstance(w, dict))
    elif isinstance(raw_ws, dict):
        for k, v in raw_ws.items():
            if isinstance(v, dict):
                item = dict(v)
                item.setdefault("_key", str(k))
                entries.append(item)

    for books_key in ("workbooks", "books"):
        raw_books = state.get(books_key)
        if isinstance(raw_books, list):
            for b in raw_books:
                if not isinstance(b, dict):
                    continue
                bname = b.get("name") or b.get("book") or b.get("short_name") or ""
                shs = b.get("sheets") or b.get("worksheets") or []
                if isinstance(shs, dict):
                    for sname, sh in shs.items():
                        if isinstance(sh, dict):
                            item = dict(sh)
                            item.setdefault("book", bname)
                            item.setdefault("sheet", sname)
                            entries.append(item)
                elif isinstance(shs, list):
                    for sh in shs:
                        if isinstance(sh, dict):
                            item = dict(sh)
                            item.setdefault("book", bname)
                            entries.append(item)
        elif isinstance(raw_books, dict):
            for bname, b in raw_books.items():
                if isinstance(b, dict):
                    shs = b.get("sheets") or b.get("worksheets") or []
                    if isinstance(shs, dict):
                        for sname, sh in shs.items():
                            if isinstance(sh, dict):
                                item = dict(sh)
                                item.setdefault("book", bname)
                                item.setdefault("sheet", sname)
                                entries.append(item)
                    elif isinstance(shs, list):
                        for sh in shs:
                            if isinstance(sh, dict):
                                item = dict(sh)
                                item.setdefault("book", bname)
                                entries.append(item)

    for w in entries:
        book = w.get("book") or w.get("book_name") or ""
        sheet = w.get("sheet") or w.get("sheet_name") or w.get("name") or ""
        raw_key = str(w.get("key") or w.get("_key") or "").strip()
        if (not book or not sheet) and raw_key:
            m = re.match(r"^\[([^\]]+)\](?:\"([^\"]+)\"|(.+))$", raw_key)
            if m:
                book = book or m.group(1)
                sheet = sheet or (m.group(2) or m.group(3) or "")
            elif "!" in raw_key:
                p_b, p_s = raw_key.split("!", 1)
                book = book or p_b.strip("[]")
                sheet = sheet or p_s.strip('"')
        sk = _norm_sheet_key(book, sheet) if (book or sheet) else raw_key.lower()
        if not sk:
            continue

        cols_map: Dict[str, Dict[str, Any]] = {}
        raw_cols = w.get("columns")
        if isinstance(raw_cols, dict):
            for ck, cv in raw_cols.items():
                if isinstance(cv, dict):
                    c_item = dict(cv)
                    cname = str(c_item.get("short_name") or c_item.get("name") or c_item.get("col") or ck).strip()
                    c_item["short_name"] = cname
                    cols_map[cname.lower()] = c_item
        elif isinstance(raw_cols, list):
            for idx, cv in enumerate(raw_cols):
                if not isinstance(cv, dict):
                    continue
                c_item = dict(cv)
                cname = str(
                    c_item.get("short_name")
                    or c_item.get("name")
                    or c_item.get("col")
                    or c_item.get("id")
                    or f"col_{idx}"
                ).strip()
                c_item["short_name"] = cname
                c_item.setdefault("index", idx)
                cols_map[cname.lower()] = c_item

        out[sk] = {
            "book": str(book).strip(),
            "sheet": str(sheet).strip().strip('"'),
            "key": f"[{str(book).strip()}]{str(sheet).strip().strip(chr(34))}",
            "rows": w.get("rows", w.get("row_count")),
            "columns": cols_map,
        }
    return out


def _extract_graphs_index(state: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Index graph pages by normalized name from flexible list/dict snapshots."""
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(state, dict):
        return out
    raw_gs = state.get("graphs")
    if raw_gs is None:
        raw_gs = state.get("graph_pages")

    entries: List[Dict[str, Any]] = []
    if isinstance(raw_gs, list):
        entries.extend(g for g in raw_gs if isinstance(g, dict))
    elif isinstance(raw_gs, dict):
        for k, v in raw_gs.items():
            if isinstance(v, dict):
                item = dict(v)
                item.setdefault("graph_name", str(k))
                item.setdefault("name", str(k))
                entries.append(item)

    for g in entries:
        gname = str(g.get("graph_name") or g.get("name") or g.get("page") or g.get("short_name") or "").strip()
        if not gname:
            continue
        out[gname.lower()] = dict(g)
        out[gname.lower()]["_display_name"] = gname
    return out


def _extract_operations_index(state: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Index Origin analysis operation locks by string UID."""
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(state, dict):
        return out
    raw_ops = state.get("operations")
    if raw_ops is None:
        raw_ops = state.get("operation_locks")
    if isinstance(raw_ops, list):
        for op_d in raw_ops:
            if isinstance(op_d, dict) and op_d.get("uid") is not None:
                out[str(op_d["uid"])] = dict(op_d)
    elif isinstance(raw_ops, dict):
        for k, v in raw_ops.items():
            if isinstance(v, dict):
                item = dict(v)
                item.setdefault("uid", k)
                out[str(item["uid"])] = item
    return out


def _parse_datarange_windows(datarange: str) -> Dict[str, Any]:
    """Parse book/sheet and any explicit fixed row windows `col[r1:r2]` from an Origin DataRange string."""
    text = str(datarange or "").strip()
    book = ""
    sheet = ""
    body = text
    m = _ORIGIN_RANGE_PREFIX_RE.match(text)
    if m:
        book = m.group(1).strip()
        sheet = (m.group(2) or m.group(3) or "").strip()
        body = m.group(4)

    windows: List[Dict[str, Any]] = []
    for wm in _ORIGIN_FIXED_WINDOW_RE.finditer(body):
        col_tok = (wm.group(1) or wm.group(2) or "").strip().strip('"').strip("'")
        r1 = int(wm.group(3))
        r2_raw = wm.group(4).strip().lower()
        if r2_raw in ("end", "*") or int(r2_raw) == 0:
            r2: Optional[int] = None
        else:
            r2 = int(r2_raw)
        if r1 > 1 or r2 is not None:
            windows.append({"col": col_tok, "r1": r1, "r2": r2})

    return {"book": book, "sheet": sheet, "sheet_key": _norm_sheet_key(book, sheet) if (book or sheet) else "", "windows": windows, "raw": text}


def _col_has_formula(col_d: Dict[str, Any]) -> bool:
    f_val = col_d.get("formula")
    if f_val is None:
        f_val = col_d.get("F")
    return bool((f_val is not None and str(f_val).strip() != "") or col_d.get("has_cell_formula"))


def _col_is_locked(col_d: Dict[str, Any]) -> bool:
    return bool(
        col_d.get("locked")
        or col_d.get("is_locked")
        or col_d.get("operation_lock")
        or col_d.get("locked_by_op")
        or col_d.get("locked_op_uids")
        or col_d.get("connector_lock")
        or col_d.get("connector_locked")
    )


def _col_valid_count(col_d: Dict[str, Any]) -> Optional[int]:
    for k in ("valid_count", "valid_len", "finite_count", "nonempty_count"):
        v = col_d.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(v)
    lnr = col_d.get("last_nonempty_row")
    if lnr is None:
        lnr = col_d.get("last_row")
    if isinstance(lnr, (int, float)) and not isinstance(lnr, bool):
        return max(0, int(lnr))
    return None


def _norm_limits_pair(raw: Any) -> Optional[List[float]]:
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        a, b = raw[0], raw[1]
        if (
            isinstance(a, (int, float))
            and not isinstance(a, bool)
            and isinstance(b, (int, float))
            and not isinstance(b, bool)
            and math.isfinite(float(a))
            and math.isfinite(float(b))
        ):
            return [float(a), float(b)]
    return None


def _count_clipped_values(
    lims: Optional[List[float]],
    *,
    explicit_count: Any = None,
    values: Any = None,
    vmin: Any = None,
    vmax: Any = None,
) -> int:
    if isinstance(explicit_count, (int, float)) and not isinstance(explicit_count, bool):
        return max(0, int(explicit_count))
    if lims is None:
        return 0
    lo, hi = min(lims[0], lims[1]), max(lims[0], lims[1])
    tol = max(1e-9, 1e-6 * max(hi - lo, 1.0))
    if isinstance(values, (list, tuple)) and values:
        cnt = 0
        for v in values:
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                fv = float(v)
                if fv < lo - tol or fv > hi + tol:
                    cnt += 1
        return cnt
    cnt = 0
    if isinstance(vmin, (int, float)) and not isinstance(vmin, bool) and math.isfinite(float(vmin)):
        if float(vmin) < lo - tol:
            cnt += 1
    if isinstance(vmax, (int, float)) and not isinstance(vmax, bool) and math.isfinite(float(vmax)):
        if float(vmax) > hi + tol:
            cnt += 1
    return cnt


def audit_project_update(
    before_state: Dict[str, Any],
    after_state: Dict[str, Any],
    update_report: Dict[str, Any],
    *,
    rescale: str = "preserve",
    clipping: str = "warn",
    writeback_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Audit a copy-first Origin `.opju`/`.opj` project update (`update_existing`) per locked v8.5 contract.

    Checks:
      1. Formula & operation/connector lock protection (`formula_policy`: protect | skip | overwrite)
         and bounded trailing-row truncation / row-count / metadata preservation.
      2. Recalc & dependent formula/operation lock integrity (`ERR_RECALC_FAILED`).
      3. Plot-binding integrity, graph page/layer/plot counts, `GraphObjects.Count`, and layer inch rect stability.
      4. Fixed plot row-window bounds (`WARN_FIXED_PLOT_ROW_WINDOW`).
      5. Axis rescale & data clipping audit (`WARN_AXIS_CLIPPED_AFTER_UPDATE` / `ERR_AXIS_CLIPPED_AFTER_UPDATE`).
      6. Reopen verification & source-file immutability (`ERR_REOPEN_VERIFY_FAILED`, `ERR_SOURCE_MODIFIED_CONCURRENTLY`).
      7. Opt-in writeback eligibility & gating (`expected_sha256`, extension match, audit/clipping/window gates).

    Returns:
      {
        "passed": bool,
        "blocking_errors": [...],
        "warnings": [...],
        "findings": [...],
        "diffs": [{"object_id", "field", "before", "after", "allowed", "code"}],
        "clipping_report": [...],
        "writeback_eligible": bool,
        "writeback_blockers": [...],
      }
    """
    before = before_state if isinstance(before_state, dict) else {}
    after = after_state if isinstance(after_state, dict) else {}
    rep = update_report if isinstance(update_report, dict) else {}

    rescale_mode = str(rescale or "preserve").strip().lower()
    clipping_mode = str(clipping or "warn").strip().lower()
    formula_policy = str(rep.get("formula_policy") or "protect").strip().lower()
    recalc_blk = rep.get("recalc") if isinstance(rep.get("recalc"), dict) else {}
    recalc_policy = str(recalc_blk.get("policy") or rep.get("recalc_policy") or "auto_only").strip().lower()

    blocking_errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    diffs: List[Dict[str, Any]] = []
    clipping_report: List[Dict[str, Any]] = []

    def _add_error(code: str, region: str, detail: str) -> None:
        blocking_errors.append({"level": code, "code": code, "region": region, "detail": detail})

    def _add_warn(code: str, region: str, detail: str) -> None:
        warnings.append({"level": code, "code": code, "region": region, "detail": detail})

    def _add_diff(object_id: str, field: str, b_val: Any, a_val: Any, allowed: bool, code: str) -> None:
        diffs.append(
            {
                "object_id": object_id,
                "field": field,
                "before": b_val,
                "after": a_val,
                "allowed": bool(allowed),
                "code": code,
            }
        )

    ws_before = _extract_worksheets_index(before)
    ws_after = _extract_worksheets_index(after)
    gs_before = _extract_graphs_index(before)
    gs_after = _extract_graphs_index(after)
    ops_before = _extract_operations_index(before)
    ops_after = _extract_operations_index(after)

    # Index updated & skipped columns from update_report
    raw_col_updates = (
        rep.get("updated_columns")
        if isinstance(rep.get("updated_columns"), list)
        else (
            rep.get("column_updates")
            if isinstance(rep.get("column_updates"), list)
            else (rep.get("columns") if isinstance(rep.get("columns"), list) else [])
        )
    )
    raw_skipped_cols = rep.get("skipped_columns") if isinstance(rep.get("skipped_columns"), list) else []
    combined_col_updates: List[Dict[str, Any]] = [c for c in raw_col_updates if isinstance(c, dict)]
    for sc in raw_skipped_cols:
        if isinstance(sc, dict):
            sc_copy = dict(sc)
            sc_copy.setdefault("skipped", True)
            combined_col_updates.append(sc_copy)

    updated_cols_by_sheet: Dict[str, Dict[str, Dict[str, Any]]] = {}
    overwritten_formula_cols: set[tuple[str, str]] = set()

    # 1. Formula & lock protection + truncation / row-count / metadata checks
    for cu in combined_col_updates:
        book = str(cu.get("book") or "").strip()
        sheet = str(cu.get("sheet") or "").strip()
        col_nm = str(cu.get("column") or cu.get("target") or cu.get("col") or "").strip()
        sk = _norm_sheet_key(book, sheet)
        ck = col_nm.lower()
        obj_id = f"[{book}]{sheet}!{col_nm}" if (book or sheet) else col_nm
        updated_cols_by_sheet.setdefault(sk, {})[ck] = cu

        b_col = (ws_before.get(sk) or {}).get("columns", {}).get(ck, {})
        a_col = (ws_after.get(sk) or {}).get("columns", {}).get(ck, {})

        had_formula = bool(cu.get("was_formula") or cu.get("had_formula") or _col_has_formula(b_col))
        was_locked = bool(cu.get("was_locked") or _col_is_locked(b_col))
        cu_status = str(cu.get("status") or "").strip().lower()
        skipped = bool(cu.get("skipped", False)) or (cu_status == "skipped")
        col_policy = str(cu.get("formula_policy") or formula_policy).strip().lower()

        if cu.get("formula_protected_violation") or ((had_formula or was_locked) and not skipped and col_policy != "overwrite"):
            _add_error(
                "ERR_FORMULA_COLUMN_PROTECTED",
                obj_id,
                f"Target column '{obj_id}' has formula/lock protection (formula={had_formula}, locked={was_locked}) "
                f"under formula_policy={col_policy!r}.",
            )
            _add_diff(obj_id, "formula_protection", b_col.get("formula") or was_locked, "written", False, "ERR_FORMULA_COLUMN_PROTECTED")
        elif (had_formula or was_locked) and skipped:
            _add_warn(
                "WARN_FORMULA_COLUMN_SKIPPED",
                obj_id,
                f"Skipped protected formula/locked column '{obj_id}' under formula_policy={col_policy!r}.",
            )
            _add_diff(obj_id, "formula_protection", "protected", "skipped", True, "WARN_FORMULA_COLUMN_SKIPPED")
        elif (had_formula or was_locked) and (cu.get("formula_overwritten") or (not skipped and col_policy == "overwrite")):
            overwritten_formula_cols.add((sk, ck))
            _add_warn(
                "WARN_FORMULA_COLUMN_OVERWRITTEN",
                obj_id,
                f"Explicitly overwrote formula/locked column '{obj_id}' under formula_policy='overwrite'.",
            )
            _add_diff(obj_id, "formula", b_col.get("formula"), a_col.get("formula"), True, "WARN_FORMULA_COLUMN_OVERWRITTEN")

        if skipped:
            continue

        strategy = str(cu.get("strategy") or "replace_truncate").strip().lower()
        old_len = cu.get("old_len", cu.get("old_valid_len", cu.get("old_row_count", _col_valid_count(b_col))))
        new_len = cu.get("new_len", cu.get("new_valid_len", cu.get("new_row_count")))
        after_len = _col_valid_count(a_col)

        if cu.get("row_count_mismatch") or (
            strategy in ("replace_exact", "replace")
            and isinstance(old_len, int)
            and isinstance(new_len, int)
            and old_len != new_len
        ):
            _add_error(
                "ERR_ROW_COUNT_MISMATCH",
                obj_id,
                f"Column '{obj_id}' strategy={strategy!r} requires equal row count (old={old_len}, new={new_len}).",
            )
            _add_diff(obj_id, "valid_len", old_len, new_len, False, "ERR_ROW_COUNT_MISMATCH")

        if cu.get("trailing_cleared_verified") is False or (
            strategy == "replace_truncate"
            and isinstance(old_len, int)
            and isinstance(new_len, int)
            and new_len < old_len
            and isinstance(after_len, int)
            and after_len > new_len
        ):
            _add_error(
                "ERR_TRUNCATION_ZOMBIE_ROWS",
                obj_id,
                f"Column '{obj_id}' shrank from {old_len} to {new_len} rows, but trailing cells were not cleanly cleared (after_len={after_len}, trailing_cleared_verified={cu.get('trailing_cleared_verified')}).",
            )
            _add_diff(obj_id, "valid_len", old_len, after_len, False, "ERR_TRUNCATION_ZOMBIE_ROWS")
        elif isinstance(old_len, int) and isinstance(new_len, int) and old_len != new_len:
            _add_diff(obj_id, "valid_len", old_len, new_len, True, "INFO_ROW_COUNT_UPDATED")

        preserve_meta = bool(cu.get("preserve_metadata", True)) and not bool(cu.get("update_metadata", False))
        if cu.get("metadata_preserved") is False and preserve_meta:
            _add_warn(
                "WARN_METADATA_DRIFT",
                obj_id,
                f"Column '{obj_id}' reported metadata_preserved=False despite preserve_metadata=True.",
            )
            _add_diff(obj_id, "metadata_preserved", True, False, False, "WARN_METADATA_DRIFT")
        if preserve_meta and b_col and a_col:
            for m_field, alias in (("long_name", "L"), ("units", "U"), ("comments", "C"), ("designation", "axis")):
                bv = b_col.get(m_field, b_col.get(alias))
                av = a_col.get(m_field, a_col.get(alias))
                if bv is not None and av is not None and str(bv) != str(av):
                    _add_warn(
                        "WARN_METADATA_DRIFT",
                        obj_id,
                        f"Column '{obj_id}' metadata '{m_field}' changed unexpectedly ({bv!r} -> {av!r}) with preserve_metadata=True.",
                    )
                    _add_diff(obj_id, m_field, bv, av, False, "WARN_METADATA_DRIFT")

    # Detect accidental formula loss or failed recalc across ALL columns in before_state / after_state
    for sk, b_ws in ws_before.items():
        a_ws = ws_after.get(sk)
        if a_ws is None:
            _add_error("ERR_WORKSHEET_NOT_FOUND", b_ws["key"], f"Worksheet '{b_ws['key']}' disappeared after update.")
            _add_diff(b_ws["key"], "exists", True, False, False, "ERR_WORKSHEET_NOT_FOUND")
            continue
        for ck, b_col in b_ws["columns"].items():
            a_col = a_ws["columns"].get(ck)
            obj_id = f"{b_ws['key']}!{b_col['short_name']}"
            if a_col is None:
                _add_error("ERR_COLUMN_NOT_FOUND", obj_id, f"Column '{obj_id}' disappeared after update.")
                _add_diff(obj_id, "exists", True, False, False, "ERR_COLUMN_NOT_FOUND")
                continue

            if _col_has_formula(b_col) and (sk, ck) not in overwritten_formula_cols:
                if not _col_has_formula(a_col):
                    _add_error(
                        "ERR_FORMULA_COLUMN_PROTECTED",
                        obj_id,
                        f"Column '{obj_id}' lost its column/cell formula unexpectedly during update.",
                    )
                    _add_diff(obj_id, "formula", b_col.get("formula"), a_col.get("formula"), False, "ERR_FORMULA_COLUMN_PROTECTED")
                elif recalc_policy != "none":
                    b_vc = _col_valid_count(b_col)
                    a_vc = _col_valid_count(a_col)
                    if b_vc is not None and b_vc > 0 and a_vc is not None and a_vc == 0:
                        _add_error(
                            "ERR_RECALC_FAILED",
                            obj_id,
                            f"Formula column '{obj_id}' had {b_vc} valid values before update but 0 valid values after recalc.",
                        )
                        _add_diff(obj_id, "valid_count", b_vc, a_vc, False, "ERR_RECALC_FAILED")

    # 2. Operation lock & recalc verification
    if rep.get("recalc_ok") is False or recalc_blk.get("ok") is False:
        _add_error("ERR_RECALC_FAILED", "recalc", str(recalc_blk.get("error") or rep.get("recalc_error") or "Recalc execution reported failure."))
    failed_uids = recalc_blk.get("failed_uids") or rep.get("failed_operation_uids") or []
    if isinstance(failed_uids, list) and failed_uids:
        _add_error("ERR_RECALC_FAILED", "recalc", f"Recalc failed for operation UID(s): {failed_uids}.")

    for uid, b_op in ops_before.items():
        a_op = ops_after.get(uid)
        obj_id = f"operation:{uid}"
        if a_op is None:
            _add_error("ERR_RECALC_FAILED", obj_id, f"Analysis operation lock UID={uid} disappeared or was unlocked during update.")
            _add_diff(obj_id, "exists", True, False, False, "ERR_RECALC_FAILED")
            continue
        op_mode = str(a_op.get("recalc_mode") or b_op.get("recalc_mode") or "auto").strip().lower()
        op_state = str(a_op.get("state") or "").strip().lower()
        is_blocked = bool(a_op.get("blocked")) or (op_state == "invalid")
        is_dirty = bool(a_op.get("dirty")) or (op_state == "dirty")
        if is_blocked:
            _add_error("ERR_RECALC_FAILED", obj_id, f"Analysis operation UID={uid} is blocked/invalid after update (state={op_state or 'blocked'}).")
            _add_diff(obj_id, "state", b_op.get("state", "clean"), op_state or "blocked", False, "ERR_RECALC_FAILED")
        elif is_dirty:
            if op_mode == "manual" and recalc_policy == "auto_only":
                _add_warn(
                    "WARN_MANUAL_OP_DIRTY",
                    obj_id,
                    f"Manual-recalc operation UID={uid} is marked dirty under recalc policy='auto_only'.",
                )
            elif recalc_policy != "none":
                _add_error("ERR_RECALC_FAILED", obj_id, f"Operation UID={uid} (mode={op_mode}) remained dirty after recalc.")
                _add_diff(obj_id, "state", b_op.get("state", "clean"), op_state or "dirty", False, "ERR_RECALC_FAILED")

    # 3, 4 & 5. Graph page stability, plot-binding integrity, fixed row windows & axis clipping
    for gkey, b_g in gs_before.items():
        gname = b_g["_display_name"]
        a_g = gs_after.get(gkey)
        if a_g is None:
            _add_error("ERR_BROKEN_PLOT_BINDING", gname, f"Graph page '{gname}' disappeared after update.")
            _add_diff(gname, "exists", True, False, False, "ERR_BROKEN_PLOT_BINDING")
            continue

        # Native page units & geometry preservation (prevents cm/mm page corruption)
        b_pu = b_g.get("page_units")
        a_pu = a_g.get("page_units")
        if b_pu is not None and a_pu is not None and b_pu != a_pu:
            _add_error(
                "ERR_UNEXPECTED_OBJECT_DELTA",
                gname,
                f"Graph '{gname}' page_units changed unexpectedly ({b_pu!r} -> {a_pu!r}).",
            )
            _add_diff(gname, "page_units", b_pu, a_pu, False, "ERR_UNEXPECTED_OBJECT_DELTA")
        for dim_k in ("page_width", "page_height"):
            bd = b_g.get(dim_k)
            ad = a_g.get(dim_k)
            if isinstance(bd, (int, float)) and isinstance(ad, (int, float)) and abs(float(bd) - float(ad)) > 1e-3:
                _add_error(
                    "ERR_UNEXPECTED_OBJECT_DELTA",
                    gname,
                    f"Graph '{gname}' {dim_k} changed unexpectedly ({bd} -> {ad}).",
                )
                _add_diff(gname, dim_k, float(bd), float(ad), False, "ERR_UNEXPECTED_OBJECT_DELTA")

        b_oc = b_g.get("graph_objects_count", b_g.get("object_count", b_g.get("objects_count")))
        a_oc = a_g.get("graph_objects_count", a_g.get("object_count", a_g.get("objects_count")))
        if b_oc is not None and a_oc is not None and int(b_oc) != int(a_oc):
            _add_error(
                "ERR_UNEXPECTED_OBJECT_DELTA",
                gname,
                f"Graph '{gname}' GraphObjects count changed unexpectedly ({b_oc} -> {a_oc}).",
            )
            _add_diff(gname, "graph_objects_count", int(b_oc), int(a_oc), False, "ERR_UNEXPECTED_OBJECT_DELTA")

        b_layers = [ly for ly in (b_g.get("layers") or []) if isinstance(ly, dict)]
        a_layers = [ly for ly in (a_g.get("layers") or []) if isinstance(ly, dict)]
        if len(b_layers) != len(a_layers):
            _add_error(
                "ERR_BROKEN_PLOT_BINDING",
                gname,
                f"Graph '{gname}' layer count changed unexpectedly ({len(b_layers)} -> {len(a_layers)}).",
            )
            _add_diff(gname, "layer_count", len(b_layers), len(a_layers), False, "ERR_BROKEN_PLOT_BINDING")
            continue

        for l_idx, (b_ly, a_ly) in enumerate(zip(b_layers, a_layers), start=1):
            l_num = int(a_ly.get("layer_num", b_ly.get("layer_num", b_ly.get("index", l_idx))))
            l_reg = f"{gname}.L{l_num}"

            # Per-layer GraphObjects count stability (e.g. hidden axis titles / user annotations)
            b_loc = b_ly.get("object_count", b_ly.get("graph_objects_count", b_ly.get("objects_count")))
            a_loc = a_ly.get("object_count", a_ly.get("graph_objects_count", a_ly.get("objects_count")))
            if b_loc is not None and a_loc is not None and int(b_loc) != int(a_loc):
                _add_error(
                    "ERR_UNEXPECTED_OBJECT_DELTA",
                    l_reg,
                    f"Layer '{l_reg}' GraphObjects count changed unexpectedly ({b_loc} -> {a_loc}).",
                )
                _add_diff(l_reg, "object_count", int(b_loc), int(a_loc), False, "ERR_UNEXPECTED_OBJECT_DELTA")

            is_typo_ov = bool(b_ly.get("is_typography_overlay") or a_ly.get("is_typography_overlay"))
            if bool(b_ly.get("is_typography_overlay", False)) != bool(a_ly.get("is_typography_overlay", False)):
                _add_error(
                    "ERR_UNEXPECTED_OBJECT_DELTA",
                    f"{l_reg}.is_typography_overlay",
                    f"Layer '{l_reg}' typography-overlay classification changed unexpectedly ({b_ly.get('is_typography_overlay')} -> {a_ly.get('is_typography_overlay')}).",
                )
                _add_diff(
                    l_reg,
                    "is_typography_overlay",
                    bool(b_ly.get("is_typography_overlay", False)),
                    bool(a_ly.get("is_typography_overlay", False)),
                    False,
                    "ERR_UNEXPECTED_OBJECT_DELTA",
                )

            # Layer inch geometry stability
            b_rect = b_ly.get("rect_in")
            a_rect = a_ly.get("rect_in")
            if (
                isinstance(b_rect, (list, tuple))
                and isinstance(a_rect, (list, tuple))
                and len(b_rect) == 4
                and len(a_rect) == 4
            ):
                max_delta = max(abs(float(x) - float(y)) for x, y in zip(b_rect, a_rect))
                if max_delta > 1e-3:
                    _add_error(
                        "ERR_UNEXPECTED_OBJECT_DELTA",
                        l_reg,
                        f"Layer '{l_reg}' physical rect_in drifted by {max_delta:.4f} in (> 0.001 in).",
                    )
                    _add_diff(l_reg, "rect_in", list(b_rect), list(a_rect), False, "ERR_UNEXPECTED_OBJECT_DELTA")
            elif is_typo_ov and isinstance(b_rect, (list, tuple)) and len(b_rect) == 4:
                _add_error(
                    "ERR_UNEXPECTED_OBJECT_DELTA",
                    l_reg,
                    f"Typography overlay layer '{l_reg}' rect_in could not be verified after update ({b_rect} -> {a_rect}).",
                )
                _add_diff(l_reg, "rect_in", list(b_rect), a_rect, False, "ERR_UNEXPECTED_OBJECT_DELTA")
            if is_typo_ov and b_ly.get("rect_verified") is True and a_ly.get("rect_verified") is False:
                _add_error(
                    "ERR_UNEXPECTED_OBJECT_DELTA",
                    f"{l_reg}.rect_verified",
                    f"Typography overlay layer '{l_reg}' lost verified geometry readback after update.",
                )
                _add_diff(l_reg, "rect_verified", True, False, False, "ERR_UNEXPECTED_OBJECT_DELTA")

            # Axis scale/invert stability + limits drift under rescale='preserve'
            for ax_attr in ("x_scale", "y_scale", "x_invert", "y_invert"):
                bv = b_ly.get(ax_attr)
                av = a_ly.get(ax_attr)
                if bv is not None and av is not None and bv != av:
                    _add_error(
                        "ERR_UNEXPECTED_OBJECT_DELTA",
                        f"{l_reg}.{ax_attr}",
                        f"Axis property '{ax_attr}' changed unexpectedly ({bv!r} -> {av!r}).",
                    )
                    _add_diff(l_reg, ax_attr, bv, av, False, "ERR_UNEXPECTED_OBJECT_DELTA")

            pre_xlim = _norm_limits_pair(b_ly.get("x_limits", b_ly.get("xlim")))
            post_xlim = _norm_limits_pair(a_ly.get("x_limits", a_ly.get("xlim")))
            pre_ylim = _norm_limits_pair(b_ly.get("y_limits", b_ly.get("ylim")))
            post_ylim = _norm_limits_pair(a_ly.get("y_limits", a_ly.get("ylim")))

            if is_typo_ov:
                for lim_name, pre_l, post_l in (("x_limits", pre_xlim, post_xlim), ("y_limits", pre_ylim, post_ylim)):
                    if pre_l is not None and (
                        post_l is None
                        or abs(pre_l[0] - post_l[0]) > 1e-6
                        or abs(pre_l[1] - post_l[1]) > 1e-6
                    ):
                        _add_error(
                            "ERR_UNEXPECTED_OBJECT_DELTA",
                            f"{l_reg}.{lim_name}",
                            f"Typography overlay layer '{l_reg}' {lim_name} drifted or became unverified ({pre_l} -> {post_l}) under rescale={rescale_mode!r}.",
                        )
                        _add_diff(l_reg, lim_name, pre_l, post_l, False, "ERR_UNEXPECTED_OBJECT_DELTA")
            elif rescale_mode == "preserve":
                for lim_name, pre_l, post_l in (("x_limits", pre_xlim, post_xlim), ("y_limits", pre_ylim, post_ylim)):
                    if pre_l and post_l and (abs(pre_l[0] - post_l[0]) > 1e-6 or abs(pre_l[1] - post_l[1]) > 1e-6):
                        _add_warn(
                            "WARN_AXIS_LIMITS_DRIFT",
                            f"{l_reg}.{lim_name}",
                            f"Axis '{lim_name}' changed ({pre_l} -> {post_l}) despite rescale='preserve'.",
                        )
                        _add_diff(l_reg, lim_name, pre_l, post_l, False, "WARN_AXIS_LIMITS_DRIFT")

            # Plot binding integrity, fixed row window audit & clipping
            b_plots = [p for p in (b_ly.get("plots") or []) if isinstance(p, dict)]
            a_plots = [p for p in (a_ly.get("plots") or []) if isinstance(p, dict)]
            if len(b_plots) != len(a_plots):
                _add_error(
                    "ERR_BROKEN_PLOT_BINDING",
                    l_reg,
                    f"Layer '{l_reg}' plot count changed unexpectedly ({len(b_plots)} -> {len(a_plots)}).",
                )
                _add_diff(l_reg, "plot_count", len(b_plots), len(a_plots), False, "ERR_BROKEN_PLOT_BINDING")
                continue

            for p_idx, (b_pl, a_pl) in enumerate(zip(b_plots, a_plots), start=1):
                p_num = int(a_pl.get("plot_num", a_pl.get("index", b_pl.get("plot_num", b_pl.get("index", p_idx)))))
                p_reg = f"{l_reg}.P{p_num}"
                b_dr = str(
                    b_pl.get("range_with_rows")
                    or b_pl.get("range_string")
                    or b_pl.get("datarange")
                    or b_pl.get("data_range")
                    or b_pl.get("range_str")
                    or ""
                ).strip()
                a_dr = str(
                    a_pl.get("range_with_rows")
                    or a_pl.get("range_string")
                    or a_pl.get("datarange")
                    or a_pl.get("data_range")
                    or a_pl.get("range_str")
                    or ""
                ).strip()
                b_vp = b_pl.get("valid_point_count", b_pl.get("valid_points", b_pl.get("valid_count", b_pl.get("point_count"))))
                a_vp = a_pl.get("valid_point_count", a_pl.get("valid_points", a_pl.get("valid_count", a_pl.get("point_count"))))

                if (
                    bool(a_pl.get("broken", False))
                    or (b_dr and not a_dr)
                    or (
                        isinstance(b_vp, (int, float))
                        and int(b_vp) > 0
                        and isinstance(a_vp, (int, float))
                        and int(a_vp) <= 0
                    )
                ):
                    _add_error(
                        "ERR_BROKEN_PLOT_BINDING",
                        p_reg,
                        f"Plot '{p_reg}' lost valid data binding (broken={bool(a_pl.get('broken', False))}, datarange: {b_dr!r} -> {a_dr!r}, valid_points: {b_vp} -> {a_vp}).",
                    )
                    _add_diff(p_reg, "plot_binding", {"datarange": b_dr, "valid_points": b_vp}, {"datarange": a_dr, "valid_points": a_vp, "broken": bool(a_pl.get("broken", False))}, False, "ERR_BROKEN_PLOT_BINDING")

                # Fixed plot row-window audit: when `fixed_row_window`/`row_window` is present on
                # the snapshot plot dict, treat it as authoritative (`None` => auto-range, do not
                # re-parse `range_with_rows` which always carries `[1:N]` from Origin's NTYPE_ADD_ROW_RANGE).
                parsed_dr = _parse_datarange_windows(a_dr or b_dr)
                pl_book = str(a_pl.get("book") or b_pl.get("book") or parsed_dr["book"] or "").strip()
                pl_sheet = str(a_pl.get("sheet") or b_pl.get("sheet") or parsed_dr["sheet"] or "").strip()
                pl_sheet_key = _norm_sheet_key(pl_book, pl_sheet) if (pl_book or pl_sheet) else parsed_dr["sheet_key"]
                has_explicit_frw_key = ("fixed_row_window" in a_pl) or ("row_window" in a_pl)
                if has_explicit_frw_key:
                    raw_frw = a_pl["fixed_row_window"] if "fixed_row_window" in a_pl else a_pl["row_window"]
                    windows: List[Dict[str, Any]] = []
                    if isinstance(raw_frw, (list, tuple)) and len(raw_frw) == 2:
                        rw0, rw1 = int(raw_frw[0]), raw_frw[1]
                        rw_end = int(rw1) if (rw1 is not None and int(rw1) > 0) else None
                        pl_cols = [c for c in (a_pl.get("x_col"), a_pl.get("y_col"), *(a_pl.get("err_cols") or ())) if c]
                        if pl_cols:
                            for pc in pl_cols:
                                windows.append({"col": str(pc), "r1": rw0, "r2": rw_end})
                        else:
                            windows.append({"col": "*", "r1": rw0, "r2": rw_end})
                else:
                    windows = list(parsed_dr["windows"])

                if windows:
                    sheet_updates = updated_cols_by_sheet.get(pl_sheet_key, {})
                    if not sheet_updates and len(updated_cols_by_sheet) == 1 and not pl_sheet_key:
                        sheet_updates = next(iter(updated_cols_by_sheet.values()))
                    seen_win_keys: set[tuple[str, str]] = set()
                    for win in windows:
                        w_col = str(win["col"]).lower()
                        matched_cus = (
                            [sheet_updates[w_col]]
                            if w_col in sheet_updates
                            else (list(sheet_updates.values()) if w_col == "*" else [])
                        )
                        for m_cu in matched_cus:
                            if m_cu.get("skipped") or str(m_cu.get("status") or "").strip().lower() == "skipped":
                                continue
                            # Compare fixed row window against physical row count first (preserves `missing="keep"` rows)
                            new_len = (
                                m_cu["new_row_count"]
                                if m_cu.get("new_row_count") is not None
                                else (
                                    m_cu["new_len"]
                                    if m_cu.get("new_len") is not None
                                    else m_cu.get("new_valid_len")
                                )
                            )
                            if not isinstance(new_len, int) or isinstance(new_len, bool):
                                continue
                            r1 = int(win["r1"])
                            r2 = win["r2"]
                            win_txt = f"[{r1}:{r2 if r2 is not None else 'end'}]"
                            wk = (str(m_cu.get("target") or m_cu.get("column") or w_col).lower(), win_txt)
                            if wk in seen_win_keys:
                                continue
                            if (r2 is not None and new_len != r2) or (r1 > new_len):
                                seen_win_keys.add(wk)
                                _add_warn(
                                    "WARN_FIXED_PLOT_ROW_WINDOW",
                                    p_reg,
                                    f"Plot '{p_reg}' uses fixed row window {win_txt} on column '{win['col']}', "
                                    f"which does not match updated length {new_len} rows.",
                                )
                                _add_diff(p_reg, "fixed_row_window", win_txt, new_len, False, "WARN_FIXED_PLOT_ROW_WINDOW")

                # Axis clipping check (supports explicit counts, x/y_data_bounds, x/y_min/max, or raw x/y_values)
                xb = _norm_limits_pair(a_pl.get("x_data_bounds"))
                yb = _norm_limits_pair(a_pl.get("y_data_bounds"))
                x_min_v = a_pl.get("x_min") if a_pl.get("x_min") is not None else (xb[0] if xb else None)
                x_max_v = a_pl.get("x_max") if a_pl.get("x_max") is not None else (xb[1] if xb else None)
                y_min_v = a_pl.get("y_min") if a_pl.get("y_min") is not None else (yb[0] if yb else None)
                y_max_v = a_pl.get("y_max") if a_pl.get("y_max") is not None else (yb[1] if yb else None)
                has_clip_inputs = any(
                    v is not None
                    for v in (
                        a_pl.get("clipped_x_count"),
                        a_pl.get("clipped_y_count"),
                        a_pl.get("x_values"),
                        a_pl.get("y_values"),
                        x_min_v,
                        x_max_v,
                        y_min_v,
                        y_max_v,
                    )
                )
                if not is_typo_ov and not bool(a_pl.get("is_error_bar", False)) and has_clip_inputs and (post_xlim is not None or post_ylim is not None):
                    cx = _count_clipped_values(
                        post_xlim,
                        explicit_count=a_pl.get("clipped_x_count"),
                        values=a_pl.get("x_values"),
                        vmin=x_min_v,
                        vmax=x_max_v,
                    )
                    cy = _count_clipped_values(
                        post_ylim,
                        explicit_count=a_pl.get("clipped_y_count"),
                        values=a_pl.get("y_values"),
                        vmin=y_min_v,
                        vmax=y_max_v,
                    )
                    x_vals = a_pl.get("x_values")
                    y_vals = a_pl.get("y_values")
                    dx_lo = x_min_v if x_min_v is not None else (min(x_vals) if isinstance(x_vals, (list, tuple)) and x_vals else None)
                    dx_hi = x_max_v if x_max_v is not None else (max(x_vals) if isinstance(x_vals, (list, tuple)) and x_vals else None)
                    dy_lo = y_min_v if y_min_v is not None else (min(y_vals) if isinstance(y_vals, (list, tuple)) and y_vals else None)
                    dy_hi = y_max_v if y_max_v is not None else (max(y_vals) if isinstance(y_vals, (list, tuple)) and y_vals else None)
                    clipping_report.append(
                        {
                            "graph": gname,
                            "layer": l_num,
                            "plot": p_num,
                            "datarange": a_dr or b_dr,
                            "clipped_x_count": cx,
                            "clipped_y_count": cy,
                            "pre_xlim": pre_xlim,
                            "post_xlim": post_xlim,
                            "pre_ylim": pre_ylim,
                            "post_ylim": post_ylim,
                            "data_x_range": [dx_lo, dx_hi] if (dx_lo is not None and dx_hi is not None) else None,
                            "data_y_range": [dy_lo, dy_hi] if (dy_lo is not None and dy_hi is not None) else None,
                        }
                    )
                    if cx > 0 or cy > 0:
                        msg = (
                            f"Updated data in '{p_reg}' exceeds axis limits "
                            f"(clipped_x={cx}, clipped_y={cy}, post_xlim={post_xlim}, post_ylim={post_ylim})."
                        )
                        if clipping_mode == "error":
                            _add_error("ERR_AXIS_CLIPPED_AFTER_UPDATE", p_reg, msg)
                            _add_diff(p_reg, "axis_clipping", 0, {"x": cx, "y": cy}, False, "ERR_AXIS_CLIPPED_AFTER_UPDATE")
                        else:
                            _add_warn("WARN_AXIS_CLIPPED_AFTER_UPDATE", p_reg, msg)
                            _add_diff(p_reg, "axis_clipping", 0, {"x": cx, "y": cy}, True, "WARN_AXIS_CLIPPED_AFTER_UPDATE")

    # 6. Reopen verification & optional source-hash integrity guard (also enforced at swap time in origin_builder)
    if rep.get("reopen_verified") is False:
        _add_error("ERR_REOPEN_VERIFY_FAILED", "working_opju", "Read-only reopen verification of updated working .opju failed.")
    src_sha = str(rep.get("source_sha256") or before.get("source_sha256") or "").strip().lower()
    src_sha_after = str(rep.get("source_sha256_after") or rep.get("live_source_sha256") or after.get("source_sha256") or "").strip().lower()
    if rep.get("source_unchanged") is False or (src_sha and src_sha_after and src_sha != src_sha_after):
        _add_error(
            "ERR_SOURCE_MODIFIED_CONCURRENTLY",
            "source_opju",
            f"Source project SHA-256 changed concurrently ({src_sha[:12]}... -> {src_sha_after[:12]}...).",
        )

    # 7. Writeback eligibility & gating
    wb_cfg = writeback_cfg if isinstance(writeback_cfg, dict) else (rep.get("writeback") if isinstance(rep.get("writeback"), dict) else {})
    wb_enabled = bool(wb_cfg.get("enabled", False))
    allow_clipped_wb = bool(wb_cfg.get("allow_clipped_writeback", False))
    allow_fixed_win_wb = bool(
        wb_cfg.get("allow_fixed_row_window_writeback", wb_cfg.get("allow_fixed_window_writeback", False))
    )

    wb_blockers: List[str] = []

    def _add_wb_blocker(code: str) -> None:
        if code not in wb_blockers:
            wb_blockers.append(code)

    if blocking_errors:
        _add_wb_blocker("ERR_WRITEBACK_AUDIT_FAILED")

    has_fixed_win = any(w["code"] == "WARN_FIXED_PLOT_ROW_WINDOW" for w in warnings)
    if has_fixed_win and not allow_fixed_win_wb:
        _add_wb_blocker("WARN_FIXED_PLOT_ROW_WINDOW")

    has_clipping = any((c["clipped_x_count"] > 0 or c["clipped_y_count"] > 0) for c in clipping_report)
    if has_clipping and not allow_clipped_wb:
        _add_wb_blocker("WARN_AXIS_CLIPPED_AFTER_UPDATE")

    src_ext = str(rep.get("source_ext") or "").strip().lower()
    wrk_ext = str(rep.get("working_ext") or "").strip().lower()
    if src_ext and wrk_ext and src_ext != wrk_ext:
        _add_wb_blocker("ERR_WRITEBACK_EXT_MISMATCH")
        if wb_enabled:
            _add_error(
                "ERR_WRITEBACK_EXT_MISMATCH",
                "writeback",
                f"Cannot write back across different Origin project extensions ({src_ext!r} vs {wrk_ext!r}).",
            )

    if wb_enabled:
        exp_sha = str(wb_cfg.get("expected_sha256") or "").strip()
        if not _SHA256_HEX_RE.match(exp_sha):
            _add_wb_blocker("ERR_WRITEBACK_HASH_REQUIRED")
            _add_error(
                "ERR_WRITEBACK_HASH_REQUIRED",
                "writeback.expected_sha256",
                "writeback.enabled=True requires a 64-character lowercase hex `expected_sha256`.",
            )
        else:
            if (src_sha and exp_sha != src_sha) or (src_sha_after and exp_sha != src_sha_after):
                _add_wb_blocker("ERR_SOURCE_MODIFIED_CONCURRENTLY")
                _add_error(
                    "ERR_SOURCE_MODIFIED_CONCURRENTLY",
                    "writeback.expected_sha256",
                    "writeback expected_sha256 does not match source project SHA-256.",
                )
        if wb_blockers and not any(e["code"] in wb_blockers for e in blocking_errors):
            _add_error(
                "ERR_WRITEBACK_AUDIT_FAILED",
                "writeback",
                f"Opt-in writeback refused due to audit/safety blocker(s): {', '.join(wb_blockers)}.",
            )

    passed = len(blocking_errors) == 0
    return {
        "passed": passed,
        "blocking_errors": blocking_errors,
        "warnings": warnings,
        "findings": [*blocking_errors, *warnings],
        "diffs": diffs,
        "clipping_report": clipping_report,
        "has_clipping": has_clipping,
        "has_fixed_row_window": has_fixed_win,
        "writeback_eligible": len(wb_blockers) == 0 and passed,
        "writeback_blockers": wb_blockers,
    }


def _obj_to_plain_dict(obj: Any) -> Optional[Dict[str, Any]]:
    """Convert dataclass or object with `.to_dict()` or plain `dict` into a dictionary via `layout_solver.to_jsonable`."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj
    converted = ls.to_jsonable(obj)
    return converted if isinstance(converted, dict) else None


def _norm_axis_scale_tok(raw: Any) -> str:
    s = str(raw or "linear").strip().lower()
    return "log10" if s == "log" else s


def _norm_share_mode(raw: Any) -> str:
    if isinstance(raw, bool):
        return "all" if raw else "none"
    s = str(raw or "none").strip().lower()
    if s in ("true", "1", "yes"):
        return "all"
    if s in ("false", "0", "no", ""):
        return "none"
    return s


def _norm_gap_pair_mm(raw: Any) -> tuple[float, float]:
    if raw is None:
        return (5.0, 5.0)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        v = float(raw)
        return (v, v)
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        return (float(raw[0]), float(raw[1]))
    if isinstance(raw, dict):
        r = float(raw.get("row", raw.get("row_gap_mm", 5.0)))
        c = float(raw.get("col", raw.get("col_gap_mm", 5.0)))
        return (r, c)
    return (5.0, 5.0)


def _norm_inner_label_mode(raw: Any) -> str:
    s = str(raw or "auto").strip().lower()
    if s in ("hidden", "hide", "none"):
        return "hide"
    return s


def audit_figure_layout(
    fig_spec: Any,
    layout_plan: Any = None,
    *,
    align_tol_in: float = 1e-4,
    min_panel_in: float = 0.25,
) -> List[Dict[str, str]]:
    """
    Audit v8.6 unified `layout` specifications (`FigureSpec.layout`) and solved `LayoutPlan`:
      1. Shared-axis compatibility (scale, invert, axis_kind, unit, categorical order, log10 positivity,
         explicit limit conflicts, and unsupported coordinate systems like polar/ternary in shared groups).
      2. Positive finite panel dimensions (`> 0` and `> min_panel_in`) and page containment.
      3. Non-overlapping cell geometry (both grid cell occupancy and physical inch `rect_in` boxes,
         allowing exact touching edges for `gap_mm == 0`).
      4. `plot_area` coordinate alignment tolerance (`<= align_tol_in`, default `1e-4 in`) across panels
         sharing column/row edges and against `col_tracks_in`/`row_tracks_in`, plus unified `AxisPlan` checks.
      5. Tight-gap label collision advisories (`gap_mm == 0` with `inner_*_labels == "show"`).

    Returns a list of `{"level", "region", "detail"}` findings (empty when layout is absent or clean).
    """
    findings: List[Dict[str, str]] = []
    fig_d = _obj_to_plain_dict(fig_spec)
    plan_d = _obj_to_plain_dict(layout_plan)
    if fig_d is None and plan_d is None:
        return findings

    layout_raw = fig_d.get("layout") if isinstance(fig_d, dict) else None
    if layout_raw is None and hasattr(fig_spec, "layout"):
        layout_raw = getattr(fig_spec, "layout")
    layout_d = _obj_to_plain_dict(layout_raw)

    if layout_d is None and plan_d is None:
        return findings

    def _add(level: str, region: str, detail: str) -> None:
        findings.append({"level": level, "region": region, "detail": detail})

    panels_raw = (fig_d.get("panels") if isinstance(fig_d, dict) else None) or []
    panels: List[Dict[str, Any]] = [p for p in panels_raw if isinstance(p, dict)]
    panel_by_id: Dict[str, Dict[str, Any]] = {}
    panel_order_ids: List[str] = []
    for idx, pnl in enumerate(panels):
        pid = str(pnl.get("panel_id") or f"panel_{idx + 1}")
        panel_by_id[pid] = pnl
        panel_order_ids.append(pid)

    # Resolve logical grid placements (row, col, row_span, col_span) for static grid + alignment checks
    l_type = str((layout_d or {}).get("type") or "grid").strip().lower()
    l_dir = str((layout_d or {}).get("direction") or ("vertical" if l_type == "stack" else "")).strip().lower()
    share_x_mode = _norm_share_mode((layout_d or {}).get("share_x", "none"))
    share_y_mode = _norm_share_mode((layout_d or {}).get("share_y", "none"))
    align_mode = str((layout_d or {}).get("align") or "plot_area").strip().lower()
    row_gap_mm, col_gap_mm = _norm_gap_pair_mm((layout_d or {}).get("gap_mm"))
    inner_x_mode = _norm_inner_label_mode((layout_d or {}).get("inner_x_labels", "auto"))
    inner_y_mode = _norm_inner_label_mode((layout_d or {}).get("inner_y_labels", "auto"))

    if layout_d is not None:
        if not math.isfinite(row_gap_mm) or not math.isfinite(col_gap_mm) or row_gap_mm < 0.0 or col_gap_mm < 0.0:
            _add("ERROR_LAYOUT_INVALID_GAP", "layout.gap_mm", f"gap_mm must be finite and >= 0 (got row={row_gap_mm}, col={col_gap_mm}).")

    panel_grid: Dict[str, tuple[int, int, int, int]] = {}
    if panels:
        if l_type == "stack":
            for idx, pid in enumerate(panel_order_ids):
                r, c = (idx, 0) if l_dir != "horizontal" else (0, idx)
                panel_grid[pid] = (r, c, 1, 1)
            nrows = len(panels) if l_dir != "horizontal" else 1
            ncols = 1 if l_dir != "horizontal" else len(panels)
        else:
            raw_nr = (layout_d or {}).get("nrows") or (fig_d or {}).get("nrows")
            raw_nc = (layout_d or {}).get("ncols") or (fig_d or {}).get("ncols")
            has_explicit_coords = any(
                (p.get("row") is not None and p.get("col") is not None)
                and not (int(p.get("row", 0)) == 0 and int(p.get("col", 0)) == 0 and len(panels) > 1)
                for p in panels
            )
            if raw_nr is not None and raw_nc is not None:
                nrows, ncols = int(raw_nr), int(raw_nc)
            elif has_explicit_coords:
                nrows = max(int(p.get("row", 0)) + max(1, int(p.get("row_span", 1))) for p in panels)
                ncols = max(int(p.get("col", 0)) + max(1, int(p.get("col_span", 1))) for p in panels)
            elif raw_nc is not None:
                ncols = max(1, int(raw_nc))
                nrows = max(1, math.ceil(len(panels) / ncols))
            elif raw_nr is not None:
                nrows = max(1, int(raw_nr))
                ncols = max(1, math.ceil(len(panels) / nrows))
            else:
                nrows, ncols = 1, max(1, len(panels))

            occupied: Dict[tuple[int, int], str] = {}
            all_zero_default = len(panels) > 1 and all(
                int(p.get("row", 0) or 0) == 0 and int(p.get("col", 0) or 0) == 0 for p in panels
            )
            for idx, (pid, pnl) in enumerate(zip(panel_order_ids, panels)):
                rs = max(1, int(pnl.get("row_span", 1) or 1))
                cs = max(1, int(pnl.get("col_span", 1) or 1))
                if all_zero_default or (pnl.get("row") is None and pnl.get("col") is None):
                    r, c = divmod(idx, max(1, ncols))
                else:
                    r = int(pnl.get("row", 0) or 0)
                    c = int(pnl.get("col", 0) or 0)
                panel_grid[pid] = (r, c, rs, cs)
                if r < 0 or c < 0 or (r + rs) > nrows or (c + cs) > ncols:
                    _add(
                        "ERROR_LAYOUT_OUT_OF_BOUNDS",
                        pid,
                        f"Panel '{pid}' grid cell ({r}..{r+rs-1}, {c}..{c+cs-1}) exceeds grid bounds ({nrows}x{ncols}).",
                    )
                for rr in range(r, r + rs):
                    for cc in range(c, c + cs):
                        prev = occupied.get((rr, cc))
                        if prev is not None:
                            _add(
                                "ERROR_LAYOUT_PANEL_OVERLAP",
                                f"{prev}+{pid}",
                                f"Panels '{prev}' and '{pid}' overlap on grid cell ({rr}, {cc}).",
                            )
                        else:
                            occupied[(rr, cc)] = pid

    # 1. Shared-axis compatibility checks via Union-Find
    def _build_share_groups(axis_which: str) -> List[List[str]]:
        if not panel_order_ids:
            return []
        parent: Dict[str, str] = {pid: pid for pid in panel_order_ids}

        def _find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def _union(a: str, b: str) -> None:
            ra, rb = _find(a), _find(b)
            if ra != rb:
                parent[rb] = ra

        mode = share_x_mode if axis_which == "x" else share_y_mode
        if mode == "all" and len(panel_order_ids) >= 2:
            for pid in panel_order_ids[1:]:
                _union(panel_order_ids[0], pid)
        elif axis_which == "x" and mode == "col":
            by_col_span: Dict[tuple[int, int], List[str]] = {}
            for pid, (_r, c, _rs, cs) in panel_grid.items():
                by_col_span.setdefault((c, c + cs), []).append(pid)
            for grp in by_col_span.values():
                for pid in grp[1:]:
                    _union(grp[0], pid)
        elif axis_which == "y" and mode == "row":
            by_row_span: Dict[tuple[int, int], List[str]] = {}
            for pid, (r, _c, rs, _cs) in panel_grid.items():
                by_row_span.setdefault((r, r + rs), []).append(pid)
            for grp in by_row_span.values():
                for pid in grp[1:]:
                    _union(grp[0], pid)

        edge_key = "share_x_with" if axis_which == "x" else "share_y_with"
        for pid, pnl in panel_by_id.items():
            ref = pnl.get(edge_key)
            if ref is None or str(ref).strip() == "":
                continue
            ref_s = str(ref).strip()
            if ref_s == pid:
                _add("ERROR_LAYOUT_SHARED_AXIS_CONFLICT", f"{pid}.{edge_key}", f"Panel '{pid}' cannot self-reference in `{edge_key}`.")
            elif ref_s not in panel_by_id:
                _add("ERROR_LAYOUT_SHARED_AXIS_CONFLICT", f"{pid}.{edge_key}", f"Panel '{pid}' references unknown panel {ref_s!r} in `{edge_key}`.")
            else:
                _union(pid, ref_s)

        # Also incorporate explicit share groups from solved LayoutPlan if supplied
        if isinstance(plan_d, dict) and isinstance(plan_d.get("placements"), (list, tuple)):
            plan_grps: Dict[str, List[str]] = {}
            ax_plan_key = "x_plan" if axis_which == "x" else "y1_plan"
            for pl in plan_d["placements"]:
                pl_d = _obj_to_plain_dict(pl)
                if not pl_d:
                    continue
                pid = str(pl_d.get("panel_id") or "")
                ax_p = _obj_to_plain_dict(pl_d.get(ax_plan_key))
                sg = (ax_p or {}).get("share_group")
                if pid in parent and sg:
                    plan_grps.setdefault(str(sg), []).append(pid)
            for grp in plan_grps.values():
                for pid in grp[1:]:
                    _union(grp[0], pid)

        buckets: Dict[str, List[str]] = {}
        for pid in panel_order_ids:
            buckets.setdefault(_find(pid), []).append(pid)
        return [grp for grp in buckets.values() if len(grp) >= 2]

    for axis_which, ax_key in (("x", "x_axis"), ("y", "y1_axis")):
        for grp in _build_share_groups(axis_which):
            grp_reg = f"share_{axis_which}({','.join(grp)})"
            scales: set[str] = set()
            inverts: set[bool] = set()
            kinds: set[str] = set()
            units: set[str] = set()
            cats_seen: List[tuple[str, tuple[str, ...]]] = []
            explicit_lims: List[tuple[str, List[float]]] = []

            for pid in grp:
                pnl = panel_by_id[pid]
                coord = str(pnl.get("coord") or "cartesian").strip().lower()
                if coord in ("polar", "ternary"):
                    _add(
                        "ERROR_LAYOUT_UNSUPPORTED",
                        f"{pid}.coord",
                        f"Coordinate system {coord!r} on panel '{pid}' does not support shared {axis_which}-axis layout.",
                    )
                ax = pnl.get(ax_key) if isinstance(pnl.get(ax_key), dict) else {}
                sc = _norm_axis_scale_tok(ax.get("scale"))
                inv = bool(ax.get("invert", False))
                raw_kind = str(ax.get("axis_kind") or "quantitative").strip().lower()
                kind = "quantitative" if raw_kind in ("dual_y_left", "dual_y_right", "numeric", "") else raw_kind
                unit = str(ax.get("unit") or "").strip()
                scales.add(sc)
                inverts.add(inv)
                kinds.add(kind)
                if unit:
                    units.add(unit)
                if kind == "categorical" and isinstance(ax.get("categories"), (list, tuple)):
                    cats_seen.append((pid, tuple(str(c) for c in ax["categories"])))
                lims = _norm_limits_pair(ax.get("limits"))
                if lims is not None:
                    lo, hi = min(lims[0], lims[1]), max(lims[0], lims[1])
                    if sc == "log10" and lo <= 0.0:
                        _add(
                            "ERROR_LAYOUT_SHARED_AXIS_CONFLICT",
                            f"{pid}.{ax_key}",
                            f"Shared log10 axis on '{pid}' has non-positive lower limit {lo}.",
                        )
                    explicit_lims.append((pid, [lo, hi]))

            if len(scales) > 1:
                _add("ERROR_LAYOUT_SHARED_AXIS_CONFLICT", grp_reg, f"Incompatible axis scales in {grp_reg}: {sorted(scales)}.")
            if len(inverts) > 1:
                _add("ERROR_LAYOUT_SHARED_AXIS_CONFLICT", grp_reg, f"Incompatible axis invert flags in {grp_reg}: {sorted(inverts)}.")
            if len(kinds) > 1:
                _add("ERROR_LAYOUT_SHARED_AXIS_CONFLICT", grp_reg, f"Incompatible axis_kind values in {grp_reg}: {sorted(kinds)}.")
            if len(cats_seen) >= 2:
                base_c = cats_seen[0][1]
                if any(c != base_c for _p, c in cats_seen[1:]):
                    _add("ERROR_LAYOUT_SHARED_AXIS_CONFLICT", grp_reg, f"Incompatible categorical axis order in {grp_reg}.")
            if len(explicit_lims) >= 2:
                eff_sh_scale = next(iter(scales)) if len(scales) == 1 else "linear"
                b_lo, b_hi = explicit_lims[0][1]
                for p_id, (lo, hi) in explicit_lims[1:]:
                    if not ls.axis_limits_match((lo, hi), (b_lo, b_hi), scale=eff_sh_scale):
                        _add(
                            "ERROR_LAYOUT_SHARED_AXIS_CONFLICT",
                            grp_reg,
                            f"Conflicting explicit limits in {grp_reg}: {explicit_lims[0][0]}={[b_lo, b_hi]} vs {p_id}={[lo, hi]}.",
                        )
                        break
            if len(units) > 1:
                _add(
                    "WARN_LAYOUT_SHARED_AXIS_UNIT_MISMATCH",
                    grp_reg,
                    f"Shared {axis_which}-axis panels declare different units in {grp_reg}: {sorted(units)}.",
                )

    # Tight-gap advisory checks
    if layout_d is not None:
        if row_gap_mm == 0.0 and share_x_mode != "none" and inner_x_mode == "show":
            _add(
                "WARN_LAYOUT_TIGHT_GAP_LABELS",
                "layout.inner_x_labels",
                "gap_mm=0 with shared X-axis and inner_x_labels='show' risks tick-label collision; use 'ticks_only' or 'hide'.",
            )
        if col_gap_mm == 0.0 and share_y_mode != "none" and inner_y_mode == "show":
            _add(
                "WARN_LAYOUT_TIGHT_GAP_LABELS",
                "layout.inner_y_labels",
                "gap_mm=0 with shared Y-axis and inner_y_labels='show' risks tick-label collision; use 'ticks_only' or 'hide'.",
            )

    # 2, 3 & 4. Solved LayoutPlan physical inch geometry, overlap & alignment tolerance (`<= align_tol_in`)
    if isinstance(plan_d, dict):
        pw_raw = plan_d.get("page_w_in")
        ph_raw = plan_d.get("page_h_in")
        pw = float(pw_raw) if isinstance(pw_raw, (int, float)) and not isinstance(pw_raw, bool) else 0.0
        ph = float(ph_raw) if isinstance(ph_raw, (int, float)) and not isinstance(ph_raw, bool) else 0.0
        if not math.isfinite(pw) or not math.isfinite(ph) or pw <= 0.0 or ph <= 0.0:
            _add("ERROR_LAYOUT_INSUFFICIENT_SPACE", "layout_plan.page", f"Invalid non-positive page dimensions ({pw} x {ph} in).")

        placements_raw = plan_d.get("placements") or []
        placed: List[Dict[str, Any]] = []
        for idx, pl in enumerate(placements_raw):
            pl_d = _obj_to_plain_dict(pl)
            if not pl_d:
                continue
            pid = str(pl_d.get("panel_id") or f"panel_{idx + 1}")
            rect = pl_d.get("rect_in")
            if not isinstance(rect, (list, tuple)) or len(rect) != 4:
                _add("ERROR_LAYOUT_NONPOSITIVE_PANEL", pid, f"Placement '{pid}' is missing a 4-tuple `rect_in`.")
                continue
            vals = [float(v) for v in rect]
            l_in, t_in, w_in, h_in = vals
            if any(not math.isfinite(v) for v in vals) or w_in <= 0.0 or h_in <= 0.0:
                _add("ERROR_LAYOUT_NONPOSITIVE_PANEL", pid, f"Panel '{pid}' has non-positive or non-finite rect_in={vals}.")
                continue
            if w_in <= min_panel_in or h_in <= min_panel_in:
                _add(
                    "ERROR_LAYOUT_INSUFFICIENT_SPACE",
                    pid,
                    f"Panel '{pid}' physical size ({w_in:.3f} x {h_in:.3f} in) is <= minimum {min_panel_in:.2f} in.",
                )
            if pw > 0.0 and ph > 0.0:
                if l_in < -align_tol_in or t_in < -align_tol_in or (l_in + w_in) > pw + align_tol_in or (t_in + h_in) > ph + align_tol_in:
                    _add(
                        "ERROR_LAYOUT_OUT_OF_BOUNDS",
                        pid,
                        f"Panel '{pid}' rect_in={vals} extends outside page bounds ({pw:.3f} x {ph:.3f} in).",
                    )
            placed.append({"panel_id": pid, "rect": (l_in, t_in, w_in, h_in), "plan": pl_d})

        # Pairwise physical overlap check (strictly `> align_tol_in` so touching gap_mm=0 edges pass cleanly)
        for i in range(len(placed)):
            p1 = placed[i]
            l1, t1, w1, h1 = p1["rect"]
            for j in range(i + 1, len(placed)):
                p2 = placed[j]
                l2, t2, w2, h2 = p2["rect"]
                ox = min(l1 + w1, l2 + w2) - max(l1, l2)
                oy = min(t1 + h1, t2 + h2) - max(t1, t2)
                if ox > align_tol_in and oy > align_tol_in:
                    _add(
                        "ERROR_LAYOUT_PANEL_OVERLAP",
                        f"{p1['panel_id']}+{p2['panel_id']}",
                        f"Panels '{p1['panel_id']}' and '{p2['panel_id']}' overlap physically by {ox:.4f} x {oy:.4f} in.",
                    )

        # Shared legend band bounds & non-overlap check
        leg_rect = plan_d.get("legend_rect_in")
        if isinstance(leg_rect, (list, tuple)) and len(leg_rect) == 4:
            ll, lt, lw, lh = [float(v) for v in leg_rect]
            if not all(math.isfinite(v) for v in (ll, lt, lw, lh)) or lw <= 0.0 or lh <= 0.0:
                _add("ERROR_LAYOUT_NONPOSITIVE_PANEL", "layout_plan.legend", f"Invalid shared legend_rect_in={list(leg_rect)}.")
            else:
                if pw > 0.0 and ph > 0.0 and (ll < -align_tol_in or lt < -align_tol_in or ll + lw > pw + align_tol_in or lt + lh > ph + align_tol_in):
                    _add("ERROR_LAYOUT_OUT_OF_BOUNDS", "layout_plan.legend", f"Shared legend rect {list(leg_rect)} exceeds page bounds ({pw:.3f} x {ph:.3f} in).")
                for p_it in placed:
                    pl_l, pl_t, pl_w, pl_h = p_it["rect"]
                    ox = min(ll + lw, pl_l + pl_w) - max(ll, pl_l)
                    oy = min(lt + lh, pl_t + pl_h) - max(lt, pl_t)
                    if ox > align_tol_in and oy > align_tol_in:
                        _add(
                            "ERROR_LAYOUT_PANEL_OVERLAP",
                            f"legend+{p_it['panel_id']}",
                            f"Shared legend overlaps panel '{p_it['panel_id']}' by {ox:.4f} x {oy:.4f} in.",
                        )

        # plot_area alignment tolerance checks (`<= align_tol_in`) across shared column/row tracks
        if align_mode == "plot_area" and len(placed) >= 2:
            by_col_left: Dict[int, List[tuple[str, float]]] = {}
            by_col_right: Dict[int, List[tuple[str, float]]] = {}
            by_row_top: Dict[int, List[tuple[str, float]]] = {}
            by_row_bottom: Dict[int, List[tuple[str, float]]] = {}

            col_tracks = plan_d.get("col_tracks_in")
            row_tracks = plan_d.get("row_tracks_in")

            for p_it in placed:
                pid = p_it["panel_id"]
                l_in, t_in, w_in, h_in = p_it["rect"]
                pl_d = p_it["plan"]
                if isinstance(pl_d, dict) and pl_d.get("row") is not None and pl_d.get("col") is not None:
                    grid_pos = (
                        int(pl_d["row"]),
                        int(pl_d["col"]),
                        max(1, int(pl_d.get("row_span", 1) or 1)),
                        max(1, int(pl_d.get("col_span", 1) or 1)),
                    )
                else:
                    grid_pos = panel_grid.get(pid)
                if grid_pos is None:
                    continue
                r, c, rs, cs = grid_pos
                by_col_left.setdefault(c, []).append((pid, l_in))
                by_col_right.setdefault(c + cs, []).append((pid, l_in + w_in))
                by_row_top.setdefault(r, []).append((pid, t_in))
                by_row_bottom.setdefault(r + rs, []).append((pid, t_in + h_in))

                if isinstance(col_tracks, (list, tuple)) and 0 <= c and (c + cs - 1) < len(col_tracks):
                    exp_l = float(col_tracks[c][0])
                    exp_r = float(col_tracks[c + cs - 1][0]) + float(col_tracks[c + cs - 1][1])
                    if abs(l_in - exp_l) > align_tol_in or abs((l_in + w_in) - exp_r) > align_tol_in:
                        _add(
                            "ERROR_LAYOUT_ALIGNMENT_DRIFT",
                            pid,
                            f"Panel '{pid}' X bounds [{l_in:.5f}, {l_in+w_in:.5f}] drifted from col_tracks [{exp_l:.5f}, {exp_r:.5f}] (> {align_tol_in} in).",
                        )
                if isinstance(row_tracks, (list, tuple)) and 0 <= r and (r + rs - 1) < len(row_tracks):
                    exp_t = float(row_tracks[r][0])
                    exp_b = float(row_tracks[r + rs - 1][0]) + float(row_tracks[r + rs - 1][1])
                    if abs(t_in - exp_t) > align_tol_in or abs((t_in + h_in) - exp_b) > align_tol_in:
                        _add(
                            "ERROR_LAYOUT_ALIGNMENT_DRIFT",
                            pid,
                            f"Panel '{pid}' Y bounds [{t_in:.5f}, {t_in+h_in:.5f}] drifted from row_tracks [{exp_t:.5f}, {exp_b:.5f}] (> {align_tol_in} in).",
                        )

            for edge_label, edge_map in (
                ("col_left", by_col_left),
                ("col_right", by_col_right),
                ("row_top", by_row_top),
                ("row_bottom", by_row_bottom),
            ):
                for idx_k, members in edge_map.items():
                    if len(members) < 2:
                        continue
                    vals_e = [v for _, v in members]
                    drift = max(vals_e) - min(vals_e)
                    if drift > align_tol_in:
                        names = ",".join(m for m, _ in members)
                        _add(
                            "ERROR_LAYOUT_ALIGNMENT_DRIFT",
                            f"{edge_label}[{idx_k}]",
                            f"plot_area alignment drift of {drift:.5f} in (> {align_tol_in} in) across {names}.",
                        )

        # Verify solved AxisPlan consistency within each share group
        for axis_which, ax_plan_key in (("x", "x_plan"), ("y", "y1_plan")):
            by_sg: Dict[str, List[tuple[str, Dict[str, Any]]]] = {}
            for p_it in placed:
                ax_p = _obj_to_plain_dict(p_it["plan"].get(ax_plan_key))
                if ax_p and ax_p.get("share_group"):
                    by_sg.setdefault(str(ax_p["share_group"]), []).append((p_it["panel_id"], ax_p))
            for sg, items in by_sg.items():
                if len(items) < 2:
                    continue
                ref_pid, ref_ax = items[0]
                ref_lim = _norm_limits_pair(ref_ax.get("limits"))
                ref_sc = _norm_axis_scale_tok(ref_ax.get("scale"))
                ref_inv = bool(ref_ax.get("invert", False))
                for pid, ax_p in items[1:]:
                    cur_lim = _norm_limits_pair(ax_p.get("limits"))
                    if ref_lim and cur_lim and (abs(ref_lim[0] - cur_lim[0]) > 1e-6 or abs(ref_lim[1] - cur_lim[1]) > 1e-6):
                        _add(
                            "ERROR_LAYOUT_SHARED_AXIS_CONFLICT",
                            f"{sg}:{ref_pid}+{pid}",
                            f"Solved shared {axis_which}-axis limits differ in group '{sg}': {ref_pid}={ref_lim} vs {pid}={cur_lim}.",
                        )
                    if _norm_axis_scale_tok(ax_p.get("scale")) != ref_sc or bool(ax_p.get("invert", False)) != ref_inv:
                        _add(
                            "ERROR_LAYOUT_SHARED_AXIS_CONFLICT",
                            f"{sg}:{ref_pid}+{pid}",
                            f"Solved shared {axis_which}-axis scale/invert differs in group '{sg}'.",
                        )

    return findings


def _flatten_exported_file_paths(raw: Any) -> List[Path]:
    """Recursively collect file paths from a path, sequence of paths, or nested mapping."""
    out: List[Path] = []
    if raw is None:
        return out
    if isinstance(raw, (str, Path)):
        s = str(raw).strip()
        if s:
            out.append(Path(s))
        return out
    if isinstance(raw, Mapping):
        for v in raw.values():
            out.extend(_flatten_exported_file_paths(v))
        return out
    if isinstance(raw, (list, tuple, set)):
        for item in raw:
            out.extend(_flatten_exported_file_paths(item))
        return out
    return out


def _read_image_dpi_pair(im: Any) -> Optional[tuple[float, float]]:
    """Extract `(dpi_x, dpi_y)` from Pillow `.info['dpi']` or TIFF XResolution/YResolution tags."""
    raw_dpi = im.info.get("dpi")
    if isinstance(raw_dpi, (list, tuple)) and len(raw_dpi) >= 2:
        try:
            dx, dy = float(raw_dpi[0]), float(raw_dpi[1])
            if math.isfinite(dx) and math.isfinite(dy) and dx > 0.0 and dy > 0.0:
                return (dx, dy)
        except (TypeError, ValueError):
            pass
    if hasattr(im, "tag_v2"):
        try:
            xr = im.tag_v2.get(282)
            yr = im.tag_v2.get(283)
            unit = int(im.tag_v2.get(296, 2) or 2)
            if xr is not None and yr is not None:
                dx, dy = float(xr), float(yr)
                if unit == 3:  # pixels per centimeter -> DPI
                    dx *= 2.54
                    dy *= 2.54
                if math.isfinite(dx) and math.isfinite(dy) and dx > 0.0 and dy > 0.0:
                    return (dx, dy)
        except Exception:
            pass
    return None


def _is_full_bleed_matrix_fig(fig_d: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(fig_d, dict):
        return False
    for pnl in fig_d.get("panels") or []:
        if not isinstance(pnl, dict):
            continue
        for ly in pnl.get("layers") or []:
            if isinstance(ly, dict) and str(ly.get("mark") or "").strip().lower() in (
                "contour_pseudocolor",
                "matrix_heatmap",
                "heatmap",
            ):
                return True
    return False


def _detect_isolated_stray_border_line(
    rgb_u8: Any,
    fg_mask: Any,
    bg_rgb: Any,
) -> Optional[str]:
    """
    Detect an axis-aligned dark (`gray < 45`) 1-4 px line spanning >= 90% of canvas width/height
    with >= 98% solid continuity that is isolated from the main ink body by a completely blank band
    of >= max(6 px, 2% short_edge). Returns a short description or None.
    """
    import numpy as np

    h, w = int(rgb_u8.shape[0]), int(rgb_u8.shape[1])
    if h < 24 or w < 24:
        return None
    bg_gray = float(0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2])
    if bg_gray <= 180.0:
        return None

    gray = 0.299 * rgb_u8[:, :, 0] + 0.587 * rgb_u8[:, :, 1] + 0.114 * rgb_u8[:, :, 2]
    dark = gray < 45.0
    iso_gap = max(6, int(round(0.02 * min(h, w))))

    def _scan_axis(dark_2d: Any, fg_2d: Any, axis_label: str) -> Optional[str]:
        n_rows, n_cols = int(dark_2d.shape[0]), int(dark_2d.shape[1])
        row_dark_frac = dark_2d.mean(axis=1)
        row_has_fg = fg_2d.any(axis=1)
        cand_rows = np.where(row_dark_frac >= 0.90)[0]
        if cand_rows.size == 0:
            return None

        # Group contiguous candidate rows into bands
        runs: List[tuple[int, int]] = []
        r_start = int(cand_rows[0])
        r_prev = r_start
        for r_val in cand_rows[1:]:
            rv = int(r_val)
            if rv == r_prev + 1:
                r_prev = rv
            else:
                runs.append((r_start, r_prev))
                r_start = rv
                r_prev = rv
        runs.append((r_start, r_prev))

        for r0, r1 in runs:
            thickness = r1 - r0 + 1
            if thickness < 1 or thickness > 4:
                continue
            # Check >= 90% span with >= 98% solid continuity across the band
            band_any_dark = dark_2d[r0 : r1 + 1, :].any(axis=0)
            xs = np.where(band_any_dark)[0]
            if xs.size == 0:
                continue
            span = int(xs[-1] - xs[0] + 1)
            if span < int(round(0.90 * n_cols)):
                continue
            solidity = float(band_any_dark[xs[0] : xs[-1] + 1].mean())
            if solidity < 0.98:
                continue

            # Check isolation: a completely blank band of >= iso_gap on either side separating another ink body
            # Side 1: band near top, blank gap below it, and content further below
            below_start = r1 + 1
            below_end = min(n_rows, below_start + iso_gap)
            if (below_end - below_start) >= iso_gap and (not row_has_fg[below_start:below_end].any()):
                if below_end < n_rows and row_has_fg[below_end:].any():
                    return f"isolated {axis_label} dark line ({thickness}px, span={100.0 * span / n_cols:.1f}%) at pos {r0}..{r1}"
            # Side 2: band near bottom, blank gap above it, and content further above
            above_end = r0
            above_start = max(0, above_end - iso_gap)
            if (above_end - above_start) >= iso_gap and (not row_has_fg[above_start:above_end].any()):
                if above_start > 0 and row_has_fg[:above_start].any():
                    return f"isolated {axis_label} dark line ({thickness}px, span={100.0 * span / n_cols:.1f}%) at pos {r0}..{r1}"
        return None

    hit_h = _scan_axis(dark, fg_mask, "horizontal")
    if hit_h:
        return hit_h
    return _scan_axis(dark.T, fg_mask.T, "vertical")


def _extract_canvas_lu_pair(raw: Any) -> Optional[tuple[int, int]]:
    """Parse `[W, H]` or `{'width_lu': W, 'height_lu': H}` into `(W, H)` integers."""
    if isinstance(raw, Mapping):
        w = raw.get("width_lu")
        h = raw.get("height_lu")
        if w is not None and h is not None and not isinstance(w, bool) and not isinstance(h, bool):
            try:
                wf, hf = float(w), float(h)
                if math.isfinite(wf) and math.isfinite(hf):
                    return int(round(wf)), int(round(hf))
            except (TypeError, ValueError, OverflowError):
                return None
    elif isinstance(raw, (list, tuple)) and len(raw) == 2:
        if not isinstance(raw[0], bool) and not isinstance(raw[1], bool):
            try:
                wf, hf = float(raw[0]), float(raw[1])
                if math.isfinite(wf) and math.isfinite(hf):
                    return int(round(wf)), int(round(hf))
            except (TypeError, ValueError, OverflowError):
                return None
    return None


def _norm_rect_lu(raw: Any) -> Optional[tuple[int, int, int, int]]:
    """Parse `[L, T, W, H]` into 4 finite integer logical units (`1/1000 in`)."""
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        if any(isinstance(v, bool) for v in raw):
            return None
        try:
            vals = [float(v) for v in raw]
            if all(math.isfinite(v) for v in vals):
                return (
                    int(round(vals[0])),
                    int(round(vals[1])),
                    int(round(vals[2])),
                    int(round(vals[3])),
                )
        except (TypeError, ValueError, OverflowError):
            return None
    return None


def audit_compose_layout(
    opju_snapshot: Mapping[str, Any],
    *,
    compose_plan: Optional[Mapping[str, Any]] = None,
    compose_receipt: Optional[Mapping[str, Any]] = None,
    tol_lu: int = 2,
) -> Dict[str, Any]:
    """
    Audit an OriginPro native `LayoutPage` composition snapshot (`mode == 'compose_figure'`).
    Pure stdlib only (zero discipline-pack imports, zero Origin COM).

    Checks:
      1. `primary_layout` exists in `opju_snapshot['layouts']`, `page_unit == 1` (1/1000 in),
         positive canvas dims within `±tol_lu` of planned `canvas_lu`.
      2. Every planned panel object exists (`oc_type_id == 18` with non-empty `linked_graph`
         matching an imported graph in `graphs[]` for `opju_graph`/`inline_chart_grammar`;
         non-graph/non-tag image object for `image`), positive `W/H`, strictly within canvas
         bounds (`±tol_lu`), and aligned to planned `object_lu` (`±max(tol_lu, 4)` LU).
      3. Zero unintended panel-to-panel bbox overlaps (`> tol_lu` in both X and Y),
         respecting explicit `overlap_pairs`.
      4. Every enabled tag (`oc_type_id in (2, 34)`: native vector SVG `GROBJ_TN_PATHS=34` or
         `GROBJ_TN_TEXT=2` fallback) exists with matching text, `bold == True`
         (when requested), `attach == 1` (`ATTACH_TO_PAGE`), inside canvas bounds.
      5. Every referenced `GraphPage` in `graphs[]` has `plot_count > 0` and `broken_plots == 0`.
    """
    blocking_errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    layouts_meta: Dict[str, Dict[str, Any]] = {}
    tol = max(0, int(tol_lu))
    bbox_tol = max(tol, 4)

    def _add_err(code: str, detail: str, **extra: Any) -> None:
        item: Dict[str, Any] = {"level": "error", "code": code, "detail": detail}
        for k, v in extra.items():
            if v is not None:
                item[k] = v
        blocking_errors.append(item)

    def _add_warn(code: str, detail: str, **extra: Any) -> None:
        item: Dict[str, Any] = {"level": "warning", "code": code, "detail": detail}
        for k, v in extra.items():
            if v is not None:
                item[k] = v
        warnings.append(item)

    snap_d = dict(opju_snapshot) if isinstance(opju_snapshot, Mapping) else {}
    plan_d = dict(compose_plan) if isinstance(compose_plan, Mapping) else {}
    rec_d = dict(compose_receipt) if isinstance(compose_receipt, Mapping) else {}

    # Build graph inventory lookup from opju_snapshot['graphs']
    graphs_by_ci: Dict[str, Dict[str, Any]] = {}
    raw_graphs = snap_d.get("graphs")
    if isinstance(raw_graphs, (list, tuple)):
        for g in raw_graphs:
            if isinstance(g, Mapping):
                gn = str(g.get("graph_name") or "").strip()
                if gn:
                    graphs_by_ci[gn.lower()] = dict(g)
    elif isinstance(raw_graphs, Mapping):
        for gk, gv in raw_graphs.items():
            if isinstance(gv, Mapping):
                gd = dict(gv)
                gn = str(gd.get("graph_name") or gk).strip()
                if gn:
                    graphs_by_ci[gn.lower()] = gd

    raw_layouts = snap_d.get("layouts")
    layout_list: List[Dict[str, Any]] = (
        [dict(ly) for ly in raw_layouts if isinstance(ly, Mapping)]
        if isinstance(raw_layouts, (list, tuple))
        else []
    )
    prim_lay = snap_d.get("primary_layout")
    prim_name = (
        str(prim_lay.get("name") or "").strip()
        if isinstance(prim_lay, Mapping)
        else (str(prim_lay).strip() if isinstance(prim_lay, str) else "")
    )
    if not prim_name and rec_d.get("layout_name"):
        prim_name = str(rec_d["layout_name"]).strip()

    if not layout_list:
        _add_err(
            "ERR_COMPOSE_LAYOUT",
            f"Compose snapshot is missing LayoutPage inventory (`layouts[]` empty; expected primary layout {prim_name!r}).",
        )
        return {
            "schema_version": 1,
            "status": "error",
            "passed": False,
            "blocking_errors": blocking_errors,
            "warnings": warnings,
            "findings": [*blocking_errors, *warnings],
            "layouts": layouts_meta,
        }

    if prim_name:
        if not any(str(ly.get("name") or "").strip().lower() == prim_name.lower() for ly in layout_list):
            _add_err(
                "ERR_COMPOSE_LAYOUT",
                f"Primary LayoutPage {prim_name!r} not found in opju_snapshot['layouts'].",
            )

    planned_canvas_lu = _extract_canvas_lu_pair(rec_d.get("canvas_lu")) or _extract_canvas_lu_pair(plan_d.get("canvas_lu"))
    planned_panels_raw = rec_d.get("panels")
    if not isinstance(planned_panels_raw, (list, tuple)):
        planned_panels_raw = plan_d.get("placements")
    planned_panels: List[Dict[str, Any]] = (
        [dict(p) for p in planned_panels_raw if isinstance(p, Mapping)]
        if isinstance(planned_panels_raw, (list, tuple))
        else []
    )

    # Map panel_id <-> object_name (case-insensitive) for overlap_pairs normalization
    id_to_aliases: Dict[str, set[str]] = {}
    obj_to_pid: Dict[str, str] = {}
    for p_exp in planned_panels:
        pid = str(p_exp.get("panel_id") or "").strip()
        onm = str(p_exp.get("object_name") or "").strip()
        if pid:
            s_al = id_to_aliases.setdefault(pid.lower(), {pid.lower()})
            if onm:
                s_al.add(onm.lower())
                obj_to_pid[onm.lower()] = pid
        if onm:
            s_al2 = id_to_aliases.setdefault(onm.lower(), {onm.lower()})
            if pid:
                s_al2.add(pid.lower())

    def _build_allowed_overlap_set(extra_pairs: Any) -> set[tuple[str, str]]:
        out_set: set[tuple[str, str]] = set()
        for src_pairs in (plan_d.get("overlap_pairs"), rec_d.get("overlap_pairs"), extra_pairs):
            if not isinstance(src_pairs, (list, tuple)):
                continue
            for pair in src_pairs:
                if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                    continue
                a_k = str(pair[0] or "").strip().lower()
                b_k = str(pair[1] or "").strip().lower()
                if not a_k or not b_k or a_k == b_k:
                    continue
                a_set = id_to_aliases.get(a_k, {a_k})
                b_set = id_to_aliases.get(b_k, {b_k})
                for x in a_set:
                    for y in b_set:
                        out_set.add((x, y))
                        out_set.add((y, x))
        return out_set

    referenced_graphs_ci: set[str] = set()

    for ly in layout_list:
        lname = str(ly.get("name") or "Layout").strip()
        is_primary_lay = (not prim_name) or (lname.lower() == prim_name.lower())
        page_unit = ly.get("page_unit")
        if isinstance(page_unit, bool) or page_unit != 1:
            _add_err(
                "ERR_COMPOSE_LAYOUT",
                f"LayoutPage '{lname}' must use logical page_unit=1 (1/1000 in), got {page_unit!r}.",
                graph=lname,
            )

        raw_cw = ly.get("width_lu")
        raw_ch = ly.get("height_lu")
        cw_lu, ch_lu = 0, 0
        if not isinstance(raw_cw, bool) and not isinstance(raw_ch, bool):
            try:
                cwf = float(raw_cw or 0)
                chf = float(raw_ch or 0)
                if math.isfinite(cwf) and math.isfinite(chf):
                    cw_lu, ch_lu = int(round(cwf)), int(round(chf))
            except (TypeError, ValueError, OverflowError):
                cw_lu, ch_lu = 0, 0
        if cw_lu <= 0 or ch_lu <= 0:
            _add_err(
                "ERR_COMPOSE_LAYOUT",
                f"LayoutPage '{lname}' has non-positive logical dimensions ({cw_lu}x{ch_lu} LU).",
                graph=lname,
            )
        elif is_primary_lay and planned_canvas_lu is not None:
            pw_lu, ph_lu = planned_canvas_lu
            if abs(cw_lu - pw_lu) > tol or abs(ch_lu - ph_lu) > tol:
                _add_err(
                    "ERR_COMPOSE_LAYOUT",
                    f"LayoutPage '{lname}' canvas ({cw_lu}x{ch_lu} LU) drifted from planned ({pw_lu}x{ph_lu} LU, tol ±{tol}).",
                    graph=lname,
                )

        raw_objs = ly.get("objects")
        objs: List[Dict[str, Any]] = (
            [dict(o) for o in raw_objs if isinstance(o, Mapping)]
            if isinstance(raw_objs, (list, tuple))
            else []
        )
        objs_by_ci: Dict[str, Dict[str, Any]] = {}
        for o in objs:
            onm = str(o.get("name") or "").strip()
            if onm:
                objs_by_ci[onm.lower()] = o

        panel_rects: List[tuple[str, str, tuple[int, int, int, int]]] = []
        linked_graph_count = 0
        image_obj_count = 0
        tag_obj_count = 0
        checked_obj_names_ci: set[str] = set()

        # Check all objects directly present in layout dump
        for o in objs:
            onm = str(o.get("name") or "").strip()
            onm_ci = onm.lower()
            oc_tid = o.get("oc_type_id")
            o_kind = str(o.get("kind") or "").strip().lower()
            rect_lu = _norm_rect_lu(o.get("rect_lu"))
            is_tag = (oc_tid == 2) or (o_kind == "tag") or onm_ci.startswith("tag_")

            if is_tag:
                tag_obj_count += 1
                attach_v = o.get("attach")
                if attach_v is not None:
                    attach_ok = False
                    if not isinstance(attach_v, bool):
                        try:
                            attach_ok = int(attach_v) == 1
                        except (TypeError, ValueError, OverflowError):
                            attach_ok = False
                    if not attach_ok:
                        _add_err(
                            "ERR_COMPOSE_LAYOUT",
                            f"Panel tag '{onm}' on LayoutPage '{lname}' has attach={attach_v!r} (expected 1 = ATTACH_TO_PAGE).",
                            graph=lname,
                            panel_id=obj_to_pid.get(onm_ci),
                        )
                if rect_lu is None:
                    _add_err(
                        "ERR_COMPOSE_LAYOUT",
                        f"Panel tag '{onm}' on LayoutPage '{lname}' is missing valid 4-element rect_lu.",
                        graph=lname,
                        panel_id=obj_to_pid.get(onm_ci),
                    )
                else:
                    tl, tt, tw, th = rect_lu
                    if tw <= 0 or th <= 0:
                        _add_err(
                            "ERR_COMPOSE_LAYOUT",
                            f"Panel tag '{onm}' on LayoutPage '{lname}' has non-positive size ({tw}x{th} LU).",
                            graph=lname,
                            panel_id=obj_to_pid.get(onm_ci),
                        )
                    elif cw_lu > 0 and ch_lu > 0:
                        if tl < -tol or tt < -tol or (tl + tw) > (cw_lu + tol) or (tt + th) > (ch_lu + tol):
                            _add_err(
                                "ERR_COMPOSE_LAYOUT",
                                f"Panel tag '{onm}' on LayoutPage '{lname}' rect_lu={rect_lu} lies outside canvas ({cw_lu}x{ch_lu} LU).",
                                graph=lname,
                            )
                continue

            # Non-tag panel object (live-linked graph or embedded image)
            if oc_tid == 18 or o_kind == "graph":
                linked_graph_count += 1
                if o.get("live_link") is False:
                    _add_err(
                        "ERR_COMPOSE_LAYOUT",
                        f"Graph object '{onm}' (oc_type_id={oc_tid}) on LayoutPage '{lname}' has live_link=False (not live-linked to a GraphPage).",
                        graph=lname,
                        panel_id=obj_to_pid.get(onm_ci),
                    )
                lg_name = str(o.get("linked_graph") or "").strip()
                if not lg_name:
                    _add_err(
                        "ERR_COMPOSE_LAYOUT",
                        f"Graph object '{onm}' (oc_type_id=18) on LayoutPage '{lname}' has empty linked_graph target.",
                        graph=lname,
                        panel_id=obj_to_pid.get(onm_ci),
                    )
                else:
                    referenced_graphs_ci.add(lg_name.lower())
                    if lg_name.lower() not in graphs_by_ci:
                        _add_err(
                            "ERR_COMPOSE_LAYOUT",
                            f"Graph object '{onm}' on LayoutPage '{lname}' links to missing GraphPage '{lg_name}' (not in opju_snapshot['graphs']).",
                            graph=lname,
                            panel_id=obj_to_pid.get(onm_ci),
                        )
            else:
                image_obj_count += 1

            if rect_lu is None:
                _add_err(
                    "ERR_COMPOSE_LAYOUT",
                    f"Panel object '{onm}' on LayoutPage '{lname}' is missing valid 4-element rect_lu.",
                    graph=lname,
                    panel_id=obj_to_pid.get(onm_ci),
                )
            else:
                ol, ot_v, ow, oh = rect_lu
                if ow <= 0 or oh <= 0:
                    _add_err(
                        "ERR_COMPOSE_LAYOUT",
                        f"Panel object '{onm}' on LayoutPage '{lname}' has non-positive size ({ow}x{oh} LU).",
                        graph=lname,
                        panel_id=obj_to_pid.get(onm_ci),
                    )
                if cw_lu > 0 and ch_lu > 0:
                    if ol < -tol or ot_v < -tol or (ol + ow) > (cw_lu + tol) or (ot_v + oh) > (ch_lu + tol):
                        _add_err(
                            "ERR_COMPOSE_LAYOUT",
                            f"Panel object '{onm}' on LayoutPage '{lname}' rect_lu={rect_lu} exceeds canvas ({cw_lu}x{ch_lu} LU, tol ±{tol}).",
                            graph=lname,
                            panel_id=obj_to_pid.get(onm_ci),
                        )
                panel_rects.append((onm, obj_to_pid.get(onm_ci, onm), rect_lu))

        # Planned panel & tag cross-verification on primary layout
        if is_primary_lay and planned_panels:
            for p_exp in planned_panels:
                pid = str(p_exp.get("panel_id") or "").strip()
                p_kind = str(p_exp.get("kind") or "").strip().lower()
                exp_obj_name = str(p_exp.get("object_name") or "").strip()
                exp_graph_name = str(p_exp.get("graph_name") or "").strip()
                exp_obj_lu = _norm_rect_lu(p_exp.get("object_lu"))

                matched_obj: Optional[Dict[str, Any]] = None
                if exp_obj_name:
                    matched_obj = objs_by_ci.get(exp_obj_name.lower())
                if matched_obj is None and pid:
                    # Fallback match by panel_id substring if object_name omitted in plan-only audit
                    for cand_k, cand_o in objs_by_ci.items():
                        if (
                            cand_k in checked_obj_names_ci
                            or cand_o.get("oc_type_id") == 2
                            or str(cand_o.get("kind") or "").strip().lower() == "tag"
                            or cand_k.startswith("tag_")
                        ):
                            continue
                        if cand_k == pid.lower() or cand_k.endswith(f"_{pid.lower()}"):
                            matched_obj = cand_o
                            break

                if matched_obj is None:
                    _add_err(
                        "ERR_COMPOSE_LAYOUT",
                        f"Planned panel '{pid}' (object={exp_obj_name or pid!r}) missing on LayoutPage '{lname}'.",
                        graph=lname,
                        panel_id=pid or None,
                    )
                else:
                    checked_obj_names_ci.add(str(matched_obj.get("name") or "").strip().lower())
                    m_tid = matched_obj.get("oc_type_id")
                    if p_kind in ("opju_graph", "inline_chart_grammar"):
                        if m_tid != 18:
                            _add_err(
                                "ERR_COMPOSE_LAYOUT",
                                f"Planned {p_kind} panel '{pid}' must be live-linked graph (oc_type_id=18), got oc_type_id={m_tid!r}.",
                                graph=lname,
                                panel_id=pid or None,
                            )
                        m_lg = str(matched_obj.get("linked_graph") or "").strip()
                        if exp_graph_name and m_lg and m_lg.lower() != exp_graph_name.lower():
                            _add_err(
                                "ERR_COMPOSE_LAYOUT",
                                f"Panel '{pid}' linked_graph={m_lg!r} does not match expected graph_name={exp_graph_name!r}.",
                                graph=lname,
                                panel_id=pid or None,
                            )
                    elif p_kind == "image":
                        if m_tid in (2, 18):
                            _add_err(
                                "ERR_COMPOSE_LAYOUT",
                                f"Planned image panel '{pid}' has unexpected oc_type_id={m_tid!r} on LayoutPage '{lname}'.",
                                graph=lname,
                                panel_id=pid or None,
                            )

                    act_lu = _norm_rect_lu(matched_obj.get("rect_lu"))
                    if act_lu is not None and exp_obj_lu is not None:
                        drift = max(abs(a - b) for a, b in zip(act_lu, exp_obj_lu))
                        if drift > bbox_tol:
                            _add_err(
                                "ERR_COMPOSE_LAYOUT",
                                f"Panel '{pid}' rect_lu={act_lu} drifted by {drift} LU from planned object_lu={exp_obj_lu} (tol ±{bbox_tol} LU).",
                                graph=lname,
                                panel_id=pid or None,
                            )

                # Tag verification
                exp_tag_txt = str(p_exp.get("tag") or "").strip()
                if exp_tag_txt:
                    exp_tag_obj = str(p_exp.get("tag_object_name") or f"Tag_{pid}").strip()
                    t_obj = objs_by_ci.get(exp_tag_obj.lower())
                    if t_obj is None:
                        _add_err(
                            "ERR_COMPOSE_LAYOUT",
                            f"Expected panel tag object '{exp_tag_obj}' ({exp_tag_txt!r}) missing on LayoutPage '{lname}'.",
                            graph=lname,
                            panel_id=pid or None,
                        )
                    else:
                        if t_obj.get("oc_type_id") is not None and t_obj.get("oc_type_id") not in (2, 34):
                            _add_err(
                                "ERR_COMPOSE_LAYOUT",
                                f"Panel tag '{exp_tag_obj}' has oc_type_id={t_obj.get('oc_type_id')!r} (expected 2 or 34).",
                                graph=lname,
                                panel_id=pid or None,
                            )
                        act_txt = str(t_obj.get("text") or "").strip()
                        if act_txt != exp_tag_txt:
                            _add_err(
                                "ERR_COMPOSE_LAYOUT",
                                f"Panel tag '{exp_tag_obj}' text mismatch: expected {exp_tag_txt!r}, got {act_txt!r}.",
                                graph=lname,
                                panel_id=pid or None,
                            )
                        if isinstance(t_obj.get("attach"), bool) or t_obj.get("attach") != 1:
                            _add_err(
                                "ERR_COMPOSE_LAYOUT",
                                f"Panel tag '{exp_tag_obj}' attach={t_obj.get('attach')!r} (expected 1 = ATTACH_TO_PAGE).",
                                graph=lname,
                                panel_id=pid or None,
                            )
                        exp_bold = p_exp.get("tag_bold", True)
                        if exp_bold is True and t_obj.get("bold") is not True:
                            _add_err(
                                "ERR_COMPOSE_LAYOUT",
                                f"Panel tag '{exp_tag_obj}' bold={t_obj.get('bold')!r} (expected True).",
                                graph=lname,
                                panel_id=pid or None,
                            )

        # Unintended panel-to-panel overlap check (respecting overlap_pairs)
        allowed_ov = _build_allowed_overlap_set(ly.get("overlap_pairs"))
        for i in range(len(panel_rects)):
            onm_a, pid_a, ra = panel_rects[i]
            al, at, aw, ah = ra
            ar, ab = al + aw, at + ah
            for j in range(i + 1, len(panel_rects)):
                onm_b, pid_b, rb = panel_rects[j]
                bl, bt, bw, bh = rb
                br, bb = bl + bw, bt + bh
                ox = min(ar, br) - max(al, bl)
                oy = min(ab, bb) - max(at, bt)
                if ox > tol and oy > tol:
                    ka1, ka2 = onm_a.lower(), pid_a.lower()
                    kb1, kb2 = onm_b.lower(), pid_b.lower()
                    is_allowed = any(
                        (x, y) in allowed_ov
                        for x in (ka1, ka2)
                        for y in (kb1, kb2)
                    )
                    if not is_allowed:
                        _add_err(
                            "ERR_COMPOSE_LAYOUT",
                            f"Unintended panel overlap ({ox}x{oy} LU) between '{pid_a}' ({ra}) and '{pid_b}' ({rb}) on LayoutPage '{lname}'.",
                            graph=lname,
                        )

        layouts_meta[lname] = {
            "page_unit": page_unit,
            "width_lu": cw_lu,
            "height_lu": ch_lu,
            "object_count": len(objs),
            "linked_graph_count": linked_graph_count,
            "image_object_count": image_obj_count,
            "tag_count": tag_obj_count,
        }

    # Check every graph referenced by LayoutPage panels has >= 1 valid plot and 0 broken plots
    for g_ci, g_snap in graphs_by_ci.items():
        if referenced_graphs_ci and g_ci not in referenced_graphs_ci:
            continue
        gname = str(g_snap.get("graph_name") or g_ci)
        total_plots = 0
        broken_plots = 0
        for ly_g in g_snap.get("layers") or []:
            if not isinstance(ly_g, Mapping) or ly_g.get("is_typography_overlay"):
                continue
            for pt in ly_g.get("plots") or []:
                if not isinstance(pt, Mapping) or pt.get("is_error_bar"):
                    continue
                total_plots += 1
                b_stat = str(pt.get("binding_status") or "").strip().lower()
                if b_stat == "broken" or (not b_stat and bool(pt.get("broken"))):
                    broken_plots += 1
        if total_plots == 0:
            _add_err(
                "ERR_COMPOSE_LAYOUT",
                f"Linked sub-graph '{gname}' on composed LayoutPage has 0 data plots.",
                graph=gname,
            )
        if broken_plots > 0:
            _add_err(
                "ERR_RENDER_BROKEN_PLOT",
                f"Linked sub-graph '{gname}' on composed LayoutPage has {broken_plots} broken data plot(s).",
                graph=gname,
            )

    status = "error" if blocking_errors else ("warn" if warnings else "pass")
    return {
        "schema_version": 1,
        "status": status,
        "passed": status in ("pass", "warn"),
        "blocking_errors": blocking_errors,
        "warnings": warnings,
        "findings": [*blocking_errors, *warnings],
        "layouts": layouts_meta,
    }


def audit_series_palette(fig_spec: Any) -> List[Dict[str, Any]]:
    """Inspect compiled series so discipline defaults and explicit overrides use the same test."""
    result = []
    for panel in (_obj_to_plain_dict(fig_spec) or {}).get("panels", []):
        seen: List[tuple[str, tuple[float, float, float]]] = []
        for layer in panel.get("layers", []):
            for series in layer.get("series", []):
                if series.get("matrix_z") is not None or (series.get("meta") or {}).get("skip_legend"):
                    continue
                color = series.get("color")
                if not color:
                    continue
                name = str(series.get("name") or color)
                try:
                    contrast, lab = ot.visual_color_metrics(color)
                except (TypeError, ValueError):
                    continue
                region = str(panel.get("panel_id") or "panel")
                if contrast < 1.8:
                    result.append(dict(level="warning", code="WARN_PALETTE_LOW_CONTRAST", region=region,
                                       detail=f"{region}: {name} ({color}) has {contrast:.2f}:1 contrast on white."))
                match = next(
                    ((prev_name, math.dist(prev_lab, lab)) for prev_name, prev_lab in seen
                     if prev_name != name and math.dist(prev_lab, lab) < 12),
                    None,
                )
                if match is not None:
                    prev_name, delta_e = match
                    result.append(dict(level="warning", code="WARN_PALETTE_LOW_SEPARATION", region=region,
                                       detail=f"{region}: {prev_name} and {name} have ΔE76={delta_e:.1f}."))
                seen.append((name, lab))
    return result


def _visual_axis_transform(axis, values):
    """Return normalized positions without joining gaps or guessing unknown readbacks."""
    import numpy as np

    limits = _norm_limits_pair(axis.get("limits") or [axis.get("from"), axis.get("to")])
    if not limits or limits[0] == limits[1] or axis.get("breaks") or axis.get("scale") is None:
        return None
    lo, hi = sorted(limits)
    scale = _norm_axis_scale_tok(axis["scale"])
    if scale == "log10" and lo > 0:
        lo, hi = math.log10(lo), math.log10(hi)
        with np.errstate(invalid="ignore", divide="ignore"):
            values = np.log10(values)
    elif scale != "linear":
        return None
    z = (values - lo) / (hi - lo)
    return 1 - z if axis.get("invert") or limits[0] > limits[1] else z


def _curve_hits_box(x, y, connect, box):
    """Slab intersection with the frame-clipped text box, including sparse line segments."""
    import numpy as np

    left, top, right, bottom = box
    if right <= left or bottom <= top:
        return False
    if np.any((x >= left) & (x <= right) & (y >= top) & (y <= bottom)):
        return True
    if not connect or len(x) < 2:
        return False
    valid = np.isfinite(x) & np.isfinite(y)
    mask = valid[:-1] & valid[1:]
    enter, leave = 0., 1.
    for arr, lo, hi in ((x, left, right), (y, top, bottom)):
        a, b = arr[:-1][mask], arr[1:][mask]
        delta = b - a
        fixed = delta == 0
        inside = (lo <= a) & (a <= hi)
        t0 = np.divide(lo-a, delta, out=np.zeros_like(delta), where=~fixed)
        t1 = np.divide(hi-a, delta, out=np.zeros_like(delta), where=~fixed)
        enter = np.maximum(enter, np.where(fixed, np.where(inside, 0., 2.), np.minimum(t0, t1)))
        leave = np.minimum(leave, np.where(fixed, 1., np.maximum(t0, t1)))
    return bool(np.any(enter <= leave))


_NUM_LABEL_RE = re.compile(r"^[+\-\u2212]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+\-\u2212]?\d+)?%?$")

_ALLOWED_LEGEND_STYLES: Tuple[str, ...] = (
    "interior_top",
    "corner_upper_right",
    "corner_upper_left",
    "corner_lower_right",
    "corner_lower_left",
    "shared_band",
)

VISUAL_PATCH_ALLOWED_KEYS: Tuple[str, ...] = (
    "legend_style",
    "x_axis.rotation",
    "x_axis.tick_policy.rotation",
    "y_headroom_pct",
    "marker_every",
    "line_only",
    "style_overrides.typography.tick_label_pt",
    "style_overrides.typography.legend_pt",
    "style_overrides.typography.callout_pt",
    "style_overrides.series_palette",
    "layout.gap_mm",
    "layout.margins_mm",
    "export.crop",
)


def _estimate_label_width_pt(label: Any, pt: float) -> float:
    """Estimate rendered horizontal width in pt, taking the widest line for wrapped labels."""
    text = str(label or "")
    lines = [ln for ln in text.splitlines() if ln] or [text]
    return float(pt) * max(
        (sum(1.0 if ord(c) > 255 else 0.52 for c in ln) for ln in lines),
        default=0.0,
    )


def _is_categorical_axis(axis: Mapping[str, Any], labels: Sequence[str]) -> bool:
    if axis.get("categories"):
        return True
    ax_kind = str(axis.get("axis_kind") or "").strip().lower()
    if ax_kind == "categorical":
        return True
    # Quantitative axis with explicit non-uniform custom tick_positions (e.g. band k-path Γ/M/K/Γ) is NOT categorical.
    if axis.get("tick_positions") and ax_kind != "categorical":
        return False
    non_empty = [str(v).strip() for v in labels if str(v).strip()]
    if len(non_empty) < 2:
        return False
    non_num = sum(1 for v in non_empty if not _NUM_LABEL_RE.match(v))
    return non_num >= max(1, len(non_empty) // 2)


def _resolve_active_typography_pt(
    fig_d: Optional[Mapping[str, Any]] = None,
    snap_d: Optional[Mapping[str, Any]] = None,
    export_spec: Optional[Mapping[str, Any]] = None,
    findings: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, float]:
    """Resolve active font sizes (tick_label_pt, legend_pt, callout_pt) for relative scaling."""
    resolved: Dict[str, Optional[float]] = {
        "tick_label_pt": None,
        "legend_pt": None,
        "callout_pt": None,
    }

    def _set_if_valid(key: str, raw: Any) -> None:
        if resolved[key] is not None or raw is None or isinstance(raw, bool):
            return
        try:
            val = float(raw)
            if math.isfinite(val) and 1.0 <= val <= 96.0:
                resolved[key] = val
        except (TypeError, ValueError):
            pass

    if isinstance(fig_d, Mapping):
        so = fig_d.get("style_overrides")
        if isinstance(so, Mapping):
            typo = so.get("typography")
            if isinstance(typo, Mapping):
                for k in ("tick_label_pt", "legend_pt", "callout_pt"):
                    _set_if_valid(k, typo.get(k))
        theme = fig_d.get("theme")
        if isinstance(theme, Mapping):
            on = theme.get("origin_native") if isinstance(theme.get("origin_native"), Mapping) else {}
            _set_if_valid("tick_label_pt", on.get("tick_label_pt") or theme.get("tick_label_size"))
            _set_if_valid("legend_pt", on.get("legend_pt") or theme.get("title_annot_size"))
            _set_if_valid(
                "callout_pt",
                on.get("callout_pt")
                or on.get("value_label_pt")
                or theme.get("callout_font_size")
                or theme.get("bar_value_label_size"),
            )
        js_raw = (
            fig_d.get("journal_spec")
            or (theme.get("journal_spec") if isinstance(theme, Mapping) else None)
            or (theme.get("_journal_spec_applied") if isinstance(theme, Mapping) else None)
        )
        if js_raw and any(v is None for v in resolved.values()):
            try:
                js_key = str(js_raw).strip().lower()
                js_aliases = getattr(ot, "_JOURNAL_SPEC_ALIASES", {}) or {}
                js_key = js_aliases.get(js_key, js_key)
                js_tbl = ot.load_journal_specs()
                js_entry = js_tbl.get(js_key) if isinstance(js_tbl, Mapping) else None
                if isinstance(js_entry, Mapping):
                    _set_if_valid("tick_label_pt", js_entry.get("tick_label_pt"))
                    _set_if_valid("legend_pt", js_entry.get("legend_pt"))
                    _set_if_valid("callout_pt", js_entry.get("callout_pt") or js_entry.get("legend_pt"))
            except Exception:
                pass

    if isinstance(snap_d, Mapping) and any(v is None for v in resolved.values()):
        raw_g = snap_d.get("graphs")
        g_list = list(raw_g) if isinstance(raw_g, (list, tuple)) else (list(raw_g.values()) if isinstance(raw_g, Mapping) else [])
        for g in g_list:
            if not isinstance(g, Mapping):
                continue
            for ly in g.get("layers") or []:
                if not isinstance(ly, Mapping):
                    continue
                axes = ly.get("axes")
                if isinstance(axes, Mapping):
                    for ax_k in ("x", "y"):
                        ax_d = axes.get(ax_k)
                        if isinstance(ax_d, Mapping):
                            _set_if_valid("tick_label_pt", ax_d.get("tick_label_pt"))
                for vo in ly.get("visual_objects") or []:
                    if not isinstance(vo, Mapping):
                        continue
                    vk = str(vo.get("kind") or "").strip().lower()
                    if vk == "legend":
                        _set_if_valid("legend_pt", vo.get("fsize_pt"))
                    elif vk in ("text", "peak_label", "data_label", "value_label", "callout"):
                        _set_if_valid("callout_pt", vo.get("fsize_pt"))

    if findings and resolved["tick_label_pt"] is None:
        for item in findings:
            if isinstance(item, Mapping):
                _set_if_valid("tick_label_pt", item.get("tick_label_pt"))

    # Physical page width fallback so compact journal figures never fall back to slide scale
    width_mm: Optional[float] = None
    for cand in (
        (export_spec or {}).get("target_width_mm") if isinstance(export_spec, Mapping) else None,
        ((export_spec or {}).get("target_width_in") * 25.4)
        if isinstance(export_spec, Mapping) and isinstance((export_spec or {}).get("target_width_in"), (int, float))
        else None,
        (fig_d or {}).get("width_mm") if isinstance(fig_d, Mapping) else None,
        ((fig_d or {}).get("theme") or {}).get("width_mm") if isinstance(fig_d, Mapping) and isinstance(fig_d.get("theme"), Mapping) else None,
    ):
        if cand is not None and not isinstance(cand, bool):
            try:
                fv = float(cand)
                if math.isfinite(fv) and fv > 0.0:
                    width_mm = fv
                    break
            except (TypeError, ValueError):
                pass
    if width_mm is None and isinstance(snap_d, Mapping):
        raw_g = snap_d.get("graphs")
        g_list = list(raw_g) if isinstance(raw_g, (list, tuple)) else (list(raw_g.values()) if isinstance(raw_g, Mapping) else [])
        for g in g_list:
            if isinstance(g, Mapping) and g.get("page_width_in"):
                try:
                    pw = float(g["page_width_in"])
                    if math.isfinite(pw) and pw > 0.0:
                        width_mm = pw * 25.4
                        break
                except (TypeError, ValueError):
                    pass

    if width_mm is not None and width_mm <= 110.0:
        defaults = {"tick_label_pt": 7.0, "legend_pt": 6.5, "callout_pt": 6.5}
    elif width_mm is not None and width_mm <= 195.0:
        defaults = {"tick_label_pt": 8.0, "legend_pt": 7.5, "callout_pt": 7.5}
    else:
        defaults = {"tick_label_pt": 10.0, "legend_pt": 10.0, "callout_pt": 10.0}

    return {k: float(resolved[k] if resolved[k] is not None else defaults[k]) for k in defaults}


def _shrink_font_pt(cur_pt: float, *, factor: float = 0.85, floor_pt: float = 5.5) -> Optional[float]:
    """Compute a strictly smaller relative font size, never enlarging an already smaller journal font."""
    if not math.isfinite(cur_pt) or cur_pt <= floor_pt:
        return None
    target = max(floor_pt, round(float(cur_pt) * float(factor), 1))
    if target >= cur_pt:
        return None
    return target


def _audit_axis_space(axis, key, span_pt, bounds, region, warn, error=None, metrics_out=None):
    import numpy as np

    limits = _norm_limits_pair(axis.get("limits") or [axis.get("from"), axis.get("to")])
    policy = axis.get("tick_policy") or {}
    labels = [str(v) for v in (axis.get("categories") or axis.get("tick_labels") or [])]
    raw_tpos_cnt = axis.get("tick_positions")
    step = axis.get("major_step")
    count = axis.get("tick_count") or len(labels) or (
        len(raw_tpos_cnt) if isinstance(raw_tpos_cnt, (list, tuple)) else 0
    )
    if not count and limits and step and step > 0 and axis.get("scale") == "linear":
        count = int(min(1e9, abs(limits[1] - limits[0]) / step + 1.001))
        labels = [f"{v:g}" for v in (*limits, step)]
    pt = float(axis.get("tick_label_pt") or 10)
    raw_rot = axis.get("rotation")
    if raw_rot is None:
        raw_rot = policy.get("rotation")
    angle_deg = float(raw_rot or 0.0)
    angle = math.radians(angle_deg)
    max_w = max((_estimate_label_width_pt(label, pt) for label in labels), default=pt * 2.0)
    a, b = abs(math.cos(angle)), abs(math.sin(angle))
    # Parallel rotated labels can overlap in projection while remaining separated vertically.
    extent = min(max_w / max(.001, a), pt * 1.1 / max(.001, b)) if key == "x" else pt * 1.12
    long_decimal = any(re.search(r"\.\d{7,}", v) for v in labels)
    is_cat = _is_categorical_axis(axis, labels)
    proj_ratio = (extent * (count - 1) / span_pt) if (count > 1 and span_pt > 0) else 0.0

    sum_w = 0.0
    cat_span_ratio = 0.0
    if key == "x" and is_cat and count > 1 and span_pt > 0:
        if labels:
            sum_w = sum(_estimate_label_width_pt(lbl, pt) for lbl in labels)
            if count > len(labels):
                sum_w *= float(count) / float(len(labels))
        else:
            sum_w = max_w * float(count)
        if abs(angle_deg) < 10.0:
            cat_span_ratio = sum_w / span_pt
        else:
            avg_w = sum_w / max(1, count)
            rot_ext = min(avg_w / max(.001, a), pt * 1.1 / max(.001, b))
            cat_span_ratio = (rot_ext * count) / span_pt

    eff_ratio = max(proj_ratio, cat_span_ratio) if (key == "x" and is_cat) else proj_ratio
    # Local pairwise crowding check for non-uniform quantitative custom tick positions (e.g. closely spaced k-points).
    raw_tpos = axis.get("tick_positions")
    if (
        isinstance(raw_tpos, (list, tuple))
        and len(raw_tpos) >= 2
        and limits is not None
        and span_pt > 0
        and abs(limits[1] - limits[0]) > 1e-12
    ):
        tpos_pairs = [
            (float(v), labels[i_tp] if i_tp < len(labels) else f"{float(v):g}")
            for i_tp, v in enumerate(raw_tpos)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
        ]
        if len(tpos_pairs) >= 2:
            tpos_pairs.sort(key=lambda item: item[0])
            tot_lim_span = abs(float(limits[1]) - float(limits[0]))
            local_max_r = 0.0
            for idx_tp in range(len(tpos_pairs) - 1):
                p_i, l_i = tpos_pairs[idx_tp]
                p_j, l_j = tpos_pairs[idx_tp + 1]
                d_pt = span_pt * (abs(p_j - p_i) / tot_lim_span)
                if d_pt <= 1e-6:
                    local_max_r = max(local_max_r, 10.0)
                    continue
                if key == "x":
                    w_i = min(_estimate_label_width_pt(l_i, pt) / max(0.001, a), pt * 1.1 / max(0.001, b))
                    w_j = min(_estimate_label_width_pt(l_j, pt) / max(0.001, a), pt * 1.1 / max(0.001, b))
                    pair_r = (0.5 * (w_i + w_j)) / d_pt
                else:
                    pair_r = (pt * 1.12) / d_pt
                local_max_r = max(local_max_r, pair_r)
            eff_ratio = max(eff_ratio, local_max_r)
    if isinstance(metrics_out, dict):
        prev_r = float((metrics_out.get(key) or {}).get("ratio") or 0.0)
        if key not in metrics_out or eff_ratio >= prev_r:
            metrics_out[key] = {
                "ratio": round(eff_ratio, 2),
                "rotation_deg": round(angle_deg, 1),
                "count": int(count),
                "categorical": bool(is_cat),
                "tick_label_pt": round(pt, 2),
            }

    if policy.get("show_labels") is not False:
        severe_cat_overlap = (
            key == "x"
            and is_cat
            and abs(angle_deg) < 10.0
            and count > 1
            and span_pt > 0
            and cat_span_ratio > 1.35
        )
        if severe_cat_overlap and callable(error):
            error(
                "ERR_VISUAL_TICK_OVERLAP",
                f"{region}.x: {count} unrotated categorical X-tick labels at {pt:g} pt span {sum_w:.0f} pt "
                f"across {span_pt:.0f} pt ({cat_span_ratio:.2f}x > 1.35x); rotate 45°, wrap labels, or use horizontal bars.",
                axis="x",
                crowding_ratio=round(cat_span_ratio, 2),
                tick_label_pt=pt,
                rotation_deg=round(angle_deg, 1),
            )
            warn(
                "WARN_VISUAL_TICK_CROWDING",
                f"{region}.{key}: {count} ticks at {pt:g} pt across {span_pt:.0f} pt risk overlap.",
                axis=key,
                crowding_ratio=round(cat_span_ratio, 2),
                tick_label_pt=pt,
                superseded_by="ERR_VISUAL_TICK_OVERLAP",
            )
        elif long_decimal or (count > 1 and span_pt > 0 and eff_ratio > 1.05):
            warn(
                "WARN_VISUAL_TICK_CROWDING",
                f"{region}.{key}: {count} ticks at {pt:g} pt across {span_pt:.0f} pt"
                + (" with excessive decimals." if long_decimal else " risk overlap."),
                axis=key,
                crowding_ratio=round(eff_ratio, 2),
                tick_label_pt=pt,
                rotation_deg=round(angle_deg, 1),
            )
    if not bounds or axis.get("categories") or axis.get("breaks"):
        return
    low, high = min(v[0] for v in bounds), max(v[1] for v in bounds)
    if high <= low:
        return
    z = _visual_axis_transform(axis, np.array([low, high], dtype=float))
    hint = None
    path = axis.get("_config_path")
    if low > 0 and high / low >= 1000 and axis.get("scale") == "linear":
        reason = "positive data span at least three decades on a linear axis"
        if path and not axis.get("_manual_limits"):
            hint = {"op": "add", "path": path + "/scale", "value": "log10"}
    elif z is not None and np.isfinite(z).all() and abs(z[1]-z[0]) < .2:
        reason = f"data occupy only {abs(z[1]-z[0]):.1%} of the visible range"
    else:
        return
    if path and axis.get("_manual_limits"):
        hint = {"op": "remove", "path": path + "/limits"}
    warn("WARN_DATA_COMPRESSED", f"{region}.{key}: {reason}.", axis=key, config_patch_hint=hint)


def _audit_axis_title_clearance(rect, objects, transforms, page, region, error, warn):
    """Detect geometric collisions between axis titles (XB/YL/YR) and tick-label bands."""
    pw_in, ph_in = float(page[0] or 0.0), float(page[1] or 0.0)
    if pw_in <= 0.0 or ph_in <= 0.0 or not objects:
        return
    fl, ft, fw, fh = rect
    fr, fb = fl + fw, ft + fh

    x_ax = transforms.get("x") or {}
    y_ax = transforms.get("y") or {}
    x_pol = x_ax.get("tick_policy") or {}
    y_pol = y_ax.get("tick_policy") or {}
    x_pt = float(x_ax.get("tick_label_pt") or 10.0)
    y_pt = float(y_ax.get("tick_label_pt") or 10.0)
    x_rot = float(x_ax.get("rotation") if x_ax.get("rotation") is not None else (x_pol.get("rotation") or 0.0))
    x_labels = [str(v) for v in (x_ax.get("categories") or x_ax.get("tick_labels") or [])]
    y_labels = [str(v) for v in (y_ax.get("categories") or y_ax.get("tick_labels") or [])]

    x_tick_h_pt = x_pt * 1.15
    if abs(x_rot) >= 10.0 and x_labels:
        x_max_w = max((_estimate_label_width_pt(s, x_pt) for s in x_labels), default=x_pt * 2.0)
        rad = math.radians(abs(x_rot))
        x_tick_h_pt = max(x_tick_h_pt, x_max_w * math.sin(rad) + x_pt * math.cos(rad))
    x_band_pct = (x_tick_h_pt / (ph_in * 72.0)) * 100.0

    y_max_w = max((_estimate_label_width_pt(s, y_pt) for s in y_labels), default=y_pt * 1.8)
    y_band_w_pt = max(y_pt * 1.2, min(y_pt * 5.5, y_max_w))
    y_band_pct = (y_band_w_pt / (pw_in * 72.0)) * 100.0

    for obj in objects:
        if obj.get("kind") != "axis_title":
            continue
        nm = str(obj.get("name") or "")
        nm_up = nm.upper()
        ax0, ay0, ax1, ay1 = obj["bbox"]
        if nm_up == "XB" and x_pol.get("show_labels") is not False:
            if min(ax1, fr) - max(ax0, fl) > 0.0 and ay1 > fb - 2.0 and ay0 < fb + 18.0:
                gap = ay0 - fb
                if gap < 0.45 * x_band_pct:
                    error(
                        "ERR_VISUAL_AXIS_TITLE_COLLISION",
                        f"{region}: axis title '{nm}' collides with X tick labels (clearance={gap:.2f}% vs tick_band={x_band_pct:.2f}%).",
                        object_name=nm,
                        axis="x",
                    )
                elif gap < 0.72 * x_band_pct:
                    warn(
                        "WARN_VISUAL_AXIS_TITLE_COLLISION",
                        f"{region}: axis title '{nm}' is cramped against X tick labels (clearance={gap:.2f}% vs tick_band={x_band_pct:.2f}%).",
                        object_name=nm,
                        axis="x",
                    )
        elif nm_up == "YL" and y_pol.get("show_labels") is not False and str(y_ax.get("axis_kind") or "").lower() != "intensity_arbitrary":
            if min(ay1, fb) - max(ay0, ft) > 0.0 and ax0 < fl + 2.0 and ax1 > fl - 22.0:
                gap = fl - ax1
                if gap < 0.45 * y_band_pct:
                    error(
                        "ERR_VISUAL_AXIS_TITLE_COLLISION",
                        f"{region}: axis title '{nm}' collides with Y tick labels (clearance={gap:.2f}% vs tick_band={y_band_pct:.2f}%).",
                        object_name=nm,
                        axis="y",
                    )
                elif gap < 0.72 * y_band_pct:
                    warn(
                        "WARN_VISUAL_AXIS_TITLE_COLLISION",
                        f"{region}: axis title '{nm}' is cramped against Y tick labels (clearance={gap:.2f}% vs tick_band={y_band_pct:.2f}%).",
                        object_name=nm,
                        axis="y",
                    )
        elif nm_up == "YR":
            if min(ay1, fb) - max(ay0, ft) > 0.0 and ax1 > fr - 2.0 and ax0 < fr + 22.0:
                gap = ax0 - fr
                if gap < 0.45 * y_band_pct:
                    error(
                        "ERR_VISUAL_AXIS_TITLE_COLLISION",
                        f"{region}: axis title '{nm}' collides with right-Y tick labels (clearance={gap:.2f}% vs tick_band={y_band_pct:.2f}%).",
                        object_name=nm,
                        axis="y2",
                    )
                elif gap < 0.72 * y_band_pct:
                    warn(
                        "WARN_VISUAL_AXIS_TITLE_COLLISION",
                        f"{region}: axis title '{nm}' is cramped against right-Y tick labels (clearance={gap:.2f}% vs tick_band={y_band_pct:.2f}%).",
                        object_name=nm,
                        axis="y2",
                    )


def _audit_data_labels(layer, rect, objects, transforms, panel, page, tick_pt, region, error, warn):
    """Audit `tr.Label` / value data-label overlap and frame/canvas clipping."""
    import numpy as np

    fl, ft, fw, fh = rect
    fr, fb = fl + fw, ft + fh

    # 1. Explicit data-label bounding boxes from snapshot (`visual_objects` or `data_labels`)
    dl_boxes: List[Dict[str, Any]] = []
    for obj in objects:
        if obj.get("kind") in ("data_label", "value_label", "point_label"):
            dl_boxes.append({"name": obj["name"], "bbox": obj["bbox"]})
    raw_dls: List[Any] = list(layer.get("data_labels") or [])
    for pl in layer.get("plots") or []:
        if isinstance(pl, Mapping) and isinstance(pl.get("data_labels"), list):
            raw_dls.extend(pl["data_labels"])
    for idx_dl, dl in enumerate(raw_dls):
        if not isinstance(dl, Mapping):
            continue
        bb = dl.get("bbox_page_pct")
        if isinstance(bb, (list, tuple)) and len(bb) == 4:
            bx0, by0, bx1, by1 = (float(v) for v in bb)
            if all(math.isfinite(v) for v in (bx0, by0, bx1, by1)) and bx1 > bx0 and by1 > by0:
                dl_boxes.append({"name": str(dl.get("name") or dl.get("text") or f"DataLbl_{idx_dl+1}"), "bbox": (bx0, by0, bx1, by1)})

    if dl_boxes:
        clipped_names: List[str] = []
        cores = []
        for item in dl_boxes:
            bx0, by0, bx1, by1 = item["bbox"]
            if bx0 < -1.0 or by0 < -1.0 or bx1 > 101.0 or by1 > 101.0 or by0 < ft - 1.5 or bx1 > fr + 1.5 or bx0 < fl - 1.5:
                clipped_names.append(item["name"])
            bw_d, bh_d = bx1 - bx0, by1 - by0
            cx0, cx1 = bx0 + 0.06 * bw_d, bx1 - 0.06 * bw_d
            cy0, cy1 = by0 + 0.06 * bh_d, by1 - 0.06 * bh_d
            ca = max(0.0, cx1 - cx0) * max(0.0, cy1 - cy0)
            if ca > 1e-6:
                cores.append((item["name"], cx0, cy0, cx1, cy1, ca))
        if clipped_names:
            warn(
                "WARN_VISUAL_DATA_LABEL_CLIP",
                f"{region}: {len(clipped_names)} data label(s) clip frame/canvas bounds (e.g. '{clipped_names[0]}'); add y_headroom_pct or adjust label_offset_y.",
                clipped_count=len(clipped_names),
            )
        ov_pairs = 0
        max_ov = 0.0
        first_pair = None
        for i in range(len(cores)):
            na, ax0, ay0, ax1, ay1, aa = cores[i]
            for j in range(i + 1, len(cores)):
                nb, bx0, by0, bx1, by1, ab = cores[j]
                ix = max(0.0, min(ax1, bx1) - max(ax0, bx0))
                iy = max(0.0, min(ay1, by1) - max(ay0, by0))
                if ix > 0.0 and iy > 0.0:
                    ratio = (ix * iy) / max(min(aa, ab), 1e-6)
                    if ratio > 0.15:
                        ov_pairs += 1
                        if ratio > max_ov:
                            max_ov = ratio
                            first_pair = (na, nb)
        if ov_pairs > 0:
            if ov_pairs >= 2 or max_ov > 0.35:
                error(
                    "ERR_VISUAL_DATA_LABEL_OVERLAP",
                    f"{region}: {ov_pairs} colliding data-label pair(s) (e.g. '{first_pair[0]}' vs '{first_pair[1]}', overlap={max_ov:.2f}); reduce callout_pt or disable dense value labels.",
                    overlap_pairs=ov_pairs,
                )
            else:
                warn(
                    "WARN_VISUAL_DATA_LABEL_OVERLAP",
                    f"{region}: data labels '{first_pair[0]}' and '{first_pair[1]}' overlap (ratio={max_ov:.2f}); reduce callout_pt or offset labels.",
                    overlap_pairs=ov_pairs,
                )
        return

    # 2. Declared `fig_spec` `show_value_labels=True` geometry estimate (when snapshot lacks boxes)
    pw_in, ph_in = float(page[0] or 0.0), float(page[1] or 0.0)
    if pw_in <= 0.0 or ph_in <= 0.0:
        return
    frame_w_pt = pw_in * 72.0 * (fw / 100.0)
    frame_h_pt = ph_in * 72.0 * (fh / 100.0)
    if frame_w_pt <= 0.0 or frame_h_pt <= 0.0:
        return
    for ly_spec in panel.get("layers") or []:
        if not isinstance(ly_spec, Mapping):
            continue
        mark = str(ly_spec.get("mark") or "").lower()
        s_list = [s for s in (ly_spec.get("series") or []) if isinstance(s, Mapping)]
        labeled_s = [s for s in s_list if bool(s.get("show_value_labels", ly_spec.get("show_value_labels", False)))]
        if not labeled_s:
            continue
        if "bar" in mark:
            n_cat = max((len(s.get("y") or []) for s in labeled_s), default=0)
            if n_cat <= 0:
                continue
            total_slots = n_cat if "stacked" in mark else max(1, n_cat * len(s_list))
            slot_w_pt = (frame_w_pt * 0.82) / float(total_slots)
            sample_w = 0.0
            top_clip_hit = False
            for s in labeled_s:
                lpt = float(s.get("label_fontsize_pt") or tick_pt or 8.0)
                fmt = str(s.get("label_format") or s.get("value_format") or "{:.2f}")
                ys = [v for v in (s.get("y") or []) if isinstance(v, (int, float)) and math.isfinite(v)]
                yerrs = s.get("y_err") or []
                for idx_y, yv in enumerate(ys):
                    try:
                        txt = fmt.format(yv)
                    except Exception:
                        txt = f"{yv:.2f}"
                    sample_w = max(sample_w, _estimate_label_width_pt(txt, lpt))
                    y_top = float(yv) + (float(yerrs[idx_y]) if idx_y < len(yerrs) and isinstance(yerrs[idx_y], (int, float)) else 0.0)
                    y_tr_ax = dict(transforms.get("y") or {})
                    if y_tr_ax.get("scale") is None and y_tr_ax.get("limits") is not None:
                        y_tr_ax["scale"] = "linear"
                    zy = _visual_axis_transform(y_tr_ax, np.array([y_top], dtype=float))
                    if zy is not None and np.isfinite(zy).all() and float(zy[0]) > 0.92 and str(s.get("label_placement") or "above").lower() != "inside":
                        top_clip_hit = True
            if sample_w > slot_w_pt * 1.15:
                warn(
                    "WARN_VISUAL_DATA_LABEL_OVERLAP",
                    f"{region}: bar value labels (~{sample_w:.1f} pt wide) exceed bar slot width ({slot_w_pt:.1f} pt); shrink callout_pt or hide dense value labels.",
                )
            if top_clip_hit:
                warn(
                    "WARN_VISUAL_DATA_LABEL_CLIP",
                    f"{region}: bar top value labels reach >92% of Y-axis upper limit and risk clipping top frame; increase y_headroom_pct.",
                )
        else:
            est_boxes = []
            clip_cnt = 0
            for s in labeled_s:
                xv_raw, yv_raw = s.get("x"), s.get("y")
                if not isinstance(xv_raw, list) or not isinstance(yv_raw, list) or len(xv_raw) != len(yv_raw) or not xv_raw:
                    continue
                try:
                    xv = np.asarray(xv_raw, dtype=float)
                    yv = np.asarray(yv_raw, dtype=float)
                except (ValueError, TypeError):
                    continue
                tx = _visual_axis_transform(transforms.get("x") or {}, xv)
                ty = _visual_axis_transform(transforms.get("y") or {}, yv)
                if tx is None or ty is None:
                    continue
                lpt = float(s.get("label_fontsize_pt") or tick_pt or 8.0)
                fmt = str(s.get("label_format") or s.get("value_format") or "{:.2f}")
                lh_pct = (lpt * 1.15 / (ph_in * 72.0)) * 100.0
                for xi, yi, yorig in zip(tx, ty, yv):
                    if not (math.isfinite(xi) and math.isfinite(yi)):
                        continue
                    px, py = fl + fw * float(xi), ft + fh * (1.0 - float(yi))
                    try:
                        txt = fmt.format(float(yorig))
                    except Exception:
                        txt = f"{float(yorig):.2f}"
                    lw_pct = (_estimate_label_width_pt(txt, lpt) / (pw_in * 72.0)) * 100.0
                    bx0, by0, bx1, by1 = px - 0.5 * lw_pct, py - lh_pct - 0.4, px + 0.5 * lw_pct, py - 0.4
                    if by0 < ft - 0.5 or bx0 < fl - 0.5 or bx1 > fr + 0.5:
                        clip_cnt += 1
                    est_boxes.append((bx0, by0, bx1, by1))
            if clip_cnt > 0:
                warn(
                    "WARN_VISUAL_DATA_LABEL_CLIP",
                    f"{region}: {clip_cnt} XY data label(s) risk clipping plot frame bounds; increase y_headroom_pct.",
                    clipped_count=clip_cnt,
                )
            ov = 0
            for i in range(len(est_boxes)):
                ax0, ay0, ax1, ay1 = est_boxes[i]
                aa = max(1e-6, (ax1 - ax0) * (ay1 - ay0))
                for j in range(i + 1, len(est_boxes)):
                    bx0, by0, bx1, by1 = est_boxes[j]
                    ix = max(0.0, min(ax1, bx1) - max(ax0, bx0))
                    iy = max(0.0, min(ay1, by1) - max(ay0, by0))
                    if ix > 0.0 and iy > 0.0 and (ix * iy) / min(aa, max(1e-6, (bx1 - bx0) * (by1 - by0))) > 0.20:
                        ov += 1
                        break
            if ov > 0:
                warn(
                    "WARN_VISUAL_DATA_LABEL_OVERLAP",
                    f"{region}: {ov} XY value label(s) overlap neighboring labels; reduce callout_pt or thin value labels.",
                    overlap_pairs=ov,
                )


def _audit_ink_overload(layer, rect, panel, page, fig_d, region, warn, *, interior_ink_ratio=None):
    """Warn on dense scatter/error-bar ink saturation ('caterpillar' effect)."""
    pw_in = float(page[0] or 0.0)
    frame_w_pt = pw_in * 72.0 * (float(rect[2]) / 100.0) if pw_in > 0.0 else 0.0
    theme = (fig_d or {}).get("theme") if isinstance(fig_d, Mapping) else {}
    global_stride = None
    global_line_only = bool((fig_d or {}).get("line_only", False)) if isinstance(fig_d, Mapping) else False
    if isinstance(fig_d, Mapping) and isinstance(fig_d.get("marker_every"), int) and not isinstance(fig_d.get("marker_every"), bool):
        global_stride = max(1, int(fig_d["marker_every"]))

    emitted = False
    is_filled_only = False
    max_eff_n = 0
    best_rec_stride = 5

    for ly_spec in panel.get("layers") or []:
        if not isinstance(ly_spec, Mapping):
            continue
        mark = str(ly_spec.get("mark") or "line_scatter").strip().lower()
        if mark not in ("line_scatter", "line_symbol", "scatter", "line"):
            if any(tok in mark for tok in ("bar", "heatmap", "contour", "area", "band", "hist", "violin", "box")):
                is_filled_only = True
            continue
        for s in ly_spec.get("series") or []:
            if not isinstance(s, Mapping):
                continue
            ys = s.get("y")
            xs = s.get("x")
            raw_n = len(ys) if isinstance(ys, list) else (len(xs) if isinstance(xs, list) else 0)
            if raw_n < 30:
                continue
            m_style = str(s.get("marker_style") if s.get("marker_style") is not None else ("none" if (mark == "line" or global_line_only) else "circle_solid")).strip().lower()
            has_markers = (m_style not in ("none", "")) and not (global_line_only and mark != "scatter")
            has_err = bool(isinstance(s.get("y_err"), list) and len(s["y_err"]) >= 30)
            if not has_markers and not has_err:
                continue
            s_stride_raw = s.get("marker_every", s.get("markevery", global_stride))
            stride = max(1, int(s_stride_raw)) if (isinstance(s_stride_raw, int) and not isinstance(s_stride_raw, bool) and s_stride_raw >= 1) else 1
            eff_n = int(math.ceil(float(raw_n) / float(stride)))
            max_eff_n = max(max_eff_n, eff_n)
            mk_pt = float(s.get("marker_size_pt") or (theme.get("marker_size_pt") if isinstance(theme, Mapping) else None) or 6.0)
            spacing_pt = (frame_w_pt / float(max(1, eff_n))) if frame_w_pt > 0.0 else 0.0
            dense_mk = has_markers and eff_n >= 40 and ((frame_w_pt > 0.0 and spacing_pt < mk_pt * 1.15) or eff_n >= 80)
            dense_err = has_err and eff_n >= 30 and ((frame_w_pt > 0.0 and spacing_pt < max(mk_pt, 4.0) * 1.25) or eff_n >= 60)
            if dense_mk or dense_err:
                rec_every = max(2, int(math.ceil(float(raw_n) / 20.0)))
                best_rec_stride = max(best_rec_stride, rec_every)
                s_name = str(s.get("name") or "series")
                warn(
                    "WARN_VISUAL_INK_OVERLOAD",
                    f"{region}: dense marker/error-bar series '{s_name}' ({raw_n} pts, eff={eff_n}, stride={stride}) causes ink overload ('caterpillar' effect); switch to line_only or set marker_every={rec_every}.",
                    series=s_name,
                    point_count=raw_n,
                    recommended_marker_every=rec_every,
                )
                emitted = True
                break
        if emitted:
            break

    # Snapshot-only fallback (when fig_spec series unavailable)
    if not emitted and not (panel.get("layers") or []):
        plots = [p for p in (layer.get("plots") or []) if isinstance(p, Mapping)]
        has_eb_plot = any(bool(p.get("is_error_bar")) for p in plots)
        for pl in plots:
            if bool(pl.get("is_error_bar")) or pl.get("data_kind") in ("matrix", "generated"):
                continue
            ys = pl.get("y")
            xs = pl.get("x")
            raw_n = len(ys) if isinstance(ys, list) else (len(xs) if isinstance(xs, list) else int(pl.get("point_count") or 0))
            if raw_n < 40:
                continue
            p_mark = str(pl.get("mark") or "").lower()
            has_markers = p_mark in ("line_scatter", "line_symbol", "scatter") or (pl.get("connect") is False)
            if not has_markers and not has_eb_plot:
                continue
            stride = global_stride or 1
            eff_n = int(math.ceil(float(raw_n) / float(stride)))
            max_eff_n = max(max_eff_n, eff_n)
            mk_pt = float(pl.get("marker_size_pt") or 6.0)
            spacing_pt = (frame_w_pt / float(max(1, eff_n))) if frame_w_pt > 0.0 else 0.0
            if (eff_n >= 40 and ((frame_w_pt > 0.0 and spacing_pt < mk_pt * 1.15) or eff_n >= 80)) or (has_eb_plot and eff_n >= 40):
                rec_every = max(2, int(math.ceil(float(raw_n) / 20.0)))
                s_name = str(pl.get("name") or "plot")
                warn(
                    "WARN_VISUAL_INK_OVERLOAD",
                    f"{region}: dense marker/error-bar plot '{s_name}' ({raw_n} pts, eff={eff_n}) causes ink overload; switch to line_only or set marker_every={rec_every}.",
                    series=s_name,
                    point_count=raw_n,
                    recommended_marker_every=rec_every,
                )
                emitted = True
                break

    # Raster interior ink saturation supplement (only for non-filled line/scatter plots)
    if (not emitted) and (not is_filled_only) and interior_ink_ratio is not None and float(interior_ink_ratio) > 0.35 and max_eff_n >= 30:
        warn(
            "WARN_VISUAL_INK_OVERLOAD",
            f"{region}: plot interior ink density is {float(interior_ink_ratio) * 100:.1f}% (>35%) with {max_eff_n} dense points; switch to line_only or set marker_every={best_rec_stride}.",
            interior_ink_ratio=round(float(interior_ink_ratio), 4),
            recommended_marker_every=best_rec_stride,
        )


def _rank_empty_corners_from_curves(rect, projected_curves):
    """Rank the 4 standard interior corners from cleanest to busiest using projected curve geometry."""
    import numpy as np

    fl, ft, fw, fh = rect
    if fw <= 0.0 or fh <= 0.0:
        return []
    corner_boxes = (
        ("corner_upper_right", (fl + 0.71 * fw, ft + 0.03 * fh, fl + 0.97 * fw, ft + 0.25 * fh)),
        ("corner_upper_left", (fl + 0.03 * fw, ft + 0.03 * fh, fl + 0.29 * fw, ft + 0.25 * fh)),
        ("corner_lower_right", (fl + 0.71 * fw, ft + 0.75 * fh, fl + 0.97 * fw, ft + 0.97 * fh)),
        ("corner_lower_left", (fl + 0.03 * fw, ft + 0.75 * fh, fl + 0.29 * fw, ft + 0.97 * fh)),
    )
    scores: List[Tuple[int, float, int, str]] = []
    for idx_c, (cname, cbox) in enumerate(corner_boxes):
        hit_cnt = 0
        pt_density = 0.0
        l_b, t_b, r_b, b_b = cbox
        for xv, yv, conn in projected_curves:
            if _curve_hits_box(xv, yv, conn, cbox):
                hit_cnt += 1
            inside = np.sum((xv >= l_b) & (xv <= r_b) & (yv >= t_b) & (yv <= b_b))
            pt_density += float(inside) / float(max(1, len(xv)))
        scores.append((hit_cnt, round(pt_density, 4), idx_c, cname))
    scores.sort()
    return [
        {"corner": cname, "hits": hit_cnt, "density": dens, "clean": hit_cnt == 0}
        for hit_cnt, dens, _idx, cname in scores
    ]


def _inspect_raster_frame_and_bands(
    arr_u8: Any,
    bg_rgb: Any,
    *,
    axis_title_boxes_pct: Optional[Mapping[str, Tuple[float, float, float, float]]] = None,
) -> Dict[str, Any]:
    """Inspect 2D frame interior ink density, 4-corner occupancy, and axis-spine tick/title pixel bands."""
    import numpy as np

    out: Dict[str, Any] = {}
    ah, aw = int(arr_u8.shape[0]), int(arr_u8.shape[1])
    if ah < 48 or aw < 48:
        return out
    spine = _detect_2d_frame_spine_box_px(arr_u8)
    if spine is None:
        return out
    fx0, fy0, fx1, fy1 = spine
    fw_px = fx1 - fx0
    fh_px = fy1 - fy0
    out["frame_box_pct"] = (
        round((fx0 / float(aw)) * 100.0, 1),
        round((fy0 / float(ah)) * 100.0, 1),
        round((fw_px / float(aw)) * 100.0, 1),
        round((fh_px / float(ah)) * 100.0, 1),
    )

    arr_i16 = arr_u8.astype(np.int16)
    fg_mask = np.abs(arr_i16 - bg_rgb).max(axis=2) > 20
    pad_x = max(3, int(round(0.03 * fw_px)))
    pad_y = max(3, int(round(0.03 * fh_px)))
    ix0, iy0 = int(round(fx0)) + pad_x, int(round(fy0)) + pad_y
    ix1, iy1 = int(round(fx1)) - pad_x, int(round(fy1)) - pad_y
    if ix1 > ix0 + 8 and iy1 > iy0 + 8:
        interior = fg_mask[iy0:iy1, ix0:ix1]
        out["interior_ink_ratio"] = round(float(interior.mean()), 4)
        ih, iw = interior.shape
        cw = max(4, int(round(0.28 * iw)))
        ch = max(4, int(round(0.24 * ih)))
        corner_occ = [
            ("corner_upper_right", float(interior[:ch, iw - cw:].mean())),
            ("corner_upper_left", float(interior[:ch, :cw].mean())),
            ("corner_lower_right", float(interior[ih - ch:, iw - cw:].mean())),
            ("corner_lower_left", float(interior[ih - ch:, :cw].mean())),
        ]
        corner_occ.sort(key=lambda t: t[1])
        out["empty_corners"] = [
            {"corner": nm, "hits": 0 if occ < 0.015 else 1, "density": round(occ, 4), "clean": occ < 0.015}
            for nm, occ in corner_occ
        ]

    # Pixel-band collision check between tick zone and XB / YL boxes when geometric boxes exist
    collisions: List[Dict[str, Any]] = []
    if axis_title_boxes_pct:
        xb_box = axis_title_boxes_pct.get("XB")
        if xb_box is not None:
            tx0 = max(0, int(round(fx0)))
            tx1 = min(aw, int(round(fx1)))
            start_y = min(ah - 1, int(round(fy1)) + max(2, int(round(0.01 * fh_px))))
            xb_y0 = max(0, min(ah - 1, int(round((xb_box[1] / 100.0) * ah))))
            xb_y1 = max(xb_y0 + 1, min(ah, int(round((xb_box[3] / 100.0) * ah))))
            if tx1 > tx0 + 8 and xb_y0 >= start_y and xb_y1 > start_y + 4:
                band = fg_mask[start_y:min(ah, xb_y1), tx0:tx1]
                if band.shape[0] >= 4:
                    row_ink = band.mean(axis=1)
                    rel_xb0 = max(0, min(band.shape[0] - 1, xb_y0 - start_y))
                    tick_rows = row_ink[:max(1, rel_xb0)]
                    if len(tick_rows) >= 2 and float(tick_rows.max()) >= 0.02:
                        # If NO clean white separator row (<0.005) exists between peak tick ink and XB box top:
                        t_peak = int(np.argmax(tick_rows))
                        bridge = row_ink[t_peak:min(len(row_ink), rel_xb0 + 2)]
                        if len(bridge) >= 2 and float(bridge.min()) >= 0.015:
                            collisions.append({"axis": "x", "object_name": "XB", "bridge_ink": round(float(bridge.min()), 4)})
        yl_box = axis_title_boxes_pct.get("YL")
        if yl_box is not None:
            ty0 = max(0, int(round(fy0)))
            ty1 = min(ah, int(round(fy1)))
            end_x = max(1, int(round(fx0)) - max(2, int(round(0.01 * fw_px))))
            yl_x0 = max(0, min(aw - 1, int(round((yl_box[0] / 100.0) * aw))))
            yl_x1 = max(yl_x0 + 1, min(aw, int(round((yl_box[2] / 100.0) * aw))))
            if ty1 > ty0 + 8 and yl_x1 <= end_x and end_x > yl_x0 + 4:
                band = fg_mask[ty0:ty1, max(0, yl_x0):end_x]
                if band.shape[1] >= 4:
                    col_ink = band.mean(axis=0)
                    rel_yl1 = max(1, min(band.shape[1] - 1, yl_x1 - max(0, yl_x0)))
                    tick_cols = col_ink[rel_yl1:]
                    if len(tick_cols) >= 2 and float(tick_cols.max()) >= 0.02:
                        t_peak = rel_yl1 + int(np.argmax(tick_cols))
                        bridge = col_ink[max(0, rel_yl1 - 1):t_peak + 1]
                        if len(bridge) >= 2 and float(bridge.min()) >= 0.015:
                            collisions.append({"axis": "y", "object_name": "YL", "bridge_ink": round(float(bridge.min()), 4)})
    if collisions:
        out["axis_title_pixel_collisions"] = collisions
    return out


def _audit_layer_geometry(
    layer,
    rect,
    objects,
    region,
    panel,
    page,
    tick_pt,
    error,
    warn,
    panel_index=None,
    *,
    fig_d=None,
    spatial_metrics=None,
    interior_ink_ratio=None,
):
    import numpy as np

    if not layer.get("is_2d_cartesian", True) or panel.get("coord", "cartesian") != "cartesian":
        return set()
    axes = layer.get("axes") or {}
    plots = [p for p in layer.get("plots", []) if not p.get("is_error_bar") and p.get("data_kind") not in ("matrix", "generated")]
    series = [{**s, "connect": ly.get("mark") != "scatter" and s.get("line_style") != "none"}
              for ly in panel.get("layers", []) if ly.get("mark", "line") in
              ("line", "line_scatter", "scatter", "line_symbol") for s in ly.get("series", [])]
    if not plots and "plots" not in layer:
        plots = series
    checked = set()
    transforms = {}
    tick_metrics = spatial_metrics.setdefault("ticks", {}) if isinstance(spatial_metrics, dict) else None
    for i, key in enumerate(("x", "y")):
        spec = panel.get("x_axis" if i == 0 else "y1_axis") or {}
        axis = {"tick_label_pt": tick_pt, **spec, **(axes.get(key) or {})}
        if panel_index is not None and spec:
            axis["_config_path"] = f"/panels/{panel_index}/" + ("x_axis" if i == 0 else "y1_axis")
            axis["_manual_limits"] = bool(spec.get("limits"))
        if axes.get(key) and "from" in axes[key]:
            axis["limits"] = None
        if not axes and layer.get(key+"lim"):
            axis.update(limits=layer[key+"lim"], scale=layer.get(key+"_scale"), invert=layer.get(key+"_invert"))
        transforms[key] = axis
        bounds = []
        for p in plots:
            pair = _norm_limits_pair(p.get(key+"_data_bounds"))
            if pair is None and p.get(key) is not None:
                vals = [v for v in p[key] if isinstance(v, (int, float)) and math.isfinite(v)]
                if vals:
                    pair = min(vals), max(vals)
            if pair:
                bounds.append(pair)
        _audit_axis_space(axis, key, page[i] * 72 * rect[i+2] / 100, bounds, region, warn, error=error, metrics_out=tick_metrics)

    _audit_axis_title_clearance(rect, objects, transforms, page, region, error, warn)
    _audit_data_labels(layer, rect, objects, transforms, panel, page, tick_pt, region, error, warn)
    _audit_ink_overload(layer, rect, panel, page, fig_d, region, warn, interior_ink_ratio=interior_ink_ratio)

    left, top, w, h = rect
    projected_curves = []
    for idx, plot in enumerate(plots):
        data = plot
        if "connect" in data and data["connect"] is None:
            # Unknown Origin plot type: only project a matching declared XY series.
            if len(plots) != len(series):
                continue
            data = {**data, "connect": series[idx]["connect"]}
        elif "x" not in data and len(plots) == len(series) and not plot.get("plot_type_code"):
            data = series[idx]
        if data.get("x") is None or data.get("y") is None:
            continue
        try:
            xv, yv = (np.asarray(data[k], dtype=float) for k in ("x", "y"))
        except (ValueError, TypeError):
            continue
        if xv.ndim != 1 or xv.shape != yv.shape or not xv.size:
            continue
        x = _visual_axis_transform(transforms["x"], xv)
        y = _visual_axis_transform(transforms["y"], yv)
        if x is None or y is None:
            continue
        x, y = left + w*x, top + h*(1-y)
        conn = bool(data.get("connect", data.get("mark") != "scatter"))
        projected_curves.append((x, y, conn))
        if not objects:
            continue
        name = (series[idx].get("name") if len(series) == len(plots) else None) or plot.get("name") or f"plot {idx+1}"
        for obj in objects:
            if id(obj) in checked or obj["kind"] in ("axis_title", "title", "panel_tag"):
                continue
            l, t, r, b = obj["bbox"]
            box = max(l, left), max(t, top), min(r, left+w), min(b, top+h)
            if _curve_hits_box(x, y, conn, box):
                legend = obj["kind"] == "legend"
                (error if legend else warn)(
                    "ERR_VISUAL_LEGEND_COLLISION" if legend else "WARN_VISUAL_LABEL_DATA_COLLISION",
                    f"{region}: {obj['kind']} '{obj['name']}' covers '{name}' at page x={l:.0f}–{r:.0f}%, y={t:.0f}–{b:.0f}%.",
                    object_name=obj["name"], series=name, layer_num=obj["layer_num"])
                checked.add(id(obj))

    if isinstance(spatial_metrics, dict) and projected_curves and not spatial_metrics.get("empty_corners"):
        spatial_metrics["empty_corners"] = _rank_empty_corners_from_curves(rect, projected_curves)
    return checked


def _visual_dimension(code):
    if code.startswith("WARN_PALETTE_"):
        return "palette"
    if code in ("WARN_DATA_COMPRESSED", "WARN_VISUAL_INK_OVERLOAD"):
        return "data_utilization"
    if "LEGEND" in code:
        return "legend"
    if any(token in code for token in ("TEXT", "TICK", "LABEL", "AXIS_TITLE")):
        return "typography"
    return "layout"


def visual_defects(audit):
    return [f for key in ("blocking_errors", "warnings") for f in audit.get(key, [])
            if str(f.get("code", "")).startswith(("ERR_VISUAL_", "WARN_VISUAL_", "WARN_PALETTE_"))
            or f.get("code") in ("WARN_DATA_COMPRESSED", "ERR_RENDER_LAYOUT_DRIFT")]


def format_spatial_digest(
    scorecard: Mapping[str, Any],
    hints: Sequence[Mapping[str, Any]],
    *,
    spatial_context: Optional[Mapping[str, Any]] = None,
) -> str:
    """Compact <=12-line plain-text spatial digest so blind/text-only LLMs can inspect figure geometry."""
    ctx = spatial_context if isinstance(spatial_context, Mapping) else {}
    subs = scorecard.get("subscores") or {}
    lines: List[str] = [
        f"Verdict: {scorecard.get('verdict', 'pass')} (score={scorecard.get('score', 100)}) | "
        f"Layout={subs.get('layout', 100)} Legend={subs.get('legend', 100)} "
        f"Typo={subs.get('typography', 100)} Data={subs.get('data_utilization', 100)} Pal={subs.get('palette', 100)}"
    ]

    plot_pct = ctx.get("plot_area_pct")
    margins = ctx.get("margins_pct")
    plot_str = f"{float(plot_pct):.1f}%" if isinstance(plot_pct, (int, float)) else "n/a"
    if isinstance(margins, Mapping) and all(k in margins for k in ("left", "right", "top", "bottom")):
        m_str = (
            f"L={float(margins['left']):.0f}% R={float(margins['right']):.0f}% "
            f"T={float(margins['top']):.0f}% B={float(margins['bottom']):.0f}%"
        )
    else:
        m_str = "n/a"
    lines.append(f"Canvas: plot_area={plot_str} | margins {m_str}")

    leg_info = ctx.get("legend")
    empty_corners = ctx.get("empty_corners") or []
    clean_names = [
        str(c.get("corner", "")).replace("corner_", "")
        for c in empty_corners
        if isinstance(c, Mapping) and c.get("clean")
    ]
    if not clean_names and empty_corners:
        clean_names = [
            str(c.get("corner", "")).replace("corner_", "")
            for c in empty_corners[:2]
            if isinstance(c, Mapping) and c.get("corner")
        ]
    corner_str = ", ".join(clean_names[:3]) if clean_names else "n/a"
    if isinstance(leg_info, Mapping) and leg_info.get("bbox"):
        lb = leg_info["bbox"]
        leg_stat = "COLLIDES" if leg_info.get("collides") else "ok"
        lines.append(
            f"Legend: [{lb[0]:.0f}-{lb[2]:.0f}%, {lb[1]:.0f}-{lb[3]:.0f}%] ({leg_stat}) | empty_corners: {corner_str}"
        )
    else:
        lines.append(f"Legend: none/untracked | empty_corners: {corner_str}")

    ticks = ctx.get("ticks") if isinstance(ctx.get("ticks"), Mapping) else {}
    tx = ticks.get("x") if isinstance(ticks.get("x"), Mapping) else None
    ty = ticks.get("y") if isinstance(ticks.get("y"), Mapping) else None
    tx_s = f"{float(tx['ratio']):.2f}x (rot={float(tx.get('rotation_deg', 0.0)):.0f}deg)" if tx else "n/a"
    ty_s = f"{float(ty['ratio']):.2f}x" if ty else "n/a"
    lines.append(f"Ticks: x_crowd={tx_s} | y_crowd={ty_s}")

    fg_pct = ctx.get("foreground_pct")
    int_pct = ctx.get("interior_ink_pct")
    fg_s = f"{float(fg_pct):.1f}%" if isinstance(fg_pct, (int, float)) else "n/a"
    int_s = f"{float(int_pct):.1f}%" if isinstance(int_pct, (int, float)) else "n/a"
    n_obj = int(ctx.get("text_object_count") or 0)
    n_cb = int(ctx.get("colorbar_count") or 0)
    ink_line = f"Ink: fg={fg_s} interior={int_s} | objs={n_obj}"
    if n_cb:
        ink_line += f" colorbars={n_cb}"
    lines.append(ink_line)

    # Top 3 compact runnable JSON patches
    patch_idx = 0
    for h in hints or []:
        if not isinstance(h, Mapping):
            continue
        p = h.get("config_patch_hint")
        if not isinstance(p, dict) or not p:
            continue
        patch_idx += 1
        p_json = json.dumps(p, ensure_ascii=False, separators=(",", ":"))
        if len(p_json) > 110:
            p_json = p_json[:107] + "..."
        lines.append(f"Patch {patch_idx} ({h.get('code', '')}): {p_json}")
        if patch_idx >= 3 or len(lines) >= 12:
            break
    if patch_idx == 0:
        lines.append("Patches: none needed.")
    digest = "\n".join(lines[:12])
    if len(digest) > 680:
        digest = digest[:677] + "..."
    return digest


def _visual_scorecard(audit, hints, *, spatial_context=None):
    issues = visual_defects(audit)
    present_codes = {str(i.get("code") or "") for i in issues}
    subs = dict.fromkeys(("layout", "legend", "typography", "data_utilization", "palette"), 100)
    actions, sentences = [], []
    for issue in sorted(issues, key=lambda item: (not item["code"].startswith("ERR_"),
                                                 item["code"] in ("WARN_DATA_COMPRESSED", "WARN_VISUAL_ASPECT"))):
        code = issue["code"]
        # Do not double-penalize a companion warning superseded by its escalated blocking error.
        superseded_by = issue.get("superseded_by")
        if superseded_by and superseded_by in present_codes:
            continue
        key = _visual_dimension(code)
        subs[key] = max(0, subs[key] - (40 if code.startswith("ERR_") else 15))
        hint = next((h for h in hints if h["code"] == code), None)
        if hint and len(actions) < 3 and hint not in actions:
            actions.append(hint)
            sentences.append(f"{issue['detail'][:160].rstrip('.')} — {hint['action']}")
    fail = any(f["code"].startswith("ERR_") for f in issues)
    card = {
        "score": sum(subs.values()) // 5,
        "subscores": subs,
        "verdict": "fail" if fail else "needs_attention" if issues else "pass",
        "summary": " ".join(sentences) or "No visual defects detected in the available evidence.",
        "top_actions": actions,
    }
    card["spatial_digest"] = format_spatial_digest(card, actions or hints, spatial_context=spatial_context)
    return card


_AESTHETIC_LAYOUT_TARGETS = ("grammar_layout", "grammar_no_layout", "compose")


def _build_aesthetics_hints(
    blocking_errors: Sequence[Mapping[str, Any]],
    warnings: Sequence[Mapping[str, Any]],
    *,
    export_spec: Optional[Mapping[str, Any]] = None,
    layout_target: str = "grammar_layout",
    palette: Optional[Sequence[str]] = None,
    fig_spec: Optional[Mapping[str, Any]] = None,
    opju_snapshot: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Map visual/export audit findings to machine-valid JSON patch objects and concise actions."""
    exp_d = dict(export_spec) if isinstance(export_spec, Mapping) else {}
    target_w_mm: Optional[float] = None
    if exp_d.get("target_width_mm") is not None:
        try:
            tw = float(exp_d["target_width_mm"])
            if tw > 0.0:
                target_w_mm = round(tw, 2)
        except (TypeError, ValueError):
            pass
    elif exp_d.get("target_width_in") is not None:
        try:
            tw = float(exp_d["target_width_in"]) * 25.4
            if tw > 0.0:
                target_w_mm = round(tw, 2)
        except (TypeError, ValueError):
            pass

    target_dpi = 300
    if exp_d.get("dpi") is not None:
        try:
            dv = int(round(float(exp_d["dpi"])))
            if dv > 0:
                target_dpi = dv
        except (TypeError, ValueError):
            pass

    width_patch: Dict[str, Any] = {"export": {"crop": "page"}}
    if target_w_mm is not None:
        width_patch["export"]["target_width_mm"] = target_w_mm

    if layout_target not in _AESTHETIC_LAYOUT_TARGETS:
        raise ValueError(f"layout_target must be one of {_AESTHETIC_LAYOUT_TARGETS}, got {layout_target!r}.")
    ws_patch: Optional[Dict[str, Any]] = None
    clip_patch: Optional[Dict[str, Any]] = None
    drift_patch: Optional[Dict[str, Any]] = None
    cbar_clip_patch: Optional[Dict[str, Any]] = None
    if layout_target == "grammar_layout":
        ws_patch = {"layout": {"margins_mm": {"left": 4.0, "right": 4.0, "top": 4.0, "bottom": 4.0}}}
        clip_patch = {"export": {"crop": "page"}, "layout": {"margins_mm": {"left": 8.0, "right": 6.0, "top": 6.0, "bottom": 8.0}}}
        cbar_clip_patch = {"export": {"crop": "page"}, "layout": {"margins_mm": {"left": 8.0, "right": 11.0, "top": 6.0, "bottom": 8.0}}}
        drift_patch = {"layout": {"gap_mm": 3.0}}
    elif layout_target == "compose":
        ws_patch = {"canvas": {"margin_mm": 2.0}}
        clip_patch = {"export": {"crop": "page"}, "canvas": {"margin_mm": {"left": 6.0, "right": 4.0, "top": 4.0, "bottom": 6.0}}}
        cbar_clip_patch = {"export": {"crop": "page"}, "canvas": {"margin_mm": {"left": 6.0, "right": 10.0, "top": 4.0, "bottom": 6.0}}}
        drift_patch = {"canvas": {"gap_mm": 3.0}}

    palette_hint = ("Use the discipline palette and remove low-contrast series overrides.",
                    {"style_overrides": {"series_palette": list(palette or ot.resolve_series_colors(4))}})
    if layout_target == "grammar_no_layout":
        clip_patch = {"export": {"crop": "page"}}
        cbar_clip_patch = {"export": {"crop": "page"}}
        ws_patch = {"export": {"crop": "tight_in_page"}}

    # Compute RELATIVE shrunk font targets from active figure/theme/snapshot sizes (never enlarge!).
    all_items = [*blocking_errors, *warnings]
    active_pt = _resolve_active_typography_pt(fig_spec, opju_snapshot, exp_d, all_items)
    shrunk_tick = _shrink_font_pt(active_pt["tick_label_pt"], factor=0.85, floor_pt=5.5)
    shrunk_legend = _shrink_font_pt(active_pt["legend_pt"], factor=0.85, floor_pt=5.5)
    shrunk_callout = _shrink_font_pt(active_pt["callout_pt"], factor=0.85, floor_pt=5.5)

    tick_shrink_patch = (
        {"style_overrides": {"typography": {"tick_label_pt": shrunk_tick}}}
        if shrunk_tick is not None
        else {"x_axis": {"tick_policy": {"rotation": 45}}}
    )
    callout_shrink_patch = (
        {"style_overrides": {"typography": {"callout_pt": shrunk_callout}}}
        if shrunk_callout is not None
        else None
    )
    overflow_patch: Dict[str, Any] = {"legend_style": "interior_top"}
    if shrunk_legend is not None:
        overflow_patch["style_overrides"] = {"typography": {"legend_pt": shrunk_legend}}

    # Extract recommended marker_every from ink-overload finding if present
    rec_marker_every = 10
    for item in all_items:
        if item.get("code") == "WARN_VISUAL_INK_OVERLOAD" and isinstance(item.get("recommended_marker_every"), int):
            rec_marker_every = max(2, int(item["recommended_marker_every"]))
            break

    hint_map: Dict[str, tuple[str, Optional[Dict[str, Any]]]] = {
        "WARN_PALETTE_LOW_CONTRAST": palette_hint,
        "WARN_PALETTE_LOW_SEPARATION": palette_hint,
        "WARN_VISUAL_LABEL_DATA_COLLISION": (
            "Offset the annotation from the curve or reduce callout size.",
            callout_shrink_patch,
        ),
        "ERR_VISUAL_TICK_OVERLAP": (
            "Rotate categorical X-tick labels 45°, wrap long labels with '\\n', or switch to horizontal bars.",
            {"x_axis": {"tick_policy": {"rotation": 45}}},
        ),
        "WARN_VISUAL_TICK_CROWDING": (
            "Rotate categories 45°, use horizontal bars or format numeric ticks in scientific notation.",
            tick_shrink_patch,
        ),
        "ERR_VISUAL_AXIS_TITLE_COLLISION": (
            "Increase axis-title clearance from tick labels or reduce tick_label_pt.",
            tick_shrink_patch if shrunk_tick is not None else clip_patch,
        ),
        "WARN_VISUAL_AXIS_TITLE_COLLISION": (
            "Increase margin clearance between axis title and tick labels or reduce tick_label_pt.",
            tick_shrink_patch if shrunk_tick is not None else clip_patch,
        ),
        "ERR_VISUAL_DATA_LABEL_OVERLAP": (
            "Reduce value-label callout_pt, thin labels, or disable show_value_labels on dense bars/points.",
            callout_shrink_patch,
        ),
        "WARN_VISUAL_DATA_LABEL_OVERLAP": (
            "Reduce callout_pt or hide overlapping value labels on crowded series.",
            callout_shrink_patch,
        ),
        "WARN_VISUAL_DATA_LABEL_CLIP": (
            "Add upper Y headroom (y_headroom_pct) so top value labels stay inside the plot frame.",
            {"y_headroom_pct": 18.0},
        ),
        "WARN_VISUAL_INK_OVERLOAD": (
            f"Thin dense markers (marker_every={rec_marker_every}) or switch to line_only (marker_style='none') to eliminate caterpillar ink overload.",
            {"marker_every": rec_marker_every},
        ),
        "ERR_VISUAL_COLORBAR_CLIP": (
            "Reserve wider right margin and use export.crop='page' so SPECTRUM1 colorbar and its title stay inside the canvas.",
            cbar_clip_patch,
        ),
        "WARN_VISUAL_COLORBAR_CLIP": (
            "Increase right margin or export.crop='page' so the colorbar does not clip against the edge or plot frame.",
            cbar_clip_patch,
        ),
        "WARN_DATA_COMPRESSED": (
            "Review manual limits or use log10 for strictly positive multi-decade data.", None),
        "WARN_VISUAL_WHITESPACE": (
            "Reduce outer layout margins or decrease figure height_mm closer to 0.65-0.80 * width_mm to eliminate asymmetric whitespace.",
            ws_patch,
        ),
        "WARN_VISUAL_EDGE_CLIP": (
            "Increase outer margins and set export.crop='page' so axis titles/ticks do not collide with the canvas border.",
            clip_patch,
        ),
        "WARN_VISUAL_STRAY_LINE": (
            "Remove extraneous border spines or switch axis frame style to open_l.",
            {"style_overrides": {"axes": {"frame": "open_l"}}},
        ),
        "WARN_VISUAL_NEAR_BLANK": (
            "Check numeric x/y ranges, inspect source CSV columns, and remove overly restrictive manual x_axis.limits / y1_axis.limits.",
            None,
        ),
        "ERR_VISUAL_BLANK": (
            "Rendered image is blank; run 'validate' on task_config.json and confirm non-empty numeric series and positive values on log axes.",
            None,
        ),
        "WARN_VISUAL_ASPECT": (
            "Rebalance figure width_mm/height_mm or multi-panel rows/cols (or select a standard journal_spec) to keep aspect ratio readable.",
            None,
        ),
        "WARN_EXPORT_DPI_UNVERIFIED": (
            f"Specify export.dpi explicitly (requested {target_dpi} DPI; 300 for composites/halftones, 600 for line art).",
            {"export": {"dpi": target_dpi}},
        ),
        "ERR_EXPORT_DPI": (
            f"Re-export with explicit export.dpi matching journal requirements ({target_dpi} DPI).",
            {"export": {"dpi": target_dpi}},
        ),
        "ERR_EXPORT_PAGE_WIDTH": (
            (
                f"Align export.target_width_mm to {target_w_mm} mm and use export.crop='page'."
                if target_w_mm is not None
                else "Set export.crop='page' and match export.target_width_mm to your chosen journal_spec width_mm."
            ),
            width_patch,
        ),
        "ERR_EXPORT_COLOR_MODE": (
            "Export TIFF in 24-bit RGB mode with lossless LZW compression instead of paletted/indexed color.",
            {"export": {"formats": ["tif"], "compression": "lzw"}},
        ),
        "ERR_EXPORT_COMPRESSION": (
            "Enable LZW lossless compression for TIFF deliverables.",
            {"export": {"compression": "lzw"}},
        ),
        "ERR_RENDER_LAYOUT_DRIFT": (
            "Re-run layout solver with explicit gap_mm/margin_mm so sibling panel edges align within 1e-4 in.",
            drift_patch,
        ),
        "ERR_VISUAL_LEGEND_COLLISION": (
            "Move the legend to interior_top or an empty corner, or add upper y_headroom_pct.",
            {"legend_style": "interior_top"},
        ),
        "ERR_VISUAL_TEXT_OVERFLOW": (
            "Shorten or wrap overflowing legend/annotation labels, shrink legend_pt relatively, or use legend_style='interior_top' so text stays inside bounds.",
            overflow_patch,
        ),
        "ERR_VISUAL_TEXT_OVERLAP": (
            "Separate overlapping text labels/titles by adjusting callout positions, using repulsive peak_callout guides, or increasing layout gap_mm.",
            drift_patch or callout_shrink_patch,
        ),
        "ERR_VISUAL_PLOT_AREA_TOO_SMALL": (
            "Reduce excessive outer margins or legend band height so data layers occupy at least 14% of the page canvas.",
            ws_patch,
        ),
    }
    blocking_codes = {str(e.get("code") or "").strip() for e in blocking_errors}
    hints: List[Dict[str, Any]] = []
    seen_codes: set[str] = set()
    for item in all_items:
        code = str(item.get("code") or "").strip()
        if not code or code in seen_codes or code not in hint_map:
            continue
        sup = item.get("superseded_by")
        if sup and sup in blocking_codes:
            continue
        seen_codes.add(code)
        action, patch_hint = hint_map[code]
        if code == "WARN_DATA_COMPRESSED":
            patch_hint = item.get("config_patch_hint")  # Manual RFC 6902 proposal, never merged by auto-heal.
        hints.append(
            {
                "code": code,
                "action": action,
                "config_patch_hint": copy.deepcopy(patch_hint) if isinstance(patch_hint, dict) else None,
            }
        )
    return hints


def _iter_cfg_series_dicts_local(cfg: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """Local series iterator (zero chart_grammar import, keeps validator.py DAG-clean)."""
    out: List[Tuple[str, Dict[str, Any]]] = []
    for p_idx, pnl in enumerate(cfg.get("panels") or []):
        if not isinstance(pnl, dict):
            continue
        for l_idx, ly in enumerate(pnl.get("layers") or []):
            if not isinstance(ly, dict):
                continue
            mark = str(ly.get("mark") or "line_scatter").strip().lower()
            for s_item in ly.get("series") or []:
                if isinstance(s_item, dict):
                    out.append((mark, s_item))
    top_mark = str(cfg.get("mark") or "line_scatter").strip().lower()
    for s_item in cfg.get("series") or []:
        if isinstance(s_item, dict):
            out.append((top_mark, s_item))
    return out


def apply_extended_visual_patch(
    cfg: Mapping[str, Any],
    hint: Any,
    *,
    shrink_only: bool = False,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Apply whitelisted, strictly non-data-altering visual auto-heal leaves to a copy of `cfg`.

    Returns `(trial_cfg, applied_patch)`. Returns `(cfg, {})` if no valid leaf applies.
    """
    if not isinstance(cfg, Mapping) or not isinstance(hint, Mapping):
        return (dict(cfg) if isinstance(cfg, Mapping) else cfg), {}  # type: ignore[return-value]

    patch: Dict[str, Any] = {}
    leg_val = hint.get("legend_style")
    if isinstance(leg_val, str) and leg_val in _ALLOWED_LEGEND_STYLES and cfg.get("legend_style") != "none":
        patch["legend_style"] = leg_val

    # X-axis tick rotation (accepts x_axis.rotation, x_axis.tick_policy.rotation, or flat x_axis_rotation)
    raw_rot = None
    x_ax_hint = hint.get("x_axis")
    if isinstance(x_ax_hint, Mapping):
        if isinstance(x_ax_hint.get("tick_policy"), Mapping) and x_ax_hint["tick_policy"].get("rotation") is not None:
            raw_rot = x_ax_hint["tick_policy"].get("rotation")
        elif x_ax_hint.get("rotation") is not None:
            raw_rot = x_ax_hint.get("rotation")
    elif hint.get("x_axis_rotation") is not None:
        raw_rot = hint.get("x_axis_rotation")
    if isinstance(raw_rot, (int, float)) and not isinstance(raw_rot, bool) and math.isfinite(raw_rot) and -90.0 <= float(raw_rot) <= 90.0:
        rot_clean = int(raw_rot) if float(raw_rot).is_integer() else round(float(raw_rot), 1)
        patch["x_axis"] = {"tick_policy": {"rotation": rot_clean}}

    # Upper Y-axis headroom padding (strictly widens upper limit without touching data)
    raw_headroom = hint.get("y_headroom_pct")
    if (
        isinstance(raw_headroom, (int, float))
        and not isinstance(raw_headroom, bool)
        and math.isfinite(raw_headroom)
        and 0.0 < float(raw_headroom) <= 60.0
    ):
        patch["y_headroom_pct"] = round(float(raw_headroom), 1)

    # Marker thinning / pure-line switch for ink overload
    raw_me = hint.get("marker_every")
    if isinstance(raw_me, int) and not isinstance(raw_me, bool) and 1 <= raw_me <= 500:
        patch["marker_every"] = int(raw_me)
    if hint.get("line_only") is True:
        patch["line_only"] = True

    style = hint.get("style_overrides")
    if isinstance(style, Mapping):
        typo = style.get("typography")
        if isinstance(typo, Mapping):
            active_pt = _resolve_active_typography_pt(cfg, None) if shrink_only else None
            for k in ("tick_label_pt", "legend_pt", "callout_pt"):
                v = typo.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and 5.0 <= float(v) <= 32.0:
                    if shrink_only and active_pt is not None and float(v) >= active_pt[k]:
                        continue
                    patch.setdefault("style_overrides", {}).setdefault("typography", {})[k] = round(float(v), 2)
        colors = style.get("series_palette")
        if (
            not cfg.get("paper_style")
            and isinstance(colors, list)
            and colors
            and all(isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c) for c in colors)
        ):
            patch.setdefault("style_overrides", {})["series_palette"] = list(colors)

    layout = hint.get("layout")
    if isinstance(layout, Mapping) and isinstance(cfg.get("layout"), Mapping) and cfg["layout"]:
        for k in ("gap_mm", "margins_mm"):
            v = layout.get(k)
            if k == "gap_mm" and isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 <= float(v) <= 20.0:
                patch.setdefault("layout", {})[k] = round(float(v), 2)
            elif k == "margins_mm" and isinstance(v, Mapping):
                for edge in ("top", "bottom", "left", "right"):
                    ev = v.get(edge)
                    if isinstance(ev, (int, float)) and not isinstance(ev, bool) and 0.0 <= float(ev) <= 30.0:
                        patch.setdefault("layout", {}).setdefault(k, {})[edge] = round(float(ev), 2)

    export = hint.get("export")
    export_key = "export_spec" if isinstance(cfg.get("export_spec"), Mapping) else "export"
    if isinstance(export, Mapping) and export.get("crop") in ("page", "tight_in_page"):
        current = cfg.get(export_key) if isinstance(cfg.get(export_key), Mapping) else {}
        if (
            export["crop"] == "page"
            and current.get("trim_pad_px", cfg.get("trim_pad_px")) is None
            or export["crop"] == "tight_in_page"
            and not (current.get("crop") or cfg.get("journal_spec"))
        ):
            patch[export_key] = {"crop": export["crop"]}

    if not patch:
        return (cfg if isinstance(cfg, dict) else dict(cfg)), {}

    def _merge(dst: Dict[str, Any], src: Mapping[str, Any]) -> None:
        for key, val in src.items():
            if isinstance(val, Mapping) and isinstance(dst.get(key), dict):
                _merge(dst[key], val)
            else:
                dst[key] = copy.deepcopy(val)

    trial = copy.deepcopy(dict(cfg))
    # Apply non-x_axis keys directly via recursive merge
    direct_patch = {k: v for k, v in patch.items() if k != "x_axis"}
    _merge(trial, direct_patch)

    if "x_axis" in patch:
        rot_v = patch["x_axis"]["tick_policy"]["rotation"]
        panels_t = trial.get("panels")
        if isinstance(panels_t, list) and any(isinstance(p, dict) for p in panels_t):
            for pnl in panels_t:
                if isinstance(pnl, dict):
                    x_d = pnl.setdefault("x_axis", {})
                    if isinstance(x_d, dict):
                        tp_d = x_d.setdefault("tick_policy", {})
                        if isinstance(tp_d, dict):
                            tp_d["rotation"] = rot_v
        else:
            x_d = trial.setdefault("x_axis", {})
            if isinstance(x_d, dict):
                tp_d = x_d.setdefault("tick_policy", {})
                if isinstance(tp_d, dict):
                    tp_d["rotation"] = rot_v

    if "legend_style" in patch:
        for pnl in trial.get("panels") or []:
            if isinstance(pnl, dict) and pnl.get("legend_style") and pnl["legend_style"] != "none":
                pnl["legend_style"] = patch["legend_style"]

    palette_p = patch.get("style_overrides", {}).get("series_palette")
    if palette_p:
        for idx_s, (_mk, item) in enumerate(_iter_cfg_series_dicts_local(trial)):
            if item.get("color"):
                item["color"] = palette_p[idx_s % len(palette_p)]

    if "marker_every" in patch:
        me_v = patch["marker_every"]
        for _mk, item in _iter_cfg_series_dicts_local(trial):
            if str(item.get("marker_style") or "").lower() != "none":
                item["marker_every"] = me_v

    if patch.get("line_only") is True:
        for mk, item in _iter_cfg_series_dicts_local(trial):
            if mk in ("line_scatter", "line_symbol", "line"):
                item["marker_style"] = "none"
                if str(item.get("line_style") or "").lower() == "none":
                    item["line_style"] = "solid"

    return trial, patch


def build_auto_heal_candidates(
    cfg: Mapping[str, Any],
    audit: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """Build ordered, deduplicated, pre-validated deterministic auto-heal candidate patches."""
    if not isinstance(cfg, Mapping) or not isinstance(audit, Mapping):
        return []
    defects = visual_defects(audit)
    if not defects:
        return []

    active_pt = _resolve_active_typography_pt(cfg, None, None, defects)
    shrunk_tick = _shrink_font_pt(active_pt["tick_label_pt"], factor=0.85, floor_pt=5.5)
    shrunk_legend = _shrink_font_pt(active_pt["legend_pt"], factor=0.85, floor_pt=5.5)
    shrunk_callout = _shrink_font_pt(active_pt["callout_pt"], factor=0.85, floor_pt=5.5)

    spatial = audit.get("spatial_metrics") if isinstance(audit.get("spatial_metrics"), Mapping) else {}
    empty_corners_raw = spatial.get("empty_corners") if isinstance(spatial.get("empty_corners"), list) else []
    clean_empty_corners = [
        str(c.get("corner"))
        for c in empty_corners_raw
        if isinstance(c, Mapping) and bool(c.get("clean")) and str(c.get("corner")) in _ALLOWED_LEGEND_STYLES
    ]
    ranked_corners = [
        str(c.get("corner"))
        for c in empty_corners_raw
        if isinstance(c, Mapping) and str(c.get("corner")) in _ALLOWED_LEGEND_STYLES
    ]
    for fallback_c in ("corner_upper_right", "corner_upper_left", "corner_lower_right", "corner_lower_left"):
        if fallback_c not in ranked_corners:
            ranked_corners.append(fallback_c)

    legend_info = spatial.get("legend") if isinstance(spatial.get("legend"), Mapping) else {}
    leg_bbox = legend_info.get("bbox") if isinstance(legend_info.get("bbox"), list) else []
    already_at_interior_top = (
        len(leg_bbox) == 4
        and float(leg_bbox[0]) >= 22.0
        and float(leg_bbox[2]) <= 82.0
        and float(leg_bbox[1]) <= 22.0
    )

    cur_leg = str(cfg.get("legend_style") or "").strip().lower()
    hints_by_code = {
        str(h.get("code") or ""): h
        for h in (audit.get("aesthetics_hints") or [])
        if isinstance(h, Mapping) and h.get("code")
    }

    # Sort blocking errors before warnings; skip WARN_DATA_COMPRESSED (never auto-alter limits/scale)
    ordered_codes: List[Tuple[str, Mapping[str, Any]]] = []
    seen_code_order: set[str] = set()
    for d in sorted(defects, key=lambda item: (not str(item.get("code") or "").startswith("ERR_"), str(item.get("code") or ""))):
        c = str(d.get("code") or "")
        if not c or c == "WARN_DATA_COMPRESSED" or c in seen_code_order:
            continue
        if d.get("superseded_by") and any(x.get("code") == d.get("superseded_by") for x in defects):
            continue
        seen_code_order.add(c)
        ordered_codes.append((c, d))

    has_layout = isinstance(cfg.get("layout"), Mapping) and bool(cfg["layout"])
    queues_by_code: List[List[Dict[str, Any]]] = []

    for code, finding in ordered_codes:
        per_code_raw: List[Dict[str, Any]] = []
        # Always prioritize the explicit `aesthetics_hints` patch for this defect code first
        # (validated through `apply_extended_visual_patch` with `shrink_only=True`).
        # Exception: when a colliding legend is ALREADY placed in the top-center interior band
        # and a verified clean empty corner exists, prefer that clean corner first so a 2-round
        # auto-heal budget does not waste Round 1 re-applying the already-colliding interior_top.
        h_entry = hints_by_code.get(code)
        skip_redundant_interior_top_hint = (
            code == "ERR_VISUAL_LEGEND_COLLISION"
            and already_at_interior_top
            and bool(clean_empty_corners)
            and isinstance(h_entry, Mapping)
            and h_entry.get("config_patch_hint") == {"legend_style": "interior_top"}
        )
        if (
            h_entry
            and not skip_redundant_interior_top_hint
            and isinstance(h_entry.get("config_patch_hint"), dict)
            and h_entry["config_patch_hint"]
        ):
            per_code_raw.append({
                "code": code,
                "strategy": f"hint_{code.lower()}",
                "action": str(h_entry.get("action") or f"Apply hint for {code}"),
                "patch": copy.deepcopy(h_entry["config_patch_hint"]),
            })

        if code == "ERR_VISUAL_TICK_OVERLAP":
            per_code_raw.append({
                "code": code, "strategy": "x_tick_rotate_45",
                "action": "Rotate overlapping categorical X-tick labels 45 degrees.",
                "patch": {"x_axis": {"tick_policy": {"rotation": 45}}},
            })
            per_code_raw.append({
                "code": code, "strategy": "x_tick_rotate_35",
                "action": "Rotate overlapping categorical X-tick labels 35 degrees.",
                "patch": {"x_axis": {"tick_policy": {"rotation": 35}}},
            })
            if shrunk_tick is not None:
                per_code_raw.append({
                    "code": code, "strategy": "x_tick_rotate_45_and_shrink",
                    "action": f"Rotate X-ticks 45 degrees and shrink tick_label_pt to {shrunk_tick} pt.",
                    "patch": {"x_axis": {"tick_policy": {"rotation": 45}}, "style_overrides": {"typography": {"tick_label_pt": shrunk_tick}}},
                })
                per_code_raw.append({
                    "code": code, "strategy": "shrink_tick_font_rel",
                    "action": f"Shrink tick_label_pt relatively to {shrunk_tick} pt.",
                    "patch": {"style_overrides": {"typography": {"tick_label_pt": shrunk_tick}}},
                })
        elif code == "WARN_VISUAL_TICK_CROWDING":
            if finding.get("axis") in (None, "x"):
                per_code_raw.append({
                    "code": code, "strategy": "x_tick_rotate_45",
                    "action": "Rotate crowded X-tick labels 45 degrees.",
                    "patch": {"x_axis": {"tick_policy": {"rotation": 45}}},
                })
            if shrunk_tick is not None:
                per_code_raw.append({
                    "code": code, "strategy": "shrink_tick_font_rel",
                    "action": f"Shrink tick_label_pt relatively to {shrunk_tick} pt.",
                    "patch": {"style_overrides": {"typography": {"tick_label_pt": shrunk_tick}}},
                })
        elif code == "ERR_VISUAL_LEGEND_COLLISION":
            # Prefer the single cleanest empty corner first, then immediately offer frame-outside
            # `shared_band` so wide multi-series legends on narrow single-column figures always get
            # a guaranteed collision-free option within the default 2-round auto-heal budget.
            top_clean = [c for c in clean_empty_corners if c != cur_leg]
            if top_clean:
                per_code_raw.append({
                    "code": code, "strategy": f"legend_{top_clean[0]}",
                    "action": f"Relocate colliding legend to verified empty corner {top_clean[0]}.",
                    "patch": {"legend_style": top_clean[0]},
                })
            if cur_leg != "shared_band":
                per_code_raw.append({
                    "code": code, "strategy": "legend_shared_band",
                    "action": "Move legend to a shared_band above the plot frame.",
                    "patch": {"legend_style": "shared_band"},
                })
            if cur_leg != "interior_top" and not already_at_interior_top:
                per_code_raw.append({
                    "code": code, "strategy": "legend_interior_top",
                    "action": "Move colliding legend to interior_top.",
                    "patch": {"legend_style": "interior_top"},
                })
            for corner in top_clean[1:]:
                per_code_raw.append({
                    "code": code, "strategy": f"legend_{corner}",
                    "action": f"Relocate colliding legend to verified empty corner {corner}.",
                    "patch": {"legend_style": corner},
                })
            per_code_raw.append({
                "code": code, "strategy": "legend_interior_top_headroom_25",
                "action": "Move legend to interior_top and add +25% upper Y headroom.",
                "patch": {"legend_style": "interior_top", "y_headroom_pct": 25.0},
            })
            for corner in ranked_corners:
                if corner == cur_leg or corner in clean_empty_corners:
                    continue
                per_code_raw.append({
                    "code": code, "strategy": f"legend_{corner}",
                    "action": f"Relocate colliding legend to alternate corner {corner}.",
                    "patch": {"legend_style": corner},
                })
            per_code_raw.append({
                "code": code, "strategy": "y_headroom_18pct",
                "action": "Add +18% upper Y headroom so legend clears top curves.",
                "patch": {"y_headroom_pct": 18.0},
            })
        elif code == "ERR_VISUAL_TEXT_OVERFLOW":
            ov_p: Dict[str, Any] = {"legend_style": "interior_top"}
            if shrunk_legend is not None:
                ov_p["style_overrides"] = {"typography": {"legend_pt": shrunk_legend}}
            per_code_raw.append({
                "code": code, "strategy": "overflow_interior_top_rel_shrink",
                "action": "Move overflowing legend to interior_top with relative font shrink.",
                "patch": ov_p,
            })
            if shrunk_legend is not None:
                per_code_raw.append({
                    "code": code, "strategy": "shrink_legend_font_rel",
                    "action": f"Shrink legend_pt relatively to {shrunk_legend} pt.",
                    "patch": {"style_overrides": {"typography": {"legend_pt": shrunk_legend}}},
                })
            if cur_leg != "shared_band":
                per_code_raw.append({
                    "code": code, "strategy": "legend_shared_band",
                    "action": "Use shared_band legend to prevent frame overflow.",
                    "patch": {"legend_style": "shared_band"},
                })
        elif code in ("ERR_VISUAL_TEXT_OVERLAP", "WARN_VISUAL_LABEL_DATA_COLLISION", "ERR_VISUAL_DATA_LABEL_OVERLAP", "WARN_VISUAL_DATA_LABEL_OVERLAP"):
            if shrunk_callout is not None:
                per_code_raw.append({
                    "code": code, "strategy": "shrink_callout_font_rel",
                    "action": f"Shrink callout_pt relatively to {shrunk_callout} pt.",
                    "patch": {"style_overrides": {"typography": {"callout_pt": shrunk_callout}}},
                })
            if has_layout:
                per_code_raw.append({
                    "code": code, "strategy": "increase_layout_gap",
                    "action": "Increase panel gap_mm to separate overlapping labels.",
                    "patch": {"layout": {"gap_mm": 4.0}},
                })
        elif code == "WARN_VISUAL_DATA_LABEL_CLIP":
            per_code_raw.append({
                "code": code, "strategy": "y_headroom_18pct",
                "action": "Add +18% upper Y headroom for top value labels.",
                "patch": {"y_headroom_pct": 18.0},
            })
            per_code_raw.append({
                "code": code, "strategy": "y_headroom_22pct",
                "action": "Add +22% upper Y headroom for tall value labels.",
                "patch": {"y_headroom_pct": 22.0},
            })
        elif code == "WARN_VISUAL_INK_OVERLOAD":
            rec_me = int(finding.get("recommended_marker_every") or 10)
            per_code_raw.append({
                "code": code, "strategy": "thin_markers",
                "action": f"Thin dense markers with marker_every={rec_me}.",
                "patch": {"marker_every": max(2, rec_me)},
            })
            per_code_raw.append({
                "code": code, "strategy": "switch_line_only",
                "action": "Switch dense line_scatter series to pure line_only.",
                "patch": {"line_only": True},
            })
        elif code in ("ERR_VISUAL_AXIS_TITLE_COLLISION", "WARN_VISUAL_AXIS_TITLE_COLLISION"):
            if shrunk_tick is not None:
                per_code_raw.append({
                    "code": code, "strategy": "shrink_tick_font_rel",
                    "action": f"Shrink tick_label_pt relatively to {shrunk_tick} pt for axis-title clearance.",
                    "patch": {"style_overrides": {"typography": {"tick_label_pt": shrunk_tick}}},
                })
            if has_layout:
                per_code_raw.append({
                    "code": code, "strategy": "expand_axis_margins",
                    "action": "Increase left/bottom layout margins for axis title clearance.",
                    "patch": {"layout": {"margins_mm": {"left": 10.0, "right": 6.0, "top": 6.0, "bottom": 10.0}}},
                })
        elif code in ("ERR_VISUAL_COLORBAR_CLIP", "WARN_VISUAL_COLORBAR_CLIP"):
            cb_p: Dict[str, Any] = {"export": {"crop": "page"}}
            if has_layout:
                cb_p["layout"] = {"margins_mm": {"left": 8.0, "right": 11.0, "top": 6.0, "bottom": 8.0}}
            per_code_raw.append({
                "code": code, "strategy": "expand_right_margin_for_colorbar",
                "action": "Set export.crop='page' and reserve wider right margin for colorbar.",
                "patch": cb_p,
            })

        # Pre-validate per-code queue (drop no-ops and intra-code duplicates before interleaving)
        code_queue: List[Dict[str, Any]] = []
        code_seen: set[str] = set()
        for cand in per_code_raw:
            trial, applied = apply_extended_visual_patch(cfg, cand["patch"], shrink_only=True)
            if not applied or trial == dict(cfg):
                continue
            key_s = json.dumps(applied, sort_keys=True, ensure_ascii=False)
            if key_s in code_seen:
                continue
            code_seen.add(key_s)
            code_queue.append({
                "code": cand["code"],
                "strategy": cand["strategy"],
                "action": cand["action"],
                "patch": applied,
            })
        if code_queue:
            queues_by_code.append(code_queue)

    # Interleave breadth-first across distinct defect codes:
    # Pass 0 tries the primary candidate for EVERY defect code before Pass 1+ tries secondary fallbacks.
    validated: List[Dict[str, Any]] = []
    seen_patches: set[str] = set()
    max_depth = max((len(q) for q in queues_by_code), default=0)
    for depth in range(max_depth):
        for q in queues_by_code:
            if depth >= len(q):
                continue
            cand = q[depth]
            key_s = json.dumps(cand["patch"], sort_keys=True, ensure_ascii=False)
            if key_s in seen_patches:
                continue
            seen_patches.add(key_s)
            validated.append(cand)
    return validated


_VLM_CRITIC_PRESETS: Dict[str, Dict[str, Any]] = {
    "doubao": {
        "provider": "doubao",
        "default_base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "base_url_envs": ("ORIGINSCI_CRITIC_BASE_URL", "ARK_BASE_URL", "DOUBAO_BASE_URL"),
        "model_envs": ("ORIGINSCI_CRITIC_MODEL", "DOUBAO_VLM_MODEL", "ARK_MODEL"),
        "default_model": "doubao-1-5-vision-pro-32k-250115",
        "api_key_envs": ("ORIGINSCI_CRITIC_API_KEY", "ARK_API_KEY", "DOUBAO_API_KEY"),
    },
    "qwen": {
        "provider": "qwen",
        "default_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "base_url_envs": ("ORIGINSCI_CRITIC_BASE_URL", "DASHSCOPE_BASE_URL", "QWEN_BASE_URL"),
        "model_envs": ("ORIGINSCI_CRITIC_MODEL", "QWEN_VLM_MODEL", "DASHSCOPE_VLM_MODEL"),
        "default_model": "qwen-vl-max-latest",
        "api_key_envs": ("ORIGINSCI_CRITIC_API_KEY", "DASHSCOPE_API_KEY", "QWEN_API_KEY"),
    },
    "glm": {
        "provider": "glm",
        "default_base_url": "https://open.bigmodel.cn/api/paas/v4",
        "base_url_envs": ("ORIGINSCI_CRITIC_BASE_URL", "ZHIPU_BASE_URL", "GLM_BASE_URL"),
        "model_envs": ("ORIGINSCI_CRITIC_MODEL", "GLM_VLM_MODEL", "ZHIPU_VLM_MODEL"),
        "default_model": "glm-4v-plus",
        "api_key_envs": ("ORIGINSCI_CRITIC_API_KEY", "ZHIPUAI_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY"),
    },
    "gemini": {
        "provider": "gemini",
        "default_base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "base_url_envs": ("ORIGINSCI_CRITIC_BASE_URL", "GEMINI_OPENAI_BASE_URL"),
        "model_envs": ("ORIGINSCI_CRITIC_MODEL", "GEMINI_VLM_MODEL"),
        "default_model": "gemini-2.5-flash",
        "api_key_envs": ("ORIGINSCI_CRITIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"),
    },
    "openai_compat": {
        "provider": "openai_compat",
        "default_base_url": "",
        "base_url_envs": ("ORIGINSCI_CRITIC_BASE_URL", "OPENAI_BASE_URL"),
        "model_envs": ("ORIGINSCI_CRITIC_MODEL", "OPENAI_VLM_MODEL"),
        "default_model": "",
        "api_key_envs": ("ORIGINSCI_CRITIC_API_KEY", "OPENAI_API_KEY"),
    },
}

_VLM_PRESET_ALIASES: Dict[str, str] = {
    "volcengine": "doubao",
    "ark": "doubao",
    "dashscope": "qwen",
    "qwen_vl": "qwen",
    "zhipu": "glm",
    "bigmodel": "glm",
    "google": "gemini",
    "openai": "openai_compat",
}

_ALL_VLM_SECRET_ENVS: Tuple[str, ...] = (
    "ORIGINSCI_CRITIC_API_KEY",
    "ARK_API_KEY",
    "DOUBAO_API_KEY",
    "DASHSCOPE_API_KEY",
    "QWEN_API_KEY",
    "ZHIPUAI_API_KEY",
    "ZHIPU_API_KEY",
    "GLM_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
)


def redact_vlm_text(
    value: Any,
    *,
    extra_secrets: Sequence[str] = (),
    env: Optional[Mapping[str, str]] = None,
) -> str:
    """Redact API keys and Bearer tokens from critic logs, errors, and receipts."""
    text = str(value or "")
    env_map = env if isinstance(env, Mapping) else os.environ
    secrets: List[str] = []
    for k in _ALL_VLM_SECRET_ENVS:
        sv = str(env_map.get(k) or "").strip()
        if sv:
            secrets.append(sv)
    for ex in extra_secrets:
        sv = str(ex or "").strip()
        if sv:
            secrets.append(sv)
    for sv in sorted(set(secrets), key=len, reverse=True):
        text = text.replace(sv, "[REDACTED]")
    text = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._\-]+", "Bearer [REDACTED]", text)
    return text


def resolve_vlm_critic_config(
    spec: Optional[str] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Resolve opt-in VLM critic preset/command config with zero-network default and secret redaction.

    Never stores raw secret values in the returned dictionary; callers read the bearer token from
    `os.environ.get(cfg['api_key_env'])` only at outbound HTTP send time.
    """
    env_map = env if isinstance(env, Mapping) else os.environ
    try:
        timeout_s = max(1.0, float(env_map.get("ORIGINSCI_VISUAL_CRITIC_TIMEOUT_S", "30") or "30"))
    except (TypeError, ValueError):
        timeout_s = 30.0
    in_mcp = (
        str(env_map.get("ORIGINSCI_MCP_CALL") or "") == "1"
        or str(env_map.get("ORIGINSCI_MCP_WORKER_CHILD") or "") == "1"
    )
    raw = str(spec if spec is not None else (env_map.get("ORIGINSCI_VISUAL_CRITIC") or "")).strip()
    if not raw or raw.lower() in ("none", "off", "disabled", "false", "0"):
        return {
            "enabled": False,
            "kind": "disabled",
            "provider": "none",
            "network_required": False,
            "ready": False,
            "reason": "disabled",
            "base_url": None,
            "model": None,
            "api_key_present": False,
            "api_key_env": None,
            "api_key_redacted": None,
            "timeout_s": timeout_s,
            "command": None,
            "missing_env": [],
            "mcp_forbidden": False,
        }

    if raw.startswith("cmd:"):
        command = raw[4:].strip()
        return {
            "enabled": bool(command),
            "kind": "cmd",
            "provider": "local_cmd",
            "network_required": False,
            "ready": bool(command) and not in_mcp,
            "reason": "mcp_cmd_forbidden" if in_mcp else ("ok" if command else "empty_command"),
            "base_url": None,
            "model": None,
            "api_key_present": False,
            "api_key_env": None,
            "api_key_redacted": None,
            "timeout_s": timeout_s,
            "command": command or None,
            "missing_env": [],
            "mcp_forbidden": in_mcp,
        }

    # Parse optional `provider:model_override` syntax (e.g. `qwen:qwen-vl-max`, `doubao:ep-123`)
    provider_tok, model_override = (raw.split(":", 1) + [""])[:2]
    provider_key = _VLM_PRESET_ALIASES.get(provider_tok.strip().lower(), provider_tok.strip().lower())
    preset = _VLM_CRITIC_PRESETS.get(provider_key)
    if preset is None:
        return {
            "enabled": False,
            "kind": "unsupported",
            "provider": provider_key,
            "network_required": False,
            "ready": False,
            "reason": "unsupported_spec",
            "base_url": None,
            "model": None,
            "api_key_present": False,
            "api_key_env": None,
            "api_key_redacted": None,
            "timeout_s": timeout_s,
            "command": None,
            "missing_env": [],
            "mcp_forbidden": False,
        }

    base_url = ""
    for k in preset["base_url_envs"]:
        v = str(env_map.get(k) or "").strip()
        if v:
            base_url = v
            break
    if not base_url:
        base_url = str(preset["default_base_url"])

    model = model_override.strip()
    if not model:
        for k in preset["model_envs"]:
            v = str(env_map.get(k) or "").strip()
            if v:
                model = v
                break
    if not model:
        model = str(preset["default_model"])

    api_key_env: Optional[str] = None
    api_key_present = False
    for k in preset["api_key_envs"]:
        v = str(env_map.get(k) or "").strip()
        if v:
            api_key_env = k
            api_key_present = True
            break

    missing_env: List[str] = []
    if not base_url:
        missing_env.append(preset["base_url_envs"][0])
    if not model:
        missing_env.append(preset["model_envs"][0])
    if not api_key_present:
        missing_env.append(preset["api_key_envs"][-1] if preset["provider"] != "openai_compat" else "ORIGINSCI_CRITIC_API_KEY")

    ready = bool(base_url and model and api_key_present)
    return {
        "enabled": True,
        "kind": "openai_compat",
        "provider": preset["provider"],
        "network_required": True,
        "ready": ready,
        "reason": "ok" if ready else "config_missing",
        "base_url": base_url or None,
        "model": model or None,
        "api_key_present": api_key_present,
        "api_key_env": api_key_env,
        "api_key_redacted": "[REDACTED]" if api_key_present else None,
        "timeout_s": timeout_s,
        "command": None,
        "missing_env": missing_env,
        "mcp_forbidden": False,
    }


def _compute_pct_rects_union_ratio(rects_pct: Sequence[Sequence[float]]) -> float:
    """Compute union area of `[left_pct, top_pct, width_pct, height_pct]` rectangles divided by `10000.0` (`[0..1]`)."""
    clean: List[tuple[float, float, float, float]] = []
    xs_s: set[float] = set()
    ys_s: set[float] = set()
    for r in rects_pct:
        if len(r) < 4:
            continue
        x0 = max(0.0, min(100.0, float(r[0])))
        y0 = max(0.0, min(100.0, float(r[1])))
        x1 = max(0.0, min(100.0, float(r[0]) + float(r[2])))
        y1 = max(0.0, min(100.0, float(r[1]) + float(r[3])))
        if x1 - x0 <= 1e-6 or y1 - y0 <= 1e-6:
            continue
        clean.append((x0, y0, x1, y1))
        xs_s.update((x0, x1))
        ys_s.update((y0, y1))
    if not clean:
        return 0.0
    if len(clean) == 1:
        c0 = clean[0]
        return ((c0[2] - c0[0]) * (c0[3] - c0[1])) / 10000.0
    xs = sorted(xs_s)
    ys = sorted(ys_s)
    area = 0.0
    for ix in range(len(xs) - 1):
        cx = 0.5 * (xs[ix] + xs[ix + 1])
        dx = xs[ix + 1] - xs[ix]
        for iy in range(len(ys) - 1):
            cy = 0.5 * (ys[iy] + ys[iy + 1])
            if any(rx0 <= cx <= rx1 and ry0 <= cy <= ry1 for rx0, ry0, rx1, ry1 in clean):
                area += dx * (ys[iy + 1] - ys[iy])
    return area / 10000.0


def _detect_2d_frame_spine_box_px(
    arr_u8: Any,
    *,
    exp_fw_px: Optional[float] = None,
    exp_fh_px: Optional[float] = None,
) -> Optional[tuple[float, float, float, float]]:
    """Locate 2D Cartesian axis frame `[fx0, fy0, fx1, fy1]` in image pixels from horizontal/vertical dark spines."""
    import numpy as np

    h, w = int(arr_u8.shape[0]), int(arr_u8.shape[1])
    if h < 48 or w < 48:
        return None
    dark = arr_u8.max(axis=2) < 115
    min_h_run = max(24, int(round((0.58 * exp_fw_px) if (exp_fw_px and exp_fw_px > 40.0) else (0.36 * w))))
    min_v_run = max(24, int(round((0.58 * exp_fh_px) if (exp_fh_px and exp_fh_px > 40.0) else (0.36 * h))))
    h_rows = np.where(dark.sum(axis=1) >= min_h_run)[0]
    v_cols = np.where(dark.sum(axis=0) >= min_v_run)[0]
    if len(h_rows) == 0 or len(v_cols) == 0:
        return None
    fx0 = float(v_cols.min())
    fx1 = float(v_cols.max())
    fy0 = float(h_rows.min())
    fy1 = float(h_rows.max())
    # Handle `open_l` frame (only left vertical spine + bottom horizontal spine present)
    if (fx1 - fx0) < 12.0 and exp_fw_px and exp_fw_px > 30.0:
        fx1 = min(float(w - 2), fx0 + float(exp_fw_px))
    if (fy1 - fy0) < 12.0 and exp_fh_px and exp_fh_px > 30.0:
        fy0 = max(1.0, fy1 - float(exp_fh_px))
    det_w = fx1 - fx0
    det_h = fy1 - fy0
    if det_w < 0.22 * w or det_h < 0.22 * h:
        return None
    if exp_fw_px and exp_fw_px > 30.0 and abs(det_w - exp_fw_px) > 0.18 * exp_fw_px:
        return None
    if exp_fh_px and exp_fh_px > 30.0 and abs(det_h - exp_fh_px) > 0.18 * exp_fh_px:
        return None
    return (fx0, fy0, fx1, fy1)


def _check_transparent_legend_pixel_collision(
    arr_u8: Any,
    bg_rgb: Any,
    *,
    leg_bbox_pct: tuple[float, float, float, float],
    leg_horizontal: bool,
    layer_rect_pct: Optional[tuple[float, float, float, float]],
    is_2d_cartesian: bool,
    is_page_crop: bool,
    pw_in: float,
    ph_in: float,
    dpi_pair: Optional[tuple[float, float]],
    rec: Optional[Mapping[str, Any]],
    orig_size_px: tuple[int, int],
) -> Optional[Dict[str, Any]]:
    """
    Detect data ink colliding with a transparent `Legend` (`not box_frame`) on a rendered primary raster:
      1. Projects `leg_bbox_pct` (`0..100%`) into `arr_u8` pixel coordinates via `pre_trim_size_px` +
         `trim_crop_box_px` (on `crop=='page'`), 2D axis frame spine alignment, or physical DPI scale.
      2. Flood-fills 8-connected foreground ink (`fg_mask`) entering from the outer ring of
         `[lx0-4:lx1+4, ly0-4:ly1+4]` into the interior legend label region (`> 5.0%`), or detects a
         contiguous chromatic fill block (`> 22.0%` of the label box).
    """
    from collections import deque
    import numpy as np

    ah, aw = int(arr_u8.shape[0]), int(arr_u8.shape[1])
    ow, oh = int(orig_size_px[0]), int(orig_size_px[1])
    if ah < 40 or aw < 40 or ow < 40 or oh < 40:
        return None
    sx_an = float(aw) / float(ow)
    sy_an = float(ah) / float(oh)
    dx_dpi = float(dpi_pair[0]) if (dpi_pair and dpi_pair[0] > 0) else (float(ow) / max(pw_in, 1.0) if pw_in > 0 else 0.0)
    dy_dpi = float(dpi_pair[1]) if (dpi_pair and dpi_pair[1] > 0) else (float(oh) / max(ph_in, 1.0) if ph_in > 0 else 0.0)

    proj_fn = None
    frame_px_box: Optional[tuple[float, float, float, float]] = None

    if is_page_crop:
        pre_sz = rec.get("pre_trim_size_px") if isinstance(rec, Mapping) else None
        crop_bx = rec.get("trim_crop_box_px") if isinstance(rec, Mapping) else None
        if (
            isinstance(pre_sz, (list, tuple))
            and len(pre_sz) == 2
            and isinstance(crop_bx, (list, tuple))
            and len(crop_bx) == 4
            and float(pre_sz[0]) > 0
            and float(pre_sz[1]) > 0
        ):
            pre_w, pre_h = float(pre_sz[0]), float(pre_sz[1])
            cx0, cy0, cx1, cy1 = [float(v) for v in crop_bx]
            cw_c = max(1.0, cx1 - cx0)
            ch_c = max(1.0, cy1 - cy0)
            proj_fn = lambda xp, yp: (
                (((xp / 100.0) * pre_w - cx0) * (float(ow) / cw_c)) * sx_an,
                (((yp / 100.0) * pre_h - cy0) * (float(oh) / ch_c)) * sy_an,
            )
        else:
            proj_fn = lambda xp, yp: ((xp / 100.0) * float(aw), (yp / 100.0) * float(ah))
        if layer_rect_pct is not None:
            fl, ft, fw, fh = layer_rect_pct
            p0 = proj_fn(fl, ft)
            p1 = proj_fn(fl + fw, ft + fh)
            frame_px_box = (p0[0], p0[1], p1[0], p1[1])
    else:
        if is_2d_cartesian and layer_rect_pct is not None and layer_rect_pct[2] > 5.0 and layer_rect_pct[3] > 5.0:
            fl, ft, fw, fh = layer_rect_pct
            exp_fw = ((fw / 100.0) * pw_in * dx_dpi * sx_an) if (pw_in > 0 and dx_dpi > 0) else None
            exp_fh = ((fh / 100.0) * ph_in * dy_dpi * sy_an) if (ph_in > 0 and dy_dpi > 0) else None
            det_f = _detect_2d_frame_spine_box_px(arr_u8, exp_fw_px=exp_fw, exp_fh_px=exp_fh)
            if det_f is not None:
                fx0, fy0, fx1, fy1 = det_f
                frame_px_box = det_f
                proj_fn = lambda xp, yp: (
                    fx0 + ((xp - fl) / fw) * (fx1 - fx0),
                    fy0 + ((yp - ft) / fh) * (fy1 - fy0),
                )
        if proj_fn is None and pw_in > 0 and ph_in > 0:
            page_ar = pw_in / ph_in
            img_ar = float(ow) / float(oh)
            if abs(img_ar - page_ar) <= 0.06 * page_ar:
                proj_fn = lambda xp, yp: ((xp / 100.0) * float(aw), (yp / 100.0) * float(ah))

    if proj_fn is None:
        return None

    lx0_f, ly0_f = proj_fn(leg_bbox_pct[0], leg_bbox_pct[1])
    lx1_f, ly1_f = proj_fn(leg_bbox_pct[2], leg_bbox_pct[3])
    lx0, lx1 = int(round(min(lx0_f, lx1_f))), int(round(max(lx0_f, lx1_f)))
    ly0, ly1 = int(round(min(ly0_f, ly1_f))), int(round(max(ly0_f, ly1_f)))

    # Keep outer ring strictly inside axis spines/ticks so frame borders never masquerade as data curves
    bound_x0, bound_y0, bound_x1, bound_y1 = 1, 1, aw - 1, ah - 1
    if frame_px_box is not None:
        f_w_px = frame_px_box[2] - frame_px_box[0]
        f_h_px = frame_px_box[3] - frame_px_box[1]
        if (
            lx0 >= frame_px_box[0] - 4
            and lx1 <= frame_px_box[2] + 4
            and ly0 >= frame_px_box[1] - 4
            and ly1 <= frame_px_box[3] + 4
        ):
            spine_pad = max(5, int(round(0.014 * min(f_w_px, f_h_px))))
            bound_x0 = max(bound_x0, int(round(frame_px_box[0])) + spine_pad)
            bound_y0 = max(bound_y0, int(round(frame_px_box[1])) + spine_pad)
            bound_x1 = min(bound_x1, int(round(frame_px_box[2])) - spine_pad)
            bound_y1 = min(bound_y1, int(round(frame_px_box[3])) - spine_pad)

    lx0 = max(bound_x0, lx0)
    ly0 = max(bound_y0, ly0)
    lx1 = min(bound_x1, lx1)
    ly1 = min(bound_y1, ly1)
    bw_px = lx1 - lx0
    bh_px = ly1 - ly0
    if bw_px < 14 or bh_px < 10:
        return None

    pad_out = max(8, min(16, int(round(0.009 * max(aw, ah)))))
    px0 = max(bound_x0, lx0 - pad_out)
    py0 = max(bound_y0, ly0 - pad_out)
    px1 = min(bound_x1, lx1 + pad_out)
    py1 = min(bound_y1, ly1 + pad_out)
    pw_p = px1 - px0
    ph_p = py1 - py0
    if pw_p < 16 or ph_p < 12:
        return None

    patch_i16 = arr_u8[py0:py1, px0:px1, :].astype(np.int16)
    diff_p = np.abs(patch_i16 - bg_rgb).max(axis=2)
    fg_p = diff_p > 20

    # Define interior legend label box (skipping left swatch column on vertical single-column legends)
    lbl_x0_abs = (lx0 + int(round(0.20 * bw_px))) if (not leg_horizontal and bw_px >= 36) else (lx0 + 2)
    lbl_x1_abs = max(lbl_x0_abs + 6, lx1 - 2)
    lbl_y0_abs = ly0 + 1
    lbl_y1_abs = max(lbl_y0_abs + 6, ly1 - 1)
    rx0, rx1 = max(0, lbl_x0_abs - px0), min(pw_p, lbl_x1_abs - px0)
    ry0, ry1 = max(0, lbl_y0_abs - py0), min(ph_p, lbl_y1_abs - py0)
    lbl_area = max(1, (rx1 - rx0) * (ry1 - ry0))

    # 1. 8-connected BFS from outer perimeter ring of `[lx0-4:lx1+4, ly0-4:ly1+4]`
    visited = np.zeros((ph_p, pw_p), dtype=bool)
    q: deque[tuple[int, int]] = deque()
    for xx in range(pw_p):
        if fg_p[0, xx] and not visited[0, xx]:
            visited[0, xx] = True
            q.append((0, xx))
        if fg_p[ph_p - 1, xx] and not visited[ph_p - 1, xx]:
            visited[ph_p - 1, xx] = True
            q.append((ph_p - 1, xx))
    for yy in range(ph_p):
        if fg_p[yy, 0] and not visited[yy, 0]:
            visited[yy, 0] = True
            q.append((yy, 0))
        if fg_p[yy, pw_p - 1] and not visited[yy, pw_p - 1]:
            visited[yy, pw_p - 1] = True
            q.append((yy, pw_p - 1))

    while q:
        cy, cx = q.popleft()
        y_min = 0 if cy == 0 else cy - 1
        y_max = ph_p - 1 if cy == ph_p - 1 else cy + 1
        x_min = 0 if cx == 0 else cx - 1
        x_max = pw_p - 1 if cx == pw_p - 1 else cx + 1
        for ny in range(y_min, y_max + 1):
            for nx in range(x_min, x_max + 1):
                if fg_p[ny, nx] and not visited[ny, nx]:
                    visited[ny, nx] = True
                    q.append((ny, nx))

    crossing_in_lbl = int(visited[ry0:ry1, rx0:rx1].sum())
    crossing_ratio = crossing_in_lbl / float(lbl_area)
    if crossing_ratio > 0.05:
        return {
            "kind": "crossing_ink",
            "crossing_ratio": round(crossing_ratio, 4),
            "pixel_box": [lx0, ly0, lx1, ly1],
        }

    # 2. Perimeter-connected colored non-background fill crossing into > 16% of the legend label box
    # (enclosed internal bar/area legend swatches never touch the outer `pad_out` perimeter ring)
    sat_p = (diff_p > 18) & ((patch_i16.max(axis=2) - patch_i16.min(axis=2)) >= 18)
    if float(sat_p[ry0:ry1, rx0:rx1].sum()) / float(lbl_area) > 0.16:
        vis_sat = np.zeros((ph_p, pw_p), dtype=bool)
        qs: deque[tuple[int, int]] = deque()
        for xx in range(pw_p):
            if sat_p[0, xx] and not vis_sat[0, xx]:
                vis_sat[0, xx] = True
                qs.append((0, xx))
            if sat_p[ph_p - 1, xx] and not vis_sat[ph_p - 1, xx]:
                vis_sat[ph_p - 1, xx] = True
                qs.append((ph_p - 1, xx))
        for yy in range(ph_p):
            if sat_p[yy, 0] and not vis_sat[yy, 0]:
                vis_sat[yy, 0] = True
                qs.append((yy, 0))
            if sat_p[yy, pw_p - 1] and not vis_sat[yy, pw_p - 1]:
                vis_sat[yy, pw_p - 1] = True
                qs.append((yy, pw_p - 1))
        while qs:
            cy_s, cx_s = qs.popleft()
            y_min_s = 0 if cy_s == 0 else cy_s - 1
            y_max_s = ph_p - 1 if cy_s == ph_p - 1 else cy_s + 1
            x_min_s = 0 if cx_s == 0 else cx_s - 1
            x_max_s = pw_p - 1 if cx_s == pw_p - 1 else cx_s + 1
            for ny_s in range(y_min_s, y_max_s + 1):
                for nx_s in range(x_min_s, x_max_s + 1):
                    if sat_p[ny_s, nx_s] and not vis_sat[ny_s, nx_s]:
                        vis_sat[ny_s, nx_s] = True
                        qs.append((ny_s, nx_s))
        ext_sat_ratio = int(vis_sat[ry0:ry1, rx0:rx1].sum()) / float(lbl_area)
        if ext_sat_ratio > 0.16:
            return {
                "kind": "colored_fill",
                "colored_fill_ratio": round(ext_sat_ratio, 4),
                "pixel_box": [lx0, ly0, lx1, ly1],
            }
    return None


def audit_rendered_deliverables(
    exported_files: Sequence[str | Path] | Mapping[str, Any],
    *,
    fig_spec: Optional[Any] = None,
    export_spec: Optional[Mapping[str, Any]] = None,
    opju_snapshot: Optional[Mapping[str, Any]] = None,
    layout_plan: Optional[Any] = None,
    compose_plan: Optional[Mapping[str, Any]] = None,
    compose_receipt: Optional[Mapping[str, Any]] = None,
    offline_mode: bool = False,
) -> Dict[str, Any]:
    """
    Post-render deliverable, visual QA, and OPJU snapshot fidelity closed loop (v8.7).
    Uses ONLY stdlib + Pillow + numpy (zero discipline-pack imports, zero Origin COM).

    Checks:
      1. File & binary integrity (exists, non-empty, `.opju`/`.opj`/`.pdf` tail/headers, `.xlsx`,
         full raster pixel decode catching truncated streams, requested `ExportReceipt` completeness).
      2. Image metadata vs `export_spec` (separating `qa_preview` thumbnails from `primary_raster`;
         DPI tolerance, TIFF compression tag & RGB/RGBA/indexed-RGB color mode, `crop=='page'` width).
      3. Calibrated pixel-level visual QA (dimension explosion, flat blank `ERR_VISUAL_BLANK`,
         ultra-sparse `WARN_VISUAL_NEAR_BLANK`, `WARN_VISUAL_WHITESPACE`, `WARN_VISUAL_EDGE_CLIP`,
         and isolated stray border line `WARN_VISUAL_STRAY_LINE`).
      4. OPJU snapshot fidelity (broken non-error-bar plots respecting `data_kind=='matrix'`,
         declared `axis_targets` direction/scale/limits/unverified readbacks, and rendered layout drift).
    """
    import numpy as np
    from PIL import Image

    blocking_errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    files_meta: Dict[str, Dict[str, Any]] = {}
    graphs_meta: Dict[str, Dict[str, Any]] = {}
    passed_file_integrity = True

    def _add_err(code: str, detail: str, **extra: Any) -> None:
        item: Dict[str, Any] = {"level": "error", "code": code, "detail": detail}
        for k, v in extra.items():
            if v is not None:
                item[k] = v
        blocking_errors.append(item)

    def _add_warn(code: str, detail: str, **extra: Any) -> None:
        item: Dict[str, Any] = {"level": "warning", "code": code, "detail": detail}
        for k, v in extra.items():
            if v is not None:
                item[k] = v
        warnings.append(item)

    fig_d = _obj_to_plain_dict(fig_spec)
    plan_d = _obj_to_plain_dict(layout_plan)
    exp_d: Dict[str, Any] = dict(export_spec) if isinstance(export_spec, Mapping) else {}
    snap_d: Dict[str, Any] = dict(opju_snapshot) if isinstance(opju_snapshot, Mapping) else {}

    # Merge explicit exported_files + opju_snapshot["exports"] receipts
    receipts_by_key: Dict[str, Dict[str, Any]] = {}
    ordered_paths: List[Path] = []
    seen_keys: set[str] = set()

    def _path_key(p: Path) -> str:
        try:
            return str(p.resolve()).lower()
        except OSError:
            return str(p).lower()

    def _register_path(p: Path) -> None:
        k = _path_key(p)
        if k not in seen_keys:
            seen_keys.add(k)
            ordered_paths.append(p)

    for p in _flatten_exported_file_paths(exported_files):
        _register_path(p)

    raw_exports = snap_d.get("exports")
    if isinstance(raw_exports, (list, tuple)):
        for rec in raw_exports:
            if not isinstance(rec, Mapping):
                continue
            rec_d = dict(rec)
            r_path = rec_d.get("path")
            r_req = bool(rec_d.get("requested", False))
            r_fmt = str(rec_d.get("format") or "").strip().lower()
            r_graph = rec_d.get("graph_name")
            if r_path and str(r_path).strip():
                p = Path(str(r_path).strip())
                _register_path(p)
                receipts_by_key[_path_key(p)] = rec_d
                if r_req and not p.exists():
                    passed_file_integrity = False
                    _add_err(
                        "ERR_EXPORT_FORMAT_MISSING",
                        f"Requested export format '{r_fmt}' for graph '{r_graph}' did not produce file: {p}",
                        file=str(p),
                        graph=str(r_graph) if r_graph else None,
                    )
            elif r_req:
                passed_file_integrity = False
                _add_err(
                    "ERR_EXPORT_FORMAT_MISSING",
                    f"Requested export format '{r_fmt}' for graph '{r_graph}' produced no output path.",
                    graph=str(r_graph) if r_graph else None,
                )

    raw_graphs = snap_d.get("graphs")
    graph_entries: List[Dict[str, Any]] = []
    if isinstance(raw_graphs, (list, tuple)):
        graph_entries = [dict(g) for g in raw_graphs if isinstance(g, Mapping)]
    elif isinstance(raw_graphs, Mapping):
        for gk, gv in raw_graphs.items():
            if isinstance(gv, Mapping):
                gd = dict(gv)
                gd.setdefault("graph_name", str(gk))
                graph_entries.append(gd)

    is_compose_layout = bool(snap_d.get("primary_layout") or snap_d.get("layouts"))

    spatial_metrics: Dict[str, Any] = {}
    warnings.extend(audit_series_palette(fig_d))
    if fig_d and not graph_entries and not is_compose_layout:
        # Declared scale, data extent and page size are still useful for raster-only callers.
        w_mm_f = float(fig_d.get("width_mm") or ((fig_d.get("theme") or {}).get("width_mm") if isinstance(fig_d.get("theme"), Mapping) else 0) or 0)
        h_mm_f = float(fig_d.get("height_mm") or ((fig_d.get("theme") or {}).get("height_mm") if isinstance(fig_d.get("theme"), Mapping) else 0) or 0)
        if (w_mm_f <= 0.0 or h_mm_f <= 0.0) and fig_d.get("journal_spec"):
            try:
                js_k = str(fig_d["journal_spec"]).strip().lower()
                js_k = (getattr(ot, "_JOURNAL_SPEC_ALIASES", {}) or {}).get(js_k, js_k)
                js_e = (ot.load_journal_specs() or {}).get(js_k)
                if isinstance(js_e, Mapping):
                    if w_mm_f <= 0.0 and js_e.get("width_mm"):
                        w_mm_f = float(js_e["width_mm"])
                    if h_mm_f <= 0.0 and js_e.get("height_mm"):
                        h_mm_f = float(js_e["height_mm"])
            except Exception:
                pass
        page = (w_mm_f / 25.4, h_mm_f / 25.4)
        pt = _resolve_active_typography_pt(fig_d, None, exp_d)["tick_label_pt"]
        est_panels = fig_d.get("panels") or []
        est_rect = (20.0, 12.0, 62.0, 62.0) if len(est_panels) <= 1 else (12.0, 12.0, 38.0, 42.0)
        for idx, panel in enumerate(est_panels):
            _audit_layer_geometry(
                {},
                est_rect,
                [],
                panel.get("panel_id") or f"Panel {idx+1}",
                panel,
                page,
                pt,
                _add_err,
                _add_warn,
                idx,
                fig_d=fig_d,
                spatial_metrics=spatial_metrics,
            )

    if not ordered_paths and not graph_entries and not is_compose_layout and not blocking_errors and not warnings:
        empty_res: Dict[str, Any] = {
            "schema_version": 1,
            "status": "skipped",
            "passed": True,
            "passed_file_integrity": True,
            "blocking_errors": [],
            "warnings": [],
            "findings": [],
            "aesthetics_hints": [],
            "files": {},
            "graphs": {},
        }
        empty_res["visual_report"] = {**_visual_scorecard(empty_res, []), "verdict": "needs_attention",
                                      "summary": "No rendered evidence available."}
        if offline_mode:
            empty_res["offline_mode"] = True
        return empty_res

    # Determine whether any primary raster exists (for PDF-only QA preview blank check fallback)
    def _classify_raster_role(p: Path, rec: Optional[Dict[str, Any]]) -> str:
        if rec and str(rec.get("format") or "").strip().lower() == "qa_preview_jpg":
            return "qa_preview"
        ext = p.suffix.lower()
        if ext in (".jpg", ".jpeg") and ("_preview" in p.stem.lower() or p.parent.name.lower() == "_qa_previews"):
            return "qa_preview"
        if ext in (".tif", ".tiff", ".png", ".jpg", ".jpeg"):
            return "primary_raster"
        return "deliverable"

    has_primary_raster = any(
        _classify_raster_role(p, receipts_by_key.get(_path_key(p))) == "primary_raster"
        for p in ordered_paths
    )
    is_matrix_fig = _is_full_bleed_matrix_fig(fig_d)
    is_3d_surface_fig = bool(
        isinstance(fig_d, Mapping)
        and (
            str(fig_d.get("mode") or "").strip().lower() == "surface_4d_colormap"
            or any(
                isinstance(pn, Mapping) and str(pn.get("coord") or "").strip().lower() == "3d_surface"
                for pn in (fig_d.get("panels") or [])
            )
        )
    )

    req_dpi_global: Optional[float] = None
    if exp_d.get("dpi") is not None:
        try:
            v_dpi = float(exp_d["dpi"])
            if v_dpi > 0.0:
                req_dpi_global = v_dpi
        except (TypeError, ValueError):
            pass
    req_comp_global = str(exp_d.get("compression") or "").strip().lower()
    exp_crop_global = str(exp_d.get("crop") or "").strip().lower()
    exp_margin_global = exp_d.get("margin_mode")
    req_w_mm_global: Optional[float] = None
    if exp_d.get("target_width_mm") is not None and float(exp_d["target_width_mm"]) > 0.0:
        req_w_mm_global = float(exp_d["target_width_mm"])
    elif exp_d.get("target_width_in") is not None and float(exp_d["target_width_in"]) > 0.0:
        req_w_mm_global = float(exp_d["target_width_in"]) * 25.4

    primary_rasters_for_vqa: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Checks 1, 2 & 3: File integrity, Image metadata & Calibrated pixel QA
    # ------------------------------------------------------------------
    for p in ordered_paths:
        p_str = str(p)
        rec = receipts_by_key.get(_path_key(p))
        ext = p.suffix.lower()
        role = _classify_raster_role(p, rec)
        f_info: Dict[str, Any] = {"role": role, "ext": ext}
        files_meta[p_str] = f_info

        if not p.exists():
            passed_file_integrity = False
            f_info["exists"] = False
            _add_err("ERR_DELIVERABLE_MISSING", f"Deliverable file does not exist: {p}", file=p_str)
            continue

        sz = int(p.stat().st_size)
        f_info["exists"] = True
        f_info["size_bytes"] = sz
        if sz == 0:
            passed_file_integrity = False
            _add_err("ERR_DELIVERABLE_EMPTY", f"Deliverable file is 0 bytes: {p.name}", file=p_str)
            continue

        if ext == ".opju":
            head = p.read_bytes()[:8]
            if not head.startswith(b"CPYUA") or sz < 512:
                passed_file_integrity = False
                _add_err("ERR_DELIVERABLE_CORRUPT", f"Invalid .opju header/size ({head!r}, {sz} B).", file=p_str)
            continue
        if ext == ".opj":
            head = p.read_bytes()[:8]
            if not head.startswith(b"CPY") or sz < 512:
                passed_file_integrity = False
                _add_err("ERR_DELIVERABLE_CORRUPT", f"Invalid .opj header/size ({head!r}, {sz} B).", file=p_str)
            continue
        if ext == ".pdf":
            raw_b = p.read_bytes()
            tail = raw_b[-4096:]
            if (not raw_b.startswith(b"%PDF-")) or sz < 512 or (b"%%EOF" not in tail) or (b"startxref" not in raw_b):
                passed_file_integrity = False
                _add_err(
                    "ERR_DELIVERABLE_CORRUPT",
                    f"PDF deliverable failed header/startxref/%%EOF structural check ({p.name}, {sz} B).",
                    file=p_str,
                )
            continue
        if ext == ".xlsx":
            try:
                import openpyxl

                wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
                try:
                    n_sh = len(wb.sheetnames)
                finally:
                    wb.close()
                f_info["sheet_count"] = n_sh
                if n_sh == 0:
                    passed_file_integrity = False
                    _add_err("ERR_DELIVERABLE_CORRUPT", f"Excel workbook has 0 sheets: {p.name}", file=p_str)
            except Exception as exc:
                passed_file_integrity = False
                _add_err("ERR_DELIVERABLE_CORRUPT", f"Excel workbook unreadable ({p.name}): {exc}", file=p_str)
            continue

        if ext not in (".tif", ".tiff", ".png", ".jpg", ".jpeg"):
            continue

        # Pre-decode header check (protects against OOM on exploded dimensions)
        try:
            with Image.open(p) as im_hdr:
                w_px, h_px = int(im_hdr.size[0]), int(im_hdr.size[1])
                im_mode = str(im_hdr.mode)
                pal_mode = str(im_hdr.palette.mode) if getattr(im_hdr, "palette", None) is not None else None
                dpi_pair = _read_image_dpi_pair(im_hdr)
                comp_info = str(im_hdr.info.get("compression") or "").strip().lower()
                tag_259 = im_hdr.tag_v2.get(259) if hasattr(im_hdr, "tag_v2") else None
                im_hdr.verify()
        except Exception as exc:
            passed_file_integrity = False
            _add_err("ERR_DELIVERABLE_CORRUPT", f"Image verification failed ({p.name}): {exc}", file=p_str)
            continue

        f_info.update(
            {
                "width_px": w_px,
                "height_px": h_px,
                "mode": im_mode,
                "palette_mode": pal_mode,
                "dpi": list(dpi_pair) if dpi_pair else None,
                "compression": comp_info or None,
                "tiff_compression_tag": int(tag_259) if tag_259 is not None else None,
            }
        )

        if max(w_px, h_px) > 12000:
            _add_err(
                "ERR_VISUAL_DIMENSIONS",
                f"Image dimensions exploded ({w_px}x{h_px} px > 12000 px limit): {p.name}",
                file=p_str,
            )
            continue

        # Full pixel stream decode (catches truncated TIFF/PNG/JPEG pixel payloads!)
        try:
            with Image.open(p) as im_dec:
                im_dec.load()
                if im_dec.mode == "RGBA":
                    bg_canvas = Image.new("RGB", im_dec.size, (255, 255, 255))
                    bg_canvas.paste(im_dec, mask=im_dec.split()[3])
                    rgb_im = bg_canvas
                elif im_dec.mode == "RGB":
                    rgb_im = im_dec.copy()
                else:
                    rgb_im = im_dec.convert("RGB")
        except Exception as exc:
            passed_file_integrity = False
            _add_err("ERR_DELIVERABLE_CORRUPT", f"Image pixel decode failed / truncated stream ({p.name}): {exc}", file=p_str)
            continue

        # QA preview handling: check size/dim warnings, skip publication DPI/compression/width
        if role == "qa_preview":
            if sz > 180 * 1024 or max(w_px, h_px) > 960:
                _add_warn(
                    "WARN_PREVIEW_LARGE",
                    f"QA preview exceeds thumbnail budget ({sz // 1024} KB, {w_px}x{h_px} px; target <=180 KB & <=960 px).",
                    file=p_str,
                )
            if not has_primary_raster:
                # PDF-only fallback: verify QA preview is not flat blank
                arr_full = np.asarray(rgb_im, dtype=np.int16)
                chan_range = int((arr_full.max(axis=(0, 1)) - arr_full.min(axis=(0, 1))).max())
                f_info["rgb_channel_range"] = chan_range
                if chan_range <= 2:
                    _add_err(
                        "ERR_VISUAL_BLANK",
                        f"QA preview (PDF-only fallback) is completely flat/blank (max RGB range={chan_range} <= 2).",
                        file=p_str,
                    )
            continue

        # Primary raster metadata checks vs export_spec / receipt
        req_dpi = (
            float(rec["requested_dpi"])
            if (rec and rec.get("requested_dpi") is not None and float(rec["requested_dpi"]) > 0.0)
            else req_dpi_global
        )
        if req_dpi is not None:
            tol_dpi = max(1.0, 0.005 * req_dpi)
            if dpi_pair is None:
                if ext in (".tif", ".tiff"):
                    _add_err("ERR_EXPORT_DPI", f"Publication TIFF missing DPI tag (expected {req_dpi:g} DPI): {p.name}", file=p_str)
                else:
                    _add_warn("WARN_EXPORT_DPI_UNVERIFIED", f"PNG lacks embedded DPI metadata (expected {req_dpi:g} DPI): {p.name}", file=p_str)
            else:
                dx, dy = dpi_pair
                if abs(dx - req_dpi) > tol_dpi or abs(dy - req_dpi) > tol_dpi:
                    _add_err(
                        "ERR_EXPORT_DPI",
                        f"Raster DPI ({dx:.1f}x{dy:.1f}) deviates from requested {req_dpi:g} DPI (tol ±{tol_dpi:.1f}): {p.name}",
                        file=p_str,
                    )

        if ext in (".tif", ".tiff"):
            # Compose LayoutPage exports unconditionally enforce lossless LZW TIFF compression.
            eff_req_comp = "lzw" if is_compose_layout else req_comp_global
            if eff_req_comp:
                comp_ok = True
                if eff_req_comp == "lzw":
                    comp_ok = (tag_259 == 5) or ("lzw" in comp_info)
                elif eff_req_comp == "packbits":
                    comp_ok = (tag_259 == 32773) or ("packbits" in comp_info)
                elif eff_req_comp in ("none", "uncompressed", "raw"):
                    comp_ok = (tag_259 == 1) or (comp_info in ("raw", "none", ""))
                if not comp_ok:
                    _add_err(
                        "ERR_EXPORT_COMPRESSION",
                        f"TIFF compression mismatch (expected {eff_req_comp!r}, got tag259={tag_259}, info={comp_info!r}): {p.name}",
                        file=p_str,
                    )

            # Compose LayoutPage exports strictly enforce 24-bit RGB LZW TIFF (no paletted mode='P').
            # Regular single-graph OriginPro 2024 expGraph exports may emit lossless indexed-RGB palette (`mode=='P'` + RGB palette).
            if is_compose_layout:
                valid_color_mode = im_mode == "RGB"
            else:
                valid_color_mode = (im_mode in ("RGB", "RGBA")) or (im_mode == "P" and pal_mode in ("RGB", "RGBA"))
            if not valid_color_mode:
                exp_lbl = "24-bit RGB" if is_compose_layout else "RGB/RGBA"
                _add_err(
                    "ERR_EXPORT_COLOR_MODE",
                    f"Publication TIFF color mode {im_mode!r} (palette={pal_mode!r}) is not {exp_lbl}: {p.name}",
                    file=p_str,
                )

        # Effective crop & physical width check (`crop == "page"` / `effective_margin == 2` ONLY; OriginLab tr.Margin: 0=Border, 1=Tight, 2=Page, 3=Tight-in-Page)
        eff_margin = rec.get("effective_margin") if rec is not None else None
        if eff_margin is None and rec is not None:
            eff_margin = rec.get("requested_margin")
        if eff_margin is None:
            eff_margin = exp_margin_global
        is_page_crop = (eff_margin == 2) or (eff_margin is None and exp_crop_global == "page")

        req_w_mm: Optional[float] = None
        if rec and rec.get("requested_width_in") is not None and float(rec["requested_width_in"]) > 0.0:
            req_w_mm = float(rec["requested_width_in"]) * 25.4
        elif req_w_mm_global is not None:
            req_w_mm = req_w_mm_global

        if is_page_crop and req_w_mm is not None and req_w_mm > 0.0 and dpi_pair is not None:
            actual_w_mm = 25.4 * float(w_px) / float(dpi_pair[0])
            f_info["actual_width_mm"] = round(actual_w_mm, 3)
            tol_mm = max(0.25, 0.01 * req_w_mm, 2.0 * 25.4 / float(dpi_pair[0]))
            if abs(actual_w_mm - req_w_mm) > tol_mm:
                _add_err(
                    "ERR_EXPORT_PAGE_WIDTH",
                    f"Page-cropped raster width {actual_w_mm:.2f} mm differs from target {req_w_mm:.2f} mm (tol ±{tol_mm:.2f} mm): {p.name}",
                    file=p_str,
                )

        # Dimension sanity check against expected page dimensions (when known) or aspect ratio
        exp_page_w_px: Optional[float] = None
        exp_page_h_px: Optional[float] = None
        if is_page_crop and dpi_pair is not None:
            pw_in_hint = (req_w_mm / 25.4) if req_w_mm else (float(plan_d["page_w_in"]) if isinstance(plan_d, dict) and plan_d.get("page_w_in") else None)
            ph_in_hint = float(plan_d["page_h_in"]) if isinstance(plan_d, dict) and plan_d.get("page_h_in") else None
            if pw_in_hint and pw_in_hint > 0.0:
                exp_page_w_px = pw_in_hint * float(dpi_pair[0])
            if ph_in_hint and ph_in_hint > 0.0:
                exp_page_h_px = ph_in_hint * float(dpi_pair[1])

        if min(w_px, h_px) < 32:
            if exp_page_w_px is not None or exp_page_h_px is not None:
                _add_err("ERR_VISUAL_DIMENSIONS", f"Raster dimensions too small ({w_px}x{h_px} px < 32 px): {p.name}", file=p_str)
            else:
                _add_warn("WARN_VISUAL_ASPECT", f"Raster dimensions unusually small ({w_px}x{h_px} px): {p.name}", file=p_str)
        elif (
            (exp_page_w_px is not None and w_px > 2.0 * exp_page_w_px and (w_px - exp_page_w_px) >= 512)
            or (exp_page_h_px is not None and h_px > 2.0 * exp_page_h_px and (h_px - exp_page_h_px) >= 512)
        ):
            _add_err(
                "ERR_VISUAL_DIMENSIONS",
                f"Raster dimensions ({w_px}x{h_px} px) exceed 2x expected page pixel size ({exp_page_w_px}x{exp_page_h_px}): {p.name}",
                file=p_str,
            )
        elif (max(w_px, h_px) / max(min(w_px, h_px), 1)) > 20.0:
            _add_warn("WARN_VISUAL_ASPECT", f"Extreme raster aspect ratio ({w_px}x{h_px} px > 20:1): {p.name}", file=p_str)

        # Calibrated pixel-level visual QA (zero-copy PIL getextrema avoids ~144 MB full-frame int16 copy on 600 DPI plates)
        extrema = rgb_im.getextrema()
        if isinstance(extrema, tuple) and extrema and isinstance(extrema[0], tuple):
            chan_range = max(int(hi) - int(lo) for lo, hi in extrema)
        elif isinstance(extrema, tuple) and len(extrema) == 2:
            chan_range = int(extrema[1]) - int(extrema[0])
        else:
            arr_full = np.asarray(rgb_im, dtype=np.int16)
            chan_range = int((arr_full.max(axis=(0, 1)) - arr_full.min(axis=(0, 1))).max())
        f_info["rgb_channel_range"] = chan_range
        if chan_range <= 2:
            _add_err(
                "ERR_VISUAL_BLANK",
                f"Rendered raster is flat/blank (max RGB channel range={chan_range} <= 2): {p.name}",
                file=p_str,
            )
            continue

        # Downsample to <= 1024 px long edge for fast calibrated border/whitespace/stray-line stats
        if max(w_px, h_px) > 1024:
            scale_f = 1024.0 / float(max(w_px, h_px))
            an_w = max(16, int(round(w_px * scale_f)))
            an_h = max(16, int(round(h_px * scale_f)))
            resample_bilinear = getattr(getattr(Image, "Resampling", Image), "BILINEAR")
            an_im = rgb_im.resize((an_w, an_h), resample=resample_bilinear)
            arr_u8 = np.asarray(an_im, dtype=np.uint8)
        else:
            arr_u8 = np.asarray(rgb_im, dtype=np.uint8)

        arr_i16 = arr_u8.astype(np.int16)
        ah, aw = int(arr_u8.shape[0]), int(arr_u8.shape[1])

        border_px = np.concatenate(
            [arr_i16[0, :, :], arr_i16[-1, :, :], arr_i16[:, 0, :], arr_i16[:, -1, :]],
            axis=0,
        )
        bg_rgb = np.median(border_px, axis=0)
        border_agree = float((np.abs(border_px - bg_rgb).max(axis=1) <= 15).mean())
        diff_max = np.abs(arr_i16 - bg_rgb).max(axis=2)
        fg_mask = diff_max > 20
        bg_ratio = float((diff_max <= 15).mean())
        fg_ratio = float(fg_mask.mean())
        f_info["border_bg_agreement"] = round(border_agree, 4)
        f_info["foreground_ratio"] = round(fg_ratio, 6)

        if border_agree >= 0.70 and bg_ratio >= 0.999 and fg_ratio < 0.0003:
            _add_warn(
                "WARN_VISUAL_NEAR_BLANK",
                f"Rendered raster has ultra-sparse ink (fg={fg_ratio * 100:.4f}% < 0.03%, bg={bg_ratio * 100:.2f}%): {p.name}",
                file=p_str,
            )

        if border_agree >= 0.70 and fg_mask.any():
            ys_fg_all, xs_fg_all = np.where(fg_mask)
            y0_all, y1_all = int(ys_fg_all.min()), int(ys_fg_all.max())
            x0_all, x1_all = int(xs_fg_all.min()), int(xs_fg_all.max())
            bbox_area_all = ((x1_all - x0_all + 1) * (y1_all - y0_all + 1)) / float(aw * ah)
            f_info["ink_bbox_area_ratio"] = round(bbox_area_all, 4)
            if "foreground_pct" not in spatial_metrics:
                spatial_metrics["foreground_pct"] = round(fg_ratio * 100.0, 2)
            if "margins_pct" not in spatial_metrics:
                spatial_metrics["margins_pct"] = {
                    "left": round((x0_all / float(aw)) * 100.0, 1),
                    "right": round(((aw - 1 - x1_all) / float(aw)) * 100.0, 1),
                    "top": round((y0_all / float(ah)) * 100.0, 1),
                    "bottom": round(((ah - 1 - y1_all) / float(ah)) * 100.0, 1),
                }

        raster_frame_info: Dict[str, Any] = {}
        if border_agree >= 0.70 and fg_mask.any() and (not is_matrix_fig) and (not is_3d_surface_fig) and (not is_compose_layout):
            raster_frame_info = _inspect_raster_frame_and_bands(arr_u8, bg_rgb)
            if "interior_ink_ratio" in raster_frame_info and "interior_ink_pct" not in spatial_metrics:
                spatial_metrics["interior_ink_pct"] = round(float(raster_frame_info["interior_ink_ratio"]) * 100.0, 2)
            if "frame_box_pct" in raster_frame_info and "plot_area_pct" not in spatial_metrics:
                fbx = raster_frame_info["frame_box_pct"]
                spatial_metrics["plot_area_pct"] = round((float(fbx[2]) * float(fbx[3])) / 100.0, 1)
            if "empty_corners" in raster_frame_info and not spatial_metrics.get("empty_corners"):
                spatial_metrics["empty_corners"] = list(raster_frame_info["empty_corners"])
        if "plot_area_pct" not in spatial_metrics and f_info.get("ink_bbox_area_ratio") is not None:
            spatial_metrics["plot_area_pct"] = round(float(f_info["ink_bbox_area_ratio"]) * 100.0, 1)

        if is_page_crop and border_agree >= 0.70 and fg_mask.any():
            ys_fg, xs_fg = np.where(fg_mask)
            y0, y1 = int(ys_fg.min()), int(ys_fg.max())
            x0, x1 = int(xs_fg.min()), int(xs_fg.max())
            m_l = x0 / float(aw)
            m_r = (aw - 1 - x1) / float(aw)
            m_t = y0 / float(ah)
            m_b = (ah - 1 - y1) / float(ah)
            bbox_area = ((x1 - x0 + 1) * (y1 - y0 + 1)) / float(aw * ah)
            f_info["ink_bbox_area_ratio"] = round(bbox_area, 4)
            if bbox_area < 0.25 and (
                (m_l > 0.45 and m_r < 0.08)
                or (m_r > 0.45 and m_l < 0.08)
                or (m_t > 0.45 and m_b < 0.08)
                or (m_b > 0.45 and m_t < 0.08)
            ):
                _add_warn(
                    "WARN_VISUAL_WHITESPACE",
                    f"Severe asymmetric whitespace on page-cropped raster (bbox={bbox_area * 100:.1f}%, margins L={m_l:.2f}/R={m_r:.2f}/T={m_t:.2f}/B={m_b:.2f}): {p.name}",
                    file=p_str,
                )

            if not is_matrix_fig and ah >= 16 and aw >= 16:
                clipped_edges: List[str] = []
                if float(fg_mask[:2, :].any(axis=0).mean()) >= 0.15 and float(fg_mask[6:min(ah, 10), :].any(axis=0).mean()) >= 0.05:
                    clipped_edges.append("top")
                if float(fg_mask[-2:, :].any(axis=0).mean()) >= 0.15 and float(fg_mask[max(0, ah - 10):ah - 6, :].any(axis=0).mean()) >= 0.05:
                    clipped_edges.append("bottom")
                if float(fg_mask[:, :2].any(axis=1).mean()) >= 0.15 and float(fg_mask[:, 6:min(aw, 10)].any(axis=1).mean()) >= 0.05:
                    clipped_edges.append("left")
                if float(fg_mask[:, -2:].any(axis=1).mean()) >= 0.15 and float(fg_mask[:, max(0, aw - 10):aw - 6].any(axis=1).mean()) >= 0.05:
                    clipped_edges.append("right")
                if clipped_edges:
                    _add_warn(
                        "WARN_VISUAL_EDGE_CLIP",
                        f"Foreground ink touches page-crop canvas boundary ({', '.join(clipped_edges)}): {p.name}",
                        file=p_str,
                    )

        if border_agree >= 0.70 and fg_mask.any():
            stray_hit = _detect_isolated_stray_border_line(arr_u8, fg_mask, bg_rgb)
            if stray_hit:
                _add_warn(
                    "WARN_VISUAL_STRAY_LINE",
                    f"Detected stray dark border artifact ({stray_hit}): {p.name}",
                    file=p_str,
                )

        if max(w_px, h_px) > 1600:
            sc_leg = 1600.0 / float(max(w_px, h_px))
            resample_bl = getattr(getattr(Image, "Resampling", Image), "BILINEAR")
            leg_arr_u8 = np.asarray(
                rgb_im.resize((max(32, int(round(w_px * sc_leg))), max(32, int(round(h_px * sc_leg)))), resample=resample_bl),
                dtype=np.uint8,
            )
        else:
            leg_arr_u8 = np.asarray(rgb_im, dtype=np.uint8)
        primary_rasters_for_vqa.append(
            {
                "path_str": p_str,
                "name": p.name,
                "graph_name": str(rec.get("graph_name")) if (rec and rec.get("graph_name")) else None,
                "arr_u8": leg_arr_u8,
                "bg_rgb": bg_rgb,
                "border_agree": border_agree,
                "ink_bbox_area_ratio": f_info.get("ink_bbox_area_ratio"),
                "is_page_crop": is_page_crop,
                "dpi_pair": dpi_pair,
                "rec": rec,
                "orig_size_px": (w_px, h_px),
                "interior_ink_ratio": raster_frame_info.get("interior_ink_ratio"),
            }
        )

    # ------------------------------------------------------------------
    # Check 4: OPJU Snapshot Fidelity (broken plots, axis targets & layout drift)
    # ------------------------------------------------------------------
    for g in graph_entries:
        gname = str(g.get("graph_name") or g.get("name") or "Graph")
        all_layers = [ly for ly in (g.get("layers") or []) if isinstance(ly, Mapping)]
        data_layers_by_num: Dict[int, Dict[str, Any]] = {}
        broken_plots = 0
        total_plots = 0

        for idx, ly in enumerate(all_layers, start=1):
            if bool(ly.get("is_typography_overlay", False)):
                continue
            l_num = int(ly.get("layer_num", ly.get("index", idx)))
            ly_d = dict(ly)
            data_layers_by_num[l_num] = ly_d
            for p_idx, pl in enumerate(ly_d.get("plots") or [], start=1):
                if not isinstance(pl, Mapping):
                    continue
                if bool(pl.get("is_error_bar", False)):
                    continue
                total_plots += 1
                b_stat = str(pl.get("binding_status") or "").strip().lower()
                is_broken = (b_stat == "broken") or ((not b_stat) and bool(pl.get("broken", False)))
                if is_broken:
                    broken_plots += 1
                    _add_err(
                        "ERR_RENDER_BROKEN_PLOT",
                        f"Plot #{pl.get('plot_num', p_idx)} on {gname}.L{l_num} has broken data binding (data_kind={pl.get('data_kind')!r}, range={pl.get('range_string')!r}).",
                        graph=gname,
                        layer_num=l_num,
                    )

        # Resolve axis targets (explicit from snapshot, or single-panel fallback from fig_spec)
        axis_targets: List[Dict[str, Any]] = [
            dict(t) for t in (g.get("axis_targets") or []) if isinstance(t, Mapping)
        ]
        if not axis_targets and isinstance(fig_d, dict) and g.get("role", "primary") == "primary":
            f_panels = [p for p in (fig_d.get("panels") or []) if isinstance(p, dict)]
            if len(f_panels) == 1 and 1 in data_layers_by_num:
                fp0 = f_panels[0]
                for ax_k, ax_nm in (("x_axis", "x"), ("y1_axis", "y")):
                    ax_spec = fp0.get(ax_k)
                    if isinstance(ax_spec, dict):
                        axis_targets.append(
                            {
                                "layer_num": 1,
                                "axis": ax_nm,
                                "invert": bool(ax_spec.get("invert", False)),
                                "scale": _norm_axis_scale_tok(ax_spec.get("scale")),
                                "limits": ax_spec.get("limits"),
                            }
                        )

        for tgt in axis_targets:
            t_lnum = int(tgt.get("layer_num", 1))
            t_ax = str(tgt.get("axis") or "").strip().lower()
            ly_d = data_layers_by_num.get(t_lnum)
            if ly_d is None:
                _add_err(
                    "ERR_RENDER_LAYER_MISSING",
                    f"Declared target layer {t_lnum} missing in rendered graph '{gname}'.",
                    graph=gname,
                    layer_num=t_lnum,
                    axis=t_ax or None,
                )
                continue

            # Read nullable `axes` block when present (NEVER fake 'linear' on missing readback!)
            axes_blk = ly_d.get("axes")
            if isinstance(axes_blk, Mapping) and t_ax in axes_blk and isinstance(axes_blk[t_ax], Mapping):
                ax_actual = dict(axes_blk[t_ax])
                act_from = ax_actual.get("from")
                act_to = ax_actual.get("to")
                act_scale = ax_actual.get("scale")
                act_invert = ax_actual.get("invert")
            elif isinstance(axes_blk, Mapping):
                act_from = act_to = act_scale = act_invert = None
            else:
                # Backward-compatible legacy snapshot fallback (`xlim`/`ylim`/`x_scale`/`y_scale`/`x_invert`/`y_invert`)
                if t_ax == "x":
                    xl = _norm_limits_pair(ly_d.get("xlim"))
                    act_from, act_to = (xl[0], xl[1]) if xl else (None, None)
                    act_scale = ly_d.get("x_scale")
                    act_invert = ly_d.get("x_invert")
                elif t_ax == "y":
                    yl = _norm_limits_pair(ly_d.get("ylim"))
                    act_from, act_to = (yl[0], yl[1]) if yl else (None, None)
                    act_scale = ly_d.get("y_scale")
                    act_invert = ly_d.get("y_invert")
                else:
                    act_from = act_to = act_scale = act_invert = None

            if tgt.get("invert") is not None:
                if act_invert is None:
                    _add_warn(
                        "WARN_RENDER_UNVERIFIED",
                        f"Axis invert readback unavailable for {gname}.L{t_lnum}.{t_ax}.",
                        graph=gname,
                        layer_num=t_lnum,
                        axis=t_ax,
                    )
                elif bool(act_invert) != bool(tgt["invert"]):
                    _add_err(
                        "ERR_RENDER_AXIS_DIRECTION",
                        f"Rendered axis direction mismatch on {gname}.L{t_lnum}.{t_ax}: expected invert={bool(tgt['invert'])}, got {bool(act_invert)}.",
                        graph=gname,
                        layer_num=t_lnum,
                        axis=t_ax,
                    )

            if tgt.get("scale") is not None:
                exp_sc = _norm_axis_scale_tok(tgt["scale"])
                if act_scale is None:
                    _add_warn(
                        "WARN_RENDER_UNVERIFIED",
                        f"Axis scale readback unavailable for {gname}.L{t_lnum}.{t_ax}.",
                        graph=gname,
                        layer_num=t_lnum,
                        axis=t_ax,
                    )
                elif _norm_axis_scale_tok(act_scale) != exp_sc:
                    _add_err(
                        "ERR_RENDER_AXIS_SCALE",
                        f"Rendered axis scale mismatch on {gname}.L{t_lnum}.{t_ax}: expected {exp_sc!r}, got {act_scale!r}.",
                        graph=gname,
                        layer_num=t_lnum,
                        axis=t_ax,
                    )

            tgt_lims = _norm_limits_pair(tgt.get("limits"))
            if tgt_lims is not None and not bool(tgt.get("auto_padded", False)):
                if act_from is None or act_to is None:
                    _add_warn(
                        "WARN_RENDER_UNVERIFIED",
                        f"Axis limits readback unavailable for {gname}.L{t_lnum}.{t_ax}.",
                        graph=gname,
                        layer_num=t_lnum,
                        axis=t_ax,
                    )
                else:
                    a_lo, a_hi = min(float(act_from), float(act_to)), max(float(act_from), float(act_to))
                    t_lo, t_hi = min(tgt_lims[0], tgt_lims[1]), max(tgt_lims[0], tgt_lims[1])
                    eff_sc = _norm_axis_scale_tok(tgt.get("scale") or act_scale)
                    lim_ok = ls.axis_limits_match((a_lo, a_hi), (t_lo, t_hi), scale=eff_sc)
                    if not lim_ok:
                        _add_err(
                            "ERR_RENDER_AXIS_LIMITS",
                            f"Rendered axis limits mismatch on {gname}.L{t_lnum}.{t_ax}: expected [{t_lo}, {t_hi}], got [{a_lo}, {a_hi}].",
                            graph=gname,
                            layer_num=t_lnum,
                            axis=t_ax,
                        )

        # Rendered Layout Fidelity (`panel_layers` geometry targets + sibling shared-track alignment)
        panel_layers = g.get("panel_layers") if isinstance(g.get("panel_layers"), Mapping) else {}
        pw_in = float(g.get("page_width_in") or (plan_d.get("page_w_in") if isinstance(plan_d, dict) else 0.0) or 0.0)
        ph_in = float(g.get("page_height_in") or (plan_d.get("page_h_in") if isinstance(plan_d, dict) else 0.0) or 0.0)
        tol_x = max(0.002, 0.0005 * pw_in) if pw_in > 0.0 else 0.002
        tol_y = max(0.002, 0.0005 * ph_in) if ph_in > 0.0 else 0.002

        rendered_rects_by_pid: Dict[str, tuple[float, float, float, float]] = {}
        plan_by_pid: Dict[str, Dict[str, Any]] = {}
        if isinstance(plan_d, dict):
            for pl_item in plan_d.get("placements") or []:
                pl_pd = _obj_to_plain_dict(pl_item)
                if pl_pd and pl_pd.get("panel_id"):
                    plan_by_pid[str(pl_pd["panel_id"])] = pl_pd

        for pid, pm in panel_layers.items():
            if not isinstance(pm, Mapping):
                continue
            p_lnum = pm.get("primary")
            if p_lnum is None:
                continue
            ly_p = data_layers_by_num.get(int(p_lnum))
            if ly_p is None:
                _add_err(
                    "ERR_RENDER_LAYER_MISSING",
                    f"Panel '{pid}' primary layer {p_lnum} missing in rendered graph '{gname}'.",
                    graph=gname,
                    layer_num=int(p_lnum),
                    panel_id=str(pid),
                )
                continue
            if ly_p.get("rect_verified") is False:
                _add_warn(
                    "WARN_RENDER_UNVERIFIED",
                    f"Layer rect_in readback unverified for panel '{pid}' ({gname}.L{p_lnum}).",
                    graph=gname,
                    layer_num=int(p_lnum),
                    panel_id=str(pid),
                )
                continue
            r_act = ly_p.get("rect_in")
            if not isinstance(r_act, (list, tuple)) or len(r_act) != 4:
                continue
            ra = (float(r_act[0]), float(r_act[1]), float(r_act[2]), float(r_act[3]))
            rendered_rects_by_pid[str(pid)] = ra

            r_tgt = pm.get("geometry_target_in")
            if r_tgt is None and str(pid) in plan_by_pid:
                r_tgt = plan_by_pid[str(pid)].get("rect_in")
            if isinstance(r_tgt, (list, tuple)) and len(r_tgt) == 4:
                rt = (float(r_tgt[0]), float(r_tgt[1]), float(r_tgt[2]), float(r_tgt[3]))
                if (
                    abs(ra[0] - rt[0]) > tol_x
                    or abs(ra[2] - rt[2]) > tol_x
                    or abs(ra[1] - rt[1]) > tol_y
                    or abs(ra[3] - rt[3]) > tol_y
                ):
                    _add_err(
                        "ERR_RENDER_LAYOUT_DRIFT",
                        f"Rendered rect_in {ra} for panel '{pid}' drifted from target {rt} (tol x={tol_x:.4f}, y={tol_y:.4f} in).",
                        graph=gname,
                        layer_num=int(p_lnum),
                        panel_id=str(pid),
                    )

            # Verify dual-Y twin layer shares identical rect_in (`<= 1e-4 in`)
            y2_lnum = pm.get("y2")
            if y2_lnum is not None:
                ly_y2 = data_layers_by_num.get(int(y2_lnum))
                if ly_y2 is None:
                    _add_err(
                        "ERR_RENDER_LAYER_MISSING",
                        f"Panel '{pid}' dual-Y twin layer {y2_lnum} missing in rendered graph '{gname}'.",
                        graph=gname,
                        layer_num=int(y2_lnum),
                        panel_id=str(pid),
                    )
                elif isinstance(ly_y2.get("rect_in"), (list, tuple)) and len(ly_y2["rect_in"]) == 4:
                    ry2 = tuple(float(v) for v in ly_y2["rect_in"])
                    twin_drift = max(abs(a - b) for a, b in zip(ra, ry2))
                    if twin_drift > 1e-4:
                        _add_err(
                            "ERR_RENDER_LAYOUT_DRIFT",
                            f"Dual-Y twin layer {y2_lnum} drifted by {twin_drift:.5f} in (> 1e-4 in) from primary layer {p_lnum} on panel '{pid}'.",
                            graph=gname,
                            layer_num=int(y2_lnum),
                            panel_id=str(pid),
                        )

        # Sibling shared-track alignment check (`<= 1e-4 in` across panels sharing col/row edges)
        if len(rendered_rects_by_pid) >= 2 and plan_by_pid:
            by_col_l: Dict[int, List[tuple[str, float]]] = {}
            by_col_r: Dict[int, List[tuple[str, float]]] = {}
            by_row_t: Dict[int, List[tuple[str, float]]] = {}
            by_row_b: Dict[int, List[tuple[str, float]]] = {}
            for pid, ra in rendered_rects_by_pid.items():
                pl_pd = plan_by_pid.get(pid)
                if not pl_pd or pl_pd.get("row") is None or pl_pd.get("col") is None:
                    continue
                r, c = int(pl_pd["row"]), int(pl_pd["col"])
                rs = max(1, int(pl_pd.get("row_span", 1) or 1))
                cs = max(1, int(pl_pd.get("col_span", 1) or 1))
                by_col_l.setdefault(c, []).append((pid, ra[0]))
                by_col_r.setdefault(c + cs, []).append((pid, ra[0] + ra[2]))
                by_row_t.setdefault(r, []).append((pid, ra[1]))
                by_row_b.setdefault(r + rs, []).append((pid, ra[1] + ra[3]))
            for edge_lbl, emap in (("col_left", by_col_l), ("col_right", by_col_r), ("row_top", by_row_t), ("row_bottom", by_row_b)):
                for ek, items in emap.items():
                    if len(items) < 2:
                        continue
                    vals = [v for _, v in items]
                    drift = max(vals) - min(vals)
                    if drift > 1e-4:
                        _add_err(
                            "ERR_RENDER_LAYOUT_DRIFT",
                            f"Rendered sibling {edge_lbl}[{ek}] alignment drifted by {drift:.5f} in (> 1e-4 in) across {','.join(k for k, _ in items)}.",
                            graph=gname,
                        )

        # Post-render visual geometry & pixel collision gates (text overflow, text overlap, plot area shrinkage, legend collision)
        layer_rects_pct_by_num: Dict[int, tuple[float, float, float, float]] = {}
        for l_num_k, ly_v in data_layers_by_num.items():
            rp_raw = ly_v.get("rect_page_pct")
            if isinstance(rp_raw, (list, tuple)) and len(rp_raw) == 4:
                layer_rects_pct_by_num[l_num_k] = (
                    float(rp_raw[0]),
                    float(rp_raw[1]),
                    float(rp_raw[2]),
                    float(rp_raw[3]),
                )
            elif (
                isinstance(ly_v.get("rect_in"), (list, tuple))
                and len(ly_v["rect_in"]) == 4
                and pw_in > 0.0
                and ph_in > 0.0
            ):
                ri_v = ly_v["rect_in"]
                layer_rects_pct_by_num[l_num_k] = (
                    (float(ri_v[0]) / pw_in) * 100.0,
                    (float(ri_v[1]) / ph_in) * 100.0,
                    (float(ri_v[2]) / pw_in) * 100.0,
                    (float(ri_v[3]) / ph_in) * 100.0,
                )

        matched_rasters = [
            rm
            for rm in primary_rasters_for_vqa
            if rm["graph_name"] is None
            or rm["graph_name"].lower() == gname.lower()
            or len(graph_entries) == 1
        ]

        # (a) `ERR_VISUAL_PLOT_AREA_TOO_SMALL`
        if (not is_compose_layout) and (not is_3d_surface_fig) and len(data_layers_by_num) >= 1:
            if layer_rects_pct_by_num:
                union_plot_ratio = _compute_pct_rects_union_ratio(list(layer_rects_pct_by_num.values()))
                spatial_metrics["plot_area_pct"] = round(union_plot_ratio * 100.0, 1)
                if "margins_pct" not in spatial_metrics:
                    rects_l = list(layer_rects_pct_by_num.values())
                    min_l = min(r[0] for r in rects_l)
                    min_t = min(r[1] for r in rects_l)
                    max_r = max(r[0] + r[2] for r in rects_l)
                    max_b = max(r[1] + r[3] for r in rects_l)
                    spatial_metrics["margins_pct"] = {
                        "left": round(max(0.0, min_l), 1),
                        "right": round(max(0.0, 100.0 - max_r), 1),
                        "top": round(max(0.0, min_t), 1),
                        "bottom": round(max(0.0, 100.0 - max_b), 1),
                    }
                if union_plot_ratio < 0.14:
                    _add_err(
                        "ERR_VISUAL_PLOT_AREA_TOO_SMALL",
                        f"Data-layer union plot area on '{gname}' is {union_plot_ratio * 100:.1f}% of page (< 14.0% minimum).",
                        graph=gname,
                    )
            if total_plots >= 1:
                for rm in matched_rasters:
                    ink_ar = rm.get("ink_bbox_area_ratio")
                    if rm["border_agree"] >= 0.70 and ink_ar is not None and float(ink_ar) < 0.08:
                        _add_err(
                            "ERR_VISUAL_PLOT_AREA_TOO_SMALL",
                            f"Rendered foreground ink bbox on '{rm['name']}' covers only {float(ink_ar) * 100:.2f}% of canvas (< 8.0% minimum).",
                            graph=gname,
                            file=rm["path_str"],
                        )
                        break

        # Collect visible `visual_objects` across data layers of `gname`
        graph_text_vos: List[Dict[str, Any]] = []
        graph_legend_vos: List[Dict[str, Any]] = []
        graph_colorscale_vos: List[Dict[str, Any]] = []
        if not is_3d_surface_fig:
            for l_num_k, ly_v in data_layers_by_num.items():
                for raw_vo in ly_v.get("visual_objects") or []:
                    if not isinstance(raw_vo, Mapping):
                        continue
                    bb_raw = raw_vo.get("bbox_page_pct")
                    if not isinstance(bb_raw, (list, tuple)) or len(bb_raw) != 4:
                        continue
                    bx0, by0, bx1, by1 = float(bb_raw[0]), float(bb_raw[1]), float(bb_raw[2]), float(bb_raw[3])
                    if not all(math.isfinite(v) for v in (bx0, by0, bx1, by1)) or bx1 <= bx0 or by1 <= by0:
                        continue
                    vo_kind = str(raw_vo.get("kind") or "text").strip().lower()
                    vo_name = str(raw_vo.get("name") or vo_kind)
                    vo_plain_text = str(raw_vo.get("plain_text") or raw_vo.get("text") or "").strip()
                    is_vector_kind = vo_kind in ("arrow", "line", "vector", "shape", "graphic") or bool(raw_vo.get("is_vector_line", False))
                    if is_vector_kind:
                        continue
                    if vo_name.lower().startswith("circ") and not vo_plain_text and vo_kind not in ("text", "peak_label", "callout"):
                        continue
                    if vo_name.lower().startswith("peakarr"):
                        # Keep excluding pure non-text arrow lines; audit visible peak text labels!
                        has_text_field = ("plain_text" in raw_vo) or ("text" in raw_vo)
                        if has_text_field and not vo_plain_text and vo_kind not in ("text", "peak_label", "callout"):
                            continue
                    vo_rec = {
                        "name": vo_name,
                        "kind": vo_kind,
                        "layer_num": int(raw_vo.get("layer_num", l_num_k)),
                        "bbox": (bx0, by0, bx1, by1),
                        "box_frame": bool(raw_vo.get("box_frame", False)),
                        "horizontal": bool(raw_vo.get("horizontal", False)),
                        "is_interior": raw_vo.get("is_interior"),
                        "plain_text": vo_plain_text,
                    }
                    if vo_kind == "colorscale" or vo_name.upper() in ("SPECTRUM1", "COLORSCALE"):
                        graph_colorscale_vos.append(vo_rec)
                    else:
                        graph_text_vos.append(vo_rec)
                    if vo_kind == "legend":
                        graph_legend_vos.append(vo_rec)

        spatial_metrics["text_object_count"] = int(spatial_metrics.get("text_object_count") or 0) + len(graph_text_vos)
        spatial_metrics["colorbar_count"] = int(spatial_metrics.get("colorbar_count") or 0) + len(graph_colorscale_vos)

        # Colorbar (`SPECTRUM1` / `colorscale`) edge-clip & plot-frame intrusion check
        for cvo in graph_colorscale_vos:
            bx0, by0, bx1, by1 = cvo["bbox"]
            c_ln = cvo["layer_num"]
            if bx1 > 100.5 or bx0 < -0.5 or by0 < -0.5 or by1 > 100.5:
                _add_err(
                    "ERR_VISUAL_COLORBAR_CLIP",
                    f"Colorbar '{cvo['name']}' on {gname}.L{c_ln} clips outside page canvas (bbox={[round(v, 1) for v in cvo['bbox']]}).",
                    graph=gname,
                    layer_num=c_ln,
                    object_name=cvo["name"],
                )
            elif bx1 > 98.5 or bx0 < 0.5 or by0 < 0.5 or by1 > 98.5:
                _add_warn(
                    "WARN_VISUAL_COLORBAR_CLIP",
                    f"Colorbar '{cvo['name']}' on {gname}.L{c_ln} sits flush against page edge leaving no room for tick labels/title (bbox={[round(v, 1) for v in cvo['bbox']]}).",
                    graph=gname,
                    layer_num=c_ln,
                    object_name=cvo["name"],
                )
            l_rect_c = layer_rects_pct_by_num.get(c_ln)
            if l_rect_c is not None:
                fl_c, ft_c, fw_c, fh_c = l_rect_c
                ix_cb = max(0.0, min(bx1, fl_c + fw_c) - max(bx0, fl_c))
                iy_cb = max(0.0, min(by1, ft_c + fh_c) - max(by0, ft_c))
                cb_area = max(1e-6, (bx1 - bx0) * (by1 - by0))
                if (ix_cb * iy_cb) / cb_area > 0.10:
                    _add_warn(
                        "WARN_VISUAL_COLORBAR_CLIP",
                        f"Colorbar '{cvo['name']}' on {gname}.L{c_ln} overlaps plot data frame ({(ix_cb * iy_cb / cb_area) * 100:.0f}% overlap).",
                        graph=gname,
                        layer_num=c_ln,
                        object_name=cvo["name"],
                    )

        # (b) `ERR_VISUAL_TEXT_OVERFLOW`
        for tvo in graph_text_vos:
            bx0, by0, bx1, by1 = tvo["bbox"]
            t_ln = tvo["layer_num"]
            if tvo["kind"] == "legend":
                l_rect = layer_rects_pct_by_num.get(t_ln)
                if l_rect is not None:
                    fl_p, ft_p, fw_p, fh_p = l_rect
                    fr_r_p = fl_p + fw_p
                    fr_b_p = ft_p + fh_p
                    raw_int = tvo["is_interior"]
                    is_int_leg = (
                        bool(raw_int)
                        if isinstance(raw_int, bool)
                        else (
                            (ft_p <= 0.5 * (by0 + by1) <= fr_b_p)
                            and (min(bx1, fr_r_p) - max(bx0, fl_p) > 2.0)
                        )
                    )
                    if is_int_leg and (bx1 > fr_r_p + 1.2 or bx0 < fl_p - 1.2):
                        _add_err(
                            "ERR_VISUAL_TEXT_OVERFLOW",
                            f"Interior Legend on {gname}.L{t_ln} overflows plot frame horizontally (bbox=[{bx0:.1f}%, {bx1:.1f}%] vs frame=[{fl_p:.1f}%, {fr_r_p:.1f}%]).",
                            graph=gname,
                            layer_num=t_ln,
                            object_name=tvo["name"],
                        )
                        continue
            if bx0 < -2.5 or by0 < -2.5 or bx1 > 102.5 or by1 > 102.5:
                _add_err(
                    "ERR_VISUAL_TEXT_OVERFLOW",
                    f"Visible text object '{tvo['name']}' ({tvo['kind']}) on {gname}.L{t_ln} overflows page canvas (bbox={[round(v, 2) for v in tvo['bbox']]} outside [-2.5%, 102.5%]).",
                    graph=gname,
                    layer_num=t_ln,
                    object_name=tvo["name"],
                )

        # (c) `ERR_VISUAL_TEXT_OVERLAP` (18% inner core shrink -> 9% inset on each side; threshold > 0.20)
        shrunk_cores: List[tuple[Dict[str, Any], float, float, float, float, float]] = []
        for tvo in graph_text_vos:
            bx0, by0, bx1, by1 = tvo["bbox"]
            bw_t = bx1 - bx0
            bh_t = by1 - by0
            cx0_t = bx0 + 0.09 * bw_t
            cx1_t = bx1 - 0.09 * bw_t
            cy0_t = by0 + 0.09 * bh_t
            cy1_t = by1 - 0.09 * bh_t
            c_area = max(0.0, cx1_t - cx0_t) * max(0.0, cy1_t - cy0_t)
            if c_area > 1e-6:
                shrunk_cores.append((tvo, cx0_t, cy0_t, cx1_t, cy1_t, c_area))

        for idx_a in range(len(shrunk_cores)):
            vo_a, ax0_c, ay0_c, ax1_c, ay1_c, area_a = shrunk_cores[idx_a]
            for idx_b in range(idx_a + 1, len(shrunk_cores)):
                vo_b, bx0_c, by0_c, bx1_c, by1_c, area_b = shrunk_cores[idx_b]
                ix_c = max(0.0, min(ax1_c, bx1_c) - max(ax0_c, bx0_c))
                iy_c = max(0.0, min(ay1_c, by1_c) - max(ay0_c, by0_c))
                if ix_c <= 0.0 or iy_c <= 0.0:
                    continue
                ov_ratio = (ix_c * iy_c) / max(min(area_a, area_b), 1e-6)
                if ov_ratio > 0.20:
                    _add_err(
                        "ERR_VISUAL_TEXT_OVERLAP",
                        f"Visible text objects '{vo_a['name']}' (L{vo_a['layer_num']}) and '{vo_b['name']}' (L{vo_b['layer_num']}) overlap on '{gname}' (core_overlap={ov_ratio:.2f} > 0.20).",
                        graph=gname,
                        object_a=vo_a["name"],
                        object_b=vo_b["name"],
                    )

        # Page-space geometry remains available even when an opaque legend hides all ink.
        hits = set()
        panels = (fig_d or {}).get("panels") or []
        theme = (fig_d or {}).get("theme") or {}
        tick_pt = (theme.get("origin_native") or {}).get("tick_label_pt") or theme.get("tick_label_size") or 10
        matched_int_ink = next(
            (rm.get("interior_ink_ratio") for rm in matched_rasters if rm.get("interior_ink_ratio") is not None),
            None,
        )
        for num, rect in layer_rects_pct_by_num.items():
            ly = data_layers_by_num[num]
            pid = ly.get("panel_id") or next((k for k, v in panel_layers.items() if v.get("primary") == num), None)
            panel = next((p for p in panels if p.get("panel_id") == pid), {}) if pid else {}
            if not panel and len(panels) == 1 and num == 1:
                panel = panels[0]
            objects = [o for o in graph_text_vos if o["layer_num"] == num or
                       layer_rects_pct_by_num.get(o["layer_num"]) == rect]
            panel_index = next((i for i, p in enumerate(panels) if p is panel), None)
            hits.update(
                _audit_layer_geometry(
                    ly,
                    rect,
                    objects,
                    f"{gname}.L{num}",
                    panel,
                    (pw_in, ph_in),
                    tick_pt,
                    _add_err,
                    _add_warn,
                    panel_index,
                    fig_d=fig_d,
                    spatial_metrics=spatial_metrics,
                    interior_ink_ratio=matched_int_ink,
                )
            )

        # Pixel-band axis-title vs tick-label inspection when raster and XB/YL bboxes coexist
        if matched_rasters and graph_text_vos and not is_matrix_fig and not is_3d_surface_fig:
            ax_title_boxes = {
                str(o["name"]).upper(): o["bbox"]
                for o in graph_text_vos
                if o.get("kind") == "axis_title" and str(o["name"]).upper() in ("XB", "YL")
            }
            if ax_title_boxes:
                already_reported_ax = {
                    str(f.get("axis") or "")
                    for f in [*blocking_errors, *warnings]
                    if f.get("code") in ("ERR_VISUAL_AXIS_TITLE_COLLISION", "WARN_VISUAL_AXIS_TITLE_COLLISION")
                }
                for rm in matched_rasters:
                    if rm["border_agree"] < 0.70 or not rm["is_page_crop"]:
                        continue
                    band_res = _inspect_raster_frame_and_bands(
                        rm["arr_u8"], rm["bg_rgb"], axis_title_boxes_pct=ax_title_boxes
                    )
                    for hit_ax in band_res.get("axis_title_pixel_collisions") or []:
                        if hit_ax["axis"] in already_reported_ax:
                            continue
                        already_reported_ax.add(hit_ax["axis"])
                        _add_warn(
                            "WARN_VISUAL_AXIS_TITLE_COLLISION",
                            f"Raster ink bridges continuously between tick labels and axis title '{hit_ax['object_name']}' on '{gname}' ({rm['name']}, bridge_ink={hit_ax['bridge_ink']}).",
                            graph=gname,
                            axis=hit_ax["axis"],
                            object_name=hit_ax["object_name"],
                            file=rm["path_str"],
                        )
                    break

        if graph_legend_vos and "legend" not in spatial_metrics:
            l0 = graph_legend_vos[0]
            spatial_metrics["legend"] = {
                "name": l0["name"],
                "bbox": [round(v, 1) for v in l0["bbox"]],
                "collides": id(l0) in hits,
            }

        # Supplemental raster evidence is reliable only through a transparent background.
        if (not offline_mode) and graph_legend_vos and matched_rasters:
            for lvo in graph_legend_vos:
                if id(lvo) in hits or lvo["box_frame"]:
                    continue
                l_ln = lvo["layer_num"]
                ly_leg_d = data_layers_by_num.get(l_ln) or {}
                is_2d_leg = bool(ly_leg_d.get("is_2d_cartesian", True))
                l_rect_leg = layer_rects_pct_by_num.get(l_ln)
                for rm in matched_rasters:
                    if rm["border_agree"] < 0.70:
                        continue
                    col_hit = _check_transparent_legend_pixel_collision(
                        rm["arr_u8"],
                        rm["bg_rgb"],
                        leg_bbox_pct=lvo["bbox"],
                        leg_horizontal=lvo["horizontal"],
                        layer_rect_pct=l_rect_leg,
                        is_2d_cartesian=is_2d_leg,
                        is_page_crop=bool(rm["is_page_crop"]),
                        pw_in=pw_in,
                        ph_in=ph_in,
                        dpi_pair=rm["dpi_pair"],
                        rec=rm["rec"],
                        orig_size_px=rm["orig_size_px"],
                    )
                    if col_hit is not None:
                        if isinstance(spatial_metrics.get("legend"), dict):
                            spatial_metrics["legend"]["collides"] = True
                        _add_err(
                            "ERR_VISUAL_LEGEND_COLLISION",
                            f"Data ink collides with transparent Legend on '{gname}' ({rm['name']}: {col_hit['kind']}, box_px={col_hit['pixel_box']}); use legend_style='interior_top' or a clean corner.",
                            graph=gname,
                            layer_num=l_ln,
                            file=rm["path_str"],
                        )
                        break

        graphs_meta[gname] = {
            "data_layer_count": len(data_layers_by_num),
            "plot_count": total_plots,
            "broken_plots": broken_plots,
            "axis_targets_checked": len(axis_targets),
        }

    # Check 5: Cross-OPJU LayoutPage composition audit (triggered automatically when `primary_layout`/`layouts` present)
    layouts_meta: Dict[str, Dict[str, Any]] = {}
    if is_compose_layout:
        eff_compose_plan = compose_plan
        if eff_compose_plan is None and isinstance(plan_d, Mapping) and (
            "canvas_lu" in plan_d or "layout_type" in plan_d
        ):
            eff_compose_plan = plan_d
        comp_res = audit_compose_layout(
            snap_d,
            compose_plan=eff_compose_plan,
            compose_receipt=compose_receipt,
        )
        layouts_meta = dict(comp_res.get("layouts") or {})
        existing_broken_graphs = {
            str(e.get("graph") or "").lower()
            for e in blocking_errors
            if e.get("code") == "ERR_RENDER_BROKEN_PLOT"
        }
        for c_err in comp_res.get("blocking_errors") or []:
            if (
                c_err.get("code") == "ERR_RENDER_BROKEN_PLOT"
                and str(c_err.get("graph") or "").lower() in existing_broken_graphs
            ):
                continue
            blocking_errors.append(dict(c_err))
        for c_warn in comp_res.get("warnings") or []:
            warnings.append(dict(c_warn))

    status = "error" if (blocking_errors or not passed_file_integrity) else ("warn" if warnings else "pass")
    if is_compose_layout or compose_plan or compose_receipt:
        hint_layout_target = "compose"
    elif fig_d and isinstance(fig_d.get("layout"), Mapping) and fig_d["layout"]:
        hint_layout_target = "grammar_layout"
    else:
        hint_layout_target = "grammar_no_layout"
    aesthetics_hints = _build_aesthetics_hints(
        blocking_errors,
        warnings,
        export_spec=exp_d,
        layout_target=hint_layout_target,
        palette=((fig_d or {}).get("theme") or {}).get("_qa_palette"),
        fig_spec=fig_d,
        opju_snapshot=snap_d,
    )
    result_out: Dict[str, Any] = {
        "schema_version": 1,
        "status": status,
        "passed": status in ("pass", "warn", "skipped"),
        "passed_file_integrity": passed_file_integrity,
        "blocking_errors": blocking_errors,
        "warnings": warnings,
        "findings": [*blocking_errors, *warnings],
        "aesthetics_hints": aesthetics_hints,
        "files": files_meta,
        "graphs": graphs_meta,
    }
    if spatial_metrics:
        result_out["spatial_metrics"] = spatial_metrics
    result_out["visual_report"] = _visual_scorecard(
        result_out, aesthetics_hints, spatial_context=spatial_metrics
    )
    if offline_mode:
        result_out["offline_mode"] = True
    if is_compose_layout:
        result_out["layouts"] = layouts_meta
    return result_out


def skipped_rendered_audit(
    reason: Optional[str] = None,
    offline_preview: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Construct canonical skipped `rendered_audit` envelope when native OriginPro rendering is bypassed."""
    out: Dict[str, Any] = {
        "schema_version": 1,
        "status": "skipped",
        "passed": True,
        "passed_file_integrity": True,
        "blocking_errors": [],
        "warnings": [],
        "findings": [],
        "files": {},
        "graphs": {},
        "aesthetics_hints": [],
    }
    if reason:
        out["skip_reason"] = str(reason)
    if isinstance(offline_preview, dict):
        out["offline_preview"] = offline_preview
        if "visual_report" in offline_preview:
            out["visual_report"] = offline_preview["visual_report"]
        if isinstance(offline_preview.get("aesthetics_hints"), list):
            out["aesthetics_hints"] = list(offline_preview["aesthetics_hints"])
    return out


def finalize_audit(
    out_dir: Path,
    payload: Dict[str, Any],
    expected_files: List[str],
    extra_findings: List[Dict[str, str]],
    do_origin: Optional[bool] = None,
    *,
    fail_on_semantic_errors: bool = False,
    rendered_audit: Optional[Dict[str, Any]] = None,
    origin_extension_receipt: Optional[Dict[str, Any]] = None,
    native_origin_used: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Assemble final pipeline execution status, deliverable integrity checks, and `quality_audit.json`.
    Skips redundant `verify_deliverable_files` disk re-reads for deliverables already verified cleanly
    by `rendered_audit`.
    """
    already_verified_keys: Dict[str, Dict[str, Any]] = {}
    if (
        isinstance(rendered_audit, dict)
        and str(rendered_audit.get("status") or "").strip().lower() not in ("", "skipped", "error")
        and rendered_audit.get("passed_file_integrity") is True
        and not (rendered_audit.get("blocking_errors") or [])
        and isinstance(rendered_audit.get("files"), Mapping)
    ):
        for raw_fp, f_meta in rendered_audit["files"].items():
            if isinstance(f_meta, Mapping) and f_meta.get("exists") is True and int(f_meta.get("size_bytes") or 0) > 0:
                try:
                    norm_k = str(Path(str(raw_fp)).resolve()).lower()
                except OSError:
                    norm_k = str(raw_fp).lower()
                already_verified_keys[norm_k] = dict(f_meta)

    unverified_files: List[str] = []
    cached_issues: List[Dict[str, str]] = []
    for p_str in expected_files:
        if not p_str:
            continue
        p_obj = Path(p_str)
        try:
            k_lookup = str(p_obj.resolve()).lower()
        except OSError:
            k_lookup = str(p_obj).lower()
        cached_meta = already_verified_keys.get(k_lookup)
        if cached_meta is not None:
            sz_cached = int(cached_meta.get("size_bytes") or 0)
            if p_obj.suffix.lower() == ".jpg" and "_preview" in p_obj.name and sz_cached > 180 * 1024:
                cached_issues.append(
                    {
                        "level": "WARN_PREVIEW_LARGE",
                        "file": str(p_obj),
                        "detail": f"QA preview is {sz_cached // 1024} KB (>180 KB).",
                    }
                )
        else:
            unverified_files.append(p_str)

    file_issues = cached_issues + (verify_deliverable_files(unverified_files) if unverified_files else [])
    all_findings = list(extra_findings) + file_issues
    passed_integrity = not any(classify_finding(f)[0] == "error" for f in file_issues)

    first_semantic_code: Optional[str] = None
    for f in extra_findings:
        sev, f_code, _ = classify_finding(f)
        if sev == "error":
            first_semantic_code = f_code
            break
    has_blocking_semantic = first_semantic_code is not None

    def _inspect_audit_dict(aud: Any) -> Tuple[bool, Optional[str], bool]:
        if not isinstance(aud, dict):
            return False, None, True
        st_v = str(aud.get("status") or "").strip().lower()
        blk = [f for f in (aud.get("blocking_errors") or []) if isinstance(f, dict)]
        if not blk:
            blk = [
                f
                for f in (aud.get("findings") or [])
                if isinstance(f, dict) and classify_finding(f)[0] == "error"
            ]
        fi_ok = aud.get("passed_file_integrity") is not False
        failed = (
            st_v == "error"
            or aud.get("passed") is False
            or (not fi_ok)
            or bool(blk)
        )
        first_c: Optional[str] = None
        if blk:
            _, c_blk, _ = classify_finding(blk[0])
            first_c = c_blk or None
        return failed, first_c, fi_ok

    ra_failed, ra_first_code, ra_fi_ok = _inspect_audit_dict(rendered_audit)
    if not ra_fi_ok:
        passed_integrity = False

    off_aud = payload.get("offline_preview_audit")
    off_failed, off_first_code, off_fi_ok = _inspect_audit_dict(off_aud)
    if not off_fi_ok:
        passed_integrity = False

    ext_failed = False
    ext_err_code: Optional[str] = None
    if isinstance(origin_extension_receipt, dict):
        ext_st = str(origin_extension_receipt.get("status") or "").strip().lower()
        if ext_st in ("rejected", "failed"):
            ext_failed = True
            if origin_extension_receipt.get("error_code"):
                ext_err_code = str(origin_extension_receipt["error_code"])

    if ra_failed or off_failed or ext_failed:
        payload["status"] = "error"
        if not payload.get("error_code"):
            payload["error_code"] = ext_err_code or ra_first_code or off_first_code
    elif fail_on_semantic_errors and (
        not passed_integrity or has_blocking_semantic or payload.get("status") == "error"
    ):
        payload["status"] = "error"
        if not payload.get("error_code"):
            if first_semantic_code:
                payload["error_code"] = first_semantic_code
            elif not passed_integrity:
                for fi in file_issues:
                    sev_fi, code_fi, _ = classify_finding(fi)
                    if sev_fi == "error":
                        payload["error_code"] = code_fi
                        break
    elif not passed_integrity:
        payload["status"] = "failed_integrity"

    if do_origin is False or ("opju" in payload and payload["opju"] is None):
        payload["opju"] = None
        payload.setdefault("skipped_formats", [])
        if "opju" not in payload["skipped_formats"]:
            payload["skipped_formats"].append("opju")

    final_st = str(payload.get("status") or "").strip().lower()
    if native_origin_used is not None:
        native_executed = bool(native_origin_used)
    elif final_st == "preflight_only":
        native_executed = False
    elif do_origin is not None:
        native_executed = bool(do_origin)
    else:
        native_executed = False

    if final_st == "preflight_only":
        exec_mode = "preflight_only"
    elif native_executed:
        exec_mode = "origin_native"
    elif payload.get("execution_mode") == "offline_preview":
        exec_mode = "offline_preview"
    elif final_st in ("error", "failed_integrity"):
        exec_mode = "error"
    elif payload.get("execution_mode"):
        exec_mode = str(payload["execution_mode"])
    elif do_origin is False:
        exec_mode = "offline_preview"
    else:
        exec_mode = "origin_native"
        native_executed = True

    payload["execution_mode"] = exec_mode
    payload["native_origin_executed"] = native_executed

    # Cumulative content-addressed ownership ledger (`deliverable_hashes`) for pipeline-authored outputs:
    # preserves prior untouched pipeline hashes in `out_dir` and records newly produced deliverables.
    audit_path = out_dir / "quality_audit.json"
    out_root_res = out_dir.resolve()
    deliverable_hashes: Dict[str, str] = {}
    if audit_path.is_file():
        try:
            prev_aud = json.loads(audit_path.read_text(encoding="utf-8"))
            prev_dh = prev_aud.get("deliverable_hashes") if isinstance(prev_aud, dict) else None
            if isinstance(prev_dh, dict):
                for rel_k, old_sha in prev_dh.items():
                    if not isinstance(rel_k, str) or not isinstance(old_sha, str) or not rel_k:
                        continue
                    cand_prev = (out_root_res / rel_k).resolve()
                    try:
                        cand_prev.relative_to(out_root_res)
                    except ValueError:
                        continue
                    if cand_prev.is_file():
                        try:
                            if tc.sha256_file(cand_prev) == old_sha:
                                deliverable_hashes[rel_k] = old_sha
                        except OSError:
                            pass
        except Exception:
            pass

    cand_deliverables: List[str] = list(expected_files)
    for k_top in ("opju", "excel", "source_data_xlsx", "summary_excel", "repro_config", "offline_preview", "preview_png"):
        v_top = payload.get(k_top)
        if isinstance(v_top, str) and v_top.strip():
            cand_deliverables.append(v_top.strip())
    exp_list_blk = payload.get("exported_files")
    if isinstance(exp_list_blk, (list, tuple)):
        for ef_item in exp_list_blk:
            if isinstance(ef_item, str) and ef_item.strip():
                cand_deliverables.append(ef_item.strip())
    figs_blk = payload.get("figures")
    if isinstance(figs_blk, Mapping):
        for fv in figs_blk.values():
            if isinstance(fv, str) and fv.strip():
                cand_deliverables.append(fv.strip())
            elif isinstance(fv, Mapping):
                for sub_v in fv.values():
                    if isinstance(sub_v, str) and sub_v.strip():
                        cand_deliverables.append(sub_v.strip())

    for raw_dp in cand_deliverables:
        if not raw_dp:
            continue
        dp_obj = Path(str(raw_dp))
        if not dp_obj.is_file():
            continue
        try:
            dp_res = dp_obj.resolve()
            rel_posix = dp_res.relative_to(out_root_res).as_posix()
            deliverable_hashes[rel_posix] = tc.sha256_file(dp_res)
        except (ValueError, OSError):
            continue

    audit_obj: Dict[str, Any] = {
        "execution_mode": exec_mode,
        "native_origin_executed": native_executed,
        "passed_file_integrity": passed_integrity,
        "passed_semantic_audit": (not has_blocking_semantic) and (not ra_failed) and (not off_failed) and (not ext_failed),
        "finding_count": len(all_findings),
        "findings": all_findings,
        "deliverable_hashes": deliverable_hashes,
    }
    visual_source = off_aud or rendered_audit or {}
    if visual_source.get("visual_report"):
        payload["visual_report"] = audit_obj["visual_report"] = visual_source["visual_report"]
    else:
        # Procedural domain workflows also pass through this canonical finalizer.
        # Classify findings by severity so warnings/infos are never miscounted as blocking errors.
        fb_errors: List[Dict[str, Any]] = []
        fb_warnings: List[Dict[str, Any]] = []
        for f_item in all_findings:
            if not isinstance(f_item, Mapping):
                continue
            f_sev, f_code, _ = classify_finding(f_item)
            rec = dict(f_item)
            rec.setdefault("code", f_code)
            if f_sev == "error":
                fb_errors.append(rec)
            elif f_sev == "warning":
                fb_warnings.append(rec)
        fallback_visual = _visual_scorecard(
            {"blocking_errors": fb_errors, "warnings": fb_warnings}, []
        )
        payload["visual_report"] = audit_obj["visual_report"] = fallback_visual
    if "auto_heal_history" in payload:
        audit_obj["auto_heal_history"] = payload["auto_heal_history"]
    if "visual_critic_receipt" in payload:
        audit_obj["visual_critic_receipt"] = payload["visual_critic_receipt"]
    if rendered_audit is not None:
        audit_obj["rendered_audit"] = rendered_audit
    if isinstance(off_aud, dict):
        audit_obj["offline_preview_audit"] = off_aud
    if origin_extension_receipt is not None:
        audit_obj["origin_extension"] = origin_extension_receipt

    audit_path.write_text(json.dumps(audit_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    if rendered_audit is not None:
        payload["rendered_audit"] = rendered_audit
    if origin_extension_receipt is not None:
        payload["origin_extension"] = origin_extension_receipt
    payload["quality_audit"] = audit_obj
    payload["quality_audit_file"] = str(audit_path)
    return payload
