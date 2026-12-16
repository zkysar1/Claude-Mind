# Program risks: what has to stay true

What the Program depends on that no step of its plan provides. Each section below is one line: what must hold, how plain code reads it, the limit and why, and what we do the same day when it stops holding. core/scripts/risk-lines.sh takes the readings, files the answer and tells the reviews; core/config/conventions/risk-lines.md says how lines are derived from the Program, repaired and retired. Every world starts with the three lines here, which hold for any program. The others are derived from this world's own Program.

## rl-finished-work-lands: Finished work lands

```yaml
holds: Work we call finished is merged or in use within three days
protects: every program
reads: {type: metric_threshold, command: "bash core/scripts/risk-lines.sh measure oldest-unlanded-days", max: 3}
limit_because: Work nobody uses proves nothing and goes stale; three days leave room for a review and a busy day
then: Stop starting work that adds to the pile and land the oldest finished work first, by hand if the usual route is stuck
```

It reads two records: a commit whose goal closed while another goal still has to land it, and a finished goal whose commit the stranded-commit sweep found off its branch. Finished work that waits where neither looks needs a line of this world's own.

## rl-owner-steps-move: Steps that wait for the owner move

```yaml
holds: No step that waits for the owner has waited more than a week
protects: every program
reads: {type: metric_threshold, command: "bash core/scripts/risk-lines.sh measure oldest-owner-question-days", max: 7}
limit_because: A step that waits a week on one person is a week lost, and most choices have a default that can be undone
then: Take the reversible default on each waiting choice and post it on the decisions board. Put what only the owner can do into one short list and send it
```

It counts a step from the day it was filed, and only while the step waits on the owner. A park the owner already decided, and a step whose own condition is unmet until a date still ahead, are not waiting on the owner and are not counted.

## rl-queue-drains: The queue can be finished

```yaml
holds: What is queued could be finished within a month at the pace we close work
protects: every program
reads: {type: metric_threshold, command: "bash core/scripts/risk-lines.sh measure days-to-drain", max: 30}
limit_because: Past a month of queued work the draw decides what gets done, not the plan
then: Stop filing ideas, close duplicates and goals whose reason is gone, and finish what the Program names first
```

A queue whose every goal is younger than two days has no pace to measure, so this line has no reading until it does.

## Parts of the Program that need no line

```yaml
{}
```
