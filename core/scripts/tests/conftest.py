"""Pytest configuration for core/scripts/tests/.

Many production modules (wm.py, journal.py, curriculum.py, etc.) compute
module-level paths from AGENT_DIR at import time. AGENT_DIR resolves from
MIND_AGENT in _paths.py. Without an agent bound, these imports fail with
TypeError at `CONST = AGENT_DIR / "..."`.

Production code stays strict: it MUST fail loud at import when AGENT_DIR is
None, because any non-test caller running without an agent has misconfigured
its environment, and a clear TypeError at module load beats an obscure
AttributeError deep in some function call later.

The wrinkle: ~12 test files in this directory call
`os.environ.pop("MIND_AGENT", None)` at MODULE level to bootstrap a clean
WORLD env. Pytest collects test modules alphabetically; one early-alphabetical
test (test_audit_baselines_race.py) imports `_paths` which caches AGENT_DIR
at first-import time. Any pop that fires BEFORE that first import causes the
cache to lock in AGENT_DIR=None for the entire pytest session.

Fix: in this conftest (which pytest loads BEFORE any test module), (1) set
MIND_AGENT to the first available agent, (2) import `_paths` once to lock
in AGENT_DIR. Subsequent test-module pops affect os.environ but cannot
unset the now-cached `_paths.AGENT_DIR`. Tests that override the WM path
must set the BODY_WM_PATH env var (e.g.
`monkeypatch.setenv("BODY_WM_PATH", str(tmp))`) — NOT patch `wm.WM_PATH`:
after g-306-61 WM_PATH is a dynamic `__getattr__` property and read_wm /
write_wm / cmd_init / cmd_reset resolve through `wm_path()` (BODY_WM_PATH
env → else AGENT_DIR/session/working-memory.yaml), so patching the module
attribute is a no-op for I/O and silently targets the live bound-agent WM
(running such a test under MIND_AGENT clobbers live working memory). (g-115-1626)

Selection: honor an externally-set MIND_AGENT if present, else pick the
first directory under PROJECT_ROOT containing a local-paths.conf.

Second wrinkle (added 2026-05-19): pytest collection imports ALL test
modules before any test RUNS. So a module-level pop in test_tree_idf.py
contaminates the env that test_auto_contract.py sees at run time, even
though test_auto_contract.py sorts FIRST alphabetically. ~18 of the 20
baseline failures traced to this: lost MIND_AGENT (Cluster H —
fresh importlib-loaded wm.py re-reads env and fails assert_agent_dir),
and lost MIND_WORLD redirected to a temp dir (Cluster B-G — daemon
fixtures resolve against the wrong world). The `_restore_env_per_test`
autouse fixture below snapshots both vars at conftest-load time (before
any polluter module has imported) and restores them before each test.
"""
import os
import sys
import types
from pathlib import Path

import pytest


_AGENTS_PARENT_DIR = "agents"  # Phase 2.5.C: sync with _paths.py AGENTS_PARENT_DIR


def _set_default_agent():
    if os.environ.get("MIND_AGENT"):
        return
    project_root = Path(__file__).resolve().parents[3]
    agents_root = project_root / _AGENTS_PARENT_DIR if _AGENTS_PARENT_DIR else project_root
    if not agents_root.is_dir():
        return  # pre-init clone: no agents/ yet, nothing to default to ()
    for entry in sorted(agents_root.iterdir()):
        if entry.is_dir() and (entry / "local-paths.conf").is_file():
            os.environ["MIND_AGENT"] = entry.name
            return


_set_default_agent()

# Hermetic storage backend (lodestar-s7 test isolation): tests must NEVER touch
# real S3. After the own-cloud cutover, .env.local carries
# STORAGE_BACKEND=own-cloud, so ANY daemon spawned from this repo —
# including test-spawned subprocess daemons that run mind_api.src.__main__ and
# its _load_env_local — would otherwise inherit own-cloud and either hit real S3
# or 500 in the hermetic test env. Pin local for the whole pytest session
# (subprocesses inherit os.environ). Own-cloud behavior is covered by the
# moto-mocked test_owncloud_backend.py, which constructs the backend directly
# rather than via this env selector, so the pin does not reduce its coverage.
os.environ["STORAGE_BACKEND"] = "local"

# : dormant-pin the own-cloud tempdir tripwire OFF for the whole pytest
# session. Under pytest ALL backends are hermetic -- get_backend() returns
# LocalBackend (STORAGE_BACKEND=local above), and the only tests reaching
# OwnCloudBackend._put construct it directly against a moto-mocked S3 (no real
# cloud), so their tmp-path PUTs are safe. The _assert_not_tempdir_put tripwire
# (refuses a PUT under a tempfile/pytest tmp dir) must therefore NOT fire here;
# it exists to catch NON-pytest runners -- main()-style `python3 test_x.py` and
# the bash aggregator (run-asp-257-suite.sh) -- where THIS conftest never loads
# and get_backend() may return a REAL own-cloud backend that would collide on the
# production S3 key (rb-2983/guard-955). The presence of this env var IS the
# "am I inside a hermetic pytest session?" signal the tripwire keys off.
os.environ["MIND_ALLOW_TMP_OWNCLOUD_PUT"] = "1"

