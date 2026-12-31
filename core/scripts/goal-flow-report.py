#!/usr/bin/env python3
"""goal-flow-report.py — how goals enter, move through and leave the world queue, per window.

For the whole world queue and for the strategic-focus lanes, over each window (default 1h,
24h and 7d) and against the window just before it:

  added      non-recurring goals whose created_at (created_date, for a record with no created_at)
             lies in the window (live plus archive, one record per id, the live non-superseded
             copy winning), split by the tier they were FILED into (candidate or committed), by
             priority HIGH, by origin head and by agent
  promoted   §5 ledger rows candidate -> pending, by promoter (a groomer, the starvation
             fail-safe, the kill-switch drain, the priority door) and by necessity class
  demoted    §5 ledger rows pending -> candidate (groom.py demote)
  closed     candidate rows merged or closed moot, and committed goals that ended skipped,
             expired or superseded (a rehome's pointer is a move, not an end, and is not counted)
  completed  non-recurring goals completed in the window; recurring runs are counted apart
  inflow     committed inflow = added committed + promoted, split by origin bucket:
               exempt     a lane the routing gate never parks (exempt_origins: owner,
                          blocker, alert, review, decomposition)
               tier       an origin the routing gate parks by name (candidate_origins)
               other      any other head. Until 2026-12-26 the routing gate committed these
                          unread; it parks them now, so one that commits is HIGH or a new
                          aspiration's seed
             and by DOOR, the path a goal took into the committed queue. Filed: user and
             detection (_goal_source.infer; user is read before exempt, which holds every owner
             head; user_unproven when the add path's owner_ask_provenance shows nothing behind
             the owner label, _goal_source.owner_label_unproven), exempt, resolve, receipt
             (an inline-fix Maintain), continuation or carrier
             (residual:<goal>, or decomposition:<goal> whose parent does not read decomposed:
             continuation when the parent entered through a vetted door, carrier when its door
             was unvetted or the parent cannot be read),
             high (any other head filed HIGH, the filer's own word), tier_other, fail_open (not
             HIGH either: a new aspiration's seed, a successor: of the owner's ask, or a box still
             on the gate before 2026-12-26).
             Promoted: groomer,
             starvation (the §4 fail-safe with the reason its note names: a NECESSITY line or
             PRIORITY HIGH), starvation_unreasoned (the same stamp with no reason), intake (the
             candidate-intake lane, oldest first), drain, priority-raise, claimed (a free-form
             promoted_by), bare (a raw status write). `unvetted` is the inflow through
             UNVETTED_DOORS, the doors no second reader stands behind, and `unvetted_by_door`
             names them: the scope-creep indicator this report exists for. The bucket reads the
             filer's label and the door reads what happened, so a carrier filed under
             decomposition: is exempt by bucket and unvetted by door (UNVETTED_DEF 6 reads an
             interactive session's owner label that quotes nothing the owner typed as
             user_unproven, 2026-12-26; 5 reads a
             starvation stamp as vetted only beside its reason, g-353-13767; 4 reads a carrier
             whose parent entered through a vetted door as continuation, g-115-16777; 3 added
             user_unproven, P7 2026-11-30; 2 named the doors and booked every carrier unvetted;
             definition 1 counted every non-exempt filing plus a groomer promote naming no class)

plus a snapshot of the queue now (committed open, candidates, the shared intake-pressure
reading) and `reverted`: goals a promote row moved to pending that read candidate again with no
later row (the rb-101414 class; the cause is g-115-12186's).

The snapshot also holds the stocks the equilibrium metrics read at a window boundary (section 10 of
goal-intake-management.md), as they stood when the row was taken, for the world and for the focus
lanes, over active aspirations:
  pending_incl_recurring  every goal of status pending, recurring ones included (the day-21
                          instrument's pending side; committed_open leaves recurring goals out and
                          adds in-progress and blocked ones, so it is not that stock)
  untouched_candidates    candidates with NO keep/shelve/demote ledger row (groom.py ledger_touches,
                          g-353-13708). The day-21 definition read the goal field groom_touched_at,
                          which keep verdicts stopped writing on 2026-11-23 (g-115-12913): the field
                          is counted as touched when present, the ledger rows as touched too, so a
                          candidate is untouched only under both readings. The untouched_definition
                          header key states the definition this run used.
  oldest_untouched_days   the age of the oldest of them by created_at, which metric (d) holds to a
                          14-day bar; None when there is none

Why the filed tier is read from the ledger: a goal's status is where it is NOW. The earliest §5
row for a goal says where it started: a row from candidate means it was filed (or parked) in the
tier, a demote row from pending means it was filed committed. With no row, the status is still
the filing status.

A WINDOW LONGER THAN THE EVICTION AGE IS CENSORED. A goal leaves the live list
aspirations_eviction.age_days after it closes and is kept nowhere queryable by id
(aspirations-evict-completed.py, "WHERE THE RECORDS GO"), so completions, drops and the filings
that have since closed are invisible past that age. Such a window says `censored: true`; its
ledger moves (promote, demote, merge, close) stay complete, because the §5 ledger is permanent.
That is why --record exists: one row per run in world/readings/goal-flow.jsonl keeps the short
windows as a series, and the series is the before/after baseline a long window cannot be.

Stateless apart from --record: every number is recomputed from the store of record and the
ledger, so a missed hour loses nothing. Exit 0 with a report, 2 when the store cannot be read
(never a zero report in its place, guard-2298).

--ledger prints the fixed first line of a sprint plan's decisions post (g-353-59). Its created and
completed are the SUM OF THE RECORDED DAILY WINDOWS over the week (one --record row per day, tiled
backward from now), because the live 7d window is censored past the eviction age and undercounts
completions. Its net flow is the CHANGE IN THE OPEN STOCK (committed open plus candidates) between
the recorded row nearest a week ago and now: created minus closed over the week, read off the stock
because the stock is never censored. A committed-only net would leave out the goals parked in the
same week. It says how many of the seven daily rows it found and never prints a number for a week it
could not read.

--at INSTANT reads the series back at a window boundary and nothing else (the goal stores are not read): the row
nearest the instant, its lag in minutes, the rows either side of it, and which of the three stocks above
that row did not record (a row written before they existed has none of them). A row's ts is when its
stocks were read, so a boundary reading is the row nearest the boundary and never a count taken later.
With no row within 90 minutes it answers found: false and exits 2: a gap in the series is an unread,
not a zero.
"""

