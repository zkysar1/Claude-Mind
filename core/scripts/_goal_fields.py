"""Canonical goal-record field names — the ONE source of truth for the
update-goal allowlist (g-115-6573).

WHY THIS MODULE EXISTS. `aspirations-update-goal.sh <goal> <field> <value>`
accepted ANY field name and silently created it on the shared goal record, so
one keystroke slip became a permanent schema mutation on a store the whole
fleet reads. The damage is SELF-CONCEALING: every consumer that reads a goal by
field name (goal-selector scoring, the reclaim lanes, the sweeps, the daemon
compose) ignores the stray twin, so the write LOOKS accepted and has no effect.
Measured cost already on the record: a `precondition_unmet` FIELD (that string
is a defer_reason PREFIX, not a field) on a goal whose author believed it had
been deferred — the goal was never deferred, and nothing said so.

IMPORTED BY BOTH WRITE PATHS ON PURPOSE. `core/scripts/aspirations.py`
(cmd_update_goal) and `mind_api/src/endpoints/aspirations_write.py`
(update_goal) both import from here. The daemon is the LIVE path — wrappers are
daemon-only — so a copy hand-typed into one of them would drift silently and
the CLI-side list would look correct while changing nothing at runtime
(guard-742/547 class). One list, two importers, no twin.

HOW THE SET WAS DERIVED (2026-08-18, alpha). Census over every live goal
in all statuses via `aspirations-query.sh --goal-status <s> --full`:
2,791 goals, 147 distinct top-level keys. The allowlist is
EVERY OBSERVED KEY MINUS the 27 positively-identified strays below — a
deliberately generous boundary, because a false refusal on a shared write path
breaks live work for the whole fleet, while a missing refusal costs one stray
that the migration pass cleans up. Rarity alone was NOT used to classify: some
rare fields are legitimate and documented (`deliverable_file` is on 2 goals).
Each stray earned its place by evidence — zero quoted-key references anywhere
in core/, mind_api/ or .claude/, AND zero mentions in
core/config/conventions/goal-schemas.md (predicate positive-controlled against
known-documented fields before it was trusted).

RULE OF THUMB FOR EXTENDING (mirrors GUARD_KNOWN_FIELDS in reasoning-bank.py):
a field earns a spot ONLY if (a) an active writer sets it, or (b) it is a core
schema element documented in goal-schemas.md. Add it here with a citation, in
the same change that ships the writer — never as a drive-by.
"""
from __future__ import annotations

import json
import sys

