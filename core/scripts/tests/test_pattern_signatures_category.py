"""LLM-reduction item 381 — `pattern-signatures-read.sh --category <c>` and the
endpoint's `category=` query.

Execution reflection (outcome-execution Step 1) read every active signature to
find the ones in goal.category; encode-session Lane 1.4 piped the same read
through an inline filter that checked only a top-level `category`. A signature's
category can also sit in `conditions.category` (reflect-bookkeeping's
context-gap reads it there), so that filter missed those and proposed
duplicates. The endpoint now matches either place.

No live daemon: the endpoint is called in-process with a fake ctx over a temp
world, and the wrapper runs beside a stub `_runtime.sh` that records the query.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS.parents[1]
for _p in (str(SCRIPTS), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _runtime_bash import bash_cmd  # noqa: E402
from mind_api.src.world import pattern_signatures as ep  # noqa: E402

SIGS = [
    {"id": "sig-001", "status": "active", "category": "billing"},
    {"id": "sig-002", "status": "active", "conditions": {"category": "billing"}},
    {"id": "sig-003", "status": "retired", "category": "billing"},
    {"id": "sig-004", "status": "active", "category": "other",
     "conditions": {"category": "other"}},
    {"id": "sig-005", "status": "active", "conditions": ["category billing"]},
]


class _Paths:
    def __init__(self, world):
        self.world = world


class _Ctx:
    def __init__(self, world, query):
        self.paths = _Paths(world)
        self.query = query


@pytest.fixture
def world(tmp_path):
    w = tmp_path / "world"
    w.mkdir()
    (w / "pattern-signatures.jsonl").write_text(
        "".join(json.dumps(s) + "\n" for s in SIGS), encoding="utf-8")
    return w


def _call(world, query):
    resp = ep.read(_Ctx(world, query))
    body = resp.body.decode("utf-8")
    return resp.status, (json.loads(body) if resp.status == 200 else body)


def _ids(rows):
    return [r["id"] for r in rows]


def test_top_level_and_conditions_category_both_match(world):
    status, rows = _call(world, {"category": "billing"})
    assert status == 200
    assert _ids(rows) == ["sig-001", "sig-002", "sig-003"]


def test_status_active_drops_retired(world):
    status, rows = _call(world, {"category": "billing", "status": "active"})
    assert status == 200
    assert _ids(rows) == ["sig-001", "sig-002"]


def test_a_list_valued_conditions_is_not_a_substring_match(world):
    # sig-005 names billing only inside a list: no exact field, no match.
    _, rows = _call(world, {"category": "billing"})
    assert "sig-005" not in _ids(rows)


def test_unknown_category_after_a_read_is_empty_200(world):
    assert _call(world, {"category": "no-such", "status": "active"}) == (200, [])


def test_missing_store_is_503_never_empty(tmp_path):
    w = tmp_path / "empty-world"
    w.mkdir()
    status, body = _call(w, {"category": "billing"})
    assert status == 503 and "store_unreadable" in body


@pytest.mark.parametrize("query", [
    {"category": ""},
    {"category": "billing", "active": "1"},
    {"category": "billing", "summary": "1"},
    {"category": "billing", "id": "sig-001"},
    {"category": "billing", "count": "1"},
])
def test_bad_combinations_are_400(world, query):
    status, body = _call(world, query)
    assert status == 400 and "bad_category_query" in body


def test_existing_flags_unchanged(world):
    _, rows = _call(world, {"active": "1"})
    assert _ids(rows) == ["sig-001", "sig-002", "sig-004", "sig-005"]
    status, _ = _call(world, {})
    assert status == 400


# ---------------------------------------------------------------- wrapper

_STUB_RUNTIME = """\
rt_call() { printf '%s\\n' "$*" >> "$STUB_CALLS"; printf '%s' '[]'; return "${STUB_RC:-0}"; }
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub: no daemon" >&2; exit 1; }
rt_url_encode() { printf '%s' "$1"; }
"""


@pytest.fixture
def stub_tree(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("pattern-signatures-read.sh", "_argv_strict.sh"):
        shutil.copy(SCRIPTS / name, scripts / name)
    (scripts / "_runtime.sh").write_text(_STUB_RUNTIME, encoding="utf-8")
    return tmp_path


def _run(stub_tree, argv, rc=0):
    calls = stub_tree / "calls.log"
    calls.write_text("", encoding="utf-8")
    env = dict(os.environ, STUB_CALLS=calls.as_posix(), STUB_RC=str(rc),
               STORAGE_BACKEND="local")
    r = subprocess.run(
        bash_cmd(stub_tree / "core" / "scripts" / "pattern-signatures-read.sh", *argv),
        capture_output=True, text=True, input="", env=env, cwd=str(stub_tree),
        timeout=60)
    return r, [c for c in calls.read_text(encoding="utf-8").splitlines() if c]


@pytest.mark.parametrize("argv,query", [
    (["--active", "--category", "billing"], "category=billing&status=active"),
    (["--category", "billing", "--active"], "category=billing&status=active"),
    (["--category", "billing"], "category=billing"),
    (["--all", "--category", "billing"], "category=billing"),
    (["--active"], "active=1"),
])
def test_wrapper_query(stub_tree, argv, query):
    r, calls = _run(stub_tree, argv)
    assert r.returncode == 0, r.stderr
    assert calls == [f"GET /v1/pattern-signatures/read --query {query}"]


@pytest.mark.parametrize("argv", [
    ["--active", "--category", ""],
    ["--active", "--category"],
    ["--category", "--active"],
    ["--category", "billing", "--summary"],
    ["--category", "billing", "--count"],
    ["--category", "billing", "--id", "sig-001"],
    ["--category", "billing", "--active", "--all"],
])
def test_wrapper_refuses_before_the_daemon(stub_tree, argv):
    r, calls = _run(stub_tree, argv)
    assert r.returncode == 2, (argv, r.returncode, r.stderr)
    assert calls == []


def test_daemon_error_exits_nonzero_with_restart_hint(stub_tree):
    # A daemon that predates category= answers 400 missing_flag (rt rc 2).
    r, calls = _run(stub_tree, ["--active", "--category", "billing"], rc=2)
    assert r.returncode == 1
    assert "predates --category" in r.stderr
    assert len(calls) == 1


def test_summary_names_the_category_and_a_status_that_is_not_active(world):
    """Step 1b looks in --summary for a related category's signature before it makes a new one."""
    lines = dict(l.split(": ", 1) for l in ep.read(_Ctx(world, {"summary": "1"})).body.decode().splitlines())
    assert lines["sig-001"].endswith(" category=billing")
    assert lines["sig-002"].endswith(" category=billing")        # conditions.category counts too
    assert lines["sig-003"].endswith(" category=billing status=retired")
    assert lines["sig-004"].endswith(" category=other")          # the same value twice is printed once
    assert lines["sig-005"].endswith(" category=?")


