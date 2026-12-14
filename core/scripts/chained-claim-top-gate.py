#!/usr/bin/env python3
"""PreToolUse[Bash] hook -- WARN (non-blocking advisory) when claim-top is chained ().

claim-top's verdict (CLAIMED / HELD / NO-CLAIM) is the last line of its own output, so a call
chained behind another command's long output fills the 2,000-character preview and cuts the
verdict off (the 2026-11-25 and 11-30 spills, g-353-13698). This gate WARNS the Body to run
claim-top ALONE before the call runs. It does not refuse: the call still runs (advisory shape).

The predicate lives in _chained_claim_top_predicate.py -- shared with a future detective, the
piped-wrapper triad's lesson (g-115-14082).

FAIL-OPEN CONTRACT: any parse/IO/logic error approves (empty stdout + exit 0). A broken gate is
recoverable; a fail-CLOSED gate would stall autonomous loops. Escape hatch: the
CHAINED_CLAIM_TOP_OVERRIDE token in the payload.
"""

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from hook_helpers import (  # noqa: E402
    approve_no_mutation,
    emit_advisory,
    stdin_json_or_approve,
)
from _chained_claim_top_predicate import OVERRIDE_TOKEN, decide  # noqa: E402


def main() -> None:
    payload = stdin_json_or_approve()
    if payload is None:
        return approve_no_mutation()

    if payload.get("tool_name") != "Bash":
        return approve_no_mutation()

    text = (payload.get("tool_input") or {}).get("command") or ""
    if OVERRIDE_TOKEN in text:
        return approve_no_mutation()

    try:
        reason = decide(text)
    except Exception:
        # Fail open, loudly in the log only. See the contract above.
        return approve_no_mutation()

    if reason:
        return emit_advisory(reason)
    return approve_no_mutation()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        approve_no_mutation()
