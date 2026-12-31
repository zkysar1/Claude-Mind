#!/usr/bin/env python3
"""Commutative merge handlers for coordination stores under own-cloud.

Purpose
-------
When two machines both hold UNPUSHED local writes to the same coordination
store AND the remote (S3) has also moved — the "both-diverged" state — the
own-cloud backend can neither pull remote over local (rb-2096: that clobbers
the unpushed local write) nor push local over remote (that clobbers the peer's
write). Left unreconciled, the compare-and-swap fence either FREEZES the file
forever (a stale If-Match 412s on every retry) or, post-restart with an empty
fence, SILENTLY CLOBBERS the peer (an unconditional PUT). Both outcomes are
wrong for append-friendly coordination stores where the two machines' writes
should simply COMBINE.

This module supplies the third option: MERGE. ``OwnCloudBackend._put``, on
detecting the both-diverged state for a REGISTERED store, calls that store's
handler with ``(local_outgoing_bytes, remote_bytes)`` and PUTs the merged
result fenced on the remote ETag. See ``owncloud_backend._merge_reconcile_put``.

The commutativity invariant (why the fleet converges)
-----------------------------------------------------
Every handler here MUST be COMMUTATIVE at the record/field level:
``merge(a, b)`` and ``merge(b, a)`` produce BYTE-IDENTICAL output. That is the
whole reason the two machines converge — each computes the merge from its own
(local, remote) vantage, and byte-level commutativity makes both reach the same
result, so the ETag-fenced retry loop TERMINATES instead of ping-ponging (A
lands X, B re-merges to the same X, B's next PUT matches or adopts it). Every
tiebreak here is therefore a function of CONTENT (lexicographic order on
canonical JSON), NEVER of the local-vs-remote ROLE — the role differs per
machine and a role-based tiebreak would diverge. Every ordering that reaches
the output (dict-key order, list order) is explicitly SORTED so the bytes do
not depend on set-iteration / hash-seed nondeterminism.

One output value used to be not a function of the inputs (g-374-665): a
record's FIRST collision re-id stamped ``displaced_at`` from the clock, and two
machines that computed that first re-id apart differed in this one value —
which made iteration-push's post-commit-tree check (g-115-12628) refuse EVERY
retry of a merge holding an id collision (g-378-18641, ZDS omni-2999). The
stamp is now DERIVED FROM THE MERGE'S INPUTS: the displaced record's own
``created`` / ``created_at`` (deterministic content-hash fallback when absent),
so two machines merging the same two commits produce byte-identical trees
directly. Every later merge still keeps one stamp, the earliest for the same
lost id, so a settled copy stays a byte fixpoint.

Byte-exact output
-----------------
Handlers serialize in the SAME on-disk format the store's normal writer uses,
so a merge does not flip the file's style (which would churn the sync manifest
and yield spurious diffs):
  - reasoning-bank.jsonl: ``json.dumps(rec, ensure_ascii=True) + "\\n"`` per
    record (matches mind_api/src/endpoints/store.py::_atomic_write_jsonl).
  - team-state.yaml: ``yaml.dump(..., Dumper=CSafeDumper,
    default_flow_style=False, allow_unicode=True, sort_keys=False)`` (matches
    _fileops.locked_modify_yaml).

Registration is by store BASENAME (see ``merge_handler_for``). Adding a new
coordination store = write a commutative handler + add one line to _HANDLERS.
A rotate or compact entry in core/config/store-hygiene.yaml creates a sink
(<stem>-archive) that is a new store of its own: register it in the same commit,
or name why not in tests/test_store_hygiene_sink_merge_registration.py, which
refuses an entry that does neither.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from typing import Callable, Dict, List, Optional, Tuple

import yaml

# The board segment predicate is defined exactly once, in _board_paths
# (). Importing it here keeps the MERGER's answer to "is this a
# segment, and of what" identical to the reader's and the writer's.
from _board_paths import live_name, segment_parent
# Same one-definition discipline for the retrieval-trace segments ():
# the writer, the readers and this merger all take "is this a segment, and of
# what" from _retrieval_trace. Stdlib-only, so safe at module level like above.
from _retrieval_trace import segment_parent as _retrieval_trace_parent
# An aspiration's DERIVED progress is re-derived with the writer's own body
# (), never a third transcription. _goal_census imports nothing at all,
# so it is safe at module level like the two above.
from _goal_census import derive_progress as _derive_progress
from _goal_census import CENSUS_ID_SET_KEYS as _CENSUS_ID_SET_KEYS
from _goal_census import ORIGIN_SIGNAL_KEY, prune_origin_signal_days
# A member's forget/undo of a hypothesis is an EVENT the pipeline merge orders by its own stamp
# ( u7a). The two field names and the statement fields a forget blanks each come from
# the exposure module, one definition apiece; it is stdlib-only, so safe at module level.
from knowledge_projection import FORGOTTEN_FIELD as _FORGOTTEN_FIELD
from knowledge_projection import RESTORED_FIELD as _RESTORED_FIELD
from knowledge_projection import item_text_fields as _item_text_fields
# The six readings-ledger handler lives in its own module (): see its
# docstring for why it is not defined in this file. Stdlib-only, so safe here.
from _readings_ledger_merge import merge_readings_ledger
# A goal's reopen stamp has one definition, shared with the two goal writers that
# set it (): what counts as a well-formed stamp is decided there, not
# here. Stdlib-only, so safe at module level.
from _reopen_stamp import FIELD as _REOPEN_FIELD
from _reopen_stamp import read as _reopen_stamp
# The goal fields that carry a per-field amendment stamp have one definition, shared with
# every writer that stamps them (). Stdlib-only, so safe at module level.
from _goal_field_stamp import STAMPED_FIELDS as _GOAL_STAMPED_FIELDS
# What a usable category-registry row is, and the form the file holds rows in, are decided by
# the registry's one writer (). Stdlib-only at import, so safe at module level.
from _category_registry import RegistryError as _RegistryError
from _category_registry import in_file_order as _registry_file_order
from _category_registry import names as _registry_names
from _category_registry import rows_of as _registry_rows

# Ring-buffer ceiling for team-state.recent_completions. Kept in sync with
# core/scripts/team-state.py MAX_RECENT_COMPLETIONS (not imported — that module
# pulls in _paths.WORLD_DIR at import, which this pure/side-effect-free helper
# must stay free of so it is safe to lazily import from the backend hot path).
_MAX_RECENT_COMPLETIONS = 50


# --- content-based helpers (symmetric; the basis of every tiebreak) ---------
def _canon(v) -> str:
    """Canonical JSON for a value — a total, machine-independent order used for
    every content tiebreak. sort_keys makes it independent of dict insertion
    order; ensure_ascii makes it independent of encoding."""
    return json.dumps(v, sort_keys=True, ensure_ascii=True, default=str)


def _ts_key(v) -> str:
    """Normalize a timestamp scalar into a lexicographically-comparable key.

    guard-371: PyYAML parses an UNQUOTED timestamp into a ``datetime``, whose
    ``str()`` uses a SPACE separator ("2026-07-28 09:00:00") where the quoted
    form keeps ISO's "T". Space (0x20) sorts BELOW "T" (0x54), so a bare
    ``str()`` compare ranks a NEWER unquoted stamp under ANY older quoted one
    sharing the same date — silently inverting the ordering it exists to
    establish. Quoting is invisible in YAML, so a hand-edit is the likely
    producer of the unquoted form and the amend path is exactly where it lands.

    Accepts str, datetime, date, or None (missing sorts oldest) — which is why
    this normalizes rather than calling ``.isoformat()`` directly as guard-371's
    action_hint suggests: the merge sees BOTH already-ISO strings and parsed
    datetimes in the same field, and only str has no ``.isoformat()``."""
    if v is None:
        return ""
    return str(v).replace(" ", "T")


def _newer(x, y) -> bool:
    """True iff ISO-8601 timestamp ``x`` is STRICTLY newer than ``y``. None
    (missing timestamp) sorts oldest. ISO 8601 local timestamps are fixed-width
    ``YYYY-MM-DDTHH:MM:SS``, so a lexical string compare is a chronological
    compare."""
    if x == y:
        return False
    if x is None:
        return False
    if y is None:
        return True
    return str(x) > str(y)


def _order_by_ts(a: dict, b: dict, field: str):
    """Return (winner, loser) ordered by ``field`` timestamp, breaking an equal
    timestamp with a CONTENT tiebreak: the LEXICOGRAPHICALLY-GREATER canonical
    JSON wins. Symmetric: both machines pick the same winner from the same two
    contents.

    NOT "larger" / "longer" — this said "larger canonical JSON wins" for its
    whole life and that reading is wrong in the direction that costs real time.
    ``_canon(a) >= _canon(b)`` compares STRINGS, so the winner is decided at the
    FIRST DIVERGENT CHARACTER and has no relation to size: measured on the live
    stores, a 63-char document beat a 101-char one (g-115-5294, recorded in
    governed-store-write-classes.md), and a 1953-char node lost to a 1942-char
    one because index 1 of a list diverged on 'c' > 'a' (g-115-5411). The same
    property is what makes ``"9" > "10"`` regress a counter — see
    _GUARD_MONOTONIC_FIELDS below, which states it correctly and shows the
    worked example.

    Two separate agents each burned a full cycle building a replacement sized to
    win before re-reading the code, and two versions of a coupling test set up
    the OPPOSITE of the adverse case they claimed and passed vacuously. Pinned by
    tests/test_order_by_ts_tiebreak_is_lexicographic.py so the loose wording
    cannot come back."""
    ta, tb = (a or {}).get(field), (b or {}).get(field)
    if _newer(ta, tb):
        return a, b
    if _newer(tb, ta):
        return b, a
    return (a, b) if _canon(a) >= _canon(b) else (b, a)


# --- reasoning-bank.jsonl : union by record id ------------------------------
def _parse_jsonl(data: bytes) -> List[dict]:
    out: List[dict] = []
    for line in data.decode("utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def _dump_jsonl(records: List[dict]) -> bytes:
    return ("".join(json.dumps(r, ensure_ascii=True) + "\n"
                    for r in records)).encode("utf-8")


def _commutative_key_order(a: dict, b: dict, out: dict) -> dict:
    """Make a field-merged record's KEY ORDER side-independent when the two
    sides' key sequences diverged (g-115-2341). ``out = dict(a)`` + appended
    b-only keys inherits a's insertion order, so when a and b carry DIFFERENT
    key sequences — one side added a new field, or their on-disk orders already
    differ — merge(a, b) and merge(b, a) emit identical VALUES in different
    ORDER. _dump_jsonl serializes insertion order, so the bytes never settle
    and the fenced-PUT loop ping-pongs (guard-907 byte-commutativity violated
    in this corner; no data loss, pure churn). Diverged records are emitted in
    sorted-key order — side-independent AND self-healing: the next round sees
    identical key sequences on both sides and takes the order-preserving path.
    Records whose key sequences already MATCH keep their on-disk order, so
    untouched records never re-order (no blanket-sort churn — the reason
    _dump_jsonl must NOT pass sort_keys)."""
    if list(a.keys()) == list(b.keys()):
        return out
    return {k: out[k] for k in sorted(out)}


def _merge_counters(a: dict, b: dict) -> dict:
    """Merge two utilization-counter dicts: union keys, MAX on numeric values
    (a counter only grows — max never loses an increment), content tiebreak
    otherwise. Commutative (nested key order canonicalized on divergence —
    these dicts serialize inside their parent record, so their insertion
    order reaches the bytes too)."""
    out = dict(a)
    for k, vb in b.items():
        if k not in out:
            out[k] = vb
        else:
            va = out[k]
            if isinstance(va, (int, float)) and isinstance(vb, (int, float)) \
                    and not isinstance(va, bool) and not isinstance(vb, bool):
                out[k] = max(va, vb)
            elif va != vb:
                out[k] = va if _canon(va) >= _canon(vb) else vb
    return _commutative_key_order(a, b, out)


def _merge_rb_record(a: dict, b: dict) -> dict:
    """Field-merge two records that share BOTH id and ``created`` — i.e. the
    SAME record, edited on both machines. Commutative:
      - status:      a retire is a deliberate, monotonic action -> retired-dominates
      - utilization: per-counter MAX (see _merge_counters)
      - valid_to:    a set retirement bound dominates a null; else newer wins
      - everything else: PER-FIELD ``amended_fields`` recency tier, then the
        deterministic content tiebreak (lexicographically-greater canon — NOT
        larger; see _order_by_ts) when both sides are unstamped or stamped
        identically
      - key order:   canonicalized when the sides' key sequences diverged
        (_commutative_key_order — byte-commutativity on distinct-key adds).

    WHY THE AMENDMENT TIER EXISTS HERE, AND WHY THE EXPOSURE IS WORSE THAN THE
    GUARDRAIL CASE (g-115-3688). The generic tiebreak ``_canon(va) >= _canon(vb)``
    decides by BYTE ORDER, which has no relation to which text is newer — see
    _merge_guard_record for the full 0x22-terminator derivation. What differs is
    WHICH field it reaches. ``_guard_identity`` keys on (created, FULL rule), so a
    guardrail's primary payload is immune: a divergent ``rule`` SPLITS into two
    records rather than losing one, and only the secondary free-text fields were
    exposed. ``_rb_identity`` keys on (created, TITLE), so ``content`` — the
    reasoning bank's PRIMARY payload — is a mutable NON-identity field that flows
    straight into the generic tiebreak. Measured before the fix (in-process probe,
    2026-07-28): merging content='base text' against content='base text and more'
    yielded 'base text' — the amendment was silently reverted.

    PER-FIELD, not a record-level scalar (the g-115-3690 correction). This
    function merges FIELD BY FIELD, so a record-level ordering key would mean
    "the newer WRITE wins EVERY content field" and would deterministically
    discard a concurrent amendment to a different field of the same record.
    ``_field_stamp`` reads the per-field map first and falls back to the retired
    record-level ``amended_at`` scalar as a migration floor; absent both,
    ``_ts_key(None)`` is ``""`` (sorts oldest), so a stamped record beats an
    unstamped legacy copy and two unstamped records keep pre-fix behavior exactly.

    Reasoning-bank records carry NO top-level monotonic counter — every counter
    lives inside ``utilization`` (merged above) — so there is no
    _GUARD_MONOTONIC_FIELDS analogue to place above this tier."""
    out = dict(a)
    for k, vb in b.items():
        if k not in out:
            out[k] = vb
            continue
        va = out[k]
        if va == vb:
            continue
        if k == "status":
            out[k] = "retired" if "retired" in (va, vb) \
                else (va if _canon(va) >= _canon(vb) else vb)
        elif k == "utilization" and isinstance(va, dict) and isinstance(vb, dict):
            out[k] = _merge_counters(va, vb)
        elif k == "valid_to":
            if va is None:
                out[k] = vb
            elif vb is None:
                out[k] = va
            else:
                out[k] = va if _newer(va, vb) or (va == vb) else vb
        elif k == _AMEND_STAMP_FIELD and isinstance(va, dict) and isinstance(vb, dict):
            # The stamp map needs its OWN merge rule, or it falls to the generic
            # tiebreak below and one box's whole map replaces the other's —
            # losing the ordering evidence this tier reads, one level down.
            out[k] = _merge_stamp_map(va, vb)
        elif k == _AMEND_LEGACY_FIELD:
            # Retired record-level scalar: MAX, not byte order. _canon(None) is
            # "null" and _canon("2026-…") opens with '"' (0x22 < 0x6E), so the
            # generic tiebreak would let a NULL beat a real timestamp and erase
            # the floor the migration path reads.
            out[k] = va if _ts_key(va) >= _ts_key(vb) else vb
        else:
            # Amendment recency, PER FIELD — deliberately BELOW
            # status/utilization/valid_to, which carry semantics recency must not
            # override: a retirement on box A must survive a newer unrelated
            # amendment on box B, and a counter must never regress.
            sa, sb = _field_stamp(a, k), _field_stamp(b, k)
            if sa != sb:
                out[k] = va if sa > sb else vb
            else:
                out[k] = va if _canon(va) >= _canon(vb) else vb
    return _commutative_key_order(a, b, out)


def _displacement_stamp(rec: dict) -> str:
    """The moment of a record's FIRST collision re-id (``displaced_at``): derived
    from the record's own creation timestamp (``created`` or ``created_at``),
    which is an INPUT of the merge, not the wall clock (g-378-18641). This makes
    two machines that merge the same two commits produce BYTE-IDENTICAL output on
    the first collision — no convergence loop needed, and iteration-push's
    post-commit-tree check can pass for such a merge.

    Fallback when the record carries no creation field: a deterministic content
    hash (the record's canonical JSON, truncated), still an input-derived value.
    Naive UTC ``YYYY-MM-DDTHH:MM:SS`` form is preserved for the creation path.

    Neither value is the moment of the move, so displaced-id-audit does not date
    a citation by it: a stamp at the pair's lower bound, or one that is no
    calendar time, splits on the lower bound alone (_hinge)."""
    for field in ("created", "created_at"):
        val = rec.get(field)
        if isinstance(val, str) and val:
            return val
    # Fallback: deterministic content hash of the record's canonical form.
    canon = _canon(rec)
    digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:19]
    # Format as naive UTC: YYYY-MM-DDTHH:MM:SS from the hex digest (deterministic).
    return f"{int(digest[:4], 16) % 10000:04d}-{(int(digest[4:8], 16) % 100):02d}-{(int(digest[8:12], 16) % 100):02d}T{(int(digest[12:14], 16) % 100):02d}:{(int(digest[14:16], 16) % 100):02d}:{(int(digest[16:19], 16) % 100):02d}"


def _displaced_at_for(home, a: dict, b: dict) -> Optional[str]:
    """The ``displaced_at`` that goes with ``home``, the ``displaced_from`` the
    field-merge kept: the earliest stamp among the copies that lost that same id
    (first moment wins), else None. A copy that lost a different id stamped a
    different event, so its moment is not borrowed. Symmetric in (a, b)."""
    stamps = [r["displaced_at"] for r in (a, b)
              if r.get("displaced_from") == home
              and isinstance(r.get("displaced_at"), str)]
    return min(stamps) if stamps else None


def _merge_id_keyed_jsonl(local: bytes, remote: bytes, *, id_prefix: str,
                          identity_fn, record_merge_fn, id_format) -> bytes:
    """Union two JSONL blobs whose records carry a sequential ``<id_prefix>N`` id
    allocated under a cross-machine lock (reasoning-bank.jsonl, guardrails.jsonl —
    both share this shape). Generic over the id prefix, the stable-identity
    function, the same-record field-merge, and the fresh-id formatter, so a new
    id-keyed coordination store is one thin wrapper + one registry line.

    - a record on ONE side only        -> kept
    - the SAME logical record on both   -> field-merged via ``record_merge_fn``,
      settled at the SMALLEST id it was ever seen under
    - two DISTINCT records that collide on an id (concurrent allocation under a
      cross-machine lock stale-break) -> the earlier-``created`` keeps the id,
      each other is re-assigned the next free ``id_format(N)`` (zero data loss)

    Keying on a STABLE identity (``identity_fn`` — e.g. created+title, created+rule)
    rather than the volatile id is what makes the collision path CONVERGE across
    the multi-round cross-machine fenced-PUT loop: a record one machine re-id'd is
    recognized by the peer as the same record when it returns under its old id, so
    it is NOT re-duplicated each round. ``id_format(N)`` MUST reproduce the store's
    on-disk id byte-for-byte for every N a kept record can settle on (rb: unpadded
    ``rb-N``; guard: 3-pad ``guard-{N:03d}``) — otherwise the re-stamp churns ids
    and the merge never byte-converges. Output is sorted by numeric id for the
    byte-identical result the fenced PUT / commutativity relies on.
    """
    def _int_id(rec_or_id):
        rid = rec_or_id.get("id") if isinstance(rec_or_id, dict) else rec_or_id
        if isinstance(rid, str) and rid.startswith(id_prefix):
            tail = rid[len(id_prefix):]
            if tail.isdigit():
                return int(tail)
        return None

    combined = _parse_jsonl(local) + _parse_jsonl(remote)

    # 1. Collapse by stable identity; field-merge same-identity copies and record
    #    EVERY id each logical record was seen under (its old id + any re-id'd one).
    groups: Dict[tuple, dict] = {}   # identity -> {"rec": merged, "ids": set}
    order: List[tuple] = []          # first-seen identity order (determinism)
    for rec in combined:
        ident = identity_fn(rec)
        g = groups.get(ident)
        if g is None:
            groups[ident] = {"rec": dict(rec), "ids": {rec.get("id")}}
            order.append(ident)
        else:
            prev = g["rec"]
            merged = record_merge_fn(prev, rec)
            # Displacement tombstone is STICKY through the field-merge
            # (, mirrors _merge_goal): the per-store merge fn's LWW
            # base may be the stale pre-displacement copy lacking the field.
            # Union symmetrically (both-set -> lexicographic min) and
            # re-canonicalize key order when the field had to be re-added —
            # the per-store fn already emitted sorted keys for diverged sides
            # (_commutative_key_order), and an append would break that.
            da, db = prev.get("displaced_from"), rec.get("displaced_from")
            tomb = (min(da, db) if isinstance(da, str) and isinstance(db, str)
                    else da if isinstance(da, str) else db)
            if isinstance(tomb, str) and merged.get("displaced_from") != tomb:
                merged = dict(merged)
                merged["displaced_from"] = tomb
                merged = {k: merged[k] for k in sorted(merged)}
            # Its moment travels with it (), re-canonicalized the same
            # way; a stamp the record merge took from the other history goes.
            if isinstance(tomb, str):
                at = _displaced_at_for(tomb, prev, rec)
                if merged.get("displaced_at") != at:
                    merged = dict(merged)
                    merged.pop("displaced_at", None)
                    if at is not None:
                        merged["displaced_at"] = at
                    merged = {k: merged[k] for k in sorted(merged)}
            g["rec"] = merged
            g["ids"].add(rec.get("id"))

    # 2. Each logical record's preferred id = the SMALLEST numeric id it was seen
    #    under (a re-id'd record settles back to its lowest id; deterministic) —
    #    UNLESS the record carries a displacement tombstone (, mirrors
    #    _merge_goals): then its LATEST settled displacement slot is preferred,
    #    so a stale replica replaying the pre-collision copy cannot drag it back
    #    into the contested bucket and re-displace it to a pair-dependent id.
    #    Pure function of merged group content -> commutative (guard-907).
    by_pref: Dict[object, List[dict]] = {}
    for ident in order:
        g = groups[ident]
        nums = [i for i in (_int_id(x) for x in g["ids"]) if i is not None]
        home = _int_id(g["rec"].get("displaced_from")) if isinstance(
            g["rec"].get("displaced_from"), str) else None
        non_home = [n for n in nums if n != home]
        if home is not None and non_home:
            pref = max(non_home)
        else:
            pref = min(nums) if nums else None
        by_pref.setdefault(pref, []).append(g["rec"])

    # 3. Assign final ids. Where two DISTINCT records prefer the same id (a true
    #    concurrent-allocation collision), the earlier-``created`` keeps it and
    #    the rest are displaced to fresh ids. Symmetric => both machines converge.
    keepers: List[tuple] = []   # (final_int_id, rec)
    displaced: List[dict] = []
    for pid in by_pref:
        recs = by_pref[pid]
        if pid is None:
            displaced.extend(recs)
            continue
        recs.sort(key=lambda r: (str(r.get("created") or ""), _canon(r)))
        kept = dict(recs[0])
        kept["id"] = id_format(pid)
        keepers.append((pid, kept))
        displaced.extend(recs[1:])

    taken = {pid for pid, _ in keepers}
    displaced.sort(key=lambda r: (str(r.get("created") or ""), _canon(r)))
    next_free = (max(taken) + 1) if taken else 1
    for rec in displaced:
        while next_free in taken:
            next_free += 1
        rec = dict(rec)
        # Displacement tombstone (, mirrors _merge_goals): record the
        # contested id this record LOST, once (first home wins on chained
        # displacement), and emit sorted-key at the moment the record gains the
        # key — so a later re-merge against a stale tombstone-less copy
        # canonicalizes to exactly these bytes (fixpoint) instead of leaving
        # stamped-append order the replay's sort can never reproduce.
        # The same first loss records its moment, displaced_at (). A
        # record already tombstoned keeps the moment it has, even none: no
        # backfill of older displacements.
        if not rec.get("displaced_from") and isinstance(rec.get("id"), str) \
                and rec.get("id"):
            rec["displaced_from"] = rec.get("id")
            rec["displaced_at"] = _displacement_stamp(rec)
            rec["id"] = id_format(next_free)
            rec = {k: rec[k] for k in sorted(rec)}
        else:
            # id-less fragment (pid=None lane) or already-tombstoned: no new
            # key gained -> keep on-disk key order (no blanket-sort churn).
            rec["id"] = id_format(next_free)
        keepers.append((next_free, rec))
        taken.add(next_free)
        next_free += 1

    keepers.sort(key=lambda t: t[0])
    return _dump_jsonl([rec for _, rec in keepers])


def _rb_identity(rec: dict):
    """Stable cross-machine identity of a reasoning-bank record: (created, title).
    Both are set at allocation and stable under later edits (utilization
    increments, status retire), so a record keeps this identity even after being
    RE-ID'd on a peer machine. That is what lets the merge recognize a re-id'd
    copy — returning under its OLD id on the other machine — as the SAME logical
    record instead of duplicating it every round. `created` is script-owned
    (second precision) and `title` is the human-authored summary; two DISTINCT
    records sharing BOTH is implausible, so keying on identity (not the volatile
    id) never false-splits and never false-merges in practice."""
    return (str(rec.get("created") or ""), str(rec.get("title") or ""))


def merge_reasoning_bank(local: bytes, remote: bytes) -> bytes:
    """Union two reasoning-bank.jsonl blobs, keyed by STABLE content-identity
    (created + title), NOT by the volatile ``id`` — see ``_merge_id_keyed_jsonl``
    for the union / collision-reid / convergence algorithm. Same-record edits
    reconcile via ``_merge_rb_record`` (retired-dominates status, MAX utilization
    counters). ``rb-N`` is unpadded, so a re-id'd record settles at the next free
    ``rb-N`` (zero data loss). Convergence regression pinned by
    test_rb_multiround_collision_converges.
    """
    return _merge_id_keyed_jsonl(
        local, remote, id_prefix="rb-", identity_fn=_rb_identity,
        record_merge_fn=_merge_rb_record, id_format=lambda n: f"rb-{n}")


# --- guardrails.jsonl : union by record id (same id-keyed shape as rb) -------
def _guard_identity(rec: dict):
    """Stable cross-machine identity of a guardrail record: (created, rule).
    ``created`` is script-owned at allocation; ``rule`` is the human-authored
    imperative text — both stable under later edits (utilization increments,
    status retire, valid_to set). Two DISTINCT guardrails sharing BOTH is
    implausible, so keying on identity (not the volatile ``guard-N`` id) never
    false-splits and recognizes a re-id'd copy as the SAME logical record — the
    property ``_merge_id_keyed_jsonl`` needs to CONVERGE. Mirrors _rb_identity."""
    return (str(rec.get("created") or ""), str(rec.get("rule") or ""))


# Top-level MONOTONIC counters on a guardrail (they only grow, so MAX never loses
# an increment). Unlike reasoning-bank — whose counters ALL live inside the
# ``utilization`` dict (merged by _merge_counters) — a guardrail also carries
# ``times_triggered`` at the TOP level; a bare content tiebreak on it would pick
# the lexically-larger canonical JSON ("9" > "10"), REGRESSING the count.
_GUARD_MONOTONIC_FIELDS = ("times_triggered",)

# Per-field amendment stamps, {<field-name>: <iso-timestamp>}, written by the
# daemon's /v1/store/set-field via StoreSpec.amend_stamp_field ().
_AMEND_STAMP_FIELD = "amended_fields"
# The RETIRED record-level scalar it replaced (). Live only on records
# written between commit d30d21bd and ; read as a per-field floor.
_AMEND_LEGACY_FIELD = "amended_at"


def _merge_stamp_map(a: dict, b: dict) -> dict:
    """Union two per-field stamp maps, keeping the LATER timestamp per key.

    Union (not pick-one) because each box only stamps the fields IT wrote: box A
    amending ``trigger_condition`` and box B amending ``action_hint`` produce maps
    with disjoint keys, and both stamps are true. Per-key MAX resolves the case
    where both boxes wrote the same field. Commutative and idempotent.

    KEYS ARE SORTED ON THE WAY OUT, and that is load-bearing (g-115-5287). The
    union is ``dict(a)`` then b's new keys appended, so the disjoint-key case
    above — the case this docstring already describes as the REASON to union —
    yields insertion order ``[trigger_condition, action_hint]`` from one arg
    order and ``[action_hint, trigger_condition]`` from the other. The CONTENT
    is identical either way, which is why this read as commutative for so long;
    but this map is a nested VALUE inside a record and ``_dump_jsonl`` calls
    ``json.dumps`` WITHOUT ``sort_keys``, so the insertion order reaches the
    output BYTES. Measured on the live handlers: ``merge_guardrails(a, b) !=
    merge_guardrails(b, a)`` for one guardrail whose two copies each carried a
    different amended field — guard-907's exact ETag-fenced-PUT ping-pong
    precondition, on three of the busiest cross-box stores (this helper is
    called by _merge_rb_record, _merge_guard_record and _merge_sig_record).
    The registry-wide commutativity property test missed it because its
    divergence case puts distinct keys at the TOP level of a record, never
    inside a nested map. Pinned by
    tests/test_merge_record_side_only_key_preservation.py."""
    out = dict(a)
    for k, vb in b.items():
        va = out.get(k)
        out[k] = vb if va is None or _ts_key(vb) > _ts_key(va) else va
    return {k: out[k] for k in sorted(out)}


def _field_stamp(rec: dict, field: str) -> str:
    """Comparable amendment stamp for ONE field of ONE record.

    Resolution order, and why: the per-field map is the truth when it carries the
    field. Otherwise fall back to the retired record-level scalar — the MIGRATION
    path (g-115-3690 step 5). A record written between d30d21bd and this fix has
    a real scalar and no map; reading the scalar as a floor for every field keeps
    those records ordering exactly as they did, instead of silently dropping to
    unstamped and regressing them to the byte-order tiebreak. Absent both,
    ``_ts_key(None)`` is ``""`` — sorts oldest, so a stamped record beats an
    unstamped one and two unstamped records fall through unchanged."""
    m = rec.get(_AMEND_STAMP_FIELD)
    if isinstance(m, dict):
        v = m.get(field)
        if v is not None:
            return _ts_key(v)
    return _ts_key(rec.get(_AMEND_LEGACY_FIELD))


def _merge_guard_record(a: dict, b: dict) -> dict:
    """Field-merge two guardrail records sharing identity (created + rule) — the
    SAME guardrail edited on both machines. Commutative. Same rules as
    _merge_rb_record (status retired-dominates, utilization per-counter MAX,
    valid_to set-dominates-else-newer, everything else content tiebreak) PLUS
    top-level ``times_triggered`` MAX (a monotonic trigger counter reasoning-bank
    records do not carry) PLUS a PER-FIELD ``amended_fields`` recency tier on the
    generic content fields (guard-1703, redesigned g-115-3690).

    WHY THE AMENDMENT TIER EXISTS (g-115-3662 item 2). The generic tiebreak
    ``_canon(va) >= _canon(vb)`` decides by BYTE ORDER, which has no relation to
    which text is newer. Canonical JSON closes a string with ``"`` (0x22); an
    appended clause continues with whatever character follows the shared prefix.
    So an amendment that appends after a SPACE (0x20 < 0x22) LOSES to the text it
    extends, while one appending a comma or hyphen (0x2C / 0x2D > 0x22) wins —
    the outcome turns on the first character of the addition, which no author
    controls deliberately. Same defect class as guard-371 (space-vs-"T").

    Scope, measured rather than assumed (probe, 2026-07-28): this tier does NOT
    protect ``rule``. ``_guard_identity`` keys on (created, FULL rule), so two
    records whose rule text differs are DIFFERENT identities and never reach this
    function — a divergent rule SPLITS into two records instead of losing one.
    The fields actually exposed are the amendable free-text ones:
    ``trigger_condition``, ``action_hint``, ``source``.

    Deliberately NOT a length/superset rule. Append and truncate produce the same
    strict-prefix relation in opposite directions, so "prefer longer" would fix
    the append case and silently BREAK legitimate truncation (measured: the
    current tiebreak resolves truncation correctly). Only an explicit ordering
    key can tell the two apart — hence a timestamp.

    WHY THE STAMP IS PER-FIELD, not record-level (g-115-3690 — a REFINEMENT of
    g-115-3662, which shipped the scalar form). This function merges FIELD BY
    FIELD. A record-level ordering key applied inside a per-field merge silently
    changes meaning from "keep the newer TEXT" to "the newer WRITE wins EVERY
    content field", so a concurrent amendment to a DIFFERENT field of the same
    guardrail is deterministically discarded. Measured: box A amends
    ``trigger_condition`` at T1, box B amends only ``action_hint`` at T2 and still
    carries A's old trigger_condition — under the scalar, B won every field and
    A's amendment was lost. guard-1153 names the correct shape directly: LWW on a
    timestamp written BY THE SAME MUTATION that writes the field; a record-level
    stamp is that guard's "UNCORRELATED timestamp" failure mode.

    The scalar was modeled on the same-file ``_merge_forged_skill``, which is a
    WHOLE-RECORD-wins merge (``return a if aa > ab else b``) where a record-level
    stamp is exactly right. That precedent was sound for its own structure and is
    NOT transplantable field-wise — the transferable lesson is to re-derive a
    merge tier against the target handler's MERGE GRANULARITY.

    Degrades gracefully in three layers: an absent per-field key falls back to the
    retired record-level ``amended_at`` scalar (the migration floor, so records
    written between d30d21bd and this fix keep their ordering); absent both,
    ``_ts_key(None)`` is ``""``, which sorts oldest, so a stamped record beats an
    unstamped legacy copy and two unstamped records fall through to the
    pre-existing byte-order behavior unchanged. WRITER: the daemon's
    ``/v1/store/set-field`` stamps ONLY the field it wrote, via the spec's
    ``amend_stamp_field`` — per rb-5493 a merge-tier ordering field without a
    writer is a reader with no writer."""
    out = dict(a)
    for k, vb in b.items():
        if k not in out:
            out[k] = vb
            continue
        va = out[k]
        if va == vb:
            continue
        if k == "status":
            out[k] = "retired" if "retired" in (va, vb) \
                else (va if _canon(va) >= _canon(vb) else vb)
        elif k == "utilization" and isinstance(va, dict) and isinstance(vb, dict):
            out[k] = _merge_counters(va, vb)
        elif k == "valid_to":
            if va is None:
                out[k] = vb
            elif vb is None:
                out[k] = va
            else:
                out[k] = va if _newer(va, vb) or (va == vb) else vb
        elif k in _GUARD_MONOTONIC_FIELDS \
                and isinstance(va, (int, float)) and isinstance(vb, (int, float)) \
                and not isinstance(va, bool) and not isinstance(vb, bool):
            out[k] = max(va, vb)
        elif k == _AMEND_STAMP_FIELD and isinstance(va, dict) and isinstance(vb, dict):
            # The stamp map needs its OWN merge rule. Without one it would fall to
            # the generic byte-order tiebreak below and one box's whole map would
            # replace the other's — losing the very ordering evidence this tier
            # reads, one level down (guard-1153: every field in a record merge
            # gets explicit semantics, never the opaque default).
            out[k] = _merge_stamp_map(va, vb)
        elif k == _AMEND_LEGACY_FIELD:
            # Retired record-level scalar: MAX, not byte order. _canon(None) is
            # "null" and _canon("2026-…") starts with '"' (0x22 < 0x6E), so the
            # generic tiebreak would let a NULL beat a real timestamp and erase
            # the floor the migration path reads.
            out[k] = va if _ts_key(va) >= _ts_key(vb) else vb
        else:
            # Amendment recency, PER FIELD — this branch sits BELOW
            # status/utilization/valid_to/monotonic on purpose. Those four carry
            # semantics recency must not override: a retirement on box A must
            # survive a newer unrelated amendment on box B, and a counter must
            # never regress to the newer record's lower value.
            sa, sb = _field_stamp(a, k), _field_stamp(b, k)
            if sa != sb:
                out[k] = va if sa > sb else vb
            else:
                # Both unstamped (or stamped identically) — fall through to the
                # pre-existing content tiebreak unchanged.
                out[k] = va if _canon(va) >= _canon(vb) else vb
    return _commutative_key_order(a, b, out)


def merge_guardrails(local: bytes, remote: bytes) -> bytes:
    """Union two guardrails.jsonl blobs, keyed by STABLE content-identity
    (created + rule), NOT the volatile ``guard-N`` id — see ``_merge_id_keyed_jsonl``
    for the union / collision-reid / convergence algorithm. Same-record edits
    reconcile via ``_merge_guard_record`` (retired-dominates status, MAX
    utilization counters + times_triggered). ``guard-N`` is lock-allocated exactly
    like ``rb-N``, so the same concurrent-allocation collision re-id (zero data
    loss) applies; its on-disk id is 3-pad (``guard-001``), so id_format 3-pads —
    which reproduces every existing id AND matches all future daemon mints
    (n>=913 is always >=3 digits, where pad-0 == pad-3).

    Cures the both-diverged write-freeze on guardrails.jsonl — the 2nd hot
    multi-writer store verified frozen (62 CONFLICT-skips in spawn.log; delta
    2026-07-03 08:42), after aspirations.jsonl (74d227cd). g-001-309.
    """
    return _merge_id_keyed_jsonl(
        local, remote, id_prefix="guard-", identity_fn=_guard_identity,
        record_merge_fn=_merge_guard_record, id_format=lambda n: f"guard-{n:03d}")


# --- <kind>-utilization.jsonl : the counter SIDECARS ( item 4) -------
def merge_utilization_counters(local: bytes, remote: bytes) -> bytes:
    """Union two counter-sidecar blobs (``reasoning-bank-utilization.jsonl`` /
    ``guardrails-utilization.jsonl``), keyed by the record ``id``, merging the
    ``utilization`` dict with ``_merge_counters`` (union keys, MAX per counter).

    REGISTERED RATHER THAN LEFT FENCE-ONLY, per the item-4 prerequisite: these
    basenames are governed-store write-class (b) until a handler exists, and for
    class (b) the fence is the WHOLE defense — a stale If-Match is a permanent
    per-object wedge with nothing reconciling below the write
    (``core/config/conventions/governed-store-write-classes.md``). Measured
    before this landed: ``merge_handler_for`` returned None for both names while
    the date SEGMENTS beside them were already class (a).

    NOT ``_merge_id_keyed_jsonl``, and the difference is the whole reason this is
    a separate function rather than one more thin wrapper. That helper RE-IDS a
    record when two distinct records collide on an id — correct where the id is
    lock-allocated and owned by the store (``rb-N``, ``guard-N``), and WRONG
    here: a sidecar id is a FOREIGN KEY into the content store, so re-assigning
    it would silently orphan that record's counters from the record they belong
    to. Collision on an id is therefore not a conflict to resolve but the normal
    case — the same record counted on two boxes — and the answer is to merge the
    counters, never to renumber.

    NOT ``merge_append_only_jsonl`` either: a sidecar entry is EDITED in place on
    every increment, so a line-union would keep one line per (id, count) pair and
    the store would grow a new line per increment per box while reads saw
    duplicate ids — the ``insights.jsonl`` corruption shape this module already
    catalogues.

    Commutative: output is sorted by id, and the per-record merge canonicalizes
    key order via ``_merge_counters`` -> ``_commutative_key_order``.

    Counter loss is bounded and one-directional by construction — MAX never
    loses an increment, it can only fail to gain one when a box's spool has not
    flushed yet. These are advisory stats with no cross-box read-after-write
    need (the whole premise of spooling them out of the content store), so a
    late-arriving increment is correct-eventually rather than lost.

    A TORN LINE RAISES HERE, THOUGH ``_utilization_store.load_counters`` SKIPS
    ONE — and the divergence is deliberate, not an oversight. A READ that skips
    a torn line loses one advisory counter for the duration of that call; a
    MERGE that skips one writes the survivors BACK, so the loss becomes
    permanent and silent. Raising instead freezes this path loudly and leaves
    both sides' bytes intact for a human, which is the recoverable direction.
    Inherited from ``_parse_jsonl``, the same way every sibling handler in this
    module behaves — stated because the sidecar's own reader documents the
    opposite policy for the opposite reason.

    A record with NO ``id`` cannot be merged (the id is the only join key) but
    is NOT dropped either: it is carried through keyed by its own canonical
    bytes, so a union still converges and nothing is destroyed by a merge whose
    job is to preserve. Dropping it would be the same silent-loss-on-write the
    paragraph above rejects.
    """
    keyed: dict = {}
    for rec in _parse_jsonl(local) + _parse_jsonl(remote):
        if not isinstance(rec, dict):
            # Non-dict JSON (a bare string/number line) has no id and no
            # counters; preserve verbatim rather than discard, deduped by value.
            keyed[("raw", _canon(rec))] = rec
            continue
        rid = rec.get("id")
        if not rid:
            keyed[("raw", _canon(rec))] = rec
            continue
        key = ("id", rid)
        prev = keyed.get(key)
        if prev is None:
            keyed[key] = rec
            continue
        out = dict(prev)
        for k, vb in rec.items():
            if k not in out:
                out[k] = vb
            elif k == "utilization" and isinstance(out[k], dict) and isinstance(vb, dict):
                out[k] = _merge_counters(out[k], vb)
            elif out[k] != vb:
                out[k] = out[k] if _canon(out[k]) >= _canon(vb) else vb
        keyed[key] = _commutative_key_order(prev, rec, out)
    return _dump_jsonl([keyed[k] for k in sorted(keyed)])


# --- pattern-signatures.jsonl : union by id (id-keyed shape, ) -----
def _sig_identity(rec: dict):
    """Stable cross-machine identity of a pattern-signature record:
    (created, name). ``created`` is DATE-only (coarser than rb's
    second-precision, but two DISTINCT signatures minted the same day with the
    same human-authored name is implausible) and both fields are stable under
    later edits (record-outcome counter bumps, set-status retire). Mirrors
    _rb_identity / _guard_identity."""
    return (str(rec.get("created") or ""), str(rec.get("name") or ""))


def _merge_sig_record(a: dict, b: dict) -> dict:
    """Field-merge two pattern-signature records sharing identity (created +
    name) — the SAME signature edited on both machines. Commutative. Same rules
    as _merge_rb_record (status retired-dominates, utilization per-counter MAX,
    everything else content tiebreak) PLUS:
      - outcome_stats: confirmed/total per-counter MAX, then ``accuracy``
        RECOMPUTED from the merged counters with the writer's exact rounding
        (pattern_signatures_write.record_outcome: round(c/t, 4)). A content
        tiebreak here would keep a stale ratio inconsistent with the merged
        counters.
      - last_matched: monotonic date stamp — newer wins.
      - sample_size: monotonic evidence count — numeric MAX (a bare content
        tiebreak lexically prefers "9" over "26", regressing the count — the
        same hazard _GUARD_MONOTONIC_FIELDS exists for)."""
    out = dict(a)
    for k, vb in b.items():
        if k not in out:
            out[k] = vb
            continue
        va = out[k]
        if va == vb:
            continue
        if k == "status":
            out[k] = "retired" if "retired" in (va, vb) \
                else (va if _canon(va) >= _canon(vb) else vb)
        elif k == "utilization" and isinstance(va, dict) and isinstance(vb, dict):
            out[k] = _merge_counters(va, vb)
        elif k == "outcome_stats" and isinstance(va, dict) and isinstance(vb, dict):
            merged = _merge_counters(va, vb)
            total = merged.get("total")
            confirmed = merged.get("confirmed")
            if isinstance(total, (int, float)) and not isinstance(total, bool) \
                    and isinstance(confirmed, (int, float)) \
                    and not isinstance(confirmed, bool):
                merged["accuracy"] = (round(confirmed / total, 4)
                                      if total > 0 else 0.0)
            out[k] = merged
        elif k == "last_matched":
            out[k] = va if _newer(va, vb) or (va == vb) else vb
        elif k == "sample_size" \
                and isinstance(va, (int, float)) and isinstance(vb, (int, float)) \
                and not isinstance(va, bool) and not isinstance(vb, bool):
            out[k] = max(va, vb)
        elif k == _AMEND_STAMP_FIELD and isinstance(va, dict) and isinstance(vb, dict):
            out[k] = _merge_stamp_map(va, vb)
        elif k == _AMEND_LEGACY_FIELD:
            out[k] = va if _ts_key(va) >= _ts_key(vb) else vb
        else:
            # Amendment recency, PER FIELD — BELOW status/utilization/
            # outcome_stats/last_matched/sample_size on purpose: recency must not
            # un-retire a record, regress a counter, or desync `accuracy` from the
            # counters it was recomputed from. Exposure measured (probe,
            # 2026-07-28): _sig_identity keys on (created, name), so `name` is
            # immune (a divergent name SPLITS), while `description` and
            # `expected_outcome` — both live on real records — reached this
            # byte-order tiebreak and silently reverted amendments.
            sa, sb = _field_stamp(a, k), _field_stamp(b, k)
            if sa != sb:
                out[k] = va if sa > sb else vb
            else:
                out[k] = va if _canon(va) >= _canon(vb) else vb
    return _commutative_key_order(a, b, out)


def merge_pattern_signatures(local: bytes, remote: bytes) -> bytes:
    """Union two pattern-signatures.jsonl blobs, keyed by STABLE
    content-identity (created + name) — see ``_merge_id_keyed_jsonl`` for the
    union / collision-reid / convergence algorithm. Same-record edits reconcile
    via ``_merge_sig_record`` (retired-dominates status, counter-MAX
    outcome_stats with accuracy recompute, newer last_matched).

    The store's on-disk ids are MIXED-format — the original allocator 3-padded
    (``sig-001``..``sig-007``) and the current one is unpadded (``sig-8``+) —
    so no pure ``id_format(n)`` reproduces every id byte-for-byte (the generic
    helper's contract). The formatter therefore PRESERVES the form each id was
    OBSERVED under in either input (built symmetrically from both blobs:
    longer/padded form wins a same-int form clash, then lexicographic — a
    deterministic, commutative preference), and falls back to the current
    allocator's unpadded ``sig-{n}`` only for FRESH ids minted by the
    collision-displacement path (always > max existing, so never legacy-padded).
    Re-stamping legacy ids to a uniform width instead would rename records out
    from under external references (guard-575 and skill text cite ``sig-003``;
    weakness-report signal_baseline keys on sig ids).

    Closes the last unadjudicated g-115-2319 store: writers mutate records in
    place (record-outcome counter bumps), so an unregistered both-diverged 412
    froze the file fleet-wide (rb-3150 class) — line-union would instead
    resurrect retired signatures. g-115-2333."""
    observed: Dict[int, str] = {}
    for rec in _parse_jsonl(local) + _parse_jsonl(remote):
        rid = rec.get("id")
        if isinstance(rid, str) and rid.startswith("sig-") and rid[4:].isdigit():
            n = int(rid[4:])
            prev = observed.get(n)
            if prev is None or (len(rid), rid) > (len(prev), prev):
                observed[n] = rid

    def _sig_id_format(n: int) -> str:
        return observed.get(n, f"sig-{n}")

    return _merge_id_keyed_jsonl(
        local, remote, id_prefix="sig-", identity_fn=_sig_identity,
        record_merge_fn=_merge_sig_record, id_format=_sig_id_format)


# --- team-state.yaml : per-field last-writer-wins + list union --------------
def _dump_yaml(data) -> bytes:
    return yaml.dump(data, Dumper=yaml.CSafeDumper, default_flow_style=False,
                     allow_unicode=True, sort_keys=False).encode("utf-8")


def _union_scalar_list(a: list, b: list) -> list:
    """Union two scalar lists (e.g. acknowledged_by), sorted for determinism."""
    seen: Dict[str, object] = {}
    for x in list(a) + list(b):
        seen.setdefault(_canon(x), x)
    return [seen[k] for k in sorted(seen)]


def _union_dict_list(a: list, b: list, key_fields=()) -> list:
    """Union two lists of dicts, deduped by the first present key field (falling
    back to full canonical content), keeping the larger-canon item on a key
    clash. Output sorted by canonical content. Commutative."""
    seen: Dict[object, object] = {}
    for item in list(a) + list(b):
        k = None
        if isinstance(item, dict):
            for kf in key_fields:
                if kf in item:
                    k = (kf, _canon(item[kf]))
                    break
        if k is None:
            k = ("_canon", _canon(item))
        if k not in seen or _canon(item) > _canon(seen[k]):
            seen[k] = item
    return sorted(seen.values(), key=_canon)


def _completion_ts(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    for f in ("completed_at", "at", "timestamp", "ts"):
        v = item.get(f)
        if v:
            return str(v)
    return ""


def _merge_recent_completions(a: list, b: list) -> list:
    """Union the recent-completions ring buffer by ``goal_id`` (newer completion
    wins a dup), sorted newest-first, trimmed to the buffer ceiling."""
    by_key: Dict[object, dict] = {}
    for item in list(a) + list(b):
        k = item.get("goal_id") if isinstance(item, dict) else None
        if k is None:
            k = _canon(item)
        cur = by_key.get(k)
        if cur is None:
            by_key[k] = item
            continue
        tn, tc = _completion_ts(item), _completion_ts(cur)
        if _newer(tn, tc) or (tn == tc and _canon(item) > _canon(cur)):
            by_key[k] = item
    items = sorted(by_key.values(),
                   key=lambda r: (_completion_ts(r), _canon(r)), reverse=True)
    return items[:_MAX_RECENT_COMPLETIONS]


def _merge_strategic_focus(a: dict, b: dict) -> dict:
    """Newer ``set_at`` wins the scalar focus fields; ``acknowledged_by`` is
    unioned so no acknowledgement from either machine is lost. A key present on
    only ONE side survives (g-115-5294).

    The one-sided-key rule was ``out = dict(win)``, which took the winner's keys
    alone and silently dropped any key the loser carried exclusively — the same
    shape g-115-4163 and g-115-5017 repaired in two record handlers, missed here
    because this is a sub-document merge inside team_state rather than a record
    handler, so it sat outside the population both prior audits scanned.

    WHY A PRESERVING MERGE IS SAFE HERE, AND WHY THAT IS NOT A GENERAL LICENCE
    (guard-1816). A union-style handler resurrects deleted data whenever any
    writer can emit a strict subset of what it read. Enumerated for this
    sub-document: ``strategic_focus`` is a FIXED 5-key schema (team-state.py
    ``EMPTY_STATE``, mirrored in mind_api/src/world/team_state.py), the write
    surface is dot-path field-set rather than whole-map replacement, and no
    command in the writer removes a key — "clearing" writes a None VALUE to a key
    that REMAINS PRESENT. So the winner is never missing a key that a delete
    removed, and preservation cannot resurrect a cleared field. Re-test that
    enumeration before extending this pattern to an open map.
    """
    a, b = a or {}, b or {}
    win, lose = _order_by_ts(a, b, "set_at")
    # Loser first, winner overlaid: every key the winner carries wins (including
    # an explicit None), and a key absent from the winner survives from the loser.
    out = dict(lose)
    out.update(win)
    out["acknowledged_by"] = _union_scalar_list(
        a.get("acknowledged_by") or [], b.get("acknowledged_by") or [])
    return out


def _merge_agent_status(a: dict, b: dict) -> dict:
    """Per-agent last-writer-wins keyed on ``last_active``: each agent normally
    writes only its OWN status, so the union of agent keys preserves every
    agent, and the newer whole-snapshot wins on a same-agent clash (a partial
    field-merge could stitch an inconsistent in_flight/current_focus pair).
    Keys sorted for deterministic YAML."""
    a, b = a or {}, b or {}
    out: Dict[str, object] = {}
    for name in sorted(set(a) | set(b)):
        ra, rb = a.get(name), b.get(name)
        if ra is None:
            out[name] = rb
        elif rb is None:
            out[name] = ra
        else:
            win, _ = _order_by_ts(ra, rb, "last_active")
            out[name] = win
    return out


def merge_team_state(local: bytes, remote: bytes) -> bytes:
    """Field-level reconcile of two team-state.yaml documents.

    The document with the newer top-level ``last_updated`` is the base (so
    opaque / future keys default to last-writer-wins), then the fields with a
    natural merge are overridden:
      - strategic_focus   -> newer set_at wins; acknowledged_by unioned
      - agent_status      -> per-agent, newer last_active wins
      - active/critical_blockers -> unioned (dedup by id/goal_id)
      - recent_completions -> unioned, newest-first, trimmed to the ceiling
    """
    a = yaml.safe_load(local.decode("utf-8")) or {}
    b = yaml.safe_load(remote.decode("utf-8")) or {}
    if not isinstance(a, dict) or not isinstance(b, dict):
        # Non-mapping content is unexpected for team-state; fall back to the
        # content-larger blob so the result is still deterministic.
        return local if _canon(a) >= _canon(b) else remote

    win, _ = _order_by_ts(a, b, "last_updated")
    out = dict(win)  # opaque + future keys ride along from the winner (LWW)
    out["strategic_focus"] = _merge_strategic_focus(
        a.get("strategic_focus") or {}, b.get("strategic_focus") or {})
    out["agent_status"] = _merge_agent_status(
        a.get("agent_status") or {}, b.get("agent_status") or {})
    out["active_blockers"] = _union_dict_list(
        a.get("active_blockers") or [], b.get("active_blockers") or [],
        key_fields=("id", "goal_id"))
    out["critical_blockers"] = _union_dict_list(
        a.get("critical_blockers") or [], b.get("critical_blockers") or [],
        key_fields=("id", "goal_id"))
    out["recent_completions"] = _merge_recent_completions(
        a.get("recent_completions") or [], b.get("recent_completions") or [])
    # Singleton-doc key order side-independent on divergence (: the
    # exact-equal-canon tiebreak returns the FIRST arg, so identical content in
    # different serialization order ping-pongs; same helper as ).
    return _dump_yaml(_commutative_key_order(a, b, out))


def merge_team_state_shard(local: bytes, remote: bytes) -> bytes:
    """Commutative merge of two divergent versions of a SINGLE per-agent
    team-state shard (``world/team-state/agents/<name>.yaml``, the g-328-27
    split).

    Each shard is a FLAT single-agent status document (last_active,
    current_focus, live_phase, session_goals_completed, row_updated, ...) —
    normally only the OWNING agent writes it, so a both-diverged clash
    reconciles by whole-snapshot last-writer-wins on ``last_active`` (mirrors
    ``_merge_agent_status``'s per-agent rule: a partial field-merge could
    stitch an inconsistent in_flight/current_focus/live_phase triple, and the
    per-session ``session_goals_completed`` counter resets so it is NOT a
    monotonic-max field — the newer whole snapshot is authoritative). Winner
    is re-dumped (not returned raw) so both machines emit byte-identical output
    regardless of input YAML formatting.

    This gives per-agent shards the SAME both-diverged self-heal the composite
    ``team-state.yaml`` already had, closing the rb-3150 peer-shard freeze: the
    basename-keyed _HANDLERS never registered the dynamic shard basenames, so
    ``merge_handler_for`` returned None and the backend froze peer shards on the
    both-diverged 412 -> every box saw fresh-SELF + stale-PEERS. Dispatched by
    the path-pattern branch in ``merge_handler_for`` (g-115-2133).

    THE NEWEST WRITE WINS, judged by ``_team_state._entry_ts`` (the newer of
    ``last_active`` and ``row_updated``), the rule every other reader of these
    rows already uses. ``last_active`` alone was the wrong stamp once worker
    Bodies on many boxes wrote one agent's shard: a claim writes its
    ``in_flight_bodies`` row and stamps ``row_updated``, never ``last_active``,
    so a copy carrying the claim TIED a peer's older copy, and the content
    tiebreak decided (guard-1153: LWW on a stamp the mutation does not write).
    Measured 2026-12-01 over 10.75 h of the alpha shard's store versions: 5 of
    105 body-row writes vanished this way, each to an older copy pushed back
    within 35 s with the same ``last_active`` (4 of the 5 byte-identical to an
    earlier version), and the stranded-claim sweep released one of those live
    claims 2 h later. A full tie keeps the old ``last_active`` ordering."""
    a = yaml.safe_load(local.decode("utf-8")) or {}
    b = yaml.safe_load(remote.decode("utf-8")) or {}
    if not isinstance(a, dict) or not isinstance(b, dict):
        # Non-mapping content is unexpected for a shard; fall back to the
        # content-larger blob so the result stays deterministic + commutative.
        return local if _canon(a) >= _canon(b) else remote
    from _team_state import _entry_ts  # lazy: an import fault stays in this handler
    ta, tb = _entry_ts(a), _entry_ts(b)
    if ta != tb:
        win = a if ta > tb else b
    else:
        win, _ = _order_by_ts(a, b, "last_active")
    # Key order side-independent on divergence (; see merge_team_state).
    return _dump_yaml(_commutative_key_order(a, b, dict(win)))


# --- aspirations.jsonl : union aspirations by id, goals by CONTENT IDENTITY ---
# The hot ~8MB multipart goal queue written by ALL agents every iteration. With
# NO registered handler it froze on the both-diverged 412 — the  route
# (_put's 412 handler -> _merge_reconcile_put) fires ONLY for a registered store,
# so aspirations.jsonl fell through to the doomed RMW retry -> fleet-wide
# write-freeze / silent revert (confirmed 2026-07-03: complete-by returns 200 but
# lastAchievedAt never advances; recurring closes re-select forever).
#
# GOALS ARE NOT UNIONED BY GOAL ID — this header and paragraph said they were
# until 2026-09-20, describing the pre-2026-07-19 implementation that
# `_merge_goals` replaced. `merge_aspirations` delegates to `_merge_goals` (via
# `_merge_aspiration_record`), which keys every goal on `_goal_identity`:
# `alloc_nonce`, else `(created_at, title)`, else id, else content. So two
# DISTINCT goals colliding on one id are BOTH kept (one re-idded), and one goal
# re-idded or retitled under a racing peer still collapses to one record. Read
# `_goal_identity`'s docstring for why each fallback exists — symbols, not line
# numbers, because a bare file:LINE citation decays at the next edit (guard-2310).
#
# WHY A STALE COMMENT MATTERED HERE: it sits ~320 lines above the code it
# describes, so nothing puts the two side by side and this header is what a
# reader hits first. On 2026-09-17 it produced a HIGH "CONFIRMED DATA LOSS"
# finding on another deployment, retracted by its own filer after the
# discriminating read (). The cost of the drift is a false
# data-loss alarm, not a wrong merge.

# Truly-monotonic goal totals — only ever grow -> MAX never loses a bump. NOTE:
# currentStreak / windowStreak / consecutive_routine / consecutive_deep are
# deliberately EXCLUDED — they RESET on a break/outcome-flip, so they are not
# monotonic; they ride along from the last_modified-winner base (latest snapshot).
_GOAL_MAX_FIELDS = (
    "achievedCount", "longestStreak", "longestWindowStreak",
    "substantive_hits", "substantive_runs",
)
# Monotonic timestamps — only advance -> strictly-newer wins (independent of base
# so a stale-base LWW write can never roll back a real achievement).
# completed_at () is the close stamp. A path that stamps it without
# advancing last_modified leaves a stale copy's explicit null TIED with the
# stamped one on last_modified, where the content tiebreak lands on the null
# (null sorts after a quoted timestamp) in BOTH argument orders. A deliberate
# clear stays distinguishable: it advances last_modified past the stamp, and the
# clear rule in _merge_goal lets it hold.
_GOAL_NEWER_FIELDS = ("lastAchievedAt", "last_substantive_at", "completed_at")
_TERMINAL_STATUSES = ("completed", "skipped", "expired", "decomposed", "superseded")
# Goal-level keys that get their own both-sides-aware merge inside _merge_goal;
# the one-sided-key preservation there must not pre-empt them. Goal-level twin of
# _ASP_EXPLICIT_MERGE (). DERIVED from the two field tuples rather than
# re-listing them, so adding a monotonic field in one place cannot leave a second
# source of truth behind.
#
# `status` is deliberately ABSENT: its block only overrides for NON-recurring
# goals (recurring statuses CYCLE and ride the LWW base), so a one-sided status
# on a recurring goal has no both-sides handler and would still be dropped.
# The claim TRIPLE is present because it moves as a UNIT — and the reachable
# hole is narrower than the claim block looks: with claimed_by null on BOTH
# sides every branch there is False, so an unexcluded loop would resurrect a
# leftover claimed_by_sid attached to no claim at all.
_GOAL_EXPLICIT_MERGE = (
    _GOAL_NEWER_FIELDS + _GOAL_MAX_FIELDS
    + ("created_at", "displaced_from", "displaced_at", "claimed_by",
       "claimed_at", "claimed_by_sid")
)
def _deferred_identity(entry):
    """(from_goal, outcome_index), or (from_goal, text) for an entry with no index
    (goal-schemas.md 'Deferred Outcomes', g-115-16174)."""
    if not isinstance(entry, dict) or not entry.get("from_goal"):
        return ("raw", _canon(entry))
    index = entry.get("outcome_index")
    part = ("text", entry.get("text")) if index is None else ("index", index)
    return (str(entry["from_goal"]), _canon(part))


def _deferred_bytes(value) -> str:
    """The value as written, key order kept: _dump_jsonl does not sort keys, so two
    value-equal copies can be different bytes, and the pick between them must not
    depend on which side is local (guard-907)."""
    return json.dumps(value, ensure_ascii=True, default=str)


def _deferred_rank(entry):
    """Which of two copies of one entry stands: answered, then later answer, then
    content, then bytes."""
    if not isinstance(entry, dict):
        return (False, "", _canon(entry), _deferred_bytes(entry))
    return (bool(entry.get("disposition")), str(entry.get("addressed_at") or ""),
            _canon(entry), _deferred_bytes(entry))


def _merge_deferred_outcomes(a: list, b: list) -> list:
    """Union goal.deferred_outcomes by entry identity (): the write check
    refuses a write that drops a held entry, so a union restores nothing deleted."""
    if a == b:
        return a if _deferred_bytes(a) >= _deferred_bytes(b) else b
    seen: Dict[object, object] = {}
    for entry in list(a) + list(b):
        key = _deferred_identity(entry)
        if key not in seen or _deferred_rank(entry) > _deferred_rank(seen[key]):
            seen[key] = entry
    return [seen[k] for k in sorted(seen)]


# _GOAL_STAMPED_FIELDS (imported from _goal_field_stamp above, ): the goal fields
# whose field-only amendments carry a per-field recency stamp in the goal's ``amended_fields``
# map. _merge_goal lets the copy with the strictly later stamp decide each of these, absence
# included; every other goal field stays with the whole-record base pick and its own rules.


def _carry_claim_executor(out: dict, claim_side: dict, losing_sid=None) -> None:
    """executed_by / executed_by_sid follow the claim that stands ().

    The claim's --start stamps them beside the claim, so a claim that carries its
    own start stamp brings the pair. A claim that carries none keeps the base
    pick, minus a stamp naming the losing claim's session: left in place, that
    stamp read to the loser as a late claim write over its own live work.
    Chooses by field values only, so the merge stays commutative (guard-907)."""
    own = claim_side.get("claimed_by_sid")
    if own and claim_side.get("executed_by_sid") == own:
        for field in ("executed_by", "executed_by_sid"):
            if claim_side.get(field) is not None:
                out[field] = claim_side[field]
            else:
                out.pop(field, None)
    elif losing_sid and out.get("executed_by_sid") == losing_sid:
        out.pop("executed_by", None)
        out.pop("executed_by_sid", None)


def _lists_claim(rec: dict, other: dict) -> bool:
    """True iff ``rec``'s displaced_claims says that ``other``'s claim is over.

    An entry without ``ended`` is a take-over inside one agent (g-115-14652) and
    counts for any claim of the session it names. An entry with ``ended``
    (g-374-18448: a release, a recurring close, the take-back of another agent's
    stale claim) names ONE claim: it stops counting once ``other``'s claimed_at is
    newer than the entry's, so a session that claimed again, or renewed, since then
    is judged by the ordering like any other holder."""
    displaced = rec.get("displaced_claims")
    if not isinstance(displaced, list):
        return False
    sid, at = other.get("claimed_by_sid"), _ts_key(other.get("claimed_at"))
    return any(isinstance(e, dict) and e.get("sid") == sid
               and (not e.get("ended") or at <= _ts_key(e.get("claimed_at")))
               for e in displaced)


def _merge_displaced_claims(a: list, b: list) -> list:
    """Union of two displaced_claims lists: per session and kind the entry with the
    newest claimed_at, and the newest 5 of those (the write path's bound). With the
    base pick alone the other copy's entries are lost, and an old copy of a claim
    they name could stand again at the next merge (g-374-18448). An entry keeps the
    bytes its writer gave it: a list that has been through a merge must not differ
    from a fresh one, or two machines overwrite each other's copy (guard-907)."""
    best: Dict[tuple, tuple] = {}
    for entry in a + b:
        if not isinstance(entry, dict):
            continue
        key = (str(entry.get("sid")), bool(entry.get("ended")))
        rank = (_ts_key(entry.get("claimed_at")), _canon(entry), _deferred_bytes(entry))
        if key not in best or rank > best[key]:
            best[key] = rank
    return [json.loads(raw) for _, _, raw in sorted(best.values())][-5:]


def _displaced_pair(a: dict, b: dict, ca_sid, cb_sid):
    """(listing, listed) when ONE side says the other side's claim is over, else
    (None, None) (g-115-14652, g-374-18448).

    The listing side is the one whose ``displaced_claims`` names the OTHER side's
    claim (``_lists_claim``). It is chosen by field value (which record lists), so
    the merge stays commutative (guard-907). If both sides list each other, the
    pair stays (None, None) in BOTH argument orders and the ordering below decides
    -- never a side picked by argument role."""
    if not ca_sid or not cb_sid or ca_sid == cb_sid:
        return None, None
    a_lists = _lists_claim(a, b)
    b_lists = _lists_claim(b, a)
    if a_lists and not b_lists:
        return a, b
    if b_lists and not a_lists:
        return b, a
    return None, None


def _merge_goal(a: dict, b: dict) -> dict:
    """Commutative merge of two records of the SAME goal id, edited on both
    machines. Base = the newer-``last_modified`` snapshot (LWW for the many
    resettable/opaque fields: currentStreak, consecutive_*, outcome_class,
    defer_*, verification, ...), then the MONOTONIC fields are overridden so a
    stale-base write can never roll back real progress:
      - one-sided keys : a field present on exactly ONE side is KEPT, not
        dropped by the base-pick (g-115-5017 — completed_date/completed_by are
        written by the CLOSE path and defer_reason by the DEFER path, none of
        which bumps last_modified, so they are invisible to the ordering that
        decides their survival). Excludes _GOAL_EXPLICIT_MERGE, whose members
        already read from BOTH sides. Mirrors the loop _merge_aspiration_record
        has carried since g-115-4163, one level down.
      - lastAchievedAt / last_substantive_at / completed_at : strictly-newer wins
        (only advance), EXCEPT that a CLEARED value (key present, None) on the
        base-pick winner holds when that record's last_modified postdates the
        other side's value
        (g-115-11591: the recurring=false cascade clears lastAchievedAt, and an
        older peer copy must not bring it back)
      - achievedCount / longest* / substantive_* : numeric MAX (only grow)
      - created_at                            : OLDER wins (stable allocation ts)
      - status: recurring goals CYCLE (completed -> recover-recurring -> pending),
        so status rides the LWW base. For a NON-recurring goal the reopen stamp
        decides first: when the two copies carry DIFFERENT stamps, the copy with
        the newer stamp decides the status, because only a writer that saw a
        terminal status stamps a reopen (g-115-15270: without this the rule
        below put a terminal status back over three measured reopens). With
        equal stamps, or none, terminal statuses (completed/skipped/expired)
        DOMINATE a non-terminal (fixes the both-diverged 'completed reverted to
        in-progress' clobber, delta 2026-07-03); a re-close to one of those
        keeps its reopen's stamp, so it is protected the same way. A close made
        on a copy that never saw a reopen loses to that reopen whatever the
        clocks say: only the stamp records what a copy saw.
      - reopened_at : the NEWER well-formed stamp (_reopen_stamp.read); a
        malformed value takes no part (one held by a single side survives
        through the one-sided-key loop like any other one-sided key).
      - claimed_by/claimed_at : live claims by DIFFERENT agents -> first-claim-
        wins on claimed_at (stamped beats timestamp-less; full tie ->
        lexicographic-smaller claimed_by); the pair moves as a UNIT. ONE-side-
        null -> KEEP the non-null claim UNLESS the null side is PROVABLY NEWER
        (its last_modified strictly postdates the claim's claimed_at) (g-115-2547).
        Neither claim() nor release() stamps last_modified, so claimed_at (not the
        claim side's pre-claim last_modified) is the claim's recency signal: a null
        side newer than claimed_at is a genuine release-then-edit and clears the
        claim; a null side older-or-equal (incl. the observed both-lack-
        last_modified tie) is a stale PRE-claim snapshot and the claim is kept.
        Preserving the claim is asymmetric-safe -- a dropped LIVE claim means two
        agents both own the goal (double-claim), while a resurrected pure-RELEASE
        claim (last_modified never advanced) self-heals via the stale-claim
        take-back. Merged NON-recurring terminal status still clears the pair
        (write-path claim-clearing mirror, aspirations.py cmd_update_goal Rule 3)
        -- so a genuine completion clears the claim regardless of this rule.
        Fixes the second-claimer steal: claim() does not stamp last_modified, so
        concurrent claims tie on the LWW base and fell to the _canon content
        tiebreak (g-115-1918 / rb-3043).
      - key order: canonicalized when the sides' key sequences diverged
        (_commutative_key_order, g-115-2355 — the _order_by_ts full-content-tie
        otherwise picks the FIRST ARG between value-identical order-divergent
        copies, and dict(win) key order reaches the bytes).
      - per-field amendment stamps (g-115-15406): ``blocked_by`` and ``blocked_since``
        are rewritten by writers that do NOT move last_modified (the stale-blocker
        cascades), so the base pick above cannot order an amended copy against its
        stale ancestor: on a tie the content tiebreak decides, and it put a removed
        blocker back in both argument orders (measured on g-384-27, 161.5 s after the
        removal). A writer of a field in _GOAL_STAMPED_FIELDS (_goal_field_stamp) stamps
        ``amended_fields[<field>]`` in the SAME mutation; the copy with the strictly
        later stamp decides that field, ABSENCE INCLUDED (a pop is a deletion the
        one-sided-key loop would otherwise undo). Equal stamps, or none, leave the
        base pick, so a record no writer has stamped merges exactly as before. The
        maps are unioned per key (_merge_stamp_map, shared with the guardrail tier).
        When the stamped copy EMPTIED blocked_by, a ``blocked`` status without a
        blocker_ref is restored to ``pending`` as the writers do (g-115-6262), so the
        merge cannot manufacture the reason-less-blocked state. last_modified is NOT
        bumped to get this: the claim rule below reads a null side whose
        last_modified postdates claimed_at as a release (g-115-2547), and a bump by a
        cascade would present exactly that (inferred from that rule, not reproduced).
      - deferred_outcomes (g-115-16174): the union of both lists by entry identity,
        an answered copy winning (_merge_deferred_outcomes).
        Fields left to the base pick: every goal field not in _GOAL_STAMPED_FIELDS
        and without a rule above,
        shape 5 of the handler probe (an older copy carrying a later last_modified)
        included, for those fields.
    Every rule is a symmetric function of (a, b) -> both machines converge."""
    win, lose = _order_by_ts(a, b, "last_modified")
    out = dict(win)
    # Goal-level fields present on only ONE side survive the base-pick
    # (). ``out = dict(win)`` alone drops them wholesale, and the
    # enumerated overrides below reach only the families they name. The parent
    # _merge_aspiration_record has carried exactly this loop since 
    # with the argument that last_selected is advanced by the selection path
    # alone; the identical argument applies one level down — completed_date /
    # completed_by are written by the CLOSE path and defer_reason by the DEFER
    # path, none of which is what bumps last_modified, so they are invisible to
    # the ordering that decides their survival. On a TIE _order_by_ts falls to a
    # content tiebreak the side LACKING the field can win, so the loss does not
    # even require a newer partner. Measured in production (merge commit
    # 842fe196): two closed goals stripped of completed_date/completed_by, two
    # human_blocked defer_reasons destroyed.
    # Deliberately NOT generalized: when a key is on BOTH sides the LWW
    # base-pick stands — widening this into a field-level content tiebreak is
    # the cross-granularity transplant guard-1153 forbids, and guard-1703
    # measured why a _canon tiebreak on text is worse than useless.
    # Commutative by construction (guard-907): the key set is sorted, and a
    # one-sided key has exactly one candidate, so neither the iteration order
    # nor the chosen value can depend on the local-vs-remote argument role.
    for k in sorted(set(a) | set(b)):
        if k not in out and k not in _GOAL_EXPLICIT_MERGE:
            out[k] = a[k] if k in a else b[k]
    # Monotonic timestamps: strictly-newer across BOTH (None sorts oldest).
    for f in _GOAL_NEWER_FIELDS:
        va, vb = a.get(f), b.get(f)
        if va is None and vb is None:
            continue
        out[f] = va if (_newer(va, vb) or va == vb) else vb
        # A CLEARED value is a deletion, not a missing timestamp ().
        # Writers clear to None rather than pop, because a popped key comes back
        # through the one-sided-key loop above. The clear holds on the record
        # that won the base-pick, when it was stamped after the value it erases.
        # An achievement newer than the clear still wins, an ABSENT key still
        # sorts oldest, and a clear on the losing record defers to the winner's
        # snapshot. No writer creates a None here, so a present None is a
        # deliberate clear. Symmetric: win/lose come from _order_by_ts.
        if (f in win and win[f] is None and lose.get(f) is not None
                and _newer(win.get("last_modified"), lose[f])):
            out[f] = None
    # Monotonic counters: MAX (ignore non-numeric / bool).
    for f in _GOAL_MAX_FIELDS:
        nums = [v for v in (a.get(f), b.get(f))
                if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if nums:
            out[f] = max(nums)
    # Allocation timestamp: OLDER is canonical (stable across re-writes).
    ca, cb = a.get("created_at"), b.get("created_at")
    if ca is not None and cb is not None:
        out["created_at"] = cb if _newer(ca, cb) else ca
    elif ca is not None:
        out["created_at"] = ca
    elif cb is not None:
        out["created_at"] = cb
    # Displacement tombstone is STICKY (): the LWW base may be the
    # stale pre-displacement copy (which lacks the field) — a tombstone present
    # on either side survives the field-merge, or _merge_goals' anchor cannot
    # recognize the settled displacement on re-merge. Both-set-and-different
    # (divergent displacement histories) picks the lexicographic min —
    # symmetric in (a, b).
    da, db = a.get("displaced_from"), b.get("displaced_from")
    if isinstance(da, str) and isinstance(db, str):
        out["displaced_from"] = min(da, db)
    elif isinstance(da, str):
        out["displaced_from"] = da
    elif isinstance(db, str):
        out["displaced_from"] = db
    # Its moment () goes with the id the rule above kept. Assign in
    # place so a settled record keeps its key order; drop a stamp that belongs
    # to the other history.
    at = _displaced_at_for(out.get("displaced_from"), a, b)
    if at is not None:
        out["displaced_at"] = at
    else:
        out.pop("displaced_at", None)
    # Reopen stamp (): the NEWER well-formed stamp, for every goal.
    # Only the two goal writers set it, when a non-recurring goal leaves a
    # terminal status, and nothing clears it. A malformed value reads as absent
    # here, so it can never outrank a real stamp. Symmetric: equal stamps are
    # interchangeable, and _newer picks the same value in both argument orders.
    ra, rb = _reopen_stamp(a), _reopen_stamp(b)
    if ra is not None or rb is not None:
        out[_REOPEN_FIELD] = ra if (_newer(ra, rb) or ra == rb) else rb
    # Status: recurring cycles (base LWW status stands). Non-recurring: when the
    # reopen stamps differ, the copy with the newer one decides, because only a
    # writer that saw a terminal status writes a stamp; without this the rule
    # below put a terminal status back over three measured reopens
    # (). Otherwise terminal-dominates, so a completed goal is never
    # reverted to in-progress by a copy that never saw the completion, and a
    # re-close to completed/skipped/expired keeps its stamp and is protected.
    if not (bool(a.get("recurring")) or bool(b.get("recurring"))):
        if ra != rb:
            decider = a if _newer(ra, rb) else b
            if "status" in decider:
                out["status"] = decider["status"]
        else:
            sa, sb = a.get("status"), b.get("status")
            ta, tb = sa in _TERMINAL_STATUSES, sb in _TERMINAL_STATUSES
            if ta and not tb:
                out["status"] = sa
            elif tb and not ta:
                out["status"] = sb
            elif ta and tb and sa != sb:
                out["status"] = sa if _canon(sa) >= _canon(sb) else sb
            # else: both terminal-equal OR both non-terminal -> base LWW status stands
    # Deferred outcomes (): both sides appending to one base list is the
    # case the base pick loses an entry in.
    da_list, db_list = a.get("deferred_outcomes"), b.get("deferred_outcomes")
    if isinstance(da_list, list) and isinstance(db_list, list):
        out["deferred_outcomes"] = _merge_deferred_outcomes(da_list, db_list)
    dc_a, dc_b = a.get("displaced_claims"), b.get("displaced_claims")
    if (isinstance(dc_a, list) and isinstance(dc_b, list)
            and _deferred_bytes(dc_a) != _deferred_bytes(dc_b)):
        out["displaced_claims"] = _merge_displaced_claims(dc_a, dc_b)
    # Claim pair: first-claim-wins for LIVE claims that CONFLICT
    # ( / rb-3043 second-claimer steal). Symmetric in (a, b):
    # comparisons are on field VALUES, never argument order.
    #
    # TWO claims conflict when they name different AGENTS, *or* -- same mind,
    # different BODY -- the same agent from two different SESSIONS (-c).
    # The same-agent case used to fall through every branch here: `ca_by != cb_by`
    # was False and the `elif bool(ca_by) != bool(cb_by)` below was False too
    # (both truthy), so the pair silently rode the LWW base and BOTH bodies kept
    # their own view and executed the goal. Observed in the ZDS fleet (omni x2),
    # trace T5. guard-1460 is the read-side statement of the same defect; this is
    # the durable replacement for its manual board-claim interim protocol.
    #
    # A conflict needs BOTH sids present and different. One-sided sid is NOT a
    # conflict: it is most likely the same body merged against its own pre-sid
    # snapshot (claimed_by_sid postdates the claim schema, ), and
    # manufacturing a conflict from incomplete data is the unsafe direction --
    # it would hand the goal to whichever copy happens to carry the field.
    ca_by, cb_by = a.get("claimed_by"), b.get("claimed_by")
    ca_sid, cb_sid = a.get("claimed_by_sid"), b.get("claimed_by_sid")
    _diff_agent = bool(ca_by) and bool(cb_by) and ca_by != cb_by
    _diff_body = (bool(ca_by) and ca_by == cb_by
                  and bool(ca_sid) and bool(cb_sid) and ca_sid != cb_sid)
    if _diff_agent or _diff_body:
        ca_at, cb_at = a.get("claimed_at"), b.get("claimed_at")
        # : a take-over claim LISTING the claim it displaced stands
        # over it, and only over it. The write-side half stamps displaced_claims
        # on the goal at the take-over; without a merge rule the base pick (LWW)
        # already chose the taker's record, and the pair-merge below then put the
        # DISPLACED session's triple back -- taker's last_modified with displaced
        # claimed_by_sid/claimed_at, the two-owner shape this goal names.
        # Symmetric by construction: the LISTING side is chosen by field value
        # (which side lists), and it stands only when the side it lists carries
        # the claimed_by_sid named in its own entry -- so a taker that lists a
        # claim it does NOT hold falls through to the ordering below, unchanged.
        # Two takers of the same dormant claim list nothing about each other and
        # stay first-claim-wins.
        # The take-over stands ONLY when it is the NEWER of the two claims --
        # which is what "takes over a dormant claim" means (the displaced claim
        # is strictly older). A listing whose claimed_at does not postdate the
        # one it lists is not a take-over ordering-wise, so the ordering below
        # decides, unchanged. Commutative: the listing side comes from field
        # values (which record lists), the newer-claim comparison is on stamps.
        listing, listed = (None, None)
        if ca_sid and cb_sid and ca_sid != cb_sid:
            listing, listed = _displaced_pair(a, b, ca_sid, cb_sid)
        if listing is not None and _ts_key(listed.get("claimed_at")) < _ts_key(listing.get("claimed_at")):
            first = listing
        elif ca_at and cb_at:
            if ca_at != cb_at:
                first = a if ca_at < cb_at else b   # older claim stands
            elif ca_by != cb_by:
                first = a if ca_by < cb_by else b   # full tie -> lexicographic
            else:
                # Same agent, same instant: break on the BODY id. claimed_by is
                # identical here, so it carries no ordering information.
                first = a if (ca_sid or "") < (cb_sid or "") else b
        elif ca_at or cb_at:
            first = a if ca_at else b               # stamped beats timestamp-less
        elif ca_by != cb_by:
            first = a if ca_by < cb_by else b       # both unstamped -> lexicographic
        else:
            first = a if (ca_sid or "") < (cb_sid or "") else b
        out["claimed_by"] = first.get("claimed_by")
        if first.get("claimed_at") is not None:
            out["claimed_at"] = first["claimed_at"]
        else:
            out.pop("claimed_at", None)             # pair moves as a unit
        # claimed_by_sid is part of the SAME unit. Without this it rode the LWW
        # base from `out = dict(win)`, so whenever the conflict winner was not
        # the LWW winner the merged record paired the WINNER's claimed_by /
        # claimed_at with the LOSER's body id -- a claim attributable to a
        # session that never made it. That mixed pair was reachable in the
        # pre-existing different-AGENT branch too, not only in the new
        # same-agent one; it went unnoticed because nothing merged the field.
        if first.get("claimed_by_sid") is not None:
            out["claimed_by_sid"] = first["claimed_by_sid"]
        else:
            out.pop("claimed_by_sid", None)
        _carry_claim_executor(out, first, (b if first is a else a).get("claimed_by_sid"))
    elif bool(ca_by) != bool(cb_by):
        # Exactly ONE side carries a live claim; the other is null. Keep the
        # claim UNLESS the null side is PROVABLY NEWER than the claim -- i.e. its
        # last_modified strictly postdates the claim's claimed_at, which marks a
        # genuine RELEASE followed by a later edit (or other supersession).
        # Otherwise the null side is a stale PRE-claim snapshot and dropping the
        # claim is the  double-claim hazard (two agents both believe
        # they own the goal).
        #
        # Why claimed_at, not the claim side's last_modified: neither claim() nor
        # release() stamps last_modified (aspirations_write.py claim ~L3454,
        # release ~L3106), so the claim side's last_modified is its PRE-claim
        # value -- useless as a claim-recency signal. claimed_at IS the claim's
        # recency. The observed live bug is exactly the "both sides lack
        # last_modified" tie where the content tiebreak dropped the claim: there
        # null_lm is None and _newer(None, claimed_at) is False -> not provably
        # newer -> the claim is kept (the fix).
        #
        # Asymmetric-safe by design: keeping a stale claim self-heals (the
        # stale-claim take-back clears it after effective_timeout); dropping a
        # live claim does not (it double-claims). A pure release that never got a
        # later edit is resurrected here (its last_modified was never advanced) --
        # accepted, because that too self-heals via timeout. A genuine completion
        # is STILL cleared by the terminal-status block below regardless of this
        # branch. Byte-commutative: claim_side/null_side are chosen by field value
        # (which side is non-null), never argument order; the _newer comparison is
        # on those field values; the pair moves as a unit.
        claim_side = a if ca_by else b
        null_side = b if ca_by else a
        claimed_at = claim_side.get("claimed_at")
        if _newer(null_side.get("last_modified"), claimed_at):
            # Null side provably newer -> genuine release/supersession -> clear.
            out.pop("claimed_by", None)
            out.pop("claimed_at", None)
            out.pop("claimed_by_sid", None)         # sid is part of the unit
        else:
            # Stale pre-claim snapshot -> keep the claim (double-claim guard).
            out["claimed_by"] = claim_side.get("claimed_by")
            if claimed_at is not None:
                out["claimed_at"] = claimed_at
            else:
                out.pop("claimed_at", None)         # pair moves as a unit
            if claim_side.get("claimed_by_sid") is not None:
                out["claimed_by_sid"] = claim_side["claimed_by_sid"]
            else:
                out.pop("claimed_by_sid", None)
            _carry_claim_executor(out, claim_side)
    # Merged NON-recurring terminal status clears the claim pair (merge-layer
    # mirror of the write-path claim-clearing invariant). Recurring goals
    # cycle completed -> pending, so their claims are left to the LWW base.
    if (not (bool(a.get("recurring")) or bool(b.get("recurring")))
            and out.get("status") in _TERMINAL_STATUSES):
        out.pop("claimed_by", None)
        out.pop("claimed_at", None)
        out.pop("claimed_by_sid", None)             # sid is part of the unit
    # Per-field amendment stamps (). The stale-blocker cascades and the
    # decomposition re-pointer rewrite blocked_by / blocked_since without moving
    # last_modified, so the whole-record base pick above cannot tell an amended copy
    # from its stale ancestor: on a tie the content tiebreak decides and can put the
    # removed blocker back in BOTH argument orders. A writer stamps
    # amended_fields[<field>] in the same mutation as the field (guard-2872,
    # guard-1153); the copy with the strictly later stamp decides the field, absence
    # included. Equal stamps, or none: the base pick stands, so a record no writer has
    # stamped merges exactly as before. Symmetric in (a, b): the stamps, never the
    # argument order, choose the source.
    ma, mb = a.get(_AMEND_STAMP_FIELD), b.get(_AMEND_STAMP_FIELD)
    ma = ma if isinstance(ma, dict) else {}
    mb = mb if isinstance(mb, dict) else {}
    if ma or mb:
        out[_AMEND_STAMP_FIELD] = _merge_stamp_map(ma, mb)
        for f in _GOAL_STAMPED_FIELDS:
            sa, sb = _ts_key(ma.get(f)), _ts_key(mb.get(f))
            if sa == sb:
                continue
            src = a if sa > sb else b
            if f in src:
                out[f] = src[f]
            else:
                out.pop(f, None)
        # The write-path restore, replayed (): a stamped copy that EMPTIED
        # blocked_by also moved status blocked -> pending, and status is not a stamped
        # field, so a stale base would otherwise hand back status=blocked with
        # blocked_by=[] and no blocker_ref, the state the selector and every sweep
        # keyed on blocked_by cannot see. Same guard triple as the writer, and it
        # fires only when the stamped decision itself emptied a non-empty list.
        sa, sb = _ts_key(ma.get("blocked_by")), _ts_key(mb.get("blocked_by"))
        if sa != sb:
            src, oth = (a, b) if sa > sb else (b, a)
            if (not src.get("blocked_by") and oth.get("blocked_by")
                    and src.get("status") == "pending"
                    and out.get("status") == "blocked"
                    and not out.get("blocker_ref")):
                out["status"] = "pending"
    return _commutative_key_order(a, b, out)


def _goal_identity(g):
    """Stable cross-machine identity of a goal, invariant under re-id — the basis
    of the collision-tolerant goal union (the nested-array analogue of
    ``_rb_identity``). A NEWLY-allocated goal always carries BOTH ``created_at``
    and ``title`` (set together at allocation, aspirations.py), so
    ``(created_at, title)`` identifies it even after a peer re-ids it — the
    property that makes the collision path CONVERGE across the fenced-PUT loop.
    Goals missing either (legacy pre-``created_at`` goals, id-less fragments)
    fall back to id-identity — the pre-fix behaviour — so they field-merge by id
    exactly as before and this change is a no-op for them (they are already
    allocated and never NEWLY collide). A non-dict entry falls back to content so
    it is never collapsed with a distinct entry (zero data loss).

    ``alloc_nonce`` (g-115-3907) takes precedence over BOTH. The
    ``(created_at, title)`` key below is invariant under re-id but NOT under a
    title edit, and ``title`` is mutable (``aspirations-update-goal.sh <goal>
    title <new>`` is supported). So a title edit racing a stale snapshot gave the
    two copies different identities: they never collapsed in step 1, both landed
    in the same seq bucket, and step 3 displaced one to a fresh id — ONE GOAL
    SILENTLY BECAME TWO. Proven live, not inferred: g-315-517 carries
    ``displaced_from='g-315-515'``, written at exactly one site (step 3). Two of
    the three confirmed instances were ``Apply:`` -> ``Unblock:`` retitles — the
    shape the defer->Unblock auto-conversion produces — so it is systematic.

    The nonce is minted at the add-goal chokepoint and is immutable AND unique,
    which no other field is (created_at: immutable but second-precision, so not
    unique; id: unique in-store but re-assigned by the collision path; title:
    neither). Keying on it makes identity invariant under re-id AND retitle at
    once. It also STRENGTHENS the g-115-2147 guarantee rather than trading
    against it: two DISTINCT goals always carry different nonces, so they can
    never be field-merged into a franken-record — whereas widening the key to
    ``(id, created_at)`` (the tempting cheap fix) would merge two distinct goals
    that collided on an id within the same second, losing a writer's content.

    Goals predating the field lack it and fall through to the unchanged
    ``(created_at, title)`` branch, so this is a NO-OP for every existing goal.
    Mixed-mode (one side carries the nonce, the other is a pre-field snapshot of
    the same goal) degrades to exactly the previous behaviour — no worse than the
    status quo it replaces."""
    if isinstance(g, dict):
        nonce = g.get("alloc_nonce")
        if nonce:
            return ("nonce", nonce)
        ct, ti = g.get("created_at"), g.get("title")
        if ct and ti:
            return ("ct", ct, ti)
        gid = g.get("id")
        if gid:
            return ("id", gid)
    return ("_canon", _canon(g))


def _merge_goals(goals_a, goals_b, asp_num: str, evicted_ids=frozenset()) -> list:
    """Collision-tolerant union of two goals arrays for the SAME aspiration — the
    nested-array analogue of ``_merge_id_keyed_jsonl`` (the rb/guardrail keep-both
    algorithm), which aspirations could not use directly because goals live nested
    inside an aspiration record, not as flat top-level jsonl lines.

    - same content-identity (the SAME logical goal edited on both machines)
      -> field-merged via ``_merge_goal``
    - two DISTINCT goals that collided on a PURE-sequential id ``g-{asp}-{seq}``
      (the decentralized max+1 allocation race: two boxes
      pick the same next id in one eventual-consistency window) -> the
      earlier-``created_at`` keeps the id, the rest are re-assigned the next free
      ``g-{asp}-{seq}``. ZERO content loss — this REPLACES the old id-keyed union
      that field-interleaved the two distinct goals into one franken-record and
      dropped a writer's content (g-115-2147; observed live g-335-34 add-loss,
      g-335-32 update-loss).

    Variant ids (``g-{asp}-{seq}-{letter}``), foreign-aspiration ids, and id-less
    fragments are OUTSIDE this aspiration's sequential space, so they never
    collide — grouped by identity and passed through with their exact id.

    ``evicted_ids`` (g-115-2430) is the union of both sides'
    ``archived_census.evicted_ids`` — the eviction TOMBSTONE set. A goal whose id
    is in it was removed by aspirations-evict-completed and is already counted in
    the census; a live copy arriving from a stale replica is a RESURRECTION
    (guard-1072 slow lane of the g-115-2401 phantom producer: union re-adds it,
    the next evict re-bumps the census, counts inflate). Drop such copies at
    entry. Safe against id REUSE because the mint sites (aspirations.py /
    aspirations_write.py) allocate max+1 over live ∪ evicted ids, so a new goal
    can never legitimately carry an evicted id. Evicted seqs are also excluded
    from displacement re-allocation below for the same reason.

    Symmetric in (a, b): the id-assignment tiebreak is a pure function of content
    (earlier created_at, then canonical-JSON order), and the output is id-sorted,
    so both machines converge byte-identically (the fenced-PUT invariant)."""
    def _seq(gid):
        # The PURE sequential seq of THIS aspiration: g-{asp_num}-{digits}, no
        # trailing -letter variant, not a foreign aspiration. Else None.
        if not isinstance(gid, str):
            return None
        parts = gid.split("-")
        if (len(parts) == 3 and parts[0] == "g"
                and parts[1] == asp_num and parts[2].isdigit()):
            return int(parts[2])
        return None

    def _fmt(n):
        return f"g-{asp_num}-{n:02d}"   # byte-exact to aspirations.py allocation

    combined = [g for g in list(goals_a) + list(goals_b)
                if not (isinstance(g, dict) and g.get("id") in evicted_ids)]

    # 1. Collapse by content identity; field-merge same-identity copies; record
    #    every id each logical goal was seen under (old id + any peer re-id).
    groups: Dict[tuple, dict] = {}
    order: List[tuple] = []
    for g in combined:
        ident = _goal_identity(g)
        grp = groups.get(ident)
        if grp is None:
            groups[ident] = {"rec": g,
                             "ids": {g.get("id") if isinstance(g, dict) else None}}
            order.append(ident)
        else:
            cur = grp["rec"]
            if isinstance(cur, dict) and isinstance(g, dict):
                grp["rec"] = _merge_goal(cur, g)
            else:
                grp["rec"] = cur if _canon(cur) >= _canon(g) else g
            grp["ids"].add(g.get("id") if isinstance(g, dict) else None)

    # 2. Sequential-id goals enter collision resolution at their SMALLEST seq;
    #    everything else (variant / foreign / id-less) passes through unchanged.
    by_pref: Dict[int, List[dict]] = {}
    passthrough: List[dict] = []
    for ident in order:
        grp = groups[ident]
        seqs = sorted({s for s in (_seq(i) for i in grp["ids"]) if s is not None})
        if seqs:
            rec = grp["rec"]
            # A goal seen under MULTIPLE sequential ids (its original id + a peer's
            # re-id of the SAME goal) has a field-merged rec whose `id` is LWW-chosen
            # and may be ANY of those ids -- including one HIGHER than its home (min)
            # seq. If that foreign-seq id rides into the min-seq bucket, the keeper
            # carries an id belonging to a DIFFERENT bucket and collides with THAT
            # bucket's keeper -- two distinct goals sharing one id in a single pass
            # ( fresh-eyes finding). Anchor a multi-seq group to its home id
            # so every keeper's id matches its bucket. Single-seq groups are left
            # verbatim -- no churn of legacy non-canonical g-N-N ids.
            if len(seqs) >= 2 and isinstance(rec, dict):
                rec = dict(rec)
                # Anchor choice ( associativity hardening): when the
                # group carries a displacement tombstone whose home seq is one
                # of the seen ids, the OTHER (higher) id is this goal's SETTLED
                # displacement slot — anchor there so a stale replica replaying
                # the pre-collision copy does not drag the goal back into the
                # contested home bucket and re-displace it to a pair-dependent
                # next-free id (merge(merge(a,b),a) now == merge(a,b) for the
                # collision path). Without a tombstone the higher id is drift
                # of unknown provenance (e.g. a peer's LWW edit) — anchor home
                # (min) exactly as before, so a same-goal id drift can never
                # steal a DISTINCT goal's settled slot ( fixture).
                # Pure function of merged group content -> commutative
                # (guard-907).
                home = _seq(rec.get("displaced_from")) if isinstance(
                    rec.get("displaced_from"), str) else None
                non_home = [s for s in seqs if s != home]
                if home is not None and non_home:
                    # Tombstoned: anchor the LATEST settled displacement slot.
                    # Applies whether or not the home seq is still among the
                    # seen ids — a CHAIN-displaced goal (lost its first slot to
                    # an earlier-created contender) has home outside seqs, and
                    # anchoring min would re-fight a bucket it already lost,
                    # relying on vacated-slot dynamics to land back (fresh-eyes
                    # 2026-07-16 second pass: fragile, breaks with two chained
                    # replays or an adjacent allocation).
                    anchor = max(non_home)
                else:
                    anchor = seqs[0]
                rec["id"] = _fmt(anchor)
                by_pref.setdefault(anchor, []).append(rec)
            else:
                by_pref.setdefault(seqs[0], []).append(rec)
        else:
            passthrough.append(grp["rec"])

    # 3. Resolve id collisions: earlier-created_at keeps the id, the rest are
    #    displaced to fresh sequential ids (symmetric => convergent).
    keepers: List[dict] = []
    displaced: List[dict] = []
    for pid in by_pref:
        recs = by_pref[pid]
        recs.sort(key=lambda r: (str(r.get("created_at") or ""), _canon(r)))
        # Winner keeps its EXISTING id verbatim (byte-faithful): for a real
        # canonical id g-{asp}-{seq:02d} this already equals _fmt(pid), and for a
        # legacy/non-canonical id it avoids churning a stable id. Only a
        # DISPLACED goal — which genuinely needs a fresh id — gets canonical _fmt.
        keepers.append(dict(recs[0]))
        displaced.extend(recs[1:])
    taken = {s for s in (_seq(k.get("id")) for k in keepers) if s is not None}
    # Evicted seqs are allocated-forever: a displaced goal re-id'd onto one
    # would be tombstone-dropped by the NEXT merge ().
    taken |= {s for s in (_seq(i) for i in evicted_ids) if s is not None}
    displaced.sort(key=lambda r: (str(r.get("created_at") or ""), _canon(r)))
    next_free = (max(taken) + 1) if taken else 1
    for rec in displaced:
        while next_free in taken:
            next_free += 1
        rec = dict(rec)
        # Displacement tombstone (): record the contested id this goal
        # LOST, once (first home wins — never overwritten on chained
        # displacement). Step 2's anchor reads it to recognize a prior
        # displacement on re-merge, so a stale replica replaying the
        # pre-collision copy cannot re-fight the bucket and shuffle the goal to
        # a different next-free id (collision re-id was commutative but
        # NON-ASSOCIATIVE without it). Also the audit trail for external
        # references (claims, discovered_by, origin_signal dedup) that still
        # point at the lost id. The same first loss records its moment,
        # displaced_at (); an already-tombstoned goal gains none.
        if not rec.get("displaced_from"):
            rec["displaced_from"] = rec.get("id")
            rec["displaced_at"] = _displacement_stamp(rec)
        rec["id"] = _fmt(next_free)
        # Sorted-key emission at the moment the record gains a new key — the
        # same self-healing convention as _commutative_key_order, so a later
        # re-merge against a stale (tombstone-less) copy canonicalizes to
        # exactly these bytes (fixpoint), instead of leaving the settled bytes
        # in stamped-append order that the replay's sort can never reproduce.
        rec = {k: rec[k] for k in sorted(rec)}
        keepers.append(rec)
        taken.add(next_free)
        next_free += 1

    # 4. Deterministic id-then-content order for the byte-identical result.
    result = keepers + passthrough
    result.sort(key=lambda g: (str(g.get("id") if isinstance(g, dict) else "") or "",
                               _canon(g)))
    return result


def _merge_archived_census(a_census, b_census):
    """Merge two ``archived_census`` dicts with per-field semantics ( —
    the fix for the g-115-2401 census phantom producer, guard-1153: counters in
    record-merge handlers need EXPLICIT merge semantics, never the opaque-LWW
    default; the old LWW-by-``last_selected`` ride-along reverted census repairs
    within ~81min on hot aspirations because ``last_selected`` is bumped by
    SELECTION, uncorrelated with census mutation).

      - ``evicted_ids`` : per-status goal-id SET UNION (commutative, idempotent,
        associative; sorted deduped lists for the byte-identical result). Ids
        are the post-cutover census ground truth AND the resurrection tombstone
        consumed by _merge_goals.
      - ``evicted_origin_signals`` : per-close-day SET UNION, then the writer's
        retention re-applied (g-378-17686).
      - ``evicted_by_closer_role`` : per-role goal-id SET UNION, exactly as
        ``evicted_ids`` (g-375-38). A canonical-max pick would keep one box's
        dict whole and drop every role entry only the other box wrote.
      - ``by_status``   : the FROZEN legacy count baseline. Per-status MIN when
        both sides carry the key (post-cutover only census REPAIRS mutate it,
        and repairs SHRINK — min converges to the most-repaired value, so a
        repair survives a stale peer instead of reverting). A key on one side
        only is kept verbatim (absent = no opinion, NOT zero — else any merge
        against a pre-census copy would zero the baseline). Mixed-fleet
        old-code increments get min'd away: a bounded, conservation-safe
        undercount, accepted by design.
      - other keys (``census_note``...) : deterministic canonical-max pick.

    Returns None when neither side has a census (key stays absent). Output keys
    sorted for byte determinism."""
    a = a_census if isinstance(a_census, dict) else None
    b = b_census if isinstance(b_census, dict) else None
    if a is None and b is None:
        return None
    if a is None or b is None:
        out = dict(a if a is not None else b)
        for key in _CENSUS_ID_SET_KEYS:   # normalize shape even on the one-sided path
            ids = out.get(key)
            if isinstance(ids, dict):
                out[key] = {
                    s: sorted({str(x) for x in v})
                    for s, v in sorted(ids.items()) if isinstance(v, list) and v}
        return {k: out[k] for k in sorted(out)}
    out = {}
    for key in _CENSUS_ID_SET_KEYS:
        ids_a = a.get(key) if isinstance(a.get(key), dict) else {}
        ids_b = b.get(key) if isinstance(b.get(key), dict) else {}
        merged_ids = {}
        for s in set(ids_a) | set(ids_b):
            va = ids_a.get(s) if isinstance(ids_a.get(s), list) else []
            vb = ids_b.get(s) if isinstance(ids_b.get(s), list) else []
            u = sorted({str(x) for x in va} | {str(x) for x in vb})
            if u:
                merged_ids[s] = u
        if merged_ids:
            out[key] = {s: merged_ids[s] for s in sorted(merged_ids)}
    if ORIGIN_SIGNAL_KEY in out:   # the union re-applies the writer's bound (rb-3786)
        out[ORIGIN_SIGNAL_KEY] = prune_origin_signal_days(out[ORIGIN_SIGNAL_KEY])
    bs_a = a.get("by_status") if isinstance(a.get("by_status"), dict) else {}
    bs_b = b.get("by_status") if isinstance(b.get("by_status"), dict) else {}
    merged_bs = {}
    for s in set(bs_a) | set(bs_b):
        vals = []
        for src in (bs_a, bs_b):
            if s in src:
                try:
                    vals.append(max(0, int(src[s])))
                except (TypeError, ValueError):
                    continue
        if vals:
            merged_bs[s] = min(vals)
    if merged_bs or "by_status" in a or "by_status" in b:
        out["by_status"] = {s: merged_bs[s] for s in sorted(merged_bs)}
    for k in sorted(set(a) | set(b)):
        if k in _CENSUS_ID_SET_KEYS or k == "by_status":
            continue
        va, vb = a.get(k), b.get(k)
        if va is None:
            out[k] = vb
        elif vb is None:
            out[k] = va
        else:
            out[k] = va if _canon(va) >= _canon(vb) else vb
    return {k: out[k] for k in sorted(out)}


# Aspiration-level keys that get their own both-sides-aware merge inside
# _merge_aspiration_record; the one-sided-key preservation there must not
# pre-empt them (each already reads from BOTH a and b).
_ASP_EXPLICIT_MERGE = ("archived_census", "goals", "selection_count",
                       "sessions_active")
# Set-once aspiration scalars: written once and cleared by no writer, so a
# merge must never transition them set -> null ().
_ASP_SET_ONCE = ("functionally_complete_at",)


def _merge_aspiration_record(a: dict, b: dict) -> dict:
    """Merge two records of the SAME aspiration id. Base = newer-``last_selected``
    snapshot (LWW for opaque aspiration-level fields present on BOTH sides), then:
      - one-sided keys    : a field present on exactly ONE side is KEPT, not
        dropped by the base-pick (g-115-4163 — last_selected is bumped by the
        selection path alone, so off-path scalars are invisible to the ordering
        deciding their survival). Generalizes the same lose-side fix
        _merge_archived_census got for its own lane in g-115-2430.
      - _ASP_SET_ONCE     : never allowed to transition set -> null via a merge
      - archived_census   : explicit per-field semantics — evicted_ids UNION,
        legacy by_status MIN, never LWW (_merge_archived_census, g-115-2430).
        Also fixes the latent lose-side loss lane: a census present only on the
        LWW-losing side previously vanished entirely.
      - goals             : union by goal id (_merge_goal on same-id clashes),
        minus both sides' evicted_ids (resurrection tombstone)
      - selection_count / sessions_active : numeric MAX (monotonic)
      - progress          : DERIVED, so never taken from a side. It is re-derived
        from the merged record with _goal_census.derive_progress, the body
        aspirations.recompute_progress writes, and only when a side carried one
        (g-306-532)
      - key order         : canonicalized when the sides' key sequences
        diverged (_commutative_key_order, g-115-2355 full-tie corner)
    Goals sorted by identity for the byte-identical result commutativity needs."""
    win, _lose = _order_by_ts(a, b, "last_selected")
    out = dict(win)
    # Aspiration-level fields present on only ONE side survive the base-pick
    # (). ``out = dict(win)`` alone drops them wholesale: last_selected
    # is advanced by the SELECTION path ONLY, so a scalar written by any other
    # path (completion review, cross-world injection, plateau/friction marks) is
    # invisible to the ordering that decides its survival — and on a TIE
    # _order_by_ts falls to a content tiebreak that the side LACKING the field
    # can win. Generalizes the one-sided-key preservation _merge_archived_census
    # already does for its own lane ( — "a census present only on the
    # LWW-losing side previously vanished entirely").
    # Deliberately NOT generalized: when a key is on BOTH sides the existing LWW
    # base-pick stands. Lifting the census helper's _canon byte-order tiebreak up
    # to this granularity is exactly the cross-granularity transplant guard-1153
    # forbids. Commutative by construction — a one-sided key has one candidate.
    for k in sorted(set(a) | set(b)):
        if k not in out and k not in _ASP_EXPLICIT_MERGE:
            out[k] = a[k] if k in a else b[k]
    # A merge is not a mutation, so it must never CLEAR a field no writer clears.
    # functionally_complete_at has exactly one writer (aspirations-complete-review,
    # which only ever SETS it) and one reader (precheck-eval's one-time-fire
    # guard), so a merge-induced set -> null silently re-arms that guard. Reached
    # only when the WINNER's value is None, so the loser holds the sole candidate.
    for k in _ASP_SET_ONCE:
        if out.get(k) is None:
            keep = a.get(k) if a.get(k) is not None else b.get(k)
            if keep is not None:
                out[k] = keep
    census = _merge_archived_census(a.get("archived_census"),
                                    b.get("archived_census"))
    if census is not None:
        out["archived_census"] = census
    # Garbage-tolerant: a one-sided census passes through with its shape only
    # normalized when well-formed, so a hand-corrupted evicted_ids (non-dict,
    # or non-list bucket) must degrade to "no tombstones", never crash the
    # store merge (fresh-eyes-code  finding).
    _ids = (census or {}).get("evicted_ids")
    evicted = frozenset(
        str(gid)
        for vals in (_ids.values() if isinstance(_ids, dict) else ())
        if isinstance(vals, list)
        for gid in vals)
    # Goals unioned with concurrent-allocation collision tolerance: two DISTINCT
    # goals that raced to the same g-{asp}-{seq} id are BOTH kept (loser re-id'd),
    # not field-interleaved into one franken-record (). asp_num scopes
    # the re-id sequence to this aspiration.
    asp_num = str(out.get("id", "")).replace("asp-", "")
    out["goals"] = _merge_goals(a.get("goals") or [], b.get("goals") or [],
                                asp_num, evicted_ids=evicted)
    for f in ("selection_count", "sessions_active"):
        nums = [v for v in (a.get(f), b.get(f))
                if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if nums:
            out[f] = max(nums)
    # progress is DERIVED: every writer recomputes it from goals + archived_census
    # + initial_goal_count. The goals above are unioned from BOTH sides, but
    # progress rode the base pick (newer last_selected, or the content tiebreak
    # on a tie), so it could describe goals the merged record no longer has.
    # Replaying fcefb5bed8's inputs, a clean merge landed 's stale 375
    # beside goals that derive 377. Re-derive it from the merged record (rb-3399:
    # union by id, then RECOMPUTE, never choose a side). The result is commutative
    # because every input is already merged commutatively. A merge is not a
    # writer, so a record with no progress on either side gains none.
    if "progress" in out:
        out["progress"] = _derive_progress(out)
    return _commutative_key_order(a, b, out)


def merge_aspirations(local: bytes, remote: bytes) -> bytes:
    """Union two aspirations.jsonl blobs by aspiration id (goals unioned by goal
    id within — see _merge_aspiration_record / _merge_goal). An aspiration on ONE
    side is kept; the SAME id on both is field-merged. Output sorted by aspiration
    id for the byte-identical result the fenced PUT / commutativity relies on.

    A UNION CANNOT REPRESENT A DELETE, AND THAT IS DELIBERATE HERE — the remedy
    lives OUTSIDE this function (g-115-6486). Archival removes the record from
    aspirations.jsonl and appends it to aspirations-archive.jsonl, so a peer that
    has not seen the removal re-adds its pre-archival copy PRISTINE on the next
    sync (goals back to pending, no outcome_note). This is the resurrection class
    guard-1816 warns about ("a merge handler is a valid cure only for an
    APPEND-ONLY store"), and aspirations.jsonl genuinely has a removal path.

    Why it is not fixed IN here: a handler's signature is (local, remote) -> bytes
    for ONE file (see merge_handler_for), so it can never see the archive that
    holds the tombstone. Representing the delete in-band would mean tombstone
    LINES in the live queue plus a skip in every reader of the fleet's primary
    work queue. Instead the ARCHIVE is the tombstone store and reconciliation runs
    where cross-file reads are legal: _aspirations_resurrection.classify (the
    predicate SSOT) applied by the daemon's archive_sweep ->
    _reconcile_resurrected, invoked from aspirations-archive.sh on the reducer's
    consolidation cadence, with aspirations-resurrection-scan.py as the read-only
    /verify-learning detector over the same predicate.

    DO NOT TRANSFER THE PIPELINE PRECEDENT HERE. _PIPELINE_STAGE_RANK (~40 lines
    below) makes archival monotonic so a peer's metadata bump cannot revert a
    resolution, and an aspiration status rank looks like the obvious analogue. It
    is not: a hypothesis lifecycle is monotonic BY DESIGN, while an aspiration may
    legitimately REOPEN — _check_not_archived permits modifying a live copy whose
    id is also in the archive, and classify() exempts exactly that case as
    ``post_archive_work``. A rank making retired/completed dominate active would
    force every reopened aspiration back to terminal on the next sync, silently
    and on every box. Measured 2026-08-17 (a fleet box): asp-328 is live=active /
    archive=completed with non-terminal goals inside — it is the ONLY remaining
    live/archive overlap and a rank would revert it.

    Scope of the damage, established by MUTATION rather than by reasoning (the
    rank was implemented, the pins run, and the file restored byte-identically):
    the rank inverts the aspiration's STATUS only. Its `goals` SURVIVE, because
    _merge_aspiration_record unions them over BOTH arguments —
    _merge_goals(a.goals, b.goals) — independent of which side won the base pick.
    An earlier draft of this paragraph asserted the reopen's in-flight goals were
    lost along with the status; that was plausible and false, and the mutation is
    what caught it. The status inversion alone is disqualifying (a reopened
    aspiration reading `completed` is invisible to the selector), so the refusal
    stands on its own — but do not repeat the goal-loss claim.
    Pinned by tests/test_merge_aspirations_reopen_not_monotonic.py, where exactly
    ONE of the five assertions discriminates against the rank."""
    by_key: Dict[object, object] = {}
    for rec in _parse_jsonl(local) + _parse_jsonl(remote):
        k = (("id", rec["id"]) if isinstance(rec, dict) and rec.get("id")
             else ("_canon", _canon(rec)))
        cur = by_key.get(k)
        if cur is None:
            by_key[k] = rec
        elif isinstance(cur, dict) and isinstance(rec, dict) and k[0] == "id":
            by_key[k] = _merge_aspiration_record(cur, rec)
        else:
            by_key[k] = cur if _canon(cur) >= _canon(rec) else rec
    ordered = [by_key[k] for k in sorted(by_key, key=lambda t: (t[0], _canon(t[1])))]
    return _dump_jsonl(ordered)


# --- pipeline.jsonl / pipeline-archive.jsonl : union by content-derived id ---
# ( / rb-2849 — BRD P0, the fleet wedge.) Hypothesis records
# are EDITED IN PLACE (stage moves via pipeline-move, outcome/reflected/
# surprise set by review-hypotheses), so the append-only LINE-UNION would
# resurrect superseded versions as duplicate ids; the correct reconcile is
# union-by-id + field-merge of same-id copies. Ids are CONTENT-DERIVED
# (YYYY-MM-DD_slug — pipeline.py ID_RE), never allocated from a sequence, so
# the rb/guard concurrent-allocation collision-reid does NOT apply here: two
# machines minting the SAME id authored the same-day/same-slug hypothesis and
# field-merging them is semantically right. Byte-exact: both writers —
# pipeline.py via _fileops.locked_*_jsonl and mind_api pipeline_write.py
# _atomic_write_jsonl — emit json.dumps(rec, ensure_ascii=True) + "\n"
# (== _dump_jsonl). Verified per-store by reading each writer (rb-245).

# Monotonic lifecycle rank: a record only moves FORWARD (pipeline-move
# transitions: discovered->active, active->measurement-pending,
# measurement-pending->resolved|archived, resolved->archived). The
# further-along side is the merge base so a peer's concurrent metadata bump
# can never revert a resolution. Unknown/missing stage ranks lowest.
_PIPELINE_STAGE_RANK = {
    "discovered": 0, "active": 1, "measurement-pending": 2,
    "resolved": 3, "archived": 4,
}
# Monotonic timestamps — only advance; strictly-newer wins independent of base.
_PIPELINE_NEWER_FIELDS = ("last_reviewed", "outcome_date", "reflected_date")
# Resolution facts — written once at resolve time; a set value dominates null.
_PIPELINE_SET_DOMINATES_FIELDS = (
    "outcome", "surprise", "experience_ref", "outcome_detail")

# --- a member's forget / undo of a hypothesis: ordered by EVENT ( u7a) ----------
# knowledge-edit-apply.py forgets a hypothesis by stamping forgotten_at and blanking the
# statement (claim, title), and undoes it by stamping restored_at FIRST, putting the statement
# back, and clearing forgotten_at LAST. The base rule below cannot carry either. It picks by
# stage and then by content, so a stale copy that was further along, or sorted greater, brought
# the original statement back under the marker (2 of 4 probe statements, measured). A copy whose
# marker was cleared holds no trace of the forget, and the side-only union would put a stale
# marker back on it, so a stale copy that still held the forget beat the undo just the same.
# The statement and the two stamps are therefore ONE group, taken whole from the copy whose
# event is later and never mixed field by field, so a merge can only produce a state a writer
# itself passed through. The group's order is a function of its content alone, which is what
# keeps the fold associative: the winner of any set of copies is the greatest, however folded.
_FORGET_GROUP = tuple(_item_text_fields("hypothesis")) + (_FORGOTTEN_FIELD, _RESTORED_FIELD)


def _forget_event(rec: dict) -> tuple:
    """Where one copy stands in a member's forget/undo history, as a tuple that sorts a copy
    higher the further along it is. A record nobody forgot sorts under every record somebody did.

    - the later of the two stamps (whole-second ISO, so text order is time order);
    - hidden: the forget is the latest event. A tie hides, so when two boxes forget and undo in
      the same second the member's forget stands;
    - cleared: the marker is gone. That is how a finished undo differs from one that has stamped
      restored_at and not yet cleared the marker, which carry the SAME stamp;
    - the group's canonical form, so equal events still pick one copy from content alone and
      never by which side was local (guard-907).
    """
    forgot = _ts_key(rec.get(_FORGOTTEN_FIELD))
    restored = _ts_key(rec.get(_RESTORED_FIELD))
    group = {name: rec[name] for name in _FORGET_GROUP if name in rec}
    return (max(forgot, restored), 1 if forgot and forgot >= restored else 0,
            0 if forgot else 1, _canon(group))

# --- replay_metadata: field-wise, never whole-from-base () --------
# A pipeline record's replay_metadata is a NESTED dict. _merge_pipeline_record
# took it WHOLE from the content-tiebreak base, and a copy carrying
# encoded_via_chronic serializes as '{"encoded_via_chronic": true, ...' which
# sorts UNDER a flagless copy's '{"last_replayed": ...' ('e' < 'l'), so the
# flagged copy was never the base and the flag was silently dropped;
# replay_count could likewise regress when a stale-but-canon-greater copy won.
# Mirrors _merge_counters: union keys, explicit per-field semantics, nested key
# order canonicalized on divergence (these dicts serialize inside their parent
# record, so their insertion order reaches the bytes — guard-1153 / guard-907).
_REPLAY_META_NEWER_FIELDS = ("last_replayed", "next_review_date")


def _replay_count_int(v) -> int:
    """replay_count is an int on new records and a string ('3') on some
    historical ones; coerce for a numeric MAX. Missing/garbage sorts oldest
    (-1) so any real count dominates."""
    try:
        return int(v)
    except (TypeError, ValueError):
        return -1


def _merge_replay_metadata(a: dict, b: dict) -> dict:
    """Commutative, idempotent field-wise merge of two replay_metadata dicts
    (g-115-10679):
      - replay_count:            numeric MAX (int-coerced; a counter only grows)
      - last_replayed /
        next_review_date:        strictly-newer wins
      - encoded_via_chronic:     True dominates (a set flag is monotonic)
      - reconsolidation_updates: list union (order kept when identical, else
                                 canon-sorted so the bytes converge)
      - every other key:         union; divergent scalars break to canon-greater
    Symmetric in (a, b); nested key order canonicalized on divergence."""
    out = dict(a)
    for k, vb in b.items():
        if k not in out:
            out[k] = vb
            continue
        va = out[k]
        if k == "replay_count":
            ia, ib = _replay_count_int(va), _replay_count_int(vb)
            out[k] = (va if _canon(va) >= _canon(vb) else vb) if ia == ib \
                else (va if ia > ib else vb)
        elif k in _REPLAY_META_NEWER_FIELDS:
            out[k] = va if (_newer(va, vb) or va == vb) else vb
        elif k == "encoded_via_chronic":
            out[k] = bool(va) or bool(vb)
        elif k == "reconsolidation_updates" \
                and isinstance(va, list) and isinstance(vb, list):
            if va == vb:
                out[k] = va
            else:
                seen: Dict[str, object] = {}
                for item in va + vb:
                    seen.setdefault(_canon(item), item)
                out[k] = [seen[c] for c in sorted(seen)]
        elif va != vb:
            out[k] = va if _canon(va) >= _canon(vb) else vb
    return _commutative_key_order(a, b, out)


def _merge_pipeline_record(a: dict, b: dict) -> dict:
    """Commutative merge of two records of the SAME hypothesis id, edited on
    both machines. Base = the further-along side by stage rank (the lifecycle
    is monotonic — a resolution/archival must never be reverted by a peer's
    concurrent metadata bump), content tiebreak on equal rank. Then:
      - side-only fields: unioned (a field present on one side is never lost)
      - outcome / surprise / experience_ref / outcome_detail:
        set-dominates-null (both set -> the base's stands, deterministically)
      - reflected: True dominates (the reflect flag is monotonic)
      - last_reviewed / outcome_date / reflected_date: strictly-newer wins
      - formed_date: OLDER wins (stable formation timestamp)
      - replay_metadata: merged FIELD-WISE (_merge_replay_metadata), never
        taken whole from the content-tiebreak base (g-115-10679) — otherwise a
        flagless copy that sorts first drops encoded_via_chronic and regresses
        replay_count
      - claim / title / forgotten_at / restored_at: ONE group, taken whole from the copy whose
        member forget/undo event is later (_forget_event, g-335-1726 u7a). A record neither
        side of which was ever forgotten skips this and merges exactly as before.
      - key order: canonicalized when the sides' key sequences diverged
        (_commutative_key_order, g-115-2355 — the equal-rank canon tiebreak
        otherwise picks the FIRST ARG between value-identical order-divergent
        copies, which a 3-participant merge-order asymmetry can manufacture
        from two concurrent distinct-field adds).
    Every rule is a symmetric function of (a, b) -> both machines converge."""
    ra = _PIPELINE_STAGE_RANK.get(a.get("stage"), -1)
    rb = _PIPELINE_STAGE_RANK.get(b.get("stage"), -1)
    if ra != rb:
        win, lose = (a, b) if ra > rb else (b, a)
    else:
        win, lose = (a, b) if _canon(a) >= _canon(b) else (b, a)
    out = dict(win)
    for k, v in lose.items():
        if k not in out:
            out[k] = v
    for f in _PIPELINE_SET_DOMINATES_FIELDS:
        if out.get(f) is None and lose.get(f) is not None:
            out[f] = lose[f]
    if bool(a.get("reflected")) or bool(b.get("reflected")):
        out["reflected"] = True
    for f in _PIPELINE_NEWER_FIELDS:
        va, vb = a.get(f), b.get(f)
        if va is None and vb is None:
            continue
        out[f] = va if (_newer(va, vb) or va == vb) else vb
    fa, fb = a.get("formed_date"), b.get("formed_date")
    if fa is not None and fb is not None:
        out["formed_date"] = fb if _newer(fa, fb) else fa
    # : replay_metadata merges field-wise from BOTH sides, overriding
    # the whole-from-base value set by `out = dict(win)`, so encoded_via_chronic
    # is never lost and replay_count never regresses. Runs whenever either side
    # carries the dict (the side-only union above already copied a one-sided one
    # into out; this re-derives it symmetrically).
    ma, mb = a.get("replay_metadata"), b.get("replay_metadata")
    if isinstance(ma, dict) or isinstance(mb, dict):
        out["replay_metadata"] = _merge_replay_metadata(
            ma if isinstance(ma, dict) else {},
            mb if isinstance(mb, dict) else {})
    #  u7a: the forget/undo group is decided by its own event, after the base rules,
    # which would otherwise take it whole from the base or union a cleared marker back from the
    # other side. A key the winner lacks is dropped, and one it has keeps its place in `out`.
    ea, eb = _forget_event(a), _forget_event(b)
    if ea[0] or eb[0]:
        winner = a if ea >= eb else b
        for name in _FORGET_GROUP:
            if name in winner:
                out[name] = winner[name]
            else:
                out.pop(name, None)
    return _commutative_key_order(a, b, out)


def merge_pipeline(local: bytes, remote: bytes) -> bytes:
    """Union two pipeline JSONL blobs (pipeline.jsonl and pipeline-archive.jsonl
    share the record shape) by hypothesis id — a record on ONE side is kept;
    the SAME id on both is field-merged (_merge_pipeline_record). Output sorted
    by id (YYYY-MM-DD_slug sorts chronologically) for the byte-identical result
    the fenced PUT / commutativity relies on.

    Cures the 2026-07-04..06 fleet wedge (g-115-1787 / rb-2849): the
    ~530KB NON-multipart pipeline.jsonl hit _overwrite_decision's "no_clobber"
    with no registered handler, so the stale IfMatch fence 412'd every
    hypothesis add/resolve/reflected write DETERMINISTICALLY until daemon
    restart — bdab36ab cured only the MULTIPART branch of the same freeze.

    CONTENT-SORTED FOLD (not encounter-ordered): the live pipeline-archive.jsonl
    already carries duplicate-id lines WITHIN one file (5 byte-identical groups
    from historical re-appends — 2026-07-07 probe), so a single id can
    contribute 3+ copies across the two sides. A pairwise fold in encounter
    order would make the result depend on the (local, remote) argument order
    unless _merge_pipeline_record were associative — instead each id's copies
    are folded in canonical-content order, making the output a function of the
    record SET alone (commutative + idempotent by construction; identical
    duplicate lines collapse for free)."""
    by_key: Dict[object, List[dict]] = {}
    for rec in _parse_jsonl(local) + _parse_jsonl(remote):
        k = (("id", rec["id"]) if isinstance(rec, dict) and rec.get("id")
             else ("_canon", _canon(rec)))
        by_key.setdefault(k, []).append(rec)
    merged: Dict[object, object] = {}
    for k, copies in by_key.items():
        copies = sorted(copies, key=_canon)
        if k[0] == "id" and all(isinstance(c, dict) for c in copies):
            out = copies[0]
            for c in copies[1:]:
                out = _merge_pipeline_record(out, c)
            merged[k] = out
        else:
            merged[k] = copies[-1]  # largest-canon (content tiebreak)
    ordered = [merged[k] for k in sorted(merged, key=lambda t: (t[0], _canon(t[1])))]
    return _dump_jsonl(ordered)


# --- spark-questions.jsonl : union by stable text identity -------------------
# (rb-2849 — frozen alongside pipeline.jsonl on a fleet box.) Records are EDITED IN
# PLACE (times_asked/sparks_generated counter bumps, status retire, candidate
# -> question promotion), so line-union would duplicate. The union is keyed on
# the question TEXT — the stable human-authored identity that survives promote
# (spark_questions_write.promote REWRITES id sq-cNN -> sq-NNN and type
# candidate -> question but keeps text), so a promoted copy and its stale
# candidate twin collapse to ONE record instead of resurrecting the candidate.
# Byte-exact: all three writers (CLI spark-questions.py via
# _fileops.locked_modify_jsonl, the generic daemon store endpoint, and the
# bespoke spark_questions_write increment/promote) emit
# json.dumps(rec, ensure_ascii=True) + "\n" (== _dump_jsonl). rb-245-verified.

_SPARK_COUNTER_FIELDS = ("times_asked", "sparks_generated")


def _spark_identity(rec: dict) -> str:
    """Stable cross-machine identity of a spark record: its question text.
    Set at creation, stable under every edit (counter bumps, retire) AND under
    promotion (which rewrites id + type but never text). Two DISTINCT records
    sharing the exact text is implausible — a duplicate question IS the same
    question — so keying on text never false-splits in practice."""
    return str(rec.get("text") or "")


def _merge_spark_record(a: dict, b: dict) -> dict:
    """Field-merge two records sharing text identity. Commutative.
      - candidate vs question: the QUESTION side wins wholesale — promotion is
        monotonic, and promote deliberately RESET the counters, so the stale
        candidate twin's fields must not bleed back in (it carries none anyway).
      - same type: times_asked / sparks_generated -> per-counter MAX
        (grow-only); yield_rate is DERIVED -> recomputed from the merged
        counters (matches cmd_increment — a blind MAX would overstate it);
        status: retired dominates (a retire is deliberate + monotonic);
        everything else: content-tiebreak base + side-only field union;
        key order canonicalized on diverged key sequences
        (_commutative_key_order, g-115-2355 full-tie corner). The wholesale
        early returns need no routing — they emit ONE side's dict chosen by
        CONTENT (type / canon), identical from either arg order."""
    ta, tb = a.get("type"), b.get("type")
    if ta != tb:
        if ta == "question":
            return dict(a)
        if tb == "question":
            return dict(b)
        return dict(a) if _canon(a) >= _canon(b) else dict(b)
    win, lose = (a, b) if _canon(a) >= _canon(b) else (b, a)
    out = dict(win)
    for k, v in lose.items():
        if k not in out:
            out[k] = v
    for f in _SPARK_COUNTER_FIELDS:
        nums = [v for v in (a.get(f), b.get(f))
                if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if nums:
            out[f] = max(nums)
    if "retired" in (a.get("status"), b.get("status")):
        out["status"] = "retired"
    if out.get("type") == "question" and "yield_rate" in out:
        out["yield_rate"] = round(
            out.get("sparks_generated", 0) / max(out.get("times_asked", 0), 1), 4)
    return _commutative_key_order(a, b, out)


def _spark_family(rec: dict):
    """(family_tag, id_format) for a spark record — candidates and questions
    allocate ids from SEPARATE sequences (next_id_for_prefix: sq-001.. 3-pad
    for questions, sq-c01.. 2-pad for candidates), so a displaced record must
    be re-id'd within its OWN family to stay byte-shaped like a minted id."""
    if rec.get("type") == "candidate" or str(rec.get("id") or "").startswith("sq-c"):
        return "candidate", lambda n: f"sq-c{n:02d}"
    return "question", lambda n: f"sq-{n:03d}"


def _spark_int_id(rec: dict):
    """Numeric tail of a spark id within its family (sq-7 / sq-007 -> 7,
    sq-c12 -> 12), or None for a malformed/missing id."""
    rid = str(rec.get("id") or "")
    family, _fmt = _spark_family(rec)
    prefix = "sq-c" if family == "candidate" else "sq-"
    if rid.startswith(prefix):
        tail = rid[len(prefix):]
        if tail.isdigit():
            return int(tail)
    return None


def merge_spark_questions(local: bytes, remote: bytes) -> bytes:
    """Union two spark-questions.jsonl blobs keyed by STABLE text identity
    (survives candidate->question promotion — the promoted copy and its stale
    candidate twin collapse to one record), field-merged via
    _merge_spark_record. A true id collision (two DISTINCT texts under one id —
    concurrent allocation under a cross-machine lock stale-break) is re-id'd:
    the smaller-canon record keeps the contested id, the displaced one gets the
    next free id in ITS OWN family (questions sq-{n:03d}, candidates
    sq-c{n:02d} — matching next_id_for_prefix's zero-pad, which reproduces
    every on-disk id byte-for-byte). Zero data loss. Output sorted questions-
    then-candidates, numeric within family, for the byte-identical result the
    fenced PUT / commutativity relies on."""
    combined = _parse_jsonl(local) + _parse_jsonl(remote)

    # 1. Collapse by text identity; field-merge same-identity copies. Folded
    #    in canonical-content order (NOT encounter order) so the result is a
    #    function of the record SET alone — commutative regardless of the
    #    (local, remote) argument order even when one side carries duplicate
    #    copies (same hardening as merge_pipeline's content-sorted fold).
    raw_groups: Dict[str, List[dict]] = {}
    for rec in combined:
        raw_groups.setdefault(_spark_identity(rec), []).append(rec)
    groups: Dict[str, dict] = {}
    for ident, copies in raw_groups.items():
        copies = sorted(copies, key=_canon)
        out = dict(copies[0])
        for c in copies[1:]:
            out = _merge_spark_record(out, c)
        groups[ident] = out

    # 2. Bucket merged records by (family, final id) to detect true collisions.
    by_id: Dict[tuple, List[dict]] = {}
    for rec in groups.values():
        fam, _fmt = _spark_family(rec)
        by_id.setdefault((fam, _spark_int_id(rec)), []).append(rec)

    # 3. Resolve collisions per family: smallest-canon keeps the contested id;
    #    the rest (and any id-less record) get the next free numeric id in
    #    their family. Symmetric => both machines converge.
    keepers: List[tuple] = []      # (family, int_id, rec)
    displaced: List[tuple] = []    # (family, rec)
    taken: Dict[str, set] = {"question": set(), "candidate": set()}
    for (fam, iid) in by_id:
        recs = sorted(by_id[(fam, iid)], key=_canon)
        if iid is None:
            displaced.extend((fam, r) for r in recs)
            continue
        keepers.append((fam, iid, recs[0]))
        taken[fam].add(iid)
        displaced.extend((fam, r) for r in recs[1:])
    displaced.sort(key=lambda t: (t[0], _canon(t[1])))
    next_free = {"question": 1, "candidate": 1}
    for fam, rec in displaced:
        _same_fam, fmt = _spark_family(rec)
        n = max(next_free[fam], (max(taken[fam]) + 1) if taken[fam] else 1)
        while n in taken[fam]:
            n += 1
        rec = dict(rec)
        rec["id"] = fmt(n)
        keepers.append((fam, n, rec))
        taken[fam].add(n)
        next_free[fam] = n + 1

    keepers.sort(key=lambda t: (0 if t[0] == "question" else 1, t[1]))
    return _dump_jsonl([rec for _fam, _n, rec in keepers])


# --- append-only logs : commutative LINE-UNION (NO field-merge) --------------
# The LARGEST both-diverged freeze class by CONFLICT-skip volume (spawn.log
# 2026-07-03: evolution-log 362, productivity-snapshots 341, gate-firings 157,
# coordination 61, trigger-firings 30, sweep-metrics 32-48 each). Every one of
# these stores is APPEND-ONLY: writers only ever APPEND a record (via
# _fileops.locked_append_jsonl / locked_append_jsonl_with_allocator, or board.py
# whose header states "append-only -- never edited or deleted"), and the ONLY
# rewrites (jsonl_hygiene cap/rotate/archive, trigger_firings _enforce_cap) DROP
# or ARCHIVE whole OLD lines -- they never MUTATE a record in place. So a record
# is immutable once written and two non-identical lines are always DISTINCT
# events, never two edits of one logical record. THAT is why the id-keyed
# field-merge (reasoning-bank/guardrails) would be WRONG here (it would collapse
# two distinct events sharing an id, and these logs have no stable id anyway) and
# a plain line-union is right: the both-diverged reconcile is the UNION of both
# sides' lines with the already-synced baseline prefix collapsed. Verified
# append-only PER-STORE by reading each writer (rb-245 -- never assumed from the
# name). The field-yaml stores named in the same  audit
# (module-health.yaml, _tree.yaml, aspirations-meta.json) are a DISTINCT shape
# and are deliberately NOT handled here (separate follow-up). .
# `logged_at` APPENDED LAST, deliberately (). Lookup is FIRST-PRESENT
# in tuple order, so appending can only change records that currently resolve to
# "" -- it cannot reorder any store that already matches an earlier field. That
# makes it a strictly narrowing change rather than a re-ordering of the existing
# registered logs. Added because desync-warnings.jsonl stamps `logged_at` and
# nothing else: registering it without this would have merged CORRECTLY and
# commutatively while silently sorting the merged log by canonical JSON instead
# of chronologically -- and chronological order is what jsonl_hygiene's
# "keep newest" cap/rotate depends on, so a cap wired later would have trimmed
# the wrong records. Measured: every `logged_at` writer in the tree emits an ISO
# timestamp (%Y-%m-%dT%H:%M:%S); there is no non-timestamp use.
_LOG_TS_FIELDS = ("ts", "timestamp", "date", "at", "created_at", "created", "set_at",
                  "logged_at")


def _log_ts(rec) -> str:
    """First-present timestamp field of an append-only log record, as a string
    (empty when none -> sorts first). Used ONLY to keep the merged log in
    CHRONOLOGICAL order -- the order writers append in, and the order
    jsonl_hygiene's cap/rotate 'keep newest' trim depends on -- NEVER as a record
    identity. Field coverage spans the stamps these logs actually use: ``ts``
    (gate-firings, productivity-snapshots, trigger-firings), ``timestamp`` (board
    channels), ``date`` (evolution-log). Mirrors jsonl_hygiene._ts field intent."""
    if isinstance(rec, dict):
        for f in _LOG_TS_FIELDS:
            v = rec.get(f)
            if v:
                return str(v)
    return ""


def _order_ts(rec) -> str:
    """The merge's SORT stamp: ``_log_ts``, else a sidecar receipt's ``read_at``.

    It orders and never dates. ``read_at`` must stay out of _LOG_TS_FIELDS: a
    DATED record is eligible for _front_evicted_lines' cut (g-358-119, guard-7566)
    and the -reads sidecars keep the plain union. Left to _canon alone they sorted
    with every ``"kind": "handled"`` row ahead of every shown row (sort_keys puts
    ``kind`` before ``msg_id``), so a keep-newest rotation archived the NEWEST
    receipts first and the posts they answered re-surfaced (g-115-14054)."""
    stamp = _log_ts(rec)
    if not stamp and isinstance(rec, dict) and rec.get("read_at"):
        return str(rec["read_at"])
    return stamp


def _parse_jsonl_lossy(data: bytes) -> Tuple[List[dict], List[str]]:
    """Torn-line-tolerant parse for APPEND-ONLY logs ONLY ().

    A torn half-line (a truncated append — the write was interrupted mid-line)
    is unrecoverable half-data for an append-only log: the complete record
    either synced to the other side before the tear (the union keeps it) or
    never fully landed anywhere (nothing complete exists to preserve). The
    strict ``_parse_jsonl`` raises on such a line, which wedges the union lane
    forever (``_merge_reconcile_put`` wraps the handler raise in ConflictError
    and every sweep retries into the same torn bytes — the franken-local
    wedge, healed manually under g-115-2297 by pre-filtering parseable lines).
    This variant skips unparseable lines and RETURNS them so the caller can
    surface the drop loudly.

    Scope guard: id-keyed / field-merge handlers MUST keep the strict parse —
    there a parse failure can mean real corruption of an editable record and
    the safe response is the freeze, not a silent skip. Only the append-only
    handlers ``merge_append_only_jsonl`` and its rotation-aware variant
    ``merge_rotated_board_jsonl`` may call this.
    """
    records: List[dict] = []
    torn: List[str] = []
    # errors="replace": a tear can cut mid-UTF-8-sequence; strict decode would
    # raise before line-splitting ever happens. Valid lines decode identically.
    for line in data.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except (json.JSONDecodeError, ValueError):
            torn.append(line)
    return records, torn


def _warn_torn_lines(torn: List[str], side: str) -> None:
    """Loud, bounded stderr surface for dropped torn lines ().

    The full torn content (capped) is echoed so the daemon log / sweep output
    preserves the forensic bytes even after the merged write-back replaces the
    on-disk original — the in-band half of preserve-before-drop (the on-disk
    half is the caller-side .history snapshot in owncloud_sync._try_merge_put).
    """
    shown = torn[:5]
    body = " | ".join(t[:200] for t in shown)
    more = f" (+{len(torn) - len(shown)} more)" if len(torn) > len(shown) else ""
    print(f"[coordination-merge] WARN: dropped {len(torn)} torn line(s) from "
          f"{side} side of append-log union{more}: {body[:2000]}",
          file=sys.stderr)


def merge_append_only_jsonl(local: bytes, remote: bytes) -> bytes:
    """Commutative LINE-UNION merge for append-only JSONL logs (evolution-log,
    productivity-snapshots, gate-firings, the board channels, trigger-firings,
    the sweep-metrics family). Records are IMMUTABLE once written, so the
    both-diverged reconcile is simply the union of both sides' lines:
      - the SAME record on BOTH sides (the already-synced baseline prefix, in
        local AND remote because it synced before the divergence) -> ONE copy
      - a record on ONE side only (each machine's new appends)     -> kept

    Dedup is by the record's SERIALIZED output line (``json.dumps(rec,
    ensure_ascii=True)`` -- the exact per-record bytes _dump_jsonl emits and the
    writers append), so a byte-identical baseline record collapses to one and the
    dict stored for a given key is always the same (commutative regardless of the
    (local, remote) arg order -- every key maps to identical bytes). Output is
    sorted by (timestamp, canonical JSON) so the merged log stays CHRONOLOGICAL,
    matching the writers' append order and keeping jsonl_hygiene's 'keep newest'
    cap/rotate valid, with the canonical tiebreak making equal / absent timestamps
    deterministic. There is NO field-merge: an append-only record is never edited,
    so two non-identical lines are distinct events (contrast _merge_id_keyed_jsonl,
    where two records CAN be two edits of one logical record). Byte-exact:
    _dump_jsonl matches every writer's ``json.dumps(rec, ensure_ascii=True) + "\\n"``.

    Torn-line tolerance (g-115-2325): parses BOTH sides via _parse_jsonl_lossy —
    symmetric on the two args, so commutativity (guard-907) is preserved: the
    dropped set is a function of content, never of the local-vs-remote role. A
    torn half-line from a truncated append no longer wedges the lane (see
    _parse_jsonl_lossy docstring); it is dropped LOUDLY (stderr carries the
    bytes) and the sync-side caller snapshots the pre-merge local to .history
    first. Append-only ONLY — id-keyed/field-merge handlers keep strict parsing.
    """
    local_recs, local_torn = _parse_jsonl_lossy(local)
    remote_recs, remote_torn = _parse_jsonl_lossy(remote)
    if local_torn:
        _warn_torn_lines(local_torn, "first")
    if remote_torn:
        _warn_torn_lines(remote_torn, "second")
    combined = local_recs + remote_recs
    by_line: Dict[str, dict] = {}   # serialized line -> record (identical collapse)
    for rec in combined:
        by_line[json.dumps(rec, ensure_ascii=True)] = rec
    ordered = sorted(by_line.values(), key=lambda r: (_order_ts(r), _canon(r)))
    return _dump_jsonl(ordered)


# Fewest records a side must hold before merge_rotated_board_jsonl will read it
# as a ROTATED window (). Every board rotate cap sits far above it
# (store-hygiene.yaml: the board glob 5000, decisions 2700), and no board writer
# sends a partial body, so a shorter side is a fragment or a truncated copy --
# never a rotation -- and must keep the plain union.
_ROTATED_WINDOW_MIN_RECORDS = 1000


def _front_evicted_lines(stale: List[str], rotated: List[str]) -> set:
    """Serialized lines at the FRONT of ``stale`` that a front-slice rotation
    removed from ``rotated``, or an empty set when the pair lacks that exact
    shape. The shape: ``rotated`` holds at least _ROTATED_WINDOW_MIN_RECORDS,
    its first record sits in ``stale`` at a position > 0, and EVERY ``stale``
    line before that position is absent from ``rotated`` (one clean contiguous
    block). A missing head, a head already first, or any prefix line that
    ``rotated`` still holds is not a rotation, and returns nothing."""
    if len(rotated) < _ROTATED_WINDOW_MIN_RECORDS or not stale:
        return set()
    try:
        cut = stale.index(rotated[0])
    except ValueError:
        return set()
    if cut == 0:
        return set()
    held = set(rotated)
    block = stale[:cut]
    if any(line in held for line in block):
        return set()
    # Only a DATED block is a rotation (). The merge sorts by _log_ts
    # and an undated line sorts FIRST whatever its age, so a fresh undated line
    # the other side has not received yet sits exactly where a rotated-out slice
    # sits -- and it was never archived. Every -reads sidecar record is undated
    # HERE (`read_at` is not a _LOG_TS_FIELDS member; _order_ts gives it a sort
    # position and nothing else, ), so those stores keep the plain
    # union: a resurrected read receipt is a duplicate, an evicted one is a loss.
    if any(not _log_ts(json.loads(line)) for line in block):
        return set()
    return set(block)


def merge_rotated_board_jsonl(local: bytes, remote: bytes) -> bytes:
    """merge_append_only_jsonl, minus the block one side ROTATED OUT ().

    The board channels are append-only per record but NOT append-only as files:
    jsonl_hygiene rotates them, moving the oldest front slice to
    ``<channel>-archive.jsonl`` and then dropping it from the live file. A plain
    line-union cannot see a drop, so when a rotation's write collides with a
    peer's write -- either order, through the 412 / both-diverged / sync paths
    that all end in the registered handler -- the side still holding the
    pre-rotation copy puts the whole archived slice back into the live window.
    Proven on the plain handler with a reciprocal control (5 of 5 evicted lines
    resurrected, 0 of 5 in the one-variable control).

    This handler removes exactly that slice and nothing else. A line is dropped
    only when the OTHER side's first record appears later in this side, every
    line before it is absent from the other side, and the other side holds at
    least _ROTATED_WINDOW_MIN_RECORDS -- which is what a front-slice rotation
    leaves behind and what no append, fragment or truncated copy produces. The
    dropped slice is already in the archive: rotation archives FIRST and drops
    second. Every other shape -- no rotation, a recreated or short file, a
    prefix line the other side still holds, or torn lines on the side that would
    vouch for the cut -- falls back to the plain union, so the failure mode of a
    misread is today's resurrection, never a loss.

    Commutative (guard-907): each direction is tested with the same rule and the
    result is a set union over both sides, so argument order cannot change it.

    Rotators are NOT serialized (g-358-119). jsonl_hygiene.sweep holds no lease,
    so two boxes can rotate one channel inside one merge window by different
    amounts. That is safe only because a rotation archives before it drops and
    drops only records it archived (jsonl_hygiene._drop_front), so the larger
    cut is always in the larger rotation's archive. An UNDATED front block is
    never cut (see _front_evicted_lines). The shape still unguarded is a DATED
    line older than the other side's first record that the other side never
    received (a backdated append); measured 0 records out of order by more than
    1h across the five live board channels, 2026-09-17.
    """
    local_recs, local_torn = _parse_jsonl_lossy(local)
    remote_recs, remote_torn = _parse_jsonl_lossy(remote)
    if local_torn:
        _warn_torn_lines(local_torn, "first")
    if remote_torn:
        _warn_torn_lines(remote_torn, "second")
    local_lines = [json.dumps(r, ensure_ascii=True) for r in local_recs]
    remote_lines = [json.dumps(r, ensure_ascii=True) for r in remote_recs]
    # A side that lost a torn line never vouches for a cut: a dropped first line
    # would make its second record look like a rotation boundary.
    cut_local = (set() if remote_torn
                 else _front_evicted_lines(local_lines, remote_lines))
    cut_remote = (set() if local_torn
                  else _front_evicted_lines(remote_lines, local_lines))
    # At most one is non-empty: a cut in one direction needs this side's first
    # line ABSENT from the other side, the opposite cut needs it PRESENT.
    evicted = cut_local | cut_remote
    by_line: Dict[str, dict] = {}
    for line, rec in zip(local_lines + remote_lines, local_recs + remote_recs):
        if line not in evicted:
            by_line[line] = rec
    ordered = sorted(by_line.values(), key=lambda r: (_order_ts(r), _canon(r)))
    return _dump_jsonl(ordered)


# --- field-level YAML/JSON reconcile (module-health.yaml, aspirations-meta.json) ---
# The 3rd both-diverged freeze shape (), distinct from id-keyed jsonl
# (reasoning-bank/guardrails) AND append-only jsonl (logs): these stores are
# MUTATED IN PLACE -- module_health.record_invocation increments a module's
# counters; aspirations meta_update sets top-level fields -- so neither a
# line-union (records are not immutable events) nor an id-keyed collapse (no
# record id) fits. The reconcile is FIELD-level: a symmetric base + monotonic
# overrides, mirroring merge_team_state / _merge_goal. Verified per-store by
# reading each writer (rb-245). _tree.yaml is named in the same  audit
# but is a 4th, structurally-distinct shape (966KB / 1134-node tree with
# STRUCTURAL children/parent fields + a chronological growth log + CRLF) with a
# far higher blast radius, so it is deliberately carved to a dedicated follow-up
# (). .


def _dump_yaml_default(data) -> bytes:
    """Byte-exact serializer for module-health.yaml: matches
    module_health.save_module_health -- the DEFAULT (pure-python) Dumper with
    width=200 (empirically byte-identical to CSafeDumper on module-health data,
    but the exact writer call is matched so a future long module-id cannot drift
    the wrap width)."""
    return yaml.dump(data, default_flow_style=False, sort_keys=False,
                     allow_unicode=True, width=200).encode("utf-8")


def _merge_module(a: dict, b: dict) -> dict:
    """Reconcile two records of the SAME module id in module-health.yaml.
    Grow-only counters (total_invocations/successful/failed/null_returns) -> MAX
    (never loses an invocation; identical convention to _merge_counters).
    success_rate is DERIVED, so it is RECOMPUTED from the merged counters (matches
    record_invocation) rather than merged directly -- a blind MAX on the ratio
    would overstate it (e.g. 5/13 vs 10/12 -> max(0.385,0.833)=0.833 but the true
    merged rate is 10/13=0.769). avg_latency_ms is a running mean we cannot
    reconstruct without per-side sample counts, so it rides the RICHER side
    (higher total_invocations; content tiebreak on a tie -- 'more data wins').
    Every rule is a symmetric function of (a, b) -> both machines converge."""
    ta = a.get("total_invocations") if isinstance(a.get("total_invocations"), (int, float)) else 0
    tb = b.get("total_invocations") if isinstance(b.get("total_invocations"), (int, float)) else 0
    base = a if (ta > tb or (ta == tb and _canon(a) >= _canon(b))) else b
    out = dict(base)  # richer side's key order + avg_latency_ms + any opaque field
    for f in ("total_invocations", "successful", "failed", "null_returns"):
        nums = [v for v in (a.get(f), b.get(f))
                if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if nums:
            out[f] = max(nums)
    total = out.get("total_invocations", 0)
    succ = out.get("successful", 0)
    if isinstance(total, (int, float)) and not isinstance(total, bool) and total > 0 \
            and isinstance(succ, (int, float)) and not isinstance(succ, bool):
        out["success_rate"] = round(succ / total, 4)
    else:
        out["success_rate"] = 0.0
    return out


def merge_module_health(local: bytes, remote: bytes) -> bytes:
    """Field-level reconcile of two module-health.yaml documents. The structure is
    {modules: {id: {counters + derived}}} with NO top-level timestamp, so the
    reconcile is a UNION of the modules maps: a module on ONE side is kept; the
    SAME module on BOTH is field-merged (_merge_module). Modules are emitted
    SORTED by id so the bytes are identical regardless of (local, remote) arg
    order -- the property the fenced PUT / commutativity relies on (same discipline
    as the id-keyed / append-only handlers, which also sort). Byte-exact to
    module_health.save_module_health via _dump_yaml_default."""
    a = yaml.safe_load(local.decode("utf-8")) or {}
    b = yaml.safe_load(remote.decode("utf-8")) or {}
    if not isinstance(a, dict) or not isinstance(b, dict):
        return local if _canon(a) >= _canon(b) else remote
    am = a.get("modules") if isinstance(a.get("modules"), dict) else {}
    bm = b.get("modules") if isinstance(b.get("modules"), dict) else {}
    merged: Dict[str, object] = {}
    for mid in sorted(set(am) | set(bm)):
        ra, rb = am.get(mid), bm.get(mid)
        # One-sided modules self-normalize via _merge_module(r, r) (MAX is
        # idempotent; derived success_rate recomputed) so the merged doc is
        # canonical-form regardless of which path a module took — otherwise
        # merge(m, m) rewrites bytes once more when a formerly-one-sided
        # module meets the both-sided normalizer ( idempotency).
        if ra is None:
            merged[mid] = _merge_module(rb, rb) if isinstance(rb, dict) else rb
        elif rb is None:
            merged[mid] = _merge_module(ra, ra) if isinstance(ra, dict) else ra
        elif isinstance(ra, dict) and isinstance(rb, dict):
            merged[mid] = _merge_module(ra, rb)
        else:
            merged[mid] = ra if _canon(ra) >= _canon(rb) else rb
    # Base = content-larger doc so any FUTURE opaque top-level key rides along
    # deterministically (today 'modules' is the only top-level key).
    out = dict(a) if _canon(a) >= _canon(b) else dict(b)
    out["modules"] = merged
    # Key order side-independent on divergence (; see merge_team_state).
    return _dump_yaml_default(_commutative_key_order(a, b, out))


# --- forged-skills.yaml : keyed dict union (skills registry) ----------------
#  — CURE for the stale-base full-file clobber lane (
# check-production-health row +  probe-governed-store /
# reconcile-fleet-fork rows, 07-12/07-13 window). The registry basename had NO
# handler, so concurrent writers fell into the diverged/LWW lanes and a
# stale-base writer deleted peer rows.


def _merge_forged_skill(a: dict, b: dict) -> dict:
    """Reconcile two records of the SAME skill name. A skill record is
    authored as a unit (one forge event writes all fields), so the winner is
    WHOLE-RECORD — field-blending would stitch two authored versions'
    triggers/companion_scripts. Winner: newer ``amended_at`` -> newer
    ``forged_date`` (ISO string, lexicographic; missing sorts oldest) -> more
    fields (richer side, the _merge_module convention) -> ``_canon`` content
    tiebreak. Symmetric in (a, b) -> both machines converge; merge(r, r) == r
    (idempotent).

    ``amended_at`` (g-115-3638) exists because the whole-record rule above is
    correct for a FORGE event and wrong for an AMENDMENT. Adding a trigger or
    fixing a companion_scripts path on an EXISTING row bumps no ``forged_date``
    and adds no FIELD, so pre-fix it fell to the ``_canon`` tiebreak — an
    arbitrary lexicographic comparison unrelated to intent. Measured on a fleet box
    2026-07-28: a 4-trigger addition lost 10-triggers-to-6, byte-identically
    with the arguments swapped, so the loss was deterministic and retrying
    could never win. Three write paths (Edit tool, plain python, backend
    write_text) each reported success and none landed.

    Why a stamp and NOT a field-level union of triggers/companion_scripts (the
    obvious fix, rejected): a union-merged field has NO deletion semantics
    (guard-1072) — removing a misfiring trigger would silently resurrect it
    from any peer holding the old row, trading a silent-add-loss for a silent
    remove-loss. guard-1153 requires a decrementable field to get EXPLICIT
    semantics, and names this exact shape: LWW on a timestamp written BY THE
    SAME MUTATION that writes the field. Same pattern as ``claimed_at``, and
    as the ``intended_agent_set_at`` proposed for Lane (h).

    Commutativity (guard-907) holds: the comparison is on CONTENT (an ISO
    string), never on the local-vs-remote role, and a missing stamp sorts
    oldest on BOTH sides. A writer that does not set ``amended_at`` is no worse
    off than before the fix — it simply falls through to the pre-existing
    tiers. AMENDING WRITERS MUST SET IT (see .claude/skills/forge-skill Step 4);
    that is what makes an amendment beat an untouched peer copy."""
    # _ts_key, NOT str(). The two fields differ and only one was ever safe: a
    # bare str() IS ISO for forged_date (a DATE — "2026-07-28", no separator at
    # all), but NOT for amended_at (a DATETIME — str() separates with a SPACE,
    # which sorts BELOW "T"). The original comment reasoned about the date case
    # and the datetime case rode along on it silently. Normalize both
    # (guard-371; measured on the sibling resolver, ).
    aa = _ts_key(a.get("amended_at"))
    ab = _ts_key(b.get("amended_at"))
    if aa != ab:
        return a if aa > ab else b
    da = _ts_key(a.get("forged_date"))
    db = _ts_key(b.get("forged_date"))
    if da != db:
        return a if da > db else b
    if len(a) != len(b):
        return a if len(a) > len(b) else b
    return a if _canon(a) >= _canon(b) else b


def merge_forged_skills(local: bytes, remote: bytes) -> bytes:
    """Keyed union of the forged-skills registry: {skills: {name: record}}.
    Rows are append-mostly (a forge event ADDS a row; retirement is an
    explicit status field, never deletion — /forge-skill has no delete path),
    so key-set UNION is safe: a row present on EITHER side survives, turning
    the concurrent-writer clobber into a union. Same-name divergence resolves
    whole-record via _merge_forged_skill. Non-``skills`` top-level keys (none
    today) ride the content-larger base so a future schema addition cannot
    wedge the handler. Skills emitted SORTED by name — bytes identical
    regardless of arg order (the fenced-PUT commutativity property; same
    discipline as merge_module_health, this handler's template)."""
    a = yaml.safe_load(local.decode("utf-8")) or {}
    b = yaml.safe_load(remote.decode("utf-8")) or {}
    if not isinstance(a, dict) or not isinstance(b, dict):
        return local if _canon(a) >= _canon(b) else remote
    am = a.get("skills") if isinstance(a.get("skills"), dict) else {}
    bm = b.get("skills") if isinstance(b.get("skills"), dict) else {}
    merged: Dict[str, object] = {}
    for name in sorted(set(am) | set(bm)):
        ra, rb = am.get(name), bm.get(name)
        if ra is None:
            merged[name] = rb
        elif rb is None:
            merged[name] = ra
        elif isinstance(ra, dict) and isinstance(rb, dict):
            merged[name] = _merge_forged_skill(ra, rb)
        else:
            merged[name] = ra if _canon(ra) >= _canon(rb) else rb
    out = dict(a) if _canon(a) >= _canon(b) else dict(b)
    out["skills"] = merged
    return _dump_yaml_default(_commutative_key_order(a, b, out))


# --- world/config/categories.yaml : category rows, union by id () ---
def merge_category_registry(local: bytes, remote: bytes) -> Optional[bytes]:
    """Union of the category registry's rows by id.

    The one writer, _category_registry.write, stamps ``updated`` on every row a change
    touches, so the newest copy of a row wins whole. Its aliases are the union of all
    copies: no command takes an alias away, so a union loses no name and brings none back
    (one that did would need a tombstone here, guard-1072). The aliases are left out of the
    age tiebreak, or a union made in one round could change the winner of the next.

    A row leaves the file in one way: another category absorbs it and lists its id among
    its aliases. So a row whose id another row lists gives that row its names and is
    dropped, and a box that had not seen the absorption does not bring it back. Of two rows
    that absorbed each other, the newer one stays.

    Declines (None, the backend's safe-freeze) when a side does not parse or is not a
    registry, rather than pick one side whole."""
    pair = _yaml_pair(local, remote)
    if pair is None:
        return None
    a, b = pair
    copies: Dict[str, List[dict]] = {}
    try:
        for doc in pair:
            for row in _registry_rows(doc) if doc else ():
                copies.setdefault(row["id"], []).append(row)
    except _RegistryError:
        return None

    def age(row: dict):
        return _ts_key(row.get("updated")), _canon({**row, "aliases": None})

    rows = {cid: {**max(same, key=age), "aliases": [name for row in same for name in row.get("aliases") or []]}
            for cid, same in copies.items()}
    for row in sorted(rows.values(), key=age, reverse=True):
        if row["id"] not in rows:
            continue
        for name in row["aliases"]:  # grows while it is read, so a chain of absorptions ends in one row
            if name in rows and name != row["id"]:
                row["aliases"].extend(_registry_names(rows.pop(name)))
    lesser, greater = sorted(pair, key=_canon)
    out = {**lesser, **greater, "categories": _registry_file_order(rows.values())}
    return _dump_yaml(_commutative_key_order(a, b, out))


# --- skill-relations.yaml : list-union relation graph () ----------
# The sibling shared registry to forged-skills.yaml — same clobber lane
# (no handler -> diverged/LWW -> stale-base full-file write deletes peer
# entries). Writer inventory (rb-245, verified 2026-07-17): cmd_add appends
# with a (source,target,type) duplicate check and NEVER deletes;
# skill-coinvocation-discovery --apply is an idempotent RMW appender;
# cmd_co_invoke APPENDS then TAIL-CAPS the log at co_invocation_log_cap —
# the one legitimate delete path, so the merged log must re-apply the same
# cap or a union would resurrect capped-out entries and grow unboundedly.


def _co_invocation_log_cap() -> int:
    """co_invocation_log_cap from core/config/skill-relations.yaml — the same
    SSOT cmd_co_invoke enforces (skill-relations.py:211). Fail-open 200."""
    try:
        cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "config", "skill-relations.yaml")
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        return int((cfg.get("config") or {}).get("co_invocation_log_cap", 200))
    except Exception:
        return 200


def _merge_skill_relation(a: dict, b: dict) -> dict:
    """Reconcile two records of the SAME (source, target, type) edge. Winner:
    newer ``amended_at`` -> more fields (richer side — e.g. confidence+evidence
    vs bare edge) -> ``_canon`` content tiebreak. Symmetric in (a, b) -> both
    machines converge; merge(r, r) == r (idempotent).

    ``amended_at`` (g-115-3639) is tier 0 here for the same reason it is on
    ``_merge_forged_skill`` (g-115-3638), and this resolver was MORE exposed
    than that one, not less: it has NO date leg at all, so an amendment that
    does not change the field COUNT — bumping ``confidence`` 0.5 -> 0.7,
    correcting an ``evidence`` string, fixing a typo in a rationale — tied the
    field-count tier and was decided by an arbitrary ``_canon`` lexicographic
    compare. Deterministic, so retrying could never win, and every write path
    reports success. LATENT rather than observed: skill-relations.yaml is
    lower-write-frequency than forged-skills.yaml and edges are mostly ADDED (a
    new edge wins the union outright) rather than amended — but the class is
    measured on the sibling, so it is not speculative.

    A field-level union of confidence/evidence was rejected for the same reason
    as on the sibling: a union-merged field has NO deletion semantics
    (guard-1072), so it would trade a silent-amend-loss for a silent
    remove-loss. guard-1153 names this exact shape instead — LWW on a timestamp
    written BY THE SAME MUTATION that writes the field.

    Commutativity (guard-907) holds: the comparison is on CONTENT (an ISO
    string), never on the local-vs-remote role, and a missing stamp sorts
    oldest on BOTH sides, so pre-stamp rows resolve exactly as they did before.

    AMENDING WRITERS MUST SET IT — that is what makes an amendment beat an
    untouched peer copy. ``skill-relations.py`` cmd_add stamps it on every new
    edge; because cmd_add REFUSES duplicates, amending an existing edge is a
    hand-edit, and cmd_add's duplicate error states the contract at the moment
    the amender hits it."""
    # _ts_key, NOT str(): amending an edge is a HAND-EDIT (cmd_add refuses
    # duplicates), and a hand-edit is exactly what produces an UNQUOTED stamp,
    # which PyYAML parses as datetime whose str() separator is a SPACE. See
    # _ts_key / guard-371 — a bare str() here inverted the tier it implements.
    aa = _ts_key(a.get("amended_at"))
    ab = _ts_key(b.get("amended_at"))
    if aa != ab:
        return a if aa > ab else b
    if len(a) != len(b):
        return a if len(a) > len(b) else b
    return a if _canon(a) >= _canon(b) else b


def merge_skill_relations(local: bytes, remote: bytes) -> bytes:
    """Union merge for world/skill-relations.yaml (3 top-level keys):

    - forged_relations: LIST unioned by the (source, target, type) identity
      cmd_add's duplicate check defines; same-edge divergence resolves via
      _merge_skill_relation. Emitted SORTED by identity — bytes identical
      regardless of arg order.
    - co_invocation_log: append-mostly entries unioned by FULL-record content,
      sorted by (date, content) ascending, then TAIL-CAPPED at the writers'
      own co_invocation_log_cap so the merge cannot resurrect capped-out
      entries or outgrow the cap. Unquoted YAML dates (datetime objects)
      are str()-coerced for the sort key (the merge_tree str-vs-date class).
    - last_updated: max non-null (write_yaml never stamps it today — the
      live value is null — but a future stamper must not be rolled back).

    Keys are only emitted when present on at least one side, so a
    non-registry doc that happens to share the basename (core/config/
    skill-relations.yaml — never synced, but defensively) passes through
    without invented keys."""
    a = yaml.safe_load(local.decode("utf-8")) or {}
    b = yaml.safe_load(remote.decode("utf-8")) or {}
    if not isinstance(a, dict) or not isinstance(b, dict):
        return local if _canon(a) >= _canon(b) else remote

    out = dict(a) if _canon(a) >= _canon(b) else dict(b)

    def _list_of(doc, key):
        v = doc.get(key)
        return v if isinstance(v, list) else []

    if "forged_relations" in a or "forged_relations" in b:
        by_id: Dict[tuple, dict] = {}
        raw_rels: List[object] = []
        for r in _list_of(a, "forged_relations") + _list_of(b, "forged_relations"):
            if not isinstance(r, dict):
                raw_rels.append(r)
                continue
            k = (str(r.get("source")), str(r.get("target")), str(r.get("type")))
            if k in by_id:
                by_id[k] = _merge_skill_relation(by_id[k], r)
            else:
                by_id[k] = r
        merged_rels = [by_id[k] for k in sorted(by_id)]
        # Non-dict cruft entries survive dedup'd by content, sorted last —
        # never silently dropped (the union promise), never crash the sort.
        merged_rels += sorted({_canon(r): r for r in raw_rels}.values(),
                              key=_canon)
        out["forged_relations"] = merged_rels

    if "co_invocation_log" in a or "co_invocation_log" in b:
        seen: Dict[str, object] = {}
        for e in _list_of(a, "co_invocation_log") + _list_of(b, "co_invocation_log"):
            seen.setdefault(_canon(e), e)

        def _log_key(e):
            d = e.get("date") if isinstance(e, dict) else None
            # _ts_key (guard-371): str(datetime) uses a space where ISO strings
            # use 'T', so without normalization a datetime-typed entry sorts
            # BEFORE a string-typed entry of the same second (space < 'T'),
            # skewing cap eviction. Delegated rather than inlined — this was one
            # of three hand-rolled copies of _ts_key in this file.
            return (_ts_key(d), _canon(e))

        merged_log = sorted(seen.values(), key=_log_key)
        cap = _co_invocation_log_cap()
        if len(merged_log) > cap:
            merged_log = merged_log[-cap:]
        out["co_invocation_log"] = merged_log

    lu_a, lu_b = a.get("last_updated"), b.get("last_updated")
    if lu_a is not None or lu_b is not None:
        # Winner by T-normalized comparison (str(datetime) space vs ISO 'T' —
        # fresh-eyes P1: a chronologically NEWER unquoted datetime otherwise
        # loses to an older quoted string). _canon second key: a normalized
        # TIE (same instant, datetime vs string type) must not resolve by arg
        # order or merge(a,b) != merge(b,a) at the byte level.
        candidates = [v for v in (lu_a, lu_b) if v is not None]
        out["last_updated"] = max(
            candidates, key=lambda v: (_ts_key(v), _canon(v)))
    return _dump_yaml_default(_commutative_key_order(a, b, out))


_META_MAX_FIELDS = ("session_count", "annecs_solved", "annecs_created")
# annecs_created joined 2026-08-30 (). It is the monotonic twin of
# annecs_solved (ANNECS = Accumulated Novel Aspirations Created AND Solved) and
# was riding the opaque-LWW default below, so every merge whose base-pick came
# from a box sitting at 0 clobbered it back to 0 while its MAX-merged sibling
# ratcheted up. Live symptom on a fleet box: annecs_created=0 with annecs_solved=39,
# an impossible pair (solved is by definition a subset of created), which left
# aspirations-evolve Step 6 dividing by zero for the counter's whole lifetime.
# Both counters have IDENTICAL writers (adjacent lines in aspirations-evolve
# SKILL.md), so a missing writer never explained the asymmetry -- only this
# tuple did. guard-1153: a COUNTER must get explicit merge semantics, and max
# is the correct shape for a genuinely monotonic never-repaired counter.
# Monotonic timestamps in aspirations-meta.json -- only advance -> strictly-newer
# wins (independent of the LWW base so a stale-base write can never roll one back).
_META_NEWER_FIELDS = ("last_updated", "last_evolution", "tree.last_maintain_at",
                      "last_calibration_check")


def merge_aspirations_meta(local: bytes, remote: bytes) -> bytes:
    """Field-level reconcile of two aspirations-meta.json documents. Base = the
    newer top-level 'last_updated' snapshot (LWW for the opaque string fields --
    calibration_finding, confidence_calibration_bias, ...), then the fields with a
    natural merge override it:
      - session_count / annecs_solved / annecs_created : numeric MAX (only ever grow)
      - last_updated / last_evolution / tree.last_maintain_at /
        last_calibration_check : strictly-newer wins (monotonic -- only advance)
      - readiness_gates : per-key union (content-larger on a same-key clash)
    Byte-exact to aspirations_write meta_update: json.dumps(indent=2,
    ensure_ascii=True) + '\\n' (the writer adds the trailing newline)."""
    a = json.loads(local.decode("utf-8")) if local.strip() else {}
    b = json.loads(remote.decode("utf-8")) if remote.strip() else {}
    if not isinstance(a, dict) or not isinstance(b, dict):
        return local if _canon(a) >= _canon(b) else remote
    win, _lose = _order_by_ts(a, b, "last_updated")
    out = dict(win)  # winner's key order preserved; opaque fields ride along (LWW)
    for f in _META_MAX_FIELDS:
        nums = [v for v in (a.get(f), b.get(f))
                if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if nums:
            out[f] = max(nums)
    for f in _META_NEWER_FIELDS:
        va, vb = a.get(f), b.get(f)
        if va is None and vb is None:
            continue
        out[f] = va if (_newer(va, vb) or va == vb) else vb
    ga = a.get("readiness_gates") if isinstance(a.get("readiness_gates"), dict) else {}
    gb = b.get("readiness_gates") if isinstance(b.get("readiness_gates"), dict) else {}
    if ga or gb:
        merged_g: Dict[str, object] = {}
        for k in sorted(set(ga) | set(gb)):
            va2, vb2 = ga.get(k), gb.get(k)
            if va2 is None:
                merged_g[k] = vb2
            elif vb2 is None:
                merged_g[k] = va2
            else:
                merged_g[k] = va2 if _canon(va2) >= _canon(vb2) else vb2
        out["readiness_gates"] = merged_g
    # Key order side-independent on divergence (; see merge_team_state).
    out = _commutative_key_order(a, b, out)
    return (json.dumps(out, indent=2, ensure_ascii=True) + "\n").encode("utf-8")


def merge_last_check_marker(local: bytes, remote: bytes) -> bytes:
    """Reconcile two copies of a bare-integer cadence marker
    (agents/<agent>/health/.last-check, g-115-10746).

    The writer stores str(iteration) with NO trailing newline
    (health-regression-check._write_interval_marker), so the merged form is
    str(int) with none either: a driver must emit the writer's exact bytes
    (rb-12974). Numeric MAX is commutative, idempotent and byte-identical for
    equal inputs. The marker is per-session and not monotonic, but its reader
    treats a value above the live counter as a counter reset and re-anchors it,
    so a higher value surviving a merge costs one extra check when it sits above
    the live counter, and otherwise delays the next check by at most the gap
    between the two merged values. A side that is not an integer yields to the
    side that is; when neither parses the larger bytes win, so merge(a, b) ==
    merge(b, a) holds for every input."""
    def _as_int(raw: bytes):
        try:
            return int(raw.decode("utf-8").strip())
        except (UnicodeDecodeError, ValueError):
            return None

    nums = [n for n in (_as_int(local), _as_int(remote)) if n is not None]
    if not nums:
        return local if local >= remote else remote
    return str(max(nums)).encode("utf-8")


def merge_pipeline_meta(local: bytes, remote: bytes) -> bytes:
    """Field-level reconcile of two pipeline-meta.json documents ( —
    frozen in the same flow: every pipeline add/move/update recomputes
    and rewrites this file, so an unmergeable meta would re-freeze the flow the
    pipeline.jsonl handler just unfroze). Everything except
    micro_hypothesis_stats is DERIVED (stage_counts + accuracy are recomputed
    from live+archive records by _update_meta / recompute-meta on every
    mutation), so the LWW base by top-level 'last_updated' (day-precision —
    content tiebreak settles the common same-day case) is self-correcting:
    the next recompute overwrites any residual drift. micro_hypothesis_stats
    is the ONE preserved-not-recomputed section (pipeline_write._update_meta
    carries it across recomputes), so it is unioned per key (content-larger on
    a same-key clash) — a key present on only one machine is never dropped.
    Byte-exact to BOTH writers (_fileops.locked_write_json and
    pipeline_write._update_meta): json.dumps(indent=2, ensure_ascii=True)+'\\n'."""
    a = json.loads(local.decode("utf-8")) if local.strip() else {}
    b = json.loads(remote.decode("utf-8")) if remote.strip() else {}
    if not isinstance(a, dict) or not isinstance(b, dict):
        return local if _canon(a) >= _canon(b) else remote
    win, _lose = _order_by_ts(a, b, "last_updated")
    out = dict(win)  # winner's key order preserved; derived fields ride along (LWW)
    ma = a.get("micro_hypothesis_stats") if isinstance(a.get("micro_hypothesis_stats"), dict) else {}
    mb = b.get("micro_hypothesis_stats") if isinstance(b.get("micro_hypothesis_stats"), dict) else {}
    if ma or mb:
        merged_m: Dict[str, object] = {}
        for k in sorted(set(ma) | set(mb)):
            va, vb = ma.get(k), mb.get(k)
            if va is None:
                merged_m[k] = vb
            elif vb is None:
                merged_m[k] = va
            elif (isinstance(va, (int, float)) and not isinstance(va, bool)
                    and isinstance(vb, (int, float)) and not isinstance(vb, bool)):
                #  (guard-1153 sweep): confirmed_all_time /
                # corrected_all_time are grow-only counters — numeric MAX.
                # The previous _canon content-compare ordered lexicographically
                # ("10" < "9"), so a counter could go BACKWARD on a same-key
                # clash between two boxes that both batch-processed micros.
                merged_m[k] = max(va, vb)
            else:
                # Non-numeric values (last_session_stats snapshot dict, notes):
                # content-larger stays — a whole-snapshot display blob where
                # either side is a valid session record; deterministic beats
                # date-parsing a cosmetic field.
                merged_m[k] = va if _canon(va) >= _canon(vb) else vb
        # accuracy_all_time is DERIVED from the two counters — recompute after
        # the MAX-merge so one side's ratio is never paired with the other
        # side's counters (same discipline as _merge_module.success_rate and
        # _merge_spark_record.yield_rate). round(3) matches the batch-micro
        # writer's precision.
        conf = merged_m.get("confirmed_all_time")
        corr = merged_m.get("corrected_all_time")
        if (isinstance(conf, (int, float)) and not isinstance(conf, bool)
                and isinstance(corr, (int, float)) and not isinstance(corr, bool)
                and (conf + corr) > 0 and "accuracy_all_time" in merged_m):
            merged_m["accuracy_all_time"] = round(conf / (conf + corr), 3)
        out["micro_hypothesis_stats"] = merged_m
    # Key order side-independent on divergence (; see merge_team_state).
    out = _commutative_key_order(a, b, out)
    return (json.dumps(out, indent=2, ensure_ascii=True) + "\n").encode("utf-8")


# --- _tree.yaml per-node field reconcile (, carved from ) ---
# _tree.yaml is the 4th both-diverged freeze shape: a ~966KB / ~1140-node tree
# where each node dict carries MIXED-semantics fields. This sub-goal (-a)
# supplies the FIELD-CLASSIFICATION map + the three NON-STRUCTURAL merge classes.
# The STRUCTURAL reconcile (children/parent/depth/child_count/node_type) is
# -b, and the top-level merge_tree(bytes->bytes) handler + tree_growth_log
# order-preserving union + _HANDLERS registration is -c. C LANDED
# (cccf0345 + 2292ac9b): merge_tree is LIVE, registered as "_tree.yaml" in
# _HANDLERS (see the registration map below), verified reconciling the frozen
# ~1140-node both-diverged tree post-restart with zero node loss
# (2026-07-09_tree-yaml-freeze-restart-reconciles-without-clobber, CONFIRMED).
#
# Field classes (every per-node field is classified -- see _classify_tree_field):
#   MAX          grow-only utilization counters -> numeric max (never lose a count;
#                identical convention to _merge_counters / _merge_module).
#   NEWER        monotonic timestamps -> strictly-newer ISO wins (only advance).
#   PROGRESSION  confidence / capability_level -> LWW by the node's last_updated
#                (the later edit reflects the node's CURRENT calibration/maturity,
#                so a genuine later downgrade -- e.g. a contradiction lowering
#                confidence -- is PRESERVED, not clobbered), with a NEVER-REGRESS
#                tiebreak ONLY on an equal/both-missing last_updated: the
#                more-progressed value wins (higher confidence; more-mature
#                capability_level per the EXPLORE<CALIBRATE<EXPLOIT<MASTER maturity
#                axis in core/scripts/tree.py). later-wins is the primary rule;
#                never-regress is the ambiguity-only refinement.
#   STRUCTURAL   children/parent/depth/child_count/node_type -> DEFERRED to
#                -b; here they ride the LWW base unchanged (a naive union
#                corrupts parent/child symmetry, so B reconciles them adversarially).
#   BASE         everything else (summary, file, growth_state, derived counts like
#                article_count/utility_ratio/accuracy, opaque/LWW fields) -> rides
#                the newer-last_updated base (self-correcting: the next tree-maintain
#                recomputes derived fields; same precedent as merge_pipeline_meta's
#                derived LWW fields).
# Every rule is a symmetric function of (a, b) -> both machines converge (the
# module-wide commutativity invariant). Verified by the -a unit tests.

# Grow-only utilization counters -> numeric MAX.
_TREE_MAX_FIELDS = ("retrieval_count", "times_helpful", "times_noise",
                    "times_inferred_helpful", "sample_size")
# Monotonic timestamps -> strictly-newer ISO wins. progression_updated_at
# () is the dedicated PROGRESSION-field calibration stamp: writers of
# confidence/capability_level/domain_confidence bump it on edit, and the
# PROGRESSION merge keys on it (see _merge_tree_node) instead of last_updated,
# which  deliberately leaves un-bumped on a field poke. It merges NEWER
# so the winning side's stamp is preserved.
_TREE_NEWER_FIELDS = ("last_retrieved", "last_updated", "last_relevant_at",
                      "progression_updated_at", "calibration_updated_at")
# LWW-by-last_updated with never-regress-on-tie.
_TREE_PROGRESSION_FIELDS = ("confidence", "capability_level", "domain_confidence")
# DATA-DERIVED calibration values -> plain LWW on the dedicated
# calibration_updated_at stamp, with NO never-regress (). These are
# recomputed from the shared pipeline corpus every sync, so a DOWNGRADE is the
# normal, correct result and must be allowed to land -- which is exactly what
# PROGRESSION's never-regress-on-tie forbids, so `accuracy` must NOT simply join
# that class. It previously fell through to BASE, whose "safe self-correcting"
# assumption holds only for fields some writer later re-writes with a fresh
# last_updated; accuracy is recomputed IDENTICALLY every run and never converges,
# so 12 of 12 nodes replanned the same downgrade forever ( measured the
# full chain end-to-end on one box: the write LANDS and is reverted one read_tree
# cycle later, with no peer involved). guard-1153: a decrement-able value must get
# explicit merge semantics, never the handler's opaque default. guard-1170: use a
# DEDICATED calibration timestamp, never bump per-node last_updated (that recreates
#  index-ahead drift).
# WHY A SEPARATE STAMP rather than reusing progression_updated_at: one selector key
# serving two field groups with DIFFERENT write triggers is unsound (guard-3358) --
# an accuracy-only edit would advance the PROGRESSION LWW key and let this box's
# UNCHANGED confidence beat a peer's genuine earlier confidence edit.
_TREE_CALIBRATION_FIELDS = ("accuracy",)
# Structural -- reconciled in -b; ride the LWW base here.
_TREE_STRUCTURAL_FIELDS = ("children", "parent", "depth", "child_count", "node_type")
# capability_level maturity axis (core/scripts/tree.py capability-threshold map:
# EXPLORE 0.25 < CALIBRATE 0.50 < EXPLOIT 0.75 < MASTER 1.00). Higher rank = more
# progressed. REFERENCE is orthogonal to the axis (absent -> content tiebreak).
_CAPABILITY_RANK = {"EXPLORE": 0, "CALIBRATE": 1, "EXPLOIT": 2, "MASTER": 3}


def _merge_field_max(va, vb):
    """MAX class: two grow-only counter values -> the larger. A present numeric
    beats a missing/non-numeric side; two non-numerics fall to a content tiebreak.
    Commutative (max and _canon are symmetric)."""
    na = isinstance(va, (int, float)) and not isinstance(va, bool)
    nb = isinstance(vb, (int, float)) and not isinstance(vb, bool)
    if na and nb:
        return max(va, vb)
    if na:
        return va
    if nb:
        return vb
    return va if _canon(va) >= _canon(vb) else vb


def _merge_field_newer(va, vb):
    """NEWER class: two monotonic ISO timestamps -> the strictly-newer (None sorts
    oldest; equal values are identical either way). Commutative -- returns the
    newer value regardless of arg order (via _newer)."""
    return va if (_newer(va, vb) or va == vb) else vb


def _progression_rank(v):
    """Total order for the PROGRESSION never-regress tiebreak. Numbers rank by
    value; capability_level strings rank by the maturity axis; anything else ranks
    by canonical JSON (deterministic + machine-independent). The 3-tuple keeps the
    three kinds separable so a str never numerically-compares against a float."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return (2, float(v), "")
    if isinstance(v, str) and v in _CAPABILITY_RANK:
        return (1, float(_CAPABILITY_RANK[v]), "")
    return (0, 0.0, _canon(v))


def _merge_field_progression(va, ta, vb, tb):
    """PROGRESSION class (confidence / capability_level): LWW keyed on the node's
    last_updated (ta / tb) -- the later edit reflects the node's CURRENT
    calibration/maturity, so a genuine later downgrade is kept. On an EQUAL (or
    both-missing) last_updated the winner is ambiguous, so the NEVER-REGRESS
    tiebreak picks the more-progressed value (higher confidence / more-mature
    capability_level), content tiebreak on an equal rank. Commutative: _newer is
    antisymmetric and the rank/_canon tiebreak is symmetric."""
    if _newer(ta, tb):
        return va
    if _newer(tb, ta):
        return vb
    ra, rb = _progression_rank(va), _progression_rank(vb)
    if ra != rb:
        return va if ra > rb else vb
    return va if _canon(va) >= _canon(vb) else vb


def _merge_field_calibration(va, sa, vb, sb, na, nb):
    """CALIBRATION class (accuracy): plain LWW keyed on the node's dedicated
    calibration_updated_at stamp (sa / sb), with NO never-regress -- a data-derived
    DOWNGRADE is the normal result of recomputing over a grown corpus and MUST
    land. On an EQUAL (or both-missing) stamp the winner is ambiguous, and the
    stamp is DATE-granular (tree._stamp_calibration mirrors _stamp_progression's
    day resolution for byte-compat parity), so same-day cross-box ties are the
    COMMON case, not a corner. The tie is broken on each side's own sample_size
    (na / nb): the side computed from MORE records is the more current value.
    That is why the naive "add accuracy to PROGRESSION" fix is wrong -- its
    never-regress tie picks the HIGHER accuracy, which on a same-day tie is
    systematically the STALER one, reproducing g-115-5856 in a new place. Measured
    live 2026-08-11: all 102 accuracy-carrying nodes also carry sample_size, so
    the tiebreak is total over the real population, not partial. Equal sample_size
    falls to the module's content tiebreak. Commutative: _newer is antisymmetric,
    the sample_size compare is symmetric under the paired (va,sa,na)<->(vb,sb,nb)
    swap, and _canon is machine-independent."""
    if _newer(sa, sb):
        return va
    if _newer(sb, sa):
        return vb
    ia = isinstance(na, (int, float)) and not isinstance(na, bool)
    ib = isinstance(nb, (int, float)) and not isinstance(nb, bool)
    if ia and ib and na != nb:
        return va if na > nb else vb
    if ia and not ib:
        return va
    if ib and not ia:
        return vb
    return va if _canon(va) >= _canon(vb) else vb


def _merge_tree_node(a: dict, b: dict) -> dict:
    """Reconcile two copies of the SAME tree node (same node key) from two
    machines. Base = the newer-last_updated copy (LWW via _order_by_ts) so every
    BASE/derived/opaque field AND the STRUCTURAL fields (deferred to g-001-313-b)
    ride the later edit; then the class fields override:
      MAX          -> _merge_field_max          (larger counter)
      NEWER        -> _merge_field_newer         (strictly-newer ISO)
      PROGRESSION  -> _merge_field_progression   (LWW-by-progression stamp, never-regress tie)
      CALIBRATION  -> _merge_field_calibration   (LWW-by-calibration stamp, sample_size tie, NO never-regress)
      BASE         -> per-field amended_fields stamp (g-115-5411), applied BELOW
                      all four loops above so recency can never regress a counter
                      or revert a calibration downgrade. Backfill-safe: unstamped
                      on both sides ties and keeps the LWW base, so behaviour is
                      byte-identical until writers stamp.
    A class field present on only ONE side is kept (an absent field never clobbers
    a present one), and loser-only BASE fields are preserved too (authored fields
    like origin_goal_id / valid_from / domain_class are NOT self-correcting, so a
    loser-only one must not be dropped). Symmetric in (a, b) -> both machines
    converge, INCLUDING the non-dict guard below (proven by the g-001-313-a unit
    tests). NOTE: this returns a merged NODE dict; the byte-exact _tree.yaml
    serialization + tree_growth_log union + dispatcher wiring are g-001-313-c
    (LANDED — reachable via the merge_tree handler registered in _HANDLERS)."""
    if not isinstance(a, dict) or not isinstance(b, dict):
        # Non-dict input (never happens for real tree nodes). The dict side wins;
        # if BOTH are non-dicts fall to the module's content tiebreak so the result
        # is byte-identical regardless of (a, b) order. (-a fresh-eyes fix
        # — the prior `return b if isinstance(b, dict) else a` broke commutativity:
        # merge(3, 5)->3 but merge(5, 3)->5.)
        if isinstance(a, dict):
            return a
        if isinstance(b, dict):
            return b
        return a if _canon(a) >= _canon(b) else b
    base, _lose = _order_by_ts(a, b, "last_updated")
    out = dict(base)
    ta, tb = a.get("last_updated"), b.get("last_updated")
    for f in _TREE_MAX_FIELDS:
        if f in a and f in b:
            out[f] = _merge_field_max(a[f], b[f])
        elif f in a:
            out[f] = a[f]
        elif f in b:
            out[f] = b[f]
    for f in _TREE_NEWER_FIELDS:
        if f in a and f in b:
            out[f] = _merge_field_newer(a[f], b[f])
        elif f in a:
            out[f] = a[f]
        elif f in b:
            out[f] = b[f]
    # PROGRESSION merges key on the DEDICATED progression_updated_at stamp
    # (bumped by writers on any confidence/capability_level/domain_confidence
    # edit), falling back to last_updated for un-migrated nodes. 
    # deliberately does NOT bump last_updated on a field poke (it tracks .md
    # article freshness, SSOT ), so keying PROGRESSION on last_updated
    # made every confidence merge see equal stamps and hit the never-regress
    # tiebreak, silently reverting data-derived DOWNGRADES to the stale-higher
    # value (; rb-3823, guard-1170). The fallback keeps behavior
    # byte-identical for nodes not yet re-written with the stamp (backfill-safe).
    # Commutative: pa/pb are each side's own value passed in (a, b) order and
    # _merge_field_progression is symmetric under (va, pa)<->(vb, pb) swap.
    pa = a.get("progression_updated_at", ta)
    pb = b.get("progression_updated_at", tb)
    for f in _TREE_PROGRESSION_FIELDS:
        if f in a and f in b:
            out[f] = _merge_field_progression(a[f], pa, b[f], pb)
        elif f in a:
            out[f] = a[f]
        elif f in b:
            out[f] = b[f]
    # CALIBRATION merges key on the DEDICATED calibration_updated_at stamp
    # (bumped by writers on any accuracy edit), falling back to last_updated for
    # un-migrated nodes so their behavior stays byte-identical (backfill-safe,
    # same posture as PROGRESSION above). Measured live 2026-08-11: 102 of 1379
    # nodes carry accuracy and 0 carry the stamp yet, so the fallback governs the
    # whole population until writers migrate it. sample_size is passed for the
    # same-day tiebreak; it is MAX-merged elsewhere, but here each side's OWN
    # value is what says which corpus that side's accuracy was computed over.
    # Commutative: sa/sb and na/nb are each side's own values passed in (a, b)
    # order and _merge_field_calibration is symmetric under the paired swap.
    sa = a.get("calibration_updated_at", ta)
    sb = b.get("calibration_updated_at", tb)
    na, nb = a.get("sample_size"), b.get("sample_size")
    for f in _TREE_CALIBRATION_FIELDS:
        if f in a and f in b:
            out[f] = _merge_field_calibration(a[f], sa, b[f], sb, na, nb)
        elif f in a:
            out[f] = a[f]
        elif f in b:
            out[f] = b[f]
    # The stamp map needs its OWN merge rule, and it needs one FIRST: without it
    # `amended_fields` is itself an unrecognized field, so it classifies BASE and
    # rides the LWW base, and one box's whole map replaces the other's -- losing
    # the very ordering evidence the tier below reads, one level down. That is
    # guard-1153 addition (2) verbatim: "the metadata field you ADD to fix a
    # merge is ITSELF merged". Union-of-keys plus per-key MAX via
    # _merge_stamp_map, which also sorts on the way out (: this map is
    # a nested VALUE, and json/yaml emit insertion order, so an unsorted union
    # reaches the output BYTES and breaks commutativity).
    ma, mb = a.get(_AMEND_STAMP_FIELD), b.get(_AMEND_STAMP_FIELD)
    if isinstance(ma, dict) and isinstance(mb, dict):
        out[_AMEND_STAMP_FIELD] = _merge_stamp_map(ma, mb)
    elif isinstance(ma, dict):
        out[_AMEND_STAMP_FIELD] = ma
    elif isinstance(mb, dict):
        out[_AMEND_STAMP_FIELD] = mb
    # BASE-class amendment recency, PER FIELD (). BASE is the DEFAULT
    # class, so summary / entities / saturated_topics / maintain_exempt /
    # origin_goal_id / valid_from / domain_class -- and every field added later --
    # ride the newer-last_updated LWW base. But last_updated is DATE-granular by
    # design ( is its SSOT: it tracks .md article freshness, and
    #  deliberately does NOT bump it on a field poke), so two edits on
    # the same day can NEVER be ordered by recency and _order_by_ts always falls
    # through to its LEXICOGRAPHIC content tiebreak. That tiebreak's winner is
    # arbitrary with respect to INTENT and is a stable FIXED POINT: every merge
    # re-derives the same winner and re-pushes it, so retrying can never win.
    # Measured  -- two live write attempts plus an offline simulation
    # over the real bytes in BOTH arg orders, all four losing to the incumbent.
    #
    # This adopts the SAME per-field tier _merge_rb_record / _merge_guard_record /
    # _merge_sig_record already use -- deliberately NOT a transplant of a
    # sibling's record-level key. guard-1153 addition (1) forbids moving a merge
    # tier between handlers without re-deriving it against MERGE GRANULARITY, and
    # a record-level stamp inside a per-field handler degrades to
    # newer-write-wins-everything, deterministically discarding concurrent
    # amendments to the record's other fields (). It is also why the
    # goal's own recommended option -- keying BASE LWW on one node-level sub-day
    # stamp the way PROGRESSION does -- is NOT what landed: PROGRESSION governs
    # three tightly-coupled fields one writer bumps together, whereas BASE is the
    # open-ended default class, so a node-level stamp would be a foreign
    # timestamp for every BASE field except the one just written.
    #
    # Strictly BELOW the MAX / NEWER / PROGRESSION / CALIBRATION loops so recency
    # can never regress a counter, un-advance a monotonic date, or revert a
    # data-derived calibration downgrade. Backfill-safe: with no stamps on either
    # side both _field_stamp calls return "" (_ts_key(None)), the sides tie, and
    # out[k] keeps the base-pick value -- byte-identical to the pre-change merge
    # for every node until writers start stamping.
    #
    # Commutative: the visited key set is the INTERSECTION (same under swap), and
    # when the stamps differ the newer side wins regardless of arg order; when
    # they tie nothing is assigned and out keeps the content-fixed base value.
    for k, va in a.items():
        if k not in b or k == _AMEND_STAMP_FIELD:
            continue
        if _classify_tree_field(k) != "BASE":
            continue
        sa, sb = _field_stamp(a, k), _field_stamp(b, k)
        if sa != sb:
            out[k] = va if sa > sb else b[k]
    # Preserve loser-only fields the base lacks (-a fresh-eyes fix):
    # authored BASE fields (origin_goal_id / valid_from / domain_class) are NOT
    # self-correcting, so a loser-only one must not be silently dropped. `_lose`
    # is content-fixed (symmetric via _order_by_ts) and every class field is
    # already in `out` from the loops above, so this stays commutative and only
    # adds base-absent keys. Mirrors the id-keyed handlers' loser-key union.
    for k, v in _lose.items():
        if k not in out:
            out[k] = v
    return out


def _classify_tree_field(field: str) -> str:
    """The FIELD-CLASSIFICATION map as a TOTAL function: every per-node field name
    -> its merge class ("MAX" | "NEWER" | "PROGRESSION" | "CALIBRATION" |
    "STRUCTURAL" | "BASE").
    Named classes get a dedicated rule in _merge_tree_node; STRUCTURAL is deferred
    to g-001-313-b; BASE rides the newer-last_updated LWW base. Total by
    construction -- an unrecognized (future) field defaults to BASE, the safe
    self-correcting class -- so the map "covers all per-node fields" by design."""
    if field in _TREE_MAX_FIELDS:
        return "MAX"
    if field in _TREE_NEWER_FIELDS:
        return "NEWER"
    if field in _TREE_PROGRESSION_FIELDS:
        return "PROGRESSION"
    if field in _TREE_CALIBRATION_FIELDS:
        return "CALIBRATION"
    if field in _TREE_STRUCTURAL_FIELDS:
        return "STRUCTURAL"
    return "BASE"


# --- _tree.yaml node-MAP structural merge (-b) ----------------------
# -a reconciles a SINGLE node's non-structural fields. This sub-goal
# (-b) reconciles the whole `nodes:` map's STRUCTURE -- children /
# parent / depth / child_count / node_type -- where a naive per-node children
# UNION corrupts parent/child consistency. Canonical failure: machine A moves
# node Z from parent P to parent N (Z.parent=N, Z in N.children, Z NOT in
# P.children); machine B keeps Z under P. A naive children-union leaves Z in BOTH
# N.children and P.children while Z.parent is only one of them -- a symmetry
# violation that, once wired (-c) onto the live ~1140-node tree, corrupts
# it.
#
# The robust reconcile is PARENT-AUTHORITATIVE: `parent` is the single source of
# truth (reconciled LWW-by-last_updated inside _merge_tree_node -- the later
# edit's parent wins), and children / depth / child_count / node_type are DERIVED
# from the reconciled parents AFTER the per-node merge. Deriving children from
# parent GUARANTEES parent/child symmetry AND no orphaned children by
# construction: a node appears in exactly the children list of the parent it
# actually points to, and that list only ever names keys that exist. Every
# derived list is SORTED, so the result is byte-identical regardless of (a, b)
# order (the module-wide commutativity invariant). -c LANDED: the
# bytes->bytes merge_tree handler (parse YAML -> merge nodes map +
# tree_growth_log union -> serialize, with CRLF handling) wraps these helpers
# and is registered in _HANDLERS ("_tree.yaml": merge_tree).


def _rebuild_tree_structure(merged: Dict[str, dict]) -> None:
    """IN-PLACE structural rebuild of a merged node map: derive children /
    child_count / node_type / depth from each node's reconciled `parent`, so the
    structure is internally consistent (parent/child symmetry + no orphaned
    children) no matter how the two sides diverged. Deterministic (children
    SORTED); depends only on `merged`, so the whole map merge stays commutative.
    Mutates only the freshly-merged node dicts (never the caller's inputs)."""
    # 1. children: derive from parent. children[P] = the keys whose parent == P.
    children_of: Dict[str, list] = {k: [] for k in merged}
    for k in merged:
        p = merged[k].get("parent")
        if p is not None and p in children_of:
            children_of[p].append(k)
    for k, node in merged.items():
        kids = sorted(children_of[k])              # SORTED -> byte-deterministic
        node["children"] = kids
        node["child_count"] = len(kids)
        # node_type is leaf/interior, fully derived from whether the node has
        # children (verified: _tree.yaml node_type is only ever leaf|interior).
        node["node_type"] = "interior" if kids else "leaf"
    # 2. depth: recompute as (parent depth + 1); a root (no parent, or a parent
    # outside the merged map) keeps its merged depth. Memoized + cycle-guarded so
    # a pathological parent cycle can never infinite-loop. A parent-move therefore
    # re-derives the moved subtree's depth to match its NEW parent.
    memo: Dict[str, int] = {}

    def _depth(key: str, visiting: frozenset) -> int:
        if key in memo:
            return memo[key]
        node = merged.get(key) or {}
        p = node.get("parent")
        if p is None or p not in merged or key in visiting:
            d = node.get("depth", 0)               # root / dangling parent / cycle
            d = d if isinstance(d, int) and not isinstance(d, bool) else 0
        else:
            d = _depth(p, visiting | {key}) + 1
        memo[key] = d
        return d

    for k in merged:
        merged[k]["depth"] = _depth(k, frozenset())


def _merge_tree_nodes_map(nodes_a: Dict[str, dict],
                          nodes_b: Dict[str, dict]) -> Dict[str, dict]:
    """Reconcile two `nodes:` maps ({node_key: node_dict}) from two machines.
    Node keys are UNIONED (a node on either side survives -> node count is
    preserved); a key on BOTH sides is field-merged via _merge_tree_node
    (g-001-313-a) and then the whole map's STRUCTURE is rebuilt from the
    reconciled parents (g-001-313-b). Emitted key order is SORTED so the bytes
    are identical regardless of (a, b) order (commutativity invariant). Returns
    a NEW map of NEW node dicts (inputs untouched); the bytes<->bytes merge_tree
    wrapper + tree_growth_log union + _HANDLERS registration are g-001-313-c."""
    if not isinstance(nodes_a, dict) or not isinstance(nodes_b, dict):
        # Degenerate guard (never happens for a real `nodes:` map) — content
        # tiebreak so the result is identical regardless of (a, b) order.
        if isinstance(nodes_a, dict):
            return nodes_a
        if isinstance(nodes_b, dict):
            return nodes_b
        return nodes_a if _canon(nodes_a) >= _canon(nodes_b) else nodes_b
    merged: Dict[str, dict] = {}
    for key in sorted(set(nodes_a) | set(nodes_b)):
        na, nb = nodes_a.get(key), nodes_b.get(key)
        if na is None:
            merged[key] = dict(nb) if isinstance(nb, dict) else nb
        elif nb is None:
            merged[key] = dict(na) if isinstance(na, dict) else na
        else:
            merged[key] = _merge_tree_node(na, nb)
    # Parent-authoritative structural rebuild -> parent/child symmetry + no
    # orphaned children by construction (the whole reason -b is split from -a).
    _rebuild_tree_structure(merged)
    return merged


def _tree_structural_integrity(merged: Dict[str, dict]) -> List[str]:
    """Return the list of structural-integrity VIOLATIONS in a merged node map
    (empty == clean). Checks the invariants g-001-313-b guarantees: (1) no
    orphaned children (every child key exists as a node), (2) parent/child
    symmetry both directions (child in P.children <=> child.parent == P),
    (3) no dangling parent references (every non-null parent key exists as a
    node — added g-001-324 after fresh-eyes caught the `p in keys` false
    negative). Node count is the caller's check (compare len(merged) against
    the input key union). Drives the adversarial test pass; also usable as a
    post-merge assertion. NOTE: parent CYCLES (self-parent, a<->b) are
    semantic validity, out of this checker's structural scope — the depth
    walk in _rebuild_tree_structure cycle-guards them, and a dedicated
    acyclicity check is a separate future concern."""
    issues: List[str] = []
    keys = set(merged)
    for k in sorted(merged):
        node = merged[k]
        for c in node.get("children", []) or []:
            if c not in keys:
                issues.append(f"orphan: {k}.children references missing node {c}")
            elif merged[c].get("parent") != k:
                issues.append(
                    f"asymmetry: {k}.children has {c} but {c}.parent="
                    f"{merged[c].get('parent')!r}")
        p = node.get("parent")
        if p is not None:
            if p not in keys:
                # Dangling parent: the node references a parent slug that is
                # absent from the merged map (e.g. the parent was removed on
                # one machine before the merge). The node is a parentless
                # orphan with a broken reference — no existing node lists it
                # as a child, so the symmetry check below would never see it.
                # The old `p in keys` guard silently passed this as clean
                # (, fresh-eyes review of -b).
                issues.append(f"dangling: {k}.parent={p!r} references missing node")
            elif k not in (merged[p].get("children") or []):
                issues.append(f"asymmetry: {k}.parent={p!r} but {p}.children lacks {k}")
    return issues


# --- _tree.yaml TOP-LEVEL assembly + dispatcher handler (-c) ---------
# The a/b helpers above reconcile the `nodes:` map (per-node field merge +
# parent-authoritative structural rebuild). This sub-goal (C) assembles the full
# document: it merges the SEVEN non-node top-level keys and wires merge_tree into
# _HANDLERS so _tree.yaml is finally a registered both-diverged freeze shape.
# Every top-level rule is a symmetric function of (a, b) -> commutative, same as
# the node reconcile. Symmetry of the RULES is necessary but not sufficient for
# byte-identity: a value can survive a _canon-tie dedup carrying the LOSER's
# dict-key insertion order (or a scalar's int-vs-float / str-vs-date form), which
# sort_keys=False would then serialize arg-order-dependently. merge_tree therefore
# applies a terminal _canonicalize_for_merge pass so the output bytes are a pure
# function of CONTENT -> merge_tree(a, b) is byte-identical to merge_tree(b, a).


def _dump_tree_yaml(data) -> bytes:
    """Byte-exact serializer for _tree.yaml: the SAME parameters as
    _fileops.locked_modify_yaml, which every routine writer of the index goes
    through (tree.py's cmd_*, retrieve.py, utilization-feedback,
    tree-front-matter-sync) and which the daemon's _write_tree_locked and
    tree.write_tree mirror -- CSafeDumper, default_flow_style=False,
    sort_keys=False (preserve the winner's key order), allow_unicode=True, default
    width (rb-2949: match the file's OWN writer's flags). It used to match
    write_tree's old flow-style, width-200 form; a merged file then differed in
    style from the next routine write, which restyled it whole (g-115-5032: 19,779
    changed lines on the live index). yaml.dump emits LF on both OSes, so a
    CRLF-written (Windows) input converges to LF output either arg order (the CRLF
    tolerance is automatic: PyYAML normalizes CRLF->LF on PARSE)."""
    return yaml.dump(data, Dumper=yaml.CSafeDumper, default_flow_style=False,
                     sort_keys=False, allow_unicode=True).encode("utf-8")


def _canonicalize_for_merge(obj, coerce_int_floats: bool = False):
    """Deep-canonicalize a merged _tree.yaml value so the serialized bytes are a
    pure function of CONTENT, independent of argument order (guard-907). Three
    normalizations, applied recursively BEFORE _dump_tree_yaml:
      1. dict keys SORTED — closes the sort_keys=False key-order commutativity gap:
         a value whose keys differ only in insertion order serialized differently
         depending on which arg's object survived a _canon-tie dedup (Defect 1 —
         top-level, node-level, entity_index values, cross_references list-dicts,
         tree_growth_log entries, maintenance nested dicts all shared this).
      2. integral float -> int (10.0 -> 10) — OPT-IN via `coerce_int_floats`, and
         OFF by default (g-115-4413). A count-like field carries the same VALUE but
         different bytes as int vs float (Defect 2). The justification is TREE-SPECIFIC
         and does not travel: a real tree.write_tree file only ever has int counts
         (len(nodes)), so this is a no-op on canonical input there and defends against
         a non-standard writer / hand-edit. It is NOT a no-op for the meta-index
         handlers, whose stores carry genuine float lists and float scores —
         backpressure.yaml active_monitors[].imp_k_samples is appended from
         meta-backpressure.py and a learning_value of exactly 0.0 is common. MEASURED
         before the fix: [1.0, 0.0, 0.5] -> [1, 0, 0.5], types [int, int, float]; and
         the same silent coercion hit step_attribution clarity 1.0, audit_baselines
         ratio 1.0 and skill_gaps score 1.0. So merge_tree opts IN and every meta-index
         handler takes the default. Non-integral floats (0.72 confidence) and bool (not
         a float) pass through untouched; nan/inf raise on int() and are left as-is.
         Key sorting (1) and the date fold (3) stay UNCONDITIONAL — they are the actual
         commutativity cure and no defect was measured in either.
      3. date/datetime -> isoformat str (Defect 3) — an UNQUOTED YAML date parses to
         datetime.date while the quoted form parses to str; both stringify to the
         same ISO text. tree.write_tree always quotes (str), so also a no-op on
         canonical input. `hasattr(.,'isoformat')` uniquely tags date/datetime (str
         lacks it, so an ISO string stays a str and matches the stringified date).
    Applied ONCE at merge_tree's return, this makes the WHOLE output tree canonical,
    so node-level dicts + scalars (b's helpers) are normalized without re-touching
    them. List ORDER is preserved (only dict keys sort) — tree_growth_log stays
    chronological. Idempotent: canonicalize(canonical) == canonical."""
    # The flag MUST thread through both recursive arms. Every value this helper
    # actually coerces is reached by recursion (a float lives inside a dict or a
    # list, never at the top level of a merged doc), so dropping it here would
    # leave the parameter provably inert while reading as a complete fix.
    if isinstance(obj, dict):
        return {k: _canonicalize_for_merge(obj[k], coerce_int_floats)
                for k in sorted(obj)}
    if isinstance(obj, list):
        return [_canonicalize_for_merge(v, coerce_int_floats) for v in obj]
    if isinstance(obj, float):
        if not coerce_int_floats:
            return obj
        try:
            if obj == int(obj):
                return int(obj)
        except (ValueError, OverflowError):
            pass  # nan / inf -> leave as-is
        return obj
    if hasattr(obj, "isoformat"):  # datetime.date / datetime.datetime
        return obj.isoformat()
    return obj


def _tree_growth_log_union(a_log, b_log):
    """Order-preserving union of two tree_growth_log lists. Entries are append-only
    chronological events {op, node, children, date, reason}; identity is
    (op, node, date). A naive _canon-sort of the whole entry would scramble history,
    so the union is emitted in CHRONOLOGICAL (date, op, node) order -- a total,
    arg-order-independent order (commutative) that PRESERVES the log's meaning. On an
    identity clash (same op/node/date, differing children/reason) the content-larger
    canonical entry wins (deterministic). Non-dict entries key by their canonical
    form so they dedup with themselves and sort deterministically."""
    a_log = a_log if isinstance(a_log, list) else []
    b_log = b_log if isinstance(b_log, list) else []
    by_id: Dict[tuple, object] = {}
    for entry in list(a_log) + list(b_log):
        if isinstance(entry, dict):
            key = ("d", str(entry.get("op", "")), str(entry.get("node", "")),
                   str(entry.get("date", "")))
        else:
            key = ("x", _canon(entry), "", "")
        prev = by_id.get(key)
        if prev is None or _canon(entry) > _canon(prev):
            by_id[key] = entry

    def _sort_key(entry):
        if isinstance(entry, dict):
            return (str(entry.get("date", "")), str(entry.get("op", "")),
                    str(entry.get("node", "")), _canon(entry))
        return ("", "", "", _canon(entry))

    return sorted(by_id.values(), key=_sort_key)


def _sorted_list_union(la, lb):
    """Set-union of two lists, deduped + sorted by canonical form (deterministic,
    arg-order-independent). Handles unhashable elements (dicts) via _canon. Used for
    unmapped_categories / cross_references (both currently empty but structurally
    lists that only ever grow)."""
    seen: Dict[str, object] = {}
    for item in list(la) + list(lb):
        seen[_canon(item)] = item
    return [seen[k] for k in sorted(seen)]


def _dict_key_union(ea, eb):
    """Per-key union of two dicts (the lexicographically-greater canonical form
    wins a same-key clash — NOT the larger one, see _order_by_ts;
    a key on ONE side is kept). Keys emitted SORTED for byte-stability. Used for
    entity_index."""
    merged: Dict[str, object] = {}
    for k in sorted(set(ea) | set(eb)):
        va, vb = ea.get(k), eb.get(k)
        if va is None:
            merged[k] = vb
        elif vb is None:
            merged[k] = va
        else:
            merged[k] = va if _canon(va) >= _canon(vb) else vb
    return merged


def _merge_tree_maintenance(ma, mb):
    """Reconcile the top-level maintenance cadence block. Per-key: numeric -> MAX
    (grow-only cadence counters), else lexicographically-greater canonical (NOT
    larger — see _order_by_ts). For the fixed-width
    ISO timestamps the block carries, lexicographically-greater canonical IS the strictly-newer
    value (lexical compare == chronological, per _newer's own contract), so no
    separate ISO detection is needed. Commutative + deterministic; a key on ONE side
    is kept. Keys emitted SORTED for byte-stability."""
    if not isinstance(ma, dict):
        ma = {}
    if not isinstance(mb, dict):
        mb = {}
    merged: Dict[str, object] = {}
    for k in sorted(set(ma) | set(mb)):
        va, vb = ma.get(k), mb.get(k)
        if va is None:
            merged[k] = vb
        elif vb is None:
            merged[k] = va
        elif (isinstance(va, (int, float)) and not isinstance(va, bool)
              and isinstance(vb, (int, float)) and not isinstance(vb, bool)):
            merged[k] = max(va, vb)
        else:
            merged[k] = va if _canon(va) >= _canon(vb) else vb
    return merged


def _iso_day(value) -> Optional[str]:
    """The YYYY-MM-DD a stamp starts with (a str, date or datetime), else None."""
    day = str(value)[:10] if value is not None else ""
    digits = day[:4] + day[5:7] + day[8:]
    ok = len(day) == 10 and day[4] + day[7] == "--" and digits.isascii() and digits.isdigit()
    return day if ok else None


def _growth_days(log) -> Tuple[Dict[str, set], Dict[str, str]]:
    """One side's tree_growth_log as merge_tree's deletions read it: ({key: the days of
    its PRUNE rows}, {key: the latest day any other row names it, as its node or among
    its children}). A row whose date is not an ISO day counts for neither."""
    prunes: Dict[str, set] = {}
    touched: Dict[str, str] = {}
    for e in log if isinstance(log, list) else []:
        day = _iso_day(e.get("date")) if isinstance(e, dict) else None
        if day is None:
            continue
        if e.get("op") == "PRUNE":
            if e.get("node"):
                prunes.setdefault(str(e["node"]), set()).add(day)
            continue
        kids = e.get("children") if isinstance(e.get("children"), list) else []
        for k in [e.get("node")] + kids:
            if k and day > touched.get(str(k), ""):
                touched[str(k)] = day
    return prunes, touched


def _last_touch(node, key: str, touched: Dict[str, str]) -> Optional[str]:
    """The latest day the holder touched `key`: the node's last_updated, its progression
    and calibration stamps and each per-field amendment stamp (edits g-115-1683 keeps off
    last_updated), and its growth-log rows naming the key (a reparent stamps nothing
    else). None when the node is not a dict or its last_updated is not an ISO day: such a
    key is never dropped."""
    if not isinstance(node, dict) or _iso_day(node.get("last_updated")) is None:
        return None
    amended = node.get("amended_fields")
    stamps = [node.get("last_updated"), node.get("progression_updated_at"),
              node.get("calibration_updated_at"), touched.get(key)]
    stamps += list(amended.values()) if isinstance(amended, dict) else []
    return max(d for d in map(_iso_day, stamps) if d)


def _unseen_prunes(nodes_a: Dict[str, dict], nodes_b: Dict[str, dict], log_a, log_b) -> set:
    """The node keys merge_tree drops before its key union: the deletions a union cannot
    express (guard-1072). A key held by ONE side goes when the other side's log has a
    PRUNE row for it that the holder's log lacks, dated no earlier than the holder's last
    touch of the node (_last_touch): the holder never saw that removal and has not
    touched the node since, so its copy is a stale one coming back (2 of the 5
    PRUNE-logged keys had come back, 2026-10-23). Only a PRUNE row drops a key: a side
    that merely lacks keys (a stub, a truncated copy) drops nothing (guard-7566). A key
    that a node of the merged index names as its parent stays, so nothing is orphaned.
    Limits. Rows and stamps carry days, so a touch on the removal's own day counts as
    before it: the removal wins that day, over a same-day edit or a key minted again that
    day. A holder whose log already holds the PRUNE row counts as having seen it and keeps
    the key: a key an older daemon unioned back, or one kept to hold up a child that later
    went, stays until it is removed again. Symmetric in (a, b), so the merge stays
    commutative."""
    (pa, ta), (pb, tb) = _growth_days(log_a), _growth_days(log_b)
    drop = set()
    for key in set(nodes_a) ^ set(nodes_b):
        node, held, other, touched = ((nodes_a[key], pa, pb, ta) if key in nodes_a
                                      else (nodes_b[key], pb, pa, tb))
        unseen = other.get(key, set()) - held.get(key, set())
        touch = _last_touch(node, key, touched) if unseen else None
        if touch is not None and touch <= max(unseen):
            drop.add(key)
    parents: Dict[str, str] = {}
    if drop:
        for k in set(nodes_a) | set(nodes_b):
            a, b = nodes_a.get(k), nodes_b.get(k)
            n = (_merge_tree_node(a, b) if isinstance(a, dict) and isinstance(b, dict)
                 and a.get("parent") != b.get("parent") else (a if isinstance(a, dict) else b))
            if isinstance(n, dict) and n.get("parent") is not None:
                parents[k] = str(n["parent"])
    while True:
        held_up = {p for k, p in parents.items() if k not in drop} & drop
        if not held_up:
            return drop
        drop -= held_up


def merge_tree(local: bytes, remote: bytes) -> bytes:
    """Field-level reconcile of two _tree.yaml documents — the 4th and highest-
    blast-radius both-diverged freeze shape (g-001-313; ~966KB / ~1140-node tree).
    Base = the newer top-level `last_updated` snapshot (LWW so any opaque/future
    top-level key rides along), then each field below overrides with its natural
    merge:
      - nodes               : _merge_tree_nodes_map (a per-node field merge + b
                              parent-authoritative structural rebuild), after
                              dropping each key the other side's PRUNE row says
                              was removed and the holder has not touched since
                              (_unseen_prunes)
      - tree_growth_log     : order-preserving union by (op, node, date) identity,
                              emitted in chronological (date, op, node) order
      - last_updated        : strictly-newer wins (monotonic index stamp)
      - total_entities      : numeric MAX (grow-only entity count)
      - unmapped_categories : sorted set-union
      - cross_references    : sorted set-union
      - entity_index        : per-key union (content-larger on a same-key clash)
      - maintenance         : per-key cadence merge (MAX numeric / newer ISO)
    CRLF tolerance is automatic (PyYAML normalizes CRLF->LF on parse; yaml.dump
    emits LF), so a Windows-written CRLF file converges either arg order. Output is
    CANONICAL — _canonicalize_for_merge deep-sorts dict keys, folds integral floats
    to int, and stringifies dates before _dump_tree_yaml — so the bytes are a pure
    function of CONTENT. This is a deliberate divergence from tree.write_tree's
    insertion-order format, REQUIRED for commutativity per guard-907 (a value
    differing only in key order or scalar type must serialize identically regardless
    of arg order). YAML key order is semantic-free: safe_load round-trips the
    canonical form identically and the next tree.write_tree preserves it. Commutative:
    every rule is a symmetric function of (a, b) — merge_tree(a, b) == merge_tree(b, a)
    byte-for-byte."""
    a = yaml.safe_load(local.decode("utf-8")) or {}
    b = yaml.safe_load(remote.decode("utf-8")) or {}
    if not isinstance(a, dict) or not isinstance(b, dict):
        # Degenerate (a valid _tree.yaml is always a dict). Serialize the
        # content-chosen value through the canonical path rather than returning
        # raw input bytes, so two byte-differing-but-content-equal non-dicts
        # still converge either arg order (Defect 4).
        chosen = a if _canon(a) >= _canon(b) else b
        return _dump_tree_yaml(
            _canonicalize_for_merge(chosen, coerce_int_floats=True))
    win, _lose = _order_by_ts(a, b, "last_updated")
    out = dict(win)  # LWW base — winner's key order + opaque top-level keys ride along
    # nodes: a/b per-node + structural reconcile
    na = a.get("nodes") if isinstance(a.get("nodes"), dict) else {}
    nb = b.get("nodes") if isinstance(b.get("nodes"), dict) else {}
    drop = _unseen_prunes(na, nb, a.get("tree_growth_log"), b.get("tree_growth_log"))
    out["nodes"] = _merge_tree_nodes_map({k: v for k, v in na.items() if k not in drop},
                                         {k: v for k, v in nb.items() if k not in drop})
    # tree_growth_log: order-preserving chronological union
    out["tree_growth_log"] = _tree_growth_log_union(
        a.get("tree_growth_log"), b.get("tree_growth_log"))
    # last_updated: strictly-newer (win already holds it, but state it explicitly)
    lua, lub = a.get("last_updated"), b.get("last_updated")
    if lua is not None or lub is not None:
        out["last_updated"] = lua if (_newer(lua, lub) or lua == lub) else lub
    # total_entities: grow-only MAX
    te = [v for v in (a.get("total_entities"), b.get("total_entities"))
          if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if te:
        out["total_entities"] = max(te)
    # unmapped_categories / cross_references: sorted set-union
    for f in ("unmapped_categories", "cross_references"):
        la = a.get(f) if isinstance(a.get(f), list) else []
        lb = b.get(f) if isinstance(b.get(f), list) else []
        if la or lb:
            out[f] = _sorted_list_union(la, lb)
    # entity_index: per-key union
    ea = a.get("entity_index") if isinstance(a.get("entity_index"), dict) else {}
    eb = b.get("entity_index") if isinstance(b.get("entity_index"), dict) else {}
    if ea or eb:
        out["entity_index"] = _dict_key_union(ea, eb)
    # maintenance: per-key cadence merge (only when either side has one)
    if isinstance(a.get("maintenance"), dict) or isinstance(b.get("maintenance"), dict):
        out["maintenance"] = _merge_tree_maintenance(
            a.get("maintenance"), b.get("maintenance"))
    # Terminal canonicalization (guard-907): make the serialized bytes a pure
    # function of CONTENT so merge_tree(a,b) == merge_tree(b,a) byte-for-byte even
    # when a value differs only in dict-key insertion order (survived a _canon-tie
    # dedup) or scalar TYPE. One pass normalizes the whole tree incl. node-level
    # dicts + scalars from a/b's helpers, so those need no per-site sort.
    # coerce_int_floats=True: merge_tree is the ONE caller the float->int fold was
    # justified for (int counts from len(nodes)); the meta-index handlers take the
    # default and keep their genuine floats ().
    return _dump_tree_yaml(_canonicalize_for_merge(out, coerce_int_floats=True))


# byte-deterministic without matching the domain writer's dump style.
def merge_outcome_metrics(local: bytes, remote: bytes) -> bytes:
    try:
        a = yaml.safe_load(local.decode("utf-8")) or {}
        b = yaml.safe_load(remote.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001 — unparseable side -> content tiebreak
        a = b = None
    if isinstance(a, dict) and isinstance(b, dict):
        ta, tb = a.get("updated_at"), b.get("updated_at")
        if _newer(ta, tb):
            return local
        if _newer(tb, ta):
            return remote
    # Equal / missing / unparseable timestamps: content tiebreak on the raw
    # bytes (deterministic, arg-order-independent).
    return local if local >= remote else remote


# --- cost-snapshot.json : whole-file point-in-time snapshot -> newest wins ----
# (.) Writer inventory read per rb-245: TWO producers,
# cost-snapshot-refresh.py and daily-cost-report.sh, both rebuild the WHOLE object
# through the shared build_snapshot() and write it with open(dest, "w") +
# json.dump. So it is a snapshot, not a record set: nothing to union, no removal
# path to resurrect (guard-1816), and every writer describes the SAME subject (one
# billing reading, no box field), so the later reading supersedes the earlier one
# (rb-9872's mis-keyed class does not apply). Staleness is read from generated_at
# INSIDE the file, never from mtime, so writing the winner cannot disable the
# refresh's stale trigger (guard-1871). Cures the both-diverged wedges on record:
# 2026-09-02 (539 sweeps, a CRLF/LF split alone: text-mode open("w") writes CRLF
# on Windows, LF on POSIX), 2026-09-22, and 2026-10-17..19 (1,633 sweeps, a
# generation split). The winner's OWN bytes are returned, as in
# merge_outcome_metrics. An equal generated_at (the pure CRLF/LF case included)
# falls to a raw-byte tiebreak that is a function of CONTENT, never of role
# (guard-907); the CRLF side sorts higher, so every box converges on it.
def _cost_snapshot_generated_at(data: bytes):
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except Exception:  # noqa: BLE001 — a torn / unparseable side sorts oldest
        return None
    return doc.get("generated_at") if isinstance(doc, dict) else None


def merge_cost_snapshot(local: bytes, remote: bytes) -> bytes:
    ta, tb = _cost_snapshot_generated_at(local), _cost_snapshot_generated_at(remote)
    if _newer(ta, tb):
        return local
    if _newer(tb, ta):
        return remote
    return local if local >= remote else remote


# --- strategic-scan-world-snapshot.json : whole-file snapshot -> newest wins --
# (.) Sibling of cost-snapshot.json above, kept as its own pair so the
# pinned cost handler stays untouched. strategic_scan_world.py rebuilds the WHOLE
# object from world stores (tree summary + world aspirations), so it is a
# snapshot, not a record set: nothing to union, no removal path to resurrect
# (guard-1816), and every writer describes the SAME subject (the world at one
# instant, no per-box field), so the later reading supersedes the earlier one.
# The writer publishes at most once per cadence window, but two boxes can still
# land a write on one object in the same minute; with no handler that is class
# (b) fence-only and the 412 is a permanent wedge (governed-store-write-classes.md).
# Staleness is read from computed_at INSIDE the file, never from mtime, so writing
# the winner cannot extend the window (guard-1871). An equal computed_at falls to
# a raw-byte tiebreak that is a function of CONTENT, never of role (guard-907).
# world/readings/intake-pressure.json (§3a) is registered to this handler too: one
# reading of one subject (the world queue), rebuilt whole by intake_pressure.publish.
def _scan_world_snapshot_computed_at(data: bytes):
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except Exception:  # noqa: BLE001 — a torn / unparseable side sorts oldest
        return None
    return doc.get("computed_at") if isinstance(doc, dict) else None


def merge_strategic_scan_world_snapshot(local: bytes, remote: bytes) -> bytes:
    ta, tb = _scan_world_snapshot_computed_at(local), _scan_world_snapshot_computed_at(remote)
    if _newer(ta, tb):
        return local
    if _newer(tb, ta):
        return remote
    return local if local >= remote else remote


# --- evolution event streams : revision_id-keyed, status-monotonic ----------
# (, from the 2026-07-18 12-file both-diverged repair .)
# The four evolution streams ({self,skill,rule,script}-evolution.jsonl) were
# proposed as plain line-union, but the rb-245 writer read DISPROVED
# append-only: evolution-record.py APPENDS stubs (status=awaiting_completion),
# then evolution-complete.py rewrite_stream() REWRITES the stub line in place
# (status -> final, reasoning filled) and evolution-stub-expiry.py
# locked_modify_jsonl REWRITES it to expired. A line-union would RESURRECT the
# awaiting_completion version beside its finalized/expired twin, false-firing
# the force_evolution_finalize precheck gate (evolution-stub-pending-check
# counts pending stubs) forever. So: union keyed by revision_id, same-id
# copies merged STATUS-MONOTONICALLY — the more terminal status wins
# (awaiting_completion < awaiting_acks < expired < final; a real completion
# beats the honest-fallback expiry). Deterministic output order by (ts,
# revision_id, canon) -> byte-commutative (guard-907).
_EVO_STATUS_RANK = {"awaiting_completion": 0, "awaiting_acks": 1,
                    "expired": 2, "final": 3}


def _merge_evolution_record(a: dict, b: dict) -> dict:
    ra = _EVO_STATUS_RANK.get(str(a.get("status")), 0)
    rb_ = _EVO_STATUS_RANK.get(str(b.get("status")), 0)
    if ra != rb_:
        return a if ra > rb_ else b
    # Same status: newer ts wins; equal/missing -> content tiebreak.
    w, _l = _order_by_ts(a, b, "ts")
    # Canon tie = identical parsed content, but key ORDER may have diverged —
    # _order_by_ts then returns its first arg, which is side-dependent. Emit
    # sorted-key order on divergence ( pattern) so bytes stay
    # side-independent (guard-907).
    if _canon(a) == _canon(b):
        return _commutative_key_order(a, b, w)
    return w


def merge_evolution_stream(local: bytes, remote: bytes) -> bytes:
    """Commutative merge for the evolution event streams. Records keyed by
    revision_id (defensive fallback: whole-record canonical identity for any
    malformed line without one); same-key copies resolved status-monotonically
    via _merge_evolution_record. Output sorted by (ts, revision_id, canon) —
    a pure function of the merged content set (guard-907)."""
    merged: Dict[object, dict] = {}
    for rec in _parse_jsonl(local) + _parse_jsonl(remote):
        rid = rec.get("revision_id")
        key = ("rev", str(rid)) if rid else ("canon", _canon(rec))
        merged[key] = (_merge_evolution_record(merged[key], rec)
                       if key in merged else rec)
    out = sorted(merged.values(),
                 key=lambda r: (str(r.get("ts") or ""),
                                str(r.get("revision_id") or ""), _canon(r)))
    return _dump_jsonl(out)


# --- infra-health.yaml : per-component newest-activity-wins ------------------
# (.) Writer: infra-health.py via locked_modify_yaml — per-component
# in-place mutation of {last_success, last_failure, consecutive_failures,
# streak_started_at, ...}. A component's fields are internally consistent
# (streak math), so the reconcile unit is the WHOLE component record, won by
# the side with the newest activity timestamp (max of last_success /
# last_failure) — never a field-mix. Component keys union (a component probed
# on only one box survives). Top-level non-component keys (none today,
# defensive) union with per-key canon tiebreak.
def _infra_component_ts(c) -> str:
    if not isinstance(c, dict):
        return ""
    return max(str(c.get("last_success") or ""),
               str(c.get("last_failure") or ""))


def merge_infra_health(local: bytes, remote: bytes) -> bytes:
    try:
        a = yaml.safe_load(local.decode("utf-8")) or {}
        b = yaml.safe_load(remote.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001 — unparseable side -> byte tiebreak
        return local if local >= remote else remote
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return local if local >= remote else remote
    ca = a.get("components") if isinstance(a.get("components"), dict) else {}
    cb = b.get("components") if isinstance(b.get("components"), dict) else {}
    comps: Dict[str, object] = {}
    for name in sorted(set(ca) | set(cb)):
        xa, xb = ca.get(name), cb.get(name)
        if xa is None or xb is None:
            comps[name] = xa if xb is None else xb
            continue
        ta, tb = _infra_component_ts(xa), _infra_component_ts(xb)
        if ta != tb:
            comps[name] = xa if ta > tb else xb
        elif _canon(xa) != _canon(xb):
            comps[name] = xa if _canon(xa) > _canon(xb) else xb
        elif isinstance(xa, dict) and isinstance(xb, dict):
            # Canon tie: identical content, possibly diverged key order —
            # side-independent order via  pattern (guard-907).
            comps[name] = _commutative_key_order(xa, xb, xa)
        else:
            comps[name] = xa
    out: Dict[str, object] = {"components": comps}
    for k in sorted((set(a) | set(b)) - {"components"}):
        va, vb = a.get(k), b.get(k)
        if va is None or vb is None:
            out[k] = va if vb is None else vb
        elif _canon(va) != _canon(vb):
            out[k] = va if _canon(va) > _canon(vb) else vb
        elif isinstance(va, dict) and isinstance(vb, dict):
            out[k] = _commutative_key_order(va, vb, va)
        else:
            out[k] = va
    return _dump_yaml(out)


# --- goal-selection-strategy.yaml : version-winner + applications_log union --
# (.) Versioned meta-strategy: writers are whole-file/field RMW
# (meta-yaml.py set, meta-init.py seed, goal-selector.py applications_log
# append via locked_modify_yaml). Reconcile: the side with the HIGHER version
# wins the strategy body (tie -> newer last_updated -> canon); the
# applications_log telemetry list is entry-UNIONED from both sides (dedup by
# full canonical identity, chronological (ts, canon) order) then RE-CAPPED at
# the writer's own FIFO cap of 200 (goal-selector._APPLICATIONS_LOG_CAP —
# the cap is a legitimate delete path a naive union would resurrect; same
# re-cap pattern as merge_skill_relations' co_invocation_log).
_GSS_APPLICATIONS_LOG_CAP = 200


def merge_goal_selection_strategy(local: bytes, remote: bytes) -> bytes:
    try:
        a = yaml.safe_load(local.decode("utf-8")) or {}
        b = yaml.safe_load(remote.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001
        return local if local >= remote else remote
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return local if local >= remote else remote

    def _ver(d):
        v = d.get("version")
        return v if isinstance(v, (int, float)) else -1

    if _ver(a) != _ver(b):
        w = a if _ver(a) > _ver(b) else b
    elif str(a.get("last_updated") or "") != str(b.get("last_updated") or ""):
        w = a if str(a.get("last_updated") or "") > str(b.get("last_updated") or "") else b
    elif _canon(a) != _canon(b):
        w = a if _canon(a) > _canon(b) else b
    else:
        # Canon tie: identical content, possibly diverged key order — a bare
        # "pick a" is side-dependent and breaks byte-commutativity
        # (guard-907; caught by test_serialization_order_commutative).
        # Sorted-key order on divergence per the  pattern.
        w = _commutative_key_order(a, b, a)
    out = dict(w)
    la = a.get("applications_log") if isinstance(a.get("applications_log"), list) else []
    lb = b.get("applications_log") if isinstance(b.get("applications_log"), list) else []
    seen: Dict[str, dict] = {}
    for e in la + lb:
        seen.setdefault(_canon(e), e)
    log = sorted(seen.values(),
                 key=lambda e: (str((e or {}).get("ts") if isinstance(e, dict) else "") or "",
                                _canon(e)))
    if len(log) > _GSS_APPLICATIONS_LOG_CAP:
        log = log[-_GSS_APPLICATIONS_LOG_CAP:]
    out["applications_log"] = log
    return _dump_yaml(out)


# --- hypothesis-category-bindings.json : key-union on a derived map ----------
# (.) Writer: tree-accuracy-sync.py until , when the category
# registry took the place of this map. The handler stays for as long as a box on
# older code can still write the file: a full-file rewrite of a FLAT
# {category: node-key} string map derived from tree state. Keys union; a same-key
# value conflict has no per-key timestamp to arbitrate, so the canonical-larger
# value wins deterministically. sort_keys serialization matches that writer's own
# dump style (indent=2, sort_keys=True).
_BINDING_UNBOUND = "__none__"  # that writer's mark for a category with no node


def merge_hypothesis_category_bindings(local: bytes, remote: bytes) -> bytes:
    try:
        a = json.loads(local.decode("utf-8")) or {}
        b = json.loads(remote.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001
        return local if local >= remote else remote
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return local if local >= remote else remote
    out: Dict[str, object] = {}
    for k in sorted(set(a) | set(b)):
        va, vb = a.get(k), b.get(k)
        if va is None or vb is None:
            out[k] = va if vb is None else vb
        elif _BINDING_UNBOUND in (va, vb):
            # : the unbound sentinel is a reducer JUDGMENT, not a
            # derived value, so it must outlive a peer that still holds the old
            # pin; canon-larger would let any lowercase node key beat "__none__".
            out[k] = _BINDING_UNBOUND
        else:
            out[k] = va if _canon(va) >= _canon(vb) else vb
    # No trailing newline — byte-matches tree-accuracy-sync.py's own dump so a
    # merge that changes nothing semantically converges instead of re-diverging.
    return json.dumps(out, indent=2, sort_keys=True).encode("utf-8")


# --- meta RMW indexes (): keyed union + DERIVED-FIELD recompute ----
# Residual scope of  after its original premise was superseded. All
# three are own-cloud-synced (absent from owncloud_sync._EXCLUDE_DIRS/_NAMES/
# _GLOBS) and routed to merge=ayoai-ledger, but had NO handler -- so a
# both-diverged write hit the driver fail-safe and FROZE instead of self-healing.
# Each writer was read BEFORE registering (rb-245); those reads DISQUALIFIED 7 of
# the 10 files the goal named -- dispositions recorded in the triage block inside
# _HANDLERS below.

_IMPK_WINDOWS = (5, 10, 20)


def _impk_learning_value(entry) -> float:
    """learning_value coerced to float, never raising. meta-impk's own
    recompute does NOT coerce (it would crash on a malformed entry); a merge
    handler must never crash, so it degrades a bad value to 0.0 instead."""
    if not isinstance(entry, dict):
        return 0.0
    try:
        return float(entry.get("learning_value", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def _ts_sort_key(entry, field: str = "date"):
    """(normalized-timestamp, canon) total order for a record list.

    Normalization is delegated to the module's ``_ts_key`` (guard-371) rather
    than re-spelled here: str(datetime) uses a space where ISO strings use 'T',
    and " " (0x20) sorts BELOW "T" (0x54), so a bare str() ranks a NEWER
    unquoted YAML stamp under any older quoted one sharing the date. This
    helper originally inlined that ``.replace(" ", "T")``, which was correct but
    was a SECOND copy of a normalizer alpha had just unified across 12 sites
    (msg-20260728-100804-alpha-4734, severity:invalidates on this file) — and a
    duplicate normalizer only has to survive one future edit to _ts_key to start
    disagreeing with it silently. One spelling, one place.

    _canon is the second key so a normalized TIE cannot resolve by arg order,
    which is what keeps the sort commutative (guard-907)."""
    d = entry.get(field) if isinstance(entry, dict) else None
    return (_ts_key(d), _canon(entry))


def merge_improvement_velocity(local: bytes, remote: bytes) -> bytes:
    """Union merge for meta/improvement-velocity.yaml (imp@k telemetry).

    Writer read (rb-245) -- meta-impk.py cmd_record APPENDS one entry to
    ``entries`` and then RECOMPUTES ``rolling_averages`` from the tail. There is
    no prune/cap/rewrite path, so a content line-union cannot resurrect anything.
    (The ``improvement-velocity.yaml: 50`` in _fileops._PER_FILE_SNAPSHOT_CAP
    caps .history SNAPSHOTS, not entries -- it is not an eviction path.)

    ``rolling_averages`` is DERIVED from ``entries[-w:]`` and is RECOMPUTED
    here, never carried from a side: guard-1153 -- a derived field left to the
    opaque LWW default silently republishes the losing side's window. The
    ARITHMETIC mirrors cmd_record (mean of the last w learning_values, round 4,
    0.0 when fewer than w entries exist); the WINDOW does not. cmd_record takes
    its tail in APPEND order, this takes it in (date, canon) order, so the two
    agree only while date order and append order agree over the last w.
    MEASURED on the live file 2026-07-29: 6269 entries, 0 missing ``date``, but
    **81 date-order inversions** against append order -- real, just not currently
    inside the last-20. Bounded and self-healing: convergence is unaffected
    (every box runs this same handler) and the next ``impk record`` recomputes
    from the writer's own tail. Do NOT "fix" the divergence by dropping the sort
    -- see the next paragraph for why the sort is load-bearing.

    Entries are emitted sorted by (date, canon). Sorting is load-bearing beyond
    byte-commutativity: the averages are computed from the TAIL, so an unsorted
    union would make the DERIVED values arg-order-dependent even when the entry
    SET is identical -- merge(a,b) != merge(b,a) in VALUE, not just in bytes.

    Emits ONLY ``entries`` + ``rolling_averages``. meta-impk's
    validate_velocity_structure RAISES on any other top-level key, so passing an
    unknown key through would yield a file its own writer refuses to read back
    (checked at both post-read and pre-write)."""
    try:
        a = yaml.safe_load(local.decode("utf-8")) or {}
        b = yaml.safe_load(remote.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001 -- unparseable side -> content tiebreak
        return local if local >= remote else remote
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return local if local >= remote else remote

    seen: Dict[str, object] = {}
    for e in (a.get("entries") or []) + (b.get("entries") or []):
        seen.setdefault(_canon(e), e)
    entries = sorted(seen.values(), key=_ts_sort_key)

    rolling: Dict[str, float] = {}
    for w in _IMPK_WINDOWS:
        if len(entries) >= w:
            rolling[f"window_{w}"] = round(
                sum(_impk_learning_value(e) for e in entries[-w:]) / w, 4)
        else:
            rolling[f"window_{w}"] = 0.0

    return _dump_yaml_default({"entries": entries, "rolling_averages": rolling})


# skill-evaluate.py module constants, mirrored so the handler stays a PURE
# function of its two inputs. Deliberately NOT read from
# meta/skill-quality-strategy.yaml at merge time: if two boxes carried
# different dimension_weights they would compute different `overall` from
# identical evaluations and the fenced-PUT loop would ping-pong forever
# (guard-907's exact deadlock). A deployment that customizes the weights gets a
# merged `overall` recomputed with these defaults, which self-heals to the
# customized value on the next `skill-evaluate score` write -- the same
# derived-field/self-correcting tradeoff merge_pipeline_meta already takes.
# (Verified 2026-07-29: the live strategy file's weights equal these defaults,
# so the divergence is latent, not active.)
_SQ_DIMENSIONS = ("safety", "completeness", "executability",
                  "maintainability", "cost_awareness")
_SQ_WEIGHTS = {"safety": 0.30, "completeness": 0.25, "executability": 0.20,
               "maintainability": 0.15, "cost_awareness": 0.10}
_SQ_ROLLING_WINDOW = 20


def _sq_aggregate(evaluations: List[object]) -> Dict[str, float]:
    """Byte-for-byte mirror of skill-evaluate.compute_aggregate/compute_overall."""
    if not evaluations:
        return {d: 0.0 for d in list(_SQ_DIMENSIONS) + ["overall"]}
    count = len(evaluations)
    means: Dict[str, float] = {}
    for dim in _SQ_DIMENSIONS:
        total = 0.0
        for e in evaluations:
            if isinstance(e, dict):
                try:
                    total += float(e.get(dim, 0.0) or 0.0)
                except (TypeError, ValueError):
                    pass
        means[dim] = round(total / count, 4)
    means["overall"] = round(
        sum(means[d] * _SQ_WEIGHTS.get(d, 0.0) for d in _SQ_DIMENSIONS), 4)
    return means


def merge_skill_quality(local: bytes, remote: bytes) -> bytes:
    """Skill-keyed union for meta/skill-quality.yaml.

    Writer read (rb-245) -- skill-evaluate.py cmd_score (and its daemon twin
    mind_api/src/meta/skill_evaluate.py) APPENDS one evaluation under
    ``skills.<name>.evaluations``, FIFO-caps that list at ROLLING_WINDOW=20,
    recomputes ``aggregate`` from the surviving list, and increments
    ``total_evaluations`` by 1.

    Three fields, three DIFFERENT rules -- this is the guard-1153 record, and
    treating them uniformly is the defect it names:

    * ``evaluations`` -- content-union, sorted by (date, canon), then RE-CAPPED
      at 20 from the tail. Without the re-cap a merge resurrects FIFO-evicted
      evaluations and grows the list past the writer's own bound (the same
      trap merge_skill_relations' co_invocation_log cap exists for).
    * ``aggregate`` -- fully DERIVED; recomputed from the merged+capped list.
      Never carried from a side.
    * ``total_evaluations`` -- NOT len(evaluations). The writer increments it
      unconditionally, so it counts every evaluation ever recorded INCLUDING
      those the FIFO cap evicted; deriving it from the list would silently
      reset a long-lived skill's lifetime count to <=20. It is a genuinely
      monotonic, never-repaired counter, so guard-1153's sanctioned shape is
      MAX. MAX is knowingly LOSSY under true concurrent divergence (base 10,
      +3 on one box and +2 on the other yields 13, not 15) -- accepted per
      rb-5718: a resolution that is more faithful for ONE merge but
      non-convergent is strictly worse than a slightly lossy one that
      converges. It is floored at len(evaluations) so the pair can never be
      internally contradictory.

    ``last_updated`` takes the strictly-newer value (never rolled back), keyed
    through ``_ts_key`` (guard-371) rather than a hand-rolled replace — see the
    _ts_sort_key docstring for why the duplicate spelling is the hazard."""
    try:
        a = yaml.safe_load(local.decode("utf-8")) or {}
        b = yaml.safe_load(remote.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001
        return local if local >= remote else remote
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return local if local >= remote else remote

    out = dict(a) if _canon(a) >= _canon(b) else dict(b)

    sa = a.get("skills") if isinstance(a.get("skills"), dict) else {}
    sb = b.get("skills") if isinstance(b.get("skills"), dict) else {}
    if sa or sb or "skills" in a or "skills" in b:
        merged: Dict[str, object] = {}
        for name in sorted(set(sa) | set(sb)):
            ra, rb = sa.get(name), sb.get(name)
            if not isinstance(ra, dict) or not isinstance(rb, dict):
                # One side absent/malformed -> take the dict side, else canon.
                merged[name] = (ra if isinstance(ra, dict)
                                else rb if isinstance(rb, dict)
                                else (ra if _canon(ra) >= _canon(rb) else rb))
                continue
            seen: Dict[str, object] = {}
            for e in (ra.get("evaluations") or []) + (rb.get("evaluations") or []):
                seen.setdefault(_canon(e), e)
            evals = sorted(seen.values(), key=_ts_sort_key)
            if len(evals) > _SQ_ROLLING_WINDOW:
                evals = evals[-_SQ_ROLLING_WINDOW:]

            def _count(rec):
                try:
                    return int(rec.get("total_evaluations", 0) or 0)
                except (TypeError, ValueError):
                    return 0

            rec = dict(ra) if _canon(ra) >= _canon(rb) else dict(rb)
            rec["evaluations"] = evals
            rec["aggregate"] = _sq_aggregate(evals)
            rec["total_evaluations"] = max(_count(ra), _count(rb), len(evals))
            merged[name] = _commutative_key_order(ra, rb, rec)
        out["skills"] = merged

    lu_a, lu_b = a.get("last_updated"), b.get("last_updated")
    if lu_a is not None or lu_b is not None:
        candidates = [v for v in (lu_a, lu_b) if v is not None]
        # _ts_key (guard-371), not a hand-rolled replace. THREE inline copies
        # coexisted with _ts_key in this file — two in merge_skill_relations
        # ('s own fresh-eyes hardening pass) and this one — because
        # each author rediscovers the need locally at the comparison site.
        # Fixing only the site that prompted you is how the others survive
        # (fresh-eyes msg-20260729-162641-foxtrot-5006).
        out["last_updated"] = max(
            candidates, key=lambda v: (_ts_key(v), _canon(v)))

    return _dump_yaml_default(_commutative_key_order(a, b, out))


def merge_strategy_archive(local: bytes, remote: bytes) -> bytes:
    """id-keyed union for meta/strategy-archive.yaml (``archive:`` list of
    sa-NNN records).

    Writer read (rb-245): NO code writer -- the store is LLM-maintained via
    Edit, which is precisely why it can both-diverge across boxes without any
    script serializing the writes. Records are append-mostly post-mortems of
    retired strategies; nothing deletes, so a union cannot resurrect. Same-id
    divergence resolves by content tiebreak (canon-max), and output is sorted
    by (id, canon) so the bytes are arg-order-independent (guard-907).

    Non-dict / id-less entries are deduped by content and sorted last rather
    than dropped -- the union promise holds for malformed rows too."""
    try:
        a = yaml.safe_load(local.decode("utf-8")) or {}
        b = yaml.safe_load(remote.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001
        return local if local >= remote else remote
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return local if local >= remote else remote

    out = dict(a) if _canon(a) >= _canon(b) else dict(b)

    if "archive" in a or "archive" in b:
        by_id: Dict[str, object] = {}
        loose: List[object] = []
        for r in ((a.get("archive") or []) + (b.get("archive") or [])):
            if isinstance(r, dict) and r.get("id") is not None:
                k = str(r["id"])
                prev = by_id.get(k)
                by_id[k] = r if prev is None or _canon(r) >= _canon(prev) else prev
            else:
                loose.append(r)
        merged = [by_id[k] for k in sorted(by_id)]
        merged += sorted({_canon(r): r for r in loose}.values(), key=_canon)
        out["archive"] = merged

    return _dump_yaml_default(_commutative_key_order(a, b, out))


def _sg_merge_generation(a: dict, b: dict) -> dict:
    """Reconcile two copies of the SAME ``generation`` number.

    Unlike the id-keyed unions above, the divergent unit here is not a record
    that one side added -- it is the SAME record that BOTH sides mutated in
    place, because ``meta-generations.py cmd_update`` bumps ``generations[-1]``
    on every goal close. Field semantics are read off that writer:

      started / ended  MIN / MAX of the non-null sides. The generation began
                       when the FIRST box opened it and stopped being counted
                       when the LAST box closed it. ``ended`` stays null only
                       while BOTH sides are open -- a close is a monotonic act
                       and must dominate, the ``status``-retire precedent in
                       _merge_rb_record.
      goals_completed  MAX, deliberately NOT sum. Each box increments its own
                       copy from a COMMON ancestor, so summing double-counts
                       every goal already present on both sides -- and the
                       double-count is unbounded under repeated merges, which
                       is precisely how a counter ledger stops converging. MAX
                       is commutative and never invents work. Its cost is REAL
                       and is NOT self-healing: increments unique to the losing
                       side are lost permanently, because nothing recomputes
                       this field -- each box simply resumes incrementing from
                       the merged value. Do NOT borrow experience-meta.json's
                       "lossy-safe rollup self-heals on next write" rationale
                       here (an earlier draft of this docstring did): that
                       counter is DERIVED from the experience list, so its next
                       write repairs it, and goals_completed is derived from
                       nothing. Accepted anyway, deliberately -- the field is
                       soft telemetry for the generation ledger (reported by
                       cmd_close, and a >=3 floor on the peak update), so a
                       bounded under-count is cheap, while sum corrupts without
                       bound and a content tiebreak discards a whole side.
      best/worst_score MAX / MIN -- the writer literally computes them that way.
      metrics          per-key MAX via _merge_counters, EXCEPT the derived
                       average below.
      avg_learning_value  RECOMPUTED from the merged total and count, never
                       carried (guard-1153). Carrying it is the failure this
                       file's sibling tests call load-bearing: the union is
                       visible in a diff, the staleness is not. Arithmetic
                       mirrors cmd_update exactly (round(total/goals, 4), 0.0
                       at zero goals), so unlike merge_improvement_velocity's
                       window there is no writer/handler disagreement to
                       self-heal -- this recompute is exact.
      parameter_snapshot  content tiebreak. It is a point-in-time capture of
                       config, so a union would fabricate a snapshot that was
                       never live on either box.

    Everything else falls to the deterministic canon tiebreak, and key order is
    canonicalized so distinct-key adds stay byte-commutative (guard-907)."""
    out = dict(a) if _canon(a) >= _canon(b) else dict(b)

    for fld, pick in (("started", min), ("ended", max)):
        vals = [v for v in (a.get(fld), b.get(fld)) if v is not None]
        if vals:
            out[fld] = pick(vals, key=_ts_key)
        elif fld in a or fld in b:
            out[fld] = None

    for fld, pick in (("goals_completed", max), ("best_score", max),
                      ("worst_score", min)):
        vals = [v for v in (a.get(fld), b.get(fld))
                if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if vals:
            out[fld] = pick(vals)

    ma, mb = a.get("metrics"), b.get("metrics")
    if isinstance(ma, dict) or isinstance(mb, dict):
        metrics = _merge_counters(ma if isinstance(ma, dict) else {},
                                  mb if isinstance(mb, dict) else {})
        if "avg_learning_value" in metrics:
            total = metrics.get("total_learning_value", 0.0)
            goals = out.get("goals_completed", 0)
            # bool is a subclass of int, so both operands need the explicit
            # exclusion -- guarding only `goals` let a True total_learning_value
            # through and produced avg=0.2 (measured, fresh-eyes probe P1).
            metrics["avg_learning_value"] = (
                round(total / goals, 4)
                if isinstance(total, (int, float)) and not isinstance(total, bool)
                and isinstance(goals, int) and not isinstance(goals, bool)
                and goals > 0
                else 0.0)
        out["metrics"] = metrics

    return _commutative_key_order(a, b, out)


def merge_strategy_generations(local: bytes, remote: bytes) -> bytes:
    """Merge for meta/strategy-generations.yaml (the evolution generation ledger).

    Writer read (rb-245) -- meta-generations.py. ``cmd_open`` APPENDS a new
    generation and ``cmd_update`` / ``cmd_close`` MUTATE ``generations[-1]`` in
    place. There is no prune or cap, so a union cannot resurrect a pruned row;
    but because the tail row is rewritten on every goal close, two live boxes
    diverge on the SAME generation within minutes. That is why this handler is
    a same-key FIELD merge (_sg_merge_generation) and not the id-union its
    siblings use -- a canon tiebreak across the whole row would silently
    discard one box's counter increments.

    Top-level fields:
      generations         union by ``generation``, field-merged on collision,
                          emitted in generation order. Rows that are not dicts
                          or carry no ``generation`` are deduped by content and
                          sorted last rather than dropped.
      current_generation  RECOMPUTED as max(generation) -- a pure function of
                          the merged list, so carrying it could name a
                          generation the merged file does not contain.
      peak_score /        MAX-dominant, NOT recomputed. These are a monotone
      peak_generation     high-water mark, not a pure function of current
                          state: the writer only ever raises peak_score, and a
                          recompute over the merged rows would silently LOWER
                          it whenever the winning generation's running average
                          has since fallen. The distinction against
                          ``avg_learning_value`` above is the whole point --
                          accumulators take MAX, pure-derived fields get
                          recomputed (guard-1153 governs the second kind only).
                          peak_generation follows whichever side owns the
                          higher score; an exact tie takes the lower generation
                          so the pair stays arg-order-independent.

    NOT registered by g-115-3863, which triaged ten meta indexes: this file was
    in neither its registered trio nor its disqualified seven, so it is a plain
    gap rather than a reversed disposition (g-115-3980)."""
    try:
        a = yaml.safe_load(local.decode("utf-8")) or {}
        b = yaml.safe_load(remote.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001 -- unparseable side -> content tiebreak
        return local if local >= remote else remote
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return local if local >= remote else remote

    out = dict(a) if _canon(a) >= _canon(b) else dict(b)

    if "generations" in a or "generations" in b:
        by_num: Dict[int, dict] = {}
        loose: List[object] = []
        for r in ((a.get("generations") or []) + (b.get("generations") or [])):
            num = r.get("generation") if isinstance(r, dict) else None
            if isinstance(num, int) and not isinstance(num, bool):
                prev = by_num.get(num)
                by_num[num] = r if prev is None else _sg_merge_generation(prev, r)
            else:
                loose.append(r)
        merged: List[object] = [by_num[k] for k in sorted(by_num)]
        merged += sorted({_canon(r): r for r in loose}.values(), key=_canon)
        out["generations"] = merged
        if by_num:
            out["current_generation"] = max(by_num)

    # max over the (score, generation) pairs, then min over the tied winners --
    # both order-independent, so the pair survives an argument swap intact.
    peaks = [(v, g) for v, g in ((a.get("peak_score"), a.get("peak_generation")),
                                 (b.get("peak_score"), b.get("peak_generation")))
             if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if peaks:
        best = max(v for v, _ in peaks)
        winners = [g for v, g in peaks if v == best]
        gens = [g for g in winners
                if isinstance(g, int) and not isinstance(g, bool)]
        out["peak_score"] = best
        # A non-int generation is malformed rather than impossible; fall back to
        # the canon tiebreak so even that path stays arg-order-independent.
        out["peak_generation"] = min(gens) if gens else max(winners, key=_canon)

    return _dump_yaml_default(_commutative_key_order(a, b, out))


# --- registration -----------------------------------------------------------
def merge_backpressure(local: bytes, remote: bytes) -> bytes:
    """Merge for meta/backpressure.yaml (the meta-change rollback monitor).

    Writer read (rb-245) -- meta-backpressure.py. This file is a STATE MACHINE,
    not a flat ledger, and its two halves need OPPOSITE treatment:

      rollback_history    PURE APPEND (cmd_check:217
                          ``setdefault(...).append(rollback)``). No prune, no
                          cap, no rewrite -> id-union is safe.
      audit_only_skips    PURE APPEND (cmd_check:198). Same.
      active_monitors     A DRAINING QUEUE. Union is NOT safe here. It has two
                          independent removal paths: a CAP EVICTION
                          (cmd_monitor:94-96 ``if len >= max_active_monitors:
                          monitors.pop(0)``) and a STATUS-FILTER REBUILD
                          (cmd_check:225 / cmd_graduate:295
                          ``[m for m in monitors if m["status"]=="monitoring"]``).
                          A blind id-union across two boxes therefore
                          RESURRECTS monitors the other side already graduated,
                          rolled back, or evicted -- the exact hazard that moved
                          the registered ledgers off merge=union (g-115-2767).

    So active_monitors is reconstructed the way the WRITER reconstructs it,
    rather than unioned: merge each monitor by ``meta_change_id`` preferring the
    ADVANCED status (any terminal status beats "monitoring", because a terminal
    status is a decision one box already made and the other simply has not seen
    yet), then apply the writer's own ``status == "monitoring"`` filter, then
    drop anything the merged tombstone sets already account for.

    Cap eviction is the one exit route that leaves NO tombstone, so a monitor
    evicted on one side can reappear. That is deliberate and bounded: the entry
    is re-evicted on the next cmd_monitor past the cap, and an over-long list
    self-heals on the next cmd_check. Losing a rollback RECORD would not be
    recoverable; carrying a stale monitor for one iteration is.

    Two live boxes hand-resolved this file on 2026-07-31 (one fleet box and the Windows
    clone, hours apart) because it was routed to merge=ayoai-ledger by the
    wildcard with no handler behind it -- arriving with an unmerged index and
    ZERO conflict markers. The generic fallback in git-merge-ayoai-ledger.py
    stops that from WEDGING; this handler is what makes it merge CORRECTLY.
    (g-115-4253.)"""
    try:
        a = yaml.safe_load(local.decode("utf-8")) or {}
        b = yaml.safe_load(remote.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001 -- unparseable side -> content tiebreak
        return local if local >= remote else remote
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return local if local >= remote else remote

    out = dict(a) if _canon(a) >= _canon(b) else dict(b)

    def _by_id(rows):
        keyed, loose = {}, []
        for r in (rows or []):
            if isinstance(r, dict) and r.get("meta_change_id") is not None:
                keyed[r["meta_change_id"]] = r
            else:
                loose.append(r)
        return keyed, loose

    # --- append-only halves: id-union, deterministic order --------------------
    tombstoned = set()
    for field in ("rollback_history", "audit_only_skips"):
        if field not in a and field not in b:
            continue
        ka, la = _by_id(a.get(field))
        kb, lb = _by_id(b.get(field))
        merged = dict(kb); merged.update(ka)   # same-id: content tiebreak below
        for k in set(ka) & set(kb):
            merged[k] = ka[k] if _canon(ka[k]) >= _canon(kb[k]) else kb[k]
        tombstoned |= set(merged)
        # Loose rows carry no meta_change_id, so CONTENT is their only key. Emit
        # one row per distinct content in canon order — a pure function of
        # content, independent of which side arrived as `local` (guard-907).
        # The prior `la + lb` form was argument-order dependent (measured:
        # [aaa, bbb] vs [bbb, aaa]), and its `[:len(loose)]` truncation DROPPED
        # a distinct row whenever a duplicate sorted ahead of it — measured on
        # this append-only store, merging [X, X] with [Y] returned [X, X] and
        # lost Y outright. The map keeps the dedup the `loose` set was reaching
        # for while making the count exact instead of truncated.
        loose = {_canon(x): x for x in (la + lb)}
        out[field] = ([merged[k] for k in sorted(merged, key=str)]
                      + [loose[c] for c in sorted(loose)])

    # --- draining queue: rebuild, do NOT union --------------------------------
    if "active_monitors" in a or "active_monitors" in b:
        ka, la = _by_id(a.get("active_monitors"))
        kb, lb = _by_id(b.get("active_monitors"))
        rebuilt = {}
        for k in set(ka) | set(kb):
            ra, rb = ka.get(k), kb.get(k)
            if ra is None or rb is None:
                rebuilt[k] = ra if ra is not None else rb
                continue
            # a terminal status is a decision the other side has not seen yet
            adv = ra if str(ra.get("status")) != "monitoring" else rb
            base = rb if adv is ra else ra
            row = dict(base); row.update(adv)
            for num in ("goals_since_change",):
                va, vb = ra.get(num), rb.get(num)
                if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
                    row[num] = max(va, vb)
            sa, sb = ra.get("imp_k_samples"), rb.get("imp_k_samples")
            if isinstance(sa, list) and isinstance(sb, list):
                row["imp_k_samples"] = sa if len(sa) >= len(sb) else sb
            rebuilt[k] = row
        loose_m = {_canon(x): x for x in (la + lb)}  # content-keyed: order-free
        # The loose half gets the writer's OWN status filter too ().
        # Without it a row carrying no meta_change_id could never graduate, never
        # be rolled back and never drain -- measured pre-fix, a loose
        # {'note':'no-id','status':'graduated'} SURVIVED in the same run where the
        # id-keyed {'meta_change_id':'m9','status':'graduated'} was correctly
        # dropped. Only the STATUS half transfers: the tombstone check is keyed on
        # meta_change_id, which is by definition what a loose row lacks, so there
        # is nothing to look up for it. A non-dict loose row has no status to read
        # and is kept -- dropping it would be a silent data loss this goal did not
        # measure a need for.
        out["active_monitors"] = [
            rebuilt[k] for k in sorted(rebuilt, key=str)
            if str(rebuilt[k].get("status", "monitoring")) == "monitoring"
            and k not in tombstoned
        ] + [
            loose_m[c] for c in sorted(loose_m)
            if not isinstance(loose_m[c], dict)
            or str(loose_m[c].get("status", "monitoring")) == "monitoring"
        ]

    # Terminal canonicalization — the house cure for the sort_keys=False
    # key-order gap (; merge_tree applies it identically at both its
    # returns, lines 2859 / 2898). On a content TIE the `>=` tiebreak above is
    # true in BOTH call directions, so each direction keeps its own local's key
    # INSERTION order and emits different bytes for identical content. One pass
    # at the return makes the whole output a pure function of content
    # (guard-907) without disturbing the tiebreak or the house dump style.
    return yaml.dump(_canonicalize_for_merge(out),
                     default_flow_style=False, sort_keys=False).encode("utf-8")


# --- meta RMW indexes (, group B of ) -------------------

# DECLARED SOURCE: core/config/skill-gaps.yaml -> `gap_statuses` (). This
# frozenset is an inline copy, kept inline because the merge handler is a hot cross-box
# path that must not read YAML config per call. guard-426 permits that only with a
# pointer to the source AND a drift check: test_skill_gaps_hardening.py
# ::test_terminal_set_matches_declared_vocabulary diffs both names below against the
# declaration, so a status added there and forgotten here fails the suite.
_SKILL_GAP_TERMINAL = frozenset({"forged", "dismissed", "satisfied-by-extension"})

# NOT terminal -- the resolution has not shipped -- but still a DECISION one box
# already made, so it must outrank `registered` for exactly the reason a terminal
# status does. See _gap_status_rank. ()
_SKILL_GAP_DEFERRED = "deferred-to-goal"


def _gap_status_rank(status) -> int:
    """Merge precedence for a skill-gap status: terminal(2) > deferred(1) > other(0).

    Three tiers, not two, because `deferred-to-goal` sits between them: it is a
    recorded decision (so `registered` must not overwrite it and re-fire the forge
    goal) but it is not a resolution (so a terminal status, meaning the fix actually
    landed, must win over it).

    Rank comparison is commutative, and equal ranks fall through to the existing
    content tiebreak, so the handler stays a pure function of content (guard-907).
    """
    if status in _SKILL_GAP_TERMINAL:
        return 2
    return 1 if status == _SKILL_GAP_DEFERRED else 0


def _yaml_pair(local: bytes, remote: bytes):
    """Parse both sides as dicts, or return None when either side is unusable.

    Callers fall back to a CONTENT tiebreak on None, never to a positional
    (local/remote) choice — a positional fallback is not commutative (guard-907).
    """
    try:
        a = yaml.safe_load(local.decode("utf-8")) or {}
        b = yaml.safe_load(remote.decode("utf-8")) or {}
    except Exception:  # noqa: BLE001 -- unparseable side -> content tiebreak
        return None
    if not (isinstance(a, dict) and isinstance(b, dict)):
        return None
    return a, b


def merge_skill_gaps(local: bytes, remote: bytes) -> bytes:
    """Merge for meta/skill-gaps.yaml (the capability-gap registry).

    Writer read (rb-245) -- meta-yaml.py set_field (dotpath RMW), plus
    skill-analytics.py / skill-gaps-validate.py / scripts-referenced-gate.py.
    This is a READ-MODIFY-WRITE index, not an append log, so
    merge_append_only_jsonl is wrong for it. Shape:
    ``{last_updated: str, gaps: [ {id, status, times_encountered,
    encounter_log, first_seen, type, ...} ]}``.

    NOT hypothetical: aspirations-spark/SKILL.md records this file returning
    write_conflict 5/5 for zeta on 2026-07-26. With no handler a both-diverged
    412 safe-freezes it PERMANENTLY on the affected box, which takes that box's
    forge lane dark -- no gap can be registered or incremented, so
    times_encountered never reaches forge_threshold and no skill is ever forged
    from a detected gap.

    Per-field rules, each derived from the writer or from the live corpus:

      gaps              union by ``id`` (gap-NNN is the stable natural key).
      times_encountered MAX -- an INDEPENDENT ACCUMULATOR, deliberately NOT
                        recomputed from len(encounter_log). Measured over all
                        64 live gaps: 57 agree, 7 diverge, and in EVERY
                        divergent case the counter EXCEEDS the log (gap-006
                        2>1, gap-011 6>4, gap-013 2>1, gap-019 3>2, gap-028
                        7>6, +2); zero run the other way. That one-directional
                        skew is the fingerprint of a counter that increments
                        reliably while the log append intermittently fails --
                        so the counter is the more complete record. Recomputing
                        (the guard-1153 reflex, tempting at 89% agreement)
                        would silently DECREMENT those 7 and push each further
                        from forge_threshold.
      encounter_log     content-union (append-mostly evidence list).
      first_seen        EARLIEST wins. This is a first-observation, so the
                        accumulator rule INVERTS here; taking MAX would
                        silently rewrite history forward.
      status            THREE-tier precedence (_gap_status_rank), not two:
                        terminal > ``deferred-to-goal`` > everything else.
                        A terminal status (forged / dismissed /
                        satisfied-by-extension) is a decision one box already
                        made and the other has not seen yet; letting
                        ``registered`` win would re-open a closed gap and
                        re-fire the forge goal forever, which is the documented
                        duplication-gate dead end. ``deferred-to-goal``
                        (g-115-4457) is NOT terminal -- the resolution is
                        decided and tracked by an open goal but has not shipped
                        -- yet it is still a decision, so it takes the same
                        protection from ``registered`` while LOSING to a
                        terminal status. Note this handler is a THIRD reader of
                        gap status: both aspirations-evolve Step 9 and
                        aspirations-spark Phase 6.5 assert they are "the only
                        readers of gap status", and they are wrong. Any new
                        status must be added HERE as well, or a cross-box merge
                        silently reverts it.
      other fields      canonical-content tiebreak (pure function of content).
    """
    parsed = _yaml_pair(local, remote)
    if parsed is None:
        return local if local >= remote else remote
    a, b = parsed

    out = dict(a) if _canon(a) >= _canon(b) else dict(b)

    def _merge_gap(x: dict, y: dict) -> dict:
        g = dict(y) if _canon(x) >= _canon(y) else dict(x)
        g.update({k: v for k, v in (x if _canon(x) >= _canon(y) else y).items()})
        # accumulator: MAX (see docstring -- NOT recomputed from the log)
        tx, ty = x.get("times_encountered"), y.get("times_encountered")
        if isinstance(tx, int) or isinstance(ty, int):
            g["times_encountered"] = max(
                tx if isinstance(tx, int) else 0,
                ty if isinstance(ty, int) else 0,
            )
        # evidence list: content-union
        if "encounter_log" in x or "encounter_log" in y:
            g["encounter_log"] = _union_dict_list(
                x.get("encounter_log") or [], y.get("encounter_log") or [])
        # first observation: EARLIEST wins (inverts the accumulator rule)
        fx, fy = x.get("first_seen"), y.get("first_seen")
        if fx and fy:
            g["first_seen"] = min(str(fx), str(fy))
        elif fx or fy:
            g["first_seen"] = fx or fy
        # decision: TERMINAL > deferred-to-goal > everything else (_gap_status_rank).
        # Equal ranks fall through to the whole-record content tiebreak, exactly as
        # before -- this preserves every prior outcome and only ADDS the middle tier.
        sx, sy = x.get("status"), y.get("status")
        rx, ry = _gap_status_rank(sx), _gap_status_rank(sy)
        if rx != ry:
            g["status"] = sx if rx > ry else sy
        elif rx >= 2 and sx != sy:
            g["status"] = sx if _canon(sx) >= _canon(sy) else sy
        return g

    if "gaps" in a or "gaps" in b:
        keyed: Dict[object, dict] = {}
        loose: list = []
        for row in list(a.get("gaps") or []) + list(b.get("gaps") or []):
            if isinstance(row, dict) and row.get("id") is not None:
                k = _canon(row["id"])
                keyed[k] = _merge_gap(keyed[k], row) if k in keyed else row
            else:
                loose.append(row)
        merged = [keyed[k] for k in sorted(keyed)]
        merged += _union_dict_list(loose, [])
        out["gaps"] = merged

    lu = [str(x) for x in (a.get("last_updated"), b.get("last_updated")) if x]
    if lu:
        out["last_updated"] = max(lu)

    return yaml.dump(_canonicalize_for_merge(out),
                     default_flow_style=False, sort_keys=False).encode("utf-8")


def merge_step_attribution(local: bytes, remote: bytes) -> bytes:
    """Merge for meta/step-attribution.yaml (reflection step attribution).

    Writer read (rb-245) -- init-meta.sh seeds it; the live writer is
    .claude/skills/reflect-on-outcome/SKILL.md via meta-set. Confirmed
    cross-agent (the live execution_feedback list carries a foxtrot-authored
    entry), so it can genuinely both-diverge. Shape: ``{last_updated,
    total_reflections: int, steps: {}, execution_feedback: [ {goal_id, date,
    agent, clarity, scope_accuracy, verification_quality, note} ]}``.

    Per-field rules:

      execution_feedback  CONTENT-union, deliberately NOT keyed on ``goal_id``.
                          The record identity is (goal_id, agent) -- two agents
                          legitimately file feedback on the SAME goal -- and
                          the shared list-union helper dedups on the FIRST
                          present key field rather than a composite, so a
                          ``goal_id`` key would silently drop one agent's
                          record. Content-keying keeps both and still dedups
                          byte-identical rows. Known trade-off: a record EDITED
                          on one side survives as two rows rather than one.
                          That is the safe direction for an append-mostly
                          evidence log -- a visible duplicate beats a silent
                          loss -- and it is why this is not keyed.
      total_reflections   RECOMPUTED from the merged list, never carried and
                          never summed (guard-1153). Both sides forked from a
                          shared baseline, so summing double-counts it -- the
                          same no-common-ancestor trap as g-115-3978, where the
                          two-way (local, remote) signature means a handler
                          cannot see what each side inherited. Contrast
                          skill-gaps' times_encountered, which is MAX because
                          it was MEASURED to be an independent accumulator
                          rather than derived; the rule is not "always
                          recompute" but "recompute what is derived".
      steps               per-key merge, canonical-content tiebreak.
      last_updated        latest wins.
    """
    parsed = _yaml_pair(local, remote)
    if parsed is None:
        return local if local >= remote else remote
    a, b = parsed

    out = dict(a) if _canon(a) >= _canon(b) else dict(b)

    if "execution_feedback" in a or "execution_feedback" in b:
        merged_fb = _union_dict_list(a.get("execution_feedback") or [],
                                     b.get("execution_feedback") or [])
        out["execution_feedback"] = merged_fb
        # derived -> recompute from the merged evidence, never carry/sum
        if "total_reflections" in a or "total_reflections" in b:
            out["total_reflections"] = len(merged_fb)

    if "steps" in a or "steps" in b:
        sa = a.get("steps") if isinstance(a.get("steps"), dict) else {}
        sb = b.get("steps") if isinstance(b.get("steps"), dict) else {}
        steps = dict(sb)
        for k, v in sa.items():
            if k in steps and _canon(steps[k]) > _canon(v):
                continue
            steps[k] = v
        out["steps"] = {k: steps[k] for k in sorted(steps, key=_canon)}

    lu = [str(x) for x in (a.get("last_updated"), b.get("last_updated")) if x]
    if lu:
        out["last_updated"] = max(lu)

    return yaml.dump(_canonicalize_for_merge(out),
                     default_flow_style=False, sort_keys=False).encode("utf-8")


def merge_audit_baselines(local: bytes, remote: bytes) -> bytes:
    """Merge for meta/audit-baselines.yaml (the advisory drift ratchets).

    Writer read (rb-245) -- six ratchet writers append here
    (learning-routing-ratchet.py, experience-orphan-ratchet.py,
    eviction-conservation-ratchet.py, durability-property-check.py,
    skillmd-flag-audit.py, health-ledger-append.py). Shape: the TOP-LEVEL keys
    ARE the baseline names (there is no ``baselines:`` wrapper), each mapping to
    ``{baseline: int, last_recorded, last_verdict, history: [...], unit?,
    matcher?}``.

    DIRECTION IS NOT PER-BASELINE, and that is worth stating because the
    obvious defensive reading (six independent writers -> six possibly-different
    directions -> read all six) is wrong and expensive. The direction is fixed
    by the ratchet CONTRACT, which is the single source of truth:
    ``core/config/conventions/audit-baselines.md`` defines the ``ratcheted``
    verdict as "current < baseline. Baseline shrinks to current (ONE-WAY)" and
    names "letting the baseline grow on regression" as the anti-pattern that
    defeats the ratchet. Every baseline here counts a defect class
    (orphans, drift, unchecked writes, dangling citations), so every one
    ratchets DOWN.

      baseline       MIN. This is the whole invariant: a merge that took MAX
                     would let the worse of two boxes' baselines win and
                     silently un-ratchet the metric permanently -- the exact
                     anti-pattern the convention names. MIN is also the
                     conservative direction: it can only ever tighten.
      history        content-union (append-only evidence).
      last_recorded  latest wins.
      last_verdict   taken from whichever side recorded LAST, so the verdict
                     stays consistent with the reading that produced it rather
                     than being re-derived here from a baseline this handler
                     just changed.
      unit/matcher   static metadata -> canonical-content tiebreak.
    """
    parsed = _yaml_pair(local, remote)
    if parsed is None:
        return local if local >= remote else remote
    a, b = parsed

    out: Dict[str, object] = {}
    for name in sorted(set(a) | set(b), key=_canon):
        x, y = a.get(name), b.get(name)
        if not isinstance(x, dict) or not isinstance(y, dict):
            # present on one side only, or not a baseline record -> content pick
            out[name] = x if y is None else (y if x is None else
                                             (x if _canon(x) >= _canon(y) else y))
            continue
        hi = x if _canon(x) >= _canon(y) else y
        lo = y if hi is x else x
        rec = dict(lo)
        rec.update(hi)

        bx, by = x.get("baseline"), y.get("baseline")
        if isinstance(bx, int) and isinstance(by, int):
            rec["baseline"] = min(bx, by)          # one-way shrink (never grow)
        elif isinstance(bx, int) or isinstance(by, int):
            rec["baseline"] = bx if isinstance(bx, int) else by

        if "history" in x or "history" in y:
            rec["history"] = _union_dict_list(x.get("history") or [],
                                              y.get("history") or [])

        rx, ry = str(x.get("last_recorded") or ""), str(y.get("last_recorded") or "")
        if rx or ry:
            rec["last_recorded"] = max(rx, ry)
            later = x if rx >= ry else y
            if "last_verdict" in later:
                rec["last_verdict"] = later["last_verdict"]
        out[name] = rec

    return yaml.dump(_canonicalize_for_merge(out),
                     default_flow_style=False, sort_keys=False).encode("utf-8")


def merge_meta_index(local: bytes, remote: bytes) -> bytes:
    """Merge for the meta/ imp@k index (``meta.yaml``).

    Writer read (rb-245) -- meta-yaml.py set/append_log. Shape:
    ``{evaluation_count, sessions_evaluated, total_meta_changes,
    last_evaluation, overall_imp_k, last_session_imp_k, last_session_review}``.

    NOT dispatched by basename -- see ``merge_handler_for``. ``meta.yaml`` is a
    generic name and a SECOND one exists in this repo
    (``core/config/meta.yaml``, the framework config), so a plain _HANDLERS
    entry would capture the framework config too and apply an imp@k merge to
    it. The goal that added this handler flagged the hazard in advance; it is
    real, and confirmed by measurement rather than assumed.

      evaluation_count / sessions_evaluated / total_meta_changes
                        MAX. Monotonic counters incremented by the writer; each
                        box may have advanced further than the other, and MAX
                        keeps the more complete count. NOT summed -- both sides
                        forked from a shared baseline and summing double-counts
                        it (the no-common-ancestor trap, g-115-3978).
      overall_imp_k /   DERIVED metrics, taken WHOLE from whichever side
      last_session_imp_k / evaluated LAST rather than averaged. Averaging two
      last_session_review  ratios computed over different denominators produces
                        a number that describes neither run; carrying the
                        later-evaluated side keeps the metric consistent with
                        the evaluation that produced it.
      last_evaluation   latest wins (and is the key that selects the above).
    """
    parsed = _yaml_pair(local, remote)
    if parsed is None:
        return local if local >= remote else remote
    a, b = parsed

    out = dict(a) if _canon(a) >= _canon(b) else dict(b)
    for f in ("evaluation_count", "sessions_evaluated", "total_meta_changes"):
        xa, xb = a.get(f), b.get(f)
        if isinstance(xa, int) or isinstance(xb, int):
            out[f] = max(xa if isinstance(xa, int) else 0,
                         xb if isinstance(xb, int) else 0)

    ea, eb = str(a.get("last_evaluation") or ""), str(b.get("last_evaluation") or "")
    if ea or eb:
        later = a if ea >= eb else b
        out["last_evaluation"] = max(ea, eb)
        for f in ("overall_imp_k", "last_session_imp_k", "last_session_review"):
            if f in later:
                out[f] = later[f]

    return yaml.dump(_canonicalize_for_merge(out),
                     default_flow_style=False, sort_keys=False).encode("utf-8")


_HANDLERS: Dict[str, Callable[[bytes, bytes], bytes]] = {
    # id-keyed field-merge (records edited in place -> merge same-id copies)
    "reasoning-bank.jsonl": merge_reasoning_bank,
    "guardrails.jsonl": merge_guardrails,
    # their counter SIDECARS ( item 4). STATIC basenames -- exactly two,
    # from _utilization_store.KINDS -- so they belong in this dict, NOT in a
    # sixth path-pattern branch (those exist only for DYNAMIC basenames: shards,
    # date segments, health ledgers). Registered before the writer flips: an
    # unregistered name is write-class (b), where a stale fence is a permanent
    # wedge rather than a recoverable conflict.
    "reasoning-bank-utilization.jsonl": merge_utilization_counters,
    "guardrails-utilization.jsonl": merge_utilization_counters,
    # pattern signatures (): in-place-mutating writers (record-outcome
    # counter bumps, set-status retire) -> id-keyed field-merge, NOT line-union
    # (which would resurrect retired signatures). Mixed-format on-disk ids
    # (sig-001 legacy pad / sig-8+ unpadded) are preserved via the observed-form
    # id formatter — see merge_pattern_signatures.
    "pattern-signatures.jsonl": merge_pattern_signatures,
    # field-level YAML reconcile
    "team-state.yaml": merge_team_state,
    # aspiration/goal-id union (records edited in place)
    "aspirations.jsonl": merge_aspirations,
    # hypothesis pipeline: union by content-derived id + stage-monotonic
    # field-merge (records edited in place;  / rb-2849 — the
    # NON-multipart no_clobber freeze, sibling of bdab36ab's multipart fix).
    # pipeline-archive.jsonl shares the record shape AND the flow (resolve
    # moves live->archive), so it takes the same handler.
    "pipeline.jsonl": merge_pipeline,
    "pipeline-archive.jsonl": merge_pipeline,
    # aspirations-archive shares the record shape AND flow with aspirations
    # (complete/complete_intent/retire APPEND whole-aspiration records;
    # archive_sweep REWRITES normalizing via _normalize_terminal_goals_in) —
    # same handler. Writer inventory read per rb-245 (). Ported from
    # the  registry expansion at the  unwedge merge.
    "aspirations-archive.jsonl": merge_aspirations,
    # outcome metrics: whole-file derived snapshot -> LWW by updated_at
    # (; box-relative counter wart tracked in ).
    "outcome-metrics.yaml": merge_outcome_metrics,
    # cost snapshot: whole-file point-in-time snapshot -> newest generated_at wins
    # (; a CRLF/LF split alone froze it for 539 sweeps). Writers read per
    # rb-245 -- rationale at merge_cost_snapshot.
    "cost-snapshot.json": merge_cost_snapshot,
    # strategic-scan world snapshot (): whole-file snapshot -> newest
    # computed_at wins; rationale at merge_strategic_scan_world_snapshot.
    "strategic-scan-world-snapshot.json": merge_strategic_scan_world_snapshot,
    # intake-pressure reading (goal-intake-management.md §3a): the same whole-file
    # snapshot shape, so the same newest-computed_at handler.
    "intake-pressure.json": merge_strategic_scan_world_snapshot,
    # forged-skills registry (): keyed dict union under skills: —
    # append-mostly rows (retirement = status field, never deletion), so a
    # row on either side survives; same-name divergence -> whole-record
    # newer-forged_date/richer/_canon winner. CURE for the  +
    #  stale-base row-clobber incidents.
    "forged-skills.yaml": merge_forged_skills,
    # category registry (): rows unioned by id, newest copy wins, aliases unioned;
    # an absorbed row is dropped by the alias that names its id. Declines any other file that
    # happens to have this name.
    "categories.yaml": merge_category_registry,
    # skill-relations graph (): sibling registry to forged-skills —
    # forged_relations list unioned by (source,target,type), co_invocation_log
    # entry-unioned then re-capped at the writers' own cap (cmd_co_invoke's
    # tail-cap is a legitimate delete path a naive union would resurrect).
    "skill-relations.yaml": merge_skill_relations,
    # tree-debt telemetry (): verified append-only by reading BOTH
    # writers (rb-245) — CLI tree.py + daemon tree_write.py, zero rewriters.
    "tree-debt.jsonl": merge_append_only_jsonl,
    # goal-selector anomaly telemetry: append-only.
    "goal-selector-anomalies.jsonl": merge_append_only_jsonl,
    # board read-cursors: append-only per-agent read receipts.
    "coordination-reads.jsonl": merge_append_only_jsonl,
    "decisions-reads.jsonl": merge_append_only_jsonl,
    # store-hygiene archive sinks (): jsonl_hygiene compact/rotate
    # APPENDS moved retired/superseded records archive-FIRST via
    # locked_modify_jsonl and NOTHING deletes from an archive (bounded-by-
    # design, the hygiene glob explicitly never matches *-archive*). Two boxes
    # compacting independently diverge these — line-union matches the writers'
    # documented at-least-once tolerance ("a crash leaves the moved records in
    # BOTH files — recoverable archive dup, never a live loss"). Caveat: the
    # same id archived on two boxes after divergent utilization increments
    # keeps BOTH lines (distinct bytes = distinct events); restore flows read
    # by id and pick the newest — union-over-collapse is deliberate here.
    "guardrails-archive.jsonl": merge_append_only_jsonl,
    "reasoning-bank-archive.jsonl": merge_append_only_jsonl,
    "pattern-signatures-archive.jsonl": merge_append_only_jsonl,
    # Triaged NOT-registered ( audit, dispositions on record):
    #   world/journal.jsonl — 12-byte "placeholder" seed artifact, zero
    #     writers found (agents journal into agents/<name>/journal.jsonl);
    #     freeze is a no-op on a file nothing writes.
    #   world/sources.yaml — reflect-on-outcome LLM read-modify-write
    #     reliability registry (keyed by source id, low write frequency);
    #     freeze acceptable until divergence is ever observed — the fix then
    #     is a keyed union à la merge_forged_skills with counter-max fields.
    #   Remaining world-root telemetry logs (curation-log, precheck-eval-log,
    #     *-sweep-metrics, etc.) — single-writer flows; registration deferred
    #     until a second writer or observed divergence justifies it.
    "findings-reads.jsonl": merge_append_only_jsonl,
    "general-reads.jsonl": merge_append_only_jsonl,
    # 5th board read-cursor ( — froze at streak 5 in the 2026-07-18
    # both-diverged backlog): same board.py mark-read locked_append_jsonl
    # writer as the four registered above.
    "reasoning-reads.jsonl": merge_append_only_jsonl,
    # spark questions: union by stable text identity (survives candidate ->
    # question promotion), counter-MAX + derived yield_rate recompute
    # (rb-2849 — frozen alongside pipeline.jsonl).
    "spark-questions.jsonl": merge_spark_questions,
    # append-only logs -> LINE-UNION (records immutable; verified append-only
    # per-store by reading each writer, rb-245 / ):
    "evolution-log.jsonl": merge_append_only_jsonl,
    # evolution-log-archive.jsonl (): the rotation sink of the line above.
    #  rotates meta/evolution-log.jsonl at 10,000 lines and the sink is
    # written only by that rotation (an append of the moved front slice), so it takes
    # the live stream's handler, as changelog-archive.jsonl does below.
    "evolution-log-archive.jsonl": merge_append_only_jsonl,
    "productivity-snapshots.jsonl": merge_append_only_jsonl,
    "gate-firings.jsonl": merge_append_only_jsonl,
    "trigger-firings.jsonl": merge_append_only_jsonl,
    # notification send-ledger (): append-only send log written by
    # notification_outreach.py / notify_dispatch.py (both "append one row"). It is
    # governed-store write-class (b) -- no reconciler below the write -- so unregistered
    # the stale If-Match fence is a PERMANENT wedge, not a retry (measured wedged 528
    # consecutive sweeps on a fleet box; merge_handler_for returned None). Append-only VERIFIED
    # per guard-1816: a grep of both writers for prune|trim|rotate|truncate|rewrite|
    # filter|evict|unlink|del returns nothing and the schema carries no mutation flag.
    # The 20 byte-identical duplicate lines present today are the SAME send double-logged
    # (unique ntf-<ts>-<agent>-<hash> id per distinct event), which line-union correctly
    # collapses; a distinct event is never lost.
    "notifications-sent.jsonl": merge_append_only_jsonl,
    # citation-credit dedup ledger (): multi-writer — every box's
    # reducer sweeps its local HEAD and claims commits here, so unregistered
    # it would safe-freeze on the first both-diverged conflict (rb-3150 class)
    # and cross-box dedup would silently decay into double-crediting.
    # Append-only VERIFIED per guard-1816's standard: exactly one writer
    # (citation-credit-sweep.py, locked_append_jsonl claim-first rows) and no
    # prune/trim/rotate/rewrite path exists.
    "citation-credit-ledger.jsonl": merge_append_only_jsonl,
    # utilization-correction audit ledger (): one row per correction
    # filed through utilization-correct.sh, on any box. Multi-writer by design --
    # every Body may correct a mis-credit on the shared reasoning-bank/guardrails
    # records -- so unregistered it would safe-freeze on the first both-diverged
    # conflict (rb-3150 class) and corrections would go unattributable, which is
    # the whole thing this ledger exists to prevent.
    #
    # Append-only BY CONSTRUCTION rather than by later audit (guard-1816 asks for
    # the certainty, not the ritual): the store is new, `_utilization_correct.py`
    # is its only writer, it writes solely through `locked_append_jsonl`, and no
    # prune/trim/rotate/rewrite path exists anywhere. Every row carries a random
    # `correction_id`, so two genuinely distinct corrections can never be
    # byte-identical -- the one way a line-union could silently collapse a real
    # event. Deliberately NOT named `*-log.jsonl`: that basename pattern
    # classifies a world file as MACHINE-LOCAL in `owncloud_sync`, which would
    # keep each box's corrections to itself and make this registration moot.
    "utilization-corrections.jsonl": merge_append_only_jsonl,
    # Its training-data sibling (item 514): agents/<name>/retrieval-utility-features.jsonl,
    # one row per explicit utilization-feedback verdict, written only by that script through
    # _judgment_log.append (_fileops.locked_append_jsonl_many). No writer rewrites, prunes or
    # rotates it, so the line-union applies (decision: governed-store-write-classes.md).
    "retrieval-utility-features.jsonl": merge_append_only_jsonl,
    # the fleet deletion record, world/deletions.jsonl (tree-conservation plan
    # Phase 3, 2026-10-22): one row per world file deleted on purpose. A delete
    # does not stick without it: the sweep reads "S3 absent" as new local content
    # and pushes it, so a peer's stale copy re-creates the file (guard-7748). Any
    # box may delete, so unregistered it would safe-freeze on the first
    # both-diverged conflict (rb-3150 class) and the boxes would disagree on what
    # was deleted.
    #
    # Append-only BY CONSTRUCTION (guard-1816), registered ahead of its writer:
    # the store is new, its one writer (the deletion command) only appends, and a
    # restore is a NEW row, never an edit or a removal. Never cap or rotate it
    # either: a row that leaves this file stops protecting its delete.
    "deletions.jsonl": merge_append_only_jsonl,
    # per-agent skill-invocation telemetry ledger (-e). Its SIBLING
    # store, the per-date health ledger, cannot appear in this basename-keyed
    # table at all -- see the third path-pattern branch in merge_handler_for.
    #
    # Append-only VERIFIED, not assumed (guard-1816: a union handler resurrects
    # deleted records, so it is a valid cure ONLY where nothing removes them).
    # Two probes, 2026-08-02: (1) no removal path exists in code -- a grep of
    # every writer/reader for prune|trim|rotate|truncate|rewrite|filter|evict|
    # unlink returns nothing; (2) git history over 3900 commits shows removals in
    # just 6, and each is accounted for: one is the user-directed charlie+delta ->
    # foxtrot agent merge (a file RENAME, 1204 del / 1204 add), and the rest are
    # the very last-writer-wins corruption this registration cures -- alpha lost
    # 595 records (1303 -> 708 lines) inside a commit about sweeping findings
    # triggers, and a sampled lost record is still absent from origin/main today.
    # So the deletions are the disease, not a removal path.
    #
    # NOTE this correction: guard-912 records "0 historical deletions" for this
    # store, which was true when measured and is now stale in the literal. Its
    # CONCLUSION survives -- these are the append-only ones -- but re-probe rather
    # than inherit the number (guard-2364).
    "skill-invocations.jsonl": merge_append_only_jsonl,
    # Its sibling: one row per loop-skill re-load, written by the same hook from
    # the same row builder (context-reads-skill-gate.sh). Append-only for the
    # same reason: the only writer is a bare O_APPEND and nothing prunes it.
    "skill-reloads.jsonl": merge_append_only_jsonl,
    # agents/<name>/program-alignment-features.jsonl (item 517): training data, one row
    # per program-alignment-record.py verdict, written only by that script through
    # _judgment_log.append (_fileops.locked_append_jsonl_many). No writer rewrites, prunes
    # or rotates it, so the line-union applies (decision: governed-store-write-classes.md).
    "program-alignment-features.jsonl": merge_append_only_jsonl,
    # agents/<name>/decision-rule-features.jsonl (item 542): training data, one row per
    # decision-rules-append.py call that reached a verdict, written only by that script
    # through _judgment_log.append (_fileops.locked_append_jsonl_many). No writer rewrites,
    # prunes or rotates it, so the line-union applies (decision: governed-store-write-classes.md).
    "decision-rule-features.jsonl": merge_append_only_jsonl,
    # agents/<name>/fresh-eyes-signal-features.jsonl (item 556): training data, one row per
    # self-assess-and-decide.sh call with --target, written only by _fresh_eyes_features.py
    # through _judgment_log.append (_fileops.locked_append_jsonl_many). No writer rewrites,
    # prunes or rotates it, so the line-union applies (decision: governed-store-write-classes.md).
    "fresh-eyes-signal-features.jsonl": merge_append_only_jsonl,
    # agents/<name>/fresh-eyes-code-features.jsonl (item 587): training data, one row per
    # fresh-eyes-code-io.py publish that was not refused, written only by that script
    # through _judgment_log.append (_fileops.locked_append_jsonl_many). No writer rewrites,
    # prunes or rotates it, so the line-union applies (decision: governed-store-write-classes.md).
    "fresh-eyes-code-features.jsonl": merge_append_only_jsonl,
    # agents/<a>/session/desync-warnings.jsonl (, 2026-08-09, alpha
    # worker Body, uname -r 6.8.0-136-generic). Certified
    # append-only by reading ALL THREE writers, not by the name (rb-245):
    #   session_desync_check.py  log_path.open("a")   -- append
    #   recovery-gate.sh         printf '%s\n' >> ... -- raw shell append
    #   stop_checkpoint.py       open(..., "a")       -- append (graceful-stop GS-0)
    # No mutation flag in the schema (no processed/handled/acked -- contrast
    # insights.jsonl below), no cap/rotate wired (no jsonl_hygiene caller names
    # this path), no mark-processed path. Two of the three writers bypass the
    # backend entirely, which is exactly the byte-divergence that strands the
    # If-Match fence, so this store is both wedge-CAPABLE and safely curable by
    # registration -- the combination that made it the one registerable member of
    # the five-store population  examined.
    "desync-warnings.jsonl": merge_append_only_jsonl,
    # board channels (board.py: "append-only -- never edited or deleted"; the
    # canonical 4 documented in CLAUDE.md -- all share the one append-only writer):
    "coordination.jsonl": merge_append_only_jsonl,
    "general.jsonl": merge_append_only_jsonl,
    "findings.jsonl": merge_append_only_jsonl,
    "decisions.jsonl": merge_append_only_jsonl,
    # Not a board channel: agents/<name>/board-triage-features.jsonl (item 515), training
    # data, one row per board_triage.py disposition that landed, written only by that script
    # through _judgment_log.append (_fileops.locked_append_jsonl_many). No writer rewrites,
    # prunes or rotates it, so the line-union applies (decision: governed-store-write-classes.md).
    "board-triage-features.jsonl": merge_append_only_jsonl,
    # non-default board channels (): same board_write.py append path +
    # same append-only contract as the canonical 4, but absent from
    # DEFAULT_CHANNELS so they were left unregistered and wedged on both-diverged.
    # The merge_append_only_jsonl docstring already claims to cover "the board
    # channels" -- this closes the gap. CORRECTION (): an earlier
    # revision of this comment claimed these non-default channels have "NO
    # archive/prune writer" and are "strictly safer" than the canonical 4 --
    # that was FALSE. store-hygiene.yaml rotates the GLOB `world/board/*.jsonl`
    # (enabled, mode:rotate, max_lines:5000, owner ), which matches ALL
    # eight channels -- reasoning/directives/events/feedback included -- exactly
    # as it matches coordination.jsonl. So all 8 carry the SAME accepted
    # rotate+line-union tradeoff, NOT a safer one: a both-diverged merge unions
    # a rotated-out record back into the live window; the next sweep re-archives
    # it -> at most a DUPLICATE record in <channel>-archive.jsonl. Bounded + no
    # data loss (board.py reads the LIVE file only, never the archive -- see
    # store-hygiene.yaml G11 note), so the registration STANDS on the accepted
    # tradeoff -- the same basis as the canonical 4, which are likewise rotated.
    # SUPERSEDED (): under world/board/ these entries no longer resolve
    # to the plain union -- merge_handler_for branch 10 swaps in
    # merge_rotated_board_jsonl, which removes the rotated-out slice instead of
    # accepting it back. The entries stay because branch 10 keys on them.
    # Their ROTATION SINKS (<channel>-archive.jsonl) have NO handler, by name: guard-6883
    # holds that a handler for a rotation destination is an open design, not a copy of
    # the one above (INTENTIONALLY_UNREGISTERED in
    # tests/test_store_hygiene_sink_merge_registration.py).
    "reasoning.jsonl": merge_append_only_jsonl,
    "directives.jsonl": merge_append_only_jsonl,
    "events.jsonl": merge_append_only_jsonl,
    "feedback.jsonl": merge_append_only_jsonl,
    # sweep/recheck telemetry metrics (all via _fileops.locked_append_jsonl):
    "defer-recheck-metrics.jsonl": merge_append_only_jsonl,
    "credential-defer-recheck-metrics.jsonl": merge_append_only_jsonl,
    "precondition-defer-recheck-metrics.jsonl": merge_append_only_jsonl,
    "parent-supersession-sweep-metrics.jsonl": merge_append_only_jsonl,
    "unblock-parent-status-sweep-metrics.jsonl": merge_append_only_jsonl,
    "routing-audit-target-status-sweep-metrics.jsonl": merge_append_only_jsonl,
    # rotation sinks of the six streams above ().  rotates each
    # at 2,000 lines and the sink is written only by that rotation, which appends the
    # moved front slice (jsonl_hygiene._append_new_tail: arch + oldest[overlap:]), so
    # each takes its live stream's handler -- the changelog / changelog-archive pairing.
    "defer-recheck-metrics-archive.jsonl": merge_append_only_jsonl,
    "credential-defer-recheck-metrics-archive.jsonl": merge_append_only_jsonl,
    "precondition-defer-recheck-metrics-archive.jsonl": merge_append_only_jsonl,
    "parent-supersession-sweep-metrics-archive.jsonl": merge_append_only_jsonl,
    "unblock-parent-status-sweep-metrics-archive.jsonl": merge_append_only_jsonl,
    "routing-audit-target-status-sweep-metrics-archive.jsonl": merge_append_only_jsonl,
    # world/npc-composition-sweep-metrics.jsonl (): the cross-run
    # population ledger the composition sweep writes once per run via
    # _fileops.locked_append_jsonl. Strictly append-only by construction — each
    # row is an immutable {timestamp, agent, scanned populations, rcs} snapshot,
    # and nothing filters, prunes or rewrites it, so guard-1816's disqualifier (a
    # removal path makes a base-less union resurrect deleted records) cannot
    # reach it. Registered WITH the store's first write, per the 
    # precedent below, rather than after a wedge. It does NOT fall under the
    # "single-writer flows, registration deferred" triage note above:  is
    # a WORLD recurring goal, so whichever Body picks it up runs the sweep — echo
    # on one box and alpha on another box both produced rows in the measurements that
    # motivated this ledger. Two boxes appending in one window is the ordinary
    # case here, not the hazard case.
    "npc-composition-sweep-metrics.jsonl": merge_append_only_jsonl,
    # Phase 4 bulk-override audit ledger (): multi-agent append-only
    # via _override_helpers.locked_append_jsonl (no rewrite writer). A shared
    # world store where concurrent overrides from two boxes can both-diverge and
    # wedge without a handler; strictly append-only (immutable audit records).
    "override-bypass-ledger.jsonl": merge_append_only_jsonl,
    # Grant-use receipts (): one row per action taken under a standing
    # grant, written only by grant_use.record via locked_append_jsonl. Verified
    # strictly append-only by reading the writer (rb-3153): no prune/rewrite path.
    "grant-use.jsonl": merge_append_only_jsonl,
    # Commons contribution lane ledger (): one row per queued lesson, per sweep and
    # per baseline, written only by commons_lane via _fileops.locked_append_jsonl_many. Verified
    # strictly append-only by reading the writer (rb-3153, guard-1816): no prune, rewrite or
    # archive path. The reader picks the latest row per key by `ts`, so a line union loses nothing.
    "commons-lane-ledger.jsonl": merge_append_only_jsonl,
    #  ( remainder): the lower-churn shared append-only
    # stores that could still wedge on both-diverged. EACH verified strictly
    # append-only by reading its writer (rb-245 / rb-3153): merge_append_only_jsonl
    # is a commutative LINE-UNION, so a both-diverged merge RESURRECTS any
    # locally-deleted record -- a store with a rewrite/prune/rebuild writer must
    # NOT be registered. The 9 per-gate override ledgers (all write via
    # _fileops.locked_append_jsonl OR open(...,'a')/'>>' -- no rewrite writer):
    "blocker-gate-overrides.jsonl": merge_append_only_jsonl,
    "goal-duplication-overrides.jsonl": merge_append_only_jsonl,
    "loop-state-merge-overrides.jsonl": merge_append_only_jsonl,
    "origin-signal-overrides.jsonl": merge_append_only_jsonl,
    "output-style-overrides.jsonl": merge_append_only_jsonl,
    "phase-4-26-overrides.jsonl": merge_append_only_jsonl,
    "stale-read-overrides.jsonl": merge_append_only_jsonl,
    "uncommitted-work-overrides.jsonl": merge_append_only_jsonl,
    "missing-artifact-overrides.jsonl": merge_append_only_jsonl,
    # audit/telemetry append-only logs (writer verified: locked_append_jsonl or
    # open(...,'a')): skill_edit_gate (skill-rejected-edits), reflection-cadence-
    # stamp (reflection-history), aspirations.py _log_defer_extraction
    # (defer-date-extractions), retrieve.py _write_trace (retrieval-trace),
    # stop-hook-analyze (loop-death-detections), description-length gate.
    "skill-rejected-edits.jsonl": merge_append_only_jsonl,
    "reflection-history.jsonl": merge_append_only_jsonl,
    "defer-date-extractions.jsonl": merge_append_only_jsonl,
    "retrieval-trace.jsonl": merge_append_only_jsonl,
    "loop-death-detections.jsonl": merge_append_only_jsonl,
    "description-length-telemetry.jsonl": merge_append_only_jsonl,
    # worker-ref-consume CARRY dispositions (worker_ref_carries.py): one line per
    # hold/release, keyed on (ref, tip SHA). Strictly append-only BY DESIGN: a
    # release is a record, never a deletion, and the reader takes the latest
    # record per ref by `ts` (not file position, which a line-union interleaves),
    # so resurrecting a line on a both-diverged merge is harmless here. Writer
    # (_fileops.locked_append_jsonl) read and verified: no rewrite/prune path.
    "worker-ref-carries.jsonl": merge_append_only_jsonl,
    # changelog.jsonl + its rotation target changelog-archive.jsonl (,
    # ports commit 7b6801e1; SUPERSEDES the  "pruned -> exclude" call).
    # changelog.jsonl IS rotated by store-hygiene.yaml, but the rotation MOVES
    # lines into changelog-archive.jsonl -- it is NOT a rewrite/rebuild that drops
    # records -- so the pair carries the SAME bounded rotate+line-union tradeoff
    # already accepted for the board channels above: a both-diverged merge unions
    # the live file (at most RESURRECTING a just-rotated line as a bounded
    # duplicate, reconciled on the next rotation) and unions the archive (capturing
    # every rotated line). Dispatch is by basename, so these two entries cover ALL
    # six changelog stores at once -- world/, meta/, and agents/<name>/. Leaving
    # them unregistered froze the fleet's ENTIRE write-audit trail out of S3 for 5
    # weeks (2026-06-06 -> 2026-07-14) across all six stores -- the same freeze
    # class as rb-3150 (team-state peer shards), and why partner liveness read
    # days-stale. STEP-3 verification confirms live INTERSECT archive == 0 after
    # the reconcile; a non-zero overlap would mean guard-1005 resurrection bit and
    # the pair wants a paired-archive-aware handler instead of the plain line-union.
    "changelog.jsonl": merge_append_only_jsonl,
    "changelog-archive.jsonl": merge_append_only_jsonl,
    #  (2026-07-18 12-file both-diverged repair,  cure):
    # evolution event streams — NOT line-union (rb-245 read disproved
    # append-only: evolution-complete/stub-expiry REWRITE stub records in
    # place); revision_id-keyed status-monotonic merge instead. Dispatch by
    # basename covers all four streams' world/ paths.
    "self-evolution.jsonl": merge_evolution_stream,
    "skill-evolution.jsonl": merge_evolution_stream,
    "rule-evolution.jsonl": merge_evolution_stream,
    "script-evolution.jsonl": merge_evolution_stream,
    # program-evolution.jsonl: the 5th sibling stream — not in the 2026-07-18
    # freeze backlog but IDENTICAL writer set (evolution-record append /
    # evolution-complete rewrite incl. the program-only awaiting_acks status /
    # stub-expiry rewrite), so it takes the same handler rather than staying
    # the lone freeze-prone sibling.
    "program-evolution.jsonl": merge_evolution_stream,
    # script-evolution-archive.jsonl (): the rotation sink store-hygiene
    # creates the first time world/script-evolution.jsonl is swept. Registered in
    # the SAME commit as that registry entry, per guard-1055 — the store is 2.7x
    # over its new bound (13,337 lines vs max_lines 5000, measured
    # 2026-09-05), so the sink is created on the FIRST sweep rather than someday,
    # and an unregistered new shared own-cloud store wedges permanently at the
    # both-diverged 412 (merge_handler_for returned None for this basename before
    # this line). Same lesson the changelog/changelog-archive pair above records.
    #
    # merge_evolution_stream, NOT the merge_append_only_jsonl the 
    # archive sinks take, and the divergence is deliberate: rotation MOVES a
    # record between these two files at an arbitrary moment, so a record must
    # merge identically wherever it currently sits. The rid-keyed handler is also
    # the strictly safer half of the accepted rotate+union tradeoff — where the
    # board/changelog comments accept "a both-diverged merge resurrects a
    # rotated-out line, the next sweep re-archives it, at most a DUPLICATE in the
    # archive", this one COLLAPSES that duplicate by revision_id instead of
    # keeping both lines. It is a pure record-keyed merge with no live-file
    # assumption, and stays commutative (guard-907): output sorted by
    # (ts, revision_id, canon), a pure function of the merged content set.
    # In practice archived records are immutable — the two rewriters
    # (evolution-stub-expiry.py _STREAMS, evolution-complete.py) name only the
    # LIVE basenames, and a stub cannot reach the archive anyway while the
    # 5,000-line window (27 days at the measured rate) exceeds the 24h expiry
    # deadline by ~27x. That invariant is the entry's, not this handler's: this
    # handler is correct even if it stops holding.
    "script-evolution-archive.jsonl": merge_evolution_stream,
    # skill-evolution-archive.jsonl (): the omission  closed for the
    # script archive, left open for the skill stream.  bounded
    # world/skill-evolution.jsonl at 5,000 lines and registered no sink; the first
    # rotation created it while merge_handler_for returned None for it. Same handler
    # and same reason as the script archive above.
    "skill-evolution-archive.jsonl": merge_evolution_stream,
    # meta/l1-pick-log.jsonl (): NOW writer-verified append-only —
    # _l1_pick.py open('a') + l1-domain-rename.py (self-documented "append");
    # leaves the DEFERRED list below.
    "l1-pick-log.jsonl": merge_append_only_jsonl,
    # meta/meta-log.jsonl (): NOW writer-verified append-only —
    # meta-yaml.py append_log() opens 'a' (the open('r') the old DEFERRED note
    # flagged is only mc-NNN ID ALLOCATION, not a rewrite; daemon twin
    # meta_yaml.py mirrors it). Accepted tradeoff: concurrent cross-box
    # allocation can collide mc-NNN ids and the union keeps both lines —
    # bounded duplicate-ID tolerance (next_meta_change_id takes max, so
    # allocation self-heals), same class as the archive-sink duplicates above.
    "meta-log.jsonl": merge_append_only_jsonl,
    # meta/complexity-ledger.jsonl (): third member of the meta/*.jsonl
    # append-only class above, never enrolled — no DEFERRED note and no exclusion
    # rationale existed for it, so this was an omission rather than a decision.
    # Writer-verified per the protocol the two siblings used: complexity_budget.py
    # append_and_delta is the ONLY writer (open(p,"a") — pure append, no rewrite
    # path), its only caller is scar-tissue-check.py, and no deleter exists
    # fleet-wide. Every row is an immutable {timestamp, metrics} snapshot, so the
    # exclusion rationale that keeps other stores off this handler (a base-less
    # union RESURRECTS deleted records) cannot apply — nothing ever deletes.
    # Found via a 270-sweep both-diverged freeze on one box: 14 rows per side, 7
    # shared and 7 unique to EACH, so neither side was a superset and no
    # direction-pick could avoid dropping 7 real rows. The freeze was correct
    # behaviour protecting them; the union (21 rows) is the lossless reconcile.
    "complexity-ledger.jsonl": merge_append_only_jsonl,
    # meta/context-diet-ledger.jsonl (): fourth member of the meta/*.jsonl
    # append-only class, enrolled BEFORE its first row rather than after a
    # divergence — the sibling above was found by a 270-sweep both-diverged freeze
    # that would have dropped 7 real rows in either direction, and this store has
    # the same multi-writer shape but worse odds: context-diet-report.py runs on
    # EVERY box for EVERY agent, so cross-box concurrent appends are the normal
    # case here, not the rare one.
    # Writer-verified per the same protocol the three siblings used:
    # context-diet-report.py's ledger block is the ONLY writer and it calls
    # _fileops.locked_append_jsonl (pure append, no rewrite path), it has no
    # deleter fleet-wide, and every row is an immutable {ts, box, static/dynamic
    # metrics} snapshot. So the exclusion rationale that keeps other stores off
    # this handler — a base-less union RESURRECTS deleted records — cannot apply,
    # because nothing ever deletes.
    "context-diet-ledger.jsonl": merge_append_only_jsonl,
    # world/auto-fix-evidence-sweep-metrics.jsonl (): writer RETIRED
    # (zero code references fleet-wide; last record 2026-06-23) — immutable
    # historical run_summary log, so line-union reconciles the residual
    # divergence and nothing can violate append-only going forward.
    "auto-fix-evidence-sweep-metrics.jsonl": merge_append_only_jsonl,
    # world/telemetry/s3-cost-telemetry.jsonl (): weekly own-cloud
    # storage snapshots. Append-only BY CONSTRUCTION — each row is an immutable
    # {snapshot_at, bucket metrics} record written once per run via
    # _fileops.locked_append_jsonl; no path rewrites, filters, prunes or expires
    # it, so guard-1816's disqualifier (a removal path makes the union resurrect
    # deleted records) does not reach it. Registered WITH the store's first write
    # rather than after a wedge: two boxes running the weekly sweep in the same
    # window is the expected case, and an unregistered synced JSONL both-diverges
    # into a permanent fence (the /3992/3997 class).
    "s3-cost-telemetry.jsonl": merge_append_only_jsonl,
    #  structured trio (per-file decisions on record in each handler):
    "infra-health.yaml": merge_infra_health,
    "goal-selection-strategy.yaml": merge_goal_selection_strategy,
    "hypothesis-category-bindings.json": merge_hypothesis_category_bindings,
    #  meta RMW indexes: routed to merge=ayoai-ledger + own-cloud-synced
    # but unhandled, so both-diverged froze them. Each has DERIVED fields that the
    # handler recomputes rather than carrying (guard-1153) — see each docstring.
    "improvement-velocity.yaml": merge_improvement_velocity,
    "skill-quality.yaml": merge_skill_quality,
    "strategy-archive.yaml": merge_strategy_archive,
    # : same class, missed by the  triage (neither registered
    # nor disqualified). Rewritten on EVERY goal close by meta-generations.py, so
    # it wedged two live boxes for real before it was noticed. Same-key FIELD
    # merge rather than an id-union — both sides mutate the tail row in place.
    "strategy-generations.yaml": merge_strategy_generations,
    # : same class again, and the one that actually stranded a box.
    # Routed by the .mind-data wildcard with nothing behind it, so it arrived
    # with an unmerged index and ZERO conflict markers -- wedging a fleet box for 6.2h
    # (58 commits) and then the Windows clone hours later. Its two halves need
    # OPPOSITE treatment (append-union vs writer-style rebuild); see docstring.
    "backpressure.yaml": merge_backpressure,
    # meta RMW indexes (). RMW, not append logs -> each needs a
    # field-level merge; merge_append_only_jsonl would be wrong for both.
    # skill-gaps.yaml is the measured wedge (write_conflict 5/5 for zeta,
    # 2026-07-26, which takes that box's forge lane dark).
    "skill-gaps.yaml": merge_skill_gaps,
    "step-attribution.yaml": merge_step_attribution,
    "audit-baselines.yaml": merge_audit_baselines,
    # : two synced append-only logs, each writer-read (rb-245).
    #   alert-sweep-seen.jsonl -> world/scripts/alert-sweep.sh appends the seen-row
    #     inside its mkdir-lock ("read-classify-file-append is all under the lock");
    #     no rewrite/prune writer fleet-wide, and no store-hygiene entry rotates it.
    #   missing-verification-criteria.jsonl -> missing-criteria-log.py append_record
    #     opens the path 'a' under its own hermetic lock; records are immutable
    #     verify-phase observations.
    "alert-sweep-seen.jsonl": merge_append_only_jsonl,
    "missing-verification-criteria.jsonl": merge_append_only_jsonl,
    # agents/<name>/curator-gate-features.jsonl (item 516): training data, one row per
    # insight curator-gate.py scored, written only by that script through
    # _judgment_log.append (_fileops.locked_append_jsonl_many). No writer rewrites, prunes
    # or rotates it, so the line-union applies (decision: governed-store-write-classes.md).
    "curator-gate-features.jsonl": merge_append_only_jsonl,
    # Candidate-grooming verdict ledger (): one {ts, agent, goal_id,
    # verdict, evidence} row per candidate-tier transition or keep, written by ONE
    # function, gates/candidate_transition.append_ledger, through
    # _fileops.locked_append_jsonl. Its callers are the update-goal path (the daemon
    # endpoint and its CLI mirror) and groom.py's keep and demote rows; an
    # agent-store goal's rows land in the agent dir, which is why a per-agent copy
    # (agents/<name>/...) sits beside the world file and takes this entry too.
    # Verified strictly append-only by reading EVERY writer (rb-3153, guard-1816):
    # no caller filters, prunes or rewrites it and no store-hygiene entry caps,
    # rotates or compacts it (test_candidate_grooming_ledger_merge_registration
    # pins that premise), so a line-union cannot resurrect a removed row. Measured
    # on the live ledger, 2026-12-19 (14,762 rows): 0 byte-identical duplicate rows,
    # every `ts` a YYYY-MM-DDTHH:MM:SS stamp, every line already in the ensure_ascii
    # form _dump_jsonl emits (each row carries a non-ASCII character in
    # evidence.rule). A first merge of that file moves 15 positions (9 same-second
    # ties, 6 around 3 out-of-order stamps), keeps every row, and a later sweep over
    # the result changes nothing.
    # WITHOUT THIS ENTRY the store is class (b) fence-only and a both-diverged
    # ledger is a permanent wedge, not a retry: the fenced PUT keeps a stale
    # fence, every later append 412s, append_ledger is fail-open by contract, and
    # the status change stands with its audit row LOST (8 rows of one grooming
    # pass never landed that way).
    "candidate-grooming-ledger.jsonl": merge_append_only_jsonl,
    # Its companion training log (item 513): agents/<name>/candidate-grooming-features.jsonl,
    # one row per verdict groom_kit.py readback confirmed, written only by that readback
    # through _fileops.locked_append_jsonl_many. No writer rewrites, prunes or rotates it,
    # so the same line-union applies (decision: governed-store-write-classes.md).
    "candidate-grooming-features.jsonl": merge_append_only_jsonl,
    # NOT REGISTERED — MACHINE-LOCAL, so a both-diverged 412 is IMPOSSIBLE and a
    # handler would be dead code (). The originating measurement counted
    # "routed to merge=ayoai-ledger + absent from this registry" as the unhandled
    # population; that predicate is WRONG in two independent ways, and 9 of the 18
    # files it named fall out once either is applied:
    #   (a) `.gitattributes merge=ayoai-ledger` is INERT for these paths — the whole
    #       /.mind-data/ tree is gitignored (.gitignore:207), so git never merges
    #       them. `git check-attr` still reports the attribute because it matches
    #       path STRINGS regardless of tracking, which is what made the measurement
    #       look authoritative. The live consumer is owncloud_backend
    #       `_coordination_merge_handler` (the 412 both-diverged reconcile), NOT git.
    #   (b) a file the sync never mirrors cannot diverge across boxes at all. The
    #       authoritative predicate is owncloud_backend._machine_local = the
    #       _EXCLUDE_DIRS directory prune PLUS owncloud_sync._is_machine_local;
    #       checking _is_machine_local ALONE is not enough (it deliberately does not
    #       test _EXCLUDE_DIRS — see its caller's NOTE), and that omission reports
    #       presence/ as syncing.
    # Measured machine-local, hence out of scope (basename | why):
    #   presence/<agent>.jsonl        -> `presence` in _EXCLUDE_DIRS (liveness
    #                                    coordination goes through the coordination
    #                                    database, not mirrored files). Also NOT
    #                                    append-only: jsonl_hygiene rewrites the
    #                                    whole file.
    #   gate-firings.spool.jsonl      -> _EXCLUDE_NAMES; per-box buffer drained into
    #                                    the SHARED gate-firings.jsonl (registered).
    #   history-save-telemetry.jsonl  -> *-telemetry.jsonl per-machine append log
    #   write-queue-telemetry.jsonl   -> *-telemetry.jsonl per-machine append log
    #   handoff-yaml-build-log.jsonl      -> world/*-log.jsonl per-machine (log_script_decision)
    #   pending-questions-sweep-log.jsonl -> world/*-log.jsonl per-machine
    #   precheck-eval-log.jsonl           -> world/*-log.jsonl per-machine (also already
    #                                        deferred above as a world-root telemetry log)
    #   reflect-bookkeeping-log.jsonl     -> world/*-log.jsonl per-machine
    #   state-update-audit-log.jsonl      -> world/*-log.jsonl per-machine
    # Corollary worth knowing before adding ANY entry here: registration and
    # syncability are independent, and the registry already contains at least one
    # entry for a store the sync excludes — "changelog.jsonl" is in
    # owncloud_sync._EXCLUDE_NAMES while its entry above states that leaving it
    # unregistered froze the write-audit trail *out of S3*. Both cannot hold; that
    # contradiction is filed separately rather than resolved here.
    # DEFERRED () — synced, but append-only NOT provable:
    #   gate-eval-recommendations.jsonl -> has NO code writer. It is appended by an
    #     ad-hoc `echo '<json>' >> $META_DIR/...` step in skill pseudocode, so there
    #     is no writer to read (rb-245 cannot be satisfied), and a concurrent-append
    #     race has already been observed in it (two records concatenated across a
    #     dropped newline, 2026-07-01). Its line count has also FALLEN (a record at
    #     line 18 on 2026-07-01; 13 lines total on 2026-07-30) — unexplained, and a
    #     removal path is exactly what makes a line-union resurrect deleted records
    #     (guard-1816). Register only once the shrink is explained.
    # DELIBERATELY NOT REGISTERED —  dispositions (7 of the 10 files
    # that goal named; the writer read is what disqualified them, which is the
    # rb-245 discipline working rather than being skipped):
    #   world/knowledge/tree/_summary.json -> DERIVED CACHE, not shared state.
    #     load-tree-summary.sh: "Generates _summary.json from _tree.yaml if
    #     stale." Its content is a pure function of _tree.yaml (which HAS a
    #     handler, merge_tree). A union of two summaries would fabricate a
    #     summary matching NEITHER side's tree. Correct resolution is
    #     regenerate, never merge. CORRECTED 2026-09-28 (): this
    #     used to say the safe-freeze "is repaired by regeneration on the next
    #     stale check". It is not: a rebuild changes only the local bytes, so
    #     the both-diverged freeze never cleared (93 sweeps on desktop-host,
    #     407 on another box). The file is now machine-local in
    #     owncloud_sync._EXCLUDE_NAMES, so it never syncs and never freezes.
    #   patterns/_index.yaml, strategies/_index.yaml, meta-knowledge/_index.yaml,
    #   transfer/_index.yaml -> BASENAME COLLISION, structurally unregisterable.
    #     merge_handler_for dispatches on os.path.basename, so all four collapse
    #     to the single key "_index.yaml" — one registry slot for four stores
    #     that are NOT the same shape ({count, entries[]} keyed by `file` in
    #     patterns vs by `id` in meta-knowledge; transfer is {bundles: []}).
    #     Registering any one of them would silently apply that handler to the
    #     other three. Whichever of these first acquires a real writer + real
    #     churn needs a PATH-PATTERN branch in merge_handler_for (the
    #     merge_team_state_shard precedent), not a basename entry.
    #   (beliefs.yaml and transitions.yaml retired,  — no longer present.)
    # DELIBERATELY NOT REGISTERED (rb-245 disqualified -- the audit's whole point):
    #   dead-ends.jsonl        -> meta-dead-ends.py write_all() does
    #                             locked_write_jsonl(DE_PATH, records) = full-file
    #                             REWRITE (read-modify-write). Line-union would
    #                             resurrect deleted dead-ends. Stays safe-freeze.
    #   knowledge-graph.jsonl  -> knowledge-graph-build.py REBUILDS the triple
    #                             store via locked_write_jsonl. A rebuild is a
    #                             rewrite; line-union would resurrect stale edges.
    #   agents/<name>/journal.jsonl -> REFUSED with evidence (-d, zeta,
    #     2026-08-02, Linux 6.8.0-136-generic). BOTH handler shapes fail,
    #     for DIFFERENT reasons -- so "use a keyed union instead" does not rescue
    #     it. Do not re-litigate without re-measuring these four legs.
    #     (1) A REMOVAL PATH EXISTS (the guard-1816 grep, positive). jsonl_hygiene.py
    #         names `agents/<a>/journal.jsonl` VERBATIM in its own usage docstring,
    #         and both modes drop from the LIVE file: `cap` drops oldest-beyond-bound,
    #         `rotate` is archive-first then locked_modify_jsonl(path, _drop_compacted).
    #         Line-union over a store with a live drop path resurrects dropped
    #         records -- the shape guard-1072 forbids.
    #     (2) RECORDS ARE MUTATED IN PLACE, measured, not inferred. Every one of the
    #         last 8 commits to agents/zeta/journal.jsonl is a `@@ -1 +1 @@` single-line
    #         REPLACE, and the delta is `goals_completed` growing by exactly one entry
    #         (added=1 removed=0) per goal close. So a LINE-union cannot reconcile two
    #         boxes' versions of one record -- it keeps BOTH, yielding two records for
    #         one key, each missing the other's goals. That is corruption, and it is a
    #         DIFFERENT failure from (1)'s resurrection.
    #     (3) A KEYED union (the merge_forged_skills shape) fixes (2) and NOT (1):
    #         handlers are TWO-WAY with no base, so it cannot tell "A rotated old
    #         records out" from "B has records A lacks". Same reason as the
    #         knowledge-tree-node entry's clause (2) below.
    #     (4) SAFE-FREEZE IS WORKING, so there is no live loss to fix. The real key is
    #         COMPOSITE -- (journal_file, session), NOT journal_file alone; keying on
    #         the filename alone reports 93-98% of lines as duplicates, which is a
    #         guard-2363 artifact (sessions 1/2/3 of one day are legitimately distinct
    #         records). On the composite key duplicates are RARE -- zeta 2 keys/250,
    #         alpha 1/387, bravo 1/408, echo 2/242, foxtrot 1/364 -- and every dup
    #         group is a strict SUBSET CHAIN (2 nested, 0 conflicting), so no goal id
    #         has been lost. Registering a union would ADD the corruption that
    #         freezing has so far avoided.
    #     NOTED, NOT FIXED HERE (separate concern, routed to the store-hygiene lane):
    #     one index record carries a `goals_completed` array of 1331 entries / 18537
    #     bytes -- 6.3% of the 295KB file in a single line -- and grows unbounded, one
    #     entry per close forever. A LINE-bounding sweep cannot see an array growing
    #     INSIDE a record.
    #     ITS SINK agents/<name>/journal-archive.jsonl is unregistered for now too: no
    #     rotation has created one (; INTENTIONALLY_UNREGISTERED in
    #     tests/test_store_hygiene_sink_merge_registration.py).
    #   --- the four per-agent stores REFUSED by  (2026-08-09, alpha
    #   worker Body, uname -r 6.8.0-136-generic). The goal proposed
    #   registering FIVE of them as "a small, low-risk change"; reading every
    #   writer disqualified four. Recorded per guard-1816 step 4 so the next reader
    #   inherits the refusals instead of re-deriving them -- and does not "fix" one
    #   back into a regression.
    #   agents/<a>/session/execution-diary.jsonl -> REMOVAL PATH, and it is LIVE.
    #     execution-diary.py cmd_trim ("Remove entries older than N hours") builds
    #     `kept` and rewrites via open(tmp,"w") + os.replace, and it is WIRED at
    #     iteration-close.sh (`trim --hours 8`) on every iteration -- not dead
    #     code. A line-union resurrects every trimmed entry. Note the trim is also
    #     backend-BYPASSING with ensure_ascii=False, so this store is a wedge CAUSE
    #     it cannot be cured of by registration.
    #   agents/<a>/insights.jsonl -> IN-PLACE MUTATION. insights-read.sh
    #     --mark-processed sets e['processed']=True for every entry and rewrites the
    #     whole file with open(filepath,'w'). merge_append_only_jsonl dedups by
    #     SERIALIZED LINE and its docstring requires records be immutable, so the
    #     processed and unprocessed copies of one entry survive as TWO lines -- the
    #     journal.jsonl failure mode (2), corruption rather than resurrection.
    #     (Its .history/snapshots/insights.jsonl basename collision is NOT the
    #     blocker: `.history` is in owncloud_sync._EXCLUDE_DIRS, so that path is
    #     machine-local and can never reach a handler. Checked with the BOTH-LEGS
    #     predicate -- the dir-prune leg is what catches it; _is_machine_local alone
    #     returns False and would have reported a hazard that does not exist.)
    #   agents/<a>/experience.jsonl -> ALREADY REFUSED, do not re-open. The
    #     governed-store-write-classes convention records the evidence: archive_sweep
    #     phase 2 rewrites live as [r for r in live_items if r["id"] not in
    #     archived_ids] -- a removal -- so a union restores archived records to live
    #     while the archive also holds them, which _check_no_duplicate_id treats as
    #     corrupt. Cured instead by locked_rmw in experience_write.py.
    #   agents/<a>/experience-archive.jsonl -> IN-PLACE MUTATION. set_field
    #     (experience_write.py) picks `target = _archive_path(ctx)` when the
    #     id lives in the archive, then rewrites the file. Same two-lines-per-record
    #     corruption as insights.jsonl. Also already locked_rmw-cured.
    #   RESIDUAL worth stating: locked_rmw cures the conflict-RETRY hazard, NOT the
    #   byte-divergence wedge  is about -- retrying against a fence that
    #   can never match loops forever. The two experience stores therefore have no
    #   available cure via registration and their real fix is eliminating the
    #   backend-bypassing writers, which is out of this goal's scope.
    # DEFERRED (writer not yet confirmed strictly append-only -- left unregistered
    # = safe-freeze, the conservative default; needs per-writer read before adding):
    #   scoring-criterion-audit.jsonl, and the
    #   file-contention/gate-d/history-save/history-shadow/write-queue-telemetry
    #   family (variable-path writers not resolved in the  pass).
    #   (pattern-signatures.jsonl left this list 2026-07-16 — registered above
    #   with merge_pattern_signatures, . meta-log.jsonl +
    #   l1-pick-log.jsonl left it 2026-07-18 — writer-verified and registered
    #   above, .)
    #   world/conventions/deploy-secrets.md ( disposition) ->
    #   hand-edited markdown with NO code writer; prose has no commutative
    #   merge unit, so it stays safe-freeze + hand-union on conflict (the
    #   2026-07-18 repair pushed LOCAL, which carried the  correction).
    #   knowledge-tree node BODIES (world/knowledge/tree/**/*.md) -> same shape.
    #   RE-CONFIRMED  (2026-08-01, bravo); the decision itself already
    #   existed at .gitattributes:123 ("DELIBERATELY NOT ROUTED: *.md
    #   knowledge-tree nodes -- prose: a visible conflict marker is readable and
    #   hand-resolvable, and there is no record structure to union"). Do NOT
    #   register one. Measured reasons:
    #     (1) this registry is BASENAME-keyed. Tree nodes have ~1140 arbitrary
    #         basenames, so covering them needs a path-pattern branch like the
    #         team-state-shard case below -- not an _HANDLERS entry.
    #     (2) handlers are TWO-WAY -- merge_tree(local, remote), NO base. Without
    #         a common ancestor a union cannot tell "A appended" from "B deleted",
    #         so it resurrects deleted prose. Same reason dead-ends.jsonl and
    #         knowledge-graph.jsonl sit in this block.
    #     (3) it would change ONLY the own-cloud sync path, and strictly for the
    #         worse (safe-freeze -> base-less union). It cannot help the git path:
    #         *.md is not routed to the ayoai-ledger driver at all, so git's
    #         DEFAULT 3-way merge handles bodies -- disjoint hunks merge, adjacent
    #         edits leave readable conflict markers. (Measured: even if it WERE
    #         routed, _wellformed() has no .md validator and returns False, so
    #         _validated_text_merge would refuse every body merge including a
    #         clean rc=0 one.)
    #   The "silent loss" this was filed against does not occur on either path:
    #   unregistered files take the fenced PUT and freeze on conflict
    #   (owncloud_backend.py ~L1083), and a persistent both-diverged file is
    #   surfaced loudly by the Gap-C sweeper as CONFLICT-PERSISTENT
    #   (owncloud_sync.py ~L1056).
    # field-level YAML/JSON reconcile (records MUTATED IN PLACE -> per-field
    # reconcile; verified per-store by reading each writer, rb-245 / ):
    "module-health.yaml": merge_module_health,
    "aspirations-meta.json": merge_aspirations_meta,
    # per-session cadence marker, a bare integer: numeric MAX, writer-exact bytes
    # (also routed in .gitattributes, so the git driver and own-cloud agree)
    ".last-check": merge_last_check_marker,
    # pipeline meta: derived counters (LWW, self-correcting via recompute) +
    # micro_hypothesis_stats per-key union — rewritten by every pipeline
    # mutation, so it must reconcile for the  flow to stay unfrozen.
    "pipeline-meta.json": merge_pipeline_meta,
    # _tree.yaml: the 4th, highest-blast-radius freeze shape (~1140-node tree with
    # structural children/parent fields + a chronological growth log + CRLF). Node
    # reconcile a/b + top-level assembly c ->  COMPLETE. A running daemon
    # picks this up on its next normal restart; until then it keeps the prior
    # no-handler safe-freeze behavior. The merge is strictly better than that
    # whole-file default (it drops a node key only where the other side's PRUNE row
    # removed it and the holder has not touched it since that day: _unseen_prunes),
    # so a mixed-fleet activation window cannot corrupt worse than the status quo. A
    # key an older daemon unioned back stays until it is removed again.
    "_tree.yaml": merge_tree,
    # the six dated-entry readings ledgers under world/readings ():
    #  moved them out of core/config and the git append driver went with
    # them. The basenames are static, so they register here; a core/config twin
    # still resolves to None through the exclusion in merge_handler_for.
    "completion-report-coverage-readings.md": merge_readings_ledger,
    "felt-sense-readings.md": merge_readings_ledger,
    "fresh-eyes-shard-readings.md": merge_readings_ledger,
    "replay-instrument-readings.md": merge_readings_ledger,
    "run-full-suite-baselines.md": merge_readings_ledger,
    "strategic-scan-readings.md": merge_readings_ledger,
    # mismatch trail stores (): both are APPEND-ONLY durable trails of
    # mismatch events, verified append-only by reading BOTH writers (rb-245) —
    # iteration-close.sh appends retrieval-manifest-mismatches.jsonl with a plain
    # open(p,"a") json.dumps+\\n (), shipped-claim-store-check.py appends
    # shipped-claim-mismatches.jsonl via _fileops.locked_append_jsonl. Neither writer
    # has a remove path (no prune/trim/rotate/rewrite/evict/delete on either row), and
    # both carry a ts field, so the commutative line-union is correct and the
    # chronology stays valid for any downstream rate measurement. Registering them
    # BEFORE the writer emits a concurrent append: unregistered they are write-class
    # (b), where a stale fence is a PERMANENT wedge, not a retry (measured wedged 95
    # consecutive sweeps on laptop-host, repaired by hand).
    "retrieval-manifest-mismatches.jsonl": merge_append_only_jsonl,
    "shipped-claim-mismatches.jsonl": merge_append_only_jsonl,
    # domain-suite override ledger (): append-only, ONE writer
    # (domain-suite-gate.py _log_override, open(ledger, "a")), no prune, rotate or
    # rewrite path, and every row carries `timestamp`. Each box's close gate appends
    # to it, so unregistered two concurrent appends both-diverge it for good.
    "domain-suite-overrides.jsonl": merge_append_only_jsonl,
}


# Which handler a date segment of each split store inherits. Segments are SHARDS
# of these stores, so they take the store's own handler — see the fourth
# path-pattern branch in merge_handler_for for why this is not append-only.
_SEGMENT_HANDLERS = {
    "reasoning-bank": merge_reasoning_bank,
    "guardrails": merge_guardrails,
}

# Compiled segment matchers, populated on first use from _utilization_store.
# Sentinel semantics: None = not attempted yet, {} = import failed (do not retry
# on every call — a wedged import would otherwise pay an ImportError per write).
_SEGMENT_RES: Optional[Dict[str, object]] = None


def _segment_store_kind(basename: str) -> Optional[str]:
    """Return the split-store kind whose date segment `basename` is, else None.

    The pattern is IMPORTED from `_utilization_store`, which owns `segment_name`
    (what the writer emits) beside `_segment_re` (what readers match) so the two
    halves of that contract cannot drift. A private copy here would be a third
    definition of the same thing.

    Deliberately STRICT-date, inherited from that module: a loose
    `<kind>-*.jsonl` form also matches `reasoning-bank-archive.jsonl`,
    `guardrails-archive.jsonl` (both exist today) and the `<kind>-utilization.jsonl`
    sidecar. Matching an archive here would hand 306 retired reasoning-bank
    records to a union handler that treats them as live.

    The sidecar is deliberately NOT covered by this branch: its basename is
    STATIC (two of them), so it belongs in _HANDLERS as an ordinary entry, and it
    needs a counter-reconciling handler rather than a content one. It gets that
    entry when its writer lands — registering it now would claim a merge
    semantics for a file whose write shape does not exist yet.

    Import failure degrades to None (safe-freeze), the same conservative default
    an unregistered store already receives.
    """
    global _SEGMENT_RES
    if _SEGMENT_RES is None:
        try:
            import _utilization_store as _us
            _SEGMENT_RES = {k: _us._segment_re(k) for k in _us.KINDS}
        except Exception:  # noqa: BLE001 — any import/attr failure -> safe-freeze
            _SEGMENT_RES = {}
    for kind, rx in _SEGMENT_RES.items():
        if kind in _SEGMENT_HANDLERS and rx.match(basename):
            return kind
    return None


# Compiled gate-firings date-segment matcher, populated on first use from
# _gate_log (which owns `segment_name`, what gate-firings-flush.py emits, beside
# `_SEGMENT_RE`, what `firings_paths()` matches). Same sentinel semantics as
# _SEGMENT_RES: None = not attempted, False = import failed (cached, no retry
# per write).
_GATE_FIRINGS_SEGMENT_RE = None


def _is_gate_firings_segment(basename: str) -> bool:
    """True when `basename` is a gate-firings date segment
    (`gate-firings-YYYY-MM-DD.jsonl`), the file the GATE_FIRINGS_SEGMENTED
    flush lane writes instead of the legacy `gate-firings.jsonl`.

    The pattern is IMPORTED from `_gate_log`, never re-typed here, for the same
    reason `_segment_store_kind` imports from `_utilization_store`: the writer's
    filename and the reader's matcher are two halves of one contract and a
    third private copy would be the drift it exists to prevent. Import failure
    degrades to False (safe-freeze), the conservative default an unregistered
    store already gets.
    """
    global _GATE_FIRINGS_SEGMENT_RE
    if _GATE_FIRINGS_SEGMENT_RE is None:
        try:
            import _gate_log as _gl
            _GATE_FIRINGS_SEGMENT_RE = _gl._SEGMENT_RE
        except Exception:  # noqa: BLE001 — any import/attr failure -> safe-freeze
            _GATE_FIRINGS_SEGMENT_RE = False
    if not _GATE_FIRINGS_SEGMENT_RE:
        return False
    return bool(_GATE_FIRINGS_SEGMENT_RE.match(basename))


# Compiled productivity-snapshot date-segment matcher, populated on first use
# from _productivity_snapshots (which owns `segment_name`, what the G4 writer
# emits, beside `_SEGMENT_RE`, what `snapshot_paths()` matches). Same sentinel
# semantics as _GATE_FIRINGS_SEGMENT_RE: None = not attempted, False = import
# failed (cached, no retry per write).
_PRODUCTIVITY_SNAPSHOT_SEGMENT_RE = None


def _is_productivity_snapshot_segment(basename: str) -> bool:
    """True when `basename` is a productivity-snapshot date segment
    (`productivity-snapshots-YYYY-MM-DD.jsonl`), the file the
    PRODUCTIVITY_SNAPSHOTS_SEGMENTED writer lane emits instead of the legacy
    `productivity-snapshots.jsonl`.

    Pattern IMPORTED from `_productivity_snapshots`, never re-typed here, for
    the same reason as `_is_gate_firings_segment` above. The import is LAZY
    because that module pulls in `_paths` (which resolves WORLD_DIR at import),
    and this module otherwise depends on stdlib + yaml ALONE — a module-level
    import would give a pure merge library a filesystem-resolution side effect.
    Import failure degrades to False (safe-freeze).
    """
    global _PRODUCTIVITY_SNAPSHOT_SEGMENT_RE
    if _PRODUCTIVITY_SNAPSHOT_SEGMENT_RE is None:
        try:
            import _productivity_snapshots as _ps
            _PRODUCTIVITY_SNAPSHOT_SEGMENT_RE = _ps._SEGMENT_RE
        except Exception:  # noqa: BLE001 — any import/attr failure -> safe-freeze
            _PRODUCTIVITY_SNAPSHOT_SEGMENT_RE = False
    if not _PRODUCTIVITY_SNAPSHOT_SEGMENT_RE:
        return False
    return bool(_PRODUCTIVITY_SNAPSHOT_SEGMENT_RE.match(basename))


# --- : front-matter-aware preamble reconcile ----------------------
# _section_merge.merge_sections' preamble branch has exactly three outcomes:
# identical / one-side-empty / CONFLICT. A knowledge-tree node ALWAYS carries
# non-empty YAML front matter on BOTH sides, so the middle branch is unreachable
# for this store and ANY front-matter difference was an unconditional CONFLICT ->
# merge_tree_node_md returns None -> the node freezes. Every writer bumps
# last_updated / last_update_trigger, so this made the handler unable to converge
# a diverged tree node AT ALL. Measured <preamble>-conflict share of diverged
# nodes: 16/16 on one box (), 3/3 on another box () = 19/19.
#
# THIS IS NOT REJECTED ALTERNATIVE (a). governed-store-write-classes.md rejects
# "whole-file LWW on front-matter last_updated" because it picks one WHOLE FILE
# and the loser's SECTION is lost on the same-date two-section case. This
# reconciles the PREAMBLE ONLY and leaves the body to the landed section-union
# (d), so no section can ever be lost -- the same-date case is still decided by
# heading, exactly as (d) decides it.
#
# FAIL-SAFE BY CONSTRUCTION: every uncertain path returns None, which is
# byte-for-byte the behaviour that exists today. This can only ADD convergence.
_FM_RECONCILABLE_KEYS = frozenset({"last_updated", "last_update_trigger"})


def _split_front_matter(text: str):
    """Return (front_matter_text, rest_including_closing_delimiter).

    (None, None) when the document does not open with a '---' block -- the
    caller then refuses, because guessing at a node without front matter is
    exactly the silent-overwrite class this handler exists to avoid.
    """
    if not text.startswith("---"):
        return None, None
    try:
        end = text.index("\n---", 3)
    except ValueError:
        return None, None
    return text[3:end], text[end:]


def _demote_prior_source(trigger: dict, loser_source) -> dict:
    """Add the loser's provenance as prior_source_<max+1> (guard-4401).

    NEVER writes a duplicate KEY: YAML forbids duplicates at one level,
    safe_load raises nothing and silently keeps only the LAST, so a naive
    second `source:` destroys one of them (guard-2388, measured). The newest
    entry stays `source:`; every demoted one is prior_source_N with N ascending.

    AND NEVER A DUPLICATE VALUE, which is a different guarantee and the one this
    function used to lack (g-115-8294). The caller only checks the loser against
    the winner's CURRENT `source`, so a provenance string already demoted by an
    EARLIER merge failed that test and was demoted AGAIN under a fresh key. Every
    re-sync of the same pair therefore appended another copy — an unbounded
    ratchet driven by sync frequency rather than by how many distinct passes
    actually happened. Measured on
    world/knowledge/tree/system/program-alignment-health.md (2026-08-29): nine
    trigger keys carrying TWO exact-duplicate pairs, ~6.6 KB of pure duplication
    in a 14,511-char block, on a node already ~16% over the Read cap and whose
    standing instruction makes folding a precondition of appending.

    Returning `trigger` UNCHANGED when the value is already recorded is the whole
    fix, and it is load-bearing beyond dedup: the caller compares `merged == win`
    and reuses the winner's front matter VERBATIM on equality, so an already-known
    provenance now produces ZERO CHURN instead of a rewrite. That is what stops
    the growth, not merely tidies it.

    Commutativity (this handler's load-bearing property) is preserved: membership
    is order-independent, and the N numbering is still derived from the keys
    present, exactly as before.
    """
    out = dict(trigger)
    n = 0
    for k, v in out.items():
        ks = str(k)
        if ks.startswith("prior_source_"):
            tail = ks[len("prior_source_"):]
            if tail.isdigit():
                n = max(n, int(tail))
        # Scan `source` and EVERY prior_source form — including the bare
        # `prior_source` (no digit), which exists in live nodes and would
        # otherwise re-demote forever because it never matches the digit test.
        if ks == "source" or ks.startswith("prior_source"):
            if v == loser_source:
                return out
    out[f"prior_source_{n + 1}"] = loser_source
    return out


def _take_one_sided_front_matter(ours_text: str, theirs_text: str,
                                 base_text: str):
    """Return (ours, theirs) sharing the front matter the ONE side that changed
    it since the base wrote, or None (g-378-15409).

    merge_sections applies that rule to a section, never to the preamble, so
    the date tie-break in _reconcile_front_matter decided it and could hand the
    unchanged side's provenance chain back to a node whose writer had just
    archived it. Only the front matter is decided here: text between it and the
    first heading still has to match. Without a base nothing can tell an
    archived entry from one the peer never had.
    """
    texts = [ours_text, theirs_text, base_text]
    try:
        from _tree_fm_retired import strip_retired_fm_keys
        texts = [strip_retired_fm_keys(x)[0] for x in texts]
    except Exception:  # noqa: BLE001 -- compare the blocks as they were
        pass
    (o_fm, o_rest), (t_fm, t_rest), (b_fm, _) = map(_split_front_matter, texts)
    if o_fm is None or t_fm is None or b_fm not in (o_fm, t_fm):
        return None
    kept = t_fm if b_fm == o_fm else o_fm
    return "---" + kept + o_rest, "---" + kept + t_rest


def _reconcile_front_matter(ours_text: str, theirs_text: str):
    """Return (ours_text, theirs_text) sharing ONE reconciled preamble, or None.

    Call AFTER the caller's canonical side-sort, so `ours` is the deterministic,
    content-derived side and the equal-date tiebreak is identical on every box
    (commutativity is this handler's load-bearing property).
    """
    # : RETIRED keys (_tree_fm_retired.RETIRED_FM_KEYS: `parent:`)
    # come off BOTH sides before anything is compared. Without this, a node the
    # store migration stripped and a stale mirror copy that still carries the
    # key differ outside the provenance keys, so the loop below refuses and the
    # node freezes on a key no reader uses. Stripping each side independently
    # keeps the merge commutative. A side whose strip cannot be verified is left
    # as it was, which reproduces the refusal below exactly.
    try:
        from _tree_fm_retired import strip_retired_fm_keys
        ours_text = strip_retired_fm_keys(ours_text)[0]
        theirs_text = strip_retired_fm_keys(theirs_text)[0]
    except Exception:  # noqa: BLE001 -- unverifiable strip -> pre-existing path
        pass
    o_fm, o_rest = _split_front_matter(ours_text)
    t_fm, t_rest = _split_front_matter(theirs_text)
    if o_fm is None or t_fm is None:
        return None
    if o_fm == t_fm:
        return ours_text, theirs_text
    try:
        o = yaml.safe_load(o_fm)
        t = yaml.safe_load(t_fm)
    except Exception:  # noqa: BLE001 -- unparseable front matter -> freeze
        return None
    if not isinstance(o, dict) or not isinstance(t, dict):
        return None
    # Any difference OUTSIDE the two provenance keys REFUSES. Narrow on purpose:
    # a body-derived field (confidence, capability_level, ...) has its own
    # progression semantics (guard-1170) and must never be silently decided by
    # an LWW on a key its writers deliberately do not bump.
    for k in set(o) | set(t):
        if k not in _FM_RECONCILABLE_KEYS and o.get(k) != t.get(k):
            return None
    ou = str(o.get("last_updated") or "")
    tu = str(t.get("last_updated") or "")
    win, lose = (t, o) if tu > ou else (o, t)          # tie -> ours (canonical)
    win_fm = t_fm if win is t else o_fm
    merged = dict(win)                                  # preserves key order
    w_trig, l_trig = win.get("last_update_trigger"), lose.get("last_update_trigger")
    if isinstance(w_trig, dict) and isinstance(l_trig, dict):
        l_src = l_trig.get("source")
        if l_src is not None and l_src != w_trig.get("source"):
            merged["last_update_trigger"] = _demote_prior_source(w_trig, l_src)
    elif w_trig != l_trig:
        return None          # unstructured and disagreeing -> do not guess
    if merged == win:
        fm_out = win_fm                                 # verbatim: zero churn
    else:
        fm_out = "\n" + yaml.safe_dump(
            merged, sort_keys=False, allow_unicode=True,
            width=10 ** 6, default_flow_style=False)
        # guard-2388: presence of a key is NOT evidence YOUR value survived.
        # Assert the emitted block round-trips to exactly what we intended.
        try:
            if yaml.safe_load(fm_out) != merged:
                return None
        except Exception:  # noqa: BLE001
            return None
    return "---" + fm_out + o_rest, "---" + fm_out + t_rest


def merge_tree_node_md(ours: bytes, theirs: bytes, base: Optional[bytes] = None):
    """Section merge for ``world/knowledge/tree/**/*.md`` (, ).

    Moves 1,555 tree nodes from write-class (b) (fence-only: a stale fence is a
    PERMANENT wedge because no reconciler sits below the write) to class (a).

    TWO MODES, chosen by one optional argument.

    NO BASE (``base`` is None: the default, and what every caller passes except
    ``OwnCloudBackend.merge_put``). The section UNION this handler began as
    (g-115-6954): ``merge_sections`` reads an empty base as "every section on
    both sides is an addition", so a section present on both sides with
    different text is a conflict whichever side edited it, and a section one
    side deleted comes back. The handler contract is (bytes, bytes) -> bytes,
    which carries no base, and ``.history`` holds no snapshot of the
    last-reconciled bytes.

    WITH A BASE (g-115-10044). ``base`` is the bytes THIS box last reconciled
    with the store: the common ancestor of its local edit and the store head.
    ``merge_sections`` then does what it already does with one: a section only
    one side changed takes that side's text, a section one side deleted and the
    other left alone stays deleted (no resurrection), and only a section BOTH
    sides changed differently conflicts. The caller owns the proof that the
    bytes ARE the last-reconciled ones (md5 against the sync manifest baseline,
    and the local file unchanged since it was read); this function cannot check
    that and trusts the argument. A base that will not decode is no base. Why a
    per-box base is admissible after all, and the lanes that never pass one:
    governed-store-write-classes.md, "The base, re-examined (g-115-10044)".

    REFUSES rather than guesses. Returning None leaves the backend's safe-freeze
    in place, which is the status quo this goal narrowed from "every concurrent
    edit freezes" to "same-heading divergence freezes". Two refusal paths:
      * conflicts non-empty — the same heading diverged on both sides. Only a
        reader can resolve that; auto-picking is how rb-3683 happened.
      * UnicodeDecodeError — a side that will not decode must NEVER be treated
        as empty, or a one-sided edit silently becomes a whole-file overwrite.

    Rejected alternatives are recorded in
    core/config/conventions/governed-store-write-classes.md: (a) whole-file
    front-matter LWW loses a section on the same-date two-section case, and (b)
    body LINE-union can drop an interleaved section body while keeping its
    heading (rb-3683) — silent corruption INSIDE a section.
    """
    # Imported lazily: _section_merge lives beside this file, and a deferred
    # import keeps module load order irrelevant. After the first call it is a
    # cached sys.modules lookup, so the hot path pays nothing.
    from _section_merge import merge_sections
    try:
        ours_text = ours.decode("utf-8")
        theirs_text = theirs.decode("utf-8")
    except UnicodeDecodeError:
        return None
    # : an undecodable base is NO base (the union below, which refuses
    # a one-sided edit), never a guess and never an empty-but-trusted one. Unlike
    # a side, a base cannot turn a one-sided edit into an overwrite: it only ever
    # narrows what counts as a conflict, so losing it loses convergence, not data.
    base_text = ""
    if base is not None:
        try:
            base_text = base.decode("utf-8")
        except UnicodeDecodeError:
            base_text = ""
    # CANONICAL ARGUMENT ORDER — this is what makes the merge byte-for-byte
    # commutative, and without it the handler is NOT (measured ).
    # merge_sections emits ours-sections-then-theirs-sections, so with the base
    # absent EVERY section is an addition and the output order follows the
    # CALLER's argument order: merge(a,b) and merge(b,a) both keep all content
    # but differ byte-for-byte. Two own-cloud boxes merging the same divergent
    # pair see opposite (ours, theirs) by construction, so each would write a
    # different byte string for the same logical content — different hashes,
    # perpetual mirror divergence, on a file the merge just "succeeded" on.
    # Sorting the two SIDES (not the sections) is the minimal fix: it is
    # content-derived, so every box picks the same one, while each document's
    # own section order is left intact. Sorting sections alphabetically would
    # also be deterministic but would scramble the deliberate narrative order
    # of a knowledge node on its first merge. A base changes WHAT is kept, never
    # the order: its three-way decisions are symmetric in the two sides, so the
    # same sort makes the based merge commutative byte for byte too.
    if theirs_text < ours_text:
        ours_text, theirs_text = theirs_text, ours_text
    # : reconcile the YAML front matter BEFORE the section merge, so
    # merge_sections' preamble branch takes its identical-preamble path instead
    # of the unconditional CONFLICT that froze every diverged tree node. Placed
    # AFTER the canonical sort so the equal-last_updated tiebreak resolves to the
    # same side on every box. A None refusal falls through with the ORIGINAL
    # texts, which reproduces the pre-existing freeze exactly.
    # : a block only ONE side changed since the base is taken first.
    _rec = (_take_one_sided_front_matter(ours_text, theirs_text, base_text)
            or _reconcile_front_matter(ours_text, theirs_text))
    if _rec is not None:
        ours_text, theirs_text = _rec
    merged, conflicts = merge_sections(base_text, ours_text, theirs_text)
    if conflicts:
        return None
    return merged.encode("utf-8")


# : the marker a caller reads to know this handler takes a ``base``
# keyword. A handler without it keeps the (bytes, bytes) call exactly, so the
# other handlers and every test double are untouched.
merge_tree_node_md.takes_base = True


# , its second shape: the goal-note archive sinks
# ``world/audit-reports/goal-note-archive/<goal>.<field>.md``. A field past its
# cap has its oldest blocks moved here (goal-field-append.py rotate_oversize),
# and a replaced closure note is kept here (closure-note-archive.py); each write
# APPENDS one chunk that opens with a stamped header line. Unregistered, a
# both-diverged sink froze: measured 2026-12-18 on .progress_note.md, a
# rotation appended on a stale local copy while the store had taken a peer's
# rotation, diverged_skipped for 29+ consecutive sweeps until a hand repair.
# That repair was this chunk union: replayed on the frozen pair, this function
# returns the repaired bytes exactly, in both argument orders.
#
# WRITER INVENTORY (guard-1816, guard-6064, guard-7566, rb-3786): both code
# writers open the sink in append mode ("a" / "ab") and never truncate or
# rewrite it; no store-hygiene entry caps or rotates it; every other script
# that names it only reads it. Agents also hand-append chunks under an
# ``archived`` header, so that kind splits too. Nothing removes a chunk, so a
# union cannot resurrect a deletion. tests/test_merge_note_archive_md.py pins
# both writers' header templates to the pattern below (rb-5493): a writer that
# changes its header fails a test instead of silently gluing chunks together.
#
# COMMUTATIVE (guard-907), every step a function of content, never of which
# side is local: the longer head (the bytes before the first header; heads
# that are not prefix-related REFUSE, keeping the backend's safe-freeze), then
# the leading run of chunks both sides hold in the same positions, then every
# other chunk once, sorted by (header stamp, bytes). A chunk that is a strict
# byte prefix of another is dropped: it is a shared chunk that one side
# extended with a note no header pattern recognises, and keeping both would
# print it twice.
#
# RESIDUAL: chunk text that quotes a complete header line, on a line of its own
# after a blank line, splits there; when that chunk is not shared, its two
# halves sort apart by their own stamps. Nothing is lost.
_NOTE_ARCHIVE_HEADER = re.compile(
    rb"\r?\n\r?\n<!-- (?:rotated|superseded|archived) "
    rb"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)[^\r\n]*-->\r?\n")


def _split_note_archive(data: bytes) -> Tuple[bytes, List[bytes]]:
    """``data`` as (head, chunks). A chunk runs from one header's leading blank
    line up to the next header's; the head is whatever precedes the first. The
    CRLF form matches too: some sinks were written on a Windows box."""
    starts = [m.start() for m in _NOTE_ARCHIVE_HEADER.finditer(data)]
    if not starts:
        return data, []
    ends = starts[1:] + [len(data)]
    return data[:starts[0]], [data[a:b] for a, b in zip(starts, ends)]


def merge_note_archive_md(local: bytes, remote: bytes) -> Optional[bytes]:
    """Chunk union of two goal-note archive sinks; None refuses (see above)."""
    if remote.startswith(local):
        return remote
    if local.startswith(remote):
        return local
    head_l, chunks_l = _split_note_archive(local)
    head_r, chunks_r = _split_note_archive(remote)
    if head_r.startswith(head_l):
        head = head_r
    elif head_l.startswith(head_r):
        head = head_l
    else:
        return None
    n = 0
    while n < min(len(chunks_l), len(chunks_r)) and chunks_l[n] == chunks_r[n]:
        n += 1
    tail = (set(chunks_l[n:]) | set(chunks_r[n:])) - set(chunks_l[:n])
    tail = sorted((c for c in tail
                   if not any(o != c and o.startswith(c) for o in tail)),
                  key=lambda c: (_NOTE_ARCHIVE_HEADER.match(c).group(1), c))
    return head + b"".join(chunks_l[:n]) + b"".join(tail)


def merge_handler_for(path) -> Optional[Callable[[bytes, bytes], bytes]]:
    """Return the commutative merge handler for ``path``, or None when the
    store is not merge-registered (the backend then keeps its safe-freeze
    behavior for that path).

    Dispatch is by basename EXCEPT for TWELVE path-pattern branches that run
    BEFORE the _HANDLERS lookup, so a basename grep alone is NOT a complete
    classifier (see each branch's own comment below for why it exists):
      1. per-agent team-state shards  ``.../team-state/agents/<name>.yaml``
      2. per-agent daily health ledger ``.../health/<YYYY-MM-DD>.jsonl``
      3. split-store date segments ``<kind>-<YYYY-MM-DD>.jsonl`` for
         reasoning-bank / guardrails -- routed to that store's OWN handler
      4. gate-firings date segments ``gate-firings-<YYYY-MM-DD>.jsonl`` --
         routed to the legacy file's append-only handler
      5. ``core/config/**`` EXCLUSION -- a registered basename that also names
         an immutable framework config is deliberately NOT merged.
      6. tree-node markdown ``world/knowledge/tree/**/*.md`` -- section-union
         (g-115-7071); 1,555 unique basenames make per-node registration
         structurally impossible.
      7. telemetry append streams ``**/telemetry/**/*.jsonl`` -- line-union
         (g-115-6947). EXTENSION-DISCRIMINATED, never a bare directory prefix:
         the same tree holds 1,145 ``*.json`` snapshots.
      8. productivity-snapshot date segments
         ``productivity-snapshots-<YYYY-MM-DD>.jsonl`` -- routed to the legacy
         file's append-only handler (g-358-49)
      9. per-sweep audit reports ``world/audit-reports/*.jsonl`` -- line-union
         (g-115-9645). EXTENSION-DISCRIMINATED and IMMEDIATE-PARENT-matched:
         the directory also holds 14 non-.jsonl files, and the
         ``close-reviews/`` subdir is a class (b) fence-only store
      10. rotated board stores ``world/board/<registered>.jsonl`` -- a basename
          registered to the plain line-union is SWAPPED for its rotation-aware
          variant, merge_rotated_board_jsonl (g-358-81)
      11. retrieval-trace date segments ``retrieval-trace-<YYYY-MM-DD>.jsonl``
          -- inherit whatever _HANDLERS registers for the legacy file (g-358-220)
      12. goal-note archive sinks ``world/audit-reports/goal-note-archive/*.md``
          -- chunk-union, merge_note_archive_md (g-115-15006); ``.history``
          copies excluded for branch 9's reason
    Branches 1-4, 7-9, 11 and 12 register stores whose basenames are DYNAMIC and therefore
    unenumerable; branch 5 un-registers a path whose basename is AMBIGUOUS. So
    the answer to "is this store merge-protected?" can be YES with no basename
    entry (1-4, 7, 8, 11, 12) and NO despite one (5) -- always resolve through this function,
    never through a grep of the dict. Branch 10 changes WHICH handler, never
    whether one exists, so for it a dict grep names the wrong function.

    Shard detail: basenames are dynamic (alpha.yaml/bravo.yaml/...) and so cannot
    be enumerated in _HANDLERS. Those
    match by PATH PATTERN (parent dir ``agents`` under ``team-state``) so new
    agents are covered automatically without touching this registry. Without
    the branch, shard basenames returned None and the backend froze peer shards
    on the both-diverged 412 -> fresh-SELF + stale-PEERS on every box (rb-3150;
    fixed g-115-2133). The composite ``team-state.yaml`` is NOT under
    ``team-state/agents/`` so it still routes by basename to merge_team_state."""
    parts = str(path).replace("\\", "/").split("/")
    if (len(parts) >= 3 and parts[-3] == "team-state"
            and parts[-2] == "agents" and parts[-1].endswith(".yaml")):
        return merge_team_state_shard
    # THIRD path-pattern case (-e), for the SAME reason as the shard
    # branch above: the per-agent health ledger is DAILY-ROTATED
    # (agents/<name>/health/<YYYY-MM-DD>.jsonl), so its basenames are dates and a
    # basename-keyed _HANDLERS entry could only ever cover the days someone
    # thought to enumerate. Matching by parent dir covers every past and future
    # day automatically, exactly as the shard branch covers every future agent.
    #
    # Its sibling store skill-invocations.jsonl has a STATIC basename and so is a
    # normal _HANDLERS entry -- the two halves of this goal land in two different
    # places for that reason alone, not by oversight.
    #
    # Same append-only handler and same evidence as that entry: no removal path
    # in code, and 0 byte-identical duplicate lines across all 8045 live records
    # on this box, so the line-union cannot collapse a distinct event.
    if (len(parts) >= 2 and parts[-2] == "health"
            and parts[-1].endswith(".jsonl")):
        return merge_append_only_jsonl
    # FOURTH path-pattern case (), dynamic-basename like branches 1 and 2:
    # the reasoning-bank / guardrails content stores are being date-SEGMENTED
    # (`<kind>-YYYY-MM-DD.jsonl`) so the ~112-117 adds/day append to a small live
    # segment instead of rewriting a 20.5MB / 9.4MB object on every write. Segment
    # names are dates, so a basename-keyed _HANDLERS entry could only cover days
    # someone thought to enumerate.
    #
    # WITHOUT THIS BRANCH A SEGMENT IS UNREGISTERED, AND FOR THESE STORES THAT IS
    # NOT A SOFT DEFAULT. They are governed-store write-class (b) — no reconciler
    # below the write — so a stale fence is a PERMANENT wedge, not a retry. This
    # must therefore land BEFORE any writer emits a segment, which is why it is
    # here while the writer is not yet built.
    #
    # ROUTES TO THE STORE'S OWN HANDLER, NOT merge_append_only_jsonl. A segment is
    # a SHARD of reasoning-bank / guardrails carrying the identical record schema,
    # so it gets the identical treatment. "Append-DOMINATED" is not "append-only":
    # non-counter fields are still mutated in place on these records (status ->
    # retired, next_review_eligible_at, valid_to), and a line-union over a mutated
    # record yields TWO lines for it — the insights.jsonl / experience-archive.jsonl
    # corruption documented in the DEFERRED block above. The id-keyed handlers
    # reconcile that correctly (retired-dominates, MAX counters) and are keyed on
    # stable content identity rather than the volatile id, so they work on any
    # SUBSET of the store rather than assuming they see all of it.
    #
    # RESIDUAL, stated rather than discovered later: _merge_id_keyed_jsonl's
    # collision RE-ID path picks "the next free rb-N/guard-N" from the two blobs it
    # was handed, which for a segment is a narrower view than the whole store, so a
    # re-id could collide with an id living in a different segment. That is a real
    # narrowing — and it is still strictly better than the alternative, because the
    # alternative is the permanent wedge above rather than a correct merge. Revisit
    # when the writer lands and ids can be allocated store-wide.
    #
    # The matcher is IMPORTED from _utilization_store, never re-typed: that module
    # owns `segment_name` (what the writer will emit) beside `_segment_re` (what
    # readers match) precisely so the two cannot drift, and a third private copy
    # here would reintroduce exactly the drift it exists to prevent. The import is
    # LAZY because this module otherwise depends on stdlib + yaml ALONE, and
    # _utilization_store pulls in _paths (which resolves WORLD_DIR at import) — a
    # module-level import would give a pure merge library a filesystem-resolution
    # side effect. On ImportError we fall through to safe-freeze, the same
    # conservative default an unregistered store already gets.
    _seg_kind = _segment_store_kind(parts[-1])
    if _seg_kind is not None:
        return _SEGMENT_HANDLERS[_seg_kind]
    # FIFTH path-pattern case ( /  cutover): the gate-firings
    # date segments `meta/gate-firings-YYYY-MM-DD.jsonl` that gate-firings-flush.py
    # writes once GATE_FIRINGS_SEGMENTED is set. Dynamic basenames like branches
    # 1-4, and a HOT store -- every box flushes into the SAME live segment at
    # every iteration close -- so an unregistered segment is not a soft default:
    # a fenced-PUT 412 has no reconciler below the write and falls to the bare
    # RMW retry, which loses more races in lockstep contention than the merge
    # path the legacy file has always had. It inherits the legacy file's handler
    # (merge_append_only_jsonl, `"gate-firings.jsonl"` in _HANDLERS): identical
    # record schema, identical dedup identity (gate-firings-flush._serialize is
    # pinned to json.dumps(rec, ensure_ascii=True) for exactly this reason), and
    # NO removal path -- the G5 age-cap in store-hygiene.yaml is keyed on the
    # legacy basename, so a segment is append-only for its whole life and a
    # line-union can never resurrect a deletion (guard-1816 satisfied).
    if _is_gate_firings_segment(parts[-1]):
        return merge_append_only_jsonl
    # EIGHTH path-pattern case (): the productivity-snapshot date
    # segments `world/productivity-snapshots-YYYY-MM-DD.jsonl` that the G4 block
    # in productivity-stop-gate.sh writes once PRODUCTIVITY_SNAPSHOTS_SEGMENTED
    # is set. Dynamic basenames like branches 1-4, and a HOT store — every box
    # appends one record at every iteration close (measured 662 appends/24h
    # fleet-wide), so an unregistered segment is not a soft default: a fenced-PUT
    # 412 has no reconciler below the write and falls to the bare RMW retry,
    # which loses races in lockstep contention.
    #
    # PLACED HERE, beside its structural twin, rather than appended at the end of
    # the dispatcher (guard-1907): the registration branches cluster ABOVE the
    # `core/config` EXCLUSION below, and a registration appended past an
    # exclusion gate inherits it. Harmless for this path today (parent is
    # `world`, never `config`), but the ordering is the invariant, not the
    # accident that today's path survives it.
    #
    # It inherits the legacy file's handler (merge_append_only_jsonl,
    # `"productivity-snapshots.jsonl"` in _HANDLERS): identical record schema,
    # and NO removal path anywhere in the tree — guard-1816 verified 2026-09-04
    # by walking every write site, of which there is exactly ONE (the bare
    # `open(snap_path, "a")` in productivity-stop-gate.sh). Every other reference
    # is a reader, a docstring, or a config mention, so a segment is append-only
    # for its whole life and a line-union can never resurrect a deletion.
    if _is_productivity_snapshot_segment(parts[-1]):
        return merge_append_only_jsonl
    # NINTH path-pattern case (): the per-sweep audit reports under
    # `world/audit-reports/*.jsonl`. Dynamic basenames like branches 1-4, 7 and
    # 8 — repo-hygiene is date-stamped (`repo-hygiene-YYYY-MM-DD.jsonl`), so a
    # basename entry could only ever cover the days someone enumerated.
    #
    # WITHOUT THIS BRANCH THE FILE WEDGES AND THEN LOSES HALF ITS ROWS. Measured
    # 2026-09-10 on one live file: local 61 lines / 132,859 B vs store 60 lines /
    # 127,679 B with only 8 lines SHARED (52 store-only + 53 local-only). The
    # own-cloud sweep saw both-diverged with no handler and SKIPPED it every pass
    # — 36/50/39 sweeps reported to three different agents for that one file —
    # and whichever side pushed next would have destroyed ~52 rows silently.
    # These reports are what a PR-merge readiness check reads across 61 repos,
    # so silent loss makes that gate report clean on stale data. FOURTH
    # recurrence of guard-1055 (after rb-3150, rb-3388, ).
    #
    # EXTENSION-DISCRIMINATED, never a bare directory prefix — the same
    # directory holds 14 non-.jsonl files (README.md, dated .txt disposition
    # logs, .md classifications, alert-sweep-seen-backlog.json).
    #
    # IMMEDIATE-PARENT (parts[-2]), not a recursive prefix: the `close-reviews/`
    # subdirectory is a **class (b) fence-only** goal-keyed store whose own
    # module docstring forbids treating it as mergeable. It holds .json today so
    # the extension test already excludes it, but matching the immediate parent
    # means a future nested store of a different shape cannot be swept in by
    # accident. Verified 2026-09-11: 0 nested .jsonl under audit-reports/.
    #
    # BYTE-COMMUTATIVE, which is the constraint that actually binds here
    # (guard-4641). merge_append_only_jsonl dedups on the serialized line and
    # emits sorted(by_line.values(), key=(_log_ts, _canon)) — a deterministic
    # total order over CONTENT, so md5(merge(a,b)) == md5(merge(b,a)). A
    # union that converged only on set-equality would pass every content test
    # and still re-diverge in production, because each box would write different
    # bytes and the next compare would see divergence again.
    #
    # NO REMOVAL PATH (guard-1816), verified by walking the write sites:
    # worker-closure-audit.py uses locked_append_jsonl, s3-churn-alarm.sh uses
    # `>>`, and no entry in core/config/store-hygiene.yaml names audit-reports
    # (19 entries present, so the absence is a measured zero). A line-union
    # therefore cannot resurrect a deletion.
    #
    # RESIDUAL, stated rather than discovered later: repo-hygiene-<date>.jsonl is
    # NOT append-only in the strict sense — repo-hygiene-sweep.py builds its
    # records fresh and TRUNCATE-writes (`out_path.open("w")`), never reading the
    # existing file. Rows are keyed by an absolute `repo` path and carry NO
    # timestamp, so the union is exactly right ACROSS boxes (different roots
    # never collide; measured on the live file: 57 rows, 57 distinct repo keys,
    # two box roots already coexisting) but a same-box same-date RE-RUN whose
    # repo state changed keeps both the stale and the fresh row, with no
    # timestamp to disambiguate them. That is bounded — only repos that changed
    # between two same-day sweeps on one box — and strictly better than the
    # wedge it replaces, which destroys half the rows outright. A timestamp or a
    # per-box run id on the row would let an id-keyed handler retire the stale
    # one; that is a writer change, filed separately rather than inlined here.
    #
    # alert-sweep-seen.jsonl ALREADY routes to this same handler by basename, so
    # this branch changes nothing for it.
    #
    # `.history` IS EXCLUDED, and the exclusion is the reason this branch tests
    # for it rather than trusting the parent-dir match alone: the copy-on-write
    # version store keeps its own `.history/snapshots/audit-reports/` tree whose
    # files carry these exact basenames and parent name. A snapshot is an
    # IMMUTABLE point-in-time copy — unioning two boxes' snapshots would corrupt
    # the very artifact the history store exists to preserve, which is the
    # opposite of the divergence this branch repairs. (The pre-existing BASENAME
    # entry for alert-sweep-seen.jsonl already reaches its .history twin; that
    # over-match predates this branch and is left alone rather than widened.)
    if (len(parts) >= 2 and parts[-2] == "audit-reports"
            and parts[-1].endswith(".jsonl")
            and ".history" not in parts):
        return merge_append_only_jsonl
    # TWELFTH path-pattern case (): the goal-note archive sinks, one
    # file per <goal>.<field>, so the basenames are dynamic (630 on one box,
    # 2026-12-18). Beside branch 9 because both key on audit-reports, and
    # IMMEDIATE-PARENT matched for the same reason: the directory above holds
    # other .md files that are not sinks. `.history` is excluded for branch 9's
    # reason. Writer inventory and merge rules: merge_note_archive_md.
    if (len(parts) >= 3 and parts[-3] == "audit-reports"
            and parts[-2] == "goal-note-archive"
            and parts[-1].endswith(".md")
            and ".history" not in parts):
        return merge_note_archive_md
    # TENTH path-pattern case (): the ROTATED board stores. Every
    # *.jsonl under world/board/ is rotated by the store-hygiene glob, and the
    # ones registered below to merge_append_only_jsonl (the channels and their
    # -reads sidecars) would otherwise put a rotated-out slice back into the live
    # file whenever the rotation's write collides with a peer's. Keyed on the
    # IMMEDIATE parent plus the EXISTING registration, so the same basenames
    # elsewhere keep the plain union and the unregistered -archive files stay
    # fence-only. See merge_rotated_board_jsonl for why only a front-slice
    # rotation is removed.
    # `.history` is excluded for branch 9's reason (): a snapshot is an
    # immutable point-in-time copy, never a rotated live window.
    if (len(parts) >= 2 and parts[-2] == "board"
            and ".history" not in parts):
        # A DATE SEGMENT INHERITS ITS PARENT CHANNEL'S REGISTRATION ().
        # This test keyed on the EXACT basename, so the live `coordination.jsonl`
        # resolved and every `coordination-<YYYY-MM-DD>.jsonl` segment resolved to
        # None. A board store is class (b) fence-only (governed-store-write-classes
        # .md): there is no reconciler below the write, so a handler-less segment
        # under six concurrent cross-box writers is a PERMANENT WEDGE, not a
        # retryable conflict (guard-6883; rb-2639 records own-cloud CAS
        # write_conflict as exactly a per-object stale-IfMatch deadlock).
        # The segment predicate is IMPORTED from _board_paths and never
        # re-derived here, so merger, writer, reader and discovery cannot drift
        # apart about what a segment IS (guard-5940, guard-2108 -- the same
        # one-definition discipline  applied on the reader side).
        # Inheritance is deliberately one level and parent-registration-gated: an
        # unregistered channel's segment still resolves to None, and an archive
        # returns None from segment_parent by construction ("archive" is not a
        # date), so neither is widened by this branch.
        _registered = _HANDLERS.get(parts[-1])
        if _registered is None:
            _parent = segment_parent(parts[-1])
            if _parent is not None:
                _registered = _HANDLERS.get(live_name(_parent))
        if _registered is merge_append_only_jsonl:
            return merge_rotated_board_jsonl
    # ELEVENTH path-pattern case (): the retrieval-trace date segments
    # `retrieval-trace-YYYY-MM-DD.jsonl`. Branch 10's  shape: a segment
    # INHERITS its parent's registration, looked up in _HANDLERS rather than
    # hardcoded, so a later change to the legacy file's handler carries the
    # segments with it. Registered BEFORE any segmented writer exists (guard-1055):
    # a handler-less segment under concurrent cross-box appends write-freezes.
    # guard-1816, walked 2026-09-27: one writer (retrieve.py _log_retrieval_trace,
    # a bare append) and no store-hygiene rotation or age cap, so a segment is
    # append-only for its whole life and a union cannot resurrect a deletion.
    _rt_parent = _retrieval_trace_parent(parts[-1])
    if _rt_parent is not None and _HANDLERS.get(_rt_parent) is not None:
        return _HANDLERS[_rt_parent]
    # Second PATH-PATTERN case (), for the opposite reason to the
    # shard branch above: that one exists because the basenames are DYNAMIC,
    # this one because a basename can be AMBIGUOUS. A name registered in
    # _HANDLERS may ALSO name an immutable framework config under core/config/,
    # and the two files share NO schema -- core/config/skill-gaps.yaml is the
    # forge_threshold/gap_types DEFINITION, while the synced meta one is
    # {last_updated, gaps[]}. Applying a state-file handler to a config is a
    # schema mismatch, not a merge.
    #
    # Measured 2026-08-01 by walking every registered basename against disk:
    # 3 of 83 collide -- meta.yaml, skill-gaps.yaml, skill-relations.yaml.
    # The guard is CENTRAL (above the _HANDLERS lookup) rather than per-basename
    # because the original form covered meta.yaml ALONE, which left the other
    # two exposed; a per-basename guard must be remembered once per future
    # collision, and a guard you have to remember is the failure mode that
    # hides. Registering by basename is what makes this possible at all, so the
    # exclusion belongs where every basename passes through.
    #
    # NEGATIVE (exclude the config) rather than positive (require parent ==
    # "meta"), because META_PATH is user-configurable and may be named anything
    # (CLAUDE.md external paths); a positive test would silently return None for
    # every custom-named meta root.
    #
    # Scoped to core/config, NOT to any dir named "config": WORLD_PATH carries
    # its own config/ overlay dir (8 files, none currently a registered
    # basename), and a bare parts[-2] == "config" test would silently start
    # returning None for any overlay that later takes a registered name. The
    # len(parts) < 3 arm keeps a bare relative "config/<name>.yaml" excluded,
    # preserving the prior meta.yaml behavior for that shape.
    if parts[-2:-1] == ["config"] and (len(parts) < 3 or parts[-3] == "core"):
        return None
    # SIXTH path-pattern case (): tree-node markdown. Basename-keying
    # is structurally impossible here — _HANDLERS is basename-keyed and every one
    # of the 1,555 nodes has a UNIQUE basename, so per-node registration could
    # never be written. Same reason branches 1-4 exist.
    if (parts[-1].endswith(".md")
            and "tree" in parts and "knowledge" in parts
            and parts.index("knowledge") + 1 < len(parts)
            and parts[parts.index("knowledge") + 1] == "tree"):
        return merge_tree_node_md
    # SEVENTH path-pattern case (): telemetry APPEND STREAMS. Dynamic
    # basenames like branches 1-4 — the wedge is a property of the DIRECTORY's
    # write pattern (remote-appended event streams), not of any one file, so a
    # basename entry only covers the files someone thought to enumerate. That is
    # not hypothetical: zakpod1-thermal.jsonl was diagnosed first (60 consecutive
    # diverged_skipped sweeps) and ONE DAY LATER a second, unrelated telemetry
    # file turned up frozen at 1,045 sweeps on another box. A basename cure would
    # have been re-litigated immediately.
    #
    # WHY EXTENSION-DISCRIMINATED AND NOT A BARE `telemetry/` PREFIX — this is
    # the scope decision, recorded here so it is not re-opened. Measured on this
    # box: world/telemetry holds 1,145 `*.json` against 6 `*.jsonl`. The .json
    # mass is `bridge-sessions/<port>/ci-<uuid>.json` plus `plugin-version.json`,
    # which are SNAPSHOTS — single JSON objects, last-writer-wins. A line-union
    # over one of those concatenates two versions of a record into invalid JSON,
    # so a prefix widened without a class branch turns this cure into the next
    # corruption. The `.jsonl` test IS the class branch. The snapshots are
    # deliberately left unregistered here: they are session-UUID / port-keyed
    # machine-local telemetry, which guard-1055's own scope correction (the
    #  supersession finding) says belongs in .gitignore rather than in
    # this registry — registering 1,145 of them would be the anti-pattern that
    # guardrail names, not a fix.
    #
    # ANY DEPTH, on evidence rather than taste: the second specimen was two
    # levels down (`telemetry/bridge-sessions/<port>/`), and a `parts[-2] ==
    # "telemetry"` test would have missed it. Same shape as branch 6, which also
    # matches on segment membership rather than a fixed position.
    #
    # APPEND-ONLY VERIFIED PER FILE (rb-245: read the writers, do not infer from
    # the name — two of these are named "state" and "snapshot"). All six live
    # `.jsonl` files, and NO REMOVAL path exists for any of them (no prune,
    # truncate, filter or expire reference fleet-wide), so guard-1816's
    # disqualifier — a deletion path makes the union resurrect deleted records —
    # is not reached.
    #
    # ROTATION IS NOT A REMOVAL PATH, and one now exists ():
    # zakpod1-thermal-record.sh dates its output daily. That opens a NEW file and
    # never removes a line, so every record still merges by union and the
    # disqualifier stays unreached — verified against merge_handler_for() itself,
    # which returns this same handler for the dated name. A ring buffer, prune or
    # truncate on ANY file in this table WOULD reach it (the union resurrects the
    # deleted lines from every peer's copy), so bound these stores by ROTATING,
    # never by deleting. store-hygiene.yaml configures no cap on world/telemetry/*:
    #   zakpod1-thermal.jsonl     zakpod1-thermal-record.sh   `sample >> "$CUR"`
    #   studio-edit-state.jsonl   roblox-edit-state.sh        `' >> "$LEDGER"`
    #   cycle-sidecar-exits.jsonl cycle.sh                    open(OUTF, "a")
    #   bridge-liveness.jsonl     cycle.sh                    open(OUTF, "a")
    #   s3-cost-telemetry.jsonl   locked_append_jsonl         (already registered
    #                             by basename; this branch now shadows that entry
    #                             with the IDENTICAL handler, so behavior is
    #                             unchanged — the entry is kept because it
    #                             carries its own  evidence)
    #   ayoai-warmpool-snapshot.jsonl — RESIDUAL, stated rather than discovered
    #                             later: no writer found on this box or anywhere
    #                             in the product estate, so its write mode is
    #                             UNVERIFIED and it is covered by inference from
    #                             the directory's pattern, not by evidence. If it
    #                             ever gains a rewriting writer, this branch is
    #                             where that breaks.
    #
    # merge_append_only_jsonl is commutative by construction (guard-907): dedup is
    # by serialized line and _parse_jsonl_lossy is symmetric in its two arguments.
    if parts[-1].endswith(".jsonl") and "telemetry" in parts:
        return merge_append_only_jsonl
    if parts[-1] == "meta.yaml":
        return merge_meta_index
    return _HANDLERS.get(parts[-1])  # os.path.basename on Windows; splits a backslash path on every OS
