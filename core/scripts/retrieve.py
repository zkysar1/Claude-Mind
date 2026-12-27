#!/usr/bin/env python3
"""Unified retrieval engine — single script call replaces the 5-phase retrieval protocol.

Reads ALL relevant data stores (tree nodes, reasoning bank, guardrails, pattern
signatures, experiences, experiential index), increments retrieval counters, and
returns a single JSON blob to stdout.

Usage:
    retrieve.sh --category <cat> --depth shallow|medium|deep   # metadata-only (default)
    retrieve.sh --category <cat> --full-content                # opt-in full bodies
    retrieve.sh --category "cat1,cat2" --depth medium          # multi-category
    retrieve.sh --supplementary-only --category <cat>          # skip tree nodes

DEFAULT IS METADATA-ONLY (Paper-Idea-1, 2026-04-23). Returns node keys,
summaries, match scores, utility counters — but NULLS the long-form body
text in supplementary stores (reasoning bank `content`, meta lesson `content`,
pattern signature long `description`) and cuts the other long fields (a
guardrail's `action_hint`, signature markers, experience summaries and anchors)
to their head and tail. Forces the LLM to triage before deep-reading. Request
whole fields explicitly with `--full-content` when the triage decision is
already made.

Tree node `.md` BODIES ARE NEVER RETURNED INLINE, in either mode. Retrieve
is the tree index; the LLM uses the Read tool on `entry["file"]` for any node
body it actually needs. Guardrail `rule` is preserved in both modes because
rules are what a caller acts on.

`--depth` controls TWO things, both depth-aware since 2026-05-09:
  1. Sibling/parent inclusion on tree-node matching: `deep` (default) adds
     D3+ direct-match siblings + matched-node parents after the direct-match
     phase. `shallow` and `medium` skip both — thin results from sparse
     categories are honest signal, not padding (gated 2026-04-23 after
     diagnostic showed parent/sibling channels contributed most retrieved-
     but-never-helpful entries; see the inline comment at the depth==deep
     branch).
  2. Supplementary-store cap: SUPPLEMENTARY_CAPS = {shallow:20, medium:40,
     deep:80} bounds reasoning_bank, guardrails, pattern_signatures
     output AFTER category filtering and utility sorting. Pre-2026-05-09
     these stores returned ALL active records (280-705 RB / 328 guardrails
     per call) regardless of category — the audit found ~75% had
     utilization_score=0. Counter-bump gating was already category-filtered
     since 2026-04-23; the result-filter (P0 #1) brings the returned set
     into alignment. Since g-115-7318 the LAST `relevance_reserved_slots`
     of that cap are reserved for the strongest query-token matches, because
     a pure utility cut is unreachable for any freshly-encoded entry (see
     `_relevance_floor`).

Experiences are governed by EXP_LIMITS (10/15/25); when a goal is in hand, up
to that many of the goal's own records are added on top (g-115-5619).
experiential_index stays unfiltered and uncapped: it is already category-keyed at
the file level.

Use --supplementary-only to skip tree node matching and only load reasoning bank,
guardrails, pattern signatures, experiences, and experiential index.

Matching strategies (applied in order, results merged):
  1. Substring: category appears in key/summary/topic (bidirectional)
  2. Entity index: category matches a semantic entity in _tree.yaml
  3. Word-prefix: hyphen-split words, prefix match (min 4 chars), -ies/-y folded
  4. Concept: .md front-matter entities matched against query tokens

Results are scored by match quality (not depth-first), so specific deep nodes
rank above generic parents when they match directly. Sibling inclusion adds
related D3+ nodes for context.
"""

import json
import os
import re
import sys
from datetime import date, datetime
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

from _paths import PROJECT_ROOT, WORLD_DIR, AGENT_DIR, CONFIG_DIR
from _rb_helpers import is_universal_rb, sort_universal_rbs
from trigger_firings import record_firing  #  telemetry — fail-open inside
# s4 (lodestar own-cloud): route store-file reads through the active backend so
# own-cloud materializes the current S3 object into the local cache before the
# raw read. On the default LocalBackend, ensure_local() is identity and refresh()
# is a no-op (zero added I/O) — the local read path is byte-for-byte unchanged.
from storage_backend import get_backend
# : the reader seam for the segmented content stores. Top-level import is
# safe HERE (unlike in mind_api/src/world/reasoning_bank.py, where it had to be
# lazy) because this module already imports `_paths` at :80, so the WORLD_DIR
# resolution it triggers is already paid. `_store_paths` below never lets its
# module-level WORLD_DIR reach a read — see that docstring.
from _utilization_store import store_paths as _seg_store_paths
from _utilization_store import dedup_by_id as _dedup_by_id
#  reader seam for the reasoning-bank/guardrails counter split. Reader-only
# and a no-op until the writer lands (see _utilization_store's module docstring).
# PER-STORE (`load_counters`), not merged: every _sort_by_utility call site is
# single-kind. A concurrent implementation imported `load_all_counters` here for a
# merged read; both landed in one merge, so this import block briefly bound
# `utilization_of` twice. One binding, one seam.
from _utilization_store import (load_counters as _load_counters,
                                utilization_of as _utilization_of)

# Universal meta-lessons cap in retrieve output — prevents framework-category
# entries from flooding domain retrieval. Tuned: 5 is enough to surface the
# top-utility meta-lessons without dominating the reasoning_bank result.
UNIVERSAL_RB_CAP = 5

# Collective domain stores (world/). None-guarded like EXP_PATH/EI_PATH below:
# WORLD_DIR is None on a pre-init deployment (the _paths.py hard-cut), and the
# daemon imports this module at load_all() before any world exists ().
# None is correct, not a placeholder — the daemon endpoint rebinds every one of
# these per-request from ctx paths (mind_api/src/endpoints/retrieve.py, the
# _swap_lock block), and CLI consumers None-guard (`if R.TREE_PATH else {}`).
TREE_PATH = WORLD_DIR / "knowledge" / "tree" / "_tree.yaml" if WORLD_DIR else None
RB_PATH = WORLD_DIR / "reasoning-bank.jsonl" if WORLD_DIR else None
GUARD_PATH = WORLD_DIR / "guardrails.jsonl" if WORLD_DIR else None
SIGS_PATH = WORLD_DIR / "pattern-signatures.jsonl" if WORLD_DIR else None

# Per-agent stores (agent directory)
#
# EXP_PATH is LIVE-ONLY, and that is an UNINTENDED reachability gap — NOT
# deliberate active forgetting (, measured 2026-08-04, echo,
# uname -r 6.8.0-136-generic). 1,722 records sit in experience-archive.jsonl
# that retrieve cannot surface. Recorded here so the next reader does not
# re-derive it; the evidence, in the order it settles the question:
#   - The sweep that fills the archive (experience.py cmd_archive_sweep) applies
#     (1) age>=30d AND retrieval_count==0, and (2) age>=90d AND utility_ratio<0.2,
#     with a "never archive high-value" guard requiring rc>=5 AND ur>=0.5.
#   - utility_ratio is 0.0 on 4,174 of 4,175 fleet records (and on 604 of 604 of
#     echo's own, which are ground truth rather than a mirror read) because its
#     recompute is UNREACHABLE DEAD CODE: experience.py cmd_update_field rejects
#     any dotted field name at L665, and the recompute at L687 fires only on a
#     dotted field name. So rule (2) degenerates to a PURE 90-DAY AGE CAP and the
#     protection guard is structurally unreachable — 0 of 4,175 records qualify,
#     and 174 archived records had rc>=5 (max 34). Tracked by ; the
#     class is guard-893's under-recorded-utilization trap.
#   - Its stated purpose is performance, not curation: , the recurring goal
#     that drives it, reads "Keeps live JSONL files small and fast."
#   - No consumer compensates — experiential-index.yaml holds 8 entries fleet-wide.
#   - The archive is a ONE-WAY DOOR: retrieval_count is bumped only on live
#     records, so rule (1)'s own criterion is self-fulfilling once a record lands
#     there (guard-731: never retire on retrieval_count==0 alone).
# DO NOT widen scope here alone. DO NOT INLINE — the twin at
# mind_api/src/endpoints/retrieve.py re-binds _r.EXP_PATH to the same live file
# per request, so a one-sided change fixes nothing (guard-130).
#
# COST NOW MEASURED, and BOTH halves of the prior "not free" claim were wrong
# (, 2026-08-12, zeta, uname -r 6.8.0-137-generic;
# counts are a mutable-data snapshot — re-measure before relying on them,
# guard-1876):
#   - SCAN: EXP_PATH is per-AGENT, so the fleet-wide "+70%" is the wrong
#     denominator. zeta = 726 live / 283 archive: +39% records, +24% bytes,
#     +3.7ms to parse the archive. The +3.7ms is a STANDALONE json.loads loop
#     over the file, NOT an in-situ measurement of this module's read path —
#     so treat it as an order-of-magnitude figure, not a regression baseline.
#     Against a real warm retrieve.sh call (657ms medium / 741ms deep, same
#     box, measured end-to-end) that is ~0.5%; even off by 10x it is ~5%.
#     Too small to justify a conditional either way.
#   - WRITE AMPLIFICATION: structurally absent, not merely small. The bump is
#     _locked_bump_jsonl(EXP_PATH, ...) — a HARDCODED path that re-reads that
#     one file whole under lock and no-ops on ids absent from it. Merging
#     archive records into `matching` CANNOT write to the archive. Verified by
#     reading the call site (load_experiences) and the helper (L241).
#   - REACH: the sort is stable and archive retrieval_count is 0 on 273/283, so
#     archive records land BELOW live ones automatically — tail-fill only, never
#     displacing a proven record. 67 of 139 categories change at deep; 45 return
#     ZERO today (61 records, incl. product categories lodestar-mycelium-gateway
#     and pearl-plan). 6 saturated categories hold 68% of live records and are
#     provably inert — the scan is paid there and buys nothing.
# DECISION: widen READ-ONLY, unconditionally (shape b). Rejected: (a) replace
# live with live+archive — displaces proven records; (c) bump on archive hit —
# re-arms the one-way door guard-731 warns about, and tail-fill already reaches
# them; (d) un-archive on retrieval — mutates two stores on a READ path, and
# rc==0 mostly means "never queried", not "proved unuseful". A lazy load (parse
# the archive only when live < limit) is a single-use branch guarding 0.5%.
# TO IMPLEMENT: derive the archive path from EXP_PATH at CALL time inside
# load_experiences — do NOT add a second module-level constant. The twin
# re-binds _r.EXP_PATH per request and calls this module's function, so a
# derived path follows the re-bind for free and cannot drift (guard-130);
# a second constant would need its own re-bind. Both comments move together
# (guard-2323). Tracked by .
EXP_PATH = AGENT_DIR / "experience.jsonl" if AGENT_DIR else None
EI_PATH = AGENT_DIR / "experiential-index.yaml" if AGENT_DIR else None

# Depth-differentiated limits (reintroduced 2026-04-23 after unification proved
# too broad). The 50/50/50 unification assumed "retrieval intelligence is in the
# LLM, not here" — but empirically the LLM couldn't triage 50+ tree nodes plus
# the full reasoning-bank and guardrails dumps per prime, collapsing positive
# feedback: 94% of rb and 100% of guardrails stayed at times_helpful=0.
# Tighter limits on shallow/medium force the scorer to surface only the best
# matches; deep stays wide for full-context exploration (reflection, research).
# See /06 diagnostics + 2026-04-23 joint feedback-pipeline diagnosis.
DEPTH_LIMITS = {"shallow": 15, "medium": 30, "deep": 50}
EXP_LIMITS = {"shallow": 10, "medium": 15, "deep": 25}

# Supplementary-store result caps (2026-05-09: P0 #1 from knowledge-system audit).
# Pre-fix, load_reasoning_bank / load_guardrails / load_pattern_signatures
# returned ALL active records regardless of category — every retrieval flooded
# the LLM with 280-705 RB entries + 328 guardrails. The audit found ~75% of
# those entries had utilization_score=0 (never helped a single decision after
# being retrieved). Counter-bump gating already filters by category since
# 2026-04-23, but the RETURNED set was not. This cap closes that gap:
# entries are filtered by `_entry_matches_category`, sorted by utility, and
# capped here. Deep stays generous for full-context exploration; shallow stays
# tight for quick lookups. Universal RBs are partitioned out before this cap
# applies (UNIVERSAL_RB_CAP=5 governs them).
SUPPLEMENTARY_CAPS = {"shallow": 20, "medium": 40, "deep": 80}

# Matching engine imported from shared module
from tree_match import (
    level_basis,
    build_concept_index, _match_nodes, _include_siblings,
    _include_parents, _whole_branch_expand, _score_and_limit, _compute_match_score,
    CHANNEL_SCORES, COSINE_BONUS_WEIGHT, _mmr_rerank, safe_num, _yaml_loader,
)

def _goal_id_is_terminal(goal_id):
    """True only when the local store POSITIVELY shows goal_id in a terminal state.

    g-115-5887. Deliberately reads world/aspirations.jsonl directly, WITHOUT
    get_backend().ensure_local(): this runs on every --goal-less retrieve, and a
    per-call S3 materialize of a ~35MB store would put a network round-trip on
    the retrieval hot path. Measured 2026-08-13 (alpha, a fleet box, uname -r
    6.8.0-137-generic, own-cloud): 34,966,142 bytes / 33 aspirations / 7,105
    goals; 51ms substring-prefiltered scan against a 0.53s warm retrieve (4.21s
    cold) — ~10% warm, ~1% cold, so no staleness/time heuristic is needed to
    afford it.

    The staleness that read accepts fails in the SAFE direction, which is the
    whole reason it is allowed. A stale local copy can only UNDER-report
    terminality (an older snapshot is strictly less likely to show a goal
    completed), so the worst case degrades to the exact pre-fix behaviour —
    return the gid — and never rejects a live goal. That asymmetry is why
    guard-980 ("read the store of record, not the local cache") does not bind
    here: guard-980 governs concluding ABSENCE, where a cold cache manufactures
    a false negative with real consequences. Every error path returns False for
    the same reason: a read failure must never suppress inference.

    Evicted goals are handled too. aspirations-evict-completed.py removes aged
    terminal goals from the live `goals` list, so a long-stale in_flight naming
    an evicted goal would otherwise read as "not found" -> not terminal — which
    is precisely the aged case this check exists for. The archived_census
    carries their ids, so they are consulted as well.
    """
    if not goal_id or WORLD_DIR is None:
        return False
    try:
        from _goal_census import TERMINAL_STATUSES, census_evicted_ids
        path = WORLD_DIR / "aspirations.jsonl"
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                # Cheap prefilter: the id must appear textually in the
                # aspiration's line for the goal (or its census tombstone) to
                # live there. A line may mention the id only as a REFERENCE in
                # some other goal's prose, so a match here is not a hit —
                # never return from this branch, fall through to the next line.
                if goal_id not in line:
                    continue
                asp = json.loads(line)
                for goal in (asp.get("goals") or []):
                    if goal.get("id") == goal_id:
                        return goal.get("status") in TERMINAL_STATUSES
                for status, ids in census_evicted_ids(asp).items():
                    if goal_id in ids:
                        return status in TERMINAL_STATUSES
    except Exception:
        return False
    return False


def _infer_in_flight_goal_id():
    """Infer the agent's current in-flight goal_id from team-state.yaml.

    Returns None if no MIND_AGENT binding, team-state missing, or no in_flight
    entry. Called when --goal is absent so utilization-feedback still fires —
    skills pass only --category (not --goal), which before this inference left
    retrieval-session.json unwritten and distill candidates with times_helpful=0
    AND times_noise=0. See g-115-137.

    Also returns None when the named goal is already TERMINAL (g-115-5887). The
    row is stamped inside aspirations-claim.sh, which ONLY world-source goals
    invoke (guard-2835), so a run of agent-queue goals leaves it naming a
    finished goal for an unbounded period — measured at 80 minutes stale, which
    then mis-stamped a manifest and made utilization-feedback refuse with
    goal_mismatch. This is a READ-SIDE validation: it never writes or clears the
    row, so the evidence g-306-233 still needs stays intact (guard-2835 rule 4
    and guard-2260 forbid remedying a stale row with a background sweep).

    And returns None unless the CALLING session is the agent's reducer
    (g-378-18813): the row names the reducer's goal, so a worker Body, an
    assistant or observer session, or a caller with no sid must not take it as
    its own. See the comment above the final check.
    """
    agent = os.environ.get("MIND_AGENT")
    if not agent or WORLD_DIR is None:
        return None
    ts_path = WORLD_DIR / "team-state.yaml"
    # s4: materialize via the backend so own-cloud reads the current S3 object,
    # not a stale local cache. team-state WRITES already route through the
    # backend (_fileops.locked_modify_yaml), so this read must match. Identity
    # on LocalBackend; best-effort — a genuinely missing file still returns None.
    ts_path = Path(get_backend().ensure_local(ts_path))
    #  sharding: the agent's live status is its ROW file
    # (world/team-state/agents/<agent>.yaml); the core file only carries a
    # pre-migration residual. Materialize the row via the backend too, then
    # read row-first with core fallback (newest-wins).
    from _team_state import read_agent_row, row_path as _ts_row_path
    try:
        get_backend().ensure_local(_ts_row_path(WORLD_DIR, agent))
    except Exception as e:
        # best-effort — a missing row falls back to the core residual
        try:  # report, never raise — see note_swallowed_backend_error ()
            from storage_backend import note_swallowed_backend_error
            # Recomputed rather than hoisted: _ts_row_path() is currently INSIDE
            # the guarded block, so lifting it out would let it raise. The nested
            # try covers the recompute.
            note_swallowed_backend_error(
                "ensure_local", _ts_row_path(WORLD_DIR, agent), e)
        except Exception:
            pass
    status = read_agent_row(WORLD_DIR, agent, core_path=ts_path) or {}
    inflight = status.get("in_flight")
    if not inflight or not isinstance(inflight, dict):
        return None
    gid = inflight.get("goal_id")
    if not (isinstance(gid, str) and gid):
        return None
    # : a non-empty-string check ALONE was the defect. Falling through
    # to None here routes the caller to the existing no-goal path (manifest not
    # goal-stamped) rather than to a WRONG goal, which is the strictly safer of
    # the two failure modes: an unstamped manifest loses attribution, a
    # mis-stamped one makes consumers act on another goal's identity.
    if _goal_id_is_terminal(gid):
        return None
    # : the in_flight row is AGENT-keyed with NO sid, and only the
    # reducer writes it (team-state-in-flight.sh stamps it only when this box's
    # running-session-id equals the claiming MIND_SID). So it names the
    # REDUCER's goal, and only the reducer session may read it back as its own:
    # rule 2 of _executing_goal, whose reader this uses (guard-2611: identical
    # predicate on both sides, whitespace stripped alike).
    #
    # Every other session that read it took a goal it was not executing:
    #   * a WORKER Body (, measured 2026-08-19: alpha worker SID
    #     d1aec55b, executing , stamped its manifest with ,
    #     the reducer's goal on another box);
    #   * an assistant or observer session, on the reducer's box or any other
    #     (the row lives in the shared world, so a chat session on a box where
    #     the agent runs no loop read the loop's goal from another box);
    #   * a caller that sent no sid.
    # The  gate stopped only the first and let the other two through
    # as "reducer", failing open so that sid-less callers kept 's goal
    # stamp. That premise no longer holds: bash-agent-inject exports MIND_SID
    # into every Bash call of a bound session, so the loop's own retrieves always
    # carry its sid, and the one hook that retrieves for a session
    # (user-prompt-retrieval-inject.sh) passes --read-only. A caller with no sid
    # is never the loop.
    #
    # Returning None routes the caller to the no-goal path, the same fail-safe
    # the terminal-goal check above chose. Downstream it also trips the 
    # auto-read-only gate: no counter bumps under the loop's goal, and no write
    # of the agent-wide retrieval-session.json, which is the loop's own manifest
    # on the reducer's box. A lost count beats a count attributed to a goal the
    # caller was not executing.
    #
    # The state dir comes from the module global AGENT_DIR, never a resolver:
    # the daemon swaps _r.AGENT_DIR per request (guard-2485), and swaps
    # MIND_SID from the x-mind-sid header, so both name the requester.
    from _executing_goal import read_reducer_sid
    from _paths import SESSION_DIRNAME
    sid = (os.environ.get("MIND_SID") or "").strip()
    state_dir = (AGENT_DIR / SESSION_DIRNAME) if AGENT_DIR is not None else None
    if not sid or sid != read_reducer_sid(state_dir):
        return None
    return gid

# ---------------------------------------------------------------------------
# Helpers: file I/O (same patterns as experience.py, pipeline.py)
# ---------------------------------------------------------------------------

def read_jsonl(path):
    """Read JSONL file, return list of dicts. Returns [] if missing/empty."""
    # s4: materialize from the active backend (own-cloud: pull the current S3
    # object into the local cache; LocalBackend: identity, no I/O) before the
    # raw read, so own-cloud never reads a missing/stale local cache.
    p = Path(get_backend().ensure_local(path))
    if not p.exists():
        return []
    items = []
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped:
                items.append(json.loads(stripped))
    return items

def _store_paths(path, kind):
    """Ordered content-store paths for a legacy store file, oldest-first ().

    `path` is the LEGACY store path (RB_PATH / GUARD_PATH) and the enumeration
    base is derived from ITS parent — never from the module-level WORLD_DIR.
    That is the load-bearing detail on the daemon path: the retrieve endpoint
    monkeypatches `_r.RB_PATH` / `_r.GUARD_PATH` to the per-request world, so a
    WORLD_DIR-derived base would silently read the DAEMON's world on every
    request instead of the caller's. `_seg_store_paths` takes `world_dir`
    explicitly for exactly this reason.

    The legacy path is pinned unconditionally rather than left to the seam's
    enumeration. `store_paths` includes it only when it can SEE it — locally or
    in the backend listing — and on a cold own-cloud box neither is guaranteed;
    it also returns [] outright when the base is unresolvable. Either miss would
    read as an EMPTY store, which for guardrails means "no guardrails apply" and
    for the reasoning bank means "no prior reasoning exists". That is the worst
    available failure direction (it reads as a clean all-clear), and it is the
    one direction this pin makes impossible. Duplication is impossible in the
    other direction too: `store_paths` yields the legacy name at most once and
    only ever prepends it, so the membership test below is exact.
    """
    try:
        paths = list(_seg_store_paths(kind, path.parent))
    except Exception:
        # Fail toward the legacy read, never toward an empty store — see above.
        return [path]
    if path not in paths:
        paths.insert(0, path)
    return paths

def _read_store(path, kind):
    """Read a content store as its ordered segment set (), with ids
    appearing in more than one segment collapsed NEWEST-WINS.

    Byte-identical to `read_jsonl(path)` until a writer emits segments, since
    `_store_paths` resolves to the legacy file alone today — the dedup is inert
    while no id can repeat.

    THE DEDUP IS HERE AND IN THE DAEMON'S `reasoning_bank._load` BOTH, through
    one shared helper rather than two implementations: these are the CLI and
    daemon halves of the same read, and a stale-wins fix applied to only one of
    them leaves half the fleet reading a retired guardrail as active.

    `read_jsonl` is called as a MODULE GLOBAL on purpose: the daemon retrieve
    endpoint patches `_r.read_jsonl` with a jsonl_cache-backed version, and a
    reference captured at def time would not see the patch. Both shapes call
    `ensure_local` first, so the seam's read-through-the-backend contract holds
    on the CLI and daemon paths alike.
    """
    items = []
    for p in _store_paths(path, kind):
        items.extend(read_jsonl(p))
    return _dedup_by_id(items)

