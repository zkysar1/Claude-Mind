#!/usr/bin/env python3
"""Flag goal text that tells its executor to write another Body's worker-ref slot.

A slot, refs/workers/<agent>/<sid>, is written only by its own Body
(iteration-push.sh --push-worker-ref) and read only by others: the reducer's
drain consumes it. Measured once (g-378-18895): a goal asked for a result to be
left "on the Body's own ref" after naming a live peer's slot, the Body that ran
it pushed onto that slot, and the peer was left with a slot holding a commit its
own checkout lacked, so its publish and merge steps refused.

Two shapes are flagged, in the instruction-bearing text of a goal:
  * a slot named as the target of a write verb ("push ... to refs/workers/a/s");
  * a slot named anywhere, plus a write verb aimed at "the ref" / "the Body's own
    ref" / "that slot", which the reader resolves to the slot just named.
A slot belonging to the executor itself is never flagged. Advisory, never a
refusal: the goal may be sound work with one bad sentence in it.

Usage:
  slot_write_directive.py claim --claim-file - [--agent A] [--sid S]
      stdin/file = the claim response JSON; prints the warning on stderr, exit 0.
  slot_write_directive.py sweep [--agent A] [--sid S]
      stdin = the JSON array aspirations-read.sh prints; lists flagged goals.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

# The fields a goal's instructions are written in. outcome_note is a record of
# what was done, never an instruction, so it is not read.
FIELDS = ("title", "description", "verification", "progress_note")

_SID = r"[0-9a-f]{8}[0-9a-f-]*"
_SLOT_PATH = re.compile(r"refs/workers/(?P<agent>[\w.-]+)/(?P<sid>" + _SID + ")", re.I)
# A slot written by its short id: "the f6fe190e slot", "slot f6fe190e".
_SLOT_SHORT = re.compile(
    r"\b(?:(?:slot|carrier ref|worker ref)\s+(?P<a>[0-9a-f]{8})\b"
    r"|(?P<b>[0-9a-f]{8})(?:'s)?\s+(?:carrier |worker )?(?:slot|ref)\b)", re.I)
# Base or imperative forms only: "pushed", "pushing" and "--push-worker-ref" are not orders.
_VERB = re.compile(r"(?<![-\w./])(force-push|push|leave|put|publish|cherry-pick|land)(?![-\w])", re.I)
# A word in front of a verb that makes it a noun or a description ("the push").
_NOUN_MARKERS = frozenset((
    "the a an that this its each every no any by of your last next first second previous "
    "prior earlier later failed refused one carrier ref worker own their his her my our"
).split())
_NEGATION = re.compile(r"\b(?:not|never|no|don't|cannot|without|avoid|rather than|instead of)\b", re.I)
_TARGET_PREFIX = re.compile(
    r"(?:\b(?:to|onto|into|on)\s+(?:the\s+)?(?:(?:carrier|worker)\s+)?(?:(?:ref|slot)\s+)?|:)\s*$", re.I)
_ANAPHOR = re.compile(
    r"\b(?:on|onto|to|into)\s+(?:the|that|its|their|this)\s+(?:body'?s?\s+)?(?:own\s+)?"
    r"(?:(?:carrier|worker)\s+)?(?:ref|slot)\b(?!\s+(?:refs/|[0-9a-f]{8}))", re.I)
# A quoted phrase is a mention of an order, not an order; a quoted git command still is one.
_QUOTED = re.compile(r'"(?![^"\n]{0,200}\bgit )[^"\n]{0,300}"|\u201c(?![^\u201d\n]{0,200}\bgit )[^\u201d\n]{0,300}\u201d')
_SENTENCE_END = re.compile(r"[.!?;]\s|\n")
_CLAUSE_BREAK = re.compile(r"[,()]")


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def goal_text(goal):
    """The goal's instruction text, one string, with quoted mentions blanked out."""
    text = "\n".join(s for f in FIELDS for s in _strings(goal.get(f)))
    return _QUOTED.sub(" ", text)


def _is_own(agent, sid8, exec_agent, exec_sid):
    if not exec_sid or sid8 != exec_sid[:8].lower():
        return False
    return agent is None or not exec_agent or agent.lower() == exec_agent.lower()


