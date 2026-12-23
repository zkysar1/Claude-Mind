"""knowledge-debt-sweep: the mechanical steps of digest Section E.

Pins normalization (step 0), the null-key lane (step 2), the inline test and
ageing (step 3), the ceiling (step 4), the CAS write-back with one retry
(step 5), node_key dedup (step 6), and that both consuming skills call it.
No daemon: the IO helpers are replaced.
"""

import importlib.util
import json
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("kds", SCRIPTS / "knowledge-debt-sweep.py")
kds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(kds)


def status(table):
    return lambda gid: table.get(gid)


def test_bare_string_becomes_a_null_key_entry_that_never_resolves_on_age():
    p = kds.plan(["fix the thing"], status({}))
    row = p["entries"][0]
    assert row["entry"] == {"node_key": None, "reason": "fix the thing", "priority": "medium",
                            "created": None, "sessions_deferred": 0}
    assert row["lane"] == "carry"


def test_null_key_lane_resolves_only_a_completed_goal():
    raw = [
        {"node_key": None, "reason": "gap from g-115-10 run", "priority": "medium",
         "created": "2026-12-01", "sessions_deferred": 0},
        {"node_key": None, "reason": "x", "routed_goal": "g-115-11", "priority": "medium",
         "created": "2026-12-02", "sessions_deferred": 0},
    ]
    p = kds.plan(raw, status({"g-115-10": "completed", "g-115-11": "pending"}))
    lanes = {r["goal_id"]: r["lane"] for r in p["entries"]}
    assert lanes == {"g-115-10": "routed-goal", "g-115-11": "carry"}


def test_lanes_attribution_and_inline_and_order():
    raw = [
        {"node_key": None, "reason": "old low", "priority": "LOW", "created": "2026-11-01", "sessions_deferred": 0},
        {"node_key": "a/b", "reason": "n", "priority": "medium", "created": "2026-12-01", "sessions_deferred": 0},
        {"node_key": None, "reason": "deferred twice", "priority": "medium", "created": "2026-12-03", "sessions_deferred": 2},
        {"node_key": None, "reason": "hot", "priority": "HIGH", "created": "2026-12-05", "sessions_deferred": 0},
    ]
    p = kds.plan(raw, status({}))
    assert [r["entry"]["reason"] for r in p["entries"]] == ["hot", "n", "deferred twice", "old low"]
    assert [r["lane"] for r in p["entries"]] == ["inline", "attribution", "inline", "carry"]


def test_keys_are_stable_across_reads():
    raw = [{"node_key": None, "reason": "r", "priority": "medium", "created": "2026-12-01", "sessions_deferred": 1}]
    assert kds.plan(raw, status({}))["entries"][0]["key"] == kds.plan(list(raw), status({}))["entries"][0]["key"]


def test_decide_resolves_ages_and_drops_at_the_ceiling():
    raw = [
        {"node_key": None, "reason": "done via g-1-01", "priority": "medium", "created": "2026-12-01", "sessions_deferred": 0},
        {"node_key": "n/1", "reason": "model fixed", "priority": "medium", "created": "2026-12-02", "sessions_deferred": 0},
        {"node_key": None, "reason": "stale", "priority": "HIGH", "created": "2026-12-03", "sessions_deferred": 9},
        {"node_key": None, "reason": "carry me", "priority": "medium", "created": "2026-12-04", "sessions_deferred": 0},
    ]
    st = status({"g-1-01": "completed"})
    model_key = next(r["key"] for r in kds.plan(raw, st)["entries"] if r["entry"]["reason"] == "model fixed")
    keep, rep, drops = kds.decide(raw, {model_key}, st)
    assert rep == {"resolved_auto": 1, "resolved_by_model": 1, "carried": 1, "dropped": 1}
    assert [e["reason"] for e in keep] == ["carry me"] and keep[0]["sessions_deferred"] == 1
    assert drops[0][1]["reason"] == "stale" and drops[0][1]["sessions_deferred"] == 10


def test_dedup_keeps_the_oldest_row_and_the_highest_counters_never_null_keys():
    rows = [
        {"node_key": "a", "created": "2026-12-05", "retrieval_count": 242, "sessions_deferred": 1},
        {"node_key": "a", "created": "2026-12-01", "retrieval_count": 237, "sessions_deferred": 3},
        {"node_key": None, "reason": "x"},
        {"node_key": None, "reason": "x"},
    ]
    out = kds.dedup(rows)
    assert len(out) == 3
    a = next(e for e in out if e.get("node_key") == "a")
    assert a["created"] == "2026-12-01" and a["retrieval_count"] == 242 and a["sessions_deferred"] == 3


