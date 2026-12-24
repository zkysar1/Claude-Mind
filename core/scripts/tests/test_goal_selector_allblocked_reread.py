"""test_goal_selector_allblocked_reread.py --  regression.

Guards the verify-before-assuming re-read guard in goal-selector cmd_select.

A transient empty FIRST collection pass (e.g., a stale/partial OneDrive snapshot
of the WORLD aspirations.jsonl during sync) must NOT cause all_blocked to be
emitted when a fresh re-read finds candidates. Discovered alpha session-77:
the selector intermittently returned all_blocked (candidates:[], blocked_count:19)
while 124 candidates demonstrably existed; read_jsonl + collect_candidates were
proven deterministic on the settled file (8/8 and 12/12 probes). cmd_select was
declaring a NEGATIVE, work-gating conclusion from a single collection pass --
verify-before-assuming.md requires 2+ independent signals.

Pattern mirrors test_goal_selector_substantive_demotion.py: capture/restore
MIND_AGENT around the module-level import, then drive cmd_select with read_jsonl
mocked to control the world reads. Scoring is isolated so the assertions key on
the guard's branch (array vs all_blocked dict), not on the scoring arithmetic.
"""

from __future__ import annotations

import argparse
import importlib
import io
import json
import os
import sys
from contextlib import redirect_stdout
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


def _world_with_pending():
    """One active aspiration with a single pending, agent-eligible goal."""
    return [{
        "id": "asp-test", "status": "active",
        "goals": [{
            "id": "g-test-01", "title": "test pending goal",
            "status": "pending", "participants": ["agent"],
            "category": "test", "priority": "MEDIUM",
        }],
    }]


def _world_with_blocked():
    """One active aspiration whose only goal is hard-blocked (deferred far future)."""
    return [{
        "id": "asp-test", "status": "active",
        "goals": [{
            "id": "g-test-09", "title": "blocked goal",
            "status": "pending", "participants": ["agent"],
            "deferred_until": "2099-01-01T00:00:00",
        }],
    }]


def _run_cmd_select(monkeypatch, world_reads, agent_list):
    """Drive cmd_select with read_jsonl mocked. Returns (stdout, world_read_count).

    world_reads is a queue of return values for successive WORLD reads; when
    exhausted, returns []. Scoring helpers are stubbed so output is deterministic
    and the assertions isolate the guard branch.
    """
    world_q = list(world_reads)
    counter = {"world": 0}

    def _rj(path):
        if path == gs.WORLD_ASP_PATH:
            counter["world"] += 1
            return world_q.pop(0) if world_q else []
        if path == gs.AGENT_ASP_PATH:
            return list(agent_list)
        return []  # pipeline / archive

    monkeypatch.setattr(gs, "read_jsonl", _rj)
    monkeypatch.setattr(gs, "read_wm", lambda: {"slots": {}})
    monkeypatch.setattr(gs, "load_recent_class_completions", lambda window_size=20: [])
    monkeypatch.setattr(gs, "load_exploration_params", lambda: (0.0, 0.0))
    monkeypatch.setattr(gs, "score_goal", lambda c, wm, resolved, sc, **kw: {
        "goal_id": c["goal"]["id"], "aspiration_id": c["aspiration"]["id"], "source": c["source"],
        "title": c["goal"].get("title", ""), "score": 1.0,
        "recurring": bool(c["goal"].get("recurring")), "breakdown": {}, "raw": {}})
    monkeypatch.setattr(gs, "apply_substantive_demotion", lambda scored, cfg: None)
    monkeypatch.setattr(gs, "_record_strategy_application", lambda *a, **k: None)
    monkeypatch.setattr(gs, "AGENT_DIR", None)  # skip cross-agent collection branch

    buf = io.StringIO()
    with redirect_stdout(buf):
        gs.cmd_select(argparse.Namespace())
    return buf.getvalue(), counter["world"]


def test_transient_stale_first_read_recovers(monkeypatch):
    """First WORLD read is a STALE snapshot (non-empty but 0 candidates -- everything
    looks blocked/done), retry finds the pending goal -> NOT all_blocked.

    This is the exact incident shape from alpha session-77: the failing runs
    returned all_blocked with blocked_count>0 (world WAS loaded, just yielded 0
    candidates), not an empty queue. The first read is non-empty so the line-2079
    'no goals at all' early-return does NOT fire; control reaches the guard."""
    out, world_calls = _run_cmd_select(
        monkeypatch, world_reads=[_world_with_blocked(), _world_with_pending()], agent_list=[])
    parsed = json.loads(out)
    assert isinstance(parsed, list), "expected recovered candidate list, got: %r" % parsed
    assert any(g["goal_id"] == "g-test-01" for g in parsed), parsed
    assert world_calls == 2, "guard must re-read the WORLD file exactly once on empty-candidate first pass"


def test_genuine_all_blocked_still_emitted(monkeypatch):
    """Both reads have only a hard-blocked goal -> retry confirms -> all_blocked dict."""
    out, world_calls = _run_cmd_select(
        monkeypatch, world_reads=[_world_with_blocked(), _world_with_blocked()], agent_list=[])
    parsed = json.loads(out)
    assert isinstance(parsed, dict), "expected all_blocked dict, got: %r" % parsed
    assert parsed.get("all_blocked") is True
    assert parsed.get("blocked_count", 0) >= 1
    assert world_calls == 2, "genuine all-blocked still pays the second-signal re-read"


