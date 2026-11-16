# Character Loop (the game-character loop profile)

The loop a Mind runs when its profile selects `game-character`: urgent first, then its next
due goal (picked by plain code), a one-line record, then a wait until the next due goal or a
delivered wake. It replaces the fleet's /boot + /prime + aspirations loop for that Mind only.
Built for g-384-14 (plan steps S.4, S.6, T.2 and T.3 of the One Body plan's seeded-Minds and
birth-skills nodes). Why each piece looks the way it does: `core/config/rationale/character-loop.md`.

## 1. The selector

| Where | `agents/<id>/profile.yaml`, one top-level line: `loop_profile: game-character` |
|---|---|
| Default | absent file, absent line, or any other value: the fleet loop. No Mind changes until it is written. |
| Reader | `bash core/scripts/loop-profile-get.sh [<agent-dir>]` prints `game-character` or `fleet`. Pure bash; the one reader. |
| Writer | the vessel, once, at the Mind's birth (per-character Minds only), after `init-agent.sh`, which rewrites profile.yaml on a first boot. The framework never writes it. |

The line is a plain scalar: quotes and a trailing comment are allowed, indentation is not.

## 2. The entry

The first word stays `/start <id>`. At /start's hand-off marker, when the selector reads
`game-character`, /start itself runs `init-mind.sh` and `session-persona-set.sh true` (both
authorized /start writes) and names `Skill(character-loop)` instead of `Skill(boot)`. Persona
true is the Mind's ready latch, so the first-aspire clock starts there. /boot, /prime and the
aspirations loop never run. The selector is read again after `init-mind.sh`, because a first boot
rewrites profile.yaml (`init-agent.sh`), and the stop hook and the compaction restore read the
file as it is then. If either write fails, or the second read is not `game-character`, the marker
falls through to the ordinary `Skill(boot)` path, which runs both writes again and reports a
failure in its own way.

## 3. The loop: `bash core/scripts/character-next.sh`

One JSON line per call:

| `next` | Meaning | The skill then |
|---|---|---|
| `goal` | `goal` = {id, title, skill, priority, recurring, source}: the next due goal | runs it, records it |
| `woke` | a wake signal broke the wait | answers what was delivered, runs next again |
| `wait` | nothing came due within the wait (at most 500 s; `until` = the next due time or null; `held` = each goal its `blocked_by` holds back, with the live goals it waits on, `{}` when none, at most 10 goals in queue order) | runs next again |
| `stop` | `stop-requested` or `stop-loop` is raised | invokes `Skill(aspirations-graceful-stop)` |
| `error` | no agent is bound, a queue could not be read, the sleep script failed, or anything else failed in the call (named by its exception type); printed after a 60 s pause, none with `--peek` | writes one diary line, runs next again |

`--peek` decides without waiting. `--first` prints the first context (section 5).

**Which goals.** Goals of an active aspiration in the world queue, then the agent queue, whose
`id` is non-empty text, with status `pending` or `in-progress` (this loop claims nothing),
eligible by the fleet's participant rule (`goal-selector.py` `_is_agent_eligible`; a test pins
the two): none named, or `agent`, picks; `[user]` alone never does; the agent's own name picks; a
list naming only other agents does not. A goal another agent has claimed (`claimed_by`, not this
agent) is never picked when it is `in-progress` or in the agent queue: the selector never offers
an in-progress goal and gives the agent queue no claim timeout, so such a claim holds for good
there too (a claim on a pending world goal lapses: below). A goal whose `blocked_by` names a goal that is still live
(read, and not completed, skipped, expired, decomposed or superseded) waits for it, and the wait
line's `held` names it with the goals it waits on; an id that names no live goal holds nothing. A
goal waiting on one that never finishes (a cycle, itself, a prerequisite only someone else can
run) waits for ever, as on the fleet: `held` is where that shows. The
framework's own maintenance aspirations, copied into every Mind from
`core/config/world-aspirations-initial.jsonl`, `agent-aspirations-initial.jsonl` and
`agent-aspirations-onboard.jsonl`, are skipped, matched by id and title together.

