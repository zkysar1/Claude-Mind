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


# ---------------------------------------------------------------------------
# What the refusal says when the edit records name no writer (2026-12-17)
# ---------------------------------------------------------------------------
# Measured on a checkout several sessions shared: three files other sessions had
# written each carried a newest edit record with no session (two sessions of the
# closing agent had a shell call in flight, so the shell-call recorder listed both
# under `candidates`). The refusal read "it is this Body's work" and told the closer
# to commit the files or revert them. The close is still refused; these tests pin
# what the refusal and its audit row say.

def _run_with_row(repo, tmp_path, row, override="the dirty file belongs to another session"):
    """One dirty file changed after the Body started, with `row` as its newest edit
    record (None: no record at all)."""
    dirty = repo / DIRTY_REL
    body_start = datetime(2026, 12, 14, 12, 16, 16, tzinfo=timezone.utc)
    file_mtime = datetime(2026, 12, 17, 14, 17, 43, tzinfo=timezone.utc)
    _set_mtime(dirty, file_mtime)
    rows = []
    if row is not None:
        rows = [dict({"file": DIRTY_REL, "mtime": file_mtime.timestamp(),
                      "edit_ts": _iso(file_mtime), "goal_id": ""}, **row)]
    return _run(repo, tmp_path, override=override, started_at=body_start, ledger_rows=rows)


def test_a_record_that_lists_candidates_is_unattributed_and_still_refused(
        repo_no_delivery, tmp_path, capsys):
    """The newest record names no writer and lists two sessions with a shell call in
    flight, the closing one among them: REFUSED as before, read as UNATTRIBUTED, and
    never called this Body's work."""
    repo = _make_repo(tmp_path)
    res = _run_with_row(repo, tmp_path, {"sid": "", "candidates": [OTHER_SID, CLOSING_SID]})

    assert res["would_block"] is True, "no record names another writer: the claim stays refused"
    assert res.get("override_refused") is True
    assert res["override_applied"] is None
    ev = res.get("override_evidence") or {}
    assert ev.get("unattributed") == [DIRTY_REL]
    assert ev.get("falsified") is False, "the records name no writer, so nothing is falsified"
    assert ev.get("dirty_files") == res["dirty_framework_files"] == [DIRTY_REL]
    joined = "\n".join(ev.get("evidence", []))
    assert "UNATTRIBUTED " + DIRTY_REL in joined
    assert "FALSIFIED" not in joined and "this Body's work" not in joined
    assert OTHER_SID[:8] in joined and CLOSING_SID[:8] in joined
    assert "the closing session is one of them" in joined
    err = capsys.readouterr().err
    assert "is not shown by the evidence on this box" in err
    assert "so they are this unit's work" not in err
    assert "Never commit or revert a file this unit did not write" in err


def test_a_record_that_names_no_session_is_unattributed(repo_no_delivery, tmp_path):
    """A newest record with no session and no candidates is UNATTRIBUTED too, and the
    close stays refused."""
    repo = _make_repo(tmp_path)
    res = _run_with_row(repo, tmp_path, {"sid": ""})

    assert res["would_block"] is True and res.get("override_refused") is True
    ev = res.get("override_evidence") or {}
    assert ev.get("unattributed") == [DIRTY_REL] and ev.get("falsified") is False
    joined = "\n".join(ev.get("evidence", []))
    assert "names no session" in joined and "this Body's work" not in joined


def test_a_record_that_names_the_closing_session_is_falsified(
        repo_no_delivery, tmp_path, capsys):
    """The newest record names the closing session: the file IS this Body's work, the
    claim is FALSIFIED, and the remedy to commit it stands."""
    repo = _make_repo(tmp_path)
    res = _run_with_row(repo, tmp_path, {"sid": CLOSING_SID})

    assert res["would_block"] is True and res.get("override_refused") is True
    ev = res.get("override_evidence") or {}
    assert ev.get("falsified") is True and ev.get("unattributed") == []
    assert "FALSIFIED " + DIRTY_REL in "\n".join(ev.get("evidence", []))
    err = capsys.readouterr().err
    assert "is falsified by the evidence on this box" in err
    assert "so they are this unit's work" in err
    assert "Never commit or revert a file this unit did not write" in err


def test_the_audit_row_names_an_unattributed_refusal():
    """The audit row says which refusal it was and carries the files the claim was
    about, so a count of falsified claims leaves out one the records could not test."""
    unattributed = uw._override_refusal_record(
        "g-test-1", {"falsified": False, "unattributed": [DIRTY_REL],
                     "dirty_files": [DIRTY_REL], "evidence": ["UNATTRIBUTED x"]},
        "another session")
    assert unattributed["verdict"] == "refused-unattributed-override"
    assert unattributed["dirty_files"] == [DIRTY_REL]
    assert unattributed["unattributed_files"] == [DIRTY_REL]

    falsified = uw._override_refusal_record(
        "g-test-1", {"falsified": True, "unattributed": [], "dirty_files": [DIRTY_REL],
                     "evidence": ["FALSIFIED x"]}, "another session")
    assert falsified["verdict"] == "refused-falsified-override"

    mixed = uw._override_refusal_record(
        "g-test-1", {"falsified": True, "unattributed": ["b.py"],
                     "dirty_files": [DIRTY_REL, "b.py"], "evidence": []}, "another session")
    assert mixed["verdict"] == "refused-falsified-override", "one own file makes the claim false"
    assert mixed["unattributed_files"] == ["b.py"]

    legacy = uw._override_refusal_record("g-test-1", {"falsified": True, "evidence": ["e"]}, "x")
    assert legacy["verdict"] == "refused-falsified-override" and legacy["dirty_files"] == []


def test_the_gate_firing_label_follows_the_verdict(monkeypatch):
    """Both refusals are logged as a block (the close is refused either way); the
    trigger says which one it was."""
    import _gate_log
    seen = []
    monkeypatch.setattr(_gate_log, "log", lambda *a, **k: seen.append((a, k)))

    uw._gate_block_log("g-test-1", {"falsified": False, "unattributed": [DIRTY_REL],
                                    "evidence": []}, "another session")
    uw._gate_block_log("g-test-1", {"falsified": True, "evidence": []}, "another session")

    assert [k["trigger_matched"] for _, k in seen] == ["unattributed-override",
                                                      "falsified-override"]
    assert all(a[:2] == ("uncommitted-work-gate", "block") for a, _ in seen)
