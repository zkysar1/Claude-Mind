"""Reasoning snapshot shape fixes ().

What it pins. The postcompact-restore renderer reads the reasoning snapshot
and prints it in the banner (g-378-18234). Three bugs were measured on zeta:

1. The graceful-stop payload writes flat keys (current_goal, approach, next_step
   at top level), but the renderer only read nested (current_reasoning: {...}).
   Result: those four lines never printed from flat-shape snapshots.

2. key_decisions_this_session was written as a string by the graceful-stop
   payload, but the renderer did decisions[:5] and one bullet per element.
   Result: a string like "Board triage..." gave its first five characters as
   five bullets: "B", "o", "a", "r", "d".

3. The renderer printed "pre-compaction synthesis" with no age check. A
   snapshot 30h old from a previous stop was presented as fresh state.

The fix: accept both shapes, coerce strings to one-item lists, and label
stale snapshots (older than this session's start).
"""
import json
import shutil
from datetime import datetime, timedelta, timezone
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _paths  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

AGENT = "snapshotworker"
RUNNER_SID = "sid-runner-snapshot-0001"
GOAL = "g-378-18234"

_COPY = [
    "postcompact-restore.sh",
    "postcompact-restore.py",
    "_paths.sh",
    "_platform.sh",
    "_paths.py",
    "_path_helpers.py",
    "_resolve_agent_from_sid.py",
    "_session_binding.py",
    "_agents.py",
    "worker_stall.py",
    "held_progress.py",
]

pytestmark = pytest.mark.skipif(
    not (Path(BASH).is_file() or shutil.which(BASH)),
    reason="needs a resolvable bash",
)


