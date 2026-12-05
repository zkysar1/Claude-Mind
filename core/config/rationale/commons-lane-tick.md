# Rationale: Commons Lane Tick

Referenced from `core/scripts/commons-lane-tick.py` and the productivity-check phase of
`core/scripts/iteration-close.sh`. Why the trigger of the commons contribution lane is shaped as it is.
Config keys and the CLI: `core/config/conventions/commons-contribution.md` § "The trigger".

## Why a tick in the loop close, and not a hook or a goal

The queue stage is a sweep over the world's lesson stores and is idempotent: a lesson whose source and rules are
unchanged since its latest ledger row is skipped. A sweep therefore catches everything created since the
last one, whichever path created it, so the trigger does not need to sit on any one writer (an encode
hook would see only the lessons that path writes, and would run in the reducer-only phases). The loop
close is the one place every autonomous agent passes through regularly.

A goal-driven schedule was the other candidate. The goal scorer ranks janitorial work last by design, so
a periodic sweep filed as a goal waits behind everything else; the housekeeping tick in the same phase
moved its trigger out of the scorer for that reason. Only the TRIGGER moved here too: the queue and send
stages are untouched, and keep every gate they have.

The run is spawned detached. Reading a mature store through its reader script takes seconds to tens of
seconds, and the send stage makes network calls, so neither may become the loop's iteration time.

## Why one sender per world (`tick.agent`)

A world is shared by every agent that works on it, each on its own box with its own loop. If every loop
ran the sweep, N agents would each find the same `screened` rows and each try to send them, and the
daily cap would be read from a ledger that reaches the other boxes only after a sync. Naming one agent
makes the sender a decision the world's operator made and can read, instead of a race. A tick whose
agent is not named ends at `other_agent`; a world that names nobody is inert (`tick_not_armed`).

## Why the cadence is wall clock

`tick.every_minutes` counts minutes since the last spawn. A cadence keyed on iterations closed is
re-armed by the empty iteration that closes without doing the work (rb-10594), and it makes the
sweep's cadence proportional to throughput. `0` means every iteration and exists for tests and for an
operator who wants it.

The stamp is written BEFORE the spawn. A crash between the two waits one interval; the reverse order
could spawn twice. A run that never reports leaves `running_since`, which stops blocking after the
queue and send timeouts plus five minutes.

## Why report first (`tick.send` defaults to false)

A capability that acts outside the machine ships in two phases, report-only first, behind a config
toggle (guard-314). With `send: false` the run queues for real, which writes only local ledger rows,
and runs `send --dry-run`, which uses no credential, calls nothing and writes nothing. The tick log
then shows, for a real world, what would leave. The operator reads it and flips `send: true`. The one
line that decides this is the dry-run flag in `do_run`; a test pins it both ways, and the
safety-critical mutations were each shown to turn a named test red.

Nothing in the tick sends. It imports no network module, and a test reads the source for that.

## Why the `tick:` block is validated hard and kept out of `rules_hash`

A YAML `send: "false"` is a string, and a string is truthy: reading it leniently would arm the sender.
So a wrong type is a `ConfigError`, never a default, and so is a misspelt key (`sned: true` must not
become "report-only" without a word). The tick reports a config error once per distinct message and
does nothing until it is fixed.

`rules_hash` is what makes the queue stage evaluate every row again. The tick settings decide WHEN and
WHO, not WHAT may leave, so changing them must not re-screen the whole backlog.

## Why fail-open, and why the log holds counts

The loop never waits on the commons: any error is one stderr line and exit 0, and the run records its
verdict (`ok`, `off`, or a named failure) instead of raising. A repeated failure is visible as
`consecutive_failures` in the state file and in `status.sh --json`, not as a stalled loop.

