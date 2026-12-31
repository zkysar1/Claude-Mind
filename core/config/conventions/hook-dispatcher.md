# Hook Dispatcher: One Pre Slot and One Post Slot

The hook-tax plan (§24-27) holds that a session slows with the number of hook
SLOTS its harness sees, not with the processes those slots start. The dispatcher
cuts the slot count. `settings.json` names ONE `PreToolUse` slot and ONE `PostToolUse` slot
(matcher `*`), each running `hook-dispatcher.sh pre|post`. The real hook list
lives in a registry shaped like `settings.json`'s own `hooks` object. On every
tool call the dispatcher selects the registered hooks whose matcher fires, runs
them, and answers the harness with ONE result that folds theirs the way that
harness would have folded separate slots.

Goal g-115-13503 (the owner chose this lever on 2026-10-28). It has to work under
both harnesses the Mind runs under, Claude Code and the Zak-Code harness, without
changing either.

## Status, 2026-10-28

- **Built and verified:** the engine, the registry builder, the wrapper and 69
  tests.
  - The sequential fold equals separate slots under the REAL Zak-Code
    `HookManager` over 23 scenarios: blocked, message, rewrite, extra context
    when not blocked, and the order the children ran in.
  - The dispatcher-shaped settings built from the live `.claude/settings.json`
    lose no hook (100 per-slot tool hooks = 91 registry + 9 kept as own slots)
    and pass `settings-structural-validator`.
  - 5 of 5 deliberate mutations of the engine fail the tests: exit 2 stops
    blocking, a rewrite is not threaded on, the block message is not first, the
    chain continues after a block, the alias table is dropped.
- **Verified against a real Claude Code (2.1.287), the lab below:** 54 cases run
  as separate slots and behind the dispatcher; 33 identical in everything
  compared, 21 with the same effect and a different form of report, **0 differences
  in effect**. Matcher parity 63 of 63. The lab found four real differences, now
  fixed and pinned by tests.
- **Readers of the hook list repointed, 2026-10-29** (Reading the hook list):
  `hook_registry.effective_settings` gives an installed pair the per-slot view,
  and the one runtime reader and 12 tests read through it. On a simulated pair the
  14 tests of the 11 wiring files pass through the accessor and 12 fail without it;
  `test_hook_stdin_timeout_ordering.py` resolves 28 of 28 hook scripts through it
  and 3 without. 13 deliberate mutations of the accessor and of two repointed
  readers each turn a named test red.
- **Applied 2026-11-01 (g-115-13503):** merge 23b02087f5 put the two dispatcher
  slots and the nine kept ones in `.claude/settings.json` and the other 92 hooks
  in `core/config/hook-registry.json` (md5 a953e333ec9da353e2f0a9c34121a38d;
  settings.json md5 df273d78dc02563c6ea9a779b62f5d95), both byte-identical to a
  fresh `hook_registry.py candidate` build from the per-slot list. A live Claude
  Code 2.1.287 session took the change at its next tool call
  (`promotion-runbook.md` Phase 6). `hook_registry.py check` rebuilds from
  settings.json and never opens the registry file, so its zero is no evidence
  about an installed one (Known gaps).
- **Not established:** see Known gaps. The lab used scripted children, not the
  91 live hooks. The premise above was not reproduced: the dispatcher cost 53 to
  85 ms MORE per call than 25 separate slots (a single-call run and two 120-call
  sessions) and no slot-count slowdown could be told from noise (Overhead). The
  harness's cost per slot over a day of real work is the pilot's to measure.
- **Pilot day, 2026-10-29 19:25Z to 2026-10-30 19:25Z (g-115-13503 outcome 2):**
  one Claude Code worker Body with the dispatcher against an alpha worker Body
  without it. Overall PILOT-AGES-LESS by the prereg's rule, every validity gate
  holding. The dispatcher Body's Bash call floor rose 1.4 ms per 100 calls
  (interval 0.2 to 2.6) over its first 4,823 calls, against 14.8 (13.3 to 16.4)
  for the comparator's own first 4,823 calls; over the same hours from 02:07:26 it
  rose 2.5 (-0.0 to 5.0) against 79.7 (14.4 to 145.0). The fitted lines meet at
  call 535. It is one pilot against one comparator on different boxes, dates and
  ages, and the pilot's framework was frozen at 01:08 (its integrate has been
  refused since 02:09:39); the late-life slope and zakcode were not read. The
  rule's recommendation is GO to promotion; adoption and the timing of the
  resident restart are the owner's. Tables, gates and caveats:
  `world/audit-reports/hook-tax-plan/pilot-results-20261030.md`; the report to
  the owner is board msg-20261030-201929-alpha-477.
- **The dispatcher's own start trimmed, 2026-12-14 (g-378-18700):** the engine runs
  from cached bytecode through `hook-dispatch-entry.py`, four modules load where
  they are used, and Windows starts the interpreter without the `py` launcher. An
  empty slot went from 177 ms to 108 ms on the owner's Windows desktop and from
  74 ms to 45 ms on Linux (Overhead, "The dispatcher's own start").

## Files

| File | Role |
|---|---|
| `core/scripts/hook-dispatcher.sh`, `core/scripts/hook-dispatch-entry.py` | The command settings.json names, and the short file it starts. The script resolves the interpreter and `exec`s the entry with `-S` (standard library only); the entry imports the engine, so the engine runs from its cached bytecode ("The dispatcher's own start", below). |
| `core/scripts/hook_dispatch.py` | The engine: select, run, fold, answer. `explain pre\|post TOOL` prints the children a call would run. |
| `core/scripts/hook_registry.py` | Matching rules, the alias table, the builder (`check`, `candidate --out-dir`), and the accessor every reader of the hook list goes through (`effective_settings`, below). |
| `core/scripts/hook_inprocess.py`, `core/scripts/tests/test_hook_inprocess.py` | The `in_process` answerers: a child's whole answer worked out in the dispatcher's process ("Answers worked out here", below), and the test that holds each one against its real launcher. |
| `core/scripts/hook_silent.py`, `core/scripts/tests/test_hook_dispatch_silent.py` | The `silent_when` checks: one launcher's cheap exit each, read in the dispatcher's process ("Silent checks", below), and the test that runs every real launcher beside its check. |
| `core/scripts/deployment_migrate.py` (`deployment-migrate.sh`), `core/config/settings-hooks-required.json` | Moves a deployment's own `.claude/settings.json` onto this layout when a release is installed ("Moving a deployment onto the dispatcher layout", below). The JSON file lists the hooks the release needs on the non-tool events, with timeout floors. |
| `core/scripts/tests/test_hook_dispatcher.py` with `hook_dispatch_child.py` and `hook_dispatch_zak_driver.py` | The tests, a scripted child, and the driver that runs scenarios through the real Zak-Code `HookManager`. Those tests skip when `/opt/zak-code/.venv/bin/python` is absent (`ZAKCODE_CHECKOUT` overrides). |
| `core/scripts/tests/test_hook_dispatcher_start.py` | The tests of the start: the entry beside the engine file, the modules a call loads, the interpreter note, and every note the script must refuse. |
| `core/scripts/tests/hook_dispatch_cc_lab.py` with `hook_dispatch_lab_child.py` | The Claude Code lab: the same children through a real headless `claude -p`, as slots and behind the dispatcher. Spends model tokens, so it is not part of the suite. Re-run it on a new Claude Code version before trusting the parallel fold on it. |

## What it does to the slot count

Matched hook entries per call on the live settings, counted by
`hook_registry.select_children` (deduped by command, as both harnesses do):

| Tool | Pre + Post now | Pre + Post with the dispatcher |
|---|---|---|
| Bash | 18 + 7 = 25 | 1 + 1 = 2 |
| Edit, MultiEdit | 15 + 10 = 25 | 3 + 2 = 5 |
| Write | 14 + 10 = 24 | 3 + 2 = 5 |
| Read | 3 + 5 = 8 | 1 + 1 = 2 |
| Skill | 3 + 3 = 6 | 1 + 1 = 2 |

Nine hooks stay as slots of their own because the constitutional anchor requires
them registered under an exact matcher (`PROTECTED_HOOKS` in
`settings-structural-validator.py`; the builder reads that list, it does not copy
it): `evolution-prepare.sh` and `settings-structural-validator.sh` on Pre Write,
Edit and MultiEdit; `evolution-record.sh` on Post Write, Edit and MultiEdit. Never
edit the anchor to change this.

## The registry

Same shape as `settings.json`'s `hooks` object plus a schema marker, read from
`core/config/hook-registry.json` (override: `HOOK_DISPATCHER_REGISTRY`):

```json
{"schema": 1, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
  {"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/core/scripts/example-gate.sh", "timeout": 15}]}]}}
```

- A hook definition moves between the registry and settings.json unchanged.
  Block order and hook order are kept, because the sequential harness runs them
  in that order.
- Matching is the harnesses' own contract (rb-12503@ayoai-mind). `""` and `"*"` fire on
  every tool. A matcher made only of name characters, spaces, `|` and `,` is a
  list of exact names. Anything else is an unanchored regular expression
  searched in each spelling of the tool name; an invalid one fires on nothing.
  Case-sensitive.
- The Zak-Code harness answers to more than one spelling of a tool, so the
  sequential reading tests a matcher against the wire name plus its aliases
  (`SEQUENTIAL_TOOL_ALIASES`, pinned equal to the harness's own tables by a
  test). The parallel reading tests the wire name only.
- A regex can leave a tool out. presence-tick's PreToolUse block is
  `^(?!(Bash|bash|Read|read_file|...)$)` (the registry holds the whole list). A
  Bash call's start is ticked by bash-agent-inject and presence-tick returns at
  once for it, so the call would only pay to spawn it. The same holds for a tool
  that ends within seconds (Read, Edit, Write, Grep, Skill, ScheduleWakeup, ...):
  its own PostToolUse tick lands inside the call's wall, so a Pre tick adds
  nothing but a spawn on every such call. What a Pre tick does buy is coverage of
  a call still running, so only the tools that end within seconds are left out
  (walls measured for Read, Edit, Write, Skill, ScheduleWakeup and ToolSearch:
  the longest 131.5 s in 38,668 calls; the other names on the list are local
  file and state tools of the same class and were not measured). A tool that can
  run long, and any name nobody has met, still ticks at its start
  (g-375-80, g-115-13874). Name every spelling in an exclusion: the sequential
  reading selects a hook when ANY spelling of the tool passes the pattern, so
  `^(?!Bash$)` would still select it for the alias `bash`. Both presence-tick
  blocks also carry a 60 s `min_interval_s` (Throttle, below).
- A command is `bash $CLAUDE_PROJECT_DIR/<path> [simple args]`. Claude Code runs
  the string through a shell; the Zak-Code harness and the dispatcher split it into
  argv and then fill in `$CLAUDE_PROJECT_DIR`. Only this shape runs the same way in
  both, so `check` reports any other.
