#!/usr/bin/env python3
"""PreToolUse[Bash] hook -- refuse a loop that polls a self-matching pgrep/pkill -f,
and flag a sleep loop with no deadline (goal g-115-3398).

DENY: a loop in the Bash call runs 'pgrep -f PAT' / 'pkill -f PAT' and PAT, read as a
regular expression, matches the call's OWN command text. The shell that runs a Bash
call carries that text in its argv, so the pattern finds the shell: `while pgrep`
never ends and `until pgrep` ends at once. The deny message cites guard-1238 and names
the alternatives (PID + kill -0, sentinel file, bracket idiom, no polling). The test
and its measured mechanism live in _pgrep_pkill_wait_predicate.py (single source).

ADVISORY (allow + additionalContext + systemMessage): a while/until loop that sleeps
with no deadline (`date +%s`, $EPOCHREALTIME, $SECONDS) and no counter test is an
unbounded wait. It is not a self-match, so it is advised rather than denied: a poll
on a PID or a sentinel is legitimate.

FAIL-OPEN contract (CRITICAL -- do not change without revisiting the trade):
any parse/IO/logic error -> approve. A broken gate is recoverable; a fail-closed
gate would block legitimate Bash calls and stall autonomous loops.

Hook contract (hook_helpers): approve = exit 0 + EMPTY stdout; deny = exit 0 + JSON
on stdout carrying permissionDecision "deny".
"""

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from hook_helpers import (  # noqa: E402
    advisory_result,
    approve_no_mutation,
    emit_deny,
    stdin_json_or_approve,
)
from _pgrep_pkill_wait_predicate import (  # noqa: E402
    deny_text,
    find_unbounded_wait,
    find_violation,
)


def main():
    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()

    if payload.get("tool_name") != "Bash":
        approve_no_mutation()

    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None

    finding = find_violation(command)
    if finding:
        emit_deny(deny_text(finding))

    if find_unbounded_wait(command):
        # stdout JSON only: the wrapper appends this gate's stderr to the breakage log, where a
        # non-empty file marks a broken gate, so an advisory on stderr reads as breakage ().
        code, out, _err = advisory_result(
            "PGREP-PKILL-WAIT-GATE advisory (goal g-115-3398): a while/until loop in "
            "this call sleeps with no deadline (`date +%s`, `$EPOCHREALTIME`, "
            "`$SECONDS`) and no counter test, so it waits forever if its condition "
            "never becomes true. Bound it: wrap it in `timeout N bash -c '...'`, add a "
            "deadline, or wait on a PID or sentinel the work is certain to produce."
        )
        sys.stdout.write(out)
        sys.exit(code)

    approve_no_mutation()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
