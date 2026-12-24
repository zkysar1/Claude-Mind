"""test_agent_watchdog_capability_alert.py -- CapabilityAlertProbe (agent-watchdog.py), .

THE CONTRACT. Every Body publishes its box's capability line in its carrier; on
each agent's reducer this probe turns those lines into goals and mail:
  1. POSITIVE CONTROL -- a live box reporting a feature off files ONE goal and
     sends ONE email, on the second consecutive poll and not the first.
  2. An open goal for the (box, feature) pair suppresses both: the goal store
     is the dedup.
  3. The goal closes when the box reports the feature ok, or when the box is
     gone; never on an incomplete read. A recovery is mailed once (the user
     asked for it on 2026-10-30); a box that left is closed without mail.
  4. Unreported (stale or absent caps), not-live and `unknown` readings neither
     advance nor reset a streak; `ok` resets it.
  5. A failed delivery is resent on the next poll; a delivered one is not.
  6. An unreadable queue files and closes nothing.
  7. Pacing, state round-trip, the pytest write refusal, the filing and closing
     shapes through a captured subprocess.run (no test writes production queue
     state, guard-1094), and the rc-4 duplicate retry.
  8. WORK BUDGET -- run_tick abandons a check past its per-probe deadline
     (2026-10-30 09:47Z on alpha's reducer: 3 filings and 2 closes ran past
     60 s). A filed goal's mail row is queued at filing, the mail goes out
     before the closes, and work past its share of the deadline waits a poll.
  9. MAILED SETS -- which open goals were mailed, off and back on, is state. An
     off mail lost to a filing the deadline cut off is sent by the next poll,
     a goal open before the upgrade is not mailed again, and each new episode
     on a box is mailed again once the last one's goal has closed.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import box_capabilities as bc  # noqa: E402
import worker_stall  # noqa: E402


def _load_watchdog():
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_capability_alert", CORE_SCRIPTS / "agent-watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WD = _load_watchdog()
AGENT = "testagent"
OFF = "embedding=off:no-index-no-library;hooks=ok;daemon-env=unknown"
ON = "embedding=ok;hooks=ok;daemon-env=unknown"
COMPLETE = {"read_via": "authoritative", "complete": True, "carrier_read_errors": 0}


class _Ctx:
    def __init__(self, root: Path) -> None:
        self.agent_name = AGENT
        self.project_root_path = root
        self.agent_dir = root / "agents" / AGENT


def _ago(**kw) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%S")


def _row(host, caps=OFF, *, seen_min=2, caps_min=5, agent=AGENT):
    doc = {"sid": "sid-" + host, "agent": agent, "host": host, "ts": _ago(minutes=seen_min)}
    if caps is not None:
        doc["caps"] = caps
        doc["caps_at"] = _ago(minutes=caps_min)
    return {"agent": agent, "sid": doc["sid"], "doc": doc, "read_via": "authoritative"}


def _goal(signal, gid="g-115-80001", status="pending", claimed_by=None):
    return {"id": gid, "status": status, "origin_signal": signal, "claimed_by": claimed_by,
            "_source": "world"}


def _probe(tmp_path, monkeypatch, rows, *, meta=None, open_goals=None, mail_rc=0):
    """A probe with its I/O seams replaced: the carrier read, the queue read,
    the filing, the closing and the mail. Filing and closing update `p.open`
    the way the real queue would, so the dedup is exercised, not assumed."""
    p = WD.CapabilityAlertProbe(_Ctx(tmp_path))
    p.rows, p.meta = list(rows), dict(meta or COMPLETE)
    p.open = {} if open_goals is None else dict(open_goals)
    p.reads, p.filed_calls, p.closed_calls, p.mails = 0, [], [], []
    p.mail_rc = mail_rc

    def enumerate_carriers(root):
        p.reads += 1
        return list(p.rows), dict(p.meta)

    def file_goal(bcm, key, st, status, signal):
        p.filed_calls.append(signal)
        gid = "g-115-%d" % (90000 + len(p.filed_calls))
        p.open[signal] = [_goal(signal, gid)]
        return {"filed": True, "goal_id": gid, "error": None}

    def close_goals(bcm, goals, key, slug, st, why):
        p.closed_calls.append((key, slug, why))
        p.open = {s: g for s, g in p.open.items() if g is not goals}
        return {"attempted": True, "closed": [g["id"] for g in goals], "held": []}

    def mail(subject, message, *, in_reply_to, what_is_new):
        p.mails.append({"subject": subject, "message": message,
                        "in_reply_to": in_reply_to, "what": what_is_new})
        return {"sent": p.mail_rc == 0, "rc": p.mail_rc}

    monkeypatch.setattr(worker_stall, "enumerate_carriers", enumerate_carriers)
    monkeypatch.setattr(bc, "open_capability_goals", lambda agent, w, a: p.open)
    monkeypatch.setattr(WD, "_notify_requested_alert", mail)
    monkeypatch.delenv("AGENT_WATCHDOG_PROBE_DEADLINE_S", raising=False)  # budget = 60 s
    p._file_goal = file_goal
    p._close_goals = close_goals
    return p


def _again(p):
    """Defeat the pacing so the next check() polls."""
    p.last_polled = None
    return p.check()


SIG = bc.signal_for("embedding", AGENT, "box-a")


# --- 1. positive control ---------------------------------------------------------

def test_an_off_box_files_one_goal_and_mails_once_on_the_second_poll(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a")])
    assert p.check() == [], "one poll is not enough: a reading must persist"
    assert (p.filed_calls, p.mails) == ([], [])
    events = _again(p)
    assert [(e.event, e.severity, e.probe) for e in events] == [
        ("capability_off", "critical", "capability-alert")]
    assert p.filed_calls == [SIG]
    assert len(p.mails) == 1
    mail = p.mails[0]
    assert AGENT in mail["subject"]
    for needle in ("box-a", "embedding search", "no index and no encoder library",
                   "g-115-90001", "embedding-index-build.py"):
        assert needle in mail["message"], needle
    assert mail["in_reply_to"] == p.IN_REPLY_TO and "2026-10-30" in mail["in_reply_to"]
    assert "box-a embedding" in mail["what"]
    assert _again(p) == [], "the open goal suppresses a second filing and a second mail"
    assert (len(p.filed_calls), len(p.mails)) == (1, 1)


def test_several_boxes_go_into_one_email(tmp_path, monkeypatch):
    rows = [_row("box-a"), _row("box-b"),
            _row("box-c", "embedding=ok;hooks=off:unset;daemon-env=ok")]
    p = _probe(tmp_path, monkeypatch, rows)
    p.check()
    _again(p)
    assert sorted(p.filed_calls) == sorted([
        SIG, bc.signal_for("embedding", AGENT, "box-b"), bc.signal_for("hooks", AGENT, "box-c")])
    assert len(p.mails) == 1
    msg = p.mails[0]["message"]
    assert "embedding search is OFF on: box-a" in msg and "box-b" in msg
    assert "git hooks is OFF on: box-c (core.hooksPath unset" in msg
    assert "3 box/feature pair(s)" in msg


# --- 2. dedup ----------------------------------------------------------------------

def test_an_open_goal_suppresses_filing_and_mail(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a")], open_goals={SIG: [_goal(SIG)]})
    assert p.check() == [] and _again(p) == [] and _again(p) == []
    assert (p.filed_calls, p.mails) == ([], [])


# --- 3. closing --------------------------------------------------------------------

def _with_a_body(tmp_path):
    """A workspace with the vessel's body verb beside it (body_manners.body_present)."""
    verb = tmp_path / "bin" / "body.sh"
    verb.parent.mkdir()
    verb.write_text("#!/bin/sh\n", encoding="utf-8")
    (tmp_path / "workspace").mkdir()
    return tmp_path / "workspace"


