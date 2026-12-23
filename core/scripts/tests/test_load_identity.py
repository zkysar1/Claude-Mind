"""load-identity.py: orchestrator Phase -0.5d reads self.md and program.md once per context.

The loop Read the whole self.md (52-58 KB) and cat program.md at the top of every
iteration. The loader prints a path only when this session's context-reads tracker
holds no whole Read of it, or the file's bytes changed since the loader last
printed it. These pin the safety half: a compaction or session start (empty
tracker), an edit by any route, an ignored print and a ranged Read all bring the
read back, and a tracker error prints everything.

In-process tests drive the engine against a Scope on tmp_path (no live tracker);
the two end-to-end tests run the REAL record hook and wrapper against a throwaway
agent under agents/, removed afterwards (the production shape, guard-920).
"""
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
SCRIPT_DIR = TESTS_DIR.parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
from _bash_helpers import BASH  # noqa: E402

import context_reads as engine  # noqa: E402

_spec = importlib.util.spec_from_file_location("_load_identity", SCRIPT_DIR / "load-identity.py")
li = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(li)

SID = "load-identity-sid-001"


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / "proj"
    agent = project / "agents" / "a"
    world = tmp_path / "world"
    (agent / "sessions" / SID).mkdir(parents=True)
    (agent / "session").mkdir()
    world.mkdir()
    (agent / "self.md").write_text("# self\nI exist.\n", encoding="utf-8")
    (world / "program.md").write_text("# program\n", encoding="utf-8")
    return engine.Scope(project_root=project, world_dir=world, agent_dir=agent, agent_name="a")


def _self(scope):
    return engine.normalize_path(Path(scope.agent_dir) / "self.md")


def _program(scope):
    return engine.normalize_path(Path(scope.world_dir) / "program.md")


def _read(scope, path, partial=False):
    """What the PostToolUse[Read] hook does: the same engine call."""
    assert engine.run_record(scope, path, session_id=SID, partial=partial) == engine.PASS


def test_fresh_tracker_prints_both_then_nothing_after_whole_reads(scope):
    assert li.to_read(scope, SID) == [_self(scope), _program(scope)]
    _read(scope, _self(scope))
    _read(scope, _program(scope))
    assert li.to_read(scope, SID) == []
    assert li.to_read(scope, SID) == []


def test_compaction_clear_brings_both_back(scope):
    li.to_read(scope, SID)
    _read(scope, _self(scope))
    _read(scope, _program(scope))
    assert li.to_read(scope, SID) == []
    engine.run_clear(scope, session_id=SID)          # precompact / SessionStart(compact)
    assert li.to_read(scope, SID) == [_self(scope), _program(scope)]


def test_new_session_starts_with_both(scope):
    li.to_read(scope, SID)
    _read(scope, _self(scope))
    _read(scope, _program(scope))
    other = "load-identity-sid-002"
    (Path(scope.agent_dir) / "sessions" / other).mkdir()
    assert li.to_read(scope, other) == [_self(scope), _program(scope)]


def test_edit_by_any_route_rearms_only_that_file(scope):
    li.to_read(scope, SID)
    _read(scope, _self(scope))
    _read(scope, _program(scope))
    # No Edit hook runs here: a write from another agent or tool.
    (Path(scope.agent_dir) / "self.md").write_text("# self\nI changed.\n", encoding="utf-8")
    assert li.to_read(scope, SID) == [_self(scope)]
    full, _ = engine.read_tracker_split(scope, session_id=SID)
    assert _self(scope) not in full, "a changed file must leave the tracker until it is Read again"
    # Ignoring the print is not a read: it is printed again.
    assert li.to_read(scope, SID) == [_self(scope)]
    _read(scope, _self(scope))
    assert li.to_read(scope, SID) == []


def test_whole_read_without_a_stamp_is_read_once_more(scope):
    """A Read made elsewhere (no stamp yet) cannot prove which bytes are in context."""
    _read(scope, _self(scope))
    _read(scope, _program(scope))
    assert li.to_read(scope, SID) == [_self(scope), _program(scope)]
    _read(scope, _self(scope))
    _read(scope, _program(scope))
    assert li.to_read(scope, SID) == []


def test_a_ranged_read_never_counts_as_whole(scope):
    li.to_read(scope, SID)
    _read(scope, _self(scope), partial=True)
    _read(scope, _program(scope))
    assert li.to_read(scope, SID) == [_self(scope)]


def test_missing_or_empty_program_is_skipped(scope):
    (Path(scope.world_dir) / "program.md").write_text("", encoding="utf-8")
    assert li.to_read(scope, SID) == [_self(scope)]
    (Path(scope.world_dir) / "program.md").unlink()
    assert li.to_read(scope, SID) == [_self(scope)]


def test_tracker_error_prints_every_identity_file(scope, monkeypatch):
    li.to_read(scope, SID)
    _read(scope, _self(scope))
    _read(scope, _program(scope))

    def boom(*a, **k):
        raise OSError("tracker unreadable")
    monkeypatch.setattr(engine, "read_tracker_split", boom)
    paths, note = li.load(scope, SID)
    assert paths == [_self(scope), _program(scope)]
    assert "printing every identity file" in note


