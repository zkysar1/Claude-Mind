#!/usr/bin/env python3
"""backlog-report.py — the /backlog-report skill as a script.

The skill was prose the model walked line by line on every run: six store
reads, six index builds, eight markdown sections with exact column, truncation
and sort rules, a credential scrub, a file write and a terminal summary. None
of it needs judgment, so this script does all of it and the model only runs it
and relays the summary.

Reads (each through its own wrapper, so the daemon answers as it does for the
model):
  aspirations-read.sh --source world --active   and   --source agent --active
  goal-selector.sh select                       the scored ranking
  goal-selector.sh blocked                      blocked goals and bottlenecks
  pending-questions-read.sh --status pending    decisions waiting on the user
  backend-cat.sh head <agent dir>/session/pending-questions.yaml --exit-on-drift
                                                 is this box's copy of that file the store's
                                                 (run only when a question has no carrier goal)
  pipeline-read.sh --stage active               active hypotheses
  meta-read.sh improvement-velocity.yaml --json OHS deltas per goal (optional)
  learning-ratio.sh  and  learning-ratio.sh --scope goals   header lines (optional)

The prose read only the world queue (`aspirations-read.sh --active` defaults to
`--source world`), so an agent-queue aspiration never reached the report while
its goals did reach the ranking. Both queues are read here.

THE SCRUB (g-115-5997). The report is rendered from aspiration records, which
are not git-tracked, into a file that is. Before the write every match of the
secret scanner's own `patterns=` line is replaced: a GitHub token becomes
[REDACTED-GITHUB-TOKEN] and an AWS key id becomes AKIA-REDACTED-<last 4>. The
pattern is read from check-no-hardcoded-secrets.sh at run time (guard-1280: one
source for both sinks), by Python's own regex rather than `grep -P`, so a
non-UTF-8 locale cannot empty it (g-115-11860). The script refuses to write,
exit 1, when the pattern is missing, matches the empty string, or fails to
redact a synthetic token of each kind built at run time.

The terminal summary is scrubbed the same way, since it repeats goal titles.

Output: the summary on stdout, and the report at --out (default
<agent dir>/BACKLOG.md), overwritten. --stdout prints the report instead of
writing it. Exit 0 on success, 1 when a required read failed or the scrub
cannot be trusted (nothing is written), 2 on a usage error.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580

TERMINAL = {"completed", "skipped", "expired", "decomposed", "superseded"}
ACTIONABLE = {"pending", "in-progress", "deferred", "blocked"}
PRIORITY_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
PRI_SHORT = {"HIGH": "HIGH", "MEDIUM": "MED", "LOW": "LOW"}
SCANNER = "check-no-hardcoded-secrets.sh"
REASON_LABELS = {
    "infrastructure": "Infrastructure",
    "dependency": "Dependencies",
    "deferred": "Deferred",
    "hypothesis_gate": "Hypothesis Gate",
    "explicit_status": "Explicitly Blocked",
}


class ReadError(RuntimeError):
    pass


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name> and return (rc, stdout, stderr)."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv],
        input=stdin, capture_output=True, text=True, timeout=300,
        cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _read_json(name, *argv, required=True):
    """Run a wrapper and parse its JSON stdout; ReadError when required and it fails."""
    rc, out, err = _run(name, *argv)
    label = " ".join([name, *argv])
    if rc != 0:
        if required:
            raise ReadError(f"{label} exited {rc}: {err.strip()[:300]}")
        return None
    try:
        return json.loads(out)
    except ValueError:
        if required:
            raise ReadError(f"{label} printed no JSON ({len(out)} bytes on stdout)")
        return None


def _read_text(name, *argv):
    rc, out, _err = _run(name, *argv)
    return out.strip() if rc == 0 and out.strip() else None


def _pq_copy_state(pqs):
    """Can the questions read from this box's pending-questions.yaml be reported as the store's?

    A question with no carrier goal comes from <agent dir>/session/pending-questions.yaml.
    Where the agent is not resident that file is a copy, and the continuity pull skips it
    once both sides have moved (guard-4343), so the reader goes on listing questions the
    store closed long ago. Measured 2026-12-19 on such a box (g-353-13779): 23 rows read, 22
    closed in the store and 1 absent from it; six reached a published sprint plan.
    Returns None (no question comes from the file), "same", "differs", or "unread" (the
    comparison could not be made, so the rows are not known to be current).
    """
    if all(q.get("carrier_goal") for q in pqs):
        return None
    d = _agent_dir()
    if d is None:
        return "unread"
    rc, _out, _err = _run("backend-cat.sh", "head",
                          (d / "session" / "pending-questions.yaml").as_posix(), "--exit-on-drift")
    return {0: "same", 3: "differs"}.get(rc, "unread")


# ---------------------------------------------------------------- gather ---

def gather():
    """Phase 1. Returns the raw data; raises ReadError on a required read."""
    aspirations = []
    for source in ("world", "agent"):
        got = _read_json("aspirations-read.sh", "--source", source, "--active")
        if isinstance(got, dict):
            got = got.get("aspirations", [])
        if not isinstance(got, list):
            raise ReadError(f"aspirations-read.sh --source {source} --active: not a list")
        aspirations.extend(a for a in got if isinstance(a, dict))
    scored = _read_json("goal-selector.sh", "select")
    if not isinstance(scored, list):
        raise ReadError("goal-selector.sh select: not a list")
    blocked = _read_json("goal-selector.sh", "blocked")
    if not isinstance(blocked, dict):
        raise ReadError("goal-selector.sh blocked: not an object")
    pqs = _read_json("pending-questions-read.sh", "--status", "pending")
    if not isinstance(pqs, list):
        raise ReadError("pending-questions-read.sh --status pending: not a list")
    pqs = [q for q in pqs if isinstance(q, dict)]
    hyps = _read_json("pipeline-read.sh", "--stage", "active")
    if isinstance(hyps, dict):
        hyps = hyps.get("records", hyps.get("hypotheses", []))
    if not isinstance(hyps, list):
        raise ReadError("pipeline-read.sh --stage active: not a list")
    velocity = _read_json("meta-read.sh", "improvement-velocity.yaml", "--json",
                          required=False)
    ratios = [_read_text("learning-ratio.sh"),
              _read_text("learning-ratio.sh", "--scope", "goals")]
    return {"aspirations": aspirations, "scored": scored, "blocked": blocked,
            "pending_questions": pqs, "pq_copy": _pq_copy_state(pqs),
            "hypotheses": [h for h in hyps if isinstance(h, dict)],
            "velocity": velocity, "ratios": ratios}


# ----------------------------------------------------------------- index ---

def _parse_ts(value):
    if not value:
        return None
    s = str(value).strip().replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(s[:len(_dt.datetime(2000, 1, 1).strftime(fmt))], fmt)
        except ValueError:
            continue
    return None


def interval_hours(goal):
    """The selector's reading: interval_hours, else remind_days x 24, else 24."""
    for key, mult in (("interval_hours", 1), ("remind_days", 24)):
        v = goal.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            return float(v) * mult
    return 24.0


