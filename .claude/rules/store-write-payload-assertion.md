---
description: "Never cat a file into a store-write wrapper unless the same command first asserts it with test -s and a sentinel grep."
---

# Store-Write Payload Assertion (cat FILE into a store write)

## Principle

Never pass a cat-substitution of FILE to a wrapper that mutates shared state unless the SAME command first
asserts FILE with BOTH `test -s FILE` and `grep -q <sentinel unique to THIS content> FILE`. When the producer
of FILE fails, `cat` succeeds on whatever stale file sits at that path and the write lands with rc 0
(guard-2455@ayoai-mind). Measured three times in one month on three boxes: a producer SyntaxError, a compound call
refused whole by a hook so its heredoc never ran, and a producer that raised mid-run after an empty read.
`test -s` alone never satisfies the gate, because every stale file in those incidents was non-empty.

## Scope

Applies to every Bash call in every mode (reader / assistant / autonomous).
The failure mode is mode-agnostic, so the rule is.

## Rules

1. Do not author the refused pattern. The gate refuses it at write time; this
   rule is why, so a reader who hits the deny understands the reason rather
   than reaching for the override.
2. `STORE_WRITE_CAT_OVERRIDE` anywhere in the payload bypasses the gate. Use it only when you
   have established the specific call is a genuine exception, and say why in
   the same breath.
3. The gate decides on the command text alone (a PreToolUse hook has no cross-call state), so the
   assertion must sit in the same command, before the write, on the same FILE. A command that only
   QUOTES the shape trips it too: the deliberate trade, since a false negative is silent corruption of
   shared state. Wrapper list: `STORE_WRITE_WRAPPERS` in `core/scripts/_store_write_cat_predicate.py`.
4. Name payload files per goal (`g-<id>-<purpose>.txt`), never `newdesc.txt` or `addendum.txt`, and
   never let one Bash block both probe under `set +e` and write a store. Prefer `--value-file` or stdin
   where the wrapper has them.
5. A bypass is not a fix. If you find yourself overriding twice for the same
   reason, the predicate is wrong -- correct the predicate, do not accumulate
   overrides.

## Enforcement

| Layer | Mechanism | What it catches |
|---|---|---|
| A — gate | `core/scripts/store-write-cat-gate.sh` (PreToolUse[Bash]) | the pattern at write time; fail-open by contract |
| B — rule | this file | documents the reason for human and LLM authors |
| C — detective | `core/scripts/store-write-cat-audit.py` | drift when the gate is bypassed, times out, or is unwired; reads each file whole, so a multi-line command's assertion counts |

The gate FAILS OPEN. That is deliberate -- a broken gate must never stall a
loop -- and it is exactly why layer C is not optional: an inert gate and a
clean corpus produce the same silence.

## Cross-references

- g-115-4790 — the goal that filed this triad
- `.claude/rules/schedule-wakeup-correctness.md`, `.claude/rules/gradle-tests-pattern.md`
  — sibling instances of this same enforcement shape
