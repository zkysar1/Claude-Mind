#!/usr/bin/env python3
"""Working memory script — dedicated access layer for <agent>/session/working-memory.yaml.

The wm-*.sh store wrappers call the daemon, not this file: the live code is
mind_api/src/endpoints/wm.py (reads) and wm_write.py (writes). This file has no
`read` subcommand. It keeps the helpers other scripts import (read_wm, wm_path
and others) and the subcommands that some scripts still run directly.

Provides slot-level write/append/clear with automatic timestamp tracking via slot_meta,
mid-session pruning, and template initialization/reset.

Slot addressing:
  - Slots live under 'slots:' key: wm-read.sh active_context → data["slots"]["active_context"]
  - Top-level keys (encoding_queue, session_id, etc.) addressed directly: wm-read.sh encoding_queue
  - Dot-path subfields: wm-read.sh active_context.retrieval_manifest → navigates into slot
"""

import argparse
import json
import os
import re
import stat
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# : force utf-8 on stdin/stdout/stderr (covers Windows cp1252 fallback
# when callers bypass the _platform.sh PYTHONIOENCODING=utf-8 shim).
from _stdio import reconfigure_stdio  # noqa: E402
reconfigure_stdio()

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from _paths import AGENT_DIR, CONFIG_DIR, WORLD_DIR, SESSIONS_DIRNAME, assert_agent_dir
from _fileops import acquire_lock, release_lock
from storage_backend import replace_with_retry
import wm_temp_hygiene as _tmp_hygiene
from _yaml_load import safe_load as _yaml_safe_load

# : fail loud at import time if MIND_AGENT unset; replaces the
# opaque `None / "session"` TypeError class the next line would otherwise raise.
assert_agent_dir("wm")

def wm_path():
    """Effective working-memory path for this process (Phase 1A Mind/Body routing, ).

    BODY_WM_PATH (injected by bash-agent-inject.py when the bound session has a
    body-manifest) routes WM ops to the per-Body file. Unset -> the agent-wide
    WM at agents/<agent>/session/working-memory.yaml (today's behavior).
    Backward-compatible: with no body-manifest (one Body) the routing collapses
    to the agent-wide default. Resolved per-call (not cached at import) so the
    env the bash hook injects is always honored.
    """
    body = os.environ.get("BODY_WM_PATH", "").strip()
    if body:
        return Path(body)
    return AGENT_DIR / "session" / "working-memory.yaml"


def wm_lock_path():
    """Advisory-lock sibling of the effective WM path (per-Body aware)."""
    return wm_path().with_suffix(".lock")


CONFIG_PATH = CONFIG_DIR / "memory-pipeline.yaml"


# Backward-compat: WM_PATH / WM_LOCK_PATH were module constants for years and
# several importers reference them (compact-restore-slots, precompact-checkpoint,
# goal-selector). PEP 562 module __getattr__ keeps those names working — each
# resolves through the per-Body-aware functions above at access time, so both
# `from wm import WM_PATH` (bound after bash-agent-inject sets the env) and
# `wm.WM_PATH` honor BODY_WM_PATH.
def __getattr__(name):
    if name == "WM_PATH":
        return wm_path()
    if name == "WM_LOCK_PATH":
        return wm_lock_path()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# Cross-writer advisory lock for working-memory.yaml read-modify-write
# cycles. See  / rb-508 / . wm.py's commands and the
# direct-writer paths (e.g. tree-encoding-drift-gate.py) MUST acquire
# this lock around any sequence that reads WM, mutates state in memory,
# then writes back — without it, two writers can race and one overwrites
# the other's update with stale data, and a reader can observe a slot
# mid-rewrite (which is what the productivity-gate "Expecting value..."
# noise pointed at). The lock file is the SAME logical resource as the
# .lock used by `_fileops.locked_modify_yaml`; so wm.py-mediated writes
# and any direct writer that uses locked_modify_yaml will mutually
# exclude as long as both target the same `<file>.lock` path.
import contextlib

@contextlib.contextmanager
def wm_lock_for(path):
    """Hold the WM advisory lock for an EXPLICIT WM path.

    Sibling of wm_lock() for callers that write a WM file they resolved
    THEMSELVES rather than the per-process effective one -- body-merge.py
    (always the agent-wide reducer WM) and wm-contamination-check.py (a path
    handed in as an argument). Those must NOT lock via wm_path(), which honors
    BODY_WM_PATH: on a Body that env IS set, so wm_lock() would lock the Body's
    fork while the caller writes the agent-wide file -- a lock that reads as
    protection and excludes nothing. The reducer has no body-WM-file today so
    the two coincide there, but that is a property of the ENVIRONMENT, not of
    the code, and bash-agent-inject.py's own comment flags the coupling.

    guard-1357: lock the DERIVED .lock sibling, never the resource path itself.
    Same derivation as file_locks.locked() in the daemon -- that shared
    convention is what makes a CLI writer and a /v1/wm/* request exclude.
    """
    lock = Path(path).with_suffix(".lock")
    acquire_lock(lock, stale_seconds=10)
    try:
        yield
    finally:
        release_lock(lock)


@contextlib.contextmanager
def wm_lock():
    """Hold the WM advisory lock across a read-modify-write cycle.

    stale_seconds=10: WM RMW is sub-100ms; 30s default would block 6+ aspiration
    iterations on a crashed mid-RMW writer. 10s is still 100x cycle time.
    """
    with wm_lock_for(wm_path()):
        yield

# Top-level keys (not inside slots:)
# `capture_evictions` is a per-session tally of captures destroyed by the
# array_limits cap (written top-level by cmd_append/body-merge). Its TOP-LEVEL
# placement is deliberate and must not be "fixed" into slot_meta: slot_meta is
# reducer-wins at generalize-down, so a Body's tally there is DROPPED on merge
# (body-merge.py, "slot_meta: reducer-wins"). Membership here is the READ path —
# without it
# resolve_slot looks under slots:, misses, and returns null, which is byte-identical
# to the answer for a key that does not exist. Measured 2026-08-22 (alpha):
# on-disk {exp_capture: 2, sensory_buffer: 45} read back as null. What this counter
# detects is DATA LOSS, so an unreadable one is worse than none (learning-philosophy).
TOP_LEVEL_KEYS = {
    "encoding_queue", "session_id", "session_start",
    "goals_completed_this_session", "aspiration_touched_last",
    "last_goal_category", "capture_evictions",
}

# Session-identity fields: survive `wm reset` (which runs mid-session at
# autocompact via consolidate Step 5), cleared only by `wm clear-identity`
# (which runs post-consolidate from /stop's graceful-stop D4.5). Add a field
# here only when its semantic is "describes the current session" — not
# "holds ephemeral slot state." Wrong classification either loses data
# across autocompact (identity→slot) or leaks stale state across sessions
# (slot→identity).
SESSION_IDENTITY_FIELDS = {"session_start"}

# : TOP-LEVEL keys that must survive wm-reset but are NOT identity.
# Hand-mirrored in mind_api/src/endpoints/wm_write.py — wm-reset is DAEMON-ONLY,
# so that copy is the one that runs in production; keep them in sync (guard-2552).
#
# Deliberately SEPARATE from SESSION_IDENTITY_FIELDS: clear-identity NULLS every
# member of that set, so putting a key there to survive reset would make
# clear-identity destroy it. RESET_SURVIVING_SLOTS cannot express it either — it
# is consulted only inside the `existing_slots.items()` loop, which a top-level
# key never enters.
RESET_SURVIVING_TOP_LEVEL = {"capture_evictions"}

# Default slot types — used by init/reset when config is unavailable
DEFAULT_SLOT_TYPES = [
    "active_constraints", "active_context", "active_hypothesis", "active_strategy",
    "archived_context", "cross_domain_transfer", "domain_data",
    "ephemeral_observation", "knowledge_debt", "known_blockers",
    "micro_hypotheses", "pending_resolutions", "recent_violations",
    "sensory_buffer", "session_goal", "conclusions",
]

# Slots that are arrays (not scalars or maps)
ARRAY_SLOTS = {
    "knowledge_debt", "known_blockers", "micro_hypotheses",
    "recent_violations", "sensory_buffer", "conclusions",
    # spark_capture (): the worker->reducer spark bridge. Membership
    # here is load-bearing for SURVIVAL, not just for clear-to-[] semantics —
    # _do_prune's scalar-eviction predicate is `slot_name not in ARRAY_SLOTS
    # and ... slot_val is not None`, and a non-empty list is not None, so an
    # unregistered spark_capture would be nulled at evict_threshold_minutes
    # (120) while its Body waited for the next consolidation.
    "spark_capture",
    # exp_capture (): the worker->reducer EXPERIENCE bridge, sibling of
    # spark_capture and registered for the identical survival reason above. The
    # two are deliberately separate slots rather than one: a spark is a reusable
    # lesson the reducer ENCODES (rb/guardrail/tree), an exp_capture entry is the
    # execution narrative it encodes an experience .md FROM, and merging them
    # would force one consumer to re-classify what the writer already knew.
    # Membership here also buys body-merge's _dedup_append content-hash dedup for
    # free — that helper keys off ARRAY_SLOTS, so no body-merge edit is needed.
    "exp_capture",
    # hyp_capture (): the worker->reducer HYPOTHESIS-EVIDENCE bridge, third
    # sibling, registered for the identical survival reason above. Separate from
    # exp_capture for the same writer-knows-best reason: an exp_capture entry is a
    # narrative the reducer encodes an experience FROM, while a hyp_capture entry is
    # EVIDENCE INPUT to the existing /review-hypotheses resolution protocol, keyed to
    # a real pipeline.jsonl hypothesis_id. It is never a second resolver — the worker
    # supplies evidence, the reducer runs the full protocol, which is also what makes
    # the no-double-resolution guard expressible at all.
    "hyp_capture",
    # encoding_capture (): the worker->reducer TREE bridge, fourth and
    # last sibling, registered for the identical survival reason above. Separate
    # from spark_capture on the learning-routing.md axis, not on a stylistic one:
    # a spark is a LESSON about how to work (the reducer routes it to rb or a
    # guardrail), while this is a DOMAIN FACT about the world the agent operates
    # in (the reducer routes it to a knowledge-tree node). Merging them would
    # force the reducer to re-derive a classification the executing session
    # already knew — the same argument that separates 3.6 and 3.65.
    # EXPECT THIS SLOT TO BE EMPTY MOST UNITS, and do not read that as breakage.
    # Measured over one full worker session (alpha, 2026-08-11, 5 units):
    # 0 of 6 spark observations were tree-worthy domain facts — the domain facts
    # that session DID learn (an alarm re-point, a mail-lane bucket scope) flowed
    # through goal records instead. That is the conditional-slot pattern 3.5 and
    # 3.65 already describe, not evidence the lane is dead; but if a later audit
    # finds it still empty across many sessions AND finds tree nodes being
    # encoded from goal records anyway, the honest conclusion is that goal
    # records are the real bridge and this slot should be RETIRED rather than
    # defended (learning-philosophy.md rule 5 — subtraction is learning too).
    "encoding_capture",
}

# The capture lanes proper — the four worker->reducer bridges above, as an
# ordered tuple so every consumer iterates them the same way. ARRAY_SLOTS is a
# set and contains non-capture members (knowledge_debt, sensory_buffer, ...),
# so it is the wrong thing to iterate when the question is "what did the worker
# capture". .
CAPTURE_SLOTS = ("spark_capture", "exp_capture", "hyp_capture", "encoding_capture")


# ── ARCHIVE BEFORE DELETE, AND SAY WHAT WAS DROPPED () ────────────
#
# One incident, two defects, on a routine MAINTAIN call: enforcing
# array_limits.spark_capture destroyed 2,198 worker observations (4,453,737 ->
# 121,862 bytes) with NO archive — and the destruction log recorded every one
# of them as the literal string '?'. The loss was therefore both unrecoverable
# AND unauditable, and it landed on a backlog a goal was deliberately holding
# open, which a maintenance script cannot see.
#
# '?' WAS NOT A PLACEHOLDER. It was the last term of a `claim -> reason -> '?'`
# fallback naming fields the CAPTURE lanes do not carry. The item_stale path a
# few lines below already had the longer chain including `observation`; the
# array_limit path simply never grew one. Hence ONE shared summariser rather
# than a fourth hand-rolled chain that can drift again.
#
# This is a "bulk store rewrite that DROPS records" — named in
# .claude/rules/archive-before-delete.md's own Scope list — so the protocol
# binds the SCRIPT, not only an agent doing it by hand.

# Ordered by specificity: the first field an entry actually carries wins. Every
# capture lane's own headline field is present, so a capture entry can never
# fall through to the keys fallback.
_EVICT_SUMMARY_FIELDS = (
    "claim",              # micro_hypotheses
    "reason",             # known_blockers, recent_violations
    "observation",        # spark_capture, encoding_queue
    "execution_summary",  # exp_capture
    "evidence_summary",   # hyp_capture
    "fact",               # encoding_capture
    "content",
    "note",
)


def evicted_summary(removed):
    """One line naming WHAT was dropped. NEVER the bare '?' ().

    The final fallback names the KEYS the entry carried instead of collapsing
    it to a question mark. That matters more than it looks: a lane whose shape
    _EVICT_SUMMARY_FIELDS does not yet cover stays auditable, and the omission
    announces itself in the very record that reports the loss — which is
    exactly what '?' denied the reader of the original incident.
    """
    if not isinstance(removed, dict):
        return str(removed)[:120]
    goal_id = removed.get("goal_id")
    prefix = "[%s] " % goal_id if isinstance(goal_id, str) and goal_id else ""
    for field in _EVICT_SUMMARY_FIELDS:
        value = removed.get(field)
        if isinstance(value, str) and value.strip():
            return (prefix + " ".join(value.split()))[:120]
    keys = ",".join(sorted(str(k) for k in removed if not str(k).startswith("_")))
    return (prefix + "(no summary field; keys: %s)" % (keys or "none"))[:120]


# Append-only sink, one JSON row per evicted capture entry. Sits beside the
# agent's other durable archives rather than under temp/, a staging area whose
# items are reviewed and then routed or deleted — staging is never archiving.
CAPTURE_EVICTION_ARCHIVE = "capture-evictions-archive.jsonl"

