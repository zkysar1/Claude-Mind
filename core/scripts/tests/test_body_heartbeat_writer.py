"""Per-Body heartbeat WRITER in heartbeat-tick.sh — .

The reader half (`_same_box_body_is_live` in the claim endpoint) is pinned by
test_claim_worker_vs_worker.py, which seeds the heartbeat file directly. That
proves the FUNCTION and says nothing about the WIRING (guard-1943): with no
writer the reader returns False on every call and the whole fix is inert in
production, while every reader test stays green. This file pins the writer.

WHY heartbeat-tick.sh IS THE RIGHT WRITER (rb-4589): a liveness heartbeat must
be supervisor-emitted and UNCONDITIONAL, never piggybacked on a discretionary
step. This script is called once per aspirations-loop iteration (Phase -0.5),
once from /start, and every 60s from interruptible-sleep.sh during long waits —
so a Body that is alive but idle still reports fresh.

WHAT THESE TESTS PIN:
  1. a bound Body gets agents/<agent>/sessions/<SID>/body-heartbeat, and the
     mtime ADVANCES on a second tick (it is a heartbeat, not a create-once
     marker — a create-once file would read fresh forever and wedge the goal).
  2. the agent-wide runner-heartbeat still advances in the same tick. The body
     write must not displace or short-circuit it.
  3. no MIND_SID -> no body write, and the rest of the tick still runs. An
     unbound call must not abort the script (`set -euo pipefail` is active).
  4. session dir ABSENT -> no write and NO mkdir. /start owns session-dir
     creation; inventing one here is what path-resolution.md L1 refuses, and
     the absent file is the fail-open direction the reader depends on.

HERMETIC (g-306-206): every test stages a RELOCATED PROJECT_ROOT and drives the
tick from there. The MIND_AGENT_DIR seam alone is NOT enough and never was —
`session-state-get.sh` is IRREDUCIBLY LOCAL and derives PROJECT_ROOT from its
OWN location (`$0/../..`), honoring no seam but MIND_AGENT. So under the seam
alone the IDLE gate reads the REAL box's agent-state: these tests passed on a
live-RUNNING box and went red on any IDLE box — including every cross-box worker
box, which is IDLE by design. Machine state, not code, decided the colour.
Relocating is the only lever, and test 5 already proved it (g-306-208); this
file now applies it uniformly.

Two properties follow, and both are load-bearing:
  - the staged root COPIES scripts, never symlinks them (guard-2534). _paths.sh
    derives PROJECT_ROOT with a logical cd+pwd, which does NOT resolve symlinks,
    while _paths.py uses Path(__file__).resolve(), which DOES — so a symlinked
    core/scripts silently addresses the tmp root from bash and the REAL repo
    from Python. Copying also removes the os.symlink privilege dependency that
    made test 5 SKIP on Windows without developer mode; a skip is not a pass,
    and the worker boxes are exactly where this coverage matters.
  - the shared-store writers are stubbed to no-ops, so NOTHING here reaches the
    real world. guard-2484 permits driving them under the BOUND agent name
    (the side effect equals a normal tick), but not needing that permission is
    strictly better: it also closes the RESIDUAL noted below, since a defaulted
    write key cannot matter when there is no shared write to key.

STORAGE_BACKEND=local (guard-955) keeps any remaining downstream write off a
remote store.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _runtime_bash import BASH, bash_cmd  # noqa: E402

# parents: [0]=tests [1]=scripts [2]=core [3]=repo root. Absolute script path
# so the run does not depend on cwd resolution.
REPO = Path(__file__).resolve().parents[3]
SCRIPT = str(REPO / "core" / "scripts" / "heartbeat-tick.sh")
SID = "88888888-9999-aaaa-bbbb-888888888888"

# Deliberately the BOUND agent, not a literal name and not a synthetic one.
# MIND_AGENT_DIR redirects the agent DIR to tmp, but heartbeat-tick's
# team-state write is keyed on the agent NAME and lands in the REAL world
# regardless (MIND_WORLD does not redirect it — measured). So a synthetic name
# creates a permanent phantom agent row in the shared store, and a partner's
# name would forge a heartbeat on their behalf. The bound agent's own row is
# the one this script legitimately advances every iteration, so using it makes
# the side effect identical to a normal tick: no phantom, no forgery.
# NO LITERAL FALLBACK. `os.environ.get("MIND_AGENT") or "<name>"` silently
# reintroduced the very forgery this comment argues against (zeta fresh-eyes-code
# finding zeta-fec-agent-fallback-forges-liveness-202608030740, guard-2484): on an
# UNBOUND run the tick would execute AS that literal agent and stamp
# agent_status.<name>.last_active = now in the SHARED world. That is the one
# direction check-team-state-before-silent.md rule 5 says never to get wrong — a
# FRESH last_active is positive evidence of life, so a forged one makes a DEAD
# agent read as alive (a stale value is merely ambiguous).
# LATENT rather than live: pytest collects this file, so under run-full-suite.sh
# it inherits hook-injected MIND_AGENT.
#
# THE SKIP BELOW IS CURRENTLY UNREACHABLE UNDER PYTEST, and saying so is the
# point — measured 2026-08-04, not assumed. conftest.py selects an agent when
# MIND_AGENT is unset ("honor an externally-set MIND_AGENT if present, else
# pick the first available agent"), so by the time this module is imported the
# var is always populated. `env -u MIND_AGENT python3 -c ...` returns None,
# confirming the re-supply is conftest and not the shell.
# So removing the literal does NOT by itself close the forgery hole; it removes
# the hardcoded name (never default a shared-store write key to a literal agent)
# and installs a loud failure for any path that ever reaches here unbound.
# RESIDUAL — CLOSED for this file by , and the reason generalises. The
# note here used to read: conftest's "first available agent" is a defaulted write
# key one layer up, so on a box where that agent is not the running one, tests 1-4
# still stamp agent_status.<that-agent>.last_active. That is still true of conftest
# and still belongs in conftest — but it can no longer bite HERE, because the
# staged root stubs every shared-store writer to a no-op. A defaulted write key is
# harmless when there is no write to key. AGENT now names only a tmp directory.
AGENT = os.environ.get("MIND_AGENT")
if not AGENT:
    import pytest

    pytest.skip(
        "MIND_AGENT unset — refusing to run unbound. This test drives the real "
        "heartbeat-tick.sh, whose team-state write is keyed on the agent NAME and "
        "lands in the SHARED world regardless of MIND_AGENT_DIR/MIND_WORLD "
        "(guard-2484). Defaulting to a literal name here would forge a partner-"
        "visible liveness heartbeat. Since g-306-206 this is DEFENCE IN DEPTH "
        "rather than the operative guard: _stage_root stubs the shared-store "
        "writers it knows about (team-state-update, live-phase-emit, runner-claim) "
        "to no-ops, so a defaulted name would key no write. The skip stays because "
        "that list is enumerated, not derived — it holds only for the writers "
        "someone remembered, and a forged partner-visible heartbeat is not a "
        "failure mode worth risking on an enumeration.",
        allow_module_level=True,
    )


def _stub(path: Path, body: str) -> None:
    """A tiny executable bash stub at `path`."""
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _stage_root(tmp: Path, *, with_session_dir: bool,
                state: str = "RUNNING") -> tuple[Path, Path]:
    """A relocated PROJECT_ROOT whose agent-state the test actually controls.

    Returns (root, agent_dir).

    `state` defaults to RUNNING (the REDUCER's shape); pass "IDLE" for the
    cross-box WORKER shape — see test 5.

    WHY RELOCATE AT ALL: MIND_AGENT_DIR redirects the agent DIR, but the IDLE
    gate calls `session-state-get.sh`, which derives PROJECT_ROOT from its own
    location and honors no seam but MIND_AGENT. Under the seam alone the gate
    reads the REAL box's state, so these tests were decided by the machine they
    ran on. Relocating the SCRIPT is the only thing that moves the file the gate
    reads. Both seams are still set, because they cover different things: the
    root moves the state read, MIND_AGENT_DIR moves the heartbeat writes.

    COPY, NEVER SYMLINK (guard-2534): _paths.sh resolves PROJECT_ROOT with a
    logical cd+pwd (symlinks NOT resolved) while _paths.py uses
    Path(__file__).resolve() (symlinks resolved), so a symlinked core/scripts
    puts the bash half on the tmp root and the Python half on the REAL repo,
    silently. Copying also drops the os.symlink privilege dependency that made
    this file's IDLE test SKIP on Windows without developer mode.

    Only the two scripts the tick genuinely needs are copied. Every sibling it
    shells out to is STUBBED to a no-op — deliberately, not for speed: those are
    the writes that escape every seam. `team-state-update.sh` writes
    agent_status.<name> into the REAL world regardless of MIND_AGENT_DIR and
    MIND_WORLD (guard-2484), so stubbing it is what makes this file's HERMETIC
    claim literally true rather than merely permitted.
    """
    root = tmp / "root"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("heartbeat-tick.sh", "_paths.sh"):
        shutil.copy2(REPO / "core" / "scripts" / name, scripts / name)
    _stub(scripts / "session-state-get.sh", f"echo {state}")
    # No-op the shared-store writers. Each call site in heartbeat-tick.sh is
    # `|| true` guarded, so ABSENT files would also "work" — but then the
    # isolation would rest on those guards staying in place, and a stub says
    # what is meant. runner-claim.sh only fires under own-cloud; stubbed anyway
    # so STORAGE_BACKEND is not the only thing standing between a test and DDB.
    for name in ("team-state-update.sh", "live-phase-emit.sh", "runner-claim.sh"):
        _stub(scripts / name, "exit 0")

    adir = root / "agents" / AGENT
    (adir / "session").mkdir(parents=True, exist_ok=True)
    # Seeded for realism and for the stub above to agree with; the gate reads
    # the stub, so this file is documentation rather than the deciding input.
    (adir / "session" / "agent-state").write_text(state, encoding="utf-8")
    if with_session_dir:
        (adir / "sessions" / SID).mkdir(parents=True, exist_ok=True)
    return root, adir


def _tick(root: Path, agent_dir: Path, *,
          sid: str | None, args: tuple[str, ...] = (),
          harness_env: dict | None = None,
          extra_env: dict | None = None,
          bash: str | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    if extra_env is not None:
        # Environment the TEST decides (e.g. GIT_CEILING_DIRECTORIES pinning git
        # discovery to the staged root). Applied after the harness drop below so
        # it can never be silently overridden.
        env.update(extra_env)
    if harness_env is not None:
        # The harness variables rt_judge_provenance reads (). The
        # launching shell's own are dropped first, so the test, not the box it
        # runs on, decides which harness the tick sees.
        for _var in ("CLAUDECODE", "ZAKCODE_MODEL", "ZAKCODE_SESSION"):
            env.pop(_var, None)
        env.update(harness_env)
    env["STORAGE_BACKEND"] = "local"
    env["MIND_AGENT"] = AGENT
    # MIND_AGENT_DIR is the PUBLIC name of the seam (_paths.sh copies it into
    # the internal _AGENT_DIR_OVERRIDE). Setting the internal name has no
    # effect at all — the tick then resolves the REAL agent dir and writes a
    # live agent's heartbeat, which is how this test first ran.
    env["MIND_AGENT_DIR"] = str(agent_dir)
    # DERIVE the world/meta isolation instead of enumerating it. The staged root
    # has no local-paths.conf and no .mind-data/, so without these two lines
    # _paths.sh falls through to the INHERITED MIND_WORLD/MIND_META -- the
    # launching shell's production world (guard-2337: that env is launch-shape
    # dependent, and a live agent's shell exports it). heartbeat-tick.sh happens
    # to reference neither today (measured: 0 hits for WORLD_PATH/META_PATH), so
    # the stubs above are currently sufficient -- but that makes hermeticity rest
    # on an enumerated stub list staying complete. Pinning the roots makes a
    # future direct $WORLD_PATH write land in tmp instead of production.
    # Rooted off the `root` PARAMETER, never a .parent chain off agent_dir --
    # that chain is the  off-by-one class (CLAUDE.md's third audit
    # grep), and here a miscount would silently place the tmp world one level
    # ABOVE the staged root.
    for _var, _sub in (("MIND_WORLD", "world"), ("MIND_META", "meta")):
        _p = root / _sub
        _p.mkdir(parents=True, exist_ok=True)
        env[_var] = str(_p)
    if sid is None:
        env.pop("MIND_SID", None)
    else:
        env["MIND_SID"] = sid
    cmd = bash_cmd(str(root / "core" / "scripts" / "heartbeat-tick.sh"), *args)
    if bash is not None:
        cmd[0] = bash  # a test that stubs a tool bash already finds picks its own bash (_stubs_first_on_path)
    return subprocess.run(cmd, cwd=str(root), env=env,
                          capture_output=True, text=True, timeout=180)


def _body_hb(agent_dir: Path) -> Path:
    return agent_dir / "sessions" / SID / "body-heartbeat"


# --- 1. the writer writes, and the mtime ADVANCES ---------------------------
def test_body_heartbeat_written_and_advances():
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True)
        r1 = _tick(root, adir, sid=SID)
        hb = _body_hb(adir)
        assert hb.exists(), (
            "a bound Body must get a per-Body heartbeat; without it the claim "
            f"CAS reads every live worker as dormant. stderr={r1.stderr[-400:]}")
        first = hb.stat().st_mtime
        # Backdate, then tick again: a heartbeat must ADVANCE, where a
        # create-once marker would read fresh forever and wedge the goal.
        old = time.time() - 3600
        os.utime(hb, (old, old))
        _tick(root, adir, sid=SID)
        assert hb.stat().st_mtime > old, (
            "the second tick must ADVANCE the body heartbeat mtime -- a "
            "create-once file would report a crashed Body as alive forever")
        assert first > 0


# --- 2. the agent-wide heartbeat is not displaced ---------------------------
def test_agent_wide_heartbeat_still_advances():
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True)
        runner = adir / "session" / "runner-heartbeat"
        runner.write_text("", encoding="utf-8")
        old = time.time() - 3600
        os.utime(runner, (old, old))
        _tick(root, adir, sid=SID)
        assert runner.stat().st_mtime > old, (
            "the per-Body write must not displace or short-circuit the "
            "agent-wide runner-heartbeat touch")


# --- 3. unbound call: no body write, and the tick still completes -----------
def test_no_sid_skips_body_write_without_aborting():
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True)
        runner = adir / "session" / "runner-heartbeat"
        runner.write_text("", encoding="utf-8")
        old = time.time() - 3600
        os.utime(runner, (old, old))
        r = _tick(root, adir, sid=None)
        assert not _body_hb(adir).exists(), (
            "no MIND_SID means no Body identity -- nothing to write")
        assert runner.stat().st_mtime > old, (
            "an unbound call must still complete the rest of the tick; under "
            f"`set -euo pipefail` a bad guard would abort. stderr={r.stderr[-400:]}")


# --- 4. absent session dir: no write, and NO mkdir --------------------------
def test_absent_session_dir_is_not_created():
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=False)
        runner = adir / "session" / "runner-heartbeat"
        runner.write_text("", encoding="utf-8")
        old = time.time() - 3600
        os.utime(runner, (old, old))
        r = _tick(root, adir, sid=SID)
        assert not (adir / "sessions" / SID).exists(), (
            "the tick must NEVER create a session dir -- /start owns that, and "
            "inventing one for an unbound SID is what path-resolution.md L1 "
            "refuses")
        assert not _body_hb(adir).exists()
        assert runner.stat().st_mtime > old, (
            "the rest of the tick must still run when the session dir is "
            f"absent. stderr={r.stderr[-400:]}")


# --- 5. IDLE box: body heartbeat STILL written, agent-wide one still refused -
def test_idle_box_writes_body_heartbeat_but_not_agent_wide():
    """The cross-box WORKER shape ().

    Tests 1-4 all seed agent-state=RUNNING, which is the REDUCER's shape. A
    cross-box worker Body never flips agent-state, so its box is IDLE BY
    DESIGN — and the state gate's `exit 2` used to fire before the per-Body
    write was reached. The per-SID liveness signal was therefore absent on
    exactly the box exposed to a claim pop, while all four tests above stayed
    green. Textbook guard-1479: a write below an early short-circuit passes
    every correctness check and still never runs in production.

    This test pins BOTH halves of the fix, and the second half is what keeps
    the hoist honest:
      - the per-Body heartbeat IS written on an IDLE box, and
      - the agent-WIDE runner-heartbeat is STILL refused there.
    The gate exists to stop `runner-heartbeat` going fresh against IDLE (the
    alpha-2026-05-13 heartbeat_without_running desync, guard-543). Hoisting the
    per-SID write must not weaken that. If a future edit hoists the agent-wide
    touch too, the second assertion fails.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        # The IDLE shape comes from _stage_root, which relocates PROJECT_ROOT
        # and stubs the state reader — the same mechanism this test pioneered
        # under , now shared by all five (). It staged by
        # SYMLINK and skipped where os.symlink needs privilege; both are fixed
        # in the helper (guard-2534, and a skip is not a pass on the very
        # worker boxes this test exists for).
        root, adir = _stage_root(Path(tmpd), with_session_dir=True,
                                 state="IDLE")
        runner = adir / "session" / "runner-heartbeat"
        runner.write_text("", encoding="utf-8")
        old = time.time() - 3600
        os.utime(runner, (old, old))

        r = _tick(root, adir, sid=SID)

        assert (adir / "sessions" / SID / "body-heartbeat").exists(), (
            "a bound Body on an IDLE box MUST still get a per-Body heartbeat -- "
            "a cross-box worker is IDLE by design, so this is the exact box "
            "where the stranded-claim sweep can pop a live claim. "
            f"rc={r.returncode} stderr={r.stderr[-400:]}")

        assert runner.stat().st_mtime == old, (
            "the agent-WIDE runner-heartbeat must STILL be refused on an IDLE "
            "box -- that gate prevents the heartbeat_without_running desync "
            "(guard-543) and the per-Body hoist must not weaken it")

        assert r.returncode == 2, (
            "the state gate must still REFUSE (exit 2) on an IDLE box; the "
            f"hoist only moves the per-SID write above it. rc={r.returncode}")


# --- 5b. a worker on the reducer's box never advances its signal ()
#
# The state gate refuses only a CROSS-BOX worker (IDLE by design). A worker on the
# reducer's own box reads agent-state=RUNNING, and three callers run the tick with no
# flag: worker-cycle-preamble.sh, execution-diary.py and interruptible-sleep.sh.
OTHER_SID = "11111111-2222-3333-4444-555555555555"


def _stage_running_box(tmp: Path, *, forked: bool, runner_sid: str | None):
    """A RUNNING box with an hour-old runner heartbeat; the claim renewal records its calls.

    `forked` gives SID a worker Body's forked working memory; `runner_sid` fills the
    runner slot (None leaves it empty).
    """
    root, adir = _stage_root(tmp, with_session_dir=True)
    _stub(root / "core" / "scripts" / "runner-claim.sh",
          'echo "$*" >> "$(dirname "$0")/runner-claim.calls"')
    if forked:
        (adir / "sessions" / SID / "working-memory.yaml").write_text("{}\n", encoding="utf-8")
    if runner_sid is not None:
        (adir / "session" / "running-session-id").write_text(runner_sid + "\n", encoding="utf-8")
    runner = adir / "session" / "runner-heartbeat"
    runner.write_text("", encoding="utf-8")
    old = time.time() - 3600
    os.utime(runner, (old, old))
    return root, adir, runner, old


@pytest.mark.parametrize("runner_sid", [OTHER_SID, None])
def test_a_worker_on_the_reducers_box_never_advances_its_heartbeat_or_claim(runner_sid):
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir, runner, old = _stage_running_box(Path(tmpd), forked=True, runner_sid=runner_sid)
        r = _tick(root, adir, sid=SID)
        assert runner.stat().st_mtime == old, (
            "a worker Body advanced the runner heartbeat, so a dead reducer would keep "
            f"looking alive. rc={r.returncode} stderr={r.stderr[-400:]}")
        assert not (root / "core" / "scripts" / "runner-claim.calls").exists(), (
            "a worker Body renewed the reducer's claim")
        assert _body_hb(adir).exists(), "the worker's own heartbeat must still be written"
        assert r.returncode == 2 and "this Body is a worker" in r.stderr, (
            f"rc={r.returncode} stderr={r.stderr[-400:]}")


@pytest.mark.parametrize("forked,runner_sid,args", [
    (False, SID, ()),                   # the reducer
    (False, OTHER_SID, ()),             # a stale runner slot alone never silences a reducer
    (True, SID, ()),                    # a forked session that holds the runner slot
    (True, None, ("--bypass-state",)),  # /start's seed, written before the runner slot
])
def test_the_runner_signal_still_advances_for_every_other_caller(forked, runner_sid, args):
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir, runner, old = _stage_running_box(Path(tmpd), forked=forked, runner_sid=runner_sid)
        r = _tick(root, adir, sid=SID, args=args)
        assert runner.stat().st_mtime > old, f"rc={r.returncode} stderr={r.stderr[-400:]}"
        assert (root / "core" / "scripts" / "runner-claim.calls").exists(), (
            f"the claim renewal did not run. stderr={r.stderr[-400:]}")


# --- 6. the carrier carries body_state () --------------------------
#
# THE THIRD WRITER. body-manifest.set_state/park_body/resume_body mirror the
# state on TRANSITION, and their tests cover that. This one covers the writer
# that keeps a LIVE Body's carrier current, which is the larger population: if
# it silently stopped stamping, every running Body would read
# `stale_state_unknown` on the peer side, the between-units stall verdict would
# never fire again, and NOTHING would go red -- the detector would return to the
# blindness  closed, silently. Exercised through the real script in a
# staged root, because that is the only shape that proves the shell quoting and
# the YAML extraction actually work (guard-920).

def _carrier(agent_dir: Path) -> Path:
    return agent_dir / "session" / f"body-heartbeat-{SID}.json"


def _write_manifest(agent_dir: Path, state: str) -> None:
    (agent_dir / "sessions" / SID).mkdir(parents=True, exist_ok=True)
    (agent_dir / "sessions" / SID / "body-manifest.yaml").write_text(
        # Single-quoted, which is how _render_manifest actually emits it --
        # the extraction has to strip those, and a test using bare values
        # would pass against an extractor that cannot.
        f"unit_key: '{SID}'\nbody_state: '{state}'\nrole: 'worker'\n",
        encoding="utf-8")


def test_carrier_carries_the_body_state_from_the_manifest():
    import json
    # Live states only. A CLOSED Body's carrier is stamped by its close
    # (_mirror_state_to_carrier), and the tick writes nothing after that: see
    # test_a_closed_body_writes_no_liveness below.
    for state in ("active", "parked"):
        with tempfile.TemporaryDirectory() as tmpd:
            root, adir = _stage_root(Path(tmpd), with_session_dir=True)
            _write_manifest(adir, state)
            r = _tick(root, adir, sid=SID)
            c = _carrier(adir)
            assert c.exists(), f"no carrier written. stderr={r.stderr[-400:]}"
            doc = json.loads(c.read_text(encoding="utf-8"))
            assert doc["body_state"] == state, (
                f"carrier lost the manifest's body_state ({state!r}); the peer "
                f"stall probe then cannot tell a closed Body from a dead one. "
                f"doc={doc}")
            # The pre-existing contract must survive the added field.
            assert doc["sid"] == SID
            assert doc["ts"], "the timestamp decides staleness and must remain"


def test_carrier_is_valid_json_with_an_absent_manifest():
    """FAIL-OPEN. A Body with no readable manifest still gets a well-formed
    carrier with an EMPTY state -- which the reader renders
    `stale_state_unknown` (never alerts), so a manifest problem can never be
    reported as a stall on its own."""
    import json
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True)
        # deliberately no body-manifest.yaml
        r = _tick(root, adir, sid=SID)
        c = _carrier(adir)
        assert c.exists(), f"no carrier written. stderr={r.stderr[-400:]}"
        doc = json.loads(c.read_text(encoding="utf-8"))  # must still parse
        assert doc["body_state"] == ""
        assert doc["sid"] == SID


