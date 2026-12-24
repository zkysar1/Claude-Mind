---
description: "Never cat a file into a store-write wrapper unless the same command first asserts it with test -s and a grep for one plain word."
---

# Store-Write Payload Assertion (cat FILE into a store write)

Never pass a cat-substitution of FILE to a wrapper that mutates shared state unless the SAME command
first asserts FILE with BOTH `test -s FILE` and `grep -q WORD FILE`: a failed producer leaves a stale
file that `cat` writes with rc 0 (guard-2455@ayoai-mind). WORD is one word only THIS content has, typed
without quotes: letters, digits and hyphens, never a phrase of the text.
`core/scripts/store-write-cat-gate.sh` refuses the rest from the command text alone (wrappers:
`STORE_WRITE_WRAPPERS` in `_store_write_cat_predicate.py`) and fails open; the detective behind it is
`store-write-cat-audit.py --exit-on-hits`.

What the gate does not check:

1. Name payload files per goal (`g-<id>-<purpose>.txt`), never `newdesc.txt` or `addendum.txt`, and
   never let one Bash block both probe under `set +e` and write a store. Prefer `--value-file` or
   stdin where the wrapper has them.
2. `STORE_WRITE_CAT_OVERRIDE` in the payload bypasses the gate: only for a genuine exception, saying
   why in the same breath. Twice for one reason: correct the predicate.

Full text before the 2026-12-18 trim (the three incidents, the enforcement table):
`core/config/rationale/store-write-payload-assertion.md`.
