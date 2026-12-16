#!/usr/bin/env bash
# backend-cat.sh — S3-authoritative governed-store probe (companion of the
# forged skill probe-governed-store, gap-12).
#
# Reads/lists/probes governed files THROUGH the configured storage backend
# (own-cloud = S3-authoritative via read_authoritative_bytes, a PURE
# to-memory read that never mutates the local mirror; local = plain
# filesystem), replacing the recurring 10-line `python3 -c` incantation
# (source _paths.sh + cd core/scripts + get_backend() ceremony) that gap-12
# recorded across  (write-propagation HEAD probe) and 
# (sharded-store read forensics).
#
# Usage:
#   bash core/scripts/backend-cat.sh cat  <path> [--local]   # store content (--local = mirror as-is)
#   bash core/scripts/backend-cat.sh list <dir>              # one entry name per line
#   bash core/scripts/backend-cat.sh head <path>             # backend, exists, version/ETag, size, local-mirror drift, sync baseline
#   bash core/scripts/backend-cat.sh head <path> --exit-on-drift   # same, but the store-vs-local verdict becomes the EXIT CODE
#
# THE BASELINE LINE (). guard-7421 checks THREE copies after each
# own-cloud write: store, local, and the sync manifest's baseline md5. `head`
# prints the third beside the other two, with a verdict naming which side moved:
# AGREE · BASELINE-DIFFERS (store == local; owncloud-flush.sh re-stamps it) ·
# STORE-AHEAD (local == baseline: the store moved on, nothing of yours is lost) ·
# LOCAL-AHEAD (store == baseline: your write has not landed) · BOTH-DIVERGED.
# The exit code still answers store vs local only, so it reads as before.
#
# Paths: absolute, `world/...` / `meta/...` virtual prefixes (resolved via
# _paths.sh — never relative to cwd; see .claude/rules/path-resolution.md),
# or PROJECT_ROOT-relative for anything else.
#
# Exit codes: 0 ok · 1 not found / probe failed · 2 usage error.
# With --exit-on-drift (head only): 3 DRIFT · 4 INDETERMINATE (see below).
#
# WHY --exit-on-drift EXISTS (). `head` already printed the drift
# verdict, but always exited 0, so the only way for a cadence to gate on it was
# to grep `[match]` out of prose — a hand-written parser over a framework
# script's output, which is the guard-2298 hazard verbatim. Nothing gated, so
# nothing did: the own-cloud tree-node merge REFUSES a same-heading divergence
# by design (guard-4778) and that refusal is SILENT TO THE WRITER, so alpha's
# directive-lane series shard sat wedged ~4 DAYS across FIVE cadence passes with
# five readings live only on one box's disk. One read-back is what found it.
#
# THE INDETERMINATE CASES DO NOT EXIT 0, and that is the whole design. A
# multipart ETag (md5 compare n/a) and a missing local mirror are both "I
# declined to look", not "I looked and it matched" — reporting them as a pass
# would rebuild the exact silence this flag exists to break (guard-1760: a
# checker must not report what it declined to look at as a pass). Callers that
# genuinely want to proceed on indeterminate must say so explicitly by testing
# for 4, which is why it is a DISTINCT code and not folded into 3.
#
# `local` backend exits 0: the file IS the store, so drift is not merely absent,
# it is unrepresentable.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

usage() {
    echo "usage: backend-cat.sh {cat|list|head} <path> [--local] [--exit-on-drift]" >&2
    echo "       --exit-on-drift (head only): 0 match · 3 DRIFT · 4 indeterminate" >&2
    exit 2
}

SUB="${1:-}"
case "$SUB" in cat|list|head) ;; *) usage ;; esac
TARGET="${2:-}"
[ -n "$TARGET" ] || usage
FRESH=1
EXIT_ON_DRIFT=0
for a in "${@:3}"; do
    case "$a" in
        --local) FRESH=0 ;;
        --fresh) FRESH=1 ;;
        --exit-on-drift) EXIT_ON_DRIFT=1 ;;
        *) usage ;;
    esac
done
# Refused rather than ignored: on cat/list the flag would silently do nothing,
# and a caller that believes it is gating on drift while nothing gates is worse
# than a caller told it asked for the wrong thing (guard-3130 class).
if [ "$EXIT_ON_DRIFT" = "1" ] && [ "$SUB" != "head" ]; then
    echo "backend-cat: --exit-on-drift applies to 'head' only (got '$SUB')" >&2
    exit 2
