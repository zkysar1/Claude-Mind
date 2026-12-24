#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Centralized path resolution for the cognitive core.
# Source this at the top of every shell script.
#
# 4-tier architecture:
#   core/          — Framework (immutable)
#   meta/          — Meta-strategies (domain-agnostic, independent of domain data)
#   world/         — Collective domain state (shared across agents)
#   <agent-name>/  — Per-agent private state (one directory per agent)
#
# Sets: SCRIPT_DIR, CORE_ROOT, PROJECT_ROOT, CONFIG_DIR, REPO_ROOT
#       WORLD_DIR, META_DIR, AGENT_NAME, AGENT_DIR
#
# BASH_SOURCE[0] resolves to THIS file's location (not the caller's $0).
# This is critical — it anchors all paths to core/scripts/ regardless of cwd.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# CORE_ROOT is DELIBERATELY shell-only — assigned, never exported. The asymmetry
# with the exported PROJECT_ROOT on the next line is intentional and is documented
# here because it is otherwise a trap: it cost  (aspirations-consolidate
# Step 5.5 read os.environ['CORE_ROOT'] in a child `py -3 -c`, raised KeyError in
# every shell where $CORE_ROOT was set and correct, and — behind `2>/dev/null ||
# true` — reported rc=0 while truncating nothing, on every box, for months).
# DECISION (, 2026-08-07): keep it unexported. Measured blast radius of
# the gap was exactly ONE consumer repo-wide, now fixed at its own call site, so
# exporting would widen the environment of every child process for zero current
# beneficiary. If you need CORE_ROOT in a child, pass it explicitly at the call
# site — `CORE_ROOT="$CORE_ROOT" py -3 -c '...os.environ["CORE_ROOT"]...'` — which
# is what guard-165 already requires for every other runtime value anyway.
CORE_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"       # core/  (shell-only — see above)
export PROJECT_ROOT="$(cd "$CORE_ROOT/.." && pwd)"  # repo root (exported so world/scripts inherit it)
CONFIG_DIR="$CORE_ROOT/config"
REPO_ROOT="$PROJECT_ROOT"                        # legacy alias

# --- Python 3 interpreter resolution (WINDOWS SHELLS ONLY) ---
# On Git Bash / MSYS2 / Cygwin, `python3` may be a Microsoft Store stub that
# exits 49 or hangs. This block resolves a working launcher and caches a shim
# script in .python-shim/ (gitignored — delete the dir to re-detect).
#
# : GATED on a Windows shell; skipped entirely on Linux/macOS/WSL —
# no PATH prepend, no probe, no generation. python3 is native there, and a shim
# on a Linux box is not merely useless but dangerous: a shim that execs a
# PATH-relative launcher NAME, on a box whose `py` is itself an `exec python3`
# wrapper, forms an exec-loop — one PID, ~0 RSS, cpu_time ≈ elapsed — that no
# count/RSS monitor sees. It burned a full core on the fleet host for 3 days
# (rb-9904, guard-5772). The old unbounded probe could also SELF-INSTALL that
# loop: `python3 -c pass` entering an existing loop hangs, and a "python3 is
# unusable" verdict then wrote the very shim that loops.
#
# The gate reads $OSTYPE — set by bash itself at startup, no fork: `msys` on
# Git Bash/MSYS2, `cygwin` on Cygwin, `linux-gnu` on Linux/WSL, `darwin*` on
# macOS. Empty or anything else means "not a Windows shell" → skip. bash honours
# an INHERITED OSTYPE (set-if-not), which is what lets the regression test
# (core/scripts/tests/test_paths_python_shim.py) simulate either platform on
# either box.
_PY_SHIM_DIR="$SCRIPT_DIR/.python-shim"
case "${OSTYPE:-}" in
    msys*|cygwin*) _PY_SHIM_PLATFORM=1 ;;
    *)             _PY_SHIM_PLATFORM=0 ;;
esac
# TEST SEAM (). MIND_SKIP_PY_SHIM=1 suppresses the PATH prepend below.
# Unset in production, so the default path is unchanged for every real caller.
#
# Why it is needed: this block prepends .python-shim to the FRONT of PATH, so a
# test that stubs `python3` by prepending its own dir can NEVER win — the stub is
# shadowed the moment the script under test sources _paths.sh. Measured
# 2026-07-26: with a test shim first in PATH, `command -v python3` after sourcing
# still resolved to core/scripts/.python-shim/python3. That silently defeated
# test-infra-streak-dedup.sh CASE 8, whose shim exists to simulate a CRASHED
# monitor — the real monitor ran instead, reported "no alerts", and the case
# failed as "expected exit 1, got rc=0". Windows-only: on Linux python3 is native,
# no shim is created, and the test's stub wins normally.
#
# Only ever set this in a test that provides its own python3 on PATH. Setting it
# without one leaves `python3` unresolvable on Windows.
if [ "${MIND_SKIP_PY_SHIM:-}" = "1" ] || [ "$_PY_SHIM_PLATFORM" = "0" ]; then
    :   # test-controlled, or not a Windows shell: leave PATH alone
