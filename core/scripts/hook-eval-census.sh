#!/usr/bin/env bash
# hook-eval-census.sh -- read the hop client's outcome counters (, hook-tax plan outcome 3).
#
# _hook_eval.sh appends one byte per outcome to <runtime dir>/hook-eval-count.<hook-id>.<class> (its COUNT paragraph says
# which classes there are and why); this prints what those files add up to, per hook and in all:
#
#   bash core/scripts/hook-eval-census.sh [--dir <runtime dir>] [--json]
#
# The runtime dir is the one daemon.port is in: $RT_DIR, else mind_api/state. missed is every outcome but `served`, and
# miss_pct is missed / (served + missed) in hundredths of a percent. The counts are per box and never reset, so a soak
# states its window by reading twice and subtracting (--json is for that). The misses are not alike: `declined` is the
# daemon choosing not to serve a call (409, by design; the call still pays the hop and then the old path), `skip` and
# `noport` are time the daemon was away, and `refused`, `timeout`, `curl`, `http` and `body` are calls that failed. A
# miss rate made mostly of the first is a hook the daemon mostly declines, and one made mostly of the second is an
# outage; neither is a daemon that fails calls. The daemon counts the same calls from its side in access.log, and the
# two readings disagreeing is the diagnostic (rb-10455): `served` + `body` are its 200s, `declined` its 409s, `http` its
# other 4xx and 5xx.
# Read-only. A file whose name is not a known class, and anything that is not a regular file, is ignored.
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
dir="${RT_DIR:-$ROOT/mind_api/state}"
json=0
while (( $# )); do
    case $1 in
        --dir)  [[ $# -ge 2 ]] || { echo "hook-eval-census: --dir needs a path" >&2; exit 2; }; dir=$2; shift 2 ;;
        --json) json=1; shift ;;
        *)      echo "hook-eval-census: unknown argument: $1 (usage: [--dir <runtime dir>] [--json])" >&2; exit 2 ;;
    esac
done
[[ -d $dir ]] || { echo "hook-eval-census: no such directory: $dir" >&2; exit 2; }

source "$ROOT/core/scripts/_hook_eval.sh"      # HOOK_EVAL_CLASSES: the one list of classes
read -r -a classes <<< "$HOOK_EVAL_CLASSES"

declare -A n=() seen=()
for f in "$dir"/hook-eval-count.*; do
    [[ -f $f ]] || continue
    b=${f##*/hook-eval-count.}
    hook=${b%.*}
    cls=${b##*.}
    [[ $hook =~ ^[a-z][a-z0-9-]*$ && " $HOOK_EVAL_CLASSES " == *" $cls "* ]] || continue
    size=$(wc -c < "$f")
    n["$hook|$cls"]=${size//[[:space:]]/}
    seen[$hook]=1
done

# hundredths of a percent as "12.34"; 0.00 when nothing was counted
pct() { local m=$1 t=$2; if (( t > 0 )); then printf '%d.%02d' $(( m * 10000 / t / 100 )) $(( m * 10000 / t % 100 )); else printf '0.00'; fi; }

hooks=()
(( ${#seen[@]} )) && mapfile -t hooks < <(printf '%s\n' "${!seen[@]}" | sort)

declare -A tot=()
for c in "${classes[@]}"; do tot[$c]=0; done

if (( json )); then
    jd=${dir//\\/\\\\}; jd=${jd//\"/\\\"}
    printf '{"dir": "%s", "hooks": {' "$jd"
else
    printf 'hook-eval census  dir=%s\n' "$dir"
    printf '%-24s' hook; for c in "${classes[@]}"; do printf ' %8s' "$c"; done; printf ' | %8s %8s %7s\n' missed total miss%
fi

first=1
for h in "${hooks[@]}"; do
    missed=0 served=0
    row=""
    for c in "${classes[@]}"; do
        v=${n["$h|$c"]:-0}
        tot[$c]=$(( ${tot[$c]} + v ))
        if [[ $c == served ]]; then served=$v; else missed=$(( missed + v )); fi
        if (( json )); then row+="\"$c\": $v, "; else row+="$(printf ' %8d' "$v")"; fi
    done
    total=$(( served + missed ))
    if (( json )); then
        (( first )) || printf ', '
        printf '"%s": {%s"missed": %d, "total": %d, "miss_pct": %s}' "$h" "$row" "$missed" "$total" "$(pct "$missed" "$total")"
    else
        printf '%-24s%s | %8d %8d %7s\n' "$h" "$row" "$missed" "$total" "$(pct "$missed" "$total")"
    fi
    first=0
done

missed=0 served=0 row=""
for c in "${classes[@]}"; do
    v=${tot[$c]}
    if [[ $c == served ]]; then served=$v; else missed=$(( missed + v )); fi
    if (( json )); then row+="\"$c\": $v, "; else row+="$(printf ' %8d' "$v")"; fi
done
total=$(( served + missed ))
if (( json )); then
    printf '}, "total": {%s"missed": %d, "total": %d, "miss_pct": %s}}\n' "$row" "$missed" "$total" "$(pct "$missed" "$total")"
else
    printf '%-24s%s | %8d %8d %7s\n' TOTAL "$row" "$missed" "$total" "$(pct "$missed" "$total")"
fi
