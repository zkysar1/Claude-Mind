# Cross-references of the always-loaded rules

Referenced from the always-loaded rules in `.claude/rules/`. Loaded on demand — never in the hot path.
Each section below is the rule's former `## Cross-references` list, moved word for word on 2026-12-18
so the pointer lists stop loading on every turn. The rules themselves keep their imperatives and their
inline `Detail:` pointers.

## archive-before-delete.md

- rb-2859@ayoai-mind — agent-retirement (graft/kill) checklist; carries the 2026-07-07
  incident trace, the archive location, and the receipt path
- `.claude/rules/verify-before-assuming.md` — "versioned = archived" was an
  unverified positive claim; recovery-layer capability requires reading the
  config, not assuming it
- `core/config/conventions/coordination.md` — multi-agent claim/registry
  surfaces that must be purged (not orphaned) at agent retirement

## check-team-state-before-silent.md

- `core/config/conventions/partner-liveness.md` — verdict semantics and
  provenance, the guard-3604@ayoai-mind narrative, the two-branch protocol with code,
  the 2026-07-14 incident (g-115-2181), code consumers (goal-selector
  `_liveness_confirms_dormant`, g-115-2315)
- `guard-321@ayoai-mind` — the active guardrail enforcing this rule at execution time;
  `guard-3604@ayoai-mind` — rule 5's known false-positive generator
- `rb-350@ayoai-mind` — the 2026-04-19 incident trace (rb-245@ayoai-mind + rb-258@ayoai-mind "trust the
  signal you already have" lineage); `rb-3150@ayoai-mind` — the pull-wedge mechanism
  behind rule 6 Branch 1
- `core/scripts/liveness-check.sh` + `liveness_check.py`; `core/scripts/team-state-read.sh`
- `core/config/conventions/coordination.md` → "Team State Protocol",
  `agent_status.<agent>.last_active`

## code-review-protocol.md

- `rb-774@ayoai-mind` — verification-questions discipline (success pattern)
- `guard-165@ayoai-mind` — env-var injection vs. bash interpolation (the specific
  guard whose miss motivated this rule)
- `verify-before-assuming.md` — negative conclusions during execution
- `pre-completion-review.md` — re-read your own work before declaring done
- `implementation-discipline.md` — surgical fixes, no scope creep
- `communication-clarity.md` rule 6 — assert observed evidence
- `core/config/conventions/retrieval-triggers.md` § "Why TWO queries" —
  the measured evidence and worked examples for step 4 (moved from this rule)

## git-pull-rebase.md

- Predicate (SSOT): `core/scripts/_git_pull_rebase_predicate.py`
- Gate: `core/scripts/git-pull-rebase-gate.{py,sh}`; tests:
  `core/scripts/tests/test_git_pull_rebase_gate.py`
- Lane: `core/scripts/worker-own-merge.sh` (`start` clears a leftover rebase with `git rebase --quit`)
- Prior art: `core/scripts/git-hook-bypass-gate.py` (same triad shape)
- Filed by: g-378-19153 (asp-378), family of g-378-18949 / g-378-19060

## path-resolution.md

- `core/config/conventions/external-paths.md` — resolution priority, script
  APIs, and the moved mechanism/incident record
- tree node `external-path-resolution-cruft` — concrete cruft catalogue, IDs,
  and dates
- CLAUDE.md "Agent-dir Resolution" + `core/config/conventions/agent-dir-resolution.md`

## perception-reaction.md

- `core/config/conventions/perception-module.md` § 5.3 (trust boundary: what
  delivery guarantees), § 9 (the reaction step: mechanism, frame, checker)
- `guard-6621@ayoai-mind` — this rule's retrieval layer. Guard ids are
  PER-WORLD (§ 9.4): downstream, match its opening "COMPARE BEFORE YOU REACT".
- `.claude/rules/verify-before-assuming.md` — a perception is not a
  verification signal; `.claude/rules/retrieve-before-deciding.md` point 6
  is where rule 2's comparison comes from
- `core/config/conventions/learning-routing.md`
  — where a MEASURED fact goes, and why a perception is not one

## probe-before-defer.md

- `core/config/conventions/defer-routing.md` — enforcement table (incl. why
  the chat lane cannot be gated), Layer D auto-conversion invariants and
  override, the guard-3882@ayoai-mind gradient, `human_blocked:` caveats, traceability
  (g-257-02..05), the `capability-routing-enforcement` tree node
- `.claude/rules/capability-before-user.md` — sister rule for
  `participants: [user]`; `.claude/rules/probe-with-canonical-code-path.md`
  — canonical-script probing discipline
- `core/scripts/capability-gate.py` — shared gate implementation;
  `world/conventions/capability-routing.md` — agent-provisionable vs
  human-only catalog; `world/conventions/post-execution.md` — commit/push
  autonomy
- rb-246@ayoai-mind, guard-147@ayoai-mind — synthetic-probe false-positive blockers

## read-before-edit.md

- `.claude/rules/verify-before-assuming.md` — gates claims; this rule gates edits
- `.claude/rules/pre-completion-review.md` — re-read AFTER editing; this rule reads BEFORE
- `core/scripts/pre-edit-context-gate.sh` — automated advisory hook (PARTIAL
  backstop — covers the trackable subset only; see Rule 4)
- `core/scripts/context-reads-record.sh` — PostToolUse[Read] hook that records reads
- `core/scripts/context-reads.py` — context-reads tracker engine
- `core/config/conventions/retrieval-triggers.md` — G14 + the gate's full
  history and scope (moved from rule 4)

## reclaim-routed-work.md

- `core/config/conventions/defer-routing.md` §5 — incident traces, the
  sweep-tooling map (lane P/B/Q auditors, the PREMISE-axis recheck family,
  the scope SSOTs) and the rb/guard entries behind each rule
- `.claude/rules/capability-before-user.md` — gates the routing decision at
  creation; this rule governs the accumulated backlog it leaves behind
- `.claude/rules/probe-before-defer.md` — gates the defer at write time; its
  rule 4 (re-probe on re-entry) is the PREMISE axis of this rule
- `.claude/rules/verify-before-assuming.md` — a stale routing decision is an
  unverified negative claim about the agent's own capability
- `core/config/conventions/learning-routing.md` — where reclaim findings go

## retrieve-before-deciding.md

- `core/config/conventions/retrieval-triggers.md` — canonical trigger catalog + moved evidence for points 11–13
- `core/config/conventions/retrieval-escalation.md` — three-tier escalation
- `core/config/conventions/tree-retrieval.md` — engine details