def test_consumers_use_the_flag():
    enc = (REPO_ROOT / ".claude/skills/encode-session/SKILL.md").read_text(encoding="utf-8")
    assert "pattern-signatures-read.sh --active --category <category>" in enc
    assert "s.get('category')==" not in enc
    ex = (REPO_ROOT / "core/config/reflect-modes/outcome-execution.md").read_text(encoding="utf-8")
    assert "pattern-signatures-read.sh --active --category {goal.category}" in ex
    # A category match is exact, so one in a related category is looked for before a new signature is
    # made; and a failed read is not an empty list.
    step1 = ex[ex.index("## Step 1: Pattern Signature Check"):ex.index("## Step 2:")]
    assert "No match, [] included: before 1b scan --summary" in step1
    assert "exit 1: read failed" in step1 and "exit 1: the read failed" in enc
    hyp = (REPO_ROOT / "core/config/reflect-modes/outcome-hypothesis-2.md").read_text(encoding="utf-8")
    step75 = hyp[hyp.index("## Step 7.5: Update Pattern Signatures"):hyp.index("## Step 7.5b:")]
    assert "pattern-signatures-read.sh --active --category {hypothesis.category}" in step75
    assert "Bash: pattern-signatures-read.sh --active   (load all" not in hyp
    # The same related-category scan before step 2 makes a signature; a failed read or scan is not "no match".
    assert "No match, [] included: before step 2 scan --summary" in step75
    assert "exit 1: read failed, skip Step 7.5" in step75 and "(exit 1: no step 2)" in step75
    # Step 3's matched signature may sit outside the category read.
    assert "pattern_match (not loaded: read it by --id)" in step75
