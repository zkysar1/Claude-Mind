#!/usr/bin/env python3
"""precheck-residue-battery — one call for the precheck skill's fixed probe lanes.

WHY THIS EXISTS. The tier-table lanes run inside `iteration-open.sh --apply`;
what is left for the aspirations-precheck skill (its "residue", named in
iteration-open.py) still had the model make seven or eight Bash calls in a fixed
order, each followed by prose saying which printed lines to surface. The calls
are fixed and each is one line, so a script runs them and the model keeps only
the reading. Two blocks keep today's order around the phases in between:

    --block early   at Phase 0-pre.0, the five lanes 0-pre.0 .. 0-pre.0c.5
    --block late    at Phase 0.5.0-pre2, the self-drift and signal-refresh lanes

COMPOSE, NEVER RE-IMPLEMENT. Every lane is the script its phase already called,
with the same arguments, run unchanged. This file decides nothing about what a
lane's output means; it passes each lane's stdout (and stderr, except where the
phase discarded it) through as it was, then adds one status line:

    [residue] <lane> (phase <id>): ok | surfaced (N lines) | failed (<why>)

`ok` = exit 0 and nothing on stdout. `surfaced` = exit 0 with stdout: the lane's
own lines above it are what to read (the belief lane always prints a summary
line, "clean" when nothing contradicts, so it reads `surfaced` every time).
`failed` = a non-zero exit (rc N, and which command for a pipeline), a timeout or
a spawn error. A lane's failure never stops the next one: each runs in its own
subprocess with its own cap, and the battery exits 0 whatever they do, as every
phase it replaces was fail-open.

THE SIGNAL-REFRESH LANE has no script of its own: its phase ran
`load-conventions.sh signal-refresh` (paths of convention files not yet in
context) and a file-existence test. The lane runs the first unchanged and does
the second in-process, printing a `▸` line when the world convention exists,
because following its Steps is the model's work.

Usage: bash core/scripts/precheck-residue-battery.sh --block early|late
       bash core/scripts/precheck-residue-battery.sh --selftest
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

# Every lane is a few daemon reads or git calls; the one inner bound
# (self-drift-gate's 15 s subprocess) sits well under this (guard-918). The cap is
# per command, and the early block has 7: 7 x 80 s stays inside one 600 s call.
LANE_TIMEOUT_S = 80

# One entry per lane, in phase order. `cmds` is a pipeline: each command's stdout
# is the next one's stdin, as the phase's own `a | b` line did. `stderr` False
# keeps the phase's `2>/dev/null`.
BLOCKS = {
    "early": (
        {"lane": "partner", "phase": "0-pre.0",
         "cmds": (("team-state-read.sh", "--json"), ("partner-snapshot.sh",))},
        {"lane": "belief", "phase": "0-pre.0a",
         "cmds": (("belief-contradiction-check.sh",),)},
        {"lane": "boredom", "phase": "0-pre.0b",
         "cmds": (("wm-read.sh", "loop_state", "--json"), ("boredom-surface.sh",))},
        {"lane": "stash", "phase": "0-pre.0c",
         "cmds": (("stash-carryover-probe.sh",),)},
        {"lane": "branch-stall", "phase": "0-pre.0c.5",
         "cmds": (("branch-stall-probe.sh",),)},
    ),
    "late": (
        {"lane": "self-drift", "phase": "0.5.0-pre2",
         "cmds": (("self-drift-gate.sh",),), "stderr": False},
        {"lane": "signal-refresh", "phase": "0.5.0-pre",
         "cmds": (("load-conventions.sh", "signal-refresh"),),
         "convention": "signal-refresh.md"},
    ),
}


def _run_bash(argv, timeout, stdin_text=None):
    """Run one core/scripts .sh wrapper. Return (rc, stdout, stderr, err).

    err is set only when the command could not be run to an exit (timeout or
    spawn failure); rc is then None.
    """
    from _runtime_bash import bash_cmd  # guard-580 + guard-581

    try:
        r = subprocess.run(
            bash_cmd(SCRIPT_DIR / argv[0], *argv[1:]), cwd=str(PROJECT_ROOT),
            input=stdin_text if stdin_text is not None else "",
            capture_output=True, text=True, timeout=timeout,
        )
        return r.returncode, r.stdout, r.stderr, None
    except subprocess.TimeoutExpired:
        return None, "", "", f"timeout {timeout}s"
    except Exception as exc:  # spawn failure: the lane is failed, the battery goes on
        return None, "", "", f"error: {exc}"


def _run_lane(spec, runner, world_dir, out, err_out):
    """Run one lane, pass its output through, print its status line."""
    failures = []
    stdin_text = None
    stdout = ""
    for argv in spec["cmds"]:
        rc, stdout, stderr, err = runner(list(argv), LANE_TIMEOUT_S, stdin_text)
        if stderr and spec.get("stderr", True):
            err_out.write(stderr if stderr.endswith("\n") else stderr + "\n")
        if err:
            failures.append(f"{err}: {argv[0]}" if len(spec["cmds"]) > 1 else err)
            stdout = ""
            break
        if rc != 0:
            failures.append(f"rc {rc}: {argv[0]}" if len(spec["cmds"]) > 1 else f"rc {rc}")
        stdin_text = stdout
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    if spec.get("convention"):
        path = Path(world_dir or "/") / "conventions" / spec["convention"]
        if world_dir and path.is_file():
            lines.append(f"▸ {spec['lane']}: world convention exists ({path}) — "
                         "follow each Step in it; log and swallow a step that fails")
    for ln in lines:
        out.write(ln + "\n")
    if failures:
        status = "failed (" + "; ".join(failures) + ")"
    elif lines:
        status = f"surfaced ({len(lines)} line{'s' if len(lines) != 1 else ''})"
    else:
        status = "ok"
    out.write(f"[residue] {spec['lane']} (phase {spec['phase']}): {status}\n")
    out.flush()
    return status


def run(block, runner=None, world_dir=None, out=None, err_out=None):
    """Run every lane of `block` in order. Always returns 0."""
    runner = runner or _run_bash
    out = out or sys.stdout
    err_out = err_out or sys.stderr
    if world_dir is None:
        world_dir = os.environ.get("WORLD_DIR", "")
    statuses = []
    for spec in BLOCKS[block]:
        try:
            statuses.append(_run_lane(spec, runner, world_dir, out, err_out))
        except Exception as exc:  # a bug in one lane's handling must not hide the next
            out.write(f"[residue] {spec['lane']} (phase {spec['phase']}): "
                      f"failed (battery error: {exc})\n")
            statuses.append("failed")
    failed = sum(1 for s in statuses if s.startswith("failed"))
    surfaced = sum(1 for s in statuses if s.startswith("surfaced"))
    out.write(f"[residue-battery] {block}: {len(statuses)} lanes, {surfaced} surfaced, "
              f"{failed} failed\n")
    out.flush()
    return 0


def _selftest():
    """Stub runner, temp world dir only: order kept, a failure does not stop the next."""
    import io

    calls = []

    def stub(argv, timeout, stdin_text=None):
        calls.append((argv[0], stdin_text))
        if argv[0] == "team-state-read.sh":
            return 0, '{"agent_status": {}}', "", None
        if argv[0] == "partner-snapshot.sh":
            return 0, "partner bravo: g-1\n", "", None
        if argv[0] == "belief-contradiction-check.sh":
            return 3, "", "boom\n", None
        if argv[0] == "wm-read.sh":
            return None, "", "", "timeout 120s"
        if argv[0] == "self-drift-gate.sh":
            return 1, "", "noisy\n", None
        return 0, "", "", None

    out, err = io.StringIO(), io.StringIO()
    assert run("early", runner=stub, world_dir="", out=out, err_out=err) == 0
    text = out.getvalue()
    assert [c[0] for c in calls] == ["team-state-read.sh", "partner-snapshot.sh",
                                     "belief-contradiction-check.sh", "wm-read.sh",
                                     "stash-carryover-probe.sh", "branch-stall-probe.sh"]
    assert calls[1][1] == '{"agent_status": {}}'
    assert "partner bravo: g-1\n[residue] partner (phase 0-pre.0): surfaced (1 line)" in text
    assert "[residue] belief (phase 0-pre.0a): failed (rc 3)" in text
    assert "[residue] boredom (phase 0-pre.0b): failed (timeout 120s: wm-read.sh)" in text
    assert "[residue] branch-stall (phase 0-pre.0c.5): ok" in text
    assert "boom" in err.getvalue()
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "conventions").mkdir()
        (Path(tmp) / "conventions" / "signal-refresh.md").write_text("x", encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        assert run("late", runner=stub, world_dir=tmp, out=out, err_out=err) == 0
        assert "[residue] self-drift (phase 0.5.0-pre2): failed (rc 1)" in out.getvalue()
        assert "noisy" not in err.getvalue()
        assert "▸ signal-refresh: world convention exists" in out.getvalue()
    print("precheck-residue-battery selftest: ok")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--block", choices=sorted(BLOCKS))
    group.add_argument("--selftest", action="store_true")
    args = ap.parse_args(argv)
    if args.selftest:
        return _selftest()
    return run(args.block)


if __name__ == "__main__":
    sys.exit(main())
