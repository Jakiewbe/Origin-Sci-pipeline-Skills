# Repository Instructions

- Windows launcher (auto-discovers Python >= 3.10 + `originpro`, `-B`, UTF-8): `powershell -ExecutionPolicy Bypass -File skills/origin-sci-pipeline/scripts/invoke_sciorigin.ps1 <subcmd>` (pass `--skip-origin` when Origin is unavailable; run `--help` for subcommands).
- Codebase & packaging guard: run `python -B tools/repo_guard.py` (auto-reexecs into Python >= 3.10 when system `python` is older) after editing `skills/` or root manifests; fix all reported errors before finishing.
- Never silently overwrite user `.opju` / raw input data, and claim `.opju` delivery only when `execution_mode == "origin_native"`.
