"""Pin the idempotent EXIT-trap finalize of the  counter block ().

The defect: a SIGTERM landing after the phase dispatch but before the end of
`recurring-close.sh` dropped the seven-field counter block entirely. verify had
already advanced `achievedCount` / `lastAchievedAt`, so the close was committed
on the record while `consecutive_routine`, `consecutive_deep`,
`substantive_hits`, `substantive_runs`, `last_outcome_origin` and `pull_signal`
never moved. Nothing could repair it afterwards: the block is not reachable by
any `--phase` call, and it reads post-phase state by construction, so the
move-the-write remedy g-115-4138 used for the Phase-6 sentinel (bb3e67c02) does
not transfer.

The fix wraps the block in `finalize_counters()`, calls it from the normal path
AND from an EXIT trap installed before the dispatch. Two properties carry the
whole design and each has a test below:

  * IDEMPOTENT -- the block is read-modify-write (`current + 1`), so a blind
    re-run from the trap would double-count every counter (guard-1185).
    `COUNTERS_FINALIZED` makes it one-shot per process.
  * NO BEHAVIOUR CHANGE ON A COMPLETED RUN -- `COUNTERS_OWED` has two setters.
    Gating only on "verify landed" would have stopped a verify-FAILED close from
    advancing its counters, which is a path this goal never set out to touch.

The bash-level tests SPLICE THE REAL TEXT out of `recurring-close.sh` (the flag
block, the trap function + its three `trap` lines, and the function header with
its two guards) and run it against a stub body. A test that reproduced those
lines instead would keep passing after someone inverted the guard in production
-- which is the failure this file exists to catch.

g-115-10669 / g-115-12753 add a third property: the DEFINITION must sit above the
first run_phase. The trap's `declare -F` guard is false until the definition statement
has executed, so a definition after the dispatch left the rescue dead for a kill DURING
a phase (the field case: `timeout` killed a close in productivity, no ABORT-PATH
FINALIZE line, counters unmoved, pull_signal still set, so a pulled goal stayed in the
pool). The tests for it take the REAL region in file order; a harness that places the
function itself cannot see the defect, which is why C1 never did.

Cross-refs: g-115-8668 (this fix), g-115-4138 + guard-2592 (the sentinel half of
the same window, and the `timeout N` delivery vector), guard-1185 (double-count),
g-115-898 / test_recurring_close_outcome_origin.py (the genuine/forced-flip split
this must preserve), g-115-7136 (`deep_write_landed` narration gate).
"""
from __future__ import annotations

import importlib
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from _bash_helpers import BASH as BASH_PATH  # rb-1472: bin-first, clean-PATH-safe

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
SCRIPT = CORE_SCRIPTS / "recurring-close.sh"
GID = "g-100-01"


def _lines() -> list[str]:
    return SCRIPT.read_text(encoding="utf-8").split("\n")


def _slice(first: str, last: str, label: str) -> str:
    """Return the real text from `first` through `last`, inclusive.

    Both anchors must match exactly one line. An anchor that has drifted fails
    the test loudly rather than silently splicing a wrong range -- the
    hand-rolled-extraction hazard guard-2222 names.
    """
    lines = _lines()
    starts = [i for i, l in enumerate(lines) if l == first]
    ends = [i for i, l in enumerate(lines) if l == last]
    assert len(starts) == 1, f"{label}: opening anchor matched {len(starts)} lines, want 1"
    assert len(ends) == 1, f"{label}: closing anchor matched {len(ends)} lines, want 1"
    assert starts[0] < ends[0], f"{label}: anchors are out of order"
    return "\n".join(lines[starts[0]:ends[0] + 1])


def _function_span(name: str) -> tuple[int, int]:
    """(open, close) 0-based line indices of a column-0 bash function."""
    lines = _lines()
    opens = [i for i, l in enumerate(lines) if l == f"{name}() {{"]
    assert len(opens) == 1, f"{name}(): found {len(opens)} definitions, want 1"
    start = opens[0]
    close = next((i for i, l in enumerate(lines) if i > start and l == "}"), None)
    assert close is not None, f"{name}(): no column-0 closing brace found"
    return start, close


