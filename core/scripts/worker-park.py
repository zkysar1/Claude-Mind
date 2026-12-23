#!/usr/bin/env python3
"""A worker Body's park, in one call (worker-loop-rare-branches.md, THE PARK SEQUENCE and
"Park awaiting supply").

  reducer-gone  Phase 0.5's poll returned rc 1: the reducer is gone.
  supply-gap    Phase 1 found no eligible goal. Run the park-time supply promote
                (precheck-eval.sh pipeline-depth --apply --worker-census ...) first:
                        a promote means do not park, so it stays with the caller.

In order, each step's rules in code:
  0. supply-gap only: body-manifest.py park-expired. rc 0 = parked past the 60 h cap
     (PARK_MAX_HOURS) → the GENUINE close: stop-reason-record --path worker-park-expired
     (it reaches a human, by design), touch sessions/<sid>/body-closing so the stop hook
     marks this Body closed-pending-merge, verdict closing (exit 3). Any other rc is
     never read as expired (the probe's safe direction).
  1. body-manifest.py park (--cause reducer-gone, or --supply-gap with a --decline
     GOAL=REASON for every row of the latest walk, released ones too). `parked` = first
     park; `already-parked` = idempotent re-park, original parked_at kept. EXIT 5 =
     refused, nothing parked: its stderr names every open row (claim one or decline it).
     EXIT 6 = reducer-live: the reducer is back, nothing parked, post/record/arm nothing,
     run worker-cycle-preamble.sh. Both stop here with the park's own exit code.
  2. reducer-gone and first park only: the board post (tags reducer-stall,body-parked). A
     supply-gap park posts its own (`park-post:`); a FAILED one prints the line to post.
  3. first park only: body-claims-release.py --standing-only gives back this session's
     board promises (a parked Body re-polls hourly and cannot answer one in time). Goal
     claims stay. Fail-open.
  4. parked or already-parked: stop-reason-record --path worker-body-parked. NOT optional:
     without it the fleet sweeper emails the user this box is DEAD.
  5. recovery_yank.py check: rc 0 = recovery-gate.sh demoted the reducer, no user did
     (g-357-51). escalate is true once per yank (escalated_before false).
  6. reducer-gone first park only: the rejoin-wait command (the park's `park-waiter:` line)
     for the model to launch in the background, so the reducer's return wakes this Body.

Fail-open: a failed post or release never blocks the park. The model keeps: notifying the
user on escalate (then `recovery_yank.py check --mark-escalated`), launching the waiter,
the 3600 s ScheduleWakeup as the LAST call, and every decline judgement.

Prints the steps' text, then one JSON line. Exit 0 parked / already-parked, 3 closing,
5 refused, 6 reducer-live, 1 when the park call itself failed, 2 on bad arguments.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


def _run(script: str, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    cmd = [sys.executable, str(SCRIPT_DIR / script), *args] if script.endswith(".py") \
        else bash_cmd(SCRIPT_DIR / script, *args)
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=600)


def _call(run, script, *args, stdin=None):
    try:
        p = run(script, *args, stdin=stdin)
        return p.returncode, p.stdout or "", (p.stderr or "").strip()
    except Exception as exc:  # noqa: BLE001
        return None, "", str(exc)[:300]


def park(cause: str, reason: str, sid: str, agent: str, declines=(), run=None,
         session_dir=None) -> tuple[dict, list[str], int]:
    run = run or _run
    say: list[str] = []
    out: dict = {"cause": cause, "errors": []}
    ids = ("--sid", sid, "--agent", agent)

    if cause == "supply-gap":
        rc, so, se = _call(run, "body-manifest.py", "park-expired", *ids)
        out["park_expired"] = rc
        if rc == 0:
            rrc, _, rse = _call(run, "stop-reason-record.py", "--path", "worker-park-expired",
                                "--reason", f"parked past the cap (no reducer / no supply): {reason}",
                                "--agent", agent)
            out["stop_reason"] = "recorded" if rrc == 0 else f"failed: {rse[:200]}"
            try:
                Path(session_dir).mkdir(parents=True, exist_ok=True)
                (Path(session_dir) / "body-closing").touch()
                out["body_closing"] = "written"
            except Exception as exc:  # noqa: BLE001
                out["body_closing"] = f"failed: {exc}"
                out["errors"].append(f"body-closing: {exc}")
            return {**out, "verdict": "closing"}, say, 3
        if rc not in (1,):
            out["errors"].append(f"park-expired rc={rc}: {se[:200]}")

    args = ["park", *ids]
    if cause == "reducer-gone":
        args += ["--cause", "reducer-gone"]
    else:
        args.append("--supply-gap")
        for d in declines:
            args += ["--decline", d]
    rc, so, se = _call(run, "body-manifest.py", *args)
    lines = so.splitlines()
    verdict = lines[0].strip() if lines else ""
    if rc in (5, 6) or verdict in ("refused", "reducer-live"):
        say += [ln for ln in lines[1:] if ln.strip()]
        if se:
            say.append(se)
        return {**out, "verdict": verdict or ("refused" if rc == 5 else "reducer-live")}, say, rc or 1
    if verdict not in ("parked", "already-parked"):
        out["errors"].append(f"park rc={rc}: {(se or so)[:300]}")
        return {**out, "verdict": "park_failed"}, say, 1
    first = verdict == "parked"
    out.update(verdict=verdict, first_park=first)
    waiter = next((ln[len("park-waiter: "):] for ln in lines if ln.startswith("park-waiter: ")), None)
    say += [ln for ln in lines[1:] if ln.strip() and not ln.startswith("park-waiter: ")]
    if any(ln.startswith("park-post:") for ln in lines):
        out["post"] = next(ln for ln in lines if ln.startswith("park-post:"))[len("park-post: "):]

    if first and cause == "reducer-gone":
        prc, pso, pse = _call(run, "board-post.sh", "--channel", "coordination", "--type", "finding",
                              "--tags", "reducer-stall,body-parked",
                              stdin=f"{reason}, this Body PARKED awaiting reducer (re-poll on the park orbit)")
        out["post"] = pso.strip()[-120:] if prc == 0 else f"failed: {pse[:200]}"
    if first:
        rrc, rso, rse = _call(run, "body-claims-release.py", "--agent", agent, "--sid", sid,
                              "--standing-only")
        out["standing_release"] = rso.strip()[-300:] if rrc == 0 else f"failed (rc={rrc}): {rse[:200]}"

    rrc, _, rse = _call(run, "stop-reason-record.py", "--path", "worker-body-parked",
                        "--reason", reason, "--agent", agent)
    out["stop_reason"] = "recorded" if rrc == 0 else f"failed: {rse[:200]}"
    if rrc != 0:
        out["errors"].append("stop-reason-record failed: the fleet sweeper may report this box DEAD")

    yrc, yso, yse = _call(run, "recovery_yank.py", "check", "--agent", agent, "--json")
    try:
        yank = json.loads(yso) if yso.strip() else {}
    except ValueError:
        yank = {}
    out["recovery_yank"] = {"rc": yrc, "verdict": yank.get("verdict"),
                            "escalated_before": yank.get("escalated_before")}
    out["escalate"] = yrc == 0 and yank.get("escalated_before") is False

    if first and cause == "reducer-gone":
        out["waiter_cmd"] = waiter or (f"py -3 core/scripts/body-manifest.py rejoin-wait "
                                       f"--sid \"{sid}\" --agent \"{agent}\"")
    out["wakeup"] = {"delaySeconds": 3600, "reason": "park re-poll"}
    return out, say, 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cause", choices=["reducer-gone", "supply-gap"])
    ap.add_argument("--reason", required=True, help="the poll's reason field, or the walk's census line")
    ap.add_argument("--decline", action="append", default=[], metavar="GOAL=REASON")
    ap.add_argument("--sid", default=os.environ.get("MIND_SID"))
    ap.add_argument("--agent", default=os.environ.get("MIND_AGENT"))
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if not args.sid or not args.agent:
        print("worker-park: --sid and --agent (or MIND_SID / MIND_AGENT) are required", file=sys.stderr)
        return 2
    if args.decline and args.cause != "supply-gap":
        print("worker-park: --decline applies only to a supply-gap park", file=sys.stderr)
        return 2
    from _paths import agent_session_dir
    out, say, rc = park(args.cause, args.reason, args.sid, args.agent, args.decline,
                        session_dir=agent_session_dir(args.agent, args.sid))
    for line in say:
        print(line)
    print(json.dumps(out, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
