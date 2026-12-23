#!/usr/bin/env bash
# mem-capped.sh — run a command inside a memory-capped systemd scope so a runaway process is
# killed at the cap, fast, instead of thrashing the whole box (measured 2026-12-16 on a 16 GB
# box: a full-tree pytest grew to 6.4 GB with swap at 0 free; four OOM kills over 15 minutes).
#
#   bash core/scripts/mem-capped.sh [--cap 6G] -- <command> [args...]
#
# Cap: --cap, else $MEM_CAP, else 40% of MemTotal. MemorySwapMax=0, so the cap is a hard stop.
# Falls through to a plain exec (no cap) when there is no systemd scope to use (macOS, Windows,
# containers without systemd, `MEM_CAP_DISABLE=1`) — it never refuses to run the command.
# rc 137 from a capped run means the cap killed it (printed to stderr).
set -u
cap="${MEM_CAP:-}"
if [ "${1:-}" = "--cap" ]; then cap="${2:?--cap needs a value}"; shift 2; fi
[ "${1:-}" = "--" ] && shift
[ "$#" -gt 0 ] || { echo "usage: mem-capped.sh [--cap 6G] -- <command> [args...]" >&2; exit 2; }

if [ -z "$cap" ] && [ -r /proc/meminfo ]; then
  kb=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)
  [ -n "$kb" ] && cap="$(( kb * 40 / 100 / 1024 ))M"
fi

capable=0
if [ "${MEM_CAP_DISABLE:-0}" != "1" ] && [ -n "$cap" ] && [ "$(uname -s)" = "Linux" ] \
   && [ -d /run/systemd/system ] && command -v systemd-run >/dev/null 2>&1; then
  mode=""; [ "$(id -u)" != "0" ] && mode="--user"
  systemd-run $mode --scope --quiet --collect -p MemoryMax="$cap" -p MemorySwapMax=0 true >/dev/null 2>&1 && capable=1
fi
[ "$capable" = "1" ] || exec "$@"

systemd-run $mode --scope --quiet --collect -p MemoryMax="$cap" -p MemorySwapMax=0 -- "$@"
rc=$?
[ "$rc" = "137" ] && echo "[mem-capped] killed at the $cap cap (rc 137): $*" >&2
exit "$rc"
