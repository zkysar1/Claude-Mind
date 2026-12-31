# Structured Goal Preconditions

Goals may declare dependencies that must be satisfied before the goal is
eligible for claim or execution. The framework supports two forms side by
side under `verification.preconditions`:

- **Natural-language strings** — free-text conditions evaluated by the LLM in
  aspirations-select Phase 2.2 (judgment calls, soft conditions).
- **Structured predicates** — typed objects evaluated mechanically by
  `core/scripts/predicate.py` in the goal selector's COLLECT filter (cheap,
  automatic, no LLM involvement).

Both forms may appear in the same list. All must pass (AND semantics) for the
goal to be eligible.

## Why structured

Free-text deferrals (`defer_reason: "waiting for X"`) are opaque — the selector
cannot evaluate them, so it keeps surfacing the goal until something else
times out. Structured predicates close that loop: the selector evaluates them
each pass, filters unsatisfied goals, and auto-clears the deferral when they
flip to satisfied.

## Predicate Types (v1)

Every predicate is a dict with `type`, optional `id` (for stable referencing
in defer-reason strings), optional `description`, plus type-specific fields.

Any predicate may also carry `box_local: true` (a JSON boolean; any other value
is ignored). It declares that the verdict depends on WHICH box or WHICH agent evaluates it — a
hostname test (`host_is`), a local daemon, a local file tree, a command that reads
`MIND_AGENT` — so a failure means "this box or agent cannot run the goal", not "the goal's
clock should reset for the fleet". The selector is unaffected: it still keeps the goal out of
this box's or agent's candidates. A `command_succeeds` that reads `MIND_AGENT` (the selector's
own environment names the agent it runs for) is how a recusal is expressed ("the agent that
launched every run waiting to be graded does not grade them"): one goal record, offered to every
agent but the recused one. Such a command must fail OPEN, because one that cannot run fails for
every agent (`test_goal_selector_agent_dependent_precondition.py`).
`recurring-precondition-sweep.py` evaluates box-local predicates before every
other gate, whatever their list position, and when one fails it leaves the goal
untouched (no `lastAchievedAt` advance, no shelve trace) instead of shelving a
record every box shares. Tag ONLY the which-box test and keep state tests
untagged, so the sweep still shelves the goal on a box that could run it.
`precondition-defer-recheck.py` (Phase 0.5b.3, a reducer phase) leaves box-local predicates
out of its clear decision (g-115-15919): clearing `defer_reason` is a fleet-wide write, so it
rests on the untagged predicates alone, and a goal whose structured predicates are ALL
box-local is skipped as free-form. A `host_is` pin therefore never holds a defer the other
predicates have released, and the selector, which evaluates every predicate per box, offers
the goal only where the pin passes. A state test that carries the tag stops gating the clear
as well, so tag ONLY the which-box test.

Any predicate may also carry `net_at: <naive UTC ISO time>`, its time limit (g-353-13847). From that
time on the predicate passes even when its own test fails, with `observed_value.event_seen: false` and a
`reason` that starts with `TIME LIMIT`. It says "look again now", never "the event happened". The
writers set it on a stored wait on an event: § "Stored waits: the time limit".

### `file_exists_after`

At least `min_count` files matching `path` must have a written-time ≥ the
resolved cutoff timestamp. Use for "a data pipeline must have produced output
more recent than a known reference point."

```yaml
- type: file_exists_after
  id: pc-fresh-output
  description: "Integration-test output must exist for the current build"
  path: "world/artifacts/widget-service/*.log"   # glob, relative to PROJECT_ROOT
  after_ref: "git:HEAD"                          # see after_ref grammar below
  min_count: 1                                   # optional, default 1
```

**Which clock dates a file (g-115-15248).** On a local backend, and for a path
under no governed root (a repo file, a product repo), the written-time is the
file's mtime. On an own-cloud box a governed file (`world/`, `meta/`,
`agents/`) is dated by its STORE time (the object's last-modified), never by
its local mtime: the mirror's mtime is the moment THIS box pulled the file. Read
as the written-time it fires early on a box that pulled a file written before
the cutoff, and stays silent on a box that has not yet pulled a file written
after it, because the glob cannot see a file that is not on disk. The result's
`observed_value.mtime_source` (`store` or `local`) says which clock decided.

- The store wins for a file it holds. A file the store does not hold (written
  here, never pushed) keeps its local mtime. The match set is the union of both.
- A directory match is dated by the newest object beneath it.
- A local edit to a stored file reads as not yet fresh until its push lands
  (minutes): a mirror mtime cannot tell that edit from a pull.
- The store time is the last PUT, so a bulk rewrite of the store (a migration, an
  in-place re-upload) resets it for every object it touches: an anchor older than
  such an event cannot tell a rewritten file from a new one.
- An unreadable store fails CLOSED: `passed: false` with `evaluable: true`
  (transient), never a verdict from the local mirror. `evaluable: false` stays
  for a predicate that cannot be evaluated as written.
- The check lists every store object beneath the pattern's literal prefix
  (paginated): root the pattern in the narrowest folder that holds the files.
- A path under no governed root is still dated by its local mtime, which for a
  git-tracked file is the moment this box last wrote it, not its commit date.

### `command_succeeds`

Runs an allowlisted bash script; passes on exit 0. Use as a generic escape
hatch for anything the other predicate types don't cover (service health
probes, custom state queries, readiness checks).

```yaml
- type: command_succeeds
  id: pc-pipeline-ready
  command: "bash core/scripts/pipeline-read.sh --counts"
  timeout_seconds: 30                 # default 30, capped at 120
  selector_skip: false                # default false; set true for expensive checks
```

