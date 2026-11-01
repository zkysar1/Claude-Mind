#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here.
# deploy-detect-hook.sh — PostToolUse[Bash] hook: register a deploy-verification
# obligation when an agent pushes to a CI repo (part of the pending-deploys hard
# gate,  / SG-a).
#
# On EVERY Bash tool call this hook runs. The HOT PATH is a single raw-string
# pre-filter: if the stdin payload does not even contain "push", exit 0 before
# any python3 or git work (the vast majority of calls). Only on a candidate does
# it parse the command, do a PRECISE `git push` match, capture {repo, sha,
# goal_id, dir, ts}, and append via pending-deploys.py. The closure gate
# (iteration-close.sh, SG-b) then refuses clean-success goal closure while the
# obligation is unresolved; deploy-verify.sh resolves it.
#
# WHY command-detection, not success-detection: tool_response is NOT reliably in
# the PostToolUse payload, so a `git push` COMMAND is detected and deploy-verify.sh
# is the resolution-time truth. Detection BIASES TOWARD PRECISION — a missed
# exotic push form is safe (the goal closes ungated; the agent can run
# deploy-verify manually), but a FALSE POSITIVE is not: an obligation for a sha
# that was never pushed produces no CI runs, so deploy-verify returns
# "unverified" forever and the goal can never close. So: match `git push` and
# `git -C <dir> push` only (NOT `git stash push`); exclude --dry-run/-n/--help.
#
# PR-MERGE LANDINGS (). A protected default branch cannot be pushed to,
# so the mandatory landing is branch -> PR -> `gh pr merge`, which contains no
# `git push`: the push path above registers nothing for the PR branch (correctly)
# and this hook used to exit before it ever saw the merge. The precision bias is
# kept by moving the decision OFF the command text. `gh pr merge` only NOMINATES a
# PR; `pending-deploys.py register-merge` registers its merge commit only when
# GitHub reports the PR MERGED (into any base), so an unmerged, queued
# (--auto) or failed merge registers nothing. The hot path stays one raw-string
# test with a second token ("pr merge"). A merge made inside a wrapper script, in
# the web UI, or by auto-merge after the command returned is not in the command
# text and is NOT covered: that is the limit of any command-text hook.
#
# Mirrors bash-edit-record.sh: set -u only (NO set -e / pipefail), every probe
# guarded, agent resolved from the payload session_id (PostToolUse[Bash] gets no
# MIND_AGENT in env). Fail-open EVERYWHERE (guard-141): a hook failure must
# NEVER block the LLM's command.

set -u

input=$(cat 2>/dev/null) || exit 0

# ── HOT PATH: cheap raw pre-filter. Neither "push" nor "pr merge" in the payload ->
#    exit before any python3/git. This is what keeps the hook off the per-Bash-call
#    critical path.
case "$input" in
    *push*|*"pr merge"*) : ;;
    *) exit 0 ;;
esac

SCRIPT_DIR="$(cd "$(dirname "$0")" 2>/dev/null && pwd)" || exit 0
# _paths.sh puts core/scripts/.python-shim on PATH (python3 -> py -3, not the
# Windows Store stub) AND exports PROJECT_ROOT, AGENTS_PARENT_DIR, agent_dir().
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_paths.sh" 2>/dev/null || exit 0

command=$(printf '%s' "$input" | python3 -c "import sys,json; print(json.load(sys.stdin).get('tool_input',{}).get('command',''))" 2>/dev/null || echo "")
[ -n "$command" ] || exit 0

# ── PRECISE detection. A push: `git push` or `git -C <dir> push`, as the git
#    subcommand (excludes `git stash push`, `array.push`, `echo push`, etc.). A
#    landing: `gh pr merge` as a command word (not `gh pr merge-base`).
is_push=0
is_merge=0
printf '%s' "$command" | grep -qE '(^|[;&|[:space:]])git[[:space:]]+(-C[[:space:]]+[^[:space:]]+[[:space:]]+)?push([[:space:]]|;|&|\||$)' 2>/dev/null && is_push=1
printf '%s' "$command" | grep -qE '(^|[;&|(`[:space:]])gh[[:space:]]+pr[[:space:]]+merge([[:space:]]|;|&|\||\)|`|$)' 2>/dev/null && is_merge=1
# Exclude non-deploying push forms.
if [ "$is_push" = 1 ]; then
    case "$command" in
        *--dry-run*|*" -n "*|*" -n"|*--help*) is_push=0 ;;
    esac
fi
[ "$is_push" = 1 ] || [ "$is_merge" = 1 ] || exit 0

# ── Resolve the agent from session_id (no MIND_AGENT in PostToolUse env). ──
session_id=$(printf '%s' "$input" | python3 -c "import sys,json; print(json.load(sys.stdin).get('session_id',''))" 2>/dev/null || echo "")
agent="${MIND_AGENT:-}"
if [ -z "$agent" ] && [ -n "$session_id" ]; then
    for _bf in "$PROJECT_ROOT/${AGENTS_PARENT_DIR}"/*/sessions/"$session_id"/binding.yaml; do
        [ -f "$_bf" ] || continue
        _bd="${_bf%/sessions/*}"; agent="${_bd##*/}"; break
    done
    if [ -z "$agent" ]; then
        _binding="$PROJECT_ROOT/.active-agent-$session_id"
        [ -f "$_binding" ] && { read -r agent < "$_binding" 2>/dev/null || true; agent="${agent//[[:space:]]/}"; }
    fi
