---
description: "Never cat a file into a store-write wrapper unless the same command first asserts it with test -s and a sentinel grep."
---

# Store-Write Payload Assertion (cat FILE into a store write)

Never pass a cat-substitution of FILE to a wrapper that mutates shared state unless the SAME command
first asserts FILE with BOTH `test -s FILE` and `grep -q <sentinel unique to THIS content> FILE`: a
failed producer leaves a stale, non-empty file that `cat` writes with rc 0 (guard-2455@ayoai-mind).
`core/scripts/store-write-cat-gate.sh` refuses the pattern from the command text alone (wrappers:
`STORE_WRITE_WRAPPERS` in `_store_write_cat_predicate.py`) and fails open;
`store-write-cat-audit.py --exit-on-hits` is the detective behind it.

What the gate does not check:

1. Name payload files per goal (`g-<id>-<purpose>.txt`), never `newdesc.txt` or `addendum.txt`, and
   never let one Bash block both probe under `set +e` and write a store. Prefer `--value-file` or
   stdin where the wrapper has them.
2. `STORE_WRITE_CAT_OVERRIDE` in the payload bypasses the gate: only for a call you have established
   is a genuine exception, saying why in the same breath. Overriding twice for the same reason means
   the predicate is wrong: correct it, do not accumulate overrides.

Full text before the 2026-12-18 trim (the three incidents, the enforcement table):
`core/config/rationale/store-write-payload-assertion.md`.