# Every field name legitimately present on a goal record. Sorted; the trailing
# comment on each line is the number of live goals carrying it at derivation
# time, which is evidence of use rather than a constraint.
GOAL_KNOWN_FIELDS = frozenset({
    'abstained_at',                      # 17
    'abstained_by',                      # 18
    'achievedCount',                     # 92
    'alert_repeat_count',                # 17
    'alloc_nonce',                       # 2361
    # : the per-field amendment stamps of a goal, {field: 'YYYY-MM-DDTHH:MM:SS'}
    # with sorted keys; the fields are _goal_field_stamp.STAMPED_FIELDS (blocked_by,
    # blocked_since). WRITERS: aspirations.py cmd_update_goal and its daemon twin
    # aspirations_write.py update_goal, both stale-blocker cascades (aspirations.py
    # _clear_stale_blockers, aspirations_write.py _clear_stale_blockers_inline) and
    # _decomposed_dependents.apply, each in the same mutation as the field. READER:
    # coordination_merge._merge_goal, where the copy with the strictly later stamp decides
    # the field. All reach it through _goal_field_stamp.MAP_FIELD, so a scan for the
    # field-name literal does not find them. 0 at introduction BY CONSTRUCTION -- a
    # going-forward stamp, registered in the change that ships its writers (rule (a)
    # above). Never write it by hand through update-goal: a stamp says what its copy saw,
    # and a hand-written one makes that copy decide the merged field.
    'amended_fields',                    # 0 (new)
    'args',                              # 19
    'artifact_producing',                # 1
    'asp_id',                            # 2791
    'aspiration_id',                     # 7
    'blocked_by',                        # 154
    'blocked_since',                     # 98
    'blocker_ref',                       # 14
    # 0 live (new). The aspire a game-character Mind last sent for the goal:
    # {"phrase": <the aspire's goal phrase>, "sent_at": <naive UTC iso>}, plus
    # "lapsed_at" when a plain done after the proof wait lapsed a recurring
    # goal's cycle, or "outcome" ("done <logId>:<seq>" or "failed <time>") when
    # the goal is not the record's to close (that send then holds nothing).
    # WRITTEN by character-loop.py record `sent` (and a lapse) through
    # `aspirations-update-goal.sh --source <q> <goal> body_aspire '{...}'`; READ
    # by the same file's picker (holds the goal while the body's proof is
    # awaited) and by its `done --body-entry` check (the body-log entry must be
    # the body's done for this phrase, written after sent_at). Shipped with its
    # writer, per this module's extension rule. Contract:
    # core/config/conventions/character-loop.md, sections 3 and 4.
    'body_aspire',                       # 0 (new)
    'cadence_signal',                    # 2
    # 0 live (). READ by cargo-cult-detector.py in BOTH adaptive-
    # cadence paths — _propose_new_interval (auto-extend, ) and
    # cmd_contract_per_goal (auto-contract, added in this same change) — but
    # it was absent here, so `aspirations-update-goal.sh <g> calibration_exempt
    # true` was refused `unknown_goal_field` and NO goal could carry it. A
    # reader with no writable field is an inert mechanism (guard-3625). Shipped
    # with its writer, per this module's extension rule: the same change sets it
    # on  (role-owned fleet-manager check-in, deliberate cadence).
    'calibration_exempt',                # 0 (new)
    'category',                          # 2782
    'claimed_at',                        # 22
    'claimed_by',                        # 24
    'claimed_by_sid',                    # 22
    # : which path closed the goal (worker, reducer or session), from
    # close-path.sh via X-Mind-Close-Path; the daemon stamps it on the write that
    # closes. 0 at introduction; ABSENT or null means unknown.
    'closed_via',                        # 0 (new)
    'closes_knowledge_debt',             # 1
    # : the adjudication memory of closed-against-own-note-check.py — a
    # {marker-label: reason} dict saying "this closure stands despite that label".
    # READ by closed_against_own_note.closure_stands(); WRITTEN by the adjudicator:
    # `aspirations-update-goal.sh --source world <goal> closure_stands '{"<label>": "<why>"}'`.
    # A structured field and NOT a line in a note, on purpose: the notes are the
    # surface that detector SCANS, so a verdict written there quotes the marker it
    # dismisses and adds hits (guard-4649). 0 live at introduction BY CONSTRUCTION —
    # a going-forward memory, so the census that derived the counts here cannot show it.
    'closure_stands',                    # 0 (new)
    'commit_sha',                        # 1
    'completed_at',                      # 821
    'completed_by',                      # 808
    # : writer is iteration-close.sh do_verify, stamped beside
    # outcome_class when BODY_ROLE is set (only ever "worker" — see below).
    # 0 at introduction BY CONSTRUCTION: it is a going-forward provenance
    # stamp, so the census that derived every other count here cannot produce
    # one for it. PRESENT+"worker" positively identifies a worker-completed
    # goal; ABSENT means reducer-or-unknown and must never be read as
    # "reducer" (bash-agent-inject.py exports BODY_ROLE ONLY on the worker
    # fork path, so the reducer leaves it unset). That asymmetry is the same
    # "an absent value beats a wrong one" rule the completed_by_sid stamp
    # already follows.
    'completed_by_role',                 # 0 (new)
    # : the HARNESS the closing worker ran in ("claude-code" or
    # "zakcode", from _runtime.sh rt_judge_provenance), stamped beside
    # completed_by_role under the same guard. The HIGH-goal pace forecast
    # groups worker closes by it: a worker's pace is set by its harness and
    # model, not its role, and nothing else on a closed goal records either.
    # 0 at introduction, a going-forward stamp; ABSENT means unknown.
    'completed_by_harness',              # 0 (new)
    'completed_by_sid',                  # 792
    'completed_date',                    # 762
    'consecutive_deep',                  # 79
    'consecutive_routine',               # 79
    'coordination_note',                 # 4
    'created_at',                        # 2767
    'created_at_backfilled',             # 16
    'cross_world_audit_ref',             # 6
    'cross_world_origin',                # 17
    'cross_world_reason',                # 17
    'cross_world_timestamp',             # 17
    'currentStreak',                     # 82
    'deadline',                          # 3
    # : the STICKY first-defer stamp. WRITTEN exactly once by the
    # defer_reason cascade in both doors (aspirations.py cmd_update_goal and its
    # daemon twin aspirations_write.py update_goal), from that first write's own
    # last_modified; re-affirming or rewriting defer_reason does NOT move it.
    # Cleared to None when the defer clears, and by both terminal normalizers.
    # READER: stalled-goal-ratchet.STALL_CLOCK_FIELDS — the anti-laundering
    # clock for rows whose only clock was defer_reason_set_at, which re-stamps
    # on every defer write. 0 live at introduction BY CONSTRUCTION: a
    # going-forward stamp, registered in the change that ships its writer
    # (rule (a) above). Never write it by hand through update-goal.
    'defer_first_set_at',               # 0 (new)
    'defer_reason',                      # 234
    'defer_reason_set_at',               # 232
    # : the CARRIER-side ledger of verification that other goals pushed
    # into this one. Entries are written by whoever defers an outcome here; the
    # completion gate (gates/deferred_outcomes.py) refuses closing this goal while
    # any entry has no disposition, and the write check refuses a list that drops
    # one. Schema: goal-schemas.md "Deferred Outcomes". 0 live at introduction BY
    # CONSTRUCTION: a going-forward field, so the census behind the counts here
    # cannot show it. Its writer is the existing aspirations-update-goal.sh.
    'deferred_outcomes',                 # 0 (new)
    'deferred_until',                    # 28
    'deliverable_file',                  # 2
    'depends_on',                        # 6
    'depth',                             # 1
    'description',                       # 2790
    'diagnostic_context',                # 2
    'discovered_by',                     # 1080
    'discovery_type',                    # 1082
    # displaced_at (): the moment a cross-box merge first re-id'd the
    # goal, naive UTC. WRITER: coordination_merge._merge_goals, beside
    # displaced_from; _merge_goal keeps the earliest stamp for the same lost id.
    # READER: displaced-id-audit.py (the pre/post split). Never write it by hand.
    'displaced_at',                      # 0 (new: going-forward stamp, no backfill)
    'displaced_claims',                  # 1 (: sessions a same-agent claim take-over displaced;
                                         # : claims a release, a recurring close or a take-back
                                         # ended, with `ended`; written by the claim paths, never by hand)
    'displaced_from',                    # 14
    'dispatch_lane',                     # 0 --  always-run lane opt-in
                                         # ("always-run" or "always-run:<agent>");
                                         # reader: always-run-lane.py
    'disposition_reason',                # rehome pointer — see 'rehomed_to'
    'estimated_depth',                   # 38
    'estimated_seconds',                 # 34
    'evidence_note',                     # 12
    'executable_by_role',                # 0 (: role-VALUED worker|reducer|any; NO dispatch semantics)
    'executed_by',                       # 886
    'executed_by_sid',                   # 886
    # documented in goal-schemas.md 'Execution Mode Field' (rule (b) above). WRITER: aspirations-select
    # "MR-Search Exploration Mode", while the category's capability is low, so at once in a new Mind.
    # READER: aspirations-state-update (evolution-trigger-check.sh --exploration). As with the Review
    # Gate's two fields below, it was never registered and so the write was refused: the zero is the finding.
    'execution_mode',                    # 0 (unwritable until registered)
    'expected_coverage_paths',           # 2
    'experience_ref',                    # 4
    'filed_by_agent',                    # 2683
    'findings',                          # 1
    # 0 live (new). The single structured gate a recurring goal may carry: one dict,
    # documented in goal-schemas.md (`fire_when`). READ by goal-selector.py (candidate
    # filter and collect_blocked), recurring-precondition-sweep.py (the __fire_when__
    # gate), recurring-starvation-check.py (_structured_gates), the streak-break canary
    # in aspirations_write.py and gates/paid_probe.py; update_goal also runs the
    # paid-probe check on a fire_when edit (). It was missing here, so every
    # write was refused unknown_goal_field at add and at update, that check could not
    # run, and no goal carried the field (0 in the world store, its archive and every
    # agent queue, 2026-12-05): readers with no writable field, an inert mechanism
    # (guard-3625). Rule (b) above; first writer: the owner's recurring-goal review.
    'fire_when',                         # 0 (new)
    'goal_id',                           # 2791
    'goal_source',                       # 2741
    'groom_touched_at',                  # 0 --  grooming `keep` stamp, LEGACY since
                                         # 874d624e76 (): a keep now writes its touch
                                         # to the ledger row (goal-intake-management.md §5);
                                         # reader only: groom.py (the legacy read)
    'handoff_created_at',                # 25
    'handoff_from',                      # 40
    'handoff_to',                        # 49
    'horizon',                           # 206
    'hypothesis_id',                     # 216
    'id',                                # 2791
    'injected_by',                       # 17
    'intended_agent',                    # 2753
    'interval_hours',                    # 86
    'interval_min_hours',                # 0 (new, ): hard lower bound the
                                         # auto-contract path will not cross
    'interval_pinned_by',                # 0 (new, ): directive id that
                                         # pins interval_hours against auto-tuning
    'key_finding',                       # 275
    'lastAchievedAt',                    # 81
    'last_completed',                    # 6
    'last_deliverable_verdict',          # 0 (new, ): the deliverable-verify.py
                                         # verdict (skip/advanced/stale/missing) of the
                                         # most recent recurring close, stamped by
                                         # recurring-close.sh's counter-fields write
    'last_modified',                     # 1649
    'last_outcome_origin',               # 79
    'last_run',                          # 1
    'last_shelve_reason',                # 1
    'last_shelved_at',                   # 1
    'last_substantive_at',               # 65
    'longestStreak',                     # 82
    'longestWindowStreak',               # 81
    #  (bravo, 2026-09-29): the two keys the Planned-board WRITER
    # planned_verbs.plan_verb() sets: _plan_comment writes member_comment, and
    # _plan_suppress writes member_directive, which the agent reads back as the
    # member's recorded intent. The writer shipped 2026-09-04 (,
    # 7a5bbccf76) without registering either key, so this gate refused every
    # comment, pause and not-this write, and the census could only count zero.
    # Measured 2026-09-29 as  outcome 2 NOT MET: the vessel loop
    # drained the verb and update-goal refused member_comment. Same shape as
    # member_writable below; the class (a census-derived allowlist cannot see a
    # writer that ships later) is 's. Pinned by test_planned_verbs.py
    # TestEveryPlannedWriteIsAKnownGoalField.
    'member_comment',                    # 0 (unwritable until registered)
    'member_directive',                  # 0 (unwritable until registered)
    # 0 observed — and the zero is the POINT, not a reason to omit it. The
    # reader shipped without the field ever being registered, so every attempt
    # to opt a goal in was refused by this very gate and the census could only
    # ever count zero. Reader of record: planned_verbs.plan_verb(), which
    # refuses `not_addressable` when the resolved goal lacks a truthy
    # member_writable (core/scripts/planned_verbs.py:81 MEMBER_WRITE_OPT_IN_FIELD,
    # shipped in PR #505 / merge b25e6b43). Registered by , which is
    # the change that ships the writer, per the RULE OF THUMB above.
    'member_writable',                   # 0 — see above
    #  (alpha, 2026-10-17): the three keys the goal-move TOMBSTONE
    # writer sets on the source copy when a goal moves between aspiration
    # records: core/scripts/aspirations-move-goals.py _tombstone()
    # (writer introduced 0f70f50852 2026-09-17, ). It
    # writes through get_backend() — a path that never consults this allowlist
    # (by design: the tombstone is a direct store write, guard-1072), so the
    # census-derived allowlist was structurally blind to it, the same class as
    # pull_signal below. 75 world carriers each at filing (2026-10-02); reader
    # of record: gates/goal_duplication.py _post_id_twin_verdict, which exempts a superseded
    # POINTER row by reading moved_as against the live by_id. Registered per
    # rule (a) above: an active writer sets it. Pinned by
    # test_aspirations_move_goals.py TestTombstoneKeysAreRegisteredGoalFields.
    'moved_as',                          # tombstone pointer -> live copy id
    'moved_at',                          # tombstone move timestamp
    'moved_to',                          # tombstone pointer -> target asp
    # 0 observed, registered with its reader (-a): a goal filed from a
    # board post (origin_signal board_post:/insight_trigger:<id>) when an earlier
    # goal already carries that id sets names_task to a short phrase naming the
    # task it adds. Reader of record: gates/goal_duplication.py
    # _post_id_twin_verdict. The add endpoint refuses an unregistered field before
    # the duplication gate runs, so without this line the escape could not be used.
    'names_task',                        # 0 — see above
    # . The agents an independent read must NOT come from: a JSON list of
    # agent names, null to clear. WRITERS: add-goal and update-goal (shape refused by
    # gates/independent_read.not_by_problem in both). READERS: the claim gate
    # gates/independent_read.evaluate (refuses a named agent) and goal-selector.py
    # (drops the goal from that agent's candidates, collect_blocked branch 9 the
    # inverse). 0 at introduction BY CONSTRUCTION -- registered in the change that
    # ships its writer (rule (a)).
    'not_by',                            # 0 (new)
    'notes',                             # 4
    'offload_decision',                  # 30
    'ohs_axis',                          # 10
    'origin_goal',                       # 1
    'origin_signal',                     # 2791
    'original_interval_hours',           # 58
    'outcome',                           # 1
    'outcome_class',                     # 700
    'outcome_note',                      # 966
    'outcome_notes',                     # 25
    'outcome_signal_source',             # 4
    # . The owner's approval of ONE goal, read by goal-selector's
    # apply_strategic_focus_floor so that goal counts as focus work: {ref, quote,
    # approved_at[, cite]}, whose shape and lapse live in _owner_approval.py. WRITTEN only
    # by update-goal, from an interactive session or with a prompt cite
    # (_goal_source.owner_field_refusal); add-goal drops a caller's value. 0 at
    # introduction BY CONSTRUCTION -- registered in the change that ships its writer
    # (rule (a)).
    'owner_approval',                    # 0 (new)
    # P7 (2026-11-30). owner_ask_provenance is WRITTEN by the add path
    # (_goal_source.apply_owner_provenance, called by both routing twins), never by a
    # caller: {kind, session_mode, reason[, quotes_owner]} (goal-schemas.md); and, as
    # {kind: inherited, reason}, by _goal_source.inherit_owner_ask: at the door on a part
    # or a leftover, and by a completed close on each committed goal that takes its rest over.
    # READ by goal-flow-report.py filing_door and gates/intake_route.py through
    # _goal_source.owner_label_unproven (the door reads kind inherited too, and commits
    # it), and by gates/residual_work.py and groom.py's demote through _goal_source.owner_asked.
    # owner_cites is the caller's pointer to where the owner asked (a board message or
    # goal id), READ by the same stamp. Both 0 at introduction BY CONSTRUCTION --
    # going-forward fields registered in the change that ships their writer (rule (a)).
    'owner_ask_provenance',              # 0 (new)
    'owner_cites',                       # 0 (new)
    'parent_goal',                       # 6
    'participants',                      # 2774
    'preconditions',                     # 3
    'priority',                          # 2791
    # 0 live (). READ by groom.py: every bite row carries `product_outcome: true|false`
    # and `promote_order` lists the product_outcome-bearing candidates ahead of the rest
    # (goal-intake-management.md section 3 and 5, the generation-brake promotion criterion).
    # It was absent here, so a filing that carried it was refused `unknown_goal_field` (gate
    # goal-field-allowlist; measured 2026-11-25 on an isolated daemon, in the candidate lane and
    # in both exempt lanes) and NO goal could carry it: a reader with no writable field is an
    # inert mechanism (guard-3625). Optional, never required (I2); one sentence naming the
    # product outcome the work serves. Routing never reads it (gates/intake_route.py).
    'product_outcome',                   # 0 (new)
    'progress_note',                     # 262
    # : the Runway Plan v4 protection class of a goal (a class name, or 'ambiguous'). WRITER:
    # aspirations-update-goal.sh. READERS: goal-selector.py (_protect_class_of, apply_protect_floor: lifts the
    # goal to the pool's pool_percentile score) and the bulk and class close paths (they refuse the goal).
    # 0 at introduction BY CONSTRUCTION: the tagging unit writes it after this ships.
    'protect_class',                     # 0
    'pull_signal',                       # 0 — NEW 2026-08-23 ().
    #   Zero observations is CORRECT, and is exactly why it was missing: this
    #   allowlist was derived 2026-08-18 from a census of keys OBSERVED on live
    #   goals, while `pull_signal`'s CONSUMER (goal-selector apply_pull_boost)
    #   had shipped 2026-08-17 with no producer — so no goal carried the key and
    #   the census could not see it. A census-derived allowlist is structurally
    #   blind to any read-only field whose writer has not shipped yet. Registering
    #   it here is the refusal message's own prescribed remedy ('register it in
    #   _goal_fields.py in the same change that ships its writer'), and this
    #   change ships that writer: core/scripts/pull-signal-set.sh.
    'recurring',                         # 160
    'recurring_interval_hours',          # 2
    'references',                        # 1
    # : the same-id REHOME shape. Written daemon-direct (not through
    # update-goal) by aspirations_write.py _rehome_recurring_goals and
    # rehome_goal (B4 move-on-touch): the target's adopted copy carries
    # rehomed_from/rehomed_at/rehome_reason, the source pointer carries
    # rehomed_to/rehomed_at/superseded_by_goal/disposition_reason. Registered
    # in the change that shipped the second writer, so a census rise from a
    # first live rehome reads as an extension, not as a bypassed gate.
    'rehome_reason',                     # rehome adopted copy
    'rehomed_at',                        # rehome pointer + adopted copy
    'rehomed_from',                      # rehome adopted copy
    'rehomed_to',                        # rehome pointer
    'release_negatives',                 # 0  ( — see release() in
                                         #     mind_api/src/endpoints/aspirations_write.py)
    # : the deliberate-retirement marker. WRITER is whoever retires a
    # recurring goal on purpose (aspirations-update-goal.sh <goal> retired_at <ISO>,
    # recipe in conventions/aspirations.md); READERS are the two mirrored shape-
    # recurring predicates (aspirations.py find_shape_recurring_corrupted and
    # aspirations_write.py _find_shape_recurring_corrupted), which skip a goal that
    # carries it. 0 at introduction BY CONSTRUCTION -- inert until a goal carries it.
    'retired_at',                        # 0 (new)
    # : the reopen stamp. WRITERS are aspirations.py cmd_update_goal
    # and its daemon twin aspirations_write.py update_goal: a status write that
    # moves a goal that is not recurring OUT of a terminal status stamps it in
    # the same write. READER is coordination_merge._merge_goal, where the copy
    # with the newer stamp decides the merged status. All three reach it through
    # _reopen_stamp.FIELD, so a scan for the field-name literal does not find the
    # writers or the reader. 0 at introduction BY CONSTRUCTION -- a going-forward
    # stamp, registered in the change that ships its writers (rule (a) above).
    # Never write it by hand through update-goal: a stamp says what its copy
    # saw, and a hand-written one makes that copy decide the merged status.
    'reopened_at',                       # 0 (new)
    'requires_capability',               # 8
    # : READER is goal-selector.py (_requires_fresh_session, wired
    # symmetrically into collect_candidates and collect_blocked); WRITER is
    # whoever marks a goal whose terminal step is a mandatory destructive
    # cleanup, which is unsafe to BEGIN mid-session. Documented in
    # goal-schemas.md 'Fresh-Session-Only Marker', so it qualifies under BOTH
    # rules (a) and (b) above. 0 at introduction BY CONSTRUCTION — the reader
    # ships first and the field is inert until a goal carries it. Registering
    # it here is NOT optional bookkeeping: the update endpoint REFUSES an
    # unknown field name, so without this line the marker cannot be set at all
    # and the suppressor is shipped-but-unreachable (guard-1943 class).
    'requires_fresh_session',            # 0 (new)
    'resolves_by',                       # 196
    'resolves_no_earlier_than',          # 194
    #  (bravo, measured 2026-10-27): the resurrection
    # reconcile's stamp. WRITER is aspirations_write.py _reconcile_resurrected,
    # daemon-direct (not through update-goal): it sets the time on every goal
    # whose archived disposition it re-applies. First live run 2026-10-27
    # 13:35 stamped 2 goals; no reader exists (grep of core/ and mind_api/src,
    # 2026-10-27). Registered so the census reads that run as an extension,
    # not as a bypassed gate; it sat undeclared (goal-field-census-ratchet
    # REGRESSED 0 -> 1) until this line.
    'resurrection_reconciled_at',        # 2
    # : WRITER is worker_retrospective._write_marker ();
    # READERS are its own already-marked skip and aspiration-trajectory
    # classify_credit. Both sides reach it through the MARKER_FIELD constant,
    # so a scan for field-name literals misses it. The 2026-08-18 census found
    # no goal carrying it, and this module's gate has refused every write since
    # (0 of 4006 live and 0 of 2549 archived goals carried it, 2026-09-28).
    # As with member_writable, the zero is the finding. Registered in the same
    # change as classify_credit's non-owner rule, without which a landed
    # marker lets another agent score undrained worker goals as settled zeros.
    'retrospective_encoded',             # 0 (unwritable until registered)
    'revenue_link',                      # 29
    #  (zeta, 2026-09-23): the async Review Gate's two fields,
    # documented in goal-schemas.md 'Review Gate Fields' (rule (b) above) and
    # READ by aspirations-all-blocked Step B0 ('goal has review_requested but
    # NOT review_completed'). They were never registered, so the Phase 5.7
    # write was refused and B0 skipped every review-request post: 0 of 3,407
    # live world goals carried either field while 8 review-requests were
    # posted in 14 days. As with member_writable, the zero is the finding.
    'review_completed',                  # 0 (unwritable until registered)
    'review_requested',                  # 0 (unwritable until registered)
    'sandbox',                           # 17
    #  + : the open outcome (oc-NNN, outcome ledger) a goal serves, an outcome id string or a
    # list of them. WRITER: the goal's filer, in the add-goal JSON or by aspirations-add-goal.sh /
    # aspirations-update-goal.sh (update-goal refused it as unknown_goal_field while it sat outside this set).
    # READERS: _outcome_ledger.census (outcome-ledger.sh status, NO SUCCESSOR) and
    # core/scripts/gates/proving_lane_serves.py (goal.get on filing; its warning tells the filer to set this
    # name). The census ratchet counted it as 1 undeclared name; 3 world goals carried it at registration
    # (2026-12-13).
    'serves_outcome',                    # 3
    'sessions_active',                   # 1
    'skill',                             # 378
    # : why a skipped goal was skipped, a closed set (SKIP_KINDS below).
    # WRITER: aspirations-update-goal.sh through both doors, which refuse any other
    # value. A status write to anything but skipped clears it. READER:
    # precheck-eval.py cmd_cycles, which the compact keep-set feeds.
    'skip_kind',                         # 0 at add time (new field)
    'skip_reason',                       # 1
    # : when an aspiration's retirement dispositioned one of its open goals to
    # skipped. WRITER: mind_api/src/endpoints/aspirations_write.py
    # _disposition_open_goals_on_retire (), which sets it on the goal dict beside
    # status=skipped and so never passed this allowlist; the census ratchet counted it as an
    # undeclared name. READER: _reconcile_resurrected in the same module copies it from the
    # archived twin onto a stale live copy. (The meta_backpressure monitor records carry a
    # skipped_at too; those are not goals.) 49 world goals carried it at registration.
    'skipped_at',                        # 49
    'source',                            # 2791
    'source_s3_key',                     # 6
    'started',                           # 969
    'started_at',                        # 14
    'status',                            # 2791
    # : marks a skipped goal whose status is the retirement's own bookkeeping and
    # no decision about the goal (). WRITER: _disposition_open_goals_on_retire sets
    # it True beside skipped_at. READERS: _resolve_goal_referent in core/scripts/predicate.py
    # (an archived row carrying it does not mask an eviction census that says completed,
    # ) and _reconcile_resurrected in aspirations_write.py, which copies it from the
    # archived twin. Never write it by hand through update-goal: a hand-set True makes those
    # readers treat a decided skip as bookkeeping. 49 world goals carried it at registration.
    'stranded_on_retire',                # 49
    'subclass',                          # 72
    'substantive_hits',                  # 65
    'substantive_runs',                  # 79
    'superseded_by',                     # 0 at add time — ; core
                                         # schema element, documented in
                                         # goal-schemas.md 'Supersession
                                         # Pointer Field'. Qualifies under
                                         # rule (b) above; this change ships
                                         # its writer by allowlisting it, and
                                         # goal-schemas.md 'Writing it' asks
                                         # for exactly this write.
    'superseded_by_goal',                # rehome pointer — see 'rehomed_to'
    'tags',                              # 360
    'title',                             # 2791
    'type',                              # 52
    'user_leg_scope',                    # 53
    'verification',                      # 1308
    'verification_notes',                # 1
    'verify_summary',                    # 3
    # : the outcome(s) this goal WAITS on, and the proof level it waits
    # for. An outcome id string or list of them (wait_outcome) plus a proof level
    # (wait_level; absent means the outcome's own required_level). WRITER: whoever
    # files or re-binds a goal that must hold until a capability is demonstrated
    # (aspirations-update-goal.sh, or the add-goal JSON). READER:
    # core/scripts/goal-selector.py, which skips the goal while
    # _outcome_ledger.held_wait_outcomes reports the outcome still below the
    # level — a gate that survives the blocker's completion, unlike a blocked_by
    # edge which clears when the proof goal closes NOT PROVEN (rb-1526/guard-4609).
    # 0 live at introduction BY CONSTRUCTION: a going-forward gate, registered in
    # the change that ships its reader, per this module's extension rule.
    'wait_outcome',                      # 0 (new)
    'wait_level',                        # 0 (new)
    # : writer is iteration-close.sh do_verify, stamped beside
    # completed_by_role. Holds the STRUCTURED own-unit verification verdict
    # (the Q1/Q1.5/Q2/Q3/Q4 phase_progress the verify skill already computed),
    # harvested from the body-keyed iteration-checkpoint before the next claim
    # resets it. 0 at introduction BY CONSTRUCTION — a going-forward stamp.
    # WHY IT EXISTS: worker-closure-audit.py's stated job is to record
    # "agreement or disagreement" on worker self-grading, and agreement needs
    # TWO verdicts. Until this field the worker's judgment lived only in the
    # transcript, in prose, and in a checkpoint that the NEXT claim overwrites
    # (measured 2026-09-04: 's full Q-verdict was unrecoverable ~5
    # minutes after it was produced), so the audit had nothing to compare its
    # own verdict against. ABSENT means no structured verify ran for this
    # goal — never read absence as a pass (the completed_by_role rule).
    # A RECURRING goal reuses its id every occurrence, so a close that ran no
    # verify clears the previous occurrence's verdict to null ():
    # null and absent both mean "no structured verify ran for THIS close".
    'verify_verdict',                    # 0 (new)
    'windowStreak',                      # 81
    'work_class',                        # 2758
    # : the artifact surface(s) this goal's work touches, as tags
    # drawn from the vocabulary the lane-pin registry already uses
    # ("client-lua", "framework-scripts", "in-session-verification"). READ by
    # gates/lane_pin.py::_surface_hits, which joins it EXACTLY against a pin's
    # harvested columns. It exists because the pin names ARTIFACTS while goals
    # are titled in OUTCOMES, so the prose join misses by default (guard-6963)
    # and 5 of 12 aged handoffs reached NO verdict. 0 at introduction BY
    # CONSTRUCTION — it is a going-forward declaration, and an ABSENT value
    # means "not declared", never "no surface": the gate treats an unstamped
    # goal byte-identically to today, which is what keeps the widening delta
    # measurable (guard-2201). Shipped with its writer in this same change
    # (the four measured aged handoffs), per this module's extension rule.
    'work_surface',                      # 0 (new)
})

