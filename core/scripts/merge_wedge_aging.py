#!/usr/bin/env python3
"""merge_wedge_aging.py -- the clock for unanswered merge-wedge escalations ().

A worker Body that cannot integrate origin/main posts an escalation tagged
``merge-wedge`` (core/config/conventions/worker-loop-rare-branches.md, "Merge
escalation"). The post names no addressee, and board-triage skips both a post
from the reader's own agent and a post narrowed by a bare tag, so no lane showed
it to anyone. This module ages those posts and, under ``--apply``, files the
Unblock goal the reducer works. Its one caller is board-ask-age-check.py
(precheck Phase 0.5b.2c), which hands it the coordination posts that lane has
already read.

ESCALATION: tagged ``merge-wedge``, typed (or tagged) ``escalation``, and not a
resolution note. RESOLUTION: tagged ``merge-wedge`` and either tagged
``resolved`` or opening "merge-wedge resolved/cleared"; or a reply by the same
session to one of its escalations, itself no escalation, opening "RESOLVED" or
"wedge resolved/cleared" (g-378-19839).

A WEDGE is one (author, session) streak of escalations. It is answered up to the
newest of its escalations that has a reply from another session which is not itself
an escalation, and up to the newest resolution note of the same session. What was posted after that
is pending. Once the oldest pending post is ``unanswered_hours`` old the wedge
is a finding, unless an Unblock goal already covers it: a goal whose
``origin_signal`` is ``board_post:<post id>`` (board-triage's label, which the
goal-duplication gate dedups on) or an ``Unblock:`` goal whose description names
one of its posts. Posts older than ``window_hours`` are counted, not alarmed.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import board_ask_aging as aging  # noqa: E402
import board_triage  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402

CHANNEL = "coordination"
TAG = "merge-wedge"
DEFAULT_CONFIG = {"unanswered_hours": 2.0, "window_hours": 168.0}
OPEN_STATUSES = ("pending", "in-progress", "blocked")
ALL_STATUSES = ("pending,in-progress,completed,blocked,skipped,expired,"
                "decomposed,superseded")
_RESOLVED_RE = re.compile(r"^\W*merge[- ]wedge\W+(?:resolved|cleared)\b", re.IGNORECASE)
# Only for a reply to the poster's own escalation: there the bare word says which wedge.
_REPLY_RESOLVED_RE = re.compile(r"^\W*(?:resolved|(?:merge[- ])?wedge\W+(?:resolved|cleared))\b",
                                re.IGNORECASE)
# A box name carries a digit, so "the box cannot ..." names none.
_BOX_RE = re.compile(r"\b(?:box|host|hostname)\b[\s:=]+([A-Za-z0-9._-]*\d[A-Za-z0-9_-]*)",
                     re.IGNORECASE)
_PATH_RE = re.compile(r"(?<![\w./-])((?:\.?[\w-]+/)+[\w.-]*[\w-]\.[A-Za-z0-9]{1,8})\b")


def load_config(project_root=None):
    """DEFAULT_CONFIG overlaid by core/config/aspirations.yaml ``merge_wedge_aging``.
    Fail-open to the defaults, loudly on stderr."""
    cfg = dict(DEFAULT_CONFIG)
    root = Path(project_root) if project_root else PROJECT_ROOT
    try:
        from _yaml_load import safe_load as _safe_load  # type: ignore
        data = _safe_load(
            (root / "core" / "config" / "aspirations.yaml").read_text(
                encoding="utf-8")) or {}
        block = data.get("merge_wedge_aging") or {}
        merged = {key: float(block[key]) if block.get(key) is not None else value
                  for key, value in cfg.items()}
        if not 0 < merged["unanswered_hours"] < merged["window_hours"]:
            raise ValueError("unanswered_hours must be above 0 and below window_hours")
        cfg = merged
    except Exception as exc:
        sys.stderr.write("merge_wedge_aging: config load failed ({}: {}) -- using "
                         "defaults\n".format(type(exc).__name__, exc))
    return cfg


def _tags(post):
    return {str(t).strip().lower() for t in (post.get("tags") or [])}


def is_resolution(post):
    tags = _tags(post)
    return TAG in tags and (
        "resolved" in tags or bool(_RESOLVED_RE.match(str(post.get("text") or ""))))


def is_escalation(post):
    tags = _tags(post)
    if TAG not in tags or is_resolution(post):
        return False
    return str(post.get("type") or "").strip().lower() == "escalation" or "escalation" in tags


def _resolves_own_escalation(post, escalations, session_of):
    """A reply to one of the poster's own escalations that opens by saying it is over."""
    target = str(post.get("reply_to") or "")
    return (target in escalations and not is_escalation(post)
            and bool(post.get("session_id")) and post["session_id"] == session_of.get(target)
            and bool(_REPLY_RESOLVED_RE.match(str(post.get("text") or ""))))


