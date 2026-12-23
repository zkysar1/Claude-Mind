"""test_goal_selector_open_turn_gate_bypass.py —  (2026-12-13).

Pins the FIRST half of the open-turn fix: a goal whose merge TURN is open and
unstarted is ADMITTED by collect_candidates even when its recurring interval has
not elapsed, so apply_open_turn_floor (g-370-12303) has a row to lift.

Origin (g-370-12306 description): the g-370-12303 floor did not hold. Measured
2026-12-13: g-370-09 (recurring, interval_hours 74.67, lastAchievedAt
2026-12-12T23:57:15) was ABSENT from `goal-selector.py select`'s 80-row output
through the whole PR 1445 TURN window — the recurring hour-gate in
collect_candidates drops a not-yet-due goal BEFORE scoring, and the floor
operates on the scored list, so it had no row to lift. Three TURNs (01:57Z,
03:18Z, 06:23Z) all lapsed unstarted. A merge TURN carries a ~30-minute
deadline; the goal's recurring interval is 74.67h, so the goal is
selector-invisible exactly when a TURN opens on it.

The fix mirrors the pull_signal event-keyed bypass (g-115-6590) in the same
branch: an open, unstarted TURN is an event that says "run this now", so the
hour gate does not fire for a goal whose id is in _open_turn_goal_ids().

Contracts pinned:
  * A recurring NOT-DUE goal with an open, unstarted TURN IS a candidate.
  * Positive controls (so the test cannot pass vacuously):
      - the same goal WITHOUT an open TURN stays dropped (the gate still fires);
      - a DIFFERENT goal's open TURN does not admit it;
      - an EXPIRED TURN does not admit it;
      - a TURN with a TURN STARTED reply does not admit it.
  * Fail-open: a board fault (_coord_rows raising) admits nothing new — the
    gate behaves exactly as before.
  * End-to-end: once admitted, the scored row is lifted above the pool by
    apply_open_turn_floor (the two halves compose).

Pattern mirrors test_cadence_signal_gate.py (same gate, same monkeypatch style)
and test_goal_selector_open_turn_floor.py (the turn_board fixture / post shape).
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")

gs = importlib.import_module("goal-selector")

if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT

AGENT = "alpha"


def _iso(minutes):
    """An ISO stamp `minutes` from now (negative = in the past)."""
    return (datetime.now() + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


def _open_turn_post(gid, *, expires_min=20, minutes_ago=5, pid="msg-turn-open-1",
                    started_reply=False):
    """A dev-sequencer-shaped TURN post, as _open_turn_goal_ids reads it."""
    tags = ["dev-plane-order", "merge-queue", "vinheim", "turn-open",
            "pr-1445", gid, f"target:{gid}",
            f"requires_action_by:{gid}-holder", f"expires:{_iso(expires_min)}"]
    post = {
        "id": pid,
        "type": "directive",
        "text": f"TURN: Vinheim-Web-App PR 1445 -> dev ({gid}). The turn is open now.",
        "reply_to": None,
        "timestamp": _iso(-minutes_ago),
        "tags": tags,
    }
    if started_reply:
        pass  # the STARTED reply is a separate post below
    return post


def _started_reply(post_id):
    return {
        "id": "msg-turn-started-1",
        "type": "status",
        "text": "TURN STARTED",
        "reply_to": post_id,
        "timestamp": _iso(-3),
        "tags": [],
    }


def _turn_board(monkeypatch, posts):
    """Point _open_turn_goal_ids' board seam at a canned post list."""
    monkeypatch.setattr(gs, "_coord_rows", lambda base=None: list(posts))


def _recurring_not_due_goal(gid="g-370-09", **overrides):
    """The measured shape: recurring, interval not elapsed, merge-queue owner."""
    g = {
        "id": gid,
        "title": "Recurring: dev-to-main promotion legs (synthetic test goal)",
        "status": "pending",
        "priority": "HIGH",
        "participants": ["agent"],
        "recurring": True,
        "interval_hours": 74.67,
        "lastAchievedAt": _iso(-6 * 60),  # 6h ago, far inside the 74.67h interval
    }
    g.update(overrides)
    return g


def _candidate_ids(goal, monkeypatch, posts):
    _turn_board(monkeypatch, posts)
    asp = {"id": "asp-test", "status": "active", "priority": "HIGH", "goals": [goal]}
    results = gs.collect_candidates([asp], source="world")
    return {r["goal"]["id"] for r in results}


# ── the fix: an open TURN admits a not-yet-due recurring goal ────────────────

def test_open_turn_admits_a_not_due_recurring_goal(monkeypatch):
    """ OUTCOME 1: the miss shape itself. RED on pre-fix code: the
    hour gate drops the goal before scoring, so it is absent here."""
    goal = _recurring_not_due_goal()
    post = _open_turn_post("g-370-09")
    ids = _candidate_ids(goal, monkeypatch, [post])
    assert "g-370-09" in ids, (
        "an open, unstarted TURN must admit its goal through the recurring "
        f"hour-gate; candidates were {ids}")


