"""pytest fixtures: spawn a daemon in a background thread per test.

Every test gets a fresh daemon listening on a free port. PID + port files
go to a per-test runtime dir under tmp_path so we don't collide with the
real `mind_api/state/` at the repo root.

The daemon runs in a thread (same process) rather than as a subprocess —
that's faster for tests AND lets us instrument internal state directly when
needed. The httpd lifecycle is started/stopped explicitly per test.
"""
from __future__ import annotations

import os
import shutil
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Generator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

# rb-1472: the 21 test_wrapper_*/test_runtime_* helpers resolve bash via
# `shutil.which("bash")`, which on a clean Windows PATH (pytest launched from
# cmd.exe/PowerShell) picks the System32 WSL stub or the raw Git usr/bin/bash.exe
# — the latter does NOT self-configure its PATH, so coreutils go missing and the
# nested SCRIPT_DIR-based bash calls inside the wrappers fail rc=127. Prepend the
# resolved Git bin/bash.exe (login-launcher) dir so every shutil.which("bash")
# and inherited-PATH subprocess in this suite picks the robust launcher. Single
# source of truth: core/scripts/tests/_bash_helpers.resolve_bash(). Fail-open.
sys.path.insert(0, str(REPO_ROOT / "core" / "scripts" / "tests"))
try:
    from _bash_helpers import resolve_bash as _resolve_bash
    _bash_dir = os.path.dirname(_resolve_bash())
    if _bash_dir and _bash_dir not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = _bash_dir + os.pathsep + os.environ.get("PATH", "")
except Exception:
    pass  # fail-open: tests fall back to the existing shutil.which behavior

# Hermetic storage backend (lodestar-s7 test isolation): tests must NEVER touch
# real S3. After the own-cloud cutover, .env.local carries
# STORAGE_BACKEND=own-cloud; the in-process daemon fixtures here resolve
# get_backend() from os.environ, and any wrapper subprocess they spawn inherits
# this env. Pin local for the whole pytest session so test daemons stay on the
# LocalBackend rather than reaching for real S3 (or 500-ing on from_env).
os.environ["STORAGE_BACKEND"] = "local"
# Same reasoning for the per-box gate-firings segmentation flag: _gate_log.log()
# honours it on every lane (2026-08-18), and the byte-compat tests here read the
# legacy filename. Pin OFF; core/scripts/tests/conftest.py does the same.
os.environ.pop("GATE_FIRINGS_SEGMENTED", None)
# And the tree-index retrieval spool flag (): the daemon's retrieve lane
# branches on it. Pin OFF; core/scripts/tests/conftest.py does the same.
os.environ.pop("TREE_RETRIEVAL_SPOOLED", None)
# And the retrieval-trace segmented-writer flag (): the daemon's retrieve
# lane writes its trace row through `_retrieval_trace.store_name()`, which
# branches on it. Pin OFF; core/scripts/tests/conftest.py does the same.
os.environ.pop("RETRIEVAL_TRACE_SEGMENTED", None)
# And the designated-minter gate (): `store.append()` answers 403
# `designated_minter_only` for a reasoning-bank / guardrails append when
# MIND_API_DESIGNATED_MINTER is present and names another box, and it reads the
# variable per request. Measured with the variable engaged in the pytest process:
# 65 tests in 8 files went red on appends that have nothing to do with the gate
# (52 in 6 files under this tree, 13 in 2 under core/scripts/tests). Blank is the
# gate's own "no designated minter" reading, and it is a PIN rather than a pop on
# purpose: a daemon a test spawns runs `_load_env_local`, which only fills a
# variable that is ABSENT, so a pop would let the real `.env.local` arm the gate
# inside that daemon. The gate's own tests opt in with monkeypatch.setenv / env=
# (test_runtime_store_designated_minter and its siblings). Same shape as the pins
# above: the box's live setting must not decide what a hermetic test observes.
# core/scripts/tests/conftest.py does the same; test_designated_minter_suite_hermetic
# pins both, plus the invisible-suite runner's mirror.
os.environ["MIND_API_DESIGNATED_MINTER"] = ""
# And the embedding index (), the same pin for the same reason as
# core/scripts/tests/conftest.py (): the in-process daemon these tests
# run answers retrieve calls through `cosine_scores(query)` with no index_dir, so
# unpinned it reads the box's real per-box index at the checkout-default path,
# and on a box that has one it loads the real encoder stack INSIDE the pytest
# process. Measured 2026-12-16 with test_runtime_retrieve.py and
# test_retrieve_goal_experiences.py against a copy of a real index: this tree
# run alone and unpinned imported the native encoder modules in-process; with
# core/scripts/tests collected in the same run (its conftest sets this variable
# for the whole process) or with this pin, none were imported; every run green.
# A native import of that stack inside the pytest process is the class that
# killed a full-suite chunk with rc -11 (6a5041c6d0 removed that import).
# Unconditional on purpose, so neither `env -u` nor a set value reaches a test
# (guard-3259): a test that needs an index builds its own and sets it with
# monkeypatch.setenv, as test_runtime_retrieve.py does.
os.environ["MIND_EMBEDDING_INDEX_DIR"] = str(
    Path(__file__).resolve().parent / "_no_such_embedding_index"
)
# And the own-cloud lock lease (), the same pin for the same reason as
# core/scripts/tests/conftest.py: a lock taken on an own-cloud backend starts a renewal
# thread that can outlive its test and touch a later test's row. This tree had the pin
# only when core/scripts/tests was collected in the same process
# (test_conftest_pin_parity.py). The lease tests opt in with monkeypatch.setenv.
os.environ["MIND_LOCK_LEASE_RENEW"] = "0"


