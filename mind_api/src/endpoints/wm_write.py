"""POST /v1/wm/{set,append,clear,prune,init,reset,clear-identity},
GET /v1/wm/ages — working-memory writes + age report.

Daemonises core/scripts/wm.py cmd_set / cmd_append / cmd_clear / cmd_prune /
cmd_init / cmd_reset / cmd_clear_identity / cmd_ages. Working memory is
PER-AGENT: ctx.paths.agent / session / working-memory.yaml.

BYTE-COMPATIBILITY: wm.py does NOT use _fileops.locked_modify_yaml — it has
its own write path (wm.py write_yaml): plain `yaml.dump(data, f,
default_flow_style=False, allow_unicode=True, sort_keys=False)` with the
DEFAULT Dumper (NOT CSafeDumper), atomic PER-WRITER-tmp+replace, and NO
history/changelog. _write_wm below replicates that EXACTLY. Using CSafeDumper
here would be a silent divergence — wm.py uses the default Dumper, so we must
too.

The temp name was `tmp(.yaml.tmp)` — deterministic and shared — until
g-115-10223 ported wm.py's `mkstemp` here. Read that as a standing warning
about THIS docstring: it asserted byte-compatibility with wm.py while wm.py had
already moved (g-115-9983), so the sentence that was supposed to keep the two
in step is exactly what made the divergence look intentional. When you change
either writer, change this paragraph in the same edit (guard-2323).

LOCKING: file_locks.locked(WM_PATH, stale_seconds=10) acquires
WM_PATH.with_suffix('.lock') — the SAME lock file wm.py's wm_lock() uses
(WM_LOCK_PATH = WM_PATH.with_suffix('.lock'), stale_seconds=10), so daemon
and any remaining CLI/direct writer serialise correctly during transition.

Constants + helpers (resolve_slot, gates, prune logic, _default_wm_data) are
lifted VERBATIM from wm.py; sys.exit() becomes HTTP 400. Paths resolve against
ctx (agent / project_root / world), never the wm.py module globals.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path

import yaml

from .. import file_locks
from ..agent_paths import assert_not_cruft
# file_locks put core/scripts on sys.path above, so this bare import resolves.
from _yaml_load import safe_load as _yaml_safe_load  # noqa: E402
from storage_backend import replace_with_retry  # noqa: E402
import wm_temp_hygiene as _tmp_hygiene  # noqa: E402

#: The loader wm.py read_yaml uses (): libyaml's C loader when this
#: PyYAML ships it, else the pure-Python one. Same SafeConstructor, so the same
#: data. This mirror kept yaml.safe_load after wm.py moved, so every production
#: working-memory write re-parsed the whole file pure-Python: alpha's 8.6 MB
#: working memory took 18.19 s against 1.53 s, identical objects ().
#: Both twins read through _yaml_load, which retries the pure scanner when
#: libyaml refuses a document. The WRITER stays on the default Dumper: CDumper's
#: bytes differ.
_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

# --- Constants lifted verbatim from wm.py ---------------------------------

TOP_LEVEL_KEYS = {
    "encoding_queue", "session_id", "session_start",
    "goals_completed_this_session", "aspiration_touched_last",
    "last_goal_category", "capture_evictions",
}
SESSION_IDENTITY_FIELDS = {"session_start"}

# : TOP-LEVEL keys that must survive wm-reset but are NOT identity.
#
# Deliberately a SEPARATE constant from SESSION_IDENTITY_FIELDS, and that is the
# load-bearing part: `clear-identity` (below) NULLS every member of that set, so
# adding a key there to make it survive reset would make clear-identity destroy
# it instead — the opposite of the intent.
#
# RESET_SURVIVING_SLOTS cannot express this either: it is consulted ONLY inside
# `for slot_name, slot_val in existing_slots.items()`, and a top-level key never
# enters that loop. (Verified before this fix — it is the obvious move and it is
# a no-op.)
#
# capture_evictions is a top-level counter whose producer (wm-append eviction)
# and consumer (array_limits cap sizing) sit on opposite sides of the
# aspirations-consolidate Step-5 wm-reset, which fires MID-SESSION at every
# autocompact — so without this it reports a since-last-autocompact tally while
# being read as a lifetime one.
RESET_SURVIVING_TOP_LEVEL = {"capture_evictions"}
DEFAULT_SLOT_TYPES = [
    "active_constraints", "active_context", "active_hypothesis", "active_strategy",
    "archived_context", "cross_domain_transfer", "domain_data",
    "ephemeral_observation", "knowledge_debt", "known_blockers",
    "micro_hypotheses", "pending_resolutions", "recent_violations",
    "sensory_buffer", "session_goal", "conclusions",
]
ARRAY_SLOTS = {
    "knowledge_debt", "known_blockers", "micro_hypotheses",
    "recent_violations", "sensory_buffer", "conclusions",
    "spark_capture",  #  — see wm.py for why membership guards survival
    "exp_capture",    #  — experience sibling of spark_capture, same reason
    "hyp_capture",    #  — hypothesis-evidence sibling, same reason
    "encoding_capture",  #  — tree/domain-fact sibling, same reason. THIS
                         # copy is the live one: wrappers are daemon-only, so
                         # wm-append routes here and the scalar-eviction predicate
                         # in _prune_locked reads THIS set. Editing wm.py alone changes
                         # nothing at runtime (guard-742 class); the parity test
                         # test_wm_reset_cadence.py is what makes that loud.
}
MAP_SLOTS = {
    "active_context": {"summary": None, "experience_refs": [], "retrieval_manifest": None},
    "archived_context": {"summary": None, "experience_refs": []},
}
STRUCTURED_DICT_SLOTS = {"loop_state"}
# Top-level slots that hold a LIST OF ROWS and nothing else. Deliberately NOT
# ARRAY_SLOTS (membership there governs reset/prune survival — ); this
# set only says a scalar written here is corruption, never data. Measured
# 2026-08-28 on a live deployment: `wm-set.sh goals_completed_this_session
# '<timestamp>'` (a Body reaching for a last_*-style stamp) left a STRING in the
# agent-wide WM, every per-session WM cloned from it inherited the string (36 of
# 51 sessions), and every worker close's Phase 4b hand-off append was refused
# `not_a_list` for 39 hours. set refuses the scalar naming the two commands that
# DO express the intent; append heals a scalar already on disk (see append_slot).
# TWIN in core/scripts/wm.py — keep in sync; this daemon copy is the LIVE path.
LIST_ROW_SLOTS = {"goals_completed_this_session"}
# Mirror of core/scripts/wm.py CADENCE_TRACKER_PATTERNS — keep in sync (parity
# asserted by test_wm_reset_cadence.py). THIS copy is the live one: wm-prune and
# wm-reset are daemon-only, so a wm.py-only edit changes nothing at runtime
# (guard-742 / guard-2552 class).
#
# Matches the CLASS — a slot recording when something last happened — rather than
# the eight `^last_.*_<verb>$` suffix verbs this enumerated until 
# (2026-08-18). That list left 9 of 17 live stamps unprotected, including all six
# `*_last_dispatch` consumption-aware stamps that stale-sentinel-canary uses as
# its only bypass discriminator. Full reasoning + the measurement: wm.py.
#
# EVERY PATTERN MUST BE ^-ANCHORED — `_is_cadence_tracker` uses `p.match()`, so a
# bare infix `_last_` would compile, read correctly, and match nothing.
CADENCE_TRACKER_PATTERNS = (
    re.compile(r"^last_"),
    re.compile(r"^.*_last_"),
)
# Mirror of core/scripts/wm.py RESET_SURVIVING_SLOTS — keep in sync (parity
# asserted by test_wm_reset_cadence.py). Slots whose writer and reader sit on
# opposite sides of the aspirations-consolidate Step-5 wm-reset boundary
# (Step 0.65 writes journal_cluster_summaries; Step 9 consumes it one-shot for
# handoff key_outcomes). ()
# spark_capture: body-merge generalize-down writes it at consolidate Step -1;
# aspirations-spark Phase 6.5 consumes it. wm-reset at Step 5 sits between them.
# ()
# exp_capture: same transport, same Step-5 boundary; consumed by the
# retrospective, which calls the existing experience writers. ()
# hyp_capture: same transport, same Step-5 boundary; consumed by the
# /review-hypotheses resolution protocol as EVIDENCE INPUT, never as a second
# resolver. Losing it here would not merely drop a payload — it would let a
# hypothesis resolve without the worker's evidence while every signal reads
# success. ()
# encoding_capture: same transport, same Step-5 boundary; INTENDED consumer is
# tree encoding at aspirations-state-update Step 8. MISSING here for its whole
# life until  (2026-08-12) — it was registered in ARRAY_SLOTS in both
# files and in neither reset set, so a reset destroyed it while its three
# siblings survived. Note the parity test could not catch that: both copies
# agreed on the same wrong set, and the survive-assertion exercised one
# representative member. ()
#
# ┌─ HISTORICAL as of 2026-08-22 () — THE CONSUMER NOW EXISTS. ──────┐
# │ Read the paragraph below as the record of a FIXED defect, not as current  │
# │ state. worker_retrospective.py RUN_LANES includes "encoding" and           │
# │ `_lane_encoding` is dispatched there, so 's reducer half          │
# │ landed. Header placed ABOVE the narrative per guard-4079 (a reader's entry │
# │ point is the top of the block). Twins corrected in the same change:        │
# │ core/scripts/wm.py, iteration-close.sh, body-merge.sh.                     │
# └───────────────────────────────────────────────────────────────────────────┘
# THAT CONSUMER DOES NOT EXIST — measured 2026-08-15 (alpha worker); this
# line read "consumed by tree encoding at ... Step 8" here and in the wm.py twin
# until then. 0 mentions in aspirations-state-update/SKILL.md, no bridge to
# encoding_queue, and 132 live entries sitting unread in the reducer WM. The
# three siblings above all have real drains; this one has none. Full census,
# measurement and the do-NOT-retire caveat: see the matching block in
# core/scripts/wm.py. Building the consumer is  (HIGH, pending) —
# half-shipped: worker/producer half landed, reducer half did not.
# capture_consumed_hashes () — the durable consumed-watermark for the
# four capture lanes, written by capture_fast_lane._merge_flagged at MERGE time.
# It must survive the reset for the same reason the lanes do, plus one more: the
# watermark exists BECAUSE consumption destroys the live dedup basis, so a
# watermark that is itself wiped restores the original bug while looking fixed.
RESET_SURVIVING_SLOTS = {"journal_cluster_summaries", "spark_capture", "exp_capture",
                         "hyp_capture", "encoding_capture", "capture_consumed_hashes",
                         # : a pinned user-interrupt task is a STANDING HUMAN
                         # OBLIGATION, not session bookkeeping. THIS copy is the live
                         # runtime path (POST /v1/wm/reset), so a wm.py-only edit would
                         # leave the pin droppable by the reset that actually runs.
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
                         # every session end. THIS copy is the live runtime path:
                         # the mirror must carry the member or the fix stays dead.
                         "micro_hypotheses",
                         # : an owed close (verify landed, state-update has
                         # not) is a standing obligation, not session bookkeeping.
                         # THIS copy is the live runtime path (POST /v1/wm/reset): a
                         # wm.py-only edit would leave it droppable by the reset that
                         # actually runs.
                         "pending_close_owed"}

#  — mirror of wm.py. Ordered tuple, deliberately NOT ARRAY_SLOTS: that
# set contains non-capture members, so it is the wrong thing to iterate when the
# question is "what did the worker capture".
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
# goal. append_slot reads it (and the CLI twin in wm.py does) to protect the
# unflagged captures of every goal this Body worked, not only the completed ones.
# Byte-identical mirror in wm.py and CLAIMS_FILENAME in body_progress.py.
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


#  — logic-identical mirror of wm.py EVICTION_ARCHIVE_CEILING and
# archive_evicted_capture_local. THIS copy is the LIVE one (append_slot below
# calls it; wm-append.sh is daemon-only). Why the append path archives to a
# LOCAL sessions/<unit>/ file rather than the sink above lives on the wm.py
# definition. A raw append is not a guard-996 bypass here: sessions/ is
# _EXCLUDE_DIRS-pruned and OwnCloudBackend._machine_local treats it as never on
# the store, so there is no remote copy or fence for a local write to diverge from.
EVICTION_ARCHIVE_CEILING = 2


#  - byte-identical mirror of wm.py UNFLAGGED_RELAY_WARNING. THIS copy
# is the LIVE one: append_slot returns it as the response `warning`, which
# wm-append.sh prints. Plain ASCII with no double quote, backslash or newline on
# purpose: the wrapper pulls it out of the one-line JSON response with a greedy
# sed, so a quote inside it would cut the line the operator reads. Why the flag
# is the delivery predicate for a Body capture: guard-6181.
UNFLAGGED_RELAY_WARNING = (
    "this sq-013 relay is UNFLAGGED, so it stays in the working memory of this "
    "Body until the Body closes: only entries with load_bearing set to true are "
    "mirrored to the carrier the reducer reads before then (guard-6181). If the "
    "reducer needs it sooner (a defect another Body could hit, a correction to "
    "an encoded belief, a blocking dependency), append it again with load_bearing "
    "set to true; if delivery at close is soon enough, ignore this line."
)


#  - byte-identical mirror of wm.py UNFLAGGED_HYP_CAPTURE_WARNING.
# THIS copy is the LIVE one: append_slot returns it as the response `warning`,
# which wm-append.sh prints. Plain ASCII with no double quote, backslash or
# newline on purpose: the wrapper pulls it out of the one-line JSON response with
# a greedy sed, so a quote inside it would cut the line the operator reads.
# Same delivery predicate as UNFLAGGED_RELAY_WARNING (guard-6181): the carrier
# mirrors load_bearing entries only, so an unflagged hyp_capture entry is
# hypothesis evidence the reducer never receives before close.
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
    entry. A write that fails part-way is truncated back to its starting size.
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
        # See the module comment above EVICTION_ARCHIVE_CEILING for why this is raw.
        with open(path, "a", encoding="utf-8") as fh:  # raw-append-guard-exempt: per-Body sessions/ path, _EXCLUDE_DIRS-pruned + _machine_local
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        return True
    except Exception:
        if start is not None and path.is_file():
            try:
                os.truncate(path, start)
            except OSError:
                pass
        return False

#  — mirror of wm.py APPEND_CREATABLE_EXTRA. THIS copy is the LIVE
# one: wm-append.sh is daemon-only, so it routes here and the refusal below is
# what actually runs; the wm.py twin exists for parity and is pinned by
# test_wm_reset_cadence.py. The full rationale — why the seam is lane CREATION
# rather than every append, why it is not keyed on capture-lane shape, and the
# ten orphan lanes measured on a fleet box 2026-08-19 — lives on the wm.py definition.
APPEND_CREATABLE_EXTRA = {"notification_log", "proactive_escalation_log"}


def _append_creatable_slots() -> set:
    """Root slot names an append may CREATE: every static registry, unioned."""
    return (set(ARRAY_SLOTS) | set(CAPTURE_SLOTS) | set(DEFAULT_SLOT_TYPES)
            | set(MAP_SLOTS) | set(TOP_LEVEL_KEYS) | set(RESET_SURVIVING_SLOTS)
            | set(STRUCTURED_DICT_SLOTS) | set(APPEND_CREATABLE_EXTRA))


def _unknown_lane_refusal(slot: str, lane_exists: bool):
    """Reason to refuse this append, or None to allow it. Mirror of
    wm.py::unknown_lane_refusal — keep BYTE-equivalent in behaviour. A
    leading-dash root is refused ALWAYS; an unregistered root is refused only
    when the append would CREATE the lane."""
    root = str(slot).split(".")[0]
    if root.startswith("-"):
        return (f"slot name {root!r} starts with '-', which is a command-line "
                f"FLAG, not a slot. The wm-append/wm-clear/wm-set arg loops are "
                f"bare catch-alls where the LAST positional wins, so a trailing "
                f"flag silently becomes the slot name. Re-run with the slot as "
                f"the only positional argument.")
    if lane_exists:
        return None
    creatable = _append_creatable_slots()
    if root in creatable:
        return None
    # Shared `_`-delimited TOKENS as well as substring — see the wm.py twin for
    # why the substring test alone misses `experience_capture` -> `exp_capture`.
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


def _eviction_sort_key(x):
    """Evict UNFLAGGED entries before load-bearing ones; oldest-first within
    each class. Byte-identical mirror of wm.py::_eviction_sort_key — the full
    rationale and the 237-entry measurement live on that definition."""
    if not isinstance(x, dict):
        return (0, "0000")
    return (1 if x.get("load_bearing") else 0, x.get("_item_ts", "0000"))


def _is_flagged(x) -> bool:
    """Flag half of _eviction_sort_key as a predicate. Mirror of
    wm.py::_is_flagged — non-dicts sort as UNFLAGGED there, so they count as
    unflagged here too, or the floor below indexes into the wrong entry."""
    return isinstance(x, dict) and bool(x.get("load_bearing"))


# Mirror of wm.py::UNFLAGGED_FLOOR_RATIO / _unflagged_floor (). Kept a
# constant rather than config for the same reason the sort key is duplicated
# rather than imported: two copies of a policy that read one config key is a
# worse failure mode than two copies of a number.
UNFLAGGED_FLOOR_RATIO = 0.2


def _unflagged_floor(limit: int) -> int:
    """Slots of `limit` reserved for UNFLAGGED entries. Zero below limit=2 (a
    one-item lane cannot reserve a share of itself); capped at limit-1 so the
    reservation can never starve flagged entries completely."""
    if not limit or limit < 2:
        return 0
    return min(limit - 1, max(1, int(limit * UNFLAGGED_FLOOR_RATIO)))


def _record_capture_evictions(data, slot_name, n) -> None:
    """Add `n` to the persisted `capture_evictions[slot_name]` tally.

    TOP-LEVEL, not slot_meta, and that is load-bearing: body-merge merges
    slot_meta REDUCER-WINS, so a counter there is discarded at generalize-down
    (g-306-289). Shared by the append and prune paths — prune used to record
    its evictions ONLY into the transient response `report`, so every capture
    entry it destroyed was invisible to the one counter built to measure
    capture loss, and to the reset-survival fix that counter received
    (g-306-355). A blind lane in the counter silently undercounts any future
    cap sizing that reads it.
    """
    if not n:
        return
    ev = data.get("capture_evictions")
    if not isinstance(ev, dict):
        ev = {}
        data["capture_evictions"] = ev
    prev = ev.get(slot_name)
    ev[slot_name] = (prev if isinstance(prev, int) else 0) + n


def _is_cadence_tracker(slot_name: str) -> bool:
    """Mirror of core/scripts/wm.py::_is_cadence_tracker — keep BYTE-equivalent.

    TOP_LEVEL_KEYS excluded first (g-115-6697): they hold session VALUES, not
    cadence bookkeeping, and exactly one — `last_goal_category` — matches the
    `^last_` class pattern while being the deliberate negative control in
    test-wm-prune-cadence-protection.sh. NOTE the parity test compares the
    PATTERNS tuple only, so a divergence in this FUNCTION body is NOT caught.
    """
    if slot_name in TOP_LEVEL_KEYS:
        return False
    return any(p.match(slot_name) for p in CADENCE_TRACKER_PATTERNS)


# --- Paths ----------------------------------------------------------------

def _wm_path(ctx) -> Path:
    # Per-Body WM routing (Phase 1A, ): route by the request's session
    # SID (X-Mind-Sid header). With no SID, or no body-manifest for it,
    # ctx.paths.wm_path returns the agent-wide WM (today's behavior) — so this
    # is backward-compatible and dormant until a 2nd Body exists.
    sid = (ctx.headers.get("x-mind-sid") or "").strip()
    return ctx.paths.wm_path(sid or None)


def _config_path(ctx) -> Path:
    return ctx.paths.project_root / "core" / "config" / "memory-pipeline.yaml"


def _tree_path(ctx) -> Path:
    return ctx.paths.world / "knowledge" / "tree" / "_tree.yaml"


def _gate_path(ctx) -> Path:
    return ctx.paths.project_root / "core" / "scripts" / "loop-state-merge-gate.py"


def _require_agent_header(ctx):
    from ..server import Response
    agent = (ctx.headers.get("x-mind-agent") or "").strip()
    if not agent:
        return Response.error(
            400, "missing_agent_header",
            "X-Mind-Agent header required for wm writes (g-115-957).")
    return None


# --- YAML I/O (verbatim from wm.py read_yaml / write_yaml) -----------------

def _read_yaml(path: Path) -> dict:
    """Mirror of wm.py read_yaml, same loader, incl. the  all-null
    detective: a non-empty file of pure 0x00 bytes is the NTFS
    metadata-journaled-but-data-not-flushed crash signature — WARN and read
    as empty (the loop's Phase -1 all-slots-null wm-init path self-heals)."""
    if not path.exists():
        return {}
    raw = path.read_bytes()
    if raw and not raw.strip(b"\x00"):
        print(f"[wm_write] WARN: {path} is all-null content ({len(raw)} bytes) — "
              f"post-crash corruption signature (g-001-44); treating as empty.",
              file=sys.stderr)
        return {}
    data = _yaml_safe_load(raw.decode("utf-8", errors="replace"), _SAFE_LOADER)
    return data if data is not None else {}


def _write_wm(path: Path, data: dict) -> None:
    """Port of wm.py write_yaml: default Dumper, PER-WRITER tmp + replace.

    THIS is the production working-memory writer. wm-set.sh / wm-append.sh are
    daemon-only (no Python CLI fallback), so every production WM write lands
    here, not in wm.py. Keep the two in step — guard-2323.

    The temp name is PER-WRITER, never derived from the target (g-115-9983 D3,
    ported here by g-115-10223). It used to be ``path.with_suffix('.yaml.tmp')``
    — deterministic and shared — so two writers opened the SAME file with mode
    'w', each truncating and then writing at its own offset; a short document's
    bytes and a long document's tail coexisted in one inode and whichever
    ``replace()`` won published the splice. That is how alpha's 13.9 MB working
    memory became unparseable (ScannerError at line 192228, one mid-line resume
    point — the signature this mechanism predicts).

    Note precisely what was NOT wrong: ``replace()`` is atomic and the
    fsync-before-rename is correct. The shared NAME defeated both before the
    rename was ever reached, which is why an audit of this function for
    atomicity finds it correct and stops.

    Nor is this redundant with ``_wm_lock``. That lock is
    ``file_locks.locked(_wm_path(ctx), stale_seconds=10)`` — ADVISORY, with a
    ten-second staleness break, so a 13.9 MB ``yaml.dump`` that outruns the
    window lets a second writer in legitimately. In the originating incident all
    8 wm.py write call sites WERE lock-protected and the corruption happened
    anyway, the suite log carrying a ``FileExistsError`` from the lock itself.
    An advisory lock with a staleness break can fail to exclude; a per-writer
    temp name cannot.

    Mode is copied from the existing target (or defaulted through the umask)
    because ``mkstemp`` creates 0600, which would otherwise silently make the
    file unreadable to a cross-uid reader (rb-4790).

    DELIBERATELY a raw local write — do NOT route this through the backend
    (_atomic_write_with_fallback / get_backend().atomic_write), even though
    working-memory.yaml maps under the "agents" S3 root and so COULD be PUT to
    S3 directly. Excluded from the #38 own-cloud RMW conflict-retry on purpose
    (audited 2026-06-02):

      1. Per-agent single-writer. The live DDB runner claim pins each agent to
         one machine and _wm_lock() serialises that machine's own threads, so there
         is no concurrent multi-machine writer to conflict with. #38's
         conflict-retry targets SHARED world/meta files written by every agent;
         working memory is not one of them.
      2. Hot path. WM is read-modify-written many times per loop iteration
         (every slot set/append). An immediate S3 PUT per write would put S3
         latency on the system's hottest write path for a re-derivable file.
      3. Tier-model integrity. WM reaches S3 via the owncloud SWEEP per its
         session-manifest continuity tier (with the sweep's own conflict
         handling), and pull_continuity restores it on a machine move. An
         endpoint-side PUT would bypass that tier decision.

    The publish goes through replace_with_retry because os.replace fails on
    Windows while ANY handle holds the target, and a reader takes no lock: one
    thread reading in a loop failed 41 of 60 publishes (g-115-12138). It raises
    when the retries run out, because the in-place fallback other writers use is
    the truncate window this function exists to avoid. If WM ever becomes shared
    multi-writer, that is a tier change to reconsider — not a one-line write-path
    swap.

    A killed writer (SIGTERM, SIGKILL) never reaches the except block below, so its
    temp stays. wm_temp_hygiene records a create row here and a done row at the rename
    or the unlink, and its sweep clears what is left (g-115-15985). Change this and
    wm.write_yaml together."""
    assert_not_cruft(path.parent, "mkdir (wm_write)")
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
    _tmp_hygiene.record_create(tmp, "wm_write._write_wm")
    done_recorded = False
    try:
        try:
            f = os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            #  DEFECT 2: if fdopen itself raises, the raw mkstemp fd
            # is never reclaimed — the handler below unlinks the path but cannot
            # reclaim the descriptor. Reclaim the fd first, then re-raise into
            # the handler (which unlinks the temp and records the done row).
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        try:
            with f:
                yaml.dump(data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)
                # : fsync before rename — a bare tmp.replace survives a crash
                # in metadata only (NTFS all-0x00 signature). Local durability concern;
                # the raw-local-write rationale above is unaffected.
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, mode)
            outcome = replace_with_retry(tmp, path, retry_on=(PermissionError,))
            if not outcome.ok:
                raise outcome.last_err
        except BaseException:
            # Never leak a per-writer temp: unlike the old shared name, a leaked one
            # is not reused and would accumulate one orphan per failed write.
            tmp.unlink(missing_ok=True)
            _tmp_hygiene.record_done(tmp, "unlinked")
            done_recorded = True
            raise
    except BaseException:
        # Safety net for anything raised outside the inner handler (e.g. the
        # fdopen branch's own re-raise after closing the fd): the temp must not
        # survive a failed write under any exception class. The flag keeps the
        # creator log at exactly one done row per temp — the inner handler's
        # re-raise must not produce a second record_done ( suite).
        tmp.unlink(missing_ok=True)
        if not done_recorded:
            _tmp_hygiene.record_done(tmp, "unlinked")
        raise
    else:
        _tmp_hygiene.record_done(tmp, "renamed")


