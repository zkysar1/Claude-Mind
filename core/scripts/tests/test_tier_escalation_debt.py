"""Tests for tier-escalation-debt.py (respond Step 4.5). Injected runner only."""
import importlib.util
import json
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("ted", HERE.parent / "tier-escalation-debt.py")
ted = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ted)

TODAY = date(2026, 12, 19)
E12 = {"query_category": "health", "populated_token": "healthz", "populated_node_count": 4,
       "sample_node_keys": ["a/x", "b/y", "c/z", "d/w"]}


class WM:
    def __init__(self, mode="assistant", debt=(), fail=()):
        self.mode, self.debt, self.fail = mode, list(debt), set(fail)
        self.calls, self.appended, self.diary = [], [], []

    def __call__(self, script, *args, stdin=None):
        self.calls.append(script)
        if script in self.fail:
            return 1, "", "boom"
        if script == "session-mode-get.sh":
            return 0, self.mode + "\n", ""
        if script == "wm-read.sh":
            return 0, json.dumps(self.debt), ""
        if script == "wm-append.sh":
            self.appended.append(json.loads(stdin))
        if script == "execution-diary.sh":
            self.diary.append(json.loads(stdin))
        return 0, "", ""


def run(wm, tier="tier-2", **kw):
    return ted.file_debt(tier, "health endpoint URL", "where is the health check served?" * 5,
                         run=wm, today=TODAY, **kw)


def test_priority_by_tier():
    for tier, want in [("tier-2", "MEDIUM"), ("tier-3", "HIGH"), ("exhausted", "HIGH")]:
        wm = WM()
        run(wm, tier)
        assert wm.appended[0]["priority"] == want and wm.appended[0]["tier_used"] == tier


def test_entry_shape():
    wm = WM()
    r = run(wm, node_key="infra/health")
    assert r["filed"]
    e = wm.appended[0]
    assert e == {"node_key": "infra/health", "reason": "tier-2-escalation: health endpoint URL",
                 "source_goal": "respond-step-4.5", "priority": "MEDIUM", "created": "2026-12-19",
                 "tier_used": "tier-2", "question_excerpt": e["question_excerpt"]}
    assert len(e["question_excerpt"]) == 80
    assert "tier=tier-2" in wm.diary[0]["content"] and "filed" in wm.diary[0]["content"]


def test_e12_promotes_to_high_and_lives_in_the_reason_only():
    wm = WM()
    run(wm, e12=E12)
    e = wm.appended[0]
    assert e["priority"] == "HIGH" and "coverage_gap" not in e
    assert e["reason"].endswith("[coverage-gap: token 'healthz' appears in 4 nodes including a/x, b/y, c/z — no dedicated node]")


def test_tier_1_and_reader_mode_file_nothing():
    wm = WM()
    assert run(wm, "tier-1")["skipped"] == "tier-1 sufficed" and wm.calls == []
    wm = WM(mode="reader")
    assert run(wm)["skipped"] == "reader mode (no writes)" and wm.calls == ["session-mode-get.sh"]


def test_open_debt_with_the_same_reason_is_not_filed_twice():
    wm = WM(debt=[{"node_key": None, "reason": "tier-2-escalation: health endpoint URL"}])
    r = run(wm)
    assert r["skipped"] == "already open" and wm.appended == []
    wm = WM(debt=[{"node_key": None, "reason": "tier-2-escalation: health endpoint URL", "resolved": True}])
    assert run(wm)["filed"]


def test_fail_open_on_write_errors():
    wm = WM(fail={"wm-append.sh", "wm-read.sh"})
    r = run(wm)
    assert not r["filed"] and len(r["errors"]) == 1
    assert "write failed" in wm.diary[0]["content"]


def test_main_tolerates_bad_e12(capsys):
    assert ted.main(["--tier", "tier-3", "--topic", "t", "--e12", "{nope"], run=WM()) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["filed"] and out["entry"]["reason"] == "tier-3-escalation: t"
