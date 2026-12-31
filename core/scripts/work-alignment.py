#!/usr/bin/env python3
"""Work alignment check — provides Self-alignment metrics for LLM interpretation.

Reads Self (<agent>/self.md), active aspirations, and goal history to compute
raw metrics. Does NOT make decisions — outputs JSON for the LLM to interpret.

Three core metrics:
  uncovered_priorities: Self priorities not covered by any active aspiration
  hours_since_novel_goal: hours since the last novel completion (a non-recurring goal that
                          reached status completed, or a recurring goal's first achievement)
  recurring_ratio: fraction of ranked goals that are recurring

`check` also counts sprint-scope aspirations (select's ambition check rule) over
both active queues; a failed queue read sets sprint_scope to {"error": ...} with
no count. `coverage` reports the Self priorities the active work of both queues
does and does not match, for strategic-scan S3b, and exits 2 with {"error": ...},
never a list, when self.md or a queue read is unreadable. Both read the queues
through aspirations-read.sh --active-compact.

`check --reset-alignment --program` folds select's Self-Alignment calls into one
(LLM-reduction item 443). --reset-alignment first runs loop-state-bump-counters.py
--reset-alignment, the counter's single writer (this script never writes the
counter), and adds reset_alignment {rc, applied, stderr}: that writer exits 0 on
every failure, so applied is true only on its own "reset-alignment applied" line.
--program then adds program, the text world-cat.sh program.md prints, or
program_error "<rc>: <stderr>", never empty text. Both land in the error JSON too,
and neither changes check's exit code. Without them the output is unchanged.
"""

import argparse
import json
import re
import subprocess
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
from _goal_fields import with_text_fields
from _ranking_summary import recurring_counts
from _runtime_bash import bash_cmd

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIR = Path(__file__).resolve().parent
QUEUE_READS = (
    ("world", "aspirations-read.sh"),
    ("agent", "agent-aspirations-read.sh"),
)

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
        # One stored non-text or null value must not stop the check ( class).
        asp = with_text_fields(asp, "work-alignment")
        asp_text = " ".join([
            asp.get("title") or "",
            asp.get("description") or "",
        ]).lower()
        # Also check goal titles
        for goal in asp.get("goals", []):
            asp_text += " " + (with_text_fields(goal, "work-alignment").get("title") or "").lower()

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


def recurring_ratio_of(ranked_goals_json, aspirations, counts=None):
    """Fraction of the ranked goals that are recurring, or None when it cannot be computed.

    ``--ranked-goals`` is goal-selector's ranked array (entries carry ``goal_id`` +
    ``recurring``), or that whole selector document. A Body that has lost the selector
    output to compaction passes the ids it remembers instead -- ``'["g-006-21"]'``
    (coach reducer, 2026-08-30) -- and ``str.get`` raised an AttributeError the except
    clause below did not name, so the check died with a traceback instead of degrading.
    Ids resolve against the active aspirations; an element that is neither a goal object
    nor a known id is left out of the ratio, and nothing here raises.

    ``--recurring R/M`` (``counts``) is the whole ranking's own count and outranks the list, which
    may be only the first rows of it (pace_forecast.py walk --top).
    """
    if counts and counts[1]:
        return round(counts[0] / counts[1], 2)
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


class ReadError(Exception):
    pass


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def read_active_queues(run):
    """[(source, asp), ...] for both active queues, read through the compact reader.

    Raises ReadError on a reader that fails or prints anything but a JSON list, so a
    blind read never becomes an empty queue.
    """
    out = []
    for source, script in QUEUE_READS:
        try:
            rc, so, se = run(bash_cmd("core/scripts/" + script, "--active-compact"))
        except Exception as e:  # noqa: BLE001 - reported, never swallowed
            raise ReadError("%s queue read could not run: %s" % (source, e))
        if rc != 0:
            raise ReadError("%s queue read rc=%s: %s" % (source, rc, (se or so or "").strip()[:200]))
        try:
            data = json.loads(so or "")
        except ValueError:
            raise ReadError("%s queue read: output is not JSON" % source)
        if not isinstance(data, list):
            raise ReadError("%s queue read: expected a list, got %s" % (source, type(data).__name__))
        out.extend((source, a) for a in data if isinstance(a, dict))
    return out


def sprint_scope(queued):
    """Select's ambition-check rule: scope == "sprint", or scope null and <= 4 goals."""
    ids = []
    for source, asp in queued:
        scope = asp.get("scope")
        if scope == "sprint" or (scope is None and len(asp.get("goals") or []) <= 4):
            ids.append("%s:%s" % (source, asp.get("id")))
    return {"count": len(ids), "ids": ids}


# Goals that are no active work: finished, or parked by intake.
NOT_ACTIVE = frozenset(("completed", "skipped", "expired", "superseded", "decomposed", "candidate"))
# Words that say nothing about a priority's subject.
COMMON_WORDS = frozenset(
    "the and for with from into that this across every all our not are its any one own what how "
    "why who when over per has have can will must each".split())


def text_words(text):
    return set(re.findall(r"\w+", str(text or "").lower()))


def priority_words(priority):
    """The words a match needs half of: 3+ letters, common ones left out unless nothing else is left."""
    words = [w for w in re.findall(r"\w+", priority.lower()) if len(w) >= 3]
    return [w for w in words if w not in COMMON_WORDS] or words


def coverage_texts(asp):
    """The word sets a priority is matched against ONE AT A TIME: title, motivation, and each open
    goal's title and category (the compact has no description). Joined into one text, a catch-all
    aspiration with hundreds of goals holds half the words of any priority, invented ones included."""
    goals = [g for g in asp.get("goals") or []
             if isinstance(g, dict) and g.get("status") not in NOT_ACTIVE]
    texts = [asp.get("title"), asp.get("motivation")]
    texts += [g.get(k) for g in goals for k in ("title", "category")]
    return [text_words(t) for t in texts if t]


