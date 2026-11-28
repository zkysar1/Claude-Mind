"""test_goal_selector_root_bottleneck_agreement.py --  regression (, guard-2332).

goal-selector.sh blocked classifies one goal in TWO places. Its own row carries
collect_blocked's block_reason, rendered by _blocked_cause. Every goal waiting on it
carries a root_bottleneck produced by trace_root_bottleneck. The tracer used to read
only deferred_until, skill-infra and participants and to fall through to "READY", so a
goal held by a defer_reason (no deferred_until), a stored precondition, a candidate
tier, a hypothesis gate or a routing read DEFERRED / precondition_unmet / ... on its own
row and READY to its downstream: the label a triager reads as "selectable, go claim
it". Measured 2026-11-25 on the live selector: 7 of the 8 distinct READY-labelled
dependency roots were themselves blocked (g-353-02 measured 3 of 6 in August).

WHAT IS PINNED, one test per clause of the filing's verification block:

  1. THE INVARIANT, over the WHOLE output (outcome 1): every row whose root_bottleneck
     names ANOTHER goal that has its own row carries the same {goal_id, cause} pair as
     that row. _disagreements() asserts it across a fixture holding one root per class
     collect_blocked emits plus a two-hop chain, never by reading a sample.
  2. A goal deferred by defer_reason with no deferred_until is never READY to its
     downstream (outcome 2).
  3. Each class reads its own cause downstream and is not READY, parametrized, with the
     class asserted on the root's own row first so a fixture that stopped producing the
     class cannot pass silently. not_my_lane is the runner-relative member (guard-6445).
  4. An explicit block with an unmet edge roots to that dependency, own row and chain
     alike (g-115-10465 behavior, preserved by the extraction).
  5. POSITIVE CONTROLS: an unblocked root still reads READY and an in-progress root
     still reads IN PROGRESS, so the fix has not turned every label into a block reason.
  6. A bottlenecks[] group's cause does not depend on which row the group saw first.
  7. The checker itself can fail: a planted disagreement is detected.
  8. _blocked_cause keeps the label vocabulary consumers read (agent-completion-report
     prints it as [cause]; npc-composition-sweep keeps it on each cluster).

Harness mirrors test_goal_selector_blocked_by_reason.py (monkeypatch read_jsonl /
read_wm / _get_runner_capabilities, redirect stdout) and stubs predicate.evaluate_all
the way test_goal_selector_staged_preconditions.py does. No subprocess, no tmp world,
no daemon.
"""

from __future__ import annotations

import argparse
import copy
import importlib
import io
import json
import os
import sys
from contextlib import redirect_stdout
from datetime import datetime, timedelta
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

import predicate  # noqa: E402  (collect_blocked imports evaluate_all at call time)

_NOW = datetime.now()
FUTURE = (_NOW + timedelta(hours=6)).isoformat(timespec="seconds")
FUTURE_DATE = (_NOW + timedelta(days=3)).date().isoformat()
RECENT = _NOW.isoformat(timespec="seconds")

# (root id, block_reason on the root's own row, downstream id)
CLASS_ROOTS = [
    ("g-910-01", "deferred", "g-910-02"),             # defer_reason, NO deferred_until
    ("g-910-03", "deferred", "g-910-04"),             # future deferred_until
    ("g-910-05", "precondition_unmet", "g-910-06"),
    ("g-910-07", "hypothesis_gate", "g-910-08"),
    ("g-910-09", "not_my_lane", "g-910-10"),          # runner-relative (guard-6445)
    ("g-910-11", "candidate_tier", "g-910-12"),
    ("g-910-13", "explicit_status", "g-910-14"),      # explicit block, no unmet edge
]


def _goal(gid, **kw):
    g = {"id": gid, "title": "goal %s" % gid, "status": "pending",
         "priority": "MEDIUM", "participants": ["agent"], "category": "test"}
    g.update(kw)
    return g