# : a Body's claim ledger, beside its working memory: one goal id per
# line, appended by `body_progress.py stamp claim --goal` when the Body claims a
# goal. cmd_append reads it (and the daemon twin in wm_write.py does) to protect the
# unflagged captures of every goal this Body worked, not only the completed ones.
# Byte-identical mirror in wm_write.py and CLAIMS_FILENAME in body_progress.py.
BODY_CLAIMS_LEDGER = "body-claims"


def archive_evicted_capture(agent_dir, slot_name, removed, reason):
    """Append ONE evicted capture entry to the durable sink. True iff it landed.

    THE RETURN VALUE IS A CONTRACT, NOT A STATUS LINE: False means the caller
    MUST KEEP the entry. Fail-open here would restore the exact defect this
    function exists to remove — a silent destroy — so the failure direction is
    deliberately "the cap stays exceeded" rather than "the data is gone". A
    lane over its cap costs memory and is visible in the next prune report; a
    destroyed capture is unrecoverable: the WM store is git-untracked and the
    own-cloud recovery config is unreadable from the fleet identity, which
    archive-before-delete step 2 says to treat as ABSENT.

    Routed through locked_append_jsonl, the declared SSOT for the append path,
    for a reason that is invisible locally: it appends through the active
    STORAGE BACKEND. A bare open(...,"a") writes only the own-cloud
    read-through CACHE, so the archive would look perfect on this box and
    never leave it (guard-980) — an archive that is not outside the blast
    radius is not an archive. It locks the archive's own .lock sibling, never
    the WM lock the caller already holds, so there is no re-entrancy.

    The sink is on _fileops._SNAPSHOT_BLACKLIST["agent"]: locked_append_jsonl
    calls save_history() on EVERY append, and a full-file snapshot per append
    of a growing archive is O(N^2) (guard-2415).
    """
    if not agent_dir:
        return False
    try:
        from _fileops import locked_append_jsonl
        locked_append_jsonl(Path(agent_dir) / CAPTURE_EVICTION_ARCHIVE, {
            "archived_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "slot": slot_name,
            "eviction_reason": reason,
            "summary": evicted_summary(removed),
            "entry": removed,
        })
        return True
    except Exception:
        # Deliberately broad: ANY failure to archive must read as "do not
        # delete". Narrowing to the errors imagined today would let an
        # unimagined one through as a successful destroy.
        return False

def archive_evicted_captures(agent_dir, slot_name, removed_list, reason):
    """Append N evicted capture entries in ONE locked write. True iff ALL landed.

    SAME CONTRACT AS THE SINGULAR FORM, AND STRICTLY STRONGER: False means the
    caller MUST KEEP every entry. One backend write either lands or raises, so
    there is no partial-archive state in which some rows are durable and some
    are not — the per-row loop this replaces could archive k rows and fail on
    k+1, leaving the caller to reason about a half-archived batch. All-or-
    nothing removes that state entirely.

    WHY BATCHED AT ALL. Routed through locked_append_jsonl_many, which issues
    ONE whole-object PUT for the batch. The per-row loop called the singular
    form once per victim, and under a whole-object-PUT backend each of those
    re-PUT the ENTIRE archive, so N evictions cost N full PUTs of a growing
    file — O(N^2) bytes (guard-6134, guard-6904). Measured on this exact sink:
    4,829 versions / 231.3 GiB in the UTC day 2026-09-17, mean PUT 51,425,047 B
    against a 49,857,387 B object (ratio 1.031, the correctly-signed
    whole-object-rewrite shape).

    THIS IS A DISCOUNT, NOT A BOUND (guard-6904). Batching divides the PUT
    COUNT by N and leaves the PUT SIZE growing with the file (~10 MB/day at the
    measured rate), so the win decays. Nothing here caps the OBJECT; that needs
    a companion (date-suffixed segments, or a drain to a cold prefix) and is
    deliberately not attempted here. Do not read this function as having
    stopped the growth.

    One `archived_at` for the whole batch, not one per row: they are archived in
    a single write, so a single timestamp is the accurate record of when.
    """
    if not agent_dir:
        return False
    rows = list(removed_list)
    if not rows:
        return True
    try:
        from _fileops import locked_append_jsonl_many
        _now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        locked_append_jsonl_many(
            Path(agent_dir) / CAPTURE_EVICTION_ARCHIVE,
            [{
                "archived_at": _now,
                "slot": slot_name,
                "eviction_reason": reason,
                "summary": evicted_summary(r),
                "entry": r,
            } for r in rows])
        return True
    except Exception:
        # Deliberately broad, for the reason the singular form gives: ANY
        # failure to archive must read as "do not delete", never as a
        # successful destroy.
        return False


# ── THE APPEND PATH ARCHIVES TOO — LOCALLY, BESIDE THE BODY WM () ──
#
#  left the APPEND path popping capture victims with no copy anywhere,
# and on a worker Body that path fires on EVERY capture append once a lane is
# saturated (measured 2026-09-14 on alpha: spark 50/50, exp 20/20, hyp
# 10/10). It cannot reuse the prune sink above, for two independent reasons:
# agents/<agent>/ is refused NoClaimError on every box without the runner claim,
# which is every worker box; and that sink appends through the storage backend,
# which would put store I/O inside the stale-breakable WM lock the append holds
# (guard-1965 — a slow store would read as a crashed writer).
#
# So a Body WM's victims go to sessions/<unit>/capture-evictions-archive.jsonl,
# a plain local append under the lock the caller already holds. sessions/ is
# machine-local: never synced, never rewritten by a PUT, never fenced. The file
# shares the blast radius of the WM the entry was evicted from, and it leaves
# the box on the same route that WM does — staged beside it at a remote Body's
# genuine close (body-manifest.py) and at every reap (cleanup-stale-bindings.sh).
#
# Flag-neutral on purpose. An UNFLAGGED capture never reaches the carrier, so the
# Body WM is its only copy whatever the carrier's state (guard-6181), and a flagged
# one can miss the carrier without any push failing (the  progress note,
# item 5). Archiving only "while the carrier is undelivered" would defer the loss.
#
# The agent-wide WM is deliberately out of scope: a local file there is swept by
# the own-cloud sync, whose post-PUT rewrite of the local copy can erase a row
# appended mid-push. Its victims are reported, never silently described as kept.
# The one exception is knowledge_debt (): its agent-wide victims go to the
# same file name under sessions/, which the sync never reads or rewrites.

# Keep-on-failure needs a bound or a broken sink grows the lane forever. Past
# limit * this ratio a victim that still cannot be archived is popped anyway, and
# the caller reports it as an eviction with no archived copy.
EVICTION_ARCHIVE_CEILING = 2


#  - the warning an UNFLAGGED sq-013 relay gets on a Body WM. The
# DAEMON copy in wm_write.py (UNFLAGGED_RELAY_WARNING, the same bytes) is the live
# one: wm-append.sh is daemon-only. This copy prints it to stderr for parity and
# test_wm_append_unflagged_relay_warning.py pins the two byte-identical (the text
# names the field, never a transport-specific flag, so both can carry it).
UNFLAGGED_RELAY_WARNING = (
    "this sq-013 relay is UNFLAGGED, so it stays in the working memory of this "
    "Body until the Body closes: only entries with load_bearing set to true are "
    "mirrored to the carrier the reducer reads before then (guard-6181). If the "
    "reducer needs it sooner (a defect another Body could hit, a correction to "
    "an encoded belief, a blocking dependency), append it again with load_bearing "
    "set to true; if delivery at close is soon enough, ignore this line."
)


#  - the warning an UNFLAGGED hyp_capture entry gets on a Body WM.
# The DAEMON copy in wm_write.py (UNFLAGGED_HYP_CAPTURE_WARNING, the same bytes)
# is the LIVE one: wm-append.sh is daemon-only. This copy prints it to stderr for
# parity and test_wm_append_unflagged_hyp_capture_warning.py pins the two
# byte-identical (same sed-safe rules as UNFLAGGED_RELAY_WARNING above).
UNFLAGGED_HYP_CAPTURE_WARNING = (
    "this hyp_capture entry is UNFLAGGED, so it stays in the working memory of "
    "this Body until the Body closes: only entries with load_bearing set to true "
    "are mirrored to the carrier the reducer reads before then (guard-6181). "
    "This entry is hypothesis evidence the reducer needs to run its "
    "review-hypotheses protocol, and an unflagged copy may never reach it. If "
    "the reducer needs this evidence sooner, append it again with load_bearing "
    "set to true; if delivery at close is soon enough, ignore this line."
)


def archive_evicted_capture_local(archive_file, slot_name, removed, reason):
    """Append ONE evicted capture entry to a LOCAL archive file. True iff it landed.

    Same contract as archive_evicted_capture: False means the caller MUST KEEP the
    entry. Same row schema, so one reader serves both sinks. Local and fsync'd
    rather than backend-routed — see the block above for why the append path
    cannot take a store round trip inside the WM lock.

    A write that fails part-way is truncated back to the size it started from, so
    a torn row never fuses with the next good one into two unparseable lines.
    """
    path = Path(archive_file)
    start = None
    try:
        line = json.dumps({
            "archived_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "slot": slot_name,
            "eviction_reason": reason,
            "summary": evicted_summary(removed),
            "entry": removed,
        }, ensure_ascii=False, default=str) + "\n"
        start = path.stat().st_size if path.is_file() else 0
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        return True
    except Exception:
        # Broad for the reason archive_evicted_capture gives: any failure must
        # read as "keep", never as a successful destroy.
        if start is not None and path.is_file():
            try:
                os.truncate(path, start)
            except OSError:
                pass
        return False

#  — APPEND-CREATABLE LANE REGISTRY.
#
# WHY IT EXISTS: resolve_slot() returns (slots_dict, name, False) for ANY
# unrecognised name, and both append paths then do `parent[key] = []`. So a
# MISTYPED slot name has always been accepted at rc=0 / HTTP 200, minting a
# brand-new lane that no consumer iterates and no carrier mirrors. The write
# reports success and the entry is gone. MEASURED 2026-08-19 (alpha worker Body,
# a fleet box, uname -r 6.8.0-137-generic, own-cloud) across the two live WM
# files on that box — ten orphan lanes, against ZERO references anywhere in the
# tree for any of them:
#   spark / exp / encoding                 truncations of the *_capture lanes
#   --json / --stdin-json / --load-bearing a FLAG consumed as the slot argument
#   handoff_rows / recent_findings / experience_candidates / encoding_candidates
#
# WHY THE REFUSAL IS SCOPED TO LANE *CREATION*, NOT TO EVERY APPEND: a
# registry-only check would refuse ~25 legitimate slots. Most live WM slots sit
# in NO static registry — they are minted on demand by wm-set.sh (episode_chain,
# consolidation_health, the force_* signals), which is the sanctioned pattern.
# guard-4044 states the asymmetry that makes refusing those the worse direction:
# a dropped write is unrecoverable, a skipped read is not. So an append to a
# lane that ALREADY EXISTS is untouched; only MINTING one requires registration.
# That scoping is also why the check is not keyed on capture-lane SHAPE: 7 of
# the 10 orphans measured above carry no `capture` token at all, so a
# shape-matched predicate would have missed most of the real population.
#
# WHY A REFUSAL RATHER THAN A WIDER CONSUMER: no consumer can retroactively find
# data it was never told about, so there is nothing to widen. A loud 400 is
# recoverable in one retry; a silent 200 is not recoverable at all.
#
# EXTENDING IT: register a new append target here (or in one of the unioned
# registries). test_wm_append_unknown_slot.py derives the production population
# from the `wm-append.sh <slot>` call sites in the tree and fails when one is
# unregistered — so forgetting is loud at authoring time rather than silent at
# runtime, which is the guard-2552 staleness mode this registry would otherwise
# inherit. Keep the constant in sync with the daemon twin in
# mind_api/src/endpoints/wm_write.py; the parity test pins it.
APPEND_CREATABLE_EXTRA = {"notification_log", "proactive_escalation_log"}


def append_creatable_slots():
    """Root slot names an append may CREATE: every static registry, unioned."""
    return (set(ARRAY_SLOTS) | set(CAPTURE_SLOTS) | set(DEFAULT_SLOT_TYPES)
            | set(MAP_SLOTS) | set(TOP_LEVEL_KEYS) | set(RESET_SURVIVING_SLOTS)
            | set(STRUCTURED_DICT_SLOTS) | set(APPEND_CREATABLE_EXTRA))


def unknown_lane_refusal(slot, lane_exists):
    """Reason to refuse this append, or None to allow it.

    TWIN of _unknown_lane_refusal in mind_api/src/endpoints/wm_write.py. The
    DAEMON copy is the LIVE path (wrappers are daemon-only), so editing this one
    alone changes NOTHING at runtime while looking correct in the diff
    (guard-742/547). Both halves move together.

    Two checks with deliberately different scope:
      1. A leading-dash root is refused ALWAYS, existing lane or not — no slot
         is legitimately named after a command-line flag, and the three orphan
         `--*` lanes measured above prove the arg loops mint them.
      2. An unregistered root is refused only when the append would CREATE the
         lane (see the registry comment for why creation is the right seam).
    """
    root = str(slot).split(".")[0]
    if root.startswith("-"):
        return (f"slot name {root!r} starts with '-', which is a command-line "
                f"FLAG, not a slot. The wm-append/wm-clear/wm-set arg loops are "
                f"bare catch-alls where the LAST positional wins, so a trailing "
                f"flag silently becomes the slot name. Re-run with the slot as "
                f"the only positional argument.")
    if lane_exists:
        return None
    creatable = append_creatable_slots()
    if root in creatable:
        return None
    # Near-miss on shared `_`-delimited TOKENS as well as substring, because the
    # measured typos split both ways: `spark`/`exp` are substrings of their real
    # lane, while `experience_capture` is not a substring of `exp_capture` and
    # only the shared `capture` token connects them.
    tokens = {t for t in root.split("_") if t}
    near = sorted(n for n in creatable
                  if (root in n or n in root
                      or tokens & {t for t in n.split("_") if t}))[:6]
    hint = f" Did you mean: {', '.join(near)}?" if near else ""
    return (f"slot {root!r} is not a registered append target and does not "
            f"exist, so this append would mint a new lane that no consumer "
            f"reads and no carrier mirrors.{hint} If the lane is genuinely new, "
            f"register it in APPEND_CREATABLE_EXTRA (wm.py AND the daemon twin "
            f"in mind_api/src/endpoints/wm_write.py).")


