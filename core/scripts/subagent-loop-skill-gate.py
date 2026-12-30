#!/usr/bin/env python3
"""subagent-loop-skill-gate -- a sub-agent never starts a perpetual loop skill ().

PreToolUse[Skill] hook, FIRST in the Skill list of core/config/hook-registry.json. It refuses a
Skill call made INSIDE a sub-agent when the skill is one of a main session's perpetual loops
(worker-loop, aspirations, boot, character-loop, v2-run). Every other call is allowed, with no output.

WHY. A sub-agent's brief is written by its parent and often names the parent's loop. The Zak-Code
vessel's skill-coverage nudge reads that brief as the sub-agent's own request and, at the
sub-agent's turn end, tells it to run each skill the brief named. Measured 2026-11-24 over 7 days
on 11 worker Bodies (140 sub-agent runs): 5 got that nudge for a loop skill and 2 then entered
/worker-loop (11-19, 11-23), each holding its parent blocked about 15-20 min, one until an operator
interrupt. A sub-agent cannot do a loop's work anyway: the Mind-store writers refuse it
(subagent-write-guard.py).

WHO IS A SUB-AGENT. A hook payload carries a non-empty ``agent_id`` only on a call a sub-agent
makes (Claude Code, and the vessel from its ADR-0367, which also drops empty ones; the same field
bash-agent-inject.py exports as MIND_SUBAGENT_ID). The gate keys on ``agent_id`` ALONE, never on
``agent_type``: a main session started with an agent profile can carry ``agent_type``, and its own
loop re-entry must never be refused.

THE SKILL NAME. Claude Code's Skill tool takes ``skill``, the vessel's takes ``name``; both are
read. A leading slash, case and surrounding space are ignored. ``aspirations-verify`` and every
other skill are different names and pass.

THE SMALL LOOP ONLY IN ITS OWN HOMES (g-391-406). /character-loop is the old game-character loop. A
home whose profile.yaml does not say loop_profile: game-character runs the one loop, and a Mind there
that took itself for "a game character" loaded it instead of finishing boot, so the server never saw it
ready (msg-20261225-082813-alpha-1497). A main session's call is refused there; one whose binding does
not resolve passes, and character-next.sh refuses on its own.

NO OVERRIDE: a sub-agent has no business in its parent's loop, so there is nothing to waive.
FAIL OPEN: any error allows the call (guard-141).

A WORKER BODY NEVER STARTS THE REDUCER'S LOOP (2026-12-01). The same refusal covers a main session
that is a worker Body calling /aspirations or /boot, the reducer's loops (guard-517, guard-463). The
rule was prose only, in worker-loop, the deadman prompt and the compaction banner. Measured 2026-11-30
22:24 to 2026-12-01 01:52 on three worker Bodies: each called a skill after a compaction, ran the
orchestrator's Phase -0.5 (loop-active touched 25 s to 101 s before the release), and its Phase -0.5c.1
stranded-claim sweep released the Body's OWN live claim. That sweep's own-session keep reads the
reducer in_flight row, which a worker's claim never stamps, and the Body had written no diary row
since claiming, so the claim read as stranded. The board shows no such release in the 4 days before.

WHO IS A WORKER BODY: the predicate bash-agent-inject.py exports as BODY_ROLE=worker, through the
same helpers: the session's binding resolves, its per-session dir holds a forked working-memory.yaml
(created by /start for a non-reducer Body only), and the session has not landed in a reader or
assistant mode. The recorded runner (running-session-id names the session) passes, so a Body
promoted to reducer keeps its loop. The reducer and every unbound session pass.
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _runtime_bash import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from hook_helpers import emit_deny, stdin_json_or_approve  # noqa: E402

LOOP_SKILLS = frozenset({"worker-loop", "aspirations", "boot", "character-loop", "v2-run"})
REDUCER_LOOP_SKILLS = frozenset({"aspirations", "boot"})
SMALL_LOOP_SKILLS = frozenset({"character-loop"})
SKILL_TOOLS = ("Skill", "use_skill")


def _named_skill(payload, names):
    """The skill out of `names` that this Skill call names, or None."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in SKILL_TOOLS:
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    for key in ("skill", "name"):
        value = tool_input.get(key)
        if isinstance(value, str):
            skill = value.strip().lstrip("/").strip().lower()
            if skill in names:
                return skill
    return None


