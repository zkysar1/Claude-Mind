#!/usr/bin/env python3
"""Convert streak-break signals into Investigate goals — and auto-resolve
canaries whose source goal has since recovered cadence.

Reads <agent>/session/streak-breaks.jsonl entries written by
the daemon's complete_by when a recurring goal's currentStreak
resets due to a missed interval (elapsed > 2 × interval_hours).

For each unprocessed entry, files an Investigate goal on the parent
aspiration asking what disrupted the cadence. Marks the entry
processed so we don't refile across iterations.

Origin: LifingPolls plan item 1 (2026-05-08).

Dedup rules:
  1. Skip if a similar Investigate already exists in the last 48h
     (title regex match on goal_id).
  2. Skip entries already marked processed=True.

Filing gate (added 2026-06-07, g-115-1319):
  Before filing, a streak-break whose elapsed window is fully explained by
  agent inactivity (execution-diary shows a gap >= recurring.session_gap_
  threshold_hours across [timestamp - actual_elapsed_hours, timestamp]) is
  SUPPRESSED, not filed. This is the writer-side ("Option A") counterpart to
  the reader-side auto-resolve escape hatch (g-115-1031): it prevents the
  fire-triggered-latency pile-up (g-115-1269) where a dormant source's canary
  cannot self-resolve until the source fires AGAIN — which for a dormant
  source never happens, leaving the canary open for days. Discriminating:
  real drift (continuous activity, cadence still missed) shows NO session gap
  and still files. The durable fix belongs at the writer (rb-1377: a
  reader-side sweep is only as reliable as the writer's filing semantics).
  In a home (a Mind with a body) a window is judged by the hours its Mind was
  awake in it (`_slept_through`, g-391-421): a home is switched off between its
  runs, its Mind may rest inside one, and the diary keeps only its last 8 h.

Auto-resolve sweep (added 2026-05-18, g-115-919):
  After the filing pass, scan open `investigate:streak-break:*` canaries
  across world+agent queues. For each, look up the source recurring goal's
  current lastAchievedAt. If the source has fired AFTER the canary was
  filed AND within streak_mult × interval_hours of the filing time, mark
  the canary completed with a note that the gap was transient (e.g.,
  session inactivity that happened to span the expected fire window).

  Rationale: streak_mult is read from
  core/config/aspirations.yaml recurring.streak_mult — single source of
  truth shared with the canary-filing writer at
  mind_api/src/endpoints/aspirations_write.py complete_by. The same
  multiplier that fires the canary also defines the "recovered cadence"
  envelope — if next fire is inside the window, the original miss was
  marginal session-gap noise, not real drift. Forward-looking only:
  newly-filed canaries cannot self-resolve in the same run because
  lastAchievedAt was already set BEFORE the canary's filed_at. Sync
  enforcement: the config-knob lift (g-115-929, 2026-05-18) replaces the
  prior module-constant mirror — both sites now read the same key, so
  drift between filing-trigger and auto-resolve-window is structurally
  impossible.

Usage:
    py -3 core/scripts/streak-break-reflector.py [--agent NAME] [--dry-run]

--agent defaults to $MIND_AGENT (current session binding).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
from _paths import WORLD_DIR, AGENT_DIR  # noqa: E402
from _owner_qualified_signal import qualified_signal  # noqa: E402  (guard-2107, )
from _goal_census import TERMINAL_STATUSES  # noqa: E402  (a twin is open unless terminal, P3)
import _rt  # canonical Python -> daemon client (post-cutover; see _rt.py)
import body_manners  # noqa: E402
import standing_subject  # noqa: E402  (: a home's own goal gets a line, never a filing)

DEFAULT_PRIORITY = "MEDIUM"
DEFAULT_CATEGORY = "framework-maintenance"
DEDUP_HOURS = 48

# The canary origin_signal, and the regex that parses it BACK in
# _auto_resolve_recovered_canaries. These two are a matched pair: the writer
# emits CANARY_PREFIX + (owner-qualified) goal id, and CANARY_RE must accept
# what the writer emits. Module-level so a regression test can bind to the
# REAL object rather than a re-declared copy — a test over a copied regex
# passes while the shipped one rejects every new key (guard-1943).
#
# Accepts BOTH forms (): legacy `...:` and owner-qualified
# `...:zeta-`. The owner group is restricted to an agent-name shape so
# a LEGACY key cannot be mis-split: for `` the optional group would
# have to consume `g` and leave `001-08`, which cannot match `g-\d+-\d+`, so it
# backtracks to owner=None.
CANARY_PREFIX = "investigate:streak-break:"
CANARY_RE = re.compile(
    r"^investigate:streak-break:(?:(?P<owner>[a-z][a-z0-9_]*)-)?"
    r"(?P<gid>g-\d+-\d+)$")


def _load_session_gap_threshold() -> float:
    """Load recurring.session_gap_threshold_hours from aspirations.yaml.

    Used by `_auto_resolve_recovered_canaries()` to decide whether a
    too-late recovery (outside the streak_mult window) is actually
    session-inactivity (agent wasn't running) rather than real cadence
    drift. The execution-diary is probed for activity gaps >= this
    threshold during the canary-filing-to-recovery span; a gap big
    enough to span the threshold flips the verdict from "leave open" to
    "auto-resolve with session-gap note".

    Fail-open: any read/parse error falls back to 2.0 hours (matches
    default in aspirations.yaml). Bounded by
    `modifiable.recurring.session_gap_threshold_hours: {min: 0.5,
    max: 999.0, default: 2.0}`. Set very high to disable.

    Overlay caveat (rb-335 pattern-match, intentional): reads raw
    aspirations.yaml; does NOT merge `meta/config-overrides.yaml`.
    Matches the sibling `_load_streak_mult` behavior. Overlay-aware
    reads for `recurring.*` knobs would need to touch both readers
    plus mind_api/src/endpoints/aspirations_write.py
    _load_streak_mult_config — a separate cross-cutting change.
    """
    cfg_path = PROJECT_ROOT / "core" / "config" / "aspirations.yaml"
    try:
        import yaml
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        v = (cfg.get("recurring") or {}).get("session_gap_threshold_hours")
        if v is None:
            return 2.0
        return float(v)
    except Exception:
        return 2.0


def _has_session_gap(start_dt: datetime, end_dt: datetime,
                     agent_dir: Path, gap_threshold_h: float) -> bool:
    """True iff execution-diary shows a gap >= gap_threshold_h in [start_dt, end_dt].

    Reads agent_dir/session/execution-diary.jsonl and inspects the
    timestamps that fall inside the window. Returns True when:
      - no diary entries at all in the window (entire span was inactive), OR
      - the gap between start_dt and the first in-window entry >= threshold, OR
      - the gap between the last in-window entry and end_dt >= threshold, OR
      - any consecutive pair of in-window entries is >= threshold apart.

    Fail-open on infrastructure errors: a missing diary or unreadable
    file returns False so the caller keeps the existing "leave open"
    semantics for the canary. A broken probe must never silently
    auto-resolve real drift. Note that zero PARSABLE entries inside a
    long window still returns True via the "no entries" rule above —
    that's an inactivity signal, not an infrastructure error.

    RETENTION HORIZON (g-333-03 x g-115-1319, measured 2026-08-17): the
    diary is NOT append-only — iteration-close.sh trims it to its last
    8h on EVERY close, so its evidence covers only [oldest surviving
    entry, now]. Absence of entries BEFORE that horizon is a property of
    the trim, not of the agent. Read naively, that void looked like
    inactivity and suppressed EVERY canary whose window reached past
    ~10h (8h trim + 2h threshold): of alpha's 49 session-gap
    suppressions since the trim landed, the smallest window was 10.8h and
    the median 92h — including the 23.2h g-306-284 drain-lane stall,
    suppressed as "agent inactive" while the reducer had closed goals
    all night. So the window is CLAMPED to the covered horizon below: a
    portion of the window older than the oldest surviving entry is
    UNDECIDABLE and never counts as a gap, and a window that lies
    entirely before the horizon returns False — the same direction as
    the missing-diary rule (leave the canary open / let it file), since
    the trim destroys evidence of ACTIVITY only, never of idleness (a
    dormant agent's diary is not trimmed, because nothing closes).
    guard-4085 is the general rule: a windowed store cannot answer a
    question about time it no longer retains.

    Closes the bravo 2026-05-20 catch-up cluster: 6 streak-break canaries
    from a 30h session gap stayed open under the streak_mult window
    because the recovery was always > 2 * interval. With this helper, the
    diary's 30h gap correctly classifies the misses as session-inactivity
    and the canaries auto-resolve on the next routine close.
    """
    diary = agent_dir / "session" / "execution-diary.jsonl"
    try:
        if not diary.exists():
            return False
        # errors="replace": one line cut mid-codepoint must not abort the probe. The torn
        # bytes decode to U+FFFD and the JSONDecodeError arm below skips that line.
        # UnicodeDecodeError is a ValueError, not an OSError: Pass 2 crashed on it and
        # Pass 1's caller swallowed it as "no gap" (; sibling ).
        text = diary.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    timestamps: list[datetime] = []
    oldest: datetime | None = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            ts = datetime.fromisoformat(str(rec.get("timestamp", "")))
        except (json.JSONDecodeError, ValueError, TypeError):
            continue
        if oldest is None or ts < oldest:
            oldest = ts
        if start_dt <= ts <= end_dt:
            timestamps.append(ts)
    # Retention-horizon clamp — see docstring. `oldest` is the oldest entry
    # in the WHOLE diary (not the window): the trim removes a contiguous
    # prefix, so evidence coverage is exactly [oldest, now].
    if oldest is not None:
        if oldest > end_dt:
            return False  # whole window predates the retained horizon: undecidable
        if oldest > start_dt:
            start_dt = oldest
    span_hours = (end_dt - start_dt).total_seconds() / 3600.0
    if not timestamps:
        # No activity in the window at all. Only counts as a gap if the
        # window itself is >= threshold (otherwise even a fresh canary
        # filed seconds before recovery would trip this).
        return span_hours >= gap_threshold_h
    timestamps.sort()
    if (timestamps[0] - start_dt).total_seconds() / 3600.0 >= gap_threshold_h:
        return True
    if (end_dt - timestamps[-1]).total_seconds() / 3600.0 >= gap_threshold_h:
        return True
    for i in range(1, len(timestamps)):
        if (timestamps[i] - timestamps[i - 1]).total_seconds() / 3600.0 >= gap_threshold_h:
            return True
    return False


def _slept_through(start_dt: datetime, end_dt: datetime, agent_dir: Path, limit_h: float) -> bool:
    """True in a home whose Mind was awake for no more than limit_h, the time that
    makes a goal late, in a window longer than that.

    A home is switched off between its runs, and inside a run its Mind can be kept
    from thinking (a spent hour, a model that does not answer). No goal can fire in
    either time, so such a window measures how long the home slept.
    `_has_session_gap` cannot see it: each close trims the diary to 8 h, what is
    older counts there as undecidable, and a rest of one hour is below its limit.
    MEASURED (g-391-421, 2026-12-28): 33 Investigates about slept hours in 21 homes,
    such as "104.35h vs 4h expected". A window in which the Mind was awake for longer
    is judged by the diary as before: there the goal really was passed over. The same
    rule as reason 7 of recurring-starvation-check.py. False for a fleet agent, and
    where the start of the run cannot be read.
    """
    if not body_manners.body_present():
        return False
    awake_h = body_manners.awake_hours(agent_dir, start_dt, end_dt)
    return awake_h is not None and awake_h <= limit_h


def _has_window_activity(start_dt: datetime, end_dt: datetime,
                         agent_dir: Path) -> bool:
    """True iff the execution-diary EXISTS and has >= 1 entry in [start, end].

    Positive-evidence companion to `_has_session_gap`, used by the Pass-1
    selector-contention gate (g-115-1643). `_has_session_gap` returning False
    is NOT proof the agent was active — a missing or unreadable diary also
    yields False (fail-open). Contention suppression must fire ONLY on
    confirmed activity, so it requires this affirmative check. Fail-CLOSED for
    suppression: a missing diary, an unreadable file, or zero in-window entries
    all return False, so the canary FILES (the safe direction — never drop a
    canary on unknown activity).
    """
    diary = agent_dir / "session" / "execution-diary.jsonl"
    try:
        if not diary.exists():
            return False
        # errors="replace": the same torn-line tolerance as _has_session_gap; unguarded,
        # this read ended the whole run in a traceback before Pass 2 ().
        text = diary.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            ts = datetime.fromisoformat(str(rec.get("timestamp", "")))
        except (json.JSONDecodeError, ValueError, TypeError):
            continue
        if start_dt <= ts <= end_dt:
            return True
    return False


def _load_streak_mult() -> float:
    """Load recurring.streak_mult from core/config/aspirations.yaml.

    Single source of truth shared with the writer site at
    mind_api/src/endpoints/aspirations_write.py complete_by — the
    same multiplier that fires the canary defines the "recovered cadence"
    envelope this script uses to close transient session-gap canaries
    (g-115-929, 2026-05-18). Drift between the two readers is now
    structurally impossible.

    Fail-open: any read/parse error falls back to 2.0 (the historical
    literal). Bounded by `modifiable.recurring.streak_mult: {min: 1.5,
    max: 5.0}` in aspirations.yaml.
    """
    cfg_path = PROJECT_ROOT / "core" / "config" / "aspirations.yaml"
    try:
        import yaml
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        v = (cfg.get("recurring") or {}).get("streak_mult")
        if v is None:
            return 2.0
        return float(v)
    except Exception:
        return 2.0


def _load_contention_suppress() -> bool:
    """Load recurring.streak_break_contention_suppress from aspirations.yaml.

    Gates the Pass-1 selector-contention suppression (g-115-1643). When true
    (default), a streak-break for a NON-HIGH recurring goal whose elapsed
    window had the agent CONTINUOUSLY ACTIVE (no session gap) is suppressed
    as benign selector contention rather than filed as a canary. Rationale:
    recurring cadence is best-effort (rb-257) — a goal fires only when a
    session runs AND the selector picks it over ~100 candidates, so in a
    saturated queue LOW/MEDIUM recurring goals routinely exceed interval by
    2-80x (measured median 4.77x across 99 world canaries, 98 of which closed
    as transient/FP). That overage is the selector working as designed, not
    drift. HIGH-priority goals still file (cadence matters there, and the
    selector's overdue boost should have prevented the miss — a HIGH miss
    despite continuous activity is worth investigating).

    Fail-open: any read/parse error returns True (suppression on). Set
    `streak_break_contention_suppress: false` in aspirations.yaml to restore
    the pre-g-115-1643 behavior (continuous-activity non-HIGH breaks file).
    """
    cfg_path = PROJECT_ROOT / "core" / "config" / "aspirations.yaml"
    try:
        import yaml
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        v = (cfg.get("recurring") or {}).get(
            "streak_break_contention_suppress")
        if v is None:
            return True
        return bool(v)
    except Exception:
        return True


def _read_signals(log_path: Path) -> list[dict]:
    """Read all signal entries (processed + unprocessed)."""
    if not log_path.exists():
        return []
    entries = []
    with open(log_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def _write_signals(log_path: Path, entries: list[dict]) -> None:
    """Atomically replace the log with the updated entries.

    KNOWN RACE (accept-with-doc, g-115-1595): this full-file os.replace and the
    signal writer's append (_emit_streak_break_signal_daemon in
    mind_api/src/endpoints/aspirations_write.py, `open(log_path, "a")`) share
    NO lock. Under OneDrive os.replace contention (guard-555/guard-710) or a
    backgrounded-reflector overlap, an interleaved append can be clobbered, OR
    this rewrite's `processed: true` flags can fail to persist -- leaving a
    signal `processed: false` whose Investigate canary was ALREADY filed
    (observed 2026-06-20: delta signals g-115-817@23:24 and g-115-754@00:00).
    Impact is COSMETIC: `_recent_investigate_exists` 48h dedup prevents
    duplicate canaries on the next run, so no duplicate goals and no canary
    loss result -- the lingering `processed: false` is re-marked dedup_skipped
    next pass. Decision (g-115-1595, investigated from g-115-1593): a
    cross-boundary shared lock is NOT worth the carrying cost for a
    cosmetic-only failure. REVISIT with a lock only if duplicate streak-break
    canaries ever actually appear in the queue.
    """
    tmp = log_path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for entry in entries:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp, log_path)


def _aspiration_for_goal(goal_id: str) -> tuple[str, str] | None:
    """Find the aspiration ID and queue source containing a goal.

    Reads world/aspirations.jsonl and <agent>/aspirations.jsonl. Returns
    a (asp_id, source) tuple where source is "world" or "agent", or None
    if the goal is not found in either queue. Used when the signal record
    lacks aspiration_id and source (legacy entries).

    Returning source is required so the caller can route the daemon
    write to the correct queue. _rt.aspirations_add_goal defaults to
    source="world"; without an explicit source, agent-queue aspirations
    look up as aspiration_not_found in world (g-115-961, g-115-980).
    Uses the same (path, source) candidate pattern as
    _auto_resolve_recovered_canaries below.
    """
    candidates: list[tuple[Path, str]] = []
    if WORLD_DIR is not None:
        candidates.append((WORLD_DIR / "aspirations.jsonl", "world"))
    if AGENT_DIR is not None:
        candidates.append((AGENT_DIR / "aspirations.jsonl", "agent"))
    for path, source in candidates:
        if not path.exists():
            continue
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    asp = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for g in asp.get("goals", []):
                    if g.get("id") == goal_id:
                        return asp.get("id"), source
    return None


def _standing_in_home(goal_id: str) -> bool:
    """True when goal_id is this home's standing subject goal (standing_subject.py). Only a Mind with a body is a
    home, and that is asked first: the world queue is not read for any other."""
    if not body_manners.body_present():
        return False
    path = WORLD_DIR / "aspirations.jsonl" if WORLD_DIR is not None else None
    if path is None or not path.exists():
        return False
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            asp = json.loads(line)
        except json.JSONDecodeError:
            continue
        for g in asp.get("goals", []):
            if g.get("id") == goal_id:
                return standing_subject.in_home(asp, g)
    return False


def _goal_priority(goal_id: str) -> str | None:
    """Return a goal's priority (e.g. "HIGH"/"MEDIUM"/"LOW") or None.

    Scans world + agent queues for the goal. Used by the Pass-1
    selector-contention gate (g-115-1643) to keep HIGH-priority canaries
    filing while suppressing non-HIGH ones. Fail-open: any read/parse error
    or a missing goal returns None, which the caller treats as "do not
    suppress" (file) — an unknown priority must never silently drop a
    potentially-real HIGH signal.
    """
    candidates: list[Path] = []
    if WORLD_DIR is not None:
        candidates.append(WORLD_DIR / "aspirations.jsonl")
    if AGENT_DIR is not None:
        candidates.append(AGENT_DIR / "aspirations.jsonl")
    for path in candidates:
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                asp = json.loads(line)
            except json.JSONDecodeError:
                continue
            for g in asp.get("goals", []) or []:
                if isinstance(g, dict) and g.get("id") == goal_id:
                    return g.get("priority")
    return None


def _recent_investigate_exists(goal_id: str, since_hours: int = DEDUP_HOURS) -> bool:
    """Check world + agent queues for an open or recent streak-break Investigate.

    An open twin (not terminal, a parked candidate included) suppresses at any
    age: with only the 48 h window the canary re-filed beside its own open twin
    18 times in 30 days (P3, 2026-11-29). _auto_resolve_recovered_canaries closes
    a twin whose cadence recovered, which releases the lease (guard-3419)."""
    cutoff = datetime.now() - timedelta(hours=since_hours)
    # Title order can be either "streak-break — <goal_id>" or
    # "<goal_id> streak-break"; match if BOTH substrings are present.
    streak_re = re.compile(r"streak[- ]?break", re.IGNORECASE)
    goal_re = re.compile(re.escape(goal_id), re.IGNORECASE)
    candidates = []
    if WORLD_DIR is not None:
        candidates.append(WORLD_DIR / "aspirations.jsonl")
    if AGENT_DIR is not None:
        candidates.append(AGENT_DIR / "aspirations.jsonl")
    for path in candidates:
        if not path.exists():
            continue
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    asp = json.loads(line)
                except json.JSONDecodeError:
                    continue
                for g in asp.get("goals", []):
                    title = g.get("title", "") or ""
                    if not (streak_re.search(title) and goal_re.search(title)):
                        continue
                    if str(g.get("status") or "") not in TERMINAL_STATUSES:
                        return True  # an open twin, at any age
                    # add-goal writes `created_at`; older goals may have
                    # `created_date` or `created` — check all three so dedup
                    # works regardless of writer vintage.
                    created = (g.get("created_at") or g.get("created_date")
                               or g.get("created"))
                    if not created:
                        return True  # title match without date — assume recent
                    try:
                        c_dt = datetime.fromisoformat(str(created))
                    except (ValueError, TypeError):
                        continue
                    if c_dt > cutoff:
                        return True
    return False


def _file_investigate(entry: dict, asp_id: str, source: str,
                      dry_run: bool) -> tuple[bool, str]:
    """File an Investigate goal on the parent aspiration.

    source must be "world" or "agent" — required because
    _rt.aspirations_add_goal defaults to source="world", which silently
    misroutes agent-queue aspirations as aspiration_not_found (g-115-980).
    """
    goal_id = entry.get("goal_id") or "unknown"
    expected = entry.get("expected_interval_hours", 0)
    actual = entry.get("actual_elapsed_hours", 0)
    ratio = entry.get("lateness_ratio")

    title = f"Investigate: {goal_id} streak-break — {actual}h vs {expected}h expected"
    description = (
        f"Recurring goal {goal_id} missed its cadence: actual {actual}h "
        f"elapsed since last fire, expected ~{expected}h"
        f"{f' (lateness ratio {ratio}x)' if ratio else ''}.\n\n"
        f"What disrupted the cadence? Possible causes to check:\n"
        f"  - Loop blocked or sleeping past expected fire time\n"
        f"  - Goal claimed and released without completion\n"
        f"  - Selector deprioritized for N iterations (recurring saturation, "
        f"work-class skew, or claim-elsewhere)\n"
        f"  - Infrastructure dependency unavailable when goal would have fired\n"
        f"  - Agent session ended before goal's natural fire window\n\n"
        f"Output: short root-cause note. If pattern recurs across multiple "
        f"streak-breaks for the same goal, file a follow-up Idea proposing "
        f"interval adjustment or fire_when guard."
    )

    payload = {
        "title": title,
        "description": description,
        "priority": DEFAULT_PRIORITY,
        "category": DEFAULT_CATEGORY,
        "participants": ["agent"],
        "verification": {
            "outcomes": ["Root-cause note recorded in goal closure"],
            "checks": [],
            "preconditions": [],
        },
        # guard-2107 / : an agent-queue `g-001-NN` is unique only
        # within its owner's queue, so qualify the key with the owner. `source`
        # is this canary's own queue, and the sweep reads world + the BOUND
        # agent only, so $MIND_AGENT is the correct owner here.
        # NOTE: CANARY_RE parses this key back apart in
        # _auto_resolve_recovered_canaries — it accepts BOTH the qualified and
        # legacy forms. Changing this format without changing that regex
        # silently kills auto-resolve (the write side would still test green),
        # which is why both sides share CANARY_PREFIX.
        "origin_signal": qualified_signal(CANARY_PREFIX, goal_id, source),
    }

    if dry_run:
        print(f"[dry-run] would file Investigate on {asp_id}: {title}")
        return True, "dry-run"

    try:
        record = _rt.aspirations_add_goal(asp_id, payload, source=source)
        return True, record.get("id") or "filed"
    except _rt.RtError as e:
        return False, (e.body or str(e)).strip()[:200]


def _auto_resolve_recovered_canaries(dry_run: bool) -> tuple[int, list[str]]:
    """Auto-close open `investigate:streak-break:*` canaries whose source
    recurring goal has fired AFTER the canary was filed.

    Two recovery paths resolve the canary:
      1. **Cadence path** (original): recovery happened within
         `streak_mult * interval_hours` of the canary filing — the streak
         break was transient, real cadence resumed.
      2. **Session-gap path** (added 2026-05-20): recovery happened LATER
         than `streak_mult * interval_hours` (would normally be classified
         as real drift), BUT the agent's `execution-diary.jsonl` shows a
         gap >= `recurring.session_gap_threshold_hours` between canary
         filing and recovery — the cadence miss was structural (agent
         wasn't running), not a bug. The bravo 2026-05-20 catch-up cluster
         (6 Investigates from one 30h session gap) is the canonical
         incident this path closes. Set `session_gap_threshold_hours: 999`
         in aspirations.yaml to disable this path.

    Returns (resolved_count, resolved_goal_ids). Fail-open on every parse
    error; a malformed record never blocks the sweep.

    Forward-looking design — see module docstring "Auto-resolve sweep".
    """
    streak_mult = _load_streak_mult()
    session_gap_threshold_h = _load_session_gap_threshold()
    # Module-level CANARY_RE (see its definition for why it accepts both the
    # legacy and owner-qualified key forms). Only group "gid" is read — the
    # owner is deliberately not used for lookup, since `source_state` is keyed
    # on the bare goal id within this agent's own scan.
    canary_re = CANARY_RE
    candidates: list[tuple[Path, str]] = []
    if WORLD_DIR is not None:
        candidates.append((WORLD_DIR / "aspirations.jsonl", "world"))
    if AGENT_DIR is not None:
        candidates.append((AGENT_DIR / "aspirations.jsonl", "agent"))

    # Pass 1: build {source_goal_id: (lastAchievedAt, interval_hours)} for
    # every recurring goal across both queues. The source and its canary
    # share an aspiration, but the source itself can be world OR agent —
    # scan both.
    source_state: dict[str, tuple[str, float]] = {}
    for path, _src in candidates:
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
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
                if not g.get("recurring") or not g.get("lastAchievedAt"):
                    continue
                gid = g.get("id")
                if not gid:
                    continue
                interval = g.get("interval_hours")
                if interval is None:
                    rd = g.get("remind_days")
                    interval = (rd * 24) if rd else 24
                try:
                    source_state[gid] = (str(g["lastAchievedAt"]),
                                         float(interval))
                except (TypeError, ValueError):
                    continue

    # Pass 2: walk open canaries; check recovery criterion; resolve.
    resolved: list[str] = []
    for path, source in candidates:
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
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
                if g.get("status") not in ("pending", "in-progress", "candidate"):
                    continue
                origin = g.get("origin_signal") or ""
                m = canary_re.match(origin)
                if not m:
                    continue
                source_goal_id = m.group("gid")
                if source_goal_id not in source_state:
                    continue
                last_achieved_str, interval_h = source_state[source_goal_id]
                canary_created = (g.get("created_at") or g.get("created_date")
                                  or g.get("created"))
                if not canary_created:
                    continue
                try:
                    last_achieved = datetime.fromisoformat(
                        str(last_achieved_str))
                    canary_filed = datetime.fromisoformat(str(canary_created))
                except (ValueError, TypeError):
                    continue
                if last_achieved <= canary_filed:
                    # Source hasn't fired since canary was filed — leave open.
                    continue
                delta_h = (last_achieved - canary_filed).total_seconds() / 3600.0
                if delta_h > streak_mult * interval_h:
                    # Recovered too late by cadence standard. Check the
                    # session-gap escape hatch: if the agent's
                    # execution-diary shows >= session_gap_threshold_h of
                    # inactivity between canary filing and recovery, this
                    # was session-inactivity (agent wasn't running), not
                    # real drift. (Bravo 2026-05-20 catch-up cluster.)
                    if AGENT_DIR is None or not (
                            _slept_through(canary_filed, last_achieved, AGENT_DIR,
                                           streak_mult * interval_h)
                            or _has_session_gap(
                                canary_filed, last_achieved, AGENT_DIR,
                                session_gap_threshold_h)):
                        continue  # real drift, leave open
                    note = (f"session-inactivity gap ({delta_h:.1f}h) - agent "
                            f"was not running continuously between canary "
                            f"and recovery; cadence resumed on session "
                            f"restart (threshold "
                            f"{session_gap_threshold_h}h, interval "
                            f"{interval_h}h)")
                else:
                    note = (f"transient session gap - cadence recovered "
                            f"{delta_h:.1f}h after canary filing "
                            f"(within {streak_mult}x interval={interval_h}h)")
                gid = g["id"]
                if dry_run:
                    print(f"[streak-break-reflector] [dry-run] would "
                          f"auto-resolve canary {gid} for {source_goal_id} "
                          f"(cadence recovered: {note})")
                    resolved.append(gid)
                    continue
                try:
                    if g.get("status") == "candidate":
                        # candidate -> completed is refused (candidate_transition),
                        # so a parked canary whose cadence recovered closes moot,
                        # status and note in one write as groom.write_status sends
                        prior = g.get("outcome_note") or ""
                        _rt.aspirations_update_goal(gid, "status", {
                            "value": "skipped",
                            "outcome_note": f"{prior}\n\n{note}" if prior else note,
                        }, source=source)
                    else:
                        _rt.aspirations_complete_by(
                            goal_id=gid, source=source, key_finding=note)
                except _rt.RtError as e:
                    print(f"[streak-break-reflector] WARN: auto-resolve "
                          f"for {gid} failed: "
                          f"{(e.body or str(e)).strip()[:160]}",
                          file=sys.stderr)
                    continue
                resolved.append(gid)
                print(f"[streak-break-reflector] auto-resolved canary "
                      f"{gid} for {source_goal_id} ({note})")
    return len(resolved), resolved


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--agent", default=os.environ.get("MIND_AGENT"),
                   help="Agent name (default $MIND_AGENT)")
    p.add_argument("--dry-run", action="store_true",
                   help="Print what would happen, don't write")
    args = p.parse_args()

    if not args.agent:
        print("ERROR: MIND_AGENT not set and --agent not provided",
              file=sys.stderr)
        return 1

    if AGENT_DIR is None:
        print("ERROR: AGENT_DIR unresolved", file=sys.stderr)
        return 1

    log_path = AGENT_DIR / "session" / "streak-breaks.jsonl"
    filed_count = 0
    skipped_count = 0
    gap_suppressed_count = 0
    contention_suppressed_count = 0
    basis_suppressed_count = 0
    standing_count = 0
    session_gap_threshold_h = _load_session_gap_threshold()
    streak_mult = _load_streak_mult()
    contention_suppress = _load_contention_suppress()

    # Pass 1: file Investigate canaries from new signals (existing behavior).
    # An absent or empty log skips this pass — the auto-resolve sweep below
    # still runs to clean up canaries filed in prior sessions.
    entries: list[dict] = []
    unprocessed: list[dict] = []
    if log_path.exists():
        entries = _read_signals(log_path)
        unprocessed = [e for e in entries if not e.get("processed")]

    for entry in unprocessed:
        goal_id = entry.get("goal_id")
        if not goal_id:
            entry["processed"] = True
            continue

        # A home's standing subject goal: the break is written as a line, never
        # filed as work about the home's own clock (). Agent-queue ids
        # are per queue, so an agent-source signal is never that world goal.
        if entry.get("source") != "agent" and _standing_in_home(goal_id):
            entry["processed"] = True
            entry["standing_in_home"] = True
            standing_count += 1
            print(f"[streak-break-reflector] LATE {goal_id}: "
                  f"{entry.get('actual_elapsed_hours')}h since its last run, expected "
                  f"{entry.get('expected_interval_hours')}h. No goal filed: it is this "
                  f"home's standing subject goal.")
            continue

        if _recent_investigate_exists(goal_id):
            entry["processed"] = True
            entry["dedup_skipped"] = True
            skipped_count += 1
            continue

        # Emission-side basis classification (,  item b).
        # canary=False marks an INFORMATIONAL break: the writer
        # (aspirations_write._streak_break_canary_fields) judged the source
        # signal-gated (fire_when — vestigial interval) or chronic-late by
        # its own recent actual cadence (rb-1391 class: interval_hours <<
        # selector-driven effective cadence, break on nearly every fire).
        # The record still exists — cargo-cult contract-suppression reads
        # actual_elapsed_hours from every record — but no Investigate files.
        # Legacy records without the field (entry.get("canary") is None)
        # file exactly as before.
        if entry.get("canary") is False:
            entry["processed"] = True
            entry["informational_break"] = True
            basis_suppressed_count += 1
            print(f"[streak-break-reflector] basis-suppressed canary for "
                  f"{goal_id} ({entry.get('basis_reason')}, basis="
                  f"{entry.get('canary_basis_hours')}h vs interval "
                  f"{entry.get('expected_interval_hours')}h)")
            continue

        # Option A filing gate — session-gap canary suppression ().
        # A streak-break whose elapsed window is explained by agent inactivity
        # (the loop wasn't running) is structurally benign, not cadence drift.
        # Filing a canary for it creates top-of-queue noise that Pass-2
        # auto-resolve cannot clear until the source fires AGAIN
        # (fire-triggered latency, ) — and a dormant source never
        # does, so the canary sits open accruing urgency for days (
        # -> , ~6d). Discriminating: real drift (continuous activity,
        # cadence still missed) shows NO session gap, so it still files. Uses
        # the bound agent's diary — same per-agent attribution as the Pass-2
        # escape hatch (). Fail-open: a parse error or missing diary
        # leaves the canary to file as before.
        ts_raw = entry.get("timestamp")
        elapsed_h = entry.get("actual_elapsed_hours")
        if ts_raw and isinstance(elapsed_h, (int, float)) and elapsed_h > 0:
            window_start = window_end = None
            try:
                window_end = datetime.fromisoformat(str(ts_raw))
                window_start = window_end - timedelta(hours=float(elapsed_h))
                limit_h = streak_mult * float(entry.get("expected_interval_hours") or 0)
                gap = (_slept_through(window_start, window_end, AGENT_DIR, limit_h)
                       or _has_session_gap(window_start, window_end, AGENT_DIR,
                                           session_gap_threshold_h))
            except (ValueError, TypeError):
                gap = False
            if gap:
                entry["processed"] = True
                entry["session_gap_suppressed"] = True
                gap_suppressed_count += 1
                print(f"[streak-break-reflector] session-gap suppressed canary "
                      f"for {goal_id} ({elapsed_h}h window, agent inactive >= "
                      f"{session_gap_threshold_h}h)")
                continue

            # Selector-contention suppression (). Reached only when
            # the window data is valid AND there is NO session gap — the agent
            # was continuously active across the elapsed window. For a
            # best-effort recurring goal (rb-257), an active-loop cadence miss
            # is the selector reasonably prioritizing other work over ~100
            # candidates, NOT drift (measured: 99 world canaries, median 4.77x
            # interval, 98 closed transient/FP). Suppress for NON-HIGH goals;
            # HIGH goals still file (cadence matters there, and the selector's
            # overdue boost should have prevented the miss, so a HIGH miss
            # despite continuous activity is worth investigating). Reader-side
            # like the  session-gap gate above because the
            # discriminator (continuous activity) needs the agent's
            # execution-diary; rb-1377's writer-durability concern does not
            # apply here — the reflector is the SOLE canary filer, so a
            # reader-side suppression has no bypass-producer path to miss.
            #
            # POSITIVE-evidence requirement: suppress ONLY when the diary
            # affirmatively shows in-window activity. A MISSING/empty diary
            # makes gap=False too (fail-open), but that means "activity
            # unknown", NOT "agent was active" — suppressing there would drop
            # canaries whenever the diary is absent. _has_window_activity is
            # the positive companion to _has_session_gap: True only when the
            # diary exists AND has >= 1 entry inside the window.
            if (contention_suppress and window_start is not None
                    and _has_window_activity(window_start, window_end,
                                             AGENT_DIR)):
                prio = _goal_priority(goal_id)
                if prio is not None and str(prio).upper() != "HIGH":
                    entry["processed"] = True
                    entry["contention_suppressed"] = True
                    contention_suppressed_count += 1
                    print(f"[streak-break-reflector] selector-contention "
                          f"suppressed canary for {goal_id} (priority={prio}, "
                          f"agent active throughout {elapsed_h}h window — "
                          f"best-effort recurring cadence, rb-257)")
                    continue

        # Resolve aspiration_id AND source. Signal entry may carry both
        # directly (preferred — no lookup cost); fall back to scanning
        # both queues when either is missing. source is required to
        # route the daemon write — _rt.aspirations_add_goal defaults to
        # "world" and silently misroutes agent-queue aspirations otherwise
        # (, ).
        asp_id = entry.get("aspiration_id")
        source = entry.get("source")
        if not (asp_id and source):
            found = _aspiration_for_goal(goal_id)
            if found is not None:
                found_asp, found_source = found
                if not asp_id:
                    asp_id = found_asp
                if not source:
                    source = found_source
        if not asp_id:
            print(f"[streak-break-reflector] WARN: aspiration not found for "
                  f"{goal_id}, skipping", file=sys.stderr)
            entry["processed"] = True
            entry["filing_error"] = "aspiration_not_found"
            continue

        ok, msg = _file_investigate(entry, asp_id, source, args.dry_run)
        if ok:
            entry["processed"] = True
            entry["filed_at"] = datetime.now().isoformat(timespec="seconds")
            filed_count += 1
            print(f"[streak-break-reflector] filed Investigate for {goal_id} "
                  f"on {asp_id}")
        else:
            print(f"[streak-break-reflector] WARN: filing for {goal_id} "
                  f"failed: {msg}", file=sys.stderr)
            entry["processed"] = True
            entry["filing_error"] = msg[:200]

    if entries and not args.dry_run:
        _write_signals(log_path, entries)

    # Pass 2: auto-resolve previously-filed canaries whose source goal has
    # since recovered cadence (). Always runs, independent of
    # whether new signals were processed in pass 1.
    resolved_count, _resolved_ids = _auto_resolve_recovered_canaries(
        args.dry_run)

    print(f"[streak-break-reflector] {filed_count} filed, "
          f"{skipped_count} dedup-skipped, "
          f"{gap_suppressed_count} session-gap-suppressed, "
          f"{contention_suppressed_count} contention-suppressed, "
          f"{basis_suppressed_count} basis-suppressed, "
          + (f"{standing_count} standing-in-home, " if standing_count else "")
          + f"{resolved_count} auto-resolved")
    return 0


if __name__ == "__main__":
    sys.exit(main())
