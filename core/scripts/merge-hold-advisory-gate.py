#!/usr/bin/env python3
"""PreToolUse[Bash]: put the deploy-hold verdict in front of a merge (), and stop a merge out of its turn ().

A `gh pr merge` or a push to a default branch is the moment a hold either binds or is
violated, and the check that should precede it was honor-system. This hook resolves the target
repo from the command or the working directory, asks the world's hold checker, and hands the
verdict to the model as additionalContext. Shapes, the NOT-covered list, the cost, and every
advisory text live in `_merge_hold_predicate.py` (single source of truth shared with the tests).

A HOLD IS ADVICE, NEVER A DENY: a hard gate would freeze the fleet on a stale hold, which is the
disease this hook exists to cure. The one deny is a merge the world's turn checker refuses.

Fail-open contract (CRITICAL -- do not change without revisiting the trade; the owner's directive
in g-115-7811): any parse, IO or logic error approves silently. A check that did not complete is
rendered as NOT CHECKED, never as CLEAR. A world with no hold checker gets no advisory at all.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from hook_helpers import approve_no_mutation, emit_advisory, emit_deny, stdin_json_or_approve
except Exception:
    sys.exit(0)

# Cheap prefilter: every merge-shaped command contains one of these words, almost no other does.
_PREFILTER = ("merge", "push")


def _refuse(P, targets, world, root, deadline):
    """The deny text for the first merge the turn checker refuses, or None.

    Draws from the shared deadline (g-378-19130): the turn check gets min(TURN_BUDGET_S,
    remaining) per merge, so the hook always ends by itself. Uses turn_outcome to tell
    whether the check completed, so a TURN NOT CHECKED line is emitted only when the
    check truly did not answer, never when the turn was simply open."""
    P._turn_not_checked = False
    for hit, kind, name in targets:
        left = min(P.TURN_BUDGET_S, deadline - time.monotonic())
        if hit.kind == "merge" and kind == "target" and left >= 0.5:
            # Check if a turn checker is expected: the checker must exist and the PR must be readable.
            checker_exists = os.path.isfile(os.path.join(world, P.TURN_CHECKER_RELPATH))
            pr_readable = hit.pr is not None
            
            completed, reason = P.turn_outcome(world, root, hit, name, left)
            if reason:
                return P.TURN_HEAD + reason
            if not completed and checker_exists and pr_readable:
                # The turn check was expected (checker exists, PR readable) but did not complete.
                # Per the fail-open contract the merge is not denied, but the model
                # must be told the turn was not verified.
                P._turn_not_checked = True
    return None


def _advise(P, targets, world, root, deadline):
    """The advisory text for `targets`, or None when there is nothing to say.

    Draws from the shared deadline (g-378-19130): the hold check gets whatever the turn
    check left, so the two checks together always end inside the registry limit."""
    if not os.path.isfile(os.path.join(world, P.CHECKER_RELPATH)):
        return None
    names, unresolved = [], []
    for hit, kind, value in targets:
        if kind == "target" and value.lower() not in [n.lower() for n in names]:
            names.append(value)
        elif kind == "unresolved" and hit.kind == "merge" and value not in unresolved:
            unresolved.append(value)
    verdicts = []
    for name in names[:P.MAX_TARGETS]:
        left = deadline - time.monotonic()
        if left < 0.5:
            verdicts.append(P.Verdict("NOT CHECKED", name, reason="the overall deadline was spent on an earlier check"))
        else:
            verdicts.append(P.check_target(world, root, name, left))
    text = P.advisory_text(verdicts, unresolved, max(0, len(names) - P.MAX_TARGETS))
    # When the turn check did not complete (it returned None for every merge), append a
    # TURN NOT CHECKED line so the merge is not silently given the green light ().
    if getattr(P, "_turn_not_checked", False):
        line = P._render_turn_unchecked("the turn check did not answer within its budget")
        text = (text + "\n\n" + line) if text else line
        P._turn_not_checked = False  # reset for the next call
    return text


def main():
    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()
    if payload.get("tool_name") not in (None, "Bash"):
        approve_no_mutation()
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not any(word in command for word in _PREFILTER):
        approve_no_mutation()
    deny = text = None
    try:
        import _merge_hold_predicate as P
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else os.getcwd()
        hits = P.find_hits(command, cwd)
        if hits:
            from _paths import PROJECT_ROOT, WORLD_DIR
            if WORLD_DIR:
                world, root = str(WORLD_DIR), str(PROJECT_ROOT)
                targets = [(hit,) + P.resolve_target(hit, root) for hit in hits]
                # One shared deadline for both checks (): the turn check and the
                # hold check draw from the same clock, so the hook always ends inside the
                # registry limit even when interpreter start-up and git reads eat into it.
                deadline = time.monotonic() + P.overall_deadline_s()
                deny = _refuse(P, targets, world, root, deadline)
                text = None if deny else _advise(P, targets, world, root, deadline)
    except Exception:
        approve_no_mutation()
    if deny:
        emit_deny(deny)
    if text:
        emit_advisory(text)
    approve_no_mutation()


if __name__ == "__main__":
    # except Exception lets SystemExit (raised by approve/emit_advisory via sys.exit) propagate
    # cleanly. The catch is only for unexpected bugs in main(): fail open, per the docstring.
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
