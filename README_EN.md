<p align="center">
  <img src="assets/hero_banner.jpg" alt="OriginSci v9.7 — Headless OriginPro scientific plotting, EMF-free cross-OPJU compose, and plot-frame alignment" width="100%" />
</p>
<p align="center">
  <img src="https://img.shields.io/badge/version-9.7.5-1D4ED8?style=flat-square" alt="Version 9.7.5" />
  <img src="https://img.shields.io/badge/OriginPro-2021--2026%2B%20(2024%20live--verified)-0F766E?style=flat-square" alt="OriginPro 2021-2026+" />
  <img src="https://img.shields.io/badge/modes-52%20canonical%20%C2%B7%2035%20grammar-334155?style=flat-square" alt="52 canonical modes / 35 grammar modes" />
  <img src="https://img.shields.io/badge/architecture-4--Layer%20DAG%20%C2%B7%2031%20Modules-0369A1?style=flat-square" alt="4-Layer Architecture · 31 Modules" />
  <img src="https://img.shields.io/badge/agents-WorkBuddy%20%2F%20Trae%20%2F%20Doubao-4338CA?style=flat-square" alt="Multi-Agent Ready" />
  <img src="https://img.shields.io/badge/license-MIT-475569?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <a href="README.md">简体中文</a> &nbsp;|&nbsp; <strong>English</strong>
</p>

<p align="center">
  <a href="#principles"><strong>Core Guarantees</strong></a> &nbsp;·&nbsp;
  <a href="#quickstart"><strong>Quickstart</strong></a> &nbsp;·&nbsp;
  <a href="#agents"><strong>Multi-Agent Setup</strong></a> &nbsp;·&nbsp;
  <a href="#prompts"><strong>Ready-to-Use Prompts</strong></a> &nbsp;·&nbsp;
  <a href="#capabilities"><strong>Capabilities</strong></a> &nbsp;·&nbsp;
  <a href="#discipline-styles"><strong>Discipline Presets (13)</strong></a> &nbsp;·&nbsp;
  <a href="#gallery"><strong>Live Plates (13 / 101 Figs)</strong></a> &nbsp;·&nbsp;
  <a href="#compatibility"><strong>Compatibility</strong></a> &nbsp;·&nbsp;
  <a href="#structure"><strong>Repository Layout</strong></a> &nbsp;·&nbsp;
  <a href="#edit-workspace"><strong>Local Edits &amp; MCP</strong></a>
</p>

<p align="center">
  Running analysis in Python or lab instruments is fast, yet preparing paper figures still pulls you back into Origin to tweak fonts, drag legends, and fix column widths one by one.<br/>
  OriginSci drives a local headless OriginPro session to turn CSV/Excel tables, existing <code>.opju</code> projects, or <code>.otpu</code> templates into native editable projects, 300/600 DPI print figures, <code>Source_Data.xlsx</code>, and <code>quality_audit.json</code>.<br/>
  Machines without Origin can generate offline previews and portable configs to reproduce the <code>.opju</code> back on Windows.
</p>

---

<a id="principles"></a>

## Core Guarantees

When scripting or delegating Origin plots to an agent, four failure modes waste the most time: figures that cannot be edited later, exports that miss journal width or DPI rules, configs you cannot reproduce two weeks later, and batch runs that overwrite hand-tuned projects. OriginSci is built around four fixed boundaries:

| Common Failure | How OriginSci Handles It | Hard Boundary |
| :--- | :--- | :--- |
| **Static or uneditable exports** | Every axis, title, legend, and color scale is created as a native Origin object, with no <code>_Typography_Overlay</code> fake text layer | Reopening the <code>.opju</code> preserves layout geometry; double-click to edit data or formulas directly |
| **Re-exporting for width and DPI** | Exports 24-bit RGB lossless LZW 300/600 DPI <code>.tif / .pdf / .png</code> with <code>trim_pad_px</code> uniform margin cropping | Physical page width, DPI, compression, and color mode are verified automatically after export |
| **Losing track of how a plot was made** | Emits <code>Source_Data.xlsx</code>, <code>*_repro_config.json</code>, and <code>_diff_1to1.jpg</code> alongside every run | Offline <code>--skip-origin</code> previews on macOS/Linux carry a config that rebuilds the <code>.opju</code> on Windows |
| **Overwriting hand-edited projects** | Renders into a temporary staging directory first and checks <code>SHA-256</code> ownership before writing; runs post-render visual checks | Manually modified files are blocked from silent overwrite; legend collisions auto-heal or block; batch deploys can roll back from <code>_backups</code> |

---

<a id="hero"></a>

<p align="center">
  <img src="assets/gallery/composite_tnr_characterization.jpg" alt="OriginSci v9.4 Times New Roman 9-panel characterization composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>Plate 1 · Materials Characterization &amp; Spectroscopy</strong> (<code>mode: "compose_figure"</code> native <code>LayoutPage</code> · 3×3 frame-aligned grid · <code>183.0 × 128.5 mm</code> · <code>margin = 1.2 mm, gap = 1.6 / 2.0 mm</code> · Times New Roman Bold <code>(a)–(i)</code>; <a href="#gallery">view all 11 plates</a>)</sub><br/>
  <sub><strong>Row 1</strong>: (a) XPS C 1s deconvolution · (b) Raman D*/D/D''/G deconvolution · (c) XRD phase-evolution waterfall<br/><strong>Row 2</strong>: (d) FTIR waterfall · (e) BET adsorption/desorption + BJH pore inset · (f) Log10 particle-size dual-Y<br/><strong>Row 3</strong>: (g) EPR first-derivative spectrum · (h) Multi-sample TGA curves · (i) Conductivity vs. compacted density dual-Y</sub>
</p>

<p align="center">
  <img src="assets/workflow_banner.svg" alt="OriginSci v9.4 three entry paths, isolated staging, and automated visual QA pipeline" width="100%" />
</p>

---

<a id="quickstart"></a>

## Quickstart

### Requirements & Install

- **OS & OriginPro**: Windows 10/11 with desktop OriginPro. **OriginPro 2021–2026+ is first-class supported** (`2024 / 10.1` is live-verified end-to-end; run `doctor --live` once on any 2021–2026+ release for a 5-second 6-probe check and automatic local profile cache; `2018–2020b` and legacy `.opj` stay intact as legacy best-effort). On macOS, Linux, or cloud sandboxes, pass `--skip-origin` to produce 300 DPI offline previews, `_qa_previews`, `Source_Data.xlsx`, and a `*_repro_config.json` ready to rebuild `.opju` on Windows.
- **Python (3.10–3.12)**: Install dependencies into a Python 3.10+ environment; `invoke_sciorigin.ps1` auto-discovers common Conda/venv setups and Origin's bundled Python (or pin explicitly with `SCIORIGIN_PYTHON`):
  ```powershell
  pip install originpro numpy scipy pandas openpyxl pillow matplotlib
  ```

<a id="agents"></a>

### Multi-Agent Installation & Entrypoints

After cloning, use `install_skill.ps1` (stages into a temp directory and verifies SHA-256 before swapping) or build a standalone archive with `package_skill_zip.py`:

| Agent Host | Install / Packaging | Recommended Entrypoint |
| :--- | :--- | :--- |
| **Antigravity / Cursor / Codex / OpenCode / Gemini CLI** | `powershell -ExecutionPolicy Bypass -File .\install_skill.ps1 -Scope Both` (workspace `.agents/skills/` + global plugin) | `invoke_sciorigin.ps1` on Windows; `python3 <SKILL_DIR>/scripts/run_pipeline.py` elsewhere |
| **Claude Code** | `.\install_skill.ps1 -Scope Workspace -Target ClaudeCode` (or `-Scope Global` into `.claude/skills/`) | Same as above; run `validate` before `run` |
| **WorkBuddy / CodeBuddy (Tencent)** | `.\install_skill.ps1 -Scope Both -Target WorkBuddy` (or `-Target CodeBuddy`), or upload the generated `.zip` | Resolves script directory automatically via `${CODEBUDDY_SKILL_DIR}` |
| **Trae (ByteDance)** | `.\install_skill.ps1 -Scope Workspace -Target Trae` (installs to `.trae/skills/`; use `-Target AllWorkspace` for all targets) | Native Origin output on Windows |
| **Doubao Agent / Coze (Cloud / Desktop)** | Run `python .\package_skill_zip.py` to build `dist/origin-sci-pipeline-v9.7.5-skill.zip` and upload | Pass `--skip-origin` in Linux sandboxes, then rebuild `.opju` on Windows from `*_repro_config.json` |

### Common Commands

On Windows, run through [`invoke_sciorigin.ps1`](./skills/origin-sci-pipeline/scripts/invoke_sciorigin.ps1). It enables UTF-8, checks Python `>= 3.10`, locks `SCIORIGIN_PYTHON`, and never silently falls back to `--skip-origin` (missing `originpro` returns structured JSON `ERR_ORIGINPRO_MISSING` with exit code `2`).

