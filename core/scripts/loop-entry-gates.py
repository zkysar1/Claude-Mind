#!/usr/bin/env python3
"""The orchestrator's four loop-entry gates (aspirations SKILL Phases -1.5 to -1.35), in order.

Every iteration re-enters through these, and each exits early on its own answer:

  -1.5   session-state-get.sh. Not RUNNING (recovery fired while the session was paused,
         /stop completed, or an observer reached the loop body) → not_running, exit 10,
         with the abort line and the recovery-notice text when that file exists.
  -1.45  runner-identity-check.sh. rc 1 only on a definite mismatch (both SIDs known and
         different, or a duplicate live instance): this session is not the runner →
         not_runner, exit 11; its stderr diagnostic is passed through. Any ambiguity
         continues (fail-open). The loop re-enters here every iteration, so no other
         per-session runner check is needed mid-loop.
  -1.4   session-signal-exists.sh stop-requested. Set (only /stop sets it, and it writes
         stop-target-mode first) → graceful_stop, exit 12. Never a budget or context
         trigger: the loop never self-stops (core/config/stop-skip-conditions.md).
  -1.35  interrupt-task.sh check. A user directive pinned (rc 0) → pinned, exit 13, with
         the pin text it printed. Placed after -1.4 so a real /stop still wins; rc 1
         fails open (g-306-386).

None of these writes a session signal (runner-identity-check keeps only its own
attribution stamp), so the verdict still comes back before Phase -0.5 writes
loop-active and the heartbeat: batching the state read with those writes is the
`heartbeat_without_running` desync (2026-05-13). Run this call alone.

--wm: on a `continue` verdict, also run the read-only
wm-entry-check.sh (Phase -1's working-memory test) and add its object as "wm".
It runs after the four gates, so the verdict and the exit code never depend on
it. Its own timeout is WM_TIMEOUT (30 s), not the gates' 120 s: Phase -1 keeps
the plain wm-entry-check.sh call as the fallback, so a slow read costs one
extra call rather than holding the loop's first call up to 120 s more; 30 s
still covers a daemon autospawn (5 s) plus a slow read. A run that fails,
times out, or prints no object with needs_init gives "wm": {"error": ...} with
NO needs_init key, and the line "wm-entry: not read (<why>)". The check's own
failed read (needs_init false plus its error) passes through whole, as today.

--conventions: on a `continue` verdict, also do the orchestrator's Step 0 check
(load-conventions.sh with the `conventions:` names of aspirations/SKILL.md) in
process, through context_reads.run_check with peek=True, so it writes nothing:
plain `check` deletes an agent-wide tracker that names another session, and this
leaves that to the next Read's record. It prints, before the verdict line,
"conventions: Read <path>" per path not in context, or "conventions: all in
context", or "conventions: not checked (<why>)" when the front matter lists no
names or the check raised; then Step 0 runs load-conventions.sh by hand. It
never changes the verdict or the exit code.

Rationale for each gate: core/config/rationale/aspirations-orchestrator-phase-notes.md
(§ Phase -1.5, -1.45, -1.4) and core/config/rationale/directive-hold-pin.md.

Prints any diagnostic text, then one JSON verdict line. Exit 0 continue, 10
not_running, 11 not_runner, 12 graceful_stop, 13 pinned; 2 on any argument but
--wm and --conventions (each at most once, in either order).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

CODES = {"continue": 0, "not_running": 10, "not_runner": 11, "graceful_stop": 12, "pinned": 13}
WM_TIMEOUT = 30  # seconds for the --wm read (docstring)
SKILL_MD = SCRIPT_DIR.parents[1] / ".claude" / "skills" / "aspirations" / "SKILL.md"
FLAGS = ("--wm", "--conventions")


def _run(script: str, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout)


def _wm(run) -> tuple[dict, str | None]:
    """(wm-entry-check's object, None) or ({"error": why}, why): never a needs_init it did not print."""
    try:
        p = run("wm-entry-check.sh", timeout=WM_TIMEOUT)
    except subprocess.TimeoutExpired:
        why = f"timed out after {WM_TIMEOUT}s"
    except Exception as exc:  # noqa: BLE001 - the verdict never depends on this read
        why = f"could not run: {str(exc)[:120]}"
    else:
        try:
            obj = json.loads(p.stdout or "")
        except ValueError:
            obj = None
        if p.returncode != 0:
            why = f"exited {p.returncode}"
        elif not isinstance(obj, dict) or not isinstance(obj.get("needs_init"), bool):
            why = f"no object with needs_init in its output ({len(p.stdout or '')} bytes)"
        else:
            return obj, None
    return {"error": why}, why


def conventions_lines(skill_md=None, scope=None, session_id=None) -> list[str]:
    """Step 0's convention check, read-only: "Read <path>" lines, "all in context" or "not checked"."""
    try:
        from _skill_md import parse_front_matter
        names = parse_front_matter(skill_md or SKILL_MD).get("conventions")
        if not (isinstance(names, list) and names and all(isinstance(n, str) and n for n in names)):
            return ["conventions: not checked (no conventions: in front matter)"]
        import context_reads as engine
        if scope is None:
            from _paths import PROJECT_ROOT, WORLD_DIR, AGENT_DIR, AGENT_NAME
            scope = engine.Scope(project_root=PROJECT_ROOT, world_dir=WORLD_DIR,
                                 agent_dir=AGENT_DIR, agent_name=AGENT_NAME)
        rc, out, err = engine.run_check(scope, names, session_id=session_id, peek=True)
    except Exception as exc:  # noqa: BLE001 - Step 0 falls back to load-conventions.sh
        return [f"conventions: not checked ({type(exc).__name__}: {str(exc)[:120]})"]
    if rc != 0:
        return [f"conventions: not checked (rc {rc}: {(err or '').strip()[-200:]})"]
    paths = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
    return [f"conventions: Read {p}" for p in paths] or ["conventions: all in context"]


def _notice(agent_dir) -> str | None:
    try:
        text = (Path(agent_dir) / "session" / "recovery-notice").read_text(
            encoding="utf-8", errors="replace").strip()
    except (OSError, TypeError):
        return None
    return text[:1000] or None


def gates(run=None, agent_dir=None, wm=False) -> tuple[dict, list[str]]:
    """(verdict record, text lines to print before it)."""
    run = run or _run
    say: list[str] = []
    try:
        state = run("session-state-get.sh").stdout.strip()
    except Exception as exc:  # noqa: BLE001 - an unread state is not RUNNING
        state = f"unreadable ({str(exc)[:120]})"
    if state != "RUNNING":
        rec = {"verdict": "not_running", "state": state}
        notice = _notice(agent_dir)
        if notice:
            rec["recovery_notice"] = notice
        say.append(f"Loop will NOT start — agent-state={state}. Auto-recovery likely fired "
                   "while session was paused." + (f" Recovery notice: {notice}" if notice else "")
                   + " Run /start <agent-name> --mode autonomous from a fresh terminal to resume.")
        return rec, say
    try:
        rid = run("runner-identity-check.sh")
        rid_rc, rid_err = rid.returncode, (rid.stderr or "").strip()
    except Exception as exc:  # noqa: BLE001 - the gate fails open
        rid_rc, rid_err = 0, f"runner-identity-check could not run: {str(exc)[:120]}"
    if rid_rc == 1:
        if rid_err:
            say.append(rid_err)
        return {"verdict": "not_runner", "state": state}, say
    try:
        stop = run("session-signal-exists.sh", "stop-requested").returncode == 0
    except Exception:  # noqa: BLE001 - an unread signal is not a stop; -1.4 re-runs next turn
        stop = False
    if stop:
        return {"verdict": "graceful_stop", "state": state}, say
    try:
        pin = run("interrupt-task.sh", "check")
        pinned, pin_text = pin.returncode == 0, (pin.stdout or "").strip()
    except Exception:  # noqa: BLE001 - fail-open by contract
        pinned, pin_text = False, ""
    if pinned:
        if pin_text:
            say.append(pin_text)
        return {"verdict": "pinned", "state": state}, say
    rec = {"verdict": "continue", "state": state}
    if rid_err and rid_rc == 0:
        rec["runner_note"] = rid_err[:300]
    if wm:
        rec["wm"], why = _wm(run)
        if why:
            say.append(f"wm-entry: not read ({why})")
    return rec, say


def main(argv=None) -> int:
    argv = list(argv or [])
    if any(a not in FLAGS for a in argv) or len(set(argv)) != len(argv):
        print("loop-entry-gates: takes no arguments but --wm and --conventions", file=sys.stderr)
        return 2
    from _paths import AGENT_DIR
    rec, say = gates(agent_dir=AGENT_DIR, wm="--wm" in argv)
    if "--conventions" in argv and rec["verdict"] == "continue":
        say = say + conventions_lines(session_id=os.environ.get("MIND_SID") or None)
    for line in say:
        print(line)
    print(json.dumps(rec))
    return CODES[rec["verdict"]]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