def test_same_goal_without_an_open_turn_is_still_dropped(monkeypatch):
    """Positive control: no TURN -> the hour gate fires as before. If this ever
    passes for the wrong reason (the gate gone), the fix above would be a
    regression, not a fix."""
    goal = _recurring_not_due_goal()
    ids = _candidate_ids(goal, monkeypatch, [])
    assert "g-370-09" not in ids


def test_another_goals_open_turn_does_not_admit_it(monkeypatch):
    """Positive control: a TURN aimed at a DIFFERENT goal leaves this one dropped."""
    goal = _recurring_not_due_goal()
    other = _open_turn_post("g-999-999", pid="msg-turn-other")
    ids = _candidate_ids(goal, monkeypatch, [other])
    assert "g-370-09" not in ids


def test_an_expired_turn_does_not_admit_it(monkeypatch):
    """Positive control: a lapsed TURN is not open (handoff-watch records it as
    a miss); flooring a lapsed goal would hoist work whose turn is over."""
    goal = _recurring_not_due_goal()
    post = _open_turn_post("g-370-09", expires_min=-30)  # expired 30 min ago
    ids = _candidate_ids(goal, monkeypatch, [post])
    assert "g-370-09" not in ids


def test_a_started_turn_does_not_admit_it(monkeypatch):
    """Positive control: a TURN with a TURN STARTED reply is taken, not open."""
    goal = _recurring_not_due_goal()
    post = _open_turn_post("g-370-09")
    ids = _candidate_ids(goal, monkeypatch, [post, _started_reply(post["id"])])
    assert "g-370-09" not in ids


def test_board_fault_admits_nothing_new(monkeypatch):
    """Fail-open: a board fault degrades to the pre-fix state (no turn
    awareness), never to an admission the turn data cannot support."""
    goal = _recurring_not_due_goal()

    def _boom(base=None):
        raise RuntimeError("board seam down")

    monkeypatch.setattr(gs, "_coord_rows", _boom)
    asp = {"id": "asp-test", "status": "active", "priority": "HIGH", "goals": [goal]}
    results = gs.collect_candidates([asp], source="world")
    assert {r["goal"]["id"] for r in results} == set()


# ── composition: admitted -> scored -> lifted above the pool ─────────────────

def test_admitted_goal_is_lifted_by_the_open_turn_floor(monkeypatch):
    """End-to-end shape check: the admitted row, once scored, is held above
    the pool by apply_open_turn_floor (g-370-12303) — the two halves compose.
    This asserts the COMPOSITION, not the scoring internals."""
    goal = _recurring_not_due_goal()
    post = _open_turn_post("g-370-09")
    _turn_board(monkeypatch, [post])
    # The gate half admits it:
    asp = {"id": "asp-test", "status": "active", "priority": "HIGH", "goals": [goal]}
    results = gs.collect_candidates([asp], source="world")
    assert any(r["goal"]["id"] == "g-370-09" for r in results)
    # The floor half lifts its scored row above the pool:
    scored = [
        {"goal_id": "g-370-09", "id": "g-370-09", "score": 8.0,
         "raw": {"agent_executable": 2, "priority": 3}, "routed_to_me": True,
         "recurring": True, "breakdown": {}},
        {"goal_id": "g-374-839", "id": "g-374-839", "score": 19.0,
         "raw": {"agent_executable": 2, "priority": 3}, "routed_to_me": True,
         "breakdown": {}},
    ]
    gs.apply_open_turn_floor(scored, AGENT)
    assert scored[0]["open_turn_floor_held"] is True
    assert scored[0]["score"] > scored[1]["score"]


# ── Half 2: the claim side (--allow-early on a recurring_not_due refusal) ────

import worker_execute as we  # noqa: E402


