# Mind-store writer census (g-115-12589 OUTCOME 3)

Measured 2026-10-17 (zc box 21305e03e6b030ba), alpha. Scope: every
`core/scripts/*.sh` whose write path reaches a Mind store (92 scripts with a
`rt_call POST` endpoint call, verified by `grep -l 'rt_call POST' *.sh`).

The guard (core/scripts/subagent-write-guard.{py,sh}) is wired into the TEN
canonical writer ENTRIES below. Every other writer is either a DELEGATOR
(execs into a guarded entry — the guard fires once, at the entry) or an
EXCEPTION with a stated reason. The no-transcription contract (guard-2676@ayoai-mind) is
preserved: the ten entries call the shared module; no script contains a copy
of the logic.

## GUARDED (10 canonical Mind-store write entries)

Each carries the identical guard block right after its PROJECT_ROOT resolve. The
call is skipped when the guard script is absent, so a sandbox copy or a
half-promoted tree fails OPEN (g-115-12750; pinned by
`test_hook_launched_writer_marks.py` group 4):

```
if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi
```

| Script | Store family |
|---|---|
| board-post.sh | board |
| aspirations-claim.sh | goals (claim) |
| aspirations-release.sh | goals (release) |
| aspirations-add-goal.sh | goals (add) |
| aspirations-update-goal.sh | goals (update) |
| goal-field-append.sh | goals (append) |
| reasoning-bank-add.sh | lessons (reasoning bank) |
| reasoning-bank-update-field.sh | lessons (reasoning bank) |
| guardrails-add.sh | lessons (guardrails) |
| guardrails-update-field.sh | lessons (guardrails) |

Five writers got the same guard block after this census was measured:
`aspirations-file-goalset.sh`, `goal-deferred-outcome-append.sh`, `goal-precondition-set.sh`,
`tree-add-child-node.sh` and `category-registry.sh` (the category registry, g-395-02).

The agent-side twins `agent-aspirations-add-goal.sh` and
`agent-aspirations-update-goal.sh` are covered: they `exec bash` their world
siblings with `--source agent`, so the guard fires at the sibling's entry.

## DELEGATORS (guarded transitively — the guard fires at the delegated entry)

- `agent-aspirations-*.sh` (9: add, add-goal, archive, complete,
  meta-update, read, retire, update, update-goal) — all `exec bash` a
  world-side sibling.
- `guardrails-increment.sh`, `reasoning-bank-increment.sh` — exec the
  update-field siblings.
- `aspirations-complete.sh`, `aspirations-complete-intent.sh`,
  `aspirations-complete-by.sh`, `aspirations-add.sh`,
  `aspirations-update.sh`, `aspirations-retire.sh`, `aspirations-archive.sh`,
  `aspirations-meta-update.sh`, `aspirations-clear-stale-claims.sh`,
  `aspirations-recover-recurring.sh`, `aspirations-rehome-recurring-backfill.sh`
  — exec the guarded claim/release/add/update-goal entries or each other.
- `runner-claim.sh`, `team-state-clear-body-row.sh`,
  `team-state-clear-in-flight.sh` — exec the guarded release/claim entries.
- `journal-update.sh` — execs journal-add.sh (store family: journal, see
  exception (d) below for why journal itself is unguarded).

## EXCEPTIONS (deliberately not guarded, with reason)

(a) **Non-Mind stores.** The guard's mandate is the Mind stores (board,
    claims, goals, lessons). These writers reach other stores and are out of
    scope by the goal text: experience-* (5), journal-add/merge (per-store
    append channels; the goal names board/claims/goals/lessons, and journal
    has its own append discipline), pipeline-* (7), wm-* (8: working memory
    is per-session agent state, not a Mind store), spark-questions-* (5),
    pattern-signatures-* (5), curriculum-evaluate/promote (2),
    strategy-apply (1), meta-* (7: meta/ strategies), skill-evaluate,
    skill-quality-score, skill-relations (3), evolution-log-append,
    meta-log-append (2), history-prune/restore (2).

(b) **Daemon-internal maintenance.** heartbeat-tick.sh,
    team-state-init/in-flight/update/retire (4), tree-propagate,
    tree-reconcile-capabilities, tree-update (3), owncloud-pull/flush (2) —
    run from daemon/cron contexts, which the guard ALLOWS by design (layer 2:
    non-harness context = allowed). Guarding them would add a refusal surface
    with zero measured threat (no subagent calls these), so they stay
    unguarded rather than carrying a marker that nothing checks.

(c) **Cross-world injection.** cross-world-inject-goal.sh writes a REMOTE
    world's aspirations file by direct file manipulation (a python block),
    because its target is another box's store — the daemon endpoint is
    local-world only. It is owner-reviewed by design ("the target world's
    human always reviews the injected work"). Not wired: the guard is a
    local-process predicate and cannot classify a remote write.

(d) **The board read path** (board-read.sh, board-triage.sh,
    board-segments-retain.py, board-citation-check.py,
    board-signal-classify.py) is not a writer — no mark needed.

## HOOK-LAUNCHED CALLS (g-115-12750) — the guard refuses them unless the call is marked

The guard's layer 2 reads the call's own environment: a harness marker
(`CLAUDECODE` or `ZAKCODE_SESSION`) without `MIND_SID` is a "subagent". A hook
subprocess has exactly that shape, on a Claude Code box as on a Zak-Code box,
because the guard's own `CLAUDECODE` marker covers it (the goal text called this
Zak-Code-specific; the measurement below refutes that).

