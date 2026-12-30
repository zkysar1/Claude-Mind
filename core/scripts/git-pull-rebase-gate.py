#!/usr/bin/env python3
"""PreToolUse[Bash] hook -- Layer A of the git-pull-rebase defense ().

Refuses a worker Body running a git REBASE through any of its spellings, naming the
safe alternative (``bash core/scripts/worker-own-merge.sh start``). A rebase drops
merge commits and rewrites the surviving shas, so the carrier tip
(``refs/workers/<agent>/<sid>``) becomes unreachable and every carrier push is
refused -- the publish wedge that wedged two worker Bodies on 2026-12-17.

The predicate lives in _git_pull_rebase_predicate.py. The rule file
(.claude/rules/git-pull-rebase.md) is Layer B; it loads only when one of this gate's
files is touched, so the refusal below carries what a Body has to do. There is no
Layer C detective.

FAIL-OPEN CONTRACT: any parse/IO/logic error approves, and nothing catches what a
broken gate missed afterwards, so the predicate's tests are the guard on the gate.
A fail-CLOSED gate would block legitimate Bash calls and stall autonomous loops. Escape hatch: the
GIT_PULL_REBASE_OVERRIDE token in the payload (a written justification, logged to
core/logs/git-pull-rebase-overrides.jsonl).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from hook_helpers import (  # noqa: E402
    PASS_RESULT,
    deny_result,
    finish,
    stdin_json_or_approve,
)
from _git_pull_rebase_predicate import OVERRIDE_TOKEN, decide  # noqa: E402

LEDGER_RELPATH = Path("core/logs/git-pull-rebase-overrides.jsonl")

DENY_TEMPLATE = (
    "BLOCKED by git-pull-rebase-gate (g-378-19153): this command runs a git "
    "REBASE, which a worker Body must not do on its own checkout.\n\n"
    "{findings}\n\n"
    "A rebase drops merge commits and gives the surviving commits new shas, so no "
    "local branch holds the carrier tip (refs/workers/<agent>/<sid>) any more and "
    "every carrier push is refused -- the publish wedge that wedged two worker "
    "Bodies on 2026-12-17. The safe path is the own-merge lane, which folds origin "
    "into the carrier WITHOUT rewriting it:\n\n"
    "  bash core/scripts/worker-own-merge.sh start\n\n"
    "A plain `git pull` (merge mode, the repo default) is safe too.\n\n"
    "HEAD already sits mid-rebase? The same start clears it, keeps HEAD and the "
    "working tree as they are, and names any next step. NEVER --abort on a carrier "
    "branch: it discards working-tree state.\n\n"
    'GIT_PULL_REBASE_OVERRIDE="<why>" in front passes this gate, for a genuine '
    "exception. The justification is required non-empty and is logged to "
    "core/logs/git-pull-rebase-overrides.jsonl for audit. It does not lift the "
    "deny list in .claude/settings.json, which refuses `git rebase` and "
    "`git pull --rebase` all the same."
)


def _find_override(tokens: list[str]) -> str | None:
    """The override justification when GIT_PULL_REBASE_OVERRIDE=<value> is present.
    Empty-string justification returns "" (present but invalid); absent returns None."""
    for tok in tokens:
        if tok.startswith(OVERRIDE_TOKEN + "="):
            return tok.split("=", 1)[1].strip()
    return None


def _log_override(justification: str, command: str, env) -> None:
    """Append an audit row. Fail-open -- a logging error must not block."""
    try:
        env_override = env.get("GIT_PULL_REBASE_LEDGER")
        if env_override:
            ledger = Path(env_override)  # test hermeticity
        else:
            root = Path(__file__).resolve().parents[2]
            ledger = root / LEDGER_RELPATH
        ledger.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "justification": justification,
            "command_head": command[:300],
        }
        with ledger.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def evaluate(payload, env):
    """(exit_code, stdout, stderr) for one PreToolUse payload. An accepted override
    appends its audit row here."""
    if not isinstance(payload, dict):
        return PASS_RESULT
    if payload.get("tool_name") != "Bash":
        return PASS_RESULT
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return PASS_RESULT
    command = tool_input.get("command")
    if not isinstance(command, str) or not command:
        return PASS_RESULT
    if "git" not in command:
        return PASS_RESULT  # cheap prefilter before any tokenization

    try:
        reason = decide(command)
    except Exception:
        return PASS_RESULT  # fail open, loudly in the log only
    if not reason:
        return PASS_RESULT

    # Override hatch: GIT_PULL_REBASE_OVERRIDE="<justification>" bypasses + logs.
    from _git_pull_rebase_predicate import _tokenize  # noqa: E402  (local: only on a finding)
    tokens = _tokenize(command) or []
    justification = _find_override(tokens)
    if justification:
        _log_override(justification, command, env)
        return PASS_RESULT

    lines = [f"  {reason}"]
    if justification == "":
        lines.append(
            f"  [override-rejected] {OVERRIDE_TOKEN} present but EMPTY -- "
            "a written justification is required"
        )
    return deny_result(DENY_TEMPLATE.format(findings="\n".join(lines)))


def main() -> None:
    finish(evaluate(stdin_json_or_approve(), os.environ))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        # Bottom catch-all: a broken hook must never block legitimate work.
        pass
