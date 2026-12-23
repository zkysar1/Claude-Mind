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

## Why the body's record decides, and not the queue

`character-record.sh <goal-id> sent` writes what the Mind believes, and in one of the five it was wrong. The body's
tool keeps the aspire it was given and writes a mark only when the body took it, so the mark is evidence the Mind did
not write. It is read with three conditions:

- **It came with the Mind's own call.** After a body restart the tool sends the kept aspire again by itself, and the
  vessel does not count that copy: in one run it was the only aspire on record, and the run was refused throughout.
  The mark does not say who sent, but the two file times do. The Mind's call writes the kept file and the mark within
  seconds; the tool's own call leaves the kept file as it was.
- **It is this run's.** A run that starts inside the last run's wait finds that run's mark.
- **It belongs to one body process.** The vessel's two minutes start again with each process, so a body that restarts
  in mid-run is owed a new aspire. One that was taken and later cleared by the Mind is not owed again, and clearing
  removes both files: that is why the process that took it is remembered (`first_taken`).

When the record cannot say, the ask is made once, as it was before the record was read. Taking "cannot say" for "not
taken" would nag a Mind whose aspire had landed.

## Why the ask lists the keys

In both runs whose aspire was refused, the Mind had aimed at the world's root, a key the body does not list, and then
tried it in a second spelling. A right start takes about three model turns after the latch, so two minutes hold no room
for a wrong guess and a look at the list. The list is one local call, so the ask makes it and names the keys beside the
command. A name is the world's text: it is cleaned and cut, and a key that could end the quotes around it is left out.
The Mind's own character comes last, so that the first key it reads is something other than itself.

## Why the same aspire again while one waits

A restart can come inside the 30 minutes in which an aspire waits for its proof. A new aspire would replace that one,
and its goal could never close with proof (`character-loop.md`, "Why a restart keeps the hold"). Sending the same one
again replaces it with itself: the vessel counts it, and the goal keeps its proof check. Nothing is recorded, because a
second `sent` would move the start of the goal's wait.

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
