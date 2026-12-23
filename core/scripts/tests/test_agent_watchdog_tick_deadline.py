"""agent-watchdog --tick wall-clock bound ().

INCIDENT THIS PIN REPRODUCES (measured 2026-09-26T00:09-00:20Z on cc-02, zeta):
iteration-close.sh --phase productivity-check invoked
`agent-watchdog.py --tick`; it ran 11 minutes on 5s of CPU (wchan do_poll)
holding two sockets to the own-cloud S3 endpoint (100.64.0.8:9000). The
call site is fail-open for ERRORS (`|| true`) but had NO BOUND ON TIME, so the
hang blocked the whole close until a manual SIGTERM. Same window, the stderr
log recorded `_team_state WARN: unreadable backend row alpha.yaml / echo.yaml:
Read timeout ...` — the smoking gun that named the path even then.

THE PATH, NAMED (outcome 1 of g-115-10979):
    GitDriftProbe.check()  (the git-drift probe of the agent watchdog tick)
      -> _carrier_depths() -> _live_body_sids()
      -> _team_state.load_rows()
      -> _backend_rows()  (core/scripts/_team_state.py)
      -> get_backend().list_dir() + read_text(force_fresh=True)   [S3]
Each S3 operation carries per-operation botocore bounds (connect 10s /
read 30s / max_attempts=3, g-115-5853) — worst case ~120s PER OPERATION — but
the probe issues ONE list plus ONE READ PER ROW per tick and nothing in the
chain has an AGGREGATE deadline. N rows x 120s is exactly the 11-minute shape.

THE FIX PINNED HERE: run_tick runs every probe.check() under a per-probe
wall-clock deadline (thread + join(timeout) — portable across the
Windows, macOS, and Linux boxes this fleet runs on; SIGALRM would not be) plus an
aggregate tick budget. A deadlined probe is SKIPPED + LOGGED (one info
`tick_probe_deadline` event), every other probe still runs, the state file is
still saved, and the tick exits 0 — the call site's fail-open contract
extended from "errors" to "time".

THE INCIDENT-SHAPE TEST USES THE REAL PATH, NOT A MOCK: it stands up a local
black-hole TCP endpoint (accepts the connection, then delivers zero bytes —
the exact socket condition of the measured incident: ESTAB with no data, wchan
do_poll) and points STORAGE_S3_ENDPOINT_URL at it. botocore then stalls inside
its per-operation read timeout, the way the incident stalled inside the real
endpoint's read timeout — the deadline under test is the one this goal adds,
not a timeout that already existed. A fake probe hung on time.sleep would
prove the harness works; it would not prove the hung own-cloud read is capped.
"""

import importlib.util
import json
import os
import socket
import subprocess
import shutil
import site
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from _paths import PROJECT_ROOT
except Exception:
    PROJECT_ROOT = Path(__file__).resolve().parents[3]

WD_PATH = PROJECT_ROOT / "core" / "scripts" / "agent-watchdog.py"

# Short enough that the subprocess test stays well under pytest's patience,
# long enough that a healthy fast probe (file reads) never approaches it.
PROBE_DEADLINE_S = "3"
TICK_DEADLINE_S = "6"


