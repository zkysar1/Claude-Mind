# Rationale: Worker Park (the resumable wind-down)

Referenced from `.claude/skills/worker-loop/SKILL.md` Phase 0.5 (reducer-liveness
poll), Phase 1 (SELECT returned no goal) and Phase 2 (CLAIM resumes). Why a worker
Body PARKS instead of closing, why the park never stages, why the recorder call
is load-bearing, and why resume happens at the claim rather than at the poll.

## Why park rather than close — reducer gone (g-306-291)

The wind-down DECISION is right and unchanged: with no reducer, claiming and
executing accumulates work nobody will ever merge (the reducer is the only Body
that runs generalize-down). Its TERMINALITY was the defect. Measured
2026-08-14/15: a reducer stalled 15.7h, the worker closed durably, and when the
reducer RETURNED THE WORKER STAYED CLOSED — `body_state: closed-pending-merge`
makes Phase -0's gate refuse every further unit and only a user-only `/start` of
a NEW session reopens work. Recovery cost is one human `/start` PER worker, and
the incident's own email says it verbatim: "I cannot run it from a closed worker
Body here." The pre-g-306-291 wording called that cost "parks the remaining queue
on a human who does not know they are needed" — `park` then meant STRAND; it now
names the RESUMABLE state, which is why the close path says "strands" instead.

## Why supply exhaustion parks too (g-353-73)

"A worker with no work is finished, not waiting on anything" held for a single
Body and is false on a fleet. Measured 2026-08-29 on a fleet box (reducer + 7 workers):
an aspiration's tail had every pending goal claimed or dependency-blocked, so
within minutes four workers read 0 SELECT candidates, took the genuine-close path
and sat dead at the idle prompt; 25 minutes later SELECT ranked 18 candidates
(sibling claims released, a new aspiration filed). A same-SID `/start` re-kick
could not reopen them (Phase -0 closure gate); recovery was a fresh session per
worker, by hand. The supply gap was TRANSIENT and the close was PERMANENT — the
same asymmetry as the reducer case, from the other side. A wrong park costs one
hourly poll; a wrong close costs a human who does not know they are needed.

Both triggers therefore share one mechanism, one manifest state, one cap, one
recorder path, and one wakeup shape. The close conditions NARROWED twice and
never widened: g-306-291 made rc=1 park instead of close; g-353-73 made
SELECT-exhausted park instead of close. Exactly ONE sentinel writer remains — an
EXPIRED park — so the invented-close conservatism (guard-3479) is untouched, and
parking must never acquire a soft edge for anything else (context pressure, unit
count, "the next goal will not fit" are neither close nor park conditions).

## Why resume happens at CLAIM, not at the poll (guard-4184)

