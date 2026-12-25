#!/usr/bin/env python3
"""board_ask_aging.py -- the clock for addressed board asks (-d).

board-triage.sh lists the unhandled posts addressed to ONE agent and lets that
agent dispose each. Nothing watched the asks an agent never reached. Measured
2026-10-21T05:10 on 14 days of the coordination board (7,735 posts, read in
1.3 s): 452 (post, addressee) asks stood unhandled by their addressee, 443 of
them older than 72 h, and 176 of the 452 already carried a reply from the
addressee (unhandled is not unanswered). Without a clock a lost ask has no
catcher.

THE CLOCK. An ask's age is now minus its ORIGIN: the post time, or the time of
the newest acknowledgment that names a doer, whichever is later. An
acknowledgment is a reply (``reply_to`` = the ask id) carrying the tag
``doer:<agent>``. Prose naming ("alpha is on it") cannot be read reliably, so
the tag is the only form this module reads (decided and logged here; the
convention is core/config/conventions/board.md "Board Triage").

AN ACK STOPS THE CLOCK FOR ONE LEASE, NOT FOR EVER. The origin moves to the ack
time, so the ask re-surfaces ``aging_hours`` after an ack that nothing
followed. A doer named once and never seen again must not hide an ask for good
(rb-2868: a hold must expire; rb-6857: every takeover needs a step-down).

STATES, in the order they are decided, for one (ask, addressee) pair:
  answered      the addressee replied without naming a doer (nothing is owed)
  taken         a live unit_claim lease holds the ask
  fresh         age < aging_hours
  beyond_reach  age >= window_hours: past the triage window, so a drain, not an
                aging. 267 of the 452 sit here (the other 176 past the window
                are `answered`, decided first); counting them as findings would
                put a standing 260+ on every iteration and teach everyone to
                ignore the lane. They are counted, not alarmed.
  takeover      takeover_hours <= age < window_hours: any agent may take it
  aging         aging_hours <= age < takeover_hours: surfaced to the addressee

THE TAKEOVER. unit_claim.py (UNIT-CLAIM / UNIT-RELEASE on the coordination
board) is reused as it is: ``goal=board-ask``, ``unit=<the ask's message id>``,
the lease its own (multi_agent.claim_timeout_hours, 4 h). The takeover keys on
the post's age and the lease only, never on a view that the addressee is down
(check-team-state-before-silent.md). The addressee's triage steps down while the
lease is live (split_taken_over), and after it the ask ages again from the ack.

Pure functions take ``now`` and the already-read records, so the ladder is
tested without a board. gather_inputs() is the one place that reads one.
"""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from _dt import parse_naive_iso  # noqa: E402
from peer_surface import split_author  # noqa: E402
import unit_claim  # noqa: E402

PROJECT_ROOT = _SCRIPT_DIR.parent.parent

UNIT_GOAL = "board-ask"        # the ``goal=`` token of the UNIT-CLAIM marker
DOER_PREFIX = "doer:"          # the acknowledgment tag: doer:<agent>
TAKEOVER_TAG = "takeover"      # on the announcement reply, beside doer:<taker>
DIGEST_TAG = "ask-aged"        # on the fleet visibility digest

DEFAULT_CONFIG = {
    "aging_hours": 4.0,
    "takeover_hours": 8.0,
    "window_hours": 72.0,       # the triage scan's own --since default
    "lookback_hours": 336.0,    # how far back the lane reads, to count beyond_reach
    "max_report": 10,           # rows per list in the payload; counts stay exact
    "digest_cooldown_hours": 4.0,
}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def load_config(project_root=None):
    """DEFAULT_CONFIG overlaid by core/config/aspirations.yaml ``board_ask_aging``.

    Fail-open to the defaults on any read problem, loudly on stderr: a silently
    ignored knob must not pass for an applied one. A block whose ladder is not
    ordered (aging < takeover < window <= lookback) is refused as a whole."""
    cfg = dict(DEFAULT_CONFIG)
    root = Path(project_root) if project_root else PROJECT_ROOT
    try:
        from _yaml_load import safe_load as _safe_load  # type: ignore
        data = _safe_load(
            (root / "core" / "config" / "aspirations.yaml").read_text(
                encoding="utf-8")) or {}
        block = data.get("board_ask_aging") or {}
        merged = dict(cfg)
        for key, default in DEFAULT_CONFIG.items():
            if key in block and block[key] is not None:
                merged[key] = type(default)(block[key])
        if not (0 < merged["aging_hours"] < merged["takeover_hours"]
                < merged["window_hours"] <= merged["lookback_hours"]):
            raise ValueError("ladder not ordered: aging < takeover < window <= "
                             "lookback")
        cfg = merged
    except Exception as exc:
        sys.stderr.write("board_ask_aging: config load failed ({}: {}) -- using "
                         "defaults\n".format(type(exc).__name__, exc))
    return cfg


