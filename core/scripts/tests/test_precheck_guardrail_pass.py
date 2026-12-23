"""Tests for precheck-guardrail-pass.py: runners are injected; no guardrail, health or diary runs."""
import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "precheck-guardrail-pass.py"
spec = importlib.util.spec_from_file_location("precheck_guardrail_pass", SCRIPT)
pgp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pgp)

MATCHED = {"matched_count": 5, "matched": [{"id": "g1", "action_hint": "x.sh"}, {"id": "g2", "action_hint": ""},
                                           {"id": "g3", "action_hint": "  "}, {"id": "g4"}, {"id": "g5", "action_hint": "y"}]}


class Runner:
    def __init__(self, gc=MATCHED, gc_rc=0, streak=None, streak_rc=0):
        self.calls, self.gc, self.gc_rc = [], gc, gc_rc
        self.streak = streak if streak is not None else {"components": [], "alert_count": 0}
        self.streak_rc = streak_rc

    def __call__(self, script, *args):
        self.calls.append((script, args))
        if script == "guardrail-check.sh":
            body = self.gc if isinstance(self.gc, str) else json.dumps(self.gc)
            return subprocess.CompletedProcess([], self.gc_rc, body, "gc boom" if self.gc_rc else "")
        if script == "infra-health.sh":
            return subprocess.CompletedProcess([], self.streak_rc, json.dumps(self.streak), "")
        return subprocess.CompletedProcess([], 0, "", "")


def test_counts_matches_and_hints_and_writes_the_note_in_order():
    r = Runner()
    out = pgp.guardrail_pass(run=r)
    assert out["matched_count"] == 5 and out["hinted"] == 2 and out["alerts"] == 0
    assert [c[0] for c in r.calls] == ["execution-diary.sh", "guardrail-check.sh",
                                       "infra-health.sh", "execution-diary.sh"]
    assert r.calls[1][1] == ("--context", "any", "--phase", "pre-selection", "--type", "both")
    assert r.calls[2][1] == ("streak-alert", "--no-sync-blockers")
    assert r.calls[3][1] == ("phase-end", "phase-0.5a-guardrails", "--note",
                             "0.5a matched=5 hints=2 hints_run=0 alerts=0")
    assert out["diary"] == {"start": True, "end": True}


def test_alerts_are_parsed():
    out = pgp.guardrail_pass(run=Runner(streak={"components": [{"component": "disk"}], "alert_count": 1},
                                        streak_rc=1))
    assert out["alerts"] == 1 and out["alert_components"] == ["disk"] and out["streak_rc"] == 1


def test_an_unread_count_is_written_as_a_question_mark_never_zero():
    r = Runner(gc="not json", gc_rc=1)
    out = pgp.guardrail_pass(run=r)
    assert out["matched_count"] is None
    note = r.calls[-1][1][-1]
    assert note.startswith("0.5a matched=? hints=? hints_run=0 alerts=0") and "unread" in note


def test_bad_args():
    assert pgp.main(["--x"]) == 2
