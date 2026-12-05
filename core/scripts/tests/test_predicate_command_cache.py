"""command_succeeds opt-in result cache ().

The selector evaluates preconditions on every pass, so a command that calls a
per-call-billed external service bills at the pass rate. `cache_ttl_minutes`
bounds that to one run per command per TTL per agent.

All subprocess calls are monkeypatched; nothing runs. Cache isolation via a tmp
agent dir + MIND_AGENT, so live session state is never touched (the same
fixture shape as test_predicate_pr_merged.py). Every cache test evaluates the
SAME predicate twice: the cache is a file, so a single call can only ever see
it cold (guard-1750).
"""
import importlib.util
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import predicate  # noqa: E402


CMD = "bash core/scripts/widget-probe.sh"


def _pc(**extra):
    p = {"id": "pc-widget", "type": "command_succeeds", "command": CMD}
    p.update(extra)
    return p


@pytest.fixture()
def agent_cache(tmp_path, monkeypatch):
    """Bind a tmp agent with a session dir; return the cache file path."""
    agent_root = tmp_path / "agents" / "testag"
    (agent_root / "session").mkdir(parents=True)
    monkeypatch.setenv("MIND_AGENT", "testag")
    monkeypatch.setattr(predicate, "_agent_dir", lambda name: agent_root)
    return agent_root / "session" / predicate.COMMAND_CACHE_FILE


def _runner(rc, calls):
    def fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=rc, stdout=b"", stderr=b"")
    return fake_run


def _set_checked_at(cache_file, iso):
    cache = json.loads(cache_file.read_text(encoding="utf-8"))
    for entry in cache.values():
        entry["checked_at"] = iso
    cache_file.write_text(json.dumps(cache), encoding="utf-8")


def test_without_ttl_every_evaluation_runs_and_nothing_is_cached(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc())
    predicate.evaluate(_pc())
    assert len(calls) == 2
    assert not agent_cache.exists()


def test_ttl_reuses_a_fresh_failure_without_running_the_command(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    first = predicate.evaluate(_pc(cache_ttl_minutes=60))
    second = predicate.evaluate(_pc(cache_ttl_minutes=60))
    assert len(calls) == 1
    assert first.passed is False and first.reason == "exit 1"
    assert second.passed is False
    assert second.observed_value == 1
    assert second.reason.startswith("exit 1 (cached from ")
    (entry,) = json.loads(agent_cache.read_text(encoding="utf-8")).values()
    assert second.evaluated_at == entry["checked_at"]


def test_a_cached_pass_still_passes(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(0, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    r = predicate.evaluate(_pc(cache_ttl_minutes=60))
    assert r.passed is True and r.observed_value == 0
    assert len(calls) == 1


def test_the_selector_call_shape_is_served_from_the_cache(agent_cache, monkeypatch):
    """goal-selector.py calls evaluate_all(fail_fast, include_skippable=False)."""
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    for _ in range(5):
        results = predicate.evaluate_all([_pc(cache_ttl_minutes=60)],
                                         mode="fail_fast", include_skippable=False)
        assert [r.passed for r in results] == [False]
    assert len(calls) == 1


def test_an_expired_result_runs_the_command_again(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    _set_checked_at(agent_cache, "2020-01-01T00:00:00")
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    assert len(calls) == 2


def test_a_future_dated_entry_is_stale_not_fresh(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    _set_checked_at(agent_cache, "2999-01-01T00:00:00")
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    assert len(calls) == 2


def test_a_timeout_is_cached_too(agent_cache, monkeypatch):
    calls = []

    def slow(cmd, **kw):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))

    monkeypatch.setattr(predicate.subprocess, "run", slow)
    predicate.evaluate(_pc(cache_ttl_minutes=60, timeout_seconds=5))
    r = predicate.evaluate(_pc(cache_ttl_minutes=60, timeout_seconds=5))
    assert len(calls) == 1
    assert r.passed is False and r.observed_value is None
    assert r.reason.startswith("timeout after 5s (cached from ")


def test_a_spawn_error_is_not_cached(agent_cache, monkeypatch):
    calls = []

    def broken(cmd, **kw):
        calls.append(cmd)
        raise OSError("no shell")

    monkeypatch.setattr(predicate.subprocess, "run", broken)
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    r = predicate.evaluate(_pc(cache_ttl_minutes=60))
    assert len(calls) == 2
    assert r.passed is False and r.reason == "no shell"


def test_entries_are_keyed_by_command_and_timeout_not_by_goal(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    predicate.evaluate(_pc(cache_ttl_minutes=60, command=CMD + " --other"))
    predicate.evaluate(_pc(cache_ttl_minutes=60, timeout_seconds=90))
    assert len(calls) == 3
    # A different goal running the same command shares the first entry.
    predicate.evaluate(_pc(cache_ttl_minutes=60, id="pc-another-goal"))
    assert len(calls) == 3


def test_ttl_zero_means_no_cache(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=0))
    predicate.evaluate(_pc(cache_ttl_minutes=0))
    assert len(calls) == 2
    assert not agent_cache.exists()


def test_a_numeric_string_ttl_is_accepted(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes="60"))
    predicate.evaluate(_pc(cache_ttl_minutes="60"))
    assert len(calls) == 1


@pytest.mark.parametrize("bad", [-5, "soon", True, [], float("nan"), float("inf"), "inf"])
def test_an_invalid_ttl_is_unevaluable_and_never_runs(bad, agent_cache, monkeypatch):
    def boom(cmd, **kw):
        raise AssertionError("the command must not run on a malformed predicate")

    monkeypatch.setattr(predicate.subprocess, "run", boom)
    r = predicate.evaluate(_pc(cache_ttl_minutes=bad))
    assert r.passed is False and r.evaluable is False
    assert "invalid cache_ttl_minutes" in r.reason


def test_no_bound_agent_means_no_cache(tmp_path, monkeypatch):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    assert len(calls) == 2


def test_a_corrupt_cache_file_is_treated_as_empty_and_rewritten(agent_cache, monkeypatch):
    agent_cache.write_text("{not json", encoding="utf-8")
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    assert len(calls) == 1
    assert json.loads(agent_cache.read_text(encoding="utf-8"))


# --- callers that must measure NOW (fresh-eyes msg-20261028-200923-alpha-2841) ---

def test_command_cache_false_runs_live_and_stores_what_it_measured(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(0, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))  # a pass sits in the memo
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))  # the gate flips
    r = predicate.evaluate(_pc(cache_ttl_minutes=60), command_cache=False)
    (r2,) = predicate.evaluate_all([_pc(cache_ttl_minutes=60)], mode="all", command_cache=False)
    assert len(calls) == 3
    assert r.reason == "exit 1" and r2.reason == "exit 1"
    (entry,) = json.loads(agent_cache.read_text(encoding="utf-8")).values()
    assert entry["rc"] == 1
    later = predicate.evaluate(_pc(cache_ttl_minutes=60))  # the next cached read
    assert len(calls) == 3
    assert later.passed is False and later.reason.startswith("exit 1 (cached from ")


