#!/usr/bin/env python3
"""stuck-goal-census.py — why open goals are not getting done, one cause per goal.

Reads every open non-recurring goal (status pending, candidate or blocked, through
aspirations-query.sh) and gives each the FIRST cause below that holds. The order is the
precedence:

  PAUSED     its aspiration is not active (the summary reads PAUSED or another non-active
             word): the selector skips it by construction, so it waits on whoever paused
             the aspiration and is counted apart from every fault.
  ORPHANED   pinned to a box (a host_is precondition) and handed back by that box, last,
             as kind role or locus: the only box allowed to run it says it cannot, and
             nothing routes it anywhere else.
  LOOPING    handed back with no progress written (any kind but `progress`) LOOP_TOTAL or
             more times, or LOOP_RECENT or more times inside LOOP_WINDOW_H hours: Bodies
             keep claiming it and giving it back (rb-10407). A `progress` hand-back moved
             the goal, so it never counts toward a loop.
  WAITING    the last hand-back is kind role, locus or not-due, or its reason names a step
             someone else owns or a time; or a never-handed-back pending goal holds a
             stored wait: it waits on another actor, a clock or a machine gate.
  PARKED     status candidate: filed, never promoted to the workable queue.
  BLOCKED    status blocked, or a defer_reason is set, or it waits its turn: a goal that its
             blocked_by names is still open, or its deferred_until is still ahead. The picker
             does not offer it, so nobody can have passed it over.
  STARVED    pending, never handed back, no stored wait, created more than STARVE_H hours
             ago: offered and never picked.
  MOVING     anything else.

ALARM lines name what needs a fix now: every ORPHANED goal; a goal handed back not-due
NOT_DUE_FLAG or more times that holds no wait a machine can settle (the owner's ask of
2026-12-16: "flag a goal handed back not due twice without one"); a HIGH goal STARVED; a
HIGH candidate older than PARKED_HIGH_H hours; HELD, a goal behind a wait that carries
`no_limit` and that nobody confirmed for HELD_H hours: nothing else ends such a wait, so somebody
asks once a week whether its reason still holds, and giving goal-precondition-set.sh the same wait
again says yes (g-353-13847). Each kind prints at most ALARM_CAP lines.

It refuses to print a table from an empty read (exit 2): a live queue is never empty, so
zero rows means the read failed, and a clean-looking table would hide that.

Goals in progress are read too, for their ids only: a goal behind one of them waits its turn.

The world queue and the agent queue are read together, and their ids repeat: an agent
goal can carry a world goal's id, and an agent aspiration a world aspiration's. So a goal
is known by its queue and its id (the `source` key every query row carries; a row with
none is a world row), and a goal's aspiration status is read from its own queue's summary.
An agent goal is shown as `<id>@agent`.

Usage (through the wrapper, which resolves the world paths):
  bash core/scripts/stuck-goal-census.sh [--json] [--post] [--top N]
  bash core/scripts/stuck-goal-census.sh --from F [--from F ...] [--asp-summary F ...]

  --post         post the table to the board after a complete read (channel findings;
                 type finding when an ALARM line exists, else status) and print the id
  --from         read goal lists (aspirations-query.sh --full output) from files
  --asp-summary  read aspirations-read.sh --summary text from files: `agent=F` for the agent
                 queue's summary, `world=F` or a bare F for the world queue's
Exit: 0 table printed (and posted); 2 empty read; 3 a query or the post failed.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent

LOOP_TOTAL = 3
LOOP_RECENT = 2
LOOP_WINDOW_H = 48
STARVE_H = 72
NOT_DUE_FLAG = 2
PARKED_HIGH_H = 12
HELD_H = 168
ALARM_CAP = 10
OPEN_STATUSES = ("pending", "candidate", "blocked")
CAUSES = ("PAUSED", "ORPHANED", "LOOPING", "WAITING", "PARKED", "BLOCKED", "STARVED", "MOVING")
PRIORITIES = ("HIGH", "MEDIUM", "LOW")
# Precondition types that never say WHEN a goal is due: a box pin is a place, and
# not_machine_checkable always passes.
NOT_A_WAIT = ("host_is", "not_machine_checkable")
# Each word starts at a word boundary, so "turn" never matches inside "returned"; a word may
# still go on (consumer, gated, reviewer).
WAIT_RX = re.compile(r"\b(?:reducer|carrier|consum|role\b|gate|owner|user|not-due|not due|"
                     r"precondition|waits? (?:on|for)|until|cadence|seat|turn|review)", re.I)
SUMMARY_RX = re.compile(r"^(asp-\d+): .*\[([A-Z][A-Z_-]*)\] \(")


def _ts(value):
    """Naive-UTC datetime from an ISO stamp, or None."""
    if not value:
        return None
    s = str(value).strip().replace("Z", "")
    try:
        dt = datetime.fromisoformat(s[:32])
    except ValueError:
        try:
            dt = datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def parse_summary(text: str) -> dict:
    """{asp-id: STATUS} from aspirations-read.sh --summary lines."""
    out = {}
    for line in text.splitlines():
        m = SUMMARY_RX.match(line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


def queue(goal: dict) -> str:
    """The queue a row came from: `world` or `agent` (a row with no `source` is a world row)."""
    return str(goal.get("source") or "world")


def label(goal: dict) -> str:
    """The id as shown: a world goal by its id, an agent goal as `<id>@agent`."""
    gid = goal.get("id") or goal.get("goal_id")
    return f"{gid}@{queue(goal)}" if queue(goal) != "world" else str(gid)


def releases(goal: dict) -> list:
    return [e for e in (goal.get("release_negatives") or []) if isinstance(e, dict)]


def _preconditions(goal: dict) -> list:
    v = goal.get("verification")
    return [p for p in ((v.get("preconditions") or []) if isinstance(v, dict) else [])
            if isinstance(p, dict)]


def stored_waits(goal: dict) -> list:
    return [p for p in _preconditions(goal) if p.get("type") not in NOT_A_WAIT]


def waits_its_turn(goal: dict, now: datetime, open_ids=frozenset()) -> bool:
    """The picker holds the goal back: a goal in its blocked_by is open, or its deferred_until is ahead.

    `open_ids` holds (queue, id). A blocked_by entry means the goal's own queue, and the world's when
    the own queue has no open goal of that id; it can be a bare string (goal-selector._ensure_list)."""
    names = goal.get("blocked_by") or []
    until = _ts(goal.get("deferred_until"))
    return bool(until and until > now) or any(
        (q, b) in open_ids for b in ([names] if isinstance(names, str) else names)
        for q in (queue(goal), "world"))


def classify(goal: dict, now: datetime, asp_status: dict | None = None, open_ids=frozenset()):
    """(cause, last hand-back or {}) for one open goal; the first cause that holds wins.

    `asp_status` is {asp-id: STATUS} for the goal's OWN queue; `open_ids` as waits_its_turn reads it."""
    rel = releases(goal)
    last = rel[-1] if rel else {}
    status = goal.get("status")
    word = (asp_status or {}).get(goal.get("asp_id"))
    if word and word != "ACTIVE":
        return "PAUSED", last
    # Box names are compared without case, as the host_is predicate compares them.
    pins = {str(p.get("host")).strip().lower() for p in _preconditions(goal) if p.get("type") == "host_is"}
    from_pin = [e for e in rel if str(e.get("box")).strip().lower() in pins]
    if from_pin and from_pin[-1].get("kind") in ("role", "locus"):
        return "ORPHANED", last
    stuck = [e for e in rel if e.get("kind") != "progress"]
    floor = now - timedelta(hours=LOOP_WINDOW_H)
    recent = [e for e in stuck if (_ts(e.get("at")) or datetime.min) >= floor]
    if len(stuck) >= LOOP_TOTAL or len(recent) >= LOOP_RECENT:
        return "LOOPING", last
    if rel and (last.get("kind") in ("role", "locus", "not-due")
                or WAIT_RX.search(str(last.get("reason") or ""))):
        return "WAITING", last
    if status == "candidate":
        return "PARKED", last
    if status == "blocked" or goal.get("defer_reason") or waits_its_turn(goal, now, open_ids):
        return "BLOCKED", last
    if status == "pending" and not rel and stored_waits(goal):
        return "WAITING", last
    created = _ts(goal.get("created_at") or goal.get("created"))
    if status == "pending" and not rel and created and created < now - timedelta(hours=STARVE_H):
        return "STARVED", last
    return "MOVING", last