elif [ -x "$_PY_SHIM_DIR/python3" ]; then
    export PATH="$_PY_SHIM_DIR:$PATH"
    # Backfill: older shim dirs only had python3 — also expose `python` for
    # LLM-issued bare `python` pipes (Windows Store stub eats the system one).
    if [ ! -x "$_PY_SHIM_DIR/python" ]; then
        cp "$_PY_SHIM_DIR/python3" "$_PY_SHIM_DIR/python" 2>/dev/null && \
            chmod +x "$_PY_SHIM_DIR/python"
    fi
elif ! timeout 15 python3 -c "pass" &>/dev/null; then
    # BOUNDED probe (). A hang here — rc=124 — is the Store stub's
    # signature (or an exec-loop already on PATH) and reads as "python3 is
    # unusable", which is exactly the condition the shim exists for. The
    # platform gate above is what makes acting on that verdict safe: this
    # branch can never run on a Linux box, so it can never self-install a
    # Linux exec-loop.
    _PY_TARGET=""
    if command -v py &>/dev/null; then
        _PY_TARGET="$(command -v py)"
    elif command -v python &>/dev/null && \
         timeout 15 python -c "import sys;sys.exit(0 if sys.version_info>=(3,8) else 1)" &>/dev/null; then
        _PY_TARGET="$(command -v python)"
    fi
    # Never generate from a candidate that resolves inside the shim dir itself.
    case "$_PY_TARGET" in
        "$_PY_SHIM_DIR"/*) _PY_TARGET="" ;;
    esac
    if [ -n "$_PY_TARGET" ]; then
        mkdir -p "$_PY_SHIM_DIR"
        # The generated shim execs the ABSOLUTE path resolved HERE, at
        # generation time — never a bare launcher name re-resolved per call.
        # The pre-2026-09-01 shim looped over candidate NAMES (py python
        # python3 /c/Windows/py) because subprocess chains strip C:\Windows
        # from PATH; an absolute path needs no PATH at all, so that concern is
        # moot, and a name can no longer resolve back into a wrapper that
        # execs `python3` by name. If the interpreter moves, the shim fails
        # LOUDLY (rc=127, naming the remedy) instead of guessing.
        cat > "$_PY_SHIM_DIR/python3" <<PYSHIM
#!/usr/bin/env bash
# Generated by core/scripts/_paths.sh (). Delete this directory to
# re-detect. Absolute target resolved at generation — never a bare name.
_py="$_PY_TARGET"
if [ -x "\$_py" ]; then
    exec "\$_py" "\$@"
fi
echo "python3 shim: \$_py is gone — delete \$(dirname "\$0") to re-detect" >&2
exit 127
PYSHIM
        chmod +x "$_PY_SHIM_DIR/python3"
        cp "$_PY_SHIM_DIR/python3" "$_PY_SHIM_DIR/python"
        chmod +x "$_PY_SHIM_DIR/python"
        export PATH="$_PY_SHIM_DIR:$PATH"
    fi
    unset _PY_TARGET
fi
unset _PY_SHIM_DIR _PY_SHIM_PLATFORM

# --- Centralized Python bytecode cache (2026-05-19, plan v1 step 0.20) ---
# Without this, Python writes __pycache__/ subdirs next to every .py file —
# producing scattered cache dirs across core/scripts/, mind_api/src/, tests/,
# every agent's reports/, etc. PYTHONPYCACHEPREFIX (Python 3.8+) routes ALL
# bytecode caches to a single mirrored tree under core/.pycache/, keeping
# the source tree clean. Already gitignored. Inherited by every subprocess
# that sources _paths.sh.
export PYTHONPYCACHEPREFIX="$PROJECT_ROOT/core/.pycache"

# --- Session ID ---
# MIND_SESSION_ID is set by the caller (hooks extract from stdin JSON,
# LLM Bash calls use MIND_AGENT prefix which bypasses SID resolution).
# No shared-file fallback — that path was retired with the bridge file
# (rb-386); multi-terminal race made it a single-writer design that
# broke under concurrent agents.

# --- Tier 4: Per-agent private state ---
# Resolution: MIND_AGENT env var. That's it. One path.
# The PreToolUse[Bash] hook (bash-agent-inject.sh) auto-injects this env var
# on LLM Bash calls by reading .active-agent-<SID>. Hooks called directly by
# Claude Code (SessionStart, Stop, etc.) don't have the env var — they fall
# through to the auto-detect block below.
AGENT_NAME="${MIND_AGENT:-}"

# --- Agent-dir resolution (Phase 2.5.C/D) ---
# Empty string = agent dirs at PROJECT_ROOT (legacy layout, pre-2026-05-19).
# Currently "agents" — agent dirs live at PROJECT_ROOT/agents/<name>.
# AGENTS_PARENT_DIR MUST stay in sync across all 3 resolver layers:
#   core/scripts/_paths.py
#   core/scripts/_paths.sh       (this file)
#   mind_api/src/agent_paths.py
# Plus 2 import-cycle-proof inlined copies:
#   core/scripts/_agents.py
#   core/scripts/path-resolution-hook.py
# See CLAUDE.md "Agent-dir Resolution" section.
AGENTS_PARENT_DIR="agents"

agents_root() {
    if [ -n "$AGENTS_PARENT_DIR" ]; then
        printf '%s/%s' "$PROJECT_ROOT" "$AGENTS_PARENT_DIR"
    else
        printf '%s' "$PROJECT_ROOT"
    fi
}

agent_dir() {
    if [ -n "$AGENTS_PARENT_DIR" ]; then
        printf '%s/%s/%s' "$PROJECT_ROOT" "$AGENTS_PARENT_DIR" "$1"
    else
        printf '%s/%s' "$PROJECT_ROOT" "$1"
    fi
}

# --- Per-session dirs (Phase 2.6) ---
# Each agent has agents/<name>/sessions/<SID>/ for that session's snapshot
# state (binding, runner-token, scratch, iteration-checkpoint, etc.).
# Cross-session state stays in agents/<name>/session/ (singular).
SESSIONS_DIRNAME="sessions"
SESSION_DIRNAME="session"

agent_sessions_root() {
    # Parent dir for all per-session dirs for one agent.
    # Args: $1=agent_name
    printf '%s/%s' "$(agent_dir "$1")" "$SESSIONS_DIRNAME"
}

agent_session_dir() {
    # Per-session dir for one (agent, sid). Dir name IS the sid.
    # Args: $1=agent_name, $2=sid
    printf '%s/%s/%s' "$(agent_dir "$1")" "$SESSIONS_DIRNAME" "$2"
}

agent_state_dir() {
    # Cross-session state dir (the singular 'session/' dir).
    # Holds files that survive across sessions (agent-state, agent-mode,
    # persona-active, handoff.yaml, pending-questions.yaml, etc.).
    # Args: $1=agent_name
    printf '%s/%s' "$(agent_dir "$1")" "$SESSION_DIRNAME"
}

retrieval_session_path() {
    # Effective retrieval/utilization manifest path, Body-aware ().
    # Shell mirror of _paths.py::retrieval_session_path and of
    # mind_api/src/agent_paths.py::AgentPaths.retrieval_session_path — see the
    # Python docstring for why the two halves must agree.
    #
    # The activation signal is the forked per-session working-memory.yaml, the
    # same predicate body_state_path() uses: only a NON-REDUCER Body has one,
    # so a reducer/observer/single-Body session takes the agent-wide fallback
    # and behaves byte-identically to the pre-Body layout.
    #
    # NOTE THE BASENAME DIFFERS BY SIDE — body-retrieval-session.json vs
    # retrieval-session.json. That asymmetry is why callers must use this
    # helper rather than composing "$(agent_state_dir "$1")/retrieval-session.json"
    # by hand: the hand-built form resolved to a file the writer never writes,
    # which left the whole utilization lane inert on every worker Body.
    #
    # TAKES THE AGENT DIRECTORY, NOT THE AGENT NAME. $AGENT_DIR honours the
    # MIND_AGENT_DIR override seam (the _AGENT_DIR_OVERRIDE block below --
    # anchored by NAME, the line number here had drifted) while agent_dir() rebuilds
    # from PROJECT_ROOT and does not — so a name-based version would silently
    # discard a caller-resolved agent dir, which is the same single-source-of-
    # truth violation this helper exists to remove. Pass whatever dir the
    # caller already resolved.
    #
    # Args: $1=agent_dir (a PATH), $2=sid (optional; defaults to $MIND_SID)
    local _adir="$1"
    local _sid="${2:-${MIND_SID:-}}"
    if [ -n "$_sid" ] && [ -f "$_adir/$SESSIONS_DIRNAME/$_sid/working-memory.yaml" ]; then
        printf '%s/%s/%s/body-retrieval-session.json' "$_adir" "$SESSIONS_DIRNAME" "$_sid"
        return 0
    fi
    printf '%s/%s/retrieval-session.json' "$_adir" "$SESSION_DIRNAME"
}

# --- External path configuration ---
# world/ and meta/ live at user-supplied external paths (shared drive, NAS, etc.).
# Each agent stores its own config in <agent>/local-paths.conf.
#
# Plan v1 step 0.1 (2026-05-19) — HARD CUT: NO fallback to PROJECT_ROOT/world
# or PROJECT_ROOT/meta when unconfigured. See _paths.py header for the full
# rationale. The shell variant mirrors the Python behavior: WORLD_DIR/META_DIR
# resolve to empty strings when no conf is found, and `$WORLD_DIR/foo`
# expansions produce `/foo` — clearly broken paths that fail loudly on the
# next filesystem operation rather than silently writing into PROJECT_ROOT.
# MIND_AGENT_DIR (test-only override; UNSET in production) points the
# $AGENT_DIR CONSTANT at a caller-supplied dir instead of live
# PROJECT_ROOT/agents/<name>.
#
# SCOPE: THAT CONSTANT ONLY -- the agent_dir()/agent_state_dir() FUNCTION
# family rebuilds from PROJECT_ROOT and consults this override NOWHERE, so a
# test that sets it and then drives a script calling $(agent_dir NAME) still
# touches LIVE agent state and still passes. Correct by design (a named lookup
# must not collapse every name onto one dir), byte-equivalent to _paths.py, and
# NOT a resolver-mirroring gap. Tell: resolving via $AGENT_DIR is isolated;
# calling agent_dir NAME is not. guard-2985; measured .
#
# Mirrors the Tier 4 `_agent_dir_override` block in _paths.py (anchored by NAME
# -- the line numbers this comment used to carry had drifted 140 lines).
# Closes the asymmetry () where _paths.py
# honored the override but _paths.sh did not — which FORCED framework tests that
# invoke a bash script to create a real agents/<name> dir under live PROJECT_ROOT
# (the running fleet then ADOPTS it mid-test via agents_root().glob(*/local-paths.conf)
# and writes into it; on Windows the open handle defeats rmtree(ignore_errors=True),
# leaking the dir into live agents/). No-op in production where MIND_AGENT_DIR is
# never set: _AGENT_DIR_OVERRIDE is empty and every branch below behaves as before.
_AGENT_DIR_OVERRIDE="${MIND_AGENT_DIR:-}"
if [ -n "$_AGENT_DIR_OVERRIDE" ] && [ -f "$_AGENT_DIR_OVERRIDE/local-paths.conf" ]; then
    source "$_AGENT_DIR_OVERRIDE/local-paths.conf"
