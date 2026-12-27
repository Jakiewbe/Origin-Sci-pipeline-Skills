---
name: origin-sci-pipeline
description: OriginPro plotting (v9.7): CSV/Excel to editable .opju/.opj, EMF-free cross-OPJU compose & plot-frame alignment, export-compose/sync-layout round-trip, journal TIFF/PDF & PowerPoint OLE/LayoutPage, smart propose, .otpu/.oth reuse, safe D1-D6 edits & offline previews. 触发词：科研绘图、论文出图、OriginPro、.opju、PPT导出、跨OPJU组图、拼版、模板复用、统计显著性、XPS/Raman/XRD/FTIR/EIS/生存曲线/火山图。
---

# OriginSci v9.7 — 3-Step Golden Path (三步快速出图)

> **Entry** (`<RUN>`): Windows `powershell -ExecutionPolicy Bypass -File "<SKILL_DIR>/scripts/invoke_sciorigin.ps1"` | Cross-platform/offline `python3 -B "<SKILL_DIR>/scripts/run_pipeline.py"` (`--skip-origin` only if Origin unavailable).

1. **自检 / Check Origin**: `<RUN> doctor` (`doctor --live [--report compat.json]` for 5s OriginPro 2021–2026+ live probe).
2. **智能起稿 / Smart Propose**: `<RUN> propose <data.csv|xlsx> -o task.json [--journal-spec nature_single_89mm] [--style-preset style_electrochem]`
   - Auto-pairs `*_SD`/`*_SE`/`*_err`/`±`/`误差` -> `y_err_col`, splits incompatible units into dual-Y/2-panel, sets pure line when `N>40`, rotates crowded X labels, declares `assumptions` + `alternatives`.
   - Marks: `"line"`, `"scatter"`, `"bar"`, `"stacked_bar"`, `"box"`, `"violin"`, `"heatmap"`, `"area"`, `"errorbar"`. Run `<RUN> validate task.json` for `field_path` + `valid_values` + `fix_hint`.
3. **出图与微调 / Render & Tweak**: `<RUN> run task.json` (`--auto-heal 2`, `--clean-delivery`; outputs `.opju`, TIFF/PDF, `_qa_previews/*_preview.jpg`, `visual_report.spatial_digest`).
   - **纯文本/无视觉模型**：直接读 `visual_report.spatial_digest`（布局/图例/空角/刻度/补丁）改 `task.json` 再跑。

## Modes & 13 Discipline Presets
- **51 modes** (`list-modes`, `list-packs`, `list-templates`). Custom: `init-template <mode> -o task.json` (`--data-contract` for single-table `chart_grammar`).
- **13 `style_*` presets** (independent of `mode`): `style_electrochem`, `style_spectroscopy`, `style_mechanics`, `style_photonics`, `style_ecology`, `style_pharmacology`, `style_geoscience`, `style_machine_learning`, `style_biomedicine`, `style_ai_classification`, `style_environment`, `style_chemical_engineering`, `style_semiconductor`.

## Templates, Compose & Safe Delivery
- **Templates**: `list-templates [-q <kw>]` -> `inspect <asset>`.
  - **Style across modes**: `extract-style <tpl|theme|opju> -o custom_style.json [--paper-style-out paper_style.json]`.
  - **1:1 reuse**: `init-template render_template --from <tpl.otpu|theme.oth> [--data <csv>] -o task.json` or `update_existing --from <old.opju>`.
- **Compose & GUI Round-Trip**: `compose_figure` defaults to EMF-free direct raster (`export.layout_backend: "auto"`) with live-linked `.opju` `LayoutPage` + editable `(a)–(f)` tags; `layout.align_mode: "plot_frame"` locks equal frame heights & column left-frames. After GUI edits: `export-compose <file.opju> -o <out.tif>` (read-only 1:1 re-export) or `sync-layout --from <ref.opju> --to <target.opju>` (1:1 panel/tag sync).
- **Protected outputs & Batch**: Pre-existing/GUI-edited files block with `ERR_TARGET_EXISTS_PROTECTED` -> use fresh dir, `--stage --batch-id <id>` + `deploy`/`rollback`, or `--overwrite` (`_backups/`). `audit-opju [--strict] <dir|file.opju>`; `run-batch` shares COM; `audit-paper paper_manifest.json` audits cross-figure consistency; L3 needs `--allow-origin-extension`; set `SCIORIGIN_PYTHON` to skip discovery.

## Key Contracts & `.opju` Editing / PPT
- **Style & Deconvolution**: `export.crop: "page"` keeps exact width (`tight_in_page` + `trim_pad_px: 24`); `export.clean_delivery: true` strips intermediate JSON/previews on pass. Deconvolution/stacking: `baseline_ref`/`stack_group`, `show_ticks: false`, `fixed_layer_scale: true`, `lock_legend_pt: true`, `legend_ncols`, `legend_grid_align: true`.
- **Safe `.opju` update (`update_existing`)**: Copy-first; writeback under `rescale: "preserve"` needs `clipping: "error"` + `writeback: {"enabled": true, "expected_sha256": "<sha256>"}`.
- **Edit & PPT** (`inspect-project [--from-active-origin]`/`preview-graph`/`plan-edit`/`apply-edit`/`undo-edit`/`export-ppt`): Copy-first in `--workspace` (D1–D6), `--copy-from-ref`, undo. `export-ppt` discovers both `LayoutPage` & `GraphPage` (`--prefer-layout`, `--insert-into <deck.pptx> --slide <N>`, `--ppt-mode origin_ole|image_300dpi`).

## Execution Honesty & Guardrails
- Claim `.opju` delivery ONLY when `status == "success"`, `execution_mode == "origin_native"`, and `opju` is non-empty; inspect `_qa_previews/*_preview.jpg` or `visual_report.spatial_digest`.
- Read [scientific_guardrails.md](references/scientific_guardrails.md) for metadata, replicates, fitting bounds, or rejected writebacks.
