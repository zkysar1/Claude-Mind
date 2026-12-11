"""test_start_state_writes.py — the /start state writes as one script with
read-back (g-374-2960).

The defect this pins: on 2026-12-04 (DEV env fc5a7cc4) an assistant-mode /start
split the four state writes across three model turns — agent-mode landed 30s
AFTER the first turn ended. The fix folds the writes into
core/scripts/start-state-writes.sh, which this suite exercises through a STUB
scripts dir ($START_SCRIPTS_DIR): every child wrapper is a stub that appends its
invocation to an order log, and the session read-backs are file-backed stubs so
the triple-write, the read-backs, and every loud-failure path are testable
without the live agent store, the daemon, or any real agent.

Stubs live under pytest's tmp_path; STORAGE_BACKEND=local keeps any framework
fixture handling on the local path (guard-881).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "start-state-writes.sh"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare 'bash' argv)

# Wrapper stubs the script may invoke, in the order /start expects them.
# session-mode-get / session-persona-get / session-state-get are file-backed
# read-back stubs; session-mode-set / session-persona-set / session-state-set
# write the same files so a read-back sees the write.
STUB_NAMES = [
    "session-mode-set.sh", "session-mode-get.sh",
    "session-persona-set.sh", "session-persona-get.sh",
    "session-state-set.sh", "session-state-get.sh",
    "runner-claim.sh", "runner-claim-acquire-verdict.sh",
    "team-state-update.sh", "body-manifest.sh",
    "session-signal-clear.sh", "wm-set.sh", "heartbeat-tick.sh",
    "execution-diary.sh",
]

# The exact invocation sequence the autonomous path must produce.
AUTONOMOUS_EXPECTED_ORDER = [
    "session-mode-set.sh", "session-mode-get.sh",
    "runner-claim.sh", "runner-claim-acquire-verdict.sh",
    "team-state-update.sh", "team-state-update.sh",
    "body-manifest.sh", "session-signal-clear.sh",
    "wm-set.sh", "heartbeat-tick.sh",
    "session-state-set.sh", "session-state-get.sh",
    "execution-diary.sh",
]

ASSISTANT_EXPECTED_ORDER = [
    "session-mode-set.sh", "session-mode-get.sh",
    "session-persona-set.sh", "session-persona-get.sh",
]


def _make_stubs(tmp_path: Path) -> tuple[Path, Path]:
    """Build the stub dir + fake project root. Returns (stub_dir, fake_root)."""
    stub = tmp_path / "stubs"
    stub.mkdir()
    fake_root = tmp_path / "root"
    (fake_root / "core" / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, fake_root / "core" / "scripts" / "start-state-writes.sh")
    # The script sources _paths.sh for AGENT_DIR resolution; the fake root needs
    # a copy. On Linux it only sets variables (the shim block is Windows-gated),
    # so copying is side-effect-free.
    shutil.copy(ROOT / "core" / "scripts" / "_paths.sh",
                fake_root / "core" / "scripts" / "_paths.sh")
    order_file = tmp_path / "order.log"

    def stub_script(name: str, body: str) -> None:
        p = stub / name
        p.write_text("#!/usr/bin/env bash\n" + body)
        p.chmod(0o755)

    def readback_stub(get_name: str, set_name: str, value_expr: str) -> None:
        # set: writes agents/$MIND_AGENT/session/<file>; get: prints it.
        stub_script(set_name, f"""
echo "{set_name} $*" >> "$ORDER_FILE"
if [ -f "$AGENT_STATE_FILE" ]; then echo "PREEXISTING" > "$AGENT_STATE_FILE"; fi
echo "{value_expr}" > "$AGENT_STATE_FILE"
""")
        stub_script(get_name, f"""
