"""test_pending_deploys_gate_argv.py — pending-deploys-gate.sh refuses argv misuse ().

THE DEFECT. The arg loop ended in `*) shift` (tolerate unknown args), so `pending-deploys-gate.sh --help`
printed no usage: it ran a full gate against the live obligation queue and cleared entries (measured
2026-08-17). The gate now prints usage and exits 0 on -h/--help, and exits 2 on an unknown flag, both
before any gate work.

EVERY RUN HERE USES AN AGENT NAME THAT DOES NOT EXIST. A reverted guard then runs the gate against an
empty queue and prints a summary JSON, which these tests read as the regression, so nothing mutates a real
obligation queue to detect that one would. rc == 2 is pinned exactly: a bare `rc != 0` stays green with the
guard reverted (_argv_strict.sh header).

THE CALLER PIN. The refusal turns an unknown flag into exit 2, and the close path ends each call `|| true`,
so a flag the close path passes that the gate does not accept would silently stop the gate (guard-3164).
test_close_path_callers_pass_only_accepted_flags reads the flags off every iteration-close.sh call and
checks them against the gate's own accepted-flag literal.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from _bash_helpers import BASH

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
GATE = CORE_SCRIPTS / "pending-deploys-gate.sh"
CLOSE = CORE_SCRIPTS / "iteration-close.sh"
FAKE_AGENT = "zz-argv-test-no-such-agent"


def _run(*args: str):
    env = dict(os.environ, MIND_AGENT=FAKE_AGENT, STORAGE_BACKEND="local")
    return subprocess.run([BASH, GATE.as_posix(), *args], capture_output=True, text=True, env=env, timeout=60)


def _accepted() -> set[str]:
    m = re.search(r'^_ACCEPTED_FLAGS="([^"]+)"', GATE.read_text(encoding="utf-8"), re.M)
    assert m, "the gate no longer holds its accepted flags in one _ACCEPTED_FLAGS literal"
    return set(m.group(1).split())


def test_help_prints_usage_and_runs_no_gate():
    for flag in ("--help", "-h"):
        r = _run(flag)
        assert r.returncode == 0, (flag, r.stderr)
        assert "Usage: pending-deploys-gate.sh" in r.stdout
        assert '"checked"' not in r.stdout          # a gate run prints its summary JSON
        for accepted in _accepted():
            assert accepted in r.stdout


def test_unknown_flag_exits_two_before_any_gate_work():
    r = _run("--bogus-flag")
    assert r.returncode == 2, r.stderr
    assert r.stdout == ""
    assert "unknown option '--bogus-flag'" in r.stderr


def test_unknown_flag_after_valid_flags_is_still_refused():
    r = _run("--agent", FAKE_AGENT, "--goal", "g-9-9", "--bogus-flag")
    assert r.returncode == 2, r.stderr
    assert '"checked"' not in r.stdout


def test_accepted_flags_still_run_the_gate():
    r = _run("--agent", FAKE_AGENT, "--goal", "g-9-9", "--timeout-mins", "1", "--aspiration", "asp-1", "--source", "world")
    assert r.returncode == 0, r.stderr
    assert '"checked":0' in r.stdout and '"not_clean":false' in r.stdout


def test_no_flag_run_still_prints_the_summary():
    r = _run()
    assert r.returncode == 0, r.stderr
    assert '"not_clean":false' in r.stdout


def test_close_path_callers_pass_only_accepted_flags():
    text = CLOSE.read_text(encoding="utf-8")
    calls = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if "pending-deploys-gate.sh" in line and not line.strip().startswith("#") and "bash" in line:
            call = line
            while call.rstrip().endswith("\\") and i + 1 < len(lines):
                i += 1
                call += " " + lines[i]
            calls.append(call)
    assert len(calls) >= 3, f"expected the three close-path calls, found {len(calls)}"
    accepted = _accepted()
    for call in calls:
        flags = set(re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", call.split("pending-deploys-gate.sh", 1)[1]))
        assert flags <= accepted, (call, flags - accepted)
