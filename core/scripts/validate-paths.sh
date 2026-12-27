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
# validate-paths.sh --setup [AGENT]: init-mind.sh asks before it creates anything.
# Exits 1 when the project holds a memory that the new one would take the place of,
# as after a move of its folder. For a new AGENT also when a folder that this agent
# or another one names would not be used. Says which.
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
    # An editor on Windows leaves a CR at the end of the line.
    named="$(unset WORLD_PATH META_PATH; . "$1" >/dev/null 2>&1; printf '%s' "${!2:-}" | tr -d '\r')"
    # A path with a space and no quotes around it is nothing to bash, but Python and the service read it.
    [ -n "$named" ] || named="$(sed -n "s/^[[:space:]]*$2=//p" "$1" 2>/dev/null | tail -n 1 | tr -d '\r')"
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

# _vp_holds FOLDER: a file in it? With the slash find goes into the folder that a link leads to, too.
_vp_holds() { [ -n "$(find "$1/" -type f 2>/dev/null | head -n 1)" ]; }
# _vp_memory FOLDER: has a setup made a memory of it? Each one makes the first file in a world and the second in a
# meta. Any other file says too little: the start leaves a line of telemetry in the configured place before anybody
# looks there. And .initialized says too much: `mv world/* elsewhere/` leaves it behind.
_vp_memory() { [ -f "$1/knowledge/tree/_tree.yaml" ] || [ -f "$1/strategy-archive.yaml" ]; }
# _vp_cloud: is the memory in the cloud, and are the folders here only a cache of it? Not every shell has the setting,
# so .env.local is asked too, as in local-backend-staleness-check.sh.
_vp_cloud() {
    local backend="${STORAGE_BACKEND:-}"
    [ -n "$backend" ] || backend="$(grep -E '^[[:space:]]*STORAGE_BACKEND[[:space:]]*=' "$PROJECT_ROOT/.env.local" 2>/dev/null \
        | tail -1 | sed -E 's/^[^=]*=[[:space:]]*//; s/[[:space:]]*#.*$//; s/[[:space:]]*$//')"
    [ "$(printf '%s' "$backend" | tr '[:upper:]' '[:lower:]')" = "own-cloud" ]
}
# _vp_inside INNER OUTER: is the one folder in the other? _vp_disk FOLDER: the number of the disk that it is on.
_vp_inside() {
    local inner outer
    inner="$(cd "$1" 2>/dev/null && pwd -P)" outer="$(cd "$2" 2>/dev/null && pwd -P)"
    [ -n "$outer" ] && [ "${inner#"$outer"/}" != "$inner" ]
}
_vp_disk() {
    local disk
    disk="$(stat -c %d "$1" 2>/dev/null || stat -f %d "$1" 2>/dev/null)"
    printf '%s' "$disk"
}

# Once .mind-data/ exists, it decides where world and meta are, for every agent, and what an agent's
# local-paths.conf names is not looked at (_paths.sh). Then a further agent with folders in it takes the memory
# of the others out of their sight, and a world that is shared with another project is not used at all. Names each
# folder that a conf names, that is there and that nobody uses; true when there is one. $1: an agent that is being
# set up. Its own folders count while they are empty too, and .mind-data/ counts when the setup will create it.
_vp_told=""
_vp_not_in_use() {
    local world="${WORLD_DIR:-}" meta="${META_DIR:-}" md="$PROJECT_ROOT/.mind-data" conf agent key named used nothing
    if [ ! -d "$md" ]; then
        [ -n "${1:-}" ] || return 1
        local want="$md/" have="$world/ $meta/"
        if command -v cygpath >/dev/null 2>&1; then
            # Git Bash: $md is /c/..., a conf says C:/..., and Windows paths ignore case.
            want="$(cygpath -m "$md")/" have="${world:+$(cygpath -m "$world")}/ ${meta:+$(cygpath -m "$meta")}/"
            want="${want,,}" have="${have,,}"
        fi
        case "$have" in *"$want"*) world="$md/world" meta="$md/meta" ;; *) return 1 ;; esac
    fi
    for conf in "$(agents_root)"/*/local-paths.conf; do
        [ -f "$conf" ] || continue
        agent="$(basename "$(dirname "$conf")")"
        for key in WORLD_PATH META_PATH; do
            named="$(_vp_conf "$conf" "$key")"
            [ "$key" = WORLD_PATH ] && used="$world" || used="$meta"
            [ -d "$named" ] && ! [ "$named" -ef "$used" ] || continue
            [ "$agent" = "${1:-}" ] || _vp_holds "$named" || continue
            case "$_vp_told" in *"|$named|"*) continue ;; esac
            _vp_told="$_vp_told|$named|"
            nothing=""
            _vp_holds "$used" || nothing=", which holds nothing"
            [ -d "$used" ] || nothing=", which is not there now"
            _vp_warn "NOT IN USE: $named, the $key of agent '$agent'. In use is $used$nothing"
        done
    done
    [ -n "$_vp_told" ]
}
# What to do about it. Whoever has only these words has to get out, and nothing in them may lead to a memory that is gone.
_VP_RULE="All agents of a project share one world and one meta, and where there is a .mind-data/ it decides which, not local-paths.conf. Ask the user which two folders hold the project's memory. Put these two lines, with the quotes, into .mind-data/.env.local and into each agents/*/local-paths.conf, in place of the WORLD_PATH and META_PATH that are there:
    WORLD_PATH=\"<full path>\"
    META_PATH=\"<full path>\"
  Then run:
    bash core/scripts/mind-api-start.sh --restart"

