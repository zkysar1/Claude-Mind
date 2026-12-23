#!/usr/bin/env bash
# _experience_wm_ref.sh — the --set-wm-ref finish shared by experience-add.sh and
# experience-archive-goal.sh. Sourced, never run. Needs CORE_ROOT and _runtime.sh's
# rt_python_launcher in the caller.
#
# WHY (LLM-reduction item 372). Phase 4.25 had the model add the record, read the
# whole record the wrapper printed (median 2.1 KB), then make a second call copying
# an id into working memory active_context.experience_refs. The id it copied was the
# one it had COMPOSED, and /v1/experience/archive-goal uniquifies the id on a
# collision (experience_write.py _uniquify_id: -YYYYMMDD, then -YYYYMMDD-N), so on a
# same-day re-run the slot named a record that does not exist. Here the slot gets the
# id the store returned, through the WM wrappers, and is read back.
#
# CONTRACT
#   exp_wm_ref_finish <script-name> <daemon-response-json>
# Called only after the store answered 2xx. Never returns:
#   exit 0  stdout `stored <id>; active_context.experience_refs=["<id>"]`
#   exit 4  the record IS stored but the slot was not set (or not read back equal).
#           stdout `stored <id>; active_context.experience_refs NOT set`, and stderr
#           names the hand command. The caller must set the slot by hand and must
#           NOT add the record again: a second add 409s or stores a duplicate trace.
# The value is the one-item LIST the dotted slot names; a dict piped to the leaf
# nests inside it (wm.py cmd_set stores stdin verbatim at the slot, ).

exp_wm_ref_finish() {
    local who="$1" resp="$2" id val back
    # shellcheck disable=SC2086
    id="$(printf '%s' "$resp" | $(rt_python_launcher) -c '
import json, sys
try:
    resp = json.load(sys.stdin)
except Exception:
    sys.exit(0)
rec = (resp.get("record") or resp) if isinstance(resp, dict) else {}
rid = rec.get("id") if isinstance(rec, dict) else None
if isinstance(rid, str):
    print(rid)
' 2>/dev/null)" || id=""
    if [ -z "$id" ]; then
        echo "[$who] rc=4: the store answered 2xx but its reply carried no record id, so active_context.experience_refs was NOT set. The record below IS stored: do NOT add it again; set the slot by hand from its id." >&2
        printf '%s\n' "$resp"
        exit 4
    fi
    # shellcheck disable=SC2086
    val="$($(rt_python_launcher) -c 'import json, sys; print(json.dumps([sys.argv[1]]))' "$id")"
    if printf '%s' "$val" | bash "$CORE_ROOT/scripts/wm-set.sh" active_context.experience_refs >/dev/null \
       && back="$(bash "$CORE_ROOT/scripts/wm-read.sh" active_context.experience_refs --json)" \
       && printf '%s' "$back" | $(rt_python_launcher) -c '
import json, sys
try:
    sys.exit(0 if json.load(sys.stdin) == [sys.argv[1]] else 1)
except Exception:
    sys.exit(1)
' "$id"; then
        echo "stored $id; active_context.experience_refs=$val"
        exit 0
    fi
    echo "stored $id; active_context.experience_refs NOT set"
    echo "[$who] rc=4: record $id IS stored, but active_context.experience_refs was not set or did not read back as $val. Do NOT add the record again (a second add 409s or duplicates it). Set the slot by hand: echo '$val' | bash core/scripts/wm-set.sh active_context.experience_refs" >&2
    exit 4
}
