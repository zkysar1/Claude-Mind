"""Independent-read claim gate (; generalised in ).

A goal that asks for an independent read -- a PR review, a code read, a second
opinion -- loses its evidentiary value when an agent it excludes does the
reading. This gate fires at goal CLAIM time in the daemon claim endpoint, and
goal-selector.py asks it the same question at ranking time, so a goal is never
offered to an agent the claim would refuse.

THREE SIGNALS, TWO STRENGTHS
----------------------------
1. ``not_by`` (g-378-18924) -- a list of agent names the filer excludes from
   the read. The STRUCTURED way to say who may not take it. An agent named in
   it is REFUSED (verdict ``not-by``).
2. The legacy marker (g-378-18062) -- the tag ``independent-read``, or since
   g-378-18924 any tag ending in ``-independent-read`` -- REFUSES ``alpha``,
   the author lane the tag was introduced for (verdict
   ``out-of-independence``). The suffix form exists because the exact tag
   missed the founding case: g-391-253 carried ``use-reader-independent-read``
   and was claimed by the lane its own DONE WHEN excluded (2026-12-16 10:27).
3. Text -- a read goal (``is_read_goal``) with NO ``not_by`` whose title or
   description names the claiming agent in an exclusion phrase ("not alpha",
   "non-alpha", "other than alpha", "neither alpha"). This only FLAGS: the
   claim proceeds and the result carries ``flag`` (verdict
   ``text-names-agent``), which the claim endpoint returns as a warning.

WHY TEXT ONLY FLAGS. Measured 2026-12-16 over 144 read goals (live + archive):
the phrases name an excluded agent on 119 of them, and on the four where the
agent that did the read fell inside its own derived exclusion
(g-394-41/42/45/46) the exclusion was CONDITIONAL -- "a NON-alpha read where
the diff is risk class" on reads asked of that very agent. A text refusal would
have wedged four legitimate claims; a structured field cannot be misread that
way. A filer who means the text as unconditional writes ``not_by``; a filer
whose text is conditional can set ``not_by: []`` to say so, which also
silences the flag.

Fail-open posture (guard-142), same as gates.lane_pin: a false REFUSAL wedges a
legitimate claim, a false ALLOW leaves the status quo ante. So the gate refuses
only on a readable ``not_by`` naming the agent, or alpha plus the marker tag.
Everything else -- a malformed field, a non-dict goal, any exception -- allows.

Public API:
    AUTHOR = "alpha"; TAG = "independent-read"; FIELD = "not_by"
    evaluate(agent, goal, *, meta_dir=None, caller="aspirations-claim",
             telemetry=True) -> dict
    not_by_list(goal) -> list | None
    not_by_problem(value, *, intended_agent=None, active_agents=None) -> str | None
    is_read_goal(goal) -> bool
    excluded_readers(goal) -> frozenset          # close-time, 
    outcome_names_independent_read(goal) -> str | None   # close-time advisory
    text_exclusions(goal, agents) -> list[(agent, phrase)]

Return shape of evaluate (mirrors sibling blocking gates -- gates.lane_pin):
    {"would_block": bool, "fired": bool, "reason": str,
     "verdict": "no-tag"|"not-by"|"out-of-independence"|"text-names-agent",
     "evidence": list[str]}  plus "flag": str when the text names the agent.
``fired`` stays True only for a refusal, as before; a flag is not a block.

Daemon safety: no env reads, no file reads. Every input comes through the
arguments. Telemetry via _gate_log is best-effort and never raises.
"""
from __future__ import annotations

import re

from _gate_log import log as _gate_log  # type: ignore

GATE_ID = "independent-read-gate"

# The one identity the legacy marker refuses, and the tag that marks a goal as
# an independent, non-author read. Module constants so a test (or a future
# widening) can pin them in one place.
AUTHOR = "alpha"
TAG = "independent-read"
TAG_SUFFIX = "-" + TAG
# The structured exclusion field (), registered in _goal_fields.py.
FIELD = "not_by"

_NAME_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
# A read goal by title. Measured with the tag test below as the predicate
# behind the 144-goal census in the module docstring.
_READ_TITLE_RE = re.compile(r"\s*(?:review\s*:|independent\s+read\b)", re.I)


def _norm(text) -> str:
    """Lowercase + collapse whitespace. Non-str input yields ''."""
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s+", " ", text.lower()).strip()