# : FIFO eviction at cap drops the OLDEST entry first, which is exactly
# backwards for a capture the worker marked load-bearing — the longer a Body
# runs, the more certain it is that its most important early finding is the one
# destroyed. Measured on one ACTIVE Body (alpha, 2026-08-15, 21 units):
# 237 entries evicted (spark 144, exp 74, hyp 19) against caps of 50/20/10,
# i.e. ~74% of everything spark_capture was ever handed. Second instance of the
#  measurement (215 on a fleet box), so this is the rule, not an outlier.
#
# A priority-merge lane whose entries are gone before the lane runs is
# decorative, which is why the flag has to bite HERE and not only at merge time.
# Flagged entries sort LAST and are therefore popped LAST: unflagged entries
# absorb the whole cap pressure first. When a lane is ALL load-bearing the cap
# still holds and the oldest flagged entry goes — a cap that could be defeated
# by a field the writer controls is not a cap.
#
# MIRROR: wm_write.py::append_slot carries a byte-identical key. The DAEMON copy
# is the live one (wrappers are daemon-only), so a wm.py-only edit changes
# nothing at runtime — the  bug class.
def _eviction_sort_key(x):
    if not isinstance(x, dict):
        return (0, "0000")
    return (1 if x.get("load_bearing") else 0, x.get("_item_ts", "0000"))


def _is_flagged(x) -> bool:
    """The flag half of _eviction_sort_key, as a predicate.

    Non-dicts sort as UNFLAGGED in the key above, so they must count as unflagged
    here too — if the two disagreed about where the flagged block starts, the
    floor below would index into the wrong entry.
    """
    return isinstance(x, dict) and bool(x.get("load_bearing"))


# Share of a capped lane held open for UNFLAGGED entries. 0.2 is the value
#  specified; it is deliberately a constant and not config, because the
# daemon carries a mirror of this policy (see MIRROR note above) and a config key
# read by only one of the two copies is a worse failure than a tuned number.
UNFLAGGED_FLOOR_RATIO = 0.2


def _unflagged_floor(limit: int) -> int:
    """How many slots of `limit` are reserved for UNFLAGGED entries.

    Zero below limit=2: a lane that holds one item cannot reserve a share of
    itself without inverting the priority key outright. Capped at `limit - 1` so
    the reservation can never starve flagged entries completely — the floor is a
    guarantee that the lane keeps *hearing* unflagged content, not a demotion of
    load_bearing.
    """
    if not limit or limit < 2:
        return 0
    return min(limit - 1, max(1, int(limit * UNFLAGGED_FLOOR_RATIO)))


def enforce_slot_limit(arr, limit, item=None, may_evict=None, protect=None) -> int:
    """Evict from `arr` IN PLACE until it fits `limit`; return how many were
    dropped. Zero when `limit` is falsy or the list already fits.

    `may_evict`, when given, is asked about each victim BEFORE it is popped and
    must return True for the pop to happen (g-115-9852). A False stops eviction
    for this call — `break`, never `continue`: the loop re-tests the same
    over-limit condition, so skipping would ask about the same victim forever.
    The append path uses it to archive a capture victim before it is destroyed;
    the merge path passes nothing and is unchanged.

    `protect`, when given, names entries that must NOT be the victim (g-115-12905).
    When the policy's victim is protected, the next-oldest UNPROTECTED peer of the
    same flag class goes instead; when the whole class is protected the loop stops
    with the lane over its cap, exactly as a refusing `may_evict` does. The
    predicate owns its own bound: it must return False once the lane has grown
    past the ceiling, or the protection becomes the bypass of the cap it sits on.
    Like the floor below, it is a property of the LANE and so holds across calls
    (guard-4236), not only for the call that happens to be running.

    `item`, when given, is the entry the CALLER just added and must survive
    this call (g-306-308 / g-115-6541): an unflagged newcomer sorts to index 0
    behind a slot full of load_bearing peers and would otherwise be popped by
    the very write that created it. When the head of the sorted list IS that
    entry (identity, not equality) the victim is the next-oldest peer instead.
    The merge path (body-merge.py) passes nothing — every entry there is a
    peer, so the plain oldest-first policy is right.

    A RESERVED FLOOR (`_unflagged_floor`) keeps `limit * 0.2` slots open for
    unflagged entries, and it applies on BOTH paths including the merge one,
    where it is the thing that stops a reducer's generalize-down from discarding
    a worker Body's routine observations wholesale. Above the floor the priority
    key is untouched: unflagged peers are still evicted before flagged ones.
    Below it the order inverts on purpose and the oldest FLAGGED entry goes
    instead — the honest cost, since a lane at 100% flagged has no variance left
    in the key and has stopped triaging anything at all.

    SINGLE SOURCE OF TRUTH for the eviction POLICY, and it exists because there
    are two entry points and only one of them ever enforced anything.
    `cmd_append` is the WRITE path; `body-merge.py::merge_wm` is the
    GENERALIZE-DOWN path, and generalize-down is how a worker Body's capture
    entries actually reach a reducer's WM. Measured 2026-08-17 (g-306-309):
    body-merge.py contained ZERO references to array_limits,
    _eviction_sort_key or limit, so every cap in memory-pipeline.yaml was
    unapplied to the traffic that fills these lanes — spark_capture 69/50 and
    exp_capture 40/20 on the reducer. `git log -S` over that file finds no
    commit that ever added OR removed those tokens, so this was never a
    regression: the merge path simply never enforced.

    Note the two paths fail in OPPOSITE directions, which is why this helper
    fixes only half the problem by itself. Same day, same fleet: the reducer
    (one box) sat OVER cap because merge never evicts, while a worker Body
    (another box) sat exactly AT cap — spark 50/50, exp 20/20, both 100%
    load_bearing — where an unflagged append is sorted to index 0 and popped
    by the write that created it (g-306-308 / g-115-6541). Restoring
    enforcement here makes that selection defect start to bite on this path
    too; land them together or land this one knowing it goes live.

    Kept deliberately free of config, slot names and counters so the two
    callers can differ on all three: the caller decides WHICH slots are capped
    and where the eviction tally is recorded.
    """
    if not limit or len(arr) <= limit:
        return 0
    arr.sort(key=_eviction_sort_key)
    floor = _unflagged_floor(limit)
    # Sorted (flag, ts) => unflagged occupy the PREFIX, so this count is ALSO the
    # index of the oldest FLAGGED entry. Maintained incrementally in the loop
    # rather than recomputed, so eviction stays O(n) rather than O(n^2).
    n_unflagged = sum(1 for x in arr if not _is_flagged(x))
    evicted = 0
    while len(arr) > limit:
        # TWO protections, and they are scoped to different UNITS (guard-4236).
        # The floor is PER-WINDOW: it is a property of the LANE, so it still
        # holds on the NEXT call. The `item` guard below is PER-CALL: it protects
        # this newcomer only while this call runs. The per-call guard alone is
        # what made N consecutive unflagged appends into a saturated lane keep
        # exactly ONE — every previous newcomer became an unprotected peer that
        # sorted first and was popped, a 90% loss at N=10 that no single-call
        # test could see ( measured it;  is this fix).
        _victim = n_unflagged if (len(arr) - n_unflagged) > limit - floor else 0
        if item is not None and arr[_victim] is item and len(arr) > 1:
            _victim = _victim + 1 if _victim + 1 < len(arr) else _victim - 1
        if protect is not None and protect(arr[_victim]):
            # Stay inside the class the floor chose (unflagged prefix or flagged
            # suffix): crossing it would hand the lane's reserved unflagged share
            # to flagged peers, the inversion the floor exists to prevent.
            _span = range(n_unflagged) if _victim < n_unflagged else range(n_unflagged, len(arr))
            _alt = next((_i for _i in _span
                         if arr[_i] is not item and not protect(arr[_i])), None)
            if _alt is None:
                break
            _victim = _alt
        if may_evict is not None and not may_evict(arr[_victim]):
            break
        if _victim < n_unflagged:
            n_unflagged -= 1
        arr.pop(_victim)
        evicted += 1
    return evicted


# Slots that are maps with specific structure (not scalars)
MAP_SLOTS = {
    "active_context": {"summary": None, "experience_refs": [], "retrieval_manifest": None},
    "archived_context": {"summary": None, "experience_refs": []},
}

# Structured-dict slots: top-level writes must be a dict or None (clear).
# Non-JSON stdin that falls through cmd_set's int/float scalar fallbacks
# (e.g. a Python traceback piped via `echo "$(py -3 ... 2>&1)"`) would
# otherwise land as a raw string in the slot, breaking downstream consumers
# (loop-state-bump-counters.py, productivity-stop-gate.sh, compact-restore-slots.sh).
#  traced the exact pattern;  is the structural refusal.
STRUCTURED_DICT_SLOTS = {"loop_state"}
# Top-level slots holding a LIST OF ROWS and nothing else — a scalar written
# here is corruption, never data (2026-08-28: a wm-set of a timestamp string
# broke 36 of 51 sessions' Phase 4b appends for 39 hours on a live deployment).
# Not ARRAY_SLOTS (that membership governs reset/prune survival). TWIN of the
# daemon mind_api/src/endpoints/wm_write.py LIST_ROW_SLOTS — keep in sync; the
# daemon copy is the LIVE path (guard-742).
LIST_ROW_SLOTS = {"goals_completed_this_session"}

# Cadence-tracker slot patterns — stale by design (fire every N goals or N hours,
# often much longer than evict_threshold_minutes). wm-prune must not evict these
# or the cadence memory is destroyed and the next cadence-check duplicate-fires.
# Discovered  (2026-04-21): wm-prune evicted last_fresh_eyes_review at
# 132 min age; cadence-check then read last=0 and would have fired a duplicate
# briefing.
#
# MATCH THE CLASS, NOT A LIST OF VERBS (, 2026-08-18). This was eight
# patterns of the shape `^last_.*_<verb>$`, enumerating the suffixes that
# happened to exist when  was written — so protection depended on which
# verb a slot's author chose, and every stamp named with an unenumerated verb was
# evicted at evict_threshold_minutes. Measured live on this box: of 17
# cadence/dispatch stamps, NINE were unprotected and three were nulled 8 minutes
# before the measurement — `last_curriculum_eval` (verb not in the list),
# `last_completed_not_closed_triage` (same), and `fresh_eyes_last_dispatch`
# (whose name does not START with `last_`, so no `^last_` pattern could ever
# reach it). `^last_.*_fire$` was written for a name shape that does not exist:
# the real slot is `fresh_eyes_last_fire`.
#
# The sharpest casualty was the `*_last_dispatch` family — all six of the
# consumption-aware stamps that stale-sentinel-canary uses as its ONLY
# discriminator between "consumer kept up" and "consumer bypassed the gate."
# Nulling them every 120 min defeats that protection on a 2-hour cycle and
# false-fires "stale sentinel set for N iterations" Investigates.
#
# The class is: a slot recording WHEN SOMETHING LAST HAPPENED. Its name either
# begins `last_` or carries `_last_` before the event name. Both anchored (a
# prefix and a delimited infix) — deliberately not a bare `last` substring, which
# would match unrelated slots. Measured across all 75 live slots: 10 newly
# protected (every one a genuine stamp), 0 protection lost, 0 unrelated slots
# swept in. Adding a stamp no longer requires editing this tuple, which is what
# let the population drift out from under it.
#
# Over-protecting a scalar costs a stale value lingering; under-protecting one
# destroys cadence memory and re-fires expensive rituals. guard-362 requires
# class-(b) entities be allowlisted, and this direction is the safe one.
#
# EVERY PATTERN HERE MUST BE ^-ANCHORED. `_is_cadence_tracker` applies
# `p.match()`, which anchors at position 0 regardless of the pattern — so a bare
# infix `_last_` compiles fine, reads correctly, and matches NOTHING. All eight
# original patterns opened with `^`, so the constraint was satisfied by accident
# and never stated. Caught here only because the measurement above was written
# with `.search()` while production uses `.match()`; write the infix as
# `^.*_last_` so the two agree.
CADENCE_TRACKER_PATTERNS = (
    re.compile(r"^last_"),
    re.compile(r"^.*_last_"),
)

