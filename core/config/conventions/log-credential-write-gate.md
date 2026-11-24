# Log-Statement Credential Gate (guard-4525@ayoai-mind, guard-7377@ayoai-mind, g-306-572)

A write-time gate on the Write / Edit / MultiEdit hook. It refuses a Python write that ADDS a log
statement carrying a whole object that holds credentials: a header block, an argument list, an
environment dump, a request or response body, or a handler's whole inbound event. Why each choice
below was made, with the measurements: `core/config/rationale/log-credential-write-gate.md`.

- Module: `core/scripts/log_credential_gate.py` (pure, never raises). Registry id: `log-credential-write-gate`
  in `core/config/gates.yaml`.
- Call site: `core/scripts/path-resolution-hook.py`, `main()`, before the scratchpad deny and before
  agent resolution, so it holds in an unbound session. Only a `.py` target imports the module.
- Tests: `core/scripts/tests/test_log_credential_gate.py`.

## The predicate

A file is parsed (`ast`). A **log statement** is a call to `print` / `pprint`; to a level method
(`debug info warning warn error exception critical fatal log`) on a logger (a receiver whose last name
is `log`, `logger`, `logging`, `lg`, `_log`, `_logger`, `_lg`, or ends in `logger` / `_log`, or a
`getLogger(...)` call); or to `sys.stderr.write` / `sys.stdout.write`.

It is REFUSED when an argument, followed through f-strings, `%` / `+` / `|` joins, `.format`,
`str repr dict ascii bytes`, `json dumps / loads`, `pformat`, `copy`, `.items() / .values()`, tuples, lists,
sets, dicts, conditional and boolean expressions, is one of:

| Category | What it is |
|---|---|
| `env-dump` | `os.environ` / `os.environb`, or a bare `environ`, including its copy, items and values |
| `arg-list` | `sys.argv` or a slice of it, a bare `argv`, `vars(args)`, `args.__dict__`, `parse_args()`. Judged in this direct form only: a list bound to a name is not followed |
| `header-block` | any `.headers` attribute (also `request_headers`, `requestHeaders`, `multiValueHeaders`), a `headers` / `multiValueHeaders` / `requestHeaders` key lookup (`d["headers"]`, `d.get("headers")`), and a name bound from one of those in the same function |
| `inbound-event` | the first parameter of a handler: `event` in a function that also takes `context` / `ctx` / `_context` / `_`, or whose name ends in `handler` |
| `message-body` | a handler event's `body`, `queryStringParameters`, `multiValueQueryStringParameters`, `requestContext`; a request's `body data json form values args cookies POST GET COOKIES META environ query_params` and `get_json()` / `get_data()`; `text content body data raw` and `json() text() read() body()` of an HTTP client response (a name bound from `requests.get`, `session.post`, `urlopen`, `async with session.get(...)`, and so on, or named `response` / `resp` / `rsp`) |

**A projection passes.** One named header (`h.get("X")`, `h["X"]`), the NAMES of a mapping
(`sorted(h)`, `list(h.keys())`, `print(*h)`), a length, a membership test, a status code, a derived
yes/no, and any value that went through a function the gate does not know (a redaction helper is
exactly that). Log the field names you need, never the values. A bare variable named `headers` is NOT a
header block unless it was bound from one in the same function (the same name holds table column titles).

## Only a new statement is judged

The text after the write is compared with the text before it: Edit / MultiEdit are applied to the file on
disk in memory; Write is compared with the file on disk, or with nothing for a new file. Statements are
matched one for one on their unparsed form, so a statement that was already there, moved, or only
reformatted is not new, and work on a file that already carries one is never blocked for it. Two edits
that only leak together are judged together. A file that does not parse before or after the write is
allowed (the gate cannot tell what changed), and so is a file over `MAX_SOURCE_BYTES`.

## No override

There is none, by design (guard-5502@ayoai-mind). The refusal names the lines and what each statement writes, never
the code, and names no flag that waives the gate: the way through is to write the statement the rule asks
for. The registry entry has `override_flag: null`.

## Telemetry

One gate-firings row per refusal, per write whose file holds a statement of this shape that is not new,
and per fail-open; a clean parse leaves none. `extra.decision_path` (guard-502@ayoai-mind):

| decision_path | decision | meaning |
|---|---|---|
| `refuse_new_statement` | block | at least one new statement; `trigger_matched` lists the categories |
| `allow_existing_statement` | noop | the file holds statements of this shape, none new |
| `allow_baseline_unparseable` | noop | the file after the write parses, the one before does not |
| `allow_too_large` | noop | over `MAX_SOURCE_BYTES`, not parsed |
| `gate_exception` | fail_open | the module raised; the write proceeds |
| `hook_import_failed` | fail_open | the hook could not import the module; the write proceeds |

Rows carry the tool, the basename, category names and a count. Never the text written.

## The census flag

`python3 core/scripts/log_credential_gate.py --scan PATH [PATH ...]` lists the statements a tree ALREADY holds
(one JSON line each, then `{"files", "unparseable", "findings"}`), skipping `.git`, `node_modules`,
`__pycache__`, `.venv`, `venv`. The write gate only sees new statements; this is how the existing ones are found.

## Extending the enumeration (the method)

The gate is an enumeration of leaking shapes, so a new shape is added only with evidence, in this order:

1. Write the positive control (the shape, in a handler) and the negative control (the same statement
   naming fields) into the two tables of the test file.
2. Replay history. For a repo, take `git rev-list --no-merges -n N HEAD -- '*.py'`; for each commit and each
   `.py` file it added or modified, call `new_findings(<parent's file or "">, <the commit's file>)`.
   `None` means a side did not parse and is counted, not skipped. Read every refusal's source line and
   classify it true or false before counting.
3. Keep a shape only if the replay shows it on real leaking statements and no harmless class dominates it.
   A category that refused only harmless statements was narrowed (the argument list is no longer followed
   through a name for exactly that reason).
4. Run the mutation proof on a throwaway copy of the tree, not the live one: the hook is live on the
   checkout. Every set member and every guard needs a test that names it as a LITERAL, because a test that
   iterates the module's own set loses the member in the same breath as the mutant that removes it.
   Give the plan an ABSOLUTE `target` inside the copy and run it from the copy's directory: a relative
   `target` that also exists in the caller's directory is resolved THERE first (`mutation-proof-test.sh`),
   so a proof launched from the live tree mutates the live module while the tests run against the untouched
   copy, and every mutant "survives". Before trusting a survivor count, sample the live module's md5 for the
   length of the run and require zero deviations.

## Known limits

An enumeration leaks by construction. NOT covered: a log call through a wrapper the gate does not know; a
handler that passes the object to another function that logs it; a value bound through a loop, a tuple
unpack, a comprehension or a parameter; a header dict built by hand; a logger the receiver-name test does
not recognise; a `pprint` method of any object but the pprint module (a `PrettyPrinter` instance); a single
named header whose value is the credential; a source nested deeper than the interpreter's recursion limit (an
elif chain or a concatenation of about a thousand terms: the gate is unavailable for that write, which is
allowed and leaves a `fail_open` row, and `--scan` counts the file as unparseable); the log CONFIGURATION
(a format string or handler that dumps a record's whole context). NOT covered at all: any file that is not
Python (JavaScript, TypeScript, Java, Lua, shell), a write made through Bash (heredoc, redirect, `sed -i`), a
merge or checkout that brings the statement in, NotebookEdit. Statements already in a tree are found by
`--scan`, not by the gate. `.pyi` and other suffixes are not judged.
