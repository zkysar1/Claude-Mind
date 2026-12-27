# Pull-Promotion Protocol (staging → downstream Minds)

How a downstream Mind ADOPTS a framework release from Claude-Mind staging.
The mirror image of `promotion-runbook.md`, which is the PUSH side.

`promotion-cycle.md` owns the chain (dev → staging → prod) and is the single
source for it. Dev→staging stays a PUSH (the dev operator plants).
Staging→downstream is a **PULL**: the adopting Mind decides *when*, inside its
own idle window, and no upstream actor touches its disk.

## Why a separate file (decision recorded per the goal's mandate)

Folded into `promotion-runbook.md` this would be one document two different
roles read for opposite halves — the runbook's actor is the dev operator
planting outward; this file's actor is the adopting Mind pulling inward, with
different triggers, different failure modes, and a different blast radius.
A distinct name also keeps it retrievable as `load-conventions.sh
pull-promotion`, which a merged file would bury. The runbook is unchanged and
cross-references this file.

## Existing-machinery inventory (EXTEND, NOT REBUILD)

Measured 2026-08-24 on the dev Mind's `main`. Reuse-or-extend decision per
component:

| Component | What it actually does | Decision |
|---|---|---|
| `core/scripts/release.sh` | "the SOLE creator of v* git tags (M2). It NEVER pushes" — bumps the version SSOT, appends a `RELEASES.json` entry, commits, tags | **REUSE unchanged.** It is the tag scheme (C1). The pull side never cuts tags. |
| `core/scripts/_release_lib.py` | library behind `release.sh` | **REUSE unchanged.** Push-side only. |
| `core/scripts/check-releases-current.sh` | seed-preflight check #7: newest `RELEASES.json` entry == version SSOT (`mind_api/src/__init__.py __version__`) | **REUSE at the SOURCE.** Its own header records that `RELEASES.json` is NOT seeded downstream, so it cannot run at the adopter. |
| `core/scripts/check-tag-in-releases.py` | M2 pre-push gate kernel behind `core/githooks/pre-push`; takes BARE semver (hook strips the `v`); FAIL-CLOSED | **REUSE unchanged.** Push-side gate. |
| `core/scripts/promotion-preflight.sh` / `.py` | READ-ONLY cross-repo drift gate; owns the zone map and `content_divergence` | **EXTEND (C2).** Already the reconcile gate; the pull side calls it with source/target swapped. |
| `core/scripts/promotion-plan-triage.sh` | READ-ONLY classifier for a blocked `--plan` verdict; emits the evidence ledger | **REUSE unchanged**, and make it the input to the decision registry (§a). |
| `core/scripts/promote-to-upstream.sh` | the push-side plant | **NOT USED by the pull side.** Named here so a reader does not reach for it. |
| `core/scripts/aspirations-release.sh` | **NOT release machinery.** It is the daemon wrapper that releases a goal CLAIM | **EXCLUDE — name collision.** The filing description grouped it with the tag tools; "release" means two different things. Do not wire it into any promotion path. |

Verified state at time of writing: newest tag **v2.12.3**, version SSOT
**2.12.3**, newest `RELEASES.json` entry **2.12.3 (2026-08-23)** — all three
agree. Note `git tag --list` sorts LEXICALLY, so `v2.9.4` tails above `v2.12.3`;
always `--sort=v:refname`.

## C1 — Tag scheme: reuse, never invent a second

`vMAJOR.MINOR.PATCH` annotated tags, cut only by `release.sh`. The adopting
Mind treats a tag as the ONLY adoptable unit. No second scheme, no
deployment-specific suffixes.

`RELEASES.json` entries already carry
`{version, previous_version, date, breaking, cross_world, summary,
upgrade_recipe, rollback_recipe, min_source}`. **Reuse these fields** — the
pull side reads `breaking` and `min_source` to gate adoption, `upgrade_recipe`
and `rollback_recipe` for C4, `cross_world` for C7. Do not add parallel
metadata.

## C2 — Pull is a RECONCILE, not a mirror

A naive `git pull` is THE named failure mode (`promotion-cycle.md`; 2026-06-24
ZDS led staging on 18 files). Mechanism:

```bash
bash core/scripts/promotion-preflight.sh --source <staging-clone> --target <this-repo>
```

