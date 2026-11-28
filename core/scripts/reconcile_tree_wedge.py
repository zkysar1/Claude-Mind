#!/usr/bin/env python3
"""reconcile_tree_wedge: one-command repair of a class-(a) own-cloud wedge ().

A class-(a) path is merge-REGISTERED (every knowledge-tree node). When its union merge
REFUSES, the file stays both-diverged and the /reconcile-owncloud-conflicts two-sweep
fallback is structurally unable to land it (rb-10220). This helper runs the hand
recipe (guard-4778, rb-9443, rb-10220, rb-12984) as one process through
storage_backend.get_backend, never per-step subprocesses:

  1. read local and the authoritative store bytes in-process; prove the store read is
     the object the stat named (md5 == version);
  2. CLASSIFY, in the guard-5535 order (containment first, archaeology only after):
       IN_SYNC        the bytes are equal: nothing to repair
       ADOPT          local is a line-subsequence of the store (a stale cache), or
                      local equals a RETAINED store version (the version-identity
                      proof owncloud_sync already runs: rb-12984). Lossless.
       LOCAL_WINS     the store is a line-subsequence of local AND local is not the
                      stale side (guard-4949). Fenced mirror_put.
       UNION          both sides carry unique lines, or the stale side is suspected,
                      or the pushed bytes would carry duplicate front-matter keys
                      (guard-4401). NEVER auto-resolved: surfaced for hand-union.
  3. with --apply: archive the side being overwritten and read the copy back
     (archive-before-delete), write, read back byte-verified, flush, and confirm the
     path left the conflict-streak map.

Dry-run is the default. Exit: 0 repaired / in sync / dry-run verdict, 2 usage,
3 not applicable (not class (a), or not an own-cloud backend), 4 UNION or other
hand-decision, 5 repair did not verify.

Refuses a class-(b) path: that is /reconcile-owncloud-conflicts's lane.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

EXIT_OK, EXIT_USAGE, EXIT_NOT_APPLICABLE, EXIT_HAND, EXIT_FAILED = 0, 2, 3, 4, 5
_ROUTE = "reconcile-tree-wedge (g-249-50)"


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


# --- pure classification ----------------------------------------------------

def is_subsequence(small: list, big: list) -> bool:
    """True when every line of `small` appears in `big`, in order. Greedy two-pointer: exact for
    subsequence, O(len(big)). `big` equal to `small` plus inserted lines is exactly this relation."""
    j = 0
    for line in small:
        while j < len(big) and big[j] != line:
            j += 1
        if j == len(big):
            return False
        j += 1
    return True


def _front_matter(b: bytes) -> bytes:
    """The bytes between the first two bare '---' lines, or b'' when the file has none."""
    lines = b.split(b"\n")
    if not lines or lines[0].strip() != b"---":
        return b""
    for i in range(1, len(lines)):
        if lines[i].strip() == b"---":
            return b"\n".join(lines[1:i])
    return b""


def front_matter_duplicates(b: bytes) -> list:
    """Top-level front-matter keys that occur more than once (guard-4401): YAML keeps one and
    silently drops the other, so a push carrying a duplicate destroys a provenance entry."""
    seen, dup = {}, set()
    for line in _front_matter(b).decode("utf-8", "replace").split("\n"):
        m = re.match(r"^([A-Za-z_][\w-]*):", line)
        if m:
            seen[m.group(1)] = seen.get(m.group(1), 0) + 1
            if seen[m.group(1)] > 1:
                dup.add(m.group(1))
    return sorted(dup)


def _last_updated(b: bytes):
    m = re.search(r"^last_updated:\s*['\"]?([0-9T:\-\.Z ]+)", _front_matter(b).decode("utf-8", "replace"), re.M)
    return m.group(1).strip() if m else None


def diff_summary(local: bytes, store: bytes) -> dict:
    """Counts of lines only one side carries, and whether those lines sit in the front matter."""
    ll, sl = local.split(b"\n"), store.split(b"\n")
    lset, sset = set(ll), set(sl)
    lo, so = [x for x in ll if x not in sset], [x for x in sl if x not in lset]
    fm = set(_front_matter(local).split(b"\n")) | set(_front_matter(store).split(b"\n"))
    in_fm = all(x in fm for x in lo + so) and bool(lo + so)
    return {"local_only_lines": len(lo), "store_only_lines": len(so),
            "scope": "front-matter" if in_fm else "body"}


def classify_content(local: bytes, store: bytes) -> tuple:
    """(verdict, reason) from the two byte strings alone. Containment only: version identity needs
    the store's version chain and is asked of the sweep's own predicate by classify()."""
    if local == store:
        return "IN_SYNC", "the bytes are equal"
    ll, sl = local.split(b"\n"), store.split(b"\n")
    if is_subsequence(ll, sl):
        return "ADOPT", "local is a line-subsequence of the store: it holds nothing the store lacks"
    if is_subsequence(sl, ll):
        lu, su = _last_updated(local), _last_updated(store)
        if lu is None or su is None:
            return "UNION", ("the store is a line-subsequence of local, but last_updated is missing on "
                             "a side, so which side is stale is unmeasured (guard-4949): hand decision")
        if lu < su:
            return "UNION", (f"the store is a line-subsequence of local, but local last_updated {lu} is "
                             f"OLDER than the store's {su}: local is the suspected stale side "
                             "(guard-4949), so it is refreshed from the store by hand, never pushed")
        dups = front_matter_duplicates(local)
        if dups:
            return "UNION", (f"local carries duplicate front-matter key(s) {dups}: pushing it would "
                             "silently drop one of each (guard-4401): hand decision")
        return "LOCAL_WINS", "the store is a line-subsequence of local and local is not the stale side"
    return "UNION", "both sides carry lines the other lacks: a true union needs a hand decision"


# --- backend-facing ---------------------------------------------------------

def _store_matches_stat(store: bytes, st) -> bool:
    want = (getattr(st, "plain_md5", None) or str(st.version).strip('"'))
    if "-" in want:        # a multipart ETag is not an md5: nothing to compare, say nothing
        return True
    return _md5(store) == want


def _streak_present(full: Path, be) -> bool:
    import owncloud_sync as ocs
    try:
        m = json.loads(ocs._conflict_streaks_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    keys = {str(full)}
    try:
        keys.add(be._rel(full))
    except Exception:  # noqa: BLE001
        pass
    return any(k in keys and isinstance(v, int) and v > 0 for k, v in m.items())


def _default_flush() -> dict:
    from _runtime_bash import bash_cmd
    root = Path(__file__).resolve().parent.parent.parent
    out = {}
    for name in ("owncloud-flush.sh", "mirror-health.sh"):
        r = subprocess.run(bash_cmd(root / "core" / "scripts" / name), cwd=str(root),
                           capture_output=True, text=True, timeout=300)
        out[name] = r.returncode
    return out


def _receipt(blob: Path, row: dict) -> None:
    try:
        with open(blob.parent / "RECEIPT.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError as e:
        print(f"[reconcile-tree-wedge] WARN: receipt not written ({e})", file=sys.stderr)


def classify(be, full: Path) -> dict:
    """Read both sides in-process and classify. Returns the report dict (no write)."""
    import owncloud_sync as ocs
    from owncloud_backend import _coordination_merge_handler
    rep = {"path": str(full), "route": _ROUTE}
    if _coordination_merge_handler(full) is None:
        rep.update(verdict="NOT_CLASS_A", exit=EXIT_NOT_APPLICABLE,
                   reason="no merge handler registered for this path: class (b), use /reconcile-owncloud-conflicts")
        return rep
    local = full.read_bytes()
    st = be.stat(full)
    if st is None:
        rep.update(verdict="NO_STORE_OBJECT", exit=EXIT_HAND, reason="the store holds no object for this path")
        return rep
    store = be.read_authoritative_bytes(full)
    if not _store_matches_stat(store, st):
        rep.update(verdict="STORE_MOVED", exit=EXIT_FAILED,
                   reason="the authoritative read does not match the stat's version: the store moved mid-read")
        return rep
    rep.update(local_md5=_md5(local), store_md5=_md5(store), store_version=str(st.version),
               store_etag=str(st.version), diff=diff_summary(local, store))
    verdict, reason = classify_content(local, store)
    if verdict == "UNION":
        # Containment failed (or the stale side is suspected): ask the sweep's own version-identity
        # predicate before calling it a true union (rb-12984). dry_run=True writes nothing.
        stats: dict = {}
        base = ocs._manifest_entry(ocs._load_manifest().get(be._rel(full)))[1]
        got = ocs._version_identity_adopt(be, full, local_md5=_md5(local), baseline_md5=base,
                                          store_etag=st.version, stats=stats, dry_run=True)
        if stats.get("version_adopt_would"):
            verdict, reason = "ADOPT_VERSION", "local equals a retained store version (rb-12984): lossless adopt"
        elif got is not ocs._ADOPT_NA and got is not None:
            verdict, reason = "IN_SYNC", "local matches the store's latest version"
        else:
            reason += f" | version identity: {stats.get('last_version_adopt_na_reason', 'not applicable')}"
    rep.update(verdict=verdict, reason=reason, local=local, store=store)
    return rep


def repair_one(be, full: Path, *, apply: bool, flush=_default_flush, max_retries: int = 3) -> dict:
    """Classify and, with apply, repair one path. The returned dict is the JSON report."""
    import owncloud_sync as ocs
    from owncloud_backend import ConflictError, _atomic_write_local
    rep = classify(be, full)
    local, store = rep.pop("local", None), rep.pop("store", None)
    v = rep["verdict"]
    if v in ("NOT_CLASS_A", "NO_STORE_OBJECT", "STORE_MOVED"):
        return rep
    if v == "IN_SYNC":
        rep["exit"] = EXIT_OK
        return rep
    if v == "UNION":
        rep["exit"] = EXIT_HAND
        return rep
    rep["applied"] = False
    if not apply:
        rep["exit"] = EXIT_OK
        return rep
    try:
        if v == "ADOPT_VERSION":
            local_md5 = _md5(local)
            base = ocs._manifest_entry(ocs._load_manifest().get(be._rel(full)))[1]
            got = ocs._version_identity_adopt(be, full, local_md5=local_md5, baseline_md5=base,
                                              store_etag=rep["store_etag"], stats={}, dry_run=False)
            done = got is not None and got is not ocs._ADOPT_NA
        elif v == "ADOPT":
            blob = ocs._archive_preimage(local, _md5(local))
            if _md5(full.read_bytes()) != _md5(local):
                rep.update(exit=EXIT_FAILED, reason="local changed since it was classified: nothing written")
                return rep
            _atomic_write_local(full, store)
            done = full.read_bytes() == store
            _receipt(blob, {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "file": str(full), "route": _ROUTE,
                            "verdict": v, "local_md5": _md5(local), "store_md5": _md5(store),
                            "archive": blob.name,
                            "restore": "copy the archive file over the mirror path, then push it through "
                                       "core/scripts/owncloud-push-on-write.sh; never write it into the store directly"})
        else:  # LOCAL_WINS: fenced compare-and-swap, re-classified on every retry
            blob = ocs._archive_preimage(store, _md5(store))
            done = False
            for _ in range(max_retries):
                st = be.stat(full)
                cur = be.read_authoritative_bytes(full)
                loc = full.read_bytes()
                if st is None or not _store_matches_stat(cur, st):
                    continue
                again, why = classify_content(loc, cur)
                if again != "LOCAL_WINS":
                    rep.update(verdict=again, reason=f"re-classified under the fence: {why}",
                               exit=EXIT_HAND if again == "UNION" else EXIT_OK)
                    return rep
                try:
                    be.mirror_put(full, loc, expected_version=st.version, local_is_source=True)
                except ConflictError:
                    continue
                os.utime(full)      # touch before the flush so the sweep sees a fresh local (rb-9281)
                done = _md5(be.read_authoritative_bytes(full)) == _md5(loc)
                break
            _receipt(blob, {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "file": str(full), "route": _ROUTE,
                            "verdict": v, "overwritten_store_md5": _md5(store), "archive": blob.name,
                            "restore": "the store keeps its prior versions; this archive is the overwritten store bytes"})
    except Exception as e:  # noqa: BLE001 — a failed repair reports itself, it never raises into the loop
        rep.update(exit=EXIT_FAILED, reason=f"repair raised {type(e).__name__}: {e}"[:300])
        return rep
    rep["applied"] = bool(done)
    if not done:
        rep.update(exit=EXIT_FAILED, reason=rep["reason"] + " | the read-back did not verify")
        return rep
    rep["flush"] = flush()
    rep["streak_cleared"] = not _streak_present(full, be)
    rep["exit"] = EXIT_OK if rep["streak_cleared"] else EXIT_FAILED
    if not rep["streak_cleared"]:
        rep["reason"] += " | bytes verified, but the path is still in the conflict-streak map after the flush"
    return rep


def _resolve(arg: str) -> Path:
    p = Path(arg)
    if p.is_absolute():
        return p
    import _paths
    rel = arg[len("world/"):] if arg.startswith("world/") else arg
    return Path(_paths.WORLD_DIR) / rel


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--path", help="absolute path, or a path under world/")
    g.add_argument("--from-streaks", action="store_true", help="every path in the conflict-streak map")
    ap.add_argument("--min-streak", type=int, default=3)
    ap.add_argument("--apply", action="store_true", help="repair (default: classify only)")
    a = ap.parse_args(argv)
    from storage_backend import get_backend
    be = get_backend()
    if not hasattr(be, "mirror_put"):
        print(json.dumps({"verdict": "NOT_OWN_CLOUD", "exit": EXIT_NOT_APPLICABLE,
                          "reason": "the active backend has no mirror_put: this repair is own-cloud only"}))
        return EXIT_NOT_APPLICABLE
    if a.path:
        paths = [_resolve(a.path)]
    else:
        import owncloud_sync as ocs
        try:
            m = json.loads(ocs._conflict_streaks_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            m = {}
        paths = [_resolve(k) for k, v in sorted(m.items()) if isinstance(v, int) and v >= a.min_streak]
    worst = EXIT_OK
    for p in paths:
        r = repair_one(be, p, apply=a.apply)
        print(json.dumps(r, sort_keys=True))
        worst = max(worst, r.get("exit", EXIT_OK))
    if not paths:
        print(json.dumps({"verdict": "NOTHING_TO_DO", "exit": EXIT_OK, "reason": "no path selected"}))
    return worst


if __name__ == "__main__":
    sys.exit(main())