# ─── bash harness: real control flow, stub body ─────────────────────────────


def _run_harness(tmp_path: Path, *, owed: bool, sigterm: bool):
    """Run the REAL guard/trap text with a stub counter body.

    The stub appends one line per execution of the block, so the count of lines
    in the marker file IS the number of times the counters would have advanced.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    marker = tmp_path / "fired.log"
    flags = _slice("COUNTERS_OWED=0", "PY_RC=0", "flag block")
    trap_block = _slice("_recurring_close_on_exit() {", "trap 'exit 130' INT", "trap block")
    guards = _slice("finalize_counters() {", "    COUNTERS_FINALIZED=1", "guard block")

    script = f"""
set -uo pipefail
FAILED_PHASE=""
MARKER="{marker}"

{flags}

{trap_block}

{guards}
    printf 'fired\\n' >> "$MARKER"
}}

# ── simulated phase dispatch ──
COUNTERS_OWED={1 if owed else 0}
{'kill -TERM $$' if sigterm else ''}
finalize_counters
printf 'reached-end\\n' >> "$MARKER"
"""
    proc = subprocess.run(
        [BASH_PATH, "-c", script], capture_output=True, text=True, timeout=30
    )
    fired = marker.read_text(encoding="utf-8").split("\n") if marker.exists() else []
    return proc, [l for l in fired if l]


def test_sigterm_after_phases_still_finalizes_the_counters(tmp_path):
    """C1 -- the defect itself. A kill in the post-dispatch window must still
    land the counter block instead of dropping all seven fields."""
    proc, fired = _run_harness(tmp_path, owed=True, sigterm=True)
    assert fired.count("fired") == 1, (
        "a SIGTERM after the phase dispatch must still finalize the counters "
        f"exactly once; block ran {fired.count('fired')} time(s). This is the "
        "g-115-8668 defect: achievedCount advances and the counters do not."
    )
    assert "reached-end" not in fired, (
        "the harness did not actually abort -- the normal path ran to completion, "
        "so this test proved nothing about the trap"
    )
    assert proc.returncode == 143, (
        f"expected SIGTERM exit 143, got {proc.returncode}; the explicit TERM trap "
        "is what makes EXIT-trap delivery deterministic under a signal"
    )


def test_normal_close_finalizes_exactly_once(tmp_path):
    """C2 -- the EXIT trap must be a no-op after the normal call. A second
    advance would double-count every read-modify-write field (guard-1185)."""
    proc, fired = _run_harness(tmp_path, owed=True, sigterm=False)
    assert fired.count("fired") == 1, (
        f"an uninterrupted close ran the counter block {fired.count('fired')} "
        "times; COUNTERS_FINALIZED must make the EXIT trap's call a no-op"
    )
    assert "reached-end" in fired
    assert proc.returncode == 0


def test_two_sequential_closes_advance_once_each(tmp_path):
    """C2 -- across processes: each close advances exactly one step, so N
    closes advance the counters by N and not by 2N."""
    fired_total = []
    for _ in range(2):
        _, fired = _run_harness(tmp_path, owed=True, sigterm=False)
        fired_total = fired
    assert fired_total.count("fired") == 2, (
        f"two closes produced {fired_total.count('fired')} advances, want 2"
    )


def test_a_verify_failure_still_leaves_the_counters_owed(tmp_path):
    """THE DISCRIMINATING ROW (guard-2353).

    This guard narrowed a predicate: the counter block used to run
    unconditionally after the dispatch, and now runs behind COUNTERS_OWED. A
    green pre-existing suite is NOT evidence for that change unless some fixture
    lies on the FAR SIDE of the old boundary -- and none did, because no test in
    the recurring-close family exercises a close whose verify FAILED.

    That is the one path where the two candidate designs disagree. Under a
    verify-only gate the counters would silently stop advancing on a
    verify-failed close (a behaviour change this goal never intended); under the
    shipped two-setter design they still advance, exactly as before.

    Runs the REAL run_phase against a stub iteration-close.sh that fails, then
    the REAL post-dispatch setter line.
    """
    lines = _lines()
    stub_dir = tmp_path / "scripts"
    stub_dir.mkdir()
    (stub_dir / "iteration-close.sh").write_text("#!/usr/bin/env bash\nexit 3\n", encoding="utf-8")

    flags = _slice("COUNTERS_OWED=0", "PY_RC=0", "flag block")
    # run_phase, verbatim, including the verify-ok setter that must NOT fire here
    starts = [i for i, l in enumerate(lines) if l == "run_phase() {"]
    assert len(starts) == 1, "run_phase() anchor drifted"
    close = next(i for i, l in enumerate(lines) if i > starts[0] and l == "}")
    run_phase = "\n".join(lines[starts[0]:close + 1])
    # the post-dispatch setter, verbatim
    setter = [i for i, l in enumerate(lines) if l == "COUNTERS_OWED=1"]
    assert len(setter) == 1, (
        f"expected exactly 1 unconditional post-dispatch COUNTERS_OWED=1, found {len(setter)}"
    )

    script = f"""
