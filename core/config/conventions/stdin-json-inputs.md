# Stdin JSON Inputs — Canonical Call Pattern

## Principle

Scripts that accept a JSON payload on stdin must be invoked via a **quoted
heredoc** (`<<'EOF' ... EOF`), not via `echo` pipelines. The quoted
heredoc suppresses ALL shell expansion — backticks, `$(...)`, `$VAR` — so
the JSON reaches the script byte-identical to what the author wrote.

`echo` pipelines are historically tolerated with single quotes, but one
drift to double quotes turns them into silent shell-injection vectors
before the JSON ever reaches Python. Heredoc is unconditionally safe.

## Canonical Form

```bash
bash core/scripts/aspirations-add-goal.sh <aspiration-id> <<'EOF'
{"title": "Investigate: Use `foo` not `bar`", "priority": "HIGH"}
EOF
```

The single quotes around `EOF` are load-bearing. Without them, `<<EOF`
behaves like a double-quoted string and backticks expand as command
substitution.

## Forbidden

```bash
# NEVER — backticks and $(...) inside become command substitution.
echo "{\"description\": \"Use \`foo\`\"}" | bash core/scripts/aspirations-add-goal.sh asp-001
```

## Tolerated (legacy only)

```bash
# Safe ONLY if JSON contains zero single-quote characters. Brittle.
echo '{"description": "Use `foo` not `bar`"}' | bash core/scripts/aspirations-add-goal.sh asp-001
```

Existing call sites using this form are grandfathered in. Prefer heredoc
for any NEW call site — converting legacy sites is tracked separately.

## Flags Are Not Fields — and the two ways this wedges

The sections above govern how to QUOTE the body. This one governs what
happens when a caller supplies no body at all. A stdin-body wrapper has
**two structurally independent failure doors**, and closing one does not
close the other (guard-3393@ayoai-mind):

| Door | Trigger | The only fix |
|---|---|---|
| **Flag door** | Caller passes field-shaped flags (`guardrails-add.sh --rule "..."`) instead of a JSON body. The arg loop's `*) shift;;` discards them, then `BODY="$(cat)"` runs with nothing piped. | An **argv-shape reject** in the `case` block. Never touches stdin, so it is safe for hook-wired scripts. |
| **Idle-stdin door** | stdin is open but never delivers EOF — a backgrounded task inherits a live descriptor. Argv is irrelevant. | A **bounded probe** of one character, `IFS= read -r -N1 -t 2 first_char` (never the first line: `-t` bounds the whole read, g-115-12943), then degrade with a loud stderr note when the body is optional (the g-115-2291 guard), or **refuse with exit 2** when the body IS the record (the store-writers, via `core/scripts/_stdin_body.sh`, g-115-4765). |

A no-flag call into a wedged stdin passes the flag guard untouched.

**`[ -t 0 ]` cannot gate either door.** Measured FALSE for both a
`/dev/null` stdin and a never-EOF socket stdin, so any guard built on a
tty test is inert by construction. `pipeline-move.sh` uses `! [ -t 0 ]`
only to *skip* the probe on a real tty, then does the bounded read
regardless — copy that structure, do not re-derive it.

**Whether the flag form hangs at all is box-dependent**, which is why
this class survives local testing. Same command, same repo, measured
2026-08-11: on a box whose harness hands the process a never-EOF socket,
processes stayed alive 7 and 4 days; on a box handing it `/dev/null`, the
identical call returned `{"error": "invalid_body"}` in 0s. Reproducing
"it errors, it does not hang" is evidence about your box's stdin, not
about the hazard. Check `readlink /proc/$$/fd/0`; do not time the call.

### Which wrappers are actually exposed to the flag door

**A mandatory subcommand is already a flag guard.** Where `argv[1]` must be
one of a fixed set, a flag-shaped first argument fails the subcommand check
before the arg loop or the slurp is ever reached. Measured 2026-08-11, each
called with `--bogus-flag zzz`:

| Wrapper | Result |
|---|---|
| `meta-dead-ends.sh` | `Usage: {add\|check\|read\|increment\|review}`, rc=1 |
| `skill-relations.sh` | `Error: unknown subcommand '--bogus-flag'`, rc=1 |
| `tree-update.sh` | `Specify an update subcommand`, rc=1 |
| `probe-staleness-leak.sh` | structured `{"status": "unverified", "reason": "no_chain"}`, rc=1 |

So the exposed set is **wrappers that take no subcommand**, where `argv[1]` is
free-form and a catch-all can swallow it — which is exactly the six
store-append wrappers. Scoping an audit by "has a `$(cat)` slurp" over-counts:
that predicate returned 10 silent-discard writers, of which only 6 could
actually be reached through the flag door.

