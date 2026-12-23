# Rationale — boot Step 0.5 sub-step 1a: the handoff currency gate

Moved word for word from `.claude/skills/boot/SKILL.md` Step 0.5, sub-step 1a. The skill keeps the call to `handoff-currency-check.sh`, the exit-2 branch, the two arms and the threshold.

## Why the gate exists

```text
    1a. CURRENCY GATE (g-115-4671) — the handoff may be a RESURRECTED corpse,
        not a live one. Sub-step 5 below deletes handoff.yaml with a LOCAL
        unlink and no backend delete, so under own-cloud the S3 object survives
        the consume; handoff.yaml is in the continuity pull-set, so Step 2.6's
        owncloud-pull re-materializes it on the NEXT /start (guard-1493: "a
        local-only unlink is silently RE-MATERIALIZED by read-through"). On an
        agent whose sessions end by CRASH rather than /stop, no new handoff is
        ever written, so S3 pins the last GRACEFUL stop's copy indefinitely
        while local sessions keep advancing.
        MEASURED FLEET-WIDE 2026-08-08 (zeta, own-cloud) — embedded
        handoff timestamp vs that agent's journal last_updated, all five
        journals at 2026-08-07: alpha ~2d, bravo ~13d, echo ~11d, foxtrot ~13d,
        zeta ~13d, exists=true for ALL FIVE. Not one agent's quirk.
        Blast radius is goal SELECTION: a resurrected first_action reaches the
        loop as a pre-scored top pick and bypasses fresh scoring — which is why
        this gate sits BEFORE sub-step 2 extracts it.
        TWO INDEPENDENT ARMS (g-115-5313): staleness is measured BOTH as
        journal-minus-handoff AND as wall-clock-minus-handoff, and either one
        breaching the threshold refuses (the JSON names which, in `stale_arms`).
        The journal arm alone cannot fire on a DORMANT agent — its journal is
        stale too — which is precisely the crash-heavy population above. Probed:
        a handoff of 2026-01-01 with a journal of 2026-01-02 read `current` on
        2026-08-08, seven months old. So more handoffs refuse now than before;
        that is the fail-SAFE direction, since exit 2 routes boot to the FULL
        path rather than blocking work.
```

## Why it fails open and speaks

```text
        The gate FAILS OPEN on all of its own dependency errors (guard-142) and
        announces every decline on stdout rather than exiting silently — a gate
        whose only observable state is green cannot be distinguished from a
        broken one (guard-1977). Threshold: HANDOFF_CURRENCY_MAX_DAYS, default 3.
```
