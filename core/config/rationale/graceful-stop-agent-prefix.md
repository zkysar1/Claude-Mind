# Rationale: the explicit MIND_AGENT prefix in the graceful-stop sequence

Referenced from `.claude/skills/aspirations-graceful-stop/SKILL.md` Phase GS-2
(D1-D7). Why every call there keeps its explicit `MIND_AGENT=<agent>` prefix.

## Why it is not redundant

(1) D6 deletes the `.active-agent-$SID` binding file at end-of-sequence, so any
script call after that line would lose the PreToolUse hook's auto-inject source
(bug traced 2026-04-22: D7's `session-mode-set.sh` fired without a prefix right
after D6's binding delete, hit "no agent active", and was retried with the
explicit prefix as a workaround).

(2) Belt-and-suspenders against hook cold-start timeouts (same rationale as the
/start IDLE-branch Step 2). Mirrors the pattern in the
`.claude/skills/start/SKILL.md` autonomous sub-path.

## Cross-references

- `.claude/skills/aspirations-graceful-stop/SKILL.md` Phase GS-2: the consumer
- `core/config/rationale/graceful-stop-lease-renewal.md`: the sibling extraction