Note what this does **not** establish. Those four were probed with
`< /dev/null`; `probe-staleness-leak.sh` in particular *did* reach its slurp
and handled the resulting EOF gracefully. Closing the flag door says nothing
about the idle-stdin door for any of them.

### Reference implementations

- **Flag door** — `aspirations-add-goal.sh` (the original) and the six
  store-append wrappers `experience-add.sh`, `guardrails-add.sh`,
  `journal-add.sh`, `pattern-signatures-add.sh`, `reasoning-bank-add.sh`,
  `spark-questions-add.sh`. Each also carries a `--help` branch, because a
  stdin-body reader otherwise **hangs on `--help`** rather than printing
  usage (guard-3145@ayoai-mind).
- **Idle-stdin door** — `pipeline-move.sh`, `aspirations-complete-intent.sh`
  (body optional: they degrade). For a **required body**, the 11 store-writers
  `aspirations-add.sh`, `experience-add.sh`, `guardrails-add.sh`,
  `journal-add.sh`, `pattern-signatures-add.sh`, `pipeline-add.sh`,
  `reasoning-bank-add.sh`, `spark-questions-add.sh`, `evolution-log-append.sh`,
  `meta-log-append.sh` and `wm-append.sh` share one helper: `source
  core/scripts/_stdin_body.sh`, then `stdin_body_read <script>.sh`. It is the
  same bounded probe, but an idle stdin exits 2 with a usage error, because a
  missing record is a refusal rather than a degraded run (guard-664@ayoai-mind).
  `evolution-log-append.sh` and `meta-log-append.sh` take no flags, so they
  also carry the flag-door arms. A new wrapper that sources the helper must
  have it staged by any test fixture that copies the wrapper into a tmp tree.

Regression cover: `core/scripts/tests/test_store_append_flag_refusal.py`,
whose discrimination test re-introduces `*) shift;;` into a temp copy and
asserts the refusal stops firing — so its green is proven, not assumed.
For the idle-stdin door, `core/scripts/tests/test_store_writer_idle_stdin_guard.py`
pins the helper and all 11 call sites, and its census fails when any
`*-add.sh` / `*-append.sh` gains a bare stdin slurp.

**Hook-wired scripts take a different bound.** The harness or the hook
dispatcher invokes them with a real payload on stdin, so neither guard above
fits: there are no flags to refuse, and the first-line probe returns once any
input has arrived while the `cat` behind it still waits for an EOF that, in the
real wedge, never comes (rb-1568@ayoai-mind: the payload had arrived whole and the pipe was
never closed). Their stdin read carries a TOTAL-time bound instead: `source
core/scripts/_hook_stdin.sh`, then `hook_stdin_read <VAR> <ceiling_s>`. It is
`timeout N cat`, the bash twin of `hook_helpers._read_stdin_bounded`. A trip
leaves `<VAR>` empty (never the partial bytes), warns on stderr, appends a line
to `core/logs/hook-stdin-timeouts.jsonl`, and still returns 0 so the hook fails
open (guard-141@ayoai-mind). `HOOK_STDIN_TIMEOUT_LOG` names another file, for this
helper and both Python readers. A test that trips a read must name one under its
tmp dir, or the line lands in the real log of the checkout it runs in
(g-378-18822). The ceiling must sit strictly under the hook's grant
(guard-1737@ayoai-mind). The wired roster, the ordering check and the end-to-end cover are
`core/scripts/tests/test_hook_stdin_bash_bound.py`.

## Applies To

Any `core/scripts/*.sh` wrapper or `core/scripts/*.py` handler that reads
JSON from stdin. The store wrappers that add or replace a record do
(`*-add.sh`, `*-update.sh`, `wm-set.sh`, `wm-append.sh`, `pipeline-move.sh`,
`tree-update.sh`), and so do `meta-log-append.sh`, `evolution-log-append.sh`,
`execution-diary.py append`, `conclusion-record.py`, `reasoning-snapshot.py write`,
`skill-relations.py`, `meta-dead-ends.py`, `blocker-create-gate.py`,
`experience.py archive-goal`, `mind-yaml.py` and `meta-yaml.py append`.

## Enforcement

`core/scripts/skill-stdin-json-lint.sh` greps `.claude/skills/` for
unsafe `echo "{...}"` and `echo "[...]"` patterns and exits 1 on match.
Wired into `PostToolUse[Edit|Write]` hooks in `core/config/hook-registry.json`
— drift surfaces immediately to the author who introduced it.
