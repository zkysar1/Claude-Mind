#!/usr/bin/env bash
# escalation-target.sh — bash front-end for _escalation_target.resolve() +
# source_flag(). .
#
# WHY THIS EXISTS
# ---------------
# Python canaries route their escalation aspiration through
# `_escalation_target.resolve()` so a framework file promoted downstream files
# into an aspiration that EXISTS there. The shell canaries had no equivalent, so
# they kept a literal `` — the UPSTREAM deployment's recurring-infra
# queue, present in no other deployment. Downstream, every such add-goal fails
# `aspiration_not_found`, and because these callers log the failure as data
# rather than raising, nothing escalates the escalation failure. Same defect
# class the python module was written to kill, just on the other side of the
# shell boundary.
#
# USAGE
#   bash escalation-target.sh            # "<asp-id> <source>"  (default, one line)
#   bash escalation-target.sh --asp      # "<asp-id>"
#   bash escalation-target.sh --source   # "world" | "agent"
#   bash escalation-target.sh --json     # {"aspiration","resolved_via","source_flag"}
#   bash escalation-target.sh --world-dir <path> [--asp|--source|--json]
#                                        # resolve against ANOTHER world (TARGET MODE below)
#
# CALLER PATTERN (both values, no process substitution):
#   _et="$(bash "$SCRIPT_DIR/escalation-target.sh")"
#   ASPIRATION="${_et%% *}"; SOURCE="${_et##* }"
#
# FAIL-OPEN: any resolution error prints the upstream default (" world")
# and exits 0. That is deliberate — it reproduces the PRE-FIX behaviour exactly,
# so a broken resolver can never be worse than the literal it replaced. stderr
# is NOT suppressed: a real error stays visible rather than becoming a silent
# zero (verify-before-assuming rule 4).
#
# TARGET MODE (--world-dir,  site 5) is the OPPOSITE posture. It serves a
# caller that files into a PEER world (cross-world-inject-goal.sh), where the id
# must come from THAT world's own data: its deployment-routing convention, its live
# candidates, its titles. No core root is passed, so this deployment's operator
# override never reaches the peer, and this deployment's queue is never consulted.
# The upstream default is a LOCAL id; written into a remote world it is the bug this
# mode removes. So a miss is an exit code, never a default:
#   rc 0  resolved (printed per mode)
#   rc 2  usage, or <path> is not a directory
#   rc 4  looked and found nothing: the peer's data names no live aspiration
#   rc 5  could not look: the resolver failed to run
# The two failures print different stderr text on purpose (guard-2586).
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

MODE="pair"
WORLD_ARG=""
_USAGE="usage: escalation-target.sh [--world-dir <path>] [--asp|--source|--json]"
while [ $# -gt 0 ]; do
    case "$1" in
        --asp)    MODE="asp" ;;
        --source) MODE="source" ;;
        --json)   MODE="json" ;;
        --world-dir)
            if [ $# -lt 2 ] || [ -z "$2" ]; then echo "$_USAGE" >&2; exit 2; fi
            WORLD_ARG="$2"; shift ;;
        "")       ;;
        *) echo "$_USAGE" >&2; exit 2 ;;
    esac
    shift
done

# _paths.sh puts the python3 shim on PATH (python-invocation.md). Inside a .sh
# that has sourced it, plain `python3` is the sanctioned form.
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true

