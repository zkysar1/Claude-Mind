"""Tests for execution-feedback-post.py (state-update Step 8.11).

Every test injects a fake `run`, so no goal store or board is read or written.
"""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "execution-feedback-post.py"
_spec = importlib.util.spec_from_file_location("execution_feedback_post", SCRIPT)
efp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(efp)

ARGS = ["--goal-id", "g-115-01", "--clarity", "4", "--scope", "2", "--verify", "3",
        "--friction", "medium", "--notes", "Missing a dependency"]


class Fake:
    def __init__(self, rows, post_rc=0):
        self.rows = rows
        self.posts = []
        self.post_rc = post_rc

    def __call__(self, script, *args, stdin=None):
        if script == "aspirations-query.sh":
            assert args == ("--goal-field", "id", "g-115-01", "--full")
            return 0, json.dumps(self.rows), ""
        if script == "board-post.sh":
            self.posts.append((args, json.loads(stdin)))
            return self.post_rc, "", "board down" if self.post_rc else ""
        raise AssertionError(script)


def _out(capsys, run, argv=ARGS):
    assert efp.main(argv, run=run) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture(autouse=True)
def _agent(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")


def test_posts_feedback_to_the_goals_author(capsys):
    run = Fake([{"id": "g-115-01", "source": "world", "filed_by_agent": "bravo",
                 "discovered_by": "g-114-07"}])
    r = _out(capsys, run)
    assert r["action"] == "posted" and r["created_by"] == "bravo"
    assert r["line"] == "▸ Execution feedback: clarity=4 scope=2 verify=3 friction=medium"
    (args, fb), = run.posts
    assert args == ("--channel", "feedback", "--type", "execution-feedback",
                    "--tags", "g-115-01,created_by:bravo")
    assert fb == {"goal_id": "g-115-01", "created_by": "bravo", "executed_by": "alpha",
                  "clarity": 4, "scope_accuracy": 2, "verification_quality": 3,
                  "friction": "medium", "notes": "Missing a dependency"}


def test_discovered_by_is_never_read_as_the_author(capsys):
    run = Fake([{"id": "g-115-01", "source": "world", "discovered_by": "g-114-07"}])
    r = _out(capsys, run)
    assert r == {"action": "skip", "reason": "author unknown", "created_by": "unknown"}
    assert run.posts == []


def test_created_by_is_the_fallback_and_own_goals_skip(capsys):
    run = Fake([{"id": "g-115-01", "source": "world", "created_by": "alpha"}])
    assert _out(capsys, run)["reason"] == "own goal" and run.posts == []


def test_only_the_world_row_counts(capsys):
    run = Fake([{"id": "g-115-01", "source": "agent", "filed_by_agent": "zeta"}])
    r = _out(capsys, run)
    assert r["action"] == "error" and "world queue" in r["reason"]


def test_dry_run_posts_nothing(capsys):
    run = Fake([{"id": "g-115-01", "source": "world", "filed_by_agent": "bravo"}])
    r = _out(capsys, run, ARGS + ["--dry-run"])
    assert r["action"] == "dry-run" and r["feedback"]["executed_by"] == "alpha"
    assert run.posts == []


def test_failed_post_is_reported(capsys):
    run = Fake([{"id": "g-115-01", "source": "world", "filed_by_agent": "bravo"}], post_rc=1)
    r = _out(capsys, run)
    assert r["action"] == "error" and "board-post.sh exit 1" in r["reason"]


def test_ratings_outside_1_to_5_are_refused(capsys):
    with pytest.raises(SystemExit):
        efp.main(["--goal-id", "g-1", "--clarity", "6", "--scope", "2", "--verify", "3",
                  "--friction", "low"], run=Fake([]))


def test_no_agent_bound_is_an_error(capsys, monkeypatch):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    monkeypatch.delenv("MIND_AGENT", raising=False)
    r = _out(capsys, Fake([]))
    assert r["action"] == "error" and "no agent bound" in r["reason"]
