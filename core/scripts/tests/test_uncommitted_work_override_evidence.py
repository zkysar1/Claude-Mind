"""The uncommitted-work gate tests an override's ATTRIBUTION claim against the
evidence, instead of taking the free-text reason at face value (g-378-18695).

THE DEFECT: a worker Body wrote two SKILL.md files, then closed 72 goals with
--override-uncommitted saying they "belong to another session" — one of them
that Body's own earlier unit, whose close reason said "this unit changed no
files" (false). The gate refused each close and the free-text reason waived
every refusal. The mtime evidence alone falsified the FIRST waiver: the files
changed on 2026-12-13 and the Body started on 2026-12-11.

THE CONTRACT PINNED HERE (the goal's two verification outcomes):
  1. A close whose --override-uncommitted reason calls a dirty path another
     session's (or says this unit changed no files) is REFUSED when that path
     changed AFTER the closing Body's started_at and no other session's edit
     record names it. The refusal prints the path, its mtime and the Body's
     start. This reproduces the g-370-12220 shape.
  2. A real other-session attribution still passes: the path changed before the
     Body started, OR another session's edit record names it.

Hermetic: a tmp repo with a committed framework file, a tmp agent dir with a
body-manifest.yaml and an edit ledger, and a monkeypatched delivery-repo list.
No live world or daemon is touched.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "gates"))

import gates.uncommitted_work as uw  # noqa: E402
from gates.uncommitted_work import evaluate  # noqa: E402

AGENT = "testagent"
CLOSING_SID = "aaaa1111bbbb2222cccc3333dddd4444"
OTHER_SID = "eeee5555ffff6666gggg7777hhhh8888"
DIRTY_REL = "core/scripts/test-dirty-file.py"


def _iso(dt) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _make_repo(tmp_path: Path) -> Path:
    """A real git repo with one committed framework file the test then dirties."""
    import subprocess
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    dirty = repo / DIRTY_REL
    dirty.parent.mkdir(parents=True, exist_ok=True)
    dirty.write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", DIRTY_REL], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-q", "-m", "add dirty file"], check=True)
    # Modify it so it is dirty in `git status` (uncommitted change).
    dirty.write_text("x = 2\n", encoding="utf-8")
    return repo


def _make_agent(tmp_path: Path, started_at: datetime, sid: str = CLOSING_SID) -> Path:
    """An agent dir under the repo with a body-manifest.yaml carrying started_at."""
    agent_dir = tmp_path / "repo" / "agents" / AGENT
    sess = agent_dir / "sessions" / sid
    sess.mkdir(parents=True)
    manifest = sess / "body-manifest.yaml"
    manifest.write_text(
        f"unitKey: '{sid}'\nmindKey: '{AGENT}'\nrole: 'worker'\n"
        f"body_state: 'active'\nstarted_at: '{_iso(started_at)}'\n",
        encoding="utf-8")
    return agent_dir


def _write_ledger(agent_dir: Path, rows: list) -> Path:
    """Write an agent-level edit ledger (session/uncommitted-edits.jsonl)."""
    sess_dir = agent_dir / "session"
    sess_dir.mkdir(parents=True, exist_ok=True)
    ledger = sess_dir / "uncommitted-edits.jsonl"
    with open(ledger, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    return ledger


def _set_mtime(path: Path, dt: datetime) -> None:
    epoch = dt.timestamp()
    os.utime(path, (epoch, epoch))


@pytest.fixture
def repo_no_delivery(monkeypatch):
    """evaluate() with the cross-repo delivery scan neutralised (no delivery
    repos), so the test exercises ONLY the dirty-framework + override path."""
    monkeypatch.setattr(uw, "_delivery_repo_roots", lambda world_dir: [])
    return None


def _run(repo, tmp_path, override, started_at, ledger_rows=None, sid=CLOSING_SID):
    agent_dir = _make_agent(tmp_path, started_at, sid)
    if ledger_rows is not None:
        _write_ledger(agent_dir, ledger_rows)
    return evaluate(
        goal_id="g-test-18695",
        override=override,
        repo_path=repo,
        world_dir=tmp_path,          # tmp world: override ledger writes land here
        agent_name=AGENT,
        body_role="worker",
        sid=sid,
    )


def test_the_g370_12220_shape_is_refused(repo_no_delivery, tmp_path):
    """OUTCOME 1: the file changed AFTER the Body started, no other session's
    edit record names it, and the reason says another session owns it — REFUSED,
    with the path, its mtime and the Body's start printed."""
    repo = _make_repo(tmp_path)
    dirty = repo / DIRTY_REL
    body_start = datetime(2026, 12, 11, 13, 57, 12, tzinfo=timezone.utc)
    file_mtime = datetime(2026, 12, 13, 3, 28, 0, tzinfo=timezone.utc)
    _set_mtime(dirty, file_mtime)

    res = _run(repo, tmp_path,
               override="the two dirty SKILL.md files belong to another session",
               started_at=body_start,
               ledger_rows=[])  # empty ledger: no other session names the file

    assert res["would_block"] is True, "a falsified attribution override must be refused"
    assert res.get("override_refused") is True
    assert res["override_applied"] is None, "a refused override is not applied"
    ev = res.get("override_evidence") or {}
    assert ev.get("falsified") is True
    joined = "\n".join(ev.get("evidence", []))
    # The refusal must print the path, its mtime, and the Body's start.
    assert DIRTY_REL in joined
    assert "2026-12-13" in joined          # the file's mtime date
    assert "2026-12-11" in joined          # the Body's start date
    assert "FALSIFIED" in joined


