"""Tests for session-telemetry.py / .sh, the one command behind the /start and /stop
session-telemetry writes (LLM-reduction inventory item 345).

Every write goes to a tmp world_dir and every binding/running-session-id read to a tmp
project_root, so nothing here touches live agent state. The wrapper test runs the real
.sh only on paths that write nothing (no session id, bad usage).
"""
import importlib.util
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
SID = "11111111-2222-3333-4444-555555555555"

_spec = importlib.util.spec_from_file_location("session_telemetry_cmd", SCRIPTS / "session-telemetry.py")
cmd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cmd)
st = cmd.telemetry


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("MIND_SID", raising=False)
    st._MACHINE_ID = None
    yield
    st._MACHINE_ID = None


def _record(world, agent="alpha", sid=SID):
    p = world / "telemetry" / "session-records" / agent / f"{sid}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _run(argv, tmp_path, **kw):
    return cmd.run(argv, world_dir=tmp_path / "world", project_root=tmp_path / "root", **kw)


def test_open_then_close_yields_a_completed_user_stop_record(tmp_path):
    assert _run(["open", "--agent", "alpha", "--mode", "assistant", "--sid", SID], tmp_path) == "telemetry: opened"
    rec = _record(tmp_path / "world")
    assert (rec["status"], rec["mode"], rec["started_by"]) == ("active", "assistant", "claude-code")
    assert _run(["close", "--agent", "alpha", "--mode", "reader", "--sid", SID], tmp_path) == "telemetry: closed"
    rec = _record(tmp_path / "world")
    assert (rec["status"], rec["ended_reason"], rec["mode_at_end"]) == ("completed", "user-stop", "reader")
    assert "wp1_missing" not in rec


def test_second_open_does_not_clobber_and_says_so(tmp_path):
    _run(["open", "--agent", "alpha", "--mode", "worker", "--sid", SID], tmp_path)
    out = _run(["open", "--agent", "alpha", "--mode", "assistant", "--sid", SID], tmp_path)
    assert out.startswith("telemetry: not written (a record for this session already exists")
    assert _record(tmp_path / "world")["mode"] == "worker"


def test_close_without_mode_leaves_mode_at_end_null(tmp_path):
    _run(["open", "--agent", "alpha", "--mode", "observer", "--sid", SID], tmp_path)
    _run(["close", "--agent", "alpha", "--sid", SID], tmp_path)
    assert _record(tmp_path / "world")["mode_at_end"] is None


def test_sid_defaults_to_ayoai_sid(tmp_path, monkeypatch):
    monkeypatch.setenv("MIND_SID", SID)
    assert _run(["open", "--agent", "alpha", "--mode", "assistant"], tmp_path) == "telemetry: opened"
    assert _record(tmp_path / "world") is not None


def test_no_session_id_writes_nothing(tmp_path):
    out = _run(["close", "--agent", "alpha"], tmp_path)
    assert out.startswith("telemetry: not written (no session id")
    assert not (tmp_path / "world").exists()


def test_bound_to_another_agent_skips_the_close(tmp_path):
    _run(["open", "--agent", "alpha", "--mode", "assistant", "--sid", SID], tmp_path)
    out = _run(["close", "--agent", "alpha", "--sid", SID, "--only-if-bound-to", "alpha"], tmp_path,
               bound_agent=lambda sid, root: "bravo")
    assert out == "telemetry: skipped (this session is bound to bravo, not alpha)"
    assert _record(tmp_path / "world")["status"] == "active"


@pytest.mark.parametrize("bound", [None, "alpha"])
def test_unreadable_or_matching_binding_closes(tmp_path, bound):
    _run(["open", "--agent", "alpha", "--mode", "assistant", "--sid", SID], tmp_path)
    out = _run(["close", "--agent", "alpha", "--sid", SID, "--only-if-bound-to", "alpha"], tmp_path,
               bound_agent=lambda sid, root: bound)
    assert out == "telemetry: closed"
    assert _record(tmp_path / "world")["status"] == "completed"


def test_binding_is_read_from_the_session_binding_resolver(tmp_path):
    """The default reader resolves a real binding.yaml (the file session-binding-read.sh reads)."""
    adir = tmp_path / "root" / "agents" / "bravo"
    (adir / "sessions" / SID).mkdir(parents=True)
    (adir / "local-paths.conf").write_text("", encoding="utf-8")
    (adir / "sessions" / SID / "binding.yaml").write_text(
        f"session_id: {SID}\nagent: bravo\nmode: assistant\n", encoding="utf-8")
    assert cmd._bound_agent(SID, tmp_path / "root") == "bravo"
    assert cmd._bound_agent(SID, tmp_path / "elsewhere") is None
    out = _run(["close", "--agent", "alpha", "--sid", SID, "--only-if-bound-to", "alpha"], tmp_path)
    assert out.startswith("telemetry: skipped (this session is bound to bravo")