import argparse
import datetime as dt
import json
import re
import sys
from collections import Counter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _dt import parse_naive_iso  # noqa: E402
import _focus_scope  # noqa: E402  (the focus scope covers the goals the selector boosts)

TERMINAL_DROP = ("skipped", "expired", "superseded")
OPEN_COMMITTED = ("pending", "in-progress", "blocked")
# : the verdicts whose ledger rows count as a grooming touch (groom.py ledger_touches
# reads keep, shelve and demote). The legacy groom_touched_at field is read alongside them.
TOUCH_VERDICTS = ("keep", "shelve", "demote")
UNTOUCHED_DEFINITION = ("no keep/shelve/demote ledger row and no legacy groom_touched_at "
                        "(groom.py ledger_touches, g-353-13708)")
NECESSITY_RE = re.compile(r"NECESSITY ([a-z]+) cites")
UNCAPPED = {"starvation-failsafe": "starvation", "kill-switch-drain": "drain",
            "priority-raise": "priority-raise"}
GROOM_NOTE_RE = re.compile(r"GROOM promote\b")
# : the starvation stamp is not its own reason. Its promote reads vetted only beside the
# reason precheck-eval.py writes on the companion (a NECESSITY line, or PRIORITY HIGH); the
# candidate-intake lane rides the same stamp and opens its companion with INTAKE_NOTE_RE.
STARVATION_HIGH_RE = re.compile(r"^PRIORITY HIGH$", re.M)
INTAKE_NOTE_RE = re.compile(r"INTAKE candidate-intake:")
UNVETTED_DOORS = frozenset({"carrier", "high", "tier_other", "fail_open",   # filed
                            "user_unproven",
                            "bare", "claimed", "priority-raise",             # promoted
                            "starvation_unreasoned", "intake"})
# Origin heads of a carrier (a goal filed to carry undone work). One filed as a candidate is
# "parked": a free-text follow-up that reaches the committed queue only through the groomer.
CARRIER_HEADS = frozenset({"residual", "decomposition"})
# 3 is P7's user_unproven door (2026-11-30). 4 is 's continuation reading (a carrier
# whose parent entered through a vetted door), which reached main after P7. 5 is 's
# starvation reading (the stamp vetted only beside its reason; intake its own unvetted door). 6 is
# the owner label an interactive session wrote over a goal that quotes nothing the owner typed.
UNVETTED_DEF = 6      # bump when the unvetted reading changes; every recorded row carries it
DEFAULT_WINDOWS = ("1h", "24h", "7d")
TOP = 8
# Judged on the committed goals alone since 2026-12-26: a parked idea is no commitment (owner: "the
# ideas should still go to parked and not committed"), so the parked pile grows and has no target.
LEDGER_TARGET = 20   # the weekly net committed growth the owner wants ( dialectic addendum)
LEDGER_ALARM = 100   # past this, sustained, intake outruns throughput


