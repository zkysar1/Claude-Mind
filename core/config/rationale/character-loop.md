# Rationale: The Game-Character Loop Profile

Referenced from `core/config/conventions/character-loop.md` and the code it lists. Why the
profile's pieces look the way they do, for the developer who sees only the surface.

## Why it branches at /start's hand-off, not in a new entry skill

The minutes a seeded Mind spent before its first act were its orientation, not the vessel and
not the model: one birth's first body act came 8 min 54 s after its transcript began, and a
later run spent 41 min 57 s in the fleet loop (26 Skill calls, 687 tool calls) before its first
body command (foxtrot-247, 2026-11-14). That cost sits in /boot, /prime and the aspirations
loop, all of which run after /start. /start already owns the two writes the Mind needs
(`session-state-set.sh` and `session-persona-set.sh true` are /start-authorized), so the
smallest change that removes the cost is one branch at its hand-off marker: run init-mind.sh,
set persona (the ready latch, Q17), name the small skill. A new entry skill would need a new
authorized writer of agent state for no gain. /start's own steps still run before the latch;
they are outside the first-aspire clock by construction.

The fall-through to `Skill(boot)` when a write fails is deliberate and visible: the failed
command's output stands above the boot marker, and /boot runs both writes again and fails in
its usual, documented way. A Mind that silently stayed un-ready would be worse.

The selector is read twice, before and after `init-mind.sh`, because a first boot rewrites
profile.yaml from the framework's template (`init-agent.sh`, when `.initialized` is absent). A
line written before that would read `game-character` once and `fleet` afterwards, so /start would
enter this loop while the stop hook and the compaction restore, which read the file later, named
the fleet's. The second read makes all three readers agree: if it reads `fleet`, /start takes the
boot path too. The vessel writes the line after `init-agent.sh`, so on a vessel birth both reads
agree; the second one is for any other writer.

## Why the profile keeps no list of urgent kinds

The plan keeps the list of urgent kinds in the vessel (S.1): the body classifies, and the
harness's waking kinds decide what interrupts. A second filter in the framework (in the
observation hook or the picker) would be a second copy of that decision, and the two would
drift the first time the vessel adds a kind. So the profile treats any delivered wake as
urgent. The cost of that choice is carried openly: until the vessel sends only urgent kinds as
waking frames, every waking frame wakes the Mind, exactly as on the fleet loop. The profile's
`urgent_kinds` key is display only, so the Mind knows what can interrupt it.

## Why the wait runs inside the call

A waiting Mind must spend nothing and still react fast. The served harness does not wake an
idle session on a perception, and its scheduled wake-up fires only at an idle prompt, so an
ended turn cannot hear a farewell. A foreground call that blocks in a poll does both: it
generates no tokens while it blocks, and it returns within a second of a wake signal. One
foreground call is capped at 600 s on both harnesses, and zakcode's default is 120 s, so the
skill asks for a 600000 ms timeout (Claude Code reads it as milliseconds; zakcode reads seconds
and clamps to 600, so the same words work on both). The wait is at most 500 s:
interruptible-sleep.sh counts one-second steps, which ran 32 steps in 38-40 s on a Windows box,
so the code also bounds the wait by the wall clock, and the 100 s left covers the call's reads,
its process starts and an error pause. The skill then runs the command again; a quiet hour costs
about seven small calls. This is the same in-turn bridge rb-101350 validated for mid-goal waits.
The sleep's output goes to DEVNULL, so a killed sleep leaves no pipe for the caller to wait on
(rb-101179).

It is not the fleet's paced sleep. guard-1230 and guard-967 govern a sleep the turn ENDS on,
which must register as a background job so the stop hook allows that turn end. Here no turn
ends during the wait, so nothing registers and the stop hook is never asked.

## Why no debounce

`interruptible-sleep.sh` coalesces wakes inside `WAKE_DEBOUNCE_SECONDS` (default: half the
sleep), and a coalesced wake is DROPPED, not delayed: the signal file is consumed and the sleep
runs on (guard-6649). On a 500 s wait that would hold an urgent message for up to eight minutes.
The default exists for partner fan-out on fleet boxes (g-001-229/230), and a game character's
world has no partners posting into it, so the caller turns it off, as the script invites
callers to. The script's default is unchanged.