# The folders in the project that are not the configured root of their kind, and that no agent names: FOLDER:ROOT,
# one a line. Such a repo-root world/|meta/ (2026-08-28 charter incident) holds files no other box, store, or git
# history can see. Script-lane writes bypass every write-time hook by design, so session-start detection is a
# load-bearing layer, not decoration. A link to the configured root is that root under a second name, not a stray:
# a character's home has `world -> knowledge`. And one that has the configured root in it (world/main) is in use.
# The two in .mind-data/ are what the steps above leave behind when the user chooses other folders: a stray as soon
# as they hold something.
_vp_strays() {
    local pair sub root
    for pair in "world:${WORLD_DIR:-}" "meta:${META_DIR:-}" ".mind-data/world:${WORLD_DIR:-}" ".mind-data/meta:${META_DIR:-}"; do
        sub="${pair%%:*}" root="${pair#*:}"
        [ -d "$PROJECT_ROOT/$sub" ] && [ ! "$PROJECT_ROOT/$sub" -ef "$root" ] || continue
        [ "$sub" = "${sub#.}" ] || _vp_holds "$PROJECT_ROOT/$sub" || continue
        # Never one that a conf names: it is some agent's memory, in use or not.
        _vp_named "$PROJECT_ROOT/$sub" || _vp_inside "$root" "$PROJECT_ROOT/$sub" || printf '%s\n' "$pair"
    done
}
# _vp_out_of_sight FOLDER ROOT: FOLDER is a memory, and the configured ROOT is another folder. So it looks when a conf
# names full paths and the project's folder was moved or got another name. Then FOLDER is all that the agents have
# learned, and once they have started since, there is a second, empty memory at the old place. But it can also be the
# old copy of one that somebody took elsewhere. Only the user knows. _vp_bring_back: what to do about the ones it was
# called for.
_vp_gone=() _vp_lines=""
_vp_out_of_sight() {
    local key=WORLD_PATH how="holds none"
    [ "$1" = "${1%meta}" ] || key=META_PATH
    [ -d "$2" ] || how="is not there"
    ! _vp_memory "$2" || how="holds another one"
    _vp_warn "MEMORY OUT OF SIGHT? No agent reads $1/. It holds a memory, and the configured root (${2:-none is named}) $how."
    _vp_gone+=("$1") _vp_lines="$_vp_lines
    $key=\"$PROJECT_ROOT/$1\""
}
_vp_bring_back() {
    local files="every agents/*/local-paths.conf that names the old place, or none"
    [ ! -d "$PROJECT_ROOT/.mind-data" ] || files="$files, and into .mind-data/.env.local"
    _vp_warn "  Leave it where it is, and ask the user which memory is theirs. So it looks when the project's folder was moved or got another name, and then the one here is all that the agents had learned until then. It also looks so when the configured root is on a drive that is not there now: then the drive has to come back, and nothing else.
  If it is the one here, put this, with the quotes, into $files, instead of what is there. Of two lines for the same key take only the one that the user has chosen:$_vp_lines
  Keep the folders that it named until now: what was learned in them since the move is in no other place. Do the rest that SETUP.md says at 'You renamed this folder', and run:
    bash core/scripts/mind-api-start.sh --restart
  If it is the one at the configured root, or a new one shall begin there, put the one here away and keep it. $(_vp_put_away "${_vp_gone[@]}")"
}
# _vp_put_away FOLDER...: the last step for folders that nobody uses.
_vp_put_away() {
    local sub aside
    if [ "$(_vp_disk "$PROJECT_ROOT")" = "$(_vp_disk "$PROJECT_ROOT/..")" ]; then
        printf 'In the project'\''s folder, run:'
        # The target is relative, because the Bash hook refuses a full path outside the project and names a folder
        # that housekeeping empties.
        for sub; do
            aside="${sub#.}"
            printf '\n    mv %s "../%s-%s-set-aside"' "$sub" "$(basename "$PROJECT_ROOT")" "${aside//\//-}"
        done
    else
        printf 'Ask the user for a place that lasts, and move it there: this project is a disk of its own, and what lies beside it can be gone with the container.'
    fi
}

