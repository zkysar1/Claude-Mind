"""POST /v1/store/{append,replace,merge} — generic JSONL store writer.

ONE implementation of locked append / full-replace / merge over the daemon
write infra (file_locks + history + changelog + jsonl_cache invalidation),
parameterized by store_registry.StoreSpec. Replaces the per-family
add/update/merge CLI subcommands family-by-family.

Same daemon write infrastructure pattern as pipeline_write.py /
aspirations_write.py — history.snapshot -> _atomic_write_with_fallback ->
changelog.append -> cache invalidate, all inside file_locks.locked(path)
(the cross-process .lock the family CLI used, so this serialises correctly
with the other agents' daemons writing the same world/meta files).

Contract (mirrors pipeline_write.py's query+body split):
  ?store=<key>   required for every op (the ONE variable per call)
  ?id=<value>    replace/merge: the record key, coerced per StoreSpec
  body           append/replace: JSON record; merge: JSON patch

Design + rationale: zeta/reports/phase3-h2-wave-plan.md, HARDENING sec17.4.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..jsonl_cache import cache as _jsonl_cache
from .. import file_locks, history, changelog

from _fileops import _atomic_write_with_fallback, locked_append_jsonl  # noqa: E402
from storage_backend import LocalBackend, get_backend  # noqa: E402  # s5b: own-cloud read freshness
from ..agent_paths import assert_not_cruft  # noqa: E402

# _stamp_now is imported (rather than re-deriving strftime here) so the
# amend_stamp_field value is byte-identical in format to `created` — the merge
# compares these as normalized strings, so a format divergence would order them
# wrongly. Private-by-underscore but same-package; the shared format IS the point.
from ..store_registry import STORE_REGISTRY, apply_defaults, content_key, _stamp_now
from ._jsonl_common import displacement_notice, find_displacers


# ---------------------------------------------------------------------------
# Value parsing (verbatim from pipeline_write.py _parse_value)
# ---------------------------------------------------------------------------

def _parse_value(value_str: str):
    """Parse a string value into the appropriate Python type."""
    if value_str == "true":
        return True
    if value_str == "false":
        return False
    if value_str == "null":
        return None
    if value_str == "[]":
        return []
    if value_str.startswith("{") or value_str.startswith("["):
        try:
            return json.loads(value_str)
        except json.JSONDecodeError:
            pass
    try:
        return int(value_str)
    except ValueError:
        pass
    try:
        return float(value_str)
    except ValueError:
        pass
    return value_str


# ---------------------------------------------------------------------------
# JSONL read/write helpers (same pattern as pipeline_write.py)
# ---------------------------------------------------------------------------

def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    # s5b (own-cloud): EVERY caller holds file_locks.locked(path) for a
    # read-modify-write (verified: all 5 call sites are inside `with
    # file_locks.locked(path):`). Force-fresh the local cache from the backend
    # before reading — bypasses the cache TTL so the RMW never starts from a
    # stale cached value (lost-update prevention) AND records the If-Match fence
    # etag for the _atomic_write_jsonl that follows. No-op on LocalBackend (zero
    # added I/O); also materializes a remote-only file so the exists() check and
    # read below see it. Mirrors _fileops.locked_modify_jsonl.
    get_backend().refresh(path)
    items: List[Dict[str, Any]] = []
    if not path.exists():
        return items
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            items.append(json.loads(line))
    return items


def _atomic_write_jsonl(path: Path, items: List[Dict[str, Any]]) -> None:
    assert_not_cruft(path.parent, "mkdir (store._atomic_write_jsonl)")
    path.parent.mkdir(parents=True, exist_ok=True)

    def _write(handle):
        for item in items:
            handle.write(json.dumps(item, ensure_ascii=True) + "\n")

    _atomic_write_with_fallback(
        path, _write, fallback_counter_key="daemon_store_write")


def _agent_name(ctx) -> str:
    return (ctx.headers.get("x-mind-agent") or "").strip() or "system"


def _require_agent_header(ctx) -> Optional["Response"]:  # type: ignore[name-defined]
    """Reject store writes when X-Mind-Agent header is missing/empty.

    Without this gate, an empty header lets agent_paths.AgentPathResolver
    fall back to `_first_available_agent()` (alphabetically first agent
    with a local-paths.conf — typically "alpha"). The downstream validator
    then surfaces the misleading "Invalid journal_file: bravo/... (expected
    alpha/journal/...)" error even though the caller's environment had
    MIND_AGENT=bravo. The bravo session-77 incident (2026-05-18) was
    exactly this shape: MIND_AGENT was empty at journal-add invocation,
    rt_curl omitted the header, daemon resolved to alpha, validator
    rejected the bravo-shaped body with the wrong-agent error.

    Per-agent store writes require explicit agent identity. Read endpoints
    that legitimately have no agent context (admin, health) bypass this
    gate by not calling it.

    See g-115-957.
    """
    from ..server import Response
    agent = (ctx.headers.get("x-mind-agent") or "").strip()
    if not agent:
        return Response.error(
            400, "missing_agent_header",
            "X-Mind-Agent header required for store writes. Caller "
            "environment likely has MIND_AGENT empty/unset — the wrapper "
            "omits the header when MIND_AGENT is empty, and the daemon "
            "must not silently fall back to the alphabetically first agent "
            "(g-115-957). Set MIND_AGENT explicitly before invoking the "
            "wrapper, or pass --agent to rt_curl.",
        )
    return None


# ---------------------------------------------------------------------------
# Request plumbing
# ---------------------------------------------------------------------------

def _spec_or_error(ctx) -> Tuple[Optional[Any], Optional["Response"]]:  # type: ignore[name-defined]
    from ..server import Response
    store = (ctx.query.get("store") or "").strip()
    if not store:
        return None, Response.error(400, "missing_param",
                                    "query parameter 'store' required")
    spec = STORE_REGISTRY.get(store)
    if spec is None:
        return None, Response.error(400, "unknown_store",
                                    f"No store registered for '{store}'")
    return spec, None


def _parse_body(ctx) -> Tuple[Optional[dict], Optional["Response"]]:  # type: ignore[name-defined]
    from ..server import Response
    if not ctx.body:
        return None, Response.error(400, "invalid_body", "empty body")
    try:
        obj = json.loads(ctx.body.decode("utf-8"))
    except (ValueError, json.JSONDecodeError) as e:
        return None, Response.error(400, "invalid_body",
                                    f"body must be JSON: {e}")
    if not isinstance(obj, dict):
        return None, Response.error(400, "invalid_body",
                                    "body must be a JSON object")
    return obj, None


def _find(items: List[dict], spec, key) -> Optional[Tuple[int, dict]]:
    for i, rec in enumerate(items):
        if rec.get(spec.id_field) == key:
            return (i, rec)
    return None


def _record_desc(spec, rec: dict) -> str:
    """One record as the identity refusals name it: its id, content key and created stamp."""
    return (f"{rec.get(spec.id_field)} (key {content_key(spec, rec)}, "
            f"created {rec.get('created')})")


def _identity_refusal(spec, key, what: str, rec: dict,
                      displacers: List[dict], expect_key: Optional[str]) -> str:
    """Detail of a refusal of a write by id that names WHICH record the id means ().

    Says what `key` holds now and which records were re-id'd off it, each with the
    content key the caller passes as expect_key to say which one it means."""
    held = _record_desc(spec, rec)
    others = "; ".join(_record_desc(spec, r) for r in displacers)
    if expect_key is not None:
        why = (f"{key} holds {held}, not the record with key {expect_key}. "
               + (f"Re-id'd off {key} by a concurrent-allocation collision: {others}."
                  if others else
                  f"No record was re-id'd off {key}, so the record you mean may have been "
                  "dropped by a merge or changed identity."))
    else:
        why = (f"{key} names more than one record: it holds {held}, and a "
               f"concurrent-allocation collision re-id'd {others} off it. A write by id alone "
               f"cannot say which you mean, and a citation of {key} written before that merge "
               "refers to one of the others.")
    return (f"Refusing to write {what} on {key}: {why} NOTHING WAS WRITTEN. Re-issue "
            f"against the id of the record you mean, or pass expect_key=<its key> to confirm "
            f"which record {key} names.")


def _parse_expect_key(ctx, spec) -> Tuple[Optional[str], Optional["Response"]]:  # type: ignore[name-defined]
    """The caller's identity assertion, shape-checked (, ).

    An id names a record only until the next cross-box merge: when two boxes mint the same id
    the merge re-ids one of the two (displaced_from), so a write by that id lands on the OTHER
    record, with nothing in the answer to say so. expect_key is the caller's statement of WHICH
    record it means (store_registry.content_key: the merge identity, which the add path
    returns). Shape-checked before any lock so a bad value costs none; compared inside the lock
    by _identity_check, the only place it is atomic with the write. An empty value is refused:
    it would skip the assertion while the caller believes it made one."""
    from ..server import Response
    expect_key = ctx.query.get("expect_key")
    if expect_key is None:
        return None, None
    expect_key = expect_key.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{16}", expect_key):
        return None, Response.error(
            400, "invalid_expect_key",
            "expect_key must be the 16 hex chars content_key returns, "
            f"got {expect_key[:40]!r}")
    if not spec.immutable_fields:
        return None, Response.error(
            400, "expect_key_unsupported",
            f"store '{ctx.query.get('store')}' declares no identity fields, so its "
            "records have no content key to assert.")
    return expect_key, None


def _identity_check(spec, key, what: str, items: List[dict], rec: dict,
                    expect_key: Optional[str]) -> Tuple[Optional["Response"], List[dict]]:  # type: ignore[name-defined]
    """Which record does this id name NOW? (, )

    A displacer is a record the merge re-id'd OFF this id: its author still cites the id, and
    an unasserted write would land on the record that kept it. Returns (refusal, displacers).
    A refusal comes back before anything is changed, so a refusal writes nothing. what is the
    write being refused, as the refusal text names it."""
    from ..server import Response
    displacers = find_displacers(items, key)
    if expect_key is not None:
        if content_key(spec, rec) != expect_key:
            return Response.error(
                409, "expect_key_mismatch",
                _identity_refusal(spec, key, what, rec, displacers, expect_key)), displacers
    elif displacers:
        return Response.error(
            409, "displaced_id_unasserted",
            _identity_refusal(spec, key, what, rec, displacers, None)), displacers
    return None, displacers


def _identity_answer(rec: dict, key, displacers: List[dict],
                     expect_key: Optional[str]) -> Dict[str, Any]:
    """The 200 body of a write by id (, ).

    The displacement notice is the annotation the read path adds (g-115-6704): on a COPY and
    after the commit, because it is advice to this caller and is never stored. A caller that
    sent expect_key gets the echo that the compare RAN: a daemon that predates the parameter
    ignores it and still answers 200 (guard-5505), so such a caller must require this block.
    With no key sent and nothing displaced the body is exactly what it was before."""
    out = rec
    if displacers:
        out = dict(rec)
        out["_displacement_notice"] = displacement_notice(key, displacers)
    body: Dict[str, Any] = {"ok": True, "record": out}
    if expect_key is not None:
        body["precondition"] = {"checked": True, "expect_key": expect_key}
    return body


def _commit(ctx, spec, path: Path, items: List[dict], summary: str) -> None:
    """history.snapshot -> atomic write -> changelog.append -> cache
    invalidate. Byte-identical sequence to pipeline_write.py (the proven
    daemon write pattern). base resolves via spec.base(ctx) so agent /
    world / meta stores all get the correct history+changelog root."""
    base = spec.base(ctx)
    agent = _agent_name(ctx)
    history.snapshot(path, base, agent, summary=summary)
    _atomic_write_jsonl(path, items)
    changelog.append(base, agent, path, "edit", summary=summary,
                     lines_changed=len(items))
    _jsonl_cache().invalidate(path)


# ---------------------------------------------------------------------------
# Near-duplicate refusal ()
# ---------------------------------------------------------------------------
# The wrapper-side advisory (store_dupe_warn.py in the *-add.sh wrappers) warns
# and never blocks — and guard-4090 measured the consequence: every warned twin
# still landed. This is the enforcement tier at the SINGLE write chokepoint all
# add paths share. Past the store's refuse_threshold the append returns 409
# near_duplicate with a pointer to the existing entry, and that entry's
# times_inferred_helpful is incremented post-lock (independent re-derivation of
# the same content is usefulness evidence — same counter as the board
# findings-citation lane; never times_cited, which carries zero weight in the
# active utilization_score v1). Body field `allow_near_dup: true` (popped in
# append(), never stored) bypasses. Anticipation gate ⇒ every failure inside
# the check or its side effects fails OPEN and the add proceeds (rb-605,
# guard-3803: the deny-message construction sits inside the same boundary).

_INCREMENT_WRAPPER = {
    "guardrails": "guardrails-increment.sh",
    "reasoning-bank": "reasoning-bank-increment.sh",
}


class _IncrementCtx:
    """Minimal ctx shim to drive increment() in-process (the board_write.py
    _SubCtx pattern). Forwards paths + headers so the increment is attributed
    to the refused writer's agent."""

    __slots__ = ("paths", "headers", "query", "body")

    def __init__(self, ctx, query):
        self.paths = ctx.paths
        self.headers = ctx.headers
        self.query = query
        self.body = b""


