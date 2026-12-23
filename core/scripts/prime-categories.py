#!/usr/bin/env python3
"""Pick the knowledge categories /prime loads, with their depths.

/prime Phase 1 had the model build the category list by hand: add the profile
focus as Tier 1, read the aspirations compact and sort goal categories into
tiers (in-progress -> Tier 1 at medium depth, HIGH-priority pending -> Tier 2
at shallow depth, the rest skipped), add active hypothesis categories as
Tier 2, keep each category at its highest tier, and cap the list (IDLE: 3 at
medium; RUNNING: 3 at medium + 2 at shallow). All of that is selection over
stored fields. This script does it and prints the list Phase 3 loads.

Order inside a tier, which the skill never fixed: the focus first, then by how
many goals (and, in Tier 2, active hypotheses) carry the category, most first,
then by name. Categories cut by a cap are listed under `dropped`.

The compact read is the FULL one, `<agent>/session/aspirations-compact.json`,
refreshed first by load-aspirations-compact.sh. The path that script prints is
the bounded SUMMARY, which omits goals to stay under the Read cap, so a tier
built from it could miss an in-progress or HIGH goal. --compact reads another
file instead.

Priming never blocks, so nothing here is fatal: a missing or unreadable
compact, profile or hypothesis read is named under `warnings` and the list is
built from what could be read. Exit 0; 2 only for bad arguments.

Usage: prime-categories.sh --state IDLE|RUNNING [--json]
         [--compact PATH] [--hypotheses PATH] [--focus TEXT]
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

CAPS = {"IDLE": {1: 3, 2: 0}, "RUNNING": {1: 3, 2: 2}}
DEPTH = {1: "medium", 2: "shallow"}


def aspirations_of(data):
    """The compact is a list of aspirations, or a dict holding one."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        value = data.get("aspirations", [])
        return value if isinstance(value, list) else []
    return []