def parse_window(text):
    m = re.fullmatch(r"(\d+)([hd])", text.strip())
    if not m:
        raise argparse.ArgumentTypeError(f"window {text!r} is not like 1h, 24h or 7d")
    n = int(m.group(1))
    return text, dt.timedelta(hours=n if m.group(2) == "h" else 24 * n)


def head(goal):
    return str(goal.get("origin_signal") or "").split(":")[0].strip() or "(none)"


def bucket(h, cfg):
    if h in cfg["exempt"]:
        return "exempt"
    if h in cfg["tier"]:
        return "tier"
    return "other"


def load_tier_config(project_root):
    """The routing gate's origin lists, read from the same config block it reads, and the
    eviction age that bounds an uncensored window."""
    import yaml
    with open(Path(project_root) / "core" / "config" / "aspirations.yaml", encoding="utf-8") as f:
        doc = yaml.safe_load(f) or {}
    block = doc.get("candidate_tier") or {}
    age = (doc.get("aspirations_eviction") or {}).get("age_days")
    return {"enabled": block.get("enabled") is True,
            "exempt": set(block.get("exempt_origins") or ()),
            "tier": set(block.get("candidate_origins") or ()),
            "eviction_age": dt.timedelta(days=age) if isinstance(age, (int, float)) and age > 0
            else None}


def index_goals(live, archive):
    """{id: (aspiration id, goal)}: one record per id, the live non-superseded copy winning
    over an archive copy and over a rehome's superseded pointer."""
    out = {}
    for asps in (archive, live):
        for a in asps:
            for g in a.get("goals") or []:
                if not isinstance(g, dict) or not g.get("id"):
                    continue
                prior = out.get(g["id"])
                if (prior is not None and g.get("status") == "superseded"
                        and prior[1].get("status") != "superseded"):
                    continue
                out[g["id"]] = (a.get("id"), g)
    return out


def ledger_by_goal(rows):
    by = {}
    for r in rows:
        ts = parse_naive_iso(r.get("ts"))
        if ts is None or not r.get("goal_id"):
            continue
        by.setdefault(r["goal_id"], []).append((ts, r))
    for v in by.values():
        v.sort(key=lambda x: x[0])
    return by


def filed_tier(goal, rows):
    """Where the goal was filed: candidate or committed (see the module docstring)."""
    for _ts, r in rows or ():
        frm = (r.get("evidence") or {}).get("from")
        if frm:
            return "candidate" if frm == "candidate" else "committed"
    return "candidate" if goal.get("status") == "candidate" else "committed"


def promoter(row):
    """Who moved a candidate to pending: an uncapped door, by its stamp; the groomer (a necessity
    class, or its GROOM note alone for a HIGH goal, which names no class); claimed (a free-form
    promoted_by that nothing verifies); bare (a raw status write: no stamp, no class, no note).
    A starvation stamp splits three ways on its companion (g-353-13767): intake (the
    candidate-intake lane), starvation (a NECESSITY line or PRIORITY HIGH), starvation_unreasoned."""
    ev = row.get("evidence") or {}
    by = ev.get("promoted_by")
    if by == "starvation-failsafe":
        note = str(ev.get("progress_note") or "")
        if INTAKE_NOTE_RE.match(note):
            return "intake"
        if necessity(row) or STARVATION_HIGH_RE.search(note):
            return "starvation"
        return "starvation_unreasoned"
    if by in UNCAPPED:
        return UNCAPPED[by]
    if by:
        return "claimed"
    if necessity(row) or GROOM_NOTE_RE.search(str(ev.get("progress_note") or "")):
        return "groomer"
    return "bare"


def necessity(row):
    m = NECESSITY_RE.search(str((row.get("evidence") or {}).get("progress_note") or ""))
    return m.group(1) if m else None


def _parent_status(goal, goals):
    """The status of the goal its origin names (decomposition:<goal-id>), None when unread."""
    tail = str(goal.get("origin_signal") or "").split(":", 1)[-1].split()
    hit = goals.get(tail[0]) if tail else None
    return hit[1].get("status") if hit else None


def _parent_ref(goal, goals):
    """(parent id, (asp, parent goal) or None) for the goal its origin names (residual:<id>,
    decomposition:<id>), or (None, None) when the origin names none."""
    tail = str(goal.get("origin_signal") or "").split(":", 1)[-1].split()
    return (tail[0], goals.get(tail[0])) if tail else (None, None)


