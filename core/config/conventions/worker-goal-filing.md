# Worker Goal Filing (RULED 2026-08-06, g-306-250)

Read this before a worker Body files a goal, and before it releases one because an outcome asks for a
filing. `.claude/skills/worker-loop/SKILL.md` holds the default
(do NOT file: relay); this file holds the ruling that default comes from.

This is the ruling; do not re-derive it (its history:
core/config/rationale/worker-loop-contract.md).

**The rule's purpose is to stop a worker inventing an AGENDA the reducer never
approved.** Every case below is decided against that purpose, not against the
sentence.

| Case | Example | Ruling |
|---|---|---|
| **A. Preserves sanctioned scope** — a successor carrying the unfinished remainder of the goal you are closing | g-335-901 | **FILE.** Filing nothing DROPS work already discovered under work the reducer already approved. That is not a new agenda; it is the same one, unfinished. A Fix or Idea goal that the closing goal's own outcome asks for is this case: file it, name its id in the outcome note, and close. When the original still has a step of its own and cannot close, release it with `worker-release.sh ... --successor <new-goal-id>`: it then waits until the successor completes, so two seats never work the same files (g-378-19898). Releasing with `progress` instead hands the goal to the next Body, which investigates again (g-374-1014, 2026-11-12: two Bodies met its outcomes 1 and 2 and each released it as "filing is reducer-side"). A recurring sweep whose own outcome is filing goals (an alert or inbox sweep) is this case too: file, name the ids and close, never a `role` release (four of 2026-12-08..22 did that; g-378-18833). |
| **B. New scope, observable by any Body** — a framework defect, a mislabelled field, a stale predicate | the agent-queue claim defect (g-306-238) | **DO NOT FILE. Relay** via `wm-append.sh spark_capture` **with `sq_trigger: "sq-013"`** and a filing-shaped observation (Phase 3.5), and post to the findings board if it is time-sensitive. The reducer's Worker Spark Replay runs the sq-013 handler over sq-013 relays and files the goal at its next iteration (2026-08-16); a relay WITHOUT that trigger reaches only the lesson handlers and never becomes work. The relay can cost the WORK, not just time (below). |
| **C. New scope, MACHINE-LOCAL** — only observable from this box: its store, filesystem, process table, installed binaries, local git state | the `.history` wiring fix (g-115-644); `unzip` absent on this box (g-335-869) | **FILE.** No reducer and no partner can EVER observe a worker box's local state, so the relay is the ONLY channel and its loss is unrecoverable — nobody can rediscover what only this box can see. |

**A step of the goal you hold is not a remainder, so it is not case A**: the read of an ordinary
change, the fix of a finding, the re-read, the merge, the read-back, the verdict comment. Do it in
this goal. When a step must wait for another agent's read, release this goal with `--successor <the
read goal's id>`: it comes back for the merge, and the merge needs no goal of its own.

A stalled replay costs the WORK, not just time (measured:
core/config/rationale/worker-loop-contract.md). B/C splits on RECOVERABILITY,
not delay: any Body can see a B finding again; a dropped machine-local one is
not late, it is gone.

Three obligations on any goal a worker files:

1. **Mark it.** Put the case letter (A or C) and why in the description. Never
   type your host or sid in a note or filing; scripts add them (g-375-111). A
   worker-filed goal is recoverable by skipping it, but only if the reducer can
   SEE that a worker filed it.
2. **Dedup first** (guard-1204@ayoai-mind): run a search that does NOT key only on your own
   phrasing. Three of this ruling's four instances were rediscoveries.
3. **Never file case B by relabelling it C.** The test is not "could I have found
   this only because I was here" — it is "could a reducer on another box observe
   this same thing at all?" If yes, it is B.

Note this ruling ACTS ON A ROLE, so per guard-2783@ayoai-mind state the complement
explicitly: **the reducer is unconstrained by all of the above.** It files freely
in every case; nothing here narrows it. The rule exists only because a worker's
divergent state is merged later and its agenda would arrive unreviewed.
