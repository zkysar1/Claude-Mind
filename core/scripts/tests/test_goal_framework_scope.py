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


# --- --session: encode-session Lane 5.1's scope in one call -------------------------------

REPO_ROOT = SCRIPTS.parent.parent
START = "2026-12-26T10:00:00"
FOREIGN = "tree-edit-since: 3 node(s) modified after X but attributed to another session — not this agent's encoding\n"


def _runner(binding=(0, START + "\n", ""), tree=(1, "", ""), calls=None):
    """A fake subprocess.run for the two child calls; a tuple's rc None raises a timeout."""
    def run(argv, **kw):
        if calls is not None:
            calls.append((argv, kw))
        name = "binding" if any("session-binding-read.sh" in str(a) for a in argv) else "tree"
        assert name == "binding" or any("tree-edit-since.py" in str(a) for a in argv), argv
        rc, out, err = binding if name == "binding" else tree
        if rc is None:
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        return subprocess.CompletedProcess(argv, rc, out, err)
    return run


def _session(repo, capsys, run, *extra):
    rc = M.main(["--session", "--repo", str(repo), *extra], run=run)
    out = capsys.readouterr()
    return rc, out.out.splitlines(), out.err


def test_session_lists_worktree_and_untracked_framework_files(repo, capsys):
    _commit(repo, "base", {"core/scripts/a.py": "0\n", "docs/d.md": "0\n"})
    (repo / "core/scripts/a.py").write_text("edit\n")
    (repo / "docs/d.md").write_text("edit\n")
    for rel in (".claude/rules/r.md", "world/conventions/w.md", "notes.txt"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("new\n")
    calls = []
    rc, lines, _ = _session(repo, capsys, _runner(calls=calls), "--sid", "s-1")
    assert rc == 0
    assert lines == [".claude/rules/r.md", "core/scripts/a.py", "TREE: none", M.SESSION_SCOPE]
    tree_argv, tree_kw = calls[1]
    assert tree_argv[-2:] == [START, "--list"] and tree_kw["env"]["MIND_SID"] == "s-1"
    assert calls[0][0][-3:] == ["s-1", "--field", "started_at"]


def test_session_skip_lines_need_both_halves_empty(repo, capsys):
    rc, lines, err = _session(repo, capsys, _runner(tree=(1, "", FOREIGN)), "--sid", "s-1")
    assert rc == 0 and lines == ["FRAMEWORK: none", "TREE: none", M.SESSION_SCOPE]
    assert "attributed to another session" in err  # the child's note is passed on


@pytest.mark.parametrize("tree, want", [
    ((0, "a/b.md\nc.md\n", ""), ["TREE a/b.md", "TREE c.md"]),
    ((1, "", ""), ["TREE: none"]),
    ((1, "", "tree-edit-since: bad timestamp 'x': Invalid isoformat string\n"),
     ["TREE: UNREADABLE (tree-edit-since rc 1: tree-edit-since: bad timestamp 'x': Invalid isoformat string)"]),
    ((1, "", FOREIGN + "tree-edit-since: no tree dir at /w/knowledge/tree\n"),
     ["TREE: UNREADABLE (tree-edit-since rc 1: tree-edit-since: no tree dir at /w/knowledge/tree)"]),
    ((1, "", "Traceback (most recent call last):\nImportError: x\n"),
     ["TREE: UNREADABLE (tree-edit-since rc 1: Traceback (most recent call last):)"]),
    ((2, "", "boom\n"), ["TREE: UNREADABLE (tree-edit-since rc 2: boom)"]),
    ((0, "", ""), ["TREE: UNREADABLE (tree-edit-since rc 0: 0 line(s) on stdout)"]),
    ((1, "x.md\n", ""), ["TREE: UNREADABLE (tree-edit-since rc 1: 1 line(s) on stdout)"]),
    ((None, "", ""), [f"TREE: UNREADABLE (tree-edit-since rc None: timed out after {M.TREE_TIMEOUT}s)"]),
])
def test_session_tree_branches(repo, capsys, tree, want):
    rc, lines, _ = _session(repo, capsys, _runner(tree=tree), "--sid", "s-1")
    assert rc == 0
    assert lines == ["FRAMEWORK: none", *want, M.SESSION_SCOPE]


@pytest.mark.parametrize("binding, want", [
    ((1, "", ""), "TREE: BLIND (no session start for this SID)"),
    ((0, "null\n", ""), "TREE: BLIND (no session start for this SID)"),
    ((0, "", ""), "TREE: BLIND (no session start for this SID)"),
    ((2, "", "unknown arg: x\n"), "TREE: UNREADABLE (session-binding-read rc 2: unknown arg: x)"),
    ((None, "", ""), "TREE: UNREADABLE (session-binding-read rc None: timed out after 30s)"),
])
def test_session_start_branches_never_read_as_none(repo, capsys, binding, want):
    calls = []
    rc, lines, _ = _session(repo, capsys, _runner(binding=binding, calls=calls), "--sid", "s-1")
    assert rc == 0 and lines[1] == want
    assert len(calls) == 1  # no start, no tree call


def test_session_quoted_start_is_unquoted(repo, capsys):
    calls = []
    _session(repo, capsys, _runner(binding=(0, f'"{START}"\r\n', ""), calls=calls), "--sid", "s-1")
    assert calls[1][0][-2] == START


def test_session_without_a_sid_is_blind_and_calls_nothing(repo, capsys, monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    calls = []
    rc, lines, _ = _session(repo, capsys, _runner(calls=calls))
    assert rc == 0 and lines[1] == "TREE: BLIND (no SID: pass --sid or set MIND_SID)" and calls == []
    monkeypatch.setenv("MIND_SID", "env-sid")
    _session(repo, capsys, _runner(calls=calls))
    assert calls[0][0][-3] == "env-sid"


def test_session_unreadable_git_exits_2_and_never_lists_empty(tmp_path, capsys):
    fresh = tmp_path / "fresh"  # a work tree with no HEAD: git diff HEAD fails
    fresh.mkdir()
    _run(fresh, "init", "-q")
    rc, lines, _ = _session(fresh, capsys, _runner(), "--sid", "s-1")
    assert rc == 2
    assert lines[0].startswith("FRAMEWORK: UNREADABLE (git diff --name-only HEAD failed")
    assert "FRAMEWORK: none" not in lines and lines[1] == "TREE: none"  # the tree half still answers
    rc, lines, _ = _session(tmp_path / "nothing", capsys, _runner(), "--sid", "s-1")
    assert rc == 2 and lines[0].startswith("FRAMEWORK: UNREADABLE (not a git work tree")


def test_session_failed_untracked_read_exits_2(repo, capsys, monkeypatch):
    real = M._git
    monkeypatch.setattr(M, "_git", lambda r, *a: (128, "") if a[0] == "ls-files" else real(r, *a))
    rc, lines, _ = _session(repo, capsys, _runner(), "--sid", "s-1")
    assert rc == 2 and lines[0] == "FRAMEWORK: UNREADABLE (git ls-files --others failed (rc 128))"


@pytest.mark.parametrize("argv", [
    [GID, "--session"], [], ["--session", "--started-at", START], [GID, "--sid", "s-1"],
])
def test_session_usage_errors_exit_2(repo, capsys, argv):
    assert M.main([*argv, "--repo", str(repo)], run=_runner()) == 2
    assert "give a goal id or --session" in capsys.readouterr().err


def test_session_json(repo, capsys):
    _commit(repo, "base", {"core/config/k.yaml": "k\n"})
    (repo / "core/config/k.yaml").write_text("edit\n")
    assert M.main(["--session", "--repo", str(repo), "--sid", "s-1", "--json"],
                  run=_runner(tree=(0, "n.md\n", ""))) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["framework_files"] == ["core/config/k.yaml"] and out["framework_error"] is None
    assert out["tree"] == {"status": "listed", "nodes": ["n.md"], "started_at": START, "why": None}


def test_session_rename_out_of_the_framework_lists_the_old_name(repo, capsys):
    # A staged `git mv` out of the framework set: rename detection used to report only the
    # new name, so the scope read FRAMEWORK: none (alpha's note on PR 807).
    _commit(repo, "base", {"core/scripts/gone.py": "0\n"})
    (repo / "attic").mkdir()
    _run(repo, "mv", "core/scripts/gone.py", "attic/gone.py")
    rc, lines, _ = _session(repo, capsys, _runner(), "--sid", "s-1")
    assert rc == 0 and lines[0] == "core/scripts/gone.py" and "FRAMEWORK: none" not in lines
    assert M.compute(str(repo), GID)["framework_files"] == ["core/scripts/gone.py"]


def test_session_non_ascii_framework_file_is_listed_by_its_real_name(repo, capsys):
    # git quotes a non-ASCII name ("core/scripts/\303\251.py"), which the prefix never matched.
    (repo / "core/scripts").mkdir(parents=True)
    (repo / "core/scripts/caf\u00e9.py").write_text("new\n", encoding="utf-8")
    rc, lines, _ = _session(repo, capsys, _runner(), "--sid", "s-1")
    assert rc == 0 and lines[0] == "core/scripts/caf\u00e9.py"


def test_commit_branch_lists_a_non_ascii_framework_file_by_its_real_name(repo):
    # diff-tree quoted the name too, so a committed café.py dropped out (omni's note on PR 815).
    _commit(repo, f"feat({GID}): add caf\u00e9", {"core/scripts/caf\u00e9.py": "1\n"})
    res = M.compute(str(repo), GID)
    assert res["branch"] == "commits" and res["framework_files"] == ["core/scripts/caf\u00e9.py"]


def test_encode_session_lane_5_1_makes_the_one_call():
    lane = (REPO_ROOT / "core/config/encode-session-lanes/full-pass.md").read_text(encoding="utf-8")
    block = lane[lane.index("5.1. SCOPE"):lane.index("5.2. PROPOSE CHECKS")]
    assert "goal-framework-scope.sh --session" in block
    assert "IF `FRAMEWORK: none` AND `TREE: none`:" in block and "SKIP rest of Lane 5." in block
    assert "`TREE: BLIND` or `TREE: UNREADABLE` = NOT CLEAN (guard-1947)" in block
    assert "git status --short" in block  # the by-hand fallback on exit 2
    assert "tree-edit-since.py" not in block and "session-binding-read" not in block
    why = (REPO_ROOT / "core/config/rationale/encode-session.md").read_text(encoding="utf-8")
    assert "## Why Lane 5.1 covers tracked files and tree nodes only" in why
