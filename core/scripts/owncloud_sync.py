#!/usr/bin/env python3
"""Mirror local governed-dir files to S3 under own-cloud — the structural fix for
B15 (writes that bypass the storage backend never reach the cloud, so they don't
sync cross-machine).

THE GAP (audited 2026-06-01)
  Under STORAGE_BACKEND=own-cloud, the backend's write methods
  (atomic_write / write_text / write_bytes / append_jsonl_record / write_jsonl)
  and _fileops.locked_* push to S3 with an If-Match fence. But ~45 RAW write
  sites — `Path.write_text`, `open(...,'w'/'a')`, `shutil.copy`, `os.replace`,
  `echo >` — across the daemon and standalone scripts persist LOCAL-ONLY. So do
  every LLM Write/Edit-tool write (knowledge node bodies, self.md, program.md,
  conventions, journals, experience bodies, temp docs). On one machine that is
  invisible; the moment a SECOND machine reads from S3, that state is missing or
  stale. "The entire point of the cloud is that it syncs across machines."

WHY A MIRROR SWEEP, NOT 45 CALL-SITE CONVERSIONS (deeper redesign, not quick win)
  Converting 45 raw writes to backend calls is fragile (easy to miss one, and
  every NEW raw write re-opens the gap) AND still misses the LLM-tool writes
  entirely (those aren't in our code). One content-hash mirror sweep over the
  governed roots catches EVERY write path — daemon, script, LLM, and any future
  one — by construction. It is the closed-by-design answer. A PostToolUse hook
  (owncloud-push-on-write.sh) calls this in --file mode for real-time push of LLM
  writes; the periodic --all sweep is the catch-all for daemon/script raw writes.

MECHANISM (fence-safe, never clobbers local OR a peer's S3)
  For each governed file (minus the machine-local exclusions below):
    1. md5(local bytes)  vs  S3 ETag (HEAD).  Equal -> in sync, skip.
    2. Differ / absent on S3 -> classify against the per-file content BASELINE
       (the md5 this machine last reconciled with S3, from the manifest) and act:
         S3 absent ............................. new local content -> push
           (unless world/deletions.jsonl records it deleted on purpose:
           see "the deletion record" below)
         local != baseline, S3 == baseline ..... local changed only -> push
         local == baseline, S3 != baseline ..... peer moved S3 -> STALE -> skip
         local != baseline, S3 != baseline ..... concurrent divergence -> skip+warn
         diverged, no baseline (multi-machine) . cannot prove authority -> skip+warn
         diverged, no baseline (single-machine)  local IS authoritative -> push
       A push is backend.mirror_put(path, local_bytes, expected_version=etag): a
       fenced (If-Match) PUT that does NOT download first (downloading would
       overwrite the locally-NEWER file with the older remote — the exact wrong
       move). A concurrent backend write that moved the object raises
       ConflictError -> skip (next sweep reconciles).
  ETag==md5 only for single-part PUTs (all our files are small); a multipart
  ETag ("...-N") can't be compared so the file is treated as differing -> PUT
  (correct, just not skip-optimised).

  A machine-local manifest (RUNTIME_DIR/owncloud-sync-manifest.json) stores
  {rel_key: {mtime, md5}}: the mtime lets recurring sweeps skip files unchanged
  since their last confirmed sync (a 10-minute cadence does not HEAD thousands of
  files each time); the md5 is the content BASELINE the step-2 classifier uses to
  tell a genuine local write from a stale cache. Pre-H4 manifests stored a bare
  mtime int — read tolerantly (md5 absent -> no baseline). --full ignores the
  manifest (re-HEADs everything); the baseline run uses it implicitly (empty
  manifest -> HEADs all).

MULTI-MACHINE SAFETY (H4 — the machine-2 gate)
  The sweep is LOCAL-AUTHORITATIVE: correct on one machine, a silent-clobber risk
  on a second, where the local copy of a file this machine only READ is a CACHE of
  S3 that a peer may have moved. Two defenses, both inactive on the single-machine
  local backend and armed automatically when STORAGE_BACKEND=own-cloud:
    - live runner-claim ownership (H4a) — _owned_agents() reads the DDB runner
      claims (the same single-runner lock table) and returns the agents THIS
      machine holds a fresh RUNNING claim for. The sweep prunes agents/<name>/ for
      every name NOT owned: a peer agent's dir is a cache of the OWNING machine's
      writes, never pushed from here. Local backend => None => own all agents
      (single-machine default).
    - the content baseline (H4b, above) guards world/ and meta/ (shared by all
      machines): a file at its baseline locally while S3 moved is a stale cache,
      skipped — not pushed over the peer's newer bytes. own-cloud (or MACHINE_MULTI=1
      for local-backend testing) also makes a diverged file with NO baseline
      skip rather than push (cannot prove local authority); the PostToolUse
      single-file path still pushes genuine local writes in real time.
  The If-Match fence ALONE does not prevent stale-clobber: it fences on the
  just-observed CURRENT etag, so a stale-local PUT succeeds against current S3 and
  overwrites the newer remote. The baseline is what closes that hole.

MACHINE-LOCAL EXCLUSIONS (legitimately do NOT sync)
  - sessions/ (plural)        per-Claude-SID scratch dirs — walk-pruned; ephemeral
                              per-session working dirs cleaned by cleanup-stale-bindings.sh
  - session/ (singular)       NO LONGER blanket-excluded (session-continuity
                              redesign). Sync-by-default with a manifest-driven
                              machine-local denylist + continuity pull-set. SSOT is
                              core/config/session-manifest.yaml's sync_tier (see
                              _load_session_tiers / _session_file_machine_local):
                              liveness/identity files stay local; accumulated
                              knowledge (handoff, working-memory, pending-questions,
                              execution-diary, …) syncs and is pulled onto a new
                              machine at /start. session/scratch/ is walk-pruned.
  - .history/                 local corruption-recovery snapshots; S3 IS the
                              durable cross-machine copy (bucket versioning)
  - presence/ , *.lock        coordination is via the table store, not S3 files
  - daemon.port/pid, *.sock   per-machine runtime
  - local-paths.conf, .env*   per-machine config (different external paths/creds)
  - changelog.jsonl, world/*-log.jsonl (log_script_decision), *-telemetry.jsonl,
    .fallback-stats.jsonl     per-machine append logs — multi-machine needs the
                              per-machine-suffix + aggregation design (deferred,
                              see lodestar-bug-master-list B15 / task). NOTE
                              meta/evolution-log.jsonl + meta/meta-log.jsonl are
                              DOMAIN audit and DO sync (the *-log.jsonl exclusion
                              is scoped to the world/ root only).

USAGE
  set -a; source .env.local; set +a            # STORAGE_BACKEND + scoped creds
  source core/scripts/_paths.sh                # exports WORLD_PATH/META_PATH
  export WORLD_PATH MIND_WORLD="$WORLD_PATH"   # from_env reads these
  # preview the full baseline:
  py -3 core/scripts/owncloud_sync.py --all --full --dry-run
  # push everything to S3:
  py -3 core/scripts/owncloud_sync.py --all --full
  # real-time single-file push (the PostToolUse hook):
  py -3 core/scripts/owncloud_sync.py --file "<abs governed path>"
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import contextvars
import fnmatch
import functools
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Local file I/O on a governed path goes through long_path (): the
# walk and the store listing hand back plain paths, and on a Windows box without
# long paths a plain path of 260+ chars cannot be read or stat'ed at all. Keys,
# relative_to() and every backend call keep the plain path.
from _long_path import long_path  # noqa: E402
import _deletion_record  # noqa: E402  (world/deletions.jsonl: see "the deletion record")

# --- machine-local exclusion policy ---------------------------------------
# Directory names pruned from the walk entirely (never descended into).
# NOTE: "session" (singular) is intentionally NOT excluded as of the session-
# continuity redesign — <agent>/session/ is now sync-by-default with a manifest-
# driven machine-local denylist (see _session_file_machine_local). "sessions"
# (plural, per-Claude-SID scratch dirs) STAYS excluded — those are ephemeral
# per-session working dirs cleaned by cleanup-stale-bindings.sh.
_EXCLUDE_DIRS = {
    "sessions", ".history", "presence",
    "__pycache__", ".git", "node_modules", ".locks", ".pytest_cache",
    # experience-stats spool dot-dir (): the spool relocated out of
    # the tracked flat paths into agents/<agent>/.experience-stats/. Pruned
    # HERE, and its file basenames also remain in _EXCLUDE_NAMES below as the
    # second layer (a flat legacy file re-created by old code is still
    # machine-local — never push it).
    ".experience-stats",
    # composite-store segment objects (): `<dir>/.composite/<store>/<asp>/<n>.<md5>.jsonl`,
    # on the remote only. They are backend-private pieces of ONE logical file, never files of their
    # own, so the pull sweep must not mirror them and the walk must not descend into such a dir.
    ".composite",
}
# Directory-name PREFIXES pruned exactly like _EXCLUDE_DIRS (). An
# exact-basename set cannot see an INVENTED sibling of an excluded dir: renaming
# a box's world/.history to a `.history.pre-move` tombstone made it ordinary
# world content, and one forced flush pushed 21,910 objects that every box then
# pulled. The prefix applies to DIRECTORY segments only and stays separate from
# _EXCLUDE_NAMES / the glob sets, which answer a different question (guard-3018).
# The behavioral half is guard-7367; this is the structural net for host-side
# operations that no agent hook sees.
_EXCLUDE_DIR_PREFIXES = (".history",)


def _is_excluded_dir(name: str) -> bool:
    """True when a directory segment is walk-pruned (exact name or prefix).

    Accepts a Path as well as a basename: list_dir's contract is List[str], but
    test doubles hand back full Paths, and a Path has no startswith()."""
    name = getattr(name, "name", name)
    return name in _EXCLUDE_DIRS or name.startswith(_EXCLUDE_DIR_PREFIXES)
# Exact basenames never synced (per-machine config / runtime / append logs).
_EXCLUDE_NAMES = {
    "changelog.jsonl",
    ".fallback-stats.jsonl",
    "file-contention-telemetry.jsonl",
    "write-queue-telemetry.jsonl",
    "history-save-telemetry.jsonl",
    "local-paths.conf",
    "daemon.port", "daemon.pid", "daemon.lock",
    ".DS_Store", "Thumbs.db",
    # gate-firings own-cloud spool lane (): per-box buffer files
    # drained into the SHARED meta/gate-firings.jsonl by gate-firings-flush.py.
    # Machine-local by construction — syncing them would clobber peers' spools
    # and re-create the franken-copy class the spool exists to avoid. The
    # .flush.lock companion is covered by the *.lock glob below; the last-flush
    # stamp needs an exact entry.
    "gate-firings.spool.jsonl",
    "gate-firings.spool.flushing.jsonl",
    "gate-firings.spool.last-flush",
    # trigger-firings spool lane (): the same shape and the same reason
    # as gate-firings directly above — a per-box buffer drained into the SHARED
    # meta/trigger-firings.jsonl by trigger-firings-flush.py. Syncing it would
    # clobber peers' spools and re-create the franken-copy class the spool
    # exists to avoid. The .flush.lock companion rides the *.lock glob below;
    # the last-flush stamp needs an exact entry.
    #
    # Duplication direction matters here: a synced trigger spool duplicates
    # telemetry LINES (the flusher dedups by serialized line, so the damage is
    # bounded), not counter DELTAS — so this is the gate-firings severity, not
    # the utilization severity described below. It goes in with the writer
    # regardless, because "bounded" is not "harmless" and the entry costs
    # nothing.
    "trigger-firings.spool.jsonl",
    "trigger-firings.spool.flushing.jsonl",
    "trigger-firings.spool.last-flush",
    # utilization-counter spool lane (): the same shape and the same
    # reason as gate-firings above, one lane per kind. Drained into the SHARED
    # world/<kind>-utilization.jsonl sidecars by utilization-flush.py.
    #
    # THE FAILURE MODE IF THESE ARE MISSING IS WORSE HERE THAN FOR GATE-FIRINGS,
    # so they go in with the writer rather than after it. A synced gate-firings
    # spool duplicates telemetry lines; a synced COUNTER spool would have every
    # box drain every other box's deltas, so each increment would be applied N
    # times across the fleet and the counters would inflate silently — advisory
    # numbers that look plausible, drift upward, and feed retrieval scoring,
    # scar-tissue review and bulk-retire decisions. Deltas SUM by design (see
    # _utilization_store.record_increment), which is exactly what makes
    # double-draining additive rather than merely redundant.
    #
    # Names are generated by _utilization_store.{spool,flushing,flush_stamp}_name
    # over KINDS; enumerated literally here because this set is consumed as
    # literals. If KINDS ever grows, these three lines grow with it —
    # test_utilization_spool.py asserts every generated name is present, so
    # forgetting is a red test rather than a silent fleet-wide sync.
    "reasoning-bank-utilization.spool.jsonl",
    "reasoning-bank-utilization.spool.flushing.jsonl",
    "reasoning-bank-utilization.spool.last-flush",
    "guardrails-utilization.spool.jsonl",
    "guardrails-utilization.spool.flushing.jsonl",
    "guardrails-utilization.spool.last-flush",
    # experience counter spool lane (): per-agent, beside
    # agents/<agent>/experience.jsonl, drained back INTO that store by
    # _experience_stats_spool.flush. Same severity as the utilization lane
    # above: a synced counter spool would be drained by every box and inflate
    # the counters. Names are _experience_stats_spool.SYNC_EXCLUDED_NAMES;
    # test_experience_stats_spool.py asserts every one is present here.
    "experience-stats.spool.jsonl",
    "experience-stats.spool.flushing.jsonl",
    "experience-stats.spool.last-flush",
    # tree-index retrieval counter spool (): the same shape and severity
    # as the utilization and experience lanes above. It sits beside the tree index
    # in the world tree dir (a SYNCED dir) and is drained back INTO that shared
    # index by _tree_retrieval_spool.flush_into_index, so a synced copy would have
    # every box drain every other box's deltas. Measured before these entries: all
    # three names classified SHARED. Names are
    # _tree_retrieval_spool.SYNC_EXCLUDED_NAMES; test_tree_retrieval_spool.py
    # asserts every one is present here. The .flush.lock companion rides the
    # *.lock glob below.
    "tree-retrieval.spool.jsonl",
    "tree-retrieval.spool.flushing.jsonl",
    "tree-retrieval.spool.last-flush",
    # citation-credit sweep throttle (). FOURTH per-box .last-*
    # stamp to need a literal entry, and the third added after the fact --
    # `.last-sweep` matches no glob above, exactly as the gate-firings comment
    # warns ("the last-flush stamp needs an exact entry").
    #
    # WHY MACHINE-LOCAL IS THE RIGHT CLASS HERE, per guard-3018 (read the
    # CONSUMER, do not infer from the name): the only reader is
    # citation-credit-sweep.py::_marker_fresh, which compares LOCAL st_mtime
    # against MIN_INTERVAL_S -- a per-box "don't re-scan git more than hourly"
    # throttle with no cross-box meaning. Cross-box dedup is NOT this file's
    # job: it is the SHARED citation-credit-ledger.jsonl, which the sweep reads
    # via ledgered_shas() and appends claim-first before firing increments. So
    # the utilization-spool hazard one block up (N boxes each applying the same
    # increments) does NOT apply -- the ledger dedups by sha regardless of how
    # many boxes sweep. The LEDGER stays synced; only this stamp does not.
    #
    # Left out, both sides rewrite it hourly and it both-diverges forever: the
    # sync conflict-skips it every sweep and never self-resolves, so this box's
    # mirror sits wedged. Measured on a fleet box: streak 38 at filing, 797 ~25h
    # later, with its excluded sibling gate-firings.spool.last-flush clean.
    "citation-credit-ledger.last-sweep",
    # domain-suite ratchet baseline (). SAME SHAPE as the entry
    # directly above, and the same measured symptom: two boxes rewrite one
    # shared object, it both-diverges, and the sync conflict-skips it forever.
    # Streak was 123 consecutive sweeps on one box and 417 on another box at filing.
    #
    # WHY MACHINE-LOCAL IS THE RIGHT CLASS HERE, per guard-3018 (read the
    # CONSUMER, never infer from the name): the only reader/writer in the tree
    # is core/scripts/domain-suite-gate.py (load_baseline / save_baseline), and
    # it is a per-box RATCHET -- "the failing set THIS box saw on its previous
    # run", used so a red that predates the gate cannot refuse a close. Nothing
    # reads it cross-box, and nothing should: a peer's failing set admitted as
    # this box's baseline silently mis-gates closes in BOTH directions (admits a
    # regression the other box already had; blocks on a red this box never saw).
    # That also rules out the merge-handler cure -- a union would FORMALISE the
    # cross-box sharing that is the defect, not fix it.
    #
    # NOT the guard-3018 hazard class: that warns about SHARED,
    # authoritative-in-S3 content (any *-archive.jsonl, any append-only store),
    # where machine-local means one box's appends never reach S3. This file has
    # no cross-box consumer and no append semantics -- it is a single-record
    # snapshot rewritten wholesale by whichever box last ran the domain suite.
    # The archive tripwires in test_eager_pull_exclusion.py are untouched.
    #
    # This entry makes domain-suite-gate.py's own scope comment TRUE rather than
    # redesigning around it: it claimed "on a synced world it stays local",
    # which was false precisely because nothing excluded the basename here.
    "domain-suite-baseline.json",
    # knowledge-tree summary cache (). SAME SHAPE as the two entries
    # above: every box rebuilds it, it both-diverges, and the sync skips it
    # forever. Measured on desktop-host (93 consecutive sweeps) and another box
    # (407, ); the findings board held _summary.json wedge alerts
    # from at least 3 boxes, and the store took a PUT every 20-90 min.
    #
    # WHY MACHINE-LOCAL IS THE RIGHT CLASS HERE, per guard-3018 (read the
    # CONSUMER): the only writer and reader is load-tree-summary.sh, which
    # rebuilds it from THIS box's _tree.yaml whenever it is missing or older.
    # Each box's copy is a pure function of its own _tree.yaml, and _tree.yaml
    # is the file that syncs (merge-registered). A peer's summary admitted here
    # describes a tree this box may not have yet.
    #
    # NOT the guard-3018 hazard class: nothing reads it cross-box, and it has
    # no append semantics. It is the only file of this name under world/ or
    # meta/ (find, 2026-09-28).
    "_summary.json",
    # temp/ decision log (user directive 2026-10-05): agents/<agent>/temp/
    # .temp-decisions.jsonl, the record of every review decision and every
    # deletion in that temp/. The .lock companion rides the *.lock glob below.
    #
    # WHY MACHINE-LOCAL IS THE RIGHT CLASS HERE, per guard-3018 (read the
    # CONSUMER): the only writer and reader is temp_decisions.py, called by
    # temp-drain-purge.sh and precheck-eval.py on the same box. A decision is
    # bound to the content fingerprint of THIS box's copy of a file, and each
    # box's purge deletes only its own copies, so a peer's rows describe files
    # this box may not have. The cross-box record is the drain's journal entry.
    #
    # NOT the guard-3018 hazard class: it is append-only, but it has no
    # cross-box reader. Left synced, the claim-owner box would push it and the
    # next owner would push its own log over it: an append log with no merge
    # handler both-diverges and freezes.
    ".temp-decisions.jsonl",
}
# Basename glob patterns never synced.
_EXCLUDE_GLOBS = ("*.lock", "*.pyc", "*.tmp", "*.swp", "*~", "*.sock",
                  "*.pid", "*.port", ".env*")

# --- eager-pull exclusion policy () -------------------------------
# Basenames matched here are dropped from the EAGER pull paths ONLY:
# `_materialize_tree` (firmware) and `pull_sweep` (periodic + bootstrap). They
# are deliberately NOT added to _EXCLUDE_NAMES/_EXCLUDE_GLOBS, because those
# mean MACHINE-LOCAL — never mirrored to S3 in EITHER direction. An archive is
# shared, authoritative-in-S3 content, so machine-local is the wrong class and
# actively harmful here: OwnCloudBackend._put short-circuits on
# `self._machine_local(path)` and writes local-only, so archive appends made on
# one box would never reach S3 and every other box's copy would diverge
# permanently. `refresh_would_clobber` would likewise start returning True and
# block the pre-read refresh.
#
# What this policy does NOT touch, and why that is the whole point: reads that
# go through OwnCloudBackend.ensure_local -> _refresh never consult this
# module's exclusion policy. So an excluded archive still materializes on
# demand when such a reader opens it — it just stops riding along on every
# cold start and every sweep tick, which is where the egress was being spent
# (changelog-archive.jsonl measured at 231,212,152 bytes, the single largest
# object in the store, read by nothing on a normal iteration).
#
# THAT HOLDS ONLY FOR READERS THAT REFRESH ON EVERY READ (). Once a
# box has materialized an archive, pull_sweep never refreshes it again, so a
# reader that refreshes only the first time, or that opens the local file
# directly (path.exists() + open()), reads a copy frozen at that box's last
# pull. Measured: board.py's archive reach served one box a findings archive
# frozen at 2026-09-06 (8,075 local ids against 10,218 in the store) until
#  refreshed on every read. The 2026-09-17 audit found 24 direct-local
# readers of world/meta archives in core/scripts; the classification and the
# follow-up goals are recorded in 's outcome_note.
#
# Keep this list narrow. A file belongs here only when it is (a) large,
# (b) genuinely cold on the normal loop path, and (c) still required to be
# readable and pushable. When in doubt, leave it out — the failure mode of a
# wrong entry here is a slow first read, but the failure mode of a wrong entry
# in _EXCLUDE_NAMES is silent cross-box divergence.
_EAGER_PULL_EXCLUDE_GLOBS = ("*-archive.jsonl",)
# Roots this policy applies to. SHARED roots only — deliberately NOT "agents".
# Ten *-archive.jsonl files live under agents/<name>/ (experience-archive.jsonl,
# aspirations-archive.jsonl), and those are per-agent CONTINUITY that a cold box
# genuinely needs and that experience-read.sh actually opens — none is a whale
# (largest measured 656 KB vs changelog-archive.jsonl's 231 MB), so there is no
# egress case for dropping them and a real continuity case for keeping them.
# Today no caller can reach this policy with prefix="agents" (pull_sweep, and
# pull_bootstrap through it, refuse any root but world/meta). A future caller
# that could would silently un-sync every agent's experience archive. The guard
# below makes that impossible rather than merely unlikely.
_EAGER_PULL_ROOTS = ("world", "meta")


def _is_eager_pull_excluded(basename: str, prefix: str) -> bool:
    """True iff this object must not be pulled EAGERLY (cold-start bootstrap or
    periodic sweep). NOT machine-local: the object still pushes normally and
    still materializes on demand via OwnCloudBackend.ensure_local/_refresh.
    See the _EAGER_PULL_EXCLUDE_GLOBS block above for why the two classes must
    stay separate, and _EAGER_PULL_ROOTS for why agents/ is out of scope."""
    if prefix not in _EAGER_PULL_ROOTS:
        return False
    return any(fnmatch.fnmatch(basename, g) for g in _EAGER_PULL_EXCLUDE_GLOBS)


@functools.lru_cache(maxsize=16)
def _any_glob(globs: tuple):
    return re.compile("|".join("(?:%s)" % fnmatch.translate(os.path.normcase(g)) for g in globs)).match


def _matches_any(basename: str, globs: tuple) -> bool:
    """any(fnmatch.fnmatch(basename, g) for g in globs), as one compiled pattern: the sweep asks this for every file on every
    pass, and one call per glob was a fifth of its time (19 s of 99 s over 239k files on a Windows box, 2026-12-15)."""
    return bool(globs) and _any_glob(tuple(globs))(os.path.normcase(basename)) is not None


def _is_machine_local(basename: str, prefix: str, *, full_path=None, root_path=None) -> bool:
    """True iff this file is per-machine and must NOT be mirrored to S3.
    `prefix` is the logical root prefix ('world' / 'meta' / 'agents').
    `full_path` + `root_path` (optional) enable per-file <agent>/session/
    classification via the session manifest — callers that have the resolved
    path pass them; the 2-arg form keeps the basename-only policy (used by
    tests and any caller without path context)."""
    if basename in _EXCLUDE_NAMES or _matches_any(basename, _EXCLUDE_GLOBS):
        return True
    # log_script_decision writes world/<script-name>-log.jsonl per machine; scope
    # the *-log.jsonl exclusion to the world root so meta/evolution-log.jsonl and
    # meta/meta-log.jsonl (domain audit) still sync.
    if prefix == "world" and fnmatch.fnmatch(basename, "*-log.jsonl"):
        return True
    # Session-file policy (sync-by-default + manifest denylist). Only applies to
    # files under <agent>/session/ (singular) and only when the caller supplied
    # the resolved path so we can detect the session/ segment.
    if prefix == "agents" and full_path is not None and root_path is not None:
        try:
            rel_parts = Path(full_path).relative_to(root_path).parts
        except ValueError:
            rel_parts = ()
        # A file directly under the agents root is in no agent's dir, so no box
        # holds a claim for it: git carries it (agents/.gitignore), and pushing
        # it was refused on every sweep ().
        if len(rel_parts) == 1:
            return True
        # rel_parts like ('alpha', 'session', 'agent-state'). 'sessions' (plural)
        # never reaches here — it is walk-pruned via _EXCLUDE_DIRS.
        if len(rel_parts) >= 2 and rel_parts[1] == "session":
            return _session_file_machine_local(basename, rel_parts)
        # One temp home (user directive 2026-11-09): session scratch lives at
        # <agent>/temp/scratch/<SID>/ and is machine-local, like session/scratch.
        # It holds files a running job is still writing, and the sync replaces
        # files under live writers (guard-6416). Scoped by PATH, not by adding
        # "scratch" to _EXCLUDE_DIRS, so a world/ or meta/ dir that happens to be
        # named scratch still syncs (rb-1450). The sweep walk prunes the same dir.
        if len(rel_parts) > 3 and rel_parts[1:3] == ("temp", "scratch"):
            return True
    return False


def refresh_would_clobber(be, target) -> bool:
    """True iff a backend refresh of `target` would overwrite a per-machine file
    with stale/empty remote data.

    A `backend.refresh()` force-pulls the remote copy over the local file before
    an in-lock read. That is correct for a SYNCED store (S3 holds the
    authoritative copy) but a DATA-LOSS path for a per-machine store: such files
    are never pushed to S3, so the pull overwrites the only good (local) copy
    with whatever stale/empty object the remote happens to hold (guard-881; the
    presence clobber, g-333-09). Callers guard `refresh()` with this predicate.

    A file is per-machine (=> refresh unsafe => return True) when, under its
    governing root, EITHER a directory segment is in `_EXCLUDE_DIRS` (presence/,
    .history/, sessions/, ... -- pruned from the sync walk, so never pushed) OR
    `_is_machine_local` matches the basename policy (EXCLUDE_NAMES / EXCLUDE_GLOBS
    / world *-log.jsonl / the <agent>/session manifest). That union is exactly
    the never-pushed set the sync walk (sync_all / sync_file) computes -- the
    SSOT for sync candidacy lives here, not in the caller. The dir-segment half
    is load-bearing: `_is_machine_local` alone returns False for
    `world/presence/<agent>.jsonl` (basename not excluded), so a refresh guard
    keyed only on `_is_machine_local` would still clobber the presence store
    (verified 2026-06-26: all 6 presence files classify dir-excluded but
    basename-synced).

    Returns False (refresh is safe) when: the active backend has no remote
    (LocalBackend -- `refresh` is a no-op, clobber impossible), or `target` is
    not under any governed root (core/, .claude/, product repos are git-synced,
    never S3). A PEER agent's file under a governed root is NOT skipped -- its
    local copy is a stale cache, so pulling the owner's authoritative S3 copy is
    the CORRECT outcome (H4a only blocks PUSHing a peer file, never the pull)."""
    roots = getattr(be, "_roots", None)
    if not roots:
        return False  # LocalBackend (no-op refresh) or no governed roots
    target = Path(target).resolve()
    for root_path, prefix in roots:
        try:
            rel = target.relative_to(root_path)
        except ValueError:
            continue
        # Directory-level exclusion (walk-pruned dirs are never pushed). Check
        # only the directory segments, never the basename.
        if any(_is_excluded_dir(seg) for seg in rel.parts[:-1]):
            return True
        return _is_machine_local(target.name, prefix, full_path=target,
                                 root_path=Path(root_path))
    return False  # ungoverned root


# --- session-file sync policy (SSOT: core/config/session-manifest.yaml) -----
# <agent>/session/ is sync-by-default: each file's cross-machine disposition is
# read from the manifest's sync_tier (machine_local | continuity | ephemeral).
# UNREGISTERED session files fail SAFE — synced ONLY if they carry a known data
# extension; an extensionless/unknown-extension file (almost always a liveness
# signal) stays local, so a not-yet-classified file can never sync a phantom
# runner onto a second machine. If the manifest is unreadable/invalid, ALL
# session files are treated as machine-local (the safe pre-redesign behavior).
# The orphan detector in session_desync_check flags unregistered files for
# explicit classification (the loud half of the drift defense).
_SESSION_DATA_EXTS = {".yaml", ".yml", ".json", ".jsonl", ".txt", ".md", ".csv", ".tsv"}
_SESSION_TIERS = None            # cached (exact_dict, glob_list) | None (= fail-safe)
_SESSION_TIERS_LOADED = False


def _load_session_tiers():
    """Parse session-manifest.yaml -> ({basename: tier}, [(glob, tier)]).
    Returns None on ANY failure (unreadable, unparseable, or an entry missing a
    valid sync_tier) so callers fail closed -> machine_local. Cached per process
    (the manifest is a static framework file within a run)."""
    global _SESSION_TIERS, _SESSION_TIERS_LOADED
    if _SESSION_TIERS_LOADED:
        return _SESSION_TIERS
    _SESSION_TIERS_LOADED = True
    try:
        import yaml
        mpath = (Path(__file__).resolve().parents[2]
                 / "core" / "config" / "session-manifest.yaml")
        data = yaml.safe_load(mpath.read_text(encoding="utf-8"))
        exact, globs = {}, []
        for e in data["files"]:
            name = e.get("file")
            tier = e.get("sync_tier")
            if not name or tier not in ("machine_local", "continuity", "ephemeral"):
                _SESSION_TIERS = None     # untrustworthy manifest -> fail closed
                return None
            if e.get("glob"):
                globs.append((name, tier))
            else:
                exact[name] = tier
        _SESSION_TIERS = (exact, globs)
    except Exception:
        _SESSION_TIERS = None
    return _SESSION_TIERS


def _session_tier(tiers, basename: str, rel_parts):
    """The manifest's sync_tier for a file under <agent>/session/, or None when it is not registered. The file's own entry
    wins, then a pattern; else the entry of a folder it lies in (`type: dir`), as session-manifest-write-gate.py reads it."""
    exact, globs = tiers
    tier = exact.get(basename)
    if tier is None:
        tier = next((t for pat, t in globs if fnmatch.fnmatch(basename, pat)), None)
    if tier is None:
        tier = next((exact[folder] for folder in rel_parts[2:-1] if folder in exact), None)
    return tier


def _session_file_machine_local(basename: str, rel_parts) -> bool:
    """machine-local decision for a file under <agent>/session/.
    `rel_parts`: path parts below the agents root, e.g.
    ('alpha', 'session', 'agent-state') or (..., 'session', 'scratch', 'x.json')."""
    # scratch/ is the machine-local ad-hoc workspace (also walk-pruned in sweep).
    if "scratch" in rel_parts[2:]:
        return True
    tiers = _load_session_tiers()
    if tiers is None:
        return True                       # fail closed -> safe pre-redesign behavior
    tier = _session_tier(tiers, basename, rel_parts)
    if tier == "machine_local":
        return True
    if tier in ("continuity", "ephemeral"):
        return False
    # UNREGISTERED -> fail-safe heuristic: sync only known data extensions; an
    # extensionless / unknown-extension file (signal-shaped) stays local.
    return Path(basename).suffix.lower() not in _SESSION_DATA_EXTS


def _is_single_writer_session_file(full, be) -> bool:
    """True iff `full` is a manifest-registered, single-writer per-agent session
    file eligible for the both-diverged LOCAL-WINS auto-resolve (g-115-2820).

    Eligible = under agents/<name>/session/ (not scratch/) with sync_tier
    continuity|ephemeral. These are per-agent PRIVATE session state
    (working-memory.yaml, handoff.yaml, execution-diary.jsonl, ...) authored by
    exactly ONE box — the one running that agent — so they are deliberately NOT
    merge-registered (a UNION of two sessions' private scratch is semantically
    wrong: it would mix loop_state counters etc.; guard-907).

    CLASSIFICATION ONLY — NOT SUFFICIENT FOR LOCAL-WINS ON ITS OWN. Every
    caller MUST also pass :func:`_claim_held_continuously`; admitting on this
    predicate alone is the g-306-379 clobber (guard-2851: a file syncable BY
    CLASSIFICATION can still be unpublishable BY OWNERSHIP, and passing the first
    gate proves nothing about the second). This docstring used to end "Reaching the both-diverged branch PROVES
    this box authored the local change", justified by the H4a owned-prune never
    walking a PEER agent's session dir. g-306-378 measured that argument and
    found it both mis-stated and incomplete: the prune is keyed on agent dir NAME
    (`keep = [d for d in keep if d in owned]`), so it separates AGENTS, not
    BOXES, and what actually bounds the writer to one box is the live DDB claim
    (`_owned_claims`) — the LEASE, not peer-vs-own. And a lease can MOVE: a box
    that loses the claim stops pushing within one sweep but KEEPS WRITING its
    local session files, so after a peer legitimately advances S3 and this box
    RE-ACQUIRES, both-diverged is reachable with a STALE local file. "PROVES"
    holds only if the claim never left and came back (g-306-379).

    EXCLUDED (keep the conservative clobber-safe skip): merge-registered
    peer-authored stores (handled upstream by _try_merge_put), the world/ + meta/
    shared trees (peer-authored), machine_local session files (never synced, so
    never reach _sync_one), and UNREGISTERED session files (fail closed until
    classified in the manifest)."""
    roots = getattr(be, "_roots", None)
    if not roots:
        return False
    try:
        fp = Path(full).resolve()
    except OSError:
        return False
    for root_path, prefix in roots:
        if prefix != "agents":
            continue
        try:
            rel_parts = fp.relative_to(Path(root_path).resolve()).parts
        except ValueError:
            continue
        # rel_parts like ('<agent>', 'session', <basename or subdir...>).
        if len(rel_parts) < 3 or rel_parts[1] != "session":
            return False
        if "scratch" in rel_parts[2:]:      # machine-local ad-hoc workspace
            return False
        tiers = _load_session_tiers()
        if tiers is None:                   # unreadable manifest -> fail closed
            return False
        return _session_tier(tiers, fp.name, rel_parts) in ("continuity", "ephemeral")
    return False


def _claim_held_continuously(full, be, holder_since_by_agent) -> bool:
    """True iff THIS box has held the owning agent's runner claim CONTINUOUSLY
    since `full` was last written locally (g-306-379).

    This is the second, INDEPENDENT gate behind LOCAL-WINS. Its sibling
    :func:`_is_single_writer_session_file` answers a CLASSIFICATION question
    ("is this file the kind that one box authors?"); this answers an OWNERSHIP-
    CONTINUITY question ("was this box that one box, without interruption, when
    the bytes were written?"). Passing the first says nothing about the second
    — guard-2851 — which is exactly why they are two functions and not one.

    FAILS OPEN on absent data, deliberately, and that is what makes this change
    safe to ship. `holder_since` is 0/absent on every row that has not changed
    hands since the field shipped, so at deploy time this refuses NOTHING and the
    LOCAL-WINS lane behaves byte-for-byte as before — the enumeration
    guard-1562 demands, run against live state, comes back empty. The gate arms
    itself at precisely the moment the risk appears: a handover to a different
    machine is what stamps holder_since (acquire_runner attempt 2), so the very
    event that creates a stale local file also installs the defense against it.

    It fails CLOSED on an unreadable mtime — there the data exists and we simply
    cannot prove continuity, so the conservative both-diverged skip is correct.

    NO CROSS-BOX CLOCK SKEW. `holder_since` is stamped by the ACQUIRING box, and
    a nonzero value is only ever consulted by the box that currently holds the
    claim — i.e. the box that stamped it. Both sides of the comparison are this
    machine's own clock.

    KNOWN RESIDUAL: a handover that happened BEFORE this field shipped leaves 0,
    so a local file stale since then is still eligible for LOCAL-WINS. The first
    post-deploy handover on a row closes that permanently. Not papered over
    because the window is real, and bounded by reducer-self-fence.sh's
    lose-claim-but-keep-working stepdown."""
    if not holder_since_by_agent:
        return True                      # no continuity data at all -> fail OPEN
    roots = getattr(be, "_roots", None)
    if not roots:
        return True
    try:
        fp = Path(full).resolve()
    except OSError:
        return False
    for root_path, prefix in roots:
        if prefix != "agents":
            continue
        try:
            rel_parts = fp.relative_to(Path(root_path).resolve()).parts
        except ValueError:
            continue
        if not rel_parts:
            return True
        held_since = int(holder_since_by_agent.get(rel_parts[0], 0) or 0)
        if held_since <= 0:
            return True                  # legacy row / never handed over -> OPEN
        try:
            return fp.stat().st_mtime >= held_since
        except OSError:
            return False                 # cannot prove continuity -> skip
    return True


# --- LOCAL-WINS drain-awareness guard () ---------------------------
# Capture slots on the agent session working-memory.yaml: the reducer DRAINS
# these (wm-drain-goals.sh / the spark-consume path) oldest-first AFTER
# consuming the relays, and the drain is what the fleet has ALREADY acted on.
# A stale local copy still holding pre-drain entries is the 
# resurrection carrier: its mtime can be RECENT (the new box keeps appending
# to its stale baseline — live-maintained, not frozen), so no recency check
# can see it. The discriminating fact is entry-set SHAPE, which a drain
# leaves: drains delete oldest-first, so the drained side holds a SUBSET of
# the stale side whose NEWEST entry is newer than entries the stale side
# still retains below it.
_LOCAL_WINS_CAPTURE_SLOTS = (
    "spark_capture", "exp_capture", "hyp_capture", "encoding_capture")


def _local_wins_stale_reason(local_bytes: bytes, s3_bytes: bytes):
    """Content guard for the LOCAL-WINS lane (; mechanism ).

    Answers ONE question the two existing gates cannot: of the two diverged
    bytes, is the LOCAL side a STALE BASELINE of the S3 side? The claim-
    continuity gate (g-306-379) answers "was the claim held continuously
    since the local write" and FAILS OPEN when `holder_since` is 0/absent —
    the pre-field handover residual its own docstring names. g-306-527
    measured that residual admit a 25h-stale local file over a drained S3,
    resurrecting every drained spark_capture id in one push.

    Per capture slot, entries are keyed by content hash (the SAME keying
    body-merge.py uses for its array union, so "the same entry" means the
    same thing on both sides):

      S3 entries ⊆ local entries (local is a superset):
        local's EXTRA entries span an OLDER `_item_ts` than S3's newest
        entry  -> "stale_resurrection"  (REFUSE): local retains entries a
        drain already deleted; pushing local resurrects consumed relays.
        All extra entries are NEWER than S3's newest  -> None (PROCEED):
        the legitimate forward-append divergence — the exact shape of the
        451-skip wedge g-115-2816/2820 fixed. LOCAL-WINS MUST keep
        resolving it or the guard re-wedges the file forever.
      S3 entries NOT ⊆ local (S3 holds entries local lacks):
        -> "s3_unique_content" (REFUSE, conservative): pushing local would
        DELETE S3-side content; neither side is a superset of the other,
        which is the reconcile case, not the local-wins case.

    FAIL-OPEN by contract (guard-1562 enumeration): any file that is not
    parseable YAML, is not a mapping, or carries no capture slots at all
    (a non-working-memory session file reaching this lane) returns None —
    byte-for-byte the pre-g-306-534 behavior. The guard can only ADD
    refusals to the structured working-memory shape it is designed around;
    it cannot refuse anything else. `_item_ts` is ISO-8601 UTC and sorts
    lexically, so max/min over strings is the correct ordering.

    KNOWN RESIDUAL (named, not papered over): a slot the reducer has drained
    to EMPTY on S3 (s_items == {}) makes `max()` raise on the empty set ->
    caught -> fail OPEN. That is deliberate, not a gap in the catch: an
    empty-S3-slot + non-empty-local slot is UNDISTINGUISHABLE from a
    legitimate fresh append into an empty slot, and refusing it would risk
    the very re-wedge this guard must not cause (guard-1562). The MEASURED
    g-306-527 carrier was a PARTIAL drain (S3 kept 50 entries, stale local
    held 2,853) -> S ⊆ L, extra non-empty, extra_oldest < s_newest ->
    refused here.

    Cost: two yaml.safe_load passes (multi-MB at cap) over bytes the LANE
    ALREADY READ (local_bytes for its md5, s3_bytes for s3_md5) — no extra
    I/O. Runs ONLY on the both-diverged single-writer session-file event —
    rare by design (a wedge is an incident, not a steady state) — and is
    bounded, never a loop over all files.
    """
    try:
        import yaml
        import hashlib as _hl

        def _key(item):
            blob = json.dumps(item, sort_keys=True, default=str,
                              ensure_ascii=True)
            return _hl.sha1(blob.encode("utf-8")).hexdigest()

        def _slot_map(doc, slot):
            if not isinstance(doc, dict):
                return None
            val = doc.get(slot)
            if not isinstance(val, list):
                return None
            return {_key(x): x for x in val if isinstance(x, dict)}

        local_doc = yaml.safe_load(local_bytes)
        s3_doc = yaml.safe_load(s3_bytes)
        for slot in _LOCAL_WINS_CAPTURE_SLOTS:
            s_items = _slot_map(s3_doc, slot)
            l_items = _slot_map(local_doc, slot)
            if s_items is None or l_items is None:
                continue                     # slot structurally absent -> OPEN
            s_keys = set(s_items)
            l_keys = set(l_items)
            if s_keys <= l_keys:
                extra = l_keys - s_keys
                if extra:
                    # s_items empty here -> max() raises -> caught -> OPEN
                    # (the named residual above; deliberate).
                    s_newest = max(x.get("_item_ts", "")
                                   for x in s_items.values())
                    extra_ts = [l_items[k].get("_item_ts", "") for k in extra]
                    extra_ts = [t for t in extra_ts if t]
                    if s_newest and extra_ts:
                        extra_oldest = min(extra_ts)
                        if extra_oldest < s_newest:
                            return "stale_resurrection"
            else:
                # S3 holds entries local lacks -> pushing local would DELETE
                # S3-side content. Neither side is a superset of the other:
                # the reconcile case, not the local-wins case.
                return "s3_unique_content"
    except Exception:  # noqa: BLE001 — unreadable/unparseable -> fail OPEN
        return None
    return None


# SURFACING THE REFUSAL: a refused file falls to the existing clobber-safe
# both-diverged skip below the lane, which appends it to stats["conflict_paths"]
# — the  machinery (_update_conflict_streaks / _post_conflict_alert)
# already tracks that streak, prints CONFLICT-PERSISTENT at 3 sweeps, and posts
# the board finding that routes to /reconcile-owncloud-conflicts at 10. A
# parallel post mechanism here would be a second alert path for the same wedge
# (implementation-discipline); the guard's contribution is the REFUSAL (the
# resurrection harm is blocked) plus a COUNTED, REASONED stderr line and the
# reason_suffix on the CONFLICT skip, so the wedge is diagnosable on sweep one
# instead of after the threshold.


def _local_wins_stale_probe(be, full, local_bytes):
    """Run the  content guard against S3 TRUTH for one admitted
    file. Fetches the S3 object with read_authoritative_bytes (g-115-1987/
    2179: the pure S3 read that never touches the local mirror — the lane
    cannot use read_bytes(force_fresh=True), which in the both-diverged
    state serves the LOCAL bytes, i.e. a local-against-local comparison that
    could never fire). FAIL-OPEN by contract: any fetch error (method absent
    on a backend, transport, absent object) or parse problem returns None —
    byte-for-byte the pre-g-306-534 admission. Returns None (admit) or the
    reason string (refuse): "stale_resurrection" | "s3_unique_content"."""
    try:
        s3_bytes = be.read_authoritative_bytes(full)
    except Exception:  # noqa: BLE001 — fail OPEN (admit as before)
        return None
    return _local_wins_stale_reason(local_bytes, s3_bytes)


def _own_carrier_stale_probe(be, full, local_bytes):
    """The LOCAL-WINS staleness guard for THIS session's own body-heartbeat
    carrier (g-375-80). It stands in for _local_wins_stale_probe, whose
    capture-slot test has nothing to read in a carrier.

    Returns None (admit) or the refusal reason. Push only a local copy whose
    `ts` is strictly NEWER than the store copy's. The carrier's writers stamp
    `ts` from this box's clock (heartbeat-tick.sh, and the birth carrier in
    team-state-in-flight.sh), while orphan_carrier_repair.py and body-manifest's
    orphan reconcile change `body_state` and keep `ts` by design. So an equal
    `ts` with different bytes is a store-side repair: it is refused, and the
    session's next tick, which restamps `ts`, publishes over it. A session that
    no longer ticks leaves the repair standing.

    The local side fails CLOSED ("carrier_local_unreadable"): never publish a
    carrier this box cannot read. The store side fails OPEN: a store copy that
    cannot be read or parsed is no evidence of a newer one, and the PUT that
    follows stays fenced on the version just HEADed. A `ts` without an offset is
    read as UTC, the framework's timestamp posture."""
    from datetime import datetime, timezone

    def _ts(raw):
        stamp = datetime.fromisoformat(
            str(json.loads(raw)["ts"]).replace("Z", "+00:00"))
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)

    try:
        local_ts = _ts(local_bytes)
    except Exception:  # noqa: BLE001 — unreadable local carrier: fail CLOSED
        return "carrier_local_unreadable"
    try:
        store_ts = _ts(be.read_authoritative_bytes(full))
    except Exception:  # noqa: BLE001 — unreadable store copy: fail OPEN
        return None
    return None if local_ts > store_ts else "carrier_not_newer"


