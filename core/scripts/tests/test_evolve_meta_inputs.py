"""evolve-meta-inputs: aspirations-evolve Step 0.7's weakness filter and A/A
predicate, moved out of the model's hands (item 355 of the LLM-reduction
inventory). Injected runner only: no daemon, no live agent state."""
import importlib.util
import json
import os
import stat
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location("_evolve_meta_inputs_uut",
                                              SCRIPTS / "evolve-meta-inputs.py")
emi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(emi)

REPORT = """\
last_analyzed: '2026-12-01'
signal_baseline:
  captured_at: '2026-12-01T00:00:00'
weaknesses:
  - id: wk-001
    type: regression
    severity: HIGH
    status: active
    description: backpressure rolls back records
    first_detected: 2026-09-23
    times_confirmed: 4
    remediation: {proposed: x, applied: null, goal_id: null}
    evidence: {experience_ids: [exp-1, exp-2]}
  - {id: wk-002, severity: high, status: Active, description: lower-case spelling}
  - {id: wk-003, severity: HIGH, status: addressed}
  - {id: wk-004, severity: MEDIUM, status: active}
"""


def runner_for(active=(), completed=(), fail=None, raw=None, stuck=None, calls=None):
    """A fake meta-experiment.sh: `fail`/`raw` apply to the named list only."""
    def run(argv):
        if calls is not None:
            calls.append(list(argv))
        which = argv[-1].lstrip("-")
        if which == fail:
            return 3, "", "no daemon\nmeta-experiment.sh: daemon unreachable"
        if raw is not None and which == raw[0]:
            return 0, raw[1], ""
        exps = list(active if which == "active" else completed)
        out = {"count": len(exps), "experiments": exps}
        if stuck and which == "active":
            out["stuck"] = stuck
        return 0, json.dumps(out), ""
    return run


def run_main(tmp_path, capsys, runner, report_text=REPORT, name="weakness-report.yaml"):
    rep = tmp_path / name
    if report_text is not None:
        rep.write_text(report_text, encoding="utf-8")
    rc = emi.main(["--report", str(rep)], runner=runner)
    out = capsys.readouterr().out
    return rc, (json.loads(out) if out else None)


def test_selftest_passes(capsys):
    assert emi.main(["--selftest"]) == 0
    assert "selftest: ok" in capsys.readouterr().out


def test_only_high_active_rows_and_no_evidence(tmp_path, capsys):
    rc, d = run_main(tmp_path, capsys, runner_for())
    assert rc == 0 and d["errors"] == []
    assert [w["id"] for w in d["high_active"]] == ["wk-001", "wk-002"]
    first = d["high_active"][0]
    assert "evidence" not in first
    assert first["remediation"]["proposed"] == "x"
    assert first["first_detected"] == "2026-09-23"      # a YAML date prints as text
    assert d["weakness_report"]["status"] == "ok"
    assert d["weakness_report"]["total"] == 4


def test_absent_report_is_a_clean_skip(tmp_path, capsys):
    rc, d = run_main(tmp_path, capsys, runner_for(), report_text=None)
    assert rc == 0 and d["high_active"] == []
    assert d["weakness_report"]["status"] == "absent"


@pytest.mark.parametrize("text,why", [("weaknesses: [\n  - {id: wk-1\n", "unparseable"),
                                      ("signal_baseline: {}\n", "weaknesses"),
                                      ("- just a list\n", "weaknesses")])
def test_unreadable_report_exits_1_and_still_decides_aa(tmp_path, capsys, text, why):
    rc, d = run_main(tmp_path, capsys, runner_for(), report_text=text)
    assert rc == 1 and d["high_active"] is None
    assert d["weakness_report"]["status"] == "unreadable"
    assert len(d["errors"]) == 1 and why in d["errors"][0]
    assert d["aa"]["needed"] is True


def test_non_mapping_rows_are_counted_not_fatal(tmp_path, capsys):
    text = "weaknesses:\n  - oops\n  - {id: wk-9, severity: HIGH, status: active}\n"
    rc, d = run_main(tmp_path, capsys, runner_for(), report_text=text)
    assert rc == 0 and [w["id"] for w in d["high_active"]] == ["wk-9"]
    assert d["weakness_report"]["malformed"] == 1


