"""spark-open.sh: aspirations-spark Step 0.5 and the Worker Spark Replay's open in one call.

The wrapper runs `spark-fire-record.sh <goal_id>` and then
`spark-capture-batch.sh open --closing-goal <goal_id>`, passing both outputs
through, and exits so that neither failure hides behind the other: the open's
code when it is not 0, 4 when only the record failed, 9 on bad arguments with
nothing run (LLM-reduction item 454).

Each test stages a relocated root holding COPIES of the scripts it runs (copies,
never symlinks: guard-2534). The stub tests replace both children with scripts
that log their calls. The end-to-end test runs the real children with only
wm-read.sh, wm-set.sh and execution-diary.sh stubbed, so no daemon is reached
and no live working memory or diary is read or written.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _runtime_bash import bash_cmd  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "core" / "scripts"
WRAPPER = SCRIPTS / "spark-open.sh"
SPARK_SKILL = REPO / ".claude" / "skills" / "aspirations-spark" / "SKILL.md"


def _stub(path: Path, body: str) -> None:
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _stage(tmp_path: Path, copies: tuple[str, ...]) -> tuple[Path, dict]:
    """A relocated root with copies of `copies`; returns (scripts dir, env)."""
    root = tmp_path / "root"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("spark-open.sh", "_paths.sh", "_platform.sh") + copies:
        shutil.copy2(SCRIPTS / name, scripts / name)
    shim = tmp_path / "bin"
    shim.mkdir()
    # python3 -> this interpreter, so the run does not depend on the box's PATH.
    _stub(shim / "python3", f'exec {json.dumps(sys.executable)} "$@"')
    agent_dir = root / "agents" / "tst"
    agent_dir.mkdir(parents=True)
    world, meta = root / "world", root / "meta"
    world.mkdir()
    meta.mkdir()
    (agent_dir / "local-paths.conf").write_text(
        f'WORLD_PATH="{world.as_posix()}"\nMETA_PATH="{meta.as_posix()}"\n', encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "PATH": f"{shim}{os.pathsep}{env.get('PATH', '')}",
        "STORAGE_BACKEND": "local",
        "MIND_AGENT": "tst",
        "MIND_AGENT_DIR": str(agent_dir),
        "MIND_WORLD": str(world),
        "MIND_META": str(meta),
        "MIND_SID": "sid-test",
    })
    return scripts, env


QUESTIONS_OK = 'printf \'[\\n  {"id": "sq-001", "category": "c", "text": "t"}\\n]\\n\''
MANIFEST_OK = 'echo \'{"state": "ok", "goal_id": "g-OPN-10", "sig_ids": ["sig-1"]}\''


def _run_stubbed(tmp_path: Path, *args: str, record_rc: int = 0, open_rc: int = 0,
                 boost: str = 'echo "BOOST: not set"', questions: str = QUESTIONS_OK,
                 manifest: str = MANIFEST_OK):
    """All children stubbed; `boost`, `questions` and `manifest` are the read stubs'
    bodies. Returns (result, call log lines)."""
    scripts, env = _stage(tmp_path, ())
    log = json.dumps(str(tmp_path / "calls.log"))
    _stub(scripts / "boost-sparks-consume.sh", f'echo "boost $*" >> {log}\n{boost}')
    _stub(scripts / "spark-questions-read.sh", f'echo "questions $*" >> {log}\n{questions}')
    _stub(scripts / "goal-retrieval-manifest.sh", f'echo "manifest $*" >> {log}\n{manifest}')
    _stub(scripts / "spark-fire-record.sh",
          f'echo "record $*" >> {log}\n'
          f'if [ {record_rc} -eq 0 ]; then echo "spark-fire-record: $1 recorded"; '
          'else echo "spark-fire-record: $1 not recorded: '
          f'wm-read=0 record=0 wm-set={record_rc}" >&2; fi\n'
          f'exit {record_rc}')
    _stub(scripts / "spark-capture-batch.sh",
          f'echo "open $*" >> {log}\n'
          'echo "empty: worker-spark-replay checked, 0 observations (recorded)"\n'
          'echo \'{"state": "empty", "provenance": "recorded"}\'\n'
          f'exit {open_rc}')
    r = subprocess.run(bash_cmd(scripts / "spark-open.sh", *args), capture_output=True,
                       text=True, env=env, timeout=60)
    logf = tmp_path / "calls.log"
    return r, (logf.read_text(encoding="utf-8").splitlines() if logf.exists() else [])


def test_records_then_opens_for_the_same_goal(tmp_path):
    r, calls = _run_stubbed(tmp_path, "g-OPN-01")
    assert r.returncode == 0, r.stderr
    assert calls == ["record g-OPN-01", "open open --closing-goal g-OPN-01"]
    out = r.stdout.splitlines()
    assert out == ["spark-fire-record: g-OPN-01 recorded",
                   "spark-open: fire-record rc 0",
                   "empty: worker-spark-replay checked, 0 observations (recorded)",
                   '{"state": "empty", "provenance": "recorded"}']


def test_failed_record_still_opens_and_exits_4(tmp_path):
    """Fail-open: the record never stops the open, and its failure is not hidden
    behind the open's 0."""
    r, calls = _run_stubbed(tmp_path, "g-OPN-02", record_rc=9)
    assert r.returncode == 4
    assert calls == ["record g-OPN-02", "open open --closing-goal g-OPN-02"]
    assert "g-OPN-02 not recorded: wm-read=0 record=0 wm-set=9" in r.stderr
    assert "spark-open: fire-record rc 9" in r.stdout
    assert r.stdout.splitlines()[-1] == '{"state": "empty", "provenance": "recorded"}'