def _read_config(ctx) -> dict:
    return _read_yaml(_config_path(ctx))


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


# --- Slot resolution + meta (verbatim from wm.py) --------------------------

def _default_wm_data(ctx) -> dict:
    config = _read_config(ctx)
    wm_config = config.get("working_memory", {})
    slot_types = wm_config.get("slot_types", DEFAULT_SLOT_TYPES)
    slots = {}
    slot_meta = {}
    for st in slot_types:
        if st in ARRAY_SLOTS:
            slots[st] = []
        elif st in MAP_SLOTS:
            slots[st] = dict(MAP_SLOTS[st])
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


def _resolve_slot(data, slot_path):
    parts = slot_path.split(".")
    root_key = parts[0]
    if root_key in TOP_LEVEL_KEYS:
        current = data
        for part in parts[:-1]:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return None, None, True
        return current, parts[-1], True
    else:
        slots = data.get("slots", {})
        if len(parts) == 1:
            return slots, root_key, False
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


def _get_slot_meta(data, slot_name):
    meta = data.setdefault("slot_meta", {})
    root = slot_name.split(".")[0]
    if root not in meta:
        meta[root] = {"updated_at": None, "accessed_at": None, "update_count": 0}
    return meta[root]


def _update_modified(data, slot_name):
    m = _get_slot_meta(data, slot_name)
    m["updated_at"] = _now_iso()
    m["update_count"] = m.get("update_count", 0) + 1


