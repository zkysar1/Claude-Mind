#!/usr/bin/env python3
"""Import-closure check for a framework copy ().

promotion-preflight compares files one at a time. A taken .py can still import,
at module level, a sibling the target lacks (or keeps at an older version), and
the copy then breaks every consumer at import time. This check walks each taken
file's imports against the tree the target will hold AFTER the copy: a taken
file's source version, a kept (keep-prod-ahead) file's target version, every
other target file as it is.

  unresolved_imports      module-level imports outside any try/function: the
                          file dies at import. Exit 1.
  unparseable_files       a taken file the check cannot read or parse. It cannot
                          be judged, so it fails the check. Exit 1.
  advisory_lazy_imports   imports inside a function or a try block: they degrade
                          by design, never fail the check, and each names what
                          it disables.

A module is a candidate sibling only when it resolves to a file in the SOURCE
tree (search path: the importing file's directory, core/scripts, the repo
root); anything else is stdlib or third-party and is not judged.

    py -3 core/scripts/promotion_import_closure.py --source S --target T \
        [--taken REL ...] [--kept REL ...] [--json]

With no --taken, every source .py under core/scripts and mind_api/src that is
not --kept is taken (a whole-release copy).
"""
from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

SEARCH_DIRS = ("core/scripts", "")  # after the importing file's own directory
SCAN_ROOTS = ("core/scripts", "mind_api/src")


def _provider_candidates(importer_rel: str, module: str, level: int) -> list[str]:
    """Repo-relative paths a module could be, in resolution order."""
    parts = module.split(".") if module else []
    bases: list[str] = []
    here = str(Path(importer_rel).parent.as_posix())
    if level:
        up = Path(importer_rel).parent
        for _ in range(level - 1):
            up = up.parent
        bases = [up.as_posix()]
    else:
        bases = [here] + [d for d in SEARCH_DIRS if d != here]
    out = []
    for b in bases:
        stem = "/".join(p for p in (b if b != "." else "", *parts) if p)
        if not stem:
            continue
        out.append(stem + ".py")
        out.append(stem + "/__init__.py")
    return out


def _top_level_names(tree: ast.Module) -> tuple[set[str], bool]:
    """Names bound at module scope (through if/try/with), and whether the module
    can bind names this walk cannot see (star import, module __getattr__)."""
    names: set[str] = set()
    dynamic = False

    def walk(body):
        nonlocal dynamic
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(n.name)
                if n.name == "__getattr__":
                    dynamic = True
            elif isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                tgts = n.targets if isinstance(n, ast.Assign) else [n.target]
                for t in tgts:
                    for x in ast.walk(t):
                        if isinstance(x, ast.Name):
                            names.add(x.id)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    if a.name == "*":
                        dynamic = True
                    else:
                        names.add((a.asname or a.name).split(".")[0])
            elif isinstance(n, ast.If):
                walk(n.body); walk(n.orelse)
            elif isinstance(n, ast.Try):
                walk(n.body); walk(n.orelse); walk(n.finalbody)
                for h in n.handlers:
                    walk(h.body)
            elif isinstance(n, (ast.With, ast.For, ast.While)):
                walk(n.body)
    walk(tree.body)
    return names, dynamic


def _imports(tree: ast.Module):
    """Yield (node, lazy_kind, disables). lazy_kind: None = hard module-level;
    'try' = module-level try guard; 'function' = inside a function body."""
    def walk(body, fn, in_try):
        for n in body:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                kind = "function" if fn else ("try" if in_try else None)
                yield n, kind, fn
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield from walk(n.body, n.name, in_try)
            elif isinstance(n, ast.ClassDef):
                yield from walk(n.body, fn, in_try)
            elif isinstance(n, ast.If):
                t = n.test
                if isinstance(t, ast.Name) and t.id == "TYPE_CHECKING" or (
                        isinstance(t, ast.Attribute) and t.attr == "TYPE_CHECKING"):
                    continue
                yield from walk(n.body, fn, in_try)
                yield from walk(n.orelse, fn, in_try)
            elif isinstance(n, ast.Try):
                yield from walk(n.body, fn, True)
                yield from walk(n.orelse, fn, in_try)
                yield from walk(n.finalbody, fn, in_try)
                for h in n.handlers:
                    yield from walk(h.body, fn, in_try)
            elif isinstance(n, (ast.With, ast.For, ast.While)):
                yield from walk(n.body, fn, in_try)
    yield from walk(tree.body, None, False)