# Suppress the daemon stale-code check for the whole pytest session
# (). The in-process test daemons spawned below report a
# git_head_sha frozen at module-import time; when HEAD advances mid-run (a
# real commit landing during a long suite, the canonical 74-failure incident
# 2026-06-03), rt_check_staleness sees frozen != on-disk and fires a
# disruptive auto-restart mid-wrapper, corrupting the wrapper's output
# (JSONDecodeError). The check is meaningless for an in-process daemon that
# IS the current code, so pre-set the "already warned" sentinel that
# rt_check_staleness short-circuits on (_runtime.sh:169); every wrapper
# subprocess inherits it via os.environ.copy(), giving full isolation from
# both the frozen test-daemon sha AND any stale live daemon, with no
# quiescent window required.
os.environ["RT_STALENESS_WARNED"] = "1"


# Hermetic WORLD/META resolution (). MUST stay ABOVE the
# _BOOTSTRAP_ENV snapshot below — the snapshot captures whatever is live at
# import time, so clearing after it would be a no-op.
#
# MEASURED 2026-08-01 (zeta, Linux 6.8.0-136-generic). This is the
# mechanism the  scope note below records as OPEN, and it is now
# closed. mind_api/src/agent_paths.py::_resolve_src resolves in the order
# 1. MIND_WORLD env -> 2/3. .mind-data/ (when the dir exists) -> 4.
# local-paths.conf. MIND_WORLD is PRECEDENCE 1, so it beats the tmp
# project_root outright. Probed directly against the resolver with a
# conftest-shaped tmp root, varying ONLY this variable:
#     MIND_WORLD unset       -> world=/tmp/.../world          (hermetic)
#     MIND_WORLD=<production> -> world=<repo>/.mind-data/world (LEAK)
# And core/scripts/_paths.sh:262 does
#     export WORLD_DIR WORLD_PATH="$WORLD_DIR" MIND_WORLD="$WORLD_DIR"
# so ANY pytest launched from a shell that sourced _paths.sh inherits a
# production MIND_WORLD. That single fact explains both leaking files at
# once: the in-process running_daemon fixture leaks DESPITE being handed the
# tmp project_root (precedence 1 fires before project_root is consulted), and
# test_wrapper_rbguard.py::_run_wrapper propagates the same var to its
# subprocess via os.environ.copy(). One mechanism, not two.
#
# It also explains why the earlier H-WORLD probe was correctly falsified — it
# ran in a shell with MIND_WORLD unset, so it fell through to the tmp conf and
# the resolver looked innocent. The resolver IS correct; it was being handed a
# production override.
#
# Why POP rather than pin: the per-test tmp world is created by the
# `project_root` fixture and is not knowable at import time. With these unset,
# _resolve_src falls to .mind-data/ (absent under a tmp root) and then to the
# fixture's own local-paths.conf — the hermetic path, as measured above.
# BODY_WM_PATH rides the same pop for a DIFFERENT store and a different
# injector (). bash-agent-inject.py exports it on every WORKER box so
# wm.py routes working-memory I/O to the forked per-Body file; wm.py:51 reads it
# BEFORE MIND_AGENT_DIR, so it wins over any agent-dir a test hands down. The
# `running_daemon` fixture below runs the daemon IN-PROCESS, and
# aspirations_write.py::_emit_e9_skip_observation shells out to wm.py with
# `os.environ.copy()` -- so an unpopped BODY_WM_PATH sends the E9 sensory_buffer
# append into the LIVE Body's working memory instead of the tmp path the test
# asserts on. Measured on a fleet box: the two e9 cascade tests fail `assert 262 > 262`
# on a worker box and pass on a reducer box, and six synthetic fixture goal
# titles ("A clearly substantive goal title", ...) had accumulated in live fleet
# state, bound for the reducer's encoding pipeline. That second half is the worse
# one -- guard-2484's exact shape: a test writing into live fleet state while
# reporting success.
#
# POP, never pin: BODY_WM_PATH is per-SESSION, so there is no correct value to
# pin, and a blanket set would break the tests that assert on their own agent
# dir. Unset is the hermetic state -- wm.py then falls through to the agent-dir
# path the fixtures already control. guard-862 names this env var as the
# sanctioned seam for redirecting wm.py in tests; popping it here leaves that
# seam free for a test that wants it, rather than pre-empting it with the host
# box's live path.
#
#  extends the same pop to the forked-Body identity vars. MIND_SID
# is the load-bearing one: loop-state-save.py::_checkpoint_path resolves
# body_state_path(MIND_AGENT, "iteration-checkpoint.json"), which is
# Body-keyed at agents/<agent>/sessions/<MIND_SID>/... whenever MIND_SID is
# set AND a forked working-memory.yaml exists for it -- and falls back to the
# LIVE agent-wide checkpoint when no fork exists. A wrapper test's
# os.environ.copy() (test_wrapper_aspirations_retire_release_claim.py::_run)
# therefore handed the real aspirations-claim.sh the LIVE session sid, and its
# _post_claim_effects anchor wrote the live repo's iteration checkpoint on
# every successful claim. Popping MIND_SID here (before the _BOOTSTRAP_ENV
# snapshot below, which must read _UNSET) removes the ambient value entirely;
# BODY_ROLE and MIND_CHECKPOINT_PATH ride the same pop -- no test reads the
# ambient value of either, and the MIND_CHECKPOINT_PATH seam is meant to be
# set explicitly per harness, never inherited.
for _leaky in ("MIND_WORLD", "MIND_META", "BODY_WM_PATH", "MIND_SID",
               "BODY_ROLE", "MIND_CHECKPOINT_PATH"):
    os.environ.pop(_leaky, None)

