#!/usr/bin/env python3
"""Skill Discovery Audit in one call (aspirations-evolve Step 9.5.5).

    bash core/scripts/skill-discovery-plan.sh            # print the plan
    bash core/scripts/skill-discovery-plan.sh --file     # file the goals too
    bash core/scripts/skill-discovery-plan.sh --flagged-json F --strategy F --goals-json F

aspirations-evolve's Skill Discovery Audit had the model run
`skill-discovery.sh flagged --action-required-only`, read
meta/skill-discovery-strategy.yaml, and then, per flagged skill, run two
aspirations-query.sh dedup probes, apply the utility-type downgrade, map the
status to a title, look up the priority, assemble a nine-line description and a
goal JSON, pipe it to aspirations-add-goal.sh and log an evolution event. Every
step was fixed by the skill text; this script does them.

Per flagged skill (the `skill` key, never `name`: g-115-1403):

* skip when a goal whose title OR description contains the skill name has
  status pending, in-progress, blocked or candidate. Probe the name alone, on
  both fields (rb-8741, rb-5532): one follow-up at a time, and a resolved goal
  does not block re-filing.
* advisory when the skill's type is `utility` and the strategy's
  type_triage.utility.downgrade_action_required is true: wrapper skills run
  through direct Bash calls the invocation sources cannot see, so zero counts
  are weak evidence (g-115-2289). Nothing is filed.
* file otherwise, for status silently_undertriggering (Investigate),
  cold_after_use (Idea) or declining (Idea), with priority from
  strategy.goals.priority and target aspiration strategy.goals.target_aspiration.
  Any other status is ignored.

--file sends each goal as stdin JSON to `aspirations-add-goal.sh --source
<store> <target>` (there is no --title flag; <store> is whichever of world or
agent holds the target, _escalation_target.source_flag) and logs a discovery-audit-fire event via
evolution-log-append.sh. It stops at the first failure.

Exit codes: 0 = plan printed (and filed, with --file). 2 = the flagged list,
the strategy or a dedup probe could not be read, or a filing failed (stderr
names what was already filed).
"""
from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _paths import AGENT_DIR, META_DIR, PROJECT_ROOT, WORLD_DIR  # type: ignore  # noqa: E402
from _runtime_bash import BASH  # type: ignore  # noqa: E402  # guard-580

ACTIVE = ("pending", "in-progress", "blocked", "candidate")
STRATEGY_NAME = "skill-discovery-strategy.yaml"


class ReadError(Exception):
    pass


def _run_wrapper(name, *argv, stdin=None):
    script = Path(PROJECT_ROOT) / "core" / "scripts" / name
    try:
        cp = subprocess.run([BASH, script.as_posix(), *argv], capture_output=True, input=stdin,
                            text=True, encoding="utf-8", timeout=300, cwd=str(PROJECT_ROOT))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadError(f"{name}: {type(exc).__name__}") from None
    if cp.returncode != 0:
        raise ReadError(f"{name} rc={cp.returncode}: {cp.stderr.strip()[:160]}")
    return cp.stdout


def _json(text, what):
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ReadError(f"{what}: not JSON ({exc})") from None