set -uo pipefail
SCRIPT_DIR="{stub_dir}"
MAX_RC=0
PHASE_RESULTS=""
FAILED_PHASES=""
FAILED_RETRY_CMDS=""
FAILED_PHASE=""
{flags}

{run_phase}

run_phase verify --phase verify
# verify FAILED, so the verify-ok setter did not fire:
echo "after-verify COUNTERS_OWED=$COUNTERS_OWED"
{lines[setter[0]]}
echo "after-dispatch COUNTERS_OWED=$COUNTERS_OWED"
echo "PHASE_RESULTS=$PHASE_RESULTS"
"""
    proc = subprocess.run(
        [BASH_PATH, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert "verify=fail(3)" in proc.stdout, (
        f"harness did not actually fail verify; stdout={proc.stdout!r} stderr={proc.stderr!r}"
    )
    assert "after-verify COUNTERS_OWED=0" in proc.stdout, (
        "the verify-ok setter fired on a FAILED verify -- the discriminating row "
        f"proves nothing if both setters fire. stdout={proc.stdout!r}"
    )
    assert "after-dispatch COUNTERS_OWED=1" in proc.stdout, (
        "a verify-FAILED close no longer marks the counters owed. Before this "
        "change the block ran unconditionally after the dispatch, so this is a "
        "silent behaviour change on a path the fix never intended to touch "
        f"(guard-1080). stdout={proc.stdout!r}"
    )


def test_abort_before_the_counters_are_owed_does_not_finalize(tmp_path):
    """A run that died before the close committed must NOT advance anything --
    the trap is a repair path, not an unconditional writer."""
    proc, fired = _run_harness(tmp_path, owed=False, sigterm=True)
    assert fired.count("fired") == 0, (
        "the counter block fired on a run that never committed a close; "
        "COUNTERS_OWED is what keeps the trap from inventing an advance"
    )
    assert proc.returncode == 143


def test_abort_path_finalize_is_distinguishable_in_the_log(tmp_path):
    """The rescue must be OBSERVABLE, or it is unfalsifiable in the field.

    finalize_counters prints identical narration on both paths, so without a
    dedicated marker no log distinguishes "the trap saved this close" from
    "nothing was ever interrupted" -- and the recurrence this fix exists to stop
    could never be attributed either way. The marker must fire on the rescue and
    must NOT fire on a normal close, or it is just noise.
    """
    proc_abort, _ = _run_harness(tmp_path / "a", owed=True, sigterm=True)
    assert "ABORT-PATH FINALIZE" in proc_abort.stderr, (
        "the abort-path rescue is invisible in the log; nobody can measure "
        f"whether the trap ever fires. stderr={proc_abort.stderr!r}"
    )
    proc_normal, _ = _run_harness(tmp_path / "b", owed=True, sigterm=False)
    assert "ABORT-PATH FINALIZE" not in proc_normal.stderr, (
        "the marker fired on an uninterrupted close, which makes it useless as a "
        f"rescue signal. stderr={proc_normal.stderr!r}"
    )
    proc_notowed, _ = _run_harness(tmp_path / "c", owed=False, sigterm=True)
    assert "ABORT-PATH FINALIZE" not in proc_notowed.stderr, (
        "the marker fired on an abort where no close had committed -- nothing "
        f"was rescued, so claiming a rescue is wrong. stderr={proc_notowed.stderr!r}"
    )


def test_replacement_trap_still_reports_the_failed_phase(tmp_path):
    """Bash allows one trap per signal, so this trap REPLACED the
    FAILED_PHASE-only trap at the top of the file. It must keep that job."""
    trap_block = _slice("_recurring_close_on_exit() {", "trap 'exit 130' INT", "trap block")
    script = f"""