def _named_slots(text, exec_agent, exec_sid):
    """(start, label) for every slot the text names that is not the executor's own."""
    found = []
    for m in _SLOT_PATH.finditer(text):
        agent, sid = m.group("agent"), m.group("sid")[:8].lower()
        if not _is_own(agent, sid, exec_agent, exec_sid):
            found.append((m.start(), f"refs/workers/{agent}/{sid}"))
    for m in _SLOT_SHORT.finditer(text):
        sid = (m.group("a") or m.group("b")).lower()
        if not _is_own(None, sid, exec_agent, exec_sid):
            found.append((m.start(), f"slot {sid}"))
    return found


def _sentence_before(text, pos, limit=200):
    head = text[max(0, pos - limit):pos]
    cut = 0
    for m in _SENTENCE_END.finditer(head):
        cut = m.end()
    return head[cut:]


def _order_verb(clause):
    """The write verb that orders a write to what follows this clause, or None.

    The verb must sit next to the target: a verb a clause away belongs to a record
    ("code put into main, the rest sits only on <slot>"), not to an order.
    """
    for m in reversed(list(_VERB.finditer(clause))):
        between = clause[m.end():]
        if len(between) > 80 or _CLAUSE_BREAK.search(between):
            continue
        before = clause[:m.start()]
        words = before.split()
        if words and words[-1].strip("\"'(`,").lower() in _NOUN_MARKERS:
            continue
        if _NEGATION.search(before[-40:]):
            continue
        return m.group(1)
    return None


def find_directives(text, exec_agent=None, exec_sid=None):
    """[(slot label, the sentence that orders a write to it)] for this text."""
    others = _named_slots(text, exec_agent, exec_sid)
    if not others:
        return []
    hits = []
    for start, label in others:
        head = _sentence_before(text, start)
        prefix = _TARGET_PREFIX.search(head)
        if prefix and _order_verb(head[:prefix.start()]):
            hits.append((label, " ".join(text[start - len(head):start + 80].split())))
    for m in _ANAPHOR.finditer(text):
        head = _sentence_before(text, m.start())
        if _order_verb(head):
            hits.append((others[0][1], " ".join(text[m.start() - len(head):m.end() + 40].split())))
    seen, unique = set(), []
    for label, sentence in hits:
        if sentence not in seen:
            seen.add(sentence)
            unique.append((label, sentence))
    return unique


def goal_directives(goal, exec_agent=None, exec_sid=None):
    return find_directives(goal_text(goal), exec_agent, exec_sid)


def warning(goal_id, hits):
    label, sentence = hits[0]
    return (
        f"[aspirations-claim] ANOTHER BODY'S SLOT (g-378-18895): {goal_id} reads as an order to write "
        f"{label}: \"{sentence[:200]}\"\n"
        "  A slot is written only by its own Body and consumed only by the reducer's drain. Read or merge "
        "FROM it if the goal needs that, never push TO it. Your work goes where your own role puts it "
        "(a worker: iteration-push.sh --push-worker-ref, your own ref). If the goal meant your own ref, "
        "fix its wording.")


def _load(path):
    raw = sys.stdin.read() if path == "-" else open(path, encoding="utf-8").read()
    value, _ = json.JSONDecoder().raw_decode(raw.lstrip())
    return value


def main(argv=None):
    ap = argparse.ArgumentParser(prog="slot_write_directive.py")
    ap.add_argument("command", choices=("claim", "sweep"))
    ap.add_argument("--claim-file", default="-")
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT") or None)
    ap.add_argument("--sid", default=os.environ.get("MIND_SID") or None)
    args = ap.parse_args(argv)

    if args.command == "claim":
        try:  # advisory: an unreadable response must never fail a claim
            goal = _load(args.claim_file).get("goal") or {}
            hits = goal_directives(goal, args.agent, args.sid)
        except Exception as exc:  # noqa: BLE001
            print(f"[aspirations-claim] slot check skipped: {type(exc).__name__}", file=sys.stderr)
            return 0
        if hits:
            print(warning(goal.get("goal_id") or goal.get("id") or "?", hits), file=sys.stderr)
        return 0

    aspirations = _load(args.claim_file)
    goals = [g for a in aspirations for g in (a.get("goals") or [])]
    open_goals = [g for g in goals if g.get("status") in ("pending", "in-progress", "blocked", "candidate")]
    flagged = [(g.get("id"), goal_directives(g, args.agent, args.sid)) for g in open_goals]
    flagged = [(gid, hits) for gid, hits in flagged if hits]
    print(f"swept={len(open_goals)} flagged={len(flagged)}")
    for gid, hits in flagged:
        print(f"{gid} :: {hits[0][0]} :: {hits[0][1][:240]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
