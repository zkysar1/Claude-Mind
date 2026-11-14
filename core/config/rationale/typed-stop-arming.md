# Rationale: Typed-Stop Arming (`typed-stop-arm.sh`)

Referenced from `core/scripts/typed-stop-arm.sh`, `core/scripts/typed_stop_arm.py` and
`core/config/conventions/stop-signal-writers.md` § 8. Why a served run's ending now arms
`stop-requested` in code before the model reads the `/stop` page, what that does not
guarantee, and what was measured. (g-374-2190, unit 2.)

## Why the signal is armed by a hook and not by a firmer page

A served run ends by the platform queueing `/stop <agent>` into the vessel's say inbox; the
mind receives it as a typed command (Zak-Code ADR-0264, mid-turn delivery ADR-0051, typed
`/skill` say ADR-0073). The `/stop` skill's first act is to write `stop-target-mode` and set
`stop-requested`. That act was an instruction on a skill page, so the model had to elect to
carry it out. Everything downstream waits for the signal: `stop-signal-relay.py` tells the
model about an armed stop at its next tool call, and only once the signal exists; the stop
hook's BLOCK and the loop's Phase -1.4 key on it too. A signal that nobody sets gives all of
them nothing to say (guard-399: changing an instruction's form does not change who executes
it; only moving it into code does).

Measured 2026-11-14 over every persisted server log of one operator (274 logs, 2026-10-15 to
2026-11-14), counts only: 98 endings through the say slot began and 96 reached a verdict; 63
completed, 27 ran past their window and had their turn interrupted, 6 ended on a provider
error. In 24 of the 27 overruns the log holds the line's mid-turn delivery, 0.2 s to 116 s
after it was queued (median 3.3 s), so DELIVERY works. In 20 of the 27 the log shows no sign
that the mind's own wind-down ran. In the one dev run read line by line, the mind's next
action after the typed `/stop` continued the work it was on, within 2 s of the delivery.

Observed: the signal was not armed and the stop did not start. Plausible mechanism (inferred,
not verified): the typed page opens with the skill's user-only header, and the model read it
as a note about a skill it must not invoke rather than as an instruction to itself. What is
verified is the structure, not the cause: the arming step was model-elected, and no later
layer could arm it, because none of them can tell that a person typed the line.

The one place that can is Zak-Code's `OnSkillSelected` payload. Its `data.source` says who
selected the skill: `command` is a person's typed line, `tool` is the model's own
`use_skill`, `harness` is the loop. The hook runs before the page is delivered, so the signal
exists before the model reads a word of it. A new Zak-Code change was not needed: the event,
the payload and the shell-hook route already exist (the same route as
`observation-received-hook.sh`), and the hook is declared in the tracked
`.zakcode/settings.json`, which Claude Code never reads, so a Claude Code session in this
workspace never meets an event it does not know.

## Why the trigger is the typed command and nothing else

guard-158 forbids a self-stop on a budget, a count or a time. This writer has none of those:
its only trigger is `source == command` on the skill `stop`, which is exactly the person's
command that `/stop`'s own Steps 1-3 would have turned into the same two writes. The model
cannot arm a stop by choosing `/stop` (that arrives as `tool`, and the skill is
`disable-model-invocation`), and a `harness` selection arms nothing.

The typed line's arguments are not in the payload: it names the skill and how it was
selected, never `<agent>` or `--reader`. So the hook cannot tell the platform's ending line
from a bare `/stop`, which the skill refuses by design (the name is required so one terminal
cannot stop the wrong agent), or from one that names another agent. It is therefore
ADDRESSED, the way the sidecar's stop write is (no `run_stop_agent`, no signal): it arms only
where the ending line is the address, a served process whose environment carries
`ZAKCODE_RUN_STOP_MESSAGE="/stop <agent>"`, and only for the agent that line names. The
vessel provisioning writes that line into the service's EnvironmentFile, and a shell hook's
environment is the process's own, minus provider keys, so the hook sees it. In every other
workspace a typed `/stop` runs exactly as before.

The role is decided the way `/stop`'s Step 0.6 decides it, and an unreadable role arms
nothing (guard-6178): no session id is a third answer, never the reducer's. A worker Body
(its `sessions/<SID>/working-memory.yaml` exists) never raises the agent-wide signal a reducer
on another machine reads; an observer session (a definite mismatch with `running-session-id`)
never raises the runner's; an agent that is not RUNNING, a stop already completing
(`stop-loop`) and a stop already armed are left alone. Every refusal and every arm is one line
in `agents/<agent>/session/typed-stop-arm.log`, because a hook that stays silent is
indistinguishable from one that never ran. A selection that is not a typed `/stop` writes
nothing: the runtime ignores a matcher on this event, so the hook runs on every skill
selection and costs one shell and one interpreter start for it.

## Why the decision and the write are two files

`typed_stop_arm.py` decides and is pure, so every branch has an assertion and the order of the
refusals is pinned. `typed-stop-arm.sh` owns the write, in the order every stop writer keeps:
`stop-target-mode` first, because graceful-stop D7 reads it with no fallback, then
`stop-requested`, with the mode removed again when the signal cannot be set. Both are
fail-open: a hook that cannot decide arms nothing and never delays or breaks the turn.

## What this does not do

- It does not make the model act on the signal. The relay, the stop hook and Phase -1.4 do
  that; this only makes the signal exist.
- It does not see the typed command's arguments. The payload names the skill and its source,
  so a `--reader` flag is invisible here and the mode written is the default, `assistant`. The
  skill rewrites the mode in its Step 1, before its idempotent guard, finds the signal armed,
  skips its own set and still chains into the loop, so the flag lands. The mode file's mtime,
  which `_session_telemetry` reads as the stop-request time, is then the skill's write; this
  hook's own time is the log line's.
- It does not reach a mind that is inside one long tool call: the line is delivered between
  model iterations, so it is read when the call returns. That window is unit 3's reserve.
- A rotated session id reads as an observer and arms nothing; the typed `/stop` then runs as it
  did before this hook existed.
- It proves nothing about a served run end to end. The tests cover every refusal, the write
  order and the failure paths against a throwaway agent. Whether a served run's mind then runs
  `aspirations-graceful-stop` and `aspirations-consolidate` inside its window is the live DEV
  check of g-374-2190, read from the vessel's log lines and this hook's own log.

## Cross-references

- `core/config/rationale/vessel-sidecar-stop-caller.md` — the sidecar's own stop write at a
  served run's end, and how its grace is sized
- `core/config/conventions/stop-signal-writers.md` § 8 — the catalog entry and writer count
- guard-158 (no self-stop triggers), guard-399 (an LLM-elected step needs a script that does
  it), guard-6178 (an unreadable role refuses), guard-1515 (the environment is an input)
- `.claude/skills/stop/SKILL.md` Steps 0.6, 1 and 5 — the role decision, the mode write before
  the idempotent guard, and the chain into the loop
- `core/scripts/stop-signal-relay.py` — tells the model about an armed stop at its next tool call
- `core/scripts/tests/test_typed_stop_arm.py` — the branch table, the write order and the failure paths