#  (mirror of core/scripts/tests/conftest.py): in a checkout with no agent
# config, provision a throwaway META/WORLD tier so one module that joins them at import
# cannot abort collection of the whole run. A no-op on a configured box. The tier lives on
# _paths.META_DIR / WORLD_DIR alone and sets NO env var: an MIND_WORLD value would outrank
# the per-test tmp local-paths.conf every fixture below isolates through.
# The helper lives beside _bash_helpers in core/scripts/tests (on sys.path since line 35).
import _bare_checkout_tier  # noqa: E402
_bare_checkout_tier.install_if_unconfigured()


# --- Per-test env restore () ------------------------------------
# The two pins above are MODULE-LEVEL, i.e. applied exactly once at collection
# time. Until this fixture existed, `mind_api/tests` had no autouse fixture at
# ALL (a full-file grep for "autouse" returned nothing), so any test in this
# directory that mutated STORAGE_BACKEND / MIND_WORLD / MIND_META / MIND_AGENT
# without restoring left it mutated for EVERY test collected after it — pytest
# imports all modules into one process, so the leak also reaches tests that sort
# alphabetically earlier. `core/scripts/tests/conftest.py` has carried the
# equivalent fixture since ; this directory was the asymmetric half.
#
# Scope note, stated so nobody reads more into this than was measured: this pins
# the ENV. It does NOT by itself establish the cause of the 2026-07-31 leak of 52
# fixture records into 5 governed world stores. That investigation measured the
# WRITE PATH conclusively (this directory's test_runtime_store_rbguard.py +
# test_wrapper_rbguard.py, three pytest runs, proven by the literal `source`
# values wave-2-test / wave-2-wrapper-test plus production-sequence id allocation
# in world/changelog.jsonl) but did NOT establish the mechanism by which those
# runs' daemon reached the production world — the most natural candidate, "the
# tmp project_root resolves to the production world", was PROBED AND FALSIFIED
# (AgentPathResolver on a conftest-shaped tmp root returns the tmp world). The
# remaining mechanism is open and tracked separately. Do not treat this fixture
# as that fix.
#
# Deliberately NOT pinned here: MIND_ALLOW_TMP_OWNCLOUD_PUT. Its sibling
# conftest sets it to "1" to DISARM the own-cloud tempdir tripwire for hermetic
# pytest sessions; this directory leaves it unset, so the tripwire stays ARMED.
# Adding it would reduce safety in the exact tree where a production leak was
# observed, which is the wrong direction and outside this goal.
_UNSET = object()
# MIND_SID is NOT captured here (, supersedes the 
# capture-and-restore): it is a forked-Body session identity, not a test input.
# The module-level pop above removed the ambient value, so capturing it would
# read _UNSET and restore nothing — but the restore channel itself was the
# hazard: it re-injected the live session sid (captured on a launch context
# where the inject hook had run) before every test, re-opening the
# live-checkpoint anchor window for the wrapper harnesses. The per-test
# _scrub_body_identity_env fixture below holds the scrub instead, one-way.
# Wrapper harnesses that need a sid pass one explicitly (setdefault / env=),
# which is the production shape anyway.
#
# RT_NO_AUTOSPAWN is a flag of the runner that launched pytest, dropped as in
# core/scripts/tests/conftest.py: a test of the refusal sets it for itself.
os.environ.pop("RT_NO_AUTOSPAWN", None)
# RT_PORT_FILE is dropped before the capture, so the restore cannot hand it back: it beats a
# test's own RT_DIR, and a suite launched with it exported wrote to the live stores (measured
# 2026-12-21, core/scripts/tests/conftest.py).
os.environ.pop("RT_PORT_FILE", None)
# RUNTIME_DIR is dropped too. A launcher that exports one (deployment-shaped-run.py, a scratch dir) moves every
# test daemon's port file there, because lifecycle.runtime_dir honors it, while the wrapper under test reads
# RT_DIR alone, so each such test ended "daemon is unreachable". A test of the override sets it for itself.
os.environ.pop("RUNTIME_DIR", None)
_BOOTSTRAP_ENV = {
    key: os.environ.get(key, _UNSET)
    # BODY_WM_PATH is captured AFTER the pop loop above, so it reads _UNSET and
    # the fixture re-pops it before every test -- the same shape MIND_WORLD
    # already has. The module-level pop alone is not enough: it fires once at
    # collection, so any test that sets the var (legitimately, per guard-862)
    # would leak the redirect into every test collected after it.
    # MIND_SID is deliberately ABSENT (): the 
    # capture-and-restore was the re-injection channel -- it handed the live
    # session sid back to every test, so the wrapper harnesses'
    # os.environ.copy() carried it into the real claim wrapper and the live
    # checkpoint anchor fired. The one-way _scrub_body_identity_env fixture
    # below replaces it.
    # RT_DIR / RT_PORT_FILE / RUNTIME_DIR route a daemon client to a test's own
    # daemon; measured 2026-12-16, a fixture that never put RT_DIR back left every
    # later test routed at a deleted runtime dir (core/scripts/tests/conftest.py).
    for key in ("STORAGE_BACKEND", "MIND_WORLD", "MIND_META",
                "MIND_AGENT", "RT_STALENESS_WARNED",
                "BODY_WM_PATH", "RT_DIR", "RT_PORT_FILE", "RUNTIME_DIR")
}


