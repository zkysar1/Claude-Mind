#!/usr/bin/env python3
"""recent_completions_packet.py -- the recent-completions REVIEW PACKET (gap-079).

Why this exists: "generate hypotheses from recent work" re-derives the same join
by hand on every run, because no single store answers it. The packet joins:

  1. completed non-recurring goals  -- aspirations-query.sh --goal-status completed --full
                                       (the --full projection is required: the default
                                        output omits `description`, guard-884)
  2. their outcome_note             -- same records; ABSENCE is reported explicitly
                                       rather than silently omitted (see `note_status`)
  3. the hypothesis stage histogram -- pipeline-read.sh --counts

(3) is included because the duplicate-check half of the consumer's work reads the
hypothesis store, and picking a filter there is a known trap: the record field
`status` is null on the overwhelming majority of rows and the live discriminator
is `stage` (guard-2869). Emitting the histogram unfiltered means the reader never
has to choose -- and never has to believe a zero produced by the wrong field.

Deterministic inputs to deterministic output: this builds the packet, it does not
judge it. Reading the packet is the caller's job.

Two more modes serve agent-completion-report, which used to rebuild these joins by hand:

  --journal --since ISO [--include-recurring]
      The report window. Goal ids come from this agent's journal, every record dated
      from the since-day to today (one `journal-read.sh --date` per day), never a
      fixed-size slice: a window holding more sessions than the slice lost goals
      before the join. Each id is joined to the live world+agent queues for its
      aspiration and title, and placed by its own stamp (completed_at, then
      completed_date; lastAchievedAt for a recurring goal), so a goal the since-day's
      journal names but that closed before `since` is excluded, with its reason.
      An id the live queue no longer holds (evicted, or archived with its
      aspiration) stays in `goals_completed` and is listed in `unresolved`. Emits
      `by_aspiration` and `debt_closures` (from `closes_knowledge_debt`).
  --user-goals [--since ISO] [--agent NAME]
      Open goals with "user" in participants, from the world queue and this
      agent's, by audit-user-to-agent's predicate (the SSOT the emailed digest
      also uses, guard-1802). Question goals are left to the pending-questions read
      and only counted (`questions_left_out`).

Both modes exit 2 with no JSON when a reader fails: a blind read never prints zero.

Usage:
  recent-completions-packet.sh [--limit N] [--since ISO] [--desc-chars N] [--json]
  recent-completions-packet.sh --journal --since ISO [--include-recurring] --json
  recent-completions-packet.sh --user-goals [--since ISO] [--agent NAME] --json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

NOTE_FALLBACK = (
    "outcome_note absent -- fall back to the goal's journal entry and the "
    "experience archive for this goal id, in that order"
)


def _run(script: str, *args: str, timeout: int = 180) -> str:
    """Shell to a framework wrapper. Never a bare 'bash' argv[0] (guard-580)."""
    from _runtime_bash import bash_cmd  # noqa: WPS433

    r = subprocess.run(
        bash_cmd(str(SCRIPT_DIR / script), *args),
        capture_output=True, text=True, timeout=timeout,
    )
    if r.returncode != 0:
        raise RuntimeError(
            "%s exited %d: %s" % (script, r.returncode, (r.stderr or "").strip()[:400])
        )
    return r.stdout


def fetch_completed() -> list:
    """aspirations-query.sh has NO --source selector -- its accepted flags are
    --goal-status / --goal-field / --title-contains / --description-contains /
    --full, and it REFUSES an unknown flag rather than ignoring it. So this
    exposes no source parameter: offering one would be a knob the underlying
    reader cannot honour."""
    out = _run("aspirations-query.sh", "--goal-status", "completed", "--full")
    data = json.loads(out) if out.strip() else []
    goals = data.get("goals") if isinstance(data, dict) else data
    if isinstance(goals, dict):
        goals = [goals]
    return goals or []


def fetch_stage_histogram() -> dict:
    """Stage, never status (guard-2869). Unfiltered -- the caller picks nothing."""
    out = _run("pipeline-read.sh", "--counts")
    return json.loads(out) if out.strip() else {}


def build_packet(goals: list, histogram: dict, limit: int = 10,
                 since: str = "", desc_chars: int = 400) -> dict:
    """PURE. Given records and a histogram, produce the packet. No I/O."""
    rows = [g for g in goals if isinstance(g, dict) and not g.get("recurring")]
    if since:
        rows = [g for g in rows if (g.get("completed_date") or "") >= since]
    rows.sort(key=lambda g: (g.get("completed_date") or ""), reverse=True)
    selected, missing = [], 0
    for g in rows[:limit]:
        note = (g.get("outcome_note") or "").strip()
        if not note:
            missing += 1
        desc = (g.get("description") or "").strip()
        selected.append({
            "goal_id": g.get("id"),
            "aspiration_id": g.get("aspiration_id"),
            "title": (g.get("title") or "").strip(),
            "completed_date": g.get("completed_date"),
            "outcome_class": g.get("outcome_class"),
            "completed_by": g.get("completed_by"),
            "description": desc[:desc_chars],
            "description_truncated": len(desc) > desc_chars,
            "outcome_note": note or None,
            "note_status": "present" if note else "absent",
            "note_fallback": None if note else NOTE_FALLBACK,
        })
    return {
        "completions": selected,
        "returned": len(selected),
        "eligible_total": len(rows),
        "window_saturated": len(rows) > limit,
        "notes_absent": missing,
        "hypothesis_stage_histogram": histogram,
    }


# ---- report window (--journal) ----------------------------------------------

def _ts(value):
    """A naive datetime from an ISO stamp or a bare date, else None."""
    try:
        return datetime.fromisoformat(str(value)[:19])
    except (TypeError, ValueError):
        return None


def fetch_recurring() -> list:
    out = _run("aspirations-query.sh", "--goal-field", "recurring", "true", "--full")
    data = json.loads(out) if out.strip() else []
    return data if isinstance(data, list) else []


def fetch_journal(since_day: date, today: date) -> tuple:
    """Every journal record dated since_day..today, one read per day."""
    dates, records = [], []
    day = since_day
    while day <= today:
        out = _run("journal-read.sh", "--date", day.isoformat())
        recs = json.loads(out) if out.strip() else []
        if not isinstance(recs, list):
            raise RuntimeError("journal-read.sh --date %s did not return a list" % day)
        dates.append(day.isoformat())
        records.extend(recs)
        day += timedelta(days=1)
    return dates, records


def fetch_asp_titles() -> dict:
    """{asp_id: title} from the world and agent `--summary` lines."""
    titles = {}
    for args in (("--summary",), ("--source", "agent", "--summary")):
        for line in _run("aspirations-read.sh", *args).splitlines():
            asp_id, sep, rest = line.partition(": ")
            cut = rest.rfind(" [")
            if sep and cut > 0:
                titles.setdefault(asp_id.strip(), rest[:cut])
    return titles


def build_window(records: list, rows: list, titles: dict, since: datetime,
                 include_recurring: bool, dates: list) -> dict:
    """PURE. Journal records + live goal rows -> the report-window packet."""
    by_id = {}
    for r in rows:
        gid = (r.get("id") or r.get("goal_id")) if isinstance(r, dict) else None
        if gid and (gid not in by_id or by_id[gid].get("status") == "superseded"):
            by_id[gid] = r
    ids, mentions, sessions = [], 0, []
    for rec in records:
        if not isinstance(rec, dict):
            raise RuntimeError("a journal record is not an object: %r" % (rec,))
        goals = rec.get("goals_completed", [])
        if not isinstance(goals, list):
            raise RuntimeError("journal session %s: goals_completed is not a list"
                               % rec.get("session"))
        sessions.append(rec.get("session"))
        for gid in goals:
            mentions += 1
            if gid not in ids:
                ids.append(gid)
    since_day = since.date().isoformat()
    kept, unresolved, excluded, groups = [], [], [], {}
    placed = {"completed_at": 0, "completed_date": 0, "last_achieved_at": 0, "journal": 0}
    debt_rows = []
    for gid in ids:
        row = by_id.get(gid)
        if row is None:
            kept.append(gid)
            unresolved.append(gid)
            continue
        recurring = bool(row.get("recurring"))
        if recurring and not include_recurring:
            excluded.append({"id": gid, "reason": "recurring"})
            continue
        if recurring:
            stamp, key = _ts(row.get("lastAchievedAt") or row.get("last_achieved_at")), "last_achieved_at"
        else:
            stamp, key = _ts(row.get("completed_at")), "completed_at"
        if stamp is None and not recurring and row.get("completed_date"):
            key = "completed_date"
            before = str(row.get("completed_date"))[:10] < since_day
        elif stamp is None:
            key, before = "journal", False
        else:
            before = stamp < since
        if before:
            excluded.append({"id": gid, "reason": "before_since"})
            continue
        placed[key] += 1
        kept.append(gid)
        asp_id = row.get("asp_id") or row.get("aspiration_id")
        group = groups.setdefault(asp_id, {"asp_id": asp_id, "asp_title": titles.get(asp_id),
                                           "source": row.get("source"), "goals": []})
        title = (row.get("title") or "").strip()
        group["goals"].append({"id": gid, "title": title, "recurring": recurring})
        keys = row.get("closes_knowledge_debt")
        if isinstance(keys, list) and keys:
            debt_rows.append({"goal_id": gid, "title": title, "node_keys": [str(k) for k in keys]})
    node_keys = []
    for d in debt_rows:
        node_keys.extend(k for k in d["node_keys"] if k not in node_keys)
    by_asp = sorted(groups.values(), key=lambda g: (-len(g["goals"]), str(g["asp_id"])))
    return {
        "mode": "journal",
        "since": since.isoformat(),
        "journal": {"dates": dates, "records": len(records), "sessions": sessions,
                    "goal_mentions": mentions},
        "goals_completed": kept,
        "count": len(kept),
        "by_aspiration": by_asp,
        "aspirations": len(by_asp),
        "unresolved": unresolved,
        "excluded": excluded,
        "placed_by": placed,
        "debt_closures": {"events": len(debt_rows), "node_keys": node_keys,
                          "sample": debt_rows[:3]},
        "coverage": "goal ids from this agent's journal, every record dated %s..%s; joined "
                    "to the live world+agent queues; an unresolved id is not in the live "
                    "queue (evicted, or archived with its aspiration)"
                    % (dates[0] if dates else since_day, dates[-1] if dates else since_day),
    }


# ---- user goals (--user-goals) ----------------------------------------------

def fetch_user_candidates(agent: str) -> list:
    """[(source, candidates)] by the SSOT predicate, world queue then this agent's."""
    from _paths import WORLD_DIR, agent_dir  # noqa: WPS433
    from completion_digest import load_population_predicate  # noqa: WPS433

    pred = load_population_predicate()
    if pred is None:
        raise RuntimeError("audit-user-to-agent predicate did not load")
    world = Path(WORLD_DIR) / "aspirations.jsonl" if WORLD_DIR else None
    if world is None or not world.is_file():
        raise RuntimeError("world aspirations store not readable: %s" % world)
    return [("world", pred("world", world)),
            ("agent", pred("agent", agent_dir(agent) / "aspirations.jsonl"))]


