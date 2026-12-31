#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# PreToolUse[Skill] hook — gate AND record skill invocations.
# Reads JSON from stdin (tool_input.skill), checks context-reads tracker.
# Exit 0 = allow skill (and record it), Exit 2 = block (already in context).
#
# Combined gate+record because PostToolUse does not fire for the Skill tool
# (Skill injects content into the conversation stream rather than returning
# a traditional tool result).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"

# Extract skill name and session_id from hook stdin JSON
skill_info=$(python3 -c "
import sys,json
d = json.load(sys.stdin)
ti = d.get('tool_input',{})
sk = ti.get('skill','')
sid = d.get('session_id','')
# The first word of tool_input.args is the skill's mode (e.g. --full-cycle,
# learn, execution); logged so a skill's loads can be split by mode. Only that
# word, capped at 40 chars, with '|' and whitespace dropped: the rest of args can
# be free text the model wrote, and the ledger is a merge=union store.
a = ti.get('args','')
a0 = (a.split() or [''])[0] if isinstance(a, str) else ''
a0 = a0.replace('|','')[:40]
print(f'{sid}|{sk}|{a0}')
" 2>/dev/null) || true

session_id="${skill_info%%|*}"
_rest="${skill_info#*|}"
skill_name="${_rest%%|*}"
skill_arg0=""
case "$_rest" in *"|"*) skill_arg0="${_rest#*|}" ;; esac
unset _rest

if [ -z "$skill_name" ]; then
    exit 0  # No skill name — allow
fi

# Loop-orchestrator exemption (): the autonomous aspirations loop
# re-invokes Skill(aspirations) — and its aspirations-* sub-skills — every
# iteration to drive the heartbeat. Once the dedup gate became functional
# ( resolves the bound agent from session_id and passes it as
# MIND_AGENT to context-reads.py below), a tracked-path hit returns exit 2 on
# that per-iteration re-invocation, which KILLS the loop ( confirmed).
# These skills MUST always be allowed to re-invoke. This is an INTENTIONAL
# scope decision — NOT a parse-error fail-open (cf. guard-487, which governs
# the error-path semantics of suppression gates, not deliberate exemptions).
#
# `worker-loop` is the BODY-side loop orchestrator (Mind/Body split, ).
# It is structurally identical to `aspirations` — Phase 5 re-enters via
# `Skill(worker-loop)` every work unit — but it was created AFTER the list
# above and was never added, so it was blocked on every re-entry. It does not
# die the way 's loop did (the model keeps following the copy already
# in context), which is exactly what made this invisible: the loop looks
# healthy while the SKILL.md on disk is never re-read. Consequence measured
# 2026-08-06 on a fleet box — a Phase -0.3 pull step committed at 03:09 had not
# fired once by 04:14 across FOUR observed re-entries, leaving that worker 22
# commits behind with no path to self-heal short of a restart. Any edit to
# worker-loop/SKILL.md was unreachable by every running worker.
#
# `character-loop` is the game-character loop profile's orchestrator ().
# The stop hook re-delivers Skill('character-loop') on every turn that ends
# without a loop step, so it re-enters exactly like the two above; zakcode
# reports its use_skill tool to this hook as Skill. Contract:
# core/config/conventions/character-loop.md.
#
# `v2-run` is the loop of a Mind that runs v2: the stop hook and the compaction banner name it in the same way.
orchestrator_exempt=0
case "$skill_name" in
    aspirations|aspirations-*|worker-loop|character-loop|v2-run) orchestrator_exempt=1 ;;
esac

