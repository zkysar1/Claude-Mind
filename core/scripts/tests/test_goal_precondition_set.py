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


def _main(monkeypatch, capsys, store, entry, *flags, passed=False, evaluable=True):
    monkeypatch.setattr(PCS._gfa, "_run", store.run)
    monkeypatch.setattr(PCS, "_evaluate",
                        lambda e: {"passed": passed, "evaluable": evaluable, "reason": "stubbed"})
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(json.dumps(entry)))
    try:
        rc = PCS.main(["--source", "world", "g-1-01", "--entry-stdin", *flags])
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
    assert sent["preconditions"] == [NEW, OTHER]
    res = json.loads(out)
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

def test_the_wrapper_refuses_a_call_with_no_goal_id():
    proc = subprocess.run(bash_cmd(WRAPPER, "--entry-stdin"), input="{}", capture_output=True,
                          text=True, timeout=120)
    assert proc.returncode == 2, proc.stderr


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
    assert store.writes == [want] and store.goal["verification"] == want
    res = json.loads(out)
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
