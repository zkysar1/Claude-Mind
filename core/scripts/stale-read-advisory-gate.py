#!/usr/bin/env python3
"""PreToolUse[Bash|Agent|Task] ADVISORY: make product-repo staleness visible at the read ().

A search that names a path inside a product checkout, or a subagent spawn whose prompt
names one, is evaluated with the READ-ONLY `read_state` of product-repo-freshness.py. The
verdict, the behind-count and the age of the origin ref it was taken against reach the model
as additionalContext only when the tree is a hazard or unverified. Predicate, cost and the
NOT-covered list live in `_stale_read_predicate.py`.

ADVISORY, NEVER A DENY, and it never fetches or pulls. Fail-open: any error approves silently.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from hook_helpers import approve_no_mutation, emit_advisory, stdin_json_or_approve
except Exception:
    sys.exit(0)


def main():
    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if tool not in (None, "Bash", "Agent", "Task", "task") or not isinstance(tool_input, dict):
        approve_no_mutation()
    try:
        import _stale_read_predicate as P
        P.ensure_agent(payload)  # before _paths is first imported
        from _paths import PROJECT_ROOT
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else os.getcwd()
        state_dir = os.path.join(str(PROJECT_ROOT), "core", "logs", "stale-read-advisory")
        text = P.evaluate(tool or "Bash", tool_input, cwd, state_dir=state_dir)
    except Exception:
        approve_no_mutation()
    if text:
        emit_advisory(text)
    approve_no_mutation()


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
