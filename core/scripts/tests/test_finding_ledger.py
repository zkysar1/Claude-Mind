"""finding_ledger contract pins ().

The ledger lets iteration-open print a standing finding as ONE `UNCHANGED` line. Its
failure mode is not a crash (every fault is swallowed by the caller and degrades to the
old behaviour): it is a CHANGED finding rendered as unchanged, because that is the one
error that removes a decision from the reader. Every pin here targets that class:

  * the fingerprint is VALUE-sensitive and ORDER-insensitive, so a different member
    behind an equal count differs and a reshuffled list does not;
  * exactly the declared volatile keys are dropped, at every depth, and nothing else;
  * a finding with no fingerprint, a changed one, and one past the bound are never
    collapsed;
  * a disposition attaches only to what the last entry printed, and needs a reason;
  * the file is written whole and atomically, and a bad file is NAMED, not read as empty.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_finding_ledger.py -q
"""
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import finding_ledger as fl  # noqa: E402

NOW = datetime(2026, 11, 4, 14, 0, 0)


def _stamp(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).strftime(fl._TS_FMT)


def _finding(fp="f1", key=("s", "n"), detail="candidate_count=2"):
    f = {"stage": key[0], "name": key[1], "detail": detail}
    if fp is not None:
        f["fp"] = fp
    return f


def _doc(fp="f1", hours_ago=1.0, reason="owned by g-9-9"):
    return {"schema": fl.SCHEMA_VERSION,
            "last_run": {"checked_at": _stamp(hours_ago), "findings": {}},
            "dispositions": {"s/n": {"fp": fp, "disposed_at": _stamp(hours_ago),
                                     "reason": reason, "detail": "candidate_count=2"}}}


# --- the fingerprint ---------------------------------------------------------

def test_a_payload_has_one_pinned_fingerprint():
    """A pinned LITERAL, not just self-equality: a change to the canonical form
    silently invalidates every recorded disposition at the next entry, and nothing
    else would notice. Changing it is allowed -- by changing this literal on purpose."""
    payload = {"candidates": [{"goal_id": "g-1-1"}], "candidate_count": 1}
    assert fl.payload_fingerprint(payload) == "57623f21364adf31"
    assert fl.payload_fingerprint(dict(payload)) == "57623f21364adf31"


def test_a_different_member_behind_an_equal_count_changes_the_fingerprint():
    """THE case a count-only detail line (`candidate_count=1`) cannot tell apart, and
    the reason the fingerprint covers the payload rather than the count."""
    one = {"candidates": [{"goal_id": "g-1-1"}], "candidate_count": 1}
    other = {"candidates": [{"goal_id": "g-2-2"}], "candidate_count": 1}
    assert fl.payload_fingerprint(one) != fl.payload_fingerprint(other)
    assert fl.payload_fingerprint(other) == "5633efbfee94c386"


def test_list_order_does_not_matter_but_list_content_does():
    a = {"candidates": [{"goal_id": "g-1"}, {"goal_id": "g-2"}]}
    reordered = {"candidates": [{"goal_id": "g-2"}, {"goal_id": "g-1"}]}
    fewer = {"candidates": [{"goal_id": "g-1"}]}
    assert fl.payload_fingerprint(a) == fl.payload_fingerprint(reordered)
    assert fl.payload_fingerprint(a) != fl.payload_fingerprint(fewer)


def test_volatile_keys_are_dropped_at_every_depth_and_nothing_else():
    a = {"checked_at": "t1", "n": 1,
         "candidates": [{"goal_id": "g-1", "age_hours": 3.0, "inner": {"ts": 1}}]}
    b = {"checked_at": "t2", "n": 1,
         "candidates": [{"goal_id": "g-1", "age_hours": 99.0, "inner": {"ts": 2}}]}
    assert fl.payload_fingerprint(a) == fl.payload_fingerprint(b)
    moved = dict(b, n=2)
    assert fl.payload_fingerprint(a) != fl.payload_fingerprint(moved), \
        "a key that is not volatile must still move the fingerprint"


def test_the_measured_age_names_are_volatile_by_default():
    """The names probe passes found growing with the clock on an unchanged lane. Dropping
    one of them from VOLATILE_KEYS silently returns that lane to printing in full at every
    entry."""
    for name in ("age_hours", "age_h", "claim_age_h", "oldest_claim_age_h", "open_hours",
                 "post_age_hours"):
        assert name in fl.VOLATILE_KEYS, name


