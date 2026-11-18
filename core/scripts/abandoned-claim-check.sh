#!/usr/bin/env bash
# abandoned-claim-check.sh — deferrable precheck lane for abandoned claims ().
#
# Detects goals sitting `status=in-progress, claimed_by=<agent>` that NO live
# in-flight row accounts for. See _abandoned_claim.py for the predicate, why the
# three existing claim tools cannot see this class, and the keep-safe rationale.
#
# THIS WRAPPER IS NOT OPTIONAL CEREMONY. It is what makes the reads
# AUTHORITATIVE: only `_paths.sh` resolves WORLD_PATH from the per-agent
# local-paths.conf, and `team-state-read.sh` is the authoritative reader while
# the local tree is a read-through cache (guard-980). A bare
# `py -3 abandoned-claim-check.py` would read a mirror, see zero in-flight rows,
# and report the entire fleet as abandoned. The `--authoritative` flag is passed
# from here and ONLY from here; without it the detector releases nothing.
#
# Report-only by default. `--apply` (the precheck battery passes it, 0.5b.23)
# releases ONLY rows the detector marked RELEASABLE: an abandoned claim needs all
# five keep-safe conditions (the fifth reads the holder's body-heartbeat carrier,
# so a live holder's claim is a hold, never a release: ); a dead
# holder's claim needs its own carrier stale in the store of record past the row
# reap bound, and its row is removed with it (claim take-back change 2). The
# releases run inside abandoned-claim-check.py, each re-reading the claim just
# before it (compare-and-set) and announcing the ones that land.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

THRESHOLD=180
PASSTHRU=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        # --apply and --json both pass through: the CLI does the releases, and
        # under --json it prints them to stderr so stdout stays the JSON.
        --apply) PASSTHRU+=(--apply); shift ;;
        --json) PASSTHRU+=(--json); shift ;;
        --threshold-minutes) THRESHOLD="$2"; shift 2 ;;
        -h|--help) sed -n '2,25p' "${BASH_SOURCE[0]}"; exit 0 ;;
        *) PASSTHRU+=("$1"); shift ;;
    esac
done

TMPDIR_RUN="$(mktemp -d)"
trap 'rm -rf "$TMPDIR_RUN"' EXIT

TS_FILE="$TMPDIR_RUN/team-state.json"
GOALS_FILE="$TMPDIR_RUN/goals.json"

# Authoritative team-state read. If this fails the detector still RUNS (it must
# report), but --authoritative is withheld so nothing can be released.
AUTH_FLAG=()
if bash "$SCRIPT_DIR/team-state-read.sh" --json > "$TS_FILE" 2>/dev/null \
   && [[ -s "$TS_FILE" ]]; then
    AUTH_FLAG=(--authoritative)
else
    echo "[abandoned-claim] WARN: authoritative team-state read FAILED — report only, no releases" >&2
fi

# The in-progress population. A failure here yields an empty scan, which the
# detector reports loudly rather than treating as clean.
bash "$SCRIPT_DIR/aspirations-query.sh" --goal-status pending,in-progress --full \
    > "$GOALS_FILE" 2>/dev/null || true

OUT_FILE="$TMPDIR_RUN/report.txt"
ERR_FILE="$TMPDIR_RUN/report.err"
# stderr is kept apart so --json stdout stays valid JSON; under --apply --json the
# release lines are on stderr and are replayed there below.
python3 "$SCRIPT_DIR/abandoned-claim-check.py" \
    --team-state "$TS_FILE" \
    --goals "$GOALS_FILE" \
    --threshold-minutes "$THRESHOLD" \
    "${AUTH_FLAG[@]+"${AUTH_FLAG[@]}"}" \
    "${PASSTHRU[@]+"${PASSTHRU[@]}"}" > "$OUT_FILE" 2> "$ERR_FILE"
rc=$?

# Strip the machine-readable tail from human output (it names what --apply acted on).
grep -v '^RELEASABLE_IDS ' "$OUT_FILE" || true
cat "$ERR_FILE" >&2
# The releases themselves used to be a loop here over aspirations-release.sh. The
# reason and --reason-kind progress it sent (notes preserved: the  record
# carried 219,496 chars of prior work) now travel inside the CLI's release call,
# which re-reads each claim first and reports each outcome on its own line
# (guard-920: the production call shape is the CLI's, and its tests drive it).
if [[ $rc -ne 0 ]]; then
    echo "[abandoned-claim] WARN: the detector exited rc=$rc — see the lines above" >&2
fi

# Always 0: this is a report lane, and a non-zero would make the precheck
# battery read a healthy detection as a stage failure. Judge by OUTPUT.
exit 0
