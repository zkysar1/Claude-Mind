# Orchestrator Phases -0.5a and -0.5c: the entry battery's file dispatches

Read from `.claude/skills/aspirations/SKILL.md` Phase -0.5a / -0.5c only when the entry battery
(Phase -0.5a0) prints a `pending_agents` or `compact_checkpoint` line, or the battery errored and
`pending-agents.yaml` or `compact-checkpoint.yaml` exists. On every other entry the battery has
already checked both files and printed no line, so neither phase has anything to do. Moved here
word for word from the skill on 2026-12-22 (LLM-reduction item 463), so an iteration does not
load it; the shorter of the two duplicate "Step 3" lines was dropped.

## Phase -0.5a

```
# Phase -0.5a: Background Agent Result Collection
IF agents/<agent>/session/pending-agents.yaml EXISTS:  # battery: pending_agents line
    # list --json prunes stale agents (past timeout_minutes) before returning.
    # Stale agents are removed from the file and excluded from output.
    Bash: `pending-agents.sh list --json`
    FOR EACH non-stale agent: collect results, deregister. IF none pending: clear.
```

## Phase -0.5c

```
# Phase -0.5c: Compact Checkpoint Processing
# Full protocol: core/config/conventions/compact-recovery.md
IF agents/<agent>/session/compact-checkpoint.yaml EXISTS:  # battery: compact_checkpoint line
    # Step 1: Restore ALL WM slots from checkpoint (not just 4 — includes dynamic slots like loop_state)
    Bash: `compact-restore-slots.sh`
    # Step 2: Process encoding queue (precision-first — queue items contain precision_manifests)
    Process encoding queue (budget: min(5, queue_length)).
    # Step 3: One-shot consumption — the script deletes the checkpoint on clean paths and keeps it on the
    # wm-uninitialized error exit for a retry (g-115-962).
```
