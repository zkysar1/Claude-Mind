#!/usr/bin/env python3
"""work-discovery-file: file one sq-013 discovery and log it -- the fixed fields, the filing, the row.

The sq-013 handler (core/config/spark-handlers/sq-013.md) had the model, on every fire, type
the goal's fixed fields by hand (status pending, discovered_by, discovery_type), look its
origin_signal kind up in a table, pipe the JSON to aspirations-add-goal.sh, read the new id
back, and type the evolution-log spark row. The hand-built bodies drifted (goals with no
discovery_type). This script fills those fields, files through the same gated writer, and
writes the row only once the filing's reply names the new goal.

What stays with the model: whether there is a discovery, whether it is needed now, its type,
the target aspiration, the title, description, skill and verification, the origin tag, the
table's second-choice origin kind and the step 5.5 quality gate.

When a judged goal carries premise_carry (an origin goal id), this script wires the edge:
after filing, it adds the new goal to the origin's blocked_by and appends a progress note
naming the filed goal. The origin's chain can then see and boost the dependent. An open goal
waits for this one, so its kind is "unblock", the head that intake commits at any priority.

Usage
  work-discovery-file.sh --asp <asp-id> --source world|agent --from-goal <goal-id>
      --type requirement|dependency|follow-up|fix|capability_gap|opportunity --tag <tag>
      [--origin-kind investigate|idea] [--priority HIGH|MEDIUM|LOW]
      [--override-<gate> <reason> ...] [--dry-run] < goal.json

goal.json -- the judged fields: title, description, skill (a string or null) and
verification (an object), plus any other goal field, passed through as given. The script
owns id (aspirations-add-goal.sh allocates it), status, priority, discovered_by,
discovery_type and origin_signal: a goal.json carrying one is refused.

The origin table:
  type            origin_signal kind (first = default, second = --origin-kind)
  dependency      maintain
  requirement     maintain
  fix             maintain
  follow-up       investigate, idea
  capability_gap  investigate, idea
  opportunity     idea
origin_signal is "<kind>:<tag>". discovered_by is --from-goal; discovery_type is --type.
No type is an "unblock" by itself: only premise_carry makes one, because only it wires an edge.

Priority is MEDIUM for every type, and the intake check (gates/intake_route.py) parks it as an
idea until it is needed. --priority HIGH puts the goal straight into the queue: use it when the
work is needed now, in the words of HIGH_MEANS there. Until 2026-12-26 the type decided it, and
every fix, requirement and dependency went in HIGH: 64 of the 139 fixes noticed in 72 hours.

Steps, in order:
  goal-add   aspirations-add-goal.sh --source <s> [--override-* as given] <asp>. Its stderr
             (warnings and refusals alike) is passed to this script's stderr word for word.
  spark-log  evolution-log-append.sh, event spark, details
             "sq-013: Goal <from-goal> discovered <type>: <title> -> <asp>" (the arrow is
             U+2192), written only after the add-goal reply names the new goal's id.

Exit codes
  0  filed; the report's `log` says ok, or failed (the goal is filed: do not re-file; write
     `log_row` by hand)
  2  refused before any call; every gap is named; nothing written
  4  no reply (WRITE OUTCOME UNKNOWN), or a reply that names no goal id: the filing cannot be
     confirmed, so no log row was written; do not file it again in this turn, look for its
     origin_signal later
  any other non-zero code is aspirations-add-goal.sh's own exit code, passed through: it
  refused (its words are on stderr) and no log row was written
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))

from gates.intake_route import HIGH_MEANS  # noqa: E402

# type -> allowed origin_signal kinds; the first is the default
TABLE = {
    "dependency": ("maintain",),
    "requirement": ("maintain",),
    "fix": ("maintain",),
    "follow-up": ("investigate", "idea"),
    "capability_gap": ("investigate", "idea"),
    "opportunity": ("idea",),
}
KINDS = ("maintain", "investigate", "idea")
PRIORITIES = ("HIGH", "MEDIUM", "LOW")
SCRIPT_OWNED = ("id", "status", "priority", "discovered_by", "discovery_type", "origin_signal")
# aspirations-add-goal.sh's own gate flags, passed through unchanged and in this order.
OVERRIDES = ("--override-signal", "--override-duplication", "--override-no-investigate",
             "--override-deadline", "--override-offload", "--override-title", "--override-all",
             "--allow-new-field")

RC_OK, RC_REFUSED, RC_UNCONFIRMED = 0, 2, 4
TIMEOUT_S = 180  # as primitive-goal-file.py; the wrapper's own send gives up after 90 s


def run_wrapper(script, args, stdin=None):
    """(rc, stdout, stderr) of core/scripts/<script> run with bash from PROJECT_ROOT."""
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    try:
        res = subprocess.run(bash_cmd(HERE / script, *args), cwd=str(PROJECT_ROOT),
                             input=(stdin or "").encode("utf-8"), capture_output=True,
                             timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return 124, "", f"WRITE OUTCOME UNKNOWN: {script} did not answer within {TIMEOUT_S}s\n"
    return (res.returncode, res.stdout.decode("utf-8", "replace"),
            res.stderr.decode("utf-8", "replace"))


def build(judged, args, today):
    """(plan, errors): the goal to send, the add-goal argv and the log row."""
    errors = []
    if not isinstance(judged, dict):
        return None, ["stdin must be a JSON object of goal fields"]
    for key in SCRIPT_OWNED:
        if key in judged:
            errors.append(f"{key}: script-owned, leave it out of the JSON"
                          + (" (--from-goal sets it)" if key == "discovered_by" else ""))
    for key in ("title", "description"):
        value = judged.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{key}: required, a non-empty string")
    if "skill" not in judged:
        errors.append("skill: required, the skill for the work or null")
    elif judged["skill"] is not None and not isinstance(judged["skill"], str):
        errors.append("skill: must be a string or null")
    if not isinstance(judged.get("verification"), dict):
        errors.append("verification: required, an object (outcomes, checks, preconditions)")
    if args.type not in TABLE:
        errors.append(f"--type: {args.type!r} is not one of {', '.join(TABLE)}")
    else:
        allowed = TABLE[args.type]
        if args.origin_kind is not None and args.origin_kind not in allowed:
            errors.append(f"--origin-kind: {args.origin_kind!r} is not allowed for {args.type} "
                          f"(the table allows {' or '.join(allowed)})")
    for flag, value in (("--asp", args.asp), ("--from-goal", args.from_goal), ("--tag", args.tag)):
        if not value.strip() or len(value.split()) != 1:
            errors.append(f"{flag}: required, one word with no spaces")
    if errors:
        return None, errors

    kind = args.origin_kind or TABLE[args.type][0]
    goal = dict(judged)
    # premise_carry: an origin goal id that this discovery carries a defer premise of.
    # Extracted here so it is NOT sent to aspirations-add-goal.sh (which would refuse
    # an unknown field); instead, execute() wires the blocked_by edge on the origin.
    premise_carry = goal.pop("premise_carry", None)
    if premise_carry is not None and (not isinstance(premise_carry, str)
                                       or not premise_carry.strip()):
        errors.append("premise_carry: must be a goal-id string (g-NNN-NNNNN) or null")
        return None, errors
    if premise_carry:
        kind = "unblock"
    goal.update({"status": "pending", "priority": args.priority, "discovered_by": args.from_goal,
                 "discovery_type": args.type, "origin_signal": f"{kind}:{args.tag}"})
    argv = ["--source", args.source]
    for flag in OVERRIDES:
        value = getattr(args, flag[2:].replace("-", "_"))
        if value is not None:
            argv += [flag, value]
    argv.append(args.asp)
    row = {"event": "spark",
           "details": (f"sq-013: Goal {args.from_goal} discovered {args.type}: "
                       f"{goal['title']} \u2192 {args.asp}"),
           "date": today.isoformat()}
    return {"goal": goal, "add_goal_args": argv, "log_row": row,
            "premise_carry": premise_carry.strip() if premise_carry else None}, []


def _goal_id(out):
    """(id, status) from aspirations-add-goal.sh's reply, or (None, None) when it names none."""
    try:
        reply = json.loads(out)
    except ValueError:
        return None, None
    if not isinstance(reply, dict):
        return None, None
    gid = reply.get("id") or reply.get("goal_id")  # goal record, or an older daemon's ack
    if not isinstance(gid, str) or not gid.strip():
        return None, None
    status = reply.get("status")
    return gid, status if isinstance(status, str) else None


