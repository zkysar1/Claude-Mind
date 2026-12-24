#!/usr/bin/env python3
"""A STORAGE_BACKEND the caller set survives the wrappers that load .env.local ().

get_backend() treats a preset value as authoritative (setdefault). These wrappers
load the file with `set -a`, so without the guard a STORAGE_BACKEND=local test or
hand run reached the shared store (guard-4096). Each wrapper runs from a throwaway
root whose python helpers are stubs that record the environment they were handed,
so no store is touched.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SHELL_DEPS = ("_paths.sh", "_platform.sh", "_python_launcher.sh")
# wrapper -> (the python helpers it runs, arguments that keep the run read-only)
WRAPPERS = {
    "jsonl-hygiene.sh": (("jsonl_hygiene.py",), ("sweep",)),
    "liveness-check.sh": (("liveness_check.py",), ("--agent", "x")),
    "store-hygiene-sweep.sh": (
        ("jsonl_hygiene.py", "store_hygiene_verify.py", "store_hygiene_asp_read.py"),
        ("--no-apply", "--scratch", "scratch"),
    ),
}
STUB = """import json, os
with open(os.environ["PIN_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps([os.environ.get("STORAGE_BACKEND"), os.environ.get("FIXTURE_MARK")]) + "\\n")
print(json.dumps({"reports": []}))
"""


def _fixture_root(tmp_path, wrapper):
    root = tmp_path / "root"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    (root / "world").mkdir()
    (root / "meta").mkdir()
    for name in (wrapper, *SHELL_DEPS):
        shutil.copy2(SCRIPTS_DIR / name, scripts / name)
    for name in WRAPPERS[wrapper][0]:
        (scripts / name).write_text(STUB, encoding="utf-8")
    (root / ".env.local").write_text("STORAGE_BACKEND=own-cloud\nFIXTURE_MARK=from-file\n",
                                     encoding="utf-8", newline="\n")
    return root


@pytest.mark.parametrize("pin, expected", [("local", "local"), ("", ""), (None, "own-cloud")],
                         ids=["pinned-local", "pinned-empty", "no-pin"])
@pytest.mark.parametrize("wrapper", sorted(WRAPPERS))
def test_preset_backend_survives_the_env_file_load(tmp_path, wrapper, pin, expected):
    root = _fixture_root(tmp_path, wrapper)
    env = {k: v for k, v in os.environ.items()
           if k not in ("STORAGE_BACKEND", "FIXTURE_MARK", "MIND_AGENT", "MIND_AGENT_DIR", "MIND_SID")}
    env.update(MIND_WORLD=(root / "world").as_posix(), MIND_META=(root / "meta").as_posix(),
               PIN_LOG=(root / "pin.log").as_posix())
    if pin is not None:
        env["STORAGE_BACKEND"] = pin
    result = subprocess.run([BASH, (root / "core" / "scripts" / wrapper).as_posix(), *WRAPPERS[wrapper][1]],
                            cwd=root, env=env, capture_output=True, text=True, timeout=120,
                            stdin=subprocess.DEVNULL)
    assert result.returncode == 0, (result.stdout[-800:], result.stderr[-800:])
    log = root / "pin.log"
    assert log.exists(), (result.stdout[-800:], result.stderr[-800:])
    seen = {tuple(json.loads(line)) for line in log.read_text(encoding="utf-8").splitlines()}
    # FIXTURE_MARK proves the file was loaded, so the backend value is not a skipped load.
    assert seen == {(expected, "from-file")}, seen