def alarms(goal: dict, cause: str, now: datetime) -> list:
    """(kind, line) pairs for one goal."""
    gid = label(goal)
    pr = str(goal.get("priority") or "").upper()
    title = str(goal.get("title") or "").replace("\n", " ")[:100]
    out = []
    if cause == "ORPHANED":
        out.append(("ORPHANED", f"{gid} {pr}: its pinned box handed it back as role/locus and "
                                f"no other actor may run it: {title}"))
    nd = sum(1 for e in releases(goal) if e.get("kind") == "not-due")
    if cause != "PAUSED" and nd >= NOT_DUE_FLAG and not stored_waits(goal) \
            and not goal.get("deferred_until"):
        out.append(("NOT-DUE-UNCHECKED", f"{gid} {pr}: handed back not-due {nd} times with no "
                                         f"wait a machine can settle: {title}"))
    created = _ts(goal.get("created_at") or goal.get("created"))
    age_h = (now - created).total_seconds() / 3600 if created else None
    if pr == "HIGH" and cause == "STARVED":
        out.append(("STARVED", f"{gid}: HIGH, pending {age_h:.0f} h, never claimed: {title}"))
    if pr == "HIGH" and cause == "PARKED" and age_h is not None and age_h > PARKED_HIGH_H:
        out.append(("PARKED", f"{gid}: HIGH candidate for {age_h:.0f} h, not promoted: {title}"))
    for w in stored_waits(goal):
        why, since = w.get("no_limit"), _ts(w.get("confirmed_at")) or _ts(w.get("stored_at")) or created
        if isinstance(why, str) and why.strip() and since and now - since > timedelta(hours=HELD_H):
            out.append(("HELD", f"{gid} {pr}: wait {w.get('id')} has no end and nobody confirmed it since "
                                f"{since:%Y-%m-%d} ({' '.join(why.split())[:120]}): {title}"))
    return out


