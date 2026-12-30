# Rationale: The First Aspire

Referenced from `core/scripts/body_manners.py` (`first_aspire`), which both loops ask by, and from
`core/config/conventions/body-manners.md` and `core/config/conventions/character-loop.md`. Why a Mind is asked for
its run's first aspire until its body took one, and why the body's own record decides that.

## Why it is asked for until the body took one

The vessel does not go on paying for a Mind that gives its body nothing to do. When no aspire of the Mind's has
reached the body about two minutes after the Mind's ready latch, the vessel refuses that Mind's model calls for ten
minutes, lets them through for two, and repeats until one arrives.

Both loops asked for that aspire once, before any goal, and never looked at what came of it. On 2026-12-22 the
server's own refusal log was read for nine recorded runs. Five had been refused:

| Runs | What happened |
|---|---|
| 2 | the ask was never made: /start had sent the Mind to /boot (`start-handoff-stop-route.md`, "Why the choice is a script") |
| 2 | the aspire named a key the body does not list, the body refused it, and nothing asked again |
| 1 | the Mind recorded the goal `sent` and had sent nothing |

Three of the five were refused to the end of the run, the other two until the Mind happened to aspire again. From
outside each looked like a Mind asleep in a long wait. None was: its calls were refused, and nothing tells a refused
Mind why. An ask that is made once and never checked is lost at the first refusal, so this one stands until there is
evidence that it was met.

## Why the start asks before /boot

The loop asks in its first round, and /boot and /prime come before that round. How long they take is up to the Mind. In the
judged runs of g-391-337 it ran three to five of their commands and aspired in time. A Mind that runs them as they are
written cannot: typed whole in a new home (offline, 24 December 2026, with no time counted for the model) they are 73 commands
in 82 seconds. 66 of them, 74 seconds, come after the persona write that starts the vessel's two minutes, and the first round
then takes 40 seconds more to reach the ask. A model answers between those commands, so the vessel would refuse that Mind's
calls for ten minutes because it did what its pages say.

So the last step of the start makes the same ask, where one command answers it, and /boot runs while the body is at the act.
The vessel counts an aspire from the moment it takes one, also when that comes before the ready latch. It is one more ask, not
the loop's ask made early: it is not counted, and whatever that one command cannot answer is left to the loop.

## Why the body's record decides, and not the queue

`character-record.sh <goal-id> sent` writes what the Mind believes, and in one of the five it was wrong. The body's
tool keeps the aspire it was given and writes a mark only when the body took it, so the mark is evidence the Mind did
not write. It is read with three conditions:

- **It came with the Mind's own call.** After a body restart the tool sends the kept aspire again by itself, and the
  vessel does not count that copy: in one run it was the only aspire on record, and the run was refused throughout.
  The mark does not say who sent, but the two file times do. The Mind's call writes the kept file and the mark within
  seconds; the tool's own call leaves the kept file as it was. The body's beat can write over the Mind's mark within two
  minutes, so the record of the send reads it first ("Why the aspire and its record are one command", below).
- **It is this run's.** A run that starts inside the last run's wait finds that run's mark.
- **It belongs to one body process.** The vessel's two minutes start again with each process, so a body that restarts
  in mid-run is owed a new aspire. One that was taken and later cleared by the Mind is not owed again, and clearing
  removes both files: that is why the process that took it is remembered (`first_taken`).

When the record cannot say, the ask is made once, as it was before the record was read. Taking "cannot say" for "not
taken" would nag a Mind whose aspire had landed.

## Why a process may get its id later

A sealed Mind sees no server process, so the mark of its own send names the boot and leaves the process id empty. The
body's beat sees the process, reads the two as different, sends the kept aspire again and marks it with the id. In judged
run 3 of g-391-337 that happened 68 s after a send, the loop read the new mark as the tool's own copy, and "Your body counts no
aspire from you yet" was printed three times over an aspire the body had taken; two of the Mind's three sends came from it
(g-391-372). The ten-second rule stays, for the reason above. What changed is when the Mind's mark is read (at the record of
the send) and what a later id means: on the same boot, within one beat of the kept file, it is the same
process with its id filled in. The time limit is what keeps a restarted body owed: the small loop's mark in that run stayed
without an id for 26 minutes, and an id first seen then could as well be a new process's.

## Why the aspire and its record are one command

The mark of the Mind's own send can be read until the body's next beat, which comes 0 to about 135 s after the send. A record
in a call of its own was in time only when the Mind made that call next and the beat did not come first. With the real tools
and a record later than the beat (offline, g-391-373) no process was remembered, and the ask came back over an aspire the body
had taken. So the text prints one line, `<the aspire> && <its record>`: the record runs at once, and only when the body took
the aspire. It reads the mark before anything else, so a record that is refused for a wrong goal or queue has remembered it
all the same.

A mark the beat wrote is never remembered instead, however late the record comes: the vessel's first-aspire clock does not
count the tool's own copy, and in one run that copy was all there was ("Why the body's record decides", above). But it does
not bring the ask back either. With a send and a record that a beat came between, FIRST had the same aspire sent again every
five minutes while it waited (offline: four sends in 16 minutes). HOLD now puts another send as a condition, as below. A mark
written later than one beat is a restarted body's, and that one is owed an aspire as before.

## Why an aspire that no goal records is a wait