def parent_door(goal, goals, cfg, ledger, seen):
    """The door the goal named by this goal's origin entered the committed tier through, or None
    when that parent cannot be read (a record evicted from the live list, a cycle). A continuation
    inherits the review of its parent, so this is the question the report asks of a carrier: a
    parent promoted out of the candidate tier came through its promoter's door; any other parent
    came through the door its own filing read."""
    pid, hit = _parent_ref(goal, goals)
    if hit is None or pid in seen:
        return None
    parent = hit[1]
    rows = (ledger or {}).get(pid)
    if filed_tier(parent, rows) == "candidate":
        promo = next((r for _ts, r in rows or () if r.get("verdict") == "promote"), None)
        return promoter(promo) if promo is not None else None
    return filing_door(parent, head(parent), cfg, goals, ledger, seen | {pid})


def filing_door(goal, h, cfg, goals, ledger=None, seen=frozenset()):
    """The door a goal filed straight into the committed tier came through. A decomposition:
    filing is an HTN child only when its parent reads decomposed: closers filed carriers under that
    label too, while it landed pending. A carrier (residual:<goal>, or decomposition: whose parent does not read
    decomposed) carries the rest of its parent's own scope, so it reads continuation, a vetted
    door, when its parent entered through a vetted door, and carrier, an unvetted one, when the
    parent's door was unvetted or the parent cannot be read (of the 55 readable parents of the
    decomposition: filings of 2026-11-13..29, none read decomposed)."""
    from gates.intake_route import _is_high, _is_resolve_goal   # the routing gate's own predicates
    import _goal_source
    if h == "maintain" and goal.get("status") == "completed":
        return "receipt"
    if h == "residual" or (h == "decomposition" and _parent_status(goal, goals) != "decomposed"):
        pd = parent_door(goal, goals, cfg, ledger, seen | {goal.get("id")})
        return "continuation" if pd is not None and pd not in UNVETTED_DOORS else "carrier"
    if h in cfg["tier"]:
        if _is_resolve_goal(goal):
            return "resolve"
        return "high" if _is_high(goal) else "tier_other"
    source = _goal_source.infer(goal.get("origin_signal"))
    if source == "user":       # read before exempt: every owner head is exempt (P4, 2026-11-29)
        # an owner label nothing at filing backed (P7, 2026-11-30)
        return ("user_unproven" if _goal_source.owner_label_unproven(goal.get("owner_ask_provenance"))
                else "user")
    if h in cfg["exempt"]:
        return "exempt"
    if source == "cycle-detector":
        return "detection"
    return "high" if _is_high(goal) else "fail_open"


def window_flow(goals, ledger, lanes, cfg, start, end, terminal_dt, scope):
    """The flow numbers for one window [start, end) over the goals `scope` admits."""
    added = Counter()
    added_heads, added_agents = Counter(), Counter()
    inflow, doors = Counter(), Counter()
    unvetted_heads = Counter()
    for gid, (asp, g) in goals.items():
        if g.get("recurring") or not scope(asp, g):
            continue
        t = parse_naive_iso(g.get("created_at") or g.get("created_date"))
        if t is None or not (start <= t < end):
            continue
        if g.get("status") == "superseded" and g.get("rehomed_to"):
            continue
        tier = filed_tier(g, ledger.get(gid))
        h = head(g)
        added["total"] += 1
        added[tier] += 1
        added["high"] += str(g.get("priority") or "").upper() == "HIGH"
        added_heads[h] += 1
        added["carrier_parked"] += tier == "candidate" and h in CARRIER_HEADS
        added_agents[str(g.get("filed_by_agent") or g.get("created_by") or "?")] += 1
        if tier == "committed":
            inflow[f"filed_{bucket(h, cfg)}"] += 1
            door = filing_door(g, h, cfg, goals, ledger)
            doors[door] += 1
            if door in UNVETTED_DOORS:
                unvetted_heads[h] += 1

    moves = Counter()
    by_promoter, by_need = Counter(), Counter()
    for gid, rows in ledger.items():
        hit = goals.get(gid)
        if hit is not None and not scope(*hit):
            continue
        if hit is None and lanes is not None:
            continue
        for ts, r in rows:
            if not (start <= ts < end):
                continue
            v = r.get("verdict")
            if v == "promote":
                moves["promoted"] += 1
                p = promoter(r)
                by_promoter[p] += 1
                doors[p] += 1
                by_need[necessity(r) or "unstated"] += 1
                inflow["promoted"] += 1
            elif v == "demote":
                moves["demoted"] += 1
            elif v == "merge":
                moves["candidate_merged"] += 1
            elif v in ("close-moot", "rb-route"):
                moves["candidate_closed"] += 1
            elif v == "keep":
                moves["kept"] += 1
            elif v == "shelve":  # tier 3 (owner 2026-12-09): a ledger-only verdict, like a keep
                moves["shelved"] += 1

    done = Counter()
    for gid, (asp, g) in goals.items():
        if not scope(asp, g):
            continue
        st = g.get("status")
        if g.get("recurring"):
            t = parse_naive_iso(g.get("lastAchievedAt"))
            if t is not None and start <= t < end:
                done["recurring_runs"] += 1
            continue
        if st != "completed" and st not in TERMINAL_DROP:
            continue
        t = terminal_dt(g)
        if t is None or not (start <= t < end):
            continue
        if st == "completed":
            done["completed"] += 1
        elif not (st == "superseded" and g.get("rehomed_to")):
            was_candidate = any(r.get("verdict") in ("merge", "close-moot", "rb-route")
                                for _ts, r in ledger.get(gid, ()))
            if not was_candidate:
                done["committed_dropped"] += 1

    total_inflow = inflow["filed_exempt"] + inflow["filed_tier"] + inflow["filed_other"] + inflow["promoted"]
    unvetted = sum(n for d, n in doors.items() if d in UNVETTED_DOORS)
    out = {
        "added": {"total": added["total"], "as_candidate": added["candidate"],
                  "carriers_parked": added["carrier_parked"],
                  "as_committed": added["committed"], "high": added["high"],
                  "top_origins": added_heads.most_common(TOP),
                  "by_agent": added_agents.most_common(TOP)},
        "promoted": moves["promoted"], "promoted_by": dict(by_promoter),
        "promoted_necessity": dict(by_need),
        "demoted": moves["demoted"], "candidate_merged": moves["candidate_merged"],
        "candidate_closed": moves["candidate_closed"], "kept": moves["kept"], "shelved": moves["shelved"],
        "completed": done["completed"], "recurring_runs": done["recurring_runs"],
        "committed_dropped": done["committed_dropped"],
        "committed_inflow": {"total": total_inflow,
                             "filed_exempt": inflow["filed_exempt"],
                             "filed_tier": inflow["filed_tier"],
                             "filed_other": inflow["filed_other"],
                             "promoted": inflow["promoted"],
                             "unvetted": unvetted,
                             "unvetted_pct": (round(100.0 * unvetted / total_inflow, 1)
                                              if total_inflow else None),
                             "by_door": dict(doors.most_common()),
                             "unvetted_by_door": {d: n for d, n in doors.most_common()
                                                  if d in UNVETTED_DOORS},
                             "top_unvetted_origins": unvetted_heads.most_common(TOP)},
        "net_committed": (total_inflow - moves["demoted"] - done["completed"]
                          - done["committed_dropped"]),
    }
    return out


