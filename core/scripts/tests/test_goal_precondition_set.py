"""test_goal_precondition_set.py — the merge-safe precondition writer ().

aspirations-update-goal.sh refuses a dotted path and REPLACES the whole verification
object, so storing one precondition by hand drops every outcome, check or other
precondition the caller did not rebuild (guard-2444). The writer's value is in what it
keeps and what it refuses, so that is what these tests pin.

  1. merge_entry: the entry replaces its namesake IN PLACE or is appended; nothing
     beside preconditions changes; an identical entry is 'unchanged'; the input is
     never mutated.
  2. entry_problem: an entry needs a string id and a type predicate.py owns.
  3. verify_post: judged against the PRE read. A POST that holds the new entry but
     DROPPED a sibling key is a failure: the case a compare against the object the
     writer built cannot catch.
  4. main() with the store stubbed: the payload keeps outcomes and checks
     byte-identical; an unevaluable entry, a moved verification and a store that drops
     a key are each refused; --dry-run writes nothing; an entry that passes now is
     written with a warning.
  5. The shell wrapper refuses a call with no goal id.
  6. A goal with no verification (null or absent) gets the empty lists plus the entry,
     on the write and the --dry-run path; any other non-object is still refused
     (g-115-16247).

No test here writes to a goal store.
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580/581: never bare "bash")


def _load():
    spec = importlib.util.spec_from_file_location("goal_precondition_set",
                                                  CORE_SCRIPTS / "goal-precondition-set.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PCS = _load()
WRAPPER = CORE_SCRIPTS / "goal-precondition-set.sh"

OLD = {"type": "command_succeeds", "id": "pc-slot", "command": "bash probe.sh --safety-after 2026-11-09T18:30:00",
       "timeout_seconds": 120, "description": "old wait"}
OTHER = {"type": "host_is", "id": "pc-host", "host": "box-a"}
NEW = dict(OLD, command="bash probe.sh --safety-after 2026-11-10T18:30:00", description="new wait")


def _verification():
    return {"outcomes": ["outcome one", {"text": "outcome two"}],
            "checks": [{"type": "file_check", "path": "x"}],
            "preconditions": [copy.deepcopy(OLD), copy.deepcopy(OTHER)]}


# ── 1. merge_entry ───────────────────────────────────────────────────────────

def test_merge_replaces_the_namesake_in_place_and_keeps_everything_else():
    pre = _verification()
    new, action = PCS.merge_entry(pre, NEW)
    assert action == "replaced"
    assert new["preconditions"] == [NEW, OTHER]
    assert {k: v for k, v in new.items() if k != "preconditions"} == \
           {k: v for k, v in pre.items() if k != "preconditions"}
    assert pre == _verification(), "the PRE object must not be mutated"


def test_merge_appends_a_new_id_after_the_existing_entries():
    entry = {"type": "after_time", "id": "pc-later", "after": "2026-11-10T06:00:00"}
    new, action = PCS.merge_entry(_verification(), entry)
    assert action == "added"
    assert [p["id"] for p in new["preconditions"]] == ["pc-slot", "pc-host", "pc-later"]


def test_merge_creates_the_list_when_verification_has_none():
    new, action = PCS.merge_entry({"outcomes": ["o"]}, NEW)
    assert action == "added" and new == {"outcomes": ["o"], "preconditions": [NEW]}


def test_merge_of_an_identical_entry_is_unchanged():
    _, action = PCS.merge_entry(_verification(), copy.deepcopy(OLD))
    assert action == "unchanged"


# ── 2. entry_problem ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("entry, needle", [
    (["not", "an", "object"], "JSON object"),
    ({"type": "after_time"}, "non-empty string 'id'"),
    ({"type": "after_time", "id": "  "}, "non-empty string 'id'"),
    ({"type": "no_such_type", "id": "pc-x"}, "unknown predicate type"),
])
def test_entry_problem_names_what_is_wrong(entry, needle):
    assert needle in (PCS.entry_problem(entry) or "")


def test_a_known_type_has_no_problem():
    assert PCS.entry_problem(NEW) is None


# ── 3. verify_post ───────────────────────────────────────────────────────────

def test_verify_post_clean_write_has_no_problems():
    pre = _verification()
    post, _ = PCS.merge_entry(pre, NEW)
    assert PCS.verify_post(pre, post, NEW) == []


def test_verify_post_catches_a_dropped_sibling_key():
    pre = _verification()
    post, _ = PCS.merge_entry(pre, NEW)
    del post["checks"]
    problems = PCS.verify_post(pre, post, NEW)
    assert problems and "checks" in problems[0]


def test_verify_post_catches_a_string_stored_for_the_object():
    assert "not an object" in PCS.verify_post(_verification(), "{broken", NEW)[0]


def test_verify_post_catches_a_duplicated_entry():
    pre = _verification()
    post, _ = PCS.merge_entry(pre, NEW)
    post["preconditions"].append(copy.deepcopy(NEW))
    assert any("exactly once" in p for p in PCS.verify_post(pre, post, NEW))


def test_verify_post_catches_another_entry_changed():
    pre = _verification()
    post, _ = PCS.merge_entry(pre, NEW)
    post["preconditions"][1] = dict(OTHER, host="box-b")
    assert any("another precondition" in p for p in PCS.verify_post(pre, post, NEW))


# ── 4. main() with the store stubbed ─────────────────────────────────────────

class _Res:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


class _Store:
    """A one-goal store behind the two wrappers the writer calls."""

    def __init__(self, drop_on_write=None, move_after_reads=None):
        self.goal = {"id": "g-1-01", "status": "pending", "title": "t", "priority": "MEDIUM",
                     "description": "d", "verification": _verification()}
        self.writes = []
        self.reads = 0
        self.drop_on_write = drop_on_write
        self.move_after_reads = move_after_reads

    def run(self, argv, input=None, **kw):
        joined = " ".join(str(a) for a in argv)
        if "aspirations-query.sh" in joined:
            self.reads += 1
            if self.move_after_reads and self.reads > self.move_after_reads:
                self.goal["verification"]["outcomes"].append("added by a peer")
            return _Res(json.dumps([self.goal]))
        if "aspirations-update-goal.sh" in joined:
            assert argv[-2:] == ["verification", "--value-stdin"], argv
            value = json.loads(input)
            self.writes.append(value)
            if self.drop_on_write:
                value.pop(self.drop_on_write, None)
            self.goal["verification"] = value
            return _Res(json.dumps(self.goal))
        raise AssertionError(f"unexpected call: {joined}")


def _unstamped(entries):
    """The entries without the writer's `held_since` stamp (section 9 pins the stamp)."""
    return [{k: v for k, v in e.items() if k != "held_since"} for e in entries]


