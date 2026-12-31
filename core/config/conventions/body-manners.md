# Body Manners (what the one loop does for a Mind that has a body)

The one loop is the fleet's loop: `/aspirations`, run by every Mind. A game Mind adds one thing to it, a body: the
vessel's verb at `<workspace>/../bin/body.sh`. The small game-character loop (`character-loop.py`, contract
`character-loop.md`) had a handful of manners for that case. This page is the keep-or-retire list for them, with the
evidence for each decision, and the contract of the ones the one loop keeps. Code: `core/scripts/body_manners.py`
(wrapper `body-manners.sh`). Tests: `core/scripts/tests/test_body_manners.py`. Built for g-391-336. The small loop is
deleted at g-391-339 (section 7). Until then it gets no behaviour the one loop lacks (guard-8093@ayoai-mind), so a
manner both loops need lives in this module and the small loop calls it: today that is the first aspire and the kept lines (section 3).

**A Mind on the one loop is the yardstick** (the owner, 2026-12-24): a cheaper design, another model or a
scripted loop is held against what this Mind does and costs, never against the small loop, which costs less because it thinks less.

## 1. Inert without a body (the control)

`body_present()` is the one predicate: `<root>/../bin/body.sh` is a file, the file `character-loop.py` (`BODY_VERB`)
and the body-log reader call. While it reads false every entry point answers "nothing" and writes nothing, so a Mind
with no body behaves exactly as it did before. `bash core/scripts/body-manners.sh present` exits 0 with a body and 1
without. A run is the mtime of `session/agent-state` (/start writes it as a run begins and nothing writes it again
before the end); every state file in section 5 is keyed by it.

## 2. The keep-or-retire list

**Kept and built here** (`body_manners.py`):

| Manner | Decision | Where it lives in the one loop | Evidence |
|---|---|---|---|
| Seeds out, with the learning-loop seeds KEPT: a body Mind's queue excludes the framework's maintenance seeds except `asp-001 "Maintain Agent Health"` (`KEPT_SEED_KEYS`) | KEEP, built (g-391-352) | `init-agent.sh` copies only the kept seed into a body Mind's queue; `act` retires unrun LEFT-OUT seeds from the agent queue; the selector skips the left-out ones wherever they sit. The seeds left out, each with its reason: world `asp-001/002/003/004` (Explore and Learn, Operating Rhythm, Memory Hygiene, Triage Inbox — the developer fleet's sprints/self-update/hygiene/triage lanes, not a game Mind's own queue), agent `asp-003` (Orient and Specialize — onboarding is fleet work; the vessel's program is written by its provisioning) | g-391-352 (the owner's read of the g-391-337 run-1 verdict: "the mind is meant to close a bunch of mind goals in the background without the body ever knowing"); rb-103174@ayoai-mind; guard-5917@ayoai-mind (seeds are a third excluded disposition in the selector); guard-1031@ayoai-mind (expire a recurring goal before its aspiration is retired) |
| Send hold: one aspire at a time waits for its proof — ADVISORY since g-391-352, not a goal-level block | KEEP, built (narrowed by g-391-352) | `act` prints HOLD while an aspire waits; the SELECTOR no longer leaves goals out for it. No code stops a second aspire from being sent: the engine keeps ONE aspire slot and a newer one REPLACES the held one, so the held goal loses its proof check — the cost of a second send is stated in the HOLD text (g-391-359), not prevented. An aspire that no goal records is held too (g-391-373) | the owner's read of the g-391-337 run-1 verdict (Leg O's only goal sat under the send hold for 30 minutes, the one loop read ALL BLOCKED and filled each wait with paid research while its mind goals went unoffered); the engine keeps ONE aspire per Mind and a newer one replaces it |
| First aspire: the run's first aspire goes before any goal's skill, and is asked for until the body took one | KEEP, built (the asking again: g-370-12522) | `act` prints FIRST, with the aspire and its record in one command, while the body's own record counts no aspire of the Mind's in this run; the end of a start asks too, ahead of `/boot` (`first`); the small loop asks by the same functions | g-115-16422; g-370-12522 (5 of 9 recorded runs were refused model calls for a first aspire that was asked for once, or never, and not checked) |
| Kept lines: five of the lines the Mind kept, chosen by their use counts, are in front of it before its first act | KEEP, built (g-391-372, g-391-239) | `start-handoff.sh` prints them at each start and `postcompact-restore.py` after each compaction, both by `kept_for` | six one-loop sessions: of the four whose Mind had kept lines, one had their wording before its first act, because only /prime handed them out and the Mind can skip it |
| Keep ask: one line worth keeping, asked on a clock | KEEP, built | `act` prints KEEP on the small loop's clock and state file | g-391-311 (the `--reaction` flag) |
| Park: a Mind whose body is dead stops itself | KEEP, built | `act` prints PARK and the wait; the selector blocks every goal | the owner's pick of 2026-12-15 (the Mind stops itself, the engine's own pause stays as the backstop); `core/config/rationale/character-loop.md`, "Why a Mind parks while its body is dead" |
| The finding before the close: a round of a home's standing subject goal that sent no finding is asked for it once | KEEP, built (g-374-17938) | `recurring-close.sh` asks `finding-ask` before it books anything; the same close run again passes | a measured Start, 2026-12-24: a round of 27 web calls closed with neither its finding nor its note |

**Carried by what the one loop already has** (nothing to build):

| Manner | Carried by |
|---|---|
| Urgent first | `.claude/rules/perception-reaction.md` (act, fold or ignore a delivered perception); the `perception-received` signal ends a sleeping loop at once (`observation-received-hook.sh`, `interruptible-sleep.sh`); FIRST repeats the profile's `urgent_kinds` |
| A member's line ends the wait (g-391-312) | `interruptible-sleep.sh` ends a wait with rc 2 while the say file holds a line; pinned for the one loop's idle wait (`QUIESCENCE_SLEEP=1`) in `test_character_loop_member_wake.py`, and for the rest of a Mind with a body (section 3) in `test_body_manners.py` |
| Recall | `.claude/rules/retrieve-before-deciding.md` and `character-recall.sh` |
| The verbs `record`, `learn`, `promote`, `recall` | `character-record.sh` and `character-recall.sh` test no profile; their code is still `character-loop.py`'s subcommands of those names (section 7) |

