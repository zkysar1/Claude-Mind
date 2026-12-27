"""release_wip.py: the unfinished edits of a goal leave the tree with the goal (, ).

Before this, a release left a unit's edits in the Body's tree: the next holder on another box started from
nothing, and the Body met them again at the close of a later goal. The rules are tested in process on a
throwaway repo, with park_change.py for real and the store as a folder. The last tests run the real release
script against a fixture daemon, in a throwaway checkout of core/.
"""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _cross_agent_attribution_filter as FILTER  # noqa: E402
import park_change  # noqa: E402
import release_wip as RW  # noqa: E402
import tree_lock  # noqa: E402

SID = "aaaaaaaa-1111-2222-3333-444444444444"
OTHER = "bbbbbbbb-1111-2222-3333-444444444444"
GOAL = "g-900-01"
CLAIMED = "2026-11-26T01:00:00"


def _git(root, *args, check=True):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                          check=check, capture_output=True, text=True).stdout


class Checkout:
    """A repo with committed files, two agents' edit logs, a store folder, and a session that holds GOAL."""

    def __init__(self, tmp_path, monkeypatch):
        import _paths
        self.root, self.world, self.notes = tmp_path / "repo", tmp_path / "world", []
        self.log, self.others_log = tmp_path / "edits.jsonl", tmp_path / "others-edits.jsonl"
        self.held = [{"id": GOAL, "source": "world", "claimed_at": CLAIMED, "claimed_by_sid": SID}]
        self.root.mkdir()
        _git(self.root, "init", "-q", "-b", "main")
        (self.root / "agents").mkdir()
        for name in ("a.py", "b.py", "t[a].txt", "ta.txt", "agents/state.jsonl"):
            (self.root / name).write_text(f"{name} line 1\n")
        _git(self.root, "add", ".")
        _git(self.root, "commit", "-qm", "base")
        monkeypatch.setattr(park_change, "ROOT", self.root)
        monkeypatch.setattr(_paths, "WORLD_DIR", self.world)
        monkeypatch.setattr(RW, "edit_logs", lambda: [self.log, self.others_log])
        monkeypatch.setattr(RW, "held_goals", lambda sid: self.held)
        monkeypatch.setattr(RW, "append_note", lambda goal, source, marker, text: self.notes.append(text) or True)

    def edit(self, name, record=True, log=None, **row):
        """An edit of the file, and its record."""
        with open(self.root / name, "a", encoding="utf-8") as f:
            f.write("edited\n")
        if record:
            stamp = int(_git(self.root, "log", "-1", "--format=%ct").strip()) + 5
            row = {"file": name, "mtime": stamp, "edit_ts": "2026-11-26T02:00:00", "goal_id": GOAL, "sid": SID, **row}
            with open(log or self.log, "a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")

    def edited(self, name):
        return "edited" in (self.root / name).read_text()

    def mark(self, goal=GOAL):
        FILTER._REFLOGS.clear()  # kept for one process, and one release is one process
        return json.loads(RW.mark(goal, "world", SID) or "{}")

    def let_go(self):
        """What the release script does around the POST. Returns the files that were marked as the goal's."""
        marked = self.mark()
        if marked:
            RW.park(GOAL, "world", SID, marked)
        return list(marked.get("files", ()))

    def patches(self):
        return sorted((self.world / "audit-reports" / GOAL).glob("parked-*.patch"))

    def told(self):
        log = self.root / "core" / "logs" / "release-wip.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def box(tmp_path, monkeypatch):
    return Checkout(tmp_path, monkeypatch)


def test_the_edits_are_parked_and_the_goal_says_where(box):
    box.edit("a.py")
    full = (box.root / "a.py").read_text()
    marked = box.mark()
    assert list(marked["files"]) == ["a.py"] and marked["left"] == {}
    assert (box.root / "a.py").read_text() == full, "nothing moves before the release is made"

    RW.park(GOAL, "world", SID, marked)
    assert not box.edited("a.py")
    (patch,), (note,) = box.patches(), box.notes
    assert f"parked 1 file(s) in world/audit-reports/{GOAL}/{patch.name} and" in note and SID[:8] in note and "a.py" in note
    assert "git apply --3way" in note
    _git(box.root, "apply", "--3way", str(patch))
    assert (box.root / "a.py").read_text() == full
    assert [(r["op"], r.get("mine"), r.get("parked"), r.get("noted")) for r in box.told()] == [
        ("mark", ["a.py"], None, None), ("park", None, True, True)]


