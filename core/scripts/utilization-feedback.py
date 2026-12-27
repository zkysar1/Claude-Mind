#!/usr/bin/env python3
"""Utilization feedback engine — single-command replacement for Phase 4.26.

Reads <agent>/session/retrieval-session.json (auto-written by retrieve.py) and
applies utilization feedback to all retrieved tree nodes and supplementary items.

Usage:
    utilization-feedback.sh --goal <goal-id> --helpful "node1,node2,rb-001"
    utilization-feedback.sh --goal <goal-id> --all-helpful
    utilization-feedback.sh --goal <goal-id> --all-noise     # legacy (poisons times_noise)
    utilization-feedback.sh --goal <goal-id> --all-unknown   # LAST RESORT — phase-4-26-gate blocks it alone

The --helpful flag marks named items as helpful and everything else as noise.
The --all-helpful and --all-noise flags apply uniformly. The hook fallback
(utilization-gate.sh) uses --all-unknown — a no-op on the helpful/noise/inferred
counters that simply marks utilization_pending=false. The older --all-noise
backstop ran the times_noise counter on every retrieved item, which over many
iterations pushed nodes toward distill/prune candidacy purely from the
backstop misfiring (tree.py get_distill_candidates consumes times_noise).
--all-unknown leaves the retrieval-prioritization floor clamp (utility_weight
floor 0.5x) doing the conservative work alone, without lying about negative
signal that pushes toward retirement.

Idempotent: if utilization_pending is already false, exits with no changes.

After an explicit verdict (--helpful or --all-helpful) lands, one row goes to
agents/<agent>/retrieval-utility-features.jsonl: the manifest's query and every
retrieved item, in order, with its label (item 514, training data for a later
relevance model; nothing reads it yet). A failed log is one stderr line and
changes no output, write or exit code.
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

# Ensure stdout/stderr handle unicode on all platforms (Windows cp1252 fix)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from _paths import (
    PROJECT_ROOT, WORLD_DIR, AGENT_DIR, CORE_ROOT, META_DIR,
    retrieval_session_path,
)
from _utilization_store import load_counters, utilization_of  # type: ignore

# --- producer-side token helpers (single source of truth, ) --------
# This module CONSUMES what retrieve.py's _distinctive_tokens produces. The
# tokenizer and the structural test MUST be the same on both sides: a local
# copy would keep parsing without error while silently matching nothing the day
# either side changed — the verbatim-twin drift class. Imported lazily and
# cached so an import problem in retrieve.py cannot break this module's other
# subcommands at load time.
_PRODUCER = None


def _producer():
    global _PRODUCER
    if _PRODUCER is None:
        d = str(Path(__file__).resolve().parent)
        if d not in sys.path:
            sys.path.insert(0, d)
        import retrieve as _r
        _PRODUCER = _r
    return _PRODUCER


def _prod_token_re():
    """The producer's identifier-preserving tokenizer (`retrieve._TOKEN_RE`)."""
    return _producer()._TOKEN_RE


def _prod_is_structural():
    """The producer's rb-1729 shape test (`retrieve._is_structural_token`)."""
    return _producer()._is_structural_token
import _rt


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

TREE_PATH = WORLD_DIR / "knowledge" / "tree" / "_tree.yaml"
# Body-aware (): a worker Body's manifest is written to
# sessions/<sid>/body-retrieval-session.json, so composing the agent-wide path
# by hand made this whole module inert on a worker — `goal_mismatch` against a
# live manifest one directory away. Binding at module scope is sanctioned for a
# one-shot CLI (see _paths.body_state_path); the read AND the write-back below
# both follow this constant, so routing it here fixes both.
SESSION_PATH = retrieval_session_path(AGENT_DIR) if AGENT_DIR else None


def now_str():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------------------
# Tree node batch update (single atomic read-modify-write)
# ---------------------------------------------------------------------------

def _recompute_utility_ratio(node):
    # DO NOT INLINE. Must match tree.py _recompute_utility_ratio exactly.
    # Inferred hits count half — manual feedback keeps authoritative weight.
    rc = node.get("retrieval_count", 0)
    th = node.get("times_helpful", 0)
    tih = node.get("times_inferred_helpful", 0)
    node["utility_ratio"] = round((th + 0.5 * tih) / max(rc, 1), 4)
    # C.1 parallel field — see utilization-stats.py module docstring for the
    # canonical formula. Tree nodes don't currently track times_active / cited
    # (those are rb/guardrail-specific signals), so those terms degrade to 0.
    ta = node.get("times_active", 0)
    tc = node.get("times_cited", 0)
    node["utility_ratio_v2"] = round(
        (th + 0.5 * tih + 0.25 * ta + 1.0 * tc) / max(rc + 1, 1), 4
    )


def _mark_legacy_backstop_noise(node):
    """Phase 1d migration: flag nodes whose high times_noise came from the
    pre-refactor --all-noise backstop loop. The flag is descriptive — cleared
    on the first real helpful/inferred_helpful event. No formula dampening
    applied here; it's preserved for future use (e.g., retirement gates that
    want to forgive historical backstop poisoning)."""
    tn = node.get("times_noise", 0)
    th = node.get("times_helpful", 0)
    tih = node.get("times_inferred_helpful", 0)
    if tn > 10 and th == 0 and tih == 0:
        node["legacy_backstop_noise"] = True


def _clear_legacy_backstop_noise(node):
    """Clear the flag when any real helpful signal arrives."""
    if "legacy_backstop_noise" in node:
        del node["legacy_backstop_noise"]


# : locked_modify_yaml gives up after acquire_lock's 10 s wait. Unguarded, one busy
# _tree.lock killed the run and left Phase 4.26 pending. With these waits between tries, the four
# tries outlast acquire_lock's 30 s stale break.
TREE_LOCK_RETRY_WAITS_SECONDS = (2, 4, 8)


def update_tree_nodes(helpful_keys, noise_keys, inferred_helpful_keys=None):
    """Increment times_helpful/times_noise/times_inferred_helpful and recompute
    utility_ratio atomically. `inferred_helpful_keys` carries --infer hits, which
    increment the half-weight counter instead of the authoritative one.

    guard-366: the read->mutate->write runs through _fileops.locked_modify_yaml,
    which holds the lock across the ENTIRE cycle. This (a) closes the lost-update
    race where two agents read the same _tree.yaml baseline and the second writer
    clobbers the first, and (b) replaces the prior bare tempfile + os.replace
    write that raised PermissionError (WinError 5) under OneDrive / partner-agent
    contention (observed g-115-18 close 2026-06-29, which forced the
    --all-unknown backstop). locked_modify_yaml's CSafeDumper output matches the
    on-disk _tree.yaml format the rest of tree.py's mechanical ops write, so this
    also retires the width=200 reformat churn the old write_yaml caused on every
    successful write, and routes the mutation through the history + changelog
    path it previously bypassed.
    """
    from _fileops import locked_modify_yaml

    inferred_helpful_keys = inferred_helpful_keys or []
    if not TREE_PATH.exists():
        return 0, 0, 0
    # Nothing to apply -> skip the locked write entirely. locked_modify_yaml
    # always writes once entered, so the original "only write when a counter
    # moved" guard is preserved here by not entering on an empty key set.
    if not (helpful_keys or inferred_helpful_keys or noise_keys):
        return 0, 0, 0

    counts = {"h": 0, "n": 0, "ih": 0}
    entered = []

    def _apply(tree):
        entered.append(True)
        counts.update(h=0, n=0, ih=0)  # a conflict retry re-runs this body (guard-1965)
        nodes = tree.get("nodes", {})
        for key in helpful_keys:
            if key in nodes:
                node = nodes[key]
                node["times_helpful"] = node.get("times_helpful", 0) + 1
                _clear_legacy_backstop_noise(node)
                _recompute_utility_ratio(node)
                counts["h"] += 1
        for key in inferred_helpful_keys:
            if key in nodes:
                node = nodes[key]
                node["times_inferred_helpful"] = node.get("times_inferred_helpful", 0) + 1
                _clear_legacy_backstop_noise(node)
                _recompute_utility_ratio(node)
                counts["ih"] += 1
        for key in noise_keys:
            if key in nodes:
                node = nodes[key]
                node["times_noise"] = node.get("times_noise", 0) + 1
                _mark_legacy_backstop_noise(node)
                _recompute_utility_ratio(node)
                counts["n"] += 1
        return tree

    for wait in TREE_LOCK_RETRY_WAITS_SECONDS + (None,):
        try:
            locked_modify_yaml(TREE_PATH, _apply)
            break
        except TimeoutError as exc:
            # Retry only while _apply has not run: after it, the write may have landed and a
            # second pass would count twice (guard-7050).
            if wait is None or entered:
                raise
            print(f"[utilization-feedback] _tree.lock busy, retrying in {wait}s: {exc}",
                  file=sys.stderr)
            time.sleep(wait)
    return counts["h"], counts["n"], counts["ih"]