**When due.** A recurring goal at `lastAchievedAt` + its interval (`interval_hours`, else
`remind_days` x 24, else 24 h); a recurring goal that never ran, and a one-shot goal, since
`created_at`. Never before a `deferred_until` still ahead. Once none is ahead, a `defer_reason`
holds as `goal-selector.py` holds it: one opening `human_blocked:` or `member_paused:` is never
picked; any other holds until `defer_reason_set_at` + 120 h (`aspirations.yaml`
`multi_agent.defer_reason_timeout_hours`; the selector reads no per-goal timeout, and neither
does the picker), and not at all with no set time or one still ahead (the selector's
`hours_since` reads neither). A past `deferred_until` never clears a `defer_reason` (g-115-3150).
Another agent's claim on a pending goal of the world queue holds it until the claim lapses 4 h
after `claimed_at` (`multi_agent.claim_timeout_hours`; at most twice a recurring goal's
interval), as the selector lets a claim lapse there; the goal is then due since the lapse, as a
past `deferred_until` makes it due since that time. A `claimed_at` that is absent, unreadable or
still ahead holds nothing. A timestamp with a numeric offset (`+01:00`) is converted to the
process's zone; a trailing `Z` is dropped and the time read as written, the same instant under the
posture below. One that does not parse, or is out of range, reads as absent. The clock is the process's wall clock, naive UTC by
the framework's posture (`architecture-reference.md`, "Timestamp Posture"), the clock the fleet's
selector and the goal writers use.

The picker reads these fields and no others. None of the fleet's other gates is read: skill
blockers, cadence signals, abstentions, routing such as `handoff_to` and the selector's
handoff-gated defer, curriculum stages, `resolves_no_earlier_than`, `fire_when` and
`verification.preconditions`, a goal that needs a fresh session, the close-review hold and an
aspiration's `cooldown_days`. These readings differ from the selector's on purpose: a stamp with an
offset or a `Z`, a stamp with a space for its `T`, a zero `interval_hours`, a `created_at` ahead of
now, an in-progress goal no other agent claims, and a claim by another Body or a nameless session
of this agent. Each, with its reason, is in `core/config/rationale/character-loop.md`, "Why the
picker holds what the fleet holds"; a difference not listed there is a defect to report.

**Order.** HIGH, then MEDIUM, then LOW; then the oldest due; then the id.

