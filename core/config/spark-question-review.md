# Spark Question Review

Referenced from `.claude/skills/aspirations-spark/SKILL.md` → Spark Check →
"Adaptive Spark Questions". Loaded on demand — never in the hot path. It runs
once every `evolution_rules.review_interval_sessions` sessions, after the skill
has run `spark-review-plan.sh`; "its" below means that script's output.

Moved word for word from the skill on 2026-12-24 (LLM-reduction item 486), so
every spark run reads these steps only when a review is due.

- Retire each id in its `retire` list
- Fill `open_slots` from `candidates`, highest category need first
- Log the change via `echo '{"date":"<today>","event":"spark","details":"spark-question review: retired {id} (yield_rate {rate}); promoted {candidate-id}"}' | bash core/scripts/evolution-log-append.sh`
