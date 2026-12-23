"""start-join-worker: /start's cross-box worker steps CW-pre..CW2 as one call ().

A Body restarted with /clear and /start ran each worker step as its own model step, and its
turn could end between two of them, leaving the session without binding.yaml or
body-manifest.yaml: the stop hook holds a session only when both exist. The script runs the
steps in one call. Two layers, both hermetic (no daemon, no store, no real agent dir):
  1. run() against a recording gateway: the order, every HALT, and that nothing is
     written until the reducer is proven live elsewhere and agent-mode is autonomous.
  2. Gateway: the WIRING layer 1 cannot see, through stub scripts in a temporary scripts
     dir: the exact command lines, the MIND_AGENT/MIND_SID env every step gets
     (guard-307: before the binding, nothing else supplies the agent), and the three
     reducer-shaped files removed from the state dir while its other files stay.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _paths  # noqa: E402
import start_join_worker as sjw  # noqa: E402
from start_join_worker import Gateway, Ran, cw1a_rc, run  # noqa: E402

# A fictional agent: were the state-dir monkeypatch ever to break, a run must not reach a
# real agent's live reducer files.
AGENT, SID = "probe-agent", "0123456789abcdef0123456789abcdef"
LIVE = Ran(0, f"[runner-claim] status: LIVE (backend=own-cloud) — '{AGENT}' is RUNNING on "
              "'reducer-box', heartbeat 405s old (threshold 3900s)")
PULLED = Ran(0, "[owncloud-pull] agent=probe-agent backend=own-cloud pulled=1 in_sync=0 scanned=1 s3_absent=0 local_ahead=0 errors=0")
WRITES = ("remove", "session-binding-write.sh", "sid-collision-check.sh", "init-mind.sh",
          "owncloud-pull.sh", "wm-mirror-adopt.sh", "body-manifest.sh", "telemetry")


class Fake:
    """A gateway that records each call and answers from a per-script table."""

    def __init__(self, **answers: Ran) -> None:
        self.answers = {
            "runner-claim.sh": LIVE,
            "session-mode-get.sh": Ran(0, "autonomous\n"),
            "owncloud-pull.sh": PULLED,
            **{k.replace("_", "-") + ".sh": v for k, v in answers.items()},
        }
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.kwargs: dict[str, dict | None] = {}

    def run(self, script: str, *args: str, env_extra: dict[str, str] | None = None) -> Ran:
        self.calls.append((script, args))
        self.kwargs[script] = env_extra
        return self.answers.get(script, Ran(0, "ok"))

    def machine_ids(self) -> set[str]:
        return {"worker-box"}

    def remove_reducer_files(self) -> list[str]:
        self.calls.append(("remove", ()))
        return ["running-session-id", "runner-token"]

    def telemetry(self) -> None:
        self.calls.append(("telemetry", ()))

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


def go(fake: Fake, sid: str = SID) -> tuple[int, list[str]]:
    out: list[str] = []
    return run(AGENT, sid, fake, out.append), out


# --- layer 1: the sequence ------------------------------------------------

def test_the_join_runs_every_step_in_the_skills_order():
    fake = Fake()
    rc, out = go(fake)
    assert rc == 0
    assert fake.names() == [
        "runner-claim.sh", "session-mode-get.sh", "remove", "session-binding-write.sh",
        "sid-collision-check.sh", "init-mind.sh", "owncloud-pull.sh", "body-manifest.sh",
        "telemetry",
    ]
    assert out[-1] == "RESULT=JOINED next=Skill(worker-loop)"
    assert out[0].startswith(f"JOINING: the reducer for {AGENT} is alive on reducer-box")
    assert "heartbeat 405s old" in out[0]


def test_each_step_gets_the_arguments_the_skill_gave_it():
    fake = Fake()
    go(fake)
    args = dict(fake.calls)
    assert args["runner-claim.sh"] == ("status", "--agent", AGENT)
    assert args["session-binding-write.sh"] == (
        "--sid", SID, "--agent", AGENT, "--mode", "autonomous", "--retire-legacy")
    assert args["sid-collision-check.sh"] == (AGENT, SID)
    assert args["init-mind.sh"] == (AGENT,)
    assert args["owncloud-pull.sh"] == ("--agent", AGENT, "--only", "working-memory.yaml")
    assert args["body-manifest.sh"] == (
        "write", "--sid", SID, "--agent", AGENT, "--role", "worker", "--reducer-sid", "remote")


@pytest.mark.parametrize("name,fake,sid,reason", [
    ("empty session id", Fake(), "", "empty session id"),
    ("no live reducer", Fake(runner_claim=Ran(4, "status: NOT LIVE")), SID, "no live reducer"),
    ("status rc 0 but no holder", Fake(runner_claim=Ran(0, "status: ???")), SID, "no live reducer"),
    ("the reducer is this box", Fake(runner_claim=Ran(0, LIVE.out.replace("reducer-box", "worker-box"))),
     SID, "is THIS box"),
    ("mode is not autonomous", Fake(session_mode_get=Ran(0, "assistant\n")), SID, "not 'autonomous'"),
    ("mode unreadable", Fake(session_mode_get=Ran(1, "")), SID, "not 'autonomous'"),
], ids=lambda v: v if isinstance(v, str) else "")
def test_a_failed_precondition_halts_before_any_write(name, fake, sid, reason):
    rc, out = go(fake, sid)
    assert rc == 3
    assert not set(fake.names()) & set(WRITES), f"{name}: wrote before the checks passed"
    assert out[-1].startswith("RESULT=HALT step=") and reason in out[-1]


@pytest.mark.parametrize("failing,answer,step,never", [
    ("session-binding-write.sh", Ran(3, "write error"), "CW0.5", "sid-collision-check.sh"),
    ("sid-collision-check.sh", Ran(2, "ERROR:SID_COLLISION"), "CW0.5", "init-mind.sh"),
    ("sid-collision-check.sh", Ran(1, "usage"), "CW0.5", "init-mind.sh"),
    ("init-mind.sh", Ran(1, "pull errors"), "CW0.6", "owncloud-pull.sh"),
    ("owncloud-pull.sh", Ran(1, "store error"), "CW1a", "body-manifest.sh"),
    ("body-manifest.sh", Ran(3, "io error"), "CW1b", "telemetry"),
])
def test_a_failed_step_halts_there_and_runs_nothing_after_it(failing, answer, step, never):
    fake = Fake()
    fake.answers[failing] = answer
    rc, out = go(fake)
    assert rc == 4
    assert never not in fake.names()
    assert out[-1].startswith(f"RESULT=HALT step={step} ")


def test_a_pull_that_skipped_a_diverged_copy_is_adopted():
    fake = Fake(owncloud_pull=Ran(0, "[owncloud-pull] agent=probe-agent backend=own-cloud pulled=0 in_sync=0 scanned=1 s3_absent=0 local_ahead=1 errors=0"),
                wm_mirror_adopt=Ran(0, "RESULT=ADOPTED three-way"))
    rc, out = go(fake)
    assert rc == 0
    names = fake.names()
    assert names.index("owncloud-pull.sh") < names.index("wm-mirror-adopt.sh") < names.index("body-manifest.sh")
    assert dict(fake.calls)["wm-mirror-adopt.sh"] == ("--agent", AGENT)
    assert "CW1a CW1A_FRESH_RC=3" in out
    assert "CW1a-adopt rc=0 RESULT=ADOPTED three-way" in out


def test_an_adopt_that_halts_stops_the_join_and_quotes_its_result():
    fake = Fake(owncloud_pull=Ran(3, ""), wm_mirror_adopt=Ran(3, "x\nRESULT=HALT local-ahead\n"))
    rc, out = go(fake)
    assert rc == 4
    assert "body-manifest.sh" not in fake.names()
    assert out[-1] == "RESULT=HALT step=CW1a reason=wm-mirror-adopt rc 3 RESULT=HALT local-ahead"


def test_an_in_sync_pull_never_adopts():
    fake = Fake()
    assert go(fake)[0] == 0
    assert "wm-mirror-adopt.sh" not in fake.names()


@pytest.mark.parametrize("rc,out,want", [
    (0, "pulled=1 in_sync=0 local_ahead=0 errors=0", 0),
    (0, "pulled=0 in_sync=0 local_ahead=2 errors=0", 3),
    (0, "[owncloud-pull] no-op (backend=local; not own-cloud)", 0),
    (1, "pulled=0 in_sync=0 local_ahead=2 errors=1", 1),
    (3, "pulled=0 in_sync=0 local_ahead=0 errors=0", 3),
])
def test_cw1a_reads_the_pull_as_the_skill_did(rc, out, want):
    assert cw1a_rc(Ran(rc, out)) == want


# --- layer 2: the wiring ----------------------------------------------------

_STUB = """#!/usr/bin/env bash
printf '%s|%s|%s\\n' "$(basename "$0")" "$MIND_AGENT/$MIND_SID" "$*" >> "{log}"
case "$(basename "$0")" in
  runner-claim.sh) echo "status: LIVE — 'probe-agent' is RUNNING on 'reducer-box', heartbeat 5s old" ;;
  session-mode-get.sh) echo autonomous ;;
  owncloud-pull.sh) echo "[owncloud-pull] agent=probe-agent backend=own-cloud pulled=1 in_sync=0 scanned=1 s3_absent=0 local_ahead=0 errors=0" ;;