**Run the INCOMING release's preflight** (`<staging-clone>/core/scripts/`), not
this repo's installed copy. The gate is part of the payload, so a Mind that is
behind holds the OLDEST gate in the chain: measured 2026-09-25 against ZDS on
v2.12.3, the v2.12.83 gate left 30 of 50 ZDS-authored files unflagged and the
g-115-10758 gate left 0. The executor runs the gate that sits beside it, so a
Mind's OWN `framework_pull.py` runs its installed gate. Point the INCOMING
executor at this repo instead (g-115-10903; it needs a release that carries
`--project-root`, so check the executor's `--help` first):

```bash
source core/scripts/_paths.sh   # this repo's PROJECT_ROOT and WORLD_DIR
python3 <staging-clone>/core/scripts/framework_pull.py --plan \
    --source-repo <staging-clone> --project-root "$PROJECT_ROOT" --world-dir "$WORLD_DIR"
```

Then re-run it with `--adopt` in place of `--plan`. A foreign `--project-root` without
`--world-dir` is refused, because the executor's own world holds another
deployment's installed tag and decision registry. Run it from THIS Mind's
shell: C4 verify runs this repo's suite with the inherited environment, and an
inherited `MIND_WORLD` outranks a repo's own world (`_paths.sh`). Measured
2026-09-26 against a downstream clone 167 framework-path commits past its last transplant:
this plan flagged all 50 downstream-authored differing files, and the
downstream's installed gate flagged 12 of the 50.

* **exit 0** — target framework is a subset of source. Proceed.
* **exit 2** — DRIFT. For EVERY flagged file, run
  `bash core/scripts/promotion-plan-triage.sh` and record a decision in the
  registry (§a). Never adopt past an unresolved exit 2.

**Import closure (g-393-20).** The plan also asks whether the copy would break a file at import, which a
file-by-file diff cannot see: a copied `.py` that imports, at module level, a module or name the target
will not hold after the copy dies when any consumer loads it. The check is the preflight's
`--import-closure` option (`core/scripts/promotion_import_closure.py`). `framework_pull.py --plan` passes
it on every preflight call and reports it as the plan step `import-closure`: an unresolved import, a copied
`.py` that does not parse, or a preflight that returns no result puts `import-closure` in the plan's
`blockers`. A by-hand preflight run adds `--import-closure` to the command above and exits 2 on a failure.

Its `kept_paths` input is the `--kept REL` list: the paths of the registry's `keep-prod-ahead` rows (§a)
that the adopt will re-graft, which the check reads at the TARGET's version. A row for a path the preflight
did not flag is not re-grafted, so the plan runs the check again with the grafts alone. A failure names the
file, the line and the provider (`[kept by a keep-prod-ahead row]` marks a provider the target keeps). The
remedy is to take the provider in the same copy, or to reconcile the kept file so it carries the name the
importer needs. Imports inside a function or a `try` block (`advisory_lazy_imports` in `--json`) degrade by
design and never fail the check.

Deployment divergence is **PERMANENT by design, not transitional** — downstream
Minds legitimately carry their own gates, env names, and a domain-adapted
`CLAUDE.md`. "Target is ahead" is therefore an expected steady state, not a
defect to flatten.

### Files an install keeps whole are migrated, not hand-edited (normative, g-360-37)

Permanent divergence has a cost: when a release changes what one of those files must carry, the
deployment used to make the change by hand at every install, and the release's own tests failed on it
until it did. The release now owns each change, one mechanism per file, and none of them writes the
deployment's own content:

| Kept whole | What the release needs in it | Mechanism |
|---|---|---|
| `.claude/settings.json` | the dispatcher slots, the hooks the registry runs out of the file, the required hooks on the other events with their timeout floors | `deployment_migrate.py`, step `settings` (`hook-dispatcher.md`, "Moving a deployment onto the dispatcher layout") |
| the Gate D corpus's home, `GATE_D_CORPUS_PATH` | the corpus in `<world>/config`, copied and checked by sha256, then the variable dropped when it named a file of the same name and the same bytes; a skipped or refused `settings` step keeps the variable and the core/config copy it names | `deployment_migrate.py`, step `gate-d` |
| the root `.gitattributes` | the release's merge routes, and the readings routes of a world kept inside the repository | a marked block in `.git/info/attributes`, written by `git_attributes_block.py` from `core/config/git-attributes-release.txt`; `install-git-hooks.sh` runs it at every session start and `deployment_migrate.py` runs it as step `attributes` |
| `pytest.ini` | the markers and the `tmp_path` retention the release's tests use | none to run: the release declares them in `core/conftest.py`, which the install carries, so the deployment's own `pytest.ini` stays whole |
| the `env` block of `.claude/settings.json` | nothing | the deployment's own: the release writes no key into it |

Where it runs: `framework_pull.py` calls it from `record_installed` (git-fed, §h) and from `adopt()`
after the re-graft and before the staging (transplant), so the adopt commit carries the result and the
verify exercises it. A step that refuses leaves its files as they were, never undoes the install, and
prints a `WARNING`; every step shows as `deployment-migrate: <step>: <status>: <detail>`. The
by-hand entry is `bash core/scripts/deployment-migrate.sh [--apply]` (exit 3 when something would
change, 1 when a step refused), and each step is idempotent. No resident restart follows: a changed
hook list is read at the next tool call (rb-9625@ayoai-mind, rb-100608@ayoai-mind), and
`promotion-cycle.md` rule 5's restart fallback is for a harness build that does not re-read it.

## C3 — Pull from TAGS, never HEAD

Adoption compares the **installed tag** against the newest staging tag:

```bash
git -C <staging-clone> tag --list 'v*' --sort=v:refname | tail -1
```

**Who puts that tag on staging: the PROMOTING operator, at the end of the
push hop** (`promotion-runbook.md` Phase 3 — tag the dest merge commit, push
the tag). `release.sh` tags only the source and the plant carries no tags, so
until 2026-08-27 staging's newest tag was v2.9.4 under v2.12.3 content and this
listing would have returned nothing adoptable for three releases. If the
newest staging tag is older than the staging `__version__`, the push hop was
left unfinished — say so on the coordination board rather than adopting HEAD.

**Where the installed tag is recorded — this did not exist and is defined
here.** Measured 2026-08-24: nothing in `core/scripts` or `core/config` records
an installed/adopted tag, and `check-releases-current.sh` records that
`RELEASES.json` does not travel downstream. So an adopting Mind had no durable
record of what it runs.

The adopting Mind writes `world/installed-release.yaml` (world/, so it is
per-deployment, survives a pull, and is never overwritten by an adoption):

```yaml
installed_tag: v2.12.3
adopted_at: 2026-08-24T04:00:00
adopted_from: <upstream env-id>   # MIND_UPSTREAM; default: the staging deployment
source_sha: <sha the tag pointed at>
verified: true          # set only after C4 passes
```

Never infer the installed tag from the working tree — a reconcile leaves the
tree deliberately unequal to any tag.

## C4 — Verify after adopt, and the rollback is SCOPED

Adoption is not complete until the suite is green **on the adopting box**:

```bash
bash core/scripts/run-full-suite.sh          # chunked pytest + invisible + domain halves
```

Read the `VERDICT:` line first, never the totals — `INVALID (contended)` means
the numbers mean nothing, and `GENUINE` can still be false on a chunk-confined
cluster (`.claude/rules/run-full-suite-after-deep-code.md`). Only on a clean
verdict set `verified: true` in `world/installed-release.yaml`.

Rollback runs through `framework_pull.rollback()`, which undoes the FRAMEWORK
and nothing else, then recycles the daemon. Do NOT hand-run a whole-tree hard
reset — see the normative subsection below for why. Prefer the entry's own
`rollback_recipe` when it carries one; it is version-specific and outranks the
generic form.

### C4 runs in a worktree PINNED at the adopt commit (normative, g-360-19)

`framework_pull.adopt()` does not run the suite on the live tree. It creates
`git worktree add --detach <tmp> <adopt-sha>`, bridges the gitignored runtime
state in, runs `run-full-suite.sh` **there**, and tears the worktree down in a
`finally`.

**Why.** `run-full-suite`'s `INVALID (tree-moved)` outranks every other verdict
and voids the whole run, and HEAD moves under a ~40-minute C4 for reasons that
have nothing to do with the adoption — the adopting Mind's **own** loop is
enough. Measured 2026-09-02 on coach's box: the adopt commit landed at
22:14Z, the loop's `iteration-push` merge landed on top by 22:16Z while chunk 00
was still executing. The verdict was going to come back tree-moved, and
`rollback()` — a `git reset --hard <pre_sha>` — would have taken every
uncommitted store write the loop made during the run with it. The orchestrator
had to be killed by hand to prevent that (guard-5846@ayoai-mind). Pinning makes the verdict
a property of the adopted commit instead of a race against the loop.

**The five gitignored files the worktree does not inherit** —
`framework_pull.WORKTREE_RUNTIME_STATE` (repo-scoped) plus `AGENT_RUNTIME_STATE`
(agent-scoped, templated on the agent name) are the SSOT; this list is their reading:

| item | mode | absent ⇒ |
|---|---|---|
| `agents/<agent>/local-paths.conf` | copy | `WORLD_DIR`/`META_DIR` resolve EMPTY — 0 passed / 106 errors, an INVALID run that reads as a catastrophic regression |
| `.env.local` | copy (mode preserved) | the invisible + domain halves fail `ERROR: .env.local not found`; `--triage` cannot see it because triage reads the CHUNK logs only |
| `mind_api/state/daemon.port` | **symlink** | `daemon not reachable`. A *copy* goes stale when the daemon recycles mid-run, and a `test -f` check cannot detect staleness — only the value can |
| `.mind-data` | symlink | on a `.mind-data` deployment `_paths._resolve_tier` skips tiers 2–3 (both gated on the dir existing); with no `local-paths.conf` it returns `None` |
| `agents/<agent>/session/<working-memory file>` | copy | `test-wm-prune-cadence-protection.sh` dies `cp: cannot stat ...`, rc=1. COPY not symlink: the live loop rewrites it continuously and a scratch suite may write to it, so a symlink would let a verify run mutate the agent-wide working memory — the inverse of `daemon.port`, where staleness is the hazard and mutation is impossible |

A Windows box without the symlink privilege (no Developer Mode, not elevated)
cannot make either symlink: both rows read `ok: false`, the verify step of the
adopt report lists them under `bridge`, and the run goes on without them. Turn on
Developer Mode before an adopt on such a box. There is no link fallback, on
purpose: `git worktree remove --force` deletes what a directory junction inside
the worktree points at (measured 2026-11-06, g-115-14313), which here would be the
live store, and a copied port goes stale.

Read `guard-5253@ayoai-mind`'s own generalization before extending that table: do not
memorize the list, ask what NON-GIT state the run reads. Each entry above cost a
voided run, and every one failed as a plausible catastrophic regression rather
than as a config error.

**Teardown is not hygiene, it is correctness.** A leftover worktree makes
`.git/worktrees` exist, and that reds other tests (guard-5842@ayoai-mind). Keep every log
OUTSIDE the worktree — a log written inside it wedges the teardown with
`handle still busy`.

### The executor quiesces the daemon around the verify (normative, g-358-237)

The pinned verify is a linked worktree, and `run-full-suite.py` refuses a linked
worktree while a daemon is listening for the main checkout (rc 3, `LINKED
WORKTREE ... a LIVE mind_api daemon`; guard-6394@ayoai-mind). Every deployment has a live
daemon, so the first real `--adopt` on one rolled back on that refusal.

**The decision:** the executor makes the refusal's precondition true instead of
overriding it. `verify_in_worktree` calls `quiesce_daemon()` after the checkout
and the bridge, immediately before each suite run (the baseline run gets its
own): a connect probe on the port in `mind_api/state/daemon.port` (the runner's
own signal; the port FILE is not the signal), ONE stop through the runtime
helper's `rt_daemon_kill` (never a re-implementation), then a bounded wait for
the port to close. A daemon that will not go down yields `VERDICT: INVALID
(daemon-not-quiesced)` and the suite is never launched.

Two further rules keep it down, and the first is why quiescing by hand did not
hold:

1. **The executor's own commits fire no hook.** The checkpoint, re-graft and
   adopt commits run with `core.hooksPath` at no hooks. `--no-verify` skips
   pre-commit and commit-msg and NOT post-commit, which restarts the daemon after
   a daemon-code commit, and that restart lands seconds later, under the runner's
   check.
2. **Putting it back is the executor's job.** `adopt()` notes whether a daemon
   was listening, then restarts it ONCE: after a green verify (onto the adopted
   tree) or inside `rollback()` (onto the restored tree). The plan's
   `daemon_recycle_required` still triggers the same single restart.

What it does NOT do: hold the daemon down against another live session. The
daemon is box-wide, so adopt inside your own idle window (C5); a wrapper's
auto-spawn can bring it back mid-run, so the verify step records
`daemon` (`was_up`, `stopped`, `quiesced`, `listening_after_run`) and the
baseline run `baseline_daemon`; a red verdict beside `listening_after_run: true`
is suspect. Under `--c4-baseline`, two legs that differ in `quiesced` or
`listening_after_run` are INVALID and not compared ("Solo re-run of the new reds").

**Rejected: forwarding `--override-worktree-daemon`.** It overrides the safety
gate on every adoption (a gate that refuses correctly and is overridden every
time reads as noise to the telemetry that decides its retirement, guard-4817@ayoai-mind) and
runs the configuration guard-6394@ayoai-mind measured as worse than the contention it
avoids. The runner's refusal stays as the independent check.

### The domain half does not gate adoption (normative, decided g-360-19)

**The question:** does a red DOMAIN half flip `run-full-suite.sh`'s rc and
therefore block every framework adoption on that box?

**Measured answer: YES, it did.** The end of `core/scripts/run-full-suite.sh` is
the whole exit contract:

```sh
if [ "$FRAMEWORK_RC" -ne 0 ]; then exit "$FRAMEWORK_RC"; fi
if [ "$INVISIBLE_RC" -ne 0 ]; then exit 1; fi
if [ "$DEFERRED_RC"  -ne 0 ]; then exit 1; fi
if [ "$DOMAIN_RC"    -ne 0 ]; then exit 1; fi
exit 0
```

A domain red yields rc=1, `suite_is_green` required `rc == 0`, so C4 went red and
`rollback()` fired — on a box whose framework was perfectly healthy. The domain
half is deployment-owned (coach's yahoo tests need live third-party API access);
a deployment whose domain tests cannot pass in its own environment would be
locked out of **every** framework adoption, permanently, by a signal that says
nothing about the framework.

**The decision:** `suite_is_green(rc, verdict, halves)` scopes the gate to the
framework-owned halves — the chunked pytest `VERDICT` plus `invisible` and
`deferred`. A red in `domain` is REPORTED (it rides in the adopt result's
`verify` step under `halves`) and does not block.

Three properties hold it honest, and none may be dropped:

1. **The verdict still gates.** A non-`CLEAN` chunked verdict is red regardless
   of the halves. The scoping only ever reinterprets the *exit code*.
2. **Fail-safe on missing evidence.** With `halves` absent or unreadable the
   predicate is byte-for-byte the old strict `rc == 0`. Missing evidence never
   turns a red run green — the loosening requires positive proof of which half
   was red.
3. **An unexplained rc stays red.** Green requires that at least one
   deployment-owned half actually accounts for the non-zero rc. Every half
   reading clean beside `rc=1` is a contradiction, not a pass.

`halves` comes from `<log-dir>/halves.jsonl`, which the runner writes itself
(`_record_half`); the log dir is resolved by calling the runner's own
`run-full-suite.py --print-out-dir`, never by re-deriving its default layout.

### C4 baseline differential (normative, opt-in)

**The question:** what should C4 do on a deployment whose own suite is already red
BEFORE the adoption, for reasons that deployment owns (assumptions the framework's
tests make about a roster, a world or a box it does not have)? Strict C4 cannot
answer yes there, so every adoption rolls back and the deployment falls further
behind the release train.

**The decision:** `--c4-baseline` adds a second way to pass C4: the question C4
exists to answer, "did THIS adoption add a red?":

```bash
python3 core/scripts/framework_pull.py --adopt --c4-baseline
```

Strict runs first. Only if it is red does the executor spend a second suite run, on
the pre-adopt commit, on the same box, in a pinned worktree. Green requires ALL of:

1. **Both runs concluded.** Each chunked verdict is `CLEAN` or `GENUINE`. `INVALID`
   (contended, tree-moved, hung) or a missing verdict is red; its failures are not
   evidence.
2. **No new red.** Every failing pytest node id of the adopt-commit run also failed on
   the pre-adopt run. Ids are FULL (`[param]` included) and are read from
   `<log-dir>/chunk-*.log`, never from the runner's stdout, which lists failing
   files and no node ids.
3. **No framework-owned half is red, except where the baseline excuses it.**
   `halves.jsonl` was read and `deferred` recorded no failing rc (it names no
   files, so no baseline can compare it). A red `invisible` half is compared BY
   FILE: every file that failed on the adopt-commit run also failed on the
   pre-adopt run. The names come from the runner's captured stdout (one
   `FAIL(rc=N) <file>` line per red file), because `halves.jsonl` keeps only the
   half's rc and one summary line. A red `domain` half is reported, not gating,
   as under strict C4. (g-358-237: this clause used to refuse on ANY red
   framework half, so a deployment whose invisible half was red before the
   adoption could never pass.)

Fail-safe direction, same as the domain-half decision: any case where the evidence
cannot prove "no new reds" is RED, with the reason in the verify step's
`baseline_refused` (a `GENUINE` verdict beside an empty failing set, unreadable
`halves.jsonl`, a red invisible half with no file name read on either run, a
baseline run that did not conclude). Cheap refusals run before the
second suite run is paid for.

What it does NOT do: it does not run unless asked (the default stays strict); it does
not hide the reds the baseline already carried (`baseline_reds` is reported); a test
that exists only in the new release counts as new (nothing can baseline it); a test
that is red only on the adopt run is re-run alone before it counts, and blocks only if
it also fails alone ("Solo re-run of the new reds").

An adoption verified this way is marked: the verify step carries `c4_mode`,
`post_reds`, `baseline_reds` and `new_reds` (first 50) and, when the invisible half
was red, `post_red_files`, `baseline_red_files` and `new_red_files`; and
`installed-release.yaml` gains `c4_mode: baseline-differential`, `baseline_reds`
and `baseline_red_files`, because `verified: true` alone cannot tell it from a
strict pass. Measurement and the alternatives rejected:
`core/config/rationale/c4-baseline-differential.md`.

### Solo re-run of the new reds (normative, g-374-666)

**The question:** the differential counts a node id that failed after the adopt and
not before as a red the adoption added. Is every such id the release's? On the refused
v2.12.99 adopt (103 red after, 162 before, 47 new) the downstream operator re-ran the
47 alone on a rebuild of the adopt tree: 10 passed alone and 37 stayed red (observed
2026-10-12 by the operator, not re-run here). A chunked run of about 40 minutes makes
some reds a property of the run, not of the code.

**The decision:** after the baseline run, `verify_with_baseline` re-runs the FILE of
each new red alone, one pytest process per file (guard-4602@ayoai-mind), on a third worktree
pinned at the adopt commit, with the same env as the legs (`suite_env()`) and the one
marker term the legs always carry (`-m "not daemon_integration"`, which also keeps the
solo from running the tests that spawn real daemons against the runtime state the
worktree symlinks to the live checkout). A node id is CLEARED, reported as
`contention` and not counted, only when ALL hold: the solo was a measurement (pytest
rc 0 or 1, at least one test accounted for), a `PASSED` line names that id (`-rA`: a
pass is read, never inferred from the absence of a `FAILED` line), and the test file
names no randomness source. Everything else stays counted, and the verify step says
why:

| reading | outcome | reported in |
|---|---|---|
| the id also fails alone | counted | `new_reds` |
| no usable reading: worktree or daemon, timeout, solo budget, pytest rc not 0 or 1, nothing executed | counted | `solo.error`, `solo.file_errors` |
| the id was not re-executed alone | counted, unresolved | `unresolved` |
| the file names a randomness source | counted, unresolved | `unresolved` |
| the id passes alone | cleared | `contention`, `contention_reds` |

The two `unresolved` rows are the exceptions the goal named. A solo that did not
re-execute the node did not measure the population the leg did (guard-2920@ayoai-mind): the env is
the leg's by construction, and the leg's per-file test counts are not recoverable
(`addopts = -q` prints no per-file rows), so the node-level accounting is the
population check available. A pass alone does not bound a stochastic assertion margin
(guard-3432@ayoai-mind): the scan reads the TEST FILE for a use-shaped randomness source
(`import random`, `random.choice`, `epsilon`, `jitter` and the like) and does not see
one that lives only in the code under test. Both stay refused, never accepted.

**Comparable legs.** Two legs whose daemon records differ in `quiesced` or
`listening_after_run` are INVALID (`VERDICT: INVALID (daemon-state-differs)`, naming
both states) and no comparison is made. `was_up` and `stopped` are not compared: they
record what the quiesce did, and on a box where nothing respawns the daemon the first
leg finds it up and stops it while the second finds it already down, so keying on them
would call the quietest box INVALID.

**What this does not establish.** The asymmetry premise (a daemon listens in one leg
only) is NOT VERIFIED from the record. `quiesce_daemon` stops the daemon once, before a
leg; `verify_in_worktree` reads `listening_after_run` once, when the runner returns
(`framework_pull.py` at v2.12.99: stop at line 739, run at 810, read at 811); nothing
samples DURING the run. The operator's observation is one access log, not re-run: no
request from the fixture's agent slot in the adopt-tree window, 69 in the baseline
window, the first at 17:44:48Z, with the recorded flags equal on both legs. The
comparability check is therefore a no-op on that adopt, and the solo re-run is what
clears a red that passes alone. A during-run sampler was rejected: a daemon answered
other callers for part of BOTH legs in that adopt, so "a daemon was up" would not have
told them apart.

**What it does not do.** It does not accept a red that also fails alone (one that fails
alone on both trees included), and it makes no count-based accept. It does not solo the
invisible half (`main()`-style and shell files, which pytest cannot run), so that half
stays strict. On v2.12.99 it would clear at most the 10 that pass alone: of the 37 that
stay red alone, 22 need a daemon the start script refuses to spawn from inside pytest
(waiting on the fixture shape fix, g-374-628) and 12 assume the dev fleet's agents or
routing. An adoption that cleared reds this way records `contention_reds` in
`installed-release.yaml`, and `contention`, `contention_reds`, `unresolved` and `solo`
in the verify step. Measurement and the alternatives rejected:
`core/config/rationale/c4-baseline-differential.md`.

### Rollback is framework-SCOPED, and adopt checkpoints first (normative, g-360-17)

`rollback()` used to be `git reset --hard <pre_sha>`. On a Mind whose loop is
running — which is the normal case, since C5 asks each Mind to pick its own
window rather than to stop — that is a whole-tree undo of work the adoption
never touched. The loop writes its governed stores (the goal queue, the
changelog, the journal) continuously through the ~40-minute C4 suite, and every
one of those uncommitted writes went with the reset.

Measured 2026-09-02 on coach's box while adopting v2.12.48: the plan's disjointness
step REPORTED 3 dirty tracked store files and proceeded — correctly, since
disjoint work cannot be clobbered by the *copy*. But "not clobbered by the copy"
is not "safe": a red or voided verdict routes the tree through rollback, and
there the disjointness is irrelevant. `guard-5846@ayoai-mind` carries the incident and the
interim hand procedure.

Two changes close it, and the goal asked for both because they fail
independently:

1. **`adopt()` checkpoints dirty TRACKED files before the copy** — `git add` +
   `git commit --no-verify` with a `chore(pull): checkpoint N dirty file(s)`
   subject, reported as the `checkpoint-dirty` step. Untracked files are left
   alone: nothing in the rollback path touches them. `--no-verify` for the same
   install-time reason as the adopt and re-graft commits (the githook chain
   gates AUTHORING; an adoption installs already-gated content).
2. **`rollback()` is scoped** — `git reset --soft <source_sha>` (HEAD moves;
   index and working tree do not), then `git checkout <source_sha> -- <the
   framework paths that existed there>`, `git rm -rf` for the roots the adoption
   ADDED, and `git rm -f` for every FILE it added inside a root that already
   existed (read tree to tree from the commits, `source_sha..HEAD-before-reset`,
   never from the index, and batched so 900 paths do not overflow a Windows
   command line). `git checkout <sha> -- <root>` restores what the sha had and
   never deletes what it did not (guard-1340@ayoai-mind): the first real downstream
   rollback left 904 staged adds that way. The path set is read from `promotion-preflight.py` via
   `framework_paths()`, never re-declared. When that set cannot be resolved,
   rollback REFUSES rather than widening back to the tree.

The two are not redundant. Mutation-proved on a fleet box (g-360-17): reverting only
`--soft` to `--hard` reds the store-survival test, the end-to-end red-verify
test, and the source pin — the checkpoint alone does not save the content,
because a hard reset to the pre-adopt sha discards the checkpoint commit too.

Restoring the framework paths that EXISTED at the sha is deliberately split
from removing the ones that did not: one pathspec absent at that sha makes
`git checkout` fail for the whole batch and restore NOTHING — the `guard-5011@ayoai-mind`
shape, one command over. Tests assert the COMMIT (`git show <ckpt>:<path>`),
never the working tree, for the reason `guard-5011@ayoai-mind` states: a working-tree
assertion passes whether or not anything was committed, and it did — the first
draft of the checkpoint parser sliced `git status --porcelain` at a fixed
offset, ate a character off every path, and git refused the pathspec rc=128.
Only the commit assertion caught it.

## C5 — Quiesce: time adoption inside YOUR OWN idle window

The design advantage of pull is that each Mind picks its own moment. But
**quiesce is NOT zero-writes** (measured 2026-08-11: a parked Mind with its
loop down since Aug 2 still had presence heartbeats and a user assistant
session writing until 90 min before the fast-forward).

The window check is a conjunction, and BOTH halves are required:

1. **Loop parked, multi-signal** — `bash core/scripts/liveness-check.sh --agent
   <agent> --json` returns `dormant` (never conclude from a stale
   `last_active` alone), corroborated by `heartbeat-stale.sh`.
2. **Disjointness** — the set of locally dirty files and the set of files the
   incoming range would change must not intersect:

```bash
comm -12 <(git status --porcelain | awk '{print $2}' | sort) \
         <(git diff --name-only HEAD..<new-tag> | sort)     # MUST be empty
```

Non-empty intersection ⇒ do not adopt; resolve or stash first. This
disjointness check is what protected 14 dirty files in the 2026-08-11 run.

C5 says WHERE in time to adopt. What brings the Mind to ask the question at
all is the seeded self-update recurring goal in §e.

## C6 — Transport: GitHub, with the existing fleet token

Downstream Minds cannot see the dev workstation's disk; they read Claude-Mind
over GitHub using the fleet token already provisioned per
`core/config/conventions/fleet-secret-provisioning.md`. Token scope: **read-only
on the staging repo** — the pull side never pushes upstream, so a write scope is
an unnecessary blast radius.

The staging repo is `Claude-Mind`; its full URL is a deployment locator, recorded
in the deployment's own `world/conventions/` (per `encode-stable-facts.md`;
measured 2026-09-05 as a git-fed downstream deployment's `origin` fetch URL, and
the repo a second downstream deployment was hand-pointed at). A checkout whose
`origin` fetch URL is this repo is the GIT-FED shape of §h.

