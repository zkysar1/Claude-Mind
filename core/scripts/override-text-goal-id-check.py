#!/usr/bin/env python3
"""override-text-goal-id-check -- a fixed duplication-override text must name no goal id.

The duplication gate reads every goal id in a justification as a NAMED match
(gates/goal_duplication.py `_override_scope`): when one of them is among the failing
matches the override turns scoped, and any failing match it does not name still blocks.
A text written when a filer was built cannot name tomorrow's matches, so a goal id in it
arms a silent block on an unattended filer (guard-7472). Provenance belongs in the filed
goal's description or in a code comment, never in the justification.

Walks core/scripts and the world scripts (tests and baseline copies excluded):
  *.py  the value after the flag in a list, tuple or call, `<flag>=<value>`, and the
        value of a "Duplication" dict key (the daemon client's override form), followed
        through constants, concatenation, conditionals, same-file names and, for a parameter,
        the same file's callers
  *.sh  a literal `<flag> "<text>"` or override header, and python heredocs (same walk)

A value that is not fully fixed (a call, a parameter, a format template) is listed as
`unresolved` for a reader; the constant pieces it does hold are checked all the same.

Exit 0 clean, 1 a fixed text names a goal id, 2 nothing could be read.
Usage: py -3 core/scripts/override-text-goal-id-check.py [--json] [--root DIR ...]
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from _paths import WORLD_DIR  # type: ignore  # noqa: E402
from gates.goal_duplication import _override_named_ids  # type: ignore  # noqa: E402  (the gate's own reader)

FLAG = "--override-duplication"
DICT_KEYS = ("Duplication", "X-Mind-Override-Duplication")
_SHELL = re.compile(
    r"""--override-duplication(?:=|(?:[ \t]|\\\n)+)("(?:[^"\\]|\\.)*"|'[^']*')"""
    r"""|X-Mind-Override-Duplication:[ \t]*([^"\n]*)\"""")
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1[^\n]*\n(.*?)^[ \t]*\2[ \t]*$", re.S | re.M)


def _assigned(scope) -> dict:
    """name -> value expressions assigned directly in this scope (nested scopes excluded)."""
    out: dict = {}
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    out.setdefault(target.id, []).append(node.value)
        stack.extend(ast.iter_child_nodes(node))
    return out


def _scopes(node, parents):
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
            yield node


def _passed_to(fn, name: str, calls: dict) -> list:
    """What same-file callers pass for parameter `name` of `fn`, by keyword or position."""
    positional = [p.arg for p in fn.args.posonlyargs + fn.args.args]
    out = []
    for call in calls.get(fn.name, []):
        keyword = [k.value for k in call.keywords if k.arg == name]
        if keyword:
            out += keyword
            continue
        if name not in positional:
            continue
        i = positional.index(name)
        if positional[0] in ("self", "cls") and isinstance(call.func, ast.Attribute):
            i -= 1
        if 0 <= i < len(call.args):
            out.append(call.args[i])
    return out


def _values_of(node: ast.Name, parents, calls) -> list:
    """The expressions a name can hold where it is read: the nearest scope's assignments and,
    when it is a parameter there, what the same file's callers pass."""
    for scope in _scopes(node, parents):
        values = list(_assigned(scope).get(node.id, []))
        if not isinstance(scope, ast.Module):
            a = scope.args
            if node.id in {p.arg for p in a.posonlyargs + a.args + a.kwonlyargs}:
                return values + _passed_to(scope, node.id, calls)
        if values:
            return values
    return []


def _constants(node) -> list:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _resolve(node, parents, calls, seen=frozenset()):
    """(constant pieces, fully fixed) of a justification expression."""
    if node is None:                                   # the flag alone: the value is added elsewhere
        return [], False
    if isinstance(node, ast.Constant):
        return ([node.value], True) if isinstance(node.value, str) else ([], False)
    if isinstance(node, ast.JoinedStr):
        parts = [v.value if isinstance(v, ast.FormattedValue) else v for v in node.values]
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        parts = [node.left, node.right]
    elif isinstance(node, (ast.IfExp, ast.BoolOp)):
        parts = [node.body, node.orelse] if isinstance(node, ast.IfExp) else node.values
    elif isinstance(node, ast.Name):
        parts = [] if id(node) in seen else _values_of(node, parents, calls)   # by node: a
        if not parts:                                                          # caller's variable
            return [], False                                                   # may share the name
        seen = seen | {id(node)}
    else:                                              # a call, a % template, an attribute
        return _constants(node), False
    pieces, fixed = [], True
    for part in parts:
        got, ok = _resolve(part, parents, calls, seen)
        pieces += got
        fixed = fixed and ok
    return pieces, fixed


