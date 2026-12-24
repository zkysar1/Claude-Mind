"""The sweep's report names every flagged goal it did not file for, and why (, DEFECT 3).

`completed-not-committed-sweep.py --apply` used to report `investigate_created` and
nothing else about the filing step. Three outcomes left no row in the JSON:

  * OWNER-OPEN: a flagged or stranded goal already owned by an OPEN Investigate was
    skipped by a bare `continue`;
  * REFUSED: the daemon answered 4xx (the goal-duplication gate's verdict). One stderr
    line carried the bare HTTP status, so a working gate read as infrastructure
    breakage (guard-3819);
  * UNKNOWN OUTCOME: no HTTP answer (a read timeout), a 5xx, or a 2xx with no goal id.
    One stderr line; the add may have landed, and a re-send would then file a twin
    (guard-7133).

A report that reads stranded 2 against investigate_created 1 with no key naming the
difference was measured on live --apply runs between 2026-08-12 and 2026-11-15
(g-115-6009's progress notes). These tests pin the three rows, the class split that
tells a reader which of them is safe to re-send, and the accounting: every flagged
and every stranded goal lands in exactly one of created / suppressed / owner_open /
failed.

They drive `main()` through both lanes with every impure collaborator stubbed, the
way test_completed_not_committed_held_draft_dedup.py does, because the wiring is the
defect: the loops were correct, they just recorded nothing.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _rt  # noqa: E402  (the real RtError, which the stub below raises)

_spec = importlib.util.spec_from_file_location(
    "cnc_filing_report", CORE_SCRIPTS / "completed-not-committed-sweep.py")
cnc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cnc)


@pytest.fixture(autouse=True)
def _no_history_purge_state(monkeypatch):
    """main() scans nothing while a history purge is pending on the checkout it runs from, as a
    long-lived clone can be (g-378-19797). test_purge_twin.py covers that behaviour."""
    monkeypatch.setattr(cnc, "_purge_twin", None)


HEAD = "6b0d7b6e04d239c843e0f4576f2909cd2f1efa3e"
GOAL_SHA = "7896aa5470fd203e07798ac373b45448063ee75d"
FLAGGED = "g-363-244"
OWNER = "g-115-9001"
PR_URL = "https://example.invalid/pull/539"
ADD_GOAL = "POST /v1/aspirations/add-goal"


# ── doubles ─────────────────────────────────────────────────────────────────

class _RT:
    """Stands in for the daemon runtime. `exc` is raised, `result` is returned."""

    def __init__(self, exc=None, result=None):
        self.exc = exc
        self.result = {"id": "g-115-9999"} if result is None else result
        self.bodies = []

    def aspirations_add_goal(self, asp_id, body, source=None):
        self.bodies.append(body)
        if self.exc is not None:
            raise self.exc
        return self.result


def _gate_body(check="pending_queue", matched=("g-115-6009",)):
    """What the daemon's 400 carries when the goal-duplication gate blocks."""
    return json.dumps({
        "error": "goal_duplication_blocked",
        "gate": "goal-duplication-gate",
        "gate_output": {
            "would_block": True,
            "checks": [
                {"name": "recent_completions", "passed": True, "reason": "",
                 "matches": []},
                {"name": check, "passed": False, "reason": "overlap",
                 "matches": [{"goal_id": g, "title": "t"} for g in matched]},
            ],
            "reason": f"blocked by {check}",
        },
    })


def _refused(status=400, body=None):
    return _rt.RtError(f"daemon HTTP {status} for {ADD_GOAL}", status=status,
                       body=_gate_body() if body is None else body)


def _timeout():
    return _rt.RtError(f"daemon transport failure for {ADD_GOAL}: "
                       "TimeoutError('timed out'). Daemon-only: no CLI fallback.")


def _pr_record(head=HEAD, draft=True):
    return {"state": "OPEN", "number": 539, "url": PR_URL, "title": "privacy",
            "created_at": "2026-10-30T06:00:00", "merge_commit_sha": None,
            "draft": draft, "body": "", "head_sha": head}


