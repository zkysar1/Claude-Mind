# Character Loop (the game-character loop profile)

The loop a Mind runs when its profile selects `game-character`: urgent first, then its next
due goal (picked by plain code), a one-line record, then a wait until the next due goal or a
delivered wake. About every 20 minutes of a busy run it asks the Mind for one line to keep, and the
Mind's next first context shows it the newest. It replaces the fleet's /boot + /prime + aspirations
loop for that Mind only.
Built for g-384-14 (plan steps S.4, S.6, T.2 and T.3 of the One Body plan's seeded-Minds and
birth-skills nodes). Why each piece looks the way it does: `core/config/rationale/character-loop.md`.

> **Being retired under plan v5 (2026-12-19).** Tree node `one-body-body-loop-tree-plan`
> (sections 9 and 12) merges this loop into the fleet's one loop: g-391-336 gives the one loop
> this loop's manners for game Minds, g-391-337 judges the two on one test world, g-391-338
> switches game-character Minds to the one loop (section 1, "The switch"), and g-391-339 deletes
> this loop after the switch has held a release. Until then this page describes what a Mind runs
> while its profile has the line. Pointer added for g-398-13.
>
> **No yardstick for anything (the owner, 2026-12-24).** The Mind to mirror,
> to test against and to price a cheaper design by is the one on the one loop (`body-manners.md`).
> This loop costs less because it thinks less, so its cost and its answers are no goal to reach.

## 1. The selector

| Where | `agents/<id>/profile.yaml`, one top-level line: `loop_profile: game-character` |
|---|---|
| Default | absent file, absent line, or any other value: the fleet loop. No Mind changes until it is written. |
| Reader | `bash core/scripts/loop-profile-get.sh [<agent-dir>]` prints `game-character` or `fleet`, or `v2` where `V2_ENABLED=1` is set (skill v2-run). Pure bash; the one reader. |
| Writer | the vessel's birth recipe, for per-character Minds only: at the Mind's birth, after `init-agent.sh` (which seeds only a missing or empty profile.yaml: a line written before it would keep the rest of the template out), and on every later boot, then this line alone. The framework never writes it. |

The line is a plain scalar: quotes and a trailing comment are allowed, indentation is not.

