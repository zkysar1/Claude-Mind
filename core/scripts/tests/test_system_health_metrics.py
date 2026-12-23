"""Tests for system-health-metrics.py (agent-completion-report Step 11).

Every read goes through an injected fake, so no daemon, working memory or
pipeline is touched."""

import importlib.util
import json
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
_spec = importlib.util.spec_from_file_location("system_health_metrics", SCRIPTS / "system-health-metrics.py")
shm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shm)

TODAY = date(2026, 12, 18)


class Fake:
    """Answers the four reads the script makes; None means the read fails."""

    def __init__(self, cands=(), loop_state=None, strat=None, debt=None, fail=()):
        self.cands, self.loop_state, self.strat, self.debt = cands, loop_state, strat, debt
        self.fail = set(fail)

    def __call__(self, cmd, stdin=None):
        j = " ".join(str(c) for c in cmd)
        for key, name in (("tree.py", "tree"), ("loop_state", "loop_state"),
                          ("reflection-strategy", "strat"), ("knowledge_debt", "debt")):
            if key in j:
                if name in self.fail:
                    return 1, "", "%s read failed" % name
                val = {"tree": list(self.cands), "loop_state": self.loop_state,
                       "strat": self.strat, "debt": self.debt}[name]
                return 0, json.dumps(val), ""
        raise AssertionError("unexpected command: " + j)


def _flow(resolvable=3, gated=7):
    return lambda: {"resolvable_active": resolvable, "time_gated_active": gated}


def _ls(routine=2, closes=10, distinct=4, drift=1):
    return {"goals_completed": distinct, "goals_completed_this_session": closes,
            "signals": {"routine_count_total": routine, "goals_since_last_tree_update": drift}}


def test_healthy_session_reports_every_reading():
    out = shm.collect(run=Fake(cands=[{"n": 1}, {"n": 2}], loop_state=_ls(),
                               strat={"roi_history": [{"session": i, "roi": 0.5} for i in range(8)]},
                               debt=[]), flow=_flow(), today=TODAY)
    assert out["decompose_candidate_count"] == 2
    assert out["encoding_drift"] == 1
    assert [e["session"] for e in out["reflection_roi"]] == [3, 4, 5, 6, 7]
    assert out["routine_ratio"] == 0.2
    assert (out["pipeline_flowing"], out["pipeline_time_gated"]) == (3, 7)
    assert out["knowledge_debt_count"] == 0 and out["knowledge_debt_oldest_age_days"] == 0
    assert out["overall"] == "HEALTHY" and out["concerns"] == [] and out["errors"] == []


def test_routine_ratio_divides_by_closes_not_distinct_goals():
    # zeta 2026-09-28: 21 routine closes, 25 distinct goals, 60 closes -> 0.35, not 0.84.
    out = shm.collect(run=Fake(loop_state=_ls(routine=21, closes=60, distinct=25), debt=[]),
                      flow=_flow(), today=TODAY)
    assert out["routine_ratio"] == 0.35
    assert out["overall"] == "HEALTHY"


def test_routine_ratio_falls_back_to_distinct_for_legacy_loop_state():
    ls = {"goals_completed": 10, "signals": {"routine_count_total": 8}}
    out = shm.collect(run=Fake(loop_state=ls, debt=[]), flow=_flow(), today=TODAY)
    assert out["routine_ratio"] == 0.8
    assert any("routine ratio 80%" in c for c in out["concerns"])


def test_between_sessions_reads_as_not_available():
    out = shm.collect(run=Fake(loop_state=None, debt=None), flow=_flow(), today=TODAY)
    assert out["encoding_drift"] == "N/A (between sessions)"
    assert out["routine_ratio"] == "N/A"
    assert out["overall"] == "HEALTHY"


def test_no_closes_reads_as_not_available():
    out = shm.collect(run=Fake(loop_state=_ls(routine=0, closes=0, distinct=0), debt=[]),
                      flow=_flow(), today=TODAY)
    assert out["routine_ratio"] == "N/A"


def test_missing_roi_history_is_not_initialized():
    for strat in (None, {}, {"roi_history": []}):
        out = shm.collect(run=Fake(strat=strat, debt=[]), flow=_flow(), today=TODAY)
        assert out["reflection_roi"] == "not initialized"


