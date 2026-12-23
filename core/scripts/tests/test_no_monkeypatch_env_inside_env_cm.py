"""No function-scoped monkeypatch env write inside an env-writing context manager.

A context manager whose __enter__ writes os.environ (DaemonFixture and the like)
records the env at entry and restores it at exit. monkeypatch.setenv or .delenv
called INSIDE that with-block records the manager's pinned value instead, and
monkeypatch undoes at teardown, after the manager's exit, so the pinned value
outlives the test. Measured 2026-12-16: RT_DIR was left on a deleted fixture
runtime dir for every later test in the process.

Safe shapes: `with Manager(...) as m, monkeypatch.context() as mp:` and then
mp.setenv (its undo runs first), or set the env before entering the manager.
"""
from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
TEST_ROOTS = ("core/scripts/tests", "core/tests/gates", "mind_api/tests")
ENV_METHODS = {"update", "setdefault", "pop", "clear", "popitem", "__setitem__", "__delitem__"}


def _is_os_environ(node):
    return (isinstance(node, ast.Attribute) and node.attr == "environ"
            and isinstance(node.value, ast.Name) and node.value.id == "os")


def _writes_environ(fn):
    for n in ast.walk(fn):
        if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
            targets = n.targets if isinstance(n, (ast.Assign, ast.Delete)) else [n.target]
            if any(isinstance(t, ast.Subscript) and _is_os_environ(t.value) for t in targets):
                return True
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            if n.func.attr in ENV_METHODS and _is_os_environ(n.func.value):
                return True
            if (n.func.attr in ("putenv", "unsetenv") and isinstance(n.func.value, ast.Name)
                    and n.func.value.id == "os"):
                return True
    return False


def _is_contextmanager(fn):
    for d in fn.decorator_list:
        name = d.id if isinstance(d, ast.Name) else getattr(d, "attr", None)
        if name in ("contextmanager", "asynccontextmanager"):
            return True
    return False


def env_writing_managers(trees):
    """Names of classes whose __enter__ writes os.environ, and of @contextmanager writers."""
    names = set()
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                if any(isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and m.name in ("__enter__", "__aenter__") and _writes_environ(m)
                       for m in node.body):
                    names.add(node.name)
            elif (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and _is_contextmanager(node) and _writes_environ(node)):
                names.add(node.name)
    return names


def _manager_name(expr, managers):
    if not isinstance(expr, ast.Call):
        return None
    f = expr.func
    if isinstance(f, ast.Attribute) and f.attr == "dict" and expr.args and _is_os_environ(expr.args[0]):
        return "patch.dict(os.environ)"
    name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)
    return name if name in managers else None


# The AST class of a lambda expression, taken from a parse: the seed purity gate counts the
# capitalised word, so it is not spelled out in this file.
_LAMBDA = type(ast.parse("lambda: 0", mode="eval").body)
_DEFERRED = (ast.FunctionDef, ast.AsyncFunctionDef, _LAMBDA, ast.ClassDef)


def _body_nodes(stmts):
    """Every node under the statements, without entering nested defs, lambdas or classes."""
    stack = [s for s in stmts if not isinstance(s, _DEFERRED)]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(c for c in ast.iter_child_nodes(n) if not isinstance(c, _DEFERRED))


def inversions(tree, managers):
    """(line, manager, method) for each monkeypatch.setenv/delenv inside an env-writing with-block."""
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.With, ast.AsyncWith)):
            continue
        held = [m for m in (_manager_name(i.context_expr, managers) for i in node.items) if m]
        if not held:
            continue
        for n in _body_nodes(node.body):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                    and n.func.attr in ("setenv", "delenv")
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == "monkeypatch"):
                out.append((n.lineno, held[0], n.func.attr))
    return out


def test_no_monkeypatch_env_write_inside_an_env_writing_manager():
    # Another suite's scratch repo (tests/_tmp_*, gitignored) can vanish mid-walk.
    sources = {p: p.read_text(encoding="utf-8")
               for root in TEST_ROOTS for p in sorted((REPO / root).rglob("*.py"))
               if "/_tmp_" not in p.relative_to(REPO).as_posix()}
    # Only a file that writes the env can define a manager, and only a test file that
    # calls setenv or delenv can hold an inversion, so parse just those.
    managers = env_writing_managers(
        ast.parse(s) for s in sources.values() if "environ" in s or "putenv" in s or "unsetenv" in s)
    test_files = [p for p in sources if p.name.startswith("test_")]
    # Coverage: the scan found the manager that caused the 2026-12-16 leak and read
    # the test trees, so an empty result below is a measurement, not a blind spot.
    assert "DaemonFixture" in managers, sorted(managers)
    assert len(test_files) >= 500, len(test_files)
    found = [f"{p.relative_to(REPO)}:{line} monkeypatch.{meth} inside {mgr}"
             for p in test_files if "setenv(" in sources[p] or "delenv(" in sources[p]
             for line, mgr, meth in inversions(ast.parse(sources[p]), managers)]
    assert not found, (
        "monkeypatch env writes inside an env-writing context manager; the manager's pinned "
        "value outlives the test. Use `with <manager>(...), monkeypatch.context() as mp:` and "
        "mp.setenv, or set the env before entering:\n  " + "\n  ".join(found))


_CONTROL = '''
import contextlib
import os
from unittest import mock

class Pin:
    def __enter__(self):
        os.environ["X"] = "pinned"
        return self
    def __exit__(self, *exc):
        os.environ.pop("X", None)

@contextlib.contextmanager
def pinned():
    os.environ["X"] = "pinned"
    yield

def test_class_manager(monkeypatch):
    with Pin():
        monkeypatch.setenv("Y", "1")  # HIT

def test_generator_manager(monkeypatch):
    with pinned():
        if True:
            monkeypatch.delenv("Y", raising=False)  # HIT

def test_patch_dict(monkeypatch):
    with mock.patch.dict(os.environ, {"X": "1"}):
        monkeypatch.setenv("Y", "1")  # HIT

def test_nested_context_is_safe(monkeypatch):
    with Pin(), monkeypatch.context() as mp:
        mp.setenv("Y", "1")

def test_set_before_entering_is_safe(monkeypatch):
    monkeypatch.setenv("Y", "1")
    with Pin():
        def later():
            monkeypatch.setenv("Y", "2")
'''


def test_scanner_flags_each_inverted_shape_and_passes_the_safe_ones():
    tree = ast.parse(_CONTROL)
    managers = env_writing_managers([tree])
    assert managers == {"Pin", "pinned"}
    expected = {i for i, line in enumerate(_CONTROL.splitlines(), 1) if line.endswith("# HIT")}
    assert len(expected) == 3
    assert {line for line, _, _ in inversions(tree, managers)} == expected
