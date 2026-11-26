# Sealed Surfaces: Refusing A Call That Would Print A Sealed Value

A sealed surface is a set of paths whose directory names or file contents carry a value the console must
never print: a held-out identifier, a path segment that names a customer, a credential-bearing file. The
value is not hidden from the TOOLING (programs open these paths by design). It is hidden from the CONSOLE,
which people, logs and later sessions read. A rule that says "put a redactor on the call" fails like every
honor-system rule: the call that needed the redactor is the one written in a hurry. The gate turns the rule
into a refusal at the moment of the call.

Core ships the mechanism and no value. The world declares its surfaces as DATA. A world with no
declaration gets a gate that does nothing (domain-hooks.md, Pattern B: existence-gated).

## Files

| File | Role |
|---|---|
| `core/scripts/_sealed_surface_predicate.py` | The single source of truth: config parse, compile, `decide()`, the needle cache. Both callers import it; never inline its logic. |
| `core/scripts/sealed-surface-gate.sh` and `.py` | Layer A. PreToolUse on Bash, Read, Grep and Glob, started by the dispatcher (the four blocks of `core/config/hook-registry.json`). Fail-open. |
| `core/scripts/sealed-surface-audit.py` | Layer C. Runs the config's own examples through the REAL wrapper and checks the wiring. Exit 0 clean (or no config file), 1 findings, 2 no world path to look in. |
| `core/scripts/tests/test_sealed_surface_gate.py` | Behavioural tests that run the real wrapper as a process (104). Mutation evidence is filed with the goal that built the gate (g-376-159): 63 targeted mutants of the predicate, wrapper and audit, each killed by a named test, and an unmutated control that passes. Two properties no Linux run can test are named in that record, not implied (the cache writer's LF line ends on Windows, and the stat-before-read order under a concurrent edit). |
| `$WORLD_PATH/conventions/sealed-surfaces.md` | The world's data: one fenced block opened with the words `json sealed-surfaces`. Layer B is the guardrail each surface names in `guard`. |

## Config schema (schema 1)

Top level: `schema` (must be 1), `enabled` (default true; false is the off switch), `surfaces` (list),
`examples` (`deny` and `allow`: lists of `{"tool": ..., "input": {...}}` that the audit runs).

Every list-typed field below (`needles`, `path_regexes`, `tools`, `redactor_markers`, `safe_forms`, `deny_always_regexes`) must be a JSON list. A bare string would be read one character at a time (a marker `REDACT-MARK` would clear any command holding an `R`), so it is a compile error the audit names, and the surface is skipped.

Per surface:

| Field | Meaning |
|---|---|
| `id` | Names the surface in a refusal. |
| `guard` | Optional rule id shown in the refusal. |
| `needles` | Literal strings; every payload the surface can refuse contains at least one. Only `A-Za-z0-9._/@:= +-` (a needle must survive JSON encoding unchanged, and a newline would split the two-line cache). A surface with no needles turns the cheap leave off for the whole world. A `/` also matches a Windows separator, and a surface whose `path_regexes` ignore case gets case-folded needles: the wrapper's own match is byte-exact. |
| `path_regexes` | Required, at least one. Python regexes searched in the inspected text. End a final segment with `(?![A-Za-z0-9_-])` so a sibling name does not match. Keep each one linear (a fixed literal, then a bounded lookahead): a nested quantifier backs off exponentially, and the audit names any regex that costs more than 3 CPU-seconds on a 32 KB line of its own needle. |
| `tools` | Default Bash, Read, Grep, Glob. A tool beyond those four is read through every string its input carries; the registry must wire it and the audit wants a deny example for it. |
| `redactor_markers` | Literal text whose presence in a Bash command means the outer redactor is on the call. Empty means no redactor form exists for this surface. |
| `redactor_hint` | The redactor the refusal shows. |
| `safe_forms` | Regexes; a Bash command that FULL-matches one prints no name (a line count on stdin) and passes. |
| `deny_always_regexes` | Refuse even with a marker: a channel no pipe reaches (the harness prints the new directory after a `cd`). `always_message` is the refusal text. |
| `override_token` | Default `SEALED_SURFACE_TEXT_ONLY`. Anywhere in a Bash command it means the command only QUOTES the path (a note, a commit message). |

## Decision order (one call, no memory)

1. The tool is not in the surface's `tools`: skip it.
2. The inspected text matches none of `path_regexes`: skip it. Inspected text: Bash `command`; Read
   `file_path`; Grep `path` and `glob`; Glob `pattern` and `path`; any other tool, every string its input
   carries. A backslash-newline is joined first, as the shell joins it. For every tool but Bash a backslash is a
   Windows separator, so each text is also tried slash-spelled (in a Bash command a backslash is an escape and
   is left alone).
3. Read, Grep, Glob: refuse (no redactor can sit on those tools).
4. Bash: the override token allows; a `deny_always` match refuses; a redactor marker allows; a full-match
   safe form allows; anything else refuses.

Any parse, regex or logic error approves. A surface whose regex does not compile is skipped and named by
the audit, never skipped silently.

## The needle cache and the wrapper's cheap leave

Most calls name no surface, so the wrapper must cost one bash start and no interpreter for them. The gate
body keeps `core/logs/sealed-surface-needles`: line 1 is one extended regex, line 2 the config path it was
built from. The wrapper hands line 1 to `hook_bash_cannot_fire` (the helper every needle-bearing Bash gate
uses) and leaves when the payload holds none. Line 1 is every needle plus one more alternative, the
line-continuation sequence: the body joins a path a backslash-newline splits, and the raw JSON payload the
wrapper tests holds that sequence as four characters that split every needle, so a payload carrying it is
never left early.

The cache is trusted only when it provably describes THIS config: the body stamps it with the config's own
mtime (read from the same handle, before the text), and the wrapper leaves early only when the two mtimes are
EQUAL (neither `-nt` nor `-ot`). A newer config, an older one swapped in (a restore, a synced copy), an absent
cache or a missing line sends the call to the body, which rebuilds. The wrapper strips a CR from both lines, so
a CRLF cache reads like an LF one, and refuses a line 1 that bash cannot compile (the helper reads an invalid
pattern as "no match" and would leave). A world with no config caches a never-matching needle and the
would-be config path; a config added later is newer than that cache and is picked up. Equality is as fine as
the box's `-nt` and `-ot`: nanoseconds on bash 5.2 (measured), whole seconds on an older bash.

The needles are world data, so the registry cannot list them. `DYNAMIC_NEEDLE_GATES` in
`core/scripts/tests/test_hook_dispatch_needles.py` names the wrapper and the cache it reads; another gate
with world-owned needles joins there.

Test seams: `SEALED_SURFACES_CONFIG`, `SEALED_SURFACES_CACHE`, `SEALED_SURFACE_GATE_PY`.

## Adding a surface

1. Append an entry to the world file's block. Core does not change.
2. Give it `needles`: a literal every refusable payload holds.
3. Write `path_regexes` default-deny. When the children of a directory carry sealed values, seal the directory itself
   (the bare directory and every child) and allowlist the benign children by name. A regex that enumerates the
   known-bad children treats every other spelling as clean, and a recursive command that names only the directory
   then descends into them. Replay the regex over past calls (counts and masked samples) before it is live.
4. Add at least one deny and one allow example with a SYNTHETIC value, never a real one. Write each deny example from
   what a command can print (a recursive listing from the parent, a glob, a variable assignment), not from the shape
   of the regex: controls copied from the regex pass on a gate that has a hole.
5. `py -3 core/scripts/sealed-surface-audit.py` must exit 0: compile errors, a deny control and an allow
   control through the real gate, needle coverage of each deny example, registry wiring for every tool.

## What the audit refuses to call clean

`py -3 core/scripts/sealed-surface-audit.py` runs every example through the real wrapper (one shared cache, so the
cheap leave is exercised too) and reports: a surface that does not compile (a bad regex, a string where a list
belongs, no `path_regexes`); no deny example, or no allow example (a gate that refuses everything must not pass);
an example that is malformed or names a tool no surface covers; a deny example the gate lets through and an allow
example it refuses; a deny example whose payload holds no declared needle; a surface, or a tool a surface covers,
that no refused deny example names; a registry that is unreadable or does not run `sealed-surface-gate.sh` (the
exact basename of a command word) for a covered tool; and a path regex that is slow, or never returns, on a long
line of its own needle. A dangling config link is `config_invalid`; a config with no file at all is `no_config`;
exit 2 means there is no world to look in.

## What a call-text gate cannot see

- A command that reaches the surface through a shell variable, or a program that opens the surface by
  itself, names nothing the gate can match. The refusal text tells the author to run a program that prints
  counts or True/False.
- A spelling that holds no literal path (a doubled slash, a wildcard, a symlink) and a recursive search from an
  ancestor that never names the surface's directory match nothing.
- A marker is textual: it shows the author knew the rule, not that the redactor wraps the right pipeline.
- The text a script returns to its caller (a runner that reads a permitted file and returns it): a
  PreToolUse step has no view of results.
- A tool no surface lists, or that the registry does not wire, is open. Reading through another tool is open until it is added.
- The override token beats `deny_always` and is not logged: a command that quotes the path and also `cd`s into it
  passes. The token is an honor-system escape for a command that only quotes a path.
- The payload's own working directory is not inspected: after an allowed `cd` to a parent of a surface, a bare
  listing names nothing the gate can match.
- The needle cache path is per checkout, not per world, and the wrapper does not resolve the world: two worlds
  sharing one checkout share one cache, and a call that names only the second world's needle is left early on
  the cache the first world warmed. One world per checkout is the supported shape; a second world must set its
  own `SEALED_SURFACES_CACHE`.
- A path regex that backs off quadratically (a same-line `[^\n]*` between two repeated literals) costs little on a
  realistic command and a lot on a very long line made of its own needle; the audit names a regex above 3
  CPU-seconds on 32 KB, so that form passes and an exponential one does not. A hook that overruns its timeout
  lets the call through.
- The audit has no scheduled caller: an inert gate and a clean corpus stay indistinguishable until something runs it.
- A value already printed by an earlier call: the gate has no memory across calls.