# --- 6b. a CLOSED Body writes no liveness (2026-10-07) ----------------------
#
# A closed Body's session can stay open, and every tick would keep its carrier
# fresh. Every carrier reader trusts freshness before state, so the ended Body
# would read as live (heartbeat-tick.sh says which readers act on that). The
# close stamps the carrier itself, so after it the tick writes nothing.

def _closed_states() -> tuple:
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "body_manifest", REPO / "core" / "scripts" / "body-manifest.py")
    bm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bm)
    return bm.CLOSED_STATES


def test_the_tick_closed_state_grep_is_body_manifests_closed_set():
    import re
    text = Path(SCRIPT).read_text(encoding="utf-8")
    m = re.search(r"\^body_state: .*?\(([^)]*)\)", text)
    assert m, "heartbeat-tick.sh's closed-state grep not found -- it moved or was renamed"
    assert sorted(m.group(1).split("|")) == sorted(_closed_states()), (
        "heartbeat-tick.sh's closed set drifted from body-manifest CLOSED_STATES: a "
        "new closed state would keep ticking, so the ended Body reads as live")


def _seed_closed_carrier(adir: Path, state: str) -> Path:
    """The carrier as a close leaves it: the state mirrored, the ts old."""
    import json
    c = _carrier(adir)
    c.write_text(json.dumps({"sid": SID, "ts": "2026-01-01T00:00:00",
                             "body_state": state}) + "\n", encoding="utf-8")
    return c


