"""An id that both queues hold: `blocked_by` means the goal in the waiting goal's own queue.

Every queue numbers its goals itself, so `g-1-01` can name one goal in the world's queue and another in the
agent's (aspirations.md, Cross-Aspiration Dependency Enforcement). Read over both queues at once, a goal that
waits for its own queue's `g-1-01` was offered, or its wait was cleared, as soon as the other queue's was done.

Driven here is each place that acts on a wait: the selector (`select` with its all-blocked retry, `blocked`, the
sibling lane, the lift for a goal that others wait for), `dependent-unblock.py`, `delivery-recheck.py` and
`dependency-timeout-check.py`. Most cases run once per queue: a reader that lets one fixed queue win is right for
that queue's goals and wrong for the other's.
"""
import argparse
import importlib
import importlib.util
import io
import json
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

# goal-selector.py needs MIND_AGENT to load; restored so that nothing leaks into other tests.
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "alpha")
gs = importlib.import_module("goal-selector")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)

import _paths  # noqa: E402

OTHER = {"world": "agent", "agent": "world"}
both = pytest.mark.parametrize("own", ["world", "agent"])


def _load(filename):
    spec = importlib.util.spec_from_file_location(filename.replace("-", "_")[:-3] + "_own_queue", SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _goal(gid, status="pending", **fields):
    return {"id": gid, "title": gid, "status": status, "priority": "MEDIUM", "participants": ["agent"],
            "category": "test", **fields}


def _waiting(gid="g-1-02", on="g-1-01", **fields):
    return _goal(gid, blocked_by=[on], blocked_since="2026-12-01T00:00:00", **fields)


def _queue(goals):
    return [{"id": "asp-1", "status": "active", "priority": "MEDIUM", "goals": goals}] if goals else []


# ── the selector ───────────────────────────────────────────────────────────

def _stub_selector(monkeypatch, *reads, agents=None):
    """Each of `reads` is {"world": goals, "agent": goals} for one pass over the stores; the last one repeats.
    `agents` is a folder of agent folders: it turns the sibling lane on, and the siblings' queues are read there."""
    real, passes = gs.read_jsonl, {"world": 0, "agent": 0}
    own_dir = agents / "alpha" if agents else None
    own_queue = (own_dir or Path("alpha")) / "aspirations.jsonl"

    def read(path):
        queue = {str(gs.WORLD_ASP_PATH): "world", str(own_queue): "agent"}.get(str(path))
        if queue is None:
            return real(path) if agents in Path(path).parents else []
        passes[queue] += 1
        return _queue(reads[min(passes[queue], len(reads)) - 1].get(queue, []))

    monkeypatch.setattr(gs, "AGENT_NAME", "alpha")
    monkeypatch.setattr(gs, "AGENT_DIR", own_dir)
    monkeypatch.setattr(gs, "AGENT_ASP_PATH", own_queue)
    monkeypatch.setattr(gs, "CROSS_AGENT_SURFACING_ENABLED", True)
    monkeypatch.setattr(gs, "read_jsonl", read)
    monkeypatch.setattr(gs, "read_wm", lambda: {"slots": {}})


def _select(monkeypatch, *reads, agents=None):
    """The (queue, goal id) pairs that `select` offers."""
    _stub_selector(monkeypatch, *reads, agents=agents)
    offered = set()

    def score(c, *_a, **_kw):
        offered.add((c["source"], c["goal"]["id"]))
        return {"goal_id": c["goal"]["id"], "aspiration_id": "asp-1", "title": "", "score": 1.0,
                "recurring": False, "breakdown": {}, "raw": {}}

    monkeypatch.setattr(gs, "load_recent_class_completions", lambda window_size=20: [])
    monkeypatch.setattr(gs, "load_exploration_params", lambda: (0.0, 0.0))
    monkeypatch.setattr(gs, "score_goal", score)
    monkeypatch.setattr(gs, "apply_substantive_demotion", lambda scored, cfg: None)
    monkeypatch.setattr(gs, "_record_strategy_application", lambda *a, **k: None)
    monkeypatch.setattr(gs, "_log_transient_allblocked_recovery", lambda *a, **k: None)
    with redirect_stdout(io.StringIO()):
        gs.cmd_select(argparse.Namespace())
    return offered


def _blocked(monkeypatch, queues):
    """The blocked report, with its rows by (queue, goal id)."""
    _stub_selector(monkeypatch, queues)
    out = io.StringIO()
    with redirect_stdout(out):
        gs.cmd_blocked(argparse.Namespace())
    report = json.loads(out.getvalue())
    return report, {(row["source"], row["goal_id"]): row for row in report["blocked_goals"]}


@both
@pytest.mark.parametrize("mine, theirs, offered", [
    ("pending", "completed", False),
    ("completed", "pending", True),
    ("skipped", "pending", True),  # ended without completing, past the time-out: only an open goal still holds it
])
def test_a_shared_id_is_the_own_queues_goal(monkeypatch, own, mine, theirs, offered):
    queues = {own: [_goal("g-1-01", mine), _waiting()], OTHER[own]: [_goal("g-1-01", theirs)]}
    assert ((own, "g-1-02") in _select(monkeypatch, queues)) is offered
    assert ((own, "g-1-02") in _blocked(monkeypatch, queues)[1]) is not offered


@both
@pytest.mark.parametrize("done", [False, True])
def test_an_id_of_the_other_queue_alone_still_counts(monkeypatch, own, done):
    queues = {own: [_waiting()], OTHER[own]: [_goal("g-1-01", "completed" if done else "pending")]}
    assert ((own, "g-1-02") in _select(monkeypatch, queues)) is done
    assert ((own, "g-1-02") in _blocked(monkeypatch, queues)[1]) is not done


def test_a_goal_of_a_paused_aspiration_is_still_the_own_queues():
    own = _queue([_waiting()]) + [{"id": "asp-2", "status": "paused", "goals": [_goal("g-1-01")]}]
    assert gs.dependency_id_sets(own, _queue([_goal("g-1-01", "completed")])) == (set(), {"g-1-02"})


def test_the_retry_reads_a_shared_id_the_same_way(monkeypatch):
    agent = [_goal("g-1-01", "in-progress"), _waiting()]
    first = {"world": [_goal("g-1-09", deferred_until="2099-01-01T00:00:00")], "agent": agent}
    second = {"world": [_goal("g-1-01", "completed"), _goal("g-1-09")], "agent": agent}
    assert _select(monkeypatch, first, second) == {("world", "g-1-09")}


@both
def test_the_report_names_the_own_queues_goal_as_the_root(monkeypatch, own):
    queues = {own: [_goal("g-1-01", "in-progress", title="mine"), _waiting()],
              OTHER[own]: [_goal("g-1-01", title="theirs")]}
    report, rows = _blocked(monkeypatch, queues)
    assert rows[own, "g-1-02"]["root_bottleneck"] == {"goal_id": "g-1-01", "cause": "IN PROGRESS"}
    assert [(b["title"], b["downstream_ids"]) for b in report["bottlenecks"]] == [("mine", ["g-1-02"])]


def test_the_report_keeps_two_waits_of_one_id_apart(monkeypatch):
    report, rows = _blocked(monkeypatch, {
        "world": [_goal("g-1-01", title="world's"), _waiting()],
        "agent": [_goal("g-1-01", "in-progress", title="agent's"), _waiting()]})
    assert {queue: row["root_bottleneck"]["cause"] for (queue, _), row in rows.items()} == {
        "world": "READY", "agent": "IN PROGRESS"}
    assert sorted((b["title"], b["downstream_ids"]) for b in report["bottlenecks"]) == [
        ("agent's", ["g-1-02"]), ("world's", ["g-1-02"])]


def test_a_chain_across_the_queues_keeps_its_head(monkeypatch):
    _, rows = _blocked(monkeypatch, {"world": [_goal("g-2-01"), _waiting("g-2-02", "g-2-01")],
                                     "agent": [_waiting("g-1-03", "g-2-02")]})
    assert {gid: row["chain_position"] for (_, gid), row in rows.items()} == {"g-2-02": "head", "g-1-03": "downstream"}


@pytest.mark.parametrize("sibling_done", [False, True])
def test_a_siblings_goal_never_waits_for_this_agents(monkeypatch, tmp_path, sibling_done):
    """Agent queues repeat each other's ids, so this agent's g-1-01 says nothing about the sibling's."""
    (tmp_path / "alpha").mkdir()
    (tmp_path / "bravo").mkdir()
    (tmp_path / "bravo" / "aspirations.jsonl").write_text(json.dumps(_queue([
        _goal("g-1-01", "completed" if sibling_done else "in-progress"),
        _waiting(intended_agent="alpha")])[0]) + "\n", encoding="utf-8")
    offered = _select(monkeypatch, {"world": [_goal("g-9-01")],
                                    "agent": [_goal("g-1-01", "pending" if sibling_done else "completed")]},
                      agents=tmp_path)
    assert ("world", "g-9-01") in offered
    assert (("cross-agent:bravo", "g-1-02") in offered) is sibling_done


@both
def test_only_the_goal_that_is_waited_for_is_lifted(own):
    rows = [{"goal_id": "g-1-01", "source": queue, "score": 5.0} for queue in OTHER]
    queues = {queue: _queue([_goal("g-1-01")] + ([_waiting()] if queue == own else [])) for queue in OTHER}
    gs.apply_fan_in_boost(rows, queues["world"], {"enabled": True, "priority_weights": {"MEDIUM": 0.5}},
                          queues["agent"])
    assert {row["source"]: row["score"] for row in rows} == {own: 5.6, OTHER[own]: 5.0}


# ── the scripts that clear a wait ──────────────────────────────────────────

@pytest.fixture
def stores(monkeypatch, tmp_path):
    """stores(world=[...], agent=[...], agent_archive=[...]) writes the two queues and binds both readers to them."""
    dirs = {queue: tmp_path / queue for queue in OTHER}
    for queue, name in (("world", "WORLD_DIR"), ("agent", "AGENT_DIR")):
        dirs[queue].mkdir()
        monkeypatch.setattr(_paths, name, dirs[queue])
    monkeypatch.delenv("BODY_ROLE", raising=False)

    def write(**queues):
        for key, goals in queues.items():
            queue, _, archive = key.partition("_")
            path = dirs[queue] / ("aspirations-archive.jsonl" if archive else "aspirations.jsonl")
            path.write_text("".join(json.dumps(a) + "\n" for a in _queue(goals)), encoding="utf-8")
    return write


def _unblock(monkeypatch, capsys, *args):
    """(exit code, {(queue, goal id): written fields}, stderr) of dependent-unblock for g-1-01."""
    mod, writes = _load("dependent-unblock.py"), {}

    def update(source, gid, field, value, dry_run):
        writes.setdefault((source, gid), {})[field] = value
        return True, ""
    monkeypatch.setattr(mod, "_update", update)
    rc = mod.main(["--goal", "g-1-01", "--summary", "done", *args])
    return rc, writes, capsys.readouterr().err


def _dependent(**fields):
    return _waiting(depends_on=[{"goal_id": "g-1-01"}], **fields)


@both
def test_a_finished_goal_frees_only_its_own_queues_waits(monkeypatch, capsys, stores, own):
    stores(world=[_goal("g-1-01"), _dependent()], agent=[_goal("g-1-01"), _dependent()])
    rc, writes, _ = _unblock(monkeypatch, capsys, "--source", own)
    assert rc == 0 and set(writes) == {(own, "g-1-02")}
    assert writes[own, "g-1-02"]["blocked_by"] == "[]"
    assert writes[own, "g-1-02"]["unblocked_by"] == "g-1-01"


def test_a_shared_id_without_its_queue_is_refused(monkeypatch, capsys, stores):
    stores(world=[_goal("g-1-01"), _dependent()], agent=[_goal("g-1-01"), _dependent()])
    rc, writes, err = _unblock(monkeypatch, capsys)
    assert rc == 1 and writes == {}
    assert "--source world" in err and "--source agent" in err


@both
@pytest.mark.parametrize("args", [(), ("--source", "world"), ("--source", "agent")])
def test_an_id_of_one_queue_frees_waits_in_both(monkeypatch, capsys, stores, own, args):
    """The two waiting goals share an id as well: both are freed, and both get the summary."""
    stores(**{own: [_goal("g-1-01"), _dependent()], OTHER[own]: [_dependent()]})
    rc, writes, _ = _unblock(monkeypatch, capsys, *args)
    assert rc == 0 and set(writes) == {("world", "g-1-02"), ("agent", "g-1-02")}
    assert all(w["blocked_by"] == "[]" and w["unblocked_by"] == "g-1-01" for w in writes.values())


@both
@pytest.mark.parametrize("archived", [False, True])
def test_the_recheck_releases_only_a_wait_that_is_over(stores, own, archived):
    done = [_goal("g-1-01", "completed")]
    stores(**{own: [_waiting()] + ([] if archived else done), own + "_archive": done if archived else [],
              OTHER[own]: [_goal("g-1-01"), _waiting()]})
    writes = []
    mod = _load("delivery-recheck.py")
    report = mod.sweep(apply=True, update=lambda source, gid, field, value, dry: writes.append(
        (source, gid, field, value)) or (True, ""))
    assert writes == [(own, "g-1-02", "blocked_by", "[]")]
    assert [(r["source"], r["goal_id"]) for r in report["released"]] == [(own, "g-1-02")]


@both
@pytest.mark.parametrize("archived", [False, True])
def test_the_timeout_check_clears_only_a_wait_that_is_over(monkeypatch, own, archived):
    done = [_goal("g-1-01", "completed")]
    live = {own: [_waiting()] + ([] if archived else done), OTHER[own]: [_goal("g-1-01"), _waiting()]}
    mod, cleared = _load("dependency-timeout-check.py"), []

    def read(source="world", active=False, archive=False, **_kw):
        goals = (done if source == own and archived else []) if archive else live[source]
        return json.dumps(_queue(goals) if archive else {"aspirations": _queue(goals)})
    monkeypatch.setattr(mod._rt, "aspirations_read", read)
    monkeypatch.setattr(mod, "_read_blocked", lambda: {"blocked_goals": [
        {"goal_id": "g-1-02", "source": queue, "block_reason": "dependency"} for queue in OTHER]})
    monkeypatch.setattr(mod, "_read_recent_escalations", lambda *a: {"g-1-02"})  # a wait that lasts isn't escalated
    monkeypatch.setattr(mod, "_post_board", lambda *a: (True, ""))
    monkeypatch.setattr(mod, "_clear_blocked_by", lambda gid, source: cleared.append((source, gid)) or (True, ""))
    report = mod.run(argparse.Namespace(threshold_hours=1.0, agent="alpha", board_escalation_log=None,
                                        apply=True, no_board=True))
    assert cleared == [(own, "g-1-02")]
    assert [row["goal_id"] for row in report["skipped_cooldown"]] == ["g-1-02"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