def snapshot(goals, ledger, scope, active_ids, now=None):
    open_c = cand = pending = untouched = 0
    oldest = None
    reverted = []
    for gid, (asp, g) in goals.items():
        if not scope(asp, g) or asp not in active_ids:
            continue
        st = g.get("status")
        if st == "pending":
            pending += 1   # recurring goals included: the day-21 instrument's pending side
        if g.get("recurring"):
            continue
        if st in OPEN_COMMITTED:
            open_c += 1
        elif st == "candidate":
            cand += 1
            # : untouched means no ledger touch row (keep/shelve/demote, the verdicts
            # groom.py ledger_touches reads) AND no legacy groom_touched_at field. The field alone
            # undercounts touches since 2026-11-23 (keep verdicts stopped writing it, ).
            touched_ledger = any(r.get("verdict") in TOUCH_VERDICTS
                                 for _ts, r in ledger.get(gid) or [])
            if not g.get("groom_touched_at") and not touched_ledger:
                untouched += 1
                made = parse_naive_iso(g.get("created_at") or g.get("created_date"))
                if made is not None and (oldest is None or made < oldest):
                    oldest = made
            rows = ledger.get(gid) or []
            if rows and rows[-1][1].get("verdict") == "promote":
                reverted.append(gid)
    return {"committed_open": open_c, "candidates": cand, "pending_incl_recurring": pending,
            "untouched_candidates": untouched,
            "oldest_untouched_days": (round((now - oldest).total_seconds() / 86400, 2)
                                      if now is not None and oldest is not None else None),
            "reverted_without_a_row": len(reverted), "reverted_sample": sorted(reverted)[:10]}


def read_ledger_rows(world_dir):
    from gates import candidate_transition as ct
    rows = []
    for path in ct.ledger_paths(Path(world_dir)):  # the single file and its day segments
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            r = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(r, dict):
                            rows.append(r)
        except FileNotFoundError:
            continue
    return rows


def focus_directive():
    """(lanes, scope) the selector acts on, or (None, {}) when unreadable."""
    try:
        import groom
        lanes, scope = groom.focus_directive()
        return sorted(lanes), scope
    except Exception as e:  # noqa: BLE001 - the world view stands without the lane view
        print(f"[goal-flow-report] focus lanes unreadable ({type(e).__name__}: {e}); "
              f"the lane scope is left out", file=sys.stderr)
        return None, {}