- In a settings.json the variable has double quotes around it:
  `bash "$CLAUDE_PROJECT_DIR"/<path>`. Without them the shell cuts the path at the
  first space, and in a project folder such as `My Projects` no hook ran at all
  (found 2026-12-25, repaired 2026-12-26). The registry's commands never pass a shell
  and work either way, so they stay bare: `hook_inprocess.py` and `hook_silent.py`
  hold those exact strings. `test_hooks_in_a_folder_with_a_space.py` pins both.
- Give every hook an explicit `timeout`. One without it is sized at each
  harness's own default (600 s Claude Code, 10 s Zak-Code). The live Post list
  has one such hook (`retrieval-pulse-hook.sh`), which is why its slot comes out
  at 610 s and not 170 s.

Build and inspect. Both read the live settings and write nothing there; the
second refuses an out-dir inside `core/` or `.claude/`:

```
py -3 core/scripts/hook_registry.py check
py -3 core/scripts/hook_registry.py candidate --out-dir <dir outside core/ and .claude/>
```

`check` fails when the registry plus the kept slots differ from the per-slot
hooks, when the structural validator refuses the candidate, when a tool event
does not carry exactly one dispatcher slot, or when a command is outside the
simple shape. The builder refuses a settings file that already carries the
dispatcher slot, so an installed pair cannot be re-split by mistake.

The slot's timeout is the worst single call under either harness plus 10 s: the
children's timeouts added up (sequential) or the longest one (parallel),
whichever is larger. It has to outlast the children, because a harness that
kills the dispatcher while a child is still inside its own timeout loses every
other child's answer, a deny included. The live values are the two slots' own `timeout` in `.claude/settings.json`: `hook_registry.dispatcher_slot` computes each from the registry, and the migration below raises a deployment's when a release adds a child.

### Needles: leaving out a child that cannot act

A hook entry may carry `"needles"`: bash extended regular expressions, exactly the
arguments its wrapper hands to `hook_bash_cannot_fire` (`_hook_bash_cheap.sh`).
Every needle is a necessary condition of the gate acting, so a payload that matches
none of them, is not empty and holds no backslash-u is one the wrapper approves in
silence before it reads its path library. `hook_registry.can_fire(spec, payload)`
makes that reading once, in the dispatcher, and a child it answers False for is not
started: the process the wrapper would have been is never created. On the Windows
desktop a process creation was measured at 19.2 ms, and at 35.6 ms with the host
loaded; this Linux box starts one in 0.13 ms (g-115-13874).

- Where. Parallel reading: once, on the original payload, which every child reads.
  Sequential reading: before each child, on the bytes THAT child would read, so a
  rewrite by an earlier child counts.
- Which hooks. The 17 PreToolUse Bash gates that call the helper. `parked-body-gate.sh`
  and `bash-agent-inject.sh` declare none and always run (the park gate decides on session state, which a needle cannot read, so it
  answers a session that is not parked in bash itself: g-115-14431). Over 188,004 real Bash
  payloads from one box's transcripts a call starts 2 to 19 of the 19 Bash children,
  5.4 on average, median 5 (the 62 payloads holding a backslash-u start all 19).
