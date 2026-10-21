#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here. The one exception is the single loopback hop to the already-running daemon that core/scripts/_hook_eval.sh tries before the body below (, owner decision c142, hook-tax plan section 8): it never spawns the daemon, and any failure runs this file's original body unchanged.
# PostToolUse hook — record tool call to world/presence/<agent>.jsonl for cross-agent visibility.
# Visibility-only: fail-silent on ALL errors. MUST NEVER block tool execution.
# Schema: {ts, agent, tool, goal_id, phase, seq, session_id}
# Storage budget: ~140 bytes/entry × 200 calls/h ≈ 672KB/day, truncated to 1000 entries
# at session-end via aspirations-consolidate.
#
#  — Magic-wand framework improvement #1 (cross-agent presence). Polish layer
# over per-iteration team-state.last_active heartbeat: per-tool-call visibility so
# bravo can see alpha is mid-execution on a 10-minute goal without waiting for the
# next heartbeat tick. Lock contention: zero cross-agent (each agent owns its own file).
#
# Activation: LIVE -- bound by .claude/settings.json PostToolUse hook with
# matcher='*' (settings.json ~L360-367; fires on every tool call). The
# "deny-list-blocked / dormant" note is STALE (, 2026-06-20): the
# hook is active on this install. presence-tick.py bounds its stdin read so
# an orphaned pipe cannot hang the process (was 120-129h py.exe orphans).
set -uo pipefail
exec 2>/dev/null  # silence stderr — visibility hook must never produce noise

# Daemon fast path (): one loopback call BEFORE the interpreter launch, for both events this command is bound to.
# The daemon answers 200 only after doing what the body below does for that event: on PreToolUse the shared liveness tick, on
# PostToolUse the tick and then the presence record and its changelog row, written the way the STORAGE_BACKEND=local pin at the
# bottom makes the body write them. This command is bound to both events and the harness gives both one environment, so the
# helper reads the event out of the payload. On any other outcome (daemon down, timeout, error, a call the daemon declines,
# token configured, flag off) the body below runs exactly as it always did, on the same stdin. The daemon's record is the
# body's only for an environment that names no agent and no world, which is the harness's: with MIND_AGENT or MIND_AGENT_DIR
# set the body reads a phase from that agent's diary, and with MIND_WORLD or WORLD_PATH set it writes elsewhere, so no hop then.
# HOOKS_DAEMON_ENABLED=0 turns the hop off. Contract and the one-hop limit: core/scripts/_hook_eval.sh; owner decision c142.
if [ "${HOOKS_DAEMON_ENABLED:-1}" != 0 ] && [ -z "${MIND_AGENT:-}${MIND_AGENT_DIR:-}${MIND_WORLD:-}${WORLD_PATH:-}" ]; then
  source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && hook_eval_try presence-tick PreToolUse PostToolUse && exit 0
fi

source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$CORE_ROOT/scripts/_platform.sh" 2>/dev/null || true

# Delegate to presence-tick.py — heredoc-vs-stdin-vs-script pitfall avoided
# by running .py file directly so sys.stdin gets the hook JSON payload, not
# the script body. (The earlier all-bash heredoc approach had python3 read
# the heredoc as its script AND lost the hook payload.)
#
# STORAGE_BACKEND=local: this hook touches ONLY machine-local paths
# (presence/ is sync-excluded; team-state/diary/changelog resolve to the local
# cache), so it never needs the remote-storage client. Inheriting the box's
# remote-storage default made every fire instantiate the remote backend
# (client + credential setup) — measured ~0.16s of pure init on a fast box and
# multiple seconds on a slow one, where a fire can approach this hook's 5s
# timeout and be killed. Forcing the local backend cuts backend init to
# ~0.001s with byte-identical output (goal_id/phase/append are local either
# way), restoring the intended local-only fast path. ()
exec env STORAGE_BACKEND=local python3 "$CORE_ROOT/scripts/presence-tick.py"