def check_import_closure(source, target, taken_paths, kept_paths=()):
    source, target = Path(source), Path(target)
    taken = {p for p in taken_paths if p.endswith(".py")}
    kept = set(kept_paths)
    taken -= kept
    cache: dict[str, tuple[set[str], bool] | None] = {}

    def post_state(rel: str) -> Path | None:
        """The file the target will hold at rel after the copy."""
        if rel in taken and (source / rel).is_file():
            return source / rel
        if (target / rel).is_file():
            return target / rel
        return None

    def names_of(rel: str):
        if rel not in cache:
            p = post_state(rel)
            try:
                cache[rel] = _top_level_names(ast.parse(p.read_text(encoding="utf-8"))) if p else None
            except (SyntaxError, UnicodeDecodeError, OSError):
                cache[rel] = None
        return cache[rel]

    unresolved, lazy, unparseable = [], [], []
    for rel in sorted(taken):
        sp = source / rel
        try:
            tree = ast.parse(sp.read_text(encoding="utf-8"))
        except OSError as e:
            # a taken file the walk cannot judge is a finding: dropping it read as ok
            unparseable.append({"file": rel, "line": None, "reason": f"unreadable: {type(e).__name__}"})
            continue
        except (SyntaxError, ValueError) as e:  # UnicodeDecodeError is a ValueError
            unparseable.append({"file": rel, "line": getattr(e, "lineno", None),
                                "reason": f"does not parse: {type(e).__name__}: {getattr(e, 'msg', None) or e}"})
            continue
        for node, kind, fn in _imports(tree):
            if isinstance(node, ast.Import):
                wants = [(a.name, None) for a in node.names]
            else:
                mod = node.module or ""
                wants = [(mod, a.name) for a in node.names if a.name != "*"] or [(mod, None)]
            for module, name in wants:
                # Every provider the SOURCE tree could resolve this to: sys.path is
                # edited at runtime (a script puts core/scripts first), so the import
                # is satisfied when ANY candidate holds the module and the name.
                lvl = getattr(node, "level", 0) or 0
                said = module or name  # "from . import sib" has no module part: the name is the module
                provs = [c for c in _provider_candidates(rel, module, lvl) if (source / c).is_file()]
                if not provs and name is not None:
                    subs = [c for c in _provider_candidates(rel, module + "." + name, lvl)
                            if (source / c).is_file()]
                    if subs:
                        provs, name = subs, None
                if not provs:
                    continue  # no source file: stdlib or third-party, not ours to judge
                reasons = []
                for prov in provs:
                    if post_state(prov) is None:
                        reasons.append((prov, f"module {said} is absent at the target after the copy (needs {prov})"))
                        continue
                    if name is not None:
                        got = names_of(prov)
                        if got is not None and not got[1] and name not in got[0]:
                            sub = _provider_candidates(rel, module + "." + name, lvl)
                            if not any(post_state(c) for c in sub):
                                reasons.append((prov, f"{prov} at the target lacks the name {name}"))
                                continue
                    reasons = []  # this candidate satisfies the import
                    break
                if not reasons:
                    continue
                prov, reason = reasons[0]
                row = {"file": rel, "line": node.lineno, "module": said, "name": name,
                       "provider": prov, "reason": reason, "keep_row": prov in kept}
                if kind is None:
                    unresolved.append(row)
                else:
                    row["guard"] = kind
                    row["disables"] = fn or "module-level try guard (degrades by design)"
                    lazy.append(row)
    return {"unresolved_imports": unresolved, "unparseable_files": unparseable,
            "advisory_lazy_imports": lazy,
            "keep_providers": sorted({r["provider"] for r in unresolved if r["keep_row"]}),
            "taken_count": len(taken), "ok": not (unresolved or unparseable)}


def in_scope(rel: str) -> bool:
    """A repo-relative .py the check judges as an importer: under a scan root, not a
    test, not a cache. Only the repo-relative path decides, so a checkout that sits
    under a directory named tests keeps its whole tree."""
    parts = rel.split("/")
    return (rel.endswith(".py") and any(rel.startswith(r + "/") for r in SCAN_ROOTS)
            and "tests" not in parts and "__pycache__" not in parts)


def _default_taken(source: Path) -> list[str]:
    out = []
    for root in SCAN_ROOTS:
        base = source / root
        if base.is_dir():
            out += [r for r in (p.relative_to(source).as_posix() for p in base.rglob("*.py")) if in_scope(r)]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--source", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--taken", action="append", default=[], help="repo-relative path the copy takes")
    ap.add_argument("--kept", action="append", default=[], help="repo-relative path the target keeps (keep-prod-ahead)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    src, tgt = Path(a.source), Path(a.target)
    if not src.is_dir() or not tgt.is_dir():
        print("ERROR: --source and --target must be existing directories", file=sys.stderr)
        return 2
    taken = a.taken or _default_taken(src)
    res = check_import_closure(src, tgt, taken, a.kept)
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"import-closure: {res['taken_count']} taken .py, {len(res['unresolved_imports'])} unresolved, "
              f"{len(res['unparseable_files'])} unparseable, {len(res['advisory_lazy_imports'])} advisory")
        for r in res["unparseable_files"]:
            print(f"  UNPARSEABLE {r['file']}{':' + str(r['line']) if r['line'] else ''} {r['reason']}")
        for r in res["unresolved_imports"]:
            k = "  [kept by a keep-prod-ahead row]" if r["keep_row"] else ""
            print(f"  UNRESOLVED {r['file']}:{r['line']} {r['reason']}{k}")
        for r in res["advisory_lazy_imports"]:
            print(f"  advisory   {r['file']}:{r['line']} {r['reason']}; disables {r['disables']}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