def _wedge_key(post):
    return (aging.author_agent(post), str(post.get("session_id") or post.get("id")))


def _box_of(post):
    match = _BOX_RE.search(str(post.get("text") or ""))
    return match.group(1).rstrip(".") if match else None


def find_wedges(posts, now, cfg, roster=None, environment_id=None):
    """The board half (pure): ``(wedges, tally)``. *wedges* are those whose oldest
    unanswered escalation is old enough to act on."""
    posts = [p for p in posts if isinstance(p, dict) and p.get("id")]
    session_of = {str(p["id"]): p.get("session_id") for p in posts}
    escalations = {str(p["id"]) for p in posts if is_escalation(p)}
    # An answer is another session's reply. The Body's own follow-up adds detail and leaves
    # the ask open; its resolution note is read below.
    replied = {str(p["reply_to"]) for p in posts
               if p.get("reply_to") and not is_escalation(p)
               and (not p.get("session_id")
                    or p["session_id"] != session_of.get(str(p["reply_to"])))}
    groups, resolved_at = {}, {}
    tally = {"answered": 0, "fresh": 0, "past_window": 0}
    for post in posts:
        if TAG not in _tags(post) or board_triage.is_peer_author(
                post.get("author"), roster, environment_id):
            continue
        ts = aging.parse_ts(post.get("timestamp"))
        if ts is None:
            continue
        key = _wedge_key(post)
        if is_resolution(post) or _resolves_own_escalation(post, escalations, session_of):
            resolved_at[key] = max(ts, resolved_at.get(key, ts))
        elif is_escalation(post):
            if aging.post_age_hours(post, now) >= cfg["window_hours"]:
                tally["past_window"] += 1
                continue
            groups.setdefault(key, []).append((ts, post))

    wedges = []
    for key, rows in sorted(groups.items()):
        rows.sort(key=lambda r: (r[0], str(r[1]["id"])))
        cuts = [ts for ts, p in rows if str(p["id"]) in replied]
        if key in resolved_at:
            cuts.append(resolved_at[key])
        pending = [(ts, p) for ts, p in rows if not cuts or ts > max(cuts)]
        if not pending:
            tally["answered"] += 1
            continue
        age = aging.post_age_hours(pending[0][1], now)
        if age < cfg["unanswered_hours"]:
            tally["fresh"] += 1
            continue
        newest_first = [p for _, p in reversed(pending)]
        paths = []
        for post in newest_first:
            for path in _PATH_RE.findall(str(post.get("text") or "")):
                if path not in paths:
                    paths.append(path)
        wedges.append({
            "agent": key[0],
            "session": key[1][:8],
            "box": next((b for b in (_box_of(p) for p in newest_first) if b), "unstated"),
            "paths": paths[:6],
            "oldest_id": str(pending[0][1]["id"]),
            "newest_id": str(pending[-1][1]["id"]),
            "pending_ids": [str(p["id"]) for _, p in pending],
            "wedge_ids": [str(p["id"]) for _, p in rows],
            "posted": {str(p["id"]): p.get("timestamp") for _, p in pending},
            "posted_at": pending[0][1].get("timestamp"),
            "age_hours": round(age, 1),
            "excerpt": str(newest_first[0].get("text") or "")[:1200],
        })
    return wedges, tally


def _goal_text(goal):
    return " ".join(str(goal.get(k) or "") for k in
                    ("origin_signal", "description", "progress_note", "outcome_note"))


