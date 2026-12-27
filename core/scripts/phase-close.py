#!/usr/bin/env python3
"""The end of loop digest Phase 4 and Phase 6 as one call: the checkpoint stamp and
the phase-end diary marker.

    phase-close.sh --phase phase-4-execute|phase-6-spark --goal <id> [--checkpoint execute|spark]
                   [--close-digest]

With --checkpoint it runs `loop-state-save.sh update --set phase_completed=<c>
--set last_updated=<now> --if-goal <id>` (the checkpoint's single writer); it always
runs `execution-diary.sh phase-end <phase> --goal <id>`. Without --checkpoint it
writes the marker alone (Phase 4's infrastructure-failure path, which releases the
goal). The halves run in the order the digest wrote them as two calls: Phase 4 stamps
then marks, Phase 6 marks then stamps, so the spark's timing ends where it did.

EACH HALF RUNS WHATEVER THE OTHER DID, as the two separate calls did: a failed stamp
never skips the marker, and a failed marker never skips the stamp. Both results are
printed, and the exit is 3 when either failed, so neither failure is silent. A writer
that exits 0 without writing (no checkpoint file; a checkpoint anchored to another
goal, g-357-84; a session that does not keep the diary) stays exit 0 here and reads
`not-written`, never `ok`; what it printed to stderr is passed on whole under `notes`.

A --checkpoint that does not match the phase is refused (exit 2): phase_completed
is what the graceful-stop handler resumes from.

--close-digest (phase-4-execute only; exit 2 with phase-6-spark) also runs loop digest
Phase 4.7's loader, `load-iteration-close-digest.sh`, after both halves, and adds
`close_digest`: the path it printed (the digest is not in this session's context),
"" when it exited 0 printing nothing (already in context), or "failed: rc N: <stderr
tail>". A failed loader is never read as "in context", is not an error and never
changes the exit code: the digest's Phase 4.7 then runs the loader by hand.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

STAMP = {"phase-4-execute": "execute", "phase-6-spark": "spark"}


def _run(script: str, *args: str) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=600)


def close(phase: str, goal_id: str, checkpoint: str | None, run=None, now=None) -> dict:
    run = run or _run
    now = now or _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    out: dict = {"phase": phase, "goal_id": goal_id, "checkpoint": "skipped",
                 "marker": None, "errors": [], "notes": []}
    steps = [("marker", "execution-diary.sh", ("phase-end", phase, "--goal", goal_id))]
    if checkpoint:
        steps.insert(0, ("checkpoint", "loop-state-save.sh",
                         ("update", "--set", f"phase_completed={checkpoint}",
                          "--set", f"last_updated={now}", "--if-goal", goal_id)))
    if phase == "phase-6-spark":
        steps.reverse()
    for name, script, args in steps:
        said = ""
        try:
            proc = run(script, *args)
            rc, said = proc.returncode, proc.stdout or ""
            err = (proc.stderr or "").strip()
        except Exception as exc:  # noqa: BLE001 - reported below, never raised
            rc, err = None, f"{type(exc).__name__}: {str(exc)[:300]}"
        # Both writers exit 0 without writing: a missing or other-goal checkpoint
        # ("wrote nothing" on stderr), an observer session (no "ok:" line).
        wrote = "ok:" in said if name == "marker" else "wrote nothing" not in err.lower()
        out[name] = "failed" if rc != 0 else "ok" if wrote else "not-written"
        if rc != 0:
            out["errors"].append(f"{script} rc={rc}: {err[-300:]}")
        elif err:
            out["notes"].append(f"{script}: {err}")
    return out


def close_digest(run=None, notes=None) -> str:
    """Loop digest Phase 4.7's loader: the digest path, "" or "failed: rc N: ..."."""
    try:
        proc = (run or _run)("load-iteration-close-digest.sh")
        rc, said, err = proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:  # noqa: BLE001 - named "failed", never raised
        rc, said, err = None, "", f"{type(exc).__name__}: {str(exc)[:300]}"
    if rc != 0:
        return f"failed: rc {rc}: {err[-300:]}"
    if err and notes is not None:
        notes.append(f"load-iteration-close-digest.sh: {err}")
    return said


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--phase", required=True, choices=sorted(STAMP))
    ap.add_argument("--goal", required=True)
    ap.add_argument("--checkpoint", choices=sorted(set(STAMP.values())))
    ap.add_argument("--close-digest", action="store_true")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if args.checkpoint and args.checkpoint != STAMP[args.phase]:
        print(f"ERROR: --checkpoint {args.checkpoint} does not match --phase {args.phase}"
              f" (expected {STAMP[args.phase]})", file=sys.stderr)
        return 2
    if args.close_digest and args.phase != "phase-4-execute":
        print(f"ERROR: --close-digest is loop digest Phase 4.7's loader; it goes with"
              f" --phase phase-4-execute, not {args.phase}", file=sys.stderr)
        return 2
    res = close(args.phase, args.goal, args.checkpoint)
    if args.close_digest:
        res["close_digest"] = close_digest(notes=res.setdefault("notes", []))
    print(json.dumps(res, indent=2))
    return 3 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
