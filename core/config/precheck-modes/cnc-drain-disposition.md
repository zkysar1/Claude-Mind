# Precheck Phase 0.5g.7: the per-row disposition protocol

Read from `.claude/skills/aspirations-precheck/SKILL.md` Phase 0.5g.7 before disposing the first
row, whenever the completed-not-closed slate or its peer leg has a row. Moved here word for word
from the skill on 2026-12-18 (LLM-reduction item 70), so an iteration whose slate is empty does
not load it. The bound, the empty-slate branch, the peer leg and the conservation line stay in
the skill; "the per-row protocol above" in its peer leg means this file.

```
FOR EACH slate row — DISPOSE IT. This is LLM judgment per goal, never a
predicate (guard-2852c: LENGTH IS NOT VERDICT; the note head is necessary,
not sufficient):
    1. READ THE RECORD, authoritatively — not the slate line — through the
       slate's COMPACT reader, never the raw record:
       Bash: bash core/scripts/completed-not-closed-slate.sh --show <goal-id>
       It prints status/holder/verification/description-head + `outcome_note`,
       which `--note-from` pages. It CANNOT page `progress_note` (re-reads
       its head, guard-6952); use goal-note-tail.sh. Do NOT use
       `aspirations-query.sh --goal-field id … --full` here (WHY:
       core/config/rationale/completed-not-closed-drain.md § Why the drain reads through --show).
       Re-check `status`/`claimed_by` on the first line of that read — another
       agent (or the recurring drain goal) may have disposed it since the slate
       printed. If it is no longer OPEN (in-progress/pending), now carries a
       `defer_reason`, or is now claimed by someone else, SKIP it and count it
       as `skipped-moved`.
    2. CROSS-RECORD CLAIMS (guard-3824 / guard-3880 — a note head structurally
       cannot settle a claim about a DIFFERENT record). If the note says a
       residue was "filed as / folded into / routed to / relayed to" something:
       open the named record and confirm the token it says was written is there
       (`completed-not-closed-slate.sh --show <other-id> --note-chars 600`, or
       the board / tree node). If the claim names NO id, that is the tell — a real filing has
       an id: FILE the residue yourself before closing (guard-3880: the reducer
       close is the LAST moment a relayed finding can acquire an owner). If the
       named record lacks the promised content, either write it now (cheap) or
       HOLD.
    3. DISPOSITION — exactly one of:
       CLOSE   — the note states completion AND the verification outcomes are
                 met on the evidence it cites (and step 2 passed). Close through
                 verify, so every close gate sees a drained close (g-375-146):
                 Bash: bash core/scripts/iteration-close.sh --phase verify --drain --goal <goal-id> \
                         --status completed --source <world|agent> --outcome <deep|routine> \
                         --key-finding "<one line, <=200 chars, from the note's own head>" \
                         [--outcome-note-file <copy of the note + your OUTCOME rows>]
                 # Your judgment is per outcome, so write it: a note without one
                 # "OUTCOME <n>: MET — <value>. Source: ..." row per outcome is
                 # refused by the closure-evidence gate. Append the rows to a copy
                 # of the note; an outcome you cannot source from here is a HOLD.
                 # rc 1 = REFUSED: the row stays open. Name the gate in the
                 # conservation line and --hold it, except a CLOSE REVIEW refusal,
                 # which the slate already holds until a verdict answers. rc 2 is
                 # a malformed call: fix it per its usage line and retry.
                 # Rationale (WHY the drain closes through verify): core/config/rationale/completed-not-closed-drain.md
       RELEASE — the note says work REMAINS against a future gate (elapsed
                 time, a deploy, a partner's leg) — release the claim AND write
                 the structured defer in the SAME step, never a bare release
                 (g-115-5177: a bare release re-arms re-execution of finished
                 work at rank 1 on fresh metadata):
                 Bash: bash core/scripts/aspirations-release.sh <goal-id> --source <world|agent>
                 Bash: bash core/scripts/aspirations-update-goal.sh --source <world|agent> <goal-id> defer_reason "precondition_unmet: <the gate, verbatim from the note>"
                 (on a `via-executed_by` row there is no claim: release is an
                 idempotent no-op that reports had_claim=false — not an error;
                 the defer write is the operative step)
                 (or `blocked` + blocker_ref if the note names an unfixable
                 blocker; `human_blocked:` only for a genuinely human gate)
       HOLD    — the evidence is genuinely ambiguous (note head is a title
                 echo, no verdict; a stated Phase 3.7 STRANDED hold; a claim
                 you cannot check now). RECORD it: an unrecorded HOLD is
                 re-served and starves every row behind it (WHY: core/config/rationale/completed-not-closed-drain.md
                 § Why a hold is recorded):
                 Bash: bash core/scripts/completed-not-closed-slate.sh --hold <goal-id> --reason "<one line>"
                 The row is held back for `hold_ttl_hours` (24h) and then
                 RESURFACES carrying its hold_count and last reason (a lease with
                 a release path, guard-3419 — never a permanent exclusion). On
                 the THIRD hold of one goal, file an Investigate rather than
                 hold again; the ledger touches no goal record.
    4. Re-read the record after the write (`--show <goal-id> --note-chars 0`)
       and confirm the status you intended landed on its first line (the echo
       is not proof; own-cloud writes can be lost silently).
```
