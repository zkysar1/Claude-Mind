#!/usr/bin/env python3
"""stop-bounded -- a host-ended run that compacted mid-stop finishes without consolidating ().

WHY. A run served by a host has a window: the host cuts the turn at its end. Measured
2026-12-08 on a DEV vessel: a budget ending ran the full graceful stop, whose skills are
about 200,000 characters. Three automatic compactions fell inside it, none of the skill
text came back, and each re-invocation restarted at the first phase: 134 model calls, cut
at the window with the spend ceiling passed. A compaction inside a served stop is the
evidence that the full ending does not fit this context, so from then on the stop loads
no further skill: this script writes the handoff and consolidation is left to a later
session. Working memory is not reset, so every queued item is still there.

BOUNDED needs both facts:
  1. SERVED: the process environment carries the host's ending address for this agent,
     ZAKCODE_RUN_STOP_MESSAGE="/stop <agent> ..." or ZAKCODE_RUN_STOP_AGENT=<agent>
     (the vessel's EnvironmentFile; every shell child inherits it). A session with neither
     is not served, so its stop is unchanged.
  2. COMPACTED: session/compact-checkpoint.yaml, which the PreCompact hook rewrites at
     every compaction, is newer than the start of this stop (stop-handoff-check's
     reference: the later of the checkpoint stamp and stop-target-mode's mtime).
Anything unreadable reads FULL: the ordinary stop is the default.

  check     print the verdict and why; write nothing
  handoff   BOUNDED: release this session's claims, write handoff.yaml unless this stop
            already has one, add a journal line. FULL: write nothing.
Exit 0 on either verdict; 3 when BOUNDED and this stop still has no handoff.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import stop_handoff_check as shc  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402
from typed_stop_arm import ending_agent  # noqa: E402

BOUNDED = "BOUNDED"
FULL = "FULL"
COMPACT_NAME = "compact-checkpoint.yaml"
MESSAGE_ENV = "ZAKCODE_RUN_STOP_MESSAGE"
AGENT_ENV = "ZAKCODE_RUN_STOP_AGENT"
RELEASE_STATUSES = "pending,in-progress,blocked"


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
    try:
        compacted = (session_dir / COMPACT_NAME).stat().st_mtime
    except OSError:
        return {"verdict": FULL, "reason": "no compaction recorded"}
    if compacted < ref["epoch"]:
        return {"verdict": FULL, "reason": "no compaction since this stop began"}
    return {"verdict": BOUNDED, "reason": "a compaction fell inside this served stop"}


def _handoff_fresh(session_dir: Path) -> bool:
    return shc.decide(shc.inspect_handoff(session_dir),
                      shc.resolve_reference(session_dir), None)["verdict"] == "fresh"


def _run(argv: List[str], stdin: Optional[str] = None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, input=stdin, capture_output=True, text=True,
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


def _session_number() -> int:
    try:
        from _paths import WORLD_DIR  # type: ignore
        meta = json.loads((Path(WORLD_DIR) / "aspirations-meta.json").read_text(encoding="utf-8"))
        return int(meta.get("session_count") or 0)
    except Exception:  # noqa: BLE001 -- a missing counter must not cost the handoff
        return 0


def _goals_completed(session_dir: Path) -> int:
    try:
        import yaml  # type: ignore
        wm = yaml.safe_load((session_dir / "working-memory.yaml").read_text(encoding="utf-8"))
        return int(((wm or {}).get("slots") or {}).get("loop_state", {}).get("goals_completed") or 0)
    except Exception:  # noqa: BLE001
        return 0


def payload(session_dir: Path) -> Dict[str, Any]:
    note = ("The host ended this run after its context compacted during the stop, so "
            "consolidation was deferred. The queued items are still in working memory.")
    return {
        "session_number": _session_number(),
        "next_focus": "Resume the loop. " + note,
        "first_action": {"goal_id": None, "reason": "select normally"},
        "session_summary": {"goals_completed": _goals_completed(session_dir),
                            "goals_failed": 0, "key_outcomes": [note]},
        "consolidation_meta": {"triage_tier": "deferred"},
    }


def write_handoff(session_dir: Path) -> str:
    """'' on success, else the writer's own complaint."""
    try:
        out = _run([sys.executable, str(SCRIPT_DIR / "handoff-yaml-build.py"),
                    "--output-path", str(session_dir / shc.HANDOFF_NAME)],
                   stdin=json.dumps(payload(session_dir)))
    except (OSError, subprocess.SubprocessError) as exc:
        return type(exc).__name__
    return "" if out.returncode == 0 else (out.stdout or out.stderr).strip()[:500]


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
    if _handoff_fresh(session_dir):
        print("handoff.yaml already written by this stop: kept")
    else:
        problem = write_handoff(session_dir)
        if problem or not _handoff_fresh(session_dir):
            print(f"HANDOFF NOT WRITTEN: {problem or 'not newer than this stop'}. "
                  "Write it yourself (digest Step 9), then continue.")
            return 3
        print("handoff.yaml written")
    _run(_script("journal-append.sh", "--goal", "graceful-stop", "--outcome-class", "routine",
                 "--summary", "Host-ended run: consolidation deferred after a compaction inside the stop"))
    print("Consolidation is DEFERRED. Load no consolidate, tree or curriculum skill: go to D4.1.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