def test_stable_success_no_retry(monkeypatch):
    """First read already has candidates -> array, retry NOT consulted (one WORLD read)."""
    out, world_calls = _run_cmd_select(
        monkeypatch, world_reads=[_world_with_pending()], agent_list=[])
    parsed = json.loads(out)
    assert isinstance(parsed, list)
    assert any(g["goal_id"] == "g-test-01" for g in parsed)
    assert world_calls == 1, "no retry when the first pass already found candidates"


def test_empty_queue_no_goals_prints_empty_array(monkeypatch):
    """No world/agent goals at all -> '[]' (not all_blocked); retry also empty."""
    out, _ = _run_cmd_select(monkeypatch, world_reads=[[], []], agent_list=[])
    assert out.strip() == "[]", "no goals anywhere -> empty array, never all_blocked"


# --- : a character's Mind is told on stderr how to rest; stdout stays the answer ----------------------------

def _goals(**fields):
    return [{"id": "asp-test", "status": "active", "goals": [
        dict({"id": "g-test-09", "title": "sweep", "status": "pending", "participants": ["agent"]}, **fields)]}]


def _asked(monkeypatch, capsys, tmp_path, world, body="rowan-1"):
    """(stdout, stderr) of the select, for the Mind of the character `body`, with "" for the resident of a whole environment and
    with None for a Mind without a body."""
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda root=None: body is not None)
    monkeypatch.setattr(body_manners, "_own_key", lambda root: body)
    monkeypatch.setattr(gs, "_body_manners_filter", lambda: None)
    for name in ("world", "agent"):
        (tmp_path / name).mkdir(exist_ok=True)
        monkeypatch.setattr(gs, name.upper() + "_ASP_PATH", tmp_path / name / "aspirations.jsonl")
    (tmp_path / "world" / "aspirations.jsonl").write_text("".join(json.dumps(a) + "\n" for a in world), encoding="utf-8")
    out, _ = _run_cmd_select(monkeypatch, world_reads=[world, world], agent_list=[])
    return out, capsys.readouterr().err


@pytest.mark.parametrize("fields, due", [
    ({"status": "completed"}, ""), ({"recurring": True, "interval_hours": 9e5, "lastAchievedAt": "2026-12-19T12:00:00"}, "; next due: g-test-09"),
    ({"deferred_until": "2099-01-01T00:00:00"}, "; next due: g-test-09"), ({"blocked_by": ["g-test-10"]}, ""), (None, "")],
    ids=["all done", "a round that is not due", "one set aside", "one that waits on another", "empty queues"])
def test_an_answer_that_offers_nothing_says_how_a_characters_mind_rests(monkeypatch, capsys, tmp_path, fields, due):
    """HOLD sends a waiting Mind here, and run 5's got a bare [] and went round the loop again."""
    world = [] if fields is None else _goals(**fields)
    out, err = _asked(monkeypatch, capsys, tmp_path, world)
    assert ('[goal-selector] nothing is offered now. REST: Bash("bash core/scripts/body-manners.sh rest 500", timeout=600000), '
            'then the next round') in err and due in err
    for other in ("", None):  # a whole environment's resident has a body verb too, and makes work of its own instead
        answer = _asked(monkeypatch, capsys, tmp_path, world, body=other)
        assert "REST" not in out and answer[0] == out and "REST" not in answer[1]


def test_a_goal_on_offer_names_no_rest(monkeypatch, capsys, tmp_path):
    out, err = _asked(monkeypatch, capsys, tmp_path, _goals())
    assert [g["goal_id"] for g in json.loads(out)] == ["g-test-09"] and "REST" not in out + err


def test_the_goal_whose_aspire_waits_is_offered_and_the_rest_is_named(monkeypatch, capsys, tmp_path):
    """HOLD has the Mind pass over it. The answer on stdout stays what it was, and no other Mind reads the line."""
    from datetime import datetime, timedelta, timezone
    sent = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S")
    world = _goals(body_aspire={"phrase": "look at the well", "sent_at": sent})
    out, err = _asked(monkeypatch, capsys, tmp_path, world)
    assert [g["goal_id"] for g in json.loads(out)] == ["g-test-09"]
    assert ('[goal-selector] nothing is offered but the goal whose aspire waits. REST: Bash("bash core/scripts/body-manners.sh '
            'rest 500", timeout=600000), then the next round') in err
    for other in ("", None):
        assert "REST" not in _asked(monkeypatch, capsys, tmp_path, world, body=other)[1]


@pytest.mark.parametrize("body, marked", [("rowan-1", []), ("", [True]), (None, [True])],
                         ids=["a character", "a whole environment's resident", "no body"])
def test_a_rest_is_no_route_to_the_all_blocked_handler(monkeypatch, capsys, tmp_path, body, marked):
    """The marker of that route tells dry-spin-guard.py that a handler has to leave something behind. A rest leaves nothing, so a
    wake in its first two minutes would have met "=== DRY-SPIN GUARD ===" and one more sleep instead of the loop."""
    seen = []
    monkeypatch.setattr(gs, "_write_allblocked_marker", lambda: seen.append(True))
    out, _ = _asked(monkeypatch, capsys, tmp_path, _goals(deferred_until="2099-01-01T00:00:00"), body=body)
    assert json.loads(out)["all_blocked"] is True and seen == marked


def test_a_rest_that_cannot_be_worked_out_costs_the_answer_nothing(monkeypatch, capsys, tmp_path):
    import body_manners

    def broken(*a, **k):
        raise OSError("the queue does not read")
    monkeypatch.setattr(body_manners, "rest", broken)
    out, err = _asked(monkeypatch, capsys, tmp_path, _goals(status="completed"))
    assert out.strip() == "[]" and "REST" not in err and "Traceback" not in err