def test_a_closed_body_writes_no_liveness():
    """Each closed state leaves the carrier exactly as the close wrote it and
    touches no same-box heartbeat."""
    for state in _closed_states():
        with tempfile.TemporaryDirectory() as tmpd:
            root, adir = _stage_root(Path(tmpd), with_session_dir=True)
            _write_manifest(adir, state)
            c = _seed_closed_carrier(adir, state)
            before = c.read_bytes()
            r = _tick(root, adir, sid=SID)
            assert c.read_bytes() == before, (
                f"the tick refreshed a {state} Body's carrier: {c.read_text()}")
            assert not _body_hb(adir).exists(), (
                f"the tick touched a {state} Body's same-box heartbeat")
            assert "this Body is closed" in r.stderr, r.stderr[-400:]


def test_positive_control_an_open_body_in_the_same_shape_still_ticks():
    """guard-4166: the same staged root and seeded carrier with an ACTIVE manifest
    must still be written. With the closed check disabled, the test above goes red
    and this one stays green."""
    import json
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True)
        _write_manifest(adir, "active")
        c = _seed_closed_carrier(adir, "closed-pending-merge")
        _tick(root, adir, sid=SID)
        doc = json.loads(c.read_text(encoding="utf-8"))
        assert doc["body_state"] == "active" and doc["ts"] != "2026-01-01T00:00:00", doc
        assert _body_hb(adir).exists()


