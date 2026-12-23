#!/usr/bin/env python3
"""The summary outputs of the two strategic-scan audits (LLM-reduction item 376).

strategic-scan S4.5 calls `silent-gap-audit.py --output summary` and S4.6 calls
`skill-evaluate.py reconsolidation --summary`, so the model copies a few report lines
in place of reading each script's full JSON. These tests pin that:
  - each summary line carries the same counts and rows the JSON result does,
  - S4.6's COVERAGE-ONLY flag fires on each value check the skill names,
  - an unreadable input exits nonzero (a goal-store read failure, a blind goal store),
    never a clean-looking summary,
  - the JSON default is unchanged for every other caller.

Every impure part (daemon reads, filesystem detectors, filing) is stubbed; nothing
here reaches a daemon or writes a store.
"""
import argparse
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))


def _load(fname, modname):
    spec = importlib.util.spec_from_file_location(modname, CORE_SCRIPTS / fname)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sga = _load("silent-gap-audit.py", "silent_gap_audit_summary")
sa = _load("skill-attribution.py", "skill_attribution_summary")   # first: adds core/scripts
se = _load("skill-evaluate.py", "skill_evaluate_summary")


# --------------------------------------------------------------------------
# silent-gap-audit --output summary
# --------------------------------------------------------------------------

def _gap(detector, target, passed=True, summary=None):
    return {"detector": detector, "target": target,
            "summary": summary or f"store '{target}' has writers but ZERO readers",
            "evidence": {}, "severity": "medium", "dedup_tokens": [target],
            "rb245_passed": passed, "rb245_note": "note"}


def _stub_audit(monkeypatch, gaps, goals):
    """main() over canned goals and detector output; filing returns fake ids."""
    monkeypatch.setattr(sga, "_read_goals",
                        lambda source: [g for g in goals if g.get("_q", "world") == source])
    monkeypatch.setattr(sga, "load_domain_specs", lambda *a, **k: ((), (), ()))
    monkeypatch.setattr(sga, "build_reader_blob", lambda: ("", 0))
    monkeypatch.setattr(sga, "detect_written_never_read", lambda reader_blob=None: list(gaps))
    monkeypatch.setattr(sga, "detect_telemetry_stale", lambda specs=(): [])
    monkeypatch.setattr(sga, "detect_zero_input", lambda w, a, specs=(): [])
    monkeypatch.setattr(sga, "detect_never_invoked", lambda situational_re=None: [])
    counter = iter(range(1, 100))
    monkeypatch.setattr(sga, "file_investigate",
                        lambda gap, target_asp=None: "g-9-%d" % next(counter))


def _run_audit(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["silent-gap-audit.py", *argv])
    rc = sga.main()
    return rc, capsys.readouterr().out


# One gap already covered by an open goal, one rb-245-suppressed, seven NEW.
_GOALS = [{"id": "g-1-1", "status": "pending", "title": "covered-store.jsonl follow-up"}]
_GAPS = ([_gap("written-never-read", "covered-store.jsonl"),
          _gap("never-invoked", "quiet-skill", passed=False)]
         + [_gap("written-never-read", f"orphan-{i}.jsonl", summary="x" * 120) for i in range(7)])


def test_silent_gap_summary_lines_match_the_json_result(monkeypatch, capsys):
    _stub_audit(monkeypatch, _GAPS, _GOALS)
    rc, out = _run_audit(monkeypatch, capsys, "--apply", "--output", "json")
    assert rc == 0
    data = json.loads(out)                       # the default output is still JSON
    _stub_audit(monkeypatch, _GAPS, _GOALS)      # fresh filing ids for the second run
    rc, out = _run_audit(monkeypatch, capsys, "--apply", "--output", "summary")
    assert rc == 0
    lines = out.splitlines()
    assert lines == sga.summary_lines(data)
    assert lines[0] == (f">> Silent-gap audit: {data['new_gap_count']} NEW filed | "
                        f"{len(data['suppressed_dedup'])} dedup-suppressed | "
                        f"{len(data['suppressed_rb245'])} rb-245-suppressed")
    assert lines[0] == ">> Silent-gap audit: 7 NEW filed | 1 dedup-suppressed | 1 rb-245-suppressed"
    new_rows = [ln for ln in lines if ln.startswith("  NEW ")]
    assert len(new_rows) == 5                    # the skill's [:5] cap
    assert new_rows[0] == "  NEW [written-never-read] orphan-0.jsonl: " + "x" * 80
    assert [ln for ln in lines if ln.startswith("  filed ")] == [
        f"  filed {f['goal_id']} ({f['detector']}:{f['target']})" for f in data["filed"]]
    assert len(data["filed"]) == 7
    assert len(out) < len(json.dumps(data, indent=2))