elif [ -n "$AGENT_NAME" ] && [ -f "$(agent_dir "$AGENT_NAME")/local-paths.conf" ]; then
    source "$(agent_dir "$AGENT_NAME")/local-paths.conf"
else
    # MIND_AGENT unset OR naming an unprovisioned agent (see the two-case note
    # below) — use the first available conf that actually sets
    # WORLD_PATH (hooks/daemon don't have the env var). An empty or partial
    # conf (e.g. an abandoned `/start <agent>` that created the agent dir + an
    # empty local-paths.conf at Phase A2 but never completed Phase B path
    # config) must NOT win just by sorting first. Mirrors the _paths.py
    # _read_local_paths fix (2026-06-14: empty agents/delta/local-paths.conf
    # sorted before omni's and resolved WORLD_DIR empty).
    # The warning makes the silent wrong-agent read visible ( root
    # cause B). The two PreToolUse hooks that source this file
    # (bash-agent-inject.sh, path-resolution-hook.sh) use `2>/dev/null`, which
    # suppresses stderr emitted during sourcing — so the warning fires only for
    # LLM Bash tool calls where the inject hook actually missed (MIND_AGENT
    # genuinely empty at use time).
    # Count agent confs first: the "hook miss" warning below is only meaningful
    # when the first-agent fallthrough is AMBIGUOUS (2+ agents -- picking
    # first-of-many can read the WRONG agent's world). A single-agent deployment
    # has exactly one conf, so the fallthrough is unambiguous and the warning is
    # pure noise -- suppress it there. Multi-agent deployments keep the warning:
    # it is the signal that catches a genuine wrong-agent read ( / routed
    # from a downstream single-agent deployment, ; preserves the
    #  multi-agent hook-miss diagnostic).
    _CONF_COUNT=0
    for _CC in "$(agents_root)"/*/local-paths.conf; do
        [ -f "$_CC" ] && _CONF_COUNT=$((_CONF_COUNT + 1))
    done
    unset _CC
    # TWO DISTINCT CASES REACH THIS BRANCH, and only one of them is ambiguity
    # (). The conf-count suppression above is correct for the UNSET
    # case and WRONG for the named-but-missing case:
    #   (a) MIND_AGENT unset            -> genuine ambiguity; warn only when 2+
    #       confs make the pick non-obvious (the  hook-miss signal).
    #   (b) MIND_AGENT SET but its conf is absent -> ALWAYS an error, at ANY
    #       conf count. Nothing is ambiguous: a specific agent was named and it
    #       is not provisioned here. AGENT_DIR still resolves to that named
    #       (nonexistent) dir while WORLD/META come from someone else's conf, so
    #       the process looks healthy on world reads and misroutes agent-private
    #       writes. _paths.py has warned on this case since ; this side
    #       was silent because the `-z "$AGENT_NAME"` guard excludes it. Measured
    #       2026-08-17: identical input, python warned, bash said nothing.
    for _CONF in "$(agents_root)"/*/local-paths.conf; do
        [ -f "$_CONF" ] || continue
        source "$_CONF"
        if [ -n "${WORLD_PATH:-}" ]; then
            # SILENCE GATE () -- MIRROR of the same gate in
            # core/scripts/_paths.py _read_local_paths() (guard-867: an
            # agent-dir/path-resolver change must be mirrored across every
            # resolver layer). Keep the two predicates identical.
            # Quiet ONLY when BOTH harms are unreachable:
            #   .mind-data/ exists -> WORLD/META come from that tier, so which
            #     conf the loop picked cannot matter ( M1);
            #   the named agent dir exists -> AGENT_DIR (which this warning
            #     itself notes "still points at the named agent") resolves to a
            #     real provisioned dir, so agent-private writes are not
            #     misrouted into new cruft.
            # Either predicate ALONE is insufficient: .mind-data covers WORLD/
            # META only, and it is the agent-dir half that still bites. Measured
            # 2026-08-30 (zeta): 6 of 7 real fleet agents have no conf,
            # so this fired on ~6/7 invocations naming a polluter that does not
            # exist; with the gate, `test-alpha-zzz` (the literal 
            # pattern) stays LOUD.
            if [ -d "$PROJECT_ROOT/.mind-data" ] && [ -n "$AGENT_NAME" ] \
                 && [ -d "$(agent_dir "$AGENT_NAME")" ]; then
                : # neither harm reachable -- silent by design
            elif [ -n "$AGENT_NAME" ]; then
                echo "[_paths] WARN: MIND_AGENT='$AGENT_NAME' but $(agent_dir "$AGENT_NAME")/local-paths.conf does not exist. Falling through to first-available conf ($(basename "$(dirname "$_CONF")")) for WORLD/META; AGENT_DIR still points at the named agent. Likely a test polluter set MIND_AGENT without restoring it (g-115-960 / g-115-6417)." >&2
            elif [ "$_CONF_COUNT" -gt 1 ]; then
                echo "[_paths] WARN: MIND_AGENT unset, falling through to first agent: $(basename "$(dirname "$_CONF")"). This is usually a hook miss -- check core/logs/bash-inject-misses.jsonl for the SID (g-115-1146)." >&2
            fi
            break
        fi
    done
    unset _CONF _CONF_COUNT
