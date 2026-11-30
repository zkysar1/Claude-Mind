#!/usr/bin/env python3
"""PreToolUse[Write|Edit|MultiEdit] hook adapter for session-manifest-write-gate.

Bridges the Claude Code PreToolUse hook contract (stdin JSON in, structured
deny JSON on stdout) to session-manifest-write-gate.py's decide().

Origin: g-254-05 (asp-254). Prerequisite for g-254-03 settings.json wiring.

Contract:
  Stdin (from Claude Code): {"tool_name": "...", "tool_input": {...}, "session_id": "..."}
  Stdout (to Claude Code):
    - empty + exit 0          → allow with no mutation
    - hookSpecificOutput JSON → deny with reason (also exit 0)

Decision flow, in evaluate(payload, env) (g-115-12621):
  (1) tool_name not in (Write, Edit, MultiEdit) → silent allow
  (2) tool_input.file_path missing or non-absolute → silent allow (out of scope)
  (3) load session-manifest-write-gate.py into this process and call decide()
      (until g-115-12621 this launched a second interpreter on every call)
  (4) allowed=true → silent allow; allowed=false → emit deny JSON

SAFETY: fail open on ANY error. A gate that exits or raises makes evaluate()
return None, which finish() turns into a silent allow, and the catch-all at the
bottom swallows every other uncaught exception. A broken hook never
accidentally emits a partial deny — empty stdout + exit 0 means "approve, no
mutation" per Claude Code's contract.

Pattern source: core/scripts/path-resolution-hook.py:113-148 (extract_file_path,
main flow, approve/deny helpers, catch-all fail-open).
"""

import importlib.util
import os
import sys
from pathlib import Path

# Shared helpers (): extract_file_path, is_absolute_path,
# stdin_json_or_approve, and the verdict builders ().
sys.path.insert(0, str(Path(__file__).resolve().parent))
from hook_helpers import (  # noqa: E402
    PASS_RESULT,
    deny_result,
    extract_file_path,
    finish,
    is_absolute_path,
    stdin_json_or_approve,
)


def _load_gate(path):
    """session-manifest-write-gate.py as a module (a hyphenated script name has
    no import statement)."""
    spec = importlib.util.spec_from_file_location("session_manifest_write_gate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def evaluate(payload, env):
    """(exit_code, stdout, stderr) for one PreToolUse payload, or None when the
    gate cannot judge. The verdict reads this checkout's session manifest and the
    agent's mode file, so the caller must run on the box that makes the write."""
    if not isinstance(payload, dict):
        return PASS_RESULT

    tool_name = payload.get("tool_name", "") or ""
    if tool_name not in ("Write", "Edit", "MultiEdit"):
        return PASS_RESULT

    file_path = extract_file_path(payload.get("tool_input") or {})
    if not file_path or not is_absolute_path(file_path):
        return PASS_RESULT

    project_root = env.get("PROJECT_ROOT", "")
    if not project_root:
        return PASS_RESULT

    gate_script = os.path.join(
        project_root, "core", "scripts", "session-manifest-write-gate.py"
    )
    if not os.path.isfile(gate_script):
        return PASS_RESULT

    # The gate exits when _paths or PyYAML cannot load; that, and any other
    # failure, means it could not judge.
    try:
        verdict = _load_gate(gate_script).decide(Path(file_path))
        allowed = verdict.get("allowed")
    except (Exception, SystemExit):
        return None

    if allowed is True or allowed is None:
        return PASS_RESULT

    # allowed == False — translate to structured deny.
    reason = (
        verdict.get("reason")
        or f"session-manifest-write-gate refused write to {file_path}"
    )
    severity = verdict.get("severity", "block")
    mode = verdict.get("mode", "unknown")
    return deny_result(
        f"session-manifest-write-gate ({severity}, mode={mode}): {reason}\n"
        f"Register the file in core/config/session-manifest.yaml or write "
        f"to a different location."
    )


def main():
    finish(evaluate(stdin_json_or_approve(), os.environ))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
