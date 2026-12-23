"""No test reloads a module in place inside the shared pytest process.

The full-suite runner puts core/scripts/tests, core/tests/gates and mind_api/tests
into ONE pytest process per chunk, so whatever one test leaves behind in a module
is what every later test in that chunk sees. importlib.reload(m) re-runs m inside
its existing module object, and two things follow:

1. Every class m defines becomes a NEW class object, while every module that
   bound the old one by name (`from m import Cls`) keeps the old one, so
   isinstance() and `except Cls` turn false in tests that run much later. On
   2026-12-16 a reload of storage_backend made the daemon's store endpoint read
   its own local backend as not local for the rest of the chunk, and two erase
   tests in another test tree answered 409 erase_not_local (fixed in 921907f7ee).
2. Every module-level cache starts over and is refilled from the test's fake
   inputs, and monkeypatch does not undo that at teardown: it restores only what
   it set itself.

Reset what a test needs through monkeypatch instead, for example
monkeypatch.setattr(mod, "_CACHE", mod._UNSET), which teardown undoes. A reload
that is genuinely needed goes in ALLOWED with the reason it is safe.
"""
from __future__ import annotations

import ast
import functools
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
ROOTS = ("core/scripts/tests", "core/tests/gates", "mind_api/tests")

# (repo-relative file, the reloaded expression as written) -> why it is safe.
ALLOWED = {
    ("core/scripts/tests/test_body_row_reaper.py", "_paths"):
        "_paths defines no class, and the test reloads it again in a finally, so its "
        "constants hold the real values again before the next test runs",
    ("mind_api/tests/concurrency_stress.py", "sys.modules['_paths']"):
        "a standalone script that runs as its own process; pytest never collects it",
    ("mind_api/tests/concurrency_stress.py", "sys.modules['_fileops']"):
        "the same standalone script",
}


def reload_calls(source: str):
    """(line, reloaded expression) for each importlib.reload call, aliases included.

    Reads the syntax tree, so a reload named in a comment or a string is not a call.
    """
    tree = ast.parse(source)
    aliases = {
        a.asname or a.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "importlib"
        for a in node.names
        if a.name == "reload"
    }
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        by_module = (isinstance(f, ast.Attribute) and f.attr == "reload"
                     and isinstance(f.value, ast.Name) and f.value.id == "importlib")
        by_alias = isinstance(f, ast.Name) and f.id in aliases
        if by_module or by_alias:
            yield node.lineno, (ast.unparse(node.args[0]) if node.args else "")


@functools.lru_cache(maxsize=1)
def _scan():
    # Another suite's scratch repo (tests/_tmp_*, gitignored) can vanish mid-walk.
    files = sorted(p for root in ROOTS for p in (REPO / root).rglob("*.py")
                   if "/_tmp_" not in p.relative_to(REPO).as_posix())
    found = []
    for path in files:
        try:
            calls = list(reload_calls(path.read_text(encoding="utf-8")))
        except SyntaxError:
            continue  # a file that does not parse cannot be imported, so it reloads nothing
        rel = path.relative_to(REPO).as_posix()
        found.extend((rel, line, expr) for line, expr in calls)
    return len(files), tuple(found)


def test_the_detector_finds_both_call_shapes_and_skips_text():
    src = (
        "import importlib\n"
        "from importlib import reload as again\n"
        "importlib.reload(first)\n"
        "again(second)\n"
        "# importlib.reload(in_a_comment)\n"
        "note = 'importlib.reload(in_a_string)'\n"
    )
    assert [expr for _, expr in reload_calls(src)] == ["first", "second"]


def test_no_test_reloads_a_module_in_place():
    n_files, found = _scan()
    assert n_files > 1000, "the scan read %d files: the roots are wrong, not the trees clean" % n_files
    bad = ["%s:%d: importlib.reload(%s)" % c for c in found if (c[0], c[2]) not in ALLOWED]
    assert not bad, (
        "in-place module reload in a test; reset the state with monkeypatch instead "
        "(this file's docstring says why):\n  " + "\n  ".join(bad))


def test_every_allowance_still_matches_a_call():
    _, found = _scan()
    used = {(rel, expr) for rel, _, expr in found}
    stale = sorted(k for k in ALLOWED if k not in used)
    assert not stale, "ALLOWED entries with no matching reload call; remove them: %s" % stale