# ---------------------------------------------------------------------------
# Post readers
# ---------------------------------------------------------------------------

def parse_ts(value):
    """Naive datetime from a board timestamp, or None. _dt folds a Z or a numeric
    offset to naive: ``.rstrip("Z")`` left an offset stamp AWARE, and one such
    post anywhere in the window crashed the age math for every ask (guard-1398)."""
    return parse_naive_iso(value)


def author_agent(post):
    return split_author(str(post.get("author", "")))[0].lower()


def doer_of(post):
    """The agent a ``doer:<agent>`` tag names, lower-cased, or None."""
    for tag in post.get("tags") or []:
        text = str(tag).strip()
        if text.lower().startswith(DOER_PREFIX):
            name = split_author(text[len(DOER_PREFIX):].strip())[0].lower()
            if name:
                return name
    return None


def doer_tags(agent, takeover=False):
    """The ``--tags`` value for an acknowledgment that names *agent* the doer."""
    tags = [DOER_PREFIX + str(agent).strip().lower()]
    if takeover:
        tags.append(TAKEOVER_TAG)
    return ",".join(tags)


# ---------------------------------------------------------------------------
# Takeover: reads over unit_claim records
# ---------------------------------------------------------------------------

def live_takeovers(records, now, lease_hours):
    """``{msg_id: claim record}`` for every live (unexpired, unreleased) takeover."""
    live = unit_claim.live_claims(records, now=now, lease_hours=lease_hours)
    return {unit: rec for (goal, unit), rec in live.items() if goal == UNIT_GOAL}


def takeover_verdict(records, msg_id, my_sid, now, lease_hours):
    """unit_claim.decide() for this ask: free | already-mine | held | unprovable."""
    return unit_claim.decide(records, goal_id=UNIT_GOAL, unit=str(msg_id),
                             my_sid=my_sid, now=now, lease_hours=lease_hours)


def post_age_hours(post, now):
    ts = parse_ts(post.get("timestamp"))
    return None if ts is None else (now - ts).total_seconds() / 3600.0


def split_taken_over(results, records, my_sid, now, lease_hours, takeover_hours):
    """The addressee's step-down: ``(kept, skipped)`` from ``[(post, reason)]``.

    Only an ask aged ``takeover_hours`` or more can have been taken, so younger
    ones are kept without a lookup. ``held`` and ``unprovable`` (a live claim and
    no session id to show it ours) skip, as unit_claim.decide() refuses them; an
    ask whose own session holds the lease (``already-mine``) is kept."""
    kept, skipped = [], []
    for post, reason in results:
        age = post_age_hours(post, now)
        if age is None or age < takeover_hours:
            kept.append((post, reason))
            continue
        verdict = takeover_verdict(records, post.get("id"), my_sid, now,
                                   lease_hours)
        if verdict["verdict"] in ("held", "unprovable"):
            skipped.append((post, reason, verdict["holder"]))
        else:
            kept.append((post, reason))
    return kept, skipped


# ---------------------------------------------------------------------------
# The clock
# ---------------------------------------------------------------------------

