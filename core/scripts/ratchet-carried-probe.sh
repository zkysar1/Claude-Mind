#!/usr/bin/env bash
# ratchet-carried-probe.sh — does origin/main carry the reading_is_news ratchet fix?
#
# Probes origin/main for the news-suppression helper carried on worker ref
# refs/workers/alpha/c30eea73c3a54043ac5a4907599ead93 (commit 5a881da27b,
# goal ). Exit 0 once the string is present on origin/main;
# non-zero until then. Used as the command of a stored precondition so the
# wait opens on its own when the carrier lands on main.
#
#   bash core/scripts/ratchet-carried-probe.sh [--term <string>] [--repo <path>]
#
# Fail-safe direction (mirrors commit-reachability.py): an unreadable signal
# must NEVER resolve to "carried". Fetch failure, missing repo, or a git error
# all exit non-zero.
set -euo pipefail

TERM="def reading_is_news"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"

while [ $# -gt 0 ]; do
  case "$1" in
    --term) TERM="$2"; shift 2 ;;
    --repo) REPO="$2"; shift 2 ;;
    *) echo "ratchet-carried-probe: unknown argument: $1" >&2; exit 2 ;;
  esac
done

if [ ! -d "$REPO/.git" ] && [ ! -f "$REPO/.git" ]; then
  echo "ratchet-carried-probe: no git repo at $REPO" >&2
  exit 1
fi

if ! git -C "$REPO" fetch --quiet origin main 2>/dev/null; then
  echo "ratchet-carried-probe: fetch of origin/main failed" >&2
  exit 1
fi

if ! git -C "$REPO" grep -q -F "$TERM" FETCH_HEAD -- core/scripts/_ratchet_delta.py 2>/dev/null; then
  echo "ratchet-carried-probe: origin/main does not carry '$TERM' yet" >&2
  exit 1
fi

echo "ratchet-carried-probe: origin/main carries '$TERM'"
exit 0