def _velocity_map(velocity):
    entries = []
    if isinstance(velocity, dict):
        entries = velocity.get("entries") or []
    elif isinstance(velocity, list):
        entries = velocity
    out = {}
    for e in entries:
        if not isinstance(e, dict) or not e.get("goal_id"):
            continue
        d = e.get("ohs_delta_since_previous_ohs_run", "no_ohs_data")
        out[e["goal_id"]] = d
    return out


def build(data, now):
    """Phase 2: the indexes every section reads."""
    asps = data["aspirations"]
    score_map = {r.get("goal_id"): r for r in data["scored"] if isinstance(r, dict)}
    blocked_goals = data["blocked"].get("blocked_goals") or []
    blocked_map = {b.get("goal_id"): b for b in blocked_goals if isinstance(b, dict)}
    goal_info = {}
    for a in asps:
        for g in a.get("goals") or []:
            if isinstance(g, dict) and g.get("id"):
                goal_info[g["id"]] = (g, a)

    carriers = {q.get("carrier_goal") for q in data["pending_questions"] if q.get("carrier_goal")}
    all_user = [(g, a) for g, a in goal_info.values()
                if "user" in _participants(g) and g["id"] not in carriers]
    user_goals = [(g, a) for g, a in all_user if g.get("status") in ACTIONABLE]

    recurring = []
    for g, a in goal_info.values():
        if g.get("recurring") is not True or g.get("status") in TERMINAL:
            continue
        ival = interval_hours(g)
        last = _parse_ts(g.get("lastAchievedAt"))
        if last is None:
            overdue = math.inf
            next_due = None
        else:
            overdue = max(0.0, (now - last).total_seconds() / 3600.0 - ival)
            next_due = last + _dt.timedelta(hours=ival)
        recurring.append({"goal": g, "interval": ival, "last": last,
                          "overdue": overdue, "next_due": next_due})
    recurring.sort(key=lambda r: (-r["overdue"],
                                  r["next_due"] or _dt.datetime.max, r["goal"]["id"]))

    today = now.date()
    testable = []
    for h in data["hypotheses"]:
        rne = _parse_ts(h.get("resolves_no_earlier_than"))
        if rne is None or rne.date() <= today:
            testable.append(h)
    testable.sort(key=lambda h: -_num(h.get("confidence"), 0.0))

    vmap = _velocity_map(data["velocity"])
    ohs = {}
    for a in asps:
        deltas, done = [], 0
        for g in a.get("goals") or []:
            if isinstance(g, dict) and g.get("status") == "completed":
                done += 1
                d = vmap.get(g.get("id"), "no_ohs_data")
                if isinstance(d, (int, float)) and not isinstance(d, bool):
                    deltas.append(float(d))
        ohs[a.get("id")] = {"sum": round(sum(deltas), 2) if deltas else None,
                            "scored": len(deltas), "total_completed": done}

    return {"score_map": score_map, "blocked_map": blocked_map, "goal_info": goal_info,
            "user_goals": user_goals, "total_user_routed": len(all_user),
            "recurring": recurring, "testable": testable, "ohs": ohs}


