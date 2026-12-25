#!/usr/bin/env bash
# mind-api-code-changed.sh — SINGLE-SOURCE predicate: did the daemon's code
# surface change between <BASE> and HEAD?
#
# The runtime daemon (`python -m mind_api.src`) loads these files into its
# long-lived process:
#   1. everything under mind_api/src/**     (the daemon package itself)
#   2. core/scripts/_*.py                 (underscore-prefixed shared modules
#                                          it imports)
#   3. specific NON-underscore core/scripts modules imported via the sys.path
#                                          insert (file_locks.py et al. prepend
#                                          core/scripts onto sys.path):
#                                            core/scripts/gates/**  (gate evaluators)
#                                            core/scripts/storage_backend.py
#                                            core/scripts/owncloud_backend.py
#                                            core/scripts/coordination_merge.py
#                                            core/scripts/owncloud_sync.py
#                                            core/scripts/owncloud_sweep_owner.py
#                                            core/scripts/retrieve.py
#                                            core/scripts/tree_idf.py
#                                            core/scripts/trigger_firings.py
#                                            core/scripts/experience.py   (see NOTE)
#                                            core/scripts/tree.py
#                                            core/scripts/tree_match.py
#                                            core/scripts/predicate.py
#                                            core/scripts/aspirations.py
#                                            core/scripts/peer_surface.py
#                                            core/scripts/git_ref_claim.py
#                                            core/scripts/liveness_check.py
#                                            core/scripts/grant_use.py
#                                            core/scripts/body_diary_carrier.py
#                                            core/scripts/knowledge_projection.py
#                                            core/scripts/peer_board_post.py
#                                            core/scripts/outbound_data_class.py
#                                            core/scripts/env.py
#                                            core/scripts/goal_id_patterns.py
#                                            core/scripts/intake_pressure.py
#                                            core/scripts/context_reads.py
#                                            core/scripts/lock_lease.py
#                                            core/scripts/tree_lock.py
#                                            core/scripts/owner_pii_store_gate.py
#                                            core/scripts/wm_temp_hygiene.py
#                                            core/scripts/hook_helpers.py
#                                            core/scripts/embedded-block-extraction-gate.py
#                                            core/scripts/gradle-tests-gate.py
#                                            core/scripts/mutation-proof-hand-roll-gate.py
#                                            core/scripts/silent-zero-gate.py
#                                            core/scripts/trailing-echo-exit-gate.py
#                                            core/scripts/tree-yaml-validate-gate.py
#                                            core/scripts/marker-placement-gate.py
#                                            core/scripts/rule-vs-convention-gate.py
#                                            core/scripts/session-manifest-write-gate-hook.py
#                                            core/scripts/session-manifest-write-gate.py
#                                            core/scripts/bash-path-resolution-hook.py
#                                            core/scripts/post-recovery-edit-gate.py
#                                            core/scripts/_resolve_agent_from_sid.py
#                                            core/scripts/booked_run.py
#                                            core/scripts/reducer_selection_policy.py
#                                            core/scripts/turn_open.py
#                                            core/scripts/generation_phase_gate.py
#                                            core/scripts/board.py
#                                            core/scripts/body_manners.py
#                                            core/scripts/standing_subject.py
#
#      standing_subject.py added 2026-12-24 (): body_manners imports it for the one question before a home's
#      standing goal closes. The daemon never reaches that function; the test counts every import.
#
#      body_manners.py added 2026-12-23 (). core/scripts/gates/intake_route.py, which the pathspec covers as a gate,
#      imports it to ask whether this Mind has a body, so the daemon holds it in-process while its own path was not in the
#      pathspec. Another instance of guard-7548's shape; test_daemon_import_surface.py was red on it in the scoped run.
#
#      generation_phase_gate.py + board.py added 2026-12-21 ( item 2). peer_surface.py, which is in the list,
#      imports DEFAULT_ACTIONABLE_TYPES from the first at module top (since bfdd809238), and the first imports board inside
#      a function (since 09e476dc1e), so the daemon can hold both while neither path was in the pathspec. The next
#      instance of guard-7548@ayoai-mind's shape; test_daemon_import_surface.py was red on it from 2026-12-18.
#
#      turn_open.py added 2026-12-15 (bravo; the import landed with ). mind_api/src/endpoints/aspirations_write.py
#      imports its open-merge-TURN recogniser at module top for claim()'s early admission, so the daemon holds it
#      in-process while its own path was not in the pathspec. A commit touching ONLY turn_open.py would have diffed
#      clean, post-commit would have skipped the restart, and the daemon would have kept admitting or refusing early
#      claims by the OLD rule. Found red by test_daemon_import_surface.py in a full-suite run three hours after the
#      import landed. Another instance of guard-7548@ayoai-mind's shape.
#
#      reducer_selection_policy.py added 2026-12-09 (, worker Body alpha). mind_api/src/endpoints/aspirations_write.py
#      imports it at module top for the selector's own not-due hold reader, which update_goal asks when a defer is
#      cleared, so the daemon holds it in-process while its own path was not in the pathspec. A commit touching ONLY
#      reducer_selection_policy.py would have diffed clean, post-commit would have skipped the restart, and the daemon
#      would have kept ending (or leaving) not-due holds by the OLD rules. Caught by test_daemon_import_surface.py in
#      the scoped run that landed the import. Another instance of guard-7548's shape.
#
#      booked_run.py added 2026-12-02 (, worker Body alpha). _owner_cite.py, which the daemon loads for the
#      P7 owner-cite check, imports it inside two of its functions, so the daemon holds it in-process while its own path
#      was not in the pathspec. A commit touching ONLY booked_run.py would have diffed clean, post-commit would have
#      skipped the restart, and the daemon would have kept judging booking cites with the OLD code. Caught by
#      test_daemon_import_surface.py (guard-7548's shape).
#
#      _recurring_due.py and pull_signal_producer.py added 2026-11-28 (): claim() imports the
#      due rule inside the request, and the rule imports the pull-signal predicate.
#
#      hook_helpers.py and the five gate scripts added 2026-11-29 (, worker Body alpha).
#      mind_api/src/endpoints/hooks_eval.py loads these gates BY PATH (a hyphenated name has no import
#      statement) and calls their evaluate(), so the daemon holds them in-process; each imports
#      hook_helpers. The AST pin cannot see a by-path load, so test_hook_eval_gates.py pins these lines.
#                                            core/scripts/_recurring_due.py
#                                            core/scripts/pull_signal_producer.py
#
#      _recurring_due.py and pull_signal_producer.py added 2026-11-28 (): claim() imports the
#      due rule inside the request, and the rule imports the pull-signal predicate.
#
#      wm_temp_hygiene.py added 2026-11-25 (, worker Body alpha). The working-memory temp
#      hygiene module: mind_api/src/endpoints/wm_write.py imports it at module top, for the creator and
#      done rows at its mkstemp site, so the daemon holds it in-process while its own path was not in
#      the pathspec. A commit touching ONLY wm_temp_hygiene.py would have diffed clean, post-commit would
#      have skipped the restart, and the daemon would have kept writing creator rows under the OLD row
#      shape. Caught by test_daemon_import_surface.py run directly: the scoped run did NOT select it
#      (the selection keys on the changed files' names and the pin names none of them). Another instance
#      of guard-7548's shape.
#
#      owner_pii_store_gate.py added 2026-11-24 (, worker Body alpha; the module landed with
#      ). The owner-PII refusal at the authored-store write chokepoint: core/scripts/_fileops.py
#      (matched by 'core/scripts/_*.py') imports it inside the write path and mind_api/src/server.py imports
#      its refusal type, so the daemon holds it in-process while its own path was not in the pathspec. A
#      commit touching ONLY owner_pii_store_gate.py would have diffed clean, post-commit would have skipped
#      the restart, and the daemon would have kept the OLD refusal rules. Caught by
#      test_daemon_import_surface.py in the scoped run of , on a tree where the module was already
#      in HEAD (added in e34ecf0c21). Another instance of guard-7548's shape.
#
#      owncloud_sweep_owner.py added 2026-11-11 (, worker Body alpha). The per-root
#      sweep-owner gate: the daemon's own-cloud sync thread (mind_api/src/__main__.py,
#      _start_owncloud_sync_thread) imports it inside the thread, so the daemon holds it in-process
#      while its own path was not in the pathspec. A commit touching ONLY owncloud_sweep_owner.py
#      would have diffed clean, post-commit would have skipped the restart, and the daemon would
#      have kept the OLD ownership rules (liveness, TTL, fail-open) on every root it sweeps. Caught
#      by test_daemon_import_surface.py in the scoped run that landed the wiring. The twelfth
#      instance of guard-7548's shape.
#
#      tree_lock.py added 2026-11-07 (, found by the release cut's scoped run and its
#      A/B against the previous tag). _spawn_failures.py (matched by 'core/scripts/_*.py') imports
#      it inside a function (_parent_alive), and core/scripts/gates/uncommitted_work.py
#      and core/scripts/gates/goal_duplication.py import _spawn_failures at module top, so the
#      daemon holds tree_lock in-process through the gate evaluators while its own path was not in
#      the pathspec. A commit touching ONLY tree_lock.py would have diffed clean, post-commit would
#      have skipped the restart, and the daemon would have kept the old process-liveness probe.
#      test_daemon_import_surface.py was red on it at HEAD from the day the import landed
#      (e5ae9ca0d2, 2026-11-06) and green at the v2.12.113 tag. The eleventh instance of
#      guard-7548's shape.
#
#      lock_lease.py added 2026-10-31 (, worker Body alpha). The own-cloud lock
#      lease: owncloud_backend.py imports it at module top, so the daemon holds it in-process
#      while its own path was not in the pathspec. A commit touching ONLY lock_lease.py would
#      have diffed clean, post-commit skipped the restart, and the daemon kept serving the OLD
#      renewal rules (cap, owner check, error handling) under every lock it takes. Caught by
#      test_daemon_import_surface.py in the scoped run that landed the wiring. The tenth
#      instance of guard-7548's shape.
#
#      context_reads.py added 2026-10-30 ( u22). The context-read engine the CLI
#      context-reads.py delegates to since u21; mind_api/src/endpoints/hooks_eval.py imports it inside
#      the context-reads-record handler, so the daemon holds it in-process while its own path was not
#      in the pathspec. A commit touching ONLY context_reads.py would have diffed clean, post-commit
#      would have skipped the restart, and the daemon would have kept recording reads with the OLD
#      scope rules. Caught by test_daemon_import_surface.py in the scoped run that landed the import.
#      The ninth instance of guard-7548's shape.
#
#      intake_pressure.py added 2026-10-30 (, fixed inside the  release
#      cut). mind_api/src/endpoints/aspirations_write.py imports gates.intake_route at module
#      top and core/scripts/gates/intake_route.py imports intake_pressure at module top, so the
#      daemon holds the module in-process through the gate evaluators while its own path was not
#      in the pathspec. A commit touching ONLY intake_pressure.py diffed clean, post-commit
#      skipped the restart, and the daemon kept serving the OLD parking thresholds and burn
#      meter. test_daemon_import_surface.py was red on it at HEAD from the day the module landed
#      (1e97754429, 2026-10-28) and the deployment-shaped A/B of the next cut read it as a new
#      red against the previous tag. The eighth instance of guard-7548's shape.
#
#      goal_id_patterns.py added 2026-10-13 (, worker Body alpha). The
#      shared goal-id pattern module: mind_api/src/endpoints/aspirations_write.py
#      and mind_api/src/endpoints/experience_write.py import it at module top, so
#      the daemon holds it in-process while its own path was not in the pathspec.
#      A commit touching ONLY goal_id_patterns.py would have diffed clean,
#      post-commit skipped the restart, and the daemon kept serving the OLD goal-id
#      grammar — the exact generation-brake shape this goal exists to stop (a stale
#      copy of the SEQUENCE fragment is where a bound comes back). Caught by
#      test_daemon_import_surface.py in the scoped run that landed the wiring. The
#      seventh instance of guard-7548's shape.
#
#      grant_use.py added 2026-10-31 (, worker Body alpha). The grant-use
#      receipt ledger: core/scripts/gates/capability.py, which is in the pathspec,
#      imports it inside _receipt_grant_citations, so the daemon holds it in-process
#      while its own path was not in the pathspec. A commit touching ONLY grant_use.py
#      would have diffed clean, post-commit skipped the restart, and the daemon kept
#      writing receipts with the old row shape. Caught by test_daemon_import_surface.py
#      in the full run that closed the goal, not by the goal's own tests or the scoped
#      run. Another instance of guard-7548's shape.
#
#      peer_surface.py added 2026-08-14 (): board_write.py's post
#      handler now imports suspected_routing_tags from it for the routing-tag
#      advisory, which puts it in the daemon's import surface. Caught by
#      test_daemon_import_surface.py in the same run that introduced the
#      import — without this entry a commit touching ONLY peer_surface.py
#      would diff clean, post-commit would skip the restart, and the daemon
#      would serve the old matcher.
#
#      liveness_check.py added 2026-09-05 (, reducer carrier drain on
#      a fleet box). Same shape as peer_surface above and found the same way:
#      core/scripts/gates/reallocation_exempt.py does `import liveness_check
#      as _lc`, and core/scripts/gates IS in the pathspec — so the GATE triggers a
#      restart while the module it imports does not. A commit touching ONLY
#      liveness_check.py therefore diffs clean, post-commit skips the restart, and
#      the daemon keeps serving the OLD partner-liveness verdicts that
#      check-team-state-before-silent.md depends on. Surfaced by
#      test_daemon_import_surface.py as an UNOWNED red during an unrelated merge.
#
#      body_diary_carrier.py added 2026-09-30 (, reducer carrier drain on
#      a fleet box). It arrived with worker carrier 7659f585 ():
#      _fleet_diary.py (matched by 'core/scripts/_*.py') lazily imports it, and
#      mind_api/src/endpoints/skill_discovery.py lazily imports _fleet_diary, so
#      the module is in the daemon's surface while its own path was not. Caught by
#      test_daemon_import_surface.py in the scoped run that consumed the carrier.
#
#      knowledge_projection.py added 2026-10-03 ( u3b, found by the scoped suite run for
#      the guardrail erase). coordination_merge.py, which is in the list, imports it at module top
#      since c621d7cac1 (u7a: the two stamps the pipeline merge orders a forget and an undo by, and
#      the statement-field table), so the daemon holds it in-process while its own path was not in
#      the pathspec. A commit touching ONLY knowledge_projection.py diffed clean, post-commit
#      skipped the restart, and the daemon would keep ordering forgets by the old stamps. The fifth
#      instance of guard-7548's shape. test_daemon_import_surface.py was red on it at HEAD (run on a
#      `git archive HEAD` export, 2026-10-03), unnoticed since u7a because that unit ran its own
#      suites and not this pin.
#
#      peer_board_post.py + outbound_data_class.py + env.py added 2026-10-07 (, found by a
#      scoped delta run before the next release cut, desktop-host). peer_surface.py, which is in
#      the list, imports peer_board_post inside a function (check_local_copies) since df44ec5270
#      (); peer_board_post.py:151 imports outbound_data_class at module top, and
#      outbound_data_class.py:294 imports env inside a function, so all three are held in-process
#      through mind_api/src/endpoints/board_write.py while none of their own paths was in the
#      pathspec. A commit touching ONLY one of them diffed clean, post-commit skipped the restart,
#      and the daemon would keep running the old copy. The sixth instance of guard-7548's shape.
#      test_daemon_import_surface.py was red on it at HEAD 10fbbf96d9 and green at the v2.12.94 tag;
#      's own run named test_peer_board_post.py and test_peer_surface.py, not this pin.
#
#      predicate.py + aspirations.py added 2026-08-08 (, reducer pass on
#      a fleet box, uname -r 6.8.0-136-generic). Both entered the daemon surface
#      via 's own commit 0a0b81427, which created
#      core/scripts/gates/check_schema.py — the only `import predicate` that REACHES
#      THE DAEMON, via mind_api/src/endpoints/aspirations_write.py
#      (`from gates.check_schema import evaluate`). This line read "the ONLY non-test
#      `import predicate` in core/scripts + mind_api" until 2026-08-09; measured
#      (alpha, uname -r 6.8.0-136-generic) that is FALSE —
#      recurring-precondition-sweep.py, verify-check-eval.py,
#      precondition-defer-recheck.py and recurring-starvation-check.py all import it.
#      None of the four is reachable from mind_api/src, so the DAEMON-scoped claim
#      holds and the worker-inference correction at the end of this block still
#      stands. Stated imprecisely, though, a reader who greps finds FIVE importers
#      and mistrusts the block that depends on there being one. The gate reads
#      predicate.PREDICATE_TYPES and parses its `reason=` literals, so a commit
#      touching ONLY predicate.py diffed CLEAN, post-commit skipped the restart, and
#      the daemon would keep validating filings against a STALE type list —
#      refusing checks that had just become valid.
#
#      That is not hypothetical: sibling goal  ships exactly such a
#      commit (TYPE_ALIASES + the new not_machine_checkable type, both in
#      predicate.py alone). The two goals shipped a day apart into the same daemon.
#
#      The worker pass judged this red "NOT mine" after removing check_schema.py and
#      seeing the same ['aspirations','predicate'] list. That inference does not
#      hold — with the only importer deleted, `predicate` cannot be in the surface,
#      so the removal probe was measuring something other than it claimed. Recorded
#      because "I removed my change and the failure persisted" is otherwise a
#      strong-looking exoneration (guard-1448 solo-rerun discipline says re-run the
#      FILE; it does not license inferring the CAUSE from an unchanged failure list).
#
#      This list is NOT hand-maintained guesswork — it is COMPUTED and pinned.
#      core/scripts/tests/test_daemon_import_surface.py recomputes the daemon's
#      real core/scripts import surface and FAILS if any member is unmatched by
#      the pathspec below. Adding an import to daemon code without adding it here
#      now breaks a test instead of silently serving stale code. Run that test
#      after ANY new import in mind_api/src or in a module it loads.
#
#      The 5 modules added 2026-07-14 () were ALL missing while being
#      loaded. A grep of top-of-file imports does NOT find them and that is
#      exactly how the gap survived — most are lazy in-function imports:
#        coordination_merge <- owncloud_backend.py (LAZY; owns _merge_goals +
#                              the concurrent-mint re-key -> a stale daemon copy
#                              silently serves OLD merge semantics)
#        owncloud_sync      <- mind_api/src/endpoints/admin.py +
#                              __main__.py + owncloud_backend.py (LAZY)
#        retrieve           <- mind_api/src/endpoints/retrieve.py:68 (EAGER!) —
#                              the retrieval ENGINE was never in the pathspec, so
#                              every commit to it since the daemon-only cutover
#                              skipped the restart and the daemon served a stale
#                              retrieve.py
#        trigger_firings    <- core/scripts/retrieve.py:82 (eager, via retrieve)
#        tree_idf           <- retrieve.py + tree_match.py (LAZY)
#
#      Added 2026-08-20 ( — near-dup refusal at store append):
#        store_dupe_warn    <- mind_api/src/endpoints/store.py _near_dup_verdict
#                              (LAZY, in-function) — owns the refuse_threshold
#                              config; a stale daemon copy silently serves OLD
#                              thresholds against the live corpus
#        mdl_gate           <- store_dupe_warn.refuse_check (LAZY) — the
#                              tokenize/jaccard/nearest primitives the verdict
#                              is computed with
#
#      NOTE on experience.py: it is in the pathspec but is NOT in the computed
#      surface — mind_api/src/store_registry.py says "Do NOT `from experience
#      import` — daemon-import-unsafe", and nothing under mind_api/src imports it
#      (the daemon's experience endpoint reimplements via _jsonl_common). It is
#      therefore OVER-INCLUSIVE: touching it forces a restart the daemon does not
#      need ("pure churn"). Left in deliberately — removing an entry moves AWAY
#      from the fail-toward-restart guarantee and deserves its own goal, not a
#      drive-by delete. The test allowlists it as a known over-inclusion.
#      owncloud_backend.py added 2026-07-14 (). It was MISSING while
#      being TRANSITIVELY loaded: storage_backend.py (in the list) instantiates
#      OwnCloudBackend.from_env() at import-use, so the daemon holds this module
#      in-process. A commit touching ONLY owncloud_backend.py therefore diffed
#      CLEAN against this pathspec -> post-commit skipped the restart -> the
#      daemon kept serving the OLD storage backend (stale _put / fence /
#      _overwrite_decision / root-map). That is precisely the "never serve stale
#      daemon code" guarantee this predicate exists to uphold (rb-711, rb-936,
#      guard-559). NOTE the same transitive-load question is OPEN for
#      coordination_merge.py and owncloud_sync.py (both lazily imported INSIDE
#      owncloud_backend functions, so they land in the daemon process at first
#      use) — audited under a follow-up goal, not assumed here.
#                                          The `_` prefix is NOT the boundary —
#                                          these non-underscore modules are
#                                          loaded too. Audited 2026-05-31 against
#                                          the E402/sys.path-resolved import set
#                                          in mind_api/src. If the daemon's
#                                          import surface changes, update BOTH
#                                          this list AND the pathspec below.
#
# A commit that touches only docs, world/, meta/, an agent dir, a *.sh
# wrapper, or a standalone (NON-imported) CLI cannot change daemon behaviour —
# the running process is still current. Recycling it then is pure churn.
#
# Three callers share THIS one predicate (do NOT inline the pathspec into
# any — the boundary lives here and only here):
#   - core/githooks/post-commit             BASE = HEAD~1
#       restart-on-commit trigger (recycle only when the commit touched
#       daemon code).
#   - core/githooks/post-merge              BASE = ORIG_HEAD
#       restart-on-merge trigger (merges bypass post-commit; ORIG_HEAD is the
#       pre-merge HEAD, so the FULL merged range — including fast-forwards
#       that move HEAD by N commits with no merge commit — is diffed, which
#       HEAD~1 would miss). .
#   - core/scripts/_runtime.sh rt_check_staleness   BASE = daemon's running
#       /v1/admin/health git_head_sha
#       narrows the  stale-code auto-restart so a docs/world-only
#       commit no longer warns-and-recycles a daemon whose code is current.
#
# Contract:
#   $1 = BASE ref (any git-resolvable commit-ish — a full SHA or HEAD~1)
#   exit 0  → daemon code surface changed in BASE..HEAD (restart warranted)
#   exit 1  → no daemon-surface change (the running daemon is current)
#
# Fail-toward-restart: ANY git error (missing/un-resolvable BASE, not a
# repo, first-commit HEAD~1, GC'd SHA) exits 0. The correctness guarantee
# is "never serve stale daemon code"; a spurious restart is cheap, a missed
# restart serves stale routes/resolvers (rb-711, rb-936, guard-559). When
# we cannot PROVE "unchanged", we restart.