# ---------------------------------------------------------------------------
# Supplementary item feedback (reasoning bank + guardrails + experiences)
# ---------------------------------------------------------------------------

# Experience records do NOT share the rb/guardrail counter shape, which is why
# they need their own writer rather than another `store` string below ():
#   - counters nest under `retrieval_stats`, not `utilization`
#   - the helpful counter is `times_useful`, not `times_helpful`
#   - there is no `times_active` / `auto_flagged_for_review` equivalent
# So /v1/store/increment cannot reach them: it takes a dotted `utilization.*`
# path against a store registered with the rb/guardrail schema.
#
# The legacy daemon write shape (whole-object `field=retrieval_stats`) was the
# one that MEASURABLY works (probed 2026-08-11, echo, on a live record):
#   DOTTED  `field=retrieval_stats.times_useful` -> {"error":"dotted_field_rejected"}
#   WHOLE   `field=retrieval_stats value=<json blob>` -> accepted, AND the
#           server-side recompute fires (times_useful 0->1 took utility_ratio
#           0.0->1.0, matching times_useful/max(retrieval_count,1)).
# guard-2645 documents the inverse — that the whole-object form SKIPS the
# recompute — which was true before  landed and is now stale.
#  replaced that daemon round-trip with a client-side in-lock
# increment (see _increment_experience_stat_fallback): the recompute now runs
# in `_experience_stats_spool.apply_to_record`, so the daemon write-shape
# constraint no longer binds this writer. If you ever re-route it through the
# daemon, the measurement above still applies — do not "restore" the dotted
# form.
#
# DELIBERATE OMISSION — `times_inferred_unknown`: increment_supplementary is
# called with it (C.3 loop) for every unclassified supplementary item, but it
# has NO experience-side mapping here, so for experiences the bump is silently
# dropped. That is correct, not an accident: the counter's only consumer is
# set_supplementary_field flipping auto_flagged_for_review, which also returns
# silently for experiences — both halves of the C.3 loop are absent, and
# adding the counter alone would be a write with no reader (guard-1176). What
# it costs is documented, not fixed: an experience retrieved and never judged
# accumulates NOTHING, so times_useful=0 on an unjudged record is
# indistinguishable from times_useful=0 on one judged useless — and the
# DELETING archive sweep guard cannot separate them either. test_unmapped_
# counters_are_absent pins the absence so the choice is deliberate on paper,
# not merely true in code.
EXPERIENCE_STAT_FOR_FIELD = {
    # rb/guardrail counter -> experience retrieval_stats counter
    "times_helpful": "times_useful",
    "times_noise": "times_noise",
    # Inferred hits get their OWN key rather than folding into times_useful.
    # utility_ratio is derived from times_useful alone, and both live consumers
    # (the encoding-weight adaptation's high/low buckets, and the archive
    # sweep's rc>=5 AND ur>=0.5 never-archive guard) read that ratio as
    # evidence a human-equivalent judgement marked the record useful. Folding
    # heuristic --infer hits in would make the ratio mean something weaker
    # without any consumer being told, which is exactly the vacuous-signal trap
    # this goal's own caution names (rb-7404). Probed 2026-08-11: an extra key
    # inside retrieval_stats round-trips intact and leaves utility_ratio
    # untouched, so the separation costs nothing.
    "times_inferred_helpful": "times_inferred_useful",
}


EXP_PATH = AGENT_DIR / "experience.jsonl" if AGENT_DIR else None


def _increment_experience_stat(item_id, field):
    """Spool one `retrieval_stats` counter delta for an experience record.

    g-358-216: the daemon read-modify-write below rewrote the whole experience
    store once per item per counter, which is the 1-second PUT burst measured on
    every agent. The delta now goes to the machine-local spool and main() drains
    it once per pass, at most once per interval (_experience_stats_spool).
    Unmapped counters still write nothing; a record without a
    `retrieval_stats` block is still skipped, now at drain time. A failed spool
    append falls back to the in-lock direct increment, so no counter is lost.
    """
    stat = EXPERIENCE_STAT_FOR_FIELD.get(field)
    if stat is None:
        return  # counter has no experience-side equivalent; nothing to write
    try:
        import _experience_stats_spool as _es
        if _es.record(EXP_PATH, item_id, stat):
            return
    except Exception:
        pass
    _increment_experience_stat_fallback(item_id, field)


def _flush_experience_spool():
    """Drain this pass's spooled experience deltas (rate-limited, never raises)."""
    if EXP_PATH is None:
        return
    try:
        import _experience_stats_spool as _es
        result = _es.flush(EXP_PATH)
    except Exception as e:
        print(f"[utilization-feedback] Warning: experience spool flush failed: "
              f"{e}", file=sys.stderr)
        return
    if result.get("status") == "flushed" and result.get("records"):
        print(f"[utilization-feedback] experience counters: "
              f"{result['increments']} increment(s) folded into "
              f"{result['records']} record(s) in one write", file=sys.stderr)


def _increment_experience_stat_fallback(item_id, field):
    """Increment one `retrieval_stats` counter directly in the store.

    The fallback for a failed spool append (g-115-5859). Before this goal it
    was a daemon round-trip — GET /v1/experience/read, mutate in the client,
    POST /v1/experience/update-field with the whole object — and that GET is
    what made it non-atomic: the read runs unlocked, while both the daemon
    write (file_locks.locked_rmw) and the spool fold (locked_modify_jsonl)
    hold the store lock. A fold landing between the GET and the POST overwrote
    the stale baseline — the clobber of retrieval_count the goal names. The
    write was already serialized; the baseline was not.

    The fix takes the fold's own path instead of hardening the daemon RMW
    (the remedy g-358-216's coordination note suggested, measured sound on
    2026-10-14): ONE locked_modify_jsonl, with the read INSIDE that lock, so a
    concurrent fold either finishes before our read or blocks until after our
    write — no clobber, by the locked RMW's own race semantics. The increment
    reuses _experience_stats_spool.apply_to_record, the same pure applicator
    the fold uses, so the fallback and the fold cannot drift apart on counter
    arithmetic or the utility_ratio recompute.

    Same contracts as the old writer, all preserved:
      * a record with no `retrieval_stats` block is skipped, not synthesised
        (manufacturing a block invents a denominator no retrieval produced);
      * a record absent from the live store is skipped the same way (the
        spool fold reports such ids as `missing`);
      * fail-soft in the same direction as its siblings — any error prints to
        stderr and returns, never breaking the feedback flow. Silence is the
        one behaviour to avoid: `times_inferred_helpful` once dropped on the
        floor for two sessions precisely because a write failure was swallowed.
    """
    stat = EXPERIENCE_STAT_FOR_FIELD.get(field)
    if stat is None:
        return  # counter has no experience-side equivalent; nothing to write
    if not EXP_PATH or not EXP_PATH.exists():
        return  # no live store to increment; never create one for a bump
    try:
        import _experience_stats_spool as _es
        from _fileops import locked_modify_jsonl

        def _modifier(items):
            rec = next((r for r in items
                        if isinstance(r, dict) and r.get("id") == item_id),
                       None)
            if rec is None:
                print(f"[utilization-feedback] Skipped {item_id}: not in the "
                      f"live experience store", file=sys.stderr)
                raise _es._NothingToWrite()
            if not _es.apply_to_record(rec, {stat: 1}):
                # No retrieval_stats block: apply_to_record declines a
                # feedback-only delta rather than manufacture a denominator.
                print(f"[utilization-feedback] Skipped {item_id}: no "
                      f"retrieval_stats block on the record", file=sys.stderr)
                raise _es._NothingToWrite()
            return items

        try:
            locked_modify_jsonl(EXP_PATH, _modifier)
        except _es._NothingToWrite:
            pass  # skip is the outcome, not an error
    except Exception as e:
        print(f"[utilization-feedback] Warning: increment failed for {item_id}: {e}",
              file=sys.stderr)


