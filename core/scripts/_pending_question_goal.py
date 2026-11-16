"""Question goals: the ONE place that knows how a pending question is carried by a goal.

g-115-13149. pending-questions-add.sh files a question as a goal. The reader, the
closer and human-blocked-defer-join.py each have to recognise one, translate its
status into the question vocabulary and read what it carries, so that knowledge
lives here once instead of in three copies.

fetch_question_goals() is the one function here that reaches the daemon. Every
consumer that has to look a question up by its id (the defer join, the
blocked-signal sweep) asks it, so the query is written once. The rest is pure.

The status translation is a TRANSLATION, not a merge: _pending_question_status.py
warns that the question vocabulary and the goal vocabulary must not be merged
(guard-1127). The two sets stay separate and this module maps one onto the other at
the boundary.

pending-questions-add.sh is bash and cannot import this. Its description labels are a
lock-step copy of LABELS below; test_pending_questions_read_goals.py pins them by
building every fixture with the real writer.
"""

from __future__ import annotations

import json
import re

# The owner-reply pointer (): the ONE predicate the drain's writer and every
# reader share. GUARDED, and failing toward LISTING the question: this module is imported by
# the reader, the closer and the digests, and a missing sibling must cost one extra ask,
# never every consumer (the same posture as the owner-decided park import in the digests).
try:
    from gates.owner_reply_filed import owner_reply_ref
    OWNER_REPLY_PREDICATE_LOADED = True
except Exception:  # noqa: BLE001
    def owner_reply_ref(goal):  # type: ignore[misc]
        return None

    OWNER_REPLY_PREDICATE_LOADED = False

ORIGIN_PREFIX = "pending_question:"
# Found in the description the writer composes. aspirations-query.sh has no prefix
# mode for origin_signal, so a query asks for this marker and callers keep a goal
# only if question_id() returns something (a goal that merely QUOTES the marker has
# a different origin).
DESCRIPTION_MARKER = "filed through pending-questions-add.sh"
DEFAULT_LABEL = ("DEFAULT ACTION (what the agent does, or already did, unless "
                 "the owner answers otherwise): ")
LABELS = ("QUESTION: ", DEFAULT_LABEL, "CONTEXT: ", "RAISED WHILE EXECUTING: ",
          "TO ANSWER: ")
# Goal statuses that mean the question was WITHDRAWN rather than answered.
WITHDRAWN = ("skipped", "expired", "superseded", "decomposed", "archived")
# A closed goal leaves the goal store this many hours later, with no record-level
# recovery (aspirations_eviction.age_days in core/config/aspirations.yaml, pinned by
# test_pending_question_goal.py; tree node goal-id-eviction-shelf-life). A question
# carried by a goal is therefore in NO store once its answer is older than this, and a
# reader of "the id is nowhere" must not take that for "never filed".
EVICTION_WINDOW_HOURS = 72
# The answerer is free text and may contain spaces ("owner via bravo relay"); the
# timestamp is what the closer writes (%Y-%m-%dT%H:%M:%S), which is what keeps an
# answerer such as "owner at HQ: urgent" from being read as "owner" + a timestamp.
_CLOSE_LINE = re.compile(
    r"^CLOSED by (.+?) at (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:: (.*))?$", re.M)


def question_id(goal):
    """The legacy question id a goal carries, or "" if it is not a question goal."""
    origin = str(goal.get("origin_signal") or "")
    return origin[len(ORIGIN_PREFIX):] if origin.startswith(ORIGIN_PREFIX) else ""


def is_question_goal(goal):
    """True if this goal record IS a question, not merely a goal that cites one.

    Another goal can share the origin_signal without being a question: the follow-up the
    all-blocked scan files for a stale question does. The description the writer composes
    tells them apart, and it is what the reader's query keys on. For a consumer that holds
    raw goal records and must not list a question twice (the completion digest).
    """
    return bool(question_id(goal)) and DESCRIPTION_MARKER in str(goal.get("description") or "")


def question_status(goal_status):
    """Translate a goal status into the question vocabulary.

    completed -> resolved; skipped/expired/superseded/decomposed/archived -> retired;
    anything else (open, unknown, absent) -> pending, so an unknown state stays
    visible rather than being read as settled.
    """
    s = str(goal_status or "").strip().lower()
    if s == "completed":
        return "resolved"
    if s in WITHDRAWN:
        return "retired"
    return "pending"


