"""Body-row write: retry once, read back, then name the exposure ().

THE DEFECT (relay from g-374-2545, evidence extended by g-115-16459).
team-state-in-flight.sh's body-row write was

    team-state-update.sh --field ... --value ... >/dev/null 2>&1 \
        && echo "... body row written ..." \
        || echo "WARN: body row write failed ... (claim unaffected)"

Two defects, measured:
  (a) the writer's OWN stderr was silenced, so a refusal's error + detail
      (e.g. the daemon's 409 `body_row_write_refused`) never surfaced — the
      WARN carried no reason at all (g-115-16459: the real cause of a failed
      write was invisible on every channel);
  (b) "(claim unaffected)" stated a conclusion the write could not support.
      The claim IS unaffected at this call site (fail-open is the contract),
      but the BODY'S fleet visibility is not: an absent `in_flight_bodies`
      row scores `(None, "no_row_for_sid")` = UNANSWERED in the claim gate's
      `_cross_box_body_liveness` (aspirations_write.py), and an unanswered
      probe PERMITS a second Body to claim the same goal.

THE FIX. On write failure: print the rc and retry ONCE (a transient failure —
a stale daemon, a dropped request — is worth one retry), then READ THE ROW
BACK with team-state-read.sh and report the VERIFIED state: "body row
written" only when the readback finds the goal id, otherwise a WARN that
NAMES THE EXPOSURE (another Body of this agent can claim the goal unimpeded;
the claim itself succeeded and is not rolled back). The readback — not the
retry's rc — decides the verdict, because a write can fail AFTER landing
(the g-115-8129 unknown-outcome class).

WHAT IS PINNED HERE is the producer-side contract on a FORCED write failure:
exactly one retry is attempted, the readback runs, and the no-row branch
names the exposure instead of "(claim unaffected)". The seam excludes the
daemon itself (the refusal tests live in
mind_api/tests/test_team_state_write_body_row_refusal.py) and the claim gate
(core/scripts/tests/test_claim_cross_box_body_holder.py et al. pin the
UNANSWERED-permits direction this WARN exists to surface).

The fixture world is a fake CORE_ROOT: the script resolves $CORE_ROOT from
its own location (`PROJECT_ROOT/../..` relative to the script dir), so a COPY
of the script under <fake>/core/scripts/ with a stubbed team-state-update.sh
and team-state-read.sh beside it drives the real control flow against forced
failures without touching the shared daemon or any real store.

Run: STORAGE_BACKEND=local python -m pytest \
       core/scripts/tests/test_team_state_in_flight_row_write_retry.py -q
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))
from _runtime_bash import bash_cmd  # noqa: E402

SCRIPT = CORE_SCRIPTS / "team-state-in-flight.sh"

# The script's non-reducer body-row branch needs these from the environment;
# the values below are the production shape (agent alpha, a per-Body sid).
AGENT = "alpha"
SID = "g11515681testbody0000000000000000"
GOAL = "g-115-15681-test-fixture-goal"


def _mk_world(tmp_path: Path, *, write_attempts_file: Path,
              update_rc: int, update_stderr: str,
              readback_finds_goal: bool) -> Path:
    """Build a fake project root whose core/scripts holds a copy of the real
    script plus stubbed writers/readers, and return the script path."""
    fake = tmp_path / "world"
    (fake / "core" / "scripts").mkdir(parents=True)
    (fake / "agents" / AGENT / "session").mkdir(parents=True)
    shutil.copy(SCRIPT, fake / "core" / "scripts" / "team-state-in-flight.sh")

    # team-state-update.sh stub: counts attempts; first N behave per update_rc,
    # later attempts succeed (so a retry-after-transient lands) unless the
    # readback stub says otherwise.
    update_stub = fake / "core" / "scripts" / "team-state-update.sh"
    update_stub.write_text(f"""#!/usr/bin/env bash
# test stub: attempts file + behaviour injected by the fixture
n=0
[ -f "{write_attempts_file}" ] && n="$(cat "{write_attempts_file}" 2>/dev/null || echo 0)"
n=$((n + 1))
echo "$n" > "{write_attempts_file}"
if [ "$n" -le {update_rc} ]; then
    echo "{update_stderr}" >&2
    exit 1
fi
echo "Updated agent_status.{AGENT}.in_flight_bodies.{SID}"
exit 0
""")

    # team-state-read.sh stub: answers whether the row names the goal.
    read_stub = fake / "core" / "scripts" / "team-state-read.sh"
    if readback_finds_goal:
        read_stub.write_text(f"""#!/usr/bin/env bash
echo '{{"{SID}": {{"goal_id": "{GOAL}", "claimed_at": "2026-12-22T00:00:00"}}}}'
exit 0
""")
    else:
        read_stub.write_text("""#!/usr/bin/env bash
