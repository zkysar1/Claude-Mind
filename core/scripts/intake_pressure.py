#!/usr/bin/env python3
"""intake_pressure.py — the candidate tier's load signal (owner directive 2026-10-28).

world/conventions/goal-intake-management.md §3a. Measures how many days of work
the WORLD queue holds at the fleet's measured completion rate and publishes one
shared reading. Two consumers act on it, and only while it is fresh:

  * gates/intake_route.py — while the state is `pressured`, a NEW goal whose
    origin head is in `park_origins` files as `candidate`, unless it is HIGH
    priority, names the user, or is a resolve goal;
  * groom.py — while `pressured`, a grooming promote of a non-HIGH candidate is
    capped at `promote_cap_under_pressure` per firing; a HIGH one is never capped,
    and neither is a candidate of a relieved focus lane (FOCUS-LANE RELIEF, below).

The §4 starvation fail-safe and the §9 kill-switch drain never read it (I1).

THE MEASURE (active aspirations of the world queue):

  executable   non-recurring `pending` goals that precheck-eval's own _ready()
               calls ready: the definition the starvation fail-safe counts
  completions  non-recurring `completed` goals whose terminal time, read by the
               evictor's own _terminal_dt(), lies inside the last
               aspirations_eviction.age_days x 24 h; live store plus archive,
               one per goal id
  rate         completions / window days
  depth_days   executable / rate   (rate 0: unbounded while executable > 0)

The window IS the eviction horizon on the evictor's own clock, so no goal that
completed inside it can have been evicted yet: the count is uncensored by
construction (guard-7232). The archive adds the goals of an aspiration that
closed inside the window, which a live read no longer holds (guard-1555).

THE STATE (hysteresis):

  depth >= enter_depth_days  ->  pressured
  depth <= exit_depth_days   ->  normal
  otherwise                  ->  the previous fresh reading's state (normal if none)

FOCUS-LANE RELIEF (owner directive 2026-10-29, g-115-13618). The measure above is the
WHOLE world queue, and the framework pile dominates it, so while it read `pressured` it
held the candidates of the lanes the owner boosts exactly as it held everything else.
For a candidate of a focus lane (an aspiration the standing directive names) groom.py
asks focus_verdicts() instead. An OPEN lane is held by its OWN queue, on the same
definitions and the same enter_depth_days as the world's, and only once it also holds
lane_floor executable goals: a lane that completes nothing while it is starved is not
overloaded. A CLOSING lane (a non-empty closing_set) relieves its closing work and nothing
else. Every other candidate stays under the queue-wide brake. A relieved promote still
meets the firing's own cap. Off unless candidate_tier.pressure.focus_lane_relief.enabled
is literally true; it changes no reading, only what groom.py does with one.

FAIL OPEN (I1). current_state() answers `normal`, which is routing exactly as
it was before this module, when pressure is off or the reading is absent,
unreadable, of another schema, failed its controls, was computed under other
thresholds, is dated in the future, or is older than stale_after_hours. It
never raises.

ONE MEASUREMENT FOR THE FLEET. The reading is whole-file JSON at
world/readings/intake-pressure.json, published like the strategic-scan
snapshot: _fileops.locked_modify_json, newest computed_at wins inside the
cycle, and the same newest-wins merge handler in coordination_merge. `ensure`
measures only when the SHARED reading is older than recompute_hours, so the
per-box tick (intake-pressure-tick.sh) costs one measurement per window, not one
per box (rb-100332, guard-2585). Staleness is read from computed_at, never from
mtime (guard-1871). A measurement whose controls fail publishes nothing.

THE BURN METER (owner directive 2026-10-28, the daily queue report). A published
measurement also gives world/readings/burn-meter.jsonl one row per UTC day: the
queue's stocks (queued, parked in the candidate tier, executable), its flows over
the same window (filings, HIGH filings, filings still parked, completions), the
depth and the state. The completion digest shows the last week of rows and the
trend between them, and `report` prints the same. Filings need created_at, which
the compact read drops, so the row reads the FULL live queue, and only when its day
has no row yet: one full read a day for the fleet. Append-only and class (b) in
governed-store-write-classes.md: the date check runs inside the lock on a fresh
read, so two boxes cannot both write one day.

Usage:
  intake_pressure.py status    the state a consumer reads now
  intake_pressure.py measure   measure and print a reading; publish nothing
  intake_pressure.py ensure    publish a fresh reading unless the shared one is
                               younger than recompute_hours  [--force]
  intake_pressure.py report    the burn meter's last rows and their trend  [--days N]
Exit: 0 ok (status, reused, published, disabled, report); 2 nothing published (a
control failed, or an input could not be read or written), or a burn meter that
could not be read whole.
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import math
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _dt import parse_naive_iso  # noqa: E402
from _goal_census import TERMINAL_STATUSES  # noqa: E402
import _focus_scope  # noqa: E402  (a scoped focus lane is measured on its covered goals)

SCHEMA = 1
READING_RELPATH = ("readings", "intake-pressure.json")
BURN_SCHEMA = 1
BURN_RELPATH = ("readings", "burn-meter.jsonl")
# The report's trend span, and the age past which its newest row is stale. A day's
# row lands at the first measurement after midnight UTC (at most recompute_hours plus
# one tick throttle late), so rows of a healthy meter are at most ~31 h apart.
BURN_TREND_DAYS = 7
BURN_STALE_HOURS = 36.0
PRESSURED, NORMAL = "pressured", "normal"
# A peer's clock may run seconds ahead; further ahead than this is a corrupt stamp.
SKEW_TOLERANCE_HOURS = 5.0 / 60.0
# Control: the share of live completed goals with no terminal time. Past it, the
# completion count is a guess, and a guessed rate must not park anything.
UNDATED_SHARE_MAX = 0.10

OFF = {"enabled": False, "park_origins": frozenset()}


def _warn(msg):
    print(f"[intake-pressure] WARN: {msg}", file=sys.stderr)


# --- config -----------------------------------------------------------------

def _positive(block, key):
    v = block[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0:
        raise ValueError(f"{key} must be a positive number, got {v!r}")
    return float(v)


def parse_relief(block):
    """The `focus_lane_relief` sub-block of a usable pressure block: {"enabled": True,
    "lane_floor": n} or {"enabled": False}.

    Only a literal `enabled: true` turns it on. One that is on but cannot be used reads
    OFF with one stderr line and leaves pressure alone: relief is the extension, and the
    queue-wide brake it would lift is the behaviour from before it existed (I1)."""
    if not isinstance(block, dict) or block.get("enabled") is not True:
        return {"enabled": False}
    floor = block.get("lane_floor")
    if isinstance(floor, bool) or not isinstance(floor, int) or floor < 1:
        _warn(f"candidate_tier.pressure.focus_lane_relief.lane_floor must be a positive "
              f"integer, got {floor!r}: relief reads OFF, the queue-wide brake holds as before")
        return {"enabled": False}
    return {"enabled": True, "lane_floor": floor}


def parse_config(tier, eviction):
    """The `pressure` sub-block of a candidate_tier block that is already ON, or OFF.

    Absent, or an `enabled` that is not literally true, reads OFF silently. A block
    that enables pressure but cannot be used reads OFF with one stderr line (I1,
    guard-424): pressure is an extension, so a broken block never takes the base
    tier down with it. The window is aspirations_eviction.age_days, never a second
    knob: it must not outlast the eviction horizon."""
    block = tier.get("pressure") if isinstance(tier, dict) else None
    if not isinstance(block, dict) or block.get("enabled") is not True:
        return dict(OFF)
    try:
        park = block["park_origins"]
        if not isinstance(park, list):
            raise ValueError("park_origins is not a list")
        enter = _positive(block, "enter_depth_days")
        exit_ = _positive(block, "exit_depth_days")
        if not exit_ < enter:
            raise ValueError("exit_depth_days must be below enter_depth_days")
        cap = block["promote_cap_under_pressure"]
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 0:
            raise ValueError(f"promote_cap_under_pressure must be a non-negative integer, got {cap!r}")
        age_days = eviction.get("age_days") if isinstance(eviction, dict) else None
        if isinstance(age_days, bool) or not isinstance(age_days, (int, float)) or not age_days > 0:
            raise ValueError("aspirations_eviction.age_days, the window, is not a positive number")
        return {
            "enabled": True,
            "park_origins": frozenset(str(x) for x in park),
            "enter_depth_days": enter,
            "exit_depth_days": exit_,
            "recompute_hours": _positive(block, "recompute_hours"),
            "stale_after_hours": _positive(block, "stale_after_hours"),
            "promote_cap_under_pressure": cap,
            "window_hours": float(age_days) * 24.0,
            "focus_lane_relief": parse_relief(block.get("focus_lane_relief")),
        }
    except KeyError as e:
        _warn(f"candidate_tier.pressure is missing {e}: pressure reads OFF (I1, fail open)")
    except ValueError as e:
        _warn(f"candidate_tier.pressure cannot be used ({e}): pressure reads OFF (I1, fail open)")
    return dict(OFF)


def load_config(project_root):
    """parse_config over core/config/aspirations.yaml, or OFF. Pressure needs the
    candidate tier itself ON: parking needs a tier to park in."""
    import yaml
    path = Path(project_root) / "core" / "config" / "aspirations.yaml"
    try:
        with open(path, encoding="utf-8") as f:
            doc = yaml.safe_load(f)
    except FileNotFoundError:
        return dict(OFF)
    except Exception as e:  # noqa: BLE001 - OSError, YAMLError, UnicodeDecodeError: all OFF
        _warn(f"{path.name} cannot be read ({type(e).__name__}): pressure reads OFF (I1)")
        return dict(OFF)
    if not isinstance(doc, dict):
        return dict(OFF)
    tier = doc.get("candidate_tier")
    if not isinstance(tier, dict) or tier.get("enabled") is not True:
        return dict(OFF)
    return parse_config(tier, doc.get("aspirations_eviction"))


def meaning(cfg):
    """The thresholds that change what a reading's state MEANS. The two cadences only
    change when a reading expires, so they are absent: a cadence edit must not
    orphan a good reading."""
    return {"enter_depth_days": cfg["enter_depth_days"],
            "exit_depth_days": cfg["exit_depth_days"],
            "window_hours": cfg["window_hours"]}


# --- the measurement (pure) -------------------------------------------------

def next_state(depth_days, previous, cfg):
    """Hysteresis. A depth of None is unbounded: work waits and nothing completes."""
    depth = math.inf if depth_days is None else depth_days
    if depth >= cfg["enter_depth_days"]:
        return PRESSURED
    if depth <= cfg["exit_depth_days"]:
        return NORMAL
    return previous if previous in (PRESSURED, NORMAL) else NORMAL


def _executable(goals, completed_ids, now, ready):
    """Non-recurring `pending` goals that precheck-eval's _ready() calls ready."""
    return sum(1 for g in goals
               if g.get("status") == "pending" and not g.get("recurring")
               and ready(g, completed_ids, now))


