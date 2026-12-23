"""graceful-stop-teardown.sh: aspirations-graceful-stop D4.5 to D6.8 in one call.

The script runs in a scratch tree whose callees are stubs that log their argv,
so these tests pin the order, the fail-open contract, the flush-then-release
gate and the RUNNING refusal without a daemon, a store or a git remote. The
last test pins that the skill calls it between D4.1 and D7.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "core" / "scripts"
AGENT = "teardown-fixture"  # off-roster on purpose: check-tests-no-live-agent-wm refuses a fixture that binds a live roster agent
SID = "sid-42"

PATHS_STUB = """\
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
agent_dir() { printf '%s/agents/%s' "$PROJECT_ROOT" "$1"; }
"""
LOGGING_STUB = """\
#!/usr/bin/env bash
echo "{name} $*" >> "$PROJECT_LOG"
{body}
"""
TELEMETRY_STUB = """\
import os
def write_close(**kw):
    with open(os.environ["PROJECT_LOG"], "a") as f:
        f.write("write_close %s %s %s\\n" % (kw["sid"], kw["agent"], kw["mode_at_end"]))
"""
SESSION_FILES = ["running-session-id", "aspirations-compact.json", "context-budget.json",
                 "context-reads.txt", "background-jobs.yaml", "compact-pending",
                 "iteration-checkpoint.json", "loop-active", "stop-loop"]


def _tree(tmp_path, *, state="IDLE", fail=(), flush_rcs=(0,), release_rc=0, sid=True):
    root = tmp_path / "proj"
    sd = root / "core" / "scripts"
    sd.mkdir(parents=True)
    shutil.copy(SCRIPTS / "graceful-stop-teardown.sh", sd)
    shutil.copy(SCRIPTS / "_python_launcher.sh", sd)
    (sd / "_paths.sh").write_text(PATHS_STUB)
    (sd / "_session_telemetry.py").write_text(TELEMETRY_STUB)
    rcs = " ".join(str(r) for r in flush_rcs)
    bodies = {
        "session-state-get.sh": f"echo {state}",
        "owncloud-flush.sh": (f'n=$(grep -c "^owncloud-flush.sh" "$PROJECT_LOG"); set -- {rcs}; '
                              'shift $(( n > $# ? $# - 1 : n - 1 )); exit $1'),
        "runner-claim.sh": f"exit {release_rc}",
    }
    for name in ["session-state-get.sh", "wm-clear-identity.sh", "wm-set.sh",
                 "session-summary-write.sh", "iteration-commit.sh", "iteration-push.sh",
                 "owncloud-flush.sh", "runner-claim.sh"]:
        body = bodies.get(name, "exit 1" if name in fail else "exit 0")
        if name in fail and name not in bodies:
            body = "exit 1"
        (sd / name).write_text(LOGGING_STUB.format(name=name, body=body))
    (sd / "body-manifest.py").write_text(
        "import os, sys\nopen(os.environ['PROJECT_LOG'], 'a').write("
        "'body-manifest.py ' + ' '.join(sys.argv[1:]) + '\\n')\n")
    sess = root / "agents" / AGENT / "session"
    sess.mkdir(parents=True)
    for f in SESSION_FILES:
        (sess / f).write_text("x")
    (sess / "stop-target-mode").write_text("assistant\n")
    if sid:
        (sess / "latest-session-id").write_text(SID + "\n")
    (root / f".active-agent-{SID}").write_text(AGENT)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".gitignore").write_text("*\n")
    return root


def _run(root, *args):
    log = root.parent / "calls.log"
    log.write_text("")
    env = {"PATH": "/usr/bin:/bin", "PROJECT_LOG": str(log), "HOME": str(root.parent)}
    argv = list(args) or ["--agent", AGENT]
    p = subprocess.run([BASH, (root / "core/scripts/graceful-stop-teardown.sh").as_posix(), *argv],
                       capture_output=True, text=True, env=env, cwd=str(root.parent))
    calls = [ln.split(" ", 1)[0] for ln in log.read_text().splitlines()]
    return p, calls, log.read_text()


ORDER = ["session-state-get.sh", "wm-clear-identity.sh", "wm-set.sh",
         "session-summary-write.sh", "body-manifest.py", "write_close",
         "iteration-commit.sh", "iteration-push.sh", "owncloud-flush.sh", "runner-claim.sh"]


def test_runs_every_step_in_the_skill_order(tmp_path):
    root = _tree(tmp_path)
    p, calls, raw = _run(root)
    assert p.returncode == 0, p.stderr
    assert calls == ORDER
    assert f"write_close {SID} {AGENT} assistant" in raw
    assert f"runner-claim.sh release --agent {AGENT}" in raw
    assert "iteration-push.sh --min-commits 0 --max-age-min 0 --fetch-interval-min 0" in raw
    assert "[stop-commit] tree clean after D6.62" in p.stdout


def test_d6_removes_the_runner_files_but_keeps_the_binding_and_target_mode(tmp_path):
    root = _tree(tmp_path)
    _run(root)
    sess = root / "agents" / AGENT / "session"
    assert [f for f in SESSION_FILES if (sess / f).exists()] == []
    assert (root / f".active-agent-{SID}").exists()        # D7.1 deletes it
    assert (sess / "stop-target-mode").exists()            # D7 deletes it


def test_refuses_while_running_and_touches_nothing(tmp_path):
    root = _tree(tmp_path, state="RUNNING")
    p, calls, _ = _run(root)
    assert p.returncode == 2 and "still RUNNING" in p.stderr
    assert calls == ["session-state-get.sh"]
    assert (root / "agents" / AGENT / "session" / "loop-active").exists()


def test_a_failing_step_never_stops_the_rest(tmp_path):
    root = _tree(tmp_path, fail={"wm-clear-identity.sh", "wm-set.sh", "session-summary-write.sh",
                                 "iteration-commit.sh", "iteration-push.sh"})
    p, calls, _ = _run(root)
    assert p.returncode == 0
    assert calls == ORDER


def test_flush_failing_twice_skips_the_release(tmp_path):
    root = _tree(tmp_path, flush_rcs=(3, 3))
    p, calls, _ = _run(root)
    assert p.returncode == 0
    assert calls[-2:] == ["owncloud-flush.sh", "owncloud-flush.sh"]
    assert "runner-claim.sh" not in calls
    assert "SKIPPING runner-claim release" in p.stderr


def test_flush_retried_once_then_released(tmp_path):
    root = _tree(tmp_path, flush_rcs=(3, 0))
    p, calls, _ = _run(root)
    assert calls[-3:] == ["owncloud-flush.sh", "owncloud-flush.sh", "runner-claim.sh"]
    assert "retrying once" in p.stderr


def test_unconfirmed_release_leaves_a_durable_note(tmp_path):
    root = _tree(tmp_path, release_rc=5)
    p, _, _ = _run(root)
    assert p.returncode == 0 and "UNCONFIRMED" in p.stderr
    note = root / "agents" / AGENT / "session" / "runner-release-warning"
    assert "g-328-31" in note.read_text()


def test_no_session_id_skips_only_the_sid_steps(tmp_path):
    root = _tree(tmp_path, sid=False)
    _, calls, _ = _run(root)
    assert calls == [c for c in ORDER
                     if c not in ("session-summary-write.sh", "body-manifest.py", "write_close")]


def test_usage_errors_exit_2(tmp_path):
    root = _tree(tmp_path)
    assert _run(root, "--bogus")[0].returncode == 2
    assert _run(root, "--agent")[0].returncode == 2


def test_the_skill_calls_it_between_d41_and_d7():
    skill = (REPO / ".claude/skills/aspirations-graceful-stop/SKILL.md").read_text(encoding="utf-8")
    call = [ln for ln in skill.splitlines()
            if ln.startswith("Bash:") and "graceful-stop-teardown.sh --agent <agent>" in ln]
    assert len(call) == 1, call
    pos = skill.index(call[0])
    assert skill.index("stop-handoff-check.sh --step D4.1") < pos < skill.index("# D7: Apply post-stop mode")
    # The steps it replaced are no longer inline in the skill.
    for gone in ("wm-clear-identity.sh", "iteration-commit.sh", "owncloud-flush.sh",
                 "runner-claim.sh release"):
        assert gone not in skill, gone
