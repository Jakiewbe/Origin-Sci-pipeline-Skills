---
name: origin-sci-pipeline
description: OriginPro plotting (v9.6): CSV/Excel to editable .opju/.opj, journal TIFF/PDF & PowerPoint OLE, smart propose, .otpu/.oth reuse, safe D1-D6 edits, cross-OPJU composition & offline previews. 触发词：科研绘图、论文出图、OriginPro、.opju、PPT导出、跨OPJU组图、拼版、模板复用、统计显著性、XPS/Raman/XRD/FTIR/EIS/生存曲线/火山图。
---

# OriginSci v9.6 — 3-Step Golden Path (三步快速出图)

> **Entry** (`<RUN>`): Windows `powershell -ExecutionPolicy Bypass -File "<SKILL_DIR>/scripts/invoke_sciorigin.ps1"` | Cross-platform/offline `python3 -B "<SKILL_DIR>/scripts/run_pipeline.py"` (`--skip-origin` only if Origin unavailable).

1. **自检 / Check Origin**: `<RUN> doctor` (or `doctor --live [--report compat.json]` for 5s OriginPro 2021–2026+ live probe).
2. **智能起稿 / Smart Propose**: `<RUN> propose <data.csv|xlsx> -o task.json [--journal-spec nature_single_89mm] [--style-preset style_electrochem]`
   - Auto-pairs `*_SD`/`*_SE`/`*_err`/`±`/`误差`/`标准差` -> `y_err_col`, splits incompatible physical units into dual-Y or 2 panels, sets pure line when `N>40`, rotates crowded X labels, and declares `assumptions` + `alternatives`.
   - Natural marks work directly: `"line"`, `"scatter"`, `"bar"`, `"stacked_bar"`, `"box"`, `"violin"`, `"heatmap"`, `"area"`, `"errorbar"`. Run `<RUN> validate task.json` for `field_path` + `valid_values` + `fix_hint`.
3. **出图与微调 / Render & Tweak**: `<RUN> run task.json` (`--auto-heal 2`; outputs `.opju`, TIFF/PDF, `_qa_previews/*_preview.jpg`, `visual_report.spatial_digest`).
   - **纯文本/无视觉模型**：直接读 `visual_report.spatial_digest`（布局/图例/空角/刻度拥挤/可执行 patch），改 `task.json` 再跑即可 1 轮修好。

## Modes & 13 Discipline Presets
- **51 modes** (`list-modes`, `list-packs`, `list-templates`, `--help`). Custom modes: `init-template <mode> -o task.json` (`--data-contract` for single-table `chart_grammar`).
- **13 `style_*` presets** (independent of `mode`, auto-inferred by `propose`): `style_electrochem`, `style_spectroscopy`, `style_mechanics`, `style_photonics`, `style_ecology`, `style_pharmacology`, `style_geoscience`, `style_machine_learning`, `style_biomedicine`, `style_ai_classification`, `style_environment`, `style_chemical_engineering`, `style_semiconductor`.

## Templates, 3-Way Routing & Safe Delivery
- **Templates**: `list-templates [-q <kw>]` -> `inspect <asset>`.
  - **Path A (Personal style across modes)**: `extract-style <tpl|theme|opju...> -o custom_style.json [--paper-style-out paper_style.json]`; set `"style_preset": "./custom_style.json"` or `--paper-style`.
  - **Path B (1:1 structural reuse)**: `init-template render_template --from <tpl.otpu|theme.oth> [--data <table.csv>] -o task.json` (or `update_existing --from <old.opju>`).
- **Protected outputs**: Fresh `output_dir` writes directly; pre-existing/GUI-edited files block with `ERR_TARGET_EXISTS_PROTECTED` -> use fresh dir, `--stage --batch-id <id>` + `deploy`/`rollback`, or `--overwrite` (`_backups/`). Failed QA preserves `failed_qa_preview` under `_qa_previews/`.
- **Triage & Batch**: `audit-opju [--strict] <dir|file.opju>` (`native_clean`/`manual_preserve`/`surgical_update`/`safe_redraw`/`open_error`). Batch 3-figure gate: `run --stage --batch-id <id>` -> check `_qa_previews/*_diff_1to1.jpg` & `quality_audit.json` -> `deploy`/`rollback`. `run-batch` shares COM; opt-in `--visual-critic`; L3 needs `--allow-origin-extension`; set `SCIORIGIN_PYTHON` to skip env discovery. `audit-paper paper_manifest.json` audits cross-figure consistency (read-only).

## Key Contracts & Interactive `.opju` Editing
- **Journal width**: `export.crop: "page"` keeps exact column width (`tight_in_page` trims margins, `trim_pad_px: 24`). **Waterfall**: `mode: "waterfall"`, `x_window`, `reference_sticks`.
- **Safe `.opju` update (`update_existing`)**: Copy-first (`writeback.enabled: false`); writeback under `rescale: "preserve"` needs `clipping: "error"` + `writeback: {"enabled": true, "expected_sha256": "<sha256>"}`.
- **Edit curves/bars/legends/axes & PPT OLE** (`inspect-project [--from-active-origin]`/`preview-graph`/`plan-edit`/`apply-edit`/`undo-edit`/`export-ppt`): Copy-first in `--workspace` (D1–D6 incl. bars & dual-Y/X), scoped refs, `--copy-from-ref`, reopen-verified diff & undo.

## Execution Honesty & Guardrails
- Claim `.opju` delivery ONLY when `status == "success"`, `execution_mode == "origin_native"`, and `opju` is non-empty; inspect `_qa_previews/*_preview.jpg` (or read `visual_report.spatial_digest`) and note if visual check was skipped.
- Read [scientific_guardrails.md](references/scientific_guardrails.md) for metadata, replicates, fitting bounds, or rejected writebacks.
