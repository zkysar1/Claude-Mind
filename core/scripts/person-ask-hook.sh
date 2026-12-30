#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- runs before every model call of an embedded Mind: local files only, no daemon, no remote call.
# person-ask-hook.sh — while a person's message waits, one line with the next call: look it up first ().
#
# The runtime's PreLLMCall hook, declared in .zakcode/settings.json, a file Claude Code never reads. The runtime puts
# what this prints in front of that one call, as background context; it keeps nothing. It prints nothing when nothing
# is owed and it always exits 0: a hook that fails must not cost the Mind its call.
set -uo pipefail

SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPTS/_python_launcher.sh"
rt_python_launcher_into PYLAUNCH || PYLAUNCH=python3
cat >/dev/null || true   # the payload names no session, so nothing in it is needed
# Imported, not run as a script: python compiles a script on every run and reads an import's cached bytecode.
PYTHONPATH="$SCRIPTS${PYTHONPATH:+:$PYTHONPATH}" $PYLAUNCH -c \
    'import sys, body_manners; sys.exit(body_manners.main(["person-ask"]))' 2>/dev/null || true
exit 0
