"""test_check_tree_index_parses.py — pre-commit Gate 17 and iteration-push's push check: refuse a
knowledge-tree index the tree readers cannot load (g-115-12629).

Measured on a peer deployment, 2026-10-15: a hand-edited summary put one lone apostrophe inside a
single-quoted scalar of the index (PyYAML: expected <block end>, line 3781 column 275). No commit
or push gate parsed the file, iteration-push pushed it, and two boxes' retrieve.sh answered a
ParserError (rc 1, 0 bytes) until a hand fix about 14 minutes later.

Real git repos in tmp_path (guard-1276: never under agents/<agent>/temp, which is gitignored inside
the live repo so `git init` there walks UP to the real one). The gate is also pinned against the
real reader (tree.read_tree) so the two cannot drift apart unseen.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
GATE = CORE_SCRIPTS / "check-tree-index-parses.py"
PUSH_SH = CORE_SCRIPTS / "iteration-push.sh"
HOOK = CORE_SCRIPTS.parent / "githooks" / "pre-commit"
for _p in (str(CORE_SCRIPTS), str(SCRIPT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _bash_helpers import BASH  # noqa: E402

INDEX = "world/knowledge/tree/_tree.yaml"
OVERRIDE_ENV = "TREE_INDEX_PARSE_OVERRIDE"

CLEAN = "last_updated: '2026-10-31'\nnodes:\n  alpha:\n    summary: 'a note'\n    file: alpha.md\n"
CLEAN_2 = "last_updated: '2026-11-01'\nnodes:\n  alpha:\n    summary: 'a note, revised'\n    file: alpha.md\n"
# Line 4 closes the single-quoted scalar at the apostrophe in "it's".
BROKEN = "last_updated: '2026-11-01'\nnodes:\n  alpha:\n    summary: 'it's broken'\n    file: alpha.md\n"


def _load_gate():
    spec = importlib.util.spec_from_file_location("check_tree_index_parses", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


G = _load_gate()


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout.strip()


def _write(repo: Path, rel: str, content: str) -> None:
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")


def _stage(repo: Path, rel: str, content: str) -> None:
    _write(repo, rel, content)
    _git(repo, "add", rel)


def _commit(repo: Path, rel: str, content: str, msg: str) -> None:
    _stage(repo, rel, content)
    _git(repo, "commit", "-q", "-m", msg)


def _init(path: Path) -> Path:
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], capture_output=True, text=True, check=True)
    _git(path, "config", "user.email", "gate@example.invalid")
    _git(path, "config", "user.name", "gate")
    return path


def _env(**extra: str) -> dict:
    env = dict(os.environ)
    env.pop(OVERRIDE_ENV, None)
    env["STORAGE_BACKEND"] = "local"
    env.update(extra)
    return env


def _gate(repo: Path, *args: str, **env_extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(GATE), *args, "--repo", str(repo)],
                          capture_output=True, text=True, timeout=120, env=_env(**env_extra), cwd=str(repo))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repo whose HEAD carries a clean index and one unrelated file."""
    work = _init(tmp_path / "work")
    _write(work, "README.md", "r\n")
    _commit(work, INDEX, CLEAN, "seed")
    return work


# --------------------------------------------------------------------------- #
# the verdict itself
# --------------------------------------------------------------------------- #
def test_clean_index_has_no_problem():
    assert G.find_problem(CLEAN.encode("utf-8")) is None


def test_unescaped_apostrophe_is_named_by_line_and_text():
    problem = G.find_problem(BROKEN.encode("utf-8"))
    assert problem is not None
    assert problem.line == 4
    assert "it's broken" in problem.snippet, problem.snippet


@pytest.mark.parametrize("blob", [
    b"",                                  # an emptied file: safe_load -> None
    b"- a\n- b\n",                        # a list at the top level
    b"last_updated: x\n",                 # a mapping without `nodes`
    b"nodes: {}\n\xff\xfe",               # bytes that are not UTF-8
    b"nodes: {}\n\x00",                   # a character YAML refuses
    b"nodes: [unclosed\n",                # a truncated write
])
def test_reader_rejections_beyond_a_lone_apostrophe_are_findings(blob):
    assert G.find_problem(blob) is not None


@pytest.mark.parametrize("blob", [b"nodes: {}\n", b"nodes:\n", "\N{BYTE ORDER MARK}nodes: {}\n".encode("utf-8")])
def test_shapes_the_reader_accepts_are_not_findings(blob):
    assert G.find_problem(blob) is None


