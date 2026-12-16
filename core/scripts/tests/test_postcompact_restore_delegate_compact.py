"""A delegated (subagent) compaction must not receive the worker-loop ACTION ().

What it pins. A subagent that compacts under the parent's session id gets the
SessionStart(compact) chain, and until this fix postcompact-restore printed the
worker Body banner -- "ACTION: continue the worker loop ... Skill(worker-loop)"
-- into its context. Measured recurrences (the goal record): 2026-11-03 a
read-only review subagent, 2026-11-09 a loop-reducer fork (reducer banner
variant), 2026-11-14 the same fork with shared-store writes, 2026-11-26/27
x3, 2026-11-28 a grooming kit 4-of-4 delegates, 2026-12-08 two review
subagents of one Body, 2026-12-09, 2026-12-11 (an executor-role subagent, so
not read-only-only). Every one only stayed benign because the brief overrode
the hook -- and the 2026-11-28 report says the banner outranked the brief once.

The discriminator (outcome 1 of the goal, measured): the stdin payload's
session_id CANNOT tell a delegate from the Body -- 2026-11-14 measured that a
delegate's compaction runs the whole chain under the PARENT's session id. The
field that can is transcript_path: the delegate's own transcript is marked
(isSidechain: true on its entries, the shape landing-decompose.py already skips
over in a parent transcript, and the 2026-12-08 sighting read it on the
SessionStart:compact attachment inside a reviewer subagent's transcript). The
fix transports transcript_path from the hook payload (MIND_TRANSCRIPT_PATH)
and suppresses the loop banners when the transcript's TAIL proves the
compaction is a delegate's: last parseable entry marked isSidechain, or
carrying a sessionId that is not this session's (a delegate's entries carry
the delegate's own id while the payload carries the parent's).

Fail-open on every axis: no transcript_path, no readable file, no parseable
entry -> the banner prints exactly as before. The Body's own compaction --
whose transcript tail is its own, unmarked entries under its own sessionId --
keeps the worker ACTION, pinned here as the positive control, including the
hard case of a parent transcript that HOLDS sidechain entries mid-file (the
"any isSidechain entry" rule that rule would be, misfires on it).

Production shape (guard-920), same as test_postcompact_restore_worker_banner:
the REAL hook and the REAL restore script run, copied into a tmp PROJECT_ROOT,
invoked with a JSON payload on stdin and no MIND_* env.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _paths  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

from test_postcompact_restore_worker_banner import (  # noqa: E402
    repo, _worker, _session_dir, AGENT, BODY_SID, GOAL)

# Same resolver the sibling tests invoke.
pytestmark = pytest.mark.skipif(
    not shutil.which(BASH), reason="needs a resolvable bash (checked via _bash_helpers.BASH)")

DELEGATE_SID = "sid-delegate-9999"


def _transcript(root: Path, name: str, entries) -> Path:
    """A transcript fixture: one JSON object per line, as the harness writes them."""
    path = root / "transcripts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for e in entries:
            fh.write(json.dumps(e) + "\n")
    return path


def _entry(sid: str, *, sidechain=None, **extra):
    e = {"type": "assistant", "sessionId": sid, "timestamp": "2026-12-13T05:00:00Z"}
    if sidechain is not None:
        e["isSidechain"] = sidechain
    e.update(extra)
    return e


def _run_payload(root: Path, payload) -> subprocess.CompletedProcess:
    """The hook as the harness invokes it: JSON on stdin, no MIND_* env."""
    env = {k: v for k, v in __import__("os").environ.items()
           if not k.startswith("MIND_") and k != "ZAKCODE_SESSION"}
    return subprocess.run(
        [BASH, (root / "core" / "scripts" / "postcompact-restore.sh").as_posix()],
        input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=60)


def _payload(sid: str, transcript_path=None):
    p = {"session_id": sid, "source": "compact"}
    if transcript_path is not None:
        p["transcript_path"] = transcript_path
    return p


def _delegate_tail(root: Path) -> Path:
    """The measured delegate shape: the delegate's own transcript, its entries
    marked isSidechain, the payload carrying the PARENT's session id."""
    return _transcript(root, "delegate.jsonl", [
        _entry(DELEGATE_SID, sidechain=True),
        _entry(DELEGATE_SID, sidechain=True),
    ])


def test_a_delegate_compaction_gets_no_worker_action(repo):
    """The fix's core: a transcript whose tail is sidechain-marked is a
    delegate's, so the worker ACTION must not be printed into it. The banner
    names Skill(worker-loop) only inside a prohibition -- the check is the
    affirmative directive, not the substring."""
    _worker(repo)
    tp = _delegate_tail(repo)
    r = _run_payload(repo, _payload(BODY_SID, tp.as_posix()))
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "ACTION: continue the worker loop" not in out, out
    assert "load them with Skill(worker-loop)" not in out, out
    assert "DELEGATED" in out, "the delegate gets a read-only variant, not silence: " + out


def test_a_delegate_transcript_is_caught_by_session_id_alone(repo):
    """Second arm: a delegate's transcript entries carry the DELEGATE's own
    sessionId while the payload carries the parent's (measured 2026-11-14), so
    a tail entry whose sessionId is not this session's is a delegate even with
    no isSidechain marker on it."""
    _worker(repo)
    tp = _transcript(repo, "delegate-nomarker.jsonl", [
        _entry(DELEGATE_SID),
        _entry(DELEGATE_SID),
    ])
    r = _run_payload(repo, _payload(BODY_SID, tp.as_posix()))
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "ACTION: continue the worker loop" not in out, out
    assert "load them with Skill(worker-loop)" not in out, out
    assert "DELEGATED" in out, out