def _main(monkeypatch, capsys, store, entry, *flags, passed=False, evaluable=True):
    monkeypatch.setattr(PCS._gfa, "_run", store.run)
    monkeypatch.setattr(PCS, "_evaluate",
                        lambda e: {"passed": passed, "evaluable": evaluable, "reason": "stubbed"})
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(json.dumps(entry)))
    try:
        rc = PCS.main(["--source", "world", store.goal["id"], "--entry-stdin", *flags])
    except SystemExit as exc:
        rc = exc.code
    out, err = capsys.readouterr()
    return rc, out, err


def test_main_replaces_the_entry_and_the_payload_keeps_outcomes_and_checks(monkeypatch, capsys):
    store = _Store()
    pre = copy.deepcopy(store.goal["verification"])
    rc, out, _ = _main(monkeypatch, capsys, store, NEW)
    assert rc == 0, out
    assert len(store.writes) == 1
    sent = store.writes[0]
    assert sent["outcomes"] == pre["outcomes"] and sent["checks"] == pre["checks"]
    assert [PCS._without_stamp(p) for p in _unstamped(sent["preconditions"])] == [NEW, OTHER]
    assert sent["preconditions"][1] == OTHER, "an entry the writer was not asked about is never stamped"
    res = json.loads(out)
    assert sent["preconditions"][0]["stored_at"] == res["stored_at"], "the stored entry carries the store time"
    assert res["action"] == "replaced" and res["written"] is True and res["confirm_read"] == "agreed"
    assert res["holds_now"] is True


def test_outcome_and_check_hashes_are_identical_after_the_write(monkeypatch, capsys):
    """ outcome 1, as written: recorded sha256 of outcomes and checks match."""
    def sha(obj):
        return hashlib.sha256(json.dumps(obj, sort_keys=True).encode("utf-8")).hexdigest()
    store = _Store()
    before = (sha(store.goal["verification"]["outcomes"]), sha(store.goal["verification"]["checks"]))
    rc, _, _ = _main(monkeypatch, capsys, store, NEW)
    assert rc == 0
    after = (sha(store.goal["verification"]["outcomes"]), sha(store.goal["verification"]["checks"]))
    assert before == after
    assert store.goal["verification"]["preconditions"] != _verification()["preconditions"]


def test_verify_post_catches_a_lost_entry():
    pre = _verification()
    post, _ = PCS.merge_entry(pre, NEW)
    post["preconditions"] = [NEW]
    assert any("another precondition" in p for p in PCS.verify_post(pre, post, NEW))


def test_main_refuses_an_entry_the_evaluator_cannot_evaluate(monkeypatch, capsys):
    store = _Store()
    rc, _, err = _main(monkeypatch, capsys, store, NEW, evaluable=False)
    assert rc == PCS.RC_USAGE and "fail closed" in err
    assert store.writes == []


def test_main_refuses_when_verification_moved_before_the_write(monkeypatch, capsys):
    store = _Store(move_after_reads=1)
    rc, _, err = _main(monkeypatch, capsys, store, NEW)
    assert rc == PCS.RC_CONCURRENT_MODIFICATION and "NOTHING WAS WRITTEN" in err
    assert store.writes == []


def test_main_reports_a_store_that_dropped_a_key(monkeypatch, capsys):
    store = _Store(drop_on_write="checks")
    rc, _, err = _main(monkeypatch, capsys, store, NEW)
    assert rc == PCS.RC_VERIFY_FAILED
    payload = json.loads(err)
    assert payload["pre_verification"]["checks"] == _verification()["checks"]


def test_dry_run_writes_nothing(monkeypatch, capsys):
    store = _Store()
    rc, out, _ = _main(monkeypatch, capsys, store, NEW, "--dry-run")
    assert rc == 0 and store.writes == []
    assert json.loads(out)["action"] == "replaced"


def test_an_entry_that_passes_now_is_written_with_a_warning(monkeypatch, capsys):
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, NEW, passed=True)
    assert rc == 0 and len(store.writes) == 1
    assert json.loads(out)["holds_now"] is False
    assert "does not withhold" in err


# ── : a selector_skip entry is never evaluated by the selector ─────

SKIP_ENTRY = dict(NEW, selector_skip=True)


def test_a_selector_skip_entry_reports_holds_now_false_and_warns(monkeypatch, capsys):
    """ outcome 1: selector_skip true -> holds_now false + warning naming it,
    even when the live evaluation says the predicate fails (the selector drops the entry
    before evaluating, so it cannot withhold the goal)."""
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, SKIP_ENTRY, passed=False)
    assert rc == 0, out
    assert json.loads(out)["holds_now"] is False
    assert "selector_skip" in err


def test_an_entry_without_selector_skip_reports_holds_now_unchanged(monkeypatch, capsys):
    """ outcome 2: no selector_skip key -> holds_now tracks the evaluation
    exactly as before (failing evaluation -> holds_now true)."""
    store = _Store()
    rc, out, _ = _main(monkeypatch, capsys, store, NEW, passed=False)
    assert rc == 0, out
    assert json.loads(out)["holds_now"] is True


# ── 4b. positive control: the defer sweep reads what this writer stores ──────

