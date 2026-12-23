#!/usr/bin/env bash
# pattern-signature-calibrate.sh — aspirations-evolve's pattern-signature
# calibration rules in ONE call: prints only the active signatures a rule flags
# (tighten, stale, graduate) with the counts behind each. Writes nothing.
#
#   bash core/scripts/pattern-signature-calibrate.sh [--json]
#   bash core/scripts/pattern-signature-calibrate.sh --input FILE --session-count N
#
# rc 0 = rules applied (a genuine zero included); 2 = the store could not be
# read. The rules and why each reads as it does: pattern-signature-calibrate.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/pattern-signature-calibrate.py" "$@"