def build(now, windows, live, archive, ledger_rows, cfg, lanes, terminal_dt, active, reading,
          lane_scope=None):
    goals = index_goals(live, archive)
    ledger = ledger_by_goal(ledger_rows)
    active_ids = {a.get("id") for a in active(live)}
    scopes = {"world": lambda asp, g: True}
    if lanes:
        lane_set = set(lanes)
        scopes["focus_lanes"] = lambda asp, g: _focus_scope.covers(
            asp, g.get("tags"), lane_set, lane_scope)
    report = {"computed_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
              "focus_lanes": lanes,
              "focus_scope": {k: sorted(v) for k, v in (lane_scope or {}).items()},
              # : the header states which definition of untouched this run used
              "untouched_definition": UNTOUCHED_DEFINITION,
              "windows": {}, "now": {},
              "intake_pressure": {k: (reading or {}).get(k)
                                  for k in ("state", "depth_days", "executable",
                                            "completions_per_day", "computed_at")}}
    for name, scope in scopes.items():
        report["now"][name] = snapshot(goals, ledger, scope, active_ids, now)
    for label, span in windows:
        cur = {n: window_flow(goals, ledger, lanes if n != "world" else None, cfg,
                              now - span, now, terminal_dt, s) for n, s in scopes.items()}
        prev = {n: window_flow(goals, ledger, lanes if n != "world" else None, cfg,
                               now - 2 * span, now - span, terminal_dt, s)
                for n, s in scopes.items()}
        age = cfg.get("eviction_age")
        report["windows"][label] = {
            "current": cur, "previous": prev,
            # an unknown eviction age is treated as censoring everything past a day
            "censored": span > (age or dt.timedelta(days=1)),
            "previous_censored": 2 * span > (age or dt.timedelta(days=1))}
    return report


def record_row(report):
    """The compact row --record appends: the owner's four numbers and the indicator, per
    uncensored window, for the world and the focus lanes."""
    row = {"ts": report["computed_at"], "depth_days": report["intake_pressure"].get("depth_days"),
           "pressure": report["intake_pressure"].get("state"), "unvetted_def": UNVETTED_DEF,
           "now": report["now"], "windows": {}}
    for label, w in report["windows"].items():
        if w["censored"]:
            continue
        row["windows"][label] = {
            scope: {"completed": c["completed"], "added": c["added"]["total"],
                    "added_parked": c["added"]["as_candidate"],
                    "carriers_parked": c["added"]["carriers_parked"],
                    "added_committed": c["added"]["as_committed"], "added_high": c["added"]["high"],
                    "promoted": c["promoted"], "promoted_necessity": c["promoted_necessity"],
                    "demoted": c["demoted"], "inflow": c["committed_inflow"]["total"],
                    "unvetted": c["committed_inflow"]["unvetted"],
                    "unvetted_by_door": c["committed_inflow"]["unvetted_by_door"],
                    "net_committed": c["net_committed"]}
            for scope, c in w["current"].items()}
    return row


def append_record(world_dir, row):
    from _fileops import locked_append_jsonl
    path = Path(world_dir) / "readings" / "goal-flow.jsonl"
    locked_append_jsonl(str(path), row)
    return path


def line(report, label="24h"):
    """One plain line for a ledger or a chat summary: the owner's four numbers first."""
    shown = label if label in report["windows"] else next(iter(report["windows"]))
    w = report["windows"][shown]
    c, p = w["current"]["world"], w["previous"]["world"]
    ci = c["committed_inflow"]
    doors = "".join(f", {d} {n}" for d, n in ci["unvetted_by_door"].items())
    return (f"{shown}: completed {c['completed']} (prior {p['completed']}), added "
            f"{c['added']['total']} (prior {p['added']['total']}): {c['added']['as_candidate']} "
            f"parked, {c['added']['as_committed']} committed, {c['added']['high']} HIGH; promoted "
            f"{c['promoted']} (prior {p['promoted']}), demoted {c['demoted']}; committed inflow "
            f"{ci['total']}, unvetted {ci['unvetted']} ({ci['unvetted_pct']}%{doors}), net committed "
            f"{c['net_committed']:+d}")


def read_series(world_dir):
    """The rows --record appended, oldest first; no file is an empty series."""
    rows = []
    try:
        with open(Path(world_dir) / "readings" / "goal-flow.jsonl", encoding="utf-8") as f:
            for raw in f:
                try:
                    r = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rows.append(r)
    except FileNotFoundError:
        pass
    return rows


SECTION10_COUNTS = ("candidates", "pending_incl_recurring", "untouched_candidates")
SERIES_TOL = dt.timedelta(minutes=90)


