# Rationale: /prime Phase 0.5's startup calls (prime-entry.sh)

Referenced from `.claude/skills/prime/SKILL.md` Phase 0.5. `core/scripts/prime-entry.sh`
makes the three calls below, in this order and with these arguments, and prints
each one's result: the state read, the L3 path validator and the lane-pin review
surface. All three are fail-open; the script exits 0 and names any step that gave
no result as `<step>: unknown (<reason>)` or `<step>: not run (<reason>)`. The
three comment blocks that sat beside those calls in the skill follow verbatim.

## The state read

```
# Capture the state check's output FIRST so the IF clause below
# unambiguously refers to it (G3, 2026-05-20). The validate-paths.sh
# call between this and the IF emits multi-line "L3 PATH VALIDATOR"
# text — without naming the variable, a future editor could misread
# the IF as checking validate-paths' output.
Bash: state=$(bash core/scripts/session-state-get.sh); echo "state=$state"
# The trailing echo (H1, 2026-05-20) makes the captured value visible to the
# LLM in the Bash tool's stdout. Without it, the assignment writes to a bash
# subshell variable that dies when bash exits — zero stdout — and the IF
# clause below has no value to compare. Sibling skills use bare `var=$(cmd)`
# as pseudocode convention; /prime's NO_AGENT branch is critical enough to
# warrant explicit echo.
```

`prime-entry.sh` prints the same `state=<value>` line, first, and only when
`session-state-get.sh` exits 0 with one word on stdout; otherwise it prints
`session-state-get: unknown (<reason>)` and the skill has the model run the
state read itself.

## The L3 path validator

```
# L3 PATH DEFENSE (g-115-35) — verify local-paths.conf points at paths that
# exist and are writable BEFORE any tree/meta read or write. Fail-open:
# prints WARN on mismatch but never blocks loop entry. Enforcement belongs
# to L1 (write-time hook) and L2 (permission gate).
Bash: validate-paths.sh
```

## The lane-pin review surface

```
# LANE-PIN REVIEW SURFACE (g-115-5901) — sibling of the L3 defense above: a
# fail-open startup advisory that prints and never blocks. A lane pin is a
# durable USER-DIRECTED restriction on this agent's entire work surface; its
# `review_by` column says when a human should LOOK at it again, not when it
# stops binding. Past that date this prints "still enforced — confirm or
# retire" and keeps printing every startup until a human edits the registry row.
#
# The pin is NOT weakened by a lapsed date and the claim gate never consults
# this — a hard expiry would silently hand the agent back a surface the user
# deliberately took away. Before this existed the `expires` column was parsed
# into a field NO caller anywhere in the tree ever read, so a pin could sit
# unexamined forever and the dead field terminated the audit that would have
# found it. Silent when no pin covers this agent, or when none is past due.
Bash: lane-pin-review.sh
```
