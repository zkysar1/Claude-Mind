"""Tests for the Write / Edit / MultiEdit route of bare-bash-authoring-gate.py ().

A world script is not in git, so no commit gate sees it; the route advises, never denies,
on the bare-``"bash"`` argv[0] sites a write under ``$WORLD_PATH/scripts`` adds. It runs
on every matching Write, so the silent paths are pinned as hard as the advising ones.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPTS = Path(__file__).resolve().parents[1]
GATE = SCRIPTS / "bare-bash-authoring-gate.py"
WRAPPER = SCRIPTS / "bare-bash-world-write-gate.sh"
REPO = Path(__file__).resolve().parents[3]

sys.path.insert(0, str(SCRIPTS))
import hook_registry as hr  # noqa: E402

LIST_ARG = 'import subprocess\nsubprocess.run(["bash", "x.sh"])\n'
RESOLVED = 'import subprocess\n_BASH = _resolve_bash()\nsubprocess.run([_BASH, "x.sh"])\n'


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "world"
    (root / "scripts" / "tests").mkdir(parents=True)
    return root


def _run(world, tool, tool_input, cmd=None):
    env = dict(os.environ, MIND_WORLD=str(world))
    return subprocess.run(
        cmd or [sys.executable, str(GATE)],
        input=json.dumps({"tool_name": tool, "tool_input": tool_input}),
        capture_output=True, text=True, cwd=str(REPO), env=env, timeout=120,
    )


def _write(world, rel, content):
    return _run(world, "Write", {"file_path": str(world / rel), "content": content})


def _advice(r):
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip(), "expected an advisory on stdout"
    hso = json.loads(r.stdout)["hookSpecificOutput"]
    assert hso["permissionDecision"] == "allow", "the route advises; it never denies"
    return hso["additionalContext"]


def _silent(r, why):
    assert r.returncode == 0, f"{why}: rc={r.returncode} {r.stderr}"
    assert r.stdout.strip() == "", f"{why}: expected no output, got {r.stdout!r}"


@pytest.mark.parametrize("form,source", [
    ("list-argv", LIST_ARG),
    ("tuple-argv", 'import subprocess\nsubprocess.run(("bash", "x.sh"))\n'),
    ("list-argv", 'import subprocess\nsubprocess.run(["bash", x] + args)\n'),
    ("tuple-argv", 'import subprocess\nsubprocess.run(("bash",) + rest)\n'),
    ("which-argv", 'import shutil, subprocess\nsubprocess.run([shutil.which("bash"), "x.sh"])\n'),
    ("which-argv", 'import shutil, subprocess\nsubprocess.run([shutil.which("bash") or "bash"] + cmd)\n'),
], ids=["list", "tuple", "list-concat", "tuple-concat", "which", "which-or"])
def test_each_shape_is_named_with_the_fix(world, form, source):
    text = _advice(_write(world, "scripts/new_tool.py", source))
    assert f"line 2 [{form}]" in text
    assert "_resolve_bash()" in text and "core/scripts/_runtime_bash.py" in text


def test_a_test_file_under_scripts_tests_is_covered(world):
    assert "[list-argv]" in _advice(_write(world, "scripts/tests/test_new.py", LIST_ARG))


def test_the_resolved_bash_form_is_silent(world):
    _silent(_write(world, "scripts/new_tool.py", RESOLVED), "resolved BASH")


@pytest.mark.parametrize("source", [
    'def test_x():\n    assert argv[:2] == ["bash", "bp"]\n',
    'import subprocess\nraise subprocess.TimeoutExpired(["bash"], 150)\n',
    'import subprocess\nsubprocess.run(SSH + ["bash", "-s"], input=script)\n',
    'import subprocess\nsubprocess.run(["bash", "x.sh"])  # allow-bare-bash: POSIX-only\n',
    'subprocess.run(["bash", "x.sh"]\n',
], ids=["comparison", "exception-cmd", "remote-tail", "marker", "unparseable"])
def test_non_argv_marked_and_unparseable_text_is_silent(world, source):
    _silent(_write(world, "scripts/new_tool.py", source), "nothing to advise")


def test_a_header_marker_declares_a_whole_script_posix_only_but_not_a_test(world):
    source = "#!/usr/bin/env python3\n# allow-bare-bash: POSIX-only tick job\n" + LIST_ARG
    _silent(_write(world, "scripts/tick.py", source), "declared POSIX-only")
    assert "[list-argv]" in _advice(_write(world, "scripts/tests/test_tick.py", source))


def _existing(world):
    path = world / "scripts" / "old.py"
    path.write_text(LIST_ARG + "x = 1\n", encoding="utf-8")
    return path


def test_an_edit_that_adds_no_site_is_silent_over_an_existing_offender(world):
    path = _existing(world)
    r = _run(world, "Edit", {"file_path": str(path), "old_string": "x = 1", "new_string": "x = 2"})
    _silent(r, "the old site is not new")


def test_a_site_that_only_moved_is_not_new(world):
    path = _existing(world)
    r = _run(world, "Edit", {"file_path": str(path), "old_string": "import subprocess\n",
                             "new_string": "import subprocess\n\n\n"})
    _silent(r, "the line moved but is unchanged")


def test_an_edit_names_only_the_site_it_adds(world):
    path = _existing(world)
    r = _run(world, "Edit", {"file_path": str(path), "old_string": "x = 1",
                             "new_string": 'subprocess.run(("bash", "y.sh"))'})
    text = _advice(r)
    assert "[tuple-argv]" in text and "[list-argv]" not in text


def test_multi_edit_is_applied_in_order(world):
    path = _existing(world)
    edits = [{"old_string": "x = 1", "new_string": "y = 1"},
             {"old_string": "y = 1", "new_string": 'subprocess.run(["bash", "z.sh"])'}]
    assert "line 3 [list-argv]" in _advice(_run(world, "MultiEdit", {"file_path": str(path), "edits": edits}))


def test_a_second_copy_of_an_existing_line_is_new(world):
    path = _existing(world)
    r = _run(world, "Edit", {"file_path": str(path), "old_string": "x = 1",
                             "new_string": 'subprocess.run(["bash", "x.sh"])'})
    assert "line 3 [list-argv]" in _advice(r)


@pytest.mark.parametrize("rel", ["notes/x.py", "scripts/x.sh", "scripts.py", "conventions/scripts-x.py"])
def test_outside_world_scripts_is_silent(world, rel):
    _silent(_write(world, rel, LIST_ARG), "not a world script")


def test_a_scripts_dir_outside_the_world_is_silent(world, tmp_path):
    other = tmp_path / "repo" / "scripts" / "x.py"
    _silent(_run(world, "Write", {"file_path": str(other), "content": LIST_ARG}), "another tree's scripts/")


def test_the_wrapper_delivers_the_advisory(world):
    r = _run(world, "Write", {"file_path": str(world / "scripts" / "w.py"), "content": LIST_ARG},
             cmd=[BASH, WRAPPER.as_posix()])
    assert "ADVISORY from bare-bash-authoring-gate" in _advice(r)


# --- the registry: what starts the wrapper, and that its needles cost nothing ------------------

def _entries(tool):
    registry = json.loads((REPO / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))
    return [h for m in registry["hooks"]["PreToolUse"] if m["matcher"] == tool
            for h in m["hooks"] if h["command"].endswith("bare-bash-world-write-gate.sh")]


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
def test_the_wrapper_is_registered_on_each_write_tool(tool):
    (hook,) = _entries(tool)
    assert hook["path_needles"] == ["scripts/.*\\.py$"]


def test_the_needles_start_it_only_where_it_can_act(world):
    """A path the needles leave out is one the gate is silent on (the scripts/ and .py tests above)."""
    needles = _entries("Write")[0]["path_needles"]

    def can_fire(path):
        payload = json.dumps({"tool_name": "Write", "tool_input": {"file_path": path, "content": ""}})
        return hr.can_fire({"path_needles": needles}, payload.encode("utf-8"), tool_name="Write")

    assert can_fire(str(world / "scripts" / "a.py"))
    assert can_fire(str(world / "scripts" / "tests" / "test_a.py"))
    assert can_fire("C:\\\\w\\\\scripts\\\\a.py")
    assert not can_fire(str(world / "scripts" / "a.sh"))
    assert not can_fire(str(world / "notes" / "a.py"))