def _goals():
    """Every downstream is listed BEFORE its root, so a group's first-seen row is the
    downstream's: the order the old code mislabelled."""
    return [
        _goal("g-910-02", blocked_by=["g-910-01"]),
        _goal("g-910-01", defer_reason="waiting on an external party",
              defer_reason_set_at=RECENT),
        _goal("g-910-04", blocked_by=["g-910-03"]),
        _goal("g-910-03", deferred_until=FUTURE, defer_reason="clock gate"),
        _goal("g-910-06", blocked_by=["g-910-05"]),
        _goal("g-910-05", verification={"preconditions": [
            {"id": "pc-910-05", "type": "command_succeeds",
             "command": "bash core/scripts/never-true.sh"}]}),
        _goal("g-910-08", blocked_by=["g-910-07"]),
        _goal("g-910-07", resolves_no_earlier_than=FUTURE_DATE),
        _goal("g-910-10", blocked_by=["g-910-09"]),
        _goal("g-910-09", requires_capability=["ml-deps"]),
        _goal("g-910-12", blocked_by=["g-910-11"]),
        _goal("g-910-11", status="candidate"),
        _goal("g-910-14", blocked_by=["g-910-13"]),
        _goal("g-910-13", status="blocked", defer_reason="waiting on an external party"),
        # an explicit block WITH an unmet edge: its own row roots to the dependency
        _goal("g-910-16", blocked_by=["g-910-15"]),
        _goal("g-910-15", status="blocked", blocked_by=["g-910-03"]),
        # a two-hop chain ending at the text-deferred root
        _goal("g-910-22", blocked_by=["g-910-21"]),
        _goal("g-910-21", blocked_by=["g-910-01"]),
        # positive controls: an unblocked root and an in-progress root
        _goal("g-910-18", blocked_by=["g-910-17"]),
        _goal("g-910-17"),
        _goal("g-910-20", blocked_by=["g-910-19"]),
        _goal("g-910-19", status="in-progress", claimed_by="alpha"),
    ]


def _failing_eval(preds, mode="fail_fast", include_skippable=True, **kw):
    return [predicate.PredicateResult(passed=False, type=p.get("type", "command_succeeds"),
                                      predicate_id=p.get("id")) for p in preds]


def _run(monkeypatch, goals):
    asps = [{"id": "asp-910", "status": "active", "priority": "MEDIUM", "goals": goals}]

    def _rj(path):
        return asps if str(path) == str(gs.WORLD_ASP_PATH) else []

    monkeypatch.setattr(gs, "AGENT_NAME", "alpha")
    monkeypatch.setattr(gs, "read_jsonl", _rj)
    monkeypatch.setattr(gs, "read_wm", lambda: {"slots": {}})
    monkeypatch.setattr(gs, "_get_runner_capabilities", lambda: {"git-push"})
    monkeypatch.setattr(predicate, "evaluate_all", _failing_eval)
    buf = io.StringIO()
    with redirect_stdout(buf):
        gs.cmd_blocked(argparse.Namespace())
    return json.loads(buf.getvalue())


def _by_id(parsed):
    return {r["goal_id"]: r for r in parsed["blocked_goals"]}


def _disagreements(parsed):
    """Rows whose root_bottleneck names ANOTHER goal that has its own row, and the
    two {goal_id, cause} pairs differ. Returns (disagreements, compared pairs)."""
    rows = _by_id(parsed)
    bad, compared = [], []
    for r in parsed["blocked_goals"]:
        rb = r["root_bottleneck"]
        root = rb["goal_id"]
        if root == r["goal_id"] or root not in rows:
            continue
        compared.append((r["goal_id"], root))
        if rows[root]["root_bottleneck"] != rb:
            bad.append({"row": r["goal_id"], "root": root, "traced": rb["cause"],
                        "own": rows[root]["root_bottleneck"]["cause"]})
    return bad, compared


def test_root_bottleneck_agrees_with_the_roots_own_row(monkeypatch):
    parsed = _run(monkeypatch, _goals())
    bad, compared = _disagreements(parsed)
    assert bad == [], bad
    # Not vacuous: every class's downstream, the explicit-with-edge pair and the
    # two-hop chain were actually compared.
    expected = {(down, root) for root, _, down in CLASS_ROOTS}
    expected |= {("g-910-21", "g-910-01"), ("g-910-22", "g-910-01"),
                 ("g-910-15", "g-910-03"), ("g-910-16", "g-910-03")}
    assert expected <= set(compared), sorted(expected - set(compared))


def test_defer_reason_without_deferred_until_is_not_ready_downstream(monkeypatch):
    rows = _by_id(_run(monkeypatch, _goals()))
    assert rows["g-910-01"]["block_reason"] == "deferred"
    assert "deferred_until" not in rows["g-910-01"]   # the text-defer-only shape
    down = rows["g-910-02"]["root_bottleneck"]
    assert down["goal_id"] == "g-910-01"
    assert down["cause"] != "READY" and down["cause"].startswith("DEFERRED"), down


