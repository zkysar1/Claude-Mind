"""test_iteration_close_run_export.py — pins the `post-verify` slot's run export
(g-306-643).

iteration-close.sh do_verify hands a world's `post-verify` slot the RUN the close
belongs to as the environment variable MIND_GOAL_RUN, computed by
goal-run-number.sh, so a per-run record is keyed `<goal>-r<run>` and a recurring
goal counts every run. The draw seam (retrieve.sh) exports the same integer, and
test_retrieve_commons_hook.py pins that half end to end.

WHY THE BLOCK IS EXTRACTED AND EXECUTED, NOT GREPPED. A full `--phase verify`
close drags in forty gates and a daemon, none of which this contract involves, and
a grep for the variable name passes on a version that computes the number and
forgets to export it. So the test lifts the slot block out of the real script by
its markers and runs those exact bytes under the script's own shell options
(`set -euo pipefail`), inside a function (the block uses `local`), against a stub
helper and a stub slot. If the block is edited into a shape the extractor cannot
find, the test fails loudly rather than skipping.

Pins, each against a control:
  1. completed / blocked closes export the helper's number, and hand the slot the
     same argv it always had (`--goal --status --outcome --source`).
  2. the helper is asked for the CLOSE number, with the close status (the
     bump-or-not distinction lives in the helper; the seam must pass the status)
     and the goal's queue (an agent-queue id can also be a world goal's).
  3. fail-open: a failing helper or a non-numeric answer still invokes the slot,
     with the variable present and EMPTY — never unset, which would leave a stale
     value from the caller's shell in force.
  4. the slot's own failure never fails the close.
  5. controls: a skipped close, and a world with no slot, invoke neither.
"""
from __future__ import annotations

import os
import subprocess
import textwrap
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
CLOSE = SCRIPTS / "iteration-close.sh"
BASH = os.environ.get("BASH") or "bash"

# No goal id in the marker: the seed transform strips goal ids from the script's comments,
# so a marker that carries one matches nothing in a planted deployment.
OPENER = "post-verify executable slot"


def _slot_block() -> str:
    """The `if [[ ... post-verify.sh ... ]]; then ... fi` block, verbatim."""
    lines = CLOSE.read_text(encoding="utf-8").splitlines()
    marks = [i for i, ln in enumerate(lines) if OPENER in ln]
    assert len(marks) == 1, "expected exactly one slot marker, found %d" % len(marks)
    start = next(i for i in range(marks[0], len(lines))
                 if lines[i].startswith('    if [[ ( "$GOAL_STATUS"'))
    end = next(i for i in range(start, len(lines)) if lines[i] == "    fi")
    block = "\n".join(lines[start:end + 1])
    assert "post-verify.sh" in block and "goal-run-number.sh" in block, block
    return block


def _run(tmp_path: Path, *, status: str, helper: str, slot: "str | None",
         slot_rc: int = 0):
    """Run the real block; return (proc, helper_argv_lines, slot_lines)."""
    sdir = tmp_path / "scripts"
    sdir.mkdir()
    world = tmp_path / "world"
    (world / "scripts").mkdir(parents=True)
    helper_log, slot_log = tmp_path / "helper.log", tmp_path / "slot.log"
    (sdir / "goal-run-number.sh").write_text(textwrap.dedent("""\
        #!/usr/bin/env bash
        printf '%s\\n' "$*" >> "$HELPER_LOG"
        __HELPER__
        """).replace("__HELPER__", helper), encoding="utf-8")
    if slot is not None:
        (world / "scripts" / "post-verify.sh").write_text(textwrap.dedent("""\
            #!/usr/bin/env bash
            printf 'argv=%s run=[%s]\\n' "$*" "${MIND_GOAL_RUN-UNSET}" >> "$SLOT_LOG"
            exit __RC__
            """).replace("__RC__", str(slot_rc)), encoding="utf-8")
    driver = textwrap.dedent("""\
        set -euo pipefail
        SCRIPT_DIR="$1"; WORLD_DIR="$2"; GOAL_ID="g-1-1"; GOAL_STATUS="$3"
        OUTCOME="deep"; SOURCE="world"
        f() {
        __BLOCK__
        }
        f
        echo "block-rc=$?"
        """).replace("__BLOCK__", _slot_block())
    env = dict(os.environ, HELPER_LOG=str(helper_log), SLOT_LOG=str(slot_log))
    env.pop("MIND_GOAL_RUN", None)
    proc = subprocess.run([BASH, "-c", driver, "driver", str(sdir), str(world), status],
                          capture_output=True, text=True, timeout=60, env=env)
    read = lambda p: p.read_text(encoding="utf-8").splitlines() if p.exists() else []  # noqa: E731
    return proc, read(helper_log), read(slot_log)


ARGV = "--goal g-1-1 --status {s} --outcome deep --source world"


@pytest.mark.parametrize("status,number", [("completed", "7"), ("blocked", "3")])
def test_the_slot_receives_the_helpers_number_and_its_old_argv(tmp_path, status, number):
    proc, helper, slot = _run(tmp_path, status=status, helper='echo %s' % number, slot="x")
    assert proc.returncode == 0 and "block-rc=0" in proc.stdout, proc.stderr[-600:]
    assert slot == ["argv=%s run=[%s]" % (ARGV.format(s=status), number)], slot
    # 2. the helper is asked for the CLOSE number, with the close status.
    assert helper == ["--goal g-1-1 --at close --status %s --source world" % status], helper


@pytest.mark.parametrize("helper", ["exit 1", "echo not-a-number", "echo 0x1F",
                                    "echo ''", "echo '1 2'"])
def test_a_bad_helper_still_invokes_the_slot_with_an_empty_run(tmp_path, helper):
    proc, _, slot = _run(tmp_path, status="completed", helper=helper, slot="x")
    assert proc.returncode == 0 and "block-rc=0" in proc.stdout, proc.stderr[-600:]
    assert slot == ["argv=%s run=[]" % ARGV.format(s="completed")], (helper, slot)


def test_a_failing_slot_never_fails_the_close(tmp_path):
    proc, _, slot = _run(tmp_path, status="completed", helper="echo 2", slot="x", slot_rc=9)
    assert len(slot) == 1, "the slot did not run; the assertion below would be vacuous"
    assert proc.returncode == 0 and "block-rc=0" in proc.stdout, proc.stderr[-600:]


@pytest.mark.parametrize("status", ["skipped", "expired", "pending"])
def test_control_a_non_executed_close_invokes_nothing(tmp_path, status):
    proc, helper, slot = _run(tmp_path, status=status, helper="echo 2", slot="x")
    assert proc.returncode == 0, proc.stderr[-600:]
    assert slot == [] and helper == [], (status, helper, slot)


def test_control_a_world_without_the_slot_pays_one_stat(tmp_path):
    proc, helper, slot = _run(tmp_path, status="completed", helper="echo 2", slot=None)
    assert proc.returncode == 0 and "block-rc=0" in proc.stdout, proc.stderr[-600:]
    assert slot == [] and helper == [], "no slot means no helper call either"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
