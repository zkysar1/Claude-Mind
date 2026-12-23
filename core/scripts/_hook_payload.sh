#!/usr/bin/env bash
# _hook_payload.sh -- read the fields a tool hook needs from its stdin JSON without starting an interpreter ( u10).
#
# A hook that began `python3 -c "json.load(sys.stdin)..."` paid the interpreter launch (15.8 ms median, plan section 15 item 1) to learn
# two strings. This file answers the common case in bash and hands every other case to the hook's own, unchanged python line:
#
#   _hp_ok=0
#   if source "${BASH_SOURCE[0]%/*}/_hook_payload.sh" 2>/dev/null && hook_payload_try sid_fp; then _hp_ok=1; fi
#   if [ "$_hp_ok" = 1 ]; then read_info=$HP_INFO; else <the hook's original python3 -c line, reading stdin as it always did>; fi
#
# hook_payload_try SHAPE reads stdin ONCE and returns 0 only when it can give the answer the hook's python line would have printed;
# HP_INFO then holds that exact string. SHAPE names which line it stands in for:
#   sid               print(d.get('session_id',''))                                          -> "<sid>"
#   sid_fp            print(f'{sid}|{fp}')  (sid = d['session_id'], fp = d['tool_input']['file_path'])   -> "<sid>|<fp>"
#   partial_sid_fp    print(f'{partial}|{sid}|{fp}'), partial = '1' when tool_input has offset, limit or pages that is not null
# HP_SID, HP_FP and HP_PARTIAL carry the parts. Any other return (1) means "run your own line": whenever the call is not served, fd 0 is
# re-opened on the exact bytes taken, so the hook's python parse needs no replay code (the contract _hook_eval.sh uses for the same
# reason). The bytes live in a shell variable that is never exported and is unset before return: a payload in the environment makes the
# next exec fail E2BIG past ~128 KB (guard-1187).
#
# WHAT IS SERVED IS EXACTLY `\\` (). The capture admits a doubled backslash and NOTHING else after a backslash: any other
# escape (`\n`, `\"`, `\u0041` ...) ends the capture, the anchored regex fails and python decodes the call. That is also what keeps
# the refusal set whole: quote, control character and non-ASCII byte are refused as raw bytes exactly as before, and escaped forms of
# them are refused at the capture. A served value therefore needs no decoder — dropping one of each pair's two backslashes IS the JSON
# decode of a string whose only escape is `\\`. The Windows wire shape `C:\\Users\\x` thus serves as `C:\Users\x`, the form the hooks
# compare against; the printable-ASCII and pipe checks run on that served value, unchanged.
# THE PREFIX TAKES THE SAME ONE ESCAPE (). A Windows host writes its transcript path and its working folder before
# "tool_input", each backslash doubled. While the strings of the prefix took no backslash at all, no real payload of such a box was
# served for the file shapes (2026-12-17: 67 of 67 Read calls). A prefix string is stepped over, never served, so it needs no decoding;
# any other escape in it still ends the match, and python decodes the call. The session id inside the prefix proof takes none, as before.
#
# WHAT IS CLAIMED, and nothing else. The payload is one JSON object that begins with "session_id" (both hosts write it first for the
# shapes this serves: Claude Code spreads the session fields ahead of the event; a host that writes it later is simply not served) and,
# for the file shapes, whose FIRST "tool_input" token is a top-level key and whose first key inside it is "file_path". That the token is
# top-level is PROVED, not assumed: everything before it must be "session_id" followed by "key": scalar-or-flat-object pairs, so no
# earlier string can contain the token and no earlier object can hold a key of that name (a bare search for the text could not tell; and
# one regex over the whole prefix would pick the LONGEST match, so the prefix is cut at the token first and each half is matched with
# both ends anchored). The sid and the path, once the doubled backslashes of `\\` are decoded (), must be printable ASCII
# with no pipe; so must the prefix. A path holding a backslash that is NOT doubled, a control character or a non-ASCII byte is not
# served and the python line decodes it. A key that is not first, a number or null where a string is expected, a missing key, an
# empty input, a BOM, a document that does not end in `}`, a prefix over 4096 bytes: all unserved.
# NOT CHECKED: the body after the path. The reader trusts the host to have written one well-formed document; it does not validate the
# rest, and it takes the first of two equal keys where python takes the last. Neither host can emit a duplicate key (both serialise a
# map), so those are not payloads either produces. A hand-built payload with a sound prefix and a broken body is read as its prefix
# says, where python would have raised. (test_hook_payload_fast_path.py pins the served and the unserved sets.)
#
# WHY NOT THE WHOLE DOCUMENT. bash cannot parse JSON without a per-character loop, which costs more than the interpreter it replaces on
# the payloads that matter (a Write carries the whole file). The prefix is a few hundred bytes whatever the body weighs.
# COST (bash 5, C locale, N=60 interleaved, load 9): over a bash that starts and exits (1.4 ms) the reader adds 1.9 ms for a 1 KB
# payload, 2.3 ms for 31 KB, 6.9 ms for 311 KB and 17.9 ms for 1 MB; the python line adds 15.0, 15.2, 16.2 and 17.3 ms over the same floor.
# The pipe read is a fork of cat (bash's own read takes a pipe a byte at a time, 430 ms for 300 KB, _hook_eval.sh) and grows by about 10 ms
# per MB, so the two meet near 1 MB. The largest payload among 105,703 tool calls in this box's transcripts is about 89 KB (a Read result
# at PostToolUse; envelope + tool_input + result, estimated), p99 over all tools 20 KB: nothing seen is near the crossover.
# This file sources nothing and calls no external program but cat. It must stay that way: a hook sources it BEFORE _paths.sh.

