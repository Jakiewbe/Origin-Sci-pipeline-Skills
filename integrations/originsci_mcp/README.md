# OriginSci MCP adapter (optional)

Standalone loopback MCP stdio server that exposes the OriginSci edit-workspace workflow to MCP clients
(Hermes desktop/CLI or any MCP-capable client). It is an **optional adapter**: the ordinary CLI
(`skills/origin-sci-pipeline/scripts/run_pipeline.py`) works without `mcp` installed, and the adapter never imports
`originpro` or touches OriginPro COM itself — every native step runs in a short-lived CLI child process launched
with the configured scientific Python interpreter.

## Tools

| Tool | Inputs | Returns / limits |
| --- | --- | --- |
| `inspect_project` | `project_path` (relative to an authorized input root) or existing `workspace_id`, optional `workspace_id` | Copy-first snapshot into revision `r0`: pages, curves, data bindings, editable flags + rejection reasons, preview refs. Read-only on the source. |
| `preview_graph` | `workspace_id`, `revision`, `page_ref` | Stored full-page thumbnail (`<=960 px` QA JPEG) as an MCP image block plus `preview_rel` relative to the workspace root; `image_included=false` with a note when no image can be attached. |
| `plan_edit` | `workspace_id`, `base_revision`, `target_ref`, `changes` (`[{property, expected, value}]`) | Validated plan: target binding, old/new values, predicted linked objects (legend swatch), rejection reasons, `plan_id`. Writes no project file. |
| `apply_edit` | `workspace_id`, `plan_id`, `request_id` | Runs the native edit on a staged copy, reopens it read-only from disk, diffs every page/layer/curve, audits and localizes preview changes, commits the new revision and an idempotent receipt (after-previews, diff, reopen/audit results). |
| `undo_edit` | `workspace_id`, `expect_current_revision`, `request_id` | Repoints the current revision to the verified parent; repeated calls with the same `request_id` replay the receipt and never step back twice. |

Supported edit properties: `line_color` (`#RRGGBB`, `expected` must equal the observed colour, pure black rejected
because Origin remaps it) and `line_width_pt` (pt, 0.25–20, 1/500 pt steps). Only plain 2D, ungrouped, solid line
plots bound to unlocked worksheet columns are editable; grouped/color-list/formula/locked targets are rejected with
explicit codes (`ERR_PLOT_GROUPED`, `ERR_PLOT_COLOR_MAPPED`, `ERR_PLOT_COLOR_NOT_SOLID`,
`ERR_PLOT_SOURCE_FORMULA_OR_LOCKED`, `ERR_LAYER_AXIS_NONLINEAR`, ...).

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
| `ORIGINSCI_MCP_INPUT_ROOT` | One or more `;`-separated authorized input directories (read-only sources). |
| `ORIGINSCI_MCP_WORKSPACE_ROOT` | Directory that owns all edit workspaces (created on demand; holds `revisions/`, `plans/`, `requests/`, `_mcp_logs/calls.jsonl`). |
| `ORIGINSCI_PYTHON` | Scientific interpreter with `originpro` (falls back to `SCIORIGIN_PYTHON`, then the adapter interpreter). |
| `ORIGINSCI_MCP_LOCK_WAIT_S` | Optional wait in seconds for the single native-operation lock (default `0` → immediate `ERR_MCP_BUSY`). |

## Security limits

- Only structured fields are accepted; unknown/extra arguments are rejected with `ERR_UNKNOWN_FIELD`, arbitrary
  commands/scripts/hooks/write-back options are not exposed.
- Input paths must be relative, without `..`, drive letters, leading slashes or symlinked components, and must resolve
  under an authorized input root; workspaces are created only under `ORIGINSCI_MCP_WORKSPACE_ROOT`.
- One native operation at a time across all clients (inter-process lock file in the workspace root); conflicting
  callers get `ERR_MCP_BUSY`.
- Tool payloads drop host-absolute paths; previews are referenced by workspace-relative `preview_rel`.
- Protocol bytes use stdout exclusively; diagnostics and call logs go to stderr and
  `<WORKSPACE_ROOT>/_mcp_logs/calls.jsonl`.

## Hermes configuration (isolated example)

See [`hermes_config_example.yaml`](hermes_config_example.yaml): copy the `mcp_servers.originsci` block into your
Hermes `config.yaml` (or an isolated `HERMES_HOME/config.yaml` copy) and replace the `<PLACEHOLDER>` paths.
No global Hermes configuration is modified by this repository.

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

Remove the `mcp_servers.originsci` entry from the Hermes config (or set `enabled: false`), then delete `mcp_venv`.
The OriginSci CLI and its tests remain fully functional without the adapter.
