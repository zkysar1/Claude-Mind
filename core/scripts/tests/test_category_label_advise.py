"""The write-time category-label advisory (): what it says, when it is silent, what it logs.

The helper is run as the wrappers run it: a record on stdin or --label, flags on argv. Every run
sends the ledger to a temp meta dir and lifts _gate_log's pytest no-op (GATE_LOG_ALLOW_PYTEST),
with STORAGE_BACKEND=local so that nothing can reach the store (guard-955).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parent.parent
PROJECT_ROOT = SCRIPTS.parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _gate_log  # noqa: E402
import category_label_advise as cla  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from _category_registry import Index  # noqa: E402

HELPER = SCRIPTS / "category_label_advise.py"
ROWS = [
    {"id": "cat-00000001", "label": "aspiration-loop", "definition": "", "aliases": ["loop-heartbeat"]},
    {"id": "cat-00000002", "label": "research-methodology", "definition": ""},
    {"id": "cat-00000003", "label": "framework-verification", "definition": ""},
    {"id": "cat-00000004", "label": "fleet-reliability", "definition": ""},
    {"id": "cat-00000005", "label": "reliability", "definition": ""},
    {"id": "cat-00000006", "label": "investigation", "definition": ""},
]
TREE = ("schema_version: 1\nnodes:\n  zz-node-label:\n    file: world/knowledge/tree/zz-node-label.md\n"
        "    node_type: leaf\n")
ADVISED = "is not in the category registry"


@pytest.fixture
def world(tmp_path):
    """A world with a six-row registry and a one-node tree index. Its ledger is tmp_path/meta."""
    root = tmp_path / "world"
    (root / "config").mkdir(parents=True)
    (root / "config" / "categories.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "categories": ROWS}), encoding="utf-8")
    (root / "knowledge" / "tree").mkdir(parents=True)
    (root / "knowledge" / "tree" / "_tree.yaml").write_text(TREE, encoding="utf-8")
    (tmp_path / "meta").mkdir()
    return root


def _run(world, record=None, *, store="reasoning-bank", label=None, stdin=None, world_flag=True, args=None):
    env = {**os.environ, "GATE_LOG_ALLOW_PYTEST": "1", "STORAGE_BACKEND": "local",
           "MIND_META": str(world.parent / "meta"), "MIND_WORLD": str(world)}
    argv = [sys.executable, str(HELPER)] + (["--store", store] if args is None else args)
    if world_flag:
        argv += ["--world-dir", str(world)]
    if label is not None:
        argv += ["--label", label]
    text = stdin if stdin is not None else ("" if record is None else json.dumps(record))
    return subprocess.run(argv, input=text, capture_output=True, text=True, timeout=60, env=env)


def _firings(world):
    """The ledger rows, read the way a reader of the ledger finds them (legacy file and day segments)."""
    rows = []
    for path in _gate_log.firings_paths(world.parent / "meta"):
        rows += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return rows


# --- what it says -------------------------------------------------------------------------

def test_an_unregistered_label_is_told_how_to_register_and_the_exit_is_zero(world):
    r = _run(world, {"title": "t", "category": "zz-new-label"})
    assert r.returncode == 0
    assert "category zz-new-label " + ADVISED in r.stderr
    assert "NOT blocked" in r.stderr and "stored labels are never rewritten" in r.stderr
    assert "No registered label shares most of its words." in r.stderr
    assert 'category-registry.sh add --label zz-new-label --definition "' in r.stderr
    assert r.stdout == ""  # stdout belongs to the record the wrapper prints


@pytest.mark.parametrize("label", ["aspiration-loop", "loop-heartbeat", "Aspiration_Loop", "cat-00000001"])
def test_a_registered_label_is_silent(world, label):
    r = _run(world, {"category": label})
    assert (r.returncode, r.stderr, r.stdout) == (0, "", "")


def test_a_registered_label_with_close_words_is_named(world):
    r = _run(world, {"category": "aspirations-loop"})
    assert "share most of its words: aspiration-loop. If one of them is what you meant" in r.stderr


def test_a_label_that_is_a_tree_node_key_gets_the_link_in_the_command(world):
    r = _run(world, {"category": "zz-node-label"})
    assert "add --label zz-node-label --tree-node zz-node-label --definition" in r.stderr


def test_a_label_with_a_space_is_quoted_for_the_shell(world):
    r = _run(world, {"category": "two words"})
    assert "add --label 'two words' --definition" in r.stderr


def test_the_label_flag_is_read_instead_of_stdin(world):
    r = _run(world, store="goals", label="zz-set-by-update")
    assert r.returncode == 0 and "category zz-set-by-update " + ADVISED in r.stderr
    assert _firings(world)[0]["extra"]["store"] == "goals"


def test_the_world_is_resolved_when_no_flag_names_it(world):
    """The branch the wrappers take: no --world-dir, the world comes from _paths (rb-9990)."""
    r = _run(world, {"category": "zz-new-label"}, world_flag=False)
    assert r.returncode == 0 and ADVISED in r.stderr, r.stderr


# --- which registered labels it names -------------------------------------------------------

@pytest.mark.parametrize("label,expected", [
    ("aspirations-loop", ["aspiration-loop"]),                 # a plural
    ("research-method", ["research-methodology"]),              # a longer ending
    ("investigate", ["investigation"]),
    ("fleet-reliability-measurement", ["fleet-reliability"]),   # two words of three
    ("framework-notification", []),   # by letters close to framework-verification; one word of three
    ("loop-reliability", []),         # one word of two is not most of them
    ("benchmark", []),
])
def test_near_goes_by_shared_words_not_by_letters(label, expected):
    assert cla.near(Index(ROWS), label) == expected


def test_near_names_a_category_once_and_three_at_most():
    rows = [{"id": "cat-0000000%d" % n, "label": "solver-strategy-%s" % word,
             "aliases": ["strategy-solver-%s" % word]} for n, word in enumerate(("a1", "b2", "c3", "d4"), 1)]
    assert cla.near(Index(rows), "solver-strategy") == [
        "solver-strategy-a1", "solver-strategy-b2", "solver-strategy-c3"]


# --- when it is silent ------------------------------------------------------------------------

def test_a_world_without_a_registry_is_told_nothing(world):
    (world / "config" / "categories.yaml").unlink()
    r = _run(world, {"category": "zz-new-label"})
    assert (r.returncode, r.stderr) == (0, "")
    assert [(f["decision"], f["extra"]["state"]) for f in _firings(world)] == [("noop", "no-registry")]


@pytest.mark.parametrize("store,record,state", [
    ("reasoning-bank", {"title": "no category at all"}, "no-label"),
    ("guardrails", {"category": "  "}, "no-label"),
    ("goals", {"category": "uncategorized"}, "no-label"),   # the daemon assigns one, as for none
])
def test_a_record_without_a_label_is_silent_and_logged_as_such(world, store, record, state):
    r = _run(world, record, store=store)
    assert (r.returncode, r.stderr) == (0, "")
    assert [(f["decision"], f["extra"]["state"], f["extra"]["store"]) for f in _firings(world)] == [
        ("noop", state, store)]


def test_uncategorized_is_a_label_like_any_other_outside_goals(world):
    r = _run(world, {"category": "uncategorized"}, store="reasoning-bank")
    assert "category uncategorized " + ADVISED in r.stderr


# --- what it logs: one row for every call that was asked about a record -----------------------

def test_a_fired_call_lands_a_pass_row_with_the_label_and_what_was_named(world):
    _run(world, {"category": "aspirations-loop"})
    rows = _firings(world)
    assert len(rows) == 1, rows
    assert (rows[0]["gate_id"], rows[0]["decision"]) == ("category-label-advise", "pass")
    assert rows[0]["extra"] == {"store": "reasoning-bank", "state": "unregistered", "label": "aspirations-loop",
                                "near": ["aspiration-loop"], "tree_key": False}


def test_a_silent_call_lands_a_noop_row_too(world):
    """Without it the share of writes that the advisory speaks on has no denominator."""
    _run(world, {"category": "aspiration-loop"}, store="guardrails")
    rows = _firings(world)
    assert [(f["decision"], f["extra"]) for f in rows] == [("noop", {"store": "guardrails", "state": "registered"})]


@pytest.mark.parametrize("stdin", ["", "  \n"])
def test_blank_stdin_is_not_a_call_about_a_record(world, stdin):
    r = _run(world, stdin=stdin)
    assert (r.returncode, r.stderr) == (0, "") and _firings(world) == []


def test_help_lands_no_row(world):
    r = _run(world, args=["--help"], world_flag=False)
    assert r.returncode == 0 and "usage" in r.stdout and _firings(world) == []


@pytest.mark.parametrize("stdin", ["{not json", "[1, 2]"])
def test_stdin_that_is_not_a_record_is_declined_not_failed(world, stdin):
    r = _run(world, stdin=stdin)
    assert (r.returncode, r.stderr) == (0, "")
    assert [f["decision"] for f in _firings(world)] == ["declined_bad_input"]


def test_a_registry_that_cannot_be_read_is_a_fail_open_with_its_cause(world):
    """Never a silent pass: a broken registry must show in the ledger (rb-9990)."""
    (world / "config" / "categories.yaml").write_text("categories: {not: a list}\n", encoding="utf-8")
    r = _run(world, {"category": "zz-new-label"})
    assert (r.returncode, r.stderr) == (0, "")
    rows = _firings(world)
    assert [f["decision"] for f in rows] == ["fail_open"]
    assert rows[0]["gate_error"].startswith("RegistryError: ") and "_category_registry.py:" in rows[0]["gate_error"]


def test_a_bad_argument_is_a_fail_open_and_the_exit_is_still_zero(world):
    r = _run(world, {"category": "zz-new-label"}, store="not-a-store")
    assert r.returncode == 0
    assert [f["decision"] for f in _firings(world)] == ["fail_open"]


def test_a_ledger_that_cannot_be_written_does_not_reach_the_writer(world):
    meta = world.parent / "meta"
    meta.rmdir()
    meta.write_text("a file where the ledger's directory should be", encoding="utf-8")
    r = _run(world, {"category": "zz-new-label"})
    assert r.returncode == 0 and ADVISED in r.stderr


# --- the wiring -----------------------------------------------------------------------------
# A test that text EXISTS in a wrapper proves the wiring, never that it runs (guard-1451); the
# runs above and mind_api/tests/test_wrapper_category_advise.py prove the behaviour.

WRAPPERS = {"reasoning-bank-add.sh": "reasoning-bank", "guardrails-add.sh": "guardrails",
            "aspirations-add-goal.sh": "goals", "aspirations-update-goal.sh": "goals"}


@pytest.mark.parametrize("wrapper,store", sorted(WRAPPERS.items()))
def test_each_writer_calls_the_helper_and_cannot_be_failed_by_it(wrapper, store):
    text = (SCRIPTS / wrapper).read_text(encoding="utf-8")
    calls = [line for line in text.splitlines()
             if "$(rt_python_launcher)" in line and ("_cla_py" in line or "category_label_advise.py" in line)]
    assert len(calls) == 1, calls
    assert "--store %s" % store in calls[0] and calls[0].rstrip().endswith("|| true")
    assert "category_label_advise.py" in text


def test_update_goal_asks_only_when_the_field_is_category():
    lines = (SCRIPTS / "aspirations-update-goal.sh").read_text(encoding="utf-8").splitlines()
    at = next(n for n, line in enumerate(lines)
              if "$(rt_python_launcher)" in line and "category_label_advise.py" in line)
    assert '--label "$VALUE"' in lines[at]
    assert any(line.startswith('if [ "$FIELD" = "category" ] && ') for line in lines[at - 3:at])


# A sandbox that stages a wrapper and a few of its files (test_body_stamp.py does) carries no
# helper. The interpreter's "can't open file" on every write there is noise that other tests read
# as the path-conversion defect, so each wrapper asks for the file first.
_GUARDED_HEAD = """
set -uo pipefail
CORE_ROOT="$(cd '{core}' && pwd)"
_scripts_dir="$CORE_ROOT/scripts"
if command -v cygpath >/dev/null 2>&1; then _scripts_dir="$(cygpath -m "$_scripts_dir")"; fi
BODY='{{"title": "t", "category": "zz-new-label"}}'
FIELD=category
VALUE=zz-new-label
rt_python_launcher() {{ printf '%s\\n' "$PY_REAL"; }}
"""


def _guarded_call(wrapper):
    """The wrapper's own lines, from its test for the helper file to the fi that closes the call."""
    lines = (SCRIPTS / wrapper).read_text(encoding="utf-8").splitlines()
    at = next(n for n, line in enumerate(lines)
              if "$(rt_python_launcher)" in line and ("_cla_py" in line or "category_label_advise.py" in line))
    first = max(n for n in range(at) if "[ -f " in lines[n] and "category_label_advise.py" in lines[n])
    last = next(n for n in range(at, len(lines)) if lines[n].strip() == "fi")
    return "\n".join(lines[first:last + 1])