def text_covers(words, texts):
    return bool(words) and any(sum(w in t for w in words) * 2 >= len(words) for t in texts)


def read_self_strict():
    """self.md body, or ReadError: missing, unreadable, empty, or no priority shape."""
    if SELF_PATH is None:
        raise ReadError("no agent bound: <agent>/self.md has no path")
    try:
        text = SELF_PATH.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ReadError("self.md unreadable at %s: %s" % (SELF_PATH, e))
    if text.startswith("---"):
        end = text.find("---", 3)
        if end != -1:
            text = text[end + 3:]
    if not text.strip():
        raise ReadError("self.md is empty at %s" % SELF_PATH)
    priorities = extract_priorities(text.strip())
    if not priorities:
        raise ReadError("self.md has no numbered bold items or ## headers to read priorities from")
    return priorities


def _fail(msg):
    print(json.dumps({"error": msg}, indent=2, ensure_ascii=False))
    sys.exit(2)


def cmd_coverage(args, run=default_run):
    """S3b's hint: which Self priorities share half their words with one text of the active work."""
    try:
        priorities = read_self_strict()
        queued = read_active_queues(run)
    except ReadError as e:
        _fail(str(e))
    views = [(source, asp.get("id"), coverage_texts(asp)) for source, asp in queued]
    covered_by = {}
    uncovered = []
    for p in priorities:
        words = priority_words(p)
        hit = next(("%s:%s" % (src, aid) for src, aid, texts in views if text_covers(words, texts)), None)
        if hit:
            covered_by[p] = hit
        else:
            uncovered.append(p)
    print(json.dumps({
        "self_priorities": priorities,
        "covered_by": covered_by,
        "uncovered_priorities": uncovered,
        "uncovered_count": len(uncovered),
        "active_aspiration_count": len(queued),
        "active_titles": {"%s:%s" % (src, asp.get("id")): asp.get("title") for src, asp in queued},
    }, indent=2, ensure_ascii=False))


def reset_alignment(run):
    """Zero the alignment counter through its single writer, which exits 0 on every failure."""
    try:
        rc, _so, se = run([sys.executable, str(SCRIPT_DIR / "loop-state-bump-counters.py"),
                           "--reset-alignment"])
    except Exception as e:  # noqa: BLE001 - reported, never swallowed
        return {"rc": None, "applied": False, "stderr": "could not run: %s" % e}
    se = (se or "").strip()
    return {"rc": rc, "applied": rc == 0 and "reset-alignment applied" in se, "stderr": se[-500:]}


def read_program(run):
    """{"program": text} or {"program_error": "<rc>: <why>"}; an unread program is never ""."""
    try:
        rc, so, se = run(bash_cmd("core/scripts/world-cat.sh", "program.md"))
    except Exception as e:  # noqa: BLE001 - reported, never swallowed
        return {"program_error": "None: could not run: %s" % e}
    if rc != 0:
        return {"program_error": "%s: %s" % (rc, (se or so or "").strip()[:500])}
    if not (so or "").strip():
        return {"program_error": "0: world-cat.sh program.md printed nothing"}
    return {"program": so}


def cmd_check(args, run=default_run):
    """Run alignment check and output JSON metrics, with the reset and program first and last."""
    extras = {}
    if getattr(args, "reset_alignment", False):
        extras["reset_alignment"] = reset_alignment(run)
    try:
        result, rc = check_result(args, run)
    except Exception as e:
        if not (extras or getattr(args, "program", False)):
            raise
        result, rc = {"error": "check failed: %s: %s" % (type(e).__name__, e)}, 1
    if getattr(args, "program", False):
        extras.update(read_program(run))
    result.update(extras)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if rc:
        sys.exit(rc)


def check_result(args, run):
    """(the check's JSON object, its exit code)."""
    # Read Self
    self_text = read_self()
    if not self_text:
        return {"error": "Self not found at <agent>/self.md"}, 1

    # Extract priorities from Self
    self_priorities = extract_priorities(self_text)

    # Read active aspirations
    all_aspirations = read_jsonl(ASP_PATH)
    active = [a for a in all_aspirations if a.get("status") == "active"]
    try:
        sprint = sprint_scope(read_active_queues(run))
    except ReadError as e:
        sprint = {"error": str(e)}  # no count: the other fields and the exit code stand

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

    # Compute recurring ratio from the ranking (--recurring or --ranked-goals, if provided)
    recurring_ratio = recurring_ratio_of(args.ranked_goals, active, args.recurring)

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
        "sprint_scope": sprint,
    }
    return result, 0


def main():
    parser = argparse.ArgumentParser(description="Work alignment check — Self-grounded metrics")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_check = subparsers.add_parser("check", help="Run alignment check")
    p_check.add_argument("--ranked-goals", type=str, default=None,
                         help="JSON from goal-selector: its ranked array, the whole document, or a list of goal ids")
    p_check.add_argument("--recurring", type=recurring_counts, default=None, metavar="R/M",
                         help="recurring and total goals of the whole ranking; outranks --ranked-goals")
    p_check.add_argument("--reset-alignment", action="store_true",
                         help="first run loop-state-bump-counters.py --reset-alignment; adds reset_alignment")
    p_check.add_argument("--program", action="store_true",
                         help="last read world-cat.sh program.md; adds program or program_error")

    subparsers.add_parser("coverage", help="Self priorities matched and unmatched by active work (S3b)")

    args = parser.parse_args()

    if args.command == "check":
        cmd_check(args)
    elif args.command == "coverage":
        cmd_coverage(args)


if __name__ == "__main__":
    main()
