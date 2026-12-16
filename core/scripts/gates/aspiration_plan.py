#!/usr/bin/env python3
"""Plan check: is a project filed with a plan, and do the children of a decomposed goal
still carry what the parent promised (g-306-718).

A project (scope project or initiative) carries a short plan on its own record:

    plan:
      done_when: the result, true in the world, not "the goals are closed"
      seen_by:   who or what reads that result there
      leans_on:  [rl-pile, ...]   what must stay true meanwhile that no goal of the plan
                                  provides: ids of the program risk list, a full sentence for
                                  a dependency the list does not hold yet, or "nothing: <why>"
      adds_to:   [rl-pile, ...]   optional: lines this project's own work makes worse
      meanwhile: what the project does while a line it leans on is in trouble
      done_goal: the goal whose outcome is done_when (optional pointer)

evaluate() says whether that plan is complete and agrees with the risk list as it stands
today; evaluate_children() says whether a decomposition dropped one of the parent's
outcomes. Both are pure: the caller reads the world and passes in the ids of the active
lines and the lines in trouble. Conventions: core/config/conventions/aspirations.md
"Project plan check" and core/config/conventions/risk-lines.md.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence

from _goal_source import infer as origin_source
from gates.aspiration_supply import tokens

GATE_ID = "aspiration-plan-check"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "scopes": ["project", "initiative"],  # a sprint and a single goal are not checked
    "min_shared_words": 2,                # an outcome says a text when it shares this many
    "min_share": 0.34,                    # distinctive words and this share of the text's own
    "min_text_chars": 12,                 # shorter than this is not an answer
    "min_reason_chars": 20,               # shorter than this is not a reason
}

LINE_PREFIX = "rl-"                       # how a line of the program risk list is named
DIRECTED = "user"                         # what _goal_source.infer() calls work a person asked for
_NOTHING = ("nothing:", "none:")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def entries(value: Any) -> List[str]:
    """A plan field that takes a list, as the texts in it; one text counts as a list of one."""
    if isinstance(value, str):
        value = [value]
    return [e.strip() for e in value if isinstance(e, str) and e.strip()] if isinstance(value, list) else []


def outcomes(goal: Any) -> List[str]:
    """A goal's written outcomes."""
    ver = goal.get("verification") if isinstance(goal, dict) else None
    raw = ver.get("outcomes") if isinstance(ver, dict) else None
    out: List[str] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            item = " ".join(v for v in item.values() if isinstance(v, str))
        if _text(item):
            out.append(item.strip())
    return out


def carriers(text: str, goals: Sequence[Dict[str, Any]], cfg: Dict[str, Any]) -> List[int]:
    """Positions of the goals one of whose outcomes says what the text says (it shares
    enough of the text's distinctive words), the one that shares most first. A pointer, not a proof: the texts nobody
    carries are the useful output, and a wrong miss is settled by naming the goal."""
    want = tokens(text)
    if not want:
        return []
    # A text with fewer distinctive words than the floor is carried by sharing all of them:
    # without the cap a one-word outcome could never be carried, not even by its own copy.
    need = min(len(want), max(int(cfg["min_shared_words"]), int(math.ceil(float(cfg["min_share"]) * len(want)))))
    shared = [(max([len(want & tokens(o)) for o in outcomes(goal)] or [0]), i) for i, goal in enumerate(goals)]
    return [i for n, i in sorted(shared, key=lambda pair: (-pair[0], pair[1])) if n >= need]


def _named(pointer: Any, goals: Sequence[Dict[str, Any]]) -> List[int]:
    """The goals a pointer names: a position (1 is the first) or the start of a title."""
    if isinstance(pointer, bool):
        return []
    # isdecimal, not isdigit: isdigit also says yes to characters int() refuses (a superscript two).
    if isinstance(pointer, int) or (isinstance(pointer, str) and pointer.strip().isdecimal()):
        n = int(pointer)
        return [n - 1] if 1 <= n <= len(goals) else []
    start = _text(pointer).casefold()
    return [i for i, goal in enumerate(goals) if start and _text(goal.get("title")).casefold().startswith(start)]


def _fail(check: str, message: str, remedy: str) -> Dict[str, str]:
    return {"check": check, "message": message, "remedy": remedy}


