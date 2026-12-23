# Rationale: The Stop Close-Out

Referenced from `.claude/skills/aspirations-graceful-stop/SKILL.md` D7.02 and
`.claude/skills/stop/SKILL.md` (IDLE steps 1.4 and 3.6, worker step 7.5). Why a stop
tidies up by itself, what each deletion must prove first, and what the agent does with
the block `core/scripts/stop-closeout.sh` prints.

## Why a stop acts instead of asking

Owner directive, 2026-12-16: a person who types a stop is done with the session. A stop
that ends on a list of things to approve keeps them in it, and a stop that ends on a
question the agent could have answered itself hands them work. So the stop saves, deletes
what it can prove is spent, and prints one block. An agent may delete while it runs, so
nothing is gained by forbidding it at the one moment the session's leftovers are known to
be finished.

The one thing that does go to the user is what the agent could not settle: a real
problem, idea or worry. It goes under one heading, `NEEDED BY USER BEFORE STOPPING`, as
a numbered list at the top of the block, so a folded tool result still shows it. On a
normal stop that heading reads "nothing".

## Why every deletion carries a proof and a receipt

Acting without asking is only safe when a wrong delete is impossible or undoable. Each
lane therefore deletes only what it can prove, and writes the line that restores it to
`core/logs/stop-closeout.jsonl` before the delete and the result after it:

| Thing | Proof it needs |
|---|---|
| tracking ref | its branch is gone from the remote (fetch with prune) |
| local branch | merged by ancestry, quiet for the idle period, no open goal names it, and no worktree has it checked out or is rebasing or bisecting it, checked again right before a compare-and-swap delete |
| remote branch | the same, the remote still holds the commit that was judged (a lease the remote itself checks), no open pull request uses it, no local branch of that name survives |
| worktree | clean, every commit its HEAD ever named is merged, quiet for the idle period, not locked, holds no link or junction |

An answer that could not be read skips its lane. It is never read as "nothing there".

## Why what the stopping session made is judged differently

Owner directive, 2026-12-16 (second message that day): a stop may take as long as it needs,
up to an hour or two, and no branch should be left behind. The agent cleans it up, commits
it, or opens a pull request for it before the stop ends. The idle periods above exist
because a stop cannot know whether someone will come back to a branch. For a branch or
worktree the stopping session made itself that question has an answer: the one who would
come back is the one leaving. So for its own things the idle wait and the open-goal hold do
not apply, and work that is already on the default branch by another commit (a squash, a
rebase) counts as merged: `git merge-tree` shows that merging the branch would change no
file there.

"Made" needs three facts that do not depend on each other. One of the session's own
commands made the thing (`switch -c`, `checkout -b`, `git branch`, a `-b` or `--branch`
flag, `worktree add`). This box's reflog shows it created here after the session began.
And origin's branch of that name, if there is one, was first written on this box by a push,
not by a fetch. Each fact closes a case the second review of 2026-12-16 found open:

| Without it | What read as this session's own |
|---|---|
| a making command | a sibling session's new branch whose name this session only typed (`git log fix`, the word "fix" in a commit message) |
| the reflog time | a branch this session re-created by name that is older than it |
| the push check | a local copy of somebody else's branch made from `FETCH_HEAD` or a sha, and with it origin's branch of the same name |

The stop's own fetch stores every branch new to this box, so "the tracking ref is new since
the session began" proves nothing; only the reflog's "update by push" does. Every test
errs the same way: a thing this session did make but whose making it cannot show (a script
built the name from a variable) is treated as somebody else's and follows the ordinary
rules. It is kept with its reason, never deleted early. With the record unreadable nothing
is called the session's own. All agents share one git identity on a shared checkout, so an
author name proves nothing here.

One limit stays. A session forked from another carries its parent's commands in its own
record, so a branch the parent made reads as the fork's. The fork's stop then lists it to
finish, and `--retire` would accept it. The archive and the decisions-board post are what
make that recoverable.

Nobody else's unfinished work is listed for the stopping agent, and none of it is deleted:
its maker's stop lists it.

## Why the stop comes back in rounds

What the session made and did not merge cannot be settled by a script: landing it, opening
a pull request or deciding it is not wanted are the agent's calls. So the block lists those
things under `YOURS TO FINISH BEFORE THE STOP ENDS` and its last line reads `RUN AGAIN`. The
agent does them and makes the same call again. Each real run writes its verdict to the
ledger, and the next run counts the `RUN AGAIN` rows this session has just written in a row.
After `max_rounds` the run is the last one: whatever is still open goes under the user's
heading and the stop ends. The owner's first directive still holds: a stop must not seem to
go on forever, and the user is asked nothing the agent can answer.

