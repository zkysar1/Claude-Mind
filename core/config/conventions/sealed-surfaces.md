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
| `core/scripts/_sealed_surface_predicate.py` | The single source of truth: config parse, compile, `decide()` (`decide_ex()` also returns the token uses), the length cap, the token log, the needle cache. Both callers import it; never inline its logic. |
| `core/scripts/sealed-surface-gate.sh` and `.py` | Layer A. PreToolUse on Bash, Read, Grep and Glob, started by the dispatcher (the four blocks of `core/config/hook-registry.json`). Fail-open. |
| `core/scripts/sealed-surface-audit.py` | Layer C. Runs the config's own examples through the REAL wrapper and checks the wiring. Exit 0 clean (or no config file), 1 findings, 2 no world path to look in. |
| `core/scripts/tests/test_sealed_surface_gate.py` | Behavioural tests that run the real wrapper as a process (156). Mutation evidence is filed with the goals that built the gate: g-376-159 (63 targeted mutants of the predicate, wrapper and audit) and g-376-413 (56 more, over the working directory, the length cap, the token accounting, the cache world and the refusal text), each killed by a named test, with an unmutated control that passes. Two properties no Linux run can test are named in the g-376-159 record, not implied (the cache writer's LF line ends on Windows, and the stat-before-read order under a concurrent edit). |
| `$WORLD_PATH/conventions/sealed-surfaces.md` | The world's data: one fenced block opened with the words `json sealed-surfaces`. Layer B is the guardrail each surface names in `guard`. |

## Config schema (schema 1)

Top level: `schema` (must be 1), `enabled` (default true; false is the off switch), `surfaces` (list),
`examples` (`deny` and `allow`: lists of `{"tool": ..., "input": {...}}` that the audit runs; an example may add a string `cwd`, the working directory the harness puts in a Bash hook payload, so a rule about the shell's directory can be shown to hold).

Every list-typed field below (`needles`, `path_regexes`, `tools`, `redactor_markers`, `safe_forms`, `deny_always_regexes`) must be a JSON list. A bare string would be read one character at a time (a marker `REDACT-MARK` would clear any command holding an `R`), so it is a compile error the audit names, and the surface is skipped.

Per surface:

| Field | Meaning |
|---|---|
| `id` | Names the surface in a refusal. |
| `guard` | Optional rule id shown in the refusal. |
| `needles` | Literal strings; every payload the surface can refuse contains at least one. Only `A-Za-z0-9._/@:= +-` (a needle must survive JSON encoding unchanged, and a newline would split the two-line cache). A surface with no needles turns the cheap leave off for the whole world. A `/` also matches a Windows separator, and a surface whose `path_regexes` ignore case gets case-folded needles: the wrapper's own match is byte-exact. |
| `path_regexes` | Required, at least one. Python regexes searched in the inspected text. End a final segment with `(?![A-Za-z0-9_-])` so a sibling name does not match. Keep each one linear (a fixed literal, then a bounded lookahead): a nested quantifier backs off exponentially and a same-line `[^\n]*` between two repeated literals backs off quadratically. The gate never runs a regex over a text longer than `MAX_INSPECT_CHARS` ("The length cap"); the audit names any regex that costs more than 3 CPU-seconds on a line of that length made of its own needle. |
| `tools` | Default Bash, Read, Grep, Glob. A tool beyond those four is read through every string its input carries; the registry must wire it and the audit wants a deny example for it (g-376-159). |
| `redactor_markers` | Literal text whose presence in a Bash command means the outer redactor is on the call. Empty means no redactor form exists for this surface. |
| `redactor_hint` | The redactor the refusal shows. |
| `safe_forms` | Regexes; a Bash command that FULL-matches one prints no name (a line count on stdin) and passes. It also clears a command run from a sealed working directory. |
| `deny_always_regexes` | Refuse even with a marker and even with the override token: a channel no pipe reaches (the harness prints the new directory after a `cd`). `always_message` is the refusal text and names only forms the gate accepts. |
| `override_token` | Default `SEALED_SURFACE_TEXT_ONLY`. Anywhere in a Bash command it means the command only QUOTES the path (a note, a commit message). It does not clear a `deny_always` match or a text over the length cap, a use it alone decided is counted, and no refusal names it (g-376-413). |

## Decision order (one call, no memory)

For each surface, in this order:

1. The tool is not in the surface's `tools`: skip it.
2. A text longer than `MAX_INSPECT_CHARS` that holds one of the surface's needles (any such text, when the surface declares no needle) is refused unread: no regex runs on it. A longer text that holds no needle is skipped ("The length cap").
3. Inspected text: Bash `command`; Read `file_path`; Grep `path` and `glob`; Glob `pattern` and `path`; any other tool, every string its input carries. A backslash-newline is joined first, as the shell joins it. For every tool but Bash a backslash is a Windows separator, so each text is also tried slash-spelled (in a Bash command a backslash is an escape and is left alone). The text matches none of `path_regexes`: skip the surface, except that a Bash call reads the working directory next.
4. Bash only, when no `path_regexes` matches the command: a payload `cwd` that does match (tried slash-spelled, bare and with a trailing slash) is a sealed directory, and the command is cleared when it carries a redactor marker, opens with a leave (below) or full-matches a safe form. Anything else is refused ("The working directory"). A `cwd` that is missing, empty, not a string or over the cap is ignored.
5. Read, Grep, Glob: refuse (no redactor can sit on those tools).
6. Bash: a `deny_always` match refuses, whatever else the command carries. Otherwise a redactor marker, a full-match safe form or the override token allows (a use the token alone decided is counted: "Override-token accounting"); anything else refuses.

A leave is a command that opens with `cd`, `cd ~` or `cd` to an absolute path (POSIX, or a drive letter and a slash) that no surface's `path_regexes` matches (bare or with a trailing slash), then ends or continues after `&&`, `;` or a new line. Nothing else leaves a working directory: a relative `cd`, a `cd` in a pipe or a subshell, `pushd` and a variable target are all refused, and the refusal tells the author to start the command with the absolute `cd`.

Any parse, regex or logic error approves. A surface whose regex does not compile is skipped and named by the audit, never skipped silently.

## What the refusal says

A refusal names only forms the gate accepts: the surface's redactor wrapped around the WHOLE call and its stderr; a program that prints counts or True/False and keeps the sealed path off the command line (a program run with the path as an argument names the surface and is refused, whatever it runs); a safe form the world declares. It never names the override token: a refusal that ends with its own exception is read as a procedure (guard-5502@ayoai-mind). The one exception, a note that only quotes the path, is this document's to teach. A world's `always_message` obeys the same rule.

## The working directory

A shell whose directory is inside a sealed surface prints its names on a bare `ls`, `find .` or `git status`, and the command names no path for the gate to match. A Bash payload carries `cwd`, so the gate reads it (step 4). The refusal tells the author to start with an absolute `cd` out, or to wrap the whole call in the surface's redactor; a surface with no redactor form gets the `cd` advice alone. A directory is named by its children, so a regex that needs the slash after the directory is also tried against the `cwd` plus a slash, and a `cd` to the bare directory is not a leave. Read, Grep and Glob take explicit paths and are judged on those, never on the directory. An example may carry `cwd`, so the audit runs this rule through the real wrapper.

## The length cap

The gate never runs a world regex over a text longer than `MAX_INSPECT_CHARS` (65,536 characters). A same-line regex is quadratic in its line: on the world's own surface it cost 0.69 CPU-s at 67 KB and 2.67 CPU-s at 134 KB (measured 2026-11-27, g-376-413), against a 10 s hook timeout that lets the call through. A longer text that holds a needle is refused with the advice to put the body in a file with the Write tool and send a short command; a longer text that holds none cannot name the surface and is approved untouched. The cap bounds every tool a surface covers and the payload's `cwd`. It sits above the longest command measured, 31,734 characters among 228,515 Bash commands in one box's session transcripts (99th percentile 5,427; none over the cap; none that named a surface by a path regex), so it refuses nothing that was observed. Raise it only with a measurement of the cost at the new length. The audit times every regex a surface declares (`path_regexes`, `deny_always_regexes`, `safe_forms`) on a line of that length made of each needle and of each allow example.

## Override-token accounting

The token is an honor-system escape, so its use is counted. When the token is what let a call through (no redactor marker and no safe form had already cleared it), the gate appends one JSON line per surface to `core/logs/sealed-surface-token-uses` (`SEALED_SURFACES_TOKEN_LOG` moves it): `{"at": "<naive UTC>", "surface": "<id>", "tool": "Bash"}`, and nothing the command held. A write that fails changes no decision. The audit prints the count and the last use (`override token: N use(s) counted in <path>`) and returns them as `token_uses`; its own example runs write to a private log and never count. The count is a rate to read: a rising one means the escape is turning into a habit, and a command that only quotes a path is its one honest use. It is not a gate, because the token alone cannot tell a note from a bypass.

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

The wrapper also reads which config the ENVIRONMENT names (`SEALED_SURFACES_CONFIG`, else the config file `world/conventions/sealed-surfaces.md` of the world that `$MIND_WORLD` names, a trailing slash tolerated) and never trusts a cache whose line 2 names another one, so two worlds that name themselves in the environment do not read each other's needles. With neither set, the hook's own case, the wrapper cannot tell which world the session belongs to: the harness process carries no `MIND_*`, `WORLD_*` or `META_*` variable (measured 2026-11-27 from its process environment), and the body's `_paths.sh` resolves ONE world per checkout for a hook (`MIND_WORLD`, then `.mind-data`, then the first available `local-paths.conf`). One world per checkout is the accepted shape (the limits below).

The needles are world data, so the registry cannot list them. `DYNAMIC_NEEDLE_GATES` in
`core/scripts/tests/test_hook_dispatch_needles.py` names the wrapper and the cache it reads; another gate
with world-owned needles joins there.

Test seams: `SEALED_SURFACES_CONFIG`, `SEALED_SURFACES_CACHE`, `SEALED_SURFACE_GATE_PY`, `SEALED_SURFACES_TOKEN_LOG`.

## Adding a surface

1. Append an entry to the world file's block. Core does not change.
2. Give it `needles`: a literal every refusable payload holds.
3. Write `path_regexes` default-deny. When the children of a directory carry sealed values, seal the directory itself
   (the bare directory and every child) and allowlist the benign children by name. A regex that enumerates the
   known-bad children treats every other spelling as clean, and a recursive command that names only the directory
   then descends into them. Replay the regex over past calls (counts and masked samples) before it is live.
4. Add at least one deny and one allow example with a SYNTHETIC value, never a real one. Write each deny example from
   what a command can print (a recursive listing from the parent, a glob, a variable assignment), not from the shape
   of the regex: controls copied from the regex pass on a gate that has a hole. A directory surface also takes a deny example with `cwd` set inside it (a bare `ls`) and an allow example that leaves with an absolute `cd`.
5. `py -3 core/scripts/sealed-surface-audit.py` must exit 0: compile errors, a deny control and an allow
   control through the real gate, needle coverage of each deny example, registry wiring for every tool.

## What the audit refuses to call clean

`py -3 core/scripts/sealed-surface-audit.py` runs every example through the real wrapper (one shared cache, so the
cheap leave is exercised too) and reports: a surface that does not compile (a bad regex, a string where a list
belongs, no `path_regexes`); no deny example, or no allow example (a gate that refuses everything must not pass);
an example that is malformed or names a tool no surface covers; a deny example the gate lets through and an allow
example it refuses; a deny example whose payload holds no declared needle; a surface, or a tool a surface covers,
that no refused deny example names; a registry that is unreadable or does not run `sealed-surface-gate.sh` (the
exact basename of a command word) for a covered tool; and a path regex, `deny_always` regex or safe form that is slow,
or never returns, on a line of its own needle at the length cap. A dangling config link is `config_invalid`; a config
with no file at all is `no_config`; exit 2 means there is no world to look in. It also prints the override-token count
(`token_uses`), a figure to read and never a finding.

## What a call-text gate cannot see

- A command that reaches the surface through a shell variable, or a program that opens the surface by itself, names nothing the gate can match. The refusal text tells the author to run a program that prints counts or True/False and keeps the sealed path off the command line; such a program is approved because it names nothing.
- A spelling that holds no literal path (a doubled slash, a wildcard, a symlink) and a recursive search from an ancestor that never names the surface's directory match nothing.
- A marker is textual: it shows the author knew the rule, not that the redactor wraps the right pipeline.
- The text a script returns to its caller (a runner that reads a permitted file and returns it): a PreToolUse step has no view of results.
- A tool no surface lists, or that the registry does not wire, is open. Reading through another tool is open until it is added.
- The override token is an honor-system escape: nothing checks that the command only quotes the path. It no longer beats `deny_always` or the length cap and each use it decided is counted, but a count is a rate to read, not a refusal.
- The working directory is read once per call, from the payload. A listing that runs after an allowed `cd` to a directory the surface does not seal (the parent of a sealed directory prints that directory's own name) names nothing the gate can match, and neither does a `cd` that does not open the command. Declare the parent in `path_regexes` when its listing is sealed.
- ONE WORLD PER CHECKOUT (accepted limit, measured 2026-11-27, g-376-413). The needle cache path is per checkout and the wrapper cannot learn the session's world from the hook's environment: the harness process carries no `MIND_*`, `WORLD_*` or `META_*` variable, and the body's `_paths.sh` resolves one world per checkout for a hook. Two worlds on one checkout share the cache unless the hook's environment names the world (`MIND_WORLD` or `SEALED_SURFACES_CONFIG`, which the wrapper checks against the cache's line 2) or the second world sets its own `SEALED_SURFACES_CACHE`.
- A path regex that backs off exponentially. The cap bounds the length a world regex runs on, not its shape: an exponential form costs seconds on a few hundred characters, and the audit names it (3 CPU-seconds on a line at the cap) where the gate cannot. A hook that overruns its timeout lets the call through.
- The audit has no scheduled caller (g-115-16028): an inert gate and a clean corpus stay indistinguishable until something runs it.
- A value already printed by an earlier call: the gate has no memory across calls.
