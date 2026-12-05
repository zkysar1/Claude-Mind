""" - filing-time freeze: a lane carrying a ``filing_freeze`` takes no
NEW filings until its ``until`` date; a filing aimed at it is RE-HOMED to the
Triage Inbox, never refused.

THE DEFECT. A freeze on a catch-all lane was followed by hand. The scripts that
pick their own target (the shared escalation resolver's ~30 users, a detector
that names the lane) filed into it from the cut onward, and nothing at the
filing seam could stop them: the freeze lived in a directive, not in the write
path. creation is never refused, only routed (intake invariant I2), so the
remedy cannot be a refusal.

THE FIX PINNED HERE. The daemon's add_goal endpoint (the LIVE path - the wrapper
is daemon-only) reads the target aspiration's ``filing_freeze`` object INSIDE the
lock, after the file-time closing-lane check and BEFORE the goal id is allocated
(the id must come from the destination lane's sequence). Core names no lane and no
origin: the destination is the live aspiration flagged ``triage_inbox: true``
(found by the flag, never by id - the way the grooming sweep finds it), and the
two exemptions (``exempt_recurring``, ``exempt_origin_heads``) are DATA on the
frozen lane. The freeze is date-bound and self-expiring: ``until`` is the first
day it no longer applies, and a freeze without a valid ``until`` is inert (an
undated freeze would divert filings for ever) and says so.

Outcome 3 of the goal (a dated revert goal exists) and the live read-back of the
world store are DEPLOY-coupled and are not tested here: a test asserting them
would assert about a world state this box does not own.
"""
from __future__ import annotations

import copy
import datetime
import json
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

import pytest

_SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
if str(_SRC.parent) not in sys.path:
    sys.path.insert(0, str(_SRC.parent))

from src.endpoints import aspirations_write  # noqa: E402


# ---------------------------------------------------------------------------
# Unit level: the pure routing predicate
# ---------------------------------------------------------------------------

TODAY = datetime.date(2026, 12, 2)


def _freeze(**kw):
    f = {"until": "2026-12-26"}
    f.update(kw)
    return f


def _lane(freeze=None, lane_id="asp-910"):
    asp = {"id": lane_id, "status": "active"}
    if freeze is not None:
        asp["filing_freeze"] = freeze
    return asp


def _inbox(inbox_id="asp-911", **kw):
    a = {"id": inbox_id, "status": "active", "triage_inbox": True}
    a.update(kw)
    return a


def _goal(**kw):
    g = {"title": kw.pop("title", "Idea: a stray filing"),
         "origin_signal": kw.pop("origin_signal", "idea:g-910-01")}
    g.update(kw)
    return g


def _route(lane, goal, *others, today=TODAY):
    return aspirations_write._filing_freeze_routing(
        lane, goal, [lane, *others], today)


def test_plain_filing_into_a_frozen_lane_is_rehomed_to_the_inbox():
    assert _route(_lane(_freeze()), _goal(), _inbox()) == ("asp-911", None)


def test_lane_without_the_field_is_outside_the_gate():
    assert _route(_lane(), _goal(), _inbox()) == (None, None)
    assert _route(_lane(freeze=None), _goal(), _inbox()) == (None, None)


def test_a_present_but_non_object_field_is_inert_and_says_so():
    # The lane was MEANT to be frozen, so a silent no-op would hide the typo.
    for bad in (True, "until 2026-12-25", ["2026-12-26"], 20261226):
        target, problem = _route(_lane(bad), _goal(), _inbox())
        assert target is None, bad
        assert problem and "filing_freeze" in problem and "asp-910" in problem, bad


def test_until_is_the_first_day_the_freeze_no_longer_applies():
    inbox = _inbox()
    day_before = _lane(_freeze(until="2026-12-03"))
    assert _route(day_before, _goal(), inbox)[0] == "asp-911"
    on_the_day = _lane(_freeze(until="2026-12-02"))
    assert _route(on_the_day, _goal(), inbox) == (None, None)
    long_past = _lane(_freeze(until="2026-12-01"))
    assert _route(long_past, _goal(), inbox) == (None, None)


def test_missing_or_malformed_until_is_inert_and_says_so():
    # An undated freeze would divert filings for ever, so it never reroutes.
    for bad in (None, "", "soon", "2026-13-45", 20261226, True,
                "2026-12-26T00:00:00"):
        f = _freeze()
        if bad is None:
            del f["until"]
        else:
            f["until"] = bad
        target, problem = _route(_lane(f), _goal(), _inbox())
        assert target is None, bad
        assert problem and "until" in problem and "asp-910" in problem, bad


