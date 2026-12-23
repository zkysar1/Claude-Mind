#!/usr/bin/env python3
"""portfolio-review.py — aspirations-evolve Step 2.75 as a script.

The portfolio review was prose the model walked line by line every evolve run:
read both queues, find drained aspirations, archive or demote them, list the
ones whose recurring goals keep them open, check how many active aspirations
are HIGH, and log a snapshot. Every one of those decisions is a rule over the
live store, so this script makes them and the model keeps only the step that
needs judgment: relocating recurring goals out of a project aspiration
(2.75c), which this script lists but never performs.

Two phases, so the priority check still runs AFTER relocation, as the prose
ordered it (a relocation archives an aspiration, which changes the count):

  --phase sweep    2.75a archive sweep, 2.75b recurring-only demotion, and the
                   2.75c candidate list.
  --phase finish   2.75d priority-distribution check, then the 2.75e snapshot
                   line in the evolution log. Takes the counts of what came
                   before: --archived, --demoted, --relocated.

Without --apply a phase only plans: it prints what it would do and writes
nothing (finish then prints the snapshot line instead of appending it).

THE POPULATION IS THE STORE (guard-4963/3694). Each phase reads
`aspirations-read.sh --source world --active` and `--source agent --active`,
the full live records, never the compact summary: the summary is a
goal-capped activity projection, and "every non-recurring goal is terminal"
reads true for any un-started backlog in it.

Rules, each as the prose stated it:
  drained      >= 1 non-recurring goal, and no non-recurring goal is open
               (terminal = completed|skipped|expired|decomposed|superseded)
  2.75a        drained and no recurring goals -> aspirations-complete.sh
               drained with recurring goals   -> flagged, left open
  2.75b        drained, HIGH (and so, after 2.75a, holding recurring goals)
               -> aspirations-update.sh <id> priority MEDIUM
  2.75c        drained, scope sprint|project, holding recurring goals
               -> listed under relocation_candidates, with the full recurring
               goal records the relocation copies, for the model
  2.75d        when portfolio_review.priority_concentration_warn > 0 and
               high/active > warn: a HIGH aspiration with no in-progress goal
               whose last_selected is SET and older than
               stale_threshold_sessions * 24 hours -> demoted to MEDIUM.
               A null last_selected is never evidence of staleness (g-029-82;
               the null records are the asp-xw-* cross-world imports, an
               inbound queue per guard-2829). last_selected is the live recency
               field; last_worked has no writer (g-115-3097).

Each write passes --source, so an agent-queue aspiration is written in the
agent queue (the prose's 2.75b/2.75d demotes carried no --source and so
always addressed the world queue).

Output: one JSON object on stdout. Exit 0 when every read and write it
attempted succeeded; 1 when a read failed or any write failed (the failures
are listed with their stderr, and the other writes still ran); 2 on a usage
error.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580

TERMINAL = {"completed", "skipped", "expired", "decomposed", "superseded"}
DEFAULT_WARN = 0.70
DEFAULT_STALE_SESSIONS = 2
SOURCES = ("world", "agent")


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name> and return (rc, stdout, stderr)."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv],
        input=stdin, capture_output=True, text=True, timeout=180,
        cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _now():
    return _dt.datetime.now()


def _config():
    warn, sessions = DEFAULT_WARN, DEFAULT_STALE_SESSIONS
    try:
        import yaml
        data = yaml.safe_load((SCRIPTS_DIR.parent / "config" / "aspirations.yaml").read_text(encoding="utf-8"))
        block = (data or {}).get("portfolio_review") or {}
        if block.get("priority_concentration_warn") is not None:
            warn = float(block["priority_concentration_warn"])
        if block.get("stale_threshold_sessions") is not None:
            sessions = float(block["stale_threshold_sessions"])
    except Exception:
        pass
    return warn, sessions


def _load(source):
    rc, out, err = _run("aspirations-read.sh", "--source", source, "--active")
    if rc != 0:
        raise RuntimeError(f"{source} read failed (rc {rc}): {err.strip()[:300]}")
    text = (out or "").strip()
    if not text:
        return []
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{source} read is not JSON: {exc}") from None
    if isinstance(obj, dict):
        obj = obj.get("aspirations")
    if not isinstance(obj, list):
        raise RuntimeError(f"{source} read is not a list of aspirations")
    out_list = []
    for asp in obj:
        if isinstance(asp, dict) and asp.get("status") == "active":
            out_list.append(dict(asp, _source=source))
    return out_list


def _goals(asp):
    return [g for g in (asp.get("goals") or []) if isinstance(g, dict)]


def _recurring(asp):
    return [g for g in _goals(asp) if g.get("recurring") is True]


def drained(asp):
    nonrec = [g for g in _goals(asp) if g.get("recurring") is not True]
    return bool(nonrec) and all(g.get("status") in TERMINAL for g in nonrec)


def _hours_since(stamp, now):
    try:
        t = _dt.datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    if t.tzinfo is not None:
        t = t.astimezone(_dt.timezone.utc).replace(tzinfo=None)
    return (now - t).total_seconds() / 3600.0


def _ref(asp):
    return {"id": asp.get("id"), "source": asp["_source"], "title": asp.get("title")}


def _write(apply, failures, script, *argv, stdin=None, what):
    if not apply:
        return True
    rc, _out, err = _run(script, *argv, stdin=stdin)
    if rc != 0:
        failures.append({"what": what, "rc": rc, "stderr": err.strip()[:500]})
        return False
    return True


def _load_all():
    asps = []
    for src in SOURCES:
        asps.extend(_load(src))
    return asps


def sweep(apply):
    asps = _load_all()
    failures, archived, flagged, demoted, candidates = [], [], [], [], []
    remaining = []
    for asp in asps:                                     # 2.75a
        if drained(asp) and not _recurring(asp):
            ok = _write(apply, failures, "aspirations-complete.sh",
                        "--source", asp["_source"], asp["id"],
                        what=f"archive {asp['id']}")
            if ok:
                archived.append(_ref(asp))
                continue
        elif drained(asp):
            flagged.append(dict(_ref(asp), recurring=len(_recurring(asp))))
        remaining.append(asp)
    for asp in remaining:                                # 2.75b
        if asp.get("priority") == "HIGH" and drained(asp):
            if _write(apply, failures, "aspirations-update.sh",
                      "--source", asp["_source"], asp["id"], "priority", "MEDIUM",
                      what=f"demote {asp['id']}"):
                demoted.append(_ref(asp))
    for asp in remaining:                                # 2.75c, listed only
        if asp.get("scope") in ("sprint", "project") and drained(asp) and _recurring(asp):
            candidates.append(dict(_ref(asp), recurring_goals=_recurring(asp)))
    return {
        "phase": "sweep", "applied": apply,
        "archived": archived, "flagged_recurring": flagged,
        "demoted_recurring_only": demoted,
        "relocation_candidates": candidates,
        "counts": {"archived": len(archived), "demoted": len(demoted)},
        "failures": failures,
    }


def finish(apply, prior_archived, prior_demoted, relocated, now=None):
    now = now or _now()
    warn, sessions = _config()
    stale_hours = sessions * 24
    asps = _load_all()
    failures, demoted, skipped_null = [], [], []
    active = len(asps)
    high = sum(1 for a in asps if a.get("priority") == "HIGH")
    inflated = warn > 0 and active > 0 and high / active > warn
    if inflated:                                         # 2.75d
        for asp in asps:
            if asp.get("priority") != "HIGH":
                continue
            if any(g.get("status") == "in-progress" for g in _goals(asp)):
                continue
            hours = None if asp.get("last_selected") is None else _hours_since(asp["last_selected"], now)
            if hours is None:
                skipped_null.append(asp.get("id"))
                continue
            if hours > stale_hours and _write(
                    apply, failures, "aspirations-update.sh",
                    "--source", asp["_source"], asp["id"], "priority", "MEDIUM",
                    what=f"demote {asp['id']}"):
                demoted.append(dict(_ref(asp), hours_since_selected=round(hours, 1)))
    high_after = high - len(demoted)
    event = {
        "date": now.date().isoformat(), "event": "portfolio_review",
        "details": (f"active:{active} high:{high_after} archived:{prior_archived} "
                    f"demoted:{prior_demoted + len(demoted)} relocated:{relocated}"),
        "trigger_reason": "evolve-portfolio-review",
    }
    logged = _write(apply, failures, "evolution-log-append.sh",
                    stdin=json.dumps(event), what="evolution-log snapshot")
    return {
        "phase": "finish", "applied": apply,
        "priority": {"active": active, "high": high, "warn": warn, "inflated": inflated,
                     "stale_hours": stale_hours},
        "demoted_stale": demoted, "skipped_null_last_selected": skipped_null,
        "snapshot": event, "snapshot_logged": apply and logged,
        "failures": failures,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--phase", choices=("sweep", "finish"), required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--archived", type=int, default=0)
    ap.add_argument("--demoted", type=int, default=0)
    ap.add_argument("--relocated", type=int, default=0)
    args = ap.parse_args(argv)
    if args.phase == "sweep" and (args.archived or args.demoted or args.relocated):
        ap.error("--archived/--demoted/--relocated belong to --phase finish")
    try:
        if args.phase == "sweep":
            result = sweep(args.apply)
        else:
            result = finish(args.apply, args.archived, args.demoted, args.relocated)
    except RuntimeError as exc:
        print(json.dumps({"phase": args.phase, "error": str(exc)}))
        return 1
    print(json.dumps(result, indent=2))
    return 1 if result["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