def _participants(goal):
    p = goal.get("participants")
    if isinstance(p, str):
        return [p]
    return [str(x) for x in p] if isinstance(p, list) else []


def _num(v, default=None):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


# ---------------------------------------------------------------- render ---

def _cell(text, limit=None):
    s = " ".join(str(text if text is not None else "").split())
    if limit and len(s) > limit:
        s = s[:limit] + "..."
    return s.replace("|", "\\|")


def _priority(goal, asp):
    p = goal.get("priority") or (asp or {}).get("priority") or "MEDIUM"
    return str(p).upper()


def _recur(goal):
    return f"{interval_hours(goal):g}h" if goal.get("recurring") is True else "—"


def _score(v):
    n = _num(v)
    return f"{n:.1f}" if n is not None else "—"


def _hours(h):
    if h == math.inf:
        return "never done"
    return f"{h:.1f}h" if h > 0 else "—"


def _last_done(last, now):
    if last is None:
        return "never"
    if last.date() == now.date():
        return f"{last:%H:%M} today"
    if last.date() == now.date() - _dt.timedelta(days=1):
        return f"yesterday {last:%H:%M}"
    return f"{last:%Y-%m-%d}"


def _short_date(value):
    d = _parse_ts(value)
    return f"{d:%b} {d.day}" if d else "—"


def _ohs_text(o):
    if not o or o["scored"] == 0:
        return "n/a"
    return f"{o['sum']:+.2f} ({o['scored']}/{o['total_completed']})"