> ⚠ **This predicate passes on EXIT 0, so it cannot express a threshold.** The
> example above read `--counts --min 1` until 2026-08-21 (g-115-5438) and was
> doubly wrong: `pipeline-read.sh` has no `--min` (its accepted set is
> `--stage --id --summary --counts --accuracy --unreflected --replay-candidates
> --narrative --archive --meta`), and the flag was silently swallowed into a
> write-only PASSTHROUGH array — so the exemplar looked like a ">= 1 record"
> check while actually passing whenever the command ran at all, including on an
> empty pipeline. Since the wrapper now REFUSES unknown flags it would exit 2
> and the precondition would read as permanently unmet. Nothing live used it
> (this block was its only occurrence in the tree), but it is the block people
> copy. **For a genuine threshold, write a script that exits non-zero below it**
> and invoke that by fixed path — per the no-interpolation rule below.

**Safety allowlist**: `command` MUST start with one of:
- `bash core/scripts/` — framework scripts under PROJECT_ROOT
- `bash world/scripts/` — domain scripts under WORLD_DIR (auto-rewritten)

No predicate field is interpolated into the command string. If you need a
parameterised check, add a flag-driven script to `world/scripts/` and invoke
it by that fixed path.

**Landing probes** (is the change on the lane yet?) have two flag-driven scripts
under `world/scripts/`; name the one that matches the question:

- `bash world/scripts/promotion-lane-probe.sh --repo <checkout> --symbol <symbol>`
  — is the SYMBOL on the promotion lane. Right for squash lanes, where the dev sha
  never becomes an ancestor of main.
- `bash world/scripts/origin-file-line-check.sh --repo . --ref origin/main --file
  <path in repo> --line <exact line>` — does FILE at REF hold an exact LINE
  (fixed-string, whole-line match). `--repo .` is the portable form: the evaluator
  resolves it. Exit 0 present, 1 absent, 2 unevaluable (the JSON stdout line tells
  absent from unreadable); for an `origin/<branch>` ref it fetches that branch first
  (bounded 40 s). First stored use: g-353-13732's `pc-gate-on-origin-main`.

Two hazards when storing either as a precondition: **guard-6158@ayoai-mind** — pin the symbol
or line to the MERGE COMMIT, not the design branch; a symbol read off a closed or
superseded PR reads NOT-ON-MAIN forever (and the false-ON-MAIN direction exists too:
run the probe against main while the change is still unpromoted — it must read
NOT-ON-MAIN). **guard-5057@ayoai-mind** — an unsatisfiable structured precondition freezes the
goal invisibly to every selector; probe the path once on the target box before
storing it.

**A `.py` target runs under the framework interpreter (g-115-12582).** For
`command_succeeds` and `metric_threshold`, a command of the form `bash <path>.py ...`
(under `core/scripts/` or `world/scripts/`) has its leading `bash` swapped for the
interpreter that runs the evaluator; the rest of the line reaches the shell
unchanged. Bash would parse a Python file as shell, exit rc=2 with empty stdout, and
the gate would read as an ordinary unmet reading. Write the allowlisted form; there
is no write-time refusal. A `.py` target that does not exist keeps its `bash`, which
exits 127 naming the file, so it reads as a launch failure (below) rather than as the
interpreter's rc 2, an ordinary unmet reading that gets cached (fresh-eyes review,
2026-12-06). A target written with `$` is not checked.

**On Windows `command_succeeds` runs the command under Git Bash, not cmd.exe (g-115-11871).**
The whole resolved command reaches the Git Bash that `_runtime_bash.resolve_bash` finds as one
`-c` argument, so `source`, a `VAR=value` prefix and a `|` inside a single-quoted argument mean
what they mean on Linux; `shell=True` on Windows is cmd.exe, which reads all three differently. The
System32 WSL launcher is never used, and with no absolute Git Bash the previous `shell=True` route
is kept. `metric_threshold` gets the same hand-off since 2026-12-06 (fresh-eyes review): under
cmd.exe it failed every quoted interpreter path. On POSIX both run under `/bin/bash` (or
`MIND_SHELL`); `metric_threshold` used to get `/bin/sh` there.

**A command the shell could not start is not a reading.** Exit 126 or 127 returns
`passed=false` with `launch_failed=true`, `observed_value=<rc>` and the reason
`command could not launch: exited rc=<n>: <first stderr line>`; the
`metric_threshold` extractors never read that rc as a value. It stays
`evaluable=true`, because a missing script can appear after a pull, so it is not a
PERMANENT gate. A `metric_threshold` command that exits non-zero and prints no integer
reports `command exited rc=<n> and printed no integer via '<extract>': <first stderr line>`.
`recurring-precondition-sweep.py` never shelves on a launch failure (fresh-eyes review,
2026-12-06): it prints the goal as `unmeasured`, leaves the record untouched and counts it in
its summary line (`unmeasured=N`). A shelve would stamp a fresh `lastAchievedAt` every interval
over a gate that never ran, so the goal would read as kept while it starved.

`selector_skip: true` tells the selector filter to ignore this predicate
(still re-evaluated at the pre-claim re-check). Use when the command is slow
enough that evaluating it every selector pass would thrash. It does NOT take
the gate out of the defer sweep: precondition-defer-recheck calls
`evaluate_all(..., include_skippable=True)`, so a skipped gate on a deferred
goal still runs there. A slow gate also needs `cache_ttl_minutes` (measured
2026-11-10: a skipped gate took 40 to 52 s cold, g-115-12792).

`cache_ttl_minutes: N` (optional, default off) reuses this predicate's last
result for N minutes instead of re-running the command. Use it when the command
calls a per-call-billed or rate-limited external service, or is slow: the
selector evaluates preconditions on every pass, so an uncached paid probe bills
at the fleet's pass rate (measured once at ~700 paid calls a day for a single
gate whose defer had lapsed, g-374-842). Unlike `selector_skip`, the gate keeps
holding the goal at selection time; it is answered from the memo.

- **Cache:** per agent and per checkout, at
  `agents/<agent>/session/command-result-cache.json`, keyed by command +
  timeout, so goals sharing one command share one entry. No bound agent → no
  cache (evaluates live). The selector evaluates preconditions before its
  eligibility filter, so every agent whose selector runs pays one run per TTL
  per opted-in command, on each box: size the TTL for that rate.
