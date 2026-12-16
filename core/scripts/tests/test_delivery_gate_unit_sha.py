"""The delivery gate's two new inputs: the sha a worker close registers, and the no-fetch ask ().

WHAT THIS PINS. `_delivery_gate.unit_deliverable_sha` decides what a worker's close registers as the
goal's `commit_sha`. It must answer with the checkout's HEAD ONLY when THIS unit left a commit of its
own that has not reached origin/main, and with nothing otherwise. Before it, the close registered HEAD
on every worker close. HEAD is whatever the last merge left, so a unit that committed nothing named its
box's merge head as the goal's deliverable, and the delivery gate (now live on the daemon's close path)
would read that as stranded work and hold the goal's dependents behind commits that were never theirs
(g-115-14750).

Every case here runs real `git` against a throwaway repository: the question is what git says about
refs and messages, and a stand-in for git would only restate the assumption.

WHICH SABOTAGE REDDENS WHICH CASE (guard-2435). Measured 2026-12-12 on a scratch copy of the tree with
core/scripts/mutation-partition-proof.sh (restore byte-verified after every mutant). Cases are named by
a substring of their test name; `daemon` is test_delivery_gate_in_daemon_close.py, `stamps` is test_close_stamps_one_write.py.

  sabotage in _delivery_gate.py                           red cases
  own-commit test dropped from unit_deliverable_sha       committed_nothing, merge_head_of_another,
                                                          merge_commit_that_only_names, already_reached,
                                                          another_goal_id (6), command_line_prints, 1 in stamps
  `--no-merges` swapped for a count limit                 merge_commit_that_only_names
  goal id spliced into the pattern, no boundary           another_goal_id (5 of 6)
  pattern anchored to the line start only                 registers_head, head_is_registered, usual_places (4 of 5),
                                                          command_line_prints
  `rev-parse HEAD` -> `rev-parse HEAD~1`                  registers_head, head_is_registered, usual_places (5),
                                                          command_line_prints, 1 in stamps
  goal-id shape check dropped                             unreadable_goal_id (empty, `.*`, `g-1|.*`)
  goal-id type check dropped                              unreadable_goal_id (None, 7)
  option guard on target_ref dropped                      reads_as_an_option (the file `--output=` makes)
  sha regex {7,64} -> {4,64}                              refused[abcdef], 1 in daemon
  sha regex {7,64} -> {8,64}                              accepted[abcdef0]
  sha regex {7,64} -> {7,63}                              accepted[the 64-character sha]
  sha `fullmatch` -> `match`                              refused[65 characters], refused[abcdef0 abcdef0], 1 in daemon
  sha not stripped                                        accepted[the padded sha]
  sha coerced with str()                                  refused[12345678], 1 in daemon
  sha `.lower()` dropped                                  accepted[ABCDEF0123], 1 in daemon
  no-fetch option never passed to the prober              no_fetch_ask_tells_the_prober,
                                                          held_blocker_ids_carries_the_option, 1 in daemon
  fetch option always passed                              default_ask_passes_no_extra_argument,
                                                          fetching_ask_is_unchanged
  held_blocker_ids drops the option                       held_blocker_ids_carries_the_option, 1 in daemon

No single-line sabotage separates the rest from the answer git gives anyway (an error and an empty
stdout both read "register none"): directory_that_is_not_a_repository, no_origin_main_ref,
command_line_never_fails_the_close_on_a_bad_repo, and the parameters of the two refusal tests that every
sabotage above leaves refused. They pin the fail direction, not a line.

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_delivery_gate_unit_sha.py -q
"""
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import _delivery_gate as dg  # noqa: E402

GATE = SCRIPTS / "_delivery_gate.py"
GOAL = "g-378-18223"


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root,
                          check=True, capture_output=True, text=True, timeout=60).stdout.strip()


def _repo(tmp_path, name="r"):
    root = tmp_path / name
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "commit", "-q", "--allow-empty", "-m", "init")
    _git(root, "branch", "-m", "trunk")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return root


def _commit(root, message):
    _git(root, "commit", "-q", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "HEAD")


# --- the rule: HEAD only when this unit left an unlanded commit of its own ---------------

def test_a_unit_that_left_its_own_unlanded_commit_registers_head(tmp_path):
    root = _repo(tmp_path)
    head = _commit(root, f"fix({GOAL}): the unit's change")
    assert dg.unit_deliverable_sha(GOAL, root) == head


