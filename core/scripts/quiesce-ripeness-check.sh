#!/usr/bin/env bash
# Quiesce-window ripeness check ().
#
# world/conventions/fleet-quiesce-window.md says ripeness "is evaluated on a
# recurring cadence so the SYSTEM surfaces 'the window is ripe' rather than the
# user having to ask", and names a host sub-check. Nothing implemented it. This
# is that implementation; the scoring AND the gathering of its inputs live in
# core/scripts/quiesce_ripeness.py (unit-tested, main included); this file resolves paths.
#
#   bash core/scripts/quiesce-ripeness-check.sh            # human summary
#   bash core/scripts/quiesce-ripeness-check.sh --json     # machine payload
#   bash core/scripts/quiesce-ripeness-check.sh --quiet    # emit ONLY when ripe
#   bash core/scripts/quiesce-ripeness-check.sh --ack-report <key>   # the owner was told
#
# EXIT CODES ARE THE CONTRACT, and 0/1 are deliberately NOT pass/fail:
#   0 = ripe (GO)      1 = not ripe (HOLD)      2 = could not evaluate
# A caller must never read exit 1 as an error. The convention's design is that a
# hold emits nothing, so HOLD is the ordinary, healthy, overwhelmingly-common
# outcome. Conflating it with 2 is what would put a spurious red in the host
# sweep every 24h until someone stopped reading the host sweep at all.
#
# A GO IS REPORTED ONCE (2026-11-23), ONCE ITS SEND IS CONFIRMED ().
# --quiet prints the "QUIESCE WINDOW RIPE:" banner while the verdict, its counted
# members or its ready rows differ from the key stamped as reported; a standing GO
# prints one "unchanged ... already reported" line instead, so a GO that waits
# weeks for its window no longer re-sends the same report on every run. The sweep
# notifies the owner AFTER this run, so --update-verdict only holds a new GO's key
# as pending, and the banner ends with the --ack-report command that stamps it
# after the send is confirmed. A notification that failed or was lost is therefore
# reported again. --ack-report exits 0 (stamped), 1 (no report waits on that key)
# or 2. A check's exit code stays 0 for every GO, because callers read 0 as "ripe".
#
# A READ THAT FAILED IS NOT A READ THAT FOUND NOTHING (). A scan or goal
# lookup that fails, or prints anything but a list, leaves the read incomplete. A
# HOLD from an incomplete read is no verdict: it exits 2 (it can hide a GO) and its
# key is never stamped. A GO from one is still reported, and the stamped key is
# carried. A crash exits 2 as well, never the 1 a Python traceback exits with.
set -uo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.." 2>/dev/null || true
cd .. 2>/dev/null || true
REPO="$(pwd)"
# shellcheck disable=SC1091
source "$REPO/core/scripts/_paths.sh" || { echo "quiesce-ripeness: cannot source _paths.sh" >&2; exit 2; }
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3

for a in "$@"; do
  case "$a" in
    -h|--help) sed -n '2,21p' "${BASH_SOURCE[0]}"; exit 0 ;;
  esac
done

CONV="$WORLD_PATH/conventions/fleet-quiesce-window.md"
[ -f "$CONV" ] || { echo "quiesce-ripeness: convention not found: $CONV" >&2; exit 2; }

# Native Windows Python reads the /c/... path pwd gave only while Git Bash converts it,
# and a caller that sourced _platform.sh has turned that off (MSYS_NO_PATHCONV=1): every
# such run exited 2, "cannot load quiesce_ripeness" (rb-12359). Hand it C:/ form.
if command -v cygpath >/dev/null 2>&1; then REPO="$(cygpath -m "$REPO")"; fi

# Reading the manifest, looking each named goal up, scanning the non-terminal goals
# for ones frozen on the window, scoring, stamping and printing all live in
# quiesce_ripeness.main, where a test can drive them with a stub query. This file
# used to carry that as 130 lines of python inside a bash string, which only ever
# ran here, and its tests grepped its text (). The flags (--json,
# --quiet, --update-verdict) go straight through, and so does the exit code.
# Python exits 1 on an uncaught exception, which is this contract's HOLD, and main() cannot
# catch what goes wrong before it runs: a module that will not load (a bad merge, a missing
# file) exits 2 here, named, rather than reading as a healthy hold for good.
PYTHONPATH="$REPO/core/scripts" $PYLAUNCH -c "import sys
try:
    from quiesce_ripeness import main
except Exception as e:
    print('quiesce-ripeness: CANNOT EVALUATE -- cannot load quiesce_ripeness (%s: %s)' % (type(e).__name__, e), file=sys.stderr)
    sys.exit(2)
sys.exit(main(sys.argv[1:]))" \
  --conv "$CONV" --query-script "$REPO/core/scripts/aspirations-query.sh" "$@"
exit $?