@pytest.mark.parametrize("path,expected", [
    ("world/knowledge/tree/_tree.yaml", True),
    ("knowledge/tree/_tree.yaml", True),
    ("another-world/knowledge/tree/_tree.yaml", True),
    (".claude/skills/_tree.yaml", False),                       # a different index with a different reader
    ("world/knowledge/tree/sub/_tree.yaml", False),             # the index sits directly in knowledge/tree/
    ("x-knowledge/tree/_tree.yaml", False),                     # a component boundary, not a substring
    ("world/knowledge/tree/_tree.yaml.bak", False),
])
def test_only_the_knowledge_tree_index_is_in_scope(path, expected):
    assert G.is_tree_index(path) is expected


def test_the_gate_agrees_with_the_real_reader(tmp_path, monkeypatch):
    """The gate must reject exactly what tree.read_tree() cannot load - no more, no less."""
    import tree
    import yaml

    samples = [CLEAN, BROKEN, "", "- a\n", "foo: 1\n", "nodes: {}\n", "nodes:\n", "nodes: [unclosed\n",
               "nodes: {}\n\x00", "\N{BYTE ORDER MARK}nodes: {}\n", "nodes:\n\ta: 1\n"]
    sample_bytes = [s.encode("utf-8") for s in samples] + [b"nodes: {}\n\xff\xfe"]
    path = tmp_path / "_tree.yaml"
    monkeypatch.setitem(tree.__dict__, "TREE_PATH", str(path))
    for blob in sample_bytes:
        path.write_bytes(blob)
        try:
            tree.read_tree()
            reader_rejects = False
        except (SystemExit, UnicodeDecodeError, yaml.YAMLError):
            reader_rejects = True
        assert (G.find_problem(blob) is not None) == reader_rejects, blob


# --------------------------------------------------------------------------- #
# pre-commit: --staged
# --------------------------------------------------------------------------- #
def test_staged_unescaped_apostrophe_is_refused_with_the_line_named(repo):
    _stage(repo, INDEX, BROKEN)
    proc = _gate(repo, "--staged")
    assert proc.returncode == 1, proc.stderr
    assert f"{INDEX}:4:" in proc.stderr
    assert "it's broken" in proc.stderr
    assert OVERRIDE_ENV in proc.stderr
    assert "git restore --staged" in proc.stderr


def test_staged_clean_index_commits_unchanged_and_silently(repo):
    _stage(repo, INDEX, CLEAN_2)
    proc = _gate(repo, "--staged")
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == "" and proc.stdout == ""


def test_nothing_staged_passes(repo):
    _write(repo, INDEX, BROKEN)  # broken but NOT staged: not this gate's business
    assert _gate(repo, "--staged").returncode == 0


def test_staged_deletion_of_the_index_passes(repo):
    _git(repo, "rm", "-q", INDEX)
    assert _gate(repo, "--staged").returncode == 0


def test_a_broken_file_that_is_not_the_index_is_out_of_scope(repo):
    _stage(repo, "notes/other.yaml", BROKEN)
    _stage(repo, ".claude/skills/_tree.yaml", BROKEN)
    _stage(repo, "world/knowledge/tree/sub/_tree.yaml", BROKEN)
    assert _gate(repo, "--staged").returncode == 0


def test_an_index_in_any_world_directory_is_in_scope(repo):
    _stage(repo, "second-world/knowledge/tree/_tree.yaml", BROKEN)
    proc = _gate(repo, "--staged")
    assert proc.returncode == 1
    assert "second-world/knowledge/tree/_tree.yaml" in proc.stderr


def test_the_staged_blob_decides_not_the_working_tree(repo):
    _stage(repo, INDEX, BROKEN)
    _write(repo, INDEX, CLEAN_2)  # fixed on disk, never re-added: the commit would still carry the break
    assert _gate(repo, "--staged").returncode == 1
    _stage(repo, INDEX, CLEAN_2)
    _write(repo, INDEX, BROKEN)   # staged blob clean, working copy broken: the commit is fine
    assert _gate(repo, "--staged").returncode == 0


def test_override_passes_and_says_so(repo):
    _stage(repo, INDEX, BROKEN)
    proc = _gate(repo, "--staged", **{OVERRIDE_ENV: "repair in two commits"})
    assert proc.returncode == 0
    assert "OVERRIDDEN" in proc.stderr and "repair in two commits" in proc.stderr
    assert _gate(repo, "--staged", **{OVERRIDE_ENV: "   "}).returncode == 1


