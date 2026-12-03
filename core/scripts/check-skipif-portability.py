#!/usr/bin/env python3
"""Refuse a POSIX-only name where pytest evaluates it at import: a skipif predicate, any
decorator argument (parametrize, marks), a module-level constant.

WHY THIS EXISTS (2026-09-22, g-115-10621). A `skipif` predicate is evaluated at
MODULE SCOPE, so a POSIX-only call inside it raises AttributeError during
COLLECTION on Windows -- which pytest reports as rc=2 for the ENTIRE CHUNK, not
just the offending file. One line in test_owncloud_endpoint_flip.py took chunk
02 of a 4-chunk full suite with it: 772 of 1545 files never ran and the run
emitted `VERDICT: INVALID` after 1h53m.

    @pytest.mark.skipif(os.geteuid() != 0, ...)                      # voids the chunk
    @pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, ...)   # correct

Neither shape is caught by running the file alone -- on a POSIX box both pass.
The behavioural rule is guard-7328.

WIDENED 2026-11-30. The same voiding came from a `parametrize` list holding `signal.SIGHUP` (Windows has no
SIGHUP). `@pytest.mark.skipif(sys.platform == "win32")` on the same test did not help: every decorator argument
is evaluated when the module is imported, and the skipif-only scan above never read it. Chunk 02 of a Windows
full run collected nothing, 17 minutes in, after 7 hours of chunks 00 and 01. guard-7328 already named the whole
class ("any module-scope pytest decorator, marker argument, module-level constant"); the detective was narrower
than the guard. It now reads every decorator and every module-level or class-level statement.

AST, NOT TEXT -- and this is load-bearing, not a style preference. The first
version of this checker scanned for the `skipif` keyword and balanced parens,
and it flagged its OWN docstring and its own test fixtures' string literals: a
text predicate cannot tell code from prose ABOUT code, so any file documenting
the defect becomes a false positive. That is fatal here, because the file most
likely to quote the bad shape is the guard against it (and a permanently-red
check is worse than no check -- guard-329). Parsing decorators as AST nodes
removes the class entirely.

Scope note (guard-5611): the population is a GLOB over the test tree, not a
grep for a naming convention, so a conforming-behaviour / non-conforming-name
file cannot hide from it.

Exit 0 = PASS (or nothing to scan), 1 = FAIL (offending sites named).
"""
import ast
import configparser
import glob
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Attribute accesses that do not exist on Windows, as (module, attr) pairs.
POSIX_ONLY_ATTRS = {
    ("os", "geteuid"), ("os", "getuid"),
    ("os", "getgid"), ("os", "getegid"),
    ("os", "getlogin"),
}
# Windows' signal module defines SIGABRT, SIGFPE, SIGILL, SIGINT, SIGSEGV, SIGTERM and SIGBREAK only.
POSIX_ONLY_ATTRS |= {("signal", name) for name in (
    "SIGHUP", "SIGKILL", "SIGALRM", "SIGUSR1", "SIGUSR2", "SIGPIPE", "SIGQUIT", "SIGCHLD", "SIGCONT",
    "SIGSTOP", "SIGTSTP", "SIGTTIN", "SIGTTOU", "SIGWINCH",
)}
# Modules with no Windows implementation at all: ANY attribute access raises.
POSIX_ONLY_MODULES = {"pwd", "grp", "fcntl", "termios"}


def _import_time_statements(body):
    """Module-level and class-level statements: the ones that run when the module is imported.

    A def's body runs at call time, so it is not read (its decorators are, by `offenders`). An if/try/with/
    for/while block is not read either: a platform branch is how a guard is written, and this does not guess
    at one.
    """
    for stmt in body:
        if isinstance(stmt, ast.ClassDef):
            yield from _import_time_statements(stmt.body)
        elif not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.If, ast.Try, ast.With,
                                   ast.For, ast.While)):
            yield stmt


def _unguarded_posix_calls(node):
    """Names of POSIX-only accesses in this subtree, unless hasattr guards it.

    `hasattr` ANYWHERE in the predicate is the sanctioned guard: the whole
    idiom is `not hasattr(os, "x") or os.x() != 0`, where the short-circuit
    keeps the second operand from ever being evaluated on Windows.
    """
    found = []
    guarded = False
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id == "hasattr":
            guarded = True
        if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name):
            pair = (sub.value.id, sub.attr)
            if pair in POSIX_ONLY_ATTRS or sub.value.id in POSIX_ONLY_MODULES:
                found.append("%s.%s" % pair)
    return [] if guarded else found


def offenders(root):
    """Yield 'path:line (call)' for each decorator or import-time statement with an unguarded call."""
    hits = []
    for path in sorted(glob.glob(os.path.join(root, "**", "*.py"), recursive=True)):
        try:
            src = open(path, encoding="utf-8", errors="replace").read()
            tree = ast.parse(src, filename=path)
        except (OSError, SyntaxError) as exc:
            # A file that will not parse cannot be collected either; that is a
            # separate, louder problem. Report and keep scanning.
            print("WARN: could not parse %s: %s" % (path, exc), file=sys.stderr)
            continue
        evaluated_at_import = [dec for node in ast.walk(tree) for dec in getattr(node, "decorator_list", [])]
        evaluated_at_import += _import_time_statements(tree.body)
        for expr in evaluated_at_import:
            for call in _unguarded_posix_calls(expr):
                hits.append("%s:%d (%s)" % (path.replace("\\", "/"), expr.lineno, call))
    return hits


def _testpaths():
    """The roots pytest.ini declares: what the full suite collects, so what a collection error can void."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(os.path.join(REPO, "pytest.ini"), encoding="utf-8")
    return parser.get("pytest", "testpaths", fallback="").split()


def main():
    # An explicit root is scanned as given; with none, every testpath pytest.ini declares.
    roots = [(a, a) for a in sys.argv[1:]] or [(p, os.path.join(REPO, p)) for p in _testpaths()]
    present = [(shown, path) for shown, path in roots if os.path.isdir(path)]
    if not present:
        print("SKIP: %s not present (nothing to scan)" % ", ".join(shown for shown, _ in roots))
        return 0
    hits = [hit for _, path in present for hit in offenders(path)]
    if hits:
        print("FAIL: unguarded POSIX-only name evaluated at import (a skipif predicate, a decorator "
              "argument such as parametrize, or a module-level constant): AttributeError at "
              "COLLECTION on Windows -> rc=2 voids the whole chunk; guard-7328): "
              + ", ".join(hits))
        return 1
    print("PASS: nothing evaluated at import under %s is POSIX-only" % ", ".join(shown for shown, _ in present))
    return 0


if __name__ == "__main__":
    sys.exit(main())