- What it will not decide. No needles; an empty or non-list value; a string outside the
  subset `ere_to_python` reads (literals, `.`, `\` before a metacharacter, bracket
  expressions with POSIX classes, groups, `|`, `* + ?`, `^`, `$`); an empty payload;
  one over `NEEDLE_PAYLOAD_LIMIT` (64 KiB); a backslash-u anywhere in it; any error.
  The child then runs. The gate is the safety and the skip only a saving.
- The port is bash's own reading. Bash matches in the C locale, so the payload is read
  as bytes (latin-1), `$` is the end of the string only, `.` crosses a newline and a
  bracket class means its C-locale set. Python's `re` reads none of that alike, so
  `test_hook_dispatch_needles.py` compares the port with `[[ $payload =~ $needle ]]`
  over a matrix of the places the two languages part, and with the real helper over
  a corpus. On the 188,004 payloads the two agreed on all 4,512,096 payload and needle pairs.
- The registry and the wrapper hold the same list twice, because a wrapper must stay
  runnable alone (a per-slot install, a hook run by hand). The test reads the wrapper's
  real arguments by running it against a stub helper and fails when the two differ, and
  when a Bash gate calls the helper without declaring its needles. Change a needle in both.
- The builder writes no needles: `candidate` derives a registry from per-slot settings,
  which have none. They live in the registry only.
- Each wrapper touches its own `core/logs/hook-fires/<gate>` sentinel before it checks
  the helper, so for a declared gate that file now records the last call whose payload
  held a needle, not the last call. `hook-fire-audit.sh` reads six hooks, none of which declares needles.
- The Edit and Write gates test the decoded `file_path`, not the raw text: see Path needles, below.

### Path needles: leaving out an Edit or Write gate for a path outside its scope

A hook entry may carry `"path_needles"`: extended regular expressions, one of which the call's
`tool_input.file_path` must match for the gate to act. `can_fire` reads the payload as JSON, takes the
path, reads every backslash as a slash (what the gate's own hint does to the path it is given) and
leaves the child out when none of them matches. It is the engine of `needles` above: the same subset of
regular expression, the same reading bash gives it (the path as UTF-8 bytes, read as latin-1), the same
refusals. It reads the DECODED path because a Windows path arrives in the text as `C:\\...`, and the
same words in an edit's body are not a path.

- Which hooks. The three PreToolUse `tree-write-fence.sh check` entries (Write, Edit, MultiEdit), whose
  scope is `knowledge/tree.*\.md$`. The wrapper's `_in_scope_hint`, `tree_write_fence.in_scope` and the
  registry's expression are one predicate three times; `test_hook_dispatch_path_needles.py` compares
  them over 552 paths (the wrapper's hint run as written, in bash), and all 18,685 real Edit and Write
  calls in one box's transcripts agreed. The PostToolUse `record` entries of the same wrapper are not
  declared: the post side belongs to g-115-14502. One more entry declares path needles, on the
  Read side: `read-path-resolve-hook.sh` (g-115-8127) declares `(^|/)(world|meta)/`. That is a
  necessary condition and not the decision: the configured world root has a `world/` segment
  too, and the hook leaves that path alone. A Read of any other path never starts it.
  The Grep, Glob and LS entries (g-378-17410, g-391-424) declare `(^|/)world(/|$)` and
  `(^|/)meta(/|$)` on `tool_input.path`: those tools take a directory, so the bare root (`world`,
  `meta`) is a path they carry (g-378-17922). `can_fire` reads `path` only for a call it is told is
  one of the three, so both semantics hand it the tool's name.
- What it will not decide. An empty or unreadable list; a payload that is not JSON; no
  `tool_input.file_path`, or one that is not a non-empty string; a path over `PATH_LIMIT` (4096
  characters, which bounds the backtracking of a `.*`); a lone surrogate. The child then runs. A hook
  that declares `needles` too is left out when either says it cannot act. A repeated key resolves as
  the hooks' own python line resolves it (the last wins).
- Why it saved most on the Windows desktop when it was declared. The wrapper's bash front-end (`_hook_payload.sh`) then
  served only a path with no backslash, control or non-ASCII character, and every Windows path has backslashes. Since
  2026-12-17 it serves a Windows payload whose only escape is the doubled backslash (g-378-18696 took it in the path,
  g-378-18700 in the prefix before it), so an unserved call is the exception on that host too. An
  unserved call pays a python line, a session-binding read and a second python before
  `tree_write_fence.py` answers `not_scoped`: 9 or 10 process creations against 2 for a served path
  (`strace -f` of the wrapper, one Linux box, counts only). Through the whole dispatcher event for an
  out-of-scope path, on the registry at `d637abdab5` (13 children for Edit, 12 for Write, presence-tick
  included; `strace -ff`, five alternations, the same count every time): Edit 77 to 68 creations on an
  unserved path and 67 to 65 on a served one, Write 69 to 60 and 59 to 57. For a path in scope nothing
  changes (87, 89, 79, 81 before and after) and the fence still speaks. A registry that runs presence-tick
  on fewer tools starts fewer children and lowers every total here by presence-tick's launches; the
  fence's saving is the difference between the two columns.
- How often. The fence is left out of 18,552 of 18,685 real Edit and Write calls (99.29%) in that box's
  transcripts; 133 are in scope. The desktop's mix is not measured, and nothing here is a Windows wall time.
- Not yet declared, each needing its own proof that the gate does nothing for the path:
  `pre-edit-context-gate.sh` and `retrieval-floor-gate.sh` (a bash `_in_scope_hint` each),
  `tree-growth-gate.sh` (a raw-text `case` on the payload), and the wrappers that start python at once.

### Throttle: a silent recorder at most once per interval

A hook entry may carry `"min_interval_s"`: the dispatcher then starts that child at most once per that
many seconds for one session and one tool event (`hook_dispatch.throttled`, 2026-12-13). The stamp is
`core/logs/hook-throttle/<session>.<event>.<script>.<hash of the command>`. A call inside the window does
not start the child; any other call touches the stamp first and then starts it, so a slow or failing child
cannot re-fire on every call. One session never holds back another, and the two events keep separate
windows.

- Which hooks. `presence-tick.sh`, on both of its blocks, at 60 s. It is a recorder and never answers, so
  leaving a start out changes no decision. What changes: its presence record (`world/presence/<agent>.jsonl`)
  is written at most once a minute per session instead of once per call. A grep of core, .claude, mind_api
  and the world scripts (2026-12-13) found no script that decides anything on that file: `presence-read.sh`
  has no caller, and `liveness_check.py` leaves it out on purpose. Its liveness tick goes through
  `_shared_tick.maybe_tick`, which ticks at most once per `SHARED_HEARTBEAT_INTERVAL_S` (600 s) anyway, so
  a tick can come at most one window late. The tightest reader of a Body's carrier, `gates/body_hold.py`,
  allows 100 minutes.
- Why. On the Windows desktop under load (2026-12-13: CPU at 100%, one bash start 1.7 to 2.9 s), this hook
  ran out of its 5 s timeout 22,012 times in one day, 72% of them after a call. Replayed over the 14,045
  presence records kept on that box, a 60 s window per session leaves out 83% of the PostToolUse starts
  and 74% of the PreToolUse ones (30 s: 74% and 62%; 300 s: 95% and 91%).
- What it will not decide. No window (absent, or not a positive finite number); a child that declares
  `needles` or `path_needles`, since a gate is judged on every call and the key is ignored there; no
  session id, or one that is not a plain name; no `core/logs` folder; a stamp it cannot read or write.
  The child then runs. A stamp dated in the future (the clock stepped back) is re-anchored and the child
  runs (guard-1529@ayoai-mind).
- Only for a child whose answer is always silent. A gate behind a window would let every call inside the
  window through unjudged.
- A stamp no call has touched for a day is removed when the next new stamp is made, so the folder holds
  about a day of sessions.
- Reading the effect. Presence records about a minute apart in a busy session are this window, not a slow
  writer (guard-4146@ayoai-mind). `test_hook_dispatch_throttle.py` pins the behaviour.

### Steps: a counter that counts scripts, not the commands a script runs

A hook entry may carry `"per_step": true`: in a session that runs its tools from scripts, the dispatcher then starts that
child for a script and not for the commands the script runs, and never for a wait (`hook_dispatch.off_step`, 2026-12-19,
g-306-795).

- Why. In such a session the model's tool is the script (`REPL`), and every shell command, read, edit or agent call a
  script makes reaches the hooks as a call of its own. A child that counts calls then counts commands. The zero-retrieval
  pulse, set to speak after 15 calls with no consultation, spoke on nearly every script of one session, twice within
  three scripts of two real retrievals.
- How. Every `REPL` call leaves `core/logs/hook-scripted/<session>` at its first hook, the one before the script runs,
  so the stamp is there before the script's first command. A `REPL` call starts the child. From then on no other call of
  that session starts it. A `Poll` call, the wait for a script, never starts it. A session that has made no script call is not
  held back at all, so a session whose model calls Bash, Read and Edit itself counts as it always did.
- Which hooks. `retrieval-pulse-hook.sh` only. Its count, its threshold and its reset are unchanged: the filter decides
  which calls reach it, ahead of both its launcher and its `in_process` answerer.
- Only for a child that advises or records. A gate behind this key would let every command of a script through unjudged,
  so the key is ignored on a child that declares `needles`, `path_needles` or `silent_when`, the rule `min_interval_s`
  follows: that child is judged on every call.
- What it will not decide. Any value but the literal `true`; no session id, or one that is not a plain name; no
  `core/logs` folder; a stamp it cannot read or write, or a stamp path that is not a file. The child then runs.
- A stamp no script has touched for a day is removed when the next new stamp is made.
- Reading the effect. In a scripted session the pulse's "N tool calls" are N scripts. `test_hook_dispatch_per_step.py`
  pins the behaviour.

### Silent checks: leaving out a child whose launcher would exit at once

A hook entry may carry `"silent_when": "<check>"`. The check is a function in `core/scripts/hook_silent.py` that
reads, in the dispatcher's own process, the cheap exit that launcher takes before it sources the path helpers or starts
python. When the check says the launcher would take that exit for this call, the child is not started
(`hook_dispatch.passes_in_silence`, 2026-12-14). Needles cover a gate whose cheap exit is "the payload lacks these
expressions"; a check covers a cheap exit that also reads files.

- Which hooks. Seven launchers, on every block that runs them: `parked-body-gate.sh` (the session has one binding and
  no parked Body manifest), `claimless-advisory-gate.sh` (no Body of the session is closing),
  `sealed-surface-gate.sh` (its needle cache is current and the payload matches none of it), `stop-signal-relay.sh`
  (no agent holds a stop or stall signal file), and `iteration-close-reminder.sh`, `deploy-detect-hook.sh` and
  `context-reads-record-bash-fetch.sh` (the payload lacks the words their first `case` looks for).
- Why. Where starting a process is slow, these children were started on nearly every call only to exit. Measured on a
  loaded Windows box (2026-12-14), the same payloads with the old and the new registry in turn: a plain shell call
  started 4 children before it and 7 after it, and now starts 1 and 3; a file read started 5 and 5, now 3 and 4. The
  dispatcher gave the same answer either way. The wall of one call moved little, because in the parallel reading the
  wall is the slowest child that still runs; what falls is the number of processes started while the box is busy,
  which is what ran children out of their timeouts.
- What a check may say. True only when the launcher would exit 0 with nothing on stdout. A payload it cannot read (a
  NUL byte, or text that is not UTF-8 where the launcher matches text), a file it cannot read, an unknown check name,
  a command other than the one the check answers for, or an error all run the child. A check never writes and never
  starts a process. Where it reads less exactly than the launcher, it leans toward running the child.
- One command each. A check answers for one exact command string (`PREDICATES`). The same script with an argument is
  another command and always runs.
- What is lost. A child left out does not touch its `core/logs/hook-fires/<name>` file, as with needles and the
  throttle. `hook-fire-audit.sh` reads none of the seven.
- No window beside a check. `min_interval_s` is ignored on an entry that declares `silent_when`.
- Changing a launcher. Its cheap exit and its check change in the same change. `test_hook_dispatch_silent.py` runs
  each real launcher beside its check in a scratch project: a call the check leaves out must be one the launcher
  answers with exit 0, empty output and no python started, and each launcher has a control call that reaches python.
- What that comparison found on its first run against a live box. `parked-body-gate.sh` compared the `body_state`
  line byte for byte, so a manifest written with CRLF line ends never matched and the launcher started python on every
  shell, write and edit call on Windows. It now reads CRLF as LF. A check that mirrors a launcher exactly also shows
  when the launcher's cheap exit is not being taken.

### Answers worked out here: a child the dispatcher speaks for

Needles, windows and silent checks leave out a child that has nothing to say. `bash-agent-inject.sh` has something to say on
every shell call: it puts the agent's identity before the command. So its process was the one start no call could save, and
every command waited for it (g-378-18700, 2026-12-15).

A hook entry may carry `"in_process": "<name>"` and `"answers_on": [<kinds of box>]`. The name is an answerer in
`core/scripts/hook_inprocess.py`: a function that works out, in the dispatcher's own process, all that its child would print
for this call. Where `answers_on` names the kind of box the call is on, that answer is the child's and no process starts
(`hook_dispatch.child_result`). Everywhere else the child runs as ever and the two are compared. The kinds are `windows` and
`posix`, and `sequential-windows` and `sequential-posix` for the harness that runs its hooks in turn.

- What an answerer may say. Only an answer it can show to be the child's: exit 0, the same stdout, nothing on stderr. It reads
  and never writes; it hands back the writes the child would have made, and they are made only when its answer is used. For
  any other call it declines, and the child is started. `bash-agent-inject` declines a session without exactly one plain
  binding, a command the F4 gate might refuse, a command near the Windows argument limit, a pasted
  identity prefix, a heartbeat that is due, a stop that is pending, a Windows checkout without the two programs of
  `.python-shim` (the child makes them, by sourcing `_paths.sh`) and an interpreter of MSYS. It is the same `decide()` that
  answers the launcher's common call on Linux (`_bash_inject_fast.py`), so the rules are written once.
- One command each, as with a check: the string beside the name in `ANSWERERS`. A name nothing has, another command, an error
  in the answerer, something that is no answer and one still running after 2 seconds all start the child (`in-process-failed`).
  Once an answer is used its child is never started, so a call cannot leave its traces twice; writes that fail there are
  `in-process-commit`.
- What is compared. The exit code, stdout and stderr, and what the child left on disk beside what the answerer would have left:
  for `bash-agent-inject` the resolved-agent memo, the command's in-flight window and the stamp of the heartbeat tick. On Linux
  the child is that same `decide()` on every common call, so a `match` there is a reading of the environment the dispatcher
  hands over, not of the rules; `test_hook_inprocess.py` holds the rules against the unchanged hook.
  Calls of one session run side by side, so a file that every call rewrites is read while a sibling call may be writing it: a
  memo that already names the agent is written over in place and never emptied on the way. The two `mismatch` rows of the
  first Windows count (2026-12-15 and 2026-12-16, 2 in 5,844 compared calls, both `files unlike: memo` beside an identical
  answer) are read as readers in that gap. That is a reading, not a measurement: the rows recorded neither the session nor
  what the memo held, and at that rate a later count with no mismatch does not by itself confirm it. The same gap could leave
  a sibling call with no agent to fall back on, which is why the writers changed. (g-378-19320, 2026-12-20: the same class of
  reader-in-the-gap reached the compare itself. `_open_window` wrote the command's window with `O_TRUNC` and a full write, so a
  sibling call that rewrote the window between the answerer's read and the compare's child's read left the child half an answer
  and the pair read `mismatch` though the answer was right; and a sibling call that removed the goal checkpoint the answerer had
  read left the child re-deriving from a checkpoint that was gone, so the two answers part at the clause and the pair read
  `mismatch` again. The window is now written whole in one rename (`os.replace`), so the window a compare reads is never the
  half-emptied one a sibling leaves; and when a goal clause the answerer built is gone by the compare's read, `unlike()` names
  `checkpoint` and the pair is counted `unpaired`, never claimed as a mismatch. The version is raised to 3 so the tally starts
  again at the new verdict semantics.)
- The tally. An asked call adds one byte to `core/logs/hook-soak/<name>.v<version>.<kind>.<verdict>`, so
  `ls -l core/logs/hook-soak` reads it: `answered`, `declined` and `failed`; `commit-failed` beside an `answered`; and for a
  compared call `match`, `mismatch` or `unpaired` (the child gave no verdict to compare with, or the answerer says that the
  calls beside this one moved what both were worked out from). An entry nothing answers for is
  a `failed` of the name `unknown`. The anomaly log describes the first 200 calls of each `failed`, `commit-failed` and
  `mismatch` tally, and none where the tally cannot be written. A mismatch says both lengths, the byte where the two part and
  which file is unlike, never the text, because a command can hold a secret. For the memo it adds in brackets what the memo
  held (`empty`, `missing`, `unreadable` with the error, or `other` with its length), how many seconds before the read it was
  last written, and the first eight characters of the session id: enough for the row to say which way of differing it met.
  Two calls that end in one moment can add one byte between them on Windows. A call made by a test run
  (`PYTEST_CURRENT_TEST` in its environment) is counted nowhere, so a suite that drives the live dispatcher adds nothing to
  the evidence. Version is the answerer's number in `ANSWERERS`: raise it when what the answerer decides or leaves on disk
  changes, or when what its launcher leaves changes, and the tally starts again.
- When a kind of box goes on the list. A new answerer goes in with `"answers_on": []`. A kind is added once 5,000 real calls
  on a box of that kind read `match` and none reads `mismatch`. A mismatch is explained and fixed first, never averaged away.
- Going back is one edit: take the kind off the list. The next call starts the child again.
- What is lost. Everything else a start of the child does. A hook that touches its `core/logs/hook-fires/<name>` file no longer
  does, as with a child left out, unless the answerer's `commit` leaves it (the Read gate's does; `bash-agent-inject.sh` has
  none). The launch ledger counts the processes a call started, so an answered child lowers the number in that file's name.
- What it saves. The PreToolUse slot on an ordinary shell command, on a Windows box at full load (2026-12-15, 20 rounds, the arms
  interleaved): median 2.45 s as it was, 2.20 s while comparing, 1.73 s while answering; lower quartile 1.79, 1.73 and 0.86 s;
  an empty `bash` beside them 0.18 s. Comparing costs nothing that shows.
- Changing the launcher, `bash-agent-inject.py` or `decide()`. They change together. `test_hook_inprocess.py` runs the answerer
  beside the real launcher over the whole corpus of `test_bash_agent_inject_fast_path.py`, on Windows too, and compares the
  answers and the files both leave. It caught each of 78 bugs planted on Windows and 69 on Linux.
- The two Read hooks (`context-reads-gate`, `context-reads-record`; `_context_reads_fast.py`), compared until their tallies
  allow more. The gate has been answered on `windows` since 2026-12-23 (g-378-18700: one Windows desktop read 6,501 `match` and
  no `mismatch` at version 2) and is compared on every other kind; the recorder is compared on every kind of box. Its
  tally restarted at version 3 on 2026-12-24: after version 2 began, the engine call both sides make came to record the
  identity files (`self.md`, `program.md`) and to stamp each full read of a file the gate can refuse, which changes
  what both leave on disk. Each speaks only for a payload the launchers read in bash (`served()` restates
  `hook_payload_try partial_sid_fp`; `test_context_reads_fast.py` sends a named set of payloads and a generated set through
  both). Until 2026-12-17 that reader served no real payload of a Windows box: the transcript path and the working folder in the
  prefix of a payload carry doubled backslashes and the prefix took none, so both answerers declined every call there (all 836
  gate calls and 795 record calls of one desktop). The prefix now takes that one escape, as the file path does (g-378-18700),
  and the tallies start again at version 2. On that desktop, the same Read sent through the real dispatcher in the form the
  reader takes and in a form it refuses (20 rounds, interleaved): the PreToolUse event a median 0.59 s against 2.19 s, the
  PostToolUse event 1.89 s against 2.27 s. In its first eight minutes the gate answerer matched the child on 39 of 39 calls and
  the recorder on 20 of the 39 it was asked (it declined the other 19, most of them before its scope memo was a minute old).
  - The gate answers where its launcher leaves before it loads anything: an empty path, a ranged read, a path its scope hint
    turns away. The hint turns away only an absolute path whose every name is written plainly, read in lower case: no doubled
    separator, no name that ends in a dot or a space (the dot segments are two of those), no `~` and no colon past the drive.
    `context-reads.py` judges the resolved path, and each of those can spell a path in scope without the words the hint looks
    for: a Windows host opens the same file for every one of them (measured 2026-12-17), and a relative path depends on the
    folder it is read from. `_hinted` restates the rule; `test_context_reads_fast.py` runs it beside the launcher's own function
    over one set of paths, both ways, and `test_hook_scope_hint_forms.py` holds the gate, `context-reads-invalidate.sh` and
    `pre-edit-context-gate.sh` to it on every kind of box. A link whose own name hides the words is beyond a check of the text.
    Its `commit` leaves the `core/logs/hook-fires/context-reads-gate` file as the launcher's first line does, and
    like that line goes on where the file cannot be left. Compared, the file must be empty and carry a time no earlier than
    the call itself (less two seconds). Every other read is declined, so a refusal and the deleted-path advisory are always
    the child's own.
  - The recorder answers from a scope memo, `core/logs/context-reads-scope/<session id>`: one line that a `gate` or `record`
    start of `context-reads.py` leaves when all of these hold: the dispatcher told it to (below), the start was given a
    session id of the usual form, the session has one `binding.yaml` and it is under the agent the start ran as, and the memo
    on disk is a minute old or more (a younger one is left as it is). It holds the scope that start built, the session's
    folder, and a length and a checksum (never the text) of every watched place: the names in the agents folder, each agent's
    `local-paths.conf`, this session's `binding.yaml` under each agent, the names in the `.mind-data` folder and its
    `.env.local`, and the code that works a scope out (each module the start had loaded from `core/scripts/` by then, and the
    shell files its launcher goes through; a module loaded later in the start is not on the list). The line also carries a
    checksum of itself: starts that write at once can leave a file that mixes their lines, and such a file is no memo.
  - A start works its scope out first and looks at the watched places afterwards, so one start cannot show that nothing
    changed between the two. A memo is therefore served only once it is confirmed: the memo it replaced was left a minute or
    more before by a start that built the same scope from places that read the same. No hook lives a minute, so one change
    cannot fall into that gap of both starts (a wall clock set forward between two starts can make them look a minute apart;
    the 15 minutes below bound that). A new session, and any change at a watched place, is left to the child until two starts
    a minute apart agree.
  - The answerer reads each watched place again and declines unless the memo is confirmed, all places read the same, the
    session's folder and the world folder the scope names are still there and the memo is under 15 minutes old. Those 15
    minutes bound what the list does not show: a link in one of the scope's paths that is pointed elsewhere, a write root
    that is removed. Answering, it makes the engine call the child makes (`run_record`), and `test_context_reads_fast.py`
    records each of a set of calls both ways, by that answer and by the real launcher, and compares the whole scratch tree.
    Compared, it reads the tracker once the child has ended and names what is unlike: `tracker(<missing, header, lacks-full, lacks-partial or
    has-unexpected>,<first 8 characters of the session id>)`. A ranged entry beside a whole one is not unlike: a ranged and a
    whole read of one file in one message can leave both. A tracker that reads unlike is read once more after a short pause,
    because the calls of one message write it side by side.
  - The memo is written and trusted only for a call whose dispatcher had none of `PATH_ENV_NAMES` (`hook_dispatch.py`) in its
    environment; it tells its children so with `HOOK_PATHS_FROM_FILES=1`. A session started with a name on that list set is
    therefore always left to the child. `WORLD_DIR`, `META_DIR`, `AGENT_DIR` and `PROJECT_ROOT` are not on it: the shell
    resolver sets each before it reads it, and `test_context_reads_fast.py` holds a launcher run with all four set against one
    with none.
  - What an answered recorder does not leave: the launcher's try at the service hop and its count, compiled-module files, and
    a renewed memo. A memo past 15 minutes is not trusted, so that call is left to the child, whose start renews the memo and,
    where nothing changed, confirms it. Where the service hop answers the recorder that script does not start, and only the
    gate's starts renew it.
- The zero-retrieval pulse (`retrieval-pulse`; `_retrieval_pulse_fast.py`), compared on every kind of box until its tally
  allowed more (g-378-18700, 2026-12-17), answered on `posix` since 2026-12-19 (g-378-19207: each of six `posix` seats read
  5,877 to 12,933 `match` at version 2, 62,665 in all, and none had a `mismatch`, `unpaired` or `failed` file) and on
  `windows` since 2026-12-24 (g-378-18700: one Windows desktop read 5,124 `match` at version 3, no `mismatch` or `failed`
  file, 763 calls `unpaired`), and still compared on every other kind. `retrieval-pulse-hook.sh` runs after every call of
  every tool, and almost every call is a silent tick: one more in `body-context-reads-pulse.txt` beside the session's tracker,
  and nothing printed. The answerer speaks for that tick and leaves every other call to the child.
  - Whom it answers for. A payload whose first key is a plain session id, from a dispatcher with none of `PATH_ENV_NAMES` in
    its environment, for a session with exactly one flat `binding.yaml`, under an agent that has a `local-paths.conf`. The
    binding is read as the injector reads it (`_flat_binding`).
  - What it leaves to the child. A call the held-goal news is due on, or may fall due on within three seconds: the launcher
    reads the clock after the answer was worked out, and the child then writes the stamp and starts an interpreter. A tick
    that fires: the child also writes to stderr and to the gate log. A session whose counter has no place to be kept.
  - What it answers with nothing to leave. A loop session with no news due, whose launcher leaves at once, and a pulse
    switched off by `RETRIEVAL_PULSE_THRESHOLD`.
  - The count is the engine's, written once. `context_reads.retrieval_pulse_step` says what a tick says and the state it
    leaves, and writes nothing; `run_retrieval_pulse` is that step and its write; the answerer's `commit` is the same write.
  - Compared, nothing is allowed for by number. Calls of one session run side by side and each rewrites the counter. The
    first version allowed for six calls beside one; within half an hour of its start nine ended together, one child fired
    where the answer said nothing, and the tally held two mismatches that were none (2026-12-17). The answerer is handed
    the child's result and reads the counter back. A `match` is a child that said nothing and a counter that reads exactly
    what the answer would have left. A `mismatch` is a counter nobody has written since the answer was worked out, one
    that cannot be read, one that holds a count no recorded retrieval explains, or a child that said anything but this
    pulse's own advisory at this threshold. Everything else is what the calls beside it leave: `unpaired`. What is unlike
    is named in numbers only: `pulse state (expected <count>:<streak>, found <count>:<streak>)`, or `not written`. One thing a
    child says belongs to no tick: the held-goal news, which can fall due between the answer and the launcher's reading of the
    clock (more than the three seconds later on a loaded box), or follow a claim made in between. Told so, where no news was due
    at the answer, it is `unpaired` (answered, the news goes out on the next call); told by a child on time it is a `mismatch`.
    Version 3, after a Windows desktop read one such news as a mismatch on 2026-12-23 and so did not go on the list.
  - `test_retrieval_pulse_fast.py` runs the answerer beside the real launcher over a table of sessions, on Windows too, and
    compares what both say and every file both leave. On Linux it and `test_hook_inprocess.py` caught each of 86 bugs
    planted in the answerer, the engine, the comparison and the registry entry.
  - What it costs where it runs. In a fresh `python -S` with `json` loaded, as the dispatcher has it, loading the answerer
    and working out one tick took a median of 58 ms on a Windows desktop (5 starts, 2026-12-17). The child it stands for
    is a `bash` start and a `python` start.
- The Bash edit recorder (`bash-edit-record`; `_bash_edit_record_fast.py`; g-378-19178), answered on `windows` since
  2026-12-23 (g-378-18700: a Windows desktop read 19,748 `match` and no `mismatch`, at least 16,000 of them after the recorder's
  last change on 2026-12-22, and its 6 `failed`, each an overrun of the deadline, started the child) and compared on every other
  kind. `bash-edit-record.sh` runs after every shell call and prints nothing: what it does is on disk, so what is compared is what
  the child left. The engine has two halves, which both sides call: `find_rows` works out the rows
  and writes nothing, and `write_rows` appends them and only then closes the window of the command (a scan beside it reads the
  windows before the log, so it finds the window still open or the rows). The window is closed only while it is the one that
  was there before the scan: a command of the same text started during a slow scan keeps its own.
  - Whom it answers for. A payload whose first key is a plain session id, from a dispatcher with none of `PATH_ENV_NAMES` in
    its environment, for a session with exactly one flat `binding.yaml`, a cursor that holds plain digits and no scan a daemon
    still owes (`.bash-edit-pending`). `commit` leaves what the launcher leaves, with the cursor written last: the rows, the window
    closed, the cursor. The dispatcher abandons a commit at its deadline and starts no child after it, so one stopped on the way
    leaves the cursor, and the next call scans the window again. A row a call beside this one logged since the walk is not
    appended again, nor one the Write/Edit recorder of another agent logged.
  - Compared, nothing is allowed for by number. All calls of an agent share one cursor and one log, so a difference is a
    `mismatch` only where no call beside this one can have made it: a file found here with no row, where it has not moved since
    and no other window is or was open; a row credited otherwise, where no window that could count for that change has opened
    or closed and the row names no session seen at neither read of the windows; a row of the recorder (the Write and Edit
    recorder marks its own `rec`) for a file not found here, where the file keeps that time before and after the same walk
    against an empty log and that walk does not name it either (a Windows listing can lag behind a file a writer holds open);
    a cursor not moved, or the window still open, where no other window is or was. A log rewritten beside the call (a prune,
    a commit) and a daemon scan still to run are `unpaired`: the daemon replies before it scans, so the compare waits up to a
    second for `.bash-edit-pending` to go. It asks the walk again only with time left in its two seconds, since a compare that
    overruns is tallied as a `mismatch`. A change that the log or windows of another agent say otherwise about than they did to the
    walk is not compared either: the engine leaves out what their Write/Edit recorders logged and names nobody where a command of
    theirs can have made a change (g-378-17490), and `find_rows` hands the compare what it read of them.
  - Where it reads less. A window left by a refused command stays until it expires, and while one is open the missing-row,
    cursor and window checks read `unpaired`. Two calls of one session with the same command text at once share one window,
    so a compare of such a pair can read `mismatch`.
  - A window is read by every recorder beside its command. Windows refuses to delete a file another process has open, and in a
    run of 40 sessions at once three windows stayed behind (`PermissionError`), so `close_window` now tries again for a moment.
  - `test_bash_edit_record_inprocess.py` runs the answer beside the real launcher over a table of sessions, on Windows and
    Linux, and the 33 bugs planted in the answerer, the engine and the close were each caught on both.
  - What it costs where it runs. On a Windows desktop an answer took 73 to 111 ms on the real checkout (3 calls, 2026-12-21),
    and while it is compared the child starts after it, so every shell call waits that much longer until a kind is answered.
- The before-call presence tick (`presence-tick`; `_presence_tick_fast.py`), compared on every kind of box (g-378-18700).
  Before a call, `presence-tick.sh` only calls `_shared_tick.maybe_tick` and prints nothing: a worker Body's carrier is ticked
  where a tick is due, an assistant seat's claims are renewed, other sessions get nothing. The answerer speaks only for a call on
  which that does nothing, and it writes nothing and starts nothing: a call with a tick due, and every assistant seat, is the
  child's. After a call the child also writes the presence record, whose `goal_id` it reads from the team-state YAML, which a
  `-S` interpreter cannot load, so that call stays the child's. A `match` is a silent child that started no tick. On a
  Windows desktop the dispatcher's log held 663 `presence-tick.sh` starts cut off at their 5 s limit from 12-22 to 12-23
  08:58 UTC, 255 of them before a call. An answered kind starts no before-call child for a call the answerer speaks for; it
  still declines every assistant seat, and the loop session while its renewal stamp is due.

## Reading the hook list

Once the pair is installed, `settings.json` names the two dispatcher slots and the
nine kept ones, and the rest of the list is in the registry. Anything that asks
which hooks are registered, for which tool, or which scripts they run reads
`hook_registry.effective_settings(settings)`, never the `hooks` key of the file.

- **What it returns.** The settings as separate slots would list them: each tool
  event is the registry's blocks in the registry's order, each kept slot is joined
  into the registry block with its matcher, and the dispatcher slot is gone. The
  join matters: the builder splits a block that holds both protected and other hooks
  (Write, Edit, MultiEdit) into a registry part and a kept part under one matcher,
  and a reader keyed by matcher expects the one block it had. A kept slot whose
  matcher the registry lacks follows the registry's blocks. Other events are
  untouched and the input is not modified.
- **Before the install it is the identity.** Settings without the dispatcher slot
  come back as the same object, so a repointed reader answers the same before and
  after the install and changes nothing today.
- **What it does not keep.** The hooks and the blocks are the per-slot file's; the
  order of a kept hook against a moved one inside a split block is not (`check`
  compares the same way). A reader that needs that order has no source for it once
  the pair is installed.
- **It fails loud.** `registry_path()` (also the engine's) names the registry. With
  the slot present and the registry missing, unparseable or not an object with a
  `hooks` object, it raises `RegistryUnreadable`, so two slots are never read as the
  whole list. The one runtime reader, `scripts-referenced-gate.py`, treats that like
  any unreadable settings file (an empty set, so its static exemptions apply); the
  wiring tests let it fail.
- **A test holds the rule.** `test_every_reader_of_the_hook_list_goes_through_the_accessor`
  scans the Python files under `core/` and `mind_api/` that name settings.json and
  parse its `hooks` key, and fails on one that does not call `effective_settings(`.
  Its allowlist (`_MAY_READ_RAW`, each entry with its reason) holds the accessor, the
  anchor (it validates the file being proposed), the dispatcher tests, and a test of
  the Zak-Code settings file, which carries a non-tool event. The scan sees a
  Python file that writes the name `settings.json` in its text. It does not see a
  reader that builds the name from pieces or imports the path, a shell reader, or
  prose. Nor does it see a reader that never parses the `hooks` key and searches the
  whole file as text: `test_bare_bash_authoring_gate_telemetry.py` looked for its
  gate's name in `json.dumps(settings)`, passed the scan, and went red on the pair
  tree (2026-11-01: one red in the 1593 tests of the 62 files that name settings.json
  or a hook; repointed). What catches that shape is running those files on a pair tree.
- **A test that builds a pair from the tree's own list starts from the accessor.** The
  builder refuses an installed pair, so a test that feeds it the tree's settings.json
  takes `effective_settings(...)` of the file first: the file itself while it is
  per-slot, the reconstruction once the pair is installed. `_live_settings()` in
  `test_hook_dispatcher.py` is that start, and the stdin-timeout grants test and the
  scripts-referenced gate's live-settings test take the same one. Measured 2026-10-31
  on a worktree of main with the pair installed (settings.json from `candidate`, the
  registry at `core/config/hook-registry.json`): 12 tests in 21 hook-related files were
  red before this (10 in `test_hook_dispatcher.py` and the two just named), 0 after,
  with 911 collected both times (908 passed, 3 skipped for want of a Zak-Code checkout)
  on the pair tree and on the per-slot tree. An accessor that returns its input turns 16
  of the 79 tests in those three files red on the pair tree, and one that drops the
  registry's blocks turns 7 red. Take the view before a test spoils
  `HOOK_DISPATCHER_REGISTRY`: on a pair the view reads the registry. Who adds a hook
  after the install still has no per-slot file to start from (Known gaps).

## One call

1. Read the payload from stdin, bounded to 8 s (the bound `hook_helpers` uses).
2. Pick the semantics (below), read the registry, select the children for this
   event and tool. A child whose needles the payload lacks, or whose path needles
   its file_path lacks, is left out (Needles and Path needles, above).
3. Run them: all at once (parallel) or in list order (sequential), each in its
   own process group with its own timeout. A timed-out child's whole tree is
   killed. Each child is handed the payload on a pipe that is then closed, and
   `HOOK_DISPATCHER_STDIN_EOF=1` in its environment, so a hook that cannot bound
   a pipe read (Windows) may read to EOF instead (g-115-14502).
4. Fold their answers into one JSON document on stdout and exit 0. In the
   parallel reading the children's stderr is forwarded, prefixed with the script
   name.
5. Touch `core/logs/hook-fires/hook-dispatcher-<pre|post>` and append anomalies
   to `core/logs/hook-dispatcher.jsonl` (both only when `core/logs` exists). A row is
   the anomaly's own keys plus `ts` (second resolution), `event` (`pre`|`post`), `sid`
   (`MIND_SID`, or null) and `pid` (the dispatcher process). The rows of one call
   share a `pid`, so a reader counts calls by `(pid, ts, event, sid)` (`call_key` in
   `hook_dispatch_log.py`): `(ts, sid, event)` alone merges two calls of one session
   inside the same second. A pid is reused over time, so never group on it alone. A row
   written before the key existed has no `pid`; it is counted by `(ts, sid, event)` in a
   bucket of its own and never joined to a call that has a pid. Two residuals remain: a
   pid reused inside one second reads as one call, and `ts` is stamped row by row, so a
   call whose rows straddle a second boundary reads as two.
6. Count the call in the launch ledger (same `core/logs` condition, and only for a call
   that has a tool name): add one byte to
   `core/logs/hook-launches/<day>/<pre|post>.<n>.<tool>`, `n` being the number of children
   the call started and `<tool>` the tool name cut to `[A-Za-z0-9_-]` and 80 characters.
   A child that could not start is not one, and a sequential chain stopped by a block
   counts only the children it reached. The name is the key and the file's size is the
   count, so `ls -l core/logs/hook-launches/<day>` is the whole table and a host that may
   only be counted (the owner desktop) is read by names and sizes alone; the reader is
   `read_launches` in `hook_dispatch_log.py`. The anomaly log names the children that gave
   no verdict and cannot say how many started, so the ledger is the denominator of its rate:
   a day's `gating_timeouts_by_day` over that day's `launches.by_day.<day>.pre.children_started`,
   whole days only (a ledger's first day starts part way through). It is written after the
   rows, so a ledger that cannot be written never costs a row. A call the harness kills
   before the dispatcher answers writes nothing, an internal error counts no launch, and
   two dispatchers appending in the same instant on Windows may lose a byte (inferred, not
   measured on a Windows host), so a count is a minimum by that much. Nothing prunes it: a
   day holds one file per distinct (event, width, tool) and a byte per call, and `rm -r` of
   an old day reclaims it. A child expiry rate for one hook is that hook's expiries over the
   calls of the tools its matcher selects, taken from the ledger's per-tool counts. That
   denominator is exact only for a hook that declares neither needles nor path needles and
   is not answered in-process on the box: a hook that declares either is left out of a call
   whose payload matches none of its needles, or whose `file_path` matches none of its path
   needles (Needles and Path needles, above), and an answered call starts no child, so the
   calls of its tools over-count its launches and a rate read this way is a lower bound. The day's rate above is unaffected, its denominator being
   children started. The ledger's `widths` no longer say whether the registry held still:
   on a parallel host a call starts only the selected children that no needle rules out, so
   a tool's width varies with the payload by design; the history of
   `core/config/hook-registry.json` says whether the registry changed. A test that runs the
   dispatcher as a process needs a project dir of its own:
   the dispatcher writes under the `core/logs` of the project it is given, so a run against
   the live tree adds its calls to the real counts (the pgrep gate's dispatcher test did, two
   bytes of `pre.1.Bash` a run, until g-115-13874).

**Two other kinds of file in the ledger** (g-393-34). The day folders also hold counts of what is not a tool call, in the same name shape
and with the same one-byte-a-call rule, so `ls -l` still reads them. (a) `<Event>.1.<script>`: one byte per firing of one of the nine hook
scripts on the non-tool events (SessionStart, PreCompact x2, UserPromptSubmit x2, UserPromptExpansion, Stop x2, StopFailure;
`core/config/settings-hooks-required.json` lists them). They never pass through the dispatcher, so each runs
`core/scripts/_hook_launch_count.sh` as its first executable line, before `set -e` and before anything that can fail: a firing that
crashes, exits non-zero or outruns its grant is still counted, and a count says the script STARTED and nothing about what it decided
(guard-5298@ayoai-mind). It is bash builtins after the first call of a day (one `mkdir` makes the day folder), prints nothing, always returns 0 and counts
nothing under pytest (a test runs the real scripts, and its bytes would read as hooks that fired). Two scripts count only part of their
calls: `parked-body-gate.sh` only with its `stamp` argument (a bare call is a dispatcher child, counted in the tool tables) and
`sessionstart-orchestrator.sh` only without `--maintenance` (its detached tail is the same file started a second time: unguarded, every
SessionStart read as two). A firing the harness kills before bash starts the script writes nothing, so a count is a minimum. (b) `rule.1.<name>`:
one byte per post call of a Read of `<project>/.claude/rules/<name>.md` (`_rule_read`), beside the tool's own `post.<n>.Read`, which is
unchanged. It counts explicit Reads and nothing else: a rule the harness loads into the context is no tool call, so the always-loaded rules and
the path-scoped ones have no use count here by construction, and the Zak-Code harness's `read_rule` tool keeps its aggregate entry and names no
rule. `hook_dispatch_log.py` reads both under `launches.session_hooks.by_hook["<Event>/<script>"]` and `launches.rule_reads.by_rule["<name>"]`
(total, first day, per day) and leaves the tool tables as they were; a reader that predates it counts the files as `unparsed`, never drops them. A
name that is absent is a zero only for the days its counter existed: a box that has not pulled the counter has no byte either, so read the
first day of the other names beside it. `test_hook_launch_count.py` holds the nine to `settings-hooks-required.json`.

**Semantics** (`detect_semantics`): `HOOK_DISPATCHER_SEMANTICS` =
`parallel`/`claude-code`/`sequential`/`zakcode` wins; else `CLAUDECODE` set means
parallel; else sequential. An unknown harness gets the deterministic one. A
Zak-Code session started from a Claude Code shell inherits `CLAUDECODE` and would
get parallel: set the override on a box that does that.

## The fold

| | parallel (Claude Code) | sequential (Zak-Code harness) |
|---|---|---|
| Children start | together | in list order |
| A child is handed | the original input | the previous child's rewrite, a relative `file_path` made absolute against the workspace as the harness hands it |
| A deny | the others still run; the strongest decision wins, deny over defer over ask over allow, and the reasons of the winning decision are kept, all of them in list order | stops the chain at once |
| Exit 2 | blocking error; the reason is `[<command as written>]: <stderr>`, `No stderr output` when empty, the wording Claude Code gives it | block; the reason is the stdout message, else stderr (first 4000 characters), else `blocked by hook` |
| Other non-zero exit, timeout, cannot start | a notice to the user (`systemMessage`), no decision; logged. A non-zero exit that wrote nothing to stderr is silent, as in Claude Code | a warning: the child's message, `hook exited with code N`, `hook timed out after Ns`, or `hook failed to start: …`; the chain goes on |
| An answer that breaks the schema | dropped whole, the user told, logged as `invalid-answer`: `hookSpecificOutput` without `hookEventName`, a wrong event name, a wrong type or enum, a JSON `null` for an optional field. An unknown extra key passes | read as before (the harness's tolerant reading) |
| Rewrite (`updatedInput`) | the last in list order; differing rewrites are logged as `conflicting-updatedInput` | threaded from child to child |
| Extra context | all kept, list order, one entry joined by newlines | from exit-0 children only |
| Plain-text stdout | ignored (Claude Code reads JSON only on exit 0) | a message |
| Post-event block | `decision: block` with the reasons | downgraded to a warning |
| Default child timeout | 600 s | 10 s |

The sequential column is ported from the harness's `HookManager.run`,
`_run_shell` and `_parse_stdout`. The parallel column was first read from the
installed CLI bundle (2.1.287) and is now measured against it (the lab below).

## Where it differs from separate slots

Under Claude Code (measured in the lab; none changes whether a call runs):

1. **Several hooks block one call.** Claude Code shows ONE reason, the one of the
   hook that finished last (a 2 s gap, either list order: 4 of 4; hooks finishing
   together: random). The dispatcher shows every blocker's reason, list order, one
   per line, so the model hears all of them. A deny against a late allow is NOT a
   difference: all four orderings blocked both ways.
2. **Two hooks rewrite the same call.** Claude Code applies whichever finished
   last; the same case gave `INJECTED=2` in one run and `1` in another. The
   dispatcher applies the last in list order and logs `conflicting-updatedInput`.
   Every hook is handed the original input under both.
3. **Extra context.** Claude Code delivers each hook's context as its own entry,
   in the order the hooks finished. The dispatcher delivers one entry, list order,
   joined by newlines (a hook's answer holds one string, so one entry is the most
   a single slot can send).
4. **How a failed child is reported.** Claude Code writes a non-blocking error
   line for a non-zero exit with stderr, a timeout, a missing command or a refused
   answer. The dispatcher exits 0, so it says the same in a `systemMessage` line;
   the user sees a notice instead of an error line. A failed exit without stderr is
   silent in both. A blocking hook's `blockingError.command` names the dispatcher
   slot, not the child.
5. **A trailing newline.** Claude Code passes a blocking hook's stderr verbatim;
   the dispatcher strips its trailing whitespace.

Under the Zak-Code harness (the differential test):

6. **A warning label becomes allow.** When a sequential chain ends in a warning,
   the harness reads the dispatcher's answer as `allow` carrying the same
   message. Blocked, message, rewrite and context are identical; only the label
   differs. It is the one label difference the differential test permits.
7. **Context gathered before a block is not delivered.** Separate slots leave the
   earlier children's extra context on the blocked result; the dispatcher's
   blocked answer carries the block message only (differential run: `ctx-A`
   against empty). The harness never reads that field for a blocked call
   (`loop.py`, `if pre.blocked: return ToolResultBlock(...)`, read 2026-10-28),
   so the model sees the same thing either way. The test does not compare context
   on a blocked result.

Under both:

8. **The protected hooks run after the registry's children** under the sequential
   harness, because the dispatcher slot is first in each tool event. They see the
   rewrites, and a registry block stops the chain before them. Under the parallel
   reading there is no order.
9. **One failure silences many hooks.** An unreadable registry, a missing
   interpreter or an engine error stops every registry hook for that call;
   separate slots lose one hook per broken script. The mitigation is loudness
   (next section), and the protected hooks keep running as their own slots.

## Failure behaviour

| Situation | Result | Where it shows |
|---|---|---|
| Registry missing or unparseable | exit 1, no registry hook ran | stderr `cannot read the hook registry … NO hook ran for this call`; `registry-unreadable` |
| Engine error | exit 1 | stderr `internal error … NO hook result for this call`; `internal-error` |
| Wrapper cannot find `_python_launcher.sh` | exit 1 | stderr `… NO hook ran for this call` |
| The tree holds the wrapper and no `hook-dispatch-entry.py` (caught between two versions) | the wrapper starts the engine file, as it did before the entry existed; the call is answered | |
| Windows: the noted interpreter cannot be started | the launcher starts the engine and the note is rewritten; the call is answered | the shell's own line on stderr |
| Windows: the noted interpreter starts and then fails (a damaged install) | every slot call ends with that interpreter's exit code and no hook runs, until the note is a day old. The launcher is not tried: the wrapper has handed the call over | the interpreter's own error on stderr. Delete `core/logs/hook-dispatcher-python` and the next start goes through the launcher |
| stdin does not reach EOF in 8 s | exit 0, no hook ran | stderr; `stdin-no-eof` |
| Payload not JSON, or no tool name | exit 0, nothing selected | `payload-not-json`, `payload-without-tool-name` |
| Child cannot start, times out, or exits other than 0 or 2 | see the fold; the rest still run | `spawn`, `timeout`, `exit` |
| Child JSON breaks Claude Code's schema (parallel reading) | that child's whole answer is dropped, the rest still run | a `systemMessage` line; `invalid-answer` |
| Child JSON carries keys the parallel fold does not model | the known keys are folded | `unmodelled-keys` |
| SIGTERM to the dispatcher | the children's process groups are killed, exit 143 | |

Both harnesses treat exit 1 as non-blocking, so a registry failure fails OPEN for
the registry's hooks. Watch `core/logs/hook-dispatcher.jsonl` and the
`hook-fires` sentinels during any pilot.

**Who reads the log** (g-115-13874). A child that outlives its budget is killed and
the call goes on without it, so an expired gate fails open; this log is the only
record, because the harness sees one slot finish and records no timeout for the
child. Two readers share `hook_dispatch_log.py`: the watchdog probe `hook-expiry`
(every Body's tick; the bytes appended since its last tick; one critical event per
tick for a pre-event child that expired or could not start, or a call that ran no
registry hook) and `py -3 core/scripts/hook_dispatch_log.py [--since YYYY-MM-DD]`,
which prints the counts with a verdict. The log exists only after the first
anomaly, so an absent log is not a zero by itself: beside a fresh
`hook-fires/hook-dispatcher-pre|post` sentinel it is a counted zero
(`quiet_dispatcher_live`), and with no sentinel it is no reading at all
(`blind_no_dispatcher_evidence`). A census over harness transcripts alone reads
about zero timeouts once a pair is installed whether or not children still expire;
`--dispatcher-log=<path>` on the census script
(`audit-reports/g-115-8878/scripts/hook-timing-census.py`) adds this log per day beside
the PreToolUse calls the transcripts recorded. It counts the dispatcher side by
`call_key`: rows with a `pid` are counted as calls, rows without one stay an interval
(distinct `(ts, sid, event)` keys up to the rows). The module prints `rows` beside
`calls_that_wrote_a_row` and `keyed_by` splits both by bucket (`pid` / `no-pid`), so a
reader sees how much of a count is exact. The census prints a minimum and a maximum rate.
They are one number where every row has a `pid` and the transcripts record no gating
timeout. They stay an interval where rows lack a `pid`, and where one call can sit in
both sources (the rows hold no harness tool id to join on). Where its verdict is
`blind_no_dispatcher_evidence` they are null, because one source makes no interval.

The transcript side also reads the subagent transcripts (g-115-13874 U6). A subagent's tool
calls fire the same hooks and are recorded only in `<project>/<session>/subagents/*.jsonl`,
which a read of `<project>/*.jsonl` alone never saw: 7,180 of 24,566 calls (29.2%) on the
owner desktop in the U5 window (`audit-reports/g-115-13874/u5-census-20261110/README.md`), so
every rate divided by a short denominator. The census now reads both file sets by default,
counts a call once by its tool-use id (`scan_subagents.tool_use_ids_also_in_top_level_files`
is the control and must read 0). `--top-level-only` restores the earlier reading;
`calls_include_subagents` says which one a result is. With `--dispatcher-log` the `dispatcher`
section also carries `pretooluse_calls_from_subagents_by_day` (absent under `--top-level-only`)
and `loss_profile_by_day`: per day, the lossy calls (`lost_calls`, the same number as that day's
`dispatcher_calls_with_gating_loss_min`), how many lost each focus child (`calls_losing`) or
lost only that child (`calls_losing_only`), how many lost none of the focus children, and how
many children a lossy call lost (`children_lost_per_call`). The focus children default to
`presence-tick.sh` and `tree-write-fence.sh`; `--focus-children=a.sh,b.sh` replaces them. Under
`blind_no_dispatcher_evidence` the profile is null, because an empty one would read as "no
lossy calls".

## Overhead

Measured 2026-10-28 on a loaded box (load 11.4): a scratch registry of `/bin/true`
children, 40 runs each.

| | median | p90 |
|---|---|---|
| dispatcher, no matching child | 38 ms | 46 ms |
| dispatcher, 18 children, sequential | 81 ms | 106 ms |
| dispatcher, 18 children, parallel | 88 ms | 114 ms |
| a bare shell starting the same 18 together | 7 ms | 16 ms |
| a bare shell running them one after another | 21 ms | 34 ms |

The fixed cost is about 38 ms plus 2.4 to 2.8 ms to start each child. With instant
children the parallel mode is no faster than the sequential one; it pays only
when children take real time, which this table does not measure. Nor does it
measure the quantity the plan cares about, the harness's own cost per slot; the
next subsection is a first try at that.

### Through Claude Code (the lab's `tax` and `slope`, 2026-10-28)

The children a live Bash call matches (18 Pre, 7 Post; each logs one line and
answers nothing) through the real `claude -p`, as 25 separate slots, behind the
dispatcher, and with no hooks. The measure is the time from the tool request to its
result: the hooks, the permission check and the tool. Scripted children, NOT the
live hooks, on a shared box.

| Median per call | One call, 12 runs interleaved, bash children (load 41) | 120-call session, python children, arms one after another (load 33 to 44) | 120-call session, arms side by side (load 15 to 26) |
|---|---|---|---|
| no hooks | 113 ms | 33 ms | 14 ms |
| 25 separate slots | 305 ms | 282 ms | 116 ms |
| the dispatcher | 358 ms | 357 ms | 201 ms |
| dispatcher minus slots | +53 ms | +75 ms | +85 ms |

- **Per call, the dispatcher is slower here, not faster.** +53, +75 and +85 ms in
  the three measurements. It starts the same children (26 processes against 25) and
  adds its own interpreter and process-group handling, so the lab gives no reason to
  expect a per-call gain.
- **The premise is neither reproduced nor refuted.** The plan holds that a session
  slows with the slot count. The unhooked session was flat in both 120-call
  runs (median pairwise slope -0.07 and -0.01 ms per call). The hooked sessions
  drifted up in three of the four 120-call ones (+0.3 to +0.5 ms per call, +33 to
  +65 ms over the session; the dispatcher's in one of its two) and in both 30-call
  ones, so no effect of the arrangement can be read off them. The runs are short
  against a day of calls, and the box load moved while they ran.
- **What decides it is the pilot:** real hooks, a day of real calls, the Bash floor
  measured as a slope over the whole run on both Bodies. A fixed cost of +50 to
  +90 ms per call repays itself only if the slope gain is larger. The live hooks'
  own cost was not measured here (replaying them writes ledgers and spools); it
  adds to both arrangements alike.

### The dispatcher's own start (g-378-18700, 2026-12-14)

Every tool call starts the dispatcher twice, once for the pre slot and once for the
post slot, before any child runs. Three things were taken out of that start:

- **The engine runs from cached bytecode.** An interpreter compiles a script named
  on its command line from source on every start, and runs an imported module from
  the bytecode cached beside it. The engine is the long file, so the wrapper starts
  `hook-dispatch-entry.py`, which imports it.
- **A module is loaded where it is used.** `hashlib` (a throttle stamp),
  `subprocess` (a child is started), `argparse` (the registry's command line) and
  `importlib.util` (the builder) are imported inside the functions that need them.
  A call that starts no child loads none of the four.
- **Windows starts the interpreter without the `py` launcher.** `py -3` is a
  process that finds the interpreter and starts it. A Windows start that used no
  note (through `py -3`, or `python3` where there is no `py`) ends by writing
  `core/logs/hook-dispatcher-python`: the time in epoch seconds, a tab, the
  interpreter's absolute path with forward slashes, a line end. The wrapper reads
  that line with shell built-ins and starts the interpreter itself when the time is
  digits only and at most ten of them, the note is between 0 and 86,400 seconds
  old, the path has the form `X:/…` and the shell calls it runnable, and the entry
  file is there. The path is always absolute (guard-5772@ayoai-mind). Any other
  note, or none, leaves the launcher in, and that start writes the note again: the
  path is resolved afresh once a day, and at once when the noted interpreter is
  gone. A noted interpreter that passes the checks and still cannot be started (a
  folder, a damaged or an empty file) leaves the launcher to do it as well
  (`shopt -s execfail`): a failed `exec` otherwise ends the script, and for an
  empty file ends it with exit 0 and nothing run. That same call puts the note
  right. An interpreter that is still installed stays in use until its note is a
  day old. One that starts and then fails (a damaged install) is not seen by the
  wrapper: every slot call ends with that interpreter's error and no hook runs,
  until the note is a day old or is deleted (Failure behaviour). Where the shell
  never calls the noted path runnable, every start goes through the launcher and
  writes the note again (the "no usable note" row below, plus one small file
  write). The note is not a trust boundary: whoever can write it can write the
  scripts beside it, and the checks are for a damaged note. Linux and macOS start
  `python3` directly and never read or write one.

Measured on the owner's Windows desktop (8 cores, processor load 12%): 40 interleaved
rounds after 2 warm-ups, an empty registry and one pre payload, every start exiting 0
with nothing on stdout.

| start | median | p25 to p75 | min |
|---|---|---|---|
| before: the engine file through the launcher | 177 ms | 176 to 179 | 174 |
| after, the note in use | 108 ms | 107 to 109 | 105 |
| after, no usable note (the launcher) | 144 ms | 142 to 145 | 141 |
| floor: `bash -c true` | 37 ms | 37 to 38 | 36 |
| floor: the interpreter, `-S -c pass` | 31 ms | 31 to 32 | 30 |
| floor: `py -3 -S -c pass` | 55 ms | 54 to 56 | 53 |

A tool call saves about 138 ms there (69 ms a slot). The same harness an hour
earlier, with the box under heavy load (25 rounds), read medians of 584 ms before and
217 ms after: a process start costs more under load, so the saving grows with it. On
Linux there is no launcher to leave out, and the entry and the lazy imports took the
same slot from 74 ms to 45 ms (a WSL2 kernel on the same box, idle, the trees on its
own filesystem, 40 rounds; floors 5 ms for bash and 15 ms for the interpreter).

What the change adds to the failure picture:

- Cached bytecode is used while the source file still has the modification time, to
  the second, and the size it had when it was compiled. An edit of the engine that
  keeps both (the same length, saved within the same second as the edit before it)
  runs the old code (guard-5498@ayoai-mind): when a test contradicts the source,
  delete `core/scripts/__pycache__/hook_dispatch*.pyc`. With no writable cache
  folder, or with `PYTHONDONTWRITEBYTECODE` set, the engine is compiled on every
  start, as it was before.
- A tree caught between two versions still answers. The wrapper new and no entry:
  the wrapper starts the engine file (Failure behaviour). The entry new and the
  engine old: the entry asks for the note only once the call is answered, and an
  engine that cannot write one is passed over.
- The entry puts its own folder on the module path, as the engine does. An
  interpreter run with `-P` or `PYTHONSAFEPATH` leaves the script's folder off it,
  and the entry could not otherwise import the engine.
- A test that starts the real wrapper from the real tree reads and writes that
  tree's own note, as it does the sentinels. A test that needs one start or the
  other copies the files first, as `test_hook_dispatcher_start.py` does.
- On Windows the wrapper names its own folder in drive form (`C:/…`) before it
  hands the entry to the interpreter, which is a native program. Named by a shell
  path (`/c/…`) while `MSYS_NO_PATHCONV=1` was inherited (`_platform.sh` exports
  it), the interpreter was handed that path as written, could not open it and
  exited 2, which blocks the tool call. So it was for the engine file before the
  entry existed. A harness launch names the wrapper in drive form (132 of 132
  launches sampled on the owner's Windows desktop, 2026-12-14), so no call is
  known to have met it. The conversion is made by the shell and starts no
  process, and it is left out where `/c/` is not that drive.

`test_hook_dispatcher_start.py` pins the start. Twenty-two deliberate mutations each
turn a named test red, twenty-one on Windows and the platform check on Linux: in the entry
the note marker left on the command line, the note never written, its own folder
left off the path, and the note call left unguarded; each of the four modules loaded
at the top again; the note written for a path the wrapper would refuse; the
temporary file left behind; and in the wrapper the age, the future time, the time
field, its length, the path form, the runnable check, a failed start ending the
script, the fall-back to the engine file, the note never used, its own folder left in
shell form, the drive letter left as written, and the platform never checked.

## Claude Code lab (2026-10-28, CLI 2.1.287)

`core/scripts/tests/hook_dispatch_cc_lab.py` runs the test rig's scripted children
through a REAL headless Claude Code (`claude -p`, Haiku, one turn per case,
`--setting-sources project`, a scrubbed environment, a throwaway project directory
outside the repository), once as separate slots and once behind the dispatcher, and
compares what the harness delivered: whether the tool ran and with which rewrite,
the tool result the model got, the notices the user saw, and the hook attachments
Claude Code wrote for the model. Those come from the persisted transcript; only its
`hook_*` attachments are kept (it also holds account context) and the file is
removed. It spends tokens, so it is not part of the suite:

```
py -3 core/scripts/tests/hook_dispatch_cc_lab.py run --lab-dir /tmp/<dir outside the repo>
```

`smoke`, `matrix`, `tax`, `slope` and `report` are its other commands. A case is
SAME (nothing compared differs), EFFECT (the call ran or was blocked identically,
the same things reached the model and the user, and only the form of a report
differs) or DIFF. A case Claude Code itself leaves to whichever hook finishes last
is compared on the part that is fixed.

**Result, 54 cases** (the 20 Bash cases of the Zak-Code differential plus 34 asked
only here): 33 SAME, 21 EFFECT, **0 DIFF**. The tool ran, or was blocked,
identically in all 54.

| Question | Measured |
|---|---|
| Does `CLAUDECODE` reach a hook child, also one the dispatcher starts? | Yes (`1`), so autodetection picks the parallel reading |
| Does the registry select what Claude Code would? | 21 matcher spellings × Bash, Write and Read = 63 of 63 as `matcher_matches` predicts: case sensitivity, `Edit, Write`, `Ba.`, `^Write$` and an invalid `(` included |
| Can a late `allow` undo a `deny`? | No. Four orderings (deny fast or slow, allow fast or slow, both list orders) blocked both ways. Claude Code folds after every hook has answered; the race suspected from reading its code does not exist in 2.1.287 |
| `ask`, alone or with allow or deny | The call does not run (headless cannot ask), identical |
| Rank | deny over defer over ask over allow; `defer` pauses the call; identical |
| Rewrites | Taken; every other hook is handed the original input; identical |
| `continue: false`, `suppressOutput`, a system message, an unknown extra key, a Post `decision: block` | identical |

**What the lab changed in the dispatcher.** Each was a difference in what the model
or the user saw; each is pinned by a test.

1. A blocking exit is worded `[<command as written>]: <stderr>`, `No stderr output`
   when empty. It had been the bare stderr.
2. Claude Code validates every answer against its published schema and drops ALL of
   it on one violation, telling the user. The dispatcher now does the same
   (`answer_error`). Before, an answer Claude Code ignores today (a `deny` with a
   mistyped decision, `hookSpecificOutput` without `hookEventName`, a JSON `null` in
   an optional field) would have started to take effect behind the dispatcher. Of
   the 23 files that mention `hookSpecificOutput`, one is the engine and three only
   mention or read the shape; in the other 19 every emission names its event (in 8
   the counts of mentions and event names differed, so each emission was read). So
   nothing live is affected today; this closes the door for the next hook.
3. A child that exits other than 0 or 2 and wrote nothing to stderr is silent, as in
   Claude Code (it is logged). Reporting it would have put a line on screen per
   call for any hook that ends on a quiet failing command.
4. The rank put `defer` below `allow`. Claude Code puts it above `ask`, below `deny`.

**Claude Code is not deterministic where hooks finish together.** Which blocker's
reason it shows, which of two rewrites it applies and the order of the context
entries all follow completion order, and changed between runs of the same case.
The lab compares those cases on the fixed part (the call was blocked; the one
reason shown is among the dispatcher's) and the dispatcher's rule is the
deterministic one (differences 1 to 3 above).

## Moving a deployment onto the dispatcher layout (g-360-37)

An install keeps a deployment's `.claude/settings.json` whole, because that file also holds hooks
only the deployment owns (`pull-promotion.md` C2). A release that moves hooks into the registry, or
adds a hook on a non-tool event, therefore never reaches it by a copy, and a downstream install had
to make the change by hand every time. `core/scripts/deployment_migrate.py` makes it once, from the
release. Each step is idempotent and reports one row: `current`, `changed`, `pending`, `skipped` or
`refused`.

- **Tool events** (`PreToolUse`, `PostToolUse`). A hook whose command the release registry runs
  leaves the file. Where the deployment's matcher reaches tools the registry does not run that hook
  on, a slot for those tools alone stays, so it runs there as before and nowhere twice. A hook the
  registry runs by a pattern (presence-tick) takes the registry's tools instead: the pattern leaves
  tools out on purpose, and the `*` an older file carries is the previous release's. The
  deployment's own hooks stay beside the dispatcher slot in their order, and an anchor hook from
  `PROTECTED_HOOKS` stays a slot of its own. A missing slot is added, and a slot whose timeout is below `dispatcher_slot`'s is
  raised, never lowered. `agent-spawn-check.sh` is one of the registry's hooks, so every deployment
  gets it through the slot; it fails open on any error.
- **The other events.** `core/config/settings-hooks-required.json` lists the hooks the release needs
  on `SessionStart`, `UserPromptSubmit`, `UserPromptExpansion`, `Stop`, `StopFailure` and
  `PreCompact`. Each is added when absent, and a timeout below the listed one is raised, never
  lowered: the file is the release's floor (SessionStart 300 s). A command counts as present however it
  is quoted (`hook_registry.command_key`), and a release hook written without quotes around the project
  folder gets them, so an update neither doubles a hook nor leaves it unquoted. A deployment's own hooks
  keep their spelling. `test_deployment_migrate.py` keeps
  it equal to the release's own settings, so edit both together.
- **The `env` block is the deployment's.** The migration adds no key to it, so `MALLOC_ARENA_MAX`
  and `OWNCLOUD_COMPOSITE_GC` stay wherever the deployment sets them. The one key it removes is
  `GATE_D_CORPUS_PATH`, and only when the Gate D step has just moved the corpus file it named: the
  same name and the same bytes (or a path that is no file on this box). A same-named file with other
  bytes is the deployment's own corpus and keeps the variable. Until this step writes the dropped
  variable, the core/config copy it names stays: a skipped or refused settings step leaves both.
- **Nothing is lost.** The commands the settings run, and the tools each runs on (hooks the registry
  runs by a pattern aside), read through the registry, are compared before and after, and the result
  must pass the structural validator; otherwise the file is left as it was and the row reads
  `refused`.

By hand: `bash core/scripts/deployment-migrate.sh` reports and exits 3 when something would change,
`--apply` writes, and a refused step exits 1. The install flows run it themselves
(`framework_pull.py`, in `record_installed` and in `adopt()`; `pull-promotion.md` C2).

No resident restart is needed on a current harness build: Claude Code reads a changed hook list at
the next tool call and the non-tool events at the next session start (rb-9625@ayoai-mind,
rb-100608@ayoai-mind). The restart fallback of `promotion-cycle.md` rule 5 is for a build that does
not re-read it.

## Known gaps

- The lab used scripted children, not the 91 live hooks. Replaying the live set
  over recorded calls was not done: the hooks write ledgers and spools. What stands
  in for it is the census of the answer shapes the live hooks emit (item 2 above)
  and the 63-of-63 matcher check.
- The timing lab is short (120 calls against a day), uses scripted children on a
  shared box whose load moved during the runs, and ran the arrangements one after
  another once and side by side once. It cannot separate a slot-count slope from
  noise, in either direction.
- Windows is mostly untested: process-group start, `taskkill` and argv splitting
  differ. One measured result (2026-11-03, a served session on a Windows box
  with WSL installed): every child's bare `bash` resolved to the System32 WSL
  launcher (guard-580@ayoai-mind) and the first tool call hung. `command_argv` now hands
  `Popen` the resolved bash. With that fixed the session ran its hooks through
  the dispatcher, but children with 5 s and 10 s timeouts timed out on several
  calls there.
- Same-box A/B isolation for the pilot is unresolved. `--settings` MERGES with
  the project's settings and cannot remove project hooks, so two Bodies on one
  checkout cannot differ by settings. Claude Code re-reads settings mid-session
  (rb-9625@ayoai-mind), so installing the pair reaches live sessions at their next tool
  call. Options: a separate checkout for the pilot Body, or a second box of the
  same class.
- There is no checker for an INSTALLED pair beyond the shape rules, and where the
  per-slot source lives once the pair is installed is open. A hook added to
  settings.json by hand after the install is an ordinary slot and defeats the
  purpose; nothing flags it yet. A settings.json that names the dispatcher slot
  while the registry is missing or stale fails open on every registry hook, and
  `check` does not see it: it rebuilds from settings.json and never opens the
  registry file (negative control 2026-11-01: a registry missing one hook still
  read findings 0). Owner: g-115-13965.
- Readers of the hook list, separated 2026-10-29 by scanning the 3256 Python files
  under `core/` and `mind_api/`: 17 name settings.json and parse its `hooks` key. 13
  read through the accessor (the gate and 12 tests, one of them
  `test_hook_stdin_timeout_ordering.py`, which the first census had missed) and 4
  may read the raw list (above). 40 shell files name settings.json and none parses
  its hook list (read by hand: the three that mention a `hooks` word name a
  directory, an output key and a comment). Not examined: skills, rules, tree nodes
  and conventions that send a reader to settings.json for the hook list; after the
  install they send it to two slots.
- The sequential reading matches a tool against the harness's static alias
  tables. An alias the harness attaches to a call outside those tables is
  invisible to the dispatcher.
- Under the Zak-Code harness, not covered by the differential: `ask` and
  `continue: false`, which the sequential harness has no reading for.

## What is still open on g-115-13503

This document covers outcome 1, the machinery, including the readers of the hook
list, which are repointed and must stay so before any install (Reading the hook
list). Delivered 2026-10-30: one Claude Code
Body ran the dispatcher for a day beside a per-slot Body (Status, "Pilot day"),
and the result with its recommendation went to the owner through the
fleet-manager seat; the owner's go came 2026-11-01 and the pair landed the same
day (Status). Open on the goal: the full suite on the landed head, the
promotion (the versioned train delivers; the verifier checks settings.json, the
registry and the engine files together at each target HEAD), a Zak-Code
resident verified running it, and the slope re-measure. The restart fallback of
`promotion-cycle.md` rule 5 is for a harness build that does not re-read the
hook list mid-session (`promotion-runbook.md` Phase 6).

The pilot's measure is the slope of the Bash floor over the whole day on both
Bodies, with the real hooks, not a daily median: the dispatcher's fixed cost per
call is already known (Overhead) and only a slope gain can repay it.

## Cross-references

- rb-12503@ayoai-mind — the matcher contract; rb-12604@ayoai-mind — the Zak-Code list-order semantics
  (first deny stops the chain, rewrites threaded); rb-9625@ayoai-mind — Claude Code re-reads
  settings mid-session
- `core/scripts/hook_helpers.py` — the deny and advisory vocabulary the children
  speak, and the bounded stdin read
- `core/scripts/settings-structural-validator.py` — the anchor whose
  `PROTECTED_HOOKS` the builder follows
- `.claude/rules/promotion-cycle.md` — the promotion chain
