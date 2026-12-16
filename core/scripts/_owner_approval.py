"""Owner approval of one goal (): the marker that lets the strategic-focus
floor treat a goal the owner approved by name as focus work.

WHY. team-state.yaml `strategic_focus` names aspiration lanes, and
goal-selector.apply_strategic_focus_floor keeps one lane goal at index 0 whenever the
scorer's top pick is not lane work. A goal the owner approved that sits OUTSIDE those
lanes could not be selected while any lane goal was claimable, so the only way past the
floor was an edit to the owner's own directive text (measured 2026-12-10 on a downstream
deployment and recorded in g-378-18048: one aspiration added to strategic_focus.primary
for 27 minutes to run one approved goal, which opened the floor to that aspiration's 49
pending goals meanwhile).
The marker is the explicit, auditable way past it: it names the owner's words and the
record that holds them, it covers one goal, and it lapses.

THE FIELD (goal-schemas.md, "Owner Approval Field"):

    owner_approval: {"ref": "msg-...", "quote": "<the owner's words>",
                     "approved_at": "YYYY-MM-DDTHH:MM:SS"[, "cite": "prompt:<id>"]}

READ SIDE. The floor honors a marker only while verdict() reads true: the shape holds,
approved_at is inside the TTL and not in the future, and `ref` resolves to a record of the
DECISIONS channel whose text contains `quote`. Anything else is ignored with one stderr
warning. A marker only ever ADDS its goal to the floor's nominees, so a bad one costs
nothing but the warning; it can never take a goal out of a pool.

WRITE SIDE. A board record proves nothing about WHO spoke: the board takes a post's author
from its caller, and the owner's words reach it only as an agent's relay (_owner_cite, the
P7 review of 2026-12-01, which removed a board message as proof of an owner's ask). So the
record `ref` names is the audit trail, not the proof. The proof is where the marker is
written, write_refusal(): from an interactive session (assistant or reader mode, the owner
at the keyboard), or from any session whose `cite` is a prompt:<id> naming the owner's own
typed message in THAT session's owner-prompt log (_owner_prompt, written only by the
UserPromptSubmit hook), at most a day old and containing `quote`. Add-goal drops a caller's
marker and a whole-aspiration rewrite keeps the stored one, as for owner_ask_provenance.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import _owner_prompt

FIELD = "owner_approval"
#: the board channel `ref` must live on
CHANNEL = "decisions"
DEFAULT_TTL_DAYS = 14
#: a quote shorter than this would match nearly any record that mentions the goal
MIN_QUOTE_CHARS = 12
MAX_QUOTE_CHARS = 600
#: how far past the reader's clock approved_at may sit, for clocks that differ a little
FUTURE_SKEW = timedelta(hours=1)
TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
KEYS = ("ref", "quote", "approved_at", "cite")
_REF = re.compile(r"msg-[A-Za-z0-9][A-Za-z0-9._-]{0,119}\Z")
_PROMPT_CITE = re.compile(r"prompt:(p-[0-9a-f]{12})\Z")


def norm(text) -> str:
    """Whitespace collapsed and case folded: how a quote is compared with a record."""
    return " ".join(str(text or "").split()).casefold()


def parse_time(text):
    """A naive UTC datetime from TS_FORMAT, or None."""
    try:
        return datetime.strptime(str(text), TS_FORMAT)
    except ValueError:
        return None


def shape_problem(value):
    """Why `value` is not an owner_approval object, or None when it is."""
    if not isinstance(value, dict):
        return "owner_approval is an object {ref, quote, approved_at}"
    extra = sorted(str(k) for k in value if k not in KEYS)
    if extra:
        return f"owner_approval has no key {extra[0]!r} (keys: {', '.join(KEYS)})"
    ref = value.get("ref")
    if not (isinstance(ref, str) and _REF.match(ref)):
        return "owner_approval.ref is the id of a record on the decisions channel (msg-...)"
    quote = value.get("quote")
    n = len(norm(quote)) if isinstance(quote, str) else 0
    if not MIN_QUOTE_CHARS <= n <= MAX_QUOTE_CHARS:
        return (f"owner_approval.quote is the owner's own words, {MIN_QUOTE_CHARS} to "
                f"{MAX_QUOTE_CHARS} characters (this one has {n})")
    if parse_time(value.get("approved_at")) is None:
        return "owner_approval.approved_at is YYYY-MM-DDTHH:MM:SS, UTC"
    cite = value.get("cite")
    if cite is not None and not (isinstance(cite, str) and _PROMPT_CITE.match(cite)):
        return "owner_approval.cite is prompt:<id>, an owner prompt of the writing session"
    return None


def lapse_problem(value, now, ttl_days=DEFAULT_TTL_DAYS):
    """Why a well-shaped marker no longer holds at `now` (naive UTC), or None."""
    at = parse_time(value.get("approved_at"))
    if at is None:
        return "owner_approval.approved_at is unreadable"
    if at > now + FUTURE_SKEW:
        return f"approved_at {value.get('approved_at')} is in the future"
    age = now - at
    if age > timedelta(days=ttl_days):
        return f"the approval lapsed: approved {age.days} day(s) ago, the limit is {ttl_days}"
    return None


def resolve_problem(value, record):
    """Why `record` (what `ref` resolved to, or None) does not hold the owner's words."""
    ref = value.get("ref")
    if not isinstance(record, dict):
        return (f"{ref} is not on this box's {CHANNEL} channel (a record posted from "
                f"another box may not have synced yet)")
    if record.get("channel") != CHANNEL:
        return f"{ref} is a record of channel {record.get('channel')!r}, not {CHANNEL!r}"
    if norm(value.get("quote")) not in norm(record.get("text")):
        return f"the text of {ref} does not contain the quote"
    return None