def test_ignore_drops_exactly_the_named_keys():
    base = {"candidates": ["g-1"], "scanned": 4270}
    grown = {"candidates": ["g-1"], "scanned": 4271}
    changed = {"candidates": ["g-2"], "scanned": 4270}
    assert fl.payload_fingerprint(base) != fl.payload_fingerprint(grown)
    assert fl.payload_fingerprint(base, ignore=("scanned",)) == \
        fl.payload_fingerprint(grown, ignore=("scanned",))
    assert fl.payload_fingerprint(base, ignore=("scanned",)) != \
        fl.payload_fingerprint(changed, ignore=("scanned",)), \
        "ignoring a scope counter must not blind the fingerprint to the members"


def test_a_payload_that_cannot_be_serialised_plainly_still_fingerprints():
    """`default=str` is deliberate: an odd value must cost stability, never raise."""
    assert len(fl.payload_fingerprint({"when": datetime(2026, 1, 1), "s": {1, 2}})) == 16


# --- keys --------------------------------------------------------------------

def test_a_lane_fingerprint_narrows_by_the_view_and_then_drops_the_ignored_keys():
    payload = {"verdict": "x", "working_set": [1, 2, 3], "scan": 10}
    assert fl.lane_fingerprint({}, payload) == fl.payload_fingerprint(payload), \
        "a lane with neither hook is fingerprinted whole"
    lane = {"fp_view": lambda p: {"verdict": p["verdict"], "scan": p["scan"]},
            "fp_ignore": ("scan",)}
    assert fl.lane_fingerprint(lane, payload) == fl.lane_fingerprint(
        lane, dict(payload, working_set=[9], scan=11)), "outside the view, or ignored: not the finding"
    assert fl.lane_fingerprint(lane, payload) != fl.lane_fingerprint(lane, dict(payload, verdict="y"))


def test_a_lane_that_opts_out_is_never_fingerprinted_whatever_else_it_declares():
    payload = {"verdict": "x"}
    assert fl.lane_fingerprint({"fp_off": "flags can mandate an action"}, payload) is None
    assert fl.lane_fingerprint({"fp_off": "reason", "fp_view": lambda p: p, "fp_ignore": ("a",)},
                               payload) is None
    assert fl.lane_fingerprint({"fp_off": ""}, payload) == fl.payload_fingerprint(payload), \
        "an empty reason is not an opt-out: the choice has to be said"


def test_the_key_is_what_iteration_open_prints():
    assert fl.finding_key({"stage": "always-run-battery", "name": "handoff-aging-check"}) \
        == "always-run-battery/handoff-aging-check"


def test_two_findings_under_one_key_fold_and_a_missing_fingerprint_poisons_the_fold():
    folded = fl.key_fingerprints([_finding("a"), _finding("b")])
    assert folded["s/n"] and folded["s/n"] not in ("a", "b")
    assert fl.key_fingerprints([_finding("b"), _finding("a")]) == folded, "order-free"
    assert fl.key_fingerprints([_finding("a"), _finding(None)]) == {"s/n": None}


# --- classification: when a finding may collapse -----------------------------

def _state(finding, doc, max_age_h=24.0):
    return fl.classify([finding], doc, now=NOW, max_age_h=max_age_h)[0]


def test_a_finding_matching_a_recent_disposition_is_unchanged_and_carries_its_reason():
    got = _state(_finding("f1"), _doc("f1", hours_ago=2.0))
    assert got["state"] == "unchanged"
    assert got["reason"] == "owned by g-9-9" and got["age_h"] == 2.0


def test_a_changed_fingerprint_is_changed_and_remembers_what_it_was_dispositioned_as():
    got = _state(_finding("f2"), _doc("f1"))
    assert got["state"] == "changed" and got["reason"] == "owned by g-9-9"


def test_a_record_past_the_bound_is_expired_not_unchanged():
    assert _state(_finding("f1"), _doc("f1", hours_ago=25.0))["state"] == "expired"
    assert _state(_finding("f1"), _doc("f1", hours_ago=25.0), max_age_h=48.0)["state"] == "unchanged"


@pytest.mark.parametrize("stamp", ["not-a-time", "", None, "2026-11-04T15:30:00"])
def test_an_unreadable_or_future_stamp_falls_toward_printing(stamp):
    doc = _doc("f1")
    doc["dispositions"]["s/n"]["disposed_at"] = stamp          # 15:30 is AFTER NOW (14:00)
    assert _state(_finding("f1"), doc)["state"] == "expired"


