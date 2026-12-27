"""Every module-level env pin in the three pytest conftests is the same in all three,
and the invisible-suite runner mirrors it.

pytest.ini declares three test trees, each with its own conftest. A conftest's
module-level code runs at collection and stays in force for the whole process, so
a test sees the union of the pins of every tree collected beside it. The
full-suite runner mixes the trees in some chunks and not in others (some chunks
hold one tree alone), and a targeted run holds one tree. So a pin that exists in
only one conftest makes a test's environment depend on which other files happen
to share its process: the same test sees the box's live setting in one run and
the pinned value in the next. Measured 2026-12-16: .claude/settings.json sets
GATE_FIRINGS_SEGMENTED, TREE_RETRIEVAL_SPOOLED and RETRIEVAL_TRACE_SEGMENTED on
every box, core/tests/gates/conftest.py pinned none of the per-box flags, and
mind_api/tests/conftest.py lacked the lock-lease pin. The runner half is
guard-4269: a conftest pin never reaches the main()-style and shell files, which
read the launch environment.

The test reads each conftest's module-level statements (never a function body)
and the runner's top-level export and unset lines, and requires every name a
conftest pins to be pinned the same way in every conftest and in the runner: set
to the same constant, set to a computed value (a per-tree path), or removed. A
deliberate difference goes in EXCEPTIONS with its reason; an exception that no
longer matches a difference fails too, so the table cannot outlive its cause.
"""
from __future__ import annotations

import ast
import pathlib
import shlex

REPO = pathlib.Path(__file__).resolve().parents[3]
CONFTESTS = (
    "core/scripts/tests/conftest.py",
    "core/tests/gates/conftest.py",
    "mind_api/tests/conftest.py",
)
RUNNER = "core/scripts/tests/run-invisible-suites.sh"

COMPUTED = "<computed>"

# Names a conftest writes that are launch mechanics, not per-box settings.
NOT_COMPARED = {
    "PATH": "mind_api/tests puts the bash it resolved first on PATH for its wrapper "
            "subprocesses; that is how it finds bash, not a setting a test observes",
    "MIND_AGENT": "a default for a launch that bound no agent, not a pin: "
                   "core/scripts/tests/conftest.py binds the first agent dir that has a "
                   "local-paths.conf because its import-time AGENT_DIR needs one (that "
                   "file's docstring), the runner resolves its own agent or skips (its "
                   "bound-agent resolution block), and binding a real agent in the other "
                   "trees would point their tests at live agent state",
}

# (name, place) -> why that place deliberately differs.
EXCEPTIONS = {
    ("MIND_ALLOW_TMP_OWNCLOUD_PUT", "mind_api/tests/conftest.py"):
        "left unset so the own-cloud tempdir tripwire stays armed in the tree where a "
        "production leak was observed (the comment above _UNSET there)",
    ("MIND_ALLOW_TMP_OWNCLOUD_PUT", "core/tests/gates/conftest.py"):
        "no gate test builds an own-cloud backend (0 files, 2026-12-16) and the tree is "
        "pinned to the local backend, so the tripwire is left armed, as in mind_api/tests",
    ("MIND_ALLOW_TMP_OWNCLOUD_PUT", RUNNER):
        "the tripwire exists for this runner: its files load no conftest and could reach "
        "a real own-cloud backend (core/scripts/tests/conftest.py, g-115-1875)",
    ("MIND_WORLD", RUNNER):
        "the runner sources _paths.sh, which exports the live world, and each file pins "
        "its own tmp world (guard-708); an unset above that source would be undone",
    ("RT_NO_AUTOSPAWN", RUNNER):
        "kept as the launcher set it: these files have no pytest ancestor, so the guard that "
        "keeps a test from claiming the shared runtime dir (_under_pytest.sh) cannot see them; "
        "deployment-shaped-run.py sets it and then starts this runner, so an unset here would "
        "let that run start a daemon; and none of them starts one (0 of 87 name mind-api-start "
        "or rt_spawn, 2026-12-22; two need one that is already up, and say so)",
    ("MIND_META", RUNNER):
        "pinned to a per-run meta dir seeded with copies of the live config instead of "
        "removed (g-115-11649)",
    ("RUNTIME_DIR", "core/scripts/tests/conftest.py"):
        "kept as the launcher set it: a launcher exports one to keep a run's daemons off the "
        "box's live runtime dir (deployment-shaped-run.py does); only mind_api/tests drops it, "
        "because its daemons are addressed by RT_DIR while lifecycle.runtime_dir prefers "
        "RUNTIME_DIR (g-115-17046)",
    ("RUNTIME_DIR", "core/tests/gates/conftest.py"):
        "kept as the launcher set it, as in core/scripts/tests (g-115-17046)",
    ("RUNTIME_DIR", RUNNER):
        "kept as the launcher set it: these files have no pytest ancestor, so nothing else "
        "keeps one of them off the shared runtime dir, as for RT_NO_AUTOSPAWN (g-115-17046)",
}