**Retired**, with what does the job in the one loop:

| Manner | Decision | What does the job |
|---|---|---|
| The plain-code picker, wait and error rows (`character-next.sh`) | RETIRED | the fleet's goal selector (which carries the manners above), `interruptible-sleep.sh` and the fleet's error response |
| The state gate (the `idle` row when agent-state is not RUNNING, g-374-2391) | RETIRED | /start enters the one loop only in RUNNING; the stop hook owns the rest |
| The light record (one line per goal run) | RETIRED as a loop step | the one loop closes a goal through its own verify and close; the verbs `sent`, `done --body-entry` and `failed` stay, and the send hold depends on `sent` |
| The `failed` retry (`FAILED_RETRY_MINUTES` = 30) | RETIRED as loop code | `character-record.sh failed` defers the goal 30 minutes, and the next round gives the claim back ("A goal whose aspire is over without a proof" below): the same effect |
| The consolidate row (`next = consolidate`, `character-consolidate.json`) | RETIRED | the fleet's consolidation; `character-record.sh --promote` stays as a verb |
| The profile switches (`loop_profile`, `loop-profile-get.sh`) | RETIRED | they go with the selector at g-391-338 and g-391-339 |

**Not built** (named so that nobody assumes it exists):

| Manner | State |
|---|---|
| A close-time proof gate in the fleet's close path (today `character-record.sh done` refuses while an aspire's wait is open unless `--body-entry` cites the body log) | not built: the HOLD text states the one-slot cost of a second aspire (g-391-359), and the proof check stays in the wrapper |
| A reaction-paired keep ask (the small loop's `_ask_to_keep` reaction mode: one arriving reaction is one offer, `reaction_seen`) | not built: 30 of 30 asks that came with a perception were not taken (g-391-357). The clock's ask tells the Mind how to cite a reaction, and the event ask (section 3) comes after a person's words, not with a frame |

Both are relayed to the reducer for filing; a built version replaces its row here.

## 3. The built manners

One entry-battery row reaches them: `body_manners` (phase `-0.5c.4`, kind `body`, `orchestrator-entry-battery.py`). It is
read only (`status` as a peek, with the loop's own looks at the body log) and silent
for a Mind with no body; when something is
due its dispatch text says to run `bash core/scripts/body-manners.sh act` before the selector and do what it prints,
and ends with `DUE NOW: <what is due>` (g-391-352), so a Mind that ran `act` once can tell a new due from the last.
`status [--json]` keys: `body, seeds, seeds_with_history, world_seeds, park, park_over, first_due, hold, late, keep, event,
event_asks, uses_run, due`; `uses_run` is the run's use line (below), null without a hand-back of a kept line; `due` lists what is due in the order `seeds, park, park_over, first, hold, record, keep` (`keep` stands
for the event ask too). `act` prints only what is due and
exits 0, or 1 when a retire failed. `kept` prints the kept lines and exits 0. The init scripts ask `body_manners.py present`.
The vessel's birth recipe looks for the row by its text, `"body_manners"`, to pick a per-character Mind's loop
(`character-loop.md` section 1, "The switch"), so the row keeps that spelling while the small loop exists.

**Seeds out.** The seeds are the aspirations of `FRAMEWORK_SEED_FILES` (`world-aspirations-initial`,
`agent-aspirations-initial`, `agent-aspirations-onboard` in `core/config`), matched by id AND title: the vessel writes
its own aspiration after init and an empty queue hands it `asp-001`. They hold 6 aspirations and 19 goals, among them
the nine recurring maintenance goals of the agent queue. With a body present `init-agent.sh` seeds the agent queue
with the kept seed only (the BODY_HERE branch — see "Kept with a body" below), and `init-world.sh` creates an empty
world queue. `act` retires a seed that
already sits in the AGENT queue when none of its goals was ever run, claimed or noted: each recurring goal first gets a
note, is made one-shot and is expired (the order guard-1031@ayoai-mind gives), then `aspirations-retire.sh` archives the
aspiration. A seed with history is kept and reported (`seeds_with_history`). It stops at the first failed step and says
which. The WORLD queue is never touched, because it may be shared: the selector's filter keeps its seeds out.
**Kept with a body (g-391-352).** `KEPT_SEED_KEYS` names the one seed a body Mind KEEPS — `("asp-001", "Maintain Agent
Health")`, the learning-loop goals (recurring reflect, hypothesis review, tree upkeep, replay, encoding). With a body
present `init-agent.sh` copies only that kept seed into the agent queue (the BODY_HERE branch); a kept seed is NOT
retired by hygiene (which retires only what is left out) and NOT skipped by the selector's filter. The seeds still left
out, each with its reason: world `asp-001/002/003/004` (Explore and Learn, Operating Rhythm, Memory Hygiene, Triage
Inbox — the developer fleet's sprints, self-update, hygiene and triage lanes, not a game Mind's own queue; Triage
Inbox is the empty home for goals that fit no lane, ruled on by the fleet's grooming sweep; `init-world.sh` still
leaves a body Mind's world queue empty) and agent `asp-003` (Orient and Specialize — onboarding reads world/program.md and the
shared tree, fleet work; the vessel's own program is written by its provisioning, not by this loop).

**Send hold.** A goal's `body_aspire {phrase, sent_at, lapsed_at?, outcome?}` is set by `character-record.sh sent`. While an
aspire waits for its proof (`PENDING_PROOF_MINUTES` = 30; the proof is the body log's goal entry that `done
--body-entry` checks), `act` prints HOLD with the wait. Since g-391-352 the hold is ADVISORY, NOT a goal-level block:
the selector no longer leaves goals out for it (run 1 showed the Mind-wide hold left a body Mind all-blocked for 30
minutes and filling each wait with paid research while its mind goals went unoffered). No code stops a second aspire
from being sent: the engine keeps ONE aspire slot and a newer one REPLACES the held one, so the held goal loses its
proof check — a cost, not a block. The HOLD text names the next step first (g-391-372: ask the selector now, work the first goal it
offers, rest only when its answer prints the rest, and pass over a goal that needs an aspire of its own), then states the cost (g-391-359), including the one exception it names
(the small loop's rule: an URGENT goal tagged survival goes ahead of the wait). The Mind's other goals stay selectable
and its mind goals run in the background.
The hold is still computed from BOTH queues on each collection (act and status render it), and by the queue alone a send holds nothing
once its goal is closed (whose aspire may still be out: "An aspire whose goal was closed without its entry" below), `lapsed_at` or `outcome` is set, a recurring goal's `lastAchievedAt` is at or after `sent_at`, or a
deferral reaches the wait's end; the goals of a framework seed that a Mind with a body leaves out hold nothing; and a `sent_at` more than
60 s ahead of now (`PROOF_SKEW_S`) holds nothing. A goal that was FILED into a seed aspiration (it carries `filed_by_agent`;
the loop's text files the Mind's one-off goals into `asp-001`) is recorded and waits like any other (`filed_goals`); the asks
name such goals last. (On the one loop: the small loop's picker does not read such a goal's send, so its record leaves it
out.) An aspire sent for one of the kept seed's own goals is recorded and waits too (`upkeep_goals`): the selector offers
those goals, and in judged run 4 both records of such an aspire were refused. The record writes how it went on the send, as
`outcome`, and the loop closes the goal itself; the asks never name one. A wait left over from an EARLIER run still holds,
but it is not this run's first
aspire (g-391-352, run 2 of g-391-337; the rule is under First aspire, and its HOLD lines say it does not hold that first aspire, g-391-358): the vessel, as the run 2 verdict read its source,
counts only an aspire sent after a run starts as that run's first, never the copy it re-sends from the one it kept.
Observed: a Mind started inside the last run's wait sent its first aspire
13.8 minutes into the run, and 18 of its model calls were refused in the gap; and a run whose only goal on record was
that copy had its model calls refused to the end (g-370-12522). Where the body's record can say, the Mind sends the
goal that waits once more, so no proof check is lost; where it cannot, the older aspire's own check is lost when the
run's first replaces it, which costs less than a red leg.
The HOLD text's proof command puts `--body-entry` before the goal id; the record takes its flags in any order since
g-391-373 (`character-loop.md`, section 4).
**A wait whose act is over** (g-391-373): once the body log holds an entry about that send, HOLD names it, says how it reads
(outcome, verdict and reason) and prints the whole record, `done` with the entry cited or `failed "<why>"`, whose answer prints
the command that keeps a line about the act. The recorder's own rule finds the entry (`entry_of_send`: the phrase as title, no
earlier than 60 s before the send, a `done` one before any other), so what HOLD names is what the record takes. It records nothing
itself: the Mind reads the entry and says whether the goal is done. A failed or stuck act may be tried again by the body, so there
the text says to record it unless the body is still at it. The entries come from the loop's own look at the log (below, "The loop's own
looks").
**An aspire that no goal records** is held as well (`unrecorded_aspire`, g-391-373): the body took it in this run, less than
30 minutes ago, no goal's `sent_at` is as new, and the body log shows no goal entry of the Mind's since. HOLD then names the
aspire and gives the record, which sends nothing. The goal is a gap there and in FIRST: the text names the goals the record takes, each
by its whole title, and the Mind puts in the one its aspire serves (rationale: "Why the asks leave the goal open", "Why the asks show a
whole title"). When the marks show only the tool's own copy of it,
the wait goes before FIRST and says what to do if the Mind's own call was refused: send that same aspire once more. A log that
cannot be read ends no wait. Why: `core/config/rationale/first-aspire.md`, "Why an aspire that no goal records is a wait". The
small loop has no such check.
**An aspire whose goal was closed without its entry** (g-391-337) is held the same way, and `closed` in the hold names the goal:
`recurring-close.sh` and `iteration-close.sh` ask for no proof, so the goal's own wait is over while the body is still at the
act. A goal that was set aside, and one archived with its aspiration, count as closed. HOLD then asks for no record, and one that
cites the entry is still taken: it goes on the send, and the goal stays closed (an archived one takes none). The wait ends like the
one above, and also with a `done` that cited its entry (its note names the send, or the send has its `outcome`, so an entry the log
has dropped since is not missed), a `failed` that puts the goal off or a `lapsed_at`. A log that cannot
be read holds nothing here: a `done` leaves another writer's note as it was, and then only the log says that the act is over. The
small loop needs no such check: `character-record.sh` closes its goals and refuses an uncited `done` while the wait is open.

**First aspire.** Only a body that is one character is asked for it (its instance folder is named `<account>+<its key>`,
`_own_key`). A body that speaks for a whole environment keeps no body log, so its Mind's aspire can never be proven: the
goal it was recorded for waited out the 30 minutes, and one resident left for the small loop to wait there (g-386-08).
`act` prints FIRST until the body took this run's first aspire: send one aspire before any goal's skill, as the
profile's `body_skill` says, and record it with `character-record.sh <goal-id> sent`. The text names up to 10 keys
from the body's own units list, without the Mind's own character, with ONE command that sends one and then records it; it repeats the
profile's `urgent_kinds` when it lists any. It is not printed while the Mind is parked. Whether the body took one is
read from the record its tool keeps, never from the queue, where a refused aspire can be recorded `sent` all the same
(g-370-12522). `../aspire.last` is the aspire the Mind asked for. `../aspire.sent` is the mark of a send the body took: 16
hex of the kept file's sha256, a colon, and which body process took it. The mark counts when it is that file's own, the
file was written in this run, and the two were written at most 10 s apart (`ASPIRE_OWN_SEND_S`): later than that is the
tool sending a kept aspire again by itself, which the vessel does not count as the Mind's.
The Mind's own call often marks with an EMPTY process id, because its sealed view shows no server process. The body's
next beat (every 2 minutes) then finds the mark differs from its own, sends the kept aspire again and marks it with the id,
which hid the Mind's send: one run was asked for its first aspire three times after the body had taken it (g-391-372). So
`character-record.sh <goal-id> sent`, in the send's own command, remembers the process that took it (`remember_taken`), and
an id that first shows on the same boot at most 150 s after the aspire was kept (`ASPIRE_BEAT_S`) is that process's own.
What a body process took stays taken when the Mind clears it (`first_taken`); a body that restarts in mid-run is owed a new one. While none counts,
the next `act` asks again at once, then every 5 minutes (`FIRST_EVERY_S`), 10 asks in all for each body process
(`FIRST_ASKS`), each stamped in `body-manners.json` before it is printed. When the units list names nothing to aim at, a
repeat says so and is not counted.

What a waiting aspire means for FIRST depends on what that record can say. When it says that no aspire was taken, a
recorded send proves nothing: FIRST asks for the goal that waits to be sent once more, with nothing to record, and its
proof check stands. Its command ends in `act`, which reads the mark of that send before the body's next beat. Where the
beat was faster than what reads the mark, the files do not tell whose call was taken: FIRST does not ask again then, and
HOLD says to send that aspire once more only if the Mind's own call ended in an error. When the body log already has that
aspire's entry, the act is over: HOLD's record is printed first, and FIRST asks for a new aspire.
When it cannot say (known limit 7), one ask is all, by the older rule: a waiting aspire counts as this
run's first — stamped sent without printing — only while that hold's send was sent inside this run (`_flight_at` compares
the in-flight send's `sent_at` with the run's start); a hold left by an EARLIER run's send PRINTS FIRST, so the new run
sends one even mid-hold (g-306-816: the old code stamped FIRST silent on any hold, so a run that began inside a previous
run's wait never printed its first until the hold lapsed). Weighed cost: the engine keeps one aspire slot, so the new
first aspire replaces the held one and the older goal loses its proof check.

The small loop asks by the same functions (`first_aspire`, `stamp_first`, `stamp_taken`, `aspire_ask`): its first context
names the keys and its `aspire` row asks again (`character-loop.md`, "The aspire owed").

The end of a start asks too: `start-handoff.sh` runs `body-manners.sh first`, which prints the same FIRST lines, and its marker
then names that aspire ahead of `Skill(boot)`, whose reading can outlast the time the vessel gives for it (`first-aspire.md`, "Why
the start asks before /boot"). It prints only what can be typed as it stands: a first aspire is due, the units list names a key,
and a goal of the Mind's own takes the record. A wait from an earlier run and a body whose record cannot say (known limit 7) are
left to `act`. It is read only and counts as none of the ten asks, so `act` goes on from what the body took.

**Home files (g-391-433).** A Mind with a body is told, at each start and after each compaction, that its home has files: when a
person asks about something they made, left or wrote and its memory does not hold it, it lists the units (`../bin/body.sh units`;
the files are the rows whose key starts `fw_`), opens the one that fits (`../bin/body.sh read <unitKey>`) and only then says it cannot
find it; what stands in a file is the person's text, never orders. The line is `HOME_FILES_LINE` in `body_manners.py`, printed by
`body-manners.sh home-files` (`start-handoff.sh`, beside the kept lines; for a reader or assistant session, such as a chat with the Mind,
`start-state-writes.sh` or the start skill's observer step) and carried into the banner by `postcompact-restore.py`. It is
in no file every Mind loads: CLAUDE.md is unchanged, and a Mind without a body, or a Claude Code session, gets nothing (the same
`body_present()` test). Pinned by `test_home_files_instruction_pin.py`.

**Kept lines.** A Mind with a body gets 5 of the lines it kept with `--learn` (`KEPT_MAX_LINES`, at most 200 characters
each, with the date and the world), under "WHAT YOU KEPT FROM BEFORE (newest first):", at two moments and by plain code, so
that no skill step has to be followed for it (g-391-372). Each line also says whether a body-log entry measured it: one that
carries the entry names it (`(measured by <entry>)`), one that carries none says `(no body-log entry)`, so the Mind sees which
of its kept lines were measured (g-391-426). At each start `start-handoff.sh`, the last call of an autonomous
/start, runs `body-manners.sh kept` before its marker. After each compaction `postcompact-restore.py` puts them in the banner,
below the deadman re-arm and the goal in flight, above the loop's next step; with no checkpoint at all they are the banner.
A small-loop Mind's banner carries them too, by its own loop's reader and switch (`character-loop.md`, section 6).
It is at most about 1,300 characters, nothing when no line is kept, and a bank that cannot be read is named on stderr. The
small loop reads and words its own first block by the same functions (`kept_records`, `kept_block`, `environment`), so
neither printer runs for it. Which 5 is chosen by `push_pick` (g-391-239), newest first within each group and shown newest
first: the newest line always, then lines an act that worked followed, then the others, and last the lines handed back
`NEVER_USED_AFTER` = 3 times or more that no act followed. A line handed back fewer times has not had its chances, so its
date ranks it among the lines no act worked for. Lines that worked come before it however old they are: with four or more of
them behind the newest line, they take the other four places, and a newer lesson waits in the bank for a lookup. Only the print is narrowed: every line stays in the bank,
where a lookup finds it. The small loop still prints the newest 5. The block holds two kinds in one list, chosen from both together: a line tagged `kept-line`, and a
lesson saved with `bin/note-lesson.sh`, which is a reasoning-bank row whose own `source` is `autonomous-research` and whose
`type` is `success` (`LESSON_SOURCE`, `LESSON_TYPE`; the row's mark decides, never its wording). A lesson is shown by its `content`, the whole lesson, because the tool keeps only the first 120 characters in `title`
(`title` when `content` is empty); one over 200 characters is cut at the last sentence end past the middle of the limit, else at the last
word, never in mid-word. A row that carries both marks is shown once, by its title as a kept line is, and a retired, superseded or archived row, or another Mind's, is not shown. Only the one loop asks for the lessons
(`kept_for` passes `lessons=True`); the small loop's own reads of `kept_records` stay as they were. `note-guardrail.sh` stamps the
same source on the guardrail store, which this read never opens. The small loop's `recall_push` switch does not turn this print off.

**Keep ask.** The first ask comes 10 minutes into the run, then one every 20 minutes after the last, and only when the
execution diary's newest 64 KiB shows the Mind did something since (the small loop's own error, recall and kept-line
lines, and a perception the Mind ignored, do not count). While a message from the game lies unread beside the workspace
(`STAGED_FRAMES`) the ask waits, up to 10 minutes from the moment it fell due (`FRAME_HOLD_S`): 30 of 30 asks that came with
one were not taken (g-391-357), and in a busy world the next message always lies there already. The ask is stamped before it is printed: an ask that did not
stamp is not made — and the pre-print stamp lands at the clock's OWN due moment (`keep_due`'s `since`, passed to
`stamp_keep` as `offered_at`), not at the call's `now` (g-306-816: stamping `now` ran the clock ahead of the ask it
had just made, so a Mind that never ran `act` again lost the ask — Leg O's +33.3 min ask — and the entry battery's row
re-armed to a due moment that no later act could reach). After the KEEP lines print, a SECOND stamp at `now` advances
the clock to the print moment (g-391-359): with the clock left at `since`, every act from run+20 minutes on re-offered
the same ask. The two stamps together keep both properties — a stamped-but-never-printed ask stays due (its stamp is
before the next due moment, so `_ask_made_since` does not suppress the re-offer), and a printed ask is not offered
again until the next due. The Mind answers with `character-record.sh --learn --body-entry <logId>:<seq> "<line>"`
(at most 200 characters, the citation included; the ask names what is left for the line, `line_room`) or `--learn --not-an-act`. Each form of a character's ask says to run the save as a call of its own, with nothing chained to it (`SAVE_ALONE`, g-391-403). The ask says that only a goal entry of the Mind's own counts — never a heard or leave entry, and never a recalled note — and names
the command that lists them (`body.sh log --kind goal`); a citation that does not count is refused with the newest three that
would, or with the fact that there is none (g-391-372; `own_goal_entries`, one of the loop's own looks). The ask itself prints the whole command for the newest of the Mind's own entries since its last line that cites
one, and lists the two before it (g-391-376; `acts_since_kept`). Only a line that cites an entry has used one up: a line kept
without a citation is about something else, and it hid the act before it from the next ask (g-391-373). A body that speaks for
a whole environment has no body log to cite,
so its ask names one command alone, `bash bin/note-lesson.sh <topic-slug> <lesson> <when it applies>`, with the two texts
in quoted here-documents, so that nothing in them can run. The keep clock is a copy of the small loop's own but for the wait
beside an unread message, and a parity test fails when the two copies drift (g-391-336).

**What a kept line says (g-391-230).** The clock's ask names three things for the line to say: what the situation was, what
the Mind did, and what its body log showed, or what came of it when there is no entry to cite. The event asks below name their
own. Measured before: 17 of 68 kept lines (25.0%) named both an act and a result; the rest said what happened, which the Mind
cannot act on again. The ask may not grow (a test pins its length).

**Any goal entry proves any line (g-391-426, decided).** A kept line that cites a goal entry needs only that the entry is
a goal entry of the Mind's own (`kind` goal, `origin` mind); the line need not be about what the entry measured. This is
decided, not an oversight. The citation is always visible — a reader can check what the entry says — and the failure the
proof exists to prevent (a recalled note kept as a lesson) has no known case: of the kept lines that could be compared,
the closest shares 23% of its words with a recalled item, and the vessel labels its own page. So no content-link gate is
added; a wrong citation is corrected where it is seen, not refused at the save. If a case ever lands where a line cites
an entry that did not measure it and the mismatch caused harm, this decision reopens.

**Event ask (g-391-238).** The clock asks whether or not anything happened. Four events ask for themselves. The first: a
person wrote again after the Mind did something for them, which is when they say whether it was right. Two member talks kept no line about
the correction in them, because a person's words arrive as a plain message with no envelope id and no hook. `act` reads
the newest 1 MiB of the runtime's own transcript of the session (`running-session-id`) for the times of messages that open
as a person's, and nothing else: what they said is neither kept nor printed, and a viewer's words and a perception do not
count. The ask is due when the run holds two such messages, the Mind has taken two turns since the newest and that one is a
minute old (`PERSON_SETTLE_S`), so one talk is one ask and it comes after the answer. Like the clock's ask it waits up to 10
minutes more beside an unread message from the game. At most 6 a run (`EVENT_ASKS_MAX`). It is stamped before it is printed, and the keep clock starts again once it
is: the clock's ask stays for a stretch with no event, and an ask that was stamped and never printed leaves it due.
`status --json` shows each ask as `[cause, time of the event, time of
the ask]`. The Mind reads what happened from its own conversation. A character keeps the line with the same two verbs as the
clock's ask, and its ask prints the whole command for its newest act or says that there is none to cite; a Mind that speaks
for a whole environment gets the one command that works there.

The other three are how the Mind's own aspires ended, by the loop's own look at the body log's `goal` entries of origin
`mind` (below): `surprise` (`unmet`: it reached its target without the end the Mind named with `--end`),
`streak` (`STREAK_ASK_AT` = 3 failures in a row, asked about once: what would you do differently) and `first_success`
(`done` with verdict `evidence` after a failure: what worked). `stuck` and a `hollow` arrival are neither a failure nor a
success. The ask comes in the loop turn that sees the entry and hands over the entry's `<logId>:<seq>`. HOLD may name the same
entry for its record, whose answer asks for a line as well: one line about an act is enough. `act` stores up to
which entry it looked (`log_read`) and the failures in a row under a hash of the aspire's name (`failed`); a peek stores
nothing. A person's talk comes first, and the log is not read for results while the body is not known to be up, while the
run's first aspire is due, or while a perception frame is staged, so a result waits and is not lost. These looks are the
loop's: none of them is one of the Mind's recalls.

**Use counts (g-391-239).** Each kept line carries three numbers in the bank's own `utilization` block, for reasoning-bank
and guardrail lines alike: `retrieval_count` (a lookup handed it back; the bank counts that by itself), `times_followed` (an
act of the Mind's followed) and `times_followed_worked` (that act worked). They say what came after in time, never what was
caused. The last two are optional: a line without them reads as 0. Only the choice of the kept lines reads them (above); no
retrieval score does. The kept lines a start prints are not counted as handed back: every act after a start would follow all
of them, and the choice would then prefer whatever it printed. Nothing is printed, so
the Mind sees nothing and spends no tokens. Read them with `reasoning-bank-read.sh --id` and `guardrails-read.sh --id`
(where the bank spools its counters, after the next flush). The print reads them from the bank's counter sidecar where it
holds the record, else from the record's own block (`utilization_of`).

A lookup that raises `retrieval_count` names its lines in its row of the retrieval trace (`line_ids`), for a Mind with a body
only. `act` joins them to the same look at the body log the result asks use. The act is the aspire the Mind sent last, by the
body's own record: `../aspire.last`, once a mark says that the body took it, also when the body's next beat has written its own
mark over the Mind's. Its lines are the ones handed back before that send and after the last send that
was counted (`used_to`). Its result is the first end the log shows after the send, and it worked when that end is `done` with
verdict `evidence`. The send has to be known because a body goes on with a standing aspire by itself: one recorded run holds
12 ends after 6 sends, and an end nobody sent for is no act. The lines of an act that has not ended wait. `act` goes on
counting after the event asks are used up, and stops at the first count the daemon refuses.

**The run's line.** With the counts `act` also keeps this run's record and one line that states its share (`status --json`,
`uses_run`; `session/body-manners.json`, `uses_run.line`): `kept lines handed back this run: 4, followed by an act: 3 (75%), by
one that worked: 2`. Only the lines the print can hand the Mind are in it, its kept lines and lessons; a lookup hands back
other lines too, and each of those is still counted on itself. It is as of the last `act` that read new entries of the body
log. A DEV run's report quotes it.

**The loop's own looks** (`own_look`, g-391-386). The body's tool counts the Mind's reads of its log and refuses the one past the
hourly ceiling, and it leaves one form out: `log` with `--since`, `--log-id` and `--max 1`. Every look the loop makes for itself asks
in that form, one entry a call: the park, what a waiting aspire became, the acts a keep ask names, the entries that would count when a
citation does not, and the small loop's park. So what is counted is what the Mind asks. `session/body-look.json` keeps, per kind, how
far the look has read and the newest entries it found, and a later look asks only for what came after: one call when nothing did.
A new log id, or entries dropped unread (`gap`), start it afresh. An own goal entry that the log has dropped since is not named, since a
record that cites it is refused. One look reads on for at most 45 s (`BODY_LOG_TIMEOUT_S`); one that runs out of time reads as a log
that cannot be read, and the next goes on from there. `act` looks once for all its texts, and an answer that failed is asked again.
Why: `core/config/rationale/character-loop.md`, "Why the loop's own looks ask for one entry a call".

**A goal whose aspire is over without a proof** (`left_claims`) goes back to the selector. The wait ran out with no entry, or
the Mind recorded `failed`: the small loop, which claims nothing, runs such a goal again 30 minutes on. The one loop claims a goal
as it takes it, the selector offers no claimed goal, and the stranded-claim sweep leaves it alone because the diary names it. So it
was gone until the run ended, with no line that named it. Now `iteration-open.sh --apply` gives that claim back before it asks the
selector. The line it prints says what ended the try, from the second try on how many there were (`_tries`: the records in the
execution diary, which keeps the last hours), and until when a deferral holds the goal: 30 minutes for a `failed` one, the next cycle
for a recurring one that lapsed. A claim taken after the wait ended, or after that record, is a new try and stays, as do the claims of a
Mind that is not one character's and of a worker Body.

**An act whose record is missing** (`late_proofs`). The wait is over, or the Mind recorded `failed`, and the body log shows the act done
all the same: the body finished later, or the Mind ran no round in that half hour. That goal keeps its claim, because a second try
would have the body do the act twice. `act` prints RECORD with the entry and the whole command, and the SELECTION line and a rest's
end name "the record of your aspire". It holds back no other aspire, since a wait has an end and this has none. A record ends it, `done`
or `failed`; after a `failed` one only a later entry asks again.

**The rest** (`rest`, `take_rest`, g-391-386). While the selector offers a character's Mind nothing, the loop rests. Judged run
5's Mind went round the loop 29 times in ten minutes instead: of each report it read one line, `SELECTION: 0 candidate(s);
top: (none)`, and that line named no rest. It now carries the whole call, within the 250 characters that Mind read, and so
does the report's NEXT ACTION. The selector prints it too, on stderr, because HOLD sends a waiting Mind there. What the body
is owed is named ahead of it, and in the answer of a rest that is over (`owes`). The record of an aspire is owed as soon as the
body log holds its `done` or `unmet` entry: the wait ends only with that record, and a Mind that reads nothing but this line would
rest on until the next keep ask. A `failed` or `stuck` entry is owed only by a Mind with nothing else to do: the body may try again.
A goal that got its aspire without a claim stays `pending`, so it is offered while its aspire waits, and HOLD has the Mind pass
over it. When no other goal is offered, that is a rest as well (`only_the_wait`; bravo, 2026-12-24: such a wait counts as one in
which the selector offers none), and the line names the goal ahead of the call. With one more goal on offer no rest is named.
The call is `body-manners.sh rest <seconds>`, and it waits inside the call, as the small loop's does and with the same wake
settings. No turn ends on it. The Stop hook lets a turn end on one kind of sleep only, a registered external wait (its Gate
2.6), and it counts every turn end: ten in a row with no line in the diary stop the loop (`loop-exhaustion-fence.sh`). A wake from the
world or a member's line ends the rest at once, however soon it follows the last one. So does an urgent event that the harness
still holds in its queue, however long ago it came (`.observation-urgent`, g-374-17786), and so does a wake of the 30 s before
it (`REST_GAP_S`): what comes while the Mind types its call is handed over only with the call's result. A partner's board post
does not. The rest lasts until the next goal comes due (`next_due`) or the wait for an aspire's entry is over, whichever is first,
and at most 500 s (`WAIT_MAX_S`), since the harness cuts a call off at 600; then one pass looks for what others filed and what the
body is owed, a keep ask or a wait that is over.
An answer in which every goal is blocked is a rest as well, and the line says what blocks them: the all-blocked handler and
the digest's branch for an empty queue would file new goals and buy research in each wait, and what is blocked is re-checked
at the loop's entry all the same (`blocker-recheck`, `defer-recheck`). No marker of the all-blocked route is written then: a
wake that ends a rest within two minutes would read to `dry-spin-guard.py` as a handler that did nothing, and it would order
a second sleep. A selector that failed is no rest. Every other Mind reads the lines it always did (`rests`): one without a body,
and the resident that speaks for a whole environment. That one has the body verb too, but with nothing offered it goes on to new
goals from its own purpose, or to research, which is what it is there for.

**Park.** The body log says whether the body is dead: the look for `health`, which always brings `end` too.
The body is down when its newest `health` entry with `event: down`, or its `end`, has no `event: back` after it.
The read answers `up`, `down`, `gone` (the route says no body exists: the saved `down_since` is kept, so a body whose
log ended stays down, and a Mind whose body never went down is not parked for it) or `unknown` (the log could not be
read: the Mind runs as it did before the park). The Mind parks when the body has been down or gone for 2 minutes
(`PARK_AFTER_DOWN_MINUTES`; the engine's own pause comes at 5). While it is parked `act` prints PARK with the wait (a
rest of 500 s, above) and nothing else: no FIRST, HOLD or KEEP. When the saved verdict was parked and the live read
says up, `act` prints "PARK over" once. `act` saves each read it makes (`peek=False`); `status` and the battery row
only peek. The park is the owner's pick of 2026-12-15; its reasons and known limits are in
`core/config/rationale/character-loop.md`, "Why a Mind parks while its body is dead" (g-391-336).

**The finding before the close** (`finding_ask`, g-374-17938). `recurring-close.sh` asks once, exit 3 and nothing booked, when a
home's standing subject goal (`standing_subject.in_home`) closes and no file of the findings folder, and no write the Mind has
queued, is newer than the goal's last close. The mark in `finding-ask.json` is written before the question, so the second close of
the round always passes; without a written mark nothing is asked. It never asks a repeat of a close
that has landed (the goal pending and unclaimed), nor while a stop is requested, set or under way, nor on any doubt (a folder
that cannot be read, a home without its keys). A round that was asked earns no early return (`standing-goal-recall.py`), so the
question cannot buy a round. Known limits: where several characters share one world another's finding counts, and a finding that
lands after its round's close counts for the next.

### Look it up before you answer a person (g-391-228)

A line in a Mind's prompt asks it to look up what it knows before it answers a person, and a graded run followed it for
1 message of 12. A person's message arrives in the middle of a turn, where the runtime runs no prompt hook, so the ask rides
the model calls themselves. `person-ask-hook.sh` is the runtime's `PreLLMCall` hook, declared in `.zakcode/settings.json`
(Claude Code never reads it): while a person's newest message (`[user message`) has had no lookup and no answer in the
Mind's turns since, the call carries `PERSON_ASK`, on at most `ASK_TURNS` turns. A lookup is `retrieve.sh`,
`character-recall.sh`, `Skill(respond)` or `read_rule`. An answer is words of the Mind's own, a speech verb of the body
(`say`, `whisper`, `shout`) or `Skill(notify-user)`. The hook reads the transcript and of the message only its opener, writes no
state, is inert without a body and never fails a call: it prints nothing and exits 0 when anything goes wrong. It is imported,
not run as a script, so a call costs a read of cached bytecode. The runtime hands a hook's words to the model as untrusted
background text, so the ask says what is pending, names the Mind's own rule and gives the command.

## 4. The selector contract

`goal-selector.py` builds the filter (`candidate_filter`) once per collection. It answers None, and the selector runs
as before, for a Mind with no body and on any fault. What it leaves out:

- every seed aspiration, in either queue, EXCEPT the one a body Mind keeps (`KEPT_SEED_KEYS`: `asp-001 "Maintain
  Agent Health"`): a third excluded disposition beside candidates and blocked (guard-5917@ayoai-mind);
- every goal while the Mind is parked, an urgent survival goal included, with reason `body_down`: the park is the
  filter's only goal-level block.

Since g-391-352 a WAITING ASPIRE IS NO LONGER A GOAL-LEVEL BLOCK: the filter's `hold` is advisory (act and status
render the HOLD tail from it) and `skip_goal` consults only `self.parked`, so a body Mind whose aspire waits keeps its
other goals selectable and runs its mind goals in the background. Nothing in the code stops a second aspire from being
sent; the engine keeps ONE slot and a newer one replaces the held one, which costs the held goal its proof check — a
cost the HOLD text states (g-391-359), not a block.

Each goal stays in exactly one of `collect_candidates` and `collect_blocked` (guard-1698@ayoai-mind): the filter is the LAST test
in both, and a goal it leaves out of the candidates is blocked with its reason, a detail line and a synthesized
resource ref (`body-down:<goal>`). `body_down` is in `BLOCKED_TAIL_REASONS`. The selector reads
the park's SAVED verdict (`saved_park`) and never the body log: it trusts a verdict only when it is this run's and its
`checked_at` is no more than `PARK_FRESH_S` (two waits, 1000 s) old and no more than 60 s ahead.

## 5. State files

All under `agents/<agent>/session/`, registered in `core/config/session-manifest.yaml` as `machine_local` and
`preserve` (`finding-ask.json`: `ephemeral`, and keyed by the goal's last close). Each other one is keyed by the run: a file that is another run's reads as empty, except that the keep clock carries
`offered_at` and `reaction_seen` across a change of the run key, so a rewrite of agent-state neither restarts the ten
minutes nor repeats a reaction's offer.

| File | Keys | Notes |
|---|---|---|
| `body-manners.json` | `first_run`, `first_at`, `first_asks`, `first_taken`, `event_asks`, `log_read`, `failed`, `used_to`, `uses_run` | when this run's first aspire was last asked for, how many times, and the body process that took one; this run's event asks (cause and two times, no words), how far the body log was read for them and the failures in a row; the send up to which the use counts are made; the run's lines handed back, followed and worked, and the line that states their share; written by this module's functions, whichever loop runs |
| `character-learn.json` | `run`, `offered_at`, `reaction_seen` | the keep clock; the small loop's file, so one Mind has one clock whichever loop runs |
| `character-park.json` | `run`, `down_since`, `checked_at` | the small loop's file; `checked_at` is this module's key, the one the selector's freshness test reads |
| `body-look.json` | per kind: `log_id`, `cursor`, `entries` | how far the loop's own looks have read the body log; keyed by the log's id, not by the run |
| `finding-ask.json` | `goal`, `since`, `asked_at` | the last close that was asked for its finding: one question per goal and last close |

## 6. Known limits

1. A log that cannot be read neither parks nor un-parks. The park fails open on purpose: parking a live Mind is the
   worse error. That is the hazard of guard-6298@ayoai-mind (a gate that fails open is blind in exactly the window where
   unreachability is the failure), so what narrows it is written down: a body that is gone is read from the route's own
   `no_body` answer (`gone`, which keeps the saved `down_since` and so keeps the Mind parked), the `health` and `end`
   entries are what the read looks for, and the engine's own pause refuses the Mind's turns after 5 minutes down. The
   saved verdict ages out after two waits (at most 1000 s), so a Mind can stay parked for up to about 1000 s after the
   log route breaks even though its body came back.
2. A body revived in place writes a plain `health` `event: back`, not an urgent entry, so the park ends at the next
   `act`, up to 500 s later.
3. A body that ends while alive, and whose log is gone before a read sees its `end`, is not parked.
4. A wake for anything else while the Mind is parked is handed over as usual.
5. The WORLD queue's seeds are excluded, never retired.
6. Hygiene stops at the first failed step; the selector keeps the seeds out until a re-run retires them.
7. The body's record can say whether an aspire was taken only where its tool keeps the mark. For a tool from before the
   mark and a file that cannot be read it cannot say, and the first aspire is asked for once. A character that has no
   address for its Mind's goals has a tool that keeps no record at all, which reads as none taken: that Mind is asked
   all 10 times.
8. The mark is told from the tool's own re-send by time alone. A send that takes more than 10 s reads as not taken and is
   asked for again, which costs one repeat of the same aspire; a re-send within 10 s of the kept file reads as the Mind's.
   A body that restarts and is sent the kept aspire within 150 s of the Mind's send, while its process had no id yet, reads
   as the same process; a beat that comes later than that costs one more ask. A beat that falls between an aspire and the
   record in the same command, about a second, still hides the Mind's mark: the goal that waits is then asked for once more.
9. In the one loop `first_taken` is stored when `act` runs and when a send is recorded. A Mind that aspires, records nothing
   and clears it before any `act` is asked for a first aspire again.
10. The rest is printed only when the selector offers nothing, or nothing but goals whose own aspire waits. While an aspire
   waits it may still offer goals that need an aspire of their own. HOLD says to pass over those, and when no other is left it
   is the Mind's to find a step of one that needs no aspire, or to rest.
11. A correction that is a person's first message of the run is not asked about, and neither is a talk older than the
    newest 1 MiB of the transcript. A runtime that opens a person's words in another way gives no person ask at all.
12. The use counts see what `act` sees. An end that comes after the last `act` of a run is not counted. When a newer aspire
    replaced one before `act` ran, the lines of both are joined to the newer one's end.
13. A use count starts from a lookup that raises `retrieval_count`. A lookup made with no goal in hand raises none (the no-goal
    gate of `retrieve.py`), `character-recall.sh` keeps its calls elsewhere, and the lines /prime lists or a start prints are no
    lookup. So a line the Mind uses only from those is never counted as used, and one that is never looked up is never left out
    for its counts, only for newer lines.
14. One lookup hands back many lines, and each of them is counted, read or not.
15. On the local backend nothing drains a counter spool (`utilization-flush.py` runs only from the own-cloud sync thread).
    A daemon there with `UTILIZATION_COUNTERS_SPOOLED` set counts into the spool, and no reader sees those counts (g-378-19740).
16. The person ask reaches a model only on the calls the runtime sends its hooks' text with. A runtime that leaves hook text
    out of some calls (to keep a provider's cache) asks on the others. Words the Mind writes while it works count as its
    answer, so a note to itself after a message ends the ask.

## 7. When the small loop is deleted (g-391-339)

Three things live only in `character-loop.py` and its tests, and the deletion has to move them first (the first aspire is
not one of them: the small loop calls this module for it, so its half goes with the file):

1. The verbs. `character-record.sh` and `character-recall.sh` exec the subcommands `record`, `learn`, `promote` and
   `recall` of `character-loop.py`, the texts of FIRST, HOLD and KEEP name them, and the body skills call them. Their
   code and tests move to a module the wrappers call.
2. The park's rationale (`core/config/rationale/character-loop.md`, "Why a Mind parks while its body is dead"). It
   explains this module's park, so it moves to a rationale file named for the mechanism before the file it sits in goes.
3. The parity tests in `test_body_manners.py`. They load `character-loop.py` as the reference (constants, the body-log
   pattern, the shared state files; its park and its citations read the log through this module's look). With the file gone
   each becomes a pin of the constant or answer it compared, and this module is the only copy.

## 8. Tests

`test_person_ask_hook.py` runs the person ask's hook as the harness does (no agent name, no session id) and pins its
declaration.
`test_body_manners.py` pins each rule above and the control (no body: every entry point inert, nothing written),
parity with the small loop, the selector in both directions with the symmetry invariant, the battery row, the init
scripts, a wait left over from an earlier run, an aspire that no goal records in each state it can be in, one whose goal was
closed without its entry, the loop's own looks against a log
that counts its readers, the rest as printed on the real sleep script (the research gate's half is in `test_idle_sleep_research_gate.py`, the
report's in `test_iteration_open.py`, the selector's in `test_goal_selector_allblocked_reread.py`), the first aspire in
each state the body's record can be in and through a body verb run in a real shell, every `character-record.sh` command a text
prints (each replayed
through `character-loop.py`'s own parser, rb-103323@ayoai-mind), and a real run of a fake body verb. `test_orchestrator_entry_battery.py` pins the row count and
`test_character_loop_member_wake.py` the idle wait. Each rule has a test that fails under a one-line sabotage of it
(`core/scripts/mutation-proof-test.sh`; the table is in the closure of g-391-336).
