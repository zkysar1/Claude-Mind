#!/usr/bin/env bash
# experience-record.sh -- one writer for the hand-built experience records (user
# correction, interaction learning, research archive, encode-session chat session): a
# collision-free id, the .md first, the row through experience-add.sh, then a
# read-back. Detail and exit codes: core/scripts/experience-record.py.
#
#   bash core/scripts/experience-record.sh
#        --type user_correction|user_interaction|research|chat_session
#        --slug <words> --category <c> --summary "<one line>" --body-file <path|->
#        [--goal <id>] [--nodes k1,k2] [--anchor key | key=text]... [--tag <t>]...
#        [--agent <name>]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/experience-record.py" "$@"