# Gate-firings segmentation is a PER-BOX deployment flag (settings.json env,
# fleet-wide since 2026-08-17). Pin it OFF for the session so every lane that
# writes a firing — _gate_log.log()'s direct locked append (which honours the
# flag since 2026-08-18) and gate-firings-flush.py — lands on the legacy
# filename the existing assertions read (test_layer_d_telemetry,
# test_store_dupe_warn, test_phase_4_26_gate, ...). Tests that exercise the
# segment lane opt in with monkeypatch.setenv(SEGMENTED_ENV, "1")
# (test_gate_firings_paths). Same shape as the STORAGE_BACKEND pin above: the
# box's live setting must not decide what a hermetic test observes.
# REACH: pytest-collected files ONLY. test_layer_d_telemetry is a main()-style
# INVISIBLE file, so this pop never reached it and it went red fleet-wide the
# moment settings.json set the flag (2026-08-18); run-invisible-suites.sh
# carries the mirror `unset` for that half, and the test now reads through
# firings_paths() so it is correct under either flag value.
os.environ.pop("GATE_FIRINGS_SEGMENTED", None)

# The tree-index retrieval spool is a PER-BOX deployment flag too: settings.json
# env sets it fleet-wide since , and `retrieve.load_tree_nodes` branches
# on it. Pin it OFF for the session so a hermetic test sees the legacy in-request
# bump its assertions were written against; the lane tests opt in with
# monkeypatch.setenv(SPOOLED_ENV, "1") (test_tree_retrieval_spool_lane). Same
# shape as the pin above: the box's live setting must not decide what a hermetic
# test observes.
os.environ.pop("TREE_RETRIEVAL_SPOOLED", None)

# The retrieval-trace segmented writer is a PER-BOX deployment flag too:
# settings.json env sets it fleet-wide since , and
# `_retrieval_trace.store_name()` (reached from `retrieve._log_retrieval_trace`)
# branches on it. Pin it OFF for the session so a hermetic retrieve test appends
# to the legacy `retrieval-trace.jsonl` its assertions were written against; the
# segment tests opt in with monkeypatch.setenv(rt.SEGMENTED_ENV, "1")
# (test_retrieval_trace_segments). Same shape as the pins above: the box's live
# setting must not decide what a hermetic test observes.
os.environ.pop("RETRIEVAL_TRACE_SEGMENTED", None)

# The no-autospawn gate () is a scoped-CI runner flag: the runner
# exports RT_NO_AUTOSPAWN=1 to prevent accidental daemon spawns during test runs.
# However, this causes 33 launcher/runtime tests to fail because they invoke
# mind-api-start.sh or rt_spawn, which now refuse when this variable is set.
# Pin it OFF for the session so a hermetic test sees the pre-gate behavior its
# assertions were written against; the refusal tests opt in with monkeypatch.setenv
# or by passing it explicitly in their env dict. Same shape as the pins above:
# the runner's setting must not decide what a hermetic test observes.
os.environ.pop("RT_NO_AUTOSPAWN", None)

# The own-cloud lock lease () is a PER-BOX flag too: its kill switch,
# MIND_LOCK_LEASE_RENEW, is read on every acquire, and a lock taken on an own-cloud
# backend starts a renewal thread that lives until release, the owner thread's end or a
# 240 s cap. Existing tests take a lock on a moto-backed backend and walk away from it
# (test_owncloud_backend, test_lock_stale_break_g115_8536), so the renewer outlived its
# test and renewed, or spoke into the stderr of, a LATER test's row at the same key:
# measured, a "[lock-lease] lost" line inside
# test_a_slow_call_inside_its_timeout_holds_the_lock_to_completion in a combined run.
# Pin it OFF for the session so a hermetic test sees the pre-lease behaviour its
# assertions were written against (rb-6010); the lease tests opt in with
# monkeypatch.setenv(lock_lease.ENV_ENABLE, "1") (test_owncloud_lock_lease_g115_11695).
# Same shape as the pins above: the box's live setting must not decide what a hermetic
# test observes. A literal, not lock_lease.ENV_ENABLE: conftest keeps product imports
# out of collection, so test_lock_lease_g115_11695 pins this name to the constant.
# REACH: pytest-collected files only; run-invisible-suites.sh carries the mirror export
# (guard-4269).
os.environ["MIND_LOCK_LEASE_RENEW"] = "0"

