"""core/scripts and mind_api/src stay importable on Python 3.9 (guard-6219).

An annotation like "str | None" is evaluated when its def runs, and Python 3.9 has no "|" between types:
the module dies at import. The import of annotations from __future__ leaves them unevaluated. This
reads the source, so it holds on a box that has no Python 3.9.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _annotations(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        a = node.args
        args = [*a.posonlyargs, *a.args, *a.kwonlyargs, *filter(None, (a.vararg, a.kwarg))]
        return [x.annotation for x in args if x.annotation] + ([node.returns] if node.returns else [])
    return [node.annotation] if isinstance(node, ast.AnnAssign) else []


def evaluated_unions(source):
    """The lines whose annotation holds a "|" that runs at import; [] with the __future__ import."""
    tree = ast.parse(source)
    if any(isinstance(n, ast.ImportFrom) and n.module == "__future__"
           and any(a.name == "annotations" for a in n.names) for n in tree.body):
        return []
    return sorted({n.lineno for n in ast.walk(tree) for a in _annotations(n)
                   if any(isinstance(x, ast.BinOp) and isinstance(x.op, ast.BitOr) for x in ast.walk(a))})


def test_the_scan_sees_a_planted_union_and_the_import_that_settles_it():
    planted = "def f(a: int) -> str | None:\n    return None\n"
    assert evaluated_unions(planted) == [1]
    assert evaluated_unions("from __future__ import annotations\n" + planted) == []
    assert evaluated_unions("def f() -> \"str | None\":\n    x = 1 | 2\n    return None\n") == []


def test_no_module_evaluates_a_type_union_at_import():
    files = [p for top in ("core/scripts", "mind_api/src") for p in (ROOT / top).rglob("*.py")
             if "tests" not in p.parts]
    assert len(files) > 500, "the scan read too few files to mean anything"
    bad = {p.relative_to(ROOT).as_posix(): hit for p in files
           if (hit := evaluated_unions(p.read_text(encoding="utf-8")))}
    assert bad == {}