set -uo pipefail

# THE DAEMON-CODE PATHSPEC. Hoisted into an array 2026-08-29 () so a
# NON-GIT consumer can read the boundary without re-listing it: see
# --print-pathspec below. The list itself is unchanged and still lives here and
# only here. The single quotes on `_*.py` are load-bearing exactly as before --
# they stop the SHELL from glob-expanding it at array-construction time, so git
# receives the literal pathspec and does its own match.
DAEMON_PATHSPEC=(
    mind_api/src
    'core/scripts/_*.py'
    core/scripts/gates
    core/scripts/storage_backend.py
    core/scripts/owncloud_backend.py
    core/scripts/coordination_merge.py
    core/scripts/owncloud_sync.py
    core/scripts/owncloud_sweep_owner.py
    core/scripts/retrieve.py
    core/scripts/tree_idf.py
    core/scripts/trigger_firings.py
    core/scripts/store_dupe_warn.py
    core/scripts/mdl_gate.py
    core/scripts/experience.py
    core/scripts/tree.py
    core/scripts/tree_match.py
    core/scripts/predicate.py
    core/scripts/aspirations.py
    core/scripts/peer_surface.py
    core/scripts/git_ref_claim.py
    core/scripts/liveness_check.py
    core/scripts/grant_use.py
    core/scripts/body_diary_carrier.py
    core/scripts/knowledge_projection.py
    core/scripts/peer_board_post.py
    core/scripts/outbound_data_class.py
    core/scripts/env.py
    core/scripts/goal_id_patterns.py
    core/scripts/intake_pressure.py
    core/scripts/context_reads.py
    core/scripts/lock_lease.py
    core/scripts/tree_lock.py
    core/scripts/owner_pii_store_gate.py
    core/scripts/wm_temp_hygiene.py
    core/scripts/hook_helpers.py
    core/scripts/embedded-block-extraction-gate.py
    core/scripts/gradle-tests-gate.py
    core/scripts/mutation-proof-hand-roll-gate.py
    core/scripts/silent-zero-gate.py
    core/scripts/trailing-echo-exit-gate.py
    core/scripts/tree-yaml-validate-gate.py
    core/scripts/marker-placement-gate.py
    core/scripts/rule-vs-convention-gate.py
    core/scripts/session-manifest-write-gate-hook.py
    core/scripts/session-manifest-write-gate.py
    core/scripts/bash-path-resolution-hook.py
    core/scripts/_path_roots.py
    core/scripts/post-recovery-edit-gate.py
    core/scripts/_resolve_agent_from_sid.py
    # claim() imports the due rule, which imports the pull-signal predicate ()
    core/scripts/_recurring_due.py
    core/scripts/pull_signal_producer.py
    # the P7 owner-cite check imports it inside two functions of _owner_cite.py ()
    core/scripts/booked_run.py
    # update_goal reads the selector's not-due hold through it to end the hold on a defer clear ()
    core/scripts/reducer_selection_policy.py
    # claim() admits an early recurring claim whose merge TURN is open through it, imported at module top ()
    core/scripts/turn_open.py
    # peer_surface.py imports the first at module top; the first imports board inside a function ()
    core/scripts/generation_phase_gate.py
    core/scripts/board.py
    # the intake gate asks it whether this Mind has a body ()
    core/scripts/body_manners.py
    core/scripts/standing_subject.py
)

