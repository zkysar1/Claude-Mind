# Rationale: Log-Statement Credential Gate

Referenced from `core/config/conventions/log-credential-write-gate.md`. The convention says WHAT the gate
refuses; this file says why each choice was made and what was measured.

## Why a write-time gate, and why for this class

The owner's standing directive (guard-4525, with guard-7377 as the code-review twin) is that a credential
never reaches an application log. The leaking statement is mechanical: a handler logs its whole inbound
event, its headers, or a request or response body. One service logged an auth header on 229 of 230
invocations over about three months; nothing alerts on the class, it is found by looking. Before this gate
the only defence was a reviewer remembering the rule at the moment the statement was written, which is the
moment a Write, Edit or MultiEdit call is made. The outbound credential class (messages and board posts)
was already refused at three chokepoints; the log statement was the open layer.

## What history says (the replay)

The gate was run over the real history of the product repositories checked out on the building box, one
commit at a time, asking of every `.py` file a commit added or modified: would the write that produced
this text have been refused?

| Scope | Commits | `.py` file changes | File changes refused | Statements |
|---|---|---|---|---|
| 56 product repositories (handlers, clients, tools) | 3,005 | 9,189 | 42 | 58 |
| this framework, last 1,500 non-merge commits touching `.py` | 1,500 | 5,221 | 0 | 0 |

