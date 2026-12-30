"""A compaction in the middle of a graceful stop ().

The text a Mind read after it named the loop's way back in: a wake-up, which is refused once D1 has set IDLE, the slot
restore, and the call that opens a round, which ran and selected a goal. The slot restore also used up the file by
which stop-bounded.sh knew of the compaction, so the short ending made for this very case (g-374-17021) stood aside.

Lanes:
  1. while this session's stop is asked for or unfinished, every reader's text names the stop, the lines it kept, and
     nothing of a loop; a stop that can't be read leaves the loop's text as it was
  2. the chain by its own commands, in a served home's call shape: the two hooks with only the payload to go by, then
     the slot restore, then the stop's own question, which still answers with the short ending
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
for p in (SCRIPTS, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import stop_bounded as sb  # noqa: E402
import stop_in_progress as sip  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from test_graceful_stop_d7_signoff import _bash, _stopping_agent, _vessel_env, workspace  # noqa: E402
from test_postcompact_restore_resident import _anchor, _checkpoint, _load  # noqa: E402
from test_stop_bounded import QUEUED, _d4, _served  # noqa: E402
from test_stop_in_progress import stands  # noqa: E402

__all__ = ["workspace"]  # the shared copied-core sandbox fixture

SID = "sid-compacted-stop"
STOP_CALL = "Your next call is Skill(aspirations-graceful-stop) with args='--resume'"
KEPT = "- 2026-12-21: an aspire only walks me there, so greet with say"
#: What opens a round, or takes a stopped Mind for a running one.
LOOP_WORDS = ("ScheduleWakeup(", "compact-restore-slots.sh", "iteration-open.sh", "Re-enter /aspirations loop",
              "Resume execution on THIS goal", "Skill('character-loop')", "character-next.sh", "Skill('v2-run')", "goal-selector.sh")

READERS = {"a resident": {"zakcode": "sid-1"}, "Claude Code": {"claudecode": "1"},
           "the small loop": {"zakcode": "sid-1", "profile": "game-character"}, "v2": {"zakcode": "sid-1", "profile": "v2"}}
STAGES = {"asked for": {"state": "RUNNING", "requested": True}, "half done": {}}


def _restored(monkeypatch, tmp_path, capsys, reader, stage):
    mod, agent_dir = _load(monkeypatch, tmp_path, **READERS[reader])
    monkeypatch.setenv("MIND_SID", "S")
    _anchor(agent_dir)
    _checkpoint(agent_dir)
    stands(agent_dir / "session", **STAGES[stage])
    kept = {"_kept_lines": KEPT, "_small_loop_kept_lines": KEPT + " (small loop)"}
    for name, line in kept.items():
        monkeypatch.setattr(mod, name, lambda line=line: [line])
    mod.main()
    got = capsys.readouterr()
    return got.out, got.err, kept["_small_loop_kept_lines" if reader == "the small loop" else "_kept_lines"]


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("reader", READERS)
def test_a_stop_under_way_is_all_the_text_names(reader, stage, monkeypatch, tmp_path, capsys):
    out, _, kept = _restored(monkeypatch, tmp_path, capsys, reader, stage)
    assert STOP_CALL in out
    assert kept in out.splitlines()
    assert not [words for words in LOOP_WORDS if words in out]


@pytest.mark.parametrize("reader", READERS)
def test_a_stop_that_cannot_be_read_leaves_the_loops_text(reader, monkeypatch, tmp_path, capsys):
    def boom(*_a):
        raise OSError("boom")
    monkeypatch.setattr(sip, "restore_text_for", boom)
    out, err, kept = _restored(monkeypatch, tmp_path, capsys, reader, "half done")
    assert STOP_CALL not in out and kept in out.splitlines()
    assert [words for words in LOOP_WORDS if words in out]
    assert "stop state not read: OSError: boom" in err


def _hook(root, script):
    """As the harness runs it: the payload on stdin and no name of the agent anywhere."""
    env = {k: v for k, v in _vessel_env("x").items() if k != "MIND_AGENT"}
    return subprocess.run([BASH, str(root / "core" / "scripts" / script)], cwd=root, env=env,
                          input=json.dumps({"session_id": SID, "trigger": "auto", "source": "compact"}),
                          capture_output=True, text=True, timeout=180)


def test_the_short_ending_outlives_the_restored_minds_first_call(workspace, tmp_path):
    agent = "zz-compacted-stop"
    sess = _stopping_agent(workspace, agent, tmp_path, handoff=False)
    (sess / "running-session-id").write_text(SID + "\n", encoding="utf-8")
    (sess / "working-memory.yaml").write_text(yaml.safe_dump(QUEUED), encoding="utf-8")
    bound = sess.parent / "sessions" / SID
    bound.mkdir(parents=True)
    (bound / "binding.yaml").write_text(f"session_id: {SID}\nagent: {agent}\nmode: autonomous\n"
                                        "started_at: '2026-12-25T00:00:00'\nstarted_by: claude-code\n", encoding="utf-8")
    assert _d4(workspace, agent, _served(agent), "check").stdout.startswith(sb.FULL), "nothing was compacted yet"

    saved = _hook(workspace, "precompact-checkpoint.sh")
    assert (sess / "compact-checkpoint.yaml").is_file(), saved.stdout + saved.stderr
    restored = _hook(workspace, "postcompact-restore.sh")
    assert STOP_CALL in restored.stdout, restored.stdout + restored.stderr

    slots = _bash(workspace, agent, f"MIND_AGENT={agent} bash core/scripts/compact-restore-slots.sh")
    assert not (sess / "compact-checkpoint.yaml").exists(), slots.stdout + slots.stderr
    got = _d4(workspace, agent, _served(agent), "check")
    assert got.stdout.startswith(sb.BOUNDED), got.stdout + got.stderr
