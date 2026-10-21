#!/usr/bin/env bash
# alert-owner-outbound-ledger-count.sh ()
#
# Machine predicate for  outcome 5's REAL close condition.
#
# The classifier fix (owner-sent mail with no fleet mailbox in To or Cc is
# routed log-only instead of filing a HIGH "Directive:" goal) landed at
# 2026-10-16T06:39:33Z. Outcome 5 waits on the next REAL  run that
# EXERCISES the path: the run's seen-ledger must carry at least one
# action=log_owner_outbound row dated on/after the fix.
#
# WHY THIS SCRIPT EXISTS (measured, alpha it561, 2026-10-17): the goal's first
# gate, pc-postfix-g115817-run (goal_completed_after  >=
# iso:2026-10-16T06:39:33), is satisfied by ANY run after the fix — including
# runs whose window never contained owner-sent mail (run 689: processed 25,
# filed 0, no owner-sent mail in its 4.05 h window). Such runs cannot report
# "owner-outbound: N skipped" with N > 0, so the gate clearing says nothing
# about outcome 5. This count IS the predicate: it passes only when a post-fix
# run actually saw and routed owner-outbound mail.
#
# SCHEMA-VERIFIED (rb-245, probed in-turn 2026-10-17 on the live ledger):
# every row carries action + ts (17294/17294); log_owner_outbound is the
# action name alert_dedup.py's classify() returns for the owner-outbound class
# (alert_dedup.py:560) and the name alert-sweep.py routes to the ledger
# (alert-sweep.py:1011). A zero count means "no owner-outbound mail in any
# post-fix window yet", not "the key is named differently".
#
# The ledger is the SHARED world store (alert-sweep-seen.jsonl), so this
# evaluates on ANY box (guard-4306), not just the one that observed the mail.
#
# Usage:  bash core/scripts/alert-owner-outbound-ledger-count.sh [CUTOFF]
#   CUTOFF  optional ISO timestamp; default the fix landing 2026-10-16T06:39:33.
#
# Exit:   0 = at least one post-cutoff log_owner_outbound row (path exercised)
#         1 = zero such rows (outcome 5 still not due)
#         2 = ledger missing/unreadable (fail closed; a transient world state)
#
# Stdout: "<count> log_owner_outbound row(s) since <cutoff>" — the first
# integer is extractable for metric_threshold use.

set -u

CUTOFF="${1:-2026-10-16T06:39:33}"

LEDGER=""
for candidate in \
    "${WORLD_DIR:-}/audit-reports/alert-sweep-seen.jsonl" \
    ".mind-data/world/audit-reports/alert-sweep-seen.jsonl" \
    "world/audit-reports/alert-sweep-seen.jsonl"
do
    if [ -f "$candidate" ]; then
        LEDGER="$candidate"
        break
    fi
done

if [ -z "$LEDGER" ]; then
    # Fail closed: report the searched paths so a reader sees the scope was
    # visible (guard-1760 class — a silent zero is not evidence).
    echo "0 log_owner_outbound row(s) since $CUTOFF — LEDGER NOT FOUND (searched: \${WORLD_DIR}/audit-reports, .mind-data/world/audit-reports, world/audit-reports)"
    exit 2
fi

# Single pass, standard library only. Timestamps are naive-UTC ISO-8601
# (framework posture), so lexicographic comparison is chronological.
COUNT=$(python3 - "$LEDGER" "$CUTOFF" <<'PYEOF'
import json, sys
ledger, cutoff = sys.argv[1], sys.argv[2]
count = 0
with open(ledger) as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("action") == "log_owner_outbound" and row.get("ts", "") >= cutoff:
            count += 1
print(count)
PYEOF
)

echo "$COUNT log_owner_outbound row(s) since $CUTOFF (ledger: $LEDGER)"

if [ "$COUNT" -ge 1 ]; then
    exit 0
fi
exit 1
