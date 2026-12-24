#!/usr/bin/env python3
"""File a from-followup aspiration with its seed goal and log row, by script.

/create-aspiration Step 1.2 (from-followup) had the model derive the fields
from a free-text observation by fixed rules, hand-write the aspiration JSON,
read the minted id back, hand-write the fixed seed-goal JSON that embeds
parent_aspiration:<minted id>, and hand-write the evolution-log row. The
fields and both JSON shapes are fixed; this script builds and files them.
The category, when the source goal does not settle it, and the notification
stay with the model.

Derived fields (unchanged from the step):
  title         "Follow-up: " + the first 60 chars of the text, cut at a word boundary
  motivation    the text's first sentence, cut to 200 chars at a word boundary
  description   the text verbatim, after "Source goal: <g-id>\\n\\n" with --source-goal
  category      --category, else the source goal's, else "uncategorized"
  origin_signal --origin-signal (with --supply-evidence-file for an origin the
                supply gate checks), else idea:<source-goal>, else user_directive;
                its prefix must be in gates/origin_signal.ALLOWED_PREFIXES

Usage: followup-capture.py (--text T | --text-file F) [--source-goal G] [--category C]
         [--origin-signal S] [--supply-evidence-file F] [--override-duplication WHY]
         [--override-signal WHY] [--asp-id ASP (only the seed goal and log row)] [--dry-run]
rc 0 filed (prints aspiration_id, goal_id, title, motivation and the notification
subject and message), 1 a write failed (the daemon's own refusal is printed: fix the
field it names, never resend the same input), 2 bad input.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 300
SEED_TITLE = "Design implementation plan and file sub-goals under this aspiration"
SEED_DESCRIPTION = (
    "Review the motivation, outline the work lifecycle (research / build / test / integrate / "
    "encode as applicable), then EITHER file at least 2 concrete sub-goals under this aspiration "
    "— chained in plan order with blocked_by (a step that consumes an earlier step's output lists "
    "that step's goal id; the selector reads blocked_by ONLY, so depends_on, prose and priority "
    "do not order it — guard-4554) — OR archive the aspiration via aspirations-retire.sh as "
    "not-worth-pursuing. This seed goal forces a decision at pickup so from-followup aspirations "
    "cannot silently coast.")
SEED_OUTCOMES = [
    "Implementation plan documented in the aspiration description (via aspirations-update.sh)",
    "At least 2 concrete sub-goals filed under this aspiration, every output-consuming step "
    "carrying blocked_by on its prerequisite, OR aspiration archived via aspirations-retire/"
    "complete as not-worth-pursuing",
]
# The duplicate gate refuses an open goal's title, and this one is the same for every follow-up: without a reason
# of its own the second follow-up's seed goal is refused as a copy of the first's.
SEED_OVERRIDE = ("the one seed goal of a new from-followup aspiration: its title and text are fixed, and what tells "
                 "it apart is its aspiration")
GOAL_RE = re.compile(r"^g-[A-Za-z0-9-]+$")


def cut_words(text: str, limit: int) -> str:
    """text cut to at most `limit` chars, at the last word boundary that fits."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = text[:limit]
    if text[limit] != " " and " " in head:
        head = head[:head.rindex(" ")]
    return head.rstrip(" ,;:-")


def first_sentence(text: str) -> str:
    flat = " ".join(text.split())
    m = re.search(r"(.+?[.!?])(\s|$)", flat)
    return m.group(1) if m else flat


def derive(text, source_goal=None, category=None, origin_signal=None, goal_category=None):
    text = text.strip()
    if not text:
        raise ValueError("the observation text is empty")
    sig = (origin_signal or "").strip() or (f"idea:{source_goal}" if source_goal else "user_directive")
    from gates.origin_signal import ALLOWED_PREFIXES
    if not any(sig == p or (p.endswith(":") and sig.startswith(p) and len(sig) > len(p))
               for p in ALLOWED_PREFIXES):
        raise ValueError(f"origin_signal {sig!r} has no prefix in ALLOWED_PREFIXES")
    return {
        "title": "Follow-up: " + cut_words(text, 60),
        "motivation": cut_words(first_sentence(text), 200),
        "description": (f"Source goal: {source_goal}\n\n" if source_goal else "") + text,
        "category": (category or "").strip() or goal_category or "uncategorized",
        "origin_signal": sig,
    }


def aspiration_json(f, supply_evidence=None):
    rec = {"title": f["title"], "motivation": f["motivation"], "description": f["description"],
           "scope": "sprint", "priority": "MEDIUM",
           "source": "followup-capture", "origin_signal": f["origin_signal"],
           "sessions_active": 0, "status": "active", "goals": []}
    if supply_evidence is not None:
        rec["supply_evidence"] = supply_evidence
    return rec


def seed_goal_json(asp_id, category):
    return {"title": SEED_TITLE, "description": SEED_DESCRIPTION, "skill": None, "type": "idea",
            "category": category, "status": "pending", "priority": "MEDIUM",
            "origin_signal": f"parent_aspiration:{asp_id}", "participants": ["agent"],
            "verification": {"outcomes": list(SEED_OUTCOMES), "checks": [], "preconditions": []},
            "blocked_by": []}


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, timeout=TIMEOUT)