```powershell
# 1. Static check without launching Origin64.exe (plain summary + 1-line fix); add --live for a 5-second 6-probe live check + cache
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 doctor
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 doctor --live --report .\origin_compat_report.json
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 list-modes

# 2. Golden Path (ideal for WorkBuddy / DeepSeek / DSH / text-only agents): inspect CSV/Excel and write a runnable UTF-8 config in 1 command
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 propose ".\processed_curves.csv" -o .\csv_task.json
# Or inspect raw columns with suggestions (backwards-compatible) / inspect an existing .opju
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 inspect ".\processed_curves.csv" --suggest
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 inspect-opju "D:\Projects\Figure1.opju"

# 3. Extract fonts, margins, plot area ratio, and stroke ratios from a lab template or existing project
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 extract-style ".\MyStyle.otpu" -o .\style_preset.json --paper-style-out .\paper_style.json

# 4. Triage existing .opju files before touching them (native_clean / manual_preserve / surgical_update / safe_redraw / open_error)
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 audit-opju "D:\Projects" --strict

# 5. Write a UTF-8 no-BOM template (use -o to avoid PowerShell 5.1 UTF-16 BOM redirection) and dry-run validate
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 init-template compose_figure -o .\compose_config.json
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 validate .\csv_task.json --journal-spec nature_single_89mm --paper-style .\paper_style.json

# 6. Render (relative paths resolve against the config file's directory; --auto-heal 2 is on by default; add --skip-origin offline)
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 run .\csv_task.json --journal-spec nature_single_89mm --paper-style .\paper_style.json

# 7. Batch rendering in one shared Origin session, or stage sample figures -> review -> deploy / roll back
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 run-batch --manifest .\batch_manifest.json --continue-on-error
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 run .\batch_task.json --stage --batch-id r1
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 deploy .\out_batch --batch-id r1
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 rollback .\out_batch --batch-id r1

# 8. Post-GUI hand-edit round-trip re-export, strict 1:1 layout sync (with --panel-map) & LayoutPage PPT export (v9.7.0 / v9.7.3)
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 export-compose .\Figure1_Composite.opju -o .\Figure1_Composite.tif --dpi 300
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 sync-layout --from .\FigA_Tuned.opju --to .\FigB_Composite.opju -o .\FigB_Synced.opju --panel-map "Panel_B=Panel_B,Panel_C=Panel_A" --export-tif .\FigB_Synced.tif
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 export-ppt .\Figure1_Composite.opju -o .\Talk.pptx --prefer-layout --insert-into .\Deck.pptx --slide 3 --ppt-mode image_300dpi

# 9. Origin Template Library / UFF hygiene audit, backup-vault cleanup & 3-state rollback (v9.7.1, zero-COM read-only preview)
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 doctor --uff-audit
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 uff-clean --dry-run --prune-stray-exports
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 uff-clean --apply --prune-stray-exports
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 uff-rollback --backup-id <BACKUP_ID> --apply
```

### Minimal Configuration Examples

**Generic CSV plot (direct column mapping, zero discipline packs loaded):**

```json
{
  "title": "Charge_Discharge_Profile",
  "output_dir": "./out_csv",
  "journal_spec": "nature_single_89mm",
  "paper_style": "./paper_style.json",
  "data": {
    "source": "./processed_curves.csv",
    "x": "capacity",
    "y": "voltage",
    "group": "sample_id",
    "x_unit": "mAh/g",
    "y_unit": "V",
    "mark": "line_scatter"
  },
  "export": {
    "formats": ["tif", "pdf"],
    "dpi": 300,
    "compression": "lzw",
    "crop": "page"
  }
}
```

**Cross-OPJU native plate (`compose_figure`, keeping every panel double-click editable):**

```json
{
  "mode": "compose_figure",
  "title": "Figure1_Composite",
  "output_dir": "./out_compose",
  "journal_spec": "nature_double_183mm",
  "canvas": { "width_mm": 183.0, "height_mm": 135.0, "margin_mm": 2.0, "gap_mm": 2.0 },
  "layout": {
    "type": "rows",
    "rows": [{ "cols": 2 }, { "cols": 2, "col_ratios": [1.25, 0.75] }],
    "row_ratios": [1.0, 1.0]
  },
  "panel_tags": { "enabled": true, "auto": true, "style": "paren_lower", "font": "Times New Roman", "bold": true },
  "panels": [
    { "panel_id": "a", "kind": "opju_graph", "source_opju": "./figA.opju", "graph_name": "Graph1", "row": 0 },
    { "panel_id": "b", "kind": "opju_graph", "source_opju": "./figB.opju", "graph_index": 0, "row": 0 },
    { "panel_id": "c", "kind": "inline_chart_grammar", "row": 1, "spec": { "mode": "xy_fit_and_band", "title": "PanelC", "x": [1, 2, 3, 4], "y": [2.1, 3.9, 6.2, 8.1] } },
    { "panel_id": "d", "kind": "image", "source_image": "./micrograph.png", "row": 1 }
  ]
}
```

---

<a id="prompts"></a>

## Ready-to-Use Prompts (Copy for Your AI Agent)

> **For installed AI agents & users**: When handling any workflow below, follow the matching prompt's sequence, field contracts, and self-check loop directly (do not skip validation or bypass safety guards). Users can replace `[...]` placeholders and paste the prompt directly to any agent.

### 1. New Figure From Raw Data (`CSV / XLSX` · `propose` / `extract-style`)

```text
Use origin-sci-pipeline to generate a publication-ready editable Origin project (.opju) and high-resolution print figures directly from my data table.
- Data file: [CSV / XLSX path + X/Y/error/group column notes]
- Style reference: [Optional: lab .otpu/.oth/.opju path, or a style_preset such as style_arial_clean / style_electrochem]
- Journal width: [e.g. nature_single_89mm / nature_double_183mm / acs_single_3.25in / presentation_4_3]
- Output directory: [New output directory]

First verify the environment with doctor (if first run) and run propose <data_file> -o task.json to inspect the table, list a "Plot Plan Checklist" (chart mode, X/Y/error column pairing, units/scales, palette/typography, target column width), then refine task.json and render while strictly following these 5 rules:
1. Faithful data, zero silent edits: Use raw headers as-is; never alter raw values, force log scales unasked, or plot *_SD / *_SE error columns as extra series; never invent peak labels, significance stars, or callouts unsupported by the data.
2. Style reuse with matched proportions: If a lab template or reference .opju is provided, run extract-style first to export style_preset.json / paper_style.json (preserving plot_area_ratio, margins_pct, and stroke_ratios); otherwise apply the chosen style_preset + journal_spec without loading unused discipline packs.
3. Exact axis types & crisp typography: Enforce axis_kind="quantitative" on numeric axes (preventing tilted categorical ticks) and align horizontal text cleanly; set export.crop="page" (or tight_in_page + trim_pad_px=24) with fixed_layer_scale=true and lock_legend_pt=true so narrow panels and legends never shrink fonts automatically.
4. Overwrite safety & validate-first: Write to a new or protected-safe directory and never pass --overwrite over hand-edited files without explicit approval; run validate task.json cleanly before run task.json --auto-heal 2.
5. Visual QA & native delivery check: Inspect _qa_previews/*_preview.jpg and visual_report in quality_audit.json (text-only agents read visual_report.spatial_digest) to verify zero legend collision, text overlap/overflow, or tick crowding; iterate task.json (up to 2–3 rounds) if needed, and deliver final .opju, 300/600 DPI TIFF/PDF, and Source_Data.xlsx only when execution_mode=="origin_native".
```

### 2. Strict 1:1 Reference Figure Replication

```text
Use origin-sci-pipeline to replicate my reference figure strictly 1:1.
- Reference figure: [Reference image path]
- Data file: [Data file path and curve/group mapping]
- Output directory: [New output directory]

First inspect the reference image and list a "Visible Element Inventory" (chart type, axis limits/ticks, colors, exact text, aspect ratio), then write task.json and render while strictly following these 5 rules:
1. Zero hallucination, no extra annotations: Draw only elements visible in the reference figure. Do not add unrequested peak/plane labels, guide lines, arrows, titles, (a)/(b) tags, or legend frames, and strip default template placeholder annotations.
2. Flush geometry, never floating: Bars, stick/PDF reference lines, shaded fills, and stacked subpanels must sit flush against baselines or axes—lock explicit axis limits (preventing auto-padding gaps), set gap_mm=0 with shared axes for seamless stacks, and avoid default floating bands.
3. Level text & clean alignment: Enforce axis_kind="quantitative" on numeric axes (no tilted categorical ticks); keep in-plot labels 0° horizontal (except Y-axis titles) aligned to a shared baseline or column; avoid angled leader arrows and preserve spacing so auto-avoidance never skews labels.
4. Physical font & canvas fidelity: Lock journal_spec or width_mm/height_mm to match the reference aspect ratio with export.crop="page"; specify font_family, font_weight, and axis_title_pt / tick_label_pt / legend_pt / callout_pt explicitly in style_overrides (callout_pt >= largest in-plot annotation), and enable fixed_layer_scale=true and lock_legend_pt=true.
5. Image-to-image verification loop: Validate before running, then compare _qa_previews/*_preview.jpg against the reference image item by item (flush baseline/axes, level aligned text, zero extra annotations, matched font/stroke ratios). Fix task.json and rerun (up to 2–3 rounds) until matched before delivering the final .opju and high-DPI print figures.
```

### 3. Audit & Safely Update Existing `.opju` (`audit-opju` · `update_existing` / D1–D6 Local Edits)

```text
Use origin-sci-pipeline to audit and safely update my existing Origin project (.opju / .opj).
- Source project: [.opju / .opj path, or note if reading the currently saved active Origin window]
- Edit goal: [Path A: refresh data (CSV/XLSX path + Book/Sheet/column mapping); or Path B: local D1–D6 edits to curves/solid bars/legend/dual-Y or dual-X axes, or cross-graph style copy]
- Output / workspace dir: [New output directory or isolated --workspace path]

Run a read-only triage first, present a "Project Health & Edit Plan", and route cleanly to data refresh (update_existing) or targeted styling (D1–D6 edit workspace) while strictly following these 5 rules:
1. Triage first, never blindly redraw: Run audit-opju <path> (and inspect-opju as needed) to check the 5 triage states (native_clean / manual_preserve / surgical_update / safe_redraw / open_error). Stop and report immediately on manual_preserve or open_error—never rebuild from scratch or overwrite silently.
2. Copy-first, zero source mutation: Run all changes inside a fresh output directory or isolated --workspace copy while keeping the source .opju read-only; use inspect-project --from-active-origin for an active Origin window (ask to save first if unsaved). Keep writeback.enabled=false by default and never write back without explicit approval and expected_sha256 verification.
3. Data refresh guards for formulas & locks: Scaffold via init-template update_existing --from <old.opju> --data <new_table> -o task.json with formula_policy="protect" and recalc.policy="auto_only" to protect formula and locked columns; keep rescale="preserve" and clipping="warn" (clipping="error" if writeback is enabled), and report out-of-range values before switching to fit_affected.
4. Planned & expected-checked local edits (D1–D6): For curves, solid bars, legends, primary/secondary axes (XB/YL/YR/XT), or selective style copy (--copy-from-ref), follow inspect-project → preview-graph → plan-edit (with --base-revision and expected values) → apply-edit strictly; use #010101 instead of #000000 for pure black, and stop cleanly on guarded errors such as ERR_PLOT_GRADIENT_FILL.
5. Reopen verification & undoable delivery: Verify the reopened disk diff, formula/lock integrity, and before/after highlight previews (or _qa_previews) after editing; use undo-edit immediately if anything regresses, and deliver only after confirming source SHA-256 is unchanged and execution_mode=="origin_native".
```

