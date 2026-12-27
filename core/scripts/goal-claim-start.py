#!/usr/bin/env python3
"""The calls around the claim in loop digest Phase 4, as two subcommands.

The claim itself stays the model's OWN visible call (g-115-2345: a silenced 409 let
an agent execute a partner's goal for a whole phase). This does the bookkeeping on
either side of it.

  pre   before the claim. Takes --source as the selector wrote it: world, agent, or
        cross-agent:<owner>, which it splits into agent plus the owner (an explicit
        --cross-agent-owner that disagrees exits 2). First runs the partner in_flight
        check (partner-held-goals.sh check, given cross-agent:<owner> so it can scope
        partners): held gives partner_held with holder and surface, and no probe.
        An unreadable check gives partner_unread, and no probe: "cannot tell" is not
        "free", so the goal is not claimed. The reason goes in partner_check_error and on
        stderr. (The selection hint, partner-held-goals.sh filter, still keeps every goal
        on an unreadable state: a broken read must not freeze selection.)
        Otherwise runs goal-pickup-coordination-check.sh
        (with --cross-agent-owner on a cross-agent goal, g-115-5570; omitting it
        disables the only race that lane still catches) and reads it:
          claim              race_risk is false.
          yield_board_claim  race_risk with a board_partner_activity "claim" entry: a
                             partner's claim is live on another box though the shared
                             store shows unclaimed (the g-115-1876 collision shape).
          review_overlap     race_risk without one: read the overlapping commits or
                             board completion. Shipped → mark the goal completed
                             (superseded); still open → claim. The probe is ADVISORY.
        It also passes on shipped_verdict and shipped_obliges (has THIS goal's own
        work already shipped?). An unreadable probe is reported and gives claim:
        the probe is fail-open by design. Exit 0 on claim, 3 otherwise, 2 on a bad
        --source.

  post  after a claim the model has read as held (no error field, claimed_by is
        self). Writes, in this order, the phase-start phase-4-execute diary marker
        and the team-state in_flight row. The marker MUST post-date claimed_at, so
        the stranded-claim sweep keeps a paused-but-working goal and releases an
        autocompact orphan (g-115-1371, rb-1533). The in_flight stamp is redundant
        with the claim's own effects on rc 0 but idempotent, and the only stamp on a
        branch where the claim did not return rc 0 (g-115-3199). With --need-record
        (the claim reply lacked verification or description) it returns both from
        the per-goal query, in place of reading the whole active queue (~127 KB,
        g-115-4323). Exit 0, or 3 when a write or the record read failed.
        With --execute-protocol it then runs the next fixed call, Phase 4's loader
        load-execute-protocol.sh, and adds execute_protocol: the path it printed
        (the digest is not in this session's context), "" when it exited 0 printing
        nothing (already in context), or "failed: rc N: <stderr tail>". A failed
        loader is never read as "in context", is not an error and never changes the
        exit code: the digest then runs the loader by hand.

Judgement stays with the model: reading overlapping commits, the supersede call,
parsing the claim reply, and the abort journal line with LOOP_CONTINUE.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))


def _run(script: str, *args: str) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=600)


def split_source(source: str, owner: str | None) -> tuple[str, str | None]:
    """(probe source, owner) from world | agent | cross-agent:<owner>; ValueError if bad."""
    if source.startswith("cross-agent:"):
        named = source[len("cross-agent:"):]
        if not named:
            raise ValueError("--source cross-agent: names no owner")
        if owner and owner != named:
            raise ValueError("--source %s disagrees with --cross-agent-owner %s" % (source, owner))
        return "agent", named
    if source not in ("world", "agent"):
        raise ValueError("--source must be world, agent or cross-agent:<owner>, not %r" % source)
    return source, owner


def partner_check(goal_id: str, source: str, owner: str | None, run) -> dict:
    """partner-held-goals.sh check; raises RuntimeError when it cannot be read."""
    raw = "cross-agent:%s" % owner if source == "agent" and owner else source
    try:
        proc = run("partner-held-goals.sh", "check", "--goal-id", goal_id, "--source", raw)
        res = json.loads(proc.stdout)
    except Exception as exc:  # noqa: BLE001 - reported below as unread
        raise RuntimeError("partner-held-goals.sh: %s" % str(exc)[:200]) from exc
    if proc.returncode != 0:
        raise RuntimeError("partner-held-goals.sh exit %s: %s"
                           % (proc.returncode, (proc.stderr or "").strip()[-200:]))
    if not isinstance(res, dict):
        raise RuntimeError("partner-held-goals.sh: reply is not an object")
    if res.get("error"):
        raise RuntimeError(str(res["error"])[:200])
    if not isinstance(res.get("held"), bool):
        raise RuntimeError("partner-held-goals.sh: reply has no boolean held")
    return res


def pre(goal_id: str, source: str, owner: str | None, run=None) -> dict:
    run = run or _run
    source, owner = split_source(source, owner)
    try:
        held = partner_check(goal_id, source, owner, run)
    except RuntimeError as exc:
        return {"verdict": "partner_unread", "goal_id": goal_id,
                "partner_check_error": str(exc)}
    if held["held"]:
        return {"verdict": "partner_held", "goal_id": goal_id,
                "holder": held.get("holder"), "surface": held.get("surface")}
    return _probe(goal_id, source, owner, run)


def _probe(goal_id: str, source: str, owner: str | None, run) -> dict:
    args = ["--goal-id", goal_id, "--source", source, "--output", "json"]
    if owner:
        args += ["--cross-agent-owner", owner]
    try:
        proc = run("goal-pickup-coordination-check.sh", *args)
        probe = json.loads(proc.stdout)
        if not isinstance(probe, dict):
            raise ValueError("not an object")
    except Exception as exc:  # noqa: BLE001 - the probe is advisory and fail-open
        return {"verdict": "claim", "goal_id": goal_id, "probe_error": str(exc)[:300]}
    board = [b for b in probe.get("board_partner_activity") or [] if isinstance(b, dict)]
    if not probe.get("race_risk"):
        verdict = "claim"
    elif any(b.get("kind") == "claim" for b in board):
        verdict = "yield_board_claim"
    else:
        verdict = "review_overlap"
    out = {"verdict": verdict, "goal_id": goal_id, "race_risk": bool(probe.get("race_risk")),
           "shipped_verdict": probe.get("shipped_verdict"),
           "shipped_obliges": probe.get("shipped_obliges")}
    if verdict != "claim":
        out["overlapping_commits"] = [
            {k: c.get(k) for k in ("short", "subject", "committed_goal_id", "repo") if c.get(k)}
            for c in probe.get("overlapping_commits") or [] if isinstance(c, dict)]
        out["matched_uncommitted"] = probe.get("matched_uncommitted") or []
        out["board_partner_activity"] = board
    return out


def _record(goal_id: str, run) -> tuple[dict | None, str | None]:
    try:
        proc = run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
        recs = json.loads(proc.stdout) if proc.returncode == 0 and proc.stdout.strip() else None
    except Exception as exc:  # noqa: BLE001
        return None, f"aspirations-query.sh: {exc}"
    live = [r for r in recs or [] if isinstance(r, dict) and r.get("status") != "superseded"] \
        if isinstance(recs, list) else []
    if len(live) != 1:
        return None, f"{len(live)} live records match {goal_id}"
    return live[0], None


def execute_protocol_step(run) -> str:
    """Phase 4's loader: the execute digest path, "" or "failed: rc N: ..."."""
    try:
        proc = run("load-execute-protocol.sh")
        rc, said, err = proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:  # noqa: BLE001 - named "failed", never raised
        rc, said, err = None, "", f"{type(exc).__name__}: {str(exc)[:300]}"
    return said if rc == 0 else f"failed: rc {rc}: {err[-300:]}"