The log record copies a NAMED list of keys from each stage's JSON, never the payload. A key added to
that payload later (a record's text, say) cannot reach the log by default, and a test with a payload
that carries lesson text pins this.

## Why arming is a verb, and why it is narrow

The lane is dormant until a world has a `commons-lane.yaml`. A fail-closed precondition like that needs a
live writer for the thing it checks, or nothing ever satisfies it, and a backfill for the worlds that exist
before the writer does (rb-8518). `arm` is the writer; the backfill is each world's operator running it, one
world at a time. The framework does not run it for them: `init-world.sh` does not write the file, and neither
does the tick. Opting in is the world's decision, and a world that never opts in keeps no footprint (the
tick's `no_config` leaves nothing on disk for the same reason).

A one-command writer is also a one-command way to arm carelessly, so each part of its shape answers one way
that could go wrong:

- **A dry run until `--write` is typed.** The dry run prints the whole file, so the decision is read before
  it is made.
- **The caller states what never leaves.** The lane requires the file so that a world says what it keeps in,
  even when the answer is nothing. A helper that wrote empty lists by default would satisfy the file and
  discard the statement, and the gate would become a formality. `--nothing-private` exists so that "nothing"
  is a flag a person typed and not an absence.
- **It never replaces a file.** A write verb that reads as "set" and replaces what is there without saying so
  is a known shape of loss (sig-263), and here the incumbent is a deny-list: replacing one with a default is how
  a private term starts to leave. The check runs twice, once so a dry run is honest and once inside the lock
  after the store has been refreshed, because a peer on another box may have armed the world in between.
- **No flag for `send`.** The tick ships report-only first, behind a toggle (guard-314), and the toggle is the
  operator's after reading the tick log. A flag on this verb would put "report first" one typo from gone.
- **Check before the write, read back after.** The composed text goes through the loader's own validation before
  any byte is written (guard-3150), so a file `arm` writes is one the loader accepts. A writer's exit code is not
  evidence that the file landed (rb-12668), so the file is loaded again and compared with what was composed.
- **`_fileops.locked_modify_yaml` as the writer.** On an own-cloud box a bare `open()` reaches no store
  (guard-1052). The config has no merge handler (it is fence-only, `governed-store-write-classes.md`), so the
  lock and the refresh from the store are the only protection a creation has.

What this does not establish: the tests run on the local backend. Whether two boxes that arm one world at the
same moment are serialized by the own-cloud fence has not been measured, and the local read-back cannot see the
store, which is why the verb prints the `backend-cat.sh head` line to run after a write.

## Why `add-term` is a second narrow verb, and why it only adds

`arm` never replaces a config, so an armed world holds the names it was armed with. A name can change after that, or be
learned after it, and a lesson that names it is then not refused: the screen reads the file, and the file does not hold it.
Letting `arm` replace is the shape it was built against (above). A hand edit is what the convention said until this verb,
and it serves one operator at one console, not a caller that has the new name in hand on every boot and nobody to ask.
`add-term` is the third way: one verb that extends the file by one term and can do nothing else.

- **It only adds.** A name once used stays private: a lesson written while the home carried its old name still names it, and
  a reader of that lesson learns the old name. So the verb has no removal and no replace of a term, and the file's
  `tick` is not its business either: a world that sends keeps sending and one that does not is not turned on. There is no
  flag for it, for the reason `arm` has none.
- **A term already held is a no-op that takes no lock.** A caller that repeats the call on every boot would otherwise
  rewrite the file on every boot, and on an own-cloud box every rewrite is a new object version. "Held" is decided exactly
  (the loader's NFKC form, case as typed), so a doubt resolves to one redundant term and never to a spelling the screen
  would miss: the screen reads case its own way, and a name that only changed its case is added again.
- **It refuses what it cannot read, and does not quote it.** A config the loader refuses is refused, because a rewrite would
  carry the fault along. The message says where to read why (`status`) and does not repeat what the loader printed, because a
  YAML error prints the line it stopped at and that line can be a term, and a redact pattern is a name too.
- **Its output never carries the term.** The term is text a member typed, on its way into a log. The output counts, and a
  test looks for a marker in every stream of every path.
- **The change is composed twice and read back.** Before the lock, so a refusal takes none; inside it, so a term a peer
  added in between is kept and not overwritten with the copy read before the lock; and the file is loaded again after the
  write and compared with what was composed (rb-12668).
- **It re-serializes the file**, through the one sanctioned writer, so a hand-written comment in the file is not kept. The
  alternative, patching the text in place, is a regex edit of YAML (guard-1092), and the comment is the cheaper loss.

What this does not establish: the tests run on the local backend, as `arm`'s do, so whether the store holds the change on
an own-cloud box is read with the `backend-cat.sh head` line the verb prints after a write.

## Cross-references

- rb-8518 — a fail-closed precondition needs a provisioning-side writer AND a backfill
- sig-263 — a write verb that replaces the incumbent silently (why `arm` refuses instead of setting)
- guard-1052, guard-3150, rb-12668 — non-tool writes reach the store only through the backend; check before the
  write; a writer's exit code is not evidence the write landed
- guard-314 — ship an autonomous external-effect capability report-only first, behind a toggle
- rb-10594 — a cadence is wall clock, not iterations closed
- `core/config/conventions/commons-contribution.md` — config keys, verdicts, state file, how to arm a world
- `core/config/rationale/commons-contribution-lane.md` — why the lane is a sweep, fail-closed, dial-gated
- `core/scripts/iteration-close.sh` — the housekeeping tick beside it, the precedent for a detached,
  fail-open, self-gating trigger
