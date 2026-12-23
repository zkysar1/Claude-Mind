#!/usr/bin/env bash
# tier-escalation-debt.sh: respond Step 4.5. File the knowledge_debt for an answer that needed Tier 2/3.
# Usage: tier-escalation-debt.sh --tier tier-2|tier-3|exhausted --topic T --question Q [--node-key K] [--e12 JSON]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tier-escalation-debt.py" "$@"