def test_the_pre_claim_cli_measures_live(agent_cache, monkeypatch, tmp_path, capsys):
    """predicate-eval.sh --goal is the pre-claim re-check: it exists to catch a
    gate that flipped after selection, so a selection-time memo cannot answer it."""
    queue = tmp_path / "aspirations.jsonl"
    queue.write_text(json.dumps({"id": "asp-990", "goals": [
        {"id": "g-990-01", "status": "pending",
         "verification": {"preconditions": [_pc(cache_ttl_minutes=60)]}}]}) + "\n",
        encoding="utf-8")
    monkeypatch.setattr(predicate, "_goal_queue_paths", lambda: [queue])
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))  # the selector's pass fills the memo
    rc = predicate._cli_goal("g-990-01")
    assert len(calls) == 2
    assert rc == 1
    (res,) = json.loads(capsys.readouterr().out)["results"]
    assert res["reason"] == "exit 1"


def _verify_check_eval(monkeypatch):
    """verify-check-eval.py, loaded by path (its name has hyphens)."""
    spec = importlib.util.spec_from_file_location(
        "verify_check_eval_under_test", Path(predicate.__file__).with_name("verify-check-eval.py"))
    vce = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vce)
    monkeypatch.setattr(vce, "log_script_decision", lambda *a, **k: None)  # a world store
    return vce


def test_verification_checks_measure_live(agent_cache, monkeypatch, capsys):
    """A check judges finished work: even one that copies a precondition's TTL
    must not be answered by a verdict memoised before the work."""
    vce = _verify_check_eval(monkeypatch)
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))  # a pre-work verdict sits in the memo
    with pytest.raises(SystemExit) as done:
        vce.cmd_checks(SimpleNamespace(checks=json.dumps([_pc(cache_ttl_minutes=60)]), all=True))
    assert done.value.code == 1
    assert len(calls) == 2
    (res,) = json.loads(capsys.readouterr().out)["results"]
    assert res["reason"] == "exit 1"


def test_verification_by_goal_measures_live(agent_cache, monkeypatch, capsys):
    """The production call shape (aspirations-verify, verify-preflight:
    verify-check-eval.sh --goal <id> --all) takes the --goal entry point."""
    vce = _verify_check_eval(monkeypatch)
    goal = {"title": "widget work", "verification": {"checks": [_pc(cache_ttl_minutes=60)]}}
    monkeypatch.setattr(vce, "_find_goal", lambda goal_id: (goal, "queue"))
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))  # a pre-work verdict sits in the memo
    with pytest.raises(SystemExit) as done:
        vce.cmd_goal(SimpleNamespace(goal="g-990-01", all=True))
    assert done.value.code == 1
    assert len(calls) == 2
    (res,) = json.loads(capsys.readouterr().out)["results"]
    assert res["reason"] == "exit 1"


