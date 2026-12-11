"""Defer self-holder check: does a defer wait on a holder that cannot exist?

THE HOLE. A `precondition_unmet` defer on an UNCLAIMED goal whose clearing
event names the goal's OWN holder ("... echo posts when the g-391-03 holder
asks ...") is a deadlock by construction: the defer hides the goal from every
selector until its time gate passes, so no Body can claim it, so no holder
exists to ask, so the defer never clears. rb-102207 (2026-11-20, g-383-20)
names the class: "a note that hands a choice to whoever holds the goal next on
a gated goal is never acted on". The sibling gates in this family cover the
writer's own ARTIFACT (defer_self_artifact, g-353-109) and the writer's own
CONTEXT BUDGET (defer_self_budget, g-115-15867); this lane covers the actor:
the goal's own next holder.

WHAT THIS REFUSES. A defer whose clause (1) sits under a `precondition_unmet:`
prefix, (2) names the goal's own or an unnamed holder — "the <gid> holder",
"this goal's holder", "its next holder", "the holder", "whoever holds ...",
"the claimant" — (3) with a dependency marker ("when/until/asks/waits/..."),
and (4) WITHOUT naming a different goal as the holder's goal. The goal must be
unclaimed (claimed_by and claimed_by_sid both empty); a live claimant means
the holder exists and the defer is actionable.

WHAT PASSES. A defer that names ANOTHER goal's holder ("waiting on the
g-391-30 holder") — that is a real external precondition, not self-deadlock.
A defer on a claimed goal. A holder mention with no dependency marker
(past-tense provenance: "the claimant already posted").

DESIGN CONSTRAINTS, the same as the sibling gates beside it:

1. Trigger on the FIELD, never on `is_narrative_defer`.
2. One override, `--force-defer` / `X-Mind-Force-Defer`, the one the sibling
   gates honour.
3. No Layer-D auto-filing: the goal is fine; only the defer is wrong.
4. A narrow, measured predicate — the census() function below measures the
   firing population over a live store; re-measure before widening.
5. Decision before prose (guard-3803); every failure path is a no-op ALLOW
   (guard-142). No env reads and no paths.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import goal_id_patterns  # : same import shape as defer_self_artifact (rb-3868)

_GOAL_ID_RE = goal_id_patterns.GOAL_ID_PLAIN

__all__ = ["evaluate", "census", "holder_phrases", "REFUSAL_PREFIX"]

REFUSAL_PREFIX = "[defer-self-holder] REFUSED"

# The precondition prefix this lane enforces under (defer_self_artifact's shape).
_PRECOND_PREFIX_RE = re.compile(r"\s*precondition_unmet:\s*", re.I)

# Clause splitting: same shape as defer_self_artifact._CLAUSE_BREAK_RE.
_CLAUSE_BREAK_RE = re.compile(r"\n\s*\n|(?<!\.)[.;!?](?!\.)(?=\s|$)")

# A bare goal id (any shape the fleet writes), used to find WHICH goal a
# holder phrase belongs to. Deliberately broader than _GOAL_ID_RE: a clause
# naming any g-... id other than this goal routes the holder elsewhere.
_OTHER_GOAL_RE = re.compile(r"\bg-(?:xw-)?\d{3}(?:-\d+)?\b")

# Holder-role phrases. Each alternative names a HOLDER (a claimant role),
# never a mere person or agent. Re-measure before widening it.
_HOLD_RE = re.compile(
    r"(?:the\s+|this\s+goal's\s+|its\s+|the\s+goal's\s+|the\s+goal's\s+own\s+)?"
    r"(?:next\s+|current\s+|own\s+)?holder\b"
    r"|\bholder\s+of\s+(?:this|the|its)\s+goal"
    r"|\bwhoever\s+holds\b"
    r"|\bclaimant\b",
    re.I,
)

# Dependency markers: the clause must present the holder as the ACTOR of a
# step still to come, not as past-tense provenance.
_DEP_RE = re.compile(
    r"\bwhen\b|\buntil\b|\bawaits?\b|\bbefore\b|\bonce\b|\basks?\b"
    r"|\bmust\b|\bneeds?\b|\brequires?\b|\bpending\b|\bwaiting\b"
    r"|\bto be\b|\bnot yet\b|\byet\b|\bif\b",
    re.I,
)


def _empty(skip_reason: Optional[str] = None) -> Dict[str, Any]:
    return {
        "refuse": False,
        "reason": None,
        "phrases": [],
        "clauses": [],
        "checked": skip_reason is None,
        "skip_reason": skip_reason,
    }


def holder_phrases(text: Any) -> List[str]:
    """The holder-role phrases in `text`, in order, lower-cased, de-duplicated."""
    out: List[str] = []
    for m in _HOLD_RE.finditer(str(text or "")):
        p = " ".join(m.group(0).lower().split())
        if p not in out:
            out.append(p)
    return out


def _clause(text: str, start: int, end: int) -> str:
    """The clause of `text` containing [start, end)."""
    left = 0
    for m in _CLAUSE_BREAK_RE.finditer(text, 0, start):
        left = m.end()
    m = _CLAUSE_BREAK_RE.search(text, end)
    return text[left:(m.start() if m else len(text))]


def _is_unclaimed(goal_record: Any) -> Optional[bool]:
    """True/False from the record's claim fields; None when unknowable."""
    if not isinstance(goal_record, dict):
        return None
    claimed = goal_record.get("claimed_by")
    claimed_sid = goal_record.get("claimed_by_sid")
    if claimed in (None, "", "null") and claimed_sid in (None, "", "null"):
        return True
    return False