def _split(raw) -> list:
    """A list/tuple, or a comma/semicolon-separated string, as normalised items."""
    if isinstance(raw, str):
        items = re.split(r"[,;]+", raw)
    elif isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        return []
    out = []
    for item in items:
        s = _norm(item)
        if s and s not in out:
            out.append(s)
    return out


def _tags(goal) -> list:
    """The goal's tags, normalised to a lowercase list.

    Accepts a list/tuple of strings (the store's shape) or a comma/semicolon-
    separated string, so the field is readable however a writer stamped it.
    Anything else -- missing, None, a scalar -- yields ``[]``.
    """
    if not isinstance(goal, dict):
        return []
    return _split(goal.get("tags"))


def _marker_tag(goal):
    """The first tag that marks an independent read, or None."""
    return next((t for t in _tags(goal) if t == TAG or t.endswith(TAG_SUFFIX)),
                None)


def not_by_list(goal):
    """The goal's ``not_by`` as a normalised list of agent names.

    None when the field is absent or null -- "the filer said nothing", which is
    different from ``[]``, "the filer said nobody". Read leniently, like tags: a
    comma-separated string is read as its names (the write paths refuse a
    string, so only a hand-made or merged row can carry one). Entries that are
    not agent names are dropped.
    """
    if not isinstance(goal, dict):
        return None
    raw = goal.get(FIELD)
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple, str)):
        return None
    return [n for n in _split(raw) if _NAME_RE.fullmatch(n)]


def not_by_problem(value, *, intended_agent=None, active_agents=None):
    """Why ``value`` may not be stored as a goal's ``not_by``, or None.

    Shape: null (clears it) or a JSON list of agent names. With
    ``intended_agent`` (the add path, after routing): refuses a goal routed to
    an agent its own ``not_by`` refuses. With ``active_agents``: refuses a
    ``not_by`` that names every active agent. Either way no agent could claim
    the goal, and it would sit unclaimed for good (tree node
    routed-to-a-lane-barred-agent). The names are NOT checked against the
    roster: an agent later removed from it must still validate (rb-1700).
    """
    if value is None:
        return None
    if not isinstance(value, list):
        return (f"{FIELD} must be a JSON list of agent names, or null to clear it; "
                f"got {type(value).__name__} {value!r:.80}")
    names = []
    for item in value:
        n = item.strip().lower() if isinstance(item, str) else None
        if not n or not _NAME_RE.fullmatch(n) or n == "either":
            return (f"{FIELD} entries must be agent names (lowercase letters, "
                    f"digits, - or _; 'either' is a routing value, not an "
                    f"agent); got {item!r:.60}")
        names.append(n)
    excluded = set(names)
    ia = _norm(intended_agent)
    if ia and ia != "either" and ia in excluded:
        return (f"intended_agent '{ia}' is also in {FIELD} {sorted(excluded)}: the "
                f"goal would be routed to the one agent its own {FIELD} refuses, "
                f"so no agent could claim it. Route it to 'either' or to another "
                f"agent, or drop '{ia}' from {FIELD}.")
    roster = {n for n in (_norm(a) for a in (active_agents or ()))
              if n and n != "either"}
    if roster and roster <= excluded:
        return (f"{FIELD} names every active agent ({', '.join(sorted(roster))}), "
                f"so no agent could claim the goal. Name only the agents the read "
                f"must not come from.")
    return None


def is_read_goal(goal) -> bool:
    """True for a goal that asks for a read: its title opens with 'Review:' or
    'Independent read', or it carries the marker tag (exact or -suffix)."""
    if not isinstance(goal, dict):
        return False
    title = goal.get("title")
    if isinstance(title, str) and _READ_TITLE_RE.match(title):
        return True
    return _marker_tag(goal) is not None


def excluded_readers(goal) -> frozenset:
    """The agents that may not read this goal, lowercase; empty when none.

    not_by names them, and the marker tag adds AUTHOR: the same two refusals
    evaluate() makes at claim time. close-review-gate.py asks this function at
    close time who an independent verdict may NOT come from (g-378-18974), so
    the claim and the close share one definition, and a test pins the two to
    the same set.
    """
    out = set(not_by_list(goal) or ())
    if _marker_tag(goal) is not None:
        out.add(AUTHOR)
    return frozenset(out)