The 58 statements by category: 31 a handler's whole inbound event, 11 a header block, 15 a request or
response body, 1 an argument list. 31 of the 56 repositories had at least one. They are mostly one
statement copied from handler to handler (`Event headers: {event.get('headers', {})}` appears in nine
repositories), which is the real incident class: the historical commit that introduced the canonical leak is
refused. Two of the 9,189 file changes (a before and after pair) did not parse and are counted, not skipped.
Every refusal's source line was read. 42 of the 58 are a handler's event or a header block. The other 16 are
a response body (15) or an argument list (1): candidates the directive names, where a harmless payload (a
service health document, an upstream error body, a test stub echoing its arguments) cannot be excluded by
syntax, which is why those two categories are the least certain. A scan of the checked-out working trees
(`--scan`) finds 2 statements in the product repositories (a stub's argument echo and a health payload) and
none in a handler. That is a statement about the checkouts on the building box, not about the default
branches: 7 of the 56 checkouts sit on a feature branch or behind their default.

Two outside controls, run with the census flag over code nobody here wrote. The standard library of the
building box (Python 3.12.3): 572 files, none unparseable, 2 statements, both argument lists (a CGI test page
that prints the whole command line, and a usage message that prints the operands). The installed third-party
packages: 11,555 files, none unparseable, no gate failure, 27.7 s in all, 98 statements: 87 message-body (an
upstream response's text, JSON or body; 47 at warning level or above, 40 at debug, info or print), 10
header-block (8 a response's headers, 1 a debug helper that prints its own headers, 1 a client's configured
request headers logged at start-up) and 1 env-dump. None is a handler's event; those packages are clients, not handlers. 9 of the 98 sit in
secret-manager or token-exchange modules, where the logged body can be the secret itself. I did not sort the 98
into leaks and harmless: the response-body class is the one the replay already marks least certain, and this
sample is where it shows most (87 of 98).

## Why an enumeration, and what it gives up

A gate has to say what it refuses. The shapes the directive names (header block, argument list,
environment dump, request or response body) plus the handler's whole event are an enumeration, and an
enumeration puts "clean" in its default branch, so every shape invented later is blessed (the
default-branch polarity problem, rb-5390). The alternative, refusing every log call that takes a variable,
refuses most of the code. The enumeration was chosen with its limits written down (a wrapper the gate does
not know, a value passed to another function that logs it, a loop binding), and the census flag exists so
the statements the gate cannot see at write time can be found afterwards.

## Why `ast` and not a regex

A regex over source text cannot tell `print(os.environ)` from the same words in a string, a comment or a
docstring, and cannot follow `h = event["headers"]; print(h)`. The parse removes the first problem and a
small per-function scope removes the second. The same parse is what makes "only a new statement" possible:
statements are compared on their unparsed form, so a reformat or a move is not new. Edits are applied to
the file on disk in memory and the whole file is compared, because a fragment (`new_string`) does not parse
on its own and two edits can leak only together.

## Why these projections pass

The rule is "name the field, never the value". `sorted(request.headers)`, `list(env.keys())`, `print(*h)` list
NAMES; `len`, `in`, `.get("X")` are named or derived values; a call through an unknown function is where a
redaction helper lives, and the gate cannot tell a helper from a bug, so it lets the call through and says so
in the limits. A bare `headers` is not a header block because the same name is a table's column titles; the
gate follows a name only when it was bound from a header source in the same function.

## Why the argument list is judged in its direct form only

In the first replay of this framework's own history 7 of 7 refusals were an argument list, 6 of them one
helper script copied into six places that printed the file names it had been given. A list bound from
`sys.argv` is nearly always operands. The category was narrowed to the direct statement (`print(sys.argv)`,
`vars(args)`), which keeps the shape the directive names (secrets passed as arguments to a daemon) and
drops the harmless class: the framework replay went from 7 refusals to 0 and the product replay kept its 1.
A refusing gate that mostly refuses harmless statements teaches the author to write through Bash, where the
gate is blind; that is the cost the narrowing avoids.

## Why no override, and why the refusal never echoes the code

The satisfaction path is to write the statement so it names fields, which is what the rule asks (guard-5502:
a refusal that names its own exception is read as a procedure). The deny text is built by concatenation, so
text with a brace in it cannot raise inside the refusal and turn it into an approval (guard-3803), and it
lists lines and categories, not code, so a refused statement that held a credential is not repeated in the
transcript.

## Why Python only in this unit

The leaking handlers in the replay were Python services and the framework itself is Python. The repositories
also hold JavaScript and TypeScript (a web app), Java (an engine) and Lua; each needs its own parse and its
own replay, so each is a separate layer with its own evidence, and the convention lists them as not covered
rather than approximating them with a regex.

## Verification record

- 435 tests; both directions pinned (a table of leaking shapes, a table of
  projections), every member of every set the gate keys on named by a literal, the diff rule, the fail-open
  paths, the telemetry shape and the hook through the production shape with no agent bound.
- Mutation proof on throwaway copies of the non-test tree (the hook is live on the checkout). Each mutant is
  run for a clean baseline, the mutation and the restore, with the failing tests recorded per mutant, so a
  kill is credited to the test written for the shape and not to an incidental one (guard-2076).
  Run 1, 278 mutants on the first-proved bytes: 228 killed, 29 refused by the harness (the replacement text
  already occurs in the file; redone as single-line edits), 21 survived, of which 3 are equivalent (the
  logger-name suffix rules subsume those set members) and 18 were test gaps.
  Final run on the shipped module, 280 mutants in four copies: 278 killed, every restore byte-checked, no
  mutant killed only by an incidental test, each of the 34 groups of mutants holding a kill. The 2 survivors
  were test gaps too (an empty `old_string` that is not applied; a statement signature keyed on its text
  alone). A closure run of those two against the final 435 tests killed both, each by the test written for
  it. The first test written for the signature mutant did not kill it (the added statement sat after the held
  one, so matching on text alone gave the same answer) and only that closure run showed it; the test now
  puts the added statement first.
  In every run after the first launch the live module's md5 was sampled every 0.2 s: 0 deviations. The first
  launch, with a relative target, mutated the live module and is void (g-115-11403); none of its numbers is
  used above.
- The fast scoped suite and the domain-leak check are recorded in the goal's closure note.

## Cross-references

- guard-4525, guard-7377, guard-1280 (one redaction helper for every sink), guard-1270, guard-1149
- rb-5390 (enumeration leaks), guard-5502, guard-3803, guard-142, guard-3737, guard-502, guard-1743
- `core/config/rationale/` siblings for the other write-time gates of g-306-572
- `core/config/gates.yaml` entry `log-credential-write-gate`