def _near_dup_verdict(spec, store_key: str, rec: dict, items: list):
    """refuse_check() over the in-lock items snapshot. Returns the evidence
    dict or None; ANY internal failure returns None (fail-open)."""
    try:
        import store_dupe_warn as _sdw
        cfg = _sdw.STORES.get(store_key or "")
        if not cfg or not cfg.get("refuse_threshold"):
            return None
        corpus = []
        for d in items:
            if not isinstance(d, dict):
                continue
            if str(d.get("status", "")).lower() in _sdw._INACTIVE_STATUSES:
                continue
            text = _sdw.signal_text(d, cfg["fields"])
            if text:
                corpus.append((str(d.get(spec.id_field, "")), text))
        return _sdw.refuse_check(rec, store_key, corpus)
    except Exception:
        return None


def _near_dup_refusal_response(store_key: str, verdict: dict) -> "Response":  # type: ignore[name-defined]
    """The 409 body. Carries the caller-verifiable evidence guard-1661
    requires — nearest id, measured similarity, threshold, existing text —
    plus the strengthen-instead instruction the Phase 6.5 protocol names."""
    from ..server import Response
    near_id = verdict["nearest_id"]
    wrapper = _INCREMENT_WRAPPER.get(store_key)
    strengthen = (
        f"bash core/scripts/{wrapper} {near_id} utilization.times_helpful"
        if wrapper else f"increment {near_id} utilization.times_helpful"
    )
    return Response.json({
        "error": "near_duplicate",
        "nearest_id": near_id,
        "similarity": verdict["similarity"],
        "refuse_threshold": verdict["refuse_threshold"],
        "existing": verdict["nearest_text"],
        "detail": (
            f"REFUSED: this record scores {verdict['similarity']:.2f} against "
            f"{near_id} (refuse threshold {verdict['refuse_threshold']}). "
            f"{near_id}.times_inferred_helpful was incremented. If this "
            f"restates {near_id}, STRENGTHEN it instead: {strengthen} — or "
            f"retire it as superseded and re-add. Genuinely distinct? Re-send "
            f"with --allow-near-dup (body field allow_near_dup:true)."
        ),
    }, status=409)