guard-4540 warns that interruptible-sleep consumes one-shot wake signals. That is the point
here: this wait IS the Mind's only loop's idle wait, the consumer those signals exist for.

## Why done is complete-by and failed is deferred_until

Both are existing, registered fields and wrappers, so the profile adds no schema.
`aspirations-complete-by.sh` is the one close path that works for both kinds of goal: the
daemon refuses `status=completed` on a recurring goal, and complete-by advances its
`lastAchievedAt` and counts instead. A failed run must not be picked straight back, or a goal
that cannot succeed spins the loop; `deferred_until` 30 minutes out is that pause, and the
skill tells the Mind to file smaller goals rather than repeat a failure (as-needed
decomposition, the plan's ADaPT reference). The record does nothing else, by design: the plan
asks for light records.

## Why reads are strict

The fleet's shared queue loader is fail-soft: it returns an empty list on any read error. In a
picker that would turn a broken read into "nothing due" and an idle Mind that never says why,
the confident-zero shape `verify-before-assuming.md` rule 4 forbids. So the picker raises,
prints `error`, and pauses 60 s first so a persistent fault costs one call a minute. Every
error pauses that way (no agent bound, an unreadable queue, a failed sleep script), and the
pause is Python's own sleep, so a broken sleep script cannot skip it and spin the loop. A queue
directory that is not resolved, or does not exist, counts as unreadable for the same reason: read
as an empty queue it would idle the Mind without a word. The picker checks the directory itself
rather than calling `_paths.assert_world_dir`, because that guard skips the check under own-cloud,
where the local tree is a read-through cache (guard-980); the picker reads the local files
directly, which is right on the vessel (`STORAGE_BACKEND=local`).

The next command turns ANY exception in the call into that error, named by its type: the whole
decision runs inside one catch, the stop-signal reads and the sleep's start included. The
contract is one JSON line per call: a traceback has no `next`, skips the pause, and the skill would
run the command again at once, spinning the loop. A record of the wrong shape (goals that are not
a list, an id that is a list) is skipped instead, as the loader already skipped an aspiration or
goal that is not an object; the catch-all is for what nobody foresaw. A time that cannot be read
(of the wrong type, or out of range like a year-9999 stamp with an offset) reads as absent, as the
selector's `hours_since` reads it (None, and the selector fails open): read strictly, one such goal
would turn every call into an error and starve every healthy goal, and goal-selector.py's rule is
that one bad record costs one record, not the whole selection. Nothing is dropped that way: the
goal is still read and still runs, so there is no silent loss to count (guard-1893's case). Where
the OS clock cannot place a stamp with an offset (Windows' localtime refuses years before 1970 and
years far ahead, where Linux converts them), that stamp reads as absent on one box and as a time on
another, a difference only a corrupt record reaches. Printing follows the same rule: text UTF-8
cannot carry, a lone surrogate from a stored `\ud83d` escape, would make `print` raise on every call,
so it is written as its escape, which a JSON reader reads back as the same value (the `--first`
text is read by the Mind, not parsed, and keeps the six characters). A queue is split at "\n" only, because
`splitlines()` also splits at U+2028 and U+0085, which a writer that keeps non-ASCII text raw can
leave inside a value.

## Why the fleet's seed aspirations are skipped, by id and title

`init-agent.sh` copies `agent-aspirations-initial.jsonl` into every Mind's agent queue at birth
(asp-001 "Maintain Agent Health": reflection, replay and the like), and `init-world.sh` seeds the
world queue the same way when it is absent. Those are a fleet agent's chores; a character that
picked them would spend its budget on the maintenance this light profile leaves out by design.
The match is id AND title. The id alone would also skip a vessel-written aspiration, which takes
the next free id (asp-001 in an empty queue). `source: bootstrap` cannot tell them apart either:
the vessel's own seed aspirations carry it too. The seed files are read on every call, so a
seed the framework adds later is skipped with no change here.

## Why eligibility copies the fleet's rule

A character's queue is written by the same writers the fleet uses, so a goal's `participants`
must mean the same thing on both loops. A looser rule ("the agent is among them") would pick a
goal routed to a named partner, and would read a bare string as a list of characters. The
picker copies `goal-selector.py`'s `_is_agent_eligible` after `_ensure_list`, and a test runs
both over one table, so a change to the fleet's rule fails here until this copy follows.

## Why the picker holds what the fleet holds

The picker is a small subset of `goal-selector.py`. The second review (2026-11-14) found it
looser than the fleet in four places where a writer meant to hold a goal, the third found the
claim hold on the wrong field and the defer rule reading an input the selector does not, and the
fourth found a claim lapsing where the selector never lets one lapse (an in-progress goal, the
agent queue) and a set time ahead of now holding where the selector fails open. Each is
closed the simplest way that keeps the writer's meaning, and every copied constant is pinned to
its original by a test:

- **A goal whose id is not non-empty text** is never picked. The record names a goal by its id as
  text, so any other id would be served on every call and starve the queue. The fleet skips it
  too (`goal-selector.py` `goal_record_id`).
- **In-progress** stays pickable, unlike the fleet's pending-only rule, because this loop claims
  nothing: a goal a fleet loop left in-progress would otherwise never run again. One that another
  agent has claimed is not: the selector never offers it, and an in-progress goal under a claim is
  that agent's work in hand. A claim's age is not its holder's pulse (rb-12192: live Bodies run 5.8
  to 17.4 h), so the picker leaves it alone for good rather than run it twice.
- **A claim by another agent** on a pending goal of the world queue holds it until the claim lapses
  `claim_timeout_hours` (4 h) after `claimed_at`, at most twice a recurring goal's interval, as the
  selector lets it lapse there; the goal is then due since the lapse. The fleet follows its pick
  with `aspirations-claim.sh`; this loop claims nothing, so a goal whose holder is still running it
  when the claim lapses runs twice, the exposure the in-progress rule above avoids. It is accepted
  for a pending goal because the bound is the fleet's own: the claim endpoint takes back a claim
  older than the same timeout (`aspirations_write.py`, the staleness take-back of g-115-1841), so a
  fleet agent takes the same goal at the same lapse; and a character's queue has one runner, so a
  foreign claim there is left over from another loop. The bound is `multi_agent.claim_timeout_hours:
  4` in `core/config/aspirations.yaml`, copied as `CLAIM_TIMEOUT_H` and pinned by a test: if it
  moves, this acceptance moves with it. The selector's agent-queue
  `collect_candidates` call passes no claim timeout, so in the agent queue a claim holds for good,
  here as there. A claim with no `claimed_at`, or one ahead of now, holds nothing in the world
  queue there or here (`hours_since` reads neither). The fleet's other two claim forms (a sibling
  Body of the same Mind, a session claim with no name) need a second Body, which a character does
  not run.
