"""experience-recompute-index.sh --summary (LLM-reduction item 458).

Hypothesis Step 7.7f Part 1 calls the wrapper for its side effect: the daemon
rebuilds agents/<agent>/experiential-index.yaml from the pipeline. Without a flag
the wrapper prints the whole index as indented JSON (about 98 KB for a real
agent), which nothing in the reflection reads. --summary runs the same call and
prints one line; a reply it cannot read prints a failure line, never zero counts.

Two harnesses:
  * DaemonFixture (the real daemon in-process over a temp world, the real wrapper
    as a subprocess with RT_DIR pointed at it) for what lands: the same index file
    with and without the flag, and the one line built from it.
  * A stub root (the real wrapper and _argv_strict.sh, a stubbed _runtime.sh) for
    the replies and failures a live daemon cannot be made to give.
Nothing here touches a governed store or the live daemon (RT_NO_AUTOSPAWN=1).
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402

WRAPPER = "experience-recompute-index.sh"


# ----------------------------------------------------------- daemon harness ---

def _rec(rid, outcome, category, **extra):
    return dict({"id": rid, "outcome": outcome, "category": category}, **extra)


PIPELINE = [
    _rec("h-1", "CONFIRMED", "alpha-cat"),
    _rec("h-2", "CONFIRMED", "alpha-cat"),
    _rec("h-3", "CORRECTED", "beta-cat",
         context_consulted={"context_quality": {"usefulness": "helpful"}}),
    _rec("h-4", "PENDING", "gamma-cat"),
]


@pytest.fixture()
def df(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    with DaemonFixture(world) as fixture:
        yield fixture


def _seed(df, records):
    (df.world / "pipeline.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _index_file(df):
    return df.project_root / "agents" / df.agent / "experiential-index.yaml"


def _run(df, *args):
    env = os.environ.copy()
    env.pop("RT_PORT_FILE", None)
    env.update(RT_DIR=str(df.runtime_dir), MIND_AGENT=df.agent, STORAGE_BACKEND="local",
               MIND_WORLD=str(df.world), MIND_META=str(df.project_root / "meta"),
               RT_NO_AUTOSPAWN="1")
    return subprocess.run([BASH, str(CORE_SCRIPTS / WRAPPER), *args], capture_output=True,
                          text=True, cwd=str(PROJECT_ROOT), env=env, timeout=120,
                          stdin=subprocess.DEVNULL)


def test_summary_prints_one_line_with_the_counts_and_writes_the_index(df):
    _seed(df, PIPELINE)
    res = _run(df, "--summary")
    assert res.returncode == 0, res.stdout + res.stderr
    today = datetime.date.today().isoformat()
    assert res.stdout == (
        "experiential index rebuilt: total_resolved 3 (accuracy 66.7%%), by_category 2, "
        "by_violation_cause 1, by_context_quality 1, last_updated %s\n" % today)
    assert "total_resolved: 3" in _index_file(df).read_text(encoding="utf-8")


def test_the_flag_writes_the_same_index_and_no_flag_still_prints_it(df):
    _seed(df, PIPELINE)
    plain = _run(df)
    assert plain.returncode == 0, plain.stdout + plain.stderr
    idx = json.loads(plain.stdout)
    assert idx["summary"]["total_resolved"] == 3
    assert plain.stdout == json.dumps(idx, indent=2, ensure_ascii=False) + "\n"
    written = _index_file(df).read_bytes()
    _index_file(df).unlink()
    summary = _run(df, "--summary")
    assert summary.returncode == 0, summary.stdout + summary.stderr
    assert _index_file(df).read_bytes() == written


def test_an_empty_pipeline_says_zero_may_mean_a_missing_pipeline(df):
    res = _run(df, "--summary")
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.startswith(
        "experiential index rebuilt: total_resolved 0 (accuracy 0.0%; zero resolved: "
        "a missing pipeline reads the same), by_category 0,")


@pytest.mark.parametrize("args", [["--sumary"], ["-h"], ["--summary", "extra"], ["summary"]])
def test_any_other_argument_exits_2_and_rebuilds_nothing(df, args):
    _seed(df, PIPELINE)
    res = _run(df, *args)
    assert res.returncode == 2, res.stdout + res.stderr
    assert res.stdout == ""
    assert "Accepted flags: --summary" in res.stderr
    assert not _index_file(df).exists()


# ------------------------------------------------------------- stub harness ---

RUNTIME_STUB = """#!/usr/bin/env bash
rt_python_launcher() { echo "%(py)s"; }
rt_call() {
    [ "${STUB_RC:-0}" = "0" ] || { echo '{"error":"boom"}' >&2; return "$STUB_RC"; }
    printf '%%s' "$STUB_BODY"
}
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "no daemon: $1" >&2; exit 1; }
""" % {"py": Path(sys.executable).as_posix()}

INDEX = {"last_updated": "2026-12-21",
         "summary": {"total_resolved": 1808, "total_correct": 1087,
                     "total_incorrect": 721, "accuracy_pct": 60.1},
         "by_category": {"a": {}, "b": {}}, "by_violation_cause": {"a": 3},
         "by_context_quality": {"a": {}, "b": {}, "c": {}}}


@pytest.fixture()
def stub(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in (WRAPPER, "_argv_strict.sh"):
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    (scripts / "_runtime.sh").write_text(RUNTIME_STUB, encoding="utf-8")
    return tmp_path


def _stub_run(root, *args, body="", rc=0):
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(root),
           "STUB_BODY": body, "STUB_RC": str(rc)}
    return subprocess.run([BASH, (root / "core" / "scripts" / WRAPPER).as_posix(), *args],
                          cwd=str(root), capture_output=True, text=True, timeout=60, env=env,
                          stdin=subprocess.DEVNULL)


def test_stub_success_line_is_built_from_the_reply(stub):
    res = _stub_run(stub, "--summary", body=json.dumps({"ok": True, "index": INDEX}))
    assert res.returncode == 0, res.stderr
    assert res.stdout == (
        "experiential index rebuilt: total_resolved 1808 (accuracy 60.1%), by_category 2, "
        "by_violation_cause 1, by_context_quality 3, last_updated 2026-12-21\n")


@pytest.mark.parametrize("reply", [
    {"ok": False, "error": "write_failed"},
    {"ok": True, "index": {k: v for k, v in INDEX.items() if k != "summary"}},
    {"ok": True, "index": dict(INDEX, summary={"accuracy_pct": 0.0})},
    {"ok": True, "index": dict(INDEX, by_context_quality=None)},
    {"ok": True, "index": "not an object"},
])
def test_a_reply_without_a_readable_index_never_prints_counts(stub, reply):
    body = json.dumps(reply)
    res = _stub_run(stub, "--summary", body=body)
    assert res.returncode == 0, res.stderr
    assert res.stdout == ("experience-recompute-index: no readable index in the response "
                          "(exit 0): %s\n" % " ".join(body[:200].split()))


@pytest.mark.parametrize("body", ["", "<html>500</html>", "[1, 2]", "null"])
def test_a_body_that_is_not_a_json_object_keeps_exit_1(stub, body):
    plain = _stub_run(stub, body=body)
    assert plain.returncode == 1
    res = _stub_run(stub, "--summary", body=body)
    assert res.returncode == 1
    assert res.stdout == ("experience-recompute-index: no readable index in the response "
                          "(exit 1): %s\n" % body)


def test_the_failure_snippet_is_cut_to_200_chars_on_one_line(stub):
    body = '{"ok": false,\n"error": "' + "x" * 400 + '"}'
    res = _stub_run(stub, "--summary", body=body)
    assert res.stdout.count("\n") == 1
    assert res.stdout.endswith(" ".join(body[:200].split()) + "\n")


@pytest.mark.parametrize("rc,code", [(2, 1), (3, 1), (5, 5)])
def test_a_failed_call_prints_its_rc_and_keeps_the_exit_code(stub, rc, code):
    plain = _stub_run(stub, rc=rc)
    res = _stub_run(stub, "--summary", rc=rc)
    assert plain.returncode == res.returncode == code
    assert plain.stdout == ""
    assert res.stdout == ("experience-recompute-index: recompute failed: rt_call rc %d "
                          "(exit %d)\n" % (rc, code))
    assert res.stderr == plain.stderr


def test_without_the_flag_the_stub_prints_the_index_as_before(stub):
    res = _stub_run(stub, body=json.dumps({"ok": True, "index": INDEX}))
    assert res.returncode == 0, res.stderr
    assert res.stdout == json.dumps(INDEX, indent=2, ensure_ascii=False) + "\n"
    junk = _stub_run(stub, body=json.dumps({"ok": False, "error": "e"}))
    assert junk.returncode == 0
    assert json.loads(junk.stdout) == {"ok": False, "error": "e"}


# ------------------------------------------------------------------- prose ---

def test_step_7_7f_part_1_makes_the_summary_call():
    text = (PROJECT_ROOT / "core" / "config" / "reflect-modes"
            / "outcome-hypothesis-2.md").read_text(encoding="utf-8")
    part1 = text[text.index("# Part 1: Experiential Index"):text.index("# Part 2:")]
    assert "\nBash: experience-recompute-index.sh --summary\n" in part1
