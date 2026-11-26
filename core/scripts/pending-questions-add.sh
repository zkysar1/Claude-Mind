#!/usr/bin/env bash
# pending-questions-add.sh — file an owner question as a user-participant GOAL.
#
# History: this script used to append to the bound agent's private
# session/pending-questions.yaml. That store was per-box and per-agent, so a
# question filed on box A was invisible on box B, and every question lived on a
# second track beside the goal queue. The owner's ruling (2026-10-23): "all
# pending questions should be goals ... there should only be one way of doing
# things, and that should be through the goal route." (.) The CLI is
# unchanged; the storage target is now the world goal store, which every box
# and every agent shares. NOTHING is written to pending-questions.yaml here.
#
# CLI:
#   bash pending-questions-add.sh \
#       --id <question-id> \
#       --question <text> \
#       --default-action <text> \
#       [--priority HIGH|MEDIUM|LOW]   (default MEDIUM) \
#       [--type <category-tag>]        (goal category; default coordination) \
#       [--context <text>] \
#       [--aspiration asp-NNN] \
#       [--allow-dead-link <reason>]   (file despite a dead link; reason is recorded)
#
# What is filed (one goal, world queue):
#   participants    [agent, user]        — the owner is a participant
#   user_leg_scope  architecture-decision — a decision only the owner can make
#   origin_signal   pending_question:<id> — the legacy question id; a registered
#                   origin prefix (gates/origin_signal.py), and the identity key:
#                   the duplicate gate and the per-box migration both match it
#   defer_reason    human_blocked: ...    — waiting on the owner, so the loop's
#                   selector does not pick the question up as agent work
#
# Aspiration (where the goal is filed), first match wins:
#   1. --aspiration asp-NNN
#   2. the aspiration of the goal in flight (MIND_GOAL_ID, g-NNN-xx -> asp-NNN)
#   3. the aspiration of the first goal id named in --context
#   4. none -> exit 2 (pass --aspiration)
#
# Behavior:
#   - Resolves the bound agent via MIND_AGENT (injected by the PreToolUse[Bash]
#     hook). Refuses to run with no binding.
#   - Refuses a duplicate: any goal, in any status, already carrying
#     origin_signal pending_question:<id>. (The read is fail-open: if it cannot
#     run, the add-goal duplicate gate still guards pending goals.)
#   - Refuses a decision already acted on: a default action that begins
#     "Already executed" or "Executed", or a question saying "override if you
#     disagree". That is a log for the decisions board, not a step only the
#     owner can take (.claude/rules/self.md; owner, 2026-11-17: "a user should
#     not be in the loop unless absolutely necessary"). The legacy-YAML
#     migration sets PENDING_QUESTIONS_ADD_MIGRATION=1 and is exempt.
#   - Refuses a question whose text names a link that answers 404 or 410, or
#     whose host does not resolve (pending_question_link_probe.py; exit 5,
#     naming the link and status). 200, any redirect (a sign-in page) and any
#     other answer pass; a timeout only warns. --allow-dead-link <reason> files
#     anyway and records the reason and the links in the goal description. The
#     owner opened a dead link from a question once ().
#   - Prints  pending-questions-add: filed <goal-id> (<asp-id>) for <id>
#
# Exit codes:
#   0  — goal filed
#   2  — input error / no agent binding / no aspiration / duplicate id
#   3  — the goal could not be filed (daemon or gate refusal; reason on stderr)
#   4  — refused: a decision already acted on (post it to the decisions board)
#   5  — refused: a link in the question or context is dead
#
# Used by:
#   - .claude/skills/aspirations-evolve/SKILL.md (l1-taxonomy proposals)
#   - core/config/conventions/l1-taxonomy-changes.md (canonical add API)

set -euo pipefail

ID=""
QUESTION=""
DEFAULT_ACTION=""
PRIORITY=""
TYPE=""
CONTEXT=""
ASPIRATION=""
ALLOW_DEAD_LINK=""

_require_value() {
    [[ $# -ge 2 ]] || { echo "pending-questions-add: $1 requires a value" >&2; exit 2; }
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --id)              _require_value "$@"; ID="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --question)        _require_value "$@"; QUESTION="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --default-action)  _require_value "$@"; DEFAULT_ACTION="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --priority)        _require_value "$@"; PRIORITY="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --type)            _require_value "$@"; TYPE="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --context)         _require_value "$@"; CONTEXT="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --aspiration)      _require_value "$@"; ASPIRATION="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --allow-dead-link) _require_value "$@"; ALLOW_DEAD_LINK="$2"; shift $(( $# >= 2 ? 2 : 1 )) ;;
        --help|-h)         sed -n '2,60p' "$0"; exit 0 ;;
        *)                 echo "pending-questions-add: unknown arg: $1" >&2; exit 2 ;;
    esac
done