# --- 6a. harness: who is live, by harness () ----------------------
def _stage_runtime(root: Path) -> None:
    """The REAL _runtime.sh and the launcher it sources, so the tick resolves the
    harness through rt_judge_provenance exactly as it does on a Body."""
    for name in ("_runtime.sh", "_python_launcher.sh"):
        shutil.copy2(REPO / "core" / "scripts" / name, root / "core" / "scripts" / name)


def test_carrier_publishes_the_harness_it_runs_in():
    """The HIGH-goal pace forecast counts the live workers of each harness from
    these carriers. Each case drops the launching shell's harness variables and
    sets one, so a Claude Code shell running this test cannot decide it."""
    import json
    cases = (({"CLAUDECODE": "1"}, "claude-code"),
             ({"ZAKCODE_SESSION": "s"}, "zakcode"),
             ({"ZAKCODE_MODEL": "m"}, "zakcode"),
             ({}, ""))
    for env, want in cases:
        with tempfile.TemporaryDirectory() as tmpd:
            root, adir = _stage_root(Path(tmpd), with_session_dir=True)
            _stage_runtime(root)
            r = _tick(root, adir, sid=SID, harness_env=env)
            c = _carrier(adir)
            assert c.exists(), f"no carrier written. stderr={r.stderr[-400:]}"
            doc = json.loads(c.read_text(encoding="utf-8"))
            assert doc.get("harness") == want, (
                f"with {env or 'no harness variable'} the carrier says "
                f"{doc.get('harness')!r}, not {want!r}. doc={doc}")
            assert doc["sid"] == SID and doc["ts"], "the liveness fields must survive"


def test_carrier_without_a_resolver_still_parses_with_an_empty_harness():
    """FAIL-SAFE. When _runtime.sh cannot be sourced the harness is empty and the
    carrier stays valid JSON, so liveness never depends on the new field."""
    import json
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True)  # no _runtime.sh
        r = _tick(root, adir, sid=SID, harness_env={"CLAUDECODE": "1"})
        c = _carrier(adir)
        assert c.exists(), f"no carrier written. stderr={r.stderr[-400:]}"
        doc = json.loads(c.read_text(encoding="utf-8"))
        assert doc.get("harness") == "", doc
        assert doc["sid"] == SID


def test_a_malformed_harness_is_published_empty_and_the_carrier_still_parses():
    """The VALUE GUARD. The carrier is the Body's liveness signal, so the new field
    must never be able to break its JSON. A resolver value outside [a-z-] is
    published as empty, the way main_base is."""
    import json
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True)
        _stub(root / "core" / "scripts" / "_runtime.sh",
              "rt_judge_provenance() { RT_JUDGE_HARNESS='claude\"code'; }")
        r = _tick(root, adir, sid=SID)
        c = _carrier(adir)
        assert c.exists(), f"no carrier written. stderr={r.stderr[-400:]}"
        doc = json.loads(c.read_text(encoding="utf-8"))
        assert doc.get("harness") == "", doc
        assert doc["sid"] == SID


# --- 6b. main_base: the per-Body reader proof ( U23) ---------------
def _git_root_with_origin_main(root: Path) -> tuple[str, str]:
    """git-init `root` with origin/main at commit A and HEAD one local commit
    past it (B). That is the WORKER shape: HEAD is a local merge no other box
    can resolve, so a carrier that published HEAD would be unreadable fleet-wide.
    """
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
             "-c", "commit.gpgsign=false", *args],
            capture_output=True, text=True, check=True).stdout.strip()

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "a")
    base = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", base)
    git("commit", "-q", "--allow-empty", "-m", "b")
    return base, git("rev-parse", "HEAD")


def test_carrier_publishes_the_newest_origin_main_commit_its_checkout_contains():
    """`main_base` is what the store-cutover gate reads to ask whether THIS
    Body's checkout carries a seam commit. It is the origin/main ANCESTOR of
    HEAD, never HEAD: a worker's HEAD is a local merge. The last assertions feed
    the real writer's output through the real reader, so a rename on either side
    fails here rather than silently producing `no_main_base` fleet-wide."""
    import importlib.util
    import json
    from datetime import datetime

    if shutil.which("git") is None:
        import pytest
        pytest.skip("git unavailable")
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True, state="IDLE")
        base, head = _git_root_with_origin_main(root)
        assert base != head
        r = _tick(root, adir, sid=SID)
        c = _carrier(adir)
        assert c.exists(), f"no carrier written. stderr={r.stderr[-400:]}"
        doc = json.loads(c.read_text(encoding="utf-8"))
        assert doc["main_base"] == base, (
            f"the carrier must carry the newest origin/main commit the checkout "
            f"contains ({base}), not HEAD ({head}). doc={doc} stderr={r.stderr[-400:]}")
        # The fields every other reader keys on survive the added one.
        assert doc["sid"] == SID and doc["ts"] and doc["body_state"] == ""

        spec = importlib.util.spec_from_file_location(
            "scc_for_carrier_pin", REPO / "core" / "scripts" / "store-cutover-check.py")
        scc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scc)
        proved = []
        out = scc.evaluate_bodies(
            [{"agent": AGENT, "sid": SID, "doc": doc}],
            {"complete": True, "read_via": "authoritative"}, datetime.now(),
            lambda b: proved.append(b) or {"proven": True}, frozenset())
        assert proved == [base] and out["all_proven"] is True, out


def test_carrier_without_an_origin_main_ref_is_written_with_an_empty_main_base():
    """FAIL-OPEN and LOUD. A checkout that cannot name its origin/main base still
    publishes a well-formed carrier (liveness must never depend on git), with the
    field EMPTY, which the gate reads as `no_main_base` and refuses. The refusal
    is not silent: the tick says why on stderr (rb-400)."""
    import json

    if shutil.which("git") is None:
        import pytest
        pytest.skip("git unavailable")
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True, state="IDLE")
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)  # no origin/main
        r = _tick(root, adir, sid=SID)
        c = _carrier(adir)
        assert c.exists(), f"no carrier written. stderr={r.stderr[-400:]}"
        doc = json.loads(c.read_text(encoding="utf-8"))  # must still parse
        assert doc["main_base"] == ""
        assert doc["sid"] == SID and doc["ts"]
        assert "main_base not published" in r.stderr, r.stderr[-400:]


# A `git` that models native git.exe under an inherited MSYS_NO_PATHCONV=1
# (). With conversion off, the `/c/...` root a Git-Bash script holds
# reaches git.exe literally, so every PATH ARGUMENT (`-C <dir>`, `--git-dir=<dir>`)
# fails to resolve with the message the host logged, while discovery from the
# working directory is untouched. Measured on the host (read-only repro, same
# bash, only the variable differing): `git -C /c/<root> merge-base HEAD origin/main`
# -> "fatal: not a git repository (or any of the parent directories): .git" rc 128
# with the variable set, the 40-hex SHA without it. The shim reproduces that split
# on a box that has no MSYS to toggle.
_PATH_ARGUMENT_HOSTILE_GIT = '''for a in "$@"; do
  case "$a" in
    -C|--git-dir=*)
      echo "fatal: not a git repository (or any of the parent directories): .git" >&2
      exit 128;;
  esac
done
exec "$REAL_GIT" "$@"'''