def conftest_pins(source: str) -> dict:
    """{name: ("set", value or COMPUTED) | ("pop", None)} for env writes made at import.

    Walks the module's statements and the blocks nested in them (if, while, try,
    with, a for loop over a literal tuple), and enters each module-level function
    the module calls while it is imported: core/scripts/tests/conftest.py binds its
    default agent from one. Never a function nothing calls at import, such as a
    fixture, which runs per test, and never a function imported from another
    module. A write is os.environ[N] = v, os.environ.setdefault(N, v),
    os.environ.pop(N) or del os.environ[N]. A later write to the same name
    replaces an earlier one, as it does at import time.
    """
    module = ast.parse(source)
    defs = {st.name: st for st in module.body
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))}
    entered: set = set()
    pins: dict = {}

    def is_environ(node) -> bool:
        return (isinstance(node, ast.Attribute) and node.attr == "environ"
                and isinstance(node.value, ast.Name) and node.value.id == "os")

    def name_of(node, loop):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if isinstance(node, ast.Name) and node.id in loop:
            return loop[node.id]
        return []

    def value_of(node):
        return node.value if isinstance(node, ast.Constant) else COMPUTED

    def enter_calls(roots):
        for root in roots:
            for node in ast.walk(root):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id in defs and node.func.id not in entered):
                    entered.add(node.func.id)
                    walk(defs[node.func.id].body, {})

    def record(st, loop):
        if isinstance(st, (ast.Assign, ast.Delete)):
            for target in st.targets:
                if isinstance(target, ast.Subscript) and is_environ(target.value):
                    for name in name_of(target.slice, loop):
                        pins[name] = (("set", value_of(st.value))
                                      if isinstance(st, ast.Assign) else ("pop", None))
        for node in ast.walk(st):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and is_environ(node.func.value) and node.args):
                continue
            for name in name_of(node.args[0], loop):
                if node.func.attr == "pop":
                    pins[name] = ("pop", None)
                elif node.func.attr == "setdefault" and pins.get(name, ("pop",))[0] != "set":
                    pins[name] = ("set", value_of(node.args[1]) if len(node.args) > 1 else "")

    def walk(statements, loop):
        for st in statements:
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(st, ast.For):
                enter_calls([st.iter])
                inner = dict(loop)
                if (isinstance(st.target, ast.Name)
                        and isinstance(st.iter, (ast.Tuple, ast.List))
                        and all(isinstance(e, ast.Constant) for e in st.iter.elts)):
                    inner[st.target.id] = [e.value for e in st.iter.elts]
                walk(st.body, inner)
                walk(st.orelse, loop)
            elif isinstance(st, (ast.If, ast.While)):
                enter_calls([st.test])
                walk(st.body, loop)
                walk(st.orelse, loop)
            elif isinstance(st, ast.With):
                enter_calls([item.context_expr for item in st.items])
                walk(st.body, loop)
            elif isinstance(st, ast.Try):
                walk(st.body, loop)
                for handler in st.handlers:
                    walk(handler.body, loop)
                walk(st.orelse, loop)
                walk(st.finalbody, loop)
            else:
                enter_calls([st])
                record(st, loop)

    walk(module.body, {})
    return pins


def runner_pins(text: str) -> dict:
    """{name: ("set", value or COMPUTED) | ("pop", None)} from top-level export/unset lines.

    Only lines at column 0 count: an indented export sits inside a branch and is
    conditional, so it is not a pin.
    """
    pins: dict = {}
    for line in text.splitlines():
        if not line.startswith(("export ", "unset ")):
            continue
        words = shlex.split(line, comments=True, posix=True)
        if words[0] == "unset":
            for word in words[1:]:
                if not word.startswith("-"):
                    pins[word] = ("pop", None)
            continue
        for word in words[1:]:
            if "=" in word:
                name, value = word.split("=", 1)
                pins[name] = ("set", COMPUTED if "$" in value else value)
    return pins


def agree(want, got) -> bool:
    if want[0] != got[0]:
        return False
    if want[0] == "pop":
        return True
    return COMPUTED in (want[1], got[1]) or want[1] == got[1]


def differences(conftest_sources: dict, runner_text: str):
    """[(name, place, wanted, found or None)] for every unmatched pin, exceptions aside."""
    by_place = {place: conftest_pins(src) for place, src in conftest_sources.items()}
    by_place[RUNNER] = runner_pins(runner_text)
    names = sorted({n for place, pins in by_place.items() if place != RUNNER for n in pins}
                   - set(NOT_COMPARED))
    found = []
    for name in names:
        want = next(by_place[p][name] for p in conftest_sources if name in by_place[p])
        for place, pins in by_place.items():
            got = pins.get(name)
            if got is None or not agree(want, got):
                found.append((name, place, want, got))
    return found