# : the tally of this close's reasoning-bank and guardrail increments that did not land
# the first time, and of the displaced ids that landed after the one asserted retry. : the
# auto_flagged_for_review writes of the same close are tallied beside them, as the "flag" group.
# report_increment_outcomes() prints it as ONE stderr line per close instead of one line per id.
def _new_increment_outcomes():
    return {group: {"attempted": 0, "retried_landed": 0, "not_landed": {}, "examples": {}}
            for group in ("increment", "flag")}


_INCREMENT_OUTCOMES = _new_increment_outcomes()

# The content key of the record that HOLDS an id, as the daemon words it in a
# displaced_id_unasserted refusal (mind_api store.py _identity_refusal:
# "... it holds <id> (key <16 hex>, created <ts>), and a ..."). Pinned against the real daemon by
# mind_api/tests/test_utilization_feedback_displaced_daemon.py.
_HOLDER_KEY_RE = re.compile(r"\bit holds \S+ \(key ([0-9a-f]{16}),")


def _daemon_refusal(exc):
    """(error code, detail) from an RtError's JSON body, or (None, "") when the body is not the
    daemon's {"error": code, "detail": text} shape."""
    try:
        body = json.loads(exc.body or "")
    except (TypeError, ValueError):
        return None, ""
    if not isinstance(body, dict):
        return None, ""
    code, detail = body.get("error"), body.get("detail")
    return (code if isinstance(code, str) else None,
            detail if isinstance(detail, str) else "")


def _holder_key_of_refusal(exc):
    """The content key of the record that HOLDS the id, read from the daemon's own refusal; None
    unless exc is a 409 displaced_id_unasserted that names it."""
    if not isinstance(exc, _rt.RtError) or exc.status != 409:
        return None
    code, detail = _daemon_refusal(exc)
    found = _HOLDER_KEY_RE.search(detail) if code == "displaced_id_unasserted" else None
    return found.group(1) if found else None


def _failure_kind(exc):
    """What to call a failed increment in the tally: the daemon's error code, else http_<status>,
    unreachable, or the exception's type."""
    if isinstance(exc, _rt.RtError):
        return (_daemon_refusal(exc)[0]
                or ("http_%s" % exc.status if exc.status else "unreachable"))
    return type(exc).__name__


def _count_not_landed(group, kind, item_id, path):
    tally = _INCREMENT_OUTCOMES[group]
    tally["not_landed"][kind] = tally["not_landed"].get(kind, 0) + 1
    tally["examples"].setdefault(kind, f"{item_id} {path}")


def _write_answering_displaced_id(group, item_id, path, write):
    """Make one daemon write by id and tally how it went under group. write(expect_key=None) makes
    the call; path names what it writes, for the tally's example.

    DISPLACED IDS (g-306-747, g-306-784): when the daemon refuses the plain call as
    displaced_id_unasserted (the id names more than one record since a cross-box merge re-id'd
    another record off it), the refusal names the record that HOLDS the id and its content key.
    This caller's ids come from a retrieval that read the store, so the holder is the record meant,
    and the call is repeated ONCE with expect_key=<that key>. The answer must echo that the compare
    ran (guard-5505): a daemon that ignores the key answers 200 whether or not it compared."""
    _INCREMENT_OUTCOMES[group]["attempted"] += 1
    try:
        write()
        return
    except Exception as e:
        refused = e
    holder_key = _holder_key_of_refusal(refused)
    if holder_key is None:
        _count_not_landed(group, _failure_kind(refused), item_id, path)
        return
    try:
        answer = write(expect_key=holder_key)
    except Exception as e:
        _count_not_landed(group, _failure_kind(e), item_id, path)
        return
    echo = answer.get("precondition") if isinstance(answer, dict) else None
    if (isinstance(echo, dict) and echo.get("checked") is True
            and echo.get("expect_key") == holder_key):
        _INCREMENT_OUTCOMES[group]["retried_landed"] += 1
    else:
        _count_not_landed(group, "unconfirmed", item_id, path)


def report_increment_outcomes():
    """Print the close's write tally as ONE stderr line, then clear it. Silent when every
    write landed the first time, which is the ordinary close."""
    global _INCREMENT_OUTCOMES
    outcomes, _INCREMENT_OUTCOMES = _INCREMENT_OUTCOMES, _new_increment_outcomes()
    parts = []
    for group, writes, landed in (("increment", "increment(s)", "landed"),
                                  ("flag", "review-flag write(s)", "flagged")):
        tally = outcomes[group]
        not_landed = sum(tally["not_landed"].values())
        if not_landed:
            kinds = ", ".join(f"{kind} {n} (e.g. {tally['examples'][kind]})"
                              for kind, n in sorted(tally["not_landed"].items()))
            parts.append(f"{not_landed} of {tally['attempted']} {writes} did not land: {kinds}")
        if tally["retried_landed"]:
            parts.append(f"{tally['retried_landed']} displaced id(s) {landed} "
                         "after one asserted retry")
    if parts:
        print("[utilization-feedback] " + "; ".join(parts), file=sys.stderr)


def increment_supplementary(item_id, item_type, field):
    """Increment a utilization counter via the daemon store endpoint.

    DAEMON-ONLY (2026-05-15, H2 Wave 2): reasoning-bank.py's rb/guard
    `increment` CLI subcommand was removed; this calls POST
    /v1/store/increment through _rt.py (the canonical Python->daemon
    client — a Python child cannot reach the daemon-aware .sh wrapper on
    Windows, rb-225/rb-247). Fail-soft: a daemon error is tallied, then logged
    to stderr once per close by report_increment_outcomes (visible signal —
    same reason the old path treated non-zero rc as visible: silent swallow is
    how `times_inferred_helpful` dropped on the floor for two sessions) but
    does not break the feedback flow.

    DISPLACED IDS (g-306-747): a displaced_id_unasserted refusal is answered once with the
    holder's key, by _write_answering_displaced_id. Never asserted first (guard-7991): an asserted
    call leaves the counter spool lane and writes an embedded counter block that no reader
    consults, and on a spool box the plain call is spooled and never refused, so the retry is
    never reached there.
    """
    if item_type == "reasoning_bank":
        store = "reasoning-bank"
    elif item_type == "guardrail":
        store = "guardrails"
    elif item_type == "experience":
        # Different counter shape entirely — routed to its own writer, not to
        # /v1/store/increment. See EXPERIENCE_STAT_FOR_FIELD above.
        _increment_experience_stat(item_id, field)
        return
    else:
        return  # pattern_signatures don't have utilization increment paths

    path = f"utilization.{field}"
    _write_answering_displaced_id(
        "increment", item_id, path,
        lambda **kw: _rt.store_increment(store, item_id, path, **kw))