# The designated-minter gate () is a PER-BOX deployment setting too:
# `store.append()` answers 403 `designated_minter_only` for a reasoning-bank /
# guardrails append when MIND_API_DESIGNATED_MINTER names another box, and it reads
# the variable per request. Measured with it engaged in the pytest process, 13 tests
# in 2 files here (test_knowledge_forget_guardrail_apply, test_knowledge_erase_sweep)
# went red on appends unrelated to the gate (52 more in 6 files under mind_api/tests).
# Blank is the gate's own "no designated minter" reading, and it is a PIN, not a pop:
# a daemon a test spawns runs `_load_env_local`, which only fills a variable that is
# ABSENT, so a pop would let the real `.env.local` arm the gate inside that daemon.
# The gate's own tests opt in with monkeypatch.setenv / env=. Same shape as the pins
# above: the box's live setting must not decide what a hermetic test observes.
# REACH: pytest-collected files only; run-invisible-suites.sh carries the mirror export
# (guard-4269). mind_api/tests/conftest.py pins it too; test_designated_minter_suite_hermetic
# pins all three.
os.environ["MIND_API_DESIGNATED_MINTER"] = ""

# Hermetic embedding index (). Sibling of the STORAGE_BACKEND pin
# above and for the same reason: a test can redirect the STORE to a tmp path,
# but retrieve.py's `_embedding_blend` calls `cosine_scores(query)` with no
# index_dir, so the widen pass scored tmp-seeded records against the REAL
# per-box index and pulled in any production ID above embedding_min_cosine
# (0.35). Point the default at a nonexistent dir: index_available() is False,
# cosine_scores returns {}, and the blend no-ops — exactly the flag-off path.
#
# This was latent for 17 days and invisible: the index named a model that
# could not load, so cosine_scores already returned {} for the WRONG reason.
# Repairing the index on 2026-07-27 immediately surfaced it as
# test_load_guardrails_filters_by_category getting {guard-001, guard-002}
# where it seeded and asserted only guard-002 — the real guard-001 scored
# 0.588 against "framework-architecture". A hermeticity hole masked by a
# broken dependency is the same shape as the gh-fixture breach ().
#
# Tests that genuinely exercise the index pass index_dir= explicitly
# (test_embedding_retrieval.py) or monkeypatch cosine_scores
# (test_embedding_blend.py, test_embedding_tree_channel.py), so none of them
# lose coverage. Verified: no test relies on the real index.
os.environ["MIND_EMBEDDING_INDEX_DIR"] = str(
    Path(__file__).resolve().parent / "_no_such_embedding_index"
)

# The daemon stale-code check (), mirrored from mind_api/tests/conftest.py.
# rt_check_staleness compares the sha a daemon reports with HEAD on disk, and a test
# daemon reports the sha it started from, so a commit that touches daemon code and lands
# during a run reads as stale code: the wrapper call prints a warning and restarts the
# test's daemon mid-call. mind_api/tests has pinned the "already warned" sentinel since
# ; this tree had it only when mind_api/tests was collected in the same process
# (test_conftest_pin_parity.py). The four tests that exercise the check unset it in their
# own subprocess env, as that pin already made them do. REACH: pytest-collected files only;
# run-invisible-suites.sh carries the mirror export (guard-4269).
os.environ["RT_STALENESS_WARNED"] = "1"

# : CLEAR the world/meta path vars for the whole pytest session, so a
# run cannot inherit them from whatever shell launched it. Unlike the three pins
# above, this is a pop and not an assignment -- the choice is measured, not
# symmetric with STORAGE_BACKEND, and the reasoning is the whole point:
#
#   1. PRODUCTION RUNS WITH THESE UNSET. The PreToolUse[Bash] hook injects only
#      PATH/MIND_AGENT/MIND_SID; it exports neither var. Sourcing _paths.sh
#      DOES export both, so whether a test process has them set is decided by
#      how the launching shell happened to be built. Clearing reproduces the
#      production shape; pinning would manufacture a shape production lacks.
#   2. PINNING BUYS NOTHING OVER THE FALLBACK. Measured on this box: with
#      MIND_WORLD unset, _paths resolves /opt/ayoai-mind/.mind-data/world --
#      byte-identical to what the shell exports. A pin to the real world is a
#      no-op with a second source of truth attached; a pin to a tmp world would
#      break every test that reads real world content.
#   3. A PIN WOULD BE A SECOND RESOLVER. Subprocesses inherit os.environ, so a
#      pinned value hands each child a world computed at THIS import, bypassing
#      the local-paths.conf / .mind-data chain the child would otherwise run.
#      Clearing keeps _paths the single source of truth (guard: SSOT).
#
# What this does NOT buy, stated because the adjacent comment at the S3-key
# note below is the load-bearing limit: it is NOT isolation. Neither clearing
# nor pinning redirects a DAEMON-performed write -- the daemon resolves its own
# world path, so no env var set in the test process can move it. This removes
# launching-shell dependence only.
#
# PLACEMENT IS ABOVE THE _paths PRE-IMPORT, NOT MERELY ABOVE THE SNAPSHOT.
# _paths computes WORLD_DIR/META_DIR as module-level constants, and the
# pre-import below runs before the snapshot -- so a pop placed next to the
# snapshot would clear the env while leaving the shell's value already baked
# into the module cache for the rest of the session.
os.environ.pop("MIND_WORLD", None)
os.environ.pop("MIND_META", None)