@pytest.fixture
def repo(tmp_path):
    """A tmp PROJECT_ROOT: the real hook and restore script, one agent."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in _COPY:
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)

    agent_dir = tmp_path / _paths.AGENTS_PARENT_DIR / AGENT
    session = agent_dir / "session"
    session.mkdir(parents=True)
    world = tmp_path / "w"
    meta = tmp_path / "m"
    world.mkdir()
    meta.mkdir()
    (agent_dir / "local-paths.conf").write_text(
        "WORLD_PATH=%s\nMETA_PATH=%s\n" % (world.as_posix(), meta.as_posix()),
        encoding="utf-8")
    _queue(tmp_path, "in-progress")
    return tmp_path


def _queue(root: Path, status: str) -> None:
    """The world queue."""
    (root / "w" / "aspirations.jsonl").write_text(json.dumps({
        "id": "asp-378", "title": "t", "status": "active",
        "goals": [{"id": GOAL, "title": "g", "status": status}]}) + "\n",
        encoding="utf-8")


def _session_dir(root: Path, sid: str) -> Path:
    return root / _paths.AGENTS_PARENT_DIR / AGENT / _paths.SESSIONS_DIRNAME / sid


def _bind(root: Path, sid: str, started_at: str = None) -> Path:
    """The binding /start writes."""
    d = _session_dir(root, sid)
    d.mkdir(parents=True, exist_ok=True)
    if started_at is None:
        started_at = "2026-12-22T12:00:00"
    (d / "binding.yaml").write_text(
        "session_id: %s\nagent: %s\nmode: autonomous\n"
        "started_at: '%s'\nstarted_by: zakcode\n" % (sid, AGENT, started_at),
        encoding="utf-8")
    return d


def _runner(root: Path, started_at: str = None) -> Path:
    """A runner Body: running-session-id, compact-checkpoint, binding."""
    agent_dir = root / _paths.AGENTS_PARENT_DIR / AGENT
    (agent_dir / "session" / "running-session-id").write_text(
        RUNNER_SID + "\n", encoding="utf-8")
    (agent_dir / "session" / "compact-checkpoint.yaml").write_text(
        "session_id: %s\nactive_context: {}\n" % RUNNER_SID, encoding="utf-8")
    _bind(root, RUNNER_SID, started_at)
    return agent_dir


def _run(root: Path, sid: str):
    """Invoke the hook as the harness does."""
    env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("MIND_")}
    return subprocess.run(
        [BASH, (root / "core" / "scripts" / "postcompact-restore.sh").as_posix()],
        input=json.dumps({"session_id": sid, "source": "compact"}),
        capture_output=True, text=True, env=env, timeout=60)


def test_flat_shape_renders_goal_approach_next_step(repo):
    """The graceful-stop payload writes flat keys; the renderer must read them."""
    agent_dir = _runner(repo)
    session = agent_dir / "session"
    
    # Flat shape: goal, approach, next_step at top level (no current_reasoning)
    flat_snapshot = {
        "goal": "The flat goal",
        "approach": "The flat approach",
        "next_step": "The flat next step",
        "current_theory": "The flat theory",
        "snapshot_at": "2026-12-22T11:00:00",
    }
    import yaml
    (session / "reasoning-snapshot.yaml").write_text(
        yaml.dump(flat_snapshot, default_flow_style=False), encoding="utf-8")
    
    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "REASONING SNAPSHOT" in out
    assert "Goal: The flat goal" in out, "flat goal must render"
    assert "Approach: The flat approach" in out, "flat approach must render"
    assert "Next step: The flat next step" in out, "flat next_step must render"
    assert "Theory: The flat theory" in out, "flat theory must render"


def test_nested_shape_still_renders(repo):
    """The nested shape (current_reasoning: {...}) must still work."""
    agent_dir = _runner(repo)
    session = agent_dir / "session"
    
    nested_snapshot = {
        "current_reasoning": {
            "goal": "The nested goal",
            "approach": "The nested approach",
            "next_step": "The nested next step",
        },
        "snapshot_at": "2026-12-22T11:00:00",
    }
    import yaml
    (session / "reasoning-snapshot.yaml").write_text(
        yaml.dump(nested_snapshot, default_flow_style=False), encoding="utf-8")
    
    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "REASONING SNAPSHOT" in out
    assert "Goal: The nested goal" in out, "nested goal must render"
    assert "Approach: The nested approach" in out, "nested approach must render"
    assert "Next step: The nested next step" in out, "nested next_step must render"


def test_string_key_decisions_coerced_to_one_item_list(repo):
    """A string for key_decisions_this_session must render as one bullet, not five chars."""
    agent_dir = _runner(repo)
    session = agent_dir / "session"
    
    snapshot = {
        "goal": "Test goal",
        "key_decisions_this_session": "Board triage 2026-12-11: 5 posts handled",
        "snapshot_at": "2026-12-22T11:00:00",
    }
    import yaml
    (session / "reasoning-snapshot.yaml").write_text(
        yaml.dump(snapshot, default_flow_style=False), encoding="utf-8")
    
    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "REASONING SNAPSHOT" in out
    assert "Key decisions:" in out
    # The string must render as ONE bullet, not five character bullets
    assert "Board triage 2026-12-11: 5 posts handled" in out, "string must render as one bullet"
    # Must NOT have the old bug: one bullet per character
    lines = out.split("\n")
    decision_lines = [l for l in lines if l.strip().startswith("- ") and "Key decisions:" in out]
    # Find the Key decisions section
    in_decisions = False
    bullet_count = 0
    for line in lines:
        if "Key decisions:" in line:
            in_decisions = True
            continue
        if in_decisions:
            if line.strip().startswith("- "):
                bullet_count += 1
            elif line.strip() == "" or not line.startswith("    "):
                break
    assert bullet_count == 1, f"string must give 1 bullet, got {bullet_count}"


def test_stale_snapshot_labeled_with_age(repo):
    """A snapshot older than the session start must be labeled STALE with age."""
    agent_dir = _runner(repo, started_at="2026-12-22T12:00:00")
    session = agent_dir / "session"
    
    # Snapshot written 30h before session start
    snapshot = {
        "goal": "Old goal",
        "snapshot_at": "2026-12-21T06:00:00",  # 30h before 2026-12-22T12:00:00
    }
    import yaml
    (session / "reasoning-snapshot.yaml").write_text(
        yaml.dump(snapshot, default_flow_style=False), encoding="utf-8")
    
    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "REASONING SNAPSHOT" in out
    assert "STALE" in out, "stale snapshot must be labeled"
    assert "30h" in out or "30 h" in out, "age must be shown"


def test_fresh_snapshot_not_labeled_stale(repo):
    """A snapshot written after the session start must NOT be labeled STALE."""
    agent_dir = _runner(repo, started_at="2026-12-22T12:00:00")
    session = agent_dir / "session"
    
    # Snapshot written 1h after session start
    snapshot = {
        "goal": "Fresh goal",
        "snapshot_at": "2026-12-22T13:00:00",
    }
    import yaml
    (session / "reasoning-snapshot.yaml").write_text(
        yaml.dump(snapshot, default_flow_style=False), encoding="utf-8")
    
    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "REASONING SNAPSHOT" in out
    assert "STALE" not in out, "fresh snapshot must not be labeled stale"


def test_graceful_stop_payload_renders_all_four_lines(repo):
    """The keys the graceful-stop forced flush writes, copied from that skill
    (.claude/skills/aspirations-graceful-stop/SKILL.md, g-378-18234)."""
    agent_dir = _runner(repo)
    (agent_dir / "session" / "reasoning-snapshot.yaml").write_text(
        "current_goal: 'Title of the goal [g-1-1]'\n"
        "approach: 'Re-invoke after interruption'\n"
        "current_theory: 'Resume from the recorded phase'\n"
        "next_step: 'Complete remaining obligations'\n"
        "key_decisions_this_session: 'one short paragraph'\n"
        "trigger: 'pre-stop-resume-auto'\n", encoding="utf-8")

    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "Goal: Title of the goal [g-1-1]" in out, out
    assert "Approach: Re-invoke after interruption" in out, out
    assert "Theory: Resume from the recorded phase" in out, out
    assert "Next step: Complete remaining obligations" in out, out
    assert "- one short paragraph" in out, out


def test_stale_label_when_checkpoint_has_no_session_id(repo):
    """precompact copies session_id from working memory, which can be null:
    the label must come from the SID the hook was handed (g-378-18234)."""
    agent_dir = _runner(repo, started_at="2026-12-22T12:00:00")
    session = agent_dir / "session"
    (session / "compact-checkpoint.yaml").write_text(
        "session_id: null\nactive_context: {}\n", encoding="utf-8")
    (session / "reasoning-snapshot.yaml").write_text(
        "goal: Old goal\nsnapshot_at: '2026-12-21T06:00:00'\n", encoding="utf-8")

    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "REASONING SNAPSHOT" in out
    assert "STALE" in out and "30h" in out, out


def test_emerging_patterns_string_coerced(repo):
    """A string for emerging_patterns must render as one bullet."""
    agent_dir = _runner(repo)
    session = agent_dir / "session"
    
    snapshot = {
        "goal": "Test goal",
        "emerging_patterns": "Pattern one, pattern two, pattern three",
        "snapshot_at": "2026-12-22T11:00:00",
    }
    import yaml
    (session / "reasoning-snapshot.yaml").write_text(
        yaml.dump(snapshot, default_flow_style=False), encoding="utf-8")
    
    r = _run(repo, RUNNER_SID)
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "Emerging patterns:" in out
    assert "Pattern one, pattern two, pattern three" in out, "string must render as one bullet"