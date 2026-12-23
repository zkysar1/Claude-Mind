#!/usr/bin/env bash
# Post-send WM records for /notify-user: notification_log row plus one
# proactive_escalation_log row per known blocker the message names.
# See notify-sent-record.py.
# Usage: notify-sent-record.sh --category C --subject S (--message M | --message-file F)
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/notify-sent-record.py" "$@"
