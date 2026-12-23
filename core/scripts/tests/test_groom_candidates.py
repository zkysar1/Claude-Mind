"""groom-candidates: aspiration grooming's Step 1 predicates and Step 3 writes.

Every test builds goal records in memory and injects the wrapper runner, so
none reads the live queue or writes a store.
"""
import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "groom-candidates.py"
CMD_SH = SCRIPTS / "groom-candidates.sh"
MODE = REPO / "core" / "config" / "reflect-maintain-modes" / "curate-aspirations.md"

spec = importlib.util.spec_from_file_location("groom_candidates", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

NOW = datetime(2026, 12, 19, 12, 0, 0)
OLD = (NOW - timedelta(days=30)).isoformat()
NEW = (NOW - timedelta(days=2)).isoformat()
ME, SID = "alpha", "sid-1"


def g(gid, **kw):
    base = {"id": gid, "goal_id": gid, "asp_id": "asp-1", "source": "world", "status": "pending",
            "title": f"goal {gid}"}
    base.update(kw)
    return base


def codes(goal, statuses=None, progress=None):
    return m.reasons(goal, NOW, statuses or {}, progress or {})


def test_1a_stale_started_goal_and_its_negative_twins():
    assert codes(g("a", started=OLD, last_modified=OLD)) == ["1a"]
    assert codes(g("b", started=OLD, last_modified=NEW)) == []              # touched recently
    assert codes(g("c", started=OLD, last_modified=OLD,
                   release_negatives=[{"at": NEW}])) == []                  # a release counts as a touch
    assert codes(g("d", started=OLD, claimed_by="bravo")) == []             # claimed
    assert codes(g("e", last_modified=OLD)) == []                           # never started
    # : a stored wait is not stale
    assert codes(g("f", started=OLD, verification={"preconditions": [{"kind": "file_check"}]})) == []


def test_1b_every_dependency_completed_or_skipped():
    st = {("world", "x"): "completed", ("world", "y"): "skipped", ("world", "z"): "in-progress"}
    assert codes(g("a", status="blocked", blocked_by=["x", "y"]), st) == ["1b"]
    assert codes(g("b", status="blocked", blocked_by=["x", "z"]), st) == []
    assert codes(g("c", status="blocked", blocked_by=["x"], source="agent"), st) == []  # other queue


def test_1c_1d_and_1e():
    assert codes(g("a", deferred_until=(NOW - timedelta(hours=1)).isoformat())) == ["1c"]
    assert codes(g("b", deferred_until=(NOW + timedelta(hours=1)).isoformat())) == []
    prog = {("world", "asp-1"): (6, 10)}
    assert codes(g("c", started=NEW, last_modified=NEW), progress=prog) == ["1d"]
    assert codes(g("d", started=NEW, last_modified=NEW), progress={("world", "asp-1"): (4, 10)}) == []
    assert codes(g("e", defer_reason="remote store unavailable")) == ["1e?"]
    assert codes(g("f", defer_reason="precondition_unmet: deploy lands")) == []


def test_scan_skips_recurring_dedups_and_classifies_owners():
    goals = [g("a", started=OLD, last_modified=OLD),
             g("a", started=OLD, last_modified=OLD),                          # duplicate row
             g("r", started=OLD, last_modified=OLD, recurring=True),
             g("p", deferred_until=OLD, claimed_by="bravo"),
             g("s", deferred_until=OLD, claimed_by=ME, claimed_by_sid="sid-9"),
             g("n", deferred_until=OLD, claimed_by=ME)]
    res = m.scan(goals, {}, {}, NOW, ME, SID)
    # oldest last_touch first; a goal with no timestamp at all sorts first
    assert [c["goal_id"] for c in res["candidates"]][-1] == "a"
    owners = {c["goal_id"]: c["owner"] for c in res["candidates"]}
    assert owners == {"a": "mutable", "p": "partner", "s": "foreign_sid", "n": "absent_sid"}
    assert res["line"] == ("4 candidates (1a=1 1b=0 1c=3 1d=0 1e?=0), 1 mutable, 1 foreign sid, "
                           "1 absent sid, 1 partner")


class Fake:
    def __init__(self, live, asp=None, rc=None):
        self.live, self.asp, self.rc, self.calls = live, asp, rc or {}, []

    def __call__(self, script, *args, stdin=None):
        self.calls.append((script, args, stdin))
        rc = self.rc.get(script, 0)
        if script == "aspirations-query.sh":
            gid = args[2]
            return 0, json.dumps([x for x in self.live if x["id"] == gid]), ""
        if script == "aspirations-read.sh":
            return 0, json.dumps(self.asp or {}), ""
        return rc, "", "refused" if rc else ""

    def writes(self):
        return [(c[1][2], c[1][3], c[1][4]) for c in self.calls if c[0] == "aspirations-update-goal.sh"]


def test_apply_writes_only_mutable_goals_and_reports_the_tally():
    live = [g("a"), g("b", claimed_by="bravo"), g("c", claimed_by=ME, claimed_by_sid="other"),
            g("d", status="blocked", blocked_by=["x"], defer_reason="infra down", deferred_until=OLD)]
    f = Fake(live, asp={"goals": [{"status": "completed"}, {"status": "skipped"}]})
    res = m.apply([{"goal_id": "a", "source": "world", "decision": "complete", "reason": "done", "evidence": "exp-1"},
                   {"goal_id": "b", "source": "world", "decision": "skip", "reason": "moot"},
                   {"goal_id": "c", "source": "world", "decision": "skip", "reason": "moot"},
                   {"goal_id": "d", "source": "world", "decision": "unblock", "reason": "1e",
                    "orphaned_deferral": True}], ME, SID, NOW, f)
    assert res["line"] == "4 candidates — 2 mutated, 1 skipped (foreign sid), 0 skipped (absent sid), 1 skipped (partner)"
    assert f.writes() == [("a", "status", "completed"), ("d", "blocked_by", "[]"),
                          ("d", "deferred_until", "null"), ("d", "defer_reason", "null")]
    events = [json.loads(c[2]) for c in f.calls if c[0] == "evolution-log-append.sh"]
    assert [e["details"] for e in events] == ["completed a: done (evidence: exp-1)", "unblocked d: 1e"]
    assert res["aspirations_completed"] == ["asp-1@world"]


def test_apply_fails_closed_on_an_unreadable_goal_or_a_failed_write_and_keeps_recurring_aspirations():
    f = Fake([g("a")], asp={"goals": [{"status": "completed"}, {"status": "pending", "recurring": True}]},
             rc={"aspirations-update-goal.sh": 1})
    res = m.apply([{"goal_id": "a", "source": "world", "decision": "complete"},
                   {"goal_id": "zz", "source": "world", "decision": "complete"}], ME, SID, NOW, f)
    assert res["counts"]["failed"] == 1 and res["counts"]["unreadable"] == 1
    assert res["counts"]["mutated"] == 0 and "aspirations-complete.sh" not in [c[0] for c in f.calls]
    f = Fake([g("a")], asp={"goals": [{"status": "completed"}, {"status": "pending", "recurring": True}]})
    res = m.apply([{"goal_id": "a", "source": "world", "decision": "complete"}], ME, SID, NOW, f)
    assert res["aspirations_completed"] == []


def test_empty_sid_makes_every_goal_absent_sid():
    res = m.apply([{"goal_id": "a", "source": "world", "decision": "complete"}], ME, "", NOW, Fake([g("a")]))
    assert res["counts"]["absent_sid"] == 1 and res["counts"]["mutated"] == 0


def test_parse_decisions_and_load_refusals():
    with pytest.raises(ValueError):
        m.parse_decisions('[{"goal_id": "a", "decision": "delete"}]')
    with pytest.raises(ValueError):
        m.parse_decisions('[{"goal_id": "a", "decision": "scope-down"}]')
    with pytest.raises(m.ReadFailed):
        m.load(lambda *a, **k: (0, "[]", ""))
    with pytest.raises(m.ReadFailed):
        m.load(lambda *a, **k: (3, "", "daemon down"))


def test_load_reads_statuses_and_progress():
    def run(script, *args, stdin=None):
        if script == "aspirations-query.sh" and "pending,blocked" in args:
            return 0, json.dumps([g("a", status="blocked", blocked_by=["x"])]), ""
        if script == "aspirations-query.sh":
            return 0, json.dumps([{"goal_id": "x", "source": "world", "status": "completed"}]), ""
        return 0, "asp-1: Title [ACTIVE] (4 pending, 6 done of 10)\n", ""
    goals, st, prog, ok = m.load(run)
    assert ok and st[("world", "x")] == "completed" and prog[("world", "asp-1")] == (6, 10)
    assert m.reasons(goals[0], NOW, st, prog) == ["1b"]


def test_wrapper_help_and_mode_file_wiring():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "apply" in proc.stdout
    text = MODE.read_text(encoding="utf-8")
    assert "Bash: groom-candidates.sh scan" in text and "groom-candidates.sh apply" in text
    assert "load-aspirations-compact.sh" not in text
    assert "achievedCount == 0" in text and "1e" in text
    assert "deferred_until and defer_reason null" in text
    assert text.count('claimed_by_sid != "$MIND_SID"') <= 1