def test_head_is_registered_even_when_other_work_was_committed_on_top(tmp_path):
    """The registered sha is the tip the carrier ref carries, so it is HEAD and not the own commit."""
    root = _repo(tmp_path)
    _commit(root, f"fix({GOAL}): the unit's change")
    head = _commit(root, "chore(g-111-1): another unit stacked on top")
    assert dg.unit_deliverable_sha(GOAL, root) == head


def test_a_unit_that_committed_nothing_registers_none(tmp_path):
    root = _repo(tmp_path)
    assert dg.unit_deliverable_sha(GOAL, root) is None


def test_the_merge_head_of_another_units_work_is_not_this_goals_deliverable(tmp_path):
    """ exactly: HEAD is a LOCAL merge of origin/main, and the one unlanded non-merge
    commit under it names another goal."""
    root = _repo(tmp_path)
    _commit(root, "chore(g-111-1): another unit's work")
    _git(root, "checkout", "-q", "-b", "side", "refs/remotes/origin/main")
    _commit(root, "upstream change")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(root, "checkout", "-q", "trunk")
    _git(root, "merge", "-q", "--no-ff", "-m", "Merge remote-tracking branch 'origin/main'",
         "refs/remotes/origin/main")
    assert dg.unit_deliverable_sha(GOAL, root) is None


def test_a_merge_commit_that_only_names_the_goal_does_not_count(tmp_path):
    """--no-merges: a merge message is not the unit's own work."""
    root = _repo(tmp_path)
    _git(root, "checkout", "-q", "-b", "side")
    _commit(root, "unrelated side work")
    _git(root, "checkout", "-q", "trunk")
    _commit(root, "unrelated trunk work")
    _git(root, "merge", "-q", "--no-ff", "-m", f"Merge worker ref for {GOAL}", "side")
    assert dg.unit_deliverable_sha(GOAL, root) is None


def test_an_own_commit_that_already_reached_origin_main_registers_none(tmp_path):
    root = _repo(tmp_path)
    _commit(root, f"fix({GOAL}): the unit's change")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert dg.unit_deliverable_sha(GOAL, root) is None


# --- goal id boundaries ------------------------------------------------------------------

@pytest.mark.parametrize("message", [
    f"fix({GOAL}): subject",
    f"subject\n\nbody that mentions {GOAL}.",
    f"{GOAL} subject",
    f"subject, see {GOAL}",
    f"revert: undo {GOAL}/part-1",
])
def test_the_goal_id_is_found_in_its_usual_places(tmp_path, message):
    root = _repo(tmp_path)
    head = _commit(root, message)
    assert dg.unit_deliverable_sha(GOAL, root) == head


@pytest.mark.parametrize("named,asked", [
    ("g-378-182230", GOAL),      # a longer id that starts with it
    ("g-378-1822", GOAL),        # a shorter id it starts with
    ("g-378-18223-b", GOAL),     # a suffixed id
    ("xg-378-18223", GOAL),      # glued to a word
    (GOAL, "g-378-1822"),        # and the other way round
    (GOAL, "g-378-1"),
])
def test_another_goal_id_is_not_this_goal(tmp_path, named, asked):
    root = _repo(tmp_path)
    _commit(root, f"fix({named}): somebody else's change")
    assert dg.unit_deliverable_sha(asked, root) is None


# --- fail direction: every doubt answers None (an unregistered sha releases) --------------

def test_no_origin_main_ref_registers_none(tmp_path):
    root = _repo(tmp_path)
    _commit(root, f"fix({GOAL}): the unit's change")
    _git(root, "update-ref", "-d", "refs/remotes/origin/main")
    assert dg.unit_deliverable_sha(GOAL, root) is None


def test_a_directory_that_is_not_a_repository_registers_none(tmp_path):
    assert dg.unit_deliverable_sha(GOAL, tmp_path) is None
    assert dg.unit_deliverable_sha(GOAL, tmp_path / "does-not-exist") is None


@pytest.mark.parametrize("bad", ["", "g-1;rm", "g-1|.*", "-g-1", "g--1", ".*", None, 7])
def test_an_unreadable_goal_id_registers_none_and_cannot_reach_the_pattern(tmp_path, bad):
    root = _repo(tmp_path)
    _commit(root, "fix(g-1): something")
    assert dg.unit_deliverable_sha(bad, root) is None


