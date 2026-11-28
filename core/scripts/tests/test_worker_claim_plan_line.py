"""claim-top tells the Body that a claim starts a new unit, whose plan is not the old one's.

A plan left open from an earlier unit rides every request after a new claim. Measured
2026-11-27 on 11 worker Bodies over 598 compactions since 11-24: at 107 of the 481 whose plan
named a goal, it named only goals other than the unit being worked, and one Body re-planned for
95 min around a goal it no longer held after its compaction summaries named that goal.

Pinned: a CLAIMED unit gets exactly one PLAN line naming it, right before the CLAIMED line, which
stays last; a HELD unit (this session's already) gets none; the line rides beside a landed-fix
hint and an oversized record's entry brief, and the whole output stays under the harness's cut.

Run:
    STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_worker_claim_plan_line.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

import worker_execute as we  # noqa: E402

GOAL = "g-900-01"
PLAN = we.NEW_UNIT_PLAN_LINE.format(gid=GOAL)


@pytest.fixture
def claim_top(tmp_path, monkeypatch, capsys):
    """claim-top over a stand-in walk and claim; returns (rc, stdout lines, stderr)."""
    state = tmp_path / "agents" / "alpha" / "session"
    state.mkdir(parents=True)
    (state / "scorer-verdict.json").write_text(json.dumps({"top_goal_id": GOAL}), encoding="utf-8")
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    assert str(we.agent_state_dir("alpha")).startswith(str(tmp_path))  # guard-7706
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: None)
    monkeypatch.setenv("MIND_SID", "worker-sid-plan-line")
    monkeypatch.setenv("MIND_AGENT", "alpha")

    def go(rows, record=None, landed=None):
        response = record or json.dumps({"id": GOAL, "status": "in-progress"})
        monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, json.dumps(rows), ""))
        monkeypatch.setattr(we, "_claim_once", lambda goal_id, agent, source, deviation: (0, response, ""))
        monkeypatch.setattr(we, "landed_commits",
                            lambda goal_id, project_root=None: (landed or {}).get(goal_id, []))
        rc = we._main(["claim-top"])
        cap = capsys.readouterr()
        return rc, cap.out.strip().splitlines(), cap.err

    return go


def test_a_claimed_unit_gets_one_plan_line_right_before_claimed(claim_top):
    rc, out, _ = claim_top([{"goal_id": GOAL, "source": "world", "verdict": "undetermined"}])
    assert rc == 0 and out[-1] == f"CLAIMED {GOAL}", "the verdict line stays last"
    assert out[-2] == PLAN
    assert sum(line.startswith("PLAN: ") for line in out) == 1
    assert PLAN.startswith(f"PLAN: {GOAL} is a new unit.") and f"start {GOAL} with a new plan" in PLAN


def test_a_held_unit_gets_no_plan_line(claim_top):
    rc, out, _ = claim_top([{"goal_id": GOAL, "source": "world", "verdict": "held"}])
    assert rc == 0 and out[-1] == f"HELD {GOAL}"
    assert not any(line.startswith("PLAN: ") for line in out)


def test_the_plan_line_rides_beside_a_landed_fix_hint(claim_top):
    landed = {GOAL: [("abc1234", "2026-09-28", "fix(g-900-01): the defect the goal names")]}
    rc, out, _ = claim_top([{"goal_id": GOAL, "source": "world", "verdict": "undetermined"}],
                           landed=landed)
    assert rc == 0 and out[-2:] == [PLAN, f"CLAIMED {GOAL}"]
    assert sum(line.startswith("[select-walk] LANDED ALREADY?") for line in out) == 1


def test_an_oversized_record_still_lands_under_the_cut_with_the_plan_line(claim_top):
    note = "\n\n".join(["original " * 600]
                       + [f"[appended:b{i}]\nMIDDLE-{i} " + "w " * 2_000 for i in range(10)]
                       + ["[appended:last]\nLEDGER-END"])
    big = json.dumps({"goal": {"id": GOAL, "status": "in-progress", "progress_note": note}})
    assert len(big) > we.ENTRY_BRIEF_TARGET
    rc, out, err = claim_top([{"goal_id": GOAL, "source": "world", "verdict": "undetermined"}],
                             record=big)
    assert rc == 0 and out[-2:] == [PLAN, f"CLAIMED {GOAL}"]
    assert out[0].startswith(f"ENTRY BRIEF {GOAL}:") and "LEDGER-END" in "\n".join(out)
    assert len("\n".join(out)) + len(err) < 30_000, "the whole output lands under the cut"