Measured 2026-10-19 10:06:09-10:34:26 UTC, `uname -r`
6.8.0-142-generic, Claude Code harness (`CLAUDECODE` present, `ZAKCODE_SESSION`
absent). A /proc poller recorded environment-variable PRESENCE (names only) for
every descendant of the `claude` process: 12,289 samples. 2,181 hook-launcher
processes (comm `sh`, parent `claude`, `sh -c <hook command>`) across 47 scripts
(46 named in the hook events of `.claude/settings.json` plus the statusLine
command, which `.claude/settings.local.json` configures) all showed the same
profile: `CLAUDECODE` and `CLAUDE_PROJECT_DIR` present; `MIND_SID`,
`MIND_AGENT` and `ZAKCODE_SESSION` absent. Hook events sampled (scripts):
PreToolUse (30), PostToolUse (15), PreCompact (2), UserPromptSubmit (1),
SessionStart (1). SessionStart is the real `sessionstart-orchestrator.sh` process
tree (10 samples at 10:27:02-06, the SessionStart:compact of the measuring
session), same profile.

Positive control, same poller and window: 2,026 of the 2,066 samples that descend
from a Bash-tool shell carry `MIND_SID` (2,004 of them with `MIND_AGENT` and
without `CLAUDE_PROJECT_DIR`; the wrapper shell itself is excluded, because the
id is exported inside the command it evals), so the instrument can see the
variable and its absence on the hook launchers is real. The guard run under the
measured hook env exits 3; the same env plus `MIND_SID` exits 0.

