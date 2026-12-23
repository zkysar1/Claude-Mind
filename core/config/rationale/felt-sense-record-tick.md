# Rationale: Felt-sense Phase 8 (stamp the tick, write the report, journal the sweep)

Referenced from `.claude/skills/felt-sense-checkin/SKILL.md` Phase 8 and
`core/scripts/felt-sense-record.py`. Since LLM-reduction item 439 one call,
`felt-sense-record.sh`, runs `fresh-eyes-record-tick.sh last_felt_sense_checkin`
(still the only writer of that slot), creates `agents/<agent>/temp/drained/` and
prints the report path and the `journal_file` value from one clock read. The
skill keeps the rule each step obeys; the history that shaped each step is kept
here, verbatim from the skill as of that move, so the reason stays findable.
What the script owns: the order of the steps, the timestamped file name and the
agent-relative journal path. What stays with the model: the summary's content,
the journal entry's `key_events` and `tags`, and the `journal-add.sh` call, which
is still the skill's terminal action.

## The stamp is load-bearing (g-240-60, g-001-189)

**Critical invariant**: the stamp write is LOAD-BEARING. The cadence gate
reads `last_felt_sense_checkin` to decide whether to fire again. If this
step silently fails, the gate re-fires every iteration. Use the
`fresh-eyes-record-tick.sh` wrapper (NOT raw `printf | wm-set.sh`) — the
wrapper has `set -euo pipefail`, writes the slot atomically, AND verifies
the slot is non-null after the write (exits 1 on silent write failure).

Same failure-mode lesson as fresh-eyes-review and fresh-eyes-program (see
g-240-60 incident family in fresh-eyes-program SKILL.md Phase 8). The
2026-04-23 → 2026-04-25 felt-sense window produced 4 archived reports,
each claiming "first-fire last=0" — confirming the raw `printf | wm-set.sh`
path was silently dropping ticks. g-001-189 reproduces and documents.

## The report goes straight to drained/ (g-115-1838)

The comment on the skill's old `Write:` line, verbatim:

```
Write: agents/<agent>/temp/drained/felt-sense-<YYYY-MM-DDTHH-MM-SS>.md  # full 7-lane summary — written STRAIGHT to the drained/ archive (g-115-1838): the 7 lanes already wrote all durable value to the 6 stores + Self DURING the sweep, so this summary is archival-by-design and must NOT enter the /drain-temp queue as already-encoded slush
```

## The report name carries HH-MM-SS (g-115-3320)

The comment under that line, verbatim. `felt-sense-record.py` now builds the
name from one clock read, in the same `%Y-%m-%dT%H-%M-%S` form.

```
  # TIMESTAMP, not date-only. Use `date +%Y-%m-%dT%H-%M-%S` (hyphens, not colons —
  # Windows filesystem compatibility). The cadence is goal-COUNT based, not daily,
  # so a productive day crosses it more than once and the later sweep's Write
  # silently CLOBBERS the earlier sweep's report. Observed 2026-07-26, which
  # carried THREE fires: 02:38 (diff=146 catch-up), 13:17 (diff=77), and 14:42
  # (diff=75). Only the Write tool's read-before-write guard caught it.
  # /fresh-eyes-review Phase 4 already carries this exact fix ("Timestamp includes
  # HH-MM-SS so multiple same-day invocations do not collide"), and
  # felt-sense-2026-07-19T18-36-00.md already used the form — so the convention
  # existed and Phase 8 simply never adopted it.
  # Worth keeping the same-day pair: it is exactly when the two reports are most
  # worth comparing. The 14:42 sweep's Lane 7 finding was a RECURRENCE of the
  # 13:17 sweep's, and that recurrence was the signal a single report cannot carry.
  # (g-115-3320. Found and fixed independently by two agents within hours — the
  # merge conflict between the two fixes is what surfaced the 07-19 precedent.)
```

## journal-add.sh takes stdin JSON, and journal_file is agent-relative (g-115-5880, g-335-311)

The comment under the skill's old `journal-add.sh` call, verbatim.
`felt-sense-record.py` now prints the agent-relative value it describes.

```
  # NOTE: journal-add.sh actual API is stdin-JSON only — no --kind / --summary
  # flags, AND no positional either. This line read `journal-add.sh stdin JSON {...}`
  # until 2026-08-11 (g-115-5880 sweep): the script REFUSES a bare `stdin` argument
  # ("'stdin' is not a CLI flag for this script"), so every sweep that copied the
  # call line burned a failed call before falling back to the plain pipe. The
  # correcting NOTE directly below it was already there and already right — a
  # correct comment beside an incorrect executable line loses, every time, because
  # the executable line is what gets copied. Confirm with `journal-add.sh --help`:
  # "the record is JSON on STDIN; there are NO field flags." The .md narrative file is written separately (see journal.md
  # convention). This skill writes both: the 7-lane summary at
  # agents/<agent>/temp/drained/felt-sense-*.md AND the index entry via journal-add.sh.
  # journal_file is AGENT-RELATIVE: the bound agent's name followed by
  # `/journal/YYYY/MM/YYYY-MM-DD.md`, carrying NO `agents/` prefix. The `{agent}`
  # placeholder form matches core/config/conventions/journal.md, which states the
  # same contract; the angle-bracket form is deliberately avoided here because
  # check-no-bare-agent-prefix.sh Class 1 has no backtick exemption (Class 2 does)
  # and reads it as a filesystem path reference — which this field VALUE is not.
  # That asymmetry is a real gate gap, filed as g-115-3496; this wording is the
  # local workaround, not the fix.
  # The daemon validator (mind_api/src/store_registry.py STORE_REGISTRY["journal"]
  # + _journal_validate) is ground truth, NOT this doc — rb-130 / g-001-53.
  # This line carried the `agents/` prefix until 2026-07-27 (g-335-311
  # felt-sense), the same drift already fixed in core/config/conventions/journal.md
  # and guarded by verify-learning Section JDV.
  # Measured while writing this sweep's own entry: an input of bare
  # `journal/YYYY/...` is ACCEPTED and NORMALIZED — it stored as
  # `zeta/journal/2026/07/2026-07-27.md`. So the bare form is not an error, but
  # the canonical stored shape carries the agent name; write it explicitly rather
  # than relying on normalization.
```