def _completions(sources, since, terminal_dt):
    """(done ids, completed_live, undated, from_archive): the non-recurring `completed`
    goals whose terminal time is at or after `since`, once per id. `sources` is
    [(in_archive, aspirations)], the live ones first. completed_live and undated count
    the live goals only; from_archive counts the ids only the archive supplied."""
    done, completed_live, undated, from_archive = set(), 0, 0, 0
    for in_archive, asps in sources:
        for a in asps:
            for g in a.get("goals") or []:
                if (not isinstance(g, dict) or g.get("status") != "completed"
                        or g.get("recurring")):
                    continue
                t = terminal_dt(g)
                if not in_archive:
                    completed_live += 1
                    undated += t is None
                if t is None or t < since or g.get("id") in done:
                    continue
                done.add(g.get("id"))
                from_archive += in_archive
    return done, completed_live, undated, from_archive


def _depth(executable, completions, window_hours):
    """(rate per day, depth in days): executable over the rate, and unbounded (None) at a
    zero rate while work waits."""
    rate = completions / (window_hours / 24.0)
    return rate, (executable / rate if rate > 0 else (None if executable else 0.0))


def _worker_claimable_count(goals, completed_ids, now, claimable, roster):
    """How many of `goals` SOME live worker Body could claim right now ().

    The narrow count the snapshot reports per agent, fleet-wide: a goal counts when
    at least one agent on the roster passes the borrowed `_worker_claimable`
    predicate (the snapshot's own definition — one predicate, one field list).
    `executable` above counts only NON-RECURRING ready goals; this one includes a
    recurring goal once its clock says due, because that is what a worker can pick
    up. A dep completed inside an evicted aspiration is invisible here and reads
    unmet: the count is conservative and never over-reports.

    None, never a false 0, when the predicate could not be borrowed or the roster
    could not be read (guard-3016: an unmeasurable quantity is reported as
    unmeasurable)."""
    try:
        agents = list(roster())
    except Exception:  # noqa: BLE001 - a roster we cannot read is not an empty fleet
        return None
    if not agents:
        return None
    n = 0
    for g in goals:
        if g.get("status") != "pending":
            continue
        if any(claimable(g, a, completed_ids, now) for a in agents):
            n += 1
    return n