# : POP the forked-Body identity vars for the whole pytest session,
# so a run launched from a worker-Body shell (or any shell with the
# bash-agent-inject export) cannot leak the LIVE Body identity into tests.
# MIND_SID keys the iteration checkpoint: loop-state-save.py::_checkpoint_path
# resolves body_state_path(MIND_AGENT, "iteration-checkpoint.json"), which is
# Body-keyed at agents/<agent>/sessions/<MIND_SID>/... whenever MIND_SID is
# set AND a forked working-memory.yaml exists for it. A test that runs the REAL
# aspirations-claim.sh (mind_api wrapper tests, or any main()-style file this
# runner delegates) would otherwise anchor the LIVE session's checkpoint to a
# fixture goal on every successful claim — the exact defect this goal fixes.
#
# POP, never pin: the vars are per-SESSION identity. There is no correct
# ambient value for a test to hold, and no test reads the ambient value —
# every claim-driving test passes its sid explicitly (query param or its own
# env). Unset is the production shape on every non-Body launch context
# (reducer boxes, CI, cron: the inject hook exports these on worker boxes
# only), the same reason MIND_WORLD / MIND_META are cleared above.
# MIND_CHECKPOINT_PATH is the dedicated test seam () that lets a
# test redirect the checkpoint to its tmp root; the ambient value has no
# legitimate meaning either, so it is scrubbed with the identity vars.
for _body_leak in ("MIND_SID", "BODY_WM_PATH", "BODY_ROLE",
                   "MIND_CHECKPOINT_PATH"):
    os.environ.pop(_body_leak, None)

# Pre-import _paths to lock AGENT_DIR into the module cache before any test
# module pops MIND_AGENT. Without this, a test that pops the env BEFORE
# _paths is first imported caches AGENT_DIR=None for the whole session.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import _paths  # noqa: E402, F401  — side-effect import to lock cache

# Also expose this directory (core/scripts/tests/) on sys.path so test
# modules can `from _bash_helpers import BASH` (, 2026-05-16).
# Six tests previously each duplicated a local `_resolve_bash` to dodge
# WSL bash on Windows; the helper is now a single module here. Pytest
# discovers conftest.py and runs this insert BEFORE any test module
# imports — ad-hoc `py -3 test_foo.py` invocations still need the test
# file to add SCRIPT_DIR to sys.path themselves (the refactored tests
# do this for symmetry with their existing CORE_SCRIPTS insert).
sys.path.insert(0, str(Path(__file__).resolve().parent))

# : a checkout with no agent config (a fresh clone, a promotion-verification
# worktree, a CI runner) leaves META_DIR / WORLD_DIR None, and one module that joins them
# at import aborts collection of the WHOLE run. Provision a throwaway tier ONLY then: a
# configured box is untouched. The tier lives on _paths.META_DIR / WORLD_DIR alone and sets
# NO env var, so the two pops above and the per-test restore below stay exactly as they
# were. Mirrored in mind_api/tests/conftest.py.
import _bare_checkout_tier  # noqa: E402
_bare_checkout_tier.install_if_unconfigured()


# Snapshot the bootstrap env BEFORE any test module imports — used by the
# autouse fixture below to undo collection-time pollution. Sentinel _UNSET
# distinguishes "var was absent at bootstrap" from "var was empty string".
_UNSET = object()
_BOOTSTRAP_MIND_AGENT = os.environ.get("MIND_AGENT", _UNSET)
_BOOTSTRAP_MIND_WORLD = os.environ.get("MIND_WORLD", _UNSET)
# : MIND_META was absent from this snapshot AND from the restore
# below, so unlike its world sibling it had no per-test isolation at all -- a
# module that set it at import time leaked into every later test. Snapshotted
# here for symmetry of PROTECTION (both vars now restored per test), which is
# a different question from the pin-vs-clear choice made above.
_BOOTSTRAP_MIND_META = os.environ.get("MIND_META", _UNSET)
_BOOTSTRAP_MIND_BACKEND = os.environ.get("STORAGE_BACKEND", _UNSET)
_BOOTSTRAP_ALLOW_TMP_PUT = os.environ.get("MIND_ALLOW_TMP_OWNCLOUD_PUT", _UNSET)
# The names that route a daemon client to a test's own daemon. Measured 2026-12-16: a
# fixture that pinned RT_DIR and never put it back (an __enter__ that raised, and a
# monkeypatch undo that ran after the fixture's own restore) left every later test in
# the process routed at a deleted runtime dir. Restored per test like the names above.
# RT_PORT_FILE is dropped first, so the restore cannot hand it back: it beats a test's own
# RT_DIR, and a suite launched with it exported wrote to the live stores (measured 2026-12-21).
os.environ.pop("RT_PORT_FILE", None)
_BOOTSTRAP_RT_ENV = {k: os.environ.get(k, _UNSET) for k in ("RT_DIR", "RT_PORT_FILE", "RUNTIME_DIR")}