set -uo pipefail
FAILED_PHASE="state-update"
{trap_block}
exit 7
"""
    proc = subprocess.run(
        [BASH_PATH, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert "ABORT during: state-update" in proc.stderr, (
        "the replacement EXIT trap dropped the ABORT diagnostic the original "
        f"trap emitted; stderr was: {proc.stderr!r}"
    )
    assert proc.returncode == 7, (
        f"the EXIT trap must preserve the original exit status, got {proc.returncode}"
    )


def test_trap_tolerates_finalize_not_yet_defined(tmp_path):
    """The trap is installed BEFORE `finalize_counters` is defined, so it can
    fire against an undefined function. The `declare -F` guard keeps that from
    printing a spurious 'command not found' over the real diagnostic."""
    trap_block = _slice("_recurring_close_on_exit() {", "trap 'exit 130' INT", "trap block")
    script = f"""
set -uo pipefail
FAILED_PHASE=""
{trap_block}
exit 0
"""
    proc = subprocess.run(
        [BASH_PATH, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert "command not found" not in proc.stderr, (
        f"trap emitted a spurious error when finalize_counters was undefined: {proc.stderr!r}"
    )
    assert proc.returncode == 0


# ─── structural: nothing escapes the guard ──────────────────────────────────


def test_trap_is_installed_before_the_phase_dispatch():
    """Installing the net after the dispatch would leave the state-update /
    learning-gate / productivity window uncovered -- exactly where the
    achievedCount-vs-counters split is already open."""
    lines = _lines()
    install = next(i for i, l in enumerate(lines) if l == "trap _recurring_close_on_exit EXIT")
    first_phase = next(i for i, l in enumerate(lines) if l.startswith("run_phase "))
    assert install < first_phase, (
        f"the EXIT trap is installed at line {install + 1}, after the first "
        f"run_phase dispatch at line {first_phase + 1}. The net must cover the "
        "whole dispatch, not just its tail."
    )


def test_every_counter_write_site_lives_inside_the_guarded_function():
    """O2/O4 -- a write left outside the function would run unguarded on the
    normal path and be lost on the abort path: the worst of both."""
    lines = _lines()
    start, close = _function_span("finalize_counters")
    # : the counters land through ONE daemon write, so a per-field
    # `update-goal` subprocess anywhere is the old shape coming back: one
    # whole-store rewrite per field, up to eight a close.
    per_field = [i + 1 for i, l in enumerate(lines) if '"update-goal"' in l]
    assert not per_field, (
        f"per-field aspirations.py update-goal call(s) at line(s) {per_field}: "
        "the counter block writes through _write_counter_fields, one rewrite"
    )
    sites = [
        i for i, l in enumerate(lines)
        if "_write_counter_fields(" in l and "def _write_counter_fields" not in l
    ]
    outside = [i + 1 for i in sites if not (start < i < close)]
    assert not outside, (
        f"_write_counter_fields call site(s) outside finalize_counters at "
        f"line(s) {outside}. Every counter write must be inside the guard."
    )
    # Two sites, and the split is the point: the close's own batch (the full
    # `fields` dict) and the cargo-cult reset, which has to FOLLOW that write
    # because the detector reads the streak it just wrote.
    batch = [i for i in sites if "_write_counter_fields(fields)" in lines[i]]
    assert len(batch) == 1 and len(sites) == 2, (
        f"expected one batch write plus the reset, found {len(batch)} batch and "
        f"{len(sites)} total call sites"
    )


@pytest.mark.parametrize(
    "needle",
    [
        'if [[ "$OUTCOME" == "deep" && "$ORIGINAL_OUTCOME" == "routine" ]]; then',
        'OUTCOME_ORIGIN="forced-flip"',
        'OUTCOME_ORIGIN="genuine"',
    ],
)
def test_forced_flip_derivation_is_inside_the_guarded_function(needle):
    """C3/O3 -- the genuine-vs-forced-flip split is derived from post-phase
    state, so it must move INTO the function with the block it feeds. Left
    outside, the abort path would finalize with a stale or unset origin and a
    forced flip would advance `substantive_hits` / `consecutive_deep` after all."""
    lines = _lines()
    start, close = _function_span("finalize_counters")
    hits = [i for i, l in enumerate(lines) if needle in l]
    assert hits, f"derivation anchor vanished: {needle!r}"
    assert all(start < i < close for i in hits), (
        f"{needle!r} appears outside finalize_counters (lines "
        f"{[i + 1 for i in hits if not (start < i < close)]})"
    )


def test_pull_signal_clear_stays_gated_on_has_pull_signal():
    """O4 -- the clear must fire only when the goal CARRIED a signal. An
    unconditional write would stamp `pull_signal: null` onto every recurring
    record in the store."""
    lines = _lines()
    start, close = _function_span("finalize_counters")
    body = "\n".join(lines[start:close + 1])
    assert "if has_pull_signal:" in body, (
        "the has_pull_signal gate is gone -- clearing unconditionally writes "
        "pull_signal: null onto every recurring goal, not just the ones that "
        "carried a signal"
    )
    assert '"pull_signal", "null"' in body or "pull_signal" in body


def test_py_rc_is_preseeded_so_an_early_return_cannot_trip_set_u():
    """`PY_RC` is consumed at the bottom of the script. finalize_counters can
    return before assigning it, and the script runs under `set -u`."""
    lines = _lines()
    seed = [i for i, l in enumerate(lines) if l == "PY_RC=0"]
    assign = [i for i, l in enumerate(lines) if l == "PY_RC=$?"]
    consume = [i for i, l in enumerate(lines) if "$PY_RC" in l and "if" in l]
    assert seed, "PY_RC is never pre-seeded; an early return would trip `set -u`"
    assert assign and consume, "PY_RC assign/consume anchors drifted"
    assert seed[0] < assign[0] < consume[0]


# ───  / : the rescue must exist DURING the dispatch ───


def test_finalize_counters_is_defined_before_the_phase_dispatch():
    """The trap guards its call with `declare -F finalize_counters`, and a bash function does
    not exist until its definition statement has run. A definition AFTER the first run_phase
    leaves the rescue dead for every kill during a phase -- the window the trap exists to
    cover. Measured twice on one box (2026-09-27, 2026-10-15): a `timeout` kill during
    productivity, no `ABORT-PATH FINALIZE` line, counters unmoved. The test above pins the
    TRAP's position and nothing pinned the FUNCTION's (guard-5820, companion 3)."""
    lines = _lines()
    start, _ = _function_span("finalize_counters")
    first_phase = next(i for i, l in enumerate(lines) if l.startswith("run_phase "))
    assert start < first_phase, (
        f"finalize_counters() is defined at line {start + 1}, after the first run_phase at line "
        f"{first_phase + 1}: a kill during any phase finds it undefined and the rescue is "
        "skipped silently"
    )


def _real_region(*, stub_body: bool) -> str:
    """The REAL script text from the flag block through the normal-path call, in file order.

    Order is what these tests measure, so the harness places no piece itself: the flags,
    run_phase, the trap, the function and the dispatch sit where the script puts them. With
    stub_body the function body after its three guard lines becomes a marker write, which
    isolates the control flow from the counter writes."""
    lines = _lines()
    first = [i for i, l in enumerate(lines) if l == "COUNTERS_OWED=0"]
    call = [i for i, l in enumerate(lines) if l == "finalize_counters"]
    assert len(first) == 1 and len(call) == 1, (
        f"region anchors drifted: COUNTERS_OWED=0 x{len(first)}, finalize_counters call x{len(call)}"
    )
    region = lines[first[0]:call[0] + 1]
    if stub_body:
        head = region.index("finalize_counters() {")
        guard = region.index("    COUNTERS_FINALIZED=1", head)
        close = next(i for i in range(head + 1, len(region)) if region[i] == "}")
        region = region[:guard + 1] + ["    printf 'fired\\n' >> \"$MARKER\""] + region[close:]
    return "\n".join(region)


def _harness_text(marker: Path, *, stub_body: bool, src_file: Path) -> str:
    """`bash` is shadowed so the REAL run_phase reaches a stub instead of the real close phases:
    the phase named HOLD_PHASE sleeps (the kill lands there) and every other returns 0 at once.
    `python3` is pinned to this interpreter, the one that has PyYAML."""
    return f"""set -uo pipefail