def census(goals: list, now: datetime, asp_status: dict | None = None, busy: list = ()) -> dict:
    """The whole report as data. Recurring goals and rows read twice are skipped.

    `asp_status` is {queue: {asp-id: STATUS}}, one summary per queue. `busy` are the goals in
    progress: not counted, but a goal behind one of them waits its turn."""
    open_ids = {(queue(g), g.get("id") or g.get("goal_id")) for g in [*goals, *busy]}
    table = {c: {p: 0 for p in PRIORITIES} for c in CAUSES}
    by_cause = {c: [] for c in CAUSES}
    found = []
    seen = set()
    handbacks = handbacks_7d = 0
    nd_loops = nd_loops_high = nd_loops_net = 0
    week = now - timedelta(days=7)
    for g in goals:
        gid = g.get("id") or g.get("goal_id")
        key = (queue(g), gid)
        if not gid or key in seen or g.get("recurring"):
            continue
        seen.add(key)
        cause, last = classify(g, now, (asp_status or {}).get(queue(g)), open_ids)
        pr = str(g.get("priority") or "MEDIUM").upper()
        table[cause][pr if pr in PRIORITIES else "MEDIUM"] += 1
        rel = releases(g)
        handbacks += len(rel)
        handbacks_7d += sum(1 for e in rel if (_ts(e.get("at")) or datetime.min) >= week)
        if cause != "PAUSED" and sum(1 for e in rel if e.get("kind") == "not-due") >= 3:
            nd_loops += 1
            nd_loops_high += pr == "HIGH"
            nd_loops_net += any("--safety-after" in str(p.get("cmd") or p.get("command") or "")
                                for p in stored_waits(g))
        created = _ts(g.get("created_at") or g.get("created"))
        kinds = {}
        for e in rel:
            kinds[str(e.get("kind"))] = kinds.get(str(e.get("kind")), 0) + 1
        by_cause[cause].append({
            "id": gid, "source": queue(g), "priority": pr,
            "title": str(g.get("title") or "")[:120], "asp_id": g.get("asp_id"),
            "age_h": round((now - created).total_seconds() / 3600) if created else None,
            "handbacks": kinds,
            "last": str(last.get("reason") or "").replace("\n", " ")[:120]})
        found.extend(alarms(g, cause, now))
    rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    for c in CAUSES:
        by_cause[c].sort(key=lambda r: (rank.get(r["priority"], 1), -(r["age_h"] or 0)))
    return {"as_of": now.strftime("%Y-%m-%dT%H:%M:%S"), "goals": len(seen),
            "handbacks": handbacks, "handbacks_7d": handbacks_7d,
            "not_due_loops": {"goals": nd_loops, "high": nd_loops_high,
                              "safety_net_waits": nd_loops_net},
            "table": table, "alarms": [{"kind": k, "line": ln} for k, ln in found],
            "by_cause": by_cause}


