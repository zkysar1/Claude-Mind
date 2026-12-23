#!/usr/bin/env python3
"""Merge candidates for aspirations-evolve's merge check, grouped once.

aspirations-evolve Step 2 (Evolve-first, "Merge check") had the model list the
active aspirations, keep the sprint-scope ones (or scope-less ones with 4 or
fewer goals), group them by category and treat each group of 2 or more as a
candidate to merge into one project-scope aspiration, retiring the small ones.
The filter and the grouping are bookkeeping. This script does them and prints
each candidate group, so the model spends its judgment on whether the group
should merge and what the merged aspiration says.

Two holes the prose left open are closed here, and both are printed, never
silent:
  * A record with no category grouped under "None" and so with every other
    record that has none. The seeded aspirations (the world's Explore and
    Learn, Operating Rhythm, Memory Hygiene and Triage Inbox) carry no scope,
    no category and 4 or fewer goals, so read literally the check offered to
    merge them and retire the originals. An aspiration's category is its own
    `category` field; when that is missing and every categorised goal under it
    shares one category, that one is used (printed as from goals). Anything
    else is listed as uncategorised and joins no group.
  * Retiring an aspiration retires its goals' cadence with it. An aspiration
    that holds a recurring goal, or is tagged `bootstrap`, is listed as held
    with the reason and joins no group.

Reads `aspirations-read.sh --source world --active`, then `--source agent
--active` (both daemon-only; `--active` returns status "active" records).

Output (`--json`, else readable text):
  status         "ok", or "unreadable" (a read failed or did not return a JSON
                 list; the reason is in `error`).
  scanned        records read, per source.
  candidates     categories with 2 or more eligible aspirations, largest first
                 (ties by category). Each has the category and its members
                 (id, source, title, scope, category_from, goal_count and the
                 goals' id, title and status).
  held           aspirations kept out of every group, with the reason
                 ("recurring goal" or "bootstrap").
  uncategorised  eligible aspirations with no usable category.
  not_sprint     records skipped because they are project or initiative scope,
                 or scope-less with more than 4 goals.
Exits 0 on "ok", 2 on "unreadable".
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

SOURCES = ("world", "agent")
LEGACY_MAX_GOALS = 4
MIN_CLUSTER = 2


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _read_cmd(source):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/aspirations-read.sh", "--source", source, "--active")


def _text(v):
    return v.strip() if isinstance(v, str) and v.strip() else None


def _goals(asp):
    g = asp.get("goals")
    return [x for x in g if isinstance(x, dict)] if isinstance(g, list) else []


def _category(asp):
    """(category, where): the aspiration's own, else its goals' single shared one."""
    own = _text(asp.get("category"))
    if own:
        return own, "aspiration"
    seen = {_text(g.get("category")) for g in _goals(asp)} - {None}
    if len(seen) == 1:
        return seen.pop(), "goals"
    return None, None


def _is_sprint(asp):
    scope = asp.get("scope")
    if scope == "sprint":
        return True
    return scope is None and len(_goals(asp)) <= LEGACY_MAX_GOALS


def _held(asp):
    if any(g.get("recurring") is True for g in _goals(asp)):
        return "recurring goal"
    tags = asp.get("tags")
    if isinstance(tags, list) and "bootstrap" in tags:
        return "bootstrap"
    return None


def group(by_source):
    groups, held, uncategorised, not_sprint = {}, [], [], 0
    for source, records in by_source.items():
        for a in records:
            if not _is_sprint(a):
                not_sprint += 1
                continue
            ref = {"id": a.get("id"), "source": source, "title": a.get("title")}
            why = _held(a)
            if why:
                held.append(dict(ref, reason=why))
                continue
            cat, where = _category(a)
            if not cat:
                uncategorised.append(ref)
                continue
            goals = _goals(a)
            groups.setdefault(cat, []).append(dict(
                ref, scope=a.get("scope"), category_from=where, goal_count=len(goals),
                goals=[{"id": g.get("id"), "title": g.get("title"), "status": g.get("status")}
                       for g in goals]))
    ranked = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return {
        "status": "ok",
        "scanned": {s: len(r) for s, r in by_source.items()},
        "candidates": [{"category": c, "members": m} for c, m in ranked if len(m) >= MIN_CLUSTER],
        "held": held,
        "uncategorised": uncategorised,
        "not_sprint": not_sprint,
    }


def collect(run=default_run):
    by_source = {}
    for source in SOURCES:
        rc, out, err = run(_read_cmd(source))
        if rc != 0:
            why = (err or out or "").strip().splitlines()
            return {"status": "unreadable",
                    "error": "aspirations-read.sh --source %s rc=%s %s" % (
                        source, rc, why[-1] if why else "")}
        try:
            data = json.loads(out or "")
        except ValueError:
            return {"status": "unreadable",
                    "error": "aspirations-read.sh --source %s output is not JSON" % source}
        if not isinstance(data, list):
            return {"status": "unreadable",
                    "error": "aspirations-read.sh --source %s did not return a list" % source}
        by_source[source] = [a for a in data if isinstance(a, dict)]
    return group(by_source)


def render(r):
    if r["status"] != "ok":
        return "merge-candidates: unreadable (%s)" % r.get("error", "")
    lines = ["merge-candidates: %s active, %d candidate group(s), %d held, %d uncategorised, "
             "%d not sprint-sized" % (
                 ", ".join("%d %s" % (n, s) for s, n in r["scanned"].items()),
                 len(r["candidates"]), len(r["held"]), len(r["uncategorised"]), r["not_sprint"])]
    for c in r["candidates"]:
        lines.append("category %s (%d):" % (c["category"], len(c["members"])))
        for m in c["members"]:
            lines.append("  %s [%s] %s (%d goals)" % (m["id"], m["source"], m["title"], m["goal_count"]))
    for h in r["held"]:
        lines.append("held %s [%s]: %s" % (h["id"], h["source"], h["reason"]))
    return "\n".join(lines)


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = collect(run=run)
    print(json.dumps(r, ensure_ascii=False) if a.json else render(r))
    return 0 if r["status"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