def _unchecked_questions(data):
    """Questions read from a file copy that is not known to match the store ()."""
    if data.get("pq_copy") in (None, "same"):
        return []
    return [q for q in data["pending_questions"] if not q.get("carrier_goal")]


def _unchecked_text(data):
    n = len(_unchecked_questions(data))
    return f" ({n} unchecked)" if n else ""


def _pq_copy_note(data):
    n = len(_unchecked_questions(data))
    if not n:
        return None
    why = ("differs from the store copy" if data.get("pq_copy") == "differs"
           else "could not be compared with the store copy")
    return (f"⚠ {n} pending decision(s) come from this machine's copy of pending-questions.yaml, "
            f"which {why}. They are unchecked: a copy that trails the store lists questions "
            f"already closed. Read the store copy before acting on them.")


def render(data, idx, now):
    """Phase 3: the whole markdown document."""
    out = ["# Backlog Report", "", f"> Generated: {now:%Y-%m-%dT%H:%M:%S}"]
    for line in data["ratios"]:
        out.append(f"> {' '.join(line.split())}" if line else "> (learning ratio unavailable)")
    out += ["", "---", ""]

    pqs = data["pending_questions"]
    user_goals = idx["user_goals"]
    if pqs or user_goals:
        out += ["## Your Action Items", ""]
        if pqs:
            out += ["### Pending Decisions", ""]
            note = _pq_copy_note(data)
            if note:
                out += [f"> {note}", ""]
            out += ["| ID | Date | Question | Agent's Default Action |",
                    "|----|------|----------|-----------------------|"]
            for q in pqs:
                date = str(q.get("created") or q.get("created_at") or q.get("date") or "")[:10]
                mark = " (unchecked)" if note and not q.get("carrier_goal") else ""
                out.append(f"| {_cell(q.get('id'))}{mark} | {_cell(date)} | {_cell(q.get('question'))} "
                           f"| {_cell(q.get('default_action'))} |")
            out.append("")
        if user_goals:
            out += ["### Goals Needing You", ""]
            hist = idx["total_user_routed"] - len(user_goals)
            if hist:
                out += [f"(showing {len(user_goals)} of {idx['total_user_routed']} total "
                        f"user-routed goals;", f"{hist} are completed historical records)", ""]
            out += ["| Goal | Aspiration | Title | Priority | Score | Category |",
                    "|------|------------|-------|----------|-------|----------|"]
            for g, a in user_goals:
                row = idx["score_map"].get(g["id"], {})
                out.append(f"| {g['id']} | {_cell(a.get('id'))} | {_cell(g.get('title'))} "
                           f"| {_priority(g, a)} | {_score(row.get('score'))} "
                           f"| {_cell(g.get('category') or row.get('category') or '—')} |")
            out.append("")

    out += ["## Recommended Next Actions", "",
            "| # | Goal | Aspiration | Title | Score | Priority | Category | Recurring |",
            "|---|------|------------|-------|-------|----------|----------|-----------|"]
    for i, row in enumerate(data["scored"][:10], 1):
        g, a = idx["goal_info"].get(row.get("goal_id"), ({}, {}))
        out.append(f"| {i} | {_cell(row.get('goal_id'))} | {_cell(row.get('aspiration_id'))} "
                   f"| {_cell(row.get('title') or g.get('title'), 50)} | {_score(row.get('score'))} "
                   f"| {_priority(g, a)} | {_cell(row.get('category') or '—')} "
                   f"| {_recur(g) if g else ('yes' if row.get('recurring') else '—')} |")
    out.append("")

    if idx["recurring"]:
        out += ["## Recurring Health", "",
                "| Goal | Title | Interval | Last Done | Overdue By | Streak |",
                "|------|-------|----------|-----------|------------|--------|"]
        for r in idx["recurring"]:
            g = r["goal"]
            out.append(f"| {g['id']} | {_cell(g.get('title'), 40)} | {r['interval']:g}h "
                       f"| {_last_done(r['last'], now)} | {_hours(r['overdue'])} "
                       f"| {g.get('currentStreak') or 0} |")
        out.append("")

    out += _render_aspirations(data, idx)
    out += _render_blocked(data["blocked"])

    if idx["testable"]:
        out += [f"## Hypotheses Ready to Test ({len(idx['testable'])})", "",
                "| ID | Title | Confidence | Type | Category | Window |",
                "|----|-------|------------|------|----------|--------|"]
        for h in idx["testable"]:
            conf = _num(h.get("confidence"))
            out.append(f"| {_cell(h.get('id'))} | {_cell(h.get('title'), 40)} "
                       f"| {f'{conf:.2f}' if conf is not None else '—'} | {_cell(h.get('type') or '—')} "
                       f"| {_cell(h.get('category') or '—')} "
                       f"| {_short_date(h.get('resolves_no_earlier_than'))} – "
                       f"{_short_date(h.get('resolves_by'))} |")
        out.append("")

    s = summary_counts(data, idx)
    out += ["---", "",
            f"**Summary**: {s['aspirations']} aspirations | {s['active_goals']} active goals "
            f"| {s['selectable']} selectable | {s['blocked']} blocked "
            f"| {s['pending_decisions']} pending decisions{s['unchecked']} "
            f"| {s['testable']} testable hypotheses", ""]
    return "\n".join(out)


