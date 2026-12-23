#!/usr/bin/env python3
"""strategic-scan-audits — strategic-scan Phases S4.5 and S4.6 in one call.

WHY THIS EXISTS. aspirations-strategic-scan ran two fixed audit commands on
every scan, one Bash call each, with nothing between them but comments: the
S4.5 silent-gap / orphaned-asset audit and the S4.6 skill-reconsolidation
cadence. Both self-file with their own dedup, both are fail-open, and neither
reads the other's output. This script runs the two in order so the model makes
one call and keeps only the reading.

COMPOSE, NEVER RE-IMPLEMENT. Each audit is the script its phase already called,
with the same arguments, run unchanged, so each one files exactly as before:

    S4.5  silent-gap-audit.py --apply --output summary
    S4.6  skill-evaluate.py reconsolidation --min-failures 2 --apply --summary

Each runs as [sys.executable, <script>, ...] -- Python, never through bash
(rb-225/rb-247: the Windows bash-subprocess hang and the python3 shim trap) --
with the project root as cwd and its own timeout. This file decides nothing
about what an audit's output means. It prints each audit's stdout verbatim
under a header line of its own:

    == S4.5 silent-gap-audit (rc 0) ==
    == S4.6 reconsolidation: NOT RUN (<why>) ==

A section is headed NOT RUN whenever the audit did not end in a clean exit with
output: a non-zero exit (S4.5's BLIND rc 1, S4.6's rc 2 on goal-store read
errors, a crash), a timeout, a launch failure, or rc 0 with nothing printed.
Whatever the audit printed still follows the header, then its stderr. So a
failed audit never reads as an empty section, which could pass for "0 gaps" or
"0 candidates". A clean audit's stderr passes through to stderr unchanged.

One audit's failure never stops the other: each runs in its own subprocess, a
bug in handling one is caught and reported as NOT RUN, and the script exits 0
whatever the audits do, as both phases it replaces were fail-open. Bad
arguments exit 2. A last `== end:` line names each audit's state, so output
cut short (the caller's Bash call killed) is visible by its absence.

Usage: py -3 core/scripts/strategic-scan-audits.py
       py -3 core/scripts/strategic-scan-audits.py --selftest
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

# Per audit. One Bash call ends at 600 s (the skill gives this call a 600000 ms
# timeout), and both audits run in it: 2 x 280 s leaves room for the headers.
CHILD_TIMEOUT_S = 280

# Lines of a failed audit's stderr kept in its section (a traceback's tail).
STDERR_TAIL = 20

# In phase order. `argv` is the phase's own command line, script first.
AUDITS = (
    {"phase": "S4.5", "name": "silent-gap-audit",
     "argv": ("silent-gap-audit.py", "--apply", "--output", "summary")},
    {"phase": "S4.6", "name": "reconsolidation",
     "argv": ("skill-evaluate.py", "reconsolidation", "--min-failures", "2", "--apply", "--summary")},
)


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _run_python(argv, timeout, scripts_dir=SCRIPT_DIR):
    """Run one core/scripts .py with this interpreter. Return (rc, stdout, stderr, err).

    err is set only when the audit could not be run to an exit (timeout or launch
    failure); rc is then None and stdout/stderr hold whatever arrived first.
    """
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        r = subprocess.run(
            [sys.executable, str(Path(scripts_dir) / argv[0]), *argv[1:]],
            cwd=str(PROJECT_ROOT), env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
        return r.returncode, r.stdout, r.stderr, None
    except subprocess.TimeoutExpired as exc:
        return None, _text(exc.stdout), _text(exc.stderr), f"timeout {timeout}s"
    except Exception as exc:  # launch failure: this audit is NOT RUN, the next still runs
        return None, "", "", f"could not start: {exc}"


def _write_block(out, text):
    if text:
        out.write(text if text.endswith("\n") else text + "\n")


def _run_audit(spec, runner, out, err_out):
    """Run one audit, print its section, return 'ok' or 'NOT RUN (<why>)'."""
    rc, stdout, stderr, err = runner(list(spec["argv"]), CHILD_TIMEOUT_S)
    if err is None and rc == 0 and stdout.strip():
        out.write(f"== {spec['phase']} {spec['name']} (rc 0) ==\n")
        _write_block(out, stdout)
        out.flush()
        _write_block(err_out, stderr)
        return "ok"
    if err is not None:
        why = err
    elif rc != 0:
        why = f"rc {rc}"
    else:
        why = "rc 0, printed nothing"
    out.write(f"== {spec['phase']} {spec['name']}: NOT RUN ({why}) ==\n")
    _write_block(out, stdout)
    lines = stderr.splitlines()
    if lines:
        kept = lines[-STDERR_TAIL:]
        out.write(f"-- {spec['phase']} stderr"
                  + (f" (last {len(kept)} of {len(lines)} lines)" if len(lines) > len(kept) else "")
                  + " --\n")
        _write_block(out, "\n".join(kept))
    elif not stdout.strip():
        out.write("(no output)\n")
    out.flush()
    return f"NOT RUN ({why})"


def run(runner=None, out=None, err_out=None, audits=AUDITS):
    """Run every audit in order. Always returns 0."""
    runner = runner or _run_python
    out = out or sys.stdout
    err_out = err_out or sys.stderr
    states = []
    for spec in audits:
        try:
            state = _run_audit(spec, runner, out, err_out)
        except Exception as exc:  # a bug in handling one audit must not hide the next
            state = f"NOT RUN (runner error: {exc})"
            out.write(f"== {spec['phase']} {spec['name']}: {state} ==\n")
        states.append(f"{spec['phase']} {state}")
    out.write("== end: " + "; ".join(states) + " ==\n")
    out.flush()
    return 0


def _selftest():
    """Stub audits in a temp dir only: real interpreter launch, order kept, failures named."""
    import io

    with tempfile.TemporaryDirectory(prefix="strategic-scan-audits-selftest-") as tmp:
        d = Path(tmp)
        (d / "ok.py").write_text(
            "import sys\nprint('args ' + ' '.join(sys.argv[1:]))\n"
            "print('warn', file=sys.stderr)\n", encoding="utf-8")
        (d / "blind.py").write_text(
            "import sys\nprint('counts 0')\nprint('  BLIND: x')\n"
            "print('boom', file=sys.stderr)\nsys.exit(1)\n", encoding="utf-8")
        (d / "silent.py").write_text("pass\n", encoding="utf-8")
        (d / "slow.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")

        def runner(argv, timeout):
            return _run_python(argv, 3 if argv[0] == "slow.py" else timeout, scripts_dir=d)

        audits = (
            {"phase": "A", "name": "ok", "argv": ("ok.py", "--apply", "--summary")},
            {"phase": "B", "name": "blind", "argv": ("blind.py",)},
            {"phase": "C", "name": "missing", "argv": ("missing.py",)},
            {"phase": "D", "name": "silent", "argv": ("silent.py",)},
            {"phase": "E", "name": "slow", "argv": ("slow.py",)},
        )
        out, err = io.StringIO(), io.StringIO()
        assert run(runner=runner, out=out, err_out=err, audits=audits) == 0
        text = out.getvalue()
        assert "== A ok (rc 0) ==\nargs --apply --summary\n" in text, text
        assert err.getvalue() == "warn\n", err.getvalue()
        assert ("== B blind: NOT RUN (rc 1) ==\ncounts 0\n  BLIND: x\n"
                "-- B stderr --\nboom\n") in text, text
        assert "== C missing: NOT RUN (rc 2) ==" in text, text
        assert "== D silent: NOT RUN (rc 0, printed nothing) ==\n(no output)\n" in text, text
        assert "== E slow: NOT RUN (timeout 3s) ==" in text, text
        assert text.rstrip("\n").endswith(
            "== end: A ok; B NOT RUN (rc 1); C NOT RUN (rc 2); "
            "D NOT RUN (rc 0, printed nothing); E NOT RUN (timeout 3s) =="), text
    print("strategic-scan-audits selftest: ok")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--selftest", action="store_true",
                    help="run against stub audits in a temp dir; touches no store")
    args = ap.parse_args(argv)
    if args.selftest:
        return _selftest()
    return run()


if __name__ == "__main__":
    sys.exit(main())
