"""Pin : the state-update RECOVERY retry line must carry THIS call's quality flags.

`_quality_flag_suffix()` (iteration-close.sh:263) builds
" --tree-updated --artifacts-count N --encoding-score X --findings-count N" from the
values already in scope, and the state-update branch of `_print_recovery_instructions`
appends it to every retry line it emits. Without it a caller who passed correct flags
got a retry line at argparse defaults, so the rerun hit the UNMEASURED advisory and the
imp@k hole opened on the DEFAULT path after any failed state-update block.

WHY THE FIXTURE IS A **COMPLETED** GOAL, AND WHY THAT IS THE WHOLE TEST (g-115-7752 (d)).
The suffix carry lives inside `case "$_live" in completed)`, where `_live` is
`_probe_goal_status`. A PENDING goal takes a different branch whose retry line is a
`--phase verify` invocation carrying no suffix by design — so a test built on a pending
fixture passes before AND after breaking `_quality_flag_suffix`: green while pinning
nothing. Measured at fix time; do not "simplify" these fixtures to a pending goal.

THE FIXTURE WORLD IS SYNTHETIC AND THE TEST OWNS IT (g-115-9181; replaces three LIVE goal
ids that the archive evicted, which reddened all 9 parametrised cases from 2026-09-06 and
made each one read a 21 MB aspiration). `iteration-close.sh` is run from a temp tree whose
`core/scripts` is a COPY of the real scripts (never symlinks, guard-2534) EXCEPT two stubs: an
`aspirations-read.sh` that answers for a world queue holding three completed goals, and a
`goal-store-resolve.py` that answers rc 2 (probe unavailable, so the caller keeps its own
empty --source, the case the cheap route needs). The script's own SCRIPT_DIR and
PROJECT_ROOT therefore resolve to the temp tree, its agent is a throwaway `zz-test` whose
dir is empty, and its world and meta paths are empty temp dirs: nothing reaches the live
queue, the live agent's diary or any team-state shard. The production script is NOT
modified; the copy is the code under test, so a mutation proof sabotages a COPY's source
by editing the real file before the fixture copies it.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _runtime_bash import BASH  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]

# Three synthetic completed goals ( verification (d)); the aspiration id is
# derived from the g-<n>- prefix, so all three sit in the one aspiration the stub serves.
FIXTURES = ["g-9901-01", "g-9901-02", "g-9901-03"]
FLAGS = ["--tree-updated", "--artifacts-count", "3", "--encoding-score", "0.9",
         "--findings-count", "2"]
SUFFIX = " --tree-updated --artifacts-count 3 --encoding-score 0.9 --findings-count 2"

_READ_STUB = """#!/bin/bash
# Stub for aspirations-read.sh: the world queue, one aspiration holding the synthetic completed goals.
[[ " $* " == *" --source world "* ]] || exit 1   # the agent's queue holds none: an id in both is two goals
echo '{"id":"asp-9901","goals":[%s]}'
""" % ",".join('{"id":"%s","status":"completed","recurring":false}' % g for g in FIXTURES)
_RESOLVE_STUB = "import sys\nsys.exit(2)\n"


@pytest.fixture(scope="module")
def fixture_tree(tmp_path_factory):
    """A temp project root holding a COPY of core/scripts + core/config and two stubs.

    COPIED, never symlinked (guard-2534, rb-6581): `_paths.sh` derives PROJECT_ROOT with a
    logical cd+pwd, `_paths.py` with Path(__file__).resolve(), so under symlinked scripts
    the bash half addresses the temp root and the Python half the REAL repo, silently,
    and writes land in the live agent dirs.
    """
    root = tmp_path_factory.mktemp("qfc-tree")
    skip = shutil.ignore_patterns("__pycache__", "tests")
    shutil.copytree(SCRIPTS, root / "core" / "scripts", ignore=skip)
    shutil.copytree(REPO / "core" / "config", root / "core" / "config", ignore=skip)
    (root / "core" / "logs").mkdir()
    (root / "core" / "scripts" / "aspirations-read.sh").write_text(_READ_STUB, encoding="utf-8")
    (root / "core" / "scripts" / "goal-store-resolve.py").write_text(_RESOLVE_STUB, encoding="utf-8")
    world, meta = root / "w", root / "m"
    world.mkdir(); meta.mkdir()
    agent = root / "agents" / "zz-test"
    agent.mkdir(parents=True)
    (agent / "local-paths.conf").write_text(
        f"WORLD_PATH={world}\nMETA_PATH={meta}\nAGENT_WRITE_PATH={world}\n", encoding="utf-8")
    return root


def _env():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MIND_", "AGENT_", "WORLD_", "META_"))}
    env.update({"MIND_AGENT": "zz-test", "STORAGE_BACKEND": "local"})
    return env


def test_bash_and_python_resolve_the_same_project_root(fixture_tree):
    """Pins guard-2534: a harness that regressed to symlinks would split the two roots."""
    bash_root = subprocess.run(
        # _platform.sh as production sources it: under Git Bash it turns /tmp/... into the Windows path python sees
        [BASH, "-c", "source core/scripts/_paths.sh >/dev/null 2>&1; source core/scripts/_platform.sh >/dev/null 2>&1; "
         "printf %s \"$PROJECT_ROOT\""],
        capture_output=True, text=True, cwd=fixture_tree.as_posix(), env=_env(), timeout=60).stdout
    py_root = subprocess.run(
        [sys.executable, "-c", "import sys; sys.path.insert(0, 'core/scripts'); "
         "import _paths; print(_paths.PROJECT_ROOT, end='')"],
        capture_output=True, text=True, cwd=fixture_tree.as_posix(), env=_env(), timeout=60).stdout
    assert bash_root and py_root, (bash_root, py_root)
    assert Path(bash_root).resolve() == Path(py_root).resolve() == fixture_tree.resolve()


def _recovery(tree, goal_id, *extra):
    """Fire the trap via the rb-6353 cheap route and return the RECOVERY stderr.

    `--phase state-update --goal <id>` with no --source fails the entry check at rc=2
    AFTER _CURRENT_PHASE is set, so the trap fires having executed nothing. Sub-second,
    mutates nothing, and runs in the synthetic tree (see the module docstring).
    """
    p = subprocess.run([BASH, (tree / "core" / "scripts" / "iteration-close.sh").as_posix(),
                        "--phase", "state-update", "--goal", goal_id, *extra],
                       capture_output=True, text=True, cwd=tree.as_posix(), env=_env(),
                       timeout=120)
    return p.stderr


def _retry_line(stderr):
    for line in stderr.splitlines():
        if line.strip().startswith("Retry:"):
            return line
    return ""


def _require_completed(stderr, goal_id):
    assert "status=completed" in stderr, (
        f"fixture {goal_id} is no longer completed — this test pins the completed branch "
        f"of _print_recovery_instructions and is green-but-empty on any other status. "
        f"Pick another terminal goal id. stderr:\n{stderr}"
    )


@pytest.mark.parametrize("goal_id", FIXTURES)
def test_quality_flags_are_carried_into_the_retry_line(fixture_tree, goal_id):
    """(a) first half — flags passed in must appear on the retry line."""
    stderr = _recovery(fixture_tree, goal_id, *FLAGS)
    _require_completed(stderr, goal_id)
    retry = _retry_line(stderr)
    assert retry, f"no Retry: line emitted\n{stderr}"
    assert retry.endswith(SUFFIX), (
        f"retry line did not carry this call's quality flags (g-115-3480).\n"
        f"expected suffix: {SUFFIX!r}\ngot: {retry!r}"
    )


@pytest.mark.parametrize("goal_id", FIXTURES)
def test_retry_line_is_unchanged_when_no_flags_were_passed(fixture_tree, goal_id):
    """(a) second half — the assertion that catches an OVER-EAGER suffix.

    A suffix builder that emitted defaults instead of empty would pass the test above
    and silently rewrite every flagless caller's retry line. This is the half that
    fails in that case.
    """
    stderr = _recovery(fixture_tree, goal_id)
    _require_completed(stderr, goal_id)
    retry = _retry_line(stderr)
    assert retry.endswith("--outcome deep"), (
        f"a caller who passed NO quality flags must get the pre-fix retry line, "
        f"ending at --outcome; got: {retry!r}"
    )
    for flag in ("--tree-updated", "--artifacts-count", "--encoding-score",
                 "--findings-count"):
        assert flag not in retry, (
            f"over-eager suffix: {flag} appeared on a retry line for a call that "
            f"passed no quality flags. got: {retry!r}"
        )


@pytest.mark.parametrize("goal_id", FIXTURES)
def test_advisory_names_its_recovery_invocation_and_safety_precondition(fixture_tree, goal_id):
    """(b) the advisory must name WHAT to run and WHY it is safe — not merely print.

    Asserting "some advisory printed" would survive the block degrading to a bare
    "state-update failed". The two load-bearing halves are the runnable retry command
    and the statement of what the completed status implies, which is what stops a
    reader reverting a closed goal.
    """
    stderr = _recovery(fixture_tree, goal_id, *FLAGS)
    _require_completed(stderr, goal_id)
    assert f"RECOVERY (rc=2, phase=state-update, goal={goal_id})" in stderr, (
        f"recovery header must name rc, phase and goal\n{stderr}"
    )
    retry = _retry_line(stderr)
    assert "iteration-close.sh --phase state-update" in retry, (
        f"the advisory must name a runnable recovery invocation; got {retry!r}"
    )
    assert "verify succeeded" in stderr, (
        "the advisory must state the safety precondition it inferred from the live "
        f"record (status=completed => verify succeeded), so a reader does not revert a "
        f"closed goal.\n{stderr}"
    )