@pytest.mark.parametrize("row, why", [
    ({"sid": OTHER}, "edited by another session"),
    ({"candidates": [OTHER]}, "edited by another session"),
    ({"goal_id": "", "edit_ts": "2026-11-25T20:00:00"}, "edited before this claim"),
    ({"goal_id": "g-900-02"}, "recorded under g-900-02"),
    ({"record": False}, "no edit record"),
])
def test_a_file_that_is_not_known_to_be_the_goals_stays_and_is_named(box, row, why):
    box.edit("a.py")
    box.edit("b.py", **row)
    assert box.let_go() == ["a.py"]
    assert not box.edited("a.py") and box.edited("b.py")
    assert f"b.py ({why})" in box.notes[0]


@pytest.mark.parametrize("row", [{"edit_ts": "2026-11-25T20:00:00"}, {"goal_id": ""}, {"file": "{root}/a.py"}],
                         ids=["booked under this goal, before it was claimed again", "without a goal, since the claim", "a full path"])
def test_these_records_are_the_goals(box, row):
    box.edit("a.py", **{k: v.replace("{root}", str(box.root)) for k, v in row.items()})
    assert box.let_go() == ["a.py"] and not box.edited("a.py")


def test_another_agents_edit_is_seen_in_its_own_log(box):
    box.edit("a.py")
    box.edit("a.py", sid=OTHER, goal_id="g-900-02", log=box.others_log)
    assert box.let_go() == [] and box.edited("a.py")
    assert box.told()[-1]["left"] == {"a.py": "edited by another session"}


def test_what_a_merge_brought_before_the_claim_does_not_hold_a_file_back(box):
    """A worker merges main and then claims. The Bash recorder books what the merge wrote, with no goal."""
    others = box.root.with_name("others")  # their commit reaches this checkout with the merge, not before
    _git(box.root, "clone", "-q", str(box.root), str(others))
    (others / "a.py").write_text("a.py line 1, theirs\n")
    _git(others, "commit", "-qam", "theirs")
    _git(box.root, "fetch", "-q", str(others), "main")
    _git(box.root, "merge", "-q", "--no-ff", "-m", "own merge", "FETCH_HEAD")
    merged = int(_git(box.root, "reflog", "-1", "--date=unix", "--format=%gd").split("{")[1].split("}")[0])
    box.edit("a.py", goal_id="", edit_ts="2026-11-26T00:59:00", mtime=merged + 1)
    box.edit("a.py", mtime=merged + 500)
    assert box.let_go() == ["a.py"] and not box.edited("a.py")


def test_a_box_without_an_edit_log_takes_nothing_out(box, capsys):
    box.edit("a.py", record=False)
    assert box.let_go() == [] and box.edited("a.py")
    assert capsys.readouterr().err == ""


def test_a_broken_line_in_the_edit_log_does_not_hide_the_others(box):
    box.log.write_text('{"file": "a.py", \n{"mtime": 1, "note": "a.py"}\n["a.py"]\n')
    box.edit("a.py")
    assert box.let_go() == ["a.py"]


def test_a_clean_tree_costs_no_read_of_the_store(box, monkeypatch):
    monkeypatch.setattr(RW, "held_goals", lambda sid: pytest.fail("the store was read"))
    assert box.let_go() == [] and box.told() == []


def test_one_foreign_record_is_enough_to_leave_a_file_alone(box):
    box.edit("a.py")
    box.edit("a.py", sid=OTHER)
    assert box.let_go() == [] and box.edited("a.py") and box.notes == []


def test_a_record_older_than_the_files_last_commit_says_nothing(box):
    box.edit("a.py", sid=OTHER, mtime=5)
    box.edit("a.py")
    assert box.let_go() == ["a.py"]


def test_an_edit_without_a_goal_counts_only_while_the_session_holds_no_second_goal(box):
    box.edit("a.py", goal_id="")
    box.held.append({"id": "g-900-02", "claimed_at": CLAIMED, "claimed_by_sid": SID})
    assert box.let_go() == [] and box.edited("a.py")
    assert "held others too" in box.told()[-1]["left"]["a.py"]


def test_a_release_that_was_refused_and_is_asked_again_finds_the_same_edits(box):
    box.edit("a.py", goal_id="")
    assert list(box.mark()["files"]) == ["a.py"]
    assert box.let_go() == ["a.py"]