fi

# --- .mind-data/ local storage root ( M1, ) ---
# Symmetric to the .mind-data/ block in _paths.py and mind_api/src/agent_paths.py
# (3 resolver layers, no shared code). When PROJECT_ROOT/.mind-data/ exists it is
# the local storage root by convention (world -> .mind-data/world,
# meta -> .mind-data/meta); an optional .mind-data/.env.local overrides per-tier
# paths via WORLD_PATH/META_PATH. GATED on the dir existing, so a repo without it
# keeps the legacy env -> local-paths.conf -> empty chain. Live agents (external
# local-paths.conf, no .mind-data/ dir) skip this tier and resolve via their conf.
_MD_DIR="$PROJECT_ROOT/.mind-data"
_MD_WORLD=""
_MD_META=""
if [ -d "$_MD_DIR" ]; then
    if [ -f "$_MD_DIR/.env.local" ]; then
        # Read overrides in subshells that FIRST unset the inherited legacy
        # value, so the result reflects ONLY what .env.local sets (never the
        # $WORLD_PATH/$META_PATH already sourced from local-paths.conf above).
        _MD_WORLD="$( unset WORLD_PATH; . "$_MD_DIR/.env.local" >/dev/null 2>&1; printf '%s' "${WORLD_PATH:-}" )"
        _MD_META="$( unset META_PATH; . "$_MD_DIR/.env.local" >/dev/null 2>&1; printf '%s' "${META_PATH:-}" )"
    fi
    [ -z "$_MD_WORLD" ] && _MD_WORLD="$_MD_DIR/world"
    [ -z "$_MD_META" ] && _MD_META="$_MD_DIR/meta"
