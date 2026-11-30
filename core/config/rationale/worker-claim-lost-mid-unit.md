# Rationale: Claim Lost Mid-Unit (worker-loop Phase 3.4)

Referenced from `.claude/skills/worker-loop/SKILL.md` Phase 3.4, the "Claim lost mid-unit" section of
`core/config/conventions/worker-loop-rare-branches.md` and the worker branch of
`core/scripts/deadman-directive.sh`. Why Phase 3.4 asks whether the claim is still held and not only
whether the goal was completed, what each verdict is read from, and what each branch does with the
unit's work.

## The measured cases

Source: the relays on the progress_note of g-115-12828 (worker spark captures and two reducer spark
replays, 2026-10-18 to 2026-11-23). They were read, not re-measured, when this was built; the helper's
behaviour is pinned by `core/scripts/tests/test_goal_store_resolve.py`.

| Goal, date | What the record read | Verdicts it maps to |
|---|---|---|
| g-374-763, 2026-10-18 | The stranded-claim sweep released a worker's claim at 07:03:04 (age 125.57 min, "no diary entry after claimed_at") while that session's finished, tested work sat uncommitted in a product-repo worktree. Another Body re-claimed at 07:23:53; the first session's own claim query returned [] while the record read in-progress under another SID. | cleared, then taken |
| g-353-13578, 2026-11-22 | A claim write stalled about 18 min in a daemon write under shared-disk saturation and landed after a second Body's claim, so `claimed_by` named the stalled writer while `executed_by` and `started` were the live executor's. The writer released at 18:36:57; the record read pending and unclaimed for 20 min; a third Body claimed it, released it and deferred it; the executor re-claimed at 19:09:15. No outcome was lost; the goal changed hands three times under one live executor. | overwritten, cleared, taken |
| g-374-2558, 2026-11-21 | Executed by one Body from about 16:34. The record read pending with no claim stamp at 18:48:36 (about 160 min after the claim) while that Body's heartbeat ticked about every 10 min, and release_negatives held no release by it. The loss surfaced at 19:20:29, when the stop hook blocked a turn holding a registered wait that the worker-net gate allows only while the claim is held. | cleared |
| g-374-1415, 2026-11-21 | Pending, no claim stamp, `executed_by_sid` still the first Body's, later claimed by a different Body. The first Body had claimed 2 h 16 min before the clear and its last heartbeat-tick was the loop-top call of its last cycle. | cleared, then taken |
| g-374-2558, 2026-11-22 | A same-agent takeover 8 min after the claim, with the holder's carrier fresh; the displaced Body's later writes were still applied (a warn-only claim-ownership mismatch). | taken |

Only the first case names its cause (the sweep's own release text). For the second the cause is the
late write. For the third and fourth the clearing sweep was not identified; a no-heartbeat bound is a
plausible mechanism for the fourth (inferred, not verified). The fifth belongs to the claim endpoint:
g-374-608 owns admitting a second session while the holder's carrier is fresh. This change decides what a
Body does once it finds the claim gone, whoever took it.

## Why the verdict is read from the claim stamps

A claim is a PAIR of stamps, `claimed_by` (the agent name every Body of an agent shares) and
`claimed_by_sid`, with `claimed_at`; the claim's `--start` also writes `executed_by_sid` and `started`.
Ownership means `claimed_by_sid` equals this session, never `claimed_by` (guard-1460), and an absent sid
fails closed (guard-2889, guard-4434). The record then decides the case:

| Record | Verdict | Branch |
|---|---|---|
| completed, `completed_by_sid` another session | completed-elsewhere | stop |
| skipped, expired, superseded or decomposed | closed | salvage |
| in progress, claim stamp this session's | held | continue |
| claim stamp another session's, this session still `executed_by_sid`, stamp not older than this unit's claim | overwritten | contest |
| claim stamp another session's, any other executor | taken | salvage |
| no claim stamp, this session still the executor | cleared | re-assert |
| no claim stamp, another session the executor | taken | salvage |
| a name with no sid, no executor, a status outside pending and in-progress | unknown | continue |

`unknown` is never a verdict either way: the Body carries on and 4a's close asks again. The evidence
printed is scalars only (the record carries kilobytes of notes), and another session's id is cut to the
8 characters a board post needs.

**Why `cleared` and `overwritten` differ from `taken`.** Where the executor stamp is still this
session's, the work is the session's and the claim is what went wrong, so the move is to take the claim
back (cleared) or ask the stamp's holder to let go (overwritten). Where another session has claimed or
started the goal, the work is a handoff, so the move is to land it and tell the holder (taken, closed).
The g-353-13578 case is the reason the two are not one branch: its live executor, told to salvage, would
have handed its goal to the writer of a stale stamp.

**Since g-115-16445 an older stamp is `taken`, and that trades against the case above.** First-claim-wins
gives a goal to the older `claimed_at`. A Body whose own claim write stalled was told to contest the older,
working holder (g-370-11999, 2026-11-28), which can run a goal twice. So the merge now drops the later
claim's executor stamp, and `claim_state` reads a stamp older than the unit's claim as `taken`. The cost:
`claimed_at` is stamped when the daemon handles the request, so a stalled write from a Body that never
works the goal can carry the older stamp too. That may be the g-353-13578 shape (its `claimed_at` values
are not recorded above). There the live executor now salvages: its work is kept (salvage closes and
releases nothing) and the goal comes back when the stamp's writer releases or a stranded-claim sweep frees
it. `overwritten` remains for a newer, an undated or a within-slack stamp on an unmerged record.

## Why a recurring goal needs the unit's start

A recurring goal's own close pops the claim and sets it pending again, so "pending, no claim stamp, this
session the executor" is also the happy path of a close that landed. `since` (the checkpoint's
`selected_at`, a few seconds after the claim; a 60 s slack covers the gap) dates the last close: a close
since then by this session is `completed-by-self`, one by another session or an undated one is
`unknown`, and with no `since` a recurring goal is `unknown`. `--still-mine` takes `since` from the
checkpoint only when the checkpoint names the same goal.

