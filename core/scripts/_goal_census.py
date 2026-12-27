# SSOT for aspiration completion counts under goal eviction (B9-deep).
#
# WHY THIS EXISTS
# ---------------
# The goal queue grows without bound: every completed/abandoned goal stays in
# the aspiration's live `goals` list forever.  alone carried ~1300 aged
# terminal goals. On own-cloud (S3), the whole aspirations.jsonl is read+written
# per goal mutation, so an unbounded file is an unbounded per-op cost — the exact
# "crash the next phase on multiple machines" risk.
#
# The fix is EVICTION: aspirations-evict-completed.py removes aged terminal
# non-recurring goals from the live `goals` list (full records remain recoverable
# from the .history snapshot that locked_modify_jsonl takes before the write).
# But the scorer and every completion metric derive their ratios from the LIVE
# list (done_goals / total_goals). Naively dropping done goals would corrupt
# every ratio ( would read ~5% complete instead of ~93%), mis-rank the
# whole queue, and silently break consolidation pressure.
#
# THE INVARIANT
# -------------
# Eviction must be metric-neutral: every derived completion metric must be
# byte-identical before and after eviction. We cache the PER-STATUS counts of
# evicted goals on the aspiration as `archived_census: {by_status: {<status>: n}}`
# and have EVERY completion consumer compute its counts through effective_counts()
# below, which folds the census back in honoring that consumer's exact
# status-exclusion filter. A per-status (not {completed, abandoned}) census is
# required because the four live consumers use four DIFFERENT denominators — e.g.
# precheck-eval's consolidation ratio counts `superseded` as tracked while the
# scorer's "active" set excludes it. Only per-status counts reconstruct all four.
#
# Pre-eviction (no census) effective_counts is a pure pass-through over the live
# goals, so behavior is unchanged for any aspiration never evicted.
#
# This module is deliberately a LEAF (no imports from aspirations/goal-selector)
# so the precheck/scorer hot paths pay zero extra import cost. The literal
# ABANDONED_STATUSES below is guarded against drift from its definition sites
# (aspirations.TERMINAL_GOAL_STATUSES, strategic-pulse, precheck-eval) by
# tests/test_goal_eviction_invariance.py::test_abandoned_status_set_no_drift.

from datetime import date, timedelta

# Mirror of aspirations.TERMINAL_GOAL_STATUSES - {"completed"}. Kept as a literal
# (not imported) to preserve leaf status; drift-tested.
ABANDONED_STATUSES = frozenset({"skipped", "expired", "decomposed", "superseded"})
TERMINAL_STATUSES = ABANDONED_STATUSES | frozenset({"completed"})

# Goal-shape archived_census key. Absent census == no evicted goals.
CENSUS_KEY = "archived_census"


# The closer role of each evicted COMPLETED goal, as {role: [goal-ids]} ().
# Eviction drops the whole record, `completed_by_role` with it, so before this a
# closure that left the live list could no longer be told apart from any other
# completed goal. The post-hoc close-review lane selects closures by that role and
# needs the ones that aged out unreviewed. An id set merged by union, like
# `evicted_ids` (guard-1153).
CLOSER_ROLE_KEY = "evicted_by_closer_role"

# The census keys holding {bucket: [strings]} (goal ids, or origin strings under
# ORIGIN_SIGNAL_KEY): unioned by the cross-box merge, and dropped from the compact
# summary's shell, where unbounded sets would starve the goal rows.
# : the forward pointer of an evicted superseded goal, {target: [ids]}.
# The record dies at eviction and the archive row is a snapshot from the
# aspiration's archive time, so superseded_by survives nowhere else.
SUPERSEDED_BY_KEY = "evicted_superseded_by"