# The outcome-text signal (): a verification outcome that asks for a
# read by someone other than the author. not_by and the tag are structured; this
# is prose, so the close-time gate only ADVISES on it. Measured 2026-12-17 over
# the 2713 non-read goals in the live store (all statuses): it fires on 87
# (3.2%), 34 of them on the 576 completed goals (5.9%), and 13 of the 87 are
# narration (14.9%): a goal that documents the independent-read lane, or whose
# outcome calls another method's count "independent". A first draft that also
# took "fresh-eyes" and the bare words "independent-review" and "non-alpha"
# fired on 115 with 47 narration (40.9%), mostly file, skill and node names, so
# each pattern below refuses a "-", "." or "/" before its first word, and the
# generic "non-<word> verdict" form is left out ("non-PASS verdict", "non-bot
# review" matched it). Of the 75 matches hand-labelled genuine, this set misses
# one, a "fresh-eyes review" outcome.
_OUTCOME_READ_PATTERNS = (
    r"(?<![\w./-])independent(?:ly)?\s+(?:non[- ]\w+\s+)?"
    r"(?:read|reader|review|reviewer|reviewed|verdict|approv\w*)\b",
    rf"(?<![\w./-])non[- ](?:author|{AUTHOR})\s+"
    r"(?:read|reads|reader|review|reviewer|verdict|approv\w*|seat|agent)\b",
    r"\bwrote neither\b",
    r"\b(?:seat|reader|reviewer|agent)\s+(?:other than|who did not write|"
    r"that did not write|that is not|that is neither|who is not|who is neither)\b",
    rf"\bother than (?:the )?(?:author|closer|builder|executor|{AUTHOR})\b",
)
_OUTCOME_READ_RE = re.compile("|".join(f"(?:{p})" for p in _OUTCOME_READ_PATTERNS),
                              re.I)
# A goal whose own work IS a read produces the verdict, so an outcome naming an
# independent reader describes its deliverable, not what must exist before it
# closes. is_read_goal misses titles such as "Delta read of ..." and "Read: ...".
_READ_TITLE_LEAD_RE = re.compile(
    r"^\W*(?:independent\s+|delta\s+|second\s+)*(?:read|review)\b", re.I)


def outcome_names_independent_read(goal):
    """The phrase in the goal's verification outcomes that asks for an independent
    read, or None. None for a read goal, whose deliverable is the read itself."""
    if not isinstance(goal, dict) or is_read_goal(goal):
        return None
    title = goal.get("title")
    if isinstance(title, str) and _READ_TITLE_LEAD_RE.match(title):
        return None
    ver = goal.get("verification")
    outcomes = ver.get("outcomes") if isinstance(ver, dict) else None
    if isinstance(outcomes, str):
        outcomes = [outcomes]
    if not isinstance(outcomes, (list, tuple)):
        return None
    for item in outcomes:
        m = _OUTCOME_READ_RE.search(item) if isinstance(item, str) else None
        if m:
            return " ".join(m.group(0).split())
    return None


def _exclusion_patterns(name):
    a = re.escape(name)
    return (
        re.compile(rf"\bnon[- ]{a}\b", re.I),
        re.compile(rf"\bnot (?:by |from )?(?:the )?{a}\b(?!['’]s)(?!-\d)", re.I),
        re.compile(rf"\bother than {a}\b(?!['’]s)", re.I),
        re.compile(rf"\bneither {a}\b", re.I),
    )


def text_exclusions(goal, agents) -> list:
    """Which of ``agents`` the goal's title or description names as excluded.

    Returns ``[(agent, phrase), ...]`` with about 40 characters either side of
    the match, in the order ``agents`` was given. Reads only title and
    description, the text the 2026-12-16 census measured.
    """
    if not isinstance(goal, dict):
        return []
    text = "\n".join(v for v in (goal.get("title"), goal.get("description"))
                     if isinstance(v, str))
    if not text:
        return []
    out = []
    for raw in agents or ():
        name = _norm(raw)
        if not _NAME_RE.fullmatch(name) or name == "either":
            continue
        for pat in _exclusion_patterns(name):
            m = pat.search(text)
            if m:
                lo, hi = max(0, m.start() - 40), min(len(text), m.end() + 40)
                out.append((name, " ".join(text[lo:hi].split())))
                break
    return out


def _not_by_message(agent, excluded) -> str:
    return (
        f"independent-read: this goal's {FIELD} {excluded} names '{agent}', so "
        f"the read must come from another agent and the claim is refused at "
        f"claim time (g-378-18924).\n"
        f"CORRECT ALTERNATIVE: leave this goal for an agent not in {FIELD} and "
        f"claim a different goal. If the exclusion is wrong, its filer corrects "
        f"{FIELD} (aspirations-update-goal.sh <goal> {FIELD} '[...]'); there is "
        f"no claim-time override."
    )


