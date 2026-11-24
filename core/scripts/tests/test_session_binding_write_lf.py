"""session-binding-write.py writes LF on every OS, so the reader's bash fast path answers its file ().

session-binding-read.sh answers its default form in bash when binding.yaml is the writer's own flat file, byte for
byte (g-115-12620; test_session_binding_read_fast_path.py pins that rule and sends a CRLF file to the resolver). The
writer used Path.write_text in text mode, which writes CRLF on Windows, so on a Windows box the fast path never
answered: every call paid the python resolver, and with MSYS_NO_PATHCONV=1 inherited the resolver could not open its
/c/ script path, so the call printed nothing (guard-727).

Two checks, each red on Windows before the fix:

  * BYTES. The file write_binding produces holds no CR byte.
  * MECHANISM, end to end. A staged tree holds session-binding-read.sh and _python_launcher.sh but NOT
    _session_binding.py, so the resolver cannot answer: `--field agent` (always the resolver's) must fail there, as the
    control. The default form must still print the agent, which only the bash fast path can do. It runs with and
    without MSYS_NO_PATHCONV=1 in the environment.

On Linux both checks passed before the fix as well (text mode writes LF there); their teeth are on Windows.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
SID = "e0f48769-9201-4752-afdb-9185ea625aa1"


def _load_writer():
    spec = importlib.util.spec_from_file_location("session_binding_write", CORE_SCRIPTS / "session-binding-write.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


WRITER = _load_writer()


def _tree(tmp_path: Path) -> Path:
    """A project root with the reader and its launcher (no resolver) and one agent the writer can bind."""
    root = tmp_path / "root"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("session-binding-read.sh", "_python_launcher.sh"):
        shutil.copy(CORE_SCRIPTS / name, scripts / name)
    agent = root / "agents" / "alpha"
    agent.mkdir(parents=True)
    (agent / "local-paths.conf").write_bytes(b"WORLD_PATH=/w\nMETA_PATH=/m\n")
    return root


def test_the_writer_emits_lf_on_every_os(tmp_path):
    root = _tree(tmp_path)
    data = Path(WRITER.write_binding(SID, "alpha", "assistant", project_root=root)).read_bytes()
    crs = data.count(b"\r")
    assert crs == 0, f"binding.yaml carries {crs} CR byte(s): {data!r}"
    assert data.startswith(f"session_id: {SID}\nagent: alpha\nmode: assistant\n".encode("utf-8")), data


def _hook_env(pathconv: bool) -> dict:
    """The caller's environment without MIND_* and CLAUDE* (the agent must come from the binding), with or without
    the MSYS switch _platform.sh exports."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "CLAUDE"))}
    env.pop("MSYS_NO_PATHCONV", None)
    if pathconv:
        env["MSYS_NO_PATHCONV"] = "1"
    return env


def _read(root: Path, *args: str, env: dict) -> tuple[str, int]:
    p = subprocess.run([BASH, (root / "core" / "scripts" / "session-binding-read.sh").as_posix(), SID, *args],
                       env=env, cwd=str(root), capture_output=True, text=True, timeout=60)
    return p.stdout, p.returncode


@pytest.mark.parametrize("pathconv", [False, True], ids=["plain", "msys-no-pathconv"])
def test_the_reader_answers_the_writers_file_without_the_resolver(tmp_path, pathconv):
    root = _tree(tmp_path)
    WRITER.write_binding(SID, "alpha", "assistant", project_root=root)
    env = _hook_env(pathconv)
    assert _read(root, "--field", "agent", env=env) == ("", 1), (
        "control: with _session_binding.py absent the resolver must fail, or the next check proves nothing")
    assert _read(root, env=env) == ("alpha\n", 0), "the bash fast path did not answer the writer's own file"