AA_IN = {"id": "exp-1", "kind": "aa", "outcome": "aa_within_noise", "resolved": "2026-12-01T00:00:00"}


@pytest.mark.parametrize("active,completed,needed", [
    ([], [], True),
    ([{"id": "exp-2", "kind": "ab"}], [], False),
    ([{"id": "exp-2", "kind": "aa"}], [], False),
    ([], [AA_IN], False),
    ([], [dict(AA_IN, outcome="aa_false_signal")], False),
    ([], [dict(AA_IN, outcome="inconclusive")], True),
    ([], [{"id": "exp-3", "outcome": "adopted"}], True),
    ([], [{"id": "exp-4", "kind": "ab", "outcome": "aa_within_noise"}], True),
])
def test_aa_predicate(tmp_path, capsys, active, completed, needed):
    rc, d = run_main(tmp_path, capsys, runner_for(active, completed))
    assert rc == 0 and d["aa"]["needed"] is needed
    assert d["aa"]["reason"]


def test_completed_aa_lists_only_aa_rows(tmp_path, capsys):
    other = {"id": "exp-5", "kind": "ab", "outcome": "reverted"}
    _, d = run_main(tmp_path, capsys, runner_for([], [AA_IN, other]))
    assert d["aa"]["completed_aa"] == [{"id": "exp-1", "outcome": "aa_within_noise",
                                        "resolved": "2026-12-01T00:00:00"}]


def test_stuck_passes_through(tmp_path, capsys):
    stuck = [{"id": "exp-7", "age_hours": 60.0, "total_goals": 0}]
    _, d = run_main(tmp_path, capsys,
                    runner_for([{"id": "exp-7", "kind": "aa", "total_goals": 0}], [], stuck=stuck))
    assert d["aa"]["stuck"] == stuck
    assert d["aa"]["active"][0]["id"] == "exp-7"
    assert d["aa"]["needed"] is False


@pytest.mark.parametrize("kw,which", [
    ({"fail": "active"}, "active"),
    ({"fail": "completed"}, "completed"),
    ({"raw": ("active", "<html>")}, "active"),
    ({"raw": ("completed", json.dumps({"error": "x"}))}, "completed"),
])
def test_unread_list_leaves_aa_undecided(tmp_path, capsys, kw, which):
    rc, d = run_main(tmp_path, capsys, runner_for(**kw))
    assert rc == 1 and d["aa"]["needed"] is None
    assert len(d["errors"]) == 1 and f"list --{which}" in d["errors"][0]
    assert [w["id"] for w in d["high_active"]] == ["wk-001", "wk-002"]


def test_lists_are_read_through_meta_experiment_sh(tmp_path, capsys):
    calls = []
    run_main(tmp_path, capsys, runner_for(calls=calls))
    assert [c[-2:] for c in calls] == [["list", "--active"], ["list", "--completed"]]
    assert all(Path(c[-3]).name == "meta-experiment.sh" for c in calls)


def test_no_agent_and_no_report_is_usage(monkeypatch, capsys):
    monkeypatch.setattr(emi, "_default_report", lambda: None)
    called = []
    assert emi.main([], runner=lambda argv: called.append(argv)) == 2
    assert called == [] and capsys.readouterr().out == ""
    assert emi.main(["--bogus"]) == 2


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "evolve-meta-inputs.sh"
    lines = sh.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    body = [ln for ln in lines[1:] if not ln.startswith("#")]
    assert body == ['set -euo pipefail',
                    'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                    'cd "$PROJECT_ROOT"',
                    'source "$CORE_ROOT/scripts/_platform.sh"',
                    'exec python3 "$CORE_ROOT/scripts/evolve-meta-inputs.py" "$@"']
    assert os.stat(sh).st_mode & stat.S_IXUSR
    assert not os.stat(SCRIPTS / "evolve-meta-inputs.py").st_mode & stat.S_IXUSR