def test_knowledge_debt_counts_open_entries_and_sorts():
    debt = [
        {"node_key": "a", "priority": "LOW", "source_goal": "g-1", "created": "2026-12-10", "sessions_deferred": 1},
        {"node_key": "b", "priority": "HIGH", "source_goal": "g-2", "created": "2026-12-01", "sessions_deferred": 3},
        {"node_key": "c", "priority": "MEDIUM", "source_goal": "g-3", "created": "2026-11-18", "sessions_deferred": 3},
        {"node_key": "paid", "priority": "HIGH", "created": "2026-10-01", "sessions_deferred": 9, "resolved": True},
    ]
    out = shm.collect(run=Fake(debt=debt), flow=_flow(), today=TODAY)
    assert out["knowledge_debt_count"] == 3
    assert out["knowledge_debt_high"] == 1
    assert out["knowledge_debt_oldest_age_days"] == 30
    assert [e["node_key"] for e in out["knowledge_debt_entries"]] == ["c", "b", "a"]
    assert out["knowledge_debt_entries"][0] == {"node_key": "c", "priority": "MEDIUM", "source_goal": "g-3",
                                                 "age_days": 30, "sessions_deferred": 3}
    assert out["overall"] == "ATTENTION NEEDED"
    assert out["concerns"] == ["1 HIGH-priority knowledge debt item(s)"]


def test_knowledge_debt_caps_entries_at_five():
    debt = [{"node_key": "n%d" % i, "priority": "LOW", "created": "2026-12-17", "sessions_deferred": i}
            for i in range(8)]
    out = shm.collect(run=Fake(debt=debt), flow=_flow(), today=TODAY)
    assert out["knowledge_debt_count"] == 8
    assert [e["sessions_deferred"] for e in out["knowledge_debt_entries"]] == [7, 6, 5, 4, 3]


def test_attention_lists_each_concern_in_template_order():
    out = shm.collect(run=Fake(cands=[{}] * 51, loop_state=_ls(routine=9, closes=10, drift=3),
                               debt=[{"node_key": "x", "priority": "HIGH", "created": "2026-12-18"}]),
                      flow=_flow(), today=TODAY)
    assert out["overall"] == "ATTENTION NEEDED"
    assert [c.split()[0] for c in out["concerns"]] == ["51", "encoding", "routine", "1"]


def test_thresholds_are_exclusive_where_the_template_says_so():
    out = shm.collect(run=Fake(cands=[{}] * 50, loop_state=_ls(routine=7, closes=10, drift=2), debt=[]),
                      flow=_flow(), today=TODAY)
    assert out["overall"] == "HEALTHY"


def test_failed_reads_are_reported_and_the_rest_still_run():
    def broken_flow():
        raise RuntimeError("pipeline-read.sh unavailable")
    out = shm.collect(run=Fake(loop_state=_ls(), debt=[], fail={"tree", "strat"}), flow=broken_flow, today=TODAY)
    assert out["decompose_candidate_count"] is None
    assert out["reflection_roi"] == "not initialized"
    assert out["pipeline_flowing"] is None and out["pipeline_time_gated"] is None
    assert out["routine_ratio"] == 0.2
    assert len(out["errors"]) == 3
    assert any(e.startswith("pipeline flow:") for e in out["errors"])


def test_a_failed_working_memory_read_is_an_error_not_silence():
    out = shm.collect(run=Fake(fail={"loop_state", "debt"}), flow=_flow(), today=TODAY)
    assert out["encoding_drift"] == "N/A (between sessions)" and out["routine_ratio"] == "N/A"
    assert out["knowledge_debt_count"] == 0
    assert sorted(e.split(":")[0] for e in out["errors"]) == ["knowledge_debt", "loop_state"]


def test_flow_reuses_precheck_eval_classifier():
    src = (SCRIPTS / "system-health-metrics.py").read_text(encoding="utf-8")
    assert "cmd_hypothesis_health" in src
    pe = (SCRIPTS / "precheck-eval.py").read_text(encoding="utf-8")
    assert '"resolvable_active": len(resolvable_active)' in pe
    assert '"time_gated_active": len(time_gated_active)' in pe


def test_skill_step_11_runs_the_script():
    skill = (REPO / ".claude" / "skills" / "agent-completion-report" / "SKILL.md").read_text(encoding="utf-8")
    step = skill[skill.index("11. System Health Metrics"):skill.index("12. Outcome Delta")]
    assert "bash core/scripts/system-health-metrics.sh" in step
    assert "wm-read.sh" not in step and "pipeline-read.sh" not in step
    assert "Overall: {health.overall}" in skill
    assert "core/scripts/system-health-metrics.sh" in skill.split("---")[1]


def test_wrapper_is_executable_and_runs_the_script():
    sh = SCRIPTS / "system-health-metrics.sh"
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/system-health-metrics.py"' in sh.read_text(encoding="utf-8")