def _wire_premise_edge(premise_id, new_gid, args, runner, err, report):
    """Add the new goal to the origin's blocked_by and append a progress note.

    Called after a successful filing when the judged goal carried premise_carry.
    Failures here are advisory (the filing already landed); they are reported but
    do not change the exit code."""
    # 1. Read the origin's current blocked_by so we APPEND, not replace.
    rc_r, out_r, stderr_r = runner("aspirations-query.sh",
                                    ["--goal-field", "blocked_by", premise_id, "--full"],
                                    stdin="")
    existing = []
    if rc_r == 0:
        try:
            rows = json.loads(out_r)
            if isinstance(rows, list) and rows:
                bb = rows[0].get("blocked_by", [])
                if isinstance(bb, list):
                    existing = [x for x in bb if isinstance(x, str)]
        except (ValueError, IndexError, TypeError):
            pass
    # 2. Append the new goal id (dedup).
    merged = existing + [new_gid] if new_gid not in existing else existing
    if merged != existing:
        rc, out, stderr_out = runner("aspirations-update-goal.sh",
                                      [premise_id, "blocked_by", json.dumps(merged)],
                                      stdin="")
        if rc != 0:
            err.write(stderr_out)
            report["premise_edge"] = f"failed (rc={rc}): {stderr_out.strip()[:120]}"
            return
    # 3. Append a progress note to the origin naming the filed goal.
    note = (f"premise_carry wired: {new_gid} filed from {args.from_goal} carries a defer "
            f"premise of this goal; added to blocked_by so the chain can boost it.")
    rc2, _, stderr2 = runner("goal-field-append.sh",
                              ["--source", args.source, premise_id, "progress_note",
                               f"premise-{new_gid}", note],
                              stdin="")
    if rc2 != 0:
        err.write(stderr2)
        report["premise_note"] = f"failed (rc={rc2}): {stderr2.strip()[:120]}"
    else:
        report["premise_edge"] = "ok"