Failure behaviour is FAIL-CLOSED and non-escalating: if the fetch cannot
authenticate, the adoption **does not start** — do not fall back to an
unauthenticated clone, a mirror, or a hand-copied tree. The Mind keeps running
its installed tag, which is a correct and safe state, and files an Unblock.

## C7 — Announcements MAY happen; the pull MUST NOT depend on them

`core/scripts/peer-board-post.sh` plus the peer registry in
`core/config/environments/*.yaml` (every registered deployment; the registry
is the list) MAY announce a release.

**The pull is a POLL, never a subscription.** An adopting Mind discovers a new
tag by listing tags at its own cadence; it must adopt correctly with every peer
dead and the board empty. An announcement is an optimisation that lowers
latency, never a precondition — a missed announcement must be indistinguishable
from a late poll (`cross-deployment-channel.md`: ack ≠ completeness).

## a — Persistent reconcile-decision registry (normative)

A one-shot temp ledger is wrong for a 24–72h cadence: the same exit-2 set
recurs every cycle. Each deployment keeps a DURABLE store the executor reads
and updates at every pull — `world/promotion-decisions.yaml`:

```yaml
decisions:
  - path: core/scripts/example.py
    class: keep-prod-ahead      # re-apply the graft/restore on EVERY pull
    reason: "operator-offload gate, deployment-specific"
    recorded: 2026-08-11
  - path: core/config/example.yaml
    class: back-port-filed      # cite the dev goal that will retire this row
    dev_goal: g-115-XXXX
  - path: core/kernel/example
    class: KERNEL-escalate      # NEVER auto-back-port (guard-097@ayoai-mind / guard-098@ayoai-mind)
```