fi
[ -n "$agent" ] || exit 0

# ── Determine the git dir the push ran in: `git -C <dir>` > `cd <dir> &&` >
#    payload cwd > PROJECT_ROOT. ──
gitdir=""
_gc=$(printf '%s' "$command" | sed -nE 's/.*git[[:space:]]+-C[[:space:]]+([^[:space:]]+).*/\1/p' | head -1)
[ -n "$_gc" ] && gitdir="$_gc"
if [ -z "$gitdir" ]; then
    _cd=$(printf '%s' "$command" | sed -nE 's/.*cd[[:space:]]+([^[:space:]&;|]+).*/\1/p' | head -1)
    [ -n "$_cd" ] && gitdir="$_cd"
fi
if [ -z "$gitdir" ]; then
    gitdir=$(printf '%s' "$input" | python3 -c "import sys,json; print(json.load(sys.stdin).get('cwd',''))" 2>/dev/null || echo "")
fi
[ -n "$gitdir" ] || gitdir="$PROJECT_ROOT"

# shellcheck source=core/scripts/_repo_slug.sh
. "$SCRIPT_DIR/_repo_slug.sh" 2>/dev/null || exit 0

# ── The in-flight goal_id: the goal THIS SESSION holds, read by
#    _executing_goal.py from the session's team-state claim row (the resolver the
#    tree provenance stamp uses). A session with no claim row — an observer, an
#    interactive session, a reducer after its close cleared in_flight, a Body that
#    released its goal — gets an EMPTY goal_id on purpose: a visible unknown. The
#    execution diary is NOT read: its last phase-4-execute row names whichever goal
#    ran last, closed or another Body's, and attributed this push to it ().
#    Known limit: a worker's row is cleared on release, at Body close and by the
#    reaper, not at goal completion, so a push between a worker's close and its next
#    claim would carry the goal it just finished (the worker loop makes none). Empty
#    is acceptable — the stop-hook gate (SG-c) still catches an untagged obligation;
#    only the per-goal verify gate (SG-b) needs the id. Prints the id (or nothing);
#    both landing kinds call it as $(_goal_in_flight). ──
_goal_in_flight() {
    local _asd
    _asd="$(agent_dir "$agent" 2>/dev/null)/session"
    WORLD="${WORLD_DIR:-}" AGENT="$agent" SID="$session_id" STATE_DIR="$_asd" SCRIPTS="$SCRIPT_DIR" python3 - <<'PYEOF' 2>/dev/null || echo ""
import os, sys
from pathlib import Path
sys.path.insert(0, os.environ["SCRIPTS"])
gid = None
try:
    from _executing_goal import read_reducer_sid, resolve_executing_goal_id
    world = os.environ["WORLD"]
    if world:
        gid = resolve_executing_goal_id(
            Path(world), os.environ["AGENT"], os.environ["SID"],
            read_reducer_sid(os.environ["STATE_DIR"]),
            core_path=Path(world) / "team-state.yaml")
except Exception:
    pass
print(gid or "")
PYEOF
}

# ── PR-merge landing (). The command text only nominates a PR;
#    register-merge asks GitHub whether it is MERGED and
#    records the merge commit. --repo is the working directory's owner/name, used
#    when the command names no repo of its own. Fail-open (pending-deploys.py never
#    raises): a failure here must never block the command. ──
if [ "$is_merge" = 1 ]; then
    python3 "$SCRIPT_DIR/pending-deploys.py" --agent "$agent" register-merge \
        --command="$command" --repo="$(gh_slug_for_dir "$gitdir")" \
        --goal-id="$(_goal_in_flight)" --dir="$gitdir" >/dev/null 2>&1 || true
fi
[ "$is_push" = 1 ] || exit 0

# ── Capture repo + sha AT PUSH TIME (sha MUST be captured now — HEAD moves by
#    resolution time). Guarded single git calls. ──
sha=$(git -C "$gitdir" rev-parse HEAD 2>/dev/null || echo "")
[ -n "$sha" ] || exit 0   # not a git repo / cannot read HEAD -> nothing trackable
# : derive ONLY a GitHub owner/name, via the shared helper. The old
# inline sed here stripped a git@host:/https://host/ prefix and returned whatever
# was left, so a rack origin registered "rack:/srv/bulk/<name>" — a value
# `gh api repos/<value>` can never resolve, so the obligation could never clear
# (measured: 90 live, 0 cleared, not_clean on every framework-push close).
# EMPTY means this clone has no GitHub remote, i.e. nothing gh could verify, so
# register NOTHING rather than something unresolvable.
repo=$(gh_slug_for_dir "$gitdir")
[ -n "$repo" ] || exit 0  # no GitHub remote -> nothing deploy-verify could resolve

goal_id=$(_goal_in_flight)

# ── Append the obligation (fail-open; pending-deploys.py never raises). ──
python3 "$SCRIPT_DIR/pending-deploys.py" --agent "$agent" add \
    --repo "$repo" --sha "$sha" --goal-id "$goal_id" --dir "$gitdir" >/dev/null 2>&1 || true

exit 0
