# Rationale: The Game-Character Loop Profile

Referenced from `core/config/conventions/character-loop.md` and the code it lists. Why the
profile's pieces look the way they do, for the developer who sees only the surface.

> **Plan v5 (2026-12-19):** the loop this page explains is being merged into the fleet's one
> loop and then deleted (g-391-336 to g-391-339; tree node `one-body-body-loop-tree-plan`,
> sections 9 and 12). The reasons below stay the record of why each manner exists; g-391-336
> decides from its keep-or-retire list which manners the one loop takes. See the pointer at
> the top of `core/config/conventions/character-loop.md`. Pointer added for g-398-13. This loop is
> no yardstick for a design, a cost or a quality: measure against the one loop (the owner, 2026-12-24).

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
they are outside the first-aspire clock by construction. The branch is in `start-handoff.sh`, not in
/start's page: `start-handoff-stop-route.md`, "Why the choice is a script".

The fall-through to `Skill(boot)` when a write fails is deliberate and visible: the failed
command's output stands above the boot marker, and /boot runs both writes again and fails in
its usual, documented way. A Mind that silently stayed un-ready would be worse.

The selector is read twice, before and after `init-mind.sh`, because that step can write
profile.yaml. Until 2026-12-23 a first boot wrote the framework's template over it
(`init-agent.sh`, when `.initialized` is absent): a line written before that read
`game-character` once and `fleet` afterwards, so /start would enter this loop while the stop hook
and the compaction restore, which read the file later, named the fleet's. The second read makes
all three readers agree: if it reads `fleet`, /start takes the boot path too. `init-agent.sh` now
seeds only a missing or empty profile, and the vessel writes the line after it, so both reads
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
The sleep's stdout is captured, for one line: since g-374-17498 the script prints
`WAKE_SOURCE <name>` before its exit 2, so the wake row can name what broke the wait. stderr goes
to DEVNULL, and the wall-clock timeout kills the sleep at once; the script spawns no descendant
that outlives it, so the captured pipe closes with the kill (rb-101179 was a pipe an orphaned
descendant keeps open — not this shape).

It is not the fleet's paced sleep. guard-1230 and guard-967 govern a sleep the turn ENDS on,
which must register as a background job so the stop hook allows that turn end. Here no turn
ends during the wait, so nothing registers and the stop hook is never asked.

## Why no debounce

`interruptible-sleep.sh` coalesces wakes inside `WAKE_DEBOUNCE_SECONDS` (default: half the
sleep), and a coalesced wake is DROPPED, not delayed: the signal file is consumed and the sleep
runs on (guard-6649). On a 500 s wait that would hold an urgent message for up to eight minutes,
and two perceptions that land close together would be merged into one wake. The default exists
for partner fan-out on fleet boxes (g-001-229/230). A character waits for perceptions and each
must arrive, so the caller turns the debounce off, as the script invites callers to. The fan-out
the default was built for is handled by signal class instead (the next section), which drops by
what a signal is and never by when it came. The script's default is unchanged.

guard-4540 warns that interruptible-sleep consumes one-shot wake signals. That is the point
here: this wait IS the Mind's only loop's idle wait, the consumer those signals exist for.

## Why only the world wakes it