KERNEL is **down-only**. A `KERNEL-escalate` row stops the adoption and goes to
a human; it is never resolved by the executor.

## b — Seed-delta lane (normative)

World seeds fire only at INIT, so a new seed record shipped in a release never
reaches an already-initialised Mind (measured: the sprint-planning cadence had
to be hand-filed downstream). At every pull, diff the seed file across the
range and surface new records for per-deployment filing:

```bash
git diff <installed_tag>..<new-tag> -- core/config/world-aspirations-initial.jsonl
```

Each new record is filed as a goal in the adopting Mind's own aspirations, or
explicitly declined with a recorded reason. Silence is not a decision.

## c — Quiesce is not zero-writes

Folded into C5 above, which is where an executor looks. Kept as a named
addendum only so the 2026-08-11 measurement stays attached to it.

## d — Daemon recycle at adopt (CORRECTED — the filing's stated cause was wrong)

The filing said the post-commit hook "does NOT fire on an ff-pull (no commit
object)" and concluded adoption must always restart the daemon by hand. The
observation (a stale daemon serving old validation contracts after a
fast-forward) is REAL; the **cause is not**.

Measured 2026-08-24:

* `core/githooks/post-merge` has existed since **2026-07-12** (g-115-2045)
  precisely to close that gap. Its header states git runs no post-commit for a
  merge and that a fast-forward creates no commit at all, and it diffs
  `ORIG_HEAD..HEAD` specifically so the FULL fast-forward range is captured.
  Hooks are live via `core.hooksPath=core/githooks`.