def _hostile_git(tmp: Path) -> tuple[dict, Path]:
    """(env, shim): the PATH and REAL_GIT that put the shim first, and its path."""
    bindir = tmp / "hostile-git-bin"
    bindir.mkdir()
    _stub(bindir / "git", _PATH_ARGUMENT_HOSTILE_GIT)
    return ({"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
             "REAL_GIT": shutil.which("git")}, bindir / "git")


def test_main_base_is_published_by_a_git_that_cannot_resolve_a_path_argument():
    """ — the CAUSE, pinned. On the Windows host every tick published
    `main_base: ""` because the Body's process had inherited MSYS_NO_PATHCONV=1,
    so `git -C "$PROJECT_ROOT"` handed native git the literal `/c/...` root and
    git changed into the drive-relative `C:\\c\\...` tree instead (a regrown
    phantom with no .git), then reported "not a git repository". `cd` is a bash
    builtin: MSYS resolves the root itself and git inherits the real working
    directory, so no path argument crosses the boundary.

    The first two assertions are the POSITIVE CONTROL (guard-2387): they prove
    the shim rejects the old call shape and passes the new one, so the carrier
    assertion cannot go green because the shim never bit."""
    import json

    if shutil.which("git") is None:
        import pytest
        pytest.skip("git unavailable")
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        root, adir = _stage_root(tmp, with_session_dir=True, state="IDLE")
        base, head = _git_root_with_origin_main(root)
        assert base != head
        env, shim = _hostile_git(tmp)

        shim_env = {**os.environ, **env}
        old_shape = subprocess.run(
            bash_cmd(str(shim), "-C", str(root), "merge-base", "HEAD", "origin/main"),
            env=shim_env, capture_output=True, text=True, timeout=60)
        assert old_shape.returncode == 128 and "not a git repository" in old_shape.stderr, (
            f"the shim must reject the path-argument shape or this test proves nothing. "
            f"rc={old_shape.returncode} stderr={old_shape.stderr[-300:]}")
        cwd_shape = subprocess.run(
            bash_cmd(str(shim), "merge-base", "HEAD", "origin/main"),
            cwd=str(root), env=shim_env, capture_output=True, text=True, timeout=60)
        assert cwd_shape.returncode == 0 and cwd_shape.stdout.strip() == base, (
            f"the shim must pass a working-directory call through. "
            f"rc={cwd_shape.returncode} out={cwd_shape.stdout[-200:]} err={cwd_shape.stderr[-200:]}")

        r = _tick(root, adir, sid=SID, extra_env=env)
        c = _carrier(adir)
        assert c.exists(), f"no carrier written. stderr={r.stderr[-400:]}"
        doc = json.loads(c.read_text(encoding="utf-8"))
        assert doc["main_base"] == base, (
            f"main_base must come from the working directory, not from a path argument "
            f"git cannot resolve. doc={doc} stderr={r.stderr[-400:]}")
        assert "main_base not published" not in r.stderr, r.stderr[-400:]


def test_core_hooks_path_is_published_by_a_git_that_cannot_resolve_a_path_argument():
    """ — the SAME cause at the second `git -C "$PROJECT_ROOT"` site.
    Under the inherited variable the hooksPath read returned nothing (rc 1, no
    error: outside a repository `git config --get` just finds no key) and the tick
    published `<host>:(unset)` for a box whose real value is `core/githooks` —
    a wrong value that reads like the visible failure value. Measured on the host
    in the same repro as the main_base call."""
    if shutil.which("git") is None:
        import pytest
        pytest.skip("git unavailable")
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        root, adir = _stage_root(tmp, with_session_dir=True, state="IDLE")
        _git_root_with_origin_main(root)
        subprocess.run(["git", "-C", str(root), "config", "core.hooksPath", "core/githooks"],
                       check=True)
        env, _shim = _hostile_git(tmp)
        r = _tick(root, adir, sid=SID, extra_env=env)
        stamp = adir / "session" / "hookspath-published"
        assert stamp.exists(), f"the hooksPath publish never ran. stderr={r.stderr[-400:]}"
        published = stamp.read_text(encoding="utf-8")
        assert published.endswith(":core/githooks"), (
            f"the published value must be the repository's own core.hooksPath, not "
            f"'(unset)'. published={published!r}")


# --- 7. the IDLE refusal is NOT stop-scoped () -------------------
def test_idle_refusal_is_not_stop_scoped():
    """A stop in progress must NOT buy an exemption from the IDLE gate.

    g-115-10040 measured a real defect: graceful-stop D1 sets IDLE, this
    script then refuses to tick, and a D4 running past the 3900 s lease
    threshold loses the runner claim — a stop that produced NO handoff.
    Three remedies were on the table and the SHIPPED one is D3.5, a
    standalone `runner-claim.sh heartbeat` in the stop sequence, which is
    state-blind and token-conditional. Candidate (a) — teach THIS gate to
    stand down while a stop-checkpoint is present — was REJECTED, because it
    trades a narrow stop-time gap for the fleet-wide desync hole guard-543
    exists to hold shut.

    WHY TEST 5 ABOVE CANNOT CATCH THAT REGRESSION. Test 5 stages no
    stop-checkpoint, so a gate rewritten as "refuse unless a stop is in
    progress" still refuses there and test 5 stays GREEN. This case stages
    the checkpoint, so it is the only thing in the repo that goes red if
    candidate (a) is ever implemented — which is exactly how a rejected
    remedy gets re-introduced later and reads as a tidy-up.

    heartbeat-tick.sh does not read stop-checkpoint.json today, and that is
    the property being pinned: the file's PRESENCE changes nothing.
    """
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True,
                                 state="IDLE")
        # The exact artifact a graceful stop leaves on disk between D1 and D7.
        (adir / "session" / "stop-checkpoint.json").write_text(
            '{"stop_started_at": "2026-09-15T17:07:35", "phase": "D4"}',
            encoding="utf-8")
        runner = adir / "session" / "runner-heartbeat"
        runner.write_text("", encoding="utf-8")
        old = time.time() - 3600
        os.utime(runner, (old, old))

        r = _tick(root, adir, sid=SID)

        assert r.returncode == 2, (
            "the IDLE desync gate must STILL refuse (exit 2) while a stop is "
            "in progress — the shipped remedy is graceful-stop D3.5 "
            "(runner-claim.sh heartbeat, state-blind and token-conditional), "
            "NOT a stop-scoped bypass here. "
            f"rc={r.returncode} stderr={r.stderr[-400:]}")
        assert "REFUSED" in r.stderr and "agent-state=IDLE" in r.stderr, (
            "the refusal must still announce itself with the desync-class "
            "signature; a silent exit 2 is indistinguishable from an "
            f"unrelated failure. stderr={r.stderr[-400:]}")
        assert runner.stat().st_mtime == old, (
            "the agent-WIDE runner-heartbeat must not be advanced under IDLE "
            "even mid-stop — that is the heartbeat_without_running desync "
            "(guard-543), and a stop is not an exemption from it")


# --- 8. --body-only PUBLISHES the carrier it wrote () ---------------
def _stub_runtime(root: Path, record: Path, *, reply: str = "", rc: int = 0) -> None:
    """A recording _runtime.sh in the staged root.

    The staged root copies only heartbeat-tick.sh and _paths.sh, so in tests
    1-7 the publish subshell's `source` fails and `|| true` swallows it. This
    stub records each rt_call argv beside the MIND_SID that rt_call forwards
    as the X-Mind-Sid header, and reaches no daemon. rt_url_encode is the
    identity here; the encoding is _runtime.sh's own contract. `reply` is the
    body rt_call prints and `rc` its exit status (the daemon's verdict, 8b).
    """
    reply_file = record.with_name(record.name + ".reply")
    reply_file.write_text(reply, encoding="utf-8")
    (root / "core" / "scripts" / "_runtime.sh").write_text(
        "rt_url_encode() { printf '%s' \"$1\"; }\n"
        "rt_call() { printf '%s|%s\\n' \"$*\" \"${MIND_SID:-}\" >> "
        f"'{record.as_posix()}'; cat '{reply_file.as_posix()}'; return {rc}; }}\n",
        encoding="utf-8")


