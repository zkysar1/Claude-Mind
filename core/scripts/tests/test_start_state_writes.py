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

import json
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
    # --open / --tidy only (item 341): the daemon start, the continuity pull,
    # and _session_telemetry.py (the telemetry open is imported from the stub dir).
    "mind-api-start.sh", "owncloud-pull.sh",
    # reader/assistant only: the home-files line of a Mind with a body ().
    "body-manners.sh",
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
    "body-manners.sh",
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
    # --open resolves its python launcher from here (python3 on Linux).
    shutil.copy(ROOT / "core" / "scripts" / "_python_launcher.sh",
                fake_root / "core" / "scripts" / "_python_launcher.sh")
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
        "mind-api-start.sh": 'echo "mind-api-start.sh $*" >> "$ORDER_FILE"',
        "owncloud-pull.sh": 'echo "owncloud-pull.sh $*" >> "$ORDER_FILE"',
        "body-manners.sh": 'echo "body-manners.sh $*" >> "$ORDER_FILE"; echo "HOME-FILES-LINE"',
    }
    for name, body in simple.items():
        stub_script(name, body)
    # The telemetry open's module, imported by --open from $START_SCRIPTS_DIR.
    (stub / "_session_telemetry.py").write_text(
        "import os\n"
        "def write_open(sid, agent, mode, started_by):\n"
        "    with open(os.environ['ORDER_FILE'], 'a') as f:\n"
        "        f.write(f'telemetry write_open sid={sid} agent={agent} mode={mode} started_by={started_by}\\n')\n"
    )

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


@pytest.mark.parametrize("mode", ["assistant", "reader"])
def test_an_observer_start_prints_the_home_files_line(tmp_path, mode):
    # A chat with a home's Mind starts on this path and never runs start-handoff.sh ().
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", mode])
    assert r.returncode == 0, r.stderr
    assert "body-manners.sh home-files" in order_file.read_text().splitlines()
    assert "HOME-FILES-LINE" in r.stdout


def test_reader_writes_only_mode_and_persona(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "reader"])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == ASSISTANT_EXPECTED_ORDER


# ── the mode asked for decides () ─────────────────────────────────

def _served_transcript(fake_root: Path, *typed: str, sid: str = "test-sid-0001") -> Path:
    """The served session's transcript, where the harness keeps it: a typed command per row."""
    shutil.copy(ROOT / "core" / "scripts" / "start_unbound_hold.py",
                fake_root / "core" / "scripts" / "start_unbound_hold.py")
    path = fake_root / ".zakcode" / "transcripts" / f"{sid}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(
        {"type": "user", "timestamp": "2026-12-24T23:43:23Z", "message": {"role": "user", "content": [
            {"type": "text", "text": "<command-message>start is running</command-message>\n"
             f"<command-name>/start</command-name>\n<command-args>{args}</command-args>\n\n# /start"}]}}) + "\n"
        for args in typed))
    return path


@pytest.mark.parametrize("mode", ["reader", "assistant"])
def test_a_bare_start_does_not_finish_in_another_mode(tmp_path, mode):
    """The Start recorded on 2026-12-24: no mode file, a bare /start, finished with --mode reader."""
    stub, fake_root, order_file = _make_stubs(tmp_path)
    _served_transcript(fake_root, "fakeagent")
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", mode, "--open", "--tidy"])
    assert r.returncode == 7, r.stderr
    assert "asked for 'autonomous'" in r.stderr
    assert "run this script with --mode autonomous" in r.stderr
    assert _order(order_file) == []
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "autonomous"])
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("name,wrong", [
    ("page-reader", "reader"), ("grove", "reader"), ("pearl-verifier", "assistant")])
def test_the_three_starts_that_stumbled(tmp_path, name, wrong):
    """The first starts of 2026-12-27, a name that holds a mode's word among them: the command decides."""
    stub, fake_root, order_file = _make_stubs(tmp_path)
    _served_transcript(fake_root, name)
    r = _run(stub, fake_root, order_file, ["--agent", name, "--mode", wrong])
    assert r.returncode == 7 and "asked for 'autonomous'" in r.stderr
    assert _order(order_file) == []
    r = _run(stub, fake_root, order_file, ["--agent", name, "--mode", "autonomous"])
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("mode", ["reader", "assistant"])
def test_a_mode_a_person_typed_is_kept(tmp_path, mode):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    _served_transcript(fake_root, "fakeagent", f"fakeagent --mode {mode}")
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", mode])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == ASSISTANT_EXPECTED_ORDER