def test_an_edit_without_a_goal_may_be_that_of_a_goal_let_go_a_moment_ago(box):
    """A typed /stop lets every goal of the session go, one after the other."""
    box.edit("a.py", goal_id="")
    box.held.append({"id": "g-900-02", "claimed_at": CLAIMED, "claimed_by_sid": SID})
    assert box.mark("g-900-02") == {}
    del box.held[1]
    assert box.let_go() == [] and box.edited("a.py")

    box.held[0]["claimed_at"] = "2098-01-01T00:00:00"
    box.edit("a.py", goal_id="", edit_ts="2099-01-01T00:00:00")
    box.log.write_text(box.log.read_text().splitlines()[-1] + "\n")
    assert box.let_go() == ["a.py"], "a goal let go before this claim has nothing to do with it"


@pytest.mark.parametrize("held", [[], [{"id": "g-900-02", "claimed_at": CLAIMED}], [{"id": GOAL, "source": "world"}],
                                  [{"id": GOAL, "source": "agent", "claimed_at": CLAIMED}]],
                         ids=["nothing", "another goal", "no claim time", "the same id in another queue"])
def test_a_session_that_does_not_hold_the_goal_takes_nothing_out(box, held):
    box.edit("a.py")
    box.held[:] = held
    assert box.let_go() == [] and box.edited("a.py")
    assert "does not show it as this session's" in box.told()[0]["stopped"]


def test_new_files_and_agent_state_stay_and_only_the_goals_new_files_are_named(box):
    (box.root / ".git" / "info" / "exclude").write_text("ignored.log\n")
    for name in ("new.py", "newer.py", "ignored.log", "agents/new.jsonl"):
        box.edit(name)
    box.edit("by-bash.py", goal_id="")
    box.edit("before.py", goal_id="", edit_ts="2026-11-25T20:00:00")
    box.edit("anothers.py", sid=OTHER)
    (box.root / "sub").mkdir()
    box.edit("sub/a.py", goal_id="g-900-02")
    _git(box.root, "add", "new.py")
    box.edit("agents/state.jsonl")
    box.edit("a.py")
    assert box.let_go() == ["a.py"]
    assert not box.edited("a.py") and box.edited("agents/state.jsonl") and all(map(box.edited, ("new.py", "newer.py", "ignored.log")))
    assert box.told()[0]["left"] == {n: "a new file, not in the patch" for n in ("new.py", "newer.py", "by-bash.py")}
    assert "new.py (a new file, not in the patch)" in box.notes[0]


@pytest.mark.parametrize("add", [(), ("add",), ("add", "-N")], ids=["not added", "added", "announced with add -N"])
def test_a_new_file_of_the_goal_is_named_however_git_knows_it(box, add):
    box.edit("a.py")
    box.edit("new.py")
    if add:
        _git(box.root, *add, "new.py")
    assert box.let_go() == ["a.py"]
    assert (box.root / "new.py").exists() and "Still in the tree there: new.py (a new file" in box.notes[0]


def test_the_note_names_the_goals_new_file_however_much_stays(box):
    many = [f"m{n}.py" for n in range(14)]
    for name in many:
        (box.root / name).write_text("line 1\n")
    _git(box.root, "add", *many)
    _git(box.root, "commit", "-qm", "many")
    for name in many:
        box.edit(name, sid=OTHER)
    box.edit("new.py")
    box.edit("a.py")
    assert box.let_go() == ["a.py"]
    assert len(box.told()[0]["left"]) == 15 and box.notes[0].count("Still in the tree there: ") == 12
    assert "new.py (a new file, not in the patch)" in box.notes[0]


def test_a_record_of_a_file_outside_the_checkout_is_no_new_file(box, tmp_path):
    (tmp_path / "elsewhere.py").write_text("x\n")
    box.log.write_text(json.dumps({"file": str(tmp_path / "elsewhere.py"), "goal_id": GOAL, "sid": SID, "mtime": 1}) + "\n")
    box.edit("a.py")
    assert box.let_go() == ["a.py"] and box.told()[0]["left"] == {}


def test_both_halves_of_a_rename_stay(box):
    box.edit("a.py")
    _git(box.root, "mv", "a.py", "a2.py")
    box.edit("b.py")
    assert box.let_go() == ["b.py"]
    assert box.edited("a2.py") and not (box.root / "a.py").exists()
    assert "a.py (deleted here, it may be half of a rename)" in box.notes[0]