def test_silent_gap_summary_common_case_is_one_line(monkeypatch, capsys):
    _stub_audit(monkeypatch, _GAPS[:2], _GOALS)
    rc, out = _run_audit(monkeypatch, capsys, "--apply", "--output", "summary")
    assert rc == 0
    assert out.splitlines() == [
        ">> Silent-gap audit: 0 NEW filed | 1 dedup-suppressed | 1 rb-245-suppressed"]


def test_silent_gap_summary_blind_goal_store_exits_nonzero(monkeypatch, capsys):
    _stub_audit(monkeypatch, [], [])
    rc, out = _run_audit(monkeypatch, capsys, "--output", "summary")
    assert rc == 1
    assert "BLIND: the goal store returned 0 goals" in out
    # The JSON default keeps today's behaviour on the same input (exit 0).
    rc, out = _run_audit(monkeypatch, capsys, "--output", "json")
    assert rc == 0 and json.loads(out)["new_gap_count"] == 0


def test_silent_gap_summary_read_failure_exits_one_and_prints_nothing(monkeypatch, capsys):
    def down(source, active=True):
        raise sga._rt.RtError("daemon down")

    monkeypatch.setattr(sga._rt, "aspirations_read", down)
    monkeypatch.setattr(sys, "argv", ["silent-gap-audit.py", "--output", "summary"])
    with pytest.raises(SystemExit) as exc:
        sga.main()
    assert exc.value.code == 1
    assert capsys.readouterr().out == ""


# --------------------------------------------------------------------------
# skill-evaluate reconsolidation --summary
# --------------------------------------------------------------------------

def _join(unknown=0, ratio=0.0084, ceiling=204, invocations=24237, classified=210):
    return {"per_skill": {}, "failing": [],
            "diary_coverage": {"per_agent": {"aa": {"diary_windows": 4}},
                               "invocations": invocations, "classifiable_ceiling": ceiling,
                               "ceiling_ratio": ratio, "classified_invocations": classified},
            "goal_status_check": {"oracle_goals": 9, "windows_cleared": 3, "failure_windows": 2,
                                  "failure_windows_status_unknown": unknown}}


def _stub_recon(monkeypatch, cands, join, goals=None, errors=None):
    goals = [{"id": "g-0-0", "status": "completed"}] if goals is None else goals
    monkeypatch.setattr(se, "_load_skill_attribution", lambda: types.SimpleNamespace(
        find_agent_dirs=lambda: ["aa"], parse_since=lambda s: None,
        read_goals=lambda: (goals, errors or []), goal_status_map=sa.goal_status_map,
        compute_join=lambda agents, since_dt=None, goal_status=None: join))
    monkeypatch.setattr(se, "read_yaml", lambda p: {"skills": {}})
    monkeypatch.setattr(se, "build_reconsolidation_candidates", lambda *a, **k: cands)
    counter = iter(range(1, 100))
    monkeypatch.setattr(se, "file_reconsolidation_investigate",
                        lambda c, target_asp=None: "g-8-%d" % next(counter))


def _args(**over):
    ns = dict(agent=None, since="", min_failures=2, min_fail_rate=0.2, apply=True,
              target_asp="asp-x", min_distinct_goals=2, max_file=1, summary=False)
    ns.update(over)
    return argparse.Namespace(**ns)