def test_this_unit_changed_no_files_is_refused(repo_no_delivery, tmp_path):
    """OUTCOME 1 (second false-waiver shape): the reason says the unit changed no
    files, but the dirty file changed after the Body started — REFUSED."""
    repo = _make_repo(tmp_path)
    dirty = repo / DIRTY_REL
    body_start = datetime(2026, 12, 11, 13, 57, 12, tzinfo=timezone.utc)
    _set_mtime(dirty, datetime(2026, 12, 13, 3, 28, 0, tzinfo=timezone.utc))

    res = _run(repo, tmp_path,
               override="this unit changed no files; the dirty files are pre-existing",
               started_at=body_start, ledger_rows=[])

    assert res["would_block"] is True
    assert res.get("override_refused") is True
    ev = res.get("override_evidence") or {}
    assert ev.get("falsified") is True


def test_real_attribution_path_changed_before_body_start_passes(repo_no_delivery, tmp_path):
    """OUTCOME 2a: the dirty file changed BEFORE the Body started, so it is not
    this Body's work — the attribution stands and the override WAIVES (no block)."""
    repo = _make_repo(tmp_path)
    dirty = repo / DIRTY_REL
    body_start = datetime(2026, 12, 14, 0, 0, 0, tzinfo=timezone.utc)
    _set_mtime(dirty, datetime(2026, 12, 10, 0, 0, 0, tzinfo=timezone.utc))  # before start

    res = _run(repo, tmp_path,
               override="the dirty file belongs to another session's earlier work",
               started_at=body_start, ledger_rows=[])

    assert res["would_block"] is False, "a true attribution (file predates the Body) waives"
    assert res["override_applied"] is not None
    ev = res.get("override_evidence") or {}
    assert ev.get("falsified") is False
    assert ev.get("checked") is True


def test_real_attribution_other_session_edit_record_passes(repo_no_delivery, tmp_path):
    """OUTCOME 2b: the dirty file changed after the Body started, BUT another
    session's edit record names it — the attribution is proven, override WAIVES."""
    repo = _make_repo(tmp_path)
    dirty = repo / DIRTY_REL
    body_start = datetime(2026, 12, 11, 13, 57, 12, tzinfo=timezone.utc)
    file_mtime = datetime(2026, 12, 13, 3, 28, 0, tzinfo=timezone.utc)
    _set_mtime(dirty, file_mtime)

    ledger = [{
        "file": DIRTY_REL,
        "mtime": file_mtime.timestamp(),
        "edit_ts": _iso(file_mtime),
        "goal_id": "g-other-1",
        "sid": OTHER_SID,
    }]
    res = _run(repo, tmp_path,
               override="the dirty file belongs to another session",
               started_at=body_start, ledger_rows=ledger)

    assert res["would_block"] is False, "a proven other-session writer waives the override"
    assert res["override_applied"] is not None
    ev = res.get("override_evidence") or {}
    assert ev.get("falsified") is False
    joined = "\n".join(ev.get("evidence", []))
    assert OTHER_SID in joined


def test_ordinary_override_is_not_evidence_checked(repo_no_delivery, tmp_path):
    """A reason that names no attribution claim (e.g. 'PR #N open') is not the
    shape this fix targets: the check does not fire and the override waives as
    before (no regression on the legitimate override class)."""
    repo = _make_repo(tmp_path)
    dirty = repo / DIRTY_REL
    body_start = datetime(2026, 12, 11, 13, 57, 12, tzinfo=timezone.utc)
    _set_mtime(dirty, datetime(2026, 12, 13, 3, 28, 0, tzinfo=timezone.utc))

    res = _run(repo, tmp_path, override="PR #491 open, landing tracked separately",
               started_at=body_start, ledger_rows=[])

    assert res["would_block"] is False
    ev = res.get("override_evidence")
    assert ev is None or ev.get("checked") is False, "an ordinary override is not evidence-checked"


def test_no_body_start_fails_open(repo_no_delivery, tmp_path):
    """When the closing Body's started_at cannot be read, the check is inert and
    the override waives as before (fail-open: a gate bug must not freeze closes)."""
    repo = _make_repo(tmp_path)
    dirty = repo / DIRTY_REL
    _set_mtime(dirty, datetime(2026, 12, 13, 3, 28, 0, tzinfo=timezone.utc))

    # Agent dir WITHOUT a body-manifest.yaml: started_at is unreadable.
    agent_dir = tmp_path / "repo" / "agents" / AGENT
    (agent_dir / "sessions" / CLOSING_SID).mkdir(parents=True)

    res = evaluate(
        goal_id="g-test-18695",
        override="the dirty file belongs to another session",
        repo_path=repo, world_dir=tmp_path, agent_name=AGENT,
        body_role="worker", sid=CLOSING_SID)

    assert res["would_block"] is False, "no readable started_at -> fail-open waiver"
    ev = res.get("override_evidence") or {}
    assert ev.get("checked") is True or ev.get("falsified") is False
    joined = "\n".join(ev.get("evidence", []))
    assert "NOT checked" in joined or "fail-open" in joined