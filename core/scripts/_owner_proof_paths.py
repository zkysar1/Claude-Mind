"""The files that prove an owner's ask, and the one writer each has (P7 review, 2026-12-01).

_owner_cite accepts an owner label when a cite names one of these records, and each proves
something only because a single writer, never one of the agent's own tools, makes it:

  aspirations.jsonl, aspirations-archive.jsonl
      the aspirations scripts; their add path stamps owner_ask_provenance
  agents/<agent>/sessions/<SID>/owner-prompts.jsonl
      the UserPromptSubmit hook, recording the owner's own messages (_owner_prompt)
  <project root>/booking/booking.json, or the file BOOKED_RUN_FILE names
      the launcher that books the run (booked-run.md: "One writer: the launcher")
  everything under INBOUND_SPOOL_ROOT
      the bridge that delivers a member's record into <env>/inbound/, and the inbound drain
      that moves it on to processing/ and processed/ (inbound_drain.py). A record a tool put
      in inbound/ would be drained, and cited, as a member's ask, so the whole root is closed.

path-resolution-hook refuses a Write, Edit or MultiEdit by write_refusal();
bash-store-write-guard refuses a Bash write to the same files. A process that writes
outside the agent's tools is stopped by neither, and goal-schemas.md says so.
"""
from __future__ import annotations

import os
from pathlib import Path

import _owner_prompt

GOAL_STORES = ("aspirations.jsonl", "aspirations-archive.jsonl")
PROMPT_LOG = _owner_prompt.LOG_NAME
#: booked_run.BOOKING_RELPATH and booked_run.BOOKING_ENV; test_owner_proof_paths pins both
BOOKING_RELPATH = "booking/booking.json"
BOOKING_ENV = "BOOKED_RUN_FILE"
#: inbound_drain.SPOOL_ROOT_ENV and the drain's lanes, pinned the same way
SPOOL_ROOT_ENV = "INBOUND_SPOOL_ROOT"
SPOOL_LANES = ("inbound", "processing", "processed", "rejected", "failed", "quarantine")
#: path segments of a scratch or temp copy, where a goal store's or prompt log's name is not the file
_TEMP_SEGMENTS = ("tmp", "temp", "scratch")
_INSTEAD = " To file a goal for an owner's ask, cite the record the ask left, or file it as your own."


def spool_root(project_root=None, env=None):
    """INBOUND_SPOOL_ROOT from the environment, else from <project_root>/.env.local, where the
    provisioner writes it; None when unset."""
    env = os.environ if env is None else env
    root = str(env.get(SPOOL_ROOT_ENV) or "").strip()
    if not root and project_root:
        root = _env_local_value(project_root, SPOOL_ROOT_ENV)
    return Path(root) if root else None


def _env_local_value(project_root, name) -> str:
    """One variable's value in .env.local; no other line is kept."""
    try:
        with open(Path(project_root) / ".env.local", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if s.startswith("export "):
                    s = s[len("export "):].lstrip()
                if s.startswith(name + "="):
                    return s[len(name) + 1:].strip().strip("\"'")
    except (OSError, TypeError, ValueError):
        pass
    return ""


def _norm(p) -> str:
    """A path for comparison: absolute, links resolved, case-folded where the platform folds."""
    return os.path.normcase(os.path.realpath(str(p)))


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _is_temp(p) -> bool:
    return any(s.lower() in _TEMP_SEGMENTS for s in Path(_norm(p)).parts[:-1])


def write_refusal(target, project_root=None, env=None):
    """Why no tool may write `target`, or None."""
    if not target:
        return None
    env = os.environ if env is None else env
    try:
        name = Path(str(target)).name
        here = _norm(target)
    except (TypeError, ValueError, OSError):
        return None
    if name in GOAL_STORES and not _is_temp(target):
        return (f"{name} is a goal store, written only through the aspirations scripts "
                "(aspirations-add-goal.sh, aspirations-update-goal.sh, ...). Their add path "
                "stamps owner_ask_provenance, so a goal written by hand, stamp and all, would "
                "read as filed by the owner (P7)." + _INSTEAD)
    if name == PROMPT_LOG and not _is_temp(target):
        return (f"{name} is written only by the UserPromptSubmit hook, which records the "
                "owner's own messages: a prompt: cite proves an owner's ask only because no "
                "tool writes this file (P7)." + _INSTEAD)
    bookings = [Path(project_root) / BOOKING_RELPATH] if project_root else []
    named = str(env.get(BOOKING_ENV) or "").strip()
    if named:
        bookings.append(Path(named))
    if any(here == _norm(b) for b in bookings):
        return ("The booking file is written only by the launcher that books the run "
                "(core/config/conventions/booked-run.md): a booking: cite proves an owner's ask "
                "only because no tool writes it (P7)." + _INSTEAD)
    spool = spool_root(project_root, env)
    if spool is not None:
        root = _norm(spool)
        # A root that holds the project is a misconfiguration; refusing every write under it
        # would stop the agent's own work, so the barrier stands aside there.
        if _under(here, root) and not (project_root and _under(_norm(project_root), root)):
            return ("The inbound spool is written only by the bridge that delivers a member's "
                    "record and the inbound drain that moves it: an inbound: cite proves a "
                    f"member's ask only because no tool writes under {SPOOL_ROOT_ENV} (P7)."
                    + _INSTEAD)
    return None