@pytest.mark.parametrize("record_rc", [0, 5])
@pytest.mark.parametrize("open_rc", [2, 3])
def test_open_failure_is_the_exit_code(tmp_path, open_rc, record_rc):
    """The open's 2 and 3 pass through, whatever the record did; the record's
    code stays on its own line."""
    r, calls = _run_stubbed(tmp_path, "g-OPN-03", record_rc=record_rc, open_rc=open_rc)
    assert r.returncode == open_rc
    assert calls == ["record g-OPN-03", "open open --closing-goal g-OPN-03"]
    assert f"spark-open: fire-record rc {record_rc}" in r.stdout


@pytest.mark.parametrize("args", [(), ("",), ("--help",), ("g-A", "g-B")])
def test_bad_arguments_exit_9_and_run_nothing(tmp_path, args):
    r, calls = _run_stubbed(tmp_path, *args)
    assert r.returncode == 9
    assert calls == []
    assert "usage: spark-open.sh <goal_id>" in r.stderr
    assert r.stdout == ""


@pytest.mark.parametrize("boost,line", [
    ('echo "BOOST: set (not cleared)"', "spark-open: boost: set"),
    ('echo "BOOST: not set"', "spark-open: boost: not set"),
])
def test_boost_peeks_between_record_and_open(tmp_path, boost, line):
    """--boost (item 483) runs the read-only peek after the record and before the
    open, prints one line, and leaves the open's line and JSON last."""
    r, calls = _run_stubbed(tmp_path, "g-OPN-05", "--boost", boost=boost)
    assert r.returncode == 0, r.stderr
    assert calls == ["record g-OPN-05", "boost --peek", "open open --closing-goal g-OPN-05"]
    assert r.stdout.splitlines() == ["spark-fire-record: g-OPN-05 recorded",
                                     "spark-open: fire-record rc 0", line,
                                     "empty: worker-spark-replay checked, 0 observations (recorded)",
                                     '{"state": "empty", "provenance": "recorded"}']


@pytest.mark.parametrize("boost,reason", [
    ('echo "BOOST: unknown - wm-read.sh boost_generative_sparks: daemon down" >&2; exit 1',
     "rc 1: BOOST: unknown - wm-read.sh boost_generative_sparks: daemon down"),
    ("exit 7", "rc 7: no output"),
    ('echo "BOOST: consumed - read x"', "rc 0: BOOST: consumed - read x"),
    ('echo "BOOST: not set"; echo "warning" >&2', "rc 0: warning"),
])
def test_boost_read_that_fails_says_not_read_never_not_set(tmp_path, boost, reason):
    """A failed or unparseable peek prints `boost: not read (<reason>)`, so the
    Program-Alignment step falls back to its consume call; never `boost: not set`."""
    r, calls = _run_stubbed(tmp_path, "g-OPN-06", "--boost", boost=boost)
    assert r.returncode == 0, r.stderr
    assert f"spark-open: boost: not read ({reason})" in r.stdout.splitlines()
    assert "spark-open: boost: not set" not in r.stdout
    assert calls[-1] == "open open --closing-goal g-OPN-06"