def covering_goals(wedge, query):
    """The goals that answer posts of *wedge*: one carrying ``board_post:<id>`` as its
    origin, or an ``Unblock:`` goal whose description names a post. *query* runs
    aspirations-query with the given filters and returns its rows."""
    found = []
    for mid in wedge["wedge_ids"]:
        found += query("--goal-field", "origin_signal", "board_post:" + mid)
    for mid in wedge["wedge_ids"]:
        found += [g for g in query("--description-contains", mid)
                  if str(g.get("title") or "").startswith("Unblock:")]
    return found


def judge(wedge, goals, now):
    """``(verdict, wedge, goal)``. ``covered-open``: an open goal holds the whole
    wedge. ``covered-done``: a finished goal names its newest pending post.
    ``unanswered``: nothing holds it; after a finished goal the returned wedge is
    cut to the posts that goal never named, so a new streak is filed again."""
    for goal in goals:
        if str(goal.get("status")) in OPEN_STATUSES:
            return "covered-open", wedge, goal
    ids = wedge["pending_ids"]
    named = [(i, goal) for goal in goals for i, mid in enumerate(ids)
             if mid in _goal_text(goal)]
    if not named:
        return "unanswered", wedge, None
    last, goal = max(named, key=lambda pair: pair[0])
    if last == len(ids) - 1:
        return "covered-done", wedge, goal
    rest = ids[last + 1:]
    posted = wedge["posted"][rest[0]]
    age = (now - aging.parse_ts(posted)).total_seconds() / 3600.0
    return "unanswered", dict(wedge, pending_ids=rest, oldest_id=rest[0], posted_at=posted,
                              age_hours=round(age, 1)), None


def goal_body(wedge, aspiration, roster=None):
    agent = wedge["agent"]
    body = {
        "aspiration": aspiration,
        "title": "Unblock: {} worker checkout (box {}) cannot integrate, merge-wedge "
                 "escalation unanswered ({})".format(agent, wedge["box"], wedge["oldest_id"]),
        "priority": "HIGH",
        "participants": ["agent"],
        "category": "framework-architecture",
        "origin_signal": "board_post:" + wedge["oldest_id"],
        "description": (
            "A worker Body's merge-wedge escalation had no reply and no Unblock goal "
            "for {age} h, so the precheck lane filed this (merge_wedge_aging, "
            "g-378-18896).\n"
            "Posts: {ids} by {agent} (session {session}), first unanswered posted {posted}.\n"
            "Box: {box}\nPaths: {paths}\n"
            "Newest post:\n{excerpt}\n\n"
            "Reducer: clear it per core/config/conventions/worker-loop-rare-branches.md, "
            "Merge escalation (land what the Body's slot holds, or the shared-store change "
            "it names), then reply to the post and close this goal."
        ).format(age=wedge["age_hours"], ids=", ".join(wedge["wedge_ids"]), agent=agent,
                 session=wedge["session"], posted=wedge["posted_at"], box=wedge["box"],
                 paths=", ".join(wedge["paths"]) or "none named", excerpt=wedge["excerpt"]),
        "verification": {"outcomes": [
            "The wedged checkout integrates origin/main again, or the wedge is shown "
            "stale, and a reply on the post says which."], "checks": []},
    }
    if roster and agent in {str(a).lower() for a in roster}:
        body["intended_agent"] = agent
    return body


# ---------------------------------------------------------------------------
# Real IO
# ---------------------------------------------------------------------------