# : the origin_signal of an evicted goal that names a board post or an
# alert, {close day YYYY-MM-DD: [origin signals]}. A board sweep knows a post is
# converted by finding this string in the queue file, so without it every converted
# post read as dropped once its goal was evicted. Only the days within the
# retention are kept (prune_origin_signal_days).
ORIGIN_SIGNAL_KEY = "evicted_origin_signals"
ORIGIN_SIGNAL_RETENTION_DAYS = 14

CENSUS_ID_SET_KEYS = ("evicted_ids", CLOSER_ROLE_KEY, SUPERSEDED_BY_KEY, ORIGIN_SIGNAL_KEY)


def prune_origin_signal_days(days):
    """The ORIGIN_SIGNAL_KEY day buckets within the retention of the newest day.

    Measured from the data and not from the clock, so the evictor and the cross-box
    union merge reach the same set: a merge with a stale copy cannot bring a pruned
    day back (rb-3786)."""
    if not isinstance(days, dict):
        return {}
    dated = {}
    for day, signals in days.items():
        try:
            dated[date.fromisoformat(str(day))] = (day, signals)
        except ValueError:
            continue
    if not dated:
        return {}
    floor = max(dated) - timedelta(days=ORIGIN_SIGNAL_RETENTION_DAYS)
    return {day: signals for d, (day, signals) in sorted(dated.items()) if d >= floor}


def _census_id_sets(asp, key):
    """{bucket: [sorted deduped goal-ids]} under archived_census[key], or {}.
    Tolerant of absent/partial/garbage shape."""
    c = asp.get(CENSUS_KEY)
    if not isinstance(c, dict):
        return {}
    ids = c.get(key)
    if not isinstance(ids, dict):
        return {}
    out = {}
    for bucket, v in ids.items():
        if not isinstance(v, list):
            continue
        vals = sorted({str(x) for x in v})
        if vals:
            out[bucket] = vals
    return out


def census_evicted_ids(asp):
    """Return {status: [sorted goal-ids]} recorded by post-cutover eviction.

    g-115-2430: `evicted_ids` is the merge-correct census — an ID SET, so the
    cross-box reconcile (coordination_merge._merge_archived_census) unions it
    (commutative + idempotent) instead of LWW'ing a bare count, and the ids
    double as tombstones that stop _merge_goals resurrecting evicted goals.
    Tolerant of absent/partial/garbage shape; values normalized to sorted
    deduped string lists."""
    return _census_id_sets(asp, "evicted_ids")


def census_closer_role_ids(asp):
    """Return {role: [sorted goal-ids]} of evicted completed goals that carried a
    `completed_by_role` (g-375-38). It holds only goals evicted since that change:
    an earlier eviction kept no role, so it says nothing about older closures."""
    return _census_id_sets(asp, CLOSER_ROLE_KEY)


def census_superseded_by(asp):
    """Return {target-goal-id: [sorted evicted goal-ids]} for evicted goals that
    carried a superseded_by pointer (g-115-15791). Only goals evicted since that
    change (or restored by the evictor's --restore-superseded-by) are listed."""
    return _census_id_sets(asp, SUPERSEDED_BY_KEY)


def evicted_superseded_by_of(items, goal_id):
    """The superseded_by target recorded for evicted `goal_id` in any aspiration of
    the ALREADY-LOADED `items`, else None. Like evicted_status_in, it opens no store."""
    for asp in items:
        for target, ids in census_superseded_by(asp).items():
            if goal_id in ids:
                return target
    return None


def all_evicted_ids(asp):
    """Flat sorted list of every evicted goal id (all statuses). Consumed by the
    goal-id mint sites so max+1 allocation never re-mints an evicted id (which
    the merge-layer tombstone would then wrongly drop as a resurrection)."""
    out = set()
    for vals in census_evicted_ids(asp).values():
        out.update(vals)
    return sorted(out)