FAILED_PHASE=""
MARKER="{marker}"
SCRIPT_DIR="{CORE_SCRIPTS}"
SRC_FILE="{src_file}"
GOAL_ID="{GID}"
SOURCE=world
OUTCOME=deep
ORIGINAL_OUTCOME=deep
OVERRIDE_UNCOMMITTED=""
OVERRIDE_DOMAIN_SUITE=""
TREE_UPDATED=""
TREE_UPDATED_OVERRIDE=""
ARTIFACTS_COUNT=""
ENCODING_SCORE=""
FINDINGS_COUNT=""
NO_RETRIEVAL_APPLICABLE=""
SUMMARY=""
COMMON=(--goal "$GOAL_ID" --source "$SOURCE")

python3() {{ command "{sys.executable}" "$@"; }}
bash() {{
    case "${{1:-}}" in
        */iteration-close.sh)
            shift
            local phase=""
            while [[ $# -gt 0 ]]; do
                case "$1" in --phase) phase="$2"; shift 2 ;; *) shift ;; esac
            done
            echo "$phase" >> "$STUB_LOG"
            [[ "$phase" == "$HOLD_PHASE" ]] && sleep 60
            return 0 ;;
        */wm-read.sh) echo null; return 0 ;;
        *) command bash "$@" ;;
    esac
}}

