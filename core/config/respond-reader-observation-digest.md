# Respond Reader-Mode Observation Digest (Step 4b, Reader-Mode Observation Surfacing)

Referenced from `.claude/skills/respond/SKILL.md` Step 4b. Loaded on demand — only when
Step 1's Mode is `reader` (any State, so observer sessions too), never in the other modes.
Moved word for word from the skill; the heading, the rationale pointer and the reader-mode
gate stay in the skill.

```
MODE = Step 1's Mode

IF MODE != "reader": SKIP this section (other modes handle the
                     observation via Step 6/6.5/7.5e directly).

During Step 4 retrieval, if the agent noticed any of:
  - Tier-1 result is older than the file's actual mtime (tree.last_updated
    earlier than the source file's last edit date)
  - Two retrieved nodes contradict each other on the same fact
  - Tier-2 (codebase) result contradicts Tier-1 (tree) on a specific value
  - A node's `confidence` field is stale-looking (high confidence on a
    topic the codebase appears to have rewritten)

THEN append a one-line note to the response, in the form:
  "(reader-mode observation: <node_key> / <what's odd>. To capture this,
   switch to assistant via `/start <agent> --mode assistant` then run
   `/encode-session`.)"

Surface AT MOST ONE observation per turn — repeated reader-mode nudges
become noise. Pick the highest-impact one.

IF no observation noticed: omit the note (default — most turns have none).
```

This is conversational only; no scripts called, no files written. Reader
mode's no-write contract is preserved.
