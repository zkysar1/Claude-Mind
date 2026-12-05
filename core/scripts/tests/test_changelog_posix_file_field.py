""" regression: a changelog row names a nested file with forward slashes on every platform.

Incident (g-115-11675, measured 2026-09-30 on a git-synced world with a Windows box in it): the row's file
field was str() of the relative path, which joins with a backslash on Windows, so one file was recorded under
two names. 14 files were split that way; one agent's presence file alone held 55,315 rows with a slash and
5,227 with a backslash. changelog-read.sh --file (a substring filter) and store-write-amplification.py (a
count by the raw string) each saw part of one file.

A Linux suite cannot run Windows' pathlib, so the Windows half is a stand-in: a Path whose relative_to answers
the way Windows does, with a PureWindowsPath, whose str() joins with a backslash on any host. On a Windows host
the stand-in is the real behaviour and these are plain regressions. test_the_stand_in_reproduces_the_defect is
the positive control: it asserts the fixture really yields a backslash from str(), so a green run means the fix
held and not that the fixture was blind.

The daemon twin and the presence-tick row are pinned in mind_api/tests/test_changelog_posix_file_field.py.
"""
import json
import sys
from pathlib import Path, PureWindowsPath

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]  # core/scripts
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _fileops  # noqa: E402
from storage_backend import LocalBackend  # noqa: E402

# Nested paths of the shapes the incident split, then a depth-4 path.
NESTED = ["knowledge/tree/_tree.yaml", "presence/alpha.jsonl", "a/b/c/d.txt"]


class _WindowsPath(type(Path())):
    """A Path whose relative_to answers the way Windows does: str() of the result uses backslashes."""

    def relative_to(self, *other, **kwargs):
        return PureWindowsPath(*super().relative_to(*other, **kwargs).parts)


@pytest.fixture
def windows_pathlib(monkeypatch):
    monkeypatch.setattr(_fileops, "Path", _WindowsPath)


@pytest.fixture
def agent_dir(tmp_path, monkeypatch):
    """An agent dir under a tmp agents root, with world/meta pinned off it (guard-652, guard-955)."""
    agents = tmp_path / "agents"
    agent = agents / "alpha"
    agent.mkdir(parents=True)
    (tmp_path / "world").mkdir()
    (tmp_path / "meta").mkdir()
    monkeypatch.setattr(_fileops, "WORLD_DIR", tmp_path / "world")
    monkeypatch.setattr(_fileops, "META_DIR", tmp_path / "meta")
    monkeypatch.setattr(_fileops, "agents_root", lambda: agents)
    monkeypatch.setattr(_fileops, "get_backend", lambda: LocalBackend())
    monkeypatch.setenv("MIND_AGENT", "alpha")
    return agent


def _rows(agent):
    p = agent / "changelog.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


def test_the_stand_in_reproduces_the_defect(windows_pathlib, tmp_path):
    """Positive control: the expression the field used before the fix gives a backslash under the stand-in."""
    base = tmp_path.resolve()
    rel = _fileops.Path(base / "presence" / "alpha.jsonl").resolve().relative_to(base)
    assert str(rel) == "presence\\alpha.jsonl"
    assert rel.as_posix() == "presence/alpha.jsonl"


@pytest.mark.parametrize("rel", NESTED)
def test_a_nested_path_is_named_with_forward_slashes_under_windows_pathlib(windows_pathlib, tmp_path, rel):
    base = tmp_path.resolve()
    assert _fileops.changelog_rel_path(base, base / rel) == rel


@pytest.mark.parametrize("rel", NESTED + ["aspirations.jsonl"])
def test_the_same_path_reads_the_same_on_a_posix_host(tmp_path, rel):
    """Control without the stand-in: the helper changed nothing a POSIX box already wrote."""
    base = tmp_path.resolve()
    assert _fileops.changelog_rel_path(base, base / rel) == rel


def test_a_path_outside_the_base_comes_back_as_given(tmp_path):
    base = tmp_path / "world"
    base.mkdir()
    outside = tmp_path / "elsewhere" / "x.txt"
    assert _fileops.changelog_rel_path(base.resolve(), outside) == str(outside)


@pytest.mark.parametrize("rel", NESTED)
def test_append_changelog_writes_forward_slashes_under_windows_pathlib(agent_dir, windows_pathlib, rel):
    """The production data path: append_changelog builds the row, so the field is read back from the file."""
    _fileops.append_changelog(agent_dir, "alpha", agent_dir / rel, "edit")
    assert [r["file"] for r in _rows(agent_dir)] == [rel]
