#!/usr/bin/env bash
# body-manners.sh -- the one loop's manners for a Mind that has a body ().
#
#   bash core/scripts/body-manners.sh present          exit 0 when the vessel's body verb is here, 1 when not
#   bash core/scripts/body-manners.sh status [--json]  what is due, read only
#   bash core/scripts/body-manners.sh act              do and print what is due (the entry battery's body_manners row)
#
# Inert for a Mind without a body. Contract: body_manners.py; the list of manners: core/config/conventions/body-manners.md.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
exec python3 "$CORE_ROOT/scripts/body_manners.py" "$@"
