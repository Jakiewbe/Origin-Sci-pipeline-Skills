# OriginSci MCP adapter (optional, v0.4.0)

Standalone loopback MCP stdio / Streamable HTTP server that exposes **18 high-level tools** covering **from-scratch & batch scientific plotting**,
**style extraction**, **legacy project & manuscript auditing**, **EMF-free compose re-export & layout sync**, **PowerPoint OLE export**, and **interactive `.opju` editing** to MCP clients
(OpenCode, Hermes, Claude Desktop/Code, Cursor, Codex, Antigravity).
It is an **optional adapter**: the ordinary CLI (`skills/origin-sci-pipeline/scripts/run_pipeline.py`) works without
`mcp` installed, and the adapter never imports `originpro` or touches OriginPro COM directly — every native step runs
in a lazily spawned persistent Origin worker (default ON, auto-restarts on fault, stderr logged to
`<WORKSPACE_ROOT>/_mcp_logs/worker.log`) or a short-lived CLI child process launched with the scientific Python.

## Tools (18)

### Plotting, Batch, Compose, Auditing & Export Tools (13)

| Tool | Inputs | Returns / limits | Lock |
| --- | --- | --- | :---: |
| `list_plot_catalog` | optional `query`, `include_templates`, `include_doctor` | Supported `chart_grammar`/domain modes, `journal_specs`, optional sanitized local templates/themes/palettes, and optional static OriginPro `doctor` summary (zero `Origin64.exe` spawn). | Lock-free |
| `inspect_data` | `data_path` (relative to authorized input root), optional `suggest` | Columns, row count, column types/bounds, sample rows, and units for CSV/TSV/Excel/XY/instrument files. | Lock-free |
| `propose_plot` | `data_path` (relative to input root), optional `journal_spec`, `style_preset`, `sheet` | Smart publication-ready starter proposal: auto-pairs `*_SD`/`*_SE`/`*_err`, splits incompatible units into dual-Y or 2 panels, infers discipline style, and emits portable `starter_config` ready for `render_plot`. | Lock-free |
| `scaffold_plot_config` | `mode` (default `chart_grammar`), optional `data_path`, `data_contract` | Clean starter `config` JSON dict with `data_path` pre-wired (forbidden keys omitted). | Lock-free |
| `validate_plot_config` | `config` dict, optional `journal_spec` | Dry-run contract & schema validation without launching OriginPro; returns structured `error_code`, `field_path`, `valid_values`, and `fix_hint`. Accepts `_styles/<style_id>/*.json` from `extract_style`. | Lock-free |
| `render_plot` | `config` dict, optional `job_id`, `journal_spec`, `skip_origin`, `include_preview`, `auto_heal` | Copy-first isolated execution under workspace `_plots/<job_id>/` (duplicate `job_id` rejected with `ERR_JOB_EXISTS`). Returns `plot_job_id`, `opju_rel`, `figures`, `quality_audit`, `visual_report`, `spatial_digest`, and attached QA preview image. | Native lock when `skip_origin=False` |
| `render_batch` | `configs` (1..16 config dicts), optional `batch_id`, `journal_spec`, `skip_origin`, `auto_heal`, `continue_on_error` | Executes up to 16 sanitized configs in one shared OriginPro session under `_plots/<batch_id>/item_XX/`, returning explicit `total`, `succeeded`, `failed`, `not_run` counts and per-item `opju_rel` / `previews_rel`. | Native lock when `skip_origin=False` |
| `extract_style` | `source_paths` (1..8 relative `.otpu`/`.otp`/`.oth`/`.pal`/`.opju`), optional `style_id`, `journal_spec`, `graph`, `skip_origin` | Extracts portable `style_preset.json` & `paper_style.json` under workspace `_styles/<style_id>/` and returns `_styles/...` relative refs directly usable in `render_plot`. | Native lock unless offline-only or `skip_origin=True` |
| `audit_opju` | `target_path` (relative `.opju`/`.opj` file or directory), optional `skip_origin`, `strict` | Read-only triage & health audit (`native_clean`, `manual_preserve`, `surgical_update`, `safe_redraw`, `open_error`) plus 300 DPI RGB LZW TIFF checks. | Native lock when `skip_origin=False` |
| `audit_paper` | `manifest_path` (relative `paper_manifest.json` under input root) | Read-only cross-figure consistency audit (fonts, sizes, column width, SHA-256 drift, canonical sample identity) with strict preflight path confinement on every referenced file. | Lock-free |
| `export_ppt` | `project_path` **or** `plot_job_id` **or** `workspace_id` (+ optional `revision`), optional `pages`, `slide_size`, `template_path`, `export_id` | Copy-first export of OriginPro graph/layout pages into a `.pptx` deck as native editable OLE objects (`CopyPage(name, 4)` + `PasteSpecial(10)`). Writes to `_exports/<export_id>/` and verifies `ppt/embeddings/oleObject*.bin`. | Native lock |
| `export_compose` | `project_path` **or** `plot_job_id` **or** `workspace_id` (+ optional `revision`), optional `layout_name`, `format`, `dpi`, `crop`, `width_mm`, `tag_size_pt`, `include_preview`, `export_id` | Read-only EMF-free WYSIWYG re-exporter for live-linked `compose_figure` `.opju` projects (preserves GUI edits). Writes `.tif`/`.png` under `_exports/<export_id>/` and attaches QA preview when requested. | Native lock |
| `sync_layout` | `reference_*` & `target_*` (`project_path`/`plot_job_id`/`workspace_id`), optional `panel_map`, `sync_tags`, `tag_size_pt`, `export_tif`, `dpi`, `crop`, `export_id` | Copy-first 1:1 LayoutPage geometry & tag synchronizer from reference compose `.opju` to target compose `.opju`. Always writes a fresh synced `.opju` under `_exports/<export_id>/` (never overwrites sources). | Native lock |