def test_a_folder_that_took_a_files_name_stays(box):
    (box.root / "a.py").unlink()
    (box.root / "a.py").mkdir()
    box.edit("a.py/inside.py")
    box.edit("b.py")
    assert box.let_go() == ["b.py"] and box.edited("a.py/inside.py")
    assert set(box.told()[0]["left"]) == {"a.py", "a.py/inside.py"}


def test_a_name_that_looks_like_a_pattern_means_one_file(box):
    box.edit("t[a].txt")
    box.edit("ta.txt", sid=OTHER)
    assert box.let_go() == ["t[a].txt"]
    assert not box.edited("t[a].txt") and box.edited("ta.txt")


@pytest.mark.parametrize("ttl, parked", [(600, []), (-1, ["a.py"])], ids=["a run going on", "a lock that ran out"])
@pytest.mark.parametrize("holder", [OTHER, SID], ids=["another session", "this session"])
def test_no_file_changes_under_a_test_run(box, capsys, holder, ttl, parked):
    box.edit("a.py")
    assert tree_lock.acquire(box.root, holder, "alpha", "full suite", ttl=ttl)[0] == 0
    assert box.let_go() == parked and box.edited("a.py") == (not parked)
    assert ("a test run holds the tree lock" in capsys.readouterr().err) == (not parked)


@pytest.mark.parametrize("holder", [OTHER, SID], ids=["another session", "this session"])
def test_a_test_run_that_begins_while_the_goal_is_let_go_keeps_its_files(box, capsys, holder):
    box.edit("a.py")
    marked = box.mark()
    assert tree_lock.acquire(box.root, holder, "alpha", "full suite")[0] == 0
    RW.park(GOAL, "world", SID, marked)
    assert box.edited("a.py") and box.patches() == [] and box.notes == []
    assert box.told()[-1]["left"] == {"a.py": "a test run holds the tree lock"} and not box.told()[-1]["parked"]
    assert "a test run holds the tree lock" in capsys.readouterr().err


def test_a_file_that_changes_while_the_goal_is_let_go_stays_and_is_named(box):
    box.edit("a.py")
    box.edit("b.py")
    marked = box.mark()
    box.edit("a.py", record=False)
    RW.park(GOAL, "world", SID, marked)
    assert box.edited("a.py") and not box.edited("b.py")
    assert "a.py (changed while the goal was let go)" in box.notes[0]


@pytest.mark.parametrize("then", ["committed", "changed again"])
def test_no_note_when_nothing_was_parked(box, then):
    box.edit("a.py")
    marked = box.mark()
    if then == "committed":
        _git(box.root, "commit", "-qam", "finished after all")
    else:
        box.edit("a.py", record=False)
    RW.park(GOAL, "world", SID, marked)
    assert box.notes == [] and box.patches() == [] and box.edited("a.py")
    assert box.told()[-1]["parked"] is False
    assert ("every file stays: changed while" in box.told()[-1]["said"]) == (then == "changed again")


def test_the_note_names_the_patch_whatever_else_is_printed(box, monkeypatch):
    real = park_change.main

    def noisy(argv):
        print("WARN: something else")
        print("WARN: something else", file=sys.stderr)
        return real(argv)
    monkeypatch.setattr(park_change, "main", noisy)
    box.edit("a.py")
    assert box.let_go() == ["a.py"]
    assert box.patches()[0].name in box.notes[0] and "WARN" not in box.notes[0]


def test_a_patch_that_only_this_box_has_is_named_too(box, monkeypatch):
    import storage_backend
    monkeypatch.setattr(storage_backend, "get_backend", lambda *a, **k: (_ for _ in ()).throw(OSError("no store")))
    box.edit("a.py")
    assert box.let_go() == ["a.py"] and not box.edited("a.py")
    kept = list((box.root / ".git").glob("parked-*.patch"))
    assert str(kept[0]) in box.notes[0] and "only on this box" in box.notes[0]


def test_a_half_done_merge_keeps_everything_the_other_side_brought(box, capsys):
    """The Bash recorder books what a merge brings under the merging session, with no goal and after the claim."""
    _git(box.root, "checkout", "-qb", "the-others")
    for name in ("a.py", "b.py"):
        (box.root / name).write_text("edited by the others\n")
    _git(box.root, "commit", "-qam", "theirs")
    _git(box.root, "checkout", "-q", "main")
    (box.root / "a.py").write_text("ours\n")
    _git(box.root, "commit", "-qam", "ours")
    _git(box.root, "merge", "the-others", check=False)
    assert (box.root / ".git" / "MERGE_HEAD").exists() and box.edited("b.py")
    box.edit("a.py", goal_id="")
    box.edit("b.py", goal_id="")
    before = [(box.root / n).read_text() for n in ("a.py", "b.py")]

    assert box.let_go() == []
    assert "a merge is not finished" in capsys.readouterr().err
    RW.park(GOAL, "world", SID, {"files": {"b.py": RW.fingerprint("b.py")}, "left": {}})  # a merge that began after the mark
    assert [(box.root / n).read_text() for n in ("a.py", "b.py")] == before
    assert box.notes == [] and box.patches() == []
    assert [r.get("stopped") or r.get("parked") for r in box.told()] == ["a merge is not finished in this checkout", False]


