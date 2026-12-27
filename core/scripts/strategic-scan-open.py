#!/usr/bin/env python3
"""strategic-scan-open — strategic-scan Step 0, Step 0.5 and S1's sensor read in one call.

WHY THIS EXISTS. aspirations-strategic-scan opened every scan with three fixed
Bash calls in a row, none taking anything the model decides: Step 0's
conventions check, Step 0.5's world snapshot and S1's sensor census. S1 reads
neither of the first two, and every scan runs it. This script runs the three in
order so the model makes one call and keeps only the reading.

COMPOSE, NEVER RE-IMPLEMENT. Each child is the command its step already ran,
with the same arguments, run unchanged through the same wrapper:

    conventions  load-conventions.sh <the conventions: names in the skill's front matter>
    world        strategic-scan-world.sh ensure --record
    sensors      strategic-scan-sensors.sh --json --fleet --entries 3 --coverage

So the world snapshot publishes and records exactly as before. This script adds
no write of its own and decides nothing about what a child's output means. It
prints each child's stdout verbatim, then its stderr, under a header of its own:

    == world (rc 4) ==
    == sensors: NOT RUN (timeout 200s) ==

A header carries the child's rc whenever the child exited. It reads `(rc N)`
only for an rc its step treats as an answer (conventions 0, world 0 or 4,
sensors 0) with output; anything else is headed NOT RUN with its reason: another
rc, a timeout, a launch failure, or rc 0 with nothing printed. For conventions
rc 0 with nothing printed means everything is in context, and the section says
so, except when the check took 9 s or more: context-reads.py ends itself with
exit 0 and no output at 10 s, so a silent slow check is NOT RUN, never "all in
context". A front matter that names no conventions is NOT RUN too, and the
check is not run (load-conventions.sh with no names exits 0 printing nothing).
Whatever a NOT RUN child printed still follows its header, so a failed read
never shows as an empty section that could pass for "no signals".

TIMEOUTS. Each child runs under its own cap (conventions 30 s, world 200 s,
sensors 200 s; 430 s in all, inside the skill's 480000 ms call timeout), killed
with its descendants on Windows (_proc_tree). Run alone, each step had the
harness's default 120 s. One child's failure never stops the next; the script
exits 0 whatever the children do. Bad arguments exit 2. A last `== end:` line
names each child's state, so output cut short is visible by its absence.

Usage: bash core/scripts/strategic-scan-open.sh
       bash core/scripts/strategic-scan-open.sh --selftest
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

SKILL = PROJECT_ROOT / ".claude" / "skills" / "aspirations-strategic-scan" / "SKILL.md"

# context-reads.py's self-destruct timer (10 s, exit 0, nothing flushed); a silent
# conventions check at least this long may be that timer, not "all in context".
SILENT_SUSPECT_S = 9.0

# Lines of a child's stderr kept in its section.
STDERR_TAIL = 40

# In step order. `argv` is the step's own command line, wrapper first.
CHILDREN = (
    {"name": "conventions", "argv": ("load-conventions.sh",), "timeout": 30,
     "answers": (0,), "empty_ok": True},
    {"name": "world", "argv": ("strategic-scan-world.sh", "ensure", "--record"), "timeout": 200,
     "answers": (0, 4), "empty_ok": False},
    {"name": "sensors",
     "argv": ("strategic-scan-sensors.sh", "--json", "--fleet", "--entries", "3", "--coverage"),
     "timeout": 200, "answers": (0,), "empty_ok": False},
)


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _run_sh(argv, timeout, scripts_dir=SCRIPT_DIR):
    """Run one core/scripts wrapper. Return (rc, stdout, stderr, err).

    err is set only when the child could not be run to an exit (timeout or launch
    failure); rc is then None and stdout/stderr hold whatever arrived first.
    """
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        from _proc_tree import run_with_tree_kill
        from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
        r = run_with_tree_kill(
            subprocess.run, bash_cmd(Path(scripts_dir) / argv[0], *argv[1:]),
            cwd=str(PROJECT_ROOT), env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
        return r.returncode, r.stdout, r.stderr, None
    except subprocess.TimeoutExpired as exc:
        return None, _text(exc.stdout), _text(exc.stderr), f"timeout {timeout}s"
    except Exception as exc:  # launch failure: this child is NOT RUN, the next still runs
        return None, "", "", f"could not start: {exc}"


def convention_names(skill_path=SKILL):
    """The skill's conventions: list, or None when the front matter names none."""
    from _skill_md import parse_front_matter
    names = parse_front_matter(skill_path).get("conventions")
    if not isinstance(names, list):
        return None
    names = [n for n in names if isinstance(n, str) and n.strip()]
    return names or None


def _write_block(out, text):
    if text:
        out.write(text if text.endswith("\n") else text + "\n")


