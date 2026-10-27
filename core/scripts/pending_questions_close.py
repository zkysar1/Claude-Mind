#!/usr/bin/env python3
"""pending-questions-close -- close a pending question: the goal that carries it.

QUESTIONS ARE GOALS (g-115-13149). A question filed through pending-questions-add.sh is
a goal (origin_signal ``pending_question:<id>``), so ``--id`` is looked up THERE. The
closer appends a one-line ``CLOSED by <who> at <ts>: <rationale>`` to the goal's
outcome_note (appended, not replaced: a goal's note may already hold text) and completes
the goal through aspirations-complete-by.sh, which stamps ``completed_by`` with the real
closing agent (``MIND_AGENT``). ``--answered-by`` is free text and rides only in the
note: complete-by would register it as an agent name. The write is read back from the
goal store. Idempotent: an already-terminal question goal is a no-op success.

NO GOAL CARRIES THE ID -> exit 3 ``not_found`` and nothing is written. This script no
longer edits an agent's legacy question file (u7b-2 removed that branch; it was the
cross-agent close g-353-03 found missing, and a goal is shared state, so the id alone
finds it). An entry still in that file becomes a goal when its owner's migration lane
runs (pending-questions-migrate.sh --apply, an always-run precheck lane), and this
close works from then on.

A GOAL-BACKED ANSWER IS NOT AN ANSWER STORE (guard-6282, guard-5868). Terminal goals are
evicted 72 h after closing with no recovery, so ``--amend`` is refused on a goal. A
stale answer that a later reader trusts can drive a revert of shipped work, and the
amend branch that guarded against it (superseded_answers) went with the YAML: record the
new decision on the decisions channel instead, which is the durable home.

Exit codes: 0 closed/already-terminal/dry-run · 2 input error (``--amend`` on a terminal
goal, no MIND_AGENT) · 3 no goal carries the id · 4 goal store unreadable · 5 a goal
write failed or did not verify.
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _runtime_bash import bash_cmd  # type: ignore  # guard-580/581
from _pending_question_goal import (  # type: ignore
    ORIGIN_PREFIX as ORIGIN, close_line, question_status)


SCRIPTS = Path(__file__).resolve().parent


def _sh(script, *argv):
    """Run a sibling wrapper script. Returns (rc, stdout, stderr). Tests replace this."""
    r = subprocess.run(bash_cmd((SCRIPTS / script).as_posix(), *argv),
                       capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout, r.stderr


def _goals_for(qid):
    """Every goal carrying this question's origin_signal: (rows, "") or (None, why)."""
    rc, out, err = _sh("aspirations-query.sh", "--goal-field", "origin_signal",
                       ORIGIN + qid, "--full")
    if rc != 0:
        return None, (err or out).strip()[:300]
    try:
        rows = json.loads(out)
    except ValueError:
        return None, "non-JSON result: " + out.strip()[:200]
    if not isinstance(rows, list):
        return None, "result was not a list"
    return [g for g in rows
            if isinstance(g, dict) and g.get("origin_signal") == ORIGIN + qid], ""


def close_goal(qid, answered_by, rationale, dry_run, amend):
    """Close the goal that IS question ``qid``. Returns (result, exit code).

    Exit 3 when no goal carries the id. An unreadable goal store is exit 4, never 3:
    this is a writer, and "no goal found" read off a dead store would report a
    question missing while its goal exists.
    """
    goals, why = _goals_for(qid)
    res = {"id": qid, "store": "goal"}
    if goals is None:
        res.update(action="goal_store_unreadable", error=why)
        return res, 4
    if not goals:
        res.update(action="not_found",
                   error="no goal carries origin_signal %s%s. A question still in an agent's "
                         "legacy session/pending-questions.yaml becomes a goal when its owner's "
                         "migration lane runs (pending-questions-migrate.sh --apply); this "
                         "script no longer edits that file." % (ORIGIN, qid))
        return res, 3
    live = [g for g in goals if question_status(g.get("status")) == "pending"]
    g = (live or goals)[0]
    gid = g.get("goal_id") or g.get("id")
    src = g.get("source") or "world"
    cur = str(g.get("status", "")).lower()
    res["goal_id"] = gid
    if question_status(cur) != "pending":
        if amend:
            res.update(action="amend_unsupported_on_goal", status=cur,
                       error="a goal-backed answer does not outlive the goal (terminal goals "
                             "are evicted 72 h after closing): record the new decision on the "
                             "decisions channel (guard-6282, guard-5868)")
            return res, 2
        res.update(action="already_terminal", status=cur)
        return res, 0
    agent = os.environ.get("MIND_AGENT", "").strip()
    if not agent:
        res.update(action="no_agent",
                   error="MIND_AGENT is not set; complete-by needs the closing agent's name")
        return res, 2
    now = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")  # naive UTC (TZ=UTC)
    note = close_line(answered_by, now, rationale)
    # archive-before-overwrite: the pre-image of what this close touches
    res["pre_image"] = {k: g.get(k) for k in ("status", "outcome_note", "defer_reason") if k in g}
    if dry_run:
        res.update(action="would_close", status="completed", dry_run=True, note=note)
        return res, 0
    fd, tmp = tempfile.mkstemp(suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(note)
        rc, out, err = _sh("goal-field-append.sh", "--source", src, gid, "outcome_note",
                           "pq-close-" + qid, "--value-file", Path(tmp).as_posix())
    finally:
        os.unlink(tmp)
    if rc != 0:
        res.update(action="write_failed", step="outcome_note", error=(err or out).strip()[:300])
        return res, 5
    rc, out, err = _sh("aspirations-complete-by.sh", gid, agent, "--source", src)
    if rc != 0:
        res.update(action="write_failed", step="complete", error=(err or out).strip()[:300])
        return res, 5
    # verify from the goal store, not from the write echo
    after, _ = _goals_for(qid)
    seen = next((x for x in (after or []) if (x.get("goal_id") or x.get("id")) == gid), None)
    ok = (seen is not None and str(seen.get("status", "")).lower() == "completed"
          and note in str(seen.get("outcome_note", "")))
    res.update(action="closed", status="completed", verified=bool(ok))
    return res, (0 if ok else 5)


def main():
    ap = argparse.ArgumentParser(description="Close a pending question: the goal carrying it.")
    ap.add_argument("--agent", help="accepted for existing callers; the goal is found by id, "
                    "across agents")
    ap.add_argument("--id", required=True, help="pending-question id to close")
    ap.add_argument("--answered-by", required=True,
                    help="who is closing it, e.g. bravo-on-behalf-of-user")
    ap.add_argument("--rationale", default="",
                    help="one-line closure rationale (rides in the goal's note)")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would change without writing")
    ap.add_argument("--amend", action="store_true",
                    help="refused (exit 2) on a terminal goal: its answer would not outlive "
                    "the goal. Record the new decision on the decisions channel "
                    "(guard-6282, guard-5868).")
    args = ap.parse_args()
    res, code = close_goal(args.id, args.answered_by, args.rationale, args.dry_run, args.amend)
    print(json.dumps(res, ensure_ascii=False))
    sys.exit(code)


if __name__ == "__main__":
    main()
