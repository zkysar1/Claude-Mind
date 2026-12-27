#!/usr/bin/env bash
# store-hygiene-sweep.sh — one-call store-hygiene sweep: apply, by-set verify,
# canonical read, cadence, and zero-goal reading, with one verdict block.
#
# Promoted from the  occ-65→93 audit-reports kit (apply.sh, verify.py,
# canon.sh, cadence.py, readsorder2.py, occ-69-cutsim.py, copylist.py, asp.py).
#
# Usage:
#   bash core/scripts/store-hygiene-sweep.sh [--scratch <dir>] [--no-apply]
#
# Options:
#   --scratch <dir>   Working directory for intermediates (default: auto-created
#                     under agents/<agent>/temp/scratch/<sid>/store-hygiene-<ts>/).
#   --no-apply        Dry-run only: late dry run + verify + canon + cadence +
#                     zero-goal, but skip the actual --apply step.
#
# Verdict block (stdout, last lines):
#   SWEEP_VERDICT: <PASS|FAIL|DRY-RUN>
#   SWEEP_SCRATCH: <dir>
#   SWEEP_ACTIONS: rotated=<N> capped=<N> compacted=<N> disabled=<N> within-bound=<N> error=<N>
#                  (--no-apply: would-rotate, would-cap, would-compact in place of the first three)
#   SWEEP_VERIFY:  <PASS|FAIL> (missing=<failing stores> refused=<N>)
#   SWEEP_CANON:   <PASS|FAIL> (head-agrees=<N> byte-identical=<N> differs=<N>)
#   SWEEP_CADENCE: <lastAchievedAt, and the gap since it against interval_hours>
#   SWEEP_ZERO_GOAL: <text>
# A run that stops early prints SWEEP_VERDICT: FAIL, SWEEP_SCRATCH and SWEEP_ERROR.
#
# Exit code: 0 on PASS or DRY-RUN, 1 on FAIL.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"
# Git Bash: the paths below go into Python code, and a Windows Python doesn't know /c/...
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_platform.sh"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3

if [ -f "$PROJECT_ROOT/.env.local" ]; then
  # A preset STORAGE_BACKEND wins over the file, as get_backend()'s setdefault
  # does, so a STORAGE_BACKEND=local run stays local (guard-4096, ).
  _had_pin="${STORAGE_BACKEND+set}"; _pin="${STORAGE_BACKEND-}"
  set -a
  # shellcheck source=/dev/null
  . "$PROJECT_ROOT/.env.local" 2>/dev/null || true
  set +a
  if [ -n "$_had_pin" ]; then export STORAGE_BACKEND="$_pin"; fi
fi
export MIND_WORLD="${MIND_WORLD:-$WORLD_DIR}"
export MIND_META="${MIND_META:-$META_DIR}"

# ── arguments ────────────────────────────────────────────────────────────────
SCRATCH=""
DO_APPLY=1
while [ $# -gt 0 ]; do
  case "$1" in
    --scratch)  SCRATCH="$2"; shift 2;;
    --no-apply) DO_APPLY=0; shift;;
    *) echo "unknown arg: $1" >&2; exit 2;;
  esac
done

TS="$(date +%Y%m%d-%H%M%S)"
if [ -z "$SCRATCH" ]; then
  AGENT="${MIND_AGENT:-alpha}"
  SID="${MIND_SID:-unknown}"
  SCRATCH="$PROJECT_ROOT/agents/$AGENT/temp/scratch/$SID/store-hygiene-$TS"
fi
mkdir -p "$SCRATCH/pre"
LOG="$SCRATCH/sweep.log"
: > "$LOG"

log() { echo "$*" >> "$LOG"; }

# set -e ends the run at the first step that fails. Say so: the reason is only in the log.
VERDICT=""
fail_early() {
  VERDICT="FAIL"
  echo "SWEEP_VERDICT: FAIL"
  echo "SWEEP_SCRATCH: $SCRATCH"
  echo "SWEEP_ERROR: $1"
}
trap '[ -n "$VERDICT" ] || fail_early "stopped before the verdict; last log line: $(tail -n 1 "$LOG")"' EXIT

