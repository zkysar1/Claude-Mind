---
description: "Never pipe a close, gate or store-write wrapper into a trimming reader; redirect to a file instead."
paths:
  - "core/scripts/_piped_wrapper_predicate.py"
  - "core/scripts/piped-wrapper-*"
  - "core/scripts/tests/test_piped_wrapper_gate.py"
---

# No Piped State Wrappers

## Principle

A wrapper that closes a goal, gates a close or writes a store does not share a pipeline with a trimming reader. The reader cuts it off: `head` exits early and hands the writer a SIGPIPE, and every reader replaces the pipeline's exit status with its own. What is lost is the part that mattered: the refusal printed at the head of stdout, the verdict line, or the status that says whether a write landed. The guardrails that say so (guard-3257@ayoai-mind, guard-6457@ayoai-mind, guard-3293@ayoai-mind, guard-1185@ayoai-mind, guard-4361@ayoai-mind) were in the store each time and did not stop the next pipe, because a rule retrieved by topic does not fire at the call (rb-5357@ayoai-mind); one call completes the damage, so the gate denies instead of advising (rb-100396@ayoai-mind).

## What is refused

`core/scripts/_piped_wrapper_predicate.py` is the single source for both the gate and the audit.

- Close and gate wrappers (`CLOSE_GATE_WRAPPERS`) into ANY trimming reader.
- Store-write wrappers (`WRITE_WRAPPERS`: the store-write gate's list plus the claim, release, push, utilization and counter wrappers, `iteration-open.sh --dispose` and `worker_execute.py claim-top`) into a reader that exits early: `head`, `grep -q/-l/-m`, `sed` with a `q` command, `awk` with `exit`.
- Not refused: the wrapper as the last stage, stdout redirected off the pipe, a script only named (`cat X.sh | head`), quoted text, comments, heredoc bodies, `bash -n`, `--help`, `--usage`, `--dry-run`, and a bare call (usage).

## Measured (g-115-14082, one box, 2026-10-29 to 2026-11-24)

310 of 87,682 unique Bash calls refused (0.354%); a first cut also fired on bare usage calls and `--dry-run` (7 of 60 sampled), both now exempt, and a fresh sample of 40 held no false positive. `head` reached its limit in 146 of 204 refused calls with a readable limit. A stand-in Python writer behind `head -1` dies with rc 1 in 40 of 40 runs with or without `trap '' PIPE` in the parent, because Python ignores SIGPIPE itself: a blanket PIPE trap is not a fix for a wrapper whose phases are Python.

## What to do instead

Redirect to a file, then read it: `F=agents/$MIND_AGENT/temp/scratch/$MIND_SID/<name>.log; mkdir -p "${F%/*}"; <cmd> > "$F" 2>&1; rc=$?; tail -n 40 "$F"`. Judge a close or a write by re-reading the record, not by the status. `PIPED_WRAPPER_OVERRIDE` anywhere in the command bypasses the gate (a command that only quotes the shape, or a genuine exception, with the reason); a second override for the same reason means the predicate is wrong, so correct it.

## Enforcement

| Layer | Mechanism |
|---|---|
| A | `core/scripts/piped-wrapper-gate.sh` (PreToolUse[Bash], registered in `core/config/hook-registry.json`), fail-open |
| B | this file |
| C | `core/scripts/piped-wrapper-audit.py --transcripts DIR`: refusals over the unique Bash calls of a transcript corpus |

## Cross-references

- g-115-14082 (this gate), g-115-12656 (the child-process inheritance table for the real close scripts)
- `core/config/conventions/hook-dispatcher.md` (needles), `.claude/rules/store-write-payload-assertion.md` (the sibling triad)