@pytest.fixture(autouse=True)
def _scrub_body_identity_env():
    """Hold the forked-Body identity scrub one-way for every test ().

    The module-level pop above runs once at collection; this fixture re-pops
    MIND_SID / BODY_WM_PATH / BODY_ROLE / MIND_CHECKPOINT_PATH before each
    test, so neither a prior test's mutation nor an import-time set in a later
    module can re-open the ambient window. One-way (no restore), for the same
    reason as _scrub_daemon_client_env above: these are per-session identity
    values a test process must never hold, not inputs tests are entitled to
    see. Wrapper harnesses that need a sid or a checkpoint redirect pass one
    explicitly (env.setdefault / env= / monkeypatch.setenv), which runs after
    this fixture and stands. Duplicated in core/scripts/tests/conftest.py —
    the two test packages load independently and neither imports the other's
    conftest.
    """
    for _var in ("MIND_SID", "BODY_WM_PATH", "BODY_ROLE",
                 "MIND_CHECKPOINT_PATH"):
        os.environ.pop(_var, None)
    yield


@pytest.fixture(autouse=True)
def _pin_intended_agent_roster(monkeypatch):
    """Pin gates.intended_agent_vocab's roster to a fixed fixture superset.

    Mirror of the core/scripts/tests/conftest.py fixture of the same name —
    see its docstring for the full rationale (the gate resolves the LIVE
    deployment roster env-independently, so unpinned daemon-POSTing tests
    carrying fixture agent names are green on dev-fleet rosters and 400 on a
    single-agent prod deployment after promotion). g-115-5651: a pin that
    exists in only one test-tree conftest leaves the other tree exposed in
    mixed chunks, so the two copies MUST stay identical.
    """
    try:
        _core_scripts = str(REPO_ROOT / "core" / "scripts")
        if _core_scripts not in sys.path:  # autouse: guard against per-test growth
            sys.path.insert(0, _core_scripts)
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
    # : the daemon-side mirror of routes_away_from (the claim/update
    # guard) resolves its vocabulary through aspiration_write's OWN
    # _valid_intended_agents() -> gates.capability_route._active_agents() ->
    # _agents.get_active_agents(), a chain the two pins above do NOT reach.
    # _agents derives its roster from the CHECKOUT's world (repo-root conf),
    # env-independently, so a fresh plant -- where init-mind left no
    # team-state.yaml -- resolves {alpha} alone and `bravo` falls outside the
    # vocabulary: routes_away_from goes conservative-False and the cross-lane
    # guard goes SILENT (measured: red-ids test_claim_cross_lane_refused,
    # test_takeover_matrix[], test_wrapper_lets_the_holder... at the
    # v2.12.140 plant, green here). Pin the daemon module's function too, so
    # vocabulary verdicts are deployment-independent on BOTH entry points.
    try:
        from mind_api.src.endpoints import aspirations_write as _aw
    except ImportError:
        _aw = None
    if _aw is not None:
        monkeypatch.setattr(
            _aw, "_valid_intended_agents",
            lambda: set(_fixture_roster) | {"either"})
    yield