# ── Step 0: cadence reading ─────────────────────────────────────────────────
# Reads 's own record and reports its lastAchievedAt and the gap since
# then against interval_hours. Through the daemon's goal query: goals sit inside
# aspiration rows, and this box's copy of the queue can trail the store. The gap
# ends at this run's claim when the record carries one newer than lastAchievedAt,
# and at now otherwise ('started' can be a first start months back).
log "cadence_start $(date +%Y-%m-%dT%H:%M:%S)"
CADENCE_RC=0
bash "$SCRIPT_DIR/aspirations-query.sh" --goal-field id g-115-1651 --full > "$SCRATCH/cadence-goal.json" 2>> "$LOG" || CADENCE_RC=$?
CADENCE_OUT="$($PYLAUNCH -c "
import json
from datetime import datetime, timezone
if $CADENCE_RC:
    print('cadence: the goal query for g-115-1651 failed (rc $CADENCE_RC)')
    raise SystemExit
rows = [r for r in json.load(open('$SCRATCH/cadence-goal.json', encoding='utf-8')) if r.get('source') == 'world']
if not rows:
    print('cadence: the goal query returned no world goal g-115-1651')
    raise SystemExit
rec = rows[0]
ac, last = rec.get('achievedCount'), rec.get('lastAchievedAt')
interval, claimed = rec.get('interval_hours'), rec.get('claimed_at')
head = f'cadence: achievedCount={ac} lastAchievedAt={last} interval_hours={interval}'
if not (last and interval):
    print(head)
    raise SystemExit
last_at = datetime.fromisoformat(last)
end, what = datetime.now(timezone.utc).replace(tzinfo=None), 'now'
if claimed and datetime.fromisoformat(claimed) >= last_at:
    end, what = datetime.fromisoformat(claimed), 'this claim'
gap = (end - last_at).total_seconds() / 3600.0
print(f'{head} gap={gap:.2f}h ({gap/float(interval):.2f}x declaration, to {what})')
" 2>&1 || echo "cadence: read failed")"
log "cadence_end $(date +%Y-%m-%dT%H:%M:%S)"

# ── Step 1: late dry run ─────────────────────────────────────────────────────
log "late_dry_start $(date +%Y-%m-%dT%H:%M:%S)"
S=$(date +%s)
$PYLAUNCH "$CORE_ROOT/scripts/jsonl_hygiene.py" sweep > "$SCRATCH/dry.json" 2> "$SCRATCH/dry.err"
DRY_RC=$?
log "late_dry_rc=$DRY_RC secs=$(( $(date +%s) - S )) stdout_bytes=$(wc -c < "$SCRATCH/dry.json") stderr_bytes=$(wc -c < "$SCRATCH/dry.err")"

# ── Step 1b: copylist ───────────────────────────────────────────────────────
$PYLAUNCH -c "
import json, sys
sys.stdout.reconfigure(newline='\n')
ROOTS = (('world', '$WORLD_DIR/'), ('meta', '$META_DIR/'), ('agents', '$(agents_root)/'))
def rel_of(p):
    n = p.replace('\\\\', '/')
    for tier, root in ROOTS:
        if n.lower().startswith(root.lower()):
            return tier + '/' + n[len(root):]
    raise SystemExit('path outside world/meta/agents: ' + p)
doc = json.load(open('$SCRATCH/dry.json', encoding='utf-8'))
for r in doc['reports']:
    a = r.get('action', '')
    if a.startswith('would-'):
        kind = 'act'
    elif a == 'refused-no-recovery-layer':
        kind = 'refused'
    else:
        continue
    p = r['path'].replace('\\\\', '/')
    print('\t'.join([kind, p, rel_of(p).replace('/', '__'), (r.get('archive') or '-').replace('\\\\', '/'), a, str(r.get('dropped', ''))]))