_HP_WSC=$' \t\r\n'                      # the four JSON whitespace characters, REAL ones: $'..' is not expanded inside "..", so build them here
_HP_WS="[$_HP_WSC]*"
_HP_SCALAR='("(\\\\|[^"\\])*"|-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?|true|false|null)'
_HP_KEY='"[A-Za-z_][A-Za-z0-9_]*"'
_HP_KV="$_HP_KEY$_HP_WS:$_HP_WS$_HP_SCALAR"
_HP_OBJ='\{'"$_HP_WS"'('"$_HP_KV"'('"$_HP_WS,$_HP_WS$_HP_KV"')*)?'"$_HP_WS"'\}'
_HP_PAIR="$_HP_WS,$_HP_WS$_HP_KEY$_HP_WS:$_HP_WS($_HP_SCALAR|$_HP_OBJ)"
_HP_PAIR_S="$_HP_WS,$_HP_WS$_HP_KEY$_HP_WS:$_HP_WS$_HP_SCALAR"
# : the sid and path captures admit `\\` (a doubled backslash, the only escape a Windows path carries) beside ordinary
# characters; any other backslash sequence ends the capture and the anchored regex then fails, so the call is refused.
_HP_RE_SID="^$_HP_WS"'\{'"$_HP_WS"'"session_id"'"$_HP_WS:$_HP_WS"'"((\\\\|[^"\\])*)"'
_HP_RE_PRE="^$_HP_WS"'\{'"$_HP_WS"'"session_id"'"$_HP_WS:$_HP_WS"'"[^"\\]*"('"$_HP_PAIR"')*'"$_HP_WS,$_HP_WS"'$'
_HP_RE_POST="^$_HP_WS:$_HP_WS"'\{'"$_HP_WS"'"file_path"'"$_HP_WS:$_HP_WS"'"((\\\\|[^"\\])*)"'
_HP_RE_TAIL="^($_HP_PAIR_S)*$_HP_WS"'\}'
_HP_RE_PART='"(offset|limit|pages)"'"$_HP_WS:$_HP_WS"'[^n'"$_HP_WSC"']'

# The public entry point: the attempt, then stdin put back unless the call was served.
hook_payload_try() {
    local rc=0
    _hook_payload_attempt "$@" || rc=$?
    if (( rc != 0 )) && [[ -n ${HP_STDIN+x} ]]; then
        exec 0< <(printf '%s' "$HP_STDIN")
    fi
    unset HP_STDIN
    return "$rc"
}

_hook_payload_attempt() {
    local shape="${1:-}" LC_ALL=C
    local payload="" head="" pre="" post="" rest="" sid="" fp="" partial=0
    unset HP_SID HP_FP HP_PARTIAL HP_INFO HP_STDIN
    case $shape in sid|sid_fp|partial_sid_fp) ;; *) return 1 ;; esac

    # --- the payload: read once, byte-exact (the sentinel keeps the trailing newlines the substitution would strip) ---
    payload=$(cat 2>/dev/null; printf x) || :
    payload=${payload%x}
    HP_STDIN=$payload                  # whatever was taken is what hook_payload_try puts back
    [[ -n $payload ]] || return 1

    # --- the document must close: `}` last, or `}` and one newline ---
    [[ ${payload: -1} == "}" || ${payload: -2} == $'}\n' ]] || return 1

    # --- who is calling: "session_id" is the first key ---
    head=${payload:0:4096}
    [[ $head =~ $_HP_RE_SID ]] || return 1
    sid=${BASH_REMATCH[1]}
    sid=${sid//\\\\/\\}                   # : the wire carries each backslash doubled; serve the JSON-decoded string
    [[ $sid != *[![:print:]]* && $sid != *'|'* ]] || return 1   # a pipe would make the hooks' `sid|fp` split ambiguous
    if [[ $shape == sid ]]; then
        HP_SID=$sid HP_INFO=$sid
        unset HP_STDIN
        return 0
    fi

    # --- the path: the first "tool_input" token is a top-level key (the text before it is a run of flat pairs), and its first key is "file_path" ---
    pre=${head%%'"tool_input"'*}
    [[ $pre != "$head" ]] || return 1
    [[ $pre =~ $_HP_RE_PRE && $pre != *[![:print:]]* ]] || return 1
    post=${head:${#pre}+12}                       # past the 12 characters of "tool_input"
    [[ $post =~ $_HP_RE_POST ]] || return 1
    fp=${BASH_REMATCH[1]}
    fp=${fp//\\\\/\\}                    # : as for the sid — `C:\\Users\\x` on the wire serves as `C:\Users\x`
    [[ $fp != *[![:print:]]* ]] || return 1

    # --- a ranged read: offset, limit or pages that is not null, in the flat remainder of tool_input ---
    if [[ $shape == partial_sid_fp ]]; then
        rest=${post:${#BASH_REMATCH[0]}}
        [[ $rest =~ $_HP_RE_TAIL ]] || return 1
        [[ ${BASH_REMATCH[0]} =~ $_HP_RE_PART ]] && partial=1
        HP_PARTIAL=$partial HP_INFO="$partial|$sid|$fp"
    else
        HP_INFO="$sid|$fp"
    fi
    HP_SID=$sid HP_FP=$fp
    unset HP_STDIN
    return 0
}
