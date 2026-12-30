#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-14. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# aspirations-claim — daemon-aware wrapper (PR 9b).
#
# Hot path:
#   1. Skinny PROJECT_ROOT resolve (no _paths.sh)
#   2. Positional goal_id + optional agent_name + --cross-lane / --override-lane-pin
#      (exit 2 before the POST: the scorer, worker-role and lane-trace gates)
#   3. POST /v1/aspirations/claim?id=<goal_id>&agent=<name>
#        [&cross_lane=<reason>][&override_lane_pin=<reason>][&sid=..][&source=..]
#   4. On 200, print goal JSON to stdout
#
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Mind-store write guard ( OUTCOME 3) -----------------------
# Researcher (and unmarked-default-researcher) subagent contexts are refused
# before any store write; fail-open on identification error AND on an absent
# guard script (a sandbox copy or a half-promoted tree, ). Role rule:
# core/config/conventions/agent-spawning.md. One shared module (guard-2676).
if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi

# Normalize --goal/--goal-id flag aliases → positional goal id (rewrites $@).
# SSOT for the dual-accept goal-id contract; verify-learning enforces that this
# wrapper sources the normalizer (12-wrapper coverage grep). Restored 2026-05-29
# — dropped by a prior daemon cutover, which silently broke dual-accept and the
# verify-learning normalizer-coverage check.
GOAL_NORMALIZE_TARGET=positional source "$CORE_ROOT/scripts/_goal-arg-normalize.sh"

# --- Parse args -----------------------------------------------------------
GOAL_ID=""
AGENT=""
CROSS_LANE=""
DEVIATION=""
OVERRIDE_LANE_PIN=""
VERDICT_FILE=""
START=""
ALLOW_EARLY=""
ALLOW_DEFERRED=""
OVERRIDE_LANE_TRACE=""
# (PASSTHROUGH array removed : it was written in three places and read
# in none — a vestigial leftover of the pre-daemon cutover. Its only live effect
# was the `-*` branch's shift-the-flag-only behavior, which is the defect fixed
# below, so it went out with that line rather than surviving as a write-only
# array that reads like it still forwards something.)

while [[ $# -gt 0 ]]; do
    case "$1" in
        --cross-lane)
            CROSS_LANE="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --allow-early)
            # Early re-run of a recurring goal (). The daemon refuses a
            # claim on a recurring goal whose interval has not elapsed; the VALUE
            # is the stated reason and lands in the claim's history summary.
            ALLOW_EARLY="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --allow-deferred)
            # Deferred/precondition override (). The daemon refuses a
            # claim while the goal's stored defer/precondition gate still holds
            # (defer_or_precondition_unmet); the VALUE is the reducer's stated
            # reason and lands in the claim's history summary.
            ALLOW_DEFERRED="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-lane-pin)
            # Lane-pin gate escape hatch (). FORWARDED to the daemon,
            # which is where the gate runs — a wrapper-side gate is bypassable by
            # any direct endpoint POST (guard-742/guard-554: the live runtime code
            # behind a daemon-routed wrapper is the daemon's implementation).
            # The VALUE is the audited justification, not a boolean: it lands in
            # world/override-bypass-ledger.jsonl under gate 'lane-pin-gate'.
            OVERRIDE_LANE_PIN="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --override-lane-trace)
            # : claim past the lane-trace hold below. The VALUE is the stated reason, which the
            # hold records as a gate override. Consumed here: the daemon has no lane-trace semantics.
            OVERRIDE_LANE_TRACE="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --source)
            # FORWARDED as of . Accepted since  for convention
            # symmetry (aspirations-select Chaining, aspirations-execute Inputs,
            # loop digest Phase 4 all tell callers to pass `--source
            # {world|agent}` to every downstream aspirations-*.sh) but then
            # DISCARDED, on the stated premise that "claim has no per-source
            # semantics — the daemon endpoint derives source from the goal-id."
            # That premise was never true: claim() hardcoded
            # `_resolve_paths(ctx, "world")` and refused agent-queue goals 400
            # rather than deriving anything. Accepting a flag and dropping it is
            # what let the loop digest's note stand — "the script's arg parser
            # does [support both sources], the endpoint does not."
            #
            # Both halves now do. An empty/absent value still sends nothing, so
            # the endpoint's own "world" default keeps every existing caller
            # byte-identical.
            SOURCE="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --deviation)
            # Scorer Sovereignty Layer B (): the sanctioned-deviation
            # code the scorer-verdict gate requires when claiming a goal that is
            # NOT the scorer's fresh top pick. Consumed here (NOT passed through)
            # — the daemon claim endpoint has no per-deviation semantics; the
            # gate below is the only consumer.
            DEVIATION="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --verdict-file)
            # Scorer Sovereignty test seam (). The gate already owns
            # this flag, annotated `(tests)`; this branch is the missing link
            # between it and the only callers that need it. WITHOUT it a test
            # driving this wrapper in a tmp project_root still gets the gate's
            # default resolution -- `agent_state_dir(<agent>) / scorer-verdict.json`
            # through `_paths`, i.e. rooted at the REAL project root -- so the
            # gate reads the LIVE agent's verdict and refuses the claim against a
            # top pick that exists only in the live queue.
            #
            # The env-override route is closed BY DESIGN and was measured, not
            # assumed: `_paths.agent_dir()` explicitly does NOT honour
            # MIND_AGENT_DIR (guard-2985, documented in _paths.py), and
            # _paths.sh recomputes AGENT_DIR from MIND_AGENT on every source
            # (guard-2446). Name-based resolution leaves the path argument as
            # the only lever.
            #
            # Substituting a throwaway AGENT name so the gate finds no verdict
            # and fails open was considered and REJECTED under guard-2530: that
            # is a proxy whose equivalence ("a nonexistent agent has no verdict")
            # nobody restates, it goes stale silently the day the gate branches
            # on identity, and no live caller drives a synthetic agent through
            # this wrapper (guard-920). An explicit, readable path argument is
            # the visible dependency; take the visible one.
            VERDICT_FILE="${2-}"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --start)
            #  Unit 3: the unit-start status write rides this claim.
            # Forwarded as &start=true; the daemon flips pending -> in-progress
            # in the SAME write as the claim triple and answers `start`. Takes no
            # value, and is omitted from the request when absent, so a caller
            # that never passes it sends the request it always sent.
            START=1
            shift;;
        -*)
            # REFUSE unknown flags (). This branch used to do
            # `PASSTHROUGH+=("$1"); shift` — shifting the FLAG ONLY. The
            # orphaned VALUE then fell through to the positional branch below
            # and became agent_name. So a single typo (`--deviation-code X`
            # for `--deviation X`) silently minted a phantom fleet agent named
            # X: a team-state agent_status row in a fleet that has no such
            # agent, carrying an in_flight that release could never clear
            # (release looks up the REAL agent's row) and that then blocked
            # goal filing via goal-duplication-gate's partner_in_flight check.
            #
            # The --source branch above exists for exactly this failure (read
            # its comment: "phantom claimed_by=world row"). Enumerating one
            # KNOWN flag cannot cover the UNKNOWN flags that actually cause it,
            # which is why the hole re-opened. Refusing closes it.
            #
            # Safe to be strict: the accepted set is fully enumerated and small.
            # Verified 2026-07-28 across core/scripts, .claude/skills,
            # core/config, and world/scripts — no caller passes any flag but
            # --source and --deviation.
            echo "Error: unrecognized flag '$1'." >&2
            echo "  Accepted: --deviation <code> | --cross-lane <reason> | --source <world|agent> | --goal[-id] <id> | --override-lane-pin <reason> | --allow-early <reason> | --allow-deferred <reason> | --override-lane-trace <reason> | --verdict-file <path> | --start" >&2
            echo "  Usage: aspirations-claim.sh <goal-id> [<agent-name>] [--deviation <code>]" >&2
            exit 1;;
        *)
            if [ -z "$GOAL_ID" ]; then
                GOAL_ID="$1"
            elif [ -z "$AGENT" ]; then
                # Agent names are fleet identifiers, never prose. A value that
                # fails this pattern is almost always a justification sentence
                # mis-bound after `--deviation <code>` (/guard-4418:
                # the sentence reached the claim query as agent=<prose>, curl
                # exited 3 URL-malformed, and the retry loop misread it as
                # daemon trouble — six timed-out claims in one morning).
                # NOTE: --deviation takes ONLY the enum code. Justifications
                # go in the goal outcome / override ledger, not on the claim.
                if [[ ! "$1" =~ ^[a-z0-9_-]+$ ]]; then
                    echo "Error: agent-name positional looks like prose, refusing: '$1'" >&2
                    echo "  Agent names match ^[a-z0-9_-]+\$. If this text is a justification:" >&2
                    echo "  --deviation takes ONLY the enum code (no justification argument);" >&2
                    echo "  --cross-lane and --override-lane-pin are the flags that take a reason string." >&2
                    echo "  Usage: aspirations-claim.sh <goal-id> [<agent-name>] [--deviation <code>]" >&2
                    exit 1
                fi
                AGENT="$1"
            else
                # A third positional was previously dropped SILENTLY — the
                # unquoted-justification variant (`--deviation <code> multi
                # word reason`) would bind "multi" as a phantom agent and
                # swallow the rest. Refuse loudly instead.
                echo "Error: unexpected extra positional argument: '$1'" >&2
                echo "  goal-id and agent-name are already set (goal='$GOAL_ID', agent='$AGENT')." >&2
                echo "  Usage: aspirations-claim.sh <goal-id> [<agent-name>] [--deviation <code>]" >&2
                exit 1
            fi
            shift;;
    esac