def _calls(record: Path) -> list[str]:
    return record.read_text(encoding="utf-8").splitlines() if record.exists() else []


def test_body_only_tick_publishes_its_own_carrier():
    """THE FIX. The daemon's periodic sweep publishes only the carrier of the
    session its daemon was SPAWNED in. Measured 2026-09-27: on 3 of 10 worker
    boxes the live carrier never left the box, the stranded-claim sweep read it
    `absent` and released 3 live claims, and a second Body duplicated each goal.
    The --body-only tick, which the Bash hook spawns for every Body that is not
    the reducer, now publishes the carrier it just wrote, under its own sid."""
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True, state="IDLE")
        record = Path(tmpd) / "rt-calls.txt"
        _stub_runtime(root, record)
        r = _tick(root, adir, sid=SID, args=("--body-only",))
        assert r.returncode == 0, f"rc={r.returncode} stderr={r.stderr[-400:]}"
        assert _carrier(adir).exists(), f"no carrier. stderr={r.stderr[-400:]}"
        calls = _calls(record)
        assert len(calls) == 1, f"expected ONE publish, got {calls}"
        argv, sent_sid = calls[0].rsplit("|", 1)
        assert argv.startswith(
            "POST /v1/admin/owncloud-sync-file --query path="), argv
        assert argv.endswith(f"/session/body-heartbeat-{SID}.json"), (
            f"the publish must name THIS Body's carrier: {argv}")
        assert sent_sid == SID, (
            "rt_call forwards MIND_SID as X-Mind-Sid, and that header is the "
            "identity the endpoint admits; without it the push is refused "
            f"peer_agent on a worker box. sent={sent_sid!r}")


def test_full_tick_does_not_publish():
    """CONTROL. The reducer's full tick is unchanged: its box holds the agent's
    claim, so the sweep's own walk already publishes its carrier. The carrier
    assertion is the positive control that the tick ran at all."""
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True)
        record = Path(tmpd) / "rt-calls.txt"
        _stub_runtime(root, record)
        r = _tick(root, adir, sid=SID)
        assert _carrier(adir).exists(), f"no carrier. stderr={r.stderr[-400:]}"
        assert _calls(record) == []


def test_body_only_tick_without_a_bound_session_publishes_nothing():
    """CONTROL. No bound session dir means no carrier (test 4), so there is
    nothing of this Body's to publish."""
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=False, state="IDLE")
        record = Path(tmpd) / "rt-calls.txt"
        _stub_runtime(root, record)
        r = _tick(root, adir, sid=SID, args=("--body-only",))
        assert r.returncode == 0, f"rc={r.returncode} stderr={r.stderr[-400:]}"
        assert not _carrier(adir).exists()
        assert _calls(record) == []


# --- 8b. the carrier goes out in NATIVE form and the verdict is read () ---
#
# On a Windows shell the tick's $AGENT_DIR is an MSYS path (/c/...): the script
# sources _paths.sh and never _platform.sh. The daemon joined that drive-less path
# to the current drive, found it under no governed root and answered HTTP 200
# {pushed:0, reason:not_governed}; the tick dropped the verdict, so all 326
# publishes one box's four sessions made in a day went nowhere and a peer's
# stranded-claim sweep released live claims. A Linux box cannot reproduce the
# daemon half, so these tests pin what the SCRIPT owns: which path it sends and
# what it says when the answer is not a push. The platform is simulated with an
# inherited OSTYPE (rb-9910: bash keeps an inherited value, so either branch runs
# on either box) and the MSYS conversion setting is varied too (rb-12359: the loop
# exports MSYS_NO_PATHCONV=1, a direct call does not).

def _stub_cygpath(bindir: Path, log: Path) -> None:
    """A PATH `cygpath` that records its argv and maps `-m <p>` to `C:/stub<p>`.
    On a box that already has a real cygpath the stub cannot shadow it (Git Bash
    rebuilds PATH, guard-4445); the real one also answers in drive form."""
    bindir.mkdir(parents=True, exist_ok=True)
    _stub(bindir / "cygpath",
          f"printf '%s\\n' \"$*\" >> '{log.as_posix()}'\n"
          'if [ "$1" = "-m" ]; then printf \'C:/stub%s\' "$2"; else exit 2; fi')


def _published_path(record: Path) -> str:
    calls = _calls(record)
    assert len(calls) == 1, f"expected ONE publish, got {calls}"
    argv, _sid = calls[0].rsplit("|", 1)
    return argv.split("--query path=", 1)[1]


def _is_drive_form(p: str) -> bool:
    return len(p) > 2 and p[0].isalpha() and p[1:3] == ":/"


def test_a_windows_shell_publishes_the_carrier_in_native_form():
    """THE FIX, in both MSYS conversion shapes. OSTYPE=msys is the Windows branch;
    the path handed to rt_call must be a drive path, never the /c/... MSYS form
    the daemon cannot place under a governed root."""
    for shape in ({}, {"MSYS_NO_PATHCONV": "1"}):
        with tempfile.TemporaryDirectory() as tmpd:
            root, adir = _stage_root(Path(tmpd), with_session_dir=True, state="IDLE")
            record = Path(tmpd) / "rt-calls.txt"
            _stub_runtime(root, record, reply='{"ok": true, "pushed": 1, "errors": 0}')
            _stub_cygpath(Path(tmpd) / "bin", Path(tmpd) / "cygpath-calls.txt")
            r = _tick(root, adir, sid=SID, args=("--body-only",), extra_env={
                "OSTYPE": "msys",
                "PATH": f"{Path(tmpd) / 'bin'}{os.pathsep}{os.environ['PATH']}",
                **shape})
            assert r.returncode == 0, f"{shape}: rc={r.returncode} stderr={r.stderr[-400:]}"
            sent = _published_path(record)
            assert _is_drive_form(sent), (
                f"{shape}: a Windows shell must send the carrier as a drive path, "
                f"got {sent!r}")
            assert sent.endswith(f"/session/body-heartbeat-{SID}.json"), sent
            assert "carrier publish did not land" not in r.stderr, r.stderr[-400:]


def test_a_non_windows_shell_publishes_the_carrier_unconverted():
    """CONTROL (rb-2650). OSTYPE=linux-gnu is the branch a Linux or macOS box
    takes: the carrier goes out untouched and cygpath is never called, even when
    one is on PATH."""
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True, state="IDLE")
        record = Path(tmpd) / "rt-calls.txt"
        cyglog = Path(tmpd) / "cygpath-calls.txt"
        _stub_runtime(root, record, reply='{"ok": true, "pushed": 1, "errors": 0}')
        _stub_cygpath(Path(tmpd) / "bin", cyglog)
        r = _tick(root, adir, sid=SID, args=("--body-only",), extra_env={
            "OSTYPE": "linux-gnu",
            "PATH": f"{Path(tmpd) / 'bin'}{os.pathsep}{os.environ['PATH']}"})
        assert r.returncode == 0, f"rc={r.returncode} stderr={r.stderr[-400:]}"
        sent = _published_path(record)
        assert not _is_drive_form(sent), f"a non-Windows shell must not convert: {sent!r}"
        assert sent.endswith(f"/session/body-heartbeat-{SID}.json"), sent
        assert not cyglog.exists(), f"cygpath was called: {cyglog.read_text()!r}"


def test_a_windows_shell_without_cygpath_sends_the_carrier_and_stays_quiet():
    """CONTROL (rb-2650). The guard is `command -v`, so a shell that claims to be
    MSYS but has no cygpath publishes the carrier as it is and prints nothing about
    a missing command. Only a box without a real cygpath can build this shape."""
    import pytest
    if shutil.which("cygpath"):
        pytest.skip("this box has a real cygpath on PATH, so the absent-tool branch cannot be built")
    with tempfile.TemporaryDirectory() as tmpd:
        root, adir = _stage_root(Path(tmpd), with_session_dir=True, state="IDLE")
        record = Path(tmpd) / "rt-calls.txt"
        _stub_runtime(root, record, reply='{"ok": true, "pushed": 1, "errors": 0}')
        r = _tick(root, adir, sid=SID, args=("--body-only",), extra_env={"OSTYPE": "msys"})
        assert r.returncode == 0, f"rc={r.returncode} stderr={r.stderr[-400:]}"
        assert not _is_drive_form(_published_path(record))
        assert "cygpath" not in r.stderr, r.stderr[-400:]