def post(goal_id: str, title: str, agent: str, need_record: bool, run=None,
         execute_protocol: bool = False) -> dict:
    run = run or _run
    out: dict = {"goal_id": goal_id, "errors": []}
    steps = (("phase_start", "execution-diary.sh",
              ("phase-start", "phase-4-execute", "--goal", goal_id)),
             ("in_flight", "team-state-in-flight.sh",
              ("--agent", agent, "--goal-id", goal_id, "--title", title, "--phase", "4")))
    for name, script, args in steps:
        try:
            proc = run(script, *args)
            rc = proc.returncode
            err = proc.stderr.strip()[-300:]
        except Exception as exc:  # noqa: BLE001
            rc, err = None, str(exc)[:300]
        out[name] = "written" if rc == 0 else "failed"
        if rc != 0:
            out["errors"].append(f"{script} rc={rc}: {err}")
    if need_record:
        rec, err = _record(goal_id, run)
        if rec is None:
            out["errors"].append(err)
        else:
            out["verification"] = rec.get("verification")
            out["description"] = rec.get("description")
    if execute_protocol:
        out["execute_protocol"] = execute_protocol_step(run)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pre")
    p.add_argument("--goal-id", required=True)
    p.add_argument("--source", required=True, help="world, agent or cross-agent:<owner>")
    p.add_argument("--cross-agent-owner")
    q = sub.add_parser("post")
    q.add_argument("--goal-id", required=True)
    q.add_argument("--title", required=True)
    q.add_argument("--agent", required=True)
    q.add_argument("--need-record", action="store_true")
    q.add_argument("--execute-protocol", action="store_true")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if args.cmd == "pre":
        try:
            res = pre(args.goal_id, args.source, args.cross_agent_owner)
        except ValueError as exc:
            print("goal-claim-start: %s" % exc, file=sys.stderr)
            return 2
        if res.get("partner_check_error"):
            print("partner check: UNREAD (%s): do not claim" % res["partner_check_error"],
                  file=sys.stderr)
        print(json.dumps(res, indent=2))
        return 0 if res["verdict"] == "claim" else 3
    res = post(args.goal_id, args.title, args.agent, args.need_record,
               execute_protocol=args.execute_protocol)
    print(json.dumps(res, indent=2))
    return 3 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