def test_the_bodys_own_compaction_keeps_the_worker_action(repo):
    """Positive control: the Body's own transcript tail is its own unmarked
    entries under its own sessionId, so the worker ACTION prints as before."""
    _worker(repo)
    tp = _transcript(repo, "body.jsonl", [
        _entry(BODY_SID),
        _entry(BODY_SID),
    ])
    r = _run_payload(repo, _payload(BODY_SID, tp.as_posix()))
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "ACTION: continue the worker loop" in out, out
    assert "delegated" not in out, out


def test_a_parent_transcript_with_sidechain_entries_keeps_the_worker_action(repo):
    """The trap the tail rule exists for: a parent transcript HOLDS sidechain
    entries from Task children (landing-decompose.py skips exactly those), so
    'any isSidechain entry in the file' would misfire the Body. The tail is the
    Body's own last entry, unmarked, so the ACTION stays."""
    _worker(repo)
    tp = _transcript(repo, "parent-with-children.jsonl", [
        _entry(BODY_SID),
        _entry(DELEGATE_SID, sidechain=True),
        _entry(DELEGATE_SID, sidechain=True),
        _entry(BODY_SID),
    ])
    r = _run_payload(repo, _payload(BODY_SID, tp.as_posix()))
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "ACTION: continue the worker loop" in out, out
    assert "delegated" not in out, out


def test_no_transcript_path_keeps_todays_banner(repo):
    """Fail-open: the payload field is not guaranteed (the 2026-11-14 datum
    lists transcript_path among the still-UNREAD fields). Absent, the restore
    behaves exactly as it did before the fix -- including for a delegate, which
    is the recorded limitation of this fix, not a regression."""
    _worker(repo)
    r = _run_payload(repo, _payload(BODY_SID))
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert "ACTION: continue the worker loop" in r.stdout, r.stdout


def test_an_unreadable_transcript_path_keeps_todays_banner(repo):
    """Fail-open on a dangling path: the old behaviour, never a crash."""
    _worker(repo)
    r = _run_payload(repo, _payload(BODY_SID, (repo / "no-such.jsonl").as_posix()))
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert "ACTION: continue the worker loop" in r.stdout, r.stdout


def test_an_empty_transcript_keeps_todays_banner(repo):
    """Fail-open on no evidence: a transcript with no parseable entry proves
    nothing either way, so the banner prints."""
    _worker(repo)
    tp = _transcript(repo, "empty.jsonl", [])
    r = _run_payload(repo, _payload(BODY_SID, tp.as_posix()))
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert "ACTION: continue the worker loop" in r.stdout, r.stdout


def test_a_delegate_compaction_of_the_runner_session_also_gets_no_loop_banner(repo):
    """The reducer branch has the same blind spot (goal record datum
    2026-11-09: the fork got MANDATORY FIRST CALL + the parent's goal anchor),
    and the 2026-11-28 datum widens the scope beyond _worker_banner. Same
    fixture as the sibling suite's runner case: no forked WM, so the runner
    branch runs -- the delegate must still get the read-only variant, never
    the deadman re-arm or the loop re-entry."""
    from test_postcompact_restore_worker_banner import _bind, RUNNER_SID
    agent_dir = repo / _paths.AGENTS_PARENT_DIR / AGENT
    (agent_dir / "session" / "running-session-id").write_text(RUNNER_SID + "\n", encoding="utf-8")
    (agent_dir / "session" / "compact-checkpoint.yaml").write_text(
        "session_id: %s\nactive_context: {}\n" % RUNNER_SID, encoding="utf-8")
    _bind(repo, RUNNER_SID)
    tp = _delegate_tail(repo)
    r = _run_payload(repo, _payload(RUNNER_SID, tp.as_posix()))
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "MANDATORY FIRST CALL" not in out, out
    assert "Re-enter /aspirations loop" not in out, out
    assert "DELEGATED" in out, out


def test_the_reducers_own_compaction_keeps_its_banner(repo):
    """Positive control for the test above, same fixture without a delegate
    transcript: the runner's compaction still gets the full banner."""
    from test_postcompact_restore_worker_banner import _bind, RUNNER_SID
    agent_dir = repo / _paths.AGENTS_PARENT_DIR / AGENT
    (agent_dir / "session" / "running-session-id").write_text(RUNNER_SID + "\n", encoding="utf-8")
    (agent_dir / "session" / "compact-checkpoint.yaml").write_text(
        "session_id: %s\nactive_context: {}\n" % RUNNER_SID, encoding="utf-8")
    _bind(repo, RUNNER_SID)
    tp = _transcript(repo, "runner-body.jsonl", [_entry(RUNNER_SID), _entry(RUNNER_SID)])
    r = _run_payload(repo, _payload(RUNNER_SID, tp.as_posix()))
    assert r.returncode == 0, (r.returncode, r.stderr)
    out = r.stdout
    assert "MANDATORY FIRST CALL" in out, out
    assert "delegated" not in out, out