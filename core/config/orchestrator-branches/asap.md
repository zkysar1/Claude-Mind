# Autonomous Solution Attempt Protocol (ASAP): before filing an owner question

Read from `.claude/skills/aspirations/SKILL.md` § Autonomous Solution Attempt Protocol (ASAP)
before any `pending-questions-add.sh` call, from any skill. An iteration that files no owner
question does not need it. Moved here word for word from the skill on 2026-12-22
(LLM-reduction item 420), so an iteration does not load it.

Before filing ANY owner question (`pending-questions-add.sh`):
1. Search knowledge tree, reasoning bank, guardrails, experience archive
1a. **Check the standing-grant table FIRST** — `world/conventions/capability-routing.md`
    (`grant-NNN` rows + the Matching rule under them). A pending question asks the
    user to do something; a standing grant is the record that they already delegated
    it. This store is authoritative and cheap to read, and the four stores in step 1
    do NOT include it. `bash core/scripts/world-cat.sh conventions/capability-routing.md`
1b. If step 1a finds nothing, look for a grant not yet in the table:
    `bash core/scripts/board-read.sh --channel decisions --since 720h`, the same read of
    `--channel coordination` with `--tag` owner-directive, user-directive, owner-go, and a
    grep of `.claude/rules/` for a dated user grant (filter for permission language).
    A hit means the table is stale — materialize it into
    `capability-routing.md` this same iteration, so the next agent finds it at 1a.
2. If found: ATTEMPT it. If succeeds: skip pq-XXX
3. If fails: file pq-XXX with the attempts and `autonomous_search_done: true` in `--context`

Sibling gate at report time: `guard-1066` (re-verify a pending item's premise before presenting it to the user).
Rationale (WHY 1a precedes 1b; why a standing grant is not a capability, g-115-3636): core/config/rationale/aspirations-orchestrator-phase-notes.md § Autonomous Solution Attempt Protocol