The Stop hook, measured directly 2026-10-19 11:12:16-18 UTC (same host and kernel).
The poller caught no `stop-hook.sh` process outside the suite's own
`/tmp/pytest-of-root` fixture launches (30,852 samples to 11:01:08), so a second
instrument ran: a nested `claude -p` (Claude Code 2.1.287) started with `CLAUDECODE`,
`CLAUDE_PROJECT_DIR`, `MIND_SID`, `MIND_AGENT` and `ZAKCODE_SESSION` all removed from
its own environment, with a scratch probe registered as its SessionStart,
UserPromptSubmit and Stop hooks (`--setting-sources user --settings <scratch file>`, so
no project hook ran). All three hook subprocesses (parent chain `sh` <- `claude`)
showed `CLAUDECODE` and `CLAUDE_PROJECT_DIR` present and `MIND_SID`, `MIND_AGENT` and
`ZAKCODE_SESSION` absent. The nested process had `CLAUDECODE` unset, so its presence in
the hook is the harness's own doing: that is the positive control. The hook command
was the probe, not `stop-hook.sh`; the environment of a hook subprocess is built by the
harness, not by the script. This confirms what `stop-hook.sh:784-786` states ("MIND_SID
is NOT set in the hook environment (it is injected only into Bash tool calls)").

NOT measured: StopFailure and UserPromptExpansion, and any hook subprocess on a
Zak-Code box (the measured box has no `zakcode` binary; `which zakcode` is empty).

An unmarked hook-launched call to a guarded entry is refused (exit 3), and the
refusal is silent where it matters: the Stop-hook callers discard the exit code,
and a refused suppression breadcrumb (`notification_routing_gate.post_suppression_breadcrumb`
runs `board-post.sh` with no `env=`) makes `stop-reason-record.py` SEND the
notification it had decided to suppress.

The rule: a hook-launched call to a guarded entry carries its own mark,
`MIND_SID=<the hook's session id>` on THAT call. Never a global `export` in the
hook (every other child of the hook would see it) and never a made-up value (the
guard tests presence, so any value passes for any caller). The `env
${VAR:+"NAME=$VAR"} cmd` form passes the mark only when the id is non-empty.

| Hook | Call site | Mark |
|---|---|---|
| Stop | loop-exhaustion-fence.sh worker block -> `board-post.sh` | `MIND_SID="$HOOK_SID"` |
| Stop | loop-exhaustion-fence.sh worker block -> `stop-reason-record.py` (its breadcrumb inherits) | `MIND_SID="$HOOK_SID"` |
| Stop | recovery-yank-reverse.sh -> `board-post.sh` | `MIND_SID="$SID"` |
| SessionStart | recovery-gate.sh (2 sites) -> `stop-reason-record.py` | `env ${SESSION_ID:+"MIND_SID=$SESSION_ID"}` |
| SessionStart | sessionstart-orchestrator.sh -> housekeeping-tick.py `_add_goal` -> `aspirations-add-goal.sh` | the hook passes `HK_FILER_SID`; `_add_goal` maps it to `MIND_SID` for that one call |

Not a site, with the evidence:

- `reducer-self-fence.sh` -> `stop-reason-record.py` runs under `heartbeat-tick.sh`
  (`heartbeat-tick.sh:658`). The hook launchers of that tick (`bash-agent-inject.py`
  and `presence-tick.py`, both through `_shared_tick.spawn_detached`) set
  `env["MIND_AGENT"]` and `env["MIND_SID"]` on the Popen, so the recorder
  inherits a mark and needs none of its own.
- `owncloud_sync._post_conflict_alert` posts through `board-post.sh`, but it is
  reached only through `_update_conflict_streaks` <- `sweep()` <- `main()`'s
  non-`--file` path. The only hook script that invokes `owncloud_sync.py` is
  `owncloud-push-on-write.sh`, with `--file`, which returns `sync_file()` before
  `sweep()` is reached.
- `worker_execute.py` names `aspirations-claim.sh` as a `LifecycleDisposition`
  target: a registry entry, not a call.
- `recovery-yank-reverse.sh` also runs `stop-reason-record.py --clear`. `clear()`
  and every module-level function it reaches never touch `_send_notification`,
  `post_suppression_breadcrumb` or `record`, so no guarded entry is reached.

Census method: a static, executed-call-only call graph from the hook scripts named
in `.claude/settings.json` to the ten guarded entries, then each surviving site
vetted function by function (file-level reachability over-approximates). The three
sites the goal named were the positive control and were found. A call that assigns
a script path to a variable and passes it to a helper (`script_path = ...` then
`bash_cmd(script_path, ...)`) is invisible to a literal-path scan, so the scan must
track the assignment.

Pinned by `core/scripts/tests/test_hook_launched_writer_marks.py`: the guard's
18-case env matrix (15, plus three for a zakcode subagent that carries the parent's
MIND_SID and its own MIND_SUBAGENT_ID, g-115-14212), one case per call site
above, and a behavioural case that runs the real guard behind `_add_goal`.

## TEST-SUITE COLLISIONS (g-115-12750) — the guard met the suite before it landed

The first scoped run over the 24 files this change touched (`run-scoped-suite.sh
--changed`, `uname -r` 6.8.0-142-generic, harness markers present in the
runner's env) returned `VERDICT: FAIL`: 322 test files selected (18.05% of the
corpus), 0 unmapped files, 788.6 s, 157 failures in 23 files. A text census of the
157 failure blocks in the raw log: 74 carry the guard's `REFUSED` line, 53 carry
`subagent-write-guard.sh: No such file or directory`, 30 carry neither (their
assertions read rc 3 where the test expected 0, 1 or 2).

Three collisions, three fixes:

| Class | What collided | Fix |
|---|---|---|
| A | Both conftests scrub `MIND_SID` (the forked-Body identity scrub, g-115-11509) and leave `CLAUDECODE` / `ZAKCODE_SESSION` in place. Every wrapper a test launches on a harness box therefore reads as an unmarked harness writer and exits 3. | `identify()` returns `non-harness` while `PYTEST_CURRENT_TEST` is set. Layer 2 only: the layer-1 role marker (`MIND_SUBAGENT_ROLE=researcher`) still refuses under pytest. Precedent for a test-aware production gate: the rt_spawn refusal and `daemon_scrub_inherited_env`. |
| B | Tests copy one wrapper into a tmp sandbox with no `subagent-write-guard.sh` beside it, and the fail-closed guard line (`if ! bash guard.sh ...`) exits 3 on the missing script. A half-promoted tree fails the same way. | The guard line in all ten wrappers is `[ -f guard.sh ] && ! bash guard.sh ...`: an absent guard script fails OPEN, the posture the guard already takes on an identification error. |
| C | The shim ended in `exec py -3`, which the repo lint `test_no_bare_py3_in_scripts` refuses (a bare `py -3` does not exist on a POSIX box). | The shim uses the repo launcher idiom (`_python_launcher.sh` / `rt_python_launcher`), falls back to `python3` when the helper is absent, and still fails OPEN when no interpreter exists. |

Pinned by group 4 of `test_hook_launched_writer_marks.py`
(`test_a_guarded_wrapper_refuses_an_unmarked_harness_call`,
`test_a_guarded_wrapper_fails_open_when_the_guard_script_is_absent` and
`test_the_guard_line_tests_for_the_guard_script_before_calling_it`, each over the ten
wrappers) and by the two `PYTEST_MATRIX` cases of the env matrix
(`pytest-run-is-a-fixture-not-a-subagent`, `pytest-run-keeps-the-layer-1-role-marker`).

Lesson for the next guard of this shape: run the scoped suite from a runner whose env
carries the harness marker BEFORE the merge, not after. The guard's own tests ran green
in a marker-free env, and the collisions only exist where the marker is present.

## What this census does NOT cover

Direct `curl`/HTTP calls to the daemon endpoints bypass the wrapper guard by
construction — the same standing limit every wrapper-level gate in this repo
has (guard-742@ayoai-mind/guard-554@ayoai-mind: "a wrapper-side gate is bypassable by any direct
endpoint POST"). The daemon endpoint is the enforcement layer for that class;
this guard closes the MEASURED threat (a subagent's own Bash process drifting
into the wrappers), not that one.
