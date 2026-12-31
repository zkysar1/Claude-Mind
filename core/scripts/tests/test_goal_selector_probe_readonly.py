#!/usr/bin/env python3
"""test_goal_selector_probe_readonly.py — hermetic pins for goal-selector --probe ().

THE DEFECT. g-115-5850 added `_agent_is_resident()` to stop a fleet-vantage
`MIND_AGENT=<other> goal-selector.sh` probe from fabricating the probed
partner's selector state (drain-lane-state, scorer-verdict, applications_log).
But that guard suppresses a write ONLY when the probed agent has NO
local-paths.conf on this box. On a box where the probed agent IS resident (the
common fleet-vantage case — you probe the partners you run), every one of those
writes still lands in the partner's session, and the predicate caches
(command-result-cache.json, pr-merge-state-cache.json) were never guarded at
all. A probe — an explicit "measure, do not mutate" signal — mutated the
partner anyway.

The fix: an explicit `--probe` flag (env `MIND_GOAL_SELECTOR_PROBE=1`) forces
`_agent_is_resident()` to False for ANY agent and makes
`predicate._session_cache_path()` return None, so BOTH the four session-write
sites and both predicate caches go silent regardless of residence.

Contract pinned (maps to g-115-15747 verification outcome 1):
  1. RESIDENT + PROBE -> the session dir is byte-identical before/after. This
     is the case the old residence guard let through (conf PRESENT), so it is
     the mutation-sensitive core: dropping the probe check in
     `_agent_is_resident` flips the scorer-verdict / drain-lane / applications
     writes back on and this goes red.
  2. RESIDENT + NO PROBE -> the scorer-verdict write still lands (the flag
     defaults OFF; a normal select is unchanged). Positive control so the test
     cannot pass by making the write inert for everyone.
  3. PROBE -> `predicate._session_cache_path` returns None for a bound agent,
     so every predicate-cache read AND write is suppressed (a probe evaluates
     live). Mutation-sensitive on the predicate side.
  4. `main()` sets the env var ONLY under --probe, so a bare `select` never
     trips the probe path (the flag-defaults-off contract, pinned at the CLI).
  5. The three writers outside that guard (the world anomaly log, the
     all_blocked marker, the reducer-policy diary row) write nothing under
     --probe and still write without it (alpha's note on PR 818).
  6. A whole `select --probe` and `blocked --probe`, run in a child python over
     a made-up world, meta and agent dir, change no file there, and the same
     `select` without --probe does (alpha's notes on PR 834).

Hermetic: tmp agent dirs + monkeypatched module globals; no live store. Only
section 6 starts a subprocess: goal-selector.py itself, never its .sh wrapper,
on a two-goal queue.
"""
import hashlib
import importlib
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

# goal-selector.py derives AGENT_DIR from MIND_AGENT at import; capture-restore
# so collection-time env mutation cannot leak (rb-1096, guard-588).
_SAVED_AGENT = os.environ.get("MIND_AGENT")
os.environ.setdefault("MIND_AGENT", "bravo")
gs = importlib.import_module("goal-selector")
predicate = importlib.import_module("predicate")
if _SAVED_AGENT is None:
    os.environ.pop("MIND_AGENT", None)
else:
    os.environ["MIND_AGENT"] = _SAVED_AGENT


def _session_snapshot(d):
    """(sorted relative names, sha256 of each file) for a session dir."""
    snap = {}
    sess = Path(d) / "session"
    if sess.is_dir():
        for p in sorted(sess.rglob("*")):
            if p.is_file():
                snap[str(p.relative_to(sess))] = hashlib.sha256(
                    p.read_bytes()).hexdigest()
    return snap


def _resident_agent_dir(tmp_path):
    """An agent dir WITH a local-paths.conf — the resident case the old guard
    let through. Returns the dir; the conf content is irrelevant to the writes."""
    d = tmp_path / "resident-agent"
    d.mkdir(parents=True, exist_ok=True)
    (d / "local-paths.conf").write_text("WORLD_PATH=/x\nMETA_PATH=/y\n")
    (d / "session").mkdir(parents=True, exist_ok=True)
    return d


def _run_probe(monkeypatch, fn, *args, agent_dir=None, **kwargs):
    """Invoke fn under probe mode with gs.AGENT_DIR pointed at agent_dir."""
    monkeypatch.setattr(gs, "AGENT_DIR", agent_dir)
    monkeypatch.setenv("MIND_GOAL_SELECTOR_PROBE", "1")
    return fn(*args, **kwargs)


# --- 1. RESIDENT + PROBE -> session dir byte-identical ---------------------