# Fields observed on live records that are NOT legitimate. Kept as data rather
# than deleted from history so the one-shot migration ( item 2) has a
# machine-readable target, and so a future reader can see WHY each is refused
# instead of rediscovering it. A name here is REFUSED by the gate even though it
# exists in the store — existing occurrences are the migration's problem, not
# the writer's licence.
GOAL_STRAY_FIELDS = {
    '__noop': 'no writer, no reader, no schema entry — one-off invention',
    '__probe__': 'no writer, no reader, no schema entry — one-off invention',
    '_probe': 'field-name probe artifact',
    'box_local_demonstrated': 'no writer, no reader, no schema entry — one-off invention',
    'checks': 'verification.checks written at goal top level, one goal '
              '(g-335-1330, completed); no consumer reads a top-level checks '
              '(selection-stack review census 2026-08-21)',
    'complete-by': 'hyphenated; matches the SCRIPT aspirations-complete-by.sh, not a field',
    'created': 'twin of created_at (1935 goals)',
    'defer_reason_correction': 'no writer, no reader, no schema entry — one-off invention',
    'defer_until': 'no writer, no reader, no schema entry — one-off invention',
    'depends on': 'space-typo twin of depends_on, one goal (g-115-7095); its '
                  'referent g-115-7093 is completed so the pointer is inert; '
                  'fold on migration (selection-stack review 2026-08-21)',
    'description_append': 'invented to append to description (1958 goals)',
    'desiredEndState': 'camelCase drift',
    'evaluator_waste_note': 'no writer, no reader, no schema entry — one-off invention',
    'evidence_refs': 'no writer, no reader, no schema entry — one-off invention',
    'evidence_source': 'one goal (g-326-476, completed); evidence citation '
                       'that belongs in outcome_note/key_finding '
                       '(selection-stack review census 2026-08-21)',
    'execution_note': 'no writer, no reader, no schema entry — one-off invention',
    'lastAchieved': 'no writer, no reader, no schema entry — one-off invention',
    'measurement_baseline': 'no writer, no reader, no schema entry — one-off invention',
    'not_before': 'one goal (g-248-44, skipped); hand-invented precursor of '
                  'resolves_no_earlier_than / deferred_until '
                  '(selection-stack review census 2026-08-21)',
    'outcome_note_addendum': 'no writer, no reader, no schema entry — one-off invention',
    'phase': 'one goal (g-374-2470, in-progress, held by alpha since 2026-11-26T09:25:41, '
              'value in-progress, a copy of status); NO writer: grep over core/ and .claude/ for '
              'update-goal calls naming it returns none, and worker_execute.py phase is the '
              'should-run-phase argument, not a goal field. Declaring it classifies without '
              'legitimising: the gate refuses it and the record is not popped '
              '(goal-field-census-ratchet 2026-11-26, g-374-2470).',
    'phase_4_completed_at': 'legacy residue — 2 records on bravo\u2019s agent queue '
              '(g-001-01, g-001-21; values 2026-05-22, both created_at null, recurring '
              'so never archived); NO writer: git log -S over core/, mind_api/src and '
              '.claude/skills returns only 892e748fcf (2026-05-17, g-115-858), which put '
              'the literal into two script comments — every code reference besides those '
              'is a prose name of aspirations-execute Phase 4, not a field read. Written '
              'before the allowlist was derived (2026-08-18). Declaring it classifies '
              'without legitimising: the gate still refuses it, and it is NOT popped from '
              'the two records (a field removal is a no-op under the commutative merge, '
              'g-115-6675). g-115-11893 (alpha, 2026-10-17).',
    'precondition_unmet': 'a defer_reason PREFIX typed into the field slot',
    'prior_instances': 'no writer, no reader, no schema entry — one-off invention',
    'processor_gpu_triage_note': 'no writer, no reader, no schema entry — one-off invention',
    'related_reasoning': 'no writer, no reader, no schema entry — one-off invention',
    'retraction_stale_checkout': 'no writer, no reader, no schema entry — one-off invention',
    'route_to': 'no writer, no reader, no schema entry — one-off invention',
    'scheduleType': 'no writer, no reader, no schema entry — one-off invention',
    'site2_processor_note': 'no writer, no reader, no schema entry — one-off invention',
    'site_enumeration': 'no writer, no reader, no schema entry — one-off invention',
    'skip_justification': 'no writer, no reader, no schema entry — one-off invention',
    'verification_goal_ref': 'no writer, no reader, no schema entry — one-off invention',
}