def set_supplementary_field(item_id, item_type, field, value):
    """Set a top-level field via the daemon store endpoint.

    Used by C.3 to flip `auto_flagged_for_review = true` once
    times_inferred_unknown crosses unknown_threshold. DAEMON-ONLY
    (2026-05-15, H2 Wave 2): reasoning-bank.py's rb/guard `update-field`
    CLI subcommand was removed; this calls POST /v1/store/set-field
    through _rt.py. Same fail-soft pattern as increment_supplementary — a
    write failure is tallied and printed once per close by report_increment_outcomes
    but doesn't break the feedback flow.

    DISPLACED IDS (g-306-784): the increment that crossed the threshold landed on the record that
    holds the id (increment_supplementary answers the refusal with the holder's key), so the flag
    must land there too: a displaced_id_unasserted refusal is answered once with the holder's key,
    by _write_answering_displaced_id.
    """
    if item_type == "reasoning_bank":
        store = "reasoning-bank"
    elif item_type == "guardrail":
        store = "guardrails"
    else:
        return
    _write_answering_displaced_id(
        "flag", item_id, field,
        lambda **kw: _rt.store_set_field(store, item_id, field, str(value), **kw))


def _load_unknown_threshold():
    """Read curation.unknown_threshold from core/config/memory-pipeline.yaml.
    Default 5 if missing or unreadable. C.3 config knob."""
    cfg_path = CORE_ROOT / "config" / "memory-pipeline.yaml"
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        threshold = (cfg.get("curation") or {}).get("unknown_threshold")
        if isinstance(threshold, int) and threshold > 0:
            return threshold
    except (OSError, yaml.YAMLError):
        pass
    return 5


def _current_inferred_unknown(item_id, item_type):
    """Read the live times_inferred_unknown counter for an item. Used to decide
    whether the auto-flag threshold has been crossed AFTER the increment.
    Returns 0 on any error (fail-soft — auto-flag is a soft assist, not gating).
    """
    if WORLD_DIR is None:
        return 0
    if item_type == "reasoning_bank":
        path = WORLD_DIR / "reasoning-bank.jsonl"
        _kind = "reasoning-bank"
    elif item_type == "guardrail":
        path = WORLD_DIR / "guardrails.jsonl"
        _kind = "guardrails"
    else:
        return 0
    if not Path(path).exists():
        return 0
    # Counters live in a sidecar as of ; utilization_of() prefers it and
    # falls through to the embedded field, so this reads correctly either way.
    counters = load_counters(_kind, WORLD_DIR)
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("id") != item_id:
                    continue
                util = utilization_of(rec, counters) or {}
                v = util.get("times_inferred_unknown", 0)
                return int(v) if isinstance(v, int) else 0
    except OSError:
        return 0
    return 0


# ---------------------------------------------------------------------------
# Reflection-quality feedback ()
# ---------------------------------------------------------------------------
# THE WRITE THAT WAS NEVER IMPLEMENTED. aspirations-execute/SKILL.md has stated
# for a long time that "helpful items with source_reflection_id write positive
# downstream signal to meta/reflection-strategy.yaml -> reflection_quality_log".
# No script did. Measured 2026-08-09: the log was [] and
# reflection_effectiveness_by_type read total=0 on all three types, while 2,651
# non-null source_reflection_id values sat on rb/guardrail records. Two
# downstream consumers were therefore permanently inert -- /reflect Step 5.8
# consolidated an always-empty log, and Step 0.3's MR-Search depth gate
# (total >= 3) could never open.
#
# THIS IS THE FORWARD SIGNAL ONLY, AND THAT IS DELIBERATE. `source_reflection_id`
# records which reflection PRODUCED an item; the log needs whether that item was
# later HELPFUL on a downstream goal. Those are different facts and the second is
# not recoverable from the first, so there is no backfill -- the log starts empty
# and accumulates from here.
#
# `helpful` is always True on this path: only the supp_helpful loop calls it.
# The field is written explicitly rather than implied so a future inferred- or
# noise-signal lane can join the same log without changing its shape.
_REFLECTION_QUALITY_LOG_CAP = 500


def _source_reflection_id(item_id, item_type):
    """Read an item's source_reflection_id, or None. Fail-soft by contract --
    this feeds a soft meta-learning signal, never a gate, so any read problem
    degrades to "no signal" rather than breaking the feedback flow."""
    if WORLD_DIR is None:
        return None
    if item_type == "reasoning_bank":
        path = WORLD_DIR / "reasoning-bank.jsonl"
    elif item_type == "guardrail":
        path = WORLD_DIR / "guardrails.jsonl"
    else:
        return None
    if not Path(path).exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("id") != item_id:
                    continue
                rid = rec.get("source_reflection_id")
                return rid if isinstance(rid, str) and rid.strip() else None
    except OSError:
        return None
    return None


def log_reflection_quality(entries):
    """Append {reflection_id, downstream_goal, helpful} rows to
    meta/reflection-strategy.yaml -> reflection_quality_log.

    ONE locked cycle for the whole batch, not one per item: the caller holds a
    list of helpful items from a single goal, and a per-item write would take
    the lock N times to record N facts about one event.

    `reflection-strategy.yaml` is a FENCE-ONLY store (no merge handler below the
    write -- verified via coordination_merge.merge_handler_for), so the
    read-modify-write must happen INSIDE the lock or a concurrent writer's
    entries are silently clobbered. locked_modify_yaml reads inside the lock it
    guards the write with, which is exactly that property; do not replace it
    with a read-then-write pair.

    Returns the number of entries appended. Fail-soft: never raises.
    """
    if not entries or META_DIR is None:
        return 0
    strategy_path = Path(META_DIR) / "reflection-strategy.yaml"
    if not strategy_path.exists():
        return 0

    def _mut(data):
        if not isinstance(data, dict):
            data = {}
        log = data.get("reflection_quality_log")
        if not isinstance(log, list):
            log = []
        log.extend(entries)
        if len(log) > _REFLECTION_QUALITY_LOG_CAP:
            log = log[-_REFLECTION_QUALITY_LOG_CAP:]
        data["reflection_quality_log"] = log
        return data

    try:
        from _fileops import locked_modify_yaml
        locked_modify_yaml(strategy_path, _mut)
        return len(entries)
    except Exception as e:
        print(f"[utilization-feedback] reflection_quality_log append failed: {e}",
              file=sys.stderr)
        return 0


# ---------------------------------------------------------------------------
# --infer mode: heuristic helpful/noise classification (Phase 1 curation plan)
# ---------------------------------------------------------------------------

