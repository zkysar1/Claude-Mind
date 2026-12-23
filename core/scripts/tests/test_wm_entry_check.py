"""Tests for wm-entry-check.py (the loop's Phase -1 working-memory test).

Every read goes through an injected fake, so no daemon and no working memory
is touched."""

import importlib.util
import json
import os
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
_spec = importlib.util.spec_from_file_location("wm_entry_check", SCRIPTS / "wm-entry-check.py")
wec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wec)

TEMPLATE = {
    "encoding_queue": [], "session_id": None, "session_start": None,
    "goals_completed_this_session": [], "aspiration_touched_last": "",
    "last_goal_category": "",
    "slots": {"active_context": None, "sensory_buffer": [], "knowledge_debt": [],
              "loop_state": None, "known_blockers": []},
    "slot_meta": {"loop_state": {"updated_at": None, "accessed_at": None, "update_count": 0}},
}


class Fake:
    def __init__(self, rc=0, out="", err="", raises=None):
        self.rc, self.out, self.err, self.raises = rc, out, err, raises
        self.calls = []

    def __call__(self, cmd):
        self.calls.append([str(c) for c in cmd])
        if self.raises:
            raise self.raises
        return self.rc, self.out, self.err


def test_missing_memory_needs_init():
    out = wec.check(run=Fake(out="{}"))
    assert out == {"needs_init": True, "slots": 0, "slots_set": 0, "session_start": False}


def test_dump_without_slots_mapping_needs_init():
    assert wec.check(run=Fake(out=json.dumps({"session_start": None})))["needs_init"] is True
    assert wec.check(run=Fake(out=json.dumps({"slots": []})))["needs_init"] is True


def test_initialized_but_empty_memory_does_not_need_init():
    out = wec.check(run=Fake(out=json.dumps(TEMPLATE)))
    assert out["needs_init"] is False
    assert out["slots"] == 5 and out["slots_set"] == 0
    assert out["session_start"] is False
    assert "error" not in out


def test_populated_memory_counts_set_slots_and_session_start():
    data = json.loads(json.dumps(TEMPLATE))
    data["session_start"] = "2026-12-18T10:00:00"
    data["slots"]["loop_state"] = {"goals_completed": 3}
    data["slots"]["sensory_buffer"] = [{"x": 1}]
    out = wec.check(run=Fake(out=json.dumps(data)))
    assert out == {"needs_init": False, "slots": 5, "slots_set": 2, "session_start": True}


def test_failed_read_never_asks_for_init():
    out = wec.check(run=Fake(rc=1, err="daemon not reachable"))
    assert out["needs_init"] is False
    assert "daemon not reachable" in out["error"]


def test_unparseable_or_non_object_output_never_asks_for_init():
    bad = wec.check(run=Fake(out="slots: oops"))
    assert bad["needs_init"] is False and "did not parse" in bad["error"]
    nul = wec.check(run=Fake(out="null"))
    assert nul["needs_init"] is False and "not an object" in nul["error"]


def test_read_that_cannot_run_is_reported():
    out = wec.check(run=Fake(raises=OSError("no bash")))
    assert out["needs_init"] is False and "no bash" in out["error"]


def test_reads_the_whole_memory_through_wm_read_once():
    f = Fake(out="{}")
    wec.check(run=f)
    assert len(f.calls) == 1
    cmd = f.calls[0]
    assert cmd[-2:] == ["core/scripts/wm-read.sh", "--json"]


def test_main_always_prints_json_and_exits_zero(monkeypatch, capsys):
    def boom(run=None):
        raise RuntimeError("kaboom")
    monkeypatch.setattr(wec, "check", boom)
    assert wec.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["needs_init"] is False and "kaboom" in out["error"]


def test_wrapper_shape():
    sh = (SCRIPTS / "wm-entry-check.sh")
    assert os.access(sh, os.X_OK)
    assert 'exec python3 "$CORE_ROOT/scripts/wm-entry-check.py"' in sh.read_text()


def test_phase_minus_one_calls_the_check_not_the_full_dump():
    s = (REPO / ".claude/skills/aspirations/SKILL.md").read_text(encoding="utf-8")
    start = s.index("# Phase -1: Initialize Working Memory")
    block = s[start:s.index("# Phase -0.5:", start)]
    assert "Bash: wm-entry-check.sh" in block
    assert "IF needs_init" in block
    assert "Bash: wm-read.sh --json" not in block
    assert "Read core/config/memory-pipeline.yaml" not in block
    assert "Bash: wm-init.sh" in block
