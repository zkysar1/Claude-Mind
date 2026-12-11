#!/usr/bin/env bash
# world-core-ref-check.sh -- advisory wrapper (): sources _paths.sh so $WORLD_PATH
# resolves, then checks the given world scripts (default: all of $WORLD_PATH/scripts/*.py)
# against origin/main's core/scripts. Exit 0 always unless --strict is passed through.
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/_paths.sh"
args=()
files=()
while [ $# -gt 0 ]; do
  case "$1" in
    --ref|--root) args+=("$1"); if [ $# -ge 2 ]; then args+=("$2"); shift; fi;;  # value-taking: the value is not a file
    -*) args+=("$1");;
    *) files+=("$1");;
  esac
  shift
done
[ ${#files[@]} -eq 0 ] && files=("$WORLD_PATH"/scripts/*.py)
source "$HERE/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
exec $PYLAUNCH "$HERE/world-core-ref-check.py" "${args[@]}" "${files[@]}"