def is_known(field: str) -> bool:
    """True when `field` may be written to a goal record without an override."""
    return field in GOAL_KNOWN_FIELDS


# : why a goal was skipped. cmd_cycles (precheck-eval.py) counts a
# skipped goal as failure evidence only when this is absent or 'failed'; every
# other kind says the skip was a disposition, not a failed attempt. A goal with
# no kind, which is every goal skipped before the field shipped, stays evidence.
SKIP_KINDS = frozenset({
    "moot",        # the premise no longer holds, so there was nothing to do
    "superseded",  # other work took this goal's place
    "duplicate",   # another goal already owns the same work
    "cleared",     # the condition the goal reported ended
    "declined",    # a decision not to do it, such as an approved triage
    "failed",      # attempted and not achieved
})
NON_FAILURE_SKIP_KINDS = SKIP_KINDS - {"failed"}


def skip_kind_problem(value) -> str | None:
    """Why `value` may not be stored as a goal's skip_kind, or None when it may.
    None itself is allowed and clears the field."""
    if value is None or (isinstance(value, str) and value in SKIP_KINDS):
        return None
    return (f"skip_kind must be one of {', '.join(sorted(SKIP_KINDS))}, or null to "
            f"clear it; got {value!r:.120}")


def unknown_field_error(field: str) -> str:
    """The refusal message. Names the field, says why, and gives the escape hatch.

    Echoes a CLOSE MATCH when one exists: every stray measured in the derivation
    census was either a probe artifact or a near-miss of a real field
    (`created` for `created_at`, `complete-by` for a script name), so the
    single most useful thing the message can carry is the name the author meant.
    """
    hint = ""
    if field in GOAL_STRAY_FIELDS:
        hint = (f" It is a KNOWN STRAY: {GOAL_STRAY_FIELDS[field]}."
                f" It exists on some records; that is drift, not precedent.")
    else:
        near = sorted(
            k for k in GOAL_KNOWN_FIELDS
            if k.replace("_", "").replace("-", "").lower()
            == field.replace("_", "").replace("-", "").lower()
        )
        if near:
            hint = f" Did you mean {near[0]!r}?"
    return (
        f"unknown goal field {field!r} — refused.{hint} "
        f"aspirations-update-goal accepts only the {len(GOAL_KNOWN_FIELDS)} names in "
        f"core/scripts/_goal_fields.py::GOAL_KNOWN_FIELDS. A silently-created field is "
        f"invisible to every consumer that reads goals by name, so the write would look "
        f"accepted and do nothing. To add a genuinely new field, pass "
        f"--allow-new-field \"<justification>\" (audited), and register it in "
        f"_goal_fields.py in the same change that ships its writer."
    )


