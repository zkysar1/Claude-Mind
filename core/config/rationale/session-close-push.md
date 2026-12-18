# Rationale: The Session-Close Push Route

Referenced from `.claude/skills/encode-session/SKILL.md` Phase Final.5 step 2 and from
`core/scripts/session-close-push.sh`. Why the session-close push picks its route by the ahead
count, and why at depth it ships one cherry-picked commit instead of the branch (g-115-15166).

## Why Final.5 could not keep `iteration-push.sh --min-commits 1`

That call pushes the CURRENT BRANCH. A worker box never pushes main (guard-3423), so its main runs
far ahead of origin: a partner agent measured one laptop at 391 commits ahead and 0 behind, with 840
`--no-push` runs, 10 carrier-ref pushes and no push of main in its `iteration-push.log`. The
tree difference was 8 files, among them a superseded goal's code. iteration-push.sh's stranded-depth
alarm (25) only WARNS, on purpose (g-115-2398: the loop's drain must never be blocked), so the call
would have published all 392 commits. guard-1145 forbids exactly that without a store check and an
owner notice, and an assistant session close is not the place to hold either.

## Why the ahead count is the test

`AHEAD = rev-list --count <origin tip>..HEAD`, compared with `ITERATION_PUSH_BULK_ALARM` (default 25).
It is derived from git alone, is the same number guard-1145 and the alarm already use, and the
default lives in two places that a test pins equal. Two candidate tests lost:

- *No "pushing main" line in the box's log.* Measured on a worker box on 2026-11-18: its log
  (2026-08-06 to that day, 14,556 lines) holds 28 "pushing main" lines (1 to 15 commits ahead, the last
  on 2026-10-07), 333 carrier pushes, and main stood 88 ahead (21 later that day: origin's history holds the reducer's
  merges of this agent's worker refs, the likely cause, inferred and not verified). This test would have called that box a
  main-pusher and let an 88-commit push through. A rotated or absent log reads the same way.
- *A carrier ref pushed from this checkout.* A network call, and a ref is keyed by agent and session,
  not by box.

Below the depth, when the caller named every unpublished commit, the old call runs unchanged. A cherry-picked copy costs something: the local commit
and the shipped one are two commits with one change, so a local edit of the same hunk made before the
next sync merges origin in conflicts. That price is for a box whose main is not meant to go out, and
the depth is the point where the old call stops being a normal push. An unreadable count is "unknown"
and takes the only-session route, never the normal one: the normal route is the one that can publish
the whole branch. The depth is guard-1145's line, not a promise that nothing under it is published: a
live dry run at 21 ahead took the normal route and reported `WOULD push main -> origin (21 ahead ...)`.

## Why a commit the caller did not name also takes the only-session route

alpha's field reading of g-378-18892 (2026-12-16, a chat /stop on a checkout several live sessions
share): at ahead=2, one sibling session's unpublished commit plus the session's own, the depth rule
picked the normal route, which would have merged 673 commits into the shared tree and published the
sibling's commit. Run with `ITERATION_PUSH_BULK_ALARM=1` it shipped only the session commit. The
depth stands for "this box's main is not meant to go out"; it says nothing about whose commits they
are. A commit HEAD holds that origin lacks and the caller did not name with `--commit` is, at an
assistant close, another session's, and guard-7751 (a sibling session's in-flight work is never
committed under yours) holds for publishing it too. So such a commit makes the route only-session at
any depth, and a run that names no commit publishes nothing while one is present.

Chosen over a census of live sessions because none exists for chat sessions (fleet-live-bodies
covers worker Bodies), and the commit set is read from git alone, like the depth. `--whole-branch`
keeps the old rule for the one caller whose unnamed commits are its own: stop-closeout's runner path,
re-pushing its loop's leftovers after graceful-stop D6.65.

The price of the cherry-pick (two commits for one change, below) now reaches boxes under the depth
too, but only where the alternative was publishing another session's commit or merging under
somebody's work.

## Why work in progress in the tree also takes the only-session route

Until 2026-12-17 a checkout whose only unpublished commits were the session's own took the normal
route whatever else was in the tree, so a chat session's close merged origin into a tree other
sessions were editing. The third fact closes that: tracked files outside the agent dirs that hold
uncommitted changes. The caller commits its own work before it calls, so what is left is somebody
else's work in progress, and the normal route either merges origin under it at a moment its owner
did not choose or is refused by it and publishes nothing. With any such file the route is
only-session: the commit reaches origin and the tree is not touched.

