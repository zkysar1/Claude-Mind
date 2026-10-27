#!/usr/bin/env python3
"""PreToolUse[Bash] hook -- refuse a ``grep -o`` whose pattern opens with a bounded
wildcard when it scans a world JSONL store (g-115-11177, guard-7453).

Canonical failure: ``grep -o ".\\{0,260\\}<literal>.\\{0,60\\}" "$WORLD_PATH/aspirations.jsonl"``
ran in the foreground, the harness moved it to the background at its 120s timeout
instead of killing it, and the next write to the store failed (WinError 5) until
the orphaned grep was killed. guard-7453 had been encoded 11 hours earlier by the
agent that ran it; the prose did not survive a context compaction, so the check
now lives at the tool layer. Mechanism, scope and the list of shapes NOT covered:
_leading_wildcard_grep_predicate.py (single source of truth).

DENY, NOT ADVISORY, for the reason silent-zero-gate.py records: a non-blocking
PreToolUse hook reaches the model only through ``permissionDecision: "allow"``,
which would short-circuit the sibling DENY gates on this matcher. The cost is
small -- the predicate needs a ``.jsonl`` operand, a ``{lo,hi}`` quantifier and a
grep command word before it fires.

NO OVERRIDE TOKEN, deliberately (g-115-11177). Every need this refuses has an equally capable
form it does not (trailing-context-only pattern, ``grep -obF`` offsets,
``aspirations-query.sh --description-contains``), so an escape hatch would add
only a way to repeat the incident. The deny therefore names none.

Fail-open contract (CRITICAL -- do not change without revisiting the trade):
any parse/IO/logic error -> approve. A broken gate is recoverable; a fail-closed
gate would block legitimate Bash calls and stall autonomous loops.
"""

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from hook_helpers import (  # noqa: E402
    approve_no_mutation,
    emit_deny,
    stdin_json_or_approve,
)
from _leading_wildcard_grep_predicate import deny_text, find_violation  # noqa: E402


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

    approve_no_mutation()


if __name__ == "__main__":
    # except Exception lets SystemExit (raised by approve/emit_deny via
    # sys.exit) propagate cleanly. The catch is only for unexpected bugs in
    # main() - in which case we still fail-open per the docstring contract.
    try:
        main()
    except Exception:
        sys.exit(0)