fi

# --- Tier 2: Meta-strategies ---
# Priority: MIND_META env > .mind-data/ (.env.local META_PATH | meta default) >
# legacy local-paths.conf META_PATH > empty. ( M1; 2026-05-19 hard-cut
# preserved -- empty when nothing configured.)
META_DIR="${MIND_META:-${_MD_META:-${META_PATH:-}}}"

# --- Tier 3: Collective domain state ---
# Priority: MIND_WORLD env > .mind-data/ (.env.local WORLD_PATH | world default) >
# legacy local-paths.conf WORLD_PATH > empty. ( M1)
WORLD_DIR="${MIND_WORLD:-${_MD_WORLD:-${WORLD_PATH:-}}}"

# : EXPORT the resolved roots under the names OwnCloudBackend.from_env
# reads. from_env resolves a governed path via MIND_WORLD/WORLD_PATH and
# MIND_META/META_PATH ONLY (never WORLD_DIR/META_DIR). _paths.sh computed
# WORLD_DIR/META_DIR as PLAIN (non-exported) vars, so a direct-python subprocess
# spawned by a _paths.sh-sourcing script (loop-state-bump-counters.py,
# aspirations-increment-sessions-active, tree-encoding-drift-gate) that calls
# from_env for a lock saw none of the four and failed lock-acquire (fail-open,
# but froze loop counters + skipped drift ticks — observed fleet-wide on the
# own-cloud boxes). Aliasing them to the resolved *_DIR fixes it. Guarded on
# non-empty so an unconfigured repo exports nothing (empty == unset for from_env's
# falsy check). Idempotent on re-source: *_DIR was computed FROM these same vars.
[ -n "$WORLD_DIR" ] && export WORLD_DIR WORLD_PATH="$WORLD_DIR" MIND_WORLD="$WORLD_DIR"
[ -n "$META_DIR" ] && export META_DIR META_PATH="$META_DIR" MIND_META="$META_DIR"
# : AGENT_WRITE_PATH is assigned by local-paths.conf as a PLAIN var
# (sourced above), never exported here, so a python child spawned by a
# _paths.sh-sourcing script (goal-selector.sh -> _runner_capabilities.py) saw
# None and never derived product-runtime — hiding every requires_capability
# goal from reducer seats that DO hold the product repo (presented as
# not_my_lane on ). Same class as  above: export the
# resolved value, guarded non-empty so an unconfigured box exports nothing.
[ -n "${AGENT_WRITE_PATH:-}" ] && export AGENT_WRITE_PATH