def verdict(value, find_record, now, ttl_days=DEFAULT_TTL_DAYS):
    """(True, "") when the floor may honor `value` at `now`, else (False, why).
    `find_record(ref)` returns the decisions-channel record or None; it runs only for a
    marker that passed the shape and lapse tests."""
    why = shape_problem(value) or lapse_problem(value, now, ttl_days)
    if why:
        return False, why
    why = resolve_problem(value, find_record(value["ref"]))
    return (False, why) if why else (True, "")


def _prompt_miss(session_dir, pid, quote, now):
    """Why prompt:<pid> is not the owner's own message containing `quote`, or None."""
    if session_dir is None:
        return "no session bound to this agent to look the prompt up in"
    rec = _owner_prompt.find(session_dir, pid)
    if rec is None:
        return "no owner prompt with that id in this session"
    try:
        at = datetime.strptime(str(rec.get("ts") or ""), _owner_prompt.TS_FORMAT)
    except ValueError:
        return "the prompt record has no readable time"
    when = now or datetime.now(timezone.utc)
    when = when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when
    if when - at.replace(tzinfo=timezone.utc) > _owner_prompt.MAX_AGE:
        return f"the prompt is older than {int(_owner_prompt.MAX_AGE.total_seconds() // 3600)} h"
    if norm(quote) not in norm(rec.get("text")):
        return "the owner's message does not contain the quote"
    return None


def write_refusal(value, interactive, session_dir=None, now=None):
    """Why `owner_approval` = `value` may not be written from this session, or None.

    `interactive` is the caller's reading of the session's binding mode (the caller owns
    _goal_source.INTERACTIVE_MODES); `session_dir` is that session's directory when it is
    bound to the writing agent. A clear (None, "" or {}) is open to every session, since
    it only takes an approval away."""
    if value is None or value == "" or value == {}:
        return None
    why = shape_problem(value)
    if why:
        return why
    if interactive:
        return None
    cite = value.get("cite")
    if not cite:
        return ("owner_approval is written only from an interactive session (assistant or "
                "reader mode), or with cite \"prompt:<id>\" naming the owner's own message "
                "in THIS session; a loop never approves a goal on its own (P7)")
    miss = _prompt_miss(session_dir, _PROMPT_CITE.match(cite).group(1), value["quote"], now)
    return None if miss is None else f"cite {cite} does not prove the owner said it: {miss}"
