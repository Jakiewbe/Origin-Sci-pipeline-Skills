# OriginSci MCP adapter (optional, v0.2.0)

Standalone loopback MCP stdio server that exposes **10 tools** covering both **from-scratch scientific plotting**
and **interactive `.opju` editing** to MCP clients (OpenCode, Hermes, Claude Code, or any MCP client).
It is an **optional adapter**: the ordinary CLI (`skills/origin-sci-pipeline/scripts/run_pipeline.py`) works without
`mcp` installed, and the adapter never imports `originpro` or touches OriginPro COM itself — every native step runs
in a short-lived CLI child process launched with the configured scientific Python interpreter.

## Tools (10)

### Plotting Tools (5) — From-Scratch & Template Workflows

| Tool | Inputs | Returns / limits | Lock |
| --- | --- | --- | :---: |
| `list_plot_catalog` | optional `query`, `include_templates` | Supported `chart_grammar`/domain modes, `journal_specs`, and optional sanitized local Origin User Files templates/themes/palettes (host paths stripped). | Lock-free |
| `inspect_data` | `data_path` (relative to authorized input root), optional `suggest` | Columns, row count, column types/bounds, sample rows, and units for CSV/TSV/Excel/XY/instrument files. With `suggest=True`, returns the upgraded `propose` payload (auto-paired `y_err_col`, incompatible-unit dual-Y / multi-panel splitting, `journal_spec`, `assumptions`, `alternatives`, and portable `starter_config`). | Lock-free |
| `scaffold_plot_config` | `mode` (default `chart_grammar`), optional `data_path`, `data_contract` | Clean starter `config` JSON dict with `data_path` pre-wired (forbidden keys omitted). | Lock-free |
| `validate_plot_config` | `config` dict, optional `journal_spec` | Dry-run contract & schema validation without launching OriginPro; returns structured `error_code`, `field_path`, `valid_values` suggestions, and `fix_hint` on errors. | Lock-free |
| `render_plot` | `config` dict, optional `job_id`, `journal_spec`, `skip_origin`, `include_preview`, `auto_heal` | Copy-first isolated execution under workspace `_plots/<job_id>/` (duplicate `job_id` rejected with `ERR_JOB_EXISTS`). Returns `plot_job_id`, `opju_rel`, `figures`, `quality_audit`, `visual_report`, top-level + text-summary `spatial_digest` (for blind/text-only MCP clients), and attached QA preview image. | Native lock when `skip_origin=False` |

### Interactive `.opju` Editing Tools (5) — Copy-First Revisions & Undo

| Tool | Inputs | Returns / limits | Lock |
| --- | --- | --- | :---: |
| `inspect_project` | `project_path` (relative to input root) **or** `plot_job_id` (from `render_plot`) **or** existing `workspace_id`, optional `workspace_id` | Copy-first snapshot into revision `r0`: pages, curves (`objects`), layer legends (`legends`), layer axes (`axes`), data bindings, editable flags + rejection reasons, preview refs. Seamlessly hands off freshly rendered plots via `plot_job_id`. | Native lock on cold `r0`; lock-free on warm read |
| `preview_graph` | `workspace_id`, `revision`, `page_ref` | Stored full-page thumbnail (`<=960 px` QA JPEG) as an MCP image block plus `preview_rel` relative to workspace root. | Lock-free |
| `plan_edit` | `workspace_id`, `base_revision`, `target_ref`, plus either `changes` (`[{property, expected, value}]`, all 3 keys required by schema) or `copy_from` (`{source_ref, [source_workspace_id], [source_revision], [properties]}`) | Validated plan: target binding, old/new values, predicted linked objects, source provenance (for `copy_from`), rejection reasons, `plan_id`. Writes no project file. | Lock-free |
| `apply_edit` | `workspace_id`, `plan_id`, `request_id` | Runs the native edit on a staged copy, reopens it read-only from disk, diffs every page/layer/curve/legend/axis, audits and localizes preview changes, commits new revision + receipt, and returns compact **`current_refs`** for chaining the next `plan_edit` without re-calling `inspect_project`. | Native lock |
| `undo_edit` | `workspace_id`, `expect_current_revision`, `request_id` | Repoints the current revision to the verified parent, returning updated **`current_refs`**. Repeated calls with the same `request_id` replay the receipt and never step back twice. | Native lock |