A dry run is no round. A worker Body's rounds are their own section below. A stop that lands
in reader mode passes `--final`, because a read-only session can finish nothing. A run with
no session id is the last one, and so is one whose ledger row could not be written: the
rounds are counted from those rows, and a count that cannot be kept would ask for ever. Lanes that ran
out of time or hit a per-run cap say so as "not reached", never as "kept", and that alone
is a reason for another round.

## Why retiring archives on origin before it deletes

A branch whose work is not wanted still holds commits nothing else holds, so deleting it is
a delete in the sense of `.claude/rules/archive-before-delete.md`. `--retire` pushes the tip
to `refs/retired/<date>/<name>` on origin, reads that ref back from origin, writes the
restore line to the ledger, and only then deletes the branch on the mirror, on origin and
here. It is a move-aside inside the store the branch already lived in, not a second backup
copy. Before the delete it also posts the decision, with the commit and the reason, to the
decisions board. A deleted branch whose commit a goal cites would otherwise read as work
that never landed, and the next agent could land again what was dropped on purpose
(guard-6043@ayoai-mind); the ledger is one box's file, the board is shared. No post, no
delete. The archive ref is deleted `retired_keep_days` whole days after the day in its
name, the owner's period for a deliberately deleted thing (guard-8026@ayoai-mind). Only the
branch's maker may retire it, and never the default branch, a protected name, a branch in
use, one an open pull request uses, or a branch on origin that this box did not push: a
same-named branch somebody else pushed is theirs. When this box and origin hold different
tips both are archived and the restore line names both.

## Why a chat stop lists unreviewed code and never waits for a review

Inside the loop a gate sends deep code changes to a fresh-eyes review. A chat session has no
such gate, so its code reaches the shared remote at its stop with no second look. The stop
says so, and says no more than one bounded thing: the code files this session's own commits
changed whose text, as it now stands, no fresh-eyes record covers. The session's commits are
the ones its commit-making calls reported plus every commit whose message carries a session
line the session wrote. A sha in any other output (a log, a goal record, a ledger it printed)
is one it only read about and is left out, however new.

The review is optional (owner, 2026-12-17). The files are named in one plain `Review:`
line, in every round, and that is all: an unreviewed file never sends the stop round again
and is never put under the agent's heading or the user's. For one day the stop asked for the
review, as a lettered item that kept it going round until a review record covered the
files. The first real stop under that rule turned the item into a review of whole files by
several subagents, which the owner stopped: a person who stops a session is done with it,
and a review nobody chose is the stop wanting to continue. Whoever wants the review runs
the fresh-eyes-code skill on the listed paths. `stop_closeout.review_at_stop: false` drops
the line as well.

A stop can still go round for other work, so the line keeps its memory between rounds. A
file reviewed after the stop first listed it counts as done even when the review's fixes
changed it again. "After" is read on the review records' own clock: the stop keeps the
newest record time it saw when it first listed the files, so no box's time zone enters the
comparison. Each agent has one review record and the next review replaces it, so the ledger
row of each round also keeps the files that round saw reviewed; without that, a file
reviewed in an earlier round would be listed again once a later review replaced the record.

## Why a mirror loses a branch first

Where a second remote mirrors origin and syncs back to it, a branch deleted only on
origin is re-created by the next sync. So a remote named in `mirror_remotes` that holds
the branch at the same commit is deleted first, and a mirror that refuses, holds another
commit or does not answer leaves the branch everywhere.

## Why one gone worktree record keeps every worktree

The worktree teardown ends by pruning every gone worktree record, and pruning a record
deletes its reflog. A record whose reflog names an unmerged commit would lose that commit
as a side effect of removing an unrelated worktree, so while one such record exists no
worktree is removed.

## Why a deleting call keeps its whole timeout

The run has a time budget so a stop cannot hang. Cutting a delete halfway is worse than
not starting it, so a deleting call starts only with its full timeout left and then keeps
it. What did not fit waits for the next stop.

## What the agent does with the block

- Runner stop (D7.02): if the block opens with the heading and a numbered list, repeat
  that list word for word as the text in front of the last two calls of the stop
  sequence; otherwise write no text. Add a line there only for a real problem, idea or
  worry the agent itself could not settle.
- While the block's last line is `RUN AGAIN` (any path): do every lettered item it lists
  without asking the user, then make the same call again.
- Chat stop: end the reply with the block and nothing after it.
- Worker stop: finish the remaining stop steps, then put the block in front of the
  final output line.
- In every case: ask nothing, offer nothing, start nothing.
- A call that was cut off prints no block. That is itself one numbered line under the
  heading, because the save and tidy-up may not have finished.

## Why a loop on another machine is not always the user's to act on

Agent state is per machine, so a stop typed on one box never stops a loop that runs on another.
When the stop names an agent this session is not bound to, the user meant that agent's loop and
nothing stopped it: that goes under the heading. When the session is bound to the named agent,
the user is closing their own chat session and the loop elsewhere is expected: one plain `Loop:`
line says so. Measured 2026-12-16: a dry run from a chat session of an agent whose loop runs on
another box listed that loop under the heading, which would have repeated at every chat stop on
that box. Only the session's own binding decides. The agent name in the environment does not,
because the stop skills pass it as a prefix.