class FakeIO:
    def __init__(self, slot, rcs):
        self.slot, self.rcs, self.writes, self.diary, self.goals = slot, list(rcs), [], [], []
        self.tokens = iter([7, 8, 9])

    def install(self, mp):
        mp.setattr(kds, "read_slot", lambda: [dict(e) for e in self.slot])
        mp.setattr(kds, "read_token", lambda: next(self.tokens))
        mp.setattr(kds, "goal_status", lambda gid: None)

        def write(entries, token):
            self.writes.append((entries, token))
            return self.rcs.pop(0)
        mp.setattr(kds, "write_slot", write)

        def run(script, *args, stdin=None):
            class P:
                returncode = 0
            (self.diary if script == "execution-diary.sh" else self.goals).append(json.loads(stdin))
            return P()
        mp.setattr(kds, "_run", run)


def test_apply_writes_with_the_token_and_records_the_drop_first(monkeypatch):
    io = FakeIO([{"node_key": None, "reason": "stale", "priority": "HIGH", "created": "2026-12-01",
                  "sessions_deferred": 9},
                 {"node_key": None, "reason": "keep", "priority": "medium", "created": "2026-12-02",
                  "sessions_deferred": 0}], [0])
    io.install(monkeypatch)
    rep = kds.apply(set())
    assert rep["written"] and rep["cas"] and not rep["retried"]
    assert io.writes[0][1] == 7 and [e["reason"] for e in io.writes[0][0]] == ["keep"]
    assert "KNOWLEDGE DEBT DROPPED (ceiling 10)" in io.diary[0]["content"]
    assert io.goals and io.goals[0]["title"].startswith("Investigate: HIGH knowledge debt")


def test_the_ceiling_goal_goes_to_this_deployments_home_and_a_refused_filing_is_said(
        monkeypatch, tmp_path, capsys):
    """The goal named one deployment's queue as a literal, and a refused add said nothing: where
    that queue does not exist, a dropped HIGH debt left no goal and no trace of the failure."""
    import _paths
    (tmp_path / "aspirations.jsonl").write_text(
        '{"id": "asp-001", "title": "Maintain Agent Health", "status": "active", "goals": []}\n',
        encoding="utf-8")
    for name, where in (("CORE_ROOT", "core"), ("WORLD_DIR", "world"), ("AGENT_DIR", "")):
        monkeypatch.setattr(_paths, name, tmp_path / where)
    calls = []

    def run(script, *args, stdin=None):
        calls.append((script, args))

        class P:
            returncode = 0 if script == "execution-diary.sh" else 1
            stderr = "aspiration_not_found"
        return P()
    monkeypatch.setattr(kds, "_run", run)
    kds.record_drop({"node_key": "n1", "priority": "HIGH", "source_goal": "g-1-1", "reason": "r",
                     "sessions_deferred": 10})
    assert calls[-1] == ("aspirations-add-goal.sh", ("--source", "agent", "asp-001"))
    assert ("node_key=n1 was not filed (asp-001, agent, exit 1: aspiration_not_found)"
            in capsys.readouterr().err)


def test_apply_retries_once_on_a_stale_token_then_writes_without_one(monkeypatch):
    io = FakeIO([{"node_key": None, "reason": "keep", "priority": "medium", "created": "2026-12-02",
                  "sessions_deferred": 0}], [9, 9, 0])
    io.install(monkeypatch)
    rep = kds.apply(set())
    assert rep["retried"] and rep["written"] and rep["cas"] is False
    assert [t for _e, t in io.writes] == [7, 8, None]


def test_dry_run_writes_nothing(monkeypatch):
    io = FakeIO([{"node_key": None, "reason": "keep", "priority": "medium", "created": "2026-12-02",
                  "sessions_deferred": 0}], [])
    io.install(monkeypatch)
    rep = kds.apply(set(), dry_run=True)
    assert io.writes == [] and rep["would_write"][0]["sessions_deferred"] == 1


def test_consolidate_and_the_digest_call_the_script():
    text = (REPO / ".claude/skills/aspirations-consolidate/SKILL.md").read_text(encoding="utf-8")
    assert "knowledge-debt-sweep.sh plan" in text and "knowledge-debt-sweep.sh apply --resolved" in text
    # encode-session applies Section E verbatim, and Section E names the script
    digest = (REPO / "core/config/encoding-protocol-digest.md").read_text(encoding="utf-8")
    assert "knowledge-debt-sweep.sh" in digest and "apply --resolved" in digest
