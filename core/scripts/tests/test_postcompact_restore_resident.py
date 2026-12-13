"""A resident's compaction banner names the loop's entry scripts, not the loop skill ().

A resident is a Mind under the Zak-Code harness (ZAKCODE_SESSION set, CLAUDECODE unset). That harness
hands the SessionStart(compact) banner to the model at every compaction, its compaction replays no skill
text, and the banner's ACTION used to read "Re-enter /aspirations loop": the first skill load after a
compaction was the whole loop body in 17 of 17 cases measured in g-374-3030 (46,702 to 135,878 chars each). The ACTION
now names the scripts the loop runs next (the restore, then iteration-open.sh, whose NEXT ACTION says
which skill to load, if any).

WHAT IS PINNED, on BOTH emit paths (guard-4392: they are reached by different failures, so a fix on one
reads as a fix on both):
  - a resident gets the restore call and the entry call, in that order, and no "Re-enter /aspirations loop";
  - every other reader keeps the text it had: Claude Code, an unknown harness, both markers at once, a
    blank marker, a worker Body and a game-character Mind (the last two win over the resident marker);
  - the scripts the resident text names exist, so a rename cannot leave the banner pointing nowhere.

Hermetic in the shape of test_postcompact_restore_deadman_rearm.py: _paths.AGENT_DIR / WORLD_DIR are patched
before the module under test is imported, and the harness markers are set or removed in the fixture, so the
result does not depend on which harness runs the suite.
"""
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _paths  # noqa: E402

TARGET = CORE_SCRIPTS / "postcompact-restore.py"

RESTORE_CALL = "bash core/scripts/compact-restore-slots.sh"
ENTRY_CALL = "bash core/scripts/iteration-open.sh --apply"
IDENTITY_CALL = "bash core/scripts/world-cat.sh program.md"
RESIDENT_MARK = "not Skill('aspirations')"
CLI_FULL = ("IDENTITY: Phase -0.5d will re-read self.md and program.md",
            "ACTION: The stop hook will fire next. Re-enter /aspirations loop.",
            "Phase -0.5c will detect compact-checkpoint.yaml, run compact-restore-slots.sh to")
CLI_DEGRADED = ("ACTION: Re-enter /aspirations loop. Phase -0.5c will skip",)
DEADMAN = "MANDATORY FIRST CALL"
GOAL_SELECTOR = "MANDATORY: Phase 2 requires `goal-selector.sh`"
RULE = "==========================================="