def _render_aspirations(data, idx):
    out = []
    order = sorted(data["aspirations"],
                   key=lambda a: (PRIORITY_RANK.get(str(a.get("priority", "MEDIUM")).upper(), 1),
                                  str(a.get("id"))))
    for a in order:
        goals = [g for g in a.get("goals") or [] if isinstance(g, dict)]
        done = sum(1 for g in goals if g.get("status") == "completed")
        out += [f"## {a.get('id')}: {_cell(a.get('title'))} [{str(a.get('status', 'active')).upper()}] "
                f"({done}/{len(goals)} goals) | OHS Δ: {_ohs_text(idx['ohs'].get(a.get('id')))}", "",
                f"**Priority**: {str(a.get('priority', 'MEDIUM')).upper()} | "
                f"**Motivation**: {_cell(a.get('motivation') or '—')}", ""]
        live = [g for g in goals if g.get("status") not in TERMINAL]

        def blocked(g):
            return g.get("status") == "blocked" or g.get("id") in idx["blocked_map"]

        def key(g):
            if g.get("status") == "in-progress":
                group = 0
            elif blocked(g):
                group = 2
            elif g.get("status") == "pending":
                group = 1
            else:
                group = 3
            sc = _num(idx["score_map"].get(g.get("id"), {}).get("score"), -math.inf)
            return (group, -sc, str(g.get("id")))

        if live:
            out += ["| Goal | Title | Status | Pri | Score | Category | Skill | Recur | Who |",
                    "|------|-------|--------|-----|-------|----------|-------|-------|-----|"]
            for g in sorted(live, key=key):
                row = idx["score_map"].get(g.get("id"))
                score = "BLK" if blocked(g) and not row else _score((row or {}).get("score"))
                out.append(f"| {g.get('id')} | {_cell(g.get('title'), 40)} | {_cell(g.get('status'))} "
                           f"| {PRI_SHORT.get(_priority(g, a), _priority(g, a))} | {score} "
                           f"| {_cell(g.get('category') or '—')} | {_cell(g.get('skill') or '—')} "
                           f"| {_recur(g)} | {_cell(', '.join(_participants(g)) or 'agent')} |")
        counts = {}
        for g in goals:
            if g.get("status") in TERMINAL:
                counts[g["status"]] = counts.get(g["status"], 0) + 1
        if counts:
            out += ["", ", ".join(f"{n} {s}" for s, n in sorted(counts.items(), key=lambda kv: -kv[1]))]
        out.append("")
    return out


