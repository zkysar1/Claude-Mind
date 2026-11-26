# Rationale: Destructive-Op Gate

Referenced from `core/scripts/destructive_op_gate.py` and
`core/config/conventions/destructive-op-gate.md`. Why the parser is shaped the way it
is: each choice below replaced a first build that failed open on real commands.

## Why substitutions are lifted before the lexer, not after

The first build lexed the whole command with `shlex`, then pulled `$( ... )` bodies out of
the unquoted WORDS. A flat lexer toggles quote state at every quote character, so
`echo "kept: $(ls f | awk '{print $5" bytes"}')"` closes the double quote at `$5"`,
and the word that reaches the substitution scanner holds a fragment with an unbalanced
single quote. The inner re-parse raised, and the whole command failed open. Measured on
the recorded corpus: 9 of 160166 calls, 6 of them this shape, all in ordinary commands.

`_prescan` now owns the quote state (single, double, escape, nested `$(`, backticks), so
it finds each substitution's true closing paren (`_sub_end`), queues the body as a
script to walk, and leaves one `UNRES` sentinel in its place. The lexer never sees the
body. Do not move this back into the post-lex word loop to "simplify" it: nothing fails
until a command nests a quote inside a substitution inside a quote.

## Why an unclosed quote keeps the text before it

One corpus command was genuinely malformed (a heredoc body that embedded its own
terminator, so the shell itself ended the heredoc early and then met an unclosed quote);
a second only LOOKED malformed to the first build (a backtick inside single quotes inside
a substitution inside double quotes) and is parsed correctly since the lift above.
Failing open on the whole text also drops every command BEFORE the break, which the
shell does run when it reads line by line. `_tokens` therefore returns what it lexed before the error,
`_segments` drops only the command the break fell inside (it cannot run), and the
verdict carries `partial_parse`. Evaluating the prefix can refuse a command the shell
would have rejected anyway; that costs one round trip and the refusal text is accurate
(nothing ran).

## Why a heredoc body is code only for a shell that reads stdin as its program

`bash tool.sh <<EOF` hands the body to `tool.sh` as DATA. Treating it as a script
manufactured a parse failure from prose (a recorded note body). `_stdin_is_script`
answers "does this owner execute its stdin": a shell with no script file, `-s`, or `-`;
never `-c` or a script path. A body fed to an interpreter (`python3 -`) is out of scope
by the known-limits list, not by accident.

## Why `<<<` is consumed as one three-character token

`_prescan` and `_sub_end` walk the text one character at a time, so excluding `<<<` by
looking at the FIRST `<` is not enough: the next step stands on the second `<`, where the
text reads `<<word` or `<<"$(...)"`, and the heredoc pattern matches it. The first build
did exactly that. At the next newline the phantom heredoc swallowed everything to the end
of the command looking for a terminator that never came, and for an owner that is not a
shell (`read`, `grep`, `cat`) that body is discarded, so a destructive command on a later
line was never seen. The commonest here-string, `read X <<< "$(cmd)"`, failed twice over:
`"$(cmd)"` was taken as a quoted tag, so the substitution was never lifted either. Both
functions now step over all three characters at once.

It was found by probing the shapes the previous change had touched, not by the corpus
replay: of 49 recorded here-string commands the first build mis-parsed 6 and dropped text
from 4, yet none held a governed delete, so the replay's refusal count was identical
before and after the fix. A replay measures what people happened to type; it cannot show
a parser hole until someone types a destructive command through it. Adding the mutant for
the fix also showed that the scanner's heredoc logic had no mutation coverage at all (the
first 61 mutants reached only its owner heuristic). Sixteen mutants now cover the opener,
the tag and tab-strip flag, the owner choice, body capture and termination across
`_prescan`, `_take_heredoc` and `_sub_end`.

## Why fail-open and measured-nothing-blocks coexist

They answer different questions. An internal fault (parse error, unreadable registry,
missing module, timeout) means the gate could not run, and blocking on that would stall
every Bash call, so it passes and says so. A governed target that is KNOWN to be governed
but cannot be verified (an unresolved variable inside the governed prefix, a tree too
large to hash) is a measurement of nothing about a destructive act, so it refuses
(guard-2560). The first is the gate failing; the second is the gate working.

## Why the gate verifies the archive itself

A token naming an archive asserts; it does not prove (guard-5502). The check that chose
the delete set must not be the check that blesses it (guard-6388), and a directory
count is not a manifest (guard-6946), so the gate walks both trees and compares path,
size and sha256 per file. The archive is read at hook time, which is why the copy and
the delete cannot share a command.

## Why the Windows branch hangs off a host flag and is tested by injection

Until g-115-14699 the gate split every root and target on `/` alone and called a path
absolute only when it started with `/`. On a Windows host that read `C:/work/x` as
RELATIVE (joined onto the cwd) and built `/C:/work/x`, which names nothing, so no target
ever matched a governed root and the gate refused nothing. Measured under a simulated
Windows `os.path` with a stubbed filesystem: 5 of 8 spellings were decided wrongly before
the fix, 0 of 8 after. The fix canonicalises both sides to one spelling (`_win_canon`,
over the shared `_path_roots.norm_path`) and lower-cases every segment, because Windows
paths are case-insensitive.

All of it sits behind `Ctx.win` instead of applying everywhere, so a POSIX host runs the
code it ran before and a backslash in a POSIX file name is never rewritten. `is_windows`
is a constructor argument so the tests inject the host rather than skip where they do not
run: a suite is evidence about the branch its tests take (guard-1999), and a
platform-gated test is skipped on every other box, so nobody notices when it breaks.
What injection cannot pin is that `os.name`, `os.path.isdir` on a `c:/...` string and the
hook's own `PROJECT_ROOT` and cwd spellings match this model on a real Windows box. A run
there (g-115-14699, 2026-11-25) found that they do: the wrapper hands Python `PROJECT_ROOT`
as `C:/...`, and a backslash, `C:/` or `/c/` payload cwd each gives the same refusal. Re-run
it there after changing how the wrapper sets either.

## Cross-references

- `core/config/conventions/destructive-op-gate.md` — behavior, schema, limits
- `.claude/rules/archive-before-delete.md`, guard-939 — the rule
- guard-2560, guard-5430, guard-5502, guard-3803, guard-6388, guard-6946, guard-1999, rb-9842