- **What is reused:** pass, non-zero exit and timeout verdicts. A spawn error
  (`OSError`) is not cached, because nothing ran. A cached result says so in
  its `reason` (`... (cached from <time>, ttl <N>m)`) and carries the original
  measurement time as `evaluated_at`.
- **Selection only.** The memo answers the selector and the defer sweeps. The
  pre-claim re-check (`predicate-eval.sh --goal`) and verification
  (`verify-check-eval.py`) pass `command_cache=False` and always run the
  command, so a verdict from before selection cannot carry a goal past a gate
  that has since flipped, and a pre-work verdict cannot judge finished work.
  They still store what they measured: when the re-check's live failure defers
  the goal, the defer sweep reads that failure, not the selector's older pass,
  so the defer holds. On a verification check the field only stores the result.
- A negative, boolean, non-numeric or non-finite (`inf`) value makes the
  predicate unevaluable (fail closed, fix the field); `0` means no cache.

#### Paid-probe registry (guard-7798@ayoai-mind)

`cache_ttl_minutes` is opt-in, and nothing used to check that a gate reaching a
paid or rate-limited service had opted in. The world now declares which commands
those are, and core enforces a floor from that one list.

- **Registry:** `world/config/paid-probe-patterns.yaml`, read through
  `_world_config`; absent, empty or malformed means inert, and core ships no
  entries. `patterns:` is a list of `{id, regex, min_ttl_minutes, reason,
  evidence}`. `id` and `regex` are required and `min_ttl_minutes` defaults to 1.
  The regex is searched in the COMMAND string, because what is billed cannot be
  read off a script: a billed call can sit three hops behind a wrapper. A broken
  entry is skipped and named in the filing warning.
- **Filing and editing** (`core/scripts/gates/paid_probe.py`): a
  `command_succeeds` entry in `verification.preconditions` or `fire_when` whose
  command matches a pattern is refused unless `cache_ttl_minutes` is a number at
  or above the pattern's floor. A registered command in a `metric_threshold`
  gate is refused outright, since that type has no cache. Enforced at the
  goal-add seams (CLI `validate_aspiration`, daemon `add_goal`, the bulk
  aspiration add) and on the daemon's `update-goal` of `verification` and
  `fire_when`. An edit is refused only for a violation the stored goal did not
  already carry, so a defer or release write over a legacy goal still lands.
  `verification.checks` are out of scope. There is no override flag; the TTL is
  the fix.
- **Evaluation** (`predicate.py`): a registered command is never re-run inside
  its floor, whatever the stored value says. A smaller value is raised to the
  floor (`0` and an omitted field included) and a larger one is kept. The cached
  reason then reads `... (cached from <time>, ttl <N>m, paid-probe registry
  floor)`. This bounds a goal that never passed the filing gate, such as one
  rewritten through the aspiration-level update; it does not reach a
  `metric_threshold` gate.
- **Sizing:** paid calls a day = agent-checkouts x (1440 / TTL) x calls per run,
  because every agent's selector evaluates every goal's gates on its own
  checkout. Size the floor for how often the answer can change.

### `goal_completed_after`

Another goal must have completed (or — for recurring goals — most recently
achieved) after the cutoff timestamp. Strictly stronger than `blocked_by`,
which only checks status, not recency.

```yaml
- type: goal_completed_after
  id: pc-upstream-fresh
  goal_id: "g-235-70"
  after_ref: "git:56f6a55"
```

Reads `completed_date` (non-recurring) first, falling back to `lastAchievedAt`
(recurring). Looks up the goal in the live world queue, the archive, and the
current agent's queue — in that order.

A bare-date `completed_date` (the common shape) is read as 23:59:59 of that day, the
evaluator does not read `completed_at`, and the 60-second grace of the `after_ref`
grammar still applies. A cutoff on the completion day, or up to 00:00:59 of the next
day, therefore passes even when the goal finished before it (measured 2026-11-13 on
a goal that completed 03:19:35: cutoffs 04:00 and 00:00:59 of the next day passed,
00:01:00 of the next day failed; the fix is tracked by g-115-11204). Two consequences
for the author: a same-day cutoff on a goal that has already completed is satisfied
when written, and a negative control needs a cutoff of 00:01:00 or later on the day
after the completion.

### `file_check`

Simple glob-matches-exist check without a timestamp cutoff. Use for "code
file is present" or "expected artifact exists" preconditions where recency
does not matter. Distinct from `file_exists_after`, which requires an
`after_ref` cutoff.

```yaml
- type: file_check
  id: pc-spatial-memory-present
  description: "SpatialMemoryMap code file exists"
  path: "src/main/java/AyoServer/Characters/modules/SpatialMemoryMap.java"
  condition: "exists"     # default; also supports "not_exists"
  min_count: 1            # default 1 (only meaningful when `path` is a glob)
```

Supports `exists` and `not_exists` conditions. Path resolution follows the
same `resolve_file_path` rules as `file_exists_after` (supports world/, meta/,
and absolute paths; glob wildcards preserved).

### `metric_threshold`

Runs an allowlisted bash script, extracts an integer from its output, and
compares it to `min` / `max` bounds. Use for "at least N replay candidates
exist" or "cache hit ratio exceeds X" preconditions where `command_succeeds`
is insufficient because the interesting signal is not an exit code but a
count.

```yaml
- type: metric_threshold
  id: pc-replay-candidates
  description: "At least 3 replay candidates exist"
  command: "bash core/scripts/pipeline-read.sh --replay-candidates"
  extract: "json_length"    # see extract modes below
  min: 3                    # optional; at least one of min/max must be set
  max: 100                  # optional upper bound
  timeout_seconds: 30       # default 30, capped at 120
```

**Extract modes:**
- `stdout_int` — parses first signed integer from stdout (tolerates trailing text)
- `json_length` — parses stdout as JSON; `len()` of array or dict
- `exit_code` — uses the script's exit code as the metric (for scripts that
  encode the count in exit status)