# --------------------------------------------------------------------------- #
# iteration-push, the gate's side: --push-range
# --------------------------------------------------------------------------- #
def test_push_range_refuses_a_changed_unparseable_index(repo):
    base = _git(repo, "rev-parse", "HEAD")
    _commit(repo, INDEX, BROKEN, "break the index")
    proc = _gate(repo, "--push-range", base, "HEAD")
    assert proc.returncode == 1, proc.stderr
    assert f"{INDEX}:4:" in proc.stderr
    assert "Nothing was pushed" in proc.stderr


def test_push_range_does_not_refuse_an_index_this_push_does_not_change(repo):
    _commit(repo, INDEX, BROKEN, "already on the remote")
    base = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "notes/unrelated.md", "x\n", "unrelated work")
    assert _gate(repo, "--push-range", base, "HEAD").returncode == 0


def test_push_range_judges_the_tip_not_the_history(repo):
    base = _git(repo, "rev-parse", "HEAD")
    _commit(repo, INDEX, BROKEN, "break the index")
    _commit(repo, INDEX, CLEAN_2, "fix the index")
    assert _gate(repo, "--push-range", base, "HEAD").returncode == 0


# --------------------------------------------------------------------------- #
# --file, and the gate's own faults
# --------------------------------------------------------------------------- #
def test_file_mode_checks_one_file_on_disk(repo):
    _write(repo, "a.yaml", BROKEN)
    _write(repo, "b.yaml", CLEAN)
    broken = _gate(repo, "--file", "a.yaml")
    assert broken.returncode == 1 and "a.yaml:4:" in broken.stderr
    clean = _gate(repo, "--file", "b.yaml")
    assert clean.returncode == 0 and "OK" in clean.stdout


def test_file_mode_reports_a_missing_file_as_could_not_check_never_as_a_pass(repo):
    proc = _gate(repo, "--file", "no-such-file.yaml")
    assert proc.returncode == 3, proc.stderr
    assert "could not check" in proc.stderr


def test_file_mode_is_not_cleared_by_an_inherited_override(repo):
    _write(repo, "a.yaml", BROKEN)
    assert _gate(repo, "--file", "a.yaml", **{OVERRIDE_ENV: "left over in the shell"}).returncode == 1


def test_the_apostrophe_hint_appears_only_when_the_offending_line_has_one(repo):
    _write(repo, "a.yaml", BROKEN)
    assert "apostrophe" in _gate(repo, "--file", "a.yaml").stderr
    _write(repo, "tabbed.yaml", "nodes:\n\ta: 1\n")
    tabbed = _gate(repo, "--file", "tabbed.yaml")
    assert tabbed.returncode == 1 and "apostrophe" not in tabbed.stderr