unset _MD_DIR _MD_WORLD _MD_META
if [ -n "$_AGENT_DIR_OVERRIDE" ]; then
    AGENT_DIR="$_AGENT_DIR_OVERRIDE"   # test override (); UNSET in prod
elif [ -n "$AGENT_NAME" ]; then
    AGENT_DIR="$(agent_dir "$AGENT_NAME")"
else
    AGENT_DIR=""
fi
unset _AGENT_DIR_OVERRIDE

# --- Windows shell auto-detect ---
# Python subprocess helpers (state-update-audit.py, precheck-eval.py, etc.) read
# MIND_SHELL with fallback to 'bash'. On Windows the default /usr/bin/bash
# under MINGW64/MSYS doesn't accept `C:/...` drive-letter paths when invoked
# as a bare name via PATH lookup, causing silent "No such file or directory"
# failures for helper .sh calls. Fix: auto-detect and export MIND_SHELL as
# the Windows-style absolute path of the local bash via `cygpath -m`. Same
# pattern as background-jobs.sh — when `bash_path` is absolute, Python
# subprocess invokes it directly (no PATH lookup) and the MSYS/Git-Bash
# binary parses `C:/...` script args correctly. See
# world/conventions/windows-shell-config.md.
# --- canon_dir — comparable spelling of a directory path () -------
# Emits $1 with trailing slashes stripped and, when the directory EXISTS, fully
# resolved via `cd -P` (symlinks and `..` collapsed). Pure bash on purpose:
# `realpath` is absent from some Git Bash installs and this runs inside the
# shared-runtime claim gate on every box.
#
# A NONEXISTENT path is returned trailing-slash-stripped and otherwise as-is.
# That fallback is safe for a gate that compares against a directory it expects
# to exist: any alternate spelling of an EXISTING directory is itself an
# existing path, so a path that fails to resolve cannot be a spelling of one
# that does. Callers comparing two possibly-absent paths get plain string
# equality, i.e. today's behavior, never a false match.
canon_dir() {
    local d="${1:-}"
    [ -z "$d" ] && return 0
    while [ "$d" != "/" ] && [ "$d" != "${d%/}" ]; do d="${d%/}"; done
    if [ -d "$d" ]; then
        (cd -P "$d" 2>/dev/null && pwd) || printf '%s\n' "$d"
    else
        printf '%s\n' "$d"
    fi
}

# --- git_available — cached probe (Phase 2.2 packaging cleanup) -------------
# Returns 0 if git is installed AND PROJECT_ROOT is a git work tree; 1 else.
# Cached per-process via MIND_GIT_AVAILABLE so repeat callers don't re-fork
# `git rev-parse`. Framework degrades gracefully without git — iteration-commit.sh
# soft-exits, pre-commit gates don't fire (hooks don't exist), post-commit
# daemon recycle is lost. Learning loop is git-independent.
git_available() {
    if [ -n "${MIND_GIT_AVAILABLE:-}" ]; then
        [ "$MIND_GIT_AVAILABLE" = "1" ]
        return $?
    fi
    if ! command -v git >/dev/null 2>&1; then
        export MIND_GIT_AVAILABLE=0
        return 1
    fi
    if ! (cd "$PROJECT_ROOT" && git rev-parse --git-dir >/dev/null 2>&1); then
        export MIND_GIT_AVAILABLE=0
        return 1
    fi
    export MIND_GIT_AVAILABLE=1
    return 0
}

