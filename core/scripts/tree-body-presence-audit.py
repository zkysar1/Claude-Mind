#!/usr/bin/env python3
"""tree-body-presence-audit — authoritative-store body-presence auditor for the knowledge tree.

For every ``_tree.yaml`` node carrying a ``file:`` field, compare the ``.md``
body's presence on the LOCAL mirror (``os.path.exists``) against the
AUTHORITATIVE remote store (``backend.stat`` -> ``None`` means the remote
returns not-found). Four buckets:

  synced      local T + remote T   OK — body present both places
  local_only  local T + remote F   NEVER-PUSHED AT-RISK — body only on THIS
                                    box's mirror, never reached the authoritative
                                    store; permanent-loss risk if this box dies.
                                    The holding box CAN re-push (body in hand).
  cache_miss  local F + remote T   harmless read-through cache miss (remote-synced
                                    store; body simply not pulled to this box yet)
  desync      local F + remote F   INDEX-BODY DESYNC — the index entry synced but
                                    the body reached NEITHER this box's mirror NOR
                                    the authoritative store; a registered node with
                                    no retrievable body.

Why this exists: ``tree-read.sh --validate`` checks LOCAL ``os.path.exists`` only,
so it is BLIND to index->remote-absent (both the desync AND the never-pushed-
at-risk classes). This audit is the authoritative-store-aware complement — the
``backend.stat is None`` signal is exactly what a local existence check
structurally cannot produce.

BOTH DIRECTIONS (g-115-3237). The four buckets above walk the INDEX and ask
"where is this node's body?", which cannot see a body that exists with no index
entry naming it. ``_scan_orphans`` adds the mirror direction — walk each LANE and
diff against the index — reported under ``orphans``:

  local_unregistered  .md under the tree that no node's ``file:`` names
  s3_unregistered     .md under the tree S3 prefix that no node names

``.archive/`` hits are counted separately (``*_archived``) instead of reported,
because archive snapshots are deliberately unregistered; counting them as
findings would make this audit fire forever on 3 known-good files. Enumerating
only the direction you happen to think of is the recurring defect this closes —
see rb-5204.

Both orphan diffs run against local ∪ AUTHORITATIVE ``_tree.yaml`` — the mirror's
registry lags the store, and diffing against it alone reports sync-window
phantoms (see ``_remote_registered``). ``orphans.registry_source`` names the
baseline the run actually used.

ACCOUNTING (g-115-8956). The raw diffs cannot answer "is any knowledge lost?",
because they are dominated by files that are unregistered ON PURPOSE (guard-5991:
judge the residual, never the headline). ``orphans.accounting`` puts every
unregistered file on either lane, of any extension, in a bucket by its LOCATION or
RECORDED STATE: ``archive`` (under ``.archive/``), ``receipt``, ``tombstone`` (a
retirement stub), else ``unaccounted``. It also lists ``registered_tombstone``:
index entries whose body is a stub and whose retirement the index does not record
(``valid_to``); recorded ones count as ``retired_key``. Unaccounted files written in the last
``FRESH_HOURS`` are listed again under ``fresh_unaccounted`` — knowledge landing
where retrieval cannot see it right now. ``--orphans-only`` runs just this half.

REACHABILITY (g-115-13179). Location says whether a file is a deliberate archive; it does
not say whether recall can reach it. Measured 2026-10-23, the two disagreed both ways: 48
restored twin bodies under ``.archive/`` were accounted and linked from nowhere, and 113
series cuts that a registered ledger links read unaccounted. ``accounting.unlinked`` lists
every archive, receipt and unaccounted file (stubs excluded; on a box with a store, only
the store's files) that no REGISTERED body reaches by a markdown link or a backticked
``.md`` path resolved from that body's directory, or by its path written out from
``knowledge/tree/``. A link from an unregistered file does not count: retrieval never
serves that file. One kind of unregistered file passes its links on, an archive or receipt that
a registered body already reaches (g-115-15245): a ledger that links the rollup of its older
lines leads a reader to every cut the rollup links, and the reader follows both. An unreached
file and an unaccounted one never vouch for another, and a stub is never listed wherever it
sits, because it holds no knowledge: it names the live node.

Backend scope: performs remote HEADs ONLY on a remote-synced backend. On the
local backend the four-bucket body-presence scan is a no-op (the local mirror IS
authoritative — there is no separate store to compare against), so the tool is
safe to invoke anywhere. The LOCAL orphan direction still runs there: it is an
index-vs-mirror diff needing no remote, and ``s3_unregistered`` reports ``null``
to mark "not probeable" rather than a misleading empty list.

Single-box caveat (rb-4089): local_only=0 on THIS box does NOT clear the fleet.
The never-pushed-at-risk class is visible ONLY from the box holding the body, so
full at-risk coverage requires EACH box to run this audit. The desync class
(absent everywhere) is detectable from any box.

Read-only: performs remote HEADs and local existence checks; never mutates the
mirror or the store.

Exit codes: 0 clean run; 1 error; 3 findings present — only when
``--exit-on-findings``. Findings = desync + at-risk + ``accounting.unaccounted`` +
``accounting.registered_tombstone``; an errored or absent accounting block is a
finding too. Archives, receipts and tombstones are counted, never findings, and
``accounting.unlinked`` is advisory (its ratchet is tree-accounting-ratchet). A
local-backend run can still exit 3: its local-lane accounting is real.
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import WORLD_DIR, assert_world_dir  # noqa: E402
from storage_backend import get_backend  # noqa: E402
from _owncloud_codec import decode_response as _codec_decode_response  # noqa: E402  # 
from _long_path import long_path  # noqa: E402  # guard-507: file I/O only, never a key

# core/scripts/<this>.py -> parents[2] == PROJECT_ROOT (matches _paths' own
# derivation). Used only for the rare non-"world/"-prefixed file field.
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _resolve(file_field, world_dir, project_root):
    p = str(file_field).replace("\\", "/")
    if p.startswith("world/"):
        return Path(world_dir) / p[len("world/"):]
    return Path(project_root) / p


def _is_local_backend(b):
    """True when the backend is the plain local mirror (no separate remote store)."""
    btype = type(b).__name__
    bname = getattr(b, "name", "") or ""
    return btype == "LocalBackend" or (isinstance(bname, str) and bname.lower().startswith("local"))


def _remote_registered(backend, tree_root, world_dir, project_root):
    """Registered paths per the AUTHORITATIVE registry (the S3 ``_tree.yaml``).

    The local mirror's ``_tree.yaml`` lags the store under read-through caching,
    and during that window every body that arrived alongside the newer registry
    looks unregistered. Diffing bodies against a stale LOCAL registry therefore
    manufactures phantom orphans — observed live 2026-07-26: a node registered
    remotely at 06:36:21 reported as an S3 orphan until the mirror caught up at
    06:38:40, a ~2min false-positive window on a single node.

    Returns a ``set`` of resolved paths on success, or a ``str`` carrying the
    failure cause. Callers treat the failure as "no extra knowledge" (keep the
    local registry) rather than "nothing is registered" — the latter would flag
    every body in the tree. Discriminate on ``isinstance(x, set)``, never on
    truthiness: an empty registry is a legitimate empty set.

    Do NOT "simplify" this to ``backend.ensure_local(...)`` + a local read.
    ``ensure_local`` is ``_refresh(force_fresh=False)`` — TTL-gated
    (``OWNCLOUD_CACHE_TTL``, default 30s) — so a stale-but-present mirror is
    NOT re-pulled and the staleness bug returns, just with a shorter window.
    ``backend.refresh()`` does bypass the TTL, but it WRITES the pulled object
    into the local mirror, which would break this tool's read-only contract.
    A direct get_object is the only form that is both always-fresh and
    non-mutating, which is why it is hand-rolled here.
    """
    try:
        key = backend._s3_key(tree_root / "_tree.yaml")
        obj = backend.s3.get_object(Bucket=backend.bucket, Key=key)
        # : decode through the one transport seam (plain passes through).
        remote = yaml.safe_load(_codec_decode_response(obj, key=key).decode("utf-8")) or {}
    except Exception as ex:  # noqa: BLE001 - best-effort; fall back to the local registry
        # Carry the CAUSE. "unreadable" alone cannot distinguish AccessDenied (a
        # real permissions gap needing action — the  scoped-identity
        # class) from a transient timeout (retry) or a corrupt registry.
        return f"{ex.__class__.__name__}: {ex}"
    return {_resolve(n["file"], world_dir, project_root).resolve()
            for n in (remote.get("nodes") or {}).values() if (n or {}).get("file")}


def _is_archive_key(rel):
    """True when a tree-relative POSIX key lies under an `.archive/` directory.

    THE ONE archive policy for both orphan lanes (g-115-4975, outcome 2). It
    previously existed twice, hand-written and in different forms: the local
    lane tested `".archive" not in p.parts` (exact path COMPONENT) and the S3
    lane tested `"/.archive/" not in k` (SUBSTRING). Component-exact is the
    correct one and is what survives here -- a substring test also has to get
    the boundary slashes right at both ends, and gets them wrong for a
    top-level or trailing component.

    Unification was MEASURED before it was applied, per guard-4807 (a shared
    helper can be strictly worse on the second path when two paths assign the
    same structure different meanings). Scenario table over plain / nested /
    `.archive` / mid-path dot-dir / a directory literally named `x.archive`:
    the two filters agreed 5 of 5, so the divergence was in FORM only and is
    not load-bearing. Consumer grep at the same time: 15 references to
    local_unregistered / s3_unregistered / orphan_findings, all of them in
    core/scripts/tests/test_tree_body_presence_audit.py -- no production
    consumer parses these fields.

    The KEY SHAPE is unified alongside it: the local lane now emits
    `.relative_to(tree_root).as_posix()` rather than `str(...)`, so both lanes
    produce forward slashes on every platform. That is not cosmetic -- the
    union fold in main() is only meaningful if both lanes emit the same shape,
    and `str(WindowsPath)` yields backslashes, which silently degraded that
    union to the old double-counting sum on Windows.
    """
    return ".archive" in rel.split("/")


# Accounting buckets come from LOCATION or RECORDED STATE, never from wording. A
# 2026-10-22 negative control found "archived" / "carved" self-descriptions on 27
# REGISTERED nodes (Archive-Before-Delete Protocol among them), so wording cannot
# tell a deliberate archive from a node that lost its index entry.
_TOMBSTONE_KEY = re.compile(
    r"^(?:status:[ \t]*[\"']?retired-tombstone[\"']?|tombstone:[ \t]*true)[ \t]*$", re.M)
_RECEIPT_NAME = re.compile(r"(^|[.\-_])receipt([.\-_]|$)", re.I)
_HEAD_BYTES = 16384
FRESH_HOURS = 48

# How a registered body reaches another tree file (see REACHABILITY): a markdown link
# target, a backticked .md path, or a path written out from knowledge/tree/. The last one
# may end a sentence ("... x.md.") but never runs on into another name ("x.md.bak").
_MD_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_TICKED_MD = re.compile(r"`([^`\n]+?\.md)`")
_TREE_PATH = re.compile(r"knowledge/tree/([^\s`'\"()<>\[\]]+?\.md)(?![\w-]|\.\w)")


def _is_tombstone(head):
    """True when `head` opens with front matter carrying the retirement key that the
    rb-3640 protocol writes. The key must sit IN the front matter: a live node that
    discusses tombstones quotes the marker in its body. Measured 2026-10-22 on the
    live store: this and a substring search over the first 8 KB agree on all 1,416
    stubs, and one REGISTERED node carries the key."""
    if not head or not head.startswith("---"):
        return False
    end = head.find("\n---", 3)
    return end != -1 and bool(_TOMBSTONE_KEY.search(head[3:end]))


def _verified_head(path, rel, listing, backend, limit=_HEAD_BYTES):
    """The first `limit` bytes (all of them when None) of a tree file as the STORE holds
    them, or None.

    The local copy stands in only when the store lists no ETag for it (a file that
    never reached the store, or a listing without ETags) or when the ETag says it is
    the same bytes; otherwise the store is read (guard-5930: the mirror is a cache).
    Measured 2026-10-22: local md5 == store ETag for every node, stub and orphan on
    this tree, so the store read is the rare path. None means "no verified copy",
    which the caller must never treat as accounted (rb-9535: the dangerous error of
    this census is a false clean)."""
    etag = (listing or {}).get(rel, (None, None))[0]
    try:
        data = long_path(path).read_bytes()
    except OSError:
        data = None
    if data is not None and (etag is None or hashlib.md5(data).hexdigest() == etag):
        return data[:limit].decode("utf-8", "replace").replace("\r\n", "\n")
    if etag is None:
        return None
    try:
        key = backend._s3_key(path)
        data = _codec_decode_response(
            backend.s3.get_object(Bucket=backend.bucket, Key=key), key=key)
    except Exception:  # noqa: BLE001 - unreadable reads as unaccounted, never accounted
        return None
    return data[:limit].decode("utf-8", "replace").replace("\r\n", "\n")


def _reached(tree_root, rel, body):
    """The tree-relative paths one body reaches. A link or a backticked path resolves from
    the body's own directory, so a bare basename names only a file beside the body: two
    archives can share a basename, and a basename join reports the wrong one (rb-6923)."""
    base = (tree_root / rel).parent
    out = set()
    for target in _MD_LINK.findall(body) + _TICKED_MD.findall(body):
        target = target.split("#", 1)[0].split("?", 1)[0].strip()
        if not target or "://" in target or target.startswith(("mailto:", "/")):
            continue
        try:
            out.add(Path(os.path.normpath(os.path.join(str(base), target)))
                    .relative_to(tree_root).as_posix())
        except ValueError:
            pass  # a path out of the tree
    out.update(_TREE_PATH.findall(body))
    return out


def _account(tree_root, backend, registered_abs, local_files, listing, retired_abs=()):
    """Bucket every unregistered file on EITHER lane and find registered stubs.

    UNION, never SUM (guard-2625): the lanes see one population from two sides, so
    a file on both is counted once. `local_files` are resolved paths; `listing` maps
    a tree-relative key to (etag, last_modified) for the store lane, or is None when
    there is no store. `_`-prefixed files are the index's own infrastructure.

    A registered body that is a stub is ACCOUNTED as a `retired_key` when its index
    entry records the retirement (`valid_to` set, `retired_abs`): a removed key is
    re-added by the own-cloud index merge, so such keys stay registered on purpose
    (g-358-182). Without `valid_to` the index presents a stub as current knowledge,
    and the file is listed under `registered_tombstone`.

    `unlinked` (see REACHABILITY) lists the archive, receipt and unaccounted files that no
    registered body reaches, counting only the store's files when there is a store: the
    count is MIN-merged across boxes, so it must read the same on each (rb-6062), and a
    machine-local file never reaches the store. A registered body that exists and could
    not be read is counted in `link_scan_unreadable`; one absent everywhere reaches nothing.
    So is an archive or receipt body a registered body reaches that cannot be read: its links
    go on to the files it names, and unseen they would read unlinked.
    """
    def rel_of(p):
        return p.relative_to(tree_root).as_posix()

    def rels(paths):
        out = set()
        for p in paths:
            try:
                out.add(rel_of(p))
            except ValueError:
                pass  # registered outside the tree root
        return out

    registered, retired = rels(registered_abs), rels(retired_abs)
    counts = {"archive": 0, "receipt": 0, "tombstone": 0}
    unaccounted, fresh, kept = [], [], []
    cutoff = datetime.now(timezone.utc) - timedelta(hours=FRESH_HOURS)
    for rel in sorted(({rel_of(p) for p in local_files} | set(listing or {})) - registered):
        name = rel.rsplit("/", 1)[-1]
        if name.startswith("_"):
            continue
        if _is_archive_key(rel):
            counts["archive"] += 1
            kept.append(rel)
            continue
        if _RECEIPT_NAME.search(name):
            counts["receipt"] += 1
            kept.append(rel)
            continue
        path = tree_root / rel
        if _is_tombstone(_verified_head(path, rel, listing, backend)):
            counts["tombstone"] += 1
            continue
        unaccounted.append(rel)
        when = (listing or {}).get(rel, (None, None))[1]
        if when is None and long_path(path).exists():
            when = datetime.fromtimestamp(long_path(path).stat().st_mtime, timezone.utc)
        if when is not None and when >= cutoff:
            fresh.append(rel)
    stubs = [rel for rel in sorted(registered)
             if _is_tombstone(_verified_head(tree_root / rel, rel, listing, backend))]
    registered_tombstone = [rel for rel in stubs if rel not in retired]
    reached, unreadable = set(), 0
    for rel in sorted(registered):
        body = _verified_head(tree_root / rel, rel, listing, backend, limit=None)
        if body is not None:
            reached |= _reached(tree_root, rel, body)
        elif rel in (listing or {}) or long_path(tree_root / rel).exists():
            unreadable += 1  # its links are unknown, so the files it reaches read unlinked
    # An archive or receipt a registered body already reaches passes ITS links on ():
    # a ledger links the rollup that holds its older lines, the rollup links each cut, and a
    # reader follows both. Only a reached file of the store passes links on, so an unreached or
    # unaccounted file cannot vouch for another and a machine-local one cannot make the count
    # differ between boxes (rb-6062). Each file is read once, so a link cycle ends.
    passes_on = {rel for rel in kept if listing is None or rel in listing}
    todo, followed = sorted(reached & passes_on), set()
    while todo:
        rel = todo.pop()
        if rel in followed:
            continue
        followed.add(rel)
        body = _verified_head(tree_root / rel, rel, listing, backend, limit=None)
        if body is None:
            unreadable += 1  # its links are unknown, so the files it reaches read unlinked
            continue
        for hop in _reached(tree_root, rel, body):
            reached.add(hop)
            if hop in passes_on:
                todo.append(hop)
    unlinked = sorted(rel for rel in kept + unaccounted
                      if rel not in reached and (listing is None or rel in listing))
    # A retirement stub holds no knowledge, it names the live node, so it is never unlinked,
    # wherever it sits: one moved under .archive/ is still a stub. A body that cannot be read
    # is not a stub, so it stays listed (None is never accounted, rb-9535).
    kept_set = set(kept)
    unlinked = [rel for rel in unlinked
                if rel not in kept_set
                or not _is_tombstone(_verified_head(tree_root / rel, rel, listing, backend))]
    return {**counts, "retired_key": len(stubs) - len(registered_tombstone),
            "unaccounted": unaccounted, "fresh_unaccounted": fresh,
            "fresh_hours": FRESH_HOURS, "registered_tombstone": registered_tombstone,
            "unlinked": unlinked, "link_scan_unreadable": unreadable}


def _scan_orphans_safe(world_dir, project_root, registered_abs, backend, retired_abs=()):
    """Orphans are ADDITIVE — their failure must never discard the primary result.

    The four-bucket body-presence classification is this tool's purpose and costs
    ~1250 remote HEADs; the orphan direction is a secondary enumeration bolted on
    beside it. Without this guard a transient ``list_objects_v2`` throttle
    propagates out of ``scan()`` and throws away every completed HEAD — verified
    by probe (g-115-3237 fresh-eyes): a backend whose ``stat()`` succeeded but
    whose listing raised ``SlowDown`` lost the entire run.

    Degrades to a recorded ``error`` instead. ``main()`` treats that error as a
    finding, never as a clean zero — a zero computed from a failed input reads
    exactly like a real one (guard-980), and suppression fails CLOSED (guard-487).
    """
    try:
        return _scan_orphans(world_dir, project_root, registered_abs, backend, retired_abs)
    except Exception as ex:  # noqa: BLE001 - additive direction must not fail the run
        return {"error": f"{ex.__class__.__name__}: {ex}"}


def _scan_orphans(world_dir, project_root, registered_abs, backend, retired_abs=()):
    """The MIRROR direction: bodies present on a lane but absent from the index.

    The four-bucket scan above walks the index and asks "where is this node's
    body?" — it is structurally blind to a body that exists with no index entry
    pointing at it. This pass walks each LANE and diffs against the index.

      local_unregistered  .md under the tree that no node's ``file:`` names
      s3_unregistered     .md under the tree S3 prefix that no node names

    ``.archive/`` hits are split into ``*_archived`` counts rather than reported
    as findings: archive snapshots are deliberately unregistered, so counting
    them as orphans makes this audit fire forever on 3 known-good files and
    trains the reader to ignore it.

    Registry baseline is local ∪ AUTHORITATIVE (see ``_remote_registered``), not
    the local mirror alone: under read-through caching the mirror's ``_tree.yaml``
    lags the store, and a body that arrived with the newer registry would be
    reported as an orphan for the length of that window. ``registry_source``
    records which baseline was actually used, so a reader can tell a real finding
    from a degraded run.

    S3 side runs only on a remote-synced backend. ``_s3_key`` requires an
    ABSOLUTE path under a configured root — a relative ``world/...`` Path raises
    ValueError, so every path handed to it here is already resolved.
    """
    tree_root = (Path(world_dir) / "knowledge" / "tree").resolve()
    out = {}

    # Union the AUTHORITATIVE registry in BEFORE either diff. A body is an
    # orphan only when NEITHER registry names it; comparing against one lagging
    # registry reports sync-window phantoms on both lanes.
    if hasattr(backend, "s3"):
        remote_reg = _remote_registered(backend, tree_root, world_dir, project_root)
        if isinstance(remote_reg, set):
            registered_abs = registered_abs | remote_reg
            out["registry_source"] = "local+remote"
        else:
            # A str carries the failure CAUSE; anything else is an unexpected
            # shape. Either way the baseline degrades to the LAGGING local
            # registry, so the reason must reach the reader (see the caller's
            # docstring) — never a bare "unreadable".
            out["registry_source"] = f"local (remote registry unreadable: {remote_reg})"
    else:
        out["registry_source"] = "local"

    # long_path for the is_file() probe only: past 259 chars on Windows a plain probe
    # reads False and the file drops out of this lane (guard-507; 6 nodes on 2026-10-22).
    local_files = {p.resolve() for p in tree_root.rglob("*") if long_path(p).is_file()}
    local_md = {p for p in local_files if p.name.endswith(".md")}
    local_orphans = sorted(local_md - registered_abs)
    _local_keys = [p.relative_to(tree_root).as_posix() for p in local_orphans]
    out["local_unregistered"] = [k for k in _local_keys if not _is_archive_key(k)]
    out["local_unregistered_archived"] = sum(1 for k in _local_keys if _is_archive_key(k))

    if not hasattr(backend, "s3"):
        out["s3_unregistered"] = None  # not probeable without a remote store
        out["s3_unregistered_archived"] = None
        out["accounting"] = _account(tree_root, backend, registered_abs, local_files, None,
                                     retired_abs)
        return out

    prefix = backend._s3_key(tree_root) + "/"
    objs, token = [], None
    while True:
        kw = {"Bucket": backend.bucket, "Prefix": prefix}
        if token:
            kw["ContinuationToken"] = token
        resp = backend.s3.list_objects_v2(**kw)
        objs.extend(resp.get("Contents", []))
        if not resp.get("IsTruncated"):
            break
        token = resp.get("NextContinuationToken")
    keys = [o["Key"] for o in objs]
    listing = {o["Key"][len(prefix):]: ((o.get("ETag") or "").strip('"') or None,
                                        o.get("LastModified"))
               for o in objs}

    reg_keys = set()
    for p in registered_abs:
        try:
            reg_keys.add(backend._s3_key(p))
        except ValueError:
            pass  # registered outside a configured root — not S3-addressable
    s3_orphans = sorted(k for k in keys if k.endswith(".md") and k not in reg_keys)
    _s3_keys = [k[len(prefix):] for k in s3_orphans]
    out["s3_unregistered"] = [k for k in _s3_keys if not _is_archive_key(k)]
    out["s3_unregistered_archived"] = sum(1 for k in _s3_keys if _is_archive_key(k))
    out["accounting"] = _account(tree_root, backend, registered_abs, local_files, listing,
                                 retired_abs)
    return out


def scan(world_dir, project_root, backend=None, quiet=False, orphans_only=False):
    """Audit every file-bearing tree node. Returns a summary dict.

    On a local backend: returns {local_noop: True, ...} without any remote HEAD.
    On a remote-synced backend: returns the 4-way classification with full
    records for the two actionable buckets (local_only, desync).
    """
    b = backend if backend is not None else get_backend()
    bname = getattr(b, "name", "") or type(b).__name__

    tree_path = Path(world_dir) / "knowledge" / "tree" / "_tree.yaml"
    with open(tree_path) as f:
        tree = yaml.safe_load(f) or {}
    nodes = tree.get("nodes", {}) or {}
    registered_abs = {_resolve(n["file"], world_dir, project_root).resolve()
                      for n in nodes.values() if (n or {}).get("file")}
    retired_abs = {_resolve(n["file"], world_dir, project_root).resolve()
                   for n in nodes.values() if (n or {}).get("file") and n.get("valid_to")}

    if _is_local_backend(b):
        # The four-bucket body-presence scan needs a remote to compare against,
        # so it stays a no-op here. The LOCAL orphan direction does not — it is
        # an index-vs-mirror diff that is fully meaningful without any store.
        return {
            "backend": bname,
            "local_noop": True,
            "note": ("local backend — the local mirror IS authoritative; there is "
                     "no separate remote store to audit against. Orphan scan runs "
                     "local-lane only."),
            "orphans": _scan_orphans_safe(world_dir, project_root, registered_abs, b, retired_abs),
        }
    if orphans_only:
        return {"backend": bname, "local_noop": False, "orphans_only": True,
                "orphans": _scan_orphans_safe(world_dir, project_root, registered_abs, b, retired_abs)}

    buckets = {"synced": [], "local_only": [], "cache_miss": [], "desync": [], "probe_error": []}
    no_file = 0
    keys = sorted(nodes.keys())
    for i, key in enumerate(keys):
        node = nodes[key] or {}
        ff = node.get("file")
        if not ff:
            no_file += 1
            continue
        abs_local = _resolve(ff, world_dir, project_root)
        local_present = abs_local.exists()
        try:
            st = b.stat(abs_local)
            remote_present = st is not None
            err = None
        except Exception as ex:  # noqa: BLE001 - probe is best-effort
            remote_present = None
            err = f"{ex.__class__.__name__}: {ex}"
        rec = {"key": key, "file": ff,
               "last_updated": node.get("last_updated"),
               "parent": node.get("parent")}
        if remote_present is None:
            buckets["probe_error"].append({**rec, "err": err})
        elif local_present and remote_present:
            buckets["synced"].append(rec)
        elif local_present and not remote_present:
            buckets["local_only"].append(rec)
        elif (not local_present) and remote_present:
            buckets["cache_miss"].append(rec)
        else:
            buckets["desync"].append(rec)
        if not quiet and (i + 1) % 200 == 0:
            sys.stderr.write(f"...{i + 1}/{len(keys)} scanned\n")
            sys.stderr.flush()

    return {
        "backend": bname,
        "local_noop": False,
        "total_with_file": sum(len(v) for v in buckets.values()),
        "no_file_nodes": no_file,
        "counts": {k: len(v) for k, v in buckets.items()},
        "local_only": buckets["local_only"],   # NEVER-PUSHED AT-RISK (full records)
        "desync": buckets["desync"],            # INDEX-BODY DESYNC (full records)
        "probe_error": buckets["probe_error"],
        "orphans": _scan_orphans_safe(world_dir, project_root, registered_abs, b, retired_abs),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Authoritative-store body-presence audit for the knowledge tree")
    ap.add_argument("--exit-on-findings", action="store_true",
                    help="exit 3 when desync + at-risk + non-archive orphans > 0 "
                         "(for cadence alerting)")
    ap.add_argument("--quiet", action="store_true",
                    help="suppress per-N progress to stderr")
    ap.add_argument("--orphans-only", action="store_true",
                    help="skip the per-node HEAD scan and run only the orphan diff and "
                         "its accounting (seconds instead of minutes)")
    args = ap.parse_args(argv)
    try:
        assert_world_dir("tree-body-presence-audit")
        result = scan(str(WORLD_DIR), str(PROJECT_ROOT), quiet=args.quiet,
                      orphans_only=args.orphans_only)
    except Exception as ex:  # noqa: BLE001
        print(json.dumps({"error": f"{ex.__class__.__name__}: {ex}"}), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    orph = result.get("orphans") or {}
    acct = orph.get("accounting")
    # An ERRORED or ABSENT accounting block must never read as a clean zero: a zero
    # computed from a failed probe is indistinguishable from a real one (guard-980),
    # so suppression fails CLOSED (guard-487) and the error itself is a finding. The
    # lane union happens inside _account, where both sets are in hand (guard-2625).
    orphan_error = bool(orph.get("error")) or not isinstance(acct, dict)
    orphan_findings = 0 if orphan_error else (
        len(acct.get("unaccounted") or []) + len(acct.get("registered_tombstone") or []))
    if result.get("local_noop") or result.get("orphans_only"):
        # Only the orphan direction ran; it is still actionable.
        return 3 if (args.exit_on_findings and (orphan_findings > 0 or orphan_error)) else 0
    findings = (len(result.get("desync", [])) + len(result.get("local_only", []))
                + orphan_findings)
    if args.exit_on_findings and (findings > 0 or orphan_error):
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
