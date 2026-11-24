#!/usr/bin/env python3
"""_scoped_triage -- label every red of a run-scoped-suite FAIL ().

`run-scoped-suite.sh --triage` calls this on a pytest FAIL. It prints three
labels per red, and run-full-suite-after-deep-code.md accepts the FAIL for the
fast tier only when EVERY red carries all three:

  (i)   PRE-EXISTING -- re-run alone in one copy of the tree, the test fails the
        same way without the change as with it, and as it failed in the scoped
        run (rb-12410's A/B, run by the tool, kept in one tree per rb-9464). A
        change git does not hold cannot be left out of the copy: no A/B
  (ii)  OWNED -- an open goal names the failing TEST, not just its file
        (guard-1801), read through run-full-suite.py's ownership join
  (iii) OUTSIDE THE CHANGE -- the test file is unchanged, and nothing the test
        reaches names a changed file or sweeps a directory that could list one

WHY: criterion (a) used to read "verdict is PASS", which is a property of the
SELECTION, not of the change (rb-11248). One standing red in a commonly selected
file denied the fast tier to every later change that selected it, and clearing
it by hand took about an hour (measured 2026-10-22: 23 standing reds, none new).

WHAT THE TRIAGE CANNOT ESTABLISH FAILS CLOSED -- an unparseable log, a test it
cannot find, a fixture it cannot resolve, a base copy that would not build, an
open queue that would not read. Each reads as the condition NOT met, which
leaves the full tier owed, exactly as before. A label it DID establish can
still be wrong where the reach check is blind, because that check reads the
test and does not run it: it misses a sweep inside a helper the test calls, a
program the test runs, a path built at runtime, and a changed conftest.py the
red's fixture comes from. A standing red that is already owned is pre-existing
and owned by the same fact, so the reach check is the only barrier. Criteria
(b) to (d) of run-full-suite-after-deep-code.md stay the caller's: this module
does not enforce (d).

Rationale (why the reach check is static, why the base copy cannot see the
daemon, what risk remains): core/config/rationale/run-full-suite-after-deep-code.md
"""

from __future__ import annotations

import ast
import filecmp
import fnmatch
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import _paths

# More reds than this is not a standing red or two in someone else's file, and
# the node ids would also crowd the command line. The full tier is owed.
MAX_REDS = 150

_BUILTIN_FIXTURES = frozenset({
    "request", "tmp_path", "tmp_path_factory", "tmpdir", "tmpdir_factory",
    "monkeypatch", "capsys", "capsysbinary", "capfd", "capfdbinary", "caplog",
    "recwarn", "pytestconfig", "cache", "record_property", "record_xml_attribute",
    "record_testsuite_property", "doctest_namespace", "testdir", "pytester",
    "subtests", "worker_id"})


class TriageError(Exception):
    """A step that could not run. The caller records it and fails closed."""


# ── the reds ─────────────────────────────────────────────────────────────────

def _failing_keys(xml_path: Path) -> set:
    """(classname, name) of every testcase with a failure or an error."""
    try:
        cases = ET.parse(xml_path).getroot().iter("testcase")
    except (OSError, ET.ParseError) as exc:
        raise TriageError(f"no readable JUnit report at {xml_path.name} ({type(exc).__name__})")
    return {(c.get("classname", ""), c.get("name", "")) for c in cases
            if c.find("failure") is not None or c.find("error") is not None}


def parse_reds(log_text: str, xml_path: Path):
    """(node ids, problem). The names come from the run's -rfE lines, and they
    must match the failing testcases of the run's own JUnit report: under this
    repo's `addopts = -q` plus the runner's -q, pytest prints no closing
    "N failed" line (verbosity -2), so the report is the only count there is."""
    reds = []
    for raw in log_text.splitlines():
        line = raw.strip()
        if not line.startswith(("FAILED ", "ERROR ")):
            continue
        node = line.partition(" ")[2].split(" - ", 1)[0].strip().replace("\\", "/")
        if "::" not in node:
            return [], (f"pytest reported an error outside any test ({node}): "
                        "a collection or import error has no test to label")
        if node not in reds:
            reds.append(node)
    try:
        failing = _failing_keys(xml_path)
    except TriageError as exc:
        return [], str(exc)
    named = {_junit_key(n) for n in reds}
    if named != failing:
        return [], (f"the log names {len(named)} failing test(s) but the run's JUnit "
                    f"report holds {len(failing)} ({len(failing - named)} unnamed, "
                    f"{len(named - failing)} not in the report): the reds cannot be listed")
    if not reds:
        return [], "pytest failed but its JUnit report holds no failing test"
    if len(reds) > MAX_REDS:
        return [], f"{len(reds)} reds is more than the {MAX_REDS} this triage takes"
    return reds, None


# ── (iii) does the test reach the change? ────────────────────────────────────

def spellings(files, variants):
    """(file, basenames, module stem) for each changed file. `variants` is
    run-scoped-suite's own _variants, so selection and triage spell a file the
    same way. A package's __init__.py is spelled by its package name."""
    out = []
    for f in files:
        p = Path(f)
        if p.name == "__init__.py":
            out.append((f, {f"{p.parent.name}/__init__.py"}, p.parent.name))
            continue
        names, stem = variants(f)
        out.append((f, set(names), stem))
    return out