def test_an_unsettled_conflict_of_a_stash_keeps_everything(box, capsys):
    """git writes no MERGE_HEAD for it."""
    box.edit("a.py")
    _git(box.root, "stash")
    (box.root / "a.py").write_text("ours\n")
    _git(box.root, "commit", "-qam", "ours")
    _git(box.root, "stash", "pop", check=False)
    assert "<<<<<<<" in (box.root / "a.py").read_text() and not (box.root / ".git" / "MERGE_HEAD").exists()
    assert box.let_go() == []
    assert "a conflict is not settled" in capsys.readouterr().err
    assert "<<<<<<<" in (box.root / "a.py").read_text() and box.patches() == []


def test_the_goal_gets_its_note_when_nobody_listens_any_more(box, monkeypatch):
    """The caller's time limit ended the release script while the edits were being parked."""
    class Gone(io.StringIO):
        def write(self, text):
            raise BrokenPipeError(32, "Broken pipe")
    box.edit("a.py")
    marked = box.mark()
    monkeypatch.setattr(sys, "stderr", Gone())
    RW.park(GOAL, "world", SID, marked)
    assert len(box.notes) == 1 and not box.edited("a.py")
    assert box.told()[-1]["parked"] and box.told()[-1]["noted"]


def test_where_the_note_cannot_be_written_the_session_is_told(box, monkeypatch, capsys):
    monkeypatch.setattr(RW, "append_note", lambda *a: False)
    box.edit("a.py")
    assert box.let_go() == ["a.py"]
    said = capsys.readouterr()
    assert said.out == "" and "progress_note could not be written" in said.err and box.patches()[0].name in said.err


@pytest.mark.parametrize("stop", [RuntimeError("store unreachable"), SystemExit("park-change: git diff failed")])
def test_an_error_never_stops_the_release(box, monkeypatch, capsys, stop):
    def boom(*a):
        raise stop
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setattr(RW, "mark", boom)
    assert RW.main(["mark", GOAL, "--source", "world"]) == 0
    said = capsys.readouterr()
    assert said.out == "" and str(stop) in said.err
    assert str(stop) in box.told()[-1]["failed"]


def test_a_file_that_moves_while_it_is_saved_stays_and_the_error_is_counted(box, monkeypatch, capsys):
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", SID)
    box.edit("a.py")
    marked, real = RW.mark(GOAL, "world", SID), park_change.git

    def moving(*args, **more):
        if args[0] == "apply":
            with open(box.root / "a.py", "a") as f:
                f.write("more\n")
        return real(*args, **more)
    monkeypatch.setattr(park_change, "git", moving)
    monkeypatch.setattr(sys, "stdin", io.StringIO(marked))
    assert RW.main(["park", GOAL]) == 0
    assert box.edited("a.py") and box.notes == [] and capsys.readouterr().out == ""
    assert [r["op"] for r in box.told()] == ["mark", "park"] and "nothing was put back" in box.told()[-1]["failed"]


def test_a_folder_without_git_is_left_in_peace(box, monkeypatch, capsys):
    shutil.rmtree(box.root / ".git")
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setenv("MIND_SID", SID)
    assert RW.main(["mark", GOAL]) == 0
    assert capsys.readouterr() == ("", "")


# ---- the real release script, in a throwaway checkout of core/ ---------------------------------------------

@pytest.fixture(scope="module")
def checkout(tmp_path_factory):
    root = tmp_path_factory.mktemp("wip") / "repo"
    skip = shutil.ignore_patterns("tests", "__pycache__", "logs", ".pycache", ".pytest_cache")
    shutil.copytree(Path(__file__).resolve().parents[2], root / "core", ignore=skip)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "base")
    return root


@pytest.mark.parametrize("role, change, parked", [("worker", "# half done\n", True), ("", "# half done\n", False), ("worker", "", False)],
                         ids=["worker", "main session", "worker with a clean tree"])
