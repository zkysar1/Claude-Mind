#!/usr/bin/env bash
# skill-substitute -- does a similar_to skill beat the picked one on measured quality?
# Called by /decompose Skill Inference Refinement; rules in the .py.
#   bash core/scripts/skill-substitute.sh --skill <skill>
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/skill-substitute.py" "$@"