@pytest.mark.parametrize("root,reason,down", CLASS_ROOTS)
def test_each_class_reads_its_own_cause_downstream(monkeypatch, root, reason, down):
    rows = _by_id(_run(monkeypatch, _goals()))
    assert rows[root]["block_reason"] == reason, rows[root]["block_reason"]
    traced = rows[down]["root_bottleneck"]
    assert traced == rows[root]["root_bottleneck"], (traced, rows[root]["root_bottleneck"])
    assert traced["cause"] != "READY", traced


def test_explicit_block_with_unmet_edge_roots_to_the_dependency(monkeypatch):
    rows = _by_id(_run(monkeypatch, _goals()))
    dep = rows["g-910-03"]["root_bottleneck"]
    assert rows["g-910-15"]["block_reason"] == "explicit_status"
    assert rows["g-910-15"]["root_bottleneck"] == dep     # : own row
    assert rows["g-910-16"]["root_bottleneck"] == dep     # and a chain through it


def test_two_hop_chain_reports_the_end_of_the_chain(monkeypatch):
    rows = _by_id(_run(monkeypatch, _goals()))
    end = rows["g-910-01"]["root_bottleneck"]
    assert rows["g-910-21"]["root_bottleneck"] == end
    assert rows["g-910-22"]["root_bottleneck"] == end


def test_unblocked_roots_keep_their_walk_labels(monkeypatch):
    rows = _by_id(_run(monkeypatch, _goals()))
    assert "g-910-17" not in rows and "g-910-19" not in rows
    assert rows["g-910-18"]["root_bottleneck"] == {"goal_id": "g-910-17", "cause": "READY"}
    assert rows["g-910-20"]["root_bottleneck"] == {"goal_id": "g-910-19", "cause": "IN PROGRESS"}


def test_bottleneck_group_cause_does_not_depend_on_row_order(monkeypatch):
    fwd = _run(monkeypatch, _goals())
    rev = _run(monkeypatch, list(reversed(_goals())))
    f = {b["goal_id"]: b["cause"] for b in fwd["bottlenecks"]}
    r = {b["goal_id"]: b["cause"] for b in rev["bottlenecks"]}
    assert f == r, {k: (f.get(k), r.get(k)) for k in set(f) | set(r) if f.get(k) != r.get(k)}
    own = {gid: row["root_bottleneck"]["cause"] for gid, row in _by_id(fwd).items()}
    for gid, cause in f.items():
        if gid in own:
            assert cause == own[gid], (gid, cause, own[gid])


def test_invariant_checker_detects_a_planted_disagreement(monkeypatch):
    parsed = _run(monkeypatch, _goals())
    assert _disagreements(parsed)[0] == []                # control: clean as produced
    planted = copy.deepcopy(parsed)
    for r in planted["blocked_goals"]:
        if r["goal_id"] == "g-910-02":
            r["root_bottleneck"]["cause"] = "READY"
    bad, _ = _disagreements(planted)
    assert [b["row"] for b in bad] == ["g-910-02"], bad


@pytest.mark.parametrize("entry,expected", [
    ({"block_reason": "infrastructure", "block_detail": "service blocked: down"},
     "service blocked: down"),
    ({"block_reason": "infrastructure"}, "INFRA"),
    ({"block_reason": "deferred", "deferred_until": "2026-01-01T00:00:00"},
     "DEFERRED until 2026-01-01T00:00:00"),
    ({"block_reason": "deferred"}, "DEFERRED until ?"),
    ({"block_reason": "hypothesis_gate", "block_detail": "Not before 2026-12-01"},
     "Not before 2026-12-01"),
    ({"block_reason": "hypothesis_gate"}, "hypothesis gate"),
    ({"block_reason": "explicit_status", "block_detail": "No reason given"},
     "No reason given"),
    ({"block_reason": "explicit_status"}, "explicit block"),
    ({"block_reason": "precondition_unmet", "block_detail": "Preconditions unmet: x"},
     "precondition_unmet"),
    ({"block_reason": "routed_to_agent"}, "routed_to_agent"),
])
def test_blocked_cause_label_vocabulary(entry, expected):
    assert gs._blocked_cause(entry) == expected
