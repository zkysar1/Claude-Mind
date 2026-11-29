"""test_predicate_goal_store_memo.py -- .

goal_completed_after and vcs_commits_since resolve their referent by parsing the world live store,
its archive and every agent queue. A selector run evaluates dozens of them, so it parsed the same
files dozens of times: measured 2026-11-28 on one fleet box, 85.8 MB and 0.8 s of parse per lookup,
3.7 GB of a `goal-selector.sh blocked` run's 4.0 GB of reads. predicate.goal_store_memo() parses each
queue file once per run.

What this file pins: outside the block every lookup reads again (the memo is off by default, so a
long-lived importer such as the daemon never pins the stores); inside it each file is read once for
any number of lookups; a file written during the block is read again; nesting keeps the memo until
the outermost block exits; lookups from the staged pass's threads share one parse; the verdicts are
the ones the unmemoized evaluation gives; and goal-selector's main() runs its command inside the block.
"""
from __future__ import annotations

import collections
import importlib
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import predicate  # noqa: E402

CUTOFF = "iso:2026-09-01T00:00:00"


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _goal(gid, status="completed", completed_date="2026-09-10"):
    return {"id": gid, "status": status, "completed_date": completed_date}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A tmp live store, archive and one agent queue wired into the referent lookup, with every
    read of them counted by file name."""
    import aspirations as asp_mod

    live = _write_jsonl(tmp_path / "world" / "aspirations.jsonl", [
        {"id": "asp-901", "goals": [_goal("g-901-01"), _goal("g-901-02", status="pending",
                                                              completed_date=None)]}])
    arch = _write_jsonl(tmp_path / "world" / "aspirations-archive.jsonl", [
        {"id": "asp-800", "goals": [_goal("g-800-01", completed_date="2026-08-01")]}])
    agents = tmp_path / "agents"
    _write_jsonl(agents / "other-agent" / "aspirations.jsonl", [
        {"id": "asp-902", "goals": [_goal("g-902-01")]}])
    monkeypatch.setattr(asp_mod, "LIVE_PATH", live, raising=False)
    monkeypatch.setattr(asp_mod, "ARCHIVE_PATH", arch, raising=False)
    monkeypatch.setattr(predicate, "_agents_root", lambda: agents)
    monkeypatch.setenv("MIND_AGENT", "bound-agent")

    reads = collections.Counter()
    real = asp_mod.read_jsonl

    def counting(path, *a, **k):
        reads[Path(path).name if Path(path).parent.name != "other-agent" else "agent-queue"] += 1
        return real(path, *a, **k)

    monkeypatch.setattr(asp_mod, "read_jsonl", counting)
    return {"live": live, "archive": arch, "reads": reads}


def _completed_after(gid):
    return predicate.evaluate({"id": f"pc-{gid}", "type": "goal_completed_after",
                               "goal_id": gid, "after_ref": CUTOFF})


# The referents span all three stores: the live store, the archive (read after the live store
# misses) and an agent queue (read after both world stores miss), plus one that resolves nowhere.
IDS = ["g-901-01", "g-901-02", "g-800-01", "g-902-01", "g-999-99"]


def _verdicts():
    return [(r.passed, r.evaluable, r.reason) for r in map(_completed_after, IDS)]


def test_outside_the_block_every_lookup_reads_again(world):
    """The default, and the positive control for every count below."""
    _verdicts()
    # The live store is read for every lookup; the archive only after the live store misses (3 of
    # the 5 ids), the agent queue only after both world stores miss (2 of them).
    assert dict(world["reads"]) == {"aspirations.jsonl": 5, "aspirations-archive.jsonl": 3,
                                    "agent-queue": 2}
    assert predicate._GOAL_STORE_MEMO is None


def test_inside_the_block_each_file_is_read_once(world):
    with predicate.goal_store_memo():
        _verdicts()
        _verdicts()
    assert dict(world["reads"]) == {"aspirations.jsonl": 1, "aspirations-archive.jsonl": 1,
                                    "agent-queue": 1}


def test_the_verdicts_are_the_unmemoized_ones(world):
    plain = _verdicts()
    with predicate.goal_store_memo():
        memo = _verdicts()
    assert memo == plain
    assert [v[0] for v in plain] == [True, False, False, True, False]
    assert plain[-1][1] is False, "an unresolvable referent stays unevaluable"


def test_a_file_written_during_the_block_is_read_again(world):
    with predicate.goal_store_memo():
        assert _completed_after("g-901-02").passed is False
        st = world["live"].stat()
        _write_jsonl(world["live"], [{"id": "asp-901", "goals": [
            _goal("g-901-01"), _goal("g-901-02", completed_date="2026-09-20")]}])
        os.utime(world["live"], ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        assert _completed_after("g-901-02").passed is True, "the memo served a stale store"
    assert world["reads"]["aspirations.jsonl"] == 2


def test_nested_blocks_keep_the_memo_until_the_outermost_exits(world):
    with predicate.goal_store_memo():
        with predicate.goal_store_memo():
            _completed_after("g-901-01")
        assert predicate._GOAL_STORE_MEMO is not None
        _completed_after("g-901-01")
    assert predicate._GOAL_STORE_MEMO is None
    assert world["reads"]["aspirations.jsonl"] == 1
    _completed_after("g-901-01")
    assert world["reads"]["aspirations.jsonl"] == 2


def test_threads_inside_the_block_share_one_parse(world, monkeypatch):
    import aspirations as asp_mod
    counting = asp_mod.read_jsonl
    live = threading.Lock()
    state = {"now": 0, "peak": 0}

    def slow(path, *a, **k):
        with live:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        try:
            time.sleep(0.05)
            return counting(path, *a, **k)
        finally:
            with live:
                state["now"] -= 1

    monkeypatch.setattr(asp_mod, "read_jsonl", slow)
    with predicate.goal_store_memo():
        with ThreadPoolExecutor(max_workers=4) as pool:
            out = list(pool.map(_completed_after, ["g-800-01"] * 8))
    assert all(r.passed is False for r in out)
    assert world["reads"]["aspirations.jsonl"] == 1 and world["reads"]["aspirations-archive.jsonl"] == 1
    assert state["peak"] == 1


def test_the_selector_runs_its_command_inside_the_block(monkeypatch):
    saved = os.environ.get("MIND_AGENT")
    os.environ.setdefault("MIND_AGENT", "alpha")
    try:
        gs = importlib.import_module("goal-selector")
    finally:
        if saved is None:
            os.environ.pop("MIND_AGENT", None)
        else:
            os.environ["MIND_AGENT"] = saved
    seen = []
    monkeypatch.setattr(gs, "cmd_blocked", lambda args: seen.append(predicate._GOAL_STORE_MEMO is not None))
    monkeypatch.setattr(sys, "argv", ["goal-selector.py", "blocked"])
    gs.main()
    assert seen == [True]
    assert predicate._GOAL_STORE_MEMO is None
