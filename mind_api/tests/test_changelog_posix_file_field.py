""": the daemon's changelog row constructors name a nested file with forward slashes.

The helper, the incident and the stand-in's rationale are in core/scripts/tests/test_changelog_posix_file_field.py.
The daemon builds two rows of its own, the write path's twin (mind_api/src/changelog.py, append) and the
presence-tick row (hooks_eval._changelog_row), and each must call the one helper in _fileops instead of restating
its expression (rb-3733: a restated mirror rots). The Windows half is the same stand-in: a Path whose
relative_to answers with a PureWindowsPath, whose str() joins with a backslash on any host.
test_the_stand_in_reproduces_the_defect is its positive control, so a green run means the fix held and not that
the fixture was blind.
"""
from __future__ import annotations

import json
from pathlib import Path, PureWindowsPath

import pytest

from mind_api.src import changelog  # imports file_locks, which puts core/scripts on sys.path
from mind_api.src.endpoints import hooks_eval as he

import _fileops  # noqa: E402

NESTED = ["knowledge/tree/_tree.yaml", "presence/alpha.jsonl", "a/b/c/d.txt"]


class _WindowsPath(type(Path())):
    """A Path whose relative_to answers the way Windows does: str() of the result uses backslashes."""

    def relative_to(self, *other, **kwargs):
        return PureWindowsPath(*super().relative_to(*other, **kwargs).parts)


@pytest.fixture
def windows_pathlib(monkeypatch):
    # Every module that builds a row gets the stand-in, so a row expression restated inline in one of them (the
    # shape  removed) fails as surely as a helper that lost its as_posix().
    for mod in (_fileops, changelog, he):
        monkeypatch.setattr(mod, "Path", _WindowsPath)


@pytest.fixture
def agent_dir(tmp_path):
    d = tmp_path / "agents" / "alpha"
    d.mkdir(parents=True)
    return d


@pytest.fixture
def world(tmp_path):
    d = tmp_path / "world"
    d.mkdir()
    return d


def _rows(base):
    p = base / "changelog.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


def test_the_stand_in_reproduces_the_defect(windows_pathlib, tmp_path):
    """Positive control: the expression the field used before the fix gives a backslash under the stand-in."""
    base = tmp_path.resolve()
    rel = _fileops.Path(base / "presence" / "alpha.jsonl").resolve().relative_to(base)
    assert str(rel) == "presence\\alpha.jsonl"


def test_the_twin_delegates_to_the_one_helper():
    assert changelog.changelog_rel_path is _fileops.changelog_rel_path


@pytest.mark.parametrize("rel", NESTED)
def test_the_twin_names_a_nested_file_with_forward_slashes_under_windows_pathlib(agent_dir, windows_pathlib, rel):
    changelog.append(agent_dir, "alpha", agent_dir / rel, "edit")
    assert [r["file"] for r in _rows(agent_dir)] == [rel]


@pytest.mark.parametrize("rel", NESTED)
def test_the_presence_row_names_a_nested_file_with_forward_slashes_under_windows_pathlib(world, windows_pathlib, rel):
    # The row builder is handed the stand-in too: the expression  replaced called methods on the object
    # it was handed.
    he._changelog_row(world, _WindowsPath(world / rel))
    assert [(r["file"], r["agent"], r["action"], r["lines_changed"]) for r in _rows(world)] == [
        (rel, "system", "edit", 1)]


@pytest.mark.parametrize("rel", NESTED + ["aspirations.jsonl"])
def test_both_rows_read_the_same_on_a_posix_host(agent_dir, world, rel):
    """Control without the stand-in: the helper changed nothing a POSIX box already wrote."""
    changelog.append(agent_dir, "alpha", agent_dir / rel, "edit")
    he._changelog_row(world, world / rel)
    assert [r["file"] for r in _rows(agent_dir)] == [rel]
    assert [r["file"] for r in _rows(world)] == [rel]