**Safety:** same allowlist as `command_succeeds` (`bash core/scripts/`,
`bash world/scripts/` prefix only). No field interpolation into the command.

### `after_time`

Passes once `anchor + delay_seconds` is in the past. Registered in
`PREDICATE_TYPES` since before this section existed and undocumented until
2026-09-09 (g-115-9468) — an omission with teeth, because the copy-a-date
anti-pattern below is the shape an author reaches for when nothing tells them
what this type is *for*.

```yaml
- type: after_time
  id: census-window-7d
  anchor: "2026-09-07T09:57:59"   # ISO 8601; tz-aware is converted to naive local
  delay_seconds: 604800
```

Clock-skew grace is applied, so a peer box a few seconds behind does not read
the window as still open.

On a RECURRING goal, `recurring-precondition-sweep.py` never shelves on a closed
`after_time` gate (g-115-7126): it leaves the record untouched and counts the goal
`waiting`. A shelve would restart the clock at now, so the goal would then wait a
full interval past the moment the gate opens (measured: a 1080 h goal gated a week
out would have slept six weeks, past its own deadline). An anchor the evaluator
cannot read still shelves.

**Use it for a WINDOW — an interval that must simply elapse.** Every legitimate
live use anchors on an event whose timestamp is immutable once it happened: a
deploy's `LastModified`, a DNS change's `SubmittedAt`, a provisioning
completion, the start of a soak.

> ⚠ **Never use it to proxy a MUTABLE external state.** The tell is that the
> anchor is a value *copied out of something that can change*. A copied value
> has no feedback path to its source, so it drifts silently in **both**
> directions — stuck long after the source cleared, and open before the source
> actually permits, which is the fail-dangerous one. Measured on deploy holds,
> both directions inside three hours (g-115-9468): frozen 25.75h past a release,
> and would have opened 16h before a re-armed window on a repo that
> auto-deploys on push. The remedy is always the same shape — a
> `command_succeeds` predicate that ASKS the live source. For deploy holds
> specifically that is
> `bash world/scripts/deploy-hold-check.sh --target-only <target>`; see
> `world/conventions/deploy-holds.md` § "Waiting on a hold from a goal".
> An `after_time` anchor is honest only when re-reading its source could not
> change the answer.

> ⚠ **It is a ONE-SHOT: it opens once and NEVER re-closes, so it cannot gate a
> RECURRING event.** This is a separate defect from the mutable-anchor one
> above and survives a perfectly honest, immutable anchor. A goal gated on "the
> NEXT <periodic thing>" is correctly gated until the first occurrence and then
> **permanently ungated** — which is worse than having no precondition at all,
> because the record still displays one and reads as protected. Measured
> 2026-09-13 (g-369-300): a 72h-cadence digest gate fired at 14:22:32, gated
> that day's send correctly, then sat open; with its only gate spent the goal
> ranked **#1 of 1832 at 18.79** while having no agent-side move left, and each
> agent that picked it paid a multi-MB read to rediscover that. **Re-anchoring
> at the next occurrence is not a fix** — it buys exactly one cycle and then
> fails identically. Ask at authoring time whether the event happens ONCE or
> REPEATS; if it repeats, this is the wrong type.
>
> The remedy is again `command_succeeds` asking the live source — but **verify
> the command can actually FAIL before trusting it.** Measured on the same
> goal: the natural candidate script had no schedule-only mode and returned 0
> whether or not the event was due, so the predicate would have ALWAYS PASSED.
> An inert gate is worse than an absent one (`guard-6571@ayoai-mind`), and "always passes"
> renders identically to "correctly passes" — run the two-directional control
> (`guard-1636@ayoai-mind`). Where no command can discriminate, use a
> `precondition_unmet:` `defer_reason`, which re-probes on the precheck cadence
> instead of pretending to be structural.

### `vcs_commits_since`

Passes when a git repo has at least `min_count` commits committed **strictly
after** a cutoff timestamp. The principled event-gate for recurring review
goals: instead of a time-proxy interval, fire only when the lane repo received
new commits since the goal last ran (eliminates the manual interval-rebase
class — g-001-241 / g-001-243).

```yaml
- type: vcs_commits_since
  id: pc-new-framework-commits
  description: "Fire only when framework code changed since this goal last ran"
  repo: "."                              # optional; default PROJECT_ROOT. Absolute or PROJECT_ROOT-relative.
  since_goal_last_achieved: "g-001-12"   # cutoff = this goal's lastAchievedAt (event-gate form)
  # --- OR, instead of since_goal_last_achieved: ---
  # after_ref: "git:HEAD"                # cutoff via the after_ref grammar (git:/iso:/file:)
  paths: ["core/scripts", "core/config", ".claude"]   # optional git pathspec — scope to code, exclude state churn
  author: "Some Author"                  # optional git --author filter
  grep: "Co-Authored-By: alpha"          # optional git --grep (commit-message) filter
  min_count: 1                           # optional, default 1
```

**Cutoff source** (exactly one required):
- `since_goal_last_achieved: <goal_id>` — resolves to that goal's
  `lastAchievedAt` (recurring) or `completed_date`. A recurring review goal
  wires its OWN id here so it self-gates on new commits. Looked up across the
  world live queue, the archive, and the bound agent's queue.
- `after_ref: <git:|iso:|file:>` — the shared after_ref grammar (see below).

**Strict comparison, no grace window.** Unlike `file_exists_after`, this
predicate uses a strict `commit_date > cutoff` with NO clock-skew grace. The
commit date and `lastAchievedAt` come from the same local clock, and a grace
window would re-count the triggering commit on the next pass — re-creating the
streak-contraction artifact the predicate exists to eliminate.

**`paths`** is a git pathspec (str or list). Use it to scope the count to code
files and exclude per-iteration agent-state commits (`agents/**`) that would
otherwise keep the gate permanently open in PROJECT_ROOT.

