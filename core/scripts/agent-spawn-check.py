#!/usr/bin/env python3
"""PreToolUse[Agent|Task] hook — refuse an unprimed subagent brief ().

OWNER DIRECTIVE 2026-10-15 (fix 1 of 4, verbatim): "A spawn check. No hook
looks at a spawn today. Add one that refuses a brief without a role
(read-only or executor), a list of deliverables and the primer. It should
also refuse a fork for multi-step work unless the brief opens with 'you are
not the parent; do only this; write only these files.'"

THE DEFECT (bravo, cc-13, 2026-10-15; 34 subagent transcripts, as recorded
in the owner directive above, g-115-12588): a forked subagent continued
its PARENT'S plan instead of executing its own self-contained brief,
because a fork inherits the parent's whole conversation. 0 of 34 briefs
were built with the mandated context builder (guard-323).

WHAT THIS HOOK ENFORCES (the fork mandate is the owner directive above,
  g-115-12588; the element list below is guard-323's builder contract):
  A spawn is a FORK IFF its brief opens with the literal line
  ``You are not the parent; do only this; write only these files.``
  (see THE FORK RULE below). Two brief shapes, two requirements:

  FRESH brief (no fork line):
    (1) ROLE LINE    — a line starting ``Role: researcher (`` or
                       ``Role: executor (`` — exactly the line
                       build-agent-context.py prints (ROLE_DESCRIPTIONS).
    (2) DELIVERABLES — a line starting ``Deliverables:`` followed, within
                       10 lines, by at least one entry naming a FILE or a
                       RECORD (a path with a directory component or
                       extension, or a record id matching ``[a-z]+-[0-9]+-``
                       shaped ``g-115-4638`` / ``msg-20261016-...``).
    (3) PRIMER       — the context-builder's ``AGENT CONTEXT`` header line
                       (the ``═``-bordered banner build-agent-context.py
                       prints; the substring ``AGENT CONTEXT`` suffices,
                       since only the builder prints it).

  FORK brief (opens with the literal line):
    (1) ROLE LINE    — required (the owner item demands a role on every
                       brief).
    (2) DELIVERABLES — required.
    (3) PRIMER       — WAIVED. A fork inherits the parent's conversation
                       (the Agent tool's own description), so re-embedding
                       the primer is redundant; the fork line is the
                       element it substitutes for. This is the only
                       self-consistent reading of the acceptance outcomes:
                       outcome 2 requires a fork brief that OPENS WITH THE
                       LINE to be ALLOWED, and a fork cannot be required to
                       carry a primer it was designed not to carry.

THE FORK RULE (the 'multi-step' question, outcome 2): a hook cannot judge
whether a brief is multi-step — that is a property of the work, not of the
text. The design notes for this goal say the simplest rule is preferred:
apply the line to every fork. This implementation goes one step further and
makes the LINE ITSELF the fork marker: a brief that opens with the literal
line declares "I am a fork; I inherit the parent's context" and is judged
under the fork shape; every other brief is judged under the fresh shape.
Justification against the 34 historic briefs (the corpus this goal was
filed from): 0 of 34 opened with the line, and 0 of 34 carried the
primer, so the rule classifies the historic corpus as 34/34 fresh-shaped
refusals — the refusal this hook exists to make (they were unprimed
spawns), while any brief a parent writes to a fork going forward is
forced to say what it is. The literal-line test is stated here because
outcome 2 requires the rule to live in the hook header, not in a
comment someone has to dig for.

THE LITERAL FORK LINE (one place, do not retype):
    You are not the parent; do only this; write only these files.

REFUSAL TEXT: names the missing element(s) and the one builder command
that fixes them (``bash core/scripts/build-agent-context.sh --category
<cat> --role <role>``) — the owner item requires both halves.

OVERRIDE (audited, per core/config/conventions/gate-overrides.md):
    AGENT_SPAWN_CHECK_OVERRIDE="<one-line justification>"
A non-empty value allows the spawn and writes an ``override`` firing to the
gate-firings telemetry (the standard ``_gate_log`` channel; the
override-bypass ledger is for CLI-flag gates, this is an env-var gate, the
claim-sid-gate / capability-route-gate shape). An empty or unset value is
not an override.

SAFETY: fail open at every step, exactly the bare-bash-authoring-gate
shape. Unparseable stdin, a tool that is not a spawn tool, a missing or
empty prompt, ANY exception → approve with no mutation. The ONLY non-
approving path is a parsed spawn brief that genuinely lacks a required
element.

OWN-ERROR LOGGING (outcome 4: "fails open on its own error with a logged
line"): the hook_helpers import lives INSIDE main() (not at module level,
deliberately — a departure from the fleet's top-level pattern) so that a
corrupted or missing hook_helpers.py is caught by _main_guarded's
catch-all like any other own error. The catch-all logs a `fail_open`
firing with the exception's repr through the same _gate_log channel
(decision=fail_open is the shared telemetry vocabulary —
_gate_log._VALID_DECISIONS) and then fails open. The wrapper's own
`exit 0` still covers the residual class (a python3 binary that cannot
start), which no in-process catch can log.

Lineage: g-115-12588 (this hook); guard-323 (the builder mandate);
g-115-11962 / g-115-9958 (builder bugs this hook's primer test tolerates —
see PRIMER below); g-115-12589 (the spike on whether a hook can tell a
subagent's call from its parent's — if it lands, THIS hook's fresh/fork
split is where the role enforcement plugs in).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

GATE_ID = "agent-spawn-check"
OVERRIDE_TOKEN = "AGENT_SPAWN_CHECK_OVERRIDE"

# The spawn tool names the fleet's harnesses report. Claude Code reports
# "Agent" (the goal names the Agent tool); this harness (zakcode) reports
# "task"; "Task" is carried for Claude Code versions that uppercase it.
# Any other tool_name is not a spawn and is approved with no mutation.
# The settings.json registration mirrors this set with one matcher per name.
SPAWN_TOOL_NAMES = frozenset({"Agent", "Task", "task"})

# THE LITERAL FORK LINE (outcome 2; do not retype elsewhere).
FORK_LINE = "You are not the parent; do only this; write only these files."

# ROLE LINE: exactly the line build-agent-context.py prints —
#   Role: {role} ({role_desc})
# with role in {researcher, executor}. A brief may carry the line anywhere
# (the builder output sits at the top of the prompt, but the spawn pattern
# appends task text after it); a leading-whitespace-tolerant start match
# covers prompts that indent the builder block.
_ROLE_RE = re.compile(r"^\s*Role:\s+(researcher|executor)\s+\(", re.MULTILINE)

# PRIMER: the builder's bordered header line. The substring AGENT CONTEXT is
# distinctive — only build-agent-context.py prints it (its AGENT CONTEXT
# header). We do NOT require the ═ border characters:  records the
# builder crashing on some category inputs, and  that its output
# can be wildly over-long; the substring test stays the same either way, and
# a builder variant that changes the border should not become a refusal.
_PRIMER_MARK = "AGENT CONTEXT"

# DELIVERABLES: a header line, then within 10 lines at least one entry that
# names a FILE (a path with a directory component or a file extension) or a
# RECORD (the fleet's record-id shapes: g-NNN-NNNN, asp-NNN, msg-YYYYMMDD-
# HHMMSS-..., guard-NNNN, rb-NNNN). The window bounds the header's
# influence so a Deliverables: line at the top of a 200-line brief does not
# claim a file mentioned 90 lines later as prose.
_DELIVERABLES_HEADER_RE = re.compile(r"^\s*Deliverables:\s*(.*)$", re.MULTILINE)
_FILE_RE = re.compile(
    r"(?:[\w.-]+/)*[\w.-]+\.(?:md|py|sh|txt|json|yaml|yml|csv|tsv|toml|html|js|ts|xml|log)"
    r"|/"                                   # an absolute path, any extension
    r"|[\w.-]+/[\w./-]+"                    # a relative path with a component
)
_RECORD_RE = re.compile(
    r"\b(?:g|asp|guard|rb|msg)-[\d][\w-]*"
)


def _log(decision, *, caller=None, form=None, override_reason=None, error=None):
    """Best-effort firing record. NEVER raises, NEVER changes the verdict.

    Routed through the shared _gate_log channel (guard-502): machine-local
    spool on the hot path, batched into the shared store at flush — the same
    mechanism bare-bash-authoring-gate adopted in g-115-3325 for exactly this
    reason. Lazy import: the common path (a non-spawn tool) never reaches a
    _log call and pays neither the import nor the write.
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import _gate_log
        _gate_log.log(GATE_ID, decision, caller=caller, trigger_matched=form,
                      override_reason=override_reason, gate_error=error)
    except Exception:
        return  # telemetry must never influence the gate


