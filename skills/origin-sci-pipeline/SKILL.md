---
name: origin-sci-pipeline
description: OriginPro plotting (v9.4): CSV/Excel to editable .opju/.opj and journal TIFF/PDF, .otpu/.oth reuse, safe edits, cross-OPJU composition and offline previews. 触发词：科研绘图、论文出图、OriginPro、.opju、跨OPJU组图、拼版、模板复用、统计显著性、XPS/Raman/XRD/FTIR/EIS/生存曲线/火山图。
---

# OriginSci v9.4

- **Entry**:
  - Windows native: `powershell -ExecutionPolicy Bypass -File "<SKILL_DIR>/scripts/invoke_sciorigin.ps1" <subcmd>`
  - Cross-platform / offline: `python3 -B "<SKILL_DIR>/scripts/run_pipeline.py" <subcmd>` (pass `--skip-origin` only when Origin is unavailable)
- **5-Step SOP**: `doctor` -> `inspect <file>` (or `inspect-opju <project.opju>`) -> `init-template <mode> -o task_config.json` (`init-template chart_grammar --data-contract -o task_config.json` for single-table CSV/Excel) -> `validate task_config.json [--journal-spec ...] [--paper-style ...]` -> `run task_config.json [...]`. Run `list-modes`, `list-packs`, `list-templates`, or `--help` (51 modes, 44 in the original v9.4.0 ZIP).
- **13 discipline presets** (`style_preset`, independent of `mode`): `style_electrochem`, `style_spectroscopy`, `style_mechanics`, `style_photonics`, `style_ecology`, `style_pharmacology`, `style_geoscience`, `style_machine_learning`, `style_biomedicine`, `style_ai_classification`, `style_environment`, `style_chemical_engineering`, `style_semiconductor`. Keep the default unless requested.
- **Templates**:
  - **Discover & Inspect**: `doctor` reports `user_files_dir` and `user_asset_counts`; `list-templates [-q <kw>]` finds `.otpu`/`.otp`/`.oth`/`.pal` without launching Origin, then `inspect <asset>`.
  - **Path A (Personal style across modes)**: `extract-style <tpl_or_theme_or_opju...> -o custom_style.json [--paper-style-out paper_style.json]` extracts font/pt, frame, ticks, strokes, legend layout, and palette; reference `"style_preset": "./custom_style.json"` or `--paper-style ./paper_style.json`.
  - **Path B (1:1 structural reuse)**: `init-template render_template --from <tpl.otpu|theme.oth> [--data <table.csv>] -o task_config.json` (or `update_existing --from <old.opju>`) auto-scaffolds exact `bindings`.
- **v9.4 3-Way Routing & Safe Batch Gate**:
  - **New figure w/ personal style**: `extract-style <ref> -o custom_style.json` -> `run` (fresh/untouched `output_dir` writes directly; pre-existing/GUI-edited files block with `ERR_TARGET_EXISTS_PROTECTED` -> use a fresh dir, `--stage` + `deploy`, or `--overwrite` for `_backups/`).
  - **Existing `.opju` triage**: `audit-opju [--strict] <dir_or_file.opju>` triages `native_clean` / `manual_preserve` / `surgical_update` / `safe_redraw` / `open_error`.
  - **Batch safety (3-figure gate)**: test 3 figures via `run <cfg.json> --stage --batch-id <id>` -> inspect `_qa_previews/*_diff_1to1.jpg` & `quality_audit.json` (`export.trim_pad_px: 24` on `tight_in_page`) -> `deploy <dir> --batch-id <id>` or `rollback`. L3 LabTalk/Python needs `--allow-origin-extension`; set `SCIORIGIN_PYTHON` on Windows to skip env discovery.
- **Paper audit**: `audit-paper paper_manifest.json` is read-only and checks shared samples, style fields, source hashes, and `.opju` snapshots before staged reuse.
- **Key Contracts**:
  - **Journal width**: Set `export.crop: "page"` for exact outer column width (`tight_in_page` trims margins). **Waterfall**: `mode: "waterfall"`, `x_window`, `reference_sticks`.
  - **Safe `.opju` update (`update_existing`)**: Inspect first; copy-first by default (`writeback.enabled: false`). For writeback under `rescale: "preserve"`, set `clipping: "error"` and `writeback: {"enabled": true, "expected_sha256": "<sha256>"}`.
  - **Edit curve, legend & axis (`inspect-project` / `preview-graph` / `plan-edit` / `apply-edit` / `undo-edit`)**: Copy-first 2D `line`/`scatter`/`line_symbol` (`line_color`/`line_width_pt`/`line_style`/`symbol_color`/`symbol_size_pt`), live `legend` (`position_preset`/`anchor_page_pct`/`font_size_pt`), and unlinked `axis` (`limits`/`title_text`/`title_font_size_pt`) edits in `--workspace` with scoped refs, `plan-edit --copy-from-ref` selective cross-graph/workspace style copy (excluding data/`limits`/`title_text`), reopen-verified diff, and undo; list candidates on ambiguity.
- `inspect <table> --suggest` gives a starter; `run --auto-heal N` (2) & `run-batch` (shared COM) emit `visual_report`; opt-in `--visual-critic`.
- **Execution Honesty & Scientific Judgment**:
  - Verify output JSON and `quality_audit.json`: claim `.opju` delivery ONLY when `status == "success"`, `execution_mode == "origin_native"`, and `opju` is non-empty; inspect `_qa_previews/*_preview.jpg` when multimodal or explicitly state if visual inspection was skipped.
  - Read [scientific_guardrails.md](references/scientific_guardrails.md) when interpreting experimental metadata, replicates, fitting bounds, or rejected writebacks.