def measure(live, archive, *, now, cfg, previous, ready, active, terminal_dt, agent=None,
            worker_claimable=None, roster=None):
    """The reading for one read of the world queue. Pure: the reads and the
    three predicates (precheck-eval's _ready and _active_aspirations, the
    evictor's _terminal_dt) are passed in. `worker_claimable`/`roster` (g-353-13710)
    are the snapshot's borrowed claimable predicate and roster reader; absent, the
    reading reports worker_claimable as None (unmeasured), never 0."""
    act = active(live)
    goals = [g for a in act for g in (a.get("goals") or []) if isinstance(g, dict)]
    completed_ids = {g.get("id") for g in goals if g.get("status") == "completed"}
    executable = _executable(goals, completed_ids, now, ready)
    wc = (_worker_claimable_count(goals, completed_ids, now, worker_claimable, roster)
          if worker_claimable is not None and roster is not None else None)

    since = now - dt.timedelta(hours=cfg["window_hours"])
    done, completed_live, undated, from_archive = _completions(
        ((False, act), (True, archive)), since, terminal_dt)
    rate, depth = _depth(executable, len(done), cfg["window_hours"])
    controls = {
        "read_live": bool(goals),
        "undated_share": not completed_live or undated / completed_live <= UNDATED_SHARE_MAX,
    }
    return {
        "schema": SCHEMA,
        "computed_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "computed_by": agent,
        "scope": "world",
        "config": meaning(cfg),
        "executable": executable,
        "worker_claimable": wc,
        "completed_in_window": len(done),
        "completions_per_day": round(rate, 2),
        "depth_days": None if depth is None else round(depth, 1),
        "previous_state": previous,
        "state": next_state(depth, previous, cfg),
        "controls": controls,
        "controls_pass": all(controls.values()),
        "detail": {"active_aspirations": len(act), "goals_read": len(goals),
                   "completed_live": completed_live, "undated_completed_live": undated,
                   "completed_in_window_from_archive": from_archive},
    }


