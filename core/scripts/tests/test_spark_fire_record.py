"""spark-fire-record.sh: the aspirations-spark Step 0.5 record pipeline in one call.

The wrapper must write exactly what the pipeline the skill used to type wrote:
  wm-read.sh spark_fired_session --json | spark-fire-dedup.py record <goal_id> | wm-set.sh spark_fired_session
in the same order, including after a failed wm-read (the helper then emits a
one-entry map), and exit with wm-set's rc. Its only addition is one line naming
the outcome and any failing stage.

Each test stages a relocated root holding COPIES of the wrapper, _paths.sh,
_platform.sh and the real spark-fire-dedup.py (copies, never symlinks:
guard-2534), with wm-read.sh and wm-set.sh stubbed to log their calls. No daemon
is reached and no live working memory is read or written.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _runtime_bash import bash_cmd  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "core" / "scripts"
WRAPPER = SCRIPTS / "spark-fire-record.sh"
SPARK_SKILL = REPO / ".claude" / "skills" / "aspirations-spark" / "SKILL.md"
# Each stub called once. The stages run at the same time, so the log order is
# not the pipeline order; test_wrapper_shape_and_pipeline_order checks that.
CALLS = ["wm-read spark_fired_session --json", "wm-set spark_fired_session"]


def _stub(path: Path, body: str) -> None:
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _run(tmp_path: Path, *args: str, served: str = "null", read_rc: int = 0,
         set_rc: int = 0) -> tuple[subprocess.CompletedProcess, list[str], str | None]:
    """Run the staged wrapper. Returns (result, call log lines, wm-set stdin or None)."""
    root = tmp_path / "root"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("spark-fire-record.sh", "_paths.sh", "_platform.sh", "spark-fire-dedup.py"):
        shutil.copy2(SCRIPTS / name, scripts / name)
    log = tmp_path / "calls.log"
    written = tmp_path / "wm_set_stdin.json"
    _stub(scripts / "wm-read.sh",
          f'echo "wm-read $*" >> {json.dumps(str(log))}\n'
          f'[ {read_rc} -eq 0 ] && printf "%s" {json.dumps(served)}\n'
          f'[ {read_rc} -eq 0 ] || echo "stub: daemon unreachable" >&2\n'
          f'exit {read_rc}')
    _stub(scripts / "wm-set.sh",
          f'echo "wm-set $*" >> {json.dumps(str(log))}\n'
          f'cat > {json.dumps(str(written))}\n'
          f'exit {set_rc}')
    # python3 -> this interpreter, so the run does not depend on the box's PATH.
    shim = tmp_path / "bin"
    shim.mkdir()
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
    })
    r = subprocess.run(bash_cmd(scripts / "spark-fire-record.sh", *args), capture_output=True,
                       text=True, env=env, timeout=60)
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return r, calls, (written.read_text(encoding="utf-8") if written.exists() else None)


def test_records_goal_keeping_recent_entries(tmp_path):
    other = (datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds")
    r, calls, written = _run(tmp_path, "g-REC-01", served=json.dumps({"g-OTHER": other}))
    assert r.returncode == 0, r.stderr
    assert sorted(calls) == CALLS
    m = json.loads(written)
    assert set(m) == {"g-OTHER", "g-REC-01"} and m["g-OTHER"] == other
    assert r.stdout.strip().splitlines()[-1] == "spark-fire-record: g-REC-01 recorded"


def test_failed_read_still_writes_a_one_entry_map_and_names_it(tmp_path):
    """Kept from the typed pipeline: a failed wm-read does not stop the write."""
    r, calls, written = _run(tmp_path, "g-REC-02", read_rc=3)
    assert r.returncode == 0  # wm-set's rc, as the typed pipeline returned
    assert sorted(calls) == CALLS
    assert list(json.loads(written)) == ["g-REC-02"]
    assert "g-REC-02 recorded, but an earlier stage failed: wm-read=3 record=0 wm-set=0" in r.stderr
    assert "recorded" not in r.stdout


def test_failed_set_exits_with_its_rc_and_names_it(tmp_path):
    r, calls, written = _run(tmp_path, "g-REC-03", set_rc=9)
    assert r.returncode == 9
    assert sorted(calls) == CALLS and json.loads(written).keys() == {"g-REC-03"}
    assert "g-REC-03 not recorded: wm-read=0 record=0 wm-set=9" in r.stderr


@pytest.mark.parametrize("args", [(), ("",), ("--help",), ("g-A", "g-B")])
def test_bad_arguments_exit_2_without_reading_or_writing(tmp_path, args):
    r, calls, written = _run(tmp_path, *args)
    assert r.returncode == 2
    assert calls == [] and written is None
    assert "usage: spark-fire-record.sh <goal_id>" in r.stderr


def test_wrapper_shape_and_pipeline_order():
    assert os.access(WRAPPER, os.X_OK)
    src = WRAPPER.read_text(encoding="utf-8")
    assert src.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail',
                 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"',
                 'source "$CORE_ROOT/scripts/_platform.sh"'):
        assert line in src, line
    i_read = src.index('wm-read.sh" spark_fired_session --json')
    i_rec = src.index('spark-fire-dedup.py" record "$GOAL_ID"')
    i_set = src.index('wm-set.sh" spark_fired_session')
    assert i_read < i_rec < i_set
    assert 'exit "${rcs[2]}"' in src


def test_spark_skill_calls_the_wrapper():
    """Step 0.5 reaches this wrapper through spark-open.sh (item 454), which runs it
    first; test_spark_open.py checks that order on the real scripts."""
    body = SPARK_SKILL.read_text(encoding="utf-8")
    assert "Bash: bash core/scripts/spark-open.sh <goal_id>" in body
    assert 'bash "$CORE_ROOT/scripts/spark-fire-record.sh" "$GOAL_ID"' in (
        SCRIPTS / "spark-open.sh").read_text(encoding="utf-8")
    assert "wm-set.sh spark_fired_session" not in body, "the typed pipeline is back in the skill"