def _goal():
    return {
        "id": FLAGGED, "_source": "world", "_aspiration_id": "asp-363",
        "status": "completed", "completed_at": "2026-11-01T06:00:00",
        "title": "privacy controls",
        "verification": {"outcomes": [f"commit {GOAL_SHA}"]},
    }


def _stranded_entry():
    """A stranded_open_pr entry built by the PRODUCTION path."""
    entry = cnc.classify_stranded(
        _goal(), datetime.datetime(2026, 11, 2, 12, 0, 0),
        sha_status={GOAL_SHA: True}, default_status={GOAL_SHA: False},
        pr_status={GOAL_SHA: _pr_record()})
    assert entry is not None and entry["reason"] == "stranded_open_pr"
    return entry


def _as_open_goal(body, status="pending", gid=OWNER):
    return {"id": gid, "status": status, "origin_signal": body["origin_signal"],
            "description": body["description"]}


def _run_main(monkeypatch, capsys, queue, rt, lane, output="json"):
    """Drive main() with every impure collaborator stubbed. `lane` picks which
    probe answers make the one goal classify: "flagged" (committed, on no remote
    branch) or "stranded" (on a remote branch, off the default, PR open). Returns
    the parsed report for json, the raw text for human."""
    now = datetime.datetime.now()
    fmt = lambda hours: (now - datetime.timedelta(hours=hours)).isoformat(
        timespec="seconds")
    goal = _goal()
    goal["completed_at"] = fmt(48)
    pr = dict(_pr_record(), created_at=fmt(40))
    stranded = lane == "stranded"
    monkeypatch.delenv("PRODUCT_REPO_ROOT", raising=False)
    monkeypatch.setattr(cnc, "_read_goals",
                        lambda source: [goal] + list(queue) if source == "world" else [])
    monkeypatch.setattr(cnc, "discover_candidate_repos", lambda: [])
    monkeypatch.setattr(cnc, "build_sha_status",
                        lambda goals, repos: {GOAL_SHA: stranded})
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
    monkeypatch.setattr(sys, "argv", ["completed-not-committed-sweep.py",
                                      "--apply", "--no-fetch", "--output", output])
    assert cnc.main() == 0
    text = capsys.readouterr().out
    return json.loads(text) if output == "json" else text


def _accounted(out):
    """Every flagged and stranded goal is in exactly one filing disposition."""
    dispositions = (len(out["investigate_created"])
                    + len(out["investigate_suppressed"])
                    + len(out["investigate_owner_open"])
                    + len(out["investigate_failed"]))
    return dispositions == out["flagged_count"] + out["stranded_count"]


# ── classify_filing_failure: pure ───────────────────────────────────────────

def test_a_gate_refusal_is_refused_and_names_the_gate_and_its_check():
    got = cnc.classify_filing_failure(_refused())
    assert got["class"] == "refused"
    assert got["error"] == "goal_duplication_blocked"
    assert got["http_status"] == 400
    assert got["failing_checks"] == ["pending_queue"]
    assert got["matched_goal_ids"] == ["g-115-6009"]


def test_only_failing_checks_are_named_not_every_check_the_gate_ran():
    got = cnc.classify_filing_failure(_refused())
    assert "recent_completions" not in got["failing_checks"]


def test_a_refusal_whose_body_is_not_json_is_still_refused():
    got = cnc.classify_filing_failure(_refused(body="not json at all"))
    assert got["class"] == "refused" and got["http_status"] == 400
    assert got["error"] == "" and got["failing_checks"] == []
    assert "not json at all" in got["detail"]


def test_a_4xx_that_is_not_the_duplication_gate_is_refused_too():
    body = json.dumps({"error": "operator_offload_blocked",
                       "gate": "operator-offload-gate", "gate_output": {}})
    got = cnc.classify_filing_failure(_refused(status=422, body=body))
    assert got["class"] == "refused" and got["error"] == "operator_offload_blocked"
    assert got["http_status"] == 422


def test_a_5xx_is_an_unknown_outcome_because_the_write_may_have_landed():
    got = cnc.classify_filing_failure(_refused(status=500, body='{"error":"internal_error"}'))
    assert got["class"] == "unknown_outcome" and got["http_status"] == 500