## Why a loss is confirmed by a reverse lookup

"My claim is gone" is a negative conclusion about the Body's own state, which `verify-before-assuming.md`
wants read by two independent signals. `cleared`, `overwritten` and `taken` therefore print only after
`aspirations-query.sh --goal-field claimed_by_sid <sid> --full`, which filters on the claim stamp where
the first read filters on the goal id, agrees that the goal is not among the goals this session holds. A
lookup that finds the goal turns the answer into `unknown` (exit 2). A lookup that cannot answer leaves
the verdict standing with `confirmed: null`: every branch is non-destructive (a refused claim, a board
post, an append to a progress note), so a loss read once costs at most a refused call. `completed-elsewhere`
needs no second read: `completed_by_sid` is the daemon's first-wins stamp.

## Why the diary line is the mid-unit refresh

`stranded-claim-sweep.py` first asks whether the execution diary holds an entry for the goal after
`claimed_at` (the claim-time breadcrumb does not count): one such entry ends the question. Without
one, a claim younger than 5 min is kept, a foreign-session claim is kept until the 120 min grace passes,
and after that only a live holder with evidence it is on this goal keeps it. The loop's own refresh is
`heartbeat-tick.sh` at the top of each cycle, which a unit longer than the grace never reaches; the
body carrier is refreshed at tool-call cadence, but past the grace a live holder still needs goal
evidence. A per-goal diary line costs one call and is read first, which is what guard-2715 prescribes
before any long step. Phase 3.4 names it at each pause and milestone, with `entry_type observation`,
which the diary accepts. The diary is continuity-tier and per-agent, so the sweep sees a peer Body's
line through the store of record and only a positive hit is load-bearing: write the first line early.

## What this does not do

- It does not stop the sweep, the claim endpoint or any other writer from clearing or overwriting a
  claim; it makes the Body that holds finished work notice and act. The claim-endpoint side is g-374-608.
- It does not give the next holder a live signal: a contest or handoff post is read only if the holder
  reads the board by goal id at its own pauses (g-115-14352, which edits the same Phase 3.4 text). The
  progress_note append is the durable channel meanwhile, read at the holder's next read of the record.
- It does not make the sweeps that clear a claim explain themselves (a release_negatives entry with kind,
  reason and bound on every clear). That is relayed as a spark, not built here.

## Cross-references

- `core/scripts/goal-store-resolve.py` (`claim_state`, `still_mine`, `--still-mine`, `--stranded-unit`)
- `core/scripts/tests/test_goal_store_resolve.py`, `test_worker_loop_completed_elsewhere_wiring.py`,
  `test_worker_loop_rare_branches.py`, `test_deadman_directive.py`
- `core/config/rationale/worker-deadman-net.md` — the wake text this feeds
- `core/config/rationale/claim-hold-evidence.md` — liveness is per session, never per goal
- g-115-12671 — the completed-elsewhere check this widens; guard-5228 — status, outcome_note and
  progress_note writes REPLACE the field; guard-2676 — a worker capability is a scoped call, never a
  transcription