def _near_dup_side_effects(ctx, store_key: str, verdict: dict) -> None:
    """Post-lock: one gate-firings `block` row + the strengthen increment.
    Both best-effort — a telemetry or increment failure must not turn a
    clean refusal into a 500."""
    try:
        import _gate_log
        # The caller's agent and meta dir, not the daemon's own env or the module's
        # import-time META_DIR, which belong to whichever session spawned the daemon
        # (guard-2480, ).
        _gate_log.log("store-dupe-warn", "block", caller="store.append",
                      payload={"store": store_key},
                      extra={"nearest_id": verdict["nearest_id"],
                             "similarity": verdict["similarity"],
                             "threshold": verdict["refuse_threshold"]},
                      meta_dir=ctx.paths.meta,
                      agent_name=ctx.paths.agent_name or None)
    except Exception:
        pass
    try:
        increment(_IncrementCtx(ctx, {
            "store": store_key,
            "id": verdict["nearest_id"],
            "field": "utilization.times_inferred_helpful",
        }))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Designated-minter refusal ()
# ---------------------------------------------------------------------------
# A deployment can name ONE box that mints reasoning-bank and guardrail ids, in
# MIND_API_DESIGNATED_MINTER (that box's MACHINE_ID, loaded from .env.local through
# the explicit allowlist in __main__.py). Two boxes that each mint "the next number"
# clash at a cross-box merge, which renumbers the loser and leaves every citation of
# it naming a different record. A warning did not reach the writers (they believe
# they may mint), so the refusal sits HERE, the one handler every add path shares
# (the two *-add.sh wrappers, knowledge-edit-apply.py, a raw POST), above BOTH ways
# to mint: the allocator and a body that carries its own id.
#
# Fail-open on every ambiguity. The only refusal is a SET minter that differs from a
# RESOLVED box identity; unset, blank, an unresolvable identity or any exception lets
# the write proceed as it always did (an unreadable value must not become a lockout).
# The body field `override_minter` (popped in append(), never stored) lets a write
# land only where this gate would have refused, and then logs one single-gate row to
# the override-bypass ledger and one gate-firings row. The refusal text names the
# ROUTE a non-minter body has and never the override: a deny text that names its own
# bypass is read as a procedure (guard-5502, rb-9686). The flag is documented in the
# wrappers' --help and in reasoning-guardrails.md.