def _fetch_diary_text(goal_id):
    """Read execution diary entries for a goal, directly from the JSONL file.

    Reads <agent>/session/execution-diary.jsonl (same path execution-diary.py uses)
    and concatenates `content` fields from entries whose goal_id matches. Reading
    the file directly avoids a subprocess → bash → python3 chain that's fragile
    across WSL/MSYS/Windows-py environments. Returns empty string on any failure.
    """
    if not goal_id or not AGENT_DIR:
        return ""
    diary_path = AGENT_DIR / "session" / "execution-diary.jsonl"
    if not diary_path.exists():
        return ""
    parts = []
    try:
        # errors="replace": one line cut mid-codepoint must not abort the read — it
        # falls to the JSONDecodeError skip below (; the contract above is
        # "empty string on any failure", and UnicodeDecodeError is not an OSError).
        with open(diary_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("goal_id") != goal_id:
                    continue
                txt = rec.get("content", "")
                if txt:
                    parts.append(str(txt))
    except OSError:
        return ""
    return "\n".join(parts)


def _fetch_goal_text(goal_id):
    """Read the goal's title + description + verification criteria from
    aspirations stores (world + agent).

    The goal definition is much denser in domain-content prose than the
    execution diary, which largely logs structural phase transitions like
    "phase_start phase-2-select" (~26 chars). Diagnostic 2026-04-23 found
    that classifying retrieved items against diary-only tokens produced
    zero-overlap → "noise" for ~every item, which is why the post-g-242-06
    `--infer` path accumulated times_noise but no times_inferred_helpful.
    Including the goal's own prose gives the classifier real domain tokens
    to match retrieval distinctive_tokens against.

    Returns concatenated prose; empty string on any failure. Fail-open.
    """
    if not goal_id:
        return ""
    parts = []
    sources = []
    if WORLD_DIR:
        sources.append(WORLD_DIR / "aspirations.jsonl")
    if AGENT_DIR:
        sources.append(AGENT_DIR / "aspirations.jsonl")
    for src in sources:
        try:
            if not src.exists():
                continue
            with open(src, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        asp = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    for g in asp.get("goals", []) or []:
                        if not isinstance(g, dict):
                            continue
                        if g.get("id") != goal_id:
                            continue
                        for key in ("title", "description"):
                            val = g.get(key)
                            if isinstance(val, str) and val:
                                parts.append(val)
                        # verification.outcomes + verification.checks per
                        # goal-schemas.md — the only two canonical sub-fields.
                        v = g.get("verification")
                        if isinstance(v, dict):
                            for vk in ("outcomes", "checks"):
                                vv = v.get(vk)
                                if isinstance(vv, list):
                                    parts.extend(str(x) for x in vv if x)
                                elif isinstance(vv, str) and vv:
                                    parts.append(vv)
        except OSError:
            continue
    return " ".join(p for p in parts if p)


def _read_jsonl_simple(path):
    """Lightweight JSONL reader for the active-delta backstop.

    Avoids importing reasoning-bank.py here (would be a circular hop through
    subprocess). Returns [] on missing/unreadable; we silently fall through —
    the active-delta backstop is fail-open by design.
    """
    p = Path(path)
    if not p.exists():
        return []
    out = []
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return out


def _live_times_active_index():
    """Build {id: current times_active} for rb + guardrails. Used by the
    --infer fallback-active backstop to detect "trigger fired during goal
    execution" as inferred-helpful even when token overlap classified the
    item as unknown.

    Reads live world stores once per call. Fail-open on missing files.
    """
    idx = {}
    if WORLD_DIR is None:
        return idx
    for fname in ("reasoning-bank.jsonl", "guardrails.jsonl"):
        # Sidecar counters (), keyed by store kind = the basename stem.
        counters = load_counters(fname[: -len(".jsonl")], WORLD_DIR)
        for rec in _read_jsonl_simple(WORLD_DIR / fname):
            iid = rec.get("id")
            if not iid:
                continue
            util = utilization_of(rec, counters) if isinstance(rec, dict) else None
            if isinstance(util, dict):
                v = util.get("times_active", 0)
                if isinstance(v, int) and not isinstance(v, bool):
                    idx[iid] = v
    return idx


def infer_feedback(session, confidence="conservative"):
    """Partition retrieved items into {helpful, noise, unknown} by token-overlap
    heuristic against goal definition + execution diary, then run the C.2
    fallback-active backstop on the unknown set.

    Backstop logic: for each item still in `unknown` after token classification,
    compare its CURRENT times_active to the times_active_at_retrieve baseline
    captured by retrieve.py. A positive delta means guardrail-check.py matched
    its trigger condition during this goal's execution — strong evidence the
    item was relevant. Such items are reclassified as inferred-helpful.

    Returns (helpful_ids, noise_ids, unknown_ids, stats_dict), or None if the
    session is too old (schema_version < 3) for its distinctive_tokens to be used.
    """
    # schema_version 3 () is the first version whose distinctive_tokens
    # keep identifier shape AND rank structural tokens ahead of prose. v2 sessions
    # are refused, NOT run through the old classifier: v2's output was MEASURED
    # (, 6 real manifests / 485 items) at helpful/population 0.922, with
    # an unrelated cake recipe scoring 0.627 against the same manifests — 68% of
    # its "helpful" verdicts were reproducible by topically-unrelated text. It was
    # never a measurement, so continuing to write counters from it during the
    # transition would knowingly inject bad data into times_inferred_helpful
    # (which carries half weight in utility_ratio). Sessions are per-goal and
    # short-lived, so the transition window is a few iterations.
    if session.get("schema_version", 1) < 3:
        return None

    goal_id = session.get("goal_id", "")
    goal_text = _fetch_goal_text(goal_id)
    diary_text = _fetch_diary_text(goal_id)

    # Combined token source: goal prose (title/description/verification) +
    # agent-authored diary. Goal prose carries the domain terms that make
    # retrieval distinctive_tokens meaningful; diary fills in when the
    # execution produced prose (debug logs, findings, etc.). Before 2026-04-23
    # this was diary-only, which failed because diary entries are mostly
    # phase-marker structural text.
    combined_text = (goal_text + "\n" + diary_text).strip()
    combined_lc = combined_text.lower()
    # Tokenize the SAME way the producer does, via the producer's own helpers —
    # a local copy of the regex would silently stop matching the day either side
    # changed (the verbatim-twin drift class this codebase keeps re-learning).
    combined_tokens = {
        t.strip("-_") for t in _prod_token_re().findall(combined_lc)}
    combined_tokens.discard("")

    min_distinctive = 2 if confidence == "conservative" else 1

    helpful = set()
    noise = set()
    unknown = set()

    is_structural = _prod_is_structural()

    def classify(entry_id, tokens):
        # Key-or-id appearance is a strong signal (agent referenced it).
        if entry_id and entry_id.lower() in combined_lc:
            return "helpful"
        # STRUCTURAL overlap only (rb-1729: token SHAPE is the discriminator,
        # not generic prose vocab). Counting any shared token made this
        # near-certain for a multi-KB goal description — a goal in category
        # `framework-architecture` marked every `*-architecture` node helpful
        # because its prose contained the word "architecture". Requiring a
        # [-_0-9]-bearing identifier drops that to zero false positives across
        # the 6-manifest corpus while every manifest still clears helpful>0.
        structural = [t for t in tokens
                      if t in combined_tokens and is_structural(t)]
        if len(structural) >= min_distinctive:
            return "helpful"
        if len(structural) == 0:
            return "noise"
        # `unknown` keeps its original meaning — SOME structural evidence but
        # below threshold (reachable only when confidence=conservative sets
        # min_distinctive=2). Do NOT route prose-only overlap here: at the
        # default min_distinctive=1 that would populate a bucket which was
        # previously unreachable, and every unknown supplementary item
        # increments times_inferred_unknown, which at unknown_threshold=5 sets
        # auto_flagged_for_review=true and force-feeds the item into the
        # curation candidate list REGARDLESS of evidence. Since virtually every
        # item shares some prose token with a multi-KB goal, that would flag
        # most of the rb/guardrail corpus within ~5 deep closes. Routing to
        # `noise` costs nothing: the C.2 backstop below discards from `noise`
        # AND `unknown`, so a genuinely-used item is still rescued by its
        # times_active delta. (Caught by the  fresh-eyes pass.)
        return "unknown"

    for entry in session.get("tree_nodes_detail", []) or []:
        key = entry.get("key")
        if not key:
            continue
        label = classify(key, entry.get("distinctive_tokens", []))
        {"helpful": helpful, "noise": noise, "unknown": unknown}[label].add(key)

    for entry in session.get("supplementary_detail", []) or []:
        iid = entry.get("id")
        if not iid:
            continue
        label = classify(iid, entry.get("distinctive_tokens", []))
        {"helpful": helpful, "noise": noise, "unknown": unknown}[label].add(iid)

    # C.2 fallback-active backstop --------------------------------------------
    # For supplementary items (rb / guardrails), check if their times_active
    # counter has incremented since retrieve time. A positive delta means
    # guardrail-check.py matched the trigger condition during this goal's
    # execution — deterministic evidence of relevance, stronger than token
    # overlap. Promote to helpful regardless of where token classification
    # placed them: noise (0 token matches), unknown (between 0 and threshold),
    # or already helpful (no-op). The trigger-fire signal overrides token
    # heuristics.
    active_promotions = 0
    supp_detail = session.get("supplementary_detail", []) or []
    if supp_detail:
        live_idx = _live_times_active_index()
        for entry in supp_detail:
            iid = entry.get("id")
            if not iid:
                continue
            baseline = entry.get("times_active_at_retrieve")
            if not isinstance(baseline, int):
                continue
            current = live_idx.get(iid)
            if not isinstance(current, int):
                continue
            if current > baseline and iid not in helpful:
                # Pull from whichever bucket currently holds it
                noise.discard(iid)
                unknown.discard(iid)
                helpful.add(iid)
                active_promotions += 1

    stats = {
        "confidence": confidence,
        "goal_text_chars": len(goal_text),
        "diary_chars": len(diary_text),
        "combined_token_count": len(combined_tokens),
        "helpful": len(helpful),
        "noise": len(noise),
        "unknown": len(unknown),
        "active_promotions": active_promotions,
    }
    return helpful, noise, unknown, stats


# ---------------------------------------------------------------------------
# Features log (item 514): training data for a later retrieval-relevance model
# ---------------------------------------------------------------------------

# agents/<agent>/: one row per explicit verdict (manual or all_helpful) whose counters and manifest write-back
# landed, with every retrieved item and its label. Nothing reads it yet.
FEATURES_NAME = "retrieval-utility-features.jsonl"
FEATURES_METHODS = ("manual", "all_helpful")  # the model's own verdict; infer, all_noise, all_unknown are not
# Caps per item (the manifest keeps 300 chars and 40 tokens): measured on a fixture of real rule text, a row is
# about 520 B an item, 15.6 KB at 30 items and 42 KB at 81 (the  mean manifest); 300/40 made 70.6 KB.
# Structural tokens come first (retrieve._distinctive_tokens), so the first ten are the identifiers.
SUMMARY_CHARS, TOKENS_MAX, CATEGORY_CHARS, CATEGORIES_MAX = 240, 10, 200, 10


def feature_row(session, method, superseded, helpful_ids):
    """The row for one verdict: the manifest's query and items in retrieval order (tree nodes, then supplementary),
    each with its label. Text is checked whole and then capped (SUMMARY_CHARS, TOKENS_MAX, CATEGORY_CHARS): a
    field holding a key-shaped token or a long hex run is withheld by name, and a cut can leave half of one."""
    import _judgment_log as jl
    tree_detail = {d.get("key"): d for d in session.get("tree_nodes_detail") or [] if isinstance(d, dict)}
    supp_detail = {(d.get("id"), d.get("type")): d for d in session.get("supplementary_detail") or []
                   if isinstance(d, dict)}
    pairs = [(k, "tree_node", tree_detail.get(k) or {}) for k in session.get("tree_nodes_loaded") or []]
    pairs += [(s.get("id"), s.get("type"), supp_detail.get((s.get("id"), s.get("type"))) or {})
              for s in session.get("supplementary_items") or []]
    items = []
    for pos, (iid, itype, d) in enumerate(pairs):
        tokens = d.get("distinctive_tokens")
        item = jl.withhold({
            "id": iid, "type": itype, "position": pos, "summary": d.get("summary"),
            "distinctive_tokens": tokens[:TOKENS_MAX] if isinstance(tokens, list) else None,
            "helpful": method == "all_helpful" or iid in helpful_ids,
        }, ("summary", "distinctive_tokens"))
        item["summary"] = jl.clip(item["summary"], SUMMARY_CHARS)
        items.append(item)
    cats = session.get("categories")
    cats = cats[:CATEGORIES_MAX] if isinstance(cats, list) else cats
    ids = {i["id"] for i in items}
    row = jl.withhold({
        "ts": now_str(), "agent": AGENT_DIR.name if AGENT_DIR else None, "goal_id": session.get("goal_id"),
        "manifest_ts": session.get("timestamp"), "schema_version": session.get("schema_version"),
        "categories": cats, "method": method, "superseded": superseded,
        "inference_stats": session.get("inference_stats") if superseded else None,
        "unmatched_helpful": len(helpful_ids - ids) if method == "manual" else 0, "items": items,
    }, ("categories",))
    cats = row["categories"]
    row["categories"] = [jl.clip(c, CATEGORY_CHARS) for c in cats] if isinstance(cats, list) \
        else jl.clip(cats, CATEGORY_CHARS)
    return row


def log_features(session, method, superseded, helpful_ids):
    """Append the verdict's row after the write-back landed. Never raises: why nothing was logged, or None."""
    if method not in FEATURES_METHODS:
        return None
    try:
        import _judgment_log as jl
        import body_manners
        if body_manners.body_present():
            return None  # a member's home: the rows never leave it, and the 30-day erase doesn't reach them
        path, why = jl.store(AGENT_DIR, FEATURES_NAME)
        if path is None:
            return why
        row = feature_row(session, method, superseded, helpful_ids)
        return jl.append(path, [row], lambda r: (r.get("goal_id"), r.get("manifest_ts")))
    except Exception as exc:  # noqa: BLE001 - fail-open: the log never changes what this script reports
        return "%s: %s" % (type(exc).__name__, str(exc)[:200])


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Apply utilization feedback from retrieval-session.json"
    )
    parser.add_argument("--goal", required=True, help="Goal ID (must match session file)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--helpful", type=str, default=None,
                       help="Comma-separated IDs of helpful items (others marked noise)")
    group.add_argument("--all-helpful", action="store_true",
                       help="Mark all items as helpful")
    group.add_argument("--all-noise", action="store_true",
                       help="Mark all items as noise (LEGACY; poisons times_noise and "
                            "phase-4-26-gate blocks a bare all_noise close — attest the "
                            "ids actually used with --helpful instead)")
    group.add_argument("--all-unknown", action="store_true",
                       help="Mark every retrieved item as unclassified — no counter "
                            "changes, just records utilization_method=all_unknown so "
                            "the retrieval-session is no longer pending. LAST RESORT: "
                            "phase-4-26-gate still blocks a bare all_unknown close, so "
                            "attest ids used with --helpful, or pass "
                            "--no-retrieval-applicable at state-update.")
    group.add_argument("--infer", action="store_true",
                       help="Heuristic inference: match distinctive_tokens against "
                            "execution diary + guardrail triggers to classify each item "
                            "as helpful / noise / unknown. Requires schema_version >= 2 "
                            "retrieval-session.json (exits 4 otherwise so a backstop can fall back).")
    parser.add_argument("--confidence", choices=("conservative", "balanced"),
                        default="conservative",
                        help="--infer distinctive-token threshold: conservative (>=2, default) "
                             "or balanced (>=1). Conservative avoids signal poisoning.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the decision without writing any counters.")
    args = parser.parse_args()

    if not SESSION_PATH or not SESSION_PATH.exists():
        print(json.dumps({"status": "no_session_file", "message": "No retrieval-session.json found"}))
        sys.exit(0)

    with open(SESSION_PATH, "r", encoding="utf-8") as f:
        session = json.load(f)

    # Validate goal ID matches (prevents stale feedback)
    if session.get("goal_id") != args.goal:
        print(json.dumps({
            "status": "goal_mismatch",
            "session_goal": session.get("goal_id"),
            "requested_goal": args.goal,
        }))
        sys.exit(0)

    # Idempotency guard — with ONE sanctioned supersede path ().
    #
    # iteration-close.sh do_state_update runs `--infer` immediately BEFORE
    # phase-4-26-gate.sh (it is the PRODUCER for the flag that gate consumes),
    # so by the time the gate refuses — "method=infer with helpful=0 ... run
    # utilization-feedback.sh manually with explicit --helpful items" — the
    # session is ALREADY closed and that instructed recovery returned
    # already_processed. The recovery was unreachable by construction, leaving
    # --no-retrieval-applicable as the only exit, which is FALSE whenever
    # retrieval genuinely helped. The gate's own escape hatch therefore
    # corrupted the signal the gate exists to protect. Observed 4x in 2 days
    # (, , , ).
    #
    # An EXPLICIT-POSITIVE verdict superseding a NON-POSITIVE one is a
    # CORRECTION, not a double-count. The three non-positive methods each
    # leave times_helpful untouched: `--infer` increments
    # times_inferred_helpful, `--all-noise` increments times_noise, and
    # `--all-unknown` increments nothing at all (true since :
    # C.3 used to bump times_inferred_unknown under all_unknown despite
    # this sentence and three other no-op statements — the contradiction
    # that goal removed; the help text, the branch comment and the digest
    # were right and the C.3 condition was wrong). So the explicit pass adds
    # signal on a counter the prior pass never wrote. Explicit-positive over
    # explicit-positive (manual / all_helpful) stays refused — THAT would be a
    # genuine double-count of times_helpful.
    #
    # all_noise/all_unknown were added to this set on 2026-07-26 ()
    # after the original infer-only fix proved too narrow: the same unreachable
    # recovery reappeared one iteration later with method=all_noise. The gate's
    # instruction ("run utilization-feedback.sh manually with explicit --helpful
    # items") is identical in both cases, so restricting the supersede to
    # `infer` left the instruction still-unfollowable — and left
    # --no-retrieval-applicable, a FALSE assertion whenever retrieval ran, as
    # the only exit. The defect is the mismatch between what the gate tells you
    # to do and what this function permits; it is not specific to `infer`.
    SUPERSEDABLE_METHODS = ("infer", "all_noise", "all_unknown")
    prior_method = session.get("utilization_method")
    is_explicit = bool(args.helpful) or args.all_helpful
    superseding_infer = False
    if not session.get("utilization_pending", False):
        if prior_method in SUPERSEDABLE_METHODS and is_explicit:
            superseding_infer = True   # fall through and record the correction
        else:
            print(json.dumps({
                "status": "already_processed",
                "completed_at": session.get("utilization_completed_at"),
                "method": prior_method,
                # Name the reachable correction so a caller that hits this
                # is not left guessing, the way the gate's instruction did.
                "hint": ("an explicit --helpful/--all-helpful call may supersede a "
                         "non-positive verdict (method in "
                         f"{list(SUPERSEDABLE_METHODS)}); nothing may supersede an "
                         "explicit-positive one"),
            }))
            sys.exit(0)

    # Determine which items are helpful vs noise (vs inferred_helpful vs unknown)
    tree_nodes = session.get("tree_nodes_loaded", [])
    supp_items = session.get("supplementary_items", [])
    all_tree_set = set(tree_nodes)
    all_supp_set = {s["id"] for s in supp_items}

    # Partitions fed to update_tree_nodes / increment_supplementary
    tree_helpful = []              # authoritative helpful (times_helpful++)
    tree_inferred_helpful = []     # --infer hits (times_inferred_helpful++)
    tree_noise = []                # marked noise (times_noise++)
    supp_helpful = []
    supp_inferred_helpful = []
    supp_noise = []
    unknown_ids = []               # skipped entirely — no counter change

    utilization_method = None
    inference_stats = None

    if args.infer:
        infer_result = infer_feedback(session, confidence=args.confidence)
        if infer_result is None:
            # Schema too old to carry distinctive_tokens; surface this so the
            # hook/caller can fall back to --all-noise.
            print(json.dumps({
                "status": "inference_disabled",
                "reason": "session schema_version < 2 (retrieval did not persist distinctive_tokens)",
                "goal_id": args.goal,
            }, indent=2))
            sys.exit(4)
        helpful_set, noise_set, unknown_set, inference_stats = infer_result
        utilization_method = "infer"
        tree_inferred_helpful = [k for k in tree_nodes if k in helpful_set]
        tree_noise = [k for k in tree_nodes if k in noise_set]
        supp_inferred_helpful = [s for s in supp_items if s["id"] in helpful_set]
        supp_noise = [s for s in supp_items if s["id"] in noise_set]
        unknown_ids = sorted(unknown_set)

    elif args.all_helpful:
        utilization_method = "all_helpful"
        tree_helpful = list(tree_nodes)
        supp_helpful = list(supp_items)
    elif args.all_noise:
        utilization_method = "all_noise"
        tree_noise = list(tree_nodes)
        supp_noise = list(supp_items)
    elif args.all_unknown:
        # No-op on counters. Items keep their existing times_helpful /
        # times_inferred_helpful / times_noise. retrieval_count was already
        # bumped at retrieve time. unknown_ids is populated for audit symmetry
        # with --infer's unknown bucket; it feeds ONLY the dry-run/result
        # report ( removed the C.3 run that used to consume it
        # under all_unknown — four statements say this mode changes nothing,
        # and memory-pipeline.yaml's unknown_threshold is defined over
        # "--infer-unknowns").
        utilization_method = "all_unknown"
        unknown_ids = sorted(list(all_tree_set | all_supp_set))
    else:  # --helpful "key1,key2"
        utilization_method = "manual"
        helpful_ids = {k.strip() for k in args.helpful.split(",") if k.strip()}
        tree_helpful = [k for k in tree_nodes if k in helpful_ids]
        tree_noise = [k for k in tree_nodes if k not in helpful_ids]
        supp_helpful = [s for s in supp_items if s["id"] in helpful_ids]
        supp_noise = [s for s in supp_items if s["id"] not in helpful_ids]

        # : an id named here that matches NOTHING in the manifest used
        # to be dropped in SILENCE, while every manifest item the caller did not
        # name was defaulted to noise (--helpful is a whole-session verdict, not
        # a per-item increment -- guard-2079). Those two behaviours compose into
        # an exact INVERSION: a caller whose informing retrieval was untracked
        # (retrieve.sh without --goal, e.g. the code-review-protocol step-4
        # consult) names the entries that genuinely carried the work and thereby
        # records 0 helpful / N noise on entries it never read. times_noise feeds
        # retirement signals, so this does not merely under-record -- it
        # ANTI-records, and silently, so nothing surfaces it.
        unmatched_ids = sorted(helpful_ids - all_tree_set - all_supp_set)
        if unmatched_ids:
            matched_count = len(tree_helpful) + len(supp_helpful)
            detail = {
                "unmatched_helpful_ids": unmatched_ids,
                "matched_count": matched_count,
                "manifest_tree_nodes": sorted(all_tree_set),
                "manifest_supplementary_ids": sorted(all_supp_set),
                "goal_id": args.goal,
            }
            if matched_count == 0:
                # ZERO of the named ids are in the manifest. That is the
                # signature of an untracked-retrieval caller. Applying the
                # noise default here would mark every manifest item noise on the
                # strength of a verdict about entries this session never
                # retrieved. Refuse instead of silently succeeding.
                #
                # Exit 5 is a NEW code, deliberately: 0 (success/no-op), 1
                # (PyYAML import failure) and 4 (inference_disabled) are already
                # load-bearing here, and reusing one would retroactively break
                # every existing diagnosis of that code (guard-4563).
                detail.update({
                    "status": "refused_no_manifest_overlap",
                    "reason": (
                        "none of the --helpful ids appear in this session's "
                        "retrieval manifest, so applying the noise default would "
                        "mark every retrieved item noise on the strength of a "
                        "verdict about entries that were never retrieved"
                    ),
                    "remedy": (
                        "if the retrieval that informed you was untracked, re-run "
                        "it with --goal (tied) and attest with --helpful; if "
                        "retrieval genuinely did not inform this goal, pass "
                        "--no-retrieval-applicable at state-update. Do NOT fall "
                        "back to --all-unknown: phase-4-26-gate blocks a bare "
                        "all_unknown close (guard-4365 / guard-7420)."
                    ),
                })
                print(json.dumps(detail, indent=2))
                sys.exit(5)
            # Some named ids matched and some did not. The matched ones are
            # honest signal, so apply them -- but never in silence. stderr keeps
            # stdout parseable for callers that json.loads() it.
            detail["status"] = "warning_partial_manifest_overlap"
            print(
                "[utilization-feedback] WARNING: "
                + json.dumps(detail, sort_keys=True),
                file=sys.stderr,
            )

    if superseding_infer:
        # The superseded pass ALREADY applied its noise verdict to these same
        # items (infer per-item, all_noise to every item; all_unknown applied
        # none), and the explicit paths above mark everything not-named as
        # noise — so re-applying here would double-count times_noise. A
        # supersede contributes ONLY the corrective helpful increments.
        #
        # KNOWN RESIDUE (): an item the superseded pass marked noise
        # that this explicit pass marks HELPFUL keeps that earlier times_noise++.
        # The correction can add times_helpful but cannot retract the earlier
        # noise increment, so such an entry reads as both. Deliberately not
        # decrementing here — a counter rollback is a separate, riskier change
        # than making honest positive signal recordable at all. The residue is
        # widest under all_noise, which marked EVERY item noise ().
        tree_noise = []
        supp_noise = []

    if args.dry_run:
        print(json.dumps({
            "status": "dry_run",
            "superseding_infer": superseding_infer,
            "utilization_method": utilization_method,
            "inference_stats": inference_stats,
            "tree_helpful": tree_helpful,
            "tree_inferred_helpful": tree_inferred_helpful,
            "tree_noise": tree_noise,
            "supp_helpful": [s["id"] for s in supp_helpful],
            "supp_inferred_helpful": [s["id"] for s in supp_inferred_helpful],
            "supp_noise": [s["id"] for s in supp_noise],
            "unknown": unknown_ids,
        }, indent=2))
        sys.exit(0)

    # Apply tree node feedback (atomic batch)
    try:
        h_count, n_count, ih_count = update_tree_nodes(
            tree_helpful, tree_noise, inferred_helpful_keys=tree_inferred_helpful
        )
    except TimeoutError as exc:
        # : the tree batch is the first write, so stopping here leaves the manifest
        # as it was, Phase 4.26 keeps refusing, and a re-run records every counter. Exit 6 is a
        # new code (guard-4563).
        print(f"[utilization-feedback] {args.goal}: the tree-counter write timed out ({exc}). "
              "No other counter was written and the retrieval manifest is unchanged: "
              "re-run this command.", file=sys.stderr)
        sys.exit(6)

    # Apply supplementary item feedback
    supp_h = 0
    supp_ih = 0
    supp_n = 0
    # : collect the reflection-quality rows as we go and write them in
    # ONE locked cycle after the loop, rather than taking the lock per item to
    # record N facts about a single goal.
    _rq_entries = []
    for item in supp_helpful:
        increment_supplementary(item["id"], item["type"], "times_helpful")
        supp_h += 1
        _rid = _source_reflection_id(item["id"], item["type"])
        if _rid:
            _rq_entries.append({
                "reflection_id": _rid,
                "downstream_goal": args.goal,
                "helpful": True,
            })
    rq_logged = log_reflection_quality(_rq_entries)
    for item in supp_inferred_helpful:
        increment_supplementary(item["id"], item["type"], "times_inferred_helpful")
        supp_ih += 1
    for item in supp_noise:
        increment_supplementary(item["id"], item["type"], "times_noise")
        supp_n += 1
    _flush_experience_spool()

    # C.3: bump times_inferred_unknown for supplementary items still in the
    # --infer unknown bucket. After bump, check if the live count crossed
    # unknown_threshold — if yes, set auto_flagged_for_review=true on the
    # record so B.1's candidate filter picks it up regardless of evidence.
    #
    # : --all-unknown was REMOVED from this condition. It used to
    # run here (the branch below it once read in ("infer", "all_unknown")),
    # contradicting four statements that say --all-unknown is a no-op on
    # counters (the --all-unknown help text, this file's comment at the
    # all_unknown branch, the correction comment above SUPERSEDABLE_METHODS,
    # and execute-protocol-digest.md Phase 4.26). The flags it raised from a
    # retrieval that informed nothing were not evidence about the entries: one
    # measured run flagged 98 guardrail/rb entries at ~6 s per per-item
    # set-field (749 s of a 777 s span) and the flag-write version churn
    # reached 13.4 GB (guardrails) + 20.1 GB (reasoning bank) of local store
    # history. memory-pipeline.yaml's curation.unknown_threshold comment says
    # "consecutive --infer-unknowns" — the infer-only reading is the designed
    # one. unknown_ids still carries every id under all_unknown for audit
    # symmetry (it only feeds the dry-run/result report now).
    supp_iu = 0
    auto_flagged = 0
    if utilization_method == "infer":
        threshold = _load_unknown_threshold()
        # Build {id: type} from supp_items so we can route per-id.
        supp_type_by_id = {s["id"]: s["type"] for s in supp_items}
        for iid in unknown_ids:
            item_type = supp_type_by_id.get(iid)
            if item_type not in ("reasoning_bank", "guardrail"):
                continue
            increment_supplementary(iid, item_type, "times_inferred_unknown")
            supp_iu += 1
            # Live read AFTER increment so we see the post-bump count. This
            # double-checks the increment landed on disk before we flag —
            # if the subprocess silently failed, current == previous, the
            # threshold check fails, and we don't flag spuriously.
            current = _current_inferred_unknown(iid, item_type)
            if current >= threshold:
                # Pass the literal lowercase "true" — parse_value() in
                # reasoning-bank.py only treats "true"/"false" (case-sensitive)
                # as bools. str(True) is "True" with a capital T which would
                # fall through and store the string "True" instead of the
                # bool. Don't change "true" here.
                set_supplementary_field(iid, item_type,
                                         "auto_flagged_for_review", "true")
                auto_flagged += 1

    # M-6 (per-module health in module-health.yaml) was retired here by : nothing read the
    # file, its grouping had collapsed to one row per tree node, and the per-node counters above are the
    # single source. Archive: agents/alpha/experience/exp--module-health-archive/.

    # : one line for this close's increments and review-flag writes that did not land (and
    # for the displaced ids that landed only after the asserted retry), not one line per id. Silent
    # when every write landed.
    report_increment_outcomes()

    # Mark as processed (atomic write) — persist method + inference stats for audit
    session["utilization_pending"] = False
    session["utilization_completed_at"] = now_str()
    session["utilization_method"] = utilization_method
    if superseding_infer:
        # Keep the correction auditable: without this the record would just
        # read "manual" and the earlier inferred verdict (whose noise
        # increments are still on the entries) would vanish from the history.
        session["superseded_method"] = "infer"
        session["superseded_at"] = session["utilization_completed_at"]
    if inference_stats is not None:
        session["inference_stats"] = inference_stats
    tmp = Path(str(SESSION_PATH) + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(session, f, ensure_ascii=False, indent=2)
    os.replace(str(tmp), str(SESSION_PATH))

    result = {
        "status": "completed",
        "goal_id": args.goal,
        "utilization_method": utilization_method,
        "tree_nodes": {"helpful": h_count, "inferred_helpful": ih_count, "noise": n_count},
        "supplementary": {"helpful": supp_h, "inferred_helpful": supp_ih,
                          "noise": supp_n, "inferred_unknown": supp_iu,
                          "auto_flagged": auto_flagged},
        "unknown": len(unknown_ids),
        # : rows appended to reflection_quality_log this call. Surfaced
        # so the signal is observable from the caller's own output -- the defect
        # being fixed was invisible for months precisely because nothing reported
        # on it either way.
        "reflection_quality_logged": rq_logged,
    }
    if inference_stats is not None:
        result["inference_stats"] = inference_stats
    print(json.dumps(result, indent=2))
    print(f"[utilization-feedback] {args.goal}: method={utilization_method} "
          f"tree(h={h_count} ih={ih_count} n={n_count}) "
          f"supp(h={supp_h} ih={supp_ih} n={supp_n} iu={supp_iu} "
          f"flagged={auto_flagged}) unknown={len(unknown_ids)}",
          file=sys.stderr)

    # Item 514: the verdict's training row, written only now that its counters and the manifest write-back
    # landed. Fail-open: a failed log is one stderr line and changes no output, write or exit code.
    problem = log_features(session, utilization_method, prior_method if superseding_infer else None,
                           helpful_ids if utilization_method == "manual" else set())
    if problem:
        print(f"[utilization-feedback] features NOT LOGGED ({problem}); the feedback above stands",
              file=sys.stderr)


if __name__ == "__main__":
    main()
