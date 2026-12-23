#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- hook entry point: never add MCP or remote-service indirection here.
# Entry sentinel for hook-fire-audit: the mtime of core/logs/hook-fires/assistant-carrier-hook is the last fire.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/assistant-carrier-hook" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true
# Launch ledger (): count this firing before anything that can fail (see _hook_launch_count.sh).
{ source "${BASH_SOURCE[0]%/*}/_hook_launch_count.sh" && hook_launch_count Stop assistant-carrier-hook; } 2>/dev/null || true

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
_TMO=""
if command -v timeout >/dev/null 2>&1; then _TMO="timeout 22"; fi   # under the 30 s grant, after the 5 s stdin bound
AGENT="$(bash "$SCRIPT_DIR/session-binding-read.sh" "$SID" 2>/dev/null)" || AGENT=""
if ! [[ $AGENT =~ ^[a-z][a-z0-9_-]*$ ]]; then
  # No usable binding (): there is no agent, so no carrier ref to name. This used to end the hook in
  # silence while the session's commits stayed unpublished (a resumed idle session swept its own binding and
  # published nothing for days). The one script that holds the gates says whether a commit is at stake on a box
  # with no loop, and this relays that once. Where a loop runs, or nothing is unpushed, it stays silent.
  OUT="$(ITERATION_PUSH_TIMEOUT_S=15 $_TMO bash "$SCRIPT_DIR/iteration-push.sh" --publish-assistant \
    --repo "$(cd "$SCRIPT_DIR/../.." && pwd)" --worker-ref-agent "" --worker-ref-sid "$SID" 2>/dev/null)" || true
  if [[ $OUT =~ ASSISTANT-PUBLISH-UNBOUND\ n=([0-9]+) ]]; then
    printf '{"systemMessage": "[assistant-carrier] this session has no usable agent binding, so %s unpushed commit(s) on this box are not published at turn end, and no loop on this box publishes them. Restore the session binding, or publish by hand: git push origin HEAD:refs/workers/AGENT_NAME/%s (AGENT_NAME is the agent this session works as)"}\n' \
      "${BASH_REMATCH[1]}" "$SID"
  fi
  exit 0
fi
export MIND_AGENT="$AGENT"
source "$SCRIPT_DIR/_paths.sh" >/dev/null 2>&1 || exit 0
# The mode is the SESSION's own, which session-mode-get.sh answers: the binding's mode for a session its worker /stop
# landed, else the agent-wide agent-mode file. That file belongs to the box, and a worker stop never writes it. Read
# alone it left a landed assistant session unpublished wherever it still said autonomous: no loop runs there and the
# worker Body is closed (; measured 2026-12-14: one unpublished commit, this hook pushed nothing).
MODE="$(MIND_SID="$SID" bash "$SCRIPT_DIR/session-mode-get.sh" 2>/dev/null)" || MODE=""
# Only an assistant seat: a loop's commits leave through its close and tick, and a reader session writes nothing.
[ "$MODE" = assistant ] || exit 0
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
