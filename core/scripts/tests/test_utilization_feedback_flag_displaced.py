""": utilization-feedback.py must land the review flag on an id that a merge re-identified another record off.

THE DEFECT. g-306-747 made the utilization INCREMENT of such an id land on the record that holds it:
the script answers the daemon's 409 displaced_id_unasserted once, with the holder's content key. The
write that follows an increment did not. When times_inferred_unknown crosses unknown_threshold the
script sets auto_flagged_for_review through POST /v1/store/set-field, a route that carries the same
refusal and that the script never answered, so the counter reached the threshold on the holder and
the flag never flipped there; the only trace was one update-field failed line per id.

THE FIX IS THE SAME REACTIVE RETRY. The plain write goes first. Only a 409 displaced_id_unasserted
that names its holder is answered, once, with expect_key=<that holder's content key> read out of the
refusal's own text, and the answer must echo that the compare ran (guard-5505). Each outcome is
counted in the close's ONE summary line, beside the increments.

WHAT THESE PIN, with the daemon faked one level below the client (at rt_call), so that
_rt.store_set_field's own query building is under test too. The real daemon's wording and effect are
pinned in mind_api/tests/test_utilization_feedback_displaced_daemon.py.
"""

import importlib.util
import json
import sys
import urllib.parse
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _rt  # noqa: E402

RB = "reasoning-bank"
GUARD = "guardrails"
SET_FIELD = "/v1/store/set-field"
INCREMENT = "/v1/store/increment"
FLAG = "auto_flagged_for_review"
COUNTER = "utilization.times_inferred_unknown"
KEY_HOLDER = "a1b2c3d4e5f60718"      # content key of the record that kept the id
KEY_DISPLACED = "9f8e7d6c5b4a3921"   # content key of the record re-id'd off it


