#!/usr/bin/env python3
"""owner_pii_write_gate.py -- the write-time owner-address gate (, guard-4061).

WHY IT EXISTS. guard-4061 says the owner's PERSONAL email address is PII: it may
enter a durable record only in shape (`o***@e***.com`), never in full. The rule
was honor-system at the file write. The outbound chokepoints (g-306-571) inspect
a board post or a notification, but nothing inspected the Write / Edit /
MultiEdit calls that author the files those records are built from: a closure
narrative under agents/<agent>/temp/, a convention, a tree node, a script. A
leak that starts as a file edit is then copied into the goal store, the board
and git history, none of which forget it. This module is the check at the file
write. The predicate is outbound_data_class's, so the two surfaces cannot
disagree about what "the owner's address" is: the owner's personal address
(USER_EMAIL: the environment, then .env.local), in full, case-insensitive,
unanchored. The owner's work/role address and the fleet's own mailboxes are not
matched, exactly as guard-4061 permits them in full.

ONE CLASS, nothing wider (the g-306-571 rule against widening to arbitrary PII
detection holds here). Credential shapes are NOT checked at this surface: a
fixture or a document legitimately writes a key shape, and outbound_data_class
already carries them where text leaves the box.

NET-INCREASE RULE. A write is refused only when it ADDS an occurrence: more
occurrences in the text it puts down than in the text it replaces (Edit and
MultiEdit: that edit's old_string, judged per edit; Write: the file as it stands
on disk, read only when the new content matches). An edit that cleans a leak, or
touches a file that already carries one and leaves the count unchanged, is never
blocked. The gate must not hold hostage the work that removes the address.

ONE EXEMPTION: a gitignored env file (.env, .env.local*). That is where USER_EMAIL
legitimately lives. .env.example and other committable env files are NOT exempt.
Scratch and agents/<agent>/temp/ are NOT exempt either: a closure narrative
authored there is pasted into the goal record, which is the vector this gate exists for.

FAIL-OPEN, LOUDLY (guard-142, guard-3737). A refusal blocks work, so the gate's OWN
failure never blocks: USER_EMAIL unset means the class was NOT checked, and an
internal error is the same. Both return `unavailable` and leave a fail_open
firing row, so an inert gate cannot pass for a clean one. A text with no '@'
cannot carry an address and is allowed with no row and no cost. Every other
verdict leaves one row: block, or noop (the scan ran and found no net-new address).
No row ever carries the address or any of the text. There is no bypass flag: a
tool call has no channel for one, and a value that must exist in full is read from
the environment at run time, never written.

KNOWN LIMITS, stated so a clean verdict is not over-read (the chokepoint map is
g-115-6702): a write made through Bash (heredoc, redirect, sed -i, an inline
script) is not seen; a JSONL store record written through the store scripts
is not seen HERE (owner_pii_store_gate.py is that chokepoint, for the five
authored stores); NotebookEdit is not seen; an address that is spelled out,
URL-encoded or split across fields is not matched; PII other than the owner's
address (a signature block, guard-7602) is not matched.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

import outbound_data_class as odc

GATE_ID = "owner-pii-write-gate"
WRITE_TOOLS = ("Write", "Edit", "MultiEdit")
_CALLER = "path-resolution-hook"
_DISK = object()        # a Write's baseline is the file on disk, not a string in the call


@dataclass
class Verdict:
    decision: str                       # allow | refuse | unavailable
    message: str = ""                   # deny text, ready for the hook (refuse only)
    notes: list = field(default_factory=list)   # why the gate was unavailable


def _basename(file_path):
    return (file_path or "").replace("\\", "/").rsplit("/", 1)[-1]


def _is_env_file(file_path):
    """A gitignored env file: the one place USER_EMAIL legitimately lives."""
    base = _basename(file_path)
    return base == ".env" or base.startswith(".env.local")


def _owner_hits(text, owner):
    """The owner-email findings in `text`; anything that is not a string has none."""
    if not isinstance(text, str) or "@" not in text:
        return []
    return [f for f in odc.scan(text, user_email=owner) if f.cls == odc.CLASS_OWNER_EMAIL]


def _existing_text(file_path):
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""           # a file that is not there carries nothing


def _units(tool_name, tool_input):
    """(label, new_text, old_text) per write unit; old_text _DISK means the file on disk."""
    if tool_name == "Write":
        return [("", tool_input.get("content"), _DISK)]
    if tool_name == "Edit":
        return [("", tool_input.get("new_string"), tool_input.get("old_string"))]
    edits = tool_input.get("edits")
    if not isinstance(edits, list):
        return []
    return [("edit %d of %d" % (i, len(edits)), e.get("new_string"), e.get("old_string"))
            for i, e in enumerate(edits, 1) if isinstance(e, dict)]


def _message(tool_name, file_path, label, line, owner):
    """Built by concatenation, never str.format: a template that meets text with a
    brace in it raises, and a raise here is a silent fail-open (guard-3803)."""
    what = tool_name + (" (" + label + ")" if label else "")
    return (GATE_ID + ": REFUSED by the write-time PII gate (guard-4061, g-306-572) -- this " + what
            + " would ADD the owner's personal address, in full, to " + str(file_path)
            + " (line " + str(line) + " of the text being written). Nothing was written.\n"
            "Write it in shape instead: " + odc.shape_email(owner) + "   (the first character of the local "
            "part and of the domain, then ***, then the final suffix). Code that needs the address reads "
            "USER_EMAIL from the environment; it is never written into a file. The owner's work or role "
            "address and the fleet's own mailboxes are not matched. A write that leaves the number of "
            "occurrences unchanged, or removes one, is never refused here.")


def _telemetry(decision, tool_name, file_path, *, added=0, baseline=0, error=None):
    """One gate-firings row per judgment that scanned text. A gate wrapped in a
    fail-open handler is indistinguishable from an inert one unless the call itself
    leaves a trace (guard-3737). Counts and names only. Best-effort, never raises."""
    try:
        import _gate_log
        _gate_log.log(
            GATE_ID, {"allow": "noop", "refuse": "block", "unavailable": "fail_open"}[decision],
            caller=_CALLER, trigger_matched="owner-email" if decision == "refuse" else None,
            gate_error=error,
            extra={"tool": tool_name, "basename": _basename(file_path), "added": added, "baseline": baseline})
    except Exception:
        pass


def _judge(tool_name, tool_input, file_path, user_email, record):
    if tool_name not in WRITE_TOOLS or not isinstance(tool_input, dict) or _is_env_file(file_path):
        return Verdict("allow")
    units = [u for u in _units(tool_name, tool_input) if isinstance(u[1], str) and "@" in u[1]]
    if not units:
        return Verdict("allow")
    owner = (odc.owner_email() if user_email is None else (user_email or "")).strip()
    if "@" not in owner:
        if record:
            _telemetry("unavailable", tool_name, file_path, error="user_email_unset: owner-email class not checked")
        return Verdict("unavailable", notes=[GATE_ID + ": no USER_EMAIL in the environment or .env.local -- "
                                             "the owner-email class was NOT checked"])
    for label, new, old in units:
        hits = _owner_hits(new, owner)
        if not hits:
            continue
        base = _owner_hits(_existing_text(file_path) if old is _DISK else old, owner)
        if len(hits) > len(base):
            if record:
                _telemetry("refuse", tool_name, file_path, added=len(hits), baseline=len(base))
            return Verdict("refuse", _message(tool_name, file_path, label, hits[0].line, owner))
    if record:
        _telemetry("allow", tool_name, file_path)
    return Verdict("allow")


def check(tool_name, tool_input, file_path, *, user_email=None, record=True):
    """Judge one Write / Edit / MultiEdit call. NEVER raises.

    `refuse` means the hook must deny with verdict.message; `allow` and `unavailable`
    mean proceed. user_email=None resolves the owner's address (environment, then
    .env.local); "" means deliberately none. record=False leaves no firing row."""
    try:
        return _judge(tool_name, tool_input, file_path, user_email, record)
    except Exception as exc:        # the gate's own failure fails OPEN, and says so (guard-142, guard-3737)
        if record:
            _telemetry("unavailable", tool_name, file_path, error=type(exc).__name__)
        return Verdict("unavailable", notes=[GATE_ID + ": unavailable (" + type(exc).__name__ + ")"])
