#!/usr/bin/env python3
"""claim-quiet-report.py — how long held goals go without a progress signal.

READ-ONLY: nothing is written anywhere; the report goes to stdout. Claim take-back
change 3, step one (owner design, 2026-11-17): before any claim is taken back for
staying quiet, learn how long real work stays quiet.

Progress signals, all read from shared stores:
  * commits that are work on the goal, at author time: the subject names it, or
    the body does under a subject naming no goal. Every ref of this repo, plus
    each --repo;
  * coordination posts that name the goal the way the stranded-claim sweep counts
    them (a tag, or the id next to a pull-request reference). Claim and release
    posts are not progress. The matcher and the board read are the sweep's own,
    imported, so this report counts what a take-back would count;
  * work-log rows for the goal in the HOLDER's own log, through the canonical
    union `_fleet_diary.read_fleet_diaries` (the agent's own log, kept about
    8 to 12 h, plus its worker sessions' carried logs, kept for weeks). The
    claim-time breadcrumb and scorer overrides are acts of picking the goal,
    not progress (rb-100338).
The holder's own claim post dates the start of a completed goal's last hold.

NOW         each in-progress claim: hold age, signals since the claim, quiet time.
HISTORY     each non-recurring goal completed in the live store (about 72 h): the
            longest quiet stretch of its last hold (claim post, each signal, close)
            and the distribution over all such holds.
THRESHOLDS  how many non-recurring NOW claims are quieter than history's p90, p95
            and max.

Every quiet stretch here is an UPPER bound on real quiet. File edits are recorded
nowhere shared, and an agent's own log loses rows older than about 8 to 12 h, so
work done between two signals can go unseen. The per-goal progress stamp closes
that gap.

Exit: 0 every source read; 1 report printed but a source was unreadable (quiet
times then read longer, never shorter); 2 usage error or the goal store unreadable.
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent

if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _rt  # canonical Python -> daemon client  # noqa: E402

_SPEC = importlib.util.spec_from_file_location(
    "stranded_claim_sweep_for_quiet_report", SCRIPT_DIR / "stranded-claim-sweep.py")
sweep = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sweep)  # type: ignore[union-attr]

#: A goal id as a whole token:  does not match inside  or -x.
GOAL_ID_RE = re.compile(r"(?<![\w-])g-\d{3}-\d+(?![\w-])")
DEFAULT_BOARD_DAYS = 7.0
PERCENTILES = (50, 75, 90, 95)
THRESHOLD_POINTS = ("p90", "p95", "max")
#: Work-log rows that pick a goal rather than work it (rb-100338); the claim-time
#: breadcrumb is recognised by content, through the sweep's own test.
_NON_PROGRESS_LOG_TYPES = frozenset({"scorer_override"})
COVERAGE = (
    "file edits are recorded nowhere shared: work between two signals is "
    "invisible, so every quiet stretch is an upper bound",
    "an agent's own work log keeps about 8 to 12 h and its worker sessions' logs "
    "are kept for weeks, so a hold worked outside a worker session shows log "
    "rows from its last 8 to 12 h only",
    "work-log rows count from the holder's own log; another agent's log naming "
    "the goal is a mention",
    "a commit counts only when its subject names the goal id (or its body does, "
    "under a subject naming no goal)",
    "the live store keeps a completed goal about 72 h, so history is that window",
    "history holds are the ones that completed; a hold released or abandoned is "
    "not in it",
)

Commit = Tuple[dt.datetime, frozenset]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _ts(value: Any) -> Optional[dt.datetime]:
    """A stamp as naive UTC, or None (the fleet writes naive UTC; a few carry Z)."""
    if value is None:
        return None
    return sweep._naive(sweep._parse_iso(str(value)))


def _h(seconds: float) -> float:
    return round(max(0.0, seconds) / 3600.0, 2)


def parse_git_log(raw: str) -> Dict[str, Commit]:
    """sha -> (author time, the goal ids it is work on), for each commit naming any.

    `raw` is the output of `git log --format=%x1e%H%x1f%at%x1f%B`. A commit is
    work on the goals its SUBJECT names; only a subject that names none lets the
    body's ids count, since a body id under another goal's subject is a citation
    (tree node goal-id-grep-body-citations).
    """
    out: Dict[str, Commit] = {}
    for rec in raw.split("\x1e"):
        parts = rec.split("\x1f", 2)
        if len(parts) < 3:
            continue
        subject, _, body = parts[2].strip().partition("\n")
        ids = frozenset(GOAL_ID_RE.findall(subject)) or frozenset(GOAL_ID_RE.findall(body))
        if not ids:
            continue
        try:
            at = int(parts[1].strip())
        except ValueError:
            continue
        when = dt.datetime.fromtimestamp(at, dt.timezone.utc).replace(tzinfo=None)
        out[parts[0].strip()] = (when, ids)
    return out


def read_commits(repo: Path, days: float) -> Tuple[Dict[str, Commit], Optional[str]]:
    """The commits of `repo` (every ref) from the last `days` that name a goal, by sha."""
    hours = max(1, int(math.ceil(days * 24.0)))
    try:
        r = subprocess.run(
            ["git", "-C", str(repo), "log", "--all", f"--since={hours} hours ago",
             "--format=%x1e%H%x1f%at%x1f%B"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {}, f"git log failed in {repo.name}: {type(exc).__name__}"
    if r.returncode != 0:
        return {}, f"git log rc={r.returncode} in {repo.name}: {r.stderr.strip()[:160]}"
    return parse_git_log(r.stdout), None


def index_posts(posts: Iterable[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """goal id -> the posts whose tags or text carry it (candidates, not matches)."""
    idx: Dict[str, List[Dict[str, Any]]] = {}
    for p in posts:
        if not isinstance(p, dict):
            continue
        ids = set(GOAL_ID_RE.findall(str(p.get("text") or "")))
        for tag in sweep._post_tags(p):
            ids.update(GOAL_ID_RE.findall(str(tag)))
        for gid in ids:
            idx.setdefault(gid, []).append(p)
    return idx


def post_signals(goal_id: str,
                 candidates: Iterable[Dict[str, Any]]) -> List[Tuple[dt.datetime, str]]:
    """(time, "post:<type>") for each post naming `goal_id` as the sweep counts it."""
    out: List[Tuple[dt.datetime, str]] = []
    for p in candidates:
        kind = str(p.get("type") or "").strip().lower()
        if kind in sweep._NON_PROGRESS_POST_TYPES:
            continue
        named = any(sweep._tag_names_goal(t, goal_id) for t in sweep._post_tags(p))
        if not named and not sweep._pr_ref_next_to_goal(p.get("text"), goal_id):
            continue
        when = _ts(p.get("timestamp"))
        if when is not None:
            out.append((when, f"post:{kind or '?'}"))
    return out


def claim_post_times(goal_id: str, candidates: Iterable[Dict[str, Any]],
                     author: Optional[str]) -> List[dt.datetime]:
    """Times of claim posts tagging `goal_id` exactly, by `author` when one is given."""
    out: List[dt.datetime] = []
    for p in candidates:
        if str(p.get("type") or "").strip().lower() != "claim":
            continue
        if author and str(p.get("author") or "") != author:
            continue
        if not any(sweep._tag_names_goal(t, goal_id) == "exact"
                   for t in sweep._post_tags(p)):
            continue
        when = _ts(p.get("timestamp"))
        if when is not None:
            out.append(when)
    return sorted(out)


def read_log_rows(since: dt.datetime) -> Tuple[List[Tuple[str, Dict[str, Any]]], Dict[str, int]]:
    """(agent, row) for every work-log row naming a goal, newer than `since`, and the
    row count per agent. The reader fails open per agent: a log it cannot read
    yields no rows, so that agent's holds read quiet (long, never short)."""
    import _fleet_diary  # noqa: E402 — the canonical own-log + worker-carrier union
    rows: List[Tuple[str, Dict[str, Any]]] = []
    by_agent: Dict[str, int] = {}
    for agent, text in _fleet_diary.read_fleet_diaries():
        n = 0
        for line in text.split("\n"):  # LF only: splitlines() cuts at U+2028 (guard-7881)
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict) or not row.get("goal_id"):
                continue
            when = _ts(row.get("timestamp"))
            if when is None or when < since:
                continue
            rows.append((agent, row))
            n += 1
        if n:
            by_agent[agent] = n
    return rows, by_agent


