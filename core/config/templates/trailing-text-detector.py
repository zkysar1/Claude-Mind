#!/usr/bin/env python3
"""trailing-text-detector.py — Layer-C observability for the Stop hook.

Seeded into world/scripts/ by init-world.sh from core/config/templates/.

Contract (called from core/scripts/stop-hook.sh):
    Args: --stop-hook
    Input: stdin JSON (Claude Code Stop hook payload, includes transcript_path)
    Output stdout JSON on detection:
        {"marker": <name>, "severity": "high"|"medium"|"low", "evidence": <snippet>}
    On no detection or any error: empty stdout (fail-open).

Markers (per .claude/rules/return-protocol.md "Layered Defense" table):
    insight_block               HIGH    — trailing "✶ Insight" block after final text
    phase_summary               HIGH    — "Phase N complete: ..." narrative after a tool call
    next_step_narration         MEDIUM  — "Next, I'll ..." prose after tool calls
    trailing_prose              LOW     — generic non-trivial prose after final tool call

Only severity=high markers appear in the Stop hook's BLOCK message.
Low/medium markers are still recorded for offline analysis but stay quiet.

Edit this file in world/scripts/ to add domain-specific anti-pattern markers.
"""
from __future__ import annotations

import json
import os
import re
import sys


# Patterns ordered by severity (higher severity = checked first, returned first).
_PATTERNS = (
    # (marker_name, severity, regex_against_tail_2k)
    ("insight_block",       "high",   re.compile(r"✶\s*Insight", re.IGNORECASE)),
    ("phase_summary",       "high",   re.compile(r"\bPhase\s+[0-9.\-]+\s+(complete|done|finished)", re.IGNORECASE)),
    ("next_step_narration", "medium", re.compile(r"\b(Next,?\s+I[' ]?ll|Now\s+I[' ]?ll\s+|I[' ]?ll\s+(now|next))", re.IGNORECASE)),
)


# Tail-read budget for the Stop-hook transcript scan (). The Stop
# hook runs this detector under `timeout --kill-after=1 2`: a scan that exceeds
# 2 s returns EMPTY stdout, which the hook reads as verdict=unknown — no ledger
# admission and no false-positive suppression. Measured 2026-12-10 (,
# audit  follow-up): echo's sid c848c6ed transcript on one fleet box reached
# 4.57 GB; ALL 7 of its BLOCKs (2026-12-09T19:06 .. 2026-12-10T07:17) carry
# verdict=unknown and loop-death-detections.jsonl holds ZERO rows for the sid —
# the stall pipeline was blind on exactly the long-running sessions where
# text-death stalls happen. The last assistant event is at the END of the
# transcript, so the fix is a bounded tail read, not a faster full scan.
# 16 MiB keeps the JSON parse well inside the 2 s hook budget. Override with
# TTD_TAIL_BYTES for tests or tuning.
TAIL_READ_BYTES = int(os.environ.get("TTD_TAIL_BYTES", str(16 * 1024 * 1024)))


def _last_assistant_text(transcript_path: str) -> str:
    """Return the concatenated text-block content of the most recent assistant turn.

    TAIL-BOUNDED (g-378-18030): reads only the last TAIL_READ_BYTES of the file
    (the whole-file readlines() this replaces could not finish inside the Stop
    hook's 2 s timeout on a multi-GB transcript, so the detector returned empty
    stdout and every BLOCK of the stalled session read verdict=unknown). The
    last assistant event lives in the tail; the first (possibly truncated) line
    of the window is skipped.
    """
    try:
        size = os.path.getsize(transcript_path)
        tail_start = max(0, size - TAIL_READ_BYTES)
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as f:
            if tail_start:
                f.seek(tail_start)
                f.readline()  # first line of the window may be truncated — skip
            lines = f.readlines()
    except (OSError, FileNotFoundError):
        return ""

    for line in reversed(lines):
        try:
            evt = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if evt.get("type") != "assistant":
            continue
        msg = evt.get("message") or {}
        content = msg.get("content") or []
        if not isinstance(content, list):
            continue
        return "".join(
            b.get("text", "")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def detect(transcript_path: str) -> dict | None:
    """Return marker dict on detection, None otherwise."""
    text = _last_assistant_text(transcript_path)
    if not text.strip():
        return None

    tail = text[-2000:]

    for marker, severity, pattern in _PATTERNS:
        m = pattern.search(tail)
        if m:
            # Evidence: last ~200 chars of the assistant text (capped).
            evidence = text[-200:].strip()
            return {"marker": marker, "severity": severity, "evidence": evidence}

    # Trailing-prose fallback (LOW). Heuristic: > 80 chars of non-fence prose
    # at the tail. Domain may tighten or replace.
    tail_strip = text[-200:].strip()
    if len(tail_strip) > 80 and "```" not in tail_strip:
        return {"marker": "trailing_prose", "severity": "low", "evidence": tail_strip}

    return None


def main() -> int:
    if "--stop-hook" not in sys.argv[1:]:
        return 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except (json.JSONDecodeError, ValueError):
        return 0
    transcript = payload.get("transcript_path") or ""
    if not transcript:
        return 0
    try:
        result = detect(transcript)
    except Exception:
        # Fail-open on any unexpected error — stop-hook must not break.
        return 0
    if result:
        print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