def _run_child(spec, runner, out, clock):
    """Run one child, print its section, return its state for the end line."""
    start = clock()
    rc, stdout, stderr, err = runner(list(spec["argv"]), spec["timeout"])
    took = clock() - start
    printed = bool(stdout.strip())
    if err is not None:
        why = err
    elif rc not in spec["answers"]:
        why = f"rc {rc}"
    elif not printed and not spec["empty_ok"]:
        why = "rc 0, printed nothing"
    elif not printed and took >= SILENT_SUSPECT_S:
        why = f"rc 0, printed nothing after {took:.0f}s (context-reads.py exits 0 silently at 10s)"
    else:
        why = None
    if why is None:
        state = f"rc {rc}"
        out.write(f"== {spec['name']} (rc {rc}) ==\n")
        _write_block(out, stdout if printed else "(all in context)")
    else:
        state = f"NOT RUN ({why})"
        out.write(f"== {spec['name']}: {state} ==\n")
        _write_block(out, stdout if printed else "")
    lines = stderr.splitlines()
    if lines:
        kept = lines[-STDERR_TAIL:]
        out.write(f"-- {spec['name']} stderr"
                  + (f" (last {len(kept)} of {len(lines)} lines)" if len(lines) > len(kept) else "")
                  + " --\n")
        _write_block(out, "\n".join(kept))
    elif why is not None and not printed:
        out.write("(no output)\n")
    out.flush()
    return state


def run(runner=None, out=None, skill_path=SKILL, clock=time.monotonic, children=CHILDREN):
    """Run every child in order. Always returns 0."""
    runner = runner or _run_sh
    out = out or sys.stdout
    states = []
    for spec in children:
        try:
            if spec["name"] == "conventions":
                names = convention_names(skill_path)
                if names is None:
                    state = "NOT RUN (no conventions: in front matter)"
                    out.write(f"== conventions: {state} ==\n(no output)\n")
                    states.append(f"conventions {state}")
                    continue
                spec = dict(spec, argv=(*spec["argv"], *names))
            state = _run_child(spec, runner, out, clock)
        except Exception as exc:  # a bug in handling one child must not hide the next
            state = f"NOT RUN (runner error: {exc})"
            out.write(f"== {spec['name']}: {state} ==\n")
        states.append(f"{spec['name']} {state}")
    out.write("== end: " + "; ".join(states) + " ==\n")
    out.flush()
    return 0


def _selftest():
    """Stub wrappers in a temp dir only: real bash launch, order kept, failures named."""
    import io

    with tempfile.TemporaryDirectory(prefix="strategic-scan-open-selftest-") as tmp:
        d = Path(tmp)
        skill = d / "SKILL.md"
        skill.write_text("---\nname: x\nconventions: [aspirations, goal-schemas]\n---\nbody\n",
                         encoding="utf-8")
        (d / "load-conventions.sh").write_text('echo "read $*"\n', encoding="utf-8")
        (d / "strategic-scan-world.sh").write_text(
            'echo "REUSED $*"\necho "append by hand" >&2\nexit 4\n', encoding="utf-8")
        (d / "strategic-scan-sensors.sh").write_text(
            'echo "compact not found" >&2\nexit 2\n', encoding="utf-8")
        (d / "slow.sh").write_text("sleep 30\n", encoding="utf-8")
        (d / "silent.sh").write_text("exit 0\n", encoding="utf-8")

        def runner(argv, timeout):
            return _run_sh(argv, 3 if argv[0] == "slow.sh" else timeout, scripts_dir=d)

        children = CHILDREN + (
            {"name": "slow", "argv": ("slow.sh",), "timeout": 200, "answers": (0,), "empty_ok": False},
            {"name": "silent", "argv": ("silent.sh",), "timeout": 30, "answers": (0,), "empty_ok": False},
            {"name": "missing", "argv": ("missing.sh",), "timeout": 30, "answers": (0,), "empty_ok": False},
        )
        out = io.StringIO()
        assert run(runner=runner, out=out, skill_path=skill, children=children) == 0
        text = out.getvalue()
        assert "== conventions (rc 0) ==\nread aspirations goal-schemas\n" in text, text
        assert ("== world (rc 4) ==\nREUSED ensure --record\n"
                "-- world stderr --\nappend by hand\n") in text, text
        assert ("== sensors: NOT RUN (rc 2) ==\n-- sensors stderr --\ncompact not found\n") in text, text
        assert "== slow: NOT RUN (timeout 3s) ==" in text, text
        assert "== silent: NOT RUN (rc 0, printed nothing) ==\n(no output)\n" in text, text
        assert "== missing: NOT RUN (rc 127) ==" in text, text
        assert text.rstrip("\n").endswith(
            "== end: conventions rc 0; world rc 4; sensors NOT RUN (rc 2); slow NOT RUN (timeout 3s); "
            "silent NOT RUN (rc 0, printed nothing); missing NOT RUN (rc 127) =="), text
    print("strategic-scan-open selftest: ok")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--selftest", action="store_true",
                    help="run against stub wrappers in a temp dir; touches no store")
    args = ap.parse_args(argv)
    if args.selftest:
        return _selftest()
    return run()


if __name__ == "__main__":
    sys.exit(main())