def log_signals(goal_id: str,
                rows: Iterable[Dict[str, Any]]) -> List[Tuple[dt.datetime, str]]:
    """(time, "log:<entry type>") for each work-log row on `goal_id` that is not
    the act of picking it (the claim-time breadcrumb, a scorer override)."""
    out: List[Tuple[dt.datetime, str]] = []
    for row in rows:
        if row.get("goal_id") != goal_id or sweep._is_claim_breadcrumb(row):
            continue
        kind = str(row.get("entry_type") or "").strip().lower()
        if kind in _NON_PROGRESS_LOG_TYPES:
            continue
        when = _ts(row.get("timestamp"))
        if when is not None:
            out.append((when, f"log:{kind or '?'}"))
    return out


def quiet_profile(start: dt.datetime, end: dt.datetime,
                  signal_times: Iterable[dt.datetime]) -> Dict[str, Any]:
    """The quiet stretches of one hold: from `start`, past each signal, to `end`."""
    inner = sorted(t for t in signal_times if start < t <= end)
    points = [start] + inner + [end]
    gaps = [_h((b - a).total_seconds()) for a, b in zip(points, points[1:])]
    return {"hold_h": _h((end - start).total_seconds()), "signals": len(inner),
            "first_quiet_h": gaps[0], "last_quiet_h": gaps[-1],
            "max_quiet_h": max(gaps)}


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    """Nearest-rank percentile of `values`, or None when there are none."""
    vals = sorted(values)
    if not vals:
        return None
    return vals[max(0, math.ceil(q / 100.0 * len(vals)) - 1)]


