""": utilization-feedback.py must land an increment on an id that a merge re-identified another record off.

THE DEFECT. When two boxes mint the same id, the cross-box merge re-ids one of the two records and
stamps it displaced_from (g-115-11557). Since g-115-15964 the daemon REFUSES an increment by that id
unless the caller says which record it means (409 displaced_id_unasserted, nothing written). This
script never said, so every counter it credits to such an id stayed frozen, and each refusal
printed a line of its own. Its ids come from a retrieval that returned the record HOLDING the id,
so the holder is the record meant: for this caller the refusal is a false positive. (A citation an
author typed cannot assert; the refusal is the intended outcome for those callers, and they are
left alone.)

THE FIX IS REACTIVE AND THE ORDER IS LOAD-BEARING. The plain increment goes first. Only a 409
displaced_id_unasserted that names its holder is answered, once, with expect_key=<that holder's
content key> read out of the refusal's own text. Asserting FIRST would leave the counter spool lane
that UTILIZATION_COUNTERS_SPOOLED turns on and write the record's embedded counter block, which no
reader consults once a sidecar entry exists (guard-7991, g-115-16178). On a spool box the plain
call is never refused, so the reactive order never asserts there.

WHAT THESE PIN, with the daemon faked one level below the client (at rt_call), so that
_rt.store_increment's own query building is under test too. The real daemon's wording is pinned
against the same parse in mind_api/tests/test_utilization_feedback_displaced_daemon.py.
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
FIELD = "utilization.times_helpful"
KEY_HOLDER = "a1b2c3d4e5f60718"      # content key of the record that kept the id
KEY_DISPLACED = "9f8e7d6c5b4a3921"   # content key of the record re-id'd off it


@pytest.fixture
def ufb():
    """utilization-feedback.py is hyphenated, so import it by path. A fresh module per test: the
    per-close tally is module state, and no test may inherit another's."""
    spec = importlib.util.spec_from_file_location(
        "ufb_displaced_under_test", SCRIPTS / "utilization-feedback.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _daemon_error(status, code, detail):
    return _rt.RtError("daemon HTTP %d for POST /v1/store/increment" % status,
                       status=status, body=json.dumps({"error": code, "detail": detail}))


def _unasserted_refusal(rec_id, holder_key, displaced_id):
    """store.py _identity_refusal's text for an increment that sent no key."""
    held = "%s (key %s, created 2026-01-01T00:00:00)" % (rec_id, holder_key)
    others = "%s (key %s, created 2026-01-01T00:00:01)" % (displaced_id, KEY_DISPLACED)
    return ("Refusing to write an increment of %s on %s: %s names more than one record: it holds "
            "%s, and a concurrent-allocation collision re-id'd %s off it. A write by id alone "
            "cannot say which you mean, and a citation of %s written before that merge refers to "
            "one of the others. NOTHING WAS WRITTEN. Re-issue against the id of the record you "
            "mean, or pass expect_key=<its key> to confirm which record %s names."
            % (FIELD, rec_id, rec_id, held, others, rec_id, rec_id))


class FakeDaemon:
    """POST /v1/store/increment as mind_api/src/endpoints/store.py answers it (,
    g-358-05)."""

    def __init__(self, spooled=False):
        self.spooled = spooled            # UTILIZATION_COUNTERS_SPOOLED on the daemon's side
        self.echo_precondition = True     # False = a daemon that ignores expect_key (guard-5505)
        self.records = {}                 # (store, id) -> what the daemon holds under that id
        self.fail = {}                    # (store, id) -> an exception to raise on any call
        self.calls = []                   # the query of every call the client made, parsed
        self.spool = []                   # (store, id, field) of every spooled increment
        self.counters = {}                # (store, id, field) -> n, written to the content record

    def add(self, rec_id, store=RB, displaced=()):
        self.records[(store, rec_id)] = {
            "key": KEY_HOLDER, "displaced": list(displaced),
            "refusal_names": KEY_HOLDER,  # the key the refusal text gives as the holder's
            "refusal_text": None}         # a replacement for the whole refusal text

    def landed(self, rec_id, store=RB, field=FIELD):
        return self.counters.get((store, rec_id, field), 0)

    def keys_sent(self):
        """The expect_key of each call, in order; None is a plain call."""
        return [c.get("expect_key") for c in self.calls]

    def rt_call(self, method, path, query=None, body=None, headers=None):
        assert (method, path) == ("POST", "/v1/store/increment"), (method, path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
        self.calls.append(q)
        where = (q["store"], q["id"])
        if where in self.fail:
            raise self.fail[where]
        rec = self.records.get(where)
        if rec is None:
            raise _daemon_error(404, "not_found", "id %s not found" % q["id"])
        expect = q.get("expect_key")
        if self.spooled and expect is None:
            # : appended before any read, so it never refuses and credits whoever holds
            # the id
            self.spool.append(where + (q["field"],))
            return json.dumps({"ok": True, "spooled": True})
        if expect is not None and expect != rec["key"]:
            raise _daemon_error(409, "expect_key_mismatch",
                                "%s holds a record with another key than %s" % (q["id"], expect))
        if expect is None and rec["displaced"]:
            raise _daemon_error(
                409, "displaced_id_unasserted",
                rec["refusal_text"] or _unasserted_refusal(
                    q["id"], rec["refusal_names"], rec["displaced"][0]))
        self.counters[where + (q["field"],)] = self.landed(q["id"], q["store"], q["field"]) + 1
        answer = {"ok": True, "record": {"id": q["id"]}}
        if expect is not None and self.echo_precondition:
            answer["precondition"] = {"checked": True, "expect_key": expect}
        return json.dumps(answer)


@pytest.fixture
def daemon(ufb, monkeypatch):
    d = FakeDaemon()
    d.add("rb-700", displaced=["rb-701"])    # rb-700 kept the id; rb-701 was re-id'd off it
    d.add("rb-1")                             # an ordinary id
    d.add("guard-700", store=GUARD, displaced=["guard-701"])
    monkeypatch.setattr(ufb._rt, "rt_call", d.rt_call)
    return d


@pytest.fixture
def spool_daemon(ufb, monkeypatch):
    d = FakeDaemon(spooled=True)
    d.add("rb-700", displaced=["rb-701"])
    monkeypatch.setattr(ufb._rt, "rt_call", d.rt_call)
    return d


def _summary(ufb, capsys):
    """What the one-per-close report printed to stderr."""
    ufb.report_increment_outcomes()
    return [ln for ln in capsys.readouterr().err.splitlines()
            if ln.startswith("[utilization-feedback]")]


# --------------------------------------------------------------------------
# The reactive retry: what lands, what is asserted, and when
# --------------------------------------------------------------------------

def test_a_displaced_id_lands_after_one_plain_call_and_one_asserted_retry(ufb, daemon, capsys):
    ufb.increment_supplementary("rb-700", "reasoning_bank", "times_helpful")

    assert daemon.landed("rb-700") == 1, "the credit of a displaced id never landed"
    assert daemon.landed("rb-701") == 0, "the record re-id'd off the id was credited"
    assert daemon.keys_sent() == [None, KEY_HOLDER], \
        "a plain call first, then ONE call asserting the holder's key"
    (line,) = _summary(ufb, capsys)
    assert "1 displaced id(s) landed after one asserted retry" in line
    assert "did not land" not in line


def test_a_displaced_guardrail_id_takes_the_same_path(ufb, daemon, capsys):
    ufb.increment_supplementary("guard-700", "guardrail", "times_noise")

    assert daemon.landed("guard-700", store=GUARD, field="utilization.times_noise") == 1
    assert daemon.keys_sent() == [None, KEY_HOLDER]
    assert {c["store"] for c in daemon.calls} == {GUARD}


def test_an_ordinary_id_is_never_asserted(ufb, daemon, capsys):
    ufb.increment_supplementary("rb-1", "reasoning_bank", "times_helpful")

    assert daemon.landed("rb-1") == 1
    assert daemon.keys_sent() == [None]
    assert _summary(ufb, capsys) == [], "a close where every increment landed prints nothing"


def test_a_spool_lane_daemon_is_never_asserted_to(ufb, spool_daemon, capsys):
    """guard-7991: an asserted increment skips the spool lane and writes the embedded counter
    block, which no reader consults once a sidecar entry exists. On a spool box the plain call is
    spooled and succeeds, so the reactive retry has nothing to answer and no key may be sent."""
    ufb.increment_supplementary("rb-700", "reasoning_bank", "times_helpful")

    assert spool_daemon.keys_sent() == [None]
    assert spool_daemon.spool == [(RB, "rb-700", FIELD)]
    assert spool_daemon.counters == {}, "a key was sent: the embedded block was written"
    assert _summary(ufb, capsys) == []


# --------------------------------------------------------------------------
# What is NOT answered with a retry, and how each outcome is counted
# --------------------------------------------------------------------------

def test_a_key_the_daemon_refuses_is_counted_and_not_repeated(ufb, daemon, capsys):
    daemon.records[(RB, "rb-700")]["refusal_names"] = KEY_DISPLACED   # the text names another record

    ufb.increment_supplementary("rb-700", "reasoning_bank", "times_helpful")

    assert len(daemon.calls) == 2, "one plain call and ONE asserted retry, never a third"
    assert daemon.landed("rb-700") == 0
    (line,) = _summary(ufb, capsys)
    assert "1 of 1 increment(s) did not land" in line
    assert "expect_key_mismatch 1" in line
    assert "landed after one asserted retry" not in line


def test_a_refusal_that_names_no_holder_is_counted_and_not_retried(ufb, daemon, capsys):
    daemon.records[(RB, "rb-700")]["refusal_text"] = "refused, in words this client has no parse for"

    ufb.increment_supplementary("rb-700", "reasoning_bank", "times_helpful")

    assert len(daemon.calls) == 1, "no holder key to assert: no retry"
    (line,) = _summary(ufb, capsys)
    assert "displaced_id_unasserted 1" in line


@pytest.mark.parametrize("kind,error", [
    ("not_found", _daemon_error(404, "not_found", "id rb-5 not found")),
    ("http_500", _rt.RtError("daemon HTTP 500 for POST /v1/store/increment",
                             status=500, body="boom")),
    ("unreachable", _rt.RtError("daemon unreachable for POST /v1/store/increment: refused")),
    ("ValueError", ValueError("unreadable answer")),
])
def test_a_failure_that_is_not_a_displaced_refusal_is_counted_by_its_kind(
        ufb, daemon, capsys, kind, error):
    daemon.add("rb-5")
    daemon.fail[(RB, "rb-5")] = error

    ufb.increment_supplementary("rb-5", "reasoning_bank", "times_helpful")

    assert len(daemon.calls) == 1, "only a displaced refusal is answered with a retry"
    (line,) = _summary(ufb, capsys)
    assert "1 of 1 increment(s) did not land: %s 1 (e.g. rb-5 %s)" % (kind, FIELD) in line


def test_an_asserted_answer_without_the_precondition_echo_is_unconfirmed(ufb, daemon, capsys):
    """guard-5505: a daemon that ignores expect_key answers 200 whether or not it compared, so a
    caller that sent a key must require the echo and may not count the write as checked."""
    daemon.echo_precondition = False

    ufb.increment_supplementary("rb-700", "reasoning_bank", "times_helpful")

    (line,) = _summary(ufb, capsys)
    assert "unconfirmed 1" in line
    assert "landed after one asserted retry" not in line


# --------------------------------------------------------------------------
# One line per close, not one per id
# --------------------------------------------------------------------------

def test_one_summary_line_per_close_and_none_per_id(ufb, daemon, capsys):
    for n in (702, 704, 706):
        daemon.add("rb-%d" % n, displaced=["rb-%d" % (n + 1)])

    for rid in ("rb-700", "rb-702", "rb-704", "rb-706", "rb-999"):   # rb-999 is not in the store
        ufb.increment_supplementary(rid, "reasoning_bank", "times_helpful")

    printed_per_id = capsys.readouterr().err
    assert "ncrement failed" not in printed_per_id, printed_per_id
    (line,) = _summary(ufb, capsys)
    assert "1 of 5 increment(s) did not land: not_found 1 (e.g. rb-999 %s)" % FIELD in line
    assert "4 displaced id(s) landed after one asserted retry" in line


def test_reporting_resets_the_tally(ufb, daemon, capsys):
    daemon.add("rb-5")
    daemon.fail[(RB, "rb-5")] = _daemon_error(404, "not_found", "id rb-5 not found")
    ufb.increment_supplementary("rb-5", "reasoning_bank", "times_helpful")

    assert len(_summary(ufb, capsys)) == 1
    assert _summary(ufb, capsys) == [], "a second report repeated the first close's counts"


# --------------------------------------------------------------------------
# The whole script: main() on a retrieval session
# --------------------------------------------------------------------------

def test_main_lands_the_displaced_id_and_reports_once(ufb, daemon, monkeypatch, tmp_path, capsys):
    session = tmp_path / "retrieval-session.json"
    session.write_text(json.dumps({
        "goal_id": "g-test-1", "utilization_pending": True, "tree_nodes_loaded": [],
        "supplementary_items": [{"id": "rb-700", "type": "reasoning_bank"},
                                {"id": "rb-1", "type": "reasoning_bank"},
                                {"id": "rb-999", "type": "reasoning_bank"}]}), encoding="utf-8")
    monkeypatch.setattr(ufb, "SESSION_PATH", session)
    monkeypatch.setattr(ufb, "update_tree_nodes", lambda *a, **k: (0, 0, 0))
    monkeypatch.setattr(ufb, "_source_reflection_id", lambda *a, **k: None)
    monkeypatch.setattr(ufb, "log_reflection_quality", lambda *a, **k: 0)
    monkeypatch.setattr(ufb, "_flush_experience_spool", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv",
                        ["utilization-feedback.py", "--goal", "g-test-1", "--all-helpful"])

    ufb.main()

    assert daemon.landed("rb-700") == 1, "the displaced id's credit never landed"
    assert daemon.landed("rb-1") == 1
    assert daemon.landed("rb-999") == 0
    err = capsys.readouterr().err
    lines = [ln for ln in err.splitlines() if "increment(s)" in ln]
    assert len(lines) == 1, err
    assert "1 of 3 increment(s) did not land: not_found 1" in lines[0]
    assert "1 displaced id(s) landed after one asserted retry" in lines[0]
    assert "ncrement failed" not in err