def _is_subagent(payload):
    agent_id = payload.get("agent_id") if isinstance(payload, dict) else None
    return isinstance(agent_id, str) and bool(agent_id.strip())


def loop_skill_in_subagent(payload):
    """The loop skill a sub-agent's Skill call names, or None (allow)."""
    if not _is_subagent(payload):
        return None
    return _named_skill(payload, LOOP_SKILLS)


def reducer_loop_skill_in_worker(payload, project_root):
    """The reducer loop a worker Body's own Skill call names, or None (allow)."""
    if _is_subagent(payload):
        return None
    skill = _named_skill(payload, REDUCER_LOOP_SKILLS)
    sid = payload.get("session_id") if isinstance(payload, dict) else None
    if skill is None or not isinstance(sid, str) or not sid.strip():
        return None
    sid = sid.strip()
    from _paths import SESSION_DIRNAME
    from _session_binding import _SESSIONS_DIRNAME, _agent_dir, landed_mode_in, resolve_binding
    binding = resolve_binding(sid, project_root)
    if binding is None:
        return None
    agent_dir = _agent_dir(project_root, binding.agent)
    session_dir = agent_dir / _SESSIONS_DIRNAME / sid
    if not (session_dir / "working-memory.yaml").is_file() or landed_mode_in(session_dir):
        return None
    try:
        runner = (agent_dir / SESSION_DIRNAME / "running-session-id").read_text(encoding="utf-8").strip()
    except OSError:
        runner = ""
    return None if runner == sid else skill


def small_loop_in_one_loop_home(payload, project_root):
    """The small loop a main session's Skill call names in a home whose profile does not select it, or None."""
    if _is_subagent(payload):
        return None
    skill = _named_skill(payload, SMALL_LOOP_SKILLS)
    sid = payload.get("session_id") if isinstance(payload, dict) else None
    if skill is None or not isinstance(sid, str) or not sid.strip():
        return None
    from _session_binding import _agent_dir, resolve_binding
    binding = resolve_binding(sid.strip(), project_root)
    if binding is None:
        return None
    reader = Path(__file__).resolve().parent / "loop-profile-get.sh"  # the one reader of the profile line
    out = subprocess.run([BASH, reader.as_posix(), _agent_dir(project_root, binding.agent).as_posix()],
                         capture_output=True, text=True, timeout=20)
    return skill if out.stdout.strip() == "fleet" else None


def small_loop_refusal(skill):
    return (
        f"Refused: /{skill} is the old game-character loop. This home's profile.yaml does not say "
        "loop_profile: game-character, so it runs the one loop, also for a character in a game. Nothing "
        "was changed. Call Skill(aspirations) with args loop instead, and do not retry this call."
    )


def refusal(skill):
    return (
        f"Refused: /{skill} is the main session's perpetual loop, and a sub-agent never runs it. "
        "The session that spawned you goes on with its own loop once you return. Do not retry "
        "this call or start another loop skill. End your turn now with your report, adding one "
        f"sentence: '/{skill} skipped: it is the parent session's loop.'"
    )


def worker_refusal(skill):
    return (
        f"Refused: /{skill} is the reducer's loop, and this session is a worker Body (it has its own "
        "forked working memory), which never runs it (guard-517, guard-463): its stranded-claim sweep "
        "would release your own live claim. Call Skill(worker-loop) instead. Its claim step resumes a "
        "claim this session holds (it prints HELD <id>). Do not retry this call."
    )


def main():
    try:
        payload = stdin_json_or_approve()
        skill = loop_skill_in_subagent(payload)
        if skill:
            emit_deny(refusal(skill))
        root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parent.parent.parent)
        skill = reducer_loop_skill_in_worker(payload, root)
        if skill:
            emit_deny(worker_refusal(skill))
        skill = small_loop_in_one_loop_home(payload, root)
        if skill:
            emit_deny(small_loop_refusal(skill))
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001 -- fail open
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