def test_recurring_goal_is_exempt_only_when_the_lane_says_so():
    inbox = _inbox()
    recurring = _goal(recurring=True)
    assert _route(_lane(_freeze(exempt_recurring=True)), recurring, inbox) == (None, None)
    # the exemption is DATA: absent or false, a recurring filing is re-homed
    assert _route(_lane(_freeze()), recurring, inbox)[0] == "asp-911"
    assert _route(_lane(_freeze(exempt_recurring=False)), recurring, inbox)[0] == "asp-911"
    # and it only covers recurring goals
    assert _route(_lane(_freeze(exempt_recurring=True)),
                  _goal(recurring=False), inbox)[0] == "asp-911"
    assert _route(_lane(_freeze(exempt_recurring=True)), _goal(), inbox)[0] == "asp-911"


def test_origin_head_exemption_is_exact_and_lane_supplied():
    lane = _lane(_freeze(exempt_origin_heads=["probe-signal"]))
    inbox = _inbox()
    assert _route(lane, _goal(origin_signal="probe-signal:abc123"), inbox) == (None, None)
    assert _route(lane, _goal(origin_signal="probe-signal"), inbox) == (None, None)
    # a different head, a longer head sharing the prefix, and no origin at all
    assert _route(lane, _goal(origin_signal="idea:g-910-01"), inbox)[0] == "asp-911"
    assert _route(lane, _goal(origin_signal="probe-signals:abc"), inbox)[0] == "asp-911"
    no_origin = {"title": "Idea: no origin"}
    assert _route(lane, no_origin, inbox)[0] == "asp-911"


def test_core_keeps_no_exempt_head_of_its_own():
    # Every head the intake config knows is re-homed unless the LANE names it.
    for head in ("alert-email", "unblock", "failing_test", "user_directive"):
        assert _route(_lane(_freeze()), _goal(origin_signal=head + ":x"),
                      _inbox())[0] == "asp-911", head


def test_malformed_exemption_fields_make_the_freeze_inert_and_say_so():
    for bad in ({"exempt_recurring": "yes"},
                {"exempt_origin_heads": "probe-signal"},
                {"exempt_origin_heads": ["probe-signal", 3]},
                {"exempt_origin_heads": {"probe-signal": True}}):
        target, problem = _route(_lane(_freeze(**bad)), _goal(), _inbox())
        assert target is None, bad
        assert problem and "filing_freeze" in problem, bad


def test_inbox_is_found_by_flag_never_by_id():
    lane = _lane(_freeze())
    decoy = {"id": "asp-004", "title": "Triage Inbox", "status": "active"}
    assert _route(lane, _goal(), decoy, _inbox("asp-777")) == ("asp-777", None)
    # the flag is the boolean True, not any truthy value
    for not_the_flag in ("true", 1, "yes"):
        target, problem = _route(lane, _goal(),
                                 _inbox("asp-777", triage_inbox=not_the_flag))
        assert target is None and problem and "triage_inbox" in problem, not_the_flag


def test_dead_or_archived_inboxes_are_skipped_paused_ones_are_not():
    lane = _lane(_freeze())
    retired = _inbox("asp-912", status="retired")
    completed = _inbox("asp-913", status="completed")
    archived = _inbox("asp-914", archived=True)
    live = _inbox("asp-915")
    assert _route(lane, _goal(), retired, completed, archived, live)[0] == "asp-915"
    # the grooming sweep treats only completed/retired as dead
    paused = _inbox("asp-916", status="paused")
    assert _route(lane, _goal(), retired, paused)[0] == "asp-916"


def test_two_live_inboxes_pick_the_lowest_id_like_the_grooming_sweep():
    assert _route(_lane(_freeze()), _goal(), _inbox("asp-930"),
                  _inbox("asp-920"))[0] == "asp-920"


def test_no_live_inbox_keeps_the_filing_in_the_lane_and_says_so():
    # Creation is never refused: no destination => no reroute, with a problem.
    target, problem = _route(_lane(_freeze()), _goal())
    assert target is None
    assert problem and "triage_inbox" in problem and "asp-910" in problem
    target, problem = _route(_lane(_freeze()), _goal(),
                             _inbox(status="retired"))
    assert target is None and problem and "triage_inbox" in problem


def test_a_freeze_on_the_inbox_itself_does_not_reroute_to_itself():
    inbox = _inbox("asp-911", filing_freeze=_freeze())
    assert aspirations_write._filing_freeze_routing(
        inbox, _goal(), [inbox], TODAY) == (None, None)


def test_the_predicate_does_not_mutate_its_inputs():
    lane = _lane(_freeze(exempt_origin_heads=["probe-signal"]))
    goal = _goal(recurring=False)
    items = [lane, _inbox()]
    before = copy.deepcopy((lane, goal, items))
    aspirations_write._filing_freeze_routing(lane, goal, items, TODAY)
    assert (lane, goal, items) == before


# ---------------------------------------------------------------------------
# Endpoint level: the daemon's add_goal behaviour
# ---------------------------------------------------------------------------