def _block_message(agent, tag) -> str:
    return (
        f"independent-read: agent '{agent}' is the author lane and this goal is "
        f"tagged '{tag}' -- an independent, NON-AUTHOR read. Claiming your own "
        f"read is not independent, so the claim is refused at claim time.\n"
        f"Marker: the goal's 'tags' carry '{tag}' ('{TAG}', or a tag ending in "
        f"'{TAG_SUFFIX}').\n"
        f"CORRECT ALTERNATIVE: leave this goal for a non-author agent -- the "
        f"independent read must come from someone other than the author lane. "
        f"Claim a different goal instead.\n"
        f"Genuine edge case: an author who must re-read its own work is NOT the "
        f"intended use of this marker; file a new review goal intended for a "
        f"non-author agent rather than overriding this refusal."
    )


def _flag_message(agent, goal_id, phrase) -> str:
    return (
        f"independent-read: {goal_id or 'this goal'} asks for a read and its text "
        f"names '{agent}' as excluded (\"...{phrase}...\"), but it carries no "
        f"{FIELD}, so the claim was not refused. If the exclusion applies to this "
        f"read, release it before reading anything: set {FIELD} to every agent the text "
        f"excludes (aspirations-update-goal.sh, a JSON list; and intended_agent either if "
        f"it is routed to you), then release with --reason-kind other and a --reason. "
        f"If it does not (a "
        f"condition such as 'where the diff is risk class' is not met), go ahead. "
        f"(g-378-18924)"
    )


def evaluate(agent, goal, *, meta_dir=None, caller: str = "aspirations-claim",
             telemetry: bool = True) -> dict:
    """Run the gate. See the module docstring for the contract.

    Refuses an agent named in the goal's ``not_by``, and ``alpha`` on a goal
    carrying the marker tag. Flags (without refusing) a read goal with no
    ``not_by`` whose text names the agent as excluded. Everything else is a
    no-op ALLOW (fail-open, guard-142).

    `caller` labels this call's gate-firing telemetry. It defaults to the claim
    site; a caller that is not a claim passes its own label so its evaluations
    are not counted as claim attempts.

    `telemetry=False` writes no firing record at all (same contract as
    gates.lane_pin -- a caller probing MANY goals would otherwise flood the
    retirement evaluator's input). The verdict returned is identical either way.
    """
    allow = {"would_block": False, "fired": False, "reason": "no-tag",
             "verdict": "no-tag", "evidence": []}
    _log = _gate_log if telemetry else (lambda *a, **k: None)
    try:
        agent_name = _norm(agent)
        if not agent_name or not isinstance(goal, dict):
            return allow
        goal_id = goal.get("id")

        excluded = not_by_list(goal)
        if excluded and agent_name in excluded:
            _log(GATE_ID, "block", caller=caller,
                 payload={"agent": agent_name, "goal_id": goal_id,
                          "verdict": "not-by"},
                 meta_dir=meta_dir, agent_name=agent_name)
            return {"would_block": True, "fired": True,
                    "reason": _not_by_message(agent_name, excluded),
                    "verdict": "not-by",
                    "evidence": [f"{FIELD}={excluded}"]}

        tag = _marker_tag(goal)
        if tag is not None and agent_name == AUTHOR:
            _log(GATE_ID, "block", caller=caller,
                 payload={"agent": agent_name, "goal_id": goal_id,
                          "verdict": "out-of-independence"},
                 meta_dir=meta_dir, agent_name=agent_name)
            return {"would_block": True, "fired": True,
                    "reason": _block_message(agent_name, tag),
                    "verdict": "out-of-independence",
                    "evidence": [tag]}

        if excluded is None and is_read_goal(goal):
            hits = text_exclusions(goal, [agent_name])
            if hits:
                message = _flag_message(agent_name, goal_id, hits[0][1])
                _log(GATE_ID, "pass", caller=caller,
                     payload={"agent": agent_name, "goal_id": goal_id,
                              "verdict": "text-names-agent"},
                     meta_dir=meta_dir, agent_name=agent_name)
                return {"would_block": False, "fired": False,
                        "reason": message, "verdict": "text-names-agent",
                        "evidence": [hits[0][1]], "flag": message}
        return allow
    except Exception:
        # A broken gate must NEVER wedge the fleet's claims. Fail open.
        return allow