# --- focus-lane relief () -----------------------------------------

#: the closing protocol's escape line, written on the work that unblocks a set member
_UNBLOCKS_RE = re.compile(
    r"WHICH CLOSING-SET OUTCOME THIS UNBLOCKS:\s*([A-Za-z0-9-]+)\s+outcome\s+\d+\b", re.I)


def closing_work(asp, goal):
    """Whether `goal` is closing work of its aspiration's frozen closing_set: a member, or
    a goal whose title or description carries the closing protocol's escape line naming a
    member. Narrower than the daemon's file-time check (aspirations_write
    _closing_lane_routing), which accepts any well-formed escape line: that one asks
    whether the line was written, this one whether the goal unblocks the set, so the goal
    it names must be IN the set. Under-matching is the safe direction (guard-2860)."""
    closing = asp.get("closing_set")
    if not isinstance(closing, list) or not closing:
        return False
    members = {str(m) for m in closing}
    if goal.get("id") in members:
        return True
    named = {m.lower() for m in members}  # the daemon's escape line is re.I, ids included
    text = " ".join(str(goal.get(k) or "") for k in ("title", "description"))
    return any(m.group(1).lower() in named for m in _UNBLOCKS_RE.finditer(text))


def focus_verdicts(lanes, live, *, now, cfg, ready, active, terminal_dt, scope=None):
    """{lane id: verdict} for each of `lanes` that is an active aspiration of `live`;
    A lane `scope` names (strategic_focus asp-NNN[tag:x], _focus_scope) is measured on the
    goals its scope covers, and its verdict carries `scope_tags` so the caller relieves only
    those goals' candidates.
    {} while relief is off. Pure, like measure(). A verdict is what a candidate of that
    lane is judged on:

      closing  {"kind": "closing", "relieved": True, "why"}: the frozen set cannot
               deepen, so relieves() lets the lane's closing work past and nothing else;
      open     {"kind": "open", "relieved", "executable", "depth_days", "lane_floor",
               "why"}: the lane's OWN queue on measure()'s definitions. Readiness still
               resolves against the completed goals of every active aspiration, because a
               dependency may live in another lane. Relieved while the lane holds fewer
               than lane_floor executable goals (starved: depth is unbounded at a zero
               rate, and a lane that completes nothing is not overloaded) or while its
               depth is under enter_depth_days. Held only when it is full AND deep.

    The live read is a lane's whole completion record while the aspiration is active (the
    window is the eviction horizon), so no archive is read."""
    relief = cfg.get("focus_lane_relief") or {}
    if not relief.get("enabled"):
        return {}
    act = active(live)
    by_id = {a.get("id"): a for a in act}
    completed_ids = {g.get("id") for a in act for g in (a.get("goals") or [])
                     if isinstance(g, dict) and g.get("status") == "completed"}
    since = now - dt.timedelta(hours=cfg["window_hours"])
    floor, enter = relief["lane_floor"], cfg["enter_depth_days"]
    out = {}
    for lane in sorted(set(lanes)):
        asp = by_id.get(lane)
        if asp is None:
            continue
        want = sorted((scope or {}).get(lane) or ())
        closing = asp.get("closing_set")
        if isinstance(closing, list) and closing:
            out[lane] = {"lane": lane, "kind": "closing", "relieved": True,
                         "why": f"closing lane ({len(closing)} in its frozen set): "
                                f"its closing work promotes"}
            if want:
                out[lane]["scope_tags"] = want
            continue
        goals = [g for g in (asp.get("goals") or []) if isinstance(g, dict)]
        if want:
            goals = [g for g in goals
                     if _focus_scope.covers(lane, g.get("tags"), {lane}, {lane: set(want)})]
            asp = dict(asp, goals=goals)
        executable = _executable(goals, completed_ids, now, ready)
        done = _completions(((False, [asp]),), since, terminal_dt)[0]
        depth = _depth(executable, len(done), cfg["window_hours"])[1]
        if depth is not None:
            depth = round(depth, 1)  # ONE number: the verdict, depth_days and the note read it
        shown = "unbounded" if depth is None else f"{depth:.1f} days"
        if executable < floor:
            relieved, why = True, f"starved: {executable} executable goals, under lane_floor {floor}"
        elif depth is not None and depth < enter:
            relieved, why = True, f"its own queue is {shown} deep, under {enter:g} days"
        else:
            relieved, why = False, (f"its own queue is deep: {executable} executable goals, "
                                    f"{shown} (lane_floor {floor}, threshold {enter:g} days)")
        out[lane] = {"lane": lane, "kind": "open", "relieved": relieved,
                     "executable": executable,
                     "depth_days": depth, "lane_floor": floor, "why": why}
        if want:
            out[lane]["scope_tags"] = want
    return out


