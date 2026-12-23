#!/usr/bin/env python3
"""Cold-snapshot the precious world/ + meta/ prefixes to a retention-immune key.

WHY THIS EXISTS (g-328-44, measured 2026-07-31)
------------------------------------------------
The own-cloud bucket's lifecycle tightened `expire-noncurrent-versions`
NoncurrentDays 90 -> 14. That shrank the accidental-overwrite/delete recovery
window 6.4x for every object in the store.

The natural assumption is that `.history` copy-on-write snapshots cover this.
They do not, and the reason is structural rather than a bug:

  `.history` is in owncloud_sync._EXCLUDE_DIRS, so snapshot files are
  MACHINE-LOCAL and never reach the object store at all.

Measured three independent ways on 2026-07-31 (a fleet box): `.history` is a literal
member of `_EXCLUDE_DIRS`; `OwnCloudBackend._machine_local()` returns True for a
snapshot path; and a list of the corresponding S3 prefix returns 0 objects. So
`.history` protects against a local mistake on ONE box and dies with that box —
it does not extend the object store's recovery window by one second.

Census the same day (excluded dirs pruned), across all three governed roots:

    world/ + meta/ ................. 1959 files
      covered by .history (local) ..... 74
      machine-local telemetry ......... 18   (acceptable loss)
      in the store, NO .history ..... 1867   <-- 14-day net and nothing else
        of which knowledge-tree nodes 1329
                  world/scripts ....... 180  (gitignored external path)
                  world/conventions .... 89  (gitignored external path)

    agents/ ........................ 6095 files
      machine-local ..................... 6
      in the store .................. 6089   <-- LARGER than world+meta
        of which experience records .. 3914
                  temp/ (scratch) .... 1278  (acceptable loss, own drain cycle)
                  journal ............. 424
                  health .............. 257
      agent dirs carrying any .history ... 1 of 5

THE TWO ROOTS ARE NOT EQUALLY EXPOSED — and the asymmetry is the reverse of
what file counts suggest. Measured, not assumed (`git ls-files`, `git remote`):

    world/ + meta/  -- NOT git-tracked. They are external gitignored paths
                       (CLAUDE.md "External paths"). The 14-day noncurrent
                       window is the ONLY layer that survives losing a box.
    agents/**       -- git-tracked AND pushed to a GitHub remote, so experience
                       (502/503), journal (58/58), health (46/46), self.md and
                       curriculum.yaml already HAD an off-box second net AT THIS
                       MEASUREMENT. agents/<agent>/session/ is the exception: 0
                       of 96 tracked. The premise ends where the owner takes the
                       loop-written stores out of git (g-115-16885 step 4): the
                       store is then their second net, and a machine-local
                       ledger has no net but this snapshot (sections below).

So agent dirs are the LARGER surface but the BETTER-protected one, and world +
meta -- a third the file count -- carry nearly all the real exposure. They are
still snapshot together, for two reasons git does not cover: `session/` is
untracked, and a snapshot is a point-in-time COHERENT set across all three
roots, which a stream of independent commits is not.

This paragraph is the corrected version. The first draft asserted the opposite
split from memory -- that self.md was tracked and experience/journal/health were
not -- and one `git ls-files` falsified it. The extension is still right; the
reason written down for it was wrong until it was measured.

AGENT DIRS: THE SECOND NET IS GIT, AND THE LOCAL FILE IS ONLY A CACHE (g-115-16885)
---------------------------------------------------------------------------------
The paragraph above holds for a git-tracked agent store and stops holding for
any loop-written store the owner takes out of git (g-115-16885 step 4). It also
never said the local copy is a faithful copy of the STORE, and for an agent this
box does not run it is not. Measured 2026-12-02 against the 2026-12-01T21:48Z
snapshot (212,691 files, 4,829,275,430 bytes):

    the agent the ticking box runs ..... 5 of 5 stores checked held the newest
                                         store version
    echo, foxtrot, zeta ................ 2.3 to 3.3 h behind the store
    bravo journal, skill-invocations ... 20.7 h behind the store
    bravo aspirations.jsonl ............ matched none of 169 store versions
                                         (the length of 10 of them, other bytes)
    class (ii) store files absent ...... 82 of 31,266 (107,289,553 of
                                         343,846,983 bytes): 19 by the archive
                                         marker (107,088,681 B) and 63 other
                                         (200,872 B), of which 60 were first
                                         written after the receipt and 3 were
                                         in the store and not on the disk

So under agents/ the snapshot copies the STORE (_AgentStore: one listing per
agent dir, the store's bytes for every file whose local copy is not the
store's), includes the archive files (they are class (ii) stores, and
~111 MB against a 4.8 GB archive), and puts agents/ FIRST in the archive: a
restore of two agents' stores streamed 4,755,302,400 of 4,829,275,430
compressed bytes (98.5 percent, 120 s) to reach them when they came last.

The store also lists keys its own reader will not serve, and holds bodies that
reader would alter. Measured 2026-12-02: of 8,740 agent keys the store lists that
are not on this box's disk, 84 are machine-local paths (session signals, objects
last written between 2026-09-11 and 2026-11-30) whose authoritative read is a
LOCAL read and so finds nothing. They are named in the receipt (store_skipped,
why store-unserved) and not archived, because the backend does not treat them as
store data. And the codec gunzips any body that starts with the gzip magic, so
that same read returns the CONTENTS of a .gz file (396,346 bytes of text for a
46,101-byte archive): a .gz name is read raw (_AgentStore._fetch). 19 agent .gz
keys exist and each equals its local copy, so none is fetched today.

MACHINE-LOCAL FILES ARE PER BOX, SO THEIR SNAPSHOT IS TOO (g-115-16885 F1)
--------------------------------------------------------------------------
The sync classes some agent files machine-local (`owncloud_sync._EXCLUDE_NAMES`,
`_EXCLUDE_DIRS`): they never reach the store. Measured 2026-12-03 on a worker box,
under the agent dirs and after the `_keep` filter: 61 files, 38,523,974 bytes. The
per-agent `changelog.jsonl` is 7 of them (35,610,954 B), `session/` is 48 files
(2,912,232 B), the rest is 6 small files. Until step 4 git carried every changelog to
every box. Step 4 takes it out of git, and from then on the file exists only on the
boxes that WRITE it: an agent whose Bodies run on several boxes has one file per box
under one name, and every other box keeps a FROZEN copy from the untrack day.

So the snapshot treats a machine-local agent file by who writes it:

  - It archives one only for an agent THIS BOX RUNS (`_agents_run_here`: a session dir
    of that agent was written here within COLD_SNAPSHOT_RUN_HERE_DAYS, default 14;
    `sessions/` is machine-local, so the local disk is the authority for it). A frozen
    copy is named in the receipt (`local_only_not_run_here`) and left out: a restore of
    agent X from a box that does not run X would otherwise hand back an untrack-day
    ledger with nothing saying so.
  - It archives them on EVERY box that runs the agent, not only on the box that wins the
    fleet-wide cadence marker: `--local-only` builds just those files, with no store
    listing, under `<prefix>/local/<box>/<stamp>/`, and cold-snapshot-tick.py `--lane
    local` claims it per BOX. The receipt names the box and the agents it ran for. A box
    that runs no agent archives nothing and says so (`nothing-to-archive`).

The class is the backend's own (`OwnCloudBackend._machine_local`), not "the store lists no
object for it": the store still holds stale `changelog.jsonl` objects for four agents (425,435
bytes against 9,660,354 local on one of them), and those files must count as machine-local.

WHY A UNIQUE KEY IS THE FIX
---------------------------
The lifecycle was READ, not assumed (archive-before-delete.md step 2 — "when
the identity cannot READ the recovery config, treat the layer as ABSENT"):

    abort-incomplete-multipart      prefix=''  AbortIncompleteMPU 7d
    expire-noncurrent-versions      prefix=''  NoncurrentDays 14
    (no current-version Expiration rule exists)

Only NONCURRENT versions expire. An object written at a key that is never
overwritten stays CURRENT forever, so no retention clock touches it. That is
exactly the archive-before-delete.md step-3 "current-version copies are the
retention-immune form" shape, and it is why each run writes a fresh
timestamped key instead of updating one.

PREFIX CONSTRAINT (measured, not inferred)
------------------------------------------
Snapshots go under the env's OWN prefix (`<customer_prefix><env_id>/`), NOT the
shared top-level `graveyard/`. The backend principal was probed directly:
PutObject under the env prefix SUCCEEDS; PutObject under top-level `graveyard/`
returns AccessDenied. That matches the archive-aws-graveyard forged skill, whose
delete leg routes through efs-ssh.sh for exactly this reason.

Note the principal is the BACKEND CLIENT's, which is not necessarily the one the
SDK's default credential chain reports — those named two different identities on
the measuring box, so a capability probe run through the default chain describes
a client this script never uses. Verification here reads a single object's
metadata rather than listing a prefix, because the list permission is denied to
this principal.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import socket
import sys
import tarfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _paths import META_DIR, SESSIONS_DIRNAME, WORLD_DIR, agents_root  # noqa: E402


# ---------------------------------------------------------------------------
# WHERE THE ARCHIVE GOES — the per-writer endpoint policy ()
#
# STORAGE_S3_ENDPOINT_URL is read by the client factory, so every writer that
# resolves through get_backend() follows an object-store cutover at once. This
# writer must NOT: its whole purpose is a copy held OUTSIDE the live store's
# blast radius, and after a flip to a self-hosted store the "outside" copy would
# land on the same disk as the thing it protects — silently, reporting success
# every run (guard-6373). So the target is resolved HERE, as a pure decision
# over the environment, and the resolved values are printed before anything
# else happens (guard-5551):
#
#   live store is AWS (no override)        -> share the live bucket, as before
#   live store flipped, no COLD_SNAPSHOT_*  -> REFUSE (refused-colocated, rc 2)
#   COLD_SNAPSHOT_* fully set              -> a dedicated backend on that target
#   COLD_SNAPSHOT_* partially set          -> REFUSE (refused-partial-config)
#   COLD_SNAPSHOT endpoint == live endpoint -> REFUSE (same hardware)
#
# A refusal is a FAILED run on purpose: cold-snapshot-tick.py files an
# Investigate on any verdict that is not ok, which is exactly the loudness the
# silent-relocation failure lacked.
# ---------------------------------------------------------------------------
COLD_TARGET_VARS = ("COLD_SNAPSHOT_S3_BUCKET",
                    "COLD_SNAPSHOT_AWS_ACCESS_KEY_ID",
                    "COLD_SNAPSHOT_AWS_SECRET_ACCESS_KEY")
COLD_ENDPOINT_VAR = "COLD_SNAPSHOT_S3_ENDPOINT_URL"
AWS_REGIONAL = "aws-regional"


def resolve_cold_target(env) -> dict:
    """Pure: decide where the archive goes from an env MAPPING (never IO).

    Returns a dict with `mode` in {local, live, pinned, refused}; a refusal
    carries `verdict` (the run's verdict string) and `reason`.
    """
    def _get(k):
        return (env.get(k) or "").strip()

    live_endpoint = _get("STORAGE_S3_ENDPOINT_URL")
    live_bucket = _get("STORAGE_S3_BUCKET")
    kind = (_get("STORAGE_BACKEND") or "local").lower()
    base = {"backend": kind, "live_bucket": live_bucket,
            "live_endpoint": live_endpoint or AWS_REGIONAL}
    if kind != "own-cloud":
        return {**base, "mode": "local",
                "reason": "STORAGE_BACKEND is not own-cloud: no remote "
                          "retention clock to protect against"}
    present = {v: bool(_get(v)) for v in COLD_TARGET_VARS}
    n_set = sum(present.values())
    if n_set == 0:
        if live_endpoint:
            return {**base, "mode": "refused", "verdict": "refused-colocated",
                    "reason": "STORAGE_S3_ENDPOINT_URL is set (the live store is "
                              "not AWS) and no COLD_SNAPSHOT_* target is "
                              "configured, so the DR archive would land on the "
                              "store it exists to protect. Set "
                              + ", ".join(COLD_TARGET_VARS)
                              + f" (+ optional {COLD_ENDPOINT_VAR})."}
        return {**base, "mode": "live", "endpoint": AWS_REGIONAL,
                "bucket": live_bucket,
                "reason": "live store is AWS: the archive shares its bucket at "
                          "a never-overwritten key (pre-cutover posture)"}
    if n_set != len(COLD_TARGET_VARS):
        missing = sorted(v for v, ok in present.items() if not ok)
        return {**base, "mode": "refused", "verdict": "refused-partial-config",
                "reason": "COLD_SNAPSHOT_* is partially configured; missing "
                          + ", ".join(missing)}
    cold_endpoint = _get(COLD_ENDPOINT_VAR)
    if live_endpoint and cold_endpoint == live_endpoint:
        return {**base, "mode": "refused", "verdict": "refused-colocated",
                "reason": f"{COLD_ENDPOINT_VAR} names the live store's own "
                          "endpoint: same hardware is not outside the blast "
                          "radius, whatever the bucket"}
    # Both endpoints empty resolve to the SAME place (aws-regional), so the
    # equality test above, guarded by `live_endpoint and`, never sees the case
    # where they are most equal. There the bucket is the only separation left.
    cold_bucket = _get("COLD_SNAPSHOT_S3_BUCKET")
    if not live_endpoint and not cold_endpoint and cold_bucket == live_bucket:
        return {**base, "mode": "refused", "verdict": "refused-colocated",
                "reason": "both endpoints resolve to aws-regional and "
                          "COLD_SNAPSHOT_S3_BUCKET equals STORAGE_S3_BUCKET: "
                          "the archive would land in the live bucket it protects"}
    return {**base, "mode": "pinned", "endpoint": cold_endpoint or AWS_REGIONAL,
            "bucket": _get("COLD_SNAPSHOT_S3_BUCKET"),
            "reason": "dedicated DR target, independent of the live store"}


def target_line(target: dict) -> str:
    """The guard-5551 first line: every value that selects the destination."""
    return (f"[target] mode={target['mode']} "
            f"cold_endpoint={target.get('endpoint', '-')} "
            f"cold_bucket={target.get('bucket', '-')} "
            f"live_endpoint={target['live_endpoint']} "
            f"live_bucket={target['live_bucket'] or '-'} "
            f"backend={target['backend']}")


def build_cold_backend(target: dict):
    """The backend the archive is written through, or None for `local`.

    `live` reuses the process-wide backend. `pinned` builds a SEPARATE
    OwnCloudBackend from an overlaid copy of the env — never by mutating
    os.environ, which would also repoint get_backend()'s cached instance.
    """
    if target["mode"] == "local":
        return None
    from storage_backend import get_backend
    live = get_backend()
    if not hasattr(live, "s3"):
        return None
    if target["mode"] == "live":
        return live
    from owncloud_backend import OwnCloudBackend
    env = dict(os.environ)
    env["STORAGE_S3_BUCKET"] = target["bucket"]
    env["STORAGE_S3_ENDPOINT_URL"] = (
        "" if target["endpoint"] == AWS_REGIONAL else target["endpoint"])
    env["MIND_AWS_ACCESS_KEY_ID"] = os.environ["COLD_SNAPSHOT_AWS_ACCESS_KEY_ID"]
    env["MIND_AWS_SECRET_ACCESS_KEY"] = os.environ["COLD_SNAPSHOT_AWS_SECRET_ACCESS_KEY"]
    return OwnCloudBackend.from_env(env=env)

try:
    AGENTS_DIR = agents_root()
except Exception:  # unresolvable agents root -- world/meta still snapshot
    AGENTS_DIR = None

# Directory segments never worth cold-snapshotting. `.history` is excluded for a
# different reason than the rest: it is itself the local snapshot store, so
# including it would square the archive size for no recovery value (the live
# files it shadows are already in the tarball).
#
# `temp` is the agent scratch store, which has its own drain lifecycle
# (temp-store.md) -- 1278 files on the measuring box, none of them state worth
# restoring.
_SKIP_DIRS = {
    ".history", ".locks", "__pycache__", ".git", "node_modules",
    ".pytest_cache", "presence", "sessions", "temp",
}


def _roots():
    """(root, archive_prefix) pairs to snapshot, in archive order.

    AGENT DIRS ARE NOT OPTIONAL, and leaving them out is the easy mistake: the
    originating goal named `agents/<agent>/health/*.jsonl` as its one known
    example, so it is tempting to treat agent state as a footnote to world/meta.
    Measured on a fleet box 2026-07-31, agent dirs are the LARGEST synced surface of
    the three -- 6089 files reach the object store, against 1959 for
    world+meta -- and they carry 3914 experience records, 424 journal entries
    and every agent's `self.md` identity file. Only one agent dir on that box
    had any `.history` store at all, so for the rest the 14-day noncurrent
    window was the sole recovery layer for the entire learning archive.

    ORDER IS RECOVERY TIME: agent dirs come FIRST, so a restore that stops
    reading after its last wanted agent member streams the head of the archive,
    not the 13 GB of world/ that used to precede it (g-115-16885).
    """
    pairs = []
    if AGENTS_DIR and AGENTS_DIR.exists():
        for adir in sorted(p for p in AGENTS_DIR.iterdir() if p.is_dir()):
            pairs.append((adir, f"agents/{adir.name}"))
    pairs += [(WORLD_DIR, "world"), (META_DIR, "meta")]
    return pairs

# Suffixes whose content is regenerable telemetry / already-consumed reports.
# Excluded to keep the archive to irreplaceable state. Deliberately NOT a
# blanket *.jsonl skip: aspirations/reasoning-bank/guardrails are .jsonl and are
# the most precious files in the store.
_SKIP_SUFFIXES = ("-telemetry.jsonl", "-metrics.jsonl", ".tmp", ".lock")

# Rolled-off audit archives, excluded by default and restorable with
# --include-archives. This is the goal's step-2 classification, and it is a
# measurement rather than a taste call (2026-07-31):
#
#     archives ................. 289.0MB across    13 files   (66% of bytes)
#     knowledge tree nodes ......  10.6MB across  1331 files
#     world/scripts .............   1.9MB across   184 files
#     world/conventions .........   1.0MB across    89 files
#
# The whole irreplaceable core is ~13.5MB; two changelog archives alone are
# 269MB. Archives are append-only rolled-off history whose live head is already
# in the snapshot, so paying 20x the bytes every run to re-ship immutable tails
# would make a frequent cadence unaffordable — and an unaffordable cadence is
# how a backup silently stops running. Excluded by DEFAULT, never
# unconditionally: --include-archives produces the complete set when a
# migration or audit needs it.
# `gate-firings` is the STEM, not the legacy basename, and that is load-bearing
# (). Since GATE_FIRINGS_SEGMENTED flipped on, the store is written as
# `gate-firings-YYYY-MM-DD.jsonl` date segments (see `_gate_log.segment_name`,
# the one writer rule). The marker read `gate-firings.jsonl` and matches by
# SUBSTRING, so it stopped matching the files the store actually grows: every
# segment was being INCLUDED in every cold snapshot — ~1 MB/day of exactly the
# audit tail this marker exists to exclude, 31 segments / 88 MB measured on
# a fleet box 2026-09-16. The stem also excludes `gate-firings.spool.jsonl` and its
# `.last-flush` pointer, which is correct: both are machine-local drain state
# (`owncloud_sync._EXCLUDE_NAMES`), not part of the shared store, and
# `_gate_log.firings_paths` excludes them from the store for the same reason.
_ARCHIVE_MARKERS = ("-archive.jsonl", "gate-firings")


def _is_archive(rel: str) -> bool:
    """True for rolled-off audit archives (see _ARCHIVE_MARKERS)."""
    base = rel.rsplit("/", 1)[-1]
    # Catches both `x-archive.jsonl` and sidecar copies like
    # `changelog-archive.jsonl.8cA3dEA5`, which carry the same bytes twice.
    return any(m in base for m in _ARCHIVE_MARKERS) or ".bak-" in base


def _keep(rel_posix: str, include_archives: bool = False) -> bool:
    """True for a path under a root that the snapshot archives.

    ONE filter for a file on disk and a key in the store, so the two
    enumerations of an agent dir cannot drift apart."""
    parts = rel_posix.split("/")
    if any(seg in _SKIP_DIRS for seg in parts[:-1]):
        return False
    if parts[-1].endswith(_SKIP_SUFFIXES):
        return False
    return include_archives or not _is_archive(rel_posix)


def _gap_list(notes):
    """Where _iter_precious names a directory it cannot list; None (raise) without notes."""
    return notes.setdefault("unlisted_dirs", []) if notes is not None else None


def _iter_precious(root: Path, include_archives: bool = False, extra_rels=(), gaps=None):
    """Yield (abs_path, rel_posix) for files worth archiving under `root`.

    `extra_rels` are paths the STORE holds that are not on this disk (an agent
    dir read from the store, `_AgentStore`): they pass the same filter and join
    the same order.

    The walk never enters a _SKIP_DIRS directory (g-378-17433: a directory chain past
    PATH_MAX under temp/ raised ENAMETOOLONG and the run died before its JSON). Any
    other directory it cannot list goes in `gaps` as {path, why}; with no `gaps`
    list it raises, so nothing is dropped in silence."""
    if not root or not root.exists():
        return
    found = {}

    def _unlistable(exc):
        if gaps is None:
            raise exc
        name = str(getattr(exc, "filename", None) or root)
        try:
            name = str(Path(name).relative_to(root))
        except ValueError:
            pass
        gaps.append({"path": name.replace("\\", "/")[:300], "why": type(exc).__name__})

    for dirpath, dirnames, filenames in os.walk(root, onerror=_unlistable):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for fname in filenames:
            path = Path(dirpath) / fname
            if not os.path.isfile(path):
                continue
            rel_posix = str(path.relative_to(root)).replace("\\", "/")
            if _keep(rel_posix, include_archives):
                found[rel_posix] = path
    for rel in extra_rels:
        if rel not in found and _keep(rel, include_archives):
            found[rel] = root / rel
    for rel, path in sorted(found.items(), key=lambda kv: kv[1]):
        yield path, rel


_GZIP_NAMES = (".gz", ".tgz")  # stored as the file's own bytes; the reader gunzips them (_fetch)
_S3_ABSENT = ("NoSuchKey", "404", "NotFound")


class _AgentStore:
    """What the STORE holds under one agent dir ( step 2b).

    Under own-cloud the local file of an agent dir is a cache, and for an agent
    this box does not run it is a cache nothing refreshes (agents/ is outside the
    eager pull; `_fresh_read.read_text_authoritative`). One listing per agent dir
    (one request per 1000 objects, with ETag and size) decides, per file, whether
    the local bytes are the store's, and only a file that is not gets fetched:
    measured 30,737 of 31,333 mirrored agent files agree, so about 2 percent.

    A backend with no listing (LocalBackend: the files ARE the store) reads the
    local file exactly as before. A listing that FAILS degrades to the local walk
    and is reported in `error`, never silently: the snapshot still runs, which
    beats no snapshot, and the receipt names what it could not ask.
    """

    def __init__(self, adir: Path):
        self.entries = None  # {rel: (etag, size)}; None = nothing to ask, or the listing failed
        self.error = None
        self.be = None
        try:
            from storage_backend import get_backend
            be = get_backend()
            if hasattr(be, "list_objects"):
                self.entries = {rel: (etag, size)
                                for rel, etag, size in be.list_objects(adir)}
                self.be = be
        except Exception as exc:  # noqa: BLE001 -- degrade to the local walk, and say so
            self.entries, self.be = None, None
            self.error = f"{type(exc).__name__}: {exc}"

    def store_only(self):
        """Every rel the store holds; the walk keeps the ones not on disk."""
        return sorted(self.entries) if self.entries else ()

    def _fetch(self, path: Path) -> bytes:
        """The store's bytes for `path`, as the FILE holds them.

        `read_authoritative_bytes` gunzips any body that starts with the gzip
        magic (`_owncloud_codec.decode` is magic-authoritative): right for a hot
        store the writer gzipped, wrong for a `.gz` file, whose body IS the file.
        The writer never encodes a `.gz` key, so that name is read raw.
        """
        if path.suffix.lower() not in _GZIP_NAMES:
            return self.be.read_authoritative_bytes(path)
        try:
            return self.be.s3.get_object(Bucket=self.be.bucket,
                                         Key=self.be._s3_key(path))["Body"].read()
        except Exception as exc:  # noqa: BLE001 -- a vanished key reads like the backend's own absent
            resp = getattr(exc, "response", None)
            if isinstance(resp, dict) and (resp.get("Error") or {}).get("Code") in _S3_ABSENT:
                raise FileNotFoundError(str(path)) from exc
            raise

    def read(self, path: Path, rel: str):
        """(bytes, source). Raises OSError when a local file cannot be read and the
        store has no object for it; returns (None, why) for a store-only key that
        yields no bytes (below), which the caller names and does not archive.

        source: "local"           no store to ask, or its listing failed
                "same"            the local bytes are the store's
                "store"           the store's bytes replaced a different or
                                  missing local copy
                "local-ahead"     the local file extends the store's (appends
                                  not pushed yet), so it is the fuller copy
                "local-only"      the store holds no object for it (a
                                  machine-local file)
                "local-fallback"  the store read failed; the local copy is kept
        why (bytes is None: nothing local to keep):
                "store-unserved"  the store lists the key and its reader serves no
                                  copy: a machine-local path (its authoritative
                                  read is a LOCAL read) or an object deleted since
                                  the listing
                "store-failed"    the store read raised
        """
        try:
            local, local_err = path.read_bytes(), None
        except OSError as exc:
            local, local_err = None, exc

        def _from_local(source):
            if local is None:
                raise local_err
            return local, source

        if self.entries is None:
            return _from_local("local")
        entry = self.entries.get(rel)
        if entry is None:
            return _from_local("local-only")
        etag, size = entry
        if (local is not None and size == len(local)
                and hashlib.md5(local).hexdigest() == etag.strip('"')):
            return local, "same"
        try:
            store = self._fetch(path)
        except FileNotFoundError:
            return (local, "local-only") if local is not None else (None, "store-unserved")
        except Exception:  # noqa: BLE001 -- keep the copy we have; the entry says so
            return (local, "local-fallback") if local is not None else (None, "store-failed")
        if local is None:
            return store, "store"
        if local == store:
            return local, "same"
        if local.startswith(store):
            return local, "local-ahead"
        return store, "store"


def _agent_store(root: Path, prefix: str, notes):
    """The store view of an agent root, or None for world/ and meta/."""
    if not prefix.startswith("agents/"):
        return None
    store = _AgentStore(root)
    if store.error and notes is not None:
        notes.setdefault("agent_store_errors", {})[prefix] = store.error
    return store


def _agent_source_counts(entries) -> dict:
    """{source: files} over the agent entries; an entry with no `source` key
    read the same bytes as the store (or there is no store to differ from)."""
    out = {}
    for e in entries:
        if e["path"].startswith("agents/") and "error" not in e:
            s = e.get("source", "same")
            out[s] = out.get(s, 0) + 1
    return out


def _note_skip(notes, arc: str, why: str) -> None:
    """A store-listed agent key that yielded no bytes: named, never archived."""
    if notes is not None:
        notes.setdefault("store_skipped", []).append({"path": arc, "why": why})


def _note_frozen(notes, arc: str) -> None:
    """A machine-local file of an agent this box does not run: named, never archived."""
    if notes is not None:
        notes.setdefault("local_only_not_run_here", []).append(arc)


RUN_HERE_DAYS_ENV = "COLD_SNAPSHOT_RUN_HERE_DAYS"
DEFAULT_RUN_HERE_DAYS = 14.0
LOCAL_LANE_DIR = "local"                 # <prefix>/local/<box>/<stamp>/, the tick's per-box marker beside it
LOCAL_ARCHIVE_NAME = "machine-local.tar.gz"
# A run puts STARTED_MARKER beside its archive before the upload and VERIFIED_MARKER only
# once its verdict is ok, so the snapshot prune can tell a failed run from a backup
# (cold-snapshot-tick.py prune_old_snapshots; research desk finding, 2026-12-12).
STARTED_MARKER = "started.json"
VERIFIED_MARKER = "verified.json"
# A run whose archive landed whole (its size verified) but whose verdict is degraded
# puts DEGRADED_MARKER there instead: not a clean backup, but the prune keeps the newest
# one of a month that has no clean backup, so no month is left with no copy.
DEGRADED_MARKER = "degraded.json"


def box_name() -> str:
    """This box as a key-safe string: MACHINE_ID (.env.local), else the hostname.

    MACHINE_ID is what the own-cloud backend stamps on a runner claim and a lock
    holder (`OwnCloudBackend.from_env` refuses to start without it), so it names
    this box everywhere else too. The hostname covers a box that has none."""
    raw = (os.environ.get("MACHINE_ID") or "").strip()
    if not raw or raw.lower() == "unknown":
        raw = socket.gethostname()
    return re.sub(r"[^A-Za-z0-9._-]", "-", raw)[:64] or "unknown-box"


def _run_here_days() -> float:
    try:
        v = float(os.environ.get(RUN_HERE_DAYS_ENV) or DEFAULT_RUN_HERE_DAYS)
        return v if v > 0 else DEFAULT_RUN_HERE_DAYS
    except ValueError:
        return DEFAULT_RUN_HERE_DAYS


def _agents_run_here(notes=None, now=None) -> set:
    """The agents THIS box runs: those with a session dir written here within the last
    COLD_SNAPSHOT_RUN_HERE_DAYS days.

    An interactive, a reducer and a worker Body each keep their state in
    agents/<name>/sessions/<sid>/, and an atomic rewrite there moves that dir's mtime.
    `sessions/` is machine-local and no git or store copy of it reaches another box, so
    the local disk is the authority for it: a box that never ran X has no session of X,
    whatever git delivered. A directory's mtime moves on every create, rename and unlink
    inside it, so the newest of the sessions dir and its direct children is the signal.
    The names are recorded in `notes["agents_run_here"]` for the receipt."""
    horizon = (time.time() if now is None else now) - _run_here_days() * 86400
    out = set()
    for root, prefix in _roots():
        if not prefix.startswith("agents/"):
            continue
        sdir = root / SESSIONS_DIRNAME
        try:
            newest = sdir.stat().st_mtime
        except OSError:
            continue
        try:
            with os.scandir(sdir) as it:
                for ent in it:
                    try:
                        newest = max(newest, ent.stat().st_mtime)
                    except OSError:
                        continue  # an entry that vanished mid-scan says nothing either way
        except OSError:
            pass  # the dir's own mtime stands
        if newest >= horizon:
            out.add(root.name)
    if notes is not None:
        notes["agents_run_here"] = sorted(out)
    return out


def _machine_local_fn():
    """The backend's own machine-local classifier, or None when it has none.

    `OwnCloudBackend._machine_local(path)` is the sync's exclusion policy applied to one
    path, so what this module calls machine-local is by construction what the sync never
    pushes. A backend without it (LocalBackend: the files ARE the store) has no
    machine-local class here: the fleet lane then archives as before and the local lane
    has nothing to archive."""
    try:
        from storage_backend import get_backend
        return getattr(get_backend(), "_machine_local", None)
    except Exception:  # noqa: BLE001 -- no classifier: the fleet lane archives as before
        return None


def _skip_for_lane(root: Path, prefix: str, arc: str, path: Path, ml, run_here,
                   local_only: bool, notes) -> bool:
    """True when the machine-local rules leave `path` out of this lane (F1, module docstring).

    fleet lane: a machine-local agent file of an agent this box does not run is a FROZEN
                copy: named in the notes and never archived. Everything else is archived
                as before.
    local lane: only the machine-local files of the agents this box runs."""
    if not prefix.startswith("agents/") or ml is None:
        return local_only
    mine = root.name in run_here
    if local_only:
        return not (mine and ml(path))
    if not mine and ml(path):
        _note_frozen(notes, arc)
        return True
    return False


def build_manifest(include_archives: bool = False, notes=None, local_only: bool = False):
    """Enumerate what WOULD be archived, with per-file sha256.

    The enumeration is the integrity baseline (archive-before-delete.md step 1),
    so it is produced before the tarball and stored inside the receipt.
    """
    entries = []
    total = 0
    run_here, ml = _agents_run_here(notes), _machine_local_fn()
    for root, prefix in _roots():
        if local_only and not (prefix.startswith("agents/") and root.name in run_here):
            continue  # the local lane reads only the agents this box runs
        store = None if local_only else _agent_store(root, prefix, notes)
        # Agent dirs hold class (ii) stores, archives included (module docstring);
        # the rolled-off tails the marker exists for are world/meta's.
        inc = include_archives or prefix.startswith("agents/")
        for path, rel in _iter_precious(root, inc, store.store_only() if store else (),
                                        gaps=_gap_list(notes)):
            if _skip_for_lane(root, prefix, f"{prefix}/{rel}", path, ml, run_here,
                              local_only, notes):
                continue
            if (store is None or store.entries is None) and _is_archive(rel) and not local_only:
                # The eager pull never re-pulls an archive, so snapshot the
                # store copy, not a stale mirror ().
                from _fresh_read import refresh_for_read
                refresh_for_read(path, label="cold-snapshot")
            try:
                data, source = (store.read(path, rel) if store
                                else (path.read_bytes(), "local"))
            except OSError as exc:  # unreadable file is a reported gap, not a crash
                entries.append({"path": f"{prefix}/{rel}", "error": str(exc)})
                continue
            if data is None:  # the store lists it and yields no bytes: named, not archived
                _note_skip(notes, f"{prefix}/{rel}", source)
                continue
            entry = {
                "path": f"{prefix}/{rel}",
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            if source not in ("same", "local"):
                entry["source"] = source
            entries.append(entry)
            total += len(data)
    return entries, total


def build_snapshot(include_archives: bool = False, notes=None, local_only: bool = False):
    """ONE walk: read each file ONCE, hash those bytes, tar those same bytes.

    Returns (entries, total_bytes, tar_gz_blob).

    `local_only` builds the per-box lane (module docstring, F1): only the machine-local
    files of the agents this box runs, read from the local disk with no store listing.

    THE SINGLE WALK IS THE CORRECTNESS PROPERTY, not an optimization. The first
    version of this module hashed in `build_manifest` and then re-read every file
    in a separate `build_tarball` walk. On a live fleet the two reads see
    DIFFERENT BYTES: world/aspirations.jsonl, the board channels and the
    changelog are written continuously, and 6740 files take ~10-25s to walk, so
    anything written in that window landed in the archive with a receipt hash
    describing its PREVIOUS content. Measured directly (fresh-eyes probe,
    2026-07-31): manifest recorded 2 bytes / sha 44136fa3..., the archive held
    22 bytes / sha b8ae104c... for the same path, in the same run.

    That silently voided the receipt's whole purpose. `archive-before-delete.md`
    step 4 requires object count, total bytes AND per-object checksums to all
    match, and step 1 calls the enumeration "the integrity baseline" -- a
    manifest that disagrees with its own archive fails both, and fails them in
    the direction that reads as corruption during a restore, exactly when a
    reader most needs to trust it.

    Reading once and tarring the in-memory bytes makes manifest and archive
    consistent BY CONSTRUCTION, so no window exists to get wrong. Peak memory is
    one file plus the compressed stream, not the whole tree.
    """
    buf = io.BytesIO()
    entries = []
    total = 0
    run_here, ml = _agents_run_here(notes), _machine_local_fn()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for root, prefix in _roots():
            if local_only and not (prefix.startswith("agents/") and root.name in run_here):
                continue  # the local lane reads only the agents this box runs
            store = None if local_only else _agent_store(root, prefix, notes)
            inc = include_archives or prefix.startswith("agents/")
            for path, rel in _iter_precious(root, inc, store.store_only() if store else (),
                                            gaps=_gap_list(notes)):
                arc = f"{prefix}/{rel}"
                if _skip_for_lane(root, prefix, arc, path, ml, run_here, local_only, notes):
                    continue
                try:
                    data, source = (store.read(path, rel) if store
                                    else (path.read_bytes(), "local"))
                except OSError as exc:  # reported gap, not a crash or a silent drop
                    entries.append({"path": arc, "error": str(exc)})
                    continue
                if data is None:  # the store lists it and yields no bytes: named, not archived
                    _note_skip(notes, arc, source)
                    continue
                try:
                    mtime = int(path.stat().st_mtime)
                except OSError:  # a file only the store holds has no local mtime
                    mtime = int(time.time())
                entry = {
                    "path": arc,
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
                if source not in ("same", "local"):
                    entry["source"] = source
                entries.append(entry)
                total += len(data)
                info = tarfile.TarInfo(name=arc)
                info.size = len(data)
                info.mtime = mtime
                tar.addfile(info, io.BytesIO(data))
    return entries, total, buf.getvalue()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="enumerate + size the archive, upload nothing")
    ap.add_argument("--print-target", action="store_true",
                    help="resolve and print the [target] line, then exit — no "
                         "enumeration, no hashing (the read-only probe)")
    ap.add_argument("--prefix", default="cold-snapshots",
                    help="key prefix under the env root (default: cold-snapshots)")
    ap.add_argument("--include-archives", action="store_true",
                    help="also archive rolled-off audit tails (~20x the bytes; "
                         "see _ARCHIVE_MARKERS for why they are off by default)")
    ap.add_argument("--local-only", action="store_true",
                    help="archive ONLY the machine-local agent files of the agents this "
                         "box runs, under a per-box key (g-115-16885 F1): no store "
                         "listing, no world/ or meta/")
    ap.add_argument("--output", choices=("text", "json"), default="text")
    args = ap.parse_args()

    stamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")

    # Resolve and PRINT the destination before the first read or request
    # (guard-5551). The bootstrap fills STORAGE_* from .env.local for a bare
    # subprocess exactly as get_backend() would have (), so the
    # decision sees the same env the upload will use. Under pytest it is a
    # no-op by design.
    from storage_backend import _bootstrap_env_defaults
    _bootstrap_env_defaults()
    target = resolve_cold_target(os.environ)
    print(target_line(target), file=sys.stderr)
    if target["mode"] == "refused":
        result = {"stamp": stamp, "target": target, "verdict": target["verdict"],
                  "error": target["reason"], "dry_run": bool(args.dry_run),
                  "files": 0, "unreadable": 0, "source_bytes": 0}
        _emit(result, args.output, [])
        return 2

    if args.print_target:
        # STOP HERE. The [target] line is already on stderr above, resolved by
        # the pure resolve_cold_target() -- no read, no request, no hash. Every
        # caller that only wants to know WHERE the archive would go (a status
        # probe, a provisioning verification) belongs on this path.
        #
        # WHY THIS FLAG EXISTS (, measured by foxtrot on laptop-host):
        # callers used `--dry-run` for exactly that and paid build_manifest()
        # below, whose own comment budgets 10-25s per box. It measured >630s and
        # was still running when killed -- 25-60x over budget, scaling with the
        # working set, so it degrades worst on the boxes holding the most data.
        # `grep -m1` does NOT bound it: command substitution waits for the whole
        # pipeline, and a producer spending ten minutes hashing never writes
        # again, so it never takes the SIGPIPE that would end it.
        # That made `owncloud-endpoint-flip.sh --status` -- advertised as the
        # SAFE READ-ONLY query, and prescribed by  as the way to verify
        # a flip -- unrunnable on a large box, leaving an operator who flips with
        # no working readback.
        #
        # Under --output json a machine caller parses STDOUT, so a success exit over
        # zero bytes was a silent empty (): print the resolved target there.
        # The text arm keeps its stderr-only [target] line, which both callers read.
        if args.output == "json":
            print(json.dumps({"print_target": True, "verdict": "target-resolved",
                              "target": target}, indent=2))
        return 0

    notes = {}  # what the walk could not ask (agent_store_errors); printed and receipted
    if args.dry_run:
        # Enumerate only -- no archive is produced, so there is nothing for the
        # manifest to be consistent WITH and the cheaper hash-only walk is right.
        entries, total = build_manifest(args.include_archives, notes, args.local_only)
        blob = None
    else:
        started = time.monotonic()
        entries, total, blob = build_snapshot(args.include_archives, notes, args.local_only)
        # Phase lines on stderr: a run killed by the tick's time bound prints no
        # JSON, so these are what says which phase it died in ().
        print(f"[cold-snapshot] built {len(entries)} entries, {total} source bytes "
              f"-> {len(blob)} archive bytes in {time.monotonic() - started:.0f}s",
              file=sys.stderr, flush=True)
    ok = [e for e in entries if "error" not in e]
    failed = [e for e in entries if "error" in e]

    result = {
        "stamp": stamp,
        "files": len(ok),
        "unreadable": len(failed),
        "source_bytes": total,
        "dry_run": bool(args.dry_run),
        "target": target,
    }
    box = box_name()
    result["lane"] = "machine-local" if args.local_only else "fleet"
    result["box"] = box
    result["agents_run_here"] = notes.get("agents_run_here", [])
    if notes.get("local_only_not_run_here"):
        result["local_only_not_run_here"] = len(notes["local_only_not_run_here"])
    agent_sources = _agent_source_counts(entries)
    if agent_sources:
        result["agent_sources"] = agent_sources
    if notes.get("agent_store_errors"):
        result["agent_store_errors"] = notes["agent_store_errors"]
    # An agent file archived from a local copy because the store could not be
    # asked is the silent-staleness this walk exists to remove, so it is loud:
    # the verdict below stops reading ok, and the tick files an Investigate.
    skipped = notes.get("store_skipped", [])
    skip_counts = {}
    for s in skipped:
        skip_counts[s["why"]] = skip_counts.get(s["why"], 0) + 1
    if skip_counts:
        result["store_skipped"] = skip_counts
    unlisted = sorted({g["path"] for g in notes.get("unlisted_dirs", [])})
    if unlisted:
        result["unlisted_dirs"] = unlisted
    degraded = (bool(notes.get("agent_store_errors")) or bool(agent_sources.get("local-fallback"))
                or bool(skip_counts.get("store-failed")))
    if degraded:
        print(f"[cold-snapshot] DEGRADED: {len(notes.get('agent_store_errors') or {})} agent "
              f"listing(s) and {agent_sources.get('local-fallback', 0)} agent read(s) failed, "
              f"{skip_counts.get('store-failed', 0)} store-only file(s) could not be read; "
              "a file with a local copy was archived from it, which for an agent this box "
              "does not run can be hours behind the store, and the rest are missing",
              file=sys.stderr, flush=True)

    if args.dry_run:
        result["verdict"] = "dry-run"
        _emit(result, args.output, entries)
        return 0

    result["archive_bytes"] = len(blob)
    result["archive_sha256"] = hashlib.sha256(blob).hexdigest()

    backend = build_cold_backend(target)
    if backend is None:
        # LocalBackend (tests, or a local-only deployment): nothing to protect
        # against a remote retention clock. Say so rather than silently passing.
        result["verdict"] = "skipped-local-backend"
        _emit(result, args.output, entries)
        return 0

    if args.local_only and not ok and not failed:
        # A box that runs no agent, or runs one with no machine-local file: there is
        # nothing to land, and the verdict says so rather than uploading an empty archive.
        result.pop("archive_bytes", None)
        result.pop("archive_sha256", None)
        result["verdict"] = "nothing-to-archive"
        _emit(result, args.output, entries)
        return 0

    if args.local_only:
        # PER BOX: these files exist only on the boxes that write them, so the key names
        # the box and every box that runs an agent lands its own (module docstring, F1).
        base = (f"{backend._customer_prefix()}{backend.env_id}/{args.prefix}/"
                f"{LOCAL_LANE_DIR}/{box}/{stamp}")
        archive_key, receipt_key = f"{base}/{LOCAL_ARCHIVE_NAME}", f"{base}/receipt.json"
    else:
        base = f"{backend._customer_prefix()}{backend.env_id}/{args.prefix}/{stamp}"
        archive_key, receipt_key = f"{base}/world-meta.tar.gz", f"{base}/receipt.json"

    receipt = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "goal": "g-328-44",
        "why": (
            "expire-noncurrent-versions NoncurrentDays=14 is the only recovery "
            "layer for ~1867 store objects that have no .history twin; .history "
            "is in owncloud_sync._EXCLUDE_DIRS and is machine-local, so it does "
            "not survive loss of the box."
        ),
        "retention": (
            "Kept while it is one of the newest COLD_SNAPSHOT_KEEP (default 3) "
            "verified snapshots of its lane, and for good if it is the first verified "
            "snapshot of its calendar month (verified.json marks one; a run without it "
            "never counts). A month with no verified snapshot keeps its newest one that "
            "landed with a warning (degraded.json marks one) for good instead: once a "
            "newer snapshot lands and verifies, "
            "cold-snapshot-tick.py deletes the others (owner rule 2026-12-12, "
            "g-353-13713). No lifecycle rule expires current versions."
        ),
        "archive_key": archive_key,
        "target": target,
        "archive_bytes": len(blob),
        "archive_sha256": result["archive_sha256"],
        "file_count": len(ok),
        "source_bytes": total,
        "unreadable": failed,
        "agent_sources": agent_sources,
        "agent_store_errors": notes.get("agent_store_errors", {}),
        "store_skipped": skipped,
        "unlisted_dirs": unlisted,
        "lane": result["lane"],
        "box": box,
        "agents_run_here": notes.get("agents_run_here", []),
        "local_only_not_run_here": notes.get("local_only_not_run_here", []),
        "restore": [
            "aws s3 cp s3://<bucket>/<archive_key> ./world-meta.tar.gz",
            "tar -tzf world-meta.tar.gz   # inspect BEFORE extracting",
            "Members are ordered agents/, then meta/, then world/: a reader that "
            "stops after its last wanted agent member (tarfile mode r|gz) streams "
            "only the head of the archive. Do not extract all of it to reach one agent.",
            "Extract to a SCRATCH dir and diff against live before copying back.",
        ],
        "do_not_restore_into": (
            "Never extract straight over live WORLD_DIR/META_DIR. Under own-cloud "
            "the local tree is a read-through cache; a bulk overwrite republishes "
            "stale bytes to the store for every file it touches. Restore only the "
            "specific files you intend, through the normal fenced write path."
        ),
        "manifest": entries,
    }
    if args.local_only:
        receipt["why"] = (
            "agent files the sync classes machine-local (the per-agent changelog above "
            "all) never reach the store, and once the loop-written stores leave git "
            "(g-115-16885 step 4) nothing else carries them off the box: this archive is "
            "their off-box copy, taken on the box that WRITES them, for the agents that "
            "box runs."
        )
        receipt["restore"] = [
            "aws s3 cp s3://<bucket>/<archive_key> ./machine-local.tar.gz",
            "tar -tzf machine-local.tar.gz   # inspect BEFORE extracting",
            "Members are agents/<agent>/<path>, for the agents named in `agents_run_here`, "
            "taken on the box named in `box`. Another box's file of the same name is a "
            "different ledger: do not merge them by name.",
            "Extract to a SCRATCH dir and compare with the live file before copying "
            "anything back.",
        ]

    # Managed (multipart) upload: a single PutObject is capped at 5 GiB, and the
    # 2026-11-27 archive was already 4,335,499,967 bytes ().
    backend.s3.put_object(
        Bucket=backend.bucket, Key=archive_key.rsplit("/", 1)[0] + "/" + STARTED_MARKER,
        Body=json.dumps({"created_at": receipt["created_at"]}).encode("utf-8"),
    )
    started = time.monotonic()
    backend.s3.upload_fileobj(io.BytesIO(blob), backend.bucket, archive_key)
    print(f"[cold-snapshot] uploaded {len(blob)} bytes in "
          f"{time.monotonic() - started:.0f}s", file=sys.stderr, flush=True)
    backend.s3.put_object(
        Bucket=backend.bucket, Key=receipt_key,
        Body=json.dumps(receipt, indent=2).encode("utf-8"),
    )

    # Verify against the enumeration (archive-before-delete.md step 4). head,
    # not list: ListBucket is denied to this principal, and a verification that
    # cannot run is worse than one that reports honestly.
    head = backend.s3.head_object(Bucket=backend.bucket, Key=archive_key)
    remote_bytes = head["ContentLength"]
    result["archive_key"] = archive_key
    result["receipt_key"] = receipt_key
    result["remote_bytes"] = remote_bytes
    result["verified"] = remote_bytes == len(blob)
    result["verdict"] = "ok" if result["verified"] else "size-mismatch"
    if degraded and result["verified"]:
        # Landed, but not the snapshot the receipt promises for agent stores. A
        # non-ok verdict is what makes the tick file an Investigate, and decide()
        # does not re-fire on it, so a standing fault costs one finding a day and
        # not a 4.8 GB upload a tick.
        result["verdict"] = "degraded-agent-stores"
    if unlisted and result["verdict"] == "ok":
        # Landed, but a directory could not be listed: the receipt names it, and a
        # non-ok verdict makes the tick file an Investigate that says which to remove.
        result["verdict"] = "degraded-unlisted-dirs"

    if result["verdict"] == "ok":
        backend.s3.put_object(
            Bucket=backend.bucket, Key=archive_key.rsplit("/", 1)[0] + "/" + VERIFIED_MARKER,
            Body=json.dumps({"remote_bytes": remote_bytes}).encode("utf-8"),
        )
    elif result["verified"]:
        backend.s3.put_object(
            Bucket=backend.bucket, Key=archive_key.rsplit("/", 1)[0] + "/" + DEGRADED_MARKER,
            Body=json.dumps({"remote_bytes": remote_bytes,
                             "verdict": result["verdict"]}).encode("utf-8"),
        )
    _emit(result, args.output, entries)
    return 0 if result["verdict"] == "ok" else 1


def _emit(result, fmt, entries):
    if fmt == "json":
        print(json.dumps(result, indent=2))
        return
    if result.get("target"):
        print(target_line(result["target"]))
    print(f"[cold-snapshot] {result['verdict']}: "
          f"{result['files']} files, {result['source_bytes'] / 1024 / 1024:.1f}MB source")
    if result.get("lane") == "machine-local":
        print(f"[cold-snapshot] machine-local lane, box {result.get('box')}, agents run here: "
              + (", ".join(result.get("agents_run_here") or []) or "none"))
    if result.get("local_only_not_run_here"):
        print(f"[cold-snapshot] {result['local_only_not_run_here']} machine-local agent file(s) "
              "of an agent this box does not run left out (frozen copies: the box that runs "
              "the agent archives its own)")
    if result.get("agent_sources"):
        print("[cold-snapshot] agent files by source: "
              + ", ".join(f"{k}={v}" for k, v in sorted(result["agent_sources"].items())))
    if result.get("agent_store_errors"):
        print("[cold-snapshot] WARNING agent store listing failed, local copies "
              "archived instead: " + "; ".join(
                  f"{k}: {v}" for k, v in sorted(result["agent_store_errors"].items())))
    if (result.get("agent_sources") or {}).get("local-fallback"):
        print(f"[cold-snapshot] WARNING {result['agent_sources']['local-fallback']} "
              "agent file(s) could not be read from the store; the local copy was archived")
    if result.get("store_skipped"):
        print("[cold-snapshot] store-listed agent keys not archived: "
              + ", ".join(f"{k}={v}" for k, v in sorted(result["store_skipped"].items())))
        if result["store_skipped"].get("store-failed"):
            print(f"[cold-snapshot] WARNING {result['store_skipped']['store-failed']} store-only "
                  "agent file(s) could not be read from the store and are missing from the archive")
    if result.get("unlisted_dirs"):
        print(f"[cold-snapshot] WARNING {len(result['unlisted_dirs'])} directory(ies) could not be "
              "listed and are missing from the archive: " + "; ".join(result["unlisted_dirs"][:5]))
    if result.get("error"):
        print(f"[cold-snapshot] REFUSED: {result['error']}")
    if result.get("archive_bytes"):
        print(f"[cold-snapshot] archive {result['archive_bytes'] / 1024 / 1024:.1f}MB "
              f"sha256={result.get('archive_sha256', '')[:16]}...")
    if result.get("archive_key"):
        print(f"[cold-snapshot] key={result['archive_key']}")
        print(f"[cold-snapshot] verified={result['verified']} "
              f"(remote {result['remote_bytes']}B == local {result['archive_bytes']}B)")
    if result["unreadable"]:
        print(f"[cold-snapshot] WARNING {result['unreadable']} unreadable file(s) "
              f"EXCLUDED from the archive:")
        for e in entries:
            if "error" in e:
                print(f"    {e['path']}: {e['error']}")


if __name__ == "__main__":
    sys.exit(main())