def execute(plan, args, runner=run_wrapper, err=sys.stderr):
    """File, then log. Returns (rc, report)."""
    goal = plan["goal"]
    report = {"asp": args.asp, "title": goal["title"], "priority": goal["priority"],
              "origin_signal": goal["origin_signal"]}
    rc, out, gerr = runner("aspirations-add-goal.sh", plan["add_goal_args"],
                           json.dumps(goal, ensure_ascii=False))
    if gerr:
        err.write(gerr)  # warnings and refusals, word for word
    if rc != 0 and "WRITE OUTCOME UNKNOWN" in gerr:  # _runtime.sh _rt_write_unknown: no reply
        report.update(result="unconfirmed", goal_id="unknown", add_goal_rc=rc, log="not written",
                      why=("the filing got no reply and may still land: do not file it again in "
                           "this turn; look later for a goal with this origin_signal"))
        return RC_UNCONFIRMED, report
    if rc != 0:
        report.update(result="add-goal-refused", add_goal_rc=rc, log="not written",
                      why="aspirations-add-goal.sh refused; its own words are on stderr")
        if out.strip():
            report["add_goal_stdout"] = out
        return rc, report
    gid, status = _goal_id(out)
    if gid is None:
        report.update(result="unconfirmed", goal_id="unknown", add_goal_rc=0,
                      add_goal_stdout=out, log="not written",
                      why=("aspirations-add-goal.sh exited 0 but its reply names no goal id, so "
                           "the filing cannot be confirmed; read the queue before filing again"))
        return RC_UNCONFIRMED, report
    report.update(result="filed", goal_id=gid, status=status)
    # premise_carry wiring: add the new goal to the origin's blocked_by and append a
    # progress note so the origin's chain can see and boost this dependent.
    premise = plan.get("premise_carry")
    if premise:
        _wire_premise_edge(premise, gid, args, runner, err, report)
    rc, out, lerr = runner("evolution-log-append.sh", [],
                           json.dumps(plan["log_row"], ensure_ascii=False))
    if rc == 0:
        report["log"] = "ok"
    else:
        if lerr:
            err.write(lerr)
        report.update(log="failed", log_rc=rc, log_row=plan["log_row"],
                      why=("the goal is filed (do not re-file); the spark row did not land: "
                           "pipe log_row to evolution-log-append.sh by hand"))
    return RC_OK, report


def parse_args(argv):
    p = argparse.ArgumentParser(prog="work-discovery-file.sh", description=(
        "File one sq-013 discovery: add the fixed fields and the origin lookup to the judged "
        "goal on stdin, file it through aspirations-add-goal.sh and write the spark row. Exit 0 "
        "filed, 2 refused (nothing written), 4 filing unconfirmed (no row), else "
        "aspirations-add-goal.sh's own exit code."))
    p.add_argument("--asp", required=True, help="target aspiration (handler step 2)")
    p.add_argument("--source", required=True, choices=("world", "agent"))
    p.add_argument("--from-goal", required=True, help="the completed goal that fired sq-013")
    p.add_argument("--type", required=True, help="the discovery type (handler step 1)")
    p.add_argument("--tag", required=True,
                   help="origin_signal tag, typically g-NNN-NN-<short-tag> or the work's identifier")
    p.add_argument("--origin-kind", choices=KINDS,
                   help="the table's second choice for this type (default: its first)")
    p.add_argument("--priority", choices=PRIORITIES, default="MEDIUM",
                   help="default MEDIUM, which parks the goal until it is needed. " + HIGH_MEANS)
    for flag in OVERRIDES:
        p.add_argument(flag, metavar="REASON", help="passed to aspirations-add-goal.sh unchanged")
    p.add_argument("--dry-run", action="store_true",
                   help="print the goal and the row it would write; call nothing")
    return p.parse_args(argv)


def main(argv=None, stdin=None, runner=run_wrapper, today=None, err=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    err = err or sys.stderr
    raw = sys.stdin.read() if stdin is None else stdin
    try:
        judged = json.loads(raw)
    except ValueError as exc:
        print(json.dumps({"result": "refused", "errors": [f"stdin is not JSON: {exc}"]}))
        return RC_REFUSED
    today = today or datetime.now(timezone.utc).date()
    plan, errors = build(judged, args, today)
    if errors:
        print(json.dumps({"result": "refused", "errors": errors}, indent=2, ensure_ascii=False))
        return RC_REFUSED
    if args.dry_run:
        plan["result"] = "dry-run"
        print(json.dumps(plan, indent=2, ensure_ascii=False))
        return RC_OK
    rc, report = execute(plan, args, runner, err)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
