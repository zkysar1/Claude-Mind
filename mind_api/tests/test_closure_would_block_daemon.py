"""Daemon-path tests for the closure would-block observation ().

The daemon is the live path (guard-547, guard-742): aspirations-update-goal.sh and
aspirations-complete-by.sh are daemon-only, so a check wired only to the CLI twin
would be inert in production. These tests drive the real handlers over HTTP against a
tmp world and read the firings back from the tmp meta dir.

What they pin, in the goal's own terms:
  * REFUSES NOTHING. A close with outcomes and no evidence at all succeeds, lands on
    disk, and is observed as one a gate would have refused.
  * SWEEPS ARE EXCLUDED FROM THE POPULATION. A close by a session that does not hold
    the claim, or on a goal with no claim session, is recorded as such and never as a
    holder close. (The report counts holders only.)
  * ONLY REAL CLOSES. A refused write, a non-completing status write, and the
    reducer's complete-by attribution re-call on an already-completed goal leave no
    close row.
  * FAIL-OPEN. A faulting observer, or a log that raises, never costs the close.

Each refusal-shaped assertion is paired with a control on the same fixture.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

TABLE = "OUTCOME 1: MET - 2 rows written. Source: `wc -l out.txt` printed 2\n"
HOLDER_SID = "sid-holder-0001"


@pytest.fixture
def awm():
    from mind_api.src.endpoints import aspirations_write
    return aspirations_write


@pytest.fixture(autouse=True)
def _allow_gate_log_under_pytest(monkeypatch):
    #  makes _gate_log.log a no-op under pytest unless this is set; the in-process
    # daemon shares this env and writes to the hermetic fixture's meta dir ().
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")


def _post(port, path, query, body=None, *, agent="alpha", headers=None):
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}" if qs else f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _goal(gid, **kw):
    g = {"id": gid, "title": f"Goal {gid}", "status": "in-progress", "recurring": False,
         "claimed_by": "alpha", "claimed_by_sid": HOLDER_SID, "claimed_at": "2026-11-01T00:00:00",
         "origin_signal": "idea:x", "description": "d" * 80,
         "verification": {"outcomes": ["the work is done"]}}
    g.update(kw)
    return g


def _seed(project_root, *goals):
    asp = {"id": "asp-001", "title": "T", "status": "active", "priority": "LOW", "archived": False,
           "goals": list(goals),
           "progress": {"completed_goals": 0, "total_goals": len(goals), "recurring_goals": 0}}
    (project_root / "world" / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")


def _stored(project_root, gid):
    for line in (project_root / "world" / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        for g in json.loads(line).get("goals", []):
            if g["id"] == gid:
                return g
    return None


def _close(port, gid, *, sid=HOLDER_SID, note=None, headers=None):
    q = {"id": gid, "field": "status", "source": "world"}
    if sid:
        q["sid"] = sid
    value = {"value": "completed", "outcome_note": note} if note is not None else "completed"
    return _post(port, "/v1/aspirations/update-goal", q, json.dumps(value).encode("utf-8"),
                 headers=headers)


def _rows(project_root, gate_id="closure-would-block"):
    import _gate_log
    out = []
    for path in _gate_log.firings_paths(project_root / "meta"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if r.get("gate_id") == gate_id:
                    out.append(r)
    return out


def _closes(project_root, gid=None):
    import _gate_log
    want = _gate_log._hash_payload({"goal_id": gid}) if gid else None
    return [r for r in _rows(project_root)
            if (r.get("extra") or {}).get("event") == "close"
            and (want is None or r.get("payload_hash") == want)]


# ── refuses nothing ──────────────────────────────────────────────────────────

def test_a_close_with_no_evidence_at_all_succeeds_and_is_observed(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-001-01"))

    code, body = _close(port, "g-001-01")

    assert code == 200, body                                   # OUTCOME 2: refuses nothing
    assert _stored(root, "g-001-01")["status"] == "completed"  # and it landed
    (row,) = _closes(root, "g-001-01")
    ex = row["extra"]
    assert row["decision"] == "pass", "report-only rows are evaluated-and-allowed, never 'block'"
    assert row["caller"] == "daemon:update_goal"
    assert (ex["would_block"], ex["no_table"], ex["population"], ex["closure_path"]) == \
        (True, True, "holder", "update_goal")
    assert row["trigger_matched"] == "would-block:no-table"


def test_control_the_same_close_with_an_evidenced_note_is_observed_as_passing(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-001-02"))

    code, body = _close(port, "g-001-02", note=TABLE)           # the companion-note shape do_verify uses

    assert code == 200, body
    (row,) = _closes(root, "g-001-02")
    assert row["extra"]["would_block"] is False and row["trigger_matched"] == "would-pass"


def test_no_row_is_ever_a_block_decision(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-001-03"), _goal("g-001-04"))
    _close(port, "g-001-03")
    _close(port, "g-001-04", note=TABLE)
    assert {r["decision"] for r in _rows(root)} <= {"pass", "noop"}


# ── sweeps are excluded from the population ──────────────────────────────────

def test_a_close_by_a_session_that_does_not_hold_the_claim_is_not_a_holder_close(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-002-01"), _goal("g-002-02"), _goal("g-002-03", claimed_by_sid=None))

    # A sweep-shaped writer: another session, or none at all, on a goal someone else holds.
    assert _close(port, "g-002-01", sid="sid-some-sweep")[0] == 200
    assert _close(port, "g-002-02", sid=None)[0] == 200
    # A record that names no claim session cannot be attributed to anyone.
    assert _close(port, "g-002-03")[0] == 200

    pops = {gid: _closes(root, gid)[0]["extra"]["population"]
            for gid in ("g-002-01", "g-002-02", "g-002-03")}
    assert pops == {"g-002-01": "non_holder", "g-002-02": "non_holder", "g-002-03": "unattributed"}
    # They still close, and they are still observed: excluded from the rate, not hidden.
    assert all(_stored(root, g)["status"] == "completed" for g in pops)


def test_control_the_claim_holder_is_a_holder_close(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-002-04"))
    assert _close(port, "g-002-04", sid=HOLDER_SID)[0] == 200
    assert _closes(root, "g-002-04")[0]["extra"]["population"] == "holder"


def test_the_body_role_header_rides_into_the_row(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-002-05"))
    assert _close(port, "g-002-05", headers={"X-Mind-Body-Role": "Worker"})[0] == 200
    assert _closes(root, "g-002-05")[0]["extra"]["closer_role"] == "worker"


# ── only real closes leave a row ─────────────────────────────────────────────

def test_a_refused_close_leaves_no_row(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-003-01", recurring=True, interval_hours=24))

    code, body = _close(port, "g-003-01")

    assert code == 400 and "recurring" in body                  # the daemon's own refusal
    assert _stored(root, "g-003-01")["status"] == "in-progress"
    assert _closes(root, "g-003-01") == []


def test_a_status_write_that_is_not_a_completion_leaves_no_row(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-003-02", status="pending", claimed_by=None, claimed_by_sid=None))
    code, body = _post(port, "/v1/aspirations/update-goal",
                       {"id": "g-003-02", "field": "status", "source": "world", "sid": HOLDER_SID},
                       json.dumps("in-progress").encode("utf-8"))
    assert code == 200, body
    assert _rows(root) == []


def test_a_repeat_completed_write_is_not_a_second_close(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-003-03"))
    assert _close(port, "g-003-03")[0] == 200
    assert _close(port, "g-003-03")[0] == 200                   # idempotent re-write
    assert len(_closes(root, "g-003-03")) == 1


# ── complete_by: the chokepoint with no closure gate at all ──────────────────

def _complete_by(port, gid, *, sid=HOLDER_SID):
    q = {"goal_id": gid, "source": "world", "agent_name": "alpha"}
    if sid:
        q["sid"] = sid
    return _post(port, "/v1/aspirations/complete-by", q)


def test_complete_by_closes_a_one_shot_with_no_gate_and_is_observed_once(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-004-01"))

    code, body = _complete_by(port, "g-004-01")
    assert code == 200, body
    assert _stored(root, "g-004-01")["status"] == "completed"

    (row,) = _closes(root, "g-004-01")
    assert row["caller"] == "daemon:complete_by"
    assert (row["extra"]["closure_path"], row["extra"]["population"], row["extra"]["would_block"]) == \
        ("complete_by", "holder", True)

    # The reducer calls complete-by again after update-goal closed a one-shot, to attribute it.
    # That is not a close, and counting it would double every reducer close.
    assert _complete_by(port, "g-004-01", sid=None)[0] == 200
    assert len(_closes(root, "g-004-01")) == 1


def test_a_complete_by_after_update_goal_is_the_one_close_not_two(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-004-02"))
    assert _close(port, "g-004-02", note=TABLE)[0] == 200
    assert _complete_by(port, "g-004-02")[0] == 200
    (row,) = _closes(root, "g-004-02")
    assert row["extra"]["closure_path"] == "update_goal"


def test_a_recurring_cycle_close_is_observed_and_the_cycle_still_runs(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-004-03", recurring=True, interval_hours=24, achievedCount=3,
                      lastAchievedAt="2026-11-01T00:00:00"))

    code, body = _complete_by(port, "g-004-03")

    assert code == 200, body
    g = _stored(root, "g-004-03")
    assert (g["status"], g["achievedCount"]) == ("pending", 4), "the cycle bookkeeping is unchanged"
    (row,) = _closes(root, "g-004-03")
    ex = row["extra"]
    assert (ex["recurring"], ex["closure_path"], ex["would_block"]) == (True, "complete_by", True)


def test_two_recurring_cycles_are_two_closes(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-004-04", recurring=True, interval_hours=24, achievedCount=0))
    assert _complete_by(port, "g-004-04")[0] == 200
    assert _complete_by(port, "g-004-04", sid=None)[0] == 200
    assert len(_closes(root, "g-004-04")) == 2


# ── the outcome_class stamp that follows a close ─────────────────────────────

def test_the_outcome_class_stamp_is_logged_under_the_same_payload_hash(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-005-01"))
    assert _close(port, "g-005-01")[0] == 200

    code, body = _post(port, "/v1/aspirations/update-goal-fields", {"id": "g-005-01", "source": "world"},
                       json.dumps({"fields": {"outcome_class": "deep"}}).encode("utf-8"))
    assert code == 200, body

    import _gate_log
    stamps = [r for r in _rows(root) if (r.get("extra") or {}).get("event") == "outcome_class"]
    assert len(stamps) == 1
    assert stamps[0]["extra"]["outcome_class"] == "deep"
    assert stamps[0]["decision"] == "noop"
    assert stamps[0]["payload_hash"] == _closes(root, "g-005-01")[0]["payload_hash"] == \
        _gate_log._hash_payload({"goal_id": "g-005-01"})


def test_a_batch_write_without_outcome_class_logs_no_stamp(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-005-02", status="pending"))
    code, body = _post(port, "/v1/aspirations/update-goal-fields", {"id": "g-005-02", "source": "world"},
                       json.dumps({"fields": {"consecutive_deep": 1}}).encode("utf-8"))
    assert code == 200, body
    assert _rows(root) == []


# ── fail-open ────────────────────────────────────────────────────────────────

def test_a_faulting_observer_is_counted_and_the_close_still_lands(running_daemon, awm, monkeypatch):
    root, port = running_daemon
    _seed(root, _goal("g-006-01"))

    def boom(*a, **kw):
        raise RuntimeError("observer exploded")

    monkeypatch.setattr(awm, "_cwb_eval", boom)

    code, body = _close(port, "g-006-01")

    assert code == 200, body
    assert _stored(root, "g-006-01")["status"] == "completed"
    assert _closes(root, "g-006-01") == []
    faults = [r for r in _rows(root) if r["decision"] == "fail_open"]
    assert len(faults) == 1 and "observer exploded" in faults[0]["gate_error"], \
        "a skipped observation must be counted, never silent"


def test_a_log_that_raises_never_fails_the_close(running_daemon, awm, monkeypatch):
    root, port = running_daemon
    _seed(root, _goal("g-006-02"), _goal("g-006-03"))

    real_log = awm._gate_log.log

    def selective(gate_id, *a, **kw):
        # Only THIS gate's log faults. _gate_log.log documents "never raises", and the daemon's
        # other call sites rely on it, so a global raise would test a contract nobody can break.
        if gate_id == "closure-would-block":
            raise OSError("disk full")
        return real_log(gate_id, *a, **kw)

    monkeypatch.setattr(awm._gate_log, "log", selective)

    assert _close(port, "g-006-02")[0] == 200
    assert _complete_by(port, "g-006-03")[0] == 200
    assert _stored(root, "g-006-02")["status"] == "completed"
    assert _stored(root, "g-006-03")["status"] == "completed"


def test_a_close_missing_its_verification_block_is_observed_as_no_outcomes(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-006-04", verification=None))
    assert _close(port, "g-006-04")[0] == 200
    ex = _closes(root, "g-006-04")[0]["extra"]
    assert (ex["has_outcomes"], ex["would_block"]) == (False, False)


# ── the game-character loop's proven close, end to end on the daemon ────────

def _update(port, gid, field, value):
    return _post(port, "/v1/aspirations/update-goal", {"id": gid, "field": field, "source": "world"},
                 json.dumps(value).encode("utf-8"))


def test_the_game_loops_three_writes_land_and_its_proven_close_is_counted_as_passing(running_daemon):
    """character-loop.py's record, as the daemon sees it: `sent` writes body_aspire (a known goal field, so it is
    not refused unknown_goal_field), a proven done writes the one evidence row to outcome_note, then complete-by
    with X-Mind-Body-Role: character. The loop claims nothing, so the close is unattributed, and the role is how
    closure-would-block-report.py counts it; the row it wrote is graded would-pass with no change here."""
    import importlib.util
    root, port = running_daemon
    spec = importlib.util.spec_from_file_location(
        "character_loop_daemon_e2e", Path(__file__).resolve().parents[2] / "core" / "scripts" / "character-loop.py")
    cl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cl)
    _seed(root, _goal("g-007-01", status="pending", claimed_by=None, claimed_by_sid=None, claimed_at=None,
                      verification={"outcomes": ["Walk to the river"]}))
    send = {"phrase": "walk to the river", "sent_at": "2026-11-14T11:55:00"}
    code, body = _update(port, "g-007-01", "body_aspire", send)
    assert code == 200, body
    assert _stored(root, "g-007-01")["body_aspire"] == send
    goal = _stored(root, "g-007-01")
    note = cl._proof_note(goal, ("walk to the river", cl._when(send["sent_at"])), "rowan-1.a", 7,
                          "2026-11-14T11:58:30.120Z")
    code, body = _update(port, "g-007-01", "outcome_note", note)
    assert code == 200, body
    code, body = _post(port, "/v1/aspirations/complete-by",
                       {"goal_id": "g-007-01", "source": "world", "agent_name": "rowan",
                        "key_finding": "reached the river"},
                       headers={"X-Mind-Body-Role": cl.CLOSER_ROLE})
    assert code == 200, body
    assert _stored(root, "g-007-01")["status"] == "completed"
    (row,) = _closes(root, "g-007-01")
    ex = row["extra"]
    assert (ex["closure_path"], ex["population"], ex["closer_role"]) == ("complete_by", "unattributed", "character")
    assert (ex["has_outcomes"], ex["would_block"], ex["no_table"]) == (True, False, False)


def test_control_the_game_loops_unproven_close_is_counted_as_would_block(running_daemon):
    root, port = running_daemon
    _seed(root, _goal("g-007-02", status="pending", claimed_by=None, claimed_by_sid=None, claimed_at=None))
    code, body = _post(port, "/v1/aspirations/complete-by",
                       {"goal_id": "g-007-02", "source": "world", "agent_name": "rowan"},
                       headers={"X-Mind-Body-Role": "character"})
    assert code == 200, body
    ex = _closes(root, "g-007-02")[0]["extra"]
    assert (ex["closer_role"], ex["would_block"], ex["no_table"]) == ("character", True, True)