def goal_category(goal_id):
    try:
        p = _run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
        rows = json.loads(p.stdout) if p.returncode == 0 else None
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None
    live = [r for r in rows or [] if isinstance(r, dict) and r.get("status") != "superseded"]
    cat = live[0].get("category") if live else None
    return cat.strip() if isinstance(cat, str) and cat.strip() else None


def _json_out(text):
    try:
        return json.loads(text)
    except ValueError:
        for ln in reversed((text or "").strip().splitlines()):
            try:
                return json.loads(ln)
            except ValueError:
                continue
    return None


def _write(script, args, payload):
    """(response dict or None, error or None)."""
    try:
        p = _run(script, *args, stdin=json.dumps(payload, ensure_ascii=False))
    except subprocess.TimeoutExpired:
        return None, (f"{script} sent but unanswered after {TIMEOUT}s: the write may still land, "
                      "so look it up before filing again (guard-7374)")
    except OSError as e:
        return None, f"{script} could not run: {e}"
    if p.returncode != 0:
        return None, ((p.stderr or p.stdout).strip()[-600:] or f"{script} exit {p.returncode}")
    return _json_out(p.stdout) or {}, None


def _filed_id(resp, key):
    """The id in an add wrapper's answer: it prints the record it filed, or the daemon's ack (`key`) without one."""
    return (resp or {}).get("id") or (resp or {}).get(key)


def file_followup(f, supply_evidence=None, overrides=(), today=None, asp_id=None):
    out = dict(f)
    if asp_id is None:
        resp, err = _write("aspirations-add.sh", list(overrides), aspiration_json(f, supply_evidence))
        asp_id = _filed_id(resp, "aspiration_id")
        if err or not asp_id:
            out["error"] = err or "aspirations-add.sh answered with no aspiration id"
            return out, 1
    out["aspiration_id"] = asp_id
    gresp, gerr = _write("aspirations-add-goal.sh",
                         [asp_id, "--source", "world", "--override-duplication", SEED_OVERRIDE],
                         seed_goal_json(asp_id, f["category"]))
    if gerr:
        out["error"] = (f"aspiration {asp_id} filed, seed goal not: {gerr}. Do not file the "
                        f"aspiration again: re-run with --asp-id {asp_id}")
        return out, 1
    out["goal_id"] = _filed_id(gresp, "goal_id")
    row = {"date": today or dt.date.today().isoformat(), "event": "aspiration_created",
           "details": f"{asp_id}: {f['title']}", "trigger_reason": "from-followup",
           "origin_signal": f["origin_signal"]}
    _lresp, lerr = _write("evolution-log-append.sh", [], row)
    if lerr:
        out["log_failed"] = lerr
    out["notify_subject"] = f"New follow-up: {f['title']}"
    out["notify_message"] = (f"{f['motivation']}\n\nFiled as {asp_id} with 1 seed goal. Loop will "
                             "pick up and decompose into sub-goals at next selection.")
    return out, 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--text")
    g.add_argument("--text-file")
    ap.add_argument("--source-goal")
    ap.add_argument("--category")
    ap.add_argument("--origin-signal")
    ap.add_argument("--supply-evidence-file")
    ap.add_argument("--override-duplication")
    ap.add_argument("--override-signal")
    ap.add_argument("--asp-id", help="the aspiration already exists: file only the seed goal and log row")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        text = a.text if a.text is not None else Path(a.text_file).read_text(encoding="utf-8")
        sg = (a.source_goal or "").strip() or None
        if sg and not GOAL_RE.match(sg):
            raise ValueError(f"--source-goal {sg!r} is not a goal id")
        evidence = None
        if a.supply_evidence_file:
            evidence = json.loads(Path(a.supply_evidence_file).read_text(encoding="utf-8"))
            if not isinstance(evidence, dict):
                raise ValueError("--supply-evidence-file must hold one JSON object")
        gcat = goal_category(sg) if sg and not (a.category or "").strip() else None
        f = derive(text, sg, a.category, a.origin_signal, gcat)
    except (OSError, ValueError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    overrides = []
    for flag, val in (("--override-duplication", a.override_duplication),
                      ("--override-signal", a.override_signal)):
        if val:
            overrides += [flag, val]
    if a.dry_run:
        print(json.dumps({"dry_run": True, "aspiration": aspiration_json(f, evidence),
                          "seed_goal": seed_goal_json("<asp-id>", f["category"])}, ensure_ascii=False))
        return 0
    asp = (a.asp_id or "").strip() or None
    if asp and not re.match(r"^asp-[A-Za-z0-9-]+$", asp):
        print(json.dumps({"error": f"--asp-id {asp!r} is not an aspiration id"}))
        return 2
    out, rc = file_followup(f, evidence, overrides, asp_id=asp)
    print(json.dumps(out, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
