#!/usr/bin/env python3
"""subagent-write-guard -- the shared Mind-store write guard ().

ONE module, called by every guarded writer wrapper (board posts, claims, goal
writes, lesson writes). There are NO per-script copies of this logic
(g-115-12589 OUTCOME 3; the no-transcription contract, guard-2676).

WHAT IT ENFORCES (and what it is NOT -- read this before trusting it)
---------------------------------------------------------------------
A forked subagent's process LACKS the Mind session env vars that the
parent-side PreToolUse hook (bash-agent-inject.py) stamps onto every parent
Bash call -- MIND_SID is injected unconditionally (guard-341 / rb-386:
"DO NOT make MIND_SID conditional"). A subagent inherits only the
harness-level session marker (ZAKCODE_SESSION on zakcode boxes; CLAUDECODE
on Claude Code boxes), whose value is the PARENT's session id -- it cannot
distinguish parent from child by itself.

TWO LAYERS, in order (measured 2026-10-17, Zak Code 0.0.1
git a6f0d0da3d15):

  LAYER 1 -- the spawner's role marker (primary, harness-independent).
    The Mandatory Spawning Pattern (core/config/conventions/
    agent-spawning.md) sets MIND_SUBAGENT_ROLE=researcher|executor in the
    subagent's context. A researcher that reaches a writer is refused
    (exit 3) regardless of anything else. A spawner that forgets the role
    gets a DEFAULT of researcher (least privilege: an unmarked subagent is
    read-only until the spawner says otherwise).

  LAYER 2 -- the process-env predicate (catches drift from a spawner that
    skipped the role marker entirely):
      harness context  := a known harness session marker is set
                          (ZAKCODE_SESSION on zakcode boxes; CLAUDECODE on
                          Claude Code boxes)
      marked writer    := MIND_SID is set -- the Mind session stamp the
                          parent-side PreToolUse hook (bash-agent-inject.py)
                          injects UNCONDITIONALLY (guard-341 / rb-386).
                          (MIND_AGENT is deliberately NOT a marker: it
                          leaks into non-hook contexts and would
                          false-allow a drift case.)
      unmarked harness writer := harness context AND NOT marked writer
    An unmarked harness writer is a subagent (on the measured zakcode
    boxes) or an unbound ad-hoc terminal in a harness session: refused
    the same way (exit 3).
    MARKED writers (the parent's own calls) are always allowed.

  non-harness context (daemon, cron, a human terminal with no harness
  marker at all) is ALWAYS allowed -- layer 1's default-researcher does
  NOT apply outside a harness session, so the fleet's daemons and human
  maintenance keep working with zero changes.

CROSS-HARNESS LIMIT (zakcode measured by the g-115-12589 spike, evidence
below; Claude Code measured 2026-10-19 by g-115-12750 on a fleet box, Claude Code
2.1.287: an Explore subagent's Bash call carried MIND_SID and CLAUDECODE
and no MIND_SUBAGENT_ROLE, identical to the parent's own call): the stamp
is injected by the harness's PreToolUse hook. On zakcode builds before its
ADR-0367 that hook does NOT fire for subagent tool calls, so layer 2 sees
subagent calls unmarked. From ADR-0367 on it fires there too, as on Claude
Code, and the hook payload names the subagent with agent_id; bash-agent-inject
exports that as MIND_SUBAGENT_ID, and under ZAKCODE_SESSION layer 2 reads it
as a subagent, so zakcode keeps the verdict either way (g-115-14212). On a
Claude Code box the hook fires for subagent calls too, so layer 2 reads such
a call as marked and ALLOWS it: layer 2 has no subagent arm there, and
layer 1 (the role marker) is the only protection, effective when the
subagent's own shell exports it (g-115-12822 owns that decision, and can now
key it on MIND_SUBAGENT_ID, which Claude Code's payloads also carry).

THIS IS A CONVENTION / DRIFT GUARD, NOT A SECURITY BOUNDARY. The predicate
reads process env, which a subagent can set itself (`export MIND_SID=...`
passes the check -- measured in the g-115-12589 spoof test). Its job is
to stop a well-intentioned subagent from
ACCIDENTALLY writing to Mind stores while continuing its parent's plan
(the measured defect g-115-12589 was filed for); it must NOT be cited as
protection against a deliberate or adversarial subagent. Spike evidence:
agents/alpha/sessions/7bdb1a3727554887be852accd7eb5418/scratch/g12589-spike-evidence.md

FAIL-OPEN CONTRACT (g-115-12589): any error in the identification or in the
audit write allows the call through (after a stderr warning) -- a guard that
can wedge the fleet's writers is worse than no guard (g-115-12589). The
audited override MIND_WRITE_OVERRIDE=<reason> is the operator's escape hatch
for a genuine false positive (g-115-12589); it logs the override and allows.

USAGE (from a writer wrapper, right after PROJECT_ROOT is resolved):

    if ! py -3 "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then
        exit 3
    fi

The wrapper's own exit code 3 is preserved on refusal; the refusal message on
stderr names the role rule (g-115-12589 OUTCOME 3).
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent

# Harness session markers: a process carrying any of these is running under
# a harness session. MIND_SID is the Mind-side stamp that distinguishes the
# parent's own Bash calls (injected unconditionally by bash-agent-inject.py,
# guard-341 / rb-386) from a forked subagent's.
HARNESS_MARKERS = ("ZAKCODE_SESSION", "CLAUDECODE")

# The Mind session stamp. MIND_SID is injected UNCONDITIONALLY by
# bash-agent-inject.py (guard-341 / rb-386: "DO NOT make MIND_SID
# conditional"), so every parent Bash call carries it. MIND_AGENT is
# deliberately NOT a marker: it is exported by session bootstrap whenever
# the SID binding resolves, so it can leak into non-hook contexts (a
# hand-exported ad-hoc terminal, a daemonic child of a session process)
# and would then false-ALLOW a drift case. Least privilege: absence of
# MIND_SID in a harness context == unmarked == refused (default
# researcher). A writer carrying MIND_SID is a marked (parent-side or
# hook-stamped) call.
MIND_MARKERS = ("MIND_SID",)
# The subagent's own id, which bash-agent-inject exports from the hook payload's
# agent_id (). Read under ZAKCODE_SESSION only (the docstring's
# cross-harness limit).
SUBAGENT_ID_VAR = "MIND_SUBAGENT_ID"
ROLE_VAR = "MIND_SUBAGENT_ROLE"
OVERRIDE_VAR = "MIND_WRITE_OVERRIDE"
DEFAULT_ROLE = "researcher"  # least privilege: unmarked subagent = read-only


def _audit_path(project_root: Path) -> Path:
    return project_root / "core" / "logs" / "subagent-write-guard-audit.jsonl"


def _audit(project_root: Path, caller: str, event: str, **fields) -> None:
    """Append one JSONL audit line. NEVER raises -- the fail-open contract."""
    try:
        rec = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
            "caller": caller,
            "event": event,
        }
        rec.update(fields)
        p = _audit_path(project_root)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _warn(msg: str) -> None:
    try:
        print(f"[subagent-write-guard] {msg}", file=sys.stderr)
    except Exception:
        pass


def identify() -> str:
    """Classify the calling process (layer 2): 'marked' | 'subagent' | 'non-harness'.

    Any exception propagates -- main() converts it to a fail-open allow.
    """
    env = os.environ
    # A pytest run is a test fixture, never a subagent (). The suite's
    # conftests scrub MIND_SID (the forked-Body identity scrub, ) and
    # leave CLAUDECODE / ZAKCODE_SESSION in place, so without this every wrapper a
    # test launches reads as an unmarked harness writer and exits 3. This exempts
    # layer 2 only: the explicit layer-1 role marker still refuses under pytest.
    if env.get("PYTEST_CURRENT_TEST"):
        return "non-harness"
    if not any(env.get(m) for m in HARNESS_MARKERS):
        return "non-harness"
    # A zakcode subagent's call carries the parent's MIND_SID once the hook fires for it
    # (zakcode ADR-0367): its own id keeps it a subagent, as it was when it was unmarked.
    if env.get(SUBAGENT_ID_VAR) and env.get("ZAKCODE_SESSION"):
        return "subagent"
    return "marked" if any(env.get(m) for m in MIND_MARKERS) else "subagent"


def _refuse(project_root: Path, caller: str, role: str, how: str) -> int:
    """One refusal shape for both layers (the message names the role rule).

    Its usual reader is a refused sub-agent, which went on working for 7 to 76 min while its
    main sat blocked (5 of 5 episodes, 2026-11-17 to 11-19), so the message tells it to stop
    and hand the write back, and names no variable that gets past this guard (guard-5593).
    """
    _audit(project_root, caller, "refuse-researcher-subagent",
           role=role, via=how)
    _warn(
        f"REFUSED: caller '{caller}' may not write to a Mind store. It runs "
        f"in a subagent context ({how}) with role '{role}'"
        + (" (the default when the spawner set no role)"
           if role == DEFAULT_ROLE and "default" in how else "")
        + ". A researcher subagent is READ-ONLY: the claim, release, goal "
        "updates, board posts and lessons are written by the main session "
        "that spawned it. STOP HERE: do not retry this write or try another "
        "writer, do not read this guard's code, and do not set any "
        "environment variable to get past it. Return to your parent now, "
        f"saying in one line: '{Path(caller).name} was refused by the Mind "
        "subagent write guard; main must make this write'. If you ARE the "
        "main session, this classification is a fault in how the session "
        "was marked: report it with the reason in parentheses above, and do "
        "not work around it. (Operators: the executor role and the audited "
        "override are in core/config/conventions/agent-spawning.md. This is "
        "a drift guard, not a security boundary.)"
    )
    return 3


def main() -> int:
    caller = sys.argv[1] if len(sys.argv) > 1 else "<unknown>"
    project_root = SCRIPT_DIR.parent.parent
    try:
        env = os.environ
        role = (env.get(ROLE_VAR) or "").strip()
        override = env.get(OVERRIDE_VAR, "").strip()

        # LAYER 1 -- the spawner's role marker (harness-independent).
        # The spawning pattern sets it on EVERY subagent spawn; a parent's
        # own context never carries it, so this layer cannot false-fire on
        # the parent. An explicit researcher is refused wherever it lands.
        if role == "researcher" and any(env.get(m) for m in HARNESS_MARKERS):
            if override:
                _audit(project_root, caller, "allow-override",
                       role=role, via="layer1-researcher-marker",
                       override_reason=override[:400])
                return 0
            return _refuse(project_root, caller, role,
                           "spawner role marker " + ROLE_VAR + "=researcher")
        if role == "executor" and any(env.get(m) for m in HARNESS_MARKERS):
            _audit(project_root, caller, "allow-executor-subagent",
                   role=role, via="layer1-executor-marker")
            return 0

        # LAYER 2 -- the process-env predicate (drift catch for a spawner
        # that skipped the role marker).
        ctx = identify()
        if ctx == "non-harness":
            # daemon / cron / a human terminal: the guard's two layers both
            # key off harness context; a bare context is allowed by design
            # (the fleet's daemons and human maintenance must keep working).
            return 0
        if ctx == "marked":
            # the Mind session stamp (MIND_SID / MIND_AGENT) marks the
            # parent-side (hook-stamped) call: always allowed.
            return 0

        # unmarked harness writer == subagent on the measured harness:
        # default researcher (least privilege).
        if override:
            _audit(project_root, caller, "allow-override",
                   role=DEFAULT_ROLE, via="layer2-unmarked-harness",
                   override_reason=override[:400])
            return 0
        return _refuse(project_root, caller, DEFAULT_ROLE,
                       "unmarked harness context (default " + DEFAULT_ROLE + ")")
    except Exception as e:
        # Fail-open: the identification itself erred (or an audit write did
        # not): allow, and leave a warning so the failure is visible.
        try:
            _audit(project_root, caller, "fail-open-allow", error=str(e)[:400])
        except Exception:
            pass
        _warn(f"identification failed ({type(e).__name__}: {e}); "
              f"failing OPEN -- call allowed.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
