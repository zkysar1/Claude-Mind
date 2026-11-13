""" regression: a write under session scratch appends no changelog row.

Incident (measured 2026-11-09 by bravo, 2026-11-11 by alpha): the change logger routes a path by
the agent folder that contains it, so a suite run with TMPDIR inside the agent's session scratch
made every locked write a test performed append one ``changelog.jsonl`` row to the agent's REAL
store. Measured: one 30-test file appended 73 rows in under a second; alpha's committed changelog
held 2,431 ``pytest-of`` rows, echo's 2,626. Session scratch is machine-local and reclaimed by age
(temp-store.md), so a row naming it audits nothing.

The skip lives in ``_fileops.is_session_scratch_path`` and is applied by ``append_changelog``
(file layer; every ``locked_*`` write ends in it). The daemon twin is pinned in
``mind_api/tests/test_changelog_scratch_skip.py``.

Each writer test writes a GOVERNED row first. That row is the positive control: it proves the
writer works in this fixture, so "the only row is the governed one" means the scratch call added
none, not that the writer was broken.
"""
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]  # core/scripts
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _fileops  # noqa: E402
import _path_roots  # noqa: E402
from storage_backend import LocalBackend  # noqa: E402

# The one home and the two it replaced (temp-store.md; _path_roots owns them for the L1 hooks).
SCRATCH_PATHS = [
    "temp/scratch/SID/pytest-of-root/pytest-0/test_x0/audit-reports/verdict.json",
    "temp/scratch/probe.json",
    "sessions/SID/scratch/tmp-suite/pytest-of-root/pytest-0/test_x0/log.jsonl",
    "session/scratch/probe.json",
]
# Paths that must still be logged. The last four are near misses: each shares a prefix with a
# scratch home and is NOT one, so a predicate loosened to a bare prefix match goes red here.
GOVERNED_PATHS = [
    "self.md",
    "aspirations.jsonl",
    "sessions/SID/working-memory.yaml",
    "sessions/SID/binding.yaml",
    "session/agent-state",
    "temp/briefing.md",                      # temp/ top level: reviewed staging, not scratch
    "temp/scratch-archive-run1/RECEIPT.md",  # a receipted archive of scratch, not scratch
    "temp/scratchpad/x.md",
    "sessions/SID/scratchy/x.md",
]


@pytest.fixture
def agent_dir(tmp_path, monkeypatch):
    """An agent dir under a tmp agents root, with world/meta pinned off it.

    guard-652: a fixture pinning WORLD_DIR to a temp dir MUST also pin META_DIR, because
    resolve_base_dir walks WORLD > META > AGENT. LocalBackend keeps the run hermetic when a live
    own-cloud daemon is present (guard-955).
    """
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


# --------------------------------------------------------------------------
# The predicate
# --------------------------------------------------------------------------

@pytest.mark.parametrize("rel", SCRATCH_PATHS + ["temp\\scratch\\SID\\x.json", "temp/scratch"])
def test_the_predicate_names_every_scratch_home(rel):
    assert _fileops.is_session_scratch_path(rel)


@pytest.mark.parametrize("rel", GOVERNED_PATHS)
def test_the_predicate_leaves_every_governed_path_alone(rel):
    assert not _fileops.is_session_scratch_path(rel)


def test_the_predicate_agrees_with_the_l1_hooks_on_every_home():
    """_path_roots owns where scratch lives for the two L1 hooks. A fourth home added there and
    not here would reopen this defect for that home, so the three homes are pinned to both."""
    current = _path_roots.scratch_home("alpha", "SID")  # agents/alpha/temp/scratch/SID/
    prefix = "agents/alpha/"
    assert current.startswith(prefix)
    assert _fileops.is_session_scratch_path(current[len(prefix):] + "x.json")
    for retired in ("agents/alpha/sessions/SID/scratch/x.json", "agents/alpha/session/scratch/x.json"):
        assert _path_roots._RETIRED_SCRATCH_RE.search(retired), (
            "the L1 hooks no longer name this retired home; revisit the homes in _fileops")
        assert _fileops.is_session_scratch_path(retired[len(prefix):])


# --------------------------------------------------------------------------
# The file-layer writer
# --------------------------------------------------------------------------

@pytest.mark.parametrize("rel", SCRATCH_PATHS)
def test_append_changelog_skips_scratch_but_logs_a_governed_path(agent_dir, rel):
    _fileops.append_changelog(agent_dir, "alpha", agent_dir / "aspirations.jsonl", "edit")
    _fileops.append_changelog(agent_dir, "alpha", agent_dir / rel, "edit")
    assert [r["file"] for r in _rows(agent_dir)] == ["aspirations.jsonl"]


@pytest.mark.parametrize("rel", GOVERNED_PATHS)
def test_append_changelog_still_logs_every_governed_path(agent_dir, rel):
    _fileops.append_changelog(agent_dir, "alpha", agent_dir / rel, "edit", lines_changed=2)
    rows = _rows(agent_dir)
    assert len(rows) == 1
    assert rows[0]["file"] == rel and rows[0]["action"] == "edit" and rows[0]["lines_changed"] == 2


def test_a_scratch_skip_takes_no_lock(agent_dir):
    """A skipped row must not contend for changelog.lock: the suite runs thousands of these."""
    def _refuse(lock_path, **kwargs):
        raise AssertionError("append_changelog took the changelog lock for a scratch path")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(_fileops, "acquire_lock", _refuse)
        _fileops.append_changelog(agent_dir, "alpha", agent_dir / SCRATCH_PATHS[0], "edit")
    assert _rows(agent_dir) == []


# --------------------------------------------------------------------------
# The production data path (sig-17: a unit test that builds its own input can pass over dead code)
# --------------------------------------------------------------------------

def test_a_locked_write_into_scratch_logs_nothing_but_the_write_still_lands(agent_dir):
    """Drive the real chain pytest's own tmp_path writes take: locked_append_jsonl ->
    resolve_base_dir -> append_changelog. Only the AUDIT ROW is skipped, never the write."""
    scratch = (agent_dir / "temp" / "scratch" / "SID" / "pytest-of-root" / "pytest-0" / "t0"
               / "store-hygiene-overcap-log.jsonl")
    governed = agent_dir / "aspirations.jsonl"
    _fileops.locked_append_jsonl(governed, {"id": "g-1"})
    _fileops.locked_append_jsonl(scratch, {"k": 1})
    assert json.loads(scratch.read_text()) == {"k": 1}
    assert json.loads(governed.read_text()) == {"id": "g-1"}
    assert [r["file"] for r in _rows(agent_dir)] == ["aspirations.jsonl"]
