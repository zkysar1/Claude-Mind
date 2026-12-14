#!/usr/bin/env bash
# Claim-spill census: how often a Body's claim output spills the harness inline bound, and what the Body
# did next (). Read-only. See core/scripts/claim_spill_census.py. The archive source needs the
# storage env loaded before it resolves the archive: the same wrapper shape as transcripts-dr-copy.sh.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/claim_spill_census.py" "$@"