- **blocked_by** holds while a named goal is live, by the fleet's own terminal set
  (`aspirations.py` `TERMINAL_GOAL_STATUSES`, copied and pinned by a test). The fleet also holds
  a goal whose prerequisite is gone (archived, skipped, never filed) until a timeout on
  `blocked_since`; the picker releases it at once. Waiting for a prerequisite that can no longer
  finish only stalls a character, and a goal with no `blocked_since` would wait forever. A goal
  waiting on one that never finishes (a cycle, itself, a prerequisite only someone else can run)
  waits for ever on the fleet too: the selector holds a live prerequisite whatever its age
  (g-115-1344), and the precheck's `dependency-cycle-check.py` only reports a ring, never breaks
  one, because choosing the edge to break is a judgment about intent. This profile runs no
  precheck, so the report moves into the wait line: `held` names each goal its `blocked_by` holds
  and the live goals it waits on. A Mind waiting with `until` null and a goal in `held` is stuck,
  not quiet. The picker writes no diary line for it: `held` is on every wait line already, a line
  per call would repeat it every 500 s, and the skill's wait row says what to do (keep running the
  loop; never edit a `blocked_by` to free a goal).
- **defer_reason** holds as the selector holds it, from the selector's inputs: a past
  `deferred_until` never clears a reason (g-115-3150, where a stale date released a destructive
  goal to rank 1); `human_blocked:` and `member_paused:` never expire (pinned to
  `_NEVER_EXPIRING_DEFER_PREFIXES` by a test), and `member_paused:` matters most here, since it is
  a member pausing a goal from the Planned board; any other reason holds until its set time +
  `defer_reason_timeout_hours` (120 h), and a reason with no set time, or a set time ahead of now
  (`hours_since` reads a negative age as absent), fails open, as the fleet's does, rather than
  freezing a goal no sweep in this profile would ever reclaim (guard-5957). The
  selector reads no per-goal `defer_reason_timeout` (only `_wake_timers.py` does, for wake times,
  and no writer sets one), so the picker reads none either: a parity claim covers the inputs, not
  just the rule (rb-11405). The selector's handoff-gated defer (`_is_handoff_gated_defer`, a
  structured defer on a goal with `handoff_to`) never fails open there; it is routing, which this
  profile does not read (below).

