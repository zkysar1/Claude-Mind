# Why the program risk list is built this way

Convention: `core/config/conventions/risk-lines.md`. Code: `core/scripts/_risk_lines.py`, `risk-lines.py`, the last
block of `self-assess-and-decide.sh`.

## Why a list of conditions, not a list of risks

A risk is an open condition of a plan: something a step needs that no step gives. A planner that checks its steps
against each other finds every condition a step provides and stays silent about the rest, so the rest is exactly
where a plan fails unseen. Written as "what could go wrong" the list has no end and nobody acts on it. Written as "this
must stay true, read like this, and when it stops we do that" it is short, it can be read by plain code, and each entry
already holds the decision it exists for.

## Why the reviews got a second answer

The fleet had a review that asks "are we working on the right problems?". Measured 2026-12-15: over eleven weeks in
which finished work piled up unmerged, that review was completed 736 times and answered "no change" 663 times. Its
formula weighs whether a text has drifted, how old it is, and whether the owner has given an order. Nothing in it reads
whether something the plan depends on is getting worse, and no answer it can give changes what is worked on.

The old decision was left as it is, because it is about a text and is right about the text. The plan's verdict stands
BESIDE it. Folding it in would have meant one scale for two questions, and a quiet text would again have hidden a plan
in trouble. The helper reads the list itself; the caller passes nothing, so no caller can forget it.

## Why plain code reads the lines

The pile-up was visible in any count on any day. What was missing was a reading nobody had to decide to take. A judgment
taken at a review depends on the reviewer thinking of it, and 736 reviews did not. So a line is a command, a limit and
a date; a hand look is allowed where no command can tell, and it goes overdue in public when nobody takes it.

## Why the answer is agreed in advance

The one commitment in the same period that was kept on time had the form "this test moves to January if the new version
is not live by the 15th". On the day, nobody had to notice, argue or ask: an agent read the condition and moved the
test. `then` makes every line that form. It also keeps the answer honest: an answer nobody would carry out the same
day shows, when the line is written, that the line is a worry and not a condition.

## Why trouble is called at two moments, and early

One odd reading must not turn the fleet around, and two boxes reading in the same minute are one look, so "crossed"
needs two readings at least 15 minutes apart. "Heading" is called from the pace of the last week, taken as the median
over all pairs of readings so that one jump does not set it. A list that only speaks once a limit is crossed reports
damage; the point is to act before.

## Why the trouble ends on a reading, never on a closed goal

A goal can be closed with its effect still missing; that is how the pile-up grew. So an answer that closed is asked for
again after two days if the line still reads outside its limit, and the next goal names what was tried.

## Why the limit must say where it comes from

A limit taken from today's level blesses today's level, and it is moved the first time it is crossed. `limit_because`
ties the number to what the plan needs, so moving it means claiming that the plan changed.

## Why one fixed node in the tree

Plain code has to find the list in every world, including one that was born a minute ago, so the node has one path and
is exempt from the moves and merges that keep the rest of the tree in shape. It is knowledge about this world's
Program, so it belongs with the world's knowledge, travels with it, and reaches a reader by ordinary retrieval.

## Why a new world gets three lines and a goal, not a filled-in list

The three seed lines hold for any Program: finished work lands, steps that wait for the owner move, the queue can be
finished. Everything else depends on what the Program says, which a framework file cannot know. A list filled in once by
somebody goes stale the way any one-time answer does, so the procedure is what ships: the list names the parts of the
Program nobody has asked about, notices when a part changes or a quoted passage disappears, and says so at every review.

## Why a problem seen first outside is recorded

It is the only measurement of what the list does not see. Without it a list that never speaks looks perfect. Each one
stays open until a line exists that would have seen it, so the list grows where it was blind and not where it is easy.

## Why one box files an answer

Boxes tick at about the same time and see the same trouble within seconds, sooner than the shared queue can show one
box the goal the other just filed. Each writes its claim to the shared file first and the earliest claim files.