Supported edit targets & properties:
- **Curves** (`line`, `scatter`, `line_symbol`): `line_color` (`#RRGGBB`, pure `#000000` rejected with `#010101` hint because Origin remaps index 0), `line_width_pt` (0.25–20 pt, 1/500 pt steps), `line_style` (`solid|dash|dot|dash_dot`), `symbol_color` (`#RRGGBB`), `symbol_size_pt` (1–48 pt). Ungrouped, solid-color, unlocked worksheet columns only.
- **Legends** (`-legend`): `position_preset` (`top_right|top_left|bottom_right|bottom_left`), `anchor_page_pct` (`[x_pct, y_pct]`), `font_size_pt` (4–72 pt). Single live non-rotated left/top-aligned 2D layer legend without inline font overrides.
- **Axes & Titles** (`-axis-x` / `-axis-y`): `limits` (`[lo, hi]`), `title_text`, `title_font_size_pt` (4–72 pt). Unlinked linear/`log10` 2D axes (`XB` 0 deg / `YL` 90 deg without inline font overrides).
- **Selective Style Copy** (`plan_edit(..., copy_from=...)` / CLI `plan-edit --copy-from-ref ...`): copies compatible curve styles, legend font/position, or `title_font_size_pt` across graph pages or inspected workspaces while explicitly excluding data, axis `limits`, and `title_text` (unavailable/non-editable targets fail with `ERR_PLOT_GROUPED`, `ERR_PLOT_COLOR_MAPPED`, `ERR_AXIS_LINKED`, `ERR_COPY_PROPERTY_FORBIDDEN`, etc.).

## Install

Requires Windows + a scientific Python that imports `originpro` (OriginPro COM automation) for the CLI child, and a
separate interpreter with `mcp==2.3.0` for the adapter itself (Python 3.11 verified):

```powershell
# dedicated venv for the adapter (keeps the scientific environment untouched)
<python> -m venv mcp_venv
mcp_venv\Scripts\python.exe -m pip install -r integrations\originsci_mcp\requirements.txt
```

Environment variables for the server process:

| Variable | Meaning |
| --- | --- |
| `ORIGINSCI_MCP_INPUT_ROOT` | One or more `;`-separated authorized input directories (read-only inputs). |
| `ORIGINSCI_MCP_WORKSPACE_ROOT` | Directory that owns all `_plots/` render jobs and edit workspaces (`revisions/`, `plans/`, `requests/`, `_mcp_logs/calls.jsonl`). |
| `ORIGINSCI_PYTHON` | Scientific interpreter with `originpro` (falls back to `SCIORIGIN_PYTHON`, then the adapter interpreter). |
| `ORIGINSCI_MCP_LOCK_WAIT_S` | Optional wait in seconds for the single native-operation lock (default `0` -> immediate `ERR_MCP_BUSY`). |
| `ORIGINSCI_MCP_PERSISTENT_WORKER` | Set to `1` to reuse one shared headless OriginPro COM worker across consecutive native calls (default `0`, short-lived subprocess per call). |
| `ORIGINSCI_MCP_WORKER_IDLE_S` | Idle timeout in seconds before the persistent worker calls `op.exit()` and shuts down cleanly (default `120`). |

## Security limits

- Only structured fields are accepted; unknown/extra arguments are rejected with `ERR_UNKNOWN_FIELD`.
- Plotting configs disallow `origin_extension`, `writeback`, `delivery`, and `visual_critic` (`ERR_FORBIDDEN_CONFIG_KEY`), force all outputs
  into a fresh `ws_root/_plots/<job_id>/` directory (`ERR_JOB_EXISTS` on collisions), and validate every input file path.
- Input paths must be relative, without `..`, drive letters, leading slashes or symlinked/junction components, and must
  resolve under an authorized input root; workspaces are created only under `ORIGINSCI_MCP_WORKSPACE_ROOT`.
- Read-only/offline tools (`list_plot_catalog`, `inspect_data`, `scaffold_plot_config`, `validate_plot_config`,
  `preview_graph`, `plan_edit`, warm `inspect_project`) run lock-free and never hit `ERR_MCP_BUSY`; OriginPro COM-native
  mutations (`apply_edit`, `undo_edit`, cold `inspect_project`, native `render_plot`) share the inter-process single-flight
  lock in the workspace root.
- Tool payloads relativize or drop host-absolute paths; protocol bytes use stdout exclusively; diagnostics and call logs
  go to stderr and `<WORKSPACE_ROOT>/_mcp_logs/calls.jsonl`.

## Client configuration

See [`hermes_config_example.yaml`](hermes_config_example.yaml) or configure your MCP client (e.g., OpenCode `opencode.json`)
pointing to `mcp_venv\Scripts\python.exe -B integrations\originsci_mcp\server.py`. No global client configuration is modified by this repository.

## Protocol test client

A dependency-free stdio JSON-RPC client lives at `tests/originsci_edit/mcp_stdio_client.py`:

```powershell
$env:ORIGINSCI_MCP_PYTHON = '<MCP_VENV>\Scripts\python.exe'
$env:ORIGINSCI_PYTHON = '<SCIENCE_PYTHON_WITH_ORIGINPRO>'
<science_python> -B tests\originsci_edit\run_edit_tests.py --suite protocol
```

`--suite offline,cli` runs the COM-free state-machine, fault-injection and CLI contract tests;
`--suite native` runs the real OriginPro chain (S1 colour/width + undo, S2 boundary rejections, S3 Chinese path).

## Disable / uninstall

Remove the `originsci` MCP server entry from your client config (or set `enabled: false`), then delete `mcp_venv`.
The OriginSci CLI and its tests remain fully functional without the adapter.
