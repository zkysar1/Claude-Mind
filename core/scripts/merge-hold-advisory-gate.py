#!/usr/bin/env python3
"""PreToolUse[Bash] ADVISORY: put the deploy-hold verdict in front of a merge ().

A `gh pr merge` or a push to a default branch is the moment a hold either binds or is
violated, and the check that should precede it was honor-system. This hook resolves the target
repo from the command or the working directory, asks the world's hold checker, and hands the
verdict to the model as additionalContext. Shapes, the NOT-covered list, the cost, and every
advisory text live in `_merge_hold_predicate.py` (single source of truth shared with the tests).

ADVISORY, NEVER A DENY. The decision is always `allow` and the command always runs: a hard gate
would freeze the fleet on a stale hold, which is the disease this hook exists to cure.

Fail-open contract (CRITICAL -- do not change without revisiting the trade; the owner's directive
in g-115-7811): any parse, IO or logic error approves silently. A check that did not complete is
rendered as NOT CHECKED, never as CLEAR. A world with no hold checker gets no advisory at all.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from hook_helpers import approve_no_mutation, emit_advisory, stdin_json_or_approve
except Exception:
    sys.exit(0)

# Cheap prefilter: every merge-shaped command contains one of these words, almost no other does.
_PREFILTER = ("merge", "push")


def _advise(P, hits):
    """The advisory text for `hits`, or None when there is nothing to say."""
    from _paths import PROJECT_ROOT, WORLD_DIR
    world = str(WORLD_DIR) if WORLD_DIR else ""
    if not world or not os.path.isfile(os.path.join(world, P.CHECKER_RELPATH)):
        return None
    root = str(PROJECT_ROOT)
    names, unresolved = [], []
    for hit in hits:
        kind, value = P.resolve_target(hit, root)
        if kind == "target" and value.lower() not in [n.lower() for n in names]:
            names.append(value)
        elif kind == "unresolved" and hit.kind == "merge" and value not in unresolved:
            unresolved.append(value)
    budget, started, verdicts = P.check_budget_s(), time.monotonic(), []
    for name in names[:P.MAX_TARGETS]:
        left = budget - (time.monotonic() - started)
        if left < 0.5:
            verdicts.append(P.Verdict("NOT CHECKED", name, reason="the check budget was spent on an earlier target"))
        else:
            verdicts.append(P.check_target(world, root, name, left))
    return P.advisory_text(verdicts, unresolved, max(0, len(names) - P.MAX_TARGETS))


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
    try:
        import _merge_hold_predicate as P
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else os.getcwd()
        hits = P.find_hits(command, cwd)
        text = _advise(P, hits) if hits else None
    except Exception:
        approve_no_mutation()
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
