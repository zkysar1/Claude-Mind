""" — the archive sweep must archive created_at-only records.

THE BUG. `archive_sweep` read `created_str = rec.get("created", "")` and then
`date.fromisoformat(created_str[:10])`. For a record written with only
`created_at` (the pre-fix session-end hook shape) the parse fails on the empty
string, the ValueError is caught, and the record is skipped — so it is never
archived unless it is already flagged `archived`. An unflagged created_at-only
record had NO way out of experience.jsonl.

THE FIX, in BOTH copies together (guard-130/547/742 — the daemon copy is the
live path):
  - mind_api/src/endpoints/experience_write.py `archive_sweep._pick`
  - core/scripts/experience.py `cmd_archive_sweep`
`created_str = rec.get("created") or rec.get("created_at", "")`, and the parse
is wrapped in `str(...)` so a None created_at cannot raise TypeError outside
the try (the old `created_str[:10]` raised AttributeError on None, another
skip path).

Two behavioural tests, one per copy, each over a fixture store: a stale record
carrying ONLY created_at is archived (moved from live to archive), and the
source pin asserts the fallback expression is present in both sources so a
revert on either side fails even before the behavioural test runs.
"""
from __future__ import annotations

import ast
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]        # core/scripts
_ROOT = _SCRIPTS.parents[1]                           # PROJECT_ROOT
for _p in (str(_SCRIPTS), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _conflict_fixture as CF  # noqa: E402
from mind_api.src.endpoints import experience_write as EW  # noqa: E402

DAEMON_PATH = _ROOT / "mind_api" / "src" / "endpoints" / "experience_write.py"
CLI_PATH = _SCRIPTS / "experience.py"

_RESYNC = (
    "Both implementations must carry the created_at fallback. Re-read "
    "core/scripts/experience.py cmd_archive_sweep AND "
    "mind_api/src/endpoints/experience_write.py archive_sweep._pick together "
    "before changing either (guard-130/547/742, g-115-16027)."
)


def _stale_created_at_only_rec(rec_id="exp-at-only"):
    """A record with created_at but NO created — the pre-fix hook shape."""
    today = date.today()
    return {
        "id": rec_id, "type": "chat_session", "category": "framework",
        "summary": "a stale record stamped only with created_at",
        "content_path": "traces/seed.md", "archived": False,
        "retrieval_stats": {"retrieval_count": 0, "times_useful": 0,
                            "times_noise": 0, "utility_ratio": 0.0,
                            "last_retrieved": None},
        "created_at": (today - timedelta(days=400)).isoformat() + "T00:00:00",
    }


def _fresh_created_at_only_rec(rec_id="exp-at-fresh"):
    """created_at-only but recent — must NOT be archived."""
    today = date.today()
    return {
        "id": rec_id, "type": "chat_session", "category": "framework",
        "summary": "a fresh record stamped only with created_at",
        "content_path": "traces/seed.md", "archived": False,
        "retrieval_stats": {"retrieval_count": 0, "times_useful": 0,
                            "times_noise": 0, "utility_ratio": 0.0,
                            "last_retrieved": None},
        "created_at": today.isoformat() + "T00:00:00",
    }


# ---------------------------------------------------------------------------
# Source pins — fail if either copy loses the fallback
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", [DAEMON_PATH, CLI_PATH])
def test_archive_sweep_source_has_created_at_fallback(path):
    """Parsed, never imported: the fallback expression must be present in both
    copies' sweep functions. Catches a revert that deletes `created_at`."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        if node.name not in ("archive_sweep", "cmd_archive_sweep"):
            continue
        for sub in ast.walk(node):
            # Look for `... .get("created") or ... .get("created_at" ...)`
            if (isinstance(sub, ast.BoolOp) and isinstance(sub.op, ast.Or)
                    and len(sub.values) == 2):
                src = ast.unparse(sub)
                if "created_at" in src:
                    found = True
                    break
        if found:
            break
    assert found, (
        f"no created_at fallback found in {path.name} — the sweep will skip "
        f"created_at-only records again. " + _RESYNC)


# ---------------------------------------------------------------------------
# Daemon behavioural test — archive_sweep via EW.archive_sweep(ctx)
# ---------------------------------------------------------------------------

@pytest.fixture()
def agent_dir(tmp_path):
    d = tmp_path / "agents" / "foxtrot"
    d.mkdir(parents=True)
    traces = tmp_path / "traces"
    traces.mkdir()
    (traces / "seed.md").write_text("x" * 300, encoding="utf-8")
    return d


@pytest.fixture(autouse=True)
def _quiet_side_effects(monkeypatch):
    monkeypatch.setattr(EW.history, "snapshot", lambda *a, **k: None)
    monkeypatch.setattr(EW.changelog, "append", lambda *a, **k: None)
    monkeypatch.setattr(EW, "assert_not_cruft", lambda *a, **k: None)


def _ctx(agent_dir: Path, body=None, query=None):
    return SimpleNamespace(
        headers={"x-mind-agent": "foxtrot"},
        body=json.dumps(body).encode("utf-8") if body is not None else b"",
        query=query or {},
        paths=SimpleNamespace(agent=agent_dir, world=agent_dir.parent,
                              project_root=agent_dir.parent.parent),
    )


def _live(agent_dir: Path):
    return [json.loads(x) for x in
            (agent_dir / "experience.jsonl").read_text().splitlines() if x.strip()]


def _archive(agent_dir: Path):
    return [json.loads(x) for x in
            (agent_dir / "experience-archive.jsonl").read_text().splitlines() if x.strip()]


def test_daemon_sweep_archives_created_at_only_record(agent_dir, tmp_path):
    """A stale created_at-only record is archived by the daemon sweep."""
    (agent_dir / "experience.jsonl").write_text(
        json.dumps(_stale_created_at_only_rec()) + "\n", encoding="utf-8")
    (agent_dir / "experience-archive.jsonl").write_text("", encoding="utf-8")

    resp = EW.archive_sweep(_ctx(agent_dir))
    assert resp.status == 200, f"sweep failed: {resp.body}"

    live_ids = {r["id"] for r in _live(agent_dir)}
    arch_ids = {r["id"] for r in _archive(agent_dir)}
    assert "exp-at-only" in arch_ids, (
        "the sweep did not archive the created_at-only record — it is still "
        "stuck in live with no way out")
    assert "exp-at-only" not in live_ids, (
        "the sweep archived the record but left it in live")


def test_daemon_sweep_keeps_fresh_created_at_only_record(agent_dir, tmp_path):
    """A fresh created_at-only record is NOT archived (age guard works)."""
    (agent_dir / "experience.jsonl").write_text(
        json.dumps(_fresh_created_at_only_rec()) + "\n", encoding="utf-8")
    (agent_dir / "experience-archive.jsonl").write_text("", encoding="utf-8")

    resp = EW.archive_sweep(_ctx(agent_dir))
    assert resp.status == 200, f"sweep failed: {resp.body}"

    live_ids = {r["id"] for r in _live(agent_dir)}
    assert "exp-at-fresh" in live_ids, (
        "the sweep archived a fresh record — the age guard is broken")
    assert _archive(agent_dir) == [], (
        "the sweep archived a fresh record into the archive")


# ---------------------------------------------------------------------------
# CLI behavioural test — cmd_archive_sweep via the imported module
# ---------------------------------------------------------------------------

def test_cli_sweep_archives_created_at_only_record(tmp_path, monkeypatch):
    """A stale created_at-only record is archived by the CLI twin."""
    import experience as exp_cli  # noqa: E402

    live_p = tmp_path / "experience.jsonl"
    arch_p = tmp_path / "experience-archive.jsonl"
    live_p.write_text(json.dumps(_stale_created_at_only_rec()) + "\n",
                      encoding="utf-8")
    arch_p.write_text("", encoding="utf-8")

    monkeypatch.setattr(exp_cli, "LIVE_PATH", live_p)
    monkeypatch.setattr(exp_cli, "ARCHIVE_PATH", arch_p)
    monkeypatch.setattr(exp_cli, "_update_meta", lambda: None)

    # cmd_archive_sweep reads LIVE_PATH / ARCHIVE_PATH as module globals.
    exp_cli.cmd_archive_sweep(SimpleNamespace())

    live_ids = {r["id"] for r in
                [json.loads(x) for x in live_p.read_text().splitlines() if x.strip()]}
    arch_ids = {r["id"] for r in
                [json.loads(x) for x in arch_p.read_text().splitlines() if x.strip()]}
    assert "exp-at-only" in arch_ids, (
        "the CLI sweep did not archive the created_at-only record")
    assert "exp-at-only" not in live_ids, (
        "the CLI sweep archived the record but left it in live")