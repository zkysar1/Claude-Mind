#!/usr/bin/env python3
"""PreToolUse[Bash] hook -- deliver the run-full-suite imperative JIT, at the
moment a suite is about to run.

WHY THIS EXISTS (g-115-6469, outcome #3). The behavioural heads of
`.claude/rules/run-full-suite-after-deep-code.md` are the difference between a
trustworthy green and a green that means nothing -- and that rule was 37 KB of
the fixed per-turn preamble, paid by every agent on every turn whether or not
it was ever going to run a suite. Path-scoping it moves the cost to the moment
of use, but scoping ALONE would be a regression: a path-scoped rule loads when
a matching file is touched and is NOT re-injected after a compaction, so an
agent that edits a script, autocompacts, then closes the goal would claim "all
tests pass" with the rule absent -- exactly the failure the rule exists to
prevent.

This hook is the half that makes the scoping safe. It fires off the COMMAND,
not off a file read, so it reaches the closure regardless of what the preamble
happens to hold. Same shape as the gradle rule's defence and for the same
reason: when a rule's knowledge has a chokepoint, the chokepoint is a better
carrier than the preamble. See core/config/conventions/rules-loading.md.

ADVISORY, WITH ONE NARROW DENY. Every test command but one gets `allow` and
runs, with the text above. The one refusal: a worker Body starting the Mind
full suite when git says its checkout carries no framework change of its own
(the run would only re-test origin/main: measured 2026-11-27, two such runs
cost one Body about 6.5 hours in a day). The advisory cannot stop that run,
because its text reaches the model with the tool result (rb-100396). The deny
predicate and its reasons live beside the advisory's, in
`_full_suite_imperative.py`; `FULL_SUITE_NO_CHANGE_OK` in the command lets the
run through.

Fail-open contract: any parse/IO/logic error approves silently, and an error
inside the deny check falls through to the advisory. A broken advisory is
recoverable; a fail-closed one would stall every test invocation in the fleet.

The predicate and the imperative text live in `_full_suite_imperative.py` --
single source of truth shared with the test suite. Do NOT inline either here.
"""

import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from hook_helpers import (  # noqa: E402
    approve_no_mutation,
    emit_deny,
    stdin_json_or_approve,
)
from _full_suite_imperative import (  # noqa: E402
    NO_CHANGE_OVERRIDE,
    NO_CHANGE_REFUSAL,
    OVERRIDE_TOKEN,
    build_message,
    framework_change_state,
    is_worker_command,
    launch_plan,
    matched_families,
    runner_dir,
)


def emit_advisory(message):
    """Non-blocking advisory on the channel that actually reaches the model.

    Field selection is NOT a guess -- it is the shape measured to deliver in
    g-115-3511 (see core/scripts/trailing-echo-exit-gate.py, which carries the
    five-probe table). `allow` + `permissionDecisionReason` alone did NOT
    deliver; the combination below did. Reused rather than re-derived on
    purpose: re-probing needs a FRESH session per probe because hook-injected
    context appears deduped per session, so a negative from inside one session
    cannot distinguish "wrong field" from "already delivered once".

    stderr carries only a ONE-LINE pointer, unlike the sibling gates which echo
    the whole message there. Those fire on a mistake; this one fires on every
    ordinary test invocation, and a 25-line banner in the terminal each time
    would train a human to stop reading hook output altogether.
    """
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "permissionDecisionReason": message,
            "additionalContext": message,
        },
        "systemMessage": message,
    }
    sys.stderr.write(
        "[full-suite-imperative] read the VERDICT line first; never pipe the "
        "runner. (.claude/rules/run-full-suite-after-deep-code.md)\n"
    )
    print(json.dumps(payload))


def no_change_refusal(payload, command):
    """The refusal text when `command` is a worker Body starting the Mind full suite
    in a checkout with no framework change of its own; None for every other
    command, and for every question git or the command text cannot answer."""
    if NO_CHANGE_OVERRIDE in command or not is_worker_command(command):
        return None
    plan = launch_plan(command)
    if plan is None:
        return None
    cwd = payload.get("cwd") or os.environ.get("PROJECT_ROOT")
    tree = runner_dir(plan, cwd)
    if tree is None or framework_change_state(tree) is not False:
        return None
    return NO_CHANGE_REFUSAL


def main():
    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()

    if payload.get("tool_name") != "Bash":
        approve_no_mutation()

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        approve_no_mutation()

    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        approve_no_mutation()

    # Before the advisory's own override: that token silences a banner and must
    # not also wave through a refusal it was never written for.
    try:
        refusal = no_change_refusal(payload, command)
    except Exception:
        refusal = None
    if refusal:
        sys.stderr.write(
            "[full-suite-imperative] refused: a worker's Mind full suite with no "
            "framework change of its own (%s lets it run)\n" % NO_CHANGE_OVERRIDE
        )
        emit_deny(refusal)

    if OVERRIDE_TOKEN in command:
        approve_no_mutation()

    families = matched_families(command)
    if not families:
        approve_no_mutation()

    emit_advisory(build_message(families))
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        approve_no_mutation()
