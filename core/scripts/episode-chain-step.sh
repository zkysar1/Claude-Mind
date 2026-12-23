#!/usr/bin/env bash
# episode-chain-step.sh: episode-chain bookkeeping (decide | record | clear), aspirations-execute Phase 4-post.
# Usage: episode-chain-step.sh decide --goal-id G
#        echo '{"approach":...,"reflection":...}' | episode-chain-step.sh record --goal-id G --source S --max-episodes N
#        episode-chain-step.sh clear --goal-id G
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/episode-chain-step.py" "$@"
