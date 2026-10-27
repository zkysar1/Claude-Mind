#!/usr/bin/env python3
"""Work alignment check — provides Self-alignment metrics for LLM interpretation.

Reads Self (<agent>/self.md), active aspirations, and goal history to compute
raw metrics. Does NOT make decisions — outputs JSON for the LLM to interpret.

Three core metrics:
  uncovered_priorities: Self priorities not covered by any active aspiration
  hours_since_novel_goal: hours since the last novel completion (a non-recurring goal that
                          reached status completed, or a recurring goal's first achievement)
  recurring_ratio: fraction of ranked goals that are recurring
"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from _paths import WORLD_DIR, AGENT_DIR, CONFIG_DIR

# Per-agent identity
SELF_PATH = AGENT_DIR / "self.md" if AGENT_DIR else None

# Collective domain stores (world/)
ASP_PATH = WORLD_DIR / "aspirations.jsonl"
ASP_ARCHIVE_PATH = WORLD_DIR / "aspirations-archive.jsonl"
CONFIG_PATH = CONFIG_DIR / "aspirations.yaml"


def read_jsonl(path):
    """Read a JSONL file and return a list of dicts."""
    p = Path(path)
    if not p.exists():
        return []
    items = []
    with open(p, "r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped:
                try:
                    items.append(json.loads(stripped))
                except json.JSONDecodeError:
                    continue
    return items


def read_self():
    """Read <agent>/self.md and extract body content after YAML front matter."""
    if not SELF_PATH.exists():
        return ""
    text = SELF_PATH.read_text(encoding="utf-8")
    # Strip YAML front matter
    if text.startswith("---"):
        end = text.find("---", 3)
        if end != -1:
            text = text[end + 3:].strip()
    return text


def extract_priorities(self_text):
    """Extract priority themes from Self text.

    Looks for numbered lists, section headers, and emphasized phrases
    to identify what Self considers important. Returns a list of
    short priority strings.
    """
    priorities = []

    # Extract numbered items (e.g., "1. **Log analysis across every layer**")
    numbered = re.findall(r'^\d+\.\s+\*\*([^*]+)\*\*', self_text, re.MULTILINE)
    priorities.extend([p.strip() for p in numbered])

    # Extract ## headers as priority themes
    headers = re.findall(r'^##\s+(.+)$', self_text, re.MULTILINE)
    priorities.extend([h.strip() for h in headers])

    # Deduplicate while preserving order
    seen = set()
    unique = []
    for p in priorities:
        lower = p.lower()
        if lower not in seen:
            seen.add(lower)
            unique.append(p)

    return unique


def match_priority(priority, aspirations):
    """Check if a priority is covered by any active aspiration.

    Uses case-insensitive substring matching on aspiration titles,
    descriptions, and goal titles. Returns True if covered.
    """
    priority_lower = priority.lower()
    # Extract key terms (3+ char words)
    terms = [w for w in re.findall(r'\w+', priority_lower) if len(w) >= 3]

    for asp in aspirations:
        asp_text = " ".join([
            asp.get("title", ""),
            asp.get("description", ""),
        ]).lower()
        # Also check goal titles
        for goal in asp.get("goals", []):
            asp_text += " " + goal.get("title", "").lower()

        # Match if at least half of the key terms appear
        if terms:
            matched = sum(1 for t in terms if t in asp_text)
            if matched >= len(terms) * 0.5:
                return True

    return False


def compute_hours_since_novel(aspirations, archive):
    """Find hours since the last novel goal completion.

    A 'novel' completion is a non-recurring goal that reached status 'completed'
    (timed by `completed_at`, the stamp the close writers emit), or the first
    achievement of a recurring goal. achievedCount is not consulted for
    non-recurring goals: the live close writers leave it unset on nearly all.
    """
    latest_novel = None

    for asp in aspirations + archive:
        for goal in asp.get("goals", []):
            achieved = goal.get("achievedCount", 0)
            if goal.get("status") == "completed" and not goal.get("recurring", False):
                # Non-recurring completed goal — always novel. Status gates it because a
                # skipped or expired goal is stamped completed_at too and is not new work.
                completed_at = goal.get("completed_at")
                if completed_at:
                    try:
                        dt = datetime.fromisoformat(completed_at.replace("Z", "+00:00"))
                        dt = dt.replace(tzinfo=None)
                        if latest_novel is None or dt > latest_novel:
                            latest_novel = dt
                    except (ValueError, AttributeError):
                        continue
            elif achieved >= 1 and goal.get("recurring", False):
                # Recurring goal — use firstAchievedAt for the novelty timestamp.
                # achievedCount may be >1 now, but the FIRST achievement was the novel event.
                first_at = goal.get("firstAchievedAt") or (goal.get("lastAchievedAt") if achieved == 1 else None)
                if first_at:
                    try:
                        dt = datetime.fromisoformat(first_at.replace("Z", "+00:00"))
                        dt = dt.replace(tzinfo=None)
                        if latest_novel is None or dt > latest_novel:
                            latest_novel = dt
                    except (ValueError, AttributeError):
                        continue

    if latest_novel is None:
        return None  # No novel completions found

    now = datetime.now()
    delta = now - latest_novel
    return round(delta.total_seconds() / 3600, 1)


def compute_category_distribution(aspirations):
    """Count goals per category across active aspirations."""
    dist = {}
    for asp in aspirations:
        for goal in asp.get("goals", []):
            if goal.get("status") in ("completed", "skipped", "expired"):
                continue
            cat = goal.get("category", "uncategorized") or "uncategorized"
            dist[cat] = dist.get(cat, 0) + 1
    return dist


def recurring_ratio_of(ranked_goals_json, aspirations):
    """Fraction of the ranked goals that are recurring, or None when it cannot be computed.

    ``--ranked-goals`` is goal-selector's ranked array (entries carry ``goal_id`` +
    ``recurring``), or that whole selector document. A Body that has lost the selector
    output to compaction passes the ids it remembers instead -- ``'["g-006-21"]'``
    (coach reducer, 2026-08-30) -- and ``str.get`` raised an AttributeError the except
    clause below did not name, so the check died with a traceback instead of degrading.
    Ids resolve against the active aspirations; an element that is neither a goal object
    nor a known id is left out of the ratio, and nothing here raises.
    """
    if not ranked_goals_json:
        return None
    try:
        ranked = json.loads(ranked_goals_json)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(ranked, dict):
        ranked = ranked.get("ranked_goals")
    if not isinstance(ranked, list):
        return None
    by_id = {}
    for asp in aspirations:
        for goal in asp.get("goals", []) or []:
            if isinstance(goal, dict) and goal.get("id"):
                by_id[goal["id"]] = goal
    goals = []
    for entry in ranked:
        if isinstance(entry, dict):
            goals.append(entry)
        elif isinstance(entry, str) and entry in by_id:
            goals.append(by_id[entry])
    if not goals:
        return None
    return round(sum(1 for g in goals if g.get("recurring", False)) / len(goals), 2)


def cmd_check(args):
    """Run alignment check and output JSON metrics."""
    # Read Self
    self_text = read_self()
    if not self_text:
        print(json.dumps({"error": "Self not found at <agent>/self.md"}, indent=2))
        sys.exit(1)

    # Extract priorities from Self
    self_priorities = extract_priorities(self_text)

    # Read active aspirations
    all_aspirations = read_jsonl(ASP_PATH)
    active = [a for a in all_aspirations if a.get("status") == "active"]

    # Read archive for novelty history. The eager pull never re-pulls an
    # archive, so refresh it first ().
    from _fresh_read import refresh_for_read
    refresh_for_read(ASP_ARCHIVE_PATH, label="work-alignment")
    archive = read_jsonl(ASP_ARCHIVE_PATH)

    # Determine covered vs uncovered priorities
    covered = []
    uncovered = []
    for p in self_priorities:
        if match_priority(p, active):
            covered.append(p)
        else:
            uncovered.append(p)

    # Compute hours since novel goal
    hours_since_novel = compute_hours_since_novel(active, archive)

    # Compute recurring ratio from ranked goals (if provided via --ranked-goals)
    recurring_ratio = recurring_ratio_of(args.ranked_goals, active)

    # Category distribution
    category_dist = compute_category_distribution(active)

    # Read config thresholds (reference points for LLM)
    thresholds = {}
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
        planning = config.get("planning", {})
        thresholds = {
            "novelty_drought_hours": planning.get("novelty_drought_hours", 48),
            "maintenance_threshold": planning.get("maintenance_threshold", 0.70),
            "check_interval_goals": planning.get("check_interval_goals", 3),
        }

    result = {
        "self_priorities": self_priorities,
        "covered_priorities": covered,
        "uncovered_priorities": uncovered,
        "hours_since_novel_goal": hours_since_novel,
        "recurring_ratio": recurring_ratio,
        "active_aspiration_count": len(active),
        "goal_category_distribution": category_dist,
        "config_thresholds": thresholds,
    }

    print(json.dumps(result, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description="Work alignment check — Self-grounded metrics")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_check = subparsers.add_parser("check", help="Run alignment check")
    p_check.add_argument("--ranked-goals", type=str, default=None,
                         help="JSON from goal-selector: its ranked array, the whole document, or a list of goal ids")

    args = parser.parse_args()

    if args.command == "check":
        cmd_check(args)


if __name__ == "__main__":
    main()