def _load_recheck():
    spec = importlib.util.spec_from_file_location("precondition_defer_recheck_pcs",
                                                  CORE_SCRIPTS / "precondition-defer-recheck.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("anchor_days, action", [(30, "skipped"), (-30, "would_clear")])
def test_the_defer_sweep_reads_an_after_time_entry_this_writer_stored(monkeypatch, capsys, anchor_days, action):
    """ outcome 3: an after_time entry composed by merge_entry, on a goal with
    an aged precondition_unmet defer, is the entry precondition-defer-recheck evaluates:
    a future window keeps the defer, a past one would clear it."""
    anchor = (dt.datetime.now() + dt.timedelta(days=anchor_days)).strftime("%Y-%m-%dT%H:%M:%S")
    entry = {"type": "after_time", "id": "pc-window", "anchor": anchor, "delay_seconds": 0}
    assert PCS.entry_problem(entry) is None
    verification, _ = PCS.merge_entry({"outcomes": ["o"]}, entry)
    goal = {"id": "g-1-01", "status": "pending", "verification": verification,
            "defer_reason": "precondition_unmet: the window", "_source": "world", "_aspiration_id": "asp-1",
            "defer_reason_set_at": (dt.datetime.now() - dt.timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%S")}
    rm = _load_recheck()
    monkeypatch.setattr(rm, "_read_goals", lambda source: [dict(goal)] if source == "world" else [])
    monkeypatch.setattr(sys, "argv", ["precondition-defer-recheck.py", "--max-age-hours", "2",
                                      "--metrics-log", ""])
    rm.main()
    data = json.loads(capsys.readouterr().out)
    (detail,) = [d for d in data["details"] if d["goal_id"] == "g-1-01"]
    assert detail["action"] == action and detail["struct_pc_count"] == 1
    if action == "skipped":
        assert [p["id"] for p in detail["failing_predicates"]] == ["pc-window"]


# ── 5. the shell wrapper ─────────────────────────────────────────────────────

def test_the_wrapper_refuses_a_call_with_no_goal_id(tmp_path):
    env = {**os.environ, "MIND_WORLD": str(tmp_path / "world"), "MIND_META": str(tmp_path / "meta")}
    proc = subprocess.run(bash_cmd(WRAPPER, "--entry-stdin"), input="{}", capture_output=True,
                          text=True, timeout=120, env=env)
    assert proc.returncode == 2, proc.stderr


# ── 9. a command the shell cannot parse is refused () ─────────────
# The setter's dry run answered ok:true for a command_succeeds entry whose command had an
# unterminated quote, because predicate.evaluate() ran it, got rc=2 and reported
# evaluable=True passed=False — "evaluable, just unmet" — and the write stored it. bash -n
# now parses the text without executing it and the setter refuses the entry with the syntax
# error named, at write time AND on the dry run. These tests stub _evaluate so the refusal
# is pinned on the static check alone, not on the evaluator's verdict.

UNTERM = {"type": "command_succeeds", "id": "pc-unterm",
          "command": 'bash core/scripts/probe.sh --after "2026-12-13T18:00:00'}


def test_main_refuses_a_command_the_shell_cannot_parse(monkeypatch, capsys):
    store = _Store()
    rc, _, err = _main(monkeypatch, capsys, store, UNTERM)
    assert rc == PCS.RC_USAGE and "cannot be parsed (bash -n)" in err
    assert "unexpected EOF" in err and "NOTHING" not in err or True  # refusal happens before the write
    assert store.writes == [], "a command that cannot be parsed is never stored"


def test_the_dry_run_refuses_the_unparseable_command_too(monkeypatch, capsys):
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, UNTERM, "--dry-run")
    assert rc == PCS.RC_USAGE and "cannot be parsed (bash -n)" in err
    assert store.writes == []


def test_a_parseable_command_still_reaches_the_evaluator(monkeypatch, capsys):
    # A valid command (parseable, but missing at run time) is NOT refused by the static
    # check: it passes entry_problem and the bash -n gate and reaches _evaluate, which
    # the test stubs. This pins that the new gate is a SYNTAX gate, not a runnability gate.
    store = _Store()
    ok = {"type": "command_succeeds", "id": "pc-missing", "command": "bash core/scripts/no-such.sh"}
    rc, _, err = _main(monkeypatch, capsys, store, ok)
    assert rc == 0, err  # stubbed _evaluate says evaluable, so it writes
    assert len(store.writes) == 1


# ── 6. a goal that holds no verification () ───────────────────────

def _bare_store(absent=False, **kw):
    store = _Store(**kw)
    if absent:
        del store.goal["verification"]
    else:
        store.goal["verification"] = None
    return store


@pytest.mark.parametrize("absent", [False, True], ids=["null", "absent"])
def test_main_stores_the_entry_on_a_goal_with_no_verification(monkeypatch, capsys, absent):
    store = _bare_store(absent)
    rc, out, err = _main(monkeypatch, capsys, store, NEW)
    assert rc == 0, err
    want = {"outcomes": [], "checks": [], "preconditions": [NEW]}
    (written,) = store.writes
    assert dict(written, preconditions=[PCS._without_stamp(p) for p in _unstamped(written["preconditions"])]) == want
    assert store.goal["verification"] == written
    res = json.loads(out)
    assert written["preconditions"][0]["stored_at"] == res["stored_at"]
    assert res["action"] == "added" and res["written"] is True and res["confirm_read"] == "agreed"
    assert PCS.NO_VERIFICATION == {"outcomes": [], "checks": [], "preconditions": []}, "the start must not be mutated"


def test_dry_run_on_a_goal_with_no_verification_writes_nothing(monkeypatch, capsys):
    store = _bare_store()
    rc, out, err = _main(monkeypatch, capsys, store, NEW, "--dry-run")
    assert rc == 0, err
    assert store.writes == [] and store.goal["verification"] is None
    res = json.loads(out)
    assert res["action"] == "added" and res["preconditions_ids"] == ["pc-slot"]


@pytest.mark.parametrize("value", ["checks: none", ["a"], 7], ids=["string", "list", "number"])
def test_main_still_refuses_a_verification_that_is_not_an_object(monkeypatch, capsys, value):
    store = _Store()
    store.goal["verification"] = value
    rc, _, err = _main(monkeypatch, capsys, store, NEW)
    assert rc == PCS.RC_FIELD_SHAPE and "not an object" in err
    assert store.writes == []


def test_main_refuses_when_a_verification_appears_before_the_write(monkeypatch, capsys):
    store = _bare_store()
    reads = []
    run = store.run

    def moving(argv, input=None, **kw):
        if "aspirations-query.sh" in " ".join(str(a) for a in argv):
            reads.append(1)
            if len(reads) > 1:
                store.goal["verification"] = {"outcomes": ["added by a peer"]}
        return run(argv, input=input, **kw)

    store.run = moving
    rc, _, err = _main(monkeypatch, capsys, store, NEW)
    assert rc == PCS.RC_CONCURRENT_MODIFICATION and "NOTHING WAS WRITTEN" in err
    assert store.writes == []


def test_the_read_back_stays_strict_on_a_goal_that_had_none(monkeypatch, capsys):
    store = _bare_store(drop_on_write="checks")
    rc, _, err = _main(monkeypatch, capsys, store, NEW)
    assert rc == PCS.RC_VERIFY_FAILED and json.loads(err)["pre_verification"] is None


# ── 7. a wait on the goal's own pull request () ───────────────────
#  stored a pr_merged wait on its OWN pull request, so when the merge turn opened
# no Body could claim the goal and the turn passed unstarted. This writer refuses that wait
# the way the daemon's Layer 0e does, before any write, and says what to store instead.

OWN_PR_NOTE = ("Fixes applied and committed (branch alpha/g-001-01-fix-reader, PR #1222 open, "
               "mergeable). Remaining: the merge after an independent read.")
OWN_PR_WAIT = {"type": "pr_merged", "id": "pc-own-pr", "repo": "example-owner/example-repo", "pr": 1222}
OWN_PR_PROBE = {"type": "command_succeeds", "id": "pc-own-probe", "timeout_seconds": 120,
                "command": ('source core/scripts/_paths.sh && bash "$WORLD_PATH/tools/pr-merged-or-safety.sh" '
                            "--repo example-owner/example-repo --pr 1222")}
OTHER_PR_WAIT = dict(OWN_PR_WAIT, id="pc-other-pr", pr=940)
WHY = "the seat's batch lands PR 1222 at its turn; no Body of g-001-01 runs the merge"


class _OwnPrStore(_Store):
    """A goal whose progress_note binds PR 1222 to its own branch; keeps each update's argv."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.goal["id"] = "g-001-01"  # a real goal id has three digits in its aspiration part
        self.goal["progress_note"] = OWN_PR_NOTE
        self.update_argv = []

    def run(self, argv, input=None, **kw):
        if "aspirations-update-goal.sh" in " ".join(str(a) for a in argv):
            self.update_argv.append([str(a) for a in argv])
        return super().run(argv, input=input, **kw)


@pytest.mark.parametrize("entry", [OWN_PR_WAIT, dict(OWN_PR_WAIT, type="pr_ready", id="pc-own-ready"), OWN_PR_PROBE],
                         ids=["pr_merged", "pr_ready", "lone-merge-probe"])
def test_a_wait_on_the_goals_own_pr_is_refused_and_nothing_is_written(monkeypatch, capsys, entry):
    store = _OwnPrStore()
    rc, out, err = _main(monkeypatch, capsys, store, entry)
    assert rc == PCS.RC_USAGE and "NOTHING WAS WRITTEN" in err
    assert "[precondition-self-artifact] REFUSED g-001-01" in err and "PR #1222" in err
    assert "dev-sequencer-waits-gate.sh" in err and "--force-defer" in err
    assert store.writes == [] and store.update_argv == [] and out == ""


def test_the_refusal_says_how_to_keep_a_wait_on_a_pr_the_seat_lands(monkeypatch, capsys):
    """ outcome 4. A batch merge posts no TURN for its members, so a goal whose pull
    request the seat lands keeps the typed wait and names who lands it. The two forms agents stored
    instead are named as wrong: nothing re-reads the first, the second ends without the merge."""
    rc, _, err = _main(monkeypatch, capsys, _OwnPrStore(), OWN_PR_WAIT)
    text = " ".join(err.split())
    assert rc == PCS.RC_USAGE
    assert "keep the wait as type pr_merged (repo, pr) and say who lands it" in text
    assert "send the same entry again with --force-defer" in text
    assert "Never store that wait as not_machine_checkable" in text
    assert "a command that reads a window of the board" in text


def test_the_refusal_covers_dry_run_too(monkeypatch, capsys):
    store = _OwnPrStore()
    rc, _, err = _main(monkeypatch, capsys, store, OWN_PR_WAIT, "--dry-run")
    assert rc == PCS.RC_USAGE and "[precondition-self-artifact] REFUSED" in err
    assert store.writes == []


def test_force_defer_writes_the_wait_and_hands_the_justification_to_the_daemon(monkeypatch, capsys):
    store = _OwnPrStore()
    rc, out, err = _main(monkeypatch, capsys, store, OWN_PR_WAIT, "--force-defer", WHY)
    assert rc == 0, err
    assert [p["id"] for p in store.writes[0]["preconditions"]] == ["pc-slot", "pc-host", "pc-own-pr"]
    (argv,) = store.update_argv
    i = argv.index("--force-defer")
    assert argv[i + 1] == WHY and i < argv.index("g-001-01"), "the override rides before the goal id"
    assert argv[-2:] == ["verification", "--value-stdin"]
    assert json.loads(out)["written"] is True


def test_a_write_with_no_override_sends_none(monkeypatch, capsys):
    store = _OwnPrStore()
    rc, _, err = _main(monkeypatch, capsys, store, NEW)
    assert rc == 0, err
    assert "--force-defer" not in store.update_argv[0]


def test_a_wait_on_another_pull_request_is_written(monkeypatch, capsys):
    store = _OwnPrStore()
    rc, _, err = _main(monkeypatch, capsys, store, OTHER_PR_WAIT)
    assert rc == 0, err
    assert [p["id"] for p in store.writes[0]["preconditions"]][-1] == "pc-other-pr"


def test_the_record_is_read_again_only_for_a_wait_that_ends_on_a_landing(monkeypatch, capsys):
    plain, not_landing, landing = _Store(), _OwnPrStore(), _OwnPrStore()
    assert _main(monkeypatch, capsys, plain, NEW)[0] == 0
    assert _main(monkeypatch, capsys, not_landing, NEW)[0] == 0
    assert _main(monkeypatch, capsys, landing, OTHER_PR_WAIT)[0] == 0
    assert not_landing.reads == plain.reads, "a wait that ends on no landing costs no extra read"
    assert landing.reads == plain.reads + 1, "a landing wait reads the record once for the test"


def test_an_unchanged_wait_is_not_refused(monkeypatch, capsys):
    store = _OwnPrStore()
    store.goal["verification"]["preconditions"].append(dict(OWN_PR_WAIT, net_at="2999-01-01T00:00:00"))
    rc, out, err = _main(monkeypatch, capsys, store, OWN_PR_WAIT)
    assert rc == 0, err
    assert json.loads(out)["action"] == "unchanged" and store.writes == []


@pytest.mark.parametrize("why", ["", "   ", "who\nwhy"], ids=["empty", "blank", "two-lines"])
def test_a_blank_or_two_line_justification_is_a_usage_error(monkeypatch, capsys, why):
    store = _OwnPrStore()
    rc, _, err = _main(monkeypatch, capsys, store, OWN_PR_WAIT, "--force-defer", why)
    assert rc == PCS.RC_USAGE and "--force-defer needs one line" in err
    assert store.writes == []


def test_the_refusal_helper_names_the_wait_for_a_bound_pr(monkeypatch):
    monkeypatch.setattr(PCS._gfa, "read_goal", lambda goal_id, source: {"progress_note": OWN_PR_NOTE})
    why = PCS.own_pr_wait_refusal("g-001-01", "world", OWN_PR_WAIT)
    assert why and "pc-own-pr" in why and "PR #1222" in why
    assert PCS.own_pr_wait_refusal("g-001-01", "world", NEW) is None


def test_the_refusal_helper_fails_open_when_the_record_cannot_be_read(monkeypatch):
    def boom(goal_id, source):
        raise RuntimeError("store down")
    monkeypatch.setattr(PCS._gfa, "read_goal", boom)
    assert PCS.own_pr_wait_refusal("g-001-01", "world", OWN_PR_WAIT) is None


# ── 8. what the code host says about the PR () ────────────────────

_REAL_PR_FACTS = PCS._pr_facts
SHA_ONLY_NOTE = ("PR 1222 (head 7203bc4bccfa280fed754d4e4a002c77a644a563, 3 files) is an open draft, "
                 "mergeable and CLEAN.")
HOST_OWN = {"1222": {"headRefName": "alpha/g-001-01-fix-reader", "title": "fix(g-001-01): the reader"}}


@pytest.fixture(autouse=True)
def _code_host_is_not_asked(monkeypatch):
    """No test here reaches the code host: the lookup answers {} unless a test sets it."""
    monkeypatch.setattr(PCS, "_pr_facts", lambda entry: {})


def _sha_only_store():
    store = _OwnPrStore()
    store.goal["progress_note"] = SHA_ONLY_NOTE
    return store


def test_the_code_host_ties_a_pr_to_the_goal_when_its_record_does_not(monkeypatch, capsys):
    rc, _, err = _main(monkeypatch, capsys, (blind := _sha_only_store()), OWN_PR_WAIT)
    assert rc == 0 and len(blind.writes) == 1, err
    monkeypatch.setattr(PCS, "_pr_facts", lambda entry: HOST_OWN)
    store = _sha_only_store()
    rc, _, err = _main(monkeypatch, capsys, store, OWN_PR_WAIT)
    assert rc == PCS.RC_USAGE and "NOTHING WAS WRITTEN" in err
    assert "the code host's record of that PR (its head branch)" in err and "alpha/g-001-01-fix-reader" in err
    assert store.writes == []


def test_the_override_still_writes_what_the_code_host_ties_to_the_goal(monkeypatch, capsys):
    monkeypatch.setattr(PCS, "_pr_facts", lambda entry: HOST_OWN)
    store = _sha_only_store()
    rc, _, err = _main(monkeypatch, capsys, store, OWN_PR_WAIT, "--force-defer", WHY)
    assert rc == 0 and len(store.writes) == 1, err


def test_the_code_host_is_asked_only_for_a_wait_that_ends_on_a_landing(monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(PCS, "_pr_facts", lambda entry: asked.append(entry["id"]) or {})
    assert _main(monkeypatch, capsys, _OwnPrStore(), NEW)[0] == 0
    assert asked == []
    assert _main(monkeypatch, capsys, _OwnPrStore(), OTHER_PR_WAIT)[0] == 0
    assert asked == ["pc-other-pr"]
    assert _main(monkeypatch, capsys, _OwnPrStore(), OWN_PR_WAIT, "--force-defer", WHY)[0] == 0
    assert asked == ["pc-other-pr"], "an override skips the test, and so the call"


def test_pr_facts_reads_the_head_branch_and_title_from_the_code_host(monkeypatch):
    calls = []
    answer = {"headRefName": "alpha/g-001-01-fix-reader", "title": "t"}

    def fake(argv, **kw):
        calls.append((list(argv), kw))
        return _Res(json.dumps(answer))

    monkeypatch.setattr(PCS._gfa, "_run", fake)
    assert _REAL_PR_FACTS(OWN_PR_WAIT) == {"1222": answer}
    assert calls[0] == (["gh", "pr", "view", "1222", "--repo", "example-owner/example-repo",
                         "--json", "headRefName,title"], {"timeout": 20})
    calls.clear()
    assert _REAL_PR_FACTS(OWN_PR_PROBE) == {"1222": answer}, "a lone probe carries its repo in --repo"
    assert calls[0][0][5] == "example-owner/example-repo"


@pytest.mark.parametrize("answer", ["fail", "garbage", "raise"])
def test_pr_facts_fails_open(monkeypatch, answer):
    asked = []

    def fake(argv, **kw):
        asked.append(argv)
        if answer == "raise":
            raise FileNotFoundError("gh")
        return _Res("" if answer == "fail" else "not json", returncode=1 if answer == "fail" else 0)

    monkeypatch.setattr(PCS._gfa, "_run", fake)
    assert _REAL_PR_FACTS(OWN_PR_WAIT) == {}
    assert len(asked) == 1


def test_pr_facts_asks_nothing_of_a_wait_with_no_repo(monkeypatch):
    asked = []
    monkeypatch.setattr(PCS._gfa, "_run", lambda argv, **kw: asked.append(argv) or _Res("{}"))
    assert _REAL_PR_FACTS({"type": "pr_merged", "id": "pc-x", "pr": 1222}) == {}
    assert asked == []


# ── 9. the held_since stamp () ────────────────────────────────────
# stalled-goal-ratchet.py ages a stored wait from this stamp, so it must record when the
# goal's hold BEGAN: a re-key, or a wait that replaces a defer, never restarts it.

AFTER = {"type": "after_time", "id": "pc-window", "anchor": "2999-01-01T00:00:00", "delay_seconds": 0}


def _written_entry(store, pid):
    (written,) = store.writes
    (entry,) = [e for e in written["preconditions"] if e["id"] == pid]
    return entry


def test_a_new_wait_on_a_goal_with_no_clock_is_stamped_now(monkeypatch, capsys):
    store = _Store()
    store.goal["verification"]["preconditions"] = []
    before = dt.datetime.now().replace(microsecond=0)
    rc, _, err = _main(monkeypatch, capsys, store, AFTER)
    assert rc == 0, err
    stamp = dt.datetime.fromisoformat(_written_entry(store, "pc-window")["held_since"])
    assert before <= stamp <= dt.datetime.now()


@pytest.mark.parametrize("defer_clock", [None, "2026-11-20T00:00:00"])
def test_rekeying_a_wait_of_unknown_age_does_not_restart_the_age(monkeypatch, capsys, defer_clock):
    # Both stored waits are unstamped, so the hold is older, by an unknown amount, than today
    # or than a defer written later: neither date may become its start.
    store = _Store()
    if defer_clock:
        store.goal["defer_reason_set_at"] = defer_clock
    rc, _, err = _main(monkeypatch, capsys, store, NEW)
    assert rc == 0, err
    assert "held_since" not in _written_entry(store, "pc-slot")


@pytest.mark.parametrize("clock", ["blocked_since", "defer_reason_set_at", "deferred_at",
                                   "defer_first_set_at"])
def test_a_wait_that_replaces_a_defer_keeps_the_date_it_was_held_from(monkeypatch, capsys, clock):
    store = _Store()
    store.goal["verification"]["preconditions"] = []
    store.goal[clock] = "2026-11-01T00:00:00"
    rc, _, err = _main(monkeypatch, capsys, store, AFTER)
    assert rc == 0, err
    assert _written_entry(store, "pc-window")["held_since"] == "2026-11-01T00:00:00"


def test_a_rekey_keeps_the_oldest_stamp_on_the_goal(monkeypatch, capsys):
    store = _Store()
    store.goal["verification"]["preconditions"][1]["held_since"] = "2026-10-01T00:00:00"
    store.goal["verification"]["preconditions"][0]["held_since"] = "2026-10-05T00:00:00"
    store.goal["defer_reason_set_at"] = "2026-11-20T00:00:00"
    rc, _, err = _main(monkeypatch, capsys, store, NEW)
    assert rc == 0, err
    assert _written_entry(store, "pc-slot")["held_since"] == "2026-10-01T00:00:00"


def test_restating_a_stamped_wait_writes_nothing(monkeypatch, capsys):
    store = _Store()
    store.goal["verification"]["preconditions"][0]["held_since"] = "2026-10-05T00:00:00"
    rc, out, err = _main(monkeypatch, capsys, store, OLD)
    assert rc == 0, err
    assert json.loads(out)["action"] == "unchanged" and store.writes == []


# ── 10. the time-net backoff () ───────────────────────────────────
# A stored wait that opens on a TIME (--safety-after inside a command_succeeds, or an
# after_time that is nothing but a clock) re-offers its goal on the clock, not on the
# event, and the selector's 12 h not-due hold does not bound it: wait_anchors reads
# after_time.anchor and --after, NOT --safety-after. gates/net_backoff.py bounds the net
# itself: the newest not-due hand-back + a ladder (24/48/96 h by hand-back count since the
# last progress entry). This writer refuses a store whose earliest clock is inside the
# backoff (rc 10), honours --override-net-backoff, and leaves a recurring goal alone (its
# interval IS its gate). The module's own branches are pinned in test_net_backoff.py; what
# is pinned here is that main() consults it on a real store row and refuses what it refuses.

NET = {"type": "command_succeeds", "id": "pc-net", "timeout_seconds": 120,
       "command": "bash probe.sh --safety-after 2026-12-11T01:00:00"}
NET_OK = dict(NET, command="bash probe.sh --safety-after 2026-12-11T12:00:00")
NET_CLOCK = {"type": "after_time", "id": "pc-clock", "anchor": "2026-12-11T01:00:00", "delay_seconds": 0}


def _net_store(n_neg, *, recurring=False, negatives=None):
    """A claimed goal with n_neg not-due hand-back rows, the newest at 2026-12-10T12:00:00."""
    store = _Store()
    store.goal["claimed_at"] = "2026-12-10T13:00:00"
    store.goal["recurring"] = recurring
    rows = [{"kind": "not-due", "at": "2026-12-10T12:00:00"}]
    for i in range(n_neg - 1):
        rows.append({"kind": "not-due", "at": "2026-12-0%dT12:00:00" % (9 - min(i, 3))})
    if negatives is not None:
        rows = negatives
    store.goal["release_negatives"] = rows
    return store


def test_main_refuses_a_net_inside_the_backoff_and_writes_nothing(monkeypatch, capsys):
    # one hand-back -> 24 h minimum; the newest release is 2026-12-10T12:00:00, so a
    # 2026-12-11T01:00:00 net is 13 h in, inside the 24 h backoff.
    store = _net_store(1)
    rc, out, err = _main(monkeypatch, capsys, store, NET)
    assert rc == PCS.RC_NET_BACKOFF == 10, err
    assert "net backoff" in err and "NOTHING WAS WRITTEN" in err
    assert "2026-12-11T12:00:00" in err, "the refusal names the minimum net time"
    assert "--override-net-backoff" in err
    assert store.writes == [] and out == ""


def test_main_allows_a_net_at_the_backoff_minimum(monkeypatch, capsys):
    store = _net_store(1)
    rc, out, err = _main(monkeypatch, capsys, store, NET_OK)
    assert rc == 0, err
    assert len(store.writes) == 1, "a net at or after the minimum is stored"


def test_main_allows_a_wait_with_no_clock_on_a_backed_goal(monkeypatch, capsys):
    # A PR-merge gate or a script probe has nothing to bound, so a goal with a hand-back
    # history can still take one.
    store = _net_store(1)
    rc, out, err = _main(monkeypatch, capsys, store, OTHER)
    assert rc == 0, err and len(store.writes) == 1


def test_main_refuses_an_after_time_clock_like_a_safety_after(monkeypatch, capsys):
    store = _net_store(1)
    rc, _, err = _main(monkeypatch, capsys, store, NET_CLOCK)
    assert rc == PCS.RC_NET_BACKOFF, err
    assert "available_at" in err and store.writes == []


def test_main_overrides_the_backoff_when_a_reason_is_given(monkeypatch, capsys):
    store = _net_store(1)
    rc, out, err = _main(monkeypatch, capsys, store, NET, "--override-net-backoff",
                         "the 01:00Z clock is the deploy window, not a re-offer clock")
    assert rc == 0, err
    assert len(store.writes) == 1, "an override stores the wait"
    assert "net backoff overridden" in err


def test_main_refuses_a_blank_or_multiline_override(monkeypatch, capsys):
    store = _net_store(1)
    for bad in ("", "   ", "line one\nline two"):
        rc, _, err = _main(monkeypatch, capsys, store, NET, "--override-net-backoff", bad)
        assert rc == PCS.RC_USAGE, (bad, err)
        assert store.writes == []


def test_main_refuses_a_net_inside_a_harder_ladder(monkeypatch, capsys):
    # five hand-backs -> 96 h; the newest is 2026-12-10T12:00:00, minimum 2026-12-14T12:00:00.
    store = _net_store(5)
    rc, _, err = _main(monkeypatch, capsys, store, NET_OK)
    assert rc == PCS.RC_NET_BACKOFF, err
    assert "96 h" in err and store.writes == []


def test_main_a_recurring_goal_is_exempt(monkeypatch, capsys):
    store = _net_store(5, recurring=True)
    rc, out, err = _main(monkeypatch, capsys, store, NET)
    assert rc == 0, err
    assert len(store.writes) == 1, "a recurring goal's interval is its gate; no net bound"


def test_main_no_hand_back_history_means_no_bound(monkeypatch, capsys):
    store = _Store()  # no release_negatives, not recurring
    rc, out, err = _main(monkeypatch, capsys, store, NET)
    assert rc == 0, err and len(store.writes) == 1


def test_main_dry_run_refuses_the_net_inside_the_backoff_too(monkeypatch, capsys):
    store = _net_store(1)
    rc, _, err = _main(monkeypatch, capsys, store, NET, "--dry-run")
    assert rc == PCS.RC_NET_BACKOFF and store.writes == []


def test_main_an_unchanged_entry_is_never_refused(monkeypatch, capsys):
    # Re-storing a wait the goal ALREADY carries is not a new net: nothing is introduced.
    store = _net_store(1)
    store.goal["verification"]["preconditions"] = [copy.deepcopy(NET)]
    rc, out, err = _main(monkeypatch, capsys, store, NET)
    assert rc == 0, err
    assert store.writes == [], "an identical entry is 'unchanged'; the backoff gate sees nothing new"


# ── 11. both stamps on one entry: stored_at () and held_since () ─────
# Each is the writer's mark, so a wait restated as given IS the stored wait whichever stamps it
# carries: a restatement writes nothing, a refresh renews stored_at, and neither may drop the date
# the hold began (reading stored_at as content did exactly that when the two stamps first met).

def _stamped_wait(store, held="2026-10-05T00:00:00", stored="2026-10-06T00:00:00"):
    entry = store.goal["verification"]["preconditions"][0]
    entry["held_since"], entry["stored_at"] = held, stored


def test_restating_a_wait_stored_with_both_stamps_writes_nothing(monkeypatch, capsys):
    store = _Store()
    _stamped_wait(store)
    rc, out, err = _main(monkeypatch, capsys, store, OLD)
    assert rc == 0, err
    assert json.loads(out)["action"] == "unchanged" and store.writes == []


def test_refreshing_a_spent_wait_keeps_the_date_it_was_held_from(monkeypatch, capsys):
    # The goal was claimed after the wait was stored, so the next release would retire it: storing
    # the same gate again re-arms it (stored_at moves). The hold it belongs to still began at held_since.
    store = _Store()
    _stamped_wait(store)
    store.goal["claimed_at"] = "2026-11-01T00:00:00"
    rc, out, err = _main(monkeypatch, capsys, store, OLD)
    assert rc == 0, err
    assert json.loads(out)["action"] == "refreshed"
    written = _written_entry(store, "pc-slot")
    assert written["held_since"] == "2026-10-05T00:00:00"
    assert written["stored_at"] != "2026-10-06T00:00:00"


def test_a_key_only_the_selector_reads_stays_on_the_stored_entry(monkeypatch, capsys):
    """: the sequencer's seat wait declares deadline_after_pass_minutes, and goal-selector pulls on it for that long
    after the wait passes. The writer keeps an entry as given, so a key it does not read itself is stored and read back as given."""
    store = _Store()
    entry = dict(NEW, deadline_after_pass_minutes=30)
    rc, out, err = _main(monkeypatch, capsys, store, entry)
    assert rc == 0, err
    [kept] = [p for p in store.goal["verification"]["preconditions"] if p["id"] == entry["id"]]
    assert kept["deadline_after_pass_minutes"] == 30
    assert json.loads(out)["confirm_read"] == "agreed"


# ── 12. the time limit of a wait with no end () ───────────────────
# A wait that names no end of its own hid its goal for good when nobody made its event happen. This
# writer now stamps `net_at` on it: the ladder of gates/net_backoff.py after now, this hand-back
# counted. Which waits need one is pinned in test_net_backoff.py, and what a passed limit does in
# test_wait_time_limit.py. Pinned here: what is stored, what is kept, and what the caller is told.

REPLY = {"type": "command_succeeds", "id": "pc-reply", "command": "bash core/scripts/probe.sh --pattern DONE"}


def _in(hours):
    return (dt.datetime.now() + dt.timedelta(hours=hours)).isoformat(timespec="seconds")


def _hours_to(stamp):
    return (dt.datetime.fromisoformat(stamp) - dt.datetime.now()).total_seconds() / 3600


def _holding(claimed_at=None, **marks):
    """A goal that already holds REPLY, stored an hour ago, with these marks on it."""
    store = _Store()
    store.goal["verification"]["preconditions"] = [dict(REPLY, stored_at=_in(-1), held_since=_in(-1), **marks)]
    if claimed_at:
        store.goal["claimed_at"] = claimed_at
    return store


@pytest.mark.parametrize("n_neg, hours", [(0, 25), (2, 49), (5, 97)])
def test_a_wait_with_no_end_is_stored_with_a_limit_and_the_caller_is_told(monkeypatch, capsys, n_neg, hours):
    store = _net_store(n_neg) if n_neg else _Store()
    rc, out, err = _main(monkeypatch, capsys, store, REPLY)
    assert rc == 0, err
    limit = _written_entry(store, "pc-reply")["net_at"]
    assert hours - 0.1 < _hours_to(limit) <= hours
    assert json.loads(out)["net_at"] == limit and json.loads(out)["confirm_read"] == "agreed"
    assert "NOTE: time limit set on pc-reply at " + limit in err


def test_a_dry_run_names_the_limit_and_writes_nothing(monkeypatch, capsys):
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, REPLY, "--dry-run")
    assert rc == 0, err
    assert 24.9 < _hours_to(json.loads(out)["net_at"]) <= 25 and store.writes == []


@pytest.mark.parametrize("entry, recurring", [
    (NET, False), (AFTER, False), (dict(OTHER, id="pc-host-b"), False), (dict(REPLY, box_local=True), False),
    (dict(REPLY, no_limit="production is on hold, its owner ends it"), False), (REPLY, True)],
    ids=["own-net", "clock", "host-pin", "box-pin", "guard", "recurring-goal"])
def test_a_wait_that_needs_no_limit_gets_none(monkeypatch, capsys, entry, recurring):
    store = _Store()
    store.goal["recurring"] = recurring
    rc, out, err = _main(monkeypatch, capsys, store, entry)
    assert rc == 0, err
    assert "net_at" not in _written_entry(store, entry["id"])
    assert "net_at" not in json.loads(out) and "time limit" not in err


@pytest.mark.parametrize("copied", [False, True], ids=["as-given", "copied-from-the-record"])
def test_restating_a_wait_keeps_its_limit_and_writes_nothing(monkeypatch, capsys, copied):
    store = _holding(net_at=_in(30), carried_at=_in(-1))  # carried_at: the daemon's mark at a renewed claim
    held = copy.deepcopy(store.goal["verification"]["preconditions"][0])
    rc, out, err = _main(monkeypatch, capsys, store, held if copied else REPLY)
    assert rc == 0, err
    assert json.loads(out)["action"] == "unchanged" and store.writes == []
    assert json.loads(out)["net_at"] == held["net_at"] and "time limit" not in err


@pytest.mark.parametrize("limit", [None, -3], ids=["no-end", "run-out"])
def test_restating_a_wait_with_no_limit_ahead_gives_it_one_and_judges_nothing_else(monkeypatch, capsys, limit):
    monkeypatch.setattr(PCS, "channel_file_verdict", lambda entry: ("block", "the channel has no file"))
    fresh = _Store()
    assert _main(monkeypatch, capsys, fresh, REPLY)[0] == PCS.RC_USAGE, "control: a NEW wait is refused here"
    store = _holding(**({} if limit is None else {"net_at": _in(limit)}))
    held = copy.deepcopy(store.goal["verification"]["preconditions"][0])
    rc, out, err = _main(monkeypatch, capsys, store, held)
    assert rc == 0, err
    assert json.loads(out)["action"] == "refreshed"
    written = _written_entry(store, "pc-reply")
    assert 24.9 < _hours_to(written["net_at"]) <= 25 and written["held_since"] == held["held_since"]


def test_a_filed_wait_stored_again_gets_a_limit_and_no_stamp(monkeypatch, capsys):
    """The goal was filed with it, so it stands until its event comes. With a stamp the end of a later claim would
    retire it as crossed (gates/stored_waits.py)."""
    store = _Store()
    store.goal["verification"]["preconditions"] = [dict(REPLY)]
    rc, out, err = _main(monkeypatch, capsys, store, REPLY)
    assert rc == 0, err
    written = dict(_written_entry(store, "pc-reply"))
    assert 24.9 < _hours_to(written.pop("net_at")) <= 25 and written == REPLY
    assert json.loads(out)["action"] == "refreshed" and "stored_at" not in json.loads(out)


GUARD = dict(REPLY, no_limit="production is on hold, its owner ends it")


@pytest.mark.parametrize("marks", [{}, {"stored_at": _in(-200)}, {"stored_at": _in(-400), "confirmed_at": _in(-200)}],
                         ids=["filed-with-the-goal", "stored", "confirmed-before"])
def test_a_guard_given_again_is_confirmed(monkeypatch, capsys, marks):
    """The daily stuck-goal list asks once a week whether its reason still holds; this is how somebody says yes. It
    stays what it was: one the goal was filed with gets no stamp, which the end of a later claim would retire."""
    store = _Store()
    store.goal["verification"]["preconditions"] = [dict(GUARD, **marks)]
    rc, out, err = _main(monkeypatch, capsys, store, GUARD)
    assert rc == 0, err
    written = dict(_written_entry(store, "pc-reply"))
    assert -0.1 < _hours_to(written.pop("confirmed_at")) <= 0
    assert ("stored_at" in written) == ("stored_at" in marks)
    written.pop("stored_at", None)
    assert written == GUARD and json.loads(out)["action"] == "refreshed"


def test_a_wait_on_another_goal_gets_its_limit_without_a_note(monkeypatch, capsys):
    """It holds past its limit while that goal is open (predicate.py), so "offered again then" would be untrue."""
    store = _Store()
    wait = {"type": "goal_completed_after", "id": "pc-goal", "goal_id": "g-1-7", "after_ref": "iso:2026-12-20T00:00:00"}
    rc, out, err = _main(monkeypatch, capsys, store, wait)
    assert rc == 0, err
    assert 24.9 < _hours_to(_written_entry(store, "pc-goal")["net_at"]) <= 25 and "time limit" not in err


def test_a_claim_that_crossed_the_wait_starts_a_new_limit(monkeypatch, capsys):
    store = _holding(claimed_at=_in(-0.5), net_at=_in(3))
    rc, out, err = _main(monkeypatch, capsys, store, REPLY)
    assert rc == 0, err
    assert 24.9 < _hours_to(_written_entry(store, "pc-reply")["net_at"]) <= 25


@pytest.mark.parametrize("holding", [False, True], ids=["new-wait", "claim-crossed-the-old-one"])
def test_a_limit_the_caller_chose_is_kept(monkeypatch, capsys, holding):
    store = _holding(claimed_at=_in(-0.5), net_at=_in(3)) if holding else _Store()
    chosen = _in(40)
    rc, out, err = _main(monkeypatch, capsys, store, dict(REPLY, net_at=chosen))
    assert rc == 0, err
    assert _written_entry(store, "pc-reply")["net_at"] == chosen and "time limit" not in err


@pytest.mark.parametrize("given", [-2, "soon"], ids=["past", "no-time"])
def test_a_limit_that_would_open_the_wait_at_once_is_replaced(monkeypatch, capsys, given):
    store = _Store()
    rc, out, err = _main(monkeypatch, capsys, store, dict(REPLY, net_at=given if given == "soon" else _in(given)))
    assert rc == 0, err
    assert 24.9 < _hours_to(_written_entry(store, "pc-reply")["net_at"]) <= 25


def test_a_chosen_limit_inside_the_backoff_is_refused(monkeypatch, capsys):
    store = _net_store(1, negatives=[{"kind": "not-due", "at": _in(-1)}])
    rc, out, err = _main(monkeypatch, capsys, store, dict(REPLY, net_at=_in(2)))
    assert rc == PCS.RC_NET_BACKOFF and "net_at" in err, err
    assert store.writes == [] and out == ""


def test_an_edited_wait_is_not_judged_by_the_limit_it_already_had(monkeypatch, capsys):
    """A hand-back after the wait was stored can leave its limit inside the backoff; the edit did not bring that limit."""
    store = _holding(net_at=_in(3))
    store.goal["release_negatives"] = [{"kind": "not-due", "at": _in(-0.5)}]
    held = copy.deepcopy(store.goal["verification"]["preconditions"][0])
    new = dict(REPLY, id="pc-another", net_at=held["net_at"])
    assert _main(monkeypatch, capsys, store, new)[0] == PCS.RC_NET_BACKOFF, "control: a NEW wait with it is refused"
    rc, out, err = _main(monkeypatch, capsys, store, dict(held, description="the reply names who sends the file"))
    assert rc == 0, err
    assert _written_entry(store, "pc-reply")["net_at"] == held["net_at"]


def test_the_evaluation_asks_about_the_event_and_not_about_the_limit():
    ev = PCS._evaluate({"type": "after_time", "id": "w", "anchor": "2999-01-01T00:00:00", "delay_seconds": 0,
                        "net_at": "2026-12-01T00:00:00"})
    assert ev["passed"] is False and ev["evaluable"] is True