def _passed_values(tree, parents):
    """(line, value node) for every place this module passes a duplication override."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value in DICT_KEYS:
                    yield value.lineno, value
            continue
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith(FLAG)):
            continue
        parent = parents.get(node)
        tail = node.value[len(FLAG) + 1:] if node.value.startswith(FLAG + "=") else None
        if isinstance(parent, ast.JoinedStr) and tail is not None and parent.values[0] is node:
            yield node.lineno, ast.JoinedStr(values=[ast.Constant(value=tail)] + parent.values[1:])
            continue
        if isinstance(parent, (ast.List, ast.Tuple)):
            seq = parent.elts
        elif isinstance(parent, ast.Call) and getattr(parent.func, "attr", "") != "add_argument":
            seq = parent.args
        else:                                          # a comparison, a definition, a help text
            continue
        if tail is not None:
            yield node.lineno, ast.Constant(value=tail)
        elif node.value == FLAG:
            i = seq.index(node)
            yield node.lineno, (seq[i + 1] if i + 1 < len(seq) else None)


def _python_sites(source: str, offset: int = 0):
    """(line, constant pieces, fully fixed) for each override a python source passes."""
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    calls: dict = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            calls.setdefault(name, []).append(node)
    for line, value in _passed_values(tree, parents):
        pieces, fixed = _resolve(value, parents, calls)
        yield offset + line, pieces, fixed


def _shell_sites(text: str):
    """The same triples for a shell script: python heredocs, then literal flags and headers."""
    rest = text
    for m in _HEREDOC.finditer(text):
        try:
            found = list(_python_sites(m.group(3), offset=text.count("\n", 0, m.start(3))))
        except (SyntaxError, ValueError):
            continue                                   # not python: the literal scan reads it
        yield from found
        rest = rest[:m.start(3)] + re.sub(r"[^\n]", " ", m.group(3)) + rest[m.end(3):]
    rest = re.sub(r"(?m)^[ \t]*#.*$", "", rest)
    for m in _SHELL.finditer(rest):
        quoted, header = m.group(1), m.group(2)
        text_value = header if quoted is None else quoted[1:-1]
        single = quoted is not None and quoted.startswith("'")
        yield rest.count("\n", 0, m.start()) + 1, [text_value], single or "$" not in text_value


def _sources(root: Path):
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).parts[:-1]
        if (path.suffix not in (".py", ".sh") or path.name == Path(__file__).name
                or path.name.startswith("test_")
                or any(p in ("tests", "__pycache__") or p.startswith(".baseline") for p in rel)):
            continue
        yield path


def _label(path: Path) -> str:
    for base, prefix in ((WORLD_DIR, "world/"), (_HERE.parent.parent, "")):
        if base and path.is_relative_to(base):
            return prefix + path.relative_to(base).as_posix()
    return path.as_posix()


def scan(roots) -> dict:
    out = {"findings": [], "unresolved": [], "roots_skipped": [], "unreadable": [],
           "files_scanned": 0, "sites": 0, "fixed_sites": 0}
    for root in roots:
        if not root.is_dir():
            out["roots_skipped"].append(str(root))
            continue
        for path in _sources(root):
            try:
                text = path.read_text(encoding="utf-8")
                if FLAG not in text and "Duplication" not in text:
                    out["files_scanned"] += 1
                    continue
                found = list((_python_sites if path.suffix == ".py" else _shell_sites)(text))
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as e:
                out["unreadable"].append(f"{_label(path)}: {type(e).__name__}")
                continue
            out["files_scanned"] += 1
            for line, pieces, fixed in found:
                site = f"{_label(path)}:{line}"
                ids = sorted(_override_named_ids(" ".join(pieces)))
                out["sites"] += 1
                out["fixed_sites"] += fixed
                if not fixed:
                    out["unresolved"].append(site)
                if ids:
                    out["findings"].append({"site": site, "ids": ids, "fixed": fixed})
    blind = not out["files_scanned"] or not out["sites"]
    out["verdict"] = "blind" if blind else "findings" if out["findings"] else "clean"
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="Emit JSON")
    ap.add_argument("--root", action="append", type=Path,
                    help="Scan this directory instead of core/scripts and the world scripts (repeatable)")
    args = ap.parse_args(argv)
    roots = args.root or [_HERE] + ([Path(WORLD_DIR) / "scripts"] if WORLD_DIR else [])
    out = scan(roots)
    if args.json:
        print(json.dumps(out, indent=1))
    else:
        for f in out["findings"]:
            print(f"GOAL-ID-IN-OVERRIDE: {f['site']} names {', '.join(f['ids'])}")
        for site in out["unresolved"]:
            print(f"UNRESOLVED (read by hand): {site}")
        for miss in out["roots_skipped"] + out["unreadable"]:
            print(f"NOT READ: {miss}")
        print(f"{out['verdict'].upper()}: {len(out['findings'])} of {out['sites']} override site(s) name a "
              f"goal id ({out['fixed_sites']} fixed, {len(out['unresolved'])} unresolved, "
              f"{out['files_scanned']} files read)")
    return {"clean": 0, "findings": 1, "blind": 2}[out["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