def _has_role_line(brief: str) -> bool:
    return bool(_ROLE_RE.search(brief))


def _has_primer(brief: str) -> bool:
    return _PRIMER_MARK in brief


def _has_deliverables(brief: str) -> bool:
    m = _DELIVERABLES_HEADER_RE.search(brief)
    if not m:
        return False
    # Same line may already carry an entry: "Deliverables: report.md, notes"
    rest_of_header = m.group(1)
    after = brief[m.end():]
    window = (rest_of_header + "\n" + after)[:4000]
    lines = window.split("\n")[:10]
    blob = "\n".join(lines)
    if _FILE_RE.search(blob):
        return True
    return bool(_RECORD_RE.search(blob))


def _opens_with_fork_line(brief: str) -> bool:
    # "opens with": the line may be preceded by whitespace / a quote
    # continuation, but it must be the first NON-EMPTY line of the brief.
    for line in brief.splitlines():
        if not line.strip():
            continue
        return line.strip() == FORK_LINE
    return False


DENY_TEMPLATE = (
    "BLOCKED by agent-spawn-check (g-115-12588, guard-323): this subagent "
    "brief is missing required element(s):\n\n"
    "{missing}\n\n"
    "Required elements — a FRESH brief (no fork line) needs ALL THREE:\n"
    "  1. a role line, exactly as the context builder prints it:\n"
    "     Role: researcher (READ-ONLY ...)  |  Role: executor (Can ...)\n"
    "  2. a deliverables list: a line starting 'Deliverables:' followed "
    "within 10 lines by at least one FILE or RECORD name (paths, g-NNN ids)\n"
    "  3. the context-builder primer: run the builder and paste its output "
    "(the bordered 'AGENT CONTEXT' block) into the brief\n\n"
    "A FORK brief instead OPENS WITH the literal line:\n"
    "  {fork_line}\n"
    "and then still carries elements 1 and 2 (the primer is waived — a fork "
    "inherits the parent's conversation).\n\n"
    "The one builder command that fixes a fresh brief:\n"
    "  bash core/scripts/build-agent-context.sh --category <cat> --role "
    "<researcher|executor>\n\n"
    "Genuinely must spawn unprimed (throwaway single-step probe)? Re-run "
    "with a written justification:\n"
    '  {override}="<why this spawn may bypass the spawn check>"\n'
    "The justification is logged for audit (gate-firings, gate "
    f"{GATE_ID}, decision=override)."
)


