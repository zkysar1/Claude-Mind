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


def _run_stubbed(tmp_path: Path, *args: str, record_rc: int = 0, open_rc: int = 0):
    """Both children stubbed. Returns (result, call log lines)."""
    scripts, env = _stage(tmp_path, ())
    log = json.dumps(str(tmp_path / "calls.log"))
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
    assert "Bash: bash core/scripts/spark-open.sh <goal_id>" in step
    replay = text[text.index("### Worker Spark Replay"):text.index("## Spark Check")]
    assert "rc 4 = only the fire record failed" in replay
    assert "spark-capture-batch.sh open --closing-goal" in replay  # the no-goal_id run
