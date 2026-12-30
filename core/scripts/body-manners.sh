#!/usr/bin/env bash
# body-manners.sh -- the one loop's manners for a Mind that has a body ().
#
#   bash core/scripts/body-manners.sh present          exit 0 when the vessel's body verb is here, 1 when not
#   bash core/scripts/body-manners.sh status [--json]  what is due, read only
#   bash core/scripts/body-manners.sh kept             print the kept lines the push picks (start-handoff.sh, each start)
#   bash core/scripts/body-manners.sh first            print the ask for the run's first aspire when one is due (start-handoff.sh)
#   bash core/scripts/body-manners.sh home-files       print what a Mind with a body is told about its home's files (each start)
#   bash core/scripts/body-manners.sh act              do and print what is due (the entry battery's body_manners row)
#   bash core/scripts/body-manners.sh rest <seconds>   wait in this call, at most 500 s; a wake or a stop ends it early. Give
#                                                      the call a 600000 ms Bash timeout: the default is 120 s.
#
# Inert for a Mind without a body. Contract: body_manners.py; the list of manners: core/config/conventions/body-manners.md.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
exec python3 "$CORE_ROOT/scripts/body_manners.py" "$@"