def _load():
    spec = importlib.util.spec_from_file_location(
        "agent_watchdog_tick_deadline_under_test", WD_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wd = _load()


# ─────────────────────────────────────────────────────────────────────────────
# _tick_deadline_env: the env knob itself
# ─────────────────────────────────────────────────────────────────────────────

def test_tick_deadline_env_default(monkeypatch):
    monkeypatch.delenv("AGENT_WATCHDOG_PROBE_DEADLINE_S", raising=False)
    assert wd._tick_deadline_env("AGENT_WATCHDOG_PROBE_DEADLINE_S", 60.0) == 60.0


def test_tick_deadline_env_override(monkeypatch):
    monkeypatch.setenv("AGENT_WATCHDOG_PROBE_DEADLINE_S", "2.5")
    assert wd._tick_deadline_env("AGENT_WATCHDOG_PROBE_DEADLINE_S", 60.0) == 2.5


def test_tick_deadline_env_invalid_degrades_to_default(monkeypatch):
    """A bad value degrades to the default, never refuses the tick — the same
    fail-open shape as every other AGENT_WATCHDOG_* knob in this file."""
    for bad in ("", "  ", "abc", "0", "-3", "1e999"):
        monkeypatch.setenv("AGENT_WATCHDOG_TICK_DEADLINE_S", bad)
        assert wd._tick_deadline_env("AGENT_WATCHDOG_TICK_DEADLINE_S", 120.0) == 120.0


# ─────────────────────────────────────────────────────────────────────────────
# _check_with_deadline: the per-probe bound, in-process
# ─────────────────────────────────────────────────────────────────────────────

class _FakeProbe:
    """Minimal Probe-shaped stand-in: name + check() + to_dict()."""

    def __init__(self, name="fake", events=(), raise_exc=None, hang_s=0.0):
        self.name = name
        self._events = events
        self._raise = raise_exc
        self._hang = hang_s

    def check(self):
        if self._hang:
            time.sleep(self._hang)
        if self._raise is not None:
            raise self._raise
        return list(self._events)

    def to_dict(self):
        return {}


def _ctx(tmp_path, body_role="worker"):
    return wd.WatchdogContext(
        agent_name="ticktest",
        agent_dir=Path(tmp_path) / "agents" / "ticktest",
        project_root_path=PROJECT_ROOT,
        body_role=body_role,
    )


def test_fast_probe_untouched_by_deadline(tmp_path):
    """Normal tick behavior must NOT regress: a probe that finishes in
    microseconds returns its events exactly, and nothing is logged."""
    ctx = _ctx(tmp_path)
    log = tmp_path / "watchdog.jsonl"
    ev = wd.Event(probe="fake", event="fired", severity="info",
                  payload={"n": 1}, include_processes=False, summary="ok")
    out = wd._check_with_deadline(ctx, log, _FakeProbe(events=[ev]), 5.0)
    assert out == [ev]
    # No deadline event may exist: the probe finished inside its bound.
    if log.exists():
        lines = log.read_text(encoding="utf-8").strip().splitlines()
        assert not any("tick_probe_deadline" in l for l in lines)


def test_raising_probe_still_fail_open(tmp_path):
    """The pre-existing contract: a check that RAISES is logged and skipped;
    the bound must not change that path."""
    ctx = _ctx(tmp_path)
    log = tmp_path / "watchdog.jsonl"
    out = wd._check_with_deadline(
        ctx, log, _FakeProbe(raise_exc=RuntimeError("boom")), 5.0)
    assert out == []
    assert not log.exists()  # raise path writes stderr only, as before


def test_hung_probe_deadlined_and_logged(tmp_path):
    """THE bound: a probe that never finishes is abandoned at the deadline —
    its (never-arriving) events are discarded, an info `tick_probe_deadline`
    event is emitted, and run_tick can move on. This is the skip-and-log the
    goal's ASK requires: a degraded endpoint degrades the tick, not the close."""
    ctx = _ctx(tmp_path)
    log = tmp_path / "watchdog.jsonl"
    t0 = time.monotonic()
    out = wd._check_with_deadline(ctx, log, _FakeProbe(hang_s=30.0), 1.0)
    elapsed = time.monotonic() - t0
    assert out == []
    assert elapsed < 10.0, (
        f"deadline was 1s but _check_with_deadline returned after {elapsed:.1f}s "
        f"— the bound did not hold")
    entry = json.loads(log.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert entry["probe"] == "tick"
    assert entry["event"] == "tick_probe_deadline"
    assert entry["severity"] == "info"
    assert entry["payload"]["probe"] == "fake"
    # The abandoned thread is a daemon: it dies with the process (--tick is a
    # fresh process per iteration), so the test process cannot outlive it.
    time.sleep(0.2)  # let the daemon thread see the GIL between yields, if it can


# ─────────────────────────────────────────────────────────────────────────────
# run_tick end-to-end with a hung probe injected: budget, exit code, state file
# ─────────────────────────────────────────────────────────────────────────────

def _write_state(path: Path, doc: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_run_tick_hung_probe_bounded_and_state_saved(tmp_path, monkeypatch):
    """One hung probe among healthy ones: run_tick completes within the
    aggregate budget, the healthy probe's transitions are STILL emitted
    (fail-open: one broken probe must not silence the others), the hung probe
    is deadlined+logged, and watchdog-prev-state.json is written VALID JSON —
    the goal's HAZARD check in process (g-115-10979).

    The hung probe is injected at build_probes (the single registration point)
    so the test exercises run_tick's loop verbatim; the incident-shape test
    below proves the same loop against the REAL git-drift -> S3 path."""
    ctx = _ctx(tmp_path, body_role="worker")
    real_build = wd.build_probes

    def build_with_hanger(c):
        return [
            _FakeProbe(name="fast", events=[wd.Event(
                probe="fast", event="fired", severity="info", payload={},
                include_processes=False, summary="fast fired")]),
            _FakeProbe(name="hanger", hang_s=60.0),
            _FakeProbe(name="later", events=[]),
        ]

    monkeypatch.setattr(wd, "build_probes", build_with_hanger)
    # First-tick seeding path (no prior state): the hanger's initialize() must
    # not be called either — only the from_dict and initialize of the BASE Probe class
    # applies, and _FakeProbe has none, so seed silently does nothing here.
    state = tmp_path / "session" / "watchdog-prev-state.json"
    log = tmp_path / "watchdog.jsonl"
    monkeypatch.setenv("AGENT_WATCHDOG_PROBE_DEADLINE_S", "2")
    monkeypatch.setenv("AGENT_WATCHDOG_TICK_DEADLINE_S", "4")

    t0 = time.monotonic()
    transitions = wd.run_tick(ctx, log, state)
    elapsed = time.monotonic() - t0

    assert elapsed < 30.0, (
        f"tick with a 60s-hung probe took {elapsed:.1f}s "
        f"(budget 4s) — the wall-clock bound did not hold")
    # Healthy probes still produced transitions: fail-open preserved.
    assert transitions >= 1
    # State file was saved and is VALID — a timed-out tick must leave it valid.
    assert state.exists()
    saved = json.loads(state.read_text(encoding="utf-8"))
    assert isinstance(saved, dict)
    # The deadline was recorded in the event log, once for the hanger.
    lines = [json.loads(l) for l in log.read_text(encoding="utf-8").strip().splitlines()]
    deadlines = [e for e in lines if e["event"] == "tick_probe_deadline"]
    assert len(deadlines) == 1
    assert deadlines[0]["payload"]["probe"] == "hanger"


# ─────────────────────────────────────────────────────────────────────────────
# THE incident shape, end to end: real run_tick + real git-drift probe against
# a black-hole S3 endpoint, as a real subprocess (the production call shape).
# ─────────────────────────────────────────────────────────────────────────────

class _BlackHoleServer:
    """TCP endpoint that accepts and then delivers ZERO bytes.

    The socket condition of the measured incident: a connection ESTABLISHED to
    the own-cloud endpoint that never sends data (wchan do_poll). botocore
    blocks inside its per-operation read timeout exactly as the real
    connection did — which is why this proves the AGGREGATE deadline added by
    this goal, not a per-operation timeout that already existed."""

    def __init__(self):
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._conn_holder = []  # keep accepted sockets open, never closed
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self):
        self._sock.settimeout(0.5)
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(None)  # hold the connection open forever
            self._conn_holder.append(conn)

    def close(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        for c in self._conn_holder:
            try:
                c.close()
            except OSError:
                pass


def _team_state_dir(tmp_path: Path) -> Path:
    d = tmp_path / "world" / "team-state" / "agents"
    d.mkdir(parents=True)
    # One row per agent name is enough: _backend_rows issues list_dir + one
    # read_text(force_fresh=True) per row. The local read side is empty, so
    # every row read in the compose goes to the (black-hole) backend.
    (d / "alpha.yaml").write_text("sid: alpha-local\n", encoding="utf-8")
    (d / "echo.yaml").write_text("sid: echo-local\n", encoding="utf-8")
    return d


def test_incident_shape_tick_bounded_against_blackhole_s3(tmp_path):
    """Reproduce the cc-02 incident shape: --tick with the own-cloud backend
    pointed at an unreachable endpoint must COMPLETE within the bound and
    exit 0 — productivity-check is never stalled by a hung own-cloud read.

    Real subprocess, production call shape (python3 agent-watchdog.py --tick),
    so the wall clock measured is the one iteration-close.sh lives under.
    BODY_ROLE=worker pins the probe set to WORKER_SAFE_PROBES — git-drift
    (the incident's probe) plus five structurally local-only probes — so
    exactly ONE probe reaches the backend and the hang is deterministic.
    GIT_DRIFT_FETCH_THROTTLE_MIN=999999 SKIPS the origin fetch (no real
    network, no mutation of the live checkout) while the carrier axis still
    runs — _carrier_depths is unconditional in check(), so git-drift reaches
    _live_body_sids this tick either way. HOME points at an empty dir so no
    user gitconfig / aws config leaks in.
    """
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    hole = _BlackHoleServer()
    # main() preflights _paths.agent_dir(MIND_AGENT) (a hardcoded
    # PROJECT_ROOT/agents — the AGENTS_PARENT_DIR env is a no-op; _paths keeps
    # it as a constant), so the tick agent's dir must exist under the LIVE
    # agents/ tree. The name is unique to this test and removed in finally —
    # the same idiom _daemon_fixture.py / test_abandoned_sessions.py use for
    # seeded agent dirs.
    live_agent_dir = PROJECT_ROOT / "agents" / "ticktest"
    created_live_agent_dir = not live_agent_dir.exists()
    try:
        world = tmp_path / "world"
        (world / "team-state").mkdir(parents=True)
        _team_state_dir(world)
        agent_dir = live_agent_dir
        (agent_dir / "session").mkdir(parents=True, exist_ok=True)
        # Pre-seed state: a first tick (no state file) calls initialize() on
        # every probe, which is fine, but a pre-seeded file exercises the
        # from_dict path and keeps the run deterministic.
        state = agent_dir / "session" / "watchdog-prev-state.json"
        _write_state(state, {"git-drift": {}})
        empty_home = tmp_path / "empty-home"
        empty_home.mkdir()

        log = tmp_path / "watchdog.jsonl"
        env = dict(os.environ)
        env.update({
            "MIND_AGENT": "ticktest",
            "BODY_ROLE": "worker",
            "MIND_WORLD": str(world),
            "WORLD_PATH": str(world),
            "MIND_META": str(tmp_path / "meta"),
            "META_PATH": str(tmp_path / "meta"),
            # MemoryHeadroomProbe's box-alert state file: keep it in tmp so a
            # real (non-pytest) subprocess can never touch live repo state.
            "AGENT_WATCHDOG_BOX_STATE_DIR": str(tmp_path / "box-state"),
            "STORAGE_BACKEND": "own-cloud",
            "STORAGE_S3_BUCKET": "test-black-hole-bucket",
            "STORAGE_DDB_LOCK_TABLE": "test-black-hole-lock",
            "STORAGE_DDB_SESSIONS_TABLE": "test-black-hole-sessions",
            "STORAGE_S3_ENDPOINT_URL": f"http://127.0.0.1:{hole.port}",
            "MIND_AWS_ACCESS_KEY_ID": "test-akid",
            "MIND_AWS_SECRET_ACCESS_KEY": "test-asecret",
            "AWS_DEFAULT_REGION": "us-east-1",
            # from_env() is FAIL-CLOSED on MACHINE_ID (G5: an identical
            # lock-holder id across two 'unknown' machines false-releases each
            # other's DDB locks). Without a set value OwnCloudBackend raises,
            # _backend_rows swallows it, and the test NEVER reaches S3 — the
            # pin would pass with no teeth. Pinned explicitly for exactly this
            # reason, not decoration.
            "MACHINE_ID": "ticktest-blackhole",
            # from_env() also refuses an unset or blank ENVIRONMENT_ID (:
            # no default where it names a world's key space), and _backend_rows
            # swallows that refusal exactly as it does the MACHINE_ID one, so the
            # tick again never reaches S3. Pinned for the same reason: env starts
            # as dict(os.environ), so without it the test is green only where the
            # launching shell exports one ().
            "ENVIRONMENT_ID": "ticktest-env",
            # PRODUCTION per-operation bounds on purpose (no MIND_S3_*
            # overrides): the incident ran with exactly these, and they are
            # the reason the test has TEETH — with fast timeouts an
            # unbounded tick would still finish under the assertion, and the
            # pin would pass on the pre-fix code. list_dir alone composes to
            # ~3 x 30s read-timeout retries (~100s) against the black hole,
            # which is the measured 11-minute shape scaled to a 2-row store.
            "GIT_DRIFT_FETCH_THROTTLE_MIN": "99999999",
            "GIT_DRIFT_AHEAD": "999999",
            "GIT_DRIFT_BEHIND": "999999",
            "GIT_DRIFT_UNCONSUMED": "999999",
            "GIT_DRIFT_DISK_PCT": "99",
            "GIT_DRIFT_DISK_FREE_GIB": "0",
            "HOME": str(empty_home),
            # Python finds its per-user packages under HOME, so the empty one above
            # hides them: where  is installed per user the child loads the
            # distribution's older botocore, the backend refuses it, and the tick
            # once more never reaches S3 (rb-101528).
            "PYTHONUSERBASE": site.getuserbase(),
            # DaemonHealthProbe: observe-only (never call rt_ensure_running),
            # and a port file that exists nowhere so daemon_health_probe()
            # returns False in microseconds instead of hitting a live daemon
            # or a 1s urlopen. A missing RT_PORT_FILE == daemon not running.
            "RT_NO_AUTOSPAWN": "1",
            "RT_PORT_FILE": str(tmp_path / "nowhere" / "daemon.port"),
            "AGENT_WATCHDOG_PROBE_DEADLINE_S": PROBE_DEADLINE_S,
            "AGENT_WATCHDOG_TICK_DEADLINE_S": TICK_DEADLINE_S,
        })
        # Never let a test tick reach real fleet state or file anything.
        env.pop("AWS_ACCESS_KEY_ID", None)
        env.pop("AWS_SECRET_ACCESS_KEY", None)
        env.pop("AWS_SESSION_TOKEN", None)

        t0 = time.monotonic()
        proc = subprocess.run(
            [sys.executable, str(WD_PATH), "--tick",
             "--state", str(state), "--log", str(log)],
            env=env, cwd=str(PROJECT_ROOT),
            capture_output=True, text=True, timeout=90,
        )
        elapsed = time.monotonic() - t0

        # The assertions run INSIDE the try on purpose: the state file lives
        # under the live agents/ tree that the finally cleanup removes, so it
        # must be checked while it is still on disk. (a) The close is never
        # stalled: wall clock is bounded and the exit is 0.
        assert elapsed < 45.0, (
            f"tick against a black-hole S3 endpoint took {elapsed:.1f}s "
            f"(tick budget {TICK_DEADLINE_S}s) — the incident's unbounded "
            f"stall is back. stderr tail: {proc.stderr[-800:]}")
        assert proc.returncode == 0, (
            f"tick exited {proc.returncode} (must stay fail-open, never "
            f"fail-closed). stderr tail: {proc.stderr[-1200:]}")
        # (b) The hang was diagnosed, not silently absorbed: a wall-clock
        # bound fired AND it is attributed to the incident's probe, git-drift.
        # Two fire paths, both must pin the probe by name: the per-probe
        # deadline (its stderr line + a tick_probe_deadline log event naming
        # git-drift) or the aggregate budget (its stderr line naming
        # "git-drift and the remaining probes").
        bound_fired = ("exceeded wall-clock bound" in proc.stderr
                       or "wall-clock budget" in proc.stderr)
        assert bound_fired, (
            f"no wall-clock degradation on stderr — the tick either never "
            f"reached the backend read or the bound is not wired. "
            f"stderr: {proc.stderr[-1200:]}")
        log_lines = ([json.loads(l) for l in
                      log.read_text(encoding="utf-8").strip().splitlines()]
                     if log.exists() and log.read_text(encoding="utf-8").strip()
                     else [])
        git_drift_deadlined = any(
            e.get("event") == "tick_probe_deadline"
            and e.get("payload", {}).get("probe") == "git-drift"
            for e in log_lines)
        git_drift_budgeted = ("wall-clock budget" in proc.stderr
                              and "skipping git-drift" in proc.stderr)
        assert git_drift_deadlined or git_drift_budgeted, (
            f"the bound fired but not against the incident's probe "
            f"(git-drift) — the hang is either elsewhere or the attribution "
            f"is wrong. stderr: {proc.stderr[-1200:]} "
            f"log events: {[e.get('event') for e in log_lines]}")
        # (c) The state file survived the timed-out tick as VALID JSON (the
        # goal's HAZARD): whatever the tick saved, a future tick can parse it.
        assert state.exists()
        saved = json.loads(state.read_text(encoding="utf-8"))
        assert isinstance(saved, dict)
        # (d) No .tmp file was left behind — the atomic rename completed.
        assert not state.with_suffix(state.suffix + ".tmp").exists()
    finally:
        hole.close()
        # Remove the live agent dir ONLY if this test created it. If a prior
        # crashed run (or another agent genuinely named ticktest) left it,
        # leave it — deleting a dir this test did not create is the
        # archive-before-delete anti-pattern in miniature.
        if created_live_agent_dir and live_agent_dir.exists():
            shutil.rmtree(live_agent_dir, ignore_errors=True)


# ─────────────────────────────────────────────────────────────────────────────
# Outcome 3 (HAZARD): watchdog-prev-state.json is written atomically
# ─────────────────────────────────────────────────────────────────────────────

def test_state_save_is_atomic_tmp_replace(tmp_path, monkeypatch):
    """The HAZARD  names: confirm the state write is .tmp + os.replace
    so a tick that timed out or was killed leaves the file VALID (either the old whole
    file or the new whole file, never a torn prefix).

    This pins the MECHANISM, not just the outcome: a regression to a direct
    open+write on state_path would pass the incident test above (nothing
    kills the process there) but reintroduce the torn-write class. The
    assertion is on the write path itself, monkeypatched at the exact seam
    os.replace performs the swap."""
    ctx = _ctx(tmp_path, body_role="worker")
    real_build = wd.build_probes

    def build_with_observable_save(c):
        probe = _FakeProbe(name="observable", events=[])
        # Record every state_path write the tick performs, by watching the
        # tmp file appear and the final file change under us.
        return [probe]

    monkeypatch.setattr(wd, "build_probes", build_with_observable_save)
    state = tmp_path / "session" / "watchdog-prev-state.json"
    log = tmp_path / "watchdog.jsonl"

    # Seed: a first tick with no prior state file.
    _write_state(state, {"prior": {"n": 1}})
    prior_bytes = state.read_bytes()

    tmp_path_seen = []

    real_open = open

    def watch_open(file, mode="r", *a, **kw):
        if str(file).endswith("watchdog-prev-state.json.tmp"):
            tmp_path_seen.append(str(file))
        return real_open(file, mode, *a, **kw)

    monkeypatch.setattr(wd, "open", watch_open, raising=False)
    wd.run_tick(ctx, log, state)

    assert tmp_path_seen, (
        "run_tick never opened a .tmp state file — the atomic "
        ".tmp + os.replace write path is gone; a killed tick could now "
        "leave a torn watchdog-prev-state.json")
    # Final file is valid JSON (the whole old or whole new, never torn).
    saved = json.loads(state.read_text(encoding="utf-8"))
    assert isinstance(saved, dict)
    # No leftover tmp.
    assert not state.with_suffix(state.suffix + ".tmp").exists()


def test_state_file_valid_if_save_crashes_before_rename(tmp_path, monkeypatch):
    """Stronger HAZARD proof (), at the seam that actually matters: the save is
    .tmp + os.replace, so a crash anywhere BEFORE the rename (the window in
    which the incident's hung tick lived, and the only window a torn write is
    possible) leaves the previous state file COMPLETE and valid.

    A direct open()+write() on the state path would have no such property: a
    crash mid-write leaves a truncated file that json.load rejects on the
    next tick, silently resetting every probe's baseline. This test pins the
    rename-window guarantee by forcing os.replace to fail and asserting the
    old file is byte-for-byte the prior state."""
    ctx = _ctx(tmp_path, body_role="worker")
    monkeypatch.setattr(wd, "build_probes", lambda c: [_FakeProbe(name="ok")])
    state = tmp_path / "session" / "watchdog-prev-state.json"
    log = tmp_path / "watchdog.jsonl"
    seed = {"git-drift": {"consecutive_breach": 3}, "prior": {"n": 1}}
    _write_state(state, seed)
    prior_bytes = state.read_bytes()

    # Simulate a crash in the rename window: os.replace never happens.
    def boom(*a, **k):
        raise OSError("simulated crash before rename")
    monkeypatch.setattr(wd.os, "replace", boom)

    # run_tick's save is wrapped in try/except OSError, so it logs and
    # continues — the tick itself stays fail-open.
    wd.run_tick(ctx, log, state)

    # The state file is EXACTLY the prior bytes: the crash-before-rename left
    # it untouched (the partial write, if any, went to the .tmp name).
    assert state.read_bytes() == prior_bytes
    assert json.loads(state.read_text(encoding="utf-8")) == seed
    # A .tmp may remain (harmless — different name, next save overwrites it),
    # but the state file itself is never torn.
    assert json.loads(state.read_text(encoding="utf-8")) == seed


# ─────────────────────────────────────────────────────────────────────────────
# Per-probe fail-open covers the EMIT step too, not only check()
# ─────────────────────────────────────────────────────────────────────────────

def _fired(probe_name):
    return wd.Event(probe=probe_name, event="fired", severity="info",
                    payload={}, include_processes=False,
                    summary=f"{probe_name} fired")


def test_emit_failure_for_one_probe_does_not_silence_the_others(
        tmp_path, monkeypatch, capsys):
    """Before the deadline work, run_tick's try/except wrapped probe.check()
    AND the emit loop, so a failure while WRITING one probe's event was logged
    to stderr and skipped. The deadline wrapper moved check() into a thread and
    left the emit loop bare: an OSError from emit_event (log dir unwritable,
    disk full, process listing raising) escaped run_tick, so every later probe
    stayed silent and watchdog-prev-state.json was never saved. A tick that is
    fail-open on a hang but fail-closed on a full disk is not fail-open.

    Pins the pre-deadline contract: the failure is logged, the other probes
    still emit, and the state file is still saved."""
    ctx = _ctx(tmp_path, body_role="worker")
    monkeypatch.setattr(wd, "build_probes", lambda c: [
        _FakeProbe(name="first", events=[_fired("first")]),
        _FakeProbe(name="second", events=[_fired("second")]),
    ])
    emitted = []

    def flaky_emit(c, log_path, event):
        if event.probe == "first":
            raise OSError("simulated log write failure")
        emitted.append(event.probe)

    monkeypatch.setattr(wd, "emit_event", flaky_emit)
    state = tmp_path / "session" / "watchdog-prev-state.json"
    log = tmp_path / "watchdog.jsonl"

    transitions = wd.run_tick(ctx, log, state)  # must not raise

    assert emitted == ["second"]
    assert transitions == 1
    assert ("agent-watchdog: first check raised OSError: "
            "simulated log write failure") in capsys.readouterr().err
    assert set(json.loads(state.read_text(encoding="utf-8"))) == {"first", "second"}


def test_deadline_event_write_failure_does_not_stop_the_tick(
        tmp_path, monkeypatch, capsys):
    """The same escape, one seam earlier: _check_with_deadline emits the
    `tick_probe_deadline` event itself, so a failed write of THAT event must
    also be absorbed per probe. A hung probe plus an unwritable log is the
    degraded box this bound exists for; it must still skip the hanger, run the
    probe after it and save the state file."""
    ctx = _ctx(tmp_path, body_role="worker")
    monkeypatch.setattr(wd, "build_probes", lambda c: [
        _FakeProbe(name="hanger", hang_s=3.0),
        _FakeProbe(name="later", events=[_fired("later")]),
    ])
    emitted = []

    def flaky_emit(c, log_path, event):
        if event.probe == "tick":
            raise OSError("simulated log write failure")
        emitted.append(event.probe)

    monkeypatch.setattr(wd, "emit_event", flaky_emit)
    monkeypatch.setenv("AGENT_WATCHDOG_PROBE_DEADLINE_S", "0.5")
    monkeypatch.setenv("AGENT_WATCHDOG_TICK_DEADLINE_S", "10")
    state = tmp_path / "session" / "watchdog-prev-state.json"
    log = tmp_path / "watchdog.jsonl"

    transitions = wd.run_tick(ctx, log, state)  # must not raise

    assert emitted == ["later"]
    assert transitions == 1
    assert ("agent-watchdog: hanger check raised OSError: "
            "simulated log write failure") in capsys.readouterr().err
    assert set(json.loads(state.read_text(encoding="utf-8"))) == {"hanger", "later"}