* The ZDS observation is **2026-08-11** — a month AFTER that hook landed. So
  the ff gap was already closed and cannot be the cause.
* The real cause: the recycle predicate `core/scripts/mind-api-code-changed.sh`
  is keyed on daemon **CODE** paths — `mind_api/src/**`, `core/scripts/_*.py`,
  and seven named modules (`gates/**`, `storage_backend.py`,
  `owncloud_backend.py`, `coordination_merge.py`, `owncloud_sync.py`,
  `retrieve.py`, `tree_idf.py`). **`core/config` is not among them** (0 hits),
  yet the daemon reads `core/config` at runtime. A release that changes
  validation contracts under `core/config/**` therefore correctly fails the
  predicate and no recycle fires.

**Mechanism:** after adopting, restart the daemon explicitly when the adopted
range touches `core/config/**` (or any daemon-read surface outside the
predicate):

```bash
git diff --name-only <installed_tag>..<new-tag> -- core/config \
  | grep -q . && bash core/scripts/mind-api-start.sh --restart
```

For daemon-CODE changes `post-merge` already recycles automatically; an
unconditional restart there is redundant but harmless. Do not "fix" this by
widening the recycle predicate to `core/config/**` without measuring — that
would recycle the daemon on every convention edit.

## e — The trigger: a seeded self-update recurring goal (normative)

