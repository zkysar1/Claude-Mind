#!/usr/bin/env python3
"""sprint-facts — the facts /sprint-planning gathers by hand, on one sheet.

Item 62 of the research hub's LLM-call inventory. /sprint-planning Phases 1-3
have the model run a dozen reads and do arithmetic over them before any of its
real judgment starts: the Phase 1 snapshot counts, the flow ledger line, each
live agent's selector top picks, L2's routing mismatches (with the
intended_agent key's presence count, rb-5542), L4's cadence-fiction and stale
ratios (the guard-4732 formula, from the goal record), L6's zombie candidates
and L7's tier counts. This script does those reads and sums. The model keeps
every judgment: duplicates, priorities, routed-back work, directive verdicts,
and the verified apply.

Reads only. Each source that cannot be read prints NOT READ with the reason,
never a zero (guard-963), so a reader can tell "none" from "unknown".

Usage: sprint-facts.sh [--top N] [--json]
       sprint-facts.py --selftest
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash" argv[0])

try:
    from aspirations import TERMINAL_GOAL_STATUSES  # the single source of truth
except Exception:  # noqa: BLE001 — keep the sheet usable if the import breaks
    TERMINAL_GOAL_STATUSES = {"completed", "skipped", "expired", "decomposed",
                              "superseded"}

# L2: 'either' is the widened routing value; anything else must be a live agent.
ROUTING_WIDE = {"either"}
ZOMBIE_RATIO = 0.8
TIMEOUT_S = 120


# ── pure helpers ───────────────────────────────────────────────────────────

def _ts(raw):
    """A naive-UTC datetime from an ISO stamp, or None."""
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return datetime.fromisoformat(raw.strip().replace("Z", "")[:19])
    except ValueError:
        return None


def _goals(asps):
    for a in asps or []:
        for g in a.get("goals") or []:
            if isinstance(g, dict):
                yield a, g


def _open(g):
    return g.get("status") not in TERMINAL_GOAL_STATUSES


def snapshot_counts(asps, now):
    """Phase 1 step 3's counts over the given aspirations."""
    c = {"active_aspirations": len(asps or []), "non_terminal_goals": 0,
         "candidates": 0, "blocked": 0, "user_routed": 0,
         "recurring_open": 0, "recurring_overdue": 0}
    for _, g in _goals(asps):
        if not _open(g):
            continue
        c["non_terminal_goals"] += 1
        st = g.get("status")
        if st == "candidate":
            c["candidates"] += 1
        if st == "blocked":
            c["blocked"] += 1
        if "user" in (g.get("participants") or []):
            c["user_routed"] += 1
        if g.get("recurring"):
            c["recurring_open"] += 1
            last, iv = _ts(g.get("lastAchievedAt")), g.get("interval_hours")
            if (last and isinstance(iv, (int, float)) and iv > 0
                    and (now - last).total_seconds() / 3600.0 > iv):
                c["recurring_overdue"] += 1
    return c


def recurring_ratios(asps, now):
    """L4's evidence, from the goal record (guard-4732, guard-5039): average
    achieved gap = (lastAchievedAt - created_at) / achievedCount hours;
    fiction = that gap / interval_hours; stale = hours since lastAchievedAt /
    that gap. Goals that never achieved, or lack a field, are listed with the
    missing field named instead of a ratio."""
    rows = []
    for _, g in _goals(asps):
        if not g.get("recurring") or not _open(g):
            continue
        gid, iv = g.get("id"), g.get("interval_hours")
        last = _ts(g.get("lastAchievedAt"))
        born = _ts(g.get("created_at") or g.get("created"))
        n = g.get("achievedCount")
        missing = [k for k, ok in (("interval_hours", isinstance(iv, (int, float)) and iv > 0),
                                   ("lastAchievedAt", last is not None),
                                   ("created_at", born is not None),
                                   ("achievedCount", isinstance(n, int) and n > 0)) if not ok]
        if missing:
            rows.append({"id": gid, "missing": missing})
            continue
        gap = (last - born).total_seconds() / 3600.0 / n
        if gap <= 0:
            rows.append({"id": gid, "missing": ["a positive achieved gap"]})
            continue
        since = (now - last).total_seconds() / 3600.0
        rows.append({"id": gid, "interval_hours": iv, "avg_gap_h": round(gap, 1),
                     "fiction": round(gap / iv, 2), "stale": round(since / gap, 2),
                     "intended_agent": g.get("intended_agent")})
    return sorted(rows, key=lambda r: (-r.get("stale", -1), str(r["id"])))


def zombie_candidates(asps):
    """L6: completion >= 0.8 with every open goal blocked or deferred."""
    out = []
    for a in asps or []:
        gs = [g for g in a.get("goals") or [] if isinstance(g, dict)]
        if not gs:
            continue
        done = sum(1 for g in gs if g.get("status") == "completed")
        rest = [g for g in gs if _open(g)]
        if not rest or done / len(gs) < ZOMBIE_RATIO:
            continue
        if all(g.get("status") == "blocked" or g.get("defer_reason") for g in rest):
            out.append({"id": a.get("id"), "title": (a.get("title") or "")[:80],
                        "completed": done, "goals": len(gs),
                        "remaining": [g.get("id") for g in rest]})
    return out