def test_evolve_step_0_7_makes_the_call():
    skill = (REPO / ".claude/skills/aspirations-evolve/SKILL.md").read_text(encoding="utf-8")
    step = skill.split("0.7. **Meta-Strategy Evaluation**", 1)[1].split("\n1. Read all state", 1)[0]
    assert "Bash: evolve-meta-inputs.sh" in step
    assert "agents/<agent>/weakness-report.yaml" in step     # verify-learning row 4481
    assert "IF result.aa.needed:" in step
    assert "meta-experiment.sh list --completed" not in step


# --- --context: Step 0.7's six fixed reads (item 436) ---------------------------

CONTEXT_CALLS = [
    ["velocity-window.sh", "--last", "20", "--json"],
    ["meta-impk.sh", "compute", "--window", "10"],
    ["meta-backpressure.sh", "cooldown-check", "--window", "20"],
    ["meta-dead-ends.sh", "read", "--active"],
    ["meta-read.sh", "credit-assignment.yaml", "--json"],
    ["meta-generations.sh", "status"],
]
CREDIT = {"version": 1, "assignments": [
    {"meta_change_id": "mc-3", "strategy_file": "goal-selection-strategy.yaml",
     "field": "weights.priority", "old_value": 1.0, "new_value": 1.2, "goals_measured": 14,
     "delta": 0.04, "isolated": True, "confidence": 0.8, "attribution_score": 0.032}]}
CONTEXT_OUT = {
    "velocity-window.sh": {"status": "ok", "window": 20, "mean": 0.41},
    "meta-impk.sh": {"series": "learning_value", "window": 10, "direction": "stable"},
    "meta-backpressure.sh": {"in_cooldown": [{"strategy_file": "a.yaml", "field": "x"}],
                             "cooldown_window": 20},
    "meta-dead-ends.sh": [{"id": "de-1", "status": "active"}],
    "meta-read.sh": CREDIT,
    "meta-generations.sh": {"current_generation": 4, "peak_generation": 2, "peak_score": 0.5},
}
KEYS = {"velocity-window.sh": "velocity", "meta-impk.sh": "impk",
        "meta-backpressure.sh": "cooldown", "meta-dead-ends.sh": "dead_ends",
        "meta-read.sh": "credit_assignment", "meta-generations.sh": "generations"}


def context_runner(calls=None, bad=None, outputs=None):
    """meta-experiment.sh as runner_for(); the six reads answer CONTEXT_OUT, except `bad`
    = (script, (rc, stdout, stderr))."""
    lists = runner_for()
    outs = dict(CONTEXT_OUT, **(outputs or {}))

    def run(argv):
        name = Path(argv[1]).name
        if calls is not None:
            calls.append([name] + list(argv[2:]))
        if name == "meta-experiment.sh":
            return lists(argv)
        if bad and name == bad[0]:
            return bad[1]
        return 0, json.dumps(outs[name]), ""
    return run


def run_context(tmp_path, capsys, runner):
    rep = tmp_path / "weakness-report.yaml"
    rep.write_text(REPORT, encoding="utf-8")
    rc = emi.main(["--report", str(rep), "--context"], runner=runner)
    return rc, json.loads(capsys.readouterr().out)


def test_context_runs_the_six_reads_after_the_two_lists(tmp_path, capsys):
    calls = []
    rc, d = run_context(tmp_path, capsys, context_runner(calls))
    assert rc == 0 and d["errors"] == []
    assert calls == [["meta-experiment.sh", "list", "--active"],
                     ["meta-experiment.sh", "list", "--completed"]] + CONTEXT_CALLS
    assert d["context"] == {KEYS[k]: v for k, v in CONTEXT_OUT.items()}
    assert d["context"]["credit_assignment"] == CREDIT       # the whole file, nothing dropped
    assert [w["id"] for w in d["high_active"]] == ["wk-001", "wk-002"]


def test_context_reads_go_through_the_wrappers_in_core_scripts(tmp_path, capsys):
    seen = []

    def run(argv):
        seen.append(argv)
        return context_runner()(argv)
    run_context(tmp_path, capsys, run)
    for argv in seen[2:]:
        script = Path(argv[1])
        assert script.parent == SCRIPTS and script.is_file(), argv