def render(report: dict, read: dict, top: int = 5) -> str:
    lines = [f"Stuck-goal census {report['as_of']}Z: {report['goals']} open non-recurring goals, "
             f"{report['handbacks']} hand-backs on them ({report['handbacks_7d']} in 7 days)",
             "read: " + ", ".join(f"{k} {v['rows']} rows/{v['bytes']} B" for k, v in read.items()),
             f"{'cause':<10} {'HIGH':>5} {'MEDIUM':>7} {'LOW':>5}"]
    for c in CAUSES:
        t = report["table"][c]
        lines.append(f"{c:<10} {t['HIGH']:>5} {t['MEDIUM']:>7} {t['LOW']:>5}")
    nd = report["not_due_loops"]
    lines.append(f"not-due loops: {nd['goals']} goals handed back not-due 3+ times "
                 f"({nd['high']} HIGH); {nd['safety_net_waits']} of them hold a wait that "
                 f"opens on a time safety net (--safety-after)")
    shown = {}
    for a in report["alarms"]:
        shown[a["kind"]] = shown.get(a["kind"], 0) + 1
        if shown[a["kind"]] <= ALARM_CAP:
            lines.append(f"ALARM {a['kind']} {a['line']}")
    for kind, n in shown.items():
        if n > ALARM_CAP:
            lines.append(f"ALARM {kind}: {n - ALARM_CAP} more not shown")
    for c in CAUSES[1:-1]:
        items = report["by_cause"][c][:top]
        if not items:
            continue
        lines.append(f"-- {c} (HIGH first, oldest first)")
        for r in items:
            hb = " ".join(f"{k}={v}" for k, v in sorted(r["handbacks"].items()))
            lines.append(f"  {label(r)} {r['priority']} {r['age_h']}h {hb} {r['title']}")
    return "\n".join(lines)


def _bash() -> str:
    try:
        sys.path.insert(0, str(SCRIPT_DIR))
        from _runtime_bash import BASH
        return BASH
    except Exception:  # noqa: BLE001 — the plain name still works where no shim is needed
        return "bash"


def _call(args: list, input_text: str | None = None, timeout: int = 600):
    proc = subprocess.run([_bash(), *args], input=input_text, capture_output=True,
                          text=True, cwd=str(PROJECT_ROOT), timeout=timeout)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _rows(raw: str) -> list:
    d = json.loads(raw) if raw.strip() else []
    return d if isinstance(d, list) else (d.get("goals") or d.get("results") or [])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Why open goals are not getting done.")
    ap.add_argument("--from", dest="files", action="append", default=[])
    ap.add_argument("--asp-summary", action="append", default=[])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--post", action="store_true")
    ap.add_argument("--top", type=int, default=5)
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    goals, busy, read = [], [], {}
    if a.files:
        for f in a.files:
            raw = Path(f).read_text(encoding="utf-8")
            rows = _rows(raw)
            read[Path(f).name] = {"rows": len(rows), "bytes": len(raw)}
            goals.extend(rows)
        summary = {}
        for spec in a.asp_summary:
            src, sep, f = spec.partition("=")
            if not sep or src not in ("world", "agent"):
                src, f = "world", spec
            summary.setdefault(src, {}).update(parse_summary(Path(f).read_text(encoding="utf-8")))
    else:
        for st in (*OPEN_STATUSES, "in-progress"):
            rc, out, err = _call(["core/scripts/aspirations-query.sh", "--goal-status", st, "--full"])
            if rc != 0:
                print(f"stuck-goal-census: query for {st} failed rc={rc}: {err.strip()[:300]}",
                      file=sys.stderr)
                return 3
            rows = _rows(out)
            read[st] = {"rows": len(rows), "bytes": len(out)}
            (busy if st == "in-progress" else goals).extend(rows)
        summary = {}
        for src in ("world", "agent"):
            rc, out, err = _call(["core/scripts/aspirations-read.sh", "--summary", "--source", src])
            if rc != 0:
                print(f"stuck-goal-census: aspiration summary ({src}) failed rc={rc}: "
                      f"{err.strip()[:300]}", file=sys.stderr)
                return 3
            summary[src] = parse_summary(out)
    if not goals:
        print(f"stuck-goal-census: REFUSED, the read returned no goals ({read}); a live "
              f"queue is never empty, so this is a failed read, not a clean queue",
              file=sys.stderr)
        return 2
    report = census(goals, now, summary, busy)
    report["read"] = read
    text = render(report, read, top=a.top)
    print(json.dumps(report, indent=1) if a.json else text)
    if a.post:
        kind = "finding" if report["alarms"] else "status"
        rc, out, err = _call(["core/scripts/board-post.sh", "--channel", "findings",
                              "--type", kind, "--tags", "stuck-goal-census"],
                             input_text=render(report, read, top=3), timeout=120)
        if rc != 0:
            print(f"stuck-goal-census: board post failed rc={rc}: {err.strip()[:300]}",
                  file=sys.stderr)
            return 3
        print(f"posted: {out.strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