# Resolve the bound agent from session_id for per-agent telemetry ().
# This PreToolUse[Skill] hook is invoked directly by Claude Code, which does NOT
# inject MIND_AGENT (only Bash *tool* calls get it via bash-agent-inject), so
# _paths.sh leaves AGENT_DIR empty and the per-agent telemetry below would
# silently no-op for every agent. The hook DOES carry session_id (parsed above),
# so resolve the bound agent via the canonical session-binding resolver.
#
# ORDER-CRITICAL: this MUST stay BEFORE `source _platform.sh`. _platform.sh
# exports MSYS_NO_PATHCONV=1, under which session-binding-read.sh resolves to
# EMPTY on Git Bash (verified : MSYS_NO_PATHCONV breaks the resolver).
# Resolving here, before that export, returns the agent correctly; setting
# AGENT_DIR now (an MSYS path) also lets _platform.sh's existing
# `if [ -n "$AGENT_DIR" ]` branch convert it to the Windows path the telemetry
# python needs to open(). Fail-open: any failure leaves AGENT_DIR empty and the
# telemetry block no-ops exactly as before.
if [ -z "${AGENT_DIR:-}" ] && [ -n "$session_id" ]; then
    _resolved_agent="$(bash "$CORE_ROOT/scripts/session-binding-read.sh" "$session_id" 2>/dev/null || true)"
    if [ -n "$_resolved_agent" ]; then
        AGENT_NAME="$_resolved_agent"
        AGENT_DIR="$(agent_dir "$_resolved_agent")"
    fi
    unset _resolved_agent
fi

# Convert MSYS paths to Windows paths BEFORE constructing skill_path.
# Python's Path.resolve() mishandles MSYS /c/... paths, producing C:/c/...
source "$CORE_ROOT/scripts/_platform.sh"

# Construct the SKILL.md path that would be injected
skill_path="$PROJECT_ROOT/.claude/skills/$skill_name/SKILL.md"

if [ ! -f "$skill_path" ]; then
    exit 0  # Skill file doesn't exist — allow (harness will handle error)
fi

sid_arg=""
if [ -n "$session_id" ]; then
    sid_arg="--session-id $session_id"
fi