@pytest.mark.parametrize("record_rc,open_rc,want", [(9, 0, 4), (0, 3, 3), (0, 0, 0)])
def test_boost_never_changes_the_exit_code(tmp_path, record_rc, open_rc, want):
    r, _ = _run_stubbed(tmp_path, "g-OPN-07", "--boost", record_rc=record_rc, open_rc=open_rc,
                        boost='echo "BOOST: unknown - x" >&2; exit 1')
    assert r.returncode == want


def test_without_boost_the_peek_never_runs(tmp_path):
    _, calls = _run_stubbed(tmp_path, "g-OPN-08")
    assert not any(c.startswith("boost") for c in calls)


@pytest.mark.parametrize("args", [("g-A", "--boost", "x"), ("--boost", "g-A"),
                                  ("--boost",), ("g-A", "--boostx"), ("--boost", "--boost"),
                                  ("g-A", "--questions", "--questions"),
                                  ("g-A", "--manifest", "--boost", "--manifest"),
                                  ("--questions", "g-A"), ("g-A", "--questions", "x"),
                                  ("g-A", "--question")])
def test_bad_boost_arguments_exit_9_and_run_nothing(tmp_path, args):
    r, calls = _run_stubbed(tmp_path, *args)
    assert r.returncode == 9 and calls == [] and r.stdout == ""
    assert "usage: spark-open.sh <goal_id>" in r.stderr


@pytest.mark.parametrize("args", [("--boost", "--questions", "--manifest"),
                                  ("--manifest", "--questions", "--boost")])
def test_questions_and_manifest_print_before_the_open(tmp_path, args):
    """--questions and --manifest (item 518) run the spark skill's two fixed reads after
    the peek, in that order, whatever the flag order, and leave the open's lines last."""
    r, calls = _run_stubbed(tmp_path, "g-OPN-10", *args)
    assert r.returncode == 0, r.stderr
    assert calls == ["record g-OPN-10", "boost --peek", "questions --active --brief",
                     "manifest --goal-id g-OPN-10", "open open --closing-goal g-OPN-10"]
    out = r.stdout.splitlines()
    assert out[2:] == ["spark-open: boost: not set",
                       "spark-open: questions: [",
                       '  {"id": "sq-001", "category": "c", "text": "t"}',
                       "]",
                       'spark-open: manifest: {"state": "ok", "goal_id": "g-OPN-10", "sig_ids": ["sig-1"]}',
                       "empty: worker-spark-replay checked, 0 observations (recorded)",
                       '{"state": "empty", "provenance": "recorded"}']


def test_each_read_runs_only_on_its_flag(tmp_path):
    r, calls = _run_stubbed(tmp_path, "g-OPN-11", "--manifest")
    assert r.returncode == 0, r.stderr
    assert calls == ["record g-OPN-11", "manifest --goal-id g-OPN-11", "open open --closing-goal g-OPN-11"]
    assert not any("questions:" in x for x in r.stdout.splitlines())


def test_an_empty_active_set_is_an_answer(tmp_path):
    """The reader exits 1 on an unreadable store and never prints [] for it, so an
    rc-0 [] is the store saying no question is active: it passes through."""
    r, _ = _run_stubbed(tmp_path, "g-OPN-12", "--questions", questions="echo '[]'")
    assert "spark-open: questions: []" in r.stdout.splitlines()


