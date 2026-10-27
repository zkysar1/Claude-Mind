#!/usr/bin/env bash
# pending-questions-migrate.sh — move every open entry of a pending-questions.yaml into the
# goal store ( u5): a question for the owner is a goal, one channel. Idempotent: a
# question a goal already carries (origin_signal pending_question:<id>) is not filed twice, and
# the old entry is flipped to `superseded` with `migrated_to_goal`. Also canonicalises the
# closer's `answered`/`agent_answered` entries to `resolved`. After this, nothing else writes
# the YAML. Thin wrapper over pending_questions_migrate.py.
#
# Usage:
#   pending-questions-migrate.sh [--agent <name> | --all-agents] [--default-aspiration asp-NNN] [--apply]
#   pending-questions-migrate.sh --pq-path <abs-path> [--agent <owner>] ...   # test hook
# Without --apply it only plans. --all-agents: only once every agent's reader lists goals.
#
# Exit: 0 every pending entry handled · 1 an entry stayed behind (see `problems`) ·
#       2 input error · 4 goal store unreadable (nothing written) · 5 YAML write/verify failed.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_paths.sh"
# OwnCloudBackend.from_env() needs WORLD/META roots in the env (see pending-questions-close.sh).
export WORLD_PATH="${WORLD_DIR:-}" MIND_WORLD="${WORLD_DIR:-}"
export META_PATH="${META_DIR:-}" MIND_META="${META_DIR:-}"
python3 "$SCRIPT_DIR/pending_questions_migrate.py" "$@"
