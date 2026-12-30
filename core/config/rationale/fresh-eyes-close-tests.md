# Rationale: the tests behind /fresh-eyes-close

Moved word for word from `.claude/skills/fresh-eyes-close/SKILL.md` § Verification on 2026-12-27
(LLM-reduction item 575, main at db8e0ead0f). They are the commands a maintainer runs after changing
the verdict producer, the check 1 delivery probe or `close-review-inputs.py`; a reviewer running the
skill never runs them, so every review loaded them for nothing. The skill's Chaining list points here.

```bash
STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_close_review_verdict_producer.py
# The delivery probe block in check 1, run line by line on a fixture origin:
py -3 -m pytest core/scripts/tests/test_fresh_eyes_close_delivery.py
# close-review-inputs.py, which builds the check 1 and check 2 inputs:
py -3 -m pytest core/scripts/tests/test_close_review_inputs.py
```
