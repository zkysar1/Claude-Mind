"""The replay harness takes the live hook's own functions ().

It imports bash-path-resolution-hook.py, which must define them without running.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent


def test_the_harness_loads_the_hooks_functions_without_running_it():
    spec = importlib.util.spec_from_file_location("replay_harness", SCRIPTS / "bash-hook-corpus-replay.py")
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    # : extract_targets now returns (targets, sources).
    assert harness._hook.extract_targets("touch /x/y") == ([("touch", "/x/y")], [])
    assert Path(harness._hook.__file__) == SCRIPTS / "bash-path-resolution-hook.py"