{_real_region(stub_body=stub_body)}
printf 'reached-end\\n' >> "$MARKER"
"""


def _run_killed_close(tmp_path: Path, *, hold_phase: str, stub_body: bool,
                      src_file: Path | None = None, env: dict | None = None):
    """Run the REAL region in its own process group and deliver SIGTERM to the WHOLE group while
    `hold_phase` sleeps, which is what `timeout` and the Bash tool's bound do. Returns
    (returncode, stderr, marker lines)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    marker, stub_log = tmp_path / "fired.log", tmp_path / "phases.log"
    stub_log.write_text("", encoding="utf-8")
    harness = tmp_path / "harness.sh"
    harness.write_text(
        _harness_text(marker, stub_body=stub_body, src_file=src_file or tmp_path / "none.jsonl"),
        encoding="utf-8",
    )
    child_env = dict(os.environ if env is None else env)
    child_env.update({"STUB_LOG": str(stub_log), "HOLD_PHASE": hold_phase})
    proc = subprocess.Popen(
        [BASH_PATH, str(harness)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=child_env, start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 60
        while hold_phase not in stub_log.read_text(encoding="utf-8").split():
            assert proc.poll() is None and time.monotonic() < deadline, (
                f"the harness never reached the held phase {hold_phase!r}: rc={proc.poll()} "
                f"phases={stub_log.read_text(encoding='utf-8')!r}"
            )
            time.sleep(0.05)
        os.killpg(proc.pid, signal.SIGTERM)
        # : the phase name is logged BEFORE the stub forks its
        # `sleep 60`, so the sleeper can join the group AFTER this killpg and
        # miss the signal (measured: 5/30 kills land before the sleeper
        # exists; at timeout the child's wchan is do_wait while the kid sleep
        # is alive in hrtimer_nanosleep). bash then defers its TERM trap until
        # the foreground command completes — a 60s hang that
        # communicate(timeout=60) reports as TimeoutExpired. The sibling shape
        # (child exited rc=143, an orphaned sleeper keeps the pipe write end
        # open) hangs the same way. Re-deliver to the group once the sleeper
        # has had time to appear: a second TERM kills any survivor, bash's
        # wait returns, the trap runs, and the pipes reach EOF.
        time.sleep(0.5)
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        _, err = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
    fired = marker.read_text(encoding="utf-8").split("\n") if marker.exists() else []
    return proc.returncode, err, [l for l in fired if l]


POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="delivers the kill to a POSIX process group")


@POSIX_ONLY
@pytest.mark.parametrize(
    "phase,abort_name,rescued",
    [
        ("verify", "verify", False),
        ("state-update", "state-update", True),
        ("learning-gate", "learning-gate", True),
        ("productivity-check", "productivity", True),
    ],
)
def test_sigterm_during_a_phase_finalizes_the_counters_once(tmp_path, phase, abort_name, rescued):
    """THE DEFECT, run against the real file order (). A kill during state-update,
    learning-gate or productivity must land the counter block exactly once and say so; a kill
    during verify must NOT, because nothing had committed yet (COUNTERS_OWED is set when verify
    lands) and the trap is a repair path, not an unconditional writer. The verify row is the
    control: it shows the harness really exercises the gate rather than always firing."""
    rc, err, fired = _run_killed_close(tmp_path, hold_phase=phase, stub_body=True)
    assert rc == 143, f"expected the TERM exit 143, got {rc}; stderr={err!r}"
    assert f"ABORT during: {abort_name}" in err, f"the kill did not land in the {phase} phase: {err!r}"
    assert "reached-end" not in fired, "the harness ran to completion, so nothing was killed"
    if rescued:
        assert fired.count("fired") == 1, (
            f"a SIGTERM during {phase} ran the counter block {fired.count('fired')} time(s), want 1: "
            "the g-115-8668 rescue is dead for the in-phase window (the definition sits below the "
            f"dispatch). stderr={err!r}"
        )
        assert "ABORT-PATH FINALIZE" in err, f"the rescue ran without its log line: {err!r}"
    else:
        assert fired.count("fired") == 0, "the counters were advanced for a close that never committed"
        assert "ABORT-PATH FINALIZE" not in err


@POSIX_ONLY
def test_a_second_signal_does_not_cut_the_rescue_short(tmp_path, monkeypatch):
    """The stub counter body signals its own shell, so the second TERM lands INSIDE the rescue
    every time. Measured before the fix: the rescue ended there, without its ABORT line, and a
    counter write that had not finished was lost with it (g-378-19548 item 6)."""
    real, stub = _real_region, "    printf 'fired\\n' >> \"$MARKER\""

    def region(*, stub_body):
        text = real(stub_body=stub_body)
        assert text.count(stub) == 1, "the stub body changed shape; this test proves nothing"
        return text.replace(stub, stub + "\n    kill -TERM $$\n    printf 'finished\\n' >> \"$MARKER\"")

    monkeypatch.setattr(sys.modules[__name__], "_real_region", region)
    rc, err, fired = _run_killed_close(tmp_path, hold_phase="learning-gate", stub_body=True)
    assert fired == ["fired", "finished"], f"the second signal ended the rescue: {fired!r}; stderr={err!r}"
    assert "ABORT during: learning-gate" in err, f"the rescue lost its last line: {err!r}"
    assert rc == 143, f"expected the TERM exit 143, got {rc}; stderr={err!r}"


def _pulled_world(tmp: Path, set_at: datetime) -> Path:
    """A recurring goal carrying a LIVE pull_signal; a genuine deep close advances every counter."""
    world = tmp / "world"
    world.mkdir()
    goal = {"id": GID, "title": "Recurring goal", "description": "fixture", "status": "pending",
            "priority": "MEDIUM", "recurring": True, "interval_hours": 4.0,
            "consecutive_routine": 0, "consecutive_deep": 0, "substantive_runs": 4,
            "substantive_hits": 1, "blocked_by": [],
            "pull_signal": {"set_at": set_at.strftime("%Y-%m-%dT%H:%M:%S"), "reason": "pulled forward"},
            "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
            "participants": ["agent"]}
    asp = {"id": "asp-100", "title": "Test", "motivation": "t", "scope": "project",
           "priority": "MEDIUM", "status": "active", "created": "2026-09-25T00:00:00",
           "goals": [goal]}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _goal_in(world: Path) -> dict:
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        for g in json.loads(line).get("goals", []):
            if g["id"] == GID:
                return g
    raise AssertionError("fixture goal vanished from the tmp store")


@POSIX_ONLY
def test_a_pulled_goal_leaves_the_pool_when_its_close_is_killed_during_a_phase(tmp_path):
    """ outcome 2, end to end with the REAL function body and a real daemon write.

    A recurring goal admitted to the pool by a live pull_signal re-enters it, ranked first, if
    the close that ran it does not clear the signal. Here the close is killed during
    productivity, after verify committed. The store must then carry `pull_signal: null` (null,
    never key removal) with every counter advanced once in ONE rewrite, and the selector's own
    liveness predicate -- the one its eligibility gate and its boost both call -- must read the
    signal as not live. The batch test pins this chain for an uninterrupted close; this pins it
    for the interruption, which the definition order used to defeat."""
    from _daemon_fixture import DaemonFixture  # in-process server, imported here to keep collection light

    saved_agent = os.environ.get("MIND_AGENT")
    os.environ.setdefault("MIND_AGENT", "bravo")
    if str(CORE_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(CORE_SCRIPTS))
    try:
        gs = importlib.import_module("goal-selector")
    finally:
        if saved_agent is None:
            os.environ.pop("MIND_AGENT", None)
        else:
            os.environ["MIND_AGENT"] = saved_agent
    cfg = {"enabled": True, "boost": 4.0, "max_age_hours": 24.0}
    now = datetime.now()

    world = _pulled_world(tmp_path, now - timedelta(hours=1))
    assert gs.pull_signal_live_age_hours(_goal_in(world)["pull_signal"], cfg, now) is not None, (
        "the fixture signal must be live before the close, or the test proves nothing"
    )
    meta, agent = tmp_path / "meta", tmp_path / "agent"
    (agent / "session").mkdir(parents=True)
    meta.mkdir()
    with DaemonFixture(world):
        env = dict(os.environ)
        for key in ("BODY_ROLE", "MIND_SID", "RT_PORT_FILE"):
            env.pop(key, None)
        env.update({
            "MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "alpha",
            "MIND_AGENT_DIR": str(agent),
            "BODY_WM_PATH": str(tmp_path / "wm.yaml"),  # guard-3375: nothing may reach a live WM
            "STORAGE_BACKEND": "local",  # guard-955
        })
        rc, err, _ = _run_killed_close(
            tmp_path / "run", hold_phase="productivity-check", stub_body=False,
            src_file=world / "aspirations.jsonl", env=env,
        )

    assert rc == 143, f"expected the TERM exit 143, got {rc}; stderr={err!r}"
    assert "ABORT during: productivity" in err and "ABORT-PATH FINALIZE" in err, (
        f"the kill did not land in productivity or the rescue did not run: {err!r}"
    )
    g = _goal_in(world)
    assert "pull_signal" in g and g["pull_signal"] is None, (
        f"the interrupted close left the pull_signal set: {g.get('pull_signal')!r}; stderr={err!r}"
    )
    assert (g["consecutive_routine"], g["consecutive_deep"], g["substantive_runs"],
            g["substantive_hits"]) == (0, 1, 5, 2), f"counters not advanced exactly once: {g!r}"
    assert g["last_outcome_origin"] == "genuine"
    assert gs.pull_signal_live_age_hours(g["pull_signal"], cfg, now) is None, (
        "the selector still reads the signal as live, so the goal would be admitted again"
    )
    log = world / "changelog.jsonl"
    rewrites = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines() if l.strip()]
    rewrites = [r for r in rewrites if r.get("file") == "aspirations.jsonl"]
    assert len(rewrites) == 1, f"the rescue rewrote the goal store {len(rewrites)} times, want 1"