@pytest.fixture(autouse=True)
def _pin_intended_agent_roster(monkeypatch):
    """Pin gates.intended_agent_vocab's roster to a fixed fixture superset.

    The gate resolves the LIVE deployment roster env-independently
    (_agents._project_root() derives from __file__, so tmp-world fixtures
    cannot redirect it). Daemon-POSTing tests across this tree carry fixture
    agent names (alpha/bravo/echo/foxtrot/zeta/...), which happen to exist on
    dev-fleet rosters and NOT on a single-agent prod deployment — unpinned,
    the same test is green here and 400s after promotion (guard-1038's
    newly-blocked-shape hazard, in its cross-deployment form). The pin makes
    vocabulary verdicts deployment-independent. Tests exercising the gate
    itself (test_intended_agent_vocab_daemon_parity.py) override with their
    own monkeypatch / roster= injection — test-scoped patches stack over this
    autouse pin. Fail-open: if the gates package is unimportable in a
    stripped-down context, skip the pin rather than erroring every test.
    Mirrored in mind_api/tests/conftest.py (g-115-5651: a reset/pin fixture
    that exists in only one test-tree conftest leaves the other tree exposed
    in mixed chunks).
    """
    try:
        from gates import intended_agent_vocab as _iav
        import aspirations as _aspirations
    except ImportError:
        yield
        return
    _fixture_roster = ("alpha", "bravo", "charlie", "delta", "echo",
                       "foxtrot", "omni", "zeta")
    monkeypatch.setattr(
        _iav, "_resolve_roster",
        lambda: _fixture_roster)
    #  (omni-388): the goal-selector resolves the roster through
    # aspirations._valid_intended_agents() -> _agents.get_active_agents(), a
    # consumer the gate pin above does NOT reach. Pin that root seam in process
    # too, so fixture names (alpha/bravo) route identically in a deployment-
    # shaped run as here; unseeded the selector stays exposed (guard-1038's
    # cross-deployment form, now closed for the selector path as well).
    monkeypatch.setattr(
        _aspirations, "_valid_intended_agents",
        lambda: set(_fixture_roster) | {"either"})
    # : mirror of the mind_api/tests/conftest.py pin ():
    # aspiration_write's OWN _valid_intended_agents() is the daemon-side
    # vocabulary seam (routes_away_from / claim guards); the two pins above do
    # not reach it. Fresh plants resolve {alpha} alone and cross-lane names
    # fall outside the vocabulary, silencing the guard.
    try:
        from mind_api.src.endpoints import aspirations_write as _aw
    except ImportError:
        _aw = None
    if _aw is not None:
        monkeypatch.setattr(
            _aw, "_valid_intended_agents",
            lambda: set(_fixture_roster) | {"either"})
    yield


@pytest.fixture(autouse=True)
def _restore_env_per_test():
    """Restore MIND_AGENT and MIND_WORLD before each test.

    Polluter test modules pop or overwrite these at module load. Pytest
    collects all modules before running any test, so the pollution lands
    before the FIRST test runs — even tests that sort earlier
    alphabetically than the polluters. Restoring per-test undoes the
    collection-time damage without forcing 11+ polluter files to grow
    proper setUp/tearDown discipline.

    Tests that legitimately need a different env (e.g.
    test_paths_read_local_paths_fail_loud.py) override inside the test
    body and restore in their own tearDown — this fixture is compatible
    because it runs BEFORE the test starts.
    """
    if _BOOTSTRAP_MIND_AGENT is _UNSET:
        os.environ.pop("MIND_AGENT", None)
    else:
        os.environ["MIND_AGENT"] = _BOOTSTRAP_MIND_AGENT
    if _BOOTSTRAP_MIND_WORLD is _UNSET:
        os.environ.pop("MIND_WORLD", None)
    else:
        os.environ["MIND_WORLD"] = _BOOTSTRAP_MIND_WORLD
    # : MIND_META gets the same per-test restore its world sibling
    # has always had. Both are cleared at module scope above, so on a normal run
    # both branches pop -- the else-branch exists for a caller that deliberately
    # sets them before importing conftest.
    if _BOOTSTRAP_MIND_META is _UNSET:
        os.environ.pop("MIND_META", None)
    else:
        os.environ["MIND_META"] = _BOOTSTRAP_MIND_META
    # Keep the storage backend pinned local across tests that may mutate it
    # (lodestar-s7 test isolation — see the module-level set above).
    if _BOOTSTRAP_MIND_BACKEND is _UNSET:
        os.environ.pop("STORAGE_BACKEND", None)
    else:
        os.environ["STORAGE_BACKEND"] = _BOOTSTRAP_MIND_BACKEND
    # : keep the own-cloud tempdir-tripwire dormant-pin stable across
    # tests that mutate it (the tripwire's own regression test toggles it).
    if _BOOTSTRAP_ALLOW_TMP_PUT is _UNSET:
        os.environ.pop("MIND_ALLOW_TMP_OWNCLOUD_PUT", None)
    else:
        os.environ["MIND_ALLOW_TMP_OWNCLOUD_PUT"] = _BOOTSTRAP_ALLOW_TMP_PUT
    for _name, _value in _BOOTSTRAP_RT_ENV.items():
        if _value is _UNSET:
            os.environ.pop(_name, None)
        else:
            os.environ[_name] = _value
    # : restore the DERIVED backend, not just the INPUT env var above.
    # get_backend() memoizes _ACTIVE_BACKEND process-wide AND freezes the
    # governed-root map INTO that instance, so restoring STORAGE_BACKEND=local
    # is not enough -- the next get_backend() returns the cached object and
    # ignores the env entirely. A test that builds an own-cloud backend against
    # its own tmp world therefore leaves every later test in the process holding
    # a backend whose roots point at a tmp dir that no longer exists, surfacing
    # as `ValueError: <tmp>/world/pipeline.lock is not under any configured root`
    # from owncloud_backend._rel -- attributed to the victim file, arbitrarily
    # far from the test that caused it. Reset here so each test derives the
    # backend from the env this fixture just restored.
    #
    # Guarded on sys.modules rather than importing: conftest must not force the
    # storage_backend import (and its side effects) onto runs that never touch
    # it. No try/except -- if the reset helper is missing or raises, that is a
    # real signal and swallowing it would recreate a silent-failure class.
    _sb = sys.modules.get("storage_backend")
    if _sb is not None and hasattr(_sb, "reset_backend_for_tests"):
        _sb.reset_backend_for_tests()
    yield


