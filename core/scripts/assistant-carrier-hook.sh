#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- hook entry point: never add MCP or remote-service indirection here.
# Entry sentinel for hook-fire-audit: the mtime of core/logs/hook-fires/assistant-carrier-hook is the last fire.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/assistant-carrier-hook" 2>/dev/null ; unset _HF_DIR ; } 2>/dev/null || true

# assistant-carrier-hook.sh -- Stop hook (). When a turn ends in an assistant session, publish the
# box's unpushed commits to that session's carrier ref. Every safety gate lives in `iteration-push.sh
# --publish-assistant`; this file reads the Stop event, names the session's agent, and relays the one line that
# mode asks to surface. Why this shape: core/config/rationale/assistant-carrier-publish.md
#
# FAIL-OPEN (guard-141): it always exits 0, and stdout is empty or one {"systemMessage": ...} line. It never
# returns a block decision: whether a turn may end is stop-hook.sh's call alone.
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0
source "$SCRIPT_DIR/_hook_stdin.sh" 2>/dev/null || exit 0
PAYLOAD=""
hook_stdin_read PAYLOAD 5
# A copy of the key quoted inside a message arrives escaped (\"session_id\") and does not match.
[[ $PAYLOAD =~ \"session_id\"[[:space:]]*:[[:space:]]*\"([A-Za-z0-9_-]+)\" ]] || exit 0
SID="${BASH_REMATCH[1]}"
AGENT="$(bash "$SCRIPT_DIR/session-binding-read.sh" "$SID" 2>/dev/null)" || exit 0
[[ $AGENT =~ ^[a-z][a-z0-9_-]*$ ]] || exit 0
export MIND_AGENT="$AGENT"
source "$SCRIPT_DIR/_paths.sh" >/dev/null 2>&1 || exit 0
MODE="$(tr -d '[:space:]' 2>/dev/null < "$(agent_state_dir "$AGENT")/agent-mode")" || MODE=""
# Only an assistant seat: a loop's commits leave through its close and tick, and a reader session writes nothing.
[ "$MODE" = assistant ] || exit 0
_TMO=""
if command -v timeout >/dev/null 2>&1; then _TMO="timeout 22"; fi   # under the 30 s grant, after the 5 s stdin bound
OUT="$(ITERATION_PUSH_TIMEOUT_S=15 $_TMO bash "$SCRIPT_DIR/iteration-push.sh" --publish-assistant \
  --repo "$PROJECT_ROOT" --worker-ref-agent "$AGENT" --worker-ref-sid "$SID" 2>/dev/null)" || true
# The relayed values are digits, a checked agent name and a checked session id, so the JSON needs no escaping.
if [[ $OUT =~ ASSISTANT-PUBLISH-HELD\ n=([0-9]+)\ limit=([0-9]+) ]]; then
  printf '{"systemMessage": "[assistant-carrier] %s unpushed commits on this box; at %s or more nothing is published automatically. Review them, then publish with: git push origin HEAD:refs/workers/%s/%s"}\n' \
    "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" "$AGENT" "$SID"
elif [[ $OUT =~ ASSISTANT-PUBLISH-FAILED\ n=([0-9]+) ]]; then
  printf '{"systemMessage": "[assistant-carrier] %s unpushed commit(s) on this box could not be published: the push failed (see iteration-push.log in the .git directory). They stay on this box until a push succeeds."}\n' \
    "${BASH_REMATCH[1]}"
fi
exit 0
