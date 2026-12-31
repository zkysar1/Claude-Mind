# Rationale: A close needs a landing

Referenced from `core/scripts/gates/uncommitted_work.py` (`landing_answer`, `files_named_in`), `core/scripts/iteration-close.sh` and `core/scripts/tests/test_close_needs_a_landing.py`. It says why a goal's own unmerged commit refuses that goal's close, and why only two answers waive it (g-306-718, on the groundwork of g-115-10704).

## Why the close, and not a later sweep

A goal counted as done when its work was committed and its record said completed. Whether the result ever reached the branch it was made for was then a question no goal owned. Measured on this deployment on 2026-12-15:

- Of 933 pull requests merged since 2026-11-01 whose goal had a completion post, 17% merged after the goal was called done, at the median 69.5 hours after. For those merged since 2026-12-12 it was 52%.
- Of 62 pull requests open that morning, 21 belonged to goals already completed, and 14 named no goal.
- In three weeks this gate found an unmerged commit on 607 closes, and an automatic override passed 408 of them. On 84 the commit was the closing goal's own, 72 of those on the automatic text.

So the fleet's own count of finished work hid the pile it was making. The close is the one moment when someone who knows the work is present and the goal still has an owner. A sweep afterwards can count what was left, but it has to find each one a new owner.

## Why no override text is exempt

The automatic texts say who commits and who pushes. None says who merges. The typed ones mostly said that the pull request was open, which is true and is the problem, not the answer. A drained close is written by a Body that ran none of the work, so it is the one least able to vouch for it, and its refusal is safe: the drain holds the row and tries again later.

Every other finding (a dirty file, another goal's commit) is waived by the same texts as before. Those are about someone else's work, and the g-115-10704 census found that arm noisy.

## Why the answer is an open goal whose record names the work

"Someone will merge it" is what every stranded pull request had. `carried-by: <goal id>` is accepted only when that goal is pending or in-progress (a parked goal lands nothing) and its record names the closing goal or the commit, because whoever takes it must be able to see that the work waits there. The commit must also be on a remote branch: the goal that carries it runs on another box, where an unpushed commit does not exist.

A queue that cannot be read never refuses. The answer stands, and the audit row says it was not checked.

## Why the goal that carries a commit cannot close without it

An answer that ended with the carrier's own close would only move the pile one goal further. So the gate reads the audit rows of earlier closes: a commit left to a goal is that goal's own from then on, although its message names another one. The carrier closes when the commit has landed, or hands it on in the same words. A checkout that does not hold the commit, or a ledger that cannot be read, refuses nothing.

## Why never-lands exists

Work gets dropped or replaced. Or it landed in a form the gate cannot match to the commit: a squash merged under the pull request's title alone and then edited again, or the same change made in another pull request. Without this answer the only ways out would be a false carrier or a merge of dead work. It needs a reason, and the audit row keeps it.

## Why waiting for the goal's own merge is not offered

`core/scripts/gates/defer_self_artifact.py` refuses that wait (g-373-12): a goal that waits for its own merge is hidden from everyone who could do the merge. When the merge cannot happen yet, the goal is not done. It is released and deferred on what opens the merge: the review, the slot, the date.

## Why this goal's own commits have no age limit

The 48-hour window keeps other goals' old branches from refusing a close. A commit that names this goal is this goal's own however old it is, and waiting out the window is not landing. Of 124 goals called done before their pull request merged (same period, titles only), 14 had a pull request already older than 48 hours, so the gate passed them without a word.

## Why an override covers only the files it names

On 2026-12-15 a worker closed g-353-13742 with an override that named two leftovers of earlier goals. The gate waived every dirty file, and five of them held the goal's own fix. It was never committed, the goal read completed, and the fix reached no branch until another session went looking for it. Of 227 typed overrides over dirty files since 2026-12-01, 39 named every file they waived, 112 named some and waived the rest unnamed, and 76 named none.

The worker check is where this is enforced, because the edit log says which files the unit itself wrote. One of the five files was daemon source, which the gate's file patterns did not cover. They do now.

## What it does not see

- A commit whose subject line does not name the goal as `(g-...)`, unless an earlier close left it to the goal. A squash that lists the goal's commit in its body is not the goal's own: the weekly promotion commit of a split repo lists hundreds of goals that way.
- Work that is not a commit: a store write, a deploy, a change in an outside system.
- A recurring goal's close, which never consults this gate.
- A worker's framework commit. It travels on the worker's carrier ref and the recurring carrier drain lands it, so the gate reports it and does not refuse.
- Whether a merged change is live. Merged is the floor here; a goal whose outcome is a live change still has to prove that.

## Cross-references

- `core/scripts/gates/residual_work.py` — the same idea for outcomes a close leaves unmet: the leftover needs an open goal
- `core/config/conventions/defer-routing.md` — what a goal may wait for
- guard-5593 — a closer copies the override the refusal offers, so the order of the remedies matters
- g-115-10704 — the census behind the own-commit arm and the squash-message test