A "too far behind origin" rule was considered and dropped: at this fleet's commit rate every long
chat session is far behind by its end, so the rule would have ended the session-end pull everywhere,
and distance says nothing about whether anybody is working in the tree. Uncommitted work does. The
agent dirs are left out of the count because their churn is the box's own bookkeeping, present on
every box at every close, and `iteration-push.sh` settles it by itself. Untracked files are left
out because a merge refuses to overwrite one and changes none. `--whole-branch` does not count it:
a runner's loop merges every iteration by design. guard-7510's daemon-recycle risk on the merge
itself is unchanged where the normal route still runs.

## Why a commit origin already holds is not counted as unnamed

An only-session ship leaves the local commit and the shipped one as two commits with one change.
Counted as unnamed, that local commit would send every later close in that checkout down the
only-session route, so the checkout would never take the normal route, and never pull, again. A
one-parent commit whose own change applied to origin's tip leaves origin's tree as it is has
nothing unpublished in it, so it is skipped. Past the depth nothing is asked: the route is settled.

## Why the normal route falls back, and only when its merge did not land

`iteration-push.sh` can decline without failing: its merge defers on a tree it may not move (an
untracked file in the way, a lock, a held merge) and its push then has nothing it may send, exit 0.
Before 2026-12-17 the script ended there by `exec` and the session's commit stayed on the box with
no word said. Now the script reads origin again: when a named commit is still off origin and
origin's tip is not in this checkout, the merge did not land, and the commit goes the only-session
way, which needs no merge. When the merge did land, whatever stopped the push (a gate, the network)
would stop the other route too, so the normal route's exit code stands.

## Why a repo with no remote is route no-remote, exit 0

Nobody has to keep a Mind on a host. In a repo with no `origin` remote the commit is the whole
save, so the script says `ROUTE no-remote` and exits 0 before it reads anything else; the remote
is read from the config, so one that only does not answer right now is never mistaken for none.
Before 2026-12-17 this case fell through to the branch push, and every chat stop of such a Mind told
its user the push had FAILED and to run `git push origin main`. `iteration-push.sh` says the same
thing in the loop instead of "do the first push manually".

## Why the only-session route is a merge-tree cherry-pick

`git merge-tree --write-tree --merge-base=<commit>^ <origin tip> <commit>` is a three-way merge whose
base is the commit's own parent, so it applies the commit's change and nothing else: local changes
made earlier on other lines, and every unrelated local commit, are absent from the result. Probed on
git 2.43.0: a clean merge prints only the tree id; a same-line change on origin exits 1 with a
CONFLICT line; running it again after the commit landed returns origin's own tree, which is how a
repeat run is told apart from a new one. It writes objects only. HEAD, the index, the worktree and the
tree lock are not involved, so a co-resident session and the sync tick are undisturbed.

It generalizes the hand procedure of rb-101609 (a temporary index, `read-tree`, `update-index`), which
fits ADDED files only. `merge-tree` also runs the registered merge drivers on 2.43.0 (the note in
`worker_ref_port.py`, rb-6101), so a ledger path merges as it would in a real merge.

The push is the one irreversible step, so the property that justifies it is checked first: exactly
the commits built sit over origin's tip, the tip is their ancestor, and the shipped diff touches only
paths the session's own commit(s) touched. A shim that strips `--merge-base` (the merge then spans the
whole unshipped history) is refused by that check in `test_session_close_push.py`.

## Decision on iteration-push.sh refusing (the goal's third question): no

Three callers push the branch: `iteration-close.sh` (the reducer's close), graceful-stop D6.65 (the
reducer, `--min-commits 0`) and this one. None passes a role, so the script cannot tell a reducer
draining a backlog, which guard-1145's own remedy path allows after a store check and a notice, from
an assistant closing a session. A refusal at 25 would block the reducer's drain, and this caller, the
only one that is not a reducer, is now routed around. On the worker box measured above the alarm line
appears 0 times in 14,556 log lines, so there is no firing history to weigh either. A fleet-wide census
was not run.

## Not verified

Other boxes in this state; git 2.40 or newer on every box (the route refuses and leaves the commit
local when `merge-tree` rejects the flag); a custom merge driver on a ledger path pulling in rows the
box has not published; what the carrier consumer does with a commit like the superseded goal's; the
identity of the shipped commit: its author is the local commit's, its committer is the checkout's
configured identity.

## Cross-references

- rb-101609, rb-100673, rb-7409 — the hand procedures this script packages
- guard-1145 (no unreviewed bulk push), guard-3423 (a worker box's main is never pushed), guard-3541,
  guard-7751 (a sibling session's in-flight work is not yours to ship)
- `core/scripts/worker_ref_port.py` — the reducer-side port onto HEAD (the other direction)
- `core/scripts/iteration-push.sh` — BULK_ALARM, `--push-worker-ref`
- `core/scripts/tests/test_session_close_push.py` — outcome 2's test, and one test per section above
