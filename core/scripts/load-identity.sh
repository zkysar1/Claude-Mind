#!/usr/bin/env bash
# Orchestrator Phase -0.5d identity loader: prints self.md and program.md paths
# only when not already in context (tracker + content hash). See load-identity.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/load-identity.py" "$@"