@pytest.mark.parametrize("label,flag,kw,reason", [
    ("questions", "--questions",
     {"questions": 'echo "spark-questions-read.sh: daemon unreachable" >&2; exit 1'},
     "rc 1: spark-questions-read.sh: daemon unreachable"),
    ("questions", "--questions", {"questions": "exit 0"}, "rc 0: no output"),
    ("questions", "--questions", {"questions": "echo 'Error: x'"}, "rc 0: not JSON: Error: x"),
    ("questions", "--questions", {"questions": "echo '[]'; exit 3"}, "rc 3: []"),
    ("manifest", "--manifest", {"manifest": "exit 2"}, "rc 2: no output"),
    ("manifest", "--manifest", {"manifest": "echo '[1]'"}, "rc 0: not JSON: [1]"),
])
def test_a_failed_read_says_not_read_never_an_empty_answer(tmp_path, label, flag, kw, reason):
    r, calls = _run_stubbed(tmp_path, "g-OPN-13", flag, **kw)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert f"spark-open: {label}: not read ({reason})" in lines
    assert f"spark-open: {label}: []" not in lines
    assert calls[-1] == "open open --closing-goal g-OPN-13"


def test_a_reads_stderr_is_passed_through_and_kept_off_stdout(tmp_path):
    r, _ = _run_stubbed(tmp_path, "g-OPN-14", "--questions",
                        questions="echo 'autospawned daemon' >&2; echo '[]'")
    assert "spark-open: questions: []" in r.stdout.splitlines()
    assert "autospawned daemon" in r.stderr and "autospawned" not in r.stdout


@pytest.mark.parametrize("record_rc,open_rc,want", [(9, 0, 4), (0, 3, 3), (0, 0, 0)])
def test_the_reads_never_change_the_exit_code(tmp_path, record_rc, open_rc, want):
    r, _ = _run_stubbed(tmp_path, "g-OPN-15", "--questions", "--manifest",
                        record_rc=record_rc, open_rc=open_rc,
                        questions="exit 1", manifest="exit 1")
    assert r.returncode == want


