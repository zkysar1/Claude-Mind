---
description: "Every SKILL.md needs a ## Return Protocol section and must end on a Bash or Skill call; only the listed user-only skills are exempt."
paths:
  - ".claude/skills/**"
---

# Skill Return Protocol Section

Moved word for word from `.claude/rules/return-protocol.md` on 2026-12-18 and
scoped to `.claude/skills/**`, so it loads when a skill is written or edited
rather than on every turn. The one change: "pointing to this file" now names
`.claude/rules/return-protocol.md`, the file the section points to.

## Required SKILL.md section

Every skill under `.claude/skills/*/SKILL.md` MUST:

1. Include a `## Return Protocol` section pointing to `.claude/rules/return-protocol.md`, AND
2. End its final procedural step with a Bash or Skill tool call — never with a
   text summary, `Output:` block, or `✶ Insight` paragraph as the last output.
3. For the orchestrator (`/aspirations`), that final tool call MUST be
   `Skill(aspirations)` with `args='loop'` once `iteration-close.sh
   --phase productivity-check` OR `recurring-close.sh` has printed the
   `═══ ITERATION COMPLETE ═══` imperative. For every other skill, it is Bash.

EXCEPT for the hard-exempt user-only skills that never run inside the aspirations
loop:

- `start`, `stop`, `open-questions` — user control commands
- `tree-reader` — portable read-only viewer, not invoked from the loop
- `init`, `review`, `security-review` — Claude Code built-in commands (not in
  this repo but listed here for completeness)

Do NOT rely on `user_invocable` / `user-invocable` front matter as the
discriminator — it is spelled inconsistently across the repo (underscore on
forged skills, hyphen on base skills) and is not the field `/verify-learning`
checks. Hybrid skills (agent-completion-report, backlog-report, priority-review,
verify-learning) are NOT exempt — they can be invoked mid-loop and so need the
section.