" > "$SCRATCH/copylist.tsv" 2>> "$LOG"
COPYLIST_ROWS=$(wc -l < "$SCRATCH/copylist.tsv")
log "copylist_rows=$COPYLIST_ROWS"

# Refuse to apply when the copy list misses a store the dry run would act on
# (the  progress_note bug: set -u without -e let a missing copylist.py
# log copylist_rows=0 and still run sweep --apply with no pre-apply copies).
# Count the acting stores in the dry run, not in the copy list: an empty list would
# count none, and this could never refuse.
ACTING_COUNT=$($PYLAUNCH -c "
import json, sys
sys.stdout.reconfigure(newline='\n')
doc = json.load(open('$SCRATCH/dry.json', encoding='utf-8'))
print(sum(str(r.get('action', '')).startswith('would-') for r in doc['reports']))
")
COPY_COUNT=$(grep -c "^act" "$SCRATCH/copylist.tsv" || true)
if [ "$DO_APPLY" -eq 1 ] && [ "$COPY_COUNT" -lt "$ACTING_COUNT" ]; then
  log "REFUSED: acting stores=$ACTING_COUNT but the copy list names $COPY_COUNT — no pre-apply copies"
  fail_early "acting stores=$ACTING_COUNT but the copy list names $COPY_COUNT (apply refused)"
  exit 1
fi

# ── Step 1c: pre-apply copies ───────────────────────────────────────────────
: > "$SCRATCH/pre-manifest.tsv"
log "copies_start $(date +%Y-%m-%dT%H:%M:%S)"
while IFS=$'\t' read -r kind path flat archive action dropped; do
  if [ "$kind" = "act" ]; then
    cp "$path" "$SCRATCH/pre/$flat"
    src="$SCRATCH/pre/$flat"
  else
    src="$path"
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$kind" "$flat" "$(stat -c %s "$src")" "$(wc -l < "$src")" "$(sha256sum "$src" | cut -d' ' -f1)" "$path" >> "$SCRATCH/pre-manifest.tsv"
done < "$SCRATCH/copylist.tsv"
log "copies_end $(date +%Y-%m-%dT%H:%M:%S) bytes=$(du -sb "$SCRATCH/pre" | cut -f1)"

# ── Step 2: apply ────────────────────────────────────────────────────────────
# : the apply window start is stamped BEFORE the apply and carried into apply.log below.
APPLY_START_TS="$(date +%Y-%m-%dT%H:%M:%S)"
APPLY_END_TS="$APPLY_START_TS"
if [ "$DO_APPLY" -eq 1 ]; then
  log "apply_start $APPLY_START_TS"
  S=$(date +%s)
  $PYLAUNCH "$CORE_ROOT/scripts/jsonl_hygiene.py" sweep --apply > "$SCRATCH/apply.json" 2> "$SCRATCH/apply.err"
  APPLY_RC=$?
  log "apply_rc=$APPLY_RC secs=$(( $(date +%s) - S )) stdout_bytes=$(wc -c < "$SCRATCH/apply.json") stderr_bytes=$(wc -c < "$SCRATCH/apply.err")"
  APPLY_END_TS="$(date +%Y-%m-%dT%H:%M:%S)"
  log "apply_end $APPLY_END_TS"
else
  # Dry-run mode: copy the dry run as the apply report for verify
  cp "$SCRATCH/dry.json" "$SCRATCH/apply.json"
  APPLY_RC=0
fi

# Create apply.log for store_hygiene_verify.py (expects key-value text format)
: > "$SCRATCH/apply.log"
# log() appends to the sweep log, not to its redirect, so these three lines are echoed ().
echo "apply_start $APPLY_START_TS" >> "$SCRATCH/apply.log"
echo "apply_rc $APPLY_RC" >> "$SCRATCH/apply.log"
echo "apply_end $APPLY_END_TS" >> "$SCRATCH/apply.log"

# ── Step 3: by-set verify ───────────────────────────────────────────────────
log "verify_start $(date +%Y-%m-%dT%H:%M:%S)"
# The rc is taken outside the substitution: "|| echo" inside it made VERIFY_RC read 0 after a crash ().
VERIFY_RC=0
VERIFY_OUT="$($PYLAUNCH "$CORE_ROOT/scripts/store_hygiene_verify.py" "$SCRATCH" 2>&1)" || VERIFY_RC=$?
log "verify_rc=$VERIFY_RC"
echo "$VERIFY_OUT" > "$SCRATCH/verify.out.txt"

# Parse verify results (by sed: no match is no failure under pipefail)
VERIFY_MISSING=$(echo "$VERIFY_OUT" | sed -n 's/^VERIFY_FAILURES=\([0-9]\{1,\}\).*/\1/p' | awk '{s+=$1}END{print s+0}')
VERIFY_REFUSED=$(echo "$VERIFY_OUT" | sed -n 's/^VERIFY_REFUSED=\([0-9]\{1,\}\).*/\1/p' | awk '{s+=$1}END{print s+0}')

# ── Step 4: canonical read ─────────────────────────────────────────────────
log "canon_start $(date +%Y-%m-%dT%H:%M:%S)"
mkdir -p "$SCRATCH/canon"
: > "$SCRATCH/canon.tsv"
$PYLAUNCH -c "
import json, sys
sys.stdout.reconfigure(newline='\n')
doc = json.load(open('$SCRATCH/apply.json', encoding='utf-8'))
for r in doc['reports']:
    if r.get('action') in ('rotated', 'capped', 'compacted'):
        print(r['path'].replace('\\\\', '/'))
        if r.get('archive'):
            print(r['archive'].replace('\\\\', '/'))
" > "$SCRATCH/canon-paths.txt" 2>> "$LOG" || true

# The canon loop tolerates nonzero rc: backend-cat.sh head --exit-on-drift
# returns nonzero on drift (that is the point), and the loop handles it via
# hrc. set -e would kill the script before hrc=$? runs, so disable it here.
set +e
while IFS= read -r p; do
  [ -z "$p" ] && continue
  flat=$(echo "$p" | tr ':/' '__')
  bash "$SCRIPT_DIR/backend-cat.sh" head "$p" --exit-on-drift > "$SCRATCH/canon/$flat.head" 2>&1 </dev/null
  hrc=$?
  lb=$(stat -c %s "$p" 2>/dev/null || echo 0)
  ll=$(wc -l < "$p" 2>/dev/null || echo 0)
  if [ "$hrc" -eq 0 ]; then
    printf '%s\t%s\t%s\t%s\t%s\t-\t-\n' "$p" "$hrc" "head-agrees" "$lb" "$ll" >> "$SCRATCH/canon.tsv"
    continue
  fi
  bash "$SCRIPT_DIR/backend-cat.sh" cat "$p" > "$SCRATCH/canon/$flat.bin" 2> "$SCRATCH/canon/$flat.err" </dev/null
  crc=$?
  cb=$(stat -c %s "$SCRATCH/canon/$flat.bin" 2>/dev/null || echo 0)
  cl=$(wc -l < "$SCRATCH/canon/$flat.bin" 2>/dev/null || echo 0)
  if [ "$crc" -ne 0 ]; then
    v="cat-failed-rc-$crc"
  elif cmp -s "$p" "$SCRATCH/canon/$flat.bin"; then
    v="byte-identical"
  elif [ "$cb" -gt "$lb" ] && cmp -s -n "$lb" "$p" "$SCRATCH/canon/$flat.bin"; then
    v="canonical = local + $((cl - ll)) appended line(s)"
  elif [ "$lb" -gt "$cb" ] && cmp -s -n "$cb" "$p" "$SCRATCH/canon/$flat.bin"; then
    v="LOCAL AHEAD of canonical by $((ll - cl)) line(s)"
  else
    v="DIFFERS"
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$p" "$hrc" "$v" "$lb" "$ll" "$cb" "$cl" >> "$SCRATCH/canon.tsv"
  rm -f "$SCRATCH/canon/$flat.bin"
done < "$SCRATCH/canon-paths.txt"
set -e
log "canon_end $(date +%Y-%m-%dT%H:%M:%S)"

CANON_HEAD_AGREES=$(grep -c "head-agrees" "$SCRATCH/canon.tsv" 2>/dev/null || true)
CANON_HEAD_AGREES=${CANON_HEAD_AGREES:-0}
CANON_BYTE_IDENTICAL=$(grep -c "byte-identical" "$SCRATCH/canon.tsv" 2>/dev/null || true)
CANON_BYTE_IDENTICAL=${CANON_BYTE_IDENTICAL:-0}
CANON_DIFFERS=$(grep -c "DIFFERS" "$SCRATCH/canon.tsv" 2>/dev/null || true)
CANON_DIFFERS=${CANON_DIFFERS:-0}

# ── Step 5: zero-goal reading ──────────────────────────────────────────────
log "zero_goal_start $(date +%Y-%m-%dT%H:%M:%S)"
ACTIVE_JSON="$SCRATCH/active-aspirations.json"
bash "$SCRIPT_DIR/aspirations-read.sh" --active > "$ACTIVE_JSON" 2>/dev/null || echo "{}" > "$ACTIVE_JSON"
ZERO_GOAL_OUT="$($PYLAUNCH "$CORE_ROOT/scripts/store_hygiene_asp_read.py" "$ACTIVE_JSON" 2>&1 || echo "ZERO_GOAL_ERROR")"
log "zero_goal_end $(date +%Y-%m-%dT%H:%M:%S)"
echo "$ZERO_GOAL_OUT" > "$SCRATCH/zero-goal.out.txt"

# ── Verdict block ────────────────────────────────────────────────────────────
if [ "$DO_APPLY" -eq 0 ]; then
  VERDICT="DRY-RUN"
elif [ "$VERIFY_RC" -ne 0 ] || [ "$CANON_DIFFERS" -gt 0 ]; then
  VERDICT="FAIL"
else
  VERDICT="PASS"
fi

# Count actions from apply.json
ACTION_SUMMARY=$($PYLAUNCH -c "
import json
doc = json.load(open('$SCRATCH/apply.json', encoding='utf-8'))
acts = {}
for r in doc['reports']:
    a = r.get('action', 'unknown')
    acts[a] = acts.get(a, 0) + 1
bounded = ('rotated', 'capped', 'compacted') if $DO_APPLY else ('would-rotate', 'would-cap', 'would-compact')
parts = []
for k in bounded + ('disabled', 'within-bound', 'error'):
    parts.append(f'{k}={acts.get(k, 0)}')
print(' '.join(parts))
" 2>/dev/null || echo "rotated=? capped=? compacted=? disabled=? within-bound=? error=?")

echo "SWEEP_VERDICT: $VERDICT"
echo "SWEEP_SCRATCH: $SCRATCH"
echo "SWEEP_ACTIONS: $ACTION_SUMMARY"
echo "SWEEP_VERIFY: $( [ "$VERIFY_RC" -eq 0 ] && echo PASS || echo FAIL ) (missing=$VERIFY_MISSING refused=$VERIFY_REFUSED)"
echo "SWEEP_CANON: $( [ "$CANON_DIFFERS" -eq 0 ] && echo PASS || echo FAIL ) (head-agrees=$CANON_HEAD_AGREES byte-identical=$CANON_BYTE_IDENTICAL differs=$CANON_DIFFERS)"
echo "SWEEP_CADENCE: $(echo "$CADENCE_OUT" | head -1)"
echo "SWEEP_ZERO_GOAL: $(echo "$ZERO_GOAL_OUT" | head -1)"

exit $( [ "$VERDICT" = "FAIL" ] && echo 1 || echo 0 )