"""cleanup-stale-bindings.sh never sweeps the session whose hook called it ().

The incident (g-378-19258): an assistant session resumed after more than 24 hours idle. Its SessionStart hook
ran the sweep, and the sweep read the session's own dir as dead: no file in it had changed for 24 hours, no
running-session-id named it, and an assistant session writes no runner heartbeat (the script's
OBSERVER-MODE NOTE). It moved its own dir aside, binding included. Every later turn end then found no
binding, nothing was published, and the checkout fell hundreds of commits behind. The receipt copy is
deleted after seven days.

A hook runs inside a live session, so the session named in CLEANUP_STALE_CALLER_SID is alive whatever its
files say. Both loops skip it: the sessions/<SID>/ dir and the legacy .active-agent-<SID> file. A caller
that names no session skips nothing, as g-115-14000 left it: it reads `unknown` and is not guessed.

Every "left in place" assertion has a control in the same run: another idle session of the same agent is
still swept, so none can pass on a fixture that sweeps nothing.

Sandbox and swept session: test_cleanup_stale_bindings_quarantine_g115_12044.py.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
from _bash_helpers import BASH  # noqa: E402
from test_cleanup_stale_bindings_quarantine_g115_12044 import (  # noqa: E402,F401
    QUARANTINE_RECEIPT, SID, _age, _files, box)

OTHER_SID = "sid-idle-assistant-002"


def _sweep(root: Path, **env) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if not k.startswith("CLEANUP_STALE_")}
    e.update(env)
    return subprocess.run([BASH, str(root / "core" / "scripts" / "cleanup-stale-bindings.sh")],
                          cwd=root, capture_output=True, text=True, timeout=120, env=e)


def _idle_session(root: Path, sid: str) -> Path:
    """Another idle assistant session of the same agent, in the state the box fixture leaves SID in."""
    sd = root / "agents" / "alpha" / "sessions" / sid
    (sd / "scratch").mkdir(parents=True)
    (sd / "binding.yaml").write_text("agent: alpha\nmode: assistant\n", encoding="utf-8")
    (sd / "scratch" / "note.txt").write_bytes(b"idle\n")
    for p in sd.rglob("*"):
        if p.is_file():
            _age(p, 3)
    return sd


def _quarantined(root: Path, sid: str) -> Path:
    return root / "core" / "logs" / "stale-sessions" / f"alpha.{sid}"


def test_the_calling_sessions_own_idle_dir_is_never_moved_and_another_idle_dir_still_is(box):
    caller = box / "agents" / "alpha" / "sessions" / SID
    other = _idle_session(box, OTHER_SID)
    before = _files(caller)

    r = _sweep(box, CLEANUP_STALE_CALLER="sessionstart-orchestrator.sh", CLEANUP_STALE_CALLER_SID=SID)

    assert r.returncode == 0, r.stderr
    assert _files(caller) == before, "the calling session's dir was touched"
    assert not (caller / QUARANTINE_RECEIPT).exists(), "a receipt was written into the calling session's dir"
    assert not _quarantined(box, SID).exists(), "the calling session was moved aside"
    assert not other.exists() and _quarantined(box, OTHER_SID).is_dir(), \
        "the control dir was not swept: this fixture can no longer sweep an idle session"
    log = (box / "core" / "logs" / "stale-session-sweep.log").read_text(encoding="utf-8")
    moved = [ln for ln in log.splitlines() if " moved " in ln]
    assert len(moved) == 1 and f"alpha.{OTHER_SID}" in moved[0], log
    assert f"alpha.{SID}" not in log, "the sweep log names the calling session as swept"


def test_the_same_dir_is_moved_when_another_session_is_the_caller(box):
    r = _sweep(box, CLEANUP_STALE_CALLER="stop-hook.sh", CLEANUP_STALE_CALLER_SID=OTHER_SID)

    assert r.returncode == 0, r.stderr
    assert not (box / "agents" / "alpha" / "sessions" / SID).exists()
    assert _quarantined(box, SID).is_dir(), "an idle session that is not the caller must still be moved aside"


@pytest.mark.parametrize("content", ["alpha\n", ""], ids=["named-agent", "empty-file"])
def test_the_calling_sessions_legacy_binding_file_is_kept_and_another_is_deleted(box, content):
    """The empty file takes the loop's other delete branch, which no signal guards, so it is measured too."""
    kept, gone = (box / f".active-agent-{s}" for s in (SID, OTHER_SID))
    for f in (kept, gone):
        f.write_text(content, encoding="utf-8")
        _age(f, 3)

    r = _sweep(box, CLEANUP_STALE_CALLER="sessionstart-orchestrator.sh", CLEANUP_STALE_CALLER_SID=SID)

    assert r.returncode == 0, r.stderr
    assert kept.read_text(encoding="utf-8") == content, "the calling session's legacy binding file was deleted"
    assert not gone.exists(), "the control file was not swept: this fixture can no longer delete a legacy binding"


@pytest.mark.parametrize("env", [
    {"CLEANUP_STALE_CALLER": "stop-hook.sh"},
    {"CLEANUP_STALE_CALLER": "stop-hook.sh", "CLEANUP_STALE_CALLER_SID": ""},
], ids=["variable-unset", "variable-empty"])
def test_a_caller_that_names_no_session_skips_nothing(box, env):
    """An empty session id is what a hook passes when its payload carried none. A dir named like the
    placeholder is no exception: `unknown` is the absence of a name, not a session."""
    placeholder = _idle_session(box, "unknown")
    sd = box / "agents" / "alpha" / "sessions" / SID
    legacy = box / f".active-agent-{SID}"
    legacy.write_text("alpha\n", encoding="utf-8")
    _age(legacy, 3)

    r = _sweep(box, **env)

    assert r.returncode == 0, r.stderr
    assert not sd.exists() and _quarantined(box, SID).is_dir()
    assert not placeholder.exists() and _quarantined(box, "unknown").is_dir()
    assert not legacy.exists()
