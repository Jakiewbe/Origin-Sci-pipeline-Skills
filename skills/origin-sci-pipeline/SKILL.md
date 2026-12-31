---
name: origin-sci-pipeline
description: OriginPro plotting (v9.8): CSV/Excel to editable .opju/.opj, band_structure/Band+PDOS & custom ticks, EMF-free cross-OPJU compose & plot-frame alignment, export-compose/sync-layout round-trip, journal TIFF/PDF & PowerPoint OLE/LayoutPage, smart propose, .otpu/.oth reuse, safe D1-D6 edits & offline previews. 触发词：科研绘图、论文出图、OriginPro、.opju、能带图、PPT导出、跨OPJU组图、拼版、模板复用、统计显著性、XPS/Raman/XRD/FTIR/EIS/生存曲线/火山图。
---

# OriginSci v9.8 — Golden Path

> **Entry** (`<RUN>`): Win `powershell -ExecutionPolicy Bypass -File "<SKILL_DIR>/scripts/invoke_sciorigin.ps1"` | Other `python3 -B "<SKILL_DIR>/scripts/run_pipeline.py"` (`--skip-origin` only if Origin unavailable).

1. **Check**: `<RUN> doctor` (`--live`, `--uff-audit`, `uff-clean --dry-run`, `uff-rollback`).
2. **Propose**: `<RUN> propose <data.csv|xlsx> -o task.json [--journal-spec nature_single_89mm] [--style-preset style_electrochem]`
   - Pairs `*_SD`/`*_SE`/`±`/`误差` -> `y_err_col`, splits unit conflicts, pure line (`N>40`), rotates ticks, emits `assumptions`/`alternatives`.
   - Marks: `line|scatter|bar|stacked_bar|box|violin|heatmap|area|errorbar`. Always `<RUN> validate task.json`.
3. **Render**: `<RUN> run task.json` (`--auto-heal 2`, `--clean-delivery`; emits `.opju`, TIFF/PDF, `_qa_previews/*_preview.jpg`, `visual_report.spatial_digest`). Text-only agents refine from `spatial_digest`.

## Playbooks, Modes & Presets
- **Playbooks**: Read [prompt_playbook.md](references/prompt_playbook.md) first for new plot, 1:1 ref copy, `.opju` edit, template/compose, or batch rules.
- **Modes & Presets**: 52 modes (`list-modes`/`list-packs`/`list-templates`); `init-template <mode> -o task.json` (`--data-contract`); 13 `style_*` presets (electrochem, spectroscopy, mechanics, photonics, ecology, pharmacology, geoscience, machine_learning, biomedicine, ai_classification, environment, chemical_engineering, semiconductor).

## Workflows, Contracts & Guardrails
- **Templates & Compose**: `list-templates` -> `inspect`; `extract-style <asset> -o style.json [--paper-style-out paper_style.json]`; `init-template render_template|update_existing --from <asset> [--data <csv>] -o task.json`. `compose_figure`: EMF-free `layout_backend="auto"`, live-linked `LayoutPage`, `align_mode="plot_frame"`; post-GUI `export-compose` / `sync-layout` (`--panel-map`).
- **Delivery & UFF**: Protected targets block (`ERR_TARGET_EXISTS_PROTECTED`) -> fresh dir, `--stage`+`deploy`/`rollback`, or `--overwrite`. No raw `template_saveas`/`changeUFF`. Also: `audit-opju`, `run-batch`, `audit-paper`, `--allow-origin-extension`, `SCIORIGIN_PYTHON`.
- **Style/Deconv**: `crop="page"` (`tight_in_page`+`trim_pad_px=24`), `clean_delivery`, `baseline_ref`/`stack_group`, `show_ticks:false`, `fixed_layer_scale`, `lock_legend_pt`, `legend_ncols`, `legend_grid_align`.
- **D1-D6 & PPT**: `inspect-project [--from-active-origin]`/`preview-graph`/`plan-edit`/`apply-edit`/`undo-edit` (`--workspace`, `--copy-from-ref`); `export-ppt` (`--prefer-layout`, `--insert-into <deck.pptx> --slide <N>`, `--ppt-mode origin_ole|image_300dpi`).
- **Honesty**: Claim `.opju` ONLY when `status=="success"`, `execution_mode=="origin_native"`, and `opju` non-empty; inspect `_qa_previews`/`spatial_digest`. Read [scientific_guardrails.md](references/scientific_guardrails.md).