def _get_pruning_config(config):
    defaults = {
        "stale_threshold_minutes": 30,
        "evict_threshold_minutes": 120,
        "array_limits": {
            "encoding_queue": 20, "sensory_buffer": 20, "micro_hypotheses": 30,
            "knowledge_debt": 15, "known_blockers": 10, "recent_violations": 5,
        },
        "item_stale_minutes": {
            "micro_hypotheses": 180, "sensory_buffer": 60, "ephemeral_observation": 60,
        },
        "protected_slots": ["known_blockers", "knowledge_debt"],
    }
    return config.get("working_memory_pruning", defaults)


# TWIN of core/scripts/wm.py::_normalize_spark_capture_entry (,
# guard-742 twin discipline — this is the LIVE daemon path; the CLI copy is
# the fallback, so a fix applied to only one of them is inert in production).
# Rationale, measurement and the guard-1565/guard-3970 reasoning for why this
# normalizes at the WRITER instead of adding a reader-side fallback chain live
# in the wm.py copy — read it there before changing either.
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
    # could never subtract the entry.
    "source_goal",
    # : the flag stamped beside the sentinel goal_id on a key-less
    # entry. Enumerated so the promotion loop never treats it as content and the
    # key-set pin (test_live_producer_keys_are_enumerated) sees it as metadata.
    "unattributed",
    # : premise_carry — the goal-id of the origin whose defer premise
    # this spark entry carries. Enumerated so the promotion loop never treats it
    # as content and the key-set pin sees it as metadata. In lock-step with the
    # CLI twin (guard-742).
    "premise_carry",
})
_SPARK_CAPTURE_MIN_CONTENT = 40

# : the sentinel goal id stamped on a spark_capture entry that carries
# NO routing key. The bounded drain subtracts by goal id inside the write lock
# (guard-3881), so a key-less entry belongs to no batch forever: measured live
# 2026-12-21 (alpha) — 6 entries, none subtractable, aged to 206 h, and
# load_bearing entries are eviction-exempt so the cap cannot remove them either.
# The producer side stamps them instead: the sentinel is an ORDINARY goal id, so
# the replay batch selects it, the drain subtracts it, and the in-lock predicate
# needs no change. It is a constant, never a guess: no g-token is ever inferred
# from prose (the measured residue holds 2 entries with no token, 1 with three
# distinct tokens — only a stamp reaches all of them). `unattributed: true`
# records that the entry was never really attributed, so provenance survives.
UNATTRIBUTED_GOAL_ID = "UNATTRIBUTED"


def _normalize_spark_capture_entry(item):
    """Promote an improvised content key into `observation`; return that key
    or None. Normalizes rather than raising — a worker mid-close cannot
    recover from a rejected append, and losing the observation is the exact
    failure this prevents. Also aliases a bare `goal` routing key into
    `goal_id` (g-115-10421), and a bare `source_goal` (g-115-7812 fourth
    finding) — copied, never dropped; provenance recorded."""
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
        return None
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


def _validate_knowledge_debt_entry(ctx, item) -> None:
    """wm.py _validate_knowledge_debt_entry — raises ValueError (caller -> 400)."""
    priority = item.get("priority")
    node_key = item.get("node_key")
    reason = item.get("reason")
    if priority == "housekeeping":
        if not reason:
            raise ValueError("knowledge_debt housekeeping entry requires 'reason'")
        return
    if node_key is None:
        if not reason:
            raise ValueError("knowledge_debt entry with node_key=null requires 'reason'")
        return
    if not isinstance(node_key, str) or not node_key.strip():
        raise ValueError(
            f"knowledge_debt node_key must be non-empty string or null, got {node_key!r}")
    tree_path = _tree_path(ctx)
    from storage_backend import get_backend
    get_backend().ensure_local(tree_path)  # own-cloud read-path fix: materialize S3-only file before local read; no-op on LocalBackend and out-of-root paths
    try:
        with open(tree_path, encoding="utf-8") as f:
            tree = _yaml_safe_load(f, _SAFE_LOADER) or {}
    except OSError as e:
        raise ValueError(f"cannot read {tree_path} for knowledge_debt validation: {e}")
    nodes = tree.get("nodes", {})
    if node_key not in nodes:
        raise ValueError(
            f"knowledge_debt node_key '{node_key}' does not resolve to a tree node "
            f"(valid: real node_key, priority='housekeeping'+reason, or node_key=null+reason)")


def _loop_state_merge_check(ctx, value, on_disk, override):
    """Load + run loop-state-merge-gate.check(). Fail-open (as in wm.py cmd_set)."""
    try:
        gate_path = _gate_path(ctx)
        spec = importlib.util.spec_from_file_location("loop_state_merge_gate", gate_path)
        gate_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate_mod)
        return gate_mod.check(value, on_disk, override=override)
    except (ImportError, OSError, AttributeError):
        return {"would_block": False, "reason": "gate load failed", "missing_subkeys": []}


