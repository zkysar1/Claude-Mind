"""Defer self-budget check: does a defer rest on the WRITER's own context budget?

THE HOLE. A worker Body whose window is too tight to finish a goal releases it
unstarted. That is a fact about the Body, not about the goal: the next Body
starts with a fresh window. The worker loop says to release such a goal with
`--reason-kind other`, which skips only the releasing box for one hour
(reducer_selection_policy.other_release_boxes, g-115-15867). A defer is the
wrong tool for it. Once a defer's time gate passes, the selector still holds
the goal until defer_reason_set_at + defer_reason_timeout_hours (120 h,
g-115-3150), and each not-due release renews that clock (g-115-12257). So a
defer whose only premise is the writer's window hides the goal from EVERY Body
for up to five days.

MEASURED 2026-11-24. One worker box released 204 goals in a day, 151 of them
citing its own context budget, and held 38 of the 40 budget defers then
pending. After the loop text changed to "no not-due, no defer" (d8e5c475d5) it
wrote 3 more within 30 minutes: the text did not change the habit, so the
write is refused instead.

WHAT THIS REFUSES. A defer_reason that names the writer's window: "context
budget", "context window", "tokens (left) to / before (auto)compact", "zone
is / reads tight", "fresh-window Body". Measured with predicate-fp-measure over
the live corpus (169 defer reasons): it fired on 4, every one a budget release,
0 false positives. "budget", "window", "zone" and "tokens" alone never fire.

DESIGN CONSTRAINTS, the same as defer_self_artifact beside it:

1. Trigger on the FIELD, never on `is_narrative_defer`: every live defer
   carries a structured prefix, so the narrative branch sees none of them.
2. One override, `--force-defer` / `X-Mind-Force-Defer`, the one the sibling
   gates honour.
3. No Layer-D auto-filing: the goal is fine; only the defer is wrong.
4. A narrow, measured predicate. Refusing on loose prose is the guard-1470
   false-positive shape.
5. Decision before prose (guard-3803); every failure path is a no-op ALLOW
   (guard-142). No env reads and no paths.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

__all__ = ["evaluate", "budget_phrases", "REFUSAL_PREFIX"]

REFUSAL_PREFIX = "[defer-self-budget] REFUSED"

# Each alternative names the WRITER's window. Re-measure before widening it.
_BUDGET_RE = re.compile(
    r"context budget|context window|tokens (?:left )?(?:to|before) (?:auto)?compact"
    r"|zone (?:is |reads )?tight|fresh-window Body",
    re.I,
)


def _empty(skip_reason: Optional[str] = None) -> Dict[str, Any]:
    return {
        "refuse": False,
        "reason": None,
        "phrases": [],
        "checked": skip_reason is None,
        "skip_reason": skip_reason,
    }


def budget_phrases(text: Any) -> List[str]:
    """The budget phrases in `text`, in order, lower-cased and de-duplicated."""
    out: List[str] = []
    for m in _BUDGET_RE.finditer(str(text or "")):
        p = m.group(0).lower()
        if p not in out:
            out.append(p)
    return out


def evaluate(goal_id: str, text: Any, *, goal_record: Any = None) -> Dict[str, Any]:
    """Refuse a defer whose premise is the writer's own context budget.

    ALWAYS returns the same shape; every failure path is a no-op ALLOW.

        {"refuse": bool, "reason": str|None, "phrases": [str],
         "checked": bool, "skip_reason": str|None}

    `goal_record` is accepted for call-site symmetry with defer_self_artifact
    and is not read: the premise is in the defer's own text.
    """
    try:
        body = str(text or "")
        if not body.strip():
            return _empty("empty defer_reason")
        result = _empty()
        result["phrases"] = budget_phrases(body)
        # Decision first, prose second (guard-3803).
        result["refuse"] = bool(result["phrases"])
    except Exception:
        return _empty("self-budget check failed internally; allowed")

    if result["refuse"]:
        gid = str(goal_id or "this goal")
        try:
            result["reason"] = (
                REFUSAL_PREFIX + " " + gid + ": this defer rests on the writer's "
                "own context (" + ", ".join("'" + p + "'" for p in result["phrases"])
                + "). The next Body starts with a fresh window, so your window is "
                "not the goal's precondition, and a defer hides the goal from EVERY "
                "Body until defer_reason_set_at + 120 h once its time passes (each "
                "not-due release renews that clock).\n"
                "Instead: (1) if the goal is too big for a FRESH window, release it "
                "with `aspirations-release.sh " + gid + " --source <world|agent> "
                "--reason \"<why>\" --reason-kind other` and write no defer: your box "
                "skips it for 1 h, every other box may take it at once. A claim "
                "survives autocompact, so a tight zone alone is not too big. "
                "(2) If something outside you must happen first, name that "
                "precondition without the budget premise; a clock time alone is not "
                "one. To keep this defer anyway, re-send with --force-defer \"<why>\".")
        except Exception:
            result["reason"] = (REFUSAL_PREFIX + " " + gid + ": the defer rests on "
                                "the writer's own context budget.")
    return result