FAR = "2999-12-31"


def _post(port: int, path: str, query: dict, body: bytes,
          *, agent: str = "alpha", headers: dict | None = None):
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}" if qs else f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _add_goal(port, goal, asp_id="asp-001"):
    return _post(port, "/v1/aspirations/add-goal",
                 {"asp_id": asp_id, "source": "world"},
                 json.dumps(goal).encode("utf-8"))


def _read_live(project_root):
    live = project_root / "world" / "aspirations.jsonl"
    return [json.loads(l) for l in live.read_text(encoding="utf-8").splitlines()
            if l.strip()]


def _append(project_root, *records):
    live = project_root / "world" / "aspirations.jsonl"
    with live.open("a", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")


def _asp(asp_id, title, **kw):
    rec = {"id": asp_id, "title": title, "status": "active",
           "priority": "MEDIUM", "archived": False, "goals": [],
           "progress": {"completed_goals": 0, "total_goals": 0}}
    rec.update(kw)
    return rec


def _seed(project_root, freeze, *, inbox=True):
    """Append a frozen lane (asp-910) and, unless ``inbox`` is False, the
    Triage Inbox (asp-911). The fixture store is below the daemon's cache
    threshold (direct read on every request), so records appended after
    daemon start are visible to the next request."""
    recs = [_asp("asp-910", "Frozen catch-all lane", filing_freeze=freeze)]
    if inbox:
        recs.append(_asp("asp-911", "Triage Inbox", triage_inbox=True))
    _append(project_root, *recs)


def _stray(**kw):
    g = {"title": "Idea: a stray that belongs in the inbox",
         "priority": "MEDIUM", "participants": ["agent"],
         "origin_signal": "idea:g-910-01"}
    g.update(kw)
    return g


def _warn(resp):
    return "\n".join(resp.get("warnings") or [])


def _ids(live, asp_id):
    return [g["id"] for g in {a["id"]: a for a in live}[asp_id]["goals"]]


def test_filing_into_a_frozen_lane_lands_in_the_inbox(running_daemon):
    pr, port = running_daemon
    _seed(pr, {"until": FAR})
    code, body = _add_goal(port, _stray(), asp_id="asp-910")
    assert code == 200, body[:400]
    resp = json.loads(body)
    # Outcome 1: the goal is NOT in the lane the caller named, read from the store.
    assert resp["aspiration_id"] == "asp-911", body[:400]
    live = _read_live(pr)
    assert resp["goal_id"] in _ids(live, "asp-911")
    assert resp["goal_id"] not in _ids(live, "asp-910")
    # The id was allocated from the DESTINATION lane's sequence.
    assert resp["goal_id"].startswith("g-911-"), resp["goal_id"]
    # And the success is LOUD: both lanes, the date, the goal id, the field name.
    warn = _warn(resp)
    assert "FILING-FREEZE REROUTE" in warn, warn
    assert "asp-910" in warn and "asp-911" in warn, warn
    assert FAR in warn and "filing_freeze" in warn, warn
    assert resp["goal_id"] in warn and "<unassigned>" not in warn, warn


def test_a_recurring_goal_stays_when_the_lane_exempts_recurring(running_daemon):
    pr, port = running_daemon
    _seed(pr, {"until": FAR, "exempt_recurring": True})
    code, body = _add_goal(port, _stray(
        title="Maintain: a standing check", recurring=True, interval_hours=24,
        offload_decision="stays-mind: fixture goal, judgement-heavy",
        origin_signal="maintain:g-910-01"), asp_id="asp-910")
    assert code == 200, body[:400]
    resp = json.loads(body)
    assert resp["aspiration_id"] == "asp-910", body[:400]
    assert resp["goal_id"] in _ids(_read_live(pr), "asp-910")
    assert "FILING-FREEZE" not in _warn(resp)


def test_a_goal_with_an_exempt_origin_head_stays(running_daemon):
    pr, port = running_daemon
    # A head the origin-signal gate registers: it keeps a valid signal as filed
    # and rewrites an unknown head to a title-derived one BEFORE this check runs.
    _seed(pr, {"until": FAR, "exempt_origin_heads": ["low_confidence_node"]})
    code, body = _add_goal(port, _stray(
        title="Investigate: a probe reported a fault",
        origin_signal="low_confidence_node:fault-1"), asp_id="asp-910")
    assert code == 200, body[:400]
    resp = json.loads(body)
    assert resp["aspiration_id"] == "asp-910", body[:400]
    assert "FILING-FREEZE" not in _warn(resp)
    # while a filing with another head, aimed at the same lane, is re-homed
    code, body = _add_goal(port, _stray(), asp_id="asp-910")
    assert code == 200, body[:400]
    assert json.loads(body)["aspiration_id"] == "asp-911", body[:400]


def test_an_expired_freeze_is_inert(running_daemon):
    pr, port = running_daemon
    _seed(pr, {"until": "2000-01-01"})
    code, body = _add_goal(port, _stray(), asp_id="asp-910")
    assert code == 200, body[:400]
    resp = json.loads(body)
    assert resp["aspiration_id"] == "asp-910", body[:400]
    assert "FILING-FREEZE" not in _warn(resp)


def test_a_freeze_without_a_valid_until_files_in_the_lane_and_says_so(running_daemon):
    pr, port = running_daemon
    _seed(pr, {"exempt_recurring": True})   # no until: undated, so inert
    code, body = _add_goal(port, _stray(), asp_id="asp-910")
    assert code == 200, body[:400]
    resp = json.loads(body)
    assert resp["aspiration_id"] == "asp-910", body[:400]
    warn = _warn(resp)
    assert "FILING-FREEZE NOT APPLIED" in warn and "until" in warn, warn


def test_no_live_inbox_never_refuses_the_filing(running_daemon):
    pr, port = running_daemon
    _seed(pr, {"until": FAR}, inbox=False)
    code, body = _add_goal(port, _stray(), asp_id="asp-910")
    assert code == 200, body[:400]
    resp = json.loads(body)
    assert resp["aspiration_id"] == "asp-910", body[:400]
    assert resp["goal_id"] in _ids(_read_live(pr), "asp-910")
    warn = _warn(resp)
    assert "FILING-FREEZE NOT APPLIED" in warn and "triage_inbox" in warn, warn


def test_a_lane_without_the_field_is_unaffected(running_daemon):
    # Negative control for the whole file: an ordinary filing into the fixture
    # world's asp-001 carries no reroute and no freeze text.
    pr, port = running_daemon
    code, body = _add_goal(port, _stray(origin_signal="idea:g-001-01"))
    assert code == 200, body[:400]
    resp = json.loads(body)
    assert resp["aspiration_id"] == "asp-001"
    assert "FILING-FREEZE" not in _warn(resp)


def test_an_explicit_id_does_not_exempt_a_filing(running_daemon):
    pr, port = running_daemon
    _seed(pr, {"until": FAR})
    code, body = _add_goal(port, _stray(id="g-910-77"), asp_id="asp-910")
    assert code == 200, body[:400]
    resp = json.loads(body)
    assert resp["aspiration_id"] == "asp-911", body[:400]
    assert resp["goal_id"] == "g-910-77"
    live = _read_live(pr)
    assert "g-910-77" in _ids(live, "asp-911")
    assert "g-910-77" not in _ids(live, "asp-910")


def test_a_closing_lane_reroute_into_a_frozen_lane_is_re_homed_again(running_daemon):
    # The two file-time checks compose in order: the closing-lane reroute
    # picks the follow-on lane, then the freeze sees THAT lane.
    pr, port = running_daemon
    _append(pr, _asp("asp-900", "Frozen closing lane", closing_set=["g-900-01"],
                     follow_on_aspiration="asp-910"))
    _seed(pr, {"until": FAR})
    code, body = _add_goal(port, _stray(origin_signal="idea:g-900-01"),
                           asp_id="asp-900")
    assert code == 200, body[:400]
    resp = json.loads(body)
    assert resp["aspiration_id"] == "asp-911", body[:400]
    live = _read_live(pr)
    assert resp["goal_id"] in _ids(live, "asp-911")
    assert resp["goal_id"] not in _ids(live, "asp-900") + _ids(live, "asp-910")
    warn = _warn(resp)
    assert "CLOSING-LANE REROUTE" in warn and "FILING-FREEZE REROUTE" in warn, warn


def test_the_freeze_is_set_and_cleared_through_the_update_route(running_daemon):
    # The documented operator path (aspirations-update.sh posts this body): a JSON
    # object sets the freeze, null clears it, and the very next filing sees it.
    pr, port = running_daemon
    _seed(pr, None)
    query = {"asp_id": "asp-910", "source": "world"}
    code, body = _post(port, "/v1/aspirations/update", query, json.dumps(
        {"filing_freeze": {"until": FAR}}).encode("utf-8"))
    assert code == 200, body[:400]
    code, body = _add_goal(port, _stray(), asp_id="asp-910")
    assert code == 200, body[:400]
    assert json.loads(body)["aspiration_id"] == "asp-911", body[:400]
    code, body = _post(port, "/v1/aspirations/update", query, json.dumps(
        {"filing_freeze": None}).encode("utf-8"))
    assert code == 200, body[:400]
    code, body = _add_goal(port, _stray(
        title="Idea: write down how the sync worker retries"), asp_id="asp-910")
    assert code == 200, body[:400]
    resp = json.loads(body)
    assert resp["aspiration_id"] == "asp-910", body[:400]
    assert "FILING-FREEZE" not in _warn(resp)