@pytest.mark.parametrize("wrapper", sorted(WRAPPERS))
def test_a_tree_without_the_helper_stays_quiet_and_one_with_it_advises(world, tmp_path, wrapper):
    """The second run is the control: the same lines pointed at the real tree do advise, so the
    test for the file is not one that is always false."""
    env = {**os.environ, "GATE_LOG_ALLOW_PYTEST": "1", "STORAGE_BACKEND": "local", "MSYS_NO_PATHCONV": "1",
           "MIND_META": str(world.parent / "meta"), "MIND_WORLD": str(world), "PY_REAL": sys.executable}
    bare = tmp_path / "bare" / "core"
    (bare / "scripts").mkdir(parents=True)
    for core, advised in ((bare, False), (SCRIPTS.parent, True)):
        script = tmp_path / ("frag-%s.sh" % advised)
        script.write_text(_GUARDED_HEAD.format(core=core.as_posix()) + _guarded_call(wrapper)
                          + "\necho WRITE_RAN\n", encoding="utf-8")
        r = subprocess.run([BASH, str(script)], capture_output=True, text=True, timeout=120, env=env)
        assert "WRITE_RAN" in r.stdout, (r.returncode, r.stderr)
        assert (ADVISED in r.stderr) is advised, r.stderr
        if not advised:
            assert r.stderr == "", r.stderr