def records_of(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("records", "items"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def _clean(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and value.lower() not in ("uncategorized", "none", "null") else None


def tally(compact, hypotheses):
    """Per-category counts: in-progress goals, HIGH pending goals, active
    hypotheses, and other goals (Tier 3, never loaded)."""
    counts = {}

    def bump(cat, key):
        counts.setdefault(cat, {"in_progress": 0, "high_pending": 0,
                                "hypotheses": 0, "other": 0})[key] += 1

    for asp in aspirations_of(compact):
        if not isinstance(asp, dict):
            continue
        for g in asp.get("goals") or []:
            if not isinstance(g, dict):
                continue
            cat = _clean(g.get("category"))
            if cat is None:
                continue
            status = g.get("status")
            priority = str(g.get("priority") or asp.get("priority") or "").upper()
            if status == "in-progress":
                bump(cat, "in_progress")
            elif status == "pending" and priority == "HIGH":
                bump(cat, "high_pending")
            else:
                bump(cat, "other")
    for rec in records_of(hypotheses):
        if isinstance(rec, dict) and rec.get("stage", "active") == "active":
            cat = _clean(rec.get("category"))
            if cat is not None:
                bump(cat, "hypotheses")
    return counts


def build(state, compact, hypotheses, focus=None):
    counts = tally(compact, hypotheses)
    focus = _clean(focus)
    tier1 = {c: n["in_progress"] for c, n in counts.items() if n["in_progress"]}
    tier2 = {c: n["high_pending"] + n["hypotheses"] for c, n in counts.items()
             if c not in tier1 and (n["high_pending"] or n["hypotheses"])}
    if focus:
        tier2.pop(focus, None)

    def ranked(tier, first=None):
        names = sorted(tier, key=lambda c: (-tier[c], c))
        if first:
            names = [first] + [c for c in names if c != first]
        return names

    caps = CAPS[state]
    categories, dropped = [], []
    for tier, names in ((1, ranked(tier1, focus)), (2, ranked(tier2))):
        for i, name in enumerate(names):
            row = {"name": name, "tier": tier, "depth": DEPTH[tier],
                   "source": ("focus" if name == focus else
                              "in-progress goals" if tier == 1 else
                              "HIGH pending goals / active hypotheses"),
                   "count": counts.get(name, {}).get("in_progress", 0) if tier == 1
                   else tier2.get(name, 0)}
            (categories if i < caps[tier] else dropped).append(row)
    tier3 = sorted(c for c in counts if c not in tier1 and c not in tier2 and c != focus)
    return {"state": state, "caps": {DEPTH[t]: n for t, n in caps.items()},
            "categories": categories, "dropped": dropped, "skipped_tier3": tier3}


def default_compact_path():
    from _paths import AGENT_DIR
    if AGENT_DIR is None:
        return None
    return Path(AGENT_DIR) / "session" / "aspirations-compact.json"


def default_profile_path():
    from _paths import AGENT_DIR
    if AGENT_DIR is None:
        return None
    return Path(AGENT_DIR) / "profile.yaml"


def run_bash(script, *args, timeout=60):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(script, *args), capture_output=True, text=True,
                          timeout=timeout, cwd=str(SCRIPT_DIR.parents[1]), check=False)


def load_json_file(path, label, warnings):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        warnings.append(f"{label} not found: {path}")
    except (OSError, ValueError) as exc:
        warnings.append(f"{label} unreadable: {path}: {exc}")
    return None


def read_focus(warnings):
    path = default_profile_path()
    if path is None or not path.exists():
        return None
    try:
        import yaml
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # a broken profile must not block priming
        warnings.append(f"profile unreadable: {path}: {exc}")
        return None
    return data.get("focus") if isinstance(data, dict) else None


def read_hypotheses(warnings):
    try:
        proc = run_bash("core/scripts/pipeline-read.sh", "--stage", "active")
    except (OSError, subprocess.SubprocessError) as exc:
        warnings.append(f"active hypotheses unread: {exc}")
        return None
    if proc.returncode != 0:
        warnings.append(f"active hypotheses unread: pipeline-read rc={proc.returncode}")
        return None
    try:
        return json.loads(proc.stdout) if proc.stdout.strip() else []
    except ValueError as exc:
        warnings.append(f"active hypotheses unread: not JSON ({len(proc.stdout)} B): {exc}")
        return None


def render_text(result):
    lines = [f"prime categories ({result['state']}): "
             + (", ".join(f"{c['name']} ({c['depth']})" for c in result["categories"])
                or "none")]
    if result["dropped"]:
        lines.append("cut by the caps: " + ", ".join(c["name"] for c in result["dropped"]))
    for w in result.get("warnings", []):
        lines.append(f"WARN: {w}")
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--state", required=True, choices=sorted(CAPS))
    p.add_argument("--json", action="store_true")
    p.add_argument("--compact", help="read this compact instead of the agent's full one")
    p.add_argument("--hypotheses", help="read active hypotheses from this JSON file")
    p.add_argument("--focus", help="use this focus instead of the profile's")
    args = p.parse_args(argv)
    warnings = []

    if args.compact:
        compact = load_json_file(args.compact, "compact", warnings)
    else:
        path = default_compact_path()
        if path is None:
            warnings.append("no agent bound, so no compact to read")
            compact = None
        else:
            try:
                run_bash("core/scripts/load-aspirations-compact.sh")
            except (OSError, subprocess.SubprocessError):
                pass
            compact = load_json_file(path, "compact", warnings)

    if args.hypotheses:
        hypotheses = load_json_file(args.hypotheses, "hypotheses", warnings)
    else:
        hypotheses = read_hypotheses(warnings)

    focus = args.focus if args.focus is not None else read_focus(warnings)
    result = build(args.state, compact, hypotheses, focus)
    result["warnings"] = warnings
    print(json.dumps(result, indent=2) if args.json else render_text(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