### 4. Template Reuse, Cross-OPJU Composition & PowerPoint Export (`render_template` · `compose_figure`)

```text
Use origin-sci-pipeline to apply my Origin template or compose multiple .opju projects/images into a publication-ready multi-panel figure.
- Template or panel sources: [.otpu / .oth path, or source .opju paths (with graph names/indices) and image paths]
- Data file (for template reuse): [CSV / XLSX path + column mapping; omit for pure composition]
- Layout & slide requirements: [e.g. nature_double_183mm, 2×2/3×3 grid, Times New Roman (a)–(d) or Arial A–D, optional PPT export]
- Output directory: [New output directory]

First inspect local templates or source .opju graph pages read-only (list-templates / inspect / inspect-opju), list the "Panel Slot, Sizing & Alignment Plan", then build config and render while strictly following these 5 rules:
1. Read-only reuse, zero UFF pollution: Scaffold templates via init-template render_template --from <template|theme> --data <table_csv> -o task.json with preserve_template_style=true and verify_reopen=true; copy source .opju files into an isolated sandbox before composing onto a native LayoutPage, and never run template_saveas or changeUFF.
2. Live-linked panels & EMF-free compositing: Keep every composed .opju panel live-linked and double-click editable, with export.layout_backend="auto" (EMF-free direct raster compositing that avoids Origin LayoutPage EMF hatching, legend drift, and X-axis shifts).
3. Plot-frame alignment & unified panel tags: Lock journal_spec and canvas (width_mm / height_mm / margin_mm / gap_mm), enable layout.align_mode="plot_frame" to align heterogeneous panel frame heights and column left edges, and keep panel_tags typography uniform across all panels.
4. Post-GUI round-trip & 1:1 layout sync: After hand-tuning a composed .opju in Origin GUI, run export-compose <tuned.opju> -o <out.tif> --dpi 300 for lossless 1:1 re-export; propagate that exact layout to sibling figures with sync-layout --from <ref.opju> --to <target.opju> -o <synced.opju> --export-tif auto (adding --panel-map when panel names differ).
5. QA verification & direct PowerPoint delivery: Validate before running, verify _qa_previews and exported TIFF/PDF dimensions, 300/600 DPI, 24-bit RGB LZW, and clean alignment; export slides via export-ppt <composed.opju> -o <slides.pptx> --prefer-layout (default editable origin_ole, or --ppt-mode image_300dpi, with optional --insert-into <deck.pptx> --slide <N>).
```

### 5. Staged Batch Rendering & Paper-Wide Audit (`run-batch` · `--stage` · `deploy` / `rollback` · `audit-paper`)

```text
Use origin-sci-pipeline to run this batch of figures using the strict "stage sample -> inspect 1:1 diff -> atomic deploy / rollback -> paper-wide audit" workflow.
- Batch inputs: [Data directory, multiple task.json paths, or batch_manifest.json]
- Shared spec: [journal_spec and optional paper_style.json / paper_manifest.json]
- Target output_dir & batch_id: [Target output_dir and batch_id, e.g. r1]

First summarize the "Batch & Shared Style Manifest", validate every config, and stage 3 sample figures before touching the live delivery folder, strictly following these 5 rules:
1. Single style source & full pre-validation: Share one journal_spec and paper_style.json across the batch (extract via extract-style --paper-style-out paper_style.json if matching a lab template); run validate on every config before starting Origin.
2. Shared-session staging, zero live writes: Stage 3 representative figures first—or run run-batch --manifest <manifest.json> --stage --batch-id <r1> --continue-on-error—inside one shared Origin session into _staging/<batch_id>/ without touching live files.
3. 1:1 diff review & protection guard: Review _qa_previews/*_preview.jpg, _diff_1to1.jpg, and visual_report (or spatial_digest) in staging; if live files trigger ERR_TARGET_EXISTS_PROTECTED due to manual edits, stop and report instead of passing --overwrite unasked.
4. Atomic promote & lossless rollback: Run deploy <output_dir> --batch-id <r1> only after staged QA passes (automatically creating _backups/<batch_id>/); if any issue appears, run rollback <output_dir> --batch-id <r1> to restore losslessly while preserving post-deploy GUI edits.
5. Paper-wide final consistency audit: Register delivered figures in paper_manifest.json and run read-only audit-paper paper_manifest.json to verify column widths, fonts, stroke widths, shared-sample colors/markers/line styles, and data SHA-256 hashes before sign-off.
```

---

<a id="capabilities"></a>

## Capabilities (v9.7.0)

<p align="center">
  <img src="assets/compose_and_style.svg" alt="OriginSci v9.4 five-layer style precedence and cross-OPJU LayoutPage composition flow" width="100%" />
</p>

### 1. Three Workflows & Overwrite Protection

- **New figures from raw tables**: Reads `CSV / XLSX` without loading any of the 6 discipline packs. When matching a lab template, `extract-style` copies `plot_area_ratio`, `margins_pct`, and `stroke_ratios` into a portable JSON profile.
- **Updating existing `.opju` files**: `audit-opju` classifies projects into `native_clean`, `manual_preserve`, `surgical_update`, `safe_redraw`, or `open_error`. `update_existing` replaces data inside a copy while protecting formula columns and locked operations.
- **Template reuse & cross-OPJU composition**: `render_template` applies `.otpu` / `.oth` templates. `compose_figure` copies source `.opju` files into an isolated temp folder and appends them with `doc -a` onto a native `LayoutPage`. Source files remain untouched, and composed panels stay live-linked (`oc_type_id == 18`). Starting in v9.7.0, headless COM raster export defaults to **EMF-free direct panel compositing** (`export.layout_backend: "auto"`, eliminating Origin 2024 `LayoutPage` EMF replay hatching, legend drift, and XB downward shifts) while keeping `.opju` live-linked; adds **plot-frame alignment** (`layout.align_mode: "plot_frame"` for equal plot-frame heights & column left-frame alignment across heterogeneous panels), `fixed_layer_scale`, `lock_legend_pt`, `legend_grid_align`, multi-baseline deconvolution (`baseline_ref`), `--clean-delivery`, plus post-GUI hand-edit round-trip CLI **`export-compose`** and **`sync-layout`**.
- **Safe delivery & batch staging**: [`origin_project_io.py`](./skills/origin-sci-pipeline/scripts/origin_project_io.py) guards target directories with `SHA-256` hashes and OS file locks. Fresh or unmodified output folders write directly; hand-edited targets stop with `ERR_TARGET_EXISTS_PROTECTED`. For batch jobs, stage 3 sample figures via `run --stage --batch-id`, review `_diff_1to1.jpg`, promote with `deploy`, or restore via `rollback` from `_backups`.

### 2. Style Precedence, Layout Solving & Paper-Wide Audit

- **Five-layer style resolution**: [`origin_theme.py`](./skills/origin-sci-pipeline/scripts/origin_theme.py) merges styles in order (`UNIFIED_SPEC < preset < paper_style < journal_spec < style_overrides`) and records field-level `_provenance` so you can trace where every font size or color came from.
- **Data-aware legend placement & native primitives**: [`layout_solver.py`](./skills/origin-sci-pipeline/scripts/layout_solver.py) picks the cleanest corner based on plotted data and promotes crowded panels to `interior_top`. Multi-panel edges align on integer logical units. OriginPro 2024 live runs cover two-step native data labels, semi-transparent XPS area fills with peak callouts, single-layer 3D pies, and EIS equivalent-circuit vector macros.
- **Paper-wide consistency audit (`audit-paper`)**: Register figures for a manuscript in `paper_manifest.json` and run without launching Origin or editing any project:
  ```powershell
  python -B skills/origin-sci-pipeline/scripts/run_pipeline.py audit-paper paper_manifest.json
  ```
  It checks journal column width, font family/sizes, line widths, shared-sample colors/line styles/markers, and config/data `SHA-256` hashes, reporting source drift, ambiguous names, and affected figure IDs in structured JSON. Config entries require declared data hashes; binary `.opju` entries require a hash-bound read-only page snapshot, and this audit does not replace native Origin reopen verification. Staged samples still follow `run --stage --batch-id` → `deploy` / `rollback` with manual-edit protection intact.

### 3. Smart Proposals (`propose`), Spatial Digest, Visual Scorecard & Auto-Heal