def relieves(verdict, asp, goal):
    """Whether `verdict` (one of focus_verdicts') lets this candidate of aspiration `asp`
    past the queue-wide brake: an open lane's verdict covers all its candidates, a closing
    lane's only its closing work. A HIGH goal is never capped, so nothing relieves it."""
    if (not verdict or not verdict.get("relieved")
            or str(goal.get("priority") or "").upper() == "HIGH"):
        return False
    want = verdict.get("scope_tags")
    lane = asp.get("id")
    if want and not _focus_scope.covers(lane, goal.get("tags"), {lane}, {lane: set(want)}):
        return False  # a scoped lane relieves only the goals its scope covers
    return closing_work(asp, goal) if verdict["kind"] == "closing" else True


def reading_state(doc, now, cfg, max_age_hours):
    """(VALID | STALE | INVALID, reason, age_hours) of a published reading."""
    if not isinstance(doc, dict):
        return "INVALID", "not a JSON object", None
    if doc.get("schema") != SCHEMA:
        return "INVALID", f"schema {doc.get('schema')!r} != {SCHEMA}", None
    t = parse_naive_iso(doc.get("computed_at"))
    if t is None:
        return "INVALID", "computed_at missing or unparseable", None
    if doc.get("controls_pass") is not True:
        return "INVALID", "its controls did not all pass", None
    if doc.get("config") != meaning(cfg):
        return "INVALID", "computed under other thresholds than the current config", None
    if doc.get("state") not in (PRESSURED, NORMAL):
        return "INVALID", f"state {doc.get('state')!r} is not a state", None
    age = (now - t).total_seconds() / 3600.0
    if age < -SKEW_TOLERANCE_HOURS:
        return "INVALID", f"dated {-age:.2f}h in the future", age
    if age >= max_age_hours:
        return "STALE", f"age {age:.1f}h >= {max_age_hours:g}h", age
    return "VALID", f"age {age:.1f}h < {max_age_hours:g}h", age


# --- the shared reading -----------------------------------------------------

def reading_path(world_dir):
    return Path(world_dir).joinpath(*READING_RELPATH)


def read_reading(world_dir):
    """(document or None, problem or None). The local copy is refreshed from the
    store of record first (guard-1139); when the refresh fails the local copy is
    still read, and the problem says so."""
    path = reading_path(world_dir)
    problem = None
    try:
        from storage_backend import get_backend
        get_backend().refresh(path)
    except Exception as e:  # noqa: BLE001 - a store we cannot reach is reported, never raised
        if not isinstance(e, FileNotFoundError):  # an absent object is an empty reading, not a failure
            problem = f"refresh failed ({type(e).__name__})"
            try:  # report, never raise — see note_swallowed_backend_error ()
                from storage_backend import note_swallowed_backend_error
                note_swallowed_backend_error("refresh", path, e)
            except Exception:
                pass
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, problem or "no reading"
    except OSError as e:
        return None, f"reading unreadable ({type(e).__name__})"
    try:
        return json.loads(raw.decode("utf-8-sig")), problem
    except (ValueError, UnicodeDecodeError):
        return None, "reading is not valid JSON"


def current_state(world_dir, cfg, now=None):
    """What a consumer acts on: {"state", "reason", ...}. NORMAL unless a VALID
    reading younger than stale_after_hours says otherwise. Never raises (I1)."""
    if not cfg.get("enabled"):
        return {"state": NORMAL, "reason": "pressure is off"}
    try:
        now = now or dt.datetime.now()
        doc, problem = read_reading(world_dir)
        if doc is None:
            return {"state": NORMAL, "reason": problem}
        verdict, why, _age = reading_state(doc, now, cfg, cfg["stale_after_hours"])
        if verdict != "VALID":
            return {"state": NORMAL, "reason": f"reading {verdict.lower()}: {why}"}
        return {"state": doc["state"], "reason": why + (f"; {problem}" if problem else ""),
                "depth_days": doc.get("depth_days"), "computed_at": doc.get("computed_at"),
                "completions_per_day": doc.get("completions_per_day")}
    except Exception as e:  # noqa: BLE001 - a consumer must never fail on this (I1)
        return {"state": NORMAL, "reason": f"pressure read raised {type(e).__name__}"}