fi

# Values cross into Python via env, never string interpolation (guard-165).
# core/scripts goes on sys.path inside Python (guard-970), not through PYTHONPATH: joined to a caller's value with ":",
# the list broke on Windows, whose separator is ";" (). pwd -W gives Git Bash the form Windows Python reads
# even when path conversion is off.
BC_SUB="$SUB" BC_PATH="$TARGET" BC_FRESH="$FRESH" BC_EXIT_ON_DRIFT="$EXIT_ON_DRIFT" \
BC_ROOT="$PROJECT_ROOT" BC_WORLD="${WORLD_PATH:-}" BC_META="${META_PATH:-}" \
BC_SCRIPTS="$(cd "$SCRIPT_DIR" && { pwd -W 2>/dev/null || pwd; })" \
python3 - <<'PYEOF'
import datetime
import hashlib
import os
import sys
from pathlib import Path

# A Windows interpreter ends every print() with CRLF, which each shell consumer of `list`
# and `head` would then have to strip. Pin LF at the source (, B5); `cat`
# writes raw bytes and is untouched.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(newline="\n")

if os.environ.get("BC_SCRIPTS"):  # unset when a test runs this block with its own PYTHONPATH
    sys.path.insert(0, os.environ["BC_SCRIPTS"])
from storage_backend import get_backend
from _long_path import long_path  # guard-507: local file I/O only, never the key

sub = os.environ["BC_SUB"]
raw = os.environ["BC_PATH"]
fresh = os.environ.get("BC_FRESH", "1") == "1"
root = os.environ["BC_ROOT"]
world = os.environ.get("BC_WORLD") or ""
meta = os.environ.get("BC_META") or ""

# Virtual-prefix resolution: world/ and meta/ are EXTERNAL roots, not
# PROJECT_ROOT-relative (path-resolution.md). Bare relative paths anchor to
# PROJECT_ROOT so cwd never matters.
p = raw.replace("\\", "/")
if p == "world" or p.startswith("world/"):
    if not world:
        sys.exit("backend-cat: path uses world/ prefix but WORLD_PATH is unset")
    resolved = Path(world) / p[6:] if len(p) > 6 else Path(world)
elif p == "meta" or p.startswith("meta/"):
    if not meta:
        sys.exit("backend-cat: path uses meta/ prefix but META_PATH is unset")
    resolved = Path(meta) / p[5:] if len(p) > 5 else Path(meta)
elif os.path.isabs(raw):
    resolved = Path(raw)
else:
    resolved = Path(root) / p

b = get_backend()

_THREE_WAY = {
    "AGREE": "store, local and baseline agree",
    "BASELINE-DIFFERS": "store and local agree but the baseline is stale: run "
                        "owncloud-flush.sh before the next edit, or that edit "
                        "reads both-diverged (guard-7421)",
    "STORE-AHEAD": "local is the last reconciled state and the store moved past "
                   "it: nothing of yours is lost, the next sweep or pull brings it",
    "LOCAL-AHEAD": "the store still holds the last reconciled state: local "
                   "carries a write that has not landed",
    "BOTH-DIVERGED": "local and store both moved since the baseline: a wedge "
                     "(/reconcile-owncloud-conflicts)",
}


def _baseline_leg(st, local_md5, store_eq_local):
    """The sync manifest's baseline for `resolved` and the three-way verdict:
    (line to print, verdict key or None). The manifest is keyed by the
    repo-relative path (world/...), never the absolute one."""
    from owncloud_sync import _content_matches, _load_manifest_strict, _manifest_entry
    rel = b._rel(resolved)
    try:
        base = _manifest_entry(_load_manifest_strict().get(rel))[1]
    except (OSError, ValueError) as e:
        return f"baseline: (sync manifest unreadable: {e.__class__.__name__}: {e})", None
    if not base:
        return f"baseline: (no sync-manifest entry for {rel})", None
    if store_eq_local is None:
        return f"baseline: md5={base} [three-way n/a: store compare indeterminate]", None
    if store_eq_local:
        key = "AGREE" if local_md5 == base else "BASELINE-DIFFERS"
    elif local_md5 == base:
        key = "STORE-AHEAD"
    elif _content_matches(st, base):
        key = "LOCAL-AHEAD"
    else:
        key = "BOTH-DIVERGED"
    return f"baseline: md5={base} [{key} — {_THREE_WAY[key]}]", key


