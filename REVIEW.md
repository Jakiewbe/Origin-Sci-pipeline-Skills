# Origin-Sci-pipeline-Skills Review Contract

- **Architecture**: `skills/origin-sci-pipeline/scripts/` (parsers, stat engine, Origin renderer, domain packs) and root packaging/guard manifests.
- **Required Gates & Entrypoints**:
  - Repo & manifest guard: `python -B tools/repo_guard.py`
  - Runner: `powershell -ExecutionPolicy Bypass -File skills/origin-sci-pipeline/scripts/invoke_sciorigin.ps1 <subcmd>` (if Origin is absent, pass `--skip-origin` and explicitly note the blind spot).
- **Blocking Redlines**:
  1. Never silently overwrite user raw input data or existing `.opju` project files.
  2. Claim native `.opju` output verification only when `execution_mode == "origin_native"`.
  3. Statistical significance markers, axis physical units, and error bars must stay aligned with parsed source columns.
- **Ignore Generated Trees**: `dist/`, `.codegraph/`, `__pycache__/`.
