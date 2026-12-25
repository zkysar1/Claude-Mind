# Rationale: store-write-payload-assertion (the rule text before the 2026-12-18 trim)

Moved verbatim from `.claude/rules/store-write-payload-assertion.md` when that always-loaded rule was cut to
the parts its gate does not enforce (LLM-reduction item 17 in the research repo). Read it for the
incidents, the worked WRONG/RIGHT examples and the full enforcement table; the rule file is the
short imperative.

## Why the check word is one plain word (2026-12-23)

The text below asks for a `<sentinel unique to THIS content>`. Read literally, that invites a phrase of
the content, typed into the command. The content is free text: it can hold a quote mark or another
character the shell acts on, and then part of it is no longer an argument. So the word is limited to
letters (of any language), digits and hyphens, which mean nothing to a shell, and the gate refuses any
other pattern in that grep. One rare word tells a stale file from the right one as well as a phrase does.
Where a wrapper takes `--value-file` or stdin, no word of the content is needed at all: prefer that.

2026-12-24 (g-374-17699): every grep spelling is read, so a phrase cannot pass in `egrep`, and only
`grep` itself counts as the check. A phrase with a separator, or an apostrophe closing into a letter,
is refused when the file follows, because the search for greps stops at the separator. A word keeps the
combining marks and joiners of its script. `-- FILE`, `< FILE`, `-m N` (or `--max-count=N`)
and `--color=WHEN` count when FILE is the only operand; `-A`, `-B` and `-C` with a number are still not
read. A longer name that ends in FILE's (`old-x.txt`) is another file.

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

Every Bash call, in every mode: the failure mode is mode-agnostic.

## Rules

1. Do not author the refused pattern. The gate refuses it at write time; this
   rule says why, so a reader who hits the deny does not reach for the override.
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
5. A bypass is not a fix. Overriding twice for the same reason means the
   predicate is wrong: correct it, do not accumulate overrides.

## Enforcement

| Layer | Mechanism | What it catches |
|---|---|---|
| A — gate | `core/scripts/store-write-cat-gate.sh` (PreToolUse[Bash]) | the pattern at write time; fail-open by contract |
| B — rule | this file | documents the reason for human and LLM authors |
| C — detective | `py -3 core/scripts/store-write-cat-audit.py --exit-on-hits FILE...` (rc 1 hit, 3 unreadable path) | drift when the gate is bypassed, times out or is unwired; reads each file whole, so a multi-line command's assertion counts. The full suite runs it over `core/scripts/*.sh` |

The gate FAILS OPEN. That is deliberate -- a broken gate must never stall a
loop -- and it is exactly why layer C is not optional: an inert gate and a
clean corpus produce the same silence.

## Cross-references

- g-115-4790 — the goal that filed this triad
- `.claude/rules/schedule-wakeup-correctness.md`, `.claude/rules/gradle-tests-pattern.md`
  — sibling instances of this same enforcement shape
