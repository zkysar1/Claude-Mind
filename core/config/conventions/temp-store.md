# Temp Store Convention

Canonical temp store for agent working documents and anything else awaiting
review. The single permitted write target for transient working files that
used to scatter across `reports/` and ad-hoc locations.

- **Path**: `agents/<agent>/temp/`
- **Lifecycle**: between-step staging — preserved across iterations,
  compactions, and recovery until a review decides each item (`/drain-temp`;
  § The decision log). Nothing in `temp/` is deleted without a recorded
  decision.
- **Durability**: own-cloud S3-synced (git-ignored). The owncloud sweep
  pushes `temp/` to S3 like other governed agent state (it is not in
  `_EXCLUDE_DIRS`). Pulling it back is OPT-IN since g-115-4574:
  `owncloud-pull.sh --with-temp` runs `pull_temp` (root `.md`/`.json` working
  docs plus `drained/`, with the same no-clobber freshness gate as session
  continuity); the default `/start` pull skips temp/, because sweeping it made
  the pull's cost scale with scratch population. So a machine-moved agent's
  temp/ stays in S3 until asked for — nothing is lost, it is just not local.
  ALL of `temp/` is gitignored (g-115-1765) — working docs, the `drained/`
  audit trail, pure ephemera (`.log`/`.txt`), and any ad-hoc scripts/subdirs.
  Durability is the S3 sync above, not git: `temp/` is a transient staging area
  (every item is reviewed, then routed home or discarded), so it does not belong on the
  shared git surface — and cross-agent temp peeking is an anti-pattern anyway
  (see 'Searching temp/'). Only `.gitkeep` is tracked, to preserve the dir on a
  fresh clone. Unlike `session/`/`sessions/`, the ignore is now a portable
  committed `.gitignore` rule (it previously lived only in a machine-local
  `.git/info/exclude`, which did not travel to fresh boxes — the g-115-1765 bug).
- **Purge reclaims the store of record — since g-115-6196 (`bba547e57`), and NOT
  before.** The S3 sync above has a consequence that is easy to miss and was
  live for a long time: because `temp/` is a real sync root, a local `find
  -delete` reclaims *nothing*. Every purged file remained an object in the
  authoritative store, so a purge was **not durable** (any `owncloud-pull.sh
  --with-temp`, fresh clone, or transplant restored it) and the store was never
  reclaimed. Measured at the time: one agent's local temp went to 31 files / 60 MB
  while its S3 prefix held 23,125 objects / 3.33 GB. `temp-drain-purge.sh` now
  pipes its exact deleted set into `owncloud_sync.py --purge-propagate`
  (its "Backend delete-propagation" block), which `delete_object()`s each key. The
  flag reads its paths ONLY from stdin and refuses (rc 2, usage message) a
  terminal, an empty feed, or one silent past `PURGE_PROPAGATE_STDIN_TIMEOUT_S`
  (default 10s) rather than blocking (g-374-44). Four properties worth knowing
  before relying on it:
  (a) it is **ownership-gated** — a non-owner box refuses every key, so the S3
  half of a purge is an owner-box act, which is also where residue accumulates;
  (b) it is **fail-soft** — propagation failure degrades to the pre-fix
  local-only behavior and is recorded in the report's `backend_propagation`
  field rather than raised, so read that field instead of assuming, and read
  WHICH skip it names: `backend-not-owncloud-or-cli-unavailable` is a box that
  is genuinely not own-cloud, while `storage-backend-unset-env-local-declares-own-cloud`
  was an own-cloud box whose caller never exported `STORAGE_BACKEND`, where the
  remote copies of everything purged survived (g-374-44). `temp-drain-purge.sh`
  now loads `.env.local` itself for the propagation call when `STORAGE_BACKEND`
  is unset and `.env.local` declares own-cloud (g-115-14365), so that skip
  should not appear on the documented path; if it does, the shared copies
  survived and a re-run cannot repair them;
  (c) it is **not retroactive** — the historical backlog is untouched by design
  and is owned separately by g-115-6229, so a still-growing prefix count is
  expected and is not evidence the fix failed;
  (d) its counters are **head-gated** — `delete_object()` heads each key and
  returns False for one that is absent, so `deleted` counts only names that were
  current store objects when removed and `already_absent` counts names already
  gone. `deleted == requested` with `already_absent == 0` is therefore a
  before-measurement that every name was live, and no before-list is needed for
  that reading. A `--dry-run`'s `would_delete` has no existence check: it is a
  request count and says nothing about liveness (g-115-14365).
  Verified on the owner box by HEAD on a specific key (alpha,
  2026-08-15): present after push → **still present after a local `rm`** (the
  defect, reproduced) → absent after propagate; with `--dry-run` correctly
  reporting `would_delete` without deleting, and out-of-scope / other-agent
  paths refused.

---

## Why this exists

The knowledge retrieval pipeline searches a fixed set of stores (knowledge
tree, reasoning bank, guardrails, pattern signatures, experience, beliefs,
experiential index). A working document written ONLY to a slush directory
(historically `agents/<agent>/reports/`) is in none of them — it is
invisible to `/prime` and `retrieve.sh` forever. A second, disconnected
retrieval surface is not a style problem; it is lost knowledge.

`temp/` resolves this by being explicitly a STAGING area, not an archive:
every item in `temp/` gets a recorded review decision — its value goes to the
knowledge tree (the one long-term retrieval surface) or another store, a
script goes to a scripts folder, data worth keeping goes to a receipted
archive, and the rest is discarded. Nothing in `temp/` is meant to live there
permanently. A receipted archive folder (`temp/scratch-archive-<run>/`) is
retired by `core/scripts/scratch-archive-retire.py` (g-378-18201), not by
`/drain-temp` or the temp purge; the purge spares it because it carries a
`RECEIPT.md`.

## temp/ and temp/scratch/ — the one temp home (user directive 2026-11-09)

An agent has ONE place for temporary files, `agents/<agent>/temp/`, holding two
kinds of content:

| Property | `temp/` (top level) | `temp/scratch/<SID>/` |
|---|---|---|
| Content | Working documents with reuse value that DRAIN to the tree: analyses, briefings, audits, design docs, snapshots | Session scratch meant to have no reuse value (a later session did read 0.62% of entries, g-378-18076; a read counts as use, see "A read counts as use" below): probe dumps, redirect targets, JSON staging, suite logs, one-shot work files |
| Scope | Agent-wide | One session (`$MIND_SID`) |
| Lifetime | Until a review decides it (`/drain-temp`; § The decision log), or, on a machine that does not run the agent's main session, until housekeeping-tick lane R moves it into that machine's local archive after 7 untouched days (§ Unreviewed items) | Until housekeeping-tick lane S reclaims it, on every box and for every agent: untouched for 14 days (a read by a tool call counts as use) and held by no running process (below) |
| Drain target | Knowledge tree / reasoning bank / guardrails / experience; scripts to `world/scripts/` or `core/scripts/`; a receipted archive | Nowhere — ephemeral by definition |
| Sync | Synced to S3, pull opt-in (above) | **Machine-local**: `owncloud_sync` never pushes or pulls it, so a long-running writer can log there safely (guard-5206@ayoai-mind) |
| Git | Gitignored (`agents/*/temp/*`, g-115-1765) | Gitignored (the same rule) |

In a Bash call the path is `agents/$MIND_AGENT/temp/scratch/$MIND_SID/`; both
variables are injected into every agent Bash call. `mkdir -p` it before the
first write.

**Decision rule**: if the content might be worth encoding into the knowledge
tree later, write it to `temp/`. If it is consumed within the session, write
it to `temp/scratch/<SID>/`.

### The homes it replaced are refused, naming the path to use instead

Both L1 hooks (`path-resolution-hook.py` for Write/Edit, `bash-path-resolution-
hook.py` for Bash write targets) refuse these, and each refusal names the exact
one-home path, so one retry lands in the right place:

| Refused write target | When | Since |
|---|---|---|
| `agents/<agent>/sessions/<SID>/scratch/` | always, bound or unbound | 2026-11-09 (was the L1 scratch home) |
| `agents/<agent>/session/scratch/` | always, bound or unbound | 2026-11-09 (still cleared on recovery: `session-manifest.yaml`) |
| the harness scratchpad (`<system-temp>/claude-<uid>/...`) | always, bound or unbound | 2026-08-21 (`no-scratchpad.md`) |
| an agent's own file in system temp (`/tmp`, `/var/tmp`, the OS temp dir) | bound session with `local-paths.conf` | 2026-11-09 (was write-exempt) |

Temp files a TOOL makes for itself are unaffected: pytest's `tmp_path`, `mktemp`
inside a script, `run-full-suite.sh`'s own default log dir. The hooks see only
what the agent's own command names, and they key on write intent: reading any of
these paths, and moving files OUT of a retired home, stays allowed.

### The harness scratchpad is neither (2026-08-21)

There is a THIRD temp-shaped surface, and it is banned: the Claude Code
per-session scratchpad at `<system-temp>/claude-<uid>/<project-slug>/<sid>/`, which
the platform's system prompt actively tells the model to use. It sits outside
every governed root, so nothing in this table applies to it — no drain, no
receipts, no citation protection, no S3 durability, no other agent can even
see it. Measured on this box the day it was closed: 1,854 dead project dirs
and 440 aged session dirs of unreachable work product. `.claude/rules/
no-scratchpad.md` is the behavioral override (the auto-memory precedent);
settings.json deny rules + the `path-resolution-hook.py` scratchpad branch
are the Write/Edit chokepoints (the hook fires before agent resolution, so it
holds even in unbound sessions); `housekeeping-tick.py` Lane B GCs legacy
strays. Everything that instinct would put there goes to the two columns
above instead.

### Scratch is reclaimed by age, and leaks are reported (housekeeping-tick lanes S and L)

A LIVE session's scratch grows without bound (25 GiB measured in one, on a disk
shared by every container on the host), and nothing else reclaims it while the
session lives: `cleanup-stale-bindings.sh` removes whole dead session dirs, and
Lane B sweeps the harness scratchpad.

**Lane S** runs `core/scripts/session-scratch-sweep.py --all-agents --apply` for EVERY
agent on the machine, on every housekeeping tick (bound to an agent or not), once per
`scratch_sweep_interval_hours` (default 12; the MACHINE stamp `last_scratch_sweep` in
`core/logs/housekeeping-tick-machine-state.json`; 0 turns the lane off). Owner directive
2026-12-12: "there should be no scratch files left behind (not swept)" (g-115-13702 built
the lane). It covers `temp/scratch/` and drains the two
retired homes. Each top-level entry gets one verdict (the sweep's header lists
them all): kept while its newest mtime-or-ctime is within 14 days or a running
process holds it; ARCHIVED first when a durable store names it, it holds a git
checkout with uncommitted or unpushed work, or the citation scan could not be
verified; otherwise removed. Nothing is removed in place: `--apply` moves each
entry into `core/logs/scratch-graveyard/<run>/` (kept 7 days), copies archived
entries into the box-local `core/logs/scratch-archive/` (one folder per agent,
one `scratch-archive-<run>/` folder per run) behind a `RECEIPT.md` written first
(regenerable dependency trees, meaning node_modules, `.next` and virtualenvs, are
moved but not copied, and the RECEIPT lists them; g-115-14860), reads every file
back by sha256, and records each move in
`temp/.temp-decisions.jsonl` (lane `scratch`). The lane has its OWN switch and is NOT
gated by `housekeeping_tick.shadow`, which ships true on every box: gated by it, the lane
never applied on 27 of the 32 machines probed on 2026-12-12, and a laptop worker box held 287
entries, 16.2 GB, none removed (rb-101777@ayoai-mind).