@pytest.fixture(autouse=True, scope="module")
def _pin_paths_identity(request):
    """Run a test file that binds `_paths` at import with that same object in sys.modules.

    Some test files drop `_paths` from sys.modules and leave a fresh copy behind.
    A later file that patches the `_paths` it imported at collection then patches a
    stale object, while the code under test reads the fresh one through a deferred
    `from _paths import ...` and sees the real paths (guard-1415, guard-7706).
    Measured for g-306-810: of the 40 files that bind it at import, 13 went red right
    after test_recent_window_staleness_guard.py (108 tests), and none of them alone.

    Module scope, so a file's own fixtures and tests may still replace the module
    after this ran. It acts only where the two objects differ, and it puts back what
    it found.
    """
    bound = next((v for v in vars(request.module).values()
                  if isinstance(v, types.ModuleType) and v.__name__ == "_paths"), None)
    held = sys.modules.get("_paths")
    if bound is None or bound is held:
        yield
        return
    sys.modules["_paths"] = bound
    yield
    if held is None:
        sys.modules.pop("_paths", None)
    else:
        sys.modules["_paths"] = held


@pytest.fixture(autouse=True)
def _forget_add_goal_replays():
    """Empty the daemon's add-goal replay memory before every test ().

    In-process daemons share it, and it keys on the store's file path plus the
    request. pytest.ini deletes a passed test's tmp_path, so a later test whose
    name starts with the same 30 characters can get that path again, and its
    identical seed request is then answered from the earlier test: no goal is
    written. Duplicated in mind_api/tests/conftest.py.
    """
    aw = sys.modules.get("mind_api.src.endpoints.aspirations_write")
    if aw is not None:  # never force the import
        aw._add_goal_replay.clear()
    yield


@pytest.fixture(autouse=True)
def _scrub_daemon_client_env():
    """Clear MIND_API_TOKEN / MIND_API_BIND / MIND_API_PORT before every test
    (g-115-10006).

    THE DEFECT THIS REMOVES. `mind_api/src/server.py` reads MIND_API_TOKEN from
    os.environ on EVERY request and refuses anything without a matching
    `Authorization: Bearer` header, before any handler runs. The in-process
    fixture daemons start inside the pytest process and so inherit whatever the
    launching shell exported, while the test clients (urllib POSTs, wrapper
    subprocesses) send no header at all. On a box whose shell carries the
    variable, every fixture-backed test therefore fails 401 upstream of the code
    under test. Measured on a fleet box 2026-09-15: a scoped-suite run reported 432
    failures with 1130 `missing or invalid bearer token` lines; the identical
    selection under `env -u MIND_API_TOKEN -u MIND_API_BIND -u MIND_API_PORT`
    failed 8 times with ZERO bearer lines, and 7 of those 8 were pre-existing
    reds. The suite was not broken — it was unauthenticated.

    WHY POP RATHER THAN SNAPSHOT-AND-RESTORE, unlike its siblings above. Those
    fixtures protect a value tests are ENTITLED to see; this one removes an
    ambient credential the test process must never hold. Restoring it between
    tests would re-open the window for any fixture daemon that starts there, so
    the scrub is one-way for the life of the process. Nothing is lost: pytest
    exits with the shell's own environment untouched.

    COMPATIBLE WITH THE TESTS THAT DO EXERCISE BEARER AUTH. They set the
    variable themselves inside the test body (monkeypatch.setenv), which runs
    AFTER this fixture, so their value stands. That is the contract the
    regression test in test_conftest_daemon_env_scrub.py pins from both sides.

    Sibling scrubs already exist one layer out — test_daemon_start_env_scrub.py
    (daemon start) and test_runtime_spawn_env_scrub.py (runtime spawn). This is
    the same defence for the TEST PROCESS itself, which neither of those covers.
    Duplicated verbatim in mind_api/tests/conftest.py: the two test packages
    load independently and neither imports the other's conftest, so a shared
    helper would need a third importable home for three lines of pops.
    """
    for _var in ("MIND_API_TOKEN", "MIND_API_BIND", "MIND_API_PORT"):
        os.environ.pop(_var, None)
    yield


