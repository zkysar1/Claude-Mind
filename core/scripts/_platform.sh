# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Cross-platform path fix for Git Bash on Windows (MSYS2).
# Source this AFTER sourcing _paths.sh, BEFORE exec python3.
#
# Problem: MSYS converts /skill-name args to C:/Program Files/Git/skill-name.
# Fix: convert all path variables to Windows paths (so python3 finds scripts),
# then disable MSYS arg conversion (so /skill-name passes through unchanged).
# On Linux/Mac: no-op (MSYSTEM is unset).
# Every variable from _paths.sh must be converted here. If you add a new
# path variable to _paths.sh, add a _platform_mixed line below or python3 will
# receive MSYS Unix paths (/c/...) that resolve to the wrong location.

# Force Python I/O to UTF-8 for every script launched through a shell wrapper
# that sources this file. Windows defaults stdin/stdout/stderr to cp1252, which
# mojibakes non-ASCII JSON (em-dashes, smart quotes) before json.loads sees it.
# Every `-add.sh` wrapper sources _platform.sh before `exec python3`, so this
# one line covers all 23 stdin-reading scripts. rb-316 (2026-04-19) documents
# the original failure: em-dash stored as three cp1252-escape codepoints
# instead of \u2014. Do NOT remove without replacing — the stdin fix is NOT
# redundantly applied per script.
export PYTHONIOENCODING=utf-8

if [ "${MSYSTEM:-}" != "" ] && command -v cygpath &>/dev/null; then
    # _platform_mixed PATH sets _PLATFORM_MIXED to PATH in the mixed form `cygpath -m` gives (C:/a/b) and returns 0, or
    # returns 1 for a path it leaves to cygpath. Every $(cygpath ...) starts a process, and this file is sourced by every
    # hook and wrapper: seven starts a time, about half a second on a loaded box (measured 2026-12-14). Only a path that
    # needs no lookup is converted here: a drive path (/c/a/b or C:/a/b) of plain characters, with no empty, "." or ".."
    # part, no part that ends in a dot or a space, no symbolic link on the way, and, for /c/..., with /c/ really being
    # that drive. test_platform_mixed_path.py runs a table of shapes through both and compares.
    _platform_mixed() {
        local LC_ALL=C _p=$1 _d="" _rest="" _acc="" _tail=""
        case $_p in
            /[A-Za-z]/*) _d=${_p:1:1}; _rest=${_p:2}; [ "/$_d/" -ef "$_d:/" ] || _d="" ;;
            [A-Za-z]:/*) _d=${_p:0:1}; _rest=${_p:2} ;;
        esac
        case $_rest in
            *[!A-Za-z0-9_./\ -]*|*//*|*./*|*\ /*|*.|*\ ) _d="" ;;
        esac
        [ -n "$_d" ] || return 1
        _acc=${_d^^}:
        _tail=${_rest#/}
        while [ -n "$_tail" ]; do
            _acc+=/${_tail%%/*}
            [ -L "$_acc" ] && return 1
            case $_tail in */*) _tail=${_tail#*/} ;; *) _tail="" ;; esac
        done
        _PLATFORM_MIXED=${_d^^}:$_rest
    }
    _platform_mixed "$REPO_ROOT" && REPO_ROOT=$_PLATFORM_MIXED || REPO_ROOT="$(cygpath -m "$REPO_ROOT")"
    _platform_mixed "$PROJECT_ROOT" && PROJECT_ROOT=$_PLATFORM_MIXED || PROJECT_ROOT="$(cygpath -m "$PROJECT_ROOT")"
    _platform_mixed "$CORE_ROOT" && CORE_ROOT=$_PLATFORM_MIXED || CORE_ROOT="$(cygpath -m "$CORE_ROOT")"
    _platform_mixed "$CONFIG_DIR" && CONFIG_DIR=$_PLATFORM_MIXED || CONFIG_DIR="$(cygpath -m "$CONFIG_DIR")"
    # _paths.sh exports PYTHONPYCACHEPREFIX from the UNCONVERTED PROJECT_ROOT.
    # Under MSYS_NO_PATHCONV=1 a native python reads that /c/... value as
    # C:\c\... (or makes empty cwd-relative c/ dirs) and caches no bytecode
    # (). Rebuild it from the converted root: no extra cygpath spawn.
    if [ -n "${PYTHONPYCACHEPREFIX:-}" ]; then
        export PYTHONPYCACHEPREFIX="$PROJECT_ROOT/core/.pycache"
    fi
    # AGENT_DIR may be empty (no agent bound); META_DIR and WORLD_DIR are always set
    # _paths.sh exports ALIASES of these values (WORLD_PATH/MIND_WORLD,
    # META_PATH/MIND_META) at source time, i.e. still in MSYS /c/... form.
    # They are value-copies, so converting META_DIR/WORLD_DIR alone leaves the
    # aliases unconverted — and _paths.py prefers MIND_WORLD/MIND_META, so
    # python resolves /c/... rooted on the current drive (C:\c\... mangle;
    # broke every FORCE_FALLBACK tree.py scan, found 2026-07-14 at ZDS). Re-export
    # the aliases from the converted value. (Back-port of ZDS-Mind 3f946c9.)
    if [ -n "$META_DIR" ]; then
        _platform_mixed "$META_DIR" && META_DIR=$_PLATFORM_MIXED || META_DIR="$(cygpath -m "$META_DIR")"
        export META_PATH="$META_DIR" MIND_META="$META_DIR"
    fi
    if [ -n "$WORLD_DIR" ]; then
        _platform_mixed "$WORLD_DIR" && WORLD_DIR=$_PLATFORM_MIXED || WORLD_DIR="$(cygpath -m "$WORLD_DIR")"
        export WORLD_PATH="$WORLD_DIR" MIND_WORLD="$WORLD_DIR"
    fi
    if [ -n "$AGENT_DIR" ]; then
        _platform_mixed "$AGENT_DIR" && AGENT_DIR=$_PLATFORM_MIXED || AGENT_DIR="$(cygpath -m "$AGENT_DIR")"
    fi
    unset -f _platform_mixed
    unset _PLATFORM_MIXED
    # CONVERSION IS DECIDED PER WRAPPER, NOT ONLY HERE (). A wrapper that
    # hands local MSYS-form file paths on to a native program needs conversion, so it
    # must not take this switch: it exempts just its identifier-shaped `/...`
    # arguments instead (MSYS2_ARG_CONV_EXCL). The world layer's cloud-CLI wrapper
    # does this; grep this goal id for its block and its test.
    export MSYS_NO_PATHCONV=1
fi