# The daemon answers HTTP 200 whether or not it pushed (guard-5663), so the tick
# gates on pushed / in_sync and says one line for everything else. A local-backend
# no-op is expected there and stays silent. (label, reply, rc, expect a line, token)
_VERDICTS = (
    ("pushed", '{"ok": true, "pushed": 1, "in_sync": 0, "errors": 0}', 0, False, ""),
    ("in-sync", '{"ok": true, "pushed": 0, "in_sync": 1, "errors": 0}', 0, False, ""),
    ("local-backend",
     '{"backend": "local", "ok": true, "pushed": 0, '
     '"reason": "non-own-cloud backend \\u2014 local files are the store"}', 0, False, ""),
    ("not-governed",
     '{"ok": true, "pushed": 0, "in_sync": 0, "errors": 0, "reason": "not_governed"}',
     0, True, "not_governed"),
    ("all-zero-no-reason", '{"ok": true, "pushed": 0, "in_sync": 0, "errors": 0}',
     0, True, "none given"),
    ("failed", '{"ok": false, "error": "sync failed: boom"}', 0, True, "sync failed: boom"),
    ("pushed-with-error", '{"ok": false, "pushed": 1, "errors": 1}', 0, True, "errors=1"),
    ("daemon-down", "", 3, True, "rc=3"),
)


def test_the_tick_says_one_line_when_the_publish_did_not_land_and_still_exits_0():
    """Outcome 3, one case per verdict shape. Every case exits 0 (guard-141) and
    writes the carrier; only a publish that did not land speaks, once, naming the
    carrier and the reason."""
    for label, reply, rc, expect_line, token in _VERDICTS:
        with tempfile.TemporaryDirectory() as tmpd:
            root, adir = _stage_root(Path(tmpd), with_session_dir=True, state="IDLE")
            record = Path(tmpd) / "rt-calls.txt"
            _stub_runtime(root, record, reply=reply, rc=rc)
            r = _tick(root, adir, sid=SID, args=("--body-only",),
                      extra_env={"OSTYPE": "linux-gnu"})
            assert r.returncode == 0, f"{label}: rc={r.returncode} stderr={r.stderr[-400:]}"
            assert _carrier(adir).exists(), f"{label}: no carrier. stderr={r.stderr[-400:]}"
            lines = [ln for ln in r.stderr.splitlines()
                     if "carrier publish did not land" in ln]
            if not expect_line:
                assert lines == [], f"{label}: spoke on a landed publish: {lines}"
                continue
            assert len(lines) == 1, f"{label}: expected ONE line, got {lines}"
            assert f"body-heartbeat-{SID}.json" in lines[0], f"{label}: {lines[0]}"
            assert token in lines[0], f"{label}: {lines[0]}"


# --- 9. one tmp per writer () ---------------------------------------
#
# The carrier was written through ONE fixed `<carrier>.tmp` shared by every
# writer, so a second tick's `>` could empty the first tick's pending tmp and the
# first rename then published an empty carrier. The write happens inside the
# script, so the interleave is forced at the one external command on that path:
# a PATH `mv` stub that holds each rename until the test releases it. Each held
# rename is told apart by the body_state its own tmp carries.

def _stub_mv(bindir: Path, gate: Path, *, fail: bool = False) -> None:
    """A PATH `mv` that marks `at-mv-<body_state of its source>`, then either
    waits for `release-<same>` and renames with the real mv, or fails without
    renaming. The wait is bounded, so a test that never releases cannot hang."""
    real = shutil.which("mv")
    assert real, "no real mv on PATH to delegate to"
    body = ('src="${@: -2:1}"\n'
            "tag=$(sed -n 's/.*\"body_state\":\"\\([^\"]*\\)\".*/\\1/p' \"$src\" | head -1)\n"
            ': > "GATE/at-mv-${tag:-none}"\n')
    if fail:
        body += "exit 1"
    else:
        body += ('i=0\n'
                 'while [ ! -e "GATE/release-${tag:-none}" ] && [ "$i" -lt 200 ]; do '
                 'sleep 0.05; i=$((i + 1)); done\n'
                 'exec "REAL" "$@"')
    bindir.mkdir(parents=True, exist_ok=True)
    _stub(bindir / "mv", body.replace("GATE", gate.as_posix()).replace("REAL", real))


def _stubs_first_on_path(monkeypatch, bindir: Path) -> str:
    """Put `bindir` first on PATH for the tick and return the bash to run the tick under (guard-4445).

    On Windows bash_cmd's bash is Git's bin\\bash.exe launcher, which rebuilds PATH with /mingw64/bin and
    /usr/bin FIRST, so a stub of a tool bash already finds (mv) is never reached. Git's raw usr\\bin\\bash.exe
    keeps PATH as given; its own gap (rb-1472: no coreutils when usr\\bin is missing from PATH) is closed by
    listing usr\\bin right after the stubs. Elsewhere this is bash_cmd's own bash and PATH gains the stub dir."""
    bash, after_stubs = BASH, []
    if sys.platform == "win32":
        b = Path(BASH)
        raw = b if b.parent.parent.name.lower() == "usr" else b.parent.parent / "usr" / "bin" / "bash.exe"
        if raw.exists():
            bash, after_stubs = str(raw), [str(raw.parent)]
    monkeypatch.setenv("PATH", os.pathsep.join([str(bindir), *after_stubs, os.environ.get("PATH", "")]))
    return bash


def _tmps(agent_dir: Path) -> list[str]:
    return sorted(p.name for p in (agent_dir / "session").glob("body-heartbeat-*.json.tmp*"))


def test_two_concurrent_writers_each_keep_their_own_tmp(monkeypatch):
    """Writer A is held at its rename, then writer B writes. With the shared
    name, B's write replaced A's pending content: one tmp, holding B's state.
    With a per-process name both tmps survive intact, and after both renames the
    carrier parses and no tmp is left behind."""
    import json
    import threading
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        root, adir = _stage_root(tmp, with_session_dir=True, state="IDLE")
        _stub_runtime(root, tmp / "rt-calls.txt")
        gate = tmp / "gate"
        gate.mkdir()
        _stub_mv(tmp / "bin", gate)
        bash = _stubs_first_on_path(monkeypatch, tmp / "bin")
        results: dict = {}

        def run(tag: str) -> None:
            results[tag] = _tick(root, adir, sid=SID, args=("--body-only",), bash=bash)

        def wait_for(marker: str) -> None:
            deadline = time.time() + 60
            while not (gate / marker).exists():
                assert time.time() < deadline, f"no writer reached the rename ({marker}); {results}"
                time.sleep(0.05)

        a = threading.Thread(target=run, args=("a",))
        b = threading.Thread(target=run, args=("b",))
        try:
            _write_manifest(adir, "writer-a")
            a.start()
            wait_for("at-mv-writer-a")
            _write_manifest(adir, "writer-b")
            b.start()
            wait_for("at-mv-writer-b")
            held = {n: json.loads((adir / "session" / n).read_text(encoding="utf-8"))["body_state"]
                    for n in _tmps(adir)}
            assert sorted(held.values()) == ["writer-a", "writer-b"], (
                "two writers held at their renames must each still own a complete "
                f"tmp; with a shared name the second write replaces the first. tmps={held}")
        finally:
            (gate / "release-writer-a").touch()
            if a.ident is not None:
                a.join(timeout=60)
            for tag in ("writer-b", "none"):
                (gate / f"release-{tag}").touch()
            if b.ident is not None:
                b.join(timeout=60)
        for tag, r in sorted(results.items()):
            assert r.returncode == 0, f"writer {tag}: rc={r.returncode} stderr={r.stderr[-400:]}"
        doc = json.loads(_carrier(adir).read_text(encoding="utf-8"))
        assert (doc["sid"], doc["body_state"]) == (SID, "writer-b"), doc
        assert _tmps(adir) == [], f"a completed write left its tmp behind: {_tmps(adir)}"


def test_a_failed_rename_removes_its_own_tmp(monkeypatch):
    """A failed rename must not leave the writer's tmp behind: with one tmp name
    per process, every failed tick would otherwise add a file. The `at-mv`
    marker is the positive control that a tmp was really written before the
    rename failed."""
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        root, adir = _stage_root(tmp, with_session_dir=True, state="IDLE")
        _stub_runtime(root, tmp / "rt-calls.txt")
        gate = tmp / "gate"
        gate.mkdir()
        _stub_mv(tmp / "bin", gate, fail=True)
        bash = _stubs_first_on_path(monkeypatch, tmp / "bin")
        _write_manifest(adir, "writer-a")
        r = _tick(root, adir, sid=SID, args=("--body-only",), bash=bash)
        assert r.returncode == 0, f"a failed rename must stay fail-open. stderr={r.stderr[-400:]}"
        assert (gate / "at-mv-writer-a").exists(), (
            f"positive control: the write never reached its rename. stderr={r.stderr[-400:]}")
        assert not _carrier(adir).exists(), "the rename failed, so no carrier may exist"
        assert _tmps(adir) == [], f"a failed rename left its tmp behind: {_tmps(adir)}"