The wait of a send is held by its goal's `body_aspire`, so an aspire whose record was refused, or never made, was held by
nothing: in judged run 4 of g-391-337 both records of the first aspire were refused, and nothing told the Mind that a second
aspire replaces the one its body is at. The kept file and its mark say what the body has, so the wait is read from them until
the record exists. It asks for the record by name, which sends nothing, and it is over with the first goal entry of the
Mind's own since the send, because after that a record of the send would refuse that entry as an earlier aspire's.

When the mark is only the tool's copy, the files read the same for two cases: the Mind's own call was taken and the beat wrote
over its mark, or its own call was refused and the beat's later copy was taken. The vessel counts the first and not the second,
and only the Mind saw which it was. So the text puts it as a condition: if the call ended in an error, send that same aspire
once more. Either way no second aspire replaces the first, which FIRST would have asked for there.

A body that restarted has the tool's copy too, but its new process has never had a call of the Mind's own, and `first_taken`
says so: there FIRST asks as before.

## Why the asks leave the goal open

FIRST and HOLD printed the record with the id of the first open goal in it. That goal can be one no body is needed for, such as a
piece of writing. A Mind that aimed at a lamp and changed only the key and the phrase recorded the lamp for the writing goal, and
the lamp's entry then completed it (g-374-17968). The script cannot know which goal an aspire will serve before the Mind has
chosen it, so the goal is a gap like the key and the phrase, with the goals to choose from named below it. A line typed with a gap
left in it is refused by the shell as a whole: no aspire goes out and nothing is recorded.

The refusals of `character-record.sh` had the same fault later in the act: they printed the kept aspire's record for the goal
the Mind had named, right or not. There the words are known, so they are compared with the titles of the open goals. Where another
goal shares the most of them, both are named, that one and the one the Mind named. Where several share as many, or none shares any,
those are named. The goal in the command stays a gap in each case, because words alone can mislead: an aspire that lights the lamp
to cheer up the gardener shares its words with "Write a poem about the lamp by the gate", and a ready command for that goal would
have made the lamp's entry close the poem (g-374-18035).

## Why the asks show a whole title

The asks named each goal by the first 40 characters of its title, with nothing to show that something was missing. A Mind read "Walk
to a part of this place I have not ", put "been" behind it, walked, and closed the goal with its body's proof of the arrival. The
title goes on "visited yet, note what it is for, and keep my map of this place up to date". Nothing the Mind read in that run said
so, and it wrote no map. A Mind that got the same goal a day earlier read the whole title and began with the map (g-391-441).

So the asks show a title whole, up to the longest one a character's work list takes, and one beyond that ends in dots. The small
loop's first context keeps its 100 characters, because its picker hands out each goal with the whole title. A cut ends in dots there
as well.

## Why the ask lists the keys

In both runs whose aspire was refused, the Mind had aimed at the world's root, a key the body does not list, and then
tried it in a second spelling. A right start takes about three model turns after the latch, so two minutes hold no room
for a wrong guess and a look at the list. The list is one local call, so the ask makes it and names the keys beside the
command. A name is the world's text: it is cleaned and cut, and a key that could end the quotes around it is left out.
The Mind's own character is left out. The world takes an aspire at it and answers `"placeable": false`, the body never starts on
it, and the goal waits its 30 minutes for a proof that cannot come (measured offline on the server build of judged run 5).
A new home's first goal is "Check on my body", so a Mind may well pick its own key.

## Why the same aspire again while one waits

A restart can come inside the 30 minutes in which an aspire waits for its proof. A new aspire would replace that one,
and its goal could never close with proof (`character-loop.md`, "Why a restart keeps the hold"). Sending the same one
again replaces it with itself: the vessel counts it, and the goal keeps its proof check. Nothing is recorded, because a
second `sent` would move the start of the goal's wait. So no record reads the mark of that send, and the printed command
ends in `body-manners.sh act`, which does: without it the body's beat wrote over the mark, and the same aspire was asked
for five times in 21 minutes (offline). It is asked for only while the body log has no entry of that aspire. With one,
the act is over, and the record comes first and then a new aspire.

## Why ten asks, five minutes apart

The second ask comes at once, because the common failure is a refused key and the Mind has just read the refusal. After
that they come five minutes apart. A Mind whose calls are refused runs no loop call, so later asks are spent only in the
vessel's two-minute openings, one in each. Those come about every twelve minutes: three asks would leave one for them,
and ten leave eight, about an hour and a half of openings. The cap is there for a body that can never take an aspire
(`body-manners.md`, known limit 7).

## Why one module serves both loops

The loop that stays is the fleet's one loop (guard-8093@ayoai-mind), so a start-up rule belongs in its module. Until the
small loop is deleted (g-391-339) it calls the same functions, and decides only where its row goes: after the park,
because a dead body takes no aspire; before the line to keep and the goals, because a goal's skill can run longer than
the two minutes (g-115-16422); and after an urgent survival goal that is due, whose own aspire counts as the first.

## Cross-references

- `core/config/conventions/body-manners.md` — "First aspire", and known limits 7 to 9
- `core/config/conventions/character-loop.md` — "The aspire owed"
- `start-handoff-stop-route.md` — why /start's last step is a script
- rb-103322@ayoai-mind — an open hold was read as this run's first aspire
- guard-8093@ayoai-mind — one loop
- g-370-12522, g-306-816, g-391-352