def test_a_real_release_parks_a_workers_edits_and_leaves_a_main_sessions(checkout, tmp_path, role, change, parked):
    import test_release_board_post as release
    from _daemon_fixture import DaemonFixture
    name = "core/scripts/wip_commit_gate.py"
    committed = (checkout / name).read_text(encoding="utf-8")
    world = release._make_world(tmp_path, release.SID)
    log = checkout / "agents" / release.AGENT / "session" / "uncommitted-edits.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with DaemonFixture(world, agent=release.AGENT) as df:
        (checkout / name).write_text(committed + change, encoding="utf-8")
        log.write_text(json.dumps({"file": name, "mtime": int((checkout / name).stat().st_mtime) + 5, "goal_id": "",
                                   "edit_ts": "2099-01-01T00:00:00", "sid": release.SID}) + "\n")
        rc, out, err = release._run(checkout / "core" / "scripts" / "aspirations-release.sh", release.GOAL_ID,
                                    env=release._env(df, role=role))
        assert rc == 0, err
        assert json.loads(out)["id"] == release.GOAL_ID, "callers parse stdout: only the goal belongs there"
        assert release._claim_holder(world) is None
    goal = json.loads((world / "aspirations.jsonl").read_text(encoding="utf-8"))["goals"][0]
    patches = list((world / "audit-reports" / release.GOAL_ID).glob("parked-*.patch"))
    now = (checkout / name).read_text(encoding="utf-8")
    (checkout / name).write_text(committed, encoding="utf-8")
    if parked:
        assert now == committed, err
        assert "+# half done" in patches[0].read_text(encoding="utf-8")
        assert f"world/audit-reports/{release.GOAL_ID}/{patches[0].name}" in goal["progress_note"]
    else:
        assert now == committed + change
        assert not patches and not goal.get("progress_note") and "release-wip" not in err


def test_the_parking_is_the_last_step_of_a_release(checkout, tmp_path):
    """A caller's time limit can end the release script in a slow parking: by then all its bookkeeping is done."""
    import test_release_board_post as release
    from _daemon_fixture import DaemonFixture
    tool, seen = checkout / "core" / "scripts" / "release_wip.py", tmp_path / "seen"
    real = tool.read_text(encoding="utf-8")
    checkpoint = checkout / "agents" / release.AGENT / "session" / "iteration-checkpoint.json"
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    checkpoint.write_text(json.dumps({"goal_id": release.GOAL_ID}))
    world = release._make_world(tmp_path, release.SID)
    tool.write_text(f"""import pathlib, sys
if sys.argv[1] == "mark":
    print("{{}}", end="")
else:
    board = pathlib.Path({str(world)!r}, "board").glob("coordination*.jsonl")
    posted = any("Releasing {release.GOAL_ID}" in f.read_text(encoding="utf-8") for f in board)
    pathlib.Path({str(seen)!r}).write_text(f"posted={{posted}} checkpoint={{pathlib.Path({str(checkpoint)!r}).exists()}}")
""", encoding="utf-8")
    try:
        with DaemonFixture(world, agent=release.AGENT) as df:
            rc, _, err = release._run(checkout / "core" / "scripts" / "aspirations-release.sh", release.GOAL_ID,
                                      env=release._env(df, role="worker"))
    finally:
        tool.write_text(real, encoding="utf-8")
    assert rc == 0, err
    assert seen.read_text() == "posted=True checkpoint=False"


def test_a_release_that_had_to_start_the_daemon_first_takes_the_same_steps():
    wrapper = Path(RW.__file__).with_name("aspirations-release.sh").read_text(encoding="utf-8")
    arms = [part.split("exit 0")[0].split() for part in wrapper.split("print(json.dumps(goal, indent=2, ensure_ascii=False))\n\"\n")[1:]]
    assert len(arms) == 2 and arms[0] == arms[1] and arms[0].index("_wip") > arms[0].index("_clear_iteration_checkpoint")


def test_the_workers_release_tool_waits_for_a_parking(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("worker_release", Path(RW.__file__).with_name("worker-release.py"))
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    waits = {}
    monkeypatch.setattr(tool.subprocess, "run", lambda argv, **kw: waits.update({Path(argv[-1]).name: kw["timeout"]}))
    for script in ("aspirations-release.sh", "goal-precondition-set.sh"):
        tool._run(script, [])
    assert waits["aspirations-release.sh"] >= 2 * RW.STORE_WAIT + waits["goal-precondition-set.sh"]