# Slots that survive cmd_reset BY NAME: their writer and reader sit on opposite
# sides of the aspirations-consolidate Step-5 wm-reset boundary (Step 0.65
# writes journal_cluster_summaries pre-reset; Step 9 consumes it one-shot
# post-reset for handoff key_outcomes, then clears it). Content payloads, not
# timestamps — CADENCE_TRACKER_PATTERNS cannot cover them. Staleness
# self-heals: the next consolidation's Step 0.65 overwrites the slot, and
# _do_prune's evict path cleans a crashed-consolidation leftover.
# MIRRORED in mind_api/src/endpoints/wm_write.py (the LIVE runtime path —
# wm-reset.sh routes to POST /v1/wm/reset, not to cmd_reset). Keep both in
# sync; parity asserted by test_wm_reset_cadence.py. ()
#
# spark_capture () is the second member, for the same reason and a
# tighter window: body-merge generalize-down delivers a worker's captured spark
# observations into the reducer WM at aspirations-consolidate Step -1, and
# wm-reset runs at Step 5 of the SAME consolidation. Without this exemption the
# transport would land the payload and wipe it ~5 steps later, before any
# aspirations-spark Phase 6.5 could consume it — the merge would report success
# and the learning would still be lost. Cleared by its consumer (Phase 6.5), not
# by reset.
#
# exp_capture () is the third member and inherits that reasoning
# unchanged: it rides the SAME body-merge transport into the reducer WM at
# Step -1, and its consumer (the retrospective, which calls the existing
# experience writers over the entries) also runs after the Step-5 reset. Same
# transport + same boundary = same exemption. Omitting it would make the merge
# report success while the narratives were wiped ~5 steps later, which is the
#  failure verbatim, and silent for the same reason.
# hyp_capture () is the fourth member, same transport and same boundary:
# it rides body-merge into the reducer WM at Step -1, and its consumer is the
# /review-hypotheses resolution protocol, which runs well after the Step-5 reset.
# The failure mode of omitting it is worse here than for its siblings, because the
# evidence is keyed to a specific hypothesis_id: a wiped entry does not merely lose
# a narrative, it lets the reducer resolve that hypothesis WITHOUT the worker's
# evidence while every signal reports success — a silently under-informed
# resolution rather than an obviously missing one.
#
# encoding_capture () is the fifth member and was MISSING here for its
# whole life until  (2026-08-12) — it rides the identical body-merge
# transport into the reducer WM at Step -1, and its INTENDED consumer (tree
# encoding at aspirations-state-update Step 8) would run after the Step-5 reset,
# so it needed this exemption from the day it shipped. Three siblings each got a
# paragraph above when they were added; the fourth lane got ARRAY_SLOTS
# registration in both files and nothing here, so a reset destroyed it while its
# siblings survived.
#
# ┌─ HISTORICAL as of 2026-08-22 (, zeta, 6.8.0-137-generic) ────────┐
# │ THE CONSUMER NOW EXISTS. The narrative below is the record of a defect     │
# │ that has since been FIXED — read it as history, not as current state.      │
# │ `worker_retrospective.py` RUN_LANES is now ("team_state", "journal",       │
# │ "findings", "experience", "encoding", "impk"); ENC_SLOT =                  │
# │ "encoding_capture"; `load_enc_captures` is called there and                │
# │ `_lane_encoding` is dispatched. So 's                             │
# │ reducer half LANDED. Twin stale claims corrected in the same change:       │
# │ iteration-close.sh and body-merge.sh.                                      │
# │ Placed ABOVE the narrative per guard-4079: the next reader's entry point   │
# │ is the TOP of the block, and a defect narrative with the fix buried below  │
# │ reads as a live defect report.                                             │
# └───────────────────────────────────────────────────────────────────────────┘
# THAT CONSUMER DOES NOT EXIST — measured 2026-08-15 (alpha worker), and
# the sentence above said "its consumer ... runs" in both this file and the
# wm_write.py twin until then. `encoding_capture` appears 0 times in
# aspirations-state-update/SKILL.md (71,534 bytes; positive control in that same
# file: encoding_queue 2, wm-read 6), and nothing bridges it to encoding_queue,
# which state-update both writes and drains ITSELF for coordination-deferred
# encodings. Full census outside agents/ is producer + registration + tests only:
# wm.py 4, worker-loop SKILL.md 4, wm_write.py 3, tests 3. All three siblings do
# have real drains (aspirations-spark Phase 6.5; worker_retrospective.py
# RUN_LANES "experience" -> _lane_experience; /review-hypotheses +
# hyp_capture_guard.py). This lane has none, so entries ride the transport into
# the reducer WM correctly and are then read by nothing. Building the consumer is
#  (HIGH, pending, unclaimed since 2026-08-06), which is HALF-shipped:
# its worker/producer half landed, its reducer half did not.
#
# DO NOT apply the "expect it empty / consider RETIRING it" branch (ARRAY_SLOTS) on
# the strength of that: measured the same day, alpha's agent-wide WM held 132
# encoding_capture entries (spark 162, exp 72, hyp 28) — the second-largest
# capture lane, not an empty one. The retirement branch is conditioned on the
# lane being unused AND tree nodes flowing from goal records instead; the first
# conjunct is false. This is a live, heavily-written, unread lane.
#
# WHY THE OMISSION WAS INVISIBLE, which is the part worth carrying: the parity
# test (test_wm_reset_cadence.py) pins the CLI<->daemon mirror, so both copies
# agreed — on the same wrong set. And its survive-assertion exercises exactly one
# representative member (journal_cluster_summaries), so it passes for ANY subset
# of the capture family. Two green checks, neither of which could see a missing
# lane. The survive test now iterates all four capture lanes by name for that
# reason; a fifth lane must be added there too, or it inherits this same silence.
# capture_consumed_hashes () is the durable consumed-watermark for the
# four capture lanes. It MUST survive the reset for the same reason the lanes do,
# and for one more: the watermark exists precisely because the live slot's dedup
# basis is destroyed by consumption, so a watermark that is itself wiped restores
# the original bug while looking fixed. Written by capture_fast_lane._merge_flagged
# at MERGE time; read back as _dedup_append(extra_seen=...).
RESET_SURVIVING_SLOTS = {"journal_cluster_summaries", "spark_capture", "exp_capture",
                         "hyp_capture", "encoding_capture", "capture_consumed_hashes",
                         # : a pinned user-interrupt task is a STANDING HUMAN
                         # OBLIGATION, not session bookkeeping. A consolidation-time reset
                         # dropping it reproduces the exact defect the pin exists to fix
                         # (a directive lost to loop momentum while a person waits).
                         "interrupt_task_open",
                         # : PENDING micro-hypotheses are live predictions
                         # whose resolves_when signals routinely arrive AFTER the filing
                         # session ends. Measured wipes at the consolidation Step-5
                         # wm-reset boundary: 29 (2026-08-10), 4 (2026-09-14), 5
                         # (2026-09-26) — three independent agents, three boxes, the
                         # same boundary, each mitigated by an ad-hoc hand-carry. The
                         # consumer mechanisms presume carry-forward in their own text
                         # (reflect-on-outcome Step 1.5 re-checks null signals "next
                         # batch"; 's derived total re-batches a carried
                         # pending micro every pass), so a reset that wipes the slot
                         # destroys the very population they exist to evaluate and
                         # drops the derived total_all_time by the carried count at
                         # every session end. Carry is bounded: only SETTLED micros
                         # leave the slot (batch-micro writeback) and the
                         # array_limit (30) caps the population, so a carried pending
                         # set stays live without growing unbounded.
                         "micro_hypotheses",
                         # : an owed close (verify landed, state-update has
                         # not) is a standing obligation, not session bookkeeping; a
                         # consolidation-time reset between the two would drop it
                         # silently. The slot is also in memory-pipeline.yaml
                         # protected_slots, or maintenance evicts it after 120 min.
                         "pending_close_owed"}

def _is_cadence_tracker(slot_name):
    """True if slot name matches a cadence-tracker pattern — do not evict.

    TOP_LEVEL_KEYS are excluded FIRST (g-115-6697). They hold session VALUES,
    not cadence bookkeeping, so they are stale-from-neglect (guard-362 class a)
    and must stay evictable. Exactly one of them — `last_goal_category`, which
    holds a category string, not a timestamp — matches the `^last_` class
    pattern, and it is the deliberate negative control in
    `test-wm-prune-cadence-protection.sh` ("ensuring eviction still works").
    Reusing the already-declared TOP_LEVEL_KEYS set keeps this a class rule:
    an exception ENUMERATION here would be the mirror of the suffix-verb
    enumeration this fix removed. Verified: no cadence stamp is a TOP_LEVEL_KEY.

    KEEP THIS BODY IDENTICAL TO THE DAEMON MIRROR in
    mind_api/src/endpoints/wm_write.py. The parity test compares the PATTERNS
    tuple only, so a divergence in this FUNCTION is not currently caught.
    """
    if slot_name in TOP_LEVEL_KEYS:
        return False
    return any(p.match(slot_name) for p in CADENCE_TRACKER_PATTERNS)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def now_iso():
    """Local ISO timestamp."""
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

#: libyaml's C loader when this PyYAML ships it, else the pure-Python one ().
#: Same SafeConstructor, so the same data; only the scanner differs. Measured on
#: a fleet box 2026-09-23: a 12.5 MB worker working memory took 4.7 s to read through
#: the pure-Python loader, and the PreCompact checkpoint reads one twice.
_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def read_yaml(path):
    """Read a YAML file, return parsed dict. Returns {} if missing.

    Detective layer (g-001-44): a non-empty file whose bytes are all 0x00 is
    the NTFS metadata-journaled-but-data-not-flushed crash signature — return
    empty with a stderr WARN instead of feeding null bytes to the YAML parser.
    """
    if not path.exists():
        return {}
    raw = path.read_bytes()
    if raw and not raw.strip(b"\x00"):
        print(f"[wm] WARN: {path} is all-null content ({len(raw)} bytes) — "
              f"post-crash corruption signature (g-001-44); treating as empty. "
              f"Rebuild via wm-init.sh if slots are expected.", file=sys.stderr)
        return {}
    # Through _SAFE_LOADER first; on a refusal, the pure scanner, which accepts the
    # lone-surrogate escape write_yaml's Dumper emits and libyaml rejects
    # (, _yaml_load). Without it a C-only read could lock an agent out
    # of its own working memory.
    data = _yaml_safe_load(raw.decode("utf-8", errors="replace"), _SAFE_LOADER)
    return data if data is not None else {}