done

# Default agent from env
if [ -z "$AGENT" ] && [ -n "${MIND_AGENT:-}" ]; then
    AGENT="$MIND_AGENT"
fi

if [ -z "$GOAL_ID" ]; then
    echo "Error: goal_id is required." >&2
    exit 1
fi
if [ -z "$AGENT" ]; then
    # NOT INTERCHANGEABLE — this message said "(positional or via MIND_AGENT)"
    # until , which reads as EQUIVALENT and is why the cross-agent
    # claim looked impossible for a month. They set DIFFERENT things:
    #   MIND_AGENT  -> the X-Mind-Agent HEADER (_runtime.sh), which is
    #                   what the daemon resolves the QUEUE from
    #                   (_require_explicit_agent + _resolve_paths -> ctx.paths.agent),
    #                   AND, only if no positional is given, the claimer below.
    #   <agent-name> -> the `agent=` QUERY PARAM only, i.e. the CLAIMER identity
    #                   that cross_lane_refused compares against intended_agent.
    # So for a goal in a PEER's queue that is routed to YOU, pass BOTH:
    #   MIND_AGENT=<owner> aspirations-claim.sh <goal-id> <self> --source agent
    # Measured 2026-09-03 (echo): same goal, env=alpha alone refuses
    # "claimer is 'alpha'"; env=alpha + positional echo refuses "claimer is
    # 'echo'" — the queue stayed alpha's, the claimer moved. See guard-3584.
    echo "Error: agent_name is required." >&2
    echo "  Give it as the POSITIONAL <agent-name> (sets the CLAIMER), or let it" >&2
    echo "  default from MIND_AGENT. These are NOT equivalent: MIND_AGENT also" >&2
    echo "  selects WHICH QUEUE the goal id resolves against (X-Mind-Agent header)." >&2
    echo "  Cross-agent (goal in a peer queue, routed to you) needs BOTH:" >&2
    echo "    MIND_AGENT=<owner> aspirations-claim.sh <goal-id> <self> --source agent" >&2
    exit 1
