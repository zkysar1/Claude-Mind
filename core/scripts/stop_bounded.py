#!/usr/bin/env python3
"""stop-bounded -- a host-ended run that compacted mid-stop finishes without consolidating ().

WHY. A run served by a host has a window: the host cuts the turn at its end. Measured
2026-12-08 on a DEV vessel: a budget ending ran the full graceful stop, whose skills are
about 200,000 characters. Three automatic compactions fell inside it, none of the skill
text came back, and each re-invocation restarted at the first phase: 134 model calls, cut
at the window with the spend ceiling passed. A compaction inside a served stop is the
evidence that the full ending does not fit this context, so from then on the stop loads
no further skill: this script writes the handoff. Working memory is not reset, so what is
queued is still there.

THE HANDOFF SAYS WHAT IS SO (g-374-18187). It used to say one fixed sentence: consolidation
deferred, items still queued, 0 goals. Measured over 63 such stops: untrue in 41, where the
compaction came after the journal entry and the reset. So it is read at this moment: the
journal says which goals the run worked and whether this stop already closed it, the
findings folder which findings it saved, working memory what is still queued, and a claim
given back is the next step. No model call.

The mark triage_tier "deferred" stands only where something is queued. It stays there for the
next run's own stop, as before: no start does extra work for it.

BOUNDED needs both facts:
  1. SERVED: the process environment carries the host's ending address for this agent,
     ZAKCODE_RUN_STOP_MESSAGE="/stop <agent> ..." or ZAKCODE_RUN_STOP_AGENT=<agent>
     (the vessel's EnvironmentFile; every shell child inherits it). A session with neither
     is not served, so its stop is unchanged.
  2. COMPACTED: session/compaction-placement.jsonl, where the PreCompact hook leaves a row
     for every compaction, has one since the start of this stop (stop-handoff-check's
     reference: the later of the checkpoint stamp and stop-target-mode's mtime). Not
     compact-checkpoint.yaml: a restored Mind's first call, compact-restore-slots.sh, uses
     it up, and a checkpoint that could not be written was never there (g-378-20010).
Anything unreadable reads FULL: the ordinary stop is the default.

  check     print the verdict and why; write nothing
  handoff   BOUNDED: release this session's claims, write handoff.yaml unless this stop
            already has one, add a journal line. FULL: write nothing.
Exit 0 on either verdict; 3 when BOUNDED and this stop still has no handoff.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import compaction_primer  # noqa: E402
import stop_handoff_check as shc  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402
from typed_stop_arm import ending_agent  # noqa: E402

BOUNDED = "BOUNDED"
FULL = "FULL"
MESSAGE_ENV = "ZAKCODE_RUN_STOP_MESSAGE"
AGENT_ENV = "ZAKCODE_RUN_STOP_AGENT"
RELEASE_STATUSES = "pending,in-progress,blocked"
# What consolidation would still have to encode, as consolidation-precheck counts it. The
# observations are only counted into the journal, so they are named and mark nothing.
QUEUES = (("encoding_queue", "item(s) to encode"), ("knowledge_debt", "knowledge debt(s)"),
          ("micro_hypotheses", "small hypothesis(es)"), ("conclusions", "conclusion(s)"),
          ("recent_violations", "violation(s)"))
OBSERVATIONS = ("sensory_buffer", "observation(s)")
GOALS_MAX = 6
TEXT_MAX = 240
GOAL_ROW = re.compile(r"^## (\d\d:\d\d) — Goal: (.*) \(([^()\s]+)\)$")
CLOSED_ROW = re.compile(r"^## Consolidation — \d{4}-\d\d-\d\d (\d\d:\d\d)")
COUNT_ROW = re.compile(r"^- goals_completed_this_session: (\d+) item")


def served_agent(env: Dict[str, str]) -> str:
    """The agent the host's ending address names, or '' when this process is not served."""
    by_message = ending_agent(env.get(MESSAGE_ENV))
    return by_message or str(env.get(AGENT_ENV) or "").strip().strip("\"'")