def _is_count(v):
    return isinstance(v, int) and not isinstance(v, bool)


def at_report(rows, instant, tol=SERIES_TOL):
    """The recorded stocks at `instant`, read back off the series: the row nearest it, how far off it was,
    and the rows either side. A row's ts is when its stocks were read, so a window-end reading is the row
    nearest the end and never a count taken later. `stocks_missing` names the section-10 stocks that row did
    not record (a row written before they existed has none), by value and not by key: a key holding None
    recorded nothing. `found` is False when no row lies within `tol`: a gap in the series is an unread,
    not a zero."""
    stamped = []
    for r in rows:
        t = parse_naive_iso(r.get("ts"))
        if t is not None:
            stamped.append((t, r))
    before = max((s for s in stamped if s[0] <= instant), key=lambda s: s[0], default=None)
    after = min((s for s in stamped if s[0] > instant), key=lambda s: s[0], default=None)
    fmt = "%Y-%m-%dT%H:%M:%S"
    out = {"instant": instant.strftime(fmt), "rows_in_series": len(stamped),
           "tolerance_minutes": int(tol.total_seconds() // 60), "found": False,
           "before": before[0].strftime(fmt) if before else None,
           "after": after[0].strftime(fmt) if after else None}
    near = min((s for s in (before, after) if s is not None), key=lambda s: abs(s[0] - instant), default=None)
    if near is None or abs(near[0] - instant) > tol:
        return out
    stock = (near[1].get("now") or {}).get("world") or {}
    missing = [k for k in SECTION10_COUNTS if not _is_count(stock.get(k))]
    if _is_count(stock.get("untouched_candidates")) and stock["untouched_candidates"] > 0 \
            and stock.get("oldest_untouched_days") is None:
        missing.append("oldest_untouched_days")
    out.update({"found": True, "row_ts": near[0].strftime(fmt),
                "lag_minutes": round((near[0] - instant).total_seconds() / 60, 1),
                "now": near[1].get("now") or {}, "stocks_missing": missing})
    return out


WEEKLY_KEYS = ("added", "added_parked", "added_committed", "completed")
STOCK_KEYS = ("committed_open", "candidates")


def weekly_from_series(rows, now, days=7, tol=dt.timedelta(minutes=90)):
    """The week's world totals: the recorded 24h windows nearest to now, now - 1 d, ... now - (days - 1) d,
    summed. The live 7d window is censored past the eviction age (its completions are undercounted), so the
    week is built from windows short enough to be whole. A day with no row within `tol` of its tile is not
    counted, and `days_found` says how many were. `ago` is the open stock (committed_open and candidates) the
    row nearest now - days d recorded, or None when no row lies within `tol` of that moment."""
    stamped, stocked = [], []
    for r in rows:
        t = parse_naive_iso(r.get("ts"))
        if t is None or t > now:
            continue
        w = ((r.get("windows") or {}).get("24h") or {}).get("world")
        if w is not None:
            stamped.append((t, w))
        stock = (r.get("now") or {}).get("world") or {}
        if all(isinstance(stock.get(key), int) for key in STOCK_KEYS):
            stocked.append((t, {key: stock[key] for key in STOCK_KEYS}))
    total = Counter()
    found = 0
    for k in range(days):
        target = now - k * dt.timedelta(days=1)
        near = min(stamped, key=lambda s: abs(s[0] - target), default=None)
        if near is None or abs(near[0] - target) > tol:
            continue
        found += 1
        for key in WEEKLY_KEYS:
            total[key] += near[1].get(key) or 0
    week_ago = now - dt.timedelta(days=days)
    back = min(stocked, key=lambda s: abs(s[0] - week_ago), default=None)
    ago = back[1] if back is not None and abs(back[0] - week_ago) <= tol else None
    return {"days": days, "days_found": found, "ago": ago, **{key: total[key] for key in WEEKLY_KEYS}}


def net_verdict(net):
    if net <= LEDGER_TARGET:
        return "AT OR UNDER TARGET"
    if net <= LEDGER_ALARM:
        return "ABOVE TARGET"
    return "OVER THE ALARM LINE (ALARM IF SUSTAINED)"


def ledger_line(report, weekly, selector_scan=None):
    """The fixed first line of a sprint plan's decisions post (). Created and completed are the week's
    sums (weekly_from_series). Net flow is the change in the committed goals since the recorded row a week
    ago, read off the stock because the stock is never censored; the change in the parked ideas stands beside
    it, so goals moved from one to the other cannot read as progress. The backlog is the live snapshot; the
    recurring figure is the live 7d window's, which eviction never touches (it takes only aged non-recurring
    goals)."""
    now = report["now"]["world"]
    recurring = report["windows"]["7d"]["current"]["world"]["recurring_runs"]
    cover = f"{weekly['days_found']} of {weekly['days']} daily rows" + (
        ", PARTIAL" if 0 < weekly["days_found"] < weekly["days"] else "")
    if weekly["days_found"] == 0:
        flows = (f"created and completed NOT READ (no recorded daily window in the last "
                 f"{weekly['days']} days; read the 24h line instead)")
    else:
        flows = (f"created {weekly['added']} ({weekly['added_parked']} parked, "
                 f"{weekly['added_committed']} committed), completed {weekly['completed']} "
                 f"(non-recurring; {recurring} recurring goals ran in the week)")
    ago = weekly["ago"]
    if ago is None:
        net = "net flow NOT READ (no recorded row near a week ago to measure the open stock against)"
    else:
        queued = now["committed_open"] - ago["committed_open"]
        parked = now["candidates"] - ago["candidates"]
        net = (f"net flow of committed goals {queued:+d} against a target of about +{LEDGER_TARGET} a week, "
               f"alarm over +{LEDGER_ALARM} sustained: {net_verdict(queued)} "
               f"(parked ideas {parked:+d}, no target)")
    scan = "selector scan not read" if selector_scan is None else f"selector scan {selector_scan}"
    return (f"FLOW LEDGER 7d ({cover}): {flows}, {net}; open backlog {now['committed_open']} committed + "
            f"{now['candidates']} candidates; {scan}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--window", action="append", type=parse_window,
                    help="a window like 1h, 24h or 7d; repeat for several (default 1h, 24h, 7d)")
    ap.add_argument("--line", action="store_true",
                    help="print one plain summary line (the 24h window, else the first)")
    ap.add_argument("--record", action="store_true",
                    help="also append one compact row to world/readings/goal-flow.jsonl")
    ap.add_argument("--ledger", action="store_true",
                    help="print the fixed flow-ledger line of a sprint plan: the week's created and completed "
                         "from the recorded daily windows, the net flow as the change in open stock, the "
                         "open backlog, the selector scan size")
    ap.add_argument("--selector-scan", type=int,
                    help="with --ledger: how many goals the goal-selector scored (its select output)")
    ap.add_argument("--at", metavar="INSTANT",
                    help="read the recorded stocks at an instant (naive UTC, like 2026-11-27T04:01:56) off the "
                         "series: the nearest row, its lag, and which section-10 stocks it did not record; reads "
                         "only that series, never the goal stores, and runs nothing else; exit 2 when no row "
                         "lies within 90 minutes")
    args = ap.parse_args(argv)
    windows = ([parse_window("7d")] if args.ledger
               else args.window or [parse_window(w) for w in DEFAULT_WINDOWS])

    import _paths
    import intake_pressure
    if _paths.WORLD_DIR is None:
        print(json.dumps({"error": "no world directory resolved"}))
        return 2
    if args.at:
        instant = parse_naive_iso(args.at)
        if instant is None:
            print(json.dumps({"error": f"--at {args.at!r} is not an ISO instant like 2026-11-27T04:01:56"}))
            return 2
        read = at_report(read_series(_paths.WORLD_DIR), instant)
        print(json.dumps(read, indent=2))
        return 0 if read["found"] else 2
    try:
        cfg = load_tier_config(_paths.PROJECT_ROOT)
        _live_compact, archive = intake_pressure.fetch_world()
        live = intake_pressure.fetch_world_full()
        _ready, active, terminal_dt = intake_pressure.predicates()
    except (Exception, SystemExit) as e:  # noqa: BLE001 - a failed read is never a zero report
        print(json.dumps({"error": f"store read failed: {type(e).__name__}: {str(e)[:200]}"}))
        return 2
    if not live:
        print(json.dumps({"error": "the live world read returned no aspirations"}))
        return 2
    reading, _problem = intake_pressure.read_reading(_paths.WORLD_DIR)
    lanes, lane_scope = focus_directive()
    report = build(dt.datetime.now(), windows, live, archive,
                   read_ledger_rows(_paths.WORLD_DIR), cfg, lanes, terminal_dt,
                   active, reading, lane_scope)
    if args.ledger:
        weekly = weekly_from_series(read_series(_paths.WORLD_DIR), dt.datetime.now())
        print(ledger_line(report, weekly, args.selector_scan))
        return 0
    if args.record:
        try:
            report["recorded_to"] = str(append_record(_paths.WORLD_DIR, record_row(report)))
        except Exception as e:  # noqa: BLE001 - the report stands; the series misses a point
            print(f"[goal-flow-report] --record failed: {type(e).__name__}: {e}", file=sys.stderr)
            print(line(report) if args.line else json.dumps(report, indent=2))
            return 2
    print(line(report) if args.line else json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
