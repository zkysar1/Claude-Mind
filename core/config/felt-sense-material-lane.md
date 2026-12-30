<!-- felt-sense Material lane: read by .claude/skills/felt-sense-checkin/SKILL.md Phase 7 ("Classify your answer") only when the answer classifies as **Material** (new primary drive, role change, added/removed operating principle or agent-provisionable action, multi-paragraph rewrite). Moved here verbatim from that bullet (LLM-reduction item 551, 2026-12-26): the steps that followed its classification, from the read of the current Self to the "SELF EVOLUTION" log line, so a felt-sense load does not carry them. The classification itself, and the Cosmetic and "Nothing surfaces" bullets, stay in the skill. verify-learning row 10003 lists this file among the self.md edit sites. -->

  Read `agents/<agent>/self.md` — current Self content
  Edit `agents/<agent>/self.md` — update body AND front matter in the same Edit:
    last_updated: <today (YYYY-MM-DD)>
    last_update_trigger: felt-sense-material
  # Phase 2 hooks (evolution-prepare -> evolution-record) captured the Edit
  # as a self-evolution.jsonl stub with status=awaiting_completion. Finalize
  # via the canonical primitive — Phase 5 auto-posts decisions board AND
  # auto-emails user for material self edits (replaces the manual
  # forged-skill invocation that prior versions of this lane used; see bible
  # §2.4.3 — 4 mirror sites collapsed in Phase 7b).
  Bash: bash core/scripts/evolution-complete.sh \
      --latest-stub agent_self \
      --reasoning "<>=80-char rationale citing the felt-sense Material finding and the Self drift it addresses>" \
      --signal-source felt-sense-material \
      --signal-evidence '[{"type":"felt_sense_finding","id":"<finding-summary-or-id>","outcome":"applied"}]'
  Log: "SELF EVOLUTION (material via felt-sense, audited): {summary}"
