<!-- Cross-agent routing detail for /aspirations-execute's Phase 4 Setup. Moved verbatim from .claude/skills/aspirations-execute/SKILL.md (LLM reduction, research item 44, 2026-12-18) so the common path stops loading it. Read only when cross_agent_owner is non-empty. -->

## Phase 4 Setup: Cross-Agent Env Routing (g-115-978 Option 3)

```
# Read cross_agent_owner from the iteration checkpoint. Empty means a normal
# execution: ENV_PREFIX stays empty and every call behaves as before.
#
# Goes through `loop-state-save.sh read`, NOT a hardcoded agents/<a>/session/
# path (g-306-136). The checkpoint is body-keyed: CLAIM and EXECUTE are both
# WORKER_PHASES, so in a worker body the claim wrote it under
# sessions/<unitKey>/ and a literal agent-wide read here would miss it, read
# that as "not a cross-agent execution" and write the goal to the WRONG queue.
# The wrapper resolves through _checkpoint_path(), so reader and writer cannot
# diverge.
Bash: bash core/scripts/loop-state-save.sh read --field cross_agent_owner

IF cross_agent_owner is non-empty:
    # ENV_PREFIX applies ONLY to subprocess calls whose AGENT_DIR resolves
    # via MIND_AGENT. Affected (write the owner's state):
    #   - aspirations-update-goal.sh --source agent <goal-id> <field> <value>
    #   - aspirations-complete-by.sh <goal-id> (when --source agent)
    #   - aspirations-release.sh <goal-id> (when --source agent)
    #   - iteration-close.sh --phase * (operations against the owner's queues)
    #   - recurring-close.sh <goal-id> (wraps iteration-close internally)
    # NOT affected (use the calling agent's identity):
    #   - team-state-in-flight.sh --agent <SELF>   (NEVER swap — this is the
    #     world-level liveness record; partner observers need to see ALPHA
    #     claimed BRAVO's goal, not BRAVO claimed it)
    #   - board-post.sh (board entries are authored by the calling agent)
    #   - heartbeat-tick.sh (ticks THIS runner's heartbeat)
    # MOVED SIDES (g-306-249; command CORRECTED g-115-8762) — the claim resolves
    # its queue from the X-Mind-Agent header, so a CROSS-AGENT goal needs the
    # prefix. THE PREFIX ALONE IS NOT ENOUGH: env sets the QUEUE *and*, absent a
    # positional, the CLAIMER — so the OWNER claims a goal routed to YOU and is
    # refused. Pass BOTH (world claims: no swap); guard-3584 +
    # core/config/rationale/cross-agent-claim-two-identities.md:
    #   - MIND_AGENT={cross_agent_owner} aspirations-claim.sh <goal-id> {SELF} \
    #         --source agent --deviation cross-agent
    # Pattern: prefix the affected subprocess invocations with
    #   MIND_AGENT={cross_agent_owner} <command>
    # rather than the global env-prefix the PreToolUse[Bash] hook applies.
    # Explicit per-call prefix wins (`bash-agent-inject.sh` detects and
    # preserves user-supplied MIND_AGENT=*).
    ENV_PREFIX="MIND_AGENT=${cross_agent_owner}"
ELSE:
    ENV_PREFIX=""   # normal execution; no swap
```

`ENV_PREFIX` is the variable name every downstream Bash invocation in this
SKILL.md references when calling an affected script. A non-cross-agent
iteration sets it to empty string and the calls behave exactly as before.

**Enforced helper (option A, g-115-1847 — bravo decision msg-20260709-021804-bravo-118).**
For any NEW cross-agent write site, and for ad-hoc cross-agent writes outside
this SKILL.md, prefer the enforced wrapper over hand-rolling the prefix:
```
bash core/scripts/cross-agent-write.sh "{cross_agent_owner}" <write-script.sh> [args...]
```
The owner is passed as a DATA argument, so the `MIND_AGENT=<owner>` prefix is
applied by code and cannot be forgotten (the fragility option A closes). It is
the SSOT for the affected/exempt classification the comment above documents:
the identity/liveness-exempt scripts (`aspirations-claim.sh`, `board-post.sh`,
`team-state-in-flight.sh`, `team-state-clear-in-flight.sh`, `heartbeat-tick.sh`)
are REFUSED (exit 2) so an exempt call can't be swapped to the owner; a
`cross_agent_owner` of `""`/`"-"` is a pure passthrough. The existing
`${ENV_PREFIX}` call sites below already apply the prefix correctly and remain
as-is — the helper is the canonical path for callers that would otherwise
re-derive the prefix by hand. Regression coverage (mechanism + helper):
`core/scripts/tests/test_cross_agent_write.py`.