echo "{get_name} $*" >> "$ORDER_FILE"
cat "$AGENT_STATE_FILE" 2>/dev/null || true
""")

    readback_stub("session-mode-get.sh", "session-mode-set.sh", '"$1"')
    readback_stub("session-persona-get.sh", "session-persona-set.sh", '"$1"')
    readback_stub("session-state-get.sh", "session-state-set.sh", '"$1"')

    simple = {
        "runner-claim.sh": 'echo "runner-claim.sh $*" >> "$ORDER_FILE"',
        "team-state-update.sh": 'echo "team-state-update.sh $*" >> "$ORDER_FILE"',
        "body-manifest.sh": 'echo "body-manifest.sh $*" >> "$ORDER_FILE"',
        "session-signal-clear.sh": 'echo "session-signal-clear.sh $*" >> "$ORDER_FILE"',
        "wm-set.sh": 'cat > /dev/null; echo "wm-set.sh $*" >> "$ORDER_FILE"',
        "heartbeat-tick.sh": 'echo "heartbeat-tick.sh $*" >> "$ORDER_FILE"',
        "execution-diary.sh": 'cat > /dev/null; echo "execution-diary.sh $*" >> "$ORDER_FILE"',
    }
    for name, body in simple.items():
        stub_script(name, body)

    # Verdict stub: the word and the acquire rc come from env; --reducer-only
    # flips refuse->join-as-worker the way the real verdict wrapper does not
    # (the real one refuses only WITH --reducer-only; here we pin forwarding).
    stub_script("runner-claim-acquire-verdict.sh", """
echo "runner-claim-acquire-verdict.sh $*" >> "$ORDER_FILE"
if [ "$FAKE_VERDICT" = "refuse" ] && [ -n "${REDUCER_ONLY:-}" ]; then
    echo join-as-worker; exit 0