# Goal fields whose stored value is a list or an object (). Types counted
# over the live queue on 2026-11-28 (2,069 goals): each field below that a live goal
# carried held a list or a dict, and no goal field held a string opening with a
# bracket. closure_stands and fire_when are documented dicts that no live goal carried then.
# Only registered names (GOAL_KNOWN_FIELDS) are listed.
# A text field is deliberately absent: a note may open with "[appended:...]".
GOAL_STRUCTURED_FIELDS = frozenset({
    'amended_fields', 'blocked_by', 'blocker_ref', 'closure_stands',
    'deferred_outcomes', 'depends_on', 'fire_when', 'not_by', 'owner_approval',
    'participants', 'preconditions', 'pull_signal', 'release_negatives',
    'requires_capability', 'tags', 'verification', 'verify_verdict',
})

# The subset of GOAL_STRUCTURED_FIELDS whose legal value is a JSON OBJECT (dict),
# not a list. Used only to word the refusal message (): "Pass a JSON
# object" vs "Pass a JSON list". blocker_ref, closure_stands, fire_when and
# verification are objects; the rest are lists. verify_verdict is an object per
# its own comment above; pull_signal is clear-only but list-shaped where set.
_STRUCTURED_OBJECT_FIELDS = frozenset({
    'blocker_ref', 'closure_stands', 'fire_when', 'verification', 'verify_verdict',
})