# --- manifest (machine-local mtime cache to skip unchanged files) ----------
def _runtime_dir() -> Path:
    rd = os.environ.get("RUNTIME_DIR")
    if rd:
        return Path(rd)
    return Path(__file__).resolve().parents[2] / "mind_api" / "state"


def _manifest_path() -> Path:
    return _runtime_dir() / "owncloud-sync-manifest.json"


# The manifest is that base file plus an append-only journal beside it. The
# manifest a reader sees is the base, then each journal line in order:
# {"k": rel, "v": entry} sets an entry and {"k": rel, "v": null} removes it. A
# writer that changes a few entries appends them instead of re-dumping the base.
# Measured 2026-11-23 on the busiest box: the whole-file save ran 0.4 to 0.6
# times a second, each a 30 MB dump and fsync of 154,569 entries (11 to 19 MB/s
# onto the disk the object store shares), and a world goal write paid it twice
# inside the fleet lock (its refresh stamp and its put stamp). The journal folds
# into the base once it passes _JOURNAL_FOLD_BYTES.
#
# Each line also carries "b", the identity of the base it was appended over, and
# a reader applies only the lines whose "b" is the base it read. Any rewrite of
# the base (a fold, a wholesale save, or a writer from before the journal, which
# rewrites the base and never reads the journal) so retires every earlier line:
# a line can never replay over a base newer than it. Measured 2026-11-23 on one
# box: edit hooks on the journal code appended 23 lines while the daemon, still on
# the old code, rewrote the base under them; a rollout opens the same window on
# every box between its pull and its daemon's restart.
_JOURNAL_FOLD_BYTES = 2 * 1024 * 1024
_FOLD_RETRY_AFTER_S = 600
_FOLD_FAILED_AT = 0.0


def _journal_path() -> Path:
    return _runtime_dir() / "owncloud-sync-manifest.journal"


def _file_ident(p: Path):
    """(dev, inode, size, mtime_ns) of `p`, or None when it is absent."""
    try:
        st = p.stat()
    except FileNotFoundError:
        return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _base_tag(ident):
    """The journal's "b" for a base of identity `ident` (_file_ident): a JSON list."""
    return None if ident is None else list(ident)


def _apply_journal(m: dict, text: str, strict: bool, base) -> None:
    """Apply to `m`, in order, the journal lines of `text` appended over the base
    whose tag (_base_tag) is `base`; a line with another "b", or none, belongs to
    a base since replaced and is skipped. A last line with no newline is an
    append cut short by a crash and is skipped. Any other line that is not a
    {"k": str, "v": object or null} record raises ValueError when `strict` and
    is skipped otherwise."""
    lines = text.split("\n")
    lines.pop()  # "" after the final newline, else the cut-short tail
    for n, line in enumerate(lines, 1):
        if not line:
            continue
        try:
            rec = json.loads(line)
            k, v = rec["k"], rec["v"]
            if not isinstance(k, str) or not (v is None or isinstance(v, dict)):
                raise ValueError("not a {k, v} record")
        except (ValueError, KeyError, TypeError) as e:
            if strict:
                raise ValueError(f"journal {_journal_path()} line {n}: {e}") from None
            continue
        if "b" not in rec or rec["b"] != base:
            continue
        if v is None:
            m.pop(k, None)
        else:
            m[k] = v


def _read_manifest_files(strict: bool) -> dict:
    """The base plus the journal, read whole from the files (_read_manifest_whole)."""
    return _read_manifest_whole(strict)[0]


def _read_manifest_whole(strict: bool):
    """(manifest, journal bytes it holds): the base plus the journal, read
    without the lock. The bytes end at the journal's last line end, where
    _apply_journal stops too. Raises what the reads and json.loads raise
    (FileNotFoundError never: an absent file is empty).

    The base's identity is taken before both reads and compared after them: a
    base replaced in between means the read starts again, and otherwise only the
    journal lines appended over that identity apply. A journal read before a
    fold's swap holds only lines over the replaced base, which the new base
    already holds and which no longer apply."""
    p, j = _manifest_path(), _journal_path()
    for _ in range(4):
        before = _file_ident(p)
        try:
            raw = j.read_bytes()
        except FileNotFoundError:
            raw = b""
        try:
            text = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = None
        if _file_ident(p) != before:
            continue
        m = {} if text is None else json.loads(text)
        if not isinstance(m, dict):
            raise ValueError(f"top level is {type(m).__name__}, not an object")
        _apply_journal(m, raw.decode("utf-8"), strict, _base_tag(before))
        return m, raw[:raw.rfind(b"\n") + 1]
    raise OSError(f"manifest {p} was replaced during four reads in a row")


def _load_manifest() -> dict:
    try:
        return _read_manifest_files(strict=False)
    except (ValueError, OSError):
        return {}


def _write_runtime_file(p: Path, text: str) -> None:
    """Atomically replace the machine-local runtime file `p` with `text`.

    The one tmp+rename dance for this module's mind_api/state files (manifest,
    conflict streaks, pull errors). A unique mkstemp sibling per writer, so
    concurrent writers never share a temp; fsync before the rename (guard-1179);
    then the publish through storage_backend.replace_with_retry, the single
    retry policy (guard-472) for the PermissionError that os.replace raises on
    Windows while any reader holds the target open (g-115-7257). Raises OSError
    when the directory cannot be made or the retries run out, and never leaves
    the temp behind.
    """
    from storage_backend import replace_with_retry
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(p.parent), prefix=f".{p.name}.",
                                    suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        outcome = replace_with_retry(tmp_name, p, retry_on=(PermissionError,))
        if not outcome.ok:
            raise outcome.last_err
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _save_manifest(m: dict) -> None:
    # Atomic write via _write_runtime_file, so a concurrent _load_manifest()
    # never reads a TRUNCATED file (pattern per the `atomic-primitives` tree
    # node). WHOLESALE: the base becomes `m`, which retires every journal line,
    # so it erases every entry another writer saved since `m` was read. So it is
    # correct only inside _manifest_lock(), with `m` read in the same hold. The
    # writers that change entries append them (_append_manifest_changes); a
    # writer that loads the manifest at its start and saves at its end goes
    # through _commit_manifest ().
    p = _manifest_path()
    try:
        _write_runtime_file(p, json.dumps(m))
    except OSError as e:
        _note_manifest_save_lost()
        _sync_print(f"[sync] WARN: could not persist manifest {p}: {e}",
              file=sys.stderr)
        return
    ji = _file_ident(_journal_path())
    if ji is None or ji[2] == 0:
        return  # no retired lines to clear
    try:
        _write_runtime_file(_journal_path(), "")
    except OSError as e:
        _sync_print(f"[sync] WARN: manifest journal {_journal_path()} not emptied "
                    f"({e}); its lines were over the old base and no longer apply",
                    file=sys.stderr)


def _append_manifest_changes(changes: dict) -> None:
    """Append `changes` (rel -> entry, or None to remove the entry) to the
    journal and fsync it, then fold the journal into the base once it passes
    _JOURNAL_FOLD_BYTES. Only inside _manifest_lock(), like _save_manifest: the
    lock orders the lines and keeps a fold from running between them. Raises
    OSError when the append fails; a fold that fails is retried later."""
    if not changes:
        return
    j = _journal_path()
    j.parent.mkdir(parents=True, exist_ok=True)
    b = _base_tag(_file_ident(_manifest_path()))
    data = "".join(json.dumps({"k": k, "v": v, "b": b}) + "\n"
                   for k, v in changes.items()).encode("utf-8")
    with open(j, "a+b") as f:
        size = f.seek(0, os.SEEK_END)
        if size:
            f.seek(size - 1)
            if f.read(1) != b"\n":  # an append cut short by a crash: drop that line
                start = max(0, size - 65536)
                f.seek(start)
                cut = f.read().rfind(b"\n")
                if cut >= 0 or start == 0:
                    f.truncate(start + cut + 1)
                else:  # no line end in 64 KB: leave it for the strict read to refuse
                    data = b"\n" + data
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
        size = f.tell()
    if size >= _JOURNAL_FOLD_BYTES:
        _fold_manifest_journal()


def _fold_manifest_journal() -> None:
    """Fold the journal into the base, inside _manifest_lock(): write the whole
    manifest as the new base, then swap in an empty journal. A crash between the
    two leaves lines over the replaced base, which the new base holds and which no
    longer apply. A failure leaves both files as they are, and the fold waits
    _FOLD_RETRY_AFTER_S."""
    global _FOLD_FAILED_AT
    if time.time() - _FOLD_FAILED_AT < _FOLD_RETRY_AFTER_S:
        return
    try:
        m = _read_manifest_files(strict=True)  # the files, never the memo: this rewrites the base
        _write_runtime_file(_manifest_path(), json.dumps(m))
        _write_runtime_file(_journal_path(), "")
    except (OSError, ValueError) as e:
        _FOLD_FAILED_AT = time.time()
        _sync_print(f"[sync] WARN: manifest journal {_journal_path()} not folded "
                    f"({e}); next try in {_FOLD_RETRY_AFTER_S} s", file=sys.stderr)


# : who writes the manifest, and so what the lock has to cover. In
# the daemon: the periodic sweep thread (sweep, pull_sweep,
# materialize_firmware), the flush, pull-continuity and sync-file endpoints, and
# OwnCloudBackend._stamp_manifest_baseline after every put and refresh. Outside
# it: owncloud_sync.py runs (--file from the edit hook when the daemon is down,
# --pull from init-world/init-meta) and any other process that writes through
# the backend. A thread lock covers only the first group (rb-7496), so the lock
# is a file beside the manifest. It goes through LocalBackend because the
# manifest is machine-local; the own-cloud backend would send the lock to the
# remote lock table (rb-9975). The thread lock in front spares same-process
# waiters the file lock's 0.1 s poll. Stale-break must outlast the longest real
# hold, which replace_with_retry can stretch to ~17 s on Windows while a reader
# has the file open. And the wait must outlast the stale age (): only
# a waiter breaks a stale lock, so under the old 30 s wait every writer that met
# an orphaned lock in its first 30 s gave up and lost its stamp. Measured on
# desktop-host at 2026-10-22T01:32Z: a daemon restart force-killed the
# holder, the next stamp timed out, and a later waiter broke the lock at 60.1 s.
# The longest wait is now about one stale age, inside a daemon request whose
# client allows 90 s (RT_CURL_TIMEOUT).
_MANIFEST_LOCK_STALE_S = 60
_MANIFEST_LOCK_TIMEOUT_S = _MANIFEST_LOCK_STALE_S + 15
_MANIFEST_THREAD_LOCK = threading.Lock()
# The conflict-streaks file needs the same lock (): the flush
# endpoint's sweep runs beside the periodic sweep thread, unserialized, and a
# CLI sweep runs in another process.
_STREAKS_THREAD_LOCK = threading.Lock()

# Fail-open manifest saves (): a lock timeout, an unreadable or
# unparseable manifest, or a failed write loses the writer's baseline stamps
# with one WARN, and a stamp lost before the file's next write wedges that file
# (guard-7421). Counted per process; sweep() reports and resets the count as
# stats["manifest_saves_lost"], so the daemon's sweep summary shows it.
_MANIFEST_SAVES_LOST = 0
_MANIFEST_SAVES_LOST_LOCK = threading.Lock()


def _note_manifest_save_lost() -> None:
    global _MANIFEST_SAVES_LOST
    with _MANIFEST_SAVES_LOST_LOCK:
        _MANIFEST_SAVES_LOST += 1


def _take_manifest_saves_lost() -> int:
    global _MANIFEST_SAVES_LOST
    with _MANIFEST_SAVES_LOST_LOCK:
        n, _MANIFEST_SAVES_LOST = _MANIFEST_SAVES_LOST, 0
    return n


@contextlib.contextmanager
def _runtime_file_lock(path: Path, thread_lock):
    """Hold the machine-local runtime file `path` for one read-modify-write.
    Never hold it across a network call: every writer, in every process on the
    box, waits on it."""
    from storage_backend import LocalBackend
    lock_path = path.with_suffix(".lock")  # never the file (guard-1357)
    lb = LocalBackend()
    with thread_lock:
        lb.acquire_lock(lock_path, timeout=_MANIFEST_LOCK_TIMEOUT_S,
                        stale_seconds=_MANIFEST_LOCK_STALE_S)
        try:
            yield
        finally:
            lb.release_lock(lock_path)


def _manifest_lock():
    """Hold the manifest for one read-modify-write (_runtime_file_lock)."""
    return _runtime_file_lock(_manifest_path(), _MANIFEST_THREAD_LOCK)


def _load_manifest_strict() -> dict:
    """The manifest for a read-modify-write or a baseline decision: {} only when
    the file is absent. An unreadable file raises OSError, and an unparseable
    one, or one whose top level is not an object, ValueError, where
    _load_manifest returns {}: a save built on a falsely-empty read would drop
    every baseline on the box, and a decision built on one treats every file as
    having no baseline (g-115-13068). The journal is read too, and a bad line
    in it raises ValueError like a bad base.

    The dict is the caller's own; its entries are the memo's (_manifest_memo)
    and read-only: a changed entry is a new dict put under its key."""
    return dict(_manifest_memo()[1])


# , : one parse of the manifest per process, shared by every
# reader of it. At 348,000 entries (68 MB) a whole read costs 0.6 s of CPU, and
# each pass, commit, edit-hook push and tail pull made its own: a fifth of all the
# CPU the daemons of 24 boxes used (measured 2026-12-28). Every write replaces the
# base or appends to the journal, so any writer, in any process, moves an identity
# and the next reader follows it. Nothing here writes: a fold rebuilds the base
# from the files (_fold_manifest_journal), so a memo can never reach the disk whole.
_MANIFEST_PEEK = None  # (identity, parsed manifest, journal bytes in it), never changed in place
_MANIFEST_PEEK_LOCK = threading.Lock()  # one thread parses while the others wait; nothing else is taken under it


def _peek_ident():
    """What the memo is keyed on: (manifest path, base identity, journal identity)."""
    return (str(_manifest_path()), _file_ident(_manifest_path()), _file_ident(_journal_path()))


def _manifest_memo():
    """The manifest as a strict read sees it now, as a _MANIFEST_PEEK value.
    Raises what _read_manifest_whole raises, and then leaves the memo as it was.

    The identities are taken BEFORE the read: a save between the two leaves newer
    content under an older identity, which the next reader follows or reads again;
    the reverse order could keep older content under a newer identity and serve it
    as current."""
    global _MANIFEST_PEEK
    cached = _MANIFEST_PEEK
    if cached is None or cached[0] != _peek_ident():
        with _MANIFEST_PEEK_LOCK:
            ident = _peek_ident()
            cached = _MANIFEST_PEEK
            if cached is None or cached[0] != ident:
                cached = _follow_journal(cached, ident) or (ident, *_read_manifest_whole(strict=True))
                _MANIFEST_PEEK = cached
    return cached


def _follow_journal(cached, ident):
    """`cached` carried to the files' identity `ident` by the journal lines
    appended since, this process's own (g-378-13964) or another's; None when only
    a whole read can answer.

    Exact by the two facts it checks: the base is the file `cached` was built
    over, still so after the journal is read (a fold replaces the base before it
    empties the journal), and the journal still begins with every byte already
    applied. So `cached` plus the lines after those bytes is what a whole read
    returns. A line the strict reader refuses answers None too: the whole read
    raises, and names the line."""
    if cached is None or cached[0][:2] != ident[:2] or ident[2] is None:
        return None
    seen = cached[2]
    try:
        raw = _journal_path().read_bytes()
        if not raw.startswith(seen) or _file_ident(_manifest_path()) != ident[1]:
            return None
        raw = raw[:raw.rfind(b"\n") + 1]
        m = dict(cached[1])  # a copy: another thread may be reading the one it has
        _apply_journal(m, raw[len(seen):].decode("utf-8"), True, _base_tag(ident[1]))
    except (OSError, ValueError):  # UnicodeDecodeError is a ValueError
        return None
    return (ident, m, raw)


def _manifest_peek(rel):
    """The manifest entry for `rel` (None when absent), read-only: a copy of a
    dict entry, so a caller cannot edit the memo. Raises what _manifest_memo
    raises, and FileNotFoundError when the manifest is absent, so the caller can
    tell "unknown" from "no entry"."""
    ident, m, _ = _manifest_memo()
    if ident[1] is None and ident[2] is None:
        raise FileNotFoundError(f"no sync manifest at {ident[0]}")
    entry = m.get(rel)
    return dict(entry) if isinstance(entry, dict) else entry


def _merge_manifest_changes(cur: dict, base: dict, new: dict) -> dict:
    """`cur` (the manifest on disk now) with one writer's changes applied. The
    writer loaded `base` and holds `new`; the keys where they differ are its
    upserts and removals, and every other key keeps what is on disk.

    A key that ALSO changed on disk since `base` was written by two writers.
    The newer local state wins: ours only when both entries carry an mtime and
    ours is later, otherwise theirs. Each entry's mtime is the file's mtime when
    its writer read it (a stamp stats the bytes it just wrote; the sweep stats
    before it decides), so a later mtime describes a later state of the same
    file. An absent key counts as a change, so another writer's removal (the
    continuity adopt drop) beats an older entry of ours, and our removal never
    erases an entry someone rewrote after we loaded."""
    out = dict(cur)
    for k, v in new.items():
        old = base.get(k)
        if v == old:
            continue
        theirs = cur.get(k)
        ours_t = v.get("mtime") if isinstance(v, dict) else None
        theirs_t = theirs.get("mtime") if isinstance(theirs, dict) else None
        if theirs == old or (isinstance(ours_t, int) and isinstance(theirs_t, int)
                             and ours_t > theirs_t):
            out[k] = v
    for k in base.keys() - new.keys():
        if cur.get(k) == base[k]:
            out.pop(k, None)
    return out


def _commit_manifest(new: dict, base: dict) -> None:
    """Save a bulk writer's manifest changes without erasing anyone else's
    (g-115-10677). `base` is the manifest as the writer loaded it, `new` its
    working copy; under the lock this re-reads the file and applies only the
    difference (_merge_manifest_changes).

    Until this existed every bulk writer saved its whole copy, so a baseline
    stamped while a sweep walked was put back to the value the sweep had read,
    and one more edit wedged the file (bravo, 2026-09-23). Fail-open
    like _save_manifest: a lock timeout or unreadable file loses this pass's
    entries, which the next pass re-derives, never the entries on disk. An
    unparseable file is left as it is for repair (g-115-13068): rewriting it
    from this pass's copy dropped every baseline the pass had not loaded, and
    all of them when the pass had read the bad file as empty. Each loss is
    counted (_note_manifest_save_lost)."""
    # A pass that changed no entry has nothing to merge, and a merge that
    # leaves the file as it is has nothing to write: each such save re-parsed,
    # re-dumped and fsynced the whole manifest for no change (measured
    # 2026-11-23 on an idle daemon: 153,496 entries, 30 MB, 0 changed per
    # rewrite; ).
    if new == base:
        return
    try:
        with _manifest_lock():
            cur = _load_manifest_strict()
            merged = _merge_manifest_changes(cur, base, new)
            # merged differs from cur only at the keys this pass changed
            changed = {k for k, v in new.items() if base.get(k) != v}
            changed.update(base.keys() - new.keys())
            delta = {k: merged.get(k) for k in changed if merged.get(k) != cur.get(k)}
            if delta:
                _append_manifest_changes(delta)
    except ValueError as e:
        _note_manifest_save_lost()
        _sync_print(f"[sync] WARN: manifest {_manifest_path()} is unparseable "
                    f"({e}); left in place for repair, this pass's entries not "
                    "saved (g-115-13068)", file=sys.stderr)
    except OSError as e:  # TimeoutError is an OSError
        _note_manifest_save_lost()
        _sync_print(f"[sync] WARN: manifest not saved this pass ({e}); the next "
                    "pass re-derives these entries", file=sys.stderr)


def _load_pass_manifest(stats: dict, who: str):
    """The manifest a bulk pass decides from and saves through _commit_manifest:
    {} when the file is absent, None when it cannot be read or parsed, and then
    the caller makes no decision this pass (g-115-13068).

    Read leniently, an unparseable file came back {} and every file looked as if
    it had no baseline. Under own-cloud the no-baseline lane pulls the store copy
    over a local that differs, unpushed edits included, and the pass's save then
    rewrote the manifest with only its own entries. The file stays as it is, and
    the refusal is an error in the pass's stats, so the summary shows it every
    pass until someone repairs it. To repair, let the edit hook's sync-file path
    push the local edits first (it still pushes), then move the file and its
    journal (owncloud-sync-manifest.journal) aside: the next pass rebuilds the
    baselines, pulling the store copy over any local file that still differs."""
    try:
        return _load_manifest_strict()
    except (OSError, ValueError) as e:  # UnicodeDecodeError is a ValueError
        _record_error(stats, _manifest_path(), e, phase="manifest-load")
        _sync_print(f"[sync] WARN: {who} made no baseline decisions: sync "
                    f"manifest {_manifest_path()} cannot be read ({e}); left in "
                    "place for repair (g-115-13068)", file=sys.stderr)
        return None


# --- multi-machine ownership + freshness (H4 — machine-2 gate) -------------
# OWNERSHIP_STALE_SECONDS (lodestar §9 / guard-594): a RUNNING claim whose
# heartbeat_at is older than this is a CRASHED peer, not a live owner — so the
# sweep stops deferring to its (now-stale) S3 state and the peer-side reclaim
# (reclaim_if_stale, §5) can flip it to IDLE. Calibrated 2026-07-07 (bravo
# dual-runner incident): the original 900s (15 min) design placeholder was
# SHORTER than a normal deep iteration's tick gap (the heartbeat advances once
# per loop iteration; deep LLM work runs 30-45+ min between ticks — see
# runner_heartbeat.stale_minutes in core/config/aspirations.yaml), so a /start
# on a peer machine stale-broke a LIVE runner's claim mid-iteration. The value
# MUST exceed the local stale_minutes (60 min); 3900 = 60 + 5 min margin.
# SSOT is owncloud_backend.DEFAULT_RUNNER_STALE_SECONDS — _owned_agents falls
# back to the live backend's runner_stale_seconds so the sync-ownership filter
# and the lock-break can never disagree; this module constant is only the
# last-resort default for stub backends lacking the attribute. Env override
# read at call-time so calibration needs no process restart.
_OWNERSHIP_STALE_SECONDS_DEFAULT = 3900


def _owned_claims(be=None):
    """Resolve the agent dirs THIS machine owns for the sweep, from the LIVE DDB
    runner claims — the SAME single-runner claims the cross-machine lock uses
    (lodestar dynamic-ownership design §3). STORAGE_BACKEND is the ONLY signal;
    there is no OWNERSHIP_MODE flag and no MACHINE_OWNED_AGENTS env list.

    THE ONE IMPLEMENTATION of the ownership rule; `_owned_agents_with_provenance`
    and `_owned_agents` are projections of it (communication-clarity rule 5), so
    the ownership set and the tenure map below can never be read from two
    different claim reads that disagree.

    Returns a 3-tuple `(owned, provenance, holder_since_by_agent)`:
      owned — None  — local backend → single machine, own ALL agents (no sync
              contention; the periodic sweep pushes every agent dir).
            — set   — own-cloud → the agent names this machine currently holds a
              fresh RUNNING claim for. May be EMPTY (own none this sweep → no
              agent dir is pushed, but world/ and meta/ still sync).
      holder_since_by_agent — {agent: epoch-seconds} for the OWNED agents only,
              carrying when THIS machine became the continuous holder (g-306-379).
              0 / absent = UNKNOWN (legacy row) and every consumer fails OPEN on
              it. Empty dict on the local-backend and conservative-degrade paths,
              which is the same fail-open value — correct, because those paths
              own nothing or own all, and in neither case is there an interim
              peer holder to defend against.

    FAIL-SAFE: on ANY DDB / resolution error, OR when this machine's identity is
    unknown, return the EMPTY set (own none) — NEVER own-all. A machine that
    cannot prove it holds the live claim must not push a peer's cached agent dir
    over the peer's newer S3 bytes (the world/ + meta/ baseline defenses in
    _sync_one still guard the shared trees). This replaces the pre-cutover
    fallback to a static MACHINE_OWNED_AGENTS list, which silently degraded to
    own-all whenever that (now-removed) env var was unset — the exact clobber
    hole this empty-set fallback closes. The `be` parameter is accepted for
    call-site compatibility and is unused — ownership now derives from the live
    claim table, not a local runner-token scan."""
    # : decide own-cloud the way get_backend() will (rb-8262). A bare
    # CLI process (a worker's select-walk, experience-reconcile, the WM
    # contamination check) starts with STORAGE_BACKEND unset on a box whose
    # .env.local or environment registry declares own-cloud. The raw read then
    # answered 'local-backend', own ALL, while the daemon's no_claim fence,
    # which those callers exist to agree with, refused their writes. A value
    # that is set (the guard-955 STORAGE_BACKEND=local pin, any override) is
    # used as given: only an unset one is resolved, and the bootstrap only
    # setdefaults. It is a no-op under pytest, so tests keep the unset=local
    # reading unless they stub it.
    kind = os.environ.get("STORAGE_BACKEND", "").strip().lower()
    if not kind:
        try:
            from storage_backend import _bootstrap_env_defaults
            _bootstrap_env_defaults()
        except Exception:  # noqa: BLE001 - unresolvable: read it as before
            pass
        kind = os.environ.get("STORAGE_BACKEND", "local").strip().lower()
    if kind != "own-cloud":
        return None, "local-backend", {}
    # : the diagnosable permission-gap type. Safe to import here — own-cloud
    # mode is confirmed above, so owncloud_backend is importable (get_backend below
    # depends on it, so this import cannot fail where get_backend would succeed).
    from owncloud_backend import OwnCloudPermissionError
    try:
        from storage_backend import get_backend
        be_dyn = get_backend()
        # be_dyn.machine_id is the value acquire_runner stamped onto the claim
        # (SSOT), so the resolver's 'me' matches the claim's machine_id exactly.
        me = getattr(be_dyn, "machine_id", None)
        if not me or me == "unknown":
            return set(), "unknown-machine", {}  # cannot identify this machine → own none (safe)
        claims = be_dyn.list_runner_claims()
    except OwnCloudPermissionError:
        # : a PERSISTENT IAM/permission gap (e.g. the daemon's creds lack
        # dynamodb:Scan on the sessions table) is NOT a transient error. Conservative-
        # degrading to set() here is exactly what hid the gap for days in the
        # 2026-07-04 fleet-wedge (): list_runner_claims' AccessDenied looked
        # identical to "owns no agent dirs", so the fleet silently synced nothing.
        # Re-raise so the sweep fails LOUD (propagates out of sweep(), which does not
        # catch at line 654) and the gap surfaces for remediation. The transient path
        # below is unchanged — a real DDB blip still conservative-degrades, never
        # clobbering a peer (test_ownership_ddb_failure_owns_none).
        raise
    except Exception as exc:
        _sync_print(f"[sync] live runner-claim read failed "
              f"({type(exc).__name__}: {exc}); owning NO agent dirs this sweep "
              "(conservative — never own-all, never clobber a peer).",
              file=sys.stderr)
        return set(), "transient-error", {}
    # Staleness threshold: env override (call-time, guard-594 calibration) ->
    # the live backend's runner_stale_seconds (SSOT — the SAME value
    # reclaim_if_stale enforces for the lock-break, parsed from the same env
    # in from_env) -> module default for stub backends lacking the attribute.
    # Before 2026-07-07 this function read the env with its OWN 900 default
    # while the lock-break ignored the env entirely — the two consumers could
    # (and did) disagree on what "stale" means.
    _fallback = getattr(be_dyn, "runner_stale_seconds",
                        _OWNERSHIP_STALE_SECONDS_DEFAULT)
    try:
        stale = int(os.environ.get("OWNERSHIP_STALE_SECONDS", _fallback))
    except (TypeError, ValueError):
        stale = _fallback
    now = time.time()
    mine = [c for c in claims
            if c.machine_id == me
            and c.agent_state == "RUNNING"
            and (now - c.heartbeat_at) < stale]
    # holder_since is read from the SAME claim list as the owned set, so the two
    # can never disagree about who holds what (). getattr keeps a stub
    # backend whose RunnerClaim predates the field working — it degrades to 0,
    # i.e. fail OPEN, which is this feature's designed unknown value.
    return ({c.agent for c in mine}, "live-claims",
            {c.agent: int(getattr(c, "holder_since", 0) or 0) for c in mine})


def _owned_agents_with_provenance(be=None):
    """`(owned, provenance)` projection of :func:`_owned_claims` — the
    long-standing 2-tuple contract its callers use. Kept as a thin delegate so
    there is exactly ONE implementation of the ownership rule."""
    owned, provenance, _holder_since = _owned_claims(be=be)
    return owned, provenance


def _holder_since_map(be=None):
    """{agent: holder_since} for the agents this box owns ().

    A projection of :func:`_owned_claims`, so the tenure values are produced by
    the SAME resolution rule as the ownership set and cannot drift from it.

    Two reads per sweep instead of one is deliberate — preserving the
    `_owned_agents` seam matters more, and the failure direction is safe: if the
    claim moves BETWEEN the two reads, this read is the newer one, so
    holder_since is LATER, more files fall before it, and the extra refusals land
    on the conservative both-diverged skip. Disagreement can only make the gate
    stricter, never admit a clobber.

    Fails OPEN to {} on any error. The loud-on-permission-gap contract is not
    weakened by that: `_owned_agents` above already ran the same resolution this
    sweep and re-raised OwnCloudPermissionError if it applied, so reaching here
    means that path was already clear."""
    try:
        _owned, _prov, holder_since = _owned_claims(be=be)
        return holder_since or {}
    except Exception:  # noqa: BLE001 — advisory input; never fail a sweep on it
        return {}