These readings differ from the selector's on purpose. The fifth review (2026-11-14) ran both over
one table of claim, recurrence, status, queue and stamp cases and found no other difference; a
difference not listed here is a defect to report:

- **A stamp with a numeric offset** (`+01:00`) is converted to the process's zone (below, "Why the
  clock"); **a trailing `Z`** is dropped and the time read as written. The selector's naive
  arithmetic raises TypeError on either and reads it as absent, so it ignores the time a writer
  meant; the picker honours it.
- **A stamp with a space for its `T`** (`2026-11-14 11:00:00`) is a time here; the selector's
  `hours_since` reads a stamp with no `T` as absent. While such a stamp is young the picker holds
  a goal the selector offers, for at most the claim lapse, the defer timeout or the interval. The
  framework's writers stamp the `T` form, so only another writer reaches it.
- **`interval_hours: 0`** reads as the 24 h default here; the selector reads it as always due. In
  this loop that would run the goal back to back with no wait, spending the character's budget.
- **A `created_at` ahead of now** makes the goal wait until then; the selector has no `created_at`
  gate. On the vessel one clock writes and reads, so only a clock stepping back reaches it.
- **An in-progress goal no other agent claims** is pickable here; the selector offers pending goals
  only (above, "In-progress").
- **A claim by another Body of this same agent, or a session claim with no agent name**
  (`claimed_by` empty, `claimed_by_sid` set), holds nothing here; the selector holds both. A
  character runs one Body.

The fleet's other gates are left out on purpose: skill blockers, cadence signals, abstentions,
routing (`handoff_to`, `intended_agent`, the handoff-gated defer), curriculum stages, the
hypothesis and precondition gates (`resolves_no_earlier_than`, `fire_when`,
`verification.preconditions`), the fresh-session requirement, the close-review hold and an
aspiration's `cooldown_days` are written or cleared by fleet machinery a character Mind does not
run. A gate copied without the machinery that clears it only freezes goals.

## Why the clock is the process's wall clock

The picker compares stored naive timestamps with `datetime.now()`. The framework's posture is
naive UTC on every box (TZ=UTC in `.claude/settings.json`, and the box's own zone where the OS
allows; `architecture-reference.md`, "Timestamp Posture"), and the stores are stamped on that
same clock: the goal writers stamp `created_at`, `lastAchievedAt` and `defer_reason_set_at` with
`datetime.now()` (the daemon's `mind_api/src/endpoints/aspirations_write.py`, 48 sites, which
stamps `lastAchievedAt` at complete-by; `aspirations.py`, 12; none zone-aware), and
`goal-selector.py` compares with it. A second, explicitly-UTC clock in the picker would be right
only where the posture already holds, and wrong exactly where it does not, since there the
writers stamp local time. One clock keeps every comparison inside one zone, which is what the
posture exists for. The daemon is a long-lived process, so its zone is the one it started with:
the picker and the stamps agree while both processes carry TZ=UTC. A box that breaks the posture
breaks the fleet's selector the same way, and is fixed at the box (TZ=UTC), not here.

For the same reason a stamp written with a numeric offset is converted to the process's zone, the
zone `datetime.now()` reads, never to UTC: then it agrees with the naive stamps whatever that zone
is, where a UTC conversion would put it hours off on any box not at UTC. A trailing `Z` is not
converted: `_wake_timers._parse_iso`, which the picker shares with the wake timers, drops it, so the
time is read as written. Under the posture that is the same instant; on a box that breaks the
posture it is off by the box's offset, as every naive stamp there is. Converting it would change
the wake timers too, which this goal does not touch.

## Why the record never guesses a queue

A goal id is unique within a queue, not across the world and agent queues: a goal's `source`
names its queue (rb-12833). Taking the first match would close the world goal when the agent
goal was the one run. character-next.sh prints each goal's source, the record takes it as
`--source`, and without it an id found in both queues is refused, not guessed.

## Why body_skill and urgent_kinds come from profile.yaml

