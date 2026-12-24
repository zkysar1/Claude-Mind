"""A scoped `--apply` dedups against the whole queue, not the one scoped goal ().

`completed-not-committed-sweep.py --goal <id>` narrows the goals it CLASSIFIES to one
(g-115-3838). `main()` used to narrow the one list it had, so the filing step put its two
dedup questions to that one-goal list: "does an open Investigate already own this goal?"
(`_open_investigate`) and "does a completed Investigate hold the lease on this pull
request's head?" (`_completed_investigate_for_held_head`). Both look for OTHER goals, the
Investigates filed in the escalation aspiration, so a one-goal list could never answer
yes and every scoped `--apply` filed a duplicate HIGH Investigate. Measured on the
g-115-2571 sweep, occurrence 72: for one stranded goal the lease read g-115-16819 on the
full queue and None on the scoped list, for a second it read g-115-16820 and None, and the
scoped runs filed g-115-16861 and g-115-16862 over them (probe output:
world/audit-reports/g-115-2571/occ72-20261201/lease-probe.out).

These tests drive `main()` with `--apply --goal` the way
test_completed_not_committed_held_draft_dedup.py drives it unscoped, with every impure
collaborator stubbed, because the wiring is the defect: both predicates were right and
were handed the wrong list. They pin BOTH buckets of each disposition (guard-4374): the
row that names the owner AND an empty created list with nothing sent to the daemon, the
lease holding AND the lease expiring, the scope narrowing AND the dedup staying exact. A
control with no owner files exactly once, so a harness that cannot reach the filing path
cannot pass.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "cnc_scoped_apply_dedup", CORE_SCRIPTS / "completed-not-committed-sweep.py")
cnc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cnc)


@pytest.fixture(autouse=True)
def _no_history_purge_state(monkeypatch):
    """main() scans nothing while a history purge is pending on the checkout it runs from, as a
    long-lived clone can be (g-378-19797). test_purge_twin.py covers that behaviour."""
    monkeypatch.setattr(cnc, "_purge_twin", None)


LANES = ("flagged", "stranded")
HEAD = "6b0d7b6e04d239c843e0f4576f2909cd2f1efa3e"
FLAGGED = "g-363-244"
OTHER = "g-363-245"
SHAS = {FLAGGED: "7896aa5470fd203e07798ac373b45448063ee75d",
        OTHER: "1f0c2d9a8b7e6d5c4b3a29181716151413121110"}
OWNER = "g-115-9001"
DECOY = "g-115-9002"


# ── doubles ─────────────────────────────────────────────────────────────────

class _RT:
    """Stands in for the daemon runtime: every add answers with one new goal id."""

    def __init__(self):
        self.bodies = []

    def aspirations_add_goal(self, asp_id, body, source=None):
        self.bodies.append(body)
        return {"id": "g-115-9999"}


def _ago(**delta):
    return (datetime.datetime.now() - datetime.timedelta(**delta)).isoformat(
        timespec="seconds")


def _goal(gid):
    return {
        "id": gid, "_source": "world", "_aspiration_id": "asp-363",
        "status": "completed", "completed_at": _ago(hours=48),
        "title": "privacy controls",
        "verification": {"outcomes": [f"commit {SHAS[gid]}"]},
    }


def _pr_record(draft=True):
    return {"state": "OPEN", "number": 539, "url": "https://example.invalid/pull/539",
            "title": "privacy", "created_at": _ago(hours=40),
            "merge_commit_sha": None, "draft": draft, "body": "", "head_sha": HEAD}


def _as_investigate(body, status, gid=OWNER, completed_at=None):
    """A stored Investigate, built from the body the REAL writer sent, so the key and
    the head it names are the production ones."""
    goal = {"id": gid, "status": status, "origin_signal": body["origin_signal"],
            "description": body["description"]}
    if completed_at is not None:
        goal["completed_at"] = completed_at
    return goal


def _run_main(monkeypatch, capsys, queue, rt, lane, *, target=FLAGGED, draft=True):
    """Drive main() with every impure collaborator stubbed. The store holds TWO
    completed goals that classify the same way, so the --goal scope is observable;
    `queue` is whatever else sits beside them (the Investigates). `target` is the
    --goal id, None for a fleet run. `lane` picks the probe answers: "flagged"
    (committed, on no remote branch) or "stranded" (on a remote branch, off the
    default, pull request open). Returns the parsed json report."""
    stranded = lane == "stranded"
    pr = _pr_record(draft=draft)
    monkeypatch.delenv("PRODUCT_REPO_ROOT", raising=False)
    monkeypatch.setattr(
        cnc, "_read_goals",
        lambda source: ([_goal(FLAGGED), _goal(OTHER)] + list(queue)
                        if source == "world" else []))
    monkeypatch.setattr(cnc, "discover_candidate_repos", lambda: [])
    monkeypatch.setattr(cnc, "build_sha_status",
                        lambda goals, repos: {sha: stranded for sha in SHAS.values()})
    monkeypatch.setattr(cnc, "build_sha_goalid_owners", lambda shas, repos: {})
    monkeypatch.setattr(cnc, "build_goalid_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "build_superseded_status", lambda shas, repos: {})
    monkeypatch.setattr(cnc, "split_repo_names", lambda *a, **k: [])
    monkeypatch.setattr(cnc, "build_reachability_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "build_default_status",
                        lambda shas, repos, refs: {s: False for s in shas})
    monkeypatch.setattr(cnc, "build_pr_status",
                        lambda shas, repos: ({s: dict(pr) for s in shas}
                                             if stranded else {}))
    monkeypatch.setattr(cnc, "build_deploy_hold_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "build_backport_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "build_landed_elsewhere_status", lambda *a, **k: {})
    monkeypatch.setattr(cnc, "_rt", rt)
    argv = ["completed-not-committed-sweep.py", "--apply", "--no-fetch",
            "--output", "json"]
    if target:
        argv += ["--goal", target]
    monkeypatch.setattr(sys, "argv", argv)
    assert cnc.main() == 0
    return json.loads(capsys.readouterr().out)


def _filed_for(monkeypatch, capsys, lane, *, target=FLAGGED, draft=True):
    """The body the real writer sends for `target` when nothing owns it yet."""
    rt = _RT()
    _run_main(monkeypatch, capsys, [], rt, lane, target=target, draft=draft)
    assert len(rt.bodies) == 1, (lane, target)
    return rt.bodies[0]


# ── the control and the scope ───────────────────────────────────────────────

def test_control_a_scoped_apply_with_no_owner_files_exactly_once(monkeypatch, capsys):
    for lane in LANES:
        rt = _RT()
        out = _run_main(monkeypatch, capsys, [], rt, lane)
        assert out["scanned"] == 1, lane
        assert out["investigate_created"] == ["g-115-9999"], lane
        assert len(rt.bodies) == 1, lane
        assert out["investigate_owner_open"] == [], lane
        assert out["investigate_suppressed"] == [], lane
        assert out["investigate_failed"] == [], lane


def test_the_goal_flag_still_narrows_what_is_classified(monkeypatch, capsys):
    """The fix widened the list the dedup reads, not the list the sweep classifies:
    a fleet run sees both goals, a scoped run sees one and files one."""
    for lane in LANES:
        fleet = _RT()
        out = _run_main(monkeypatch, capsys, [], fleet, lane, target=None)
        assert out["scanned"] == 2 and len(fleet.bodies) == 2, lane
        scoped = _RT()
        out = _run_main(monkeypatch, capsys, [], scoped, lane)
        assert out["scanned"] == 1 and len(scoped.bodies) == 1, lane
        assert out["flagged_count"] + out["stranded_count"] == 1, lane
        signal = scoped.bodies[0]["origin_signal"]
        assert FLAGGED in signal and OTHER not in signal, lane


# ── the defect: the dedup must see the Investigates that sit beside the goal ─

def test_a_scoped_apply_reports_the_open_owner_instead_of_filing_again(
        monkeypatch, capsys):
    for lane in LANES:
        body = _filed_for(monkeypatch, capsys, lane)
        for status in ("pending", "in-progress"):
            owner = _as_investigate(body, status)
            rt = _RT()
            out = _run_main(monkeypatch, capsys, [owner], rt, lane)
            assert out["scanned"] == 1, (lane, status)
            assert out["investigate_created"] == [] and rt.bodies == [], (lane, status)
            assert out["investigate_suppressed"] == [], (lane, status)
            assert out["investigate_failed"] == [], (lane, status)
            assert len(out["investigate_owner_open"]) == 1, (lane, status)
            row = out["investigate_owner_open"][0]
            assert row["goal_id"] == FLAGGED and row["lane"] == lane, (lane, status)
            assert row["owner"] == OWNER and row["owner_status"] == status, (lane, status)


def test_a_scoped_apply_holds_the_lease_of_a_completed_investigate(
        monkeypatch, capsys):
    for draft in (True, False):
        body = _filed_for(monkeypatch, capsys, "stranded", draft=draft)
        done = _as_investigate(body, "completed", completed_at=_ago(hours=7))
        rt = _RT()
        out = _run_main(monkeypatch, capsys, [done], rt, "stranded", draft=draft)
        assert out["scanned"] == 1, draft
        assert out["investigate_created"] == [] and rt.bodies == [], draft
        assert out["investigate_owner_open"] == [], draft
        assert out["investigate_failed"] == [], draft
        assert len(out["investigate_suppressed"]) == 1, draft
        row = out["investigate_suppressed"][0]
        assert row["goal_id"] == FLAGGED and row["completed_investigate"] == OWNER, draft
        assert row["head_sha"] == HEAD and row["draft"] is draft, draft


def test_a_scoped_apply_files_again_once_the_lease_has_expired(monkeypatch, capsys):
    """The other bucket: reading the whole queue did not turn the lease into 'any
    completed Investigate suppresses' (guard-3419)."""
    body = _filed_for(monkeypatch, capsys, "stranded")
    lapsed = _ago(days=cnc.HELD_HEAD_LEASE_DAYS, hours=12)
    done = _as_investigate(body, "completed", completed_at=lapsed)
    rt = _RT()
    out = _run_main(monkeypatch, capsys, [done], rt, "stranded")
    assert out["investigate_created"] == ["g-115-9999"] and len(rt.bodies) == 1
    assert out["investigate_suppressed"] == [] and out["investigate_owner_open"] == []


def test_another_goals_investigate_does_not_suppress_a_scoped_apply(
        monkeypatch, capsys):
    """The other bucket for the owner check: the dedup reads the whole queue and
    still matches on the scoped goal's key alone."""
    for lane in LANES:
        theirs = _filed_for(monkeypatch, capsys, lane, target=OTHER)
        decoys = [_as_investigate(theirs, "pending", gid=DECOY)]
        if lane == "stranded":
            decoys.append(_as_investigate(theirs, "completed", gid="g-115-9003",
                                          completed_at=_ago(hours=7)))
        rt = _RT()
        out = _run_main(monkeypatch, capsys, decoys, rt, lane)
        assert out["investigate_created"] == ["g-115-9999"] and len(rt.bodies) == 1, lane
        assert out["investigate_owner_open"] == [], lane
        assert out["investigate_suppressed"] == [], lane