_MINTER_GATE_ID = "designated-minter-gate"
_MINTER_STORES = frozenset({"reasoning-bank", "guardrails"})


def _minter_verdict(store_key: str) -> Optional[Dict[str, str]]:
    """The evidence dict when this box must NOT mint into ``store_key``, else None.

    Total: never raises, and every unreadable input resolves to None."""
    try:
        if store_key not in _MINTER_STORES:
            return None
        minter = (os.environ.get("MIND_API_DESIGNATED_MINTER") or "").strip()
        if not minter:
            return None
        from _session_telemetry import _machine_id  # the one MACHINE_ID/hostname definition
        me = (_machine_id() or "").strip()
        if not me or me.lower() == "unknown" or me.lower() == minter.lower():
            return None
        return {"store": store_key, "machine_id": me, "designated_minter": minter}
    except Exception:
        return None


def _minter_refusal_response(verdict: Dict[str, str]) -> "Response":  # type: ignore[name-defined]
    """The 403 body: the machine-checkable facts (guard-1661, guard-5593) beside ONE
    line naming the route. It does not name the override (guard-5502)."""
    from ..server import Response
    return Response.json({
        "error": "designated_minter_only",
        **verdict,
        "detail": (
            f"REFUSED: {verdict['store']} ids are minted only on box "
            f"{verdict['designated_minter']}, and this box is {verdict['machine_id']}. "
            f"Hand the lesson to the minter instead: file an Encode goal that carries "
            f"the verbatim text and cites the lesson by title (a worker Body relays it "
            f"with wm-append.sh spark_capture or encoding_capture)."
        ),
    }, status=403)


def _minter_log(ctx, decision: str, verdict: Dict[str, str], **extra) -> None:
    """One gate-firings row (block | override). Best-effort: telemetry never changes the verdict."""
    try:
        import _gate_log
        _gate_log.log(_MINTER_GATE_ID, decision, caller="store.append",
                      payload={"store": verdict["store"]},
                      extra={"machine_id": verdict["machine_id"],
                             "designated_minter": verdict["designated_minter"], **extra},
                      meta_dir=ctx.paths.meta,
                      agent_name=ctx.paths.agent_name or None)
    except Exception:
        pass