if [[ -z "$ID" || -z "$QUESTION" || -z "$DEFAULT_ACTION" ]]; then
    echo "pending-questions-add: --id, --question, --default-action are required" >&2
    exit 2
fi

if [[ ! "$ID" =~ ^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$ ]]; then
    echo "pending-questions-add: --id must be 1-200 chars of [A-Za-z0-9._:-] starting alphanumeric (it becomes origin_signal pending_question:<id>)" >&2
    exit 2
fi

# --- A decision already acted on is not an owner question --------------------
# The two phrasings the old Decision Authority rule prescribed (see Behavior).
if [[ -z "${PENDING_QUESTIONS_ADD_MIGRATION:-}" ]]; then
    _da="$(tr '[:upper:]' '[:lower:]' <<<"$DEFAULT_ACTION")"
    _da="${_da#"${_da%%[![:space:]]*}"}"
    _q="$(tr '[:upper:]' '[:lower:]' <<<"$QUESTION")"
    if [[ "$_da" == "already executed"* || "$_da" == "executed"* || "$_q" == *"override if you disagree"* ]]; then
        echo "pending-questions-add: refused — this is a decision already acted on, not a step only the owner can take. Post it to the decisions board instead: echo \"<the decision and why>\" | bash core/scripts/board-post.sh --channel decisions --type decision --tags <goal-id> (.claude/rules/self.md)" >&2
        exit 4
    fi
fi

PRIORITY="$(printf '%s' "${PRIORITY:-MEDIUM}" | tr '[:lower:]' '[:upper:]')"
case "$PRIORITY" in
    HIGH|MEDIUM|LOW) ;;
    *) echo "pending-questions-add: --priority must be HIGH, MEDIUM or LOW (got: $PRIORITY)" >&2; exit 2 ;;
esac

if [[ -z "${MIND_AGENT:-}" ]]; then
    echo "pending-questions-add: MIND_AGENT not set — no agent binding" >&2
    exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "$SCRIPT_DIR/_paths.sh" ]]; then
    # shellcheck disable=SC1091
    source "$SCRIPT_DIR/_paths.sh"
fi
PY="${PY_CMD:-python3}"

# --- Resolve the aspiration (g-NNN-xx -> asp-NNN) ---------------------------
_asp_of_goal() {
    if [[ "$1" =~ ^g-([0-9]+)-[0-9]+ ]]; then
        printf 'asp-%s' "${BASH_REMATCH[1]}"
    fi
}

if [[ -n "$ASPIRATION" ]]; then
    if [[ ! "$ASPIRATION" =~ ^asp-[0-9]+$ ]]; then
        echo "pending-questions-add: --aspiration must look like asp-NNN (got: $ASPIRATION)" >&2
        exit 2
    fi
else
    ASPIRATION="$(_asp_of_goal "${MIND_GOAL_ID:-}")"
fi
if [[ -z "$ASPIRATION" ]]; then
    _ctx_goal="$(printf '%s' "$CONTEXT" | grep -oE 'g-[0-9]+-[0-9]+' | head -n 1 || true)"
    ASPIRATION="$(_asp_of_goal "$_ctx_goal")"
fi
if [[ -z "$ASPIRATION" ]]; then
    echo "pending-questions-add: no aspiration to file under — no goal in flight (MIND_GOAL_ID) and none named in --context. Pass --aspiration asp-NNN." >&2
    exit 2
fi

# --- A dead link costs the owner a turn ---------------------------------------
DEAD_LINKS=""
if [[ -z "${PENDING_QUESTIONS_ADD_MIGRATION:-}" ]]; then
    _lrc=0
    DEAD_LINKS="$(printf '%s\n%s\n%s' "$QUESTION" "$DEFAULT_ACTION" "$CONTEXT" | "$PY" "$SCRIPT_DIR/pending_question_link_probe.py")" || _lrc=$?
    if [[ $_lrc -ne 1 ]]; then
        # rc 0 = no dead link; any other rc = the probe itself could not run (fail-open, said out loud)
        [[ $_lrc -eq 0 ]] || echo "pending-questions-add: link probe could not run (rc $_lrc); filing without a link check" >&2
        _lrc=0
    fi
    if [[ $_lrc -ne 0 && -z "$ALLOW_DEAD_LINK" ]]; then
        echo "pending-questions-add: refused — a link in this question is dead (the owner would open it and lose a turn): $(printf '%s' "$DEAD_LINKS" | tr '\n' ';'). Fix the link, or pass --allow-dead-link <reason> to file anyway." >&2
        exit 5
    fi
    [[ $_lrc -ne 0 ]] || DEAD_LINKS=""
fi

# --- Duplicate check (any status) -------------------------------------------
# Matches the legacy writer's "refuse duplicate id" for the whole store, not
# just pending goals. Fail-open on a read error: the add-goal duplicate gate
# still refuses a pending goal with an identical title (measured, ).
ORIGIN="pending_question:${ID}"
_dup_json="$(bash "$SCRIPT_DIR/aspirations-query.sh" --goal-field origin_signal "$ORIGIN" 2>/dev/null)" || _dup_json=""
if [[ -n "$_dup_json" ]]; then
    _dup="$(printf '%s' "$_dup_json" | "$PY" -c '