def distribution(values: Sequence[float]) -> Dict[str, Any]:
    d: Dict[str, Any] = {"n": len(values)}
    for q in PERCENTILES:
        d[f"p{q}"] = percentile(values, q)
    d["max"] = max(values) if values else None
    return d


def _goal_id(g: Dict[str, Any]) -> str:
    return str(g.get("id") or g.get("goal_id") or "")


def build_report(in_progress: List[Dict[str, Any]], completed: List[Dict[str, Any]],
                 posts: List[Dict[str, Any]], commits: List[Commit],
                 logs: List[Tuple[str, Dict[str, Any]]],
                 now: dt.datetime) -> Dict[str, Any]:
    pidx = index_posts(posts)
    cidx: Dict[str, List[dt.datetime]] = {}
    for when, ids in commits:
        for gid in ids:
            cidx.setdefault(gid, []).append(when)
    lidx: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    for agent, row in logs:
        lidx.setdefault(str(row.get("goal_id")), []).append((agent, row))

    def signals(gid: str, holder: Optional[str]) -> List[Tuple[dt.datetime, str]]:
        own = [row for agent, row in lidx.get(gid, ()) if holder and agent == holder]
        return sorted(post_signals(gid, pidx.get(gid, ()))
                      + [(t, "commit") for t in cidx.get(gid, ())]
                      + log_signals(gid, own))

    now_rows: List[Dict[str, Any]] = []
    for g in in_progress:
        gid = _goal_id(g)
        start = _ts(g.get("claimed_at")) or _ts(g.get("started"))
        if not gid or start is None:
            continue
        sig = [s for s in signals(gid, g.get("claimed_by")) if start < s[0] <= now]
        prof = quiet_profile(start, now, [t for t, _ in sig])
        now_rows.append({
            "goal": gid, "holder": g.get("claimed_by"),
            "sid": str(g.get("claimed_by_sid") or "")[:6],
            "recurring": bool(g.get("recurring")), "claimed_at": start.isoformat(),
            "held_h": prof["hold_h"], "signals": prof["signals"],
            "last_signal": sig[-1][1] if sig else None,
            "quiet_h": prof["last_quiet_h"], "longest_quiet_h": prof["max_quiet_h"]})
    now_rows.sort(key=lambda r: -r["quiet_h"])

    hist: List[Dict[str, Any]] = []
    left_out = {"recurring": 0, "no_close_time": 0, "no_claim_post_by_holder": 0}
    kinds: Dict[str, int] = {}
    closes: List[dt.datetime] = []
    for g in completed:
        gid = _goal_id(g)
        if not gid:
            continue
        if g.get("recurring"):
            left_out["recurring"] += 1
            continue
        end = _ts(g.get("completed_at"))
        if end is None:
            left_out["no_close_time"] += 1
            continue
        holder = str(g.get("completed_by") or g.get("executed_by") or "") or None
        claims = [t for t in claim_post_times(gid, pidx.get(gid, ()), holder) if t <= end]
        if not claims:
            left_out["no_claim_post_by_holder"] += 1
            continue
        start = claims[-1]
        sig = [s for s in signals(gid, holder) if start < s[0] <= end]
        for _, kind in sig:
            kinds[kind] = kinds.get(kind, 0) + 1
        closes.append(end)
        hist.append({"goal": gid, "holder": holder, "claimed_at": start.isoformat(),
                     "completed_at": end.isoformat(),
                     **quiet_profile(start, end, [t for t, _ in sig])})

    longest = distribution([r["max_quiet_h"] for r in hist])
    nonrec = [r for r in now_rows if not r["recurring"]]
    thresholds = [{"point": p, "hours": longest[p],
                   "now_claims_quieter": sum(1 for r in nonrec if r["quiet_h"] > longest[p]),
                   "now_claims": len(nonrec)}
                  for p in THRESHOLD_POINTS if longest.get(p) is not None]
    return {
        "now_utc": now.isoformat(timespec="seconds"),
        "now": now_rows,
        "history": {
            "holds": len(hist),
            "closes_from": min(closes).isoformat() if closes else None,
            "closes_to": max(closes).isoformat() if closes else None,
            "longest_quiet_h": longest,
            "first_quiet_h": distribution([r["first_quiet_h"] for r in hist]),
            "hold_h": distribution([r["hold_h"] for r in hist]),
            "holds_without_a_signal": sum(1 for r in hist if r["signals"] == 0),
            "signal_kinds": dict(sorted(kinds.items(), key=lambda kv: -kv[1])),
            "left_out": left_out,
            "rows": sorted(hist, key=lambda r: -r["max_quiet_h"]),
        },
        "thresholds": thresholds,
        "coverage": list(COVERAGE),
    }