fi
echo "$FAKE_VERDICT"
exit 0
""")
    return stub, fake_root, order_file


def _run(stub: Path, fake_root: Path, order_file: Path, args: list[str],
         sid: str = "test-sid-0001", verdict: str = "proceed",
         env_extra: dict | None = None) -> subprocess.CompletedProcess:
    # MIND_AGENT_DIR is the sanctioned agent-dir override seam (_paths.sh:280,
    # ): it pins AGENT_DIR at a tmp dir so the triple-write and every
    # read-back land in the fixture, never the live agents/ store.
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "STORAGE_BACKEND": "local",
        "START_SCRIPTS_DIR": str(stub),
        "ORDER_FILE": str(order_file),
        "MIND_SID": sid,
        "MIND_AGENT_DIR": str(fake_root / "agents" / "fakeagent"),
        "FAKE_VERDICT": verdict,
        "REDUCER_ONLY": "yes" if "--reducer-only" in args else "",
        # Point the session read-back stubs at a per-run state file.
        "AGENT_STATE_FILE": str(fake_root / "fake-agent-state"),
        # The wrappers resolve MIND_AGENT themselves; the script exports it.
    }
    env.update(env_extra or {})
    return subprocess.run(
        [BASH, str(fake_root / "core" / "scripts" / "start-state-writes.sh"), *args],
        capture_output=True, text=True, env=env, cwd=str(fake_root), timeout=120,
    )


def _order(order_file: Path) -> list[str]:
    if not order_file.exists():
        return []
    return [ln.split(" ")[0] for ln in order_file.read_text().splitlines() if ln.strip()]


# ── order ─────────────────────────────────────────────────────────────────────

def test_autonomous_performs_the_four_writes_in_start_order(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "autonomous"])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == AUTONOMOUS_EXPECTED_ORDER
    # The RUNNING flip is the LAST state write before the diary baseline.
    seq = _order(order_file)
    assert seq.index("session-state-set.sh") < seq.index("execution-diary.sh")
    # Heartbeat AFTER acquire, BEFORE the flip ().
    assert seq.index("runner-claim.sh") < seq.index("heartbeat-tick.sh") < seq.index("session-state-set.sh")
    # The acquire carries the agent name.
    assert "runner-claim.sh acquire --agent fakeagent" in order_file.read_text()


def test_assistant_writes_only_mode_and_persona(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "assistant"])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == ASSISTANT_EXPECTED_ORDER
    # Observer-class modes never touch the runner claim or the state flip.
    text = order_file.read_text()
    assert "runner-claim.sh" not in text and "session-state-set.sh" not in text


def test_reader_writes_only_mode_and_persona(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "reader"])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == ASSISTANT_EXPECTED_ORDER


# ── loud failure ──────────────────────────────────────────────────────────────

def test_mode_readback_mismatch_exits_2_and_names_the_step(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    # Sabotage: the mode-set stub writes nothing, so the read-back misses.
    (stub / "session-mode-set.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "autonomous"])
    assert r.returncode == 2
    assert "FAILED: agent-mode" in r.stderr
    # A dropped mode write must NOT cascade into the claim or the flip.
    assert "runner-claim.sh" not in _order(order_file)


def test_persona_readback_mismatch_exits_3(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    (stub / "session-persona-set.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "assistant"])
    assert r.returncode == 3
    assert "FAILED: persona-active" in r.stderr


def test_running_flip_mismatch_exits_6(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    (stub / "session-state-set.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "autonomous"])
    assert r.returncode == 6
    assert "FAILED: agent-state" in r.stderr
    # The flip is the LAST state write and its read-back is refused loudly: the
    # diary baseline must NOT run after a failed flip (the skill halts, /boot
    # must not follow).
    assert "execution-diary.sh" not in _order(order_file)


def test_claim_triplewrite_readback_mismatch_exits_4(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    # Sabotage: the session dir is a read-only FILE, so mkdir -p fails — the
    # triple-write cannot land and the read-back must refuse with code 4 before
    # the acquire runs.
    sess_parent = fake_root / "agents" / "fakeagent"
    sess_parent.mkdir(parents=True)
    (sess_parent / "session").write_text("not-a-dir")
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "autonomous"])
    assert r.returncode == 4
    assert "FAILED: runner-claim" in r.stderr
    assert "runner-claim.sh" not in _order(order_file)  # acquire never ran


# ── verdict branches ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("verdict,expected_rc,needle", [
    ("join-as-worker", 10, "VERDICT=join-as-worker"),
    ("refuse", 11, "VERDICT=refuse"),
    ("halt", 5, "VERDICT=halt"),
    ("nonsense", 5, "unrecognized acquire verdict"),
])
def test_acquire_verdict_branches_stop_before_the_flip(tmp_path, verdict, expected_rc, needle):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file,
             ["--agent", "fakeagent", "--mode", "autonomous"], verdict=verdict)
    assert r.returncode == expected_rc, r.stderr
    assert needle in r.stderr
    # None of these paths writes RUNNING.
    assert "session-state-set.sh" not in _order(order_file)
    # A non-proceed verdict never reaches the fail-open intermediates.
    assert "heartbeat-tick.sh" not in _order(order_file)


def test_reducer_only_flag_is_forwarded_to_the_verdict_script(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file,
             ["--agent", "fakeagent", "--mode", "autonomous", "--reducer-only"],
             verdict="refuse")
    assert r.returncode == 10, r.stderr  # stub maps refuse+--reducer-only -> join-as-worker
    assert "--reducer-only" in order_file.read_text()


# ── usage ─────────────────────────────────────────────────────────────────────

def test_missing_agent_or_mode_is_usage_error(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file, ["--mode", "autonomous"])
    assert r.returncode == 1 and "--agent is required" in r.stderr
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent"])
    assert r.returncode == 1 and "--mode is required" in r.stderr
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "autonomous", "--bogus"])
    assert r.returncode == 1 and "unknown arg" in r.stderr


def test_empty_sid_halts_the_claim_with_code_4(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file,
             ["--agent", "fakeagent", "--mode", "autonomous"], sid="")
    assert r.returncode == 4
    assert "EMPTY_MIND_SID" in r.stderr
    assert "runner-claim.sh" not in _order(order_file)