def _read(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def test_every_conftest_pin_is_the_same_in_every_tree_and_the_runner():
    sources = {rel: _read(rel) for rel in CONFTESTS}
    core = conftest_pins(sources[CONFTESTS[0]])
    # Positive control: the parser reads the pins this file is about, so an empty
    # comparison below cannot come from a parser that sees nothing.
    assert core.get("STORAGE_BACKEND") == ("set", "local"), core
    assert core.get("GATE_FIRINGS_SEGMENTED") == ("pop", None), core
    open_ = [d for d in differences(sources, _read(RUNNER)) if (d[0], d[1]) not in EXCEPTIONS]
    assert not open_, (
        "env pins differ between the test trees or the invisible runner; pin the name "
        "the same way everywhere, or add (name, place) to EXCEPTIONS with the reason:\n  "
        + "\n  ".join("%s in %s: want %r, found %r" % d for d in open_))


def test_every_exception_still_matches_a_difference():
    sources = {rel: _read(rel) for rel in CONFTESTS}
    live = {(name, place) for name, place, _, _ in differences(sources, _read(RUNNER))}
    stale = sorted(k for k in EXCEPTIONS if k not in live)
    assert not stale, "EXCEPTIONS entries that no longer match a difference; remove them: %s" % stale
    written = {name for src in sources.values() for name in conftest_pins(src)}
    unused = sorted(set(NOT_COMPARED) - written)
    assert not unused, "NOT_COMPARED names no conftest writes any more; remove them: %s" % unused


_CONTROL_CORE = '''
import os
def _pin_from_helper():
    if not os.environ.get("FLAG_FROM_HELPER"):
        os.environ["FLAG_FROM_HELPER"] = "1"
_pin_from_helper()
os.environ["FLAG_SET"] = "local"
os.environ.pop("FLAG_POP", None)
os.environ["FLAG_PATHLIKE"] = str(here / "x")
try:
    os.environ["FLAG_IN_TRY"] = "1"
except Exception:
    pass
for _n in ("LOOP_A", "LOOP_B"):
    os.environ.pop(_n, None)
del os.environ["FLAG_DEL"]
os.environ.setdefault("FLAG_DEFAULT", "on")
def per_test_fixture():
    os.environ["FLAG_IN_FUNCTION"] = "1"
'''
_CONTROL_OTHER = '''
import os
os.environ["FLAG_SET"] = "remote"
os.environ["FLAG_PATHLIKE"] = str(there / "y")
os.environ["FLAG_IN_TRY"] = "1"
os.environ.pop("LOOP_A", None)
os.environ.pop("LOOP_B", None)
os.environ["FLAG_FROM_HELPER"] = "1"
os.environ.pop("FLAG_DEL", None)
os.environ["FLAG_DEFAULT"] = "on"
'''
_CONTROL_RUNNER = '''export FLAG_SET=local
unset FLAG_POP LOOP_A FLAG_DEL
export FLAG_PATHLIKE="$TESTS_DIR/z" FLAG_IN_TRY=1 FLAG_FROM_HELPER=1 FLAG_DEFAULT=on
  export LOOP_B=indented-so-ignored
# unset LOOP_B in a comment
'''


def test_the_parsers_read_each_shape_and_report_each_gap():
    pins = conftest_pins(_CONTROL_CORE)
    assert pins == {
        "FLAG_FROM_HELPER": ("set", "1"),
        "FLAG_SET": ("set", "local"), "FLAG_POP": ("pop", None),
        "FLAG_PATHLIKE": ("set", COMPUTED), "FLAG_IN_TRY": ("set", "1"),
        "LOOP_A": ("pop", None), "LOOP_B": ("pop", None),
        "FLAG_DEL": ("pop", None), "FLAG_DEFAULT": ("set", "on"),
    }
    assert runner_pins(_CONTROL_RUNNER) == {
        "FLAG_SET": ("set", "local"), "FLAG_POP": ("pop", None), "LOOP_A": ("pop", None),
        "FLAG_DEL": ("pop", None), "FLAG_PATHLIKE": ("set", COMPUTED),
        "FLAG_IN_TRY": ("set", "1"), "FLAG_FROM_HELPER": ("set", "1"),
        "FLAG_DEFAULT": ("set", "on"),
    }
    gaps = {(name, place) for name, place, _, _ in differences(
        {"core": _CONTROL_CORE, "other": _CONTROL_OTHER}, _CONTROL_RUNNER)}
    assert gaps == {
        ("FLAG_SET", "other"),   # a different constant
        ("FLAG_POP", "other"),   # missing
        ("LOOP_B", RUNNER),      # only in a comment and an indented line
    }