@pytest.fixture
def ufb():
    """utilization-feedback.py is hyphenated, so import it by path. A fresh module per test: the
    per-close tally is module state, and no test may inherit another's."""
    spec = importlib.util.spec_from_file_location(
        "ufb_flag_displaced_under_test", SCRIPTS / "utilization-feedback.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _daemon_error(status, code, detail, route=SET_FIELD):
    return _rt.RtError("daemon HTTP %d for POST %s" % (status, route),
                       status=status, body=json.dumps({"error": code, "detail": detail}))


def _unasserted_refusal(rec_id, what, holder_key, displaced_id):
    """store.py _identity_refusal's text for a write that sent no key. what is the write being
    refused: the field name for set-field, 'an increment of <field>' for increment."""
    held = "%s (key %s, created 2026-01-01T00:00:00)" % (rec_id, holder_key)
    others = "%s (key %s, created 2026-01-01T00:00:01)" % (displaced_id, KEY_DISPLACED)
    return ("Refusing to write %s on %s: %s names more than one record: it holds "
            "%s, and a concurrent-allocation collision re-id'd %s off it. A write by id alone "
            "cannot say which you mean, and a citation of %s written before that merge refers to "
            "one of the others. NOTHING WAS WRITTEN. Re-issue against the id of the record you "
            "mean, or pass expect_key=<its key> to confirm which record %s names."
            % (what, rec_id, rec_id, held, others, rec_id, rec_id))


class FakeDaemon:
    """POST /v1/store/set-field and /v1/store/increment as mind_api/src/endpoints/store.py answers
    them (g-115-11557, g-115-15964)."""

    def __init__(self):
        self.echo_precondition = True     # False = a daemon that ignores expect_key (guard-5505)
        self.echo_override = None         # f(expect_key) -> a replacement for the precondition echo
        self.records = {}                 # (store, id) -> what the daemon holds under that id
        self.fail = {}                    # (store, id) -> an exception to raise on any call
        self.calls = []                   # the parsed query of every call, with its route
        self.flags = {}                   # (store, id) -> the value set on the review flag
        self.counters = {}                # (store, id, field) -> n

    def add(self, rec_id, store=RB, displaced=()):
        self.records[(store, rec_id)] = {
            "key": KEY_HOLDER, "displaced": list(displaced),
            "refusal_names": KEY_HOLDER,  # the key the refusal text gives as the holder's
            "refusal_text": None}         # a replacement for the whole refusal text

    def flagged(self, rec_id, store=RB):
        """The value the daemon holds on this id's review flag; None when it was never set."""
        return self.flags.get((store, rec_id))

    def keys_sent(self, route=SET_FIELD):
        """The expect_key of each call to the route, in order; None is a plain call."""
        return [c.get("expect_key") for c in self.calls if c["route"] == route]

    def rt_call(self, method, path, query=None, body=None, headers=None):
        assert method == "POST" and path in (SET_FIELD, INCREMENT), (method, path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
        self.calls.append(dict(q, route=path))
        where = (q["store"], q["id"])
        if where in self.fail:
            raise self.fail[where]
        rec = self.records.get(where)
        if rec is None:
            raise _daemon_error(404, "not_found", "id %s not found" % q["id"], path)
        expect = q.get("expect_key")
        if expect is not None and expect != rec["key"]:
            raise _daemon_error(409, "expect_key_mismatch",
                                "%s holds a record with another key than %s" % (q["id"], expect),
                                path)
        if expect is None and rec["displaced"]:
            what = q["field"] if path == SET_FIELD else "an increment of %s" % q["field"]
            raise _daemon_error(
                409, "displaced_id_unasserted",
                rec["refusal_text"] or _unasserted_refusal(
                    q["id"], what, rec["refusal_names"], rec["displaced"][0]), path)
        if path == SET_FIELD:
            self.flags[where] = q["value"]
        else:
            n = self.counters.get(where + (q["field"],), 0)
            self.counters[where + (q["field"],)] = n + 1
        answer = {"ok": True, "record": {"id": q["id"]}}
        if expect is not None and self.echo_precondition:
            answer["precondition"] = (self.echo_override(expect) if self.echo_override
                                      else {"checked": True, "expect_key": expect})
        return json.dumps(answer)


@pytest.fixture
def daemon(ufb, monkeypatch):
    d = FakeDaemon()
    d.add("rb-700", displaced=["rb-701"])    # rb-700 kept the id; rb-701 was re-id'd off it
    d.add("rb-1")                             # an ordinary id
    d.add("guard-700", store=GUARD, displaced=["guard-701"])
    monkeypatch.setattr(ufb._rt, "rt_call", d.rt_call)
    return d


def _summary(ufb, capsys):
    """What the one-per-close report printed to stderr."""
    ufb.report_increment_outcomes()
    return [ln for ln in capsys.readouterr().err.splitlines()
            if ln.startswith("[utilization-feedback]")]


def _flag(ufb, rec_id, item_type="reasoning_bank"):
    ufb.set_supplementary_field(rec_id, item_type, FLAG, "true")


# --------------------------------------------------------------------------
# The reactive retry: what is flagged, what is asserted, and when
# --------------------------------------------------------------------------

def test_a_displaced_id_is_flagged_after_one_plain_call_and_one_asserted_retry(
        ufb, daemon, capsys):
    _flag(ufb, "rb-700")

    assert daemon.flagged("rb-700") == "true", "the flag of a displaced id never landed"
    assert daemon.keys_sent() == [None, KEY_HOLDER], \
        "a plain call first, then ONE call asserting the holder's key"
    (line,) = _summary(ufb, capsys)
    assert "1 displaced id(s) flagged after one asserted retry" in line
    assert "did not land" not in line


def test_a_displaced_guardrail_id_takes_the_same_path(ufb, daemon, capsys):
    _flag(ufb, "guard-700", "guardrail")

    assert daemon.flagged("guard-700", store=GUARD) == "true"
    assert daemon.keys_sent() == [None, KEY_HOLDER]
    assert {c["store"] for c in daemon.calls} == {GUARD}


def test_an_ordinary_id_is_flagged_with_no_assertion_and_no_summary_line(ufb, daemon, capsys):
    _flag(ufb, "rb-1")

    assert daemon.flagged("rb-1") == "true"
    assert daemon.keys_sent() == [None]
    assert _summary(ufb, capsys) == [], "a close where every write landed prints nothing"


# --------------------------------------------------------------------------
# What is NOT answered with a retry, and how each outcome is counted
# --------------------------------------------------------------------------

def test_a_key_the_daemon_refuses_is_counted_and_not_repeated(ufb, daemon, capsys):
    daemon.records[(RB, "rb-700")]["refusal_names"] = KEY_DISPLACED   # the text names another record

    _flag(ufb, "rb-700")

    assert len(daemon.calls) == 2, "one plain call and ONE asserted retry, never a third"
    assert daemon.flagged("rb-700") is None
    (line,) = _summary(ufb, capsys)
    assert "1 of 1 review-flag write(s) did not land" in line
    assert "expect_key_mismatch 1 (e.g. rb-700 %s)" % FLAG in line
    assert "flagged after one asserted retry" not in line


def test_a_refusal_that_names_no_holder_is_counted_and_not_retried(ufb, daemon, capsys):
    daemon.records[(RB, "rb-700")]["refusal_text"] = "refused, in words this client has no parse for"

    _flag(ufb, "rb-700")

    assert len(daemon.calls) == 1, "no holder key to assert: no retry"
    (line,) = _summary(ufb, capsys)
    assert "1 of 1 review-flag write(s) did not land: displaced_id_unasserted 1" in line


@pytest.mark.parametrize("kind,error", [
    ("not_found", _daemon_error(404, "not_found", "id rb-5 not found")),
    ("http_500", _rt.RtError("daemon HTTP 500 for POST /v1/store/set-field",
                             status=500, body="boom")),
    ("unreachable", _rt.RtError("daemon unreachable for POST /v1/store/set-field: refused")),
    ("ValueError", ValueError("unreadable answer")),
])
def test_a_failure_that_is_not_a_displaced_refusal_is_counted_by_its_kind(
        ufb, daemon, capsys, kind, error):
    daemon.add("rb-5")
    daemon.fail[(RB, "rb-5")] = error

    _flag(ufb, "rb-5")

    assert len(daemon.calls) == 1, "only a displaced refusal is answered with a retry"
    (line,) = _summary(ufb, capsys)
    assert "1 of 1 review-flag write(s) did not land: %s 1 (e.g. rb-5 %s)" % (kind, FLAG) in line


def test_an_asserted_answer_without_the_precondition_echo_is_unconfirmed(ufb, daemon, capsys):
    """guard-5505: a daemon that ignores expect_key answers 200 whether or not it compared, so a
    caller that sent a key must require the echo and may not count the write as checked."""
    daemon.echo_precondition = False

    _flag(ufb, "rb-700")

    (line,) = _summary(ufb, capsys)
    assert "unconfirmed 1" in line
    assert "flagged after one asserted retry" not in line


@pytest.mark.parametrize("echo", [
    lambda key: {"checked": True, "expect_key": KEY_DISPLACED},
    lambda key: {"checked": False, "expect_key": key},
    lambda key: {"expect_key": key},
    lambda key: "checked",
], ids=["compared-another-record", "says-not-checked", "no-checked-field", "not-an-object"])
def test_an_echo_that_does_not_say_the_asked_key_was_compared_is_unconfirmed(
        ufb, daemon, capsys, echo):
    """guard-5505 again: the echo is proof only when it says the compare RAN and names the key that
    was asked. An echo that names another record, denies the compare, omits it, or is not an object
    proves nothing about the holder, so the write is not counted as flagged."""
    daemon.echo_override = echo

    _flag(ufb, "rb-700")

    (line,) = _summary(ufb, capsys)
    assert "unconfirmed 1" in line
    assert "flagged after one asserted retry" not in line


# --------------------------------------------------------------------------
# One line per close, for both kinds of write
# --------------------------------------------------------------------------

def test_flag_writes_and_increments_share_one_summary_line_and_none_per_id(
        ufb, daemon, capsys):
    ufb.increment_supplementary("rb-700", "reasoning_bank", "times_inferred_unknown")
    _flag(ufb, "rb-700")
    _flag(ufb, "rb-999")                      # rb-999 is not in the store

    printed_per_id = capsys.readouterr().err
    assert "update-field failed" not in printed_per_id, printed_per_id
    (line,) = _summary(ufb, capsys)
    assert "1 of 2 review-flag write(s) did not land: not_found 1 (e.g. rb-999 %s)" % FLAG in line
    assert "1 displaced id(s) landed after one asserted retry" in line    # the increment
    assert "1 displaced id(s) flagged after one asserted retry" in line   # the flag
    assert "increment(s) did not land" not in line


# --------------------------------------------------------------------------
# The whole script: main() on an inferred session whose unknown counters cross the threshold
# --------------------------------------------------------------------------

def test_main_flags_the_holder_of_a_displaced_id_and_reports_once(
        ufb, daemon, monkeypatch, tmp_path, capsys):
    session = tmp_path / "retrieval-session.json"
    session.write_text(json.dumps({
        "goal_id": "g-test-1", "utilization_pending": True, "tree_nodes_loaded": [],
        "supplementary_items": [{"id": "rb-700", "type": "reasoning_bank"},
                                {"id": "rb-1", "type": "reasoning_bank"}]}), encoding="utf-8")
    monkeypatch.setattr(ufb, "SESSION_PATH", session)
    monkeypatch.setattr(ufb, "infer_feedback",
                        lambda s, confidence=None: (set(), set(), {"rb-700", "rb-1"}, {"n": 2}))
    monkeypatch.setattr(ufb, "_load_unknown_threshold", lambda: 5)
    monkeypatch.setattr(ufb, "_current_inferred_unknown", lambda iid, item_type: 5)
    monkeypatch.setattr(ufb, "update_tree_nodes", lambda *a, **k: (0, 0, 0))
    monkeypatch.setattr(ufb, "_source_reflection_id", lambda *a, **k: None)
    monkeypatch.setattr(ufb, "log_reflection_quality", lambda *a, **k: 0)
    monkeypatch.setattr(ufb, "_flush_experience_spool", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", ["utilization-feedback.py", "--goal", "g-test-1", "--infer"])

    ufb.main()

    assert daemon.flagged("rb-700") == "true", "the displaced holder's flag never flipped"
    assert daemon.flagged("rb-1") == "true"
    assert daemon.keys_sent(INCREMENT) == [None, None, KEY_HOLDER]   # rb-1, then rb-700 twice
    assert daemon.keys_sent(SET_FIELD) == [None, None, KEY_HOLDER]
    err = capsys.readouterr().err
    lines = [ln for ln in err.splitlines() if "asserted retry" in ln]
    assert len(lines) == 1, err
    assert "1 displaced id(s) landed after one asserted retry" in lines[0]
    assert "1 displaced id(s) flagged after one asserted retry" in lines[0]
    assert "update-field failed" not in err
