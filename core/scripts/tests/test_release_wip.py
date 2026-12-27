"""release_wip.py: a released unit's uncommitted edits go into its goal, then leave the tree ().

Before this, a release or hand-back left the unit's edits in the Body's tree: the next holder on
another box started from nothing, and a later close of the same session could ship them under
another goal. Hermetic: a throwaway git repo; the goal read and the progress_note append are
replaced by fakes, so no daemon and no store write.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release_wip as RW  # noqa: E402

SID = "aaaaaaaa-1111-2222-3333-444444444444"
OTHER = "bbbbbbbb-1111-2222-3333-444444444444"
GOAL = "g-900-01"
CLAIMED = "2026-11-26T01:00:00"
WRAPPER = Path(__file__).resolve().parents[1] / "aspirations-release.sh"


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True,
                          capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    for name in ("a.py", "b.py", "c.py"):
        (root / name).write_text(f"{name} line 1\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    return root


class Fakes:
    """The goal read, the note append, the copy dir and the edit log, all under tmp_path."""

    def __init__(self, tmp_path, monkeypatch, holder=SID, append_ok=True):
        self.notes, self.append_ok = [], append_ok
        self.log, self.wip = tmp_path / "edits.jsonl", tmp_path / "wip"
        monkeypatch.setattr(RW, "fresh_goal", lambda goal, source: {
            "status": "in-progress", "claimed_by_sid": holder, "claimed_at": CLAIMED})
        monkeypatch.setattr(RW, "append_note", self._append)
        monkeypatch.setattr(RW, "wip_dir", lambda agent, sid: self.wip)
        monkeypatch.setattr(RW, "edit_log", lambda agent: self.log)

    def _append(self, goal, source, marker, note_file):
        self.notes.append(Path(note_file).read_text(encoding="utf-8"))
        return self.append_ok

    def record(self, root, path, sid=SID, ts="2026-11-26T02:00:00", goal_id=GOAL):
        last = int(_git(root, "log", "-1", "--format=%ct").strip())
        row = {"file": path, "mtime": last + 5, "edit_ts": ts, "goal_id": goal_id, "sid": sid}
        with open(self.log, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")


def _edit(root, name):
    with open(root / name, "a", encoding="utf-8") as f:
        f.write("edited\n")


def _base(name):
    return f"{name} line 1\n"


def test_unit_edits_go_into_the_note_then_are_restored_and_the_copy_brings_them_back(repo, tmp_path, monkeypatch):
    fakes = Fakes(tmp_path, monkeypatch)
    _edit(repo, "a.py")
    fakes.record(repo, "a.py")
    edited = (repo / "a.py").read_text()

    msg = RW.save(GOAL, "world", "alpha", SID, repo)
    assert msg.startswith("saved 1 file(s)"), msg
    assert len(fakes.notes) == 1
    note = fakes.notes[0]
    assert RW.BEGIN.format(goal=GOAL, sid8=SID[:8]) in note and RW.END in note and "+edited" in note
    assert (repo / "a.py").read_text() == edited, "save must not touch the tree"

    msg = RW.restore(GOAL, "alpha", SID, repo)
    assert msg.startswith("restored 1 file(s)"), msg
    assert (repo / "a.py").read_text() == _base("a.py")

    copy = next(fakes.wip.glob(f"{GOAL}-*.patch"))
    _git(repo, "apply", str(copy))
    assert (repo / "a.py").read_text() == edited


@pytest.mark.parametrize("kwargs, why", [
    ({"sid": OTHER}, "edited by another session"),
    ({"ts": "2026-11-25T20:00:00"}, "edited before this claim"),
    ({"goal_id": "g-900-02"}, "recorded under g-900-02"),
])
def test_files_that_are_not_this_units_stay_in_place_and_are_named(repo, tmp_path, monkeypatch, kwargs, why):
    fakes = Fakes(tmp_path, monkeypatch)
    _edit(repo, "a.py")
    fakes.record(repo, "a.py")
    _edit(repo, "b.py")
    fakes.record(repo, "b.py", **kwargs)

    assert RW.save(GOAL, "world", "alpha", SID, repo).startswith("saved 1 file(s)")
    assert f"b.py ({why})" in fakes.notes[0]
    assert RW.restore(GOAL, "alpha", SID, repo).startswith("restored 1 file(s)")
    assert (repo / "a.py").read_text() == _base("a.py")
    assert "edited" in (repo / "b.py").read_text()


def test_a_file_another_session_also_touched_is_not_this_units(repo, tmp_path, monkeypatch):
    fakes = Fakes(tmp_path, monkeypatch)
    _edit(repo, "a.py")
    fakes.record(repo, "a.py")
    fakes.record(repo, "a.py", sid=OTHER)
    assert RW.save(GOAL, "world", "alpha", SID, repo).startswith("nothing to save")
    assert fakes.notes == []
    assert "edited" in (repo / "a.py").read_text()


def test_a_file_with_no_edit_record_stays(repo, tmp_path, monkeypatch):
    fakes = Fakes(tmp_path, monkeypatch)
    _edit(repo, "a.py")
    assert RW.save(GOAL, "world", "alpha", SID, repo).startswith("nothing to save")
    assert RW.restore(GOAL, "alpha", SID, repo) == ""
    assert "edited" in (repo / "a.py").read_text()


def test_a_session_that_does_not_hold_the_goal_saves_and_restores_nothing(repo, tmp_path, monkeypatch):
    fakes = Fakes(tmp_path, monkeypatch, holder=OTHER)
    _edit(repo, "a.py")
    fakes.record(repo, "a.py")
    assert RW.save(GOAL, "world", "alpha", SID, repo).startswith("skip")
    assert fakes.notes == [] and RW.restore(GOAL, "alpha", SID, repo) == ""
    assert "edited" in (repo / "a.py").read_text()


def test_an_unconfirmed_note_means_no_restore(repo, tmp_path, monkeypatch):
    fakes = Fakes(tmp_path, monkeypatch, append_ok=False)
    _edit(repo, "a.py")
    fakes.record(repo, "a.py")
    assert RW.save(GOAL, "world", "alpha", SID, repo).startswith("not saved to the goal")
    assert RW.restore(GOAL, "alpha", SID, repo) == ""
    assert "edited" in (repo / "a.py").read_text()


def test_a_file_changed_after_the_save_is_not_restored(repo, tmp_path, monkeypatch):
    fakes = Fakes(tmp_path, monkeypatch)
    _edit(repo, "a.py")
    fakes.record(repo, "a.py")
    assert RW.save(GOAL, "world", "alpha", SID, repo).startswith("saved")
    _edit(repo, "a.py")
    msg = RW.restore(GOAL, "alpha", SID, repo)
    assert msg.startswith("not restored"), msg
    assert (repo / "a.py").read_text().count("edited") == 2


def test_a_patch_too_large_for_the_note_stays_local_and_is_not_restored(repo, tmp_path, monkeypatch):
    fakes = Fakes(tmp_path, monkeypatch)
    monkeypatch.setattr(RW, "NOTE_CAP", 10)
    _edit(repo, "a.py")
    fakes.record(repo, "a.py")
    assert RW.save(GOAL, "world", "alpha", SID, repo).startswith("patch too large")
    assert RW.END not in fakes.notes[0] and "NOT restored" in fakes.notes[0]
    assert RW.restore(GOAL, "alpha", SID, repo) == ""
    assert "edited" in (repo / "a.py").read_text()


def test_main_does_nothing_without_the_trial_marker(tmp_path, monkeypatch, capsys):
    import _paths
    monkeypatch.setattr(_paths, "agent_state_dir", lambda agent: tmp_path / "state")
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setattr(RW, "save", lambda *a: pytest.fail("save ran without the trial marker"))
    assert RW.main(["save", GOAL]) == 0
    assert capsys.readouterr().err == ""


def test_main_fails_open_and_keeps_stdout_empty(tmp_path, monkeypatch, capsys):
    import _paths
    state = tmp_path / "state"
    state.mkdir()
    (state / RW.TRIAL_MARKER).write_text("")
    monkeypatch.setattr(_paths, "agent_state_dir", lambda agent: state)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", SID)

    def boom(*a):
        raise RuntimeError("store unreachable")
    monkeypatch.setattr(RW, "save", boom)
    assert RW.main(["save", GOAL, "--source", "world"]) == 0
    out = capsys.readouterr()
    assert out.out == "" and "save failed (RuntimeError" in out.err


def test_the_release_wrapper_saves_before_the_post_and_restores_only_after_a_real_release():
    text = WRAPPER.read_text(encoding="utf-8")
    assert "release_wip.py" in text
    assert text.index("\n_wip save\n") < text.index('RESPONSE="$(rt_call POST /v1/aspirations/release')
    assert text.count("_release_kept_claim || _wip restore") == 2, \
        "both successful release paths (direct and after an autospawn) must restore, and only when not kept"