def test_a_target_ref_that_reads_as_an_option_registers_none(tmp_path):
    root = _repo(tmp_path)
    _commit(root, f"fix({GOAL}): the unit's change")
    assert dg.unit_deliverable_sha(GOAL, root, target_ref="--all") is None
    # `--output=<file>` is an option `git log` accepts and acts on, and its empty stdout would
    # still read as "register none": only the file it writes shows whether git ever saw it.
    assert dg.unit_deliverable_sha(GOAL, root, target_ref=f"--output={tmp_path / 'planted'}") is None
    assert not list(tmp_path.glob("planted*"))


# --- the command line the close runs -----------------------------------------------------

def _cli(*args):
    return subprocess.run([sys.executable, str(GATE), *args], capture_output=True, text=True, timeout=60)


def test_the_command_line_prints_the_sha_and_nothing_otherwise(tmp_path):
    root = _repo(tmp_path)
    quiet = _cli("unit-sha", "--goal", GOAL, "--repo", str(root))
    assert quiet.returncode == 0 and quiet.stdout == "", (quiet.stdout, quiet.stderr)
    head = _commit(root, f"fix({GOAL}): the unit's change")
    loud = _cli("unit-sha", "--goal", GOAL, "--repo", str(root))
    assert loud.returncode == 0 and loud.stdout.strip() == head, (loud.stdout, loud.stderr)


def test_the_command_line_never_fails_the_close_on_a_bad_repo(tmp_path):
    out = _cli("unit-sha", "--goal", GOAL, "--repo", str(tmp_path / "missing"))
    assert out.returncode == 0 and out.stdout == ""


# --- the sha shape every writer shares ---------------------------------------------------

@pytest.mark.parametrize("raw,expect", [
    ("abcdef0", "abcdef0"),
    ("ABCDEF0123", "abcdef0123"),
    ("  " + "a" * 40 + "\n", "a" * 40),
    ("f" * 64, "f" * 64),
])
def test_a_hex_sha_of_7_to_64_characters_is_accepted_and_lowered(raw, expect):
    assert dg.normalize_commit_sha(raw) == (expect, None)


@pytest.mark.parametrize("raw", ["abcdef", "a" * 65, "xyz1234", "", "   ", None, 12345678, ["abcdef0"],
                                 "abcdef0 abcdef0", "--abbrev"])
def test_anything_else_is_refused_with_a_reason(raw):
    sha, err = dg.normalize_commit_sha(raw)
    assert sha is None and "hex git object name" in err


# --- the no-fetch ask: the daemon probes inside the goal store's write lock ----------------

class _Recorder:
    """A prober that records how it was asked, and answers a fixed verdict."""

    def __init__(self, verdict="STRANDED_WORKER_REF"):
        self.calls = []
        self.verdict = verdict

    def triage(self, repo, sha, target_ref="origin/main", **kw):
        self.calls.append((repo, sha, target_ref, kw))
        return {"verdict": self.verdict, "reason": "only on a worker ref"}


class _OldProber:
    """A prober written before the option existed: no **kw. The default ask must still work."""

    def __init__(self):
        self.calls = 0

    def triage(self, repo, sha, target_ref="origin/main"):
        self.calls += 1
        return {"verdict": "STRANDED_WORKER_REF", "reason": "x"}


BLOCKER = {"id": "g-1-0", "commit_sha": "a" * 40}


def test_the_default_ask_passes_no_extra_argument_so_an_older_prober_still_answers():
    old = _OldProber()
    state, _detail = dg.blocker_delivery_state(BLOCKER, prober=old)
    assert state == dg.PENDING and old.calls == 1


def test_a_no_fetch_ask_tells_the_prober_not_to_fetch():
    rec = _Recorder()
    state, _detail = dg.blocker_delivery_state(BLOCKER, repo="/r", prober=rec, do_fetch=False)
    assert state == dg.PENDING
    assert rec.calls == [("/r", "a" * 40, "origin/main", {"do_fetch": False})]


def test_the_fetching_ask_is_unchanged_by_the_option():
    rec = _Recorder()
    dg.blocker_delivery_state(BLOCKER, repo="/r", prober=rec)
    assert rec.calls == [("/r", "a" * 40, "origin/main", {})]


def test_held_blocker_ids_carries_the_option_to_every_probe():
    rec = _Recorder()
    lookup = {"g-1-0": BLOCKER, "g-1-1": {"id": "g-1-1", "commit_sha": "b" * 40}}
    held, why = dg.held_blocker_ids(lookup, ["g-1-0", "g-1-1"], repo="/r", prober=rec, do_fetch=False)
    assert held == ["g-1-0", "g-1-1"] and set(why) == {"g-1-0", "g-1-1"}
    assert [c[3] for c in rec.calls] == [{"do_fetch": False}, {"do_fetch": False}]
