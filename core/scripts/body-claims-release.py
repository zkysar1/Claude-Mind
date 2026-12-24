#!/usr/bin/env python3
"""Release everything a stopping worker Body holds, then read back zero.

Called from the worker branch of /stop BEFORE the learning relay and the close,
so a stopped Body's goals go back to the fleet at once instead of staying
locked until the 4h claim lease expires or a reducer sweep notices them.
With --standing-only it runs the board leg alone: the park sequence's first
park and the reducer's graceful stop (D3.8) call it that way, because a parked
or stopped session can no longer answer a board commitment, while a park keeps
its goal claims to resume them.
D3.8 adds --run-end. In a home (a Mind with a body, body_manners.body_present())
the run IS the session: the next Start is a new session, and a goal the ended one
still claims is offered to nobody (g-374-17727: a home's second Start spent no
minute on its subject). So there --run-end turns the board leg back into the full
release, of this SID's claims only. The session gives back its own claims, which
is the proof that they are over; a claim any other session holds is never read.
On a fleet agent --run-end changes nothing.

WHAT IT RELEASES, AND THROUGH WHICH EXISTING WRITER (no new write path)
----------------------------------------------------------------------
  goal claims   every goal whose raw ``claimed_by_sid`` is this SID, from the
                world AND agent queues (aspirations-query.sh is union-only).
                Each goes through aspirations-release.sh, which also clears
                that goal's in_flight / in_flight_bodies row and its
                iteration-checkpoint anchor, all goal-conditional.
  team-state    worker_close_in_flight_clear.py, the SAME helper the
                stop-hook runs at a genuine close: this SID's in_flight_bodies
                row unconditionally (it is keyed by this SID, so it is ours),
                the agent-keyed in_flight row only when this SID claimed its
                goal. Running it here covers the row whose goal is already
                terminal: there is no claim left to release, so the release
                loop never reaches it, and the row keeps reading busy.
  board         FIRST, the world's `body-standing-release` hook slot
                (core/config/conventions/domain-hooks.md). A session can leave
                a promise on a shared board that only a live session can
                honour, and the fleet waits it out when nobody answers. The
                slot gives back what THIS session posted; core knows nothing of
                the board's vocabulary and only reads the slot's verdict. No
                slot is a designed no-op (`no-slot`). WORLD_DIR unresolved is an
                error, never `no-slot` (guard-2822: "could not look" is not
                "nothing here").
  open runs     a run this session opened and cannot end is not given back: the
                slot names it in `open_runs`. For each one whose goal this
                session holds, one line goes onto that goal's progress_note
                BEFORE the claim is released, so the next holder ends that run
                first (g-378-17250; `run_notes` in the verdict).
  releases      each released WORLD goal gets its matching release post
                (guard-1610): typed release, tagged with the goal id, sent with
                this SID, so goal-pickup-coordination-check.py pairs it with
                this session's own claim post and no other. An agent-queue goal
                is private and gets no post, and a goal already terminal is not
                announced as back in the queue. aspirations-release.sh posts a
                release itself (g-306-794), so it is called with --no-announce
                here: this script's post says more, and a failed one is residue.

WHAT IT LEAVES, ON PURPOSE
--------------------------
  unit leases   (unit-claim.sh) mark an ARTIFACT in flight, e.g. the open PR
                for one unit of a multi-unit goal, and that artifact outlives
                the session. Releasing the lease at stop reopens the
                duplicate-unit race it exists to close, and the lease expires
                on its own after multi_agent.claim_timeout_hours.

NO --reason ON THE RELEASE. release_negatives records the boxes that tried a
goal and could NOT run it there; a stop is not that signal, and writing one
would tell every later reader this box failed.

VERDICTS (one JSON object on stdout; the exit code carries the same answer)
  nothing-held  0  nothing to release, and the read-back is clean
  released      0  released N, and the read-back is clean
  dry-run       0  --dry-run: lists what would be released, changes nothing
                   (the slot runs with --dry-run too)
  residue       1  something may still be held, and it is listed: still_claimed,
                   body_row, unannounced (a world release whose post failed), or
                   a `standing` verdict that is not clean (the slot's own
                   residue, or a slot that could not answer)
  error         2  the claim query could not run. UNREADABLE IS NOT EMPTY: a
                   query that failed never reports nothing-held, because that
                   is the one answer that would end the stop's release check.
                   With --standing-only: the slot could not answer.

Usage:
    py -3 core/scripts/body-claims-release.py --agent <name> --sid <sid> [--dry-run] [--standing-only [--run-end]]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402
from _paths import WORLD_DIR  # noqa: E402
import body_manners  # noqa: E402

# The world's hook slot (core/config/conventions/domain-hooks.md). Core never
# names what the slot gives back: it runs the slot and reads its verdict.
STANDING_SLOT = "scripts/body-standing-release.py"
STANDING_TIMEOUT_S = 240
STANDING_VERDICTS = ("nothing-held", "released", "dry-run", "residue", "error")
STANDING_CLEAN = ("no-slot", "nothing-held", "released", "dry-run")
# A goal in one of these is not back in the queue, so its release is not announced.
TERMINAL = ("completed", "skipped", "expired", "superseded", "decomposed")


class QueryError(RuntimeError):
    """The claim query did not return a readable answer."""


def _env(agent: str, sid: str) -> Dict[str, str]:
    env = dict(os.environ)
    env["MIND_AGENT"] = agent
    env["MIND_SID"] = sid
    return env


def query_claims(agent: str, sid: str) -> List[Dict[str, Any]]:
    """Goals whose raw record carries claimed_by_sid == sid, any status."""
    proc = subprocess.run(
        bash_cmd(SCRIPTS / "aspirations-query.sh",
                 "--goal-field", "claimed_by_sid", sid, "--full"),
        capture_output=True, text=True, env=_env(agent, sid))
    if proc.returncode != 0:
        raise QueryError(f"aspirations-query.sh rc={proc.returncode}: "
                         f"{proc.stderr.strip()[-300:]}")
    try:
        rows = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise QueryError(f"aspirations-query.sh output is not JSON "
                         f"({len(proc.stdout)} bytes): {e}")
    if not isinstance(rows, list):
        raise QueryError(f"aspirations-query.sh returned {type(rows).__name__}, "
                         f"expected a list: {proc.stdout[:200]}")
    held = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        gid = r.get("goal_id") or r.get("id")
        if gid:
            held.append({"goal_id": gid, "source": r.get("source") or "world",
                         "status": r.get("status"),
                         "title": (r.get("title") or "")[:80]})
    return held


def release_goal(agent: str, sid: str, goal_id: str, source: str) -> Dict[str, Any]:
    proc = subprocess.run(
        bash_cmd(SCRIPTS / "aspirations-release.sh", goal_id, "--source", source,
                 "--no-announce"),
        capture_output=True, text=True, env=_env(agent, sid))
    out = {"goal_id": goal_id, "source": source, "rc": proc.returncode}
    if proc.returncode != 0:
        out["stderr"] = proc.stderr.strip()[-300:]
    return out


def clear_rows(agent: str, sid: str) -> Dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "worker_close_in_flight_clear.py"),
         "--agent", agent, "--sid", sid],
        capture_output=True, text=True, env=_env(agent, sid))
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"verdict": "unparseable", "rc": proc.returncode,
                "stderr": proc.stderr.strip()[-300:]}


def read_body_row(agent: str, sid: str) -> Any:
    """This SID's in_flight_bodies row: None when absent, the row when present.

    Raises QueryError when the read itself fails, so a broken read can never
    pass for an absent row.
    """
    proc = subprocess.run(
        bash_cmd(SCRIPTS / "team-state-read.sh", "--field",
                 f"agent_status.{agent}.in_flight_bodies.{sid}", "--json"),
        capture_output=True, text=True, env=_env(agent, sid))
    if proc.returncode != 0:
        raise QueryError(f"team-state-read.sh rc={proc.returncode}: "
                         f"{proc.stderr.strip()[-300:]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise QueryError(f"team-state-read.sh output is not JSON: {e}")


def announce_release(agent: str, sid: str, goal_id: str, *,
                     rt: Any = None) -> Dict[str, Any]:
    """Post the matching release for one world goal (guard-1610).

    The post is typed release with the goal id in its tags, and it is sent with
    this SID in X-Mind-Sid, so supersede_released_claims pairs it with this
    session's own claim and no other: a reducer or another Body of the same
    agent keeps its claim. The text must never carry the stranded-claim sweep's
    signature, which widens that pairing to every session of the agent.

    Fail-open: the queue write has already landed. A failed post comes back as
    posted=False with the error, and release_all reports it as residue.
    """
    text = (f"RELEASING {goal_id} -- the Body of {agent} in session {sid[:8]} "
            "stopped on its box and gave back its claim, so the goal is back in "
            "the world queue. Any agent may claim it now; read the goal's notes "
            "and its board thread first.")
    try:
        if rt is None:
            import _rt as rt  # lazy: tests inject a fake
        resp = rt.rt_call("POST", "/v1/board/post",
                          query={"channel": "coordination", "author": agent,
                                 "type": "release", "tags": f"{goal_id},{agent}"},
                          body=text,
                          headers={"X-Mind-Agent": agent, "X-Mind-Sid": sid})
        mid = json.loads(resp).get("id")
    except Exception as e:  # noqa: BLE001 -- reported on the record, never swallowed
        return {"goal_id": goal_id, "posted": False, "error": str(e)[:300]}
    if not mid:
        return {"goal_id": goal_id, "posted": False,
                "error": f"no message id in the reply: {str(resp)[:200]}"}
    return {"goal_id": goal_id, "posted": True, "id": mid}


def note_open_run(agent: str, sid: str, goal_id: str, source: str,
                  run: Dict[str, Any]) -> Dict[str, Any]:
    """Leave the next holder one line on a run of this goal that outlives the session."""
    post = str(run.get("post") or "unnamed")
    text = (f"OPEN RUN, left by the Body of {agent} in session {sid[:8]}, which stopped on its box: "
            f"{post} ({run.get('why') or 'no end on the board'}). Next holder: end that run first.")
    proc = subprocess.run(
        bash_cmd(SCRIPTS / "goal-field-append.sh", "--source", source, goal_id,
                 "progress_note", f"open-run-{post}", text),
        capture_output=True, text=True, env=_env(agent, sid))
    out = {"goal_id": goal_id, "post": post, "rc": proc.returncode}
    if proc.returncode != 0:
        out["stderr"] = proc.stderr.strip()[-300:]
    return out


def standing_hook(world: Optional[Path] = None) -> Optional[Path]:
    """The world's body-standing-release slot file, or None when it is absent."""
    p = Path(world or WORLD_DIR) / STANDING_SLOT
    return p if p.is_file() else None