if [ "${1:-}" = "--setup" ]; then
    _vp_stop=""
    # With own-cloud in the environment init-world.sh fills an empty root from the cloud. It doesn't ask .env.local.
    [ "${STORAGE_BACKEND:-}" = "own-cloud" ] || while IFS=: read -r _vp_sub _vp_root; do
        [ -n "$_vp_sub" ] && _vp_memory "$PROJECT_ROOT/$_vp_sub" && ! _vp_memory "$_vp_root" || continue
        if _vp_cloud; then
            printf 'ERROR: stopped before anything was set up.\n  .env.local says that the memory is in the cloud, but this command does not have the settings of that file. So the setup would not fetch the memory, and would begin an empty one. In the project'\''s folder, run it with them, all in one command:\n    set -a; . ./.env.local; set +a; bash core/scripts/init-mind.sh %s\n  If it stops here again, the value in the file is not exactly own-cloud, or bash cannot read one of the lines, for example one with a space after the =. Then tell the user, and print none of the lines: they can hold secrets.\n' "${AGENT_NAME:-<agent>}" >&2
            exit 1
        fi
        _vp_out_of_sight "$_vp_sub" "$_vp_root"
    done <<< "$(_vp_strays)"
    [ -z "$_vp_lines" ] || { _vp_bring_back; _vp_stop="Do what is said above."; }
    [ -n "${2:-}" ] && _vp_not_in_use "$2" && _vp_stop="$_VP_RULE"
    [ -n "$_vp_stop" ] || exit 0
    printf 'ERROR: stopped before anything was set up%s.\n  %s\n  After that, run init-mind.sh again.\n' "${2:+ for agent $2}" "$_vp_stop" >&2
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
    _vp_warn "  Nothing in there is lost, but no agent reads it. $_VP_RULE
  Leave the other folders as they are for now: they can hold all that an agent has learned."
    _vp_fail=$((_vp_fail+1))
fi

while IFS=: read -r _vp_sub _vp_root; do
    [ -n "$_vp_sub" ] || continue
    _vp_stray="$PROJECT_ROOT/$_vp_sub"
    _vp_fail=$((_vp_fail+1))
    if _vp_memory "$_vp_stray" && ! _vp_cloud; then
        _vp_out_of_sight "$_vp_sub" "$_vp_root"
        continue
    fi
    # Files are copied only into a memory. A root that is empty or not there has its drive away, or the cloud has not
    # filled it yet. What is copied there is out of sight once the drive is back, and with a copied .initialized the
    # setup fetches nothing from the cloud. And none of an older memory's files are copied.
    if _vp_memory "$_vp_stray" || ! _vp_memory "$_vp_root"; then
        _vp_warn "NOT READ: $_vp_sub/ in the project's folder. The configured root is ${_vp_root:-not named}. Leave the one here where it is, for something that an agent has learned can be in it, and ask the user where the memory is. On a drive that is not there now: then the drive has to come back, and nothing else. In the cloud: then the one here is something older. In the project, because its folder was moved or got another name: then do what SETUP.md says at 'You renamed this folder'."
        continue
    fi
    _vp_warn "STRAY $_vp_sub/ AT REPO ROOT: $_vp_stray is NOT the configured root ($_vp_root), and no agent names it — its contents are invisible to the authoritative store and the fleet. If it is a folder of the project's own, with nothing of a Mind in it, leave it alone. Else copy the files that the configured root lacks into it. Leave those that it has, also when they differ, and tell the user which ones differ: what only the ones in here say, no agent reads. Then put the folder away from the project's root, and keep it, for it can be all that an agent has learned. $(_vp_put_away "$_vp_sub")"
done <<< "$(_vp_strays)"
[ -z "$_vp_lines" ] || _vp_bring_back

if [ "$_vp_fail" -gt 0 ]; then
    printf '>> L3 PATH VALIDATOR: %d warning(s) — writes may land at wrong path\n' "$_vp_fail" >&2
else
    printf '>> L3 PATH VALIDATOR: ok\n' >&2
fi

exit 0  # fail-open (never blocks loop entry)