def test_a_non_git_directory_fails_open_and_says_so(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    proc = _gate(plain, "--staged")
    assert proc.returncode == 0
    assert "WARNING" in proc.stderr and "NOT refusing" in proc.stderr


def test_an_unknown_revision_fails_open_and_says_so(repo):
    proc = _gate(repo, "--push-range", "no-such-rev", "also-missing")
    assert proc.returncode == 0
    assert "WARNING" in proc.stderr and "NOT refusing" in proc.stderr


def test_missing_pyyaml_fails_open_and_says_so(repo):
    _stage(repo, INDEX, BROKEN)
    code = ("import runpy, sys; sys.modules['yaml'] = None; sys.argv = sys.argv[1:]; "
            "runpy.run_path(sys.argv[0], run_name='__main__')")
    proc = subprocess.run([sys.executable, "-c", code, str(GATE), "--staged", "--repo", str(repo)],
                          capture_output=True, text=True, timeout=120, env=_env(), cwd=str(repo))
    assert proc.returncode == 0, proc.stderr
    assert "WARNING" in proc.stderr and "NOT refusing" in proc.stderr


# --------------------------------------------------------------------------- #
# wiring
# --------------------------------------------------------------------------- #
def test_wired_into_the_pre_commit_hook_before_the_advisory_tail():
    hook = HOOK.read_text(encoding="utf-8")
    assert "_gate check-tree-index-parses" in hook
    assert "check-tree-index-parses.py" in hook and "--staged" in hook
    gate_at = hook.index("_gate check-tree-index-parses")
    assert hook.rindex("if git diff --cached --name-only", 0, gate_at) > hook.index("_gate check-framework-origin-writes"), \
        "Gate 17 must run only when an index is staged"
    assert gate_at < hook.index("ADVISORY 16"), "the warn-only tail stays last"


def _push_env():
    return _env(MIND_AGENT="testagent", MIND_SID="testsid-0000")


def _run_push(repo: Path, *flags: str, **env_extra: str) -> subprocess.CompletedProcess:
    env = _push_env()
    env.update(env_extra)
    return subprocess.run([BASH, PUSH_SH.as_posix(), "--repo", str(repo), "--min-commits", "1",
                           "--fetch-interval-min", "0", "--strict", *flags],
                          capture_output=True, text=True, timeout=180, env=env)


@pytest.fixture
def pushable(tmp_path: Path):
    """A bare origin and a clone that has pushed a clean index; origin and clone agree."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(origin)], capture_output=True, check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], capture_output=True, text=True, check=True)
    _git(work, "config", "user.email", "gate@example.invalid")
    _git(work, "config", "user.name", "gate")
    _commit(work, INDEX, CLEAN, "seed")
    _git(work, "push", "-q", "-u", "origin", "main")
    return origin, work


def test_iteration_push_refuses_to_push_an_unparseable_index(pushable):
    origin, work = pushable
    before = _git(origin, "rev-parse", "main")
    _commit(work, INDEX, BROKEN, "break the index")
    proc = _run_push(work)
    assert proc.returncode == 1, proc.stderr
    assert "REFUSING TO PUSH" in proc.stderr and f"{INDEX}:4:" in proc.stderr
    assert _git(origin, "rev-parse", "main") == before, "the broken index reached origin"


def test_iteration_push_refuses_in_a_dry_run_too(pushable):
    _, work = pushable
    _commit(work, INDEX, BROKEN, "break the index")
    proc = _run_push(work, "--dry-run")
    assert proc.returncode == 1, proc.stderr
    assert "REFUSING TO PUSH" in proc.stderr and "WOULD push" not in proc.stderr


def test_iteration_push_pushes_a_clean_index_unchanged(pushable):
    origin, work = pushable
    _commit(work, INDEX, CLEAN_2, "revise the index")
    proc = _run_push(work)
    assert proc.returncode == 0, proc.stderr
    assert "push OK" in proc.stderr and "REFUSING" not in proc.stderr
    assert _git(origin, "rev-parse", "main") == _git(work, "rev-parse", "HEAD")


def test_iteration_push_override_pushes_and_the_gate_says_so(pushable):
    origin, work = pushable
    _commit(work, INDEX, BROKEN, "break the index")
    proc = _run_push(work, **{OVERRIDE_ENV: "peer repair in flight"})
    assert proc.returncode == 0, proc.stderr
    assert "OVERRIDDEN" in proc.stderr
    assert _git(origin, "rev-parse", "main") == _git(work, "rev-parse", "HEAD")


def test_iteration_push_is_not_wedged_by_a_break_it_does_not_carry(pushable):
    """Origin already holds the break; unrelated work must still land (it carries nothing new)."""
    origin, work = pushable
    _commit(work, INDEX, BROKEN, "the break reaches origin by another road")
    _git(work, "push", "-q", "origin", "main")
    _commit(work, "notes/unrelated.md", "x\n", "unrelated work")
    proc = _run_push(work)
    assert proc.returncode == 0, proc.stderr
    assert _git(origin, "rev-parse", "main") == _git(work, "rev-parse", "HEAD")


def test_the_worker_carrier_still_ships_commits_that_carry_a_break(pushable):
    """The carrier ref is not what readers load; refusing it would strand a Body's commits ()."""
    origin, work = pushable
    _commit(work, INDEX, BROKEN, "break the index")
    proc = subprocess.run([BASH, PUSH_SH.as_posix(), "--repo", str(work), "--push-worker-ref",
                           "--worker-ref-agent", "testagent", "--worker-ref-sid", "testsid-0000",
                           "--fetch-interval-min", "0"],
                          capture_output=True, text=True, timeout=180, env=_push_env())
    ref = _git(origin, "for-each-ref", "--format=%(objectname)", "refs/workers/testagent/testsid-0000")
    assert ref == _git(work, "rev-parse", "HEAD"), proc.stderr


def test_iteration_push_checks_before_both_pushes_of_the_branch():
    """The first push and the push-race retry both go through the one helper."""
    src = PUSH_SH.read_text(encoding="utf-8")
    helper_calls = [i for i in range(len(src)) if src.startswith("_ip_tree_index_gate || ", i)
                    or src.startswith("! _ip_tree_index_gate", i)]
    first_push = src.index('PUSH_OUT="$(GIT_TERMINAL_PROMPT=0 $IP_TMO git -C "$REPO" push origin "$BRANCH"')
    retry_push = src.index('RPUSH_OUT="$(GIT_TERMINAL_PROMPT=0 $IP_TMO git -C "$REPO" push origin "$BRANCH"')
    assert len(helper_calls) == 2, helper_calls
    assert helper_calls[0] < first_push < helper_calls[1] < retry_push
