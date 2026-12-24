# Idle-Sleep Research Gate

Under the Zak-Code harness a Mind may not take an idle sleep of 300 s or more until it has started research since its last idle sleep.
The decision lives in `core/scripts/_idle_sleep_research_predicate.py` (single source of truth); the hook is
`core/scripts/idle-sleep-research-gate.{py,sh}`; the tests are `core/scripts/tests/test_idle_sleep_research_gate.py`.

## Why a gate at the sleep call, not a step in the handler

Measured 2026-12-02 (g-374-16861). In one resident run (a Mind started on a stated purpose, with nobody watching it) three idle sleeps of
599, 600 and 549 s took 1,748 of its 3,177 s active span (55%), and the research step the all-blocked handler orders before any backoff
(B4, the research-topic skill) never ran in 26 skill loads. The handler is a skill body of about 58,000 characters. It loaded once, 18 s
before a compaction, and was out of the window for the next two sleeps. A prose step cannot make research come first once the prose has
compacted away; the sleep call is where the Mind passes every time, so the check sits there.

## The rule

A per-session ledger holds two things: each research-topic skill call (`research`) and each idle sleep the gate let through
(`sleep`, plus `override`, `valve` and the refusals `deny`). Read oldest first, a research entry resets the idle
seconds to 0 and sets "researched"; a sleep adds its seconds and clears the mark; a refusal adds nothing.

An idle sleep of at least 60 s (FLOOR_S) passes when the mark is set, or when the idle seconds plus its own stay under 300 (LIMIT_S).
So the first long sleep needs research; after research ONE sleep of any length passes and the next needs research again; and two 299 s
sleeps cannot be strung together to go round the limit. A sleep under 60 s is a poll: neither refused nor counted.

An idle sleep is `interruptible-sleep.sh N` run bare or with `DRY_SLEEP=1`, or a plain `sleep N`, with the seconds spelled out in the
command (units s, m, h, d are read). Each sleep of a chain counts. Reading the script (cat, grep, sed, `bash -n`), naming it in an echo
or a heredoc body, or running it with no operand is not a sleep.

## The doors

- **Research.** A Skill call that names research-topic (a leading slash, a plugin prefix and case are ignored; the name sits under `skill` in
  Claude Code and under `name` in Zak-Code). A sub-agent's call counts: the Mind sent it.
- **A registered wait.** `EXTERNAL_WAIT=1` (a wait on an external run while a goal is held) and `QUIESCENCE_SLEEP=1` register a background
  job with the Stop hook (interruptible-sleep.sh header, guard-1230@ayoai-mind); such a sleep is not idle and is not counted.
- **A worker Body or a sub-agent.** `export BODY_ROLE=worker;` in the command (written by bash-agent-inject in front of a worker's call),
  `BODY_ROLE=worker` in the environment, or `agent_id` in the payload.
- **The override.** `IDLE_RESEARCH_OK=<why>` anywhere in the command, for a research tool that is itself failing. It is recorded and counts as idle
  seconds, so the next idle sleep needs research.
- **The valve.** The fifth try after four refusals in a row passes (a recorder that never sees the skill call would otherwise wedge the loop).
- **Anything else outside the scope.** Not Zak-Code (CLAUDECODE set, or ZAKCODE_SESSION unset); no session id; a ledger folder that cannot
  be written (a gate that cannot record research must not refuse).

## Where it sits

- `core/config/hook-registry.json`: one PreToolUse entry on the Bash block, with needles `sleep`, `research-topic` (the arguments the wrapper hands
  `hook_bash_cannot_fire`; test_hook_dispatch_needles pins the equality), placed AFTER bash-agent-inject so the sequential harness shows the gate
  the worker marker; and one on the Skill block with no needles (only the Bash block may declare them) to record research.
- Ledger: `core/logs/idle-research/<session id>.jsonl` (gitignored runtime log); the last 16 KB is read. One small file per session; nothing prunes them. `IDLE_RESEARCH_LEDGER_DIR` moves it (tests).
- Fail open on every error. A non-empty `core/logs/hook-fires/idle-sleep-research-gate.err` marks a broken gate, which approves.

## Not covered

A sleep inside `bash -c '...'`, `ssh ...` or a script (the small loop's wait, and the rest that a character's Mind is told to take while
nothing is offered to it: `body-manners.md`, "The rest"); seconds the command does not spell out (`$((10*60))`, a variable set in an earlier
call); ScheduleWakeup; a blocking TaskOutput on a background job; research a sub-agent runs under a different session id. The detective
for all of these is the resident-transcript census's `--sleeps` reading, which counts what happened whatever this predicate saw (the idle share of the
active span and the distinct ten-minute buckets that carry a finding write; g-374-16861 outcome 3 grades the next first run on it).

## Extending

Another research skill goes in RESEARCH_SKILLS; the limits are LIMIT_S, FLOOR_S, MAX_DENIES and TAIL_BYTES in the predicate, and the tests
pin each. Precedent for the shape (predicate module, `.py` gate, `.sh` wrapper, registry entry, behavioural tests): broad-checkout-grep-gate.
