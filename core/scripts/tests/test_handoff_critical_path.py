"""handoff-critical-path: consolidation Step 9's critical_path, built by script.

Pins the Step 9 cause ladder (g-115-5810, from g-115-3361) now that it lives in
code: defer_reason verbatim for a deferred pending root; blocker_ref.why, then
type:external_id, then blocked_by (a bare-string blocker_ref counts), then
blocked_since for a blocked root; the selector's own label otherwise. Also pins
the {} rule (only when the selector counts 0 blocked goals), the ranking taken
from the selector, blocked_fraction, the exit-2 error JSON, and that Step 9 calls
the script. No daemon: the goal reader is replaced.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("hcp", SCRIPTS / "handoff-critical-path.py")
hcp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hcp)


def blocked(bottlenecks, total_blocked, total_active=20):
    return {"bottlenecks": bottlenecks,
            "summary": {"total_blocked": total_blocked, "total_active_goals": total_active,
                        "bottleneck_count": len(bottlenecks)}}


def bn(goal_id, downstream, cause="explicit block", title=None):
    return {"goal_id": goal_id, "title": title or goal_id, "aspiration_id": "asp-1",
            "cause": cause, "downstream_count": downstream, "downstream_ids": []}


def reader(records):
    return lambda gid: records.get(gid)


def test_cause_ladder_for_a_blocked_root():
    cases = [
        ({"status": "blocked", "blocker_ref": {"why": "waiting on the vendor's key", "type": "t", "external_id": "x"}},
         ("waiting on the vendor's key", "blocker_ref.why")),
        ({"status": "blocked", "blocker_ref": {"type": "partner-response", "external_id": "g-326-118"}},
         ("partner-response:g-326-118", "blocker_ref.type")),
        ({"status": "blocked", "blocker_ref": "g-9-01", "blocked_by": ["g-9-02"]},
         ("blocked by g-9-02, g-9-01", "blocked_by")),
        ({"status": "blocked", "blocked_since": "2026-12-01T10:00:00"},
         ("blocked since 2026-12-01T10:00:00", "blocked_since")),
        ({"status": "blocked"}, ("status: blocked", "status")),
    ]
    for goal, want in cases:
        assert hcp.cause_for(goal, "selector label") == want, goal


def test_deferred_pending_root_quotes_defer_reason_and_others_keep_the_selector_label():
    assert hcp.cause_for({"status": "pending", "defer_reason": "human_blocked: needs the owner's key"}, "DEFERRED") == \
        ("human_blocked: needs the owner's key", "defer_reason")
    assert hcp.cause_for({"status": "in-progress"}, "IN PROGRESS") == ("IN PROGRESS", "selector")
    assert hcp.cause_for(None, "BLOCKED (status)") == ("BLOCKED (status)", "selector")


def test_empty_object_only_when_nothing_is_blocked():
    assert hcp.build(blocked([], 0), reader({})) == {}
    out = hcp.build(blocked([], 3), reader({}))
    assert out["primary_blocker"] is None and out["total_blocked"] == 3


def test_ranking_comes_from_the_selector_and_top_caps_it():
    b = blocked([bn("g-1-01", 9), bn("g-1-02", 4), bn("g-1-03", 1)], total_blocked=14, total_active=40)
    recs = {"g-1-01": {"id": "g-1-01", "status": "blocked", "blocked_by": ["g-2-01"]}}
    out = hcp.build(b, reader(recs), top=2)
    assert [r["goal_id"] for r in out["top_bottlenecks"]] == ["g-1-01", "g-1-02"]
    assert out["primary_blocker"]["goal_id"] == "g-1-01"
    assert out["primary_blocker"]["cause"] == "blocked by g-2-01"
    assert out["primary_blocker"]["downstream_count"] == 9
    assert out["top_bottlenecks"][1]["cause_source"] == "selector"
    assert out["blocked_fraction"] == 0.35


def test_zero_active_goals_gives_a_null_fraction():
    out = hcp.build(blocked([bn("g-1-01", 0)], 1, total_active=0), reader({}))
    assert out["blocked_fraction"] is None


def _cli(*args):
    return subprocess.run([sys.executable, str(SCRIPTS / "handoff-critical-path.py"), *args],
                          capture_output=True, text=True, timeout=30)


def test_cli_reads_a_blocked_file_and_errors_as_json(tmp_path):
    f = tmp_path / "blocked.json"
    f.write_text(json.dumps(blocked([], 0)), encoding="utf-8")
    r = _cli("--blocked-file", str(f))
    assert r.returncode == 0 and json.loads(r.stdout) == {}
    bad = tmp_path / "bad.json"
    bad.write_text("not json", encoding="utf-8")
    r = _cli("--blocked-file", str(bad))
    assert r.returncode == 2 and "error" in json.loads(r.stdout)


def test_step_9_calls_the_script_and_keeps_no_hand_ladder():
    skill = (REPO / ".claude" / "skills" / "aspirations-consolidate" / "SKILL.md").read_text(encoding="utf-8")
    step9 = skill.split("9. Write Continuation Handoff:", 1)[1].split("9.5. **Transfer Profile Update**", 1)[0]
    assert "handoff-critical-path.sh" in step9
    assert "never `{}`" in step9
    assert "Critical-path sourcing convention" not in step9
