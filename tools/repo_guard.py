#!/usr/bin/env python3
"""
Executable architecture, SSOT, Origin COM/LabTalk static linter, and hygiene guard
for Origin-Sci-pipeline-Skills.

Replaces prose governance/pitfall rules with fast, deterministic checks.
Auto-discovers Python >= 3.10 + numpy when invoked via an older system `python`.
Run: python -B tools/repo_guard.py
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_ROOT = REPO_ROOT / "skills" / "origin-sci-pipeline"
SCRIPTS_DIR = SKILL_ROOT / "scripts"

# 4-layer architecture table (L0 foundation -> L3 orchestration; SSOT shared with run_suite.py)
MODULE_LAYERS: Dict[str, int] = {
    # L0 foundation leaves
    "__init__": 0,
    "origin_compat": 0,
    "origin_theme": 0,
    "scifigure_registry": 0,
    "tabular_core": 0,
    "curve_models": 0,
    "excel_exporter": 0,
    "packs": 0,
    # L1 domain, geometry & project IO
    "layout_solver": 1,
    "parsers": 1,
    "fitting": 1,
    "stat_engine": 1,
    "electrochem_transforms": 1,
    "origin_project_io": 1,
    "packs.materials_electrochem": 1,
    "packs.biomed_omics": 1,
    "packs.chem_catalysis": 1,
    "packs.physics_optics_mech": 1,
    "packs.geo_env": 1,
    "packs.ml_ai4s": 1,
    # L2 core engines
    "chart_grammar": 2,
    "validator": 2,
    "plotter": 2,
    "origin_extension": 2,
    "origin_domain_builders": 2,
    "origin_builder": 2,
    "origin_edit_engine": 2,
    "origin_native_ops": 2,
    "origin_renderer": 2,
    # L3 orchestration
    "domain_workflows": 3,
    "native_workflows": 3,
    "run_pipeline": 3,
}

DISCIPLINE_MODULES: Set[str] = {
    "packs",
    "parsers",
    "fitting",
    "electrochem_transforms",
    "stat_engine",
    "curve_models",
}

NON_DISCIPLINE_MODULES: Set[str] = {
    "origin_compat",
    "origin_theme",
    "scifigure_registry",
    "tabular_core",
    "excel_exporter",
    "layout_solver",
    "origin_project_io",
    "chart_grammar",
    "validator",
    "plotter",
    "origin_extension",
    "origin_domain_builders",
    "origin_builder",
    "origin_edit_engine",
    "origin_native_ops",
    "origin_renderer",
    "domain_workflows",
    "native_workflows",
    "run_pipeline",
}

FORBIDDEN_EDGES: Set[Tuple[str, str]] = {
    ("origin_builder", "origin_renderer"),
    ("origin_domain_builders", "origin_builder"),
    ("origin_edit_engine", "origin_native_ops"),
    ("origin_edit_engine", "origin_renderer"),
    ("origin_native_ops", "origin_renderer"),
    ("native_workflows", "run_pipeline"),
    ("domain_workflows", "run_pipeline"),
}

GUARDED_OB_SEAMS: Set[str] = {
    "activate_layer",
    "origin_session",
    "open_working_project",
    "snapshot_origin_project",
    "apply_worksheet_column_updates",
    "save_working_project",
    "list_project_pages_bfs",
    "export_origin_publication_figures",
}

# Origin COM / LabTalk static footgun patterns (checked on executable string literals, not docstrings)
COM_STRING_RULES: List[Tuple[str, re.Pattern[str], str]] = [
    (
        "COM-02",
        re.compile(r"\bpage\.unit\s*=\s*2\b"),
        "Do not set `page.unit=2` (Page unit 2 is Pixel); use `gp.obj.Units = 0` / `set_graph_page_inches()`.",
    ),
    (
        "COM-03",
        re.compile(r"\btr2\.TIF\.BitsPerPixel\b"),
        "Do not pass `tr2.TIF.BitsPerPixel` to `expGraph`; omit it for native 24-bit RGB LZW TIFF.",
    ),
    (
        "COM-04",
        re.compile(r"\btr2\.TIF\.ColorSpace\s*:=\s*0\b"),
        "Do not pass `tr2.TIF.ColorSpace:=0` (causes silent export failure in Origin 2024).",
    ),
    (
        "COM-05",
        re.compile(r"\bset\s+\S+\s+-ew\s+[1-9]\d{2,}\b"),
        "Error-bar `-ew` is in pt (not 1/500 pt); use `set re -w 600;` instead of huge `-ew`.",
    ),
    (
        "COM-06",
        re.compile(r"\b(?:XB|YL|YR|XT|ZF|Legend)\.frame\s*=\s*0\b"),
        "LabTalk GraphObject `.frame` is invalid (returns nan); use `.box=0; .background=0;`.",
    ),
    (
        "COM-12",
        re.compile(r"\bdraw\s+-n\s+\S+\s+-l\s*\{[^},]+\s+[^},]+\}"),
        "LabTalk `draw -n <name> -l {x1, y1, x2, y2}` coordinates must be comma-separated, not space-separated.",
    ),
    (
        "COM-13",
        re.compile(r'\blabel\b[^;\n]*(?:-n\s+\S+|-(?:xb|yl|yr|xt|zf|zb|__expr__))\s+"[ \t]*"', re.IGNORECASE),
        'LabTalk `label -n/-xb/... " "` ignores whitespace-only strings and fails to create the GraphObject; pass `"_"` then assign `go.Text`.',
    ),
    (
        "COM-15",
        re.compile(r"\b(?:template_saveas|window_saveas|changeUFF)(?:\s+\S|\s*;)", re.IGNORECASE),
        "Never invoke LabTalk `template_saveas`, `window_saveas`, or `changeUFF` in skill scripts (mutates global Origin user_templates.xml or hijacks HKCU UFF).",
    ),
    (
        "COM-16",
        re.compile(r'\bexpGraph\b[^;\n]*\bpath:=\s*(?:"(?!%\(__so_exp_dir\$\)")[^"]*"|\'(?!%\(__so_exp_dir\$\)\')[^\']*\'|(?!["\']?%\(__so_exp_dir\$\))\S+)', re.IGNORECASE),
        'LabTalk `expGraph` `path:=` must use `bound_origin_export_dir()` (`"%(__so_exp_dir$)"`), never raw interpolated paths (LabTalk eats Windows backslashes and drops mangled files into UFF).',
    ),
]

PRIVATE_PATH_RE = re.compile(
    r"(?:[A-Za-z]:(?:\\\\|\\|/)Users(?:\\\\|\\|/)[A-Za-z0-9._-]+|/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/)"
)


def _probe_python_py310_numpy(py_exe: str) -> bool:
    try:
        proc = subprocess.run(
            [
                py_exe,
                "-B",
                "-c",
                "import sys, importlib.util; raise SystemExit(0 if (sys.version_info >= (3, 10) and importlib.util.find_spec('numpy') is not None) else 1)",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _discover_py310_interpreter() -> Optional[str]:
    seen: Set[str] = set()
    candidates: List[str] = []

    def _add(raw: Optional[str]) -> None:
        if not raw:
            return
        p = Path(raw)
        if p.is_file():
            resolved = str(p.resolve())
            if resolved not in seen:
                seen.add(resolved)
                candidates.append(resolved)

    if os.environ.get("CONDA_PREFIX"):
        _add(str(Path(os.environ["CONDA_PREFIX"]) / ("python.exe" if os.name == "nt" else "bin/python")))
    if os.environ.get("VIRTUAL_ENV"):
        _add(str(Path(os.environ["VIRTUAL_ENV"]) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")))

    for rel_venv in (".venv", "venv"):
        _add(str(REPO_ROOT / rel_venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")))

    home = Path.home()
    if os.name == "nt":
        local_py = home / "AppData" / "Local" / "Programs" / "Python"
        if local_py.is_dir():
            for d in sorted(local_py.glob("Python3*"), reverse=True):
                _add(str(d / "python.exe"))
        env_roots = [
            home / ".conda" / "envs",
            home / "miniconda3" / "envs",
            home / "miniforge3" / "envs",
            home / "anaconda3" / "envs",
            Path(r"C:\ProgramData\Miniconda3\envs"),
            Path(r"C:\ProgramData\Anaconda3\envs"),
        ]
        for root in env_roots:
            if root.is_dir():
                for d in sorted(root.iterdir()):
                    if d.is_dir():
                        _add(str(d / "python.exe"))
        py_launcher = shutil.which("py")
        if py_launcher:
            try:
                p_out = subprocess.run(
                    [py_launcher, "-3", "-B", "-c", "import sys; print(sys.executable)"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if p_out.returncode == 0 and p_out.stdout.strip():
                    _add(p_out.stdout.strip().splitlines()[-1].strip())
            except Exception:
                pass
    else:
        for cmd_name in ("python3.12", "python3.11", "python3.10", "python3"):
            w = shutil.which(cmd_name)
            if w:
                _add(w)

    for cand in candidates:
        if _probe_python_py310_numpy(cand):
            return cand
    return None


def _ensure_py310_runtime() -> Optional[int]:
    pinned = os.environ.get("SCIORIGIN_PYTHON", "").strip()
    if pinned and os.environ.get("SCIORIGIN_GUARD_REEXEC") != "1":
        pinned_path = Path(pinned)
        if not pinned_path.is_file():
            resolved_which = shutil.which(pinned)
            pinned_path = Path(resolved_which) if resolved_which else pinned_path
        if not pinned_path.is_file() or not _probe_python_py310_numpy(str(pinned_path)):
            print(
                json.dumps(
                    {
                        "status": "fail",
                        "error_count": 1,
                        "errors": [
                            f"ENV: SCIORIGIN_PYTHON={pinned!r} is not a valid Python >= 3.10 interpreter with numpy."
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 2
        if Path(sys.executable).resolve() != pinned_path.resolve():
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", SCIORIGIN_GUARD_REEXEC="1")
            proc = subprocess.run([str(pinned_path), "-B", str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
            return int(proc.returncode)

    has_runtime = sys.version_info >= (3, 10) and importlib.util.find_spec("numpy") is not None
    if has_runtime:
        return None

    if os.environ.get("SCIORIGIN_GUARD_REEXEC") != "1":
        cand = _discover_py310_interpreter()
        if cand:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", SCIORIGIN_GUARD_REEXEC="1")
            proc = subprocess.run([cand, "-B", str(Path(__file__).resolve()), *sys.argv[1:]], env=env)
            return int(proc.returncode)

    print(
        json.dumps(
            {
                "status": "fail",
                "error_count": 1,
                "errors": [
                    f"ENV: Python >= 3.10 with numpy is required (current executable: {sys.executable}, "
                    f"version: {sys.version.split()[0]}). Set SCIORIGIN_PYTHON or install dependencies."
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 2


def _mod_name(py_path: Path) -> str:
    rel = py_path.relative_to(SCRIPTS_DIR).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__" and len(parts) > 1:
        parts = parts[:-1]
    return ".".join(parts)


def _iter_script_modules() -> Dict[str, Path]:
    out: Dict[str, Path] = {}
    for p in sorted(SCRIPTS_DIR.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        out[_mod_name(p)] = p
    return out


def _is_main_guard(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
        return False
    if not isinstance(test.ops[0], ast.Eq):
        return False
    left, right = test.left, test.comparators[0]
    return (
        isinstance(left, ast.Name)
        and left.id == "__name__"
        and isinstance(right, ast.Constant)
        and right.value == "__main__"
    )


def _resolve_local_import(node: ast.AST, known: Set[str], current_mod: str) -> List[str]:
    found: List[str] = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            name = alias.name
            if name in known:
                found.append(name)
            elif name.split(".")[0] in known:
                found.append(name.split(".")[0])
    elif isinstance(node, ast.ImportFrom):
        mod = node.module or ""
        if node.level > 0 and current_mod.startswith("packs"):
            pkg = "packs"
            mod = f"{pkg}.{mod}" if mod else pkg
        if mod in known:
            found.append(mod)
        elif mod.split(".")[0] in known:
            found.append(mod.split(".")[0])
        for alias in node.names:
            cand = f"{mod}.{alias.name}" if mod else alias.name
            if cand in known:
                found.append(cand)
    return found


def _collect_imports(tree: ast.Module, known: Set[str], current_mod: str) -> Tuple[Set[str], Set[str]]:
    top_level: Set[str] = set()
    all_imports: Set[str] = set()

    def walk_top(stmts: List[ast.stmt]) -> None:
        for st in stmts:
            if _is_main_guard(st):
                continue
            if isinstance(st, (ast.Import, ast.ImportFrom)):
                for target in _resolve_local_import(st, known, current_mod):
                    if target != current_mod:
                        top_level.add(target)
                        all_imports.add(target)
            elif isinstance(st, (ast.If, ast.Try, ast.With)):
                for attr in ("body", "orelse", "finalbody"):
                    sub = getattr(st, attr, None)
                    if isinstance(sub, list):
                        walk_top(sub)
                for h in getattr(st, "handlers", []):
                    walk_top(h.body)

    walk_top(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for target in _resolve_local_import(node, known, current_mod):
                if target != current_mod:
                    all_imports.add(target)
    return top_level, all_imports


def _find_cycle(graph: Dict[str, Set[str]]) -> Optional[List[str]]:
    color: Dict[str, int] = {}
    stack: List[str] = []

    def dfs(u: str) -> Optional[List[str]]:
        color[u] = 1
        stack.append(u)
        for v in sorted(graph.get(u, ())):
            st = color.get(v, 0)
            if st == 1:
                idx = stack.index(v)
                return stack[idx:] + [v]
            if st == 0:
                cyc = dfs(v)
                if cyc:
                    return cyc
        stack.pop()
        color[u] = 2
        return None

    for node in sorted(graph):
        if color.get(node, 0) == 0:
            cyc = dfs(node)
            if cyc:
                return cyc
    return None


def _collect_docstring_ids(tree: ast.AST) -> Set[int]:
    ids: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                ids.add(id(node.body[0].value))
    return ids


def _check_unbound_module_names(tree: ast.AST, py_path: Path, errors: List[str]) -> None:
    """
    Lexically-scoped AST check across module, function, lambda, class, and comprehension scopes
    to catch unbound module aliases or undefined identifiers without cross-function variable masking.
    """
    import builtins as _py_builtins

    base_builtins: Set[str] = set(dir(_py_builtins)) | {
        "__name__",
        "__file__",
        "__package__",
        "__doc__",
        "__spec__",
        "__all__",
        "__annotations__",
        "__loader__",
        "__cached__",
    }
    annot_ids: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.returns is not None:
                for an in ast.walk(node.returns):
                    annot_ids.add(id(an))
            for a_item in (
                list(node.args.posonlyargs)
                + list(node.args.args)
                + list(node.args.kwonlyargs)
                + ([node.args.vararg] if node.args.vararg else [])
                + ([node.args.kwarg] if node.args.kwarg else [])
            ):
                if a_item.annotation is not None:
                    for an in ast.walk(a_item.annotation):
                        annot_ids.add(id(an))
        elif isinstance(node, ast.AnnAssign) and node.annotation is not None:
            for an in ast.walk(node.annotation):
                annot_ids.add(id(an))

    scope_types = (
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.Lambda,
        ast.ClassDef,
        ast.ListComp,
        ast.SetComp,
        ast.DictComp,
        ast.GeneratorExp,
    )
    reported: Set[Tuple[int, str]] = set()

    def _iter_direct_nodes(root: ast.AST) -> List[ast.AST]:
        out: List[ast.AST] = []
        stack: List[ast.AST] = list(ast.iter_child_nodes(root))
        while stack:
            cur = stack.pop()
            if id(cur) in annot_ids:
                continue
            if isinstance(cur, scope_types):
                # Decorator / default-arg / base-class / comprehension iter0 expressions evaluate in outer scope!
                if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append(cur)  # binds cur.name in outer scope
                    stack.extend(cur.decorator_list)
                    stack.extend(cur.args.defaults)
                    stack.extend([d for d in cur.args.kw_defaults if d is not None])
                elif isinstance(cur, ast.Lambda):
                    stack.extend(cur.args.defaults)
                    stack.extend([d for d in cur.args.kw_defaults if d is not None])
                elif isinstance(cur, ast.ClassDef):
                    out.append(cur)  # binds cur.name in outer scope
                    stack.extend(cur.decorator_list)
                    stack.extend(cur.bases)
                    stack.extend(cur.keywords)
                elif isinstance(cur, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)) and cur.generators:
                    stack.append(cur.generators[0].iter)
                continue
            out.append(cur)
            stack.extend(ast.iter_child_nodes(cur))
        return out

    def _check_scope(scope_node: ast.AST, enclosing_visible: Set[str]) -> None:
        local_bound: Set[str] = set()
        if isinstance(scope_node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            for a_item in (
                list(scope_node.args.posonlyargs)
                + list(scope_node.args.args)
                + list(scope_node.args.kwonlyargs)
                + ([scope_node.args.vararg] if scope_node.args.vararg else [])
                + ([scope_node.args.kwarg] if scope_node.args.kwarg else [])
            ):
                local_bound.add(a_item.arg)
        elif isinstance(scope_node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            for gen in scope_node.generators:
                for tn in ast.walk(gen.target):
                    if isinstance(tn, ast.Name) and isinstance(tn.ctx, ast.Store):
                        local_bound.add(tn.id)

        direct = _iter_direct_nodes(scope_node)
        for dn in direct:
            if isinstance(dn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                local_bound.add(dn.name)
            elif isinstance(dn, (ast.Import, ast.ImportFrom)):
                for al in dn.names:
                    if al.name != "*":
                        local_bound.add(al.asname or al.name.split(".")[0])
            elif isinstance(dn, ast.Name) and isinstance(dn.ctx, (ast.Store, ast.Del)):
                local_bound.add(dn.id)
            elif isinstance(dn, ast.ExceptHandler) and dn.name:
                local_bound.add(str(dn.name))
            elif isinstance(dn, (ast.Global, ast.Nonlocal)):
                local_bound.update(dn.names)
            elif hasattr(ast, "MatchAs") and isinstance(dn, ast.MatchAs) and getattr(dn, "name", None):
                local_bound.add(str(dn.name))
            elif hasattr(ast, "MatchStar") and isinstance(dn, ast.MatchStar) and getattr(dn, "name", None):
                local_bound.add(str(dn.name))
            elif hasattr(ast, "MatchMapping") and isinstance(dn, ast.MatchMapping) and getattr(dn, "rest", None):
                local_bound.add(str(dn.rest))

        visible_here = enclosing_visible | local_bound | base_builtins
        for dn in direct:
            if isinstance(dn, ast.Name) and isinstance(dn.ctx, ast.Load):
                if dn.id not in visible_here:
                    key = (dn.lineno, dn.id)
                    if key not in reported:
                        reported.add(key)
                        errors.append(
                            f"ARCH-UNDEF: {py_path.name}:{dn.lineno} references unbound identifier `{dn.id}` "
                            "(import or define it in lexical scope; fix module alias mismatches before shipping)."
                        )

        # Class bodies do NOT leak into nested method lexical scopes in Python!
        child_enclosing = enclosing_visible if isinstance(scope_node, ast.ClassDef) else (enclosing_visible | local_bound)
        # Descend into immediate child scopes
        visit_q: List[ast.AST] = list(ast.iter_child_nodes(scope_node))
        while visit_q:
            cn = visit_q.pop()
            if id(cn) in annot_ids:
                continue
            if isinstance(cn, scope_types):
                _check_scope(cn, child_enclosing)
            else:
                visit_q.extend(ast.iter_child_nodes(cn))

    _check_scope(tree, set())


def check_architecture_and_com_lint(errors: List[str]) -> Dict[str, int]:
    modules = _iter_script_modules()
    known = set(modules.keys())

    # 1. Layer table registration & pubstyle resurrection guard
    if "pubstyle" in known:
        errors.append("ARCH: retired module `pubstyle.py` must not be reintroduced.")
    for mod in sorted(known):
        if mod not in MODULE_LAYERS:
            errors.append(
                f"ARCH: unregistered module `{mod}` under scripts/. Register its layer (0-3) in tools/repo_guard.py MODULE_LAYERS."
            )

    top_graph: Dict[str, Set[str]] = {m: set() for m in known}
    full_graph: Dict[str, Set[str]] = {m: set() for m in known}
    top_defs: Dict[str, List[str]] = {}
    ast_count = 0

    for mod, py_path in modules.items():
        src = py_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py_path))
        ast_count += 1
        _check_unbound_module_names(tree, py_path, errors)
        top_imp, all_imp = _collect_imports(tree, known, mod)
        top_graph[mod] = top_imp
        full_graph[mod] = all_imp

        # Monotonic layer direction & forbidden edges
        src_layer = MODULE_LAYERS.get(mod)
        for tgt in sorted(top_imp):
            tgt_layer = MODULE_LAYERS.get(tgt)
            if src_layer is not None and tgt_layer is not None and src_layer < tgt_layer:
                errors.append(f"ARCH: upward top-level import `{mod}` (L{src_layer}) -> `{tgt}` (L{tgt_layer}).")
            if mod in NON_DISCIPLINE_MODULES and (tgt in DISCIPLINE_MODULES or tgt.startswith("packs.")):
                errors.append(f"ARCH: non-discipline module `{mod}` has top-level import of `{tgt}`.")

        for tgt in sorted(all_imp):
            if (mod, tgt) in FORBIDDEN_EDGES:
                errors.append(f"ARCH: forbidden dependency edge `{mod}` -> `{tgt}`.")
            if tgt.startswith("packs.") and mod != "packs":
                errors.append(f"ARCH: `{mod}` imports `{tgt}` directly; subpacks must lazy-load only via `packs/__init__.py`.")

        # Zero duplicate top-level defs
        for st in tree.body:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and st.name != "main":
                top_defs.setdefault(st.name, []).append(mod)

            # COM-11: OriginSessionContext.reset() must mutate dicts/sets in place (.clear()), never rebind self.<attr>
            if mod == "origin_builder" and isinstance(st, ast.ClassDef) and st.name == "OriginSessionContext":
                for cls_item in st.body:
                    if isinstance(cls_item, ast.FunctionDef) and cls_item.name == "reset":
                        for r_node in ast.walk(cls_item):
                            if isinstance(r_node, (ast.Assign, ast.AnnAssign)):
                                targets = r_node.targets if isinstance(r_node, ast.Assign) else [r_node.target]
                                for t in targets:
                                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                                        errors.append(
                                            f"COM-11: {py_path.name}:{r_node.lineno} rebinds `self.{t.attr}` inside "
                                            "OriginSessionContext.reset(); mutate in place via `.clear()` to preserve alias identity."
                                        )

        for node in ast.walk(tree):
            # COM-01: forbid gl.plot_list()[i].color / .transparency / .set_cmd
            if (
                isinstance(node, ast.Attribute)
                and node.attr in {"color", "transparency", "set_cmd"}
                and isinstance(node.value, ast.Subscript)
                and isinstance(node.value.value, ast.Call)
                and isinstance(node.value.value.func, ast.Attribute)
                and node.value.value.func.attr == "plot_list"
            ):
                errors.append(
                    f"COM-01: {py_path.name}:{node.lineno} accesses `plot_list()[i].{node.attr}` "
                    "(triggers OriginExt E_UNEXPECTED; use 1-based LabTalk `plot{k}`)."
                )

            # COM-07: forbid TreeNode.Children traversal
            if (
                isinstance(node, ast.Attribute)
                and node.attr == "Children"
                and isinstance(node.value, ast.Name)
                and "tr" in node.value.id.lower()
            ):
                errors.append(
                    f"COM-07: {py_path.name}:{node.lineno} accesses `{node.value.id}.Children` "
                    "(recursive TreeNode traversal crashes Origin RPC)."
                )

            # COM-08: mock seam guard for audit_rendered_deliverables
            if (
                mod in {"native_workflows", "run_pipeline"}
                and isinstance(node, ast.ImportFrom)
                and node.module == "validator"
                and any(a.name == "audit_rendered_deliverables" for a in node.names)
            ):
                errors.append(
                    f"COM-08: {py_path.name}:{node.lineno} must call `validator.audit_rendered_deliverables` "
                    "via module attribute lookup (preserves mock.patch.object seam)."
                )

            # COM-09: mock seam guard for pio.<fn> bypass in origin_renderer / origin_native_ops / origin_edit_engine
            if (
                mod in {"origin_renderer", "origin_native_ops", "origin_edit_engine"}
                and isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "pio"
                and node.attr in GUARDED_OB_SEAMS
            ):
                errors.append(
                    f"COM-09: {py_path.name}:{node.lineno} calls `pio.{node.attr}` directly; "
                    "must go through `ob.{node.attr}` to preserve test mock seams."
                )

            # COM-10: SWIG TreeNode.SetIntValue / SetDoubleValue parameter order (value first, key second)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"SetIntValue", "SetDoubleValue"}
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                errors.append(
                    f"COM-10: {py_path.name}:{node.lineno} passes string key first to `{node.func.attr}`; "
                    "OriginExt SWIG expects `(value, 'KeyName')`."
                )

            # COM-14: forbid 0x02000000 (33554432) RGB bitmask encoding (renders black in OriginPro 2024)
            if (
                isinstance(node, ast.BinOp)
                and isinstance(node.op, (ast.BitOr, ast.Add))
                and any(
                    isinstance(side, ast.Constant)
                    and isinstance(side.value, int)
                    and not isinstance(side.value, bool)
                    and side.value == 0x02000000
                    for side in (node.left, node.right)
                )
            ):
                errors.append(
                    f"COM-14: {py_path.name}:{node.lineno} encodes RGB color with `0x02000000` (renders solid black in Origin 2024); "
                    "use `origin_theme.hex_to_origin_rgb_int` (`0x01000000`) for direct RGB or `0x20000000` for palette-index reset."
                )

        # COM-02..06, COM-12, COM-13 on non-docstring string literals AND f-strings (`ast.JoinedStr`)
        doc_ids = _collect_docstring_ids(tree)
        fstring_part_ids: Set[int] = set()
        string_samples: List[Tuple[int, str]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                parts: List[str] = []
                for v in node.values:
                    if isinstance(v, ast.Constant) and isinstance(v.value, str):
                        fstring_part_ids.add(id(v))
                        parts.append(v.value)
                    else:
                        parts.append("__EXPR__")
                string_samples.append((node.lineno, "".join(parts)))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in doc_ids
                and id(node) not in fstring_part_ids
            ):
                string_samples.append((node.lineno, node.value))
        for lineno, val in string_samples:
            for code, rx, msg in COM_STRING_RULES:
                if rx.search(val):
                    errors.append(f"{code}: {py_path.name}:{lineno}: {msg}")

    for label, g in (("top-level", top_graph), ("top-level+deferred", full_graph)):
        cyc = _find_cycle(g)
        if cyc:
            errors.append(f"ARCH: import cycle in {label} graph: {' -> '.join(cyc)}")

    for fn_name, mods in sorted(top_defs.items()):
        if len(mods) > 1:
            errors.append(
                f"DUP-DEF: top-level `def {fn_name}` defined in multiple modules: {mods}. "
                "Define once and re-export via attribute binding (`fn = mod.fn`)."
            )

    return {"modules_checked": ast_count}


def check_ssot_and_versions(errors: List[str]) -> Dict[str, int]:
    plugin_json = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
    ver_plugin = str(plugin_json.get("version") or "").strip()

    init_txt = (SCRIPTS_DIR / "__init__.py").read_text(encoding="utf-8")
    m_ver = re.search(r'__version__\s*=\s*"([^"]+)"', init_txt)
    ver_init = m_ver.group(1) if m_ver else ""

    chart_cat = json.loads((SKILL_ROOT / "presets" / "chart_catalog.json").read_text(encoding="utf-8"))
    ver_cat = str(chart_cat.get("catalog_version") or "").strip()

    if not (ver_plugin and ver_plugin == ver_init == ver_cat):
        errors.append(
            f"SSOT-VER: version mismatch plugin.json={ver_plugin!r}, scripts/__init__.py={ver_init!r}, chart_catalog.json={ver_cat!r}"
        )

    journal_specs = json.loads((SKILL_ROOT / "presets" / "journal_specs.json").read_text(encoding="utf-8"))
    spec_keys = {k for k, v in journal_specs.items() if isinstance(v, dict)}
    raw_jkeys = chart_cat.get("journal_layout_specs") or []
    cat_jkeys = set(raw_jkeys.keys() if isinstance(raw_jkeys, dict) else raw_jkeys)
    if spec_keys != cat_jkeys:
        errors.append(f"SSOT-JOURNAL: journal_specs.json ({len(spec_keys)}) != chart_catalog.json ({len(cat_jkeys)})")

    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import chart_grammar as cg
    import domain_workflows as dw
    import native_workflows as nw
    import origin_theme as ot
    import packs as pk
    import run_pipeline as rp

    raw_modes = chart_cat.get("modes") or []
    if isinstance(raw_modes, dict):
        cat_modes = set(raw_modes.keys())
    else:
        cat_modes = {str(item.get("mode")) for item in raw_modes if isinstance(item, dict) and item.get("mode")}
    if set(cg.SUPPORTED_GRAMMAR_MODES) != cat_modes:
        errors.append(
            f"SSOT-MODES: SUPPORTED_GRAMMAR_MODES ({len(cg.SUPPORTED_GRAMMAR_MODES)}) != chart_catalog.json ({len(cat_modes)})"
        )
    expected_templates = set(cg.SUPPORTED_GRAMMAR_MODES) | set(dw.DOMAIN_TEMPLATES.keys()) | set(nw.NATIVE_TEMPLATES.keys())
    if set(rp.TEMPLATES.keys()) != expected_templates:
        errors.append(f"SSOT-TEMPLATES: run_pipeline.TEMPLATES ({len(rp.TEMPLATES)}) != union ({len(expected_templates)})")
    if set(ot.VALID_JOURNAL_SPECS) != spec_keys:
        errors.append("SSOT-JOURNAL: origin_theme.VALID_JOURNAL_SPECS != journal_specs.json")
    mcp_srv_p = REPO_ROOT / "integrations" / "originsci_mcp" / "server.py"
    if mcp_srv_p.is_file():
        mcp_tree = ast.parse(mcp_srv_p.read_text(encoding="utf-8"))
        srv_df_keys: Optional[Set[str]] = None
        for n_m in ast.walk(mcp_tree):
            if isinstance(n_m, (ast.Assign, ast.AnnAssign)):
                tgt = n_m.targets[0] if isinstance(n_m, ast.Assign) and len(n_m.targets) == 1 else getattr(n_m, "target", None)
                if isinstance(tgt, ast.Name) and tgt.id == "_DATA_FILE_HYDRATE_KEYS" and isinstance(n_m.value, ast.Call):
                    if n_m.value.args and isinstance(n_m.value.args[0], (ast.Set, ast.Tuple, ast.List)):
                        srv_df_keys = {str(e.value) for e in n_m.value.args[0].elts if isinstance(e, ast.Constant)}
        if srv_df_keys is None or srv_df_keys != set(cg._DATA_FILE_HYDRATE_KEYS):
            errors.append("SSOT-DATA-FILE-KEYS: integrations/originsci_mcp/server.py._DATA_FILE_HYDRATE_KEYS != chart_grammar._DATA_FILE_HYDRATE_KEYS")
    specs_iter = pk._PACK_SPECS.values() if isinstance(pk._PACK_SPECS, dict) else pk._PACK_SPECS
    for spec in specs_iter:
        rec = spec.get("recommended_modes", ()) if isinstance(spec, dict) else getattr(spec, "recommended_modes", ())
        pid = spec.get("pack_id", "?") if isinstance(spec, dict) else getattr(spec, "pack_id", "?")
        unknown = set(rec) - expected_templates
        if unknown:
            errors.append(f"SSOT-PACKS: pack `{pid}` has unknown recommended_modes: {sorted(unknown)}")

    # CLI subcommand SSOT parity between `run_pipeline.py` (+ `origin_edit_engine.py`) subparsers and `invoke_sciorigin.ps1` `$KnownSubCmds`
    rp_subcmds: Set[str] = set()
    for cli_mod_fn in ("run_pipeline.py", "origin_edit_engine.py"):
        cli_tree = ast.parse((SCRIPTS_DIR / cli_mod_fn).read_text(encoding="utf-8"))
        for n_rp in ast.walk(cli_tree):
            if (
                isinstance(n_rp, ast.Call)
                and isinstance(n_rp.func, ast.Attribute)
                and n_rp.func.attr == "add_parser"
                and n_rp.args
                and isinstance(n_rp.args[0], ast.Constant)
                and isinstance(n_rp.args[0].value, str)
            ):
                rp_subcmds.add(n_rp.args[0].value)
    ps1_txt = (SCRIPTS_DIR / "invoke_sciorigin.ps1").read_text(encoding="utf-8")
    m_known = re.search(r"\$KnownSubCmds\s*=\s*@\(([^)]+)\)", ps1_txt)
    ps1_subcmds = set(re.findall(r'"([^"]+)"', m_known.group(1))) if m_known else set()
    if rp_subcmds != ps1_subcmds:
        errors.append(
            f"SSOT-CLI: invoke_sciorigin.ps1 $KnownSubCmds ({sorted(ps1_subcmds)}) != "
            f"run_pipeline.py subparsers ({sorted(rp_subcmds)})"
        )

    return {
        "canonical_modes": len(rp.TEMPLATES),
        "grammar_modes": len(cg.SUPPORTED_GRAMMAR_MODES),
        "journal_specs": len(spec_keys),
    }


def check_hygiene_and_links(errors: List[str]) -> Dict[str, int]:
    # 1. Zero bytecode inside skill tree
    bad_cache = [
        p.relative_to(REPO_ROOT).as_posix()
        for p in SKILL_ROOT.rglob("*")
        if p.name == "__pycache__" or p.suffix.lower() in {".pyc", ".pyo"}
    ]
    if bad_cache:
        errors.append(f"HYGIENE: bytecode artifacts under skills/: {bad_cache[:5]}")

    # 2. Skill prompt frontmatter & byte budget cap
    skill_md = SKILL_ROOT / "SKILL.md"
    if not skill_md.is_file():
        errors.append("PROMPT: missing `skills/origin-sci-pipeline/SKILL.md`.")
    else:
        skill_bytes = skill_md.stat().st_size
        if skill_bytes > 6500:
            errors.append(f"PROMPT: `SKILL.md` ({skill_bytes} B) exceeds 6,500 B cap.")
        skill_txt = skill_md.read_text(encoding="utf-8")
        if not skill_txt.startswith("---\n") and not skill_txt.startswith("---\r\n"):
            errors.append("PROMPT: `SKILL.md` must begin with YAML frontmatter (`---`).")
        if "name: origin-sci-pipeline" not in skill_txt or "description:" not in skill_txt:
            errors.append("PROMPT: `SKILL.md` frontmatter must declare `name: origin-sci-pipeline` and `description:`.")
        cards_dir = SKILL_ROOT / "references"
        ref_bytes = sum(p.stat().st_size for p in cards_dir.glob("*.md")) if cards_dir.is_dir() else 0
        if skill_bytes + ref_bytes > 6500:
            errors.append(
                f"PROMPT: total skill markdown budget (`SKILL.md` + `references/*.md` = {skill_bytes + ref_bytes} B) "
                "exceeds post-ablation 6,500 B cap."
            )

    # 3. Private path scan across skill tree, tools/, .github/, & root tracked files
    text_exts = {".py", ".md", ".json", ".ps1", ".yml", ".yaml", ".svg"}
    scanned = 0
    extra_dirs = [d for d in (REPO_ROOT / "tools", REPO_ROOT / ".github") if d.is_dir()]
    scan_targets = (
        list(sorted(SKILL_ROOT.rglob("*")))
        + [p for d in extra_dirs for p in sorted(d.rglob("*"))]
        + [p for p in sorted(REPO_ROOT.iterdir()) if p.is_file()]
    )
    for fp in scan_targets:
        if not fp.is_file() or fp.suffix.lower() not in text_exts:
            continue
        scanned += 1
        txt = fp.read_text(encoding="utf-8", errors="ignore")
        m = PRIVATE_PATH_RE.search(txt)
        if m:
            errors.append(f"HYGIENE: private path in {fp.relative_to(REPO_ROOT).as_posix()}: {m.group(0)!r}")

    # 4. Relative markdown & HTML img links across skill tree AND root README.md
    link_re = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")
    img_src_re = re.compile(r'src=["\']([^"\':#]+)["\']')
    md_files = list(sorted(SKILL_ROOT.rglob("*.md")))
    root_readme = REPO_ROOT / "README.md"
    if root_readme.is_file():
        md_files.append(root_readme)

    links_checked = 0
    for md in md_files:
        txt = md.read_text(encoding="utf-8")
        raw_targets = [m.group(1).strip() for m in link_re.finditer(txt)] + [
            m.group(1).strip() for m in img_src_re.finditer(txt)
        ]
        for target in raw_targets:
            if not target or target.startswith(("http://", "https://", "mailto:", "data:")):
                continue
            links_checked += 1
            resolved = (md.parent / target).resolve()
            if not resolved.exists():
                errors.append(
                    f"BROKEN-LINK: {md.relative_to(REPO_ROOT).as_posix()} -> {target!r} does not exist."
                )

    return {"files_scanned": scanned, "links_checked": links_checked}


def check_validate_blocking_contract(errors: List[str]) -> Dict[str, int]:
    """Regression guard verifying `cmd_validate_config` error/clean-valid contracts,
    unknown-key typo detection (`x_axis.title` vs `label`), and `--data-contract` starter."""
    import tempfile

    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    import run_pipeline as rp
    import validator as val

    checked = 0
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        bad_cfg = td_p / "bad.json"
        bad_cfg.write_text(json.dumps({"mode": "__nonexistent_mode__", "output_dir": "./o"}), encoding="utf-8")
        res_bad = rp.cmd_validate_config(str(bad_cfg))
        checked += 1
        if res_bad.get("status") != "error":
            errors.append(
                f"CONTRACT-VALIDATE: unknown mode must return status=='error', got {res_bad.get('status')!r}"
            )

        ok_cfg = td_p / "ok.json"
        ok_cfg.write_text(
            json.dumps(
                {
                    "mode": "chart_grammar",
                    "title": "guard_probe",
                    "output_dir": "./o",
                    "panels": [
                        {
                            "panel_id": "a",
                            "x_axis": {"label": "X"},
                            "y1_axis": {"label": "Y"},
                            "layers": [
                                {
                                    "mark": "line_scatter",
                                    "series": [{"name": "S1", "x": [1.0, 2.0, 3.0], "y": [2.0, 4.0, 6.0]}],
                                }
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        res_ok = rp.cmd_validate_config(str(ok_cfg), journal_spec="nature_single_89mm")
        checked += 1
        if res_ok.get("status") != "valid" or int(res_ok.get("warning_count", -1)) != 0:
            errors.append(
                f"CONTRACT-VALIDATE: valid chart_grammar config must return status=='valid' and warning_count==0, "
                f"got status={res_ok.get('status')!r}, warning_count={res_ok.get('warning_count')!r}, warnings={res_ok.get('warnings')!r}"
            )
        if not any(
            f.get("level") == "INFO_EXPORT_SPEC" and "crop='page'" in str(f.get("detail") or "")
            for f in (res_ok.get("findings") or [])
        ):
            errors.append("CONTRACT-EXPORT-ADV: expected INFO_EXPORT_SPEC suggesting crop='page' for nature_single_89mm.")

        # Verify `init-template chart_grammar --data-contract` emits clean data+export contract
        # AND non-`chart_grammar` modes reject `--data-contract` cleanly
        dc_out = td_p / "dc_tpl.json"
        p_dc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "run_pipeline.py"), "init-template", "chart_grammar", "--data-contract", "-o", str(dc_out)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        p_dc_bad = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "run_pipeline.py"), "init-template", "matrix_heatmap", "--data-contract"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        checked += 1
        if p_dc.returncode != 0 or not dc_out.is_file():
            errors.append(f"CONTRACT-TPL: `init-template chart_grammar --data-contract` failed: {p_dc.stdout} {p_dc.stderr}")
        elif p_dc_bad.returncode == 0:
            errors.append("CONTRACT-TPL: `init-template matrix_heatmap --data-contract` must fail rather than emitting 1D XY schema.")
        else:
            dc_obj = json.loads(dc_out.read_text(encoding="utf-8"))
            if not (isinstance(dc_obj.get("data"), dict) and "source" in dc_obj["data"] and isinstance(dc_obj.get("export"), dict)):
                errors.append(f"CONTRACT-TPL: unexpected --data-contract payload: {dc_obj!r}")

        # Verify COM-13 catches f-string `JoinedStr` patterns (`f'label -s -n {obj_name} " ";'` and `f'label -{k} " ";'`)
        com13_rx = dict((c, r) for c, r, _ in COM_STRING_RULES)["COM-13"]
        for sample_fstr in ('f\'label -s -n {obj_name} " ";\'', 'f\'label -{obj_name.lower()} " ";\''):
            t_f = ast.parse(sample_fstr)
            j_node = next(n for n in ast.walk(t_f) if isinstance(n, ast.JoinedStr))
            joined_s = "".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "__EXPR__" for v in j_node.values)
            if not com13_rx.search(joined_s):
                errors.append(f"COM-13-SELFTEST: failed to match reconstructed f-string {joined_s!r}")

        # Misspelled `x_axis.title` must emit WARN_CONFIG_UNKNOWN_KEY pointing to `label`
        typo_hits = val.audit_grammar_config_key_typos(
            {
                "mode": "chart_grammar",
                "panels": [
                    {
                        "panel_id": "a",
                        "x_axis": {"title": "WrongKey"},
                        "layers": [{"mark": "line_scatter", "series": [{"name": "S1", "x": [1.0], "y": [2.0]}]}],
                    }
                ],
            }
        )
        checked += 1
        if not any(
            f.get("level") == "WARN_CONFIG_UNKNOWN_KEY" and f.get("region") == "panels[0].x_axis.title"
            for f in typo_hits
        ):
            errors.append(f"CONTRACT-TYPO: expected WARN_CONFIG_UNKNOWN_KEY on panels[0].x_axis.title, got {typo_hits!r}")

    return {"validate_contracts_checked": checked}


def main() -> int:
    reexec_rc = _ensure_py310_runtime()
    if reexec_rc is not None:
        return reexec_rc

    errors: List[str] = []
    m1 = check_architecture_and_com_lint(errors)
    m2 = check_ssot_and_versions(errors)
    m3 = check_hygiene_and_links(errors)
    m4 = check_validate_blocking_contract(errors)

    summary = {
        "status": "pass" if not errors else "fail",
        "python": sys.version.split()[0],
        "error_count": len(errors),
        **m1,
        **m2,
        **m3,
        **m4,
        "errors": errors,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
