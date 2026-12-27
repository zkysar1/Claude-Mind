# Rationale — replay Step 4.5 stamp loop: spec and history

Moved word for word from `.claude/skills/replay/SKILL.md` Step 4.5 on 2026-12-25 (LLM-reduction item 506). `core/scripts/replay-stamp-verify.sh` runs this loop, so the skill calls the script and keeps a short hand-loop fallback for when it cannot run; the hand loop's full spec, its measured history and the read-back reasoning are read here, when the step or the script changes, not on every replay.

## The note that introduced the loop ("its" is `replay-stamp-verify.sh`)

The pseudocode below is its SPEC. The wrapper shipped 2026-08-25, but this step never
named it, so occurrence 135 (bravo, 2026-09-16) hand-rolled
the loop again, and the wrapper's own author wrote that copy.

## The hand loop (the script's spec)

```
# Compute today + today+7. `date -d "+7 days"` is unavailable on this Windows
# Git Bash (guard-759 sibling) — compute both via py -3 datetime instead, e.g.:
#   dates=$(py -3 -c "import datetime as d; t=d.date(2026,6,21); print(t.isoformat(), (t+d.timedelta(days=7)).isoformat())")
# (pass the run date in; argless date construction is fine in a one-shot script.)
today        = <YYYY-MM-DD>
next_review  = <today + 7 days>
FOR EACH candidate replayed in Step 2 (skip archived / encoded_via_chronic):
    # WHOLE-OBJECT write — dotted field names are rejected by pipeline-update-field
    # (same constraint as Step 3.6). Read current replay_metadata, merge the three
    # fields, write the whole object back. replay_count is a string on some
    # records — coerce to int before incrementing.
    rm = dict(candidate.replay_metadata or {})
    rm["replay_count"]     = int(rm.get("replay_count", 0)) + 1
    rm["last_replayed"]    = today
    rm["next_review_date"] = next_review
    Bash: pipeline-update-field.sh {candidate.id} replay_metadata '<rm JSON>'
    Log: "REPLAY STAMP: {candidate.id} rc={rm.replay_count} next_review={next_review}"

# READ-BACK (MANDATORY). guard-409 already requires it — a SKILL.md step writing
# persistent state that downstream code reads must delegate to a wrapper WITH
# readback verification — and this step was out of compliance with it until
# 2026-08-05. An rc=0 from the writer is not that verification (guard-1404 /
# guard-1870), and a non-null re-read is not either: compare the VALUE (rb-1502).
FOR EACH candidate stamped above:
    Bash: pipeline-read.sh --id {candidate.id}   → live_rm = record.replay_metadata
    verified = (live_rm.last_replayed    == today
            AND live_rm.next_review_date == next_review
            AND int(live_rm.replay_count) == rm["replay_count"])
    IF NOT verified:
        Log: "REPLAY STAMP FAILED: {candidate.id} live={live_rm}"
        Retry the write ONCE, then re-verify.
        IF still unverified: name the id in the Step 6 report under Spaced
        Repetition Stats. Do NOT continue silently — an unstamped candidate
        re-enters the next batch and consumes a slot.
Report BOTH numbers: "stamped N, verified M". Only M is a measurement — and only
when the instrument producing it is INDEPENDENT of the write. Before using any
filtered or derived surface as a read-back, ask whether a field this step just
wrote appears in that surface's OWN selection criteria. If it does, that surface
cannot verify the write at ANY value. Here it does: `--replay-candidates` excludes
on `next_review_date > today` (mind_api/src/world/pipeline.py) and on
`replay_count >= 5` (same place), and this step sets `next_review_date = today+7`, which
is ALWAYS > today. So a batched `--replay-candidates` read-back is GUARANTEED to
report M=0 on a fully successful stamp — absence CAUSED BY success, an inverted
signal rather than a lossy one, which no amount of inspecting the reader's field
list reveals. Do NOT substitute it for the per-id loop above to save N calls: that
is the natural optimization and it is precisely what breaks. The per-id
`pipeline-read.sh --id` above is the correct instrument because record identity
does not depend on any field this step writes. (guard-1755; measured 2026-08-07,
echo, g-001-05: "stamped 10, verified 0" with all ten writes landed, where
the repair invited by M=0 is a re-stamp that double-increments `replay_count` on
ten healthy records and pushes them toward the `>= 5` archive cap early.)
```

## Measured history

**Why the read-back is mandatory: a dropped stamp is self-concealing.** Measured
2026-08-05 (alpha, g-001-05): of the 10 candidates replayed on 2026-08-02,
**8 carried `last_replayed=2026-08-02` and 2 still read `2026-07-16`** — two stamps
silently did not land. Both unstamped records were back in the very next batch,
consuming 2 of that cycle's 10 slots (20% of the replay budget) re-reviewing
hypotheses that should have been locked until 2026-08-09. Nothing surfaced the
failure at the time, because a stamp write that does not land produces **no error
and no missing artifact** — its only symptom is the record reappearing in a later
batch, which is exactly what correct spaced-repetition rotation also looks like.
That is what distinguishes this from an ordinary unchecked write: the failure mode
and normal operation have the same signature, so the read-back is the only thing
that can tell them apart.

Note the diagnosis nearly went the other way, and the check that saved it is worth
copying. The first pass found **0 of 10** stamped and read as "Step 4.5 is broken" —
but 8 of the 10 were simply ABSENT from `--replay-candidates`, and absence has two
opposite meanings: chronic-encoded/archived, **or** stamped successfully so that
`next_review_date` sits in the future and the endpoint correctly excludes them.
Dereferencing those 8 by id showed all 8 stamped. A zero whose two explanations
imply opposite actions must be disambiguated before it is believed (guard-1419).

This is Layer-A only (rb-189 — skill docs are not workflow enforcement). It makes
the obligation explicit and checkable at the point of use; it does not enforce it.
A future hardening would move the loop into a wrapper script that exits non-zero on
any unverified stamp, which is what guard-409 actually prescribes.

> Note (2026-12-25, LLM-reduction item 506): that wrapper exists. `core/scripts/replay-stamp-verify.sh` (gap-145, shipped 2026-08-25) runs the loop above with the per-id read-back and exits non-zero on any unverified stamp, and Step 4.5 now calls it.
