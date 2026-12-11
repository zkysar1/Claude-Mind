#!/usr/bin/env python3
"""mirror_drift -- the three-way state of a governed mirror, and the repairs
that are provably lossless, for files the sync sweeps never walk.

THE BLIND SPOT THIS CLOSES (user directive 2026-12-01; g-115-9927, g-115-9276).
The own-cloud sync sweeps walk only the `world` and `meta` roots
(owncloud_sync._BOOTSTRAP_ROOTS). `agents/<name>/` is outside them on purpose
(a per-agent pull would be huge and could resurrect deleted files), so nothing
repairs a file there except its owner's own writes. Those files also have a
second writer the sync layer never sees: git. A fast-forward or a reset puts an
older committed blob on the mirror and leaves the manifest baseline where it
was, and the next read classifies the file BOTH-DIVERGED: local and store both
differ from the baseline. The backend then refuses to overwrite the local file
(no_clobber -- correct, because it cannot tell a stale copy from an unpushed
write), and every reader that goes through the mirror reads old data.

MEASURED (bravo, desktop-host, 2026-12-01): agents/bravo/aspirations.jsonl
held 340,623 B locally against 333,833 B in the store. The local bytes were
byte-identical to a store version retained from 2026-11-30T02:39:37, so the file
was a stale copy, not an edit. The selector warned and kept scoring the stale
snapshot, and mirror-health read "healthy" because it reads only the sweeps'
conflict streaks.

WHAT IS HERE. Everything is fail-open: a diagnostic or a repair attempt must
never stop the loop that calls it (guard-1562), and every failure comes back
as a stated reason, never as silence (guard-5126).

  inspect_file(backend, path)   the three-way verdict for one file, computed
        with the sync's OWN manifest and content-match functions. A monitor
        that re-implements the code path it certifies fails silently while
        reporting green (guard-4327), so nothing here re-derives them.
  heal_stale_copy(backend, path)   a both-diverged file that is a stale copy.
        Two proofs, tried in order. (1) The local bytes equal a retained, older
        store version: the sweep's own lane for that case,
        owncloud_sync._version_identity_adopt (g-115-6827, rb-100146). (2) The
        bytes match no store version, but the file is an agent queue whose
        runner claim another machine holds and the store holds every record of
        it: owncloud_sync._subsumed_queue_adopt (g-306-692), for the third byte
        string git's merge driver writes. Both archive the local bytes, re-stamp
        the baseline under the manifest lock, then take the ordinary pull. They
        never push, so a reader can call this. Any other both-diverged file (a
        real local edit, a denied version listing, a delete marker, a revert)
        is left untouched and the verdict says why.
  scan(backend, paths)   inspect_file over a list, for the health probe.

The five three-way states are the ones `backend-cat.sh head` prints; the table
below must keep agreeing with its _THREE_WAY.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

AGREE = "AGREE"
BASELINE_DIFFERS = "BASELINE-DIFFERS"
STORE_AHEAD = "STORE-AHEAD"
LOCAL_AHEAD = "LOCAL-AHEAD"
BOTH_DIVERGED = "BOTH-DIVERGED"
# Not three-way verdicts: why none could be reached.
NO_LOCAL = "NO-LOCAL"
NO_STORE = "NO-STORE"
NO_BASELINE = "NO-BASELINE"
INDETERMINATE = "INDETERMINATE"

HEALED = "healed"
WOULD_HEAL = "would-heal"
NOT_APPLICABLE = "not-applicable"
ERROR = "error"

# States after a heal in which the file is no longer wedged. A peer write or a
# local write landing mid-repair moves a file to STORE-AHEAD / LOCAL-AHEAD,
# which the ordinary pull and push lanes resolve on their own.
_UNWEDGED = (AGREE, BASELINE_DIFFERS, STORE_AHEAD, LOCAL_AHEAD)


def three_way(local_md5, baseline_md5, store_eq_local, store_at_baseline):
    """The verdict key, by the same rules as backend-cat.sh head."""
    if store_eq_local:
        return AGREE if local_md5 == baseline_md5 else BASELINE_DIFFERS
    if local_md5 == baseline_md5:
        return STORE_AHEAD
    if store_at_baseline:
        return LOCAL_AHEAD
    return BOTH_DIVERGED


def inspect_file(backend, path) -> dict:
    """The three-way state of one governed file. Never raises.

    Returns {path, rel, state, reason, local_md5, baseline_md5, store_version,
    local_mtime}. `state` is a three-way key, or a NO-* / INDETERMINATE key that
    names why no verdict was reached; `reason` says it in words.
    """
    p = Path(str(path))
    out = {"path": str(p), "rel": None, "state": INDETERMINATE, "reason": "",
           "local_md5": None, "baseline_md5": None, "store_version": None,
           "local_mtime": None}
    try:
        import owncloud_sync as osy
        out["rel"] = rel = backend._rel(p)
        try:
            body = p.read_bytes()
            out["local_mtime"] = p.stat().st_mtime
        except FileNotFoundError:
            out.update(state=NO_LOCAL, reason="no local mirror file")
            return out
        out["local_md5"] = local_md5 = hashlib.md5(body).hexdigest()
        st = backend.stat(p)
        if st is None:
            out.update(state=NO_STORE, reason="the store holds no such object")
            return out
        out["store_version"] = st.version
        baseline = osy._manifest_entry(osy._load_manifest_strict().get(rel))[1]
        out["baseline_md5"] = baseline
        if not baseline:
            out.update(state=NO_BASELINE,
                       reason=f"no sync-manifest entry for {rel}")
            return out
        out["state"] = three_way(local_md5, baseline,
                                 osy._content_matches(st, local_md5),
                                 osy._content_matches(st, baseline))
    except Exception as e:  # noqa: BLE001 -- fail-open, and say why
        out.update(state=INDETERMINATE, reason=f"{type(e).__name__}: {e}")
    return out


def heal_stale_copy(backend, path, *, dry_run=False) -> dict:
    """Adopt the store's bytes over a both-diverged mirror that is a stale copy.

    Returns {verdict, reason, state, path, local_md5}. verdict is HEALED,
    WOULD_HEAL (dry_run only), NOT_APPLICABLE (the file is not a provable stale
    copy; nothing was touched) or ERROR (could not decide or did not finish).
    Never raises, and never writes to the store.
    """
    info = inspect_file(backend, path)
    res = {"verdict": NOT_APPLICABLE, "reason": "", "state": info["state"],
           "path": info["path"], "local_md5": info["local_md5"]}
    if info["state"] != BOTH_DIVERGED:
        res["reason"] = (f"the file reads {info['state']}"
                         + (f" ({info['reason']})" if info["reason"] else "")
                         + ", not both-diverged: there is nothing to adopt")
        if info["state"] == INDETERMINATE:
            res["verdict"] = ERROR
        return res
    stats = {}
    lane = "version"
    what = "the local bytes were a retained, older store version"
    try:
        import owncloud_sync as osy
        lane_args = dict(
            local_md5=info["local_md5"], baseline_md5=info["baseline_md5"],
            store_etag=info["store_version"], stats=stats, dry_run=dry_run)
        got = osy._version_identity_adopt(backend, Path(info["path"]), **lane_args)
        # Only the "matches no version" refusal goes on to the second proof: a
        # revert, for one, is a retained version and stays refused.
        if got is osy._ADOPT_NA and str(
                stats.get("last_version_adopt_na_reason")).startswith(
                "local bytes match no retained"):
            lane = "subsumed"
            what = "the store holds every record of the local queue"
            got = osy._subsumed_queue_adopt(backend, Path(info["path"]), **lane_args)
        na = got is osy._ADOPT_NA
    except Exception as e:  # noqa: BLE001
        res.update(verdict=ERROR, reason=f"{type(e).__name__}: {e}")
        return res
    if na:
        res["reason"] = "; ".join(
            r for r in (stats.get("last_version_adopt_na_reason"),
                        stats.get("last_subsumed_adopt_na_reason")) if r
        ) or "the adopt lane does not apply"
        return res
    if dry_run and got is None and stats.get(f"{lane}_adopt_would"):
        res.update(verdict=WOULD_HEAL,
                   reason=f"{what}: the adopt lane would take the store's bytes")
        return res
    if got is None:
        res.update(verdict=ERROR,
                   reason="the adopt lane started and did not finish "
                          f"({lane}_adopt_incomplete); the file is unchanged "
                          "or half-repaired, re-inspect it")
        return res
    after = inspect_file(backend, path)
    if after["state"] in _UNWEDGED:
        res.update(verdict=HEALED, state=after["state"],
                   reason=f"{what}; the store's bytes were adopted and the "
                          f"pre-image archived as {info['local_md5']}.bin under "
                          "mind_api/state/owncloud-adopt-archive")
    else:
        res.update(verdict=ERROR, state=after["state"],
                   reason=f"the adopt lane reported success but the file reads "
                          f"{after['state']} afterwards ({after['reason']})")
    return res


def scan(backend, paths) -> list:
    """inspect_file over `paths`, in order. Never raises."""
    return [inspect_file(backend, p) for p in paths]