import json, sys
try:
    rows = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if isinstance(rows, dict):
    rows = rows.get("goals") or rows.get("results") or []
for g in rows:
    if isinstance(g, dict):
        print("%s (%s)" % (g.get("goal_id") or g.get("id"), g.get("status")))
        break
' 2>/dev/null || true)"
    if [[ -n "$_dup" ]]; then
        echo "pending-questions-add: duplicate question id '$ID' — goal $_dup already carries origin_signal $ORIGIN" >&2
        exit 2
    fi
fi

# --- Compose the goal body ---------------------------------------------------
# Values go through the environment, never interpolated into the heredoc.
export ID QUESTION DEFAULT_ACTION PRIORITY TYPE CONTEXT ORIGIN DEAD_LINKS ALLOW_DEAD_LINK
BODY="$("$PY" - <<'PYEOF'
import json
import os

qid = os.environ["ID"]
question = os.environ["QUESTION"].strip()
default_action = os.environ["DEFAULT_ACTION"].strip()
context = os.environ.get("CONTEXT", "").strip()
in_flight = os.environ.get("MIND_GOAL_ID", "").strip()

one_line = " ".join(question.split())
title = "Question: " + (one_line if len(one_line) <= 110 else one_line[:107].rstrip() + "...")

parts = [
    "Owner question (legacy id %s), filed through pending-questions-add.sh. "
    "Questions are goals (g-115-13149): this goal IS the question, and it "
    "lives in the shared goal store so every box and agent sees it." % qid,
    "QUESTION: " + question,
    "DEFAULT ACTION (what the agent does, or already did, unless the owner "
    "answers otherwise): " + default_action,
]
if context:
    parts.append("CONTEXT: " + context)
if in_flight:
    parts.append("RAISED WHILE EXECUTING: " + in_flight)
if os.environ.get("DEAD_LINKS", "").strip():
    parts.append("LINK CHECK OVERRIDE (--allow-dead-link): " + os.environ["ALLOW_DEAD_LINK"].strip()
                 + " | dead at filing: " + "; ".join(os.environ["DEAD_LINKS"].split("\n")))
parts.append(
    "TO ANSWER: reply on the board, in chat or by directive. The answer is "
    "recorded by closing this goal with it in the outcome_note; any follow-up "
    "work is filed or unblocked from that answer. Until then the default "
    "stands and this goal is waiting on the owner (defer_reason human_blocked), "
    "so the loop does not select it."
)

goal = {
    "title": title,
    "priority": os.environ["PRIORITY"],
    "participants": ["agent", "user"],
    "origin_signal": os.environ["ORIGIN"],
    "category": os.environ.get("TYPE", "").strip() or "coordination",
    "user_leg_scope": "architecture-decision",
    "defer_reason": "human_blocked: waiting on the owner's answer or override of "
                    "pending question %s; the default action stands meanwhile" % qid,
    "description": "\n\n".join(parts),
    "verification": {
        "outcomes": [
            "The owner has answered or overridden the default and the answer is "
            "recorded in this goal's outcome_note, or the default stood "
            "unchallenged and the goal was closed with that evidence"
        ],
        "checks": [],
        "preconditions": [],
    },
}
print(json.dumps(goal, ensure_ascii=False))
PYEOF
)"

# --- File it -----------------------------------------------------------------
_out="$(mktemp)"; _err="$(mktemp)"
trap 'rm -f "$_out" "$_err"' EXIT
_rc=0
printf '%s' "$BODY" | bash "$SCRIPT_DIR/aspirations-add-goal.sh" --source world "$ASPIRATION" >"$_out" 2>"$_err" || _rc=$?
if [[ $_rc -ne 0 ]]; then
    cat "$_err" >&2
    cat "$_out" >&2
    if grep -qi "duplicat" "$_err" "$_out"; then
        echo "pending-questions-add: refused as a duplicate of an open goal (exit $_rc)" >&2
        exit 2
    fi
    echo "pending-questions-add: could not file the goal under $ASPIRATION (add-goal exit $_rc)" >&2
    exit 3
fi
cat "$_err" >&2

GOAL_ID="$("$PY" -c '
import json, sys
try:
    g = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(0)
if isinstance(g, dict):
    print(g.get("goal_id") or g.get("id") or "")
' "$_out" 2>/dev/null || true)"
if [[ -z "$GOAL_ID" ]]; then
    echo "pending-questions-add: add-goal exited 0 but returned no goal id; output follows" >&2
    cat "$_out" >&2
    exit 3
fi
echo "pending-questions-add: filed $GOAL_ID ($ASPIRATION) for $ID"