def _missing_elements(brief: str) -> list[str]:
    missing = []
    if not _has_role_line(brief):
        missing.append("1 ROLE LINE — no 'Role: researcher (...)' / "
                       "'Role: executor (...)' line (the line the context "
                       "builder prints)")
    if not _has_deliverables(brief):
        missing.append("2 DELIVERABLES LIST — no 'Deliverables:' line with "
                       "a file or record name within 10 lines")
    if not _has_primer(brief):
        missing.append("3 PRIMER — no 'AGENT CONTEXT' block from "
                       "build-agent-context.sh (or open the brief with the "
                       "fork line to declare this a fork)")
    return missing


def _check(brief: str):
    """Return the missing-element list for the brief, or None if allowed."""
    is_fork = _opens_with_fork_line(brief)
    if is_fork:
        # Fork shape: role + deliverables required; primer waived.
        missing = [m for m in _missing_elements(brief)
                   if not m.startswith("3 PRIMER")]
        return missing
    return _missing_elements(brief)


def main() -> None:
    # The hook_helpers import is deliberately here, not at module level
    # (OWN-ERROR LOGGING, header): a missing/corrupted hook_helpers.py then
    # raises INSIDE main, so _main_guarded's catch-all logs the fail_open
    # firing instead of the process dying on an unlogged import error.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from hook_helpers import (
        approve_no_mutation,
        emit_deny,
        stdin_json_or_approve,
    )
    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()

    tool_name = payload.get("tool_name")
    if tool_name not in SPAWN_TOOL_NAMES:
        # Not a spawn (or a harness that reports a name we have not seen).
        # Fail open: a missed spawn is an FN this hook tolerates rather
        # than a false refusal of an unrelated tool.
        return approve_no_mutation()

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        approve_no_mutation()

    brief = tool_input.get("prompt")
    if not isinstance(brief, str) or not brief.strip():
        # A spawn with no prompt at all is not checkable text.
        approve_no_mutation()

    override = os.environ.get(OVERRIDE_TOKEN, "")
    missing = _check(brief)
    if not missing:
        _log("pass", caller="spawn", form="brief-complete")
        approve_no_mutation()

    if override.strip():
        _log("override", caller="spawn",
             form="; ".join(m.split(" — ", 1)[0] for m in missing)[:200],
             override_reason=override.strip()[:500])
        approve_no_mutation()

    # Log BEFORE emit_deny: emit_deny terminates the process.
    _log("block", caller="spawn",
         form="; ".join(m.split(" — ", 1)[0] for m in missing)[:200])
    emit_deny(DENY_TEMPLATE.format(
        missing="\n".join("  - " + m for m in missing),
        fork_line=FORK_LINE,
        override=OVERRIDE_TOKEN,
    ))


def _main_guarded() -> None:
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        # Bottom catch-all (outcome 4: "fails open on its own error with a
        # logged line"): a broken hook must never block a legitimate spawn,
        # and its own error must leave a record, not a silent pass.
        # `fail_open` is the shared vocabulary (_gate_log._VALID_DECISIONS).
        # _log never raises, so this path cannot re-enter the catch-all.
        _log("fail_open", caller="spawn",
             form="own-error fail-open", error=repr(exc))


if __name__ == "__main__":
    _main_guarded()