def evicted_status_in(items, goal_id):
    """Terminal status of `goal_id` if ANY aspiration in `items` records it as
    evicted, else None. `items` is an ALREADY-LOADED list of aspiration dicts —
    this helper never opens a store (guard-6972: a shared helper takes the
    resolved base, it does not re-derive one), so a caller that has already
    read live/archive pays nothing extra to consult the tombstone census.

    WHY IT EXISTS (g-353-108). A terminal goal is EVICTED from its aspiration's
    `goals[]` after `aspirations_eviction.age_days` and survives ONLY as a bare
    id here. Every hand-rolled "scan live, then archive" lookup therefore
    returns None for a goal that provably COMPLETED, and an empty goal-id
    lookup is not an absence (guard-5278, guard-4748). This is the third
    consumer of that one blind spot; `retrieve.py::_goal_id_is_terminal` and
    `goal-resolve.py` are the first two.

    NOT ADOPTED BY (guard-4622 — a shared helper does not make its non-adopters
    consistent, and a docstring that lists only adopters hides the rest):
    `dependency-cycle-check.py` dangling_edges still hand-rolls its own scan.
    That call site is g-115-9191's; this docstring is wrong the moment it
    adopts, so correct it then rather than leaving the omission to be inferred.

    THERE IS NO TIMESTAMP HERE. The census is an id SET per status — it can say
    THAT a goal completed, never WHEN. A caller needing the completion instant
    must treat evicted as timestamp-unavailable and decide explicitly; only
    `goal-resolve.py --recover` can recover one, by walking `.history` blobs,
    which is far too expensive for a predicate evaluated per candidate."""
    for asp in items or ():
        if not isinstance(asp, dict):
            continue
        for status, ids in census_evicted_ids(asp).items():
            if goal_id in ids:
                return status
    return None


def resolve_stranded_archive_status(archive_row, census_items, goal_id):
    """If `archive_row` is a stranded_on_retire row and the census records `goal_id`
    as completed, return "completed". Else None.

    WHY (g-115-15983). A retire-time disposition writes `stranded_on_retire: true`
    and a non-completed status (usually "skipped") while the goal was still open.
    That is bookkeeping, never a decision: the live store kept running the goal and
    later completed it. The census holds the outcome; the archived row is only older.
    This helper implements the same rule as predicate._resolve_goal_referent (g-115-15782)
    so readers cannot drift (guard-4622).

    `census_items` is an ALREADY-LOADED list of aspiration dicts (live or archive);
    this helper opens no store. Returns None for non-stranded rows, for stranded rows
    whose census status is not "completed", and when the id is absent from the census.
    """
    if not isinstance(archive_row, dict):
        return None
    if not archive_row.get("stranded_on_retire"):
        return None
    status = evicted_status_in(census_items, goal_id)
    if status == "completed":
        return "completed"
    return None


def census_by_status(asp):
    """Return {status: count} of evicted goals for an aspiration (possibly empty).

    Effective count per status = legacy `by_status` baseline (pre-g-115-2430
    count-only census, FROZEN at cutover: only census repairs shrink it) +
    len(evicted_ids[status]) (post-cutover id-set census). Legacy-only and
    ids-only aspirations both read correctly; pre-eviction aspirations return {}.

    Tolerant of absent/partial/garbage census so a hand-edited or pre-eviction
    aspiration never raises in the scorer."""
    c = asp.get(CENSUS_KEY)
    if not isinstance(c, dict):
        return {}
    out = {}
    bs = c.get("by_status")
    if isinstance(bs, dict):
        for status, n in bs.items():
            try:
                out[status] = max(0, int(n))
            except (TypeError, ValueError):
                continue
    for status, ids in census_evicted_ids(asp).items():
        out[status] = out.get(status, 0) + len(ids)
    return out


def census_completed(asp):
    """Count of evicted COMPLETED goals (0 when never evicted). Used by the
    cadence checks, which sum completed goals across the live queue + archive."""
    return census_by_status(asp).get("completed", 0)


