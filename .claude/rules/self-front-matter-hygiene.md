---
description: "Editing an agent's self.md: keep last_update_trigger one line, and READ the file before trimming it on byte count."
paths:
  - "agents/*/self.md"
  - "agents/**/self.md"
---

# Self Front-Matter Hygiene

Moved word for word from `.claude/rules/self.md` on 2026-12-18 and scoped to
`agents/*/self.md`, so it loads when an agent's self.md is touched rather than
on every turn.

## Front-Matter Hygiene (read-cap prevention)

`last_update_trigger` MUST stay a SINGLE concise entry — one line / one
sentence naming what prompted THIS change. Do NOT:
- accumulate an inline `PRIOR:` chain of past triggers, or
- write a multi-paragraph decision narrative into the field.

History is already preserved by `previous_revision_id` (the revision-chain
pointer) + the git history of `agents/<agent>/self.md` + the journal/experience
archive — the front matter does not need to re-carry it. An unbounded
`last_update_trigger` re-grows self.md past the ~25k-**TOKEN** Read-tool cap
(guard-1478@ayoai-mind — TOKENS, **not bytes**; ~25k tokens is roughly 100k bytes, so a
28k-BYTE self.md is at ~28% of the cap and reads WHOLE), which
truncates post-compaction identity restoration (Session Start Protocol Phase
-0.5d) at a fraction of the file. Narrative detail belongs in the journal,
not the front matter. Enforced at edit time by `guard-380@ayoai-mind` action_hint step 4.

Do NOT trim a self.md on byte count alone — READ the file first and check
whether the final line came back (guard-4689@ayoai-mind). The ~4 B/tok ratio is an
unverified upper bound; id-dense markdown tokenizes far denser (measured as
low as 2.228 B/tok). Measurements, the falsified floor, and the 2026-07-31
trim incidents: `core/config/rationale/self-front-matter-hygiene.md`
(g-115-1687, rb-2077@ayoai-mind, g-115-7060).
