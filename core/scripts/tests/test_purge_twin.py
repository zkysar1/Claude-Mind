"""_purge_twin.py and the two lookups that use it.

After a history purge a sha cited BEFORE it is an old id. A lookup that asks "is this commit on
a remote branch?" must neither call shipped work stranded nor lose track of it. The cases that
run git build the same throwaway origin as test_history_purge_check.py (A - BAD - C - D, the
purge made on the origin with git-history-purge.py) and a clone of it. Each case that expects
the right answer has a control on the same fixture showing the lookup WITHOUT the guard giving
the wrong one, so none of them can pass on a fixture that never reproduced the fault.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_git_history_purge import Box  # noqa: E402
from test_history_purge_check import _check, _purge_origin, fx  # noqa: E402,F401

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))
import _purge_twin as pt  # noqa: E402


def _load(name, fname):
    spec = importlib.util.spec_from_file_location(name, CORE_SCRIPTS / fname)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


reach = _load("pt_commit_reachability", "commit-reachability.py")
sweep = _load("pt_completed_not_committed_sweep", "completed-not-committed-sweep.py")

OLD1, NEW1 = "abcdef0" + "1" * 33, "b" * 40
OLD2, NEW2 = "abcdef0" + "2" * 33, "c" * 40


# --- twin_of: the id a cited one became ------------------------------------------------

def test_a_whole_id_and_a_quoted_prefix_both_find_the_twin():
    twins = {OLD1: NEW1}
    assert pt.twin_of(twins, OLD1) == NEW1
    assert pt.twin_of(twins, OLD1[:7]) == NEW1, "a note quotes seven characters"
    assert pt.twin_of(twins, OLD1.upper()) == NEW1


def test_a_prefix_that_fits_two_old_ids_names_neither():
    twins = {OLD1: NEW1, OLD2: NEW2}
    assert pt.twin_of(twins, OLD1[:7]) is None
    assert pt.twin_of(twins, OLD1[:8]) == NEW1 and pt.twin_of(twins, OLD2[:8]) == NEW2


def test_a_second_purge_is_followed_and_a_loop_ends():
    assert pt.twin_of({OLD1: NEW1, NEW1: NEW2}, OLD1) == NEW2
    assert pt.twin_of({"a" * 40: "b" * 40, "b" * 40: "c" * 40, "c" * 40: "a" * 40}, "a" * 40) is None, "a loop is no answer"


@pytest.mark.parametrize("cited", ["", "abc", "abcdef", "zzzzzzzz", None, 7, NEW1, "f" * 40])
def test_what_is_not_an_old_id_has_no_twin(cited):
    assert pt.twin_of({OLD1: NEW1}, cited) is None


def test_an_id_that_maps_to_itself_was_not_rewritten_and_an_empty_map_finds_nothing():
    assert pt.twin_of({OLD1: OLD1}, OLD1) is None
    assert pt.twin_of({}, OLD1) is None


# --- twin_map: this clone's own record --------------------------------------------------

def test_the_map_reads_every_file_skips_junk_and_is_the_same_from_a_linked_worktree(tmp_path):
    b = Box(tmp_path)
    repo = b.init(tmp_path / "r")
    b.commit(repo, "A", {"f.txt": "x\n"})
    b.git(repo, "worktree", "add", "-q", "-b", "wt", str(tmp_path / "wt"))
    d = repo / ".git" / "history-purged"
    d.mkdir()
    (d / "one.map").write_text("%s %s\nnot a pair\n%s\n%s %s\n" % (OLD1, NEW1, OLD2, "short", NEW2))
    (d / "two.map").write_text("%s %s extra columns are ignored\r\n" % (OLD2, NEW2))
    (d / "stray.txt").write_text("%s %s\n" % ("d" * 40, "e" * 40))
    assert pt.twin_map(repo) == {OLD1: NEW1, OLD2: NEW2}
    assert pt.twin_map(tmp_path / "wt") == {OLD1: NEW1, OLD2: NEW2}
    assert pt.twin_map(tmp_path / "nowhere") == {}


def test_a_repository_that_never_migrated_has_no_map_and_nothing_pending(fx):
    clone = fx.clone(fx.origin, "clone")
    assert pt.twin_map(clone) == {}
    assert pt.purge_pending(clone, "origin/main") == [], "a purge listed ahead of time moves nothing"


# --- purge_pending: only the dry-run lines, and it fails open ---------------------------

def test_pending_is_what_the_dry_run_names_and_nothing_else(tmp_path):
    stub = tmp_path / "check.sh"
    stub.write_text('#!/usr/bin/env bash\necho "history-purge: WARN: a line"\n'
                    'echo "history-purge: dry-run: this clone descends from abc"\necho noise\n')
    assert pt.purge_pending(tmp_path, script=str(stub)) == ["history-purge: dry-run: this clone descends from abc"]


def test_a_check_that_fails_or_is_missing_says_nothing_is_pending(tmp_path):
    bad = tmp_path / "bad.sh"
    bad.write_text("#!/usr/bin/env bash\necho 'history-purge: dry-run: x'\nexit 2\n")
    assert pt.purge_pending(tmp_path, script=str(bad)) == []
    assert pt.purge_pending(tmp_path, script=str(tmp_path / "missing.sh")) == []


# --- commit-reachability.py: the lookup for one cited sha --------------------------------

def _fetched_after_the_purge(fx):
    clone = fx.clone(fx.origin, "clone")
    _purge_origin(fx)
    fx.git(clone, "fetch", "-q", "origin")
    return clone


def _triage(clone, sha):
    return reach.triage(str(clone), sha, "origin/main", do_fetch=False, check_merged_pr=False)


def test_before_the_clone_follows_the_purge_an_old_id_has_no_answer(fx, monkeypatch):
    clone = _fetched_after_the_purge(fx)
    pending = pt.purge_pending(clone, "origin/main")
    assert len(pending) == 1 and fx.bad[:12] in pending[0]
    with monkeypatch.context() as m:
        m.setattr(reach, "_purge_twin", None)
        control = _triage(clone, fx.c)
    assert control["verdict"] == reach.STRANDED_LOCAL_ONLY, (
        "the fault this guards: work that shipped reads as never pushed: " + control["reason"])
    got = _triage(clone, fx.c)
    assert got["verdict"] == reach.INCONCLUSIVE and got["landed"] is None
    assert got["purge_pending"] == pending
    assert _triage(clone, fx.a)["verdict"] == reach.LANDED, "an id the purge did not move is still answered"


def test_after_the_clone_follows_the_purge_an_old_id_is_landed_under_its_twin(fx, monkeypatch):
    clone = _fetched_after_the_purge(fx)
    rc, out, err = _check(fx, clone)
    assert rc == 0 and "history-purge: migrated" in out, out + err
    twins = pt.twin_map(clone)
    assert {fx.bad, fx.c, fx.d} <= set(twins) and fx.a not in twins
    with monkeypatch.context() as m:
        m.setattr(reach, "_purge_twin", None)
        control = _triage(clone, fx.c)
    assert control["verdict"] == reach.ABSENT, "the fault this guards: a dangling old id: " + control["reason"]
    got = _triage(clone, fx.c)
    assert got["verdict"] == reach.LANDED_REWRITTEN_SHA and got["landed"] is True
    assert got["sha"] == fx.c and got["resolved_sha"] == twins[fx.c]
    quoted = _triage(clone, fx.c[:9])
    assert quoted["verdict"] == reach.LANDED_REWRITTEN_SHA and quoted["resolved_sha"] == twins[fx.c]
    plain = _triage(clone, fx.a)
    assert plain["verdict"] == reach.LANDED and "resolved_sha" not in plain


def test_work_that_never_shipped_is_still_stranded_when_no_purge_is_involved(fx):
    clone = fx.clone(fx.origin, "clone")
    mine = fx.commit(clone, "E, not pushed", {"mine.txt": "mine\n"})
    got = _triage(clone, mine)
    assert got["verdict"] == reach.STRANDED_LOCAL_ONLY and "purge_pending" not in got


# --- completed-not-committed-sweep.py -----------------------------------------------------

def test_the_sweep_asks_about_the_twin_and_not_the_old_id(fx, monkeypatch):
    clone = _fetched_after_the_purge(fx)
    rc, out, err = _check(fx, clone)
    assert rc == 0 and "migrated" in out, out + err
    twins = pt.twin_map(clone)
    goal = {"id": "g-000-1", "outcome_note": "committed %s and pushed" % fx.c[:10]}
    monkeypatch.setattr(sweep, "_PURGE_TWINS", {})
    assert sweep.extract_commit_shas(goal) == [fx.c[:10]], "nothing loaded: the extraction is pure"
    assert sweep.build_sha_status([goal], [str(clone)]) == {fx.c[:10]: False}, (
        "the fault this guards: the old id exists locally and on no remote branch")
    monkeypatch.setattr(sweep, "_PURGE_TWINS", twins)
    assert sweep.extract_commit_shas(goal) == [twins[fx.c]]
    assert sweep.build_sha_status([goal], [str(clone)]) == {twins[fx.c]: True}


def test_an_old_id_and_its_twin_cited_together_are_one_sha(monkeypatch):
    monkeypatch.setattr(sweep, "_PURGE_TWINS", {OLD1: NEW1})
    goal = {"id": "g-000-2", "outcome_note": "committed %s, then pushed %s" % (OLD1[:10], NEW1[:10])}
    assert sweep.extract_commit_shas(goal) == [NEW1, NEW1[:10]], "the twin whole and the quoted prefix are two tokens"
    goal = {"id": "g-000-3", "outcome_note": "committed %s then merged %s" % (OLD1[:10], OLD1)}
    assert sweep.extract_commit_shas(goal) == [NEW1], "two spellings of one old id are one twin"


def test_main_says_so_and_reads_nothing_while_a_purge_is_pending(monkeypatch, capsys):
    line = "history-purge: dry-run: this clone descends from abcdef012345, which origin/main no longer holds."
    monkeypatch.setattr(sweep._purge_twin, "purge_pending", lambda *a, **k: [line])

    def _boom(source):
        raise AssertionError("the sweep read goals while a purge was pending")

    monkeypatch.setattr(sweep, "_read_goals", _boom)
    monkeypatch.setattr(sys, "argv", ["sweep", "--output", "json"])
    assert sweep.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["skipped"].startswith("history purge pending") and report["purge_pending"] == [line]
    assert (report["scanned"], report["flagged_count"], report["flagged"], report["applied"]) == (0, 0, [], False)
    monkeypatch.setattr(sys, "argv", ["sweep", "--output", "human"])
    assert sweep.main() == 0
    said = capsys.readouterr().out
    assert said.count("\n") == 1 and "SKIPPED" in said and line in said


def test_main_loads_this_clones_twins_before_it_reads_goals(monkeypatch):
    seen = {}

    class _Stop(Exception):
        pass

    def _read(source):
        seen["twins"] = dict(sweep._PURGE_TWINS)
        raise _Stop()

    monkeypatch.setattr(sweep, "_PURGE_TWINS", {})
    monkeypatch.setattr(sweep._purge_twin, "purge_pending", lambda *a, **k: [])
    monkeypatch.setattr(sweep._purge_twin, "twin_map", lambda repo: {OLD1: NEW1})
    monkeypatch.setattr(sweep, "_read_goals", _read)
    monkeypatch.setattr(sys, "argv", ["sweep"])
    with pytest.raises(_Stop):
        sweep.main()
    assert seen["twins"] == {OLD1: NEW1}