@pytest.mark.parametrize("script", sorted(KEYS))
@pytest.mark.parametrize("answer,why", [((3, "", "x\nno daemon"), "exit 3 no daemon"),
                                        ((2, "", ""), "exit 2"),
                                        ((0, "<html>", ""), "not JSON"),
                                        ((0, "", ""), "not JSON")])
def test_an_unread_context_source_is_null_and_named(tmp_path, capsys, script, answer, why):
    rc, d = run_context(tmp_path, capsys, context_runner(bad=(script, answer)))
    assert rc == 1
    assert d["context"][KEYS[script]] is None
    assert len(d["errors"]) == 1
    assert d["errors"][0].startswith(script + " ") and d["errors"][0].endswith(why)
    others = {k: v for k, v in d["context"].items() if k != KEYS[script]}
    assert all(v is not None for v in others.values())
    assert d["aa"]["needed"] is True and d["high_active"] is not None


@pytest.mark.parametrize("script,body", [("meta-dead-ends.sh", {"error": "x"}),
                                         ("meta-backpressure.sh", []),
                                         ("meta-generations.sh", "ok"),
                                         ("velocity-window.sh", None)])
def test_a_wrong_shape_is_null_never_a_confident_empty(tmp_path, capsys, script, body):
    rc, d = run_context(tmp_path, capsys, context_runner(outputs={script: body}))
    assert rc == 1 and d["context"][KEYS[script]] is None
    assert "top level is" in d["errors"][0] and d["errors"][0].startswith(script)


def test_a_read_empty_source_stays_empty(tmp_path, capsys):
    rc, d = run_context(tmp_path, capsys, context_runner(
        outputs={"meta-dead-ends.sh": [], "meta-read.sh": {},
                 "meta-backpressure.sh": {"in_cooldown": [], "cooldown_window": 20}}))
    assert rc == 0 and d["errors"] == []
    assert d["context"]["dead_ends"] == [] and d["context"]["credit_assignment"] == {}
    assert d["context"]["cooldown"]["in_cooldown"] == []


def test_without_context_there_is_no_context_key(tmp_path, capsys):
    calls = []
    rc, d = run_main(tmp_path, capsys, context_runner(calls))
    assert rc == 0 and "context" not in d
    assert [c[0] for c in calls] == ["meta-experiment.sh", "meta-experiment.sh"]


def test_context_errors_follow_the_list_errors(tmp_path, capsys):
    lists = runner_for(fail="active")
    inner = context_runner(bad=("meta-impk.sh", (3, "", "down")))

    def run(argv):
        return lists(argv) if Path(argv[1]).name == "meta-experiment.sh" else inner(argv)
    rc, d = run_context(tmp_path, capsys, run)
    assert rc == 1 and d["aa"]["needed"] is None
    assert len(d["errors"]) == 2 and "list --active" in d["errors"][0]
    assert d["errors"][1] == "meta-impk.sh compute --window 10: exit 3 down"


def test_evolve_step_0_7_folds_the_fixed_reads():
    skill = (REPO / ".claude/skills/aspirations-evolve/SKILL.md").read_text(encoding="utf-8")
    step = skill.split("0.7. **Meta-Strategy Evaluation**", 1)[1].split("\n1. Read all state", 1)[0]
    assert "Bash: evolve-meta-inputs.sh --context" in step
    for gone in ("Bash: velocity-window.sh", "Bash: meta-impk.sh", "Bash: meta-backpressure.sh",
                 "Bash: meta-dead-ends.sh", "Bash: meta-read.sh credit-assignment.yaml",
                 "Bash: meta-generations.sh", "Bash: meta-experiment.sh list --active"):
        assert gone not in step, gone
    # verify-learning rows 4442 / 4450 and test_meta_guarded_set / test_velocity_window
    for named in ("meta-backpressure.sh cooldown-check", "meta-dead-ends.sh read --active",
                  "velocity-window.sh --last 20 --json"):
        assert named in step, named
    assert "result.context.cooldown.in_cooldown" in step
    assert "FOR EACH row of result.aa.active" in step
    # the strategy files stay whole reads the model judges
    assert "Bash: meta-read.sh goal-selection-strategy.yaml" in step
    assert "Bash: meta-cat.sh improvement-instructions.md" in step
