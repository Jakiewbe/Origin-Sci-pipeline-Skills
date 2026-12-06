"""
package_skill_zip.py - Build a clean, portable standalone Skill ZIP archive for desktop/cloud upload
(WorkBuddy, CodeBuddy, Doubao Agent / Coze, Claude Desktop, and custom Agent hosts).

Usage:
    python package_skill_zip.py [--output-dir ./dist] [--output ./dist/origin-sci-pipeline.zip]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path
from typing import List


PRIVATE_PATH_RE = re.compile(
    r"(?:[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/)"
)
EXCLUDED_DIR_NAMES = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".pyd"}
EXCLUDED_FILENAMES = {".DS_Store", "Thumbs.db"}
TEXT_CHECK_EXTS = {".md", ".py", ".ps1", ".json", ".txt", ".yml", ".yaml"}


def build_skill_zip(
    repo_root: Path,
    *,
    output_dir: Path | None = None,
    output_file: Path | None = None,
) -> dict:
    repo_root = repo_root.resolve()
    skill_dir = repo_root / "skills" / "origin-sci-pipeline"
    plugin_json = repo_root / "plugin.json"

    if not (skill_dir / "SKILL.md").exists():
        raise FileNotFoundError(f"SKILL.md not found under: {skill_dir}")
    if not (skill_dir / "scripts" / "run_pipeline.py").exists():
        raise FileNotFoundError(f"scripts/run_pipeline.py not found under: {skill_dir}")
    if not plugin_json.exists():
        raise FileNotFoundError(f"plugin.json not found under: {repo_root}")

    manifest = json.loads(plugin_json.read_text(encoding="utf-8"))
    version = str(manifest.get("version") or "").strip()
    if not version:
        raise ValueError("plugin.json must define a non-empty 'version'.")

    if output_file is not None:
        zip_path = output_file.resolve()
    else:
        out_root = (output_dir or (repo_root / "dist")).resolve()
        zip_path = out_root / f"origin-sci-pipeline-v{version}-skill.zip"
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    collected: List[Path] = []
    private_hits: List[str] = []
    for p in sorted(skill_dir.rglob("*")):
        if p.is_symlink():
            raise ValueError(f"Refusing to package symlink inside skill directory: {p}")
        if not p.is_file():
            continue
        rel_parts = p.relative_to(skill_dir).parts
        if any(part in EXCLUDED_DIR_NAMES for part in rel_parts):
            continue
        if p.name in EXCLUDED_FILENAMES or p.suffix.lower() in EXCLUDED_SUFFIXES:
            continue
        if p.suffix.lower() in TEXT_CHECK_EXTS:
            txt = p.read_text(encoding="utf-8", errors="ignore")
            m = PRIVATE_PATH_RE.search(txt)
            if m:
                private_hits.append(f"{p.relative_to(skill_dir).as_posix()}: {m.group(0)}")
        collected.append(p)

    if private_hits:
        raise ValueError(
            "Refusing to package skill ZIP with private local user path(s):\n"
            + "\n".join(private_hits[:10])
        )

    # Write deterministic archive with fixed ZIP timestamp (2026-01-01 00:00:00)
    fixed_dt = (2026, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p in collected:
            arcname = f"origin-sci-pipeline/{p.relative_to(skill_dir).as_posix()}"
            zi = zipfile.ZipInfo(filename=arcname, date_time=fixed_dt)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zf.writestr(zi, p.read_bytes())

    sha256_hex = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    return {
        "status": "success",
        "version": version,
        "zip_path": str(zip_path),
        "file_count": len(collected),
        "size_bytes": zip_path.stat().st_size,
        "sha256": sha256_hex,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Package skills/origin-sci-pipeline as a clean standalone ZIP for WorkBuddy/Doubao/Coze upload."
    )
    parser.add_argument("--repo-root", default=None, help="Repository root containing plugin.json and skills/")
    parser.add_argument("--output-dir", default=None, help="Directory for generated ZIP (default: <repo_root>/dist)")
    parser.add_argument("--output", default=None, help="Explicit output .zip file path")
    args = parser.parse_args()

    repo_root = Path(args.repo_root) if args.repo_root else Path(__file__).resolve().parent
    res = build_skill_zip(
        repo_root,
        output_dir=Path(args.output_dir) if args.output_dir else None,
        output_file=Path(args.output) if args.output else None,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
