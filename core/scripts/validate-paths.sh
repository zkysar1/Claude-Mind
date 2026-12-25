#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# validate-paths.sh — L3 path-defense ()
#
# Runs at session start (invoked by /prime Phase 0.5 right after session-state-get).
# Verifies each path resolved from <agent>/local-paths.conf (WORLD, META) plus AGENT_DIR:
#   (a) exists, (b) is a directory, (c) is writable.
#
# Fail-open by design: prints WARN on any failure and exits 0. The priority is
# visibility — L1 ( write-time hook) and L2 (permission-time gate)
# remain the enforcement layers. Sub-1s budget: skips expensive I/O.
#
# validate-paths.sh --setup AGENT: init-mind.sh asks before it creates anything for
# a new agent. Exits 1 when a folder that this agent or another one names would not
# be used, and says which.
#
# Cross-reference: rb-223 (honor-system pattern), guard-142 (fail-open gates),
# .claude/rules/path-resolution.md (why the stale-META bug motivated this).

set -uo pipefail
# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/_paths.sh"

_vp_warn() { printf '  WARN %s\n' "$*" >&2; }
_vp_info() { printf '  %s\n' "$*" >&2; }

# _vp_conf CONF KEY: the folder that an agent's local-paths.conf names. _vp_named FOLDER: does one of them name it?
_vp_conf() {
    local named
    named="$(unset WORLD_PATH META_PATH; . "$1" >/dev/null 2>&1; printf '%s' "${!2:-}")"
    case "$named" in ''|/*|?:/*) ;; *) named="$PROJECT_ROOT/$named" ;; esac
    printf '%s' "$named"
}
_vp_named() {
    local conf key
    for conf in "$(agents_root)"/*/local-paths.conf; do
        for key in WORLD_PATH META_PATH; do
            [ -f "$conf" ] && [ "$(_vp_conf "$conf" "$key")" -ef "$1" ] && return 0
        done
    done
    return 1
}

# Once .mind-data/ exists, it decides where world and meta are, for every agent, and what an agent's
# local-paths.conf names is not looked at (_paths.sh). Then a further agent with folders in it takes the memory
# of the others out of their sight, and a world that is shared with another project is not used at all. Names each
# folder that a conf names, that is there and that nobody uses; true when there is one. $1: an agent that is being
# set up. Its own folders count while they are empty too, and .mind-data/ counts when the setup will create it.
_vp_told=""
_vp_not_in_use() {
    local world="${WORLD_DIR:-}" meta="${META_DIR:-}" md="$PROJECT_ROOT/.mind-data" conf agent key named used
    if [ ! -d "$md" ]; then
        [ -n "${1:-}" ] || return 1
        case "$world/ $meta/" in *"$md/"*) world="$md/world" meta="$md/meta" ;; *) return 1 ;; esac
    fi
    for conf in "$(agents_root)"/*/local-paths.conf; do
        [ -f "$conf" ] || continue
        agent="$(basename "$(dirname "$conf")")"
        for key in WORLD_PATH META_PATH; do
            named="$(_vp_conf "$conf" "$key")"
            [ "$key" = WORLD_PATH ] && used="$world" || used="$meta"
            [ -d "$named" ] && ! [ "$named" -ef "$used" ] || continue
            [ "$agent" = "${1:-}" ] || [ -n "$(find "$named" -type f 2>/dev/null | head -n 1)" ] || continue
            case "$_vp_told" in *"|$named|"*) continue ;; esac
            _vp_told="$_vp_told|$named|"
            _vp_warn "NOT IN USE: $named, the $key of agent '$agent'. In use is $used"
        done
    done
    [ -n "$_vp_told" ]
}
_VP_RULE="All agents of a project share one world and one meta: ask the user which folders hold its memory, and name these two in each agents/*/local-paths.conf. While .mind-data/ is still empty, remove it: rmdir .mind-data/world .mind-data/meta .mind-data. Otherwise name a folder that is not in it in .mind-data/.env.local too (WORLD_PATH=... or META_PATH=...)"

if [ "${1:-}" = "--setup" ]; then
    _vp_not_in_use "${2:-}" || exit 0
    printf 'ERROR: stopped before anything was set up for agent %s.\n  %s. Then run init-mind.sh again.\n' "${2:-}" "$_VP_RULE" >&2
    exit 1
fi

printf '>> L3 PATH VALIDATOR (agent=%s)\n' "${AGENT_NAME:-<unset>}" >&2

_vp_fail=0
_vp_check() {
    # $1 = label, $2 = path
    local name="$1" path="$2"
    if [ -z "$path" ]; then
        _vp_warn "$name: NOT CONFIGURED"
        _vp_fail=$((_vp_fail+1))
        return
    fi
    _vp_info "$name: $path"
    if [ ! -e "$path" ]; then
        _vp_warn "  missing: path does not exist"
        _vp_fail=$((_vp_fail+1))
        return
    fi
    if [ ! -d "$path" ]; then
        _vp_warn "  not a directory"
        _vp_fail=$((_vp_fail+1))
        return
    fi
    local probe="$path/.paths-validator-probe-$$"
    if ! ( : > "$probe" ) 2>/dev/null; then
        _vp_warn "  not writable (L2 will enforce)"
        _vp_fail=$((_vp_fail+1))
        rm -f "$probe" 2>/dev/null
        return
    fi
    rm -f "$probe" 2>/dev/null
    _vp_info "  ok (exists, writable)"
}

_vp_check "WORLD_DIR" "${WORLD_DIR:-}"
_vp_check "META_DIR"  "${META_DIR:-}"
if [ -n "${AGENT_DIR:-}" ]; then
    _vp_check "AGENT_DIR" "$AGENT_DIR"
fi

if _vp_not_in_use; then
    _vp_warn "  Nothing in there is lost, but no agent reads it. $_VP_RULE. Then: bash core/scripts/mind-api-start.sh --restart"
    _vp_fail=$((_vp_fail+1))
fi

# Stray repo-root world/|meta/ (2026-08-28 charter incident): a literal
# PROJECT_ROOT/world or /meta that is NOT the configured root holds files no
# other box, store, or git history can see. Script-lane writes bypass every
# write-time hook by design, so session-start detection is a load-bearing
# layer, not decoration. A link to the configured root is that root under a
# second name, not a stray: a character's home has `world -> knowledge`.
for _vp_pair in "world:${WORLD_DIR:-}" "meta:${META_DIR:-}"; do
    _vp_sub="${_vp_pair%%:*}"; _vp_conf="${_vp_pair#*:}"
    # Never one that a conf names: it is some agent's memory, in use or not.
    _vp_named "$PROJECT_ROOT/$_vp_sub" && continue
    _vp_stray="$PROJECT_ROOT/$_vp_sub"
    if [ -d "$_vp_stray" ] && [ ! "$_vp_stray" -ef "$_vp_conf" ]; then
        _vp_warn "STRAY $_vp_sub/ AT REPO ROOT: $_vp_stray is NOT the configured root ($_vp_conf) — its contents are invisible to the authoritative store and the fleet. Migrate + remove it."
        _vp_fail=$((_vp_fail+1))
    fi
done

if [ "$_vp_fail" -gt 0 ]; then
    printf '>> L3 PATH VALIDATOR: %d warning(s) — writes may land at wrong path\n' "$_vp_fail" >&2
else
    printf '>> L3 PATH VALIDATOR: ok\n' >&2
fi

exit 0  # fail-open (never blocks loop entry)