def test_a_read_timeout_is_an_unknown_outcome():
    got = cnc.classify_filing_failure(_timeout())
    assert got["class"] == "unknown_outcome"
    assert got["http_status"] is None
    assert "transport failure" in got["detail"]


def test_any_other_exception_is_an_unknown_outcome():
    got = cnc.classify_filing_failure(ValueError("boom"))
    assert got["class"] == "unknown_outcome"
    assert got["http_status"] is None and "boom" in got["detail"]


# ── _file_investigate: the out-parameter and the stderr line ────────────────

def test_a_refused_filing_fills_the_failure_and_the_stderr_names_the_gate(
        monkeypatch, capsys):
    monkeypatch.setattr(cnc, "_rt", _RT(exc=_refused()))
    failure = {}
    assert cnc._file_investigate(_stranded_entry(), failure=failure) is None
    assert failure["class"] == "refused"
    assert failure["failing_checks"] == ["pending_queue"]
    assert failure["origin_signal"].startswith(cnc.STRANDED_SIGNAL_PREFIX)
    err = capsys.readouterr().err
    # guard-3819's corollary: the gate's reason, never the bare HTTP status.
    assert "goal_duplication_blocked" in err and "pending_queue" in err
    assert "refused" in err


def test_a_timed_out_filing_is_an_unknown_outcome_in_the_failure_and_stderr(
        monkeypatch, capsys):
    monkeypatch.setattr(cnc, "_rt", _RT(exc=_timeout()))
    failure = {}
    assert cnc._file_investigate(_stranded_entry(), failure=failure) is None
    assert failure["class"] == "unknown_outcome"
    assert "unknown_outcome" in capsys.readouterr().err


def test_a_2xx_without_a_goal_id_is_an_unknown_outcome(monkeypatch):
    monkeypatch.setattr(cnc, "_rt", _RT(result={"warnings": ["x"]}))
    failure = {}
    assert cnc._file_investigate(_stranded_entry(), failure=failure) is None
    assert failure["class"] == "unknown_outcome" and failure["error"] == "no_goal_id"


def test_a_non_dict_response_is_an_unknown_outcome(monkeypatch):
    monkeypatch.setattr(cnc, "_rt", _RT(result=["not", "a", "dict"]))
    failure = {}
    assert cnc._file_investigate(_stranded_entry(), failure=failure) is None
    assert failure["class"] == "unknown_outcome" and failure["error"] == "no_goal_id"


def test_a_goal_value_that_is_not_a_dict_is_an_unknown_outcome_not_a_crash(
        monkeypatch):
    """The response read used to sit inside the try, so a malformed nested `goal`
    was caught there. It must still not escape as an exception."""
    monkeypatch.setattr(cnc, "_rt", _RT(result={"goal": "not-a-dict"}))
    failure = {}
    assert cnc._file_investigate(_stranded_entry(), failure=failure) is None
    assert failure["class"] == "unknown_outcome" and failure["error"] == "no_goal_id"


def test_a_goal_id_nested_under_goal_is_still_read(monkeypatch):
    monkeypatch.setattr(cnc, "_rt", _RT(result={"goal": {"id": "g-115-9998"}}))
    failure = {}
    assert cnc._file_investigate(_stranded_entry(), failure=failure) == "g-115-9998"
    assert failure == {}


def test_a_filed_goal_leaves_the_failure_empty(monkeypatch):
    monkeypatch.setattr(cnc, "_rt", _RT())
    failure = {}
    assert cnc._file_investigate(_stranded_entry(), failure=failure) == "g-115-9999"
    assert failure == {}


def test_the_failure_argument_is_optional(monkeypatch):
    """Existing callers pass only the entry."""
    monkeypatch.setattr(cnc, "_rt", _RT(exc=_timeout()))
    assert cnc._file_investigate(_stranded_entry()) is None


# ── _open_investigate / _existing_investigate ───────────────────────────────

