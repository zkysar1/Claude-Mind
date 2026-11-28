"""pr_ready predicate (): a wait that ends when a PR leaves draft.

All gh probes are monkeypatched; no network. Cache isolation via a tmp agent
dir + MIND_AGENT env so the per-agent session cache never touches live state.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import predicate  # noqa: E402


PRED = {"id": "pr539", "type": "pr_ready", "repo": "acme/widget-service", "pr": 539}
KEY = "acme/widget-service#539#ready"


@pytest.fixture()
def agent_cache(tmp_path, monkeypatch):
    agent_root = tmp_path / "agents" / "testag"
    (agent_root / "session").mkdir(parents=True)
    monkeypatch.setenv("MIND_AGENT", "testag")
    monkeypatch.setattr(predicate, "_agent_dir", lambda name: agent_root)
    return agent_root / "session" / "pr-merge-state-cache.json"


def _gh(state, is_draft, calls=None):
    def fake_run(cmd, **kw):
        if calls is not None:
            calls.append(cmd)
        return SimpleNamespace(returncode=0,
                               stdout=json.dumps({"state": state, "isDraft": is_draft}),
                               stderr="")
    return fake_run


def _gh_error(calls=None):
    def fake_run(cmd, **kw):
        if calls is not None:
            calls.append(cmd)
        return SimpleNamespace(returncode=1, stdout="", stderr="gh: network unreachable")
    return fake_run


def _age(agent_cache):
    cache = json.loads(agent_cache.read_text())
    cache[KEY]["checked_at"] = "2020-01-01T00:00:00"
    agent_cache.write_text(json.dumps(cache))


def test_given_draft_pr_when_evaluated_then_not_ready_and_evaluable(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _gh("OPEN", True, calls))
    r = predicate.evaluate(dict(PRED))
    assert r.passed is False
    assert r.evaluable is True
    assert "draft" in r.reason and r.observed_value["is_draft"] is True
    assert calls[0][:3] == ["gh", "pr", "view"] and "state,isDraft" in calls[0]


def test_given_ready_open_pr_when_evaluated_then_passes_and_caches(agent_cache, monkeypatch):
    monkeypatch.setattr(predicate.subprocess, "run", _gh("OPEN", False))
    r = predicate.evaluate(dict(PRED))
    assert r.passed is True
    assert r.observed_value == {"state": "OPEN", "is_draft": False, "source": "probe"}
    assert json.loads(agent_cache.read_text())[KEY]["is_draft"] is False


def test_given_merged_pr_when_evaluated_then_passes_terminally(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _gh("MERGED", False, calls))
    assert predicate.evaluate(dict(PRED)).passed is True
    _age(agent_cache)
    r = predicate.evaluate(dict(PRED))
    assert r.passed is True and r.observed_value["source"] == "cache"
    assert len(calls) == 1


def test_given_closed_unmerged_pr_when_evaluated_then_fails_with_warning(agent_cache, monkeypatch):
    monkeypatch.setattr(predicate.subprocess, "run", _gh("CLOSED", False))
    r = predicate.evaluate(dict(PRED))
    assert r.passed is False
    assert "CLOSED without merge" in r.reason


def test_given_fresh_draft_cache_when_evaluated_then_no_reprobe(agent_cache, monkeypatch):
    calls = []
    monkeypatch.setattr(predicate.subprocess, "run", _gh("OPEN", True, calls))
    predicate.evaluate(dict(PRED))
    r = predicate.evaluate(dict(PRED))
    assert r.passed is False and r.observed_value["source"] == "cache"
    assert len(calls) == 1


def test_given_expired_draft_cache_when_pr_marked_ready_then_reprobe_clears(agent_cache, monkeypatch):
    monkeypatch.setattr(predicate.subprocess, "run", _gh("OPEN", True))
    assert predicate.evaluate(dict(PRED)).passed is False
    _age(agent_cache)
    monkeypatch.setattr(predicate.subprocess, "run", _gh("OPEN", False))
    r = predicate.evaluate(dict(PRED))
    assert r.passed is True and r.observed_value["source"] == "probe"


def test_given_probe_error_with_stale_cache_then_stale_verdict_used(agent_cache, monkeypatch):
    monkeypatch.setattr(predicate.subprocess, "run", _gh("OPEN", True))
    predicate.evaluate(dict(PRED))
    _age(agent_cache)
    monkeypatch.setattr(predicate.subprocess, "run", _gh_error())
    r = predicate.evaluate(dict(PRED))
    assert r.passed is False and r.observed_value["source"] == "stale-cache"


def test_given_probe_error_without_cache_then_fails_closed_but_evaluable(agent_cache, monkeypatch):
    monkeypatch.setattr(predicate.subprocess, "run", _gh_error())
    r = predicate.evaluate(dict(PRED))
    assert r.passed is False
    assert r.evaluable is True
    assert "gh probe failed" in r.reason


def test_given_unexpected_payload_when_evaluated_then_not_a_pass(agent_cache, monkeypatch):
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout=json.dumps({"state": "OPEN"}), stderr="")
    monkeypatch.setattr(predicate.subprocess, "run", fake_run)
    r = predicate.evaluate(dict(PRED))
    assert r.passed is False
    assert "isDraft" in r.reason


@pytest.mark.parametrize("bad", [
    {"repo": "no-slash", "pr": 539},
    {"repo": "acme/widget-service", "pr": 0},
    {"repo": "acme/widget-service", "pr": True},
    {"repo": "acme/widget-service"},
])
def test_given_malformed_predicate_then_unevaluable(agent_cache, bad):
    r = predicate.evaluate({"id": "x", "type": "pr_ready", **bad})
    assert r.passed is False and r.evaluable is False


def test_given_pr_merged_cache_entry_for_same_pr_then_ready_key_is_separate(agent_cache, monkeypatch):
    agent_cache.write_text(json.dumps({"acme/widget-service#539":
        {"state": "OPEN", "checked_at": "2099-01-01T00:00:00"}}))
    monkeypatch.setattr(predicate.subprocess, "run", _gh("OPEN", False))
    assert predicate.evaluate(dict(PRED)).passed is True
