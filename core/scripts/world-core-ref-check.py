#!/usr/bin/env python3
"""world-core-ref-check.py -- advisory check: does a world script call a core/scripts
name that origin/main does not have? (g-391-52, rb-13311, guard-4099)

WHY: the world store carries a world/scripts/*.py to every box within seconds, while the
core/scripts function it calls may still sit on a worker carrier ref. Its author's tests
pass on the box that holds the commit; every other box then runs a caller of a missing
name and exits 1. This check resolves each module the script imports from core/scripts,
lists the names it references on that module, and compares them with the top-level
names of the module as REF holds it (git show REF:core/scripts/<mod>.py, parsed with ast).

ADVISORY: exit 0 whatever it finds, unless --strict. Measure how often it fires before
any refusal is wired. A name the AST cannot see (setattr, star-import, module-level
__getattr__) is treated as present: under-reporting is the safe direction here.
Only static `import mod` / `from mod import name` references are resolved. A script that
loads a core module through importlib and guards the read itself (heartbeat-flags.py after
g-391-53) is invisible to this check by design, and is not a finding.
Only `.py` files are resolved. The caller passes every changed code file, shell and config
included; those are out of scope, so they read as no findings and never as `unparsed` (g-391-54).
"""
import argparse
import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORE = "core/scripts"


def top_level_names(src):
    """Top-level names a module defines, or None when names cannot be enumerated."""
    tree = ast.parse(src)
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                for n in ast.walk(t):
                    if isinstance(n, ast.Name):
                        names.add(n.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                if a.name == "*":
                    return None
                names.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
            # names bound inside guarded blocks still count as defined
            for n in ast.walk(node):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(n.name)
                elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    names.add(n.id)
                elif isinstance(n, (ast.Import, ast.ImportFrom)):
                    for a in n.names:
                        if a.name == "*":
                            return None
                        names.add((a.asname or a.name).split(".")[0])
    if "__getattr__" in names:
        return None
    return names


def git_show(root, ref, rel):
    p = subprocess.run(["git", "-C", str(root), "show", f"{ref}:{rel}"],
                       capture_output=True, text=True)
    return p.stdout if p.returncode == 0 else None


def references(tree, core_mods):
    """(module, name, lineno) for every name the script takes from a core module."""
    out = []
    aliases = {}  # local alias -> module
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in core_mods:
                    aliases[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in core_mods:
            for a in node.names:
                if a.name != "*":
                    out.append((node.module, a.name, node.lineno))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id in aliases
                and not (node.attr.startswith("__") and node.attr.endswith("__"))):
            # dunder attributes (__file__, __name__, __doc__) belong to every module, never a finding
            out.append((aliases[node.value.id], node.attr, node.lineno))
    return out


def check_file(path, root, ref):
    if Path(path).suffix != ".py":
        return []
    findings = []
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError) as e:
        return [{"file": str(path), "line": 0, "module": "", "name": "",
                 "kind": "unparsed", "detail": str(e)[:120]}]
    core_dir = Path(root) / CORE
    core_mods = {p.stem for p in core_dir.glob("*.py")}
    cache = {}
    for mod, name, line in references(tree, core_mods):
        if mod not in cache:
            src = git_show(root, ref, f"{CORE}/{mod}.py")
            cache[mod] = "absent" if src is None else top_level_names(src)
        have = cache[mod]
        if have == "absent":
            findings.append({"file": str(path), "line": line, "module": mod, "name": name,
                             "kind": "module-missing-from-ref"})
        elif have is not None and name not in have:
            findings.append({"file": str(path), "line": line, "module": mod, "name": name,
                             "kind": "name-missing-from-ref"})
    seen, uniq = set(), []
    for f in findings:
        k = (f["file"], f["line"], f["module"], f["name"], f["kind"])
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    return uniq


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="+")
    ap.add_argument("--ref", default="origin/main")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--strict", action="store_true", help="exit 1 when anything is found")
    a = ap.parse_args(argv)
    ok = subprocess.run(["git", "-C", a.root, "rev-parse", "--verify", "--quiet", f"{a.ref}^{{commit}}"],
                        capture_output=True, text=True)
    if ok.returncode != 0:
        # an unreadable ref would otherwise report EVERY core module as missing from it
        print(f"[world-core-ref-check] ERROR: ref {a.ref!r} does not resolve in {a.root}; nothing checked",
              file=sys.stderr)
        return 2
    total = 0
    for f in a.files:
        for r in check_file(f, a.root, a.ref):
            total += 1
            print(f"{r['file']}:{r['line']}: {r['kind']}: {r['module']}.{r['name']} "
                  f"not in {a.ref} core/scripts/{r['module']}.py (rb-13311)"
                  if r["kind"] != "unparsed" else
                  f"{r['file']}: unparsed: {r['detail']}")
    print(f"[world-core-ref-check] files={len(a.files)} findings={total} ref={a.ref}")
    return 1 if (a.strict and total) else 0


if __name__ == "__main__":
    sys.exit(main())
