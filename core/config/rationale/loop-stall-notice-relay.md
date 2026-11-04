# Rationale: The loop-stall notice (why the fence's pause warning rides a tool call)

Referenced from `core/scripts/loop_stall_notice.py`, the header of `core/scripts/loop-exhaustion-fence.sh`,
Gate 2.6 of `core/scripts/stop-hook.sh`, and `core/scripts/stop-signal-relay.{py,sh}`. Why the warning that the
stop rung is coming is left on disk and handed to the model at its next tool call, what was measured before
choosing that carrier, and what the mechanism does not prove.

## The defect

The loop-exhaustion fence (g-115-8939) is a two-rung ladder: after four turn-ends with the execution diary frozen
for 900 s it PAUSES (a warning), and at ten it STOPS (writes `stop-requested`). Stop-hook Gate 2.6 ALLOWs a
turn-end while a registered external-wait sleep is pending, and that ALLOW exits 0 with no payload. g-115-9467
made the ALLOW path consult the fence, so the stop rung could finally fire there, but the pause rung's text was
computed and discarded: the path has nowhere to put it.

Measured on a live reducer (2026-09-26, g-115-11090): ten consecutive turn-ends took the ALLOW, the stop rung
fired at the tenth, and no turn between carried a LOOP-STALL notice or the context-sensor line. An agent pacing
on registered sleeps went from idle to stopped without being told, and had no measured reading of its context
to check the belief that kept it asleep. The decision was right (a loop that has not advanced in ten turn-ends
cannot execute); the silence was the defect.

## Why the carrier is a tool call

The fix must not change an ALLOW/BLOCK decision (the goal's second outcome), so the stop hook cannot answer the
turn-end differently. Four other boundaries were weighed:

- **A prompt-time hook (UserPromptSubmit).** The goal's lead. Delivery there to an autonomous session cannot be
  shown. The one hook on that event that injects context, `user-prompt-retrieval-inject.sh`, skips autonomous
  sessions and the `<<` wake sentinels by design (its own header lists both). The session transcript holds no
  UserPromptSubmit row at all (0 of 110,604 lines, one autonomous worker session, 2026-11-03). That absence alone
  is weak evidence: the same transcript holds 13,618 tool calls and 1,923 PostToolUse rows, so a hook that emits
  nothing leaves no row. What it does show is that no delivery at a prompt boundary was ever observed in it.
- **The post-compaction SessionStart output.** It fires when the context is compacted, not at a wake, so a
  session that sleeps without compacting never sees it.
- **A new Stop-hook payload.** Any payload on the ALLOW path is a different answer to the turn-end, which is
  exactly what the second outcome forbids.
- **The tool-call boundary.** Delivery is demonstrated, not argued: the same transcript holds 231
  `hook_additional_context` rows (guard-6752: delivery is proved by the attachment type, not by `hook_success`),
  and PostToolUse[*] already delivers a pending `stop-requested` at it (g-373-94). Whatever woke the agent, a task
  notification or a wakeup, its first act is a tool call. The relay is a registered child of the PostToolUse chain
  for every tool checked (Bash, Read, Edit, Write, Skill, ScheduleWakeup, Agent), pinned from the real registry in
  `test_loop_stall_notice.py`.

## Why a file in the singular session dir

The ALLOW path and the tool call are different processes in different hooks, so the warning has to cross on disk.
It lives in `agents/<agent>/session/`, not `sessions/<SID>/`, because the relay wrapper's fast path
(g-115-12620 u11) decides in one glob, before starting an interpreter, whether any signal file exists; a file it
cannot see is never delivered. The glob now covers two names, and `test_post_bash_hooks_fast_path.py` pins both
(a mutant that drops the second glob is caught by the notice scenarios).

The record is JSON with the writer's session id and birth time. The ownership check uses the writer's id, not the
runner file the stop imperative uses, because the notice describes THAT session's turn-end count: after an
autocompact the session id changes and a count for the old id is not the new session's. A notice for another
session is left alone (an observer's tool call must not eat the loop's), and is dropped by whoever finds it once it
is older than two hours or the diary has advanced. The fence's hold path deliberately does no file work: it runs at
every ALLOW turn-end, and the relay already judges obsolescence, so a clear there would add a file operation to the
hot path for a case `take` handles.

## Why delivery is once, and why the text carries the turn-end number

`take` claims the file by an atomic rename, so two tool calls running their hooks at once deliver it exactly once.
The harness de-duplicates identical hook context within a session (guard-1680); the text names the turn-end
number and the frozen seconds, which change at every turn-end, so consecutive notices are never byte-equal.

The text is built from the verdict's fields, not from its `reason` string. That string ends "pause instead of
re-entering immediately", which is the BLOCK path's advice and the wrong advice for an agent that is already
asleep. It says only what the verdict establishes: the diary is frozen N s over N turn-ends, the latest was
ALLOWed on a registered sleep (the streak counts BLOCKs and ALLOWs alike, so it does not claim more), the stop
rung is at turn-end #10, and the fence's own cause note that the cause is not established. The sensor line comes
last, captured when the notice is written, so the reader sees the measured reading beside the belief it
falsifies (guard-6380). Its `updated` field dates it.

## Why the stop imperative outranks it, and what clears it

A pending `stop-requested` is delivered first and the notice is not consumed by that call. `stop-loop` silences
it (the stop sequence is already running). An agent that is not RUNNING gets nothing and the file is cleared,
because nothing else would consume it and the fast path would start an interpreter on every tool call for the
whole lifetime of a stale file. The diary advancing after the notice was written drops it, the same event that
resets the fence's streak. `/start --recover` clears it from the session manifest.

## What this does not prove

- **Delivery, not compliance** (guard-1806). The model is told, at the first tool call after the turn-end, that
  the stop rung is coming and how far away it is. Whether it acts is the model's. Whether a told agent avoids
  the stop is not measured here; the tests prove delivery with the real hook and the real relay, no stubs.
- **The reducer only.** Gate 2.6 is a reducer path. A worker Body ends turns through the worker-net branch, whose
  own fence call parks the Body; it never reaches this code.
- **One tool call of delay.** The notice arrives with the first tool result after the wake, not before the
  model's first act.
- **Gate 2.5 is not covered.** The pending-agents ALLOW also exits without consulting the fence, so a session held
  open by sub-agents is never evaluated at all. Out of scope here (implementation-discipline rule 6): filed as a
  separate finding.
- **Stderr now reaches the log on this path.** The Gate 2.6 fence call used to discard stderr; it appends to the
  stop-hook log as the worker-net call does (guard-3737), so a notice that failed to write is visible. The
  BLOCK-path call still drops stderr. The fence fails open either way: a failed write changes neither the
  verdict nor the exit.

## Cross-references

- g-115-11090 — the goal; g-115-9467 — the ALLOW-path fence call this extends; g-115-8939 — the fence
- g-373-94 — the relay and its delivery-vs-compliance limit; g-115-12620 u11 — the one-glob fast path
- guard-1680 — identical hook context is de-duplicated; guard-6752 — prove delivery by attachment type;
  guard-6380 — the CTX line is the sole sanctioned context reading; guard-1806 — state what is asserted and not
- `core/scripts/loop_stall_notice.py` (schema, `render`, `write`, `take`),
  `core/scripts/tests/test_loop_stall_notice.py`, `core/scripts/tests/test_stop_signal_relay.py`,
  `core/scripts/tests/test_post_bash_hooks_fast_path.py`
- `core/config/session-manifest.yaml` — the `loop-stall-notice` entry (`recovery_action: clear`, `machine_local`)