def _from_now(minutes):
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
    return (now + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")


def _claim_post(pid="msg-turn-open-1", gid="g-370-09", expires_min=20, started_reply=False):
    tags = ["dev-plane-order", "turn-open", "pr-1445", gid, f"target:{gid}",
            f"expires:{_from_now(expires_min)}"]
    post = {"id": pid, "author": "alpha", "session_id": "", "channel": "coordination",
            "type": "directive", "text": f"TURN: Vinheim-Web-App PR 1445 -> dev ({gid}).",
            "reply_to": None, "timestamp": _from_now(-5), "tags": tags}
    return post


def _fake_board_run(monkeypatch, posts, rc=0):
    """Point board-read (via subprocess.run) at a canned post list."""
    class _P:
        returncode = rc
        stdout = "\n".join(json.dumps(p) for p in posts)
        stderr = ""
    monkeypatch.setattr(we.subprocess, "run", lambda *a, **k: _P())


def test_open_turn_allows_an_early_claim(monkeypatch):
    """An OPEN, unstarted TURN names the goal: the helper returns a reason
    string that claim_top forwards as --allow-early."""
    post = _claim_post()
    _fake_board_run(monkeypatch, [post])
    reason = we._open_turn_allow_early_reason("g-370-09")
    assert reason is not None
    assert "g-370-09" in reason and "msg-turn-open-1" in reason


def test_started_turn_allows_no_early_claim(monkeypatch):
    """A TURN with a TURN STARTED reply is taken: no reason, the claim is refused
    as before (the early allowance does not fight a started turn)."""
    post = _claim_post()
    started = {"id": "msg-turn-started-1", "text": "TURN STARTED: landing (g-370-09)",
               "reply_to": post["id"], "timestamp": _from_now(-3), "tags": []}
    _fake_board_run(monkeypatch, [post, started])
    assert we._open_turn_allow_early_reason("g-370-09") is None


def test_lapsed_turn_allows_no_early_claim(monkeypatch):
    """An EXPIRED TURN is a miss, not an open turn: no reason."""
    post = _claim_post(expires_min=-30)
    _fake_board_run(monkeypatch, [post])
    assert we._open_turn_allow_early_reason("g-370-09") is None


def test_board_fault_allows_no_early_claim(monkeypatch):
    """Fail-open: a board read that fails returns None, the claim proceeds
    exactly as before (the pre-fix refusal)."""
    _fake_board_run(monkeypatch, [], rc=1)
    assert we._open_turn_allow_early_reason("g-370-09") is None


def test_claim_once_forwards_allow_early(monkeypatch):
    """_claim_once(allow_early=...) puts --allow-early <reason> in the argv;
    without it the flag is absent (no behavior change for existing callers)."""
    calls = []
    class _P:
        returncode = 0
        stdout = ""
        stderr = ""
    def _cap(*argv, **kw):
        calls.append(argv[0])
        return _P()
    monkeypatch.setattr(we.subprocess, "run", _cap)
    we._claim_once("g-370-09", "alpha", "world", "")
    assert not any("--allow-early" in str(a) for a in calls[0])
    we._claim_once("g-370-09", "alpha", "world", "", allow_early="open turn msg-x")
    assert any("--allow-early" in str(a) for a in calls[1])


# ── the wiring: claim_top retries a recurring_not_due refusal with --allow-early ──

def _pending_row(gid="g-370-09"):
    return [{"goal_id": gid, "source": "world", "verdict": "pending", "recurring": True}]


def _refusal():
    class _P:
        returncode = 1
        stdout = ""
        stderr = '{"error": "recurring_not_due", "message": "interval not elapsed"}'
    return _P()


def _success():
    class _P:
        returncode = 0
        stdout = '{"goal": {"id": "g-370-09"}}'
        stderr = ""
    return _P()


def test_claim_top_retries_recurring_not_due_with_open_turn(tmp_path, monkeypatch, capsys):
    """The claim-side WIRING (): on a recurring_not_due refusal the
    walk's row is retried ONCE with --allow-early naming an open TURN, and the
    retry claims. A board with no open TURN leaves the refusal standing."""
    state = tmp_path / "agents" / "alpha" / "session"
    state.mkdir(parents=True)
    (state / "scorer-verdict.json").write_text(json.dumps({"top_goal_id": "g-370-09"}),
                                               encoding="utf-8")
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: None)
    monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, json.dumps(_pending_row()), ""))
    monkeypatch.setattr(we, "landed_hint", lambda goal_id, project_root=None: "")
    monkeypatch.setenv("MIND_SID", "sid-wiring")
    monkeypatch.setenv("MIND_AGENT", "alpha")

    calls = []
    board = _claim_post()  # an OPEN turn for 

    def _run(argv, **kw):
        # Both call sites pass ONE list argument (bash_cmd's argv), so flatten it:
        # argv[0] is [BASH, script, *args]; matching str(argv[0]) against a suffix
        # never fires (it is the list's repr, ending in "']").
        flat = list(argv[0]) if argv and isinstance(argv[0], (list, tuple)) else list(argv)
        calls.append(flat)
        # board-read call -> canned post list as JSONL (what board-read.sh --json
        # prints: one post object per line); claim call -> refusal then success
        if any(str(a).endswith("board-read.sh") for a in flat):
            class _Board:
                returncode = 0
                stdout = "\n".join(json.dumps(p) for p in [board])
                stderr = ""
            return _Board()
        class _ClaimFail:
            returncode = 1
            stdout = ""
            stderr = '{"error": "recurring_not_due"}'
        class _ClaimOk:
            returncode = 0
            stdout = '{"goal": {"id": "g-370-09"}}'
            stderr = ""
        # first claim attempt fails recurring_not_due; the retry (with --allow-early) succeeds
        res = _ClaimFail() if len(calls) == 1 else _ClaimOk()
        # _claim_once reads the wrapper's output back from the files it hands run() ()
        kw["stdout"].write(res.stdout)
        kw["stderr"].write(res.stderr)
        return res

    monkeypatch.setattr(we.subprocess, "run", _run)
    out_rc = we._main(["claim-top"])
    cap = capsys.readouterr()
    assert out_rc == 0, cap.out
    assert "CLAIMED g-370-09" in cap.out
    # The retry call carried --allow-early naming the open TURN:
    retry = [c for c in calls if any("--allow-early" in str(a) for a in c)]
    assert retry, calls
    assert any("msg-turn-open-1" in str(a) for a in retry[0])