fi

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"
# Native python reads an MSYS /c/... path as C:\c\... whenever it inherits
# MSYS_NO_PATHCONV=1 (_platform.sh exports it), so every python helper below got
# a path that does not exist, and python's rc 2 for "can't open file" read as
# the scorer gate's refusal: the claim exited 2 (). Hand python the
# C:/... form, as _platform.sh does for CORE_ROOT; bash takes either form. It
# goes HERE, after _runtime.sh: that sources _paths.sh, which recomputes
# CORE_ROOT from pwd in the /c/... form. A drive path converts in-shell, as in
# subagent-write-guard.sh (no cygpath spawn).
if [ -n "${MSYSTEM:-}" ]; then
    case "$CORE_ROOT" in
        /[a-zA-Z]/*) _drive="${CORE_ROOT:1:1}"; CORE_ROOT="${_drive^}:${CORE_ROOT:2}" ;;
        *) if command -v cygpath >/dev/null 2>&1; then CORE_ROOT="$(cygpath -m "$CORE_ROOT")"; fi ;;
    esac
fi

# --- Scorer Sovereignty Layer B gate () -------------------------
# BEFORE the daemon claim POST, refuse an UNSANCTIONED divergence from the
# scorer's fresh top pick. The gate reads the per-agent scorer-verdict sidecar
# (written by goal-selector.write_scorer_verdict); claiming a goal that is NOT
# top_goal_id requires --deviation <code> from a closed enum. The gate is
# FAIL-OPEN (missing/stale/malformed verdict -> allow), so a broken selector
# never wedges claiming. exit 2 = refused (distinct from, but same
# "claim-refused, pick again" meaning as, the daemon conflict exit 2 below).
GATE_RC=0
GATE_ARGS=(--agent "$AGENT" --goal-id "$GOAL_ID" --deviation "$DEVIATION")
if [ -n "${SOURCE:-}" ]; then
    # The store the gate reads to tell a re-claim of a held goal from a new pick.
    GATE_ARGS+=(--source "$SOURCE")
fi
if [ -n "$VERDICT_FILE" ]; then
    # Absent in every production call, so the gate's behaviour for production
    # callers is byte-identical to before this flag existed.
    GATE_ARGS+=(--verdict-file "$VERDICT_FILE")
fi
# shellcheck disable=SC2086  # rt_python_launcher is intentionally word-split (`py -3` on Windows)
$(rt_python_launcher) "$CORE_ROOT/scripts/scorer-verdict-gate.py" \
    "${GATE_ARGS[@]}" || GATE_RC=$?
if [ "$GATE_RC" = "2" ]; then
    exit 2
fi
# Any non-2 rc (0 allow / fail-open, or an unexpected gate error) proceeds —
# the gate must never block the claim on its own bug.

# --- Worker role pre-check: refuse BEFORE the POST ------------------------
# A WORKER's claim of a goal whose own record reserves it for the reducer is
# refused here, so nothing is written. The walk (select-walk, claim-top) already
# drops those rows; this covers the claim made BY HAND, which skips the walk.
# Measured 2026-11-21: a worker claimed reducer-stamped  by hand, the
# post-claim ROLE REFUSAL below went into a 60,738-byte output it read only the
# head of, and the goal stayed claimed 19 h through 6 compactions. Since 11-14,
# 2 of the 50 role releases on open goals were such claims; the other 48 were
# Bodies judging unstamped goals, which this gate leaves to them: it refuses on
# `reducer-only` only, the contract-backed verdict (guard-7383). Same worker
# discriminator (BODY_WM_PATH) and same judge (claim-role-recheck) as the
# post-claim check, which stays as the net for a goal stamped between this read
# and the POST. FAIL-OPEN: an empty or failed read proceeds to the claim.
# exit 2 = refused, "claim-refused, pick again", like the scorer gate above.
if [ -n "${BODY_WM_PATH:-}" ]; then
    _pre_record="$(bash "$CORE_ROOT/scripts/aspirations-query.sh" --goal-field id "$GOAL_ID" --full 2>/dev/null)" || _pre_record=""
    if [ -n "$_pre_record" ]; then
        # shellcheck disable=SC2086  # rt_python_launcher is intentionally word-split
        _pre_verdict="$(printf '%s' "$_pre_record" \
            | $(rt_python_launcher) "$CORE_ROOT/scripts/worker_execute.py" \
                claim-role-recheck --claim-file - 2>/dev/null)" || true
        if [ "${_pre_verdict:-}" = "reducer-only" ]; then
            printf '{"error": "role_reducer_only", "goal_id": "%s"}\n' "$GOAL_ID" >&2
            echo "[aspirations-claim] NOT CLAIMED: ${GOAL_ID} is reserved for the reducer on its own record (executable_by_role or a reducer-only skill), so this worker's claim was not made and nothing was written. There is nothing to release. Leave it for the reducer and take your next work from claim-top. (g-115-7372)" >&2
            exit 2
        fi
    fi
    unset _pre_record _pre_verdict
fi

# --- Lane-trace hold: a claim outside the lanes waits for its board trace () ---
# The PM-first rule puts the trace BEFORE the claim. The advisory printed after the write, and the line on the
# pre-claim probe, left most outside-lane claims untraced (4 of the first 10, measured 2026-12-03). So the claim
# is held here, before anything is written, and the same claim run again after the post goes through.
# lane_trace.py arms it for the loop seat of an agent whose self.md has the rule, and fails open on anything it
# cannot read; a worker is skipped here too and spawns nothing. ONLY rc 10 refuses: a crashed helper or a
# missing script lets the claim through. exit 2 = refused, like the gates above.
if [ -z "${BODY_WM_PATH:-}" ] && [ -f "$CORE_ROOT/scripts/lane-trace.sh" ]; then
    HOLD_RC=0
    bash "$CORE_ROOT/scripts/lane-trace.sh" --hold --goal "$GOAL_ID" --agent "$AGENT" \
        "--override-reason=$OVERRIDE_LANE_TRACE" >&2 || HOLD_RC=$?
    if [ "$HOLD_RC" = "10" ]; then
        printf '{"error": "pm_first_trace_owed", "goal_id": "%s"}\n' "$GOAL_ID" >&2
        exit 2
    fi
fi

# --- Claim-announce board post () -------------------------------
# After a SUCCESSFUL claim, atomically announce it on the coordination board —
# the ONLY surface that survives cross-box store partitions (: on
# 07-09 alpha's aspirations/team-state writes never left its box, but its board
# posts did; the read-side  fix can only see claims that were POSTED).
# This folds the honor-system Phase-4 board-post.sh step into the claim itself
# so a claim can never land un-announced. Invariants:
#   - FAIL-OPEN: a post failure MUST NEVER fail the claim (the claim already
#     committed in the daemon) — log to stderr, return 0.
#   - Only the rc=0 SUCCESS paths call this; conflict/rejection (rc 2/1) never
#     reach here, so they post nothing.
#   - STALE AS WRITTEN, corrected : this said "Agent-queue goals carry
#     NO claim (claimed_by unset in the response) -> skip the announce". That
#     held while claim() answered agent-queue goals 400; since  it
#     honors &source=agent and stamps claimed_by on BOTH paths, so the skip
#     guard below no longer fires and agent-queue claims DO announce. The
#     behavior was NOT changed here — see the guard's own comment for why that
#     is an open decision rather than an oversight.
_post_claim_effects() {
    local goal_id="$1" agent="$2" response="$3"
    local extracted claimed_by title multiunit _rest
    # Extract claimed_by + title[:60] + a multi-unit marker from the claim
    # response, tab-separated. Fail-open on any parse error (empty -> skip).
    extracted="$(printf '%s' "$response" | $(rt_python_launcher) -c "
import json, re, sys
try:
    resp, _ = json.JSONDecoder().raw_decode(sys.stdin.read())
    g = resp.get('goal') or {}
    cb = (g.get('claimed_by') or '').strip()
    t = (g.get('title') or '').replace(chr(9), ' ').replace(chr(10), ' ')[:60]
    # : does this goal's own text instruct one-unit-per-pass? Same
    # trigger worker-loop Phase 2.95 states in prose, evaluated here so BOTH
    # orchestrators get it (see the advisory note below).
    _blob = (g.get('title') or '') + ' ' + (g.get('description') or '')
    # : the bare alternative 'multi-unit' was ANTI-CORRELATED with its
    # target and is now anchored to a DECLARATIVE use. Measured over 2,127 open
    # goals: 14 matched, 10 also matched an instructional phrase, and the 4 that
    # hinged on the bare form were false positives every one -- prose ABOUT the
    # mechanism (citing  by title, reporting the contract landed,
    # describing a multi-unit session, naming this remedy). Zero true positives
    # were lost. This is guard-2096's class: a text detector over a corpus that
    # documents its own findings re-flags every correction it causes, loudest on
    # the goals written about it -- so the FP rate GROWS as the mechanism earns
    # more goals. Declaring a goal multi-unit still fires ('this is a multi-unit
    # goal'); merely mentioning the word no longer does.
    _mu = re.search(
        r'one at a time|one per pass|one unit per|one PR (?:each|per)'
        r'|this (?:goal )?is (?:a )?multi[- ]unit|one[- ]by[- ]one',
        _blob, re.I,
    )
    print(cb + chr(9) + t + chr(9) + (_mu.group(0) if _mu else ''))
except Exception:
    print(chr(9) + chr(9))
" 2>/dev/null)" || true
    claimed_by="${extracted%%$'\t'*}"
    _rest="${extracted#*$'\t'}"
    title="${_rest%%$'\t'*}"
    multiunit="${_rest#*$'\t'}"
    # --- a claim IS the resume, on every claim path () -------------
    # worker_execute.py's claim-top resumed a parked Body; worker-loop Phase 2's
    # direct claim left the same pair to two prose Bash lines, which did not
    # run. Measured 2026-11-06: one worker's manifest read parked from 11:31Z through
    # every claim after it, so the stop hook's park valve let six turn-ends go
    # in 10 h, the last one holding a goal, and the Body slept to its hourly
    # wake. Gated on a named holder, so a refusal resumes nothing; `resume`
    # answers not-parked or no-forked-wm and writes nothing on any other
    # session. Fail-open: this never fails a claim that landed.
    if [ -n "$claimed_by" ] && [ -n "${MIND_SID:-}" ]; then
        local _resume
        _resume="$($(rt_python_launcher) "$CORE_ROOT/scripts/body-manifest.py" resume \
            --sid "$MIND_SID" --agent "$claimed_by" 2>/dev/null | tail -n 1)" || true
        if [ "$_resume" = "resumed" ]; then
            printf '%s\n' "[aspirations-claim] this Body was parked: the claim resumed it (g-375-257)" >&2
            $(rt_python_launcher) "$CORE_ROOT/scripts/stop-reason-record.py" --clear --agent "$claimed_by" \
                >/dev/null 2>&1 \
                || echo "[aspirations-claim] WARN: stop-reason --clear failed for ${MIND_SID} (claim still succeeded)" >&2
        fi
    fi
    # --- multi-unit claim advisory () -----------------------------
    # WHY HERE AND NOT IN A SKILL. The unit-level claim (unit-claim.sh) shipped
    # wired into the WORKER path only, as worker-loop Phase 2.95 — so a reducer,
    # which also executes goals through aspirations-execute Phase 4, had no
    # unit-claim step and the two could build the same unit concurrently. The
    # obvious fix is a second prose block in aspirations-execute/SKILL.md; this
    # is the same fix with two advantages and one cost avoided:
    #   * COVERAGE. Both orchestrators call THIS wrapper (aspirations/SKILL.md
    #     and worker-loop/SKILL.md), so one insertion covers both entry points.
    #     A per-skill insertion covers only the skill it is written into, and a
    #     guard enforced at one entry point says nothing about the other
    #     (guard-4376) -- which is exactly how the gap arose.
    #   * BUDGET. aspirations-execute/SKILL.md is in the `loop-skills` hot-path
    #     set under a RATCHET (may not exceed its size at HEAD), so a prose
    #     insertion costs a `size-budget-override:` trailer plus a ledger row,
    #     and is then paid on every loop iteration of every agent forever.
    #     core/scripts/*.sh is in no budgeted set: this costs zero hot-path
    #     bytes. Sizes at decision time: aspirations-execute/SKILL.md 77,977 B
    #     within a 1,106,805 B loop-skills set.
    # ADVISORY, NOT A GATE, deliberately. A wrapper-side GATE is bypassable by a
    # direct endpoint POST and belongs in the daemon (guard-742/guard-554); this
    # is a reminder printed to the caller that just claimed, and the caller
    # reading this stderr IS the actor that would acquire the unit claim.
    # It always fires on a match rather than first checking for a held unit
    # claim: the goal claim precedes the unit claim by construction, so at this
    # moment none is held, and skipping the extra subprocess keeps the claim
    # path cheap.
    if [ -n "$multiunit" ]; then
        printf '%s\n' "[aspirations-claim] ADVISORY (g-306-323): ${goal_id} names a per-unit protocol (matched \"${multiunit}\"). Before writing any code, NAME your unit and claim it:" >&2
        printf '%s\n' "    bash core/scripts/unit-claim.sh acquire ${goal_id} <unit-token>" >&2
        printf '%s\n' "  rc=1 means another Body holds that unit — pick a different one, never --force past a live holder. Release it when the unit ends. The goal claim is FREE between units, so nothing else records which unit is in flight." >&2
    fi
    # --- iteration-checkpoint anchor () --------------------------
    # Third instance of the same fold as the two blocks below: creation was
    # LLM-discretionary (ONE executable `loop-state-save.sh init` call site in
    # the whole repo — aspirations-select/SKILL.md Phase 2.95) while DELETION is
    # bash-enforced (iteration-close.sh `rm -f`). So a loop that selects by
    # calling goal-selector.sh directly instead of Skill(aspirations-select)
    # never anchors, and the checkpoint stays absent for the REST of the
    # session — every downstream reader then degrades silently and fail-open.
    # Measured on this box: 101 `update_against_missing_checkpoint` rows in
    # agents/<agent>/session/checkpoint-miss.jsonl.
    #
    # WHY source is "${SOURCE:-world}" and no longer the literal "world"
    # (). The old text asserted the goal was "a world-queue goal by
    # construction", because claim() hardcoded the world queue and answered
    # agent-queue goals 400 `agent_queue_goal`. That is no longer true: claim()
    # now honors `&source=agent` and runs the full session-scoped guard stack on
    # the agent queue. Leaving the literal here would have written an anchor
    # labelling an AGENT goal as source=world the moment that path went live —
    # a defect this wrapper would have introduced into every downstream
    # checkpoint reader, silently.
    #
    # THE LOOP DIGEST CLAIMS ON BOTH QUEUES SINCE , and
    # aspirations-release.sh takes --source too. THE LANDMINE IS THE ORDER of any
    # later change here: never put a digest edit in the same change as the
    # endpoint edit it needs. The digest is LLM-read markdown and takes effect on
    # every agent's NEXT iteration; mind_api/src is only picked up when the
    # daemon recycles (there is no autoreload — verified 2026-08-06). Flip both
    # together and iterations call a daemon that still 400s, which the digest
    # reads as "journal abort + LOOP_CONTINUE", silently halting the entire
    # recurring cadence (.. all live in the agent queue).
    # Correct order: land the endpoint -> commit (post-commit recycles the
    # daemon) -> confirm the LIVE endpoint accepts the new call -> only then the
    # digest.
    #
    # ENSURE, not overwrite: writes only when no checkpoint exists or it
    # anchors a DIFFERENT goal. When Phase 2.95 already ran it wrote a RICHER
    # anchor (selector_score, skill, cross_agent_owner) and an unconditional
    # init here would silently downgrade it. On an anchor of this same goal
    # only the queue is set, from the claim (the elif below).
    #
    # Path resolution is delegated to loop-state-save.sh on purpose — this
    # wrapper does a skinny PROJECT_ROOT resolve and must NOT inline a 6th
    # AGENTS_PARENT_DIR copy (see the header note on the same constraint for
    # runner-token). FAIL-OPEN throughout.
    local cp_goal asp_num
    cp_goal="$(MIND_AGENT="$agent" bash "$CORE_ROOT/scripts/loop-state-save.sh" read 2>/dev/null \
        | $(rt_python_launcher) -c "
import json, sys
try:
    print((json.loads(sys.stdin.read() or 'null') or {}).get('goal_id') or '')
except Exception:
    print('')
" 2>/dev/null)" || true
    # Strip CR before comparing (fresh-eyes finding, this goal). On Windows the
    # whole round-trip is text-mode: loop-state-save.py `_atomic_write` opens with
    # os.fdopen(fd,"w") so the file gets \r\n, cmd_read prints it back through a
    # text-mode stdout, and the python above re-emits goal_id via print() — also
    # text mode. $( ) strips the trailing \n but NOT the \r, so cp_goal arrives as
    # "g-NNN-NN\r", never equals "$goal_id", and the ENSURE guarantee below
    # inverts into overwrite-every-claim — silently downgrading Phase 2.95's
    # richer anchor on exactly one platform. NOT reproducible off Windows (the
    # \r is added by the interpreter's stdout translation, not by any file
    # content a test can seed), so this is defensive by inspection rather than
    # test-pinned; stating that limit beats shipping a source-text-only test.
    cp_goal="${cp_goal//$'\r'/}"
    # asp-NNN from g-NNN-NN[-a]; asp-xw-<ts> from g-xw-<ts>-NN (both forms are
    # in loop-state-save.py SCHEMA's id patterns).
    case "$goal_id" in
        g-xw-*) asp_num="xw-$(printf '%s' "$goal_id" | cut -d- -f3)";;
        g-*)    asp_num="$(printf '%s' "$goal_id" | cut -d- -f2)";;
        *)      asp_num="";;
    esac
    # A session outside the autonomous loop (assistant or reader) anchors nothing:
    # the checkpoint is the loop iteration's own record, one goal at a time, and that
    # session runs none of the phases that clear it (guard-7812, rb-102155).
    local cp_mode
    cp_mode="$(MIND_AGENT="$agent" bash "$CORE_ROOT/scripts/session-mode-get.sh" 2>/dev/null || true)"
    # A live worker Body reads its box's agent-wide mode too; it anchors as before.
    if [ "${BODY_ROLE:-}" = "worker" ]; then cp_mode="worker"; fi
    if [ -n "$asp_num" ] && [ "${cp_goal:-}" != "$goal_id" ] && [ "$cp_mode" != "assistant" ] && [ "$cp_mode" != "reader" ]; then
        printf '{"goal_id":"%s","aspiration_id":"asp-%s","source":"%s","phase":"selected","selected_at":"%s"}' \
            "$goal_id" "$asp_num" "${SOURCE:-world}" "$(date +%Y-%m-%dT%H:%M:%S)" \
            | MIND_AGENT="$agent" bash "$CORE_ROOT/scripts/loop-state-save.sh" init \
                >/dev/null \
            || echo "[aspirations-claim] WARN: iteration-checkpoint init failed for ${goal_id} (claim still succeeded)" >&2
        # stdout is dropped (the "anchored:" line is noise on a successful claim)
        # but stderr is deliberately NOT — init's own WARN names WHY it refused
        # (e.g. an aspiration_id that fails the SCHEMA pattern), and the generic
        # message above cannot. Swallowing both channels would leave a failure
        # visible but undiagnosable, which is the half-fix rb-5454 warns about.
    elif [ -n "$asp_num" ] && [ "$cp_mode" != "assistant" ] && [ "$cp_mode" != "reader" ]; then
        # This goal is anchored already, written before the claim, and its queue may be the other one:
        # a first init guesses world, and a world claim of an agent-queue goal is refused. The claim
        # knows the queue, and the held-goal check and the restore banner read it ().
        MIND_AGENT="$agent" bash "$CORE_ROOT/scripts/loop-state-save.sh" update --set "source=${SOURCE:-world}" \
            >/dev/null \
            || echo "[aspirations-claim] WARN: iteration-checkpoint source not updated for ${goal_id} (claim still succeeded)" >&2
    fi
    # --- in_flight / current_focus stamp () ----------------------
    # Folds the honor-system `team-state-in-flight.sh` step (documented in
    # coordination.md as "Phase 4 claim, before board post") into the claim
    # itself — the same treatment  gave the board announce below,
    # for the same reason: LLM-executed pseudocode drifts. VERIFIED 2026-07-26:
    # the setter had ZERO callers anywhere in the codebase (grep), so every
    # write depended on an LLM remembering the step — and execution was UNEVEN,
    # not uniformly absent. zeta stamped correctly at 19:14; foxtrot never did
    # (current_focus frozen 2h+ on an already-yielded goal across six claims).
    # An UNEVEN signal is worse for consumers than an absent one: a null
    # in_flight cannot be distinguished from "partner genuinely idle", so the
    # three readers below silently mis-answer instead of failing loud — the
    # aspirations-select partner-claim filter,
    # goal-pickup-coordination-check's partner-in_flight-GATED uncommitted-
    # collision probe (guard-741), and _cross_agent_attribution_filter's
    # "Source 1" concurrent-work timestamps.
    # Deliberately NOT gated on claimed_by (unlike the announce): an
    # agent-queue goal carries no world claim, but the agent is genuinely
    # working and the working tree is shared per-box, so partners still need
    # the liveness + uncommitted-ownership signal. FAIL-OPEN — a stamp failure
    # must never fail a claim that already committed in the daemon.
    MIND_AGENT="$agent" bash "$CORE_ROOT/scripts/team-state-in-flight.sh" \
        --agent "$agent" --goal-id "$goal_id" \
        --title "${title:-$goal_id}" --phase 4 \
        >/dev/null \
        || echo "[aspirations-claim] WARN: in_flight stamp failed for ${goal_id} (claim still succeeded)" >&2
    # stdout dropped, stderr DELIBERATELY NOT -- the same split, for the same
    # reason, as the checkpoint-init block ~25 lines above ().
    # The `||` alone can never report this leg: EVERY non-reducer path of
    # team-state-in-flight.sh ends `exit 0` (the reducer row is reducer-owned),
    # so on a worker Body the WARN branch is unreachable BY DESIGN -- and
    # `2>&1` then threw away the helper's own account of what it did. Three
    # distinct messages were silenced, and only ONE of them is routine:
    #   "SKIP stamp: non-reducer body ... in_flight is reducer-owned"  (routine)
    #   "body row written: <agent>.in_flight_bodies.<sid> -> <goal>"   (the
    #      worker's ONLY cross-Body visibility signal landing)
    #   "WARN: body row write failed for <agent>/<sid>"                (that
    #      write FAILING -- fail-open INSIDE this fail-open, so a worker's
    #      entire cross-Body visibility could vanish with no signal on ANY
    #      channel: rc 0, stdout empty, stderr discarded)
    # That last shape is guard-114's rc=0-refusal case exactly, and it is worse
    # than the absent signal the block comment above argues against, because
    # the three named readers cannot tell it from "partner genuinely idle".
    #
    # WHAT THIS DOES NOT FIX, stated so the next reader does not assume it did.
    # Measured 2026-09-03: all three readers named above now DO consume the
    # body-keyed row ( / ) — aspirations-select/SKILL.md
    # reads in_flight_bodies beside in_flight, goal-pickup-coordination-check
    # :1882 folds body rows into its candidates, _cross_agent_attribution_filter
    # :259 takes its Source-1 windows from them. So a worker Body is VISIBLE to
    # them. What none of them can still distinguish is a body-row write that
    # FAILED: the row is simply absent, byte-identical to "partner idle". This
    # change moves that failure from invisible-everywhere to visible AT THE
    # CLAIM; giving the consumers a distinguishing marker is a different change
    # (and must not manufacture a row nothing can clear — guard-2166).
    # --- claim-time diary breadcrumb () --------------------------
    # FOURTH instance of the same fold as the three blocks above, and the only
    # one that closes a claim-LOSS path rather than a drift path.
    #
    # stranded-claim-sweep's liveness predicate is "an execution-diary entry
    # exists after claimed_at". Every diary-append point in aspirations-execute
    # Phase 4 is CONDITIONAL (non-empty inbound signals / infra
    # SKIP / Gate D, which is OFF by default / a size-or-duration threshold / a
    # probe surprise), and the unconditional phase_start/phase_end markers are
    # written by iteration-close -- i.e. at CLOSE, after the window has already
    # elapsed. So the uncovered window is exactly claim -> first close phase,
    # which for a deep goal is the ENTIRE execution. Measured first-hand
    # 2026-08-18 (zeta): the sweep released  26 minutes into an
    # execution that had already opened AND merged a PR, verdict "stranded",
    # against a 5-minute stale threshold.
    #
    # THE ONE CLAIM-TIME WRITER THAT ALREADY EXISTED IS GATED THE WRONG WAY
    # AROUND, which is why the fix is a write rather than a threshold change:
    # scorer-verdict-gate.py emits its scorer_override entry only "on a
    # sanctioned deviation", so an agent that DEVIATES is protected while one
    # that takes the scorer's top pick -- the compliant and far more common
    # path -- writes nothing and is the exposed one. Measured on a fleet box
    # 2026-08-18: three claims in one session all carried --deviation and so all
    # had a claim-time entry; their claim->close gaps were 19m27s and 12m39s,
    # both far past the 5-minute threshold, i.e. each would have been releasable
    # without it.
    #
    # WHY HERE AND NOT IN THE SWEEP. The alternative (teach the sweep a second
    # liveness signal) means another fail-safe KEEP branch -- exactly the shape
    # guard-4000 warns about, since a KEEP that is right at 5 minutes is wrong at
    # 10 days and an early-return branch cannot tell them apart because it never
    # reads the age. Writing the breadcrumb makes the EXISTING predicate true by
    # construction and adds no branch to the decision tree. The sweep's
    # read-through-cache hazard (guard-3992) is already handled on its own side
    # by the store-of-record diary probe.
    #
    # UNCONDITIONAL BY PLACEMENT: this sits ABOVE the `[ -z "$claimed_by" ]`
    # early return below, so it fires on agent-queue claims too -- the same
    # reasoning the in_flight block states for itself. Moving it below that
    # return silently re-opens the gap for one entire queue.
    #
    # NOT refused on a worker Body, verified before being relied on: cmd_append
    # exits 0 without writing when _is_observer_session() is true, and a worker's
    # MIND_SID does differ from the reducer's -- but that predicate reads the
    # LOCAL agents/<agent>/session/running-session-id, which a worker never
    # writes, so the absent file yields False. Probed through the production
    # function on a fleet box rather than re-implemented (guard-4323).
    #
    # FAIL-OPEN like its three siblings: a breadcrumb failure must never fail a
    # claim that already committed in the daemon.
    # The content literal is CLAIM_BREADCRUMB_MARKER in stranded-claim-sweep.py,
    # which skips it when judging execution activity (2026-08-30: counting it
    # made every claim look live forever). Reword both ends together.
    #
    # THE CLAIMANT'S SESSION RIDES IN THE PAYLOAD (body_sid, ).
    # domain-suite-gate.py reads these breadcrumbs as each session's claim
    # timeline and keys them on body_sid, which execution-diary.py stamps only
    # for a worker Body; a reducer or assistant session's breadcrumbs named no
    # session, so its edits for other goals were charged to the next goal it
    # closed. Same value the claim request sends as sid= below.
    printf '{"entry_type":"observation","goal_id":"%s","body_sid":"%s","content":"claim-time liveness breadcrumb for %s (source=%s) - g-115-6677"}' \
        "$goal_id" "${MIND_SID:-}" "$goal_id" "${SOURCE:-world}" \
        | MIND_AGENT="$agent" bash "$CORE_ROOT/scripts/execution-diary.sh" append \
            >/dev/null 2>&1 \
        || echo "[aspirations-claim] WARN: claim-time diary breadcrumb failed for ${goal_id} (claim still succeeded)" >&2

    # --- progress stamp () --------------------------------------
    # FIFTH fold of the same kind: a claim is progress, and the stall probe's
    # idle-worker verdict reads it. Here rather than in a loop's pseudocode, for
    # the reason of the folds above: both orchestrators call this wrapper, and a
    # prose step covers only the loop that carries it. ABOVE the claimed_by
    # return like the breadcrumb, so an agent-queue claim counts too. The agent
    # is the CLAIMANT: a cross-agent claim runs under the owner's MIND_AGENT,
    # but this Body's session dir is its own agent's. FAIL-OPEN, and loud: the
    # claim already committed, and body_progress.py prints its own reason.
    # --goal () adds the goal to the Body's claim ledger in the same call,
    # which is what keeps a full capture lane from evicting this unit's unflagged
    # captures before the unit has a hand-off row: in flight, released with
    # progress, or completed, a claimed goal's captures are protected alike.
    # shellcheck disable=SC2086  # rt_python_launcher is intentionally word-split
    MIND_AGENT="$agent" $(rt_python_launcher) "$CORE_ROOT/scripts/body_progress.py" stamp claim --goal "$goal_id" \
        >/dev/null \
        || echo "[aspirations-claim] WARN: progress stamp failed for ${goal_id} (claim still succeeded)" >&2

    # ROLE RE-CHECK AT THE CLAIM BOUNDARY (). WORKER BODIES ONLY.
    #
    # The worker's select-time role gate (worker-loop Phase 1) judges the SCORED
    # ROW, and on a worker that row's executable_by_role is null for EVERY
    # candidate it can ever see: goal-selector sets
    # `_skip_reducer_only = (_role != ROLE_REDUCER)` and drops reducer-only rows
    # BEFORE emission, so that gate sits downstream of a filter which already
    # removed everything it could catch. MEASURED 2026-09-05 (alpha):
    # 1859/1859 emitted rows carried the key, 1859 null, and 0 of the 42 live
    # goals stamped `reducer` were in the pool (27 of them with no competing
    # explanation, against a control where 88% of comparable goals WERE present).
    # This response is therefore the ONLY surface on which a worker can observe
    # the declaration -- and it IS carried here: verified same-day, a real claim
    # response returned 25 keys vs 28 in the store record, the only three absent
    # being the query wrapper's own asp_id/goal_id/source (ZERO goal fields
    # dropped), which is the guard-4003 probe this check would be unsatisfiable
    # without.
    #
    # What it closes is a narrow but OBSERVED TOCTOU: a peer write at
    # 2026-09-05T02:38:25 stamped a goal `reducer` while it sat at RANK 1 in a
    # worker's pool, scored under the older null.
    #
    # A BASH GATE, NOT A PROSE STEP (guard-399): an "the LLM must check X at step
    # N" instruction has nothing that catches a skip, and worker-loop/SKILL.md is
    # on the hot-path size budget besides. Placed with the other post-claim
    # effects and ABOVE the `[ -z "$claimed_by" ]` early return, so it covers the
    # agent queue too.
    #
    # BODY_WM_PATH is the worker discriminator, verified rather than assumed:
    # bash-agent-inject.py injects it only for a bound session holding a forked
    # body-WM-file, from INSIDE the sid-mismatch guard, so a reducer cannot reach
    # it whatever its WM state. Unset on the reducer -> this block never runs.
    #
    # FAIL-OPEN like its siblings: only an explicit `reducer-only` warns. An
    # unreadable response, a launcher fault, or an unrecognised value all stay
    # silent -- the corpus is ~100% unstamped, so a fail-closed default here
    # would shout on nearly every claim a worker legitimately makes.
    # WARNS, does not release: unclaiming behind the caller's back would make a
    # claim's success depend on a check the caller never asked for. The action is
    # named in the message instead.
    if [ -n "${BODY_WM_PATH:-}" ]; then
        # shellcheck disable=SC2086  # rt_python_launcher is intentionally word-split
        _role_verdict="$(printf '%s' "$response" \
            | $(rt_python_launcher) "$CORE_ROOT/scripts/worker_execute.py" \
                claim-role-recheck --claim-file - 2>/dev/null)" || true
        if [ "${_role_verdict:-}" = "reducer-only" ]; then
            echo "[aspirations-claim] ROLE REFUSAL: ${goal_id} declares executable_by_role='reducer' on the record you were just handed -- a WORKER must not execute it. It was stamped AFTER it was scored (the selector hides reducer rows from a worker, so Phase 1 saw null). RELEASE it and take the next candidate: bash core/scripts/aspirations-release.sh ${goal_id} --source \"\${SOURCE:-world}\" --reason \"executable_by_role is reducer\" --reason-kind role. (g-306-449, g-375-110)" >&2
        fi
        unset _role_verdict
    fi

    # ── READ-SURFACE BANNER () ────────────────────────────────────
    # STDERR, never stdout: this script's stdout is the goal JSON that every
    # caller parses (worker-loop Phase 2.9, aspirations-execute). A human banner
    # on stdout would corrupt the payload for all of them — guard-3189/guard-1963
    # (banner on stderr, machine payload on stdout).
    #
    # SIZE-GATED, NOT PRESENCE-GATED, and that distinction is measured rather
    # than assumed. The presence predicate was censused over 2,403 open goals
    # (alpha 2026-09-07): progress_note OR outcome_note non-empty fires on
    # 715 (29.75%), while the combined read surface exceeds the ~25k-token read
    # cap on 16 (0.67%). Those two populations need OPPOSITE actions from the
    # claimer — read the 3.2 KB note, versus budget-or-leave the 304 KB one —
    # and one flag cannot express both, so the MESSAGE is size-dependent.
    # progress_note distribution: median 3,269 B, p90 13,263 B, max 303,820 B.
    #
    # The threshold is BYTES because the read cap is TOKENS and this corpus
    # measures ~2.5 B/token (id-dense: goal ids, shas, timestamps) — NOT the
    # ~4 B/token prose figure in self.md, which understates tokens ~1.6x here.
    # Combined, not progress_note alone: on 2 of the top 12 the DESCRIPTION
    # dominates, and description is the field a claimer is already told to read.
    #
    # RELEASE-HISTORY LINE (), same block, same stderr: the goal's
    # release_negatives (count, kind mix, newest entry) reaches the claimer here
    # instead of staying a field it has to think to read (guard-6100). SURFACED,
    # NOT SCORED: put-backs are mostly installments, not futility, so a count-keyed
    # penalty would demote work in progress. Measurements and the decision:
    # Rationale (WHY surface, not score): core/config/rationale/worker-claim-outcome-note-read.md
    #
    # The block below sits inside a double-quoted bash string: NO double quote,
    # dollar sign, backtick or backslash may appear in it. One of them truncates
    # the code silently, with exit 0 and empty output (rb-3607). The test pins this.
    printf '%s' "$response" | $(rt_python_launcher) -c "
import json, sys
try:
    resp, _ = json.JSONDecoder().raw_decode(sys.stdin.read())
    g = resp.get('goal') or {}
except Exception:
    sys.exit(0)                      # fail-open: never block a claim on this
if not isinstance(g, dict):
    sys.exit(0)
FIELDS = ('description', 'progress_note', 'outcome_note')
sizes = {f: len((g.get(f) or '').encode('utf-8', 'replace')) for f in FIELDS}
vsize = len(json.dumps(g.get('verification') or {}, separators=(',', ':'), ensure_ascii=False).encode('utf-8', 'replace'))
total = sum(sizes.values()) + vsize      # the verification block rides the claim response too ()
notes = sizes['progress_note'] + sizes['outcome_note']
CAP = 62500                          # ~25k tokens at 2.5 B/tok, measured
gid = g.get('goal_id') or g.get('id') or '?'
def kb(n): return '%.1f KB' % (n / 1024.0)
if total >= CAP:
    print('[aspirations-claim] READ-SURFACE OVER CAP (g-115-8461): %s carries %s across description+notes+verification (~%dk tokens at 2.5 B/tok) and CANNOT be read whole in one context.'
          % (gid, kb(total), round(total / 2500.0)), file=sys.stderr)
    print('    description %s | progress_note %s | outcome_note %s | verification %s'
          % (kb(sizes['description']), kb(sizes['progress_note']), kb(sizes['outcome_note']), kb(vsize)), file=sys.stderr)
    if vsize * 4 >= total:
        print('    verification is %d%% of it: stored waits ride every claim and run at every selection; a stamped one a claim has crossed is retired at release or close, an unstamped pile is cleaned with goal-precondition-set.sh --retire-id (g-353-13715).'
              % round(100.0 * vsize / total), file=sys.stderr)
    print('    Budget for it or RELEASE IT UNSTARTED now — deciding after you have read half is the expensive order. Notes are APPEND-ORDERED: the corrective block is at the END (guard-2043).', file=sys.stderr)
elif notes > 0:
    print('[aspirations-claim] READ THESE BEFORE ANALYSING (g-115-8461, guard-4576/guard-4499): %s carries progress_note %s, outcome_note %s. Prior work hides there — an empty outcome_note is NOT an untouched goal.'
          % (gid, kb(sizes['progress_note']), kb(sizes['outcome_note'])), file=sys.stderr)
try:
    rn = g.get('release_negatives')
    rn = [e for e in rn if isinstance(e, dict)] if isinstance(rn, list) else []
    if rn:
        import collections, datetime
        n = len(rn)
        mix = ', '.join('%s %d' % (k, c) for k, c in collections.Counter((e.get('kind') or 'untyped') for e in rn).most_common())
        last = max(rn, key=lambda e: str(e.get('at') or ''))
        ago = ''
        try:
            t = datetime.datetime.fromisoformat(str(last.get('at'))[:19])
            hrs = (datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - t).total_seconds() / 3600.0
            ago = ' %.1f h ago' % hrs if hrs < 48 else ' %d d ago' % round(hrs / 24.0)
        except Exception:
            pass
        why = ' '.join(str(last.get('reason') or '').split())[:160]
        print('[aspirations-claim] PUT BACK %d%s TIME(S) (g-374-85, guard-6100): %s | %d agent(s), %d box(es). Newest: %s@%s kind=%s%s: %s'
              % (n, '+' if n >= 20 else '', mix, len(set(str(e.get('agent')) for e in rn)), len(set(str(e.get('box')) for e in rn)),
                 last.get('agent') or '?', last.get('box') or '?', last.get('kind') or 'untyped', ago, why or '(no reason recorded)'), file=sys.stderr)
        print('    Each entry in release_negatives is what an earlier Body read when it let go, not a rule: re-derive a reason before you act on it (g-378-18833).', file=sys.stderr)
        if n >= 3:
            print('    A count of 3 or more is a diagnosis, not a verdict (rb-11593): name the surface its outcomes are measured on and whether your lane reaches it, before spending a pass.', file=sys.stderr)
except Exception:
    pass                             # fail-open: a banner must never cost a claim
" || true
    # ── UNSEEN-EVENT NOTICE () ───────────────────────────────────
    # A wait on an event ends on time when the event does not come, so this goal may be here
    # with its event still ahead. The helper looks once more and says so, and says to find who
    # must act. STDERR and FAIL-OPEN, like the banner above; a response that names neither
    # mark costs no process.
    case "$response" in
        *'"net_at"'*|*precondition_unmet:*)
            # shellcheck disable=SC2086  # rt_python_launcher is intentionally word-split
            printf '%s' "$response" \
                | MIND_AGENT="$agent" $(rt_python_launcher) "$CORE_ROOT/scripts/predicate.py" --unseen-events \
                    >&2 || true ;;
    esac
    # ── BOARD-REPLY BANNER () ────────────────────────────────────
    # A reply to an ask this goal names can land between the main loop's triage
    # passes, and a worker never reads the board:  was scoped without the
    # per-batch word posted 96 s before its claim (both of that peer's replies
    # were receipted 24 min after they were posted). Nothing else joins a board
    # reply to the goal waiting on it (rb-7940). The engine reads the board only
    # when the record names an ask of THIS agent's by full id, so a goal that
    # names none costs one process and no daemon call.
    # STDERR, for the reason the banner above is. FAIL-OPEN: the claim landed.
    printf '%s' "$response" \
        | MIND_AGENT="$agent" bash "$CORE_ROOT/scripts/board-triage.sh" claim-replies --goal-file - \
            >&2 || true
    # ── LANE-TRACE ADVISORY () ───────────────────────────────────
    # The PM-first rule owes the board a trace BEFORE a claim that falls outside the
    # lanes the standing strategic_focus boosts. The order was honor-system and slipped
    # twice in a row, so this prints ONE advisory line and never refuses: a refusal at
    # the claim stalls the loop, so it measures first. The helper is silent for an agent
    # whose own self.md does not carry the rule, for a claim inside a boosted lane, and
    # when a trace naming the goal already stands; it prints a WARN, not nothing, when a
    # source it needs is unreadable. A worker Body follows the scorer's pool and the rule
    # is the loop seat's, so it is skipped here too and spawns nothing. STDERR, like the
    # banners above. FAIL-OPEN: the claim landed.
    if [ -z "${BODY_WM_PATH:-}" ] && [ -f "$CORE_ROOT/scripts/lane-trace.sh" ]; then
        printf '%s' "$response" \
            | MIND_AGENT="$agent" bash "$CORE_ROOT/scripts/lane-trace.sh" --advisory --goal-file - \
                >&2 || true
    fi
    # Skip when the response carried no claimed_by. READ THE NEXT SENTENCE BEFORE
    # RELYING ON THIS: the guard no longer separates agent-queue from world-queue
    # claims. It was written when claim() answered agent-queue goals 400 and only
    # world claims stamped claimed_by; since  claim() honors
    # &source=agent and stamps claimed_by on BOTH paths (aspirations_write.py
    # claim(), unconditional), so this predicate is now effectively always false
    # and agent-queue claims DO announce on the coordination board. Nothing edited
    # this line — its MEANING changed underneath it when the value it tests
    # changed. Whether announcing a private-queue claim is desirable is an OPEN
    # decision ( re-check): skipping it was justified as noise control on
    # a single-agent queue, which is still arguable, but that is a behavior change
    # and was deliberately not made here. Verified, not inferred ().
    [ -z "${claimed_by:-}" ] && return 0
    printf '%s' "Claiming ${goal_id}: ${title}" \
        | MIND_AGENT="$agent" bash "$CORE_ROOT/scripts/board-post.sh" \
            --channel coordination --type claim --tags "claim,${goal_id},${agent}" \
            >/dev/null 2>&1 \
        || echo "[aspirations-claim] WARN: claim-announce board post failed for ${goal_id} (claim still succeeded)" >&2
    return 0
}

QUERY="id=${GOAL_ID}&agent=${AGENT}"
# Session identity on the claim ( slice 1, ADDITIVE — records only,
# changes NO refusal behavior). Claims are identified by AGENT NAME alone, so
# two sessions of the SAME agent both "succeed" and neither is warned (observed
# live 2026-07-25: two sessions of one agent held the same world goal 16min
# apart; the second was one write away from creating duplicate credentials in an
# external service). Nothing session-scoped was even TRANSMITTED, so the
# endpoint could not tell them apart in principle. MIND_SID is injected into every Bash call by
# bash-agent-inject.py. Best-effort: an empty value is simply omitted, so a
# caller without it behaves exactly as before. Deliberately SID-only — this
# script does a skinny PROJECT_ROOT resolve and does NOT source _paths.sh (see
# the header), so reading the runner-token file would need a 6th inlined
# AGENTS_PARENT_DIR copy (CLAUDE.md tracks 5). If SID reuse across windows
# (--continue / --resume) later proves to matter here, add runner-token via the
# daemon side, which already has ctx.paths, rather than inlining a path here.
if [ -n "${MIND_SID:-}" ]; then
    QUERY="${QUERY}&sid=$(rt_url_encode "$MIND_SID")"
fi
if [ -n "$CROSS_LANE" ]; then
    ENCODED_CL="$(rt_url_encode "$CROSS_LANE")"
    QUERY="${QUERY}&cross_lane=${ENCODED_CL}"
fi
# Lane-pin override (). Omitted when empty, so a caller that never
# passes it sends a byte-identical request to what a pre-change daemon receives.
if [ -n "${OVERRIDE_LANE_PIN:-}" ]; then
    QUERY="${QUERY}&override_lane_pin=$(rt_url_encode "${OVERRIDE_LANE_PIN}")"
fi
if [ -n "${ALLOW_EARLY:-}" ]; then
    QUERY="${QUERY}&allow_early=$(rt_url_encode "${ALLOW_EARLY}")"
fi
if [ -n "${ALLOW_DEFERRED:-}" ]; then
    QUERY="${QUERY}&allow_deferred=$(rt_url_encode "${ALLOW_DEFERRED}")"
fi
# : forward the queue selector. Omitted when empty so the endpoint's
# "world" default applies and no existing caller changes behavior. Sending
# `&source=world` explicitly would also be harmless, but omitting keeps the
# request shape identical to what a pre-change daemon receives — which matters
# during the window between this commit and the daemon recycle.
if [ -n "${SOURCE:-}" ]; then
    QUERY="${QUERY}&source=$(rt_url_encode "${SOURCE}")"
fi
#  Unit 3: forward the start request. Omitted when absent, so a caller
# that never passes --start sends the request it always sent.
if [ -n "${START:-}" ]; then
    QUERY="${QUERY}&start=true"
fi

# ── WORKER PULL AT THE CLAIM () ──────────────────────────────────────
# A BASH GATE, NOT A PROSE STEP (guard-399). The worker loop's Phase -0.3 pull
# is a step the model runs, and it gets skipped: measured 2026-09-28, one worker
# Body claimed a goal on a checkout 316 commits behind (its iteration-push.log
# had no loop-driven run for 6 h, only cron ticks, which refuse a dirty tree)
# and another ran a 9 h unit on the same stale code. Every unit passes through
# this claim, BEFORE its goal executes, so pulling here is the unit boundary
# the design already allows (rb-11769): never a merge under an executing goal.
# Workers only (BODY_WM_PATH, the same discriminator as the role recheck above);
# the reducer pulls and pushes through its own loop. Fail-soft: iteration-push
# exits 0 without --strict and `|| true` covers the rest, so a pull that cannot
# run leaves the claim exactly as it was.
# HELD, NOT PRINTED (). The pull's output, stdout and stderr in the
# order written, waits in _CLAIM_HELD_ERR and reaches stderr only after the
# post-claim effects have run (see "OUTPUT AFTER EFFECTS" at the claim call).
# Printed live, it could fill a reader's budget before the claim, and a reader
# that closed the pipe mid-pull would kill the merge itself with SIGPIPE.
_CLAIM_HELD_ERR=""
if [ -n "${BODY_WM_PATH:-}" ]; then
    _claim_pre_pull="$(rt_on_disk_sha 2>/dev/null)" || _claim_pre_pull=""
    # BOUNDED, NEVER KILLED (). A pull can outlive claim-top's 600 s cap
    # (983 s measured on one box), and killing git part-way through a merge can
    # leave a half-written tree. So the pull runs detached, writing to files in
    # the git dir, and the claim waits CLAIM_PULL_WAIT_S for it. Still running
    # then: the claim is refused, the pull goes on, and the next claim waits on
    # that pull instead of starting a second one (one that finished up to 30 min
    # ago counts as that claim's pull). One running over an hour is not waited
    # for: the claim goes ahead and says so.
    _claim_pull="$(git -C "$CORE_ROOT" rev-parse --absolute-git-dir 2>/dev/null || printf '%s' "$CORE_ROOT")/claim-pull"
    _claim_now="$(date +%s)" _claim_pid="" _claim_since=0 _claim_sha="" _claim_do=start
    if [ -f "$_claim_pull.pid" ]; then
        read -r _claim_pid _claim_since _claim_sha <"$_claim_pull.pid" || true
    fi
    if [ -n "$_claim_pid" ] && [ -f "$_claim_pull.rc" ]; then
        if [ $((_claim_now - $(date -r "$_claim_pull.rc" +%s))) -lt 1800 ]; then _claim_do=wait; fi
    elif [ -n "$_claim_pid" ] && kill -0 "$_claim_pid" 2>/dev/null; then
        _claim_do=wait
        if [ $((_claim_now - _claim_since)) -ge 3600 ]; then _claim_do=skip; fi
    fi
    if [ "$_claim_do" = start ]; then
        rm -f "$_claim_pull.pid" "$_claim_pull.log" "$_claim_pull.rc"
        (trap '' HUP; set +e; bash "$CORE_ROOT/scripts/iteration-push.sh" --no-push; echo "$?" >"$_claim_pull.rc") >"$_claim_pull.log" 2>&1 </dev/null &
        _claim_pid=$! _claim_since=$_claim_now _claim_sha="$_claim_pre_pull" _claim_do=wait
        echo "$_claim_pid $_claim_since $_claim_sha" >"$_claim_pull.pid"
    fi
    if [ "$_claim_do" = wait ]; then
        _claim_t0=$SECONDS
        while [ ! -f "$_claim_pull.rc" ] && kill -0 "$_claim_pid" 2>/dev/null; do
            if [ $((SECONDS - _claim_t0)) -ge "${CLAIM_PULL_WAIT_S:-300}" ]; then
                echo "{\"error\": \"claim_pull_running\", \"detail\": \"the pre-claim pull is still running after $((_claim_now - _claim_since + SECONDS - _claim_t0))s (pid $_claim_pid, output $_claim_pull.log); nothing was claimed and the pull was not stopped. Claim again: that claim waits on this pull.\"}" >&2
                exit 1
            fi
            sleep 0.2
        done
        _CLAIM_HELD_ERR="$(cat "$_claim_pull.log" 2>/dev/null)" || _CLAIM_HELD_ERR=""
        _claim_pre_pull="${_claim_sha:-$_claim_pre_pull}"
        rm -f "$_claim_pull.pid" "$_claim_pull.log" "$_claim_pull.rc"
    else
        _CLAIM_HELD_ERR="[aspirations-claim] a pre-claim pull has run over an hour (pid $_claim_pid, output $_claim_pull.log); claiming without waiting for it"
    fi
    # WAIT OUT THE RESTART THE PULL STARTED. A pull that merges daemon code has the
    # post-merge hook restart the daemon in the background, and a claim POSTed into that
    # restart's drain gets an empty reply that rt_call never sends again (WRITE OUTCOME
    # UNKNOWN), so the claim fails. Measured 2026-11-21 over 48 h on the ten worker Bodies:
    # 4 of the 12 claims whose own pull merged daemon code failed that way, and no other
    # claim did. The question is the hook's own (mind-api-code-changed.sh, BASE = the
    # pre-pull HEAD). Bounded by CLAIM_RESTART_WAIT_S; on a timeout the claim goes as before.
    _claim_post_pull="$(rt_on_disk_sha 2>/dev/null)" || _claim_post_pull=""
    if [ -n "$_claim_pre_pull" ] && [ -n "$_claim_post_pull" ] \
        && [ "$_claim_post_pull" != "$_claim_pre_pull" ] \
        && bash "$CORE_ROOT/scripts/mind-api-code-changed.sh" "$_claim_pre_pull" >/dev/null 2>&1; then
        _claim_t0=$SECONDS
        _claim_fresh=""
        while [ $((SECONDS - _claim_t0)) -lt "${CLAIM_RESTART_WAIT_S:-60}" ]; do
            if rt_daemon_is_fresh; then _claim_fresh=1; break; fi
            sleep 1
        done
        if [ -n "$_claim_fresh" ]; then
            _claim_waited="the claim waited $((SECONDS - _claim_t0))s for the restarted daemon"
        else
            _claim_waited="the daemon did not serve the new HEAD within ${CLAIM_RESTART_WAIT_S:-60}s, so the claim was sent anyway"
        fi
        _CLAIM_HELD_ERR="${_CLAIM_HELD_ERR:+$_CLAIM_HELD_ERR$'\n'}[aspirations-claim] the pull merged daemon code; ${_claim_waited}"
    fi
fi

# : an alarm about the store code this box serves stands until the service starts from a clean checkout.
_store_alarm="${RUNTIME_DIR:-$PROJECT_ROOT/mind_api/state}/store-code-alarm.txt"
[ ! -f "$_store_alarm" ] || cat "$_store_alarm" >&2

rc=0
RESPONSE="$(rt_call POST /v1/aspirations/claim --query "$QUERY" 2>&1)" || rc=$?
# : rt_call buffers the reply and prints it LAST (since ce44c5c2e5,
# 2026-07-18;  kept the order), so the `[runtime]` lines it prints for a
# stale daemon reach this 2>&1 capture BEFORE the body. Every parser
# of RESPONSE below, _post_claim_effects included, tolerates only TRAILING residue
# (), so a claim that LANDED exited 1 before its post-claim effects ran.
# Pass everything ahead of the first line opening with `{` through to stderr
# unchanged, and keep the body. The lines are held with the pull's output
# (), so they still print ahead of the body.
if [ "${RESPONSE:0:1}" != "{" ] && [[ "$RESPONSE" == *$'\n{'* ]]; then
    _CLAIM_HELD_ERR="${_CLAIM_HELD_ERR:+$_CLAIM_HELD_ERR$'\n'}${RESPONSE%%$'\n{'*}"
    RESPONSE="{${RESPONSE#*$'\n{'}"
fi

# ── OUTPUT AFTER EFFECTS () ─────────────────────────────────────────
# A claim that landed must finish its post-claim effects (checkpoint anchor,
# Body row, claim-time diary breadcrumb, board announce) however its caller
# reads the output, and callers pipe this script. Measured 2026-10-05 on the
# worker Bodies: 2 of 38 claims in 24 h committed with no Body row, both piped
# through head with stderr merged, and the sync tick then integrated 19 times
# (05:31 to 17:11) under one of them, because tick_claim_probe.py read the
# missing row as no claim. The mechanism, reproduced in a sandbox but not traced
# on a Body: under set -euo pipefail the first write after the reader closes the
# pipe kills the script (SIGPIPE, or a BrokenPipeError in the JSON print), and
# every write used to come BEFORE the effects. So nothing reaches the caller
# until the effects have run. (One narrow exception: on the autospawn retry,
# rt_call's own stderr still streams, and it prints there only when the daemon
# it just spawned is already stale.) Their output is captured, and _claim_emit then
# prints the held pull and runtime lines, the goal JSON and the effects' output,
# in the order they always printed. A closed pipe can still end the script
# there, but only after the effects, so all it cuts short is output nobody is
# reading. As before, the exit code is 0 only when the goal JSON was delivered.
_claim_flush_held() {
    if [ -n "$_CLAIM_HELD_ERR" ]; then
        printf '%s\n' "$_CLAIM_HELD_ERR" >&2
    fi
    _CLAIM_HELD_ERR=""
}

# _claim_verdict_line <response> (): on a worker Body, one short line on
# stderr that says the claim landed, printed FIRST. A worker Body's harness shows only
# the first 2,000 characters of a command output past 30,000 and saves the rest to a
# file. A claim prints the held pull output, then the whole goal record, and the
# caller's own rc echo comes last, so on a large record nothing in that preview says
# whether the claim landed. Measured 2026-11-18 over 24 h on ten worker Bodies: 25 of
# 86 claim outputs were cut that way, and after 10 of them the Body acted without the
# result (5 re-claims, 3 releases, 2 claims of another goal that left the first one
# held). Stdout stays the goal JSON alone; a refusal never reaches this line.
_claim_verdict_line() {
    # shellcheck disable=SC2086
    printf '%s' "$1" | CLAIM_SID="${MIND_SID:-}" $(rt_python_launcher) -c "
import json, os, sys
try:
    resp, _ = json.JSONDecoder().raw_decode(sys.stdin.read())
except ValueError:
    sys.exit(0)
goal = resp.get('goal') if isinstance(resp, dict) else None
if not isinstance(goal, dict) or not goal.get('id'):
    sys.exit(0)
sid = os.environ.get('CLAIM_SID', '')
holder = goal.get('executed_by_sid') or goal.get('claimed_by_sid') or ''
if not sid:
    whose = ', not compared with this session (MIND_SID is unset)'
elif holder == sid:
    whose = ' for this session'
else:
    whose = \", but its executed_by_sid is not this session's\"
status = goal.get('status')
print('[aspirations-claim] CLAIMED ' + str(goal['id']) + whose
      + ('' if status is None else ' (status ' + str(status) + ')')
      + '. The full goal record follows.', file=sys.stderr)
"
}

# _claim_role_line <response> (): on a worker Body, when the role check cannot
# judge the goal (undetermined: no skill, or one the table does not map), one line printed
# second that names the reducer-only work and says nothing else is a role reason. Measured
# 2026-11-18 over 24 h: all 79 worker claims read undetermined, and 8 of the 10 claims on two
# Bodies ended in a role release citing a missing skill, role field or one-unit line, which
# hides the goal from every worker for 24 h; a worker closed one of those goals that day.
_claim_role_line() {
    local word
    # shellcheck disable=SC2086
    word="$(printf '%s' "$1" | $(rt_python_launcher) "$CORE_ROOT/scripts/worker_execute.py" \
        claim-role-recheck --claim-file - 2>/dev/null)" || true
    [ "$word" = "undetermined" ] || return 0
    echo "[aspirations-claim] ROLE: the role check cannot judge this goal, so the call is yours, and it is a worker's goal unless doing it needs one of: encoding to the tree, reasoning bank or guardrails (store-write); resolving a hypothesis (hypothesis); draining a capture lane (capture-drain); consuming worker refs (worker-refs); pushing this Mind repository's own main (push-main); writing the agent-wide working-memory.yaml (agent-memory). Then release it with --reason-kind role --role-act <the word in brackets>; a role release that names none is recorded as other. Nothing else is a role reason: not a missing skill, executable_by_role or one-unit line, not a review, merge or wait, not another lane's name. If it cannot run now, release it with --reason-kind not-due or other, never role. (g-115-15118, g-378-18833)" >&2
}

# _claim_slot_line <response> (): a goal whose text reads as an order to write
# another Body's worker-ref slot gets one warning on stderr, early, so a cut output still
# shows it. Measured once: a Body pushed onto a live peer's slot and wedged that peer.
# Advisory and fail-open: the goal may be sound work with one bad sentence.
_claim_slot_line() {
    [ -f "$CORE_ROOT/scripts/slot_write_directive.py" ] || return 0
    # shellcheck disable=SC2086  # rt_python_launcher is intentionally word-split
    printf '%s' "$1" | $(rt_python_launcher) "$CORE_ROOT/scripts/slot_write_directive.py" claim --claim-file - || true
}

# _claim_emit <response> <captured effects output>: both success paths write
# to the caller through it, and only after _post_claim_effects has run.
_claim_emit() {
    local json_rc=0
    if [ -n "${BODY_WM_PATH:-}" ]; then  # worker Bodies only ()
        _claim_verdict_line "$1" || true
        _claim_role_line "$1" || true
    fi
    _claim_slot_line "$1" || true
    _claim_flush_held || true
    # shellcheck disable=SC2086
    printf '%s' "$1" | CLAIM_START_REQUESTED="${START:-}" $(rt_python_launcher) -c "
import json, os, sys
#  fix: raw_decode tolerates stale-daemon stderr-leakage appended
# after the JSON body (rt_call 2>&1 merges streams). Re-emit residual to
# stderr to preserve daemon-staleness warning visibility.
_src = sys.stdin.read()
resp, _idx = json.JSONDecoder().raw_decode(_src)
_residual = _src[_idx:].strip()
if _residual:
    print(_residual, file=sys.stderr)
# On Windows a text stream turns every newline into CR LF; stdout is the goal JSON and stays LF ().
sys.stdout.reconfigure(newline='\n')
goal = resp.get('goal')
if goal is not None:
    print(json.dumps(goal, indent=2, ensure_ascii=False))
#  Unit 3: a caller that passed --start reads its fate here. Applied and
# already-started are silent; anything else is said once on stderr. The claim
# stands and NO second write is made: falling back to the old status write would
# hide the version skew this line exists to show.
if os.environ.get('CLAIM_START_REQUESTED') == '1':
    _start = resp.get('start')
    if _start not in ('applied', 'already-in-progress'):
        _why = str(_start) if _start else 'the daemon sent no start answer, so it predates --start'
        print('[aspirations-claim] ADVISORY: --start was not applied (' + _why + '); the claim stands and the goal keeps its status.', file=sys.stderr)
# : advisories the daemon returned with a claim that landed, such as the
# independent-read gate's text flag. Said on stderr; stdout stays the goal JSON.
for _w in resp.get('warnings') or ():
    print('[aspirations-claim] ADVISORY: ' + str(_w), file=sys.stderr)
" || json_rc=$?
    if [ -n "$2" ]; then
        printf '%s\n' "$2" >&2 || true
    fi
    # FORGED-SKILL MENU AT THE CLAIM (). Phase 4's unconditional surface step is a
    # pseudocode line, and a post-compaction resume went from selection straight into Phase 4
    # twice and hand-rolled a product merge the forged skills cover. The claim is the one step
    # that always runs as a script, so the whole registry is printed here, names only and on
    # STDERR (stdout stays the goal JSON). Printed only when the claim landed; no matcher
    # (); fail-open: a menu must never change a claim's exit code.
    $(rt_python_launcher) "$CORE_ROOT/scripts/forged-skill-surface.py" --names >&2 2>/dev/null || true
    return "$json_rc"
}

# A refusal or failure prints what was held first, as it did before, and a
# failed write here never replaces the exit code the case below reports.
if [ "$rc" != "0" ]; then
    _claim_flush_held || true
fi

case $rc in
    0)
        _effects_out="$(_post_claim_effects "$GOAL_ID" "$AGENT" "$RESPONSE" 2>&1)" || true
        _claim_emit "$RESPONSE" "$_effects_out" || rc=$?
        exit "$rc";;
    2)
        # T2.2: parity with CLI cmd_claim exit code. cross_lane_refused -> exit 2.
        # lane_pin_refused joins it (): same class — a routing-POLICY
        # refusal with a documented override — not a malformed-request error.
        if echo "$RESPONSE" | grep -qE '"(cross_lane_refused|lane_pin_refused)"'; then
            printf '%s\n' "$RESPONSE" >&2
            exit 2
        fi
        printf '%s\n' "$RESPONSE" >&2
        exit 1;;
    3)
        # DAEMON-ONLY (2026-05-14 cutover): no Python CLI fallback. Try one
        # auto-spawn, then fail loud. See .claude/rules/no-python-cli-fallback.md.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/aspirations/claim --query "$QUERY")" || rc=$?
            if [ "$rc" = "0" ]; then
                _effects_out="$(_post_claim_effects "$GOAL_ID" "$AGENT" "$RESPONSE" 2>&1)" || true
                _claim_emit "$RESPONSE" "$_effects_out" || rc=$?
                exit "$rc"
            fi
        fi
        rt_no_daemon_error "aspirations-claim.sh";;
    *)
        exit $rc;;
esac