def read_yaml(path):
    """Read YAML file, return dict. Returns {} if missing/empty."""
    # s4: materialize via the backend before the raw read (see read_jsonl).
    # Identity on LocalBackend. NB: the daemon retrieve endpoint patches
    # `_r.read_yaml` to a yaml_cache-backed version, so on the daemon path this
    # body runs only as the fallback; own-cloud freshness for the cached daemon
    # path is wired when yaml_cache becomes backend-aware (s5).
    p = Path(get_backend().ensure_local(path))
    if not p.exists():
        return {}
    # C scanner when available (tree_match._yaml_loader): 8.4x on the live
    # tree index, identical output. The daemon's yaml_cache does the same.
    with open(p, "r", encoding="utf-8") as f:
        data = yaml.load(f, Loader=_yaml_loader())
    return data if isinstance(data, dict) else {}

# . Skips recorded by THIS request's loaders, drained by the daemon
# retrieve endpoint into the retrieval-session manifest as `telemetry_skipped`.
# A LIST, not a bool, because the reader needs to know WHICH store and WHY —
# "the retrieval ran and one counter write could not land" and "no retrieval
# happened" must stay distinguishable (aspirations-learning-gate Phase 9.5b).
#
# Daemon-safety: the endpoint captures this in its per-request `saved` dict and
# restores it in the `finally`, so a skip can never leak into the NEXT request
# (the daemon is long-lived and serves every agent from one process). Any new
# loader that records a skip appends here; nothing else writes it.
TELEMETRY_SKIPS = []


def _no_claim_error_types():
    """Exception types meaning 'this box structurally cannot land this write'.

    Asked of the BACKEND rather than imported, for the reason the backend's own
    `no_claim_error` attribute exists: off own-cloud it is the empty tuple, so
    `except _no_claim_error_types()` is a no-op and the local-backend path keeps
    byte-identical behaviour. Never widen this to `Exception` — a genuine I/O or
    lock failure on the counter write must still surface.
    """
    try:
        return getattr(get_backend(), "no_claim_error", ()) or ()
    except Exception:
        # Backend unavailable: catch nothing rather than catch everything.
        return ()


def _locked_bump_jsonl(path, should_bump_fn, counter_path=("utilization", "retrieval_count"),
                      timestamp_path=("utilization", "last_retrieved"), kind=None):
    """Read JSONL under lock, bump retrieval counters on matching records, write back.

    Closes the read-modify-write race against `*-add.sh` / `reasoning-bank.py`
    writers that ALSO lock this path. Without the shared lock, retrieve.py
    would read a snapshot, bump counters, and overwrite later writes from
    other agents (rb-add, guardrails-add, pattern-signatures-add, experience
    archival) — those writes would be silently lost.

    Args:
        path: Path to the JSONL file.
        should_bump_fn: Callable receiving each record dict; True → bump.
        counter_path: Tuple of nested dict keys identifying the counter field.
            Default ("utilization", "retrieval_count") matches reasoning-bank,
            guardrails, and pattern-signatures. Pass
            ("retrieval_stats", "retrieval_count") for experience.jsonl.
        timestamp_path: Tuple identifying the last_retrieved field. Same pair
            as counter_path with `_count` → `_retrieved` rename.
        kind: Optional sidecar spool kind ("reasoning-bank" / "guardrails").
            When set AND UTILIZATION_COUNTERS_SPOOLED is on, the bump is
            spool-routed (see below) instead of rewriting the store. None
            (pattern-signatures, experience) always takes the legacy RMW.

    Returns the (possibly bumped) records list. Returns the original (un-bumped)
    snapshot when the file does not exist — callers should handle empty.
    """
    from _fileops import (acquire_lock, release_lock, save_history,
                          append_changelog, resolve_base_dir, _agent_name,
                          _validate_no_surrogates, _atomic_write_with_fallback,
                          _rmw_with_conflict_retry)
    p = Path(path)
    # s4: materialize from the backend before the pre-lock existence check so
    # own-cloud does not skip the bump for a file that exists in S3 but is not
    # yet in the local cache. Self-contained (does not rely on a caller having
    # read_jsonl'd first). Identity on LocalBackend.
    get_backend().ensure_local(p)
    if not p.exists():
        return []

    # : spool-route the retrieval bump for sidecar-covered kinds. The
    # legacy path below is a per-call full-store RMW — history snapshot + fenced
    # whole-object PUT + changelog row — repeated once per store per retrieval
    # call, which survived the  flip as its dominant residual churn
    # (measured 2026-08-20: an 83-PUT burst of ~3.7MB objects in 10 minutes
    # where the only diff was utilization.retrieval_count/last_retrieved).
    # Same flag, spool, and fallback idiom as the store endpoint's increment
    # branch (mind_api/src/endpoints/store.py). The read here is LOCAL-only
    # (no refresh, no lock — nothing races an O_APPEND delta), and world_dir
    # is derived from the store path itself because the daemon swaps RB_PATH/
    # GUARD_PATH per request — ambient env may name a different agent's world.
    # last_retrieved is NOT written here: the spool line's `ts` carries it,
    # and utilization-flush.py stamps the sidecar (sidecar wins wholesale in
    # utilization_of, so a store-side stamp would be invisible anyway).
    if kind is not None:
        try:
            import _utilization_store as _us
            if _us.spooled_enabled() and kind in _us.KINDS:
                records = []
                with open(p, "r", encoding="utf-8") as f:
                    for line in f:
                        stripped = line.strip()
                        if stripped:
                            records.append(json.loads(stripped))
                failed_ids = set()
                for rec in records:
                    if should_bump_fn(rec) and not _us.record_increment(
                            kind, rec.get("id"), counter_path[-1],
                            world_dir=p.parent):
                        failed_ids.add(rec.get("id"))
                if not failed_ids:
                    return records
                # record_increment returns False rather than raising, so the
                # rare failed appends fall through to the legacy RMW below —
                # narrowed to ONLY the failed ids, or the spooled majority
                # would double-count. Never let the cheap path lose a counter.
                _spooled_ok_fn = should_bump_fn
                should_bump_fn = (lambda rec: rec.get("id") in failed_ids
                                  and _spooled_ok_fn(rec))
        except Exception:
            pass    # any import/flag fault -> full legacy path, bump preserved
    base_dir = resolve_base_dir(p)
    lock_path = p.with_suffix(".lock")
    acquire_lock(lock_path)
    try:
        # Stash of the most recent in-cycle read, for the degraded return path
        # below (): index 0 holds the last records list _cycle read.
        last_read = [[]]

        def _cycle():
            # s4: force-fresh the local cache from the backend AFTER acquiring
            # the lock and BEFORE the read — own-cloud lost-update prevention
            # (fix #2) and records the If-Match fence etag for the atomic_write
            # below. No-op on LocalBackend. Mirrors _fileops.locked_modify_jsonl.
            # Re-runs on every conflict retry so each attempt re-fences on the
            # latest remote state ().
            get_backend().refresh(p)
            # Read inside the lock — captures the post-writer state, not
            # whatever was on disk before another agent's locked append landed.
            records = []
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    stripped = line.strip()
                    if stripped:
                        records.append(json.loads(stripped))
            last_read[0] = records

            today = today_str()
            modified = False
            for rec in records:
                if not should_bump_fn(rec):
                    continue
                # Walk counter_path / timestamp_path setting intermediate dicts.
                # setdefault chain mirrors the pre-lock pattern (`util = rec.setdefault("utilization", {})`).
                target = rec
                for k in counter_path[:-1]:
                    target = target.setdefault(k, {})
                target[counter_path[-1]] = target.get(counter_path[-1], 0) + 1
                target = rec
                for k in timestamp_path[:-1]:
                    target = target.setdefault(k, {})
                target[timestamp_path[-1]] = today
                modified = True

            if not modified:
                return records

            #  mirror: validate post-modify, pre-write. The walk is cheap
            # and short-circuits on the kill-switch. Aligns retrieve.py writes
            # with the surrogate-gate discipline the rest of _fileops uses.
            for item in records:
                _validate_no_surrogates(item, p)

            agent = _agent_name()
            if base_dir:
                save_history(p, base_dir, agent)

            def _write(handle):
                for item in records:
                    handle.write(json.dumps(item, ensure_ascii=True) + "\n")
            _atomic_write_with_fallback(
                p, _write, fallback_counter_key="retrieve_locked_bump_jsonl")

            if base_dir:
                append_changelog(base_dir, agent, p, "edit",
                                 lines_changed=len(records))
            return records

        # : the bump was a SINGLE-SHOT fenced write — on own-cloud,
        # hot shared stores (world/reasoning-bank.jsonl etc., written by every
        # agent's spark/increment paths) advance the fence between refresh and
        # PUT often enough that whole retrievals 409'd on a telemetry write
        # (observed 2026-07-16: 4 conflicts across 2 windows; sibling
        # writers via locked_rmw/locked_modify_yaml already retry). Wrap the
        # cycle in the same bounded retry, and on exhaustion DEGRADE instead of
        # raising: counter telemetry is subordinate to retrieval availability —
        # a persistent per-object fence wedge (rb-2639/rb-3080 class) must not
        # make retrieval unavailable. Returns the last-read records (bumps not
        # persisted). conflict_error is () on LocalBackend, so this except arm
        # is unreachable there (empty-tuple except catches nothing).
        try:
            return _rmw_with_conflict_retry(p, _cycle)
        except get_backend().conflict_error:
            print(f"[retrieve] counter-bump on {p.name} dropped after "
                  f"conflict retries exhausted — returning records un-bumped "
                  f"(telemetry lost for this call only; g-115-2301)",
                  file=sys.stderr)
            return last_read[0]
    finally:
        release_lock(lock_path)

def today_str():
    return date.today().isoformat()

def now_str():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

# ---------------------------------------------------------------------------
# Bi-temporal reader (, BRD Gap 5 — consumes the  writer fields)
#
# The writer path () stamps valid_from / valid_to on RB, guardrails,
# beliefs, and tree records. Falsification is close-old (set valid_to=now) +
# insert-new (valid_from=now), so a logically-evolving record accumulates a
# version history of half-open [valid_from, valid_to) intervals. This reader
# answers "what was the version valid at instant T?" — the point-in-time query
# rb-335 mandates (without it the writer fields are dead weight).
#
# Lower-bound precedence: valid_from is the canonical bi-temporal field, but
# records that predate  carry no valid_from. `created` (RB/guardrails)
# and `last_observed` (beliefs) are transaction-time proxies that give every
# legacy record a real temporal floor — without the fallback, a legacy record
# would read as "-inf lower bound" and wrongly surface in an as-of query for a
# time BEFORE it was even written.
# ---------------------------------------------------------------------------

_VALID_LOWER_FIELDS = ("valid_from", "created", "last_observed")