# : fixed routing tables + scaffolded prefixes, world-independent.
# capability_route resolves TITLE_PREFIX_ROUTES at IMPORT time from whichever
# world _world_config reaches (MIND_WORLD popped by this conftest -> the
# checkout's local-paths.conf conf). On a fresh plant that world carries EMPTY
# overlays (init-world seeds title_prefix_routes: [] and
# product_category_prefixes: [] -- "Empty = classifier returns either for every
# goal"), so every daemon-POSTing test that asserts a routed stamp failed
# 'either' == 'alpha' there and passed on a populated dev box (measured: the 6
# pipeline + 2 wrapper reds of  item 8). Same pattern as
# core/scripts/tests/test_capability_route.py::_setup: pin FIXED tables on the
# module object the in-process daemon imported. evaluate() reads the module
# globals at CALL time, so monkeypatch reaches the daemon.
_FIXTURE_TITLE_PREFIX_ROUTES = {
    "investigate:": ("either", 0.40, "fixture: work-type prefix, no domain owner"),
    "build:": ("alpha", 0.85, "fixture: build -> alpha"),
    "fix:": ("alpha", 0.82, "fixture: fix -> alpha"),
    "implement:": ("alpha", 0.88, "fixture: implement -> alpha"),
    "apply:": ("alpha", 0.80, "fixture: apply -> alpha"),
    "audit:": ("bravo", 0.80, "fixture: audit -> bravo"),
}
_FIXTURE_PRODUCT_PREFIXES = ("npc-", "ayoai-", "processor-", "intelligence-")
# : capability_route.evaluate()'s X-Mind-Route-To bypass is
# ROSTER-GATED (line ~356: `if route_to in _active_agents() or route_to ==
# "either"`). On a fresh plant the checkout roster is {alpha} alone, so a
# route_to=bravo header is IGNORED and the goal falls through to the
# classifier -- red: test_recurring_route_to_header_still_wins ('either' ==
# 'bravo', measured at the plant). Pin the roster accessor too. Tier-2/3
# never consult it with the empty category/heuristic tables pinned above;
# only the route_to bypass and the no-route warning read it.
_FIXTURE_AGENT_ROSTER = ("alpha", "bravo", "charlie", "delta", "echo",
                         "foxtrot", "omni", "zeta")


@pytest.fixture(autouse=True)
def _pin_routing_gates(monkeypatch):
    """Pin capability-route tables, roster and the scaffolded-exploration
    prefixes to fixed fixture values for every test in this tree (g-360-44).

    Fail-open on ImportError: a stripped-down context that cannot import the
    gate packages skips the pin rather than erroring every test (same posture
    as _pin_intended_agent_roster above).
    """
    try:
        import gates.capability_route as _cr
        import gates.scaffolded_exploration as _se
        from mind_api.src.endpoints import aspirations_write as _aw
    except ImportError:
        yield
        return
    monkeypatch.setattr(
        _cr, "TITLE_PREFIX_ROUTES", dict(_FIXTURE_TITLE_PREFIX_ROUTES))
    monkeypatch.setattr(_cr, "CATEGORY_ROUTES", {})
    monkeypatch.setattr(_cr, "DESCRIPTION_HEURISTICS", [])
    monkeypatch.setattr(
        _cr, "_active_agents", lambda: _FIXTURE_AGENT_ROSTER)
    # scaffolded_exploration.evaluate binds DEFAULT_PRODUCT_PREFIXES as a
    # DEF-TIME default arg, so patching the module constant is inert for the
    # daemon's `_scaff_eval(goal, override_no_investigate=...)` call. Wrap the
    # function the daemon imported instead, injecting the fixture prefixes.
    _orig_eval = _se.evaluate

    def _pinned_eval(goal, **kw):
        kw.setdefault("product_category_prefixes", _FIXTURE_PRODUCT_PREFIXES)
        return _orig_eval(goal, **kw)

    monkeypatch.setattr(_aw, "_scaff_eval", _pinned_eval)
    yield


@pytest.fixture(autouse=True)
def _scrub_daemon_client_env():
    """Clear MIND_API_TOKEN / MIND_API_BIND / MIND_API_PORT before every test
    (g-115-10006).

    THE DEFECT THIS REMOVES, and this directory is where it bites hardest —
    every daemon here is in-process. `mind_api/src/server.py` reads
    MIND_API_TOKEN from os.environ on EVERY request and refuses anything
    without a matching `Authorization: Bearer` header, before any handler runs.
    The fixture daemons inherit whatever the launching shell exported; the test
    clients send no header. On a box whose shell carries the variable, every
    fixture-backed test fails 401 upstream of the code under test. Measured on
    a fleet box 2026-09-15: 432 failures with 1130 `missing or invalid bearer token`
    lines, against 8 failures and ZERO bearer lines for the same selection run
    under `env -u`. The suite was not broken — it was unauthenticated.

    POPPED, NOT SNAPSHOT-AND-RESTORED, unlike `_restore_env_per_test` below:
    that fixture protects values tests are entitled to see, while this removes
    an ambient credential the test process must never hold. Restoring between
    tests would re-open the window for the next fixture daemon. The variables
    are deliberately NOT added to _BOOTSTRAP_ENV for the same reason.

    Tests that genuinely exercise bearer auth set the variable themselves in
    the test body (monkeypatch.setenv), which runs after this fixture, so their
    value stands. Duplicated verbatim in core/scripts/tests/conftest.py — the
    two test packages load independently and neither imports the other's
    conftest, so sharing three lines of pops would need a third importable home.
    """
    for _var in ("MIND_API_TOKEN", "MIND_API_BIND", "MIND_API_PORT"):
        os.environ.pop(_var, None)
    yield


