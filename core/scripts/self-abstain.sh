#!/usr/bin/env bash
# self-abstain.sh: aspirations-select Phase 2.55 writes after the model judged a capability gap.
# Usage: self-abstain.sh --goal G --gap "<gap>" [--gap-kind skill|locus] [--source world|agent]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/self-abstain.py" "$@"