def test_open_investigate_names_the_owner_and_existing_stays_a_strict_bool():
    body = {"origin_signal": cnc.qualified_signal(
        cnc.STRANDED_SIGNAL_PREFIX, FLAGGED, "world")}
    goals = [{"id": OWNER, "status": "pending", **body}]
    owner = cnc._open_investigate(FLAGGED, goals, cnc.STRANDED_SIGNAL_PREFIX)
    assert owner["id"] == OWNER and owner["status"] == "pending"
    assert cnc._existing_investigate(FLAGGED, goals, cnc.STRANDED_SIGNAL_PREFIX) is True
    goals[0]["status"] = "in-progress"
    assert cnc._open_investigate(FLAGGED, goals, cnc.STRANDED_SIGNAL_PREFIX)["id"] == OWNER
    goals[0]["status"] = "completed"
    assert cnc._open_investigate(FLAGGED, goals, cnc.STRANDED_SIGNAL_PREFIX) is None
    assert cnc._existing_investigate(FLAGGED, goals, cnc.STRANDED_SIGNAL_PREFIX) is False


# ── main(): the report, both lanes ──────────────────────────────────────────

def test_control_a_filed_goal_is_created_and_nothing_else(monkeypatch, capsys):
    for lane in ("flagged", "stranded"):
        out = _run_main(monkeypatch, capsys, [], _RT(), lane)
        assert out["investigate_created"] == ["g-115-9999"], lane
        assert out["investigate_owner_open"] == [], lane
        assert out["investigate_failed"] == [], lane
        assert _accounted(out), lane


def test_an_open_owner_is_reported_in_both_lanes(monkeypatch, capsys):
    for lane in ("flagged", "stranded"):
        first = _RT()
        _run_main(monkeypatch, capsys, [], first, lane)
        owner = _as_open_goal(first.bodies[0])
        second = _RT()
        out = _run_main(monkeypatch, capsys, [owner], second, lane)
        assert out["investigate_created"] == [] and second.bodies == [], lane
        assert out["investigate_failed"] == [], lane
        assert out["investigate_suppressed"] == [], lane
        assert len(out["investigate_owner_open"]) == 1, lane
        row = out["investigate_owner_open"][0]
        assert row["goal_id"] == FLAGGED and row["lane"] == lane
        assert row["owner"] == OWNER and row["owner_status"] == "pending"
        assert _accounted(out), lane


def test_a_refused_filing_is_reported_in_both_lanes(monkeypatch, capsys):
    for lane in ("flagged", "stranded"):
        rt = _RT(exc=_refused())
        out = _run_main(monkeypatch, capsys, [], rt, lane)
        assert out["investigate_created"] == [] and len(rt.bodies) == 1, lane
        assert len(out["investigate_failed"]) == 1, lane
        row = out["investigate_failed"][0]
        assert row["goal_id"] == FLAGGED and row["lane"] == lane
        assert row["class"] == "refused"
        assert row["error"] == "goal_duplication_blocked"
        assert row["http_status"] == 400
        assert row["failing_checks"] == ["pending_queue"]
        assert row["matched_goal_ids"] == ["g-115-6009"]
        assert row["origin_signal"] == rt.bodies[0]["origin_signal"]
        assert row["next"], lane
        assert _accounted(out), lane


def test_a_timed_out_filing_is_reported_as_unknown_and_says_to_read_back(
        monkeypatch, capsys):
    for lane in ("flagged", "stranded"):
        out = _run_main(monkeypatch, capsys, [], _RT(exc=_timeout()), lane)
        assert out["investigate_created"] == [], lane
        row = out["investigate_failed"][0]
        assert row["class"] == "unknown_outcome" and row["http_status"] is None, lane
        # The one instruction that keeps a re-send from filing a twin.
        assert "read the store back" in row["next"], lane
        assert _accounted(out), lane


def test_a_refusal_and_an_unknown_outcome_read_differently(monkeypatch, capsys):
    refused = _run_main(monkeypatch, capsys, [], _RT(exc=_refused()), "stranded")
    unknown = _run_main(monkeypatch, capsys, [], _RT(exc=_timeout()), "stranded")
    assert (refused["investigate_failed"][0]["next"]
            != unknown["investigate_failed"][0]["next"])