- **One-command starter config (`propose` Golden Path)**: Run `propose table.csv -o task.json` (also wired to `inspect table.csv --suggest` and MCP `inspect_data(suggest=True)`) on real messy CSV/Excel tables. It auto-pairs `*_SD` / `*_SE` error columns instead of plotting them as extra curves, splits mismatched physical Y units into dual-Y or 2-panel layouts, matches all 13 discipline presets, applies pure-line defaults for dense curves and tick rotation for long categories, and lists every assumption transparently under `assumptions` and `alternatives` without altering raw values or forcing log scales. Text-only and domestic agents (WorkBuddy, DSH, DeepSeek) only need `doctor` → `propose data.csv -o task.json` → `run task.json`.
- **Same-session draft auto-heal (`--auto-heal 2`)**: `run task.json --auto-heal 2` renders a 120 DPI PNG draft inside one shared Origin COM session, tries up to 2 allowlisted layout/style patches when visual defects appear, and writes the final `.opju` and print deliverables once converged. The CLI flag overrides `auto_heal` in config (default `2`; `0` skips drafts). It applies to declarative grammar modes and aliases; extension scripts, `update_existing`, and templates are not replayed. Offline runs check Matplotlib previews only. MCP exposes `render_plot(auto_heal=2)`.
- **Five-dimension scorecard, `spatial_digest` & hard gates**: Every render runs `audit_rendered_deliverables` and writes `visual_report` into `quality_audit.json` (`layout`, `legend`, `typography`, `data_utilization`, `palette` subscores, a compact **<=12-line plain-text `spatial_digest`**, and top 3 actions). `spatial_digest` summarizes plot-area coverage, four-edge margins, legend coordinates & cleanest empty corner, tick-crowding ratio, and concrete JSON patches so text-only agents can inspect and refine figure geometry without multimodal vision. Each subscore starts at 100 (`-40` per visual error, `-15` per warning, floor `0`; total score is the average).
  - **Blocking checks**: Transparent or framed legend covering data (`ERR_VISUAL_LEGEND_COLLISION`), text core overlap `> 20%` (`ERR_VISUAL_TEXT_OVERLAP`), text outside frame/page (`ERR_VISUAL_TEXT_OVERFLOW`), shrunk plot area (`ERR_VISUAL_PLOT_AREA_TOO_SMALL`), and severe unrotated X-tick overlap (`ERR_VISUAL_TICK_OVERLAP`).
  - **Warnings & manual advisories**: White-background contrast `< 1.8` or pairwise panel $\Delta E_{76} < 12$ triggers palette warnings; tick crowding is estimated from physical font width; data spanning `< 20%` of axis range or positive data spanning 3+ decades on a linear axis only advises manual review without altering scientific data or axis scales.
  - **Monotonic rollback protection**: `auto_heal_history` logs every round and ranks candidates by `(visual errors, warnings, -score)`. Only strict improvements are accepted; ties or regressions roll back and move to the next candidate hint. Final deliverables are re-audited, and `export.trim_pad_px: 24` adds uniform padding under `tight_in_page`. Scores reflect checked visual evidence only and do not replace scientific review or final visual inspection.