def publish(path, reading, cfg, clock=dt.datetime.now):
    """Install `reading` unless a peer landed one at least as new while we measured:
    newest computed_at wins, as in the merge handler. Returns (outcome, winner).
    The peer is judged by the clock at write time, not when the measurement began."""
    import _fileops

    verdict = {}

    def modifier(current):
        if (isinstance(current, dict)
                and reading_state(current, clock(), cfg, cfg["recompute_hours"])[0] == "VALID"
                and str(current.get("computed_at")) >= reading["computed_at"]):
            verdict["outcome"], verdict["doc"] = "REUSED-PEER", current
            return current
        verdict["outcome"], verdict["doc"] = "COMPUTED", reading
        return reading

    try:
        _fileops.locked_modify_json(path, modifier, initial={})
    except ValueError:
        # The file is not JSON (torn or hand-edited); locked_modify_json cannot read
        # past it and a reading is regenerable, so the new one replaces it.
        verdict["outcome"], verdict["doc"] = "COMPUTED", reading
        _fileops.locked_write_json(path, reading)
    return verdict["outcome"], verdict["doc"]


# --- the burn meter ----------------------------------------------------------

def burn_row(reading, live, archive, *, now, window_hours, active):
    """The burn meter's row for one day. Pure. `reading` is the measurement just
    published, `live` the FULL live read (the compact one carries no created_at) and
    `archive` the archived aspirations the measurement read.

      queued   non-recurring goals of active aspirations that are neither terminal
               nor parked in the candidate tier
      parked   the same goals with status `candidate`
      filed    non-recurring goals whose created_at lies inside the window, live plus
               archive, one per id with the live record winning (guard-3523); the
               window is the measurement's, and uncensored for the same reason its
               completions are: a goal created inside it cannot have been evicted yet

    The filings are None, never 0, when more than UNDATED_SHARE_MAX of the live goals
    carry no created_at: a compact read in the full read's place would otherwise
    report a quiet queue (guard-2298)."""
    live_goals = [g for a in active(live) for g in (a.get("goals") or [])
                  if isinstance(g, dict) and not g.get("recurring")]
    open_goals = [g for g in live_goals if g.get("status") not in TERMINAL_STATUSES]
    parked = sum(1 for g in open_goals if g.get("status") == "candidate")
    undated = sum(1 for g in live_goals if parse_naive_iso(g.get("created_at")) is None)
    dated = bool(live_goals) and undated / len(live_goals) <= UNDATED_SHARE_MAX

    by_id = {}
    for asps in (archive, active(live)):
        for a in asps:
            for g in a.get("goals") or []:
                if isinstance(g, dict) and g.get("id") and not g.get("recurring"):
                    by_id[g["id"]] = g
    since = now - dt.timedelta(hours=window_hours)
    filed = []
    for g in by_id.values():
        t = parse_naive_iso(g.get("created_at"))
        if t is not None and t >= since:
            filed.append(g)
    high = [g for g in filed if str(g.get("priority") or "").upper() == "HIGH"]
    still_parked = [g for g in filed if g.get("status") == "candidate"]

    def per_day(n):
        return round(n / (window_hours / 24.0), 2) if dated else None

    return {
        "schema": BURN_SCHEMA,
        "date": reading["computed_at"][:10],
        "computed_at": reading["computed_at"],
        "computed_by": reading.get("computed_by"),
        "window_hours": window_hours,
        "queued": len(open_goals) - parked,
        "parked": parked,
        "executable": reading["executable"],
        # : the narrow claimable count, carried straight from the reading.
        # .get() so a reading predating the column (schema 1, key absent) renders the
        # row without it rather than KeyError; a None reads as unmeasured, never 0.
        "worker_claimable": reading.get("worker_claimable"),
        "filed_per_day": per_day(len(filed)),
        "filed_high_per_day": per_day(len(high)),
        "filed_still_parked_per_day": per_day(len(still_parked)),
        "completions_per_day": reading["completions_per_day"],
        "depth_days": reading["depth_days"],
        "state": reading["state"],
        "detail": {"live_goals": len(live_goals), "undated_live": undated,
                   "filed_in_window": len(filed) if dated else None},
    }


# The keys a reader may index without a check: read_burn drops a row lacking one.
# worker_claimable is deliberately NOT a required key: it is additive (),
# so a row from a pre-column reading still validates, and readers treat its absence
# as unmeasured rather than zero.
BURN_KEYS = ("date", "computed_at", "window_hours", "queued", "parked", "executable",
             "filed_per_day", "filed_high_per_day", "filed_still_parked_per_day",
             "completions_per_day", "depth_days", "state")


def burn_path(world_dir):
    return Path(world_dir).joinpath(*BURN_RELPATH)