def test_a_start_for_another_agent_decides_nothing_here(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    _served_transcript(fake_root, "otheragent")
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "reader"])
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("transcript", ["other session", "garbage", "not text", "no start", "unreadable", "no helper"])
def test_a_transcript_that_tells_nothing_refuses_nothing(tmp_path, transcript):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    sid = "another-sid" if transcript == "other session" else "test-sid-0001"
    path = _served_transcript(fake_root, "fakeagent", sid=sid)
    if transcript == "garbage":
        path.write_text("{not json\n[1, 2]\n")
    elif transcript == "not text":
        path.write_bytes(b"\xff\xfe\x00\n")
    elif transcript == "no start":
        path.write_text("")
    elif transcript == "unreadable":
        path.unlink()
        path.mkdir()  # reads as readable, and cannot be read as a file
    elif transcript == "no helper":
        (fake_root / "core" / "scripts" / "start_unbound_hold.py").unlink()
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

# ── --open / --tidy (LLM-reduction item 341) ──────────────────────────────────
# The /start IDLE branch's fixed calls around Step 2 (body manifest, telemetry
# open, the two stop-signal clears, the continuity pull, and for reader/assistant
# the daemon start and the session_start seed) run inside the script behind two
# opt-in flags. Without the flags the order above is unchanged.

OPEN_PREFIX_OBSERVER = ["mind-api-start.sh", "body-manifest.sh", "telemetry"]
TIDY_OBSERVER = ["session-signal-clear.sh", "session-signal-clear.sh",
                 "owncloud-pull.sh", "wm-set.sh"]
TIDY_AUTONOMOUS = ["session-signal-clear.sh", "session-signal-clear.sh",
                   "owncloud-pull.sh"]


def _lines(order_file: Path) -> list[str]:
    return order_file.read_text().splitlines() if order_file.exists() else []


@pytest.mark.parametrize("mode", ["assistant", "reader"])
def test_open_runs_daemon_manifest_and_telemetry_before_write_1(tmp_path, mode):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", mode, "--open"])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == OPEN_PREFIX_OBSERVER + ASSISTANT_EXPECTED_ORDER
    lines = _lines(order_file)
    assert lines[1] == "body-manifest.sh write --sid test-sid-0001 --agent fakeagent --role observer"
    assert lines[2] == (f"telemetry write_open sid=test-sid-0001 agent=fakeagent "
                        f"mode={mode} started_by=claude-code")
    for step in ("daemon", "observer body-manifest", "telemetry"):
        assert f"open: {step} ok" in r.stdout


def test_open_autonomous_writes_no_observer_manifest(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "autonomous", "--open"])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == ["mind-api-start.sh", "telemetry"] + AUTONOMOUS_EXPECTED_ORDER
    manifests = [ln for ln in _lines(order_file) if ln.startswith("body-manifest.sh")]
    assert manifests == ["body-manifest.sh write --sid test-sid-0001 --agent fakeagent --role reducer"]
    assert "mode=autonomous" in _lines(order_file)[1]


@pytest.mark.parametrize("mode", ["assistant", "reader"])
def test_tidy_clears_pulls_and_seeds_after_the_observer_writes(tmp_path, mode):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", mode, "--tidy"])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == ASSISTANT_EXPECTED_ORDER + TIDY_OBSERVER
    assert _lines(order_file)[len(ASSISTANT_EXPECTED_ORDER):] == [
        "session-signal-clear.sh stop-requested",
        "session-signal-clear.sh stop-loop",
        "owncloud-pull.sh --agent fakeagent",
        "wm-set.sh session_start",
    ]


def test_tidy_autonomous_clears_after_the_running_flip_and_does_not_reseed(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "autonomous", "--tidy"])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == AUTONOMOUS_EXPECTED_ORDER + TIDY_AUTONOMOUS
    lines = _lines(order_file)
    flip = lines.index("session-state-set.sh RUNNING")
    assert lines.index("session-signal-clear.sh stop-requested") > flip
    assert lines.index("session-signal-clear.sh stop-requested") < lines.index("session-signal-clear.sh stop-loop")
    # The script's own intermediate seed is the only one.
    assert sum(ln.startswith("wm-set.sh session_start") for ln in lines) == 1


def test_open_and_tidy_together_wrap_the_writes(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file,
             ["--agent", "fakeagent", "--mode", "assistant", "--open", "--tidy"])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == OPEN_PREFIX_OBSERVER + ASSISTANT_EXPECTED_ORDER + TIDY_OBSERVER