def decide(*, agent: str, env: Dict[str, str], session_dir: Path) -> Dict[str, str]:
    """{verdict, reason}. Reads only."""
    if not agent or served_agent(env) != agent:
        return {"verdict": FULL, "reason": "not a host-served run for this agent"}
    ref = shc.resolve_reference(session_dir)
    if ref is None:
        return {"verdict": FULL, "reason": "no marker says when this stop began"}
    # In the rows' own form, which keeps whole seconds: a compaction in the stop's first second counts.
    began = datetime.fromtimestamp(ref["epoch"]).strftime(compaction_primer.TS_FMT)
    try:
        compactions = compaction_primer.report(session_dir, since=began)["n"]
    except ValueError:
        return {"verdict": FULL, "reason": "the record of compactions is unreadable"}
    if not compactions:
        return {"verdict": FULL, "reason": "no compaction since this stop began"}
    return {"verdict": BOUNDED, "reason": "a compaction fell inside this served stop"}


def _handoff_fresh(session_dir: Path) -> bool:
    return shc.decide(shc.inspect_handoff(session_dir),
                      shc.resolve_reference(session_dir), None)["verdict"] == "fresh"


def _run(argv: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=60)


def _script(name: str, *args: str) -> List[str]:
    return bash_cmd(SCRIPT_DIR / name, *args)


def release_claims(agent: str, sid: str) -> List[str]:
    """Release the goals this session holds. Fail-open: a claim left behind is freed later."""
    if not sid:
        return []
    released: List[str] = []
    try:
        out = _run(_script("aspirations-query.sh", "--goal-field", "claimed_by", agent,
                           "--goal-status", RELEASE_STATUSES, "--full"))
        rows = json.loads(out.stdout or "[]")
        for row in rows if isinstance(rows, list) else []:
            if row.get("claimed_by_sid") != sid:
                continue
            gid = str(row.get("id") or row.get("goal_id") or "")
            if gid and _run(_script("aspirations-release.sh", gid, "--source",
                                    str(row.get("source") or "world"))).returncode == 0:
                released.append(gid)
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError) as exc:
        print(f"[stop-bounded] claim release skipped: {type(exc).__name__}", file=sys.stderr)
    return released


def _working_memory(session_dir: Path) -> Optional[Dict[str, Any]]:
    """The session's working memory, or None when it cannot be read."""
    try:
        import yaml  # type: ignore
        doc = yaml.safe_load((session_dir / "working-memory.yaml").read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except Exception:  # noqa: BLE001 -- an unreadable file is said to be one, below
        return None


def queued(wm: Dict[str, Any], name: str) -> List[Any]:
    slots = wm.get("slots") if isinstance(wm.get("slots"), dict) else {}
    value = wm.get(name) if name == "encoding_queue" else slots.get(name)
    return value if isinstance(value, list) else []


def _short(text: Any) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX - 3] + "..."


def read_journal(agent_dir: Path, since: datetime, stop_began: datetime) -> Dict[str, Any]:
    """What the journal says of this run: {goals: [[clock, goal id, words]], closed, count}.
    closed: the clock of the consolidation entry that THIS stop wrote, '' without one."""
    goals: List[List[str]] = []
    closed, count = "", None
    day = since.date()
    while day <= datetime.now().date():
        path = agent_dir / "journal" / day.strftime("%Y/%m/%Y-%m-%d.md")
        day += timedelta(days=1)
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        inside = False
        for line in lines:
            row = GOAL_ROW.match(line) or CLOSED_ROW.match(line)
            if row:
                # The headings keep whole minutes.
                at = datetime.strptime(f"{path.stem} {row.group(1)}", "%Y-%m-%d %H:%M")
                inside = at >= since.replace(second=0, microsecond=0)
                if inside and row.re is GOAL_ROW and row.group(3) != "graceful-stop":
                    goals.append([row.group(1), row.group(3), _short(row.group(2))])
                elif row.re is CLOSED_ROW and at >= stop_began.replace(second=0, microsecond=0):
                    closed = row.group(1)
            elif inside and COUNT_ROW.match(line):
                count = int(COUNT_ROW.match(line).group(1))
    return {"goals": goals, "closed": closed, "count": count}


def findings_since(since: datetime) -> Optional[List[str]]:
    """The names of the findings this run saved; None where there is no findings folder to read."""
    try:
        from body_manners import findings_folder
        folder = findings_folder(SCRIPT_DIR.parent.parent)
        if folder is None:
            return None
        return sorted(f.name for f in os.scandir(folder)
                      if f.is_file(follow_symlinks=False)
                      and not f.name.lower().startswith((".", "readme"))
                      and f.stat(follow_symlinks=False).st_mtime >= since.timestamp())
    except (ImportError, OSError, ValueError):
        return None


