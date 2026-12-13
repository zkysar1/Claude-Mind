#!/usr/bin/env bash
# Bring this deployment's own files up to what the installed release asks of them ():
# the dispatcher layout and required hooks of .claude/settings.json, the Gate D corpus's home,
# the release's git attribute routes. Report only without --apply. The install flows run it
# themselves (framework-pull.sh --record-installed); this is the by-hand entry.
#   bash core/scripts/deployment-migrate.sh [--apply] [--root DIR] [--world DIR] [--json]
# Exit 0 nothing to do (or done), 3 something would change (no --apply), 1 a step refused.
set -u
cd "$(dirname "$0")/../.." || exit 2
case "$(uname -s 2>/dev/null || echo unknown)" in
    MINGW*|MSYS*|CYGWIN*) PY="py -3" ;;
    *)                    PY="python3" ;;
esac
exec $PY core/scripts/deployment_migrate.py "$@"