def read_burn(world_dir):
    """(rows, problem or None, read_ok). The local copy is refreshed from the store of
    record first, as read_reading's is. read_ok is False only when the file exists
    and could not be read whole: a meter that has not written its first row is
    empty, not failed."""
    path = burn_path(world_dir)
    problem = None
    try:
        from storage_backend import get_backend
        get_backend().refresh(path)
    except Exception as e:  # noqa: BLE001 - a store we cannot reach is reported, never raised
        if not isinstance(e, FileNotFoundError):  # an absent object is an empty reading, not a failure
            problem = f"refresh failed ({type(e).__name__})"
            try:  # report, never raise — see note_swallowed_backend_error ()
                from storage_backend import note_swallowed_backend_error
                note_swallowed_backend_error("refresh", path, e)
            except Exception:
                pass
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return [], problem or "no rows yet", True
    except (OSError, UnicodeDecodeError) as e:
        return [], f"unreadable ({type(e).__name__})", False
    rows, bad = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if (isinstance(row, dict) and row.get("schema") == BURN_SCHEMA
                and all(k in row for k in BURN_KEYS)):
            rows.append(row)
        else:
            bad += 1
    if bad:
        problem = "; ".join(p for p in (problem, f"{bad} unusable line(s)") if p)
    return rows, problem, not bad


def burn_report(rows, now, days=BURN_TREND_DAYS):
    """What the rows say. Pure. One row per date (its earliest computed_at, so a
    union that kept two rows of one day cannot count it twice), the rows of the last
    `days` days, and the change per day between the first and the last of them,
    measured over their own computed_at span (guard-3812). A negative
    queued_change_per_day is a queue that shrinks; eta_days is how long the queued
    goals last at that rate, and None when they do not shrink."""
    first = {}
    for r in rows:
        t = parse_naive_iso(r.get("computed_at"))
        if t is not None and r.get("date") and (r["date"] not in first or t < first[r["date"]][0]):
            first[r["date"]] = (t, r)
    series = [first[d] for d in sorted(first)]
    recent = [(t, r) for t, r in series if t >= now - dt.timedelta(days=days)]
    report = {"rows": [r for _t, r in recent], "latest": None, "age_hours": None,
              "stale": None, "span_days": None, "queued_change_per_day": None,
              "parked_change_per_day": None, "eta_days": None}
    if not series:
        return report
    age = (now - series[-1][0]).total_seconds() / 3600.0
    report.update(latest=series[-1][1], age_hours=round(age, 1), stale=age > BURN_STALE_HOURS)
    if len(recent) >= 2:
        (t0, r0), (t1, r1) = recent[0], recent[-1]
        span = (t1 - t0).total_seconds() / 86400.0
        if span > 0:
            queued = (r1["queued"] - r0["queued"]) / span
            report.update(span_days=round(span, 1), queued_change_per_day=round(queued, 1),
                          parked_change_per_day=round((r1["parked"] - r0["parked"]) / span, 1),
                          eta_days=round(r1["queued"] / -queued, 1) if queued < 0 else None)
    return report


class _DayRecorded(Exception):
    """The allocator's in-lock read found the day's row: a peer wrote it first."""


def record_day(world_dir, reading, *, archive, now, window_hours, active, fetch_full):
    """Append the day's row unless the day has one. Returns the outcome and never
    raises: the reading is published either way, and a missing day shows in the
    report as a gap. The full read (40 MB, about 2 s, measured 2026-10-28) runs only
    when the local check finds no row for the day."""
    day = reading["computed_at"][:10]
    rows, _problem, _ok = read_burn(world_dir)
    if any(r.get("date") == day for r in rows):
        return "EXISTS"
    try:
        row = burn_row(reading, fetch_full(), archive, now=now,
                       window_hours=window_hours, active=active)
        import _fileops

        def build(items):
            # The check that counts: inside the lock, on the allocator's fresh read.
            if any(isinstance(i, dict) and i.get("date") == day for i in items):
                raise _DayRecorded(day)
            return row
        _fileops.locked_append_jsonl_with_allocator(burn_path(world_dir), build)
    except _DayRecorded:
        return "EXISTS"
    except (Exception, SystemExit) as e:  # noqa: BLE001 - a missed day is a visible gap, not a failed tick
        return f"ERROR: {type(e).__name__}: {str(e)[:160]}"
    return "RECORDED"


# --- the store reads and the borrowed predicates ----------------------------

def _load(filename, name):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def predicates():
    """(ready, active, terminal_dt), borrowed from their owners so each stays one
    definition: the starvation fail-safe's readiness and active filter, and the
    evictor's clock."""
    pre = _load("precheck-eval.py", "precheck_eval_for_intake_pressure")
    evict = _load("aspirations-evict-completed.py", "evictor_for_intake_pressure")
    return pre._ready, pre._active_aspirations, evict._terminal_dt


def _borrow_worker_claimable():
    """(claimable, roster) for the  count, borrowed from the snapshot
    so the worker-claimable definition stays ONE. None when the module cannot be
    loaded: measure() then reports the count unmeasured rather than raising (I1)."""
    try:
        snap = _load("fleet-capacity-snapshot.py", "fcs_for_intake_pressure")
        return snap._worker_claimable, snap.get_active_agents
    except Exception:  # noqa: BLE001 - a module we cannot load is not a zero claimable count
        return None, None


def _asps(data):
    items = data.get("aspirations") if isinstance(data, dict) else data
    return [a for a in (items or []) if isinstance(a, dict)]