def _carrier_mod(ctx):
    """core/scripts/body_capture_carrier.py, or None ().

    Lazily file-loaded rather than imported, for the same reason
    `_loop_state_merge_check` above does it: this package's relative imports
    make a top-level `import` of a core/scripts module fail. Cached in
    sys.modules by the module itself, so repeated appends pay a dict lookup.

    Returning None on any failure is the contract — the carrier is an
    accelerator in front of a merge that happens anyway, so a missing helper
    must degrade to today's behaviour rather than fail a WM write.
    """
    try:
        mod_path = (ctx.paths.project_root / "core" / "scripts"
                    / "body_capture_carrier.py")
        cached = sys.modules.get("body_capture_carrier")
        if cached is not None:
            return cached
        spec = importlib.util.spec_from_file_location(
            "body_capture_carrier", mod_path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["body_capture_carrier"] = mod
        spec.loader.exec_module(mod)
        return mod
    except (ImportError, OSError, AttributeError):
        return None


def _body_merge_mod(ctx):
    """core/scripts/body-merge.py, or None ().

    Lazily file-loaded for the same reason `_carrier_mod` above does it: this
    package's relative imports make a top-level `import` of a core/scripts
    module fail (the filename carries a hyphen, so a plain import cannot name
    it at all). Cached in sys.modules by the module itself, so the drain pays a
    dict lookup per write. Returning None on any failure is the contract —
    the hash ring is an accelerator in front of a merge that still happens, so
    a missing helper degrades to today's behaviour rather than failing a drain.
    """
    try:
        mod_path = (ctx.paths.project_root / "core" / "scripts"
                    / "body-merge.py")
        cached = sys.modules.get("body_merge_ring")
        if cached is not None:
            return cached
        spec = importlib.util.spec_from_file_location(
            "body_merge_ring", mod_path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["body_merge_ring"] = mod
        spec.loader.exec_module(mod)
        return mod
    except (ImportError, OSError, AttributeError):
        sys.modules.pop("body_merge_ring", None)
        return None


#  — the drain must record what it removed, or the next merge of
# that Body re-delivers it.
#
# THE DEFECT (measured, ): body-merge.py `merge_wm` re-appends any
# Body list item the reducer slot lacks UNLESS its content hash is in
# `capture_consumed_hashes[slot]` (`_dedup_append`'s `extra_seen`). The ring is
# filled by capture_fast_lane.py from FLAGGED entries only, so a Body whose WM
# inherited a drained UNFLAGGED entry re-offers it at its next merge, and the
# drained entry comes back. The encoding_capture lane measured 2,325 entries /
# 3.83 MB on 2026-12-23 (1,785 on 2026-11-30) — that growth is the re-delivery.
#
# THE FIX: every entry the drain removes gets its content hash into
# `capture_consumed_hashes[slot]` under the same lock, so `merge_wm`'s existing
# watermark path suppresses it. `body-merge.py` owns the hash function
# (`_content_hash`); this helper loads that module by path (hyphenated
# filename — a plain import cannot name it) and falls back to a local replica
# of the SAME sha1(json.dumps(..., sort_keys=True, default=str,
# ensure_ascii=True)) expression if the module cannot be loaded. The replica is
# the same formula, not a second source of truth, and the drift test in
# core/scripts/tests/test_drain_consumed_ring.py pins agreement.
#
# Bounded append: the ring is keyed by slot and must stay bounded. New hashes
# are appended and the list capped at CONSUMED_HASHES_CEILING (the same hard
# bound capture_fast_lane.py uses), newest-first preserved: the ring's whole
# purpose is to suppress re-delivery of REMOVED entries, so the newest removals
# are the ones that matter. A cap that evicted newest-first would re-open the
# defect for exactly the entries most recently drained.
_CONSUMED_RING_CEILING = 20000


def _record_removed_hashes(ctx, data, slot, removed_entries) -> None:
    """Append removed entries' content hashes to the consumed ring (fail-open).

    Caller holds `_wm_lock` AND has already read `data` — this mutates it in
    place so the drain's single `_write_wm` persists both the drained slot and
    the ring atomically (no second read/write round-trip, no interleaving
    window). Never raises: a failure here must not fail the drain — it degrades
    to the pre-fix behaviour (the entry may be re-offered), which is what
    happens today.
    """
    try:
        bmg = _body_merge_mod(ctx)
        if bmg is not None:
            hashes = [bmg._content_hash(e) for e in removed_entries]
        else:
            def _replica(item):
                try:
                    blob = json.dumps(item, sort_keys=True, default=str,
                                      ensure_ascii=True)
                except (TypeError, ValueError):
                    blob = repr(item)
                return hashlib.sha1(blob.encode("utf-8")).hexdigest()
            hashes = [_replica(e) for e in removed_entries]
        slots = data.get("slots")
        if not isinstance(slots, dict):
            slots = {}
            data["slots"] = slots
        ring = slots.get("capture_consumed_hashes")
        if not isinstance(ring, dict):
            ring = {}
            slots["capture_consumed_hashes"] = ring
        cur = ring.get(slot)
        if not isinstance(cur, list):
            cur = []
        merged = cur + hashes
        if len(merged) > _CONSUMED_RING_CEILING:
            merged = merged[-_CONSUMED_RING_CEILING:]
        ring[slot] = merged
        _update_modified(data, "capture_consumed_hashes")
    except Exception:  # noqa: BLE001 — fail-open by contract (see above)
        return


def _wm_lock(ctx):
    return file_locks.locked(_wm_path(ctx), stale_seconds=10)


#  — REFUSE a concurrent prune, do not QUEUE behind one.
#
# file_locks.locked() acquires its threading.Lock with NO timeout (the `timeout`
# argument governs only the FILE lock beneath it), so a second prune request
# blocks indefinitely rather than failing fast. Measured on a fleet box 2026-09-15:
# five /v1/wm/prune calls at 481/396/311/226/109 s ending within 20 s of each
# other — the client timed out at RT_CURL_TIMEOUT and re-POSTed roughly every
# 85 s, and each retry sat on that lock. Their reported durations are mostly
# WAIT, not work: the queued ones returned pruned_items: [] because the first
# call had already drained the lane.
#
# A separate gate rather than a non-blocking mode on file_locks.locked(): that
# helper is shared by every write endpoint, and changing its acquisition
# semantics to fix one endpoint's retry storm is a far wider blast radius than
# the defect. This lock is per WM PATH (not global) so two agents on one box
# never refuse each other, and it is an in-process threading.Lock, so a daemon
# crash releases it — there is no persistent flag to leak and no stale-break to
# get wrong.
_PRUNE_GATES: "dict[str, threading.Lock]" = {}
_PRUNE_GATES_GUARD = threading.Lock()


def _prune_gate(wm_path) -> "threading.Lock":
    """The per-working-memory gate that makes a second prune fail fast."""
    key = str(Path(wm_path))
    with _PRUNE_GATES_GUARD:
        gate = _PRUNE_GATES.get(key)
        if gate is None:
            gate = threading.Lock()
            _PRUNE_GATES[key] = gate
        return gate


# ---------------------------------------------------------------------------
# POST /v1/wm/set
# ---------------------------------------------------------------------------

def set_slot(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/wm/set?slot=&override_merge_gate=  body: value (JSON or scalar)."""
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    slot = (ctx.query.get("slot") or "").strip()
    if not slot:
        return Response.error(400, "missing_param", "query parameter 'slot' required")

    raw = (ctx.body or b"").decode("utf-8").strip()
    if not raw:
        return Response.error(400, "empty_body", "value required in request body")

    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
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

    if slot in STRUCTURED_DICT_SLOTS and value is not None and not isinstance(value, dict):
        return Response.error(
            400, "structured_dict_required",
            f"structured-dict slot '{slot}' refuses non-dict-or-null write "
            f"(got {type(value).__name__})")
    if slot in LIST_ROW_SLOTS and value is not None and not isinstance(value, list):
        return Response.error(
            400, "not_a_list_value",
            f"'{slot}' holds a LIST of hand-off rows; a {type(value).__name__} there is "
            f"corruption every reader drops. Append a row: echo '<json-row>' | "
            f"wm-append.sh {slot}; reset it: printf '%s' '[]' | wm-set.sh {slot}; "
            f"a timestamp belongs in a last_* slot")

    override = ctx.query.get("override_merge_gate")

    #  remedy (a): OPT-IN compare-and-set. The lock makes each REQUEST
    # atomic; it cannot make a client-side read->modify->set atomic, because that
    # RMW spans TWO requests and the lock is released between them. Reproduced
    # deterministically in : two Bodies each read
    # knowledge_debt[].sessions_deferred, each bump it, both sets return
    # 200 ok:true, and the slot ends +1 instead of +2.
    #
    # OPT-IN is the whole design. Making set conditional by default would tax
    # every write fleet-wide for a hazard only a two-request RMW has, and would
    # break every existing caller. Absent the param this path is byte-identical
    # to before.
    expected_uc = ctx.query.get("expected_update_count")
    if expected_uc is not None and str(expected_uc).strip() != "":
        try:
            expected_uc = int(str(expected_uc).strip())
        except ValueError:
            return Response.error(
                400, "invalid_expected_update_count",
                f"expected_update_count must be an integer, got {expected_uc!r}")
        if expected_uc < 0:
            return Response.error(
                400, "invalid_expected_update_count",
                f"expected_update_count must be >= 0, got {expected_uc}")
        # TOP_LEVEL_KEYS carry no slot_meta at all (_resolve_slot routes them
        # outside `slots`, and set_slot deliberately skips _update_modified for
        # them), so there is no update_count to compare against. Refusing is the
        # only honest answer: silently ignoring the param would hand the caller a
        # 200 that LOOKS like a satisfied CAS and protects nothing.
        if slot.split(".")[0] in TOP_LEVEL_KEYS:
            return Response.error(
                400, "cas_unsupported_for_top_level_key",
                f"'{slot}' is a TOP_LEVEL_KEYS slot; those carry no slot_meta and "
                f"therefore no update_count token. CAS is available for "
                f"slots-mapped keys only.")
        # loop_state already has SERVER-side CAS () via
        # loop_state_cas_retry, which re-reads and re-runs the mutation on a
        # stale-steal. A caller-supplied token would fight that retry: the retry's
        # fresh read legitimately changes update_count, so the caller's token would
        # spuriously mismatch on exactly the races the retry already handles.
        if slot == "loop_state":
            return Response.error(
                400, "cas_already_server_side",
                "loop_state carries server-side CAS (g-115-1394); a caller token "
                "would fight its retry. Omit expected_update_count for this slot.")
    else:
        expected_uc = None

    # : initialized OUTSIDE the lock so the post-lock push can read it.
    _carrier_path = None
    try:
        with _wm_lock(ctx):
            if slot == "loop_state":
                # : optimistic-concurrency on
                # slot_meta.loop_state.update_count closes the stale-lock-steal
                # race ( mechanism B). The two CLI writers
                # (loop-state-bump-counters.py, recurring-loop-state-mutate.py)
                # use the SAME _fileops.loop_state_cas_retry helper. If a >10s
                # stall lets a peer stale-break this lock and write, the token
                # re-read catches it and the cycle re-reads fresh + re-runs the
                # merge-gate + set on the peer's landed loop_state. The
                # byte-compat _write_wm (default Dumper) is preserved unchanged.
                from _fileops import loop_state_cas_retry

                err_box = {}

                def _read():
                    data = _read_yaml(_wm_path(ctx))
                    return data if data else _default_wm_data(ctx)  #  self-heal

                def _mutate(data):
                    # Returns True to commit; False (with err_box set) to abort
                    # the write and surface an error response to the caller.
                    parent, key, is_top = _resolve_slot(data, slot)
                    if parent is None:
                        err_box["resp"] = Response.error(
                            400, "unresolvable_slot",
                            f"cannot resolve path '{slot}'")
                        return False
                    on_disk = parent.get(key)
                    gate = _loop_state_merge_check(ctx, value, on_disk, override)
                    if gate.get("would_block"):
                        err_box["resp"] = Response.error(
                            400, "merge_gate_blocked", gate.get("reason", ""))
                        return False
                    # : write the preserved value when the gate floored
                    # stale-lower monotonic counters. CAS re-runs this _mutate on a
                    # stale-steal with FRESH on_disk, so the re-run gate sees the
                    # peer's higher counter and floors `value` to it — the
                    # Mechanism C backstop for the daemon full-slot path (CAS alone
                    # retries the same value; it does not floor it).
                    write_value = (
                        gate.get("preserved_value", value)
                        if gate.get("counters_preserved") else value
                    )
                    parent[key] = write_value
                    # loop_state is never a TOP_LEVEL_KEYS slot, so meta always
                    # advances (guard-540) — update_count is the CAS token.
                    _update_modified(data, slot)
                    return True

                def _write(data):
                    _write_wm(_wm_path(ctx), data)

                loop_state_cas_retry(_read, _mutate, _write, slot="loop_state")
                if err_box:
                    return err_box["resp"]
            else:
                data = _read_yaml(_wm_path(ctx))
                if not data:
                    data = _default_wm_data(ctx)  #  self-heal (set only)
                # The comparison happens INSIDE _wm_lock and against the value
                # just read under it. Reading the token outside the lock would
                # re-create the very TOCTOU this closes.
                if expected_uc is not None:
                    current_uc = (data.get("slot_meta", {})
                                  .get(slot.split(".")[0], {})
                                  .get("update_count", 0) or 0)
                    if current_uc != expected_uc:
                        # Structured fields, not prose: the caller must branch on
                        # this programmatically, and a client regex over a detail
                        # string is the hand-written-parser class (guard-2298).
                        # NO WRITE happens on this path.
                        return Response.json({
                            "error": "stale_write",
                            "detail": (
                                f"slot '{slot}' has update_count {current_uc}, "
                                f"caller expected {expected_uc}; another writer "
                                f"landed first. Re-read and re-apply."),
                            "slot": slot,
                            "expected_update_count": expected_uc,
                            "current_update_count": current_uc,
                        }, status=409)
                parent, key, is_top = _resolve_slot(data, slot)
                if parent is None:
                    return Response.error(400, "unresolvable_slot",
                                          f"cannot resolve path '{slot}'")
                _before = parent.get(key) if isinstance(parent, dict) else None
                parent[key] = value
                if not is_top:
                    _update_modified(data, slot)
                _write_wm(_wm_path(ctx), data)
                # : a whole-slot replace of a capture lane mirrors what
                # it CHANGED into this Body's carrier, as append_slot does for an
                # append, so an in-place correction reaches the reducer through
                # the priority lane instead of only at the close-time merge.
                # TWIN of core/scripts/wm.py cmd_set; this daemon copy is the
                # LIVE path (wm-set.sh is daemon-routed). getattr, because a
                # daemon that loaded the carrier before this helper existed keeps
                # that copy in sys.modules until it restarts.
                if slot in CAPTURE_SLOTS:
                    _record = getattr(_carrier_mod(ctx), "record_slot_replace",
                                      None)
                    if _record is not None:
                        _carrier_path = _record(_wm_path(ctx), slot, _before,
                                                value, world_dir=ctx.paths.world)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    # Push OUTSIDE the lock, for the reason append_slot gives. Same three-valued
    # `carrier_pushed` as append_slot: true = the store write returned without
    # raising (an attempt, not a verified delivery), false = it failed, null =
    # this set wrote no carrier line.
    _carrier_pushed = None
    if _carrier_path is not None:
        _cm = _carrier_mod(ctx)
        _carrier_pushed = bool(_cm.push(_carrier_path)) if _cm is not None else False
    return Response.json({"ok": True, "slot": slot,
                          "carrier_pushed": _carrier_pushed})


# ---------------------------------------------------------------------------
# POST /v1/wm/append
# ---------------------------------------------------------------------------

def append_slot(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/wm/append?slot=  body: JSON item."""
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    slot = (ctx.query.get("slot") or "").strip()
    if not slot:
        return Response.error(400, "missing_param", "query parameter 'slot' required")

    raw = (ctx.body or b"").decode("utf-8").strip()
    if not raw:
        return Response.error(400, "empty_body", "JSON item required in request body")
    try:
        item = json.loads(raw)
    except json.JSONDecodeError as e:
        return Response.error(400, "invalid_body", f"body must be JSON: {e}")

    if isinstance(item, dict):
        item["_item_ts"] = _now_iso()

    root_slot_for_validation = slot.split(".")[0]

    # : a capture lane takes ONE OBJECT PER APPEND. Any other
    # top-level JSON shape is refused here, at the write, because every
    # downstream consumer drops it SILENTLY: worker_retrospective.index_captures
    # does `if not isinstance(entry, dict): continue` BEFORE bucketing by
    # goal_id, so a non-dict never enters a goal's bucket and therefore never
    # reaches the per-goal accounting that would have surfaced it (no_prose_key,
    # the rc=-1 all-malformed path, _slot_goal_ids). All three of those are real
    # guard-4044 instrumentation; they simply sit downstream of the drop.
    # Measured 2026-08-27 (alpha): encoding_capture held 1091 entries, 7
    # of them non-dict -- 5 single-element ARRAYS wrapping a perfectly good dict
    # ( x3, , ) and 2 bare STRINGS, one of which was a
    # 4233-char narrative for . Every one carried a joinable goal_id or
    # real prose; none was ever counted.
    #
    # The refusal names EVERY shape it now catches, not just the array that
    # motivated it (guard-2680) -- the string case is in the measured data and a
    # list-only check would have left it open. Container type is not element
    # shape (guard-4813). Refused at rc=400 rather than coerced: `[{...}]` is
    # unambiguous to unwrap but `[a, b]` is two entries, and silently picking one
    # is the same class of silent-success this refusal exists to end.
    if root_slot_for_validation in CAPTURE_SLOTS and not isinstance(item, dict):
        return Response.error(
            400, "validation_failed",
            f"capture slot {root_slot_for_validation!r} takes one JSON OBJECT "
            f"per append; got a top-level {type(item).__name__}. Every non-dict "
            f"entry is dropped silently by worker_retrospective.index_captures "
            f"before it is bucketed by goal_id, so it is never counted and no "
            f"consumer reads it. Pass one object per append"
            + (" (send each element of the array as its own append)"
               if isinstance(item, list) else
               " (wrap the text in an object, e.g. "
               '{\"goal_id\": \"...\", \"observation\": \"...\"})'
               if isinstance(item, str) else "")
            + ".")

    # : `load_bearing` controls EVICTION, so a non-boolean in it is a
    # destructive silent-success. Every consumer tests it for truthiness
    # (_is_flagged, capture_fast_lane._flagged, body_capture_carrier), so a
    # non-empty STRING counts as true and buys eviction-exemption plus a carrier
    # push — while reading, in the stored record, as an observation someone put in
    # the wrong key. Measured on agents/alpha/capture-evictions-archive.jsonl:
    # 24,620 archived rows carry 18 non-boolean values, all in spark_capture, and
    # they are only 2 DISTINCT strings — the same two entries re-archived 9 times
    # each. Nothing ever surfaced them, because truthy prose is indistinguishable
    # from `true` at every reader.
    #
    # REFUSED, not normalized, and the split from the sibling
    # `_normalize_spark_capture_entry` below is deliberate rather than
    # inconsistent. That helper normalizes because a misplaced OBSERVATION has one
    # unambiguous repair (promote it into `observation`) and losing it is the
    # failure it prevents. Here there is no such repair: nothing can infer whether
    # the writer meant true or false, and the field gates a DESTRUCTIVE operation,
    # so guessing would silently decide which entry gets evicted. The refusal is
    # recoverable in-turn — the writer re-appends with a boolean — and the two
    # measured strings recurring nine times each is what silence bought.
    if root_slot_for_validation in CAPTURE_SLOTS and isinstance(item, dict):
        _lb = item.get("load_bearing")
        if _lb is not None and not isinstance(_lb, bool):
            return Response.error(
                400, "validation_failed",
                f"capture slot {root_slot_for_validation!r}: `load_bearing` must "
                f"be a JSON boolean (true/false) or be omitted; got "
                f"{type(_lb).__name__} {str(_lb)[:80]!r}. It is not a free-text "
                f"field: it gates eviction-exemption and the carrier push, and "
                f"every reader tests it for truthiness, so a non-empty string "
                f"silently counts as true. If that text is an observation, put it "
                f"in `observation` (or another content key) and set "
                f"`load_bearing` to true or false.")

    # : one string confidence in the micro slot made every later batch-micro raise before
    # any write, so a micro takes a JSON number or none. TWIN of core/scripts/wm.py cmd_append.
    if root_slot_for_validation == "micro_hypotheses" and isinstance(item, dict):
        _conf = item.get("confidence")
        if _conf is not None and (isinstance(_conf, bool) or not isinstance(_conf, (int, float))):
            return Response.error(
                400, "validation_failed",
                f"micro_hypotheses `confidence` must be a JSON number or be omitted; got "
                f"{type(_conf).__name__} {str(_conf)[:40]!r}. Append the number (0.85, not \"0.85\").")

    if root_slot_for_validation == "knowledge_debt" and isinstance(item, dict):
        try:
            _validate_knowledge_debt_entry(ctx, item)
        except ValueError as e:
            return Response.error(400, "validation_failed", str(e))

    # : the slot's two consumers index fields (node_key, created), so a
    # bare string is refused here instead of crashing a sweep later, and an entry
    # filed without `created` gets the append time (the true filing time, not a
    # backfill) so the sweep's auto-resolve compare can run. TWIN of core/scripts/wm.py.
    if slot == "knowledge_debt":
        if not isinstance(item, dict):
            return Response.error(
                400, "validation_failed",
                "knowledge_debt entries must be JSON objects (node_key, reason, priority); "
                f"got {type(item).__name__} (g-115-7026)")
        if not item.get("created"):
            item["created"] = item["_item_ts"]

    # : promote improvised content keys into `observation` BEFORE the
    # entry is persisted, so every downstream reader sees the canonical shape.
    #  F1: this LIVE daemon path printed nothing on promotion, so in
    # production the rate of worker key improvisation was unobservable exactly
    # where it happens; the CLI twin's stderr line was the wrong twin. This is
    # the daemon's existing advisory channel (the [wm_write] WARN print in
    # _read_yaml above) — read before copying, per the goal.
    if root_slot_for_validation == "spark_capture" and isinstance(item, dict):
        _promoted = _normalize_spark_capture_entry(item)
        if _promoted:
            print(f"[wm_write] WARN: spark_capture: promoted '{_promoted}' -> "
                  f"'observation' (g-115-7795)", file=sys.stderr)

    # : initialized OUTSIDE the try so every return path can report it.
    # A name defined only inside the array branch would NameError on a scalar
    # append — a failure landing in the one place nobody is watching.
    _evicted = 0
    # : same reason. None = no archive applies to this append (not a
    # capture lane, not a Body WM, or under cap), a different fact from 0 archived.
    _evicted_archived = None
    # : same reason. How many of `evicted` were unflagged sq-013 relays
    # mirrored into the carrier before removal; 0 on every path that evicts none.
    _evicted_relays_carried = 0
    _eviction_deferred = 0
    # : same reason. None = not deferred; else why the lane is over cap.
    _eviction_deferred_reason = None
    # : same reason, and the same trap — the post-lock push below reads
    # this on EVERY append, including the scalar and error paths that never
    # reach the branch that sets it.
    _carrier_path = None
    #  F6: THREE-VALUED on purpose, and None is a distinct fact — "no
    # carrier write was attempted for this append" (not a capture slot, or the
    # entry is not load_bearing and no evicted relay was carried, ).
    # Collapsing it into False would make "nothing
    # to deliver" byte-indistinguishable from "delivery failed", which is the
    # always-reports-clear defect this field exists to remove, pointed the other
    # way. Same shape as verify-check-eval's all_passed:null (guard-1760) and as
    # this wrapper's own absent-placement branch, which prints nothing because
    # "the resolver never ran" is a third fact rather than a placement.
    _carrier_pushed = None
    # : same NameError trap as the two above — the response builder reads
    # both on EVERY append, including the scalar and upsert paths that never reach
    # the eviction branch.
    # : same trap, third instance. `placement` reports WHICH of the two
    # physical locations this slot occupies — the YAML top level, or under the
    # `slots:` mapping. It is DERIVED from _resolve_slot's own routing decision a
    # few lines below, never from a restated copy of TOP_LEVEL_KEYS: a second copy
    # of that set would drift, and the drift would be invisible because both
    # answers still look like valid placements. None means the resolver never ran
    # (an early error return) — a different fact from either placement.
    _placement = None

    try:
        with _wm_lock(ctx):
            data = _read_yaml(_wm_path(ctx))
            if not data:
                return Response.error(400, "not_initialized",
                                      "working memory not initialized (run wm init)")
            parent, key, is_top = _resolve_slot(data, slot)
            # : capture the routing decision at the one place it is
            # made. `is_top` IS the answer the caller cannot otherwise see.
            _placement = "top-level" if is_top else "slots"
            if parent is None:
                return Response.error(400, "unresolvable_slot",
                                      f"cannot resolve path '{slot}'")
            arr = parent.get(key)
            # : refuse BEFORE minting the lane below. THIS is the LIVE
            # copy; the wm.py twin exists for parity (guard-742).
            _refusal = _unknown_lane_refusal(slot, arr is not None)
            if _refusal:
                return Response.error(400, "unknown_slot", _refusal)
            if arr is None:
                parent[key] = []
                arr = parent[key]
            # SELF-HEAL the int-in-LIST-slot collision (2026-08-16, worker-loop
            # Phase 4b outage). The TOP-LEVEL `goals_completed_this_session` is
            # canonically a LIST of hand-off rows (default [] in _default_wm);
            # the same NAME is an int COUNTER under loop_state and an int
            # PARAMETER to consolidate. A writer that collapses the two leaves
            # an int here, and an int carries no rows — so it is ALWAYS
            # corruption, never data. Measured on 3 of 3 forked Bodies checked
            # (alpha, alpha+foxtrot): every Phase 4b append was
            # refused `not_a_list`, body-merge's list/int type-mismatch branch
            # then dropped the Body's contribution silently, merged_goal_ids
            # stayed [], and the retrospective lane wired the same day never
            # fired (msg-20260816-194710-alpha-5109). One stray int disabled the
            # lane for the Body's whole life. Heal to [] and CONTINUE, loudly:
            # the refusal protected nothing (the int is not a value anyone
            # reads), while the heal restores the lane on the next append.
            # Widened from int/float to ANY scalar 2026-08-30: a STRING got in
            # the same way (`wm-set.sh goals_completed_this_session '<timestamp>'`,
            # 2026-08-28, live deployment), 36 of 51 cloned sessions inherited
            # it, and the int-only heal left every worker close refused for 39
            # hours — a string carries no rows either. Scoped to LIST_ROW_SLOTS;
            # every other slot's type mismatch still refuses. TWIN of
            # core/scripts/wm.py cmd_append — keep in sync; this daemon copy is
            # the LIVE path (guard-742).
            _healed_scalar = None
            if is_top and key in LIST_ROW_SLOTS and arr is not None and not isinstance(arr, list):
                _healed_scalar = arr
                parent[key] = []
                arr = parent[key]
            if not isinstance(arr, list):
                return Response.error(400, "not_a_list",
                                      f"'{slot}' is {type(arr).__name__}, not a list")
            # knowledge_debt UPSERT-BY-node_key (, 2026-08-06).
            # TWIN of core/scripts/wm.py cmd_append — keep both in sync; this
            # daemon copy is the LIVE path (wm-append.sh is daemon-routed, so
            # the CLI edit alone changes nothing: guard-742). Measured before
            # the fix: 10 entries for 5 distinct node_keys across 3 scans,
            # limit 15. The reflect tree-lint re-flags the TOP 5 by
            # retrieval_count every maintain pass and that set is stable by
            # construction, so blind appends saturate the slot with re-records
            # and the FIFO eviction below then drops genuine debt from the
            # other writers within ~3 scans. Upsert (not skip) because the
            # newer scan carries fresher counts; _item_ts is preserved so a
            # node that keeps re-flagging cannot indefinitely renew its own
            # eviction priority over older, never-serviced debt.
            # SELF-HEALING: collapse ALL matches, not just the first — a
            # replace-first-and-break prevents NEW duplicates but never
            # converges a slot that ALREADY holds them. TWIN of core/scripts/
            # wm.py cmd_append; keep in sync.
            _upserted = False
            if root_slot_for_validation == "knowledge_debt" and isinstance(item, dict):
                _nk = item.get("node_key")
                if _nk:
                    _matches = [_i for _i, _e in enumerate(arr)
                                if isinstance(_e, dict) and _e.get("node_key") == _nk]
                    if _matches:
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
            # 2026-11-15): 5 of 6 slot entries were one relay (same goal_id,
            # same 1,672-char observation) under five _item_ts stamps, so a
            # whole-record comparison never matched and four copies pinned
            # cap slots. Keyed on (goal_id, observation, sq_trigger) and scoped
            # to spark_capture only: sensory_buffer repeats carry signal. A
            # byte-identical copy is not re-added; if the new one is flagged
            # load_bearing and the held one is not, the flag is kept.
            # TWIN of core/scripts/wm.py cmd_append — keep in sync (guard-742).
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
            # Enforce array limits.
            config = _read_config(ctx)
            pruning = _get_pruning_config(config)
            limits = pruning.get("array_limits", {})
            root_slot = slot.split(".")[0]
            limit = limits.get(root_slot)
            if limit and len(arr) > limit:
                # : evict UNFLAGGED before load-bearing. Byte-identical
                # mirror of wm.py::_eviction_sort_key — this is the LIVE copy
                # (wrappers are daemon-only), so the wm.py edit alone would be
                # inert at runtime (the  bug class). Rationale for the
                # ordering, and the 237-entry measurement behind it, live on the
                # wm.py definition; keep the two in sync.
                # : the entry THIS call just added must never be its
                # own eviction victim. MEASURED on the live append path (alpha
                # worker Body, 2026-08-17) against spark_capture at cap
                # 50 with 50/50 load_bearing: an UNFLAGGED append returned rc=0
                # and the entry was simply ABSENT afterwards, while a FLAGGED
                # append in the same probe SURVIVED (that flagged control is
                # what proves the write path was live and the absence real).
                # Cause: the sort puts unflagged first and pop(0) takes it, so
                # in a lane saturated at 100% flagged the newcomer sorts to
                # index 0 and destroys itself. The lane was therefore
                # selectively deaf to exactly the entries an honest reporter
                # marks routine, and the saturation was self-reinforcing --
                # only flagged entries survived, so the rate stayed 100%, which
                # is how load_bearing became a constant and stopped carrying
                # the triage signal it exists for.
                # An append that is silently undone is not a cap; it is a write
                # failure that reports success. When the lane is 100% flagged
                # the key has no variance and cannot prioritise anything, so
                # falling through to the oldest peer is both the only remaining
                # order and the right one. Priority is otherwise untouched:
                # unflagged peers are still evicted before flagged ones.
                # TWIN of core/scripts/wm.py cmd_append -- keep in sync; this
                # daemon copy is the LIVE path (guard-742/547).
                # : the guard above is PER-CALL and therefore could not
                # bound the lane. It protects `item` only while THIS call runs;
                # on the next append the previous newcomer is an unprotected
                # unflagged peer that sorts first and is popped. N consecutive
                # unflagged appends into a saturated lane kept exactly ONE — 90%
                # loss at N=10, measured deterministically in , and
                # invisible to every single-call test. The fix is a PER-WINDOW
                # reserved floor: a property of the LANE, so it survives across
                # calls. Both protections stay; they are scoped to different
                # units (guard-4236) and neither substitutes for the other.
                # Above the floor the priority key is untouched. Below it the
                # oldest FLAGGED entry is evicted instead — the stated cost,
                # since a lane at 100% flagged has no variance left in the key.
                # : this stays INLINE on purpose. Extracting it behind a
                # helper was tried and reverted — test_capture_fast_lane.py
                # ::test_daemon_eviction_key_is_defined_and_actually_called
                # asserts `key=_eviction_sort_key` appears inside append_slot
                # precisely so a mirrored-but-uncalled helper cannot pass a
                # definition check while changing nothing at runtime (the
                #  class). One level of indirection defeats that
                # textual guard, and the guard is worth more than the tidiness.
                # : on a Body WM a capture victim is archived beside the
                # WM BEFORE it is popped. An archive that fails KEEPS the victim
                # (break) until the lane passes limit * EVICTION_ARCHIVE_CEILING;
                # past that the bound wins and the pop is reported unarchived.
                # Routed-to-Body is decided exactly as _wm_path decides it. TWIN
                # of wm.py enforce_slot_limit(may_evict=) + cmd_append.
                _sid = (ctx.headers.get("x-mind-sid") or "").strip()
                _archive_file = None
                _protect = None
                _archive_kept = False
                _relay_carrier = None
                if (root_slot in CAPTURE_SLOTS and _sid
                        and _wm_path(ctx) == ctx.paths.body_wm_path(_sid)):
                    _archive_file = _wm_path(ctx).parent / CAPTURE_EVICTION_ARCHIVE
                    _evicted_archived = 0
                    # : the module that carries an evicted sq-013 relay
                    # (None degrades to the old behaviour: archived, not carried).
                    _relay_carrier = _carrier_mod(ctx)
                    # : the archive above has no reader (nothing replays
                    # it; the reducer's merge reads only the Body WM), so a victim
                    # it holds is on file, NOT delivered. An UNFLAGGED entry of a
                    # goal this Body worked is the reducer's to read at close and
                    # exists nowhere else (the carrier mirrors flagged entries
                    # only, guard-6181; the one exception is an sq-013 relay,
                    # carried as it is evicted, ): it is protected from
                    # eviction while the lane is under EVICTION_ARCHIVE_CEILING x
                    # its cap, then the bound wins.
                    # : "worked" is every goal in the claim ledger (in
                    # flight, released with progress, or completed) plus the rows
                    # of the top-level `goals_completed_this_session`. That list
                    # is written AFTER a close, so on its own it left a unit's
                    # first capture, and every capture of a unit released with
                    # progress, as the first victims. Per-WINDOW, not per-call
                    # (guard-4236): membership is a property of the entry and of
                    # the ledger and list, so it holds on every later append. A
                    # ledger that cannot be read adds nothing: the policy is then
                    # the hand-off rows alone. TWIN of core/scripts/wm.py
                    # cmd_append; this daemon copy is the LIVE path (guard-742/547).
                    _worked = set()
                    _worked.add("worker-stop")  # : the stop relay writes under the session-level goal id worker-stop (worker-relay.md), which no claim ledger holds, so its notes were the first victims of the very append that relays the next one.
                    _rows = data.get("goals_completed_this_session")
                    for _r in (_rows if isinstance(_rows, list) else []):
                        _g = _r.get("goal_id") if isinstance(_r, dict) else _r
                        if isinstance(_g, str):
                            _worked.add(_g)
                    try:
                        _worked.update((_wm_path(ctx).parent / BODY_CLAIMS_LEDGER)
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
                elif root_slot == "knowledge_debt":
                    # , the cap-eviction half: a debt row popped at the
                    # cap (guard-7701) left no trace anywhere. It gets the archive
                    # the capture lanes have: same file name, same row schema, same
                    # keep-on-failure bound. On a Body WM the file sits beside it, as
                    # for captures. On the AGENT-WIDE WM it sits in sessions/, NOT
                    # beside the WM: sessions/ is _EXCLUDE_DIRS-pruned and
                    # machine-local, so the own-cloud sync can never rewrite it
                    # mid-append, which is the reason the capture archive stays off
                    # that WM (see the block above EVICTION_ARCHIVE_CEILING). No
                    # relay, floor protection or carrier: those are capture
                    # concepts, so _protect and _relay_carrier stay None. TWIN of
                    # core/scripts/wm.py cmd_append; this daemon copy is the LIVE
                    # path (guard-742/547).
                    _archive_file = (
                        _wm_path(ctx).parent
                        if _sid and _wm_path(ctx) == ctx.paths.body_wm_path(_sid)
                        else ctx.paths.sessions_root) / CAPTURE_EVICTION_ARCHIVE
                    _evicted_archived = 0
                    try:
                        assert_not_cruft(_archive_file.parent, "mkdir (wm_write knowledge_debt archive)")
                        _archive_file.parent.mkdir(parents=True, exist_ok=True)
                    except OSError:
                        pass  # the append then fails, and the victim is KEPT
                arr.sort(key=_eviction_sort_key)
                _floor = _unflagged_floor(limit)
                # Sorted (flag, ts) => unflagged are the PREFIX, so this count is
                # also the index of the oldest FLAGGED entry.
                _n_unflagged = sum(1 for x in arr if not _is_flagged(x))
                while len(arr) > limit:
                    _victim = (_n_unflagged
                               if (len(arr) - _n_unflagged) > limit - _floor
                               else 0)
                    if arr[_victim] is item and len(arr) > 1:
                        _victim = (_victim + 1 if _victim + 1 < len(arr)
                                   else _victim - 1)
                    if _protect is not None and _protect(arr[_victim]):
                        # Stay inside the class the floor chose (unflagged prefix
                        # or flagged suffix): crossing it would hand the lane's
                        # reserved unflagged share to flagged peers.
                        _span = (range(_n_unflagged) if _victim < _n_unflagged
                                 else range(_n_unflagged, len(arr)))
                        _alt = next((_i for _i in _span
                                     if arr[_i] is not item and not _protect(arr[_i])),
                                    None)
                        if _alt is None:
                            break
                        _victim = _alt
                    if _archive_file is not None:
                        if archive_evicted_capture_local(
                                _archive_file, root_slot, arr[_victim],
                                "append_array_limit"):
                            _evicted_archived += 1
                        elif len(arr) <= limit * EVICTION_ARCHIVE_CEILING:
                            _archive_kept = True
                            break
                    # : the victim is certain to be popped from here (a
                    # failed archive that keeps it has already broken out above),
                    # so an unflagged sq-013 relay is carried NOW or it is on file
                    # and delivered to no reader. The helper declines everything
                    # else. `_carrier_path` is what the post-lock push keys on.
                    if _relay_carrier is not None:
                        _relay_path = _relay_carrier.record_evicted_relay(
                            _wm_path(ctx), root_slot, arr[_victim],
                            world_dir=ctx.paths.world)
                        if _relay_path is not None:
                            _carrier_path = _relay_path
                            _evicted_relays_carried += 1
                    if _victim < _n_unflagged:
                        _n_unflagged -= 1
                    arr.pop(_victim)
                    _evicted += 1
                _eviction_deferred = len(arr) - limit if len(arr) > limit else 0
                # Why the lane is over cap: the archive write failed, else every
                # candidate was protected. One reason per call: the loop stops at
                # the first deferral.
                if _eviction_deferred:
                    _eviction_deferred_reason = (
                        "archive_failed" if _archive_kept else "readable_protected")
                # : this eviction used to be entirely silent — rc=0,
                # {"ok": true}, nothing recorded. Measured on one worker Body:
                # 215 capture entries destroyed (exp_capture 115, spark_capture
                # 86, hyp_capture 14), which is the ONLY channel a worker's
                # execution learning has, since it skips every reducer-only phase.
                #
                # The counter is a TOP-LEVEL key, NOT slot_meta, and that choice is
                # load-bearing rather than stylistic: body-merge.py merges slot_meta
                # REDUCER-WINS (only Body-only metas are added), so a counter there
                # is discarded at generalize-down — the same silent loss one layer
                # up. Top-level keys route through _merge_value, where a nested int
                # gets the 3-way-delta SUM, so counts aggregate across Bodies.
                _record_capture_evictions(data, root_slot, _evicted)
            if not is_top:
                _update_modified(data, slot)
            _write_wm(_wm_path(ctx), data)
            # : mirror a LOAD-BEARING capture into this Body's
            # carrier so capture_fast_lane can see it from ANOTHER box.
            # sessions/ is sync-excluded and machine-local, so without this the
            # lane can only ever reach same-box Bodies — the one case it was not
            # built for. The carrier is WORLD-rooted since  (the
            # session/-rooted destination this comment used to name was inside
            # the own-cloud claim fence, so every non-reducer push raised
            # NoClaimError); `world_dir` is passed from the request context
            # because path-resolution.md forbids a daemon path resolving through
            # a module-level constant. TWIN of core/scripts/wm.py
            # cmd_append; this daemon copy is the LIVE path (wm-append.sh is
            # daemon-routed, so the wm.py edit alone is inert: guard-742).
            # Local append only, INSIDE the lock so carrier order matches WM
            # order; the store push happens after the lock is released.
            if (root_slot_for_validation in CAPTURE_SLOTS
                    and isinstance(item, dict) and item.get("load_bearing")):
                _cm = _carrier_mod(ctx)
                if _cm is not None:
                    # `or _carrier_path`: keep the path an evicted relay set in the
                    # loop above (); both name this Body's one carrier.
                    _carrier_path = _cm.record_local(
                        _wm_path(ctx), root_slot_for_validation, item,
                        world_dir=ctx.paths.world) or _carrier_path
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    # Push OUTSIDE the lock, deliberately: the WM lock is stale_seconds=10 and
    # this is a network round trip, so holding it here would let a slow store
    # look like a crashed writer and hand the lock to a second writer. A failed
    # push is self-healing — the next append re-pushes the WHOLE carrier.
    if _carrier_path is not None:
        _cm = _carrier_mod(ctx)
        if _cm is not None:
            # ASSIGN, never a bare statement (guard-5324): push() returns a bool
            # by contract and swallows its own transport failure, so a discarded
            # return made a total delivery failure byte-indistinguishable from
            # total success. The carrier's one failure message is emitted ONCE
            # PER PROCESS to stderr, which on this path is the DAEMON's log, not
            # the caller's terminal — so for a caller the absence of that line
            # was the only available evidence, and rb-5828 says a green check
            # that cannot be shown to go red is not evidence at all.
            # WHAT True MEANS, precisely, because overclaiming here would ship a
            # new always-clear signal into the goal that exists to kill them: the
            # backend write RETURNED WITHOUT RAISING. It is an ATTEMPT, not a
            # verified delivery — this module's own docstring records a carrier
            # holding 151,390 local bytes whose S3 key was ABSENT, and only an
            # authoritative read-back can settle presence.
            _carrier_pushed = bool(_cm.push(_carrier_path))

    # : `evicted` is always present (0 on the common path) so a caller
    # can branch on it without a key-existence check, and so a non-zero value is
    # visible in the same breath as the write that caused it.
    # : `placement` is always present, for the same reason `evicted`
    # is — a caller must be able to branch on it without a key-existence
    # check, and the write that CAUSED a placement is the only moment the
    # answer is free. Measured both directions in one session: reading the
    # wrong level returns a clean, plausible 0 that is byte-identical to
    # "this slot is empty", so a caller who guesses wrong gets no error.
    #  F6: `carrier_pushed` is always present for the same reason
    # `evicted` and `placement` are — a caller must be able to branch on it
    # without a key-existence check, and the write that CAUSED the push is the
    # only moment the answer is free. true = the store write returned without
    # raising, false = it failed and this entry is local-only until the
    # close-time full merge, null = no carrier write was attempted.
    # : `evicted_archived` (null = no archive applies, else how many of
    # `evicted` have a copy) and `eviction_deferred` (victims KEPT because their
    # archive failed, so the lane is over cap by this much) are always present too.
    # : `eviction_deferred_reason` is always present too: null when
    # nothing was deferred, else "archive_failed" or "readable_protected".
    # : `evicted_relays_carried` is always present too: how many of
    # `evicted` were unflagged sq-013 relays mirrored into the carrier before
    # removal (0 when none). When it is non-zero `carrier_pushed` reports THAT push
    # even though the appended entry itself was not flagged.
    out = {"ok": True, "slot": slot, "evicted": _evicted,
           "evicted_archived": _evicted_archived,
           "eviction_deferred": _eviction_deferred,
           "eviction_deferred_reason": _eviction_deferred_reason,
           "evicted_relays_carried": _evicted_relays_carried,
           "placement": _placement, "carrier_pushed": _carrier_pushed}
    if _healed_scalar is not None:
        # Surface the heal in the SAME response as the write, never silently:
        # a caller that reads `healed_from` non-null knows this Body's slot had
        # been collapsed to a scalar and that a writer upstream still needs
        # finding (test fixtures were the measured writer —  class;
        # a Body's wm-set of a timestamp was the 2026-08-28 one).
        out["healed_from"] = f"{type(_healed_scalar).__name__}:{_healed_scalar}"
        out["warning"] = (f"goals_completed_this_session was a {type(_healed_scalar).__name__} "
                          "(a counter's name or a last_*-style stamp written into the "
                          "top-level hand-off LIST); reset to [] before appending — find the writer")
    # : an UNFLAGGED sq-013 relay on a Body WM waits for the Body to
    # close. The fast lane mirrors load_bearing entries ONLY, and a box holding no
    # RUNNING claim never pushes sessions/ (guard-1579), so on a parked or active
    # worker "until close" can be never: 6 of 31 relays were stranded at one /stop
    # (measured in ; guard-6181 states the rule). The response to the
    # write that caused it is the last moment the writer can still flag the entry,
    # and wm-append.sh's `warning` branch is the
    # consumer that displays it. Routed-to-Body is decided exactly as the eviction
    # archive above decides it. TWIN of wm.py cmd_append (a stderr line).
    # `warning` must stay the LAST key of `out`: the wrapper's greedy sed reads to
    # the final quote on the line.
    if (root_slot_for_validation == "spark_capture" and isinstance(item, dict)
            and item.get("sq_trigger") == "sq-013" and not item.get("load_bearing")):
        _warn_sid = (ctx.headers.get("x-mind-sid") or "").strip()
        if _warn_sid and _wm_path(ctx) == ctx.paths.body_wm_path(_warn_sid):
            out["warning"] = UNFLAGGED_RELAY_WARNING
    # : an UNFLAGGED hyp_capture entry on a Body WM is hypothesis
    # evidence the reducer never receives before close: the carrier mirrors
    # load_bearing entries only. MEASURED 2026-11-25: the carrier of the Body
    # that worked  held 100 records and ONE hyp_capture while six
    # were written. The response to the write that caused it is the last moment
    # the writer can still flag the entry. `warning` stays the LAST key of `out`
    # below: the wrapper's greedy sed reads to the final quote on the line.
    if (root_slot_for_validation == "hyp_capture" and isinstance(item, dict)
            and not item.get("load_bearing")):
        _warn_sid = (ctx.headers.get("x-mind-sid") or "").strip()
        if _warn_sid and _wm_path(ctx) == ctx.paths.body_wm_path(_warn_sid):
            out["warning"] = UNFLAGGED_HYP_CAPTURE_WARNING
    return Response.json(out)


# ---------------------------------------------------------------------------
# POST /v1/wm/clear
# ---------------------------------------------------------------------------

def clear_slot(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/wm/clear?slot= — null a scalar or [] an array slot."""
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    slot = (ctx.query.get("slot") or "").strip()
    if not slot:
        return Response.error(400, "missing_param", "query parameter 'slot' required")

    try:
        with _wm_lock(ctx):
            data = _read_yaml(_wm_path(ctx))
            if not data:
                return Response.error(400, "not_initialized",
                                      "working memory not initialized")
            parent, key, is_top = _resolve_slot(data, slot)
            if parent is None:
                return Response.error(400, "unresolvable_slot",
                                      f"cannot resolve path '{slot}'")
            current_val = parent.get(key) if isinstance(parent, dict) else None
            root_slot = slot.split(".")[0]
            if isinstance(current_val, list) or root_slot in ARRAY_SLOTS:
                parent[key] = []
            else:
                parent[key] = None
            if not is_top:
                _update_modified(data, slot)
            _write_wm(_wm_path(ctx), data)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    return Response.json({"ok": True, "slot": slot})


# ---------------------------------------------------------------------------
# POST /v1/wm/drain-goals
# ---------------------------------------------------------------------------

def drain_goals(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/wm/drain-goals?slot=  body: JSON array of goal ids.

    Subtractive drain of a capture lane: removes every entry whose `goal_id` is
    in the posted set and keeps everything else. g-115-7366 — `exp_capture` and
    `encoding_capture` had readers and NO drain site anywhere in the tree. The
    cap then decides only the SYMPTOM: a capped lane parks at cap and evicts its
    oldest entry silently on every append, an uncapped one grows without bound
    (measured 2026-08-24: spark 50/50, exp 20/20, hyp 10/10, encoding 931).

    WHY A HANDLER AND NOT A READ-FILTER-`set` IN THE CALLER (guard-3881). A
    caller that reads the slot, decides outside the lock, then POSTs the whole
    surviving list to /v1/wm/set performs a full-slot OVERWRITE of a stale
    snapshot: anything appended between its read and its write is destroyed.
    guard-3881 requires the candidate predicate to be re-asserted INSIDE the
    write lock, and guard-364's "hold the lock across the read-modify-write" is
    explicitly not enough. This file already carries the proof, in `set_slot`'s
    loop_state branch, whose CAS exists because "a >10s stall lets a peer
    stale-break this lock and write" — the WM lock is stale-breakable, so even a
    correctly-held lock does not make an overwrite safe.

    Applying the filter HERE makes the operation a genuine SUBTRACTION rather
    than an overwrite, which is what removes the hazard rather than narrowing
    its window: an entry this handler never saw is either not in the drained set
    (and survives, because the surviving list is derived from data read under
    THIS lock) or is in it (and removing it is correct anyway). No CAS is needed
    because the operation is idempotent and order-independent — which the
    loop_state counter merge is not.

    Scoped to CAPTURE_SLOTS on purpose: this is the only destructive goal-keyed
    primitive in the WM surface, and a lane outside the capture set should widen
    it deliberately rather than inherit it.

    Deliberately has NO wm.py CLI twin, unlike the other eight handlers. The
    wrappers are daemon-only (`.claude/rules/no-python-cli-fallback.md`), so a
    twin would have zero callers, and `core/config/verification-checklist.md`
    pins wm.py at nine subcommands. The asymmetry is a choice, not drift.
    """
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    slot = (ctx.query.get("slot") or "").strip()
    if not slot:
        return Response.error(400, "missing_param", "query parameter 'slot' required")
    if slot not in CAPTURE_SLOTS:
        return Response.error(
            400, "slot_not_drainable",
            f"drain-goals is scoped to capture lanes {list(CAPTURE_SLOTS)}; "
            f"refused '{slot}'")

    raw = (ctx.body or b"").decode("utf-8").strip()
    if not raw:
        return Response.error(400, "empty_body", "JSON array of goal ids required")
    try:
        posted = json.loads(raw)
    except json.JSONDecodeError as e:
        return Response.error(400, "invalid_json", str(e))
    if not isinstance(posted, list) or not posted:
        return Response.error(
            400, "empty_goal_ids",
            "a non-empty JSON array of goal ids is required — a drain with no "
            "ids is a caller defect, not a silent no-op")
    ids = {g for g in posted if isinstance(g, str) and g}
    if not ids:
        return Response.error(
            400, "empty_goal_ids",
            "no usable goal ids in the posted array (expected non-empty strings)")

    try:
        with _wm_lock(ctx):
            data = _read_yaml(_wm_path(ctx))
            if not data:
                return Response.error(400, "not_initialized",
                                      "working memory not initialized")
            parent, key, _is_top = _resolve_slot(data, slot)
            if parent is None:
                return Response.error(400, "unresolvable_slot",
                                      f"cannot resolve path '{slot}'")
            current = parent.get(key) if isinstance(parent, dict) else None
            if current is None:
                return Response.json({"ok": True, "slot": slot,
                                      "removed": 0, "kept": 0})
            if not isinstance(current, list):
                return Response.error(
                    400, "slot_not_a_list",
                    f"slot '{slot}' holds {type(current).__name__}, not a list")
            # Non-dict entries, and entries carrying NEITHER key, are KEPT: an
            # entry the classifier cannot classify must not be destroyed by it.
            #
            # `goal` IS AN ACCEPTED ALIAS FOR `goal_id` (). The slot
            # has no schema, and two writer shapes reached it: measured on the
            # live lane 2026-09-21 (alpha) — 1901 entries keyed `goal_id`,
            # 35 keyed `goal` only, 128 carrying neither. A goal_id-only match
            # cannot subtract those 35, and they are not scattered: their 26
            # goals occupy oldest-first ranks 0-13, i.e. the whole HEAD of the
            # queue. So the drain re-selected them every pass, re-ran their
            # handlers, and removed nothing — at k=3 (tight) and k=10 (normal)
            # it removed ZERO and the head never advanced. That is a WEDGE, not
            # a leak, and it is self-concealing: {"removed":N} still reads as
            # honest progress and a flat `kept` is pre-explained by arrivals.
            # guard-1802 — a drain predicate narrower than the population it
            # models reports clean forever.
            #
            # Widening the READ is the whole fix and needs no writer change; do
            # NOT assume the WRITE widens with it. Entries keyed `goal` are
            # subtractable from here on, while new records should still be
            # written with `goal_id`.
            # Replay-facing exclusion (): a goal the world declares
            # replay-excluded (`$WORLD_PATH/conventions/replay-excluded-goal-ids.json`)
            # is NEVER subtracted, even when this batch names its id — its
            # entries belong to the lane that owns the seal. Fail-open: no
            # declaration (or an unreadable one) drains everything the batch
            # names, exactly the pre- behavior. The matcher is the
            # shared one from _replay_exclusion.py so the read filter and the
            # drain classify an entry identically.
            from ._replay_exclusion import excluded_goal_ids, entry_goal_id
            excluded = excluded_goal_ids(ctx.paths.world)
            def _entry_goal(e):
                return entry_goal_id(e)
            keep = [e for e in current
                    if not (isinstance(e, dict) and _entry_goal(e) in ids
                            and _entry_goal(e) not in excluded)]
            removed_entries = [e for e in current
                               if isinstance(e, dict) and _entry_goal(e) in ids
                               and _entry_goal(e) not in excluded]
            removed = len(removed_entries)
            if excluded and removed:
                n_excluded = sum(1 for e in keep
                                 if _entry_goal(e) in excluded)
                if n_excluded:
                    # A count only — never the ids, never the entries. The
                    # verdict is read by the replay batch, which must not see
                    # what the seal hides.
                    parent[key] = keep
                    #  — record the removals in the consumed ring so
                    # the next merge does not re-deliver them. The excluded
                    # entries stay in `keep` and are NOT recorded (they are
                    # still present, so dedup by content already covers them).
                    _record_removed_hashes(ctx, data, slot, removed_entries)
                    _update_modified(data, slot)
                    _write_wm(_wm_path(ctx), data)
                    return Response.json({"ok": True, "slot": slot,
                                          "removed": removed,
                                          "kept": len(keep),
                                          "excluded_kept": n_excluded})
            if not removed:
                return Response.json({"ok": True, "slot": slot,
                                      "removed": 0, "kept": len(keep)})
            parent[key] = keep
            #  — record the removals in the consumed ring BEFORE the
            # single write below, so the drain's one _write_wm persists the
            # drained slot AND the ring atomically (no interleaving window).
            _record_removed_hashes(ctx, data, slot, removed_entries)
            # Capture lanes are never TOP_LEVEL_KEYS, so meta always advances
            # (guard-540). wm-prune reads slot_meta.updated_at for staleness; a
            # drain that left it untouched would age the lane from its last
            # APPEND and could evict survivors it just spared.
            _update_modified(data, slot)
            _write_wm(_wm_path(ctx), data)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    return Response.json({"ok": True, "slot": slot,
                          "removed": removed, "kept": len(keep)})


# ---------------------------------------------------------------------------
# POST /v1/wm/prune
# ---------------------------------------------------------------------------

def prune(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/wm/prune?dry_run=1 — mid-session pruning by config thresholds.

    Refuses a CONCURRENT prune with 409 instead of queueing behind it
    (g-115-9962). The client re-POSTs when RT_CURL_TIMEOUT expires — and it
    cannot tell a timeout from an unreachable daemon, because rt_curl maps
    curl's exit 28 and a connection failure to the same rc=3 — so without this
    gate a slow prune collects a queue of retries that each wait out the first
    one and then find nothing to do. Failing fast tells the caller the truth.
    """
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    gate = _prune_gate(_wm_path(ctx))
    if not gate.acquire(blocking=False):
        return Response.error(
            409, "prune_in_progress",
            "a prune is already running for this working memory; refusing to "
            "queue a second one behind it (g-115-9962)")
    try:
        return _prune_locked(ctx)
    finally:
        gate.release()


def _prune_locked(ctx) -> "Response":  # type: ignore[name-defined]
    """The prune body. Caller holds the per-WM prune gate."""
    from ..server import Response
    from ._jsonl_common import flag as _flag

    err = _require_agent_header(ctx)
    if err:
        return err
    dry_run = _flag(ctx.query, "dry_run")

    try:
        with _wm_lock(ctx):
            data = _read_yaml(_wm_path(ctx))
            if not data:
                return Response.error(400, "not_initialized",
                                      "working memory not initialized")
            config = _read_config(ctx)
            pruning = _get_pruning_config(config)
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
                if mins_since is not None and mins_since > stale_mins:
                    report["stale_slots"].append(
                        {"slot": slot_name, "minutes_stale": int(mins_since)})
                if (slot_name not in protected
                        and slot_name not in ARRAY_SLOTS
                        and slot_name not in MAP_SLOTS
                        and not _is_cadence_tracker(slot_name)
                        and slot_val is not None
                        and mins_since is not None
                        and mins_since > evict_mins):
                    if not dry_run:
                        slots[slot_name] = None
                        _update_modified(data, slot_name)
                    report["evicted_slots"].append(
                        {"slot": slot_name, "minutes_stale": int(mins_since)})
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
                            if slot_name in protected:
                                if slot_name == "known_blockers" and item.get("resolution") is not None:
                                    to_remove.append(i)
                                elif slot_name == "knowledge_debt" and item.get("resolved"):
                                    to_remove.append(i)
                            else:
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
                    if to_remove and not dry_run:
                        _update_modified(data, slot_name)
                if isinstance(slot_val, list) and slot_name in limits:
                    limit = limits[slot_name]
                    if len(slot_val) > limit:
                        # : DELIBERATELY pure FIFO — do NOT "unify" this
                        # with _enforce_slot_limit. That was tried and MEASURED
                        # here, and it is strictly worse for the payloads this
                        # lane exists to protect. The shared policy evicts
                        # UNFLAGGED first, but for a Body that has not CLOSED
                        # `load_bearing` is the ONLY delivery channel (the fast
                        # lane mirrors flagged entries out; unflagged ones are
                        # reachable only at generalize-down), so unflagged ==
                        # UNDELIVERED and flagged == a redundant second copy.
                        # At limit=10, floor=2, counting undelivered entries
                        # lost (FIFO vs shared policy): 8F+4U 0 vs 2; 4F+8U
                        # 0 vs 2; 2F+10U 0 vs 2; 10F+2U 0 vs 0; unflagged-older
                        # 2 vs 2. Never better, worse in 4 of 5. FIFO is
                        # flag-NEUTRAL and evicts by age alone, which protects
                        # the newest (still-undelivered) captures for free.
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
                        if _victims and slot_name in CAPTURE_SLOTS and not dry_run:
                            _archived_ok = archive_evicted_captures(
                                ctx.paths.agent, slot_name, _victims, "array_limit")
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
                        # Persist the tally. This path recorded evictions ONLY
                        # into the transient `report` above, so everything it
                        # destroyed was invisible to capture_evictions — the
                        # counter built to make exactly this loss measurable.
                        if not dry_run:
                            _record_capture_evictions(data, slot_name, _n)
                            _update_modified(data, slot_name)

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

            if not dry_run:
                _write_wm(_wm_path(ctx), data)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))

    return Response.json({"ok": True, "dry_run": dry_run, "report": report})


# ---------------------------------------------------------------------------
# POST /v1/wm/init
# ---------------------------------------------------------------------------

def init(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/wm/init — initialize working memory from template."""
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    try:
        data = _default_wm_data(ctx)
        slot_count = len(data.get("slots", {}))
        with _wm_lock(ctx):
            _write_wm(_wm_path(ctx), data)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))
    return Response.json({"ok": True, "slots": slot_count})


# ---------------------------------------------------------------------------
# POST /v1/wm/reset
# ---------------------------------------------------------------------------

def reset(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/wm/reset — reset to template, preserve identity + cadence slots."""
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    try:
        data = _default_wm_data(ctx)
        with _wm_lock(ctx):
            existing = _read_yaml(_wm_path(ctx))
            preserved = []
            for k in SESSION_IDENTITY_FIELDS:
                v = existing.get(k)
                if v is not None:
                    data[k] = v
                    preserved.append(k)
            # : top-level non-identity survivors. Reported separately
            # from `preserved` so the response never implies these are identity
            # fields — clear-identity must keep ignoring them.
            preserved_top_level = []
            for k in RESET_SURVIVING_TOP_LEVEL:
                v = existing.get(k)
                if v is not None:
                    data[k] = v
                    preserved_top_level.append(k)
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
            _write_wm(_wm_path(ctx), data)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))
    return Response.json({"ok": True, "preserved_identity": sorted(preserved),
                          "preserved_top_level": sorted(preserved_top_level),
                          "preserved_cadence": len(cadence_preserved),
                          "preserved_surviving": sorted(surviving_preserved)})


# ---------------------------------------------------------------------------
# POST /v1/wm/clear-identity
# ---------------------------------------------------------------------------

def clear_identity(ctx) -> "Response":  # type: ignore[name-defined]
    """POST /v1/wm/clear-identity — null SESSION_IDENTITY_FIELDS."""
    from ..server import Response

    err = _require_agent_header(ctx)
    if err:
        return err
    try:
        with _wm_lock(ctx):
            data = _read_yaml(_wm_path(ctx))
            if not data:
                return Response.json({"ok": True, "cleared": [],
                                      "detail": "not initialized; nothing to clear"})
            cleared = []
            for k in SESSION_IDENTITY_FIELDS:
                if data.get(k) is not None:
                    data[k] = None
                    cleared.append(k)
            if not cleared:
                return Response.json({"ok": True, "cleared": [],
                                      "detail": "already clear"})
            _write_wm(_wm_path(ctx), data)
    except OSError as e:
        return Response.error(500, "write_failed", str(e))
    return Response.json({"ok": True, "cleared": sorted(cleared)})


# ---------------------------------------------------------------------------
# GET /v1/wm/ages
# ---------------------------------------------------------------------------

def ages(ctx) -> "Response":  # type: ignore[name-defined]
    """GET /v1/wm/ages — slot age report (read-only)."""
    from ..server import Response

    data = _read_yaml(_wm_path(ctx))
    if not data:
        return Response.json({})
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
                mins_since_update = int((now - datetime.fromisoformat(updated)).total_seconds() / 60)
            except (ValueError, TypeError):
                pass
        if accessed:
            try:
                mins_since_access = int((now - datetime.fromisoformat(accessed)).total_seconds() / 60)
            except (ValueError, TypeError):
                pass
        slot_val = slots.get(slot_name)
        item_count = len(slot_val) if isinstance(slot_val, list) else None
        result[slot_name] = {
            "minutes_since_update": mins_since_update,
            "minutes_since_access": mins_since_access,
            "update_count": update_count,
            "item_count": item_count,
        }
    return Response.json(result)


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------

def register(routes) -> None:
    routes[("POST", "/v1/wm/set")] = set_slot
    routes[("POST", "/v1/wm/append")] = append_slot
    routes[("POST", "/v1/wm/clear")] = clear_slot
    routes[("POST", "/v1/wm/drain-goals")] = drain_goals
    routes[("POST", "/v1/wm/prune")] = prune
    routes[("POST", "/v1/wm/init")] = init
    routes[("POST", "/v1/wm/reset")] = reset
    routes[("POST", "/v1/wm/clear-identity")] = clear_identity
    routes[("GET", "/v1/wm/ages")] = ages