def _minter_audit_override(ctx, justification: str, verdict: Dict[str, str], record_id) -> None:
    """One single-gate row in override-bypass-ledger.jsonl: its own `gate`, no
    slots_filled (the claim-sid-gate shape; core/config/conventions/gate-overrides.md).
    Best-effort, like its siblings in aspirations_write.py: a failed write prints a
    WARN and never turns a landed write into an error."""
    import hashlib
    from datetime import datetime
    record = {
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "override_token": hashlib.sha1(
            justification.encode("utf-8", errors="replace")).hexdigest()[:12],
        "justification": justification[:1000],
        "gate": _MINTER_GATE_ID,
        "agent": ctx.paths.agent_name or None,
        "session_id": (ctx.headers.get("x-mind-sid") or "").strip() or None,
        "context": {**verdict, "record_id": record_id},
    }
    try:
        locked_append_jsonl(str(ctx.paths.world / "override-bypass-ledger.jsonl"), record)
    except Exception as e:
        print(f"[daemon store.append] WARN: designated-minter ledger write failed: {e}",
              file=sys.stderr)


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def append(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/store/append?store=<key>  body: JSON record.

    Mirrors the family CLI cmd_add: script-owned stamp, prepare hook,
    dynamic + static defaults, pre-lock validate (skip_id when the key is
    auto-allocated), then INSIDE the lock allocate-or-dup-check and
    re-validate before append.
    """
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    spec, err = _spec_or_error(ctx)
    if err:
        return err
    rec, err = _parse_body(ctx)
    if err:
        return err

    # 0. Near-dup override flag (). Popped BEFORE any validate —
    # it is a transport flag, not a record field, and the unknown-field gate
    # would otherwise 400 on it. Never stored.
    allow_near_dup = bool(rec.pop("allow_near_dup", False))

    # 0b. Designated-minter refusal (). `override_minter` is popped here,
    # before any validate, for the same reason allow_near_dup is: a transport field,
    # never stored. The refusal returns ABOVE the created stamp, the author stamp,
    # the prepare hook, the allocator and the has_key branch, and before any lock is
    # taken, so a refused write leaves the store untouched by construction.
    minter_override = rec.pop("override_minter", None)
    minter_verdict = _minter_verdict((ctx.query.get("store") or "").strip())
    minter_justification = ""
    if minter_verdict is not None:
        if isinstance(minter_override, str):
            minter_justification = minter_override.strip()
        if not minter_justification:
            _minter_log(ctx, "block", minter_verdict)
            return _minter_refusal_response(minter_verdict)

    # 1. Script-owned timestamp (overwrite unconditionally, ignore stdin).
    if spec.created_field:
        rec[spec.created_field] = spec.created_stamp()
    # 1b. Writing-agent provenance (). NEVER-OVERWRITE — a PRESENCE
    # test, not a truthiness test, so an explicit caller value survives even
    # when it is null (the caller-wins contract _rb_inject_source_goal states).
    # Runs BEFORE prepare so a store's prepare hook stays the escape hatch that
    # can override it, and before apply_defaults, which is only-if-absent and so
    # cannot clobber what this sets. _agent_name falls back to "system" on an
    # empty header, but _require_agent_header already rejected that above, so on
    # this path the value is always a real agent name.
    if spec.author_field and spec.author_field not in rec:
        rec[spec.author_field] = _agent_name(ctx)
    # 2. Prepare hook (e.g. rb source_goal injection from team-state).
    if spec.prepare:
        spec.prepare(ctx, rec)
    # 3. Dynamic defaults (only-if-absent), then static defaults.
    for f, fn in spec.defaults_dynamic.items():
        if f not in rec:
            rec[f] = fn()
    rec = apply_defaults(rec, spec.default_fields)
    # 3b. Unconditional recompute on add: the family CLI normalize_record
    # applied defaults THEN recomputed derived fields ("never trust input"
    # for outcome_stats.accuracy / yield_rate / utilization_score) BEFORE
    # validate. Idempotent for journal (no recompute) / rb / guard (fresh
    # all-zero counters -> 0.0 == default); required for pattern-signatures.
    if spec.recompute:
        spec.recompute(rec)

    has_key = spec.id_field in rec and rec[spec.id_field] not in (None, "")

    if spec.validate is not None:
        try:
            spec.validate(ctx, rec, skip_id=not has_key)
        except (ValueError, TypeError) as e:
            # TypeError too: a list/dict where a scalar field is expected makes
            # a validator's `x not in <set>` raise "unhashable type" — that must
            # be a clean 400, never a 500 that silently drops the write (B10).
            return Response.error(400, "validation_failed", str(e))

    path = spec.path(ctx)
    try:
        # #38: the whole in-lock read-modify-write is the retry unit. On an
        # own-cloud If-Match stale-lock-break ConflictError, locked_rmw re-runs
        # _cycle, which re-reads fresh (via _read_jsonl's backend.refresh),
        # re-runs the dup-check against the peer's landed write, and re-appends.
        def _cycle():
            items = _read_jsonl(path)
            if not has_key:
                if spec.allocate is None:
                    return Response.error(
                        400, "missing_id",
                        f"record must carry '{spec.id_field}'")
                rec[spec.id_field] = spec.allocate(items)
            else:
                if _find(items, spec, rec[spec.id_field]) is not None:
                    return Response.error(
                        409, "duplicate_id",
                        f"Duplicate {spec.id_field}: {rec[spec.id_field]}")
            # Re-validate with the final key present (journal.py cmd_add
            # validates twice — once pre-lock, once in the _build closure).
            if spec.validate is not None:
                try:
                    spec.validate(ctx, rec, skip_id=False)
                except (ValueError, TypeError) as e:  # B10: TypeError -> 400, not 500
                    return Response.error(400, "validation_failed", str(e))
            # Near-dup refusal () — inside the lock so the corpus is
            # the exact fresh snapshot this append would extend; side effects
            # (telemetry + strengthen increment) fire post-lock, because the
            # increment takes this same store's lock.
            if not allow_near_dup:
                verdict = _near_dup_verdict(
                    spec, ctx.query.get("store"), rec, items)
                if verdict:
                    near_dup_refusal.update(verdict)
                    return _near_dup_refusal_response(
                        ctx.query.get("store"), verdict)
            items.append(rec)
            _commit(ctx, spec, path, items,
                    f"store-append {ctx.query.get('store')} "
                    f"{rec.get(spec.id_field)}")
            body = {"ok": True, "record": rec}
            # The key that names THIS record across a re-id (), returned beside
            # the id so the author can cite it and later assert it (set-field expect_key).
            # Absent for a store with no identity fields, so its answer is byte-identical.
            ckey = content_key(spec, rec)
            if ckey is not None:
                body["content_key"] = ckey
            return Response.json(body)
        near_dup_refusal: Dict[str, Any] = {}
        resp = file_locks.locked_rmw(path, _cycle)
        if near_dup_refusal:
            _near_dup_side_effects(
                ctx, ctx.query.get("store"), near_dup_refusal)
        if minter_justification and resp.status == 200:
            # A bypass is logged only when a write LANDED past a refusal, and after the
            # commit, so the id the row names is the persisted one (guard-1000).
            _minter_audit_override(ctx, minter_justification, minter_verdict,
                                   rec.get(spec.id_field))
            _minter_log(ctx, "override", minter_verdict,
                        record_id=rec.get(spec.id_field))
        return resp
    except OSError as e:
        return Response.error(500, "write_failed", str(e))


def replace(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/store/replace?store=<key>&id=<value>[&expect_key=<16 hex>]  body: full record.

    Mirrors the family CLI cmd_update: apply defaults, reject a body whose
    key field disagrees with the target (silent-key-mutation guard),
    validate, then locked find-by-key replace-in-place. An id that a merge
    re-id'd another record off is refused unless expect_key says which record
    it means (g-115-15964, the set-field rule of g-115-11557).
    """
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    spec, err = _spec_or_error(ctx)
    if err:
        return err
    key_raw = (ctx.query.get("id") or "").strip()
    if not key_raw:
        return Response.error(400, "missing_param",
                              "query parameter 'id' required")
    try:
        key = spec.id_coerce(key_raw)
    except (ValueError, TypeError) as e:
        return Response.error(400, "invalid_id", f"bad id '{key_raw}': {e}")

    expect_key, err = _parse_expect_key(ctx, spec)
    if err:
        return err

    rec, err = _parse_body(ctx)
    if err:
        return err
    rec = apply_defaults(rec, spec.default_fields)
    # Mirror the family CLI cmd_update: normalize_record applied defaults
    # THEN recomputed derived fields before validate.
    if spec.recompute:
        spec.recompute(rec)

    if rec.get(spec.id_field) != key:
        return Response.error(
            400, "id_mismatch",
            f"body {spec.id_field}={rec.get(spec.id_field)!r} does not "
            f"match target {key!r}")

    if spec.validate is not None:
        try:
            spec.validate(ctx, rec, skip_id=False)
        except (ValueError, TypeError) as e:  # B10: TypeError -> 400, not 500
            return Response.error(400, "validation_failed", str(e))

    path = spec.path(ctx)
    try:
        def _cycle():  # #38: retry unit — see append for the rationale.
            items = _read_jsonl(path)
            found = _find(items, spec, key)
            if found is None:
                return Response.error(
                    404, "not_found", f"{spec.id_field} {key} not found")
            refusal, displacers = _identity_check(
                spec, key, "a replacement record", items, found[1], expect_key)
            if refusal is not None:
                return refusal
            # Preserve the script-owned created stamp from the existing
            # record (mirrors the family CLI cmd_update:
            # rec["created"] = existing["created"]). created is immutable
            # post-add; a full replace must not let the caller reset it.
            if spec.created_field:
                rec[spec.created_field] = found[1].get(spec.created_field)
            # Same immutability for the append-time author stamp ():
            # a full replace substitutes the record wholesale, so a caller body
            # that simply omits the field would silently erase — or reassign —
            # who wrote the record. Authorship is a fact about creation, exactly
            # like `created`. Not theoretical: pattern-signatures-update.sh
            # drives this endpoint against one of the three stamped stores.
            # Membership test, not `.get()`: historical rows have no author, and
            # copying an absent key back as null would backfill the very rows
            # this change promises to leave alone. Where the existing record has
            # no author, a caller-supplied value is therefore still allowed to
            # land — deliberate, so a backfill tool remains possible.
            if spec.author_field and spec.author_field in found[1]:
                rec[spec.author_field] = found[1][spec.author_field]
            items[found[0]] = rec
            _commit(ctx, spec, path, items,
                    f"store-replace {ctx.query.get('store')} {key}")
            return Response.json(_identity_answer(rec, key, displacers, expect_key))
        return file_locks.locked_rmw(path, _cycle)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))