def routing_mismatches(rows_by_agent, roster):
    """L2 over the per-agent selector rows (never the compact, rb-5542): rows
    whose intended_agent is set but names neither a live agent nor 'either',
    with how many rows carry the key at all."""
    live = set(roster)
    seen, present, total, bad = set(), 0, 0, {}
    for rows in rows_by_agent.values():
        for r in rows or []:
            gid = r.get("goal_id")
            if gid in seen:
                continue
            seen.add(gid)
            total += 1
            ia = r.get("intended_agent")
            if ia is None:
                continue
            present += 1
            if ia not in live and ia not in ROUTING_WIDE:
                bad.setdefault(str(ia), []).append(gid)
    return {"rows": total, "intended_agent_present": present,
            "mismatches": {k: sorted(v) for k, v in sorted(bad.items())}}


def top_picks(rows, n):
    return [{"goal_id": r.get("goal_id"), "score": r.get("score"),
             "title": (r.get("title") or "")[:70]} for r in (rows or [])[:n]]


# ── reads ──────────────────────────────────────────────────────────────────

def _run(argv, agent=None):
    """(stdout, None) or (None, reason). Never raises."""
    env = dict(os.environ)
    if agent:
        env["MIND_AGENT"] = agent
        env["MIND_AGENT"] = agent
    try:
        p = subprocess.run(argv, capture_output=True, text=True, env=env,
                           encoding="utf-8", errors="replace", timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, f"{e.__class__.__name__}: {str(e)[:120]}"
    if p.returncode != 0:
        return None, f"exit {p.returncode}: {(p.stderr or p.stdout).strip()[:160]}"
    return p.stdout, None


def _json(argv, agent=None):
    out, err = _run(argv, agent)
    if err:
        return None, err
    try:
        return json.loads(out), None
    except ValueError as e:
        return None, f"not JSON ({e})"


def _sh(name, *args):
    return bash_cmd(HERE / name, *args)


def gather(top):
    facts, notread = {}, {}
    ts, err = _json(_sh("team-state-read.sh", "--json"))
    roster = sorted((ts or {}).get("agent_status", {}) or {}) if not err else []
    if err or not roster:
        notread["roster"] = err or "agent_status is empty"
    facts["roster"] = roster

    world, err = _json(_sh("aspirations-read.sh", "--active"))
    if err:
        notread["world aspirations"] = err
    asps = list(world or [])
    for a in roster:
        mine, err = _json(_sh("aspirations-read.sh", "--active", "--source", "agent"), a)
        if err:
            notread[f"{a} aspirations"] = err
        else:
            asps += list(mine or [])

    rows_by_agent = {}
    for a in roster:
        rows, err = _json(_sh("goal-selector.sh", "select"), a)
        if err or not isinstance(rows, list):
            notread[f"{a} selector"] = err or "not a JSON array"
            continue
        rows_by_agent[a] = rows
    me = os.environ.get("MIND_AGENT") or (roster[0] if roster else None)
    n_scan = len(rows_by_agent.get(me, [])) if me in rows_by_agent else None

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    facts["counts"] = snapshot_counts(asps, now)
    facts["counts"]["selectable_for_" + str(me)] = n_scan
    if n_scan is not None:
        out, err = _run([sys.executable, str(HERE / "goal-flow-report.py"), "--ledger",
                         "--selector-scan", str(n_scan)])
        facts["flow_ledger"] = out.strip() if out else None
        if err:
            notread["flow ledger"] = err
    else:
        facts["flow_ledger"] = None
        notread["flow ledger"] = "no selector scan for " + str(me)
    facts["top_picks"] = {a: top_picks(r, top) for a, r in rows_by_agent.items()}
    facts["routing"] = routing_mismatches(rows_by_agent, roster)
    facts["recurring"] = recurring_ratios(asps, now)
    facts["zombies"] = zombie_candidates(asps)
    out, err = _run(_sh("groom-tiers.sh"))
    facts["tiers"] = out.strip() if out else None
    if err:
        notread["tier counts"] = err
    facts["not_read"] = notread
    return facts


def render(f, top):
    L = ["SPRINT FACTS (sprint-facts.sh; reads only — judgments stay with the model)"]
    L.append("roster: " + (", ".join(f["roster"]) or "NOT READ"))
    L.append("counts: " + ", ".join(f"{k} {v}" for k, v in f["counts"].items()))
    L.append("flow ledger (verbatim): " + (f["flow_ledger"] or "NOT READ"))
    for a, picks in f["top_picks"].items():
        L.append(f"top {top} for {a}:")
        L += [f"  {p['score']:>8}  {p['goal_id']}  {p['title']}" for p in picks]
    r = f["routing"]
    L.append(f"routing: {len(r['mismatches'])} unlisted value(s); intended_agent"
             f" present on {r['intended_agent_present']} of {r['rows']} selector rows")
    L += [f"  {k}: {', '.join(v)}" for k, v in r["mismatches"].items()]
    rec = f["recurring"]
    L.append(f"recurring (guard-4732; fiction = avg gap / interval, stale = since"
             f" last / avg gap): {len(rec)} open")
    for x in rec:
        if "missing" in x:
            L.append(f"  {x['id']}: no ratio, missing {', '.join(x['missing'])}")
        else:
            L.append(f"  {x['id']}: stale {x['stale']}  fiction {x['fiction']}"
                     f"  (avg gap {x['avg_gap_h']}h vs {x['interval_hours']}h)")
    L.append(f"zombie candidates (completion >= {ZOMBIE_RATIO}, rest blocked or"
             f" deferred): {len(f['zombies'])}")
    L += [f"  {z['id']} {z['completed']}/{z['goals']}  remaining"
          f" {', '.join(map(str, z['remaining']))}  {z['title']}" for z in f["zombies"]]
    L.append("tiers (groom-tiers.sh, verbatim):")
    L += ["  " + ln for ln in (f["tiers"] or "NOT READ").splitlines()]
    for k, v in f["not_read"].items():
        L.append(f"NOT READ {k}: {v}")
    return "\n".join(L)


# ── selftest ───────────────────────────────────────────────────────────────

def _selftest():
    now = datetime(2026, 12, 10, 12, 0, 0)
    asps = [
        {"id": "asp-1", "title": "zombie", "goals": [
            {"id": "g-1-1", "status": "completed"}, {"id": "g-1-2", "status": "completed"},
            {"id": "g-1-3", "status": "completed"}, {"id": "g-1-4", "status": "completed"},
            {"id": "g-1-5", "status": "blocked"}]},
        {"id": "asp-2", "title": "live", "goals": [
            {"id": "g-2-1", "status": "pending", "participants": ["agent", "user"]},
            {"id": "g-2-2", "status": "pending", "recurring": True, "interval_hours": 6,
             "created_at": "2026-12-01T12:00:00", "lastAchievedAt": "2026-12-09T12:00:00",
             "achievedCount": 8},
            {"id": "g-2-3", "status": "pending", "recurring": True, "interval_hours": 6},
            {"id": "g-2-4", "status": "candidate"}]},
    ]
    c = snapshot_counts(asps, now)
    assert c == {"active_aspirations": 2, "non_terminal_goals": 5, "candidates": 1,
                 "blocked": 1, "user_routed": 1, "recurring_open": 2,
                 "recurring_overdue": 1}, c
    rec = recurring_ratios(asps, now)
    assert rec[0]["id"] == "g-2-2" and rec[0]["avg_gap_h"] == 24.0, rec
    assert rec[0]["fiction"] == 4.0 and rec[0]["stale"] == 1.0, rec
    assert rec[1] == {"id": "g-2-3", "missing": ["lastAchievedAt", "created_at",
                                                 "achievedCount"]}, rec
    z = zombie_candidates(asps)
    assert [x["id"] for x in z] == ["asp-1"] and z[0]["remaining"] == ["g-1-5"], z
    rows = {"alpha": [{"goal_id": "g-1", "intended_agent": "alpha"},
                      {"goal_id": "g-2", "intended_agent": "any"},
                      {"goal_id": "g-3"}],
            "bravo": [{"goal_id": "g-2", "intended_agent": "any"},
                      {"goal_id": "g-4", "intended_agent": "either"},
                      {"goal_id": "g-5", "intended_agent": "delta"}]}
    r = routing_mismatches(rows, ["alpha", "bravo"])
    assert r == {"rows": 5, "intended_agent_present": 4,
                 "mismatches": {"any": ["g-2"], "delta": ["g-5"]}}, r
    sheet = render({"roster": ["alpha"], "counts": c, "flow_ledger": None,
                    "top_picks": {"alpha": top_picks([{"goal_id": "g-1", "score": 9.5,
                                                       "title": "t"}], 3)},
                    "routing": r, "recurring": rec, "zombies": z, "tiers": None,
                    "not_read": {"flow ledger": "exit 2: x"}}, 3)
    assert "flow ledger (verbatim): NOT READ" in sheet and "NOT READ flow ledger" in sheet
    print("sprint-facts selftest: OK")
    return 0


def main(argv):
    top, as_json = 10, False
    it = iter(argv)
    for a in it:
        if a == "--selftest":
            return _selftest()
        if a == "--json":
            as_json = True
        elif a == "--top":
            top = int(next(it, 10))
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0
        else:
            print(f"sprint-facts: unknown argument {a}", file=sys.stderr)
            return 2
    f = gather(top)
    print(json.dumps(f, ensure_ascii=False, indent=1) if as_json else render(f, top))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
