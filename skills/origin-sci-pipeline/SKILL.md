---
name: origin-sci-pipeline
description: OriginPro-native scientific plotting, template reuse, and cross-OPJU composition pipeline (v9.3). Use for plotting CSV/Excel data, exporting editable OriginPro .opju/.opj or journal TIFF/PDF (Nature/Science/Cell/ACS/IEEE), reusing .otpu/.oth templates, safely updating .opju, composing multi-panel figures across OPJUs, or offline previews on macOS/Linux/cloud agents. 触发词：科研绘图、论文出图、OriginPro、.opju、跨OPJU组图、拼版、模板复用、统计显著性、XPS/Raman/XRD/FTIR/EIS/生存曲线/火山图。
---

# OriginSci v9.3

- **Entry** (`<SKILL_DIR>` = directory of this file):
  - Windows native: `powershell -ExecutionPolicy Bypass -File "<SKILL_DIR>/scripts/invoke_sciorigin.ps1" <subcmd>`
  - Cross-platform / offline: `python3 -B "<SKILL_DIR>/scripts/run_pipeline.py" <subcmd>` (pass `--skip-origin` only when Origin is unavailable)
- **5-Step SOP**: `doctor` -> `inspect <file>` (or `inspect-opju <project.opju>`) -> `init-template <mode> -o task_config.json` (`init-template chart_grammar --data-contract -o task_config.json` for single-table CSV/Excel) -> `validate task_config.json [--journal-spec ...] [--paper-style ...]` -> `run task_config.json [...]`. Run `list-modes`, `list-packs`, `list-templates`, or `--help` for all 44 modes.
- **Adapting User's Local Templates & Personal Style (First-Time Onboarding)**:
  - **Discover & Inspect**: `doctor` reports `user_files_dir` and `user_asset_counts`; run `list-templates [-q <kw>]` to find existing Origin `User Files` `.otpu`/`.otp`/`.oth`/`.pal` assets without launching Origin, then `inspect <asset>` (supports `.otpu`, `.otp`, `.oth`, `.pal`, `.opju`).
  - **Path A (Apply personal style across all 44 modes)**: `extract-style <tpl_or_theme_or_opju...> -o custom_style.json [--paper-style-out paper_style.json]` extracts font/weight/pt, `box`/`open_l` frame, `in`/`out` ticks, stroke widths, legend box/horizontal layout, and color palette; reference `"style_preset": "./custom_style.json"` (or `--paper-style ./paper_style.json`).
  - **Path B (Direct 1:1 structural reuse)**: `init-template render_template --from <tpl.otpu|theme.oth> [--data <table.csv>] -o task_config.json` (or `init-template update_existing --from <old.opju> [--data <new.csv>] -o task_config.json`) auto-scaffolds exact layer/plot/column `bindings`.
- **v9.3 3-Way Routing & Safe Batch Gate**:
  - **New figure w/ personal style**: `extract-style <ref.opju|.otpu|.oth> -o custom_style.json` (extracts plot-area occupancy, margins, stroke ratios, legend mode & palette) -> `run` (fresh/untouched pipeline `output_dir` writes directly; pre-existing/GUI-edited files auto-block with `ERR_TARGET_EXISTS_PROTECTED` -> switch to a fresh `output_dir`, stage via `--stage` + `deploy`, or pass `--overwrite` for `_backups/` snapshot).
  - **Existing `.opju` triage & upgrade**: `audit-opju [--strict] <dir_or_file.opju>` triages `native_clean` / `manual_preserve` (3D/custom vector/micrograph inset) / `surgical_update` / `safe_redraw` / `open_error`.
  - **Batch / overwrite safety (3-figure sample gate)**: test 3 representative figures first via `run <cfg.json> --stage --batch-id <id>` -> inspect `_qa_previews/*_diff_1to1.jpg` & `quality_audit.json` (pixel collision/overlap/overflow/shrinkage gates; opt-in `export.trim_pad_px: 24` on `tight_in_page`) -> `deploy <dir> --batch-id <id>` (atomic backup + promotion) or `rollback <dir> --batch-id <id>`. Optional LabTalk/Python L3 tuning requires `--allow-origin-extension`; on Windows set `SCIORIGIN_PYTHON` to skip repeated env discovery.
- **Key Domain & Delivery Contracts**:
  - **Journal column width**: When a fixed column width (`nature_single_89mm`, `nature_double_183mm`, etc.) requires exact outer width on exported raster/PDF, set `export.crop: "page"` (`tight_in_page` trims outer margins).
  - **XRD / Spectroscopy waterfall**: Use `mode: "waterfall"`, `x_window: [lo, hi]`, and top-level `reference_sticks: [{"name": "...", "peaks": [...]}]`.
  - **Safe `.opju` update (`update_existing`)**: Always inspect `.opju` first; default to copy-first (`writeback.enabled: false`). When writeback is requested under preserved axes (`rescale: "preserve"`), set `clipping: "error"` and `writeback: {"enabled": true, "expected_sha256": "<source_sha256>"}` so out-of-range spikes abort writeback before touching the original file.
- **Execution Honesty & Scientific Judgment**:
  - Verify output JSON and `quality_audit.json`: claim `.opju` delivery ONLY when `status == "success"`, `execution_mode == "origin_native"`, and `opju` is non-empty; inspect `_qa_previews/*_preview.jpg` when multimodal or explicitly state if visual inspection was skipped.
  - Read [scientific_guardrails.md](references/scientific_guardrails.md) when interpreting experimental metadata, replicates, fitting bounds, or rejected writebacks.
