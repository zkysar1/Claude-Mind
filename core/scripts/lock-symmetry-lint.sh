#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here. The one exception is the single loopback hop to the already-running daemon that core/scripts/_hook_eval.sh tries before the body below (, owner decision c142, hook-tax plan section 8): it never spawns the daemon, and any failure runs this file's original body unchanged.
# lock-symmetry-lint.sh
#
# Scans core/scripts/*.sh and world/scripts/*.sh for acquire/release pairs
# on the mkdir/rm-rf lock pattern and surfaces sites whose release predicate
# is not a superset of the acquire predicate — the class of bug that
# stranded .autocompact-serialize-lock (rb-356 fresh-eyes review).
#
# Structural surfacing, not semantic proof: emits both predicate chains
# per pair so the reader can judge symmetry. True superset-of-predicates
# decision is undecidable on arbitrary bash.
#
# Elevates guard-328 from LLM-review-time to tool-enforced.
#
# Exit 0: no acquire-without-release pairs found.
# Exit 1: one or more acquire sites have no matching release (lint-style).
# --force: always exit 0 (for WIP work).
# --check-pair <acquire-script> <release-script>: verify one specific pair.
#
# Wired into PostToolUse[Write|Edit|MultiEdit] in .claude/settings.json.
#
# DAEMON HOP ( u31) — the hook runs after every Write, Edit and MultiEdit, reads no stdin, exits 0 whatever it finds and
# prints nothing unless an ACQUIRE has no RELEASE; with its two interpreter starts that was 106 ms of every edit. The first thing it does
# is one loopback call to the daemon (core/scripts/_hook_eval.sh), which keeps the scan's verdict per corpus in core/scripts/_lock_symmetry_lint.py
# and answers 200 exactly when this body would print nothing, so a served call starts no interpreter here at all. Pinned by
# mind_api/tests/test_hook_eval_lock_symmetry_lint.py, which drives this file and the endpoint through the same corpora.

set -u

# Daemon fast path ( u31): one loopback call BEFORE anything else, and only for the call the hook makes: the arguments are
# exactly --quiet --force, and stdin is not a terminal (the hop reads stdin for the payload, and a hand run at a terminal would wait out
# its bound for something this script never read). On any other outcome (daemon down, timeout, an orphan to print, a token configured,
# flag off) the body below runs exactly as it always did. HOOKS_DAEMON_ENABLED=0 turns the hop off. Contract: core/scripts/_hook_eval.sh.
if [ "${HOOKS_DAEMON_ENABLED:-1}" != 0 ] && [ ! -t 0 ] && [ "$#" = 2 ] && [ "${1:-}" = --quiet ] && [ "${2:-}" = --force ]; then
    source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && hook_eval_try lock-symmetry-lint PostToolUse && exit 0
fi

source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/lock-symmetry-lint.py" "$@"