def evaluate(goal_id: str, text: Any, *, goal_record: Any = None) -> Dict[str, Any]:
    """Refuse a defer that waits on this goal's own holder while nobody holds it.

    ALWAYS returns the same shape; every failure path is a no-op ALLOW.

        {"refuse": bool, "reason": str|None, "phrases": [str],
         "clauses": [str], "checked": bool, "skip_reason": str|None}

    `goal_record` is the goal's stored record: the claim state decides whether
    the holder can exist. Without it the check is skipped, never guessed.
    """
    try:
        body = str(text or "")
        if not body.strip():
            return _empty("empty defer_reason")
        if not isinstance(goal_id, str) or not _GOAL_ID_RE.match(goal_id):
            return _empty("goal id is not g-NNN-NN shaped")
        if not _PRECOND_PREFIX_RE.match(body):
            return _empty("defer does not carry the precondition_unmet prefix")
        unclaimed = _is_unclaimed(goal_record)
        if unclaimed is None:
            return _empty("no goal record supplied; claim state unknown")
        if not unclaimed:
            return _empty("goal has a live claimant; the holder can act")

        result = _empty()
        for m in _HOLD_RE.finditer(body):
            clause = _clause(body, m.start(), m.end())
            phrase = " ".join(m.group(0).lower().split())
            # A clause that names a DIFFERENT goal routes the holder elsewhere:
            # a real external precondition, not this goal's deadlock.
            others = [o for o in _OTHER_GOAL_RE.findall(clause) if o != goal_id]
            if others:
                continue
            if not _DEP_RE.search(clause):
                continue  # provenance, not an awaited actor
            result["phrases"].append(phrase)
            result["clauses"].append(" ".join(clause.split())[:240])
        # Decision first, prose second (guard-3803).
        result["refuse"] = bool(result["phrases"])
    except Exception:
        return _empty("self-holder check failed internally; allowed")

    if result["refuse"]:
        try:
            gid = str(goal_id)
            lines = [REFUSAL_PREFIX + " " + gid + ": this defer waits on the "
                     "goal's OWN holder while the goal has NO claimant — a "
                     "deadlock by construction. The defer hides the goal from "
                     "every selector until its time gate passes, so no Body can "
                     "claim it, so no holder exists to perform the awaited "
                     "step (rb-102207: a note that hands a choice to whoever "
                     "holds the goal next on a gated goal is never acted on)."]
            for phrase, clause in zip(result["phrases"], result["clauses"]):
                lines.append("  - the defer names \"" + phrase + "\" as the "
                             "actor of a step still to come: \"" + clause + "\"")
            lines.append("Two legal responses: (1) CLAIM IT — take the goal "
                         "yourself so the holder exists and the awaited step is "
                         "yours to perform, then write no defer; or (2) NAME THE "
                         "REAL PRECONDITION — if another goal's holder or an "
                         "external event must act first, say which goal (the "
                         "gate passes a clause naming it), or re-send with "
                         "--force-defer \"<why>\".")
            result["reason"] = "\n".join(lines)
        except Exception:
            result["reason"] = (REFUSAL_PREFIX + " " + str(goal_id)
                                + ": the defer waits on the goal's own holder, "
                                "and nobody holds the goal.")
    return result


def census(goals: List[Dict[str, Any]], *, goal_id_key: str = "id") -> Dict[str, Any]:
    """READ-ONLY measurement over a list of goal records: which live defers
    would this lane refuse, and why the rest pass.

    Returns {"checked", "refusals": [{id, phrases, clause}], "passes": [{id,
    reason}]} where reason is one of: not-deferred, claimed, no-prefix,
    no-holder-phrase, holder-routed-elsewhere, no-dependency-marker.
    """
    out: Dict[str, Any] = {"checked": 0, "refusals": [], "passes": []}
    for rec in goals or []:
        if not isinstance(rec, dict):
            continue
        gid = str(rec.get(goal_id_key) or "")
        body = rec.get("defer_reason")
        if not (isinstance(body, str) and body.strip()):
            continue
        out["checked"] += 1
        r = evaluate(gid, body, goal_record=rec)
        if r.get("refuse"):
            out["refusals"].append({
                "id": gid, "phrases": r.get("phrases", []),
                "clauses": r.get("clauses", []),
            })
        else:
            skip = r.get("skip_reason") or ""
            reason = "no-holder-phrase"
            if skip == "goal has a live claimant; the holder can act":
                reason = "claimed"
            elif skip.startswith("defer does not carry"):
                reason = "no-prefix"
            elif "no goal record" in skip:
                reason = "no-record"
            elif skip.startswith("goal id is not"):
                reason = "bad-goal-id"
            elif skip.startswith("empty"):
                reason = "empty"
            out["passes"].append({"id": gid, "reason": reason})
    return out
