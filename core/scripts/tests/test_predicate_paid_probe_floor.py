"""command_succeeds: the paid-probe registry floor at evaluation (guard-7798, ).

gates.paid_probe refuses an uncached paid gate at FILING, but filing is not the only way a goal reaches
the selector: update_aspiration can rewrite a goal's list, and a goal filed before the gate existed never
passed it. The evaluator is the one place every selector gate passes, so a command the world registered
as paid is never re-run inside its registry floor, whatever cache_ttl_minutes says or omits.

All subprocess calls are monkeypatched; nothing runs. Same isolation fixture as
test_predicate_command_cache.py. Every cache test evaluates the SAME predicate twice: the cache is a
file, so a single call can only ever see it cold (guard-1750).
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import predicate  # noqa: E402

PAID = "bash world/scripts/acme-billing-probe.sh"
FREE = "bash core/scripts/widget-probe.sh"


def _pc(command=PAID, **extra):
    p = {"id": "pc-acme", "type": "command_succeeds", "command": command}
    p.update(extra)
    return p


@pytest.fixture()
def agent_cache(tmp_path, monkeypatch):
    agent_root = tmp_path / "agents" / "testag"
    (agent_root / "session").mkdir(parents=True)
    monkeypatch.setenv("MIND_AGENT", "testag")
    monkeypatch.setattr(predicate, "_agent_dir", lambda name: agent_root)
    return agent_root / "session" / predicate.COMMAND_CACHE_FILE


@pytest.fixture()
def registry(tmp_path, monkeypatch):
    """A world whose registry holds one paid pattern with a 60-minute floor."""
    world = tmp_path / "world"
    (world / "config").mkdir(parents=True)
    (world / "config" / "paid-probe-patterns.yaml").write_text(
        "patterns:\n  - id: acme\n    regex: 'acme-billing-probe'\n    min_ttl_minutes: 60\n",
        encoding="utf-8")
    monkeypatch.setenv("MIND_WORLD", str(world))
    return world


def _runner(rc, calls):
    def fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=rc, stdout=b"", stderr=b"")
    return fake_run


def _age_memo(cache_file, minutes):
    cache = json.loads(cache_file.read_text(encoding="utf-8"))
    stamp = (datetime.now() - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S")
    for entry in cache.values():
        entry["checked_at"] = stamp
    cache_file.write_text(json.dumps(cache), encoding="utf-8")


def test_a_registered_command_with_no_ttl_is_cached_for_the_floor(agent_cache, registry, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    first = predicate.evaluate(_pc())
    second = predicate.evaluate(_pc())
    assert len(calls) == 1, "the second pass must be answered from the memo, not by a second paid call"
    assert first.passed is False and second.passed is False and second.observed_value == 1
    assert second.reason.startswith("exit 1 (cached from ")
    assert second.reason.endswith("ttl 60m, paid-probe registry floor)")
    assert agent_cache.exists()


def test_an_unregistered_command_with_no_ttl_still_runs_every_time(agent_cache, registry, monkeypatch):
    """LOAD-BEARING NEGATIVE: the floor is not a default cache for every command_succeeds."""
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(FREE))
    predicate.evaluate(_pc(FREE))
    assert len(calls) == 2 and not agent_cache.exists()


def test_the_floor_overrides_a_smaller_ttl(agent_cache, registry, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=5))
    _age_memo(agent_cache, 30)                 # past the filed 5 minutes, inside the 60-minute floor
    r = predicate.evaluate(_pc(cache_ttl_minutes=5))
    assert len(calls) == 1 and "(cached from " in r.reason
    _age_memo(agent_cache, 61)                 # past the floor: the command may run again
    predicate.evaluate(_pc(cache_ttl_minutes=5))
    assert len(calls) == 2


def test_a_ttl_above_the_floor_is_respected_and_reported_as_filed(agent_cache, registry, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=240))
    _age_memo(agent_cache, 100)                # past the floor, inside the filed 240 minutes
    r = predicate.evaluate(_pc(cache_ttl_minutes=240))
    assert len(calls) == 1
    assert r.reason.endswith("ttl 240m)") and "registry floor" not in r.reason


def test_a_zero_ttl_cannot_opt_a_registered_command_out_of_the_floor(agent_cache, registry, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(0, calls))
    predicate.evaluate(_pc(cache_ttl_minutes=0))
    predicate.evaluate(_pc(cache_ttl_minutes=0))
    assert len(calls) == 1


def test_a_live_recheck_still_runs_the_command_but_stores_it_for_the_next_cached_read(
        agent_cache, registry, monkeypatch):
    """command_cache=False (the pre-claim re-check, verification) measures NOW by contract. It must still
    write through, or the selector's older verdict outlives the live failure that just set a defer."""
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc())                                   # selector pass: cached failure
    monkeypatch.setattr(predicate.subprocess, "run", _runner(0, calls))
    live = predicate.evaluate(_pc(), command_cache=False)       # re-check: runs live, now passes
    assert len(calls) == 2 and live.passed is True and "(cached" not in live.reason
    after = predicate.evaluate(_pc())                           # next selector pass: the NEWEST verdict
    assert len(calls) == 2 and after.passed is True


def test_an_invalid_ttl_is_still_unevaluable_before_the_floor_is_considered(agent_cache, registry, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(0, calls))
    r = predicate.evaluate(_pc(cache_ttl_minutes=-1))
    assert "invalid cache_ttl_minutes" in r.reason and calls == []


def test_an_unregistered_cached_reason_is_byte_identical_to_before(agent_cache, registry, monkeypatch):
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, []))
    predicate.evaluate(_pc(FREE, cache_ttl_minutes=60))
    assert predicate.evaluate(_pc(FREE, cache_ttl_minutes=60)).reason.endswith(", ttl 60m)")


def test_a_registry_fault_fails_open_to_the_old_behaviour(agent_cache, registry, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    monkeypatch.setitem(sys.modules, "gates.paid_probe", None)   # the import itself fails
    predicate.evaluate(_pc())
    predicate.evaluate(_pc())
    assert len(calls) == 2 and not agent_cache.exists()


def test_a_world_without_a_registry_is_unaffected(agent_cache, tmp_path, monkeypatch):
    world = tmp_path / "bare-world"
    (world / "config").mkdir(parents=True)
    monkeypatch.setenv("MIND_WORLD", str(world))
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _runner(1, calls))
    predicate.evaluate(_pc())
    predicate.evaluate(_pc())
    assert len(calls) == 2 and not agent_cache.exists()