@pytest.fixture(autouse=True)
def _scrub_body_identity_env():
    """Hold the forked-Body identity scrub one-way for every test ().

    The module-level pop above runs once, when this conftest is imported. This
    fixture pops MIND_SID / BODY_WM_PATH / BODY_ROLE / MIND_CHECKPOINT_PATH
    again before each test, so a raw os.environ write in one test cannot reach
    the tests after it. Measured 2026-12-16: test_tree_lock.py's
    TestCliContract._run set MIND_SID and never put it back, which left a
    fixture session id in the environment for every later test in the process
    (and in every subprocess env built from os.environ). Until then this tree
    had only the module-level pop, although the copy of this fixture in
    mind_api/tests/conftest.py said it was duplicated here.

    One-way (no restore), for the same reason as _scrub_daemon_client_env
    above: these are per-session identity values a test process must never
    hold. A test that needs one sets it itself (monkeypatch.setenv / env=),
    which runs after this fixture and stands. Pinned by
    test_conftest_body_identity_scrub.py; its twin in mind_api/tests pins the
    copy there.
    """
    for _var in ("MIND_SID", "BODY_WM_PATH", "BODY_ROLE",
                 "MIND_CHECKPOINT_PATH"):
        os.environ.pop(_var, None)
    yield


@pytest.fixture(autouse=True)
def _redirect_sweep_stats_sink(tmp_path_factory):
    """Redirect the owncloud_sync sweep-telemetry sink away from the REAL
    core/logs/owncloud-sweep-stats.jsonl for every test (g-115-2468).

    Any test that runs a real sweep()/sync_file() with non-boring stats would
    otherwise append test residue into the production forensic sink (the sink
    is machine-local and gitignored, so the pollution would be invisible to
    git yet corrupt lane-attribution forensics). Same defense shape as the
    STORAGE_BACKEND pin above: protect the shared surface once in conftest
    instead of asking every owncloud test to remember. No-op when
    owncloud_sync was never imported by the test session.
    """
    mod = sys.modules.get("owncloud_sync")
    if mod is None or not hasattr(mod, "_SWEEP_STATS_LOG"):
        yield
        return
    orig = mod._SWEEP_STATS_LOG
    mod._SWEEP_STATS_LOG = (tmp_path_factory.mktemp("sweep-stats")
                            / "owncloud-sweep-stats.jsonl")
    try:
        yield
    finally:
        mod._SWEEP_STATS_LOG = orig


# ── Default subprocess timeout — suite-abort defense () ────────────
# Measured 2026-07-25 on desktop-host: spawning bash from Windows Python
# intermittently HANGS AT BASH STARTUP (proven: `bash -x` emits zero trace, so
# the hang precedes the first command). Hung bashes sit at 0 CPU, never exit,
# and accumulate — the more that pile up, the more new spawns hang. The parent
# then blocks forever in communicate(), and pytest's faulthandler bound
# (faulthandler_timeout=600 + exit_on_timeout, pytest.ini) ABORTS THE WHOLE RUN.
# One unlucky spawn therefore destroys a ~90-minute suite and, with it, anyone's
# ability to satisfy .claude/rules/run-full-suite-after-deep-code.md on this box.
#
# 149 of 333 subprocess.run call sites across 149 test files passed no timeout.
# Patching the shared surface ONCE here beats editing 149 sites AND covers every
# test written later — the same reasoning as the STORAGE_BACKEND pin and the
# sweep-stats redirect above.
#
# This does NOT fix the environment (that is  Layer 2, root unknown —
# candidates: MSYS2 fork-emulation contention, AV scanning, handle pressure).
# It converts an unbounded hang into ONE attributable test failure, so the run
# completes and names its victim instead of dying anonymously at 70%.
#
# Default 300s: comfortably above the slowest legitimate test on record (139.6s,
# per run-full-suite-after-deep-code.md) and comfortably BELOW the 600s
# faulthandler abort — the ordering that matters, so our timeout always fires
# first. Explicit caller timeouts are never overridden.
_SUBPROC_TIMEOUT_ENV = "MIND_TEST_SUBPROCESS_TIMEOUT"