C1–C7 say how a pull must BEHAVE; none of them says what makes a Mind ask the
question at all. Until this addendum that trigger existed nowhere — measured on
the dev world 2026-08-25: **0 self-update-shaped recurring goals** among 89
recurring goals across 2,975 goals (matcher anti-vacuity-controlled against
`sprint`, which fires). A protocol nothing invokes is indistinguishable from one
that was never written.

The trigger ships in the world seed: goal **`g-002-02`** of `asp-002`
("Operating Rhythm") in `core/config/world-aspirations-initial.jsonl`,
`interval_hours: 72`, `participants: [agent]`, `skill: null`,
`offload_decision: stays-mind`. A Mind initialised from the seed carries the
pull cadence from birth — no per-deployment ceremony, nothing for an operator to
remember, and the default is ON.

### The dev origin opts out by a GATE, not by absence

Dev never pulls from staging (`promotion-cycle.md` owns the direction). It is
tempting to encode that by simply leaving the record out of dev — but the seed
is ONE file shared by every deployment, and a transplant carries it: measured,
`core/` is a **directory** include in `core/config/seed-manifest.yaml` with 9
`exclude_patterns`, **none** matching `config/world-aspirations-initial.jsonl`
(anti-vacuity: that same matcher does fire on `scripts/migrate-to-phase-2-6.sh`).
A re-initialised or transplanted dev origin would therefore receive the record.
So the opt-out is a runtime precondition carried on the goal itself:

> This deployment is NOT the dev origin: `bash core/scripts/env-read.sh value
> ENVIRONMENT_ID` (the subcommand is `value`, **not** `get`) returns a non-empty
> id that is NOT `ayoai-mind`, and `core/config/environments/<that-id>.yaml`
> exists. FAIL-CLOSED: an empty, unreadable, or unregistered id SKIPS the run —
> a Mind that cannot identify itself must not adopt a framework release.

Measured against the real registry, 2026-08-25:

| `ENVIRONMENT_ID` | verdict |
|---|---|
| `ayoai-mind` (this box; live read rc=0) | SKIP — dev origin |
| every other registered id (staging, production, the other downstream deployments, `local`) | RUN |
| unregistered (no `environments/<id>.yaml`) | SKIP — fail-closed |
| empty / unreadable | SKIP — fail-closed |

Both verdicts occur over the registry, so the gate is discriminating rather than
vacuously true in either direction.

**Why the subcommand is pinned in the precondition text.** `env-read.sh get
ENVIRONMENT_ID` is the plausible guess and it is wrong — it exits 2 with an
empty value. Under a fail-OPEN predicate that one slip reads as "not the dev
origin", and the dev origin starts pulling from staging: the single direction
the promotion chain forbids. The slip was made while drafting this section,
which is why the gate fails closed AND the wording names the subcommand.

### Two limits, stated because neither is closed here

1. **Seeds fire only at INIT.** `g-002-02` reaches a *fresh* Mind; it never
   reaches an already-initialised one. That gap is precisely what §b (seed-delta
   lane) exists for, and this record is its first customer — an adopting Mind
   picks it up by diffing `core/config/world-aspirations-initial.jsonl` across
   the adopted range and filing it locally. Seeding and §b are complements, not
   alternatives.
2. **The executor EXISTS: `bash core/scripts/framework-pull.sh`** (g-360-02,
   2026-08-24 — `core/scripts/framework_pull.py`, 871 lines, 41 tests in
   `core/scripts/tests/test_framework_pull.py`; exit 0 OK / 1 ERROR / 2 BLOCKED /
   3 ROLLED_BACK; implements C1–C7 plus addenda a–d, reading `FRAMEWORK_PATHS`
   out of `promotion-preflight.py` rather than re-declaring them). This item
   read "no executor exists yet (measured 2026-08-25 across four surfaces)"
   until 2026-08-27, one day after the executor had landed — the measurement
   was correct on 08-25 and stale by the time it was written down; the
   2026-08-27 adoption on a downstream deployment ran the protocol by hand because the operator
   trusted this paragraph over `ls core/scripts`. An adopting Mind (and the
   g-002-02 cadence) should invoke the executor, not re-derive the steps.
   **The entry point is `Skill(update-framework)`**
   (`.claude/skills/update-framework/SKILL.md`, 2026-09-05): it loads this
   convention, refuses at the dev origin, detects the deployment shape (§h) and
   calls the executor — or merges the tag in place where the executor does not
   apply. Never web-search for the framework: measured 2026-09-05 on
   a downstream deployment, an agent asked to "pull fresh" guessed the executor, hit its
   then-mandatory `--source-repo`, and fell through to a web search and then to
   asking the user. The seed record for g-002-02 said "no executor or skill
   exists" until the same day; a stale negative in a recurring goal's own text
   is re-read every 72h and re-believed every time.

## f — The UPSTREAM lane: target-ahead files flow UP to the dev origin (normative)

Everything above is DOWNSTREAM. This section is the return path, and it exists
because the push side already detects the need and then names no transport.

**The detection is built and works.** `promotion-preflight.sh` exits 2 on DRIFT
and lists every *target-ahead* file — a downstream Mind self-evolves during
operation, so a blind mirror would CLOBBER improvements the target made
(confirmed 2026-06-24: ZDS led Claude-Mind on 18 framework files).
`.claude/rules/promotion-cycle.md` then instructs: "back-port it UP to the
source (or explicitly discard with sign-off) **before** the overwrite."