def close_line(answered_by, ts, rationale=""):
    """The line pending-questions-close.sh appends to a closed question goal's note.

    ``ts`` is ``%Y-%m-%dT%H:%M:%S``. Both free-text parts are folded onto one line so
    that what is written always parses back; an empty answerer is written as
    "unspecified" rather than as a line nothing can read.
    """
    who = " ".join(str(answered_by or "").split()) or "unspecified"
    why = " ".join(str(rationale or "").split())
    line = "CLOSED by %s at %s" % (who, ts)
    return "%s: %s" % (line, why) if why else line


def parse_close_line(note):
    """(answered_by, answer) from the last close line in a note, or None."""
    found = _CLOSE_LINE.findall(str(note or ""))
    return (found[-1][0], found[-1][2]) if found else None


def sections(desc):
    """Split a question goal's description into its labelled paragraphs.

    Paragraphs are separated by a blank line, so a label counts only at the start of
    one: a multi-paragraph QUESTION stays whole up to the next label.
    """
    marks = []
    for lab in LABELS:
        i = desc.find("\n\n" + lab)
        if i >= 0:
            marks.append((i, lab))
    marks.sort()
    out = {}
    for n, (i, lab) in enumerate(marks):
        end = marks[n + 1][0] if n + 1 < len(marks) else len(desc)
        out[lab] = desc[i + 2 + len(lab):end].strip()
    return out


def entry_from_goal(g):
    """Translate ONE question goal into a legacy-shaped entry dict, or None."""
    qid = question_id(g)
    if not qid:
        return None
    status = question_status(g.get("status"))
    sec = sections(str(g.get("description") or ""))
    title = str(g.get("title") or "")
    e = {
        "id": qid,
        "question": sec.get("QUESTION: ") or (
            title[len("Question: "):] if title.startswith("Question: ") else title),
        "default_action": sec.get(DEFAULT_LABEL, ""),
        "status": status,
        "carrier_goal": g.get("goal_id") or g.get("id"),
    }
    optional = [
        ("priority", g.get("priority")),
        ("type", g.get("category")),
        ("created", g.get("created_at")),
        ("context", sec.get("CONTEXT: ")),
        ("source_goal", sec.get("RAISED WHILE EXECUTING: ")),
        ("agent", g.get("filed_by_agent")),
    ]
    if status == "pending":
        # The owner's reply to a digest naming this question is filed as a directive
        # (). The question STAYS pending: this only says the reply exists, so
        # a reader can tell "answered, owing its close" from "waiting on the owner".
        reply = owner_reply_ref(g)
        if reply:
            e["owner_reply_filed"] = reply
    else:
        # An answer is only an answer on a completed goal; a withdrawn goal's note
        # says why it was withdrawn.
        note = g.get("outcome_note")
        answered_by = g.get("completed_by")
        if status == "resolved":
            closed = parse_close_line(note)
            if closed:
                answered_by, note = closed
        optional += [
            ("answer" if status == "resolved" else "resolved_note", note),
            ("answered_by", answered_by),
            ("resolved_at", g.get("completed_at")),
        ]
    for key, val in optional:
        if val not in (None, ""):
            e[key] = val
    return e


# When one question id has several carrier goals the OPEN one decides: a question that is
# still pending must never read as answered because an older copy of it was.
_STATUS_RANK = {"pending": 2, "resolved": 1, "retired": 0}


def fetch_question_goals():
    """(rows, error): the goal rows that carry a pending question, read from the goal store.

    One query for every consumer that has to look a question up by its id (the defer join,
    the blocked-signal sweep). The error is RETURNED, never swallowed, so a caller that
    cannot find an id reads it as unverifiable rather than missing. ``_rt`` is imported
    here, not at module level: the reader and the closer import this module and must not
    pay for the daemon client.
    """
    import _rt  # noqa: PLC0415  sibling module, lazy by design (see above)

    try:
        raw = _rt.rt_call("GET", "/v1/aspirations/query",
                          query={"description_contains": DESCRIPTION_MARKER, "full": "true"})
    except _rt.RtError as e:  # noqa: BLE001
        return [], f"question-goal read failed: {e.body or e}"
    try:
        rows = json.loads(raw)
    except (TypeError, ValueError):
        return [], "question-goal read returned non-JSON"
    if not isinstance(rows, list):
        return [], "question-goal read returned a non-list"
    return [g for g in rows if isinstance(g, dict) and question_id(g)], None


def status_map(rows):
    """{question id: status in the question vocabulary} over goal rows; the open carrier wins."""
    out = {}
    for g in rows:
        qid, st = question_id(g), question_status(g.get("status"))
        if qid and (qid not in out or _STATUS_RANK[st] > _STATUS_RANK[out[qid]]):
            out[qid] = st
    return out
