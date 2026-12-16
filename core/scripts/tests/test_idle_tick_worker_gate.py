"""idle-tick.sh must print nothing for a worker Body ().

The SessionStart(compact) hook runs idle-tick.sh for every compacted session. The script
reads the working-memory slot blocked_sleep_until through wm-read.sh, and that hook carries
no MIND_SID, so the daemon answers from the AGENT-WIDE working-memory.yaml: the reducer's.
A worker Body that compacted while the reducer held that timer was handed the reducer's
sleep-then-Skill(aspirations) block beside its own worker banner.

The gate keys on the forked sessions/<SID>/working-memory.yaml, the predicate
body_state_path and postcompact-restore use for "non-reducer Body".

Hermetic like test_postcompact_restore_stdin_timeout.py: a tmp PROJECT_ROOT holds VERBATIM
copies of the shell under test and its dependencies. Only two collaborators are stubs:
wm-read.sh (needs a daemon; the stub answers from the agent-wide slot whichever session
asks, as the daemon does when no session header is sent) and sleep-directive.sh (owns the
directive text; the stub prints a marker line).

Empty stdout is the useless assertion on this script, which has five silent exits (no agent,
a stop signal, a null slot, a horizon of 60 s or less, and this gate). So every silent arm
is paired with a control that differs from it in ONE input and PRINTS (rb-8693):

  A+B  one fixture, slot 600 s ahead, only the session id on stdin differs:
       the reducer's prints the IDLE TICK block, the worker Body's prints nothing
  C    the same pair with the session id exported (MIND_AGENT + MIND_SID, no stdin)
  D    the gate neutralised in a copy of the script: the worker prints the block again,
       so the fixture can see the defect and B is not vacuous
  E    agent preset, no session id, a never-EOF stdin: the block prints as before and the
       script does not wait for that stdin (g-115-10615)
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import _paths  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

AGENT = "idletickagent"
REDUCER_SID = "sid-reducer-18040"
WORKER_SID = "sid-worker-18040"
BLOCK_HEAD = "=== IDLE TICK ==="
DIRECTIVE_MARK = "STUB-SLEEP-DIRECTIVE"
# The gate's predicate, quoted from idle-tick.sh. Case D neutralises exactly this text, so a
# refactor that moves it fails here, loudly, instead of leaving D vacuous.
PREDICATE = '"$ROLE_SID")/working-memory.yaml"'
HANG_GUARD_S = 30.0

_COPY = [
    "idle-tick.sh",
    "_paths.sh",
    "_platform.sh",
    "_resolve_agent_from_sid.py",
    "_session_binding.py",
    "_agents.py",
    "_paths.py",
]

pytestmark = pytest.mark.skipif(
    not (os.path.isfile(BASH) or shutil.which(BASH)),
    reason="needs a resolvable bash (checked via the same _bash_helpers.BASH the tests invoke)",
)

_WM_READ_STUB = """#!/usr/bin/env bash
# Stub of the daemon-backed wm-read.sh: the compact hook sends no session header, so the
# daemon answers from the agent-wide working memory whichever session asks. So does this.
cat "$(cd "$(dirname "$0")/../.." && pwd)/stub-blocked-sleep-until"
"""

_DIRECTIVE_STUB = """#!/usr/bin/env bash
printf '%s duration=%s agent=%s\\n' "STUB-SLEEP-DIRECTIVE" "$1" "$2"
"""


@pytest.fixture
def fake_repo(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in _COPY:
        src = CORE_SCRIPTS / name
        if src.exists():
            shutil.copy2(src, scripts / name)
    (scripts / "wm-read.sh").write_text(_WM_READ_STUB, encoding="utf-8")
    (scripts / "sleep-directive.sh").write_text(_DIRECTIVE_STUB, encoding="utf-8")
    # Local naive time, which is how idle-tick.sh reads the slot (fromisoformat().timestamp()).
    ahead = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 600))
    (tmp_path / "stub-blocked-sleep-until").write_text('"%s"\n' % ahead, encoding="utf-8")
    agent_dir = tmp_path / _paths.AGENTS_PARENT_DIR / AGENT
    (agent_dir / "session").mkdir(parents=True)
    world = tmp_path / "w"
    meta = tmp_path / "m"
    world.mkdir()
    meta.mkdir()
    # resolve_binding refuses an agent dir without local-paths.conf, which would make
    # every SID look unbound and the script exit at agent resolution (rb-8693).
    (agent_dir / "local-paths.conf").write_text(
        "WORLD_PATH=%s\nMETA_PATH=%s\n" % (world, meta), encoding="utf-8"
    )
    for sid in (REDUCER_SID, WORKER_SID):
        sdir = agent_dir / _paths.SESSIONS_DIRNAME / sid
        sdir.mkdir(parents=True)
        (sdir / "binding.yaml").write_text(
            "session_id: %s\nagent: %s\nmode: autonomous\n"
            "started_at: '2026-12-10T12:00:00'\nstarted_by: claude-code\n" % (sid, AGENT),
            encoding="utf-8",
        )
    # ONLY a non-reducer Body forks a working memory under its own session dir.
    (agent_dir / _paths.SESSIONS_DIRNAME / WORKER_SID / "working-memory.yaml").write_text(
        "slots:\n  blocked_sleep_until: null\n", encoding="utf-8"
    )
    return tmp_path


def _env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("MIND_") and k != "BODY_ROLE"}
    env.update(extra)
    return env


def _argv(root, script):
    # BASH + .as_posix(), never a bare "bash" / str(Path) (guard-580/581).
    return [BASH, (root / "core" / "scripts" / script).as_posix()]


def _run(root, *, sid=None, script="idle-tick.sh", env_extra=None):
    """Run the script as the compact hook does (payload on stdin) when sid is given, else with stdin at /dev/null."""
    kw = {"input": json.dumps({"session_id": sid})} if sid else {"stdin": subprocess.DEVNULL}
    p = subprocess.run(
        _argv(root, script), capture_output=True, text=True,
        env=_env(**(env_extra or {})), timeout=HANG_GUARD_S, **kw,
    )
    return p.returncode, p.stdout, p.stderr


def _reap(p):
    if p.poll() is None:
        if hasattr(os, "killpg"):
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                p.kill()
        else:
            p.kill()
    for stream in (p.stdin, p.stdout, p.stderr):
        if stream is not None:
            stream.close()
    p.wait()


def test_worker_body_prints_nothing_where_the_reducer_prints_the_block(fake_repo):
    """A+B: one fixture, one slot 600 s ahead, ONE changed input: whose session id is on stdin."""
    rc, out, err = _run(fake_repo, sid=REDUCER_SID)
    assert rc == 0, err
    # The control reaches the print, so the fixture got past agent resolution, the stop
    # checks, the slot read and the horizon test: nothing but the gate can silence the twin.
    assert BLOCK_HEAD in out and DIRECTIVE_MARK in out, (out, err)
    assert "Blocked-sleep timer active" in out, out

    rc, out, err = _run(fake_repo, sid=WORKER_SID)
    assert rc == 0, err
    assert out == "", out


def test_the_gate_also_reads_an_exported_session_id(fake_repo):
    """C: an LLM call carries MIND_AGENT and MIND_SID in its env and nothing on stdin."""
    reducer = _run(fake_repo, env_extra={"MIND_AGENT": AGENT, "MIND_SID": REDUCER_SID})
    assert reducer[0] == 0 and BLOCK_HEAD in reducer[1], reducer
    worker = _run(fake_repo, env_extra={"MIND_AGENT": AGENT, "MIND_SID": WORKER_SID})
    assert worker[0] == 0, worker
    assert worker[1] == "", worker


def test_the_fixture_sees_the_defect_when_the_gate_is_neutralised(fake_repo):
    """D: without the gate the worker Body gets the block, so B above is not a vacuous silence."""
    src = (CORE_SCRIPTS / "idle-tick.sh").read_text(encoding="utf-8")
    assert src.count(PREDICATE) == 1, "the gate predicate moved: update PREDICATE with it"
    mutant = src.replace(PREDICATE, '"$ROLE_SID")/no-forked-wm-here.yaml"')
    (fake_repo / "core" / "scripts" / "idle-tick-mutant.sh").write_text(mutant, encoding="utf-8")
    rc, out, err = _run(fake_repo, sid=WORKER_SID, script="idle-tick-mutant.sh")
    assert rc == 0, err
    assert BLOCK_HEAD in out and DIRECTIVE_MARK in out, (out, err)


def test_unknown_role_prints_as_before_and_never_waits_on_stdin(fake_repo):
    """E: agent preset, no session id anywhere. stdin is a pipe this test never writes and never closes."""
    kw = {"start_new_session": True} if hasattr(os, "killpg") else {}
    p = subprocess.Popen(
        _argv(fake_repo, "idle-tick.sh"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, env=_env(MIND_AGENT=AGENT), **kw,
    )
    try:
        # Finishing at all proves the script did not read the open pipe ().
        p.wait(timeout=HANG_GUARD_S)
        out = p.stdout.read()
        rc = p.returncode
    finally:
        _reap(p)
    assert rc == 0
    assert BLOCK_HEAD in out, out
