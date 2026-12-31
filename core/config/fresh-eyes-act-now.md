<!-- fresh-eyes act_now branch: read by .claude/skills/fresh-eyes-review/SKILL.md and .claude/skills/fresh-eyes-program/SKILL.md Phase 5.5 only when self-assess-and-decide.sh returns act_now. Moved here verbatim from those phases (LLM-reduction item 552, 2026-12-26), so a fresh-eyes load does not carry a branch taken on 1 of 192 fresh-eyes-review and 1 of 24 fresh-eyes-program decisions in the 30 days to 2026-12-26. Each section holds its skill's act_now text as it stood; the program section's first paragraph sat in that skill's Phase 5.5 just after its two opening sentences ("Classify the review outcome ..." and "No escalation to the user ..."), which stay in the skill. -->

## fresh-eyes-review

- **`act_now`** — apply the Self edit inline via the existing autonomous
  edit path (Edit tool on `agents/<agent>/self.md`). The Phase 2 hooks
  (`evolution-prepare.sh` → `evolution-record.sh`) write a stub;
  invoke `bash core/scripts/evolution-complete.sh --latest-stub
  agent_self --reasoning "<≥80-char rationale citing fresh-eyes briefing
  signals + Phase 3 evidence>" --signal-source fresh-eyes-review
  --signal-evidence '[{"type":"fresh-eyes-review","id":"<briefing-id>"}]'` to
  finalize (a material change exits 6 without one evidence element). The
  finalize itself posts the decisions-board entry and, for a material Self
  edit, emails the owner (`guard-380`): never hand-post (`guard-4140`).

## fresh-eyes-program

For fresh-eyes-program, an `act_now` decision applies the `world/program.md`
edit inline and it finalizes IMMEDIATELY (status=final), then posts a
`program-change` entry to the `decisions` board for POST-HOC partner review —
the guard-380 "notify after, revert if wrong" model. Partners read the
decisions-board post during `/prime` Phase 2 and revert via git if they
disagree. NOTE: the cross-agent *pre-ack* flow documented in
world/conventions/self-program-evolution.md Phase 6 (propose → partners
ack/reject → finalize) is **DESIGNED BUT NOT IMPLEMENTED** (g-115-1619 verified
2026-06-23: `program-change-propose.py` + `program-ack-sweep.py` were never
built). Do NOT assume an `act_now` Program edit sits in `awaiting_acks` — it is
live the moment `evolution-complete.sh` finalizes it. The LLM applies the Edit;
`evolution-complete.sh` finalizes it AND posts the `program-change` entry to the
decisions board itself. Do NOT post it by hand: a second post duplicates the
entry partners review (guard-4140). Read the decisions board and confirm the
entry is there instead. (Corrected 2026-12-19: this said the script does not post.)

- **`act_now`** — apply the Program edit inline via Edit on
  `world/program.md`. The Phase 2 hooks
  (`evolution-prepare.sh` → `evolution-record.sh`) capture as a
  program-evolution stub; invoke `bash
  core/scripts/evolution-complete.sh --latest-stub program --reasoning
  "<≥80-char rationale citing fresh-eyes-program briefing signals + Phase
  3 evidence>" --signal-source fresh-eyes-program` to finalize. For
  material classification, `evolution-complete.py` finalizes the edit
  immediately and posts a `program-change` entry to the `decisions` board
  for post-hoc partner review (guard-380 model). The D2 cross-agent pre-ack
  flow (`program-change-propose.py` → `awaiting_acks` → `program-ack-sweep.py`)
  is **NOT IMPLEMENTED** (g-115-1619) — the edit is live on finalize, not
  pending ack.