def _cand(skill, rate=0.8):
    return {"skill": skill, "failure_rate": rate, "distinct_failing_goals": 3,
            "reconsolidation_priority": 0.4, "recent_failing_goals": ["g-1-1", "g-1-2", "g-1-3", "g-1-4"]}


def test_reconsolidation_summary_lines_match_the_json_result(monkeypatch, capsys):
    cands = [_cand(f"skill-{i}") for i in range(7)]
    _stub_recon(monkeypatch, cands, _join())
    assert se.cmd_reconsolidation(_args()) is None      # JSON default: unchanged, no code
    data = json.loads(capsys.readouterr().out)
    _stub_recon(monkeypatch, cands, _join())
    assert se.cmd_reconsolidation(_args(summary=True)) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == se.reconsolidation_summary_lines(data)
    cov = data["diary_coverage"]
    assert lines[0] == ("COVERAGE-ONLY: no by counts; judge ceiling_ratio 0.0084 "
                        "(near 0 is coverage-only too)")
    assert lines[1] == (
        f">> Skill reconsolidation: {data['candidate_count']} candidate(s) | classifiable ceiling "
        f"{cov['classifiable_ceiling']}/{cov['invocations']} (ratio {cov['ceiling_ratio']}), "
        f"classified {cov['classified_invocations']} | {len(data['filed'])} NEW filed | "
        f"{len(data['suppressed_dedup'])} open-dedup | {len(data['suppressed_closed_recent'])} "
        f"closed-dedup | {len(data['deferred_by_cap'])} over cap")
    rows = [ln for ln in lines if ln.startswith("  [")]
    assert len(rows) == 5                                # the skill's [:5] cap
    assert rows[0] == ("  [skill-0] failure_rate=0.8 distinct_goals=3 priority=0.4 "
                       "recent=['g-1-1', 'g-1-2', 'g-1-3']")
    assert [ln for ln in lines if ln.startswith("  filed ")] == ["  filed g-8-1 (reconsolidate:skill-0)"]
    assert "over cap" in lines[1] and lines[1].endswith("| 6 over cap")


@pytest.mark.parametrize("join_kw, reason", [
    ({"unknown": 2}, "unknown windows 2"),
    ({"ratio": None, "ceiling": 0, "invocations": 0, "classified": 0}, "no invocations read"),
])
def test_reconsolidation_summary_flags_coverage_only(monkeypatch, capsys, join_kw, reason):
    _stub_recon(monkeypatch, [], _join(**join_kw))
    assert se.cmd_reconsolidation(_args(summary=True)) == 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first == "COVERAGE-ONLY: yes (%s)" % reason


def test_reconsolidation_summary_read_error_flags_refuses_and_exits_two(monkeypatch, capsys):
    _stub_recon(monkeypatch, [_cand("z")], _join(), errors=["world/archive: daemon down"])
    monkeypatch.setattr(se, "file_reconsolidation_investigate",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("filed while blind")))
    assert se.cmd_reconsolidation(_args(summary=True)) == 2
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "COVERAGE-ONLY: yes (read_errors 1: world/archive: daemon down)"
    assert lines[-1] == ("  --apply REFUSED, nothing filed: goal store unreadable: "
                         "world/archive: daemon down")


def test_reconsolidation_summary_without_apply_counts_no_filings(monkeypatch, capsys):
    _stub_recon(monkeypatch, [], _join())
    assert se.cmd_reconsolidation(_args(apply=False, summary=True)) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[1].endswith("| 0 NEW filed | 0 open-dedup | 0 closed-dedup | 0 over cap")
    assert len(lines) == 2


def test_reconsolidation_summary_flag_is_wired_and_main_exits_with_its_code(monkeypatch, capsys):
    _stub_recon(monkeypatch, [], _join(), errors=["agent/live: boom"])
    monkeypatch.setattr(sys, "argv", ["skill-evaluate.py", "reconsolidation", "--summary"])
    with pytest.raises(SystemExit) as exc:
        se.main()
    assert exc.value.code == 2
    assert capsys.readouterr().out.startswith("COVERAGE-ONLY: yes (read_errors 1: agent/live: boom)")