def merge(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/store/merge?store=<key>&id=<value>[&expect_key=<16 hex>]  body: JSON patch.

    Mirrors the family CLI cmd_merge EXACTLY, including that it does NOT
    re-validate the merged record (the family CLI deliberately skips
    validation on merge). Per-field strategy from spec.merge_lists:
    'union' (append if absent), 'append' (extend/append), else scalar
    overwrite. An id that a merge re-id'd another record off is refused unless
    expect_key says which record it means (g-115-15964).
    """
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    spec, err = _spec_or_error(ctx)
    if err:
        return err
    key_raw = (ctx.query.get("id") or "").strip()
    if not key_raw:
        return Response.error(400, "missing_param",
                              "query parameter 'id' required")
    try:
        key = spec.id_coerce(key_raw)
    except (ValueError, TypeError) as e:
        return Response.error(400, "invalid_id", f"bad id '{key_raw}': {e}")

    expect_key, err = _parse_expect_key(ctx, spec)
    if err:
        return err

    patch, err = _parse_body(ctx)
    if err:
        return err

    path = spec.path(ctx)
    try:
        def _cycle():  # #38: retry unit — see append for the rationale.
            items = _read_jsonl(path)
            found = _find(items, spec, key)
            if found is None:
                return Response.error(
                    404, "not_found", f"{spec.id_field} {key} not found")
            idx, rec = found
            refusal, displacers = _identity_check(
                spec, key, "a merge patch", items, rec, expect_key)
            if refusal is not None:
                return refusal

            for k, v in patch.items():
                strat = spec.merge_lists.get(k)
                if strat == "union":
                    existing = rec.get(k, [])
                    if not isinstance(existing, list):
                        existing = []
                    for item in (v if isinstance(v, list) else [v]):
                        if item not in existing:
                            existing.append(item)
                    rec[k] = existing
                elif strat == "append":
                    existing = rec.get(k, [])
                    if not isinstance(existing, list):
                        existing = []
                    if isinstance(v, list):
                        existing.extend(v)
                    else:
                        existing.append(v)
                    rec[k] = existing
                else:
                    rec[k] = v

            items[idx] = rec
            _commit(ctx, spec, path, items,
                    f"store-merge {ctx.query.get('store')} {key}")
            return Response.json(_identity_answer(rec, key, displacers, expect_key))
        return file_locks.locked_rmw(path, _cycle)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))


def _backend_is_local() -> bool:
    """True when this daemon writes straight to local files: one box, so nothing merges its
    store with another copy. Anything that stops the answer from being read is False, the
    refusing one."""
    try:
        return isinstance(get_backend(), LocalBackend)
    except Exception:  # noqa: BLE001 - a backend that cannot be built is not a local one
        return False


# ISO 8601 timestamp — the shape _ts_key (coordination_merge.py) and the
# amendment-stamp writers produce. The WHOLE value must be a real date, with an
# optional time (T or space), fraction and UTC offset: a real date followed by
# prose sorts above the real stamps of that date, so a prefix match is not enough.
_ISO_STAMP_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}:\d{2})(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?)?")


def _is_iso_stamp(value) -> bool:
    """True iff `value` is wholly an ISO 8601 timestamp naming a real date and time."""
    if not isinstance(value, str):
        return False
    m = _ISO_STAMP_RE.fullmatch(value)
    if m is None:
        return False
    try:
        datetime.datetime.strptime(m.group(1), "%Y-%m-%d")
        if m.group(2):
            datetime.datetime.strptime(m.group(2), "%H:%M:%S")
    except ValueError:
        return False
    return True


def _amend_stamp_value_error(value, field_name):
    """Return (code, message) when a value written to a store's amendment-stamp
    field is not an ISO 8601 timestamp, else None.

    The per-field recency tier reads these values as timestamps. A dict of
    per-field stamps must carry a real timestamp for every entry; a bare string
    must itself be a real timestamp. Prose sorts above timestamps in ASCII and
    would invert amendment order at cross-box merge. g-115-16081."""
    if isinstance(value, dict):
        for sub_field, sub_val in value.items():
            if not _is_iso_stamp(sub_val):
                return (
                    "amend_stamp_not_iso",
                    f"amendment-stamp field '{field_name}' entry '{sub_field}' is not an ISO 8601 "
                    f"timestamp (got {type(sub_val).__name__}: {sub_val!r}). The per-field recency "
                    f"tier reads these as timestamps; write a timestamp like "
                    f"'2026-12-18T10:00:00' or leave the entry absent.")
        return None
    if isinstance(value, str):
        if not _is_iso_stamp(value):
            return (
                "amend_stamp_not_iso",
                f"amendment-stamp field '{field_name}' must be an ISO 8601 timestamp "
                f"(got {value!r}). Write a timestamp like '2026-12-18T10:00:00'.")
        return None
    return (
        "amend_stamp_not_iso",
        f"amendment-stamp field '{field_name}' must be a dict of per-field timestamps or an "
        f"ISO 8601 string (got {type(value).__name__}: {value!r}).")


def set_field(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/store/set-field?store=&id=&field= with the value as the request body.

    Mirrors reasoning-bank.py rb_update_field / guard_update_field +
    pipeline_write.py update_field: locked find-by-key, self-heal legacy
    defaults, mutate single field, validate, optional recompute, write.

    The body is read first and ?value= second (g-378-18502). A value in the query
    dies HTTP 414 once the request line passes the HTTP server's 65536 bytes, so
    the wrappers send it in the body; a caller that still sends ?value= is served.
    """
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    spec, err = _spec_or_error(ctx)
    if err:
        return err

    key_raw = (ctx.query.get("id") or "").strip()
    if not key_raw:
        return Response.error(400, "missing_param",
                              "query parameter 'id' required")
    try:
        key = spec.id_coerce(key_raw)
    except (ValueError, TypeError) as e:
        return Response.error(400, "invalid_id", f"bad id '{key_raw}': {e}")

    field_name = (ctx.query.get("field") or "").strip()
    if not field_name:
        return Response.error(400, "missing_param",
                              "query parameter 'field' required")

    value_str = ctx.body.decode("utf-8") if ctx.body else ctx.query.get("value")
    if value_str is None:
        return Response.error(400, "missing_param",
                              "send the value as the request body (or query parameter 'value')")
    value = _parse_value(value_str)

    # Identity assertion (): see _parse_expect_key; compared in the lock below.
    expect_key, err = _parse_expect_key(ctx, spec)
    if err:
        return err

    # Erase mode ( u3b): the one write that may change an immutable field. A member's
    # forget blanks a guardrail's rule with it once the undo window is over. Refused before the
    # store is read unless the field is erasable here and this backend is a single box's: a rule
    # edited in place forks the record at a cross-box merge (rb-5511), and only one box has none.
    erase = (ctx.query.get("erase") or "").strip() == "1"
    if erase:
        if field_name not in spec.erasable_fields:
            return Response.error(
                400, "not_erasable",
                f"'{field_name}' has no erase mode on this store.")
        if not _backend_is_local():
            return Response.error(
                409, "erase_not_local",
                "This field is erased only where no other copy of the store can be merged with it: "
                "one box on the local backend. This daemon's backend is not that.")
    # Immutable fields (e.g. "created" for rb/guard).
    elif (field_name in spec.immutable_fields
            or field_name.split(".")[0] in spec.immutable_fields):
        return Response.error(
            400, "immutable_field",
            f"'{field_name}' is script-stamped at add time and cannot be updated.")

    # Reject dotted field names (Option A — matches reasoning-bank.py).
    if "." in field_name:
        return Response.error(
            400, "dotted_field_rejected",
            f"Dotted field name '{field_name}' is not supported. "
            f"Write flat top-level keys only.")

    path = spec.path(ctx)
    try:
        def _cycle():  # #38: retry unit — see append for the rationale.
            items = _read_jsonl(path)
            found = _find(items, spec, key)
            if found is None:
                return Response.error(
                    404, "not_found", f"{spec.id_field} {key} not found")
            idx, rec = found
            refusal, displacers = _identity_check(spec, key, field_name, items, rec, expect_key)
            if refusal is not None:
                return refusal
            rec = apply_defaults(rec, spec.default_fields)
            if erase and rec.get("status") != "retired":
                # Read inside the lock: a record un-retired since the sweep looked is shown again.
                return Response.error(
                    409, "erase_not_retired",
                    f"{spec.id_field} {key} is not retired, so it is not erased.")
            # Amendment-stamp field values must be ISO 8601 timestamps. The
            # per-field recency tier (coordination_merge.py _ts_key) reads them
            # as timestamps: a prose value ("supersession note: ...") sorts
            # ABOVE real timestamps (letters > digits in ASCII) and inverts
            # amendment order at merge time. The stamp block below never runs
            # for the stamp field itself (an explicit backfill stays
            # authoritative), which is exactly how prose got in — refuse it at
            # the boundary instead. .
            if field_name == spec.amend_stamp_field:
                bad = _amend_stamp_value_error(value, spec.amend_stamp_field)
                if bad is not None:
                    return Response.error(400, bad[0], bad[1])
            rec[field_name] = value
            # Amendment recency stamp ( / guard-1703, redesigned
            # per-field by ). Cross-box merge resolves content fields
            # with a byte-order tiebreak that has no relation to which text is
            # newer, so an in-place amendment can be reverted by the older copy it
            # extends. This stamp is the explicit ordering key
            # _merge_guard_record needs; without a writer it would be a reader
            # with no writer (rb-5493).
            #
            # PER-FIELD, keyed by the field being written — NOT a record-level
            # scalar. The merge handler resolves field by field, so a record-level
            # stamp would order EVERY content field by whichever box wrote last,
            # deterministically discarding a concurrent amendment to a different
            # field of the same record. guard-1153 states the correct shape: LWW
            # on a timestamp written BY THE SAME MUTATION that writes the field.
            # Writing only `field_name`'s key is what makes that true here.
            #
            # Inside locked_rmw, so the stamp is atomic with the field it dates —
            # a separate write could not be. Skipped when the caller is setting
            # the stamp field itself (an explicit backfill/correction stays
            # authoritative rather than being overwritten by now()).
            if spec.amend_stamp_field and field_name != spec.amend_stamp_field:
                stamps = rec.get(spec.amend_stamp_field)
                if not isinstance(stamps, dict):
                    # Absent, or a legacy record-level scalar left by the
                    #  shape. Start a fresh map rather than mutating a
                    # non-dict; the old scalar stays on the record and is read as
                    # a per-field floor by the merge's migration path.
                    stamps = {}
                stamps[field_name] = _stamp_now()
                rec[spec.amend_stamp_field] = stamps
            if spec.validate is not None:
                try:
                    spec.validate(ctx, rec)
                except (ValueError, TypeError) as e:  # B10: TypeError -> 400, not 500
                    return Response.error(400, "validation_failed", str(e))
            if field_name in spec.recompute_on_fields and spec.recompute:
                spec.recompute(rec)
            items[idx] = rec
            _commit(ctx, spec, path, items,
                    f"store-set-field {ctx.query.get('store')} {key} {field_name}")
            return Response.json(_identity_answer(rec, key, displacers, expect_key))
        return file_locks.locked_rmw(path, _cycle)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))


