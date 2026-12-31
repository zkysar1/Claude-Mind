#!/usr/bin/env python3
"""Make /prime Phase 2's eight fixed calls, steps 4.5 to 11, and print each one's result.

/prime Phase 2 had the model make these calls in a fixed order, none taking anything
the model decides. This script makes the same calls, with the same arguments, in the
same order, from the repo root, each with the 120 s the Bash tool gave it:

  4.5   bash core/scripts/commons-primer.sh show
  5.4   the recovery notice: print agents/<agent>/session/recovery-notice, then delete it
  5.45  bash core/scripts/team-state-sync-blockers.sh   (before 5.5: it purges the snapshot 5.5 reads)
  5.5   bash core/scripts/team-state-read.sh --json
  5.55  bash core/scripts/mirror-health.sh               (rc 0, 1 and 2 are all answers)
  5.5a  bash core/scripts/prime-signal-lines.sh
  6     bash core/scripts/prime-board-lines.sh
  11    bash core/scripts/peer-surface.sh

The writes are the steps' own and nothing else: 5.4 deletes the notice it printed,
5.45 purges terminal entries from team-state critical_blockers, and 5.5a and 6 mark
the posts they display read. Each call runs whatever the others did, as the separate
calls did.

Output, one block per step, printed as each step finishes:

  == <step> <name> (rc N) ==             then its stdout, then "-- stderr --" and its
                                         stderr when it wrote any; "(no output)" when
                                         it printed nothing at all
  == <step> <name>: FAILED (<why>) ==    it exited non-zero (5.55: other than 0, 1 or 2)
                                         or timed out; whatever it printed follows
  == <step> <name>: NOT RUN (<why>) ==   it could not start, or the 540 s budget was
                                         spent before it
  == end: <step> <state>, ... ==         last, naming every step: output cut short shows
                                         by its absence

A stream over 8,192 bytes is written whole to
agents/<agent>/temp/scratch/$MIND_SID/prime-<step>.out (or .err), and its block
prints "out_file: <path> (<bytes> B)" (or err_file) in its place: the rule of
completion-report.sh gather, so one large read (team-state) cannot push the other
blocks past the Bash output cap. When no file can be written, the stream is
printed whole with the reason. 5.4 prints "recovery-notice: none" when there is no
file, and "recovery-notice: shown; delete failed (<why>)" when the delete fails; a
notice it cannot read is FAILED and is not deleted.

The skill re-runs a step's own Bash: line only when its block is missing, FAILED or
NOT RUN.

Usage: prime-phase2-reads.py [--selftest]
Exit 0 always: every step is fail-open, and priming never blocks on one.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

STEP_TIMEOUT_S = 120  # each step was its own Bash call, with the tool's 120 s default
BUDGET_S = 540        # no step starts after this, so the whole run fits one 600000 ms Bash call
INLINE_MAX = 8192     # a stream over this many bytes goes to a file

NOTICE = "5.4"
# (step, name, script, args, the exit codes that are answers)
STEPS = (
    ("4.5", "commons-primer", "commons-primer.sh", ("show",), (0,)),
    (NOTICE, "recovery-notice", None, (), (0,)),
    ("5.45", "team-state-sync-blockers", "team-state-sync-blockers.sh", (), (0,)),
    ("5.5", "team-state-read", "team-state-read.sh", ("--json",), (0,)),
    ("5.55", "mirror-health", "mirror-health.sh", (), (0, 1, 2)),
    ("5.5a", "prime-signal-lines", "prime-signal-lines.sh", (), (0,)),
    ("6", "prime-board-lines", "prime-board-lines.sh", (), (0,)),
    ("11", "peer-surface", "peer-surface.sh", (), (0,)),
)


def _text(v) -> str:
    if v is None:
        return ""
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)


def _run(script: str, args: tuple, timeout: int) -> tuple:
    """(rc, stdout, stderr); rc is "timeout" past the timeout. Runs as the skill did:
    bash core/scripts/<script> <args> from the repo root, in its own process group so a
    timeout kills a wrapper's children too, with no stdin. On Windows taskkill /T reaches the children
    Windows still links to bash; a grandchild whose parent already exited can outlive it."""
    from _runtime_bash import bash_cmd
    # _platform.sh exported MSYS_NO_PATHCONV=1 for this script's own start; the
    # skill's calls ran without it.
    env = {k: v for k, v in os.environ.items() if k != "MSYS_NO_PATHCONV"}
    p = subprocess.Popen(bash_cmd(Path("core/scripts") / script, *args), cwd=str(PROJECT_ROOT), env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         encoding="utf-8", errors="replace", start_new_session=True)
    try:
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, err
    except subprocess.TimeoutExpired:
        try:
            if hasattr(os, "killpg"):
                os.killpg(p.pid, signal.SIGKILL)
            else:  # Windows: p.kill() alone would end bash and leave its direct children running
                try:
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
                except (OSError, subprocess.TimeoutExpired):
                    pass  # p.kill() below still ends bash
                p.kill()
            out, err = p.communicate(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            out, err = "", ""
        return "timeout", _text(out), _text(err)


def _agent_dir():
    from _paths import AGENT_DIR
    return AGENT_DIR


def _scratch(agent_dir):
    sid = (os.environ.get("MIND_SID") or "").strip()
    if agent_dir is None:
        raise ValueError("no agent resolved")
    if not sid:
        raise ValueError("no $MIND_SID")
    return Path(agent_dir) / "temp" / "scratch" / sid


def _keep(lines: list, step: str, kind: str, text: str, agent_dir) -> None:
    """One stream whole: inline up to INLINE_MAX bytes, else in the scratch dir."""
    size = len(text.encode("utf-8"))
    if size <= INLINE_MAX:
        lines.extend(text.splitlines())
        return
    label = "out_file" if kind == "out" else "err_file"
    try:
        base = _scratch(agent_dir)
        base.mkdir(parents=True, exist_ok=True)
        path = base / f"prime-{step}.{kind}"
        path.write_text(text, encoding="utf-8")
    except (OSError, ValueError) as e:  # never lose a read: print it whole instead
        lines.append(f"{label}: not written ({str(e)[:160]}); printed whole ({size} B)")
        lines.extend(text.splitlines())
        return
    lines.append(f"{label}: {path} ({size} B)")


def _child(run, step, name, script, args, answers, timeout, agent_dir) -> tuple:
    """(block lines, end-line state) for one call."""
    try:
        rc, out, err = run(script, args, timeout)
    except OSError as e:
        return [f"== {step} {name}: NOT RUN (could not start: {str(e)[:160]}) =="], "NOT RUN"
    out, err = _text(out), _text(err)
    if rc == "timeout":
        head, state = f"== {step} {name}: FAILED (timed out after {timeout} s) ==", "FAILED"
    elif rc not in answers:
        head, state = f"== {step} {name}: FAILED (rc {rc}) ==", "FAILED"
    else:
        head, state = f"== {step} {name} (rc {rc}) ==", ("ok" if rc == 0 else f"rc {rc}")
    lines = [head]
    if not out and not err:
        lines.append("(no output)")
    _keep(lines, step, "out", out, agent_dir)
    if err:
        lines.append("-- stderr --")
        _keep(lines, step, "err", err, agent_dir)
    return lines, state


def _notice(agent_dir, emit) -> str:
    """5.4: `[ -f F ] && cat F && rm -f F || true`. The notice is emitted before the delete,
    and a failed delete is named, never hidden. Returns the end-line state."""
    head = f"== {NOTICE} recovery-notice"
    if agent_dir is None:
        emit(f"{head}: NOT RUN (no agent resolved) ==")
        return "NOT RUN"
    path = Path(agent_dir) / "session" / "recovery-notice"
    if not path.exists():
        emit(f"{head} ==")
        emit("recovery-notice: none")
        return "ok"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        emit(f"{head}: FAILED (could not read {path}: {str(e)[:160]}; not deleted) ==")
        return "FAILED"
    for line in [f"{head} =="] + (text.splitlines() or ["(empty notice)"]):
        emit(line)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        emit(f"recovery-notice: shown; delete failed ({str(e)[:160]})")
    return "ok"


def render(run=None, agent_dir=None, emit=print, clock=time.monotonic, budget=BUDGET_S) -> list:
    """Make the eight calls in order, emit each block as it finishes; returns the end-line states."""
    run = run or _run
    start, states = clock(), []
    for step, name, script, args, answers in STEPS:
        left = budget - (clock() - start)
        if left < 1:
            lines, state = [f"== {step} {name}: NOT RUN (the {budget} s budget was spent before it) =="], "NOT RUN"
        elif script is None:
            try:
                lines, state = [], _notice(agent_dir, emit)
            except Exception as e:  # noqa: BLE001
                lines, state = [f"== {step} {name}: FAILED ({type(e).__name__}: {str(e)[:160]}) =="], "FAILED"
        else:
            try:
                lines, state = _child(run, step, name, script, args, answers,
                                      int(min(STEP_TIMEOUT_S, left)), agent_dir)
            except Exception as e:  # noqa: BLE001  never let one step stop the next
                lines, state = [f"== {step} {name}: FAILED ({type(e).__name__}: {str(e)[:160]}) =="], "FAILED"
        for line in lines:
            emit(line)
        states.append(f"{step} {state}")
    emit("== end: " + ", ".join(states) + " ==")
    return states


def _selftest() -> int:
    calls, out = [], []

    def run(script, args, timeout):
        calls.append(script)
        if script == "mirror-health.sh":
            return 1, "mirror-health: WEDGED\n", ""
        if script == "prime-board-lines.sh":
            return "timeout", "", ""
        if script == "team-state-read.sh":
            return 0, "x" * (INLINE_MAX + 1), ""
        return 0, f"{script} ok\n", ""

    with tempfile.TemporaryDirectory() as d:
        agent = Path(d) / "agent"
        (agent / "session").mkdir(parents=True)
        (agent / "session" / "recovery-notice").write_text("runner died\n", encoding="utf-8")
        old = os.environ.get("MIND_SID")
        os.environ["MIND_SID"] = "selftest"
        try:
            states = render(run, agent, out.append)
        finally:
            if old is None:
                os.environ.pop("MIND_SID", None)
            else:
                os.environ["MIND_SID"] = old
        assert calls == [s[2] for s in STEPS if s[2]], calls
        assert "runner died" in out and not (agent / "session" / "recovery-notice").exists(), out
        assert "== 5.55 mirror-health (rc 1) ==" in out, out
        assert "== 6 prime-board-lines: FAILED (timed out after 120 s) ==" in out, out
        spilled = agent / "temp" / "scratch" / "selftest" / "prime-5.5.out"
        assert spilled.stat().st_size == INLINE_MAX + 1, out
        assert states[-1] == "11 ok" and out[-1].startswith("== end: 4.5 ok, 5.4 ok,"), out
    print("prime-phase2-reads selftest: ok")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--selftest", action="store_true", help="run against faked children, temp files only")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    try:
        agent_dir = _agent_dir()
    except Exception:  # noqa: BLE001  5.4 and the spill files say so; the calls still run
        agent_dir = None
    render(agent_dir=agent_dir, emit=lambda line: print(line, flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