# Long-term invocation telemetry — append one row to a per-agent JSONL ledger,
# named by $1: skill-invocations.jsonl for a first load, skill-reloads.jsonl for
# a loop skill re-admitted below. Same row and same worker rail for both.
# Fail-open: any failure here must NOT block the skill from running.
# Knowledge tree: world/knowledge/tree/system/system-constraints-loop/measurement-and-signal-semantics/skill-telemetry-signal-master-plan.md
_append_skill_row() {
  if [ -n "${AGENT_DIR:-}" ] && [ -n "$skill_name" ]; then
    LEDGER="$1" AGENT_DIR="$AGENT_DIR" AGENT_NAME="${AGENT_NAME:-}" SKILL_NAME="$skill_name" SKILL_ARG0="$skill_arg0" SESSION_ID="$session_id" \
        SCRIPTS_DIR="$CORE_ROOT/scripts" \
        python3 - <<'PY' 2>/dev/null || true
import sys, json, datetime, os
agent_dir = os.environ.get('AGENT_DIR', '')
agent_name = os.environ.get('AGENT_NAME', '')
skill = os.environ.get('SKILL_NAME', '')
sid = os.environ.get('SESSION_ID', '')
if agent_dir and skill:
    row = {
        'ts': datetime.datetime.now().strftime('%Y-%m-%dT%H:%M:%S'),
        'skill': skill,
        'agent': agent_name,
        'sid': sid,
        'invocation_source': 'model',
    }
    # The mode word, only when one was passed (LLM-reduction research, item 42).
    if os.environ.get('SKILL_ARG0'):
        row['arg0'] = os.environ['SKILL_ARG0']
    #  (G3 worker rail): skip this append when the bound Body is a
    # WORKER. This is ORTHOGONAL to *how* the append is done (bare vs locked —
    # see the note below, and do not conflate the two): the rail governs
    # WHETHER this box should write the agent-wide ledger at all. A worker Body
    # shares an agent dir with a reducer running on a different machine, so its
    # appends land in a store it does not own.
    #
    # DO NOT rewrite this as `os.environ.get('BODY_ROLE') != 'worker'`. It would
    # be 100% INERT and would hand-test GREEN. BODY_ROLE is exported by
    # bash-agent-inject.py, which rewrites the command string of BASH TOOL calls
    # ONLY — and this is a PreToolUse[Skill] hook invoked directly by Claude Code.
    # The comment at the top of this file already states the general fact for
    # MIND_AGENT ("which does NOT inject MIND_AGENT ... only Bash *tool* calls
    # get it"); BODY_ROLE travels by the identical mechanism and is absent here
    # for the identical reason. A hand-run shell HAS the var, so the only
    # environment where such a rail fails is the only environment where it runs
    # (guard-1680; the 59-day pre-edit-context-gate inertia, read-before-edit.md
    # Rule 4). The design brief for G3 credits the verifier with catching this one
    # level up at bash-agent-inject; this is the next instance of the same class.
    #
    # So derive the role LOCALLY from the already-resolved agent + session_id,
    # using the SAME predicate bash-agent-inject uses: a per-session body-WM file
    # exists ONLY for a non-reducer Body. `sessions` is inlined per this file's
    # IRREDUCIBLY LOCAL header (sourcing _paths/_session_binding here would blow
    # the hook latency budget) — it mirrors SESSIONS_DIRNAME and must be updated
    # with it (CLAUDE.md Agent-dir Resolution, inlined-copies table).
    _SDN='sessions'
    if sid and os.path.exists(
            os.path.join(agent_dir, _SDN, sid, 'working-memory.yaml')):
        raise SystemExit(0)
    # Bare O_APPEND write — see the sibling writer user-prompt-skill-record.sh
    # for the full rationale and the measurement. Short version: -e
    # routed this through _fileops.locked_append_jsonl, which under own-cloud is
    # a force-fresh GET + full-file PUT on every hook fire. That is forbidden by
    # the IRREDUCIBLY LOCAL banner at line 2, and it is not what fixed the data
    # loss — the merge REGISTRATION did.
    #
    # Fail-open is the contract here (guard-141): the enclosing
    # `2>/dev/null || true` keeps exit 0 regardless of what happens below.
    try:
        with open(os.path.join(agent_dir, os.environ['LEDGER']),
                  'a', encoding='utf-8') as fh:
            fh.write(json.dumps(row) + '\n')
    except Exception:
        pass
    # : ALSO record the row to this writer's carrier shard, so a fire
    # from a session on ANOTHER machine reaches the agent's home store copy (the
    # agent tree is claim-fenced; this bare append is silently local off-home,
    # and the owner's 2026-12-19 directive retires git as the ledger's carrier).
    # Same verbatim row, same fail-open contract: record_local swallows its own
    # failures and returns None, so a carrier problem can never fail the skill
    # this hook serves. The hook path is local-append-only (no remote hop) —
    # delivery is the daemon's world/ sweep of world/skill-ledgers/, plus the
    # home-machine fold. Only the skill-invocations ledger is carried; the
    # reloads ledger stays agent-wide-local by design (see module docstring).
    #
    # world_dir is passed explicitly: the agent's local-paths.conf is the
    # canonical per-box WORLD_PATH surface (CLAUDE.md external-paths). world/ is
    # NOT a sibling of the agent tree in production, so a bare record_local()
    # would resolve WORLD_DIR against the wrong project root. An unresolvable
    # conf leaves world_dir empty and record_local degrades to its own fallback.
    if os.environ.get('LEDGER') == 'skill-invocations.jsonl':
        # This hook's python runs from stdin (`python3 - <<'PY'`), so sys.path
        # holds the CWD, not this script's folder — unlike its sibling
        # user-prompt-skill-record.sh, which inserts SCRIPTS_DIR up top. Add it
        # here (fail-open: a missing folder just means no carrier row).
        _sd = os.environ.get('SCRIPTS_DIR', '')
        if _sd and _sd not in sys.path:
            sys.path.insert(0, _sd)
        _wd = ''
        try:
            _conf = os.path.join(agent_dir, 'local-paths.conf')
            if os.path.isfile(_conf):
                for _ln in open(_conf, encoding='utf-8'):
                    _ln = _ln.strip()
                    if _ln.startswith('WORLD_PATH='):
                        _wd = _ln.split('=', 1)[1].strip().strip('"').strip("'")
                        if _wd:
                            break
        except Exception:
            _wd = ''
        try:
            from skill_ledger_carrier import record_local as _slc_record_local
            _slc_record_local(agent_name, sid, json.dumps(row),
                              world_dir=_wd or None, box=None)
        except Exception:
            pass
PY
  fi
}

