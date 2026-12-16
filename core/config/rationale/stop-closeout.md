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

## Cross-references

- `core/scripts/stop-closeout.py`: the proofs, in code and in its docstring
- `core/config/aspirations.yaml` `stop_closeout:`: the switches, idle periods and caps
- `.claude/rules/archive-before-delete.md`: a merged branch and a clean merged worktree
  hold nothing that is not already on the default branch; the ledger is the receipt
- `core/scripts/repo-hygiene-sweep.py`: the classifier this reuses for "merged"; a
  squash-merged branch stays with that sweep