def test_resident_probe_scorer_verdict_not_written(tmp_path, monkeypatch):
    """The highest-consequence write: a resident agent's scorer-verdict sidecar.
    Under --probe it must NOT be written even though the agent IS resident."""
    d = _resident_agent_dir(tmp_path)
    before = _session_snapshot(d)
    _run_probe(monkeypatch, gs.write_scorer_verdict,
               [{"goal_id": "g-1", "score": 9.0}], d)
    assert _session_snapshot(d) == before
    assert not (d / "session" / "scorer-verdict.json").exists()


def test_resident_probe_drain_lane_state_not_written(tmp_path, monkeypatch):
    d = _resident_agent_dir(tmp_path)
    before = _session_snapshot(d)
    _run_probe(monkeypatch, gs.write_drain_lane_state, d,
               {"invocations_since_pick": 1})
    assert _session_snapshot(d) == before


def test_resident_probe_applications_log_not_written(tmp_path, monkeypatch):
    d = _resident_agent_dir(tmp_path)
    strat = d / "strategy.yaml"
    strat.write_text("params: {}\n")
    before = strat.read_bytes()
    _run_probe(monkeypatch, gs._record_strategy_application, str(strat),
               "unit-test probe")
    assert strat.read_bytes() == before


# --- 2. RESIDENT + NO PROBE -> write still lands (positive control) --------

def test_resident_without_probe_still_writes_verdict(tmp_path, monkeypatch):
    """Flag defaults OFF: a normal select on a resident agent writes the verdict.
    Without this, the test above could pass by making the write inert for all."""
    d = _resident_agent_dir(tmp_path)
    monkeypatch.setattr(gs, "AGENT_DIR", d)
    monkeypatch.delenv("MIND_GOAL_SELECTOR_PROBE", raising=False)
    gs.write_scorer_verdict([{"goal_id": "g-1", "score": 9.0}], d)
    verdict = d / "session" / "scorer-verdict.json"
    assert verdict.exists()
    payload = json.loads(verdict.read_text(encoding="utf-8"))
    assert payload["top_goal_id"] == "g-1"


def test_resident_without_probe_still_writes_drain_lane(tmp_path, monkeypatch):
    d = _resident_agent_dir(tmp_path)
    monkeypatch.setattr(gs, "AGENT_DIR", d)
    monkeypatch.delenv("MIND_GOAL_SELECTOR_PROBE", raising=False)
    gs.write_drain_lane_state(d, {"invocations_since_pick": 3})
    state = d / "session" / "drain-lane-state.json"
    assert state.exists()


# --- 3. PROBE -> predicate cache path is None for a BOUND agent ------------

def test_probe_suppresses_predicate_cache_path_for_bound_agent(tmp_path, monkeypatch):
    agent_root = tmp_path / "agents" / "testag"
    (agent_root / "session").mkdir(parents=True)
    monkeypatch.setenv("MIND_AGENT", "testag")
    monkeypatch.setattr(predicate, "_agent_dir", lambda name: agent_root)
    # Without probe: a bound agent's session dir resolves to a cache path.
    monkeypatch.delenv("MIND_GOAL_SELECTOR_PROBE", raising=False)
    assert predicate._session_cache_path(predicate.COMMAND_CACHE_FILE) is not None
    # Under probe: None, so _pr_cache_store/cache reads no-op for ANY agent.
    monkeypatch.setenv("MIND_GOAL_SELECTOR_PROBE", "1")
    assert predicate._session_cache_path(predicate.COMMAND_CACHE_FILE) is None
    assert predicate._session_cache_path("pr-merge-state-cache.json") is None