def test_no_record_is_new_and_no_fingerprint_is_never_collapsed():
    assert _state(_finding("f1"), {"dispositions": {}})["state"] == "new"
    assert _state(_finding(None), _doc("f1"))["state"] == "no-fp", \
        "a finding the battery could not fingerprint prints in full, whatever the ledger holds"


def test_a_record_with_no_fingerprint_cannot_match_anything():
    doc = _doc("f1")
    doc["dispositions"]["s/n"]["fp"] = ""
    assert _state(_finding("f1"), doc)["state"] == "new"


def test_the_bound_comes_from_the_environment_and_a_bad_value_cannot_turn_it_off():
    assert fl.max_age_hours({}) == 24.0
    assert fl.max_age_hours({fl.MAX_AGE_ENV: "6"}) == 6.0
    for bad in ("abc", "0", "-5", "", "  "):
        assert fl.max_age_hours({fl.MAX_AGE_ENV: bad}) == 24.0, bad


def test_the_collapsed_runs_bound_comes_from_the_environment_and_a_bad_value_cannot_turn_it_off():
    assert fl.max_collapsed_runs({}) == 3
    assert fl.max_collapsed_runs({fl.MAX_RUNS_ENV: "5"}) == 5
    assert fl.max_collapsed_runs({fl.MAX_RUNS_ENV: " 2 "}) == 2
    for bad in ("abc", "0", "-2", "", "  ", "2.5"):
        assert fl.max_collapsed_runs({fl.MAX_RUNS_ENV: bad}) == 3, bad


def test_a_record_collapsed_for_its_whole_allowance_is_expired_with_the_reason_runs():
    """guard-6142: opened after ~3 consecutive iterations even when nothing moved. The
    age bound cannot do this alone -- a busy loop spends three entries in minutes."""
    def at(n):
        doc = _doc("f1", hours_ago=2.0)
        doc["dispositions"]["s/n"]["collapsed"] = n
        return fl.classify([_finding("f1")], doc, now=NOW, max_age_h=24.0, max_runs=3)[0]

    assert at(2)["state"] == "unchanged" and at(2)["collapsed"] == 2 and at(2)["max_runs"] == 3
    spent = at(3)
    assert spent["state"] == "expired" and spent["why"] == "runs" and spent["collapsed"] == 3
    assert at(0)["state"] == "unchanged", "a row never charged is inside the allowance"


def test_the_allowance_defaults_to_the_environment_when_the_caller_passes_none(monkeypatch):
    monkeypatch.setenv(fl.MAX_RUNS_ENV, "1")
    doc = _doc("f1", hours_ago=2.0)
    doc["dispositions"]["s/n"]["collapsed"] = 1
    assert fl.classify([_finding("f1")], doc, now=NOW, max_age_h=24.0)[0]["why"] == "runs"


# --- recording and disposing -------------------------------------------------

def _recorded(findings, at="2026-11-04T13:00:00"):
    doc = fl._empty()
    fl.record_run(doc, findings, at)
    return doc


def test_a_disposition_attaches_to_the_fingerprint_that_was_read_not_a_later_one():
    """The reducer disposes what it READ. If the lane moved between the entry and the
    disposition, the NEXT entry must print the moved lane in full."""
    doc = _recorded([_finding("f1")])
    fl.dispose(doc, "s/n", "owned by g-9-9", now=NOW)
    assert _state(_finding("f1"), doc)["state"] == "unchanged"
    assert _state(_finding("f2"), doc)["state"] == "changed"


def test_a_disposition_names_the_entry_its_fingerprint_came_from():
    """So a reader can tell a disposition that attached to the entry they read from one
    that attached to a later entry they never saw."""
    doc = _recorded([_finding("f1")], at="2026-11-04T13:00:00")
    row = fl.dispose(doc, "s/n", "owned", now=NOW)
    assert row["entry"] == "2026-11-04T13:00:00" and doc["dispositions"]["s/n"] == row


def test_dispose_refuses_a_key_the_last_entry_did_not_print():
    doc = _recorded([_finding("f1")])
    with pytest.raises(KeyError):
        fl.dispose(doc, "s/typed-from-memory", "because")
    assert doc["dispositions"] == {}, "a refused disposition must leave no trace"


def test_dispose_refuses_a_finding_that_had_no_fingerprint():
    doc = _recorded([_finding(None)])
    assert doc["last_run"]["findings"] == {}
    with pytest.raises(KeyError):
        fl.dispose(doc, "s/n", "because")


@pytest.mark.parametrize("reason", ["", "   ", None, "\n\t"])
def test_dispose_needs_a_reason_because_the_reason_is_what_the_next_entry_shows(reason):
    doc = _recorded([_finding("f1")])
    with pytest.raises(ValueError):
        fl.dispose(doc, "s/n", reason)
    assert doc["dispositions"] == {}


