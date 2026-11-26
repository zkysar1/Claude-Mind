#!/usr/bin/env bash
# fleet-police-lanes.sh -- run the fleet police sweep lanes (a)-(h) once each and print ONE digest (, gap-312).
# Every lane command gets its own <name>.out / .err / .rc / .t file and a timeout; rc is read on the very next line
# (never through a pipe), and fleet_police_digest.py prints rc, stdout bytes, stderr bytes and read time beside each
# lane. A lane with an unexpected rc, a timeout or zero output prints BLIND, never clean.
# It posts nothing, clears no claim (the stale-claim lane is --dry-run only) and decides nothing.
# Lanes marked WRITES change state exactly as the sweep's own lane text says (verdict stamp, deduped Investigate
# filing); --read-only drops those flags so a rehearsal writes nothing.
# Usage: bash core/scripts/fleet-police-lanes.sh [--out DIR] [--prev DIR] [--read-only] [--agents "a b c"] [--lanes-file F] [--digest-only]
#   --digest-only skips the run and digests DIR as it stands (a fixture directory, or a resume after compaction).
# Exit: 0 digest printed and no BLIND lane; 3 a BLIND lane; 2 usage.
set -u
cd "$(dirname "$0")/.." >/dev/null 2>&1 || exit 2
cd .. || exit 2
. core/scripts/_paths.sh >/dev/null 2>&1
OUT=""; PREV=""; RO=0; AGENTS=""; LANES_FILE=""; DIGEST_ONLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT="$2"; shift 2;;
    --prev) PREV="$2"; shift 2;;
    --read-only) RO=1; shift;;
    --agents) AGENTS="$2"; shift 2;;
    --lanes-file) LANES_FILE="$2"; shift 2;;
    --digest-only) DIGEST_ONLY=1; shift;;
    -h|--help) sed -n '2,13p' "$0"; exit 0;;
    *) echo "fleet-police-lanes: unknown flag $1 (see --help)" >&2; exit 2;;
  esac
done
[ -n "$OUT" ] || OUT="agents/${MIND_AGENT:-alpha}/temp/scratch/${MIND_SID:-police}/police-$(date -u +%Y%m%dT%H%M%S)"
mkdir -p "$OUT" || exit 2
if [ -z "$AGENTS" ]; then
  for d in agents/*/; do n=$(basename "$d"); [ -f "$d/self.md" ] && AGENTS="$AGENTS $n"; done
fi
if [ "$DIGEST_ONLY" = 0 ]; then
  if [ -n "$LANES_FILE" ]; then cp "$LANES_FILE" "$OUT/lanes.tsv" || exit 2; else
    PAR="bash core/scripts/fleet-config-parity.sh"; QUI="bash core/scripts/quiesce-ripeness-check.sh --quiet"; HRC='source core/scripts/_paths.sh && bash "$WORLD_PATH/scripts/host-reboot-check.sh"'
    if [ "$RO" = 0 ]; then PAR="$PAR --file-investigate"; QUI="$QUI --update-verdict"; HRC="$HRC --file-goal"; fi
    {
      printf '# empty field is written as - (read with a tab IFS collapses empty fields)\n# name\tletter\twrites\tok_rcs\tfinding_rcs\tallow_empty\ttimeout\tcommand\n'
      for a in $AGENTS; do printf 'live-%s\ta\t0\t0\t-\t0\t90\tbash core/scripts/liveness-check.sh --agent %s --json\n' "$a" "$a"; done
      printf 'stale\tb\t0\t0\t-\t1\t150\tbash core/scripts/aspirations-clear-stale-claims.sh --dry-run\n'
      printf 'abandoned\tb\t0\t0\t1\t1\t150\tbash core/scripts/abandoned-claim-check.sh\n'
      printf 'blocked\tc\t0\t0\t-\t0\t280\tbash core/scripts/goal-selector.sh blocked\n'
      printf 'phantom\te\t0\t0\t1\t0\t150\tpy -3 core/scripts/phantom-goal-audit.py audit\n'
      printf 'parity\tf\t%s\t0\t1\t0\t280\t%s\n' "$((1-RO))" "$PAR"
      printf 'quiesce\tg\t%s\t1\t0\t1\t90\t%s\n' "$((1-RO))" "$QUI"
      printf 'hostreboot\th\t%s\t0\t1\t1\t120\t%s\n' "$((1-RO))" "$HRC"
    } > "$OUT/lanes.tsv"
  fi
  while IFS=$'\t' read -r name letter writes okrcs findrcs empty tmo cmd; do
    case "$name" in \#*|"") continue;; esac
    date -u +%H:%M:%S > "$OUT/$name.t"
    timeout "$tmo" bash -c "$cmd" < /dev/null > "$OUT/$name.out" 2> "$OUT/$name.err"   # </dev/null: a lane command that reads stdin would eat the rest of lanes.tsv
    echo $? > "$OUT/$name.rc"
  done < "$OUT/lanes.tsv"
fi
PYARGS=(--dir "$OUT"); [ -n "$PREV" ] && PYARGS+=(--prev "$PREV")
python3 core/scripts/fleet_police_digest.py "${PYARGS[@]}"
exit $?