### Interactive `.opju` Editing Tools (5) — Copy-First Revisions & Undo

| Tool | Inputs | Returns / limits | Lock |
| --- | --- | --- | :---: |
| `inspect_project` | `project_path` **or** `plot_job_id` **or** `from_active_origin=True` (saved live OriginPro GUI window) **or** existing `workspace_id`, optional `workspace_id` | Copy-first snapshot into revision `r0`: pages, curves & solid-fill bars (`objects`), layer legends (`legends`), layer X/Y/dual-Y/dual-X axes and `XB`/`YL`/`XT`/`YR` titles (`axes`), data bindings, editable flags, and preview refs. | Native lock on cold `r0`; lock-free on warm read |
| `preview_graph` | `workspace_id`, `revision`, `page_ref` | Stored full-page thumbnail (`<=960 px` QA JPEG) as an MCP image block plus `preview_rel`. | Lock-free |
| `plan_edit` | `workspace_id`, `base_revision`, `target_ref`, plus either `changes` (`[{property, expected, value}]`) or `copy_from` | Validated plan: target binding, old/new values, predicted linked objects, rejection reasons, `plan_id`. Writes no project file. | Lock-free |
| `apply_edit` | `workspace_id`, `plan_id`, `request_id` | Runs the native edit on a staged copy, reopens it read-only from disk, diffs every page/layer/curve/legend/axis, commits new revision + receipt, and returns compact `current_refs`. | Native lock |
| `undo_edit` | `workspace_id`, `expect_current_revision`, `request_id` | Repoints the current revision to the verified parent, returning updated `current_refs`. Idempotent per `request_id`. | Native lock |

## Quick Install & Zero-Friction Setup

Requires Windows + a scientific Python that imports `originpro` for OriginPro COM automation. Keep the lightweight
MCP adapter isolated via `uvx` or a dedicated `mcp_venv`:

```powershell
# Option A: zero-venv launch with uvx (from repository root)
uvx --from . originsci-mcp init --input-root "D:\LabData" --save --format uvx
uvx --from . originsci-mcp doctor

# Option B: editable install in a dedicated venv (keeps scientific Python untouched)
<python> -m venv mcp_venv
mcp_venv\Scripts\python.exe -m pip install -e .
mcp_venv\Scripts\originsci-mcp.exe init --input-root "D:\LabData" --save

# Option C: Streamable HTTP transport (for macOS/Linux/WSL clients via SSH port forwarding)
uvx --from . originsci-mcp serve --transport streamable-http --host 127.0.0.1 --port 8765 --auth-token "<SECRET>"
uvx --from . originsci-mcp init --format http
```

`originsci-mcp init --save` auto-discovers your `originpro` scientific Python (Conda, venv, or Origin bundled Python),
writes defaults to `%LOCALAPPDATA%\OriginSci\mcp_env.json`, and prints ready-to-paste client configs for Claude Desktop,
Cursor, Codex, OpenCode, and Antigravity without modifying global client files.

## Environment variables

Explicit environment variables always take precedence over `%LOCALAPPDATA%\OriginSci\mcp_env.json`:

| Variable | Meaning |
| --- | --- |
| `ORIGINSCI_MCP_INPUT_ROOT` | One or more `;`-separated authorized input directories (read-only inputs). |
| `ORIGINSCI_MCP_WORKSPACE_ROOT` | Directory owning `_plots/`, `_styles/`, edit workspaces, and `_mcp_logs/`. |
| `ORIGINSCI_PYTHON` | Scientific interpreter with `originpro` (falls back to `SCIORIGIN_PYTHON`, then `mcp_env.json`, then adapter Python). |
| `ORIGINSCI_MCP_LOCK_WAIT_S` | Optional wait in seconds for the single native-operation lock (default `0` -> immediate `ERR_MCP_BUSY`). |
| `ORIGINSCI_MCP_PERSISTENT_WORKER` | Defaults to `1` (lazily spawns one shared headless OriginPro COM worker with stderr logged to `_mcp_logs/worker.log` and auto-exits cleanly on fault). Set to `0` to force short-lived subprocesses. |
| `ORIGINSCI_MCP_WORKER_IDLE_S` | Idle timeout in seconds before the persistent worker calls `op.exit()` and shuts down cleanly (default `120`). |
| `SCIORIGIN_MODAL_WATCHDOG` | Defaults to `1`: monitors only newly spawned owned `Origin64.exe` PIDs for blocking Win32 modal dialogs (`#32770`) and fails fast with `ERR_ORIGIN_MODAL_BLOCKED` without touching pre-existing user Origin processes. Set to `0` to disable. |

## Security limits

- Only structured fields are accepted; unknown/extra arguments are rejected with `ERR_UNKNOWN_FIELD`.
- Plotting configs disallow `origin_extension`, `writeback`, `delivery`, and `visual_critic` (`ERR_FORBIDDEN_CONFIG_KEY`),
  force outputs into fresh `ws_root/_plots/<job_id>/` or `ws_root/_styles/<style_id>/`, and validate every input path.
- `audit_paper` pre-validates every file reference inside `paper_manifest.json` (`paper_style`, `figures[*].source`,
  `snapshot`, `data_sha256`, and nested config data paths) against authorized input roots before invoking the CLI.
- Input paths must be relative, without `..`, drive letters, leading slashes, or symlink/junction components.
- Tool payloads relativize or drop host-absolute paths; protocol bytes use stdout exclusively; diagnostics go to stderr
  and `<WORKSPACE_ROOT>/_mcp_logs/{calls.jsonl,worker.log}`.

## Protocol test client

```powershell
$env:ORIGINSCI_MCP_PYTHON = '<MCP_VENV>\Scripts\python.exe'
$env:ORIGINSCI_PYTHON = '<SCIENCE_PYTHON_WITH_ORIGINPRO>'
<science_python> -B tests\originsci_edit\run_edit_tests.py --suite protocol
```