def closing_state(wm: Optional[Dict[str, Any]], closed: str) -> Dict[str, Any]:
    """{left, words}: is anything left for a later session, and the sentence that says so."""
    done = (f"The closing work was done before that, at {closed}: the journal holds it."
            if closed else "The closing work was not done.")
    if wm is None:
        return {"left": True, "words": done + " Working memory could not be read, so what is "
                                             "still queued is not known."}
    counts = [f"{len(queued(wm, name))} {word}" for name, word in (*QUEUES, OBSERVATIONS)
              if queued(wm, name)]
    return {"left": any(queued(wm, name) for name, _ in QUEUES),
            "words": f"{done} " + ("Still queued in working memory: " + ", ".join(counts) + "."
                                   if counts else "Nothing is queued in working memory.")}


def payload(session_dir: Path, released: Optional[List[str]] = None) -> Dict[str, Any]:
    wm = _working_memory(session_dir)
    began = datetime.fromtimestamp((shc.resolve_reference(session_dir) or {"epoch": 0})["epoch"])
    try:
        since = datetime.fromisoformat(str((wm or {}).get("session_start")))
    except ValueError:
        since = None  # nothing says when the run began: name no work rather than another run's
    run = read_journal(session_dir.parent, since or began, began)
    state = closing_state(wm, run["closed"])
    head = "The host ended this run after its context compacted during the stop. "
    outcomes = [head + state["words"]]
    if since:
        rows = run["goals"]
        outcomes += [f"{clock} {gid}: {words}" for clock, gid, words in rows[-GOALS_MAX:]]
        if len(rows) > GOALS_MAX:
            outcomes.append(f"The journal holds {len(rows) - GOALS_MAX} earlier goal entries of this run.")
        if not rows:
            outcomes.append("The journal names no goal that this run worked.")
        found = findings_since(since)
        if found is not None:
            outcomes.append("Findings saved in this run: " + (", ".join(found) or "none") + ".")
    held = (released or [None])[0]
    step = f"Go on with {held}: it was in hand when the run ended. " if held else ""
    # After the reset the count stands only in the archive that consolidation left in the journal.
    count = run["count"] if run["closed"] and run["count"] is not None else shc.goals_completed(session_dir)
    return {
        "session_number": shc.session_number(),
        "next_focus": "Resume the loop. " + step + head + state["words"],
        "first_action": {"goal_id": held, "reason": "in hand when the last run ended" if held
                         else "select normally"},
        # written_by: a script wrote this one, so D4.1's --next may put the Mind's words in.
        "session_summary": {"goals_completed": count,
                            "goals_failed": None, "key_outcomes": outcomes,
                            "written_by": "stop-bounded"},
        "consolidation_meta": {"triage_tier": "deferred" if state["left"] else "skipped"},
    }


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else "check"
    if command not in ("check", "handoff"):
        print("usage: stop-bounded.sh check|handoff", file=sys.stderr)
        return 2
    from _paths import agent_state_dir  # type: ignore

    agent = (os.environ.get("MIND_AGENT") or "").strip()
    if not agent:
        print(f"{FULL}: no agent bound")
        return 0
    session_dir = Path(agent_state_dir(agent))
    found = decide(agent=agent, env=dict(os.environ), session_dir=session_dir)
    print(f"{found['verdict']}: {found['reason']}")
    if found["verdict"] != BOUNDED or command == "check":
        return 0
    sid = ""
    for name in ("running-session-id", "latest-session-id"):
        try:
            sid = sid or (session_dir / name).read_text(encoding="utf-8").strip()
        except OSError:
            pass
    released = release_claims(agent, sid)
    if released:
        print("released claims: " + ", ".join(released))
    facts = payload(session_dir, released)
    if _handoff_fresh(session_dir):
        print("handoff.yaml already written by this stop: kept")
    else:
        problem = shc.write_handoff(session_dir, facts)
        if problem or not _handoff_fresh(session_dir):
            print(f"HANDOFF NOT WRITTEN: {problem or 'not newer than this stop'}. "
                  "Write it yourself (digest Step 9), then continue.")
            return 3
        print("handoff.yaml written")
    _run(_script("journal-append.sh", "--goal", "graceful-stop", "--outcome-class", "routine",
                 "--summary", facts["session_summary"]["key_outcomes"][0]))
    print(facts["session_summary"]["key_outcomes"][0])
    print("Load no consolidate, tree or curriculum skill: go to D4.1.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
