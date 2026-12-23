---
description: "ScheduleWakeup prompt: the <<autonomous-loop-dynamic>> sentinel, a user /loop, or plain text; never a slash skill; re-arm first on wakeup."
---

# ScheduleWakeup Correctness

`core/scripts/schedule-wakeup-gate.py` (PreToolUse[ScheduleWakeup]) refuses, and its deny names
the fix: a slash-prefixed `prompt` other than `/loop` (anti-pattern B: it fires as user input and a
`user-invocable: false` skill rejects it), `stop: true` while RUNNING with no `stop-requested` (anti-pattern E), the
sentinel while not RUNNING, and an arm without `noop` or `reason` under Claude Code. The gate fails
open, so these shapes are still yours to get right:

```
RIGHT (autonomous loop): ScheduleWakeup({prompt: "<<autonomous-loop-dynamic>>", delaySeconds: 1200, noop: false, reason: "deadman resurrection net"})
RIGHT (user /loop):      ScheduleWakeup({prompt: "/loop investigate flaky test", delaySeconds: 300, noop: false, reason: "next /loop iteration"})
RIGHT (external wait):   ScheduleWakeup({prompt: "check GitHub PR #142 CI run status", delaySeconds: 270, noop: false, reason: "waiting on the CI run"})
```

A `/loop` prompt only when a user started the loop with `/loop`, passed verbatim each turn. Plain
text only for external state the harness cannot notify on.

## What no gate checks

- **A. Never poll background Bash.** A `run_in_background` job reports its own exit; end the turn
  with a Bash echo and wait for the notification.
- **C. Never substitute for the orchestrator's re-entry.** The iteration's terminal call is
  `Skill(aspirations)` with `args='loop'` (`return-protocol.md`). ScheduleWakeup is never the
  re-entry, and the idle sleep's wakeup is not either (loop-terminal-protocol.md §4.2).
- **D. Plain-text wakeups are for EXTERNAL waits only**, ones the harness cannot track (a CI run, a
  deploy, a remote queue): never to advance the loop's own state (C) or poll harness-tracked work (A).
- **The deadman pair is the sanctioned exception** (default on; opt-out
  `agents/<agent>/session/deadman-disabled`): the terminal response batches
  `ScheduleWakeup(prompt="<<autonomous-loop-dynamic>>", delaySeconds=600, noop=false, reason="deadman resurrection net")`
  then `Skill(aspirations)` with `args='loop'`, the Skill call last. Detail:
  `core/config/rationale/deadman-switch.md`.

### Re-arm FIRST on resurrection and on autocompact resume

**RULE:** on a `<<autonomous-loop-dynamic>>` wakeup firing, **or on an autocompact
resume that re-enters the loop body mid-iteration**, that turn's FIRST tool call
MUST be the sentinel re-arm — restoring the net BEFORE any loop-entry work that
could fail — THEN proceed to Phase -1.5. The gate approves it only while
RUNNING. Incident traces (rb-4345@ayoai-mind / g-115-2771 / g-115-5834):
`core/config/rationale/deadman-switch.md`.

**Pausing is not stopping:** on a live loop, re-arm and end on your normal terminal call; only the
user's `/stop`, which writes `stop-requested` first, cancels the net.

Full text before the 2026-12-18 trim (the WRONG examples, anti-patterns B, D and E at length):
`core/config/rationale/schedule-wakeup-correctness.md`. Layers: `loop-terminal-protocol.md` § 6.