def test_real_manifest_read_is_this_goals_and_printed_whole(tmp_path):
    """--manifest end to end with the real goal-retrieval-manifest.sh over a staged
    agent dir: the one JSON line it prints is the line Phase 6.5 reads."""
    scripts, env = _stage(tmp_path, ("goal-retrieval-manifest.sh", "goal-retrieval-manifest.py",
                                     "_paths.py", "_path_helpers.py"))
    _stub(scripts / "spark-fire-record.sh", "true")
    _stub(scripts / "spark-capture-batch.sh", 'echo "{}"')
    session = Path(env["MIND_AGENT_DIR"]) / "session"
    session.mkdir()
    (session / "retrieval-session.json").write_text(json.dumps({
        "goal_id": "g-OPN-16", "utilization_pending": True,
        "supplementary_detail": [{"type": "pattern_signature", "id": "sig-7"}]}), encoding="utf-8")
    r = subprocess.run(bash_cmd(scripts / "spark-open.sh", "g-OPN-16", "--manifest"),
                       capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    line = next(x for x in r.stdout.splitlines() if x.startswith("spark-open: manifest: "))
    got = json.loads(line[len("spark-open: manifest: "):])
    assert got["state"] == "ok" and got["sig_ids"] == ["sig-7"] and got["goal_id"] == "g-OPN-16"


def test_real_peek_reads_the_flag_and_never_clears_it(tmp_path):
    """--boost end to end with the real consumer: one --json read of the slot and no
    write to it, so the clear is left to the Program-Alignment step."""
    scripts, env = _stage(tmp_path, ("boost-sparks-consume.sh", "boost-sparks-consume.py",
                                     "_runtime_bash.py"))
    log = json.dumps(str(tmp_path / "calls.log"))
    _stub(scripts / "spark-fire-record.sh", f'echo "record $*" >> {log}')
    _stub(scripts / "spark-capture-batch.sh", f'echo "open $*" >> {log}\necho "{{}}"')
    _stub(scripts / "wm-read.sh", f'echo "wm-read $*" >> {log}\nprintf true')
    _stub(scripts / "wm-ages.sh", f'echo "wm-ages $*" >> {log}\nprintf "{{}}"')
    _stub(scripts / "wm-set.sh", f'echo "wm-set $*" >> {log}\ncat >/dev/null')
    r = subprocess.run(bash_cmd(scripts / "spark-open.sh", "g-OPN-09", "--boost"),
                       capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "spark-open: boost: set" in r.stdout.splitlines()
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    assert calls == ["record g-OPN-09", "wm-read boost_generative_sparks --json",
                     "open open --closing-goal g-OPN-09"]


def test_real_children_write_both_rows_under_one_goal(tmp_path):
    """End to end with the real record and open: spark_fired_session and the
    replay's provenance row both carry the goal, which is what spark-fire-dedup.py
    reads under one goal id at Phase -0.5c.2."""
    scripts, env = _stage(tmp_path, (
        "spark-fire-record.sh", "spark-fire-dedup.py", "spark-capture-batch.sh",
        "spark-capture-batch.py", "_paths.py", "_path_helpers.py", "_runtime_bash.py"))
    log = json.dumps(str(tmp_path / "calls.log"))
    wm_set = json.dumps(str(tmp_path / "wm_set_stdin.json"))
    diary = json.dumps(str(tmp_path / "diary_stdin.json"))
    _stub(scripts / "wm-read.sh", f'echo "wm-read $*" >> {log}\nprintf null')
    _stub(scripts / "wm-set.sh", f'echo "wm-set $*" >> {log}\ncat > {wm_set}')
    _stub(scripts / "execution-diary.sh", f'echo "diary $*" >> {log}\ncat > {diary}')
    r = subprocess.run(bash_cmd(scripts / "spark-open.sh", "g-OPN-04"), capture_output=True,
                       text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert list(json.loads((tmp_path / "wm_set_stdin.json").read_text(encoding="utf-8"))) == [
        "g-OPN-04"]
    row = json.loads((tmp_path / "diary_stdin.json").read_text(encoding="utf-8"))
    assert row["goal_id"] == "g-OPN-04"
    assert row["content"] == "worker-spark-replay: checked, 0 observations"
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    assert calls.index("wm-set spark_fired_session") < calls.index(
        "wm-read spark_capture --json --exclude-replay")
    assert r.stdout.splitlines()[:2] == ["spark-fire-record: g-OPN-04 recorded",
                                         "spark-open: fire-record rc 0"]
    assert r.stdout.splitlines()[2].startswith("empty: ")


def test_wrapper_shape():
    assert os.access(WRAPPER, os.X_OK)
    src = WRAPPER.read_text(encoding="utf-8")
    assert src.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail',
                 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"',
                 'source "$CORE_ROOT/scripts/_platform.sh"'):
        assert line in src, line
    assert src.index('spark-fire-record.sh" "$GOAL_ID"') < src.index(
        'spark-capture-batch.sh" open --closing-goal "$GOAL_ID"')


def test_spark_skill_calls_it_in_step_0_5():
    text = SPARK_SKILL.read_text(encoding="utf-8")
    step = text[text.index("**Step 0.5:"):text.index("## Phase 6.5")]
    assert "Bash: bash core/scripts/spark-open.sh <goal_id> --boost --manifest [--questions]" in step
    assert "`--questions`: full spark only" in step
    # Item 518: both reads come from Step 0.5's lines, with today's call kept as the fallback.
    start = text.index("# -- Pattern-Outcome Recording")
    pattern = text[start:text.index("### Goal-Level Spark", start)]
    assert "Step 0.5's manifest: JSON, else Bash: goal-retrieval-manifest.sh --goal-id {goal.id}" in pattern
    adaptive = text[text.index("### Adaptive Spark Questions"):text.index("#### Question handlers")]
    assert ("Step 0.5's questions: list (re-read if spark-review-plan ran), else "
            "Bash: spark-questions-read.sh --active --brief") in adaptive
    assert adaptive.count("spark-questions-read.sh") == 1
    boost = text[text.index("### Program-Alignment Response"):text.index("### Goal-Level Spark")]
    assert "Skip only if Step 0.5 printed `boost: not set`" in boost
    assert "Bash: boost-sparks-consume.sh" in boost
    replay = text[text.index("### Worker Spark Replay"):text.index("## Spark Check")]
    assert "rc 4 = only the fire record failed" in replay
    assert "spark-capture-batch.sh open --closing-goal" in replay  # the no-goal_id run