- **Shared-session batch rendering (`run-batch`)**: `run-batch cfg1.json cfg2.json` or `run-batch --manifest batch.json` renders multiple figures inside one shared headless Origin COM session, avoiding repeated cold starts. Supports `--continue-on-error` and `--stage --batch-id`, returning per-figure `visual_report` summaries and session reuse stats.
- **Opt-in external VLM critic (`--visual-critic`)**: Disabled by default (zero network or subprocess calls). Opt in with one-word presets `doubao`, `qwen`, `glm`, `gemini`, `openai_compat`, or local `cmd:<adapter>` (endpoint, model, and API key read from environment variables only with automatic redaction); sends only a compressed JPEG preview (`<=960 px`, `<=180 KB`) and `visual_report`, with all returned patches filtered through the same allowlist and non-regression rollback gate.
- **Controlled extensions, PowerPoint OLE & local edits**: Low-level LabTalk tweaks require `--allow-origin-extension`; [`origin_extension.py`](./skills/origin-sci-pipeline/scripts/origin_extension.py) enforces file `SHA-256`, a 17-property allowlist, or isolated `python -I -S` patch generation. For talks and defenses, run `export-ppt <file.opju> -o <slides.pptx>` (or MCP `export_ppt`) to embed native double-click-editable `Origin95.Graph` OLE objects into PowerPoint slides. Headless COM sessions include a Win32 owned-PID modal dialog watchdog that catches blocking popups without touching existing user Origin windows. For targeted edits on existing `.opju` files or an active Origin window, use [`origin_edit_engine.py`](./skills/origin-sci-pipeline/scripts/origin_edit_engine.py) (D1–D6) or the optional MCP adapter (see [Local Edits & MCP](#edit-workspace)).

### 4. Modes & Module Layout

The original v9.4.0 archive shipped 44 modes; current source adds 8 more (including native electronic band & Band+PDOS `band_structure`). Run `list-modes` to inspect what your installation supports.

- **Mode inventory**: `35` canonical grammar modes + `63` shorthand/subtype aliases = `98` grammar route keys; combined with `17` native and domain workflows, there are `52` canonical modes and `115` CLI `mode` entries (`band`, `km`, `volcano`, `radar`, etc. work directly in `init-template`, `validate`, and `run`).
- **4-layer acyclic modules**: Splits out zero-discipline table I/O [`tabular_core.py`](./skills/origin-sci-pipeline/scripts/tabular_core.py), [`layout_solver.py`](./skills/origin-sci-pipeline/scripts/layout_solver.py), [`origin_project_io.py`](./skills/origin-sci-pipeline/scripts/origin_project_io.py), [`origin_extension.py`](./skills/origin-sci-pipeline/scripts/origin_extension.py), and [`native_workflows.py`](./skills/origin-sci-pipeline/scripts/native_workflows.py) / [`domain_workflows.py`](./skills/origin-sci-pipeline/scripts/domain_workflows.py). Running `doctor`, `validate`, `compose_figure`, `render_template`, or `update_existing` loads `0/6` discipline packs.

---

<a id="discipline-styles"></a>

## Discipline Style Presets

Set `"style_preset": "style_electrochem"` in your config to switch palettes, fonts, and line weights. Chart type stays controlled by `mode` (for example, `dual_x_optical_spectrum`). Run `list-modes` to list all `style_presets`.

The previews below were rendered in OriginPro 2024 with synthetic data. Click any image to view full size.

<table>
<tr>
<td width="50%" align="center">
<strong>Electrochemistry · Cyclic Voltammetry at 3 Scan Rates</strong><br/>
<a href="./assets/gallery/disciplines/electrochem.png">
<img src="./assets/gallery/disciplines/electrochem.png" alt="Electrochemistry cyclic voltammetry preset"/>
</a><br/>
<code>style_electrochem</code>
</td>
<td width="50%" align="center">
<strong>Spectroscopy · Normalized Raman (Before / After)</strong><br/>
<a href="./assets/gallery/disciplines/spectroscopy.png">
<img src="./assets/gallery/disciplines/spectroscopy.png" alt="Spectroscopy normalized Raman preset"/>
</a><br/>
<code>style_spectroscopy</code>
</td>
</tr>
<tr>
<td width="50%" align="center">
<strong>Mechanics · Alloy Stress–Strain Curves</strong><br/>
<a href="./assets/gallery/disciplines/mechanics.png">
<img src="./assets/gallery/disciplines/mechanics.png" alt="Mechanics stress strain preset"/>
</a><br/>
<code>style_mechanics</code>
</td>
<td width="50%" align="center">
<strong>Photonics · Dual-X Wavelength &amp; Photon Energy</strong><br/>
<a href="./assets/gallery/disciplines/photonics.png">
<img src="./assets/gallery/disciplines/photonics.png" alt="Photonics dual-X spectrum preset"/>
</a><br/>
<code>style_photonics</code>
</td>
</tr>
<tr>
<td width="50%" align="center">
<strong>Ecology · Seasonal Leaf Area Index</strong><br/>
<a href="./assets/gallery/disciplines/ecology.png">
<img src="./assets/gallery/disciplines/ecology.png" alt="Ecology seasonal LAI preset"/>
</a><br/>
<code>style_ecology</code>
</td>
<td width="50%" align="center">
<strong>Pharmacology · 4PL Dose–Response &amp; IC₅₀</strong><br/>
<a href="./assets/gallery/disciplines/pharmacology.png">
<img src="./assets/gallery/disciplines/pharmacology.png" alt="Pharmacology 4PL IC50 preset"/>
</a><br/>
<code>style_pharmacology</code>
</td>
</tr>
<tr>
<td width="50%" align="center">
<strong>Geoscience · 3-Track Well Logs on Shared Depth</strong><br/>
<a href="./assets/gallery/disciplines/geoscience.png">
<img src="./assets/gallery/disciplines/geoscience.png" alt="Geoscience 3-track depth log preset"/>
</a><br/>
<code>style_geoscience</code>
</td>
<td width="50%" align="center">
<strong>Machine Learning · Parity &amp; Residuals</strong><br/>
<a href="./assets/gallery/disciplines/machine_learning.png">
<img src="./assets/gallery/disciplines/machine_learning.png" alt="Machine learning parity and residual preset"/>
</a><br/>
<code>style_machine_learning</code>
</td>
</tr>
<tr>
<td width="50%" align="center">
<strong>Biomedicine · Group Distributions &amp; Significance</strong><br/>
<a href="./assets/gallery/disciplines/biomedicine.png">
<img src="./assets/gallery/disciplines/biomedicine.png" alt="Biomedicine grouped distribution preset"/>
</a><br/>
<code>style_biomedicine</code>
</td>
<td width="50%" align="center">
<strong>AI Classification · ROC Curves</strong><br/>
<a href="./assets/gallery/disciplines/ai_classification.png">
<img src="./assets/gallery/disciplines/ai_classification.png" alt="AI classification ROC preset"/>
</a><br/>
<code>style_ai_classification</code>
</td>
</tr>
<tr>
<td width="50%" align="center">
<strong>Environmental Science · Seasonal Pollutant Heatmap</strong><br/>
<a href="./assets/gallery/disciplines/environment.png">
<img src="./assets/gallery/disciplines/environment.png" alt="Environment seasonal heatmap preset"/>
</a><br/>
<code>style_environment</code>
</td>
<td width="50%" align="center">
<strong>Chemical Engineering · Ternary Phase Diagram</strong><br/>
<a href="./assets/gallery/disciplines/chemical_engineering.png">
<img src="./assets/gallery/disciplines/chemical_engineering.png" alt="Chemical engineering ternary diagram preset"/>
</a><br/>
<code>style_chemical_engineering</code>
</td>
</tr>
<tr>
<td colspan="2" align="center">
<strong>Semiconductor · Transfer &amp; Output Characteristics</strong><br/>
<a href="./assets/gallery/disciplines/semiconductor.png">
<img src="./assets/gallery/disciplines/semiconductor.png" alt="Semiconductor transfer and output preset" width="78%"/>
</a><br/>
<code>style_semiconductor</code>
</td>
</tr>
</table>

The ROC example compares two synthetic classifiers. The paired semiconductor plots use a single long-channel NMOS model ($V_{\mathrm{th}} = 0.5\text{ V}$) with a shared drain-current scale.

Cyclic voltammetry curves connect points in scan order so the reverse sweep stays intact. Each Raman curve is normalized by its own peak intensity. Machine learning residuals show predicted minus reference values, with the blue band marking $\pm 1.96$ sample standard deviations around zero.

Run [examples/discipline_gallery.py](./examples/discipline_gallery.py) from the repo root with Python 3.10+ using a fresh output directory each time. The first command generates and validates all 13 configs; the second requires Windows, OriginPro, and `originpro` to export two editable projects and TIFFs:

```powershell
python -B examples/discipline_gallery.py --out ./demo_configs
python -B examples/discipline_gallery.py --out ./demo_native --only electrochem geoscience --render
```

Drop `--only electrochem geoscience` to render all 13 figures. Afterward, verify exported previews against the README assets:

```powershell
python -B examples/discipline_gallery.py --out ./demo_native --only electrochem geoscience --check-previews
```

---

<a id="gallery"></a>

## Live-Rendered Gallery (13 Showcase Plates, 101 Subfigures)

All 13 synthetic plates were rendered in headless OriginPro 2024 and grouped into two font conventions: **Times New Roman (bold lowercase `(a), (b), ...`, Plates 1–5, 8–9)** and **Arial (bold uppercase `A, B, ...`, Plates 6–7, 10–13)**.

Twelve plates were assembled via `compose_figure` on Origin `LayoutPage` with frame-aligned slots (`margin = 1.2 mm`, `gap = 1.6 / 2.0 mm`; showcase plates composite high-resolution rendered tiles for repo size, while setting `build_opju: true` on any subfigure outputs a curve-editable native `.opju` project), plus one `model_sensitivity` 2×2 native shared-legend audit plate. Plates 8–11 (36 subfigures, including 7 newer modes such as 4D surfaces and L-shape linked views) were produced by OpenCode (`opencode-go/deepseek-v4.1-flash`) through OriginSci MCP (`v0.2.0`) via `validate_plot_config` and `render_plot`; Plates 12–13 (18 subfigures) showcase modern sans-serif CS / LLM / Systems aesthetics (open-L axes, subtle dashed gridlines, borderless flat bars, 5-seed synthetic Student-*t* 95% CI bands, shaded ROC gain, and translucent radars). All plates pass visual collision audits.

| Plate | Font & Tag Style | Grid & Size (mm) | Topics |
| :--- | :--- | :---: | :--- |
| [Plate 1 · Characterization &amp; Spectroscopy](#hero) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 128.5` | XPS/Raman deconvolution, XRD/FTIR waterfalls, BET, particle size, EPR, TGA, conductivity (top of page) |
| [Plate 2 · Electrochemistry &amp; Operando 2D](#plate-2) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 119.4` | Rate capability, pulse relaxation, Ragone, Bode, Nyquist, DRT, Q–V, dQ/dV, operando 2D + voltage |
| [Plate 3 · Stats, Bars &amp; Heatmaps](#plate-3) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 128.1` | Gradient bars, stacked bars, box + jitter, 95% CI regression, dual-Y, correlation heatmap, ANOVA, 4PL IC<sub>50</sub> |
| [Plate 4 · Catalysis, Optics &amp; Physics](#plate-4) | Times New Roman Bold · `(a)–(f)` | `2×3` · `183.0 × 89.4` | Free-energy steps, <sup>1</sup>H NMR, ternary phase diagram, UV-Vis/PL dual-X, 2D quiver field, ROC |
| [Plate 5 · Multi-Model Deconvolution Audit](#plate-5) | Times New Roman Bold · `(a)–(d)` | `2×2` · shared legend | `model_sensitivity` 4-model parallel fit with `CEN_BOUND` / `AUDIT PASS` / `HIGH_NRMSE` flags |
| [Plate 8 · Open-L, 4D DRT &amp; Electrochem](#plate-8) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 136.5` | 4D DRT surface, L-shape operando XRD, open-L Bode, GITT inset, dual-Y cycling, Arrhenius dual-X, 100% SEI bars, EIS dumbbell, ORR steps |
| [Plate 9 · Open-L, Catalysis &amp; Spectroscopy](#plate-9) | Times New Roman Bold · `(a)–(i)` | `3×3` · `183.0 × 139.7` | Ternary catalyst phase, MLIP-DFT L-shape KDE, 2D PES contour, SEIRAS ridge, alloy convex hull, solid <sup>13</sup>C NMR, UV-Vis dual-X, broken-axis TAS, PCE bars |
| [Plate 6 · Biomedicine, AI4S &amp; Geo](#plate-6) | Arial Bold · A–F | `2×3` · `183.0 × 89.7` | Kaplan–Meier + risk table, violin KDE, volcano, ablation forest, 6-axis radar, 3-track depth log |
| [Plate 7 · Ultrafast Physics &amp; Font Comparison](#plate-7) | Arial Bold · A–D | `2×2` · `183.0 × 124.1` | Broken-axis TAS, polar radiation pattern, plus Arial counterparts of Nyquist and dual-Y bars |
| [Plate 10 · AI4S Open-L, Flow &amp; Attribution](#plate-10) | Arial Bold · A–I | `3×3` · `183.0 × 137.4` | 2D PDE quiver, 4D Pareto bubble, strong-scaling residuals, confusion matrix, shaded PR curves, SHAP lollipop, ablation forest, translucent radar, borderless stacked bars |
| [Plate 11 · Biomed &amp; Climate Open-L Set](#plate-11) | Arial Bold · A–I | `3×3` · `183.0 × 130.9` | 3-arm KM + risk table, 4PL IC<sub>50</sub>, single-cell violin, bar-dot significance, volcano, Bland-Altman, CTD 3-track, monsoon polar, SSP warming bands |
| [Plate 12 · CS / LLM Modern Sans-Serif](#plate-12) | Arial Bold · A–I | `3×3` · `183.0 × 141.7` | LLM loss + 95% CI, Scaling Law fit, borderless grouped bars, shaded ROC, CKA heatmap, hyperparameter 2D contour, serving-latency violin, quantization dumbbell, 6-axis radar |
| [Plate 13 · Systems, RL &amp; Algorithms Modern Set](#plate-13) | Arial Bold · A–I | `3×3` · `183.0 × 143.2` | Throughput–P99 inset, 100% borderless step breakdown, multi-seed RL CI bands, ANN 4D Pareto bubble, compiler speedup forest, embedding L-shape KDE, GPU box+jitter, broken-X RPC tail, activation ridge |
| [Featured Demo · Native Band + PDOS](#demo-band-pdos) | Arial · `1×2` coupled | `1×2` · `183.0 × 96.0` | `band_structure` non-uniform `Γ–X–W–K\|U–L–Γ` ticks, `K\|U` path break, spin polarization, `E_g = 1.52 eV` direct gap &amp; shared-energy orbital PDOS |

### Times New Roman Plates (`style_publication_minimal` · bold `(a), (b), ...`)

> Plate 1 (`(a)–(i)`) is shown at the [top of this page](#hero); the remaining 6 Times New Roman plates follow below.

<a id="plate-2"></a>

#### Plate 2 · Electrochemical Kinetics &amp; Operando 2D Fields
<sub>Frame-aligned <code>3×3</code> grid · <code>183.0 × 119.4 mm</code> · Times New Roman Bold <code>(a)–(i)</code></sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_electrochem.jpg" alt="Times New Roman electrochemistry and operando 2D 9-panel composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: (a) 0.1C–10C rate discharge · (b) 1C–50C pulse alignment &amp; polarization split · (c) Ragone log–log plot<br/><strong>Row 2</strong>: (d) Bode dual impedance (|Z| &amp; -Phase) · (e) 1:1 Nyquist + high-frequency inset · (f) 2D DRT map<br/><strong>Row 3</strong>: (g) Galvanostatic Q–V curves · (h) Differential capacity dQ/dV redox peaks · (i) Operando 2D map synced with voltage</sub>
</p>

<a id="plate-3"></a>

#### Plate 3 · Statistics, Bar/Line Combos &amp; Heatmaps
<sub>Frame-aligned <code>3×3</code> grid · <code>183.0 × 128.1 mm</code> · Times New Roman Bold <code>(a)–(i)</code></sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_stats_bars.jpg" alt="Times New Roman statistical grammar, bar charts, regression and heatmap composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: (a) Gradient bar chart + SD &amp; labels · (b) Stacked absolute bars · (c) 100% normalized stacked bars<br/><strong>Row 2</strong>: (d) Boxplot + symmetric jitter (Okabe-Ito) · (e) Linear regression + 95% CI · (f) Dual-Y stacked bars + trend<br/><strong>Row 3</strong>: (g) Pearson correlation heatmap · (h) ANOVA / Tukey bar-dot significance · (i) 4PL IC<sub>50</sub> dose–response</sub>
</p>

<a id="plate-4"></a>

#### Plate 4 · Catalysis, Dual-X Optics, 2D Vector Field &amp; ROC
<sub>Frame-aligned <code>2×3</code> grid · <code>183.0 × 89.4 mm</code> · Times New Roman Bold <code>(a)–(f)</code></sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_chem_optics_physics.jpg" alt="Times New Roman chemistry, optics, fluid physics and ROC composite plate (a)-(f)" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: (a) Catalytic free-energy steps · (b) <sup>1</sup>H NMR inverted chemical shift &amp; integrals · (c) Native ternary phase diagram<br/><strong>Row 2</strong>: (d) UV-Vis/PL wavelength–energy dual-X (<code>1239.84/x</code> eV) · (e) 2D vortex quiver + <code>viridis</code> · (f) Multi-model ROC</sub>
</p>

<a id="plate-5"></a>

#### Plate 5 · Multi-Model Deconvolution Sensitivity Audit (`mode: "model_sensitivity"`)
<sub>Native <code>2×2</code> shared single-row legend &amp; shared outer axes · Times New Roman Bold <code>(a)–(d)</code></sub>

<p align="center">
  <img src="assets/gallery/demo_model_sensitivity.jpg" alt="Times New Roman 2x2 multi-model XPS deconvolution sensitivity audit plate (a)-(d)" width="78%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: (a) Model M1 (tight bounds · <code>CEN_BOUND</code>) · (b) Model M2 (anchored optimum · <code>AUDIT PASS</code>)<br/><strong>Row 2</strong>: (c) Model M3 (shifted split · <code>CEN_BOUND</code>) · (d) Model M4 (3-peak underfit · <code>HIGH_NRMSE</code>)</sub>
</p>

<a id="plate-8"></a>

#### Plate 8 · Open-L Axes, 4D DRT &amp; Electrochemistry (OpenCode MCP)
<sub>Frame-aligned <code>3×3</code> grid · <code>183.0 × 136.5 mm</code> · Times New Roman Bold <code>(a)–(i)</code> (6 open-L panels)</sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_electrochem_4d_lshape.jpg" alt="Times New Roman open L-axis, 4D DRT surface, L-shape operando XRD and electrochemistry 9-panel composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: (a) 4D DRT projected surface (<code>surface_4d_colormap</code>) · (b) L-shape operando XRD-voltage (<code>lshape_operando_triple</code>) · (c) Open-L EIS Bode (<code>bode_dual_panel</code>)<br/><strong>Row 2</strong>: (d) Open-L GITT pulse + zoom inset (<code>curve_with_inset</code>) · (e) Dual-Y cycling capacity &amp; CE% (<code>dual_y_combo</code>) · (f) Arrhenius dual-X fit (<code>xy_fit_and_band</code>)<br/><strong>Row 3</strong>: (g) Open-L 100% SEI stacked bars (<code>bar_stacked_100pct</code>) · (h) Open-L EIS dumbbell plot (<code>dumbbell_slope_plot</code>) · (i) Open-L ORR free-energy steps (<code>free_energy_diagram</code>)</sub>
</p>

<a id="plate-9"></a>

#### Plate 9 · Open-L Axes, Catalysis Phase, Convex Hull &amp; Spectroscopy (OpenCode MCP)
<sub>Frame-aligned <code>3×3</code> grid · <code>183.0 × 139.7 mm</code> · Times New Roman Bold <code>(a)–(i)</code> (5 open-L panels)</sub>

<p align="center">
  <img src="assets/gallery/composite_tnr_catalysis_mlip_4d.jpg" alt="Times New Roman ternary phase diagram, MLIP L-shape KDE, 2D PES contour and open L-axis spectroscopy 9-panel composite plate (a)-(i)" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: (a) Ternary catalyst activity diagram (<code>ternary_diagram</code>) · (b) MLIP–DFT L-shape marginal KDE (<code>marginal_joint_lshape</code>) · (c) 2D PES <code>magma</code> contour (<code>contour_pseudocolor_2d</code>)<br/><strong>Row 2</strong>: (d) Open-L SEIRAS CO* ridge evolution (<code>ridge_joyplot</code>) · (e) Open-L binary alloy convex hull (<code>chart_grammar</code>) · (f) Open-L solid-state <sup>13</sup>C MAS NMR (<code>nmr_spectrum</code>)<br/><strong>Row 3</strong>: (g) UV-Vis/PL dual-X photon energy (<code>dual_x_optical_spectrum</code>) · (h) Open-L broken-axis ultrafast TAS (<code>broken_axis_plot</code>) · (i) Open-L perovskite PCE gradient bars (<code>bar_grouped_gradient</code>)</sub>
</p>

### Arial Plates (`style_arial_clean` · bold `A, B, ...`)

<a id="plate-6"></a>

#### Plate 6 · Clinical Survival, Biomedicine, ML &amp; Multi-Track Profiles
<sub>Frame-aligned <code>2×3</code> grid · <code>183.0 × 89.7 mm</code> · Arial Bold <code>A–F</code></sub>

<p align="center">
  <img src="assets/gallery/composite_arial_biomed_ml.jpg" alt="Arial biomedical, omics, ML and earth science composite plate A-F" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: A. Kaplan–Meier survival + aligned risk table · B. Violin KDE + Okabe-Ito significance · C. Differential expression volcano<br/><strong>Row 2</strong>: D. Ablation forest plot (95% CI) · E. 6-axis model benchmark radar · F. 3-track water-column / well-log depth profile</sub>
</p>

<a id="plate-7"></a>

#### Plate 7 · Ultrafast Optics, Polar Radiation &amp; TNR/Arial Pairing
<sub>Frame-aligned <code>2×2</code> grid · <code>183.0 × 124.1 mm</code> · Arial Bold <code>A–D</code> (C and D reuse the same source data as Plate 2 (e) and Plate 3 (f))</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_physics_electrochem.jpg" alt="Arial ultrafast physics, polar optics and electrochemistry composite plate A-D" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: A. Broken-axis transient absorption kinetics · B. Native 0–360° polar radiation pattern<br/><strong>Row 2</strong>: C. 1:1 Nyquist + inset (Arial preset) · D. Dual-Y stacked bars + trend (Arial preset)</sub>
</p>

<a id="plate-10"></a>

#### Plate 10 · AI4S Open-L Axes, Flow Fields &amp; Attribution (Modern Sans-Serif Polish)
<sub>Frame-aligned <code>3×3</code> grid · <code>183.0 × 137.4 mm</code> · Arial Bold <code>A–I</code> (open-L axes + subtle dashed grids + borderless flat stacked bars)</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_ai4s_4d_lshape.jpg" alt="Arial 2D PDE quiver flow, open L-axis 4D Pareto bubble, confusion matrix and SHAP attribution 9-panel composite plate A-I" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: A. 2D PDE vorticity &amp; quiver field (<code>vector_quiver_field</code>) · B. Open-L 4D Pareto bubbles (<code>bubble_4d_scatter</code>) · C. Open-L strong-scaling residuals (<code>parity_residual_plot</code>)<br/><strong>Row 2</strong>: D. 5×5 polymorph confusion matrix (<code>matrix_heatmap</code>) · E. Open-L multi-model PR curves (<code>roc_pr_curve</code>) · F. Open-L bidirectional SHAP lollipop (<code>dumbbell_slope_plot</code>)<br/><strong>Row 3</strong>: G. Open-L ablation forest (<code>forest_ablation_plot</code>) · H. 6-axis capability radar (<code>polar_radar_plot</code>) · I. Open-L inference latency stacked bars (<code>bar_stacked</code>)</sub>
</p>

<a id="plate-11"></a>

#### Plate 11 · Survival, Immunology &amp; Climate Open-L Set (OpenCode MCP)
<sub>Frame-aligned <code>3×3</code> grid · <code>183.0 × 130.9 mm</code> · Arial Bold <code>A–I</code> (7 open-L panels)</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_biomed_climate_4d.jpg" alt="Arial open L-axis Kaplan-Meier survival, 4PL IC50, single-cell violin, volcano, CTD multitrack and SSP warming bands 9-panel composite plate A-I" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: A. Open-L 3-arm survival + risk table (<code>kaplan_meier_plot</code>) · B. Open-L 4PL IC<sub>50</sub> (<code>dose_response_4pl</code>) · C. Open-L single-cell violin (<code>stat_violin_raincloud</code>)<br/><strong>Row 2</strong>: D. Open-L biomarker bar-dot significance (<code>stat_bar_dot_sig</code>) · E. Open-L gene volcano (<code>volcano_plot</code>) · F. Open-L Bland-Altman agreement (<code>chart_grammar</code>)<br/><strong>Row 3</strong>: G. Ocean CTD 3-track depth profile (<code>multi_track_profile</code>) · H. Monsoon wind polar pattern (<code>polar_radar_plot</code>) · I. Open-L SSP warming uncertainty bands (<code>chart_grammar</code>)</sub>
</p>

<a id="plate-12"></a>

#### Plate 12 · CS / LLM / Deep Learning Modern Style (NeurIPS / ICLR Aesthetic · OriginPro 2024 Live Renders)
<sub>Frame-aligned <code>3×3</code> grid · <code>183.0 × 141.7 mm</code> · Arial Bold <code>A–I</code> (open-L axes + subtle dashed gridlines + borderless flat bars + 95% CI &amp; shaded ROC gain; showcase plates composite rendered figures for repo size—set <code>build_opju: true</code> per figure for curve-editable `.opju` projects)</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_cs_neurips.jpg" alt="Arial modern NeurIPS/ICLR CS and LLM 9-panel composite plate A-I" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: A. LLM pretraining loss + 95% CI bands (<code>chart_grammar</code>) · B. Compute-optimal Scaling Law fit + 95% CI (<code>xy_fit_and_band</code>) · C. Borderless multi-benchmark grouped bars (<code>bar_grouped_gradient</code>)<br/><strong>Row 2</strong>: D. Hallucination ROC + shaded gain &amp; cutoff (<code>roc_pr_curve</code>) · E. Layer-wise CKA similarity heatmap (<code>matrix_heatmap</code>) · F. Hyperparameter 2D contour (<code>contour_pseudocolor_2d</code>)<br/><strong>Row 3</strong>: G. Serving engine latency violin + significance (<code>stat_violin_raincloud</code>) · H. Quantization FP16→INT4 dumbbell (<code>dumbbell_slope_plot</code>) · I. Six-axis LLM capability radar (<code>polar_radar_plot</code>)</sub>
</p>

<a id="plate-13"></a>

#### Plate 13 · Systems, Reinforcement Learning &amp; Algorithms Modern Style (OSDI / SIGCOMM / ICML Aesthetic · OriginPro 2024 Live Renders)
<sub>Frame-aligned <code>3×3</code> grid · <code>183.0 × 143.2 mm</code> · Arial Bold <code>A–I</code> (open-L axes + subtle dashed gridlines + borderless 100% stacked bars + knee inset &amp; L-shape KDE; set <code>build_opju: true</code> per figure for curve-editable `.opju` projects)</sub>

<p align="center">
  <img src="assets/gallery/composite_arial_cs_systems.jpg" alt="Arial modern OSDI/SIGCOMM systems, RL and algorithms 9-panel composite plate A-I" width="96%" />
</p>
<p align="center">
  <sub><strong>Row 1</strong>: A. Serving throughput–P99 latency knee + zoom inset (<code>curve_with_inset</code>) · B. Distributed 100% step breakdown (<code>bar_stacked_100pct</code>) · C. Multi-seed RL returns + 95% CI bands (<code>chart_grammar</code>)<br/><strong>Row 2</strong>: D. Vector search ANN 4D Pareto bubble (<code>bubble_4d_scatter</code>) · E. Compiler &amp; kernel pass speedup forest (<code>forest_ablation_plot</code>) · F. Embedding clusters L-shape marginal KDE (<code>marginal_joint_lshape</code>)<br/><strong>Row 3</strong>: G. Cross-GPU decode throughput box+jitter (<code>stat_distribution</code>) · H. Broken-X RPC tail exceedance (<code>broken_axis_plot</code>) · I. Transformer layer activation ridge evolution (<code>ridge_joyplot</code>)</sub>
</p>

<a id="demo-band-pdos"></a>

#### Featured Demo · Native Electronic Band Structure &amp; Coupled Orbital PDOS (`band_structure` · OriginPro 2024 Live `.opju` Render)
<sub><code>1×2</code> shared energy axis (<code>width_ratios: [2.05, 1.0]</code> · <code>183.0 × 96.0 mm</code> · Arial · reproducible via <a href="./examples/demo_band_structure_pdos.py"><code>examples/demo_band_structure_pdos.py</code></a>)</sub>

<p align="center">
  <img src="assets/gallery/demo_band_structure_pdos.jpg" alt="OriginPro 2024 native band_structure spin-polarized electronic bands with K|U break, direct bandgap Eg = 1.52 eV, and coupled orbital PDOS" width="88%" />
</p>
<p align="center">
  <sub><strong>Left panel (Bands)</strong>: Non-uniform high-symmetry k-path <code>Γ–X–W–K|U–L–Γ</code> with vertical dividers · bridge-free <code>K|U</code> discontinuity (<code>break_before_rows</code>) · <code>Spin ↑ / ↓</code> groups · explicit VBM/CBM &amp; direct gap <code>E<sub>g</sub> = 1.52 eV</code> at <code>L</code> · Fermi level guide at <code>0 eV</code><br/><strong>Right panel (Coupled PDOS)</strong>: Shared <code>E − E<sub>F</sub> (eV)</code> axis · translucent <code>Total / d / p / s</code> orbital fills strictly vanishing across the bandgap · every curve, tick, and label remains natively editable in <code>.opju</code></sub>
</p>

<details>
<summary><strong>Expand: All 52 Modes, 6 Optional Discipline Packs &amp; 9 Journal Width Specs</strong></summary>

### 35 Declarative Grammar Modes (`chart_grammar`)
- **Core & Combos**: `chart_grammar`, `xy_fit_and_band`, `bar_grouped_gradient`, `bar_stacked`, `bar_stacked_100pct`, `dual_y_combo`, `curve_with_inset`, `broken_axis_plot`, `dual_x_optical_spectrum`, `parity_residual_plot`
- **Statistics, Omics & ML**: `stat_distribution`, `stat_bar_dot_sig`, `stat_violin_raincloud`, `volcano_plot`, `dose_response_4pl`, `kaplan_meier_plot`, `roc_pr_curve`, `forest_ablation_plot`, `dumbbell_slope_plot`
- **4D, L-Shape & Non-Cartesian**: `surface_4d_colormap`, `marginal_joint_lshape`, `lshape_operando_triple`, `ridge_joyplot`, `bubble_4d_scatter`, `contour_pseudocolor_2d`, `matrix_heatmap`, `vector_quiver_field`, `ternary_diagram`, `polar_radar_plot` (aliases `polar_plot` / `radar_plot`), `multi_track_profile`
- **Spectroscopy, Condensed Matter & Physical Chemistry**: `band_structure` (aliases `band` / `bands` / `band_dos` / `band_pdos`; native non-uniform high-symmetry k-point ticks, spin-polarized groups, `X|U` path breaks, explicit bandgap highlight, and coupled right-hand PDOS), `bode_dual_panel`, `electrochem_kinetics` (subtypes `pulse_align` / `galvanostatic_dqdv` / `ragone`), `free_energy_diagram`, `nmr_spectrum`

### 17 Native Project & Domain Workflows
- **Zero-discipline native workflows (3)**: `render_template`, `update_existing`, `compose_figure`
- **Optional instrument & electrochemistry pipelines (14)**: `raw_preview`, `deconvolve`, `batch_deconvolve`, `replot_deconv`, `model_sensitivity`, `waterfall`, `xy_trend`, `nyquist`, `neware_galvanostatic`, `bet_porosity`, `conductivity`, `particle_size`, `epr_spectrum`, `composite_figure`

### 6 Lazy-Loaded Discipline Packs (`list-packs`)
`materials_electrochem` · `biomed_omics` · `chem_catalysis` · `physics_optics_mech` · `geo_env` · `ml_ai4s`

### 9 Journal Physical Specs ([`journal_specs.json`](./skills/origin-sci-pipeline/presets/journal_specs.json))

> Note: Gallery plates pair **Times New Roman with bold `(a), (b), (c)`** and **Arial with bold `A, B, C`**; the table below lists the raw defaults defined in `journal_specs.json`.

| `journal_spec` | Target Spec | Width × Height (mm) | Title / Tick / Legend (pt) | Default Tags |
| :--- | :--- | :---: | :---: | :---: |
| `presentation_4_3` | Default 4:3 slides | `264.2 × 198.1` | `28 / 24 / 22` | a, b, c |
| `nature_single_89mm` | Nature single column | `89.0 × 66.8` | `8.0 / 7.0 / 6.5` | a, b, c |
| `nature_double_183mm` | Nature double column | `183.0 × 122.0` | `8.5 / 7.5 / 7.0` | a, b, c |
| `science_single_55mm` | Science single column | `55.0 × 44.0` | `7.5 / 6.5 / 6.0` | A, B, C |
| `science_double_184mm` | Science double column | `184.0 × 124.0` | `8.5 / 7.5 / 7.0` | A, B, C |
| `cell_single_85mm` | Cell single column | `85.0 × 64.0` | `8.0 / 7.0 / 6.5` | A, B, C |
| `cell_double_174mm` | Cell double column | `174.0 × 118.0` | `8.5 / 7.5 / 7.0` | A, B, C |
| `acs_single_3.25in` | ACS single column (3.25 in) | `82.6 × 61.9` | `8.5 / 7.5 / 7.0` | a, b, c |
| `ieee_single_3.5in` | IEEE single column (3.50 in) | `88.9 × 66.7` | `8.5 / 7.5 / 7.0` | (a), (b), (c) |

Reproduce Plates 1–7 locally with `python .\examples\generate_synthetic_gallery.py --part all`. Reproduce Plates 8–11 (36 subfigures) with `python .\examples\gallery_part7_v95_new_modes.py --reuse-session`, Plates 12–13 (18 modern CS/Systems subfigures) with `python .\examples\gallery_part8_cs_modern.py --reuse-session`, and assemble all 13 composite plates (101 subfigures) with `python .\examples\gallery_part6_v90_composites.py --reuse-session`.

</details>

---

<a id="compatibility"></a>

## OriginPro Version Support (2021–2026+ First-Class)

[`origin_compat.py`](./skills/origin-sci-pipeline/scripts/origin_compat.py) treats **OriginPro 2021–2026+** as first-class (`full_native`) and ships a 5-second local 6-probe self-check (`save_opju`, `origin_c_bridge`, `com_text_overline`, `theme_gradient`, `layout_compose`, `export_lzw_tiff_pdf`). Running it once caches your machine's verified capability profile under `%LOCALAPPDATA%\OriginSci\live_profile_v1.json` (including automatic `needs_com_text_shield` detection) so future runs skip guesswork:

```powershell
# 5-second local live self-check (never closes open Origin64.exe windows; --report writes an anonymized JSON with zero user paths)
powershell -ExecutionPolicy Bypass -File .\skills\origin-sci-pipeline\scripts\invoke_sciorigin.ps1 doctor --live --report .\origin_compat_report.json
```

| OriginPro Release | Support Level | Project Format | Notes |
| :--- | :--- | :---: | :--- |
| **OriginPro 2021–2026+ (`9.8–10.3+`)** | **First-class (`full_native`)** | `.opju` | `2024 (10.1)` is live-verified end-to-end; run `doctor --live` once on any 2021–2026+ build to upgrade locally to `live_verified` (2023+ redirects `.opj` saves to `.opju`) |
| **No Origin (`--skip-origin`)** | **Cross-platform offline** | None (+ repro config) | Exports 300 DPI PNG previews, `_qa_previews`, `Source_Data.xlsx`, and `*_repro_config.json` on macOS/Linux/cloud to rebuild `.opju` back on Windows |

<details>
<summary><strong>Legacy Origin compatibility note (2018–2020b / 9.0–2017, best-effort fallback)</strong></summary>

- **OriginPro 2018–2020b (`9.5–9.75` · `compat_native`)**: Legacy `OriginExt` COM compatibility remains intact (`.opju`/`.opj`, automatic `.otp` template fallback; best-effort without per-release live CI).
- **Origin 9.0–2017 (`9.0–9.4` · `legacy_opj`)**: Legacy `win32com` export to `.opj` with Pillow export fallback remains intact; `.opju`, `.otpu`, and native `compose_figure` require Origin 2018+ (2021+ recommended).

</details>

---

<a id="structure"></a>

## Repository Layout

```text
origin-sci-pipeline/
├── plugin.json                                     # Plugin manifest (v9.7.5)
├── pyproject.toml                                  # Optional MCP CLI package (uvx originsci-mcp serve|init|doctor)
├── README.md                                       # Chinese documentation (default landing page)
├── README_EN.md                                    # English documentation
├── integrations/originsci_mcp/                     # Optional MCP adapter (v0.4.0 · 18 tools · stdio & Streamable HTTP · default persistent worker)
├── assets/
│   ├── hero_banner.jpg                             # Top hero banner (v9.7 Swiss editorial monograph)
│   ├── hero_banner.svg                             # Vector hero banner (v9.4)
│   ├── logo.svg                                    # Vector logo
│   ├── workflow_banner.svg                         # Three entry paths, staging sandbox, and visual QA flow
│   ├── compose_and_style.svg                       # Five-layer style precedence and cross-OPJU composition flow
│   └── gallery/                                    # OriginPro 2024 live synthetic plates (11 plates + disciplines/ 13 preset figures)
└── skills/origin-sci-pipeline/                     # Standalone skill tree (31 Python modules · 4-layer acyclic DAG)
    ├── SKILL.md                                    # Cross-agent skill instructions & 5-step SOP
    ├── presets/                                    # Base styles, 13 discipline presets, journal specs & chart catalog
    └── scripts/                                    # 4-layer DAG (L0 base -> L1 geometry/I-O -> L2 engines -> L3 workflows)
        ├── invoke_sciorigin.ps1                    # Windows launcher (Conda/Origin bundled Python discovery, doctor --live, propose, UTF-8, -B, no silent fallback)
        ├── run_pipeline.py                         # [L3] CLI entrypoint (doctor/propose/inspect/extract-style/audit-opju/audit-paper/validate/run/run-batch/deploy/rollback)
        ├── native_workflows.py                     # [L3] Declarative plotting, render_template, update_existing, and compose_figure
        ├── domain_workflows.py                     # [L3] 14 optional characterization/spectroscopy/electrochemistry workflows
        ├── chart_grammar.py                        # [L2] 35 declarative chart compilers and mode/alias routing
        ├── validator.py                            # [L2] Data contracts, audit_rendered_deliverables, visual_report, and audit-paper
        ├── plotter.py                              # [L2] Offline Matplotlib preview renderer
        ├── origin_extension.py                     # [L2] Controlled L3 extension sandbox (SHA-256 lock, 17-property allowlist, python -I -S)
        ├── origin_builder.py                       # [L2] Origin session lifecycle (incl. shared session), print exports & native primitives
        ├── origin_edit_engine.py                   # [L2] Copy-first .opju edit workspace engine (D1–D6 curves/bars/legends/dual-Y/X, active window snapshot & style copy)
        ├── origin_domain_builders.py               # [L2] 12 procedural characterization/electrochemistry builders
        ├── origin_native_ops.py                    # [L2] render_template, update_existing, compose_figure, export_ppt OLE & L3 extension application
        ├── origin_renderer.py                      # [L2] Native Origin renderer for ChartSpec and panel legends/layouts
        ├── layout_solver.py                        # [L1] Multi-panel plot-area solver, integer LU quantization & axis unit formatting
        ├── origin_project_io.py                    # [L1] PE folder isolation, formula/lock-safe copy updates & read-only reopen snapshots
        ├── parsers.py / fitting.py / stat_engine.py / electrochem_transforms.py   # [L1] Optional parsing, fitting, stats & transforms
        ├── origin_compat.py                        # [L0] Zero-dependency doctor, 6-probe live verification, local profile cache, version fallbacks & Origin C bridge
        ├── origin_theme.py                         # [L0] L0–L4 style resolution, contrast/ΔE76 color checks & export contracts
        ├── tabular_core.py                         # [L0] Zero-discipline table reader, header sniffer, strict booleans & SHA-256 helpers
        ├── curve_models.py / excel_exporter.py     # [L0] 9 regression CI band models & Source_Data.xlsx writer
        └── packs/                                  # [L0 registry + L1 6 lazy-loaded discipline packs]
```

The repo root also includes `install_skill.ps1`, `package_skill_zip.py`, `examples/discipline_gallery.py`, `examples/generate_synthetic_gallery.py`, `examples/paper_gallery.py`, and `LICENSE`. Vector badge artwork lives at [assets/logo.svg](assets/logo.svg).

---

<a id="edit-workspace"></a>

## Copy-First .opju Edit Workspace (D1–D6), PowerPoint OLE & Optional MCP Adapter

When you already have an `.opju` file (or a saved project open in Origin) and only want to tweak curves, solid bars, dual-Y/X axes, or copy styles across graphs, use the copy-first edit workspace. Importing into `--workspace` copies the source into revision `r0` (source file and active Origin window stay read-only). Each `apply-edit` mutates a staged copy, reopens the saved file from disk, diffs every page/layer/binding/formula/lock, and renders localized before/after previews. `undo-edit` switches back to the verified parent revision.

- **D1 Curves** (ungrouped, solid-color, unlocked 2D `line` / `scatter` / `line_symbol`): `line_color` (`#RRGGBB`; rejects `#000000` with `#010101` hint to avoid Origin index-0 remapping), `line_width_pt` (0.25–20 pt), `line_style` (`solid|dash|dot|dash_dot`), `symbol_color` (`#RRGGBB`), `symbol_size_pt` (1–48 pt).
- **D2 Legends** (single live, non-rotated, left/top-aligned 2D legend without inline font overrides; suffix `-legend`): `position_preset` (`top_right|top_left|bottom_right|bottom_left`), `anchor_page_pct` (`[x_pct, y_pct]`), `font_size_pt` (4–72 pt).
- **D3 & D6 Axes & Titles (incl. Dual-Y `YR` / Dual-X `XT`)** (unlinked linear / `log10` 2D axes; suffix `-axis-x` / `-axis-y`): supports primary `XB`/`YL` as well as independent right/top `YR`/`XT` `limits` (`[lo, hi]`), `title_text`, and `title_font_size_pt` (4–72 pt).
- **D4 Selective Style Copy** (`plan-edit --copy-from-ref` / MCP `plan_edit(..., copy_from=...)`): Copies compatible curve, bar, legend, or axis title font styles across pages or inspected workspaces under the same root, explicitly excluding data, `limits`, and `title_text`.
- **D5 Solid-Fill Bar / Column Plots** (non-gradient 2D `bar` / `column`): supports `fill_color`, `border_color`, `border_width_pt`, and cross-bar style copy; gradient bars are rejected cleanly with `ERR_PLOT_GRADIENT_FILL`.
- **Active Origin Window Snapshot & PowerPoint OLE Export**: `inspect-project --from-active-origin` (MCP `inspect_project(from_active_origin=True)`) reads the active saved Origin window via COM without mutating or closing it (`ERR_ACTIVE_ORIGIN_UNSAVED` if unsaved); `export-ppt <file.opju> -o <slides.pptx>` (MCP `export_ppt`) embeds live double-click-editable `Origin95.Graph` OLE objects into PowerPoint slides.

```powershell
# 1. Inspect project into workspace r0 (or pass --from-active-origin to snapshot the open saved Origin window)
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py inspect-project "D:\Data\Figure.opju" --workspace "D:\Work\ws1"
# 2. Export page preview (page ref comes from inspect-project)
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py preview-graph --workspace "D:\Work\ws1" --revision r0 --page w<8hex>-r0-g1
# 3. Build a revision-bound edit plan (supports D1–D6 edits and --copy-from-ref style copy)
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py plan-edit --workspace "D:\Work\ws1" --base-revision r0 --target w<8hex>-r0-g1-l1-p2 --changes '[{\"property\":\"line_color\",\"expected\":\"#FF0000\",\"value\":\"#174A83\"}]'
# 4. Apply plan (staged copy -> native Origin edit -> reopen from disk -> diff & audit -> commit r1)
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py apply-edit --workspace "D:\Work\ws1" --plan-id pl-<16 hex> --request-id req-001
# 5. Undo to verified parent revision while keeping history intact
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py undo-edit --workspace "D:\Work\ws1" --expect-current r1 --request-id undo-001
# 6. Export .opju graph pages as live editable PowerPoint OLE objects (--pages filter, --aspect 16:9|4:3)
python -B skills\origin-sci-pipeline\scripts\run_pipeline.py export-ppt "D:\Data\Figure.opju" -o "D:\Work\Slides.pptx"
```

For MCP clients (Claude Desktop, Cursor, VS Code, Cline), install and configure via `uvx --from . originsci-mcp init` / `doctor` / `serve` (see [`integrations/originsci_mcp/README.md`](integrations/originsci_mcp/README.md), `v0.4.0`). It exposes **18 constrained tools**: 13 plotting, batch, compose & audit tools (`list_plot_catalog`, `inspect_data`, `propose_plot`, `extract_style`, `scaffold_plot_config`, `validate_plot_config`, `render_plot`, `render_batch`, `audit_opju`, `audit_paper`, `export_ppt`, `export_compose`, `sync_layout`) and 5 `.opju` editing tools (`inspect_project`, `preview_graph`, `plan_edit`, `apply_edit`, `undo_edit`).

`v0.3.0` enables the idle-auto-shutdown persistent native worker by default (`ORIGINSCI_MCP_PERSISTENT_WORKER=1`) with a cross-process COM lock yield doorbell (~0.25s handover to CLI or another MCP process), and adds `--transport streamable-http` (mandatory Bearer auth for non-loopback binds). Standard CLI usage requires no `mcp` package. Sample builders live at `examples\build_edit_samples.py`, and regression tests live at `tests/originsci_edit/run_edit_tests.py`, `tests/test_v96_phase1.py`, and `tests/test_v96_phase2.py`.

---

## License

Released under the MIT License.
