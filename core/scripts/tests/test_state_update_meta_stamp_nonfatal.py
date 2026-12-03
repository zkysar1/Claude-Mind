"""Pin : the meta `last_updated` stamp in do_state_update is non-fatal.

WHY THIS EXISTS
`iteration-close.sh` runs under `set -euo pipefail`, and `do_state_update` made one
bookkeeping call BARE: `aspirations-meta-update.sh ... last_updated "$TODAY"`, a date
stamp on the queue meta. When the daemon did not answer inside RT_CURL_TIMEOUT (curl 28,
write outcome unknown) the call exited non-zero and the whole phase ended there, so every
later step was skipped, in file order: the goals_completed_this_session append,
loop-state-bump-counters, journal-append, iteration-commit and post-state-update-gate.
Measured on a recurring deep close (g-353-178, 2026-12-01): recurring-close printed
"phases: verify=ok state-update=fail(1) ...", a read-back showed the meta already held the
value being sent, and a hand re-run of the phase finished rc 0. The abort protected nothing.

Nothing downstream reads that value (the only other `last_updated` in iteration-close.sh
belongs to the checkpoint), so the stamp warns and the phase goes on. The precedent is
g-115-7663, which did the same for the stamps after do_verify's status write.

THE BEHAVIOR TEST LIFTS THE STATEMENT out of the production source and runs it under the
production `set` line against a stub that fails, because sourcing iteration-close.sh outright
would run its arg-parsing main body (the method of test_utilization_repair_ordering.py). The
stub records its argv, so a statement that stopped passing the production arguments fails
here instead of passing against a stub that accepts anything (guard-920).

Run:
  STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_state_update_meta_stamp_nonfatal.py -q
"""

import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare `bash` argv[0])

ITER_CLOSE = Path(__file__).resolve().parents[1] / "iteration-close.sh"
EXPECTED_ARGV = "--source world last_updated 2026-12-01"


def _lines():
    return ITER_CLOSE.read_text(encoding="utf-8").splitlines()


def _posture():
    """The script's own top-level `set` line, so the harness runs under production flags."""
    return next(ln for ln in _lines() if ln.startswith("set "))


def _stamp_site():
    """(line number, statement, enclosing function) of the one meta last_updated call.

    The statement is the call line plus every backslash-continued line after it, so a
    `... \\\n    || echo WARN` fallback is part of what the harness runs."""
    lines = _lines()
    hits = [i for i, ln in enumerate(lines)
            if "aspirations-meta-update.sh" in ln and "last_updated" in ln
            and not ln.lstrip().startswith("#")]
    assert len(hits) == 1, (
        f"expected exactly one meta last_updated call in iteration-close.sh, found lines "
        f"{[h + 1 for h in hits]}: re-anchor this test, do not delete it")
    i = hits[0]
    stmt = [lines[i]]
    while stmt[-1].rstrip().endswith("\\") and i + len(stmt) < len(lines):
        stmt.append(lines[i + len(stmt)])
    func = None
    for j in range(i, -1, -1):
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\(\) \{", lines[j])
        if m:
            func = m.group(1)
            break
    return i + 1, "\n".join(stmt), func


def _run(tmp_path, stub_rc, stub_out=""):
    """Run the lifted statement against a stub meta-update; returns (rc, stdout, stderr, argv log)."""
    script_dir = tmp_path / "scripts"
    script_dir.mkdir()
    argv_log = tmp_path / "argv.log"
    stub = script_dir / "aspirations-meta-update.sh"
    body = "#!/usr/bin/env bash\n" + f'echo "$@" >> "{argv_log}"\n'
    if stub_out:
        body += f"printf '%s\\n' '{stub_out}'\n"
    stub.write_text(body + f"exit {stub_rc}\n", encoding="utf-8")
    os.chmod(stub, 0o755)
    _, stmt, _ = _stamp_site()
    harness = tmp_path / "harness.sh"
    harness.write_text(
        _posture() + "\n"
        f'SCRIPT_DIR="{script_dir}"\n'
        'SOURCE="world"\nTODAY="2026-12-01"\nGOAL_ID="g-test-001"\n'
        + stmt + "\n"
        "echo REACHED-AFTER-STAMP\n",
        encoding="utf-8",
    )
    p = subprocess.run([BASH, str(harness)], capture_output=True, text=True, timeout=60)
    log = argv_log.read_text(encoding="utf-8").splitlines() if argv_log.exists() else []
    return p.returncode, p.stdout, p.stderr, log


def test_stamp_sits_in_do_state_update():
    """Positive control for the extraction: it found the call where the goal says it is."""
    _, _, func = _stamp_site()
    assert func == "do_state_update", f"the meta last_updated call now sits in {func}()"


def test_harness_runs_under_errexit():
    """Without -e the failing-stamp case below passes with or without the fix (vacuous)."""
    flags = _posture().split()[1]
    assert flags.startswith("-") and "e" in flags, (
        f"iteration-close.sh posture is now '{_posture()}': the failing-stamp test no longer "
        f"proves anything. See test_iteration_close_shell_posture.py before changing it.")


def test_failing_stamp_does_not_abort_the_phase(tmp_path):
    rc, out, err, log = _run(tmp_path, stub_rc=7)
    assert rc == 0, f"a failing last_updated stamp ended the phase (rc={rc}); stderr: {err}"
    assert "REACHED-AFTER-STAMP" in out, "the steps after the stamp did not run"
    assert "WARN" in err and "last_updated" in err and "rc=7" in err, (
        f"the failure was not named on stderr: {err!r}")
    assert log == [EXPECTED_ARGV], f"the stamp was not sent exactly once, as production sends it: {log}"


def test_passing_stamp_is_quiet(tmp_path):
    rc, out, err, log = _run(tmp_path, stub_rc=0, stub_out='{"ok": true}')
    assert rc == 0
    assert "REACHED-AFTER-STAMP" in out
    assert '{"ok": true}' in out, "the stamp's own output no longer reaches the phase's stdout"
    assert "WARN" not in err, f"a passing stamp warned: {err!r}"
    assert log == [EXPECTED_ARGV]