_FRAGMENT = """
set -euo pipefail
BODY='{{"category":"zz-new-label"}}'
printf '%s' "$BODY" | {helper} --store goals || true
echo WRITE_RAN
"""


@pytest.mark.parametrize("helper", ["false", "sh -c 'exit 3'", "/nonexistent/helper/path", "sh -c 'kill -TERM $$'"])
def test_a_broken_helper_cannot_stop_the_write_after_it(tmp_path, helper):
    script = tmp_path / "frag.sh"
    script.write_text(_FRAGMENT.format(helper=helper), encoding="utf-8")
    r = subprocess.run([BASH, str(script)], capture_output=True, text=True, timeout=60)
    assert "WRITE_RAN" in r.stdout, (r.returncode, r.stderr)


def test_the_fragment_would_catch_a_missing_guard(tmp_path):
    script = tmp_path / "frag.sh"
    script.write_text(_FRAGMENT.format(helper="false").replace(" || true", ""), encoding="utf-8")
    r = subprocess.run([BASH, str(script)], capture_output=True, text=True, timeout=60)
    assert "WRITE_RAN" not in r.stdout


def test_the_gate_is_registered_with_every_site():
    reg = yaml.safe_load((PROJECT_ROOT / "core/config/gates.yaml").read_text(encoding="utf-8"))
    row = next((g for g in reg["gates"] if g["id"] == cla.GATE_ID), None)
    assert row is not None, "%s is missing from core/config/gates.yaml" % cla.GATE_ID
    assert row["instrumented"] is True and row["script"] == "core/scripts/category_label_advise.py"
    assert {site["file"] for site in row["sites"]} == {"core/scripts/%s" % name for name in WRAPPERS}
