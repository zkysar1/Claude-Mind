#!/usr/bin/env bash
# provenance-check.sh — was this URL / file path / tree-node key actually
# retrieved in THIS session? ()
#
#   bash core/scripts/provenance-check.sh <url-or-path-or-node-key>
#   bash core/scripts/provenance-check.sh --session-id <sid> --quiet <query>
#   bash core/scripts/provenance-check.sh --session-id <sid> <q> [<q> ...]
#
# Exit 0 = retrieved this session (prints when and how, one line per hit).
# Exit 1 = no record of it this session.
# Several queries: one verdict line each, in order, naming its query (RETRIEVED,
# NOT RETRIEVED, or unknown (<reason>) when it could not be checked); exit 0 only
# when every one was retrieved. One query answers exactly as above.
#
# The point is to make a citation FALSIFIABLE. An agent can emit a plausible URL
# from parametric memory; this answers from what the tools actually fetched.
#
# READ THE NEGATIVE CORRECTLY (guard-4407, and verify-before-assuming.md rule 1):
# exit 1 means "no tool-fetch record in this session's manifest". It does NOT
# mean the URL is fabricated. The manifest is fed by PostToolUse hooks bound to
# the Read / WebFetch / WebSearch TOOLS, plus two scripts that record from the
# INSIDE and are therefore immune to that tool-binding (`tree-read.sh --node` and
# `retrieve.sh`, both on rc=0 only — ). A Bash hook also records a URL
# fetched with `curl` or `wget` () and a WHOLE git or gh read — `git show
# <rev>:<path>`, `gh pr|issue view|diff`, `gh api` on a contents, pull or issue
# endpoint (); the last kind is recorded as `rev:path` and answered here
# by its bare repo-relative path. A file read with `cat`, `sed` or `grep`, or any
# read through a pipe or redirect, is still invisible by construction — as is
# anything retrieved BEFORE the session's most recent manifest reset. Exit 1 is a
# prompt to go verify, never by itself evidence of invention.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"

sid_arg=()
quiet_arg=()
queries=()

while [ $# -gt 0 ]; do
    case "$1" in
        --session-id)
            [ $# -ge 2 ] || { echo "provenance-check: --session-id needs a value" >&2; exit 2; }
            sid_arg=(--session-id "$2"); shift 2 ;;
        --quiet|-q)
            quiet_arg=(--quiet); shift ;;
        -h|--help)
            sed -n '2,24p' "$0"; exit 0 ;;
        --)
            shift; queries+=("$@"); break ;;
        *)
            queries+=("$1"); shift ;;
    esac
done

# Every positional is a query: this loop used to keep only the last one (item 505).
empty=0
for q in "${queries[@]}"; do [ -n "$q" ] || empty=1; done
if [ "${#queries[@]}" -eq 0 ] || [ "$empty" -eq 1 ]; then
    echo "usage: provenance-check.sh [--session-id <sid>] [--quiet] <url-or-path-or-node-key> [<q> ...]" >&2
    exit 2
fi

# Exit code is the answer, so it must pass through untouched — no trailing pipe
# or echo may replace it (guard-1150).
exec python3 "$CORE_ROOT/scripts/context-reads.py" provenance-check \
    "${sid_arg[@]}" "${quiet_arg[@]}" "${queries[@]}"
