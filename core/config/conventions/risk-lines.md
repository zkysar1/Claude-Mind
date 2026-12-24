# Risk Lines

A plan fails less often on a step that goes wrong than on something it leaned on that quietly stopped being
true. The node `program-risks` (`world/knowledge/tree/system/program-risks.md`) lists those things for this
world's Program: one section per line, each saying what must hold, how it is read, the limit and why, and what the
fleet does the same day when it stops holding. Every world is born with the node and three lines that fit any
Program (`core/config/risk-lines-seed.md`). The agents derive the rest from `world/program.md` and keep them up;
nobody asks the owner to fill the list in.

Every reader goes through `core/scripts/_risk_lines.py`. WHY it is built this way:
`core/config/rationale/risk-lines.md`.

## One line

````markdown
## rl-new-version-is-live: The new version is live before the long test

```yaml
holds: The new version is live
protects: the long test starts in January
reads: {type: command_succeeds, command: "bash world/scripts/new-version-is-live.sh"}
by: 2026-01-05
then: Move the long test to February and tell the owner the new date in one line
```
````

| Key | Needed | Meaning |
|---|---|---|
| `holds` | yes | the condition, as a sentence that is true today, or must be by a date |
| `protects` | yes | the words of the Program that need it, copied, or `every program`. At least 12 characters after flattening: a shorter quote can match anywhere in the text and reads as coverage without covering, so the list reports it as a problem. |
| `reads` | yes | how it is read: see below |
| `limit_because` | with a number | what in the plan makes this the limit |
| `then` | yes | the answer, as an order somebody can start today without asking anyone; its first sentence becomes the goal's title |
| `by` | no | the date it must be true by; before that, "no" is not trouble yet |
| `every_hours` | no | how often it is read, 1 to 720 (24) |
| `warn_days` | no | how early trouble is called, 0 to 90 (7) |
| `answered_by` | no | goals and aspirations that already work on it; an open goal here counts as the answer |
| `adds_to_it` | no | aspirations whose new work makes it worse |
| `status`, `retired_because` | to retire | `retired` and why; a section is never deleted |

`reads` is one of three:

- `{type: metric_threshold, command: "...", max: 40}` (or `min`, or both): the command prints one whole number.
- `{type: command_succeeds, command: "..."}`: exit 0 means it holds, exit 1 means it does not.
- `{hand: "<question>"}`: somebody looks and answers with `risk-lines.sh read <line> --holds yes|no`.

A command starts with `bash core/scripts/` or `bash world/scripts/`, changes nothing and ends on its own. When it
cannot tell, it must say so: no number and a non-zero exit for the first kind, an exit above 1 for the second. A
reading that failed is never counted as a number or as a "no"; the line goes blind, and a review is told.

## States

| State | When | Verdict |
|---|---|---|
| ok | inside its limit, and not heading for it | hold |
| waiting | has a date, is not true yet, and the date is more than `warn_days` away | hold |
| heading | inside its limit but less than `warn_days` from it at last week's pace; or not true yet with the date that close | refocus |
| crossed | outside its limit at two moments 15 minutes apart; or its date passed; or a hand look said no | refocus |
| new | never read | look |
| checking | outside its limit once; the second reading decides | look |
| blind | no reading for twice `every_hours` (a day at least) | look |
| overdue | a hand look is older than `every_hours`, or was never taken | look |

## What happens by itself

`risk-lines.sh tick` is the core tick job `risk-lines-tick` (`world-tick-jobs.md`), every 30 minutes. It

1. takes the readings that are due. One box's reading counts for the fleet; a box that cannot take one leaves it to
   the others;
2. records each change of state in `world/telemetry/risk-line-readings-<month>.jsonl`;
3. files the agreed answer of each line in trouble as one HIGH goal, origin `detector:risk-line:<line>:<date>:<try>`.
   While an answer is open it files nothing. When one closes, the readings get 48 hours to follow; if the line is
   still in trouble it files again, names what was tried, and asks for a different answer;
4. in a world whose list nobody has checked against the Program, files one goal to derive it;
5. copies the newest `derived` stamp into a month whose readings file holds none yet, with the stamp's own time and
   a `carried_into` month. The readings are read two months at a time and the stamp is written once, so without the
   copy a list derived two months ago would read as never derived.

The trouble ends when the line reads inside its limit, never because a goal closed.

The goal picker puts an open answer first. While its line is in trouble the answer ranks above every other goal on each
Body that may claim it, except a goal whose own deadline is within a day or whose merge turn is open
(`apply_risk_answer_floor` in `goal-selector.py`; `aspirations.md` "Risk-answer floor"). The floor lifts the answer for a
reducer as for any other Body. With enough live workers a reducer that has reducer-only work still picks that first:
the reducer-only floor runs later and does not yield to a held answer, so the answer is left to a worker.
`risk_answer_floor.enabled: false` in `aspirations.yaml` turns the floor off.

The job ships off. A world tries it on one box and then turns it on everywhere from its own registry
(`world-tick-jobs.md` "Trying a cadence on one box first"). While it is off the reviews still read the list, and
`risk-lines.sh read` and `answer` do by hand what the job would.