def _defer_recheck():
    """precondition-defer-recheck.py, loaded by path (its name has hyphens)."""
    spec = importlib.util.spec_from_file_location(
        "precondition_defer_recheck_under_test",
        Path(predicate.__file__).with_name("precondition-defer-recheck.py"))
    rdr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rdr)
    return rdr


def test_the_defer_a_live_failure_sets_survives_the_defer_sweep(agent_cache, monkeypatch,
                                                                tmp_path, capsys):
    """The selector caches a pass, the gate flips, the pre-claim re-check fails
    live and the goal is deferred. The defer sweep (Phase 0.5b.3) reads the memo
    next: it must find that failure, not the selector's older pass, or it clears
    the defer and the goal flaps until the TTL lapses (msg-20261028-220441-alpha-2858)."""
    pcs = [_pc(cache_ttl_minutes=720)]
    queue = tmp_path / "aspirations.jsonl"
    queue.write_text(json.dumps({"id": "asp-990", "goals": [
        {"id": "g-990-01", "status": "pending",
         "verification": {"preconditions": pcs}}]}) + "\n", encoding="utf-8")
    monkeypatch.setattr(predicate, "_goal_queue_paths", lambda: [queue])
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(0, calls))
    predicate.evaluate_all(pcs, mode="fail_fast", include_skippable=False)  # the selector's pass
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))  # the gate flips
    assert predicate._cli_goal("g-990-01") == 1  # the pre-claim re-check
    capsys.readouterr()

    rdr = _defer_recheck()
    set_at = (datetime.now() - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")
    deferred = {"id": "g-990-01", "status": "pending", "verification": {"preconditions": pcs},
                "defer_reason": "precondition_unmet:pc-widget",  # what Phase 4 writes
                "defer_reason_set_at": set_at, "_source": "world", "_aspiration_id": "asp-990"}
    monkeypatch.setattr(rdr, "_read_goals", lambda source: [deferred] if source == "world" else [])
    cleared = []

    def clear(source, goal_id):
        cleared.append(goal_id)
        return True, None

    monkeypatch.setattr(rdr, "_clear_defer", clear)
    monkeypatch.setattr(sys, "argv", ["precondition-defer-recheck.py", "--max-age-hours", "2",
                                      "--apply", "--metrics-log", ""])
    assert rdr.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert cleared == [] and out["cleared"] == 0 and out["would_clear"] == []
    (detail,) = out["details"]
    assert detail["failing_predicates"][0]["reason"].startswith("exit 1 (cached from ")
    assert len(calls) == 2  # the sweep was answered from the memo, as in production


# --- concurrent evaluators on one checkout (msg-20261028-200927-alpha-2842) ---

def test_an_entry_saved_while_another_command_ran_survives(agent_cache, monkeypatch):
    """B finishes while A's command is still running; A's save must keep B."""
    a, b = CMD + " --a", CMD + " --b"
    calls = []

    def run(cmd, **kw):
        cmd = cmd[-1] if isinstance(cmd, list) else cmd  # Windows hands subprocess.run [git-bash, "-c", command]
        calls.append(cmd)
        if cmd == a:
            predicate.evaluate(_pc(cache_ttl_minutes=60, command=b))
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")

    monkeypatch.setattr(predicate.subprocess, "run", run)
    predicate.evaluate(_pc(cache_ttl_minutes=60, command=a))
    saved = json.loads(agent_cache.read_text(encoding="utf-8"))
    assert {k.split("|", 1)[1] for k in saved} == {a, b}
    predicate.evaluate(_pc(cache_ttl_minutes=60, command=b))
    assert calls == [a, b]  # B's verdict was kept, so B did not run again


def test_a_failed_swap_keeps_the_old_file_and_leaves_no_temp_file(agent_cache, monkeypatch):
    """The file is replaced whole or not at all: on Windows a reader holding it
    open makes os.replace raise, and that must cost only the new entry."""
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    before = agent_cache.read_text(encoding="utf-8")

    def in_use(src, dst):
        raise PermissionError(13, "file in use")

    monkeypatch.setattr(predicate.os, "replace", in_use)
    r = predicate.evaluate(_pc(cache_ttl_minutes=60, command=CMD + " --other"))
    assert r.passed is False and r.reason == "exit 1"  # the verdict is unaffected
    assert agent_cache.read_text(encoding="utf-8") == before
    assert [p.name for p in agent_cache.parent.iterdir()] == [agent_cache.name]


def test_a_cache_that_cannot_be_reread_is_left_alone(agent_cache, monkeypatch):
    """A re-read that fails mid-swap skips the write: storing over it as if the
    cache were empty would replace every other entry with this one."""
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=60))
    before = agent_cache.read_bytes()
    real_read_text = Path.read_text

    def in_use(self, *args, **kwargs):
        if self == agent_cache:
            raise PermissionError(13, "file in use")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", in_use)
    r = predicate.evaluate(_pc(cache_ttl_minutes=60, command=CMD + " --other"))
    assert r.passed is False and r.reason == "exit 1"  # the verdict is unaffected
    assert len(calls) == 2
    assert agent_cache.read_bytes() == before
