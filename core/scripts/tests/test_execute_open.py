"""Tests for execute-open.py: runners are injected, no probe, push or registry read runs."""
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "execute-open.py"
spec = importlib.util.spec_from_file_location("execute_open", SCRIPT)
eo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eo)


class Runner:
    def __init__(self, out=None, fail=()):
        self.calls, self.fail = [], set(fail)
        self.out = {"target-state-probe.sh": json.dumps({"probe": {"verdict": "absent"}, "summary": "s"}),
                    "load-conventions.sh": "", "iteration-push.sh": "",
                    "unblock-intake-probe.sh": json.dumps({"status": "skipped"}),
                    "forged-skill-surface.py": "FORGED SKILLS ALREADY EXIST\n/a — b\n"}
        self.out.update(out or {})

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script in self.fail:
            raise OSError("boom")
        return subprocess.CompletedProcess([], 0, self.out[script], "")


def test_runs_five_steps_in_order_with_fixed_flags(tmp_path):
    r = Runner()
    out, say = eo.open_goal("g-1-1", "agent", tmp_path, run=r)
    assert [c[0] for c in r.calls] == ["target-state-probe.sh", "load-conventions.sh",
                                       "iteration-push.sh", "unblock-intake-probe.sh",
                                       "forged-skill-surface.py"]
    assert r.calls[0][1] == ("--goal-id", "g-1-1", "--output", "json")
    assert r.calls[2][1] == ("--no-push",)
    assert r.calls[3][1] == ("--goal-id", "g-1-1", "--source", "agent")
    assert out["target_state"]["verdict"] == "absent" and out["errors"] == {}
    assert out["pre_execution"] == {"convention": "absent"}
    assert say == ["FORGED SKILLS ALREADY EXIST\n/a — b"]


def test_forged_menu_call_carries_no_goal_argument(tmp_path):
    """The seam test_forged_skill_surface pins: the whole registry, never per goal."""
    r = Runner()
    eo.open_goal("g-1-2", "world", tmp_path, run=r)
    forged = [a for s, a in r.calls if s == "forged-skill-surface.py"]
    assert forged == [()] and eo.FORGED_ARGS == ()


def test_present_convention_and_already_present_are_surfaced(tmp_path):
    (tmp_path / "conventions").mkdir()
    (tmp_path / "conventions" / "pre-execution.md").write_text("steps\n")
    r = Runner(out={"target-state-probe.sh": json.dumps(
        {"probe": {"verdict": "already_present"}, "summary": "foo() in x.py"})})
    out, say = eo.open_goal("g-1-3", "world", tmp_path, run=r)
    assert out["pre_execution"]["convention"] == "present"
    assert any("already_present: foo() in x.py" in s for s in say)
    assert any("pre-execution.md" in s for s in say)


def test_unblock_lines():
    assert "probable-fix-landed (verify-and-close; signals: ['a', 'b'])" in eo.unblock_line(
        {"status": "probable-fix-landed", "recommendation": "verify-and-close", "signals": ["a", "b", "c"]})
    assert "inconclusive (too fresh)" in eo.unblock_line({"status": "inconclusive", "skip_reason": "too fresh"})
    assert eo.unblock_line({"status": "skipped"}) is None


def test_every_step_fails_open(tmp_path):
    r = Runner(fail={"target-state-probe.sh", "iteration-push.sh", "unblock-intake-probe.sh"})
    out, _ = eo.open_goal("g-1-4", "world", tmp_path, run=r)
    assert out["target_state"]["verdict"] == "unknown"
    assert set(out["errors"]) == {"target_state", "integrate", "unblock_intake"}
    assert out["forged_skills"]["printed"]


def test_bad_args():
    assert eo.main(["--goal", "g"]) == 2