**The gap was never detection — it was carriage.** That instruction names no
mechanism, so the back-port is hand-carried by whoever is running the promotion,
in the middle of a push they are trying to finish. Work that depends on a human
noticing an exit-2 mid-task is work that gets discarded under time pressure.

### The transport EXISTS — do not build a second one

`core/scripts/cross-world-inject-goal.sh` injects a goal into a sibling world's
queue. Measured 2026-08-28 (zeta): fully built, with a non-hand caller
already in the tree (`unblock-parent-status-sweep.py`). Siblings present and
working: `peer-board-post.sh`, `peer-retrieve.sh`, `cross-world-post.sh`,
`peer-surface.sh`. The environment registry already carries every sibling world,
the production deployment included. Nothing needs writing; the lane needs *wiring*.

Its five cross-world guardrails are enforced in the script itself, with no
caller opt-in: G1 default-Vault (`--shared`), G2 sandboxing (stamps
`injected_by` + `sandbox:true`), G3 human approval (forces
`participants:[agent,user]`), G4 rate-limit (`M2_RATE_LIMIT=3` per source per
24h per target), G5 provenance stamps.

### G3 STANDS — ferrying is not reviewing

The obvious objection is that G3 forces `participants:[agent,user]`, while the
upstream lane wants the artifact to land "without a human ferrying it." These
do not conflict. FERRYING is transport; REVIEWING is judgment. Under G3 the
artifact travels, lands, and is durable with **zero** human transport — a person
then reviews it in place, in the dev origin's own queue, on their own schedule.
Relaxing G3 would trade a real safety property (no world can silently enqueue
executable work in another world) for a distinction the requirement never asked
for. Use the transport as-is.

### ⚠ The G1–G5 guardrail citations are DANGLING (measured, 2026-08-28)

`cross-world-inject-goal.sh`'s header cites `guard-64@ayoai-mind` (G1), `guard-65@ayoai-mind` (G2),
`guard-66@ayoai-mind` (G3), `guard-67@ayoai-mind` (G4), `guard-68@ayoai-mind` (G5). **All five return
`{"error": "not_found"}`** from `guardrails-read.sh --id`. The enforcement is
real and lives in the script's own code (`M2_RATE_LIMIT` at :121, the forced
`participants:[agent,user]` at :43/:153) — but the guardrail IDs point at
nothing.

Two consequences worth stating plainly, because each one bit during this goal:

1. **Do not plan a change to G1–G5 as "amend guard-NN."** There is no record to
   amend. A change to any of the five is a change to the script, with its tests.
   This goal's own first-pass framing was "relaxing G3 means amending guard-66@ayoai-mind,
   which is a guardrail change" — that framing was FALSE and was retired only by
   probing all five ids.
2. **`world-contract.md` describes G1–G5 as "design artifacts, not built
   enforcement."** For this transport that is now stale: the script builds them.
   Read the code as authoritative over both the header citations and the
   convention prose until one of the three is reconciled.

### Wiring (the remaining work, stated so it is not re-derived)

The detector and the transport both exist and are not connected. The join is:
on a `promotion-preflight.sh` exit 2, for each **target-ahead** file, inject a
back-port goal into the DEV ORIGIN's queue naming the file, the target world,
and the preflight run — instead of relying on the operator to hand-carry it.
G4's 3-per-24h ceiling is the natural batch bound: inject ONE goal enumerating
the drifted files, never one goal per file.

## g — `framework_origin`: a downstream deployment refuses LOCAL framework writes (normative)

