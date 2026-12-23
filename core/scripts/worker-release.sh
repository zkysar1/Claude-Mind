#!/usr/bin/env bash
# Release an unfinished worker unit and write the defer shape its kind needs
# (not-due long or short window, locus capability). See worker-release.py.
# Usage: worker-release.sh --goal G --source S --reason R --kind K [--gate T --window long|short --predicate-file F | --capability C]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/worker-release.py" "$@"
