#!/usr/bin/env python3
"""Decide Step 8.77's user-push verdict in code instead of in prose.

Step 8.77 of the state-update protocol (`core/config/state-update-audit-digest.md`)
decides whether a finished goal is worth pushing to the user. Every part of that
decision is decidable: four skip conditions, three keyword/regex triggers, a
7-day age test and a 3-per-rolling-hour rate cap. Until this script it was
pseudocode that the LLM evaluated by hand on every deep iteration that reached
Step 8.8, which spends model tokens on a regex match and leaves the verdict
unpinned. guard-399: write the baseline for the decidable part.

This script decides WHEN to push. It does not deliver anything. Delivery stays
with the canonical "Notify the user about ..." prose form (forged-skill-
resolution.md), so /notify-user keeps its 30-minute same-subject dedup, its
transport cascade and its `notification_log` append.

It reads nothing itself. `wm-read.sh` is daemon-only, so the caller reads
`suppress_user_push` and `notification_log` and passes them in. That keeps the
script pure: same input, same verdict, on every box.

Input (JSON on stdin):
  outcome_class       "routine" | "deep"
  goal_succeeded      bool
  goal                {"title": str, "category": str|null, "created_at": ISO|null}
  insight_text        str|null
  suppress_user_push  the raw value of that WM slot (null when unset)
  notification_log    the raw value of that WM slot (list of {subject, category, sent_at})
  agent_name          str (read, never hardcoded: g-335-1202)
  now                 optional ISO timestamp, for tests; default is the current UTC time

Output (JSON on stdout):
  skip                null, or one of: routine, not_succeeded, blocker,
                      user_muted, no_trigger
  triggers            every trigger that matched, in evaluation order
  dispatch            the triggers to send now (the first N under the cap)
  suppressed          the triggers dropped by the rate cap (never queued)
  push_slots_remaining  slots left after dispatch

Three choices the prose left open, made here and pinned in the tests:
  - A `created_at` that does not parse is treated like a missing one: the age
    signal is untrustworthy, so Trigger 2 skips. The prose would have raised.
  - A `notification_log` entry whose `sent_at` does not parse counts as recent.
    Step 8.77's default is no push, so an unreadable history spends a slot
    rather than risking a fourth push in the hour.
  - `suppress_user_push` mutes on the string "true" (any case) or a JSON true.
    The slot is written by hand, so both shapes reach this script.

Usage:
  printf '%s' "$INPUT_JSON" | bash core/scripts/user-push-classify.sh
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone

RATE_CAP = 3
RATE_WINDOW = timedelta(hours=1)
LONG_BLOCKER_DAYS = 7

SHIP_TITLE = re.compile(r"^(ship|deploy|release|build|create|add)\b", re.I)
SHIP_INSIGHT = ("shipped", "deployed", "released to", "landed in")
RECOVERY_INSIGHT = (
    "crashed runner recovered",
    "stale_scanner killed",
    "stale scanner killed",
    "reaped",
    "infrastructure recovered",
    "recovery-gate fired",
)


def _parse_iso(value):
    """Return an aware UTC datetime, or None when the value does not parse.

    Naive timestamps are UTC by repo convention (TZ=UTC, CLAUDE.md).
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _is_muted(value):
    if value is True:
        return True
    return isinstance(value, str) and value.strip().lower() == "true"


def classify(payload):
    goal = payload.get("goal") or {}
    title = goal.get("title") or ""
    insight = payload.get("insight_text") or ""
    insight_lower = insight.lower()
    agent = payload.get("agent_name") or ""
    now = _parse_iso(payload.get("now")) or datetime.now(timezone.utc)

    verdict = {"skip": None, "triggers": [], "dispatch": [], "suppressed": [],
               "push_slots_remaining": 0}

    if payload.get("outcome_class") == "routine":
        verdict["skip"] = "routine"
        return verdict
    if not payload.get("goal_succeeded"):
        verdict["skip"] = "not_succeeded"
        return verdict
    if goal.get("category") == "blocker" or title.startswith("Blocker:"):
        verdict["skip"] = "blocker"
        return verdict
    if _is_muted(payload.get("suppress_user_push")):
        verdict["skip"] = "user_muted"
        return verdict

    triggers = verdict["triggers"]

    # Trigger 1: shipped. Deep outcome plus a ship-verb title or ship language.
    if payload.get("outcome_class") == "deep":
        if SHIP_TITLE.match(title) or any(s in insight_lower for s in SHIP_INSIGHT):
            triggers.append({
                "trigger_id": "shipped",
                "category": "info",
                "subject": f"{agent.capitalize()} shipped: {title[:60]}",
                "message": (insight or title)[:400],
            })

    # Trigger 2: resolved-long-blocker. Age comes from created_at only, no fallback.
    if title.startswith("Unblock:"):
        created = _parse_iso(goal.get("created_at"))
        if created is not None:
            age_days = (now - created).days
            if age_days >= LONG_BLOCKER_DAYS:
                trimmed = title[9:65].strip() if len(title) > 9 else title
                triggers.append({
                    "trigger_id": "resolved-long-blocker",
                    "category": "info",
                    "subject": f"Unblocked after {age_days}d: {trimmed}",
                    "message": insight[:400]
                    + f"\n\nBlocker had been open {age_days} days.",
                })

    # Trigger 3: recovered.
    if title.startswith("Recover:") or any(k in insight_lower for k in RECOVERY_INSIGHT):
        triggers.append({
            "trigger_id": "recovered",
            "category": "info",
            "subject": f"Recovered: {title[:60]}",
            "message": (insight or title)[:400],
        })

    if not triggers:
        verdict["skip"] = "no_trigger"
        return verdict

    recent = 0
    for entry in payload.get("notification_log") or []:
        sent = _parse_iso(entry.get("sent_at") if isinstance(entry, dict) else None)
        if sent is None or sent >= now - RATE_WINDOW:
            recent += 1
    slots = max(0, RATE_CAP - recent)

    verdict["dispatch"] = triggers[:slots]
    verdict["suppressed"] = triggers[slots:]
    verdict["push_slots_remaining"] = slots - len(verdict["dispatch"])
    return verdict


def main():
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(json.dumps({"error": f"input is not JSON: {exc}"}), file=sys.stderr)
        return 2
    if not isinstance(payload, dict):
        print(json.dumps({"error": "input must be a JSON object"}), file=sys.stderr)
        return 2
    print(json.dumps(classify(payload), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