**Authoring a landing gate (`after_ref: iso:` plus `paths`).** The count is a
path-limited `git log --format=%cI -- <paths>` run WITHOUT `--full-history`, so
history simplification prunes merge commits and the dates compared are the
committer dates of the content commits that touched `paths`. The same change can
reach the target branch as a DIFFERENT commit than the one whose time you copied
into the cutoff, with its own committer date, and a cutoff later than that date
never clears: the goal stays gated with nothing in the selector to say why
(`guard-4426@ayoai-mind`). Measured 2026-10-13 (g-353-161): the cutoff `iso:2026-10-12T17:21:03`
was the worker commit's time; the change had landed on main as another commit
committed 17:20:25, 38 s earlier, and the later reducer merge was pruned from the
count, so the gate stayed closed for 16 h until the cutoff moved to 17:20:00. Set
the cutoff before the work began, not at a commit's own time, and before storing
the gate run `git -C <repo> log --format=%cI -- <paths>` and confirm the
landing's date falls after it (`guard-5121@ayoai-mind`).

**Safety:** no field is interpolated into a shell — `git log` runs with an argv
list (`shell=False`), so `repo`/`paths`/`author`/`grep` cannot inject. Non-git
`repo`, git errors, unresolvable cutoffs, and missing cutoff source all fail
closed (predicate fails, never crashes).

### `pr_merged`

Passes when a GitHub PR is **MERGED**. The branch-per-goal estate gate
(g-115-2593 / rb-3995@ayoai-mind): in estates where each Apply goal ships on its own
branch, a foundation goal is marked `completed` when its code lands on its OWN
branch — but its PR can stay open, so the substrate is off-main and plain
`blocked_by`-on-completion falsely reads the dependency as satisfied. Stacked
goals carry this predicate (WITHOUT `selector_skip`) so the selector keeps them
out of candidates until the foundation PR actually merges; the pre-claim
re-check and `precondition-defer-recheck` (Phase 0.5b.3) resurface them
automatically once it does. Scaling note: per-TTL probe cost grows with the
number of DISTINCT concurrently-OPEN gated PRs (one 15s-timeout `gh` probe per
PR per TTL expiry — many goals gating on ONE PR share one cache entry). If an
estate accumulates many distinct open-PR gates, set `selector_skip: true` on
the long-tail entries (they then gate at pre-claim re-check / Phase 0.5b.3
instead) and keep selector-time gating for the near-frontier ones.

```yaml
- type: pr_merged
  id: pr89-merged
  repo: "owner/name"        # GitHub slug — the REMOTE owner/name, NOT the local
                            # directory name (probe `git remote get-url origin`
                            # when unsure; the two diverged in the first live use)
  pr: 89                    # positive int
  cache_ttl_minutes: 30     # optional; re-probe interval while the PR is OPEN
```

**States:** `MERGED` → pass (cached terminally — merges never un-happen).
`OPEN` → fail, re-probed after `cache_ttl_minutes`. `CLOSED`-unmerged → fail
with an abandoned-foundation warning (cached 24h, so a reopened PR recovers
within a day).

**A wait on a PR closed without merge** can never pass, so
`precondition-defer-recheck` signals it, for `pr_merged` and `pr_ready` waits
alike: an `Unblock:` goal (`origin_signal: unblock:<goal>`) and one note on the
waiting goal, once per set of closed PRs. Nothing is cleared. The sweep trusts a
state only behind two controls (a nonexistent PR unreadable, an open PR reading
OPEN); a failed read is `unknown`, never merged or closed (g-353-13728). When no
waited repo has an open PR, a state counts only in a repo where a PR that GitHub
lists in that state was just read right.

**Cache:** per-agent, at `agents/<agent>/session/pr-merge-state-cache.json`,
keyed `owner/name#pr`. Bounds `gh` network calls to ≤1 per PR per TTL per
agent even though the selector evaluates every iteration. No bound agent → no
cache (evaluates live).

**Failure posture:** probe errors (no `gh`, network, auth) trust a stale cache
entry when one exists (grace — the last observation beats flapping); with no
cache they fail closed per library convention, keeping the goal gated until a
`gh`-capable evaluation observes the merge.