def fetch_world():
    """(live active aspirations, archived aspirations) through the daemon."""
    import _rt
    live = _rt.tolerant_decode_aggregate(
        "world", _rt.aspirations_read(source="world", active_compact=True))
    archive = _rt.tolerant_decode_aggregate(
        "world", _rt.aspirations_read(source="world", archive=True))
    return _asps(live), _asps(archive)


def fetch_world_full():
    """The live active aspirations with every goal field, for the burn meter's
    filings. Measured 2026-10-28: 0 of 5,418 compact goals carry created_at, and
    5,417 full ones do."""
    import _rt
    return _asps(_rt.tolerant_decode_aggregate(
        "world", _rt.aspirations_read(source="world", active=True)))


def ensure(project_root, world_dir, *, force=False, dry_run=False, now=None,
           fetch=fetch_world, borrow=predicates, fetch_full=fetch_world_full, agent=None):
    """(result, exit code). Measures unless the shared reading is VALID within
    recompute_hours (or `force`), and publishes unless `dry_run`. A measurement that
    this box publishes also gives the burn meter the day's row, if it has none."""
    cfg = load_config(project_root)
    if not cfg["enabled"]:
        return {"outcome": "DISABLED", "reason": "candidate tier or its pressure block is off"}, 0
    now = now or dt.datetime.now()
    doc, problem = read_reading(world_dir)
    if doc is not None and not (force or dry_run):
        verdict, why, _age = reading_state(doc, now, cfg, cfg["recompute_hours"])
        if verdict == "VALID":
            return {"outcome": "REUSED", "reason": why, "state": doc["state"],
                    "depth_days": doc.get("depth_days"),
                    "computed_at": doc.get("computed_at")}, 0
    previous = NORMAL
    if doc is not None and reading_state(doc, now, cfg, cfg["stale_after_hours"])[0] == "VALID":
        previous = doc["state"]
    try:
        live, archive = fetch()
        ready, active, terminal_dt = borrow()
        claimable, roster = _borrow_worker_claimable()
        reading = measure(live, archive, now=now, cfg=cfg, previous=previous, ready=ready,
                          active=active, terminal_dt=terminal_dt, agent=agent,
                          worker_claimable=claimable, roster=roster)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - a crash is not a zero: nothing is published
        return {"outcome": "ERROR", "reason": f"{type(e).__name__}: {str(e)[:200]}"}, 2
    if not reading["controls_pass"]:
        failed = sorted(k for k, ok in reading["controls"].items() if not ok)
        return {"outcome": "NOT-PUBLISHED", "reason": "controls failed: " + ", ".join(failed),
                "reading": reading}, 2
    if dry_run:
        return {"outcome": "MEASURED", "reason": "dry run: nothing published",
                "reading": reading}, 0
    try:
        outcome, winner = publish(reading_path(world_dir), reading, cfg)
    except Exception as e:  # noqa: BLE001 - the measurement stands; it is just not shared
        return {"outcome": "NOT-PUBLISHED",
                "reason": f"publish failed: {type(e).__name__}: {str(e)[:160]}",
                "reading": reading}, 2
    out = {"outcome": outcome, "reading": winner}
    if outcome == "COMPUTED":
        out["burn_meter"] = record_day(world_dir, reading, archive=archive, now=now,
                                       window_hours=cfg["window_hours"], active=active,
                                       fetch_full=fetch_full)
    return out, 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="the state a consumer reads now")
    sub.add_parser("measure", help="measure and print a reading; publish nothing")
    ens = sub.add_parser("ensure", help="publish a fresh reading unless the shared one is "
                                        "younger than recompute_hours")
    ens.add_argument("--force", action="store_true", help="measure even when it is")
    rep = sub.add_parser("report", help="the burn meter's last rows and their trend")
    rep.add_argument("--days", type=int, default=BURN_TREND_DAYS,
                     help=f"how many days of rows (default {BURN_TREND_DAYS})")
    args = ap.parse_args(argv)

    import _paths
    root, world = _paths.PROJECT_ROOT, _paths.WORLD_DIR
    if world is None:
        print(json.dumps({"outcome": "ERROR", "reason": "no world directory resolved"}))
        return 2
    if args.cmd == "status":
        print(json.dumps(current_state(world, load_config(root)), indent=2))
        return 0
    if args.cmd == "report":
        rows, problem, read_ok = read_burn(world)
        report = burn_report(rows, dt.datetime.now(), days=args.days)
        report.update(problem=problem, read_ok=read_ok)
        print(json.dumps(report, indent=2))
        return 0 if read_ok else 2
    out, rc = ensure(root, world, force=getattr(args, "force", False),
                     dry_run=args.cmd == "measure",
                     agent=getattr(_paths, "AGENT_NAME", None))
    # ensure is the tick's call: one line per pass in intake-pressure-tick.log.
    print(json.dumps(out, indent=None if args.cmd == "ensure" else 2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