# --- cap_log_file PATH [MAX_BYTES] [KEEP_LINES] — guard-586 inline rotation ---
# Size cap then truncate-to-last-N-lines, for append-only plain-text logs that
# no code path reads (spawn.log). Format-agnostic on purpose: spawn.log is a
# MIXED sink (shell `[ts] daemon-start:` lines plus the daemon's raw
# stdout/stderr), so jsonl_hygiene.py does not apply to it.
#
# DISPOSITION: truncate, NOT archive-then-truncate. archive-before-delete.md
# scopes itself to "records the system cannot trivially regenerate", and the
# blast-radius check says spawn.log is not one: it is a write-only diagnostic
# sink with ZERO production readers (the only two greps that touch it are tests
# driving their own RT_SPAWN_LOG tmp override), and mirror_health.py:16
# independently records it as "unbounded, rotation-fragile, and historical"
# while deliberately declining to depend on it. The newest KEEP_LINES are
# retained, so this is a bounded window, not a delete — and archiving a
# multi-gigabyte daemon stdout transcript would cost more disk than the
# unboundedness it is meant to protect against.
#
# COPYTRUNCATE, NOT `tail > tmp && mv tmp log` — this is the one place the
# obvious precedent (iteration-close.sh's orphan-log trim) is WRONG, and silently so.
# spawn.log is held open on fd 1 AND fd 2 by a daemon that outlives every shell
# here (verified on a fleet box: flags=0102001, O_APPEND set on both). `mv` swaps the
# inode, so the daemon keeps appending to the orphaned one: its output vanishes
# and the freed space is not reclaimed until the daemon restarts. Measured under
# a live O_APPEND writer — mv landed 5/40 subsequent lines, copytruncate 39/40
# (the 1 is the inherent sub-ms truncate race; with O_APPEND that is a dropped
# line, never interleaved corruption). `cat tmp > path` keeps the SAME inode, so
# every open fd follows the file to its new end.
#
# Fail-open by contract, mirroring the `|| true` posture of the two callers that
# log here: a rotation must never be able to break a daemon spawn. Every path
# returns 0.
cap_log_file() {
    local path="${1:-}"
    local max_bytes="${2:-${MIND_LOG_CAP_BYTES:-10485760}}"   # 10 MiB
    local keep_lines="${3:-${MIND_LOG_CAP_KEEP_LINES:-2000}}"
    [ -n "$path" ] && [ -f "$path" ] || return 0
    local size
    size="$(stat -c%s "$path" 2>/dev/null || stat -f%z "$path" 2>/dev/null || echo 0)"
    # Single stat, then out — the under-cap case is the hot path and costs one fork.
    [ "$size" -gt "$max_bytes" ] 2>/dev/null || return 0
    local tmp="${path}.cap.$$"
    if tail -n "$keep_lines" "$path" > "$tmp" 2>/dev/null \
       && cat "$tmp" > "$path" 2>/dev/null; then
        # Record the truncation IN the log, so a reader who finds the file
        # starting mid-stream sees why rather than suspecting corruption.
        printf '[%s] log-cap: truncated %s (was %s bytes; kept last %s lines)\n' \
            "$(date +%Y-%m-%dT%H:%M:%S 2>/dev/null || echo unknown)" \
            "$path" "$size" "$keep_lines" >> "$path" 2>/dev/null || true
    fi
    rm -f "$tmp" 2>/dev/null || true
    return 0
}

# --- platform / shell resolution (MEMOIZED) --------------------------------
# The block below produces exactly ONE durable value -- MIND_SHELL -- out of
# `uname -s` plus up to three `cygpath` calls. Those inputs are MACHINE
# CONSTANT, but this file is sourced by all eleven PreToolUse[Bash] hooks on
# EVERY Bash tool call, so the cost was paid eleven times per call.
#
# Measured 2026-09-06 (alpha, desktop-host, 5 runs each): `uname -s`
# 843-1318 ms, `cygpath` 325-772 ms, `dirname` 172-752 ms. That is ~10 s of
# pure `uname` per Bash tool call, and a large part of why a Bash call on this
# box appears to hang.
#
# The memo stores the verdict so a repeat source costs ZERO subprocesses.
# NOTHING IS REMOVED: a missing memo, a memo older than this file, a memo whose
# recorded shell no longer exists, or MIND_SKIP_PLATFORM_MEMO=1 all fall
# through to the original detection, unchanged, below. Delete
# core/scripts/.platform-memo.sh to force re-detection.
_MIND_PLAT_MEMO="$SCRIPT_DIR/.platform-memo.sh"
_MIND_PLAT_DONE=0
if [ -n "${MIND_SHELL:-}" ]; then
    _MIND_PLAT_DONE=1        # caller already exported it -- nothing to detect