def _query_goals(status: str) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    """(rows, None) from the daemon's goal query, or (None, why)."""
    try:
        raw = _rt.rt_call("GET", "/v1/aspirations/query",
                          query={"goal_status": status, "full": "true"})
    except Exception as exc:  # noqa: BLE001 — RtError or transport: unreadable
        return None, f"goal query ({status}) failed: {type(exc).__name__}: {exc}"[:200]
    text = "" if raw is None else str(raw).strip()
    if not text:
        return None, f"goal query ({status}) returned nothing"
    try:
        rows = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"goal query ({status}) was not JSON: {exc}"[:200]
    if not isinstance(rows, list):
        return None, f"goal query ({status}) returned a {type(rows).__name__}, not a list"
    return [r for r in rows if isinstance(r, dict)], None


def _fmt(v: Any) -> str:
    return "-" if v is None else (f"{v:.1f}" if isinstance(v, float) else str(v))


def render_text(rep: Dict[str, Any]) -> str:
    src = rep["sources"]
    lines = [f"claim-quiet-report  {rep['now_utc']}Z  (read-only: nothing written)",
             f"signals: {src['commits_naming_a_goal']} commits naming a goal in "
             f"{', '.join(src['repos'])}; {src['posts']} coordination posts "
             f"(window {src['board_days']:g} d, earliest {src['earliest_post'] or '-'}); "
             f"{src['log_rows']} work-log rows naming a goal ("
             + (", ".join(f"{a} {n}" for a, n in src["log_rows_by_agent"].items())
                or "none") + ")",
             "", f"NOW  {len(rep['now'])} in-progress claims, quietest first"]
    lines.append(f"  {'goal':<14}{'holder':<9}{'sid':<8}{'held_h':>8}{'signals':>9}"
                 f"  {'last signal':<16}{'quiet_h':>8}")
    for r in rep["now"]:
        goal = r["goal"] + (" (r)" if r["recurring"] else "")
        lines.append(f"  {goal:<14}{_fmt(r['holder']):<9}{r['sid']:<8}{r['held_h']:>8.1f}"
                     f"{r['signals']:>9}  {_fmt(r['last_signal']):<16}{r['quiet_h']:>8.1f}")
    h = rep["history"]
    lines += ["", f"HISTORY  {h['holds']} completed holds anchored on the holder's "
                  f"claim post (closes {_fmt(h['closes_from'])} .. {_fmt(h['closes_to'])})"]
    for label, key in (("longest quiet stretch per hold", "longest_quiet_h"),
                       ("claim to first signal or close", "first_quiet_h"),
                       ("hold length", "hold_h")):
        d = h[key]
        lines.append(f"  {label + ' (h):':<38}" + "  ".join(
            f"{k} {_fmt(d[k])}" for k in ("p50", "p75", "p90", "p95", "max")))
    lines.append(f"  holds with no signal between claim and close: "
                 f"{h['holds_without_a_signal']} of {h['holds']}")
    lines.append("  signals by kind: " + (", ".join(
        f"{k} {n}" for k, n in h["signal_kinds"].items()) or "none"))
    lo = h["left_out"]
    lines.append(f"  left out: {lo['no_claim_post_by_holder']} with no claim post by "
                 f"the holder in the window (a record's started field survives a "
                 f"release and re-claim, so it is not used), {lo['recurring']} "
                 f"recurring, {lo['no_close_time']} without a close time")
    lines += ["", "THRESHOLDS  non-recurring NOW claims quieter than history's"]
    for t in rep["thresholds"]:
        lines.append(f"  {t['point']:<4} {t['hours']:>7.1f} h  ->  "
                     f"{t['now_claims_quieter']} of {t['now_claims']}")
    lines += ["", "COVERAGE"] + [f"  - {c}" for c in rep["coverage"]]
    for why in rep["unreadable"]:
        lines.append(f"UNREADABLE: {why} (quiet times read long, never short)")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Read-only: how long held goals go without a progress signal.")
    ap.add_argument("--board-days", type=float, default=DEFAULT_BOARD_DAYS,
                    help="days of coordination posts and commits to read; must reach "
                         "back past the claims of goals completed in the live store "
                         f"(default {DEFAULT_BOARD_DAYS:g})")
    ap.add_argument("--repo", action="append", default=[],
                    help="another git repo whose commits count (repeatable)")
    ap.add_argument("--json", action="store_true", help="emit the full report as JSON")
    args = ap.parse_args(argv)
    if args.board_days <= 0:
        ap.error("--board-days must be greater than 0")
    now = _now()
    in_progress, why = _query_goals("in-progress")
    if in_progress is None:
        print(f"claim-quiet-report: {why}", file=sys.stderr)
        return 2
    completed, why = _query_goals("completed")
    if completed is None:
        print(f"claim-quiet-report: {why}", file=sys.stderr)
        return 2
    unreadable: List[str] = []
    posts, why = sweep._read_board_window(args.board_days * 24.0)
    if why:
        unreadable.append(why)
    repos = [PROJECT_ROOT] + [Path(r) for r in args.repo]
    commits: Dict[str, Commit] = {}  # by sha: a repo cloned twice counts once
    for repo in repos:
        rows, why = read_commits(repo, args.board_days)
        if why:
            unreadable.append(why)
        commits.update(rows)
    logs, log_rows_by_agent = read_log_rows(now - dt.timedelta(days=args.board_days))
    rep = build_report(in_progress, completed, posts, list(commits.values()), logs, now)
    stamps = [t for t in (_ts(p.get("timestamp")) for p in posts) if t is not None]
    rep["sources"] = {"posts": len(posts), "commits_naming_a_goal": len(commits),
                      "repos": [r.name for r in repos], "board_days": args.board_days,
                      "earliest_post": min(stamps).isoformat() if stamps else None,
                      "log_rows": len(logs), "log_rows_by_agent": log_rows_by_agent}
    rep["unreadable"] = unreadable
    print(json.dumps(rep, indent=2) if args.json else render_text(rep))
    return 1 if unreadable else 0


if __name__ == "__main__":
    sys.exit(main())