**The wait.** With nothing due, the call runs `interruptible-sleep.sh` in the foreground for
min(next due, 500 s) with `WAKE_DEBOUNCE_SECONDS=0`, then decides again. It wakes on the
signals interruptible-sleep watches (perception-received among them) and returns at once on a
stop signal. The wall clock bounds the wait too, because the script counts one-second steps,
which run long on a loaded box. One foreground call is capped at 600 s on both harnesses, so the
caller gives the call a 600000 ms Bash timeout (zakcode's default is 120 s), and 500 s leaves it
room for its reads and an error pause.

**Reads are strict.** A missing queue file is an empty queue. An unreadable file, a line that is
not JSON, or a queue directory that is not resolved or does not exist is an `error`, never
"nothing due". A record of the wrong shape (an aspiration that is not an object, goals that are
not a list, a goal that is not an object) is skipped, and a time of the wrong type or out of range
reads as absent, so one bad record never stops the queue. Text UTF-8 cannot carry (a lone
surrogate, which a stored `\ud83d` escape decodes to) is printed as its escape, for the same reason:
inside the JSON line a reader decodes the escape back to the same value; in the `--first` text it
stays the six characters `\ud83d`. Records are split at newlines only, so
a raw line separator inside a value stays in its record. The queues are read from their local
files: the vessel runs `STORAGE_BACKEND=local`.

## 4. The record: `bash core/scripts/character-record.sh [--source world|agent] <goal-id> done|failed "<one line>"`

| Outcome | Goal write | Then |
|---|---|---|
| `done` | `aspirations-complete-by.sh <goal-id> <agent> --source <queue> --key-finding "<line>"`: a recurring goal advances `lastAchievedAt` and its counts; a one-shot goal closes | one execution-diary line |
| `failed` | `aspirations-update-goal.sh --source <queue> <goal-id> deferred_until <now + 30 min>` | one execution-diary line |

`--source` is the queue character-next.sh printed with the goal. Without it the id must name a
goal in one queue only: an id found in both queues is refused, never guessed. It prints one
JSON line and exits 1 when a write fails.
No other field changes: there is no reflection, encoding or report step in this profile.

## 5. The first context: `bash core/scripts/character-next.sh --first`

Iteration 1 reads it, sends exactly one aspire, records the goal that aspire served, and goes
to the loop. Nothing else loads before the first aspire. It prints, capped:

| Part | Source | Cap |
|---|---|---|
| Who you are | `agents/<id>/self.md`, body after the front matter | 1200 chars |
| Your goals | the picked goals (section 3), due first; id, priority, title, cadence, skill, source | 10 lines, titles 100 chars |
| Your body | the `description:` line of the file named by `body_skill:` in profile.yaml (a path relative to the workspace root) | one line |
| Urgent kinds | `urgent_kinds:` in profile.yaml, else the plan's defaults | one line |
| The menu | where it arrives (a perception); nothing is read | one line |

## 6. The stop hook, the skill gate and the compaction restore

When `stop-hook.sh` refuses a turn end of a game-character Mind, its reason names
`Skill('character-loop')` instead of `Skill('aspirations')`. Every gate before that, and every
line appended after the opening sentence, is unchanged. The deadman wake-up keeps the sentinel:
the harness resolves it to the skill the last refusal named.

`context-reads-skill-gate.sh` exempts `character-loop` from its "already in context" refusal,
as it exempts `aspirations` and `worker-loop`, so that re-delivery is never refused.

After a compaction, `postcompact-restore.sh` reads the selector; for `game-character` the
restore prints three lines that name `Skill('character-loop')` and `character-next.sh` in place
of the fleet's banner (no deadman re-arm, no in-flight goal anchor).

Known gap: the loop-exhaustion fence in the same hook counts refused turn ends while the
execution diary stands still (pause at 4, stop at 10, once still for 900 s). This profile writes
the diary only when it records a goal, reacts to a perception or reports an error, so a quiet
Mind whose model keeps ending turns on text reaches the fence while it is only waiting. The
fleet loop has the same gap with a queue of time-gated goals: g-115-9350 owns both.

## 7. Profile keys the profile reads

| Key | Read by | Written by |
|---|---|---|
| `loop_profile` | loop-profile-get.sh (/start, stop-hook.sh, postcompact-restore.sh) | the vessel, at birth |
| `body_skill` | character-next.sh --first | the vessel (or the seed), at birth |
| `urgent_kinds` | character-next.sh --first (display only) | the seed, at birth |

## 8. What the profile does not decide

- **Which kinds interrupt.** The vessel's urgent channel and the harness's waking kinds decide
  that; the profile treats any delivered wake as urgent and keeps no list of kinds that
  filters anything. Until the vessel sends only urgent kinds as waking frames, every waking
  frame wakes the Mind, as it does on the fleet loop.
- **The skills a goal names.** A goal's `skill` field names it; the profile invokes it.
- **The menu.** It arrives as a perception; the first context only says so.
- **Curriculum gates.** Not consulted by the picker; no stage restricts goal kinds yet.
- **Pace and spend.** The seed's intervals and the Mind's budget set them, through the goals'
  intervals. An idle Mind costs one small call per wait of at most 500 s.
- **The preload.** The harness folds its guide file and rules into every turn, and /start's own
  text runs before the ready latch. Neither is the profile's to set.

## 9. Files

| File | Role |
|---|---|
| `core/scripts/loop-profile-get.sh` | the selector's one reader |
| `core/scripts/character-loop.py` | the picker, the wait, the first context, the record |
| `core/scripts/character-next.sh` | `next`, `--peek`, `--first` |
| `core/scripts/character-record.sh` | `record` |
| `.claude/skills/character-loop/SKILL.md` | the loop as the Mind reads it |
| `.claude/skills/start/SKILL.md` | the hand-off branch (section 2) |
| `core/scripts/stop-hook.sh` | the refusal reason (section 6) |
| `core/scripts/context-reads-skill-gate.sh` | the re-entry exemption (section 6) |
| `core/scripts/postcompact-restore.sh`, `postcompact-restore.py` | the compaction restore (section 6) |
| `core/scripts/tests/test_character_loop.py` | the tests |