def _parse_iso(value):
    """Parse an ISO-8601 datetime string; return None on any non-string or
    unparseable value (callers treat None as 'unbounded on this edge')."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _valid_at(record, as_of_dt):
    """Bi-temporal validity predicate (): is `record` the version that
    was valid at instant `as_of_dt`? Half-open interval [lower, upper):

      lower = first parseable of valid_from / created / last_observed
              (None => -inf: record has no temporal floor, always-valid lower)
      upper = valid_to  (None => +inf: this IS the current, still-open version)

    Returns True iff lower <= as_of_dt < upper. The half-open upper bound makes
    a close-old/insert-new pair non-overlapping at the cut instant: the closed
    version (valid_to=T) is valid up to but NOT including T; the new version
    (valid_from=T) is valid from T onward — exactly one is valid at any instant.
    """
    lower = None
    for field in _VALID_LOWER_FIELDS:
        lower = _parse_iso(record.get(field))
        if lower is not None:
            break
    if lower is not None and as_of_dt < lower:
        return False
    upper = _parse_iso(record.get("valid_to"))
    if upper is not None and as_of_dt >= upper:
        return False
    return True


def _as_of_dt_or_raise(as_of):
    """Parse an as_of CLI/endpoint argument to a datetime, raising ValueError on
    a malformed value so the caller surfaces a clear error rather than silently
    treating every record as valid. None passes through (the default,
    current-version path)."""
    if as_of is None:
        return None
    dt = _parse_iso(as_of)
    if dt is None:
        raise ValueError(
            f"Invalid as_of: {as_of!r} (expected ISO-8601 datetime, "
            "e.g. 2026-06-19T01:00:00)")
    return dt

# ---------------------------------------------------------------------------
# Tree node loading (main entry point for tree retrieval)
# ---------------------------------------------------------------------------

def load_tree_nodes(categories, depth, read_only=False):
    """Load matching tree nodes for one or more categories.

    Args:
        categories: list of category strings (supports multi-category)
        depth: "shallow", "medium", or "deep"
        read_only: if True, skip retrieval counter increments

    Returns list of index entries (key, file, summary, scores, match metadata —
    no inline body content; LLM reads node .md via Read tool after triage).
    """
    # No TREE_PATH.exists() check: read_yaml pulls the index through the backend
    # and returns {} for one that is missing everywhere, while a check in front of
    # it reads a mirror that has not pulled the file yet as an empty tree ().
    tree = read_yaml(TREE_PATH)
    nodes = tree.get("nodes", {})
    if not nodes:
        return [], set()

    #  READ-MERGE — the half that makes the spool safe rather than a
    # counter-losing optimisation. Between a spooled bump and the next
    # structural write that drains it, the on-disk index under-reports
    # `retrieval_count`; a node that has genuinely been retrieved can read back
    # its pre-spool value, and if that value is 0 the reader is handed a FALSE
    # ZERO on live work. guard-731 forbids retiring a node on
    # `retrieval_count == 0` alone, so the false zero is exactly the input that
    # must never reach a retirement decision (the  clobber class).
    # Folding here — into the in-memory copy only, never back to disk — is the
    # tree-shaped equivalent of `utilization_of` merging the sidecar for the
    # JSONL kinds. Fail-open: no helper or no pending deltas leaves `nodes`
    # exactly as read.
    try:
        import _tree_retrieval_spool as _trs
        _pending = _trs.pending_deltas(TREE_PATH)
        if _pending:
            _trs.apply_pending(tree, _pending)
    except Exception as _exc:  # noqa: BLE001 - retrieval must never block
        print("[retrieve] tree retrieval-spool read-merge skipped: {}".format(
            _exc), file=sys.stderr)

    limit = DEPTH_LIMITS.get(depth, 50)

    # Build concept index once (shared across multi-category). WORLD_DIR is
    # this module's global: import-bound in a CLI process, SWAPPED per request
    # by the daemon endpoint — pass it so node bodies resolve against the
    # world being served, never _paths' import-time value ().
    concept_index = build_concept_index(nodes, world_root=WORLD_DIR)
    entity_index = tree.get("entity_index", {})

    # Match across all categories, merge with dedup (keep best channel)
    all_matched = {}  # key -> node
    all_channels = {}  # key -> best channel
    all_matched_keys = set()

    for cat in categories:
        cat_matched, cat_keys, cat_channels = _match_nodes(
            cat, nodes, entity_index, concept_index
        )
        for key, node in cat_matched:
            if key not in all_matched:
                all_matched[key] = node
                all_channels[key] = cat_channels.get(key, "substring")
                all_matched_keys.add(key)
            else:
                # Keep the higher-scoring channel
                existing = CHANNEL_SCORES.get(all_channels.get(key, ""), 0)
                new = CHANNEL_SCORES.get(cat_channels.get(key, ""), 0)
                if new > existing:
                    all_channels[key] = cat_channels[key]

    # : flag-gated tree embedding channel — semantic eligibility.
    # Nodes whose query-cosine clears the tree-lane floor join the matched
    # set on the 'embedding' channel even when all four token strategies
    # missed them. Runs BEFORE sibling/parent inclusion so semantic matches
    # are first-class (they expand at deep like any other match). The same
    # score map feeds _score_weight_limit below, replacing the TF-IDF
    # cosine bonus with true embedding cosine for this request.
    tree_emb = _tree_embedding_scores(categories, nodes)
    if tree_emb:
        # : tree-lane-specific floor. embedding_min_cosine is SHARED
        # with the supplementary rb/guardrail lane and was tuned on that lane's
        # evidence, never on tree-lane data; lowering it would silently change
        # reasoning-bank behaviour. embedding_tree_min_cosine overrides it for
        # THIS lane only and falls back to the shared value when unset, so
        # deleting the config key restores the prior behaviour exactly.
        _cfg = _load_retrieval_config()
        try:
            _min_cos = float(_cfg.get(
                "embedding_tree_min_cosine",
                _cfg.get("embedding_min_cosine", 0.35)))
        except (TypeError, ValueError):
            _min_cos = 0.35
        # STRONGEST CHANNEL WINS — the same rule the token channels apply to
        # each other above (2026-09-03). Until this date a node that token-
        # matched kept its token channel no matter how strong its cosine, so
        # the query's best semantic match, when it ALSO lexically matched via
        # word_prefix (1.5), scored a full point BELOW a marginal semantic-only
        # node (embedding 2.5). Measured on the live tree: for a metacognition
        # query the cosine-rank-1 node (0.63) came out 4th and the cosine-rank-2
        # node (0.50) came out 15th of 15, behind nodes at cosine 0.34-0.39 with
        # no lexical overlap at all. Being relevant in two ways must never score
        # lower than being relevant in one.
        _emb_rank = CHANNEL_SCORES.get("embedding", 0)
        for _k, _score in tree_emb.items():
            if _score < _min_cos or _k not in nodes:
                continue
            if _k not in all_matched:
                all_matched[_k] = nodes[_k]
                all_channels[_k] = "embedding"
                all_matched_keys.add(_k)
            elif CHANNEL_SCORES.get(all_channels.get(_k, ""), 0) < _emb_rank:
                all_channels[_k] = "embedding"

    # Convert to list form for sibling/parent inclusion
    matched = [(k, v) for k, v in all_matched.items()]

    # : whole-branch inclusion — DATA-gated (the node mark in
    # _tree.yaml), so it runs at EVERY depth, including the shallow/medium
    # defaults the agent's /respond uses. The installer marks the pack branch
    # nodes of born-ready vessels, so any direct hit inside a pack pulls the
    # whole pack's nodes (tree_match._whole_branch_expand). No marks in the
    # tree -> adds nothing: byte-identical retrieval for pre-existing trees
    # (additive-only, guard-2201's class; measured 2026-10-11, 28 task
    # audit, removed 0). Runs BEFORE the deep-only sibling/parent stage; the
    # two expand different parent levels and neither triggers the other
    # (direct channels only), so order between them is a no-op — pinned in
    # test_retrieval_whole_branch.py.
    matched, all_matched_keys, all_channels, _wb_added = _whole_branch_expand(
        matched, all_matched_keys, all_channels, nodes
    )

    # Sibling/parent inclusion broadens the match set with peripherally-related
    # nodes — useful at `deep` for full-context exploration, too noisy at
    # `shallow`/`medium` where the LLM needs specific matches. 2026-04-23: gated
    # by depth after diagnostic showed sibling/parent channels contributed most
    # of the "retrieved but never helpful" entries. Sparse categories returning
    # thin results at shallow/medium IS honest signal — do not pad.
    if depth == "deep":
        matched, all_matched_keys, all_channels = _include_siblings(
            matched, all_matched_keys, all_channels, nodes
        )
        matched, all_matched_keys, all_channels = _include_parents(
            matched, all_matched_keys, all_channels, nodes
        )

    # Score, apply utility weighting, and limit (Phase 1.5 of curation plan).
    # Reweights base match score by each node's utility_ratio so proven-helpful
    # nodes outrank zero-utility ones; new nodes get neutral weight 1.0.
    # Joined-categories query feeds the TF-IDF cosine bonus so multi-token
    # specific matches outrank generic-token parents (NOISY-leaf fix).
    query_text = " ".join(c for c in categories if c)
    scored = _score_weight_limit(matched, all_channels, limit,
                                 query_text=query_text, all_nodes=nodes,
                                 emb_scores=tree_emb)

    # Build results with match metadata (tree bodies never inline — see below).
    # Snapshot match metadata from `node` (the unlocked-read view); the
    # retrieval_count bump runs in a SECOND pass under lock so concurrent
    # tree.py writes (decompose, propagate, reflect-tree-update) cannot lose
    # our increments. Without this split, alpha's autonomous loop would
    # silently drop counter bumps every time /tree maintain or /reflect-tree
    # ran in the same iteration window.
    results = []
    matched_keys_to_bump = []
    retrieval_channels_used = set()

    # : the registry answer for the whole result set — a node whose
    # accuracy figures no category feeds any more reads unattributed. None
    # when the registry cannot be read (level_basis then labels from the
    # stored figures alone, the pre- surface).
    from tree_match import registry_fed_nodes
    fed = registry_fed_nodes(WORLD_DIR, nodes)

    for key, node, effective_score, channel, base_score, util_weight in scored:
        entry = {
            "key": key,
            "file": node.get("file", ""),
            "summary": node.get("summary", ""),
            "depth": node.get("depth", 0),
            # An unknown confidence prints as null, never as 0: a reader
            # cannot tell "measured at zero" from "nobody measured this"
            # otherwise. level_basis says what the level rests on. Both are
            # read from the index as stored; nothing is written back
            # ().
            "confidence": node.get("confidence"),
            "capability_level": node.get("capability_level", ""),
            # : fed= is the registry answer; a node whose accuracy
            # figures no category feeds any more reads unattributed.
            "level_basis": level_basis(node, key=key, fed=fed),
            # , outcome 2: every accuracy prints its n. accuracy and
            # sample_size sit beside level_basis so a reader sees the evidence
            # (or its absence) without a second lookup.
            "accuracy": node.get("accuracy"),
            "sample_size": node.get("sample_size"),
            # The index's day-granular date. The drift checks (respond Step
            # 5.5, aspirations-execute Phase 4.05) compare it across two
            # retrievals; without it they read every node as untouched.
            # str(): an unquoted YAML date loads as a datetime.date, which
            # the endpoint's plain json.dumps cannot write.
            "last_updated": (str(node["last_updated"])
                             if node.get("last_updated") else None),
            "match_channel": channel,
            "match_score": round(base_score, 2),
            "utility_weight": round(util_weight, 3),
            "effective_score": round(effective_score, 2),
        }

        # DO NOT re-add an md_path.read_text() here. Retrieve returns the tree
        # INDEX; the LLM uses the Read tool on entry["file"] for bodies. A
        # PROJECT_ROOT-join would be wrong for external world paths, and it
        # duplicates the LLM's existing post-triage workflow. See
        # tree-retrieval.md "Tree node bodies are never returned inline".

        retrieval_channels_used.add(channel)
        results.append(entry)
        if not read_only:
            matched_keys_to_bump.append(key)

    # Write back tree with retrieval_count increments — under lock to avoid
    # racing tree.py's `write_tree()` (decompose, propagate, batch ops) which
    # acquires the same `<tree_path>.lock`. The modifier re-reads the tree
    # inside the lock, so bumps land on top of any concurrent structural
    # write rather than overwriting it.
    if matched_keys_to_bump:
        today = today_str()

        #  WRITE-SIDE SWITCH. The legacy path below is a whole-object
        # PUT of the entire index on an own-cloud box — measured 804 versions /
        # 1,479,642,382 summed PUT bytes in 24h, average PUT 1,840,351 B against
        # a 1,854,264 B file, with 92.5% of changelog rows carrying
        # `lines_changed=0` because they only rewrite integers in place. That is
        # the exact cost  already removed for the sidecar-covered JSONL
        # kinds (~L577-600 above); this is the tree-shaped twin.
        #
        # Narrowing, not skipping, on failure: `record_bump` never raises and
        # returns False for the keys it could not append, so the legacy RMW
        # still runs for EXACTLY those — the cheap path must never lose a
        # counter, since guard-731 reads this number to decide retirement.
        # `TREE_RETRIEVAL_SPOOLED` defaults FALSE, so `keys_to_write` is the
        # full list and behaviour is unchanged until the flag is set
        # deliberately.
        keys_to_write = matched_keys_to_bump
        try:
            import _tree_retrieval_spool as _trs
            if _trs.spooled_enabled():
                keys_to_write = [k for k in matched_keys_to_bump
                                 if not _trs.record_bump(TREE_PATH, k, today)]
        except Exception as _exc:  # noqa: BLE001 - fall back, never lose a bump
            print("[retrieve] tree retrieval-spool bump unavailable, using "
                  "legacy in-index write: {}".format(_exc), file=sys.stderr)
            keys_to_write = matched_keys_to_bump

        from _fileops import locked_modify_yaml

        def _bump_counters(data):
            data_nodes = (data or {}).get("nodes", {})
            for k in keys_to_write:
                n = data_nodes.get(k)
                if not n:
                    # Node may have been removed (PRUNE/RETIRE/MERGE) between
                    # the unlocked match and the locked bump. Drop silently —
                    # the retrieval was logged in `results`; the counter is
                    # incidental on a node that no longer exists.
                    continue
                n["retrieval_count"] = n.get("retrieval_count", 0) + 1
                n["last_retrieved"] = today
            data["last_updated"] = today
            return data

        # Guarded, not early-returned: when every key spooled, `keys_to_write`
        # is empty and the lock + whole-object PUT is skipped entirely — which
        # is the whole point of the change. A second exit here would silently
        # skip anything a later edit adds below.
        if keys_to_write:
            # The counter is telemetry, subordinate to retrieval availability (the
            # same rule _locked_bump_jsonl follows, ). A busy _tree.lock
            # raises TimeoutError out of acquire_lock after its wait; unguarded,
            # that surfaced as HTTP 500 and the caller lost the whole retrieval
            # (: 9 lost on one box). Drop the bump, say so, return.
            try:
                locked_modify_yaml(TREE_PATH, _bump_counters)
            except Exception as _exc:  # noqa: BLE001 - retrieval must never block
                print("[retrieve] tree retrieval-count bump dropped for {} node(s) "
                      "({}: {}); the retrieval itself is returned".format(
                          len(keys_to_write), type(_exc).__name__, _exc),
                      file=sys.stderr)

        # : fold the spool into the index, at most once per
        # DRAIN_INTERVAL_SECONDS per box. Called whether or not the flag is on
        # NOW: a box that switched it off must still land what it spooled, and an
        # empty spool is two stats. This is the drain every box reaches (the
        # write_tree door is not -- see the spool module docstring), and it is
        # self-gating and never raises: a drain that cannot run leaves the deltas
        # in the spool, where `pending_deltas` keeps them visible.
        try:
            import _tree_retrieval_spool as _trs
            _trs.flush_into_index(TREE_PATH)
        except Exception as _exc:  # noqa: BLE001 - retrieval must never block
            print("[retrieve] tree retrieval-spool drain skipped: {}".format(
                _exc), file=sys.stderr)

    return results, retrieval_channels_used

# ---------------------------------------------------------------------------
# E12: Coverage-gap detection. Fires when load_tree_nodes returns empty for
# a query whose distinctive tokens appear scattered across 3+ other nodes.
# That pattern means "the topic is covered, just not as a dedicated node" —
# a signal to file knowledge_debt rather than a true "doesn't exist" miss.
# Heuristic: only length-≥5 tokens count (stopword/short-token filter); a
# token "hits" a node if it appears in node.key OR node.summary. Result is
# {query_category, populated_token, populated_node_count, sample_node_keys}.
# Returns None when no hit threshold reached.
# ---------------------------------------------------------------------------

_E12_TOKEN_RE = re.compile(r"[a-z0-9]+")
_E12_HIT_THRESHOLD = 3
_E12_MIN_TOKEN_LEN = 5

def _detect_coverage_gap(categories):
    """Return coverage-gap dict or None. See module-level comment above."""
    tree = read_yaml(TREE_PATH)
    nodes = (tree or {}).get("nodes", {})
    if not nodes:
        return None
    for cat in categories:
        if not isinstance(cat, str) or not cat:
            continue
        tokens = [t for t in _E12_TOKEN_RE.findall(cat.lower())
                  if len(t) >= _E12_MIN_TOKEN_LEN]
        if not tokens:
            continue
        # Per-token hit count + sample keys for the highest-hit token only
        best = None  # (token, count, sample_keys)
        for tok in tokens:
            hit_keys = []
            for key, node in nodes.items():
                if not isinstance(node, dict):
                    continue
                summary = (node.get("summary") or "").lower()
                if tok in key.lower() or tok in summary:
                    hit_keys.append(key)
                    if len(hit_keys) >= 5:
                        break  # cap sample size
            count = len(hit_keys)
            if count >= _E12_HIT_THRESHOLD and (best is None or count > best[1]):
                best = (tok, count, hit_keys)
        if best:
            return {
                "query_category": cat,
                "populated_token": best[0],
                "populated_node_count": best[1],
                "sample_node_keys": best[2],
            }
    return None

# ---------------------------------------------------------------------------
# Supporting data loaders. Filter active records by category match, sort by
# utility, cap at SUPPLEMENTARY_CAPS[depth]. Counter-bump logic is independent
# (locked via _locked_bump_jsonl) and uses the same category predicate so the
# returned set is a subset of the bumped set — utility_ratio invariant holds.
# ---------------------------------------------------------------------------

def _entry_matches_category(entry, categories):
    """Return True if an rb/guardrail/pattern-signature entry's category field
    intersects any requested category. Bidirectional substring match — e.g.
    "npc-intelligence-evaluation" matches a "npc-intelligence" query.

    An empty category list matches by default (fail-open: no query, no filter).
    An UNTAGGED entry does NOT match by category — it falls through to the
    text predicate in `_entry_matches`, like any other entry. It used to match
    every query, so the 7 of 102 active pattern signatures that carry no
    category rode EVERY signature page regardless of topic (g-115-3684,
    measured 2026-09-29 on a frozen snapshot; guardrails and reasoning-bank
    entries all carry a category, so only signatures were affected).
    """
    entry_cat = (entry.get("category") or "").lower()
    if not categories:
        return True
    if not entry_cat:
        return False
    for c in categories:
        cl = (c or "").lower()
        if cl and (cl in entry_cat or entry_cat in cl):
            return True
    return False

# Token splitter for the text-fallback. Pulled out of the loop body so the
# regex compiles once per Python process instead of once per entry × category.
_TEXT_FALLBACK_TOKEN_RE = re.compile(r"[a-z0-9]+")

def _entry_matches_text(entry, categories):
    """Token-overlap fallback for supplementary stores when category match fails.

    Matches free-text queries against entry title, content/rule/summary, tags,
    and when_to_use fields (the {"conditions": [...]} shape or a legacy bare
    string, g-115-10666). Symmetry counterpart to the tree-node
    Substring/Word-prefix/Concept channels — without this, supplementary
    stores were invisible to free-text queries that did not match an exact
    category key (see core/config/conventions/retrieval-triggers.md G9).

    Match rule (single, not OR'd): a query is a hit if ≥2 distinct tokens
    of length ≥5 from the query appear in the corpus.

    The earlier draft also accepted single ≥5-char tokens (rule_a), but
    measurement on the live world store showed that rule matched 300/688
    RB entries for stopword-heavy queries like "before declaring something
    doesn't exist" — common English words like "before", "exist", "doesn"
    each hit ~half the corpus. SUPPLEMENTARY_CAPS then sorted those 300
    by utility and returned 40 — the most-cited entries regardless of
    topical relevance. Two distinct length-≥5 tokens is the threshold
    where noise drops to manageable levels while canonical entries
    (rb-774, guard-165, guard-346, guard-147) still surface for their
    motivating queries. See 2026-05-12 fresh-eyes review. guard-346 was
    retired 2026-09-20 for guard-5004, which holds its whole rule; re-measured
    2026-09-23 (g-115-10666), guard-165, guard-147 and guard-5004 each rank 1
    or 2 on rule-phrased queries, and rb-774 is universal, never token-matched.

    Added 2026-05-12 for retrieval-triggers.md G9 / R3. The
    `_entry_matches_category` strict-only matcher remains the primary
    predicate; this fallback only fires when strict match returns False.
    """
    if not categories:
        return False
    return _query_overlap(entry, categories) >= _TEXT_FALLBACK_MIN_OVERLAP

# Admission threshold for the text fallback: >=2 distinct length->=5 query tokens.
# Named because _relevance_floor must sit STRICTLY ABOVE it — a floor that fired
# at the admission threshold would reserve slots for bare-minimum accidental
# matches, which on the live corpus are 370 of 431 candidates (measured
# ).
_TEXT_FALLBACK_MIN_OVERLAP = 2


# Per-record token-set memo (2026-09-03). The daemon serves every request from
# the SAME jsonl_cache record objects until a store file changes, yet this
# function re-tokenized all ~15k reasoning-bank + guardrail records on every
# request — measured 1.4 s of a 2.7 s warm request inside re.findall alone,
# plus ~0.4 s of join/lower. Keyed by record id and validated by OBJECT
# IDENTITY (`is`): a reloaded store hands out new objects, so it misses and
# recomputes; an id collision can only miss, never hit wrong. Holds one strong
# ref per id — the record already lives in jsonl_cache, so this pins nothing
# new while the store is current. Tokens are interned so the ~15k sets share
# one string object per distinct word instead of one per occurrence.
_TOKEN_CORPUS_MEMO = {}


def _entry_token_corpus(entry):
    """Lowercased token SET of an rb/guardrail/pattern-signature entry's
    searchable text fields. Memoized per record object (see the block above);
    callers must treat the returned set as read-only.

    Extracted from `_entry_matches_text` (g-115-7318) because the relevance
    floor needs the same corpus. Two live call sites — the boolean predicate
    and `_query_overlap` — so this is not a single-use abstraction.
    """
    rid = entry.get("id") if isinstance(entry, dict) else None
    memo_key = rid if isinstance(rid, str) and rid else None
    if memo_key is not None:
        hit = _TOKEN_CORPUS_MEMO.get(memo_key)
        if hit is not None and hit[0] is entry:
            return hit[1]
    tokens = _entry_token_corpus_uncached(entry)
    if memo_key is not None:
        _TOKEN_CORPUS_MEMO[memo_key] = (entry, tokens)
    return tokens


# The ONE searchable text surface of a guardrail / reasoning-bank / pattern-
# signature record: the token matcher below tokenizes it and
# embedding-index-build.py's match_text embeds it, so what a query can match
# lexically and what it can match semantically never drift apart again
# (). SITUATION fields come first — the fields that say WHEN the
# record applies — then the body. Order matters only for the embedding: the
# encoder truncates at ~126 word-pieces, and a long reasoning-bank `content`
# that came first pushed `when_to_use` past the cut.
#
# Before 2026-09-29 the surface was title/content/rule/summary/tags/when_to_use
# only. A guardrail's `trigger_condition` — the field written for the very
# purpose of being found — was in neither the token corpus nor the embedding,
# and signatures' name/description/retrieval_cues/indicators were in neither.
# Measured on a frozen snapshot: a query made of trigger-only words reached its
# guardrail 3.3% of the time before, 92.7% after; a signature queried by its
# own name was returned 30.4% of the time before, 100% after (with the
# signature embedding blend in load_pattern_signatures).
SUPPLEMENTARY_TEXT_FIELDS = (
    "title", "name", "trigger_condition", "when_to_use", "conditions",
    "retrieval_cues", "tags", "summary", "description", "rule", "content",
    "expected_outcome", "indicators", "action_hint", "failure_lesson",
)


def supplementary_text_parts(entry):
    """Non-empty strings of SUPPLEMENTARY_TEXT_FIELDS, in order. A str field
    contributes itself, a list field its str items. `when_to_use` is read in
    both shapes: the canonical {"conditions": [...]} and the legacy bare string
    that 4,901 of 11,056 active reasoning-bank entries and 135 of 6,900
    guardrails still carried at g-115-10666."""
    parts = []
    for field in SUPPLEMENTARY_TEXT_FIELDS:
        v = entry.get(field)
        if field == "when_to_use" and isinstance(v, dict):
            v = v.get("conditions")
        if isinstance(v, str):
            if v.strip():
                parts.append(v)
        elif isinstance(v, list):
            parts.extend(x for x in v if isinstance(x, str) and x.strip())
    return parts


def _entry_token_corpus_uncached(entry):
    parts = supplementary_text_parts(entry)
    if not parts:
        return set()
    return {sys.intern(t) for t in _TEXT_FALLBACK_TOKEN_RE.findall(" ".join(parts).lower())}


# Own-condition exact match (). A `when_to_use` condition is author-
# curated and short by design, so a domain whose vocabulary is short (bid, RFI,
# SLA) can never reach its own entry through the >=5-char token floor. A query
# whose token LIST equals the token list of one of the entry's own conditions
# is the highest-precision match there is, so it is admitted and reserved
# without loosening the floor for anything else. Equality, never subset, and
# at least _OWN_CONDITION_MIN_TOKENS tokens, so one common word cannot match.
_OWN_CONDITION_MIN_TOKENS = 2
_CONDITION_TOKENS_MEMO = {}


def _entry_condition_token_lists(entry):
    """Set of token tuples, one per authored when_to_use condition (the
    {"conditions": [...]} shape or the legacy bare string). Memoized like
    _TOKEN_CORPUS_MEMO: record id, validated by object identity."""
    rid = entry.get("id") if isinstance(entry, dict) else None
    memo_key = rid if isinstance(rid, str) and rid else None
    if memo_key is not None:
        hit = _CONDITION_TOKENS_MEMO.get(memo_key)
        if hit is not None and hit[0] is entry:
            return hit[1]
    w = entry.get("when_to_use") if isinstance(entry, dict) else None
    conds = w.get("conditions") if isinstance(w, dict) else w
    if isinstance(conds, str):
        conds = [conds]
    out = set()
    for c in conds if isinstance(conds, list) else ():
        if isinstance(c, str):
            toks = tuple(_TEXT_FALLBACK_TOKEN_RE.findall(c.lower()))
            if len(toks) >= _OWN_CONDITION_MIN_TOKENS:
                out.add(toks)
    out = frozenset(out)
    if memo_key is not None:
        _CONDITION_TOKENS_MEMO[memo_key] = (entry, out)
    return out


def _query_overlap(entry, categories, corpus_tokens=None):
    """How many DISTINCT length->=5 query tokens the entry's text actually carries.

    This is the number `_entry_matches_text` used to compute and then THROW AWAY
    at the `>= 2` boolean. Discarding it is the whole mechanism behind g-115-7318:
    a 2-token accidental match and an 8-token exact match arrive at the cap
    indistinguishable, so the cap is decided purely by utilization and a new
    entry at utilization 0.0 can never win a slot.

    MAX over the query strings, not sum — `_entry_matches_text` treats them as
    ALTERNATIVES (any one clearing the threshold admits), so the strongest single
    query is the entry's relevance. max >= 2 iff any >= 2, which is what keeps
    the extracted predicate byte-equivalent to the pre-extraction one.
    """
    ct = _entry_token_corpus(entry) if corpus_tokens is None else corpus_tokens
    if not ct or not categories:
        return 0
    best = 0
    own = _entry_condition_token_lists(entry)
    for q in categories:
        if not isinstance(q, str) or not q:
            continue
        q_list = _TEXT_FALLBACK_TOKEN_RE.findall(q.lower())
        q_tokens = set(q_list)
        if not q_tokens:
            continue
        n = sum(1 for t in q_tokens if len(t) >= 5 and t in ct)
        if own and tuple(q_list) in own:
            # Exact own-condition: clear the admission threshold AND sit above it
            # so the relevance floor reserves it (see _TEXT_FALLBACK_MIN_OVERLAP).
            n = max(n, _TEXT_FALLBACK_MIN_OVERLAP + 1)
        if n > best:
            best = n
    return best

def _entry_matches(entry, categories):
    """Combined supplementary-store predicate: strict category match first,
    token-overlap fallback second. Used by load_reasoning_bank,
    load_guardrails, and load_pattern_signatures.

    The strict-only matcher `_entry_matches_category` remains callable
    independently for code paths that need exact-category semantics.

    Added 2026-05-12 for retrieval-triggers.md R3.
    """
    if _entry_matches_category(entry, categories):
        return True
    return _entry_matches_text(entry, categories)

def _embedding_blend(matched, active, categories):
    """ part b2 — flag-gated embedding-cosine hybrid for the
    supplementary stores (reasoning bank, guardrails and, since 2026-09-29,
    pattern signatures — the corpora embedding-index-build.py persists).

    Fixes the two weaknesses the g-306-77 A/B exposed (delta msg-2771,
    hit@3 67% vs 13%, MRR .512 vs .129): the token predicate is BINARY
    (a semantically-relevant entry sharing <2 long tokens never becomes
    eligible), and the final order is utility, not relevance (a relevant
    entry loses its cap slot to high-utility off-topic entries).

    Two moves, both flag-gated by `embedding_blend_enabled` (DEFAULT OFF —
    byte-identical ranking when off, same contract as the poignancy/PPR
    blends):
      1. WIDEN — active entries whose cosine >= embedding_min_cosine join
         the candidate set even when `_entry_matches` said no.
      2. RE-RANK — candidates sort by cosine desc. Entries absent from the
         index (added since the last `embedding-index-build.py --update`)
         sort AT the threshold, keeping their pre-existing utility order
         among themselves (stable sort; `matched` arrives utility-sorted).
         They earned eligibility via tokens — never buried below every
         indexed record, never boosted above real semantic hits.

    The caller applies the depth cap AFTER this returns, so semantic adds
    compete for cap slots by relevance — and the bump-set == return-set
    invariant (see load_reasoning_bank docstring) is untouched because the
    bump code reads the post-cap list exactly as before.

    Graceful degradation is structural: flag off, empty/missing index,
    model unavailable, or ANY exception from the helper → `matched` is
    returned unchanged. cosine_scores() itself never raises
    (_embedding_retrieval.py contract); the try/except here additionally
    covers the import on a box without numpy.
    """
    cfg = _load_retrieval_config()
    if not cfg.get("embedding_blend_enabled", False):
        _BLEND_STATS["supplementary_blend_status"] = "off"
        return matched
    if _freeze_on_model_drift():
        _BLEND_STATS["supplementary_blend_status"] = "model_drift"
        return matched
    try:
        from _embedding_retrieval import cosine_scores
        query = " ".join(c for c in categories
                         if isinstance(c, str) and c).strip()
        scores = cosine_scores(query) if query else {}
    except Exception:
        scores = {}
    if not scores:
        # Flag ON but nothing scored: absent/corrupt index, unloadable
        # encoder, or an empty query. Distinguish index-absent — it is the
        # one state a box can FIX (build the index) and the one that hid
        # for 25 days ().
        status = "no_scores"
        try:
            from _embedding_retrieval import index_available
            if not index_available():
                status = "no_scores:index_absent"
        except Exception:
            pass
        _BLEND_STATS["supplementary_blend_status"] = status
        global _BLEND_DEGRADED_WARNED
        if not _BLEND_DEGRADED_WARNED:
            _BLEND_DEGRADED_WARNED = True
            print("[retrieve] embedding blend DEGRADED (%s): "
                  "embedding_blend_enabled=true but no cosine scores — "
                  "supplementary retrieval is serving the token-overlap "
                  "baseline. If the index is absent, provision per "
                  "g-115-3115 then: python3 core/scripts/"
                  "embedding-index-build.py --build (g-115-6860)"
                  % status, file=sys.stderr)
        return matched
    _BLEND_STATS["supplementary_blend_status"] = "served"
    try:
        min_cos = float(cfg.get("embedding_min_cosine", 0.35))
    except (TypeError, ValueError):
        min_cos = 0.35
    matched_ids = {r.get("id") for r in matched}
    widened = list(matched)
    for r in active:
        rid = r.get("id")
        if not rid or rid in matched_ids:
            continue
        if scores.get(rid, 0.0) >= min_cos:
            widened.append(r)
    widened.sort(key=lambda r: -scores.get(r.get("id"), min_cos))
    return widened

#  — per-request carrier for the universal pull-slot outcome.
#
# The producer (_universal_relevance_split, inside load_reasoning_bank) and the
# consumer (_log_retrieval_trace) sit in different call frames with no shared
# argument path, and the daemon endpoint calls them separately. A module global
# is the same channel WORLD_DIR already uses here, and it is safe for the same
# documented reason: mind_api/src/endpoints/retrieve.py runs BOTH the retrieval
# and the trace write inside `_swap_lock`, so requests are serialized. Under the
# CLI there is one request per process.
#
# Consumed with POP semantics, never plain read: a request that does not reach
# the split (supplementary-only, as_of, an early return) must not inherit the
# PREVIOUS request's numbers. Clearing on read makes a stale carry-over
# impossible rather than merely unlikely.
_UNIVERSAL_SPLIT_STATS: "dict" = {}

#  — per-request carrier for the SUPPLEMENTARY (domain-RB +
# guardrail) blend outcome. Same channel + pop semantics as
# _UNIVERSAL_SPLIT_STATS above (): producer _embedding_blend,
# consumer _log_retrieval_trace, cleared unconditionally in the loaders.
# Motivating incident: embedding_blend_enabled=true fleet-wide since 07-25
# while this box had NO index — cosine_scores returned {} and the blend's
# degraded branch is byte-identical to "no semantic hits", so 25 days of
# queries served the token-overlap baseline (the 13%-hit@3 arm of the
#  A/B) with zero telemetry.  gave the UNIVERSAL lane a
# status field; this is the same visibility for the domain/guardrail lane.
# Values: "off" | "served" | "no_scores" | "no_scores:index_absent".
_BLEND_STATS: "dict" = {}
# One-time-per-process stderr warning flag for the degraded case (mirrors the
#  encoder-fallback diagnostic: soft must not mean SILENT).
_BLEND_DEGRADED_WARNED = False


def _universal_relevance_split(universal_sorted, categories, stats=None):
    """ — split the universal-RB cap between the utilization push
    floor and query-relevance pulls, flag-gated by `embedding_blend_enabled`.

    Motivating finding (g-306-77 b2 acceptance A/B, 2026-07-10): the
    universal partition returned the SAME top-UNIVERSAL_RB_CAP(5)-by-
    utilization entries for ANY query — 9/9 direct paraphrases of
    universal lessons (rb-629 silent-loop-death, rb-2859 archive-before-
    delete, ...) came back unranked in BOTH A/B arms. Query relevance
    played no role in the lane where the framework's hard-won meta-lessons
    live.

    Contract:
      - Input is the FULL universal list already ordered by
        sort_universal_rbs (utilization desc) — the caller's pre-cap list.
      - Flag off / no qualifying picks → EXACTLY
        universal_sorted[:UNIVERSAL_RB_CAP], today's behavior.
      - No scores (no per-box index) or a model-drift freeze → the pull
        slots go to TOKEN OVERLAP instead (`_universal_token_pulls`,
        g-115-10616); nothing clearing its floor → the same exact slice.
      - Flag on: the top (CAP - universal_relevance_slots) by utilization
        are ALWAYS returned first (the push floor — the "always surface
        meta-lessons" guarantee, narrowed but never removed). The remaining
        slots go to the highest-cosine entries from the rest of the
        universal list that clear embedding_min_cosine, in cosine order.
        Unfilled pull slots BACKFILL by utilization order, so the total is
        min(CAP, len(universal_sorted)) in every branch — the cap never
        shrinks because a query had no semantic relatives.
      - Bump-set == return-set holds downstream for free: the caller bumps
        exactly the list this returns.
      - prime's boot display is NOT this lane — it reads
        `reasoning-bank-read.sh --universal` (a separate reader); only
        retrieve's meta_lessons output changes here.
    """
    def _rec(status, picked=0, backfilled=0, slots_n=0):
        """Record the pull-slot outcome into the caller's `stats` dict.

        g-115-4039: the trace previously carried only COUNTS of returned items,
        so a lane where both pull slots were filled by cosine and one where
        cosine picked NOTHING and utilization backfilled every slot both emitted
        n_reasoning_bank=5 — the cosine feature silently not running was
        invisible to every metric (same shape as guard-1977: a check that
        declines to run is indistinguishable from one that ran and passed).

        `status` is FIVE-valued on purpose (`model_drift` joined 2026-09-03:
        the lanes are FROZEN because the per-box index model differs from the
        one the cosine floors were calibrated on — see _freeze_on_model_drift;
        like the three non-`ran` states below it is NOT abstention).
        A bare picked=0 count would collapse
        three genuinely different conditions into one number and rebuild the
        very defect this instruments: `off` (feature flag disabled), `no_slots`
        (configured to 0 pull slots), `no_scores` (enabled, but the embedding
        index returned nothing — a broken/missing index, NOT an abstention), and
        `ran` (cosine actually scored candidates). Only under `ran` does
        backfilled measure true abstention; treating the other three as
        abstention would inflate the fleet-wide rate with configuration and
        infrastructure states.
        """
        if stats is None:
            return
        stats["universal_cosine_status"] = status
        stats["n_universal_cosine_picked"] = picked
        stats["n_universal_backfilled"] = backfilled
        stats["n_universal_pull_slots"] = slots_n

    cfg = _load_retrieval_config()
    if not cfg.get("embedding_blend_enabled", False):
        _rec("off")
        return universal_sorted[:UNIVERSAL_RB_CAP]
    try:
        slots = int(cfg.get("universal_relevance_slots", 2))
    except (TypeError, ValueError):
        slots = 2
    slots = max(0, min(slots, UNIVERSAL_RB_CAP))
    if slots == 0:
        _rec("no_slots")
        return universal_sorted[:UNIVERSAL_RB_CAP]
    if _freeze_on_model_drift():
        _rec("model_drift", slots_n=slots)
        return _universal_token_pulls(universal_sorted, categories, slots, stats)
    try:
        from _embedding_retrieval import cosine_scores
        query = " ".join(c for c in categories
                         if isinstance(c, str) and c).strip()
        scores = cosine_scores(query) if query else {}
    except Exception:
        scores = {}
    if not scores:
        _rec("no_scores", slots_n=slots)
        return _universal_token_pulls(universal_sorted, categories, slots, stats)
    try:
        min_cos = float(cfg.get("embedding_min_cosine", 0.35))
    except (TypeError, ValueError):
        min_cos = 0.35
    floor_n = UNIVERSAL_RB_CAP - slots
    out = list(universal_sorted[:floor_n])
    rest = universal_sorted[floor_n:]
    pulls = [r for r in rest if scores.get(r.get("id"), 0.0) >= min_cos]
    pulls.sort(key=lambda r: -scores.get(r.get("id"), 0.0))
    out.extend(pulls[:slots])
    cosine_picked = len(pulls[:slots])
    # Count what the backfill loop ACTUALLY appends rather than inferring it from
    # (slots - cosine_picked): when `rest` is shorter than the remaining slots the
    # loop cannot fill them, so the inferred figure would over-report backfill for
    # a small corpus. Measure the append, do not derive it.
    before_backfill = len(out)
    if len(out) < UNIVERSAL_RB_CAP:
        picked = {id(r) for r in out}
        for r in rest:
            if id(r) not in picked:
                out.append(r)
                picked.add(id(r))
            if len(out) >= UNIVERSAL_RB_CAP:
                break
    _rec("ran", picked=cosine_picked,
         backfilled=len(out) - before_backfill, slots_n=slots)
    return out


def _universal_token_pulls(universal_sorted, categories, slots, stats=None):
    """ — fill the universal-RB pull slots by QUERY-TOKEN OVERLAP
    when the cosine channel cannot score: no per-box embedding index
    (`no_scores`) or the model-drift freeze (`model_drift`).

    THE DEFECT. Without scores the universal lane returned the same top-5 by
    utilization for every query, and universal entries are never admitted to
    the token-matched domain lane — so on an index-less box ~85% of the
    reasoning bank (9,324 of 11,007 active, measured 2026-09-23) was
    unreachable by ANY query, and a new entry (utilization 0.0) could never
    surface to earn utilization (guard-6084's bootstrap deadlock).

    THE SHAPE IS `_relevance_floor`'s, reused on purpose: the same
    `relevance_floor_min_overlap` knob (clamped strictly above the admission
    threshold), and a pick is promoted only on a STRICT overlap gain over the
    utilization-order entry it displaces. The floor of
    (CAP - slots) utilization entries is untouched, exactly as in the cosine
    branch. `universal_cosine_status` keeps describing the COSINE channel, so
    the abstention-rate contract (status == "ran" rows only) is unchanged; the
    token path reports separately as `n_universal_token_picked`, and an absent
    key means this path did not run.

    MEASURED ON THIS FUNCTION (a fleet box, index present, 120 recent goal titles,
    9,418 universal entries): fired on 119, 236 picks, pick overlap median 6
    against 1 for the entries they displaced. By the cosine channel's own bar
    (>= embedding_min_cosine), 89 of 236 picks (37.7%) qualified against 13 of
    236 displaced entries (5.5%); agreement rises with overlap (3: 3/24,
    6: 20/34, 8+: 27/56), so low-overlap picks are the noisy tail. With no
    index, 299 of a seeded 300 universal entries return for their own title;
    before, 10 of 9,418 were reachable by any query.

    COST, paid only on an index-less or drift-frozen box: the first call after
    a store reload tokenizes every universal entry into the shared per-record
    memo — 0.77 s and +74 MB RSS on the same box — and a warm call is ~41 ms.
    """
    floor_n = UNIVERSAL_RB_CAP - slots
    rest = universal_sorted[floor_n:]
    cfg = _load_retrieval_config()
    try:
        min_ov = int(cfg.get("relevance_floor_min_overlap", 3))
    except (TypeError, ValueError):
        min_ov = 3
    if min_ov <= _TEXT_FALLBACK_MIN_OVERLAP:
        min_ov = _TEXT_FALLBACK_MIN_OVERLAP + 1
    overlaps = [_query_overlap(r, categories) for r in rest]
    pool = sorted((i for i in range(slots, len(rest)) if overlaps[i] >= min_ov),
                  key=lambda i: (-overlaps[i], i))
    promo = []
    for cand in pool[:slots]:
        displaced = slots - 1 - len(promo)
        if displaced < 0 or overlaps[cand] <= overlaps[displaced]:
            break
        promo.append(cand)
    if stats is not None:
        stats["n_universal_token_picked"] = len(promo)
    if not promo:
        return universal_sorted[:UNIVERSAL_RB_CAP]
    keep = slots - len(promo)
    return (list(universal_sorted[:floor_n]) + [rest[i] for i in promo]
            + list(rest[:keep]))

def _tree_doc_id_for(node):
    """This node's embedding-index doc id: 'tree:' + tree-root-relative path
    (no .md), derived from the `file` field. MUST mirror embedding-index-
    build.py tree_doc_id — the write-side of this join. Basename keys are
    deliberately NOT the join key (g-306-45: a basename join against a
    path-keyed store matched zero real records and shipped silently inert)."""
    f = str((node or {}).get("file") or "").replace("\\", "/")
    marker = "knowledge/tree/"
    i = f.find(marker)
    if i < 0:
        return None
    rel = f[i + len(marker):]
    if rel.endswith(".md"):
        rel = rel[:-3]
    return ("tree:" + rel) if rel else None

FRAMEWORK_DOC_HEADER_CAP = 12
FRAMEWORK_DOC_BODY_CHARS = 400


def framework_doc_id(entry):
    """This framework doc's embedding-index id: 'framework:' + the entry's
    repo-relative path, no .md. Namespace-disjoint from rb-*/guard-*/tree:
    so every existing id join ignores these rows and vice versa.

    DEFINED HERE AND CALLED BY THE BUILDER, deliberately — not mirrored into
    it. embedding-index-build.py already imports this module as R, and the
    dependency runs one way (retrieve does not import the builder), so the
    write side and the read side of this join can share one function.
    The tree lane's equivalent pair is two hand-maintained copies whose
    docstrings say "MUST mirror" each other; that is the shape g-306-45
    measured as a join matching ZERO real records while the feature shipped
    silently inert, and g-115-3763 measured again on the freshness mirror.
    One definition cannot drift from itself.
    """
    p = str((entry or {}).get("path") or "").replace("\\", "/")
    if p.endswith(".md"):
        p = p[:-3]
    return ("framework:" + p) if p else None


def framework_doc_text(entry):
    """The embedded surface for a framework doc: title + section headers +
    body sample.

    Mirrors the SHAPE build.tree_doc_text settled on (name + summary + first
    body paragraph), with headers standing in for the summary a rule file
    does not have. Headers earn their place: _build_framework_index already
    collects them because section names carry the discriminative tokens
    ("Anti-patterns", "Multi-signal requirement"), and on a paraphrase query
    they are often the only surface naming the concept. Both are capped so
    one long convention cannot dominate its own embedding.
    """
    e = entry or {}
    parts = [str(e.get("title") or "")]
    tags = e.get("tags") or []
    if isinstance(tags, list) and tags:
        parts.append(" ".join(str(t) for t in tags[:FRAMEWORK_DOC_HEADER_CAP]))
    body = str(e.get("content") or "")[:FRAMEWORK_DOC_BODY_CHARS]
    if body:
        parts.append(body)
    return " ".join(p for p in parts if p).strip()


def _framework_embedding_scores(categories, entries):
    """ — flag-gated framework-lane cosine scores, keyed by the
    caller's PATH namespace.

    Returns {path: cosine} for every framework doc present in the persisted
    index, or {} when `embedding_framework_channel_enabled` is off, the index
    is absent/degraded, or anything fails. Same structural graceful
    degradation as _tree_embedding_scores and _embedding_blend: an
    un-provisioned box has no index, cosine_scores returns {}, and this lane
    silently stays on the token baseline it has always used.
    """
    cfg = _load_retrieval_config()
    if not cfg.get("embedding_framework_channel_enabled", False):
        return {}
    if _freeze_on_model_drift():
        return {}
    try:
        from _embedding_retrieval import cosine_scores
        query = " ".join(c for c in categories
                         if isinstance(c, str) and c).strip()
        raw = cosine_scores(query) if query else {}
    except Exception:
        raw = {}
    if not raw:
        return {}
    out = {}
    for e in (entries or []):
        did = framework_doc_id(e)
        if did is not None and did in raw:
            out[e.get("path")] = raw[did]
    return out


def _tree_embedding_scores(categories, nodes):
    """ — flag-gated tree-lane cosine scores, joined back to the
    caller's BASENAME namespace.

    Returns {basename_key: cosine} for every node present in the persisted
    index, or {} when `embedding_tree_channel_enabled` is off, the index is
    absent/degraded, or anything fails (structural graceful degradation —
    same contract as _embedding_blend). The caller uses the map twice:
    eligibility (nodes above embedding_min_cosine join the matched set on
    the 'embedding' channel) and ranking (_score_weight_limit swaps the
    TF-IDF cosine bonus for these scores when present).
    """
    cfg = _load_retrieval_config()
    if not cfg.get("embedding_tree_channel_enabled", False):
        return {}
    if _freeze_on_model_drift():
        return {}
    try:
        from _embedding_retrieval import cosine_scores
        query = " ".join(c for c in categories
                         if isinstance(c, str) and c).strip()
        raw = cosine_scores(query) if query else {}
    except Exception:
        raw = {}
    if not raw:
        return {}
    out = {}
    for key, node in (nodes or {}).items():
        did = _tree_doc_id_for(node)
        if did is not None and did in raw:
            out[key] = raw[did]
    return out

def _sort_by_utility(entries, counters=None):
    """In-place sort by utilization.utilization_score desc, then created desc.

    Generic counterpart to `sort_universal_rbs` — applies to any record with
    the standard `utilization` sub-object schema (RB, guardrails, pattern
    signatures). Tie-break by `created` ensures fresh entries surface above
    older ones at equal utility. Mutates and returns the list.

    Poignancy blend (g-306-08): when enabled, utilization_score is MULTIPLIED by
    the poignancy factor (1.0 .. poignancy_weight_max). Multiplicative (not
    additive) is load-bearing: utilization_score values are tiny (p75 ~ 0.007 on
    the live corpus) while an additive bonus of up to 0.5 would dwarf them and
    let poignancy DOMINATE utilization — the g-306-08 A/B caught exactly that.
    Multiplicative is scale-invariant and bounded: a record can be displaced only
    by one within poignancy_weight_max x of its utilization, never by an
    arbitrarily-lower-utility record (the "no known-good knowledge hidden"
    property). The poignancy factor is a tertiary key so it still orders the
    large utilization_score==0 mass (where util*factor==0 for all). Flag off or
    null poignancy -> factor 1.0, so ordering is identical to pre-g-306-08 by
    default; records without a poignancy field (guardrails, pattern signatures)
    are unaffected.

    `counters` (g-358-05) is the utilization sidecar map for the ONE store these
    entries came from; None keeps the embedded-field reading. No kind dispatch
    is needed here even though this sorter serves three stores, because every
    call site is SINGLE-KIND — load_reasoning_bank passes rb counters,
    load_guardrails passes guardrails counters, and load_pattern_signatures
    passes None (pattern-signatures has no sidecar: _utilization_store.KINDS is
    ('reasoning-bank', 'guardrails'), so asking for one would raise). Sharing
    one map across a call's two sorts is why it is a PARAMETER rather than a
    load inside this function: load_reasoning_bank sorts twice (domain here,
    universal via sort_universal_rbs) and must not pay the read twice.

    A concurrent implementation of g-358-05 loaded a kind-MERGED map inside this
    function instead, on the premise that the lists arriving here are mixed. They
    are not — all three call sites are single-kind, which is what makes the
    per-store parameter both correct and more precise. Its measurement is worth
    keeping though: while no sidecar exists a load is 2 is_file() checks (11us,
    measured 2026-08-17) and `utilization_of` falls through to the embedded
    field, so ordering is byte-identical to pre-seam behaviour. WHEN THE WRITER
    LANDS each load becomes a real read of a small object — that is the point at
    which to decide on caching, deliberately not now (nothing to cache yet, and a
    cache would need an invalidation story).
    """
    cfg = _load_retrieval_config()
    blend = cfg.get("poignancy_blend_enabled", False)

    def _key(r):
        # No `or {}` guard: utilization_of documents that it returns {} rather
        # than None precisely so callers can .get() directly (see its docstring).
        # safe_num (): a non-numeric utilization_score was `str * float`
        # under the blend (and a mixed-type sort tuple without it) — one
        # malformed record crashed the whole query's sort.
        util = safe_num(
            _utilization_of(r, counters).get("utilization_score", 0) or 0,
            0.0, rid=r.get("id", ""), field="utilization_score")
        # The M-5 provenance secondary key is retired (, 2026-12-15):
        # no store record carries a provenance key (measured: 0 of 15,453 RB
        # records, 0 of the guardrails), so _prov_w() was a constant 0.9 for
        # every entry and removing the middle key is ordering-neutral. When the
        # poignancy blend is on, the poignancy factor stays a lower-priority
        # key so it still orders the large util*pf==0 mass.
        # str() on created: a non-string value would make this sort key a
        # mixed-type tuple against sibling records and crash the sort (same
        #  class — the record must cost itself, not the query).
        if blend:
            pf = _poignancy_weight(r, cfg)
            return (util * pf, pf, str(r.get("created", "") or ""))
        return (util, str(r.get("created", "") or ""))

    entries.sort(key=_key, reverse=True)
    return entries


def _relevance_floor(ranked, categories, cap):
    """Reserve the first `relevance_reserved_slots` cap slots for the entries
    with the strongest QUERY-TOKEN OVERLAP that the utility cut would drop.

    THE DEFECT (g-115-7318, measured 2026-08-23/24). Supplementary stores are
    admitted by a BOOLEAN (`_entry_matches`) and then ordered by UTILITY alone,
    so relevance is discarded at the door. On the live guardrail corpus 3,087 of
    4,702 records carry utilization_score > 0, so a freshly-encoded entry at 0.0
    cannot win a slot at any cap -- and it cannot earn utilization without being
    returned. Deadlock. Measured: guard-4838 ranked 377 of 431 on the query its
    OWN consumers are instructed to run; guard-4902 ranked 27 of 932 on verbatim
    text from its own rule field (cap shallow=20). 366 of the 431 and 757 of the
    932 had nonzero utility.

    WHY THE AXIS IS RELEVANCE, NOT RECENCY. The goal proposed reserving slots for
    recently-created entries. Measured and FALSIFIED: guard-4838 was the 13th
    NEWEST of the entries matching its own consumer query, so a 1-2 slot recency
    floor promotes three unrelated newer guardrails and still never delivers it.
    Relevance is the axis the ranking actually discards -- for that query 370 of
    431 candidates cleared the bare `>= 2` admission threshold while guard-4838
    matched all 5 query tokens, and a relevance floor takes it from 377 to 1.

    THE SHAPE IS THE SIBLING'S. This is `cosine_reserved_slots` (g-306-93) for
    the supplementary lane: reserve the top-N by relevance, leave the other
    (cap - N) slots ranked exactly as before. It needs NO embedding index -- the
    overlap count is already computed by the admission predicate -- which is why
    it ships DEFAULT ON while `embedding_blend_enabled` stays off. Bounded
    displacement is what keeps the "no known-good knowledge hidden" property
    honest: the (cap - N) highest-utility matches are untouched by construction.
    Measured over 120 recent goal titles (the real `--goal-title` traffic): the
    floor fired on 113, promoted entries at overlap median 5 / max 13, and the
    entries it displaced sat at utility median 0.2857 against a corpus max of
    0.8795 -- the bottom three of the top twenty, never the canon.

    NOT gated on `as_of`, deliberately -- and that is where it diverges from its
    two neighbours in every call site. `_embedding_blend` skips historical reads
    because it ranks yesterday's records against TODAY's semantic index. This
    floor reads only the query string and the entry's own stored text, so it is
    exactly as valid at T as it is now; skipping it would hand point-in-time
    reads the worse ranking.

    A strict no-op when nothing is being cut (`len(ranked) <= cap`): the floor
    exists to fix EXCLUSION, not to re-order a result that is returned whole.
    That keeps `load_pattern_signatures` (~5 active records) byte-identical.

    A RESERVED SLOT IS EARNED BY A STRICT RELEVANCE GAIN, never by eligibility
    alone: a candidate is promoted only when its overlap is strictly greater
    than that of the entry it displaces. Ties go to the incumbent, which is both
    equally relevant and better proven.

    THREE SLOT MECHANISMS NOW EXIST AND THEY ARE NOT INTERCHANGEABLE — say which
    lane you mean before touching any of them. `cosine_reserved_slots` reserves
    TREE slots by cosine; `_universal_relevance_split` / `universal_relevance_slots`
    splits the UNIVERSAL-RB cap by cosine; this one reserves DOMAIN supplementary
    slots by token overlap. The first two need the embedding index and are gated
    behind `embedding_blend_enabled` (off), so on a box with no index they are
    inert — which is precisely the hole this one fills, and why it must never be
    folded into either. (The universal split alone then falls back to its own
    token-overlap pulls, `_universal_token_pulls` — g-115-10616.)
    """
    if cap <= 0 or len(ranked) <= cap:
        return ranked
    cfg = _load_retrieval_config()
    # try/except-to-default on both reads, mirroring _universal_relevance_split:
    # a hand-edited tree.yaml with a non-numeric value must degrade to the
    # documented default, never raise inside a retrieval call.
    try:
        slots = int(cfg.get("relevance_reserved_slots", 3))
    except (TypeError, ValueError):
        slots = 3
    slots = max(0, min(slots, cap))
    if slots == 0:
        return ranked
    # STRICTLY above the admission threshold: at the threshold the floor would
    # reserve slots for bare-minimum accidental matches (370 of 431, measured).
    try:
        min_ov = int(cfg.get("relevance_floor_min_overlap", 3))
    except (TypeError, ValueError):
        min_ov = 3
    if min_ov <= _TEXT_FALLBACK_MIN_OVERLAP:
        min_ov = _TEXT_FALLBACK_MIN_OVERLAP + 1
    overlaps = [_query_overlap(r, categories) for r in ranked]
    pool = sorted((i for i in range(cap, len(ranked)) if overlaps[i] >= min_ov),
                  key=lambda i: (-overlaps[i], i))
    # STRICTLY GREATER than the entry it displaces, or no promotion. Clearing
    # min_ov makes a candidate ELIGIBLE; it does not make the swap an
    # IMPROVEMENT. Where a candidate ties the entry it would push out, the two
    # are equally relevant and the incumbent additionally has more utilization —
    # so the swap is pure churn, and it costs a strictly better record its slot.
    # Caught by test_embedding_blend's cap-after-widen pin, which builds 21
    # equal-overlap guardrails around one cosine-widened entry: without this
    # test the floor evicted the widened entry for the two LOWEST-utility of the
    # 21 identical matches.
    promo = []
    for cand in pool[:slots]:
        displaced = cap - 1 - len(promo)
        if displaced < 0 or overlaps[cand] <= overlaps[displaced]:
            break
        promo.append(cand)
    if not promo:
        return ranked
    promo_set = set(promo)
    keep = cap - len(promo)
    head = [ranked[i] for i in promo] + ranked[:keep]
    tail = [r for i, r in enumerate(ranked) if i >= keep and i not in promo_set]
    return head + tail


def load_reasoning_bank(categories, depth="medium", read_only=False, entry_type=None,
                        as_of=None):
    """Load active reasoning bank entries, partitioned into domain + universal.

    entry_type (g-306-11): when non-null, restrict the candidate set to records
    whose `entry_type` field equals it (e.g. "procedure"). The filter is applied
    to `active` BEFORE partition/sort/cap/bump, so the bump-set==return-set
    invariant below still holds and non-matching entries' retrieval_count is
    never polluted. None (the default) = no filter — byte-identical to the
    pre-g-306-11 behavior; existing callers need no change.

    as_of (g-306-36): when non-null (an ISO-8601 instant T), switch from the
    "current active records" view to the BI-TEMPORAL point-in-time view —
    return the record VERSIONS that were valid at T (`_valid_at`), regardless
    of current `status`. The status filter is DROPPED on this path on purpose:
    a record that was active at T but has since been falsified (status retired,
    valid_to=T2) must still surface for "what was believed at T". as_of also
    forces NO counter bump — a historical read is observational and must not
    inflate the retrieval_count that ranks CURRENT records. None (the default)
    = exact pre-g-306-36 current-version behavior.

    Universal entries (framework-* category OR applies_to in {any, framework})
    are always surfaced as meta_lessons, capped at UNIVERSAL_RB_CAP (see
    _universal_relevance_split). The returned `domain` list is every entry —
    universal or not — that `_entry_matches` admits (strict category, then
    token-overlap fallback), sorted by `utilization.utilization_score` desc then
    `created` desc, blended, minus the ids already in meta_lessons, and capped at
    SUPPLEMENTARY_CAPS[depth]. The name `domain` is historical.

    INVARIANT (utility_ratio alignment, 2026-05-09 fresh-eyes-fix): the bump
    set MUST equal the return set. retrieval_count is bumped ONLY on the
    records actually returned (post-filter, post-sort, post-cap). Mirror in
    utilization-feedback.py increment_supplementary: helpful++ fires only on
    `session.supplementary_items`, which is built from the return set. If
    bump and return diverge, `helpful/rc` underestimates true helpfulness for
    bumped-but-cap-rejected records — utility_ratio drifts toward 0, the
    record sinks in ranking, never gets returned, never recovers. That was
    the post-P0 #1 / pre-fresh-eyes bug. The fresh-eyes-fix realigns them.

    DO NOT bump unconditionally on `is_universal_rb(rec) or
    _entry_matches_category(rec, categories)` — that is the predicate that
    decides ELIGIBILITY, but the cap is what decides RETURN. Bump on RETURN.

    Counter writes route through `_locked_bump_jsonl` so the locked
    read-modify-write does not clobber concurrent `reasoning-bank-add.sh`
    writes from the partner agent. The two-phase pattern (snapshot read for
    ranking, locked bump for the return-set IDs) has a small TOCTOU window
    — a record added between snapshot and lock won't be bumped this call,
    next call picks it up. Acceptable.
    """
    cap = SUPPLEMENTARY_CAPS.get(depth, SUPPLEMENTARY_CAPS["medium"])
    as_of_dt = _as_of_dt_or_raise(as_of)
    records = _read_store(RB_PATH, "reasoning-bank")
    # : as_of set => point-in-time validity filter (versions valid at T,
    # status-agnostic). as_of None => current-active view (byte-identical path).
    if as_of_dt is None:
        active = [r for r in records if r.get("status") == "active"]
    else:
        active = [r for r in records if _valid_at(r, as_of_dt)]
    # : optional entry_type filter (e.g. "procedure"). Applied here,
    # before partition/sort/cap/bump, so both partitions and the bump-set are
    # restricted consistently. None => no-op (default).
    if entry_type is not None:
        active = [r for r in active if r.get("entry_type") == entry_type]
    universal = [r for r in active if is_universal_rb(r)]
    # The domain lane admits UNIVERSAL entries that MATCH the query too
    # ( / ). It used to exclude them, leaving universal
    # lessons — 84% of the bank (9,905 of 11,771 active, 2026-09-29) — only the
    # 5-slot meta_lessons lane, where 3 slots go to the most-used entries
    # regardless of the query. Measured on a frozen snapshot: a universal
    # lesson queried by its own when_to_use came back 38% of the time before,
    # 100% after; one added since the last index build, 0% before, 100% after.
    # A blind rating of 40 real queries' changed entries favoured the new page
    # 37-1. An entry the universal split then picks for meta_lessons is removed
    # from this lane below, so no id appears in both.
    domain = [r for r in active if _entry_matches(r, categories)]
    # Sidecar counters loaded ONCE and shared by BOTH sorts below ():
    # this lane ranks twice — domain here, universal at sort_universal_rbs —
    # and they are the same store, so a second read would be pure waste.
    # Free today (absent sidecar returns {} immediately); measured cost once
    # the writer lands is ~25 ms against this lane's ~100 ms store read.
    _rb_counters = _load_counters("reasoning-bank")
    _sort_by_utility(domain, _rb_counters)
    #  b2: flag-gated embedding hybrid (widen + cosine re-rank) BEFORE
    # the cap, so semantic matches compete for slots by relevance. Skipped on
    # as_of reads — blending a historical view against the current-corpus
    # index would rank yesterday's records by today's semantics.
    if as_of_dt is None:
        domain = _embedding_blend(domain, active, categories)
    sort_universal_rbs(universal, _rb_counters)
    # : flag-gated relevance split of the universal cap. as_of reads
    # keep the pure utilization slice — same historical-view reasoning as the
    # domain-lane blend above.
    # Clear UNCONDITIONALLY, before the as_of branch. This must not sit inside
    # the `is None` arm: the consumer pops on the way out, so the carrier is
    # normally empty by the time the next request arrives — but a request that
    # populates it and then RAISES before _log_retrieval_trace (anything between
    # those two calls in endpoints/retrieve.py) leaves it dirty, and the next request
    # that reaches the trace write WITHOUT running the split then inherits the
    # previous request's numbers. Measured leak: an as_of read emitted
    # status="ran" with a prior request's picked/backfilled counts, and because
    # the rate contract selects exactly status=="ran" rows, the contaminated row
    # is COUNTED — corrupting the metric this instrument exists to produce.
    # Every request that can reach the trace write passes through here
    # (endpoints/retrieve.py calls it unconditionally), so clearing here closes the
    # window entirely. Pop-on-read protects the request AFTER the consumer;
    # this protects the request after a FAILED one. ( fresh-eyes;
    # guard-1663 — never let a process-global carry across owners.)
    _UNIVERSAL_SPLIT_STATS.clear()
    # : same unconditional-clear reasoning for the supplementary
    # blend-status carrier (written by _embedding_blend on both the RB and
    # guardrail calls; load_guardrails clears too for guardrail-only paths).
    _BLEND_STATS.clear()
    #  (cont.): as_of reads never run the blend, so there is no pull-slot
    # outcome to report. Leaving the carrier empty (rather than writing zeros)
    # keeps "the lane did not run" distinct from "the lane ran and picked none" —
    # the same conflation the four-valued status exists to prevent.
    if as_of_dt is None:
        universal = _universal_relevance_split(
            universal, categories, stats=_UNIVERSAL_SPLIT_STATS)
    else:
        universal = universal[:UNIVERSAL_RB_CAP]
    # Dedupe AFTER the universal split has chosen meta_lessons and BEFORE the
    # floor and cap, so a lesson already served there does not also spend a
    # domain slot — the slot goes to the next entry instead.
    _ml_ids = {r.get("id") for r in universal}
    domain = [r for r in domain if r.get("id") not in _ml_ids]
    # : reserve a bounded number of cap slots for the strongest
    # token-overlap matches. OUTSIDE the as_of guard above on purpose — it reads
    # only the query and the entry's own text, so it is valid at any T (see
    # _relevance_floor). AFTER the blend so the blend's re-rank cannot undo it,
    # BEFORE the cap so the bump-set == return-set invariant below still holds.
    domain = _relevance_floor(domain, categories, cap)
    domain = domain[:cap]

    # : never bump on a point-in-time (as_of) read — it is observational
    # history, not current usage, and would inflate the counters that rank
    # current records (and could touch retired/closed versions).
    if not read_only and as_of_dt is None:
        bump_ids = {r["id"] for r in domain} | {r["id"] for r in universal}

        def _should_bump(rec):
            return (rec.get("id") in bump_ids
                    and rec.get("status") == "active")

        _locked_bump_jsonl(RB_PATH, _should_bump, kind="reasoning-bank")

    return domain, universal

def load_guardrails(categories, depth="medium", read_only=False, as_of=None):
    """Load active guardrails matching the requested categories.

    Filtered by `_entry_matches` (strict category, then token-overlap fallback), sorted by
    `utilization.utilization_score` desc then `created` desc, capped at
    SUPPLEMENTARY_CAPS[depth].

    as_of (g-306-36): point-in-time validity filter — see load_reasoning_bank.
    Non-null as_of returns the guardrail VERSIONS valid at T (status-agnostic,
    no counter bump). None = current-active view (byte-identical path).

    INVARIANT (utility_ratio alignment): bump fires only on the records
    actually returned. Mirrored by utilization-feedback.py
    increment_supplementary which targets `session.supplementary_items`.
    See load_reasoning_bank docstring for the rationale and incident history.
    Concurrent `guardrails-add.sh` writes are protected by the lock.
    """
    cap = SUPPLEMENTARY_CAPS.get(depth, SUPPLEMENTARY_CAPS["medium"])
    as_of_dt = _as_of_dt_or_raise(as_of)
    # : unconditional carrier clear for guardrail-only request
    # paths (load_reasoning_bank has the mirror clear) — as_of requests
    # skip the blend, so the carrier must be empty rather than stale.
    _BLEND_STATS.clear()
    records = _read_store(GUARD_PATH, "guardrails")
    if as_of_dt is None:
        active = [r for r in records if r.get("status") == "active"]
    else:
        active = [r for r in records if _valid_at(r, as_of_dt)]
    filtered = [r for r in active if _entry_matches(r, categories)]
    _sort_by_utility(filtered, _load_counters("guardrails"))
    #  b2: flag-gated embedding hybrid — see load_reasoning_bank.
    if as_of_dt is None:
        filtered = _embedding_blend(filtered, active, categories)
    #  — see the sibling comment in load_reasoning_bank. Unconditional
    # by design; the bump below still keys off the post-cap list.
    filtered = _relevance_floor(filtered, categories, cap)
    filtered = filtered[:cap]

    if not read_only and as_of_dt is None:
        bump_ids = {r["id"] for r in filtered}

        def _should_bump(rec):
            return (rec.get("id") in bump_ids
                    and rec.get("status") == "active")

        _locked_bump_jsonl(GUARD_PATH, _should_bump, kind="guardrails")

    return filtered

def load_pattern_signatures(categories, depth="medium", read_only=False, as_of=None):
    """Load active pattern signatures matching the requested categories.

    Filtered by `_entry_matches` (strict category, then token-overlap fallback),
    sorted by utilization, embedding-blended like the two sibling lanes, capped
    at SUPPLEMENTARY_CAPS[depth]. 102 active on 2026-09-29, so the cap binds.

    as_of (g-306-36): point-in-time validity filter — see load_reasoning_bank.
    Pattern signatures carry no explicit valid_from/valid_to yet (out of the
    g-306-35 writer scope), but `_valid_at` falls back to `created`, so an as_of
    query still returns a COHERENT point-in-time view (patterns that existed at
    T) alongside the as_of-filtered RB/guardrails — not current patterns mixed
    with historical RB. None = current-active view (byte-identical path).

    INVARIANT (utility_ratio alignment): bump fires only on returned records.
    See load_reasoning_bank docstring. Concurrent `pattern-signatures-add.sh`
    writes are protected by the lock.
    """
    cap = SUPPLEMENTARY_CAPS.get(depth, SUPPLEMENTARY_CAPS["medium"])
    as_of_dt = _as_of_dt_or_raise(as_of)
    records = read_jsonl(SIGS_PATH)
    if as_of_dt is None:
        active = [r for r in records if r.get("status") == "active"]
    else:
        active = [r for r in records if _valid_at(r, as_of_dt)]
    filtered = [r for r in active if _entry_matches(r, categories)]
    # No counters arg (): pattern-signatures has NO sidecar —
    # _utilization_store.KINDS is ('reasoning-bank', 'guardrails') and
    # _check_kind would raise. This lane keeps reading the embedded field, which
    # is correct rather than a gap: nothing splits these counters out.
    _sort_by_utility(filtered)
    # Same embedding blend as the two sibling lanes (). Without it
    # the final order was utility, not relevance: a signature the query named
    # sat at rank 16 behind higher-utility off-topic ones (sig-14, sig-38 on
    # 2026-09-29), and a query sharing <2 long tokens never reached it at all.
    # Needs `signature` rows in the index (embedding-index-build.py writes them
    # since the same change); until the index is rebuilt every signature is
    # unindexed, sorts AT the threshold, and the order is unchanged — measured
    # identical on the old index. The status it writes to _BLEND_STATS is the
    # value the guardrail call already wrote: flag, index and query are shared.
    if as_of_dt is None:
        filtered = _embedding_blend(filtered, active, categories)
    #  — same floor as the two sibling lanes.
    filtered = _relevance_floor(filtered, categories, cap)
    filtered = filtered[:cap]

    if not read_only and as_of_dt is None:
        bump_ids = {r["id"] for r in filtered}

        def _should_bump(rec):
            return (rec.get("id") in bump_ids
                    and rec.get("status") == "active")

        _locked_bump_jsonl(SIGS_PATH, _should_bump)

    return filtered

# ---------------------------------------------------------------------------
# Framework rules + conventions (G8, 2026-05-12 — retrieval-triggers.md).
#
# Until this loader landed, the F store (.claude/rules/*.md,
# core/config/conventions/*.md, world/conventions/*.md) was reachable only
# by exact convention key (`load-conventions.sh <name>` → returns path if
# not yet in context). Agents could read a rule they already knew the name
# of, but could NOT retrieve "the rule that covers X" by topic. G8 in
# core/config/conventions/retrieval-triggers.md flagged this as the last
# remaining trigger gap; this loader closes it.
#
# Single source of truth: the index is rebuilt on every retrieve.sh call.
# Corpus is ~94 files today and the body sample per file is capped at 500
# chars — reading all three globs costs O(ms), negligible against the
# tree-match + JSONL reads this script already does. No parallel YAML, no
# cache state to invalidate. If the corpus grows past ~500 files this can
# swap to an mtime-keyed cache; rebuild-every-call is the simplest correct
# form at the current size.
# ---------------------------------------------------------------------------

FRAMEWORK_RULES_DIR = PROJECT_ROOT / ".claude" / "rules"
FRAMEWORK_CORE_CONVENTIONS_DIR = CONFIG_DIR / "conventions"
# WORLD_DIR is None on a pre-init deployment (the _paths.py hard-cut retired
# the old always-a-Path fallback chain — ), so guard the join; the
# check in `_framework_file_sources` skips both the None case and fresh worlds
# where the conventions subdir is absent. The daemon endpoint rebinds this
# per-request from ctx paths, same as the store paths above.
FRAMEWORK_WORLD_CONVENTIONS_DIR = WORLD_DIR / "conventions" if WORLD_DIR else None

# Tier ordering. Rules apply across every domain, core conventions are the
# next-broadest scope, world conventions are domain-specific. Sorting by
# tier surfaces higher-leverage hits first when a query matches multiple
# files.
_FRAMEWORK_TIER_RANK = {"rule": 0, "core-convention": 1, "world-convention": 2}

# Body sample size. Enough text for token-overlap matching AND for the LLM
# to decide whether to Read the full file, without bloating retrieve output.
_FRAMEWORK_BODY_SAMPLE_CHARS = 500

# Cap on returned framework rule entries. Corpus is ~94 files today; 15 is
# tight enough to keep the result focused but loose enough that genuine hits
# on multi-token queries surface. Symmetric in spirit with SUPPLEMENTARY_CAPS
# shallow=20 but tighter because the corpus is smaller.
FRAMEWORK_RULES_CAP = 15

_YAML_FRONTMATTER_RE = re.compile(r"^---\s*\n.*?\n---\s*\n", re.DOTALL)
# Header regex applied line-by-line (NOT against the full body) so we can skip
# lines inside fenced code blocks — `# foo` and `## foo` lines inside ``` fences
# are example code, not document structure. Audited 2026-05-12: 138 spurious
# header captures (board.md / coordination.md / agent-spawning.md /
# rationale-extraction.md etc.) would polute the matcher corpus without the
# fence skip. Indented code blocks (4-space prefix) naturally fail this regex
# because `#` would no longer be at column 0.
_FRAMEWORK_HEADER_RE = re.compile(r"^#{2,4}\s+(.+)$")

def _framework_file_sources():
    """Yield (path, source_tier) for every framework rule + convention markdown file.

    Three roots, fixed order: .claude/rules > core/config/conventions >
    world/conventions. Order within each tier is glob-sorted for stability.
    World conventions are skipped silently when WORLD_DIR/conventions is
    missing (fresh world or world-only prime path).
    """
    if FRAMEWORK_RULES_DIR.exists():
        for p in sorted(FRAMEWORK_RULES_DIR.glob("*.md")):
            yield p, "rule"
    if FRAMEWORK_CORE_CONVENTIONS_DIR.exists():
        for p in sorted(FRAMEWORK_CORE_CONVENTIONS_DIR.glob("*.md")):
            yield p, "core-convention"
    if FRAMEWORK_WORLD_CONVENTIONS_DIR is not None and FRAMEWORK_WORLD_CONVENTIONS_DIR.exists():
        for p in sorted(FRAMEWORK_WORLD_CONVENTIONS_DIR.glob("*.md")):
            yield p, "world-convention"

def _build_framework_index():
    """Build framework rule + convention index entries from disk.

    Field names are chosen for compatibility with `_entry_matches_text`
    (which scans `title`, `content`, `tags`, `summary`, `when_to_use`).
    Semantics map to the user-facing spec:
      title       — H1 of the file, or filename stem fallback
      content     — first 500 chars of body, post-frontmatter (the
                    "body sample" the LLM uses to decide whether to Read)
      tags        — all H2/H3/H4 header lines (section names contribute
                    discriminative tokens, e.g. "Anti-patterns",
                    "Multi-signal requirement", "Pre-Completion Review")
      path        — repo-relative path for display; absolute when the
                    file lives outside PROJECT_ROOT (world conventions
                    on an external drive)
      source_tier — rule / core-convention / world-convention
    """
    entries = []
    for path, tier in _framework_file_sources():
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            # Unreadable file — skip silently rather than fail the whole
            # retrieve call. The index is opportunistic; one bad file
            # should not block every other framework rule from surfacing.
            continue
        # Strip optional YAML front matter. Most rule/convention files
        # have none; a few use `domain-leak-exempt:` markers etc.
        fm = _YAML_FRONTMATTER_RE.match(text)
        body = text[fm.end():] if fm else text
        # Title: first H1 outside any fenced block, fallback to filename
        # stem. Section headers (H2/H3/H4) are also collected as
        # token-overlap fodder. Single pass over the body:
        #   - track ``` fences so example `# foo` / `## foo` inside code
        #     blocks don't get captured as real document structure
        #   - first non-fenced `# ` line wins as title; subsequent `# `
        #     lines (rare) are ignored
        title = path.stem.replace("-", " ").replace("_", " ").title()
        headers = []
        in_fence = False
        found_h1 = False
        for line in body.splitlines():
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            stripped = line.strip()
            if not found_h1 and stripped.startswith("# "):
                title = stripped[2:].strip()
                found_h1 = True
                continue
            m = _FRAMEWORK_HEADER_RE.match(line)
            if m:
                headers.append(m.group(1).strip())
        # Body sample.
        sample = body[:_FRAMEWORK_BODY_SAMPLE_CHARS]
        # Display path — repo-relative when possible, absolute otherwise.
        # Normalize to forward slashes for consistency with tree_node `file`
        # paths (which are canonical forward-slash because they're stored in
        # YAML). A caller substring-matching `rules/verify-before-assuming`
        # should hit on every platform, not just POSIX.
        try:
            rel = str(path.relative_to(PROJECT_ROOT)).replace("\\", "/")
        except ValueError:
            rel = str(path).replace("\\", "/")
        entries.append({
            "path": rel,
            "title": title,
            "tags": headers,
            "content": sample,
            "source_tier": tier,
        })
    return entries

def load_framework_rules(categories):
    """Return framework rule + convention entries matching the requested categories.

    Reuses `_entry_matches_text` (token-overlap) so free-text queries find
    framework rules on the same surface as reasoning bank / guardrails.
    No side effects — no counter writes, no JSONL bumps, no cache state.
    Sorted by tier (rule > core-convention > world-convention) then path
    for stability; capped at FRAMEWORK_RULES_CAP.

    Returns [] when categories is empty/falsy — symmetric with
    `_entry_matches_text`, which requires at least one query token.

    g-306-340 adds a flag-gated SEMANTIC eligibility channel alongside the
    token one. Measured on a fleet box with the embedding channel alive: the
    paraphrase "is my teammate agent actually down or just quiet" still
    missed partner-liveness.md, because the tree and rb/guardrail lanes had
    gone semantic and this one had not. Docs whose query-cosine clears the
    lane floor now join the match set even when token overlap missed them.
    DEFAULT OFF, per the same per-lane A/B discipline g-306-83 set — each
    lane enables on its own evidence, never on a sibling's.
    """
    if not categories:
        return []
    entries = _build_framework_index()
    matches = [e for e in entries if _entry_matches_text(e, categories)]

    emb = _framework_embedding_scores(categories, entries)
    if emb:
        # Lane-specific floor falling back to the shared value, mirroring
        # 's reasoning for the tree lane: embedding_min_cosine was
        # tuned on the supplementary rb/guardrail lane's evidence, so
        # retuning it here would silently move THAT lane. Deleting the
        # override key restores the shared behaviour exactly.
        cfg = _load_retrieval_config()
        try:
            min_cos = float(cfg.get("embedding_framework_min_cosine",
                                    cfg.get("embedding_min_cosine", 0.35)))
        except (TypeError, ValueError):
            min_cos = 0.35
        seen = {e.get("path") for e in matches}
        for e in entries:
            p = e.get("path")
            if p in seen:
                continue
            score = emb.get(p)
            if score is not None and score >= min_cos:
                matches.append(e)
                seen.add(p)

    # Sort is deliberately UNCHANGED — tier then path, exactly as before, so
    # a semantically-admitted doc ranks like any other match rather than on a
    # second ranking policy invented here. NOTE for the A/B: because the cap
    # cuts in tier order, a world-convention admitted by cosine can still be
    # trimmed by FRAMEWORK_RULES_CAP when 15 higher-tier docs already matched.
    # Whether that starves the semantic channel is a QUESTION FOR THE
    # MEASUREMENT, not something to pre-solve by reordering the lane.
    matches.sort(key=lambda e: (_FRAMEWORK_TIER_RANK.get(e["source_tier"], 99),
                                e["path"]))
    return matches[:FRAMEWORK_RULES_CAP]

# ---------------------------------------------------------------------------
# Forged skills ( — implementation of the decision 
# measured its way to).
#
# The problem: a goal's execution can reinvent work a forged skill already
# does.  measured 24 of 632 completed goals (3.8%) carrying a
# forged trigger phrase LITERALLY, and established that 3.8% is a FLOOR, not
# an estimate — triggers are INTENT-phrased ("land a stranded PR") while
# goals are PROBLEM-phrased ("commit is stranded on an unmerged branch").
# The measurement proves its own undercount: /8177 matched on
# "stranded commit" while  — same family, same defect, hand-executed
# the same session — did not, on wording alone.
#
# Why this lane and not an execute-preamble grep: a grep can only ever catch
# the literal 3.8% and is blind to exactly the intent-vs-problem gap that
# dominates. This surfaces at goal-execution retrieval, already upstream of
# Phase 6.5, so it satisfies  outcome 3 without a new call site.
#
# THE BINDING IS LOAD-BEARING AND IS *NOT* THE RB/GUARDRAIL ONE. Forged
# skills carry NO category field, so the combined `_entry_matches` predicate
# (strict category FIRST, token-overlap only as fallback) would match nothing
# and return an empty store on every query — and it would LOOK correct,
# because empty is also what a genuine no-match returns. This lane therefore
# binds DIRECTLY to `_entry_matches_text`, the same choice `load_framework_rules`
# makes for the same reason. That channel is what the goal's whole rationale
# rests on: token overlap surfaces stranded+PR/branch and two-way+diff despite
# the phrasing mismatch. Bind it anywhere else and the 3.8%-floor argument
# stops applying.
# ---------------------------------------------------------------------------

FORGED_SKILLS_PATH = WORLD_DIR / "forged-skills.yaml" if WORLD_DIR else None

# Cap on returned forged-skill entries. Deliberately tighter than
# FRAMEWORK_RULES_CAP: the job is to surface THE matching skill, not a
# catalogue, and an over-long list at execution time is noise the reader
# scrolls past. 80 skills live in the store today, which is EXACTLY
# SUPPLEMENTARY_CAPS["deep"] — so an unranked lane would return everything at
# depth=deep and the cap would be doing nothing. Ranking by query overlap
# before the cut (below) is what makes this number mean something.
FORGED_SKILLS_CAP = 10


def _build_forged_skills_index():
    """Synthetic match entries for the forged-skill registry.

    Field names are chosen for compatibility with `_entry_token_corpus`
    (which scans `title`, `content`, `rule`, `summary`, `tags`,
    `when_to_use.conditions`):
      name    — the registry key, which IS the skill name; there is no id field
      title   — the same key, so the skill's own words join the match corpus
      content — the trigger phrases joined; THIS is the text the lane matches on

    STORE SHAPE, measured 2026-09-01 rather than assumed: the YAML has TWO
    top-level keys, `skills` (80 entries, 79 carrying triggers) and
    `skills_pending_commit` (2). The skill records are nested one level DOWN
    under `skills` — a loader that iterates the top level finds two keys, no
    triggers, and returns an empty index while looking perfectly healthy.
    `skills_pending_commit` is deliberately EXCLUDED: an uncommitted skill is
    not yet reachable fleet-wide, so surfacing it would advertise a capability
    a peer Body cannot invoke.

    Opportunistic like `_build_framework_index`: an unreadable or malformed
    store yields [] rather than failing the whole retrieve call.
    """
    if not FORGED_SKILLS_PATH:
        return []
    data = read_yaml(FORGED_SKILLS_PATH)
    skills = (data or {}).get("skills")
    if not isinstance(skills, dict):
        return []
    entries = []
    for name, rec in skills.items():
        if not isinstance(name, str) or not isinstance(rec, dict):
            continue
        triggers = [t for t in (rec.get("triggers") or []) if isinstance(t, str)]
        if not triggers:
            # No triggers = nothing to match on. Skipping keeps the corpus
            # honest rather than admitting an entry that can never hit.
            continue
        entries.append({
            "name": name,
            "title": name,
            "content": " ".join(triggers),
            "triggers": triggers,
            "type": rec.get("type"),
            "parent": rec.get("parent"),
            "companion_scripts": rec.get("companion_scripts") or [],
        })
    return entries


def load_forged_skills(categories):
    """Return forged skills whose TRIGGER phrases overlap the query.

    Reuses `_entry_matches_text` (token overlap) — see the block comment
    above for why the category-first predicate is wrong for this store.
    No side effects: forged skills carry no utilization counters, so there
    is nothing to bump and no lock to take (same shape as
    `load_framework_rules`).

    Ranked by `_query_overlap` DESC then name, then capped. The rank is not
    cosmetic: at 80 entries the store sits exactly on the deep supplementary
    cap, so cutting an unranked list would be indistinguishable from not
    capping at all.

    Returns [] when categories is empty/falsy — symmetric with
    `_entry_matches_text`, which requires at least one query token.
    """
    if not categories:
        return []
    entries = _build_forged_skills_index()
    matches = [e for e in entries if _entry_matches_text(e, categories)]
    matches.sort(key=lambda e: (-_query_overlap(e, categories), e["name"]))
    return matches[:FORGED_SKILLS_CAP]

def load_experiences(categories, depth, read_only=False, goal_match=None):
    """Load top N experiences matching any category. Increment retrieval counters unless read_only.

    Counter writes are SPOOLED and folded back by one locked RMW per interval
    (g-358-216, `_experience_stats_spool`); an id whose spool append fails
    routes through `_locked_bump_jsonl` (with the `retrieval_stats.*` field
    path — experiences nest counters there rather than under `utilization`) so
    concurrent experience-archive writes from aspirations-execute are not
    clobbered.

    `goal_match` (g-115-5619) is an optional predicate `record -> bool` that
    says whether a record belongs to the goal in hand. When given, up to
    `limit` live records it accepts that the category selection did not
    already take are returned AHEAD of that selection, newest first. The
    union is additive: the category selection is never trimmed or reordered,
    so with no predicate (no goal, or a caller that passes none) the result
    is exactly what it was before. The predicate is injected rather than
    computed here because the goal-id derivation the experience read path
    uses lives in a module this one must not import (daemon import surface,
    `store_registry.py:471`); the daemon endpoint supplies it."""
    if not EXP_PATH:
        return []
    records = read_jsonl(EXP_PATH)

    #  (shape (b) of ): widen the READ to the archive as
    # a READ-ONLY tail-fill. The archive path is DERIVED from EXP_PATH at CALL
    # time (guard-130): the daemon twin re-binds _r.EXP_PATH per request and
    # calls this function, so a derived path follows the re-bind for free and
    # cannot read the wrong agent's archive; a second module-level constant
    # would need its own re-bind line. Every archive record carries
    # archived:true (measured 2026-12-07: 1623/1623 in alpha's archive), so
    # they are matched in a SECOND loop below with the archived check
    # exempted for archive-sourced records ONLY — the check still guards the
    # live file against mid-sweep archived records. Retired records are
    # SKIPPED ( contract, experience.md § Retiring a Record): a
    # record carrying retired_reason was taken out of service by
    # experience-retire.sh, and serving it as tail-fill would undo the retire.
    # Read-only in every sense: the bump below is _locked_bump_jsonl(EXP_PATH,
    # ...) — a hardcoded LIVE path that no-ops on ids absent from it — so an
    # archive record can never be written (shape (c) was rejected: never
    # re-arm the one-way door, guard-731).
    archive_path = EXP_PATH.with_name("experience-archive.jsonl")
    archive_records = []
    if archive_path.is_file():
        archive_records = [r for r in read_jsonl(archive_path)
                           if not r.get("retired_reason")]

    limit = EXP_LIMITS.get(depth, 5)

    # Filter by any category match + not archived.
    #
    # Uses `_entry_matches` — the SAME predicate as load_reasoning_bank,
    # load_guardrails and load_pattern_signatures (strict bidirectional
    # category match, then the ≥2-distinct-≥5-char-token text fallback added
    # 2026-05-12 for retrieval-triggers.md G9/R3). This loader was the one
    # supplementary store G9 never reached, and it kept a NARROWER matcher
    # than any sibling: one-directional containment (`c in exp_cat`, so
    # "npc-intelligence" did NOT match a "npc-intelligence-evaluation"
    # record) and no text fallback at all.
    #
    # That omission is why `retrieval_stats.times_useful` had no live writer
    # (). The  wire-in (2026-08-11, 08e87d67a) correctly
    # taught retrieve.py to emit {"type":"experience"} into
    # supplementary_items and utilization-feedback.py to route that type to
    # _increment_experience_stat — but it fed those on a list this filter
    # left EMPTY for every free-text query, which is the query shape
    # guard-519 explicitly instructs agents to use. Measured 2026-08-21
    # (zeta, uname -r 6.8.0-137-generic) across 4,198 live
    # records from 7 agents: 1,186 records created since the wire-in, ZERO
    # with times_useful > 0; the archive sweep's never-archive-high-value
    # guard (rc>=5 AND utility_ratio>=0.5) protected a population of exactly
    # 0. Before/after panel: 5 free-text queries returned 0 experiences each
    # while two exact-category queries returned 15 each.
    matching = []
    for r in records:
        if r.get("archived", False):
            continue
        if _entry_matches(r, categories):
            matching.append(r)

    # Sort by retrieval_count descending (most-proven first). safe_num
    # (): a non-numeric count would make a mixed-type sort key and
    # crash the whole query's sort.
    matching.sort(
        key=lambda r: safe_num(
            (r.get("retrieval_stats") or {}).get("retrieval_count", 0), 0.0,
            rid=r.get("id", ""), field="retrieval_stats.retrieval_count"),
        reverse=True,
    )

    # : TAIL-FILL from the archive. The sort above is stable and
    # archive records carry retrieval_count==0 (measured 273/283 at decision
    # time; the sort key is the live count either way), so archive records
    # land BELOW every live record that matched and can never displace a
    # proven one — they only fill the remainder when matching is thin. The
    # archived check is exempted for archive-sourced records ONLY (they all
    # carry archived:true — the file IS the archive); the check above still
    # guards the live file. retired_reason records were already dropped at
    # read (). Ids already taken from the live file are skipped so
    # a record that exists in both files is returned exactly once.
    if archive_records:
        taken = {r.get("id") for r in matching}
        archive_matching = [r for r in archive_records
                            if r.get("id") not in taken
                            and _entry_matches(r, categories)]
        archive_matching.sort(
            key=lambda r: safe_num(
                (r.get("retrieval_stats") or {}).get("retrieval_count", 0), 0.0,
                rid=r.get("id", ""), field="retrieval_stats.retrieval_count"),
            reverse=True,
        )
        matching = matching + archive_matching

    selected = matching[:limit]

    # : a recurring goal's runs are categorized by each run's topic,
    # so its own history is scattered across the very dimension the category
    # match above indexes on (measured on a goal with 9 records under 8
    # categories: no category query reached more than 1-2 of them, while
    # `experience-read --goal` returned all 9). Union in the goal's own live
    # records. Additive — `selected` is never trimmed — and the own records
    # are bumped below like any other returned record, because they were
    # returned. `created` is script-stamped ISO text, so it sorts as text.
    if goal_match is not None:
        taken = {r.get("id") for r in selected}
        # : the own-records union reaches the archive too — the
        # goal's OWN history is exactly what this lane exists for, whatever
        # age its records have. The live `archived` check stays for the live
        # file; archive_records already carries no retired_reason records
        # (dropped at read) and its records are all archive-sourced.
        own = [r for r in records
               if not r.get("archived", False)
               and r.get("id") not in taken
               and goal_match(r)]
        own += [r for r in archive_records
                if r.get("id") not in taken
                and goal_match(r)]
        own.sort(key=lambda r: str(r.get("created") or ""), reverse=True)
        selected = own[:limit] + selected

    if not read_only and selected:
        selected_ids = {r["id"] for r in selected}

        # : SPOOL the bump and drain it at most once per interval,
        # instead of one whole-store RMW per retrieval call (measured: ~630
        # versions/day of a 3.27 MB store, 569 of them same-size counter
        # edits). The drain folds into these same records, so no reader
        # changes; see _experience_stats_spool's docstring. Ids whose spool
        # append fails take the legacy RMW below, narrowed to just those ids
        # so the spooled majority is never double-counted.
        unspooled_ids = set(selected_ids)
        try:
            import _experience_stats_spool as _es
            unspooled_ids = {rid for rid in selected_ids
                             if not _es.record(EXP_PATH, rid, "retrieval_count")}
            flushed = _es.flush(EXP_PATH)
            if flushed.get("status") == "no_claim":
                TELEMETRY_SKIPS.append({
                    "store": "experience",
                    "path": str(EXP_PATH),
                    "reason": "no_claim",
                    "detail": "spooled increments dropped at flush "
                              "(g-358-216)",
                    "increments_dropped": flushed.get("dropped", 0),
                })
        except Exception as _exc:  # noqa: BLE001 — telemetry never fails a read
            print("WARN: experience counter spool unavailable (%s: %s); "
                  "falling back to the legacy bump"
                  % (type(_exc).__name__, _exc), file=sys.stderr)

        def _should_bump(rec):
            return rec.get("id") in unspooled_ids

        # `selected` was computed from the unlocked snapshot; the locked write
        # re-reads, bumps the same IDs (when still present), and persists.
        # We discard the locked-read return value because `selected` is the
        # caller's contract — keeping it stable preserves the existing
        # "top-N most-proven" semantic the LLM relies on.
        #
        # : this bump is the ONE utilization write that lands inside
        # an AGENT DIR, and on a box that does not hold that agent's runner
        # claim it is structurally un-landable — so before this guard it took
        # the whole retrieval down with it (measured 2026-09-03:
        # `retrieve.sh --goal` rc=1 after ~18s, while the identical query
        # without --goal returned a byte-identical payload rc=0). Experience is
        # the unique case: `kind=None` here means the legacy full-store RMW
        # (see _locked_bump_jsonl's docstring), and unlike reasoning-bank /
        # guardrails — whose  sidecars live in world/ — and unlike
        # pattern-signatures, whose store is also in world/, EXP_PATH is under
        # agents/<agent>/. A telemetry counter must never fail the read that
        # produced it.
        #
        # NOT a bare `except Exception` and NOT a silent pass: the type is
        # asked of the backend (empty tuple off own-cloud, so this is a no-op
        # there), every other error still propagates, and the skip is RECORDED
        # in TELEMETRY_SKIPS so "telemetry skipped" stays distinguishable from
        # "retrieval never happened" — the distinction aspirations-learning-gate
        # Phase 9.5b audits on. A silent fail-open would make that audit vacuous
        # on every non-claim box, which is the failure this goal forbids.
        try:
            if unspooled_ids:
                _locked_bump_jsonl(
                    EXP_PATH,
                    _should_bump,
                    counter_path=("retrieval_stats", "retrieval_count"),
                    timestamp_path=("retrieval_stats", "last_retrieved"),
                )
        except _no_claim_error_types() as _exc:
            TELEMETRY_SKIPS.append({
                "store": "experience",
                "path": str(EXP_PATH),
                "reason": "no_claim",
                "detail": str(_exc)[:300],
                "records_not_bumped": len(unspooled_ids),
            })
            print("WARN: experience utilization bump skipped (no_claim): this "
                  "box does not hold the claim for %s. The RETRIEVAL SUCCEEDED "
                  "and is being returned; only the counter write was skipped "
                  "(g-115-8750)." % EXP_PATH, file=sys.stderr)

    return selected

def load_experiential_index(categories):
    """Load experiential index entries for categories."""
    if not EI_PATH:
        return {}
    ei = read_yaml(EI_PATH)
    if not ei:
        return {}

    by_cat = ei.get("by_category", {})
    merged = {}

    for cat in categories:
        cat_lower = cat.lower()
        # Try exact match first, then substring
        if cat_lower in by_cat:
            merged.update(by_cat[cat_lower])
            continue
        for key, val in by_cat.items():
            if cat_lower in key.lower() or key.lower() in cat_lower:
                merged.update(val)
                break

    return merged

# ---------------------------------------------------------------------------
# Utility-weighted retrieval ranking (Phase 1.5 of cognitive-core curation plan).
# Reweights match scores by each node's utility_ratio so proven-helpful nodes
# outrank zero-utility ones at retrieval time. New nodes (retrieval_count below
# a neutral threshold) keep weight 1.0 — can't punish what hasn't had a chance.
# Bad nodes drop out of top-K → retrieval_count stops climbing → existing
# `retrieval_count == 0 for N sessions` RETIRE rule fires naturally. Self-healing.
# ---------------------------------------------------------------------------

_TREE_CONFIG_PATH = CONFIG_DIR / "tree.yaml"

_DEFAULT_RETRIEVAL_CFG = {
    "utility_weight_min": 0.5,
    "utility_weight_max": 1.5,
    "utility_weight_neutral_below_retrievals": 5,
    # Cosine slot reservation (). The semantic cosine bonus is ADDITIVE
    # (at most COSINE_BONUS_WEIGHT=2.0 of a ~4.5-5.4 base, ~25%) while
    # utility_weight and the MMR path-similarity penalty act on the WHOLE base,
    # so a node can hold the highest cosine of any node for a query and still
    # never be returned. Measured 2026-07-26 on the 12-query tree-embed harness:
    # `server-lifecycle` scored cosine 0.5653 — the top cosine for its query —
    # and was dropped, while 27 SUB-FLOOR nodes were returned (base 4.481 ->
    # utility_weight 0.705 -> pre-MMR rank 21 of 61 -> MMR dropped it as
    # path-redundant with higher-ranked sibling server/session nodes).
    # Reserving the top-N floor-clearing nodes by cosine guarantees the
    # strongest semantic matches survive, without touching how the other
    # (limit - N) slots are ranked. 0 disables (byte-identical to pre-).
    # Only active on the real-embedding path; the TF-IDF fallback is untouched.
    "cosine_reserved_slots": 3,
    # Exact-key slot reservation (). The strongest lexical channel
    # had no guaranteed slot: a utility_weight penalty (times_noise) or a
    # higher real cosine on a semantic neighbour could push an exact-key match
    # below the MMR cutoff, so a node queried by its own key missed the page
    # — worst between a write and the next index build, when the unindexed
    # floor is the node's only edge. Reserves the top-N exact_key-channel
    # nodes (natural position, not promoted). Channel-based, so BOTH the
    # TF-IDF and the real-embedding paths are protected. 0 disables
    # (byte-identical to pre-). Mirrors tree.yaml.
    "exact_key_reserved_slots": 2,
    # Embedding-cosine bonus weight on the real-embedding path (2026-09-03).
    # Derivation + the measured sweep: _score_weight_limit. Mirrors tree.yaml.
    "embedding_cosine_bonus_weight": 12.0,
    # Supplementary-store relevance floor (). The supplementary lane's
    # analogue of cosine_reserved_slots above, using the token-overlap count the
    # admission predicate already computes instead of a cosine — so it needs no
    # embedding index and ships DEFAULT ON. Reserve the top-N cap slots for the
    # strongest QUERY-TOKEN matches that the utility cut would drop; the other
    # (cap - N) slots keep the pure utility order. 0 disables (byte-identical to
    # pre-). See _relevance_floor for the measurements.
    "relevance_reserved_slots": 3,
    # Minimum distinct length->=5 query-token overlap for a floor slot. Clamped
    # in-code to strictly above _TEXT_FALLBACK_MIN_OVERLAP (2) — at the
    # admission threshold the floor would fire on bare-minimum accidental
    # matches, which are 370 of 431 candidates on the live corpus.
    "relevance_floor_min_overlap": 3,
    # Poignancy blend (, BRD Gap 1a). DEFAULT OFF — mirrors
    # core/config/tree.yaml retrieval:. When false, _poignancy_weight() returns
    # 1.0 for every record and ranking is identical to pre-.
    "poignancy_blend_enabled": False,
    "poignancy_weight_min": 1.0,
    "poignancy_weight_max": 1.5,
    # Poignancy assumed for a null/unparseable rating (). In RAW
    # poignancy units (1-10) so it feeds the same linear map as a real rating —
    # mirroring utility_weight_center, which is likewise expressed in the input's
    # own units. DEFAULT 1.0 IS DELIBERATELY THE PRE-FIX BEHAVIOUR, not the
    # measured corpus mean: an absent key must degrade to today (factor == min)
    # rather than to a value this file cannot verify against the live corpus. The
    # measured value ships in core/config/tree.yaml, where the re-derivation
    # instruction lives next to it.
    "poignancy_weight_center": 1.0,
    # PPR blend (, BRD Gap 1b+1c; HippoRAG 2405.14831). DEFAULT OFF —
    # mirrors the poignancy blend above. When false, _ppr_weight() returns 1.0
    # for every node AND _score_weight_limit skips the PPR pass entirely, so
    # ranking is byte-identical to pre-. When true, seeds Personalized
    # PageRank from the top-N baseline (token-overlap) matches over the Mind
    # knowledge-graph and applies a boost-only graph-proximity factor, surfacing
    # multi-hop-relevant records a pure-lexical match misses.
    "ppr_blend_enabled": False,
    "ppr_weight_min": 1.0,
    "ppr_weight_max": 1.5,
    # Normalized PPR score assumed for a candidate absent from the knowledge
    # graph (). Same defect shape as poignancy_weight_center, but NO
    # measured value ships: a PPR score is normalized per-query, so its mean is
    # not a static corpus property the way poignancy's is. 0.0 reproduces the
    # pre-fix factor (== ppr_weight_min) exactly. See _ppr_weight's docstring for
    # why the per-query median is the likely right answer if the blend is enabled.
    "ppr_weight_center": 0.0,
    "ppr_seed_top_n": 5,
    # Embedding-cosine hybrid for the supplementary stores ( part b2;
    # index built by embedding-index-build.py, queried via _embedding_retrieval).
    # DEFAULT OFF — mirrors the two blends above: when false, _embedding_blend
    # returns its input unchanged and ranking is byte-identical to pre-b2.
    "embedding_blend_enabled": False,
    "embedding_min_cosine": 0.35,
    # : universal-RB cap slots reassigned from utilization order to
    # query-cosine order when the blend is ON. 0 disables the split even
    # with the blend enabled; clamped to [0, UNIVERSAL_RB_CAP].
    "universal_relevance_slots": 2,
    # : builder-side model choice (embedding-index-build.py). Query
    # side follows the built index's meta.json, never this key.
    "embedding_model_name": "all-MiniLM-L6-v2",
    # : tree-lane embedding channel (semantic eligibility in
    # load_tree_nodes + embedding cosine replacing the TF-IDF bonus in
    # _score_weight_limit). Separate flag from the supplementary blend so
    # each lane enables on its own A/B evidence.
    "embedding_tree_channel_enabled": False,
    # : framework-lane embedding channel (semantic eligibility in
    # load_framework_rules over .claude/rules + core/config/conventions +
    # world/conventions). Its OWN flag for the same reason the tree lane has
    # one — each lane enables on its own A/B evidence.
    "embedding_framework_channel_enabled": False,
}

_RETRIEVAL_CFG_CACHE = None

def _load_retrieval_config():
    """Read retrieval: section of tree.yaml once per process."""
    global _RETRIEVAL_CFG_CACHE
    if _RETRIEVAL_CFG_CACHE is not None:
        return _RETRIEVAL_CFG_CACHE
    merged = dict(_DEFAULT_RETRIEVAL_CFG)
    try:
        import yaml as _yaml
        with open(_TREE_CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = _yaml.safe_load(f) or {}
        merged.update(cfg.get("retrieval", {}) or {})
    except Exception:
        pass
    _RETRIEVAL_CFG_CACHE = merged
    return merged


_MODEL_DRIFT_WARNED = False


def _embedding_model_drift():
    """(index_model, configured_model) when this box's persisted index was built
    with a model OTHER than tree.yaml retrieval: embedding_model_name; None when
    they agree or when either side is unknown (no index on the box, no config
    key, any read error).

    WHY THIS EXISTS (2026-09-03). The cosine floors in tree.yaml
    (embedding_min_cosine, embedding_tree_min_cosine) are absolute numbers
    CALIBRATED ON the configured model's cosine distribution — the g-306-92
    measurement that set the tree floor at 0.32 ranked its target case at
    0.3330 and warned in its own comment: "if the embedding model or index is
    rebuilt, re-measure rather than assuming it still clears." Nothing enforced
    that. A per-box index built with a retrieval-tuned model whose cosine
    floor for UNRELATED text sits at 0.28-0.35 admitted 98.9-100% of the tree
    for every query (measured with "how to bake sourdough bread" and a
    Kubernetes TLS query: same top-3 both times), so the tree lane's ranking
    collapsed onto its query-independent static bonuses — depth, confidence,
    capability, recency, utility — and the same three nodes topped every
    retrieval on the box. The raw cosine channel was healthy throughout
    (those nodes ranked 9,777th and 12,343rd of 16,883 by cosine); the damage
    was entirely the mismatch between a calibration and the model it was
    applied to. The query side already loads the index's OWN model, so
    index-vs-query can never disagree (g-306-82); this closes the other pair,
    index-vs-CALIBRATION, the way the g-306-92 comment asked for by hand.

    The model name comes from the index cache _embedding_retrieval already
    keeps (mtime-invalidated, one load per process), so this is a stat plus
    a string compare on the hot path — it never loads an encoder.
    """
    try:
        cfg = _load_retrieval_config()
        configured = str(cfg.get("embedding_model_name") or "").strip()
        if not configured:
            return None
        from _embedding_retrieval import _load_index, _resolve_index_dir
        _emb, _ids, index_model = _load_index(_resolve_index_dir(None))
        index_model = str(index_model or "").strip()
        if not index_model or index_model == configured:
            return None
        return (index_model, configured)
    except Exception:
        return None


def _freeze_on_model_drift():
    """True when every embedding lane must serve the token baseline because the
    per-box index model drifted from the configured (calibrated) model.
    Warns ONCE per process — retrieval is a hot path (same posture as
    _embedding_retrieval._degrade). Frozen is the honest state: the token
    baseline is what these lanes served before the embedding channels existed
    and what an unprovisioned box serves today, whereas a drifted index served
    a confidently WRONG ranking. Self-heal: embedding-index-build.py --update
    rebuilds the index with the configured model (2026-09-03)."""
    drift = _embedding_model_drift()
    if drift is None:
        return False
    global _MODEL_DRIFT_WARNED
    if not _MODEL_DRIFT_WARNED:
        _MODEL_DRIFT_WARNED = True
        print("[retrieve] embedding lanes FROZEN to the token baseline: this "
              "box's index was built with %r but tree.yaml retrieval: "
              "embedding_model_name is %r, and the cosine floors are calibrated "
              "on the configured model (a drifted index admitted ~100%% of the "
              "tree per query and ranked on static bonuses, 2026-09-03). "
              "Self-heal: py -3 core/scripts/embedding-index-build.py --update"
              % drift, file=sys.stderr)
    return True


def embedding_channel_status():
    """One-line per-request health of the semantic (embedding) channel.

    The two embedding flags are fleet-shared but the index is PER-BOX, so a
    box can serve token-only retrieval for weeks with nothing saying so
    (a fleet box measured 2026-08-21: 5/7 known-target paraphrase queries missed
    with both flags ON and no index — the g-115-3581 silent-DEAD class).
    Cheap probes only — flag read + index-file stat; the model is never
    loaded here (a degraded sentence-transformers box pays ~28s per load,
    g-115-3577). Deep capability probing stays in embedding-index-build.py
    --stats (channel=alive|DEAD).

    The verdict describes the SERVING PROCESS, not just the box (g-306-574).
    Flags on plus an index file on disk read 'alive' while a daemon that started
    before the encoder stack was installed served every query token-only, and
    only a restart changed that (measured on a chat-only box, 2026-09-30). Two
    more probes close it, neither of which loads the model: an import-spec check
    of what THIS process can import right now, and the last scoring outcome this
    process recorded (_embedding_retrieval.last_degradation). The daemon
    evaluates the status after the request's own scoring calls, so the second
    probe reads that request's outcome.
    """
    cfg = _load_retrieval_config()
    if not (cfg.get("embedding_blend_enabled")
            or cfg.get("embedding_tree_channel_enabled")):
        return "off"
    try:
        from _embedding_retrieval import index_available, last_degradation
        import _vendor_path
        if not index_available():
            return ("DEAD: flags ON but no per-box index -- token-only on "
                    "this box (build: embedding-index-build.py --build)")
    except Exception as exc:  # same structural degradation contract as the blend
        return "DEAD: _embedding_retrieval unavailable (%s)" % exc
    # BEFORE the drift read: that read loads the index (numpy) inside a
    # swallow-all, so for a process that cannot import numpy it answers "no
    # drift" and the verdict falls through to alive.
    missing = _vendor_path.stack_absent_reason()
    if missing:
        return ("DEAD: index present but this process cannot import the encoder "
                "stack (%s) -- token-only until it can (provision: py -3 -m pip "
                "install --target ~/.ayoai-vendor/py fastembed; no restart "
                "needed)" % missing)
    drift = _embedding_model_drift()
    if drift:
        # Not "alive": the lanes are deliberately FROZEN (see
        # _freeze_on_model_drift) — reporting alive here would reproduce the
        # silence that let a drifted index serve a wrong ranking unreported.
        return ("DRIFT: per-box index model %r != configured %r -- embedding "
                "lanes FROZEN to the token baseline (cosine floors are "
                "calibrated on the configured model); self-heal: "
                "embedding-index-build.py --update" % drift)
    last = last_degradation()
    # An empty query is a no-op, not a degraded box (cosine_scores records it
    # but does not warn on it), so it is not evidence either way.
    if last and last.get("reason") != "empty-query":
        return ("DEAD: the last scoring attempt in this process degraded to "
                "token-overlap (%s: %s)" % (last.get("reason"),
                                            last.get("detail") or "no detail"))
    return "alive"

def _utility_weight(node, cfg=None):
    """Clamp(`1.0 + (utility_ratio - center)`, min, max); neutral 1.0 for underretrieved nodes.

    CENTERED on the corpus mean utility_ratio (g-306-95), not on a bare 0.5. The
    old `0.5 + utility_ratio` inverted this function's own stated intent: measured
    over 1254 live nodes, utility_ratio averages ~0.206 among the 1180 nodes that
    reach this path, so the average PROVEN node scored 0.706 while every unmeasured
    node returned the neutral 1.0 — a ~41% ranking edge for having no track record,
    stepped off a cliff at retrieval_count 5 rather than ramped.

    Centering fixes the semantics rather than the symptom: an average node now lands
    ON the neutral 1.0, so the two early-return 1.0s below stop meaning "best
    possible" and start meaning "unmeasured, assume average" — which is what they
    were always intended to mean. The slope is unchanged (1:1 in utility_ratio);
    this is purely a shift of the neutral point, so relative ordering among measured
    nodes is identical and only measured-vs-unmeasured ordering changes.

    `utility_weight_center` is a measured constant, not a tuning knob — see
    core/config/tree.yaml for the derivation and when to re-derive it. It defaults
    to 0.0 here, which reproduces a 1.0-centered (uncentered) weight rather than
    silently restoring the old inverted 0.5 base, so a missing key degrades to
    "no centering" instead of to the bug.
    """
    cfg = cfg or _load_retrieval_config()
    rc = safe_num(node.get("retrieval_count", 0) or 0, 0.0,
                  rid=node.get("key", ""), field="retrieval_count")
    if rc < cfg["utility_weight_neutral_below_retrievals"]:
        return 1.0
    # Path-c no-feedback-signal exemption (origin/design , guard-393).
    # A node with zero feedback of ANY kind is UNMEASURED, not unhelpful:
    # times_inferred_helpful is starved (no realistic auto-increment path) while
    # times_noise auto-accrues, so without this guard _utility_weight penalizes the
    # absent positive signal as negative (utility_ratio -> 0, w -> 0.5 floor). Extends
    # the "can't punish what hasn't had a chance" principle (the rc check above) from
    # retrieval-count to feedback-signal. Any times_noise keeps the penalty (real
    # negative signal); self-correcting -- junk accrues noise -> re-penalized,
    # valuable-but-uncited stays neutral -> fair chance to be retrieved + attested.
    if (node.get("times_helpful", 0) or 0) == 0 \
       and (node.get("times_inferred_helpful", 0) or 0) == 0 \
       and (node.get("times_noise", 0) or 0) == 0:
        return 1.0
    ur = safe_num(node.get("utility_ratio", 0) or 0, 0.0,
                  rid=node.get("key", ""), field="utility_ratio")
    center = float(cfg.get("utility_weight_center", 0.0) or 0.0)
    w = 1.0 + (ur - center)
    lo = float(cfg["utility_weight_min"])
    hi = float(cfg["utility_weight_max"])
    if w < lo:
        return lo
    if w > hi:
        return hi
    return w

def _poignancy_weight(record, cfg=None):
    """Map a record's poignancy (1-10) to a multiplicative score factor.

    Boost-only, null-safe, flag-gated (g-306-08, BRD Gap 1a; Generative Agents
    2304.03442). Returns 1.0 — a no-op factor — when the blend flag is off OR
    the record carries no poignancy. When enabled and poignancy is set, maps
    poignancy linearly from [1, 10] onto [poignancy_weight_min,
    poignancy_weight_max]. With the default min of 1.0 the factor is always
    >= 1.0, so the blend can only PROMOTE high-poignancy records — it never
    demotes anything below its current effective score, which is what makes the
    "no known-good knowledge hidden" A/B criterion hold by construction.

    `record` is any dict carrying an optional top-level `poignancy` field
    (a tree-node `_tree.yaml` entry OR a reasoning-bank record). Missing, None,
    or unparseable poignancy is treated as `poignancy_weight_center` — the
    corpus-mean rating — so legacy records are null-safe with no backfill.

    NULL IS CENTERED, NOT FLOORED (g-115-6387, 2026-08-16). This function used to
    `return 1.0` for a null rating and call that "neutral". 1.0 is
    poignancy_weight_min — the BOTTOM of the output range, not its middle — so an
    unrated record was ranked as if it were the least significant thing in the
    corpus, and could never be promoted at any k. It is the g-306-95 defect (see
    _utility_weight, whose docstring explains the same centering) mirrored into
    the sibling factor: unmeasured must read "assume average", and this read
    "assume worst". Measured on a fleet box before the fix, over 7604 active rb records
    (74.1% rated): an unrated record entered the top-k zero times at k=20/50/100/
    200, while 100%/82%/78%/71% of ALL demotions were unrated records against a
    25.9% corpus rate.

    The fix substitutes the null INPUT and leaves the rated mapping alone, so:
    (a) a real rating produces the identical factor it did before, and (b) every
    factor stays within [lo, hi] and therefore >= lo, preserving the boost-only
    property the A/B harness's displacement bound depends on. The clamp runs
    AFTER the substitution, so even a mis-configured out-of-range center cannot
    push the factor outside [lo, hi].

    The default center is 1.0 — the pre-fix behaviour — so an absent config key
    degrades to today rather than to an unverified value. The measured constant
    ships in core/config/tree.yaml alongside its re-derivation instruction.
    """
    cfg = cfg or _load_retrieval_config()
    if not cfg.get("poignancy_blend_enabled", False):
        return 1.0
    lo = float(cfg.get("poignancy_weight_min", 1.0))
    hi = float(cfg.get("poignancy_weight_max", 1.5))
    center = float(cfg.get("poignancy_weight_center", 1.0) or 1.0)
    p = record.get("poignancy")
    if p is None:
        p = center
    else:
        try:
            p = float(p)
        except (TypeError, ValueError):
            p = center
    if p < 1.0:
        p = 1.0
    elif p > 10.0:
        p = 10.0
    # p=1 -> lo, p=10 -> hi (linear interpolation).
    return lo + (p - 1.0) / 9.0 * (hi - lo)

_PPR_MODULE_CACHE = None

def _load_ppr_module():
    """importlib-load the hyphen-named knowledge-graph-ppr.py once per process.

    Returns the module, or None if it cannot be loaded (fail-open: a missing or
    broken PPR module just removes the blend, it never breaks retrieval). The
    False sentinel records a prior failed attempt so we do not re-pay the import
    cost on every call when the module is genuinely absent.
    """
    global _PPR_MODULE_CACHE
    if _PPR_MODULE_CACHE is not None:
        return _PPR_MODULE_CACHE or None
    try:
        import importlib.util
        ppr_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "knowledge-graph-ppr.py")
        spec = importlib.util.spec_from_file_location("knowledge_graph_ppr",
                                                      ppr_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _PPR_MODULE_CACHE = mod
        return mod
    except Exception:
        _PPR_MODULE_CACHE = False  # tried + failed; do not retry this process
        return None

def _compute_ppr_scores(seed_keys, cfg=None):
    """Seed Personalized PageRank from graph-node keys; return {graph_key: norm}.

    `norm` is the PPR score divided by the maximum in the ranking, so it lies in
    [0, 1] and is directly consumable by _ppr_weight. Returns {} (-> _ppr_weight
    no-ops to 1.0 everywhere) when the blend flag is off, there are no seeds, the
    PPR module/graph is unavailable, or the ranking is empty. Fail-open at every
    layer: a PPR failure never breaks retrieval — it removes the boost and leaves
    the baseline ranking unchanged (g-306-44).
    """
    cfg = cfg or _load_retrieval_config()
    if not cfg.get("ppr_blend_enabled", False) or not seed_keys:
        return {}
    mod = _load_ppr_module()
    if mod is None:
        return {}
    try:
        ranked, _meta = mod.compute(list(seed_keys), exclude_pseudo=False)
    except Exception:
        return {}
    if not ranked:
        return {}
    max_score = ranked[0][1] or 0.0
    if max_score <= 0:
        return {}
    return {node: (score / max_score) for node, score in ranked}

def _ppr_weight(graph_key, ppr_scores, cfg=None):
    """Map a node's normalized PPR score to a multiplicative boost factor.

    Boost-only, null-safe, flag-gated (g-306-44, BRD Gap 1b+1c; HippoRAG
    2405.14831). Mirrors _poignancy_weight: returns 1.0 (no-op) when the blend
    flag is off, when ppr_scores is empty, or when this node is absent from the
    PPR ranking. When enabled, maps the node's normalized PPR score (in [0, 1])
    linearly onto [ppr_weight_min, ppr_weight_max]. With the default min of 1.0
    the factor is always >= 1.0, so the blend can only PROMOTE graph-proximate
    records -- never demotes -- preserving the no-regression A/B criterion by
    construction (the same property the poignancy blend relies on).

    NULL CENTERING (g-115-6387, 2026-08-16) -- SHAPE FIXED, VALUE DELIBERATELY
    LEFT AT THE PRE-FIX DEFAULT. This function inherited _poignancy_weight's
    "null -> 1.0" and therefore its defect: 1.0 is ppr_weight_min, the FLOOR, so
    an unscored candidate was ranked as if the graph held the WORST possible
    opinion of it rather than none at all.

    That the null really is "unmeasured" was verified, not assumed from the code
    shape: personalized_pagerank() initializes its rank vector over every node in
    the adjacency and returns a distribution over all of them, so a merely
    graph-DISTANT node gets a small NONZERO score. A None therefore means the
    candidate is absent from the knowledge graph altogether -- never built, or a
    key-resolution miss in _resolve_ppr_key (the rb-245 key-format class) -- which
    is exactly the unmeasured case.

    BUT THE POIGNANCY REMEDY DOES NOT TRANSFER, and this is why no measured value
    ships here. Poignancy's center is a static corpus property (one mean over all
    rated records, re-derivable on a cadence). A PPR score is normalized by THAT
    QUERY's maximum in _compute_ppr_scores, so its distribution is per-query and
    no static constant can be its mean. The likely correct fix is a per-query
    statistic -- the median of ppr_scores.values(), which is already in hand at
    this call -- but that is an unmeasured design choice for a blend that is
    DEFAULT OFF, so it is not made here. The seam exists; the value stays 0.0,
    which reproduces the pre-fix factor (lo) exactly and changes nothing today.
    """
    cfg = cfg or _load_retrieval_config()
    if not cfg.get("ppr_blend_enabled", False):
        return 1.0
    if not ppr_scores:
        return 1.0
    lo = float(cfg.get("ppr_weight_min", 1.0))
    hi = float(cfg.get("ppr_weight_max", 1.5))
    center = float(cfg.get("ppr_weight_center", 0.0) or 0.0)
    score = ppr_scores.get(graph_key)
    if score is None:
        score = center
    score = min(1.0, max(0.0, float(score)))
    return lo + score * (hi - lo)

def _graph_node_key_candidates(key, node):
    """Knowledge-graph node ids ("node:<...>") a retrieval candidate may map to.

    knowledge-graph-build.py keys a tree node by its front-matter `key` when
    present, else by the tree-root-relative POSIX path (no .md suffix).
    retrieve.load_tree_nodes keys the SAME node by BASENAME, so the naive
    "node:"+key the PPR blend first shipped with matched ZERO graph nodes on real
    data -- the blend was silently inert until g-306-45's multi-hop validation
    found it (graph stores node:execution/.../framework-patterns; the blend seeded
    node:framework-patterns). Recover the build's path form from the candidate's
    `file` field and return it FIRST, then the basename form as a fallback (covers
    synthetic test nodes that carry no `file`, and the minority of nodes the build
    keyed by an explicit front-matter `key`). The caller picks whichever form is
    actually present in the graph/PPR ranking.
    """
    out = []
    f = str((node or {}).get("file") or "").replace("\\", "/")
    marker = "/knowledge/tree/"
    i = f.find(marker)
    if i >= 0:
        rel = f[i + len(marker):]
        if rel.endswith(".md"):
            rel = rel[:-3]
        if rel:
            out.append("node:" + rel)
    bk = "node:" + key
    if bk not in out:
        out.append(bk)
    return out

def _resolve_ppr_key(key, node, ppr_scores):
    """Pick this candidate's graph-node id that is present in the PPR ranking,
    preferring the path-derived form (g-306-45). Falls back to the first
    candidate when none is in the ranking (the weight then no-ops to 1.0)."""
    cands = _graph_node_key_candidates(key, node)
    for cand in cands:
        if cand in ppr_scores:
            return cand
    return cands[0]

def _score_weight_limit(matched, channels, limit,
                        query_text="", all_nodes=None, emb_scores=None):
    """Score each matched node, apply utility weighting, sort, limit.
    Replaces tree_match._score_and_limit for full retrieval; the shared
    helper stays unchanged for lightweight lookups (/tree find, etc.).

    When `query_text` and `all_nodes` are both provided, augments each base
    score with a TF-IDF cosine-similarity bonus computed against the full
    corpus. The cosine signal helps specific multi-token matches outrank
    generic-token parents (the audit-driven NOISY-leaf fix). Cosine bonus
    is added to `base` before the utility weight multiplies, so a noisy
    node's low utility_weight still drags down its effective score.

    g-306-83: when `emb_scores` (basename-keyed embedding cosines from
    _tree_embedding_scores) is non-empty, it REPLACES the TF-IDF bonus —
    same COSINE_BONUS_WEIGHT, real semantic cosine instead of token IDF,
    and the tree_idf index build is skipped entirely. Nodes absent from
    the embedding index are scored AT the tree cosine floor (see the
    imputation note below). Empty/None emb_scores → the TF-IDF path,
    byte-identical to pre-g-306-83.
    """
    cfg = _load_retrieval_config()

    use_emb = bool(emb_scores)
    idf_index = None
    q_vm = None
    if query_text and all_nodes and not use_emb:
        from tree_idf import build_index, query_vector
        idf_index = build_index(all_nodes)
        q_vm = query_vector(query_text, idf_index["idf"])

    if idf_index is not None:
        from tree_idf import cosine

    # EMBEDDING-COSINE WEIGHT (2026-09-03). COSINE_BONUS_WEIGHT (2.0) was tuned
    # for the TF-IDF fallback, where a good match scores 0.5-1.0. Real embedding
    # cosines live in a far narrower band — relevant 0.50-0.65 over a 0.32
    # floor — so at 2.0 the whole query-dependent term spanned ~0.6 points while
    # the query-INDEPENDENT terms (depth 0.3-1.5, confidence 0-0.9, capability
    # 0-0.5, recency 0-0.5, channel base) swing more than a point between two
    # candidates. Measured on the 12 hand-labeled queries in
    # world/scripts/tree-embed-ab-harness.py, FULL path, shallow window, live
    # 1,568-node tree, strongest-channel-wins already in: the expected node
    # carried the higher cosine in EVERY ranked case and still lost on statics.
    #   W=2   hit@1=0 hit@3=0 hit@5=3 MRR=0.123   (this line before the change)
    #   W=4   hit@1=0 hit@3=5 hit@5=6 MRR=0.252
    #   W=8   hit@1=4 hit@3=7 hit@5=9 MRR=0.505
    #   W=12  hit@1=5 hit@3=8 hit@5=9 MRR=0.570
    #   W=20  hit@1=6 hit@3=8 hit@5=9 MRR=0.612   (diminishing; 2 of 12 sit
    #                                              below the admission floor and
    #                                              no weight can reach them)
    # Utility weighting STAYS: with it MRR is higher at every W>=4 (0.570 vs
    # 0.490 at 12). MMR on/off was identical at every W. The weight is a config
    # key (tree.yaml retrieval: embedding_cosine_bonus_weight) so it can be
    # re-derived with the harness; an ABSENT or malformed key degrades to the
    # TF-IDF weight — this line's pre-change behaviour — never to an unverified
    # value. The TF-IDF fallback below keeps COSINE_BONUS_WEIGHT untouched.
    try:
        _emb_w = float(cfg.get("embedding_cosine_bonus_weight",
                               COSINE_BONUS_WEIGHT))
    except (TypeError, ValueError):
        _emb_w = COSINE_BONUS_WEIGHT
    # UNINDEXED-NODE IMPUTATION (, 2026-09-29). emb_scores holds a real
    # cosine for EVERY indexed node (see _tree_embedding_scores), so a missing
    # key means only one thing: the node was written after the last index
    # build. Scoring it 0 put it structurally below every indexed rival — at
    # W=12 an indexed node at the 0.32 floor already carries +3.8 — so a fresh
    # node could not surface even by its own exact key until the next rebuild
    # (guard-7002). It is scored AT the floor instead: "barely relevant", the
    # neutral value for an unknown cosine — above indexed nodes the query does
    # not reach, below every real semantic hit. It does NOT make the node
    # eligible for the cosine slot reservation below, which still reads real
    # scores only. Measured on a frozen snapshot: nodes the index had not seen
    # reached the page by their own key 3/7 (top 5: 0/7) before, 6/7 (6/7)
    # after; with every target node masked from the index, by-key reach went
    # 12.5% -> 65.5%, and no indexed node's by-key or by-summary query lost.
    _unindexed_cos = 0.0
    if use_emb:
        try:
            _unindexed_cos = float(cfg.get("embedding_tree_min_cosine",
                                           cfg.get("embedding_min_cosine", 0.35)))
        except (TypeError, ValueError):
            _unindexed_cos = 0.0
    scored = []
    for key, node in matched:
        channel = channels.get(key, "parent")
        base = _compute_match_score(key, node, channel)
        if use_emb:
            base += _emb_w * float(emb_scores.get(key, _unindexed_cos))
        elif idf_index is not None:
            d_vm = idf_index["vectors"].get(key, ({}, 0.0))
            base += COSINE_BONUS_WEIGHT * cosine(q_vm, d_vm)
        w = _utility_weight(node, cfg)
        # Poignancy blend (): third multiplicative factor, 1.0 (no-op)
        # when the blend flag is off or the node carries no poignancy.
        p = _poignancy_weight(node, cfg)
        effective = base * w * p
        scored.append((key, node, effective, channel, base, w))
    scored.sort(key=lambda x: -x[2])

    # PPR blend (): seed Personalized PageRank from the top-N baseline
    # (token-overlap) matches and apply a boost-only graph-proximity factor, so
    # records reachable in 1-2 hops from the recognized query entities surface
    # above lexically-unrelated ones (HippoRAG 2405.14831). Skipped entirely when
    # the flag is off -> ranking byte-identical to baseline (zero-cost no-op).
    # Tree-node graph keys are "node:<key>" in the knowledge-graph build namespace.
    if cfg.get("ppr_blend_enabled", False) and scored:
        top_n = int(cfg.get("ppr_seed_top_n", 5) or 5)
        # Seed from the top-N baseline matches, mapping each to its knowledge-graph
        # node id (path-derived via _graph_node_key_candidates) rather than the
        # naive "node:"+basename, which matched NOTHING in the graph -- the blend
        # was inert on real data until  (graph keys are node:<relpath>).
        seed_keys = []
        for entry in scored[:top_n]:
            seed_keys.extend(_graph_node_key_candidates(entry[0], entry[1]))
        ppr_scores = _compute_ppr_scores(seed_keys, cfg)
        if ppr_scores:
            rescored = [
                (key, node,
                 eff * _ppr_weight(_resolve_ppr_key(key, node, ppr_scores),
                                   ppr_scores, cfg),
                 channel, base, w)
                for (key, node, eff, channel, base, w) in scored
            ]
            rescored.sort(key=lambda x: -x[2])
            scored = rescored

    if all_nodes and len(scored) > limit:
        # EXACT-KEY SLOT RESERVATION (). exact_key is the
        # strongest LEXICAL channel (CHANNEL_SCORES 4.0) — the query IS the
        # node's key — yet it had no guaranteed slot: its base lead over a
        # semantic neighbour is a fraction of a point (measured 2026-09-29:
        # eff 8.04 vs 8.2 for a word-adjacent neighbour), so a utility_weight
        # penalty from times_noise or a high real cosine on the neighbour
        # flips the sort, and _mmr_rerank then drops the key as redundant.
        # The window is widest between a node's write and the next index
        # build (the unindexed-floor imputation gives the key its only edge),
        # which is exactly when the operator is querying for what they just
        # wrote ( outcome 3). Same shape as the cosine reservation
        # below: reserved nodes are GUARANTEED a slot but NOT promoted — they
        # land in their natural effective-score position. Channel-based, so
        # it protects both the TF-IDF and the real-embedding paths.
        reserved = []
        n_exact = int(cfg.get("exact_key_reserved_slots", 0) or 0)
        if n_exact > 0 and limit > 1:
            exact = [e for e in scored if e[3] == "exact_key"]
            exact.sort(key=lambda e: -e[2])
            # Never reserve every slot — MMR must keep meaningful authority.
            reserved = exact[:min(n_exact, limit - 1)]
        # Cosine slot reservation (). Pull the top-N floor-clearing
        # nodes by SEMANTIC cosine out of the pool, fill the remaining slots
        # with the unchanged MMR pass, then re-sort the union by effective
        # score. Reserved nodes are GUARANTEED a slot but are NOT promoted —
        # they land in their natural effective-score position, so this fixes
        # exclusion without distorting the returned ORDER.
        n_reserve = int(cfg.get("cosine_reserved_slots", 0) or 0)
        if use_emb and n_reserve > 0 and limit > 1:
            floor = float(cfg.get("embedding_tree_min_cosine",
                                  cfg.get("embedding_min_cosine", 0.35)))
            exact_keys = {e[0] for e in reserved}
            eligible = [e for e in scored
                        if e[0] not in exact_keys
                        and float(emb_scores.get(e[0], 0.0)) >= floor]
            eligible.sort(key=lambda e: -float(emb_scores.get(e[0], 0.0)))
            # Exact-key reservations hold the strongest lexical claim to a
            # slot; cosine fills only the slots still unclaimed, and the
            # combined total never takes every slot.
            room = limit - 1 - len(reserved)
            if room > 0:
                reserved += eligible[:min(n_reserve, room)]
        if reserved:
            reserved_keys = {e[0] for e in reserved}
            rest = [e for e in scored if e[0] not in reserved_keys]
            filled = _mmr_rerank(rest, all_nodes, limit - len(reserved))
            merged = reserved + list(filled)
            merged.sort(key=lambda x: -x[2])
            return merged
        return _mmr_rerank(scored, all_nodes, limit)
    return scored[:limit]

# ---------------------------------------------------------------------------
# Token extraction for utilization-feedback `--infer` mode (Phase 1 curation).
# Produces a domain-agnostic set of distinctive tokens per retrieved item so
# the feedback heuristic can match against goal result_text/diary without any
# domain knowledge. Stopword set mirrors tree-dedup-check.py for consistency.
# ---------------------------------------------------------------------------

_UTIL_STOPWORDS = frozenset([
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "has", "have", "in", "is", "it", "its", "of", "on", "or", "that",
    "the", "this", "to", "was", "were", "will", "with", "but", "not",
    "been", "being", "via", "over", "into", "than", "then",
])

_MAX_DISTINCTIVE_TOKENS = 40  # cap per item to keep session file small

# Identifier-preserving tokenizer (). The previous `[a-z0-9]+` SPLIT
# on `-` and `_`, so `movement-navigation` became {movement, navigation} and no
# token could ever carry structural shape — which made rb-1729's "token SHAPE
# ([-_0-9]-bearing identifier) is the discriminator, not generic prose vocab"
# rule structurally INAPPLICABLE downstream. Keeping identifiers whole is the
# precondition for that rule to mean anything.
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
_STRUCTURAL_RE = re.compile(r"[-_0-9]")


def _is_structural_token(t):
    """rb-1729 discriminator: a [-_0-9]-bearing identifier, not prose vocab.

    `rb-1729`, `movement-navigation`, `loop_state`, `g-115-3144` qualify;
    `architecture`, `framework`, `never`, `first` do not.
    """
    return len(t) > 3 and bool(_STRUCTURAL_RE.search(t))


def _distinctive_tokens(text):
    """Extract distinctive tokens: identifiers kept whole, structural ones first.

    Two properties matter to the consumer (utilization-feedback.infer_feedback):

    1. Identifier shape survives (see `_TOKEN_RE` above).
    2. Structural tokens are ranked AHEAD of prose BEFORE the cap. The old
       version took the first 40 survivors in DOCUMENT ORDER, so the cap kept
       whatever happened to appear early — usually prose. Ranking first means
       the cap keeps the informative tokens.

    WHY (g-115-3134, measured): the old output was not distinctive at all. With
    a 31-word stopword list and no rarity test it emitted `all, must, never,
    two, first, when, they, only, same, where, even, full, like, across`, and
    the consumer needed only ONE of those to appear anywhere in a multi-KB goal
    description. Measured over 6 real manifests (485 items): mean
    helpful/population 0.922. An unrelated CAKE RECIPE scored 0.627 against the
    same manifests — 68% of every "helpful" verdict was reproducible by
    topically-unrelated text. The name `_distinctive_tokens` described an
    intent the implementation never had.
    """
    if not text:
        return []
    seen = []
    seen_set = set()
    for raw in _TOKEN_RE.findall(str(text).lower()):
        t = raw.strip("-_")
        if len(t) < 3 or t in _UTIL_STOPWORDS or t in seen_set:
            continue
        seen.append(t)
        seen_set.add(t)
    # Structural first, then prose, THEN cap — order matters (property 2).
    ordered = [t for t in seen if _is_structural_token(t)]
    ordered += [t for t in seen if not _is_structural_token(t)]
    return ordered[:_MAX_DISTINCTIVE_TOKENS]

# Metadata-only also cuts these fields, as item counts do not bound bytes ().
# Head and tail stay, as amendments are appended at the end; --full-content returns a
# field whole. A guardrail `rule` and `trigger_condition` are never cut.
LONG_FIELD_CHARS = 600
ANCHOR_CONTENT_CHARS = 200


def _clip(value, limit):
    """A str over `limit` chars cut to its head and tail; anything else as is."""
    if not isinstance(value, str) or len(value) <= limit:
        return value
    half = limit // 2
    return (f"{value[:half].rstrip()}… [+{len(value) - 2 * half} chars] …"
            f"{value[-half:].lstrip()}")


def _clip_list(value, limit):
    """A list over `limit` chars in all keeps its first and newest (last) entries,
    each cut to half; the ones between are counted. A str is cut like any other."""
    if not isinstance(value, list):
        return _clip(value, limit)
    if sum(len(str(v)) for v in value) <= limit:
        return value
    if len(value) < 3:
        return [_clip(v, limit // 2) for v in value]
    return [_clip(value[0], limit // 2), f"… {len(value) - 2} more …",
            _clip(value[-1], limit // 2)]


def _clip_anchors(value, limit):
    """Anchors keep every key, the handle to grep for; each content is cut."""
    if not isinstance(value, list):
        return _clip(value, limit)
    return [{**a, "content": _clip(a["content"], limit)}
            if isinstance(a, dict) and "content" in a else _clip(a, limit)
            for a in value]


_LONG_FIELDS = (
    ("guardrails", "action_hint", _clip, LONG_FIELD_CHARS),
    ("pattern_signatures", "expected_outcome", _clip, LONG_FIELD_CHARS),
    ("pattern_signatures", "separation_markers", _clip_list, LONG_FIELD_CHARS),
    ("experiences", "summary", _clip, LONG_FIELD_CHARS),
    ("experiences", "verbatim_anchors", _clip_anchors, ANCHOR_CONTENT_CHARS),
    ("experiences", "anchors", _clip_anchors, ANCHOR_CONTENT_CHARS),
)


def _strip_long_form(result):
    """Strip long-form body fields from supplementary stores for metadata-only mode.

    Scope: reasoning_bank + meta_lessons (`content`, `description`), pattern
    signature long `description`, and the fields in `_LONG_FIELDS` above (cut,
    not dropped). Tree nodes are NOT touched here — they never carry inline body
    content (see `load_tree_nodes` note; tree bodies are always loaded via the
    Read tool after triage).

    Preserves every discriminative field the LLM needs to decide whether to
    load deeper: title, summary (an experience's is cut), when_to_use,
    trigger_condition, category, tags, utilization counters, confidence,
    capability_level, match_channel, match_score.

    Replaces the affected ROWS with stripped COPIES; it never mutates a record
    in place. Callers wanting full bodies should pass `--full-content`.

    *** THE COPY IS LOAD-BEARING (g-115-3387, 2026-07-27). *** These rows are
    the SHARED jsonl-cache dicts -- `mind_api/src/jsonl_cache.py` `get()` warns in
    capitals that "the returned list and its dicts are the SHARED cache copy
    ... copy.deepcopy first if you need to modify". The previous in-place form
    (`r["content"] = None`) did exactly what that forbids, so a single
    metadata-only retrieval PERMANENTLY NULLED `content` on the daemon's cached
    reasoning-bank records -- for every later caller, including ones that
    explicitly passed `--full-content`, until the cache reloaded on mtime/TTL.

    Metadata-only is the DEFAULT, so in practice nearly every retrieval was
    poisoning the cache for the entries it touched. MEASURED: rb-3698 carries
    1243 chars in the store; after one default retrieval touched it, a DIFFERENT
    query with `--full-content` returned content length 0. Consumers that need
    the lesson text -- the code-review-protocol pre-apply consultation,
    encode-session dedup, /respond -- silently saw title-only entries and could
    not tell the difference from an entry that genuinely had no content.
    """
    for bucket in ("reasoning_bank", "meta_lessons"):
        rows = result.get(bucket) or []
        stripped = []
        for r in rows:
            # Keep title + when_to_use (both short, highly discriminative).
            # Drop content (multi-paragraph lesson text) + description
            # (redundant long-form when present). Copy-on-write: only rows
            # that actually carry a long-form field pay for a dict copy.
            if ("content" in r) or r.get("description"):
                r = dict(r)
                if "content" in r:
                    r["content"] = None
                if r.get("description"):
                    r["description"] = None
            stripped.append(r)
        if rows:
            result[bucket] = stripped
    sigs = result.get("pattern_signatures") or []
    if sigs:
        out = []
        for p in sigs:
            desc = p.get("description")
            if isinstance(desc, str) and len(desc) > 240:
                # Signature descriptions occasionally balloon; truncate rather
                # than null so title-less sigs retain a handle. 240 ≈ one tweet.
                p = dict(p)
                p["description"] = desc[:240].rstrip() + "…"
            out.append(p)
        result["pattern_signatures"] = out
    for bucket, field, cut, limit in _LONG_FIELDS:
        rows = result.get(bucket)
        if not rows:
            continue
        out = []
        for r in rows:
            value = r.get(field)
            short = cut(value, limit) if value else value
            if short != value:
                r = dict(r)  # copy-on-write: the cache's dicts are shared (above)
                r[field] = short
            out.append(r)
        result[bucket] = out
    return result

def _item_text_for_tokens(item, item_type):
    """Best text representation of a supplementary item for token extraction."""
    if not isinstance(item, dict):
        return ""
    if item_type == "reasoning_bank":
        return " ".join(filter(None, [
            item.get("title", ""), item.get("content", ""), item.get("description", ""),
        ]))
    if item_type == "guardrail":
        return " ".join(filter(None, [
            item.get("rule", ""), item.get("trigger_condition", ""),
        ]))
    if item_type == "pattern_signature":
        return " ".join(filter(None, [
            item.get("description", ""), item.get("title", ""), item.get("name", ""),
        ]))
    return item.get("summary", "") or ""

# ---------------------------------------------------------------------------
# G3 — Retrieval tier tracking (world/conventions/self-program-evolution.md)
# ---------------------------------------------------------------------------
# Appends one line per retrieve.py invocation to world/retrieval-trace.jsonl.
# tier_satisfied: 1 if Tier 1 (tree-node) retrieval returned non-empty; 0 if
# empty. Tier 2 (codebase grep) and Tier 3 (web search) live at the LLM layer
# and require separate logging — out of scope for this script.
#
# Fail-silent: best-effort observability. Never crashes retrieve.py if the
# JSONL write fails (disk full, permission denied, OneDrive sync lock).
# Same pattern as `_record_fallback_hit` in _fileops.py.

def _log_retrieval_trace(category, depth, read_only, items_returned,
                         effective_goal, supplementary_only,
                         include_framework, line_ids=()):
    """Append retrieval telemetry to world/retrieval-trace.jsonl.

    Schema:
      ts                — local ISO 8601
      agent             — MIND_AGENT or "unknown"
      goal_id           — args.goal or inferred in-flight, else null
      category          — query category (comma-separated multi)
      depth             — shallow|medium|deep
      tier_satisfied    — 1 if tree_nodes > 0 (or supplementary returned anything
                          in --supplementary-only mode), 0 if empty (caller
                          should escalate to Tier 2/3 LLM-side)
      n_tree_nodes      — count
      n_reasoning_bank  — count
      n_guardrails      — count
      read_only         — bool (read-only retrieval skips rc bumps)
      supplementary_only — bool
      include_framework — bool

    Lines handed back (g-391-239) — PRESENT ONLY for a counted lookup of a Mind
    that has a body (body_manners.py joins them to how its next act ended).
    Every other Mind's row stays as it was, so a shared trace does not grow.
      line_ids          — ids of the reasoning-bank and guardrail lines returned

    Universal pull-slot fields (g-115-4039) — PRESENT ONLY when the universal
    relevance split ran on this request (absent on supplementary-only and as_of
    reads). Before these, every count in this record was a count of RETURNED
    items, so a lane where cosine filled both pull slots and one where cosine
    picked nothing and utilization backfilled every slot were byte-identical:
    both emitted n_reasoning_bank=5. The cosine path silently not running was
    unmeasurable fleet-wide.
      universal_cosine_status    — off | no_slots | no_scores | ran

    Supplementary blend field (g-115-6860) — PRESENT ONLY when _embedding_blend
    ran on this request (absent on as_of reads). The domain-RB/guardrail twin
    of universal_cosine_status: without it, flag-ON with no index was
    byte-identical to "no semantic hits" and a box served the token baseline
    for 25 days unmeasured.
      supplementary_blend_status — off | served | no_scores | no_scores:index_absent
      n_universal_pull_slots     — configured pull slots for this request
      n_universal_cosine_picked  — slots filled by cosine (>= min_cosine)
      n_universal_backfilled     — slots filled by utilization-order backfill

    ABSTENTION RATE = n_universal_backfilled / n_universal_pull_slots, computed
    ONLY over rows with universal_cosine_status == "ran". The other three
    statuses are configuration or infrastructure states, not abstentions —
    folding them in would report a disabled flag or a missing embedding index as
    a cosine miss.

    Signal #10 of the Self/Program evolution metric vector (§7.1) reads this
    file to compute "retrieval tier success rate" — higher Tier-1-satisfied
    fraction = more knowledge is encoded into the tree (good).
    """
    try:
        # Decision #58: use the module-global WORLD_DIR (the daemon retrieve
        # endpoint swaps `_r.WORLD_DIR` per request under _swap_lock). Do NOT
        # re-import from _paths here — under the long-lived daemon that
        # captures the STARTUP world, not the requesting agent's, writing the
        # trace to the wrong world. The bare name resolves to the swappable
        # module global, exactly like TREE_PATH/RB_PATH in load_tree_nodes.
        if WORLD_DIR is None:
            return
        # Basename from the one writer rule (): the legacy file while
        # RETRIEVAL_TRACE_SEGMENTED is unset, today's date segment once it flips.
        import _retrieval_trace
        trace_path = WORLD_DIR / _retrieval_trace.store_name()
        # supplementary_only mode: tier satisfied = any supplementary store
        # returned anything (rb, guardrails, patterns, exp). Otherwise: tree_nodes.
        if supplementary_only:
            satisfied = int(
                items_returned.get("reasoning_bank", 0)
                + items_returned.get("guardrails", 0)
                + items_returned.get("pattern_signatures", 0)
                + items_returned.get("experiences", 0) > 0
            )
        else:
            satisfied = 1 if items_returned.get("tree_nodes", 0) > 0 else 0
        from datetime import datetime
        record = {
            "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "agent": os.environ.get("MIND_AGENT", "unknown"),
            "goal_id": effective_goal or None,
            "category": category,
            "depth": depth,
            "tier_satisfied": satisfied,
            "n_tree_nodes": items_returned.get("tree_nodes", 0),
            "n_reasoning_bank": items_returned.get("reasoning_bank", 0),
            "n_guardrails": items_returned.get("guardrails", 0),
            "n_pattern_signatures": items_returned.get("pattern_signatures", 0),
            "n_experiences": items_returned.get("experiences", 0),
            # The three lanes below were never carried, so the  check
            # fired its "dropped" WARN on ordinary retrievals ().
            # (n_beliefs retired with the beliefs.yaml stub, .)
            "n_forged_skills": items_returned.get("forged_skills", 0),
            "n_meta_lessons": items_returned.get("meta_lessons", 0),
            "n_framework_rules": items_returned.get("framework_rules", 0),
            "read_only": bool(read_only),
            "supplementary_only": bool(supplementary_only),
            "include_framework": bool(include_framework),
        }
        # Dropped-key detection (). The n_* keys above are a FIXED
        # allowlist over items_returned, so a store lane added to items_returned
        # without a matching n_<store> here vanishes from the trace with no
        # error — and this trace is what the retrieval audits count. The source
        # is internal, so this is producer/consumer version skew rather than a
        # caller-contract break; it is still silent, which is the defect.
        # Report, do not reject (rb-538 / guard-527). Cheap: a set difference.
        _carried = {k[2:] for k in record if k.startswith("n_")}
        # str(k), not k. This block sits INSIDE the enclosing
        # `try/except Exception: return`, so a raise here silently discards the
        # WHOLE trace row — the observability addition suppressing the
        # observability it is attached to. Measured: one non-string key in
        # items_returned made `sorted()` raise and the row vanish, on an input
        # that wrote fine before this block existed.
        _dropped = sorted(str(k) for k in items_returned if k not in _carried)
        if _dropped:
            print(
                "WARN: retrieve trace dropped %d unrecognized items_returned "
                "key(s): %s. _log_retrieval_trace carries a fixed n_<store> "
                "allowlist; these counts were NOT written to "
                "retrieval-trace.jsonl. Add n_<store> to the record if the lane "
                "should be audited." % (len(_dropped), ", ".join(_dropped)),
                file=sys.stderr,
            )
        #  — universal pull-slot outcome, POPPED (not read) so a
        # request that never reached the split cannot inherit the previous
        # request's numbers. Absent keys mean "the blend lane did not run on
        # this request", which is deliberately DIFFERENT from status="ran" with
        # zero picks; a consumer computing the fleet-wide abstention rate must
        # filter to status == "ran" or it will count configuration and
        # missing-index states as abstentions.
        if _UNIVERSAL_SPLIT_STATS:
            record.update(_UNIVERSAL_SPLIT_STATS)
            _UNIVERSAL_SPLIT_STATS.clear()
        #  — supplementary blend outcome, same pop semantics.
        # Absent key = the blend lane did not run on this request (as_of /
        # early return); "no_scores:index_absent" = flag ON but this box has
        # no built index — the degraded state that hid for 25 days.
        if _BLEND_STATS:
            record.update(_BLEND_STATS)
            _BLEND_STATS.clear()
        if line_ids:
            from body_manners import body_present
            if body_present():
                record["line_ids"] = list(line_ids)
        # Same best-effort append pattern as _record_fallback_hit. Single-line
        # JSON under PIPE_BUF (4 KB) is single-write atomic on most filesystems
        # — torn-line risk is observability-grade, not durable-state-grade.
        with open(trace_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=True) + "\n")
    except Exception:
        return


if __name__ == "__main__":
    # NOT a CLI fallback (no-python-cli-fallback.md): a refusal that names the
    # wrapper. `python3 core/scripts/retrieve.py --category x` used to exit 0
    # with no output -- the silent-success shape a small model reads as "no
    # knowledge on that topic" (measured 2026-08-29, downstream deployment).
    import sys

    sys.stderr.write(
        "retrieve.py is a daemon-side library, not a command -- running it "
        "retrieves nothing. Use `bash core/scripts/retrieve.sh --category <q> "
        "--depth shallow` (add --include-framework for rules and conventions).\n"
    )
    sys.exit(2)

# ---------------------------------------------------------------------------