The chain says a downstream Mind does not develop the framework — "Omni refuses
dev work" — and until 2026-08-30 that sentence was the whole enforcement. It
does not survive a small model. Measured that day on the small-model test-bed
deployment: a Body
executing `/curriculum-gates` used its edit tool three times on
`.claude/skills/curriculum-gates/SKILL.md` to write its step RESULTS under the
step headings ("Gates evaluated: configured=false, all_passed=false, gates=[]
(15.2 complete)") — the skill file as a worksheet. Nothing refused it, the loop
would have committed it, and the next `git merge` of that file from upstream
would have collided.

**The opt-in is one registry field.** `core/config/environments/<env>.yaml`
may carry `framework_origin: <env-id>` — the deployment this one takes its
framework FROM. When present (and not naming the deployment itself):

| layer | mechanism | what it catches |
|---|---|---|
| L1 write-time | `path-resolution-hook.py` (PreToolUse Write/Edit/MultiEdit) denies any target under `core/`, `.claude/`, `mind_api/` or `CLAUDE.md`, naming the origin and the three routes below | the edit-tool shape (the measured one) |
| commit-time | pre-commit **Gate 15** `check-framework-origin-writes.py` refuses a commit with ANY staged change (add/modify/delete/rename) to those paths | `cat >`, `sed -i`, `cp`, heredocs — the shell shapes L1 cannot see |

Policy, path set and fail-open are one module, `core/scripts/_framework_origin.py`
(the path set mirrors `promotion-preflight.py` FRAMEWORK_PATHS at the top level;
`core/logs/`, `mind_api/state/` and the other runtime dirs are exempt). Absent
field = the deployment is a framework origin: local framework edits stay
allowed and git-audited, so **no existing entry changes behaviour** until it
opts in. Every failure resolves to "origin" (no refusal) — blocking the dev
loop is the dangerous error, one edit slipping through is not.

The refusal ROUTES rather than merely blocks — the same lines both layers print:

1. a framework defect or improvement → `cross-world-inject-goal.sh --target
   <origin> ...` (§ f's transport; G3 makes it land as `[agent,user]` in the
   origin's queue, reviewed there). **When the refused deployment's box does not
   host the origin's world** — the common shape on ZDS-Mind, whose world is its
   own and unreachable from any peer box — the injection exits 3, which is
   NORMAL, not a bug. The working route from there is the board the origin's
   agent READS from this world: `echo "<the ask>" | bash core/scripts/board-post.sh
   --channel coordination --type directive --tags framework-change,requires_action_by:<agent>@<origin>`.
   That channel is measured (two answered relays plus a third acked at 28.6h,
   guard-2082@ayoai-mind) and is what `cross-world-inject-goal.sh`'s own `_peer_unreachable()`
   names as the fallback; ask for an acknowledging `--reply-to` so delivery is
   confirmed rather than assumed. `peer-board-post.sh` is NOT a fallback here —
   it resolves the target world through the same two sources that just failed.
2. domain code, conventions, forged skills → the world (`$WORLD_PATH/scripts`,
   `$WORLD_PATH/conventions`), which stays writable;
3. a change already made by a shell command → `git checkout HEAD -- <path>`, so
   the tree stays mergeable.

**The one sanctioned local framework writer is the promotion plant.**
`seed-transplant.sh` sets `FRAMEWORK_WRITE_OVERRIDE` on its own commit (logged as
an `override` gate firing, never silent). `git merge` of an upstream tag runs no
pre-commit hook, so C3's pull is unaffected. Which deployments opt in is a
deployment decision, not a framework default: the small-model test-bed
deployment does; the production Mind, whose self-evolution has produced real target-ahead
improvements that § f carries up, is left to its operator.

**Install follow-ups (§ h shapes, g-360-38).** An opted-in deployment's operator
or loop still hand-commits framework files after an install — resolving a drift
row, re-planting a hook, adjusting a registry entry the release expects. Those
commits hit Gate 15 like any other. The sanctioned way is the plant's own:
`FRAMEWORK_WRITE_OVERRIDE="<why>" git commit ...` (logged as an override firing,
never silent; the same shape `seed-transplant.sh` uses). The TRANSPLANT shape's
`framework_pull.py` commits already run with `core.hooksPath` at no hooks and
carry the override where it needs it; the GIT-FED shape's `git merge --no-edit
<tag>` runs no pre-commit hook at all. So the override is what a HAND install
follow-up needs — say so at install time, because the follow-up looks like
ordinary work and the gate's refusal arrives mid-commit.

## h — Two deployment shapes, one skill (normative, 2026-09-05)

The executor (`framework-pull.sh`) copies framework files FROM a local clone of
staging INTO a deployment whose own repo carries no framework history — the
**TRANSPLANT** shape (seed-transplant targets; their `git tag --list 'v*'` is
empty because "the plant carries no tags", C3). A deployment whose checkout IS
a clone fed by the staging repo — `origin` fetch URL = the staging repo (C6),
framework `v*` tags reachable in the repo itself — is the **GIT-FED** shape
(measured 2026-09-05 on a downstream deployment: `origin` → the staging repo, tags through
v2.12.62, HEAD detached on a domain commit above v2.12.56). For git-fed the
executor is the wrong tool, and its "no source repo" guidance now says so. The
update is a fetch of the tags, then `framework-merge.sh <newest-tag>` in place
(next section), which is C2's reconcile done by git, followed by C4 verify, the
addendum-d daemon recycle, and `framework-pull.sh --record-installed <tag>
[--verified]` for the C3 record. That flag is the ONE writer of
`world/installed-release.yaml` on this shape: the L1 path hook refuses a
hand-Written NEW top-level world file, so without it a git-fed Mind could never
start its record.

The discriminator is one command — `git tag --list 'v*' --sort=v:refname |
tail -1`, non-empty ⇒ git-fed — and `Skill(update-framework)` runs it before
choosing. Both shapes share the dev-origin refusal (§e gate), the disjointness
check (C5) and the seed-delta lane (§b). Neither shape ever pulls HEAD (C3),
force-pushes, or hard-resets a tree that holds uncommitted store writes.

### The merge: forward, back, and after a cut (normative, 2026-12-23)

```bash
git show HEAD:core/scripts/framework-merge.sh | bash -s -- <tag>   # newer or older; the same line again after a cut
```

It is a three-way merge whose base is the release the checkout HOLDS, the one its committed
`mind_api/src/__init__.py` names. Exactly the difference between the two releases is applied, and what this
install committed itself stays. A plain `git merge <tag>` has that base only while no release was ever left.
Measured on synthetic installs with 8,203 files of their own, v2.12.141 and v2.12.143, none of them ever lost:

| Case | `git merge <tag>` | `framework-merge.sh <tag>` |
|---|---|---|
| forward | merged | merged |
| cut off at any file | the old commit with hundreds of the new files and a dead `.git/index.lock`; committing them or merging again both fail | the same line again: put back, then merged |
| back to the release before | "Already up to date" | merged |
| forward again after that | "Already up to date" on the OLD files, which the record then called the new release | merged |
| a clone from before 19 December 2026, when the public history started anew | refused: no commit in common | refused: clone again (`SETUP.md` step 7), the two histories are never joined |
| a copy in a repository of its own, after one fetch of the tags | refused: no commit in common | merged |

- **It leaves no stash entry, never rebases or forces, and resets nothing but git's index.** Whatever stops it, the
  tree goes back to the release it held, and it names the files where the release and this install's own commits change
  the same lines. Uncommitted work where the release writes is refused. Everything else is left alone.
- **A cut-off update is not this install's work.** The command leaves `.git/framework-merge` while it runs;
  the preflight answers `interrupted` from that note, or from uncommitted files that already are the incoming
  release's. A file there that neither release holds is kept in a commit under `refs/framework-merge/` first, unless it is
  only the beginning of the incoming one: git had no room for the rest.
- **A work list that finds no room (a full `/tmp`) ends the run**: exit 2 before anything changed, exit 1 while a cut-off
  update is being put back, and then the note stays. An empty list read as "nothing to do" once called a half tree whole.
- **Nor does git's own lack of room leave anything that stops a later run.** git writes its index last and beside the old
  one, forward and back, so an update begins only with room for two more copies of it. `git merge --abort` puts the files
  back first and writes the index last; without room for the index, git refuses every later abort of that merge. The
  command then makes the index anew (`git reset`, which touches no file) and looks at the files itself.
- **Uncommitted work outlasts a merge that finds no room, and with git 2.38 or newer so does what an agent writes meanwhile.**
  Plain `git merge`
  sets uncommitted work aside first. When the merge fails, it makes every file as the last commit has it and brings the
  work back last of all: what was written in between is gone, and without room all of it is. So the command works the merge
  out in git's store (`git merge-tree --write-tree`) and lets git write only the release's files, by a step along the
  history. A git before 2.38 cannot do that. There staged work is refused, the command names the work's commit first
  (`refs/worktree/framework-merge`) and puts it back into the files itself, in the same run or, with exit 1, in the next
  one. A file that was written to in the meantime stays as it is, and what it held before is kept under
  `refs/framework-merge/`. A line that an agent writes while such a git merges without room can be lost: stop the agents
  first.
- **A release that was left on purpose is not taken again** by the recurring check: its files are in this
  checkout's history while the files in hand say an older release. The next release is adopted as usual.
  A release older than this command knows none of that: its skill merges the tag, git answers "Already up to date"
  or stops at the version line, and the way on is the command out of the newer tag. The command says so when it
  takes an install to such a release.
- **A copied Mind** (a download, or a repository of the customer's own) becomes git-fed with
  `git remote add framework <staging-url>` and `git fetch framework --tags`; the preflight reads the releases
  from that remote. The TRANSPLANT executor stays for a deployment that develops framework files of its own.

## Cross-references

- `.claude/skills/update-framework/SKILL.md` — the entry point for both shapes (§h)
- `core/scripts/framework-merge.sh` — the merge of the git-fed shape (§h)
- `.claude/rules/promotion-cycle.md` — the chain and the push/pull split
- `core/scripts/_framework_origin.py`, `core/scripts/check-framework-origin-writes.py` — § g's policy module and Gate 15
- `core/config/conventions/promotion-runbook.md` — the PUSH side
- `core/config/conventions/fleet-secret-provisioning.md` — the fleet token (C6)
- `core/config/conventions/cross-deployment-channel.md` — peer registry (C7)
- `.claude/rules/run-full-suite-after-deep-code.md` — the verify half of C4
- `.claude/rules/check-team-state-before-silent.md` — liveness semantics (C5)
- guard-097@ayoai-mind / guard-098@ayoai-mind — KERNEL is down-only (§a)