## Why a worker Body's stop goes round too

A worker Body used to run the close-out once and leave what it found. The owner's ruling of
2026-12-16 is that a worker cleans up after itself as a reducer does, within reason: its
branches, its worktrees and what it pushed are not left for somebody else. Three things differ
from a reducer, and each follows from how a worker's work travels.

- **Finished means "in this Body's checkout".** A worker never merges into the shared branch;
  its carrier ref takes its checkout to the reducer. So a branch or worktree of its own is
  finished once HEAD holds its commits, and the block tells the agent to merge it there.
- **On the remote it deletes only what it pushed itself, and only while origin's carrier ref
  holds its checkout.** Before that, the pushed branch can be the only copy of the work on
  origin. Every other merged remote branch is left to a reducer's or a chat session's stop.
- **A checkout that is not on its carrier ref is the first thing to finish.** The reducer
  deletes a carrier ref it has merged, so a missing ref alone proves nothing: the push leaves a
  marker naming the commit and the session, and that marker tells a drained ref from one never
  written.

The rounds run before the stop's last two steps, because closing the Body cannot be undone.

## Why the other repos are read only for what this session made

An agent's work is not only in this repo: it branches, commits and leaves files in the other
repos it may write to. Those repos belong to several sessions and often to people, so the stop
reads them more narrowly than its own. It opens only the repos this session's own record
names, and only their main checkouts. Inside one it judges nothing but what the session made:
its branches and worktrees by the same three facts as here, its commits that reached no
remote, and loose files its record shows it edited. Nobody else's branch is listed there, no
gone worktree record is pruned there, and origin is asked only when there is something of the
session's to judge. A repo not reached in time is named as not read, never as clean. Retiring
a branch there archives on that repo's origin; the notice is posted from this one.

## Why a Mind with no remote is tidied against its own branch

Nobody has to keep a Mind on a host. Until 2026-12-17 a repo with no `origin` remote read as
"the remote could not be read": no branch or worktree was judged, the first run was the last,
so the session's own unfinished things went straight to the user, and a chat stop told the
user its push had FAILED and to run `git push origin main`. None of that was a problem the
user had. Now "merged" is judged against the repo's own `main` or `master` (`judge_ref`):
the commit is the whole save, a branch or worktree is finished once its work is on that
branch, the stop goes round like any other, and nothing about the missing remote is listed.
Retiring keeps the archive as `refs/retired/<date>/<name>` in the same repo, created only
(an archive of that name from the same day is never written over), read back, restored with
`git branch <name> <ref>`, and expired after the same keep period. It is the same move-aside
inside the store the branch already lived in. A repo with no remote and neither branch name
is left alone and says so. A host that gives a stop a short reserve can set
`stop_closeout.max_rounds` to 1.

A remote that is configured and does not answer is still "could not be read": the lanes
stand down, as before. The two are told apart by the config, never by a failed fetch.

## Why a chat stop names every commit of its own

`session-close-push.sh` publishes what it is told is this session's and takes any other
unpublished commit for another session's. The stop used to name only the commit it had just
made, so a chat session that committed along the way had its earlier commits counted as a
sibling's: the route went only-session, they stayed on the box, and the block said they
were not this session's. The stop now reads the session's own record first and names every
commit its commands reported or signed with its `Claude-Session:` trailer since it began
that HEAD holds and origin's branch does not, oldest first, with the stop's own last. A sha
is read only from the output of the session's own commit-making calls (`git commit`,
`cherry-pick`, `revert`, `am`, `merge`, `pull`, and the scripts that commit). Before
2026-12-18 it was read from any line of the record, so a sibling's unpublished commit, made
after this session began and only printed by a log or a goal record it read, was named and
pushed as this session's (research PR 998). A sha the session only read about is never named.

When the push went onto origin's tip because somebody's uncommitted work was in the tree,
the block says in one note that origin was not merged into this checkout and how many files
held it off. That is a fact for the next session, not something for the user to do.

## Cross-references

- `core/config/rationale/session-close-push.md`: how the route is picked
- `core/scripts/stop-closeout.py`: the proofs, in code and in its docstring
- `core/config/aspirations.yaml` `stop_closeout:`: the switches, idle periods and caps
- `.claude/rules/archive-before-delete.md`: a merged branch and a clean merged worktree
  hold nothing that is not already on the default branch; the ledger is the receipt
- `core/scripts/repo-hygiene-sweep.py`: the classifier this reuses for "merged"; a
  squash-merged branch the stopping session did not make stays with that sweep
- `.claude/skills/fresh-eyes-code/SKILL.md` Phase 5b: the review record the stop reads