**A goal's own PR.** The writer refuses this type on a PR the goal itself has to
land: the selector withholds a goal whose wait is unmet, so no Body could claim it
when its merge turn opens, and the refusal prints what to store instead. When no
Body of the goal runs the merge (a merge seat's batch or the owner lands it), keep
the type and say who lands it: `goal-precondition-set.sh <goal> --entry-file F
--force-defer "<who lands it and why>"`. Never store that wait as
`not_machine_checkable`, which nothing re-reads, or as a command that reads a
window of the board, which ends without the merge (g-353-13728). A `not-due`
release that only says in words that it waits for a merge is refused with a ready
entry where the world lists a check for it (`world/config/release-wait-checks.yaml`).

### `pr_ready`

Passes when a GitHub PR is **not a draft**: open and marked ready for review, or
merged. The sibling of `pr_merged` for a wait that ends at the ready flip, not
at the merge (g-115-15735). Express such a wait here, never as a
`command_succeeds` over `gh pr view ... isDraft`: `gh` is outside the command
allowlist, so that form is refused and the selector reads NOT EVALUABLE
(PERMANENT) on every pass. If the wait should follow the MERGE, use `pr_merged`.

```yaml
- type: pr_ready
  id: pr539-ready
  repo: "owner/name"        # the REMOTE owner/name, as for pr_merged
  pr: 539                   # positive int
  cache_ttl_minutes: 30     # optional; re-probe interval while the PR is a draft
```

**States:** `OPEN` and `isDraft: false` -> pass. `MERGED` -> pass (cached
terminally). `OPEN` and still a draft -> fail, re-probed after
`cache_ttl_minutes`. `CLOSED`-unmerged -> fail with a warning (cached 24h).

**Cache:** the same per-agent file as `pr_merged`
(`pr-merge-state-cache.json`), under the separate key `owner/name#pr#ready`.

**Failure posture:** as `pr_merged`. A failed read (no `gh`, network, auth,
unexpected payload) trusts a stale cache entry, else fails closed and stays
`evaluable`, because a runtime read failure is a transient measurement. Only a
malformed predicate (bad `repo` or `pr`) is `evaluable: false`.

### `host_is`

Passes only on the box named by `host`. A goal whose remedy can run on ONE
machine (a repair of that machine's own git tree or disk) names the machine
here, so the selector offers the goal to a Body on that box and to no other.
`intended_agent` cannot express this: it names the AGENT, and one agent runs
Bodies on many boxes (g-115-14043: four cross-box holds in one day, the longest
7.8 h, on a goal only the filing box could act on).

```yaml
- type: host_is
  id: pc-host-box-a
  host: "box-a"             # the box identity string; compared case-insensitively
  box_local: true           # the verdict depends on WHICH box evaluates it
```

**Identity** is the fleet SSOT `_session_telemetry._machine_id()` (`MACHINE_ID`
env, else the hostname), and a filer stamps that function's value (the
watchdog's `_box_id()` delegates to it). The pin passes when `host` matches
EITHER that value OR the evaluating process's hostname. `MACHINE_ID` is an env
var, and one box runs processes with and without it (the daemon spawn scrubs
it), so a pin filed where it was unset names the hostname while a selector where
it is set reads the configured name; one signal alone would hide the goal on its
own box. `platform-check.sh --machine` matches the same two signals for the same
reason. A box whose identity cannot be resolved (`unknown`) names no box: the
filer leaves the goal unpinned rather than pin it to nobody.

**Verdicts:** the named box passes. Any other box fails with `host mismatch` and
`evaluable` stays true, because the same pin passes on its own box, so it is not
a permanent gate: `goal-selector.sh blocked` there lists the goal as
`precondition_unmet` and names the pin's `id`. A missing, blank or non-string
`host` fails with `missing required field: host` and `evaluable: false` (closed
and permanent: fix the predicate).

**Caveat:** a pin to a box that no longer exists leaves the goal selectable by
nobody. Whoever writes a pin needs a close path that runs ON the pinned box
(GitDriftProbe's auto-retire is one), or a retirement for decommissioned boxes.

### `review_verdict`

The goal waits for a close-review verdict on `goal_id`. Passes once that goal's
CURRENT verdict (the last entry of `world/audit-reports/close-reviews/<goal_id>.json`,
read from the store of record) was written at or after `since`, **APPROVE and REJECT
alike**: an APPROVE lets the close through, and a REJECT has to return the goal for
rework. Use it for every wait on a close review, never a script that opens only on an
APPROVE: two such scripts hid rejected goals from every walk for hours (g-378-19061).

```yaml
- type: review_verdict
  id: pc-review-verdict
  # goal_id: g-NNN-NN      # optional: the setter fills the goal the entry is stored on
  # since: <ISO>           # optional: the setter fills the moment the goal's own review was asked for
                           # (review_requested), else the storing claim's claimed_at, else now
```

- Store it with `goal-precondition-set.sh` or a not-due `worker-release.sh`
  `--predicate-file` (which stores it alone, no `defer_reason`).
- A verdict written after that moment passes at once, so a verdict that lands while the
  releasing Body still holds the goal is not lost. The request counts and not the claim,
  because a session that renews its claim moves `claimed_at` past a verdict that came
  in between (g-353-13854).
- A not-due release does not keep a goal whose verdict wait was unmet at store time
  for its 12 h: the wait itself holds it until the verdict arrives or the wait's time limit passes.
- When a verdict is written, `close-review-verdict.py` also clears a
  `precondition_unmet:` defer written beside such a wait (through the defer sweep,
  with its guards), so the goal is offered on the next walk.

## `after_ref` Grammar

Shared by `file_exists_after` and `goal_completed_after`:

| Form | Resolution |
|------|-----------|
| `git:<sha-or-ref>` | `git show -s --format=%cI <ref>` run in PROJECT_ROOT |
| `iso:<timestamp>` | Parsed as ISO 8601 (tz-aware → naive local) |
| `file:<path>` | this box's LOCAL mtime of the referenced file (absolute or relative to PROJECT_ROOT); a file pulled from the store carries its pull time, so use `iso:` or `git:` for an anchor every box must agree on |

A 60-second grace window is applied to all mtime/timestamp comparisons to
absorb small clock-skew between the cutoff source and the file's clock (the
store's, for a governed file on an own-cloud box: see `file_exists_after`).

## Evaluator Contract

`core/scripts/predicate.py` exposes:

```python
evaluate(predicate: dict) -> PredicateResult
evaluate_all(predicates: list, *, mode="fail_fast", include_skippable=True) -> list[PredicateResult]
```

`PredicateResult` fields: `passed`, `type`, `predicate_id`, `observed_value`,
`reason`, `evaluable`, `launch_failed`, `evaluated_at`. Never raises — every error path returns a
PredicateResult with `passed=False` and a descriptive `reason`.

Unknown types, malformed predicates, and evaluator errors all fail closed
for the offending predicate only, until its `net_at` if it carries one. The caller decides
whether to block the goal on the result.

## Fail-Open Behaviour

- **Malformed non-dict precondition entries** in a goal's list are logged and
  skipped (neither blocks the goal nor causes a crash).
- **Unknown predicate type** blocks the goal. Surface in
  `collect_blocked` diagnostics.
- **A predicate that never passes** withholds its goal until its `net_at`, and for good when it carries
  none (§ "Stored waits: the time limit" says which do not). `defer_reason_timeout_hours` does NOT end
  it: that timeout ends a `defer_reason`, and the selector goes on evaluating the predicate after it.
  Until 2026-12-26 this line claimed the opposite, and 75 stored waits of open goals had no end at all.

## Deferral Flow

1. **Selector filter** — runs every pass. Filters goals with any unmet
   structured precondition out of the candidate pool. Does NOT write to
   JSONL (the goal re-enters naturally on the next pass if state flips).
   Tags `_precondition_unmet: [<ids>]` on the goal dict for diagnostics.

2. **Pre-claim re-check** — runs in `aspirations-execute` Phase 4 Preamble.
   Catches the selector→claim race. If any structured precondition fails
   now, the goal is deferred:

   ```
   defer_reason     = "precondition_unmet:<comma-separated ids>"
   defer_reason_set_at = "<now>"
   ```

   `defer_reason_timeout_hours` (120h) ends the defer. What ends the predicate behind it, when its
   event does not come, is its own `net_at`.

3. **Auto-clear sweep** — runs in `aspirations-precheck` Phase 0.5b.3, once
   per loop iteration. For any goal whose `defer_reason` starts with
   `"precondition_unmet:"`, re-evaluate the goal's structured preconditions.
   If all now pass, null out `defer_reason` and `defer_reason_set_at`. The
   goal re-enters the candidate pool on the next selector pass.

## Storing a precondition on an existing goal

`aspirations-update-goal.sh` refuses a dotted path and replaces the whole `verification`
object, so a hand-written write drops every outcome, check and precondition it did not
rebuild (guard-2444@ayoai-mind). Use `bash core/scripts/goal-precondition-set.sh [--source
world|agent] <goal-id> (--entry-file <path> | --entry-stdin) [--dry-run]` (g-115-12846):
it evaluates the entry first (refusing one the evaluator cannot evaluate, and reporting
`holds_now: false` when the entry already passes and so does not withhold the goal),
adds the entry or replaces the one with the same `id`, and reads back that nothing else
moved. A goal whose `verification` is null or absent gets `{outcomes: [], checks: [],
preconditions: [entry]}`; any other non-object is refused with rc 4 (g-115-16247).
`--dry-run` also serves as a read-only check of a stored entry (`action: unchanged`).

An entry whose check cannot START here (the shell's exit 126 or 127) is refused with rc 2 and the shell's
own words: it would read as "not met yet" for ever and never see its event (g-353-13854; g-391-433 named a
world script by its name in `core/scripts`). A script that is newer than this checkout is such a case too:
pull first. A check that can run on one other machine only says `box_local: true`, and an entry beside a
pin (`host_is` and the like) is not asked.

**Writing the defer without freezing the goal.** `aspirations-update-goal.sh <goal>
defer_reason "precondition_unmet: ..."` also reads a date in that text and stores it as
`deferred_until` (guard-4474@ayoai-mind) when none is stored or the stored one has lapsed; a
`deferred_until` still in the future is kept (caller-supplied wins, g-115-5131), so moving a wait
LATER needs its own `deferred_until` write (measured 2026-12-10 on g-353-13669).
`precondition-defer-recheck` skips a goal whose
`deferred_until` is still in the future, so the stored precondition could pass and never
clear the defer. The write prints nothing about it. The date reader skips a date the text
names as its safety net (`net <date>`, `safety net <date>`, `<date> net`; the stored wait
enforces its own net, g-378-17293) and a due date (`by <date>`, `resolves_by <date>`,
`<date> deadline`; g-115-1783, g-115-15507). Any other date still becomes the gate.
After the defer write, read `deferred_until` back and null it unless you meant that gate:
`aspirations-update-goal.sh --source <src> <goal> deferred_until null`. On a
hypothesis-resolution goal the date is never `resolves_by` (guard-3208@ayoai-mind).

### Stored waits: the stamp, the retire and the cap (g-353-13715)

Nothing used to take a stored wait out. g-370-09 carried 19 of them in a 39,514-byte `verification`
block going back to 2026-11-16: every one is evaluated at every selection (a `command_succeeds` wait
runs its command) and every one rides every claim response. Three rules bound the pile, all in
`core/scripts/gates/stored_waits.py`:

- **The stamp.** The writer sets `stored_at` (naive UTC, the format of every timestamp in a goal record)
  on each wait it stores, and overwrites one the caller supplies. A precondition a goal was filed with,
  or written into `verification` by hand, carries no stamp, may be a standing condition (a host pin, a
  curriculum gate) and is never retired. Storing the same entry again changes nothing (`action:
  unchanged`), except a wait stamped before the goal's CURRENT claim, which is stamped afresh
  (`action: refreshed`): the claim crossed it, so the next release would retire it.
- **The retire.** A stamped wait is *spent* once its goal has been claimed after the wait was stored:
  the selector withholds a goal whose stored wait is unmet, so the claim could be granted only once the
  wait held. The daemon retires the spent waits in the write that ends the claim (`release` of any
  kind, `complete-by` for a one-shot or a recurring goal, an `update-goal` write of a terminal status),
  under the goal's own lock, and names them in the response's `warnings`. It never runs a command to do
  it. Never retired: an entry with no stamp or no `id`, a wait with `selector_skip` (the selector never
  evaluates it, so a claim proves nothing about it), a `box_local: true` wait (its verdict is one box's
  or agent's, so a claim elsewhere proves nothing about it: it is retired only by id), a wait stored at
  or after the claim's start (stored DURING the claim being ended: a Body stores its gate before it
  releases; one that session has renewed since stays the same claim: the daemon marks the wait
  `carried_at`), a wait whose time limit had passed when the claim began (the claim may rest on the
  limit alone; it goes once the claim stored a wait on an event itself, which takes its place) and a string
  entry. A retire that would START a not-due hold is skipped and noted: a spent wait anchored at or after
  the goal's last not-due release is what lifts that 12 h hold
  (`reducer_selection_policy.goal_not_due_release_at`), and a later release retires it.
- **The cap.** `core/config/aspirations.yaml` `stored_waits.max_per_goal` bounds a goal's LIVE
  entries, everything in `preconditions` that is not spent. A write is refused only when it leaves the
  goal with more live entries than the cap AND more than it held (introduced-only), so a goal already
  over the cap can still be edited, shrunk and cleaned, and nothing is evicted to make room. The daemon
  refuses an `update-goal` write of `verification` (`400 stored_wait_cap`, Layer 0f, no override) and
  `goal-precondition-set.sh` refuses the same store client-side (rc 8, nothing written), so a daemon
  that predates the layer cannot let one through. The add-goal path is not governed: a precondition a
  goal is FILED with is a declared dependency.

`bash core/scripts/goal-precondition-set.sh [--source world|agent] <goal-id> --retire-id <id>
[--retire-id <id> ...] [--dry-run]` removes the entries with those ids and changes nothing else: the
way out of the cap for a wait that has already passed, and for a pile stored before the stamp existed.
An id the goal does not hold is refused, and the read-back checks that everything else is as it was.
The READ-SURFACE line of `aspirations-claim.sh` counts the `verification` block in its total too, so a
pile shows at claim time.

### Stored waits: the time limit (g-353-13847)

A failing stored wait withholds its goal at every selection, and nothing else ends it. A wait on an event
that nobody was asked to bring about therefore hid its goal for good, important ones too. A wait on an
event now gets an end, `net_at`, in the write that stores it (`time_limit` in
`core/scripts/gates/net_backoff.py`):

- **How long.** One step of the net-backoff ladder plus an hour, counted from the write: 24 h up to the
  second not-due hand-back since the last progress entry, 48 h from the third, 96 h from the fifth, the
  one about to follow counted in. A moment that the command itself names (`--net`, `$(date ...)` against
  a time) is no end of the wait, because it may be one of two conditions that both have to hold: when it
  lies ahead, the step counts from there.
- **Who sets it.** `goal-precondition-set.sh` on the wait it stores; the daemon on every wait a goal is
  filed with, alone or in a new aspiration, and on each new wait in a whole `verification` write (not when
  an aspiration's `goals` are rewritten whole). The writer is told: a NOTE on stderr, or `warnings`. The
  same wait stored again through the setter keeps a limit that is still ahead; one that has passed, is
  missing, or was crossed by the goal's current claim starts anew. In a whole-block write it keeps what it
  had.
- **A wait on another goal** (`goal_completed_after`) holds past its limit for as long as that goal is open
  (pending, in progress or blocked): what keeps it is looked for there. From its limit on it opens when that
  goal ended without completing, was parked as a candidate, completed before the cutoff, or cannot be read.
  Two goals that wait on each other stay shut past every limit; `dependency-cycle-check.py` finds those.
- **Which waits get none.** One that ends by itself (`after_time`, `--safety-after`); a test of the box or
  the agent (`box_local: true`, `host_is`, the platform and curriculum checks); a `selector_skip` or
  `not_machine_checkable` entry; any wait of a recurring goal, whose interval is its gate; and a guard. Tag
  a which-box or which-agent test `box_local: true`: without the tag its limit offers the goal to the very
  box or agent the test keeps out.
- **A guard** has to stay shut however long it takes ("production is on hold"). It says so itself:
  `no_limit: "<why, and who ends it>"`. Anything in that field but words counts as nothing. The daily
  stuck-goal list names each one that nobody has confirmed for a week; the same wait given to
  `goal-precondition-set.sh` again confirms it (`confirmed_at`).
- **What happens then.** The goal is offered again. Its claim looks once more, and when the event has still
  not happened it prints `NO RECORD THAT THIS HAS HAPPENED` with the wait. The claimer finds who must act
  (does that step, or finds or files the goal that does it), and waits on that goal with
  `goal_completed_after` or `blocked_by`.
- **What a hand-back does.** A wait on an event that the claimer stored takes the place of the ones whose
  limit had passed when the claim began: those go. Without one (an `after_time` clock, a test of the box and a
  guard are none) a not-due release says that the event is still to come, so the wait stays and its passed
  limit moves one step of the ladder on. Any other kind leaves the goal offered.
- **A limit proves nothing.** Whatever asks whether the event has happened (the defer sweep, the setter's
  `holds_now`, the drift check, the release warning) evaluates the wait without its limit (`event_only`), so
  a passed limit never clears a defer.
- **Naming your own.** An entry may carry its own `net_at`. In the setter and in a whole-block write the net
  backoff bounds it from below, like any clock; nothing bounds it from above, so a far date is the writer's
  own choice. A completion check in a `verification` the daemon is given to store never keeps one, since a
  check must not pass by waiting.

A hold in words alone (`defer_reason: "precondition_unmet: ..."`, no stored wait) ends by the same ladder:
goal-schemas.md § Deferred Goal Fields.

## Contrast with Other Mechanisms

| Mechanism | What it expresses | Written when | Cleared when |
|-----------|------------------|--------------|--------------|
| **Structured precondition** (this doc) | "This *declared* dependency must hold before I can start" | Goal template / creation time | Auto on predicate flip |
| **Blocker** (CREATE_BLOCKER protocol) | "I was surprised by an infrastructure failure during execution" | Post-failure by the agent | Unblocking goal completes |
| **`blocked_by`** | "This goal depends on another goal reaching terminal status" | Goal creation | Prereq goal completes |
| **Free-text `defer_reason`** | "Some condition I can only describe in prose" | Manually or by LLM | Manually; `precondition_unmet:` after 24 to 96 h or at a moment it names; any other after 120 h |

The four exist side by side. Preconditions are the right tool when the
condition is declared up front AND machine-checkable. Blockers remain for
unexpected failures. `blocked_by` remains for simple goal-order dependencies.
Free-text `defer_reason` remains for LLM-judged soft conditions.

## Worked Example

Goal depends on a fresh run of a domain pipeline after a code change:

```yaml
- id: g-test-01
  title: "Verify widget-service behavior under the new retry logic"
  verification:
    preconditions:
      - id: pc-fresh-log
        type: file_exists_after
        path: "world/artifacts/widget-service/runs/*.log"
        after_ref: "git:HEAD"
        min_count: 1
      - id: pc-upstream-done
        type: goal_completed_after
        goal_id: "g-test-00"
        after_ref: "git:HEAD"
    outcomes:
      - "Retry logic exercised end-to-end in the test output"
```

The selector filters `g-test-01` until both predicates pass. When a new log
appears and `g-test-00` re-completes, the goal appears in the ranked pool
automatically.
