"""Behavioural tests for the tmux-self-kill gate (guard-1451: subprocess, not import).

The gate runs the way the hook runs it -- a real process, a real JSON payload on
stdin -- because an import-level test cannot see the wrapper, the stdin contract,
or the fail-open path. The predicate cases below also run decide() directly, since
it is pure. g-378-18151: an agent died on 2026-12-11 to a bare `tmux kill-server`
in its own repro command.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import BASH  # noqa: E402
from _tmux_self_kill_predicate import decide  # noqa: E402

GATE = SCRIPT_DIR / "tmux-self-kill-gate.py"
WRAPPER = SCRIPT_DIR / "tmux-self-kill-gate.sh"


def _run(payload, exe=None):
    cmd = [sys.executable, str(GATE)] if exe is None else exe
    return subprocess.run(cmd, input=json.dumps(payload), capture_output=True, text=True)


def _payload(text, tool="Bash"):
    return {"tool_name": tool, "tool_input": {"command": text}}


# The shape that killed the agent, with the harness binary renamed.
INCIDENT = (
    "cd /tmp/plant-repro && rm -f MARKER_RAN; tmux kill-server 2>/dev/null; "
    "script -qec \"env -u SOME_VAR /opt/harness/bin/harness\" /dev/null > run2.out 2>&1 &\n"
    "SPID=$!; sleep 20; ls; tmux ls; kill $SPID; sleep 2; tmux kill-server"
)

DENY = [
    "tmux kill-server",
    INCIDENT,
    "TMUX= tmux kill-server",
    "/usr/bin/tmux kill-ser",
    "tmux -2u kill-server",
    "timeout 5 tmux kill-server || true",
    "tmux ls\ntmux kill-server",
    "echo $(tmux kill-server)",
    "tmux kill-session",
    "tmux kill-session -a -t repro",
    "tmux kill-pane",
    "tmux killw",
    "pkill tmux",
    "killall -9 tmux",
    "pkill -f 'tmux.*'",
    "kill $(pgrep tmux)",
    "pgrep -f tmux | xargs kill",
    "bash -c 'tmux kill-server'",
    "eval tmux kill-server",
]

ALLOW = [
    "tmux -L repro kill-server",
    "tmux -Lrepro kill-server",
    "tmux -S /tmp/repro.sock kill-server",
    "tmux -uL repro kill-server",
    "env -u TMUX tmux -L scratch-1 new-session -d -s a; tmux -L scratch-1 kill-server",
    "tmux kill-session -t repro",
    "tmux kill-window -t repro:0",
    "tmux ls",
    "tmux new-session -d -s work",
    "command -v tmux",
    "apt-get install -y tmux",
    "git grep -n 'tmux kill-server' origin/main",
    "ssh otherhost 'tmux kill-server'",
    "pkill -f 'tmux -L repro'",
    "pgrep -a tmux",
    "tmux kill-se",  # ambiguous prefix: tmux refuses it itself
    "ExecStop=-/usr/bin/tmux kill-server",  # a unit file's own server stop, outside any pane
    "ls -la",
    "",
]


@pytest.mark.parametrize("cmd", DENY)
def test_predicate_denies_an_unnamed_kill(cmd):
    reason = decide(cmd)
    assert reason and reason.startswith("tmux-self-kill:")
    assert "tmux -L" in reason  # the refusal names the safe form


@pytest.mark.parametrize("cmd", ALLOW)
def test_predicate_allows_named_targeted_or_unrelated(cmd):
    assert decide(cmd) is None


def test_predicate_never_raises_and_allows_what_it_cannot_parse():
    assert decide(None) is None
    assert decide(12) is None
    assert decide("echo 'tmux kill-server") is None  # unbalanced quote on the line


def test_override_token_allows_in_the_predicate_too():
    assert decide("tmux kill-server  # TMUX_SELF_KILL_OVERRIDE=my own server") is None


def test_gate_denies_the_incident_shape():
    r = _run(_payload(INCIDENT))
    assert r.returncode == 0
    assert "deny" in r.stdout.lower()
    assert "tmux-self-kill" in r.stdout


def test_wrapper_denies_too():
    """The .sh wrapper is what the dispatcher runs: prove it carries the deny through."""
    r = _run(_payload("tmux kill-server"), exe=[BASH, WRAPPER.as_posix()])
    assert r.returncode == 0
    assert "deny" in r.stdout.lower()


def test_gate_approves_a_named_server():
    r = _run(_payload("tmux -L repro kill-server"))
    assert r.returncode == 0
    assert "deny" not in r.stdout.lower()


def test_gate_never_exits_nonzero_even_on_garbage():
    """Fail-open contract: the gate must never break the calling tool."""
    r = subprocess.run([sys.executable, str(GATE)], input="not json",
                       capture_output=True, text=True)
    assert r.returncode == 0


def test_unrelated_tool_is_approved_untouched():
    r = _run(_payload("tmux kill-server", tool="SomeOtherTool"))
    assert r.returncode == 0
    assert "deny" not in r.stdout.lower()


def test_override_token_bypasses_before_the_predicate_runs():
    """The override short-circuits ahead of decide() in the gate's main()."""
    r = _run(_payload("tmux kill-server TMUX_SELF_KILL_OVERRIDE=teardown"))
    assert r.returncode == 0
    assert "deny" not in r.stdout.lower()


AUDIT = SCRIPT_DIR / "tmux-self-kill-audit.py"


def _audit(*args):
    return subprocess.run([sys.executable, str(AUDIT), *args], capture_output=True, text=True)


def test_audit_reports_the_incident_line_and_fails_under_exit_on_hits(tmp_path):
    bad = tmp_path / "repro.sh"
    bad.write_text("ls\n" + INCIDENT.split("\n")[0] + "\n")
    r = _audit("--exit-on-hits", str(bad))
    assert r.returncode == 1
    assert "repro.sh:2:" in r.stdout and "1 hit(s) across 1 file(s)" in r.stdout


def test_audit_is_clean_on_named_servers_and_unit_files(tmp_path):
    ok = tmp_path / "ok.sh"
    ok.write_text("tmux -L scratch kill-server\nExecStop=-/usr/bin/tmux kill-server\n")
    r = _audit("--exit-on-hits", str(ok))
    assert r.returncode == 0
    assert "0 hit(s) across 1 file(s)" in r.stdout


def test_audit_exits_3_on_a_path_it_could_not_read(tmp_path):
    r = _audit("--exit-on-hits", str(tmp_path / "missing.sh"))
    assert r.returncode == 3