def release_standing(agent: str, sid: str, *, dry_run: bool = False) -> Dict[str, Any]:
    """Run the world's body-standing-release slot and return its verdict.

    The slot's LAST stdout line is one JSON object whose verdict is one of
    STANDING_VERDICTS. Anything else (no line, not JSON, an unknown verdict, a
    launch failure, no answer within STANDING_TIMEOUT_S) is an error, never a
    clean answer.
    """
    if WORLD_DIR is None:
        return {"verdict": "error", "stage": "slot",
                "detail": "WORLD_DIR unresolved: the slot could not be looked for"}
    hook = standing_hook()
    if hook is None:
        return {"verdict": "no-slot"}
    cmd = [sys.executable, str(hook), "--agent", agent, "--sid", sid]
    if dry_run:
        cmd.append("--dry-run")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              env=_env(agent, sid), timeout=STANDING_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return {"verdict": "error", "stage": "timeout",
                "detail": f"no verdict within {STANDING_TIMEOUT_S}s"}
    except OSError as e:
        return {"verdict": "error", "stage": "launch", "detail": str(e)[:300]}
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    try:
        doc = json.loads(lines[-1]) if lines else None
    except json.JSONDecodeError:
        doc = None
    if not isinstance(doc, dict) or doc.get("verdict") not in STANDING_VERDICTS:
        return {"verdict": "error", "stage": "unparseable", "rc": proc.returncode,
                "stdout_tail": proc.stdout[-300:], "stderr": proc.stderr.strip()[-300:]}
    doc["rc"] = proc.returncode
    return doc


