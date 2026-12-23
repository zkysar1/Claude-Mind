#!/usr/bin/env bash
# hypothesis-form.sh — form one hypothesis in one call: check the formation JSON on
# stdin (every gap named before any write), compute the goal's resolution windows,
# then land pipeline-add, the goal, the move to active, the experience record and the
# spark log line in order through their wrappers. A re-run with the same id resumes.
# Callers: the sq-009 spark handler and decompose's Companion Hypothesis Generation.
# Usage, exit codes and what stays with the model: hypothesis-form.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/hypothesis-form.py" "$@"
