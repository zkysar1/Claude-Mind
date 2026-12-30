#!/usr/bin/env python3
"""File an Investigate, Idea or Maintain goal from its text, without hand-built JSON.

The cognitive-primitives digest (core/config/cognitive-primitives-digest.md) and
respond Step 7 gave the model a fixed JSON shape per primitive to copy and fill.
Every field but the text is fixed: status, priority MEDIUM, skill null,
participants [agent], the outcome sentence, blocked_by and the origin_signal
prefix. This builds that record and files it with aspirations-add-goal.sh.

  investigate  title "Investigate: <text>", description "<lead>: <text>" plus
               "Context: <context>", outcome "Root cause understood and documented".
  idea         title "Idea: <text>", description "<lead>: <text>" plus
               "Expected benefit: <context>", outcome "Idea evaluated - ...".
  maintain     title "Maintain: <text>" (what was fixed), status completed with
               started and completed_date now, category framework-maintenance,
               description "Inline framework correction during <trigger>: <context>"
               plus "Fix applied:" and "Lesson encoded:". --commit then runs
               iteration-commit.sh for it, the digest's same-turn commit.

A title is the text, cut at the 80 characters the goal-title standard allows, in the
middle of a word if need be: a whole word dropped at the end, or the names dropped by
gates/goal_title.compose_title, would give two findings about two files one title, and
the duplication gate refuses the second. A label the text already carries is not
written twice. The origin_signal is <kind>:<trigger>-<tag>, the tag a 24-character slug
of the start of the text (aspirations-add-goal.sh --help asks for one), so two goals from
one trigger can share it. With --user it is the bare "user_directive" (respond Step 7).

Dedup (investigate and idea; a completed Maintain is dedup-exempt by design):
--dedup-title and --dedup-description run aspirations-query.sh --title-contains
and --description-contains over the live store. Any match files nothing and
returns the matches for the model to judge.

Prints {"kind", "filed", "goal_id", "status", "title", "origin_signal", "dedup",
"commit"}; what the writer says goes to stderr whole, above all why it parked or refused the goal.
Exit 0 filed, 3 matches found (not filed), 2 a failed call or bad arguments.
The model keeps whether to file, the text, the aspiration and category, the
verdict on matches, and the shared-surface collision check before an inline fix.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TITLE_MAX = 80  # core/config/goal-titles.yaml max_chars; a test holds the two together
TAG_MAX = 24
SHAPES = {
    "investigate": ("Investigate", "Observed during {trigger}", "Context",
                    "Root cause understood and documented"),
    "idea": ("Idea", "Idea from {trigger}", "Expected benefit",
             "Idea evaluated — implemented, formed hypothesis, or retired"),
    "maintain": ("Maintain", None, None,
                 "Framework issue corrected; lesson encoded as guardrail or rule"),
}
USER_LEADS = {"investigate": "Noticed during user response", "idea": "Idea from user response"}


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def _now():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def tag(text):
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return s[:TAG_MAX].rstrip("-") or "x"


def build_goal(kind, text, *, trigger=None, context="", category=None, user=False,
               fix="", lesson="", now=None):
    prefix, lead, ctx_label, outcome = SHAPES[kind]
    text = re.sub(rf"^(?:{prefix}:\s*)+", "", " ".join(str(text).split()), flags=re.IGNORECASE)
    if not text:
        raise ValueError("--text is empty")
    if not user and not trigger:
        raise ValueError("--trigger names the goal or aspiration that prompted this (or pass --user)")
    if kind == "maintain" and user:
        raise ValueError("a Maintain goal cites its trigger; --user is for investigate and idea")
    title = f"{prefix}: {text}"[:TITLE_MAX].rstrip()
    goal = {"title": title, "status": "pending", "priority": "MEDIUM", "skill": None,
            "participants": ["agent"]}
    if kind == "maintain":
        if not (fix and lesson):
            raise ValueError("a Maintain goal needs --fix and --lesson")
        stamp = now or _now()
        goal.update(status="completed", started=stamp, completed_date=stamp,
                    category=category or "framework-maintenance")
        goal["description"] = (f"Inline framework correction during {trigger}: {context or text}"
                               f"\n\nFix applied: {fix}\n\nLesson encoded: {lesson}")
    else:
        if category:
            goal["category"] = category
        head = USER_LEADS[kind] if user else lead.format(trigger=trigger)
        goal["description"] = f"{head}: {text}" + (f"\n\n{ctx_label}: {context}" if context else "")
    goal["verification"] = {"outcomes": [outcome], "checks": []}
    goal["blocked_by"] = []
    goal["origin_signal"] = "user_directive" if user else f"{kind}:{trigger}-{tag(text)}"
    return goal


def dedup(run, title_tokens=None, description_tokens=None):
    queries, matches, seen = [], [], set()
    for flag, needle in (("--title-contains", title_tokens), ("--description-contains", description_tokens)):
        if not needle:
            continue
        queries.append(f"{flag} {needle}")
        rc, out, err = run("aspirations-query.sh", flag, needle)
        try:
            rows = json.loads(out or "") if rc == 0 else None
        except ValueError:
            rows = None
        if not isinstance(rows, list):
            raise RuntimeError("aspirations-query failed, rc=%s: %s" % (rc, (err or out or "").strip()[:160]))
        for r in rows:
            gid = isinstance(r, dict) and (r.get("id") or r.get("goal_id"))
            if gid and gid not in seen:
                seen.add(gid)
                matches.append({"goal_id": gid, "title": r.get("title"), "status": r.get("status")})
    return {"queries": queries, "matches": matches}


def file_primitive(kind, asp, text, *, source=None, run=None, title_tokens=None,
                   description_tokens=None, commit=False, commit_message=None, **fields):
    run = run or _run
    goal = build_goal(kind, text, **fields)
    res = {"kind": kind, "filed": False, "goal_id": None, "status": None, "asp_id": asp, "title": goal["title"],
           "origin_signal": goal["origin_signal"], "dedup": None, "commit": None}
    if kind != "maintain" and (title_tokens or description_tokens):
        res["dedup"] = dedup(run, title_tokens, description_tokens)
        if res["dedup"]["matches"]:
            return res
    args = (["--source", source] if source else []) + [asp]
    rc, out, err = run("aspirations-add-goal.sh", *args, stdin=json.dumps(goal))
    sys.stderr.write(err or "")  # the writer's own words, whole: among them why it parked or refused the goal
    if rc != 0:
        raise RuntimeError("aspirations-add-goal failed, rc=%s: %s" % (rc, (err or out or "").strip()[:200]))
    try:
        rec = json.loads(out or "")
    except ValueError:
        rec = {}
    res["filed"] = True
    if isinstance(rec, dict):
        res["goal_id"], res["status"] = rec.get("id") or rec.get("goal_id"), rec.get("status")
    if commit and kind == "maintain" and res["goal_id"]:
        cargs = ["--goal-id", res["goal_id"], "--title", goal["title"], "--outcome", "deep",
                 "--repo", ".", "--session-sid", os.environ.get("MIND_SID", "")]
        if commit_message:
            cargs += ["--message", commit_message]
        crc, cout, cerr = run("iteration-commit.sh", *cargs)
        res["commit"] = {"rc": crc, "output": ((cout or "") + (cerr or "")).strip().splitlines()[-3:]}
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("kind", choices=sorted(SHAPES))
    ap.add_argument("--asp", required=True)
    ap.add_argument("--source", help="world or agent; aspirations-add-goal.sh's default when omitted")
    ap.add_argument("--text", required=True, help="the observation, insight, or what was fixed")
    ap.add_argument("--context", default="", help="what prompted it / expected benefit / what was wrong")
    ap.add_argument("--category")
    ap.add_argument("--trigger", help="the goal or aspiration id that prompted it")
    ap.add_argument("--user", action="store_true", help="prompted by the user's message (respond Step 7)")
    ap.add_argument("--fix", default="")
    ap.add_argument("--lesson", default="", help="guard-/rb-/rule id the lesson was encoded as")
    ap.add_argument("--dedup-title")
    ap.add_argument("--dedup-description")
    ap.add_argument("--commit", action="store_true", help="maintain: commit the inline edit now")
    ap.add_argument("--commit-message")
    a = ap.parse_args(argv)
    try:
        res = file_primitive(a.kind, a.asp, a.text, source=a.source, title_tokens=a.dedup_title,
                             description_tokens=a.dedup_description, commit=a.commit,
                             commit_message=a.commit_message, trigger=a.trigger, context=a.context,
                             category=a.category, user=a.user, fix=a.fix, lesson=a.lesson)
    except (ValueError, RuntimeError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["filed"] else 3


if __name__ == "__main__":
    sys.exit(main())
