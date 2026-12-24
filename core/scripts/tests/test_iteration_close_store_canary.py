"""The last check of a state-update puts a damaged goal store right, and says so.

When a state-update ends, iteration-close.sh looks at both goal stores. One that holds lines but no
readable one is put back from its history, and a goal reports it. Two faults kept that from working:

  - The check copied the snapshot FILE over the store. A snapshot is a delta manifest (gzip in the
    older tree), so the store then held a manifest and no goals, under a log line saying RESTORED.
  - It read its own exit code on the line after the call. set -e had ended the phase by then, so
    the goal was never filed.

The block is cut out of the script and run the way the script runs it, on a store _fileops wrote.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

DAMAGE = b"\0\0\0\0\n\0\0\0\n\0\0\n"


def _block(core_scripts):
    src = (SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    start = src.index("    local _canary_targets=()")
    block = src[start:src.index("\n}\n", start)]
    here = 'CORE_SCRIPTS="$CORE_ROOT/scripts"'
    assert block.count(here) == 1, "re-anchor this test: the check finds _fileops another way now"
    return block.replace(here, f'CORE_SCRIPTS="{core_scripts}"')


def _write(path, text):
    path.write_bytes(text.encode("utf-8"))  # never CRLF: bash reads these


def _run(tmp, *, history="deltas", damaged=True, filer="cat > \"$FILED\""):
    """Write the store three times, damage it, run the check. Returns (process, store, filed goal)."""
    world, core, stubs = tmp / "world", tmp / "core", tmp / "stubs"
    for d in (world, tmp / "meta", tmp / "agent", core / "logs", stubs):
        d.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("FILEOPS_")}
    env.update(MIND_WORLD=str(world), MIND_META=str(tmp / "meta"), STORAGE_BACKEND="local",
               FILEOPS_HISTORY_USE_NEW_STORE="1" if history in ("deltas", "cleaned") else "0",
               FILEOPS_HISTORY_KEEP_LEGACY_WRITES="1" if history == "gzip" else "0",
               FILED=(tmp / "filed.json").as_posix())
    store = world / "aspirations.jsonl"
    subprocess.run([sys.executable, "-c", (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from _fileops import locked_write_jsonl\n"
        "for n in (1, 2, 3):\n"
        "    locked_write_jsonl(sys.argv[2], [{'id': f'asp-{i}', 'round': n} for i in range(3)])\n"
    ), str(SCRIPTS), str(store)], env=env, check=True, capture_output=True)
    if history == "cleaned":  # what the daily clean-up does to snapshots past its age
        subprocess.run([sys.executable, "-c", (
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from _history_store import vacuum\n"
            "assert vacuum(sys.argv[2], dry_run=False, metadata_only_after_days=-1)['manifests_dropped']\n"
        ), str(SCRIPTS), str(world)], env=env, check=True, capture_output=True)
    if damaged:
        store.write_bytes(DAMAGE)
    _write(stubs / "escalation-target.sh", "echo 'asp-9 world'\n")
    _write(stubs / "aspirations-add-goal.sh", filer + "\n")
    _write(tmp / "phase.sh", f"""set -euo pipefail
python3() {{ "{Path(sys.executable).as_posix()}" "$@"; }}
WORLD_DIR="{world.as_posix()}"; AGENT_DIR="{(tmp / 'agent').as_posix()}"
CORE_ROOT="{core.as_posix()}"; SCRIPT_DIR="{stubs.as_posix()}"
NOW_ISO=2026-01-02T03:04:05; GOAL_ID=g-1-1
phase() {{
{_block(SCRIPTS.as_posix())}
}}
phase
echo "the phase went on"
""")
    r = subprocess.run([BASH, (tmp / "phase.sh").as_posix()], env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    filed = tmp / "filed.json"
    return r, store, json.loads(filed.read_text(encoding="utf-8")) if filed.exists() else None


def _records(store):
    return [json.loads(line) for line in store.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("history", ["deltas", "gzip"])
def test_a_damaged_store_gets_its_goals_back(tmp_path, history):
    r, store, goal = _run(tmp_path, history=history)
    assert _records(store) == [{"id": f"asp-{i}", "round": 2} for i in range(3)]
    assert (store.parent / "aspirations.jsonl.corrupt").read_bytes() == DAMAGE
    assert (r.returncode, r.stdout) == (0, "the phase went on\n"), r.stderr
    assert "CANARY" in r.stderr and "restored from a .history snapshot" in r.stderr
    assert goal["priority"] == "HIGH" and "restored from a .history snapshot" in goal["description"]
    assert goal["origin_signal"].startswith("investigate:canary-fired-aspirations.jsonl-")


@pytest.mark.parametrize("history", ["none", "cleaned"])
def test_a_store_that_no_snapshot_can_give_back_is_reported_as_not_restored(tmp_path, history):
    r, store, goal = _run(tmp_path, history=history)
    assert store.read_bytes() == DAMAGE
    assert (r.returncode, r.stdout) == (0, "the phase went on\n"), r.stderr
    assert "NOTHING WAS RESTORED" in goal["description"] and "NOTHING WAS RESTORED" in r.stderr
    assert "It was restored" not in goal["description"]


def test_a_sound_store_is_left_alone(tmp_path):
    r, store, goal = _run(tmp_path, damaged=False)
    assert _records(store) == [{"id": f"asp-{i}", "round": 3} for i in range(3)]
    assert (r.returncode, r.stdout, r.stderr) == (0, "the phase went on\n", "")
    assert goal is None


def test_a_goal_that_cannot_be_filed_says_why_and_the_phase_goes_on(tmp_path):
    r, store, goal = _run(tmp_path, filer="echo 'the queue is closed' >&2; exit 1")
    assert (r.returncode, r.stdout) == (0, "the phase went on\n"), r.stderr
    assert "goal-file failed" in r.stderr and "the queue is closed" in r.stderr
    assert goal is None and _records(store)


def _again(tmp):
    """The next close over the same files."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("FILEOPS_")}
    env.update(MIND_WORLD=str(tmp / "world"), MIND_META=str(tmp / "meta"), STORAGE_BACKEND="local",
               FILED=(tmp / "filed.json").as_posix())
    return subprocess.run([BASH, (tmp / "phase.sh").as_posix()], env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


def test_a_store_that_stays_damaged_is_reported_once(tmp_path):
    r, store, goal = _run(tmp_path, history="none")
    assert goal is not None
    (tmp_path / "filed.json").unlink()
    r = _again(tmp_path)
    assert (r.returncode, r.stdout) == (0, "the phase went on\n"), r.stderr
    assert "NOTHING WAS RESTORED" in r.stderr and not (tmp_path / "filed.json").exists()


def test_a_half_written_store_is_read_again_under_its_lock(tmp_path):
    """A writer that rewrites in place holds the lock: the check waits and then leaves the file alone."""
    r, store, goal = _run(tmp_path, damaged=False)
    lock = store.with_suffix(".lock")
    lock.write_text("another-writer")
    store.write_bytes(b'{"id": ')
    r = _again(tmp_path)
    assert (r.returncode, r.stdout) == (0, "the phase went on\n"), r.stderr
    assert store.read_bytes() == b'{"id": '
