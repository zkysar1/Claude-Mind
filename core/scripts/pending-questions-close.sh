#!/usr/bin/env bash
# pending-questions-close.sh — close a pending question. A question is a goal
# (pending-questions-add.sh, ), so the goal carrying
# origin_signal pending_question:<id> is closed: a CLOSED line is appended to
# its outcome_note and it is completed. When no goal carries the id the script
# exits 3 and writes nothing: it no longer edits an agent's legacy
# session/pending-questions.yaml (removed at u7b-2). An entry still in that file
# becomes a goal when its owner's migration lane runs
# (pending-questions-migrate.sh --apply), and the close works from then on.
# Thin wrapper over pending_questions_close.py.
#
# Usage:
#   pending-questions-close.sh --id <qid> --answered-by <who> \
#       [--agent <name>] [--rationale <text>] [--dry-run]
#
# --agent is accepted for existing callers; the goal is found by id, across
# agents. --amend is REFUSED (exit 2) on a terminal goal: terminal goals are
# evicted 72 h after closing, so the amendment would not outlive the goal.
# Record the new decision on the decisions channel (guard-6282, guard-5868).
#
# Exit: 0 closed/already-terminal/dry-run · 2 input error (incl. --amend on a
#       terminal goal, no MIND_AGENT) · 3 no goal carries the id ·
#       4 goal store unreadable · 5 a goal write failed or did not verify.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_paths.sh"
python3 "$SCRIPT_DIR/pending_questions_close.py" "$@"
