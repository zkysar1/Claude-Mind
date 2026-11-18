# Rationale: Claim Hold Evidence

Referenced from `core/scripts/stranded-claim-sweep.py` (the foreign-session branch,
change 1) and `core/scripts/abandoned-claim-check.py` (`--apply`, change 2). Why a
live session no longer keeps every claim it holds, and why the claim lane now
releases from any agent's loop. Both changes are from 2026-11-17 ("claim take-back").

## Why liveness alone no longer keeps a claim (change 1)

A fresh body-heartbeat carrier, or a fresh holder transcript, is a fact about a
SESSION. A session can hold several claims and work one of them. Before change 1,
past the 120-minute foreign-session grace, liveness kept every claim the session
held, for as long as the session lived. Measured 2026-11-17: one claim had been held
108.8 h by a session that was alive, and the sweep could not tell idle from working.

So past the grace, a live holder keeps the claim only with evidence it is on THIS goal:

- **(a) its team-state row.** `in_flight_bodies[<claimed_by_sid>]` in this agent's
  shard names the goal. The reducer `in_flight` row also counts, but it carries no
  sid (guard-6256), so it counts only when its `claimed_at` lies within -2..+15 min
  of the goal's `claimed_at`. Only the claim that named `claimed_by_sid` stamps it
  there.
- **(b) a coordination post.** A post within `--progress-window-hours` (default 24)
  that names the goal in its TAGS (the exact id, or `<word>:<id>` split at the first
  colon), or in its TEXT right next to a pull-request reference (next section).
  Claim and release posts never count. They say who holds the goal, not that anyone
  works it.

### Why text counts only next to a pull-request reference

Any other text mention is the false-fire class of rb-101598: digests, dependency
lists and sequencer notes name many goals at once. On 2026-11-17 text-only posts
named the goals of 10 of the 12 claims held past the grace. Counting them would have
changed one verdict, at 12 h and 24 h, and that post was a status digest listing the
goal as a dependency of another goal.

One text shape does carry the signal. A merge-line post names a goal right beside a
pull request when that pull request is the goal's own work moving through the line.
The same morning a dry run would have released a claim whose holder had pull
requests queued in that line: the sequencer named the goal in text only, with a file
name between the goal and the pull request. So `_pr_ref_next_to_goal` accepts the
goal id and a reference at most 25 characters apart, in either order, with no clause
break between them:

- a reference is "PR 413", "PR (#983)", "PRs 12", "pull request 9", or a bare
  "#983" of two digits or more (a one-digit hash and a date are not);
- a clause break is a full stop before a space or the end, a semicolon, or a
  newline, so the dot inside a file name is not one;
- the id must stand alone: "<id>-holder" or "sub-<id>" is another token.

The reason names the reference it matched ("named in its text next to PR 413").
Like a tag, the rule can only keep a claim, never release one. Replayed through the
production function itself (guard-4323) over the same 30 days, it admitted 3018
posts naming 852 goals and turned 4 of the 256 releases into keeps at 24 h (158
released sooner becomes 154); 4 at 12 h and 9 at 6 h.

The error it accepts is a false keep: a post that lists another goal's pull request
right beside this goal keeps this claim while that post stays inside the window.
Tightening against it would trade it for false releases, and a release is the
verdict this sweep acts on, so that is the dangerous direction (rb-9535). The rule
classifies a mention by why the text names the goal, not by the substring
(guard-1850). It is still no place to park a claim (rb-12760): the post must be
fresh inside the window, and a goal that waits on other work says so in
`blocked_by`.

Without evidence, the claim falls through to the existing gates (background work,
authoritative diary, completed-not-closed) and is released. The announcement says
the holder was alive but not on this goal, and that it can re-claim.

### Why an unreadable store keeps

A read that cannot show the ABSENCE of evidence cannot authorize a release
(guard-980). These all keep for this run and record why:

- a shard read that came from the mirror and does not name the goal;
- a failed board read, an empty window, a plain-text reply, or a line that does not
  decode.