def test_no_agent_dir_fails_open(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    (world / "program.md").write_text("# program\n", encoding="utf-8")
    s = engine.Scope(project_root=tmp_path / "proj", world_dir=world)
    paths, note = li.load(s, SID)
    assert paths == [engine.normalize_path(world / "program.md")] and note


def test_scope_tiers_recorder_only(scope):
    """Recorded, never dedup-blocked, never in the pre-edit advisory."""
    for path in (_self(scope), _program(scope)):
        assert engine.is_in_scope_record(scope, path)
        assert not engine.is_in_scope_advisory(scope, path)
        assert not engine.is_in_scope(scope, path)
        _read(scope, path)
        assert engine.run_gate(scope, path, session_id=SID)[0] == 0
        assert engine.run_check_file(scope, [path], session_id=SID) == (0, "", "")
    other = Path(scope.agent_dir).parent / "b" / "self.md"
    assert not engine.is_in_scope_record(scope, engine.normalize_path(other))


def test_a_helpers_read_after_a_compaction_does_not_stand_in_for_the_callers(scope):
    """The hooks record a helper's Read under the caller's session id. Before the clear
    took the stamps too, a helper that read self.md between a compaction and the next
    Phase -0.5d left the caller without it until the next compaction."""
    li.to_read(scope, SID)
    _read(scope, _self(scope))
    _read(scope, _program(scope))
    assert li.to_read(scope, SID) == []
    assert engine.run_clear(scope, session_id=SID)[0] == 0
    _read(scope, _self(scope))                                  # the helper's
    assert li.to_read(scope, SID) == [_self(scope), _program(scope)]
    _read(scope, _self(scope))
    _read(scope, _program(scope))
    assert li.to_read(scope, SID) == []


def test_the_agent_wide_stamp_file_is_registered_machine_local(tmp_path):
    """A session with no per-session dir keeps its stamps in <agent>/session/, where an
    unregistered .json would sync by default (owncloud_sync._session_file_machine_local)."""
    import yaml
    s = engine.Scope(project_root=tmp_path, agent_dir=tmp_path / "agents" / "a")
    name = engine.identity_stamps_path(engine.tracker_path(s, None)).name
    manifest = yaml.safe_load((PROJECT_ROOT / "core" / "config" / "session-manifest.yaml").read_text(encoding="utf-8"))
    rows = [row for row in manifest["files"] if row.get("file") == name]
    assert len(rows) == 1 and rows[0]["sync_tier"] == "machine_local", name


def test_daemon_scope_carries_the_same_identity_files(scope):
    d = engine.Scope.from_paths(project_root=scope.project_root, world=scope.world_dir,
                                agent=scope.agent_dir, agent_name="a")
    assert d.identity_files == scope.identity_files and d == scope


# ── End to end: the real record hook and wrapper ──────────────────────────────

THROWAWAY = "_load_identity_test_throwaway_agent_"


@contextmanager
def _throwaway(tmp_path):
    agent_dir = PROJECT_ROOT / "agents" / THROWAWAY
    world = tmp_path / "world"
    try:
        (agent_dir / "session").mkdir(parents=True, exist_ok=True)
        (agent_dir / "sessions" / SID).mkdir(parents=True, exist_ok=True)
        (agent_dir / "self.md").write_text("# self\n", encoding="utf-8")
        world.mkdir(exist_ok=True)
        (world / "program.md").write_text("# program\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "HOOK_PATHS_FROM_FILES"}
        env.update(MIND_AGENT=THROWAWAY, MIND_SID=SID, MIND_WORLD=str(world),
                   STORAGE_BACKEND="local", HOOKS_DAEMON_ENABLED="0")
        yield agent_dir, world, env
    finally:
        if agent_dir.name == THROWAWAY and agent_dir.is_dir():
            shutil.rmtree(agent_dir, ignore_errors=True)


def _loader(env):
    r = subprocess.run([BASH, "core/scripts/load-identity.sh"], capture_output=True, text=True,
                       env=env, timeout=60, cwd=str(PROJECT_ROOT))
    assert r.returncode == 0, r.stderr
    return [line for line in r.stdout.splitlines() if line]


def _hook_read(env, path):
    payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": path}, "session_id": SID})
    r = subprocess.run([BASH, "core/scripts/context-reads-record.sh"], input=payload,
                       capture_output=True, text=True, env=env, timeout=60, cwd=str(PROJECT_ROOT))
    assert r.returncode == 0, r.stderr


def test_end_to_end_wrapper_and_record_hook(tmp_path):
    with _throwaway(tmp_path) as (agent_dir, world, env):
        first = _loader(env)
        assert first == [engine.normalize_path(agent_dir / "self.md"),
                         engine.normalize_path(world / "program.md")]
        for path in first:
            _hook_read(env, path)
        assert _loader(env) == []
        (agent_dir / "self.md").write_text("# self v2\n", encoding="utf-8")
        assert _loader(env) == [first[0]]


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPT_DIR / "load-identity.sh"
    lines = sh.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    body = [line for line in lines[1:] if not line.startswith("#")]
    assert body == [
        "set -euo pipefail",
        'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
        'cd "$PROJECT_ROOT"',
        'source "$CORE_ROOT/scripts/_platform.sh"',
        'exec python3 "$CORE_ROOT/scripts/load-identity.py" "$@"',
    ]
    assert stat.S_IMODE(sh.stat().st_mode) & 0o111
    assert not stat.S_IMODE((SCRIPT_DIR / "load-identity.py").stat().st_mode) & 0o111


def test_orchestrator_phase_minus_0_5d_calls_the_loader():
    text = (PROJECT_ROOT / ".claude" / "skills" / "aspirations" / "SKILL.md").read_text(encoding="utf-8")
    section = text.split("# Phase -0.5d: Identity Context Restoration", 1)[1].split("```", 1)[0]
    assert "load-identity.sh" in section and "Read each path returned" in section
    assert "Read agents/<agent>/self.md" not in section and "world-cat.sh" not in section
