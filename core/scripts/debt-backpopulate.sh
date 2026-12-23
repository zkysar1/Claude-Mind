#!/usr/bin/env bash
# debt-backpopulate.sh: state-update Step 8 fallback. Back-populate closes_knowledge_debt
# when the node just written matches a working-memory knowledge_debt entry.
# Usage: debt-backpopulate.sh --goal G --node <node.key> [--source world|agent]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/debt-backpopulate.py" "$@"
