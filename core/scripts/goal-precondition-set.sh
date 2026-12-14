#!/usr/bin/env bash
# goal-precondition-set.sh — store ONE structured precondition on a goal ().
#
# Adds the entry to verification.preconditions, or replaces the entry with the same
# id, and leaves every other key and entry as it was read. The why, the steps and the
# exit codes are in goal-precondition-set.py's header.
#
#   bash core/scripts/goal-precondition-set.sh [--source world|agent] <goal-id> \
#        (--entry-file <path> | --entry-stdin) [--dry-run]
#   bash core/scripts/goal-precondition-set.sh [--source world|agent] <goal-id> \
#        --retire-id <id> [--retire-id <id> ...] [--dry-run]
#
# The entry is a JSON object: "id", "type" (a type predicate.py knows) and that
# type's fields, e.g. an after_time entry or a command_succeeds entry with its
# "command", "timeout_seconds" and "description".
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi
exec python3 "$CORE_ROOT/scripts/goal-precondition-set.py" "$@"
