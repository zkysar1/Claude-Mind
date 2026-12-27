#!/usr/bin/env python3
"""env-credential-goals — /boot Phase -0.5 (Environment Check) in one command.

/boot checks, without ever aborting, whether the credentials registered in
.env.example are present in .env.local, and files one user_action goal per
missing key unless an open goal already names it. The skill had the model
branch on the two files' existence, parse `env-read.sh status` and `missing`,
run two goal queries per missing key, and hand-write each goal's JSON with its
command_check. This command does all of it.

  (no flag)        Print the one ENV line and, per missing key, whether an open
                   goal already covers it. Reads only.
  --apply --asp A  Also file the goals still missing under aspiration A (the
                   infrastructure aspiration, or the first active one: that
                   pick stays with the caller).

The dedup reads the LIVE store, open goals only (pending, in-progress, blocked,
candidate: a completed goal means the key went missing again), by title and by
description, never the bounded compact summary (g-115-6720).

In a member's home it reads and files nothing: the placeholders of the exported
.env.example are for a developer, and each one became a goal for the member
(g-374-17956).

Exit 0: boot never aborts on credentials (2 = a wrong --asp, nothing read or filed). A failed query or filing is
reported on its key's line, and that key is not filed.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import body_manners  # noqa: E402
from goal_id_patterns import ASP, XW  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

OPEN_STATUSES = "pending,in-progress,blocked,candidate"


class CallFailed(Exception):
    pass


def _run(script, *args, stdin=None):
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
    except Exception as e:  # noqa: BLE001
        raise CallFailed("%s: %s" % (script, e))
    if proc.returncode != 0:
        raise CallFailed("%s rc=%d: %s" % (script, proc.returncode,
                                           (proc.stderr or proc.stdout).strip()[:200]))
    try:
        return json.loads(proc.stdout) if proc.stdout.strip() else None
    except ValueError as e:
        raise CallFailed("%s printed no JSON: %s" % (script, e))


def goal_body(key):
    return {
        "title": "Add %s to .env.local" % key,
        "description": "Add %s=<value> to .env.local. See .env.example for details." % key,
        "status": "pending",
        "participants": ["user"],
        "skill": None,
        "priority": "MEDIUM",
        "origin_signal": "detector:env-missing-%s" % key.lower().replace("_", "-"),
        "verification": {
            "outcomes": ["env-read.sh has %s returns true" % key],
            "checks": [{"type": "command_check",
                        "command": "bash core/scripts/env-read.sh has %s" % key,
                        "condition": "exit code 0"}],
        },
    }


def covering_goal(key, run):
    """The id of an open goal that names the key, or None. Raises CallFailed."""
    for flag in ("--title-contains", "--description-contains"):
        rows = run("aspirations-query.sh", flag, key, "--goal-status", OPEN_STATUSES) or []
        for r in rows if isinstance(rows, list) else []:
            if isinstance(r, dict):
                return r.get("goal_id") or r.get("id") or "?"
    return None


def _source_for(asp):
    """'world' or 'agent', whichever queue holds the aspiration the caller picked."""
    try:
        from _escalation_target import source_flag
        from _paths import AGENT_DIR, WORLD_DIR
    except Exception:  # noqa: BLE001  fallback: the queue boot always used
        return "world"
    return source_flag(asp, WORLD_DIR, AGENT_DIR)


def _skip_old_env_goals(run, source):
    """Set open goals the env-missing detector filed to skipped ().

    Homes that started before v2.12.148 keep the eight goals PR 696 stops filing.
    This sets them to skipped so they stop blocking. Returns the count skipped.
    Raises CallFailed if the query or an update fails (caller decides what to do).
    """
    skipped = 0
    rows = run("aspirations-query.sh", "--title-contains", "to .env.local",
               "--goal-status", OPEN_STATUSES) or []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        gid = r.get("goal_id") or r.get("id")
        if not gid:
            continue
        # The row's own queue: both queues can hold this id, and `source` is only the picked aspiration's.
        run("aspirations-update-goal.sh", gid, "status", "skipped",
            "--source", r.get("source") or source,
            "--outcome-note", "superseded by g-374-17978: a member's home gets no setup goals for a developer")
        skipped += 1
    return skipped


def check(project_root, run=None, apply=False, asp=None):
    """(env_line, rows) where each row is {key, state, goal?, why?}."""
    run = run or _run
    root = Path(project_root)
    if not (root / ".env.example").exists():
        return "ENV: skipped (no .env.example)", []
    if body_manners.body_present(root):
        #  / PR 696: a member's home files no credential goals — the
        # placeholders of the exported .env.example are for a developer.
        # : the goals the detector filed before v2.12.148 are set to
        # skipped here, once, so they stop blocking the member's home.
        if apply:
            try:
                _skip_old_env_goals(run, _source_for(asp) if asp else "world")
            except CallFailed:
                pass  # boot never aborts on credentials; the next boot retries
        return "ENV: skipped (a member's home)", []
    try:
        status = run("env-read.sh", "status") or []
        missing = run("env-read.sh", "missing") or []
    except CallFailed as e:
        return "ENV: unreadable (%s)" % e, []
    if not (root / ".env.local").exists():
        line = "ENV: No .env.local found — copy .env.example and fill in values"
    elif missing:
        line = "ENV: Missing credentials: %s" % ", ".join(missing)
    else:
        return "ENV: %d credentials configured" % len(status), []
    rows = []
    for key in missing:
        try:
            gid = covering_goal(key, run)
        except CallFailed as e:
            rows.append({"key": key, "state": "unchecked", "why": str(e)})
            continue
        if gid:
            rows.append({"key": key, "state": "covered", "goal": gid})
        elif not apply:
            rows.append({"key": key, "state": "needs a goal"})
        else:
            try:
                out = run("aspirations-add-goal.sh", "--source", _source_for(asp), asp,
                          stdin=json.dumps(goal_body(key)))
                gid = (out or {}).get("id") or (out or {}).get("goal_id") if isinstance(out, dict) else None
                rows.append({"key": key, "state": "filed", "goal": gid or "?"})
            except CallFailed as e:
                rows.append({"key": key, "state": "not filed", "why": str(e)})
    return line, rows


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="env-credential-goals.sh",
        description="Check .env.local against .env.example and list (or with --apply, file) one "
                    "user_action goal per missing key that no open goal covers. Never fails boot.")
    ap.add_argument("--apply", action="store_true", help="file the goals still missing")
    ap.add_argument("--asp", help="the aspiration to file them under (required with --apply)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.apply and not args.asp:
        print("env-credential-goals: --apply needs --asp <aspiration id>", file=sys.stderr)
        return 2
    if args.apply and not re.fullmatch(rf"asp-({ASP}|{XW})", args.asp):
        print("env-credential-goals: a goal can be filed only under an asp-NNN aspiration, not %r. "
              "Nothing was filed. Pass the first active aspiration with such an id." % args.asp,
              file=sys.stderr)
        return 2
    from _paths import PROJECT_ROOT
    line, rows = check(PROJECT_ROOT, apply=args.apply, asp=args.asp)
    if args.json:
        print(json.dumps({"env": line, "keys": rows}, indent=1))
        return 0
    print(line)
    for r in rows:
        extra = r.get("goal") or r.get("why") or ""
        print("  %-28s %s%s" % (r["key"], r["state"], (": " + extra) if extra else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
