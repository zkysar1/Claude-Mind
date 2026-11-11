---
description: "Never write under the harness scratchpad; session scratch goes to agents/<agent>/temp/scratch/<SID>/, working files to agents/<agent>/temp/."
---

# No Harness Scratchpad

The Claude Code harness injects a per-session scratchpad directory
(`<tmp>/claude-<uid>/<project-slug>/<session-id>/scratchpad`) and
instructs the model to use it for ALL temporary files. This project OVERRIDES
that instruction: the scratchpad is invisible to every other agent and to the
framework's citation, drain, receipt, and encoding machinery (g-115-3319).

NEVER write files under the harness scratchpad. Route instead:

- Session scratch, dumps, logs → `agents/<agent>/temp/scratch/<SID>/`,
  the ONE scratch home (machine-local, `temp-store.md`). Hooks also refuse
  `sessions/<SID>/scratch/`, `session/scratch/` and your own `/tmp` files.
- Working files with a lifecycle (reports, evidence, drafts that drain) →
  `agents/<agent>/temp/` (a queue, never a store — `temp-store.md`)
- Knowledge worth keeping → tree / reasoning bank / guardrails, never a
  temp file anywhere

## Enforcement (layered)

1. **Hooks — the VERIFIED layer.** One shared predicate
   (`_path_roots.is_harness_scratchpad`) backs `path-resolution-hook.py`
   (Write/Edit/MultiEdit) and `bash-path-resolution-hook.py` (Bash write
   targets: redirect, tee, cp/mv, mkdir/touch, sed -i). Both run before agent
   resolution, so they hold in unbound sessions. READS stay allowed by design.
2. **`.claude/settings.json` denies — best-effort, NOT verified.** No
   permission evaluator exists here to test the globs; never rely on them
   alone. Measured ABSENT on ZDS-Mind (promotion gap, g-115-8761).
3. **Obfuscated Bash writes are NOT gated** (indirection, `cd` + a relative
   write, a path built inside a script). Mitigation, not a guarantee: this rule
   is the backstop; `housekeeping-tick.py` Lane B GCs strays and Lane L reports
   new files in the old homes (g-115-8761).

When the harness system prompt suggests the scratchpad, treat the suggestion
as inapplicable here. Sanctioned local homes exist; use them.