def test_dispose_collapses_whitespace_and_bounds_the_reason():
    doc = _recorded([_finding("f1")])
    row = fl.dispose(doc, "s/n", "line one\n\n  line   two " + "x" * 1000, now=NOW)
    assert "\n" not in row["reason"] and "  " not in row["reason"]
    assert row["reason"].startswith("line one line two x")
    assert len(row["reason"]) <= fl._REASON_MAX


@pytest.mark.parametrize("typed, want", [
    ("s/lane", "s/lane"),
    ("lane", "s/lane"),                             # without the stage
    ("x/lane", "s/lane"),                           # under another stage
    ("▸ s/lane: detail", "s/lane"),                 # a row pasted whole
    ("s/lane-2", "s/lane-2"),
    ("▸ s/lane-2: detail", "s/lane-2"),             # not s/lane, which it also holds
    ("twin", None),                                 # two stages have it
    ("s/lane and s/lane-2", None),
    ("x/twin", None),
    ("s/lanes", None), ("s/lan", None), ("lanes", None), ("", None), ("s/", None),
])
def test_a_typed_name_stands_for_a_printed_one_only_for_certain(typed, want):
    assert fl.meant(typed, ["s/lane", "s/lane-2", "s/twin", "t/twin"]) == want


def test_a_fresh_disposition_restarts_the_collapsed_count():
    doc = _recorded([_finding("f1")])
    assert fl.dispose(doc, "s/n", "owned", now=NOW)["collapsed"] == 0
    doc["dispositions"]["s/n"]["collapsed"] = 3                   # spent
    again = fl.dispose(doc, "s/n", "re-read; still owned", now=NOW)
    assert again["collapsed"] == 0 and doc["dispositions"]["s/n"]["collapsed"] == 0


def test_record_run_charges_one_collapsed_run_per_key_however_many_findings_share_it():
    findings = [_finding("f1", detail="first"), _finding("f1", detail="second")]   # one key
    doc = _doc(fl.key_fingerprints(findings)["s/n"], hours_ago=1.0)
    states = fl.classify(findings, doc, now=NOW, max_age_h=24.0, max_runs=3)
    assert [s["state"] for s in states] == ["unchanged", "unchanged"]
    fl.record_run(doc, findings, _stamp(0.0), states=states)
    assert doc["dispositions"]["s/n"]["collapsed"] == 1, "one entry spent, not one per finding"


def test_record_run_charges_only_a_row_that_was_printed_collapsed():
    f_same = [_finding("f1")]
    for label, findings in (("moved", [_finding("f2")]), ("no fingerprint", [_finding(None)])):
        doc = _doc("f1", hours_ago=1.0)
        st = fl.classify(findings, doc, now=NOW, max_age_h=24.0, max_runs=3)
        fl.record_run(doc, findings, _stamp(0.0), states=st)
        assert doc["dispositions"]["s/n"].get("collapsed", 0) == 0, label

    doc = _doc("f1", hours_ago=1.0)
    fl.record_run(doc, f_same, _stamp(0.0))                       # no verdicts supplied: nothing to charge
    assert doc["dispositions"]["s/n"].get("collapsed", 0) == 0

    doc["dispositions"]["s/n"]["collapsed"] = 3                   # a spent row printed in full
    st = fl.classify(f_same, doc, now=NOW, max_age_h=24.0, max_runs=3)
    assert st[0]["state"] == "expired"
    fl.record_run(doc, f_same, _stamp(0.0), states=st)
    assert doc["dispositions"]["s/n"]["collapsed"] == 3


@pytest.mark.parametrize("junk", ["3", -1, None, 2.5, [], {}])
def test_an_unreadable_counter_reads_as_zero_and_the_next_charge_repairs_it(junk):
    """Self-healing and bounded: the age bound is untouched, so the worst a mangled counter
    can do is grant one extra allowance. It never raises, which would take the whole ledger
    (and with it every collapse) down to the fail-open path."""
    doc = _doc("f1", hours_ago=1.0)
    doc["dispositions"]["s/n"]["collapsed"] = junk
    findings = [_finding("f1")]
    states = fl.classify(findings, doc, now=NOW, max_age_h=24.0, max_runs=3)
    assert states[0]["state"] == "unchanged" and states[0]["collapsed"] == 0
    fl.record_run(doc, findings, _stamp(0.0), states=states)
    assert doc["dispositions"]["s/n"]["collapsed"] == 1