def test_a_mind_with_a_body_files_nothing_into_its_own_queue(tmp_path, monkeypatch):
    """: the goal ranked first in a new resident's queue, and its fix is not the resident's work."""
    p = _probe(_with_a_body(tmp_path), monkeypatch, [_row("box-a")])
    assert [p.check(), _again(p), _again(p)] == [[], [], []], "no goal, no mail, and no event about either"
    assert (p.reads, p.filed_calls, p.mails, p.unsent) == (3, [], [], [])


def test_a_mind_with_a_body_still_closes_a_goal_already_open(tmp_path, monkeypatch):
    p = _probe(_with_a_body(tmp_path), monkeypatch, [_row("box-a", ON)], open_goals={SIG: [_goal(SIG)]})
    p.check()
    assert p.closed_calls == [("embedding", "box-a", "ok")]


def test_a_recovered_box_mails_once_and_closes_its_goal(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a", ON)], open_goals={SIG: [_goal(SIG)]})
    events = p.check()
    assert [e.event for e in events] == ["capability_restored"]
    assert p.closed_calls == [("embedding", "box-a", "ok")] and p.open == {}
    assert len(p.mails) == 1 and "mail sent" in events[0].summary
    mail = p.mails[0]
    assert mail["subject"] == "Feature alert: testagent boxes back on"
    assert "embedding search is back ON on: box-a (goal g-115-80001 closes itself)" in mail["message"]
    assert "Off right now across testagent's boxes: 0 box/feature pair(s)" in mail["message"]
    assert mail["in_reply_to"] == p.IN_REPLY_TO and mail["what"] == "back on: box-a embedding"
    assert _again(p) == [] and len(p.mails) == 1, "one recovery, one mail"


def test_a_recovery_whose_close_is_held_is_mailed_once(tmp_path, monkeypatch):
    """A claimed goal is left to its claimer, so it stays open poll after poll;
    its recovery is mailed once, not once a poll."""
    p = _probe(tmp_path, monkeypatch, [_row("box-a", ON)],
               open_goals={SIG: [_goal(SIG, status="in-progress", claimed_by=AGENT)]})

    def held(bcm, goals, key, slug, st, why):
        p.closed_calls.append((key, slug, why))
        return {"attempted": True, "closed": [],
                "held": ["%s:in-progress/claimed" % g["id"] for g in goals]}

    p._close_goals = held
    for _ in range(4):
        _again(p)
    assert len(p.closed_calls) == 4 and SIG in p.open
    assert len(p.mails) == 1 and "back ON on: box-a" in p.mails[0]["message"]


@pytest.mark.parametrize("rows", [[], [_row("box-a", seen_min=30 * 60, caps_min=30 * 60)]],
                         ids=["no-carrier", "carrier-a-day-old"])
def test_a_gone_box_closes_its_goal(tmp_path, monkeypatch, rows):
    p = _probe(tmp_path, monkeypatch, rows, open_goals={SIG: [_goal(SIG)]})
    p.check()
    assert p.closed_calls == [("embedding", "box-a", "gone")]
    assert p.mails == []


@pytest.mark.parametrize("meta", [
    {"read_via": "local-mirror", "complete": False, "carrier_read_errors": 0},
    {"read_via": "authoritative", "complete": True, "carrier_read_errors": 2},
], ids=["mirror-only", "read-errors"])
def test_an_incomplete_read_closes_nothing_but_still_files(tmp_path, monkeypatch, meta):
    zc = bc.signal_for("embedding", AGENT, "box-b")
    p = _probe(tmp_path, monkeypatch, [_row("box-a", ON), _row("box-b")], meta=meta,
               open_goals={SIG: [_goal(SIG)], bc.signal_for("hooks", AGENT, "box-z"):
                           [_goal(bc.signal_for("hooks", AGENT, "box-z"), "g-115-80002")]})
    p.check()
    _again(p)
    assert p.closed_calls == [], "a box that could not be read has not recovered or left"
    assert p.filed_calls == [zc], "what the partial read saw is still real"
    assert p.mails and not any("back ON" in m["message"] for m in p.mails), \
        "nor is a recovery mailed on a read that could not close it"


def test_a_still_off_box_keeps_its_goal_open(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a")], open_goals={SIG: [_goal(SIG)]})
    p.check()
    assert p.closed_calls == []


# --- 4. streak semantics ------------------------------------------------------------

def test_unreported_and_not_live_readings_never_alert(tmp_path, monkeypatch):
    rows = [_row("box-a", caps_min=4 * 60),          # live, line six refreshes old
            _row("box-b", seen_min=120),             # not live
            _row("box-c", None)]                     # code with no caps yet
    p = _probe(tmp_path, monkeypatch, rows)
    for _ in range(3):
        _again(p)
    assert (p.filed_calls, p.mails, p.streaks) == ([], [], {})


def test_unknown_holds_a_streak_and_ok_resets_it(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a")])
    p.check()
    assert p.streaks == {"box-a|embedding": 1}
    p.rows = [_row("box-a", "embedding=unknown;hooks=ok")]
    _again(p)
    assert p.streaks == {"box-a|embedding": 1}, "unknown neither advances nor resets"
    p.rows = [_row("box-a")]
    _again(p)
    assert p.filed_calls == [SIG], "the second OFF reading files"

    q = _probe(tmp_path, monkeypatch, [_row("box-a")])
    q.check()
    q.rows = [_row("box-a", ON)]
    _again(q)
    q.rows = [_row("box-a")]
    _again(q)
    assert q.filed_calls == [] and q.streaks == {"box-a|embedding": 1}, "ok resets the streak"


# --- 5. delivery -----------------------------------------------------------------------

def test_a_failed_mail_is_resent_and_a_delivered_one_is_not(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a")], mail_rc=6)
    p.check()
    _again(p)
    assert len(p.mails) == 1 and len(p.unsent) == 1
    events = _again(p)
    assert len(p.mails) == 2, "the transport failed, so the next poll resends"
    assert [e.event for e in events] == ["capability_alert_resent"]
    assert "box-a" in p.mails[1]["message"] and p.filed_calls == [SIG]
    p.mail_rc = 0
    _again(p)
    assert len(p.mails) == 3 and p.unsent == []
    assert _again(p) == [] and len(p.mails) == 3


@pytest.mark.parametrize("rc,done", [(0, True), (2, True), (3, True), (4, True), (7, True),
                                     (5, False), (6, False), (None, False)])
def test_which_delivery_outcomes_stop_the_resend(tmp_path, monkeypatch, rc, done):
    p = _probe(tmp_path, monkeypatch, [])
    monkeypatch.setattr(WD, "_notify_requested_alert",
                        lambda *a, **k: {"sent": rc == 0, "rc": rc})
    row = {"host": "box-a", "feature": "embedding", "status": "off:no-index", "goal_id": "g-1"}
    assert p._send(bc, [row], 1)["done"] is done


# --- 6. blind queue --------------------------------------------------------------------

def test_an_unreadable_queue_files_and_closes_nothing(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a"), _row("box-b", ON)])
    monkeypatch.setattr(bc, "open_capability_goals", lambda agent, w, a: None)
    for _ in range(3):
        assert _again(p) == []
    assert (p.filed_calls, p.closed_calls, p.mails) == ([], [], [])


# --- 7. pacing, state, writes ------------------------------------------------------------

def test_a_second_poll_inside_the_interval_reads_nothing(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a")])
    p.check()
    assert p.check() == [] and p.reads == 1


def test_state_round_trips_and_garbage_falls_back_to_empty(tmp_path):
    p = WD.CapabilityAlertProbe(_Ctx(tmp_path))
    p.last_polled, p.streaks = 123.0, {"box-a|embedding": 2}
    p.unsent = [{"host": "box-a", "feature": "embedding", "status": "off:x", "goal_id": "g-1"}]
    q = WD.CapabilityAlertProbe(_Ctx(tmp_path))
    q.from_dict(json.loads(json.dumps(p.to_dict())))
    assert (q.last_polled, q.streaks, q.unsent) == (p.last_polled, p.streaks, p.unsent)
    assert (q.mailed_off, q.mailed_on) == (None, set()), "never seeded stays unseeded"
    p.mailed_off, p.mailed_on = {SIG, "sig-b"}, {SIG}
    q.from_dict(json.loads(json.dumps(p.to_dict())))
    assert (q.mailed_off, q.mailed_on) == ({SIG, "sig-b"}, {SIG})
    q.from_dict({"last_polled": "x", "streaks": ["no"], "unsent": {"no": 1},
                 "mailed_off": "no", "mailed_on": 3})
    assert (q.last_polled, q.streaks, q.unsent) == (None, {}, [])
    assert (q.mailed_off, q.mailed_on) == (None, set())


def test_real_writes_refuse_under_pytest(tmp_path):
    p = WD.CapabilityAlertProbe(_Ctx(tmp_path))
    st = {"host": "box-a", "caps_at": datetime.now(timezone.utc)}
    assert "pytest" in p._file_goal(bc, "embedding", st, "off:no-index", SIG)["error"]
    assert p._close_goals(bc, [_goal(SIG)], "embedding", "box-a", st, "ok")["attempted"] is False


class _Proc:
    def __init__(self, rc=0, out=""):
        self.returncode, self.stdout, self.stderr = rc, out, ""


def test_the_filed_goal_names_the_box_the_fix_and_its_exact_signal(tmp_path, monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw.get("input")))
        return _Proc(0, json.dumps({"id": "g-115-91234"}))

    monkeypatch.setattr(WD.subprocess, "run", run)
    p = WD.CapabilityAlertProbe(_Ctx(tmp_path))
    p.REFUSE_WRITES_UNDER_PYTEST = False
    st = {"host": "box-a", "caps_at": datetime(2026, 10, 30, 3, 0, 0, tzinfo=timezone.utc)}
    res = p._file_goal(bc, "embedding", st, "off:no-index-no-library", SIG)
    assert res == {"filed": True, "goal_id": "g-115-91234", "error": None}
    argv, stdin = calls[0]
    assert argv[1] == "core/scripts/aspirations-add-goal.sh" and argv[2] == WD.ESCALATION_ASP
    assert "--override-duplication" in argv
    body = json.loads(stdin)
    assert body["origin_signal"] == SIG and body["intended_agent"] == AGENT
    assert body["priority"] == "HIGH" and body["category"] == "framework-infrastructure"
    assert body["title"] == ("Investigate: embedding search is off on testagent's box box-a "
                             "(no index and no encoder library)")
    for needle in ("ON box box-a", "2026-10-30T03:00:00Z", "embedding-index-build.py",
                   "box_capabilities.py show", "closes itself", "g-115-13675"):
        assert needle in body["description"], needle


def test_closing_writes_the_note_first_and_leaves_claimed_work_alone(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(WD.subprocess, "run",
                        lambda argv, **kw: calls.append(argv) or _Proc(0))
    p = WD.CapabilityAlertProbe(_Ctx(tmp_path))
    p.REFUSE_WRITES_UNDER_PYTEST = False
    st = {"host": "box-a", "caps_at": datetime.now(timezone.utc)}
    goals = [_goal(SIG, "g-115-1"),
             _goal(SIG, "g-115-2", status="in-progress", claimed_by="testagent")]
    res = p._close_goals(bc, goals, "embedding", "box-a", st, "ok")
    assert res["closed"] == ["g-115-1"] and res["held"] == ["g-115-2:in-progress/claimed"]
    assert [(c[1], c[2], c[3]) for c in calls] == [
        ("core/scripts/aspirations-update-goal.sh", "g-115-1", "outcome_note"),
        ("core/scripts/aspirations-update-goal.sh", "g-115-1", "skip_kind"),
        ("core/scripts/aspirations-update-goal.sh", "g-115-1", "status")]
    assert [c[4] for c in calls[1:]] == ["cleared", "skipped"]
    assert "reports embedding search as ok" in calls[0][4]


def test_a_duplicate_mail_is_retried_once_naming_what_is_new(monkeypatch):
    seen = []
    rcs = iter([4, 0])
    monkeypatch.setattr(WD, "_run_notify_user",
                        lambda argv: seen.append(list(argv)) or {"sent": False, "rc": next(rcs)})
    res = WD._notify_requested_alert("S", "M", in_reply_to="asked", what_is_new="newly off: x")
    assert len(seen) == 2 and res["duplicate_retried"] is True
    assert "--allow-duplicate" not in seen[0], "never on the first attempt"
    assert seen[1][-2:] == ["--allow-duplicate", "newly off: x"]
    for argv in seen:
        assert argv[:2] == ["--category", "reply"]
        assert argv[argv.index("--in-reply-to") + 1] == "asked"

    seen.clear()
    monkeypatch.setattr(WD, "_run_notify_user",
                        lambda argv: seen.append(list(argv)) or {"sent": True, "rc": 0})
    WD._notify_requested_alert("S", "M", in_reply_to="asked", what_is_new="x")
    assert len(seen) == 1


# --- 8. work budget (the 2026-10-30 09:47Z overrun on alpha's reducer) -----------------

def test_a_check_cut_off_before_its_mail_leaves_the_row_for_the_next_poll(tmp_path, monkeypatch):
    """run_tick abandons a check past its deadline and saves the state the check
    left. A goal filed before the cutoff must already have its mail row in that
    state: the next poll finds the goal open, so it files, and mails, nothing new."""
    p = _probe(tmp_path, monkeypatch, [_row("box-a")])
    p.check()

    class Cutoff(BaseException):  # the thread stops here; no handler may absorb it
        pass

    def cut(*a, **k):
        raise Cutoff()

    monkeypatch.setattr(WD, "_notify_requested_alert", cut)
    with pytest.raises(Cutoff):
        _again(p)
    assert p.filed_calls == [SIG]
    q = _probe(tmp_path, monkeypatch, [_row("box-a")], open_goals=p.open)
    q.from_dict(json.loads(json.dumps(p.to_dict())))
    _again(q)
    assert q.filed_calls == [], "the goal is open, so it is not filed again"
    assert len(q.mails) == 1 and "box-a" in q.mails[0]["message"], "and its mail is not lost"


def test_the_mail_goes_out_before_the_closes(tmp_path, monkeypatch):
    sig_b = bc.signal_for("embedding", AGENT, "box-b")
    p = _probe(tmp_path, monkeypatch, [_row("box-a"), _row("box-b")],
               open_goals={sig_b: [_goal(sig_b)]})
    p.check()
    p.rows = [_row("box-a"), _row("box-b", ON)]
    order, mail, close = [], WD._notify_requested_alert, p._close_goals
    monkeypatch.setattr(WD, "_notify_requested_alert",
                        lambda *a, **k: order.append("mail") or mail(*a, **k))
    p._close_goals = lambda *a: order.append("close") or close(*a)
    _again(p)
    assert order == ["mail", "close"], "the closes are the slow part; the mail goes first"
    msg = p.mails[0]["message"]
    assert "embedding search is OFF on: box-a" in msg and "back ON on: box-b" in msg
    assert p.mails[0]["what"] == "newly off: box-a embedding; back on: box-b embedding"


def test_a_mail_that_raises_still_lets_the_closes_run(tmp_path, monkeypatch):
    """guard-7699: with the mail moved ahead of the closes, an exception from it
    must not skip them. The row stays queued, so the next poll resends."""
    sig_b = bc.signal_for("embedding", AGENT, "box-b")
    p = _probe(tmp_path, monkeypatch, [_row("box-a"), _row("box-b")],
               open_goals={sig_b: [_goal(sig_b)]})
    p.check()
    p.rows = [_row("box-a"), _row("box-b", ON)]

    def broken(*a, **k):
        raise KeyError("feature")

    monkeypatch.setattr(WD, "_notify_requested_alert", broken)
    events = _again(p)
    assert p.closed_calls == [("embedding", "box-b", "ok")], "the close still ran"
    assert [(r["kind"], r["host"]) for r in p.unsent] == [("off", "box-a"), ("on", "box-b")], \
        "and both rows wait for the next poll, the recovery too though its goal closed"
    assert [e.event for e in events] == ["capability_off"]


def test_filing_past_its_budget_waits_for_the_next_poll(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row(h) for h in ("box-a", "box-b", "box-c", "box-d")])
    clock = [0.0]
    p._clock = lambda: clock[0]
    file_goal = p._file_goal

    def slow_file(*a):
        clock[0] += 12.0  # a filing took ~10 s on the reducer (2026-10-30)
        return file_goal(*a)

    p._file_goal = slow_file
    p.check()
    events = _again(p)
    # 0.5 x 60 s: filings start at 0, 12 and 24 s; the fourth would start at 36.
    assert len(p.filed_calls) == 3 and events[0].payload["deferred"] == 1
    assert len(p.mails) == 1 and "left to the next poll" in events[0].summary
    events = _again(p)
    assert len(p.filed_calls) == 4 and len(p.mails) == 2
    assert events[0].payload["deferred"] == 0


def test_closing_past_its_budget_waits_for_the_next_poll(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a", ON)], open_goals={SIG: [_goal(SIG)]})
    p.mailed_off, p.mailed_on = {SIG}, {SIG}  # its recovery went out on an earlier poll
    clock = [0.0]
    p._clock = lambda: clock[0]
    read = worker_stall.enumerate_carriers

    def slow_read(root):
        clock[0] += 40.0  # past the close share, 0.6 x 60 s = 36 s
        return read(root)

    monkeypatch.setattr(worker_stall, "enumerate_carriers", slow_read)
    events = p.check()
    assert p.closed_calls == [] and [e.event for e in events] == ["capability_alert_deferred"]
    assert events[0].payload["deferred"] == 1
    monkeypatch.setattr(worker_stall, "enumerate_carriers", read)
    events = _again(p)
    assert p.closed_calls == [("embedding", "box-a", "ok")]
    assert [e.event for e in events] == ["capability_restored"] and p.mails == []


def test_a_recovery_is_mailed_even_when_its_close_waits_a_poll(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a", ON)], open_goals={SIG: [_goal(SIG)]})
    clock = [0.0]
    p._clock = lambda: clock[0]
    read = worker_stall.enumerate_carriers

    def slow_read(root):
        clock[0] += 40.0  # past the close share, 0.6 x 60 s = 36 s
        return read(root)

    monkeypatch.setattr(worker_stall, "enumerate_carriers", slow_read)
    events = p.check()
    assert p.closed_calls == [] and len(p.mails) == 1
    assert [e.event for e in events] == ["capability_restored"]
    assert "goal still open" in events[0].summary and events[0].payload["deferred"] == 1
    monkeypatch.setattr(worker_stall, "enumerate_carriers", read)
    _again(p)
    assert p.closed_calls == [("embedding", "box-a", "ok")] and len(p.mails) == 1


# --- 9. mailed sets -----------------------------------------------------------------------

def test_an_off_mail_lost_with_an_abandoned_filing_is_sent_by_the_next_poll(tmp_path, monkeypatch):
    """The deadline can land INSIDE a filing: the goal reaches the store, but the
    check never gets back to queue its mail row, and run_tick saves the state the
    check left. The next poll finds the goal open, so it files nothing; the
    mailed set is what tells it that goal was never mailed. The sets start out
    holding this signal from an earlier episode whose goal has closed: the
    release must drop it, or that stale entry would swallow this mail."""
    p = _probe(tmp_path, monkeypatch, [_row("box-a")])
    p.mailed_off, p.mailed_on = {SIG}, {SIG}
    p.check()

    class Cutoff(BaseException):  # the thread stops here; no handler may absorb it
        pass

    file_goal = p._file_goal

    def file_then_cut(*a):
        file_goal(*a)  # the goal reaches the store...
        raise Cutoff()  # ...and the check goes no further

    p._file_goal = file_then_cut
    with pytest.raises(Cutoff):
        _again(p)
    assert p.filed_calls == [SIG] and p.unsent == []
    q = _probe(tmp_path, monkeypatch, [_row("box-a")], open_goals=p.open)
    q.from_dict(json.loads(json.dumps(p.to_dict())))
    _again(q)
    assert q.filed_calls == [], "the goal is open, so it is not filed again"
    assert len(q.mails) == 1, "but its mail is still owed"
    assert ("embedding search is OFF on: box-a (no index and no encoder library, "
            "goal g-115-90001)") in q.mails[0]["message"]
    assert _again(q) == [] and len(q.mails) == 1


def test_state_from_older_code_mails_no_open_alert_again_but_mails_a_recovery(tmp_path, monkeypatch):
    """The first poll after the upgrade reads a state file with no mailed sets.
    Every goal open then was mailed when it was filed, so none is mailed again;
    one whose box is already back on gets its recovery mail."""
    sig_b = bc.signal_for("embedding", AGENT, "box-b")
    p = _probe(tmp_path, monkeypatch, [_row("box-a"), _row("box-b", ON)],
               open_goals={SIG: [_goal(SIG)], sig_b: [_goal(sig_b, "g-115-80002")]})
    p.from_dict({"last_polled": None, "streaks": {"box-a|embedding": 7}, "unsent": []})
    assert p.mailed_off is None
    p.check()
    assert len(p.mails) == 1
    msg = p.mails[0]["message"]
    assert "back ON on: box-b (goal g-115-80002 closes itself)" in msg
    assert "OFF on" not in msg, "box-a's alert went out when its goal was filed"
    assert p.closed_calls == [("embedding", "box-b", "ok")]
    _again(p)
    assert len(p.mails) == 1


def test_each_episode_on_a_box_is_mailed_off_and_back_on(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [_row("box-a")])
    for caps in (OFF, OFF, ON, OFF, OFF, ON, ON):
        p.rows = [_row("box-a", caps)]
        _again(p)
    kinds = ["off" if m["subject"].endswith("feature off") else "on" for m in p.mails]
    assert kinds == ["off", "on", "off", "on"]
    assert len(p.filed_calls) == 2 and len(p.closed_calls) == 2
    assert (p.mailed_off, p.mailed_on) == (set(), set()), "released once each goal closed"


def test_one_mail_carries_what_went_off_and_what_came_back(tmp_path, monkeypatch):
    p = _probe(tmp_path, monkeypatch, [])
    rows = [{"kind": "off", "host": "box-a", "feature": "embedding", "status": "off:no-index",
             "goal_id": "g-1"},
            {"kind": "on", "host": "box-b", "feature": "hooks", "goal_ids": ["g-2", "g-3"]}]
    assert p._send(bc, rows, 1)["done"] is True
    mail = p.mails[0]
    assert mail["subject"] == "Feature alert: testagent boxes running with a feature off"
    assert "embedding search is OFF on: box-a" in mail["message"]
    assert "git hooks is back ON on: box-b (goal g-2, g-3 closes itself)" in mail["message"]
    assert mail["what"] == "newly off: box-a embedding; back on: box-b hooks"