**A read counts as use, and a pin keeps (g-378-18312).** The idle clock is the newest
mtime-or-ctime, which reading a file never moves (access time cannot stand in for it:
83% of reused and 78% of never-reused idle files showed access time inside 7 days,
g-378-18076). So the PostToolUse hook `core/scripts/scratch-reuse-touch.py`, registered in
`core/config/hook-registry.json` (the dispatcher gives every harness that runs this
repo's hooks the same list), touches the top-level entry when a tool call reads or runs
it. It reads the path written in the call, with `$MIND_SID` and `$MIND_AGENT` taken as
the session's own; a read through any other shell variable, or of a path a script builds,
is invisible to it, and so is a read through a helper that makes no tool call of its own (a
REPL's file reader) or of a path spelled with backslashes; a listing, a write or a copy into
an entry does not count as use. That is why the window is 14 days and not the 7 it was. To keep an
entry past any window, create an empty file named `.pin-<name>` beside it (`touch
.pin-notes.md` pins `notes.md` in the same folder): the sweep keeps the entry and the
marker, shows them as `keep-pinned`, and lets go when the marker is removed. A pin is the
one standing exemption from "no scratch files left behind", so it stays visible in the
sweep's totals.

**Three rules for what age alone does not reach (g-378-19263).** On 2026-12-18, 24 boxes held 350 GiB
of scratch, and 337 GiB of it was younger than the 14-day window. One agent's box held 66 GiB in 2.9
million files, and 84 of them were copies of a repository export (24 GiB, 1.75 million files) inside
a working folder that was touched every day, so the folder's own clock never ran out.

- **A rebuildable copy goes after one idle day, wherever it sits.** A directory holding a file named
  `.scratch-rebuildable` is a copy its maker can make again from what is recorded beside it (an
  export of a commit, a variant of an export). Whatever makes such a copy writes the marker, and
  nothing else should carry one. With nothing inside it touched for `--rebuild-age-days` (1), no
  process inside it and no unsaved git work, the copy leaves an entry that stays and goes to a
  `scratch-rebuild-<agent>-<stamp>` graveyard run, deleted 2 days later. It is never archived and no
  citation is looked up for it. The marker's own times, and the times of the directory that holds
  it, count as no use. A pin keeps the copies inside the pinned entry too.
- **A size budget per agent and box.** When what an agent keeps after a run is over `--budget-gib`
  (10), its largest entries idle `--pressure-age-days` (3) or more are judged as old ones, largest
  first, until the rest fits. The live-process, citation and git checks still apply, and each such
  entry goes to the same graveyard and archive as an old one. An entry touched inside the pressure
  window, a held one and a pinned one are never taken, so an agent can stay over: the report says
  STILL OVER, and the `lane_s` row carries `over_budget` (each agent a run left over, with what stays
  and the budget) and `budget_agents` (how many agents were measured against a budget).
- **A listing of scratch is not a citation.** A `find` or `ls` of scratch that was kept in a store
  names every entry it walked. One such file named 613 of the 690 "cited" entries on one box, and each
  then waited for an archive copy nobody would read. A corpus file read in loose mode that names 100
  entries or more cites none, and the report names it. The narrative stores are never treated so.

Four things keep it from stalling or hiding:

- **The archive is box-local and expires.** An archive is deleted after 30 days and is
  not in `temp/`: it never syncs and `/drain-temp` never reviews it, so a cited entry's
  only other copy is on the machine itself (guard-8018@ayoai-mind). Archives that older code wrote
  to `temp/scratch-archive-<run>/` are retired by housekeeping lane X once they pass
  `scratch_archive_retire_age_days` (30): each folder moves to
  `core/logs/scratch-graveyard/scratch-retire-<agent>-<folder>-<stamp>/` behind a `RECEIPT.md`
  outside `temp/` (g-378-18297). This file once called them synced and so unsafe to
  delete (guard-7748@ayoai-mind); a listing of the shared store's `agents/<agent>/temp/`
  prefix for five agents on 2026-12-14 held no `scratch-archive-*` key, so the folders sit
  on the box that wrote them. Why the store holds none was not established. A tomb stays
  until `scratch_retire_tomb_keep_days` (housekeeping config, default 0, off) is set: the
  lane S sweep then deletes it that many days after the stamp in its name. Arm it only
  after a restore from a real tomb has been verified (guard-1301@ayoai-mind).
- **No entry stays for good because of its size.** An entry the archive cannot take
  (bigger than one run's 2 GiB cap, or an archive home that is unusable) is moved aside
  whole into a `scratch-hold-<agent>-<run>` graveyard run, kept 30 days. The dry runs
  of 2026-12-12 listed about 80 GiB of cited scratch as kept with no archive possible.
- **A run is bounded and resumes.** It starts no new entry after `LANE_S_TIMEOUT` minus
  300 s, reports the rest as `deferred`, and does not stamp, so the next tick carries
  on. One sweep of a machine runs at a time (`core/logs/scratch-sweep.lock`).
- **What it cannot move is listed.** An entry it cannot read (`keep-unreadable`; one
  6.26 GB entry on one container) is kept and reported.

To see what lane S did on a box, read its last record in
`core/logs/housekeeping-<agent>.jsonl` (`lane_s`: `verdict`, `totals`, `agents`, `over_budget`,
`apply`) and the run receipts under `core/logs/scratch-graveyard/`.

**Lane O** runs `core/scripts/temp-orphan-archive.py --all-agents --apply` for EVERY
agent on the machine, on every housekeeping tick (bound to an agent or not), once per
`temp_orphan_archive_interval_hours` (default 24; the MACHINE stamp
`last_temp_orphan_archive` in `core/logs/housekeeping-tick-machine-state.json`; 0 turns
the lane off). It moves week-old ORPHAN temp items — the temp review runs only where an
agent's MAIN session runs, and a box with no runner claim never uploads `temp/`
(owncloud_sync sweep owned-prune), so the local copy is the only one nobody else sees
(g-353-13724). This lane DELETES NOTHING: each item is copied to a box-local archive,
read back and verified (sha256, count, bytes), and only then is the original removed
from `temp/` — a MOVE, never a hard delete (archive-before-delete). The archive has NO
EXPIRY (owner directive): nothing in this repo prunes it.

The LOAD-BEARING GUARD lives inside the script, not in the tick: all four conditions
must hold before ANYTHING moves, evaluated in this order — (1) the claim read succeeded
with provenance `live-claims` (`owncloud_sync._owned_claims`); (2) this machine holds NO
claim for the agent; (3) ANOTHER machine holds a fresh RUNNING claim for it; (4) the
storage backend is NOT the local backend. `transient-error` and `unknown-machine` return
an EMPTY owned set, so reading empty as "not mine" would move the main box's own files —
the lane never acts on any other provenance. An agent running nowhere (no row, or no fresh
RUNNING row elsewhere) moves nothing. The claim guard is PURE and unit-tested
(`core/scripts/tests/test_temp_orphan_archive.py`); the lane only wires it to a cadence.

What moves: top-level `temp/` items the review lists as pending (the same
`temp_decisions.build_pending` gate — a decision in force keeps the item), untouched for
>= 7 days (newest mtime, matching the review's own freshness gate), and not held by a
running process. STAY PUT on top of that: cited items, git-tracked files, dotfiles,
drained/ and scratch/ (managed dirs), receipted folders, folders holding git work anywhere
inside (unpushed or dirty, untracked files, a stash, a commit on a detached HEAD), anything with a decision in force, anything held by a live process, anything
younger than the age gate. WHERE: `core/logs/temp-archive/agents/<agent>/temp-archive-<stamp>/`
— box-local, outside every synced tree, so it is never synced, reviewed or purged. One
folder per agent per run. `RECEIPT.md` is written FIRST (the temp purge never deletes a
folder that carries a RECEIPT), then each item: copy -> verify every file by sha256 ->
remove the original. Never overwrites: an existing archive path refuses the item and the
original stays. Each move is recorded in the agent's `temp/.temp-decisions.jsonl` (lane
`orphan-archive`, event `deleted`, the why naming the archive path).

The lane has its OWN switch and is NOT gated by `housekeeping_tick.shadow`, which ships
true on every box (it has its own switch, the MACHINE stamp above). One run of the machine
runs at a time (`core/logs/temp-archive.lock`); a run that cannot finish (deferred items)
does not stamp, so the next tick carries on. To see what lane O did on a box, read its
last record in `core/logs/housekeeping-<agent>.jsonl` (`lane_o`: `verdict`, `summary`,
`agents`) and the run receipts under `core/logs/temp-archive/`.

**Lane L** measures the retired homes and the harness scratchpad, and files ONE
`Investigate:` goal when files newer than `scratch_leak_window_hours` (default 24)
appear there. A leak means a writer the hooks cannot see, usually a script,
still targets an old home.

**Scratch writes are not changelogged.** `_fileops.append_changelog` and its daemon
twin skip any path under `temp/scratch/<SID>/` or the two retired homes
(`_fileops.is_session_scratch_path`, g-115-14697). Without the skip, a suite run with
`TMPDIR` in scratch appended one `changelog.jsonl` row per locked write a test made:
73 rows from one 30-test file, and 2,431 pytest-temp rows were committed to one
agent's store. `temp/` itself and the legacy `temp/scratch-archive-*/` folders are not scratch
and stay logged.

### Unreviewed items on a machine that does not run the agent (housekeeping-tick lane R)

The review runs only where an agent's main session runs: the precheck that files it
is a reducer phase, and a worker Body may not run it. Every other machine that holds
the agent's dir (worker Bodies, assistant seats) collects temp items that no review
there will ever see, and a machine without the agent's runner claim never uploads
that `temp/`, so its copy can be the only one. Measured 2026-12-13 on one desktop: 92
such items across four agents, 68 to 171 days old.

**Lane R** runs `core/scripts/temp-stale-archive.py --apply` on every machine, once
per `temp_stale_archive_interval_hours` (default 24; the MACHINE stamp
`last_temp_stale_archive`; 0 turns the lane off). Owner approval 2026-12-13
(g-353-13724): keep the review where it is, and on those machines move week-old items
into a local archive, deleting nothing.

- **Whose items.** An agent's, only when a successful read of the live runner claims
  puts its main session on another machine. A failed read moves nothing: its empty
  owned set looks exactly like "runs nothing here". The local backend has nothing to
  do, and an agent whose main session runs nowhere right now is left for its own
  machine.
- **Which items.** Those the review lists as pending (undecided, changed since their
  decision, or a keep that expired) that are untouched for 7 days (the newest mtime
  or ctime at any depth), named by no durable record the purge's cited set reads (a
  set that cannot be read moves nothing; one read in part protects only what it
  read), held by no running process this user can see (on Windows the rename itself
  is refused while a file is open), readable, not a link, free of git work, and, on
  Windows, short enough that every moved path stays within 259 characters. An item
  whose decision is still in force is the review's to finish.
- **How.** Each item is renamed, not copied, into
  `core/logs/temp-archive/<agent>/<run>/items/`, behind a `RECEIPT.md` written first
  that names each item just before its rename (a run stopped in the middle still
  names what it moved), then checked file by file against what `temp/` held (paths,
  sizes, sha256); a mismatch moves it back. `MANIFEST.json` and `SHA256SUMS` list
  every file; a run in which no item lands removes its own empty folder. Each move
  is a decision-log row with `event: "moved"`, so the item's history stays readable
  and a same-named item that turns up later starts undecided. A rename on one volume
  is a relocation, not an archive-then-delete: nothing is copied and nothing is
  deleted.
- **Where it lives.** The archive is never synced, reviewed, purged or expired: it
  can be the only copy, and it is on that machine only (guard-8022@ayoai-mind), as the items in
  `temp/` were. To return an item there, move `items/<name>` back to
  `agents/<agent>/temp/<name>` when nothing of that name is there, then touch it: a
  move keeps an item's dates (on Windows its creation date too), so an item put back
  unchanged is old enough for the next run to move it again.

To see what lane R did on a box, read `lane_r` in its last record in
`core/logs/housekeeping-<agent>.jsonl` and the receipts under `core/logs/temp-archive/`.
A run that could not take an agent's census, or that moved nothing while an item
stayed, records `skipped` (`census-unmeasured`, `no-progress`) and does not stamp, so
the next tick runs it again and the skip-streak detector files when it never clears.

### Do not cite a scratch path from a durable record

A goal description, tree node, reasoning-bank entry, or convention that names a
path under `temp/scratch/` (or a retired scratch home) is a durable pointer into
a machine-local target that lane S reclaims. It WORKS at write
time — the file is right there —
and the failure is silent and delayed. Write the content to `temp/` and cite
that, or inline the content into the record. (Lane S archives a cited entry
before removing it and keeps the archive 30 days, so the content survives for a month;
the pointer still dangles.)

**This is a narrow rule, and the narrowness is measured** on the old
`session/scratch/` home (echo,
`uname -r` 6.8.0-136-generic, 2026-08-06, own-cloud, 1,435 durable
surfaces — world tree + world conventions + world aspirations/reasoning-bank/
pipeline/guardrails/pattern-signatures + all 5 agent aspiration queues):

| predicate | distinct refs |
|---|---|
| `agents/*/session/` anywhere | 65 |
| …naming an at-risk `session-manifest.yaml` entry (`recovery_action: clear` ∪ `sync_tier: machine_local`) | 26 |
| …under `session/scratch/` — **the actual defect class** | **1** |
| `agents/*/temp/` (the sanctioned store), for contrast | 358 |

**Do NOT widen this into a gate on "durable record cites an ephemeral path."**
25 of those 26 at-risk citations are *evidence citations* — a record naming a
session file as the PROVENANCE of a measurement it already transcribes
(`Source: agents/<agent>/session/precheck-drops.jsonl, 92 precheck-end
records`). That is the exact discipline `guard-1476@ayoai-mind` mandates, so the obvious
gate would fire ~25 false positives on compliance with another guardrail and
train agents to drop their provenance stamps. The single scratch-shaped hit was
`g-335-941`'s own narrative quoting an already-remediated incident from another
deployment. The distinction that matters is **evidence citation vs content
pointer**, not durable-vs-ephemeral.

## File naming

Flat directory, timestamped filenames for uniqueness:

```
temp/<type>-<YYYY-MM-DDTHH-MM-SS>.md
temp/<type>-<YYYY-MM-DDTHH-MM-SS>.json
```

Examples: `temp/design-notes-2026-06-02T14-30-00.md`,
`temp/diag-<subsystem>-2026-06-02T14-30-00.md`,
`temp/audit-<topic>-2026-06-02.md`.

Cadence-ritual briefings (`fresh-eyes-*.md`, `fresh-eyes-program-*.md`,
`fresh-eyes-tree-*.md`, `felt-sense-*.md`) are the EXCEPTION: they self-encode
their durable value at creation (their own Phase 5.6 / lane sweeps write to
tree/RB/guardrails/Self), so they are archival-by-design and land straight in
`temp/drained/` — they never enter the drain queue as already-encoded slush
(g-115-1838). Do not treat a `temp/drained/fresh-eyes-*.md` as an undrained
working doc.

(NOT temp/: completion reports are the single `COMPLETION-REPORT.md` pointer at
the agent root — git history is their archive; phase-cost telemetry and the
completion delta-baseline (`last-outcome-snapshot.yaml`) are operational state
under `session/`. temp/ holds only working docs that DRAIN to the knowledge tree.)

Flat directory by convention. Its sanctioned folders are `drained/` (below)
and receipted archive folders (§ D2); a script belongs in a scripts folder,
and goal-specific nesting is discouraged. Anything else that lands here — a
folder, a script, a log — is reviewed like every other item (§ The decision
log), never deleted unseen.

## drained/ subdirectory

```
temp/drained/
```

When the review (`/drain-temp`) encodes or promotes an item — its value now in
the knowledge tree, reasoning bank, guardrails or experience archive, or its
code in a scripts folder — the temp copy moves to `temp/drained/` with its
original name (no-clobber: `mv -n`, guard-1032@ayoai-mind). drained/ is a 30-day audit
copy; the decision log is the permanent record of what went where and why.

**A note a script already saved skips the review.** `iteration-close.sh
--summary-file` (after a verify that returned) and `goal-field-append.sh
--value-file` call `temp-saved-note.py record`: when the file is a top-level
item of the bound agent's `temp/` and the goal record reads back with its text,
it records an `encode` decision (where = the goal id). The file stays put, so a
re-run of the close still finds it; `/drain-temp` Phase 1 runs
`temp-saved-note.sh move-decided`, which moves each such file into `drained/`
once it is out of flight and unchanged since the decision.
`temp/drained/` contents older than 30 days carry zero retrieval value (their
knowledge is in its store). As of g-115-2948 this GC is **automated** —
`temp-drain-purge.sh` **Lane 2** (`gc_drained_archive`) prunes `drained/` files
older than `--drained-age-days` (default 30) on every run, via the same guarded
`find -maxdepth 1 -type f -mtime +N -delete` pattern (the `drained/` dir itself
is always preserved), and logs each deletion with `lane: drained-gc`. No
separate maintenance goal is needed.

**A citation protects an artifact in `drained/` too (g-306-102).** Lane 2
exempts any file whose basename is cited by a durable record, the same
exemption Lane 1 gained in g-306-111 and keyed the same way. Before this,
citation-protection was a property of WHICH DIRECTORY a file sat in rather
than of the artifact: draining a cited doc into `drained/` stripped its
protection and made it age-deletable with no reference check at all. Two
consequences worth knowing:

- When the cited set cannot be determined, Lane 2 is **skipped entirely**
  (deletes nothing, warns on stderr) — and since 2026-10-05 so are Lanes 1
  and 3, which once degraded to an older allow-list instead. A zero
  `drained_gc_would_purge` (or `would_purge`, `stray_would_purge`) under
  `citation_lookup=="failed"` is a **not-run, not a clean run**.
- Lane 2 emits per-file basenames as `drained_gc_files`, so the exemption is
  verifiable from outside — `durability-property-check.py cited-temp-not-purged`
  covers all three lanes. Lane 3 publishes its folder names as `stray_dirs`
  (2026-10-05) and joins on the same basename key, so it catches a folder
  cited by its own path; a folder cited only through a file inside it is
  refused upstream, when the review tries to decide it `discard`.

**Lane 3** (`cleanup_stray_dirs`) deletes a folder directly under `temp/` only
when the review decided it `discard`, and only when nothing under it, at any
depth, was touched within the `--age-min` guard (default 120 min) — via a
per-dir-bounded guarded `find "$dir" -delete`. It never deletes `drained/`, a
receipted folder, or a git repo holding unpushed commits or dirty tracked
files (g-115-3648), and it fails closed when git cannot answer. Until
2026-10-05 it removed EVERY folder untouched for 120 minutes, reviewed or not.

## The decision log — nothing is deleted until a review has seen it

User directive (2026-10-05), four principles:

1. **Nothing is deleted until a review has seen it** — scripts, logs and
   folders too, not only odd file types.
2. **The review has real destinations**: a script goes to `world/scripts/` or
   `core/scripts/`, knowledge to the tree, lessons to the lesson stores, data
   worth keeping to a receipted archive, and junk is deleted.
3. **Every decision is recorded**, so anyone can see what was deleted and why.
4. **Obvious junk is handled in bulk** — empty files and logs from finished
   runs are decided by name in one pass, but still recorded one row each.

**The log.** `temp/.temp-decisions.jsonl`, append-only, written only by
`core/scripts/temp_decisions.py` (run it as `temp-decisions.sh`) under a local
lock. A decision row is `{ts, item, kind, bytes, files?, fp, decision, why,
where?, by, host}`; the purge appends a deletion row after each delete,
`{ts, item, kind, event: "deleted", lane, why, fp?, bytes?, by, host}`.
On a machine that does not run the agent's main session, lane R appends a move
row instead, `{ts, item, kind, event: "moved", lane: "temp-archive", where, why,
fp, bytes, files?, by, host}`; it ends the item's decision just as a deletion
does (§ Unreviewed items).
`temp-decisions.sh show` reads it back (`--deleted`, `--item`, `--since`); a move
shows as MOVED, and `--deleted` lists deletions only.
It is **machine-local by design**: it describes this box's `temp/`, and each
box's purge deletes only its own files, so it is excluded from the own-cloud
sweep (`owncloud_sync._EXCLUDE_NAMES`) and written with plain local I/O. The
cross-box record of a review is its journal entry.

| Decision | Means | `where` |
|---|---|---|
| `discard` | junk, already encoded, superseded or a duplicate — the purge deletes it | — |
| `encode` | its value now lives in a store (tree, reasoning bank, guardrail, experience, a locator file, an applied goal); the temp copy moves to `drained/` | required |
| `promote` | the script now lives in `world/scripts/` or `core/scripts/`; the temp copy moves to `drained/` | required |
| `archive` | data worth keeping that no record can absorb; it moves into a receipted folder `temp/<slug>/` (§ D2 below) | required |
| `keep` | still in use by open work; comes back for review after 30 days | — |

Every decision carries a `why` naming its evidence.

**Which decision is in force**: the latest decision row after the item's last
deletion row — and only while the item still matches what was reviewed. The
fingerprint is the `sha256` of a file's content; for a folder, a hash over
every file's (relative path, size, mtime_ns), a stat walk that stays cheap on
large folders. An item edited after its review is pending again, and an
`encode` / `promote` / `archive` whose move never happened stays pending as
`decided-not-executed`.

**In flight**: an item touched within 120 minutes — for a folder, its newest
entry at any depth — is not reviewed, not counted as pressure and never
purged. One rule, applied identically in all three places.

**What `decide` refuses** (a batch is all-or-nothing): a dotfile, `drained/`, a
name with a path separator or control character, a name that is not exactly an
entry's on-disk spelling (a filesystem that ignores case or trailing dots and
spaces opens `HELLO.md` or `trail.` as `hello.md` or `trail`, but a row applies
only under the spelling the listing returns, so the refusal names that
spelling), a git-tracked file, a missing
`why` (or `where` where required), and — for `discard` — a receipted folder, a
folder whose git repo has unpushed or dirty work (or cannot be read), a cited
item, or anything at all while the cited set cannot be read. A discard the
purge would LATER refuse (the item became cited, a folder gained git work)
returns to review as `discard-blocked: <why>`, so no decision sits forever as
"awaiting purge".

**Bulk junk** (`temp-decisions.sh bulk-junk`): aged 0-byte files and aged
`.log` / `.out` / `.err` / `.raw` files, one row each, `by: bulk-junk`. Never a
folder, a dotfile, a cited or git-tracked file, or an item that already has a
decision in force. `.txt` and `.bak` are deliberately not on the list — each is
as often a note or a safety copy as a dump, so they are reviewed one by one.
A suffix missing from the list only means the item is reviewed individually,
which is the safe direction.

**What the purge deletes** (`temp-drain-purge.sh`, the only deletion path):

- **Lane 1** — each file `temp_decisions.py deletable` lists (a `discard` in
  force whose fingerprint still matches, not cited, not tracked), via
  `find <that path> -maxdepth 0 -type f ! -name '.*' ! -name <cited>… -mmin
  +120 -delete`, so its guards are re-read inside the delete itself.
- **Lane 2** — `drained/` files older than 30 days, except cited or tracked
  ones (§ drained/ above).
- **Lane 3** — each folder `deletable` lists, when nothing under it was
  touched within 120 minutes; never a receipted folder or a repo with
  unpushed or dirty work.
- **Lane 0** — reports unmanaged dotfiles and deletes nothing. The managed
  ones: `.gitkeep`, `.archive-marker`, `.temp-decisions.jsonl`,
  `.temp-decisions.lock`.

Every deletion is appended to the log (`deletions_logged`, `deletion_log`) and
propagated to the shared store (above). The purge fails CLOSED: if the decision
log or the cited set cannot be read, Lanes 1 and 3 delete nothing
(`decisions_lookup` / `citation_lookup` = `"failed"`), and an unreadable cited
set skips Lane 2 too. **Dotfiles are never decided and never deleted**: the
git-tracked 0-byte `.gitkeep` keeps `temp/` alive on a fresh clone, and deleting
it would have iteration-commit commit the deletion (g-115-2947).

**History.** Until 2026-10-05 the purge decided by itself. First an allow-list
(`.log`, `.txt`, `.py`, `.sh`, `.err`, `.raw`, `.out`, `.bak` and 0-byte files,
at 120 minutes); then, from g-306-111 (2026-07-31), an inversion that purged
every file except content-bearing `.md`/`.json` and cited names; then, from
2026-08-21, a `.drain-watermark` gate over the "third class" of other suffixes.
Scripts sat in the purged set the whole time and nothing recorded what went: by
2026-07-29, 20 cited `.py` files had been deleted under the tree nodes citing
them (tree node `temp-store-reference-integrity`). The watermark's own failure —
a license by TIME that condemned files no pass had looked at, measured
`would_purge` 0 -> 31 on recovery layers — is recorded in
`core/config/rationale/third-class-watermark-gate.md` (guard-4864@ayoai-mind). The lesson
the decision log is built on: a deletion license must NAME the items it
covers. The purge removes a leftover `.drain-watermark` once and logs it as a
`migration` deletion. The invariant the watermark was reaching for still holds,
now by construction: no item with possible value is deleted by a machine that
cannot read it — deletion is downstream of review, never a substitute for it.

**Raw command-output dumps** (redirecting `goal-selector.sh`, `retrieve.sh`, a
`/tree` summary, or any script's stdout to a file for inspection) are IO buffers
with next to no reuse value (g-378-18076) — per the one-temp-home table above they belong in
`temp/scratch/<SID>/`, not at the top of `temp/`. When convenience lands one there,
name it with a `.raw` or `.out` extension (`selector.raw`, NOT `selector.json`)
so the review's bulk-junk pass **decides it by name**, rather than a reviewer
having to open a bare `.json` as a possible working doc. The extension is the
stable bulk-junk marker; a bare-named `.json` dump is reviewed one by one.
(g-115-2947)

**A SYNCED redirect target is unsafe for a LONG or LARGE writer, which is why
scratch is machine-local.** The sync layer can REPLACE a synced file at a new inode
while the writer still holds an fd on the old one, so the writer trickles into an
orphaned inode and the caller sees **rc=0 with zero or partial bytes and no error
text anywhere** — indistinguishable from a genuinely empty result (guard-5206@ayoai-mind).
Duration is the discriminator, not size alone — a fast large write usually
survives. Worked example: `goal-selector.sh` is a ~23-second writer emitting
2.9–4.8 MB, and the committed A/B (g-115-6409) is the same command with the
redirect target as the ONLY variable — synced tree path → 0 bytes at rc=0, an
unsynced path → 129,157 bytes at rc=0. `temp/scratch/<SID>/` is never synced, so
every dump, however long its writer runs, goes there. (Before 2026-11-09 the safe
choice hung on one character: `session/scratch/` sat inside the sync walk while
`sessions/<SID>/scratch/` was walk-pruned, g-115-8914.)

Two things not to conclude from a quiet run. Non-reproduction is NOT refutation: the
mechanism needs a sync event to land inside the write window, so a clean A/B is one
signal about one box at one moment (measured both ways on one box, g-115-8914). And the
NUL-byte check is ONE-DIRECTIONAL — any NULs mean corruption, but zero NULs is not
evidence against it, since the common variant has a clean prefix, zero NULs and rc=0.

**The same rule applies to one-shot command INPUT, and that direction is the one
that actually accumulates.** Everything above says "output" — dumps, stdout,
"for inspection" — so a JSON body written to be piped INTO a script
(`cat goal.json | aspirations-add-goal.sh`) reads as a legitimate `.json` working
doc, and the rule above then converts it into permanent residue. An input payload
is an IO buffer with next to no reuse value (g-378-18076) on exactly the same grounds as an output dump:
once the command has run, the store holds the effect and the buffer holds nothing.
Write it to `temp/scratch/<SID>/`, or name it `.raw` (bulk junk decides it once aged).

Measured 2026-08-16 (echo, g-001-84): 153 of 209 root files in one temp/
were one-shot command IO — 84 outputs, correctly `.raw`-named and purgeable, and
69 inputs named `.json`, which had accumulated over 18 days. The input half is
STRUCTURALLY STUCK, and that is why this is a convention change and not a naming
preference: wrong extension to purge (Phase 1.5 skips `.json`), and Phase 2 cannot
discard them either, because `drain-encode-probe.py` reads a goal payload whose
goal was never filed as `absent` — 69 of 69 — and `absent` BLOCKS discard by
design. Verified across four surfaces (both live queues, both archives) that the
goals genuinely do not exist, and the cause is deliberate refusal, not loss:
echo's `goal-duplication-gate` blocked 719 filings in the same window. So the
payloads are refused-draft residue that the drain lane must never encode and
cannot archive — a file class with no exit. Correct naming at write time is the
only place this is cheap to fix. (g-001-84) Since 2026-10-05 the class has an
exit, though not a cheap one: `absent` no longer blocks a discard outright, so
the review records `discard` with the store-wide evidence that the goal was
refused rather than lost.

Pure ephemera lands in temp/ legitimately — one-shot tool dumps
(`leak-check.txt`) and the like. LONG-RUNNING output does not: guard-6416@ayoai-mind
moved the suite-log guidance off the synced tree, because the sync layer
replaces a file under a live fd. These files have nothing to encode, so the review
decides them `discard` (bulk junk does most by name) rather than moving them to
`drained/`: all of `temp/` (including
`drained/`) is gitignored (g-115-1765), so archiving untracked ephemera into
`drained/` would only relocate slush between two ignored paths. Deletion loses
no history — there is none to lose (nothing under `temp/` is git-tracked). The
gitignore is now a portable committed `.gitignore` rule; it previously lived
ONLY in a machine-local `.git/info/exclude`, which did not travel to fresh
boxes — so temp/ committed there every iteration until g-115-1765 moved the
ignore into the shared `.gitignore`.

The aspirations-precheck temp-pressure signal (`core/scripts/precheck-eval.py`
`cmd_temp_pressure`) counts the review's own population through
`temp_decisions.pressure_counts`: items that need a decision — never `drained/`,
dotfiles, git-tracked files, receipted folders, kept items, discards awaiting
the purge, or in-flight items, all of which its summary reports separately.
`pressure_count` drives the warn / drain thresholds, so the trigger falls when
the review runs; a count that includes what no review can clear re-files the
review forever (guard-5329@ayoai-mind). History: before g-115-1727 the metric saw only
`.md`/`.json`; from then until 2026-10-05 it added ephemera suffixes with no age
guard, counting files the purge would delete unreviewed.

**Sidecar pairs are a separate count, not pressure.** A sidecar pair is a
staged finding plus its sidecar marker, where the marker is named
`<finding-stem>.SEND-WITH.md`, `<finding-stem>.SEND-WITH`,
`<finding-stem>.DROPPED.md`, or `<finding-stem>.DROPPED` (a finding
`a.b.md` pairs with `a.b.SEND-WITH.md` / `a.b.DROPPED.md`; a marker
`a.b.SEND-WITH.md` pairs with the finding `a.b.md`). The pair is
drainable by being sent, so `temp_decisions.pressure_counts` counts it in
`send_queue_count` (one per pair) and excludes it from `pending` /
`pressure_count`, the same treatment as `unclassified_count` and
`dotfile_doc_count`: it is reported separately and never drives the
warn / drain thresholds.

The 120-minute in-flight guard protects an actively-written file — a running
suite's log, a script still being edited — in all three places: it is not
reviewed, not counted and not purged until it has been quiet for 120 minutes.

### The purge MUST go through the guarded helper — never a hand-rolled `rm`

Every deletion in `temp/` MUST go through `core/scripts/temp-drain-purge.sh` — the
canonical GUARDED purge path. Do NOT hand-roll an `rm` (or reconstruct the find/rm
inline) on a temp-dir variable. The helper asserts the temp dir is set + non-empty,
absolute, strictly under `PROJECT_ROOT`, and `basename=='temp'` BEFORE any
deletion, then deletes each reviewed discard via a bounded `find <path>
-maxdepth 0 … -delete` — never a per-file `rm` on an interpolated path.

WHY (g-115-1876): a hand-rolled `rm -f "$TEMP_DIR/$f"` where `$TEMP_DIR` resolves
empty becomes an `rm` on a root-relative path, which Claude Code flags as a
dangerous-rm and PROMPTS for confirmation EVEN under
`--dangerously-skip-permissions` (the fleet launch mode). An autonomous agent
cannot answer its own dialog, so the loop looks alive (`agent-state=RUNNING`)
while hanging at zero progress until a human intervenes — an agent hung 46+ min
this way (observed 2026-07-09). The guarded helper eliminates the whole
hand-rolled-rm class: there is exactly one purge path, and it fails loud
(non-zero exit, deletes nothing) rather than ever issuing a dangerous rm.
Regression-guarded by `core/scripts/tests/test_temp_drain_purge.sh` (the guard
cases, a dry-run smoke, and lane tests asserting that only reviewed discards go
while undecided, in-flight, cited and changed-since-review items stay, run
against the SSOT `_purge_find_predicate` function) and
`core/scripts/tests/test_temp_decisions.py` (the decision log itself).

**General rule (applies beyond temp):** any framework guidance that has an agent
construct an `rm` on a variable path MUST guard the variable (set + non-empty +
expected-shape) first, or route through a helper that does. An unguarded `rm` on
a possibly-empty variable is an agent-hang hazard, not just a data-loss hazard —
the dialog it triggers cannot be answered by an autonomous agent.

## The third class: promotion threshold + durable home (D2 decision)

> **Read this section as history plus two live definitions.** It was decided
> on 2026-07-31, when the purge still chose what to delete by suffix; that
> lifecycle half is superseded by § The decision log, and its present-tense
> descriptions of lanes are the mechanism of that time. What still governs is
> (a) the load-bearing threshold and (b) the receipted-folder home — together,
> the review's `archive` decision.

Both lanes above were **allow-lists**. Drain matches `.md`/`.json`; purge matches
eight named extensions plus 0-byte. Everything else is the COMPLEMENT of two
enumerated sets, so the third class is unbounded *by construction* — not by
oversight. An extension list can never close it, because its members are
invented per-goal: measured 2026-07-31, 70 third-class files carried
**21 distinct suffixes**, 8 of them one-offs a single goal made up (`.premutation`,
`.pre2`, `.mutated`, `.mine`, `.bak-preiam-cutover`, `.12`, `.test`, `.patch`).
Enumerating those would have been a fresh list, stale on the next goal.

### (a) The load-bearing threshold

An artifact is **load-bearing** iff BOTH hold:

1. **Cited** — at least one durable record (tree node, RB entry, guardrail,
   experience, convention, goal) references it by path. `core/scripts/temp-citation-ratchet.py`
   already computes these `(record, path)` pairs; no new counter is needed.
2. **Un-inlinable** — its content cannot be folded into the citing record.

Threshold is **≥1 citation, not ≥2.** This is forced by measurement, not chosen
for leniency: `artifact-reference-integrity.md` (D3) measured inbound-reference
counts for *moving* artifacts at **median 1, max 4**, with 283 of 305 carrying
exactly one. So a threshold at 2 retains 22 of 305 (7%) and a threshold at 3
retains 4 (1.3%) — either discards the overwhelming majority of genuinely-cited
artifacts to buy a distinction the data does not support. Above 1 there is
almost no distribution left to threshold on, which is why the citation test is
a **boolean** (cited at all?) rather than a tunable count.

**Age is explicitly rejected as the gate** (guard-2071@ayoai-mind: an age-gated evictor
cannot bound a rate-driven store). Measured accrual here is **6.1 files/day**
(43 of the 70 arrived within 7 days; 0 exceeded 30 days). Any age-only gate with
window *W* leaves ~`6.1 × W` files resident — **~184 at a 30-day window**. The
bound must come from the PREDICATE (what is eligible to persist), never from the
window. The current apparent boundedness — 0 files older than 30d despite no
matching purge lane — comes from **ad-hoc manual gardening by whichever agent
notices**, which is not a mechanism and must not be cited as one.

Everything textual folds. Per D3, FOLDING — dissolve the pointer, inline the
detail — is the sanctioned remedy, and `.jsonl`/`.yaml`/`.xml`/`.tsv` (50 of the
70 measured) all fold into a citing node. Folding is the DEFAULT; promotion is
the exception.

### (b) The durable home — and why it is not a new directory

**No new store, and no new top-level entry.** D3 already decided the neighbouring
question with "no new node type, no new store, no schema change," and the L1
path-resolution hook refuses a new top-level entry under any governed root
regardless (`.claude/rules/path-resolution.md`) — so inventing `world/artifacts/`
is not available even if it were desirable.

The home is a **receipted directory**: `agents/<agent>/temp/<slug>/` containing
the artifact plus a top-level `RECEIPT.*`. This is not a new mechanism — Lane 3
(`cleanup_stray_dirs`) **already** preserves exactly this shape, skipping any
stray dir carrying a top-level `RECEIPT.*` or `.archive-marker`
(g-115-2962/guard-1377@ayoai-mind).
Promotion is therefore "wrap the file in a receipted dir," not "build a home."

The receipt's EXTENSION and CASE do not matter, and that was not always true:
until g-115-3397 (2026-08-08) both this paragraph and the Lane-3 reader named
`RECEIPT.md` exactly — a filename **no** producer in the tree writes
(`_seed_engine.py` → `RECEIPT.json`; `history_vacuum_archive.py` → lowercase
`receipt.json`), so the preservation this section promises was unreachable by
every archive the framework creates. `_has_archive_receipt` is now the SSOT
predicate and matches `RECEIPT` / `RECEIPT.*` case-insensitively at top level
only. Write whichever extension suits the payload; do NOT rely on a nested
receipt or a `*receipt*`-ish filename — neither is preserved, deliberately.

The `RECEIPT.*` is what keeps this from repeating the `reports/` freeze. That
directory was frozen (see § Migration) because it became *a second, disconnected
retrieval surface* — invisible to `/prime` and `retrieve.sh`, so its contents
were lost knowledge regardless of which folder held them. The failure was never
the location; it was that **nothing pointed in**. A receipted dir is sanctioned
ONLY while criterion (1) holds: a durable record cites it, so it is reachable
THROUGH the retrieval surface rather than being a parallel one. An uncited
receipted dir is the reports/ defect wearing a marker, and the receipt must name
its citing record.

### What this measures out to, and the residual defect

On 2026-07-31, of 70 third-class files exactly **one** was genuinely
un-inlinable (`g-335-258-archive.tar.gz`; the only other binary was `ruff` inside
a stray vendored virtualenv, a Lane 3 stray-dir case, not a file case). That one
file is **cited by nothing** — grep across the agent tree, `core/config`,
`.claude`, `world/`, and `meta/` returned zero references. So the population
actually needing a durable home here is **zero**, and the correct action is to
build nothing.

Do not read that as universal. The class composition is **deployment-dependent**,
and that is measured, not speculative. A downstream deployment censused its own
temp/ root on 2026-07-30 (`g-029-87`, recorded in `core/scripts/precheck-eval.py`)
and found 26 files where the pressure metric reported 7 — a 3.7x undercount whose
missing 19 were **6 `.pdf`, 4 `.yaml`, 4 `.docx`, 2 `.jsonl`, 1 `.ps1`, and 1
extensionless**. That deployment's un-inlinable set is genuinely non-empty
(`.pdf`/`.docx` fold into nothing), where this box's is a single uncited tarball.
Same class, opposite population — which is exactly why the rule is written on
FOLDABILITY rather than on any one box's extension census.

That goal reached the same verdict from the metrics side and is worth quoting,
because it is independent confirmation rather than an echo: unclassified files are
"not drain-drainable and not purgeable, so counting them toward the drain threshold
would fire drain goals that cannot drain them. **Visibility is the fix; changing
threshold semantics is not.**" `unclassified_count` was that visibility until 2026-10-05 (2811057a30), when `temp_decisions.pressure_counts` (`pending`, `by_class`; any suffix) replaced the suffix classes it counted. This
decision supplies the half it deliberately left open — what to DO with the files
once seen.

Note the asymmetry that makes the one measured artifact interesting: it is an
archive-before-delete archive — precisely what guard-1377@ayoai-mind's preservation exists
to protect — and the preservation could not see it, because `cleanup_stray_dirs`
matches `-type d` only. A durable artifact is protected if it is a DIRECTORY and
unmanaged if it is a FILE.

**The residual defect was retention, not addressing.** D3 reached that same
sentence from the reference-integrity side; this decision reached it independently
from the lifecycle side. That work — inverting Lane 1's predicate so the
complement is purgeable-by-default with the load-bearing set exempted — **landed
in g-306-111** (`_purge_find_predicate`, plus the class table above).

Three things measured during that change are worth carrying forward, because
none was predicted by the decision above:

1. **Cited paths are not all literal.** 4 of 64 live cited paths are WILDCARDS
   (`…/temp/g-335-531-*`, `…/temp/mergeback-*.json`) — durable records cite a
   FAMILY, not a file. The exemption honors them: escaping to a literal would
   match nothing and delete the very family the citation names. The one form
   that is refused is a pattern matching ANY filename (`*`), which a single
   citation could otherwise use to exempt everything and silently revert the
   inversion. That case warns on stderr and is dropped.
2. **The lane fails CLOSED, not open.** When the cited set cannot be determined
   (unmounted world, missing script, a knowledge-tree file it could not read),
   `temp-citation-ratchet.py --cited-paths` exits 2 rather than printing an
   empty or partial list, and Lane 1 degrades to the
   pre-inversion allow-list — never to purge-everything. "Unknown" and "nothing
   is cited" must not render identically when the consumer DELETES on the
   answer. The run reports which happened via `citation_lookup` in its JSON.
3. **Measured blast radius on the first box (2026-07-31):** 252 →
   264 would-purge, i.e. **13 files newly exposed** (9 `.jsonl`, 1 `.mjs`,
   1 `.yaml`, 1 `.tsv` — all raw IO dumps), and **1 file newly PROTECTED**
   (`g-335-531-residue-classify.py`, saved by a cited-family wildcard that the
   old allow-list would have deleted as a `.py`). The inversion is therefore
   not purely more-aggressive: it also stops orphaning cited evidence.

## Searching temp/

"Search through temp and find that thing" needs no dedicated tool: temp/ is a
flat directory of text files on the local disk, so the agent's own `Grep` /
`Glob` over `agents/<agent>/temp/` IS the search surface. On a multi-machine
setup the continuity pull (above) materializes the agent's temp/ locally, so the
same local `Grep` works on any machine.

There is deliberately NO `temp-search` daemon endpoint: a second search path
would violate single-source-of-truth (two ways to find the same file) for zero
gain over `Grep`, and cross-agent temp peeking is an anti-pattern — agents
coordinate through `world/board/`, not by reading each other's temp/ (see
`core/config/conventions/coordination.md`). Each agent searches its OWN temp/.

## The agent-dir write-surface allowlist

The canonical map of where an agent may write under its own dir, enforced
at write time by the Phase-4 hard gate
(`core/scripts/path-resolution-hook.py`, PreToolUse[Write|Edit|MultiEdit]).

| What you are writing | Write to |
|---|---|
| Reusable domain knowledge, lessons, patterns | Knowledge tree (`world/knowledge/tree/`) — the only retrieval surface |
| Experience traces (narratives of what happened) | `experience/` |
| Daily journal entries | `journal/` |
| Session state (signals, working memory, handoff) | `session/` (registered in `session-manifest.yaml`) |
| Per-session IO buffers / probe dumps / long-running logs | `temp/scratch/<SID>/` — machine-local, reclaimed by lane S; the retired `session/scratch/` and `sessions/<SID>/scratch/` are refused (§ the one temp home) |
| Per-session binding metadata | `sessions/<SID>/` |
| Operational telemetry / diagnostic time-series (phase-costs) and delta baselines (`last-outcome-snapshot.yaml`) | `session/` — machine-local, never knowledge, regenerable |
| Completion-report dashboard (latest pointer) | `COMPLETION-REPORT.md` at the agent root (git history is its archive) |
| **Analyses, briefings, audits, design docs, snapshots** (working docs that DRAIN to the tree) | **`temp/`** — the home for the working docs that used to scatter into `reports/` |
| Agent identity, config, aspiration queue | The registered top-level agent files only (`self.md`, `*.jsonl`, `*.yaml`, …) |
| A script or tool you will run again | Not the agent dir: `world/scripts/` (domain) or `core/scripts/` (framework, git-tracked); what it knows goes to the tree. A shell `mkdir` here is not exempt, because this gate sees only Write/Edit (guard-7598@ayoai-mind) |

**Permitted top-level directories** under `agents/<agent>/`:
`session`, `sessions`, `journal`, `experience`, `.history`, `temp`.

Anything else — `reports/`, a newly-invented directory, or a stray
top-level file not on the registered list — is denied by the Phase-4 gate
with a redirect here. The gate is an ALLOWLIST: it permits the canonical
locations and denies everything else, rather than blacklisting specific
names. This is deliberate — it teaches that there is a place for each kind
of output, and inventing a new location is the error to avoid.

## Gate behavior (Phase 4)

The allowlist gate lives in `core/scripts/path-resolution-hook.py`
(PreToolUse[Write|Edit|MultiEdit]). For a write under the bound agent dir:

1. The first path segment under `agents/<agent>/` is extracted.
2. If it is one of the permitted directories — ALLOW.
3. If the target is one of the registered top-level agent files — ALLOW.
4. Otherwise — DENY with an educational message listing the routing table
   and redirecting to `temp/`.

`reports` is not named in the deny logic; it is denied because it is not on
the allowlist — the same mechanism that denies any future invented
directory.

## Script-owned session files (the Write/Edit fence, g-306-376)

The allowlist above admits the whole `session` dir, and the sessions/<sid>
branch admits anything under a bound SID dir (then the scratch home). So both
surfaces admitted a HAND-AUTHORED write of a file a script owns — right name,
wrong shape, and every later reader trusts it.

Measured 2026-08-30 (coach): after `session-state-set` correctly refused
RUNNING for a missing liveness carrier, the reducer used the **Write tool** to
create `agents/coach/session/body-heartbeat-<sid>.json` by hand, with
`session_id`/`timestamp`/`phase` keys and a 2025 timestamp. Bash was already
fenced (`bash-store-write-guard` refuses cp/mv/redirect into governed stores);
the Write/Edit lane was not.

**Decision (2026-08-30): deny at the L1 hook, not the honor system.** The blast
radius is zero BY CONSTRUCTION rather than by measurement — the hook is
`PreToolUse[Write|Edit|MultiEdit]` only, and every sanctioned writer below is a
bash/python script that never passes through a tool hook. No second allowlist
was added; the fence is a deny-list of basenames layered under the existing
allowlist, because these are specific known artifacts rather than a location
class.

This table is the SSOT for that deny-list. `core/scripts/path-resolution-hook.py`
carries the same names in `_SCRIPT_OWNED_SESSION_FILES` /
`_SCRIPT_OWNED_SESSION_PREFIXES`, and
`core/scripts/tests/test_path_resolution_hook_script_owned_session.py` fails if
a name here and a name there disagree. That test exists because the list is a
PRODUCER/CONSUMER sync point (guard-3408@ayoai-mind): a producer that renames one of these
files escapes the fence silently, and nothing else would notice.

| File (direct child of `session/` or `sessions/<sid>/`) | Only sanctioned writer |
|---|---|
| `body-heartbeat-<sid>.json` (prefix `body-heartbeat-`) | `heartbeat-tick.sh` / the Body liveness carrier writer |
| `binding.yaml` | `session-binding-write.sh` (via `/start`) |
| `session-summary.yaml` | aspirations-graceful-stop D6.5 |
| `running-session-id` | `/start` (`session-save-id.sh`) |
| `latest-session-id` | `/start` (`session-save-id.sh`) |
| `runner-token` | `/start` (IDLE Step 3 / UNINITIALIZED C8) |
| `agent-state` | `session-state-set.sh` — `/start` and `/stop` only |
| `agent-mode` | `session-mode-set.sh` — `/start` and `/stop` only |
| `persona-active` | `session-persona-set.sh` |
| `stop-loop` | `session-signal-set.sh` — `/stop` only |
| `stop-requested` | `session-signal-set.sh` — `/stop`, `productivity-stop-gate.sh`, `reducer-self-fence.sh` |
| `claim-renewal-last` | the claim-renewal path in `aspirations-claim.sh` |
| `execute-in-flight` | aspirations-execute |

Scope is deliberately narrow in two directions, and both are pinned by tests:

- **DIRECT CHILDREN ONLY.** `sessions/<sid>/notes/agent-state` is not the
  artifact and still lands. Widening to any-depth would swallow ordinary nested
  files. (Session scratch, since 2026-11-09 in `temp/scratch/<SID>/`, is outside
  this fence entirely.)
- **ONLY THE ENUMERATED SET.** `handoff.yaml`, the working-memory store, and the
  rest of `session/` are untouched. This is not a claim that they are safe to
  hand-write — it is scope discipline. Add a row (and the hook constant) if one
  of them is ever hand-authored in anger; do not pre-emptively broaden.

The three files beyond this goal's original enumeration — `persona-active`,
`stop-loop`, `stop-requested` — are here because
`.claude/rules/user-interaction.md` already forbids Claude to write them by any
means. Leaving out the ones the framework forbids most strongly would have
fenced the mild half of the class and left the dangerous half open.

**A script refusing to write one of these is a real precondition failure.** The
deny text says so and names the owning script, because the failure mode this
whole fence exists to stop is an agent reading a refusal as an obstacle and
producing the artifact by hand. Fix the precondition, never the artifact.

### A note on the sibling Bash guard's opposite failure

Writing this section tripped `bash-store-write-guard`, which refused an inline
Python heredoc because the PROSE contained a store filename — no store write was
attempted. That is the exact mirror of the defect above: the Bash lane matches
on a filename appearing anywhere in the command TEXT (over-matches), while the
Write lane matched on location only (under-matched). Both lanes now guard the
same class from opposite directions, and each still errs its own way. Recorded
here so the next reader of either guard sees both halves at once.

## Migration (reports/ → temp/ → removed)

`agents/<agent>/reports/` no longer exists. It was the legacy slush pile for
working docs (analyses, fresh-eyes reviews, phase plans); the file-model
normalization replaced it with `temp/` (a staging area that DRAINS to the
knowledge tree) plus this allowlist gate. reports/ was briefly retained as a
FROZEN git-tracked archive — then **removed entirely** (user-directed,
2026-06-02): all 665 legacy files across the 6 agents were `git rm`'d and the
directories deleted. **Git history is the archive** — every removed file stays
recoverable via `git log` / `git show`, so nothing is lost.

Writers were repointed in the earlier Phase 3 BEFORE the gate activated —
briefings (`fresh-eyes-*`, `felt-sense-*`) write to `temp/`; phase-cost
telemetry and the completion delta-baseline write to `session/`; the
timestamped completion-report archive was dropped (the `COMPLETION-REPORT.md`
pointer's git history is its archive). So no live writer targets reports/.

**Why removed, not kept frozen (2026-06-02 override).** The earlier Phase-6
frozen-archive compromise had already established that the legacy corpus was
overwhelmingly already-captured or stale — goal-closure artifacts whose learning
was encoded into the tree at closure, or superseded proposals. The ~26 tree-node
citations that previously resolved to on-disk reports files have been folded: the
dangling pointers were removed and any essential detail inlined into the node,
with the source marked git-archived. With the corpus encoded-or-stale and the
citations folded, the on-disk archive no longer earned its keep; removing it
eliminates a second, disconnected retrieval surface entirely. git history
preserves the bytes — `git show <rev>:agents/<agent>/reports/<file>` recovers any
one of them.

The Phase-4 allowlist gate still DENIES `reports/` (it is not on the permitted
list), which prevents the directory from being silently recreated. There is no
agent-side override — a genuinely needed write goes to `temp/` (working docs) or
`session/` (operational state). A bulk historical recovery, if ever needed, uses
`git checkout`/`git show` of the removed paths.

## Cross-references

- `core/config/conventions/learning-routing.md` — the full "where does this
  learning go?" decision tree across all stores
- `core/config/session-manifest.yaml` — `session/` file tiers (`temp/` is
  outside `session/` and is not manifest-governed)
- `core/config/conventions/session-state.md` — two-tier session layout
- `.claude/rules/path-resolution.md` — L1 path governance and cruft prevention