def test_record_run_keeps_only_fingerprinted_findings_and_prunes_old_dispositions():
    doc = _doc("f1", hours_ago=8 * 24.0)                      # past the 7-day prune
    doc["dispositions"]["s/keep"] = {"fp": "k", "disposed_at": _stamp(2.0), "reason": "r",
                                     "detail": ""}
    fl.record_run(doc, [_finding("f9", key=("s", "n9")), _finding(None, key=("s", "bare"))],
                  _stamp(0.0), others=["s/blind", "s/n9"])
    assert set(doc["last_run"]["findings"]) == {"s/n9"}
    assert doc["last_run"]["no_record"] == ["s/bare", "s/blind"], "each printed name once, n9 as a finding"
    assert set(doc["dispositions"]) == {"s/keep"}, "the 8-day-old row goes, the 2-hour row stays"


# --- where the ledger lives --------------------------------------------------

def test_the_ledger_is_off_under_pytest_unless_a_test_opts_in_with_a_path():
    """A test must never write a live agent's ledger (precedent: the PYTEST_CURRENT_TEST
    refusal in the daemon spawn chokepoints)."""
    assert fl.ledger_path({"PYTEST_CURRENT_TEST": "x", "MIND_AGENT": "alpha"}) is None
    opted = fl.ledger_path({fl.LEDGER_ENV: "/tmp/x/l.json", "PYTEST_CURRENT_TEST": "x"})
    assert opted == Path("/tmp/x/l.json")


@pytest.mark.parametrize("value", ["", "off", "OFF", "none", " None "])
def test_an_explicit_off_wins_over_a_bound_agent(value):
    assert fl.ledger_path({fl.LEDGER_ENV: value, "MIND_AGENT": "alpha"}) is None


def test_no_bound_agent_means_no_ledger_and_a_bound_one_means_its_state_dir():
    assert fl.ledger_path({"MIND_AGENT": ""}) is None
    assert fl.ledger_path({}) is None
    live = fl.ledger_path({"MIND_AGENT": "alpha"})
    assert live.name == fl.LEDGER_FILENAME and live.parent.name == "session"


# --- the file ----------------------------------------------------------------

def test_a_missing_or_empty_file_is_an_empty_ledger_with_no_problem(tmp_path):
    for body in (None, "", "  \n"):
        p = tmp_path / "l.json"
        if body is not None:
            p.write_text(body, encoding="utf-8")
        doc, problem = fl.load(p)
        assert problem is None and doc["dispositions"] == {}


@pytest.mark.parametrize("body,needle", [
    ("{not json", "unparseable"),
    ("[1, 2]", "unknown shape"),
    (json.dumps({"schema": 99, "dispositions": {}}), "unknown shape"),
    (json.dumps({"schema": 1, "dispositions": []}), "unknown shape"),
])
def test_a_bad_file_is_named_not_read_as_empty(tmp_path, body, needle):
    """An unreadable ledger must come back WITH a sentence, so the caller can say it
    out loud -- a broken ledger is never to be mistaken for a clean one."""
    p = tmp_path / "l.json"
    p.write_text(body, encoding="utf-8")
    doc, problem = fl.load(p)
    assert problem and needle in problem
    assert doc["dispositions"] == {}


def test_a_ledger_missing_its_last_run_block_is_repaired_not_rejected(tmp_path):
    p = tmp_path / "l.json"
    p.write_text(json.dumps({"schema": 1, "dispositions": {}}), encoding="utf-8")
    doc, problem = fl.load(p)
    assert problem is None and doc["last_run"]["findings"] == {}


def test_save_round_trips_and_leaves_no_temp_residue(tmp_path):
    p = tmp_path / "l.json"
    doc = _recorded([_finding("f1")])
    fl.dispose(doc, "s/n", "owned", now=NOW)
    fl.save(p, doc)
    again, problem = fl.load(p)
    assert problem is None and again == doc
    assert os.listdir(tmp_path) == ["l.json"]


def test_a_failed_save_keeps_the_previous_document_and_leaves_no_residue(tmp_path):
    p = tmp_path / "l.json"
    good = _recorded([_finding("f1")])
    fl.save(p, good)
    before = p.read_bytes()
    bad = fl._empty()
    bad["dispositions"] = {"s/n": object()}                   # json.dump raises mid-write
    with pytest.raises(TypeError):
        fl.save(p, bad)
    assert p.read_bytes() == before, "a reader must never see half a document"
    assert os.listdir(tmp_path) == ["l.json"]