# Hand python native paths (): a caller that sourced _platform.sh exports
# MSYS_NO_PATHCONV=1, so a /c/... value reaches python through the ENVIRONMENT unconverted. ET_DIR then
# fails the import and the wrapper answers its fallback target, not the resolved one. After the
# source above, which can reset SCRIPT_DIR (rb-10320). No cygpath off Windows.
_ET_DIR="$SCRIPT_DIR"; _ET_WORLD="$WORLD_ARG"
if command -v cygpath >/dev/null 2>&1; then
    _ET_DIR="$(cygpath -m "$SCRIPT_DIR")"
    # Only a POSIX-absolute --world-dir (/c/..., /tmp/...) needs it: a native C:\... value is read as typed,
    # and the error text below keeps the spelling the caller gave.
    case "$WORLD_ARG" in /*) _ET_WORLD="$(cygpath -m "$WORLD_ARG")" ;; esac
fi

# TARGET MODE: an early, fail-closed branch, so the fail-open path below is unchanged.
if [ -n "$WORLD_ARG" ]; then
    if [ ! -d "$WORLD_ARG" ]; then
        echo "escalation-target: --world-dir is not a directory: $WORLD_ARG" >&2
        exit 2
    fi
    # guard-165: values reach python through the ENVIRONMENT, never the program text.
    _out="$(ET_MODE="$MODE" ET_DIR="$_ET_DIR" ET_WORLD="$_ET_WORLD" python3 -c '
import json, os, sys
sys.path.insert(0, os.environ["ET_DIR"])
from _escalation_target import resolve, source_flag

world = os.environ["ET_WORLD"]
asp, via = resolve(None, world, None)
if via.startswith("fallback:"):
    sys.stderr.write("escalation-target: no live aspiration in %s - its routing convention, candidates and titles name none\n" % world)
    sys.exit(4)
src = source_flag(asp, world, None)
mode = os.environ["ET_MODE"]
if mode == "asp":
    print(asp)
elif mode == "source":
    print(src)
elif mode == "json":
    print(json.dumps({"aspiration": asp, "resolved_via": via, "source_flag": src}))
else:
    print(asp, src)
')"
    _rc=$?
    if [ "$_rc" -eq 4 ]; then exit 4; fi
    if [ "$_rc" -ne 0 ] || [ -z "$_out" ]; then
        echo "escalation-target: could not run the resolver against $WORLD_ARG (rc=$_rc); the target is UNRESOLVED and no default is substituted" >&2
        exit 5
    fi
    printf '%s\n' "$_out"
    exit 0
fi

# guard-165: values reach python through the ENVIRONMENT; the source is
# single-quoted so the shell never interpolates into the program text.
_out="$(ET_MODE="$MODE" ET_DIR="$_ET_DIR" python3 -c '
import json, os, sys
sys.path.insert(0, os.environ["ET_DIR"])
from _escalation_target import resolve, source_flag
from _paths import AGENT_DIR, CORE_ROOT, WORLD_DIR

asp, via = resolve(CORE_ROOT, WORLD_DIR, AGENT_DIR)
src = source_flag(asp, WORLD_DIR, AGENT_DIR)
mode = os.environ["ET_MODE"]
if mode == "asp":
    print(asp)
elif mode == "source":
    print(src)
elif mode == "json":
    print(json.dumps({"aspiration": asp, "resolved_via": via, "source_flag": src}))
else:
    print(asp, src)
')" || _out=""

if [ -z "$_out" ]; then
    case "$MODE" in
        asp)    _out="asp-115" ;;
        source) _out="world" ;;
        json)   _out='{"aspiration":"asp-115","resolved_via":"fallback:wrapper-failed","source_flag":"world"}' ;;
        *)      _out="asp-115 world" ;;
    esac
fi

# Pair mode MUST emit exactly two whitespace-separated fields. Callers split with
# ${_et%% *} / ${_et##* }, and on a ONE-token line those two expansions return the
# SAME token — so SOURCE silently becomes an aspiration id. aspirations-add-goal.sh
# does reject that (invalid_source), but every caller routes a filing failure to a
# non-fatal WARN, so the escalation would drop SILENTLY: precisely the bug this
# whole mechanism exists to fix, reintroduced one layer up. Both branches above
# already emit two fields; this guard makes that a checked postcondition rather
# than an invariant maintained by inspection. (fresh-eyes F-1, .)
if [ "$MODE" = "pair" ]; then
    # shellcheck disable=SC2086
    set -- $_out
    [ "$#" -eq 2 ] || _out="asp-115 world"
fi

printf '%s\n' "$_out"