# --- 10. the box's capability line rides the carrier () ----------
#
# box_capabilities.py caches `<epoch> <iso> <caps>` in mind_api/state/; the tick
# copies it into the carrier and, when it is stale, refreshes it in the
# background. A PATH `python3` stub stands in for the check (MIND_SKIP_PY_SHIM
# lets it win on Windows), so these pin the TICK's half: the publish, the
# guards, and when a refresh starts.

CAPS = "embedding=off:no-index-no-library;hooks=ok;daemon-env=unknown"


def _caps_root(tmp: Path, cache_line):
    root, adir = _stage_root(tmp, with_session_dir=True)
    # The refresh fires only when the script is present; python3 is stubbed,
    # so its content is never run.
    (root / "core" / "scripts" / "box_capabilities.py").write_text("# stub\n", encoding="utf-8")
    state = root / "mind_api" / "state"
    state.mkdir(parents=True)
    if cache_line is not None:
        # Bytes, so the line ending is the test's choice on every platform.
        (state / "box-capabilities").write_bytes(cache_line.encode("utf-8"))
    return root, adir, state


def _caps_tick(tmp: Path, root: Path, adir: Path, monkeypatch):
    record = tmp / "py-calls.txt"
    (tmp / "bin").mkdir(exist_ok=True)
    _stub(tmp / "bin" / "python3",
          'case "${1:-}" in */box_capabilities.py) '
          f"printf '%s\\n' \"$*\" >> '{record.as_posix()}' ;; esac\nexit 0")
    monkeypatch.setenv("PATH", f"{tmp / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}")
    r = _tick(root, adir, sid=SID, extra_env={"MIND_SKIP_PY_SHIM": "1"})
    return r, record


def _refresh_started(record: Path, seconds: float = 20.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if record.exists() and "box_capabilities.py write" in record.read_text(encoding="utf-8"):
            return True
        time.sleep(0.1)
    return False


def test_carrier_publishes_a_fresh_capability_line_and_does_not_refresh_it(monkeypatch):
    import json
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        root, adir, _ = _caps_root(tmp, f"{int(time.time())} 2026-10-30T03:00:00 {CAPS}\n")
        r, record = _caps_tick(tmp, root, adir, monkeypatch)
        doc = json.loads(_carrier(adir).read_text(encoding="utf-8"))
        assert (doc["caps"], doc["caps_at"]) == (CAPS, "2026-10-30T03:00:00"), (
            f"doc={doc} stderr={r.stderr[-400:]}")
        assert doc["sid"] == SID and doc["ts"], "the liveness contract survives the new fields"
        # Give a wrongly started background refresh time to land before saying none did.
        time.sleep(2)
        assert not record.exists(), f"a fresh line was refreshed: {record.read_text()}"


def test_a_crlf_line_from_a_windows_writer_is_published_intact(monkeypatch):
    import json
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        root, adir, _ = _caps_root(tmp, f"{int(time.time())} 2026-10-30T03:00:00 {CAPS}\r\n")
        r, _ = _caps_tick(tmp, root, adir, monkeypatch)
        doc = json.loads(_carrier(adir).read_text(encoding="utf-8"))
        assert doc["caps"] == CAPS, f"the \\r stayed on the value. doc={doc} stderr={r.stderr[-400:]}"


def test_a_stale_line_is_published_as_is_and_refreshed(monkeypatch):
    """The reader judges staleness from caps_at, so the tick publishes what it has
    and refreshes for next time; it never blanks a reading for being old."""
    import json
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        root, adir, _ = _caps_root(tmp, f"{int(time.time()) - 7200} 2026-10-30T01:00:00 {CAPS}\n")
        r, record = _caps_tick(tmp, root, adir, monkeypatch)
        doc = json.loads(_carrier(adir).read_text(encoding="utf-8"))
        assert (doc["caps"], doc["caps_at"]) == (CAPS, "2026-10-30T01:00:00"), doc
        assert _refresh_started(record), f"a 2-hour-old line started no refresh. stderr={r.stderr[-400:]}"


def test_a_rebuilt_index_refreshes_a_fresh_line(monkeypatch):
    with tempfile.TemporaryDirectory() as tmpd:
        tmp = Path(tmpd)
        root, adir, state = _caps_root(tmp, f"{int(time.time())} 2026-10-30T03:00:00 {CAPS}\n")
        meta = state / "retrieval-embedding-index" / "meta.json"
        meta.parent.mkdir()
        meta.write_text("{}", encoding="utf-8")
        later = (state / "box-capabilities").stat().st_mtime + 60
        os.utime(meta, (later, later))
        r, record = _caps_tick(tmp, root, adir, monkeypatch)
        assert _refresh_started(record), (
            f"an index built after the line must refresh it. stderr={r.stderr[-400:]}")


def test_a_missing_or_malformed_line_publishes_empty_and_the_carrier_still_parses(monkeypatch):
    import json
    now = int(time.time())
    cases = {
        "no cache file": None,
        "empty file": "",
        "garbage": "garbage\n",
        "a quote would break the JSON": f'{now} 2026-10-30T03:00:00 embedding=ok";"x\n',
        "an octal-looking epoch": f"0123 2026-10-30T03:00:00 {CAPS}\n",
        "no time": f"{now} not-a-time {CAPS}\n",
        "uppercase": f"{now} 2026-10-30T03:00:00 EMBEDDING=ok\n",
    }
    for label, line in cases.items():
        with tempfile.TemporaryDirectory() as tmpd:
            tmp = Path(tmpd)
            root, adir, _ = _caps_root(tmp, line)
            r, record = _caps_tick(tmp, root, adir, monkeypatch)
            assert r.returncode == 0, f"{label}: rc={r.returncode} stderr={r.stderr[-400:]}"
            doc = json.loads(_carrier(adir).read_text(encoding="utf-8"))  # must still parse
            assert (doc["caps"], doc["caps_at"]) == ("", ""), f"{label}: {doc}"
            assert _refresh_started(record), f"{label}: no refresh started"


# --- 11. the value checks refuse uppercase under a collating locale () ---


def test_value_checks_refuse_uppercase_under_an_en_us_locale(monkeypatch):
    """bash =~ follows the locale's collation, so under en_US.UTF-8 on Git Bash a
    range such as [a-z] matched uppercase and a mis-cased value reached the
    carrier. Force that locale so every box asks the question; the lowercase
    case runs first, so an empty carrier cannot pass for a refusal."""
    import json
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    for var in ("LC_ALL", "LC_COLLATE", "LC_CTYPE"):
        monkeypatch.delenv(var, raising=False)
    refused = ("", "", "", "")
    cases = (
        # (role, progress kind, harness, caps) written -> published
        (("worker", "claim", "claude-code", "embedding=ok"),
         ("worker", "claim", "claude-code", "embedding=ok")),
        (("Worker", "Claim", "Claude-Code", "EMBEDDING=ok"), refused),
        (("workeR", "claiM", "claude-codE", "embedding=oK"), refused),
    )
    for (role, kind, harness, caps), want in cases:
        with tempfile.TemporaryDirectory() as tmpd:
            tmp = Path(tmpd)
            root, adir, _ = _caps_root(tmp, f"{int(time.time())} 2026-10-30T03:00:00 {caps}\n")
            _stub(root / "core" / "scripts" / "_runtime.sh",
                  f"rt_judge_provenance() {{ RT_JUDGE_HARNESS='{harness}'; }}")
            sdir = adir / "sessions" / SID
            (sdir / "body-manifest.yaml").write_text(f"role: '{role}'\n", encoding="utf-8")
            (sdir / "body-progress").write_bytes(f"2026-10-30T03:00:00 {kind}\n".encode("utf-8"))
            r, _ = _caps_tick(tmp, root, adir, monkeypatch)
            doc = json.loads(_carrier(adir).read_text(encoding="utf-8"))
            got = (doc["role"], doc["last_progress_kind"], doc["harness"], doc["caps"])
            assert got == want, f"{role}/{kind}/{harness}/{caps}: {got} stderr={r.stderr[-400:]}"