echo '{}'
exit 0
""")

    # _runtime.sh stub: sourced by the script. The fixture's fake CORE_ROOT
    # means _paths.sh (sourced from the REAL core/scripts) never loads, so
    # agent_dir()/agent_state_dir() must come from here: they resolve against
    # the FAKE project root, which is what keeps the residency gate (`-d
    # "$_AGENT_DIR"`) satisfiable while the birth-carrier mkdir and the row
    # write both land inside tmp_path. rt_call/rt_url_encode are the reducer
    # path's minimum, which this fixture never reaches (non-reducer exits 0
    # before it) — provided so a future fall-through fails loudly, not silently.
    (fake / "core" / "scripts" / "_runtime.sh").write_text(
        "#!/usr/bin/env bash\n"
        f"agent_dir() {{ printf '%s/agents/%s' \"{fake.as_posix()}\" \"$1\"; }}\n"
        f"agent_state_dir() {{ printf '%s/agents/%s/session' \"{fake.as_posix()}\" \"$1\"; }}\n"
        "rt_url_encode() { printf '%s' \"$1\"; }\n"
        "rt_call() { return 2; }\n"
        # The script is `set -euo pipefail`: the birth-carrier branch calls
        # rt_judge_provenance unconditionally, and a missing function would
        # kill the script BEFORE the stubbed row write runs. Mirror the real
        # one's observable effect (the harness default is the empty string).
        "rt_judge_provenance() { RT_JUDGE_MODEL=\"${MIND_JUDGE_MODEL:-}\"; "
        "RT_JUDGE_HARNESS=\"\"; export RT_JUDGE_MODEL RT_JUDGE_HARNESS; }\n"
        # rt_python_launcher is sourced by the REAL _runtime.sh from
        # _python_launcher.sh; the stub must provide it too, or the script's
        # `_BODY_VALUE="$(... $(rt_python_launcher) -c ...)"` substitution
        # dies under `set -e` before the body-row block runs.
        "rt_python_launcher() { printf '%s\\n' \"${RT_PY_CMD:-python3}\"; }\n"
    )
    # _argv_strict.sh stub: the real one is pure refusal helpers; copy the real
    # file so the strict-argv loop behaves as in production.
    shutil.copy(CORE_SCRIPTS / "_argv_strict.sh",
                fake / "core" / "scripts" / "_argv_strict.sh")
    return fake / "core" / "scripts" / "team-state-in-flight.sh"


def _run(script: Path, *, write_attempts_file: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["MIND_SID"] = SID
    env["MIND_AGENT"] = AGENT
    env["STORAGE_BACKEND"] = "local"
    return subprocess.run(
        bash_cmd(script.as_posix(), "--agent", AGENT, "--goal-id", GOAL,
                 "--title", "test fixture", "--phase", "4"),
        capture_output=True, text=True, env=env, timeout=60)


def test_forced_failure_retries_then_names_the_exposure(tmp_path):
    """Update always fails, readback finds nothing => one retry attempted,
    and the output NAMES the exposure instead of '(claim unaffected)'."""
    attempts = tmp_path / "attempts"
    script = _mk_world(tmp_path, write_attempts_file=attempts,
                       update_rc=99, update_stderr="409 body_row_write_refused: fixture",
                       readback_finds_goal=False)
    rc = _run(script, write_attempts_file=attempts)

    assert rc.returncode == 0, (
        "the body-row leg is fail-open: the script must still exit 0 on a "
        f"failed visibility write.\nstdout={rc.stdout!r}\nstderr={rc.stderr!r}")
    n = int(attempts.read_text().strip())
    assert n == 2, f"expected exactly one retry (2 attempts), got {n}"
    assert "READ-BACK CONFIRMS NO ROW" in rc.stderr, (
        f"the exposure must be named, got:\n{rc.stderr}")
    assert "EXPOSURE" in rc.stderr
    assert GOAL in rc.stderr, "the WARN must name the goal the fleet is blind to"
    assert "(claim unaffected)" not in rc.stderr.split("READ-BACK")[0].split("WARN: body row write failed")[-1], (
        "the old '(claim unaffected)' summary must not stand as the final "
        f"verdict.\n{rc.stderr}")


def test_failure_then_readback_finds_row_reports_written(tmp_path):
    """Update fails, but the row is actually there (landed-anyway class) =>
    the retry runs, the readback VERIFIES, and the success line prints."""
    attempts = tmp_path / "attempts"
    script = _mk_world(tmp_path, write_attempts_file=attempts,
                       update_rc=1, update_stderr="transient transport failure",
                       readback_finds_goal=True)
    rc = _run(script, write_attempts_file=attempts)

    assert rc.returncode == 0
    assert int(attempts.read_text().strip()) == 2
    assert "body row written" in rc.stderr
    assert "READ-BACK CONFIRMS NO ROW" not in rc.stderr


def test_no_old_bare_claim_unaffected_summary_remains():
    """Structural pin: the row-write WARN no longer ends with the bare
    '(claim unaffected)' conclusion (the birth-carrier and mkdir WARNs keep
    their own wording — they describe OTHER legs and are not re-pinned here).
    """
    src = SCRIPT.read_text(encoding="utf-8")
    anchor = 'WARN: body row write failed for ${AGENT}/${MIND_SID}'
    lines = [ln for ln in src.splitlines() if anchor in ln and not ln.lstrip().startswith("#")]
    assert len(lines) == 1, f"expected exactly 1 row-write WARN line, got {len(lines)}"
    assert "(claim unaffected)" not in lines[0], (
        "the row-write WARN must not carry the '(claim unaffected)' summary "
        "anymore (g-115-15681): the verified state replaces it.\n" + lines[0])
    assert "READ-BACK CONFIRMS NO ROW" in lines[0] and "EXPOSURE" in lines[0]


def test_readback_probe_never_matches_empty_goal_id():
    """The sentinel guard: an empty GOAL_ID must not turn the readback into
    `grep -qF ""` (which matches ANY row and fakes 'landed')."""
    src = SCRIPT.read_text(encoding="utf-8")
    assert "__G115_15681_NO_GOAL_ID_SENTINEL__" in src, (
        "the empty-GOAL_ID sentinel guard is missing from the readback probe")