def _result(gated: bool, failures: List[Dict[str, str]], notes: List[str], **more: Any) -> Dict[str, Any]:
    return {"gate": GATE_ID, "gated": gated, "would_block": bool(failures), "failures": failures,
            "notes": notes, **more}


def _config(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(config, dict):
        cfg.update({k: v for k, v in config.items() if v is not None})
    return cfg


def evaluate(asp: Dict[str, Any], *, active_lines: Optional[Iterable[str]],
             in_trouble: Optional[Dict[str, str]] = None,
             config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Is this project filed with a plan that agrees with the risk list as it stands?

    active_lines: ids of the list's active lines, or None when this world has no list or
    it could not be read (line ids are then not checked, and the result says so).
    in_trouble: {line id: where it stands, in words} for the lines in trouble right now.
    """
    cfg = _config(config)
    scope = _text(asp.get("scope")).lower()
    if not cfg.get("enabled", True) or scope not in {str(s).lower() for s in cfg["scopes"]}:
        return _result(False, [], [], reason="not a project-sized aspiration")
    plan = asp.get("plan")
    if not isinstance(plan, dict):
        return _result(True, [_fail(
            "plan_missing", "a %s is filed with a plan, and this record has none" % scope,
            'set "plan" on the record: done_when, seen_by, leans_on, and adds_to when its own work '
            "makes a risk line worse")], [])

    failures: List[Dict[str, str]] = []
    notes: List[str] = []
    short, reason = int(cfg["min_text_chars"]), int(cfg["min_reason_chars"])
    goals = [g for g in asp.get("goals") or [] if isinstance(g, dict)]

    done_when = _text(plan.get("done_when"))
    if len(done_when) < short:
        failures.append(_fail(
            "done_when_missing", "the plan does not say when the project is done",
            "plan.done_when: the result, true in the world (merged, deployed, read by what uses it), "
            'not "the goals are closed"'))
    elif not goals:
        notes.append("the record has no goals yet: which goal carries done_when is checked when it has")
    elif plan.get("done_goal") not in (None, ""):
        named = _named(plan.get("done_goal"), goals)
        if not named:
            failures.append(_fail(
                "done_goal_unknown", "plan.done_goal names no goal of this record",
                "give the start of that goal's title, or its position (1 is the first goal)"))
        elif not any(outcomes(goals[i]) for i in named):
            failures.append(_fail(
                "done_goal_without_outcome", "the goal plan.done_goal names has no written outcome",
                "write done_when as one of that goal's verification.outcomes"))
    elif not carriers(done_when, goals, cfg):
        failures.append(_fail(
            "done_when_uncarried",
            "no goal has an outcome that says what plan.done_when says, so closing every goal "
            "would not show the project is done",
            "write it as an outcome of the goal that finishes the project, or name that goal in plan.done_goal"))
    if len(_text(plan.get("seen_by"))) < short:
        failures.append(_fail(
            "seen_by_missing", "the plan does not say who or what sees the result",
            "plan.seen_by: who reads it, or what runs on it, in the place where it is in use"))

    leans, adds = entries(plan.get("leans_on")), entries(plan.get("adds_to"))
    ids = [e for e in leans if e.startswith(LINE_PREFIX)]
    if not leans:
        failures.append(_fail(
            "leans_on_missing", "the plan does not say what it leans on",
            "plan.leans_on: the risk-list lines that must hold for this project to work, a full sentence "
            'for a dependency the list does not hold yet, or "nothing: <why>"'))
    for entry in leans:
        if entry.startswith(LINE_PREFIX):
            continue
        nothing = entry.casefold().startswith(_NOTHING)
        said = entry.split(":", 1)[1].strip() if nothing else entry
        if len(said) < reason:
            failures.append(_fail(
                "leans_on_unclear",
                '"%s" is neither a line of the risk list nor a full sentence' % entry[:80],
                'name a line, say the dependency in a full sentence, or write "nothing: <why>" with the why'))
        elif not nothing:
            notes.append("leans on something the risk list does not hold yet: %s" % entry)

    if active_lines is None:
        if ids or adds:
            notes.append("this world's risk list could not be read: the line ids were not checked")
    else:
        known, bad = set(active_lines), dict(in_trouble or {})
        for entry in sorted(set(ids + adds)):
            if entry not in known:
                failures.append(_fail(
                    "unknown_line", "%s is not an active line of the risk list" % entry[:80],
                    "the active lines are: %s" % (", ".join(sorted(known)) or "none")))
        for entry in ids:
            if entry in bad and len(_text(plan.get("meanwhile"))) < reason:
                failures.append(_fail(
                    "leans_on_line_in_trouble",
                    "it leans on %s, which is in trouble now (%s)" % (entry, bad[entry]),
                    "plan.meanwhile: what the project does while that line is in trouble, or file it "
                    "when the line is back inside its limit"))
        directed = origin_source(asp.get("origin_signal")) == DIRECTED
        for entry in adds:
            if entry not in bad:
                continue
            if directed:
                notes.append("adds to %s, which is in trouble now (%s): filed because a person directed it"
                             % (entry, bad[entry]))
            else:
                failures.append(_fail(
                    "adds_to_line_in_trouble",
                    "its own work makes %s worse, and that line is in trouble now (%s): it waits"
                    % (entry, bad[entry]),
                    "file it when the line is back inside its limit, or take the work that adds to the "
                    "line out of the plan"))
    return _result(True, failures, notes, leans_on=ids, adds_to=[e for e in adds if e.startswith(LINE_PREFIX)])


def evaluate_children(parent: Dict[str, Any], children: Iterable[Any], *,
                      carried_by: Optional[Dict[str, Any]] = None,
                      withdrawn: Optional[Dict[str, Any]] = None,
                      config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Does a decomposition keep what the parent promised?

    Every outcome of the parent is said by a child's outcome, pointed at a child
    (carried_by: {"<n>": title start or position}) or dropped on purpose (withdrawn:
    {"<n>": why}); n is the 1-based position in the parent's verification.outcomes.
    Every child has an outcome of its own.
    """
    cfg = _config(config)
    carried_by = carried_by if isinstance(carried_by, dict) else {}
    withdrawn = withdrawn if isinstance(withdrawn, dict) else {}
    kids = [c for c in children or [] if isinstance(c, dict)]
    failures: List[Dict[str, str]] = []
    notes: List[str] = []
    rows: List[Dict[str, Any]] = []
    if not kids:
        failures.append(_fail("children_missing", "there are no children to check",
                              "pass the children that are about to be written"))
    promised = outcomes(parent)
    if not promised:
        notes.append("the parent has no written outcome: nothing to carry")
    for n, text in enumerate(promised, 1):
        key = str(n)
        if withdrawn.get(key) is not None:
            why = _text(withdrawn.get(key))
            if len(why) < int(cfg["min_reason_chars"]):
                failures.append(_fail("withdrawn_without_reason", "outcome %d of the parent is dropped without a reason" % n,
                                      "say why that outcome no longer has to hold"))
            else:
                rows.append({"outcome": n, "withdrawn": why})
            continue
        pointer = carried_by.get(key)
        named = _named(pointer, kids) if pointer is not None else carriers(text, kids, cfg)
        if named:
            rows.append({"outcome": n, "child": _text(kids[named[0]].get("title")) or named[0] + 1})
        elif pointer is not None:
            failures.append(_fail("carrier_unknown", "carried_by names no child for outcome %d of the parent" % n,
                                  "give the start of that child's title, or its position (1 is the first child)"))
        else:
            failures.append(_fail(
                "parent_outcome_uncarried", "no child carries outcome %d of the parent: %s" % (n, text[:160]),
                'write it as an outcome of the child that delivers it, point at that child ("carried_by": '
                '{"%d": "<title start>"}) or drop it on purpose ("withdrawn": {"%d": "<why>"})' % (n, n)))
    for position, child in enumerate(kids, 1):
        if not outcomes(child):
            failures.append(_fail(
                "child_without_outcome", "child %d (%s) has no written outcome" % (position, _text(child.get("title"))[:80]),
                "a child with no outcome cannot be verified: write its verification.outcomes"))
    dropped = sum(1 for r in rows if "withdrawn" in r)
    line = "PLAN-CHECK: %d parent outcome(s): %d carried, %d withdrawn" % (len(promised), len(rows) - dropped, dropped)
    return _result(True, failures, notes, map=rows, line=line)
