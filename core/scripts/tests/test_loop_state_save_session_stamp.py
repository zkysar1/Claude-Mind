"""test_loop_state_save_session_stamp.py — .

The AGENT-WIDE iteration checkpoint is shared by every session of an agent that forked
no working memory, and it carried no session field, so bash-agent-inject.py exported
whichever sibling claimed last as MIND_GOAL_ID into every other session's Bash calls
(the hook's own comment: an exported wrong id is strictly worse than none). `init` now
stamps the WRITING session, from MIND_SID, so the hook can tell its own anchor from a
sibling's.

Four things can silently regress, each pinned below:

  1. init stamps the session from MIND_SID, whichever form built the payload.
  2. An explicit session_id in the payload wins (a caller that knows better).
  3. The stamp is best-effort: no MIND_SID, or one that is not the SCHEMA shape, writes
     an UNSTAMPED anchor and exits 0. Refusing would trade the cheap failure (the hook
     abstains) for the expensive one (no anchor for the rest of the session, the outage
     _warn_checkpoint_missing exists to report).
  4. update keeps the stamp, and the SCHEMA still refuses a malformed explicit one.

The hook side, and the seam that runs this writer into the hook, are in
test_bash_inject_goal_id.py.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

SID = "7739bb1e-ba0e-48e6-811d-765d2a97d3b1"


def _import_module():
    """Hyphenated filename — import through importlib, fresh per test."""
    spec = importlib.util.spec_from_file_location(
        "loop_state_save_stamp", str(CORE_SCRIPTS / "loop-state-save.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wire(tmp_path, monkeypatch):
    """Redirect the checkpoint at a tmpdir so no test touches live session state."""
    module = _import_module()
    cp = tmp_path / "agents" / "alpha" / "session" / "iteration-checkpoint.json"
    cp.parent.mkdir(parents=True)
    monkeypatch.setattr(module, "_checkpoint_path", lambda: cp)
    return module, cp


def _args(**kw):
    base = {"json": None, "goal_id": None, "source": None, "phase": None}
    base.update(kw)
    return argparse.Namespace(**base)


def _anchor(cp: Path) -> dict:
    return json.loads(cp.read_text(encoding="utf-8"))


# --- 1. the writing session is stamped ------------------------------------

def test_init_stamps_the_session_from_ayoai_sid_in_either_form(tmp_path, monkeypatch):
    module, cp = _wire(tmp_path, monkeypatch)
    monkeypatch.setenv("MIND_SID", SID)

    assert module.cmd_init(_args(goal_id="g-115-13550")) == 0
    assert _anchor(cp)["session_id"] == SID

    cp.unlink()
    payload = {"goal_id": "g-115-13550", "aspiration_id": "asp-115", "source": "world",
               "phase": "selected", "selected_at": "2026-11-25T09:00:00"}
    assert module.cmd_init(_args(json=json.dumps(payload))) == 0
    data = _anchor(cp)
    assert data["session_id"] == SID
    assert module._validate_keys(data, "init") == [], (
        "a stamped anchor must pass the validator it will face on update")


# --- 2. an explicit value wins ---------------------------------------------

def test_an_explicit_session_id_is_not_overwritten(tmp_path, monkeypatch):
    module, cp = _wire(tmp_path, monkeypatch)
    monkeypatch.setenv("MIND_SID", SID)
    rc = module.cmd_init(_args(goal_id="g-115-13550",
                               json=json.dumps({"session_id": "sess-other"})))
    assert rc == 0
    assert _anchor(cp)["session_id"] == "sess-other"


# --- 3. the stamp is best-effort: skipped, never refused --------------------

def test_without_ayoai_sid_the_anchor_is_written_unstamped(tmp_path, monkeypatch, capsys):
    module, cp = _wire(tmp_path, monkeypatch)
    monkeypatch.delenv("MIND_SID", raising=False)
    assert module.cmd_init(_args(goal_id="g-115-13550")) == 0
    assert "session_id" not in _anchor(cp)
    assert "REFUSED" not in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["   ", "has space", "a/b", "../x", "x" * 65, "sid;rm"])
def test_a_session_id_that_is_not_the_schema_shape_is_skipped_not_refused(
        tmp_path, monkeypatch, capsys, bad):
    module, cp = _wire(tmp_path, monkeypatch)
    monkeypatch.setenv("MIND_SID", bad)
    assert module.cmd_init(_args(goal_id="g-115-13550")) == 0
    assert cp.exists(), "the anchor must still be written"
    assert "session_id" not in _anchor(cp)
    assert "REFUSED" not in capsys.readouterr().err


# --- 4. update keeps the stamp; the SCHEMA still guards the key -------------

def test_update_keeps_the_stamp(tmp_path, monkeypatch):
    module, cp = _wire(tmp_path, monkeypatch)
    monkeypatch.setenv("MIND_SID", SID)
    assert module.cmd_init(_args(goal_id="g-115-13550")) == 0
    rc = module.cmd_update(argparse.Namespace(set=["phase=executed"], if_goal=None))
    assert rc == 0
    data = _anchor(cp)
    assert data["phase"] == "executed"
    assert data["session_id"] == SID


def test_the_schema_refuses_a_malformed_explicit_session_id(tmp_path, monkeypatch, capsys):
    module, cp = _wire(tmp_path, monkeypatch)
    monkeypatch.setenv("MIND_SID", SID)
    rc = module.cmd_init(_args(goal_id="g-115-13550",
                               json=json.dumps({"session_id": "a b"})))
    assert rc == 1
    assert not cp.exists(), "a refused init writes nothing"
    assert "REFUSED[loop-state-save:init]" in capsys.readouterr().err