With the debounce off, every wake signal breaks the sleep. The script sorts them into two
classes: blocker-class (`blocker-cleared`, `pq-resolved`, `email-received`,
`perception-received`) and informational (`board-activity`, `goal-claim-released`). The two
informational signals are written into an agent's session directory by `touch_peer_signals` on
every board post and every claim release of a partner. In a Mind directory that only its own
character writes to, none arrive. In one that other agents write to (a desktop test, or several
characters on one world queue) each one ends the wait and costs the Mind a model turn for news it
cannot use: the skill never sends the Mind to the board, and the loop reads its queue again at the
end of every wait, so a released claim costs at worst the rest of the wait in progress (at most
500 s) before its goal is picked. The first review of the loop (finding 5 of the fresh-eyes
review of PR #12, g-384-14) called the "no partners posting" premise stated and unchecked. It is
no longer a premise: the loop does not depend on who else writes to the directory.

`WAKE_BLOCKER_ONLY=1` is the fix the review suggested, an environment flag that keeps informational
signals from waking this one caller. The files are still consumed, as the script's existing
demotion consumes them. Three alternatives were read against the code and set aside. Restoring the
debounce is not the fix: it drops the wake it coalesces (guard-6649), so it would lose perceptions
to save board posts. `QUIESCENCE_SLEEP=1` demotes the same two signals, but it also registers the
sleep as a background job and writes the idle-sleep marker, and that registration is what lets the
stop hook allow a turn that ENDS on a sleep; no turn ends in this wait ("Why the wait runs inside
the call"), so nothing here should register. A new signal file for the purpose would be a change in
three places (guard-374: `VALID_SIGNALS`, the session manifest, the consuming script), where a flag
in the call's environment touches the script and its one caller.

What still wakes the wait: a stop signal, which the poll checks first, the four blocker-class
signals, `perception-received` among them, and the two inbox files below. A perception is how the world reaches a character
(`.claude/rules/perception-reaction.md`), so the wait is the world's to break and nobody else's.
The cost is carried openly: a partner who needs to reach a character through the board will not
wake it. It can send a perception, or file a goal, which the loop reads at the end of the wait in
progress.

## Why a wake counts from the call's start

`interruptible-sleep.sh` reads the clock for `SLEEP_START` after its own start-up, and consumes
without waking any signal file stamped before that second: a file older than the sleep was
delivered before it, with the previous tool result, and waking on it again would answer news
already handled. That is the right rule for a caller whose first act is to start the script. This
caller's is not: `character-next.sh` starts python, which reads the queues, which starts bash,
which sources `_paths.sh`, and only then reaches the sleep. A perception that lands in that gap is
stamped before `SLEEP_START`, so the script deletes it and sleeps on, and the character waits up to
500 s for a message already delivered. The review's finding 4 put the gap at about a second on
Linux and several seconds on Windows, by reading. This unit reproduced the mechanism and not the
width: a perception written in the gap before a 3 s sleep returned rc 0 after the whole 3 s, with
the file consumed. It is guard-4540's hazard, a signal swallowed by a consumer, inside this loop's
own use of the script.

## Why the wake row names its source

A wake row that says only "woke" cannot attribute the wake: in the two-resident measurement
(g-374-17100, deposit speech-d-20261208) the second resident woke 39 times in about 14 minutes and
heard no line, because every environment change envelope reaching the vessel raises
`perception-received` and the wait runs with the debounce off. The fix does not drop those wakes —
each is the world reaching the character (`perception-reaction.md`) — it makes each attributable.
The sleep script prints one line, `WAKE_SOURCE <name>`, on stdout before its exit 2 (basename
fallback when the caller passes no name); `wait()` captures stdout and parses that line, so the
wake row carries `wake_source`. Fail-open both ways: a sleep that prints no name leaves the field
absent, and a wake row is never lost to the naming. For `perception-received` the row classifies
the envelope the vessel staged: `perception-received:change` or `perception-received:farewell`
when its `kind` says so, the bare name otherwise. What the row does NOT claim is whether the
character caused the change: the version-1 envelope carries no producer field this loop can read,
so attribution stops at signal plus kind, and a saved record that needs more must re-measure.
The exit codes are unchanged (rc 2 is load-bearing at seven-plus sites); a caller that discards
stdout, as every other consumer of the script does, is unaffected.

The fix gives the script the caller's own clock. `character-next.sh` takes the second the call began
as its very first act (before the `source` lines, which are slow on Windows) and exports it as
`CHARACTER_CALL_START`; `wait()` passes it on as `SLEEP_STALE_BEFORE`. A file stamped at or after
that second wakes the sleep, and one stamped before it is stale as before. With the variable unset
the threshold is `SLEEP_START` and every other caller behaves as it did. A direct run of the python
file has no wrapper, so the wait's own start stands in, and a value that is not a number is an
`error` row, since a guessed threshold would silently eat or invent wakes. The alternative the
review named, a pre-check that consumes the file before the sleep, would fire on perceptions
already delivered with the previous tool result, the failure the stale test exists to prevent.

One limit stays, and it is a premise about the harness that this repo cannot check. A file stamped
before the call began is taken to have been delivered with the previous tool result, which holds
when the harness hands a perception to the model with the next tool result. A perception that
lands while the Mind is thinking between two calls is therefore treated as delivered; if the
harness holds it instead, this loop does not hear it until another arrives. Urgent events are
outside that limit since g-374-17786, and a member's line since g-391-325: each is a file at the
workspace root that the harness deletes when it hands it over, so the file still being there shows it
is undelivered, whatever its signal's age, and the sleep script ends the wait on it without
consuming it (`.observation-urgent`, `.say`). The reading in `.observation` gets no such poll: the
harness may leave it staged for up to 30 s after a delivery, so a wait that ended on its presence
would end again at once, turn after turn. Both clocks count whole
seconds, so a file stamped in the call's first second counts as live: that edge costs at worst one
`woke` with nothing new, and a lost wake costs more.

## Why the urgent queue is looked at twice

An urgent event that comes during a wait leaves two marks: the vessel queues it, and a moment later
its hook raises `perception-received` (0.15 s apart where it was measured, more on a loaded box). A
wait that ended on the queue in between left the signal behind. The small loop takes no harm: the
signal is older than its next call. The one loop's rest counts a wake from the 30 s before it
(`REST_GAP_S`), so the signal ended the next rest at once, and the Mind went round its loop for
nothing: 6 of 14 events in an offline home, 2026-12-24. So the script ends the wait on the queue only
when it has seen it twice, a second apart. In between it polls the signal, which ends the wait and is
used up. An event that came before the wait is heard a second later than it could be.

The queue also has to be readable. The harness deletes one it cannot parse, but one it cannot read
stays where it is, and would end every wait the moment it began, each at the price of a model call.

## Why done is complete-by and failed is deferred_until

Both are existing, registered fields and wrappers, so the close and the backoff add no schema
(`sent` adds one field, `body_aspire`: next section).
`aspirations-complete-by.sh` is the one close path that works for both kinds of goal: the
daemon refuses `status=completed` on a recurring goal, and complete-by advances its
`lastAchievedAt` and counts instead. A failed run must not be picked straight back, or a goal
that cannot succeed spins the loop; `deferred_until` 30 minutes out is that pause, and the
skill tells the Mind to file smaller goals rather than repeat a failure (as-needed
decomposition, the plan's ADaPT reference). The record of a goal does nothing else, by design: the
plan asks for light records.

## Why done waits for the body's proof

The first skill had the Mind record `done` the moment its aspire went out. An aspire is a request: the
world accepting it says the body has a goal, not that the body achieved it. So every game goal closed
as achieved on the Mind's word, with no evidence a reader could check, and the close counter could not
see these closes at all: it sorts closes by claim holder, and this loop claims nothing. The body
already reports how each goal ended, in its log (body-log/v0): a `goal` entry with `outcome`
done, failed or stuck, `origin` mind for every Mind aspire, and the aspire's phrase as its `title`.
That entry is the proof, so `done` now cites it.

**Why `sent`, and why the picker holds the goal.** The engine's goal entry carries the phrase, not the
queue goal's id, so the only link from an entry back to a goal is what the Mind sent. `sent` stores it
(`body_aspire` = phrase and time) before any proof exists. The hold follows from the engine keeping
one outstanding Mind aspire: offering the same goal again at once would have the Mind aspire again and
supersede the aspire whose proof it waits for, and the engine writes no entry for a superseded goal.
The hold is 30 minutes, the same pause `failed` takes, a starting value and not a measured one; after it the
goal is due again and its row says `sent`, so the Mind can look for a late entry, act again, record
`failed`, or record `done` without proof, which records a lapse ("Why a lapse is not a close").

**Why the other goals wait too.** At first the hold covered only the goal that was sent, and another
due goal was still offered at the next call. Two goals that fell due together then went out one right
after the other: the second aspire replaced the first in the engine, the body log wrote nothing for
the first, and its goal came back after 30 minutes as unproven, with no trace of why. So while an
aspire waits, every goal that names no skill is held to the end of its wait (2026-11-30). The body
can follow one Mind aspire at a time, so a second one sent then is not more work done: it is the first
undone. The wait ends early on the proof (`done`) or a `failed` record, which defers the goal past
the wait's end, and never runs past 30 minutes, so a body that never answers costs at most that.
For that bound to hold, a send stamped more than a minute ahead of the clock (a hand edit, another
host's clock) holds no other goal, nor does a send on a goal the picker would never offer (one set
aside after its send): no record the loop writes could release either, and one bad record never
stops the queue (review, 2026-12-02).
A goal that named a skill was at first still offered, because the check-up reads the body log, where
the proof is found. The wait line carries `sent` so the Mind knows what holds the queue and can look for
its entry. That left three calls open, which the owner made on 2026-12-14 (the research board's "Settle
the research board's open questions"); the next three paragraphs give them.

**Why only an urgent survival goal goes through.** A goal of higher priority could have been let through
to replace a lower one, so that a HIGH goal no longer waits up to 30 minutes behind a MEDIUM one. The owner
chose a narrower pass: only an urgent survival goal, such as a threat or the body going down, is worth
losing the proof of the aspire that waits. Everything else, a HIGH goal of any other kind included, waits.
The picker knows such a goal by two marks together, the `survival` tag and HIGH priority, because that is
how the vessel's birth seed plants a goal of kind survival (engine `ops/mind-sidecar/scripts/birth_seed.py`,
`compose_aspiration`: the kind goes into `tags`, and `PRIORITY_BY_KIND` gives survival HIGH). The tag alone
would let a goal the Mind filed for itself at MEDIUM supersede the wait; priority alone is the pass the
owner turned down. The urgent channel is not this pass: an urgent wake is answered before any goal, as
before, and may already supersede the aspire.

**Why the check-up waits its turn.** The check-up's skill aspires on what it reads in the body log, and
its `goal` row does not show another goal's waiting aspire, so it was told neither what to look for nor
that an aspire now would replace one. A second aspire from the check-up is the same loss as a second aspire
from any goal, so the owner held it like any other: every goal that names a skill now waits behind the
aspire too. Nothing is lost for the proof: the `wait` row names the aspire that waits, and the skill tells
the Mind to cite its entry when the body log shows it.

**Why a restart keeps the hold.** The hold has always been read from the queue (`body_aspire` on the goal),
so a restarted Mind's picker holds as the last one did. The gap was the first context, which told every
Mind at iteration 1 to send one aspire. A restart inside the wait therefore sent a new aspire that replaced
the one waiting, and that goal could only lapse, never close with proof. The first context now reads the
same waiting sends: while one waits it asks for no new aspire, names the aspire that waits and when its wait
ends, and points at the body log; an urgent survival goal that is due is named as the one goal to aspire
for. Its goal list reads the hold as the picker does, so no held goal is listed as due. When the body's
record counts no aspire of this run, the one that waits is sent once more, unchanged (`first-aspire.md`, "Why
the same aspire again while one waits").

**Why each check on the entry.** Each closes a way a wrong entry could pass for the right one: the
kind, outcome and origin (a failed or stuck goal is `failed`, an event or the vessel's own goal is not
the Mind's act); the title (another aspire's entry); the time, no earlier than 60 s before the send,
the 60 s being two machines' clocks (an earlier aspire with the same phrase); the log id and `reset`
(a new body is a new log, and its seq 7 is not the old seq 7); the seq (the log keeps only its newest
entries, so an evicted entry is named, never replaced by the next one). A title the vessel cut to fit
(past 64 characters it keeps 63 and an ellipsis, and marks the entry truncated) is matched as a start
of the phrase, and only with at least 8 characters left, so an ellipsis alone matches nothing. The
answer is read whole and held to body-log/v0 (header, count, cursor line) with the same three
patterns as `body-log-read.py`, which a test pins. The record does not import that script's reader:
it asks for one entry by seq rather than reading on from a saved cursor, and it runs the verb through
its own temp-file runner, which reads the verb's output and errors together, so it finds the answer by
its header line.

**Why one evidence row, and only for one outcome.** The close counter judges a close by the goal's
`outcome_note`, so the proof has to be written there, before the close, in the row form the
closure-evidence check grades (`OUTCOME <n>: MET - <value>. Source: ...`). One entry proves one act.
When a goal declares one verification outcome (the vessel's seeded goals declare their title) the
row is that outcome met. With several, a row per outcome would claim all of them met from one entry,
so the fact goes on one line with no row and the counter grades the close as having no table, which is
the honest reading. The record runs the same report-only check on its row before writing it and
refuses rather than write a row the counter would call defective.

**Why a stale proof is replaced and a foreign note never is.** A recurring goal keeps its
`outcome_note` from cycle to cycle, and the counter reads whatever note is there at the close. A plain
`done` on a goal whose note is last cycle's proof would be graded as proven, so the record first
replaces a note it wrote itself (it knows its own by their openings) with a no-proof line. A note
another writer left may be someone's evidence, and the record never overwrites it; `wrote` says it was
left.

**Why the close carries a role and the loop still claims nothing.** Claiming would move character
goals into the fleet's claim machinery (timeouts, other agents' eligibility, the selector's claim
holds), a far larger change than counting them needs. `aspirations-complete-by.sh` already reaches
the daemon's close observer, which reads `X-Mind-Body-Role` as the closer's role; the record sets
`BODY_ROLE=character` on its close and the wrapper sends the header, as a literal and for that value
only, as `aspirations-release.sh` sends its own: a worker Body's injected `BODY_ROLE=worker` would
otherwise change how every worker close is observed. On `complete_by` the header changes only what
the observer records, never whether the close is allowed.

**Why a lapse is not a close.** The engine writes no entry for an aspire that was superseded or whose
time ran out, so a rule that refused every unproven `done` would leave such a goal stuck. Until
2026-12-08 a plain `done` after the 30 minutes closed the goal with no proof and the counter counted
it as unproven. That left the goal's own record saying achieved: a one-shot goal `completed`, a
recurring goal's `lastAchievedAt` and counts moved on, and every reader of the goal (the selector, a
report, the next cycle's due time) took the work as done when nothing showed it was. The owner picked
the other reading (the research note "What closes a Mind goal whose proof never comes", option B):
such a `done` records the goal not done. A one-shot goal is set `expired`, the store's end for a goal
that ran out of time, so it leaves the queue without being called achieved. A recurring goal skips this
cycle: it is deferred one interval and `lastAchievedAt` and its counts stay, so the next cycle comes
round as usual and only the record of this one is honest. `failed` was not used: it defers 30 minutes
and offers the goal again, so a goal whose proof never comes would loop, and its record would never
say it lapsed.

A recurring goal keeps its `body_aspire`, now with `lapsed_at`, so the store shows which send lapsed
and the picker no longer holds anything for it. The mark is written before the deferral: a record cut
short between them leaves a goal that is offered again, never a send a second plain `done` would lapse
twice. A body-log entry that arrives after the lapse proves nothing, as for any goal with no send
waiting: the cycle was recorded skipped, and the next cycle sends again. A one-shot goal that is no
longer pending or in progress takes no plain `done` (exit 3): `aspirations-complete-by.sh` marks a
goal completed whatever closed it, so a second `done` after the lapse would undo it.

A lapse is not a close, so the close counter (`closure-would-block-report.py`), which counts the
daemon's close observations, never sees one. Lapses are counted from the execution diary
(`character-record: lapsed, no proof ...`) and from the goals (status `expired` with a `body_aspire`,
or a `body_aspire` with `lapsed_at`). A lapse count beside the counter's unproven count needs a source
of its own and is left for later. A plain `done` on a goal with no aspire sent still closes on the
Mind's word, with no proof; that case is not a lapse and is out of this change's scope.

Two side effects of `expired` come from the store, not from this loop (review, 2026-12-13). Update-goal's
skip and expire encoding (E9) appends one sensory-buffer observation to the Mind's working memory for
each one-shot lapse, the store's usual note of a goal that ended unachieved. Its protected-close gate
refuses `expired` on a goal that carries `protect_class` from any write with no caller session, so
such a goal cannot lapse (the record answers exit 5) until that field is cleared; the classes it marks
(production health, promotion gates, money paths and the like) are not a game character's goals. A
lapse asks for no kept line (`reflect`): nothing was measured, so there is nothing to compare.

**Why a record can leave the goal as it is.** The recorder was written for a loop that closes a goal only through it. The one loop
also closes goals with the fleet's scripts, which ask for no entry, and works on the framework's upkeep goals. In judged run 4 of
g-391-337 it sent two aspires for upkeep goals and both records were refused, and in run 3 a goal was closed 28 seconds after its
aspire went out, while the body was still at the act. What the Mind types in these cases is true, and a refusal loses it: the act
has no record, and its wait no goal. So what became of the aspire is written on the aspire (`body_aspire` with `outcome`), and the
goal is left to whoever closes it: a second close would count a cycle twice, and the goal's note belongs to its closer. The entry
is checked as strictly as for any `done`, and a `sent` for an upkeep goal is written from the body's own mark: taken on the Mind's
word alone, it would let a record pass for an act that never went out, and compared with that word, it would refuse a true one that
the Mind says in other words. A Mind on the small loop is offered no goal of the upkeep, the Mind's own ones filed there
included, and its picker does not read their sends: a record taken there would leave a wait that nothing holds, so it is refused,
with the goals the record takes.

**What the engine would make exact.** Two changes in the engine (not made here) would retire the
stand-ins above. If the aspire carried the queue goal's id and the goal entry returned it, the match
would be by id, not by phrase and time, and two sends with the same phrase could be told apart. If the
engine wrote an entry for a goal it superseded or whose time ran out, an unproven goal would have an
outcome, and the 30-minute wait and the lapse after it would have no case left to cover.

**Why a goal keeps its phrase.** The engine files every Mind aspire under one key, `mind-aspire`, and its body log
tells Mind goals apart only by their name: the goal entry's `title` is the phrase sent, and the Mind's goal id never
reaches the body. Until 2026-12-19 the Mind chose a new wording at every send, and the goal row showed the last
phrase only while that send waited for its proof, so after a proven `done`, a lapse or a death the next aspire for
the same goal was free to read differently. Reworded, one goal reads in the body log as two. The research repo's
test of whether a death lesson carries into the next body (its hypothesis H7) counts a death as a repeat when the
goal in progress matches the death before by title; a goal sent under a new phrase in the next body would miss the
repeat, and a lesson that only made the Mind reword its goal would read as a gain. The owner approved the hand-off
asking for this on 2026-12-19 ("Mind hand-off: a kept goal keeps its phrase across bodies", in the research repo's
`Cross-Repo-Analysis/outbox/`). The phrase was already kept: `body_aspire` holds the last one until the next `sent`
replaces it, the park writes only its own file, a lapse adds `lapsed_at` beside the phrase, and nothing else in the
Mind clears the field. So the change is what the Mind is shown: every `goal` row and the first context's goal list
carry the phrase whenever one is there, and the skill says to send it as written. A goal the Mind aims somewhere new
(a new target or end state) may take a new phrase, which is a new goal in the body's terms too. The record does not
refuse a changed phrase: it runs after the aspire went out, so refusing would only lose the phrase that was really
sent and with it the proof. Reusing a phrase does not confuse the proof: an entry must be in the body's current log
and no older than the send.

**Why the record's budget grew.** A proven `done` reads the log (45 s), writes the note (75 s) and
closes (75 s) before its diary line (10 s), 205 s in all, past the 120 s a Bash call gets by default.
So the skill gives every record call the 600 s it gives `next`. A record cut short after its note
leaves the close unknown. That is safe to meet again: once the goal is closed nothing waits for proof,
so a second `done --body-entry` is refused (`no-proof`) and never closes a recurring cycle twice.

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

## Why the premises are named, and which are checked

The first review of the loop (finding 5 of the fresh-eyes review of PR #12, g-384-14; a second
reviewer found the same) said its premises were stated but not checked: one runner, the local
storage backend, no partners posting. The three differ in what a check can read, so they got
different answers. The convention's section 8 ("Premises") holds the table; this is the why.

The backend is checked. The loop reads the queue files itself, so under a remote backend, where the
local tree is a read-through cache that can lag the store, it would read a stale copy and say
nothing: the confident-zero shape `verify-before-assuming.md` rule 4 names, and the reason "Why
reads are strict" exists. One call answers it. `storage_backend.get_backend()` is the resolver
every other consumer uses, so the check asks which backend this process WILL use, not what one
environment variable says: a raw read of `STORAGE_BACKEND` is wrong on a box that takes its backend
from the registry, where the variable is not exported (the docstring of `_gate_log._spool_active`
records the same trap). Anything but the local backend is an `error` row that names the backend and
the convention's section. A backend the resolver cannot make is the `error` row of its exception,
like any exception in the call. The check runs on every call, because each call is its own process
and the loop has no start of its own to hang a check on, and it runs after the stop and idle checks so that a
Mind on the wrong backend can still be stopped, and a stopped one goes idle and does not repeat an
error about a backend it no longer uses (g-374-2391). The first context (`--first`) reads the same
files, so under a wrong backend its goals section carries the same sentence in place of a list, in
the idiom it already uses for goals it cannot read.

The one-runner premise is not checked, on purpose. `/start` is the loop's one entry (section 2 of
the convention) and it carries the fleet's one-runner rule: a second `/start` of a running agent
finds the heartbeat the Bash hook ticks (`bash-agent-inject.py`, `_maybe_tick_heartbeat`) and joins
as a worker Body (`Skill(worker-loop)`), not as a second character loop. That was established by
reading `/start` and the hook; no second `/start` was run. A second loop needs a second Mind
started for the same character without that rule, which the vessel would be the one to do. A check
inside the loop would have nothing to read: the loop holds no runner identity, writes no heartbeat
of its own and takes no lock, and its one reference to a claim, in the picker, reads another
agent's. Making one means a lease, with an id, a lifetime and a recovery for a lease its holder
left behind, which is the state machine the owner's direction for this loop rules out ("low
cognitive load, no implicit state machines"). The two ways to be wrong are not equal either. A
lease that goes stale stops a character from acting, an `error` row a minute for ever. A second
runner repeats work, and the diary shows it as two lines for one goal. The other route in the
finding, a claim per goal through the daemon, changes what the loop is: it claims nothing by design
(section 3, "Which goals"), and a claim has to be released when a run ends badly, or it holds the
goal until it lapses (4 h on the world queue, never on the agent queue). What would change this
decision: two lines for one goal inside one interval in a character's diary, or the vessel asking
for a refusal at its own start, which is where it knows it started two.

The third premise is handled by what it changes. Partner traffic in the directory no longer wakes
the loop ("Why only the world wakes it"). A goal that names no one is still picked by every loop
that reads the queue, and the loop claims nothing, so two characters on one queue run it twice;
the convention says to route such a goal to one character in `participants`.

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
  `defer_reason_timeout_hours` (120 h), or until `words_wait_ends_at` when that is sooner (the
  selector's own function, g-353-13847), and a reason with no set time, or a set time ahead of now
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
the picker and the stamps agree while both processes carry TZ=UTC. The picker's process carries it
from its wrapper (`character-next.sh` and `character-record.sh` export it; "Why the wrappers set
their own environment"), because a Claude Code session gets the pin from `.claude/settings.json`
and another harness does not. The daemon is still pinned where it starts: a box that starts it
outside the posture breaks the fleet's selector the same way, and is fixed at the box (TZ=UTC),
not here.

For the same reason a stamp written with a numeric offset is converted to the process's zone, the
zone `datetime.now()` reads, never to UTC: then it agrees with the naive stamps whatever that zone
is, where a UTC conversion would put it hours off on any box not at UTC. A trailing `Z` is not
converted: `_wake_timers._parse_iso`, which the picker shares with the wake timers, drops it, so the
time is read as written. Under the posture that is the same instant; on a box that breaks the
posture it is off by the box's offset, as every naive stamp there is. Converting it would change
the wake timers too, which this goal does not touch.

## Why the wrappers set their own environment

A Claude Code session pins `TZ=UTC`, `PYTHONIOENCODING=utf-8` and `PYTHONUTF8=1` in
`.claude/settings.json`, and the wrappers were written inside one without saying that they lean on
it. In a harness that pins none of it (the review probed a Windows desktop; the vessel's Linux was
not affected) three things go wrong. They are the review's finding 3, and this unit measured the
first two on Linux with the settings taken away:

- Output. Python prints in the platform's code page. A goal title holding U+1F44D raised
  `UnicodeEncodeError` (`'charmap'` under a cp1252 console, `'ascii'` under an ASCII locale), the
  call printed an `error` row for it, and the next call did the same: one such title starves the
  queue.
- The clock. `_now()` is `datetime.now()`, which reads local time when `TZ` is unset, so every due
  time is skewed by the zone's offset against stamps made on the UTC posture. Under a New York zone
  a due goal read as `wait`, and a 299 s wait read as 500 s.
- Arguments. On Git Bash an argument that starts with `/` is rewritten as a path before a native
  program sees it, so the record's one free-text argument, the note, reaches the write changed.
  `_platform.sh` turns that off (`MSYS_NO_PATHCONV=1`) and sets UTF-8 stdio, which is what guard-161
  already asks of every wrapper that hands paths to python3.

Both wrappers now source `_paths.sh` and then `_platform.sh`, and export `TZ=UTC`. `_now()` is left
alone: its docstring explains that it matches the daemon's `datetime.now()` stamps on purpose, so
the fix pins the zone the clock reads and not the clock. The pin is in the wrapper because an
in-process pin, `time.tzset()`, exists only on Unix. `character-next.sh` also takes the call's start
second before it sources anything ("Why a wake counts from the call's start"). `record()` passes
`encoding="utf-8", errors="replace"` to both of its runs: `text=True` alone decodes the wrappers'
UTF-8 output with the platform's code page, and the output is only ever read as an error message,
so a byte that is no text must never fail a record whose write already landed. The two runs are two
decode sites, and each is pinned by its own test: a mutation of the write's site alone turns
exactly the two write tests red, and one of the diary's site alone turns exactly the diary test red.

What was not measured is the Git Bash rewrite itself. The tests run the wrappers under a simulated
MSYS shell (a fake `cygpath` and a fake `python3` that report what the wrapper hands over when
`MSYSTEM` is set), which pins what the wrapper does and not what Git Bash does with it. The review
asked for the record path to be run once on Windows after the change, because rb-1131 records
`MSYS_NO_PATHCONV=1` breaking a nested `bash` call. That failure's shape is a `bash` call inside a
`$(...)` subshell with a Windows-form path. The record path has no such subshell: python starts bash
through `bash_cmd`. And 31 other wrappers already source `_platform.sh` and run a python file that
builds nested bash calls with `bash_cmd`, `execution-diary.sh`, the record's own second write,
among them. That makes the Windows run a confirmation of a shape the fleet already runs, not a new
shape. No Windows host was available to this unit, so the run has not happened: it is the one open
leg of g-374-2370.

## Why the record never guesses a queue

A goal id is unique within a queue, not across the world and agent queues: a goal's `source`
names its queue (rb-12833). Taking the first match would close the world goal when the agent
goal was the one run. character-next.sh prints each goal's source, the record takes it as
`--source`, and without it an id found in both queues is refused, not guessed. One of the framework's upkeep
goals does not make an id shared: the loop closes those itself, so without `--source` the record is the
character's own goal's, and only an id that no goal of its own has is looked for among the upkeep.

## Why a goal is offered only while the daemon answers

The picker reads the queue files directly (the vessel runs `STORAGE_BACKEND=local`), while both of
the record's writes, `done` and the 30-minute backoff of `failed`, go through daemon wrappers. With
the daemon unreachable both writes fail, nothing marks the goal as run or as backed off, and the
next call hands the same goal out again at once, so its act in the world repeats on every call.
That is the shape of rb-8935: the write that would make the retry wait is the write being refused.
So the call checks the daemon before it offers a goal, and answers with the `error` row, after its
60 s pause, when the daemon does not answer.

The check is `mind-api-start.sh`, not a probe that only looks (`rt_is_up`, a 1 s check that spawns
nothing). `mind-api-start.sh` is the script every wrapper runs on its first refusal: with the daemon
up and its write path not wedged it exits 0 at once, and with the daemon down it starts it,
detached, and waits up to 10 s for it to answer. A probe that only looks would turn one daemon
crash into a permanent error loop, because this profile runs no wrapper that would ever start the
daemon again: the Mind would sit in `error` rows until a person noticed. With the starter, the call
that finds the daemon down starts it, and the error row costs at most one pause. The 15 s cap
leaves room for that 10 s start; a script killed at the cap leaves the detached daemon coming up,
and the next call asks again.

What it does not cover, said here so nobody reads it as more. A daemon that answers but rejects the
write still lets the goal be offered again at once, and an act whose record came back unconfirmed
(exit 5, below) can be offered again once the goal reads as due. A ledger of acts in flight would
close both and would be the implicit state machine this profile avoids; the Mind is told in one
paragraph what to do instead: never repeat the act, never run the record again.

## Why the record names its states and never says "not written" without seeing it

The first design read the exit code of the record as: exit 1 with no JSON line means nothing was
written, exit 1 with `diary: false` means the goal landed. That reading of a non-zero exit is
unsafe. `aspirations-complete-by.sh` sends its write through `rt_call`, which never sends a write
twice and reports a request that got no reply as "WRITE OUTCOME UNKNOWN", an exit 1 from the
wrapper though the daemon may have made the write. The daemon itself can answer an error for a
write that landed (`complete_not_persisted`: g-115-8502 measured six 500s while every write
landed). A non-zero exit from the write script proves only that it did not report success.

So the record separates what it saw. It sent nothing: every check that precedes the send, so the
goal is certainly not written (`not-sent`, exit 3). It sent and the write script did not succeed or
did not end (`unknown`, exit 5), which is never reported as "not written" (rb-11633: re-send only
what provably did not apply; guard-7374: a timed-out write can still land later, so an empty
read-back soon after is not proof either). Or the write succeeded and only the diary line failed
(`diary-missing`, exit 4), the one state where the goal is known to be written.

The Mind's rule is one paragraph because the three states do not call for different acts: after any
non-zero exit it does not repeat the act and does not run the record again; it runs
character-next.sh, which reads the goal as the store now holds it. The case a retry tempts is the
case it costs: a `done` sent twice on a recurring goal advances `lastAchievedAt` and
`achievedCount` twice and resets the cadence, which the daemon's own comment calls actively
harmful. The codes are dedicated (3, 4, 5) so a caller can tell each from a crash (1, a traceback)
and from argparse's usage error (2): a code a malfunction can also produce would make "nothing
sent" indistinguishable from a fault (guard-5430). The JSON line says the state in words, for the
reader who does not remember the numbers. A note that `bash_cmd` refuses (Windows) no longer fails
the record, which would repeat on every attempt: the write goes without `--key-finding` and the note
stays in the diary line. `no-proof` (exit 6) came later, with the body's proof, and is the one non-zero
state after which the record may run again: it is decided before anything is sent, so nothing can
have landed, and its cause (an entry not yet in the log, a wait not yet ended) can pass. A `done`
writes two things, the note and then the close; when the close fails after the note landed, `unknown`
names the note, since the goal may or may not be closed.

## Why the loop asks for one line to keep

The profile recorded what became of each goal and kept nothing else, by design, so a character's
Mind left a visit as it came (g-391-40). A Mind that is meant to live in one world and then another
cannot show growth that way, or have any. The fleet loop is no answer for a character: a run on it had
its context summarised four times in 30 minutes, and the one store of the Mind's that changed was its
journal, by the row its stop writes (g-391-40). So this loop asks for one line, at a pace a visit can
pay for, and the next first context hands it back.

**Why 10 and 20 minutes.** Starting values, not measured ones. A run of half an hour is asked twice:
once the Mind has had time to do something, and once more before it ends. Each ask costs one or two
extra model calls, and a quiet Mind is not asked at all.

**Why before a goal, and why only with a trace in the diary.** A queue with short intervals has a due
goal at nearly every call, so a row that waited its turn behind the goals would never come. A row with
no test of its own would ask a Mind that only waited, which has nothing to keep and would make
something up. The diary is the one trail this loop already leaves of what the Mind did. The lines that
do not count are the ones that would let the step feed itself, or count a fault or a passing sight as
an act: the loop's error lines, the kept lines, and a perception the Mind chose to ignore.

**Why the stamp comes first.** The answer "nothing worth keeping" is to run next again, which looks
exactly like a Mind that ignored the row. So the row cannot wait for an answer to be spent: it is
spent when it is handed out, and a stamp that cannot be written hands out nothing. Otherwise a full
disk would turn the one optional step into a row repeated on every call, with the goals behind it.

**Why a run begins at agent-state's own time.** Something has to say when the ten minutes began.
`--first` runs at the start, but a Mind whose turn end was refused is handed the skill again and may
run it again, and a start stamped there would keep putting the first ask off. `/start` writes
`agent-state` once a run, a write this loop already depends on, so its time is the run's. Anything
that wrote it mid-run moves the run start. That once restarted the clock and emptied the keep state, so what
the Mind did before the write was never asked about (g-391-214, finding M10). `_learn_state` now carries
`offered_at` across a moved run start (g-391-218), so the 20 minutes run from the last ask and the acts since
it still count; the journal record of the old run is dropped, because a new run starts a new one. A moved run
start and a new run look the same from here, so a carried ask never brings the first ask forward: it comes no
sooner than ten minutes into the run, whenever the last ask was (a new run was asked five seconds in, research
desk finding of 2026-12-16).

**Why a reaction offer does not move the clock.** The offer made for a reaction reaches the Mind with the
reaction's own frame, and the Mind answers the frame first. In one DEV setup run 11 keep offers went out,
every one with a reaction, and no line was kept: each had moved the clock, so the timed offer never came due
(g-391-357). The reaction offer stays (the act and the reaction are held together when it arrives, g-391-311)
and stamps `reaction_at`, so the timed offer comes on its own schedule, on the first call that carries no new
reaction. If a new reaction rides on every call, no offer arrives alone: this does not cover that case.

**Why two stores.** The reasoning bank is where a later visit finds the line, by tag for the first
context and by its words for a retrieval. The journal is the record of the day, and the only thing a
host that shows a resident's journal has to show: on this loop nothing wrote it (g-374-2964).

**Why one journal record per run.** Given no session number, `journal-append.sh` adds to the newest
record dated today. Two visits on one day would then share one record, and the second would show no
record of its own; whatever counts a Mind's growth by its journal records would read none.

**Why a line the bank already holds is not a failure.** A character may learn the same small thing
twice. The bank refuses the second copy, which is right, and the Mind's line is kept, which is what
it asked for. Calling that "unknown" would tell the Mind its record is unconfirmed when nothing is
wrong. A journal entry is written all the same: it did happen again. That holds only when the record
the bank names is the Mind's own kept line, with the same words and the same entry, so the loop reads
that record before it answers (guard-6981).

**Why any other refusal is told, and the line is not sent past the check.** The bank refuses any line
whose title is 0.75 or more similar to ANY active record. Until g-391-218 every such refusal read
"already kept", so a measured line that followed an unmeasured copy of the same words was reported
kept and never stored, and so was a line that only read like another record (g-391-214, finding M4).
The daemon would take such a line with `allow_near_dup`, and the loop does not use it: a refusal that
names a record usually means the lesson or one near it is already there, a writer that resends by
reflex manufactures duplicates (guard-6981), and duplicates crowd the few lines a recall hands back.
Which of two near lines is the lesson is a judgment, and it is the Mind's. So the row quotes the
record, says what the loop could read of it, and leaves two ways on: keep the lesson in other words,
or leave it. A refusal with no way on would be a wedge (guard-5160). Upgrading the Mind's own
unmeasured copy in place when the measured line arrives was the other choice; it would change a kept
line, which nothing in this loop does.

**Why "refused" is a state of its own.** `unknown` says a write may have landed, and its rule is to
read the store and never resend. A refusal is the opposite fact: the bank answered, and this write
put nothing in it. Folded into `unknown` it would forbid the one useful next step, saying the lesson
in other words. Only when the bank cannot be read, so that the Mind's own copy cannot be told from
another record, is the answer `unknown`, because then it is. A record outside the newest part of the
bank the loop reads is named as that and not as "not yours": the loop did not read it.

**Why a learn may run once more when the bank has not confirmed it.** A goal's record is never resent,
because its write may have landed and a second one counts twice. A kept line differs: the bank does
not write a line it holds twice, and the row then reads "already kept". So after a learn the bank did
not confirm, one more run can only add what is missing there, and forbidding it loses a lesson to one
call that timed out (g-391-218, finding M11). The journal has no such check and may show the line
twice, which is why the row says once, and why a learn whose bank half is kept is not run again for
the sake of its journal entry.

**Why the environment is read from the body's binding.** The line is worth more with the world it
came from, and the Mind cannot be relied on to write that down. The vessel writes a binding for every
body it drives, as a pointer for the Mind, and it names the environment. A workspace without one
keeps the line without it.

**What it does not do.** It does not ask at the stop: `stop` comes first, and a stop typed into the
session never shows this loop its row. So what a Mind did after it was last asked is not kept, and a
run shorter than ten minutes keeps nothing. And it cannot tell a lesson from a quotation: that a line is never a perception's text,
someone's words or a whisper is the skill's rule, which no code here checks. It matters most for the
journal, which a host may show to other people.

## Why the character recalls, reflects and consolidates

The profile kept one line at a time and showed the newest ones once, at the next start. So a lesson
reached the Mind only if it happened to be recent, and never at the moment it bore on (g-391-72, the
owner's word: the stripped default was a distraction). Three steps close that, each at the pace the
profile can pay for.

**Why recall is plain code at the pick.** The pick is the moment a lesson is worth something, and the
call that makes it already reads the bank. Scoring by shared words costs nothing and is bounded at
three lines; a model-side search at every goal would cost a call each.

**Why the ask to reflect rides the record.** The record of a measured outcome is the one moment the
outcome, what was expected and the entry that proves it are all in hand, whether the outcome arrived
as a wake or was found in the body log. An ask in that output needs no extra call and no schedule.

**Why consolidating waits for idle, once a run.** It must never come before a due goal, and a run
that asks once pays for one model step. Offered lines are not offered again, so a line the Mind passes
over fades instead of coming back every run; nothing is deleted. A line the Mind chose is not one it
passed over: when its promote does not land, because the tree could not be read or the write did not
report success, the line comes back off the offered record and a later run offers it again (g-391-218,
finding M5). The same run does not ask twice, so a tree that stays unreadable costs one step a run and
never a loop.

**Why only lines that cite their entry, one node each.** A lesson kept for good should be one the
body measured, which is what the citation says (g-391-71). The step asks the record's `body_entry`
field, which `learn` writes after it read the entry, and never the text of the line: `--not-an-act` takes
any text, so a check on the text read a line typed with a citation at its end as a lesson the body had
measured, and a note the Mind only recalled could be kept for good as its own belief (g-391-98). One
node per lesson keeps every write an add: no node is ever rewritten, and the recall reads the summaries.

## Why a wake recalls what fits what was delivered

A wake used to recall the newest kept lines, because the call that waits cannot see what woke the Mind (g-391-72). That is
the first context's rule over again: a lesson reaches the Mind if it happens to be recent, and not when it bears on the
moment. A wake is the moment a person speaks, a unit changes or a friend leaves, so it is the moment a lesson about that
person or that unit is worth the most, and the newest three lines are fixed by when they were kept and not by what arrived
(rb-12816: a selector that recites the newest displaces the line that bears on the moment). g-391-123 changes the input of
the scorer the goal row already uses, and nothing else.

**Why the staged frame, and not the hook, the body log or the signal.** The wake signal is a bare marker:
`observation-received-hook.sh` raises `perception-received` and records neither a path nor a word, and `interruptible-sleep.sh`
consumes the signal when it breaks the wait. The body log is the vessel's record of the Mind's own acts, keyed by goal and
read through another seam; what was delivered is not in it. The frame itself is on disk when the waiting call returns,
because the harness hands it to the model with that call's result and deletes it then. Reading it needs no change to the hook,
no new session file and no second writer, and it reads exactly what the Mind is about to be handed. The price is a coupling
to two file names and one envelope version, kept as constants of the script, named once and pinned by tests. A vessel that
moves them leaves wakes with no recall and a note that says so, never with a wrong one.

**Why peek and never take.** The harness delivers the frame with this call's result. A loop that consumed it, by renaming or
deleting it, would take the perception from the Mind to score a line. The vessel writes each slot with an atomic replace
and each holds one envelope at a time, so a read is of one whole envelope (the one the Mind is about to be handed, or the one
before it if a newer lands between the read and the delivery), never of a torn mix.

**Why nothing that fits means nothing, and no fallback.** A moment that shares no word with any kept line recalls no line, as
a goal that fits nothing does ("a moment recalls nothing rather than everything"); three lines that do not fit teach the Mind
to ignore the field, which is the failure the recall exists to avoid. When no frame can be read, the old rule is not put back
in its place: it would restore the very behaviour this replaces and hide the fault behind it. The row prints without a recall
field and the decision-point row's note says which of the two happened, so the harvest can count wakes that read a frame, wakes
where nothing fit, and wakes where nothing could be read, apart.

**Why values only, digits out and a raw count.** The slices' keys (`changesPerception`, `heardChats`, `characterSummaries`)
are the vessel's vocabulary and are the same in every frame, so scoring them would fit any line that happens to use the word to
every wake; the values carry what happened. A digit-only token is a count, a position or a time, which says nothing of what a
line is about and would match any line that quotes a number. The score is the raw count of shared tokens, the goal row's, so
the two rows rank one store by one rule; a normalised score for the wake alone would be a second rule to keep in step, and the
bias of a raw overlap toward long lines (rb-1249) is the bias the goal row already has. The limits are documented in the
convention: a name that appears only as a key is missed, and a word the vessel itself uses as a value (`kind` is one, and
`change` is the commonest) can fit a line that happens to use it.

**Why nothing that was read is written.** A perception is evidence about a moment and never a belief
(`.claude/rules/perception-reaction.md` rule 5), and a whisper is private to the one it was said to (rule 7). The loop reads
the frame to choose among lines the Mind already kept; what comes out of the read is a set of tokens that becomes a score and
is dropped. The row carries the Mind's own earlier line, the diary carries ids and a fixed phrase, and stderr carries a fixed
phrase and the exception's type, because an exception's message can quote the file. A whisper is read like any other text: its
words are exactly what tells which earlier lesson bears on it, the line recalled is the Mind's own and not the whisper's, and
what rule 7 forbids is the whisper's text in a say or a shout, which nothing here is. The test that holds this stages a
whisper with a sentinel word no kept line holds and searches the row, the diary, stderr and every file under the Mind's tree
for it, and checks that the recall still followed the whisper's other words, so the frame was read and not skipped.

**Why the push switch stops the read.** With `recall_push: off` the arm is one whose Mind is shown no lesson (g-391-122);
reading the frame would be work done for nothing. The store is still read for `store_has`, as before.

## Why the recall push has a switch

The proof that a Mind uses what it learned at the moment it acts (asp-391, outcome oc-001, tree node
`one-body-organic-use-levers`) counts a lesson the harness puts in front of the Mind at the decision turn as SHOWN.
While the push is on, a lesson that fits the goal's title is SHOWN at nearly every pick, so no unshown decision point
can occur and the organic rung cannot be reached. One profile key (`recall_push`), read where the rows are built, is the whole change
(g-391-122): there is no second code path to keep in step with the first.

**Why off omits the field and never prints `recall: []`.** A row with an empty field is a row the Mind can tell from
today's, and the switch would show itself. Leaving the field out makes the row the one a goal that fits nothing
already gets, so the arm does not announce itself in the row's shape. For the same reason the skill never names the
switch, and the first context's kept lines go with it: they are the same lessons, shown at the first decision
instead of at a pick.

**Why absent is on, and a value not understood is on too.** Every Mind that exists has no key, and today's
behaviour is the default. A typo (`of`) that turned the push off would run an arm the owner never set, and one that
stopped the loop would cost a billed run. So it reads as on, says so on stderr, and the diary line carries the note,
where the run's evidence is read. A profile that cannot be read follows the same rule, and a profile a Mind has not
got reads as the key being absent.

**Why the value is written to the diary, for both arms.** The harvest reads a run's evidence, and a missing line cannot
tell a key that was never set from a writer that failed. One line per run, `on` included, makes each arm leave a
positive record. The key is read at every call, so a mid-run edit writes a second line instead of leaving the first
to mislabel the rows after it. The line sits in the loop's own diary family (a `character-loop: ` prefix and a JSON
body with `push_on`, the name g-391-124's per-row rows use), the learn step does not count it as the Mind doing
something, and what was written rides the state file the keep step already keeps for the run.

**Why consolidate and reflect stay.** The `consolidate` row is the step that keeps lessons for good, and a Mind
cannot judge a line it is not shown: switching it off would switch off the learning the proof measures. The
`reflect` ask is a fixed text with no lesson in it. Both are recorded in the convention, for the proof's definition
of SHOWN (g-391-118) to classify.

## Why every goal and wake row leaves a diary row

The proof that a Mind uses what it learned at the moment it acts (asp-391; tree nodes `one-body-continuity-proof-use-prereg-v5`
and `one-body-organic-use-levers`) is graded from a run's log, never from what the Mind says it did. Two facts at each
decision point cannot be recovered afterwards from the text the Mind was given: which lessons the push put in front of it,
because the `recall` entries carry no id, and which lessons the store held at that moment. Only this loop knows both when it
builds the row, so the loop writes them down then (g-391-124).

**Why the loop writes it and the Mind does not.** A line the Mind writes about its own recall is an account, and the grading
rule takes the pool from the row's fields and the logged input, never from a mention (g-391-120, outcome 3). A row written by
code before the delivery is printed cannot be forgotten, softened or turned into a story, and it costs the Mind nothing: the
Mind is not told the row exists (the skill never names it), for the same reason the skill never names the switch.

**Why the ids go in the diary row and not in the row handed out.** An id in the delivered `recall` entry would change what the
Mind is shown, and a measured Mind must be shown exactly what an unmeasured one is (tree node `one-mind-layer-lines`: nothing new
enters a frame because a proof wants it). The diary row holds ids and counts, never the text of a line: it is bookkeeping about
the store, so the Mind cannot take it for one of its own beliefs (`.claude/rules/perception-reaction.md` rule 5).

**Why the row is written before the delivery.** A write after the print could be lost to the caller's timeout and a failure
before it is still only a line on stderr, because the diary never stops the loop. The 10 s the write can take sits inside the
call's budget: 500 s of wait + 15 + 10 = 525 s, below the 585 s of the error chain.

**Why `store_has` is read when the push is off.** The proof's subject arm runs with the push off, and its storage check (a lesson
row must be in the store before the point, by id) must still be answered for each of its points. A row that recorded the store
only when it pushed would leave exactly the arm that needs it with nothing.

**Why `called` is a list, `[]` when the Mind made no call, and `unknown` only when the calls cannot be read.** Before the Mind
had a verb of its own the loop could not see a lookup, and an empty list would have read as "the Mind looked nothing up", a
measured zero where nothing was measured, so the row said `unknown` and the reader counted it apart (g-391-124). Now every lookup
that goes through the verb is kept ("Why the Mind looks up its own lessons", below), so `[]` is a count: no call to the verb since
the last row, which is all it claims. A lookup made another way is not seen, and the convention says so. `unknown` is left for the
one case the loop cannot count, a state that holds something that is not a list of calls, and the reader still reports it as a
count of its own, so a damaged file never passes for a Mind that asked nothing.

**Why the turn is counted in the loop, in a file of its own.** The reader needs each row's turn to equal the turn the harness's
counter gives the delivery in the transcript, and a real transcript carries no turn of its own: a counter kept at the one place
every delivery passes is the way to make the two agree. It rises at the deliveries (`goal`, `woke`, `consolidate`, `learn`, the first
context) and at compactions, as the control's SPEC states it (tree node `one-body-continuity-proof-use-prereg-v5`, board
`msg-20261212-022645-echo-199`), so a `wait` takes none. It is a file of its own because the keep step's state file is asserted
whole by its tests and read by its code, and a counter that shared it would make every change to the keep step a change to the
counter. It is counted before the row is written, so a diary that fails leaves a gap in the log and never a shifted turn after it.

**Why compactions come from the placement log.** The loop has no hook that runs when the context is compacted. The PreCompact hook
already appends one row per compaction to the agent's session directory (g-353-144), and the served harness fires it (rb-11496), so
counting its rows since the run began adds no writer. The limits are recorded and not hidden: a harness that fires no PreCompact
leaves `last_compaction_turn` `null`, and a compaction of another session of the same agent during the run counts too (a character
is one process, so the second case is not expected).

**Why `bytes_added` is the difference of two printed lines.** Cost is what the push added to the row the Mind reads. The row is
rendered once with the field and once without it, both through the one function that prints (`_decision_text`), and the
difference is taken in UTF-8 bytes, so a line with an accent counts by its bytes and the figure cannot drift from what was printed.

**Why a row the parser would refuse is never written.** The reader treats a line that opens with the prefix and cannot be parsed as
an error and never skips it: a quiet skip reads as no rows, a confident zero. So each field is built from a typed value, a goal
with no id writes no row, and a test runs the real parser over a wake, a goal, a push-off goal and a goal with a note.

## Why the Mind looks up its own lessons

The push puts a lesson in front of the Mind at the pick or the wake, chosen by the loop from the goal's title or from what was
delivered. It cannot put in front of the Mind a lesson that neither names: the question the Mind has halfway through a goal, or
the thing a wake did not carry. The proof that a Mind uses what it learned at the moment it acts (asp-391) needs that other half
as well, because a decision point at which the Mind went and got a lesson itself, with nothing pushed, is the plainest use there
is, and a Mind with no verb for it cannot make one (g-391-119, item (a): a verb the Mind calls with its own words).

**Why a verb of this loop's own, and not the body verb's `log` or `past`.** Those read the vessel's body log, the record of what
the body did and perceived, and the owner's ceiling counts them (`recall_ceiling_per_hour`). The lessons are in this Mind's
reasoning bank and tree, which only this loop's code reads, and a call there is a different act with a different cost. That cost,
per call, is what the proof reports for a Mind-called recall, so the call must be one the loop can see and measure: a lookup the
Mind makes any other way leaves no row.

**Why it answers whatever the switch says.** `recall_push` exists so that the proof's subject arm has decision points at which
the Mind is shown no lesson (g-391-122). A verb that went dark with the switch would take from that arm the one way a Mind can
reach a lesson by itself, and the arm would measure the absence of a verb and not the absence of a push. The verb also uses the
row's own scorer and limit (`_recall_fit`, three entries, best fit first): one rule for what the push shows and what a call shows,
so the two compare, and no second scorer to keep in step (rb-512, guard-2676).

**Why the Mind is free to use it or not, and the skill carries no lesson.** A line that told the Mind to look something up at
every goal would be a step a model can skip with nothing to catch the skip (guard-399), and what the proof then measured would be
the following of an instruction and not the use of a lesson. The skill says in one line that the verb exists and how it is
called, says "Yours to use or not", and names no lesson and no switch. A test holds that no sentence the store keeps as a lesson
is in the file (g-391-119, outcome 2), and that what the skill says the verb answers with is the key the verb prints (rb-101559).

**Why the next row lists a call, and a call is read at its own turn.** This loop writes a row before it hands the row out, so
the earliest row that can list a call is the next one, and by then the counter has moved on. Reading the call at the row that
lists it would put the lookup at a decision point it was not made at. So the call is kept with the turn the counter stood on when
the Mind made it, and the reader reads it there. The verb never takes a turn itself: the counter rises at deliveries and at
compactions, and a lookup in the middle of a step is neither. A compaction is counted by the next row and not when the hook
logs it, so the stamp counts the compactions logged since the last count as that row will: a call made after one is kept at the
turn the compaction took and not one turn early, where a reader that matches it to the turn of its answer found nothing
(g-391-189, case X2 of the independent read g-391-188).

**Why the calls leave the file only after the row landed, and why a call has no diary line of its own.** A row the diary refused
leaves its calls for the next row, so a failed write loses nothing the Mind did, and the audit of every exit of the `called`
writer (listed, not listed, unreadable) is the test list (rb-101992). The reader takes a run's calls from the rows' `called` and
from nowhere else (g-391-124), so a line of the verb's own would be a second format for it to learn and to reconcile with the
rows.

**Why tokens are estimates and the latency is measured.** The verb is a plain script run by a Bash call: it cannot see the
model's usage and it has no tokenizer. What it knows exactly is the characters it was given, the characters it printed and the
time it took. So `tokens_in` and `tokens_out` are those characters divided by 4 and rounded up (one constant,
`RECALL_CHARS_PER_TOKEN`), the convention calls them estimates, and they leave out the command line and the tool's framing around
the call; a cost reported for a Mind-called recall says so. `latency_ms` is the lookup's own time, taken before the call is
written, because the time to keep a note is not the time to look. A call with no number for a field is left out of that field's
mean, and is never counted as zero.

**Why a call is not written over earlier calls that cannot be read.** The next row says `unknown` when the file cannot be read
as calls, and the file starts over after that row. A call written over such a file would either lose the evidence that the row
is about to report as unreadable or mend it into a readable file that hides the loss. So the new call is not kept, stderr says
so, and the next row says `unknown` once. The lookup still answers: the lookup is the Mind's, and the record is the loop's.

**Why the verb refuses with a state and keeps nothing.** A call that did not look (no agent, no words, a backend that is not
local, a store that cannot be read) is not a lookup, and counting it would make `called` a count of failures as well. It exits 3
as `not-sent` does, with a state of its own (`not-looked-up`), so the Mind can tell it from a crash and from an empty answer.

**Why nothing the Mind did not type reaches the answer.** The verb reads no delivered frame and no body note: its input is the
words typed and the stores the Mind itself keeps. alpha's finding on the body's own recall slice (a whispered detail handed to a
Mind with no channel label; board `msg-20261211-163720-alpha-563`) is about that slice and does not apply here: nothing a person
said is searched with, and what comes back is the Mind's own earlier line. What no code can check is the Mind pasting a
perception's words into its query. The skill says to use its own words, and the words are kept as typed in the row, which is the
same limit the kept line has (`.claude/rules/perception-reaction.md` rules 5 and 7). A test stages a whisper with sentinel words
and shows that none reaches the answer, the state or any file the verb writes.

## Why the recall reads the Mind's whole knowledge

The recall step and the Mind's own verb searched two stores: the lines the Mind kept and the lessons it kept for good. A
Mind's world holds more than those: the nodes of its tree, its guardrails and its conventions, and a fit in any of them is
as much something the Mind knows as a kept line is. A recall that never looks there leaves the Mind to meet them by chance.
g-391-125 asked for a bounded, relevance-ranked lookup over all three, used by the verb of g-391-119 and, behind the push
switch, by the pushed recall.

**Why all three are searched: what a game-character Mind's world carries (outcome 1 of g-391-125).** The bare seed
(`init-world.sh` run into an empty directory) carries none of them: no guardrail, no convention, no reasoning-bank row, and
a tree of one root and four empty first-level nodes. A Mind is not born from the bare seed. Its birth recipe, which lives
with the vessel's provisioning outside this repository, plants one read-side guardrail (a mind perceives its environment and
does not read it) and copies the two character hook-slot conventions into its conventions directory; the knowledge packs and
the Mind's own note scripts add tree nodes, guardrails and lessons from then on. The continuity census of a demo character
and of its control reads one guardrail and four tree nodes at every reading. So the world carries guardrails and conventions
from birth, in small numbers, and no part of the build is "not applicable". The paths, the counts and the readings are in
the g-391-125 closure narrative.

**Why not `retrieve.sh` or the daemon's retrieval endpoint, which the goal's text names as the thing to reuse.** The call
was measured before the choice was made. `retrieve.sh --category "<five words>" --depth shallow --read-only` took 3.63 s
wall on a warm daemon and printed 9,223 bytes for words that fit nothing in the world it ran against. A row is handed out at every goal and every wake,
and the proof reports what a row costs (`bytes_added`) and what a Mind-called recall costs per call (g-391-124, g-391-119):
3.6 s on each would be a cost the push adds to the thing being measured, and a
nine-kilobyte answer does not fit a field capped at three lines of 200 characters. The loop's contract for the recall is
plain code, no model call and no daemon call, with one scorer for the push and the verb (rb-512, guard-2676). So the build
reads the Mind's own stores directly, as the loop already reads its kept lines and its tree, and every source goes through
`_recall_fit`. That departs from the goal's "reuse" and is logged on the decisions board.

**Why one pool, one scorer and one cap, and what that costs.** A kept line, a lesson, a tree node, a guardrail and a
convention compete in the one pool of `_recall_fit`, under its one scorer (the count of shared tokens, ties newest first)
and its one cap (`RECALL_MAX_LINES` lines of at most `LEARN_MAX_CHARS` characters). So a row grows by no more than it grew
by before, the best three fits show whatever their kind, and the row and the verb read the same candidates (`_wider`),
because a parity claim is about the input and not only the matcher (rb-11405). Two scorers would rank on two scales, and a
slot kept for each kind would show a guardrail that shares one word while a kept line that shares four sits below the cap.
The price is displacement: a wider entry can take the place of a kept line, so a world that holds a better fit shows fewer
of the Mind's own lines. The displaced line is still in the store, and the verb finds it when the Mind's words fit it. A
text two sources hold shows once, as the kept line, because the kept line carries the world and the id the proof reads.

**Why an entry is scored on what the row shows, and why the floor is one word.** A guardrail's rule can run to hundreds of
characters (the planted one is 782). Scored whole, it would win a place on a word the row then cuts off at 200 characters,
and the Mind would be handed a line that does not show why it fits. The text is collapsed and cut before it is scored, so a
place is won by words the Mind can read. The floor stays what it was for kept lines, one shared token: a floor of two would
also drop a guardrail that fits a two-word title.

**Why a convention reads as its first heading and first paragraph, and a node as its summary.** The top of a convention says
what it is for and the rest is procedure, so its first `CONVENTION_HEAD_BYTES` bytes, of at most `WIDER_MAX_FILES` files,
bound the read and carry what a fit should rest on. The paragraph and not the first line, because the real conventions are
hard-wrapped and a line is half a sentence (read on the two character templates a Mind's birth recipe installs). A tree node
carries a one-line `summary` by its schema, which is what the tree's own index shows.

**Why the routing nodes and the lessons branch are left out of the tree read.** The root and the first-level nodes of a tree
say only what their branch is for (in a new Mind each reads that it is empty and will grow), so each would fit any goal that
shares one of its generic words, and none is knowledge. `TREE_MIN_DEPTH` is 2, the first depth that holds knowledge; a node
with no `depth` is read. The lessons are searched already, as lessons, with the reasoning-bank id of a promoted one: read
again as nodes they would show twice under two ids.

**Why the ids go in `pushed` and `hit_ids` and not in `store_has`.** The row records what its `recall` field carried, in
order, by the id each entry came with: a reasoning-bank id, a guardrail's id, a node's key or a conventions file's name.
`store_has` stays the lessons the store holds, read whether or not the push is on, because the storage check asks whether
the lesson was there to be shown, and a list of every guardrail and convention at every row would make the row as large as
the world. Two limits follow, and they are stated here and not fixed. A node outside the lessons is named by its bare key,
so one whose key equals a lesson's id (a lesson's key starts with `lesson-` and its id is the key without it) would read as
that lesson in `pushed`; the proof's reader then counts the point SHOWN, which takes it out of the organic count and adds
nothing to it. And a reader that counts rows by a non-empty `pushed` (`recall-row-reader.py`: "rows at which the loop put at
least one lesson in front of the Mind") now also counts a row whose only entries are wider ones; intersecting `pushed` with
`store_has` tells them apart. That reader is the world's and outside this change; the item is relayed for filing.

**Why the proof's classification is unchanged.** The pre-registration classifies the channel and not the kind of entry: the
goal and wake `recall` field that the loop attaches is SHOWN, and a recall the Mind itself calls is the SELF-RECALLED rung,
never pooled (tree nodes `one-body-continuity-proof-use-prereg-v4` and `-v5`, section B). The wider entries ride the same
field and the same verb, so what the push surfaces from the tree, the guardrails and the conventions is SHOWN as a lesson
is, and what the Mind finds there with its own words is SELF-RECALLED. Nothing in the pre-registration changes, and the ids
tell a reader which entry it was.

**Why the reads are bounded, and what an empty answer says.** A row cannot wait on an unbounded world (the bounded-scripts
section below), so the guardrails are read from the newest `STORE_TAIL_BYTES` of the file as the reasoning bank is, a
convention from its first `CONVENTION_HEAD_BYTES`, and the directory from its first `WIDER_MAX_FILES` names. A capped read
must not pass for the whole (rb-101336), so the convention says the bounds out loud: no fit means no fit in what was read.

**Why each store is read on its own.** A guardrails file that cannot be read must not cost the Mind its kept lines, its
lessons or its conventions: recall never stops the loop. Each store has its own `try`, the loop names the one that failed on
stderr in words of its own (the exception's type and message, as it does for the bank and the tree) and goes on, and tests plant the fault in
the guardrails, in the conventions and in the tree and still find the others.

**What the build claims and what it does not.** The scorer is lexical. A token search is keyed on the words it is given and
has a recall ceiling (guard-4981), and a positive control whose query shares a token with its target proves only the lexical
channel (guard-6079). So what the build shows is narrow: when the Mind's words and an entry's words overlap, the entry is
found, ranked with the Mind's own lines and held inside the cap, and an entry that shares no word with the goal is absent
(the tests plant both). Whether a shown entry changes what the Mind does is the proof's question (asp-391), and not this
build's.

**What it costs, measured (2026-12-12).** On a world made as the birth recipe makes one (one guardrail with the planted
782-character rule, the two character conventions, a small tree with three lessons and six more nodes, and twelve kept
lines), medians of 200 calls in one process, before and after this change:

| Call | Before | After | Bytes before -> after |
|---|---|---|---|
| verb, "environment perceive world" | 8.28 ms | 8.96 ms | answer 15 -> 298 |
| verb, "pump glade sluice frost" | 9.49 ms | 11.00 ms | answer 409 -> 475 |
| verb, "goal execution step context" | 10.93 ms | 11.94 ms | answer 15 -> 604 |
| goal row, "Find out what is in my environment" | 7.35 ms | 7.92 ms | row +0 -> +297 |
| goal row, "Water the glade pump before the next leg" | 7.38 ms | 7.49 ms | row +394 -> +460 |
| goal row, "Plan the next goal execution step" | 7.22 ms | 7.50 ms | row +0 -> +603 |

In a fresh process, which is what a Bash call to `character-recall.sh` is, the median of 15 calls was 83.1 and 83.3 ms
before and 83.9 and 83.5 ms after for two sets of words: the interpreter and its imports are the call, and the difference
sits inside the spread (82 to 87 ms). The answers were 15 and 307 bytes before and 298 and 491 after. The worst case is the
world this repository's own agents keep (2,985 tree nodes, a 3.7 MB tree file, 356 guardrails, 149 conventions), read in
place and never written: a verb call took 4.42 to 4.53 s before and 4.48 to 4.58 s after (two calls each), because parsing
the tree is 4.39 s of it and the lessons already paid that. The three wider stores added 29.5 ms after the parse, for 3,485
candidates, and a goal row grew by at most 928 bytes, which is the cap of three lines.

The same readings show what a world that large does to precision. The three goal titles each drew three wider entries, at a
score of 2 or 3, where the old recall drew none; the words they shared were as generic as `environment`, `goal`, `step`,
`plan`, `before` and `next`, and the digit groups of the goal's own id (`001`, `01`), which the scorer has always counted as
tokens. So at that size the push is noisy, because the floor is one shared word. A Mind's world is a few entries today. If
it grows toward that size, a floor or a weight by how rare a word is belongs in the one scorer all the sources share, and
not in a rule per kind; the item is relayed for filing.

## Why every script the loop runs is bounded, with files and not pipes

A hung script ends the call only if something ends it. The record and the diary line had no timeout,
so a daemon that stopped answering in the middle of a write held the Mind's call until the harness
killed it, and the Mind could not tell what had landed. Each script now has a cap: 15 s for the daemon
check, 75 s for the goal write, 10 s for the diary line. The write's cap is derived, not chosen: the
write runs with `RT_CURL_TIMEOUT` cut to 45 s from the framework's 90 s, so a request that gets no
reply ends the wrapper itself (reported as unknown, never resent), and the cap is that window plus
30 s of headroom, so it never kills a request still inside its own window and only catches a wrapper
that hangs (guard-918: a fixed short cap raises mid-request, crashes the caller and drops the write
silently). The sums fit the calls: `next` is 500 s of wait + 15 + 60 + 10 = 585 s inside its 600 s
call. `record` was 75 + 10 = 85 s inside the Mind's default 120 s; a proven `done` is now
45 + 75 + 75 + 10 = 205 s, so the skill gives every record call 600 s ("Why done waits for the body's
proof").

The scripts run with temp files for stdin and output, never pipes. `subprocess.run(timeout=)` kills
the child at the cap and then waits for the pipes to close; an orphaned grandchild that inherited a
pipe keeps it open, and on Windows that wait never ends, so a timeout over a pipe fires on some
boxes and not on others (rb-101179, guard-4375). A temp file has no reader to wait for. The same
reasoning keeps the wait's own output on DEVNULL.

## Why the wrapper prints the error row, and the loop writes its own diary line

`decide()` catches what `_decide()` raises, but a failure before it (an import error, no `python3`, a
path the shell wrote in a form `python.exe` cannot open) ended in a traceback and no `next`. The skill
had no row for that, and a Mind that reads a traceback runs the command again at once: the spin the
60 s pause exists to prevent. Python cannot be relied on to print the row, so `character-next.sh` is
not an `exec`. It runs python and passes through any decision row python printed, because python's own
error rows have already paused and written their diary line and the wrapper adds neither. When no row
comes back it pauses, writes the diary line and prints the row itself. The test is the row's presence,
not the exit code: python's error rows exit 1 and still pass through, while the first context, which is
text, is proven by exit 0. `set -e` is off for the same reason: a failing `source` or a missing
interpreter must reach the handler, not abort before it.

The diary line used to be the Mind's job: the skill had it run an `echo` of JSON around the error text.
The loop's own error text carries an apostrophe ("queue's directory") and, on Windows, paths with
backslashes, so the single-quoted shell string or the JSON broke on exactly the errors the line was
meant to keep, and the one error trail this profile has was lost in its common cases. The loop now
writes the line itself, in code, handing the JSON to the diary script on stdin, so no quoting is
composed by a model. The Mind's row for `error` shrinks to "run next again". The skill's perception
template has the same shape, a single-quoted echo around the Mind's own text; it is left as written
here because it is the Mind's text and not the loop's, and the fragility is recorded for follow-up.

## Why an interval too large for a date reads as never due

`_add_hours(last, interval)` returns None when the sum has no date: 7e7 h is about 8,000 years, past
the year 9999, and 1e9 h and infinity are larger. The picker read that None as "or now", so the goal
was due on every call, and after each record it was due again and ran back to back. The fleet's
selector reads the same goal the other way: `hours_since(lastAchievedAt) < interval` is true for any
real age, so it holds the goal for good. The picker now returns never due for an overflowing sum,
the selector's reading and the safe one for a loop whose act is in the world: a mistyped interval
costs a goal that waits, not one that fires every second. Two alternatives were turned down. Refusing
non-finite and over-100-year intervals when the interval is read needs a message channel the picker
does not have for one record (its rule is that one bad record costs one record), and clamping would
invent an interval nobody wrote. An interval of 876,000 h, just under a century, still schedules as
it did.

## Why body_skill and urgent_kinds come from profile.yaml

The framework must not name a vessel's body tool or its path; the vessel plants its body skill
and knows where it is. One key naming that file lets the first context quote the skill's own
one-line description (which names the exact tool path and verbs, rb-13052) without the
framework knowing either. If the seed bundle later carries these values elsewhere, only the two
readers in `character-loop.py` move.

## Why the loop shows the recall ceiling and does not count it

The Mind runs the body verb itself, between its goals and inside them, so only the verb sees every
read: a count kept by the loop would miss any read made outside a loop step. So the vessel counts
and refuses, and the loop only tells the Mind the number it lives under.

A goal's floor is shown and never forced, because forcing a read would have code choose what the Mind
looks at. The owner sets the ceiling, the task asks for a floor, and the Mind decides inside both
(g-391-80, g-391-91).

## Why the loop's own looks ask for one entry a call

The ceiling is on the Mind's recalls, and the tool cannot tell who asks. In run 5 of g-391-337 the
one loop's own checks (the park and the waits, once and more a pass) used most of the 150 reads an
hour. At minute 36.7 the Mind asked its log what its last act had become and was refused, on a loop
that had asked it for that very line (g-391-386). The tool leaves one form out of the count, the one
entry after a known place (`--since`, `--log-id`, `--max 1`): it was made for the proof of a `done`,
which is the loop's own question too. So every look of the loop's asks in that form and remembers how
far it has read, and a look at a log with nothing new costs one call of well under a tenth of a second.

Each kind has its own place in the log. The first look of a run comes before its first aspire, which
has two minutes, and `health` entries are few (a change of band, a death, a return), while one body
can hold a hundred own goal entries: those are read when a wait or a citation first needs them. A page
of 200 as the fallback would be quicker there and would count again, on the box whose log is longest.

What the memory may say is bounded by what the log still holds. The log drops its oldest entries, a
citation of a dropped one is refused, and a refused record is an error the loop led the Mind into, so
the oldest own goal entry is asked for again before any is named. The body's state is not checked that
way: a death does not stop being true because its entry was dropped, and a return is a newer entry.

Turned down: raising the ceiling, which is the owner's number for the Mind; asking without the Mind's
name, or past the tool, which would hide the loop's reads from the tool's own record; and a mark for the
loop's reads in the tool, which is the cleaner way and needs a new version of the vessel's scripts.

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
What does not come back by itself is what the Mind kept: a run's first context is printed once, and in
the fourth judged run (2026-12-23) the small loop had its kept lines at the start and none after its
compaction. So the banner carries them, through the loop's own reader and `recall_push`, and a run
that measures a Mind without lessons still sees none.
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

## Why the loop reads agent-state and the hook cancels the wake-up

The failure: on the served harness every refused turn end leaves a 600 s sentinel wake-up held on
the session (the stop hook prints it with each refusal; a stalled veto arms one too). It clears
only by firing or by a cancel. The one cancel on a character's stop path was graceful-stop D7.05, a
prose step nothing checks and that a stop which outruns the served grace never reaches. The held
sentinel then fires after the stop, on an idle beat inside the grace or after the process restarts
and reopens the same session, and resolves to `Skill('character-loop')`. The loop used to read only
`stop-requested` and `stop-loop`, and a finished stop has deleted both (D3, D6), so
character-next.sh found nothing against handing out goals and a stopped character ran them: spending
the member's budget and acting in the world. `agent-state`, which reads `IDLE`, was read by no one on
this loop. The chain was read in code by the owner seat on 2026-11-17 (g-374-2371), not observed
live; the same class as rb-10388, a stop undone by wake-ups that enter a loop whose start gate does
not read the stop.

The gate reads `agent-state` because it is the durable record of "am I supposed to be running", the
question the fleet loop's Phase -1.5 already answers from it. A signal the stop deletes cannot answer
it after the stop (rb-7328: branch on the record that survives, not on a signal a later step
removes). The record has two writers on this path, `/start` (`IDLE` to `RUNNING`, before the hand-off
marker names `Skill(character-loop)`, so a started Mind is never idle) and the stop (`RUNNING` to
`IDLE` at D1); the recovery and vessel writers only demote. It is a script that decides, at the point
the loop starts (rb-11596), so nothing depends on the model remembering a sentence.

The order is stop, then idle, then goals. A signal raised while the state already reads `IDLE` is a
graceful stop interrupted after D1, which sets `IDLE` before D2 sets `stop-loop`. Answering `idle`
there would cancel the wake-up and strand D3 to D7, while `stop` lets `Skill(aspirations-graceful-stop)`
finish them. The state is read again after the wait because the wait runs up to 500 s and a whole
stop fits inside it: a first read taken before the sleep would hand out a goal to a Mind that was
stopped during it.

An unreadable state file is an `error`, not `idle`. `idle` cancels the wake-up and ends the turn, so
on a live Mind a failed read would end its loop; a failed read says nothing about the Mind. Only an
absent file is a fact (`UNINITIALIZED`, the reading `session-state-get.sh` gives), and every other
failure takes the error path, one call a minute, as any other fault in the call does.

The residual is named, not closed. A stop that died before D1 leaves `agent-state` at `RUNNING`.
While its signed `stop-requested` stands the loop answers `stop`; once a restart retires an expired
signed stop, nothing on disk distinguishes that Mind from a live one. Closing it takes a record
`/stop` writes before it can fail, which is a change to `/stop`.

The hook cancels as well because the skill's `idle` row is a step the model has to run, the same kind
of step as D7.05, and nothing checks it. The stop hook is the one process that knows, at the last
moment before the prompt, that this Mind's turn ends stopped, and it already prints the same cancel
for a closed worker Body, so the cancel is made where it is known rather than asked of the model
(rb-9726: one JSON document on stdout). The two layers fail separately: the hook removes the cause,
and the `idle` row refuses the entry when a wake-up fires anyway (a harness that ignores the key,
a hook that did not run, a wake-up armed after the last exit). Only the three stopped exits
(`no-runner`, `not-running`, `stop-loop`) cancel, because every other ALLOW exit means the Mind is
still running and a cancel there would take the net from a live loop. Only a game-character profile
cancels: a fleet Mind's exits print nothing, as they did, and extending the cancel to them is a
separate change.

## Why a Mind parks while its body is dead

A dead body's Mind spent about what it spends alive: body-down was one urgent wake, and then the goals kept coming
due (an aspire's proof wait ends after 30 minutes and the goal is due again), the line to keep was asked every 20
minutes and the lessons once a run, for as long as the corpse was kept. Nothing it did reached a body. The owner
chose on 2026-12-15 that the Mind stops itself and starts again when the body comes back, with the engine's pause
(PR 1440) kept as the backstop for a Mind that does not.

The park is a wait, not a stop. A stopped Mind needs something outside it to start it again and loses the thought it
had in flight, and its restart costs a first turn that rereads its state. A parked Mind holds everything, costs one
small wait row per 500 s, and its next wake (the respawn's urgent `life`) is answered at once. That is also why the
grace is short: parking loses nothing that a quick respawn would rebuild, and 2 minutes leave the Mind time to answer
its urgent `body-down` before it parks. The 2 minutes sit under the engine's 5, so the Mind parks itself before the
engine refuses its turns.

The body log, not the urgent queue, says whether the body is dead: the queue is consumed by the harness and a reader
that missed an entry would keep a dead body's Mind running. `health` is read, not `body-down`, because a stuck body
raises `body-down` too and a stuck body is alive. The read fails open: a log that cannot be read leaves the Mind
running, as it ran before the park, because parking a live Mind is the worse error. The saved moment is read only on
`no_body`, so a body that ended and whose log is gone stays parked, and a Mind that boots before its body attaches is
not parked for a death it never saw. The file is keyed by run like its siblings, so a new run does not inherit the
last run's death. One failed read while parked hands out goals for that call: that is the fail-open choice, and the
engine's pause is the backstop.

Known limits: a body revived in place writes a plain `health` `event: back`, not an urgent entry, so the park ends at
the next call, up to 500 s later. A body that ends while alive, and whose log is gone before the next call reads its
`end`, is not parked. A wake for anything else while parked (a line heard by the corpse) is handed over as usual.

## What the fleet loop does that this loop does not

A new orchestrator silently misses every protection keyed on a phase it never runs (rb-6947),
so the sweep was done. Still on: the heartbeat, ticked by the Bash hook at tool-call cadence
(bash-agent-inject.py `_maybe_tick_heartbeat`), and no wait runs past 500 s; crash recovery
skips compaction and resume (recovery-gate.sh's source gate), so a running Mind is not demoted
mid-run; the deadman wake-up, carried by the stop hook's block output. Off: iteration-close and
everything only it calls, among them the iteration push and `agent-watchdog --tick`. The plan
asks for a light record (S.4); the one line it keeps is "Why the loop asks for one line to keep".
If a character Mind ever needs one of those, call it from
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
- rb-10388 — a stop undone by wake-ups entering a loop whose start gate does not read it
- rb-7328, rb-11596 — branch on the durable state record, in a script, at the point the loop starts
- rb-9726 — a hook's wakeup cancel is one JSON document on stdout
- `.claude/skills/aspirations-graceful-stop/SKILL.md` D3, D6, D7.05 — what the stop deletes and cancels
- `.claude/skills/aspirations/SKILL.md` Phase -1.5 — the fleet loop's state gate
- guard-6649, guard-4540 — interruptible-sleep's debounce and signal consumption
- guard-3626, guard-4876 — update-goal replaces the field it writes
- rb-13052 — naming the tool, the exact path and "once" yields the aspire
- rb-12833 — a goal's `source` is its queue
- rb-101179, guard-4375 — a timed-out subprocess holding a pipe can hang on Windows; a captured
  pipe makes the timeout decorative there
- rb-8935 — a retry-preserving write order loops when the preserved step is the one refused (a
  goal the record cannot back off is offered again at once)
- rb-11633, guard-7374, g-115-8129 — re-send only what provably did not apply; a timed-out write
  can still land later
- g-115-8502 — `complete_not_persisted`: a completion that landed and answered an error, and a
  recurring goal's counts advance again on each resend
- guard-918 — a write's wall-clock cap is its request window plus headroom, never a short fixed cap
- guard-5430 — an intended failure gets a dedicated exit code, since 1 is a crash and 2 is usage
- g-391-40, g-374-2964 — a character's Mind kept nothing from a visit, and its journal stayed empty
- `.claude/rules/perception-reaction.md` rules 5 and 7 — what a kept line must never be
- g-391-123, rb-12816, rb-1249 — a wake recalls what fits what was delivered, scored by the goal row's own count; a selector that
  recites the newest displaces the line that bears on the moment, and a raw overlap favors long lines
- `observation-received-hook.sh`, `interruptible-sleep.sh` — the hook raises a bare signal and the sleep consumes it, so neither
  carries the frame a wake recalls against
- g-115-9350 — the loop-exhaustion fence reads waiting as a stall (fleet and character)
- g-115-3150 — a past deferred_until must not clear a defer_reason (the fleet's rule, copied)
- guard-5957 — a hold nothing clears is a permanent wedge
- g-115-1344, `core/scripts/dependency-cycle-check.py` — the fleet holds a live prerequisite
  whatever its age, and reports a dependency ring without breaking it
- rb-12192 — a claim's age is not its holder's pulse
- rb-11405 — a parity claim covers the inputs, not only the rule
- guard-374 — a new signal file under the session directory is a change in three places
- guard-161 — a wrapper that hands paths to python3 sources `_platform.sh`
- rb-1131 — `MSYS_NO_PATHCONV=1` and a nested `bash` call in a `$(...)` subshell
- g-374-2370 — the fix of findings 3, 4 and 5 of the fresh-eyes review of PR #12
- `.claude/skills/character-loop/SKILL.md` — the loop as the Mind reads it
- `core/scripts/gates/closure_would_block.py`, `core/scripts/closure-would-block-report.py` — the
  report-only close check and the counter that counts this loop's closes apart
- `core/scripts/body-log-read.py` — the body-log/v0 reader whose verb and answer patterns the record
  copies (a test pins them)
- g-391-124, g-391-120, g-391-119, g-391-122 — the decision-point row, its parser and reader, the Mind's own recall verb that
  fills `called`, and the switch whose value the row records
- guard-2527 — a recorder write is only a record if a consumer reads that slot
- rb-7380 — measure from the mechanism's own script-emitted log, not from a marker the model writes
- guard-342 — a new diary line takes an existing entry type (`observation`)
