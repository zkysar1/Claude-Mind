""": the daemon twin skips session scratch exactly as _fileops.append_changelog does.

The file-layer half, the incident and the table of homes live in
core/scripts/tests/test_changelog_scratch_skip.py. This file pins the twin: it must DELEGATE to the
one predicate (rb-3733: a restated mirror rots) and must write a governed row while skipping a
scratch one. The governed row goes first so it is the positive control: "the only row is the
governed one" then means the scratch call added none, not that the writer was broken.
"""
from __future__ import annotations

import json

import pytest

from mind_api.src import changelog  # imports file_locks, which puts core/scripts on sys.path

import _fileops  # noqa: E402


def _rows(base):
    p = base / "changelog.jsonl"
    return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []


@pytest.fixture
def agent_dir(tmp_path):
    d = tmp_path / "agents" / "alpha"
    d.mkdir(parents=True)
    return d


def test_the_twin_delegates_to_the_one_predicate():
    assert changelog.is_session_scratch_path is _fileops.is_session_scratch_path


@pytest.mark.parametrize("rel", [
    "temp/scratch/SID/pytest-of-root/pytest-0/test_x0/verdict.json",  # the one home
    "sessions/SID/scratch/tmp-suite/x.json",                          # the two it replaced
    "session/scratch/x.json",
])
def test_the_twin_skips_scratch_but_logs_a_governed_path(agent_dir, rel):
    changelog.append(agent_dir, "alpha", agent_dir / "aspirations.jsonl", "edit")
    changelog.append(agent_dir, "alpha", agent_dir / rel, "edit")
    assert [r["file"] for r in _rows(agent_dir)] == ["aspirations.jsonl"]


@pytest.mark.parametrize("rel", [
    "temp/briefing.md",                      # temp/ top level is reviewed staging, not scratch
    "temp/scratch-archive-run1/RECEIPT.md",  # a receipted archive of scratch, not scratch
    "sessions/SID/binding.yaml",
])
def test_the_twin_still_logs_what_is_not_scratch(agent_dir, rel):
    changelog.append(agent_dir, "alpha", agent_dir / rel, "edit", lines_changed=3)
    rows = _rows(agent_dir)
    assert len(rows) == 1 and rows[0]["file"] == rel and rows[0]["lines_changed"] == 3