def effective_counts(asp, *, exclude_statuses=frozenset(), include_recurring=True):
    """Return (total, completed) over the aspiration's goals, census-augmented.

    `exclude_statuses` / `include_recurring` reproduce each call site's exact
    denominator. Each existing site maps to one combination:

      exclude_statuses=ABANDONED_STATUSES, include_recurring=True
        -> goal-selector "active_goals" (completion_pressure, tail_bonus, the
           cross-asp ratio map, reward_history).
      exclude_statuses=frozenset(),        include_recurring=False
        -> recompute_progress / zombie scan "non_recurring" (abandoned included).
      exclude_statuses=ABANDONED_STATUSES, include_recurring=False
        -> strategic-pulse "_completion_ratio" (non-recurring AND non-abandoned).
      exclude_statuses={"skipped","expired","decomposed"}, include_recurring=True
        -> precheck-eval consolidation "tracked" (superseded counted as tracked).

    Eviction only ever removes NON-RECURRING TERMINAL goals, so:
      - an archived status is added back iff it is NOT excluded by this call's
        exclude_statuses (the recurring filter never drops archived goals because
        they are all non-recurring);
      - the completed tally grows only by archived `completed`.
    """
    goals = asp.get("goals") or []

    def _live(g):
        if not isinstance(g, dict):
            # A bare string ref or other non-record in the raw JSONL (a shape
            # the daemon now refuses at write time) is not a live goal; counting
            # it would raise here and fail every caller's census.
            return False
        if not include_recurring and g.get("recurring"):
            return False
        if g.get("status") in exclude_statuses:
            return False
        return True

    live = [g for g in goals if _live(g)]
    total = len(live)
    completed = sum(1 for g in live if g.get("status") == "completed")

    for status, n in census_by_status(asp).items():
        if status in exclude_statuses:
            continue
        total += n
        if status == "completed":
            completed += n
    return total, completed


def completion_ratio(asp, *, exclude_statuses=frozenset(), include_recurring=True):
    """Convenience: census-augmented done/total, 0.0 when total == 0."""
    total, completed = effective_counts(
        asp, exclude_statuses=exclude_statuses, include_recurring=include_recurring
    )
    return completed / total if total > 0 else 0.0


def derive_progress(asp):
    """Return the aspiration's DERIVED `progress` dict: a pure function of its
    goals, archived_census and initial_goal_count. Recurring goals run
    perpetually and never "complete", so they are excluded from the completion
    counts and tallied separately under `recurring_goals`.

    The CLI-side body of the dual-mirror invariant (conventions/aspirations.md).
    aspirations.recompute_progress writes it on every CLI write, and
    coordination_merge._merge_aspiration_record re-derives it on a merged record
    (g-306-532). It lives in this leaf because the merge library is pure and
    cannot import aspirations, which resolves _paths at import. The daemon write
    path keeps its own mirror, mind_api/src/endpoints/aspirations_write.py
    ::_recompute_progress. Changing the shape here without it desyncs the paths.
    """
    goals = asp.get("goals") or []
    # isinstance: a merge passes non-record goal fragments through (_merge_goals)
    # and effective_counts already skips them, so this count must not raise on one.
    recurring_count = sum(1 for g in goals
                          if isinstance(g, dict) and g.get("recurring"))
    # Census-augmented (B9-deep): "non_recurring" = all non-recurring goals
    # (abandoned included). effective_counts folds every archived status back in,
    # so eviction leaves total/completed/fan_out_ratio byte-identical.
    total, completed_goals = effective_counts(asp, include_recurring=False)
    # fan_out_ratio: growth from the creation-time seed. None when
    # initial_goal_count is absent (predates the metric — no inferred
    # backfill) or 0 (ratio from an empty seed is undefined).
    igc = asp.get("initial_goal_count")
    fan_out_ratio = (round(total / igc, 2)
                     if isinstance(igc, int) and igc > 0 else None)
    return {
        "completed_goals": completed_goals,
        "total_goals": total,
        "recurring_goals": recurring_count,
        "fan_out_ratio": fan_out_ratio,
    }