def malformed_structured_error(field, value):
    """Refusal text when a list/object field is about to be stored as a string.

    Two shapes are refused, both silent store corruption while the write reports
    success:
      1. a JSON-looking string that does not parse (or parses but was double-
         encoded) — the original g-115-16401 defect: both value encoders (the
         update-goal wrapper and aspirations.py parse_value) keep the raw string
         when JSON starting with { or [ does not parse.
      2. ANY other string (g-306-693): a bare prose value for a list/object field
         is accepted and stored verbatim. Measured at HEAD 2026-12-12: a goal
         filed with blocked_by="g-374-16985 waiting on X" stored the string, and
         the read side papers over it (norm_blocked_by / _ensure_list wrap the
         whole string as ONE dependency id that matches nothing), so the corruption
         is silent and the dependency never resolves. A string is never a legal
         value for these fields — the schema says list or object — so refuse the
         type, not just the malformed JSON.
    Returns None for every other write (None, lists, dicts, numbers pass).
    """
    if field not in GOAL_STRUCTURED_FIELDS or not isinstance(value, str):
        return None
    if value.lstrip()[:1] not in ('{', '['):
        return (
            f"BLOCKED: malformed_structured_value: goal field '{field}' holds a list "
            f"or an object, but a STRING was given ({value[:60]!r}...). Nothing was "
            f"written. Pass a JSON {('object' if field in _STRUCTURED_OBJECT_FIELDS else 'list')} "
            f"instead — a bare string is stored verbatim and no consumer can read it "
            f"as a dependency list. (g-306-693)"
        )
    try:
        json.loads(value)
        why = "it parses as JSON but arrived as a string, so it was encoded twice"
    except json.JSONDecodeError as exc:
        why = f"JSON error: {exc}"
    return (
        f"BLOCKED: malformed_structured_value: goal field '{field}' holds a list or "
        f"an object, and the value given would be stored as text ({why}). Nothing "
        f"was written. Pass valid JSON. (g-115-16401)"
    )