def _chain(node) -> str:
    """'pytest.mark.parametrize' for an Attribute/Name chain, '' otherwise."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _fixture_info(fn):
    """(is_fixture, autouse, fixture name) for a def."""
    for dec in fn.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if _chain(target).split(".")[-1] not in ("fixture", "yield_fixture"):
            continue
        autouse, name = False, fn.name
        if isinstance(dec, ast.Call):
            for kw in dec.keywords:
                if kw.arg == "autouse" and isinstance(kw.value, ast.Constant):
                    autouse = bool(kw.value.value)
                elif (kw.arg == "name" and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)):
                    name = kw.value.value
        return True, autouse, name
    return False, False, None


def _bound_names(stmt) -> set:
    """Names a module-level statement binds. A compound statement (if, try,
    with, for) binds everything bound anywhere in its body."""
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {stmt.name}
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return {a.asname or a.name.split(".")[0] for a in stmt.names if a.name != "*"}
    if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        return {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    out = set()
    for child in ast.iter_child_nodes(stmt):
        if isinstance(child, ast.stmt):
            out |= _bound_names(child)
        elif isinstance(child, ast.excepthandler):
            for s in child.body:
                out |= _bound_names(s)
    return out


def _module_defs(stmt):
    """Defs at module level, including inside a top-level if/try."""
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield stmt
        return
    if isinstance(stmt, ast.ClassDef):
        return
    for child in ast.iter_child_nodes(stmt):
        if isinstance(child, ast.stmt):
            yield from _module_defs(child)
        elif isinstance(child, ast.excepthandler):
            for s in child.body:
                yield from _module_defs(s)


class _Module:
    """One parsed source file: its module-level bindings and its fixtures."""

    def __init__(self, path: Path):
        self.path = path
        self.tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        self.bindings, self.fixtures, self.autouse, self.pytestmark = {}, {}, [], []
        for stmt in self.tree.body:
            names = _bound_names(stmt)
            for name in names:
                self.bindings.setdefault(name, []).append(stmt)
            if "pytestmark" in names:
                self.pytestmark.append(stmt)
            for fn in _module_defs(stmt):
                is_fx, auto, fx_name = _fixture_info(fn)
                if is_fx:
                    self.fixtures.setdefault(fx_name, []).append(fn)
                    if auto:
                        self.autouse.append(fn)


class ReachCache:
    """Parsed modules, shared across the reds of one triage."""

    def __init__(self):
        self._mods = {}

    def module(self, path: Path) -> _Module:
        key = str(path.resolve())
        if key not in self._mods:
            self._mods[key] = _Module(path)
        return self._mods[key]


def _docstring_ids(node) -> set:
    ids = set()
    for n in ast.walk(node):
        body = getattr(n, "body", None)
        if (isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            ids.add(id(body[0].value))
    return ids


def _tokens(node):
    """(identifiers, string constants) in `node`. Comments never reach the AST
    and docstrings are left out: prose does not run, and prose mentions are how
    unrelated files get selected in the first place (rb-12410, rb-100154)."""
    skip = _docstring_ids(node)
    idents, strings = set(), []
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            idents.add(n.id)
        elif isinstance(n, ast.Attribute):
            idents.add(n.attr)
        elif isinstance(n, ast.arg):
            idents.add(n.arg)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            idents.add(n.name)
        elif isinstance(n, ast.alias):
            idents.update(n.name.split("."))
            if n.asname:
                idents.add(n.asname)
        elif isinstance(n, ast.ImportFrom) and n.module:
            idents.update(n.module.split("."))
        elif isinstance(n, ast.keyword) and n.arg:
            idents.add(n.arg)
        elif isinstance(n, ast.Constant) and id(n) not in skip:
            if isinstance(n.value, str):
                strings.append(n.value)
            elif isinstance(n.value, bytes):
                strings.append(n.value.decode("latin-1"))
    return idents, strings


def _names_change(node, spelled):
    """(changed file, spelling) for the first changed file `node` names. Only a
    Python module is reached through its bare stem. Nothing imports a config or a
    script by name, so any other file needs a string carrying its own file name,
    or its stem as a whole path segment, which is how a test building the path at
    run time spells it."""
    idents, strings = _tokens(node)
    for changed, names, stem in spelled:
        spelled_stem = sorted({stem, stem.replace("_", "-")})
        if not changed.endswith(".py"):
            own = Path(changed).name
            for s in strings:
                if own in s:
                    return changed, own
                segments = re.split(r"[/\\]", s)
                for form in spelled_stem:
                    if form in segments:
                        return changed, form
            continue
        if stem in idents:
            return changed, stem
        forms = [(f, re.compile(r"\b" + re.escape(f) + r"\b")) for f in spelled_stem]
        for s in strings:
            for name in sorted(names):
                if name in s:
                    return changed, name
            for form, pattern in forms:
                if pattern.search(s):
                    return changed, form
    return None


# A test that loops over a directory names none of the files in it, so the name
# match above never sees the file the change is in (rb-100252). `walk` is
# os.walk: ast.walk walks a syntax tree.
_SWEEP_GLOBS = frozenset({"glob", "rglob", "iglob"})
_SWEEP_LISTINGS = frozenset({"iterdir", "listdir", "scandir", "walk"})


def _sweep_of(call):
    """The name of the directory enumeration `call` makes, or None."""
    f = call.func
    if isinstance(f, ast.Attribute):
        name, owner = f.attr, f.value
    elif isinstance(f, ast.Name):
        name, owner = f.id, None
    else:
        return None
    if name == "walk" and isinstance(owner, ast.Name) and owner.id == "ast":
        return None
    return name if name in _SWEEP_GLOBS | _SWEEP_LISTINGS else None


def _sweeps_change(node, spelled):
    """(lead, line, what) for the first directory enumeration in `node` that
    can list a changed file, or None. A glob whose pattern is one literal lists
    the names its last component matches. A listing, and a pattern that is not
    one literal, could list any file: "cannot tell" counts as reaching it.

    Reached code only, never the modules it imports: the import closure of a
    typical test holds dozens of sweeps, and following them made 99.3% of 2,299
    sampled tests reach a change that touched nothing they use (2026-10-27)."""
    for call in ast.walk(node):
        name = _sweep_of(call) if isinstance(call, ast.Call) else None
        if name is None or not spelled:
            continue
        arg = call.args[0] if call.args else None
        if name in _SWEEP_GLOBS and isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            last = arg.value.replace("\\", "/").rsplit("/", 1)[-1]
            for changed, _, _ in spelled:
                if fnmatch.fnmatch(Path(changed).name, last):
                    return changed, call.lineno, f"sweeps a directory with {name}('{arg.value}') and so lists it"
            continue
        return "cannot tell", call.lineno, f"sweeps a directory with {name}() and may list {spelled[0][0]}"
    return None


def _parametrize_names(decorators) -> set:
    names = set()
    for dec in decorators:
        if not (isinstance(dec, ast.Call) and _chain(dec.func).endswith("parametrize") and dec.args):
            continue
        first = dec.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            names.update(x.strip() for x in first.value.split(","))
        elif isinstance(first, (ast.List, ast.Tuple)):
            names.update(e.value for e in first.elts
                         if isinstance(e, ast.Constant) and isinstance(e.value, str))
    return names


def _usefixtures(nodes) -> set:
    names = set()
    for node in nodes:
        for n in ast.walk(node):
            if isinstance(n, ast.Call) and _chain(n.func).endswith("usefixtures"):
                names.update(a.value for a in n.args
                             if isinstance(a, ast.Constant) and isinstance(a.value, str))
    return names


def _params(fn) -> set:
    a = fn.args
    return {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs} - {"self", "cls"}


def _conftest_chain(root: Path, test_path: Path):
    """conftest.py files pytest loads for this test: the root down to its dir."""
    dirs, d = [], test_path.parent
    while True:
        dirs.append(d)
        if d == root or d.parent == d or root not in d.parents:
            break
        d = d.parent
    return [p for p in (x / "conftest.py" for x in reversed(dirs)) if p.is_file()]


def _import_targets(node, root: Path, here: Path):
    """Repo files the imports inside `node` load. Repo files only: a change
    cannot sit in the standard library."""
    out = []
    for n in ast.walk(node):
        if isinstance(n, ast.Import):
            mods = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
            mods = [n.module] + [f"{n.module}.{a.name}" for a in n.names]
        else:
            continue
        for mod in mods:
            rel = mod.replace(".", "/")
            for cand in (here / f"{rel}.py", root / "core" / "scripts" / f"{rel}.py",
                         root / f"{rel}.py", root / rel / "__init__.py"):
                if cand.is_file():
                    out.append(cand)
                    break
    return out


def _test_nodes(mod: _Module, classes, func_name):
    """(node to include, the test def, decorators that apply), or Nones."""
    body, outer, decorators = mod.tree.body, None, []
    for cls in classes:
        found = next((s for s in body if isinstance(s, ast.ClassDef) and s.name == cls), None)
        if found is None:
            return None, None, []
        outer = outer or found
        decorators += found.decorator_list
        body = found.body
    fn = next((s for s in body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
               and s.name == func_name), None)
    if fn is None:
        return None, None, []
    return outer or fn, fn, decorators + fn.decorator_list


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def reference_evidence(root: Path, nodeid: str, spelled, cache: ReachCache):
    """Why the red test may reach the change, or None when nothing it reaches
    names a changed file. A "cannot tell" answer counts as reaching it.

    Reached = the test (its whole class, for a method), every module-level
    binding it names, transitively; every fixture it requests, from the test
    module or its conftest chain; every autouse fixture and pytestmark; and
    every repo module those import, followed through their own imports."""
    path_part, _, rest = nodeid.partition("::")
    parts = [p for p in rest.split("::") if p]
    if not parts:
        return f"cannot tell: the node id {nodeid} names no test"
    func_name = parts[-1].split("[", 1)[0]
    test_path = root / path_part
    try:
        mod = cache.module(test_path)
        conftests = [cache.module(p) for p in _conftest_chain(root, test_path)]
    except (OSError, SyntaxError, ValueError) as exc:
        return f"cannot tell: a file on its path does not parse ({type(exc).__name__}: {exc})"
    outer, fn, decorators = _test_nodes(mod, parts[:-1], func_name)
    if fn is None:
        return f"cannot tell: no def {func_name} in {path_part} (generated or inherited test)"

    modules = [mod, *conftests]
    # A fixture defined inside the test's class is reached with the class.
    in_class = {(_fixture_info(n)[2]) for n in ast.walk(outer)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and _fixture_info(n)[0]}
    requests = (_params(fn) - _parametrize_names(decorators)) | _usefixtures(decorators)
    for m in modules:
        requests |= _usefixtures(m.pytestmark)
    work = [(mod, outer)]
    for m in modules:
        work += [(m, fx) for fx in m.autouse] + [(m, s) for s in m.pytestmark]
    seen, reached, asked = set(), [], set()
    while work or requests:
        for name in sorted(requests - asked):
            asked.add(name)
            if name in in_class:
                continue
            found = [(m, fx) for m in modules for fx in m.fixtures.get(name, ())]
            if found:
                work += found
            elif name not in _BUILTIN_FIXTURES:
                return (f"cannot tell: fixture '{name}' is defined neither in {path_part} "
                        "nor in its conftest chain")
        requests = set()
        if not work:
            break
        m, node = work.pop()
        if (id(m), id(node)) in seen:
            continue
        seen.add((id(m), id(node)))
        reached.append((m, node))
        for n in ast.walk(node):
            if isinstance(n, ast.Name):
                work += [(m, b) for b in m.bindings.get(n.id, ())]
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                is_fx, _, _ = _fixture_info(n)
                if is_fx or n.name.startswith("test"):
                    requests |= _params(n) - _parametrize_names(n.decorator_list)

    # A reached node is defined in a module (the test module or a conftest in
    # its chain) that no node NAMES: a fixture never spells the conftest.py it
    # lives in. If that module is itself part of the change, the red reaches it
    # by lookup, not by import ().
    changed_files = {c for c, _, _ in spelled}
    for m, node in reached:
        rel = _rel(m.path, root)
        if rel in changed_files:
            return (f"reaches the change: {rel}:{getattr(node, 'lineno', '?')} is defined in a "
                    f"changed file, reached by lookup rather than by name")
    for m, node in reached:
        hit = _names_change(node, spelled)
        if hit:
            return f"{hit[0]}: {_rel(m.path, root)}:{getattr(node, 'lineno', '?')} names '{hit[1]}'"
        sweep = _sweeps_change(node, spelled)
        if sweep:
            return f"{sweep[0]}: {_rel(m.path, root)}:{sweep[1]} {sweep[2]}"
    # The repo modules the reached code imports, followed through their own
    # imports at whole-module grain: coarser than above, so it errs toward
    # "reaches the change".
    queue = [t for m, node in reached for t in _import_targets(node, root, m.path.parent)]
    done = set()
    while queue:
        path = queue.pop()
        key = str(path.resolve())
        if key in done:
            continue
        done.add(key)
        try:
            imported = cache.module(path)
        except (OSError, SyntaxError, ValueError) as exc:
            return f"cannot tell: {_rel(path, root)} does not parse ({type(exc).__name__})"
        hit = _names_change(imported.tree, spelled)
        if hit:
            return f"{hit[0]}: reached through {_rel(path, root)}, which names '{hit[1]}'"
        queue += _import_targets(imported.tree, root, path.parent)
    return None


# ── (i) the A/B at the base commit ───────────────────────────────────────────

def _git(root: Path, *args, timeout=120):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                          timeout=timeout)


def base_commit(root: Path, since):
    """What the change is measured against: the merge base for --since, HEAD
    for the uncommitted working set and for --changed."""
    r = _git(root, "merge-base", since, "HEAD") if since else _git(root, "rev-parse", "HEAD")
    sha = r.stdout.strip()
    if r.returncode != 0 or not sha:
        raise TriageError(f"cannot resolve the base commit ({r.stderr.strip()[:200]})")
    return sha


def _in_loop_state(rel: str) -> bool:
    """True for a path in the agents namespace: the loop's own stores and
    archives (aspirations, changelog, health, journal, skill-invocations), which
    the running agents keep dirty. They are never the change under test, and
    counting them made a test that merely NAMES a store read as reaching the
    change, so its red could never qualify (g-115-13237). Only this namespace
    goes: the A/B copy gets the change set and nothing else, so a changed config
    or skill file left out of it is missing from the head arm too and the arms
    agree (guard-1901, guard-7186). With no AGENTS_PARENT_DIR there is no prefix
    to match, and nothing is dropped."""
    top = _paths.AGENTS_PARENT_DIR
    return bool(top) and (rel == top or rel.startswith(top + "/"))


def change_set(root: Path, base: str, listed):
    """Every file that differs between the base and the working tree, plus the
    runner's own list. Wider than the selection's source files on purpose: a
    changed config or test file is part of the change too (guard-7186). A rename
    lists BOTH paths (--no-renames): the old one is a deletion the copy must hold.
    What the running loop keeps dirty (_in_loop_state) is not, unless the runner
    listed it."""
    files = set(listed)
    for args in (("diff", "--name-only", "--no-renames", base),
                 ("ls-files", "--others", "--exclude-standard")):
        r = _git(root, *args)
        if r.returncode != 0:
            raise TriageError(f"git {args[0]} failed ({r.stderr.strip()[:200]})")
        found = {f.strip() for f in r.stdout.splitlines() if f.strip()}
        files |= {f for f in found if not _in_loop_state(f)}
    return sorted(files)


def differs_from_base(root: Path, base: str, rel: str):
    """True when the working-tree file differs from its base version (absent at
    the base counts), False when it is identical, None when git cannot say."""
    if _git(root, "cat-file", "-e", f"{base}:{rel}").returncode != 0:
        return True
    if not (root / rel).exists():
        return True
    return {0: False, 1: True}.get(_git(root, "diff", "--quiet", base, "--", rel).returncode)


def outside_git(root: Path, base: str, listed):
    """The listed files git does not hold: neither at the base nor reported
    against it (changed, staged, or untracked and not ignored). The base copy
    cannot be made to lack such a change, so an A/B over it reads the live file
    in both arms and the arms agree (rb-100253). When git will not answer, every
    path not at the base counts as outside."""
    try:
        seen = set(change_set(root, base, ()))
    except TriageError:
        seen = set()
    return [c for c in listed
            if c not in seen and _git(root, "cat-file", "-e", f"{base}:{c}").returncode != 0]


def build_base_tree(root: Path, base: str, conf: Path | None,
                    mind_data: dict | None = None) -> Path:
    """A detached worktree at `base`: the one copy both arms of the A/B run in.

    A worktree holds tracked files only (guard-5253), so the copy is pointed at
    the live world and meta the way the live tree finds them. `conf` (the
    agent's local-paths.conf) is copied in: without it WORLD_DIR resolves to
    None (rb-100154). So is every other agent's conf the live tree holds: a test
    that enumerates the agents answers for a different fleet without them
    (g-115-14163, measured: a red that failed in the live tree with six confs
    passed in a one-conf copy and failed again with all six copied in, so the
    triage labelled a standing red as made by the change). On a box that keeps
    world and meta under .mind-data/, `mind_data` ({WORLD_PATH, META_PATH}) goes
    into the copy's .mind-data/.env.local, which _paths reads before any conf.
    Only those two keys: the live .env.local is never copied.

    The daemon.port is deliberately NOT copied, and the runs set
    RT_NO_AUTOSPAWN: a worktree run beside a live daemon has killed it, cause
    unknown (guard-6394). A test that needs the daemon then fails in the copy
    otherwise than it failed in the scoped run, and is not labelled
    pre-existing -- the safe direction."""
    if mind_data:
        values = {k: Path(mind_data[k]).as_posix() for k in ("WORLD_PATH", "META_PATH")}
        if any("'" in v or "\n" in v for v in values.values()):
            raise TriageError("a world or meta path holds a quote; the copy cannot be pointed at it")
    parent = Path(tempfile.mkdtemp(prefix="ayoai-sb-"))
    tree = parent / "t"
    try:
        r = _git(root, "-c", "core.longpaths=true", "worktree", "add", "--detach", "--quiet",
                 str(tree), base, timeout=900)
    except BaseException:  # a timeout kills git mid-checkout: neither the temp dir nor a half-listed worktree may outlive it
        remove_base_tree(root, tree)
        raise
    if r.returncode != 0:
        _rmtree_long(parent)
        raise TriageError(f"git worktree add failed ({r.stderr.strip()[:200]})")
    try:
        for src in [*([conf] if conf is not None else []), *_paths.enumerate_agent_confs()]:
            if not src.is_file():
                continue
            try:
                dest = tree / src.resolve().relative_to(root.resolve())
            except ValueError:
                continue  # not under this tree, so the copy has nowhere to hold it
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        if mind_data:
            env_local = tree / ".mind-data" / ".env.local"
            env_local.parent.mkdir(exist_ok=True)
            # LF and single quotes: _paths.sh sources this file, so a CR would end
            # up inside the value; _paths.py strips the quotes.
            with env_local.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write("".join(f"{k}='{v}'\n" for k, v in values.items()))
    except OSError:
        remove_base_tree(root, tree)
        raise
    return tree


def overlay_change(root: Path, tree: Path, files) -> None:
    """Give the copy the working tree's version of every changed file -- copied
    when present, removed when the change deleted it -- then check that it
    did: a detached copy holds none of the uncommitted change (guard-5365)."""
    for rel in files:
        src, dst = root / rel, tree / rel
        if src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        elif not src.exists() and dst.is_file():
            dst.unlink()
    for rel in files:
        src, dst = root / rel, tree / rel
        held = (filecmp.cmp(src, dst, shallow=False) if src.is_file() and dst.is_file()
                else not src.exists() and not dst.exists())
        if not held and not src.is_dir():
            raise TriageError(f"the copy does not hold the change to {rel}")


def _rmtree_long(path: Path) -> None:
    """shutil.rmtree past 260 characters. The extended-length root reaches every
    child: a plain root fails silently on the first long one (guard-507)."""
    shutil.rmtree("\\\\?\\" + str(path) if os.name == "nt" else path, ignore_errors=True)


def remove_base_tree(root: Path, tree: Path) -> None:
    """Take the copy down. Each step runs whatever the one before it did (git can
    time out and the directory still has to go), and a copy that is still there
    afterwards is said so on stderr: nothing else would ever notice the leak."""
    try:
        _git(root, "-c", "core.longpaths=true", "worktree", "remove", "--force", str(tree),
             timeout=600)
    except (subprocess.SubprocessError, OSError):
        pass  # the directory goes next either way, and prune drops what git still lists
    _rmtree_long(tree.parent)
    try:
        _git(root, "worktree", "prune")
    except (subprocess.SubprocessError, OSError):
        pass
    if tree.parent.exists():
        print(f"[triage] WARNING: could not remove the base copy {tree.parent}; remove it "
              "by hand (git worktree remove --force, then delete the directory)", file=sys.stderr)


def run_nodeids(tree: Path, nodeids, xml_path: Path, log_path: Path, timeout: int) -> int:
    """Run exactly these tests in `tree`, alone and serially, with a JUnit
    report. Both arms run this one command in the one copy, so only the change
    differs."""
    env = dict(os.environ)
    env.update(STORAGE_BACKEND="local", PYTHONUNBUFFERED="1", RT_NO_AUTOSPAWN="1")
    env.pop("PYTHONPATH", None)  # the copy imports its own modules, never the live tree's (rb-11605)
    if "PROJECT_ROOT" in env:
        env["PROJECT_ROOT"] = str(tree)  # a test resolving paths through it reads the copy, not the live changed tree
    xml_path.unlink(missing_ok=True)  # an arm killed before pytest writes its report leaves none, never the last triage's
    cmd = [sys.executable, "-u", "-m", "pytest", "-q", "-m", "not daemon_integration",
           f"--junitxml={xml_path}", *nodeids]
    with log_path.open("w", encoding="utf-8") as fh:
        try:
            return subprocess.run(cmd, cwd=tree, env=env, stdout=fh,
                                  stderr=subprocess.STDOUT, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            fh.write(f"\n[triage] TIMEOUT after {timeout}s\n")
            return 124


def _junit_key(nodeid: str):
    """(classname, name) exactly as pytest's junitxml mangles a node id."""
    path, bracket, params = nodeid.partition("[")
    names = path.split("::")
    names[0] = re.sub(r"\.py$", "", names[0].replace("/", "."))
    names[-1] += bracket + params
    return ".".join(names[:-1]), names[-1]


_LOCATION_RE = re.compile(r"^(.+?):(\d+): (\w[\w.]*)$")


def _cygpath_u(windows_path: str):
    """The MSYS spelling cygpath gives a Windows path, or None where there is none."""
    try:
        done = subprocess.run(["cygpath", "-u", windows_path], capture_output=True,
                              text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip() or None


_TREE_FORMS: dict = {}


def _tree_forms(tree: Path) -> list:
    """Every spelling of `tree` a failure line can carry, longest first.

    Besides the Windows and resolved forms, a tree reaches a message through
    MSYS (g-115-15662): Windows python reads /c/... and /tmp/... as
    drive-root-relative, so they come back as C:\\c\\... and C:\\tmp\\..., and a
    repr doubles each backslash, which is '//' once backslashes are slashes.
    The temp copies need cygpath: /tmp is a mount, not a drive rule. Runs of
    '/' are collapsed here and in the message alike.
    """
    key = str(tree)
    if key not in _TREE_FORMS:
        forms = {str(tree).replace("\\", "/"), str(tree.resolve()).replace("\\", "/")}
        for form in list(forms):
            drive_path = re.match(r"([A-Za-z]):/(.+)", form)
            if not drive_path:
                continue
            drive, rest = drive_path.groups()
            for msys in {f"/{drive.lower()}/{rest}", _cygpath_u(form)}:
                if msys:
                    forms |= {msys, f"{drive}:{msys}"}
        collapsed = {re.sub(r"/{2,}", "/", form).rstrip("/") for form in forms}
        _TREE_FORMS[key] = sorted((form for form in collapsed if form), key=len, reverse=True)
    return _TREE_FORMS[key]


def normalize(text: str, tree: Path) -> str:
    """A failure line with what differs between two trees and two runs taken
    out: the tree's own path in any spelling, pytest's tmp dirs, object
    addresses. One pass over every spelling, longest first, so a shorter
    spelling never cuts into a longer one (rb-2896, guard-778)."""
    out = re.sub(r"/{2,}", "/", text.replace("\\", "/"))
    roots = "|".join(re.escape(form) for form in _tree_forms(tree))
    out = re.sub(roots, "<ROOT>", out, flags=re.IGNORECASE)
    out = re.sub(r"pytest-of-[^/]+/pytest-\d+", "<PYTEST_TMP>", out)
    out = re.sub(r"0x[0-9a-fA-F]{6,}", "0x?", out)
    return " ".join(out.split())


def junit_outcomes(xml_path: Path, tree: Path, nodeids):
    """{node id: (outcome, signature)}. A node id with no testcase is
    'missing'. The signature -- the failure's last traceback file and exception,
    the failing statement, and the WHOLE message -- is the "same failure" bar of
    condition (i). Not the line number, which moves with any edit above it; not the
    message's first line, which for an assert carrying a child's stderr is
    'AssertionError: Traceback...' whatever the cause (g-115-13238)."""
    try:
        cases = list(ET.parse(xml_path).getroot().iter("testcase"))
    except (OSError, ET.ParseError) as exc:
        raise TriageError(f"no readable JUnit report at {xml_path.name} ({type(exc).__name__})")
    by_key = {(c.get("classname", ""), c.get("name", "")): c for c in cases}
    out = {}
    for nodeid in nodeids:
        case = by_key.get(_junit_key(nodeid))
        if case is None:
            out[nodeid] = ("missing", "")
            continue
        bad = case.find("failure")
        if bad is None:
            bad = case.find("error")
        if bad is None:
            out[nodeid] = ("skipped" if case.find("skipped") is not None else "passed", "")
            continue
        lines = [ln.strip() for ln in (bad.text or "").splitlines()]
        last = next((i for i in range(len(lines) - 1, -1, -1) if _LOCATION_RE.match(lines[i])), None)
        where = stmt = ""
        if last is not None:
            at = _LOCATION_RE.match(lines[last])
            where = f"{at.group(1)}: {at.group(3)}"
            stmt = next((ln for ln in reversed(lines[:last]) if ln.startswith(">")), "")
        out[nodeid] = (bad.tag, normalize(f"{where} | {stmt} | {bad.get('message') or ''}", tree))
    return out


_FAILED = ("failure", "error")


def preexisting(live, head, base):
    """(yes, why) for one red, from three readings: the scoped run, then alone
    in the copy with the change, then alone in the copy without it."""
    (l_out, l_sig), (h_out, h_sig), (b_out, b_sig) = live, head, base
    if h_out not in _FAILED:
        return False, f"did not fail when re-run alone with the change ({h_out})"
    if l_out not in _FAILED or h_sig != l_sig:
        return False, "re-run alone in the copy, it fails otherwise than in the scoped run"
    if b_out == "missing":
        return False, "the test does not run without the change"
    if b_out not in _FAILED:
        return False, f"{b_out} without the change, so this change made it fail"
    if b_sig != h_sig:
        return False, "fails without the change too, but differently"
    return True, "same failure with and without the change"


# ── (ii) ownership ───────────────────────────────────────────────────────────

def load_full_suite(root: Path):
    """run-full-suite.py, for its ownership join: one join, two runners."""
    path = root / "core" / "scripts" / "run-full-suite.py"
    spec = importlib.util.spec_from_file_location("run_full_suite_for_triage", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ownership(rfs, root: Path, nodeid: str, queues):
    """(strength, goal ids, note). Only 'exact' -- an open goal names this file
    AND this test -- is ownership (guard-1801, guard-4560). An exact owner no
    Body selects yet (a candidate, a blocked goal) owns the red all the same, and
    the note says so (g-115-14163)."""
    path_part, _, rest = nodeid.partition("::")
    test = rest.split("::")[-1].split("[", 1)[0]
    owners, scanned = rfs._owning_goals(path_part, root, tests=(test,), queues=queues)
    if scanned == 0:
        unread = ", ".join(rfs._UNSEARCHED_STATUSES) or "every open queue came back empty"
        return "unknown", [], f"the open queues did not answer: {unread}"
    if not owners:
        return "none", [], f"no open goal names it ({scanned} scanned)"
    waiting = rfs.OWNER_NOT_SELECTABLE
    note = "; ".join(f"{gid} is {waiting[status]}" for gid, status, _, strength in owners
                     if strength == "exact" and status in waiting)
    return owners[0][3], [o[0] for o in owners], note


# ── the whole triage ─────────────────────────────────────────────────────────

def decide(reds):
    """(qualifies, reason). Every red must carry all three labels."""
    if not reds:
        return False, "no red to triage"
    short = []
    for r in reds:
        missing = []
        if not r["pre_existing"]:
            missing.append("pre-existing")
        if r["owner"]["strength"] != "exact":
            missing.append("owned")
        if r["references"]:
            missing.append("outside the change")
        if missing:
            short.append(f"{r['nodeid']} is not {' / '.join(missing)}")
    if short:
        return False, f"{len(short)} of {len(reds)} red(s) fail a condition: " + "; ".join(short)
    return True, f"all {len(reds)} red(s) are pre-existing, owned and outside the change"


def triage(root: Path, log_text: str, junit: Path, listed, since, variants,
           work_dir: Path, timeout: int, conf: Path | None = None,
           mind_data: dict | None = None, rfs=None):
    """Label every red of a FAIL. `junit` is the run's own JUnit report; `conf`
    and `mind_data` are build_base_tree's. Returns a JSON-ready dict and never
    raises: a step that fails leaves its label unmet."""
    t0 = time.time()
    out = {"qualifies": False, "reason": None, "problem": None, "base": None,
           "change_set": [], "reds": [], "elapsed_s": None}
    reds, problem = parse_reds(log_text, junit)
    if problem:
        out["problem"] = out["reason"] = problem
        out["elapsed_s"] = round(time.time() - t0, 1)
        return out
    labels = {n: {"nodeid": n, "pre_existing": False, "pre_existing_why": "",
                  "references": "cannot tell: not checked",
                  "owner": {"strength": "unknown", "goals": [], "note": "not checked"}}
              for n in reds}

    base = changed = None
    try:
        base = base_commit(root, since)
        changed = change_set(root, base, listed)
        out["base"], out["change_set"] = base, changed
    except (TriageError, OSError, subprocess.SubprocessError) as exc:
        out["problem"] = str(exc)

    if base and changed is not None:  # a base without its change set proves nothing either
        spelled = spellings(changed, variants)
        cache = ReachCache()
        for n in reds:
            test_rel = n.split("::", 1)[0]
            touched = differs_from_base(root, base, test_rel)
            if touched is not False:
                labels[n]["references"] = ("the test file itself is part of the change"
                                           if touched else
                                           "cannot tell whether the change touched the test file")
                continue
            try:
                labels[n]["references"] = reference_evidence(root, n, spelled, cache)
            except Exception as exc:  # an analyser defect must fail closed, not crash the runner
                labels[n]["references"] = f"cannot tell: {type(exc).__name__}: {exc}"

        held = [c for c in listed if differs_from_base(root, base, c) is not True]
        outside = outside_git(root, base, listed)
        if outside or held or not changed:
            if outside:
                why = (f"{', '.join(outside)} is outside the git tree, where the copy "
                       "cannot be made to lack the change")
            elif held:
                why = f"the base {base[:10]} already holds the change to {', '.join(held)}"
            else:
                why = f"nothing differs from the base {base[:10]}"
            for n in reds:
                labels[n]["pre_existing_why"] = why + ", so an A/B against it proves nothing"
        else:
            # Both arms in ONE copy, without the change and then with it: a run
            # in the live tree against a run in a worktree is confounded (rb-9464).
            head_xml, base_xml = work_dir / "triage-head.xml", work_dir / "triage-base.xml"
            try:
                live = junit_outcomes(junit, root, reds)
                tree = build_base_tree(root, base, conf, mind_data)
                try:
                    run_nodeids(tree, reds, base_xml, work_dir / "triage-base.log", timeout)
                    at_base = junit_outcomes(base_xml, tree, reds)
                    overlay_change(root, tree, changed)
                    run_nodeids(tree, reds, head_xml, work_dir / "triage-head.log", timeout)
                    at_head = junit_outcomes(head_xml, tree, reds)
                finally:
                    remove_base_tree(root, tree)
                for n in reds:
                    labels[n]["pre_existing"], labels[n]["pre_existing_why"] = \
                        preexisting(live[n], at_head[n], at_base[n])
            except (TriageError, OSError, subprocess.SubprocessError) as exc:
                for n in reds:
                    labels[n]["pre_existing_why"] = f"the A/B could not run: {exc}"
    else:
        for n in reds:
            labels[n]["pre_existing_why"] = out["problem"]  # the step that failed, as it reported itself

    try:
        rfs = rfs or load_full_suite(root)
        queues = rfs._read_open_queues(root)
        for n in reds:
            strength, goals, note = ownership(rfs, root, n, queues)
            labels[n]["owner"] = {"strength": strength, "goals": goals, "note": note}
    except Exception as exc:  # fail closed: every owner stays 'unknown'
        for n in reds:
            labels[n]["owner"]["note"] = f"the ownership join failed: {type(exc).__name__}: {exc}"

    out["reds"] = [labels[n] for n in reds]
    out["qualifies"], out["reason"] = decide(out["reds"])
    out["elapsed_s"] = round(time.time() - t0, 1)
    return out


def format_block(tri) -> list:
    """The human-readable triage: one line of labels per red, then the call."""
    lines = []
    if tri.get("problem") and not tri.get("reds"):
        lines.append(f"  TRIAGE: not possible -- {tri['problem']}")
    else:
        lines.append(f"  TRIAGE: {len(tri['reds'])} red(s) against base "
                     f"{(tri.get('base') or '?')[:10]} ({tri.get('elapsed_s')}s)")
        for r in tri["reds"]:
            own = r["owner"]
            if own["strength"] == "exact":
                owner = "owned by " + ", ".join(own["goals"])
                if own["note"]:
                    owner += f" ({own['note']})"
            elif own["strength"] in ("partial", "weak"):
                owner = (f"NOT owned ({', '.join(own['goals'])} names the file or the "
                         "subsystem, not this test: open it)")
            else:
                owner = f"NOT owned ({own['strength']}: {own['note']})"
            pre = ("pre-existing" if r["pre_existing"]
                   else f"NOT pre-existing ({r['pre_existing_why']})")
            ref = ("outside the change" if not r["references"]
                   else f"REACHES THE CHANGE ({r['references']})")
            lines.append(f"    {r['nodeid']}")
            lines.append(f"      {pre} | {owner} | {ref}")
    if tri.get("qualifies"):
        lines.append(f"  FAST TIER: QUALIFIES -- {tri['reason']}")
    else:
        lines.append(f"  FAST TIER: DOES NOT QUALIFY -- {tri.get('reason')}. "
                     "The full tier is owed (run-full-suite-after-deep-code.md, criterion (a)).")
    return lines