def write_yaml(path, data):
    """Atomically write data as YAML (fsync before rename — ).

    The temp name is PER-WRITER, never derived from the target (g-115-9983 D3).
    It used to be ``path.with_suffix('.yaml.tmp')`` — deterministic and shared —
    so two writers opened the SAME file with mode 'w', each truncating and then
    writing at its own offset; a short document's bytes and a long document's
    tail coexisted in one inode and whichever ``replace()`` won published the
    splice. That is how alpha's 13.9 MB working memory became unparseable
    (ScannerError at line 192228, one mid-line resume point — the signature this
    mechanism predicts).

    Note precisely what was NOT wrong: ``replace()`` is atomic and the
    fsync-before-rename is correct. The shared NAME defeated both before the
    rename was ever reached, which is why an audit of this function for
    atomicity found it correct and stopped.

    Nor is this redundant with the advisory lock. Measured 2026-09-18 by AST
    over this module, all 8 write call sites are lock-protected (6 lexically
    under ``wm_lock()``, ``_do_prune`` via its caller ``cmd_prune``), so the
    caller-holds-the-lock contract that ``_fileops._atomic_write_with_fallback``
    states IS met here — and the corruption happened anyway, with the suite log
    carrying a ``FileExistsError`` from the lock itself. An advisory lock with a
    staleness break can fail to exclude; a per-writer temp name cannot.

    Mode is copied from the existing target (or defaulted through the umask)
    because ``mkstemp`` creates 0600, which would otherwise silently make the
    file unreadable to a cross-uid reader (rb-4790).

    The publish goes through replace_with_retry because os.replace fails on
    Windows while ANY handle holds the target, and a reader takes no lock: one
    thread reading in a loop failed 40 of 60 publishes (g-115-12138). It raises
    when the retries run out, because the in-place fallback other writers use is
    the truncate window this function exists to avoid.

    A killed writer (SIGTERM, SIGKILL) never reaches the except block below, so its
    temp stays. wm_temp_hygiene records a create row here and a done row at the rename
    or the unlink, and its sweep clears what is left (g-115-15985). Change this and
    wm_write._write_wm together.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    tmp = Path(tmp_name)
    _tmp_hygiene.record_create(tmp, "wm.write_yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.dump(data, f, default_flow_style=False, allow_unicode=True,
                      sort_keys=False)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        outcome = replace_with_retry(tmp, path, retry_on=(PermissionError,))
        if not outcome.ok:
            raise outcome.last_err
    except BaseException:
        # Never leak a per-writer temp: unlike the old shared name, a leaked
        # one is not reused and would accumulate one orphan per failed write.
        tmp.unlink(missing_ok=True)
        _tmp_hygiene.record_done(tmp, "unlinked")
        raise
    else:
        _tmp_hygiene.record_done(tmp, "renamed")

def read_wm():
    """Read working memory file."""
    return read_yaml(wm_path())

def write_wm(data):
    """Write working memory file atomically."""
    write_yaml(wm_path(), data)

def read_config():
    """Read memory pipeline config."""
    return read_yaml(CONFIG_PATH)


def _default_wm_data():
    """Build a fresh working-memory dict from the memory-pipeline config.

    Single source of truth for the canonical empty-WM shape — consumed by
    cmd_init, cmd_reset, and cmd_set (g-115-748 self-heal path). Extracting
    this helper closes the cmd_read/cmd_set asymmetry from g-115-737: a
    missing or empty working-memory.yaml previously caused cmd_set to exit 1
    with "Working memory not initialized" while cmd_read returned {} exit 0.
    The asymmetry made fresh-eyes-cadence-check seed-stagger (g-270-02)
    fail-open and fire all 4 sibling rituals on the same iteration.
    Single-writer rule: any future change to the empty-WM shape edits this
    helper (and its consumers automatically inherit it).
    """
    config = read_config()
    wm_config = config.get("working_memory", {})
    slot_types = wm_config.get("slot_types", DEFAULT_SLOT_TYPES)

    slots = {}
    slot_meta = {}
    for st in slot_types:
        if st in ARRAY_SLOTS:
            slots[st] = []
        elif st in MAP_SLOTS:
            slots[st] = dict(MAP_SLOTS[st])  # shallow copy
        else:
            slots[st] = None
        slot_meta[st] = {"updated_at": None, "accessed_at": None, "update_count": 0}

    return {
        "encoding_queue": [],
        "session_id": None,
        "session_start": None,
        "goals_completed_this_session": [],
        "aspiration_touched_last": "",
        "last_goal_category": "",
        "slots": slots,
        "slot_meta": slot_meta,
    }

def resolve_slot(data, slot_path):
    """Resolve a slot path to (parent_dict, final_key, is_top_level).

    'known_blockers' → data["slots"]["known_blockers"]
    'encoding_queue' → data["encoding_queue"]
    'active_context.retrieval_manifest' → data["slots"]["active_context"]["retrieval_manifest"]
    """
    parts = slot_path.split(".")
    root_key = parts[0]

    if root_key in TOP_LEVEL_KEYS:
        # Top-level key
        current = data
        for part in parts[:-1]:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return None, None, True
        return current, parts[-1], True
    else:
        # Slot key — lives under slots:
        slots = data.get("slots", {})
        if len(parts) == 1:
            return slots, root_key, False
        # Navigate deeper
        current = slots
        for part in parts[:-1]:
            if isinstance(current, dict) and part in current:
                current = current[part]
            elif isinstance(current, dict):
                current[part] = {}
                current = current[part]
            else:
                return None, None, False
        return current, parts[-1], False

def get_slot_meta(data, slot_name):
    """Get or create slot_meta entry for a slot."""
    meta = data.setdefault("slot_meta", {})
    root = slot_name.split(".")[0]
    if root not in meta:
        meta[root] = {"updated_at": None, "accessed_at": None, "update_count": 0}
    return meta[root]

def update_accessed(data, slot_name):
    """Mark a slot as accessed."""
    m = get_slot_meta(data, slot_name)
    m["accessed_at"] = now_iso()

def update_modified(data, slot_name):
    """Mark a slot as modified."""
    m = get_slot_meta(data, slot_name)
    m["updated_at"] = now_iso()
    m["update_count"] = m.get("update_count", 0) + 1

def get_pruning_config(config):
    """Get pruning configuration with defaults."""
    defaults = {
        "stale_threshold_minutes": 30,
        "evict_threshold_minutes": 120,
        "array_limits": {
            "encoding_queue": 20,
            "sensory_buffer": 20,
            "micro_hypotheses": 30,
            "knowledge_debt": 15,
            "known_blockers": 10,
            "recent_violations": 5,
        },
        "item_stale_minutes": {
            "micro_hypotheses": 180,
            "sensory_buffer": 60,
            "ephemeral_observation": 60,
        },
        "protected_slots": ["known_blockers", "knowledge_debt"],
    }
    return config.get("working_memory_pruning", defaults)

# ---------------------------------------------------------------------------
# Schema gates
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------- 
# spark_capture entries are written by LLM worker Bodies following
# worker-loop SKILL.md Phase 3.5, whose documented shape is
# {goal_id, category, observation}. Measured 2026-08-16 over a live slot of
# 162 entries: 16 (9.9%) carried NO `observation` key while holding 511-2,686
# chars of real content under improvised names — `lesson` (4), `insight` (4),
# `summary` (3), and singly `findings`, `text`, `observed`, `body`, `finding`,
# `worker_note`, `action_hint`. Every reader keys on `observation`, so those
# entries read as blank and their learning was dropped with no error anywhere.
#
# WHY NORMALIZE AT THE WRITER AND NOT ADD A FALLBACK CHAIN TO EACH READER:
# guard-1565 (census first, fix the MINORITY spelling) — the schema
# (working-memory.md), the writer instruction (worker-loop SKILL.md) and the
# reader (aspirations-spark) ALL say `observation`, so this is not a
# reader/writer disagreement; it is write-time improvisation, and the minority
# is the improvised entry. guard-3970 — a fallback chain `a or b or c` is an
# ENUMERATION CLAIM that those are all the keys, which cannot hold against an
# LLM free to invent an 11th name tomorrow.
#
# So the rule below enumerates the CLOSED METADATA set the schema owns and
# treats every other substantial string as content. A fallback list would miss
# a new content-key name and DROP the observation (its miss fails toward
# silence); this enumeration promotes it — which is the right trade, since
# content keys are LLM-invented and open while metadata is schema-owned and
# closed. CORRECTED 2026-10-20 ( F2): the earlier wording claimed
# immunity 'by construction', but the enumeration is the DUAL of the guard-3970
# fallback it replaced, not its absence — a metadata key NOT in this set (a
# schema growth the enumeration does not see) is PROMOTED INTO `observation`
# and CORRUPTS the entry, the opposite of the fallback's drop. The pin
# test_live_producer_keys_are_enumerated in
# core/scripts/tests/test_spark_capture_normalize.py trips a test instead when
# the live producer's key set diverges from this set union {observation}.
_SPARK_CAPTURE_META_KEYS = frozenset({
    "goal_id", "category", "load_bearing", "sq_trigger", "_item_ts",
    # : `goal` is an improvised ROUTING key, not content. Measured
    # 2026-09-19/20 (zeta, alpha): 35 live entries carried `goal`
    # in place of `goal_id`, 4 of them with no `observation` at all — with
    # `goal` outside this set, a `goal` value >= _SPARK_CAPTURE_MIN_CONTENT on
    # such an entry would have been promoted INTO `observation` as content.
    # Listing it here closes that hazard; the alias step in the normalizer
    # below closes the routing gap (goal_id-keyed drain + batch selector).
    "goal",
    #  (progress note 2026-10-15, fourth finding): `source_goal` —
    # a live relay keyed its routing field under this name (see the normalizer
    # comment); outside this set a long `source_goal` value would be promoted
    # INTO `observation` as content, and the goal_id-or-goal drain matcher
    # could never subtract the entry. In lock-step with the daemon twin
    # (guard-742); pinned by test_live_producer_keys_are_enumerated.
    "source_goal",
    # : the flag stamped beside the sentinel goal_id on a key-less
    # entry. Enumerated so the promotion loop never treats it as content and the
    # key-set pin (test_live_producer_keys_are_enumerated) sees it as metadata.
    "unattributed",
    # : premise_carry — the goal-id of the origin whose defer premise
    # this spark entry carries. Enumerated so the promotion loop never treats it
    # as content and the key-set pin sees it as metadata. In lock-step with the
    # daemon twin (guard-742).
    "premise_carry",
})
_SPARK_CAPTURE_MIN_CONTENT = 40

# : the sentinel goal id stamped on a spark_capture entry that carries
# NO routing key. TWIN of mind_api/src/endpoints/wm_write.py::UNATTRIBUTED_GOAL_ID
# (guard-742): the bounded drain subtracts by goal id inside the write lock
# (guard-3881), so a key-less entry belongs to no batch forever. The sentinel is
# an ORDINARY goal id, so the replay batch selects it and the drain subtracts it
# with no change to the in-lock predicate. A constant, never a guess: no g-token
# is ever inferred from prose. `unattributed: true` records the missing key.
UNATTRIBUTED_GOAL_ID = "UNATTRIBUTED"


def _normalize_spark_capture_entry(item):
    """Promote an improvised content key into `observation`. Returns the key
    promoted from, or None if nothing was changed.

    Normalizes rather than refusing: a worker mid-close cannot recover from a
    rejected append, and losing the observation is the exact failure this
    exists to prevent. The provenance is recorded on the entry so a reader can
    see the promotion happened.

    Also aliases the improvised routing key (g-115-10421): a `goal` value with
    no `goal_id` beside it is a goal id written under the wrong name. The
    Phase 6.5 worker spark replay batches k GOALS per pass and
    wm-drain-goals.sh subtracts by `goal_id`, so an entry with no `goal_id`
    belongs to no batch: undrainable AND unreplayable. The alias is copied,
    never moved — the writer's key is kept, in the normalize-don't-refuse
    spirit of guard-4044 (never drop at write time) — and its provenance is
    recorded the same way. The return value stays the CONTENT key so callers'
    logging is unchanged.
    """
    if not isinstance(item, dict):
        return None
    #  (progress note 2026-10-15, fourth finding): `source_goal` is
    # the third routing alias. A live relay (for ) keyed its
    # routing field `source_goal` — neither `goal_id` nor `goal` — so it
    # belonged to no replay batch, wm-drain-goals.sh could not subtract it,
    # and it sat in the slot 7 days, re-derived by hand at every reducer spark
    # (six hand replays on record). With `source_goal` outside
    # _SPARK_CAPTURE_META_KEYS a long value on such an entry would ALSO have
    # been promoted INTO `observation` as content. `goal` still wins when both
    # are present (measured corpus behavior is unchanged); the provenance is
    # recorded the same way and the writer's key is kept.
    _goal = item.get("goal")
    _goal_src = "goal"
    if not (isinstance(_goal, str) and _goal.strip()):
        _goal = item.get("source_goal")
        _goal_src = "source_goal"
    if (not str(item.get("goal_id") or "").strip()
            and isinstance(_goal, str) and _goal.strip()):
        item["goal_id"] = _goal.strip()
        item["goal_id_normalized_from"] = _goal_src
    # : still no routing key after the aliases — stamp the sentinel so
    # the entry belongs to a drainable batch. Runs AFTER aliasing so it never
    # shadows a real `goal`/`source_goal` value, and BEFORE the observation
    # early-return so a key-less entry is stamped whether or not it has content.
    if (not str(item.get("goal_id") or "").strip()
            and not str(item.get("goal") or "").strip()):
        item["goal_id"] = UNATTRIBUTED_GOAL_ID
        item["unattributed"] = True
    if str(item.get("observation") or "").strip():
        return None  # canonical shape — nothing to do
    best_key, best_val = None, ""
    for k, v in item.items():
        if k == "observation" or k in _SPARK_CAPTURE_META_KEYS:
            continue
        if isinstance(v, str) and len(v.strip()) > len(best_val):
            best_key, best_val = k, v.strip()
    if best_key is None or len(best_val) < _SPARK_CAPTURE_MIN_CONTENT:
        return None
    item["observation"] = best_val
    item["observation_normalized_from"] = best_key
    return best_key


def _validate_knowledge_debt_entry(item):
    """Reject knowledge_debt entries with unresolvable node_keys.

    Valid forms:
      A) node_key resolves to a real _tree.yaml entry (string key)
      B) priority == "housekeeping" (debt is framework-scoped, not node-scoped)
      C) node_key is explicitly null AND reason is present

    See rb-248 and g-115-59. Rejects loudly rather than silently tagging —
    silent coercion would violate rb-215 single-source-of-truth.
    """
    priority = item.get("priority")
    node_key = item.get("node_key")
    reason = item.get("reason")

    if priority == "housekeeping":
        if not reason:
            print("ERROR: knowledge_debt housekeeping entry requires 'reason'", file=sys.stderr)
            sys.exit(1)
        return  # valid — housekeeping form

    if node_key is None:
        if not reason:
            print("ERROR: knowledge_debt entry with node_key=null requires 'reason'", file=sys.stderr)
            sys.exit(1)
        return  # valid — explicit null with reason

    if not isinstance(node_key, str) or not node_key.strip():
        print(f"ERROR: knowledge_debt node_key must be non-empty string or null, got {node_key!r}", file=sys.stderr)
        sys.exit(1)

    # Must resolve against _tree.yaml
    tree_path = WORLD_DIR / "knowledge" / "tree" / "_tree.yaml"
    try:
        with open(tree_path, encoding="utf-8") as f:
            tree = _yaml_safe_load(f, _SAFE_LOADER) or {}
    except OSError as e:
        print(f"ERROR: cannot read {tree_path} for knowledge_debt validation: {e}", file=sys.stderr)
        sys.exit(1)

    nodes = tree.get("nodes", {})
    if node_key not in nodes:
        print(
            f"ERROR: knowledge_debt node_key '{node_key}' does not resolve to a tree node.\n"
            f"       Valid forms: (A) real node_key from _tree.yaml, (B) priority='housekeeping' + reason,\n"
            f"       (C) node_key=null + reason. See core/config/conventions/working-memory.md.",
            file=sys.stderr,
        )
        sys.exit(1)

# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def cmd_set(args):
    """Set a slot value from stdin (JSON).

    Reads stdin OUTSIDE the WM lock (no I/O on WM yet), then acquires the
    advisory lock for the read-modify-write cycle on working-memory.yaml.
    g-115-206 — closes the race that surfaced as productivity-gate noise.

    rb-715 subdict-clobber gate (g-275-02): when slot == 'loop_state' and the
    incoming value is a dict, run loop_state_merge_gate.check() against the
    on-disk loop_state.signals subkeys. If incoming.signals would clobber
    bash-written subkeys (quiescence, goals_since_last_tree_update, etc.),
    refuse the write unless --override-merge-gate <justification> is passed.
    """
    raw = sys.stdin.read().strip()
    if not raw:
        print("ERROR: No input on stdin", file=sys.stderr)
        sys.exit(1)

    # Parse value — try JSON, fall back to scalar
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        # Treat as scalar string
        if raw == "null":
            value = None
        elif raw == "true":
            value = True
        elif raw == "false":
            value = False
        else:
            try:
                value = int(raw)
            except ValueError:
                try:
                    value = float(raw)
                except ValueError:
                    value = raw

    # : refuse non-dict-or-null writes to structured-dict slots.
    # Without this, a Python traceback piped via `echo "$(py -3 ... 2>&1)"`
    # falls through the scalar fallbacks above and lands as a 700+ char
    # string in loop_state, breaking productivity-gate / bump-counters /
    # compact-restore. The merge-gate below catches subdict-clobber
    # (rb-715) but pass-throughs non-dict, so this writer-side check is
    # the only structural defense against type-transition.
    if args.slot in STRUCTURED_DICT_SLOTS and value is not None and not isinstance(value, dict):
        shape = type(value).__name__
        preview = (raw[:80] + "...") if len(raw) > 80 else raw
        print(
            f"BLOCKED: structured-dict slot '{args.slot}' refuses non-dict-or-null "
            f"write (got {shape}, len={len(raw)}, prefix={preview!r})",
            file=sys.stderr,
        )
        sys.exit(1)
    # TWIN of the daemon's not_a_list_value refusal (wm_write.py set_slot) — keep in sync.
    if args.slot in LIST_ROW_SLOTS and value is not None and not isinstance(value, list):
        print(
            f"BLOCKED: '{args.slot}' holds a LIST of hand-off rows; a {type(value).__name__} "
            f"there is corruption every reader drops. Append a row: echo '<json-row>' | "
            f"wm-append.sh {args.slot}; reset it: printf '%s' '[]' | wm-set.sh {args.slot}; "
            f"a timestamp belongs in a last_* slot",
            file=sys.stderr,
        )
        sys.exit(1)

    # : initialized OUTSIDE the lock so the post-lock push can read it.
    _carrier_path = None

    with wm_lock():
        data = read_wm()
        if not data:
            #  self-heal: a missing or empty working-memory.yaml is
            # not a writer's failure mode — it is a fresh agent dir, a wiped
            # session, or a runner that called wm-set BEFORE wm-init had a
            # chance to fire. Seed the canonical empty-WM shape and proceed
            # with the requested set. The cmd_read counterpart already
            # returns {} exit 0 on empty WM; cmd_set previously diverged
            # by exit 1 (rb-748 / ), which made
            # fresh-eyes-cadence-check seed-stagger () fail-open
            # and fire all 4 sibling rituals simultaneously on a fresh dir.
            # cmd_append keeps the exit-1 behavior — array
            # writes against a missing WM are ambiguous (append-to-what?)
            # and the goal description scopes the self-heal to cmd_set only.
            data = _default_wm_data()

        parent, key, is_top = resolve_slot(data, args.slot)
        if parent is None:
            print(f"ERROR: Cannot resolve path '{args.slot}'", file=sys.stderr)
            sys.exit(1)

        # rb-715 subdict-clobber gate: only fires for top-level loop_state writes.
        # Subfield writes (e.g. loop_state.signals.quiescence) are bash-side
        # surgical updates by design — those are exactly what the gate protects.
        if args.slot == "loop_state":
            on_disk_loop_state = parent.get(key)
            override = getattr(args, "override_merge_gate", None)
            try:
                # Import via importlib because the module filename uses
                # hyphens (kebab-case is the project convention for *.py
                # under core/scripts/), which prevents `import loop_state_merge_gate`.
                import importlib.util
                gate_path = Path(__file__).resolve().parent / "loop-state-merge-gate.py"
                spec = importlib.util.spec_from_file_location("loop_state_merge_gate", gate_path)
                gate_mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(gate_mod)
                gate_result = gate_mod.check(value, on_disk_loop_state, override=override)
            except (ImportError, OSError, AttributeError) as e:
                # Fail-open on gate-load failure (don't block the loop on a broken gate)
                print(f"[loop-state-merge-gate] WARN: gate load failed ({e}) — fail-open", file=sys.stderr)
                gate_result = {"would_block": False, "reason": "gate load failed", "missing_subkeys": []}

            if gate_result.get("would_block"):
                print(f"BLOCKED: {gate_result['reason']}", file=sys.stderr)
                sys.exit(1)
            if gate_result.get("override_applied"):
                # Echo override to stderr for audit trail
                print(f"[loop-state-merge-gate] {gate_result['reason']}", file=sys.stderr)
            # : monotonic-counter preservation. When the gate floored
            # stale-lower top-level counters (goals_completed/productive_goals)
            # or unioned a subset counted_goals_this_session against the on-disk
            # committed state, write the PRESERVED value, not the raw incoming —
            # the Mechanism C backstop for the non-CAS collateral writers.
            if gate_result.get("counters_preserved"):
                value = gate_result.get("preserved_value", value)
                print(
                    f"[loop-state-merge-gate] preserved monotonic counters "
                    f"(g-115-1418): {gate_result.get('preserved_counters')}",
                    file=sys.stderr,
                )

        _before = parent.get(key) if isinstance(parent, dict) else None
        parent[key] = value

        if not is_top:
            update_modified(data, args.slot)

        write_wm(data)

        # : a whole-slot replace of a capture lane mirrors what it
        # CHANGED into this Body's carrier, as cmd_append does for an append, so
        # an in-place correction reaches the reducer through the priority lane.
        # Recorded INSIDE the lock, after the write, like cmd_append. TWIN of
        # wm_write.py::set_slot — the DAEMON one is the LIVE path (wm-set.sh is
        # daemon-only); this exists for parity.
        if args.slot in CAPTURE_SLOTS:
            try:
                import body_capture_carrier as _bcc
                _carrier_path = _bcc.record_slot_replace(
                    wm_path(), args.slot, _before, value)
            except Exception:  # noqa: BLE001 — never fail a WM set
                _carrier_path = None

    # Push OUTSIDE the lock, for the reason cmd_append gives.
    if _carrier_path is not None:
        try:
            import body_capture_carrier as _bcc
            _carrier_pushed = bool(_bcc.push(_carrier_path))
        except Exception:  # noqa: BLE001
            _carrier_pushed = False
        if not _carrier_pushed:
            print("[wm] carrier push did not deliver — the corrected load-bearing "
                  "capture entries are in the local carrier only and will reach "
                  "the reducer at the close-time full merge, not through the "
                  "priority lane.", file=sys.stderr)

def cmd_append(args):
    """Append an item to an array slot from stdin (JSON).

    Read-modify-write protected by wm_lock — see g-115-206.
    """
    raw = sys.stdin.read().strip()
    if not raw:
        print("ERROR: No input on stdin", file=sys.stderr)
        sys.exit(1)

    item = json.loads(raw)

    # Auto-add _item_ts
    if isinstance(item, dict):
        item["_item_ts"] = now_iso()

    # knowledge_debt schema gate (, rb-248): node_key must either resolve
    # to a real tree node OR the entry must tag itself as housekeeping. Brittle
    # placeholders like "multiple" or "tree_maintenance" produce false positives
    # in debt-closure matchers that use simple string containment.
    root_slot_for_validation = args.slot.split(".")[0]

    # : TWIN of the capture-shape refusal in the daemon
    # (mind_api/src/endpoints/wm_write.py::append_slot). The daemon is the LIVE
    # path -- the wrappers are daemon-only -- so this copy exists for parity,
    # exactly like the eviction counter and the carrier mirror below. Full
    # rationale and the 2026-08-27 measurement live in the daemon copy; the
    # short version: a non-dict capture entry is dropped SILENTLY by
    # worker_retrospective.index_captures before bucketing, so it is never
    # counted. Names every shape it catches, not just the array that motivated
    # it (guard-2680); container type is not element shape (guard-4813).
    if root_slot_for_validation in CAPTURE_SLOTS and not isinstance(item, dict):
        hint = ""
        if isinstance(item, list):
            hint = " (send each element of the array as its own append)"
        elif isinstance(item, str):
            hint = (" (wrap the text in an object, e.g. "
                    '{"goal_id": "...", "observation": "..."})')
        print(f"Error: capture slot {root_slot_for_validation!r} takes one JSON "
              f"OBJECT per append; got a top-level {type(item).__name__}. Every "
              f"non-dict entry is dropped silently by "
              f"worker_retrospective.index_captures before it is bucketed by "
              f"goal_id, so it is never counted and no consumer reads it. Pass "
              f"one object per append{hint}.", file=sys.stderr)
        sys.exit(1)

    # : `load_bearing` gates a DESTRUCTIVE operation (eviction
    # exemption) plus the carrier push, and every reader tests it for truthiness,
    # so a non-empty string silently counts as true while reading as prose in the
    # stored record. Measured: 18 non-boolean rows in the 24,620-row eviction
    # archive, all spark_capture, only 2 distinct strings re-archived 9x each.
    # REFUSED rather than normalized — full rationale in the daemon copy
    # (wm_write.py, the LIVE path per guard-742/547); the short version is that
    # nothing can infer whether the writer meant true or false, and guessing on a
    # destructive control is worse than a refusal the writer can fix in-turn.
    if root_slot_for_validation in CAPTURE_SLOTS and isinstance(item, dict):
        _lb = item.get("load_bearing")
        if _lb is not None and not isinstance(_lb, bool):
            print(f"Error: capture slot {root_slot_for_validation!r}: "
                  f"`load_bearing` must be a JSON boolean (true/false) or be "
                  f"omitted; got {type(_lb).__name__} {str(_lb)[:80]!r}. It is "
                  f"not a free-text field: it gates eviction-exemption and the "
                  f"carrier push, and every reader tests it for truthiness, so a "
                  f"non-empty string silently counts as true. If that text is an "
                  f"observation, put it in `observation` (or another content key) "
                  f"and set `load_bearing` to true or false.", file=sys.stderr)
            sys.exit(1)

    # : TWIN of mind_api/src/endpoints/wm_write.py (the live path); keep in sync.
    if root_slot_for_validation == "micro_hypotheses" and isinstance(item, dict):
        _conf = item.get("confidence")
        if _conf is not None and (isinstance(_conf, bool) or not isinstance(_conf, (int, float))):
            print(f"Error: micro_hypotheses `confidence` must be a JSON number or be omitted; got "
                  f"{type(_conf).__name__} {str(_conf)[:40]!r}. Append the number (0.85, not \"0.85\").",
                  file=sys.stderr)
            sys.exit(1)

    if root_slot_for_validation == "knowledge_debt" and isinstance(item, dict):
        _validate_knowledge_debt_entry(item)

    # : TWIN of mind_api/src/endpoints/wm_write.py (the live path); keep in sync.
    if args.slot == "knowledge_debt":
        if not isinstance(item, dict):
            print("ERROR: knowledge_debt entries must be JSON objects (node_key, reason, priority); "
                  f"got {type(item).__name__} (g-115-7026)", file=sys.stderr)
            sys.exit(1)
        if not item.get("created"):
            item["created"] = item["_item_ts"]

    # : promote improvised content keys into `observation` BEFORE the
    # entry is persisted, so every downstream reader sees the canonical shape.
    if root_slot_for_validation == "spark_capture" and isinstance(item, dict):
        _promoted = _normalize_spark_capture_entry(item)
        if _promoted:
            print(f"[wm-append] spark_capture: promoted '{_promoted}' -> "
                  f"'observation' (g-115-7795)", file=sys.stderr)

    # : initialized OUTSIDE the lock so the post-lock push below can
    # read it on every path — the same NameError trap the _evicted counter
    # documents in the daemon twin.
    _carrier_path = None
    # : twin of the daemon's `_evicted_relays_carried` — how many
    # evicted victims were unflagged sq-013 relays mirrored into the carrier.
    _relays_carried = 0
    #  F6: three-valued, None meaning "no carrier write was attempted".
    # See the daemon twin in wm_write.py::append_slot for why None must stay
    # distinct from False. NOTE the shapes differ BY CONSTRUCTION and that is not
    # a parity break: the daemon returns a JSON response a caller parses, while
    # this path has no response object and prints diagnostics to stderr — and the
    # eviction notice below is emitted INSIDE the lock, before the push has run,
    # so the value cannot ride along in it. What guard-2323 requires here is the
    # LOGIC (assign the return; never a bare statement), which is what this does.
    _carrier_pushed = None

    with wm_lock():
        data = read_wm()
        if not data:
            print("ERROR: Working memory not initialized. Run wm-init.sh first.", file=sys.stderr)
            sys.exit(1)

        parent, key, is_top = resolve_slot(data, args.slot)
        if parent is None:
            print(f"ERROR: Cannot resolve path '{args.slot}'", file=sys.stderr)
            sys.exit(1)

        arr = parent.get(key)
        # : refuse BEFORE minting the lane below. TWIN of the daemon
        # copy in wm_write.py::append_slot (the LIVE path, guard-742).
        _refusal = unknown_lane_refusal(args.slot, arr is not None)
        if _refusal:
            print(f"ERROR: {_refusal}", file=sys.stderr)
            sys.exit(1)
        if arr is None:
            parent[key] = []
            arr = parent[key]
        # SELF-HEAL the int-in-LIST-slot collision — TWIN of the daemon
        # mind_api/src/endpoints/wm_write.py append (the LIVE path, guard-742);
        # keep in sync. The TOP-LEVEL goals_completed_this_session is a LIST of
        # hand-off rows; an int there is the loop_state counter's NAME leaking
        # into the wrong key (2026-08-16, worker-loop Phase 4b outage — 3 of 3
        # forked Bodies checked). An int carries no rows, so it is always
        # corruption: heal to [] loudly and continue. Widened to ANY scalar
        # 2026-08-30 (a wm-set of a timestamp string, 36 of 51 sessions, 39 h
        # of refused closes on a live deployment). Scoped to LIST_ROW_SLOTS.
        _healed_int = None
        if is_top and key in LIST_ROW_SLOTS and arr is not None and not isinstance(arr, list):
            _healed_int = arr
            parent[key] = []
            arr = parent[key]
            print(f"WARN: 'goals_completed_this_session' was {type(_healed_int).__name__}:"
                  f"{_healed_int} (a counter's name or a last_*-style stamp written into "
                  f"the top-level hand-off LIST); reset to [] before appending — find the writer",
                  file=sys.stderr)
        if not isinstance(arr, list):
            print(f"ERROR: '{args.slot}' is {type(arr).__name__}, not a list", file=sys.stderr)
            sys.exit(1)

        # knowledge_debt UPSERT-BY-node_key (, 2026-08-06). The reflect
        # tree-lint (reflect/SKILL.md, "stale-high-retrieval") re-flags the TOP 5
        # nodes by retrieval_count on every maintain pass, and that set is stable
        # by construction — a high-retrieval node stays high-retrieval. Appending
        # blind made the slot re-record the same nodes each scan: measured 10
        # entries for 5 distinct node_keys across 3 scans, against a limit of 15.
        # At saturation the FIFO eviction below drops the OLDEST entries, which
        # under that duplication are re-recordings of nodes still present — so
        # the slot can never hold more than ~5 distinct nodes, and genuine debt
        # from the OTHER writers is evicted within ~3 scans. That silent loss is
        # exactly what  ("prevents data loss") exists to stop.
        #
        # Enforced HERE, not as a "skip if already present" line in the skill
        # pseudocode: rb-121 — LLM template instructions are insufficient for
        # structural constraints, they need code-level enforcement. This sits
        # beside the existing _validate_knowledge_debt_entry gate ( /
        # rb-248), the precedent for slot-specific enforcement on this store.
        #
        # Upsert, not skip: the newest scan carries fresher retrieval_count /
        # days_since_update, so replacing in place keeps the better measurement.
        # Position is preserved so the entry keeps its original _item_ts ordering
        # for eviction — a node that keeps re-flagging must not indefinitely
        # renew its own priority over older, never-serviced debt.
        # SELF-HEALING (fresh-eyes-code, same day): collapse ALL matches, not
        # just the first. The first version replaced the first match and broke,
        # which prevents NEW duplicates but never converges a slot that ALREADY
        # holds them — it refreshes one twin and leaves the other pinning an
        # eviction slot forever. My own slot only converged because I cleaned it
        # by hand; any slot still duplicated when this ships would stay that way
        # permanently. Collapsing on write makes the first append after the fix
        # heal the slot, with no migration step.
        _upserted = False
        if root_slot_for_validation == "knowledge_debt" and isinstance(item, dict):
            _nk = item.get("node_key")
            if _nk:
                _matches = [_i for _i, _e in enumerate(arr)
                            if isinstance(_e, dict) and _e.get("node_key") == _nk]
                if _matches:
                    # Keep the OLDEST match's _item_ts: a node that keeps
                    # re-flagging must not renew its own eviction priority over
                    # older, never-serviced debt.
                    _oldest = min(
                        (arr[_i].get("_item_ts") for _i in _matches
                         if arr[_i].get("_item_ts")),
                        default=item.get("_item_ts"),
                    )
                    item["_item_ts"] = _oldest
                    arr[_matches[0]] = item
                    for _i in reversed(_matches[1:]):
                        arr.pop(_i)
                    _upserted = True
        # spark_capture EXACT-DUPLICATE SKIP (, foxtrot datum
        # 2026-11-15): one relay sat in the slot five times under five _item_ts
        # stamps, which defeats a whole-record comparison. Keyed on (goal_id,
        # observation, sq_trigger), spark_capture only (sensory_buffer repeats
        # carry signal). A byte-identical copy is not re-added; a load_bearing
        # flag on the new one is kept on the held one.
        # TWIN of mind_api/src/endpoints/wm_write.py append_slot, the LIVE path.
        if (not _upserted and root_slot_for_validation == "spark_capture"
                and isinstance(item, dict)):
            _obs = item.get("observation")
            if isinstance(_obs, str) and _obs.strip() and item.get("goal_id"):
                for _e in arr:
                    if (isinstance(_e, dict)
                            and _e.get("goal_id") == item.get("goal_id")
                            and _e.get("observation") == _obs
                            and _e.get("sq_trigger") == item.get("sq_trigger")):
                        if item.get("load_bearing") and not _e.get("load_bearing"):
                            _e["load_bearing"] = True
                        _upserted = True
                        break
        if not _upserted:
            arr.append(item)

        # Enforce array limits
        config = read_config()
        pruning = get_pruning_config(config)
        limits = pruning.get("array_limits", {})
        root_slot = args.slot.split(".")[0]
        limit = limits.get(root_slot)
        # Remove oldest items (those without _item_ts first, then by _item_ts),
        # but EVICT UNFLAGGED BEFORE LOAD-BEARING (). Mirror of the
        # daemon key in wm_write.py::append_slot — keep the two identical.
        # The sort+pop itself now lives in enforce_slot_limit () so the
        # merge path can apply the SAME policy instead of growing a second copy.
        # : `item=` is the entry THIS call just added; the helper never
        # picks it as its own eviction victim -- see the TWIN in
        # wm_write.py::append_slot for the measurement and the full rationale.
        # That daemon copy is the LIVE path (wrappers are daemon-only), so an
        # edit here alone would be inert at runtime; both halves must move
        # together (guard-742/547, the  bug class).
        # : on a worker Body WM a capture victim is archived beside the
        # WM BEFORE it is popped (see archive_evicted_capture_local). None = no
        # archive applies to this append — a different fact from 0 archived.
        # TWIN of the daemon loop in wm_write.py::append_slot, the LIVE path.
        _archived = None
        _may_evict = None
        _protect = None
        _archive_kept = False
        if limit and len(arr) > limit and root_slot in CAPTURE_SLOTS:
            try:
                import body_capture_carrier as _bcc
                _is_body_wm = _bcc.split_body_wm_path(wm_path())[0] is not None
            except Exception:  # noqa: BLE001 — classification never fails an append
                _is_body_wm = False
            if _is_body_wm:
                _archived = 0
                _archive_file = wm_path().parent / CAPTURE_EVICTION_ARCHIVE
                # : the archive above has no reader (nothing replays
                # it; the reducer's merge reads only the Body WM), so a victim it
                # holds is on file, NOT delivered. An UNFLAGGED entry of a goal
                # this Body worked is the reducer's to read at close and exists
                # nowhere else (the carrier mirrors flagged entries only,
                # guard-6181; the one exception is an sq-013 relay, carried as it
                # is evicted, ): it is protected from eviction while
                # the lane is under EVICTION_ARCHIVE_CEILING x its cap, then the
                # bound wins.
                # : "worked" is every goal in the claim ledger (in
                # flight, released with progress, or completed) plus the rows of
                # `goals_completed_this_session`. That list is written AFTER a
                # close, so on its own it left a unit's first capture, and every
                # capture of a unit released with progress, as the first victims.
                # Per-WINDOW, not per-call (guard-4236): membership is a property
                # of the entry and of the ledger and list, so it holds on every
                # later append. A ledger that cannot be read adds nothing: the
                # policy is then the hand-off rows alone. TWIN of the daemon loop
                # in wm_write.py::append_slot, the LIVE path.
                _worked = set()
                _worked.add("worker-stop")  # : the stop relay writes under the session-level goal id worker-stop (worker-relay.md), which no claim ledger holds, so its notes were the first victims of the very append that relays the next one.
                _rows = data.get("goals_completed_this_session")
                for _r in (_rows if isinstance(_rows, list) else []):
                    _g = _r.get("goal_id") if isinstance(_r, dict) else _r
                    if isinstance(_g, str):
                        _worked.add(_g)
                try:
                    _worked.update((wm_path().parent / BODY_CLAIMS_LEDGER)
                                   .read_text(encoding="utf-8").split())
                except (OSError, ValueError):
                    pass

                def _protect(entry):
                    if len(arr) > limit * EVICTION_ARCHIVE_CEILING:
                        return False
                    if not isinstance(entry, dict) or entry.get("load_bearing"):
                        return False
                    _g = entry.get("goal_id")
                    return isinstance(_g, str) and _g in _worked

                def _carry(victim):
                    # : TWIN of the carry in wm_write.py::append_slot,
                    # the LIVE path. Called only for a victim about to be popped.
                    # The helper declines all but an unflagged sq-013 relay, which
                    # it mirrors into the carrier as a flagged copy so the reducer
                    # can read it; the archive copy stays a record. `_carrier_path`
                    # is what the post-lock push keys on.
                    nonlocal _carrier_path, _relays_carried
                    _rp = _bcc.record_evicted_relay(wm_path(), root_slot, victim)
                    if _rp is not None:
                        _carrier_path = _rp
                        _relays_carried += 1

                def _may_evict(victim):
                    nonlocal _archived, _archive_kept
                    if archive_evicted_capture_local(_archive_file, root_slot,
                                                     victim, "append_array_limit"):
                        _archived += 1
                        _carry(victim)
                        return True
                    # Keep an unarchivable victim, until the ceiling says the
                    # lane has grown far enough that the bound must win.
                    if len(arr) > limit * EVICTION_ARCHIVE_CEILING:
                        _carry(victim)
                        return True
                    _archive_kept = True
                    return False
        elif limit and len(arr) > limit and root_slot == "knowledge_debt":
            # , the cap-eviction half: TWIN of the knowledge_debt branch
            # in wm_write.py::append_slot, the LIVE path (wrappers are daemon-only,
            # so an edit here alone is inert at runtime: guard-742). A debt row
            # popped at the cap (guard-7701) left no trace; it now gets the archive
            # the capture lanes have. Beside the WM on a Body WM; on the agent-wide
            # WM in sessions/, never beside the WM (see the block above
            # EVICTION_ARCHIVE_CEILING). No relay, protection or carry: those are
            # capture concepts.
            try:
                import body_capture_carrier as _bcc
                _is_body_wm = _bcc.split_body_wm_path(wm_path())[0] is not None
            except Exception:  # noqa: BLE001 — classification never fails an append
                _is_body_wm = False
            _archive_file = ((wm_path().parent if _is_body_wm
                              else wm_path().parent.parent / SESSIONS_DIRNAME)
                             / CAPTURE_EVICTION_ARCHIVE)
            _archived = 0
            try:
                _archive_file.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass  # the append then fails, and the victim is KEPT

            def _may_evict(victim):
                nonlocal _archived, _archive_kept
                if archive_evicted_capture_local(_archive_file, root_slot,
                                                 victim, "append_array_limit"):
                    _archived += 1
                    return True
                # Keep an unarchivable victim, until the ceiling says the lane
                # has grown far enough that the bound must win.
                if len(arr) > limit * EVICTION_ARCHIVE_CEILING:
                    return True
                _archive_kept = True
                return False
        _evicted = enforce_slot_limit(arr, limit, item=item, may_evict=_may_evict,
                                      protect=_protect)
        _deferred = len(arr) - limit if limit and len(arr) > limit else 0
        # Why the lane is over cap: the archive write failed, else every candidate
        # was protected. One reason per call: the loop stops at the first deferral.
        _deferred_reason = (None if not _deferred else
                            "archive_failed" if _archive_kept else "readable_protected")
        if _evicted:
            # : mirror of the daemon counter in wm_write.py::append_slot.
            # The DAEMON copy is the live one (wrappers are daemon-only), so this
            # exists for parity — pinned by the shared-constants parity test, which
            # is what makes forgetting one half loud instead of silent.
            # TOP-LEVEL, not slot_meta: body-merge merges slot_meta reducer-wins, so
            # a counter there is dropped at generalize-down.
            _ev = data.get("capture_evictions")
            if not isinstance(_ev, dict):
                _ev = {}
                data["capture_evictions"] = _ev
            _prev = _ev.get(root_slot)
            _ev[root_slot] = (_prev if isinstance(_prev, int) else 0) + _evicted

        if not is_top:
            update_modified(data, args.slot)

        write_wm(data)
        # : mirror a LOAD-BEARING capture into this Body's carrier so
        # capture_fast_lane can reach it from ANOTHER box (sessions/ is
        # sync-excluded and machine-local, so the lane could otherwise only ever
        # see same-box Bodies). WORLD-rooted since  — the
        # session/-rooted destination this comment used to name was inside the
        # own-cloud claim fence. No `world_dir` here on purpose: this is the CLI
        # path, where the `_paths` lookup IS the sanctioned resolution; the
        # daemon twin must pass ctx.paths.world. Local append INSIDE the lock
        # so carrier order matches WM order. TWIN of the daemon copy in
        # wm_write.py::append_slot — the DAEMON one is the LIVE path
        # (wrappers are daemon-only); this exists for parity, same as the
        # eviction counter above.
        if (root_slot_for_validation in CAPTURE_SLOTS
                and isinstance(item, dict) and item.get("load_bearing")):
            try:
                import body_capture_carrier as _bcc
                # `or _carrier_path`: keep the path an evicted relay set above
                # (); both name this Body's one carrier file.
                _carrier_path = _bcc.record_local(
                    wm_path(), root_slot_for_validation, item) or _carrier_path
            except Exception:  # noqa: BLE001 — never fail a WM append
                pass
        if _evicted or _deferred:
            _out = {"ok": True, "slot": args.slot, "evicted": _evicted,
                    "evicted_archived": _archived, "eviction_deferred": _deferred,
                    "eviction_deferred_reason": _deferred_reason,
                    "evicted_relays_carried": _relays_carried}
            if _healed_int is not None:
                _out["healed_from"] = f"{type(_healed_int).__name__}:{_healed_int}"
            print(json.dumps(_out),
                  file=sys.stderr)

    # Push OUTSIDE the lock: this is a network round trip and wm_lock is
    # stale-bounded, so holding it here would let a slow store look like a
    # crashed writer. A failed push self-heals — the next append re-pushes the
    # WHOLE carrier file, not a delta.
    if _carrier_path is not None:
        try:
            import body_capture_carrier as _bcc
            # ASSIGN, never a bare statement (guard-5324) — the twin of the
            # daemon change. push() swallows its transport failure and returns a
            # bool, so discarding it left a total delivery failure
            # byte-indistinguishable from total success. True means the store
            # write returned without raising: an ATTEMPT, not a verified
            # delivery (only an authoritative read-back settles presence).
            _carrier_pushed = bool(_bcc.push(_carrier_path))
        except Exception:  # noqa: BLE001
            _carrier_pushed = False
    if _carrier_pushed is False:
        # Say it POSITIVELY and once, rather than leaving the caller to infer
        # health from the absence of the carrier's own once-per-process line.
        print("[wm] carrier push did not deliver — this load-bearing capture "
              "entry is in the local carrier only and will reach the reducer "
              "at the close-time full merge, not through the priority lane.",
              file=sys.stderr)
    # : TWIN of the daemon's `warning` (wm_write.py::append_slot, the
    # LIVE path). An unflagged sq-013 relay on a Body WM waits for the Body to
    # close; say so while the writer can still flag it.
    if (root_slot_for_validation == "spark_capture" and isinstance(item, dict)
            and item.get("sq_trigger") == "sq-013" and not item.get("load_bearing")):
        try:
            import body_capture_carrier as _bcc
            _warn_body = _bcc.split_body_wm_path(wm_path())[0] is not None
        except Exception:  # noqa: BLE001 - classification never fails an append
            _warn_body = False
        if _warn_body:
            print(f"[wm] {UNFLAGGED_RELAY_WARNING}", file=sys.stderr)
    # : TWIN of the daemon's `warning` (wm_write.py::append_slot). An
    # unflagged hyp_capture entry on a Body WM is hypothesis evidence the reducer
    # never receives before close: the carrier mirrors load_bearing entries only.
    # MEASURED 2026-11-25: the carrier of the Body that worked  held
    # 100 records and ONE hyp_capture while six were written. Say so while the
    # writer can still flag it.
    if (root_slot_for_validation == "hyp_capture" and isinstance(item, dict)
            and not item.get("load_bearing")):
        try:
            import body_capture_carrier as _bcc
            _warn_body = _bcc.split_body_wm_path(wm_path())[0] is not None
        except Exception:  # noqa: BLE001 - classification never fails an append
            _warn_body = False
        if _warn_body:
            print(f"[wm] {UNFLAGGED_HYP_CAPTURE_WARNING}", file=sys.stderr)

def cmd_clear(args):
    """Clear (null out) a slot. RMW protected by wm_lock — see ."""
    with wm_lock():
        data = read_wm()
        if not data:
            print("ERROR: Working memory not initialized.", file=sys.stderr)
            sys.exit(1)

        parent, key, is_top = resolve_slot(data, args.slot)
        if parent is None:
            print(f"ERROR: Cannot resolve path '{args.slot}'", file=sys.stderr)
            sys.exit(1)

        # Clear to [] if currently a list, None otherwise — handles both
        # slot arrays (known_blockers) and top-level arrays (encoding_queue)
        current_val = parent.get(key) if isinstance(parent, dict) else None
        root_slot = args.slot.split(".")[0]
        if isinstance(current_val, list) or root_slot in ARRAY_SLOTS:
            parent[key] = []
        else:
            parent[key] = None

        if not is_top:
            update_modified(data, args.slot)

        write_wm(data)

def cmd_ages(args):
    """Report slot ages (minutes since last update/access)."""
    data = read_wm()
    if not data:
        if args.json:
            print("{}")
        else:
            print("Working memory not initialized.")
        return

    now = datetime.now()
    meta = data.get("slot_meta", {})
    slots = data.get("slots", {})
    result = {}

    for slot_name in slots:
        m = meta.get(slot_name, {})
        updated = m.get("updated_at")
        accessed = m.get("accessed_at")
        update_count = m.get("update_count", 0)

        mins_since_update = None
        mins_since_access = None
        if updated:
            try:
                dt = datetime.fromisoformat(updated)
                mins_since_update = int((now - dt).total_seconds() / 60)
            except (ValueError, TypeError):
                pass
        if accessed:
            try:
                dt = datetime.fromisoformat(accessed)
                mins_since_access = int((now - dt).total_seconds() / 60)
            except (ValueError, TypeError):
                pass

        # Count items for array slots
        slot_val = slots.get(slot_name)
        item_count = len(slot_val) if isinstance(slot_val, list) else None

        result[slot_name] = {
            "minutes_since_update": mins_since_update,
            "minutes_since_access": mins_since_access,
            "update_count": update_count,
            "item_count": item_count,
        }

    if args.json:
        print(json.dumps(result, ensure_ascii=False, default=str))
    else:
        for name, info in result.items():
            upd = f"{info['minutes_since_update']}m" if info['minutes_since_update'] is not None else "never"
            acc = f"{info['minutes_since_access']}m" if info['minutes_since_access'] is not None else "never"
            items = f", {info['item_count']} items" if info['item_count'] is not None else ""
            print(f"  {name}: updated {upd} ago, accessed {acc} ago, {info['update_count']} writes{items}")

def cmd_prune(args):
    """Mid-session pruning based on config thresholds.

    RMW protected by wm_lock — see g-115-206. Prune touches every slot, so
    a concurrent wm-set from any source could clobber pruning output (or
    vice versa) without the lock.
    """
    with wm_lock():
        _do_prune(args)

def _do_prune(args):
    data = read_wm()
    if not data:
        print("Working memory not initialized.", file=sys.stderr)
        sys.exit(1)

    config = read_config()
    pruning = get_pruning_config(config)
    now = datetime.now()
    meta = data.get("slot_meta", {})
    slots = data.get("slots", {})
    protected = set(pruning.get("protected_slots", []))
    report = {"pruned_items": [], "stale_slots": [], "evicted_slots": []}

    stale_mins = pruning.get("stale_threshold_minutes", 30)
    evict_mins = pruning.get("evict_threshold_minutes", 120)
    item_stale = pruning.get("item_stale_minutes", {})
    limits = pruning.get("array_limits", {})

    for slot_name, slot_val in list(slots.items()):
        m = meta.get(slot_name, {})
        updated_str = m.get("updated_at")

        mins_since = None
        if updated_str:
            try:
                dt = datetime.fromisoformat(updated_str)
                mins_since = (now - dt).total_seconds() / 60
            except (ValueError, TypeError):
                pass

        # Flag stale slots
        if mins_since is not None and mins_since > stale_mins:
            report["stale_slots"].append({
                "slot": slot_name,
                "minutes_stale": int(mins_since),
            })

        # Evict stale scalar slots (non-protected, non-array, non-map,
        # non-cadence-tracker). Cadence trackers are stale BY DESIGN — fire
        # every N goals or N hours; eviction destroys cadence memory and
        # causes duplicate firings. See CADENCE_TRACKER_PATTERNS above.
        if (slot_name not in protected
                and slot_name not in ARRAY_SLOTS
                and slot_name not in MAP_SLOTS
                and not _is_cadence_tracker(slot_name)
                and slot_val is not None
                and mins_since is not None
                and mins_since > evict_mins):
            if not args.dry_run:
                slots[slot_name] = None
                update_modified(data, slot_name)
            report["evicted_slots"].append({
                "slot": slot_name,
                "minutes_stale": int(mins_since),
            })

        # Array item pruning
        if isinstance(slot_val, list) and slot_name in item_stale:
            max_age = item_stale[slot_name]
            to_remove = []
            for i, item in enumerate(slot_val):
                if not isinstance(item, dict):
                    continue
                ts = item.get("_item_ts")
                if not ts:
                    continue
                try:
                    dt = datetime.fromisoformat(ts)
                    age_mins = (now - dt).total_seconds() / 60
                except (ValueError, TypeError):
                    continue
                if age_mins > max_age:
                    # Protected slots: only prune resolved items
                    if slot_name in protected:
                        if slot_name == "known_blockers" and item.get("resolution") is not None:
                            to_remove.append(i)
                        elif slot_name == "knowledge_debt" and item.get("resolved"):
                            to_remove.append(i)
                    else:
                        # For micro_hypotheses: only prune resolved ones by age
                        if slot_name == "micro_hypotheses" and item.get("outcome") is not None:
                            to_remove.append(i)
                        elif slot_name != "micro_hypotheses":
                            to_remove.append(i)

            for i in reversed(to_remove):
                removed = slot_val.pop(i)
                report["pruned_items"].append({
                    "slot": slot_name,
                    "item_summary": evicted_summary(removed),
                    "reason": "item_stale",
                })

            if to_remove and not args.dry_run:
                update_modified(data, slot_name)

        # Array size cap enforcement
        if isinstance(slot_val, list) and slot_name in limits:
            limit = limits[slot_name]
            if len(slot_val) > limit:
                # : DELIBERATELY pure FIFO — do NOT "unify" this with
                # enforce_slot_limit despite that helper being the declared
                # SSOT for the APPEND path. Measured on this twin: the shared
                # policy evicts UNFLAGGED first, and unflagged == UNDELIVERED
                # for a Body that has not closed (the fast lane mirrors only
                # flagged entries), so unifying loses undelivered captures FIFO
                # keeps. limit=10, floor=2, undelivered lost FIFO vs shared:
                # 8F+4U 0 vs 2; 4F+8U 0 vs 2; 2F+10U 0 vs 2; 10F+2U 0 vs 0;
                # unflagged-older 2 vs 2. Never better, worse in 4 of 5.
                # TWIN of mind_api/src/endpoints/wm_write.py, the LIVE path
                # (guard-742/2323) — keep in sync.
                _n = 0
                slot_val.sort(key=lambda x: x.get("_item_ts", "0000") if isinstance(x, dict) else "0000")
                # ARCHIVE BEFORE DELETE (), BATCHED ().
                # The victims are the FIFO head: the sort above IS the ordering
                # guarantee, so slicing [:excess] is exactly the set the old
                # one-at-a-time loop popped, in the same order.
                # NOW ALL-OR-NOTHING. The per-row loop could archive k rows and
                # fail on k+1, leaving a half-archived batch for someone to reason
                # about; one batched write either lands or raises, so on failure
                # NOTHING is popped, the cap stays exceeded (recoverable, and
                # reported right here) and the full excess is what gets reported.
                # WHY BATCHED: the singular archive re-PUTs the ENTIRE object per
                # row under a whole-object-PUT backend, so N evictions cost N full
                # PUTs of a growing file (guard-6134/guard-6904; measured 4,829
                # versions / 231.3 GiB in one day on this sink). This divides the
                # PUT COUNT, NOT the PUT SIZE — a discount, not a bound.
                _victims = slot_val[:len(slot_val) - limit]
                _archived_ok = True
                if _victims and slot_name in CAPTURE_SLOTS and not args.dry_run:
                    _archived_ok = archive_evicted_captures(
                        AGENT_DIR, slot_name, _victims, "array_limit")
                    if not _archived_ok:
                        report.setdefault("archive_failures", []).append({
                            "slot": slot_name,
                            "kept_over_cap": len(slot_val) - limit,
                            "reason": "archive_failed_entries_kept",
                        })
                if _archived_ok:
                    del slot_val[:len(_victims)]
                    _n = len(_victims)
                    for removed in _victims:
                        report["pruned_items"].append({
                            "slot": slot_name,
                            "item_summary": evicted_summary(removed),
                            "reason": "array_limit",
                        })
                if not args.dry_run:
                    # Persist the tally — this path recorded evictions only into
                    # the transient `report`, invisible to capture_evictions.
                    if _n:
                        _ev = data.get("capture_evictions")
                        if not isinstance(_ev, dict):
                            _ev = {}
                            data["capture_evictions"] = _ev
                        _prev = _ev.get(slot_name)
                        _ev[slot_name] = (_prev if isinstance(_prev, int) else 0) + _n
                    update_modified(data, slot_name)

    # Also check encoding_queue (top-level)
    eq = data.get("encoding_queue", [])
    eq_limit = limits.get("encoding_queue", 20)
    if isinstance(eq, list) and len(eq) > eq_limit:
        eq.sort(key=lambda x: x.get("_item_ts", "0000") if isinstance(x, dict) else "0000")
        while len(eq) > eq_limit:
            removed = eq.pop(0)
            report["pruned_items"].append({
                "slot": "encoding_queue",
                "item_summary": evicted_summary(removed),
                "reason": "array_limit",
            })

    if not args.dry_run:
        write_wm(data)

    print(json.dumps(report, ensure_ascii=False, default=str))

def cmd_init(args):
    """Initialize working memory from template.

    Lock-protected (g-115-206): pure write, but a concurrent wm-set could
    otherwise clobber init or vice versa during the rare window where init
    fires while the loop is starting another writer.
    """
    data = _default_wm_data()
    slot_count = len(data.get("slots", {}))

    with wm_lock():
        write_wm(data)
    print(f"Working memory initialized with {slot_count} slots.")

def cmd_reset(args):
    """Reset working memory to template state. Preserves SESSION_IDENTITY_FIELDS.

    RMW protected by wm_lock — see g-115-206. The read of `existing` for
    identity-field preservation must happen INSIDE the same lock as the
    write, otherwise a concurrent writer's update to those fields could
    be observed-then-clobbered.
    """
    data = _default_wm_data()
    slot_types = data.get("slots", {}).keys()

    with wm_lock():
        existing = read_wm()
        preserved = []
        for k in SESSION_IDENTITY_FIELDS:
            v = existing.get(k)
            if v is not None:
                data[k] = v
                preserved.append(k)

        # : top-level NON-identity survivors. Same read-inside-the-lock
        # requirement as the identity loop above.
        preserved_top_level = []
        for k in RESET_SURVIVING_TOP_LEVEL:
            v = existing.get(k)
            if v is not None:
                data[k] = v
                preserved_top_level.append(k)

        # Preserve cadence-tracker slots — they hold "last X fired at"
        # timestamps that drive iteration cadences (last_felt_sense_checkin,
        # last_strategic_scan, etc). Eviction at reset causes duplicate
        # firings the next time their gate evaluates. Mirrors the cadence-
        # tracker exemption in maintain prune (see _is_cadence_tracker and
        # the _is_cadence_tracker check in _do_prune). Iterates existing
        # slots (not slot_types) because cadence-trackers are typically
        # added dynamically and may not appear in slot_types config.
        # RESET_SURVIVING_SLOTS members survive the same way — their reader
        # runs AFTER this reset by design ().
        existing_slots = existing.get("slots", {})
        existing_meta = existing.get("slot_meta", {})
        cadence_preserved = []
        surviving_preserved = []
        for slot_name, slot_val in existing_slots.items():
            is_cadence = _is_cadence_tracker(slot_name)
            if (is_cadence or slot_name in RESET_SURVIVING_SLOTS) and slot_val is not None:
                data["slots"][slot_name] = slot_val
                if slot_name in existing_meta:
                    data["slot_meta"][slot_name] = existing_meta[slot_name]
                (cadence_preserved if is_cadence else surviving_preserved).append(slot_name)

        write_wm(data)
    status_parts = []
    if preserved:
        status_parts.append(", ".join(sorted(preserved)))
    if cadence_preserved:
        status_parts.append(f"{len(cadence_preserved)} cadence trackers")
    if surviving_preserved:
        status_parts.append("reset-surviving: " + ", ".join(sorted(surviving_preserved)))
    if preserved_top_level:
        status_parts.append("top-level: " + ", ".join(sorted(preserved_top_level)))
    if status_parts:
        print(f"Working memory reset to template state ({len(slot_types)} slots; preserved: {'; '.join(status_parts)}).")
    else:
        print(f"Working memory reset to template state ({len(slot_types)} slots).")

def cmd_clear_identity(args):
    """Clear SESSION_IDENTITY_FIELDS. Authorized caller: /stop graceful-stop D4.5.

    RMW protected by wm_lock — see g-115-206.
    """
    with wm_lock():
        data = read_wm()
        if not data:
            print("Working memory not initialized; nothing to clear.")
            return
        cleared = []
        for k in SESSION_IDENTITY_FIELDS:
            if data.get(k) is not None:
                data[k] = None
                cleared.append(k)
        if not cleared:
            print("Session-identity fields already clear.")
            return
        write_wm(data)
    print(f"Cleared session-identity fields: {', '.join(sorted(cleared))}.")

# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description="Working memory access layer")
    sub = parser.add_subparsers(dest="command", required=True)

    # --- set ---
    p_set = sub.add_parser("set", help="Set a slot value (JSON from stdin)")
    p_set.add_argument("slot", help="Slot path (e.g. 'active_context', 'active_context.retrieval_manifest')")
    p_set.add_argument(
        "--override-merge-gate",
        default=None,
        help="rb-715 subdict-clobber gate override. Pass a justification string "
             "(e.g. 'session boundary signal reset') to bypass the merge gate "
             "when intentionally clearing on-disk loop_state.signals subkeys. "
             "Each override is appended to world/loop-state-merge-overrides.jsonl.",
    )

    # --- append ---
    p_app = sub.add_parser("append", help="Append item to array slot (JSON from stdin)")
    p_app.add_argument("slot", help="Slot name (e.g. 'micro_hypotheses', 'encoding_queue')")

    # --- clear ---
    p_clr = sub.add_parser("clear", help="Clear a slot (null for scalars, [] for arrays)")
    p_clr.add_argument("slot", help="Slot name")

    # --- ages ---
    p_ages = sub.add_parser("ages", help="Report slot ages")
    p_ages.add_argument("--json", action="store_true", help="Output as JSON")

    # --- prune ---
    p_prune = sub.add_parser("prune", help="Mid-session pruning")
    p_prune.add_argument("--dry-run", action="store_true", help="Report what would be pruned without modifying")

    # --- init ---
    sub.add_parser("init", help="Initialize working memory from template")

    # --- reset ---
    sub.add_parser("reset", help="Reset working memory to template state (preserves session-identity)")

    # --- clear-identity ---
    sub.add_parser("clear-identity", help="Clear SESSION_IDENTITY_FIELDS (session_id, session_start). Called by /stop post-consolidate.")

    return parser

DISPATCH = {
    "set": cmd_set,
    "append": cmd_append,
    "clear": cmd_clear,
    "ages": cmd_ages,
    "prune": cmd_prune,
    "init": cmd_init,
    "reset": cmd_reset,
    "clear-identity": cmd_clear_identity,
}

def main():
    parser = build_parser()
    args = parser.parse_args()
    DISPATCH[args.command](args)

if __name__ == "__main__":
    main()
