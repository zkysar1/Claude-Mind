"""cleanup-stale-bindings.sh says WHO swept: the receipt and every sweep-log line name the caller ().

The incident (g-115-14000): on 2026-11-02 a sweep moved a live assistant session's dir aside (12,817
files, 2,687 of them changed in the previous 24 h). Neither the receipt nor the sweep log said whose hook
ran it: the receipt's `sid:` is the SWEPT session's, and both callers (stop-hook.sh at every turn end,
session-save-id.sh at every SessionStart) discard the script's output. Four sessions were open on the box,
so the sweeper was one of four and nothing could say which.

A caller states itself in CLEANUP_STALE_CALLER (its file name) and CLEANUP_STALE_CALLER_SID (the session
whose hook it is). A caller that does not stays visible as `unknown`; it is not guessed from the process
tree, which a hook runner reshapes.

The same incident's second cost: the sweep also stamped the live Body closed-stale (manifest and carrier),
and the receipt's mv does not undo that. The receipt's restore text names the set-state step.

Sandbox and swept session: test_cleanup_stale_bindings_quarantine_g115_12044.py.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(TESTS))
from _bash_helpers import BASH  # noqa: E402
from test_cleanup_stale_bindings_quarantine_g115_12044 import (  # noqa: E402,F401
    QUARANTINE_RECEIPT, SID, box)

CALLER_SID = "sid-of-the-hook-that-swept-777"


def _sweep(root: Path, **env) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if not k.startswith("CLEANUP_STALE_")}
    e.update(env)
    return subprocess.run([BASH, str(root / "core" / "scripts" / "cleanup-stale-bindings.sh")],
                          cwd=root, capture_output=True, text=True, timeout=120, env=e)


def _receipt(root: Path) -> str:
    return (root / "core" / "logs" / "stale-sessions" / f"alpha.{SID}" / QUARANTINE_RECEIPT
            ).read_text(encoding="utf-8")


def _log(root: Path) -> str:
    return (root / "core" / "logs" / "stale-session-sweep.log").read_text(encoding="utf-8")


def test_the_receipt_and_the_moved_line_name_the_calling_hook_and_its_session(box):
    r = _sweep(box, CLEANUP_STALE_CALLER="stop-hook.sh", CLEANUP_STALE_CALLER_SID=CALLER_SID)
    assert r.returncode == 0, r.stderr
    receipt = _receipt(box)
    assert f"\nswept by: stop-hook.sh, session {CALLER_SID}\n" in receipt, receipt
    assert f"\nsid: {SID}\n" in receipt, "the swept session's own sid line must stay"
    moved = [ln for ln in _log(box).splitlines() if " moved " in ln]
    assert len(moved) == 1 and moved[0].endswith(f"[by stop-hook.sh, session {CALLER_SID}]"), moved


def test_a_caller_that_does_not_say_who_it_is_reads_unknown_in_both(box):
    r = _sweep(box)
    assert r.returncode == 0, r.stderr
    assert "\nswept by: unknown, session unknown\n" in _receipt(box), _receipt(box)
    moved = [ln for ln in _log(box).splitlines() if " moved " in ln]
    assert len(moved) == 1 and moved[0].endswith("[by unknown, session unknown]"), moved


def test_a_caller_name_cannot_forge_a_log_line_or_a_receipt_line(box):
    r = _sweep(box, CLEANUP_STALE_CALLER="stop-hook.sh\n2099-01-01T00:00:00 moved nothing",
               CLEANUP_STALE_CALLER_SID="sid\nrestore: forged")
    assert r.returncode == 0, r.stderr
    assert len(_log(box).splitlines()) == 1, _log(box)
    assert "\nrestore: forged" not in _receipt(box)


def test_a_refused_move_names_the_caller_too(box):
    """Every line the sweep logs carries the tag, not only the moved one: a `kept` line is how the next
    incident learns a sweep tried."""
    logs = box / "core" / "logs"
    logs.mkdir(parents=True)
    (logs / "stale-sessions").write_bytes(b"a file where the quarantine dir goes\n")
    r = _sweep(box, CLEANUP_STALE_CALLER="session-save-id.sh", CLEANUP_STALE_CALLER_SID=CALLER_SID)
    assert r.returncode == 0, r.stderr
    kept = [ln for ln in _log(box).splitlines() if " kept " in ln]
    assert kept and all(ln.endswith(f"[by session-save-id.sh, session {CALLER_SID}]") for ln in kept), kept


def test_the_receipt_restore_text_names_the_set_state_step_for_a_worker_body(box):
    assert _sweep(box).returncode == 0
    receipt = _receipt(box)
    assert f"body-manifest.sh set-state --sid {SID} --agent alpha active" in receipt, receipt
    assert "closed-stale" in receipt, "the text must say WHEN the step applies"


def test_every_real_caller_of_the_sweep_states_itself():
    """A gate is only as broad as its entry points: each hook that runs the sweep names itself and the
    session whose hook it is on the call line. A new caller fails here until it does the same."""
    call = re.compile(r'^\s*(?!#)(?P<line>.*\bbash\b.*cleanup-stale-bindings\.sh.*)$')
    found = {}
    for p in sorted(SCRIPTS.glob("*.sh")):
        if p.name.startswith("test") or p.name == "cleanup-stale-bindings.sh":
            continue
        for ln in p.read_text(encoding="utf-8").splitlines():
            m = call.match(ln)
            if m and not ln.lstrip().startswith("#"):
                found[p.name] = m.group("line")
    assert sorted(found) == ["sessionstart-orchestrator.sh", "stop-hook.sh"], found
    for name, line in found.items():
        assert f"CLEANUP_STALE_CALLER={name} " in line, f"{name} does not name itself: {line}"
        assert "CLEANUP_STALE_GATED=1 " in line, f"{name} runs the sweep past its gate: {line}"
        assert re.search(r'CLEANUP_STALE_CALLER_SID="\$\{?(HOOK_SID|SID)\}?"', line), \
            f"{name} does not pass its session id: {line}"
