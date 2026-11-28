#!/usr/bin/env python3
"""PreToolUse[Bash|Read|Grep|Glob] hook -- Layer A of the sealed-surface defense (, guard-7665).

Refuse a tool call that would print names or contents from a SEALED SURFACE the world declared, unless the
Bash command carries the surface's outer redactor. The surfaces are world data
(conventions/sealed-surfaces.md); the predicate lives in _sealed_surface_predicate.py, shared with the
Layer C audit (sealed-surface-audit.py). Schema and semantics: core/config/conventions/sealed-surfaces.md.

FAIL-OPEN CONTRACT (do not change without revisiting the trade): any parse/IO/logic error approves. A broken
gate is recoverable -- the audit proves the config's own controls through the real wrapper; a fail-CLOSED gate
would block legitimate calls and stall autonomous loops. Escape hatch for a command that only QUOTES a path:
the surface's override token in the command.

It also keeps the wrapper's needle cache current (refresh_cache), so a call that cannot name a sealed surface
never starts this interpreter. The payload's cwd is read too (a bare listing in a sealed directory prints its names), and a call
the override token let through is counted in core/logs/sealed-surface-token-uses (no command text).
"""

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
import _sealed_surface_predicate as P  # noqa: E402


def _cache_path():
    return os.environ.get("SEALED_SURFACES_CACHE") or str(SCRIPT_DIR.parent / "logs" / "sealed-surface-needles")


def main() -> None:
    payload = stdin_json_or_approve()
    if payload is None:
        return approve_no_mutation()

    tool = payload.get("tool_name")
    if not isinstance(tool, str):
        return approve_no_mutation()

    try:
        # Any tool name reaches decide(): a surface may add a tool beyond the four built in to its "tools", and the registry wires it.
        cfg, surfaces, _errors, path, mtime_ns = P.load_ex()
        if path is not None:
            P.refresh_cache(_cache_path(), path, surfaces, mtime_ns)
        reason, token_uses = P.decide_ex(tool, payload.get("tool_input"), surfaces, payload.get("cwd"))
    except Exception:
        # Fail open. See the contract above.
        return approve_no_mutation()

    if reason:
        return emit_deny(reason)
    if token_uses:
        # The override token is an honor-system escape, so each call it let through is counted (best effort: record_token_uses never raises).
        P.record_token_uses(tool, token_uses)
    return approve_no_mutation()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        approve_no_mutation()