def assess(ask, addressee, replies, live_claim, now, cfg):
    """State and effective age of one ask for one addressee (see the docstring)."""
    post_ts = parse_ts(ask.get("timestamp"))
    origin, ack = post_ts, None
    for reply in replies:
        if doer_of(reply) is None:
            continue
        ts = parse_ts(reply.get("timestamp"))
        if ts is not None and (origin is None or ts > origin):
            origin, ack = ts, reply
    row = {"id": ask.get("id"), "author": ask.get("author"),
           "type": ask.get("type"), "addressee": addressee}
    if origin is None:
        return {**row, "state": "unaged", "age_hours": None,
                "post_age_hours": None, "doer_ack": None}
    age = (now - origin).total_seconds() / 3600.0
    row["age_hours"] = round(age, 2)
    row["post_age_hours"] = None if post_ts is None else round(
        (now - post_ts).total_seconds() / 3600.0, 2)
    row["doer_ack"] = None if ack is None else {
        "id": ack.get("id"), "doer": doer_of(ack)}
    answered = any(author_agent(r) == addressee and doer_of(r) is None
                   for r in replies)
    if answered:
        state = "answered"
    elif live_claim is not None:
        state = "taken"
        row["held_by"] = {"author": live_claim.get("author"),
                          "session_id": live_claim.get("session_id"),
                          "claim_id": live_claim.get("id")}
    elif age < cfg["aging_hours"]:
        state = "fresh"
    elif age >= cfg["window_hours"]:
        state = "beyond_reach"
    elif age >= cfg["takeover_hours"]:
        state = "takeover"
    else:
        state = "aging"
    row["state"] = state
    return row


def build_report(posts, roster, handled_by_agent, claim_records, now, cfg,
                 self_agent, scan_fn, ask_fn, lease_hours):
    """Assess every addressed ask on the board and sort it into the ladder.

    *scan_fn(posts, agent, my_ids)* is board_triage.scan, so the addressing rules
    are triage's own and cannot drift; *ask_fn(post)* keeps the asks (a plain FYI
    owes nothing). Posts an addressee has a HANDLED receipt for are never aged
    for it, and an ask any of its addressees handled or answered is not takeable.

    Returns the payload keys plus ``index`` ({msg_id: {...}}, internal: the take
    command reads one ask's state from it)."""
    replies = {}
    for post in posts:
        parent = post.get("reply_to")
        if parent:
            replies.setdefault(str(parent), []).append(post)
    live = live_takeovers(claim_records, now, lease_hours)
    me = (self_agent or "").strip().lower()

    index = {}
    for agent in roster:
        handled = handled_by_agent.get(agent, set())
        my_ids = {str(p.get("id")) for p in posts if author_agent(p) == agent}
        for post, reason in scan_fn(posts, agent, my_ids):
            if not ask_fn(post):
                continue
            pid = str(post.get("id"))
            entry = index.setdefault(pid, {"post": post, "rows": {},
                                           "handled_by": set()})
            if pid in handled:
                entry["handled_by"].add(agent)
                continue
            row = assess(post, agent, replies.get(pid, []), live.get(pid),
                         now, cfg)
            row["reason"] = reason
            entry["rows"][agent] = row

    own, takeable, taken, beyond = [], [], [], []
    unaged = fleet_aging = answered = 0
    for pid, entry in index.items():
        rows = entry["rows"]
        states = {a: r["state"] for a, r in rows.items()}
        entry["takeable"] = False
        for agent, row in rows.items():
            state = row["state"]
            answered += state == "answered"
            unaged += state == "unaged"
            if state == "beyond_reach":
                beyond.append(row)
            if state == "taken":
                taken.append(row)
            if agent == me and state in ("aging", "takeover"):
                own.append(row)
        others = [a for a in rows if a != me]
        if any(states[a] in ("aging", "takeover") for a in others):
            fleet_aging += 1
        # Takeable: nobody the ask was addressed to has handled or answered it,
        # none of them is the taker, the taker did not post it, and EVERY
        # addressee row has reached the takeover step and no lease holds it.
        if (rows and me not in rows and not entry["handled_by"]
                and author_agent(entry["post"]) != me
                and all(s == "takeover" for s in states.values())):
            entry["takeable"] = True
            first = next(iter(rows.values()))
            takeable.append({
                "id": pid, "author": entry["post"].get("author"),
                "type": entry["post"].get("type"),
                "addressees": sorted(rows),
                "age_hours": min(r["age_hours"] for r in rows.values()),
                "post_age_hours": first.get("post_age_hours"),
                "doer_ack": first.get("doer_ack"),
            })

    def oldest_first(rows):
        return sorted(rows, key=lambda r: -(r.get("age_hours") or 0))

    cap = int(cfg["max_report"])
    own, takeable = oldest_first(own), oldest_first(takeable)
    beyond = oldest_first(beyond)
    return {
        "own_aging": own[:cap], "own_aging_count": len(own),
        "takeover_eligible": takeable[:cap],
        "takeover_eligible_count": len(takeable),
        "fleet_aging_count": fleet_aging,
        "taken": taken[:cap], "taken_count": len(taken),
        "beyond_reach_count": len(beyond),
        "beyond_reach_oldest": beyond[:3],
        "answered_count": answered,
        "unaged_count": unaged,
        "asks_assessed": len(index),
        "index": index,
    }