`body-manifest.py resume` CLEARS `parked_at`, and `park` on an already-parked
Body preserves the ORIGINAL stamp — the cap is a PATIENCE cap (total elapsed
duration), not a liveness clock. If the hourly re-entry resumed on "reducer
alive" and then re-parked on "no goal", every poll would restart the clock and a
supply park could never expire. So the poll never resumes: rc=0 means "continue
to SELECT", and the Body is resumed by the thing that ends the wait — a
successful claim in Phase 2. Until a claim lands the Body IS still idle, so the
reason file (below) correctly keeps reading EXPECTED_IDLE. (A Body that already HOLDS
a goal is not idle and has no claim to land: `park-due` resumes it, see "A parked Body
that holds a goal resumes at its re-poll (g-115-14761)".)

The resume runs INSIDE `aspirations-claim.sh` (`_post_claim_effects`), with the
reason-file `--clear` beside it, so no claim path depends on a prose step
(g-375-257). Phase 2 used to ask the Body for two hand-run lines. On 2026-11-06
one worker Body had not run them at any claim since 11:31Z: its manifest read parked through
every claim, so the stop hook's park valve let six turn-ends go in 10 h, the last
one holding a goal, and the Body slept to its hourly wake.

## Why the recorder call is not optional bookkeeping

It is what stops the fleet sweeper emailing the user that this box is DEAD.
Measured against the installed `world/scripts/fleet-liveness-sweep.py`:
`classify()` returns EXPECTED_IDLE on `session/last-stop-reason` BEFORE it
reaches the heartbeat-age branch, and its `--stale-min` default is 45 while a
park re-polls at 3600s. 60 > 45, so with no reason file a correctly-parked Body
is DEAD_LOOP for ~15 minutes of every hour — the exact inversion the parking work
exists to remove: the user must read "parked", never "dead". `worker-body-parked`
is in the recorder's NO_NOTIFY_PATHS, enforced INSIDE `record()`, so a forgotten
flag cannot mail the user hourly about a box that is fine and self-resuming. The
EXPIRED close records `worker-park-expired`, which DOES email: from a closed Body
`/start` is user-only and a human now genuinely has to act.

## Why the reason file is cleared on resume

Every OTHER writer of `session/last-stop-reason` stops the loop for good and
hands recovery to `/start`, which clears it via `session-manifest-clear.sh` — a
park→resume never goes through `/start`, so nothing else would ever remove it. A
resumed Body would then work normally for days while the sweeper kept reading
EXPECTED_IDLE, suppressing the alert for a LATER genuine death. Dropping the
`--clear` disables a detector rather than leaving litter. It is idempotent and
never raises, so it is safe on a resume that never parked through the recorder.

## Why the park never stages the WM

The goal that filed g-306-291 asked for "the SAME durable handoff as today:
board post, staged WM, pushed ref". Staging queues the Body for merge, and a
Body queued for merge that then keeps working is the hazard
`close_body_on_genuine` exists to prevent, in its own words: the reducer "merges
+ marks `merged`, then the worker keeps diverging into a now-merged manifest
that the sessions-pass never revisits." A parked Body intends to resume BY
CONSTRUCTION. Divergence is still safe: an abrupt death mid-park stages via the
stale-binding path, and an EXPIRED park runs the ordinary genuine-close path,
which stages and pushes through the one existing writer.

## Why expiry fails toward staying parked

An unreadable or missing `parked_at` reports not-expired. Treating it as expired
would durably close a Body on a field-format problem, and a wrong close is the
unrecoverable direction; a long park is visible on the board and costs an hourly
poll. The cap is `body-manifest.PARK_MAX_HOURS` (60h) for either trigger.

## Why the poll is the right place, and not a new detector

Measured 2026-08-08: the reducer is ALREADY observable cross-box by two
independent means — its per-SID body-heartbeat carrier (`heartbeat-tick.sh`
writes it for EVERY Body including the reducer, peer-readable) and the
runner-claim endpoint, which publishes agent_state + heartbeat age and which the
poll already reads every cycle. Detection was never the gap. The gap is that no
layer converts an observation into something a human or a queue sees: Layer C
(`trailing-text-detector.py`) has exactly one runtime caller, `stop-hook.sh`, and
the Stop hook is what a text-death prevents from firing; the peer-side
WorkerStallProbe runs ON the reducer, so when the reducer is what died the
reporter is the corpse. The poll's rc=1 branch is the one place a live process
holds the fact that the reducer is gone — hence "post FIRST, then park". Post on
the FIRST park only: an unconditional post emits ~24 identical messages per day
per worker into the channel a human reads to find out the reducer is gone.

## The three terminal shapes

A completed work unit ends on the deadman PAIR (`ScheduleWakeup(…, 600, noop=false, reason="deadman resurrection net")` then
`Skill(worker-loop)` last). A PARK ends on `ScheduleWakeup(<park-resume prompt>,
3600, noop=false, reason="park re-poll")` and nothing after it — that wakeup IS the auto-resume, and the platform
keeps ONE pending wakeup (replace-slot), so the park poll is also the net. A
genuine CLOSE (an expired park, a user stop) ends on a Bash echo and arms
nothing: nothing should wake a closed Body. A park turn that forgets to arm is
indistinguishable from a close and needs exactly the human `/start` this
mechanism exists to remove. The stop-hook worker-net stands down on the parked
manifest (`gate=worker-net-body-parked`), so the park turn-end is ALLOWed.

## Never-promote

No rc of the liveness poll yields "become the reducer". Every ambiguous signal
resolves toward wind-down, because winding down loses nothing (the Body's
divergent WM stays live and unstaged across the park and reaches the reducer at
the eventual close — genuine, expired, or the stale-binding path) while
continuing without a reducer accumulates work that is thrown away. Parking makes
the bias cheaper still: the cost of a WRONG wind-down used to be a human `/start`
per worker and is now one hourly poll. Relaxations of NEVER-PROMOTE live behind
the gates in `core/config/conventions/reducer-promotion.md`, not here.

## Transient poll failures

A single transient failure (daemon/DDB error) does NOT wind down — that would
let one daemon blip kill every worker in the fleet at once. Transients
accumulate to `error_threshold` (default 3 consecutive); any LIVE poll resets
the count.

## Takeover detection — the measured limit, and its closure

The poll originally read `GET /v1/admin/runner-claims` as exactly
`{agent, machine_id, agent_state, heartbeat_at}` — no runner token — so the
design's "OR runner_token changed" was NOT implemented: `machine_id` caught a
reducer that stale-broke in from ANOTHER box, and a SAME-BOX reducer restart
(new token, same machine_id) was invisible and reported CONTINUE. Closed
2026-08-17 (g-306-224): `runner-claim.sh status` now carries `token-fp <digest>`
on its LIVE line and `worker_reducer_liveness.py` consumes it as a second
takeover axis. The raw token is never exposed — it is the bearer credential for
heartbeat and release (see `owncloud_backend.runner_token_fingerprint`).

## The park orbit backs off (g-357-51 part 4)

Measured 2026-09-01: after the fleet's reducers were yanked, every parked Body
woke hourly, ran the FULL worker preamble (~25 iterations, ~1.75M tokens),
parked, re-armed — forever. `ScheduleWakeup` clamps `delaySeconds` to 3600, so
the wake interval cannot grow; what grows is the interval between FULL polls.
`body-manifest.py park` advances `park_count` on every consecutive park and
stamps `park_next_poll_at` from `park_backoff_seconds` (1h, 2h, 4h, capped at
4h; env `PARK_BACKOFF_BASE_SECONDS` / `PARK_BACKOFF_MAX_SECONDS`). Phase -0 and
the deadman's parked branch ask `park-due` first: rc=1 means re-arm the wakeup
for `min(remaining, 3600)` and END the turn on a Bash echo — no preamble, no
poll, no SELECT. `resume` clears both fields, so a re-park after real work
starts back at the base (guard-4184: a stamp's meaning is what resets it). The
60h cap still measures the WHOLE park from the original `parked_at`; the orbit
never touches it. `park-due` fails TOWARD polling (unreadable stamp = due),
because a park that never polls has no exit.

## The park must tell a yank from a user stop (g-357-51 part 3)

`recovery-gate.sh` demotes a reducer RUNNING→IDLE, writes `recovery-log.jsonl`
+ `recovery-notice`, and nothing read them: a worker that parked on a demoted
reducer parked exactly as it would on a user `/stop`, and a FALSE demotion (the
2026-09-01 rate-limited-alive kill) went unannounced until a human noticed the
whole fleet idle. `recovery_yank.py check` classifies the park: `recovery-yank`
(a demotion post-dates every user-stop artifact — `stop-requested`,
`stop-loop`, `stop-target-mode`, a `user-stop` reason file, a newer
`handoff.yaml`), `user-stop`, or `none`. It reads the local log AND the synced
team-state row `agent_status.<agent>.last_recovery` (the log and the notice are
machine-local; a cross-box worker sees only the row). On `recovery-yank` the
park sequence posts the finding and notifies the user ONCE per yank
(`--mark-escalated` writes `recovery-yank-escalated`), then parks as usual —
the worker cannot restore a reducer on another box, and `/start` is user-only.
The reducer-side half is `recovery-yank-reverse.sh`: at turn-end the stop-hook's
not-RUNNING gate hands the demoted SID to it, and a process that is executing
the hook is alive by construction, so under narrow preconditions (this SID is
the demoted runner, bound autonomous, the demotion is recent and no user-stop
artifact post-dates it, no peer holds the claim) it restores the runner
triple-write + heartbeat + RUNNING and logs `action: yank_reversed`.

## A parked Body's other turns are held until the park check runs (g-375-104)

The park check lives in worker-loop Phase -0 and in the deadman prompt's parked
branch, so it runs only on a turn that enters one of them. Any other turn skipped
it: a background command's exit (both harnesses deliver it as a NEW turn), a plan
prompt, a hook's words. Measured 2026-09-30 on a worker Body (g-375-98): a
background-command exit opened a turn the second its park turn ended, and that
turn continued its plan for 3 h 21 min with no claim while the manifest read
parked; its park wakeup waited four hours behind it.

`parked-body-gate.py` (PreToolUse on Bash and the three file writers) denies work
on a parked worker session until the park check has run. `park` stamps
`last_parked_at` on every park; `park-due` answering DUE stamps
`repoll_opened_at`; the gate lets work through only while the second is STRICTLY
later than the first, or after an operator slash command (its UserPromptSubmit
`stamp` mode). `resume` clears both. The park path always passes (the Phase -0
and park-sequence commands by marker, and a lone echo), every unreadable state
fails open, and the deny names Skill(worker-loop), so a held turn is one
instruction away from the check. It is FIRST in each hook list: a harness that
runs PreToolUse hooks in order threads each rewrite forward, and the agent-inject
hook prepends exports that would hide a lone echo.

## A parked Body rejoins when its reducer returns (g-375-103)

The orbit made a returned reducer wait for its workers: a parked Body saw the
claim again only at its next FULL re-poll, up to 4h later. Over the 7 days to
2026-09-30, 576 of 1839 parked Body-minutes came after the reducer's claim was
live again (g-375-103).

`body-manifest.py rejoin-wait` is a background claim waiter that THE PARK
SEQUENCE launches on a Phase 0.5 FIRST park only. Every 120s it runs
`runner-claim.sh status --agent`, the same argv the Phase 0.5 poll runs, and
judges the read with the poll's own `decide(..., body_state="parked")` against
the poll's state file, which it reads and never writes. It fires only on a
genuine LIVE read (rc 0 and a parsed machine) that `decide()` answers CONTINUE
and whose heartbeat (now minus its age) is later than `last_parked_at`. A claim
whose last beat predates the park is what the poll that parked the Body already
judged. A takeover onto another box is WIND_DOWN there, so the waiter keeps
waiting and no re-park loop can start. On fire it writes
`sessions/<SID>/park-rejoin.json` and exits 0, and both harnesses deliver the
exit as a new turn. `park-due` answers DUE while that signal is newer than
`last_parked_at`, so that turn re-polls at once. The next park retires the signal
by re-stamping `last_parked_at`; nothing deletes it.

Why only that park: the manifest records no park reason, so the launch site is
the discriminator. A supply-gap park sits beside a LIVE reducer, where a claim
test fires at once and would loop through re-poll, no goal, re-park. /stop and
the exhaustion fence launch nothing. A waiter left from an earlier reducer-gone
park exits with no signal on `stop-requested` (Phase -0-stop runs before
park-due in any case), when the Body leaves the park (not parked, or `parked_at`
changed), or at the 60h cap. It prints facts only, because a line naming a skill
in request shape trips a harness's skill-coverage backstop (rb-12040).

Cost per parked hour while a waiter lives: 30 claim reads at about 0.1s each (3
runs on one box, g-375-103) and one idle process, with no model calls. The
hourly park wakeup is unchanged.

The waiter's lifetime is the harness's, not the park's (g-375-238). Claude Code
stops a background Bash at its `timeout` (default 30 min, maximum 2 h). The first
version's launch line named no timeout, so a Body following it got the default,
and restarting a dead waiter was left to the Body's own judgment. The next
section is the measured case: the default waiter was killed at 30 min, a hand
restart with the 2 h maximum was killed at its limit, and the Body then chose not
to restart it a second time (msg-20261103-120015-alpha-3040).

## A parked Body notices the return without its waiter (g-375-238)

Measured 2026-11-03 (msg-20261103-120015-alpha-3040, corrected by
msg-20261103-120032-alpha-3041; the waiter rows are from this Body's own
transcript). The reducer session's transcript holds a seven_day rate-limit
rejection (HTTP 429) at 03:24:26Z and no further row until 09:10:14Z (g-375-103's
note); what ended that window is not established (msg-20261103-095534-alpha-266).
The worker Body parked at 05:12:09Z on a correct STALE reading (heartbeat 6574s
old at 05:11Z against the 3900s threshold) and started a waiter with the launch
line's default timeout. That waiter was killed by 05:43Z; the Body restarted it
with the 2 h maximum at 05:43:28Z, and that one was killed at its limit at
07:43:56Z. The Body did not restart it a second time, and said so: a return could
go unnoticed until the next re-poll. From then the hourly not-due wakes only
re-armed the schedule and ended the turn, and `park-due` answered from the clock
alone. The claim still read stale at 09:09Z (20789s, msg-20261103-090948-alpha-215)
and LIVE at 11:45:23Z, when a third, hand-started waiter's first read found it:
the Body sat parked behind a live reducer for at most about 2.6h, and its own next
full poll was not due until 12:17:07Z.

Three script-side changes, so that noticing no longer depends on a process
surviving or on a model remembering a step (rb-9777):

1. **The park records why it waits.** Phase 0.5's park passes
   `--cause reducer-gone`, which stamps `park_cause: reducer-gone`. Phase 1's
   park (SELECT found nothing) passes none, and a re-park without the cause drops
   it: a Body that saw its reducer and then found no work is a supply-gap park,
   which sits beside a LIVE reducer. This is the discriminator the launch site
   used to be.
2. **A not-due wake reads the claim itself.** For a park whose cause is
   `reducer-gone`, with no armed `stop-requested`, `park-due` runs the waiter's own
   probe (`_probe_rejoin`, so one verdict function and one signal file) when the
   clock says not yet. A LIVE claim renewed after the park writes
   `park-rejoin.json` and answers DUE. A failing read prints one line to stderr and
   leaves the orbit standing. A park with another cause or none never reads it, for
   the loop reason above. This is the guaranteed floor: a returned reducer is seen
   at the next wake, at most 3600s later (ScheduleWakeup clamps there), whether or
   not any waiter is alive. Cost: one claim read, about 0.1s, per not-due wake.
3. **A dead waiter is named, with its start command.** The waiter rewrites
   `sessions/<SID>/park-waiter-beat` (content: the `parked_at` it serves) before
   every sleep and removes it on every exit. `park-due` prints a `park-waiter:`
   line above the seconds when a reducer-gone park has no beat younger than
   `REJOIN_BEAT_STALE_SECONDS` (2 x (poll + probe timeout) = 360s, so a live
   waiter is never judged dead between two beats), and Phase -0's not-due branch
   starts it with `timeout 7200000`, the Bash maximum. The line is facts and a
   command, never a skill request (rb-12040), and it can change neither the
   verdict, the exit code nor the integer on the last line. A beat left by an
   earlier park never vouches for a later one; a waiter the harness kills leaves
   its beat to age out.

What stays true: the waiter is a fast path with the harness's lifetime (at most
2h on Claude Code), the wake-time read is the floor, and the wake interval stays
the ScheduleWakeup clamp of 3600s. A park created before this change carries no
cause and keeps the old behaviour until its next park rewrites the manifest. The
full-poll orbit (1h, 2h, 4h) is unchanged, and the field measurement (g-375-103
O3) is still open.

## A parked Body that holds a goal resumes at its re-poll (g-115-14761)

The resume lives at the claim (guard-4184), so a Body that already HOLDS an in-progress
goal had no claim to trigger it. Its resume rested on a model step: run `park-due`, then run
select-walk, whose held-claim branch (g-115-13227, g-375-213) resumes. Nothing forced the
second step. `park-due` answering DUE opens the park gate, the gate then lets all work
through, and the stop hook's park valve lets a parked Body's turn end whether or not it holds
a goal, so a Body that went straight back to its held unit kept a parked manifest for the
whole unit.

Measured 2026-11-12 over the 7 days before, taken before the change (world
audit-reports/g-115-14761/README.md, with its instrument limits): the Body that held
g-374-1740 through the 2026-11-10 reducer return was still parked at 13:57Z, at least 4 h
after the return; another was parked at least 42 min after its rejoin signal and finished
its held goal 85 min later. The goal's own mechanism, "never returns to active", is false for
a Body that runs the walk: the held branch has resumed it since late October.

`resume_held_claim_on_return` is the fix, and the `park-due` CLI runs it when it answers DUE,
the one step the gate forces before any work. It resumes through the pair every claim path
runs (`worker_execute._resume_if_parked`: `resume`, then the stop-reason `--clear` only after
a real resume) once ALL of these read true in that call:

1. the Body is parked with `park_cause: reducer-gone`. An older park carries no cause and
   keeps the old path; a supply-gap park holds no claim by construction; the stall park is
   for a Body with NO claim.
2. no `stop-requested` is armed: a user stop stays stopped.
3. the goal store lists an in-progress claim under this session (`worker_execute.held_claims`,
   the query select-walk's held branch runs). A store that gives no answer leaves the park as
   it was.
4. the Body's own Phase 0.5 poll, run in that call, answers rc 0, CONTINUE, no failure
   counted, its state persisted.

It does not contradict guard-4184. That rule keeps the poll from resuming because a resume on
"reducer alive" followed by a re-park on "no goal" restarts the patience clock every hour. A
held claim is not "no goal": it is the work that ends the wait, the evidence the claim wrapper
and the held branch resume on, and a Body that holds one is not idle. A Body that holds
nothing is untouched, and its resume is still its claim.

The poll runs BEFORE the resume. `decide()` adopts a same-box reducer restart (a re-minted
token fingerprint) only for a Body that is still parked; for an active Body the same read is a
WIND_DOWN, which Phase 0.5 turns into a re-park. The waiter's verdict and the wake-time read
never write the poll's state, so a resume on the signal alone would send the returned Body
straight back into the park it had just left. The poll runs first and persists its adoption.
`test_the_poll_adopts_a_restarted_reducer_before_the_resume_so_the_body_is_not_wound_down_again`
runs the real poll against a re-minted fingerprint, then reads the same restart as an active
Body, which winds down.

Cost. A not-due answer reads only the manifest, as before. A DUE answer on a park without the
reducer-gone cause reads only the manifest. A DUE answer on a reducer-gone park adds one
goal-store query (under a second) and, only when it lists a claim, one poll. The re-poll
stamp (`repoll_opened_at`) is written BEFORE the resume is tried, so a resume that does not
happen leaves the Body where it was. A failure prints one stderr line and changes neither the
exit code nor the integer on the last line; a resume prints one stdout line between `due` and
the seconds.

Unchanged: the claim-time resume in `aspirations-claim.sh` and select-walk (an active Body is
a no-op there), the waiter, the wake-time read, the orbit, the park cap, and SKILL.md Phase -0.
Measured live (the goal's outcome 3, read 2026-11-19; evidence: world
audit-reports/g-115-14761/README-relook-20261119.md). Of the eight Bodies read from their own
transcripts that parked reducer-gone after the fix (2026-11-15, 2026-11-16), six held a claim.
Four read `active` at their first `park-due` after the reducer's return, with no operator note
between the park and the resume. One resumed 86 minutes after the return, once a note had
started its waiter. One was not resumed at the return: an earlier DUE answer (before the
return) had opened the park gate, and the Body never ran `park-due` again, which is the
g-353-13569 class and is owned there. The resume prints
`resumed: holds <goal> in-progress and the reducer is LIVE again (...)` to stdout and leaves no
durable trace, so only the Body's own transcript decides a claim-holder's resume.

## A stall-park re-polls on the net's cadence (g-115-14666)

The loop-exhaustion fence parks a worker Body that keeps ending turns while it holds
NO claim (worker-net BLOCK #10, count-keyed). That Body is alive and supply usually
exists, yet the park took the orbit above, which was built for an absent reducer or
absent supply: its first poll was an hour away, and the Phase -0 branch for a
not-due park is "re-arm and end the turn", so the Body sat. The coordination board
shows 24 such parks in the 14 days to 2026-11-10 (10 boxes, at most 0.064 per
Body-day). The 15 with a later post by their session lasted 0.94 to 4.30 h (median
2.50 h, total 37.05 h); 9 have none, so those lengths are a floor. The same method
reproduces three of the four fence parks of 2026-11-07 that the g-115-14495 pass read
from transcripts, to within 15 s (evidence: `world audit-reports/g-115-14666/fence-census-20261110/`).
What it did NOT measure is whether an operator note reached each Body inside its park.

The change is one cause and one number. The fence's park records `park_cause:
fence-stall`; `park_backoff_seconds(count, cause)` starts that cause's orbit at
`STALL_REPOLL_SECONDS` (600s) and doubles it per consecutive stall-park under the same
4h cap. 600s is not tuned: it is the cadence `deadman-directive.sh` already arms for
every live worker Body, so a stall-parked Body wakes no oftener than a live one, and a
test pins the two numbers equal. `park_due` is unchanged: it reads `park_next_poll_at`,
which the park stamped from the cause, and so Phase -0 and Phase 0.5 already do the
right thing with the shorter `park-due` answer (no skill text moved).

What does not change: reducer-gone, meta-not-ready and supply-gap parks keep 1h, 2h,
4h; the fence trigger stays count-keyed (a goal-count detector fires later on a quiet
box, and converting it to wall-clock is a separate measurement); a stall-park never
reads the reducer claim on a not-due wake, because it sits beside a live reducer.

A park command on an ALREADY-parked manifest rewrites the cause, and the orbit follows
the cause stamped last with `park_count` carrying across: a stall-parked Body that
re-polls at 10 minutes and finds no reducer re-parks as reducer-gone (count 2, the
base orbit), and one that finds no work re-parks with no cause (count 2). The stall
ends at the first re-poll, which is the point. The cause is stamped BEFORE the orbit is
advanced; stamped after, a first stall-park read the base hour and nothing else changed.
Not addressed: a Body that text-died while parked arms no wake, so a short interval
cannot help it.

## A Body's own cue wakes its park (g-378-18286)

A parked Body may wait for something only it watches: a post that names its goal, a holder tag, a
window that opens with a short pass rule. It launches a background watcher for it. A supply-gap park
answered `park-due` from the clock alone (the claim read is kept to reducer-gone parks, above), so the
watcher's exit opened a turn that could only re-arm the wakeup. Measured 2026-12-11: a post opened a
window with a 35-minute pass rule at 23:30:53Z, the Body's watcher exited at 23:31:15Z, its next full
re-poll was not due until 23:50:44Z, and the window passed.

The watcher records the cue (`body-manifest.py cue-fired`, writing `sessions/<SID>/park-cue.json`) and
`park-due` answers DUE for it, whatever the park's cause:

- **The watcher writes; nothing polls.** A background command's exit opens the Body's next turn, so
  whoever raises the signal also starts its reader (rb-11244). No new loop or daemon.
- **Only a watch that found its cue writes.** The launch line chains with `&&`, so a watcher that timed
  out or failed leaves the orbit as it was.
- **Counted from the last re-poll, not from the park.** The rejoin signal counts only while newer than
  `last_parked_at`. A cue that fires after the walk that found nothing but before the park would be
  older than the park and lost. It counts until a re-poll opens (`repoll_opened_at`), which the DUE
  answer stamps, so one cue opens at most one re-poll. That bound is what keeps it safe beside a live
  reducer, where a claim test would loop. `resume_body` deletes it: an awake Body's cue is spent.
- **Cost.** A cue the walk had already seen when the Body parked costs one extra walk.

## Context pressure is not a close condition — the Phase 1 text, measured

Moved verbatim from worker-loop Phase 1 (the no-goal branch) on 2026-09-23
(g-115-8214), when the skill was dieted under the 65,536 B injection ceiling.
The branch's instructions stayed in the skill; this is the evidence and history
it carried inline.

IF no goal: PARK AWAITING SUPPLY — the same resumable park as Phase 0.5 rc=1,
  NOT a close (g-353-73). Exhaustion is TRANSIENT on a multi-Body fleet: measured
  2026-08-29 (8 Bodies), four workers read 0 candidates minutes apart while
  siblings held an aspiration's tail; 25 min later SELECT ranked 18 — all four had
  closed durably and sat dead until a human relaunched them. A worker with no
  work is WAITING, not finished.

  THE CLOSE CONDITION IS EXHAUSTIVE — THERE IS EXACTLY ONE, and it is the only
  place in this file that writes the sentinel: an EXPIRED park, reached from
  either trigger (reducer gone, Phase 0.5; supply gone, here). A user stop is the
  other path and is not yours to initiate. Anything else is an INVENTED stop
  condition (guard-3479). NARROWED TWICE, never widened: g-306-291 made rc=1
  park instead of close; g-353-73 made SELECT-exhausted park instead of close.
  The invented-close conservatism is untouched, and parking must never acquire
  a soft edge for anything else.
  ** CONTEXT PRESSURE IS NEITHER A CLOSE NOR A PARK CONDITION. ** Not "context is
  filling up", "the session has run long", "I have done N units", "the next goal
  will not fit". Autocompact makes a long session survivable and this loop runs
  indefinitely: nearly-out-of-context is a reason to enter the next unit
  (stop-hook-compliance.md rules 3-4). Measured 2026-08-11: a Body closed itself
  after 12 units with ~930 candidates and a live reducer, then wrote a persuasive
  board post explaining why — the post is the SIGNATURE of the defect.
  IF A SPECIFIC GOAL WILL NOT FIT, RELEASE THE CLAIM UNSTARTED and keep looping —
  `aspirations-release.sh <goal-id> --source <world|agent>`, then VERIFY by
  re-reading that the record shows status=pending / claimed_by=None (the release
  echo is not proof). Never close or park the Body for it.
  WHY A WRONG CLOSE IS NOT RECOVERABLE: the sentinel stages this Body's WM
  snapshot, Phase -0's closure gate REFUSES every further unit on this SID, and
  `body_state: closed-pending-merge` is DURABLE — only a user `/start` of a NEW
  session reopens work. A wrong close STRANDS the queue on a human who does not
  know they are needed; a wrong park costs one hourly poll.
  (The reducer generates work, not the worker. A worker does not INVENT an agenda —
   but "never files a goal" is too strong and was ruled on: see "May a worker file a
   goal?" below. Do NOT file here regardless; SELECT finding nothing is the park
   edge, not a moment to manufacture work.)

## Cross-references

- g-357-51 — absent-heartbeat inertness, the pre-kill re-check, the yank
  consumer and the park orbit (2026-09-01 fleet-wide false-recovery incident)
- g-306-291 — the park (reducer-gone) landing; g-306-303 — the manifest valve
  replacing the sentinel-file valve (guard-4184 patience-vs-liveness)
- g-353-73 — supply-exhaustion parks too; the 2026-08-29 measurement
- guard-3479 — invented stop conditions; guard-4184 — a threshold's meaning is
  defined by what resets its stamp
- rb-9659 — an unattended session at the idle prompt with a complete plan is a
  dead worker Body (the Zak-Code side of the same incident)
- g-375-98 / g-375-104 — a turn opened by a background-command exit skipped the
  park check; `core/scripts/parked-body-gate.py` holds work until it runs
- g-375-103 — the rejoin waiter (`body-manifest.py rejoin-wait`,
  `park-rejoin.json`, `park_due`'s early DUE)
- g-375-238 — the park cause (`park_cause: reducer-gone`), `park_due`'s wake-time
  claim read, the waiter beat (`park-waiter-beat`) and the `park-waiter:` line
- g-115-14666 — the stall-park cause (`park_cause: fence-stall`), `STALL_REPOLL_SECONDS`
  and `park_backoff_seconds(count, cause)`; the fence passes the cause
- g-115-14761 — a parked Body that holds a goal resumes at `park-due` once its reducer is
  back (`resume_held_claim_on_return`); guard-7418 — a parked manifest through the resume
  turn is by design until the Phase 0.5 re-poll succeeds
- g-378-18286 — a Body's own cue (`body-manifest.py cue-fired`, `park-cue.json`,
  `_cue_signalled`); the launch line is in `worker-loop-rare-branches.md` "Park awaiting supply"
- `core/scripts/body-manifest.py` (`park`, `resume`, `park-expired`,
  `PARK_MAX_HOURS`), `core/scripts/stop-reason-record.py` (`NO_NOTIFY_PATHS`),
  `core/scripts/deadman-directive.sh` (resumable branch),
  `core/scripts/stop-hook.sh` (`gate=worker-net-body-parked`)
- `deadman-switch.md` — the sibling rationale for the 600s net