def _default_subprocess_timeout():
    """Seconds to inject, or None to disable the guard entirely (set env to 0)."""
    raw = os.environ.get(_SUBPROC_TIMEOUT_ENV, "").strip()
    if not raw:
        return 300.0
    try:
        val = float(raw)
    except ValueError:
        return 300.0
    return val if val > 0 else None


def _normalize_bash(args):
    """Rewrite a bare `bash` argv[0] to the resolved Git-Bash path ().

    ROOT CAUSE (measured 2026-07-25): subprocess.run(["bash", ...]) goes through
    CreateProcess with lpApplicationName=NULL, and Windows searches **System32
    BEFORE PATH**. On this box C:/Windows/System32/bash.exe exists — it is the
    WSL launcher — and WSL is broken here (Wsl/0x80080005), so the launcher
    blocks forever on the dead LxssManager service. The process never reaches
    bash: `bash -x` emits zero trace, msys-2.0.dll never loads, and its threads
    sit in EventPairLow (LPC) waits at 0 CPU, accumulating until the 600s
    faulthandler bound aborts the whole suite.

    Note shutil.which("bash") does NOT reveal this: which() searches PATH only,
    so it reports Git's bash while CreateProcess picks System32's. Proven by
    controlled comparison — bare "bash" HUNG while the identical binary named
    explicitly succeeded in 0.14s, twice.

    _bash_helpers.BASH already resolves this correctly (g-115-725, 2026-05-16)
    and 38 test files use it — but several do not, and each is a latent
    suite-abort. Normalizing here fixes every current AND future caller instead
    of asking each one to remember, matching this file's existing philosophy.
    Non-win32 platforms and non-bare argv[0] values are passed through untouched.
    """
    if sys.platform != "win32" or not args:
        return args
    seq = args[0] if isinstance(args[0], (list, tuple)) else args
    if not isinstance(seq, (list, tuple)) or not seq:
        return args
    if str(seq[0]).lower() not in ("bash", "bash.exe"):
        return args
    try:
        from _bash_helpers import BASH
    except Exception:
        return args
    if not BASH or str(BASH).lower() in ("bash", "bash.exe"):
        return args
    new = [BASH, *list(seq)[1:]]
    return (new, *args[1:]) if isinstance(args[0], (list, tuple)) else (new,)


def _inject_timeout(kwargs, default):
    """Return kwargs with `timeout` filled in when the caller left it unbounded.

    Injects when `timeout` is ABSENT or explicitly None — both mean "unbounded"
    today, and no test deliberately wants an unbounded hang. An explicit numeric
    timeout is never overridden: the guard fills a gap, it does not impose
    policy on a caller who already chose. Pure and side-effect-free so the
    decision can be tested without spawning anything.
    """
    if kwargs.get("timeout") is None:
        kwargs["timeout"] = default
    return kwargs


@pytest.fixture(autouse=True)
def _default_subprocess_timeout_guard():
    """Inject a default timeout into subprocess.run/call when none was given.

    Injects only when `timeout` is ABSENT or explicitly None — both mean
    "unbounded" today, and no test deliberately wants an unbounded hang. A test
    that passes a real timeout keeps it untouched.

    subprocess.Popen is deliberately NOT wrapped: its timeout lives on
    .wait()/.communicate(), not the constructor, so a correct wrapper would have
    to proxy the object. Only 7 Popen sites exist (4 without a timeout) versus
    333 run sites, so the cost/benefit does not justify the added surface — the
    remaining Popen exposure is documented in g-115-3085 rather than hidden.
    """
    import subprocess as _sp
    default = _default_subprocess_timeout()
    if default is None:
        yield
        return
    _orig_run, _orig_call = _sp.run, _sp.call

    def _run(*args, **kwargs):
        return _orig_run(*_normalize_bash(args), **_inject_timeout(kwargs, default))

    def _call(*args, **kwargs):
        return _orig_call(*_normalize_bash(args), **_inject_timeout(kwargs, default))

    _sp.run, _sp.call = _run, _call
    try:
        yield
    finally:
        _sp.run, _sp.call = _orig_run, _orig_call

# ---------------------------------------------------------------------------
# The phantom team-state shard purge MOVED to the repo-root conftest.py
# (, 2026-09-06). It was here, which meant it guarded only this ONE
# of the three testpaths pytest.ini declares -- while core/tests/gates (six
# files binding a fake MIND_AGENT) and mind_api/tests ran with no cleanup at
# all. Phantom rows rose 8 -> 9 -> 10 across three boxes in the month AFTER
# this fixture shipped, because it was never loaded for the trees polluting.
# Do NOT re-add it here: two copies drift, and a root conftest covers any
# future testpath for free. See conftest.py at the repo root for the full
# incident history that used to live in this block.
# ---------------------------------------------------------------------------