def _render_blocked(blocked):
    summary = blocked.get("summary") or {}
    total = summary.get("total_blocked") or 0
    if not total:
        return []
    goals = {b.get("goal_id"): b for b in blocked.get("blocked_goals") or []}
    out = [f"## Blocked Goals ({total} of {summary.get('total_active_goals', 0)} active)", ""]
    bns = [b for b in blocked.get("bottlenecks") or [] if (b.get("downstream_count") or 0) > 0]
    if bns:
        out += ["### Bottlenecks", "",
                "| Root Goal | Aspiration | Title | Cause | Downstream |",
                "|-----------|------------|-------|-------|------------|"]
        for b in bns:
            out.append(f"| {_cell(b.get('goal_id'))} | {_cell(b.get('aspiration_id'))} "
                       f"| {_cell(b.get('title'), 40)} | {_cell(b.get('cause'))} "
                       f"| {b.get('downstream_count')} |")
        out.append("")
    for reason, entry in (blocked.get("by_reason") or {}).items():
        count = (entry or {}).get("count") or 0
        if not count:
            continue
        label = REASON_LABELS.get(reason, reason.replace("_", " ").title())
        if reason == "dependency":
            head = f"### {label} ({entry.get('head_count', 0)} heads, {entry.get('downstream_count', 0)} downstream)"
        else:
            head = f"### {label} ({count})"
        out += [head]
        for gid in entry.get("goal_ids") or []:
            b = goals.get(gid, {})
            out.append(f"- {gid}: {_cell(b.get('title'))} — {_cell(b.get('block_detail') or reason)}")
        out.append("")
    return out


def summary_counts(data, idx):
    active = sum(1 for a in data["aspirations"] for g in a.get("goals") or []
                 if isinstance(g, dict) and g.get("status") not in TERMINAL)
    return {"aspirations": len(data["aspirations"]), "active_goals": active,
            "selectable": len(data["scored"]),
            "blocked": (data["blocked"].get("summary") or {}).get("total_blocked") or 0,
            "pending_decisions": len(data["pending_questions"]),
            "unchecked": _unchecked_text(data),
            "testable": len(idx["testable"])}


# ---------------------------------------------------------------- redact ---

def load_pattern(scanner=None):
    """The scanner's `patterns=` regex, proven before use. ValueError when it can't be trusted."""
    path = scanner or (SCRIPTS_DIR / SCANNER)
    text = Path(path).read_text(encoding="utf-8")
    m = re.search(r"^patterns='([^']+)'", text, re.M)
    if not m or not m.group(1).strip():
        raise ValueError(f"no patterns= line in {Path(path).name}")
    pat = re.compile(m.group(1))
    if pat.search(""):
        raise ValueError("the scanner pattern matches the empty string")
    for probe in ("AKIA" + "Q7" * 8, "ghp" + "_" + "x9" * 12):
        if redact(f"key {probe} end", pat)[0] == f"key {probe} end":
            raise ValueError("the scanner pattern does not redact a synthetic token")
    return pat


def redact(text, pat):
    """Replace every match; returns (text, count)."""
    count = 0

    def sub(m):
        nonlocal count
        count += 1
        tok = m.group(0)
        if tok.startswith("AKIA"):
            return f"AKIA-REDACTED-{tok[-4:]}"
        return "[REDACTED-GITHUB-TOKEN]"

    return pat.sub(sub, text), count


# --------------------------------------------------------------- summary ---