A mirror row that DOES name the goal still keeps, because keeping is the safe
direction. Each store is read at most once per run, and only when a live holder past
the grace first needs it. The run treats both as snapshots, like the carrier memo.

The board reply is `ensure_ascii=False`, so a post's text can carry a raw U+2028,
U+2029 or U+0085. The reader splits on LF only (guard-7881). `str.splitlines()`
would cut such a post into pieces and leave the whole window unverified, which
silently turns the board test off (the 30-day board held five such characters).

### Why 24 h

The W replay (board half only; row history is not kept, so "sooner" is an upper
bound) covered 256 sweep releases held 120 min or more over 30 days:

| W | released sooner | kept to the same release | median sooner | p90 sooner |
|---|---|---|---|---|
| 6 h | 207 | 49 | 6.2 h | 31.2 h |
| 12 h | 178 | 78 | 8.3 h | 32.7 h |
| 24 h | 158 | 98 | 8.6 h | 32.5 h |

On the 12 live claims past the grace that day, all three windows gave the same
verdicts: 7 kept by row, 4 kept by tagged posts, 1 released. 24 h keeps twice the
claims 6 h keeps (98 against 49), the safe side while row history is unmeasured, and
it still returns an idle session's claim within a day of its last tagged post.

## Why the dead-holder release takes the row reaper's rule (change 2)

The second class of `_abandoned_claim.py` is a claim whose own `in_flight_bodies`
row outlives its holder. The release must also delete that row, or every agent's
`partner_held_ids` keeps hiding the goal. `aspirations-release.sh` clears only the
CALLER's rows. A stale carrier is also what a live Body with a broken heartbeat
writer reads, so the release takes the bound for deleting a row, not the claim
threshold (rb-11888 step 5; `body_row_reaper.DEFAULT_REAP_STALE_MINUTES`). The
release needs all of these:

- the carrier verdict is `stale`;
- the holder wrote that carrier itself (guard-358);
- it was read from the store of record (`read_via` authoritative);
- it is at least that bound old;
- the team-state read was authoritative.

`absent` (it may never have synced), `closed` and `fresh-wrong` stay leads for a
reader. The row is removed only when an authoritative re-read still shows it naming
the goal. That write has no compare, and it stamps the holder's `last_active`
(guard-3604).

## Why a re-read, and the window that remains

For a caller that is not the holder, the release route only warns. Its in-lock
compare exists only for a worker, and using it would mean posing as the holder. So
each release is a compare-and-set as far as the daemon allows (guard-5423,
guard-7486, guard-7501):

- re-read the one goal, and release only while `claimed_by`, `claimed_by_sid`,
  `claimed_at` and an open status all match the scan;
- read `had_claim` from the response: only a release that found the claim posts
  the announcement, and only for a world goal (guard-1610).

The window left is between the re-read and the release's file lock. A re-claim from
another box that has not merged yet lies outside any local compare.

The releases run in-process through the daemon client, not a bash subprocess
(rb-225). The wrapper therefore no longer loops over `aspirations-release.sh`. That
script's caller-side steps clear the CALLER's own rows and checkpoint, and none of
them applies to taking back another session's claim.

## Cross-references

- rb-11888 (dead-holder procedure), rb-101597 / rb-101598 (merge-line posts; text matching),
  rb-9535 (which error direction is dangerous), rb-12760 (a claim is not a parking spot)
- guard-980, guard-358, guard-3604, guard-1610, guard-5423, guard-7486, guard-7501,
  guard-6256, guard-7881, guard-1850 (classify a mention by why), guard-4323 (replay
  through the production function)
- `abandoned-claim-lane.md` (the lane's first class and keep-safe conditions)
- `.claude/skills/aspirations-precheck/SKILL.md` row 0.5b.23 (the lane runs with `--apply`)
- `core/scripts/tests/test_stranded_claim_sweep_goal_evidence.py`,
  `core/scripts/tests/test_abandoned_claim_apply.py`
- `core/scripts/claim-quiet-report.sh` (change 3, step one, read-only): how long held
  goals go without a progress signal, counting posts with this sweep's own matcher