## Deriving the lines

`bash core/scripts/risk-lines.sh status` names the parts of the Program nobody has asked about. For each part:

1. **Ask.**
   - What does this need that no step of ours gives: another party, a key, money, time, a machine, somebody's yes?
   - What grows or runs down while nobody looks: a queue, a bill, a disk, trust?
   - What would make us change the plan, and by when must we know? That one gets a date (`by`).
   - If it broke tonight, who would notice first? If the answer is a customer or the owner, it needs a line.
   - What did we promise, and to whom?
   - What do our open projects say they lean on that the list does not hold?
     `bash core/scripts/aspiration-plan-check.sh --leans` prints it (`unlisted`).
2. **Keep it only if all three are true.** It can really stop being true. We would do something different the same
   day. Plain code can tell, or one question a week can.
3. **Write it.**
   - `protects`: copy the words. When the Program stops saying them, the list says so.
   - `reads`: search for a script that already answers it before writing one; a new one goes in `world/scripts/`.
   - The limit comes from what the plan needs, never from today's level. "At most 40: two reviewers get through 20 a
     day, and nothing may wait longer than a day" is a limit. "It is 38 now, so 45" is not.
   - `then`: something the fleet can start today. "Investigate" is not an answer. When only the owner can give the
     answer, it is: send them the choice in one line, with what happens by default and when.
   - `adds_to_it`: which of our own work makes it worse? Name it. Nothing holds that work back by itself: while the
     line is in trouble the plan check refuses a new project that says it adds to the line (`aspirations.md`
     "Project plan"), and `bash core/scripts/aspiration-plan-check.sh --leans` lists the open projects that say so.
4. **Read it once**: `bash core/scripts/risk-lines.sh read <line>`. A line outside its limit at its first reading is a
   finding, not a reason to move the limit.
5. **Say what needs none.** A part that needs no line goes into the block under "Parts of the Program that need no
   line", with the reason.
6. **Stamp it**: `bash core/scripts/risk-lines.sh derived`. It refuses while a part has neither a line nor a reason, a
   quote is not in the Program, or a line is malformed.

At most 15 lines are active. When the list is full, merge two, or retire the one nobody would act on.

## What a review does

`self-assess-and-decide.sh` gives every review a second answer, `program.verdict`, beside its decision about the text
it read. The review does what it says before it closes.

**refocus**: something the Program depends on is in trouble.

1. `bash core/scripts/risk-lines.sh answer` files each answer that is not open yet.
2. `bash core/scripts/risk-lines.sh status` shows each answer and who holds it. One that nobody holds gets claimed, or
   routed to somebody who is free; one that is blocked gets unblocked or replaced.
3. If an answer closed and the line is still in trouble, the answer was wrong. Write a different one into `then`.
4. The review's board line leads with the trouble, in plain words.

**look**: the list cannot vouch for the plan. Each message names its own repair:

| It says | Do |
|---|---|
| no list yet | `risk-lines.sh ensure` |
| nobody has asked about a part, or nothing was derived yet | "Deriving the lines", above, for those parts |
| a part changed | read the part again, change or add lines, then `derived` |
| a quote is gone | copy the new words, or retire the line if the Program no longer needs it |
| cannot be read | run the command by hand and repair it, or replace how the line is read |
| never read, or outside its limit once | `risk-lines.sh read <line>` |
| a hand look is due | look, then `risk-lines.sh read <line> --holds yes --note "<what you saw>"`, or `no` |
| seen first outside the fleet | find or add the line that would have seen it, then `risk-lines.sh miss --settle` |

**hold**: every line was read and holds. Nothing to do.

## When somebody outside saw it first

The owner or a customer reports something that had been building, and no agent had raised it: the list had a hole.
Record it where you hear it, then go on with their request:

```bash
bash core/scripts/risk-lines.sh miss --what "<one plain sentence>" --seen-by owner      # or customer, other
```

It stays open, and every review says `look`, until it is settled with the line that would have seen it
(`--settle <id> --line <line>`) or the reason none can (`--settle <id> --because "<why>"`). The last part of
`status` counts these beside what the list did see coming: that is how the list is judged.

## Changing a line

Edit the node (Edit tool). A changed limit applies to the past readings too, so the state follows at once. Move a limit
only when what the plan needs has changed, and say so in `limit_because`; a limit moved because it was crossed is the
failure this list exists for. Retire with `status: retired` and `retired_because`.

## Cross-references

- `core/scripts/risk-lines.sh` (`--help` lists the commands), `core/scripts/_risk_lines.py`,
  `core/scripts/tests/test_risk_lines.py`
- `core/scripts/self-assess-and-decide.sh`, `.claude/skills/fresh-eyes-review/SKILL.md` and
  `.claude/skills/fresh-eyes-program/SKILL.md` Phase 5.5, `.claude/skills/respond/SKILL.md` Step 6
- `outcome-ledger.md` says what must be DEMONSTRATED; this list says what must STAY TRUE meanwhile
- `world-tick-jobs.md`: the job that runs the tick
