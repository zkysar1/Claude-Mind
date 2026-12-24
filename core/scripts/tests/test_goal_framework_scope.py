"""goal-framework-scope.py: the sq-018 step-1 scope filter, against throwaway git repos."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("goal_framework_scope", SCRIPTS / "goal-framework-scope.py")
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)

GID = "g-900-01"


def _run(repo, *args, env=None):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def _commit(repo, message, files, when=None):
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        _run(repo, "add", rel)
    env = dict(os.environ)
    if when is not None:
        stamp = f"@{int(when)} +0000"
        env.update(GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    _run(repo, "commit", "-q", "-m", message, env=env)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _run(r, "init", "-q")
    _run(r, "config", "user.name", "Tester")
    _run(r, "config", "user.email", "t@example.invalid")
    _commit(r, "init", {"README.md": "x\n"}, when=time.time() - 10 * 86400)
    return r


def test_branch_a_subject_match_lists_framework_files_and_author(repo):
    _commit(repo, f"feat({GID}): add thing", {"core/scripts/a.py": "1\n", "docs/n.md": "2\n"})
    res = M.compute(str(repo), GID)
    assert res["branch"] == "commits"
    assert res["framework_files"] == ["core/scripts/a.py"]
    assert res["commits"][0]["author"] == "Tester"
    text = M.render_text(res)
    assert text.splitlines()[0] == "core/scripts/a.py"
    assert "SHA " in text and "Tester" in text


def test_body_only_mention_is_not_a_goal_commit(repo):
    # : a different goal's commit quoting `(<gid>):` in its BODY must not match.
    _commit(repo, f"feat(g-900-02): other\n\nnames ({GID}): in the body",
            {".claude/rules/x.md": "r\n"})
    res = M.compute(str(repo), GID)
    assert res["branch"] == "worktree"
    assert res["framework_files"] == []


def test_commit_older_than_48h_is_ignored(repo):
    _commit(repo, f"fix({GID}): old", {"core/config/c.yaml": "a\n"}, when=time.time() - 3 * 86400)
    assert M.compute(str(repo), GID)["branch"] == "worktree"


def test_old_dated_tip_does_not_hide_recent_commits(repo):
    # guard-4539: no --since; an old-dated commit on top must not empty the result.
    _commit(repo, f"fix({GID}): recent", {"mind_api/src/m.py": "a\n"})
    _commit(repo, "chore: old-dated tip", {"z.txt": "z\n"}, when=time.time() - 30 * 86400)
    res = M.compute(str(repo), GID)
    assert res["framework_files"] == ["mind_api/src/m.py"]


def test_branch_b_labels_prior_goal_files_by_mtime(repo):
    _commit(repo, "base", {"core/scripts/old.py": "0\n", "core/scripts/new.py": "0\n"})
    (repo / "core/scripts/old.py").write_text("prior goal edit\n")
    os.utime(repo / "core/scripts/old.py", (1_000_000_000, 1_000_000_000))
    (repo / "core/scripts/new.py").write_text("this goal edit\n")
    (repo / ".claude/skills/s").mkdir(parents=True)
    (repo / ".claude/skills/s/SKILL.md").write_text("untracked\n")
    res = M.compute(str(repo), GID, started_at="2020-01-01T00:00:00")
    assert res["branch"] == "worktree"
    assert res["framework_files"] == [".claude/skills/s/SKILL.md", "core/scripts/new.py",
                                      "core/scripts/old.py"]
    # Partition, do not filter: the prior file is still listed, and labelled.
    assert res["prior_goal"] == ["core/scripts/old.py"]
    assert "PRIOR-GOAL (mtime < 2020-01-01T00:00:00)" in M.render_text(res)


def test_branch_b_without_started_at_labels_nothing(repo):
    _commit(repo, "base", {"core/scripts/old.py": "0\n"})
    (repo / "core/scripts/old.py").write_text("edit\n")
    res = M.compute(str(repo), GID)
    assert res["framework_files"] == ["core/scripts/old.py"]
    assert res["prior_goal"] == []


def test_world_and_non_framework_paths_are_out_of_scope(repo):
    _commit(repo, f"feat({GID}): mixed", {"world/conventions/x.md": "w\n", "src/app.py": "a\n",
                                          ".claude/settings.json": "{}\n",
                                          ".claude/settings.local.json": "{}\n"})
    res = M.compute(str(repo), GID)
    assert res["framework_files"] == [".claude/settings.json"]


def test_empty_scope_prints_nothing(repo):
    _commit(repo, f"feat({GID}): docs only", {"docs/a.md": "a\n"})
    res = M.compute(str(repo), GID)
    assert res["framework_files"] == []
    assert M.render_text(res) == ""


def test_cap_at_twenty_sets_truncated(repo):
    _commit(repo, f"feat({GID}): many", {f"core/scripts/f{i:02d}.py": "x\n" for i in range(25)})
    res = M.compute(str(repo), GID)
    assert len(res["framework_files"]) == 20 and res["truncated"] is True
    assert "TRUNCATED" in M.render_text(res)


def test_not_a_repo_exits_2(tmp_path, capsys):
    assert M.main([GID, "--repo", str(tmp_path)]) == 2
    assert "not a git work tree" in capsys.readouterr().err


@pytest.mark.parametrize("git_here", [True, False])
def test_without_a_checkout_the_goal_scope_is_what_it_wrote(tmp_path, monkeypatch, capsys, git_here):
    """An installed copy: no .git, and (second case) no git program either."""
    if not git_here:
        monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    home, now = tmp_path / "home", time.time()
    for rel, age in {"core/scripts/old.py": 900, "core/scripts/new.py": 5, ".claude/rules/r.md": 5,
                     "core/scripts/__pycache__/new.pyc": 5, ".claude/logs/x.log": 5,
                     "knowledge/note.md": 5}.items():
        p = home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n")
        os.utime(p, (now - age, now - age))
    since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 60))
    assert M.main([GID, "--repo", str(home), "--started-at", since]) == 0
    assert capsys.readouterr().out.splitlines() == [".claude/rules/r.md", "core/scripts/new.py"]
    later = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now + 60))
    assert M.main([GID, "--repo", str(home), "--started-at", later]) == 0
    assert capsys.readouterr().out == ""
    # nothing to compare with, or no framework here: refused, never an empty scope
    assert M.main([GID, "--repo", str(home)]) == 2
    assert M.main([GID, "--repo", str(tmp_path), "--started-at", since]) == 2
    # a checkout that git cannot read is a fault, not an installed copy
    (home / ".git").write_text("gitdir: /nonexistent\n")
    assert M.main([GID, "--repo", str(home), "--started-at", since]) == 2


def test_bad_started_at_exits_2(repo, capsys):
    _commit(repo, "base", {"core/scripts/a.py": "0\n"})
    (repo / "core/scripts/a.py").write_text("e\n")
    assert M.main([GID, "--repo", str(repo), "--started-at", "yesterday"]) == 2


def test_json_output(repo, capsys):
    _commit(repo, f"feat({GID}): j", {"core/config/k.yaml": "k\n"})
    assert M.main([GID, "--repo", str(repo), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["framework_files"] == ["core/config/k.yaml"] and out["branch"] == "commits"


def test_zulu_and_offset_stamps_parse_to_the_same_instant():
    assert M.parse_started_at("2026-08-10T05:50:29Z") == M.parse_started_at("2026-08-10T05:50:29")
    assert M.parse_started_at("2026-08-10T07:50:29+02:00") == M.parse_started_at("2026-08-10T05:50:29")