esac
"""


@pytest.fixture
def box(tmp_path, monkeypatch):
    scripts, state, log = tmp_path / "scripts", tmp_path / "agents" / AGENT / "session", tmp_path / "calls.log"
    scripts.mkdir()
    state.mkdir(parents=True)
    for name in ("runner-claim.sh", "session-mode-get.sh", "session-binding-write.sh",
                 "sid-collision-check.sh", "init-mind.sh", "owncloud-pull.sh",
                 "wm-mirror-adopt.sh", "body-manifest.sh"):
        (scripts / name).write_text(_STUB.replace("{log}", str(log)), encoding="utf-8")
    for name in (*sjw.REDUCER_FILES, "agent-mode"):
        (state / name).write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(sjw, "SCRIPTS", scripts)
    # Inherited values that differ from the join's own, so the wiring test proves the
    # gateway SETS MIND_AGENT/MIND_SID rather than passing the caller's through.
    monkeypatch.setenv("MIND_AGENT", "inherited-agent")
    monkeypatch.setenv("MIND_SID", "inherited-sid")
    monkeypatch.setattr(_paths, "agent_state_dir", lambda name: tmp_path / "agents" / name / "session")
    # remove_reducer_files imports agent_state_dir inside the call, so it binds whichever `_paths` sys.modules holds THEN. A sibling that
    # purges and re-imports leaves a second copy and the patch above misses it: the reducer files stay (, 63-red core leg).
    monkeypatch.setitem(sys.modules, "_paths", _paths)
    monkeypatch.setattr(Gateway, "machine_ids", lambda self: {"worker-box"})
    monkeypatch.setattr(Gateway, "telemetry", lambda self: None)
    return tmp_path, state, log


def test_the_real_gateway_runs_each_script_with_the_agent_and_sid(box):
    root, state, log = box
    rc = run(AGENT, SID, Gateway(AGENT, SID, root), lambda line: None)
    assert rc == 0
    rows = [line.split("|") for line in log.read_text(encoding="utf-8").splitlines()]
    assert [r[0] for r in rows] == [
        "runner-claim.sh", "session-mode-get.sh", "session-binding-write.sh",
        "sid-collision-check.sh", "init-mind.sh", "owncloud-pull.sh", "body-manifest.sh",
    ]
    assert {r[1] for r in rows} == {f"{AGENT}/{SID}"}
    assert rows[2][2] == f"--sid {SID} --agent {AGENT} --mode autonomous --retire-legacy"
    assert rows[6][2] == f"write --sid {SID} --agent {AGENT} --role worker --reducer-sid remote"


def test_the_real_gateway_removes_only_the_three_reducer_files(box):
    root, state, _ = box
    assert run(AGENT, SID, Gateway(AGENT, SID, root), lambda line: None) == 0
    assert sorted(p.name for p in state.iterdir()) == ["agent-mode"]


def test_the_real_gateway_removes_nothing_when_the_reducer_is_this_box(box, monkeypatch):
    root, state, _ = box
    monkeypatch.setattr(Gateway, "machine_ids", lambda self: {"reducer-box"})
    assert run(AGENT, SID, Gateway(AGENT, SID, root), lambda line: None) == 3
    assert sorted(p.name for p in state.iterdir()) == sorted((*sjw.REDUCER_FILES, "agent-mode"))


def _alive(pid: int) -> bool:
    """Running, where a zombie (dead, not yet reaped) counts as gone."""
    if Path("/proc/self/stat").exists():
        try:
            return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1][:1] != "Z"
        except (FileNotFoundError, ProcessLookupError):
            # a process reaped while its stat file is being read answers ESRCH, not ENOENT (measured: 26% of
            # 1500 reaped orphans polled in a tight loop), and the step's killed grandchild is exactly that
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.skipif(os.name == "nt", reason="the process-group kill is POSIX; Windows kills the bash only")
def test_a_step_past_the_budget_is_stopped_with_its_whole_process_group(box):
    """A grandchild holding the pipe used to block the read past the caller's 600 s, which
    kills the join between the binding and the manifest with no RESULT line."""
    root, _, _ = box
    pidfile = root / "grandchild.pid"
    (sjw.SCRIPTS / "slow.sh").write_text(
        f'#!/usr/bin/env bash\nsleep 120 &\necho $! > "{pidfile}"\necho started\nwait\n', encoding="utf-8")
    gw = Gateway(AGENT, SID, root, budget_s=2)
    t0 = time.monotonic()
    ran = gw.run("slow.sh")
    assert time.monotonic() - t0 < 15, "the read blocked past the budget"
    assert ran.rc == 124 and "started" in ran.out and "re-run the same call" in ran.out
    pid, end = int(pidfile.read_text()), time.monotonic() + 3
    while _alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    assert not _alive(pid), "the step's grandchild outlived the budget"
    late = gw.run("runner-claim.sh")
    assert late.rc == 124 and "not started" in late.out


def test_a_step_never_reads_the_callers_stdin(box):
    """An inherited never-EOF stdin would hang any step that reads it (guard-5140)."""
    root, _, _ = box
    (sjw.SCRIPTS / "reads.sh").write_text('#!/usr/bin/env bash\ncat\necho "read-rc=$?"\n', encoding="utf-8")
    r, w = os.pipe()  # a stdin that never reaches EOF, as a harness can hand its Bash tool
    saved = os.dup(0)
    os.dup2(r, 0)
    try:
        ran = Gateway(AGENT, SID, root, budget_s=5).run("reads.sh")
    finally:
        os.dup2(saved, 0)
        for fd in (r, w, saved):
            os.close(fd)
    assert ran == Ran(0, "read-rc=0\n")


def test_telemetry_failure_never_aborts_the_join(monkeypatch):
    import _session_telemetry

    def boom(**kw):
        raise OSError("disk full")

    monkeypatch.setattr(_session_telemetry, "write_open", boom)
    Gateway(AGENT, SID, Path(".")).telemetry()  # must not raise


def test_bad_usage_exits_2(capsys):
    assert sjw.main(["--agent", "Not A Name"]) == 2
    assert "usage" in capsys.readouterr().err


# --- : CW0.6 INIT_BACKFILL=0 + the rc-124 HALT remedy ------------

def test_backfill_skippable_is_true_only_when_both_markers_exist(tmp_path, monkeypatch):
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.setenv("MIND_META", str(meta))
    assert sjw.backfill_skippable() is False, "neither marker: a fresh box must still seed"
    (world / ".initialized").write_text("", encoding="utf-8")
    assert sjw.backfill_skippable() is False, "world marker only is not enough"
    (meta / ".initialized").write_text("", encoding="utf-8")
    assert sjw.backfill_skippable() is True, "both markers present: backfill is the reducer's job"
    monkeypatch.delenv("MIND_WORLD")
    monkeypatch.delenv("MIND_META")
    monkeypatch.delenv("WORLD_PATH", raising=False)
    monkeypatch.delenv("META_PATH", raising=False)
    assert sjw.backfill_skippable() is False, "unresolved paths are NOT skippable"
    monkeypatch.setenv("WORLD_PATH", str(world))
    monkeypatch.setenv("META_PATH", str(meta))
    assert sjw.backfill_skippable() is True, "the conf-tier names resolve the same markers"


def test_the_join_passes_init_backfill_zero_when_both_markers_exist(box, monkeypatch):
    """Outcome 1: on a box whose world AND meta .initialized markers both exist, CW0.6's
    init-mind.sh call gets INIT_BACKFILL=0 — the seed-backfill walk is the reducer's job and
    outran the join budget on a large world cache (g-115-16389). The real Gateway runs the
    stub, which records the env it actually received."""
    root, state, log = box
    world, meta = root / "world", root / "meta"
    world.mkdir()
    meta.mkdir()
    (world / ".initialized").write_text("", encoding="utf-8")
    (meta / ".initialized").write_text("", encoding="utf-8")
    (sjw.SCRIPTS / "init-mind.sh").write_text(
        '#!/usr/bin/env bash\nprintf \'init-mind.sh|INIT_BACKFILL=%s\\n\' "${INIT_BACKFILL:-UNSET}" >> "{log}"\n'.replace("{log}", str(log)),
        encoding="utf-8")
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.setenv("MIND_META", str(meta))
    assert run(AGENT, SID, Gateway(AGENT, SID, root), lambda line: None) == 0
    assert f"init-mind.sh|INIT_BACKFILL=0" in log.read_text(encoding="utf-8")


def test_the_join_does_not_pass_init_backfill_when_a_marker_is_missing(box, monkeypatch):
    """Outcome 1 (negative leg): one marker missing (or none) — the step gets NO
    INIT_BACKFILL override, so init-mind.sh seeds as it would on a fresh box."""
    root, state, log = box
    world = root / "world"
    world.mkdir()
    (world / ".initialized").write_text("", encoding="utf-8")  # meta marker deliberately absent
    (sjw.SCRIPTS / "init-mind.sh").write_text(
        '#!/usr/bin/env bash\nprintf \'init-mind.sh|INIT_BACKFILL=%s\\n\' "${INIT_BACKFILL:-UNSET}" >> "{log}"\n'.replace("{log}", str(log)),
        encoding="utf-8")
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.delenv("MIND_META", raising=False)
    monkeypatch.delenv("META_PATH", raising=False)
    assert run(AGENT, SID, Gateway(AGENT, SID, root), lambda line: None) == 0
    assert "init-mind.sh|INIT_BACKFILL=UNSET" in log.read_text(encoding="utf-8")


def test_no_step_other_than_init_mind_ever_gets_the_backfill_override(box, monkeypatch):
    """The override is scoped to CW0.6: with both markers present, no other step's env
    carries INIT_BACKFILL (the stubs record what each step actually received)."""
    root, state, log = box
    world, meta = root / "world", root / "meta"
    world.mkdir()
    meta.mkdir()
    (world / ".initialized").write_text("", encoding="utf-8")
    (meta / ".initialized").write_text("", encoding="utf-8")
    for name in ("session-binding-write.sh", "sid-collision-check.sh",
                 "owncloud-pull.sh", "body-manifest.sh"):
        (sjw.SCRIPTS / name).write_text(
            '#!/usr/bin/env bash\nprintf \'%s|INIT_BACKFILL=%s\\n\' "$(basename "$0")" "${INIT_BACKFILL:-UNSET}" >> "{log}"\n'.replace("{log}", str(log)),
            encoding="utf-8")
    # session-mode-get.sh keeps printing "autonomous" (the join halts at CW0 otherwise)
    # while still recording the env it received.
    (sjw.SCRIPTS / "session-mode-get.sh").write_text(
        '#!/usr/bin/env bash\nprintf \'session-mode-get.sh|INIT_BACKFILL=%s\\n\' "${INIT_BACKFILL:-UNSET}" >> "{log}"\necho autonomous\n'.replace("{log}", str(log)),
        encoding="utf-8")
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.setenv("MIND_META", str(meta))
    assert run(AGENT, SID, Gateway(AGENT, SID, root), lambda line: None) == 0
    rows = [l.rsplit("|", 1) for l in log.read_text(encoding="utf-8").splitlines()
            if l.startswith(("init-mind.sh|INIT_BACKFILL=", "session-mode-get.sh|INIT_BACKFILL=",
                             "session-binding-write.sh|INIT_BACKFILL=", "sid-collision-check.sh|INIT_BACKFILL=",
                             "owncloud-pull.sh|INIT_BACKFILL=", "body-manifest.sh|INIT_BACKFILL="))]
    assert rows, "no env-recording stub fired"
    for script, value in rows:
        if script == "init-mind.sh":
            assert value == "INIT_BACKFILL=0"
        else:
            assert value == "INIT_BACKFILL=UNSET", f"{script} must not see the override"


def test_an_init_mind_timeout_halts_naming_init_backfill_as_the_remedy(box):
    """Outcome 2: the HALT text for init-mind rc 124 names INIT_BACKFILL=0, so an operator
    on a large world cache does not have to re-run the identical call that cannot converge."""
    root, state, log = box
    (sjw.SCRIPTS / "init-mind.sh").write_text("#!/usr/bin/env bash\nexit 124\n", encoding="utf-8")
    lines: list[str] = []
    rc = run(AGENT, SID, Gateway(AGENT, SID, root), lines.append)
    assert rc == 4
    halt = [l for l in lines if l.startswith("RESULT=HALT")]
    assert halt, "no HALT line emitted"
    assert halt[-1].startswith("RESULT=HALT step=CW0.6 ")
    assert "INIT_BACKFILL=0" in halt[-1]
    assert "start-join-worker.sh" in halt[-1] and AGENT in halt[-1]


def test_an_init_mind_plain_failure_does_not_name_the_remedy(box):
    """The remedy text is scoped to rc 124: a plain init failure keeps its original message."""
    root, state, log = box
    (sjw.SCRIPTS / "init-mind.sh").write_text("#!/usr/bin/env bash\necho pull errors\nexit 1\n", encoding="utf-8")
    lines: list[str] = []
    rc = run(AGENT, SID, Gateway(AGENT, SID, root), lines.append)
    assert rc == 4
    halt = [l for l in lines if l.startswith("RESULT=HALT")]
    assert halt[-1].startswith("RESULT=HALT step=CW0.6 reason=init-mind rc 1")
    assert "INIT_BACKFILL=0" not in halt[-1]