elif [ "${MIND_SKIP_PLATFORM_MEMO:-}" != "1" ] \
     && [ -r "$_MIND_PLAT_MEMO" ] \
     && [ "$_MIND_PLAT_MEMO" -nt "${BASH_SOURCE[0]}" ]; then
    source "$_MIND_PLAT_MEMO" 2>/dev/null || true
    # Revalidate with a BUILTIN test. The memo carries the POSIX form for
    # exactly this purpose, so confirming the binary still exists costs no
    # cygpath spawn. A moved or removed Git install fails here and re-detects.
    if [ "${_MIND_PLAT_KIND:-}" = "other" ]; then
        _MIND_PLAT_DONE=1
    elif [ -n "${MIND_SHELL:-}" ] && [ -n "${_MIND_PLAT_POSIX:-}" ] \
         && [ -x "$_MIND_PLAT_POSIX" ]; then
        _MIND_PLAT_DONE=1
    else
        unset MIND_SHELL     # stale memo -- fall through to full detection
    fi
fi

if [ "$_MIND_PLAT_DONE" = "0" ]; then
_MIND_PLAT_KIND=other
case "$(uname -s 2>/dev/null)" in
    MINGW*|MSYS*|CYGWIN*)
        _MIND_PLAT_KIND=windows
        if [ -z "${MIND_SHELL:-}" ] && command -v cygpath &>/dev/null; then
            _bash_abs="$(cygpath -m "$(command -v bash)" 2>/dev/null)"
            # rb-1472: prefer the login-launcher bin/bash.exe over the raw
            # usr/bin/bash.exe. `command -v bash` yields /usr/bin/bash inside
            # Git Bash, but the raw usr/bin binary does NOT self-configure its
            # PATH when a Windows-process parent (a daemon, or pytest from a
            # clean PATH) re-spawns it, so coreutils (dirname/sed/tr) go missing
            # and wrappers computing SCRIPT_DIR via $(cd "$(dirname …)" && pwd)
            # mis-resolve -> nested `bash $SCRIPT_DIR/sub.sh` rc=127. Substitute
            # usr/bin -> bin when the sibling launcher exists (this MIND_SHELL
            # is the SSOT every Python resolver honors first).
            _bash_bin="${_bash_abs/usr\/bin/bin}"
            if [ "$_bash_bin" != "$_bash_abs" ] && [ -x "$(cygpath -u "$_bash_bin" 2>/dev/null)" ]; then
                _bash_abs="$_bash_bin"
            fi
            # Same test as before; the POSIX form is now KEPT (not discarded
            # inside the test) so the memo can revalidate it later with a
            # builtin -x instead of re-spawning cygpath.
            if [ -n "$_bash_abs" ]; then
                _MIND_PLAT_POSIX="$(cygpath -u "$_bash_abs" 2>/dev/null)"
                if [ -n "$_MIND_PLAT_POSIX" ] && [ -x "$_MIND_PLAT_POSIX" ]; then
                    export MIND_SHELL="$_bash_abs"
                fi
            fi
            unset _bash_abs _bash_bin
        fi
        # If auto-detect failed AND stderr is a TTY, surface to the user
        # once per interactive shell. Subprocess invocations (stderr
        # captured, not a TTY) stay silent to avoid the thousand-plus
        # stderr spam per aspirations-loop iteration.
        if [ -z "${MIND_SHELL:-}" ] && [ -t 2 ]; then
            echo "WARN: MIND_SHELL unset on Windows and auto-detect failed — Python subprocess helpers may fail silently. See world/conventions/windows-shell-config.md" >&2
        fi
        ;;
esac

    # Memoize ONLY a conclusive verdict: a resolved shell, or a platform where
    # there is genuinely nothing to resolve. A FAILED Windows detection is
    # deliberately NOT memoized -- it must retry on the next source, and the
    # TTY warning above must keep firing rather than being cached into silence.
    if [ "${MIND_SKIP_PLATFORM_MEMO:-}" != "1" ] \
       && { [ "$_MIND_PLAT_KIND" = "other" ] || [ -n "${MIND_SHELL:-}" ]; }; then
        {
            printf '_MIND_PLAT_KIND=%q\n' "$_MIND_PLAT_KIND"
            [ -n "${MIND_SHELL:-}" ] && \
                printf 'export MIND_SHELL=%q\n' "$MIND_SHELL"
            [ -n "${_MIND_PLAT_POSIX:-}" ] && \
                printf '_MIND_PLAT_POSIX=%q\n' "$_MIND_PLAT_POSIX"
            :
        } > "$_MIND_PLAT_MEMO" 2>/dev/null || true
    fi
fi
unset _MIND_PLAT_MEMO _MIND_PLAT_DONE _MIND_PLAT_KIND _MIND_PLAT_POSIX
