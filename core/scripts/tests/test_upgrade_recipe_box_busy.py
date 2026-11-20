"""Upgrade recipes ask the BOX question, not only agent-state (, unit 2).

A worker Body never writes agent-state, so a recipe pre-check that loops over agent-state alone
reads IDLE on a box whose only Body is a worker. Each recipe now also sources
core/config/upgrade-recipes/_box-busy-gate.sh and refuses unless box-busy.sh printed a NONE_SEEN
verdict AND exited 1.

Hermetic: every run is staged in tmp_path (recipe + gate + the real _paths.sh copied under a fake
repo root, with a STUB core/scripts/box-busy.sh), so the live box's carriers are never read and a
refusal exits before any recipe step runs. The proceed case is tested on the gate function alone,
because past the gate a recipe snapshots or rewrites the staged tree.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

REPO = Path(__file__).resolve().parents[3]
RECIPES = REPO / "core" / "config" / "upgrade-recipes"
GATE = RECIPES / "_box-busy-gate.sh"
PATHS_SH = REPO / "core" / "scripts" / "_paths.sh"
RECIPE_NAMES = [
    "_template.sh",
    "v1.0.0-n3-mind-prefix.sh",
    "v1.0.0-n3-mind-prefix-rollback.sh",
    "v2.0.0-n4-aws-resource-names.sh",
    "v2.0.0-n4-aws-resource-names-rollback.sh",
]
REFUSAL = "box-busy.sh did not report NONE_SEEN"

# probe answer = (stdout, exit code)
BUSY = ("BOX stage (this box): BUSY - 1 live Body\n", 0)
UNKNOWN = ("BOX stage (this box): UNKNOWN\n", 2)
NONE_SEEN = ("BOX stage (this box): NONE_SEEN\n", 1)
NONE_SEEN_WRONG_RC = ("BOX stage (this box): NONE_SEEN\n", 0)
BUSY_WRONG_RC = ("BOX stage (this box): BUSY - 1 live Body\n", 1)
NO_OUTPUT = ("", 1)
ERROR_RC = ("BOX stage (this box): NONE_SEEN\n", 7)


def _stage(tmp_path, answer):
    root = tmp_path / "stage"
    (root / "core" / "scripts").mkdir(parents=True)
    (root / "core" / "config" / "upgrade-recipes").mkdir(parents=True)
    (root / "agents").mkdir()
    (root / "mind_api" / "src").mkdir(parents=True)
    (root / "mind_api" / "src" / "__init__.py").write_text('__version__ = "<previous-version>"\n')
    (root / ".env.local").write_text("ENVIRONMENT_ID=stage\n")
    shutil.copy(PATHS_SH, root / "core" / "scripts" / "_paths.sh")
    shutil.copy(GATE, root / "core" / "config" / "upgrade-recipes" / GATE.name)
    for name in RECIPE_NAMES:
        shutil.copy(RECIPES / name, root / "core" / "config" / "upgrade-recipes" / name)
    out, rc = answer
    stub = root / "core" / "scripts" / "box-busy.sh"
    stub.write_text("#!/usr/bin/env bash\nprintf '%s' " + repr(out) + "\nexit " + str(rc) + "\n")
    stub.chmod(0o755)
    return root


def _env(root):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "N4_", "WORLD", "META"))}
    env.update(
        STORAGE_BACKEND="local",
        N4_OLD_BUCKET="old-b", N4_NEW_BUCKET="new-b", N4_OLD_LOCKS="old-l", N4_NEW_LOCKS="new-l",
        N4_OLD_SESSIONS="old-s", N4_NEW_SESSIONS="new-s", N4_OLD_ASPIRATIONS="old-a",
    )
    return env


def _run_recipe(root, name):
    return subprocess.run(
        [BASH, (root / "core" / "config" / "upgrade-recipes" / name).as_posix()],
        capture_output=True, text=True, env=_env(root), cwd=str(root), timeout=60,
    )


def _run_gate(root):
    script = (
        'PROJECT_ROOT="%s"; source "%s"; box_busy_gate "testing"; echo GATE_PASSED'
        % (root.as_posix(), (root / "core" / "config" / "upgrade-recipes" / GATE.name).as_posix())
    )
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True, env=_env(root), timeout=60)


def _refused(res):
    return res.returncode == 1 and REFUSAL in res.stderr


@pytest.mark.parametrize("name", RECIPE_NAMES)
@pytest.mark.parametrize("answer", [BUSY, UNKNOWN], ids=["busy", "unknown"])
def test_recipe_refuses_when_probe_says_busy_or_unknown(tmp_path, name, answer):
    res = _run_recipe(_stage(tmp_path, answer), name)
    assert _refused(res), (name, res.returncode, res.stderr[-400:])


@pytest.mark.parametrize("name", RECIPE_NAMES)
def test_recipe_gate_sits_after_the_state_loop_and_before_the_steps(name):
    text = (RECIPES / name).read_text()
    assert "box_busy_gate" in text, name
    assert text.index("agent-state") < text.index("box_busy_gate"), name


def test_gate_proceeds_only_on_none_seen_with_exit_one(tmp_path):
    res = _run_gate(_stage(tmp_path, NONE_SEEN))
    assert res.returncode == 0 and "GATE_PASSED" in res.stdout, res.stderr


@pytest.mark.parametrize(
    "answer",
    [BUSY, UNKNOWN, NONE_SEEN_WRONG_RC, BUSY_WRONG_RC, NO_OUTPUT, ERROR_RC],
    ids=["busy", "unknown", "none-seen-exit0", "busy-exit1", "no-output", "exit7"],
)
def test_gate_refuses_everything_else(tmp_path, answer):
    res = _run_gate(_stage(tmp_path, answer))
    assert _refused(res) and "GATE_PASSED" not in res.stdout, (res.returncode, res.stderr)


def test_gate_refuses_when_the_probe_is_missing(tmp_path):
    root = _stage(tmp_path, NONE_SEEN)
    (root / "core" / "scripts" / "box-busy.sh").unlink()
    res = _run_gate(root)
    assert _refused(res) and "GATE_PASSED" not in res.stdout, res.stderr