# ---------------------------------------------------------------------------
# The fleet visibility digest
# ---------------------------------------------------------------------------

def recent_digest(posts, now, cooldown_hours):
    """True when ANY agent posted an ``ask-aged`` digest inside the cooldown. The
    post IS the cooldown record (shared and durable, as handoff-aging-check's)."""
    for post in posts:
        if DIGEST_TAG not in [str(t) for t in (post.get("tags") or [])]:
            continue
        ts = parse_ts(post.get("timestamp"))
        if ts is not None and (now - ts) < timedelta(hours=cooldown_hours):
            return True
    return False


def digest_rows(index):
    """Every (ask, addressee) pair now in aging or takeover, oldest first."""
    rows = []
    for entry in index.values():
        for row in entry["rows"].values():
            if row["state"] in ("aging", "takeover"):
                rows.append(row)
    rows.sort(key=lambda r: -(r.get("age_hours") or 0))
    return rows


def digest_text(report, cfg):
    """The visibility digest. It opens with a count, not an agent name, so triage
    never reads it as addressed to anyone (first-line-address)."""
    rows = digest_rows(report["index"])
    cap = int(cfg["max_report"])
    lines = ["{} board ask(s) unhandled past {:g} h (window {:g} h); {} takeable "
             "past {:g} h; {} older than the window.".format(
                 len(rows), cfg["aging_hours"], cfg["window_hours"],
                 sum(1 for r in rows if r["state"] == "takeover"),
                 cfg["takeover_hours"], report["beyond_reach_count"])]
    for row in rows[:cap]:
        lines.append("- {} for {} ({:.1f} h, {})".format(
            row["id"], row["addressee"], row["age_hours"], row["state"]))
    if len(rows) > cap:
        lines.append("- ... and {} more".format(len(rows) - cap))
    lines.append("Take one past {:g} h: bash core/scripts/board-triage.sh take "
                 "--msg-id <id>".format(cfg["takeover_hours"]))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# The one place that reads a real board
# ---------------------------------------------------------------------------

def gather_inputs(channel, cfg):
    """Read what build_report needs from the real board.

    Returns ``{posts, roster, handled, claims, lease_hours, failed}``. A read that
    could not be made lands in ``failed`` and is never folded into an empty
    result: an empty handled-receipt set would read every ask as unhandled, and
    an empty claims list would read every ask as free, both confident wrong
    answers (verify-before-assuming rule 4)."""
    import board as board_mod
    import board_triage

    failed = []
    try:
        posts = board_triage._board_read(channel, cfg["lookback_hours"])
    except board_triage.DisposeError as exc:
        failed.append("board-read: " + str(exc)[:200])
        posts = []
    roster = sorted(board_triage._get_local_roster())
    if not roster:
        failed.append("roster: no local agents resolved")
    handled = {a: board_mod._load_read_msg_ids(channel, a, "handled")
               for a in roster}
    if posts and roster and not any(handled.values()):
        failed.append("handled receipts: none for any roster agent (sidecar "
                      "missing or unreadable); every ask would read unhandled")
    lease = unit_claim.load_lease_hours()
    try:
        claims = unit_claim._read_board(lease, fresh=True)
    except SystemExit as exc:
        claims = []
        failed.append("unit-claim read refused (rc={}); takeover state "
                      "unknown".format(exc.code))
    return {"posts": posts, "roster": roster, "handled": handled,
            "claims": claims, "lease_hours": lease, "failed": failed}