**This loop runs only in such a home** (g-391-406: a Mind that took itself for "a game
character" walked in from the one loop and never finished boot). Where the reader prints
`fleet`, `character-next.sh` answers `{"next": "refused", ...}` and exits 2 before it reads,
waits or writes anything, and the PreToolUse[Skill] hook (`subagent-loop-skill-gate.py`)
refuses the skill `character-loop`; both name `Skill(aspirations)` with args `loop`.
`character-record.sh` and `character-recall.sh` are not refused: the one loop uses them.

**The switch (g-391-338).** At each boot the recipe reads the Mind's installed
`core/scripts/orchestrator-entry-battery.py`. With the row `"body_manners"` in it the one loop fits a
body (`body-manners.md`), so on a server whose body log runs in `channels` the recipe writes no line
and takes out one that says `game-character`. Without the row, in any other mode of the body log, or
under the recipe's own hold (its way back), it writes the line as before. Any other value stays.
**So that row's text is a contract with the recipe**: renamed or respelled, those Minds go back to
this loop with no error anywhere. `test_body_manners.py` pins it, and it stays until g-391-339.

## 2. The entry

The first word stays `/start <id>`. /start's last step is `start-handoff.sh --agent <id>`, which
chooses the skill that runs next and prints the one marker that names it. When the selector reads
`game-character`, the script runs `init-mind.sh` and `session-persona-set.sh true` (both
authorized /start writes) and names `Skill(character-loop)` instead of `Skill(boot)`. Persona
true is the Mind's ready latch, so the first-aspire clock starts there. /boot, /prime and the
aspirations loop never run. The selector is read again after `init-mind.sh`, because a first boot
seeds a missing or empty profile.yaml (`init-agent.sh`), and the stop hook and the compaction
restore read the file as it is then. If either write fails, or the second read is not `game-character`, the script
names the ordinary `Skill(boot)` path, which runs both writes again and reports a failure in its
own way.

## 3. The loop: `bash core/scripts/character-next.sh`

One JSON line per call. While a person who typed or spoke to the Mind waits, every row but `stop`, `idle` and `error` begins with `first`:
where the answer is heard, in the chat for what was typed and through the body for what was said in the world. It comes before the row's own
business.

| `next` | Meaning | The skill then |
|---|---|---|
| `goal` | `goal` = {id, title, skill, priority, recurring, source}: the next due goal, plus `aspire_phrase` = the phrase of the last aspire sent for it, in this body or an earlier one, when one was ever sent ("A goal keeps its phrase", section 4), plus `sent` = {phrase, at} when an aspire sent for it still has no proof and its wait has ended (section 4), plus `recall_reads_per_hour` = {at_least, at_most} when the goal sets a recall floor (section 7), plus `again` = how often and since when this same goal was handed out in this run with nothing recorded for it since, and the commands that record it (neither a diary line nor a kept line is the record, g-374-18757) | runs it, records it |
| `aspire` | the body counts no aspire of the Mind's in this run ("The aspire owed", below): `send` = the command, `keys` = what may go in place of its `<key>` (no `keys` when `send` is whole), `do` = what to do, in words, and `goals` = the goals to choose from, as the first context lists them. When an aspire already waits for its proof, `goal_id` and `source` name its goal instead of `goals`: that same aspire is sent once more, and nothing is recorded | does what `do` says, runs next again |
| `learn` | one line worth keeping is asked for: `since` = when it was last asked in this run, or when the run began ("The line to keep", below) | keeps one line (section 4) or nothing, runs next again |
| `woke` | a wake signal broke the wait; `wake_source` names it when the sleep script named it (the signal's name, and for `perception-received` the staged envelope's kind as `perception-received:change` or `perception-received:farewell`; absent when the sleep printed no name) | answers what was delivered, runs next again |
| `consolidate` | nothing is due, and some kept lines whose record carries their body-log entry were never offered: `lines` = up to 5 {id, at, line}, newest first, and `do` = the command. Once a run ("Consolidating", section 4) | keeps for good the ones worth it (`--promote`), or none, runs next again |
| `wait` | nothing came due within the wait (at most 500 s; `until` = the next due time or null; `held` = each goal its `blocked_by` holds back, with the live goals it waits on, `{}` when none, at most 10 goals in queue order; plus `sent` = [{id, source, phrase, at}] while an aspire waits for its proof, oldest first, section 3's hold; plus `parked` = when the body went down, while it has been down 2 minutes: the park, below) | runs next again |
| `stop` | `stop-requested` or `stop-loop` is raised | invokes `Skill(aspirations-graceful-stop)` |
| `idle` | `agent-state` is not `RUNNING`: the agent was stopped, or never started, and a wake-up still held on the session brought the Mind back. No goal is offered and nothing waits | cancels the held wake-up (`ScheduleWakeup` with `stop: true`), then ends the turn |
| `error` | no agent is bound, the storage backend is not local, a queue could not be read, the daemon the record is written through does not answer, the sleep script failed, or anything else failed in the call (named by its exception type); printed after a 60 s pause, the loop's own diary line naming it written first; neither with `--peek` | runs next again |

`--peek` decides without waiting, pausing or writing a diary line. `--first` prints the first
context (section 5), or the `idle` line when the state gate below holds; a failure in it ends in
the same `error` row.

**The row is certain.** `character-loop.py` prints it, errors included. When that process cannot
print one (an import error, no `python3`, a path the shell mangled), `character-next.sh` is not an
`exec`: it pauses 60 s, writes the diary line itself and prints the `error` row, and exits 1. A
fault never reaches the Mind as a traceback with no `next`, which the Mind would answer by running
the command again at once. The pause is `ERROR_WAIT_S` in the script and in the wrapper (a test
pins the two together).

**The state gate.** Every call decides in this order: a raised stop signal (`stop`), then
`agent-state` not `RUNNING` (`idle`), then a dead body ("The park", below), then an aspire the body is
still owed (`aspire`), then a line to keep when one is due (`learn`), then the goals.
The storage-backend and daemon checks of the `error` row run only after the first two: a stopped
Mind goes `idle` and never repeats an `error` about a backend or a daemon it has no use for. The state
is read as `session-state-get.sh` reads it: every whitespace character stripped, and an absent file is
`UNINITIALIZED`, not `RUNNING`. It is read again after a wait (up to 500 s). This is the character twin of
the fleet loop's Phase -1.5 state gate (`.claude/skills/aspirations/SKILL.md`), and it reads
`agent-state`, not the stop signals, because a finished graceful stop has deleted both of them
(`stop-requested` at D3, `stop-loop` and `running-session-id` at D6) while `agent-state` stays
`IDLE`. `/start` writes `RUNNING` before it names `Skill(character-loop)` (`.claude/skills/start/SKILL.md`),
so a started Mind is never idle. The stop signal comes first because a signal raised while the state
already reads `IDLE` is a graceful stop that was interrupted after D1 (D1 sets `IDLE`, D2 sets
`stop-loop`), and `Skill(aspirations-graceful-stop)` has to finish it. A state file that exists but
cannot be read is an `error`, never `idle`: `idle` cancels the wake-up and ends the turn, which on a
live Mind is the end of its loop. The reasoning is in `core/config/rationale/character-loop.md`,
"Why the loop reads agent-state and the hook cancels the wake-up".

**Residual: a stop that died before D1.** Its `agent-state` still reads `RUNNING`. While its signed
`stop-requested` stands the loop answers `stop`; once a restart retires an expired signed stop, nothing
on disk tells that Mind from a live run, and the loop runs on. The gate closes the stopped Mind, not a
stop that never reached its first write. Closing it takes a record `/stop` writes before it can fail,
which is a change to `/stop` and not part of this gate.

**The aspire owed.** `aspire` is handed out while the body's own record counts no aspire of the Mind's
in this run: none was sent, the body refused it, or the body's process restarted since. That record is
two files the body's tool keeps beside the workspace: `../aspire.last`, the aspire the Mind asked for,
and `../aspire.sent`, the mark the tool writes when the body took it. The mark counts when it is that
aspire's own, the aspire was kept in this run, and the two were written within 10 s of each other: later
than that is the tool sending a kept aspire again by itself, which is not the Mind aspiring. Recording the
aspire `sent` remembers the body process that took it, before the body's next beat marks it again. The first
context is the first ask. The next call asks again at once, then one ask comes every 5 minutes, 10 in all
for each body process, so a body that can never take one is not asked for ever. An aspire that was taken
stays taken when the Mind clears it. An urgent survival goal that is due goes first, and its own aspire
counts. No row is handed out when the record cannot say (a body that speaks for a whole environment, a
tool that writes no mark, a file that cannot be read), or when the body's units list names nothing to aim
at. The ask is stamped in `agents/<id>/session/body-manners.json` before it is handed out, and not handed
out when the stamp does not land; `--peek` names it and stamps nothing. The step never stops the loop: a
failure in it is named on stderr and skips this one. The row needs no daemon check, because `send` goes to
the body and not through the daemon. The rule is `core/scripts/body_manners.py`'s, which the one loop asks
by too (`body-manners.md`, "First aspire"). Why: `core/config/rationale/first-aspire.md`.

**The line to keep.** `learn` is handed out 10 minutes into a run, then at most every 20 minutes,
and only when the Mind recorded or did something since the last timed one (since the run began,
for the first). That schedule is the timed offer. A run begins when `/start` writes `agent-state`:
the file's own time. The evidence is
the Mind's execution diary: any line from then on but the loop's own error lines, its kept lines, and
a perception answered `decision=ignore`. The row comes before any goal, or a busy queue would starve
it. A reaction to an act staged for the Mind offers it too, at once and once per reaction, when
something was recorded or done since the last offer of either kind: the row carries the reaction's
envelope id beside `since`. A reaction offer does not move the timed one: it reaches the Mind with the
reaction's own frame, which the Mind answers first. Each offer is stamped in
`agents/<id>/session/character-learn.json` (`run`, `offered_at`, `reaction_at`, `reaction_seen`,
`journal_session`) before it is handed out, and not handed out when the stamp does not land: a Mind
that ignores a timed one is not asked again on the clock for 20 minutes, and no call can repeat it.
`--peek` names it and
stamps nothing. The step is optional and never stops the loop: a state file that is missing,
unreadable or odd reads as nothing asked yet, another run's file keeps its `offered_at`, `reaction_at`
and `reaction_seen` and nothing else
(so a rewrite of `agent-state` in the middle of a run neither restarts the 20 minutes nor hides what the
Mind did before it), and any other failure is named on stderr
and skips this one. It is handed out only while the daemon answers (below), because the line is kept
through it: while it does not, the call goes on to the goals and the row is not spent. Nothing worth
keeping is an answer: the Mind runs next again.

**A goal is offered only while the daemon answers.** Before a `goal` row the call runs
`mind-api-start.sh` (at most 15 s), the script every wrapper runs on its first refusal: it exits 0
at once when the daemon is up and its write path is not wedged, and starts the daemon when it is
down. If the daemon still does not answer, the row is `error`, after the pause, and the cause is
named. The picker reads the queue files directly while every record write (the `body_aspire` of
`sent`, the evidence note and the close of `done`, and the 30-minute backoff of `failed`) goes
through the daemon, so with it down a goal would be handed out
again at once and its act would repeat on every call. Two limits remain, and section 4 gives the
Mind what it needs for each: a daemon that answers but rejects a write, and an act whose record is
unconfirmed, which the loop may offer again once the goal reads as due.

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
`remind_days` x 24, else 24 h; never, once it has run, when the interval is too large for a date to
hold, as 7e7 h, 1e9 h and infinity are: the selector's `hours < interval` holds such a goal for good
too, and it never reads as due now); a recurring goal that never ran, and a one-shot goal, since
`created_at`. Never before a `deferred_until` still ahead. Once none is ahead, a `defer_reason`
holds as `goal-selector.py` holds it: one opening `human_blocked:` or `member_paused:` is never
picked; any other holds until `defer_reason_set_at` + 120 h (`aspirations.yaml`
`multi_agent.defer_reason_timeout_hours`; the selector reads no per-goal timeout, and neither
does the picker), a `precondition_unmet:` hold in words only until its own end when that is sooner
(`gates/net_backoff.py` `words_wait_ends_at`), and not at all with no set time or one still ahead (the selector's
`hours_since` reads neither). A past `deferred_until` never clears a `defer_reason` (g-115-3150).
Another agent's claim on a pending goal of the world queue holds it until the claim lapses 4 h
after `claimed_at` (`multi_agent.claim_timeout_hours`; at most twice a recurring goal's
interval), as the selector lets a claim lapse there; the goal is then due since the lapse, as a
past `deferred_until` makes it due since that time. A `claimed_at` that is absent, unreadable or
still ahead holds nothing. An aspire the Mind sent for the goal (`body_aspire` = {phrase, sent_at},
which `record sent` writes, section 4) holds it until `sent_at` + 30 minutes while the body log's
proof is awaited, as long as nothing has closed the goal since: a one-shot goal still pending or
in progress, a recurring goal whose `lastAchievedAt` is absent or before `sent_at`. The goal is then
due again, and its `goal` row carries `sent`. While such an aspire waits (its 30 minutes not over,
and no `deferred_until` at or after their end, which a `failed` record sets), every other goal is due
no earlier than the end of that wait, the latest end when several wait: the engine keeps one Mind
aspire, a newer one replaces it, and the body log writes no entry for the one replaced (section 4).
The one exception is an urgent survival goal, such as a threat or the body going down: a goal whose
`tags` hold `survival` (a list, or one tag as text; case and spaces aside) and whose `priority` is
`HIGH`, as the vessel's birth seed plants a goal of kind survival. It goes through, and may replace
the aspire that waits. A goal that names a `skill` is held like the rest: the seeded check-up's skill
can aspire, so it waits its turn (the owner's three calls, 2026-12-14). The Mind can still look for
the proof itself: a `wait` row in that time carries `sent`. Only a send on a goal the picker
would offer (an id, status pending or in progress) holds the others, and one whose `sent_at` is more
than 60 s (`PROOF_SKEW_S`) ahead of now holds none of them. A `body_aspire` that is not an
object, has no phrase, or a `sent_at` that does not read as a time holds nothing, and neither does
one that carries `lapsed_at`, which a lapse writes, or `outcome`, which a record writes for a goal it does not close
(section 4): that send is answered. A `done --body-entry`
that cites the body's real entry for that phrase still reads it, because the lapse was the Mind's omission and
not the body's act: the entry proves the send, the goal closes on it and the `deferred_until` the lapse wrote
is cleared (`_lapsed_send`). A timestamp with a numeric offset (`+01:00`) is converted to the
process's zone; a trailing `Z` is dropped and the time read as written, the same instant under the
posture below. One that does not parse, or is out of range, reads as absent. The clock is the process's wall clock, naive UTC by
the framework's posture (`architecture-reference.md`, "Timestamp Posture"), the clock the fleet's
selector and the goal writers use. The wrappers pin it: both export `TZ=UTC` ("The call's
environment", below).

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
min(next due, 500 s), then decides again. Three settings say what may break it:

| Setting | Effect | Why |
|---|---|---|
| `WAKE_DEBOUNCE_SECONDS=0` | no wake is coalesced into another | a coalesced wake is dropped, not delayed |
| `WAKE_BLOCKER_ONLY=1` | only a blocker-class signal (`perception-received`, `email-received`, `pq-resolved`, `blocker-cleared`) breaks the wait; a stop signal ends it at once. `board-activity` and `goal-claim-released`, which another agent's board post or claim release writes, are consumed and the wait goes on | a Mind directory shared with other agents spends no model turn on them |
| `SLEEP_STALE_BEFORE=<the second the call began>` | a wake file stamped at or after it breaks the wait, even one that landed before the sleep script started (python start, queue reads, bash start); a file stamped before it is consumed without waking | the script otherwise discards any file older than its own start |

Two files at the workspace root break the wait whatever the settings, for as long as they exist: a member's line
(`.say`) and the vessel's queue of urgent events (`.observation-urgent`, `wake_source` `observation-urgent`). The
harness deletes each when it hands it over, so one that is still there is undelivered, and the script never consumes
either. The queue ends the wait at the script's second look, a second after the first, and only while it can be read
(rationale: "Why the urgent queue is looked at twice"). `.observation` alone does not end the wait.

`character-next.sh` stamps that second first (`CHARACTER_CALL_START`). A file stamped before the
call is taken to have been delivered with the previous tool result. Both clocks count whole
seconds, so a file stamped in the call's first second counts as live: at worst one `woke` with
nothing new. A direct run of `character-loop.py` has no wrapper, so the wait's own start stands in.
A `CHARACTER_CALL_START` that is not a number is an `error`. The wall clock bounds the wait too,
because the script counts one-second steps, which run long on a loaded box. One foreground call is
capped at 600 s on both harnesses, so the caller gives the call a 600000 ms Bash timeout (zakcode's
default is 120 s), and 500 s leaves it room for its reads and an error pause. Why each setting:
`core/config/rationale/character-loop.md`, "Why no debounce", "Why only the world wakes it" and
"Why a wake counts from the call's start".

**The call's environment.** `character-next.sh` and `character-record.sh` take nothing from the
harness. Each sources `_paths.sh` and then `_platform.sh` (guard-161@ayoai-mind: UTF-8 stdio, and no MSYS
rewriting of an argument that starts with `/`) and exports `TZ=UTC`, the framework's clock
posture. A Claude Code session pins the same values in `.claude/settings.json`; a loop run by
another harness does not, and without them a goal title holding an emoji, a zone other than UTC
and a note that starts with `/` each go wrong. Why, and what was measured:
`core/config/rationale/character-loop.md`, "Why the wrappers set their own environment".

**Reads are strict.** A missing queue file is an empty queue. An unreadable file, a line that is
not JSON, or a queue directory that is not resolved or does not exist is an `error`, never
"nothing due". A record of the wrong shape (an aspiration that is not an object, goals that are
not a list, a goal that is not an object) is skipped, and a time of the wrong type or out of range
reads as absent, so one bad record never stops the queue. Text UTF-8 cannot carry (a lone
surrogate, which a stored `\ud83d` escape decodes to) is printed as its escape, for the same reason:
inside the JSON line a reader decodes the escape back to the same value; in the `--first` text it
stays the six characters `\ud83d`. Records are split at newlines only, so
a raw line separator inside a value stays in its record. The queues are read from their local
files, so a storage backend other than local is an `error` (section 8, "Premises"); the vessel runs
`STORAGE_BACKEND=local`.

## 4. The record: `bash core/scripts/character-record.sh [--source world|agent] [--body-entry <logId>:<seq>] <goal-id> sent|done|failed "<one line>"`

| Outcome | Goal write | Then |
|---|---|---|
| `sent` | `aspirations-update-goal.sh --source <queue> <goal-id> body_aspire '{"phrase": "<line>", "sent_at": "<now>"}'`: the line is the goal phrase the aspire sent, and replaces the one sent before; the picker holds the goal 30 minutes (section 3). `sent_at` is the time the body had this aspire when its own files show it (`_kept_send`: the same words, taken by the world in this run, its wait open, recorded by no other goal), so an entry that came before the record still proves it. On the one loop, a line that the body keeps no aspire for is taken too, and `reflect` says so (`_not_kept`): which aspire it keeps, the record in those words, and what to do when the call ended in ERROR | one execution-diary line |
| `done --body-entry <logId>:<seq>` | the entry is read and checked (below); `aspirations-update-goal.sh ... outcome_note "<evidence>"`, then `aspirations-complete-by.sh <goal-id> <agent> --source <queue> --key-finding "<line>"` with `X-Mind-Body-Role: character` | one execution-diary line |
| `done --body-entry`, for a goal that was closed or set aside after the send with no entry (`_overtaken_send`: the fleet's close asks for none, and a lapsed one-shot goal is `expired`) | the entry is read and checked the same way; `aspirations-update-goal.sh ... body_aspire` again with `"outcome": "done <logId>:<seq>"` added. The goal stays as it is. The same entry cited again: exit 0, `"wrote": "nothing: ..."`, no diary line | one execution-diary line |
| any record of an upkeep goal: the framework's own goals that a Mind with a body keeps (`upkeep_goals`). The one loop is offered them and closes them itself | the goal stays as it is, and `body_aspire` alone is written. `sent` is taken only for an aspire that the body's own mark shows the world took in this run and that no other goal records (`taken_send` and `aspire_records` in `body_manners.py`), else exit 3; it is written with the words and the time of that mark, which the answer names when other words were typed. A second record of the same aspire writes nothing; with other words it is exit 3, because an aspire that the body's tool refused leaves the mark of the one before it. What became of it goes on the send: `"outcome": "done <logId>:<seq>"` with its entry, `"outcome": "failed <time>"`, or `lapsed_at` for a plain `done` after the wait. With no aspire waiting: exit 3. A Mind that runs this profile's loop is offered no such goal, and the picker would not see that wait: there every record of one, and of a goal filed among them, is exit 3 | one execution-diary line |
| `done` | `aspirations-complete-by.sh` as above: a recurring goal advances `lastAchievedAt` and its counts; a one-shot goal closes. Refused while an aspire sent for the goal waits for its proof; once that wait is over, a lapse (below) | one execution-diary line |
| `done`, a lapse | no close. A one-shot goal: `aspirations-update-goal.sh --source <queue> <goal-id> status expired`. A recurring goal: `body_aspire` again with `"lapsed_at": "<now>"` added, then `deferred_until <now + its interval>` (past every date when no date holds the sum); `lastAchievedAt` and its counts are not written | one execution-diary line, `character-record: lapsed, no proof for the aspire sent <sent_at> (...)` |
| `failed` | `aspirations-update-goal.sh --source <queue> <goal-id> deferred_until <now + 30 min>` | one execution-diary line |

`--source` is the queue character-next.sh printed with the goal. Without it the id must name a
goal in one queue only: an id found in both queues is refused, never guessed. (An id that an upkeep goal shares with a goal
of the character's own is the own goal's: the loop closes the upkeep itself.) `--body-entry` goes
with `done` only (a usage error with `sent` or `failed`). The flags may stand anywhere in a record or a `--learn`,
also after the text or as `--flag=value`, and a note typed without quotes is read whole (`_in_order`, g-391-373). A flag a
record does not know is a usage error, and so are a record and a `--learn` in one command.
No other goal field changes. What the Mind keeps beyond its goals is one line at a time ("The kept
line", below) and the lessons it keeps for good ("Consolidating", below).

**The recall step.** A `goal` row and a `woke` row each carry a `recall` field: up to 3 lines of what
the Mind learned or holds that fit the moment. For a `goal` row they are its kept lines (`--learn`), the
lessons kept for good in its knowledge tree (the children of `lived-lessons`, named by `node`) and what the
rest of its world holds ("The wider recall", below; g-391-125), scored by token overlap with the goal's title
and id (stop words and one-character tokens ignored), best first, ties newest first; a line both kept and in
the tree shows once. For a `woke` row they are scored the same way against what was delivered, not the newest ("What a wake recalls against", below; g-391-123). The
`recall` field is absent when nothing fits or nothing is kept. A bank or tree that cannot be read is
named on stderr and the row prints without what it would have added: recall never stops the loop.
The scoring is plain code: no model call, no daemon call.

**The wider recall.** Besides its kept lines and its lessons, the recall reads what the rest of the Mind's world holds
(g-391-125; rationale: "Why the recall reads the Mind's whole knowledge"): the nodes of its knowledge tree that are not
lessons, its guardrails and its conventions. A game-character Mind's world has all three stores from its birth (a tree, one
planted guardrail and the two hook-slot conventions; the rationale gives the census) and they grow as it learns, so none is
left out. They compete in the one pool of the recall step, under its one scorer and its one cap: the best 3 entries show
whatever their kind, so a guardrail that fits better than a kept line takes the line's place, a kind with no fit takes no
place, and a text two sources hold shows once, as the kept line when it is one. An entry has the keys a kept line's always
had (`at`, `line`, `world`, `score`) plus one that names its source and carries its id: `node` (a tree node: its key),
`guardrail` (a guardrail: its id) or `convention` (a conventions file: its name). `world` is `null` for all three, as it is
for a lesson only the tree holds. Each is read as one line of at most 200 characters (`LEARN_MAX_CHARS`), spaces collapsed,
and is scored on that line, so a word the row does not show cannot win it a place:

| Source | Read from | `line` | `at` | Not read |
|---|---|---|---|---|
| tree node (`node`) | the tree nodes the lessons are read from | the node's `summary` | its `last_updated` | the lessons and `lived-lessons` itself; a node whose `depth` is under `TREE_MIN_DEPTH` (2), the routing nodes that only say what a branch is for; a node with no `summary`. A node with no `depth` is read |
| guardrail (`guardrail`) | `guardrails.jsonl` in the Mind's world, its newest `STORE_TAIL_BYTES` (1 MiB), as the reasoning bank is read | the `rule` | `created` | one with `status: retired`, with no `id` or with no text `rule` |
| convention (`convention`) | the first `WIDER_MAX_FILES` (200) `.md` files by name in the Mind's `conventions/`, each for its first `CONVENTION_HEAD_BYTES` (2048) bytes only | `<first heading>: <the first paragraph of prose under it>`, a hard-wrapped paragraph read whole, front matter left out | the file's last change, as a date | a name that is not a `.md` file, a file that cannot be read, a file with neither a heading nor prose |

The reads are bounded, so what they find is a lower bound: an empty answer is no proof that the Mind's world holds nothing
that fits (a convention is read at its start only, and a guardrail older than the newest 1 MiB of its file and the 201st
conventions file are not seen), and a fit is a shared word, never a shared meaning. Each store is read on its own: one that
cannot be read is named on stderr (`character-loop: the guardrails could not be read (<exception name>: <message>)`, and the
same for `the conventions`, `the nodes` and `the tree`) and costs the row only what that store would have added. With
`recall_push: off` a row reads none of these stores and carries no `recall` ("The recall switch", below); the Mind's own
recall verb ("The Mind's own recall", below) reads them whatever the switch says. The fixed words of a wake row's note,
`no kept line fits what was delivered`, are unchanged and now say that no entry of any source fits.

What the push surfaces from these stores is classed with the rest of the field: the pre-registration classifies the channel
and not the kind of entry, so the goal and wake `recall` field is SHOWN, and what the Mind finds there with its own words is
the SELF-RECALLED rung (tree nodes `one-body-continuity-proof-use-prereg-v4` and `-v5`, section B). The decision-point row
names each entry the field carried by its id ("The decision-point row", below).

**What a wake recalls against.** The call that waits cannot see what woke the Mind, but the vessel stages the perception
frame it will hand the Mind with that call's result at the workspace root, and the loop reads it (g-391-123): `.observation`
(the latest change, farewell or heartbeat frame) and `.observation-urgent` (queued urgent events), each a JSON envelope with
`envelopeVersion` 1, as the vessel's observation inbox writes them (`observation_inbox.py`; the slot names and the version are
`DELIVERED_SLOTS` and `DELIVERED_ENVELOPE_VERSION` in the script, the one place this loop names the vessel's files). It only
PEEKS: it never consumes, rewrites or deletes a slot, so the Mind is still handed the frame whole. The words scored are the
string VALUES under the envelope's `observation` (at most 500 of them, at most 8 levels down) and its `kind`, with digit-only
tokens dropped (a count, a position and a time say nothing of what a line is about); the tokens are the goal row's (stop words
and one-character tokens ignored) and the score is the same count of shared tokens. Keys are the vessel's own vocabulary and
are not read, so a unit or a person named only by a key is missed; the count is raw, so a long line has more chances to share
a word than a short one, the bias a goal row has too (rb-1249@ayoai-mind), kept so the two rows agree. Three results, and none of them
falls back to the newest lines:

| What the call found | The row | The decision-point row's `note` |
|---|---|---|
| a kept line, a lesson or any entry of the wider recall shares a word with the frame | `recall` with up to 3 entries, best fit first, ties newest first | none |
| a frame was read and nothing fits | no `recall` field | `no kept line fits what was delivered` |
| no frame could be read: none is staged, or every staged slot is unreadable | no `recall` field | `no delivered frame could be read` |

A slot that is not there is no fault: another signal woke the Mind, or the harness has already taken the frame. A slot that
is there and cannot be read (over 256 KiB, where the vessel's own intake floor is 16384 characters; not UTF-8, not JSON or nested too deep, not an object, or an `envelopeVersion`
other than 1) is named on stderr by a phrase of the loop's own, never by an exception's message, which can quote the file
(`character-loop: the delivered frame .observation was not read: it could not be read (JSONDecodeError)`); one unreadable slot
costs the readable one nothing. With `recall_push: off` the frame is not read at all.

What was read leaves the loop as a score and nowhere else (`.claude/rules/perception-reaction.md` rules 5 and 7): no word of
it is in the row, a note, the diary, stderr or a kept line. A whispered line is read like any other, so its words may pick the
Mind's own earlier line and are never in what is printed or written; a test stages a whisper with a sentinel word and searches
the row, the diary, stderr and every file under the Mind's tree for it. The rationale gives the reasons ("Why a wake recalls
what fits what was delivered").

**The recall switch.** The profile's `recall_push` key turns the push off for a run, so a proof's subject arm can
have decision points at which the Mind is shown no lesson (g-391-122). With `recall_push: off` a `goal` row and a
`woke` row print with no `recall` field, which is the row of a goal that fits nothing, so the Mind cannot tell an
off switch from an empty recall; the first context (section 5) and the compaction banner (section 6) leave out their
kept lines too. Absent, or `on`, is
the step above. YAML reads an unquoted `off` or `on` as a boolean, and both forms are read alike: `off`, `false`
and `no` turn the push off, `on`, `true` and `yes` leave it on, in any case, quoted or not. Any other value, and a
profile that cannot be read, leave it on and say so on stderr (`recall_push 'of' is not on or off, so the recall
stays on`): a typo never turns the push off by accident and never passes unseen. The key is read at every call, so
a change shows in the next row.

The first decision of a run writes the key's value to the execution diary, once per run, and again only if the
value changes mid-run: `character-loop: recall_push {"push_on": false}`, with a `"note"` in the body when the value
was not understood or the profile could not be read. An absent key writes `{"push_on": true}`, so each arm of a
proof leaves its own evidence. `push_on` is the name the decision-point rows below carry too; the line is not read
as the Mind doing something (it never opens the `learn` row); `peek` writes none. The run's state file records the
value last written (`"recall_push"`), only once the line landed.

Two channels that show the Mind its lessons are NOT switched, on purpose: the `consolidate` row, which offers the
lines the Mind kept so it can keep them for good (a Mind cannot judge a line it is not shown, and switching it off
would switch off the learning the proof measures), and the `reflect` ask, a fixed text that takes the outcome and
the body-log entry and never a line from the store. A proof that counts SHOWN points classifies the `consolidate`
row as SHOWN, at an idle turn, never at a goal pick or a wake.

**The decision-point row.** Each `goal` row and each `woke` row handed out leaves one line in the execution diary,
written by this loop before the row is printed and never by the Mind (g-391-124): `character-loop recall: ` and one
JSON object, so a run reads as a measurement of what the recall step did at each decision point (rationale: "Why every
goal and wake row leaves a diary row"). Every other diary line, the Mind's own and this loop's (the switch line, errors,
kept lines), opens differently, which is how a reader tells them apart; the row is not read as the Mind doing
something (it never opens the `learn` row). `peek` writes no row and counts no turn.

| Field | Value |
|---|---|
| `v` | the row's version, `1` |
| `kind` | `goal` or `wake` |
| `turn` | the decision turn of this row's delivery (below) |
| `goal_id` | the goal's id; `null` on a wake |
| `push_on` | whether the push was on at this row, as the switch line records it |
| `pushed` | the ids of the entries the row's `recall` field carried, in its order; `[]` when it carried none: a kept line's or a lesson's reasoning-bank id (a lesson only the tree holds is named by its node key without `lesson-`) and, from the wider recall ("The wider recall", above), a guardrail's id, a tree node's key and a convention's file name. A reader that asks whether a lesson was shown looks its id up here; one that only counts the non-empty lists also counts a row that carried wider entries alone, and tells it apart by intersecting `pushed` with `store_has` |
| `called` | what the Mind looked up for itself since the last row: a list of `{query, hit_ids, turn, ...}`, one per call to the Mind's own recall verb ("The Mind's own recall", below), `[]` when it made none, or the string `unknown` when the calls it made could not be read (the `note` says so). A call carries what it cost as the numbers `tokens_in`, `tokens_out` and `latency_ms`, each left out when it was not measured (the reader averages over the calls that have one, and a call without it is not a zero); the first two are estimates. The loop lists the calls made through that verb and no others: a lookup made another way is not seen. A row is written before the Mind acts on it, so a call is read at the `turn` it carries, as the use reader reads it, and not at the row that lists it; `unknown` is never a measured zero |
| `calls_lost` | whether the calls this row should list could not be read (`g-391-192`): `true` exactly when `called` is the string `unknown`, `false` on every other row, so a reader names a lost call by the field alone and needs no note-text rule. The `note` still carries the fixed words that say *why*; the field says it is lost. A row written before the field existed carries none, and a reader falls back to the `note`'s text for those |
| `store_has` | the ids of the lessons the store holds at this row: every kept line (the reasoning-bank rows tagged `kept-line`, not retired, this agent's) and every lesson kept for good in the tree, read whether or not the push is on, so a storage check reads the store that was there; the wider recall's entries are not listed, so a row stays small whatever the world holds |
| `bytes_added` | the bytes the `recall` field added to the printed row: its line with the field, less its line without, in UTF-8; `0` when the row carries none |
| `last_compaction_turn` | the turn of the Mind's last compaction in this run; `null` when none was seen |
| `consolidate_turn` | the turn of the last `consolidate` row of this run; `null` when none was handed out |
| `run` | when the run began (`agent-state`'s time, as `character-learn.json` keys it), so a reader groups rows by run exactly |
| `note` | only when something was not understood or not read: the switch's value, or the store (the text stderr carries), or, on a `wake` row whose `recall` shows nothing, the fixed words that say why ("What a wake recalls against"), or the words `the recall calls could not be read` when `called` is `unknown`; more than one is joined with `; ` |

The decision turn rises by 1 at each `goal`, `woke`, `consolidate` and `learn` row, at each first context and at each
compaction; an `aspire`, `wait`, `stop`, `idle` or `error` row takes none. A row's `turn` is its own delivery's, the counter after
its own step. The counter lives in `agents/<id>/session/character-turn.json` (`run`, `turn`, `compactions`,
`last_compaction_turn`, `consolidate_turn`); a file from another run reads as a counter at zero. A compaction is a row of
`agents/<id>/session/compaction-placement.jsonl`, which the PreCompact hook appends to, one row per compaction; each one
since the last count takes a turn ahead of the row that follows, and the last of them is `last_compaction_turn`. That log
is the only compaction signal this loop has: a harness that fires no PreCompact leaves `last_compaction_turn` `null`, and
a compaction of another session of the same agent during the run counts too.

A row that cannot be written never stops the loop. The turn is counted first, so a lost line leaves a gap in the log and
not a shifted counter, and the failure is said on stderr (`the decision-point diary row was not written`, or `the
decision turn could not be counted` when the counter itself failed, which writes no row). A goal with no id writes no
row. The rows are read by `world/scripts/recall-row-reader.py` (g-391-124), which parses every line with
`world/scripts/use_diary_row.py`, the one parser the proof's use reader shares (g-391-120). A line that opens with the
prefix and cannot be parsed is an error there, never skipped, so this loop writes only rows that parser accepts (a test
runs it over the rows written). A change of shape moves the parser and both readers together.

**The Mind's own recall.** `bash core/scripts/character-recall.sh <words>` is a lookup the Mind starts itself, in its own
words (g-391-119; rationale: "Why the Mind looks up its own lessons"). The skill names it as something the Mind can do, in
one line with no lesson in it, and asks nothing of it: no call is required and none is a gate. It searches what a row's
`recall` searches ("The recall step" and "The wider recall", above), which is the kept lines, the lessons kept for good and what the rest of the Mind's world holds, scored the same way against the
words given: best fit first, ties newest first, at most 3 entries. It answers whether or not `recall_push` is on, because the
switch decides what a row carries and not what the Mind may ask for. It reads no delivered frame and no body note, so no
perception's words are searched with; the words are the Mind's own, kept as given (spaces collapsed, at most 200 characters).

It prints one JSON line, `{"recall": [<entries>]}`, the entries as a row's `recall` carries them (`at`, `line`, `world`,
`score`, and the key that names where an entry came from when it is not a kept line: `node`, `guardrail` or `convention`), an empty list when nothing fits, and exits 0. When it could not look it
exits 3 with `{"recall": false, "state": "not-looked-up", "detail": "<why>"}`: no agent is bound, the words are blank, the
storage backend is not the local one (section 8), or a store could not be read. Nothing is kept of a call that was not looked
up. No words at all is a usage error (2), and a crash is 1, as for the other wrappers.

Each answered call is kept in `agents/<id>/session/character-recall.json`: `{"run": <when the run began, as
character-turn.json keys it>, "calls": [{"query", "hit_ids", "turn", "tokens_in", "tokens_out", "latency_ms"}]}`.
`hit_ids` are the ids of the entries it answered with, in order (a lesson only the tree holds is named by its node key without
`lesson-`, a guardrail by its id, other tree knowledge by its node key and a convention by its file name, as `pushed` names them). `turn` is the decision counter as it stands: the verb never takes a turn of its own, since
only a delivery does, so a call is read at the turn of the step the Mind made it in. A compaction the hook has logged and no
row has counted yet is counted in it, as the next row will count it, so a call made after a compaction carries the turn that
compaction took (g-391-189). `tokens_in` and `tokens_out` are
estimates, the characters of the words and of the printed answer divided by 4 and rounded up, because this loop has no model
usage to read; they count what the call carried and leave out the command line and the tool's framing. `latency_ms` is the
lookup's own time in whole milliseconds, taken before the call is written down.

The next `goal` or `woke` row lists the calls kept since the last one as its `called`, and the calls leave the file only once
that row's diary line has landed, so a row that was not written leaves its calls for the next. `peek` lists, writes and
removes nothing. A file of another run reads as no calls, as the counter's does. A file that cannot be read as calls (not
JSON, not an object, a call with a field of the wrong type) makes the row say `unknown` with the note `the recall calls could
not be read`, and the file starts over empty after that row, so a damaged file costs one row. A call made while the earlier
ones are unreadable is not written over them: stderr says it was not kept, and the next row says `unknown`. A call that cannot
be kept never stops the lookup: it still answers, and stderr says why it was not kept. Every read and write of the file takes one
lock (`character-recall.json.lock` beside it), and a write replaces the file whole, so calls made at the same moment are all
kept and a reader never meets half a file. A lookup made any other way is not seen in `called`.

**Reflecting on a measured outcome.** A record of a proven `done`, or of a `failed`, carries
`reflect`: the ask to compare the outcome with what was expected and to keep what it taught with
`--learn --body-entry`. The command names the entry: the one a `done` cited, and for a `failed` the one the
body log has about that aspire (`<logId>:<seq>` when it has none, or cannot be read). A `done` no body entry backs
asks nothing: nothing was measured. A `sent` asks a character on the one loop for one thing, and only if the world's answer to
that aspire said `"placeable": false`: record the goal `failed` and aspire at another key (`_sent_ask`). It is a request in the
output, never a gate.

**Consolidating.** When nothing is due, once a run, the `consolidate` row offers the kept lines whose
record carries the body-log entry that measured them (its `body_entry` field) and were never offered
before (`agents/<id>/session/character-consolidate.json` records what was). The Mind keeps for good the
ones it would still want weeks from now: `bash core/scripts/character-record.sh --promote <rb-id>
[<rb-id> ...]` writes each as one node, `lesson-<rb-id>`, under `lived-lessons` (added under
`execution` the first time) with `tree-add-child-node.sh`, and names each node's file. Only a line
whose record carries its entry can be kept for good. The text of a line is never asked: a line kept with
`--not-an-act` is never offered, whatever it ends with, and neither is a line kept before the field
existed (g-391-98). What is not chosen stays in the reasoning bank and is not offered again. A line the
Mind chose whose promote did not land (the tree could not be read, or its write did not report success)
is taken back off that record and offered again on a later run, and `detail` names it. The step
costs at most one model step a run and the promote call.

The record reads the output of every write as UTF-8: a byte that is no text is replaced, never an
error, since the write has already landed. A note that starts with `/` reaches the write unchanged.

**What it tells the Mind.** One JSON line, and an exit code that is the same fact (1 stays a crash
and 2 a usage error, so each of these is told from a malfunction):

| Exit | `state` | Meaning |
|---|---|---|
| 0 | none | recorded: `{"recorded": "sent", "done", "failed" or "lapsed", "goal_id", "source", "wrote", "diary": true}`, and `"proof": "<logId>:<seq>"` on a proven `done`; `"reflect"` on a `sent`, a proven `done` or a `failed` |
| 3 | `not-sent` | nothing was sent, so the goal is not written: no agent is bound, the queues could not be read, the id is in no queue or in both, a `sent` names no phrase, a plain `done` names a one-shot goal no longer pending or in progress (one a lapse expired: complete-by would mark it completed), a record of an upkeep goal has no aspire to go on, or the write script could not start |
| 4 | `diary-missing` | the goal write landed and its diary line did not (`recorded` still names the outcome) |
| 5 | `unknown` | a write was sent and did not report success, by a non-zero exit or by not ending within 75 s: the goal may or may not be written; a write that landed before it is named |
| 6 | `no-proof` | a `done` the body log does not back, and nothing was sent: the cited entry is not the body's done for the aspire sent or cannot be read, or no entry is cited while that aspire's wait is open. `detail` says which, and names the record that finds the proof when the cited entry proves the aspire the body keeps and no goal records that one (`_proves_kept`). On the one loop that record leaves the goal open where the aspire's words fit another open goal's title better, or several alike, and names them; it never prints the command of a goal the Mind did not name (`_of_another_goal`) |

Exit 5 never claims "not written". The wrapper that sends the write reports a request that got no
reply as a failure (`rt_call`: "WRITE OUTCOME UNKNOWN"), and the daemon can answer an error for a
write it already made (`complete_not_persisted`), so a failure does not show that nothing landed. A
resent `done` on a recurring goal advances `lastAchievedAt` and `achievedCount` twice, which the
daemon's own comment calls harmful (g-115-8502). So after any non-zero exit the Mind does not
repeat the act and does not run the record again: it runs character-next.sh, which reads the goal
as the store now holds it. The skill says so in one paragraph. Exit 6 is the one exception: nothing
was sent, so a `done` may be recorded again once its cause is gone (the entry is in the log, or the
wait has ended, when it lapses), or the goal recorded `failed`.

**The body's proof.** An aspire is the Mind's request, and the world accepting it says nothing about
whether the body achieved it. So the Mind records an aspire `sent`, never `done`, and the goal waits
for the body log's goal entry (body-log/v0, the log the vessel's own skill teaches the Mind to read). `done --body-entry <logId>:<seq>`
reads that one entry as the Mind would, from the workspace root:
`bash ../bin/body.sh log --since <seq - 1> --log-id <logId> --max 1` (at most 45 s), and refuses
(`no-proof`) unless all of these hold:

- the goal has a send that no entry has proven yet, whether or not the goal was closed since, and `../bin/body.sh` is
  there (this Mind is on a vessel);
- the answer opens with the body-log/v0 header, counts its entries and ends with its cursor line,
  whose `logId` is the one cited and whose `reset` is `false` (a new body is a new log);
- the entry it prints is seq `<seq>` (an entry the log no longer keeps is named so);
- the entry is `kind` goal, `outcome` done (failed or stuck: record `failed`), `origin` mind;
- its `title` is the phrase sent, both read through NFKC, case-folded, with punctuation as spaces and
  whitespace collapsed (a capital, a full stop or a typographic apostrophe does not turn a true proof into no
  proof); or, when the entry is `truncated` and its title ends in an ellipsis (the vessel cuts a title past 64 characters to 63), a start of the phrase at
  least 8 characters long;
- its `t` reads as a time no earlier than 60 s before `sent_at` (two machines' clocks); an older
  entry is an earlier aspire's.

The engine keeps one outstanding Mind aspire and writes no entry for an aspire superseded by the
next one or one whose time runs out, so a goal whose proof never comes stays unproven, and after its
30 minutes is due again with `sent` on its row. While an aspire waits, the picker offers no goal
but an urgent survival goal (section 3); only an urgent answer, or that goal, can still supersede
it. A restart inside the wait keeps the hold (section 5). A plain `done` is refused while those 30 minutes run. After them it is a lapse, not a close:
the goal is recorded not done (a one-shot goal expires; a recurring goal skips this cycle and is due
again one interval later, with `lastAchievedAt` and its counts as they were). A body-log entry that
comes after a recurring goal's lapse proves nothing: that send is answered, and the next cycle sends
again. A plain `done` on a goal with no aspire sent still closes on the Mind's word, with no proof.
A one-shot goal that carries `protect_class` cannot lapse: update-goal's protected-close gate refuses
`expired` from a write with no caller session, this one included, so the record answers exit 5 and
the goal stays as it was until its `protect_class` is cleared (a recurring lapse writes no status and
is not refused).
Why: `core/config/rationale/character-loop.md`, "Why a lapse is not a close".

**A goal keeps its phrase.** The goal's `body_aspire` keeps the phrase of its last send until the next `sent`
replaces it: a proven `done`, a `failed`, a lapse (which adds `lapsed_at`) and the park (which writes no goal) all
leave it, and so does a body's death and a new body. The `goal` row carries it as `aspire_phrase`, and the first
context lists it as `aspire as "<phrase>"`, whenever one is there, proven, lapsed or sent by an earlier body. The Mind
sends that phrase as written for that goal's next aspire; a goal with none, or one the Mind aims somewhere new (a new
target or end state), takes whatever phrase the Mind chooses, and its `sent` keeps the new one. The engine files every
Mind aspire under one key (`mind-aspire`) and tells Mind goals apart only by this phrase, which its goal entries carry
as `title`, so a goal reworded in the next body reads in the body log as another goal. The record does not compare a
new phrase with the old: it runs after the aspire went out, and must keep what was sent, or the proof could not match.
Why: `core/config/rationale/character-loop.md`, "Why a goal keeps its phrase".

**The evidence note.** A proven `done` writes the goal's `outcome_note` before it closes the goal,
so the report-only check the daemon runs on every close (`gates/closure_would_block.py`, called
from `complete_by`, which has no blocking closure gate) grades it.
When the goal declares exactly one verification outcome it is one row:
`OUTCOME 1: MET - the body log's goal entry <logId>:<seq> reads outcome done, origin mind, for the
aspire "<phrase>" sent <sent_at>Z; the body logged it done at <t>. Source: \`bash ../bin/body.sh log
--since <seq - 1> --log-id <logId> --max 1\`.` The record runs that check on the row first and refuses
a row it would fail. With no outcome, or more than one, the same fact is written on one line opening
`Body-log proof: the goal entry `, because one entry proves one act and never several outcomes. The
record replaces only a note it wrote itself (one of those openings, or `No body-log proof: `): a
note another writer left is never touched, and `wrote` says so. A plain `done` on a goal that still
carries this loop's proof note from an earlier cycle replaces it with a `No body-log proof:` line,
so a stale proof is never graded again.

**Counting the closes.** The loop claims nothing, so its closes have no claim holder.
`aspirations-complete-by.sh` sends `X-Mind-Body-Role: character` when `BODY_ROLE=character` is set
(that literal only: a worker Body's `BODY_ROLE=worker` sends nothing), which the record sets on its close; the close counter (`closure-would-block-report.py`) counts those
closes apart, with how many had no evidence table and how many would block. A lapse is not a close,
so the counter never sees one: a lapse is counted from the execution diary (`character-record: lapsed`)
or from the goals themselves (status `expired` with a `body_aspire`; a `body_aspire` with `lapsed_at`).

**The kept line.** `bash core/scripts/character-record.sh --learn --body-entry <logId>:<seq> "<one line>"`
(or `--not-an-act` in place of the entry) names no goal. The rule (g-391-71, from g-391-65): An embodied character writes to its store only from a measurement of its own act: the vessel's body-log goal entry (outcome, verdict, cited as logId:seq) or the act's own reply. A frame is never the source. The character's encoding loop is the kept line, and a kept line about an act cites the entry that measured it.
A line about an act is kept only with the entry that measured it: the entry is read as `done` reads one
and must be a goal entry with origin `mind` (any outcome: done, failed, stuck or unmet is a measurement), and
its `<logId>:<seq>` is kept at the end of the line, inside the 200 characters (a line that with its citation is over 200 is refused with its length and the limit, exit 6, never cut),
and in the record's `body_entry` field, which is all `consolidate` and `--promote` read (never the text).
Neither flag, a malformed or unreadable citation, or an entry of another kind or origin is exit 6 (`no-proof`)
and nothing is written. A refused citation's detail names the newest three entries that would count, or says there is
none (g-391-372). `--not-an-act` is for a line about how the channel behaves, never about something done,
and the code cannot check which it is: it checks only that one of the two was said. The line
is put on one line and cut at 200 characters, then written twice, each write sent whatever became of
the other:

| Store | Write | What it is for |
|---|---|---|
| the Mind's reasoning bank | `reasoning-bank-add.sh`: the line as `title` and `content`, `type` success, `category` and tag `kept-line`, `applies_to` any, no source goal, `body_entry` for a line about an act, `environment` when the workspace can say, and `source` autonomous-research when the line is in the Mind's own words (no quotation mark, no named person's reported words, no whisper named: the reaction checks, run on every line), else `export_withheld` naming the check (g-374-17445) | `--first` shows it (section 5), a later visit can retrieve it, and the knowledge bundle publishes it as a lesson when it carries `source` |
| the Mind's journal | `journal-append.sh --goal kept-line --outcome-class deep --summary "<line>" --session <n>`: the day's page, its index, and the view file a host names | what the Mind did that day, and the one thing a host shows of it |

Then one execution-diary line. `environment` is the `environmentKey` of the newest
`../bodies/<unit>/binding.json`, the record the vessel writes beside the workspace when it binds a
body. `<n>` is one journal record per run: the number after the index's highest for the run's first
kept line, the same one after that. With an index that cannot be read it is left out, and
`journal-append.sh` adds to the newest record dated today.

The JSON line and the exit codes are the ones above, with no `goal_id` and no `source`: 0 is
`{"recorded": "learn", "wrote": "reasoning bank rb-N, journal", "diary": true}`; 3 (`not-sent`) is no
line, the command's own blank (`"<line>"`) in place of one, no agent bound, or neither write started;
4 (`diary-missing`) is a line kept with no diary line;
5 (`unknown`) is a write that did not report success, with `wrote` naming the half that landed; and
7 (`refused`), on `--learn` only, is a line the reasoning bank answered and did not take.
`journal-append.sh` exits 0 over an entry it skipped and over an index record that did not land, so
its output is read too.

The reasoning bank refuses a line 0.75 or more like ANY active record (`near_duplicate`) and names
that record, so the loop reads the record before it answers. The Mind's own kept line with the same
words and the same entry is not a failure: `wrote` reads
`reasoning bank (already kept as rb-N), journal`, with `without this reaction: a kept line is never
changed` inside the brackets when the call cites a reaction that record does not carry. Every other
record is exit 7: the line is not kept, no diary line is written, the journal half is still written,
and `detail` quotes the record and says what the loop could read of it (the Mind's own line in other
words, its own copy that cites no entry, a record that is not one of its kept lines, or one outside
the part of the bank the loop reads). The loop never sends a refused line past the bank's check: the
Mind keeps the lesson in other words or leaves it. When the bank cannot be read to tell which case
it is, the answer is 5.

After exit 3, or exit 5 with no reasoning bank in `wrote`, a `--learn` may be run once more for the
same line, and `detail` says so: the bank does not write a line it holds twice, so the second run
can only add what is missing there (the journal may show the line twice). With the bank half kept it
is not run again.

A kept line is the Mind's own act and what came of it. A perception's text, what someone said, a
whisper, a note recalled with `body.sh past` or `body.sh log`, and a player's or visitor's name never
are (`.claude/rules/perception-reaction.md` rules 5 and 7): the skill says so, and nothing in the code
can check it. What the code does check is the step after: a line is kept for good only on its
`body_entry` field (g-391-98).

**The note.** Where `bash_cmd` refuses an argument (Windows: a note it would corrupt on the way to
bash), the `done` write is sent without `--key-finding` and the note stays in the diary line;
`wrote` says so. The other arguments are ids, the agent's name and a timestamp, the `body_aspire`
value of `sent` (which holds its line) and the evidence note (which holds the phrase); if `bash_cmd`
refuses one of those, nothing is sent (`not-sent`), since every argument is checked before the first
write.

**Bounds.** Every script the loop runs ends: the daemon check in 15 s, the goal write in 75 s (its
own request window cut to 45 s through `RT_CURL_TIMEOUT`, plus 30 s of headroom, so the cap never
kills a request still inside its window), the diary line in 10 s. Each is run with temp files and
never a pipe, because a timeout over a pipe waits for an orphaned child to close it, which on
Windows is never. The body-log read gets 45 s (the verb bounds its own request at 30 s). The
budgets: `next` is 500 s of wait + 15 + 60 + 10 = 585 s inside its 600 s call (a goal or wake row also waits for its
decision-point row, 10 s: 500 + 15 + 10 = 525 s, inside that; while an aspire is owed the body's units list is read first,
10 s at most, and 595 s is still inside); `record` is
75 + 10 = 85 s for `sent`, `failed` and a `done` with no note to write, and 45 + 75 + 75 + 10 = 205 s
for a `done` that writes its evidence note first, so the skill gives every `record` call the same
600000 ms timeout as `next`. A kept line is 75 + 75 + 10 = 160 s. One that cites an entry reads it first, 45 s more.

## 5. The first context: `bash core/scripts/character-next.sh --first`

Iteration 1 reads it, sends exactly one aspire, records the goal that aspire served as `sent`
with the goal phrase it sent (section 4), and goes to the loop. Nothing else loads before the first aspire:
the goal list says what the world owes the Mind, and no listed goal's skill runs before that record — a
goal's skill runs only in the loop (g-115-16422: on cycle #338 a Mind ran its due-first goal's
read-your-body-log skill before its first aspire, and the skill's read-until-more-is-false loop never
ended on a busy body, so the GOALS leg went red).
**A restart inside a wait keeps the hold.** When an aspire still waits for its proof (section 3), the
first context asks for no new aspire: its opening line says one waits, and its NOW part names each waiting
aspire (goal, source, phrase, when sent, when its wait ends), says a new aspire would replace it, points
at the body log for its entry, and says not to aspire. When an urgent survival goal is due, it names that
goal instead, as the one goal to aspire for and record `sent`. When the body's record counts no aspire of
the Mind's in this run ("The aspire owed", section 3), it asks for the newest one that waits to be sent
once more, with nothing to record. The goal list reads the hold as the
picker does, so no held goal is listed as due.
The aspire step names its target, a key from the body's own units list and never a queue name (`world`
or `agent`), and prints the keys that list holds now with the command that sends one; the record step says
its `--source` is the goal's queue and belongs to that call alone
(g-391-47: a Mind typed `world` as the key and the body sent nothing). It prints, capped:

| Part | Source | Cap |
|---|---|---|
| Who you are | `agents/<id>/self.md`, body after the front matter | 1200 chars |
| Your goals | the picked goals (section 3), due first; id, priority, title, cadence, skill, source, and `aspire as "<phrase>"` for a goal that has one ("A goal keeps its phrase", section 4), then one line saying what that is when any listed goal has one | 10 lines, titles 100 chars, a cut one ends in dots; a phrase is never cut, since it is sent as written |
| What you kept | the newest lines this agent kept with `--learn` that are not retired, newest first, each with its date and the world it came from ("in this world" for the one the Mind is in); no part at all when there are none, when the reasoning bank cannot be read, or when `recall_push` is off (section 3) | 5 lines of 200 chars |
| Your body | the `description:` line of the file named by `body_skill:` in profile.yaml (a path relative to the workspace root) | one line |
| The keys | the body's own units list (`body.sh units`): each key with its unit's name, without the Mind's own character; no part when no key is to be chosen (no aspire asked for, or the waiting one sent once more as it was), or when the list was not read or names nothing with a key | 10 keys, names 40 chars |
| Urgent kinds | `urgent_kinds:` in profile.yaml, else the plan's defaults | one line |
| Recall | the owner's ceiling, `recall_ceiling_per_hour:` in profile.yaml (section 7); no part when it is not set | one line |
| The menu | where it arrives (a perception); nothing is read | one line |

A profile that does not parse as YAML is named in the context and the other parts still print. Any
other failure here (no agent bound, a `self.md` or body skill that cannot be read, a date YAML
refuses in `profile.yaml`) prints nothing of the context: it ends in the `error` row of section 3,
after its pause, and the skill goes to the loop.

## 6. The stop hook, the skill gate and the compaction restore

When `stop-hook.sh` refuses a turn end of a game-character Mind, its reason names
`Skill('character-loop')` instead of `Skill('aspirations')`. Every gate before that, and every
line appended after the opening sentence, is unchanged. The deadman wake-up keeps the sentinel:
the harness resolves it to the skill the last refusal named.

On its three stopped ALLOW exits (`no-runner`, `not-running`, `stop-loop`) the hook prints one
`{"wakeup": {"cancel": true}}` when the selector reads `game-character`, and nothing for a fleet
Mind, as before. Without it the sentinel armed by the last refusal stays held on a served harness
and fires after the stop. The other ALLOW exits (a pending background agent, a registered wait)
mean the Mind is still running, so none of them cancels. A harness that does not honour the key
(Claude Code) ignores it. The `idle` row (section 3) is the second layer: it refuses the entry when a
wake-up fires anyway. The fleet loop's own cancel is graceful-stop D7.05, which this change leaves as
it is (g-374-2391).

`context-reads-skill-gate.sh` exempts `character-loop` from its "already in context" refusal,
as it exempts `aspirations` and `worker-loop`, so that re-delivery is never refused.

After a compaction, `postcompact-restore.sh` reads the selector; for `game-character` the
restore prints three lines that name `Skill('character-loop')` and `character-next.sh` in place
of the fleet's banner (no deadman re-arm, no in-flight goal anchor). Above the last of them stand the
newest lines the Mind kept, read and worded as its first context has them (section 5) and under the
same `recall_push`: `character-next.sh` prints a first context once a run, so nothing else hands them
back after a compaction. A bank or a loop that cannot be read leaves the three lines alone.

**The wake-skip sentence.** The skill body opens at Iteration 1, headed "once, right after
`/start`", and the harness delivers that body again at a refused turn end and at a fired wake-up,
not only at `/start`. A fired wake-up delivers it framed by the harness's wake note, which says to
re-arm a wake-up and carry on from where the plan stands, and names no resume point. A stop-hook
refusal names one (the `character-next.sh` call in its reason), and the body arrives with it all
the same. Nothing in the body told a wake from a `/start`, and `character-next.sh --first` only
prints the first context: it writes nothing a later call could read as "Iteration 1 ran". A wake
whose context no longer shows that Iteration 1 ran, as after a compaction, could therefore run it
again, and a repeat costs the model's part: one more aspire in the world and one more record. A
wake-up is the way back in on a served run (rb-11349@ayoai-mind), so this is not a rare path. The fix
is the re-entry point, not progress tracking (rb-1768@ayoai-mind): one sentence under the Iteration 1
heading tells a Mind that arrives from a wake-up or a stop-hook refusal, rather than from `/start`,
to skip Iteration 1 and run The loop. `test_the_skill_tells_a_wake_arrival_to_skip_iteration_1` pins
it (g-374-2393, from g-374-2371).

Known gap: the loop-exhaustion fence in the same hook counts refused turn ends while the
execution diary stands still (pause at 4, stop at 10, once still for 900 s). This profile writes
the diary only when it records a goal, reacts to a perception or reports an error, so a quiet
Mind whose model keeps ending turns on text reaches the fence while it is only waiting. The
fleet loop has the same gap with a queue of time-gated goals: g-115-9350 owns both.

## 7. Profile keys the profile reads

| Key | Read by | Written by |
|---|---|---|
| `loop_profile` | loop-profile-get.sh (/start, stop-hook.sh, postcompact-restore.sh) | the vessel, at birth and on every later boot (section 1, "The switch") |
| `body_skill` | character-next.sh --first | the vessel (or the seed), at birth |
| `urgent_kinds` | character-next.sh --first (display only) | the seed, at birth |
| `recall_ceiling_per_hour` | the vessel's body verb (counts and refuses), character-next.sh (the first context and the `goal` line) | the owner; `core/config/profile.yaml` seeds a new Mind with 150 |
| `recall_push` | character-next.sh: the goal and woke rows, the first context's kept lines, the run's diary line (section 3) and the decision-point rows' `push_on`; postcompact-restore.sh: the banner's kept lines (section 6) | the owner, per run; absent reads as on |

A line added on a later boot comes alone: the Mind has no `body_skill`, so its first context says
so and names the default urgent kinds. Neither stops the loop.

**Recall reads.** `recall_ceiling_per_hour: <n>` is the owner's ceiling on recall reads, the body
verb's `log` and `past`, in any 60 minutes. The vessel's body verb counts them and refuses the one
past `n`, saying when the next one opens; the one-entry lookup that proves a `done` (section 4) is
not counted, and the loop's own looks at the log (the park, the entries a refused line names) ask in
that form, so what is counted is what the Mind asks (`body-manners.md`, "The loop's own looks"). A goal may carry `recall_floor_per_hour: <n>`, its task asking the Mind to look back at
least that often; the `goal` line shows it as `at_least`, capped at the ceiling. Nothing forces the
floor: the Mind decides inside both. A Mind whose profile has no ceiling (one born before the key)
has none.

`recall_push` is set by hand today. `init-agent.sh` seeds a missing or empty profile.yaml on a first boot (section 2), so
make the edit after that; setting the key per arm at launch is g-391-128.

## 8. Premises

What the loop assumes of the box it runs on. A premise the code checks fails at the call, as an
`error` row that names it. One it does not check is recorded here with the reason, so a reader need
not guess whether the silence is a gap or a decision. Why each was decided as it was:
`core/config/rationale/character-loop.md`, "Why the premises are named, and which are checked".

| Premise | Checked | When it does not hold |
|---|---|---|
| The storage backend is local: the picker reads the queue files directly, and under a remote backend they are a read-through cache that can lag the store. | Every call, after the stop and idle checks (a Mind on the wrong backend can still be stopped, and a stopped one goes `idle`, not `error`): the backend `storage_backend.get_backend()` resolves must be the local one. `--first` says it in place of its goal list. | `error`, naming the backend and this section, every 60 s until the Mind runs on the local backend. A backend that cannot be resolved is the `error` row of its exception. |
| One process runs this loop for the character. | No. `/start` is the one entry (section 2) and holds the fleet's one-runner rule: a second `/start` of a running Mind joins as a worker Body, not as a second loop (`start/SKILL.md`, "RUNNING + requested mode is `autonomous`"). The loop has no runner identity, lock or heartbeat of its own to check, and a lease would be a state machine that stops a character when it goes stale. | Each loop runs every due goal and records it, so a recurring goal's counts advance twice and the diary holds two lines for it, and the loop that wakes first consumes the signal the other waited for. |
| The directory is this character's: no other loop reads its queues. | No. | A partner's board post or claim release never wakes the loop (section 3, "The wait"). A goal that names no one is picked by every loop that reads the queue, and this loop claims nothing, so two characters on one queue both run it: route a goal to one character in `participants`. |

What would change the second row: two diary lines for one goal inside one interval, or the vessel
asking for a refusal at its own start, which is where it knows it started two.

## 9. What the profile does not decide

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

## 10. Files

| File | Role |
|---|---|
| `core/scripts/loop-profile-get.sh` | the selector's one reader |
| `core/scripts/character-loop.py` | the picker, the wait, the first context, the record |
| `core/scripts/body_manners.py` | the rule of the aspire owed and how to send it, shared with the one loop (section 3; `body-manners.md`) |
| `core/scripts/character-next.sh` | `next`, `--peek`, `--first`, and the error row when the python process cannot print a decision |
| `core/scripts/character-record.sh` | `record`, and `learn` with `--learn` |
| `core/scripts/character-recall.sh` | `recall`: the Mind's own lookup (section 4, "The Mind's own recall") |
| `core/scripts/reasoning-bank-add.sh`, `core/scripts/journal-append.sh` | the two writers of a kept line (section 4) |
| `agents/<id>/session/character-learn.json` | when this run was last asked for a line, the journal record its lines go under, and the goal handed out last (section 3) |
| `agents/<id>/session/body-manners.json` | when this run's aspire was last asked for, how often, and which body process took one (section 3, "The aspire owed") |
| `agents/<id>/session/character-turn.json` | the run's decision-turn counter (section 4, "The decision-point row") |
| `agents/<id>/session/character-recall.json` | the Mind's calls to its own recall verb that no row has listed yet (section 4, "The Mind's own recall") |
| `agents/<id>/session/character-park.json` | when this run's body went down, kept for a log that is gone ("The park") |
| `agents/<id>/session/body-look.json` | how far the loop's own looks have read the body log, and what they found ("The park") |
| `agents/<id>/session/compaction-placement.jsonl` | one row per compaction, appended by the PreCompact hook: the loop's only compaction signal (section 4) |
| `world/scripts/use_diary_row.py`, `world/scripts/recall-row-reader.py` | the one parser of the decision-point row, and the reader that prints a run's counts; in the world store, outside this repo (section 4) |
| `../bodies/<unit>/binding.json` (the vessel's, outside this repo) | the environment a kept line happened in (section 4) |
| `core/scripts/interruptible-sleep.sh` | the wait's sleep; this loop gives it `WAKE_BLOCKER_ONLY` and `SLEEP_STALE_BEFORE` (section 3) |
| `../bin/body.sh` (the vessel's, outside this repo) | the body verb whose `log` the proven `done` reads (section 4), whose `health` entries the park reads ("The park"), and whose `units` names the keys an aspire can take (section 3) |
| `../aspire.last`, `../aspire.sent` (the vessel's, outside this repo) | the aspire the Mind asked for, and the mark that the body took it (section 3, "The aspire owed") |
| `core/scripts/gates/closure_would_block.py` | the report-only close check the daemon runs on every close, and the record on its evidence row first (section 4) |
| `core/scripts/aspirations-complete-by.sh` | the close; sends `X-Mind-Body-Role: character` when `BODY_ROLE` is `character`, and no role header otherwise (section 4) |
| `core/scripts/closure-would-block-report.py` | the close counter, which counts this loop's closes apart (section 4) |
| `core/scripts/_goal_fields.py` | the goal-field allowlist, which carries `body_aspire` |
| `.claude/skills/character-loop/SKILL.md` | the loop as the Mind reads it |
| `core/scripts/start-handoff.sh`, `.claude/skills/start/SKILL.md` | the hand-off's choice, and the last step of /start that runs it (section 2) |
| `core/scripts/stop-hook.sh` | the refusal reason, and the cancel on its stopped exits (section 6) |
| `core/scripts/context-reads-skill-gate.sh` | the re-entry exemption (section 6) |
| `core/scripts/postcompact-restore.sh`, `postcompact-restore.py` | the compaction restore (section 6) |
| `core/scripts/tests/test_character_loop.py` | the tests |
| `core/scripts/tests/test_closure_would_block_report.py`, `mind_api/tests/test_closure_would_block_daemon.py` | the counter's character block, and a proven and an unproven close through the live daemon |
| `core/scripts/tests/test_interruptible_sleep_wake_scope.sh` | the two sleep settings, case by case against the real script |

## The park: a Mind whose body is dead

The owner's pick on 2026-12-15 ("Both"): a Mind whose body is dead stops itself, and the engine's pause
(Mind-Environment-Server PR 1440, a dead body's Mind refused after 5 minutes) backs it up. Each `next` looks at the
body log's `health` entries, `end` among them (`body_manners.own_look`: one uncounted call when nothing is new).
The newest `health` with `event: down`, or the `end`, with no `event: back` after it, is when the body went down.
Once that is 2 minutes ago (`PARK_AFTER_DOWN_MINUTES`), `next` hands out no goal, no line to keep and no lessons:
it waits the usual wait (a wake or a stop breaks it) and prints a `wait` row with `parked` and `until` null. A wake
is handed over as `woke`, so a respawn (the new body's urgent `life`) is answered at once. A new body's log has no
death in it, so the next call runs as usual. The moment is saved in `agents/<agent>/session/character-park.json`
(`{"run": ..., "down_since": ...}`) and read only when the route answers `no_body` (an ended log is gone 120 s after
`end`), so a body that ended stays parked; a Mind that never saw its body go down is not parked by `no_body`, and
another run's file reads as none, so a run that starts before its new body attaches is not parked for the old body.
Entry stamps are read as the rest of the loop reads them (`_when`), so a stamp with an offset compares on its clock. A log that cannot
be read leaves the Mind running as before. A Mind off a vessel reads nothing. A peek saves no verdict.
