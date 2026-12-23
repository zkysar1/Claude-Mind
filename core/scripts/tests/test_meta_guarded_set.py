"""meta-guarded-set: a meta-strategy write behind its cooldown and dead-end guards.

Every test injects the wrapper runner, so none calls the daemon or writes meta.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "meta-guarded-set.py"
CMD_SH = SCRIPTS / "meta-guarded-set.sh"
SKILL = REPO / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md"

spec = importlib.util.spec_from_file_location("meta_guarded_set", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class Fake:
    def __init__(self, cooldown=(), dead=None, rc=None, read=None):
        self.calls = []
        self.cooldown = list(cooldown)
        self.dead = dead if dead is not None else {"blocked": False, "matches": []}
        self.rc = rc or {}
        self.read = read

    def __call__(self, script, *args):
        self.calls.append((script, args))
        rc = self.rc.get(script, 0)
        if script == "meta-backpressure.sh":
            return rc, "" if rc else json.dumps({"in_cooldown": self.cooldown, "cooldown_window": 20}), ""
        if script == "meta-dead-ends.sh" and args[0] == "check":
            return rc, "" if rc else json.dumps(self.dead), ""
        if script == "meta-read.sh":
            return self.read
        return rc, "{}", ""

    def scripts(self):
        return [(s, a[0]) for s, a in self.calls]


CD = {"strategy_file": "goal-selection-strategy.yaml", "field": "weights.priority",
      "rolled_back_at": "2026-12-18", "goals_since_rollback": 7}


def test_same_file_and_field_cooldown_blocks_before_any_other_call():
    f = Fake(cooldown=[CD])
    r = m.guarded_set("goal-selection-strategy.yaml", "weights.priority", "0.4", "why", run=f)
    assert r["result"] == "blocked-cooldown" and r["goals_since_rollback"] == 7
    assert f.scripts() == [("meta-backpressure.sh", "cooldown-check")]
    assert m.line(r) == "blocked-cooldown (goals_since_rollback=7/20)"


def test_a_cooldown_on_another_file_does_not_block():
    f = Fake(cooldown=[dict(CD, strategy_file="other.yaml")])
    r = m.guarded_set("goal-selection-strategy.yaml", "weights.priority", "0.4", "why", run=f)
    assert r["result"] == "set"
    assert f.calls[-1] == ("meta-set.sh", ("goal-selection-strategy.yaml", "weights.priority", "0.4",
                                           "--reason", "why"))


def test_a_dead_end_match_is_incremented_once_and_never_set():
    f = Fake(dead={"blocked": True, "matches": [
        {"id": "de-004", "failure_pattern": "Rolled back 2 times"}, {"id": "de-009", "failure_pattern": "x"}]})
    r = m.guarded_set("skill-quality-strategy.yaml", "review_threshold", "0.60", "why", run=f)
    assert r["result"] == "blocked-dead-end" and r["dead_end"] == "de-004" and r["incremented"]
    assert f.scripts() == [("meta-backpressure.sh", "cooldown-check"), ("meta-dead-ends.sh", "check"),
                           ("meta-dead-ends.sh", "increment")]
    assert f.calls[2][1] == ("increment", "de-004")
    assert m.line(r) == "blocked-dead-end de-004: Rolled back 2 times"


def test_an_unreadable_check_writes_nothing():
    for rc in ({"meta-backpressure.sh": 3}, {"meta-dead-ends.sh": 1}):
        f = Fake(rc=rc)
        r = m.guarded_set("a.yaml", "x", "1", "why", run=f)
        assert r["result"] == "check-unreadable"
        assert "meta-set.sh" not in [s for s, _ in f.calls]


def test_dry_run_and_failed_set():
    f = Fake(dead={"blocked": True, "matches": [{"id": "de-1", "failure_pattern": "p"}]})
    r = m.guarded_set("a.yaml", "x", "1", "why", dry_run=True, run=f)
    assert "increment" not in [a[0] for _s, a in f.calls]
    assert m.guarded_set("a.yaml", "x", "1", "why", dry_run=True, run=Fake())["result"] == "would-set"
    r = m.guarded_set("a.yaml", "x", "1", "why", run=Fake(rc={"meta-set.sh": 1}))
    assert r["result"] == "set-failed" and m.line(r) == "set-failed rc=1"


def test_bump_sets_plus_one_and_starts_an_absent_field_at_one():
    f = Fake(read=(0, "41\n", ""))
    r = m.bump("meta.yaml", "evaluation_count", run=f)
    assert r == {"result": "set", "file": "meta.yaml", "dotpath": "evaluation_count", "value": 42, "was": 41}
    assert f.calls[-1] == ("meta-set.sh", ("meta.yaml", "evaluation_count", "42"))
    f = Fake(read=(1, "", "field_not_found: Field 'evaluation_count' not found"))
    assert m.bump("meta.yaml", "evaluation_count", run=f)["value"] == 1
    f = Fake(read=(3, "", "daemon unreachable"))
    assert m.bump("meta.yaml", "evaluation_count", run=f)["result"] == "check-unreadable"
    assert "meta-set.sh" not in [s for s, _ in f.calls]


def test_cli_argument_checks_and_help():
    assert m.main(["a.yaml", "x", "1"]) == 2
    assert m.main(["--bump", "a.yaml", "x", "1"]) == 2
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--bump" in proc.stdout


def test_skill_calls_the_script_at_both_sites():
    text = SKILL.read_text(encoding="utf-8")
    assert "check_dead_ends(" not in text
    assert "meta-guarded-set.sh {file} {dotpath} {new_value}" in text
    assert "meta-guarded-set.sh --bump meta.yaml evaluation_count" in text
    tail = text[text.index("# Quality bar tightening"):text.index("### Skill Discovery Audit")]
    assert "meta-guarded-set.sh skill-quality-strategy.yaml review_threshold 0.60" in tail
    assert "meta-set.sh skill-quality-strategy.yaml" not in tail
    # Step 0.7 keeps both reads that inform the proposal (verify-learning checks)
    assert "meta-backpressure.sh cooldown-check" in text and "meta-dead-ends.sh read --active" in text
