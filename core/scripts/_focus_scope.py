"""Which goals the standing strategic_focus directive covers: a whole lane, or part of one.

The directive's prose names lanes as `asp-NNN` tokens, and every consumer reads only
`primary` (+ `secondary`). A lane named as `asp-NNN[tag:a,b]` is SCOPED: the directive
covers only that lane's goals carrying at least one of the listed tags. A bare `asp-NNN`
covers the whole lane, exactly as before this module existed.

WHY A SCOPE AND NOT A SMALLER LANE (owner chat 2026-11-13). A focus lane can be a large
parking lot whose few critical goals are the reason it was named: the lane held 516 open
goals, 21 of them the work the owner called critical. Naming the lane boosts all 516,
and the selector's floor hoists any of them over everything outside the focus lanes, so
the follow-on work grew around the critical work. Moving the critical goals to a lane of
their own renumbers every one of them (aspirations-move-goals.py) and strands every
reference to the old ids. A board directive targeting the goals scores them but cannot
reach the floor, which keys on lane membership, so the goals the owner called critical
would rank BELOW every other focus lane. A scope keeps those goals on the floor and takes
the rest of the lane off it.

ONE PARSER FOR EVERY CONSUMER (guard-7207, g-115-10389). goal-selector (boost, floor,
banners), directive_mix_check (and through it groom's focus-lane relief) and the goal
flow report all take the lane set AND the scope from parse(), so they cannot disagree
about which goals the directive covers. A bare `asp-NNN` also matches inside
`asp-NNN[tag:x]`, so a reader that knows only the lane regex still sees the lane; it
reads the whole lane, which is the pre-scope behavior.

When one lane is named both bare and scoped, the scope wins: the scoped form is the more
deliberate statement, and a bare mention elsewhere in the prose (a history sentence, a
rationale clause) must not silently widen it back to the whole lane.
"""

from __future__ import annotations

import re

ASP_RE = re.compile(r"\basp-\d+\b")
SCOPE_RE = re.compile(r"\b(asp-\d+)\[tag:([a-z0-9][a-z0-9-]*(?:,[a-z0-9][a-z0-9-]*)*)\]")


def parse(text):
    """-> (lanes: set[str], scope: {lane: set[tag]}). Never raises on a string."""
    text = text or ""
    lanes = set(ASP_RE.findall(text))
    scope = {}
    for lane, tags in SCOPE_RE.findall(text):
        scope.setdefault(lane, set()).update(tags.split(","))
    return lanes, scope


def covers(asp_id, tags, lanes, scope):
    """True when the directive covers a goal in `asp_id` carrying `tags`."""
    if not asp_id or asp_id not in (lanes or ()):
        return False
    want = (scope or {}).get(asp_id)
    if not want:
        return True
    if isinstance(tags, str):
        tags = [tags]
    return any(str(t) in want for t in (tags or ()))