def _owned_agents(be=None):
    """Ownership set ONLY — the long-standing contract every sweep call site
    uses (None = local backend/own-all, set = owned agents this sweep).

    Thin delegate over _owned_agents_with_provenance so there is exactly ONE
    implementation of the ownership rule (communication-clarity rule 5). Callers
    that must DISTINGUISH a legitimately-empty set from the conservative
    empty-set fail-safe call the provenance form directly — see g-115-8028: a
    `no_claim` verdict ("retry can NEVER succeed from this box") is only honest
    on provenance == "live-claims"; on "transient-error" the box may well own
    the dir and simply failed to read the claim table, so that case must keep
    the ordinary write_conflict rather than assert a structural impossibility.
    Note OwnCloudPermissionError still propagates through both forms (g-328-20)
    — a persistent IAM gap must fail LOUD, never degrade to "owns nothing"."""
    result, _provenance = _owned_agents_with_provenance(be=be)
    return result


def _multi_machine() -> bool:
    """True when this process shares the env with peer machines. The own-cloud
    backend IS the signal (_owned_agents returns a set, not None); MACHINE_MULTI=1
    forces it on for local-backend testing. Enables the conservative
    no-baseline stale-skip in _sync_one (cannot prove local authority => do not
    risk clobbering a peer)."""
    if os.environ.get("MACHINE_MULTI", "").strip().lower() in (
            "1", "true", "yes"):
        return True
    return _owned_agents() is not None


def _manifest_entry(v):
    """(mtime_ns, md5) from a manifest value, tolerant of the legacy int form
    (pre-H4 manifests stored just the mtime; treat md5 as absent => no
    baseline)."""
    if isinstance(v, dict):
        return v.get("mtime"), v.get("md5")
    if isinstance(v, int):
        return v, None
    return None, None


def _manifest_etag(v):
    """Last-seen S3 ETag recorded with a manifest baseline (), or None
    for the legacy {mtime, md5} shape. `md5` stays the PLAINTEXT md5 (compared
    against local bytes to detect unpushed writes); for a transport-ENCODED
    object the ETag digests the compressed bytes and cannot equal that md5, so
    "S3 unchanged since the last reconcile" needs the ETag itself."""
    if isinstance(v, dict):
        e = v.get("etag")
        return e.strip('"') if isinstance(e, str) and e else None
    return None


# --- backend wiring --------------------------------------------------------
def _env_local_declares_owncloud():
    """True iff <PROJECT_ROOT>/.env.local sets STORAGE_BACKEND=own-cloud.

    A deliberate string scan rather than a dotenv parse: this decides only
    whether to REFUSE a silent no-op, so every failure mode (missing file,
    unreadable, odd quoting) degrades to False — i.e. to the pre-existing
    behaviour. Never let this helper be the reason a push path breaks.
    """
    try:
        p = Path(__file__).resolve().parents[2] / ".env.local"
        if not p.is_file():
            return False
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == "STORAGE_BACKEND":
                return v.strip().strip('"').strip("'").lower() == "own-cloud"
    except Exception:
        return False
    return False


def _require_owncloud_backend():
    kind = os.environ.get("STORAGE_BACKEND", "local").strip().lower()
    if kind != "own-cloud":
        _sync_print(f"[sync] backend is {kind!r}, not 'own-cloud' — nothing to mirror "
              "to S3 (the local files ARE the store under the local backend). "
              "No-op.", file=sys.stderr)
        return None
    from storage_backend import get_backend
    be = get_backend()
    if not hasattr(be, "mirror_put"):
        _sync_print("[sync] ERROR: backend has no mirror_put — wrong backend or stale "
              "owncloud_backend.py.", file=sys.stderr)
        sys.exit(2)
    return be


def _etag_matches(etag: str, local_md5: str) -> bool:
    """ETag == md5 only for single-part PUTs. A multipart ETag ('...-N') cannot
    be compared, so report mismatch (forces a PUT — safe, just not optimal)."""
    e = (etag or "").strip('"')
    if "-" in e:
        return False
    return e == local_md5


def _etag_is_multipart(etag: str) -> bool:
    """A multipart ETag ('<hex>-N') is not an md5 of the object, so it cannot be
    compared to a content md5. The baseline classifier must treat such an object
    as UNCOMPARABLE rather than 'differs from baseline' — otherwise a file whose
    S3 ETag merely became multipart (e.g. a server-side copy or replication, bytes
    unchanged) is misread as a STALE cache or a CONFLICT, silently dropping a
    genuine local write. Our own PUTs are always single-part (put_object), so this
    only fires on an externally-introduced multipart ETag."""
    return "-" in (etag or "").strip('"')


def _content_matches(st, local_md5: str) -> bool:
    """Is the S3 object at `st` (a backend FileStat) byte-identical, AS
    PLAINTEXT, to local content with md5 `local_md5`? (g-358-11)

    A transport-ENCODED object's ETag digests the compressed bytes, so the
    classic `_etag_matches(st.version, md5)` can never be true for it; the
    encoding writer records the plaintext md5 in object metadata and the
    backend surfaces it as `FileStat.plain_md5`. Prefer that when present;
    plain objects (plain_md5 None) keep the exact pre-codec ETag rule. Test
    fakes that build their own stat objects need no `plain_md5` attribute."""
    from _owncloud_codec import content_matches
    return content_matches(getattr(st, "version", None),
                           getattr(st, "plain_md5", None), local_md5)


def _etag_equal(a, b) -> bool:
    """Quote-insensitive ETag equality (LIST, HEAD and PUT responses differ in
    quoting); False when either side is missing."""
    if not a or not b:
        return False
    return str(a).strip('"') == str(b).strip('"')


_MERGE_NA = object()  # sentinel: store not merge-registered -> caller's default action


def _sync_print(msg, *, file=None):
    """Emit a ``[sync]`` log line prefixed with a naive-UTC ISO timestamp.

    g-115-2815 / g-115-2797: the un-timestamped ``[sync]`` lines made the
    2026-07-20 forensics unable to reconstruct arrival/sweep timing —
    "when did this conflict-skip actually fire?" was unanswerable. Every
    ``[sync]`` line now carries a timestamp. TZ is UTC fleet-wide
    (g-115-2546), so ``time.strftime`` yields a comparable naive-UTC stamp on
    every box. The stream is resolved at CALL time (not bound at def time) so
    pytest ``capsys`` capture still sees the output."""
    stream = file if file is not None else sys.stdout
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}", file=stream)


def _try_merge_put(be, full: Path, local_bytes: bytes, stats: dict, *,
                   counter: str):
    """Union-merge push via the store's registered commutative handler
    (g-115-2297). The sync sweep's whole-object ``mirror_put`` is a CLOBBER
    for append-only logs whenever S3 holds records local lacks — the If-Match
    fence passes because it fences on the just-observed CURRENT etag. For a
    merge-REGISTERED store (coordination_merge._HANDLERS), push the UNION
    instead: no side's records are ever dropped, and both S3 and local
    converge to the merged bytes.

    Returns:
      _MERGE_NA -> store not merge-registered (or backend lacks merge_put):
                   caller falls through to its pre-existing default action.
      md5 str   -> merged + pushed; record as the new baseline.
      None      -> merge attempted but failed: counted as an error; treat as
                   this sweep's skip, the next sweep retries.
    """
    merge_put = getattr(be, "merge_put", None)
    if merge_put is None:
        stats["merge_na_no_merge_put"] = stats.get("merge_na_no_merge_put", 0) + 1
        stats["last_merge_na_reason"] = "backend-lacks-merge_put"
        return _MERGE_NA
    try:
        from owncloud_backend import _coordination_merge_handler
        if _coordination_merge_handler(full) is None:
            stats["merge_na_unregistered"] = \
                stats.get("merge_na_unregistered", 0) + 1
            stats["last_merge_na_reason"] = "not-merge-registered"
            return _MERGE_NA
    except Exception as e:  # noqa: BLE001 — registry import/unavailable
        # : this except previously swallowed the registry-import
        # failure SILENTLY, so a merge-REGISTERED store whose coordination_merge
        # import failed in the sweep process fell through to the identical
        # CONFLICT skip below — undiagnosable from the logs (candidate cause (b)
        # of the 2026-07-20 incident). Log + count + record the reason so
        # the both-diverged CONFLICT line can name WHY the merge lane bailed.
        stats["merge_na_import_error"] = \
            stats.get("merge_na_import_error", 0) + 1
        stats["last_merge_na_reason"] = f"registry-import-error: {e}"
        _sync_print(f"[sync] WARN: merge registry import failed for {full}: "
                    f"{e}", file=sys.stderr)
        return _MERGE_NA
    # Preserve-before-drop (): merge_put's write-back REPLACES the
    # local file with the merged bytes. For parseable content the union loses
    # nothing, but merge_append_only_jsonl now DROPS torn half-lines (truncated
    # appends) instead of wedging on them — snapshot the pre-merge local so the
    # dropped bytes stay recoverable from .history. Content-deduped + capped +
    # fail-open (same helper as the nobaseline lane's  call), so the
    # unconditional call at this shared chokepoint covers all FOUR union lanes
    # (multipart_merged / diverged_merged / nobaseline_merged / pushed_merged)
    # at bounded cost. This comment said "all three" and omitted multipart_merged
    # (the L819 caller) until  enumerated the callers rather than
    # trusting the list.
    #
    # PASS AN EXPLICIT SUMMARY (). Without one this inherits
    # _snapshot_before_pull's DEFAULT label, "S3-authoritative overwrite of
    # no-baseline local" — and on a merge that is false in every clause: a union
    # is not an overwrite, S3 is not authoritative over it, and on three of the
    # four lanes the local has a baseline. That is not cosmetic.  was
    # filed by a careful measurer who read this note out of file history,
    # preferring evidence over inference, and it sent the whole investigation at
    # the wrong subsystem ("why did this box take the no-baseline overwrite
    # branch?") when the real mechanism was a merge-handler tiebreak. `counter`
    # already names the lane, so derive the label rather than hardcoding one
    # string for a call site that four different lanes reach.
    _snapshot_before_pull(
        full,
        summary=f"pre-merge snapshot: union-merge push, lane={counter} "
                f"(both sides preserved; local bytes captured before merge_put "
                f"writes back — g-115-2325)")
    try:
        res = merge_put(full, local_bytes)
    except Exception as e:  # noqa: BLE001 — CAS exhausted / transport error
        _sync_print(f"[sync] WARN: union-merge push failed for {full}: {e}",
              file=sys.stderr)
        _record_error(stats, full, e, phase="union-merge-push")
        _record_merge_lane_freeze(stats, full, e)  # 
        return None
    if res is None:  # backend-side not-registered/machine-local double-check
        stats["merge_na_backend_declined"] = \
            stats.get("merge_na_backend_declined", 0) + 1
        stats["last_merge_na_reason"] = "backend-declined-merge"
        return _MERGE_NA
    stats[counter] = stats.get(counter, 0) + 1
    # Per-file lane attribution (): the aggregate counters alone
    # cannot answer "WHICH union lane healed WHICH store" after the fact —
    # exactly the reconstruction the 2026-07-16_cc02-gate-firings-self-heal
    # resolution needed forensic snapshots for.
    stats.setdefault("merge_events", []).append(
        {"file": str(full), "lane": counter})
    try:
        md5 = hashlib.md5(long_path(full).read_bytes()).hexdigest()
    except OSError:
        md5 = None
    # : ALSO append the event to a DURABLE per-file merge-events log
    # so a pushed_merged / diverged_merged / nobaseline_merged firing is
    # observable post-hoc. The in-memory list above dies with the sweep, and the
    # core/logs sweep-stats sink is machine-local (core/ is not a sync root) +
    # boring-filtered; this dedicated log lives in the mind_api/state durable
    # tier — the SAME tier the FREEZE path's owncloud-conflict-streaks.json uses,
    # closing the success-path/freeze-path observability asymmetry. Fail-open.
    _persist_merge_event({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                          "file": str(full), "lane": counter, "md5": md5})
    return md5


_ADOPT_NA = object()  # sentinel: the version-identity adopt does not apply
_ADOPT_ARCHIVE_DIRNAME = "owncloud-adopt-archive"


def _archive_preimage(local_bytes: bytes, local_md5: str) -> Path:
    """Copy the local bytes the version-identity adopt is about to replace to
    RUNTIME_DIR/owncloud-adopt-archive/<md5>.bin, read the copy back, and raise
    OSError unless it verifies. The directory is machine-local and outside every
    synced root, so nothing syncs, pulls or drains it; files are named by
    content, so a re-wedge on the same bytes is archived once."""
    from owncloud_backend import _atomic_write_local
    blob = _runtime_dir() / _ADOPT_ARCHIVE_DIRNAME / f"{local_md5}.bin"
    try:
        if hashlib.md5(long_path(blob).read_bytes()).hexdigest() == local_md5:
            return blob
    except FileNotFoundError:
        pass
    _atomic_write_local(blob, local_bytes)
    if hashlib.md5(long_path(blob).read_bytes()).hexdigest() != local_md5:
        raise OSError(f"archive copy {blob} does not read back as {local_md5}")
    return blob


# --- the last-reconciled snapshot: a tree node's merge BASE () -----
# A both-diverged tree node reconciles three-way when it can: merge_sections
# already honors a base and was handed an empty one, because the (bytes, bytes)
# handler contract carries none and `.history` never held the bytes a base is.
# `.history` snapshots at overwrite seams, AFTER the divergence, and holds OURS.
# This keeps the one thing a base is: the exact bytes the manifest baseline md5
# names, written when that baseline is stamped. One blob per path, in a
# machine-local directory outside every synced root (nothing syncs, pulls or
# drains it), named by content, so it is bounded by the number of nodes and not
# by their history. Readers verify the bytes against the md5 that names them, so
# a stale, torn or missing blob costs a fallback to the base-less union and can
# never be a wrong base. Why a per-box base is admissible, and the lanes that
# never use one: governed-store-write-classes.md, "The base, re-examined".
_MERGE_BASE_DIRNAME = "owncloud-merge-base"
# Snapshots ONE sweep takes for nodes whose baseline predates this feature or
# was stamped by a process that did not capture. The tree is a few thousand
# nodes, so the cold start takes a few sweeps and no sweep stalls on it.
_MERGE_BASE_BACKFILL_CAP = 200


def _merge_base_dir(rel: str) -> Path:
    """The directory holding the snapshot of manifest key `rel`: one per path,
    named by the digest of the key, so no path character reaches the filesystem."""
    return (_runtime_dir() / _MERGE_BASE_DIRNAME
            / hashlib.sha1(rel.encode("utf-8")).hexdigest())


def _merge_base_capture(rel: str, body: bytes) -> bool:
    """Keep `body` as THE last-reconciled snapshot of `rel`. True when a blob was
    written, False when an intact one was already there.

    Named `<md5>.base` by the md5 the manifest baseline holds, so resolving
    needs no index. Writing one drops the path's other snapshots. Callers run it
    where the baseline is stamped, under the manifest lock when they hold one, so
    two writers of one path do not interleave; without that, the worst case is a
    missing blob, which resolves as no base."""
    md5 = hashlib.md5(body).hexdigest()
    d = _merge_base_dir(rel)
    blob = d / f"{md5}.base"
    try:
        if hashlib.md5(long_path(blob).read_bytes()).hexdigest() == md5:
            return False
    except OSError:
        pass
    from owncloud_backend import _atomic_write_local
    _atomic_write_local(blob, body)
    try:
        for other in long_path(d).iterdir():
            if other.suffix == ".base" and other.name != blob.name:
                try:
                    other.unlink()
                except OSError:
                    pass
    except OSError:
        pass
    return True


def _merge_base_resolve(rel: str, baseline_md5: str):
    """The bytes of `rel` that hash to `baseline_md5`, or None.

    None unless the snapshot is PROVEN: no blob, an unreadable one, or one whose
    bytes do not hash to the md5 that names it all read as no base, and the
    caller then runs the base-less union. It never guesses."""
    try:
        data = long_path(_merge_base_dir(rel) / f"{baseline_md5}.base").read_bytes()
    except OSError:
        return None
    return data if hashlib.md5(data).hexdigest() == baseline_md5 else None


def _merge_base_backfill(full_path, rel_key: str, md5, stats: dict) -> None:
    """Sweep catch-up: keep the bytes of `rel_key` as its snapshot when a
    base-taking store's baseline `md5` has none. The backend captures when it
    stamps; this covers what predates that, and a stamp made by a process that
    did not. Needs the file to still hash to `md5` (it moved on otherwise, and
    the next stamp captures it), and takes at most _MERGE_BASE_BACKFILL_CAP per
    sweep. Fail-open: a failure counts and the node keeps the base-less union."""
    if md5 is None or not rel_key.endswith(".md"):
        return
    try:
        from owncloud_backend import _coordination_merge_handler
        if not getattr(_coordination_merge_handler(full_path), "takes_base", False):
            return
        if long_path(_merge_base_dir(rel_key) / f"{md5}.base").exists():
            return
        if stats.get("merge_base_captured", 0) >= _MERGE_BASE_BACKFILL_CAP:
            stats["merge_base_deferred"] = stats.get("merge_base_deferred", 0) + 1
            return
        data = long_path(full_path).read_bytes()
        if hashlib.md5(data).hexdigest() != md5:
            return
        if _merge_base_capture(rel_key, data):
            stats["merge_base_captured"] = stats.get("merge_base_captured", 0) + 1
    except Exception as e:  # noqa: BLE001 — a missed snapshot is a fallback, never a failed sweep
        stats["merge_base_errors"] = stats.get("merge_base_errors", 0) + 1
        stats["last_merge_base_error"] = f"{type(e).__name__}: {e}"[:200]


def _version_identity_adopt(be, full: Path, *, local_md5: str, baseline_md5: str,
                            store_etag, stats: dict, dry_run: bool):
    """Adopt the store's bytes for a both-diverged mirror that holds a version
    the store still retains (g-115-6827).

    Both-diverged means the baseline is older than the mirror and the store. In
    every measured wedge of this kind the mirror's bytes equalled a RETAINED
    store version: this box had pulled or pushed it, the stamp recording that
    did not survive, and the store moved on. Then the mirror holds nothing the
    store never held and adopting the store loses nothing. The ETag listing
    proves it without reading an old version, which agent boxes are often
    denied (guard-2464). A multipart or transport-encoded ETag never matches
    (an encoded one digests the compressed bytes); a listing that fails, is
    empty or ends in a delete marker (rb-12597) proves nothing, so the lane
    declines and the caller's ladder runs as before. Works for both write
    classes, because it writes only the mirror: the class is logged so each
    repair names its route (bravo's ask on g-115-6827).

    Order: archive the mirror's bytes and verify the copy (old-version
    retention is not readable from an agent box, so the archive is not
    optional); re-stamp the baseline to the mirror's md5 under the manifest
    lock, only if the baseline and the mirror are still what this pass read;
    then take the ordinary pull. That re-stamp is the truth the lost stamp
    should have recorded, and it turns the wedge into a stale cache. be.refresh
    re-reads the mirror in its own no-clobber gate, so an edit that lands
    mid-repair is kept, and the lane then reports the repair unfinished.

    Returns _ADOPT_NA when it does not apply (why: stats
    ["last_version_adopt_na_reason"], for the CONFLICT line), None when it did
    not finish this pass (dry run, a failed pull, or the pull kept the mirror),
    or the md5 to record as the new baseline: the adopted bytes', or the
    mirror's own when it matches the store's latest version (in sync)."""
    def _na(reason):
        stats["last_version_adopt_na_reason"] = reason
        return _ADOPT_NA

    list_versions = getattr(be, "_composite_object_versions", None)
    if list_versions is None or not hasattr(be, "_rel"):
        return _na("backend has no version listing")
    #  F6: a transport-encoded object's version ETags digest the COMPRESSED bytes, so none can
    # equal the mirror's md5; say so and skip the full version listing (one HEAD instead of a listing per sweep).
    try:
        import _owncloud_codec
        if _owncloud_codec.head_plain_md5(be.s3.head_object(Bucket=be.bucket, Key=be._s3_key(full))):
            return _na("the store object is transport-encoded: its version ETags digest the compressed bytes, "
                       "so version identity cannot apply")
    except Exception:  # noqa: BLE001 — a failed HEAD only means the listing below decides, as before
        pass
    try:
        chain = list_versions(be._s3_key(full))
    except Exception as e:  # noqa: BLE001 — a denied listing proves nothing
        return _na(f"version listing failed: {type(e).__name__}: {e}"[:200])
    if not chain:
        return _na("the store lists no versions")
    # IsLatest, not chain[0]: two entries can share a LastModified, and the
    # stable sort then keeps listing order, which puts versions before markers.
    if next((v for v in chain if v["is_latest"]), chain[0])["marker"]:
        return _na("the store's latest entry is a delete marker")
    match = next((v for v in chain if not v["marker"]
                  and _etag_matches(v["etag"], local_md5)), None)
    if match is None:
        return _na(f"local bytes match no retained store version "
                   f"({len(chain)} listed)")
    if match["is_latest"]:
        # The store moved to the mirror's bytes after this pass's HEAD: the
        # in-sync case, read late. Record the baseline as that branch does.
        stats["in_sync"] = stats.get("in_sync", 0) + 1
        return local_md5
    #  F3: a mirror OLDER than the synced baseline is a revert, not a stale cache
    # whose stamp was lost (that mirror is always AHEAD of its baseline), so it is not adopted away.
    base_v = next((v for v in chain if not v["marker"]
                   and _etag_matches(v["etag"], baseline_md5)), None)
    # The chain is newest-first (the listing's own order), so an earlier index is a newer version.
    if base_v is not None and chain.index(base_v) < chain.index(match):
        return _na("local bytes are a retained version OLDER than the synced baseline "
                   "(a revert, not a stale cache)")
    if dry_run:
        stats["version_adopt_would"] = stats.get("version_adopt_would", 0) + 1
        return None
    matched_at = time.strftime("%Y-%m-%dT%H:%M:%S",
                               time.gmtime(match["last_modified"]))
    return _adopt_over_mirror(
        be, full, local_md5=local_md5, baseline_md5=baseline_md5,
        store_etag=store_etag, stats=stats, na=_na, lane="version",
        route="s3-adopt (version identity, g-115-6827)",
        proof={"matched_version_id": match["version_id"],
               "matched_version_last_modified": matched_at},
        path_detail={"matched_version": match["version_id"], "matched_at": matched_at},
        why=f"local == store version {match['version_id']} of {matched_at}Z")