def test_crash_closes_the_running_session(tmp_path):
    state = tmp_path / "root" / "agents" / "alpha" / "session"
    state.mkdir(parents=True)
    (state / "running-session-id").write_text(SID + "\r\n", encoding="utf-8")
    assert _run(["crash", "--agent", "alpha"], tmp_path) == f"telemetry: crashed {SID}"
    rec = _record(tmp_path / "world")
    assert (rec["status"], rec["ended_reason"], rec["goals_completed"]) == ("crashed", "recovery-gate", -1)


@pytest.mark.parametrize("content", [None, "", "  \n"])
def test_crash_with_no_running_session_id_is_a_no_op(tmp_path, content):
    state = tmp_path / "root" / "agents" / "alpha" / "session"
    state.mkdir(parents=True)
    if content is not None:
        (state / "running-session-id").write_text(content, encoding="utf-8")
    assert _run(["crash", "--agent", "alpha"], tmp_path).startswith("telemetry: skipped (no running-session-id")
    assert not (tmp_path / "world").exists()


def test_a_failed_library_write_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "write_close", lambda **kw: None)
    assert _run(["close", "--agent", "alpha", "--sid", SID], tmp_path) == "telemetry: not written (close failed)"


@pytest.mark.parametrize("argv", [[], ["open", "--agent", "a"], ["close", "--sid", SID],
                                  ["crash"], ["close", "--agent", "a", "--reason", "x"]])
def test_bad_usage_exits_2(argv):
    with pytest.raises(SystemExit) as e:
        cmd.main(argv)
    assert e.value.code == 2


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "session-telemetry.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail', 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"', 'cd "$PROJECT_ROOT"',
                 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/session-telemetry.py" "$@"'):
        assert line in text.splitlines(), line
    assert os.access(sh, os.X_OK)
    assert "rt_call" not in text  # keeps it outside the no-python-cli-fallback gate


def test_wrapper_runs_and_reports_instead_of_failing_silently():
    """The failure this command replaces was a launcher that never ran, hidden by
    >/dev/null 2>&1 || true. Through the real wrapper, a call that writes nothing
    (no session id) still runs and prints its line; bad usage is loud."""
    env = {k: v for k, v in os.environ.items() if k != "MIND_SID"}
    ok = subprocess.run([BASH, (SCRIPTS / "session-telemetry.sh").as_posix(), "close", "--agent", "alpha"],
                        capture_output=True, text=True, env=env, timeout=60)
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.strip().startswith("telemetry: not written (no session id")
    bad = subprocess.run([BASH, (SCRIPTS / "session-telemetry.sh").as_posix(), "open"],
                         capture_output=True, text=True, env=env, timeout=60)
    assert bad.returncode == 2 and "usage" in bad.stderr


def _skill_calls():
    calls = []
    for name in ("start", "stop"):
        text = (REPO / ".claude" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        for m in re.finditer(r"bash core/scripts/session-telemetry\.sh ([^`]*)`", text):
            calls.append((name, m.group(1)))
    return calls


def test_every_skill_call_parses():
    """A call the parser rejects exits 2 at the site; pin every skill call to the CLI."""
    calls = _skill_calls()
    assert len(calls) >= 4, calls
    for name, argline in calls:
        argline = re.sub(r"<[a-z-]+>", "x", argline)
        argv = shlex.split(argline.replace('"$MIND_AGENT"', "x"))
        cmd._parser().parse_args(argv)
        assert ">/dev/null" not in argline, f"{name}: the result line must stay visible: {argline}"


def test_the_replaced_sites_call_the_command():
    start = (REPO / ".claude" / "skills" / "start" / "SKILL.md").read_text(encoding="utf-8")
    stop = (REPO / ".claude" / "skills" / "stop" / "SKILL.md").read_text(encoding="utf-8")
    assert 'session-telemetry.sh open --agent "<agent-name>" --mode worker' in start
    assert 'session-telemetry.sh crash --agent "<agent-name>"' in start
    assert 'session-telemetry.sh open --agent "<agent-name>" --mode "<target-mode>"' in start
    assert ('session-telemetry.sh close --agent "$MIND_AGENT" --mode "<target_mode>" '
            '--only-if-bound-to "<agent-name>"') in stop
    # The crash close still runs before manifest-clear deletes running-session-id.
    wp5 = start.index('session-telemetry.sh crash')
    assert wp5 < start.index("session-manifest-clear.sh", wp5)