# Use gate subcommand — it exits 0 (allow) for untracked AND out-of-scope paths,
# exits 2 (block) only for tracked paths. The &&/|| idiom captures exit codes
# safely under set -e (commands in &&/|| chains are exempt from errexit).
MIND_AGENT="${AGENT_NAME:-}" python3 "$CORE_ROOT/scripts/context-reads.py" gate $sid_arg "$skill_path" >/dev/null 2>&1 && gate_rc=0 || gate_rc=$?

if [ "$gate_rc" -eq 2 ]; then
    if [ "$orchestrator_exempt" -eq 1 ]; then
        # Orchestrator skill already tracked — allow the re-invocation (loop
        # heartbeat) and exit WITHOUT re-recording: the path is already in the
        # tracker, and append_tracker does not dedup, so re-recording every
        # iteration would bloat the tracker with one duplicate line per cycle.
        # It does write a row to its own ledger, skill-reloads.jsonl, so every
        # load of a loop skill is counted, not only the first in a window. Kept
        # apart from skill-invocations.jsonl because skill-analytics,
        # skill-coinvocation-discovery and skill-latency-report read every row
        # there as a first load; a re-load row would change what they report.
        _append_skill_row skill-reloads.jsonl
        exit 0
    fi
    if [ "$skill_name" = "respond" ]; then
        # The per-turn mandate ("every user turn MUST route through /respond")
        # collides with this dedup — re-injection is refused to save the
        # per-turn SKILL.md token cost, but the refusal must not train the
        # model out of the PROTOCOL. Make the block message carry the mandate
        # (2026-08-21, owner-directed assistant-retrieval drive).
        echo "Skill /respond instructions already in context — do NOT re-invoke; APPLY them to THIS message now. Step 4 retrieval escalation is MANDATORY before answering domain questions (tree → codebase → peer worlds → web). The [auto-retrieval pre-pass] block, when present above, is a starting index — expand relevant hits, then answer." >&2
        exit 2
    fi
    # A refused reload is still a use: one row to this session's
    # skill-refusals.jsonl, so skill-coinvoke-goal.py (execute Phase 4.28) sees
    # a skill reused by a later goal. Builtins only (no fork: the latency
    # banner at line 2), silent, and the exit code and message below are
    # unchanged. Same worker rail as _append_skill_row. sessions/ is gitignored
    # and pruned from the sync walk. The charset check keeps both values safe
    # to embed in JSON and in the path.
    _rf="${AGENT_DIR:-}/sessions/$session_id"
    case "$session_id$skill_name" in *[!A-Za-z0-9_-]*) _rf="" ;; esac
    if [ -n "${AGENT_DIR:-}" ] && [ -n "$session_id" ] && [ -n "$_rf" ] && [ -d "$_rf" ] \
        && [ ! -e "$_rf/working-memory.yaml" ]; then
        { printf -v _ts '%(%Y-%m-%dT%H:%M:%S)T' -1 \
            && printf '{"ts":"%s","skill":"%s","sid":"%s","refused":true}\n' \
                "$_ts" "$skill_name" "$session_id" >> "$_rf/skill-refusals.jsonl"; } 2>/dev/null || true
    fi
    echo "Skill /$skill_name instructions already in context — follow them from earlier in this conversation. Do NOT re-invoke." >&2
    exit 2
fi

# First invocation — record and allow
MIND_AGENT="${AGENT_NAME:-}" python3 "$CORE_ROOT/scripts/context-reads.py" record $sid_arg "$skill_path" 2>/dev/null || true

_append_skill_row skill-invocations.jsonl

exit 0