def command_succeeds_allowlist_error(verification, goal_id=None,
                                     stored_preconditions=None):
    """Refusal text when an incoming verification.preconditions list carries a
    command_succeeds entry whose command is outside predicate.py's command
    allowlist, else None.

    WHY (g-115-14441): the write paths accept such an entry with rc 0 / 200, and
    predicate.py then refuses it at EVERY evaluation ("command not in allowlist"),
    so the goal waits behind a condition no sweep can clear — permanent, and
    invisible until someone reads `goal-selector blocked` or runs
    `predicate.py --goal`. The check belongs at the write, not the sweep.

    ONE SOURCE OF TRUTH: the decision is predicate._command_allowed over
    predicate.ALLOWED_COMMAND_PREFIXES — imported lazily here so this module
    stays import-light and the two can never drift (the whole point of the goal).
    Fail OPEN when predicate cannot be imported (a gate that cannot run must not
    block, guard-142); a missing command field is not this gate's business (the
    schema gate owns shape).

    INTRODUCED-ONLY when stored_preconditions is given (the daemon/CLI update
    rule: a goal that already carries the entry can still have its outcomes
    edited); without it, every entry of the incoming value is checked (the
    add-goal seam, where the whole record is new).

    Type/field resolution goes through predicate.normalize_check so the aliased
    spellings (command_check, test, grep, target/cmd/script) are judged exactly
    as the evaluator judges them.
    """
    if not isinstance(verification, dict):
        return None
    preconditions = verification.get("preconditions")
    if not isinstance(preconditions, list):
        return None
    try:
        import predicate as _predicate
        from gates.net_backoff import holds_already
    except Exception:
        return None  # fail OPEN
    stored = stored_preconditions if isinstance(stored_preconditions, list) else []
    problems = []
    for pc in preconditions:
        if not isinstance(pc, dict):
            continue
        if holds_already(stored, pc):
            continue  # already stored: this write introduces nothing
        canon = _predicate.normalize_check(pc)
        if canon.get("type") != "command_succeeds":
            continue
        command = canon.get("command")
        if not isinstance(command, str) or not command.strip():
            continue  # shape, not allowlist: the schema gate owns it
        if _predicate._command_allowed(command):
            continue
        pc_id = pc.get("id") or "<no id>"
        problems.append(
            f"entry {pc_id}: command {command[:100]!r} does not start with any "
            f"allowed prefix"
        )
    if not problems:
        return None
    who = f"goal {goal_id}: " if goal_id else ""
    return (
        f"BLOCKED: command_succeeds_outside_allowlist: {who}"
        f"verification.preconditions carries {'an entry' if len(problems) == 1 else str(len(problems)) + ' entries'} "
        f"whose command predicate.py can never evaluate: "
        + "; ".join(problems)
        + f". The write would be accepted (rc 0) and the goal would wait behind a "
        f"condition no sweep can clear. A command_succeeds command must start with "
        f"one of: {', '.join(_predicate.ALLOWED_COMMAND_PREFIXES)}. Rewrite it to "
        f"an allowed form (for a world script: "
        f"`source core/scripts/_paths.sh && bash \"$WORLD_PATH/...`), or drop the "
        f"entry. (g-115-14441)"
    )


