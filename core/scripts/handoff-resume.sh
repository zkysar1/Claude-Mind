#!/usr/bin/env bash
# Apply boot Step 0.5's resume rules (decision expiry, debt promotion and seed,
# critical-path lines) to the carried handoff.yaml. See handoff-resume.py.
# Usage: handoff-resume.sh [--handoff PATH] [--current-session N] [--seed-debts]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/handoff-resume.py" "$@"