def terminal_summary(data, idx, now, path, redacted):
    s = summary_counts(data, idx)
    lines = ["═══ BACKLOG REPORT ════════════════════════════", "",
             f"Generated: {now:%Y-%m-%dT%H:%M:%S}", "",
             f"Your Action Items: {s['pending_decisions']} pending decisions{s['unchecked']}, "
             f"{len(idx['user_goals'])} goals needing you"]
    items = [(q.get("id"), q.get("question")) for q in data["pending_questions"]] + \
            [(g["id"], g.get("title")) for g, _a in idx["user_goals"]]
    if 0 < len(items) <= 5:
        lines += [f"  {i}: {_cell(t, 60)}" for i, t in items]
    note = _pq_copy_note(data)
    if note:
        lines.append(note)
    lines += ["", "Top 5 Next Actions:"]
    for i, row in enumerate(data["scored"][:5], 1):
        g, a = idx["goal_info"].get(row.get("goal_id"), ({}, {}))
        lines.append(f"  {i}. [{_score(row.get('score'))}] {row.get('goal_id')}: "
                     f"{_cell(row.get('title') or g.get('title'), 60)} ({_priority(g, a)})")
    overdue = sum(1 for r in idx["recurring"] if r["overdue"] > 0)
    streak = sum(1 for r in idx["recurring"] if (r["goal"].get("currentStreak") or 0) > 0)
    lines += ["", f"Recurring: {overdue} overdue, {streak} on-streak", "Aspirations:"]
    for a in sorted(data["aspirations"], key=lambda a: (
            PRIORITY_RANK.get(str(a.get("priority", "MEDIUM")).upper(), 1), str(a.get("id")))):
        goals = [g for g in a.get("goals") or [] if isinstance(g, dict)]
        done = sum(1 for g in goals if g.get("status") == "completed")
        lines.append(f"  {a.get('id')}: {_cell(a.get('title'), 60)} "
                     f"[{str(a.get('status', 'active')).upper()}] ({done}/{len(goals)}) — "
                     f"{str(a.get('priority', 'MEDIUM')).upper()}")
    bn = sum(1 for b in data["blocked"].get("bottlenecks") or [] if (b.get("downstream_count") or 0) > 0)
    lines += ["", f"Blocked: {s['blocked']} goals, {bn} bottlenecks",
              f"Hypotheses: {s['testable']} ready to test"]
    if any(q.get("type") == "priority-review" for q in data["pending_questions"]):
        lines.append("Priority review pending — run /priority-review to reorder")
    if redacted:
        lines.append(f"⚠ {redacted} credential-shaped string(s) redacted from the report "
                     f"— the source records still carry them")
    lines += ["", f"Full report written to: {path}" if path else "Report printed to stdout",
              "═══════════════════════════════════════════════"]
    return "\n".join(lines)


# ------------------------------------------------------------------ main ---

def _agent_dir():
    try:
        from _paths import AGENT_DIR  # noqa: E402
    except (Exception, SystemExit):
        return None
    return Path(AGENT_DIR) if AGENT_DIR else None


def _default_out():
    d = _agent_dir()
    return d / "BACKLOG.md" if d else None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", help="where to write the report (default <agent dir>/BACKLOG.md)")
    ap.add_argument("--stdout", action="store_true",
                    help="print the redacted report instead of writing it")
    args = ap.parse_args(argv)

    out = None
    if not args.stdout:
        out = Path(args.out) if args.out else _default_out()
        if out is None:
            print("backlog-report: no agent is bound; pass --out PATH or --stdout", file=sys.stderr)
            return 2
    try:
        pat = load_pattern()
    except (OSError, ValueError) as exc:
        print(f"backlog-report: REFUSED, the credential scrub cannot be trusted: {exc}",
              file=sys.stderr)
        return 1
    try:
        data = gather()
    except (ReadError, subprocess.TimeoutExpired) as exc:
        print(f"backlog-report: a required read failed, nothing written: {exc}", file=sys.stderr)
        return 1
    now = _dt.datetime.now()
    idx = build(data, now)
    report, redacted = redact(render(data, idx, now), pat)
    if args.stdout:
        print(report)
        print(redact(terminal_summary(data, idx, now, None, redacted), pat)[0], file=sys.stderr)
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    print(redact(terminal_summary(data, idx, now, out.resolve(), redacted), pat)[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