# --print-pathspec: emit the boundary, one entry per line, exit 0. For consumers
# that need the SURFACE rather than the BASE..HEAD verdict -- currently
# core/scripts/full-suite-recommender.py, which must warn about an UNCOMMITTED
# daemon-surface edit and so cannot use the commit-range predicate below.
#
# HANDLED BEFORE THE BASE PARSING ON PURPOSE. argv[1] is otherwise taken as a
# BASE ref; an unrecognised flag would fail rev-parse and `exit 0` SILENTLY,
# which is this script's fail-toward-restart path and is indistinguishable from
# a real "surface changed" answer (rb-538 -- multi-layer arg parsers silently
# drop unknown flags; verify the claim at the parser, not at the docs).
#
# Callers MUST capture stdout alone and must NOT fold in stderr: this is a
# payload another program parses (guard-1963).
if [ "${1:-}" = "--print-pathspec" ]; then
    printf '%s\n' "${DAEMON_PATHSPEC[@]}"
    exit 0
fi

BASE="${1:-}"
if [ -z "$BASE" ]; then
    # No base to diff against → cannot prove "unchanged" → fail toward restart.
    exit 0
fi

# Derive PROJECT_ROOT inline — this predicate needs ONLY the repo root,
# never WORLD/META/AGENT_DIR. Sourcing _paths.sh would also run its
# Windows-shell-auto-detect block (cygpath + uname + command -v subprocess
# chain) and Python-shim setup — ~2 seconds on Windows, paid SYNCHRONOUSLY
# by the post-commit hook before its detached spawn fires. Inline derivation
# is one subshell (~50 ms). The structural assumption (this script lives at
# <repo>/core/scripts/) is the SAME assumption _paths.sh makes; both encode
# it identically with `..` traversals — neither is "more authoritative."
# CRITICAL — TWO `..`s. dirname($0)=core/scripts, /..=core, /../..=<repo>.
# One `..` would give CORE_ROOT, not PROJECT_ROOT, and `git -C <core>` would
# still work (it walks up to find .git) but the pathspec `mind_api/src` would
# resolve relative to the WRONG cwd in some git versions. Don't shorten it.
PROJECT_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# git.exe needs a native path (). post-commit and post-merge run with
# MSYS_NO_PATHCONV=1 inherited from iteration-close.sh (_platform.sh), so MSYS
# no longer rewrites the /c/... pwd form, `git -C` answers "not a git
# repository", and the fail-toward-restart exit below recycled the daemon after
# every Windows loop commit. One cygpath call; none off Windows.
if command -v cygpath >/dev/null 2>&1; then
    PROJECT_ROOT="$(cygpath -m "$PROJECT_ROOT")"