def _adopt_over_mirror(be, full: Path, *, local_md5: str, baseline_md5: str,
                       store_etag, stats: dict, na, lane: str, route: str,
                       proof: dict, path_detail: dict, why: str):
    """The write half the adopt lanes share, run only after a lane has proved
    that the mirror holds nothing the store lacks: archive the mirror's bytes and
    verify the copy, re-stamp the baseline, take the ordinary pull, write the
    receipt. `na` records the lane's refusal; `lane` names its counters and log
    lines. Returns _ADOPT_NA, None (not finished) or the adopted md5."""
    try:
        from owncloud_backend import _coordination_merge_handler
        handler = _coordination_merge_handler(full)
    except Exception:  # noqa: BLE001 — the class is for the log only
        handler = None
    cls = getattr(handler, "__name__", None) if handler is not None else None
    io_path = long_path(full)
    rel = be._rel(full)
    try:
        local_bytes = io_path.read_bytes()
        if hashlib.md5(local_bytes).hexdigest() != local_md5:
            return na("local changed since this pass read it")
        blob = _archive_preimage(local_bytes, local_md5)
    except OSError as e:
        return na(f"pre-image archive failed: {e}"[:200])
    try:
        with _manifest_lock():
            cur = _load_manifest_strict()
            if _manifest_entry(cur.get(rel))[1] != baseline_md5:
                return na("the baseline changed since this pass read it")
            if hashlib.md5(io_path.read_bytes()).hexdigest() != local_md5:
                return na("local changed since this pass read it")
            entry = {"mtime": io_path.stat().st_mtime_ns, "md5": local_md5}
            _append_manifest_changes({rel: entry})
            if _load_manifest_strict().get(rel) != entry:
                return na("the baseline re-stamp did not land")
    except (OSError, ValueError) as e:
        return na(f"baseline re-stamp failed: {e}"[:200])
    now_md5 = None
    try:
        #  F5: a fence token left by an earlier failed push equals the store's ETag, and
        # refresh() then returns early as "the store has not moved", so the adopt pull would be a no-op.
        getattr(be, "forget_fence", lambda _p: None)(full)
        be.refresh(full)
        now_md5 = hashlib.md5(io_path.read_bytes()).hexdigest()
        st_now = be.stat(full)
        adopted = (now_md5 != local_md5 and st_now is not None
                   and _content_matches(st_now, now_md5))
        outcome = "adopted" if adopted else (
            "incomplete: the pull kept the mirror (an edit landed mid-repair, "
            "or the store did not move)")
    except Exception as e:  # noqa: BLE001 — the re-stamped cache retries next pass
        adopted = False
        outcome = f"incomplete: pull failed: {type(e).__name__}: {e}"[:200]
    receipt = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "path": rel, "file": str(full),
        "route": route, "class": cls,
        "outcome": outcome, "local_md5": local_md5, "size": len(local_bytes),
        "archive": blob.name, **proof,
        "store_etag_at_classify": str(store_etag).strip('"'),
        "baseline_md5_before": baseline_md5,
        "adopted_md5": now_md5 if adopted else None,
        "restore": ("copy the archive file over the mirror path, then push it "
                    "through core/scripts/owncloud-push-on-write.sh; never "
                    "write it into the store or another box's mirror directly: "
                    "the store's current version is the newer state"),
    }
    try:
        with open(blob.parent / "RECEIPT.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(receipt) + "\n")
    except OSError as e:
        _sync_print(f"[sync] WARN: adopt receipt not written ({e}): {full}",
                    file=sys.stderr)
    if not adopted:
        stats[f"{lane}_adopt_incomplete"] = \
            stats.get(f"{lane}_adopt_incomplete", 0) + 1
        _sync_print(f"[sync] {lane}-adopt unfinished ({outcome}): {full}",
                    file=sys.stderr)
        return None
    stats[f"{lane}_adopted"] = stats.get(f"{lane}_adopted", 0) + 1
    stats.setdefault(f"{lane}_adopted_paths", []).append(
        {"file": str(full), "class": cls, **path_detail, "archive": str(blob)})
    _sync_print(f"[sync] {lane}-adopt ({why}, class={cls or 'none'}; "
                f"local archived to {blob}): {full}", file=sys.stderr)
    return now_md5


def _queue_records(blob: bytes):
    """An aspirations queue as {aspiration id: (its other fields, {goal id:
    goal}, the goal ids its census has evicted)}, the records as canonical JSON,
    so key order and the order of lines and goals do not count. None when it does
    not parse or an id repeats: a repeat would hide a record from the
    comparison."""
    def canon(v):
        return json.dumps(v, sort_keys=True, ensure_ascii=False)

    out = {}
    try:
        for line in blob.decode("utf-8").split("\n"):
            if not line.strip():
                continue
            asp = json.loads(line)
            goals = {g["id"]: canon(g) for g in asp.get("goals") or []}
            if len(goals) != len(asp.get("goals") or []) or asp["id"] in out:
                return None
            evicted = (asp.get("archived_census") or {}).get("evicted_ids") or {}
            out[asp["id"]] = (canon({k: v for k, v in asp.items() if k != "goals"}),
                              goals,
                              frozenset(i for ids in evicted.values() for i in ids))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return out


def _subsumed_queue_adopt(be, full: Path, *, local_md5: str, baseline_md5: str,
                          store_etag, stats: dict, dry_run: bool):
    """Adopt the store's bytes over an agent queue mirror whose every record the
    store already holds (g-306-692).

    The case version identity cannot see: git is a second writer of
    agents/<name>/aspirations.jsonl, and its merge driver writes bytes no store
    version holds (another key order, older values). The queue's own merge
    handler decides: when merging the two copies, in either order, gives exactly
    the records the store holds, the mirror has nothing to contribute and
    adopting the store loses nothing.

    Only for a queue whose runner claim this machine does NOT hold, read from the
    live claim table: there the mirror is a cache this box cannot push. On the
    holding machine it can be a write in progress, and a union merge cannot see a
    record that such a write removed. Same return contract as
    _version_identity_adopt.
    """
    def _na(reason):
        stats["last_subsumed_adopt_na_reason"] = reason
        return _ADOPT_NA

    get_raw = getattr(be, "_get_remote_raw", None)
    if get_raw is None or not hasattr(be, "_rel"):
        return _na("backend has no raw store read")
    parts = be._rel(full).split("/")
    if len(parts) != 3 or parts[0] != "agents" or parts[2] != "aspirations.jsonl":
        return _na("not an agent aspirations queue")
    owned, provenance = _owned_agents_with_provenance(be=be)
    if provenance != "live-claims" or owned is None:
        return _na(f"runner claims not read ({provenance})")
    if parts[1] in owned:
        return _na("this machine holds the agent's runner claim")
    from owncloud_backend import _coordination_merge_handler
    handler = _coordination_merge_handler(full)
    if handler is None:
        return _na("the queue has no merge handler")
    local = long_path(full).read_bytes()
    if hashlib.md5(local).hexdigest() != local_md5:
        return _na("local changed since this pass read it")
    store, etag = get_raw(be._s3_key(full))
    if not etag or hashlib.md5(store).hexdigest() != str(etag).strip('"'):
        return _na("the store read is not a plain object whose md5 is its ETag")
    # : the baseline is the HANDLER's view of the store, not its raw
    # bytes. The merge handler re-applies the writer's bounds (e.g.
    # prune_origin_signal_days drops a v1-shape evicted_origin_signals bucket
    # keyed by a message id, not a day), so a copy that only the raw comparison
    # rejects holds nothing the store lacks after the same normalization every
    # real merge applies. handler(store, store) is that fixed point.
    want = _queue_records(handler(store, store))
    mine = _queue_records(local)
    if want is None or mine is None:
        return _na("a copy does not parse as a queue, or repeats an id")
    # Every local id must be in the store, or be one the store evicted. The merge
    # test below cannot check this alone: the handler folds two goals with one
    # allocation identity together, whatever their ids.
    for asp_id, (_, goals, _) in mine.items():
        theirs = want.get(asp_id)
        if theirs is None or set(goals) - set(theirs[1]) - theirs[2]:
            return _na("the local copy holds something the store lacks")
    for a, b in ((local, store), (store, local)):
        if _queue_records(handler(a, b)) != want:
            return _na("the local copy holds something the store lacks")
    if dry_run:
        stats["subsumed_adopt_would"] = stats.get("subsumed_adopt_would", 0) + 1
        return None
    return _adopt_over_mirror(
        be, full, local_md5=local_md5, baseline_md5=baseline_md5,
        store_etag=store_etag, stats=stats, na=_na, lane="subsumed",
        route="s3-adopt (the store holds every record of the queue, g-306-692)",
        proof={}, path_detail={},
        why="the store holds every record of the local queue")


# --- the deletion record (tree-conservation plan, Phase 3 item 3) -----------
# world/deletions.jsonl holds one row per deliberate delete, written by
# world-delete.sh only after the file was archived offsite and read back.
# "S3 absent -> new local content -> push" cannot tell such a delete from a new
# file, so any box still holding a copy pushed it back (guard-7748). The push
# lane now asks the record before that push (_sync_one), and the pull sweep drops
# copies the record proves archived (pull_sweep). The reader is
# _deletion_record.py and this file only calls it: the fleet check below proves
# a box safe by finding that call here, and a definition in this file would
# match its predicate too.
#
# HONORS_DELETION_RECORD is what world-delete.sh checks on the box that deletes;
# store-cutover-check.py --store deletion_record checks the fleet, because a
# peer whose daemon still runs older code pushes its copy straight back.
HONORS_DELETION_RECORD = True

# : the push lane's rule for a delete NO record covers (the deletion record
# above holds world/ files only; gate-firings and board date segments live under meta/
# and are deleted by their expiry scripts through be.delete()). A multi-machine box whose
# manifest baseline EQUALS its local bytes reconciled exactly those bytes with the store
# before, so an absent store object means a peer deleted it, not that the file is new:
# the push is withheld (counted as deletion_peer_withheld), and the box's own copy ages
# out through whatever retention deleted the peer's. A box with NO baseline (first
# bootstrap, a rebuilt manifest) still pushes, as rb-1512 requires. Set False to return
# to "S3 absent -> new local content -> push", e.g. to re-seed an emptied bucket.
WITHHOLD_PEER_DELETES = True

# : the push lane's rule for a consumed staged-WM unit. A reducer drain writes
# <unit>-wm.consumed to the store BEFORE it deletes the unit's triple (body-merge._mark_consumed),
# so a store-absent triple file with that tombstone beside it is a stale mirror copy of content
# the drain already merged, and pushing it brings the unit back (: 113 units, 267 MB).
# The names mirror body-manifest._WORLD_STAGED_DIRNAME and its _STAGED_*_SUFFIX constants (a test
# pins them). The evictions archive is not a triple file: a drain leaves it in the store.
_STAGED_WM_DIRNAME = "body-staged-wm"
_STAGED_TRIPLE_SUFFIXES = ("-wm.yaml", "-wm-baseline.yaml", "-wm.hash")
_STAGED_CONSUMED_SUFFIX = "-wm.consumed"


# --- core: one file --------------------------------------------------------
def _sync_one(be, full: Path, *, dry_run: bool, stats: dict,
              baseline_md5=None, multi_machine: bool = False,
              own_cloud_authority: bool = False,
              holder_since_by_agent=None):
    """HEAD-compare one governed file and decide push / skip.

    Returns the md5 to record as the new baseline (on push or in-sync), or None
    when nothing was pushed (skip / stale / conflict / error / dry-run).

    Machine-2 safety (H4): the sweep is LOCAL-AUTHORITATIVE — correct on one
    machine, a clobber risk on a second. A file this machine merely READ (cached
    from S3) that a peer then moved would otherwise be pushed STALE over the
    peer's newer bytes; the If-Match fence does NOT stop this (it fences on the
    just-observed CURRENT etag, so the stale PUT succeeds). The `baseline_md5`
    (content this machine last reconciled with S3, from the manifest)
    distinguishes the cases:

      local == S3                        -> in sync                 (record baseline)
      S3 absent                          -> new local content       (push)
      S3 absent, recorded deleted        -> _deletion_record.withhold_push decides
      S3 absent, local == baseline       -> a peer deleted it            (withhold; multi-machine)
      S3 absent, consumed staged-WM unit -> a tombstone sits beside it   (withhold; any box)
      local != baseline, S3 == baseline  -> local changed only      (push)
      local == baseline, S3 != baseline  -> peer moved S3 -> STALE  (skip, no clobber)
      local != baseline, S3 != baseline  -> concurrent divergence   (skip + warn)
      diverged, no baseline:
          own-cloud (S3 authoritative) -> PULL S3 -> local + adopt baseline
              (g-328-22 deterministic reconcile; was an indefinite skip)
          multi-machine, not own-cloud -> skip + warn (no single authority)
          single-machine -> push (legacy; local IS authoritative here)
      S3 ETag multipart (uncomparable to an md5):
          multi-machine, merge-registered -> UNION via _try_merge_put
              (g-115-2474: a commutative merge needs no baseline
              classification — safe in every divergence sub-case)
          multi-machine, unregistered -> skip + warn (defer; never clobber)
          single-machine -> push (no peer to clobber)
    """
    io_path = long_path(full)  # local I/O only; `full` stays the key path
    try:
        local_bytes = io_path.read_bytes()
    except OSError as e:
        _sync_print(f"[sync] WARN: unreadable {full}: {e}", file=sys.stderr)
        _record_error(stats, full, e, phase="read-local")
        return None
    local_md5 = hashlib.md5(local_bytes).hexdigest()
    try:
        st = be.stat(full)  # S3 HEAD; None if absent
    except Exception as e:  # noqa: BLE001 — network/credential issues -> count + go on
        _sync_print(f"[sync] WARN: stat failed for {full}: {e}", file=sys.stderr)
        _record_error(stats, full, e, phase="push-stat")
        return None

    # In sync -> nothing to push; record the agreed content as the new baseline.
    # (_content_matches, : plaintext-md5 metadata for an encoded
    # object, the classic ETag == md5 rule for a plain one.)
    if st is not None and _content_matches(st, local_md5):
        stats["in_sync"] += 1
        return local_md5

    # : bind BEFORE the classification chain. `s3_at_baseline` is
    # assigned only inside the `elif st is not None` branch below, so the
    # single-machine MULTIPART fall-through reaches the push block with the
    # name never bound — and the push-block gate that reads it would raise
    # UnboundLocalError on exactly that path. False is also the correct
    # default there: an uncomparable multipart ETag proves nothing about the
    # baseline, so it must take the union lane exactly as it did before.
    s3_at_baseline = False

    # Diverged. A multipart S3 ETag is uncomparable to a content md5 — neither the
    # in-sync check above nor the baseline check below is valid for it. Treat it as
    # UNCOMPARABLE: on a multi-machine setup a peer may own the object, so DEFER
    # (never clobber) rather than mis-label it STALE/CONFLICT and drop a genuine
    # local write. Single-machine: no peer to clobber -> local is authoritative.
    if st is not None and _etag_is_multipart(st.version):
        if multi_machine:
            # : a merge-REGISTERED store needs no baseline
            # classification — the commutative union is safe in every
            # divergence sub-case, so merge instead of the forever-defer.
            # (Capability the pre-ac3730ea31d7 lineage had; lost with the
            # superseded impl, restored here through the current chokepoint.)
            # _MERGE_NA (unregistered / no merge_put) falls through to the
            # defer below — unregistered stores keep the old behavior exactly.
            if not dry_run:
                merged_md5 = _try_merge_put(be, full, local_bytes, stats,
                                            counter="multipart_merged")
                if merged_md5 is not _MERGE_NA:
                    return merged_md5
            stats["multipart_deferred"] = stats.get("multipart_deferred", 0) + 1
            _sync_print(f"[sync] skip (S3 ETag is multipart — cannot classify vs "
                  f"baseline; deferring, no clobber): {full}", file=sys.stderr)
            return None
        # single-machine: fall through to push below (local authoritative)
    # When S3 is PRESENT (and comparable), classify against the baseline before
    # any push so a stale cache or a true conflict never clobbers the peer.
    elif st is not None:
        local_at_baseline = baseline_md5 is not None and local_md5 == baseline_md5
        s3_at_baseline = (baseline_md5 is not None
                          and _content_matches(st, baseline_md5))
        if local_at_baseline and not s3_at_baseline:
            # Local untouched since last sync, S3 moved -> peer wrote.
            if own_cloud_authority:
                #  Gap B: under own-cloud S3 is authoritative and the
                # baseline PROVES local carries nothing unpushed (bytes == last
                # reconciled content), so this is the provably-safe pull — heal
                # the stale cache instead of skipping it forever. No pre-pull
                # snapshot: local == baseline means nothing unique is lost
                # (same rule as _pull_one's local==baseline pull branch and the
                # _snapshot_before_pull docstring).
                if dry_run:
                    stats["stale_would_pull"] = \
                        stats.get("stale_would_pull", 0) + 1
                    return None
                try:
                    be.refresh(full)  # GET S3 -> local (materialize peer bytes)
                except Exception as e:  # noqa: BLE001 — transient fetch error
                    # Fall back to the conservative skip; next sweep retries.
                    _sync_print(f"[sync] WARN: stale-pull refresh failed for "
                          f"{full}: {e}", file=sys.stderr)
                    stats["stale_skipped"] = stats.get("stale_skipped", 0) + 1
                    return None
                stats["stale_pulled"] = stats.get("stale_pulled", 0) + 1
                # Advance the baseline to the pulled content so the next sweep
                # reads in-sync (aggregate counter only — no per-file print;
                # same flood rationale as nobaseline_reconciled, ).
                try:
                    return hashlib.md5(io_path.read_bytes()).hexdigest()
                except OSError:
                    return None
            # Multi-machine but NOT own-cloud: no single authority -> keep the
            # conservative clobber-safe STALE skip.
            stats["stale_skipped"] = stats.get("stale_skipped", 0) + 1
            _sync_print(f"[sync] skip (stale local vs newer S3 — peer wrote): {full}",
                  file=sys.stderr)
            return None
        if baseline_md5 is not None and not local_at_baseline and not s3_at_baseline:
            # Both moved since the baseline -> concurrent divergence.
            # : first, a mirror whose bytes are a version the store
            # still retains is a stale copy whose stamp was lost, not an edit;
            # adopt the store (lossless). Before the merge, because a tree
            # node's union merge REFUSES and returns before the CONFLICT line.
            version_adopt_na_reason = None
            if own_cloud_authority:
                adopted_md5 = _version_identity_adopt(
                    be, full, local_md5=local_md5, baseline_md5=baseline_md5,
                    store_etag=st.version, stats=stats, dry_run=dry_run)
                if adopted_md5 is not _ADOPT_NA:
                    return adopted_md5
                version_adopt_na_reason = stats.get("last_version_adopt_na_reason")
                #  F4: a not-applicable verdict can mean another writer moved the mirror
                # since this pass read it; the pushes below carry the bytes read BEFORE, so skip the
                # pass and let the next sweep classify what the mirror holds now.
                try:
                    _now_md5 = hashlib.md5(io_path.read_bytes()).hexdigest()
                except OSError:
                    _now_md5 = None
                if _now_md5 != local_md5:
                    stats["version_adopt_na_local_moved"] = stats.get("version_adopt_na_local_moved", 0) + 1
                    stats.setdefault("conflict_paths", []).append(str(full))  # still counted this pass
                    return None
            # : a merge-REGISTERED store reconciles by UNION instead
            # of skipping — both sides' records survive (commutative handler,
            # guard-907), the merged bytes land on S3 (fenced CAS) AND local,
            # and the returned md5 becomes the new baseline so the next sweep
            # reads in-sync. Unregistered stores keep the clobber-safe skip.
            diverged_merge_na_reason = None
            if not dry_run:
                merged_md5 = _try_merge_put(be, full, local_bytes, stats,
                                            counter="diverged_merged")
                if merged_md5 is not _MERGE_NA:
                    return merged_md5
                # : merge lane returned _MERGE_NA — capture WHY (set by
                # _try_merge_put on this same call) so the CONFLICT line below is
                # distinguishable from a genuinely-unregistered skip.
                diverged_merge_na_reason = stats.get("last_merge_na_reason")
            # : a single-writer per-agent session file that is NOT
            # merge-registered (a union of two sessions' private scratch is
            # semantically wrong — loop_state counters etc.) would otherwise fall
            # to the clobber-safe skip below and WEDGE FOREVER (zeta's
            # working-memory.yaml: 451 consecutive both-diverged skips before a
            # MANUAL reconcile, ). But reaching this branch PROVES this
            # box authored the local change: the sweep's H4a owned-prune (~L1027)
            # never walks a PEER agent's session dir under own-cloud, so a caching
            # box hits the stale-cache PULL branch above — never both-diverged —
            # for a file it does not author. Local IS authoritative -> LOCAL-WINS:
            # push local -> S3 (fenced CAS) and adopt local as the new baseline
            # (deterministic + terminating; the push-local twin of the 
            # no-baseline pull-S3 reconcile). The overwritten S3 bytes are
            # provably a prior version of THIS box's own single-writer file
            # (single-writer + owned-prune => no peer authored S3), already in
            # local .history; the pre-adopt snapshot is the archive-before-delete
            # receipt (see .claude/rules/archive-before-delete.md).
            # : classification alone is not admission — the claim must
            # also have been held CONTINUOUSLY since the local write, or LOCAL-WINS
            # can push bytes this box authored while a PEER legitimately held the
            # claim. Counted, not silent: a gate whose refusals are invisible
            # cannot be calibrated against the 451-skip wedge it must not re-arm.
            # : continuity alone is NOT admission either — the continuity
            # gate FAILS OPEN on a pre-field handover (holder_since 0/absent, the
            # residual its own docstring names), and  measured that
            # residual admit a 25h-stale local file over a DRAINED S3: every
            # drained spark_capture id resurrected in one push. The claim was
            # held continuously (the new box holds it NOW); the CONTENT is what
            # is stale — continuity is a gate on authorship, this one is a gate
            # on staleness, and neither subsumes the other. The refusal is
            # counted, reasoned, and routed to the clobber-safe skip below (the
            #  streak/alert machinery then surfaces the wedge); the
            # legitimate forward-append shape still resolves LOCAL-WINS.
            # : THIS session's OWN body-heartbeat carrier is admitted
            # without the authority and claim-continuity gates. Both ask whether
            # this box was the one writer of a per-AGENT file; a sid-keyed
            # carrier has one writer by construction (see _own_sid_carrier_path,
            # ), and its staleness guard is its `ts`
            # (_own_carrier_stale_probe). Without this nothing could clear the
            # carrier's both-diverged state: sync_file never passes own-cloud
            # authority, and the periodic sweep reaches only the carrier of the
            # session its daemon was spawned in (). Measured 2026-09-30
            # on a worker box: after one lost baseline stamp the store copy
            # stayed at one ts for over two hours while the local copy advanced,
            # every publish was a CONFLICT skip, and the stranded-claim sweep
            # released the live Body's claim.
            _lw_stale_reason = None
            _own_carrier = _own_sid_carrier_path(be)
            _lw_own_carrier = (_own_carrier is not None
                               and Path(full).resolve() == _own_carrier[0].resolve())
            _lw_classified = _lw_own_carrier or (
                own_cloud_authority and _is_single_writer_session_file(full, be))
            _lw_admitted = _lw_classified and (
                _lw_own_carrier
                or _claim_held_continuously(full, be, holder_since_by_agent))
            if _lw_classified and not _lw_admitted:
                stats["local_wins_blocked_claim_gap"] = \
                    stats.get("local_wins_blocked_claim_gap", 0) + 1
                _sync_print(
                    "[sync] skip (local-wins withheld: claim changed hands after "
                    f"this file was written): {full}", file=sys.stderr)
            elif _lw_admitted:
                #  drain-awareness guard (content level; fail-open by
                # contract — see _local_wins_stale_reason's fail-open enumeration
                # and _local_wins_stale_probe for the fetch surface). The own
                # carrier's guard is its ts instead ().
                _lw_stale_reason = (
                    _own_carrier_stale_probe(be, full, local_bytes)
                    if _lw_own_carrier
                    else _local_wins_stale_probe(be, full, local_bytes))
                if _lw_stale_reason:
                    _lw_admitted = False
                    stats["local_wins_blocked_stale_local"] = \
                        stats.get("local_wins_blocked_stale_local", 0) + 1
                    _sync_print(
                        f"[sync] skip (local-wins refused: stale local baseline, "
                        f"reason={_lw_stale_reason}; g-306-534): {full}",
                        file=sys.stderr)
            if _lw_admitted:
                if dry_run:
                    stats["local_wins_would_resolve"] = \
                        stats.get("local_wins_would_resolve", 0) + 1
                    return None
                _snapshot_before_pull(
                    full,
                    summary="pre-local-wins snapshot: both-diverged single-writer "
                            "session file pushed local->S3 + adopted local "
                            "baseline (g-115-2820)")
                try:
                    from owncloud_backend import ConflictError
                except Exception:  # pragma: no cover — registry unavailable
                    ConflictError = ()  # type: ignore
                try:
                    be.mirror_put(full, local_bytes, expected_version=st.version,
                                  local_is_source=True)
                except ConflictError:
                    # S3 moved again between our HEAD and the PUT -> the next
                    # sweep re-evaluates; never force over a just-changed remote.
                    _sync_print(f"[sync] skip (concurrent write during local-wins): "
                          f"{full}", file=sys.stderr)
                    stats["conflicts"] += 1
                    return None
                except Exception as e:  # noqa: BLE001 — transport/CAS error
                    _sync_print(f"[sync] WARN: local-wins PUT failed for {full}: {e}",
                          file=sys.stderr)
                    _record_error(stats, full, e, phase="local-wins-put")
                    return None
                stats["local_wins_resolved"] = \
                    stats.get("local_wins_resolved", 0) + 1
                return local_md5
            # Do NOT auto-clobber either side; surface it for reconciliation.
            #  Gap C: record the path so sweep() can track a
            # per-path consecutive-conflict streak and surface PERSISTENT
            # conflicts loudly instead of skipping silently forever.
            stats["diverged_skipped"] = stats.get("diverged_skipped", 0) + 1
            stats.setdefault("conflict_paths", []).append(str(full))
            # : distinguish a merge-lane bail (a merge-REGISTERED store
            # whose union-merge returned _MERGE_NA — a bug to chase) from a
            # genuinely-unregistered conflict skip. Both reached this identical
            # line before, which is why the 2026-07-20 incident was
            # undiagnosable from the logs.  adds the same distinction
            # for a LOCAL-WINS stale-local refusal: the lane already counted and
            # reasoned its own line, but a CONFLICT line that cannot say WHICH
            # gate withheld the file is the same undiagnosable class. (The two
            # suffixes are effectively mutually exclusive — a merge-registered
            # store returns up the merge lane before the local-wins gate — but
            # concatenation is harmless if that ever changes.)
            reason_suffix = ""
            if version_adopt_na_reason:
                reason_suffix += f"; version-adopt NA: {version_adopt_na_reason}"
            if diverged_merge_na_reason:
                reason_suffix += f"; merge-lane NA: {diverged_merge_na_reason}"
            if _lw_stale_reason:
                reason_suffix += (f"; local-wins refused stale-local "
                                  f"({_lw_stale_reason}; g-306-534)")
            _sync_print(f"[sync] skip (CONFLICT — local and S3 both changed since "
                  f"baseline{reason_suffix}): {full}", file=sys.stderr)
            return None
        if baseline_md5 is None and multi_machine:
            # No baseline to prove this machine authored the local content, and a
            # peer may own it. Never PUSH — a fresh-clone init-mind default pushed
            # over the learned S3 state would clobber it (). A genuine
            # local raw-write is pushed in real time by the PostToolUse single-file
            # path (sync_file, multi_machine=False, which KNOWS it was a local
            # write), so a no-baseline divergence reaching the PERIODIC sweep is a
            # STALE CACHE, not an unpushed authored write.
            #
            # THE LOAD-BEARING STEP IS THE PUSH, NOT A BASELINE STAMP ().
            # This comment used to read "...which KNOWS it was a local write AND
            # RECORDS A BASELINE", and that second clause is false: sync_file calls
            # _sync_one WITHOUT baseline_md5 (so it always runs with baseline None),
            # discards the md5 _sync_one returns, and never touches the manifest at
            # all — no _load_manifest, no _save_manifest anywhere in its body.
            # The conclusion above still holds, by a different route worth stating
            # plainly since a decision rests on it: sync_file PUSHES, which leaves
            # local == S3, so a LATER divergence means S3 moved under us — i.e. a
            # peer wrote — which is precisely a stale cache. Nothing here needs a
            # baseline to have been recorded. Corrected rather than made true by
            # changing sync_file: teaching it to stamp manifest baselines is a
            # behavioural change to a loss-sensitive path and belongs to its own
            # goal, whereas the argument it was cited for is sound as restated.
            # UPDATED 2026-09-15 (): sync_file now READS the manifest
            # baseline and passes it to _sync_one (it still does not stamp one
            # itself — the backend's _stamp_manifest_baseline does that after
            # every successful put). The reasoning above is unchanged: a
            # no-baseline divergence reaching the periodic sweep is still a stale
            # cache, because the hook lane pushes. What changed is WHICH lane the
            # hook push takes: with the baseline, an in-place edit under an
            # unchanged remote takes the fenced mirror_put instead of the
            # base-less union merge that refused it (7 of 8 tree-node Edits on
            # 2026-09-15).
            #
            #  deterministic reconcile (root cause #3 of the 2026-07-04
            # own-cloud fleet-wedge): the pre- behavior returned None here,
            # re-evaluating the SAME divergence every sweep FOREVER — the cache
            # stayed frozen ~24h+ and the agent read stale bytes indefinitely.
            # Under own-cloud, S3 IS the authoritative store (H4c) and local is a
            # cache, so resolve DETERMINISTICALLY by PULLING S3 -> local (the same
            # S3-authoritative pull _pull_one already performs at bind time,
            # "S3-authoritative at bind") and adopting S3's md5 as the baseline.
            # This never PUSHES (no peer clobber), settles to local==S3 -> in-sync
            # on the next sweep (deterministic + terminating), and is the correct
            # transplant resume (adopt learned S3 state over fresh-clone defaults).
            # Gated on own_cloud_authority: a pure local-backend multi-machine test
            # (MACHINE_MULTI=1) has no single authority, so it keeps the skip below.
            if own_cloud_authority:
                if dry_run:
                    stats["nobaseline_would_reconcile"] = \
                        stats.get("nobaseline_would_reconcile", 0) + 1
                    return None
                # : the local bytes may be an unpushed authored write
                # (no baseline can prove otherwise) — snapshot before adopting
                # S3 so the reconcile is recoverable instead of lossy.
                _snapshot_before_pull(full)
                # : for a merge-REGISTERED store the deterministic
                # reconcile is the UNION, not the pull — adopting S3 wholesale
                # drops any locally-authored-but-unpushed tail (the
                # LocalBackend-degraded-append lane behind the
                # gate-firings franken-copy). The union preserves both sides
                # and still terminates: merged bytes land on S3 + local, the
                # returned md5 is the baseline, next sweep reads in-sync.
                merged_md5 = _try_merge_put(be, full, local_bytes, stats,
                                            counter="nobaseline_merged")
                if merged_md5 is not _MERGE_NA:
                    return merged_md5
                try:
                    be.refresh(full)  # GET S3 -> local cache (materialize authority)
                except Exception as e:  # noqa: BLE001
                    # Transient S3/refresh error -> fall back to the conservative
                    # skip so a fetch failure never drops the local cache; the next
                    # sweep retries. Bounded (fires only on a real refresh failure).
                    _sync_print(f"[sync] WARN: reconcile refresh failed for {full}: {e}",
                          file=sys.stderr)
                    stats["nobaseline_skipped"] = \
                        stats.get("nobaseline_skipped", 0) + 1
                    return None
                stats["nobaseline_reconciled"] = \
                    stats.get("nobaseline_reconciled", 0) + 1
                # Return S3's md5 (now the local content) so the manifest records
                # the baseline and the next sweep skips-unchanged / reads in-sync.
                # No per-file print ( flood: on a fresh 2nd-machine contact
                # every divergent governed file reconciles here; the aggregate
                # nobaseline_reconciled counter in the sweep summary is the durable
                # signal, not thousands of stderr lines).
                try:
                    return hashlib.md5(io_path.read_bytes()).hexdigest()
                except OSError:
                    return None
            # Multi-machine but NOT own-cloud: no single authority to defer to ->
            # keep the conservative clobber-safe skip (aggregate counter only;
            # per-file print omitted for the same  flood reason).
            stats["nobaseline_skipped"] = stats.get("nobaseline_skipped", 0) + 1
            return None
        # else: (local changed, S3 still at baseline) OR (single-machine,
        #        no baseline) -> local-authoritative content -> push below.

    # Push: S3 absent (new content) or a confirmed local-authoritative change.
    # S3 absent is checked against the deletion record first (Phase 3 item 3).
    if st is None and _deletion_record.withhold_push(
            be, full, io_path, local_md5, stats,
            log=lambda m: _sync_print(m, file=sys.stderr)):
        return None
    # : baseline proves this box synced these exact bytes, so S3-absent is a
    # peer's delete (WITHHOLD_PEER_DELETES above). Before dry_run so a dry run counts it.
    if (WITHHOLD_PEER_DELETES and st is None and multi_machine
            and baseline_md5 is not None and local_md5 == baseline_md5):
        _deletion_record.note(stats, "deletion_peer_withheld", full)
        return None
    # : a consumed staged-WM unit stays consumed (_STAGED_CONSUMED_SUFFIX above). The
    # rule above needs a baseline and a multi-machine box; this one needs neither, so it also holds
    # for a box with no manifest entry and for the single-file lane, which passes no baseline. A
    # failed tombstone stat skips the file like a failed stat of the file itself: the next sweep
    # asks again and nothing is pushed on a guess. Before dry_run so a dry run counts it.
    if (st is None and full.parent.parent.name == _STAGED_WM_DIRNAME
            and _deletion_record.world_rel(be, full)
            == f"{_STAGED_WM_DIRNAME}/{full.parent.name}/{full.name}"):
        for suffix in _STAGED_TRIPLE_SUFFIXES:
            if full.name.endswith(suffix) and len(full.name) > len(suffix):
                try:
                    consumed = be.stat(full.with_name(
                        full.name[:-len(suffix)] + _STAGED_CONSUMED_SUFFIX)) is not None
                except Exception as e:  # noqa: BLE001 — handled like the stat of the file itself
                    _sync_print(f"[sync] WARN: tombstone stat failed for {full}: {e}",
                                file=sys.stderr)
                    _record_error(stats, full, e, phase="push-stat")
                    return None
                if consumed:
                    _deletion_record.note(stats, "deletion_staged_consumed_withheld", full)
                    return None
                break
    if dry_run:
        stats["would_push"] += 1
        stats["push_paths"].append(str(full))
        return None
    # : a merge-REGISTERED store NEVER takes a blind whole-object PUT
    # when S3 already holds an object. Even a "confirmed local change" can
    # carry a stale TAIL — appends degraded to LocalBackend while peers
    # appended to S3 — and the If-Match fence passes because it fences on the
    # just-observed CURRENT etag (this is the PostToolUse sync_file lane that
    # replaced the newer meta/gate-firings.jsonl S3 head at 2026-07-16
    # 03:09:14). The union is a superset of the push: local-only records still
    # land, S3-only records survive. S3-absent stays the plain PUT (nothing to
    # merge); unregistered stores keep the fenced mirror_put below.
    #
    # CONFLICT RESOLVED  (alpha reducer, 2026-08-27), then REVERSED by
    # the suite an hour later. Two Bodies of this agent edited this line in
    # OPPOSITE directions, both citing . The first resolution kept the
    # UNGATED union; the full suite then failed three tests in
    # test_owncloud_sync_merge_lanes.py that pin the GATE. Those three pass at the
    # pre-merge base, so they were not pre-existing red: the losing ref had changed
    # BOTH the code and its tests, and taking its tests while keeping the other
    # code produced an incoherent half-merge. That is exactly the semantic
    # incoherence sig-29 names when it says a clean auto-merge is not coherence and
    # patch-id cannot see semantic supersession. The gate is now adopted.
    #
    # A CLAIM THAT DECIDED NOTHING BECAUSE IT IS FALSE, kept because it is the kind
    # a reader re-trusts without checking: the keep-ungated side argued the gate was
    # "mechanically not writable" — that s3_at_baseline is bound only in the
    # `elif st is not None` arm, so the multipart path would reach here UNBOUND and
    # raise NameError. It does not. Line ~932 binds `s3_at_baseline = False`
    # unconditionally before the classification chain, under a comment naming this
    # same goal; an earlier commit in this lineage had already closed that hazard,
    # so the argument was stale when written.
    #
    # WHY THE GATE WINS, on evidence rather than on preference. Both sides describe
    # the SAME state — local holds fewer records, S3 unchanged since baseline — and
    # read it oppositely: a stale-copy REGRESSION (union restores; a plain put
    # destroys) versus an intentional REMOVAL (union re-adds what was deliberately
    # pruned, local never converges, and the divergence re-evaluates every sweep —
    # the lane-B wedge). The regression reading was the basis for keeping the
    # union, on the asymmetry that destroyed bytes need version history while a
    # wedge is merely loud. What defeats it is the gate side's own scope note: the
    # narrowing CANNOT reach the  head-replacement, because that came
    # through the sync_file (PostToolUse) lane, which calls _sync_one with NO
    # baseline_md5 -> s3_at_baseline False -> merges regardless. A peer append moves
    # S3 off baseline -> False -> merges. Only sweep()'s two call sites, which pass
    # a manifest baseline, reach True. So the data-loss case the union was being
    # preserved for is not reachable through the gated path, and the wedge it
    # prevents is. _content_matches fails safe (missing/mismatched digest -> False),
    # so every uncertainty keeps the union behaviour.
    #
    # STILL OPEN: distinguishing an intentional prune from a stale-copy regression
    # AT THIS CALL SITE. A prune that announced itself (a caller flag, a tombstone)
    # would let both readings be served instead of one being chosen.
    if st is not None and not s3_at_baseline:
        merged_md5 = _try_merge_put(be, full, local_bytes, stats,
                                    counter="pushed_merged")
        if merged_md5 is not _MERGE_NA:
            return merged_md5
    expected = st.version if st is not None else None
    try:
        from owncloud_backend import ConflictError
    except Exception:  # pragma: no cover
        ConflictError = ()  # type: ignore
    try:
        # local_is_source: local_bytes came from `full`, so the push must not
        # rewrite it ( — the rewrite is what wedged an appended log).
        be.mirror_put(full, local_bytes, expected_version=expected,
                      local_is_source=True)
        stats["pushed"] += 1
        # : record WHICH object was pushed, not merely how many.
        # The `push_paths` append existed ONLY in the `if dry_run:` branch
        # above, so a real sweep incremented the counter and never touched
        # the list. Measured over 1415 logged rows: 1137 carried pushed>0
        # and EVERY ONE carried `push_paths: []`, while ZERO rows ever
        # carried would_push>0 -- i.e. the only populating branch is
        # structurally unreachable in production, so the field answered
        # "which files did this sweep write?" with silence every time.
        # Bounded exactly like error_paths (_record_error): overflow is
        # COUNTED via push_paths_truncated, never silently dropped -- a
        # truncated list that looks complete would reintroduce the same
        # ambiguity this records away.
        _pp = stats.setdefault("push_paths", [])
        if len(_pp) < _PUSH_PATHS_CAP:
            _pp.append(str(full))
        else:
            stats["push_paths_truncated"] = \
                stats.get("push_paths_truncated", 0) + 1
        return local_md5
    except ConflictError:
        # Concurrent backend write moved the object between our HEAD and PUT —
        # it synced its own bytes; the next sweep reconciles ours if divergent.
        _sync_print(f"[sync] skip (concurrent write): {full}", file=sys.stderr)
        stats["conflicts"] += 1
        return None
    except Exception as e:  # noqa: BLE001
        #  Part B: throttle the per-path WARN line so a repeat
        # refusal does not re-land in spawn.log every sweep (~12 lines/min
        # measured on a worker box). The durable error_paths record below still runs
        # EVERY occurrence, so the count and identity list stay honest; only
        # the stderr line is deduped per path per window.
        _warn_refused_path(full, stats=stats, exc=e)
        _record_error(stats, full, e, phase="put")
        return None


# --- core: sweep -----------------------------------------------------------
def _roots(be, only_root: str | None):
    """[(abs_root_path, prefix)] from the backend, optionally filtered."""
    rs = [(Path(r), prefix) for r, prefix in be._roots]
    if only_root:
        rs = [(r, p) for r, p in rs if p == only_root]
    return rs


#  Gap C: a both-diverged file is skipped by _sync_one every sweep —
# correct (never auto-clobber), but SILENT forever. Track a per-path
# consecutive-conflict streak in a machine-local side file (next to the
# manifest) and surface paths that stay conflicted >= threshold sweeps loudly,
# so persistent split-brain reaches an operator/agent instead of scrolling by
# as one stderr line per sweep. Conflicts are monotone until someone merges
# (both sides diverged from baseline never self-heals), so streak bookkeeping
# is simple: paths conflicting THIS sweep increment; paths no longer
# conflicting drop out of the file automatically.
_CONFLICT_STREAK_THRESHOLD = 3
_CONFLICT_PERSISTENT_PRINT_CAP = 10

# : the streak print above is stderr-only, and stderr is not captured
# (daemon.log holds lifecycle events only), so a persistent wedge reaches a HUMAN
# only via /prime Step 5.55 — session-start keyed AND display-only. A quiet box
# with a long-lived chat session is therefore blind for the length of that
# session: measured 2026-08-27, 11 tree files sat both-diverged for 400-1283
# sweeps (~13-45h) with no code path able to surface them. This sweep already
# runs at wall-clock cadence, so it is the one producer that does not need the
# loop to be alive. Cross a HIGHER threshold than the print (a wedge is normal
# for a few sweeps; 10 sweeps ~= 20 min is not) and post ONE board finding per
# episode, which insight-trigger-scan puts in front of the named agent on its
# next pass.
_CONFLICT_ALERT_THRESHOLD = 10

# Reserved key for the per-episode alert markers, stored INSIDE the streaks
# artifact rather than in a sidecar. Two reasons, and the first is the binding
# one: marker and streak are then written by ONE _write_runtime_file call (one
# atomic replace), so they can never disagree (a sidecar admits a torn state
# where the streak resets but the marker survives, suppressing a real alert
# forever). Second, the artifact
# already lives in RUNTIME_DIR — structurally outside the tree this sweep
# observes — which is exactly the placement guard-2316 prescribes for a
# detector's own state; a sidecar would inherit that property without adding
# anything. Safe for the two live consumers: mirror_health.classify guards BOTH
# of its streak comprehensions with `isinstance(v, int)`, so a
# dict value under this key is ignored rather than mis-counted, and
# agent-watchdog reads through mirror_health.probe(). A '#' prefix cannot
# collide with a repo-relative path.
_CONFLICT_ALERTED_KEY = "#alerted"


def _conflict_streaks_path() -> Path:
    return _runtime_dir() / "owncloud-conflict-streaks.json"


def _conflict_alert_transitions(old, new, threshold=_CONFLICT_ALERT_THRESHOLD):
    """PURE. Which paths cross the alert threshold from below on this sweep?

    `old` is the previous artifact (may carry the reserved marker map); `new` is
    this sweep's {path: streak} map, which never contains the reserved key
    because it is rebuilt from `stats["conflict_paths"]` plus the int entries a
    scoped sweep did not walk (g-115-13023).

    Returns (crossings, carried):
      crossings — sorted paths at/over `threshold` with no live marker
      carried   — the prior marker map with entries for paths that stopped
                  conflicting DROPPED

    Dropping them is what gives episode semantics for free, and it inherits the
    existing rebuild rule rather than adding a second one: `_update_conflict_streaks`
    already rebuilds `new` from this sweep's conflicts alone, so a path that
    resolves leaves the map on the next sweep. Its marker leaves with it, and a
    later re-cross alerts again.
    """
    prev = old.get(_CONFLICT_ALERTED_KEY) if isinstance(old, dict) else None
    if not isinstance(prev, dict):
        prev = {}
    carried = {k: v for k, v in prev.items() if k in new}
    crossings = sorted(k for k, v in new.items()
                       if isinstance(v, int) and v >= threshold
                       and k not in carried)
    return crossings, carried


def _post_conflict_alert(rel_path: str, streak: int) -> bool:
    """Post ONE board finding for a path that just crossed the alert threshold.

    Routed through board-post.sh (guard-996: never raw-append a governed store;
    the board is merge-registered, so the daemon wrapper is the sanctioned
    path). FAIL-OPEN and time-bounded — this runs inside the fleet's sync sweep
    and must never block or kill it. Returns True only on a confirmed post, so a
    failure leaves the episode marker UNSET and the next sweep retries: the
    alert is at-least-once, never lost, and still exactly-once per episode.

    `subprocess` is imported lazily rather than at module scope so the daemon's
    import surface is unchanged on the overwhelmingly common path where no
    threshold is crossed.
    """
    try:
        import subprocess
        # Guard the insert: this runs once per crossing, and a bare
        # sys.path.insert would grow the path unboundedly in a long-lived daemon.
        _sd = str(Path(__file__).resolve().parent)
        if _sd not in sys.path:
            sys.path.insert(0, _sd)
        from _runtime_bash import bash_cmd  # guard-580/581: never bare argv[0]

        tags = ["insight_trigger", "severity:constrains",
                "affects:%s" % rel_path, "mirror-wedge"]
        # Route to an agent this box hosts when one is bound. If it is not, post
        # the finding UNROUTED rather than guessing: a wrong requires_action_by
        # is worse than an unrouted finding, which a human still reads.
        agent = (os.environ.get("MIND_AGENT") or "").strip()
        if agent:
            tags.append("requires_action_by:%s" % agent)
        msg = (
            "MIRROR WEDGE (own-cloud): %s has been both-diverged for %d "
            "consecutive sweeps (~%d min). Local and S3 both moved past the "
            "manifest baseline, so the sweep skips this file every pass — local "
            "edits never push and peer edits never pull, and reads are silently "
            "stale. This will NOT self-heal. Repair with "
            "/reconcile-owncloud-conflicts (check merge_handler_for first — a "
            "merge-registered path needs the guard-4778 fenced route, not the "
            "two-sweep fallback). Posted once per episode by the sync sweep "
            "(g-115-8027); the streak resets when the file reconciles."
            % (rel_path, streak, streak * 2)
        )
        # --author names the sync: board-post.sh defaults the author to
        # $MIND_AGENT, the very agent this alert is addressed to, so without it
        # the alert reads as a note the agent wrote to itself.
        proc = subprocess.run(
            bash_cmd(Path(__file__).resolve().parent / "board-post.sh",
                     "--channel", "findings",
                     "--type", "finding",
                     "--author", "owncloud-sync",
                     "--tags", ",".join(tags)),
            input=msg, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
        if proc.returncode == 0:
            return True
        _sync_print("[sync] WARN: conflict-alert board post exit=%d %s"
                    % (proc.returncode, (proc.stderr or "").strip()[:200]),
                    file=sys.stderr)
        return False
    except Exception as e:  # noqa: BLE001 — fail-open by contract
        _sync_print("[sync] WARN: conflict-alert board post failed (%s: %s)"
                    % (e.__class__.__name__, str(e)[:160]), file=sys.stderr)
        return False


def _read_conflict_streaks(p: Path) -> dict:
    """The streaks artifact, or {} when it is absent or unreadable. Fail-open:
    a falsely-empty read restarts counts, which delays an alert but never
    suppresses one."""
    try:
        old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (ValueError, OSError):
        return {}
    return old if isinstance(old, dict) else {}


# The freeze tally (item 57 of the research hub's LLM-call inventory). The
# streaks file above holds only the CURRENT conflict set and forgets a path the
# sweep after it reconciles, so nothing recorded which names freeze again and
# again. /reconcile-owncloud-conflicts ends by telling the agent to file a goal
# for a merge handler when a basename "will keep taking concurrent writes", and
# that judgment rested on the agent's memory of earlier repairs. Each crossing
# of _CONFLICT_STREAK_THRESHOLD from below appends one line here, so
# `mirror-health.sh --refreezes` can name the paths that froze on more than one
# day. Machine-local in RUNTIME_DIR like the streaks file, and bounded: past
# _FREEZE_TALLY_MAX_LINES lines the newest _FREEZE_TALLY_KEEP_LINES are kept.
_FREEZE_TALLY_MAX_LINES = 4000
_FREEZE_TALLY_KEEP_LINES = 2000
_TALLY_THREAD_LOCK = threading.Lock()


def _freeze_tally_path() -> Path:
    return _runtime_dir() / "owncloud-freeze-tally.jsonl"


def _record_freezes(paths) -> None:
    """Append one {"path", "at"} line per path that froze on this sweep.
    Fail-open: a lost line only delays a re-freeze report, so an error warns and
    never reaches the sweep."""
    if not paths:
        return
    at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    p = _freeze_tally_path()
    try:
        with _runtime_file_lock(p, _TALLY_THREAD_LOCK):
            try:
                lines = p.read_text(encoding="utf-8").splitlines()
            except FileNotFoundError:
                lines = []
            lines = [ln for ln in lines if ln.strip()]
            lines += [json.dumps({"path": c, "at": at}) for c in paths]
            if len(lines) > _FREEZE_TALLY_MAX_LINES:
                lines = lines[-_FREEZE_TALLY_KEEP_LINES:]
            _write_runtime_file(p, "\n".join(lines) + "\n")
    except (OSError, ValueError) as e:  # TimeoutError is an OSError
        _sync_print(f"[sync] WARN: freeze tally not saved ({e})",
                    file=sys.stderr)


def _update_conflict_streaks(stats: dict, scope=None) -> None:
    """Increment streaks for this sweep's conflict paths, surface persistent
    ones (>= _CONFLICT_STREAK_THRESHOLD consecutive sweeps), persist the new
    streak map. Fail-open: bookkeeping errors warn and never block the sweep.

    `scope` lists the root dirs this sweep walked; None means it walked them
    all. A key outside the scope keeps its streak and alert marker. Before
    g-115-13023 a scoped sweep (the /stop flush, --root, --agent) saved its own
    conflicts as the whole map, which restarted every other wedge's count and
    re-armed alerts already posted. Each read-modify-write holds a lock beside
    the file, because the flush endpoint's sweep is not serialized with the
    sweep thread; the board posts run between the two holds, never inside one."""
    cur = stats.get("conflict_paths") or []
    p = _conflict_streaks_path()
    try:
        with _runtime_file_lock(p, _STREAKS_THREAD_LOCK):
            old = _read_conflict_streaks(p)
            new = {k: v for k, v in old.items() if isinstance(v, int)
                   and scope is not None
                   and not any(Path(k).is_relative_to(r) for r in scope)}
            new.update({c: int(old.get(c, 0)) + 1 for c in cur})
            froze = sorted(c for c in cur
                           if int(old.get(c, 0)) < _CONFLICT_STREAK_THRESHOLD
                           <= new[c])
            crossings, alerted = _conflict_alert_transitions(old, new)
            # The reserved key goes into the written copy only, so it never
            # reaches a `v >= threshold` comprehension.
            _write_runtime_file(p, json.dumps(
                {**new, _CONFLICT_ALERTED_KEY: alerted} if alerted else new,
                indent=0))
    except OSError as e:  # TimeoutError is an OSError
        _sync_print(f"[sync] WARN: conflict-streaks persist failed: {e}",
              file=sys.stderr)
        return
    _record_freezes(froze)
    persistent = sorted({c for c in cur if new[c] >= _CONFLICT_STREAK_THRESHOLD})
    stats["conflict_persistent"] = persistent
    for k in persistent[:_CONFLICT_PERSISTENT_PRINT_CAP]:
        _sync_print(f"[sync] CONFLICT-PERSISTENT ({new[k]} consecutive sweeps): {k} "
              f"— local and S3 both diverged from baseline; needs "
              f"merge/reconcile (g-115-2268 Gap C)", file=sys.stderr)
    if len(persistent) > _CONFLICT_PERSISTENT_PRINT_CAP:
        _sync_print(f"[sync] CONFLICT-PERSISTENT: ... and "
              f"{len(persistent) - _CONFLICT_PERSISTENT_PRINT_CAP} more",
              file=sys.stderr)
    # : escalate a wedge that OUTLIVES the print threshold from a
    # stderr line nobody captures to a board finding an agent will act on. The
    # log line fires on every crossing whether or not the post lands — that is
    # the belt for the self-referential case where the board itself is the
    # wedged store.
    posted = {}
    for k in crossings:
        if _post_conflict_alert(k, new[k]):
            # Marker set ONLY on a confirmed post, so a failed post retries next
            # sweep instead of being silently swallowed.
            posted[k] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
        _sync_print(f"[sync] CONFLICT-ALERT ({new[k]} consecutive sweeps): {k} "
              f"— crossed alert threshold {_CONFLICT_ALERT_THRESHOLD}; board post "
              f"{'OK' if k in posted else 'FAILED (retry next sweep)'} (g-115-8027)",
              file=sys.stderr)
    stats["conflict_alerted"] = sorted({**alerted, **posted})
    if not posted:
        return
    try:
        with _runtime_file_lock(p, _STREAKS_THREAD_LOCK):
            now = _read_conflict_streaks(p)
            marks = now.get(_CONFLICT_ALERTED_KEY)
            marks = dict(marks) if isinstance(marks, dict) else {}
            # Only a path still in the map gets its marker: one another sweep
            # dropped meanwhile has reconciled, and its next episode alerts.
            marks.update({k: t for k, t in posted.items()
                          if isinstance(now.get(k), int)})
            if marks:
                now[_CONFLICT_ALERTED_KEY] = marks
            _write_runtime_file(p, json.dumps(now, indent=0))
    except OSError as e:
        _sync_print(f"[sync] WARN: conflict-alert markers not saved ({e}); the "
                    "next sweep posts again", file=sys.stderr)


# --- sweep-outcome telemetry sink () ------------------------------
# core/logs/ is gitignored AND core/ is not a sync root, so this sink is
# machine-local by construction — the sync layer never writes through itself
# (a synced telemetry log would join the CAS-conflict class rb-3636/rb-2639).
_SWEEP_STATS_LOG = (Path(__file__).resolve().parents[1] / "logs"
                    / "owncloud-sweep-stats.jsonl")

# Counters that do NOT make a run worth logging on their own: a healthy sweep
# is scanned==in_sync(+skipped_unchanged) and logging it would bury the
# forensic signal under heartbeat noise.
_BORING_STATS = frozenset({"scanned", "in_sync", "skipped_unchanged",
                           "pruned_agents", "pruned_agent_names",
                           "push_paths", "roots_pull_only", "listing", "pass_cpu_s"})

# Self-trim bounds ( fresh-eyes F2): the live 2-min sweep cadence
# logs a line for every active-session push heartbeat (~720/day observed
# 2026-07-17), so the sink grows ~8MB/month unbounded — the .history-regrowth
# class. Trim keeps the newest ~half when the cap is crossed; best-effort.
_SWEEP_LOG_MAX_BYTES = 2_000_000
_SWEEP_LOG_KEEP_BYTES = 1_000_000


# --- error identity capture () -----------------------------------
# The counter alone is not a diagnostic. Measured 2026-08-10 (a fleet box): errors==7
# on 2126 of 2713 rows, a step change with a datable onset — and NOTHING in the
# durable record said WHICH 7 objects, so a durability failure ran 3.5 days with
# a bare integer as its only surviving trace. The per-file detail existed all
# along (every increment site already prints path + exception to stderr) but
# stderr is not captured: daemon.log holds only lifecycle events.
#
# ONE DECLARATION FEEDING BOTH CONSUMERS (guard-1623). The counter and the
# identity list are written by the SAME call, so they cannot drift apart — a
# list that omits items the counter counts is the dangerous half, because it
# yields an all-clear report that names no cause. Never increment
# stats["errors"] directly; call this instead.
#
# Same subsystem as guard-1064 (a summary line disagreeing with its own detail
# lines is a FALSE-CLEAN monitor), one level further out: there the detail
# existed and was unread, here it existed and was not retained.
_ERROR_PATHS_CAP = 40
# : same bound, same rationale, for the push lane.
_PUSH_PATHS_CAP = 40


# --- per-path WARN dedup window ( Part B) -----------------------
# A refused path (the  test-isolation tripwire, or any repeat PUT
# failure) re-raises EVERY sweep, and the WARN line the sweep prints for it
# re-lands in spawn.log every pass. Measured 2026-12-09 on a worker box: 11,162 of
# spawn.log's 11,729 lines (95%) were the SAME 53 tripwire-refused paths under
# a 3-day-old scratch tree, ~210 lines each, ~12/min — enough to push the cap
# marker past the startup declaration and re-file a fleet-config-drift HIGH at
# the next-but-one cap ('s cause, not its symptom).
#
# Dedup the WARN LINE only, per path, per window: the first refusal prints as
# before, and repeats inside the window print NOTHING (still counted and
# still recorded in error_paths — the durable identity list is untouched, so
# guard-1623's counter-vs-identity contract holds). The window is in-memory
# and per-process, so a daemon restart re-arms it; the durable record is the
# source of truth, this only stops the log flood.
#
# WHY THIS SEAM AND NOT THE TRIPWIRE'S RAISE SITE: the tripwire (owncloud_
# backend._assert_not_tempdir_put) is a universal net reached from many runners;
# deduping its raise would need a channel back to the sweep's stats. The sweep's
# OWN WARN print is the one line that actually lands in spawn.log, so that is
# the line to throttle. It is also the seam the brief names ("the sync sweep
# re-logs a path the tripwire refuses").
_REFUSED_WARN_WINDOW_S = 3600.0
_REFUSED_WARN_KEYS_CAP = 512
_refused_warn_lock = threading.Lock()
# {str(path): last_warn_monotonic}. Process-lifetime; the daemon is one
# process, so a restart re-arms the window (accepted: the durable record, not
# this map, is what a reader trusts).
_refused_warn_last: dict = {}


def _warn_refused_path(path, *, stats: dict, exc) -> None:
    """Print the sweep's per-path WARN at most once per _REFUSED_WARN_WINDOW_S.

    Called from the single `except Exception` in _sync_one that prints
    "[sync] WARN: PUT failed for <path>". Records the error in the durable
    error_paths list EVERY time (via _record_error, which the caller still
    calls), so the count and the identity list stay honest; only the stderr
    LINE is throttled. Fail-open: a bookkeeping error here must never stop a
    sweep — it falls back to printing the WARN unthrottled.

    Returns True when the WARN was printed, False when it was suppressed.
    """
    now = time.monotonic()
    key = str(path)
    with _refused_warn_lock:
        last = _refused_warn_last.get(key)
        if last is not None and now - last < _REFUSED_WARN_WINDOW_S:
            return False
        # Bound the map: a pathological run must not grow it unbounded. The
        # tripwire's refusal set is finite and small (measured: 53 paths); the
        # cap is a backstop, and eviction drops the OLDEST stamp so a path that
        # has been quiet longest re-arms first (it is the one most likely to
        # have genuinely resolved).
        if len(_refused_warn_last) >= _REFUSED_WARN_KEYS_CAP:
            oldest = min(_refused_warn_last, key=_refused_warn_last.get)
            _refused_warn_last.pop(oldest, None)
        _refused_warn_last[key] = now
    _sync_print(f"[sync] WARN: PUT failed for {path}: {exc}", file=sys.stderr)
    return True


def _reset_refused_warn_window() -> None:
    """TEST-ONLY: clear the per-path WARN dedup window.

    The window is process-lifetime, so a test that runs repeated sweeps of one
    refused path must reset it to observe the throttle arming and re-arming.
    Production never calls this.
    """
    with _refused_warn_lock:
        _refused_warn_last.clear()


def _record_error(stats: dict, path, exc, *, phase: str) -> None:
    """Count one error AND record which object produced it.

    Bounded at `_ERROR_PATHS_CAP` so a pathological run cannot bloat the
    telemetry line; overflow is COUNTED (`error_paths_truncated`), never
    silently dropped — a truncated list that looks complete would reintroduce
    the very ambiguity this function removes.
    """
    stats["errors"] = stats.get("errors", 0) + 1
    paths = stats.setdefault("error_paths", [])
    if len(paths) < _ERROR_PATHS_CAP:
        paths.append({"path": str(path), "phase": phase,
                      "exc": type(exc).__name__, "msg": str(exc)[:200]})
    else:
        stats["error_paths_truncated"] = \
            stats.get("error_paths_truncated", 0) + 1


def _record_merge_lane_freeze(stats: dict, path, exc) -> None:
    """Record a class-(a) MERGE-PROTECTED freeze on the SAME surface class (b) uses.

    THE TWO FREEZE LANES HAD ONE DETECTOR BETWEEN THEM (g-115-7454). A
    fence-only store (`merge_handler_for` -> None) that both-diverges appends to
    `conflict_paths` at the class-(b) site, which `_update_conflict_streaks`
    turns into the streaks artifact that `mirror_health.classify` reads and
    `agent-watchdog`'s MirrorWedgeProbe auto-files from. A MERGE-PROTECTED store
    whose handler DECLINES surfaced only as an `error [union-merge-push]` line on
    the sweep's stderr — never in the streaks file. So mirror-health could not
    see it, the probe could not see it, and nothing auto-filed it: the file
    stopped propagating to every other box INDEFINITELY while the health surface
    the fleet trusts reported `healthy`. That is guard-1760 in its most expensive
    form — the instrument reports what it RAN, and its silence about the lane it
    cannot read renders identically to a pass.

    ONE DETECTOR, NOT TWO. Routing this lane into the EXISTING artifact is
    deliberate: a second detector is a second thing to drift, and the streaks
    file already has a reader, a threshold, a probe and an auto-filer.

    DISCRIMINATE ON THE EXCEPTION TYPE, NOT THE MESSAGE. The caller's `except`
    catches a merge-handler decline AND a genuine transport fault with equal
    enthusiasm, and only the first is a divergence. Recording a network blip here
    would put a path into an artifact whose verdict text reads "file(s)
    both-diverged" — a true statement about the wrong thing — and an S3 outage
    touches EVERY file, so it would flood the artifact at exactly the moment it
    is least readable. `ConflictError` is the merge lane's own type, so no
    literal-token matching is involved (guard-4432) and a reworded message cannot
    silently disable this.

    A TRANSIENT CANNOT FALSE-POSITIVE, because the threshold is TEMPORAL, not
    per-event. `_update_conflict_streaks` REBUILDS the map from this sweep's
    paths (`{c: old+1 for c in cur}`), so a path absent next sweep is dropped and
    its streak forgotten. A contention-class ConflictError (If-Match lost,
    merge-reconcile retries exhausted) clears on the next pass and stays a
    sub-threshold transient that `classify` reports as healthy; only a genuine
    freeze recurs every sweep and reaches `wedged`. That is why this records the
    whole ConflictError family rather than trying to sort freeze from contention
    at the raise site — the artifact already sorts them, and by the one signal
    that actually distinguishes them: persistence.

    Fail-open, like every other bookkeeping path in this sweep.
    """
    try:
        from owncloud_backend import ConflictError
    except Exception:  # noqa: BLE001 — backend unimportable; nothing to classify
        ConflictError = ()  # type: ignore[assignment]
    if not isinstance(exc, ConflictError):
        return
    stats["merge_lane_frozen"] = stats.get("merge_lane_frozen", 0) + 1
    stats.setdefault("conflict_paths", []).append(str(path))


def _print_error_paths(stats: dict, *, limit: int = 40) -> None:
    """Render the per-error IDENTITY beside the summary's error COUNT.

    The counter and the list are written together by _record_error, but every
    CLI summary printed only the counter while printing the identities of the
    SUCCESSES (push_paths / pulled_files). Quiet when there is nothing to say,
    so a clean run is unchanged.

    Reports the raising code's own exception text and nothing more: an error
    message states what that code path OBSERVED, never a cause, so this must
    not attach a diagnosis (guard-2947, guard-4203).
    """
    paths = stats.get("error_paths") or []
    if not paths:
        return
    for e in paths[:limit]:
        _sync_print(f"           error [{e.get('phase')}] {e.get('path')}: "
                    f"{e.get('exc')}: {e.get('msg')}", file=sys.stderr)
    extra = max(0, len(paths) - limit)
    trunc = stats.get("error_paths_truncated", 0)
    if extra or trunc:
        _sync_print(f"           ... and {extra + trunc} more error(s) not shown",
                    file=sys.stderr)


def _log_sweep_stats(stats: dict, *, source: str,
                     extra_boring: frozenset = frozenset()) -> None:
    """Append one JSON line of sweep/sync-file outcome telemetry to the
    machine-local sink (g-115-2468).

    The union-lane counters (pushed_merged / diverged_merged /
    nobaseline_merged) and the per-file merge_events were previously
    stdout-transient — post-hoc lane attribution (WHICH lane healed WHICH
    store) required forensic snapshots during the
    2026-07-16_cc02-gate-firings-self-heal resolution. One line per
    NON-BORING run keeps the sink small and forensically dense; pure
    in-sync runs are suppressed. Fail-open: telemetry must never break the
    sweep or the PostToolUse push path.
    """
    boring = _BORING_STATS | extra_boring
    interesting = any(
        (len(v) if isinstance(v, (list, dict)) else v)
        for k, v in stats.items() if k not in boring)
    if not interesting:
        return
    try:
        _SWEEP_STATS_LOG.parent.mkdir(parents=True, exist_ok=True)
        try:  # size-capped self-trim (F2) — keep newest tail, whole lines only
            if (_SWEEP_STATS_LOG.exists()
                    and _SWEEP_STATS_LOG.stat().st_size > _SWEEP_LOG_MAX_BYTES):
                data = _SWEEP_STATS_LOG.read_bytes()[-_SWEEP_LOG_KEEP_BYTES:]
                nl = data.find(b"\n")
                _SWEEP_STATS_LOG.write_bytes(data[nl + 1:] if nl >= 0 else data)
        except OSError:
            pass  # trim is best-effort; the append below still fail-opens
        line = json.dumps(
            {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": source,
             **stats}, default=str)
        with open(_SWEEP_STATS_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:  # noqa: BLE001 — telemetry is strictly fail-open
        _sync_print(f"[sync] WARN: sweep-stats telemetry write failed: {e}",
              file=sys.stderr)


# --- durable per-file merge-events log () -------------------------
# The success path's counterpart to the FREEZE path's owncloud-conflict-streaks
# .json: a dedicated, durable, per-file record of every union-merge firing so
# "did the merge lane fire on store X, and when" is answerable post-hoc. Lives
# in mind_api/state (the durable tier), NOT core/logs (machine-local, boring-
# filtered). Reuses the sweep-log size caps for a whole-line self-trim.
def _merge_events_path() -> Path:
    return _runtime_dir() / "owncloud-merge-events.jsonl"


def _persist_merge_event(event: dict) -> None:
    """Append one union-merge event ({ts, file, lane, md5}) as a JSON line to
    the durable merge-events log. Fail-open (mirrors _log_sweep_stats): telemetry
    must NEVER break the sweep or the PostToolUse push path."""
    p = _merge_events_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        try:  # size-capped self-trim — keep newest tail, whole lines only
            if p.exists() and p.stat().st_size > _SWEEP_LOG_MAX_BYTES:
                data = p.read_bytes()[-_SWEEP_LOG_KEEP_BYTES:]
                nl = data.find(b"\n")
                p.write_bytes(data[nl + 1:] if nl >= 0 else data)
        except OSError:
            pass  # trim is best-effort; the append below still fail-opens
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, default=str) + "\n")
    except Exception as e:  # noqa: BLE001 — telemetry is strictly fail-open
        _sync_print(f"[sync] WARN: merge-events persist failed: {e}",
              file=sys.stderr)


# ── Request-scoped carrier identity () ──────────────────────────────
# `_own_sid_carrier_path` below computes its one exempt path from MIND_AGENT +
# MIND_SID. That is right for a CLI sweep run inside a session and wrong inside
# the long-lived daemon, whose environment is the one it was SPAWNED with: it
# names whichever session spawned it, or no session at all. The claim endpoint
# already states this doctrine ("NEVER read os.environ['MIND_SID'] here",
# aspirations_write.py). Measured 2026-09-27 on 10 worker boxes: on the 3 whose
# Body session started after their daemon, the live carrier never reached the
# store, the stranded-claim sweep read it `absent`, released 3 live claims past
# the 120m grace, and a second Body duplicated each goal.
#
# A request handler that knows its caller sets this identity for the duration of
# the request, and the helper computes the one exempt path from it instead of the
# env. The guard-2860 shape is unchanged: still ONE member per request, computed
# from identity and admitted by resolved-path equality, never matched from disk.
# A ContextVar, not an os.environ swap, for the reason storage_backend's
# set_customer gives: each request thread sees only its own value, so concurrent
# pushes cannot read each other's sid or restore the wrong one, and the periodic
# sweep thread never sees it at all (it keeps the env behaviour).
_carrier_identity: "contextvars.ContextVar[tuple[str, str] | None]" = \
    contextvars.ContextVar("ayoai_carrier_identity", default=None)


def set_carrier_identity(agent: str, sid: str) -> "contextvars.Token":
    """Name the session whose carrier the current request may publish. Returns
    a token the caller MUST pass to :func:`reset_carrier_identity` in a
    ``finally``."""
    return _carrier_identity.set((str(agent or "").strip(),
                                  str(sid or "").strip()))


def reset_carrier_identity(token: "contextvars.Token") -> None:
    """Restore the identity the context held before the matching set."""
    _carrier_identity.reset(token)


def _own_sid_carrier_path(be):
    """THIS session's own body-heartbeat carrier, or None. ()

    Returns `(path, prefix, root_path)` when the carrier exists on disk, else
    None.

    "This session" is the request's caller when a handler has named it with
    `set_carrier_identity` (g-375-40), else the process env. The env is only
    right for a process that runs inside the session; see the block above.

    The one file the H4a ownership gate gets structurally wrong. The gate's
    premise — "a non-owner's local copy of a peer file is a stale cache, so
    pushing it clobbers the owner" — is correct for whole-file, one-logical-
    writer-per-agent state (handoff.yaml, working-memory.yaml). It is FALSE for
    a SID-keyed carrier: the writing session id is IN the key, so exactly one
    box can ever write it, it caches nothing, and no peer holds a copy to
    clobber. A worker Body runs, by definition, on a box that does NOT hold the
    agent's runner claim — so the gate suppresses the only file whose entire
    purpose is to let that Body vouch for itself cross-box, in exactly and only
    the case it was built for.

    guard-1562 (loosening a fail-CLOSED gate is the dangerous direction). The
    path is COMPUTED from MIND_AGENT + MIND_SID — never matched from disk —
    so the set of files any caller can reach through this helper has exactly
    ONE member per process, and no glob, prefix, or pattern can widen it. That
    matters concretely: under own-cloud the local tree is a read-through cache,
    so a PEER's carrier can legitimately exist locally as pulled bytes; it
    carries a foreign sid and therefore can never match here. A predicate
    written as `body-heartbeat-*.json` would have admitted it and re-opened the
    exact peer-clobber hole the gate exists to close.

    Writer: heartbeat-tick.sh. Reader: stranded-claim-sweep.py.
    Manifest: session-manifest.yaml `body-heartbeat-*.json`, sync_tier
    continuity.
    """
    identity = _carrier_identity.get()
    if identity is not None:
        agent, sid = identity
    else:
        agent = (os.environ.get("MIND_AGENT") or "").strip()
        sid = (os.environ.get("MIND_SID") or "").strip()
    if not agent or not sid:
        return None
    # Defensive: a sid carrying a path separator would escape the agent dir.
    if "/" in sid or "\\" in sid or sid in (".", ".."):
        return None
    roots = _roots(be, "agents")
    if not roots:
        return None
    root_path, prefix = roots[0]
    p = Path(root_path) / agent / "session" / f"body-heartbeat-{sid}.json"
    return (p, prefix, Path(root_path)) if p.is_file() else None


def _root_gate_allows(root_gate, root_path, prefix) -> bool:
    """Ask the sweep-owner gate whether this daemon may push `root_path` ().
    Fail-OPEN: a gate that raises means "sweep", which is what every sweep did before
    the gate existed — skipping a root silently stops a box's sync, sweeping it twice
    does not."""
    try:
        return bool(root_gate(root_path, prefix))
    except Exception as e:  # noqa: BLE001
        _sync_print(f"[sync] WARN: sweep-owner gate failed for {prefix} (sweeping it): {e}",
                    file=sys.stderr)
        return True


def _walk(root, listing):
    """os.walk(root), with the mtime each folder's own listing gives its files beside their names: (dirpath, dirnames,
    filenames, {name: mtime_ns}). Without ``listing`` it is os.walk and the dict is empty. A symlink, and an entry the
    listing cannot describe, has no mtime there.

    On Windows a listing already holds the mtime, where asking the file is an open of its own: 56 s of CPU in a 99 s pass
    over 239k files (2026-12-15). What the listing cannot tell there: a folder's entry follows the file only once the
    file is next opened or closed (an append through a handle still held stayed out of the listing for 90 s of polls,
    NTFS, 2026-12-15). So sweep()'s caller passes ``listing`` on some passes only, and the others ask every file. On
    POSIX the entry's stat is an lstat of its own, so a listing pass there asks every file as well."""
    if not listing:
        for dirpath, dirnames, filenames in os.walk(root):
            yield dirpath, dirnames, filenames, {}
        return
    stack = [os.fspath(root)]
    while stack:
        folder = stack.pop()
        dirnames, filenames, links, mtimes = [], [], set(), {}
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        is_dir = entry.is_dir()
                    except OSError:
                        is_dir = False
                    (dirnames if is_dir else filenames).append(entry.name)
                    try:
                        if entry.is_symlink():
                            links.add(entry.name)
                        elif not is_dir:
                            mtimes[entry.name] = entry.stat(follow_symlinks=False).st_mtime_ns
                    except OSError:
                        pass
        except OSError:
            continue  # a folder that cannot be listed is left out, as os.walk leaves it out
        yield folder, dirnames, filenames, mtimes
        stack.extend(os.path.join(folder, d) for d in reversed(dirnames) if d not in links)


def sweep(be, *, only_root, dry_run, use_manifest, full, only_agent=None, root_gate=None, listing=False):
    # listing: take "unchanged since its baseline" from the folder listing where it says so (see _walk). Only the daemon's
    # periodic thread passes it, and not on every pass; everything else asks each file for its mtime.
    # root_gate (): optional callable (root_path, prefix) -> bool, passed ONLY by
    # the daemon's periodic sweep thread (owncloud_sweep_owner.SweepOwnerGate.allows).
    # False = another live daemon on this box owns that root's push sweep, so the root is
    # skipped whole: no walk, no push, and for the agents root no carrier or temp-move pass
    # either. None (the CLI, the flush endpoint, tests) sweeps every root, as before.
    owned = _owned_agents(be=be)   # H4a: agent dirs this machine owns (None=all)
    # : the tenure stamps come from a SEPARATE call, deliberately, and
    # NOT from a combined `_owned_claims` unpack here. sweep() consulting
    # `_owned_claims` directly BYPASSES the `_owned_agents` seam that callers and
    # tests substitute — measured: it silently broke
    # test_owncloud_sid_carrier_carveout's monkeypatch, which then exercised a
    # real claim read instead of the injected ownership. Ownership must keep
    # flowing through the one function everything else overrides.
    #
    # Only resolved when this box owns something — on a local backend or a
    # conservative-degrade sweep there is no interim peer holder to defend
    # against, and {} is the fail-OPEN value.
    holder_since_by_agent = _holder_since_map(be=be) if owned else {}
    # H4b/H4c: the flag _sync_one reads as "cannot prove local authority". The
    # periodic sweep NEVER knows per-file authorship (unlike sync_file, which
    # fires right after THIS machine wrote the file). It must therefore DEFER
    # no-baseline / uncomparable content whenever local authority is unprovable:
    #   - multi-machine (original H4b): a peer may own the file; AND
    #   - own-cloud (H4c, ): S3 is the authoritative store and local
    #     files are caches / lazy-rehydrations. A transplant re-runs init-mind,
    #     which writes ~29 default meta files locally with NO baseline; pushing
    #     those over the learned S3 state would CLOBBER it. S3-ABSENT still
    #     pushes (first bootstrap) — _sync_one's S3-absent branch never reaches
    #     this guard. The real-time sync_file path proves authorship and keeps
    #     passing multi_machine=False, so genuine local writes still mirror.
    # own-cloud is checked first (cheap env read) so the common fleet path skips
    # the _multi_machine() DDB scan; the result is identical (own-cloud always
    # implies multi-machine now that _owned_agents returns a set for it).
    # own_cloud ALSO gates the  deterministic reconcile in _sync_one:
    # under own-cloud S3 is authoritative so a diverged no-baseline cache is
    # PULLED (not skipped-forever); a pure local-backend MACHINE_MULTI test is
    # NOT own-cloud, so it keeps the conservative skip.
    own_cloud = (os.environ.get("STORAGE_BACKEND", "local").strip().lower()
                 == "own-cloud")
    mm = own_cloud or _multi_machine()
    stats = {"scanned": 0, "in_sync": 0, "pushed": 0, "would_push": 0,
             "conflicts": 0, "errors": 0, "skipped_unchanged": 0,
             "stale_skipped": 0, "diverged_skipped": 0, "nobaseline_skipped": 0,
             "nobaseline_reconciled": 0,
             "multipart_deferred": 0, "pruned_agents": 0, "push_paths": [],
             # Eagerly present so ABSENT means "row written by a build older
             # than " and EMPTY means "this run had no errors" —
             # two states the bare counter could never separate.
             "error_paths": [],
             # Names behind the pruned_agents count. The count alone tells a
             # caller that SOME agent dir is unpushable from this box; only the
             # names tell it WHICH — which is what an operator needs to know
             # whether the dir they just wrote to is the stranded one
             # (guard-1579). Kept in _BORING_STATS so a healthy pruning sweep
             # does not become "interesting" and log every 2 minutes.
             "pruned_agent_names": [],
             # Prefixes of the roots the sweep-owner gate skipped this pass
             # (). Kept in _BORING_STATS: a pilot clone that never owns
             # world/meta would otherwise log a row every tick.
             "roots_pull_only": [],
             # Which kind of pass this was, and the CPU its thread spent on it (set before the row is logged).
             "listing": bool(listing and not full), "pass_cpu_s": None}
    began_cpu = time.thread_time()
    # Manifest saves this process lost since its last sweep, through this
    # pass's own save below ().
    stats["manifest_saves_lost"] = _take_manifest_saves_lost()
    # Load the manifest whenever it is enabled — even on --full. --full disables
    # only the MTIME-skip optimization (the `not full` guard below); it must keep
    # the per-file content BASELINE so the stale-cache classifier still works.
    # (--full is the dangerous path: it re-HEADs unchanged-local files, which on a
    # second machine are caches a peer may have moved — without the baseline it
    # would clobber them.) An unreadable manifest stops the pass ().
    manifest = _load_pass_manifest(stats, "sweep") if use_manifest else {}
    if manifest is None:
        if not dry_run:
            _log_sweep_stats(stats, source="sweep")
        return stats
    new_manifest = dict(manifest)
    for root_path, prefix in _roots(be, only_root):
        if not root_path.exists():
            _sync_print(f"[sync] root absent (skipped): {root_path}", file=sys.stderr)
            continue
        if root_gate is not None and not _root_gate_allows(root_gate, root_path, prefix):
            stats["roots_pull_only"].append(prefix)
            continue
        top = os.fspath(root_path)  # every dirpath the walk yields starts with it
        for dirpath, dirnames, filenames, listed in _walk(root_path, listing and not full):
            dirnames[:] = [d for d in dirnames if not _is_excluded_dir(d)]
            # H4a: at the agents-root level, prune agent dirs this machine does
            # NOT own — the local copy of a peer's dir is a stale cache of THEIR
            # machine's S3 writes, and pushing it would clobber the peer.
            if (prefix == "agents" and Path(dirpath) == root_path
                    and (owned is not None or only_agent is not None)):
                keep = list(dirnames)
                # owned-prune: never push a peer's dir (None=own-all => no prune).
                if owned is not None:
                    keep = [d for d in keep if d in owned]
                # per-agent scope (§6 /stop flush): narrow to exactly one agent
                # dir. Applied AFTER the owned-prune so an unowned --agent target
                # yields an empty walk (it was already dropped above) — never a
                # peer clobber, even if --agent names a dir this machine does not
                # own. guard-675: agents/<X>/ subdirs in _EXCLUDE_DIRS are still
                # walk-pruned at deeper levels by the dirnames filter above.
                if only_agent is not None:
                    keep = [d for d in keep if d == only_agent]
                stats["pruned_agents"] += len(dirnames) - len(keep)
                # Order-stable, dedup-free: dirnames is one os.walk level, so a
                # name cannot repeat within it. Derived from the SAME keep list
                # the count uses, so the name list can never disagree with the
                # count it is supposed to explain.
                _kept = set(keep)
                stats["pruned_agent_names"].extend(
                    d for d in dirnames if d not in _kept)
                dirnames[:] = keep
            # Session redesign: prune <agent>/session/scratch/ — the machine-local
            # ad-hoc workspace — so the walk never descends into it. session/
            # itself IS walked now (sync-by-default per the manifest).
            if prefix == "agents" and os.path.basename(dirpath) == "session":
                dirnames[:] = [d for d in dirnames if d != "scratch"]
            # One temp home (2026-11-09): prune <agent>/temp/scratch/ too — the
            # same scope _is_machine_local gives it (exactly <agent>/temp, never a
            # deeper dir that happens to be named temp).
            if (prefix == "agents" and os.path.basename(dirpath) == "temp"
                    and os.path.dirname(os.path.dirname(dirpath)) == top):
                dirnames[:] = [d for d in dirnames if d != "scratch"]
            # Per file, one lstat answers both the symlink test and the mtime, and
            # the key comes from the walk's own strings: dirpath is `top` plus
            # separator-joined names, so the slice is relative_to(root_path).
            # is_symlink() + stat() + relative_to() took 34 s of CPU per pass over
            # the 41k-file world on a Windows box and this shape 15.5 s, with the
            # same (key, mtime) for every file (measured 2026-10-29, ).
            rel_dir = dirpath[len(top):].lstrip(os.sep).replace(os.sep, "/")
            for fn in filenames:
                full_path = Path(dirpath) / fn
                if _is_machine_local(fn, prefix, full_path=full_path,
                                     root_path=root_path):
                    continue
                rel_key = f"{prefix}/{rel_dir}/{fn}" if rel_dir else f"{prefix}/{fn}"
                base_mtime, base_md5 = _manifest_entry(manifest.get(rel_key))
                mtime_ns = listed.get(fn)
                if mtime_ns is None or mtime_ns != base_mtime:  # only "unchanged" is taken from the listing
                    try:
                        st = os.lstat(long_path(full_path))
                    except OSError:
                        st = None  # gone mid-walk: scanned with no mtime, as before
                    if st is not None and stat.S_ISLNK(st.st_mode):
                        continue
                    mtime_ns = st.st_mtime_ns if st is not None else None
                stats["scanned"] += 1
                # manifest skip: unchanged (same mtime) since last confirmed sync
                if (not full and use_manifest and mtime_ns is not None
                        and base_mtime == mtime_ns):
                    stats["skipped_unchanged"] += 1
                    if not dry_run:  # : a node whose baseline has no snapshot yet
                        _merge_base_backfill(full_path, rel_key, base_md5, stats)
                    continue
                stale_pulled_before = stats.get("stale_pulled", 0)
                adopted_before = stats.get("version_adopted", 0)
                new_md5 = _sync_one(be, full_path, dry_run=dry_run, stats=stats,
                                    baseline_md5=base_md5, multi_machine=mm,
                                    own_cloud_authority=own_cloud,
                                    holder_since_by_agent=holder_since_by_agent)
                # Record {mtime, md5} only when a baseline was confirmed (pushed
                # or in_sync). Skips/conflicts return None -> keep the old
                # baseline so the next sweep re-evaluates instead of trusting a
                # stale cache.
                if not dry_run and mtime_ns is not None and new_md5 is not None:
                    # Gap B stale-pull (or a  version adopt) rewrote
                    # THIS local file — re-stat so the manifest mtime matches the
                    # pulled bytes (a stale pre-pull mtime would force a spurious
                    # re-HEAD next sweep).
                    if (stats.get("stale_pulled", 0) > stale_pulled_before
                            or stats.get("version_adopted", 0) > adopted_before):
                        try:
                            mtime_ns = long_path(full_path).stat().st_mtime_ns
                        except OSError:
                            pass
                    new_manifest[rel_key] = {"mtime": mtime_ns, "md5": new_md5}
                    _merge_base_backfill(full_path, rel_key, new_md5, stats)  # 
    # : publish THIS session's OWN body-heartbeat carrier even when the
    # H4a owned-prune above dropped its agent dir.
    #
    # NOTE THE SHAPE: the gate's predicate is NOT relaxed and the walk admits
    # nothing new. This pushes ONE path computed from MIND_AGENT + MIND_SID
    # (see _own_sid_carrier_path for the guard-1562 reasoning). Deciding
    # per-encountered-file whether something is exempt is the operation that can
    # go wrong; naming a single path outright cannot.
    #
    # Skipped entirely when the agent IS owned — the walk already pushed it, and
    # a second _sync_one would only re-HEAD the same key.
    #
    # : SCOPED BY BOTH of sweep()'s scoping params. DO NOT INLINE a
    # second predicate — the root test below must match the propagate_temp_moves
    # gate (`if only_root in (None, "agents")`, ~35 lines down, the other
    # post-walk pass) exactly; they are twins and must not drift (guard-130).
    # Both shapes are production-reachable from main(): `--root world|meta` sets
    # only_root to a non-"agents" value, and `--agent NAME` sets only_agent
    # non-None. only_agent is tested INSIDE rather than in this outer condition
    # because _cagent does not exist until _own_sid_carrier_path(be) has run;
    # keeping the cheap root check first also lets a world-scoped sweep skip the
    # carrier-path computation entirely.
    # : an agents root the sweep-owner gate skipped is not this daemon's to
    # push, carrier included; the temp-move pass below carries the same test.
    if (owned is not None and only_root in (None, "agents")
            and "agents" not in stats["roots_pull_only"]):
        _carrier = _own_sid_carrier_path(be)
        if _carrier is not None:
            _cpath, _cprefix, _croot = _carrier
            _cagent = _cpath.relative_to(_croot).parts[0]
            if (_cagent not in owned
                    and (only_agent is None or only_agent == _cagent)):
                _crel = f"{_cprefix}/{_cpath.relative_to(_croot).as_posix()}"
                _cbase_mtime, _cbase_md5 = _manifest_entry(manifest.get(_crel))
                # multi_machine=False: this box IS the authoritative writer for
                # this key (our sid is in it), the same reasoning sync_file uses
                # when it fires right after a local write.
                _cmd5 = _sync_one(be, _cpath, dry_run=dry_run, stats=stats,
                                  baseline_md5=_cbase_md5, multi_machine=False,
                                  own_cloud_authority=own_cloud,
                                  holder_since_by_agent=holder_since_by_agent)
                if _cmd5 is not None:
                    stats["own_carrier_pushed"] = (
                        stats.get("own_carrier_pushed", 0) + 1)
                    if not dry_run:
                        try:
                            new_manifest[_crel] = {
                                "mtime": _cpath.stat().st_mtime_ns,
                                "md5": _cmd5}
                        except OSError:
                            pass
    #  Gap C: surface persistent conflicts (>= N consecutive sweeps)
    # and persist the streak map. Real sweeps only — a dry-run must not mutate
    # the machine-local streak state. A scoped sweep names the roots it walked,
    # with agents narrowed to only_agent as the walk narrows it ().
    if not dry_run:
        scope = None
        # : a root the gate skipped was not walked, so its streaks stay.
        if (only_root is not None or only_agent is not None
                or stats["roots_pull_only"]):
            scope = [r / only_agent if p == "agents" and only_agent is not None
                     else r for r, p in _roots(be, only_root)
                     if p not in stats["roots_pull_only"]]
        _update_conflict_streaks(stats, scope=scope)
    if not dry_run and use_manifest:
        _commit_manifest(new_manifest, manifest)
    stats["manifest_saves_lost"] += _take_manifest_saves_lost()
    #  part 2: temp/ move-propagation. Runs AFTER the walk + manifest
    # save as a STANDALONE pass — it only issues remote HEAD/DELETE calls and
    # never reads-merges-rewrites a local file, so it adds zero length to the
    # unlocked read->merge->PUT->local-rewrite window zeta flagged in
    # msg-20260711-205747-zeta-3102.
    #
    # TWIN (guard-130): this root gate is mirrored by the  own-carrier
    # push above (~35 lines up), the other post-walk pass. Both post-walk passes
    # honor only_root + only_agent identically — change one, change the other.
    if only_root in (None, "agents") and "agents" not in stats["roots_pull_only"]:
        stats["temp_move_propagation"] = propagate_temp_moves(
            be, dry_run=dry_run, owned=owned, only_agent=only_agent)
    stats["pass_cpu_s"] = round(time.thread_time() - began_cpu, 1)
    if not dry_run:
        _log_sweep_stats(stats, source="sweep")
    return stats


def propagate_temp_moves(be, *, dry_run=False, owned=None, only_agent=None):
    """Propagate local temp/ drains to the store: delete the remote ROOT key
    agents/<agent>/temp/<name> when the local drained/<name> twin exists.

    g-115-2122 part 2. The sync layer has no move propagation, so a local
    drain (mv temp/<name> -> temp/drained/<name>) leaves the remote root key
    forever; pull_temp's drained-twin veto (part 1) stops the resurrection
    treadmill but the stale key still accumulates. A move is copy+delete —
    the drained copy IS the archive, so deleting the root twin satisfies
    archive-before-delete.

    Safety predicate, in order:
      1. Only agents this machine OWNS (same single-runner claims the sweep
         push uses) — a peer's drained/ state is not this box's authority.
      2. Only root keys whose basename exists in the LOCAL drained/ dir
         (a genuine live root doc with no drained twin is NEVER touched).
      3. Newer-than guard: skip when the remote root's LastModified is newer
         than the local drained twin's drain-floor (max of st_mtime/st_ctime
         — on Linux the rename updates ctime, approximating drain time; on
         Windows ctime is creation time and the guard degrades to file
         times). Single-runner-per-agent + ISO-timestamped temp filenames
         make a post-drain same-name peer push contrived; the guard is
         belt-and-suspenders, predicate 2 is the archive guarantee.

    No-op unless the backend exposes delete_object (own-cloud only —
    LocalBackend has no remote root twins to clean)."""
    stats = {"agents_checked": 0, "candidates": 0, "deleted": 0,
             "would_delete": 0, "skipped_remote_newer": 0, "errors": 0,
             "deleted_keys": []}
    if not hasattr(be, "delete_object"):
        return stats
    agents_roots = _roots(be, "agents")
    if not agents_roots:
        return stats
    agents_root = agents_roots[0][0]
    if not agents_root.exists():
        return stats
    if owned is None and os.environ.get("STORAGE_BACKEND", "local")\
            .strip().lower() == "own-cloud":
        owned = _owned_agents(be=be)
    for agent_dir in sorted(p for p in agents_root.iterdir() if p.is_dir()):
        agent = agent_dir.name
        if only_agent is not None and agent != only_agent:
            continue
        if owned is not None and agent not in owned:
            continue
        local_drained = agent_dir / "temp" / "drained"
        if not local_drained.is_dir():
            continue
        try:
            drained = {p.name: p for p in local_drained.iterdir()
                       if p.suffix in (".md", ".json")}
        except OSError:
            continue
        if not drained:
            continue
        stats["agents_checked"] += 1
        temp_dir = agent_dir / "temp"
        try:
            children = be.list_dir(temp_dir)
        except Exception as e:  # noqa: BLE001 — enumeration is best-effort
            _record_error(stats, temp_dir, e, phase="temp-move-list")
            _sync_print(f"[sync] temp-move-propagation list_dir failed for "
                  f"{agent}: {e}", file=sys.stderr)
            continue
        for name in children:
            # Extension routing mirrors pull_temp: only *.md/*.json are root
            # working docs; anything else is a subdir (drained/) or ephemera.
            if not (name.endswith(".md") or name.endswith(".json")):
                continue
            twin = drained.get(name)
            if twin is None:
                continue  # live root doc — never touched
            stats["candidates"] += 1
            try:
                st = twin.stat()
                drain_floor = max(st.st_mtime, st.st_ctime)
                remote_lm = None
                if hasattr(be, "head_last_modified"):
                    remote_lm = be.head_last_modified(temp_dir / name)
                if remote_lm is not None and remote_lm > drain_floor + 1.0:
                    stats["skipped_remote_newer"] += 1
                    continue
                if dry_run:
                    stats["would_delete"] += 1
                    continue
                if be.delete_object(temp_dir / name):
                    stats["deleted"] += 1
                    stats["deleted_keys"].append(
                        f"agents/{agent}/temp/{name}")
            except Exception as e:  # noqa: BLE001 — per-key isolation
                _record_error(stats, temp_dir / name, e, phase="temp-move-delete")
                _sync_print(f"[sync] temp-move-propagation delete failed for "
                      f"agents/{agent}/temp/{name}: {e}", file=sys.stderr)
    return stats


_PURGE_PROPAGATE_KEY_CAP = 200  # bound deleted_keys in the stats (errors are
                                # bounded separately by _record_error's own cap)


def propagate_temp_deletes(be, paths, *, dry_run=False, owned=None):
    """Delete the S3 objects for temp/ files a purge has removed locally.

    g-115-6196. temp-drain-purge.sh deleted only from the local filesystem
    while agents/ is a configured sync root, so every purged file survived
    as an object in the authoritative store (measured: 23,125 objects /
    3.33 GB for one agent against a 31-file local tree). propagate_temp_moves
    above covers the MOVE case via the drained-twin predicate; a purge is a
    delete WITHOUT a twin, so the only party that knows the doomed set is
    the purge itself — it passes that set here.

    Scope guard: only absolute paths under <agents_root>/<agent>/temp/ are
    accepted; anything else counts refused_out_of_scope and never reaches
    the backend. That keeps the primitive purge-shaped (an owner cleaning
    its own scratch — the archive-before-delete.md scope exemption) and
    makes a caller bug or a fixture-dir test run structurally incapable of
    deleting a non-temp key. Recovery layer: the bucket is versioned —
    delete_object writes a delete marker and noncurrent versions persist
    until lifecycle expiry (see its docstring).

    No twin predicate and no newer-than guard, deliberately: the caller
    just deleted (or holds the enumerated doomed set for) the local file,
    so a remote-newer check would compare against a tombstone;
    single-runner-per-agent makes a concurrent same-name peer push
    contrived, and the versioned bucket bounds the loss even then.

    Ownership gate (mirrors propagate_temp_moves predicate 1): only agents
    this machine OWNS per the single-runner claim. A WORKER box's local
    temp files never reach S3 (sync_file/sweep H4a peer_agent skip), so
    the S3 objects under a peer-owned agent's temp/ prefix are the OWNER
    box's writes — a worker purging its local read-through cache must not
    delete them out from under the owner (whose mtime manifest would not
    re-push an unchanged file). On a claim-less worker box owned is empty
    and every path counts refused_not_owned: the S3 half of a purge is an
    owner-box act, which is also where the residue accumulates (only owner
    boxes push temp/ to S3 in the first place).
    """
    # Error identity lives in error_paths via _record_error, never in a
    # parallel list of my own: a second error list is exactly the
    # counter-vs-identity drift guard-1623 /  forbids (pinned by
    # test_owncloud_sweep_stats_log.py's whole-module source guard).
    stats = {"requested": 0, "deleted": 0, "would_delete": 0,
             "already_absent": 0, "refused_out_of_scope": 0,
             "refused_not_owned": 0, "dirs": 0, "errors": 0,
             "deleted_keys": []}
    if not hasattr(be, "delete_object"):
        stats["skipped"] = "backend has no delete_object"
        return stats
    agents_roots = _roots(be, "agents")
    if not agents_roots:
        stats["skipped"] = "no agents root configured"
        return stats
    agents_root = agents_roots[0][0].resolve()
    if owned is None and os.environ.get("STORAGE_BACKEND", "local")\
            .strip().lower() == "own-cloud":
        owned = _owned_agents(be=be)
    for raw in paths:
        raw = str(raw).strip()
        if not raw:
            continue
        stats["requested"] += 1
        p = Path(raw)
        try:
            resolved = p.resolve()
            rel = resolved.relative_to(agents_root)
        except (ValueError, OSError):
            stats["refused_out_of_scope"] += 1
            continue
        parts = rel.parts
        if len(parts) < 3 or parts[1] != "temp":
            stats["refused_out_of_scope"] += 1
            continue
        if owned is not None and parts[0] not in owned:
            stats["refused_not_owned"] += 1
            continue
        # A trailing slash on the RAW line marks a purged DIRECTORY (Lane 3).
        # Detected on the raw string because Path() normalization strips it.
        # Dirs are propagated by S3-PREFIX LISTING, never by a local walk: the
        # store holds only what the owner box pushed, so a 153k-file
        # local-only scratch dir (measured: npmci-probe/, 0 S3 objects) costs
        # one empty LIST here where a local enumeration hung the purge in
        # O(N^2) bash string appends.
        if raw.endswith("/"):
            stats["dirs"] += 1
            if not hasattr(be, "iter_paths_under"):
                continue
            try:
                for sub in be.iter_paths_under(resolved):
                    sub_rel = "agents/" + sub.relative_to(agents_root).as_posix()
                    if dry_run:
                        stats["would_delete"] += 1
                        continue
                    try:
                        if be.delete_object(sub):
                            stats["deleted"] += 1
                            if len(stats["deleted_keys"]) < _PURGE_PROPAGATE_KEY_CAP:
                                stats["deleted_keys"].append(sub_rel)
                        else:
                            stats["already_absent"] += 1
                    except Exception as e:  # noqa: BLE001 — per-key isolation
                        _record_error(stats, sub, e, phase="purge-delete")
                        _sync_print(f"[sync] purge-propagation delete failed "
                              f"for {sub_rel}: {e}", file=sys.stderr)
            except Exception as e:  # noqa: BLE001 — per-dir isolation
                _record_error(stats, resolved, e, phase="purge-prefix-list")
                _sync_print(f"[sync] purge-propagation prefix list failed for "
                      f"agents/{rel.as_posix()}/: {e}", file=sys.stderr)
            continue
        if dry_run:
            stats["would_delete"] += 1
            continue
        try:
            if be.delete_object(resolved):
                stats["deleted"] += 1
                if len(stats["deleted_keys"]) < _PURGE_PROPAGATE_KEY_CAP:
                    stats["deleted_keys"].append("agents/" + rel.as_posix())
            else:
                stats["already_absent"] += 1
        except Exception as e:  # noqa: BLE001 — per-key isolation
            _record_error(stats, resolved, e, phase="purge-delete")
            _sync_print(f"[sync] purge-propagation delete failed for "
                  f"agents/{rel.as_posix()}: {e}", file=sys.stderr)
    return stats


def _read_purge_paths(timeout_s=None):
    """Paths for --purge-propagate from stdin -> (paths, None) or (None, why).

    Stdin is the flag's ONLY input channel, so a feed that is absent is a
    usage error, never an empty job (g-374-44). Three shapes, one refusal each:
    a terminal, EOF with no path on it, and a stdin that never reaches EOF — an
    inherited descriptor nobody writes to, measured as a 45-minute hang on a
    unix socket. isatty() cannot see that last shape (guard-3393), so the read
    runs in a daemon thread with a deadline, as experience.py
    _read_optional_stdin does. That input is optional and degrades to empty;
    this one is mandatory, so the same timeout is a refusal. A producer that is
    genuinely slow to finish raises PURGE_PROPAGATE_STDIN_TIMEOUT_S (default
    10s; the refusal names it).
    """
    if sys.stdin is None or sys.stdin.isatty():
        return None, "stdin is a terminal"
    if timeout_s is None:
        timeout_s = float(os.environ.get("PURGE_PROPAGATE_STDIN_TIMEOUT_S", "10"))
    import threading
    box = {"data": "", "err": None, "done": False}

    def _reader():
        try:
            box["data"] = sys.stdin.read()
        except Exception as e:  # noqa: BLE001 — reported below, never swallowed
            box["err"] = e
        finally:
            box["done"] = True

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    t.join(timeout_s)
    if not box["done"]:
        return None, (f"stdin delivered no EOF within {timeout_s:g}s (raise "
                      "PURGE_PROPAGATE_STDIN_TIMEOUT_S if the producer is slow)")
    if box["err"] is not None:
        return None, f"stdin could not be read ({box['err']!r})"
    paths = [ln for ln in box["data"].splitlines() if ln.strip()]
    if not paths:
        return None, "stdin held no path"
    return paths, None


# --- single-file mode (the PostToolUse hook) -------------------------------
def sync_file(be, target: Path, *, dry_run, stats_out=None) -> int:
    # stats_out (optional dict): filled with the outcome so daemon callers
    # (POST /v1/admin/owncloud-sync-file, ) can report pushed vs
    # skipped-and-why without a second code path. Callers passing nothing are
    # unchanged (CLI --file keeps the bare int rc contract).
    def _skip(reason):
        if stats_out is not None:
            stats_out["reason"] = reason
        return 0
    target = target.resolve()
    # under a governed root?
    prefix = None
    matched_root = None
    for root_path, pfx in be._roots:
        try:
            target.relative_to(root_path)
            prefix = pfx
            matched_root = Path(root_path)
            break
        except ValueError:
            continue
    if prefix is None:
        # Not governed (core/, .claude/, product repos are git-synced, not S3).
        return _skip("not_governed")
    # : the dir half of the never-pushed set. The sweep walk-prunes
    # _EXCLUDE_DIRS before _is_machine_local ever sees a file (as
    # refresh_would_clobber does); checked before H4a so a peer box's session
    # scratch answers machine_local (by design), not peer_agent.
    if any(_is_excluded_dir(seg) for seg in target.relative_to(matched_root).parts[:-1]):
        return _skip("machine_local")
    if _is_machine_local(target.name, prefix, full_path=target, root_path=matched_root):
        return _skip("machine_local")
    # H4a: never push a PEER agent's file — its local copy is a stale cache of
    # the owning machine's S3 writes (this machine does not run that agent).
    owned = _owned_agents(be=be)
    if prefix == "agents" and owned is not None and matched_root is not None:
        parts = target.relative_to(matched_root).parts
        if parts and parts[0] not in owned:
            # : ONE exemption — THIS session's own body-heartbeat
            # carrier. Exact-path equality against a path computed from
            # MIND_AGENT + MIND_SID, never a glob: a peer's carrier sitting
            # here as a pulled read-through cache carries a foreign sid and so
            # can never match. Both publication paths need this or the fix is
            # half-applied (the sweep's is above, after the walk).
            _own_carrier = _own_sid_carrier_path(be)
            if not (_own_carrier is not None
                    and target.resolve() == _own_carrier[0].resolve()):
                return _skip("peer_agent")
    if not long_path(target).exists() or long_path(target).is_dir():
        return _skip("missing_or_dir")
    stats = {"scanned": 1, "in_sync": 0, "pushed": 0, "would_push": 0,
             "conflicts": 0, "errors": 0, "stale_skipped": 0,
             "diverged_skipped": 0, "nobaseline_skipped": 0,
             "multipart_deferred": 0, "push_paths": [], "error_paths": []}
    #  (2026-09-15): pass the manifest baseline. Without it
    # `s3_at_baseline` is structurally False inside _sync_one, so the terminal
    # push gate routed EVERY push of an object S3 already held into the
    # union-merge lane — and the tree-node section-union has no base, so any
    # in-place edit under an UNCHANGED remote was refused as a same-heading
    # divergence (measured bravo 2026-09-15: 7 of 8 Edit-tool writes to
    # one node refused, 54 of 111 hook pushes since 09-04; the 120 s sweep,
    # which does pass the baseline, landed every one of them two minutes later
    # through the fenced mirror_put). With the baseline this lane classifies
    # exactly as the sweep does:
    #   remote == baseline, local changed  -> fenced mirror_put (lands now)
    #   both moved since the baseline      -> union merge, as before
    #   local == baseline, remote moved    -> stale skip (never clobber a peer)
    #   no manifest entry / unreadable     -> baseline None, behaviour unchanged
    # sync_file still does not STAMP a baseline itself: the backend's
    # _stamp_manifest_baseline does that after every successful put, which is
    # what makes the fast path self-sustaining across rapid successive edits.
    # Same key shape as sweep()'s rel_key and the backend's _rel(). Pinned by
    # tests/test_sync_file_baseline_fast_path_g115_8029.py.
    baseline_md5 = None
    if matched_root is not None:
        try:
            rel_key = f"{prefix}/{target.relative_to(matched_root).as_posix()}"
            # Strict, so an unparseable manifest prints the WARN below instead
            # of reading as a silent no-baseline ().
            _, baseline_md5 = _manifest_entry(
                _load_manifest_strict().get(rel_key))
        except Exception as e:  # noqa: BLE001 — fail-open: no baseline == pre-fix lane
            _sync_print(f"[sync] WARN: manifest baseline unreadable for {target}: "
                        f"{e} (taking the no-baseline lane)", file=sys.stderr)
            baseline_md5 = None
    # Single-file mode fires from the PostToolUse hook AFTER this machine wrote
    # the file -> local IS authoritative -> push (multi_machine=False so the
    # no-baseline conservative skip never suppresses a genuine local write).
    _sync_one(be, target, dry_run=dry_run, stats=stats,
              baseline_md5=baseline_md5, multi_machine=False)
    if stats["pushed"]:
        _sync_print(f"[sync] pushed {target}")
    elif stats["would_push"]:
        _sync_print(f"[sync] would push {target}")
    if stats_out is not None:
        stats_out.update(stats)
    # Telemetry (): plain pushes are the NORMAL PostToolUse path and
    # would flood the sink — log single-file runs only when something beyond a
    # clean push happened (merge lanes, conflicts, errors, stale/diverged).
    if not dry_run:
        _log_sweep_stats(stats, source="sync_file",
                         extra_boring=frozenset({"pushed", "would_push"}))
    return 1 if stats["errors"] else 0


def _snapshot_before_pull(full: Path, *, summary: str | None = None) -> None:
    """Best-effort .history snapshot of local bytes at an authoritative-overwrite
    seam (g-115-1928).

    Default use: local bytes about to be clobbered by an S3-authoritative PULL.
    `summary` overrides the .history label so the SAME snapshot primitive can
    also receipt the g-115-2820 local-wins PUSH (where local is the winner made
    canonical, not the clobbered side) — see _sync_one's both-diverged branch.

    Fires ONLY on the no-baseline + local-differs branches (_pull_one's
    "S3-authoritative at bind" and _sync_one's g-328-22 reconcile) — the one
    shape where a pull can destroy content nothing else holds: no manifest
    baseline proves the local bytes were ever reconciled with S3, so they may
    be an unpushed authored write. Canonical incident: the g-115-1807
    world-script fix was pulled over with NO snapshot anywhere, making the
    loss unrecoverable (re-derived from tests + experience traces,
    g-115-1923). The local==baseline pull branch does NOT snapshot — those
    bytes equal the last reconciled content, so nothing unique is lost.

    Cost is bounded: the CAS-delta history store dedups content and
    _prune_to_cap bounds per-file snapshot counts, and save_history's
    blacklist already skips high-churn no-restore-value files. A fresh
    2nd-machine transplant (thousands of no-baseline reconciles of clone
    defaults) pays one dedup'd snapshot per file once.

    Fail-open by contract: the pull IS the designed reconcile; a snapshot
    failure prints a WARN and never blocks it. Lazy import keeps _fileops
    off this module's import path for the common no-pull sweeps, and makes
    the seam monkeypatchable in tests.
    """
    try:
        from _fileops import resolve_base_dir, save_history
        base = resolve_base_dir(full)
        if base is None:
            return
        save_history(
            full, base, "owncloud-sync",
            summary=summary or ("pre-pull snapshot: S3-authoritative overwrite of "
                                "no-baseline local (g-115-1928)"))
    except Exception as e:  # noqa: BLE001 — insurance must never block the pull
        print(f"[pull] WARN: pre-pull history snapshot failed for {full}: {e}",
              file=sys.stderr)


# --- continuity pull (machine-move resume) ---------------------------------
def _pull_one(be, full: Path, *, dry_run: bool, stats: dict, baseline_md5=None):
    """Inverse of _sync_one — HEAD-compare one continuity file and decide
    pull (S3 -> local) / skip. Returns the md5 to record as the new baseline (on
    pull or in-sync), or None when nothing was written.

    The pull is the read-side complement of the H4b sweep: at /start on a new
    machine, S3 holds the last machine's flushed continuity state and the local
    copy is stale/absent. But we must NEVER clobber a local file that carries
    UNPUSHED local writes (the same-machine crash-restart case), so the
    `baseline_md5` (content this machine last reconciled with S3, from the
    manifest) gates the overwrite — symmetric to _sync_one's stale/conflict
    guards:

      S3 absent                          -> nothing to pull           (skip)
      local absent                       -> S3 is the only copy       (pull)
      local == S3                        -> already current           (skip, baseline)
      local == baseline, S3 != baseline  -> peer/other machine wrote  (PULL)
      local != baseline (any S3)         -> local has unpushed writes -> DO NOT
                                            clobber (the sweep pushes it)  (skip)
      no baseline + local present+differs-> S3-authoritative at bind   (PULL, logged)
      S3 ETag multipart (uncomparable)   -> cannot classify -> defer   (skip)

    CRITICAL ordering: we read LOCAL bytes + be.stat() (an S3 HEAD) only — never
    be.read_bytes(force_fresh)/refresh during classification, because the
    own-cloud backend's _refresh DOWNLOADS S3 over the local file. refresh() is
    called ONLY once we've decided to pull (local is absent or an untouched
    cache), so it can never destroy unpushed local content.
    """
    try:
        st = be.stat(full)  # S3 HEAD; None if absent
    except Exception as e:  # noqa: BLE001 — network/credential issue -> count + go on
        print(f"[pull] WARN: stat failed for {full}: {e}", file=sys.stderr)
        _record_error(stats, full, e, phase="pull-stat")
        return None
    if st is None:
        stats["s3_absent"] += 1
        return None  # nothing on S3 to resume from

    snapshot_first = False  # : set only on the no-baseline pull branch
    io_path = long_path(full)  # local I/O only; `full` stays the key path
    if io_path.exists():
        try:
            local_md5 = hashlib.md5(io_path.read_bytes()).hexdigest()
        except OSError as e:
            print(f"[pull] WARN: unreadable local {full}: {e}", file=sys.stderr)
            _record_error(stats, full, e, phase="pull-read-local")
            return None
        if _content_matches(st, local_md5):  # : plaintext-aware
            stats["in_sync"] += 1
            return local_md5  # already current
        # : baseline gate BEFORE the multipart defer, symmetric to
        # _overwrite_decision (owncloud_backend.py). Computing
        # local_at_baseline FIRST lets a local==baseline (or no-baseline-at-bind)
        # multipart continuity file PULL — S3-authoritative, nothing unpushed
        # masked — instead of the old unconditional bind-time defer that froze it
        # behind a stale cache until the next force_fresh read healed it via
        # _overwrite_decision. Multipart is deferred ONLY when local != baseline
        # (genuine unpushed writes we must not clobber AND cannot classify against
        # an uncomparable ETag).
        local_at_baseline = baseline_md5 is not None and local_md5 == baseline_md5
        if baseline_md5 is not None and not local_at_baseline:
            # Local diverged from the last reconciled content -> unpushed local
            # writes -> local is authoritative. Do NOT pull (the sweep pushes it).
            if _etag_is_multipart(st.version):
                # Uncomparable S3 ETag AND local diverged from baseline -> cannot
                # classify and must not clobber. Defer (the sole surviving
                # bind-time multipart defer, per the goal's "defer multipart ONLY
                # when local != baseline").
                stats["multipart_deferred"] = stats.get("multipart_deferred", 0) + 1
                print(f"[pull] skip (S3 ETag multipart, local diverged from "
                      f"baseline — cannot classify; no clobber): {full}",
                      file=sys.stderr)
                return None
            stats["local_ahead_skipped"] = stats.get("local_ahead_skipped", 0) + 1
            print(f"[pull] skip (local has unpushed writes vs baseline — not "
                  f"clobbering; sweep will push): {full}", file=sys.stderr)
            return None
        if baseline_md5 is None:
            # No baseline to prove local authority. At /start the agent is being
            # bound here FROM elsewhere, so S3 is authoritative — pull, but log it
            # (the Phase-5 drift detector reconciles genuine surprises). A multipart
            # S3 reaches here too (uncomparable, but no baseline == S3-authoritative
            # first pull, matching _overwrite_decision L852-854).
            print(f"[pull] pulling no-baseline local (S3-authoritative at bind): "
                  f"{full}", file=sys.stderr)
            snapshot_first = True  # local may be an unpushed authored write
        # else local == baseline, S3 differs (comparable OR multipart) -> peer
        # wrote -> fall through to pull. A multipart here is the 2026-07-02
        # freeze-avoidance case: local==baseline proves nothing unpushed is lost,
        # so adopting S3 refreshes the fence (symmetric to _overwrite_decision
        # L814-828's "download").

    if dry_run:
        stats["would_pull"] += 1
        # Name them, don't just count them (): a dry-run that reports
        # "6 files differ" tells an operator a box is stale without telling it
        # WHICH scripts it has been executing stale, and a one-sided warning that
        # names neither side is the guard-4421 shape. setdefault so callers whose
        # stats dict predates the key are unaffected.
        stats.setdefault("would_pull_files", []).append(str(full))
        return None
    if snapshot_first:
        _snapshot_before_pull(full)
    try:
        be.refresh(full)  # GET S3 -> local cache (force_fresh; materializes)
    except Exception as e:  # noqa: BLE001
        print(f"[pull] WARN: refresh failed for {full}: {e}", file=sys.stderr)
        _record_error(stats, full, e, phase="pull-refresh")
        return None
    stats["pulled"] += 1
    try:
        return hashlib.md5(io_path.read_bytes()).hexdigest()  # new baseline
    except OSError:
        return None


def pull_continuity(be, agent: str, *, dry_run: bool = False,
                    only: "set[str] | None" = None,
                    include_temp: bool = False,
                    adopt_store: "set[str] | None" = None) -> dict:
    """Pull every continuity-tier session file for `agent` from S3 to local,
    freshness-aware (never clobbering unpushed local writes). Called by the
    /start IDLE branch (via owncloud-pull.sh -> POST /v1/admin/owncloud-pull)
    so a machine-move resumes from the last machine's flushed handoff /
    working-memory / execution-diary / ... The continuity set is the SSOT
    session-manifest.yaml (sync_tier == continuity); fail-closed to an empty
    set if the manifest is untrustworthy (pull nothing rather than guess).

    `only` (g-115-3074) narrows the pull to the named continuity files and SKIPS
    the temp/ sweep. It exists because a caller that needs ONE file per agent —
    /open-questions refreshing every peer's pending-questions.yaml before it
    reads them — otherwise pays a full sweep per agent: measured 59s for one
    peer (904 files) on a fleet box, i.e. ~5min fleet-wide, which is not a viable cost
    for an interactive dashboard. Names are matched against the continuity set,
    so `only` can never widen the pull beyond it or reach a non-continuity file;
    an unknown name simply selects nothing (reported via requested_missing).
    Filtering here rather than in the caller keeps the S3 round-trips themselves
    scoped — the point is to not fetch the other 900 objects.

    `include_temp` (g-115-4574) opts INTO the temp/ working-doc sweep. It is OFF
    by default because temp/ is not continuity-tier: session-manifest.yaml — the
    SSOT this function derives `continuity_names` from — does not contain temp/
    at all, and pull_temp was bolted on beside the manifest walk rather than
    derived from it. The default swept it anyway, so the /start pull's cost was
    driven by scratch population instead of by the continuity set, and it broke
    precisely in the machine-move case it exists for: measured on a fleet box 2026-08-02,
    164.6s against a 90s RT_CURL_TIMEOUT ceiling, scanned=1590 (17 continuity +
    ~1573 temp), pulled=125 of which exactly 2 were continuity (handoff.yaml,
    goal-reads.jsonl) and 123 were probe leftovers from closed goals. Earlier
    readings: 1054/95.4s (one box), 904/59s (another box) — the ceiling re-erodes as
    temp/ grows, which is why raising the timeout was rejected as the fix.

    WHAT A MACHINE-MOVED AGENT LOSES, stated rather than left implicit: its
    temp/ working docs and drained/ archive do not auto-materialize, so a Read
    of a cited agents/<agent>/temp/<x>.md fails until someone pulls it. There is
    no read-through for that path — ensure_local() is called by specific readers
    (retrieve.py, tree_match.py, _world_config.py), not by the Read tool. That
    is acceptable because durable records are already forbidden from pointing
    there (guard-1373: experience content_path MUST be under the durable
    agents/<agent>/experience/, NEVER under temp/), and artifact-reference-
    integrity.md already ratified box-dependent temp-citation dangling as
    tolerated rather than worth a rewrite engine. Nothing is destroyed: the
    objects stay in S3 and `--with-temp` fetches them on demand.

    `adopt_store` (g-306-409) names continuity files whose MANIFEST BASELINE is
    dropped before the freshness gate runs, so S3 is adopted as canonical. It
    exists for one shape the gate above cannot resolve on its own: THREE-WAY
    DIVERGENCE, local md5 != baseline md5 != S3 md5. The gate reads that as
    "local has unpushed writes", skips as `local_ahead_skipped`, and does so
    FOREVER -- nothing below the pull re-derives a baseline, so a poisoned one
    is a PERMANENT wedge, not a transient skip. Measured 2026-09-02: two
    fleet boxes carry the IDENTICAL poisoned baseline md5 (08ae6a83...), so it is not
    box-specific; 40 continuity files across five agents are pull-skipped on one
    box, with alpha/foxtrot/zeta working-memory.yaml all three-way diverged.
    The class is governed-mirror class (b) -- no reconciler below the write
    (governed-store-write-classes.md) -- and hand-writing the file is refused by
    guard-996, which is the dead end that motivated this lane.

    TWO no-clobber fences read that baseline, and the drop must reach BOTH or
    the lane silently no-ops: (1) _pull_one's gate, which takes baseline_md5 as
    an argument, and (2) be.refresh -> _overwrite_decision, which RE-READS
    the manifest from disk and deliberately mirrors (1). Dropping only the
    argument left fence (2) reading the poisoned value: it returned
    "no_clobber", kept local, and _pull_one -- already committed to pulling --
    counted pulled += 1 and re-stamped the baseline to LOCAL's md5. Measured
    2026-09-02 on a fleet box: `pulled=1 adopted=1/1 errors=0` over a file that kept
    its 10-day-old bytes and mtime. So the drop is PERSISTED to the manifest
    before the loop; an absent baseline is the S3-authoritative first-pull state
    both fences already implement.

    It adds NO new overwrite path, which is the whole design. Dropping the
    baseline routes the file into _pull_one's EXISTING `baseline_md5 is None`
    branch -- already the correct lane for "S3 is authoritative and local may be
    an unpushed authored write": it snapshots local to .history FIRST
    (_snapshot_before_pull), and the md5 it returns re-stamps the baseline
    through the same loop below, so the next sweep is no longer wedged
    (guard-1004 satisfied by the existing re-stamp, not by a second writer).
    `dry_run` still returns before BOTH the snapshot and the refresh, so a dry
    adopt writes nothing.

    PER-PATH OPT-IN, NEVER A SWEEP, and the asymmetry is the reason: `local !=
    baseline` alone does NOT prove three-way divergence -- some of those 40 are
    genuinely unpushed local writes where the skip is CORRECT and adopting would
    destroy them. The caller must name each path, having established that S3 is
    the side to keep. Names are matched against the continuity set exactly as
    `only` is, so adopt can never widen the pull or reach a non-continuity file,
    and an unmatched name is surfaced (`adopt_requested_missing`) instead of
    silently ignored -- guard-3489, an absent field can BE the zero."""
    stats = {"agent": agent, "scanned": 0, "pulled": 0, "in_sync": 0,
             "would_pull": 0, "s3_absent": 0, "local_ahead_skipped": 0,
             "multipart_deferred": 0, "errors": 0, "pulled_files": []}
    tiers = _load_session_tiers()
    if tiers is None:
        stats["error"] = "session-manifest untrustworthy — pulled nothing (fail-closed)"
        return stats
    exact, _globs = tiers
    continuity_names = sorted(n for n, t in exact.items() if t == "continuity")
    if only:
        wanted = {str(n).strip() for n in only if str(n).strip()}
        missing = sorted(wanted - set(continuity_names))
        continuity_names = [n for n in continuity_names if n in wanted]
        if missing:
            # Surfaced, not fatal: a caller naming a non-continuity file gets a
            # visible signal instead of a silent empty pull.
            stats["requested_missing"] = missing
        stats["only"] = sorted(wanted)

    # Resolved AFTER the `only` narrowing and against the SAME continuity set,
    # so adopt can neither widen the pull nor reach a file this call is not
    # already scanning. A name outside that set adopts nothing and is surfaced.
    adopt_names = set()
    if adopt_store:
        wanted_adopt = {str(n).strip() for n in adopt_store if str(n).strip()}
        adopt_names = {n for n in continuity_names if n in wanted_adopt}
        adopt_missing = sorted(wanted_adopt - adopt_names)
        if adopt_missing:
            stats["adopt_requested_missing"] = adopt_missing
        stats["adopt_store"] = sorted(wanted_adopt)
        stats["adopted"] = []

    agents_roots = _roots(be, "agents")
    if not agents_roots:
        stats["error"] = "no agents root on backend"
        return stats
    agents_root = agents_roots[0][0]
    session_dir = agents_root / agent / "session"

    manifest = _load_pass_manifest(stats, "pull_continuity")
    if manifest is None:
        return stats
    new_manifest = dict(manifest)
    if adopt_names and not dry_run:
        # BOTH no-clobber fences must see the drop, not just this loop's.
        # be.refresh -> _overwrite_decision RE-READS the PERSISTENT manifest and
        # applies its own gate (deliberately mirroring _pull_one's). With the
        # poisoned baseline still on disk it returns "no_clobber" and keeps
        # local, while _pull_one -- having already decided to pull -- counts
        # pulled += 1 and re-stamps the baseline to LOCAL's md5. Measured
        # 2026-09-02 (a fleet box): the adopt reported pulled=1 adopted=1/1 errors=0
        # and wrote nothing; the file kept its 10-day-old bytes and mtime.
        # An ABSENT baseline is what BOTH gates treat as S3-authoritative
        # first-pull, so persisting the drop here is what makes the lane
        # single-pass -- and it is still not a new overwrite path.
        loaded = dict(manifest)  # the drop is a change only against this copy
        # A THIRD fence (), in the BACKEND'S PROCESS and checked before either
        # baseline gate: _refresh returns the local file untouched whenever its
        # in-process ETag token equals the store's ETag, and the daemon running this
        # pull holds that token for any version it downloaded or stamped. A mirror that
        # differs from an unmoved store (the session_start stamp /start writes) is then
        # "pulled" -- pulled += 1, baseline re-stamped to LOCAL's md5 -- and nothing is
        # replaced (measured 2026-11-09 on a fleet box). Forget the token with the
        # baseline: this is the lane told to discard the local bytes, and a plain
        # refresh keeps the shortcut, which protects a local file ahead of the store.
        _forget = getattr(be, "forget_fence", None)
        for _n in sorted(adopt_names):
            _k = f"agents/{agent}/session/{_n}"
            manifest.pop(_k, None)
            new_manifest.pop(_k, None)
            if _forget is not None:
                _forget(session_dir / _n)
        _commit_manifest(new_manifest, loaded)
    for name in continuity_names:
        full = session_dir / name
        stats["scanned"] += 1
        rel_key = f"agents/{agent}/session/{name}"
        _base_mtime, base_md5 = _manifest_entry(manifest.get(rel_key))
        if name in adopt_names:
            # The ONE lane that discards a local divergence on purpose -> log it
            # unconditionally, on the same stderr channel as every other pull
            # decision, so the receipt exists even when a caller drops stats.
            print(f"[pull] adopt-store: dropping manifest baseline for "
                  f"{rel_key} (S3 becomes canonical; local snapshotted to "
                  f".history first)", file=sys.stderr)
            base_md5 = None
            stats["adopted"].append(name)
        before = stats["pulled"]
        new_md5 = _pull_one(be, full, dry_run=dry_run, stats=stats,
                            baseline_md5=base_md5)
        if stats["pulled"] > before:
            stats["pulled_files"].append(name)
        if not dry_run and new_md5 is not None:
            try:
                mtime_ns = full.stat().st_mtime_ns
            except OSError:
                mtime_ns = None
            if mtime_ns is not None:
                new_manifest[rel_key] = {"mtime": mtime_ns, "md5": new_md5}
    # Also resume the temp/ working-doc store. temp/ filenames are dynamic
    # timestamps (not manifest-enumerable like the session continuity set), so
    # pull_temp lists S3 by prefix and _pull_one()'s each, reusing the same
    # no-clobber baseline gate. Share this manifest load + the single
    # _commit_manifest below: pull_temp updates new_manifest in place, so one
    # commit persists BOTH session and temp baselines.
    #
    # OPT-IN under `include_temp` (), and still SKIPPED under `only`.
    # `only` is a targeted caller asking for specific session files; sweeping
    # temp/ (an S3 prefix LIST plus a fetch per object) is the bulk of the cost
    # `only` exists to avoid, and is never what such a caller wants. The default
    # is now OFF for every caller for the same reason at fleet scale — see the
    # docstring for the measurement and for what a machine-moved agent gives up.
    if include_temp and not only:
        temp_stats = pull_temp(be, agent, dry_run=dry_run,
                               _manifest=manifest, _new_manifest=new_manifest)
        stats["temp"] = temp_stats
        for _k in ("scanned", "pulled", "in_sync", "would_pull", "s3_absent",
                   "local_ahead_skipped", "multipart_deferred", "errors"):
            stats[_k] += temp_stats.get(_k, 0)
        stats["pulled_files"].extend(temp_stats.get("pulled_files", []))
    if not dry_run:
        _commit_manifest(new_manifest, manifest)
    return stats


def pull_temp(be, agent: str, *, dry_run: bool = False,
              _manifest=None, _new_manifest=None) -> dict:
    """Pull agents/<agent>/temp/ working docs (+ the drained/ subdir) from S3,
    freshness-aware, never clobbering unpushed local writes.

    Sibling to pull_continuity for the temp working-doc SSOT. Session continuity
    files are enumerated by manifest name; temp/ filenames are dynamic timestamps
    (temp/<type>-<ISO>.md, see core/config/conventions/temp-store.md), so we list
    S3 by prefix (be.list_dir) and _pull_one() each, reusing the identical
    no-clobber baseline gate. The temp/ layout is flat with one sanctioned subdir
    (drained/), so a single level of recursion covers it.

    Manifest handling: when called from pull_continuity the caller threads its
    _manifest/_new_manifest through so a SINGLE _commit_manifest persists both the
    session and temp baselines. Called standalone (_manifest is None) it loads and
    commits the manifest itself. A temp-pull failure is non-fatal — session resume
    is the critical path; the error surfaces under stats and the rolled-up
    counters rather than failing the whole pull."""
    stats = {"agent": agent, "scanned": 0, "pulled": 0, "in_sync": 0,
             "would_pull": 0, "s3_absent": 0, "local_ahead_skipped": 0,
             "multipart_deferred": 0, "skipped_drained_twins": 0,
             "errors": 0, "pulled_files": []}
    agents_roots = _roots(be, "agents")
    if not agents_roots:
        stats["error"] = "no agents root on backend"
        return stats
    agents_root = agents_roots[0][0]
    temp_dir = agents_root / agent / "temp"

    standalone = _manifest is None
    manifest = (_manifest if _manifest is not None
                else _load_pass_manifest(stats, "pull_temp"))
    if manifest is None:
        return stats
    new_manifest = _new_manifest if _new_manifest is not None else dict(manifest)

    # Enumerate S3 children of temp/ (flat working docs + the drained/ subdir).
    # A missing prefix lists empty (no error); a network/credential failure raises
    # -> count + surface, never crash the surrounding /start pull.
    try:
        children = be.list_dir(temp_dir)
    except Exception as e:  # noqa: BLE001
        _record_error(stats, temp_dir, e, phase="temp-list")
        stats["error"] = f"temp list_dir failed: {e}"
        return stats
    # Two-pass target build so a drained twin can veto its stale root twin.
    # Route by extension: temp/ working docs are *.md / *.json (the file-naming
    # convention); anything else is a subdir (drained/, or a stray one the
    # convention discourages). Recurse ONE level into a subdir so its contents
    # still resume cross-machine — temp/ is flat-plus-one-subdir by convention,
    # so a single level suffices. Routing by extension (vs hardcoding "drained")
    # avoids mis-counting a subdir as a file (a spurious s3_absent) and future-
    # proofs against any subdir name.
    #
    # : the sync layer has NO move/delete propagation, so a local
    # drain (mv temp/<name> -> temp/drained/<name>) leaves the remote root key
    # temp/<name> forever. _pull_one's "local absent -> S3 is the only copy ->
    # pull" branch would then RESURRECT the drained file at the root on every
    # /start (observed treadmill: a drain of 273->3 fully un-done by the next
    # pull). Skipping a root key that has a drained twin (remote OR local) breaks
    # the treadmill: the drained/ copy is the live archive; the root twin is a
    # stale pre-drain leftover.
    root_names = []          # root-level *.md / *.json working docs
    subdir_targets = []      # files under drained/ (or any subdir) — always pulled
    drained_names = set()    # basenames present under drained/ (the veto set)
    for name in children:
        if name.endswith(".md") or name.endswith(".json"):
            root_names.append(name)
        elif name == "scratch":
            # Machine-local session scratch (_is_machine_local, 2026-11-09): never
            # pushed, so a remote temp/scratch/ is a pre-exclusion leftover, and
            # pulling it would resurrect what lane S deleted locally.
            continue
        else:
            try:
                for dname in be.list_dir(temp_dir / name):
                    if dname.endswith(".md") or dname.endswith(".json"):
                        subdir_targets.append(temp_dir / name / dname)
                        if name == "drained":
                            drained_names.add(dname)
            except Exception:  # noqa: BLE001 — best-effort on a subdir
                pass
    # A local drain may not yet be reflected under the remote drained/ prefix
    # (the drained file is pushed by a separate sweep pass); count local drained/
    # twins too so the veto holds in the drain->push window.
    try:
        local_drained = temp_dir / "drained"
        if local_drained.is_dir():
            for p in local_drained.iterdir():
                if p.suffix in (".md", ".json"):
                    drained_names.add(p.name)
    except OSError:  # best-effort on the local subdir
        pass
    targets = list(subdir_targets)
    for name in root_names:
        if name in drained_names:
            stats["skipped_drained_twins"] += 1
            continue  # stale pre-drain twin — do NOT resurrect ()
        targets.append(temp_dir / name)

    for full in targets:
        stats["scanned"] += 1
        rel_key = "agents/" + full.relative_to(agents_root).as_posix()
        _base_mtime, base_md5 = _manifest_entry(manifest.get(rel_key))
        before = stats["pulled"]
        new_md5 = _pull_one(be, full, dry_run=dry_run, stats=stats,
                            baseline_md5=base_md5)
        if stats["pulled"] > before:
            # report relative to the agent dir, e.g. "temp/design-x.md"
            stats["pulled_files"].append(
                full.relative_to(agents_root / agent).as_posix())
        if not dry_run and new_md5 is not None:
            try:
                mtime_ns = full.stat().st_mtime_ns
            except OSError:
                mtime_ns = None
            if mtime_ns is not None:
                new_manifest[rel_key] = {"mtime": mtime_ns, "md5": new_md5}

    if standalone and not dry_run:
        _commit_manifest(new_manifest, manifest)
    return stats


# --- agent-store materialization ( step 2a) ----------------------
# Top-level entries of agents/<name>/ that pull_agent_stores never lists:
# session/ is pull_continuity's, temp/ is pull_temp's, and sessions/ is
# per-session machine-local state. Each has its own pull and its own rules.
_AGENT_STORE_SKIP_TOPS = ("session", "sessions", "temp")
# A first materialisation names thousands of files and the stats ride a JSON
# response: the name lists are capped, every counter stays exact.
_AGENT_STORE_FILE_LIST_CAP = 200


def _plain_dir_name(name) -> bool:
    """True for ONE path segment. The agent name arrives on a query string and
    is joined onto the agents root, so it must not be able to leave it."""
    return (isinstance(name, str) and name not in ("", ".", "..")
            and name == name.strip()
            and not any(c in name for c in "/\\\0*?[]"))


def _git_carried_paths(agents_root: Path, agent: str):
    """Paths under agents/<agent>/ that git's index carries, as posix paths
    relative to the agent dir; None when the index cannot be read.

    Git is the channel for what it tracks (identity and config travel by git,
    rb-6963), so the store pull leaves those paths alone. An agents root outside
    any work tree is carried by nothing and gives the empty set. The repository
    variables a hook leaves in the environment are dropped: with GIT_DIR set,
    git -C would answer for the hook's repository, not this one."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    try:
        cp = subprocess.run(
            ["git", "-C", str(agents_root), "ls-files", "-z", "--", agent],
            capture_output=True, env=env, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if cp.returncode != 0:
        return set() if b"not a git repository" in cp.stderr else None
    prefix = agent + "/"
    return {p[len(prefix):]
            for p in cp.stdout.decode("utf-8", "surrogateescape").split("\0")
            if p.startswith(prefix)}


def pull_agent_stores(be, agent: str, *, dry_run: bool = False) -> dict:
    """Materialise agents/<agent>/'s loop-written stores from the store,
    freshness-aware, never clobbering unpushed local writes (g-115-16885, 2a).

    WHY IT EXISTS. Once git stops carrying an agent's stores (the g-115-16885
    untracking commit) a fresh clone, a new owner box or a wiped agent dir has
    no copy, and nothing pulled agents/ at all: pull_bootstrap and pull_sweep
    cover world/ and meta/ only (_BOOTSTRAP_ROOTS), pull_continuity reads the
    session manifest, pull_temp reads temp/. A box that then starts the loop
    writes fresh stores over the agent's history.

    SCOPE. Every object under agents/<agent>/ except (1) session/, sessions/ and
    temp/, (2) what the sweep never pushes (machine-local names, excluded
    dirs), so a pull can never fetch what a push never sends, and (3) every
    path git's index carries, which git delivers itself. Before the untracking
    commit git carries everything, so this call finds nothing to do there.

    DECISION PER FILE is _pull_one's table (pull_continuity documents it) with
    one deliberate difference. An absent local file is pulled; a local file equal
    to the store is left; a local file that equals its baseline while the store
    moved is pulled; a local file that left its baseline is NEVER overwritten (the
    push sweep sends it). A local file with NO baseline that differs is left alone
    too, and counted (local_unbaselined_skipped): the continuity pull adopts the
    store there because /start binds an agent that arrived from elsewhere, but a
    live box's newest appends sit in exactly that state until the push sweep
    stamps them (the health file of the day, measured 2026-12-02), so nothing
    proves the local side is the stale one. A listed ETag equal to the local md5
    settles a file without a per-file HEAD, which is what keeps a warm box at one
    listing.

    NOT A SWEEP. The store keeps every object a box deleted, because a delete
    never propagates (g-115-2121), so this pull brings back what was removed on
    purpose. Run it at bring-up or after a wipe, never on a timer.

    FAIL-CLOSED when git's index cannot be read: a file git carries must not be
    overwritten from the store, so nothing is pulled and stats["error"] says why.
    stats["listed"] is the store's object count, so a zero reads as an empty
    store and not as a pull that never looked (guard-3489)."""
    stats = {"agent": agent, "listed": 0, "scanned": 0, "pulled": 0,
             "in_sync": 0, "would_pull": 0, "s3_absent": 0,
             "local_ahead_skipped": 0, "local_unbaselined_skipped": 0,
             "multipart_deferred": 0, "errors": 0, "skipped_other_pull": 0, "skipped_machine_local": 0,
             "skipped_git_carried": 0, "pulled_files": [],
             "pulled_files_truncated": 0}
    if not _plain_dir_name(agent):
        stats["refused"] = (f"agent name {agent!r} is not a single directory "
                            "name; nothing was examined")
        stats["error"] = stats["refused"]
        return stats
    agents_roots = _roots(be, "agents")
    if not agents_roots:
        stats["error"] = "no agents root on backend"
        return stats
    agents_root = agents_roots[0][0]
    agent_dir = agents_root / agent
    carried = _git_carried_paths(agents_root, agent)
    if carried is None:
        stats["error"] = ("git's index could not be read, so nothing was pulled "
                          "(fail-closed: a path git carries is not the store's to "
                          "overwrite)")
        return stats
    manifest = _load_pass_manifest(stats, "pull_agent_stores")
    if manifest is None:
        stats["error"] = "sync manifest unreadable; no baseline decision was made"
        return stats
    new_manifest = dict(manifest)
    try:
        lister = getattr(be, "list_objects_isolated", None)
        if lister is not None:
            objs, list_failures = lister(
                agent_dir,
                skip_dir=lambda n: _is_excluded_dir(n) or n in _AGENT_STORE_SKIP_TOPS)
        else:
            objs, list_failures = be.list_objects(agent_dir), []
    except Exception as e:  # noqa: BLE001 — enumeration failed: count + surface
        _record_error(stats, agent_dir, e, phase="agent-stores-list")
        stats["error"] = f"agent-stores list failed: {e}"
        return stats
    for child, child_exc in list_failures:
        _record_error(stats, agent_dir / child, child_exc, phase="agent-stores-list")
        print(f"[pull-agent-stores] WARN: list failed for {agent_dir / child}: "
              f"{child_exc} (its later pages were not listed; its siblings were)",
              file=sys.stderr)
    for rel, etag, _size in objs:
        stats["listed"] += 1
        parts = rel.split("/")
        if len(parts) > 1 and parts[0] in _AGENT_STORE_SKIP_TOPS:
            stats["skipped_other_pull"] += 1
            continue
        full = agent_dir.joinpath(*parts)
        if (any(_is_excluded_dir(seg) for seg in parts[:-1])
                or _is_machine_local(parts[-1], "agents", full_path=full,
                                     root_path=agents_root)):
            stats["skipped_machine_local"] += 1
            continue
        if rel in carried:
            stats["skipped_git_carried"] += 1
            continue
        stats["scanned"] += 1
        rel_key = f"agents/{agent}/{rel}"
        _bm, base_md5 = _manifest_entry(manifest.get(rel_key))
        io_path = long_path(full)
        if io_path.exists():
            try:
                local_md5 = hashlib.md5(io_path.read_bytes()).hexdigest()
            except OSError as e:
                _record_error(stats, full, e, phase="agent-stores-read-local")
                continue
            in_sync = _etag_matches(etag, local_md5)
            if not in_sync and base_md5 is None:
                # No baseline, so nothing proves the local copy is the stale side.
                # One HEAD settles in-sync from differs, because a transport-encoded
                # object's ETag is never the plaintext md5 (). A file that
                # differs is LEFT ALONE and counted: the push sweep reconciles it.
                try:
                    head = be.stat(full)
                except Exception as e:  # noqa: BLE001 — network/credential: count + go on
                    _record_error(stats, full, e, phase="agent-stores-stat")
                    continue
                if head is None:
                    stats["s3_absent"] += 1
                    continue
                if not _content_matches(head, local_md5):
                    stats["local_unbaselined_skipped"] += 1
                    continue
                in_sync = True
            if in_sync:
                stats["in_sync"] += 1
                if not dry_run and base_md5 != local_md5:
                    try:
                        new_manifest[rel_key] = {
                            "mtime": io_path.stat().st_mtime_ns, "md5": local_md5}
                    except OSError:
                        pass
                continue
        before = stats["pulled"]
        new_md5 = _pull_one(be, full, dry_run=dry_run, stats=stats,
                            baseline_md5=base_md5)
        if stats["pulled"] > before:
            if len(stats["pulled_files"]) < _AGENT_STORE_FILE_LIST_CAP:
                stats["pulled_files"].append(rel)
            else:
                stats["pulled_files_truncated"] += 1
        if not dry_run and new_md5 is not None:
            try:
                mtime_ns = io_path.stat().st_mtime_ns
            except OSError:
                mtime_ns = None
            if mtime_ns is not None:
                new_manifest[rel_key] = {"mtime": mtime_ns, "md5": new_md5}
    # _pull_one names a dry-run file by its absolute local path: report it
    # relative to the agent dir and capped, like pulled_files.
    would = stats.pop("would_pull_files", None)
    if would is not None:
        lead = str(agent_dir) + os.sep
        rels = [(w[len(lead):] if w.startswith(lead) else w).replace(os.sep, "/")
                for w in would]
        stats["would_pull_files"] = rels[:_AGENT_STORE_FILE_LIST_CAP]
        if len(rels) > _AGENT_STORE_FILE_LIST_CAP:
            stats["would_pull_files_truncated"] = (
                len(rels) - _AGENT_STORE_FILE_LIST_CAP)
    if not dry_run:
        _commit_manifest(new_manifest, manifest)
    return stats


# --- scheduled agent-store pull () ---------------------------------
# A TIMER-driven pull of agents/<name>/** onto every machine that does not hold
# <name>'s runner claim. pull_agent_stores is the bring-up / post-wipe pull: it
# never runs on a timer because the store keeps every object a box deleted (a
# delete never propagates, ), so a timer-driven run of IT would
# resurrect deliberately-deleted files. This scheduled variant keeps that same
# no-clobber shape but adds the four rules the owner's directive names, so it CAN
# run on a schedule:
#   1. never bring back a file the home machine deleted. Two records are
#      consulted: the deletion record (<agents root>/deletions.jsonl, read through
#      _deletion_record), and git history, because nothing writes that record for
#      agents yet: a path git has removed on purpose is not pulled back;
#   2. a local copy whose bytes equal a blob git holds for that path is
#      replaceable, not local authorship (measured 2026-12-19 on one box: 599 of
#      600 differing agent files were git versions, 570 differing only in line
#      endings), unless the store copy is an OLDER git version of the same file:
#      replacing would roll it back;
#   3. a local copy that is neither at its baseline nor a git version is never
#      overwritten, only counted (local_change_skipped);
#   4. machine-local names and excluded dirs never pull (the same policy as
#      pull_agent_stores, via _is_machine_local / _is_excluded_dir).
# ON since , which untracked the agent ledgers from git and made the
# store their delivery; OWNCLOUD_SCHEDULED_AGENT_PULL=0 (or off/false/no) turns
# it off. The sweep thread calls pull_agents_not_held. --dry-run reports
# would-pull and each skip counter without writing.
# LIMIT: once git stops carrying a file, deleting it leaves no git trace, so a
# delete made after the  untracking needs a deletion row to stay deleted.

_SCHEDULED_AGENT_PULL_ENV = "OWNCLOUD_SCHEDULED_AGENT_PULL"


def _scheduled_agent_pull_enabled() -> bool:
    """ON unless OWNCLOUD_SCHEDULED_AGENT_PULL is 0, off, false or no. Read at
    call time so a test (or an operator) needs no process restart."""
    return os.environ.get(_SCHEDULED_AGENT_PULL_ENV, "").strip().lower() \
        not in ("0", "off", "false", "no")


def _git_blob_shas(agents_root: Path, agent: str):
    """{rel: blob-sha} for every path git holds a blob for under agents/<agent>/
    at HEAD, posix rel relative to the AGENT dir; None when git cannot be read.

    ONE `ls-tree` call per agent (not one rev-parse per file), and the environment
    is stripped of the repository variables a hook leaves behind — the same guard
    _git_carried_paths applies, so git answers for THIS repository and not the
    hook's. A path with no blob (untracked, or deleted from HEAD) is simply absent
    from the map, which is rule 3's floor: nothing proves it is a git version."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    try:
        cp = subprocess.run(
            ["git", "-C", str(agents_root), "ls-tree", "-r", "-z", "HEAD", "--", agent],
            capture_output=True, env=env, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if cp.returncode != 0:
        return None
    prefix = agent + "/"
    out = {}
    for chunk in cp.stdout.split(b"\0"):
        if not chunk:
            continue
        # ls-tree -z format: "<mode> <type> <sha>\t<path>\0"
        meta, _sep, path = chunk.partition(b"\t")
        fields = meta.split(b" ")
        if len(fields) < 3 or not path.startswith(prefix.encode()):
            continue
        rel = path[len(prefix):].decode("utf-8", "surrogateescape")
        out[rel] = fields[2].decode("ascii", "replace")
    return out


def _is_git_version(agents_root: Path, local_path: Path, want_sha: str | set | None) -> bool:
    """True when the local bytes hash to a blob in `want_sha` (one sha or a set):
    the blob git holds for this path, or every version it ever held there.

    Two hashes, because .gitattributes is `* text=auto` (LF-normalized blobs) and
    a working copy on an autocrlf=true box is CRLF: `hash-object` WITH filters
    normalizes the working copy back to the blob, `--no-filters` does not. Either
    matching the blob sha makes the copy a git version, so it is replaceable
    (rule 2) rather than local authorship. False when git cannot be read or the
    path has no blob — rule 3's floor, never an overwrite."""
    wanted = {want_sha} if isinstance(want_sha, str) else set(want_sha or ())
    if not wanted:
        return False
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    for flags in ([], ["--no-filters"]):
        try:
            cp = subprocess.run(
                ["git", "-C", str(agents_root), "hash-object", *flags, "--", str(local_path)],
                capture_output=True, env=env, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return False
        if cp.returncode == 0 and cp.stdout.decode().strip() in wanted:
            return True
    return False


def _git_history_blobs(agents_root: Path, agent: str):
    """{rel: set of blob shas git ever held there} under agents/<agent>/, posix
    rel to the AGENT dir, read from every commit HEAD can reach; {} for an agents
    root outside any work tree; None when history cannot be read or is shallow
    (the older commits, and so the older deletes, are invisible)."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}

    def git(*args):
        return subprocess.run(["git", "-C", str(agents_root), *args],
                              capture_output=True, env=env, timeout=120)

    try:
        probe = git("rev-parse", "--is-inside-work-tree", "--is-shallow-repository")
        if probe.returncode != 0:
            return {} if b"not a git repository" in probe.stderr else None
        if probe.stdout.split() != [b"true", b"false"]:
            return None
        # -c and --full-history: a ledger merged on one box can hold bytes that
        # appear only in a merge commit, or on a side branch the default walk
        # prunes (: 302 such versions for one agent).
        cp = git("log", "--no-renames", "--relative", "--raw", "--no-abbrev", "-z",
                 "--format=", "-c", "--full-history", "HEAD", "--", agent)
        top = git("rev-parse", "--show-prefix")
    except (OSError, subprocess.SubprocessError):
        return None
    if cp.returncode != 0 or top.returncode != 0:
        return None
    prefix = agent + "/"
    repo_prefix = top.stdout.strip()
    out = {}
    fields = cp.stdout.split(b"\0")
    # --raw -z with --no-renames: ":<mode> <mode> <old> <new> <status>\0<path>\0";
    # a merge's combined entry has one colon, mode and old sha per parent.
    i = 0
    while i + 1 < len(fields):
        meta = fields[i].lstrip(b"\n")
        if not meta.startswith(b":"):
            i += 1
            continue
        path = fields[i + 1]
        i += 2
        parents = len(meta) - len(meta.lstrip(b":"))
        parts = meta.split()
        if len(parts) != 2 * parents + 3:
            continue
        if parents > 1 and path.startswith(repo_prefix):
            path = path[len(repo_prefix):]  # a combined diff ignores --relative
        rel = path.decode("utf-8", "surrogateescape")
        if rel.startswith(prefix):
            out.setdefault(rel[len(prefix):], set()).update(
                p.decode("ascii") for p in parts[parents + 1:2 * parents + 2])
    return out


def _git_deleted_on_purpose(agents_root: Path, agent: str, head, history,
                            moved: dict | None = None):
    """Paths under agents/<agent>/ that git removed on purpose, which a timer must
    not bring back; None when that cannot be told, which withholds every absent
    file. `head` is _git_blob_shas, `history` is _git_history_blobs.

    A path that only moved to the store channel is not a delete. The g-399-08
    switch adds agents/.gitignore rules and runs `git rm --cached`, so such a
    path sat in the tree just before a commit that changed agents/.gitignore, and
    git ignores it now. Everything else missing from HEAD was deleted. When
    `moved` is given it receives {rel: blob-sha} for each moved path: the version
    git held just before it stopped carrying it."""
    if history is None:
        return None
    if not history:
        return set()
    if head is None:
        return None
    gone = set(history) - set(head)
    if not gone:
        return gone
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    prefix = agent + "/"

    def git(*args):
        return subprocess.run(["git", "-C", str(agents_root), *args],
                              capture_output=True, env=env, timeout=120)

    try:
        switches = git("log", "--format=%H", "HEAD", "--", ".gitignore")
        if switches.returncode != 0:
            return None
        carried_before = {}  # rel -> blob just before the newest switch
        for commit in switches.stdout.decode("ascii").split():
            ls = git("ls-tree", "-r", "-z", commit + "^", "--", agent)
            if ls.returncode != 0:  # the first commit has no parent
                continue
            for entry in ls.stdout.decode("utf-8", "surrogateescape").split("\0"):
                meta, _sep, path = entry.partition("\t")
                if path.startswith(prefix):
                    carried_before.setdefault(path[len(prefix):], meta.split()[2])
        candidates = gone & set(carried_before)
        if candidates:
            ignored = _git_ignored(agents_root, agent, candidates)
            if ignored is None:
                return None
            gone -= ignored
            if moved is not None:
                moved.update((r, carried_before[r]) for r in ignored)
    except (OSError, subprocess.SubprocessError):
        return None
    return gone


def _git_ignored(agents_root: Path, agent: str, rels):
    """The subset of `rels` (under agents/<agent>/) that git ignore rules match,
    tracked or not; None when git cannot say."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    prefix = agent + "/"
    try:
        cp = subprocess.run(
            ["git", "-C", str(agents_root), "check-ignore", "--no-index", "-z", "--stdin"],
            input="".join(prefix + r + "\0" for r in sorted(rels))
            .encode("utf-8", "surrogateescape"),
            capture_output=True, env=env, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    if cp.returncode not in (0, 1):
        return None
    return {p[len(prefix):]
            for p in cp.stdout.decode("utf-8", "surrogateescape").split("\0")
            if p.startswith(prefix)}


def _store_is_older_git_version(data: bytes, head_sha: str, held: set) -> bool:
    """True when the store's bytes are a version of the file that git has since
    moved past. Git normalizes line endings on commit, so both spellings are
    hashed; matching HEAD either way is not older. A later write back to an
    earlier content reads the same, and is withheld too."""
    shas = {hashlib.sha1(b"blob %d\0" % len(v) + v).hexdigest()
            for v in (data, data.replace(b"\r\n", b"\n"))}
    return head_sha not in shas and bool(shas & held)


def pull_agent_scheduled(be, agent: str, *, dry_run: bool = False,
                         store_channel_only: bool = False) -> dict:
    """Timer-driven, no-clobber, deletion-aware pull of agents/<agent>/** ().

    The scheduled sibling of pull_agent_stores. Same listing scope (skip
    session/, sessions/, temp/; machine-local names; excluded dirs), same
    no-clobber decision, but three rules make it safe to run on a TIMER where
    pull_agent_stores is not:

      rule 1 — a path the deletion record marks deleted is NEVER pulled
               (deletion_skip), read through _deletion_record (agents-root rel
               paths). Nothing writes that record for agents yet, so a path git
               removed on purpose is not pulled either (git_deletion_skip), and
               when history cannot be read an absent file stays absent
               (history_unknown_skip).
      rule 2 — a local copy whose bytes equal the blob git holds for the path is
               REPLACEABLE: it is a git version, not local authorship, so the
               store copy may replace it (git_replaced). A store copy that is an
               older git version of the file would roll it back, so it does not
               (store_behind_git_skip).
      rule 3 — a local copy that is neither at its baseline nor a git version is
               NEVER overwritten, only counted (local_change_skipped); collection
               is the sibling goal's job.
      rule 4 — machine-local names and excluded dirs never pull.

    A path the g-399-08 switch moved from git to the store has no blob at HEAD:
    every version git ever held there makes a local copy replaceable, whatever
    the baseline says, because git no longer delivers it. store_channel_only (the
    timer's mode) pulls only paths git neither tracks nor would add (ignored), so
    a pass never dirties a tracked file (git_channel_skip).

    ON by default: returns stats["skipped"] when OWNCLOUD_SCHEDULED_AGENT_PULL is
    0/off/false/no. dry_run reports would-pull and every skip counter without
    writing.

    Fail-open on the record: an unreadable record counts and behaves as empty. Git
    that cannot be read withholds instead (rule 3's floor for a present file, no
    pull for an absent one); nothing raises. The listing (listing_cost_s,
    list_calls) and the whole pass (pass_s) are timed so the sweep can price a
    tick."""
    stats = {"agent": agent, "listed": 0, "scanned": 0, "pulled": 0,
             "in_sync": 0, "would_pull": 0, "s3_absent": 0,
             "local_change_skipped": 0, "local_ahead_skipped": 0,
             "git_replaced": 0, "deletion_skip": 0,
             "git_deletion_skip": 0, "store_behind_git_skip": 0,
             "history_unknown_skip": 0, "git_channel_skip": 0,
             "multipart_deferred": 0, "errors": 0, "skipped_machine_local": 0,
             "skipped_other_pull": 0, "pulled_files": [], "would_pull_files": [],
             "pulled_files_truncated": 0, "would_pull_files_truncated": 0,
             "listing_cost_s": 0.0, "pass_s": 0.0, "list_calls": 0}
    if not _plain_dir_name(agent):
        stats["refused"] = (f"agent name {agent!r} is not a single directory "
                            "name; nothing was examined")
        stats["error"] = stats["refused"]
        return stats
    if not _scheduled_agent_pull_enabled():
        stats["skipped"] = ("scheduled agent-store pull is switched off by "
                            "OWNCLOUD_SCHEDULED_AGENT_PULL")
        return stats
    agents_roots = _roots(be, "agents")
    if not agents_roots:
        stats["error"] = "no agents root on backend"
        return stats
    agents_root = agents_roots[0][0]
    agent_dir = agents_root / agent
    t0 = time.time()
    manifest = _load_pass_manifest(stats, "pull_agent_scheduled")
    if manifest is None:
        stats["error"] = "sync manifest unreadable; no baseline decision was made"
        return stats
    new_manifest = dict(manifest)
    try:
        lister = getattr(be, "list_objects_isolated", None)
        if lister is not None:
            objs, list_failures = lister(
                agent_dir,
                skip_dir=lambda n: _is_excluded_dir(n) or n in _AGENT_STORE_SKIP_TOPS)
        else:
            objs, list_failures = be.list_objects(agent_dir), []
        stats["list_calls"] += 1
    except Exception as e:  # noqa: BLE001 — enumeration failed: count + surface
        _record_error(stats, agent_dir, e, phase="agent-scheduled-list")
        stats["listing_cost_s"] = time.time() - t0
        stats["error"] = f"agent-stores list failed: {e}"
        return stats
    for child, child_exc in list_failures:
        _record_error(stats, agent_dir / child, child_exc, phase="agent-scheduled-list")
        print(f"[pull-agent-scheduled] WARN: list failed for {agent_dir / child}: "
              f"{child_exc} (its later pages were not listed; its siblings were)",
              file=sys.stderr)
    stats["listing_cost_s"] = time.time() - t0
    # Rule 2's blob map, and git's record of every version and delete (rules 1
    # and 2), each built ONCE per agent.
    blob_shas = _git_blob_shas(agents_root, agent)
    history = _git_history_blobs(agents_root, agent)
    moved: dict = {}
    gone = _git_deleted_on_purpose(agents_root, agent, blob_shas, history, moved)
    channel = None  # store_channel_only: the listed paths git leaves to the store
    if store_channel_only:
        ignored = (_git_ignored(agents_root, agent, [r for r, _e, _s in objs])
                   if blob_shas is not None else None)
        if ignored is None:
            stats["error"] = "git cannot say which paths the store delivers; nothing pulled"
            return stats
        channel = ignored - set(blob_shas)
    for rel, etag, _size in objs:
        stats["listed"] += 1
        parts = rel.split("/")
        if len(parts) > 1 and parts[0] in _AGENT_STORE_SKIP_TOPS:
            stats["skipped_other_pull"] += 1
            continue
        full = agent_dir.joinpath(*parts)
        if (any(_is_excluded_dir(seg) for seg in parts[:-1])
                or _is_machine_local(parts[-1], "agents", full_path=full,
                                     root_path=agents_root)):
            stats["skipped_machine_local"] += 1
            continue
        if channel is not None and rel not in channel:
            stats["git_channel_skip"] += 1
            continue
        stats["scanned"] += 1
        # Rule 1: a path the deletion record marks deleted is never pulled.
        del_row = _deletion_record._deleted_agent_path(
            be, full, stats, _stderr_sched)
        if del_row is not None:
            # note() owns the count AND names the file (deletion_skip_paths), the
            # same single-source contract withhold_push uses; no separate += 1 here
            # or the count would double.
            _deletion_record.note(stats, "deletion_skip", full)
            continue
        rel_key = f"agents/{agent}/{rel}"
        _bm, base_md5 = _manifest_entry(manifest.get(rel_key))
        io_path = long_path(full)
        if io_path.exists():
            try:
                local_md5 = hashlib.md5(io_path.read_bytes()).hexdigest()
            except OSError as e:
                _record_error(stats, full, e, phase="agent-scheduled-read-local")
                continue
            in_sync = _etag_matches(etag, local_md5)
            if not in_sync:
                # Rule 2: bytes equal to the blob git holds -> replaceable. A
                # moved path has no HEAD blob: every version git held there
                # counts, and no baseline keeps it (git no longer delivers it).
                want = blob_shas.get(rel) if blob_shas else None
                versions, baseline = want, base_md5
                if want is None and rel in moved:
                    want = moved[rel]
                    versions, baseline = history.get(rel, set()) | {want}, local_md5
                if _is_git_version(agents_root, io_path, versions):
                    if history is None:
                        _note_sched(stats, "history_unknown_skip", full)
                        continue
                    try:
                        data = be.read_authoritative_bytes(full)  # no mirror write
                    except FileNotFoundError:
                        data = None  # listed but gone: _pull_one counts s3_absent
                    except Exception as e:  # noqa: BLE001 — network/credential
                        _record_error(stats, full, e, phase="agent-scheduled-read-store")
                        continue
                    if data is not None and _store_is_older_git_version(
                            data, want, history.get(rel, set())):
                        _note_sched(stats, "store_behind_git_skip", full)
                        continue
                    before, would = stats["pulled"], stats["would_pull"]
                    new_md5 = _pull_one(be, full, dry_run=dry_run, stats=stats,
                                        baseline_md5=baseline)
                    if stats["pulled"] > before:
                        # real pull only; _pull_one names a would-pull itself
                        _name_sched(stats, full, agent_dir, dry_run)
                    # _pull_one still keeps a copy its baseline says was not
                    # pushed (local_ahead_skipped): count a replacement only
                    # when one happens.
                    if stats["pulled"] > before or stats["would_pull"] > would:
                        stats["git_replaced"] += 1
                    if not dry_run and new_md5 is not None:
                        _stamp_sched(new_manifest, rel_key, io_path, new_md5)
                    continue
                # Rule 3: neither at baseline nor a git version -> never overwrite.
                # A baseline-equal local with a moved store DOES pull (the peer
                # advanced); anything else is counted, not clobbered.
                at_baseline = base_md5 is not None and local_md5 == base_md5
                if not at_baseline:
                    # _note_sched owns the count AND names the file; a separate
                    # += 1 would double it (same contract as rule 1).
                    _note_sched(stats, "local_change_skipped", full)
                    continue
                # at baseline, store moved -> fall through to pull below.
                before = stats["pulled"]
                new_md5 = _pull_one(be, full, dry_run=dry_run, stats=stats,
                                    baseline_md5=base_md5)
                if stats["pulled"] > before:
                    _name_sched(stats, full, agent_dir, dry_run)
                if not dry_run and new_md5 is not None:
                    _stamp_sched(new_manifest, rel_key, io_path, new_md5)
                continue
            stats["in_sync"] += 1
            if not dry_run and base_md5 != local_md5:
                _stamp_sched(new_manifest, rel_key, io_path, local_md5)
            continue
        # Local absent: the store is the only copy -> pull, unless git removed it
        # on purpose (rule 1) or history cannot say.
        if gone is None:
            _note_sched(stats, "history_unknown_skip", full)
            continue
        if rel in gone:
            _note_sched(stats, "git_deletion_skip", full)
            continue
        before = stats["pulled"]
        new_md5 = _pull_one(be, full, dry_run=dry_run, stats=stats,
                            baseline_md5=base_md5)
        if stats["pulled"] > before:
            _name_sched(stats, full, agent_dir, dry_run)
        if not dry_run and new_md5 is not None:
            _stamp_sched(new_manifest, rel_key, io_path, new_md5)
    stats["pass_s"] = time.time() - t0
    # _pull_one names a dry-run file by its ABSOLUTE local path (the shared
    # would_pull_files contract); re-root it at the agent dir and cap it, exactly
    # like pull_agent_stores does, so a dry-run report names relative paths.
    would = stats.pop("would_pull_files", None)
    if would is not None:
        marker = os.sep + agent_dir.name + os.sep
        rels = []
        for w in would:
            idx = w.find(marker)
            rels.append(w[idx + len(marker):] if idx >= 0 else w)
        stats["would_pull_files"] = [r.replace(os.sep, "/")
                                     for r in rels[:_AGENT_STORE_FILE_LIST_CAP]]
        if len(rels) > _AGENT_STORE_FILE_LIST_CAP:
            stats["would_pull_files_truncated"] = (
                len(rels) - _AGENT_STORE_FILE_LIST_CAP)
    if not dry_run:
        _commit_manifest(new_manifest, manifest)
    return stats


def pull_agents_not_held(be, *, budget_s: float | None = None, start: int = 0,
                         dry_run: bool = False) -> dict:
    """The sweep thread's delivery pass (): pull the store-channel files
    of every agent dir this machine holds no runner claim for.

    Only an authoritative claim read ("live-claims") pulls: an agent whose holder
    is unknown could be held here, and a pull must never touch the holder's
    files. Stops after budget_s between agents; "next" is where the following
    pass resumes."""
    stats = {"agents": [], "pulled": 0, "would_pull": 0, "git_replaced": 0,
             "local_change_skipped": 0, "store_behind_git_skip": 0, "errors": 0,
             "pass_s": 0.0, "next": start}
    if not _scheduled_agent_pull_enabled():
        stats["skipped"] = "switched off by OWNCLOUD_SCHEDULED_AGENT_PULL"
        return stats
    owned, provenance = _owned_agents_with_provenance(be)
    if provenance != "live-claims":
        stats["skipped"] = f"claim read gave {provenance}; nothing pulled"
        return stats
    roots = _roots(be, "agents")
    if not roots:
        stats["skipped"] = "no agents root on backend"
        return stats
    names = sorted(p.name for p in roots[0][0].iterdir()
                   if (p / "self.md").is_file() and p.name not in owned)
    t0 = time.time()
    for k in range(len(names)):
        if budget_s is not None and k and time.time() - t0 >= budget_s:
            break
        name = names[(start + k) % len(names)]
        one = pull_agent_scheduled(be, name, dry_run=dry_run, store_channel_only=True)
        stats["agents"].append(name)
        stats["next"] = (start + k + 1) % len(names)
        for key in ("pulled", "would_pull", "git_replaced", "local_change_skipped",
                    "store_behind_git_skip", "errors"):
            stats[key] += one.get(key, 0)
        if one.get("error"):
            stats.setdefault("agent_errors", {})[name] = one["error"]
    stats["pass_s"] = time.time() - t0
    return stats


def fold_skill_ledgers_held(be) -> dict:
    """The collection half of the delivery pass (, wired by ):
    fold the skill-ledger shards that sessions on other machines wrote under
    world/ into the ledger of each agent this machine holds. Only the holder may
    write that ledger, so only an authoritative claim read folds anything."""
    stats = {"agents": [], "added": 0}
    owned, provenance = _owned_agents_with_provenance(be)
    if provenance != "live-claims":
        stats["skipped"] = f"claim read gave {provenance}; nothing folded"
        return stats
    agents, world = _roots(be, "agents"), _roots(be, "world")
    if not agents or not world:
        stats["skipped"] = "no agents or world root on backend"
        return stats
    import skill_ledger_carrier
    for name in sorted(owned or ()):
        agent_dir = agents[0][0] / name
        if not (agent_dir / "self.md").is_file():
            continue
        one = skill_ledger_carrier.fold(name, world_dir=world[0][0],
                                        agent_dir=agent_dir, backend=be)
        stats["agents"].append(name)
        stats["added"] += one.get("added", 0)
    return stats


def intake_experience_relay_held(be) -> dict:
    """The other collection step (): register, for each agent this machine
    holds, the experience records that machines without its claim relayed under
    world/ (experience_relay.py). Only the holder may write the index, so only an
    authoritative claim read registers anything."""
    stats = {"added": [], "errors": []}
    owned, provenance = _owned_agents_with_provenance(be)
    if provenance != "live-claims":
        stats["skipped"] = f"claim read gave {provenance}; nothing registered"
        return stats
    agents, world = _roots(be, "agents"), _roots(be, "world")
    if not agents or not world:
        stats["skipped"] = "no agents or world root on backend"
        return stats
    import experience_relay
    for name in sorted(owned or ()):
        agent_dir = agents[0][0] / name
        if not (agent_dir / "self.md").is_file():
            continue
        try:
            one = experience_relay.intake(name, agent_dir, world[0][0], backend=be)
        except Exception as e:  # noqa: BLE001 - one agent's store trouble, not all
            stats["errors"].append(f"{name}: {type(e).__name__}: {str(e)[:160]}")
            continue
        stats["added"] += one["added"]
        stats["errors"] += one["errors"]
    return stats


def _stderr_sched(msg):
    print(msg, file=sys.stderr)


def _note_sched(stats: dict, key: str, full) -> None:
    """Count one rule-3 outcome AND name its file, bounded like the errors."""
    stats[key] = stats.get(key, 0) + 1
    paths = stats.setdefault(f"{key}_paths", [])
    if len(paths) < _PATHS_CAP_SCHED:
        paths.append(str(full))
    else:
        stats[f"{key}_paths_truncated"] = stats.get(f"{key}_paths_truncated", 0) + 1


_PATHS_CAP_SCHED = 40


def _name_sched(stats: dict, full, agent_dir, dry_run: bool) -> None:
    """Name a pulled / would-pull file relative to the agent dir, capped.

    The listing's `full` is rooted at the backend's agents root, which is not
    always the same string as `agent_dir` (a trailing separator, a case fold, a
    symlink form), so a strict startswith() can miss. Cut at the
    `/<agent>/` segment instead — `full` always contains it — so the name is
    relative even when the roots differ as strings."""
    rel = str(full)
    marker = os.sep + agent_dir.name + os.sep
    idx = rel.find(marker)
    if idx >= 0:
        rel = rel[idx + len(marker):]
    rel = rel.replace(os.sep, "/")
    key = "would_pull_files" if dry_run else "pulled_files"
    tkey = key + "_truncated"
    if len(stats[key]) < _AGENT_STORE_FILE_LIST_CAP:
        stats[key].append(rel)
    else:
        stats[tkey] = stats.get(tkey, 0) + 1


def _stamp_sched(new_manifest: dict, rel_key: str, io_path, new_md5: str) -> None:
    try:
        mtime_ns = io_path.stat().st_mtime_ns
    except OSError:
        return
    new_manifest[rel_key] = {"mtime": mtime_ns, "md5": new_md5}


# --- fresh-box firmware materialization () -------------------------
# Governed non-agent subtrees whose files are read/executed OUTSIDE the daemon
# (bare-bash `world/scripts/*.sh`, plain-cat `world-cat.sh`, the LLM Read tool)
# and are therefore NOT covered by lodestar's lazy store-read materialization
# (retrieve.py / _fileops route store DATA reads through the backend; a bare
# `bash world/scripts/email-send.sh` never touches the daemon). On a fresh
# own-cloud clone these live only in S3, so day 1 email transport + the Layer-B
# output-style gate are inoperative until a manual sync. `world/scripts` is the
# VERIFIED breakage (email-send.sh, output-style-mode-guard.sh —  zeta
# bring-up on zakbox1). Extend this tuple to add more firmware subtrees; each
# entry is (root_prefix, sub_path or None-for-whole-root). Do NOT add whole
# `world`/`meta` roots here — `.history`/`sessions` are `_EXCLUDE_DIRS`-pruned
# but the tree/board/knowledge bulk is lodestar-covered on read and pulling it
# eagerly would bloat every fresh boot. `world/conventions` is the second VERIFIED
# breakage (): a first session ran 17 minutes without it, and
# load-conventions.sh skips a name it cannot find without a word. It goes first
# because it is small (187 files beside 2,269 scripts on 2026-12-22).
_FIRMWARE_SUBPATHS = (("world", "conventions"), ("world", "scripts"))

# How long a written marker suppresses re-materialization (). The
# marker is a COST throttle, NOT a freshness signal: inside the window a warm
# boot still costs ~1 stat, and past it the SAME _pull_one md5-vs-ETag compare
# decides per file whether anything is actually stale (rb-190 -- content, never
# mtime). Before this bound the marker was PERMANENT, so a box that had ever
# materialized never refreshed world/scripts again -- a box returning from a
# wedge, an outage or a restore came back executing whatever scripts it had,
# silently. That silence IS the defect, and the asymmetry is why: a stale DATA
# shard yields a wrong READING that downstream logic already distrusts, while a
# stale SCRIPT yields wrong BEHAVIOUR that nothing distrusts. 6h matches the
# fleet's other staleness floor (check-team-state-before-silent.md); set too
# high the cost is unbounded staleness, too low an S3 walk of one small subtree.
_FIRMWARE_RECHECK_SECONDS = 6 * 3600


def _materialize_tree(be, root_path: Path, cur: Path, prefix: str, *,
                      stats: dict, manifest: dict, new_manifest: dict,
                      dry_run: bool) -> None:
    """Recursively enumerate S3 under `cur` (via be.list_dir) and _pull_one each
    governed leaf to local, honoring _EXCLUDE_DIRS / _is_machine_local. On a
    fresh box the local files do not exist yet, so we walk S3 (not os.walk, which
    would find nothing) — the pull-side analogue of `sweep`'s os.walk. Sibling of
    pull_temp's list_dir recursion, generalized to arbitrary depth and to a
    dir/file split that does not depend on a filename extension (world/scripts
    has extensionless entries and a `.python-shim/` subdir): a non-empty
    be.list_dir(child) marks a prefix (recurse); an empty one marks a leaf
    object (pull). `rel_key` is keyed off `root_path` (the governed root), not
    `cur`, so manifest keys match the sweep/pull_continuity convention."""
    try:
        children = be.list_dir(cur)
    except Exception as e:  # noqa: BLE001 — missing prefix lists empty; net error -> count
        _record_error(stats, cur, e, phase="materialize-list")
        print(f"[materialize] WARN: list_dir failed for {cur}: {e}", file=sys.stderr)
        return
    for name in sorted(children):
        if _is_excluded_dir(name):
            continue
        child = cur / name
        try:
            grand = be.list_dir(child)
        except Exception:  # noqa: BLE001 — treat an unlistable child as a leaf
            grand = []
        if grand:
            _materialize_tree(be, root_path, child, prefix, stats=stats,
                              manifest=manifest, new_manifest=new_manifest,
                              dry_run=dry_run)
            continue
        # Leaf object.
        if _is_machine_local(name, prefix, full_path=child, root_path=root_path):
            continue
        # Eager-pull exclusion (). Counted, never silent: a sweep that
        # drops objects without saying so reads identically to one that found
        # nothing to drop.
        if _is_eager_pull_excluded(name, prefix):
            stats["skipped_eager_excluded"] = stats.get("skipped_eager_excluded", 0) + 1
            continue
        rel_key = f"{prefix}/{child.relative_to(root_path).as_posix()}"
        _base_mtime, base_md5 = _manifest_entry(manifest.get(rel_key))
        before = stats["pulled"]
        new_md5 = _pull_one(be, child, dry_run=dry_run, stats=stats,
                            baseline_md5=base_md5)
        stats["scanned"] += 1
        if stats["pulled"] > before:
            stats["pulled_files"].append(rel_key)
        if not dry_run and new_md5 is not None:
            try:
                mtime_ns = long_path(child).stat().st_mtime_ns
            except OSError:
                mtime_ns = None
            if mtime_ns is not None:
                new_manifest[rel_key] = {"mtime": mtime_ns, "md5": new_md5}


def materialize_firmware(be, project_root, *, dry_run: bool = False,
                         force: bool = False) -> dict:
    """Fresh-box firmware materialization ().

    Pull the governed non-agent firmware subtrees (`_FIRMWARE_SUBPATHS`) from
    S3 to local on a fresh box -- and again whenever the
    marker has aged out -- so bare-bash `world/scripts/*.sh` and plain-cat reads
    work on day 1 of a fresh own-cloud clone AND stay current afterwards. Reuses
    `_pull_one`'s no-clobber baseline gate, so it never overwrites an
    init-written default (no baseline + local differs -> S3 authoritative, pull;
    but a genuinely unpushed local edit -> skip) or a peer's cache.

    own-cloud only (no-op on local — the local files ARE the store). Throttled by
    a machine-local marker (`mind_api/state/.firmware-materialized`, which is NOT
    synced), written ONLY after a clean (error-free) pass so a partial failure
    retries on the next daemon start. The marker BOUNDS the recheck rather than
    ending it: once it is older than `_FIRMWARE_RECHECK_SECONDS` the walk runs
    again, so a box returning from a wedge/outage/restore refetches instead of
    executing stale scripts forever (g-115-8929). S3 is the leading side on that
    recheck — `_pull_one` pulls only where the store's content differs AND the
    local copy is unmodified since its last reconcile, so an unpushed local edit
    is never clobbered. `force=True` re-runs ignoring the marker entirely (test
    hook / manual re-materialize).

    Called from the background owncloud-sync thread AFTER the daemon is already
    serving (see mind_api/src/__main__._start_owncloud_sync_thread), so a slow
    first pull can never delay the daemon publish and trigger a spawn-timeout
    daemon storm. Fully fail-open: every error is counted + surfaced on stderr,
    never raised — a broken materialization must not kill the sync thread."""
    stats = {"backend": os.environ.get("STORAGE_BACKEND", "local").strip().lower(),
             "materialized_roots": [], "scanned": 0, "pulled": 0, "in_sync": 0,
             "would_pull": 0, "s3_absent": 0, "local_ahead_skipped": 0,
             "multipart_deferred": 0, "errors": 0, "pulled_files": [],
             "would_pull_files": [], "skipped": None, "recheck": False,
             "marker_age_seconds": None}
    if stats["backend"] != "own-cloud":
        stats["skipped"] = "local backend (no-op)"
        return stats
    marker = Path(project_root) / "mind_api" / "state" / ".firmware-materialized"
    try:
        marker_age = time.time() - marker.stat().st_mtime
    except OSError:
        marker_age = None  # absent (fresh box) or unreadable -> materialize
    if marker_age is not None:
        stats["marker_age_seconds"] = int(marker_age)
        # A marker stamped in the FUTURE (clock skew) reads negative and lands
        # here as "inside the window" -- deliberately the conservative side: a
        # skipped recheck costs one cycle of staleness, a spurious S3 walk on a
        # skewed clock would repeat every daemon start.
        if marker_age < _FIRMWARE_RECHECK_SECONDS and not force:
            stats["skipped"] = (f"within recheck window ({int(marker_age)}s < "
                                f"{_FIRMWARE_RECHECK_SECONDS}s since materialize)")
            return stats
        stats["recheck"] = True

    manifest = _load_pass_manifest(stats, "materialize_firmware")
    if manifest is None:
        return stats
    new_manifest = dict(manifest)
    for prefix, sub in _FIRMWARE_SUBPATHS:
        for root_path, _pfx in _roots(be, prefix):
            base = (root_path / sub) if sub else root_path
            _materialize_tree(be, root_path, base, prefix, stats=stats,
                              manifest=manifest, new_manifest=new_manifest,
                              dry_run=dry_run)
            stats["materialized_roots"].append(f"{prefix}/{sub}" if sub else prefix)

    if not dry_run:
        _commit_manifest(new_manifest, manifest)
        # Write the one-time marker ONLY on a clean pass so a partial failure
        # (some file's stat/refresh errored) retries next daemon start rather
        # than being masked forever by a premature marker.
        if stats["errors"] == 0:
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(time.strftime("%Y-%m-%dT%H:%M:%S") + "\n",
                                  encoding="utf-8")
            except OSError as e:
                print(f"[materialize] WARN: could not write marker {marker}: {e}",
                      file=sys.stderr)
    return stats


# --- fresh-box bootstrap pull (durable closer) -----------------------------
# Broader than firmware's world/scripts: the explicit pre-init --pull
# materializes the shared world/ + meta/ state so init-world.sh /
# init-meta.sh see the true (S3) .initialized marker + a populated tree,
# instead of an empty local cache — which their LOCAL-marker idempotency gate
# misreads as "fresh" and re-seeds empty stubs OVER the real S3 state (the
# fresh-own-cloud-box blank-tree failure,  / BLOCKER 9). agents/ is
# intentionally excluded: per-agent continuity is pulled freshness-aware at
# /start by pull_continuity, and a full agent-history pull here would be huge
# AND cross-machine-unsafe (a peer agent's dir is a cache of its OWNING
# machine). Extend only with SHARED roots. meta goes first: 156 objects against
# world's 251,850 (2026-12-22).
_BOOTSTRAP_ROOTS = ("meta", "world")
# init WAITS for the bootstrap pull, so a folder over this many objects is left
# to the daemon's pull sweep. Measured 2026-12-22: two archive folders held
# 240,505 of world's 251,850 objects, five hours at the measured 13 a second.
_BOOTSTRAP_FOLDER_MAX = 10000


def pull_bootstrap(be, *, only_root=None, dry_run=False):
    """Fresh-box bootstrap pull (durable closer).

    Pulls the shared world/ + meta/ state to local BEFORE init on a fresh
    own-cloud box (init-world.sh and init-meta.sh wire `--pull --root <r>` in
    FRONT of their idempotency gates) so init reads the true initialized state
    from S3 instead of re-seeding empty stubs over it.

    It IS pull_sweep (same no-clobber decision table, exclusions and error
    counting; own-cloud only) with two differences, both because init waits:

    1. A folder over _BOOTSTRAP_FOLDER_MAX objects is left to the daemon's pull
       sweep and named in stats["left_to_sweep"].
    2. `.initialized`, the file init's gate reads, is pulled LAST and only when
       nothing failed, so a pull that is cut short or incomplete leaves the gate
       open and the next /start pulls again. In listing order it came first: on
       2026-12-22 a first start interrupted after two minutes closed the gate on
       a near-empty mirror.

    `only_root` limits to one root (the per-script `--root` wiring); None pulls
    every _BOOTSTRAP_ROOTS entry. Unlike materialize_firmware there is NO
    one-time marker — the caller's local `.initialized` gate is the freshness
    signal, and the manifest + baseline make a re-run idempotent.
    """
    return pull_sweep(be, only_root=only_root, dry_run=dry_run,
                      folder_max=_BOOTSTRAP_FOLDER_MAX)


# --- periodic pull sweep ( Gap A) ---------------------------------
def _pull_errors_path() -> Path:
    return _runtime_dir() / "owncloud-pull-errors.json"


def _save_pull_errors(stats: dict) -> None:
    """Persist the last full pull's error count AND identities ().

    The pull has always counted its errors, and nothing read the count: 14
    deep tree nodes failed to pull on one box every sweep for five days while
    mirror-health said healthy, because it reads only the conflict streaks.
    mirror_health.probe() reads this file. It is rewritten by every full pull,
    so a box whose errors stop clears on its next pull, and its mtime says how
    fresh the answer is. Fail-open, like the other bookkeeping in this module.
    """
    doc = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "roots": stats.get("pulled_roots", []),
           "scanned": stats.get("scanned", 0),
           "errors": stats.get("errors", 0),
           "error_paths": stats.get("error_paths", []),
           "error_paths_truncated": stats.get("error_paths_truncated", 0)}
    p = _pull_errors_path()
    try:
        _write_runtime_file(p, json.dumps(doc, indent=0))
    except OSError as e:
        _sync_print(f"[pull-sweep] WARN: pull-errors persist failed: {e}",
                    file=sys.stderr)


def pull_sweep(be, *, only_root=None, dry_run=False, folder_max=None, budget_s=None):
    """Periodic PULL half of the mirror sweep ( Gap A).

    The push sweep is LOCAL-walk driven (os.walk + mtime manifest), so a file
    this box never touches is never re-examined and a peer's S3 advance stays
    invisible forever to RAW-read consumers (bare-bash world/scripts execs,
    grep/Read of tree .md) — the only pull path was backend read-through,
    which raw reads never trigger. Measured cost: 162/2952 world/ objects
    diverged on one box; a stale alert-sweep.sh ran in production.

    This is the S3-LIST-driven inverse: one paginated LIST per governed root,
    walked one top-level child directory at a time so a failing page costs its
    child and not the root (be.list_objects_isolated, g-115-15635; ~1 request
    per 1000 objects, no per-file HEAD; a backend without it keeps the single
    flat be.list_objects walk), then a cheap local ETag-vs-manifest-baseline
    pre-filter; only candidates
    whose S3 ETag moved off this box's baseline (or that have no baseline /
    no local copy) reach `_pull_one`, which applies the full no-clobber
    decision table (local-ahead skip, multipart defer, no-baseline snapshot
    + pull, local-absent materialize). An unchanged fleet costs LIST-only.

    Order: meta/ first, then world/; in each the root's own files, then its
    folders from the smallest up. In listing order a new box pulled audit-reports/
    (202,987 files) before conventions/, and one box held no convention file five
    and a half hours after its first start (2026-12-22). `folder_max` is
    pull_bootstrap's and its docstring explains it; the daemon passes None.

    `budget_s` is the daemon's: a root stops after that many seconds of fetching
    (counted from the end of its listing, so a slow listing cannot use it up) and
    sets `stopped_early`. The next pass lists again, so the small folders stay
    fresh while the big ones are still filling.

    Scope: world/ + meta/ (`_BOOTSTRAP_ROOTS`) — agents/ is deliberately
    excluded for the same reasons as pull_bootstrap (per-agent continuity is
    pulled freshness-aware at /start by pull_continuity; eagerly pulling
    agent dirs is huge and risks resurrecting deliberately-deleted files).
    Machine-local files never pull: basenames via _is_machine_local, and any
    key with a path segment in _EXCLUDE_DIRS (the flat LIST bypasses the
    walk-pruning that normally handles those — filter them here; the
    owncloud-local-cache-staleness node documents why pulling a machine-local
    file, e.g. changelog.jsonl, would be actively harmful).

    own-cloud only (no-op on local). Fail-open: every error counts + surfaces
    on stderr, never raises — a broken pull tick must not kill the daemon
    sweep thread. Idempotent: manifest baselines make re-runs cheap."""
    stats = {"backend": os.environ.get("STORAGE_BACKEND", "local").strip().lower(),
             "pulled_roots": [], "scanned": 0, "pulled": 0, "in_sync": 0,
             "would_pull": 0, "s3_absent": 0, "local_ahead_skipped": 0,
             "multipart_deferred": 0, "errors": 0, "pulled_files": [],
             "skipped_machine_local": 0, "skipped_eager_excluded": 0,
             "left_to_sweep": {}, "stopped_early": False, "skipped": None}
    if only_root is not None and only_root not in _BOOTSTRAP_ROOTS:
        # A root outside the scope above resolves to an EMPTY root set; the
        # sweep then reported "scanned 0" at rc 0, which reads as "nothing
        # diverged" ( F7-a). Refuse it by name instead.
        stats["refused"] = (f"root {only_root!r} is not pull-swept (scope is "
                            f"{', '.join(_BOOTSTRAP_ROOTS)}); nothing was examined")
        stats["skipped"] = stats["refused"]
        return stats
    if stats["backend"] != "own-cloud":
        stats["skipped"] = "local backend (no-op)"
        return stats
    roots = _BOOTSTRAP_ROOTS if only_root is None else (only_root,)
    manifest = _load_pass_manifest(stats, "pull_sweep")
    if manifest is None:
        return stats
    new_manifest = dict(manifest)
    for prefix in roots:
        if prefix not in ("world", "meta"):
            continue
        for root_path, _pfx in _roots(be, prefix):
            try:
                # One failing page must cost ITS child directory, not the root
                # (): the isolated lister returns the children it could
                # not finish beside every row it did list, and prunes a walk-excluded
                # child before listing it (.composite/ is about a quarter of the
                # pages). A backend without the method (the test doubles) keeps the
                # single flat walk.
                lister = getattr(be, "list_objects_isolated", None)
                if lister is not None:
                    objs, list_failures = lister(root_path, skip_dir=_is_excluded_dir)
                else:
                    objs, list_failures = be.list_objects(root_path), []
            except Exception as e:  # noqa: BLE001 — enumeration failed: count + next root
                _record_error(stats, root_path, e, phase="pull-sweep-list")
                print(f"[pull-sweep] WARN: list_objects failed for {root_path}: {e}",
                      file=sys.stderr)
                continue
            for child, child_exc in list_failures:
                _record_error(stats, root_path / child, child_exc, phase="pull-sweep-list")
                print(f"[pull-sweep] WARN: list_objects failed for {root_path / child}: "
                      f"{child_exc} (its later pages were not listed; its siblings were)",
                      file=sys.stderr)
            if not list_failures:
                stats["pulled_roots"].append(prefix)
            held = collections.Counter(rel.split("/")[0] for rel, _e, _s in objs if "/" in rel)
            if folder_max is not None:
                left = {d: n for d, n in held.items() if n > folder_max}
                stats["left_to_sweep"].update((f"{prefix}/{d}", n) for d, n in left.items())
                objs = [o for o in objs if o[0].split("/")[0] not in left]
            objs = sorted(objs, key=lambda o: (
                folder_max is not None and o[0] == ".initialized",
                held[o[0].split("/")[0]] if "/" in o[0] else 0))
            t_end = None if budget_s is None else time.monotonic() + budget_s
            for rel, etag, _size in objs:
                if t_end is not None and time.monotonic() > t_end:
                    stats["stopped_early"] = True
                    break
                if folder_max is not None and rel == ".initialized" and stats["errors"]:
                    continue  # an incomplete pull leaves init's gate open
                parts = rel.split("/")
                if any(_is_excluded_dir(seg) for seg in parts[:-1]):
                    stats["skipped_machine_local"] += 1
                    continue
                full = root_path.joinpath(*parts)
                if _is_machine_local(parts[-1], prefix, full_path=full,
                                     root_path=root_path):
                    stats["skipped_machine_local"] += 1
                    continue
                # Eager-pull exclusion () — separate counter from
                # skipped_machine_local on purpose: these objects DO sync (they
                # push, and they materialize on demand), they are merely not
                # dragged along by the sweep. Folding them into the machine-local
                # tally would misreport a shared archive as per-machine.
                if _is_eager_pull_excluded(parts[-1], prefix):
                    stats["skipped_eager_excluded"] += 1
                    continue
                stats["scanned"] += 1
                rel_key = f"{prefix}/{rel}"
                _bm, base_md5 = _manifest_entry(manifest.get(rel_key))
                base_etag = _manifest_etag(manifest.get(rel_key))
                # Cheap pre-filter: a single-part ETag equal to this box's
                # baseline md5 means S3 has not moved since the last reconcile
                # — nothing to pull (local-ahead changes are the PUSH half's
                # job). Multipart ETags never match and fall through to
                # _pull_one's defer/pull classification. : a transport-
                # ENCODED object's ETag never equals a plaintext md5, so the
                # LIST-time answer for it is the last-seen ETag the baseline
                # recorded (a legacy {mtime, md5} entry has none and falls
                # through to _pull_one's HEAD, which reads the plaintext md5
                # from metadata — one HEAD, no egress).
                if base_md5 is not None and (_etag_matches(etag, base_md5)
                                             or _etag_equal(etag, base_etag)):
                    stats["in_sync"] += 1
                    continue
                before = stats["pulled"]
                new_md5 = _pull_one(be, full, dry_run=dry_run, stats=stats,
                                    baseline_md5=base_md5)
                if stats["pulled"] > before:
                    stats["pulled_files"].append(rel_key)
                if not dry_run and new_md5 is not None:
                    try:
                        mtime_ns = long_path(full).stat().st_mtime_ns
                    except OSError:
                        mtime_ns = None
                    if mtime_ns is not None:
                        # Record the LIST-time ETag so the next tick's pre-filter
                        # can answer for an encoded object without a HEAD.
                        new_manifest[rel_key] = {"mtime": mtime_ns,
                                                 "md5": new_md5,
                                                 "etag": str(etag).strip('"')}
    # The deletion record's pull-side half (Phase 3 item 3). The LIST above only
    # visits objects the store holds, so a deleted file's copy is never seen by
    # it; the record is the only place this box can learn the copy is stale.
    if "world" in roots:
        _deletion_record.clear_copies(be, stats, new_manifest, dry_run=dry_run,
                                      record_error=_record_error)
        if not dry_run:
            _log_sweep_stats({k: v for k, v in stats.items()
                              if k.startswith("deletion_")},
                             source="pull_sweep_deletion_record")
    if not dry_run:
        _commit_manifest(new_manifest, manifest)
        # Only a FULL pull may speak for the box: a --root pull that found no
        # errors in its one root must not clear the other root's failures.
        if only_root is None and not stats["stopped_early"]:
            _save_pull_errors(stats)
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--all", action="store_true",
                   help="sweep all governed roots (world/meta/agents)")
    g.add_argument("--file", metavar="PATH",
                   help="mirror a single governed file (PostToolUse hook mode)")
    g.add_argument("--agent", metavar="NAME",
                   help="flush a single OWNED agent dir (agents/<NAME>/) — the "
                        "per-agent /stop flush scope (design §6); forces the "
                        "agents root, prunes everything else")
    g.add_argument("--pull", action="store_true",
                   help="fresh-box bootstrap: S3-list-driven PULL of world/+meta/ "
                        "to local (run BEFORE init on a fresh own-cloud clone so "
                        "init sees the true initialized state, not an empty "
                        f"cache). A folder over {_BOOTSTRAP_FOLDER_MAX} objects is left "
                        "to the daemon's pull sweep. Honors --root to limit to one "
                        "root.")
    g.add_argument("--pull-sweep", action="store_true",
                   help="periodic PULL half of the mirror sweep (g-115-2268): "
                        "one flat paginated LIST per root + ETag-vs-baseline "
                        "pre-filter, pulling only peer-advanced files via the "
                        "no-clobber classifier. Honors --root (world|meta).")
    g.add_argument("--pull-agent-scheduled", action="store_true",
                   help="timer-driven no-clobber pull of agents/<NAME>/** "
                        "(g-399-06): deletion-record-aware (never resurrects a "
                        "recorded delete), git-blob-equality replaceable, "
                        "count-only on local changes. ON by default since "
                        "g-399-08 (OWNCLOUD_SCHEDULED_AGENT_PULL=0 turns it "
                        "off). Requires --pull-agent NAME. Honors --dry-run.")
    ap.add_argument("--pull-agent", metavar="NAME",
                    help="the agent whose agents/<NAME>/** --pull-agent-scheduled "
                         "pulls (g-399-06). Required with that flag.")
    g.add_argument("--purge-propagate", action="store_true",
                   help="read newline-separated ABSOLUTE local paths on stdin "
                        "(temp-drain-purge.sh's deleted set) and delete each "
                        "one's object from the authoritative store; refuses "
                        "paths outside agents/<agent>/temp/. Prints one JSON "
                        "stats line (g-115-6196). Honors --dry-run. Takes no "
                        "path arguments: exits 2 with a usage message when "
                        "stdin is a terminal, holds no path, or stays silent "
                        "past PURGE_PROPAGATE_STDIN_TIMEOUT_S (default 10s); "
                        "exits 2 with a JSON skip line when STORAGE_BACKEND "
                        "is unset but .env.local declares own-cloud "
                        "(g-374-44).")
    ap.add_argument("--root", choices=("world", "meta", "agents"),
                    help="limit --all / --pull to one root")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what WOULD push; no S3 writes")
    ap.add_argument("--full", action="store_true",
                    help="ignore the mtime manifest; HEAD every file")
    ap.add_argument("--no-manifest", action="store_true",
                    help="do not read or write the mtime manifest")
    args = ap.parse_args()

    # A `--file` push is an explicit "put THIS file in the store" request, so a
    # no-op is a FAILED request rather than a success. On a box whose .env.local
    # declares own-cloud, an UNSET STORAGE_BACKEND means this process never
    # loaded the deployment env — a state indistinguishable from a genuine
    # local-backend box by `kind` alone, and conflating the two is a
    # silent-failure generator.
    #
    # Measured 2026-08-31 (): this exact recipe — printed verbatim by
    # owncloud-push-on-write.sh's failure message at the time (citing guard-983,
    # which never made it into the store, measured 2026-09-17; the hook no
    # longer prints a bare-CLI recipe as of ) — returned rc=0 with
    # ZERO bytes on BOTH stdout and stderr and pushed nothing, against a file
    # genuinely absent from the store. A silent
    # command is zero signals, not one (verify-before-assuming rule 4), and the
    # hook's own comment warns that such an unpushed write "WILL be reverted by
    # the next no-baseline reconcile" — so the silence loses data rather than
    # merely deferring it.
    #
    # An EXPLICIT STORAGE_BACKEND=local stays a silent no-op: that is the form
    # guard-955 mandates for every test runner on an own-cloud box, and failing
    # it would break the suite. Only the UNSET case is refused.
    # PYTEST_CURRENT_TEST exemption keeps this guard HERMETIC. test_owncloud_sync.py
    # carries an autouse fixture that DELETES STORAGE_BACKEND for every test in the
    # file, so the `is None` arm is true throughout it, and `.env.local` is the real
    # repo's — meaning a future test calling main(["--file", ...]) would pass on a
    # local-backend box and fail on an own-cloud one. That is the environment-dependent
    # split this codebase already refuses elsewhere (the same PYTEST_CURRENT_TEST signal
    # gates the daemon-spawn chokepoints, ). Nothing under test needs this
    # protection: it guards an interactive recovery recipe, not library code.
    env_unloaded = ((args.file or args.purge_propagate)
                    and os.environ.get("STORAGE_BACKEND") is None
                    and not os.environ.get("PYTEST_CURRENT_TEST")
                    and _env_local_declares_owncloud())
    if args.file and env_unloaded:
        _sync_print(
            "[sync] REFUSING --file: STORAGE_BACKEND is unset but .env.local "
            "declares own-cloud, so this process never loaded the deployment "
            "env and would push NOTHING while exiting 0.\n"
            "Preferred fix — use the daemon route, which already carries the "
            "registry-derived STORAGE_* + MIND_AWS_* context:\n"
            "  PORT=$(tr -d '[:space:]' < mind_api/state/daemon.port)\n"
            "  curl -sf -X POST \"http://127.0.0.1:$PORT/v1/admin/"
            "owncloud-sync-file?path=<urlencoded-absolute-path>\"\n"
            "  Gate on \"pushed\">=1 AND \"errors\"==0 — that route answers "
            "\"ok\": true even when it pushed nothing.\n"
            "Or load the env first, per this module's own docstring:\n"
            "  set -a; source .env.local; set +a\n"
            "  source core/scripts/_paths.sh\n"
            "If a no-op really is intended, pass STORAGE_BACKEND=local "
            "explicitly (the test-runner form, guard-955).",
            file=sys.stderr)
        return 2

    # --purge-propagate is --file's delete twin and fails the same way: a
    # no-op that exits 0 leaves every purged file's remote copy alive. Measured
    # 2026-10-05 (): a Bash shell without STORAGE_BACKEND on a box whose
    # .env.local declares own-cloud made temp-drain-purge.sh report a skip that
    # read as "this box is not own-cloud". The skip line goes to STDOUT because
    # that caller discards stderr and keeps stdout when it starts with '{'.
    if args.purge_propagate and env_unloaded:
        _sync_print(
            "[sync] REFUSING --purge-propagate: STORAGE_BACKEND is unset but "
            ".env.local declares own-cloud, so this process never loaded the "
            "deployment env and would delete NOTHING from the store while "
            "exiting 0 — every purged file's remote copy would survive.\n"
            "Load the env first, per this module's own docstring:\n"
            "  set -a; source .env.local; set +a\n"
            "  source core/scripts/_paths.sh\n"
            "If a no-op really is intended, pass STORAGE_BACKEND=local "
            "explicitly (the test-runner form, guard-955).",
            file=sys.stderr)
        print(json.dumps(
            {"skipped": "storage-backend-unset-env-local-declares-own-cloud"}))
        return 2

    # : a relative or virtual-prefix path (world/x.md, conventions/x.md)
    # resolved against the CWD, matched no governed root and exited 0 having pushed
    # nothing (guard-5478). The usage line has always said "<abs governed path>".
    if args.file and not os.path.isabs(args.file):
        _sync_print(
            f"[sync] REFUSING --file {args.file!r}: not an absolute path, so it "
            "would resolve against the current directory, match no governed "
            "root and push NOTHING while exiting 0.\n"
            "Pass the resolved absolute path:\n"
            "  source core/scripts/_paths.sh\n"
            "  py -3 core/scripts/owncloud_sync.py --file \"$WORLD_PATH/<rel>\"",
            file=sys.stderr)
        return 2

    be = _require_owncloud_backend()
    if be is None:
        return 0  # local backend — no-op

    if args.file:
        return sync_file(be, Path(args.file), dry_run=args.dry_run)

    if args.purge_propagate:
        paths, why = _read_purge_paths()
        if paths is None:
            _sync_print(
                f"[sync] REFUSING --purge-propagate: {why}. It takes no path "
                "arguments — pipe newline-separated ABSOLUTE local paths on "
                "stdin:\n"
                "  printf '%s\\n' <abs-path>... | python3 "
                "core/scripts/owncloud_sync.py --purge-propagate [--dry-run]",
                file=sys.stderr)
            return 2
        stats = propagate_temp_deletes(be, paths, dry_run=args.dry_run)
        print(json.dumps(stats))
        return 1 if stats["errors"] else 0

    if args.pull or args.pull_sweep:
        t0 = time.time()
        fn = pull_sweep if args.pull_sweep else pull_bootstrap
        stats = fn(be, only_root=args.root, dry_run=args.dry_run)
        dt = time.time() - t0
        tag = "pull-sweep" if args.pull_sweep else "pull"
        if stats.get("refused"):
            print(f"[{tag}] REFUSED: {stats['refused']}", file=sys.stderr)
            return 2
        if stats.get("skipped"):
            print(f"[{tag}] skipped: {stats['skipped']}")
            return 0
        mode = "DRY-RUN" if args.dry_run else "APPLIED"
        print(f"[{tag}] {mode} in {dt:.1f}s — roots {stats['pulled_roots']}, "
              f"scanned {stats['scanned']}, "
              f"{'would-pull' if args.dry_run else 'pulled'} "
              f"{stats['would_pull'] if args.dry_run else stats['pulled']}, "
              f"in-sync {stats['in_sync']}, s3-absent {stats['s3_absent']}, "
              f"local-ahead-skip {stats['local_ahead_skipped']}, "
              f"multipart-defer {stats['multipart_deferred']}, "
              f"errors {stats['errors']}")
        if stats["left_to_sweep"]:
            print(f"[{tag}] left to the daemon's pull sweep: "
                  + ", ".join(f"{d} ({n} files)" for d, n in stats["left_to_sweep"].items()))
        _dl = _deletion_record.summary(stats)
        if _dl:
            print(f"[{tag}] deletion record: {_dl}")
        if args.dry_run and stats["pulled_files"]:
            for p in stats["pulled_files"][:40]:
                print(f"           would pull: {p}")
            if len(stats["pulled_files"]) > 40:
                print(f"           ... and {len(stats['pulled_files']) - 40} more")
        _print_error_paths(stats)
        return 1 if stats["errors"] else 0

    if args.pull_agent_scheduled:
        if not args.pull_agent:
            _sync_print("[pull-agent-scheduled] REFUSING: --pull-agent NAME is "
                        "required with --pull-agent-scheduled.", file=sys.stderr)
            return 2
        stats = pull_agent_scheduled(be, args.pull_agent, dry_run=args.dry_run)
        if stats.get("refused"):
            print(f"[pull-agent-scheduled] REFUSED: {stats['refused']}", file=sys.stderr)
            return 2
        if stats.get("skipped"):
            print(f"[pull-agent-scheduled] skipped: {stats['skipped']}")
            return 0
        if stats.get("error"):
            print(f"[pull-agent-scheduled] FAILED: {stats['error']}", file=sys.stderr)
            return 1
        mode = "DRY-RUN" if args.dry_run else "APPLIED"
        print(f"[pull-agent-scheduled] {mode} agent={stats['agent']} in "
              f"{stats['pass_s']:.1f}s (listing {stats['listing_cost_s']:.1f}s) — "
              f"listed {stats['listed']}, "
              f"scanned {stats['scanned']}, "
              f"{'would-pull' if args.dry_run else 'pulled'} "
              f"{stats['would_pull'] if args.dry_run else stats['pulled']}, "
              f"in-sync {stats['in_sync']}, s3-absent {stats['s3_absent']}, "
              f"git-replaced {stats['git_replaced']}, "
              f"local-change-skip {stats['local_change_skipped']}, "
              f"local-ahead-skip {stats['local_ahead_skipped']}, "
              f"deletion-skip {stats['deletion_skip']}, "
              f"git-deletion-skip {stats['git_deletion_skip']}, "
              f"store-behind-git-skip {stats['store_behind_git_skip']}, "
              f"history-unknown-skip {stats['history_unknown_skip']}, "
              f"errors {stats['errors']}")
        _dl = _deletion_record.summary(stats)
        if _dl:
            print(f"[pull-agent-scheduled] deletion record: {_dl}")
        if args.dry_run and stats["would_pull_files"]:
            for p in stats["would_pull_files"][:40]:
                print(f"           would pull: {p}")
            if len(stats["would_pull_files"]) > 40:
                print(f"           ... and "
                      f"{len(stats['would_pull_files']) - 40} more")
        _print_error_paths(stats)
        return 1 if stats["errors"] else 0

    if args.no_manifest and _multi_machine():
        _sync_print("[sync] WARNING: --no-manifest disables the content baseline; on a "
              "multi-machine setup this can clobber a peer's newer S3 bytes. "
              "Prefer a manifest-backed sweep (drop --no-manifest).",
              file=sys.stderr)

    # --agent <NAME> forces the agents root, scoped to that one dir (§6).
    if args.agent:
        sweep_root, sweep_agent = "agents", args.agent
    else:
        sweep_root, sweep_agent = args.root, None

    t0 = time.time()
    stats = sweep(be, only_root=sweep_root, dry_run=args.dry_run,
                  use_manifest=not args.no_manifest, full=args.full,
                  only_agent=sweep_agent)
    dt = time.time() - t0
    mode = "DRY-RUN" if args.dry_run else "APPLIED"
    _sync_print(f"[sync] {mode} in {dt:.1f}s — scanned {stats['scanned']}, "
          f"in-sync {stats['in_sync']}, "
          f"{'would-push' if args.dry_run else 'pushed'} "
          f"{stats['would_push'] if args.dry_run else stats['pushed']}, "
          f"unchanged-skip {stats.get('skipped_unchanged', 0)}, "
          f"stale-skip {stats.get('stale_skipped', 0)}, "
          f"conflict-skip {stats.get('diverged_skipped', 0)}, "
          f"{'version-would-adopt' if args.dry_run else 'version-adopt'} "  # 
          f"{stats.get('version_adopt_would', 0) if args.dry_run else stats.get('version_adopted', 0)}, "
          f"version-adopt-unfinished {stats.get('version_adopt_incomplete', 0)}, "
          f"merge-lane-frozen {stats.get('merge_lane_frozen', 0)}, "  #  class (a)
          f"nobaseline-skip {stats.get('nobaseline_skipped', 0)}, "
          f"{'nobaseline-would-reconcile' if args.dry_run else 'nobaseline-reconcile'} "
          f"{stats.get('nobaseline_would_reconcile', 0) if args.dry_run else stats.get('nobaseline_reconciled', 0)}, "
          f"multipart-skip {stats.get('multipart_deferred', 0)}, "
          f"pruned-agents {stats.get('pruned_agents', 0)}, "
          f"manifest-saves-lost {stats.get('manifest_saves_lost', 0)}, "  # 
          f"conflicts {stats['conflicts']}, errors {stats['errors']}")
    _dl = _deletion_record.summary(stats)
    if _dl:
        _sync_print(f"[sync] deletion record: {_dl}")
    if args.dry_run and stats["push_paths"]:
        for p in stats["push_paths"][:40]:
            print(f"           would push: {p}")
        if len(stats["push_paths"]) > 40:
            print(f"           ... and {len(stats['push_paths']) - 40} more")
    # NOT dry-run-gated, unlike the success list above (). An error
    # in an APPLIED run is exactly when the name is needed; printing the
    # identities of what WORKED while printing failures as a bare count is the
    # asymmetry that let `errors 8` run for days naming nothing.
    _print_error_paths(stats)
    return 1 if stats["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
