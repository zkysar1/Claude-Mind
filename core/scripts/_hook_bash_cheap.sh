#!/usr/bin/env bash
# _hook_bash_cheap.sh -- let a PreToolUse[Bash] gate leave before `source _paths.sh` when its payload cannot fire it ().
#
#   if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'needle-ere' ...; then exit 0; fi
#
# WHAT IT CLAIMS. hook_bash_cannot_fire returns 0 only when the raw stdin text matches NONE of the patterns given and carries no
# `\u` escape. The caller passes a SUPERSET of what its gate needs to see: every pattern is a necessary condition of the gate's
# predicate. Returning 0 therefore means "the gate would approve with no output", the same answer the python body gives, reached
# without starting bash's path library or an interpreter (the hooks paid 29-57 ms each, 5-7 launches, plan section 40 part 7).
#
# WHY THE RAW TEXT AND NOT THE DECODED COMMAND. bash cannot decode JSON cheaply (_hook_payload.sh, ). It does not need to.
# JSON.stringify and pydantic escape only `"`, `\`, control characters and lone surrogates, so every printable ASCII character of the
# command sits in the payload unchanged and letters that touch in the command touch in the payload. A needle made of such
# characters is found in the payload whenever it is in the command. The one door that would break that is a `\uXXXX` escape of a
# printable character (a serialiser neither host uses); any payload containing a backslash-u is therefore NOT served, and the gate's
# own code decides. So is an empty payload.
#
# SAFETY. A superset can only over-run (a harmless `tar -xf` still pays for the python body); it can never skip a deny. Whenever the
# call does not return 0, fd 0 is re-opened on the exact bytes taken, so the gate's own code reads what it always read (the contract
# _hook_payload.sh uses). The bytes live in a local that is never exported (a payload in the environment makes the next exec fail E2BIG
# past ~128 KB, guard-1187). Patterns are bash ERE, matched in the C locale. This file sources nothing and calls no program but cat:
# it must stay that way, a gate sources it BEFORE _paths.sh.

hook_bash_cannot_fire() {
    local LC_ALL=C payload="" needle="" rc=1
    payload=$(cat 2>/dev/null; printf x) || :
    payload=${payload%x}
    if [[ -n $payload && $payload != *'\u'* ]]; then
        rc=0
        for needle in "$@"; do
            if [[ $payload =~ $needle ]]; then rc=1; break; fi
        done
    fi
    if (( rc != 0 )); then
        exec 0< <(printf '%s' "$payload")
    fi
    return "$rc"
}
