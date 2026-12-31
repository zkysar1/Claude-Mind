"""Entry point: `python3 -m mind_api.src [--port N] [--foreground]`.

The daemon resolves PROJECT_ROOT as the parent of `mind_api/` containing this
module — same convention the existing shell scripts use. Port defaults to 0
(OS-assigned), discoverable via mind_api/state/daemon.port.

The daemon never daemonises itself. Backgrounding is the wrapper's job
(`_runtime.sh` uses `nohup` on POSIX, `start /B` on Windows). The daemon
just binds, writes PID/port, and serves until the process exits.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import random
import signal
import sys
import threading
import time
from pathlib import Path

from . import __version__
from . import lifecycle
from .server import Server, drain_seconds

# Stale spawn-lock TTL. If a crashed previous spawn left the lock file behind,
# any spawn attempt older than this is treated as dead and the file is reused.
# 30s is much longer than a healthy spawn (≤2s for bind + ready) but short
# enough that operator-visible delays remain bounded.
_SPAWN_LOCK_STALE_SECONDS = 30

# Self-supersession poll interval (seconds). The daemon's idle main thread
# re-reads mind_api/state/daemon.pid every interval; if it no longer names this
# process a newer daemon has taken over and this one exits (orphan self-reap).
# One tiny file read per interval on an otherwise-blocked thread — far below
# any operator-perceptible orphan-pileup window.
_SUPERSEDE_CHECK_SECONDS = 10
# How long a start waits for its own pid and port files to be on disk.
_PUBLISH_WAIT_SECONDS = 30.0

# How long a start waits for a home that another machine's daemon holds (lifecycle.foreign_host_hold): longer than the
# hold lasts once that daemon is gone. A hosted home's unit gives up for good after five failed starts in 300 s, and
# with a wait of this length it never counts as many.
_HOLD_WAIT_SECONDS = lifecycle.HOST_HOLD_SECONDS + 10.0

# guard-7940: cadence (seconds) at which a serving daemon repeats the sweep-owner start
# check (_live_sweep_owner_refusal) and yields to a live owner of its mirror. The start
# check cannot see an owner that appears later. One or two small lock reads per root.
_YIELD_CHECK_SECONDS = 60

# B15: cadence (seconds) of the own-cloud governed-dir mirror sweep. The sweep is
# incremental (an mtime manifest skips unchanged files), so a tick is an os.walk +
# local stat per governed file plus an S3 HEAD/PUT only for files that changed
# since the last tick. 120s keeps cross-machine staleness of raw-write / LLM-tool
# writes bounded without per-tick S3 cost on a quiescent tree. Override via
# OWNCLOUD_SYNC_INTERVAL to override.
_OWNCLOUD_SYNC_DEFAULT_INTERVAL = 120

#  Gap A: every Nth push-sweep cycle, ALSO run the PULL half
# (owncloud_sync.pull_sweep) so peer-side S3 advances reach this box's local
# mirror for raw-read consumers (bare-bash world/scripts execs, grep/Read of
# tree .md) that never touch the backend read-through. A pull tick is one flat
# paginated LIST per governed root (world+meta, ~1 request per 1000 objects)
# + a local ETag-vs-baseline pre-filter; only peer-moved files incur HEAD/GET.
# Default 5 (with the 120s push interval -> a pull every ~10 min; peer writes
# become locally visible well inside the staleness windows that bit us:
# a stale alert-sweep.sh ran in production, a false OHS-drift verdict).
# Override via OWNCLOUD_PULL_EVERY_N; 0 disables the pull half.
_OWNCLOUD_PULL_DEFAULT_EVERY_N = 5
# A pull stops after this many seconds of fetching and goes on right after the next push
# sweep: the two share a thread, and a new box has hours of files to fetch. One box pushed
# nothing for 2 h 17 min behind its first pull (measured 2026-12-22).
_OWNCLOUD_PULL_BUDGET_S = 600

# Every Nth push sweep asks each file for its mtime; the passes between take "unchanged" from the folder listings
# (owncloud_sync._walk). On a Windows box whose store holds 239k files a pass that asks every file cost 99 s of CPU, so
# the sweep thread ran without pause (measured 2026-12-15). A listing there can lag a file its writer still holds open:
# N passes bound how long such a change can wait. Override via OWNCLOUD_EXACT_EVERY_N; 1 makes every pass ask every file.
_OWNCLOUD_EXACT_EVERY_N = 5

# : the sweep cadence is jittered, and a box with no agent session parks.
# Every wait is the interval times a uniform draw in [1 - J, 1 + J]; the first sweep
# waits a random extra offset and the pull counter starts at a random phase. Without
# them, daemons restarted together (a code roll restarts a fleet inside minutes) share
# one clock: their pulls all fall on the 5th cycle, 30 s + 4 intervals after start.
_OWNCLOUD_SYNC_JITTER = 0.20
_OWNCLOUD_START_OFFSET_MAX_S = 300
# With no agent session on the box nothing reads its mirror, so the thread runs no
# sweep or pull and re-checks every _OWNCLOUD_PARK_POLL_S: a session dir appearing
# (/start writes agents/<name>/sessions/<SID>/) resumes it within that poll.
_OWNCLOUD_PARK_POLL_S = 15


def _jittered_wait(interval: float, elapsed: float, rng) -> float:
    """Seconds until the next cycle: `interval` scaled by a uniform draw in
    [1 - _OWNCLOUD_SYNC_JITTER, 1 + _OWNCLOUD_SYNC_JITTER], less the `elapsed` the
    cycle took, and never under 1 s."""
    scale = rng.uniform(1.0 - _OWNCLOUD_SYNC_JITTER, 1.0 + _OWNCLOUD_SYNC_JITTER)
    return max(1.0, interval * scale - elapsed)


def _agent_session_bound(project_root: Path) -> bool:
    """True when some agent has a per-session dir on this box
    (agents/<name>/sessions/<SID>/, which /start writes when it binds a session).
    False only when every agent's sessions dir is absent or empty. A box that
    cannot be read answers True, so it keeps sweeping."""
    from .agent_paths import AGENTS_PARENT_DIR, SESSIONS_DIRNAME
    try:
        agents_root = project_root / AGENTS_PARENT_DIR if AGENTS_PARENT_DIR else project_root
        with os.scandir(agents_root) as agents:
            for agent in agents:
                try:
                    with os.scandir(os.path.join(agent.path, SESSIONS_DIRNAME)) as sessions:
                        if next(sessions, None) is not None:
                            return True
                except (FileNotFoundError, NotADirectoryError):
                    continue
        return False
    except OSError:
        return True


def _project_root() -> Path:
    """Resolve PROJECT_ROOT — the directory containing `mind_api/`."""
    return Path(__file__).resolve().parent.parent.parent


# N3 de-overload (2026-06-05, user sign-off): the daemon loads from .env.local
# ONLY this EXACT set of storage-backend config keys, plus the MIND_AWS_* scoped
# credential FAMILY (prefix) and AWS_DEFAULT_REGION. Replaces the old broad
# `startswith("MIND_")` filter — MIND_ now means EXCLUSIVELY the credential family,
# so a stray host STORAGE_*/ENVIRONMENT_* var in .env.local cannot leak into the
# daemon env. Hard cutover, no back-compat: .env.local MUST use the new key names
# (the daemon will not see an old MIND_-prefixed storage key). Adding a NEW daemon
# config var means adding its exact key here (intentional friction — the security
# boundary is explicit).
_N3_ALLOWED_EXACT = frozenset({
    "MACHINE_ID", "MACHINE_MULTI", "RUNTIME_DIR", "STORAGE_BACKEND",
    "STORAGE_S3_BUCKET", "STORAGE_DDB_SESSIONS_TABLE", "STORAGE_DDB_LOCK_TABLE",
    #  object-store endpoint override (a non-secret URL; blank/unset =
    # the regional cloud endpoint). Until 2026-09-11 it was absent here, so a
    # flipped .env.local reached the daemon ONLY through get_backend()'s
    # best-effort _bootstrap_env_defaults self-heal ( readiness check).
    "STORAGE_S3_ENDPOINT_URL",
    "OWNCLOUD_SYNC_INTERVAL", "OWNCLOUD_CACHE_TTL",
    # : OWNCLOUD_PULL_EVERY_N is READ at _start_owncloud_sync_thread
    # (0 disables the pull half) and is documented as an override at the constant
    # above — but it was absent here, so `_load_env_local` silently skipped it and
    # setting it in .env.local did nothing. It only ever worked when exported into
    # the launch env, which is not where any other daemon setting lives. Same
    # non-secret integer cadence knob as OWNCLOUD_SYNC_INTERVAL beside it, so it
    # carries no additional exposure. Found while fixing the sibling defect on the
    # sync-pause control; test_owncloud_sync_controls.py now pins read⇔loadable.
    "OWNCLOUD_PULL_EVERY_N",
    # OWNCLOUD_EXACT_EVERY_N is READ at _start_owncloud_sync_thread (every Nth push sweep asks each
    # file; 1 turns the listing passes off): the same kind of cadence integer as the two above.
    "OWNCLOUD_EXACT_EVERY_N",
    # : OWNCLOUD_SWEEP_OWNER=off is the kill switch of the per-root sweep
    # owner gate (core/scripts/owncloud_sweep_owner.py); unset keeps the gate ON. It is
    # READ in _start_owncloud_sync_thread, so it is listed here for the read⇔loadable
    # pin (test_owncloud_sync_controls.py). Non-secret flag, same class as the interval.
    "OWNCLOUD_SWEEP_OWNER",
    # : OWNCLOUD_PARK_WITHOUT_AGENT=off keeps the sweep running on a box with no
    # agent session. READ in _start_owncloud_sync_thread, so it is listed here for the
    # read<->loadable pin (test_owncloud_sync_controls.py). Non-secret flag.
    "OWNCLOUD_PARK_WITHOUT_AGENT",
    # : OWNCLOUD_SCHEDULED_AGENT_PULL=off turns off the sweep thread's
    # agent-file delivery pull (core/scripts/owncloud_sync.py, on by default).
    # Non-secret flag.
    "OWNCLOUD_SCHEDULED_AGENT_PULL",
    "ENVIRONMENT_ID",
    # FR-4/FR-5 (BRD Shared-State-API): daemon auth token (a secret,
    # loaded like the MIND_AWS_* scoped-credential family) + the opt-in
    # non-loopback bind interface. Both default-absent → localhost-only no-auth
    # (byte-identical legacy behavior). MIND_API_BIND!=loopback fail-closes in
    # server.start() unless MIND_API_TOKEN is set.
    "MIND_API_TOKEN", "MIND_API_BIND",
    # : the LAN object cache's CLIENT half. `OwnCloudBackend._cache_fetch`
    # reads both (core/scripts/owncloud_backend.py, `_cache_fetch` — anchored by
    # function name because the line numbers this cited had already drifted once,
    # in the very change that added the TOKEN key below) and the daemon IS the
    # client on every box — but neither key was here, so setting the documented
    # flag in .env.local silently did nothing and the cache could only ever be
    # enabled by exporting into the launch env, "which is not where any other
    # daemon setting lives" (the OWNCLOUD_PULL_EVERY_N note above — same defect,
    # ; this is its third and fourth instance).
    # Non-secret: a base URL and a float timeout, same class as OWNCLOUD_CACHE_TTL
    # two lines up — which is read in that SAME backend module and was already
    # allowed here, so backend-read OWNCLOUD_* keys belonging in this list is
    # established practice, not a new precedent. guard-1900 / guard-3485.
    "OWNCLOUD_OBJECT_CACHE", "OWNCLOUD_OBJECT_CACHE_TIMEOUT",
    #  item 5, DECIDED (option B — decouple): the cache client's own
    # Bearer credential, read in `OwnCloudBackend._cache_fetch` with a fallback
    # to MIND_API_TOKEN. It exists so a CLIENT box can hold the cache credential
    # WITHOUT setting MIND_API_TOKEN, which would additionally flip that box's
    # own daemon to FR-4 auth-required at its next start — a fleet-wide posture
    # change no goal decided, whose blast radius under daemon-only architecture
    # is a total agent wedge. SECRET (a bearer token), so `_is_secret_env_key`
    # below names it too; unlike the two non-secret keys above, this one's VALUE
    # must never be printed. Same shared value as the host's MIND_API_TOKEN, so
    # it is deliberately UNSCOPED (no `__AGENT` suffix): every client presents
    # the same token to the one cache host.
    "OWNCLOUD_OBJECT_CACHE_TOKEN",
    # : MIND_API_PORT pins the daemon's LISTEN port. Default-absent =>
    # 0 => the OS-assigned port this daemon has always used, so adding the key
    # changes nothing until someone sets it. It belongs on THIS surface for the
    # same reason MIND_API_TOKEN / MIND_API_BIND six lines up do: .env.local is
    # re-read at EVERY start, including the auto-respawn a SHA move triggers,
    # whereas the two spawn wrappers are declared twins ("fix both or neither"
    # at mind-api-start.sh) that a THIRD spawn path would silently bypass.
    # Non-secret integer, same class as the cadence knobs above. Read in main()
    # — the reader landed in the same change as this entry (guard-3485: a key
    # in an allowlist with no reader is inert, and a reader not in the
    # allowlist never receives the value; this defect's first three instances
    # were OWNCLOUD_PULL_EVERY_N and the OBJECT_CACHE pair right above).
    "MIND_API_PORT",
    #  outcome 4: the LAN object cache's own size knobs, read at MODULE
    # IMPORT in mind_api/src/endpoints/cache_object.py (_MAX_BYTES 4 GiB default,
    # _MAX_OBJECT_BYTES 256 MiB). FIFTH instance of the guard-3485 class in this
    # one feature — and the first found on the ENDPOINT surface rather than the
    # entry point or the backend, which is why the pin missed it twice over: its
    # ENV_READ_SOURCES did not scan mind_api/src/endpoints at all, AND its regex
    # matched only OWNCLOUD_*, so this MIND_API_* pair escaped on BOTH axes.
    # Both widened in mind_api/tests/test_owncloud_sync_controls.py this change;
    # measured blast radius of the widening was exactly these two keys across all
    # 24 endpoint modules, zero collateral (guard-1562/guard-2499).
    # Not academic: measured live on a fleet box 2026-09-07, the cache sat at 4.28 GB
    # against a 4.29 GB cap (99.65%) with 1290 evictions in 2.42h holding
    # hit_ratio at 0.60, on a box with 118G free — i.e. the one control that
    # relieves the thrash was unreachable through .env.local, the documented
    # channel. Non-secret integers, same class as MIND_API_PORT above.
    "MIND_API_CACHE_MAX_BYTES", "MIND_API_CACHE_MAX_OBJECT_BYTES",
    # : the utilization counter-spool cutover flag, read at CALL TIME
    # by `_utilization_store.spooled_enabled()` and branched on in BOTH daemon
    # write lanes — `endpoints/store.py` (the increment endpoint) and
    # `retrieve.py` (the retrieval_count bump). SIXTH instance of the guard-3485
    # class, and the first whose reader is the CUTOVER GATE itself, which is why
    # it stayed invisible: the flip was declared in `.claude/settings.json` env
    # ("FLIP — UTILIZATION_COUNTERS_SPOOLED=1 fleet-wide", 2026-08-19), and that
    # block reaches Claude Code's own Bash calls but NOT a detached daemon. So
    # every CLI read saw the flag ON while the daemon that performs every write
    # saw it OFF — the flip never took effect where the writes happen.
    # MEASURED 2026-09-15 on a fleet box: daemon pid 745 (parent=init) carried 20 env
    # keys and 10 of settings.json's 12 were absent, this one among them;
    # `spooled_enabled()` returned False in that env and True in a Bash call,
    # positive-controlled both directions. Consequence: increments took the
    # legacy RMW lane into the record's EMBEDDED utilization block, while every
    # reader goes through `utilization_of`, which is sidecar-wins-wholesale and
    # does NOT gate on this flag — so a credit was written somewhere no reader
    # looks, and no flush reconciles it (the flusher drains spool -> sidecar,
    # and with nothing spooling there was no spool: both `.spool.last-flush`
    # stamps sat 6.5h older than the daemon's own start).
    # Non-secret boolean, same class as the cadence knobs above.
    "UTILIZATION_COUNTERS_SPOOLED",
    # : the tree-index retrieval spool flag, read at CALL TIME by
    # `_tree_retrieval_spool.spooled_enabled()` in `retrieve.load_tree_nodes`, which
    # the daemon runs in-request. The flip itself reaches the daemon through the
    # settings overlay at spawn (`daemon_overlay_settings_env`, : every
    # committed settings key the spawning shell lacks is filled in). THIS entry is the
    # `.env.local` channel, kept so a declaration there is honoured like the key
    # above (guard-3485: a reader missing from this list never receives the value).
    # Non-secret boolean.
    "TREE_RETRIEVAL_SPOOLED",
    # : the retrieval-trace segmented-writer flag, read at CALL TIME by
    # `_retrieval_trace.segmented_enabled()` (through `store_name()`) in
    # `retrieve._log_retrieval_trace`, which the daemon runs in-request for every
    # retrieve (`endpoints/retrieve.py` calls it). The flip itself reaches the
    # daemon through the settings overlay at spawn (`daemon_overlay_settings_env`,
    # ). THIS entry is the `.env.local` channel, kept so a declaration
    # there is honoured like the keys above (guard-3485), AND it is the
    # in-boundary change that arms the daemon recycle: `mind-api-code-changed.sh`
    # watches only mind_api/src and core/scripts/_*.py, so a settings-only flip
    # arms nothing and a running daemon keeps appending to the legacy file
    # (rb-8458). Non-secret boolean.
    "RETRIEVAL_TRACE_SEGMENTED",
    # : the designated minter. READ per request in
    # `endpoints/store.py` (`_minter_verdict`) as the exact literal
    # `os.environ.get("MIND_API_DESIGNATED_MINTER")`, which the read-loadable pin in
    # tests/test_owncloud_sync_controls.py scans for (the MIND_API_ family). Its value
    # is the MACHINE_ID of the ONE box that may mint reasoning-bank and guardrail
    # ids; unset or blank = no gate. Without this entry the loader would skip it and
    # the gate could never be armed through .env.local (guard-3485). Non-secret.
    "MIND_API_DESIGNATED_MINTER",
})


# Keys whose VALUES must never be printed. `_load_env_local` also accepts the
# MIND_AWS_* scoped-credential family and MIND_API_TOKEN; every other key it
# loads is non-secret storage/config wiring. Same posture as fleet-config-parity,
# which compares env by key NAME only and emits no secret value.
def _is_secret_env_key(key: str) -> bool:
    return (key in ("MIND_API_TOKEN", "OWNCLOUD_OBJECT_CACHE_TOKEN")
            or key.startswith("MIND_AWS_"))


def _warn_if_inherited_overrides(key: str, file_val: str) -> None:
    """Say so, loudly, when an INHERITED env var silently beats .env.local.

    g-115-8604. `_load_env_local` uses ``setdefault`` ("explicit launch env
    wins"), so a var the daemon inherited from whoever spawned it BLOCKS the
    .env.local value -- silently, for the daemon's whole life. That is the
    mechanism of the 2026-09-02 incident: seven --restart recycles from inside
    pytest handed the shared daemon STORAGE_BACKEND=local on an own-cloud box,
    and every daemon-mediated world write from that box stayed on the local
    mirror from 00:34Z to 06:45Z. Nothing anywhere said a word.

    THIS IS THE ONLY PLACE BOTH VALUES ARE IN HAND. The launcher cannot make
    this comparison without re-deriving .env.local resolution -- a second
    implementation of this function (guard-2676) -- and /proc/<pid>/environ,
    which the fleet-config-parity checker reads, is frozen at exec time and so
    cannot see an in-process resolution at all (guard-1582).

    Fires ONLY for a key .env.local actually declares with a non-empty value
    whose inherited value DIFFERS. RUNTIME_DIR-style test isolation, and every
    var absent from .env.local, are silent by construction.

    WARN, NEVER REFUSE. Under the daemon-only architecture a false positive
    here fails every wrapper on the box. The same predicate family wired as a
    VERDICT rather than a REPORT produced 31h of false HIGH goals against a
    correctly-configured node (g-115-3157), so report is the sanctioned shape
    and the deliberate-operator override stays available by design.
    """
    prior = os.environ.get(key)
    if not file_val or prior is None or prior == file_val:
        return
    detail = ("(values withheld -- credential key)" if _is_secret_env_key(key)
              else f"inherited={prior!r} .env.local={file_val!r}")
    print(
        f"[runtime] WARNING: inherited env OVERRIDES .env.local for {key} "
        f"{detail} -- the INHERITED value is in force (g-115-8604)",
        file=sys.stderr,
    )


def _load_env_local(project_root: Path) -> None:
    """Populate ``os.environ`` from ``.env.local`` for the keys the daemon needs
    to select + configure the storage backend (the ``own-cloud`` cutover, s7).

    The daemon does NOT otherwise read ``.env.local`` (it inherits its env from
    the spawning shell — ``WORLD_PATH``/``META_PATH`` arrive that way via
    ``_paths.sh``). Without this, a ``STORAGE_BACKEND=own-cloud`` flip in
    ``.env.local`` would never reach ``get_backend()`` and the daemon would stay
    on the ``local`` default — a silent split-brain.

    Security (N3, 2026-06-05): loads ONLY the EXACT ``_N3_ALLOWED_EXACT`` storage
    config keys + the ``MIND_AWS_*`` scoped-credential family + ``AWS_DEFAULT_REGION``
    (a non-secret region string). It deliberately NEVER loads the root
    ``AWS_ACCESS_KEY_ID`` / ``AWS_SECRET_ACCESS_KEY`` (reserved on this deployment
    for unrelated lambda access, NOT the daemon — the ``OwnCloudBackend.from_env``
    fail-closed guard exists for exactly this): they are neither in the exact
    allowlist nor under the ``MIND_AWS_`` prefix, so they are excluded by
    construction. N3 collapsed the old broad ``MIND_`` prefix to EXCLUSIVELY the
    credential family. ``setdefault`` so an explicit launch-env value always wins;
    an already-set var is never clobbered.
    """
    env_local = project_root / ".env.local"
    try:
        text = env_local.read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        key, val = s.split("=", 1)
        key = key.strip()
        if not (key in _N3_ALLOWED_EXACT or key.startswith("MIND_AWS_")
                or key == "AWS_DEFAULT_REGION"):
            continue
        # First whitespace token is the value (drops a trailing inline comment).
        tok = val.strip().split()[0] if val.strip() else ""
        # A token that IS a comment means the line had a blank value followed by a
        # `# ...` note — e.g. `.env.example` copied to `.env.local` without editing
        # (`MACHINE_ID=  # UNIQUE per-machine id`). Treat as EMPTY so the
        # required-var / G5 fail-closed checks trip VISIBLY, rather than loading a
        # bogus value like "#" that silently passes them (communication-clarity
        # rule 5: fail visibly over a silent inconsistent value). No legitimate
        # config value begins with '#'.
        if tok.startswith("#"):
            tok = ""
        _warn_if_inherited_overrides(key, tok)
        os.environ.setdefault(key, tok)


# Registry key (in core/config/environments/<env-id>.yaml) -> daemon env var.
# The registry is the single source of truth for storage wiring; the operator
# sets ONE value (ENVIRONMENT_ID) and these are DERIVED from it ().
_REGISTRY_KEY_TO_ENV = {
    "backend": "STORAGE_BACKEND",
    "bucket": "STORAGE_S3_BUCKET",
    "sessions_table": "STORAGE_DDB_SESSIONS_TABLE",
    "lock_table": "STORAGE_DDB_LOCK_TABLE",
    "region": "AWS_DEFAULT_REGION",
}


def _environments_dir(project_root: Path) -> Path:
    """Directory holding the committed per-environment registry files."""
    return project_root / "core" / "config" / "environments"


def _valid_environment_ids(project_root: Path) -> "list[str]":
    """Sorted env-ids for which a registry file exists (the ``*.yaml`` stems)."""
    d = _environments_dir(project_root)
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.yaml"))


def _apply_environment_registry(project_root: Path) -> None:
    """Derive the storage-backend wiring from the local environment registry
    (``core/config/environments/<ENVIRONMENT_ID>.yaml``) so the operator sets ONE
    value -- ``ENVIRONMENT_ID`` -- instead of four independently-misconfigurable
    ``STORAGE_*`` / ``AWS_DEFAULT_REGION`` vars that can silently mix state across
    environments (g-328-11, BRD environment-id-as-key).

    Runs in ``main()`` AFTER ``_load_env_local`` (which loads ``ENVIRONMENT_ID``
    from ``.env.local``) and BEFORE ``_ensure_owncloud_roots`` / ``get_backend()``
    (which read the derived ``STORAGE_*``). Semantics:

    * ``ENVIRONMENT_ID`` unset -> NO-OP. Legacy N-var mode is fully preserved (the
      zeta pilot / any env that configures ``STORAGE_*`` directly). This is also
      why the hermetic test suite is unaffected: conftest pins
      ``STORAGE_BACKEND=local`` and sets no ``ENVIRONMENT_ID``.
    * ``ENVIRONMENT_ID`` set but NO registry file -> FAIL LOUD (raise) with the
      list of valid ids. A typo'd env-id must never silently fall back to whatever
      ``STORAGE_*`` happens to be set -- that is the exact state-mixing the
      registry prevents. The registry is committed to ``core/`` so it is always
      locally readable (no chicken-and-egg with the own-cloud store).
    * ``ENVIRONMENT_ID`` set WITH a registry file -> derive each ``STORAGE_*`` via
      ``setdefault`` (an explicit launch-env / ``.env.local`` value still WINS --
      the same "explicit wins" contract as ``_load_env_local``) and emit a single
      DEPRECATION warning naming any legacy storage var that co-exists with the
      registry, so the operator migrates to ENVIRONMENT_ID-only. ``setdefault``
      (not hard override) keeps promotion safe: a downstream env still running on
      legacy vars does not change behavior the moment the registry lands.

    An ``own-cloud`` registry entry MUST carry bucket + both DDB tables + region;
    a half-configured own-cloud entry raises rather than silently 500-ing every
    storage op later (same fail-loud rationale as ``_ensure_owncloud_roots``).
    """
    env_id = os.environ.get("ENVIRONMENT_ID", "").strip()
    if not env_id:
        return  # legacy N-var mode -- registry not in play
    reg_file = _environments_dir(project_root) / f"{env_id}.yaml"
    if not reg_file.is_file():
        # A hosted deployment that pins STORAGE_BACKEND=local EXPLICITLY (a
        # per-customer workspace whose ENVIRONMENT_ID is its own product id, so
        # it can never appear in the peer-deployment registry) has nothing for
        # the fail-loud rule to protect: local storage cannot mix state with any
        # other environment. Refusing here left such workspaces with NO daemon
        # at all -- every daemon-only wrapper (runner-claim, stores) then fails
        # and the agent can never reach RUNNING (measured 2026-09-09: 11/11
        # spawns died on one workspace). Warn and continue, the same fail-open
        # shape core/scripts/storage_backend.py already uses for the CLI lane.
        # Unset or own-cloud keeps the refusal: those are the cases where a
        # typo'd id could silently point at another environment's store.
        if os.environ.get("STORAGE_BACKEND", "").strip().lower() == "local":
            print(
                f"[environment-registry] WARNING: ENVIRONMENT_ID={env_id!r} has "
                f"no registry entry at {reg_file}; STORAGE_BACKEND=local is set "
                "explicitly, so the id is treated as a local-storage deployment "
                "(no cross-environment state to mix) and startup continues. Add "
                "a registry file for this id to silence this warning.",
                file=sys.stderr,
            )
            return
        valid = _valid_environment_ids(project_root)
        raise RuntimeError(
            f"_apply_environment_registry: ENVIRONMENT_ID={env_id!r} has no "
            f"registry entry at {reg_file}. Valid environment ids: "
            f"{valid or '(none -- core/config/environments/ is empty)'}. "
            "Fix: set ENVIRONMENT_ID to a valid id, or add the registry file. "
            "Refusing to start rather than silently mixing state across "
            "environments."
        )
    import yaml  # lazy -- mirrors _ensure_owncloud_roots' local import
    try:
        data = yaml.safe_load(reg_file.read_text(encoding="utf-8")) or {}
    except Exception as e:  # noqa: BLE001 -- a malformed registry must fail loud
        raise RuntimeError(
            f"_apply_environment_registry: could not parse {reg_file}: {e}"
        ) from e
    if not isinstance(data, dict):
        raise RuntimeError(
            f"_apply_environment_registry: {reg_file} must be a YAML mapping, "
            f"got {type(data).__name__}."
        )

    backend = str(data.get("backend", "")).strip().lower()
    # An own-cloud entry must be fully specified -- fail loud on a half config
    # rather than let get_backend() 500 every op later with a missing bucket/table.
    if backend == "own-cloud":
        missing = [k for k in ("bucket", "sessions_table", "lock_table", "region")
                   if not str(data.get(k, "")).strip()]
        if missing:
            raise RuntimeError(
                f"_apply_environment_registry: {reg_file} sets backend=own-cloud "
                f"but is missing required key(s): {missing}. An own-cloud "
                "environment must specify bucket, sessions_table, lock_table, and "
                "region."
            )

    coexisting = []
    for reg_key, env_key in _REGISTRY_KEY_TO_ENV.items():
        reg_val = data.get(reg_key)
        if reg_val is None or str(reg_val).strip() == "":
            continue  # registry omits this key (e.g. local backend has no bucket)
        reg_val = str(reg_val).strip()
        if os.environ.get(env_key) is not None:
            coexisting.append(env_key)  # legacy explicit value present -> it wins
        os.environ.setdefault(env_key, reg_val)

    if coexisting:
        print(
            f"[environment-registry] DEPRECATION: legacy storage env var(s) "
            f"{sorted(coexisting)} are set alongside ENVIRONMENT_ID={env_id!r}. "
            f"The registry (core/config/environments/{env_id}.yaml) is now the "
            "single source of truth for storage wiring; the explicit var(s) still "
            "take precedence for now, but remove them from .env.local and keep "
            "ONLY ENVIRONMENT_ID.",
            file=sys.stderr,
        )


def _ensure_owncloud_roots(project_root: Path) -> None:
    """When the own-cloud backend is selected, ensure the governed roots
    (``WORLD_PATH``/``META_PATH``) are present in ``os.environ`` so
    ``OwnCloudBackend.from_env`` — called lazily by the first storage request —
    can build its root map.

    The roots live in each agent's ``local-paths.conf`` (NOT ``.env.local``) and
    are normally exported by ``_paths.sh`` in the spawning shell. But the daemon
    is frequently (re)spawned by paths that do NOT export them — notably
    ``mind-api-start.sh --restart`` driven by the watchdog / orphan-sweep. On
    those paths the roots never reach the daemon's env and every storage op 500s
    with ``OwnCloudBackend.from_env: ... cannot map a governed path to a root``.
    Resolving the roots here makes the daemon spawn-path-agnostic — the same
    rationale as ``_load_env_local`` for the backend selector.

    Local mode is untouched (zero added I/O): this runs ONLY when
    ``STORAGE_BACKEND == own-cloud``. Uses ``setdefault`` so an explicit
    shell-exported root always wins, and reuses the daemon's own
    ``AgentPathResolver`` — but ITERATES conf-bearing agents (skipping
    ``_``-prefixed test/throwaway dirs) until one resolves, instead of trusting
    ``resolve(None)``'s single first-agent pick. Fail-LOUD: if own-cloud is
    selected and NO agent resolves the governed roots, raise rather than return.
    A daemon that comes up "healthy" but 500s every storage op (because the
    roots stayed unset) is far worse to diagnose than a startup refusal — the
    g-115-1449 incident, where a ``_``-prefixed test agent whose conf lacked
    ``WORLD_PATH`` sorted first, made ``resolve(None)`` raise, and the prior
    silent fail-open then served own-cloud with no roots (rb-1796).
    """
    if os.environ.get("STORAGE_BACKEND", "").strip().lower() != "own-cloud":
        return
    have_world = os.environ.get("MIND_WORLD") or os.environ.get("WORLD_PATH")
    have_meta = os.environ.get("MIND_META") or os.environ.get("META_PATH")
    if have_world and have_meta:
        return
    from .agent_paths import AgentPathResolver
    resolver = AgentPathResolver(project_root)
    # Iterate conf-bearing agents until one resolves valid WORLD+META, rather
    # than trusting resolve(None)'s single first-agent pick. A `_`-prefixed
    # test/throwaway agent dir (e.g. _gate_test_throwaway_agent_) sorts BEFORE
    # real agents; if its conf lacks WORLD_PATH, resolve(None) raises — and the
    # prior silent fail-open then served own-cloud with NO roots, 500ing every
    # governed-path op (). Skip `_`-prefixed dirs and try each real
    # agent; the first that resolves wins.
    candidates = [c.parent.name
                  for c in sorted(resolver._agents_root().glob("*/local-paths.conf"))
                  if not c.parent.name.startswith("_")]
    paths = None
    errors = []
    for _name in candidates:
        try:
            paths = resolver.resolve(_name)
            break
        except Exception as e:  # noqa: BLE001 — try the next conf-bearing agent
            errors.append(f"{_name}: {e}")
    if paths is None:
        # FAIL LOUD. own-cloud is selected but no agent resolves the governed
        # roots. A startup refusal is far easier to diagnose than a daemon that
        # comes up healthy and 500s every storage op with unset roots (rb-1796).
        raise RuntimeError(
            "_ensure_owncloud_roots: STORAGE_BACKEND=own-cloud but no "
            f"conf-bearing agent resolved WORLD/META roots (tried "
            f"{len(candidates)}: {errors or 'no agents/*/local-paths.conf found'}). "
            "Refusing to serve own-cloud with unset roots. Fix: ensure an "
            "agents/<name>/local-paths.conf carries WORLD_PATH+META_PATH, or "
            "export MIND_WORLD/MIND_META before launch."
        )
    os.environ.setdefault("WORLD_PATH", str(paths.world))
    os.environ.setdefault("META_PATH", str(paths.meta))
    os.environ.setdefault("AGENTS_ROOT", str(paths.agent.parent))


def _start_owncloud_sync_thread(project_root: Path, shutdown: "threading.Event"):
    """B15: under the own-cloud backend, run a periodic incremental mirror sweep
    so governed-dir files persisted by RAW write paths (and LLM Write/Edit-tool
    writes) that bypass the storage backend still reach S3 — i.e. actually sync
    across machines. Each machine's daemon mirrors ITS machine's writes; the
    daemon already has the scoped creds + governed roots in os.environ (see
    _load_env_local / _ensure_owncloud_roots), so get_backend() works here.

    No-op under the local backend (the local files ARE the store — nothing to
    mirror). Fully defensive: an import failure disables the sweep without
    touching the daemon; every tick is wrapped so a transient S3/credential error
    logs and retries next interval, never killing the thread or the process. The
    thread is daemon=True (dies with the process) and waits on 'shutdown' so a
    graceful stop ends it promptly. Tune cadence via OWNCLOUD_SYNC_INTERVAL (clamped to >=30s).

    TO PARK THE SWEEP (g-115-5968): set OWNCLOUD_SYNC_INTERVAL to a large value in
    .env.local and recycle -- `bash core/scripts/mind-api-start.sh --restart`. The
    interval is read ONCE here at thread start, so the restart is required and the
    daemon startup line reports the value in effect. This is the ONLY working pause
    recipe. Two others were documented and BOTH were dead: a `mind-api-stop` script
    (named here, with a .sh, until 2026-08-12) has never existed -- only
    mind-api-start.sh and mind-api-code-changed.sh do -- and OWNCLOUD_SYNC_DISABLE
    has zero production reads anywhere in core/ or mind_api/ AND is absent from
    _N3_ALLOWED_EXACT, so it never even reaches this process. That combination
    failed OPEN: an
    operator got no error and could run a destructive S3 delete believing the writer
    was parked. Before naming a control here, check it is both READ and loadable
    (in _N3_ALLOWED_EXACT, or a MIND_AWS_ key) -- test_owncloud_sync_controls.py
    pins exactly that and will fail if this docstring names something dead.

    CADENCE AND PARKING (g-353-13536). Every wait is the interval times a uniform draw
    in [0.8, 1.2], the first sweep waits a random extra offset (at most 300 s) and the
    pull counter starts at a random phase, so daemons restarted together do not sweep and
    pull in step. While no agent has a session dir on this box (agents/<name>/sessions/
    empty or absent for every agent, so nothing reads the mirror) the loop runs no sweep,
    pull or counter flush: it re-checks every 15 s, and the first cycle after a session
    appears also pulls. OWNCLOUD_PARK_WITHOUT_AGENT=off keeps the always-sweep behavior.

    Returns the started Thread, or None when the sweep is not applicable."""
    if os.environ.get("STORAGE_BACKEND", "local").strip().lower() != "own-cloud":
        return None
    try:
        interval = int(os.environ.get("OWNCLOUD_SYNC_INTERVAL",
                                      str(_OWNCLOUD_SYNC_DEFAULT_INTERVAL)))
    except ValueError:
        interval = _OWNCLOUD_SYNC_DEFAULT_INTERVAL
    interval = max(30, interval)
    try:
        pull_every = int(os.environ.get("OWNCLOUD_PULL_EVERY_N",
                                        str(_OWNCLOUD_PULL_DEFAULT_EVERY_N)))
    except ValueError:
        pull_every = _OWNCLOUD_PULL_DEFAULT_EVERY_N
    pull_every = max(0, pull_every)  # 0 disables the pull half
    try:
        exact_every = int(os.environ.get("OWNCLOUD_EXACT_EVERY_N", str(_OWNCLOUD_EXACT_EVERY_N)))
    except ValueError:
        exact_every = _OWNCLOUD_EXACT_EVERY_N
    exact_every = max(1, exact_every)  # 1 or less: every pass asks every file
    # : one sweeper per governed root per box. OWNCLOUD_SWEEP_OWNER=off restores
    # the pre-gate behavior (this daemon sweeps every root); read once here, like the interval.
    sweep_owner_flag = os.environ.get("OWNCLOUD_SWEEP_OWNER", "")
    # : OWNCLOUD_PARK_WITHOUT_AGENT=off keeps this daemon sweeping on a box with no
    # agent session; read once here, like the interval. The rng is this daemon's own, so its
    # jitter and start offset differ from every other daemon's.
    park_without_agent = (os.environ.get("OWNCLOUD_PARK_WITHOUT_AGENT", "").strip().lower()
                          not in ("off", "0", "false", "no"))
    rng = random.Random()

    scripts_dir = str(project_root / "core" / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)

    _gates: list = []  # the sweep-owner gates _loop built, for _run to release ()

    def _loop():
        try:
            import owncloud_sync
            import _deletion_record
            from storage_backend import get_backend
        except Exception as e:  # noqa: BLE001 — import broke: disable, don't churn
            print(f"[owncloud-sync] import failed; mirror sweep disabled: {e}",
                  file=sys.stderr)
            return
        # Firmware materialization (): pull of the governed non-agent
        # firmware (world/scripts) from S3 so bare-bash world/scripts/*.sh
        # (email-send.sh, output-style-mode-guard.sh) work on day 1 of a fresh
        # own-cloud clone. Runs BEFORE the settle delay so a fresh box
        # materializes ASAP, but AFTER the daemon is already serving (this thread
        # starts post-publish), so it is off the spawn critical path — a slow
        # first pull can never delay daemon publish / trigger a spawn-timeout
        # daemon storm. Marker-THROTTLED (not one-time: the marker ages out after
        # _FIRMWARE_RECHECK_SECONDS, so a box returning from a wedge/outage/
        # restore refetches instead of running stale scripts forever —
        # ) + fully fail-open, so warm boots inside the window still
        # skip at ~1 stat and a bad pull never kills the sweep thread.
        try:
            mstats = owncloud_sync.materialize_firmware(get_backend(), project_root)
            if mstats.get("pulled") or mstats.get("errors"):
                # Name BOTH sides (guard-4421/guard-5615): on a recheck the store
                # is the leading side and `pulled` counts the files this box was
                # executing stale, so the line has to say it was a REFRESH rather
                # than reading like a first-boot materialization.
                kind = ("refresh after {}s stale-window".format(mstats.get("marker_age_seconds"))
                        if mstats.get("recheck") else "first materialization")
                print(f"[owncloud-materialize] {kind}: store led, "
                      f"roots={mstats.get('materialized_roots')} "
                      f"pulled={mstats.get('pulled', 0)} in_sync={mstats.get('in_sync', 0)} "
                      f"errors={mstats.get('errors', 0)}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 — materialization must never kill the sweep
            print(f"[owncloud-materialize] error (non-fatal): {e}", file=sys.stderr)
        # Settle delay: don't fire the periodic PUSH sweep during startup churn. The random
        # extra offset keeps daemons restarted together from sweeping in step ().
        if shutdown.wait(timeout=min(interval, 30)
                         + rng.uniform(0.0, min(float(interval), _OWNCLOUD_START_OFFSET_MAX_S))):
            return
        # : claim the roots this daemon sweeps. Two daemons on one box share one
        # local mirror, so a second pusher only doubles the store traffic (677 versions of
        # one key in 12.3 h, ). Fail-OPEN: a gate that cannot be built means this
        # daemon sweeps every root, which is what it did before the gate existed.
        gate = None
        try:
            import owncloud_sweep_owner
            if owncloud_sweep_owner.enabled(sweep_owner_flag):
                _be = get_backend()
                gate = owncloud_sweep_owner.SweepOwnerGate(
                    store=owncloud_sweep_owner.store_id(_be), interval_s=interval,
                    clone=project_root.name,
                    machine=str(getattr(_be, "machine_id", "") or ""),
                    pid_alive=lifecycle.is_pid_alive,
                    port=lambda: lifecycle.read_port(project_root))
                _gates.append(gate)
            else:
                print("[owncloud-sweep-owner] disabled (OWNCLOUD_SWEEP_OWNER=off): "
                      "this daemon sweeps every root", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 — the gate must never stop the sweep
            gate = None
            print(f"[owncloud-sweep-owner] gate unavailable, sweeping every root: {e}",
                  file=sys.stderr)
        # A random phase for the pull counter: the first pull falls on cycle 1..pull_every,
        # so daemons restarted together do not all scan the store on the same cycle.
        cycle = rng.randrange(pull_every) if pull_every else 0
        delivery_next = 0  # the agent the next delivery pass starts at ()
        swept = 0  # passes done; the first and every exact_every-th after it ask every file
        parked = False
        while not shutdown.is_set():
            # : no agent session on this box, so nothing reads its mirror: run no
            # sweep, pull or counter flush, and look again soon.
            if park_without_agent and not _agent_session_bound(project_root):
                if not parked:
                    parked = True
                    print("[owncloud-sync] parked: no agent session dir under agents/*/sessions/ "
                          "on this box, so no sweep or pull runs until one appears "
                          "(OWNCLOUD_PARK_WITHOUT_AGENT=off keeps sweeping)", file=sys.stderr)
                if shutdown.wait(timeout=_OWNCLOUD_PARK_POLL_S):
                    break
                continue
            if parked:
                parked = False
                cycle = pull_every - 1 if pull_every else 0  # pull first: the mirror is as old as the park
                swept = 0
                print("[owncloud-sync] resumed: an agent session dir appeared", file=sys.stderr)
            t0 = time.monotonic()
            try:
                stats = owncloud_sync.sweep(
                    get_backend(), only_root=None, dry_run=False,
                    use_manifest=True, full=False,
                    root_gate=gate.allows if gate is not None else None,
                    listing=swept % exact_every != 0)
                swept += 1
                # Surface diverged_skipped as "conflict-skip" — the persistent
                # split-brain signal (local AND S3 both changed since baseline, so
                # the sweep skips forever and the file never reconverges). It is
                # counted in _sync_one (owncloud_sync.py) but was OMITTED from
                # this daemon summary, so the periodic line read "conflicts 0" while
                # thousands of CONFLICT skips printed above it — false-clean telemetry
                # (guard-465 class) that let a fleet-wide split-brain run undetected.
                # The near-zero `conflicts` counter only tracks the RARE mid-push
                # ConflictError (owncloud_sync.py), NOT divergence. Mirrors the
                # already-honest CLI summary in owncloud_sync.py. Gate on
                # diverged_skipped too, so a tick with only divergence-skips (no push)
                # still reports instead of staying silent. ()
                # stale-pull ( Gap B) added: own-cloud heals
                # local==baseline+S3-moved caches instead of skipping them.
                # version-adopt (): a both-diverged mirror holding a
                # retained store version, adopted from the store; -unfinished is
                # a repair a mid-repair edit or a failed pull left to next tick.
                # manifest-saves-lost (): baseline stamps this process
                # lost to a lock timeout or an unreadable manifest since the last
                # tick; a lost stamp is how a file wedges (guard-7421).
                if (stats.get("pushed") or stats.get("errors")
                        or stats.get("conflicts") or stats.get("diverged_skipped")
                        or stats.get("stale_pulled") or stats.get("version_adopted")
                        or stats.get("version_adopt_incomplete")
                        or stats.get("manifest_saves_lost")):
                    print(f"[owncloud-sync] pushed {stats.get('pushed', 0)}, "
                          f"conflict-skip {stats.get('diverged_skipped', 0)}, "
                          f"conflict-persistent {len(stats.get('conflict_persistent') or [])}, "
                          f"stale-pull {stats.get('stale_pulled', 0)}, "
                          f"stale-skip {stats.get('stale_skipped', 0)}, "
                          f"version-adopt {stats.get('version_adopted', 0)}, "
                          f"version-adopt-unfinished {stats.get('version_adopt_incomplete', 0)}, "
                          f"nobaseline-reconcile {stats.get('nobaseline_reconciled', 0)}, "
                          f"manifest-saves-lost {stats.get('manifest_saves_lost', 0)}, "
                          f"conflicts {stats.get('conflicts', 0)}, "
                          f"errors {stats.get('errors', 0)} "
                          f"(scanned {stats.get('scanned', 0)})", file=sys.stderr)
                # Deletion record (tree-conservation Phase 3 item 3): pushes
                # withheld for files deleted on purpose, new content at such a path.
                _dl = _deletion_record.summary(stats)
                if _dl:
                    print(f"[owncloud-sync] deletion record: {_dl}", file=sys.stderr)
            except Exception as e:  # noqa: BLE001 — a bad tick never kills the thread
                print(f"[owncloud-sync] sweep error (retry next tick): {e}",
                      file=sys.stderr)
            # : drain the utilization-counter spools into the shared
            # sidecars. The flusher is fully self-gating (absent/empty spool =
            # ~2-stat no-op; 300s min-interval stamp; 500-line burst override;
            # flush lock; fail-open with spool retained), so a per-cycle call is
            # cheap and safe on flipped AND un-flipped boxes alike. This call is
            # the flusher's ONLY caller: it shipped 2026-08-18 with no invocation
            # anywhere (found 2026-08-19 when the flip-adoption measurement showed
            # increments spooling locally and never reaching the sidecar — the
            # write half of the rb-8458 adoption gap). Subprocess rather than
            # import: the script filename is not import-safe and its own _paths
            # resolution is the designed entry.
            try:
                import subprocess
                fr = subprocess.run(
                    [sys.executable,
                     str(project_root / "core" / "scripts" / "utilization-flush.py")],
                    capture_output=True, text=True, timeout=60)
                fout = ((fr.stdout or "") + (fr.stderr or "")).strip()
                if fout:
                    print(fout, file=sys.stderr)
            except Exception as e:  # noqa: BLE001 — drain must never kill the thread
                print(f"[utilization-flush] error (retry next cycle): {e}",
                      file=sys.stderr)
            #  Gap A: every Nth cycle, run the PULL half so peer S3
            # advances reach this box's mirror for raw-read consumers. Cheap on
            # a quiescent fleet (flat LIST per root + local ETag pre-filter);
            # fail-open — a bad pull tick never kills the thread.
            cycle += 1
            if pull_every and cycle % pull_every == 0:
                try:
                    pstats = owncloud_sync.pull_sweep(get_backend(),
                                                      budget_s=_OWNCLOUD_PULL_BUDGET_S)
                    if pstats.get("stopped_early"):
                        cycle = pull_every - 1  # the rest follows on the next cycle
                    if pstats.get("pulled") or pstats.get("errors"):
                        print(f"[owncloud-pull] pulled {pstats.get('pulled', 0)}, "
                              f"in-sync {pstats.get('in_sync', 0)}, "
                              f"local-ahead-skip {pstats.get('local_ahead_skipped', 0)}, "
                              f"multipart-defer {pstats.get('multipart_deferred', 0)}, "
                              f"errors {pstats.get('errors', 0)} "
                              f"(scanned {pstats.get('scanned', 0)})",
                              file=sys.stderr)
                    # Deletion record: copies of files deleted on purpose that
                    # this box dropped (or, while gated off, would drop).
                    _dl = _deletion_record.summary(pstats)
                    if _dl:
                        print(f"[owncloud-pull] deletion record: {_dl}", file=sys.stderr)
                except Exception as e:  # noqa: BLE001 — pull must never kill the thread
                    print(f"[owncloud-pull] pull-sweep error (retry next cycle): {e}",
                          file=sys.stderr)
                # : agent files travel through the store, not git. Pull one
                # agent this box does not hold per pull cycle (a whole agent takes
                # about a minute), then fold the skill-ledger shards into the
                # ledgers of the agents it does hold.
                try:
                    dstats = owncloud_sync.pull_agents_not_held(
                        get_backend(), budget_s=0, start=delivery_next)
                    delivery_next = dstats.get("next", delivery_next)
                    if dstats.get("pulled") or dstats.get("errors") or dstats.get("agent_errors"):
                        print(f"[owncloud-delivery] {','.join(dstats.get('agents') or [])}: "
                              f"pulled {dstats.get('pulled', 0)}, "
                              f"git-replaced {dstats.get('git_replaced', 0)}, "
                              f"local-change-skip {dstats.get('local_change_skipped', 0)}, "
                              f"errors {dstats.get('errors', 0)}"
                              + (f", failed {dstats['agent_errors']}" if dstats.get("agent_errors") else ""),
                              file=sys.stderr)
                except Exception as e:  # noqa: BLE001 — delivery must never kill the thread
                    print(f"[owncloud-delivery] error (retry next cycle): {e}", file=sys.stderr)
                try:
                    fstats = owncloud_sync.fold_skill_ledgers_held(get_backend())
                    if fstats.get("added"):
                        print(f"[skill-ledger-fold] added {fstats['added']} row(s)", file=sys.stderr)
                except Exception as e:  # noqa: BLE001 — collection must never kill the thread
                    print(f"[skill-ledger-fold] error (retry next cycle): {e}", file=sys.stderr)
                try:
                    xstats = owncloud_sync.intake_experience_relay_held(get_backend())
                    if xstats.get("added") or xstats.get("errors"):
                        print(f"[experience-relay] registered {len(xstats['added'])}"
                              + (f" ({', '.join(xstats['added'][:5])})" if xstats["added"] else "")
                              + (f", failed {xstats['errors'][:3]}" if xstats["errors"] else ""),
                              file=sys.stderr)
                except Exception as e:  # noqa: BLE001 — collection must never kill the thread
                    print(f"[experience-relay] error (retry next cycle): {e}", file=sys.stderr)
            elapsed = time.monotonic() - t0
            if shutdown.wait(timeout=_jittered_wait(interval, elapsed, rng)):
                break

    def _run():
        try:
            _loop()
        finally:
            for g in _gates:  # a graceful stop hands its roots back at once ()
                g.release()

    t = threading.Thread(target=_run, name="owncloud-sync", daemon=True)
    t.start()
    print(f"[runtime] own-cloud mirror sweep thread started (interval {interval}s)",
          file=sys.stderr)
    return t


def _live_sweep_owner_refusal(project_root: Path):
    """The live sweep-owner lock that should stop this daemon, or None ().

    Asked at start, and every _YIELD_CHECK_SECONDS while serving. Under own-cloud only a
    lock of this daemon's store counts. Any other backend syncs no store but still writes
    the shared mirror, so a live owner of ANY store refuses it (guard-7940; the 2026-12-02
    worktree daemon, rb-102369). The roots are the ones the spawning shell exported AND the
    ones this daemon's resolver serves, so a shell that exported none cannot blind the
    check (rb-12123). OWNCLOUD_SWEEP_OWNER=off turns it off. Any failure to decide returns
    None: a refusal is fail-closed, so a bug here must never leave a box without a daemon."""
    own_cloud = os.environ.get("STORAGE_BACKEND", "local").strip().lower() == "own-cloud"
    try:
        scripts_dir = str(project_root / "core" / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import owncloud_sweep_owner
        if not owncloud_sweep_owner.enabled(os.environ.get("OWNCLOUD_SWEEP_OWNER", "")):
            return None
        store = None
        if own_cloud:
            from storage_backend import get_backend
            store = owncloud_sweep_owner.store_id(get_backend())
        roots = [os.environ.get("MIND_WORLD") or os.environ.get("WORLD_PATH"),
                 os.environ.get("MIND_META") or os.environ.get("META_PATH")]
        with contextlib.suppress(Exception):  # no resolvable agent: the env roots stand alone
            from .agent_paths import AgentPathResolver
            served = AgentPathResolver(project_root).resolve(None)
            roots += [str(served.world), str(served.meta)]
        return owncloud_sweep_owner.start_refusal(
            roots, store, pid_alive=lifecycle.is_pid_alive)
    except Exception as e:  # noqa: BLE001
        print(f"[owncloud-sweep-owner] check unavailable, serving on: {e}", file=sys.stderr)
        return None


def _own_cloud_backend_refusal(project_root: Path):
    """Why this start must stop, or None: this python cannot load the own-cloud backend.

    Unlike the sweep-owner check above, this is not a check that might be wrong, so it
    refuses. A process that cannot import owncloud_backend cannot reach the store, and
    storage_backend's refresh swallows that and reads the local mirror as the store.
    Measured 2026-11-29 on a Windows box: a bare `bash` from a Python helper ran
    mind-api-start.sh under WSL (the g-115-11578 class), that python lacked the store
    client, the sweep-owner check failed open on the ImportError ("start check
    unavailable, starting") and the daemon started. Off own-cloud this is a no-op, and
    only an ImportError refuses."""
    if os.environ.get("STORAGE_BACKEND", "local").strip().lower() != "own-cloud":
        return None
    scripts_dir = str(project_root / "core" / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    try:
        import owncloud_backend  # noqa: F401,PLC0415  (the import is the probe)
    except ImportError as e:
        return str(e)
    return None


def superseded_by_live_pid(project_root: Path) -> Optional[int]:
    """The pid that supersedes THIS daemon, or None.

    g-374-1152 (Hole B): the pid file names a DIFFERENT, locally-alive process —
    a newer daemon that wrote its pid over ours. But the pid may name a peer's pid
    space, not ours: while daemon.host names another host whose heartbeat is fresh,
    that pid belongs to the peer, and a local process wearing the same number is a
    collision, not a successor. A foreign holder's pid never supersedes; this
    daemon keeps serving. Same invariant as the publish guard in
    lifecycle.write_pid_and_port_atomic and the exit guard in clear_runtime_files.

    A successor in another PID namespace of this host is known by its port, not by its pid
    (lifecycle.published_pid_lives): without that, this daemon stayed beside it for good.
    """
    owner = lifecycle.read_pid(project_root)
    if owner is None or owner == os.getpid():
        return None
    if lifecycle.foreign_host_hold(project_root) is not None:
        return None
    if not lifecycle.published_pid_lives(project_root, owner):
        return None
    return owner


@contextlib.contextmanager
def _spawn_lock(project_root: Path):
    """Serialize the is_daemon_alive() → write_pid_and_port_atomic() window.

    Closes the TOCTOU race observed in mind_api/state/daemon.log: 14 events
    between 2026-05-12 and 2026-05-14 where two daemons started within 30s
    of each other (closest 2s apart). Two concurrent rt_spawn calls both
    passed is_daemon_alive() before either had written the new PID/port,
    producing orphan daemons.

    Implementation: O_CREAT|O_EXCL on a lock file. If acquisition fails AND
    the existing lock file is older than _SPAWN_LOCK_STALE_SECONDS, the
    previous spawn is presumed dead and we steal the lock by unlinking and
    retrying. Cross-platform — no fcntl, no msvcrt, no third-party.
    """
    lock_path = lifecycle.runtime_dir(project_root) / "daemon.spawn.lock"
    acquired = False
    fd = None
    for attempt in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            acquired = True
            break
        except FileExistsError:
            try:
                age = time.time() - lock_path.stat().st_mtime
            except OSError:
                age = 0
            if age > _SPAWN_LOCK_STALE_SECONDS:
                with contextlib.suppress(FileNotFoundError):
                    lock_path.unlink()
                continue  # retry the O_EXCL create
            raise RuntimeError(
                f"another daemon spawn is in progress (lock {lock_path.name} "
                f"age {age:.1f}s); refusing to race"
            )
    if not acquired:
        raise RuntimeError(f"could not acquire {lock_path.name}")
    try:
        os.write(fd, f"{os.getpid()}\n".encode("utf-8"))
        os.close(fd)
        fd = None
        yield
    finally:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(FileNotFoundError):
            lock_path.unlink()


def _resolve_bind_port(cli_port, environ) -> int:
    """Resolve the daemon's listen port. .

    An OS-assigned port turns over on every daemon recycle (measured on one box:
    41247 -> 42055 -> 42387 inside ~25 min, the third from a SHA-move auto
    restart), and a client pinned to the old one fails OPEN — no error, no hit,
    indistinguishable from "the feature does not help". ``MIND_API_PORT`` pins it.

    Precedence: an explicit ``--port`` wins; then ``$MIND_API_PORT``; then 0,
    which IS the pre-existing OS-assigned behaviour, so an UNSET key leaves this
    daemon byte-identical to before the key existed.

    A non-empty UNPARSEABLE or out-of-range value raises rather than falling back
    to 0. That direction is the whole point: a fall back would silently restore
    the exact wrong-port failure the key exists to remove, and the operator who
    typo'd it would get the fail-open behaviour they were trying to leave
    (communication-clarity rule 5 — fail visibly over a silent inconsistent
    source). An EMPTY value is treated as unset, matching how ``_load_env_local``
    already treats a blank `.env.example`-style line.

    CHOOSING THE VALUE: pin BELOW the OS ephemeral range, never inside it.
    ``/proc/sys/net/ipv4/ip_local_port_range`` (Linux default 32768-60999) is the
    band the kernel hands to OUTBOUND connections, so a port pinned inside it can
    be transiently held by an unrelated socket at the moment this daemon
    restarts -- and because the value is now PINNED rather than OS-assigned, the
    bind FAILS instead of quietly landing elsewhere. That trades the fail-open
    miss this key removes for a fail-to-start, which is worse. The trap is that
    the natural value to reach for is the port the daemon already has: measured
    2026-09-06 across a 10-box fleet, every OS-assigned daemon port observed
    (34361, 34401, 34845, 36169, 37527, 38289, 38539, 38827, 43027, 43217) fell
    inside that range, so "whatever it is listening on today" is never a safe
    thing to pin. Derive one port per box from that box's own identity and keep
    the whole block below the floor. Read the floor rather than assuming the
    Linux default -- it is a tunable. The per-box assignment table is deployment
    state, not framework state, and belongs in the deployment's own conventions.

    Pure (environ is passed in, never read from the module) so the precedence
    rules are pinnable without starting a daemon.
    """
    if cli_port is not None:
        return cli_port
    raw = (environ.get("MIND_API_PORT") or "").strip()
    if not raw:
        return 0
    try:
        port = int(raw)
    except ValueError:
        port = -1
    if not 0 <= port <= 65535:
        raise ValueError(f"MIND_API_PORT={raw!r} is not a port in 0-65535")
    return port


def _unreferenced_outcome(project_root: Path):
    """None when no unreferenced same-root daemon is alive; else 0 after ADOPTING the
    orphan (its pid and port republished), or 2 after refusing to start beside it.
    Called under the spawn lock; main()'s g-115-10336 comment says why this start must
    never clear the runtime files over a live daemon."""
    unreferenced = lifecycle.find_unreferenced_daemon_pids(project_root)
    if not unreferenced:
        return None
    adopt, why = lifecycle.adoptable_orphan(unreferenced)
    if adopt:
        pid, port = adopt
        lifecycle.write_pid_and_port_atomic(project_root, pid, port)
        lifecycle.log_event(project_root, "orphan-adopted", __version__, pid=pid, port=port)
        print(f"[runtime] adopted orphan daemon pid {pid} on port {port}: it serves this "
              "root but no daemon.pid named it, so its files were republished instead of "
              "refusing to start", file=sys.stderr)
        return 0
    lifecycle.log_event(
        project_root, "start-refused", __version__,
        reason="unreferenced-daemon-alive", pids=unreferenced, adopt_skip=why,
        recovery="core/scripts/daemon-orphan-sweep.sh --clean",
    )
    print(
        "[runtime] refusing to start: "
        f"{len(unreferenced)} live mind_api.src process(es) {unreferenced} "
        "are not named by daemon.pid/daemon.parent.pid. Starting now would "
        "clear the runtime files and orphan them. Recover with "
        "`bash core/scripts/daemon-orphan-sweep.sh` (report) then `--clean`. "
        f"Not adopted: {why}.",
        file=sys.stderr,
    )
    return 2


def _held_by_another_machine(project_root: Path):
    """The machine whose daemon still holds this home after the wait for it, else None. A signal may end the wait by its
    default action: this start has written nothing in the home yet."""
    holder = lifecycle.foreign_host_hold(project_root)
    if holder is not None:
        print(f"[runtime] the daemon of another machine ({holder}) holds this home; waiting until "
              f"{lifecycle.HOST_HOLD_SECONDS} s after its last sign of life", file=sys.stderr, flush=True)
    deadline = time.monotonic() + _HOLD_WAIT_SECONDS
    while holder is not None and time.monotonic() < deadline:
        time.sleep(0.5)
        holder = lifecycle.foreign_host_hold(project_root)
    return holder


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m mind_api.src",
        description="Framework runtime daemon (long-running localhost HTTP).",
    )
    # default=None (not 0) so "--port not passed" is distinguishable from
    # "--port 0 passed explicitly"; both used to collapse to 0. .
    parser.add_argument("--port", type=int, default=None,
                        help="Bind port (default: $MIND_API_PORT, else 0 = OS-assigned)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    project_root = _project_root()

    # Load .env.local config — the N3 exact-allowlist storage keys + scoped own-cloud
    # creds — into os.environ before any endpoint calls get_backend(). The daemon
    # does not otherwise read .env.local; without this a STORAGE_BACKEND
    # cutover would never take effect in the daemon. See _load_env_local.
    _load_env_local(project_root)

    # : resolve the LISTEN port now that .env.local has reached
    # os.environ. Refusing here is deliberate — see _resolve_bind_port.
    try:
        bind_port = _resolve_bind_port(args.port, os.environ)
    except ValueError as exc:
        print(
            f"[runtime] FATAL: {exc}. Refusing to start on an OS-assigned port, "
            "which would silently defeat the pin (g-358-62).",
            file=sys.stderr,
        )
        return 2

    # Derive storage wiring (STORAGE_BACKEND / STORAGE_S3_BUCKET / STORAGE_DDB_* /
    # AWS_DEFAULT_REGION) from the local environment registry keyed on
    # ENVIRONMENT_ID, so the operator sets ONE value instead of four
    # independently-misconfigurable vars (). Runs AFTER _load_env_local
    # (loads ENVIRONMENT_ID) and BEFORE _ensure_owncloud_roots / get_backend()
    # (read the derived STORAGE_*). No-op when ENVIRONMENT_ID is unset; fails loud
    # on an unknown ENVIRONMENT_ID (no silent state-mixing). See
    # _apply_environment_registry.
    _apply_environment_registry(project_root)

    # When own-cloud is selected, ensure the governed roots (WORLD_PATH/META_PATH)
    # are in os.environ so OwnCloudBackend.from_env can build its root map. They
    # live in local-paths.conf (not .env.local) and do NOT reliably reach the
    # daemon via the spawning shell on every spawn path (notably the watchdog's
    # mind-api-start.sh --restart). Gated on own-cloud, so local mode is
    # untouched. See _ensure_owncloud_roots.
    _ensure_owncloud_roots(project_root)

    # : state the RESOLVED backend outright, every start. Until now the
    # only way to tell from spawn.log which backend a daemon came up on was the
    # SIDE EFFECT of the "own-cloud mirror sweep thread started" line, which
    # prints ONLY on the own-cloud path — so a local-only start looked identical
    # to an own-cloud start whose log had not yet reached that point. That proxy
    # is why the 2026-07-26 flip (28 of 49 starts local-only, ~8 encodings
    # stranded) could only be reconstructed by mining a discriminator after the
    # fact. Printed AFTER _apply_environment_registry + _ensure_owncloud_roots so
    # it reports the value actually in force. Reads env rather than calling
    # get_backend() on purpose: constructing the backend here would move that
    # side effect earlier in startup.
    # MACHINE_ID is emitted here for the SAME reason as the other two, and it was
    # missing until : `_load_env_local` sets it in-process (it is the
    # first key of `_N3_ALLOWED_EXACT`), so it is present in this process's
    # os.environ and ABSENT from /proc/<pid>/environ for the daemon's whole life.
    # fleet-config-parity's `_daemon_val` already prefers `logline_MACHINE_ID`,
    # but nothing emitted it, so the MACHINE_ID verdict fell through to the
    # exec-time environ read — the exact false positive the STORAGE_BACKEND /
    # ENVIRONMENT_ID pair was fixed for in , left live on the third key.
    # Appended LAST so the existing `.*ENVIRONMENT_ID=\([^ ]*\)` collector sed,
    # which stops at the following space, is unaffected. A daemon genuinely
    # missing the value still prints `<unset>`, which `_daemon_val` normalises to
    # "unset" and still flags as drift — the real-failure path is preserved.
    print(
        "[runtime] resolved STORAGE_BACKEND="
        f"{os.environ.get('STORAGE_BACKEND') or '<unset->local>'}"
        f" ENVIRONMENT_ID={os.environ.get('ENVIRONMENT_ID') or '<unset>'}"
        f" MACHINE_ID={os.environ.get('MACHINE_ID') or '<unset>'}",
        file=sys.stderr,
    )
    holder = _held_by_another_machine(project_root)
    if holder is not None:
        lifecycle.log_event(project_root, "start-refused", __version__, reason="foreign-host-hold", host=holder)
        print(f"[runtime] the daemon of another machine ({holder}) is alive and holds this home; refusing to serve "
              "beside it", file=sys.stderr)
        return 2

    # : persist the same three values OUTSIDE spawn.log, so the log
    # cap (cap_log_file: 10 MiB / last 2000 lines) cannot drop the declaration
    # fleet-config-parity's collector reads. The print above stays — spawn.log is
    # still the human-readable transcript — but the checker now reads this file
    # first and falls back to the log tail only when it is absent (pre-fix daemons).
    # write_declaration never raises; a failed persistence costs nothing here.
    lifecycle.write_declaration(
        project_root,
        STORAGE_BACKEND=os.environ.get("STORAGE_BACKEND") or "<unset->local>",
        ENVIRONMENT_ID=os.environ.get("ENVIRONMENT_ID") or "<unset>",
        MACHINE_ID=os.environ.get("MACHINE_ID") or "<unset>",
    )

    # Acquire spawn lock BEFORE the alive-check so concurrent rt_spawn calls
    # serialize. The second caller sees the live daemon written by the first
    # and exits via the "already running" branch below.
    try:
        with _spawn_lock(project_root):
            # : a pair left by a daemon that never stopped names a pid that
            # merely EXISTS here (under the PID-namespace seal, this very start), and
            # refusing on it refused every boot of that vessel. Start over the pair only
            # when stale_pair_reason proves it names no live daemon.
            alive = lifecycle.is_daemon_alive(project_root)
            stale = lifecycle.stale_pair_reason(project_root) if alive else None
            if stale:
                lifecycle.log_event(
                    project_root, "stale-pair-ignored", __version__, reason=stale,
                    port=lifecycle.read_port(project_root),
                    pid=lifecycle.read_pid(project_root),
                    host=lifecycle.read_host(project_root),
                )
                print(f"[runtime] the published daemon pair is stale ({stale}); "
                      "starting over it", file=sys.stderr)
            elif alive:
                port = lifecycle.read_port(project_root)
                # : record the refusal in daemon.log, not only stderr.
                # stderr goes to the SPAWN log; an auditor reading daemon.log saw
                # `started` events with unexplained gaps between them because every
                # decision NOT to start was invisible in this file.
                lifecycle.log_event(
                    project_root, "start-refused", __version__,
                    reason="already-running", port=port,
                    pid=lifecycle.read_pid(project_root),
                )
                print(f"[runtime] daemon already running on port {port}; refusing to start",
                      file=sys.stderr)
                return 2

            # : `is_daemon_alive` above is PIDFILE-scoped -- it reads
            # daemon.pid. When that file is missing, stale or unparsable BESIDE a
            # genuinely live daemon it returns False and we fall through here, where
            # `clear_runtime_files()` is itself the orphaning act: it erases the only
            # pointer to a process that keeps listening and keeps burning CPU.
            # Measured signatures: a 17.8h orphan at 24% CPU (4h17m46s CPU time); a
            # 3.7 GB-RSS orphan that drove the box into memory pressure and got a
            # close OOM-killed MID-VERIFY, which then re-ran and inflated
            # loop_state.goals_completed 65 -> 67 for ONE real completion; and
            # guard-6980's ten orphans over 18h holding ~4.25 GB.
            #
            # REFUSE, DO NOT REAP. outcome 2 of  allows either, and
            # refusing is the branch the guardrails require: guard-7162 (killing a
            # live process is destructive, unrevertable, and destroys the evidence
            # that would have settled whether it needed killing) and guard-1144
            # (never kill the live daemon while a suite is running on the box). The
            # deliberate reap already exists and is the documented recovery in both
            # guard-6154 and guard-6980: `daemon-orphan-sweep.sh` (report) then
            # `--clean`. It builds its keep-set from every sibling deployment's
            # published pair, so it will not kill a sibling world's live daemon --
            # which is exactly the judgement a blind in-process kill here could not
            # make. This branch's job is to stop MAKING orphans and to say so on the
            # record; reaping stays a deliberate, consulted act.
            # NO ENV OVERRIDE HERE, DELIBERATELY. An escape valve was written and
            # REMOVED: `test_every_owncloud_env_key_the_daemon_reads_is_loadable`
            # refused it -- "a read-but-unsettable knob is a control that fails
            # silently open" -- and the honest fixes were to either make an
            # always-orphan flag permanently settable in .env.local (a worse hazard
            # than the leak it guards) or to drop it. The valve was speculative:
            # rt_daemon_kill waits for actual exit (bounded ~2s) then force-kills,
            # so a healthy recycle finds no live predecessor here, and the recovery
            # for a genuinely unreapable process already exists and is documented in
            # guard-6154 / guard-6980 -- `daemon-orphan-sweep.sh` then `--clean`.
            # ADOPT WHEN UNAMBIGUOUS (): the refusal alone repaired nothing, so
            # one orphan wedged every later start until someone ran the sweep by hand. The
            # single case lifecycle.adoptable_orphan admits gets its files republished
            # instead; nothing is killed, and every other case still refuses as above.
            outcome = _unreferenced_outcome(project_root)
            if outcome is not None:
                return outcome

            # 2026-11-29: refuse before any runtime file is touched when this python cannot
            # load the own-cloud backend. Runs ahead of the sweep-owner check below, which
            # fails open on the same ImportError and would let this start go on.
            backend_refusal = _own_cloud_backend_refusal(project_root)
            if backend_refusal:
                lifecycle.log_event(
                    project_root, "start-refused", __version__,
                    reason="own-cloud-backend-unloadable", python=sys.executable,
                    error=backend_refusal,
                    recovery="install the own-cloud requirements for this python "
                             "(check-prerequisites.sh names them), or start the daemon from "
                             "the box's own shell (Git Bash on Windows, not WSL)",
                )
                print(
                    f"[runtime] refusing to start: STORAGE_BACKEND=own-cloud but {sys.executable} "
                    f"cannot load the own-cloud backend ({backend_refusal}). A daemon without it "
                    "would read the local mirror as the store.", file=sys.stderr)
                return 2

            #  (owner ruling 2026-11-18): one daemon per mirror, in code (any backend
            # since 2026-12-02, guard-7940).
            # The periodic gate only holds back a second daemon's PUSH sweep; refuse its
            # start instead. Fail-OPEN on every doubt (owncloud_sweep_owner.start_refusal).
            refusal = _live_sweep_owner_refusal(project_root)
            if refusal:
                _o = refusal["owner"]
                lifecycle.log_event(
                    project_root, "start-refused", __version__,
                    reason="live-sweep-owner", root=refusal["root"], owner_pid=_o.get("pid"),
                    owner_port=_o.get("port"), owner_clone=_o.get("clone"),
                    recovery="use that daemon or stop it, give this checkout its own world and "
                             "meta, or set OWNCLOUD_SWEEP_OWNER=off in .env.local",
                )
                print(
                    f"[runtime] refusing to start: the daemon of clone {_o.get('clone')!r} "
                    f"(pid {_o.get('pid')}, port {_o.get('port')}) owns the sweep of "
                    f"{refusal['root']}. A second daemon on one mirror can erase its writes "
                    "(guard-7940).", file=sys.stderr)
                return 2

            lifecycle.clear_runtime_files(project_root)
            lifecycle.hold_home(project_root)
            server = Server(project_root=project_root, port=bind_port)
            # Server.start() writes PID + port files. The spawn lock is held
            # through that write so a racing spawn sees alive() on retry.
            shutdown = threading.Event()

            # CRITICAL: serve_forever runs in a background thread so signals
            # (delivered to the main thread) can call server.stop() without
            # deadlocking. Calling ThreadingHTTPServer.shutdown() from the
            # same thread as serve_forever() deadlocks: shutdown() waits on
            # an Event that only serve_forever()'s finally clause sets, but
            # serve_forever can never run because the main thread is blocked
            # inside shutdown(). Do not "simplify" this by running
            # server.start() in the main thread.
            def _handle_signal(signum, frame):  # pragma: no cover — signals are runtime
                shutdown.set()

            # SIGHUP added to close the orphan-on-parent-exit path observed
            # in mind_api/state/daemon.log: 80 "started" events vs zero "stopped"
            # events since 2026-05-12. On Git Bash + Windows, `disown` does
            # not fully detach; parent shell exit delivers SIGHUP, which
            # without a handler kills the daemon before its "stopped" log
            # write. A handler turns SIGHUP into a graceful shutdown.
            for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK", "SIGHUP"):
                sig = getattr(signal, sig_name, None)
                if sig is not None:
                    try:
                        signal.signal(sig, _handle_signal)
                    except (ValueError, OSError):
                        pass

            # : capture the exception that ends server.start() (e.g.
            # a bind OSError). server.start() re-raises on failure; a bare thread
            # target would let Python swallow it, leaving only the generic message
            # below with no cause. The readiness loop breaks on is_alive() False,
            # so the captured exception is always set by the time we read it.
            server_thread_error: list[BaseException] = []

            def _serve() -> None:
                try:
                    server.start()
                except BaseException as e:  # noqa: BLE001 — re-raised for the caller
                    server_thread_error.append(e)
                    raise

            server_thread = threading.Thread(target=_serve, daemon=True)
            server_thread.start()

            # Wait for the daemon to be FULLY published — both bind succeeded
            # AND PID/port files written to disk. Reading the files (not
            # bare actual_port) closes the narrow race where server.start sets
            # actual_port (server.py) a few lines before write_pid_and_port_atomic
            # runs — a concurrent rt_spawn racing in that window
            # would see no PID file and spawn a second daemon. Hold the spawn
            # lock through write_pid_and_port_atomic so future spawns see
            # is_daemon_alive() == True and bail via the "already running"
            # branch. DO NOT relax this back to checking actual_port alone.
            # Wait for OUR pair, not for any living pid: the stale pair of a machine
            # that is gone (stale_pair_reason) stays through the clear above when its
            # number is some other program's here, and with is_daemon_alive this loop
            # ended before ours was written: the gate below then refused the start.
            # A server thread that lives can still be at it: on a shared drive that is slow just now, two seconds
            # were not enough, and such a start failed at every try. A signal is answered when the files are there,
            # by the ordinary end below, which clears them: cut off in the middle, they would hold the home against
            # every other machine for two minutes. And nothing is published beside another machine's daemon that has
            # come up since _held_by_another_machine looked.
            deadline = time.monotonic() + _PUBLISH_WAIT_SECONDS
            while time.monotonic() < deadline:
                if lifecycle.owns_published_pair(project_root) or not server_thread.is_alive():
                    break
                if lifecycle.foreign_host_hold(project_root) is not None:
                    break
                time.sleep(0.01)

            # : is_daemon_alive, which this loop used to break on,
            # reads WHICHEVER pid is on the root — so a start whose OWN publish failed
            # (write_pid_and_port_atomic raised) passed the loop when ANOTHER daemon's
            # pair sat on the root, and the sweep thread started for a daemon that never
            # published as itself ( bounded the exit but not this; guard-7940
            # forbids a second sweeper on one mirror). The gate must name THIS process,
            # but it must also be HONEST about what it saw:
            #   * exit 2 = POSITIVE evidence another daemon owns the root (a pid file
            #     naming a different, still-alive pid, or a foreign-host hold) — that
            #     pair is not ours to touch, so shut down without clearing it;
            #   * exit 1 = we could not verify ownership (no pid file, unreadable pair,
            #     our own publish failed). Never blame a phantom daemon for it.
            # Both fail CLOSED before the sweep starts: the outcome requires the gate to
            # name THIS daemon before _start_owncloud_sync_thread runs.
            if not lifecycle.owns_published_pair(project_root):
                foreign_pid = lifecycle.read_pid(project_root)
                foreign_hold = lifecycle.foreign_host_hold(project_root)
                foreign_evidence = (
                    (foreign_pid is not None and foreign_pid != os.getpid())
                    or foreign_hold is not None
                )
                if foreign_evidence and lifecycle.is_daemon_alive(project_root):
                    # A live, DIFFERENT daemon owns this root (or a foreign host holds
                    # the files). This start never published as itself, so its sweep
                    # thread must NOT start beside the live one.
                    print(f"[runtime] the published daemon pair is another daemon's"
                          f" (pid {foreign_pid}); refusing to serve or sweep this root",
                          file=sys.stderr)
                    server.stop()
                    return 2

                # No positive foreign owner: our own bind/publish did not land, or the
                # pair is unreadable. server_thread_error names the cause when present.
                if server_thread_error:
                    print(f"[runtime] failed to bind: {server_thread_error[0]!r}",
                          file=sys.stderr)
                elif foreign_hold is not None:
                    print(f"[runtime] the daemon of another machine ({foreign_hold}) holds this home; refusing to "
                          f"serve beside it. A start goes through {lifecycle.HOST_HOLD_SECONDS} s after its last "
                          "sign of life", file=sys.stderr)
                else:
                    print("[runtime] failed to bind (server thread exited)" if not server_thread.is_alive()
                          else f"[runtime] no daemon.pid of its own within {_PUBLISH_WAIT_SECONDS}s of the bind",
                          file=sys.stderr)
                return 1
    except RuntimeError as e:
        print(f"[runtime] {e}", file=sys.stderr)
        return 2

    # B15: start the own-cloud governed-dir mirror sweep (no-op under local).
    # Daemon-owned so it runs regardless of whether any agent loop is active and
    # uses the creds/roots already in os.environ — each machine's daemon mirrors
    # its own writes to S3.
    _start_owncloud_sync_thread(project_root, shutdown)
    if os.environ.get("STORAGE_BACKEND", "local").strip().lower() == "own-cloud":
        try:  # : a service that loaded uncommitted store code says so, loudly, and serves on
            sys.path.insert(0, str(project_root / "core" / "scripts"))
            import _composite_layout_guard
            _composite_layout_guard.check_start()
        except Exception as e:  # noqa: BLE001 — a warning that cannot be made never stops the daemon
            print(f"[runtime] store code check failed (non-fatal): {e}", file=sys.stderr)

    #  u39: the passive RSS soak of POST /v1/hooks/eval. Opt-in, so only this process writes the file; the
    # loop below takes the sample. A sampler that cannot start never stops the daemon.
    soak_sample = None
    try:
        from .endpoints import hooks_eval
        hooks_eval.enable_soak(lifecycle.runtime_dir(project_root))
        soak_sample = hooks_eval.soak_sample
    except Exception as e:  # noqa: BLE001
        print(f"[runtime] hook-eval soak sampler not started: {e}", file=sys.stderr)

    # Pointer self-heal: a daemon whose pid and port files were removed keeps serving but is
    # invisible to every wrapper (a replacement spawn is then refused, guard-7940), so it
    # republishes them. Files a successor or another host owns are never touched; see
    # lifecycle.PointerWatch.
    pointer_watch = lifecycle.PointerWatch(
        project_root, os.getpid(), server.actual_port, os.getppid())

    # Spawn lock released. Serving happens outside the lock so concurrent
    # alive-check spawns see the new PID/port immediately.
    #
    # Self-supersession (the zero-risk census reaper): instead of an
    # unconditional shutdown.wait(), poll the PID file. If it names a
    # DIFFERENT, still-alive process, a newer daemon has superseded this one
    # (rt_spawn / mind-api-start.sh wrote its PID over ours) — so THIS process
    # is now an orphan and exits itself. A daemon can ONLY ever stop ITSELF
    # here, and only when a live successor positively owns the PID file, so
    # this can never kill the live daemon (its own PID is the one in the file
    # → the branch is never taken). read_pid()==None (file mid-rewrite or
    # absent) is fail-open: keep serving, re-check next tick. Pairs with the
    # clear_runtime_files() ownership guard so the superseded exit does not
    # delete the successor's PID/port files.
    next_yield_check = time.monotonic() + _YIELD_CHECK_SECONDS
    while not shutdown.wait(timeout=_SUPERSEDE_CHECK_SECONDS):
        # serve_forever() died (catastrophic socket/loop failure — NOT the
        # signal/supersession path); its finally already cleared our files.
        # Exit so mind-api-start.sh respawns, instead of lingering as a hung
        # not-serving zombie (itself the orphan class  targets).
        # Symmetric with the startup readiness loop's is_alive() check — keep
        # both: a supervisor that ignores its supervised thread dying is the
        # asymmetry, not the safety.
        if not server_thread.is_alive():
            print("[runtime] server thread exited unexpectedly; shutting down",
                  file=sys.stderr)
            break
        # A linked worktree removed after a wrapper or a test had started this daemon in it
        # leaves a daemon nobody can reach (guard-7518, rb-9893). It stops, before anything
        # below reads or writes the state dir.
        if lifecycle.checkout_deleted():
            print("[runtime] the checkout this daemon was started in was deleted; shutting down",
                  file=sys.stderr)
            break
        if lifecycle.home_moved():
            print("[runtime] the home this daemon was started in is no longer at its path; "
                  "shutting down", file=sys.stderr)
            break
        # : heartbeat. A launcher on another host sharing this state dir reads
        # daemon.host's mtime to know this daemon is still serving (lifecycle.foreign_host_hold).
        lifecycle.touch_host_marker(project_root)
        if soak_sample is not None:
            soak_sample()
        #  (Hole B): superseded_by_live_pid refuses a foreign holder's pid —
        # while daemon.host names another host whose heartbeat is fresh, that pid
        # belongs to the peer and a local process wearing the same number is a
        # collision, not a successor. Do not exit on it.
        owner = superseded_by_live_pid(project_root)
        if owner is not None:
            print(f"[runtime] superseded by live pid {owner} (mine {os.getpid()}); "
                  f"shutting down", file=sys.stderr)
            break
        repair = pointer_watch.tick()
        if repair is not None:
            lifecycle.log_event(
                project_root, "pointers-" + repair["outcome"], __version__,
                pid=os.getpid(), port=server.actual_port, **repair)
            print(f"[runtime] pointer files {repair['damaged']} were missing: "
                  f"{repair['outcome']} (daemon.log has the evidence)", file=sys.stderr)
        # guard-7940: the start check cannot see a sweep owner that appears LATER (this
        # daemon started first, or inside the owner's first-lock settle delay), so it is
        # repeated here, and a daemon that does not own its mirror's sweep yields to the one
        # that does (rb-102369).
        if time.monotonic() >= next_yield_check:
            next_yield_check = time.monotonic() + _YIELD_CHECK_SECONDS
            refusal = _live_sweep_owner_refusal(project_root)
            if refusal:
                _o = refusal["owner"]
                lifecycle.log_event(
                    project_root, "yielded", __version__,
                    reason="live-sweep-owner", root=refusal["root"], owner_pid=_o.get("pid"),
                    owner_port=_o.get("port"), owner_clone=_o.get("clone"))
                print(f"[runtime] yielding to the sweep owner of {refusal['root']}: the daemon "
                      f"of clone {_o.get('clone')!r} (pid {_o.get('pid')}, port "
                      f"{_o.get('port')}); shutting down (guard-7940)", file=sys.stderr)
                break
    # : the loop also ends with no signal (the server thread died, a live
    # daemon superseded this one, or it yielded to its mirror's sweep owner), and only a
    # signal sets this event. The sweep thread
    # waits on it, so set it BEFORE anything below can block: a sweep that outlives its
    # server is a second sweeper on one mirror (guard-7940).
    shutdown.set()
    server.stop()
    # The server thread's finally drains requests still being served (up to
    # drain_seconds(), ) before it clears the files; the 5 s is the
    # unchanged allowance for the rest of that finally.
    server_thread.join(timeout=drain_seconds() + 5.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
