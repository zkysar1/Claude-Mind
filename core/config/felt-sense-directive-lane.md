<!-- felt-sense directive-lane riders: read by .claude/skills/felt-sense-checkin/SKILL.md Phase 7 ("Measure before narrating the feeling") only when the trend about to be asserted is directive-lane compliance, before reporting the `directive-lane-share.py` number. Moved here verbatim from that phase (LLM-reduction item 488, 2026-12-25): the riders that followed the `directive-lane-share.py` command, then the 2026-07-28 alpha incident paragraph and "Sibling precedent", so a felt-sense load does not carry them. "The bullet above" in rider (b) is the phase's trend bullet that runs `felt-sense-window.sh`; "THIS phase" in rider (c) is Phase 7. -->

  Two non-negotiable riders. **(a) guard-1944 — run it TWICE, but the SECOND
  run changed meaning on 2026-08-14 (g-115-6133) and this rider was stale
  within hours.** It used to read: "`DEFAULT_LANE` is the directive's literal
  ids (asp-335, asp-334), which is not necessarily your product vertical;
  re-run with `--lane <your own vertical>`." The default is no longer a
  literal — `lane_source` now reports `derived-from-strategic-focus` and the
  derived set already spans the verticals the old rider told you to add by
  hand (measured same day, zeta: `[asp-326, asp-335, asp-350,
  asp-362]`). So re-running with "your own vertical" now re-measures what the
  default already covered. **READ `lane_source` FIRST and let it pick the
  second run**: `derived-from-strategic-focus` → the second run is
  `--lane asp-335,asp-334` (LEGACY_LANE, named in the script's own `--help`),
  which is what keeps your point comparable to every hand-recorded point
  before 08-14; an `explicit-flag` or literal default → the original rider
  stands and the second run is your vertical. Either way report BOTH, never
  one alone under its printed label — that half is unchanged and is the whole
  point of the rider. Measured spread on the same instant, 7d: derived
  25.4% by aspiration-id / 38.7% by work_class, legacy 19.0% / 37.3% — a
  6.4pp swing from the lane definition alone, so an inherited series point
  compared against a differently-derived one is not a trend. **(b) guard-2692 —
  never use `--series`** to reconstruct history: `lastAchievedAt` is
  last-write-wins, so retrospective windowing erases earlier recurring closes
  and its output must not be pasted into a durable node as history. Take ONE
  live point and append it; the hand-recorded points are the only real series.
  Measured 2026-08-05 (zeta, Linux 6.8.0-136-generic): a hand-rolled
  9-point "trend" over `completed_at` + `completed_by` read 39.3% (68/173) and
  rising, and was one edit away from being filed as a correction to self.md.
  The canonical script at the same instant read **19.1% (38/199)** default /
  **24.6% (49/199)** own-vertical — both breaching the 33.3% floor, matching
  the series' independently-recorded N=40 point (19.6%) to within 0.5pp. The
  hand-rolled series was the artifact; the series was right. Note the trap's
  shape: the bullet above was *followed*, and following it is what produced
  the wrong number.
  **(c) `ordering_ok` is a NARROW predicate — never read it as "infra
  dominates my work".** It computes exactly `lane > infra` (`share()` in that
  script), so it is silent about `other`, and `other` is where a whole product
  vertical can sit. Product work is `lane + other`. Measured 2026-08-11 (echo,
  `uname -r` 6.8.0-137-generic), 7d: lane 76, infra 78,
  other 40 — `ordering_ok: False` on a window where product (116) exceeds
  infra (78) by half again. Reporting that boolean as pain would have been
  false in the direction that matters. The script's own `share()` comment
  documents this (it was measured on foxtrot 2026-08-04 and the label, not the
  predicate, was fixed) — but nothing in THIS phase said to read `other`, so a
  reader following these riders alone hits the trap the script already knows
  about. Report the four numbers, not the boolean: a genuine infra tilt looks
  like `infra > lane + other` (my 48h: infra 41 vs 30), which is a different
  and much rarer condition than `ordering_ok: False`.

Measured 2026-07-28 (alpha): a Lane 7 finding of "nine consecutive framework
closes against a standing product directive" was about to be filed as
MATERIAL. The window was actually 31 asp-115 / 30 asp-335 across 65 closes —
balanced; the perceived run was the last 8. The accompanying claim that the
standing directive is not scored was refuted by one grep
(`goal-selector.py` `load_strategic_focus` + `strategic_focus_boost`,
g-115-3136). Both errors pointed toward the MORE dramatic, more self-critical
finding — treat that direction as the tell, not as evidence of rigor. A
finding that flatters the narrative of vigilance earns the same probe as one
that flatters performance.

Sibling precedent: `/fresh-eyes-review` Phase 2.2b already carries this
discipline (guard-1428, plus its completed_date-vs-lastAchievedAt counting
rule) because it makes the same kind of claim. This lane had no measurement
step at all — a guard present on one scan and absent from its twin, the same
shape Phase 3 above documents (g-335-315).