def test_failed_open_and_tidy_steps_never_change_the_exit_code(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    for name in ("mind-api-start.sh", "body-manifest.sh", "owncloud-pull.sh"):
        (stub / name).write_text(f'#!/usr/bin/env bash\necho "{name} $*" >> "$ORDER_FILE"\nexit 1\n')
    # A clear the live-stop guard refuses exits 1; the refusal must not stop the rest.
    (stub / "session-signal-clear.sh").write_text(
        '#!/usr/bin/env bash\necho "session-signal-clear.sh $*" >> "$ORDER_FILE"\n'
        '[ "$1" = stop-requested ] && { echo REJECTED >&2; exit 1; }\nexit 0\n')
    (stub / "_session_telemetry.py").write_text("raise ImportError('no telemetry here')\n")
    r = _run(stub, fake_root, order_file,
             ["--agent", "fakeagent", "--mode", "assistant", "--open", "--tidy"])
    assert r.returncode == 0, r.stderr
    assert _order(order_file) == ["mind-api-start.sh", "body-manifest.sh"] + ASSISTANT_EXPECTED_ORDER + TIDY_OBSERVER
    for line in ("open: daemon failed (rc=1", "open: observer body-manifest failed (rc=1",
                 "open: telemetry failed (rc=1", "tidy: clear stop-requested failed (rc=1",
                 "tidy: pull failed (rc=1", "[owncloud-pull] WARN: continuity pull returned non-zero"):
        assert line in r.stderr, line
    assert "tidy: clear stop-loop ok" in r.stdout
    assert "tidy: session_start seed ok" in r.stdout


@pytest.mark.parametrize("verdict,expected_rc", [("join-as-worker", 10), ("refuse", 11), ("halt", 5)])
def test_tidy_does_not_run_when_the_writes_stop_early(tmp_path, verdict, expected_rc):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    r = _run(stub, fake_root, order_file,
             ["--agent", "fakeagent", "--mode", "autonomous", "--tidy"], verdict=verdict)
    assert r.returncode == expected_rc, r.stderr
    seq = _order(order_file)
    assert "owncloud-pull.sh" not in seq and "session-signal-clear.sh" not in seq


def test_tidy_does_not_run_after_a_failed_write(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    (stub / "session-persona-set.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", "assistant", "--tidy"])
    assert r.returncode == 3
    assert "owncloud-pull.sh" not in _order(order_file)


def test_no_flags_runs_none_of_the_open_or_tidy_steps(tmp_path):
    stub, fake_root, order_file = _make_stubs(tmp_path)
    for mode, expected in (("assistant", ASSISTANT_EXPECTED_ORDER),
                           ("autonomous", AUTONOMOUS_EXPECTED_ORDER)):
        order_file.unlink(missing_ok=True)
        (fake_root / "fake-agent-state").unlink(missing_ok=True)
        r = _run(stub, fake_root, order_file, ["--agent", "fakeagent", "--mode", mode])
        assert r.returncode == 0, r.stderr
        assert _order(order_file) == expected
        assert "open:" not in r.stdout + r.stderr and "tidy:" not in r.stdout + r.stderr


def test_start_skill_idle_branch_hands_the_six_calls_to_the_flags():
    """The IDLE branch makes the one Step 2 call with both flags and no longer
    types the moved calls by hand."""
    text = (ROOT / ".claude" / "skills" / "start" / "SKILL.md").read_text(encoding="utf-8")
    idle = text[text.index("### IDLE (agent-state"):text.index("**Autonomous mode:**", text.index("### IDLE (agent-state"))]
    calls = [ln for ln in idle.splitlines() if "start-state-writes.sh --agent" in ln]
    assert len(calls) == 1 and "--open --tidy" in calls[0]
    step2 = idle.index("2. Land the mode, claim")
    for moved in ("session-signal-clear.sh stop-", "wm-set.sh session_start",
                  "owncloud-pull.sh --agent", "write_open", "body-manifest.sh write --sid"):
        assert moved not in idle, moved
    # The only daemon start left in the IDLE text before the autonomous branch is
    # the ex-worker fork guard's, above the bind ().
    assert [i for i in range(len(idle)) if idle.startswith("mind-api-start.sh ||", i)] == \
        [idle.index("mind-api-start.sh ||")]
    assert idle.index("mind-api-start.sh ||") < idle.index("0. **Rebind Agent to Session**") < step2
    assert "2.5. Clear stale stop signals" in idle and "--tidy" in idle[idle.index("2.5."):]