if sub == "cat":
    # Diagnostic reads must be PURE (). read_text(force_fresh=True)
    # routes through _refresh, which (a) downloads S3 INTO the local mirror
    # (rb-3128 read-side clobber) and (b) in the both-diverged no_clobber
    # state returns the LOCAL bytes while claiming freshness.
    # read_authoritative_bytes streams the store object to memory, mutating
    # nothing. --local is likewise a plain mirror read (no cache refresh).
    try:
        if fresh:
            sys.stdout.buffer.write(b.read_authoritative_bytes(resolved))
        else:
            sys.stdout.buffer.write(long_path(resolved).read_bytes())
    except FileNotFoundError:
        where = f"{b.name} store" if fresh else "local mirror"
        sys.exit(f"backend-cat: not found in {where}: {resolved}")
elif sub == "list":
    names = b.list_dir(resolved)
    if not names:
        print(f"backend-cat: empty or absent in {b.name} store: {resolved}",
              file=sys.stderr)
        sys.exit(1)
    for n in names:
        print(n)
elif sub == "head":
    # head's verdict lines carry U+2014. On a strict stdout that cannot encode it
    # (an ASCII or cp932 locale; nothing here sets PYTHONUTF8) a print raised
    # inside the probe and turned a match into rc 4 (), so a strict
    # stream escapes what it cannot carry. head only: list prints names a caller
    # consumes, and an escaped name is a different name, so list still fails
    # loudly. A closed stdout (None) and a lenient handler (UTF-8 mode's
    # surrogateescape) are left as they were.
    if hasattr(sys.stdout, "reconfigure") and sys.stdout.errors == "strict":
        sys.stdout.reconfigure(errors="backslashreplace")
    st = b.stat(resolved)
    print(f"backend:  {b.name}")
    print(f"path:     {resolved}")
    if st is None:
        print("exists:   false")
        sys.exit(1)
    print("exists:   true")
    # version = S3 ETag (content md5 for single-part PUTs) on own-cloud,
    # str(st_mtime_ns) on local.
    print(f"version:  {st.version}")
    print(f"size:     {st.size}")
    if st.mtime_ns:
        mt = datetime.datetime.fromtimestamp(st.mtime_ns / 1e9)
        print(f"mtime:    {mt.isoformat(timespec='seconds')}")
    # Local-mirror drift indicator — the  use case: did the write
    # actually propagate, and does the local mirror match the store?
    # drift_rc: 0 match · 3 DRIFT · 4 indeterminate ("I declined to look").
    # Only consulted under --exit-on-drift; the default stays exit 0 so every
    # existing caller of `head` is byte-for-byte unaffected.
    exit_on_drift = os.environ.get("BC_EXIT_ON_DRIFT", "0") == "1"
    three_way = None
    if b.name == "local":
        print("local:    (local backend — the file IS the store)")
        drift_rc = 0          # drift is unrepresentable here, not merely absent
    else:
        try:
            # long_path: a deep tree node passes Windows MAX_PATH, and the plain
            # spelling raised FileNotFoundError, printing "no local mirror file"
            # for a file that exists (desktop box, 2026-12-06).
            lst = long_path(resolved).stat()
            local_md5 = hashlib.md5(long_path(resolved).read_bytes()).hexdigest()
            etag = st.version.strip('"')
            #  / : a TRANSPORT-ENCODED object (gzip at rest —
            # _owncloud_codec.DEFAULT_ALLOWLIST) carries an ETag over the
            # COMPRESSED bytes, so `local_md5 == etag` cannot hold for ANY
            # content. That made DRIFT structurally unconditional on the
            # fleet's four largest shared stores (aspirations / reasoning-bank
            # / guardrails / pipeline) — a verdict guaranteed by the storage
            # representation rather than by the data, whose printed remedy
            # steers toward a whole-object push over the central queue. The
            # encoded writer records the PLAINTEXT md5 in object metadata and
            # stat() already surfaces it as FileStat.plain_md5, so compare
            # against THAT when present: a genuine divergence still reports
            # rc=3. Same shape as the multipart carve-out below — when no
            # meaningful compare exists we report indeterminate rather than
            # diagnosing a transport fault we never measured.
            #
            # Is the object EXPECTED to be encoded? Same predicate the backend's
            # own write path uses (owncloud_backend.py:1694), imported rather
            # than re-derived so the allowlist stays single-source.
            expect_encoded = False
            try:
                from _owncloud_codec import should_encode as _bc_should_encode
                expect_encoded = bool(
                    _bc_should_encode(b._rel(resolved), getattr(b, "env_id", None)))
            except Exception:
                expect_encoded = False
            plain_md5_meta = getattr(st, "plain_md5", None)
            if plain_md5_meta:
                if local_md5 == plain_md5_meta:
                    verdict = "match (plaintext md5 from object metadata; stored encoded)"
                    drift_rc = 0
                else:
                    verdict = "DRIFT — local mirror differs from store (plaintext md5)"
                    drift_rc = 3
            elif "-" in etag:
                verdict = "multipart ETag — md5 compare n/a"
                drift_rc = 4
            elif expect_encoded:
                # Allowlisted for encoding but no plaintext md5 recorded — a
                # pre- writer. The ETag digests bytes we cannot
                # reconstruct, so there is nothing to compare against.
                verdict = "stored encoded, no plaintext md5 recorded — md5 compare n/a"
                drift_rc = 4
            elif local_md5 == etag:
                verdict = "match"
                drift_rc = 0
            else:
                verdict = "DRIFT — local mirror differs from store"
                drift_rc = 3
            print(f"local:    size={lst.st_size} md5={local_md5} [{verdict}]")
            try:
                line, three_way = _baseline_leg(st, local_md5,
                                                {0: True, 3: False}.get(drift_rc))
            except Exception as e:  # the leg is advisory; never mask the compare above
                line = f"baseline: (lookup failed: {e.__class__.__name__}: {e})"
            print(line)
        except FileNotFoundError:
            print("local:    (no local mirror file)")
            drift_rc = 4
        except Exception as e:  # probe is best-effort; never mask the HEAD
            print(f"local:    (probe failed: {e.__class__.__name__}: {e})")
            drift_rc = 4
    if exit_on_drift and drift_rc:
        if drift_rc == 3 and three_way == "STORE-AHEAD":
            # The baseline proves the direction (): the store moved,
            # this mirror did not. The did-not-land remedy below would push the
            # stale bytes, and its fence passes on the current ETag.
            print(
                "backend-cat: STORE AHEAD OF THE LOCAL MIRROR — not a lost "
                "write. Local equals the sync baseline, so this box's last write "
                "landed and a newer store version followed it; the next sweep "
                "(stale-pull) or owncloud-pull.sh brings it down. Do NOT push the "
                "local bytes: a fenced mirror_put would pass and DESTROY the newer "
                "store version.",
                file=sys.stderr)
        elif drift_rc == 3:
            # Name the remedy at the point of failure. A caller that only ever
            # sees "rc=3" has to go find guard-4778; the wedge this flag exists
            # to catch stayed unfixed for 4 days precisely because nothing said
            # what to do next.
            print(
                "backend-cat: LOCAL MIRROR DIVERGED FROM STORE — your write did "
                "NOT land. On own-cloud this is normally the tree-node merge's "
                "deliberate safe-freeze on a same-heading divergence, not a "
                "transport fault: do NOT file an infra blocker. Remedy "
                "(guard-4778): read the raw store bytes, confirm the only delta "
                "is your intended edit (if the store holds lines the local lacks, "
                "both sides genuinely diverged and a whole-object push would "
                "DESTROY the peer's content), then push via a fenced "
                "mirror_put(path, bytes, expected_version=<etag above>) and "
                "re-verify with this command.",
                file=sys.stderr)
        else:
            print(
                "backend-cat: INDETERMINATE — could not compare local against "
                "store (see the 'local:' line above). This is NOT a match; "
                "nothing was verified.",
                file=sys.stderr)
        sys.exit(drift_rc)
    if exit_on_drift and three_way == "BASELINE-DIFFERS":
        print("backend-cat: store and local agree but the sync baseline is "
              "stale — run owncloud-flush.sh before the next edit of this file, "
              "or that edit reads both-diverged (guard-7421). Exit 0: the mirror "
              "does match the store.", file=sys.stderr)
PYEOF
