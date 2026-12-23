"""Tests for episode-chain-step.py (episode-chain retry bookkeeping).

Every test injects a fake `run` holding working memory and goals in a dict,
and passes a temporary budget file and config, so nothing live is touched.
"""
import importlib.util
import json
from datetime import datetime
from pathlib import Path

import yaml

SCRIPT = Path(__file__).resolve().parent.parent / "episode-chain-step.py"
_spec = importlib.util.spec_from_file_location("episode_chain_step", SCRIPT)
ecs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ecs)


class Fake:
    def __init__(self, chain=None):
        self.wm = {"episode_chain": chain}
        self.goal = {}
        self.diary = []
        self.calls = []

    def __call__(self, script, *args, stdin=None):
        self.calls.append(script)
        if script == "context-budget-banner.sh":
            return 0, "CTX: raw 40% | zone normal\n", ""
        if script == "wm-read.sh":
            return 0, json.dumps(self.wm.get(args[0])), ""
        if script == "wm-set.sh":
            self.wm[args[0]] = json.loads(stdin)
            return 0, "", ""
        if script == "aspirations-update-goal.sh":
            assert args[0] == "--source"
            self.goal[args[3]] = args[4]
            return 0, "{}", ""
        if script == "execution-diary.sh":
            self.diary.append(json.loads(stdin))
            return 0, "", ""
        raise AssertionError(script)


def _files(tmp_path, zone="normal", overrides=None):
    b = tmp_path / "context-budget.json"
    b.write_text(json.dumps({"zone": zone}), encoding="utf-8")
    c = tmp_path / "aspirations.yaml"
    c.write_text(yaml.safe_dump({"episode_chaining": {"context_zone_override":
                 overrides if overrides is not None else {"tight": 0, "normal": 1, "fresh": 2}}}),
                 encoding="utf-8")
    return b, c


def test_decide_retry_when_under_the_zone_cap(tmp_path):
    b, c = _files(tmp_path, "fresh")
    r = ecs.decide("g-1-01", Fake(), b, c)
    assert r["action"] == "retry" and r["max_episodes"] == 2 and r["next_episode"] == 1
    assert r["banner"].startswith("CTX:")


def test_decide_counts_only_this_goals_chain(tmp_path):
    b, c = _files(tmp_path, "normal")
    other = {"goal_id": "g-9-09", "current_episode": 1, "episodes": [{}]}
    assert ecs.decide("g-1-01", Fake(other), b, c)["action"] == "retry"


def test_decide_max_reached_clears_the_chain(tmp_path):
    b, c = _files(tmp_path, "normal")
    run = Fake({"goal_id": "g-1-01", "current_episode": 1, "episodes": [{}]})
    r = ecs.decide("g-1-01", run, b, c)
    assert r["action"] == "max-reached" and r["cleared"] is True
    assert run.wm["episode_chain"] is None


def test_tight_zone_never_retries(tmp_path):
    b, c = _files(tmp_path, "tight")
    assert ecs.decide("g-1-01", Fake(), b, c)["action"] == "max-reached"


def test_missing_budget_or_uncovered_zone_is_an_error_not_a_default(tmp_path, capsys):
    b, c = _files(tmp_path, "normal", overrides={"tight": 0, "fresh": 2})
    run = Fake()
    assert ecs.main(["decide", "--goal-id", "g-1", "--budget-file", str(b), "--config", str(c)],
                    run=run) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["action"] == "error" and "no fallback" in out["error"]
    ecs.main(["decide", "--goal-id", "g-1", "--budget-file", str(tmp_path / "none.json"),
              "--config", str(c)], run=run)
    out = json.loads(capsys.readouterr().out)
    assert out["action"] == "error" and "no retry" in out["error"]


def test_record_builds_the_chain_and_the_goal_history():
    run = Fake()
    entry = {"approach": "Tried the cache path.", "outcome": None,
             "key_observations": ["cache cold", "timeout at 30s"],
             "reflection": "The cache was never warm.\nTry warming first."}
    r = ecs.record("g-1-01", "world", 2, entry, run, now=datetime(2026, 12, 19, 12, 0, 0))
    assert r["episode"] == 1 and r["line"].startswith("▸ EPISODE CHAIN: Attempt 2/2")
    chain = run.wm["episode_chain"]
    assert chain["goal_id"] == "g-1-01" and chain["current_episode"] == 1 and chain["max_episodes"] == 2
    ep = chain["episodes"][0]
    assert ep["episode"] == 1 and ep["outcome"] == "failed" and ep["timestamp"] == "2026-12-19T12:00:00"
    assert json.loads(run.goal["episode_history"]) == chain["episodes"]
    assert run.goal["status"] == "in-progress"
    assert run.diary == [{"entry_type": "approach_change", "goal_id": "g-1-01",
                          "content": "Episode 1/2: The cache was never warm."}]
    assert run.calls.index("aspirations-update-goal.sh") < run.calls.index("execution-diary.sh")


def test_record_appends_to_this_goals_chain_and_replaces_anothers():
    run = Fake({"goal_id": "g-1-01", "current_episode": 1, "max_episodes": 2,
                "episodes": [{"episode": 1}]})
    ecs.record("g-1-01", "agent", 2, {"approach": "a", "reflection": "r"}, run)
    assert [e["episode"] for e in run.wm["episode_chain"]["episodes"]] == [1, 2]
    run2 = Fake({"goal_id": "g-9-09", "current_episode": 1, "episodes": [{"episode": 1}]})
    ecs.record("g-1-01", "agent", 1, {"approach": "a", "reflection": "r"}, run2)
    assert run2.wm["episode_chain"]["goal_id"] == "g-1-01"
    assert [e["episode"] for e in run2.wm["episode_chain"]["episodes"]] == [1]


def test_record_refuses_an_entry_without_the_models_reflection(capsys):
    run = Fake()
    ecs.main(["record", "--goal-id", "g-1", "--source", "world", "--max-episodes", "1"],
             run=run, stdin=json.dumps({"approach": "a"}))
    out = json.loads(capsys.readouterr().out)
    assert out["action"] == "error" and "reflection" in out["error"]
    assert "wm-set.sh" not in run.calls


def test_clear_only_this_goals_chain():
    run = Fake({"goal_id": "g-9-09", "current_episode": 1})
    assert ecs.clear("g-1-01", run)["action"] == "unchanged" and run.wm["episode_chain"]
    assert ecs.clear("g-9-09", run)["action"] == "cleared" and run.wm["episode_chain"] is None
