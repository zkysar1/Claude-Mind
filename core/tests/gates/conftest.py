"""Shared fixtures for gate-extraction equivalence tests.

Every gate test compares two paths:
  1. The CLI wrapper at core/scripts/<name>-gate.py invoked as a subprocess
  2. The extracted module at core/scripts/gates/<name>.py called in-process

Both must produce byte-identical JSON payloads. The fixtures here construct
tmp git repos so the gates have something dirty/clean to scan without
touching the real repo.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "core" / "scripts"

# Make `from gates.<name> import evaluate` work for in-process direct calls.
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

# The same session pins as core/scripts/tests/conftest.py and mind_api/tests/conftest.py,
# whose comments give each one's reason. A conftest's module-level pins hold for the whole
# pytest process, and the full-suite runner collects this tree beside the others in some
# chunks and alone in others (as a targeted run does), so a pin missing here let a gate
# test see the box's live setting in one run and the pinned value in the next.
# test_conftest_pin_parity.py holds the three conftests and the invisible runner to one
# set; MIND_ALLOW_TMP_OWNCLOUD_PUT is left unset here on purpose (its EXCEPTIONS say why).
os.environ["STORAGE_BACKEND"] = "local"
os.environ.pop("GATE_FIRINGS_SEGMENTED", None)
os.environ.pop("TREE_RETRIEVAL_SPOOLED", None)
os.environ.pop("RETRIEVAL_TRACE_SEGMENTED", None)
os.environ.pop("RT_NO_AUTOSPAWN", None)
os.environ.pop("RT_PORT_FILE", None)
os.environ["MIND_LOCK_LEASE_RENEW"] = "0"
os.environ["MIND_API_DESIGNATED_MINTER"] = ""
os.environ["MIND_EMBEDDING_INDEX_DIR"] = str(
    Path(__file__).resolve().parent / "_no_such_embedding_index"
)
os.environ["RT_STALENESS_WARNED"] = "1"
for _leaky in ("MIND_WORLD", "MIND_META", "MIND_SID", "BODY_WM_PATH", "BODY_ROLE",
               "MIND_CHECKPOINT_PATH"):
    os.environ.pop(_leaky, None)


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Run git with the repo as CWD. Helper to set up tmp repos."""
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=check,
    )


@pytest.fixture
def empty_clean_repo(tmp_path: Path) -> Path:
    """A clean git repo with one committed framework file (CLAUDE.md).

    Gates pointed here should report would_block=False (no dirty files).
    """
    repo = tmp_path / "clean-repo"
    repo.mkdir()
    _git(repo, "init", "--quiet")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    (repo / "CLAUDE.md").write_text("# clean\n", encoding="utf-8")
    _git(repo, "add", "CLAUDE.md")
    _git(repo, "commit", "-m", "initial", "--quiet")
    return repo


@pytest.fixture
def dirty_framework_repo(tmp_path: Path) -> Path:
    """Repo with mixed dirty state: one framework file modified, one new
    framework file untracked, one ephemeral file modified (should be ignored).

    Gates pointed here should report would_block=True with two dirty
    framework files: CLAUDE.md and a new core/scripts/foo.py. The
    journal.jsonl mutation must NOT appear in dirty_framework_files.
    """
    repo = tmp_path / "dirty-repo"
    repo.mkdir()
    _git(repo, "init", "--quiet")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    # Seed: CLAUDE.md committed, journal.jsonl committed.
    (repo / "CLAUDE.md").write_text("# original\n", encoding="utf-8")
    (repo / "alpha").mkdir()
    (repo / "alpha" / "journal.jsonl").write_text(
        '{"session":1}\n', encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial", "--quiet")

    # Dirty: modify CLAUDE.md (framework — should block), add new
    # core/scripts/foo.py (framework, untracked — should block), and
    # modify journal.jsonl (agent state churn — should be ignored).
    (repo / "CLAUDE.md").write_text("# modified\n", encoding="utf-8")
    (repo / "core").mkdir()
    (repo / "core" / "scripts").mkdir()
    (repo / "core" / "scripts" / "foo.py").write_text("# new\n", encoding="utf-8")
    (repo / "alpha" / "journal.jsonl").write_text(
        '{"session":1}\n{"session":2}\n', encoding="utf-8",
    )
    return repo


@pytest.fixture
def world_with_ledger(tmp_path: Path):
    """Tmp WORLD_DIR for override-audit-log writes. Returns (world_dir, agent)."""
    world = tmp_path / "world"
    world.mkdir()
    return world, "alpha"
