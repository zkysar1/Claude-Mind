#!/usr/bin/env python3
"""groom-candidates — /reflect-maintain --curate-aspirations Steps 1 and 3's bookkeeping.

Step 1 had the model apply predicates 1a-1e to every pending or blocked goal
(3,063 non-recurring ones at the step's own measurement) from a load line the
step itself said was the wrong one (the compact file omits goals, and the
default query projection omits claimed_by and claimed_by_sid, so every
ownership guard read "null -> safe to mutate", guard-1424). Step 3 copied the
claim guard four times, once per decision kind, and kept the skip counters by
hand. The judgement in between (Step 2: the evidence cross-reference and the
COMPLETE / SKIP / SCOPE-DOWN / UNBLOCK / KEEP verdict) stays the model's.

  scan  [--top N] [--json]
      Loads pending and blocked goals with --full, drops recurring ones and
      applies, per goal:
        1a  started, and stale: last_touch = max(last_modified,
            defer_reason_set_at, started, release_negatives[].at |
            released_at) older than 14 days, no defer_reason, no claim, no
            verification.preconditions, no blocked_by (g-378-18521: a stored
            wait is not stale). achievedCount == 0 always holds here, since
            recurring goals are skipped.
        1b  blocked_by non-empty and every dependency completed or skipped
            (looked up across every goal, by id within the same queue)
        1c  deferred_until has passed
        1d  started, and its aspiration is at least 50% done
            (aspirations-read.sh --summary)
        1e  defer_reason names infrastructure (blocked, unavailable, down,
            infrastructure): listed as `1e?`, because whether a
            decisions_locked entry still backs it is the model's check
      then classifies each candidate with felt-sense-ownership.classify
      (phase 2) and prints the tally, then one line per candidate, oldest
      last_touch first.
  apply [--json]       decisions as JSON on stdin:
      [{"goal_id", "source", "decision": complete|skip|scope-down|unblock,
        "reason", "evidence", "description"?, "orphaned_deferral"?: true}]
      Re-reads each goal live and re-classifies it (anything but mutable is
      skipped and counted, fail closed), writes through
      aspirations-update-goal.sh (unblock: blocked_by [], and with
      orphaned_deferral also deferred_until and defer_reason null), appends the
      aspiration_grooming evolution event, then completes any touched
      aspiration with no recurring goal whose goals are all completed or
      skipped, and prints the mandatory tally with real counts.

Exit: 0 answered; 2 the goal read failed or came back empty (a live queue is
never empty, guard-2298); 3 bad decisions input.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

_spec = importlib.util.spec_from_file_location("felt_sense_ownership", SCRIPT_DIR / "felt-sense-ownership.py")
fso = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fso)

STALE = timedelta(days=14)
TIMEOUT = 180
OTHER_STATUSES = "in-progress,completed,skipped,expired,decomposed,superseded,candidate"
INFRA_RX = re.compile(r"\b(blocked|unavailable|down|infrastructure)\b", re.I)
SUMMARY_RX = re.compile(r"^(asp-\d+): .*\[[A-Z_-]+\] \((\d+) pending, (\d+) done of (\d+)")
DECISIONS = ("complete", "skip", "scope-down", "unblock")


class ReadFailed(Exception):
    pass


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
    return p.returncode, p.stdout, p.stderr


def _src(g):
    return str(g.get("source") or "world")


def _gid(g):
    return str(g.get("goal_id") or g.get("id") or "")


def last_touch(g):
    ts = [g.get("last_modified"), g.get("defer_reason_set_at"), g.get("started")]
    for e in g.get("release_negatives") or []:
        if isinstance(e, dict):
            ts.append(e.get("at") or e.get("released_at"))
    parsed = [t for t in (fso._parse_ts(x) for x in ts) if t is not None]
    return max(parsed) if parsed else None


def _preconditions(g):
    v = g.get("verification")
    return [p for p in ((v.get("preconditions") or []) if isinstance(v, dict) else []) if p]


def reasons(g, now, statuses, progress):
    """The predicates a goal meets, as codes."""
    out = []
    started = not fso._blank(g.get("started"))
    lt = last_touch(g)
    blocked_by = [b for b in (g.get("blocked_by") or []) if b]
    if (started and lt is not None and now - lt > STALE and fso._blank(g.get("defer_reason"))
            and fso._blank(g.get("claimed_by")) and not _preconditions(g) and not blocked_by):
        out.append("1a")
    if blocked_by and all(statuses.get((_src(g), str(b))) in ("completed", "skipped") for b in blocked_by):
        out.append("1b")
    du = fso._parse_ts(g.get("deferred_until"))
    if du is not None and du < now:
        out.append("1c")
    done, total = progress.get((_src(g), str(g.get("asp_id") or "")), (0, 0))
    if started and total and done >= total * 0.5:
        out.append("1d")
    dr = g.get("defer_reason")
    if isinstance(dr, str) and INFRA_RX.search(dr):
        out.append("1e?")
    return out


def _rows(out):
    rows = fso.load_rows(out)
    if rows is None:
        raise ReadFailed(f"unparseable query output ({len(out or '')} bytes)")
    return rows


def load(run):
    rc, out, err = run("aspirations-query.sh", "--goal-status", "pending,blocked", "--full")
    if rc != 0:
        raise ReadFailed(f"aspirations-query.sh pending,blocked rc={rc}: {(err or '').strip()[:200]}")
    goals = _rows(out)
    if not goals:
        raise ReadFailed("the pending,blocked read returned no goals")
    statuses = {(_src(g), _gid(g)): g.get("status") for g in goals}
    rc, out, err = run("aspirations-query.sh", "--goal-status", OTHER_STATUSES)
    other_ok = rc == 0
    if other_ok:
        for g in _rows(out):
            statuses[(_src(g), _gid(g))] = g.get("status")
    progress = {}
    for src in ("world", "agent"):
        rc, out, _err = run("aspirations-read.sh", "--summary", "--source", src)
        if rc == 0:
            for line in out.splitlines():
                m = SUMMARY_RX.match(line.strip())
                if m:
                    progress[(src, m.group(1))] = (int(m.group(3)), int(m.group(4)))
    return goals, statuses, progress, other_ok


def scan(goals, statuses, progress, now, agent, sid):
    seen, cands = set(), []
    for g in goals:
        key = (_src(g), _gid(g))
        if key in seen or g.get("recurring") is True:
            continue
        seen.add(key)
        rs = reasons(g, now, statuses, progress)
        if rs:
            cands.append((g, rs))
    res = fso.run([g for g, _ in cands], agent, sid, now, 2)
    owners = {(_src(g), _gid(g)): fso.classify(g, agent, sid, now, 2) for g, _ in cands}
    by = {c: 0 for c in ("1a", "1b", "1c", "1d", "1e?")}
    rows = []
    for g, rs in cands:
        for r in rs:
            by[r] += 1
        lt = last_touch(g)
        rows.append({"goal_id": _gid(g), "source": _src(g), "asp_id": g.get("asp_id"), "reasons": rs,
                     "owner": owners[(_src(g), _gid(g))], "last_touch": lt.isoformat() if lt else None,
                     "title": str(g.get("title") or "")[:120]})
    rows.sort(key=lambda r: r["last_touch"] or "0000")
    c = res["counts"]
    line = (f"{len(rows)} candidates (1a={by['1a']} 1b={by['1b']} 1c={by['1c']} 1d={by['1d']} 1e?={by['1e?']}), "
            f"{c['mutable']} mutable, {c['foreign_sid']} foreign sid, {c['absent_sid']} absent sid, "
            f"{c['partner']} partner")
    return {"line": line, "candidates": rows, "by_reason": by, "owners": c}


def _read_goal(gid, source, run):
    rc, out, _err = run("aspirations-query.sh", "--goal-field", "id", gid, "--full")
    if rc != 0:
        return None
    rows = fso.load_rows(out) or []
    return next((r for r in rows if _gid(r) == gid and _src(r) == source), None)


def _log(event_details, today, run):
    row = {"date": today, "event": "aspiration_grooming", "details": event_details}
    return run("evolution-log-append.sh", stdin=json.dumps(row, ensure_ascii=False))[0] == 0


def apply(decisions, agent, sid, now, run):
    counts = {"mutated": 0, "foreign_sid": 0, "absent_sid": 0, "partner": 0, "unreadable": 0, "failed": 0}
    by = {d: 0 for d in DECISIONS}
    details, touched = [], set()
    today = now.date().isoformat()
    for d in decisions:
        gid, src, kind = str(d["goal_id"]), str(d.get("source") or "world"), d["decision"]
        g = _read_goal(gid, src, run)
        if g is None:
            counts["unreadable"] += 1
            details.append(f"{gid}: not re-read, skipped")
            continue
        verdict = fso.classify(g, agent, sid, now, 2)
        if verdict != "mutable":
            counts[verdict] += 1
            details.append(f"{gid}: skipped ({verdict})")
            continue
        base = ["--source", src, gid]
        writes = {"complete": [("status", "completed")], "skip": [("status", "skipped")],
                  "scope-down": [("description", str(d.get("description") or ""))],
                  "unblock": [("blocked_by", "[]")]}[kind]
        if kind == "unblock" and d.get("orphaned_deferral"):
            writes += [("deferred_until", "null"), ("defer_reason", "null")]
        ok = True
        for field, value in writes:
            rc, _o, err = run("aspirations-update-goal.sh", *base, field, value)
            if rc != 0:
                ok = False
                details.append(f"{gid}: {field} write failed rc={rc}: {(err or '').strip()[:160]}")
                break
        if not ok:
            counts["failed"] += 1
            continue
        counts["mutated"] += 1
        by[kind] += 1
        touched.add((src, str(g.get("asp_id") or "")))
        verb = {"complete": "completed", "skip": "skipped", "scope-down": "scoped_down",
                "unblock": "unblocked"}[kind]
        ev = f" (evidence: {d['evidence']})" if d.get("evidence") else ""
        if not _log(f"{verb} {gid}: {d.get('reason', '')}{ev}", today, run):
            details.append(f"{gid}: evolution-log append failed")
    completed_asps = []
    for src, asp in sorted(touched):
        if not asp:
            continue
        rc, out, _err = run("aspirations-read.sh", "--source", src, "--id", asp)
        try:
            a = json.loads(out) if rc == 0 else None
        except ValueError:
            a = None
        goals = (a or {}).get("goals") or []
        if not goals or any(x.get("recurring") for x in goals):
            continue
        if all(x.get("status") in ("completed", "skipped") for x in goals):
            if run("aspirations-complete.sh", "--source", src, asp)[0] == 0:
                completed_asps.append(f"{asp}@{src}")
            else:
                details.append(f"{asp}: aspirations-complete.sh failed")
    n = len(decisions)
    line = (f"{n} candidates — {counts['mutated']} mutated, {counts['foreign_sid']} skipped (foreign sid), "
            f"{counts['absent_sid']} skipped (absent sid), {counts['partner']} skipped (partner)")
    if counts["unreadable"] or counts["failed"]:
        line += f", {counts['unreadable']} not re-read, {counts['failed']} write failed"
    return {"line": line, "counts": counts, "by_decision": by, "aspirations_completed": completed_asps,
            "details": details}


def parse_decisions(text):
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("decisions must be a JSON list")
    for i, d in enumerate(data):
        if not isinstance(d, dict) or not d.get("goal_id") or d.get("decision") not in DECISIONS:
            raise ValueError(f"decision {i} needs goal_id and decision in {DECISIONS}")
        if d["decision"] == "scope-down" and not str(d.get("description") or "").strip():
            raise ValueError(f"decision {i}: scope-down needs a description")
    return data


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="groom-candidates.sh",
        description="Aspiration grooming's mechanical half: scan (Step 1 predicates 1a-1e plus the "
                    "ownership verdict) or apply (Step 3 writes behind a live re-check, the evolution "
                    "event, the aspiration-completion sweep and the tally).")
    ap.add_argument("action", choices=["scan", "apply"])
    ap.add_argument("--top", type=int, default=0, help="scan: print at most N candidate lines (0 = all)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    agent, sid = os.environ.get("MIND_AGENT", ""), os.environ.get("MIND_SID", "")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if a.action == "apply":
        try:
            decisions = parse_decisions(sys.stdin.read())
        except ValueError as e:
            print(f"groom-candidates: {e}", file=sys.stderr)
            return 3
        res = apply(decisions, agent, sid, now, _run)
        print(json.dumps(res, indent=1, ensure_ascii=False) if a.json else res["line"])
        if not a.json:
            for x in res["details"]:
                print(f"  {x}")
            for x in res["aspirations_completed"]:
                print(f"  aspiration completed: {x}")
        return 0
    try:
        goals, statuses, progress, other_ok = load(_run)
    except ReadFailed as e:
        print(f"groom-candidates: REFUSED, {e}", file=sys.stderr)
        return 2
    res = scan(goals, statuses, progress, now, agent, sid)
    if not other_ok:
        res["line"] += " (1b unchecked: the status read of non-open goals failed)"
    if a.json:
        print(json.dumps(res, indent=1, ensure_ascii=False))
    else:
        print(res["line"])
        rows = res["candidates"][: a.top] if a.top else res["candidates"]
        for r in rows:
            print(f"  {r['goal_id']}@{r['source']} [{','.join(r['reasons'])}] {r['owner']} "
                  f"last_touch={r['last_touch']} {r['title']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