def _load(monkeypatch, tmp_path, zakcode=None, claudecode=None, profile=None):
    """Import postcompact-restore.py bound to a tmp agent + world tree, under the named harness markers."""
    agent_dir = tmp_path / "agents" / "residentagent"
    world_dir = tmp_path / "world"
    (agent_dir / "session").mkdir(parents=True, exist_ok=True)
    world_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIND_AGENT", "residentagent")
    monkeypatch.delenv("MIND_SID", raising=False)
    for name, value in (("ZAKCODE_SESSION", zakcode), ("CLAUDECODE", claudecode), ("LOOP_PROFILE", profile)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(_paths, "AGENT_DIR", agent_dir)
    monkeypatch.setattr(_paths, "WORLD_DIR", world_dir)
    monkeypatch.setitem(sys.modules, "_paths", _paths)

    spec = importlib.util.spec_from_file_location("pcr_resident", TARGET)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    # Module-level constants built at import resolve under the real repo, not the patched AGENT_DIR.
    monkeypatch.setattr(mod, "CHECKPOINT_PATH", agent_dir / "session" / "compact-checkpoint.yaml")
    monkeypatch.setattr(mod, "ITERATION_CKPT_PATH", agent_dir / "session" / "iteration-checkpoint.json")
    return mod, agent_dir


def _anchor(agent_dir):
    (agent_dir / "session" / "iteration-checkpoint.json").write_text(json.dumps({
        "goal_id": "g-001-01", "aspiration_id": "asp-001", "source": "world",
        "phase": "selected", "selected_at": "2026-09-11T19:00:00"}), encoding="utf-8")


def _checkpoint(agent_dir):
    (agent_dir / "session" / "compact-checkpoint.yaml").write_text(
        "encoding_queue: []\n"
        "active_context: {}\n"
        "all_slots:\n"
        "  loop_state:\n"
        "    goals_completed: 12\n"
        "reasoning_snapshot:\n"
        "  key_decisions_this_session:\n"
        "    - held at tight zone\n",
        encoding="utf-8")


def _full(monkeypatch, tmp_path, capsys, **harness):
    mod, agent_dir = _load(monkeypatch, tmp_path, **harness)
    _anchor(agent_dir)
    _checkpoint(agent_dir)
    mod.main()
    cap = capsys.readouterr()
    assert "CONTEXT RESTORED (post-compaction)" in cap.out, "precondition: the full banner ran"
    return cap.out, cap.err, agent_dir


def _degraded(monkeypatch, tmp_path, capsys, **harness):
    mod, agent_dir = _load(monkeypatch, tmp_path, **harness)
    _anchor(agent_dir)
    assert not (agent_dir / "session" / "compact-checkpoint.yaml").exists()
    mod.main()
    cap = capsys.readouterr()
    assert "degraded" in cap.out, "precondition: the degraded banner ran"
    return cap.out, cap.err, agent_dir


def _assert_resident_full(out, agent_dir):
    assert RESIDENT_MARK in out, "no resident ACTION"
    assert out.index(RESTORE_CALL) < out.index(ENTRY_CALL), (
        "the restore runs first, as Phase -0.5c does: a restore after later WM writes is a stale-skip "
        "that drops the encoding queue (guard-4020)")
    assert (agent_dir.as_posix() + "/self.md") in out and IDENTITY_CALL in out, (
        "no skill body will run Phase -0.5d for a resident, so the banner names its two reads")
    assert out.index(DEADMAN) < out.index(RESTORE_CALL), "the deadman re-arm stays the first imperative"
    assert "IN-FLIGHT GOAL" in out, "a resident keeps the reducer's banner: the anchor section stays"
    assert out.index(RESTORE_CALL) < out.index(GOAL_SELECTOR), "the goal-selector line still closes the banner"
    assert out.rstrip().endswith(RULE)
    for cli in CLI_FULL:
        assert cli not in out, f"CLI text served to a resident: {cli!r}"


def _assert_resident_degraded(out, agent_dir):
    assert RESIDENT_MARK in out, "no resident ACTION"
    assert ENTRY_CALL in out
    assert RESTORE_CALL not in out, "no checkpoint exists, so there is nothing to restore"
    assert (agent_dir.as_posix() + "/self.md") in out and IDENTITY_CALL in out
    assert out.index(DEADMAN) < out.index(ENTRY_CALL)
    assert out.rstrip().endswith(RULE)
    for cli in CLI_DEGRADED:
        assert cli not in out, f"CLI text served to a resident: {cli!r}"


# --- the resident, on both emit paths --------------------------------------------------------

def test_full_banner_names_the_restore_then_the_entry_script(monkeypatch, tmp_path, capsys):
    out, err, agent_dir = _full(monkeypatch, tmp_path, capsys, zakcode="sid-1")
    _assert_resident_full(out, agent_dir)
    assert "resident restore" in err, "the branch that ran is named on stderr, where a graded run can read it"


def test_degraded_banner_names_the_entry_script(monkeypatch, tmp_path, capsys):
    out, err, agent_dir = _degraded(monkeypatch, tmp_path, capsys, zakcode="sid-1")
    _assert_resident_degraded(out, agent_dir)
    assert "resident restore" in err


def test_every_script_the_resident_text_names_exists(monkeypatch, tmp_path, capsys):
    """Without this a rename leaves the banner pointing at a script that is not there, and the model's
    first call after every compaction fails. The set is checked against its three known members first,
    so an empty match cannot pass."""
    full, _err, _dir = _full(monkeypatch, tmp_path / "full", capsys, zakcode="sid-1")
    degraded, _err, _dir = _degraded(monkeypatch, tmp_path / "degraded", capsys, zakcode="sid-1")
    named = set(re.findall(r"core/scripts/([A-Za-z0-9_.-]+\.sh)", full + degraded))
    assert {"compact-restore-slots.sh", "iteration-open.sh", "world-cat.sh"} <= named, named
    missing = sorted(n for n in named if not (CORE_SCRIPTS / n).is_file())
    assert not missing, f"the resident banner names scripts that do not exist: {missing}"


# --- everyone else keeps the text they had ---------------------------------------------------

OTHER_READERS = [
    pytest.param(None, None, id="unknown-harness"),
    pytest.param(None, "1", id="claude-code"),
    pytest.param("sid-1", "1", id="both-markers"),
    pytest.param("   ", None, id="blank-zakcode-marker"),
]


@pytest.mark.parametrize("zakcode,claudecode", OTHER_READERS)
def test_other_readers_keep_the_full_banner_text(monkeypatch, tmp_path, capsys, zakcode, claudecode):
    out, err, _dir = _full(monkeypatch, tmp_path, capsys, zakcode=zakcode, claudecode=claudecode)
    for cli in CLI_FULL:
        assert cli in out, f"the CLI banner lost {cli!r}"
    assert RESIDENT_MARK not in out and RESTORE_CALL not in out and ENTRY_CALL not in out
    assert "resident restore" not in err


@pytest.mark.parametrize("zakcode,claudecode", OTHER_READERS)
def test_other_readers_keep_the_degraded_banner_text(monkeypatch, tmp_path, capsys, zakcode, claudecode):
    out, err, _dir = _degraded(monkeypatch, tmp_path, capsys, zakcode=zakcode, claudecode=claudecode)
    for cli in CLI_DEGRADED:
        assert cli in out, f"the CLI banner lost {cli!r}"
    assert RESIDENT_MARK not in out and ENTRY_CALL not in out
    assert "resident restore" not in err


def test_a_worker_body_keeps_its_own_banner_under_the_resident_marker(monkeypatch, tmp_path, capsys):
    mod, agent_dir = _load(monkeypatch, tmp_path, zakcode="sid-1")
    monkeypatch.setattr(mod, "BODY_DIR", tmp_path / "sessions" / "body-sid")
    monkeypatch.setattr(mod, "_worker_banner", lambda ckpt: ["WORKER-BANNER-SENTINEL"])
    _anchor(agent_dir)
    _checkpoint(agent_dir)
    mod.main()
    cap = capsys.readouterr()
    assert cap.out.strip() == "WORKER-BANNER-SENTINEL", cap.out
    assert "resident restore" not in cap.err


def test_a_game_character_keeps_its_own_banner_under_the_resident_marker(monkeypatch, tmp_path, capsys):
    mod, agent_dir = _load(monkeypatch, tmp_path, zakcode="sid-1", profile="game-character")
    _anchor(agent_dir)
    _checkpoint(agent_dir)
    mod.main()
    cap = capsys.readouterr()
    assert "game-character loop" in cap.out and "character-next.sh" in cap.out, cap.out
    assert RESIDENT_MARK not in cap.out and "resident restore" not in cap.err


# --- the negative control: these pins must be able to FAIL -----------------------------------

def test_the_pins_would_catch_the_cli_banner_served_to_a_resident(monkeypatch, tmp_path, capsys):
    """A presence assertion that cannot fail is not a pin: run the resident predicates against the CLI
    banner of the same fixture and require both to reject it."""
    full, _err, agent_dir = _full(monkeypatch, tmp_path / "full", capsys, claudecode="1")
    degraded, _err, _dir = _degraded(monkeypatch, tmp_path / "degraded", capsys, claudecode="1")
    with pytest.raises(AssertionError):
        _assert_resident_full(full, agent_dir)
    with pytest.raises(AssertionError):
        _assert_resident_degraded(degraded, agent_dir)
