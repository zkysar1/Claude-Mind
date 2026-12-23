# Tests for core/scripts/check-bare-store-ids.py and its wiring into
# promotion-preflight.sh (). A bare guard-NNN / rb-NNN in promoted rule or
# convention prose is refused; a qualified id, a filename and a field name are not.
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]
CHECK = SCRIPTS / "check-bare-store-ids.py"
WRAPPER = SCRIPTS / "promotion-preflight.sh"


def _tree(base: Path, rules: str, conv: str = "clean prose\n") -> Path:
    (base / ".claude/rules").mkdir(parents=True)
    (base / "core/config/conventions").mkdir(parents=True)
    (base / ".claude/rules/a.md").write_text(rules, encoding="utf-8")
    (base / "core/config/conventions/b.md").write_text(conv, encoding="utf-8")
    return base


def _check(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CHECK), "--root", str(root)],
                          capture_output=True, text=True)


def test_qualified_filename_and_field_forms_pass(tmp_path):
    root = _tree(tmp_path, "see guard-6621@ayoai-mind and rb-12@zds-mind\n"
                           "(`rb-349-prose-filter.md`) and `rb-334.preventive_guardrail`\n")
    r = _check(root)
    assert r.returncode == 0, r.stdout


def test_a_bare_id_is_refused_with_its_location(tmp_path):
    root = _tree(tmp_path, "fine\nthe guard-7749 rule\n", "also rb-5 here\n")
    r = _check(root)
    assert r.returncode == 1
    assert ".claude/rules/a.md:2:guard-7749" in r.stdout
    assert "core/config/conventions/b.md:1:rb-5" in r.stdout


def test_a_missing_scope_directory_is_not_a_pass(tmp_path):
    r = _check(tmp_path)
    assert r.returncode == 2


def test_the_live_repo_has_no_bare_id():
    r = _check(SCRIPTS.parents[1])
    assert r.returncode == 0, r.stdout[-400:]


def test_preflight_wrapper_refuses_a_source_with_a_bare_id(tmp_path):
    src = _tree(tmp_path / "src", "the guard-7749 rule\n")
    tgt = tmp_path / "tgt"
    tgt.mkdir()
    r = subprocess.run([BASH, WRAPPER.as_posix(), "--source", src.as_posix(), "--target", tgt.as_posix()],
                       capture_output=True, text=True)
    assert r.returncode == 2
    assert "REFUSED" in r.stderr and "guard-7749" in r.stderr


def _git_repo(base: Path) -> Path:
    """A real git repo with the checker at core/scripts, on a branch named main."""
    _tree(base, "clean prose\n")
    (base / "core/scripts").mkdir(parents=True)
    shutil.copy(CHECK, base / "core/scripts/check-bare-store-ids.py")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=base, check=True)
    subprocess.run(["git", "config", "user.email", "test@test.invalid"], cwd=base, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=base, check=True)
    return base


def _staged_check(repo: Path) -> subprocess.CompletedProcess:
    """Run the checker's --staged mode over the repo's staged paths, as the
    pre-commit hook does (g-115-15980 Gate 19)."""
    paths = subprocess.run(["git", "diff", "--cached", "--name-only", "--diff-filter=d"],
                           cwd=repo, capture_output=True, text=True, check=True).stdout
    return subprocess.run([sys.executable, str(CHECK), "--staged", "--root", str(repo)],
                          input=paths, capture_output=True, text=True)


def test_staged_mode_refuses_a_bare_id_in_the_index(tmp_path):
    repo = _git_repo(tmp_path)
    (repo / ".claude/rules/a.md").write_text("fine\nthe guard-7749 rule\n", encoding="utf-8")
    subprocess.run(["git", "add", ".claude/rules/a.md"], cwd=repo, check=True)
    r = _staged_check(repo)
    assert r.returncode == 1, r.stdout
    assert ".claude/rules/a.md:2:guard-7749" in r.stdout


def test_staged_mode_reads_the_index_not_the_working_tree(tmp_path):
    # The  lesson: on a dirty checkout the working tree and the index
    # diverge; the gate must judge what the commit carries, not what sits on disk.
    repo = _git_repo(tmp_path)
    (repo / ".claude/rules/a.md").write_text("clean prose\n", encoding="utf-8")
    subprocess.run(["git", "add", ".claude/rules/a.md"], cwd=repo, check=True)
    # Working tree gets a bare id WITHOUT staging it: the commit would NOT carry it.
    (repo / ".claude/rules/a.md").write_text("clean prose\nthe guard-7749 rule\n", encoding="utf-8")
    r = _staged_check(repo)
    assert r.returncode == 0, r.stdout + r.stderr


def test_staged_mode_allows_qualified_and_out_of_scope_paths(tmp_path):
    repo = _git_repo(tmp_path)
    (repo / ".claude/rules/a.md").write_text("see guard-6621@ayoai-mind\n", encoding="utf-8")
    (repo / "core/scripts/other.md").write_text("out of scope guard-7749\n", encoding="utf-8")
    subprocess.run(["git", "add", ".claude/rules/a.md", "core/scripts/other.md"], cwd=repo, check=True)
    r = _staged_check(repo)
    assert r.returncode == 0, r.stdout + r.stderr


def test_staged_mode_missing_index_entry_warns_but_does_not_block(tmp_path):
    repo = _git_repo(tmp_path)
    (repo / ".claude/rules/a.md").write_text("clean prose\n", encoding="utf-8")
    subprocess.run(["git", "add", ".claude/rules/a.md"], cwd=repo, check=True)
    subprocess.run(["git", "rm", "-q", "--cached", ".claude/rules/a.md"], cwd=repo, check=True)
    r = _staged_check(repo)
    assert r.returncode == 0, r.stdout + r.stderr


def test_pre_commit_hook_wires_the_checker(tmp_path):
    # The wiring goal's core lesson (mechanism query): a gate named in a hook
    # but never EXECUTED is dead code. Assert the hook's staged-framework path
    # reaches the checker, in the shape Gate 19 ships (2026-12-19).
    hook = Path(__file__).resolve().parents[2] / "githooks" / "pre-commit"
    text = hook.read_text(encoding="utf-8")
    assert "check-bare-store-ids" in text
    assert "_gate check-bare-store-ids" in text
    assert "--staged" in text


if __name__ == "__main__":
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", __file__]))