fi
GIT=(git -C "$PROJECT_ROOT")

# Resolve BASE to a commit. A bad/unknown/absent ref must fail TOWARD
# restart, never be silently treated as "unchanged".
"${GIT[@]}" rev-parse --verify --quiet "${BASE}^{commit}" >/dev/null 2>&1 || exit 0

# CRITICAL — the pathspec below IS the daemon-code boundary and the single
# source of truth for it. The single-quotes are load-bearing: they stop the
# SHELL from glob-expanding `_*.py` so git receives the literal pathspec and
# does its own match. Do NOT inline this list into the post-commit hook or
# into _runtime.sh — both must call this script so the boundary stays in one
# place. Changing the daemon's import surface? Change this pathspec AND the
# import-surface list in the header comment above (keep the two in sync).
# B1: retry transient git-lock contention before failing toward restart.
# A concurrent agent commit (or the operator's) briefly holds .git/index.lock
# or a ref lock; the bare `|| exit 0` below used to treat that transient error
# as "cannot prove unchanged -> restart", producing the soak's spurious
# "pure fail-open" daemon recycles. We retry ONLY transient lock errors; any
# other error, or a transient one that persists past the retries, still exits
# 0 (fail toward restart — never serve stale code). Hot path: first try
# succeeds, zero added latency. stderr is folded into the capture to classify
# the error: on rc=0 the capture is the file list (stderr empty); on rc!=0 it
# is the error text (git diff fails before listing any file).
changed=""
_diff_rc=1
for _attempt in 1 2 3; do
    _out="$("${GIT[@]}" diff --name-only "$BASE" HEAD -- \
        "${DAEMON_PATHSPEC[@]}" \
        2>&1)"
    _diff_rc=$?
    if [ "$_diff_rc" -eq 0 ]; then
        changed="$_out"
        break
    fi
    case "$_out" in
        *index.lock*|*"cannot lock"*|*"Unable to create"*|*"nother git process"*)
            sleep 0.2 ;;          # transient lock — retry
        *)
            break ;;              # non-transient error — fail toward restart now
    esac
done
[ "$_diff_rc" -eq 0 ] || exit 0   # error (incl. exhausted transient retries) -> fail toward restart

if [ -n "$changed" ]; then
    exit 0   # daemon code surface changed → restart warranted
fi
exit 1       # no daemon-surface change → running daemon is current
