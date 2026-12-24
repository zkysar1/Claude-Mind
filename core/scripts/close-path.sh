#!/usr/bin/env bash
# close-path.sh -- which path is closing a goal: worker, reducer or session.
# Prints the word, or nothing when the box cannot say ().
#
# The ONE detection: iteration-close.sh reads "session" as a close outside the
# loop, and the store clients (aspirations-update-goal.sh, aspirations-complete-by.sh,
# aspirations-add-goal.sh, aspirations-recover-recurring.sh, _rt.py) send the word
# as X-Mind-Close-Path, which the daemon stamps on the goal as closed_via.
set -euo pipefail

# A live worker Body reads its box's agent-wide mode, which need not say
# autonomous on a worker's box; BODY_ROLE (bash-agent-inject.py) is what says it
# is in the loop.
if [[ "${BODY_ROLE:-}" == "worker" ]]; then echo worker; exit 0; fi
case "$(bash "$(dirname "${BASH_SOURCE[0]}")/session-mode-get.sh" 2>/dev/null || true)" in
    reader|assistant) echo session ;;
    autonomous)       echo reducer ;;
esac