def release_all(agent: str, sid: str, *,
                query: Callable[[str, str], List[Dict[str, Any]]] = query_claims,
                release: Callable[..., Dict[str, Any]] = release_goal,
                clear: Callable[[str, str], Dict[str, Any]] = clear_rows,
                read_row: Callable[[str, str], Any] = read_body_row,
                announce: Callable[[str, str, str], Dict[str, Any]] = announce_release,
                standing: Callable[..., Dict[str, Any]] = release_standing,
                note: Callable[..., Dict[str, Any]] = note_open_run,
                dry_run: bool = False,
                standing_only: bool = False) -> Dict[str, Any]:
    """Pure decision logic; the seven I/O legs are injectable for tests.

    The board leg runs FIRST: a board commitment can stall the fleet within
    minutes, while a held claim waits out a lease of hours.
    """
    board = standing(agent, sid, dry_run=dry_run)
    if standing_only:
        verdict = {"no-slot": "nothing-held"}.get(board.get("verdict"),
                                                  board.get("verdict"))
        return {"verdict": verdict if verdict in EXIT else "error", "standing": board}

    try:
        held = query(agent, sid)
    except QueryError as e:
        return {"verdict": "error", "stage": "query", "detail": str(e),
                "standing": board}
    if dry_run:
        return {"verdict": "dry-run", "would_release": held, "standing": board}

    run_notes = [note(agent, sid, h["goal_id"], h["source"], r)
                 for r in board.get("open_runs") or [] for h in held
                 if h["goal_id"] == r.get("goal") and h.get("status") not in TERMINAL]
    released = [release(agent, sid, h["goal_id"], h["source"]) for h in held]
    announced = [announce(agent, sid, h["goal_id"])
                 for h, r in zip(held, released)
                 if r.get("rc") == 0 and h["source"] == "world"
                 and h.get("status") not in TERMINAL]
    rows = clear(agent, sid)

    try:
        after = query(agent, sid)
        row = read_row(agent, sid)
    except QueryError as e:
        return {"verdict": "error", "stage": "read-back", "detail": str(e),
                "released": released, "announced": announced, "rows": rows,
                "run_notes": run_notes, "standing": board}

    out = {"released": released, "announced": announced, "rows": rows,
           "run_notes": run_notes, "standing": board}
    unannounced = [a["goal_id"] for a in announced if not a.get("posted")]
    if after or row is not None or unannounced or board.get("verdict") not in STANDING_CLEAN:
        out.update(verdict="residue",
                   still_claimed=[a["goal_id"] for a in after],
                   body_row=row, unannounced=unannounced)
        return out
    out["verdict"] = ("released" if held or board.get("verdict") == "released"
                      else "nothing-held")
    return out


EXIT = {"nothing-held": 0, "released": 0, "dry-run": 0, "residue": 1, "error": 2}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--agent", required=True)
    ap.add_argument("--sid", required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--standing-only", action="store_true",
                    help="run the board leg alone: goal claims and team-state rows stay")
    ap.add_argument("--run-end", action="store_true",
                    help="with --standing-only, at the end of a run: in a Mind with a body "
                         "this session's goal claims are released too")
    args = ap.parse_args(argv)
    if not args.sid.strip():
        print(json.dumps({"verdict": "error", "stage": "args",
                          "detail": "--sid is empty"}))
        return 2
    result = release_all(args.agent, args.sid.strip(), dry_run=args.dry_run,
                         standing_only=args.standing_only
                         and not (args.run_end and body_manners.body_present()))
    print(json.dumps(result))
    return EXIT[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