def _run_script(name, *args):
    proc = subprocess.run(bash_cmd(str(SCRIPT_DIR / name), *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=60)
    if proc.returncode != 0:
        raise RuntimeError("{} rc={}: {}".format(
            name, proc.returncode, (proc.stderr or proc.stdout or "").strip()[:200]))
    return proc.stdout


def _query(*filters):
    """Rows of every status matching *filters*, both queues."""
    out = _run_script("aspirations-query.sh", "--goal-status", ALL_STATUSES, *filters, "--full")
    rows = json.loads(out or "[]")
    return [g for g in rows if isinstance(g, dict) and g.get("id")]


def _aspiration():
    """The maintenance aspiration the Unblock is filed under."""
    try:
        import _paths
        from _escalation_target import resolve
        return resolve(_paths.CORE_ROOT, _paths.WORLD_DIR, _paths.AGENT_DIR)[0]
    except Exception as e:  # noqa: BLE001
        print("merge_wedge_aging: escalation target not resolved ({}: {}); filing under the "
              "upstream default".format(type(e).__name__, e), file=sys.stderr)
        return "asp-115"  # fallback: the upstream default, so the add fails loudly where absent


def _file(wedge, roster):
    body = goal_body(wedge, _aspiration(), roster)
    # A refusal prints why; ask the store by origin before any retry (guard-1677).
    return (board_triage._real_file_goal(body)
            or board_triage._real_find_goal(body["origin_signal"]))


def _bump(goal, wedge):
    source = goal.get("source") if goal.get("source") in ("world", "agent") else "world"
    _run_script("goal-field-append.sh", "--source", source, goal["id"], "progress_note",
                "merge-wedge-" + wedge["newest_id"],
                "merge-wedge: {} still unanswered (box {}, paths {}).".format(
                    ", ".join(wedge["pending_ids"]), wedge["box"],
                    ", ".join(wedge["paths"]) or "none named"))
    if str(goal.get("priority") or "").upper() != "HIGH":
        _run_script("aspirations-update-goal.sh", "--source", source, goal["id"],
                    "priority", "HIGH")


def _real_io(roster):
    return {
        "query": _query,
        "file": lambda wedge: _file(wedge, roster),
        "bump": _bump,
        "reply": lambda mid, text: board_triage._real_post_reply(CHANNEL, mid, text),
    }


def run_pass(posts, now, apply, roster=None, cfg=None, io=None):
    """Age the merge-wedge escalations among *posts*. Returns the payload keys the
    board-ask-age-check lane reports, plus ``failed`` for what could not be done.
    Under *apply*, a wedge with no covering goal gets a HIGH Unblock and a reply;
    a covered one is noted on its open goal if it has new posts, and replied to."""
    cfg = cfg or load_config()
    io = io or _real_io(roster)
    wedges, tally = find_wedges(posts, now, cfg, roster=roster)
    out = {"wedge_unanswered_count": 0, "wedge_unanswered_ids": [], "wedge_unanswered": [],
           "wedge_filed": [], "wedge_bumped": [], "wedge_tally": tally,
           "wedge_thresholds": dict(cfg), "failed": []}
    for wedge in wedges:
        try:
            verdict, wedge, goal = judge(wedge, covering_goals(wedge, io["query"]), now)
            if verdict == "unanswered":
                if wedge["age_hours"] < cfg["unanswered_hours"]:
                    tally["fresh"] += 1
                    continue
                out["wedge_unanswered"].append({k: v for k, v in wedge.items() if k != "posted"})
                out["wedge_unanswered_ids"].append(wedge["oldest_id"])
                out["wedge_unanswered_count"] += 1
                if not apply:
                    continue
                gid = io["file"](wedge)
                if not gid:
                    out["failed"].append("wedge {}: Unblock not filed".format(wedge["oldest_id"]))
                    continue
                out["wedge_filed"].append(gid)
                io["reply"](wedge["newest_id"],
                            "Unblock {} filed (HIGH): no reply and no Unblock for {} h. The "
                            "reducer of {} clears the wedge and replies here.".format(
                                gid, wedge["age_hours"], wedge["agent"]))
            elif apply:
                if (verdict == "covered-open"
                        and any(mid not in _goal_text(goal) for mid in wedge["pending_ids"])):
                    io["bump"](goal, wedge)
                    out["wedge_bumped"].append(goal["id"])
                io["reply"](wedge["newest_id"], "Covered by {} ({}).".format(
                    goal["id"], goal.get("status")))
        except Exception as exc:  # fail-open per wedge; the lane reports it
            out["failed"].append("wedge {}: {}: {}".format(
                wedge["oldest_id"], type(exc).__name__, str(exc)[:200]))
    return out