def _read_file(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ReadError(f"{path}: {type(exc).__name__}") from None


def load_flagged(path):
    text = _read_file(path) if path else _run_wrapper("skill-discovery.sh", "flagged", "--action-required-only")
    data = _json(text, "skill-discovery flagged")
    if not isinstance(data, dict) or not isinstance(data.get("skills"), list):
        raise ReadError("skill-discovery flagged: no skills list")
    return data


def load_strategy(path):
    import yaml  # type: ignore
    target = Path(path) if path else (Path(META_DIR) / STRATEGY_NAME if META_DIR else None)
    if target is None:
        raise ReadError("META_DIR unresolved")
    try:
        data = yaml.safe_load(_read_file(target)) or {}
    except yaml.YAMLError as exc:
        raise ReadError(f"{target}: {type(exc).__name__}") from None
    goals = data.get("goals") if isinstance(data, dict) else None
    if not isinstance(goals, dict) or not goals.get("target_aspiration") or not isinstance(goals.get("priority"), dict):
        raise ReadError(f"{target}: goals.target_aspiration / goals.priority missing")
    return data


def active_followups(skill, goals_rows=None):
    """Ids of active goals whose title or description names the skill."""
    if goals_rows is None:
        rows = []
        for flag in ("--title-contains", "--description-contains"):
            got = _json(_run_wrapper("aspirations-query.sh", flag, skill), "aspirations-query")
            if not isinstance(got, list):
                raise ReadError("aspirations-query: not a list")
            rows += got
    else:
        rows = [r for r in goals_rows if skill in str(r.get("title") or "")
                or skill in str(r.get("description") or "")]
    seen = []
    for r in rows:
        if not isinstance(r, dict) or r.get("status") not in ACTIVE:
            continue
        gid = r.get("goal_id") or r.get("id")
        if gid not in seen:
            seen.append(gid)
    return seen


def title_for(rec):
    name, status = rec.get("skill"), rec.get("status")
    if status == "silently_undertriggering":
        return f"Investigate: forged skill {name} silent for {rec.get('days_since_forge')}d (0 invocations logged)"
    if status == "cold_after_use":
        return f"Idea: review forged skill {name} — last invoked {rec.get('days_since_last_invocation')}d ago"
    if status == "declining":
        ratio = (rec.get("decline_signal") or {}).get("ratio") or 0
        return f"Idea: investigate declining usage of {name} (rate {round(ratio * 100)}% of prior window)"
    return None


def description_for(rec):
    return (
        f"Forged skill: {rec.get('skill')}\n"
        f"Forged: {rec.get('forged_date')} ({rec.get('days_since_forge')} days ago)\n"
        f"Total invocations: {rec.get('total_invocations')} (sources: "
        f"{json.dumps(rec.get('invocation_sources'), ensure_ascii=False)})\n"
        f"Confidence: {rec.get('confidence')}\n"
        f"Last invocation: {rec.get('last_invocation_date') or 'never'}\n"
        f"Invocations/week: {rec.get('invocations_per_week')}\n"
        "\n"
        "Triage:\n"
        f"{rec.get('triage_hints') or ''}\n"
        "Source: aspirations-evolve Step 9.5.5 (Skill Discovery Audit)\n"
        "Strategy: meta/skill-discovery-strategy.yaml\n"
    )


def build_plan(flagged, strategy, goals_rows=None):
    goals = strategy["goals"]
    downgrade = bool(((strategy.get("type_triage") or {}).get("utility") or {}).get("downgrade_action_required"))
    plan = []
    for rec in flagged["skills"]:
        if not isinstance(rec, dict) or not rec.get("skill"):
            continue
        name, status = rec["skill"], rec.get("status")
        entry = {"skill": name, "status": status}
        title = title_for(rec)
        if title is None:
            plan.append(dict(entry, action="ignore", reason=f"status {status} files nothing"))
            continue
        existing = active_followups(name, goals_rows)
        if existing:
            plan.append(dict(entry, action="skip", existing_goals=existing))
            continue
        if rec.get("type") == "utility" and downgrade:
            plan.append(dict(entry, action="advisory",
                             reason="type=utility: wrapper-mediated blind spot (g-115-2289), no goal on measurement absence"))
            continue
        plan.append(dict(entry, action="file", target_aspiration=goals["target_aspiration"], goal={
            "title": title,
            "description": description_for(rec),
            "priority": goals["priority"].get(status, "MEDIUM"),
            "category": "framework-meta",
            "participants": ["agent"],
            "origin_signal": f"skill-discovery-audit:{name}:{status}",
        }))
    return plan


def _source_for(asp_id):
    """'world' or 'agent', whichever store holds the target (never a pinned 'world')."""
    try:
        from _escalation_target import source_flag  # type: ignore
    except Exception:  # noqa: BLE001 -- fail open to the store the skill always used
        return "world"
    return source_flag(asp_id, WORLD_DIR, AGENT_DIR)


def file_plan(plan, today):
    filed = []
    for e in plan:
        if e["action"] != "file":
            continue
        try:
            _run_wrapper("aspirations-add-goal.sh", "--source", _source_for(e["target_aspiration"]),
                         e["target_aspiration"], stdin=json.dumps(e["goal"], ensure_ascii=False))
        except ReadError as exc:
            raise ReadError(f"filing {e['skill']} failed after {len(filed)} filed {filed}: {exc}") from None
        filed.append(e["skill"])
        evt = {"date": today, "event": "discovery-audit-fire",
               "details": f"discovery audit filed goal for {e['skill']} (status: {e['status']})",
               "trigger_reason": "evolve-discovery-audit"}
        try:
            _run_wrapper("evolution-log-append.sh", stdin=json.dumps(evt, ensure_ascii=False))
        except ReadError as exc:
            raise ReadError(f"evolution log for {e['skill']} failed (goal filed; {filed}): {exc}") from None
    return filed


def render(plan, filed):
    if not plan:
        return "No flagged skills need action."
    lines = []
    for e in plan:
        head = f"{e['action'].upper()} {e['skill']} ({e['status']})"
        if e["action"] == "skip":
            lines.append(f"{head}: active follow-up {', '.join(map(str, e['existing_goals']))}")
        elif e["action"] in ("advisory", "ignore"):
            lines.append(f"{head}: {e['reason']}")
        else:
            g = e["goal"]
            lines.append(f"{head}: {g['priority']} into {e['target_aspiration']}")
            lines.append(f"  title: {g['title']}")
    if filed is not None:
        lines.append(f"filed: {len(filed)} goal(s)")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Plan (and optionally file) the Skill Discovery Audit goals.")
    ap.add_argument("--flagged-json", help="skill-discovery flagged JSON (default: run it)")
    ap.add_argument("--strategy", help=f"strategy YAML (default: meta/{STRATEGY_NAME})")
    ap.add_argument("--goals-json", help="goal rows for dedup, with title/description/status (default: aspirations-query.sh)")
    ap.add_argument("--file", action="store_true", help="file the goals and log discovery-audit-fire events")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    try:
        flagged = load_flagged(args.flagged_json)
        strategy = load_strategy(args.strategy)
        rows = _json(_read_file(args.goals_json), "goals-json") if args.goals_json else None
        plan = build_plan(flagged, strategy, rows)
    except ReadError as exc:
        print(f"[skill-discovery-plan] cannot read: {exc}", file=sys.stderr)
        return 2
    filed = None
    if args.file:
        try:
            filed = file_plan(plan, datetime.date.today().isoformat())
        except ReadError as exc:
            print(f"[skill-discovery-plan] {exc}", file=sys.stderr)
            return 2
    if args.json:
        print(json.dumps({"plan": plan, "filed": filed}, indent=2, ensure_ascii=False))
    else:
        print(render(plan, filed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
