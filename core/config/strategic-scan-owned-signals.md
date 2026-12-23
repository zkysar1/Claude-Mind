# Strategic Scan: Owned-Signal Markers and the S2a Attach

Read by `.claude/skills/aspirations-strategic-scan/SKILL.md` on demand. Phase S2 reads
§ S2a on a COMPUTED pass (Step 0.5 printed "LEDGER OWNER: yes") and after a by-hand S2a:
it holds the attach and its stop condition. § S1 is the history behind Phase S1's
owned-finding line, read only to re-examine that finding. A REUSED pass reads neither.

Moved word for word from the skill on 2026-12-22 (LLM-reduction item 442), so a scan
that reuses the snapshot, which is most of them, reads about 4 KB less. The skill still
says, on every pass, that both findings are owned, that no goal is filed about them,
when the attach runs, and that it goes through `goal-field-append.sh --skip-if-present`.
In § S1, "the zero-guard below" means the zero-guard WARN described under Phase S1's
selection call (`strategic-scan-sensors.py`). In § S2a, the signal is S2a's
stale-frontier-node count, from Step 0.5's snapshot or the fallback file's by-hand S2a.

## § S1

```
# ⛔ ALREADY OWNED — DO NOT RE-FILE. The header used to read "KNOWN-INERT"; that
# is FALSIFIED as of 2026-08-16 — the `achievedCount` gate is LIVE (echo;
# both files in one call: summary 36 of 220 carry the key and 34 clear `>= 2`, so
# S1 selects ~34 sensors/scan; the full compact carries 92/74). The prior
# 0-of-2437 reading (zeta, 2026-08-12) was real and is SUPERSEDED; when and
# why the field appeared is unmeasured — do not assert a cause. A recurrence now
# announces itself via the zero-guard below rather than printing as health.
#
# OPEN OWNERS (re-verify before acting): **g-115-3215** — the cross-agent
# blindness, now the LIVE one; g-115-5318 (8 of 10 recurring goals have <2
# experience records; COMPLETED 2026-11-23). g-115-3246 CLOSED 2026-08-21: its S1 premise expired with
# the FALSIFIED line above, and it shipped the zero-guard below.
#
# This marker exists because the ritual honestly recomputes S1 every scan, so with
# nothing here saying the finding is known, each pass re-derives it as new — the
# guard-1984 shape (a guardrail cannot outvote the instrument it guards), so the
# note belongs in the INSTRUMENT, not in another goal (rb-7613). A suppression
# marker with no re-examination path makes the first suppression the last one
# forever (tree node `detector-dedup-lease-without-release`); the FALSIFIED line
# above is that release — RE-MEASURE, do not inherit.
#
# The old `lastAchievedAt is not None` substitute is NO LONGER NEEDED (it was a
# workaround for the absent field). Run the gate as written. Do NOT file a goal
# about the gate itself.
```

## § S2a

```
# ⛔ THIS SIGNAL IS ALREADY OWNED FIVE TIMES OVER — DO NOT FILE A SIXTH GOAL.
# Measured 2026-08-13 (foxtrot, hostname laptop-host, uname -r
# 6.6.87.2-microsoft-standard-WSL2): an owner search on this exact signal returns
# **5 goals**, all `asp-115`, all MEDIUM — g-115-3309 (skipped), g-115-3816
# (skipped), and **g-115-4132 / g-115-5198 / g-115-5462 still PENDING**. Their
# titles carry the counts each scan happened to measure ("8 stale", "9 stale",
# "9 stale (30d+)"), which is the tell: this is one recurring signal re-filed
# under a fresh number every few passes, not five findings.
#
# This is the SAME shape S1 and S4a carry markers for, and the reason it kept
# recurring is that S2a did not: the ritual honestly recomputes the count every
# scan, and with nothing here saying it is known, each pass re-derives it as new
# (rb-7613; guard-1984 — a guardrail cannot outvote the instrument it guards, so
# the note belongs in the INSTRUMENT). S4a's marker cited g-115-4840, now CLOSED SKIPPED
# (read 2026-11-23): filing here still makes this block the second detector needing
# that consolidation.
#
# WHAT TO DO INSTEAD: report the split below as an observation, and if your
# measurement differs materially from the pending owners' stated counts, ATTACH
# it to the NEWEST pending owner (g-115-5198) rather than opening a new goal —
# their numbers are stale by construction (rb-5818), and a fresh count is worth
# more to whoever executes them than a sixth queue entry. Route nothing to S5.
#
# ⛔ STOP CONDITION ON THE ATTACH: gate on TOKEN PRESENCE, not judgment ("differs
# materially" holds on nearly every pass). Attach ONLY with:
#   goal-field-append.sh g-115-5198 progress_note s2a-<date>-<hostname> --value-stdin \
#     --skip-if-present "STRUCTURAL: N" --skip-if-present <hostname> [one per member key]
# `reason: reproduction` = all your tokens are there, nothing appended: route one
# row to `world/readings/strategic-scan-readings.md` instead. The text holds ONLY a
# NEW member key, a moved numerator or a falsified prior, never a histogram that
# advanced one day per calendar day.
# Rationale (WHY mechanical + the 13-append measurement behind it):
# core/config/rationale/s2a-attach-stop-condition.md
#
# AND READ THE SPLIT, NOT THE RAW COUNT, BEFORE JUDGING SEVERITY: the re-verify
# cohort is content DELIBERATELY re-verified, so those dates are the most
# trustworthy in the list, not the least (see the rise-reading paragraph in the
# fallback file's S2a).
# 2026-08-13: 26 raw / 8 re-verify / 18 suspect — a raw-26 signal overstates the
# real frontier drift by ~44%.
```
