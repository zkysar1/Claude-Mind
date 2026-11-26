"""claim-top names the fix commits a claimed or held goal already has (rb-7026).

A goal's fix can land under its own id while its record stays open, and the next Body to
claim it re-derives work already in the tree. Measured 2026-11-24 on one worker Body: 330 tool
calls over 5.5 h, and no write to the record, on a goal whose own-id fix commit had landed two
months before. claim-top now prints, before its CLAIMED or HELD line, the fix/feat/perf/refactor
commits in this checkout whose subject names the goal.

Pinned: only those subject kinds count, only the exact id (not a longer id, not a lettered
sub-goal, not a body-only mention); a bad id or an unreadable repo finds nothing; the line shows
at most three commits and says how many there are; claim-top prints it before CLAIMED and before
HELD, keeps that line last, and prints nothing extra for a goal with no such commit or for a
recurring goal (a fix naming one was a past fire's), whose held rows now carry the flag.

Run:
    STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_worker_landed_hint.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

import worker_execute as we  # noqa: E402

GOAL = "g-900-01"


def _repo(path, commits):
    """A throwaway repo whose history is `commits` [(subject, body)], oldest first, one day apart."""
    path.mkdir()
    git = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(git + ["init", "-q"], check=True)
    for day, (subject, body) in enumerate(commits, start=1):
        env = {**os.environ, "GIT_AUTHOR_DATE": f"2026-09-{day:02d}T12:00:00",
               "GIT_COMMITTER_DATE": f"2026-09-{day:02d}T12:00:00"}
        args = ["commit", "-q", "--allow-empty", "-m", subject] + (["-m", body] if body else [])
        subprocess.run(git + args, check=True, env=env)
    return path


MIXED = [
    ("fix(g-900-01): the defect the goal names", ""),
    ("chore(alpha): iteration churn (g-900-01)", ""),
    ("fix(g-900-010): a longer id", ""),
    ("fix(g-900-01-a): a lettered sub-goal", ""),
    ("docs(g-900-01): record a verdict", ""),
    ("fix(g-900-02): another goal", "see g-900-01 for the background"),
    ("feat: the second part (g-900-01)", ""),
]


def test_only_fix_or_feat_subjects_naming_the_exact_id_count(tmp_path):
    repo = _repo(tmp_path / "r", MIXED)
    found = we.landed_commits(GOAL, repo)
    assert [(d, s) for _, d, s in found] == [
        ("2026-09-07", "feat: the second part (g-900-01)"),
        ("2026-09-01", "fix(g-900-01): the defect the goal names"),
    ], "newest first; chore, docs, a longer id, a sub-goal and a body-only mention do not count"
    assert all(len(sha) >= 7 for sha, _, _ in found)
    assert we.landed_commits("g-900-02", repo)[0][2] == "fix(g-900-02): another goal"  # control


@pytest.mark.parametrize("goal_id", [None, "", "asp-900", "g-900-01; ls", "g-900-01 --all"])
def test_a_string_that_is_not_a_goal_id_finds_nothing(tmp_path, goal_id):
    repo = _repo(tmp_path / "r", MIXED)
    assert we.landed_commits(goal_id, repo) == []


def test_an_unreadable_repo_finds_nothing(tmp_path):
    (tmp_path / "not-a-repo").mkdir()
    assert we.landed_commits(GOAL, tmp_path / "not-a-repo") == []


def test_the_line_shows_three_commits_and_says_how_many_there_are(tmp_path):
    repo = _repo(tmp_path / "r", [(f"fix(g-900-01): part {i}", "") for i in range(1, 6)])
    line = we.landed_hint(GOAL, repo)
    assert line.startswith("[select-walk] LANDED ALREADY? ") and GOAL in line
    assert "part 5" in line and "part 3" in line and "part 2" not in line
    assert "(5 in all)" in line and "git show --stat <sha>" in line
    one = we.landed_hint(GOAL, _repo(tmp_path / "one", MIXED[:1]))
    assert "in all" not in one and "2026-09-01 fix(g-900-01): the defect the goal names" in one
    assert we.landed_hint("g-900-03", repo) == "", "no such commit: no line"


@pytest.fixture
def claim_top(tmp_path, monkeypatch, capsys):
    """claim-top over a stand-in walk and claim, with landed_commits answering from a table."""
    state = tmp_path / "agents" / "alpha" / "session"
    state.mkdir(parents=True)
    (state / "scorer-verdict.json").write_text(json.dumps({"top_goal_id": GOAL}), encoding="utf-8")
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    assert str(we.agent_state_dir("alpha")).startswith(str(tmp_path))  # guard-7706
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: None)
    monkeypatch.setattr(we, "_claim_once", lambda goal_id, agent, source, deviation:
                        (0, json.dumps({"id": goal_id, "status": "in-progress"}), ""))
    monkeypatch.setenv("MIND_SID", "worker-sid-landed")
    monkeypatch.setenv("MIND_AGENT", "alpha")

    def go(rows, landed):
        monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, json.dumps(rows), ""))
        monkeypatch.setattr(we, "landed_commits", lambda goal_id, project_root=None: landed.get(goal_id, []))
        rc = we._main(["claim-top"])
        return rc, capsys.readouterr().out.strip().splitlines()

    return go


LANDED = {GOAL: [("abc1234", "2026-09-28", "fix(g-900-01): the defect the goal names")]}


def test_claim_top_names_the_commits_before_its_claimed_line(claim_top):
    rc, out = claim_top([{"goal_id": GOAL, "source": "world", "verdict": "undetermined"}], LANDED)
    assert rc == 0 and out[-1] == f"CLAIMED {GOAL}"
    hint = [l for l in out if l.startswith("[select-walk] LANDED ALREADY?")]
    assert len(hint) == 1 and "abc1234 2026-09-28 fix(g-900-01)" in hint[0]


def test_claim_top_names_the_commits_of_a_goal_this_session_holds(claim_top):
    rc, out = claim_top([{"goal_id": GOAL, "source": "world", "verdict": "held"}], LANDED)
    assert rc == 0 and out[-1] == f"HELD {GOAL}"
    assert sum(l.startswith("[select-walk] LANDED ALREADY?") for l in out) == 1


def test_a_goal_with_no_such_commit_gets_no_line(claim_top):
    rc, out = claim_top([{"goal_id": GOAL, "source": "world", "verdict": "undetermined"}], {})
    assert rc == 0 and out[-1] == f"CLAIMED {GOAL}"
    assert not any("LANDED ALREADY?" in l for l in out)


@pytest.mark.parametrize("verdict, last", [("undetermined", f"CLAIMED {GOAL}"), ("held", f"HELD {GOAL}")])
def test_a_recurring_goal_gets_no_line_claimed_or_held(claim_top, verdict, last):
    """A fix naming a recurring goal was a past fire's: 35 of 138 had such commits (2026-11-24)."""
    rc, out = claim_top([{"goal_id": GOAL, "source": "world", "verdict": verdict, "recurring": True}], LANDED)
    assert rc == 0 and out[-1] == last
    assert not any("LANDED ALREADY?" in l for l in out)
    rc, out = claim_top([{"goal_id": GOAL, "source": "world", "verdict": verdict, "recurring": False}], LANDED)
    assert rc == 0 and sum("LANDED ALREADY?" in l for l in out) == 1, "control: a one-off goal keeps it"


def test_held_rows_carry_the_record_s_recurring_flag(tmp_path, monkeypatch):
    records = [{"id": "g-900-01", "status": "in-progress", "recurring": True},
               {"id": "g-900-02", "status": "in-progress"}]
    query = tmp_path / "fake-aspirations-query.sh"
    query.write_text("#!/usr/bin/env bash\ncat <<'EOF'\n" + json.dumps(records) + "\nEOF\n", encoding="utf-8")
    query.chmod(0o755)
    monkeypatch.setattr(we, "_ASPIRATIONS_QUERY", query)
    assert [(r["goal_id"], r["recurring"]) for r in we.held_claims("worker-sid-landed")] == [
        ("g-900-01", True), ("g-900-02", False)]