def build_user_goals(sources: list, since) -> dict:
    """PURE. Predicate candidates -> the user-goal list (questions left out of count)."""
    goals, questions, seen = [], 0, set()
    for label, cands in sources:
        for c in cands:
            g = c.get("goal") or {}
            gid = g.get("id")
            if not gid or gid in seen:
                continue
            seen.add(gid)
            if c.get("question"):
                questions += 1
                continue
            created = _ts(g.get("created_at") or g.get("created"))
            goals.append({"id": gid, "title": (g.get("title") or "").strip(),
                          "asp_id": c.get("aspiration_id"), "source": label,
                          "status": g.get("status"), "shape": c.get("shape"),
                          "deliberate": bool(c.get("deliberate")),
                          "created_at": g.get("created_at") or g.get("created"),
                          "new_in_window": bool(since and created and created >= since)})
    return {"mode": "user-goals",
            "user_goals": {"count": len(goals), "goals": goals,
                           "questions_left_out": questions}}


def _fail(msg: str) -> int:
    sys.stderr.write("recent-completions-packet: %s -- no packet printed\n" % msg)
    return 2


def render(p: dict) -> str:
    L = ["=== RECENT COMPLETIONS PACKET ===",
         "returned %d of %d eligible non-recurring closes%s"
         % (p["returned"], p["eligible_total"],
            "  (more available -- raise --limit)" if p["window_saturated"] else ""),
         "outcome_note absent on %d of %d shown" % (p["notes_absent"], p["returned"]),
         ""]
    for c in p["completions"]:
        L.append("- %s  [%s]  %s" % (c["goal_id"], c.get("outcome_class") or "-",
                                     c.get("completed_date") or "-"))
        L.append("    %s" % c["title"][:150])
        if c["description"]:
            L.append("    desc: %s%s" % (c["description"][:220],
                                         " ..." if c["description_truncated"] else ""))
        if c["note_status"] == "present":
            L.append("    note: %s ..." % c["outcome_note"][:220])
        else:
            L.append("    note: ABSENT -- %s" % c["note_fallback"])
        L.append("")
    L.append("hypothesis stages (unfiltered; stage is the live discriminator, not status):")
    for k, v in sorted(p["hypothesis_stage_histogram"].items(), key=lambda kv: -kv[1]):
        L.append("    %-22s %d" % (k, v))
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--since", default="")
    ap.add_argument("--desc-chars", type=int, default=400)
    ap.add_argument("--json", action="store_true")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--journal", action="store_true",
                      help="the report window from the journal (needs --since)")
    mode.add_argument("--user-goals", action="store_true",
                      help="open goals with user in participants")
    ap.add_argument("--include-recurring", action="store_true",
                    help="with --journal: keep recurring closes")
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT", ""),
                    help="with --user-goals: whose queue (default: $MIND_AGENT)")
    a = ap.parse_args()
    if a.include_recurring and not a.journal:
        return _fail("--include-recurring needs --journal")
    since = _ts(a.since) if a.since else None
    if (a.journal or a.user_goals) and a.since and since is None:
        return _fail("--since %r is not an ISO date or timestamp" % a.since)
    if a.journal:
        if since is None:
            return _fail("--journal needs --since")
        try:
            today = datetime.now(timezone.utc).date()
            dates, records = fetch_journal(since.date(), today)
            rows = fetch_completed() + (fetch_recurring() if a.include_recurring else [])
            out = build_window(records, rows, fetch_asp_titles(), since,
                               a.include_recurring, dates)
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
            return _fail(str(exc))
        print(json.dumps(out, indent=2))
        return 0
    if a.user_goals:
        if not a.agent:
            return _fail("--user-goals needs --agent (or MIND_AGENT)")
        try:
            out = build_user_goals(fetch_user_candidates(a.agent), since)
        except (RuntimeError, ValueError, OSError) as exc:
            return _fail(str(exc))
        print(json.dumps(out, indent=2))
        return 0
    packet = build_packet(fetch_completed(), fetch_stage_histogram(),
                          limit=a.limit, since=a.since, desc_chars=a.desc_chars)
    print(json.dumps(packet, indent=2) if a.json else render(packet))
    return 0


if __name__ == "__main__":
    sys.exit(main())