@pytest.fixture(autouse=True)
def _restore_env_per_test():
    """Re-pin the session env before every test in this directory.

    Runs BEFORE the test body, so a test that legitimately needs a different
    env still overrides it inside the body (and monkeypatch still unwinds its
    own changes afterwards) — this fixture only undoes collection-time and
    prior-test pollution.
    """
    for key, value in _BOOTSTRAP_ENV.items():
        if value is _UNSET:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    # : restore the DERIVED backend too, not just the input env vars
    # — the mirror of core/scripts/tests/conftest.py's  reset, which
    # this directory lacked. get_backend() memoizes _ACTIVE_BACKEND
    # process-wide and freezes the governed-root map into the instance, and
    # mind_api/src imports storage_backend by that exact module name
    # (store_registry, server, admin), so in a mixed full-suite chunk a prior
    # test's backend — built against a tmp world that no longer exists —
    # survives the env restore above and poisons this directory's in-process
    # daemons. Guarded on sys.modules (never force the import); no try/except
    # (a raising reset is real signal, per the core conftest's rationale).
    _sb = sys.modules.get("storage_backend")
    if _sb is not None and hasattr(_sb, "reset_backend_for_tests"):
        _sb.reset_backend_for_tests()
    yield


@pytest.fixture(autouse=True)
def _forget_add_goal_replays():
    """Empty the daemon's add-goal replay memory before every test ().

    In-process daemons share it, and it keys on the store's file path plus the
    request. pytest.ini deletes a passed test's tmp_path, so a later test whose
    name starts with the same 30 characters can get that path again, and its
    identical seed request is then answered from the earlier test: no goal is
    written. Duplicated in core/scripts/tests/conftest.py.
    """
    aw = sys.modules.get("mind_api.src.endpoints.aspirations_write")
    if aw is not None:  # never force the import
        aw._add_goal_replay.clear()
    yield


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    """A throwaway PROJECT_ROOT with a minimal layout the daemon needs."""
    pr = tmp_path / "repo"
    pr.mkdir()
    # Minimal agent dir with a local-paths.conf pointing at a tmp world.
    # Phase 2.5.D layout: agent dirs live under agents/ parent. Must match
    # AGENTS_PARENT_DIR in core/scripts/_paths.py / mind_api/src/agent_paths.py.
    (pr / "agents").mkdir()
    agent = pr / "agents" / "alpha"
    agent.mkdir()
    world = pr / "world"
    world.mkdir()
    # Phase 2.5.D + Finding A (no PROJECT_ROOT/world fallback): every agent the
    # test suite references via the agent header MUST have its own
    # local-paths.conf pointing at this same tmp world, otherwise the daemon's
    # agent_paths resolver raises (Plan v1 step 0.1 hard-cut). Cross-agent test
    # references: bravo, charlie, delta, zeta. Cheap to pre-seed all.
    for sibling in ("bravo", "charlie", "delta", "zeta", "echo"):
        (pr / "agents" / sibling).mkdir()
        # local-paths.conf written AFTER world/meta dirs exist, below.
    (world / "aspirations.jsonl").write_text(
        '{"id":"asp-001","title":"Test","status":"active","priority":"LOW",'
        '"archived":false,"goals":[],"progress":{"completed_goals":0,"total_goals":0}}\n',
        encoding="utf-8",
    )
    meta = pr / "meta"
    meta.mkdir()
    conf_body = f"WORLD_PATH={world.as_posix()}\nMETA_PATH={meta.as_posix()}\n"
    (agent / "local-paths.conf").write_text(conf_body, encoding="utf-8")
    # Mirror to pre-seeded siblings (bravo/charlie/delta/zeta/echo).
    for sibling in ("bravo", "charlie", "delta", "zeta", "echo"):
        (pr / "agents" / sibling / "local-paths.conf").write_text(
            conf_body, encoding="utf-8"
        )
    # Agent-local aspirations (so source=agent works)
    (agent / "aspirations.jsonl").write_text(
        '{"id":"asp-100","title":"AgentLocal","status":"active","priority":"LOW",'
        '"archived":false,"goals":[],"progress":{"completed_goals":0,"total_goals":0}}\n',
        encoding="utf-8",
    )

    # Minimal core/config/tree.yaml. The real daemon's project_root ALWAYS
    # carries this (it's part of the framework); the tree-write reparent op's
    # D_max gate reads it via _merged_config (which, mirroring the CLI's
    # no-silent-fallback contract rb-215/rb-275, opens it unconditionally —
    # unlike _load_competence_config, which tolerates a missing file). Seed it
    # with the canonical D_max + competence_mapping so the temp repo matches
    # production shape.
    core_config = pr / "core" / "config"
    core_config.mkdir(parents=True)
    (core_config / "tree.yaml").write_text(
        "config:\n"
        "  D_max: 20\n"
        "domain_health:\n"
        "  competence_mapping:\n"
        "    EXPLORE: 0.25\n"
        "    CALIBRATE: 0.50\n"
        "    EXPLOIT: 0.75\n"
        "    MASTER: 1.00\n",
        encoding="utf-8",
    )

    # Minimal _tree.yaml for tree-find-node tests. parse_front_matter handles
    # missing .md files gracefully (returns {}), so we don't need to write
    # any node .md files — the substring/key match channels still fire.
    tree_dir = world / "knowledge" / "tree"
    tree_dir.mkdir(parents=True)
    (tree_dir / "_tree.yaml").write_text(
        "nodes:\n"
        "  alpha-test-node:\n"
        "    summary: 'A test node about alpha matching'\n"
        "    file: world/knowledge/tree/alpha-test-node.md\n"
        "    depth: 1\n"
        "    children: []\n"
        "  beta-other-node:\n"
        "    summary: 'A different node about beta'\n"
        "    file: world/knowledge/tree/beta-other-node.md\n"
        "    depth: 1\n"
        "    children: [alpha-test-node]\n"
        "entity_index: {}\n",
        encoding="utf-8",
    )

    # Minimal working-memory.yaml for wm-read tests.
    session = agent / "session"
    session.mkdir()
    (session / "working-memory.yaml").write_text(
        "slots:\n"
        "  active_context:\n"
        "    summary: 'currently testing the runtime'\n"
        "    experience_refs: []\n"
        "    retrieval_manifest: null\n"
        "  active_strategy: 'depth-first'\n"
        "encoding_queue:\n"
        "  - 'item-1'\n"
        "  - 'item-2'\n"
        "session_id: 'test-sid-001'\n"
        "session_start: '2026-05-12T00:00:00'\n",
        encoding="utf-8",
    )

    # --- PR 4 seeds ---------------------------------------------------------
    # Pipeline: one active + one resolved record, plus a meta file with counts.
    (world / "pipeline.jsonl").write_text(
        '{"id":"2026-05-12_test-active","stage":"active","title":"Test active",'
        '"reflected":false}\n'
        '{"id":"2026-05-12_test-resolved","stage":"resolved","title":"Test resolved",'
        '"outcome":"correct","reflected":true,"replay_metadata":{"next_review_date":"2025-01-01"}}\n',
        encoding="utf-8",
    )
    (world / "pipeline-archive.jsonl").write_text("", encoding="utf-8")
    (world / "pipeline-meta.json").write_text(
        '{"stage_counts":{"discovered":0,"active":1,"resolved":1,"archived":0},'
        '"accuracy":{"correct":1,"total":1}}',
        encoding="utf-8",
    )

    # Reasoning-bank: one active, one universal (applies_to=any), one retired.
    (world / "reasoning-bank.jsonl").write_text(
        '{"id":"rb-001","type":"insight","category":"alpha-cat","title":"T1",'
        '"status":"active","applies_to":"framework","tags":["test","alpha"],'
        '"created":"2026-05-10T10:00:00",'
        '"utilization":{"times_helpful":0,"times_inferred_helpful":0,"times_cited":0,'
        '"retrieval_count":0,"utilization_score":0.0}}\n'
        '{"id":"rb-002","type":"lesson","category":"framework-loop","title":"Universal",'
        '"status":"active","applies_to":"any","tags":["uni"],'
        '"created":"2026-05-11T10:00:00",'
        '"utilization":{"times_helpful":3,"times_inferred_helpful":0,"times_cited":0,'
        '"retrieval_count":5,"utilization_score":0.5}}\n'
        '{"id":"rb-003","type":"insight","category":"alpha-cat","title":"Retired",'
        '"status":"retired","applies_to":"framework","tags":[],'
        '"created":"2026-05-09T10:00:00",'
        '"utilization":{"times_helpful":0,"times_inferred_helpful":0,"times_cited":0,'
        '"retrieval_count":0,"utilization_score":0.0}}\n',
        encoding="utf-8",
    )

    # Guardrails: two active, one retired.
    (world / "guardrails.jsonl").write_text(
        '{"id":"guard-001","category":"infra","rule":"check infra first",'
        '"status":"active","when_to_use":"always",'
        '"utilization":{"times_helpful":0,"times_inferred_helpful":0,"times_cited":0,'
        '"retrieval_count":0,"utilization_score":0.0}}\n'
        '{"id":"guard-002","category":"safety","rule":"verify before assuming",'
        '"status":"active","when_to_use":"on negation",'
        '"utilization":{"times_helpful":0,"times_inferred_helpful":0,"times_cited":0,'
        '"retrieval_count":0,"utilization_score":0.0}}\n'
        '{"id":"guard-099","category":"infra","rule":"old rule",'
        '"status":"retired","when_to_use":"never",'
        '"utilization":{"times_helpful":0,"times_inferred_helpful":0,"times_cited":0,'
        '"retrieval_count":0,"utilization_score":0.0}}\n',
        encoding="utf-8",
    )

    # Pattern signatures
    (world / "pattern-signatures.jsonl").write_text(
        '{"id":"sig-001","name":"alpha pattern","validation_status":"validated",'
        '"status":"active","outcome_stats":{"accuracy":0.8,"confirmed":4,"total":5}}\n'
        '{"id":"sig-002","name":"beta pattern","validation_status":"pending",'
        '"status":"retired","outcome_stats":{"accuracy":0,"confirmed":0,"total":0}}\n',
        encoding="utf-8",
    )

    # Spark questions (lives under META_DIR)
    (meta / "spark-questions.jsonl").write_text(
        '{"id":"sq-001","type":"question","status":"active","text":"What works?",'
        '"yield_rate":0.5,"times_asked":4,"sparks_generated":2}\n'
        '{"id":"sq-c01","type":"candidate","text":"candidate question text"}\n',
        encoding="utf-8",
    )

    # Experience (agent-local)
    (agent / "experience.jsonl").write_text(
        '{"id":"exp-test-1","type":"insight","category":"alpha-cat","summary":"t1",'
        '"goal_id":"g-001-01","hypothesis_id":"hyp-1","created":"2026-05-10T08:00:00",'
        '"retrieval_stats":{"retrieval_count":10}}\n'
        '{"id":"exp-test-2","type":"lesson","category":"beta-cat","summary":"t2",'
        '"goal_id":"g-001-02","created":"2026-05-12T08:00:00",'
        '"retrieval_stats":{"retrieval_count":2}}\n',
        encoding="utf-8",
    )
    (agent / "experience-archive.jsonl").write_text("", encoding="utf-8")
    (agent / "experience-meta.json").write_text(
        '{"total_records":2,"by_category":{"alpha-cat":1,"beta-cat":1}}',
        encoding="utf-8",
    )

    # Journal (agent-local)
    (agent / "journal.jsonl").write_text(
        '{"session":1,"date":"2026-05-10","goals_completed":["g-001-01"],'
        '"key_events":["start"],"tags":["initial"]}\n'
        '{"session":2,"date":"2026-05-11","goals_completed":["g-001-02","g-001-03"],'
        '"key_events":[],"tags":["routine"]}\n',
        encoding="utf-8",
    )

    # Board: one channel with two messages.
    board = world / "board"
    board.mkdir()
    (board / "general.jsonl").write_text(
        '{"id":"msg-1","author":"alpha","timestamp":"2026-05-12T10:00:00",'
        '"channel":"general","type":"status","text":"hello","reply_to":null,'
        '"tags":["greeting"]}\n'
        '{"id":"msg-2","author":"bravo","timestamp":"2026-05-12T10:01:00",'
        '"channel":"general","type":"claim","text":"working on g-001-99",'
        '"reply_to":null,"tags":["g-001-99"]}\n',
        encoding="utf-8",
    )

    # Team-state
    (world / "team-state.yaml").write_text(
        "last_updated: '2026-05-12T12:00:00'\n"
        "last_updated_by: alpha\n"
        "strategic_focus:\n"
        "  primary: 'building runtime'\n"
        "  rationale: 'speedup'\n"
        "  set_by: alpha\n"
        "  set_at: '2026-05-12T11:00:00'\n"
        "  acknowledged_by: ['bravo']\n"
        "active_blockers: []\n"
        "recent_completions: []\n"
        "agent_status:\n"
        "  alpha:\n"
        "    last_active: '2026-05-12T12:00:00'\n"
        "  bravo:\n"
        "    last_active: '2026-05-12T11:55:00'\n"
        "critical_blockers: []\n",
        encoding="utf-8",
    )
    return pr


@pytest.fixture
def running_daemon(project_root: Path) -> Generator[tuple, None, None]:
    """Start a daemon in a background thread; yield (project_root, port)."""
    from mind_api.src.server import Server

    server = Server(project_root=project_root, port=0)

    # Mirror Server.start() but in a thread we can join cleanly.
    from mind_api.src import lifecycle

    # Build the bound handler ourselves so we can capture the http server
    # before serve_forever blocks the thread.
    from http.server import ThreadingHTTPServer
    from mind_api.src.server import _Handler

    handler_cls = type(
        "_BoundHandler", (_Handler,), {
            "routes": server.routes,
            "resolver": server.resolver,
            "access_log_path": lifecycle.access_log(project_root),
            "pid": 0,
            "port": 0,
        },
    )

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    port = httpd.server_address[1]
    handler_cls.port = port
    handler_cls.pid = 12345

    lifecycle.write_pid_and_port_atomic(project_root, 12345, port)

    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    # Wait briefly for the listener to come up.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.05):
                break
        except OSError:
            time.sleep(0.02)

    try:
        yield project_root, port
    finally:
        httpd.shutdown()
        httpd.server_close()
        lifecycle.clear_runtime_files(project_root)
