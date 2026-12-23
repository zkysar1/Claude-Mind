#!/usr/bin/env python3
"""respond-partner-refresh.py -- respond Step 4c: decide whether to refresh partner context, then do it.

  respond-partner-refresh.sh [--mentioned] [--every 10] [--no-stamp] [--json]

Fires when the model passes --mentioned (the user's message names a partner, coordination,
the board or team state: that judgement stays with the model), or when
assistant_turn_count has moved --every or more turns past last_partner_refresh_turn (a
missing marker counts as 0; a counter below the marker, i.e. reset by /encode-session,
fires). When it fires it prints one line per partner from team-state-read.sh --field
agent_status --json, each with liveness-check.sh's verdict (alive|dormant|unknown|retired:
only `dormant` means silent; stale is never evidence of death, see
check-team-state-before-silent.md), then the coordination board's last 2h, then stamps
last_partner_refresh_turn = assistant_turn_count via wm-set.sh unless --no-stamp (reader
mode makes no writes). Always exits 0 (2 on bad arguments): partner context is
supplementary and never blocks the answer.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
from _runtime_bash import bash_cmd  # noqa: E402

COUNTER, MARKER = "assistant_turn_count", "last_partner_refresh_turn"


def _run(script: str, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(bash_cmd(SCRIPTS / script, *args), input=stdin,
                              capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess([script], 124, "", str(e))


def _int_slot(run, slot: str):
    r = run("wm-read.sh", slot)
    if r.returncode:
        return None
    raw = (r.stdout or "").strip()
    try:
        val = json.loads(raw) if raw else None
    except ValueError:
        val = raw
    try:
        return int(val) if val is not None and str(val).strip() not in ("", "null") else None
    except (TypeError, ValueError):
        return None


def decide(mentioned: bool, counter, marker, every: int):
    if mentioned:
        return True, "mentioned"
    if counter is None:
        return False, "no turn count"
    mark = marker or 0
    if counter < mark:
        return True, "counter-reset"
    if counter - mark >= every:
        return True, "turns"
    return False, f"{counter - mark} of {every} turns since the last refresh"


def refresh(mentioned=False, every=10, stamp=True, run=_run, me: str | None = None) -> dict:
    me = (os.environ.get("MIND_AGENT") or os.environ.get("MIND_AGENT") or "") if me is None else me
    counter, marker = _int_slot(run, COUNTER), _int_slot(run, MARKER)
    fired, reason = decide(mentioned, counter, marker, every)
    out = {"fired": fired, "reason": reason, "turn_count": counter, "last_refresh_turn": marker,
           "partners": [], "board": [], "stamped": False, "errors": []}
    if not fired:
        return out
    ts = run("team-state-read.sh", "--field", "agent_status", "--json")
    status = {}
    if ts.returncode == 0:
        try:
            status = json.loads(ts.stdout) or {}
        except ValueError:
            out["errors"].append("team-state not JSON")
    else:
        out["errors"].append(f"team-state rc={ts.returncode}")
    for agent in sorted(status) if isinstance(status, dict) else []:
        if agent == me:
            continue
        row = status.get(agent) if isinstance(status.get(agent), dict) else {}
        lv = run("liveness-check.sh", "--agent", agent, "--json")
        try:
            v = json.loads(lv.stdout) if lv.returncode == 0 else {}
        except ValueError:
            v = {}
        flight = row.get("in_flight") if isinstance(row.get("in_flight"), dict) else {}
        out["partners"].append({
            "agent": agent, "verdict": v.get("verdict") or "unknown",
            "last_active_age_min": v.get("last_active_age_min"),
            "in_flight": flight.get("goal_id"), "phase": flight.get("phase")})
    bd = run("board-read.sh", "--channel", "coordination", "--since", "2h", "--json")
    if bd.returncode == 0:
        msgs = []
        for line in (bd.stdout or "").splitlines():   # JSONL: one message per line
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if isinstance(m, dict):
                msgs.append({"at": m.get("timestamp"), "author": m.get("author"),
                             "text": " ".join(str(m.get("text", "")).split())[:160]})
        out["board"] = msgs[-10:]
    else:
        out["errors"].append(f"board rc={bd.returncode}")
    if stamp and counter is not None:
        st = run("wm-set.sh", MARKER, stdin=str(counter))
        out["stamped"] = st.returncode == 0
        if st.returncode:
            out["errors"].append(f"stamp rc={st.returncode}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--mentioned", action="store_true")
    ap.add_argument("--every", type=int, default=10)
    ap.add_argument("--no-stamp", action="store_true")
    ap.add_argument("--json", action="store_true", help="print only the JSON")
    try:
        args = ap.parse_args(argv)
    except SystemExit:
        return 2
    out = refresh(args.mentioned, args.every, not args.no_stamp)
    if not args.json:
        if not out["fired"]:
            print(f"▸ partner refresh skipped ({out['reason']})")
        else:
            print(f"▸ partner refresh ({out['reason']})")
            for p in out["partners"]:
                age = f", last_active {p['last_active_age_min']}m ago" if p["last_active_age_min"] is not None else ""
                fl = f", in flight {p['in_flight']}" if p["in_flight"] else ""
                print(f"  {p['agent']}: {p['verdict']}{age}{fl}")
            for m in out["board"]:
                print(f"  [{m['at']}] {m['author']}: {m['text']}")
            for e in out["errors"]:
                print(f"  (not read: {e})")
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
