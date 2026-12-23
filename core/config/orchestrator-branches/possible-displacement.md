# Orchestrator Phase -0.5c.1: reading the `possible-displacement` verdict

Read from `.claude/skills/aspirations/SKILL.md` Phase -0.5c.1 only when the stranded-claim
sweep's output holds a record with `verdict == "possible-displacement"`. On every other
iteration the sweep prints no such record and this reading does not apply. The verdict is a
prompt to check, never a conclusion to act on: do not abort or release on it before following
the block below. Moved here word for word from the skill on 2026-12-22 (LLM-reduction item
417), so an iteration does not load it.

```
# READING THE `possible-displacement` VERDICT (g-306-142) — IT IS A PROMPT TO
# CHECK, NEVER A CONCLUSION TO ACT ON.
# The ordinary case (a peer instance legitimately holds it and I never worked it) is the COMMON firing;
# no box-local store separates it from displacement.
displacement_seen = any record in the sweep output with
                    verdict == "possible-displacement"
IF displacement_seen:
    Bash: `board-read.sh --channel coordination --since 24h`
    Look for a claim post on that goal_id from a DIFFERENT session_id — claim
    posts are append-only, so BOTH claims survive the merge overwrite that
    destroyed the evidence in the claim record itself (guard-1460).
    IF such a post exists AND its session is live:
        You were displaced. ABORT your work on that goal and do NOT re-select
        it this iteration. Do NOT release the claim — post-merge it belongs to
        the WINNER, and releasing would re-open the goal to a third instance,
        widening the conflict you just detected.
    ELSE:
        Ordinary peer-claim case. Continue the iteration unchanged.
# NEVER wire an automatic abort onto this verdict: under the ordinary reading
# it would abort a peer's legitimate work on every firing. The sweep stays
# report-only for the same reason — the consumer is this orchestrator, not the
# script. g-306-143 owns finding a sound per-session discriminator; only if
# that lands may this branch be strengthened.
# Rationale: core/config/rationale/possible-displacement-verdict.md
```