def test_probe_command_succeeds_evaluates_live_without_caching(tmp_path, monkeypatch):
    """End-to-end on the predicate side: a cached command under probe runs the
    command twice (never reads/writes the memo) instead of once from cache."""
    from types import SimpleNamespace as _NS
    agent_root = tmp_path / "agents" / "testag"
    (agent_root / "session").mkdir(parents=True)
    monkeypatch.setenv("MIND_AGENT", "testag")
    monkeypatch.setattr(predicate, "_agent_dir", lambda name: agent_root)
    monkeypatch.setenv("MIND_GOAL_SELECTOR_PROBE", "1")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return _NS(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(predicate.subprocess, "run", fake_run)
    pc = {"id": "pc-widget", "type": "command_succeeds",
          "command": "bash core/scripts/widget-probe.sh", "cache_ttl_minutes": 60}
    predicate.evaluate(pc)
    predicate.evaluate(pc)
    assert len(calls) == 2  # probe: live every time, no memo
    assert not (agent_root / "session" / predicate.COMMAND_CACHE_FILE).exists()


# --- 4. main() sets the env var ONLY under --probe -------------------------

def test_main_sets_probe_env_only_with_flag(monkeypatch):
    """A bare select must NOT set MIND_GOAL_SELECTOR_PROBE; select --probe must.
    Pinned at the CLI so the flag-defaults-off contract cannot silently flip."""
    import argparse

    captured = {}

    def fake_cmd(args):
        captured["command"] = args.command
        captured["probe_env"] = os.environ.get("MIND_GOAL_SELECTOR_PROBE")

    monkeypatch.setattr(gs, "cmd_select", fake_cmd)
    monkeypatch.setattr(gs, "cmd_blocked", fake_cmd)

    def run(argv):
        monkeypatch.setattr(sys, "argv", argv)
        monkeypatch.delenv("MIND_GOAL_SELECTOR_PROBE", raising=False)
        try:
            gs.main()
            return captured.get("probe_env")
        finally:
            # main() sets os.environ[...] directly (not via monkeypatch), so
            # this raw write is NOT auto-restored; pop it here so a later
            # module in the same session never observes the probe as active.
            os.environ.pop("MIND_GOAL_SELECTOR_PROBE", None)

    assert run(["goal-selector.py", "select"]) is None
    assert run(["goal-selector.py", "select", "--probe"]) == "1"
    assert run(["goal-selector.py", "blocked", "--probe"]) == "1"



# --- 5. The writers outside _agent_is_resident() go silent under --probe ---
# alpha's note on PR 818: with all goals blocked, --probe still stamped
# signals.last_all_blocked into a WM and appended to the world's anomaly log,
# and a reducer probing itself still appended a reducer_selection_policy
# diary row. Each case runs with and without the probe, so it cannot pass by
# making the write inert for everyone.

def _calls_to(monkeypatch, fn, probe, *args, **kwargs):
    """Run fn with subprocess.run captured; return the argv of every call."""
    import subprocess
    calls = []
    monkeypatch.setattr(subprocess, "run",
                        lambda argv, **kw: calls.append([str(a) for a in argv])
                        or SimpleNamespace(returncode=0, stdout="", stderr=""))
    if probe:
        monkeypatch.setenv("MIND_GOAL_SELECTOR_PROBE", "1")
    else:
        monkeypatch.delenv("MIND_GOAL_SELECTOR_PROBE", raising=False)
    fn(*args, **kwargs)
    return calls


def test_probe_appends_no_anomaly_row(tmp_path, monkeypatch, capsys):
    log = tmp_path / "goal-selector-anomalies.jsonl"
    monkeypatch.setenv("GOAL_SELECTOR_ANOMALIES_PATH", str(log))
    world = [{"status": "active", "goals": [{"id": "g-1"}]}]
    monkeypatch.setenv("MIND_GOAL_SELECTOR_PROBE", "1")
    gs._log_transient_allblocked_recovery(world, world, 0, event="transient_all_blocked_retry_also_empty")
    assert not log.exists()
    assert "anomaly telemetry write SUPPRESSED under --probe" in capsys.readouterr().err
    monkeypatch.delenv("MIND_GOAL_SELECTOR_PROBE")
    gs._log_transient_allblocked_recovery(world, world, 0, event="transient_all_blocked_retry_also_empty")
    (row,) = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert row["event"] == "transient_all_blocked_retry_also_empty"


def test_probe_writes_no_all_blocked_marker(monkeypatch):
    monkeypatch.setenv("GOAL_SELECTOR_ALLBLOCKED_MARKER", "1")   # past the pytest refusal
    assert _calls_to(monkeypatch, gs._write_allblocked_marker, True) == []
    (argv,) = _calls_to(monkeypatch, gs._write_allblocked_marker, False)
    assert argv[-2].endswith("loop-state-bump-counters.py") and argv[-1] == "--all-blocked-marker"


def test_probe_appends_no_reducer_policy_diary_row(tmp_path, monkeypatch):
    entry = {"entry_type": "decision", "content": "reducer_selection_policy: probe"}
    assert _calls_to(monkeypatch, gs._append_policy_diary, True, entry, tmp_path) == []
    (argv,) = _calls_to(monkeypatch, gs._append_policy_diary, False, entry, tmp_path)
    assert argv[-2].endswith("execution-diary.sh") and argv[-1] == "append"


# --- 6. A whole `select --probe` / `blocked --probe`, end to end ------------
# alpha's note 1 on PR 834: the tests above call each writer directly, so a
# writer added later that skips the probe check would pass them. These run the
# whole command in a child python (never the .sh wrapper) over a made-up world,
# meta and agent dir, and compare every path, size, mtime and hash under that
# home before and after. The agent is resident (local-paths.conf present) and
# has a working memory, and the child's environment carries no pytest marker,
# so without --probe the run writes: the scorer verdict and the strategy's
# applications_log on a ranked queue, the anomaly row and the all_blocked
# marker on an all-blocked one. The control runs prove that on a twin home.
# The probe's stderr must name the probe, not a missing conf (alpha's note 2).
# The reducer-policy diary row is not reached here: it needs the reducer role,
# and its writer is execution-diary.sh. Test 5 above holds it.

_E2E_AGENT = "probe-e2e"  # no such dir in the checkout, so a write through agent_dir() shows


def _e2e_home(root, all_blocked):
    import yaml
    for d in ("world", "meta", "agent/session"):
        (root / d).mkdir(parents=True)
    initial = yaml.safe_load((CORE_SCRIPTS.parent / "config" / "meta.yaml").read_text(encoding="utf-8"))
    (root / "meta" / "goal-selection-strategy.yaml").write_text(
        yaml.safe_dump(initial["initial_state"]["goal_selection_strategy"]), encoding="utf-8")
    goal = {"title": "Paint the fence", "status": "pending", "priority": "MEDIUM",
            "category": "yard", "participants": ["agent"]}
    goals = [dict(goal, id="g-001-01", blocked_by=["g-001-02"] if all_blocked else []),
             dict(goal, id="g-001-02", blocked_by=["g-001-01"] if all_blocked else [])]
    (root / "world" / "aspirations.jsonl").write_text(json.dumps(
        {"id": "asp-001", "title": "Yard", "status": "active", "goals": goals}) + "\n", encoding="utf-8")
    for empty in ("world/pipeline.jsonl", "agent/aspirations.jsonl"):
        (root / empty).write_text("", encoding="utf-8")
    (root / "agent" / "local-paths.conf").write_text(
        f"WORLD_PATH={root / 'world'}\nMETA_PATH={root / 'meta'}\n", encoding="utf-8")
    (root / "agent" / "session" / "working-memory.yaml").write_text("slots: {}\n", encoding="utf-8")
    return root


def _tree_state(root):
    """{relative path: (size, mtime_ns, sha256)} for every file, and every dir as None."""
    state = {}
    for p in sorted(Path(root).rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_dir():
            state[rel] = None
        else:
            st = p.stat()
            state[rel] = (st.st_size, st.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
    return state


def _changed(before, after):
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def _selector(home, *argv):
    import subprocess
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    from _hermetic_env import hermetic_env  # no PYTEST_CURRENT_TEST: the child writes as a real run
    env = hermetic_env()
    env.update({"MIND_WORLD": str(home / "world"), "MIND_META": str(home / "meta"),
                "MIND_AGENT": _E2E_AGENT, "MIND_AGENT_DIR": str(home / "agent"),
                "STORAGE_BACKEND": "local", "PYTHONDONTWRITEBYTECODE": "1"})
    r = subprocess.run([sys.executable, str(CORE_SCRIPTS / "goal-selector.py"), *argv],
                       capture_output=True, text=True, env=env, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    return r


def _leak_dir():
    return CORE_SCRIPTS.parent.parent / "agents" / _E2E_AGENT


@pytest.mark.parametrize("all_blocked", [False, True], ids=["ranked", "all_blocked"])
def test_whole_probe_run_writes_nothing(tmp_path, all_blocked):
    assert not _leak_dir().exists()
    home = _e2e_home(tmp_path / "probe", all_blocked)
    before = _tree_state(home)
    r = _selector(home, "select", "--probe")
    out = json.loads(r.stdout)
    if all_blocked:
        assert out["all_blocked"] is True
    else:
        assert out[0]["goal_id"] in {"g-001-01", "g-001-02"}
    # The agent has a local-paths.conf, so the line names the probe, not residence (alpha, PR 834 note 2).
    assert "is not resident" not in r.stderr
    assert all_blocked or "scorer-verdict write SUPPRESSED under --probe" in r.stderr
    _selector(home, "blocked", "--probe")
    assert _changed(before, _tree_state(home)) == []
    assert not _leak_dir().exists()

    # Control: the same run without --probe writes into its home.
    twin = _e2e_home(tmp_path / "control", all_blocked)
    ctl_before = _tree_state(twin)
    _selector(twin, "select")
    changed = _changed(ctl_before, _tree_state(twin))
    expected = ({"world/goal-selector-anomalies.jsonl", "agent/session/working-memory.yaml"} if all_blocked
                else {"agent/session/scorer-verdict.json", "meta/goal-selection-strategy.yaml"})
    assert expected <= set(changed), changed
    assert not _leak_dir().exists()


if __name__ == "__main__":
    failures = 0
    for _name, _fn in sorted(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            try:
                _fn()
                print(f"ok: {_name}")
            except AssertionError as e:
                failures += 1
                print(f"FAIL: {_name}: {e}")
    print("ALL PASS" if failures == 0 else f"{failures} FAILURE(S)")
    sys.exit(1 if failures else 0)