def increment(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/store/increment?store=&id=&field=[&expect_key=<16 hex>]

    Mirrors reasoning-bank.py rb_increment / guard_increment: atomic
    counter increment + utilization_score recompute. An id that a merge re-id'd
    another record off is refused unless expect_key says which record it means
    (g-115-15964); the counter spool lane below is the one path that cannot check.
    """
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    spec, err = _spec_or_error(ctx)
    if err:
        return err

    key_raw = (ctx.query.get("id") or "").strip()
    if not key_raw:
        return Response.error(400, "missing_param",
                              "query parameter 'id' required")
    try:
        key = spec.id_coerce(key_raw)
    except (ValueError, TypeError) as e:
        return Response.error(400, "invalid_id", f"bad id '{key_raw}': {e}")

    field_name = (ctx.query.get("field") or "").strip()
    if not field_name:
        return Response.error(400, "missing_param",
                              "query parameter 'field' required")

    if not field_name.startswith(spec.increment_prefix):
        return Response.error(
            400, "invalid_field",
            f"Increment only supports {spec.increment_prefix}* fields, "
            f"got: {field_name}")

    counter = field_name.split(".", 1)[1] if "." in field_name else field_name
    if counter not in spec.increment_counters:
        return Response.error(
            400, "invalid_counter",
            f"Invalid counter: {counter} (expected one of: "
            f"{sorted(spec.increment_counters)})")

    parent_key = field_name.split(".", 1)[0]

    expect_key, err = _parse_expect_key(ctx, spec)
    if err:
        return err

    # --- counter spool lane (). DEFAULT-OFF. -----------------------
    # When this box has been cleared for the cutover, a counter increment
    # appends one line to a machine-local spool instead of read-modify-writing
    # the CONTENT store. That RMW is the whole cost being removed: a 20.46MB /
    # 9.37MB whole-object GET+PUT to change one integer, ~51 GB/day across the
    # two stores at ~93-94% of all writes to them ().
    #
    # DELIBERATELY BEFORE `spec.path(ctx)` AND ANY READ. Reading the store to
    # validate the id would re-introduce the whole-object GET half of the cost,
    # so the spool path does not read at all — which means it cannot 404 on an
    # unknown id the way the legacy path does. That is accepted rather than
    # patched, because the alternative is worse in the direction that matters:
    # an orphan sidecar entry is INERT (utilization_of only ever looks up ids of
    # records that exist, so nothing reads it), whereas having the flusher drop
    # ids it cannot find in the content store would silently discard every
    # first-touch increment during any transient backend read failure. Dead
    # weight beats silent loss.
    #
    # Scoped to the two stores the sidecar seam covers; every other store with
    # an increment_prefix keeps the legacy path untouched.
    # An ASSERTED increment (expect_key, ) never takes this lane: the key can only be
    # compared against the record the id holds NOW, and that read is the cost this lane removes.
    # An unasserted increment is still spooled unchecked, so on a box with the lane on the
    # displaced-id refusal protects the callers that assert, and no others.
    if parent_key == "utilization" and expect_key is None:
        try:
            import _utilization_store as _us
            store_name = (ctx.query.get("store") or "").strip()
            if _us.spooled_enabled() and store_name in _us.KINDS:
                if _us.record_increment(store_name, key, counter,
                                        world_dir=ctx.paths.world):
                    return Response.json({
                        "ok": True,
                        "spooled": True,
                        "record": {spec.id_field: key},
                    })
                # record_increment returns False rather than raising, so a
                # failed spool append falls through to the legacy RMW below and
                # the increment is preserved. Never let the cheap path lose a
                # counter to save a write.
        except Exception:
            pass    # any import/resolution fault -> legacy path, never a 500

    path = spec.path(ctx)
    try:
        # #38: increment is the classic lost-update — a counter += 1 read against
        # a stale value silently drops a peer's concurrent increment. On a
        # ConflictError, _cycle re-reads the peer's landed value and increments
        # on TOP of it, so the count is preserved across the stale-lock-break race.
        def _cycle():
            items = _read_jsonl(path)
            found = _find(items, spec, key)
            if found is None:
                return Response.error(
                    404, "not_found", f"{spec.id_field} {key} not found")
            idx, rec = found
            refusal, displacers = _identity_check(
                spec, key, f"an increment of {field_name}", items, rec, expect_key)
            if refusal is not None:
                return refusal
            rec = apply_defaults(rec, spec.default_fields)
            rec[parent_key][counter] = rec[parent_key].get(counter, 0) + 1  # an optional counter starts absent
            if spec.recompute:
                spec.recompute(rec)
            items[idx] = rec
            _commit(ctx, spec, path, items,
                    f"store-increment {ctx.query.get('store')} {key} {field_name}")
            return Response.json(_identity_answer(rec, key, displacers, expect_key))
        return file_locks.locked_rmw(path, _cycle)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------

def register(routes) -> None:
    routes[("POST", "/v1/store/append")] = append
    routes[("POST", "/v1/store/replace")] = replace
    routes[("POST", "/v1/store/merge")] = merge
    routes[("POST", "/v1/store/set-field")] = set_field
    routes[("POST", "/v1/store/increment")] = increment