def test_the_new_keys_are_present_and_empty_when_nothing_was_applied(
        monkeypatch, capsys):
    """Without --apply nothing is filed, so no disposition rows exist; the keys
    still do, so a consumer never has to tell an absent key from an empty one."""
    monkeypatch.setattr(sys, "argv", ["completed-not-committed-sweep.py",
                                      "--no-fetch", "--output", "json"])
    for name, value in (("_read_goals", lambda source: []),
                        ("discover_candidate_repos", lambda: []),
                        ("build_sha_status", lambda goals, repos: {}),
                        ("build_sha_goalid_owners", lambda shas, repos: {}),
                        ("build_goalid_status", lambda *a, **k: {}),
                        ("build_superseded_status", lambda shas, repos: {}),
                        ("split_repo_names", lambda *a, **k: []),
                        ("build_reachability_status", lambda *a, **k: {}),
                        ("build_default_status", lambda shas, repos, refs: {}),
                        ("build_pr_status", lambda shas, repos: {}),
                        ("build_deploy_hold_status", lambda *a, **k: {}),
                        ("build_backport_status", lambda *a, **k: {}),
                        ("build_landed_elsewhere_status", lambda *a, **k: {})):
        monkeypatch.setattr(cnc, name, value)
    assert cnc.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out["applied"] is False
    assert out["investigate_owner_open"] == [] and out["investigate_failed"] == []


# ── main(): the human report an operator reads ──────────────────────────────

def test_human_report_names_the_open_owner(monkeypatch, capsys):
    first = _RT()
    _run_main(monkeypatch, capsys, [], first, "stranded")
    text = _run_main(monkeypatch, capsys, [_as_open_goal(first.bodies[0])],
                     _RT(), "stranded", output="human")
    line = next(ln for ln in text.splitlines()
                if ln.startswith("  [investigate_owner_open]"))
    assert FLAGGED in line and OWNER in line and "pending" in line
    assert "not re-filed" in line


def test_human_report_names_the_refusal_and_its_gate_reason(monkeypatch, capsys):
    text = _run_main(monkeypatch, capsys, [], _RT(exc=_refused()), "stranded",
                     output="human")
    line = next(ln for ln in text.splitlines()
                if ln.startswith("  [investigate_failed]"))
    assert FLAGGED in line and "refused" in line
    assert "goal_duplication_blocked" in line and "pending_queue" in line
    assert "g-115-6009" in line


def test_human_report_names_an_unknown_outcome_as_one(monkeypatch, capsys):
    text = _run_main(monkeypatch, capsys, [], _RT(exc=_timeout()), "flagged",
                     output="human")
    line = next(ln for ln in text.splitlines()
                if ln.startswith("  [investigate_failed]"))
    assert FLAGGED in line and "unknown_outcome" in line
    assert "read the store back" in line


def test_human_header_counts_every_disposition_when_applied(monkeypatch, capsys):
    text = _run_main(monkeypatch, capsys, [], _RT(exc=_refused()), "stranded",
                     output="human")
    header = text.splitlines()[0]
    assert "applied=True" in header
    for token in ("created=0", "suppressed=0", "owner_open=0", "failed=1"):
        assert token in header, (token, header)


# ── tier 3's clock: the carry ledger's expiries are naive UTC ────────────────

@pytest.mark.skipif(not hasattr(time, "tzset"), reason="no tzset on this platform")
def test_the_worker_ref_lane_runs_on_the_utc_clock_in_any_time_zone(monkeypatch, capsys):
    """The carry ledger (worker_ref_carries.py) writes expires_at in naive UTC, and
    worker-ref-consume.sh --check compares it with UTC. Tier 3 was handed the sweep's
    local clock, so outside TZ=UTC a lapsed hold still read as held and the lane stayed
    quiet (research repo mind-code-findings.md, entry 2026-12-15 midday ET, the stranded-
    ref sweep's carry check). The commit ages tier 3 computes are UTC too."""
    seen = []

    def capture(repos, refs, goals, now, *a, **k):
        seen.append(now)
        return ([], 0, [], [], None, [])
    monkeypatch.setattr(cnc, "build_worker_ref_stranded", capture)
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "PST+8"          # POSIX form: eight hours behind UTC, no tzdata needed
    time.tzset()
    try:
        _run_main(monkeypatch, capsys, [], _RT(), "flagged")
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()
    utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    assert len(seen) == 1
    assert abs((seen[0] - utc).total_seconds()) < 600, (seen[0], utc)