# Goal fields that hold plain text and nothing else. A null clears any of them but
# the title; a goal without a title is not a goal record. The note fields are the
# narrative ones readers join (): a count of 3,194 live goals on
# 2026-12-24 found no other type in them.
GOAL_TEXT_FIELDS = frozenset({
    'title', 'description',
    'coordination_note', 'evidence_note', 'notes', 'outcome_note', 'outcome_notes',
    'progress_note', 'verification_notes',
})


def non_text_error(field, value):
    """Refusal text when a plain text goal field is about to be stored as something else.

    Measured 2026-12-24: a write stored a whole goal object in one goal's description,
    because aspirations-update-goal.sh decodes a value that opens with { and parses.
    From then on the duplication gate, which joins title and description of every open
    goal, raised a TypeError on every filing. Returns None for text and other fields.
    """
    if (field not in GOAL_TEXT_FIELDS or isinstance(value, str)
            or (value is None and field != 'title')):
        return None
    return (
        f"BLOCKED: non_text_value: goal field '{field}' holds plain text, but a value of "
        f"type {type(value).__name__} was given. Nothing was written. Pass the text "
        f"itself, not a goal record or a {{\"value\": ...}} wrapper. "
        f"aspirations-update-goal.sh decodes a value that is only valid JSON (an object, "
        f"a list, a number, true, false, null), so start such a text with a word."
    )


def with_text_fields(goal, reader):
    """`goal` with every text field a string, for a check that joins or searches them.

    A field that holds another type is left out (read as empty), with one warning line
    that names the goal: one stored object once stopped every filing. Returns a copy
    then, else `goal` itself.
    """
    bad = [f for f in ('title', 'description', 'origin_signal', 'discovered_by')
           if goal.get(f) is not None and not isinstance(goal[f], str)]
    if not bad:
        return goal
    held = ", ".join(f"{f} ({type(goal[f]).__name__})" for f in bad)
    print(f"warning: {reader}: goal {goal.get('id') or '<proposed>'} holds no text in "
          f"{held}; left out of the comparison. Repair that goal's record.",
          file=sys.stderr)
    return {**goal, **{f: "" for f in bad}}


def goals_rewrite_structured_error(queue_goals, new_goals):
    """Refusal text when a whole-aspiration 'goals' rewrite stores a string in a
    list/object goal field or no text in a plain text field, else None.

    The goals rewrite (POST /v1/aspirations/update and its CLI twin
    aspirations.py update-asp-field ... goals) writes whole goal records, so it is
    a third door beside add-goal and update-goal, which already refuse these
    values (RSI desk 2026-12-17, finding 3: the rewrite stored
    blocked_by='g-374-16985 waiting on X' and answered 200). A value equal to the
    one already stored on that goal passes, so a goal that carries an old bad
    value is not wedged against every later edit of its aspiration. Both twins
    call it inside the lock, before routing a new goal.
    """
    stored = {g.get("id"): g for g in queue_goals or []
              if isinstance(g, dict) and g.get("id")}
    for g in new_goals or []:
        if not isinstance(g, dict):
            continue
        prev = stored.get(g.get("id")) or {}
        for field in sorted((GOAL_STRUCTURED_FIELDS | GOAL_TEXT_FIELDS) & set(g)):
            value = g[field]
            if field in prev and prev[field] == value:
                continue
            why = (non_text_error(field, value) if field in GOAL_TEXT_FIELDS else
                   malformed_structured_error(field, value) or _rewrite_type_error(field, value))
            if why:
                return f"{g.get('id')}: {why}"
    return None


def _rewrite_type_error(field, value):
    """Refusal text for a non-string wrong type on the goals rewrite, else None.

    malformed_structured_error refuses strings only, so the rewrite stored 5, True
    or a list for `verification` and answered 200 (research desk finding,
    2026-12-17 midday). A number or a boolean is never a legal value for a list or
    object field, and `verification` must be an object, as the add path already
    requires. None (clearing the field) passes. A dict in a list field is not
    judged here: _STRUCTURED_OBJECT_FIELDS does not list every object field
    (amended_fields is stored as a dict), so the list/object split cannot refuse it.
    """
    if isinstance(value, (bool, int, float)):
        got = type(value).__name__
    elif field == 'verification' and value is not None and not isinstance(value, dict):
        got = type(value).__name__
    else:
        return None
    return (
        f"BLOCKED: malformed_structured_value: goal field '{field}' holds a list or "
        f"an object, but a {got} was given ({value!r:.60}). Nothing was written. Pass "
        f"a JSON {('object' if field in _STRUCTURED_OBJECT_FIELDS else 'list')} instead."
    )


NEW_GOAL = object()


def stamp_handoff(goal: dict, agent: str, now: str, replaced=NEW_GOAL) -> bool:
    """Stamp handoff_created_at and handoff_from when this write starts a handoff.

    The model used to type both fields into every handoff goal by hand, and
    about half the time it did not: the census behind GOAL_KNOWN_FIELDS counted
    handoff_to on 49 goals and handoff_created_at on 25. Without it
    goal-selector's handoff aging bonus and its sender penalty (criterion 13c)
    do not engage, and handoff-aging-check's escalation skips the goal. A handoff starts when handoff_to is a non-empty string and, on an
    update, differs from `replaced` (the handoff_to this write replaced).

    - A new goal (the default `replaced`): both by setdefault, so an explicit
      value is kept. Pass the goal's created_at as `now`.
    - A re-route: handoff_created_at is set to `now`, since every reader ages
      the routing to the CURRENT target. handoff_from is filled only when the
      goal has none: pre-apply-consult-gate reads it as the spec's author, and a
      re-route does not change who wrote the spec.
    - Clearing handoff_to, or writing the value it already holds, changes
      nothing; handoff-aging-check's re-route clears handoff_to and leaves both
      fields as the routing history.
    An empty `agent` leaves handoff_from alone. Returns True when it stamped.
    Shared by add_goal, the aspiration add, the daemon's update_goal and
    aspirations.py::cmd_update_goal (guard-742: one definition, no twin).
    """
    target = goal.get("handoff_to")
    if not (isinstance(target, str) and target.strip()):
        return False
    if replaced is NEW_GOAL:
        goal.setdefault("handoff_created_at", now)
        if agent:
            goal.setdefault("handoff_from", agent)
        return True
    if target == replaced:
        return False
    goal["handoff_created_at"] = now
    if agent and not goal.get("handoff_from"):
        goal["handoff_from"] = agent
    return True