The framework must not name a vessel's body tool or its path; the vessel plants its body skill
and knows where it is. One key naming that file lets the first context quote the skill's own
one-line description (which names the exact tool path and verbs, rb-13052) without the
framework knowing either. If the seed bundle later carries these values elsewhere, only the two
readers in `character-loop.py` move.

## Why the skill gate exempts it and the compaction restore branches

Both were found by asking what every fleet hook on a character Mind's path would tell it.
zakcode reports its `use_skill` tool to hooks as `Skill`, so the dedup gate would answer the
stop hook's re-delivery with "already in context, do NOT re-invoke": the shape guard-803
names, and the one `worker-loop` lived with unnoticed (its SKILL.md was never re-read).
zakcode also fires SessionStart(compact) and hands the restore banner to the model (rb-11496);
on a small window that is every couple of minutes. The fleet's banner opens with a deadman
re-arm and ends "Re-enter /aspirations loop", so it would pull the Mind off its own loop at
each compaction. The character banner re-arms nothing because the stop hook arms the wake-up
on every turn end, and it names no goal because a goal left unrecorded simply comes due again.
The profile is read in the bash wrapper and handed to Python as `LOOP_PROFILE`, the same
hand-off stop-hook.sh uses, so loop-profile-get.sh stays the one reader.

guard-4754 asks anyone adding a name to that exemption list to count first. It now holds three
loop orchestrators: aspirations (with its family), worker-loop and character-loop. The root
cause that guard named, a manifest that survived compaction, is fixed now (sessionstart-orchestrator.sh
Step 2.9, g-115-7188), so this entry does not stand in for a missing reset. It exists because,
inside one context, the stop hook says "Your FIRST action MUST be: Skill('character-loop')" and
the gate would answer "Do NOT re-invoke": two framework voices contradicting each other at the
one moment the loop must re-enter. If a fourth loop orchestrator needs the same entry, make it
a property the skill declares instead of adding a fifth name.

## What the fleet loop does that this loop does not

A new orchestrator silently misses every protection keyed on a phase it never runs (rb-6947),
so the sweep was done. Still on: the heartbeat, ticked by the Bash hook at tool-call cadence
(bash-agent-inject.py `_maybe_tick_heartbeat`), and no wait runs past 500 s; crash recovery
skips compaction and resume (recovery-gate.sh's source gate), so a running Mind is not demoted
mid-run; the deadman wake-up, carried by the stop hook's block output. Off: iteration-close and
everything only it calls, among them the iteration push and `agent-watchdog --tick`. The plan
asks for a light record (S.4). If a character Mind ever needs one of those, call it from
character-record.sh, the profile's one record step. On, but not fitted: the loop-exhaustion
fence reads a still execution diary as a stall, and this profile's waits write no diary line.
The fleet has the same gap with a queue of time-gated goals, so one goal owns both
(g-115-9350); the convention's section 6 records it.

## Cross-references

- rb-101350 — the foreground in-turn wait
- guard-1230, guard-967 — the fleet's paced sleep, which this wait is not
- guard-803 — loop orchestrator skills are exempt from per-invocation refusals
- guard-4754, g-115-7188 — count a gate's exemptions; the compaction reset that fixed the root cause
- rb-6947 — sweep every loop protection when a new orchestrator appears
- rb-11496 — zakcode delivers the SessionStart(compact) banner
- rb-11349 — the deadman wake-up is the re-entry path on the served harness
- guard-6649, guard-4540 — interruptible-sleep's debounce and signal consumption
- guard-3626, guard-4876 — update-goal replaces the field it writes
- rb-13052 — naming the tool, the exact path and "once" yields the aspire
- rb-12833 — a goal's `source` is its queue
- rb-101179 — a timed-out subprocess holding a pipe can hang on Windows
- g-115-9350 — the loop-exhaustion fence reads waiting as a stall (fleet and character)
- g-115-3150 — a past deferred_until must not clear a defer_reason (the fleet's rule, copied)
- guard-5957 — a hold nothing clears is a permanent wedge
- g-115-1344, `core/scripts/dependency-cycle-check.py` — the fleet holds a live prerequisite
  whatever its age, and reports a dependency ring without breaking it
- rb-12192 — a claim's age is not its holder's pulse
- rb-11405 — a parity claim covers the inputs, not only the rule
- `.claude/skills/character-loop/SKILL.md` — the loop as the Mind reads it
