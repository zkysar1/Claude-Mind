#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# stop-hook-analyze.sh
#
# Scans core/logs/stop-hook.log for recent consecutive BLOCKs per agent/session.
# When a session has >= STALL_THRESHOLD BLOCKs within STALL_WINDOW_SEC
# without an intervening ALLOW, appends a warning entry to
# <agent>/session/loop-stall-warnings.jsonl. Aspirations-precheck Phase 0.5a
# (or a downstream consumer) reads that file to feed reflection.
#
# Intended usage: recurring goal (, interval_hours: 2.67) OR direct
# invocation during debugging. Idempotent — repeated runs may append duplicate entries
# for the same stall streak; consumers dedupe by (sid, first_block_ts).
#
# Parameters (env overrides):
#   STALL_THRESHOLD  (default: 3)    consecutive BLOCKs
#   STALL_WINDOW_SEC (default: 300)  window in seconds
#   LOG_PATH         (default: $PROJECT_ROOT/core/logs/stop-hook.log;
#                              falls back to legacy $PROJECT_ROOT/.stop-hook-log
#                              if new path absent and legacy still present)
#
# Flags:
#   --and-file   After writing warnings, invoke stall-goal-filer.sh for each
#                agent that received a new warning. Closes the observability-
#                to-backlog gap in one call. Off by default so the analyzer
#                stays single-responsibility when used alone.
#   --dry-run    Write nothing. A warning this run would append prints
#                "[dry-run] would write warning ..." and a WOULD_WRITE_AGENT:
#                marker instead, and --and-file hands --dry-run to the filer.
#                Lets a work-present gate ask whether a run has anything to do
#                without doing it (recurring-review-20261204, Phase 2).

set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"

AND_FILE=false
DRY_RUN=false
for arg in "$@"; do
    case "$arg" in
        --and-file) AND_FILE=true ;;
        --dry-run) DRY_RUN=true ;;
        *) echo "stop-hook-analyze: unknown flag: $arg" >&2; exit 2 ;;
    esac
done

STALL_THRESHOLD="${STALL_THRESHOLD:-3}"
STALL_WINDOW_SEC="${STALL_WINDOW_SEC:-300}"
# 2026-05-19 (plan v1 step 0.15): default path moved to core/logs/. Legacy
# PROJECT_ROOT path checked as fallback so stragglers still surface until
# Phase 1.5 archives + deletes them.
DEFAULT_LOG_PATH="$PROJECT_ROOT/core/logs/stop-hook.log"
LEGACY_LOG_PATH="$PROJECT_ROOT/.stop-hook-log"
if [ -z "${LOG_PATH:-}" ]; then
    if [ -f "$DEFAULT_LOG_PATH" ]; then
        LOG_PATH="$DEFAULT_LOG_PATH"
    elif [ -f "$LEGACY_LOG_PATH" ]; then
        LOG_PATH="$LEGACY_LOG_PATH"
    else
        LOG_PATH="$DEFAULT_LOG_PATH"
    fi
fi

if [ ! -f "$LOG_PATH" ]; then
    echo "stop-hook-analyze: no log at $LOG_PATH" >&2
    exit 0
fi

# Capture Python output so --and-file can parse WROTE_AGENT markers afterwards.
# We print the captured output verbatim after the heredoc so the user-visible
# stream is identical to pre-flag behavior.
ANALYZE_OUT=$(AGENTS_PARENT_DIR="$AGENTS_PARENT_DIR" SHA_DRY_RUN="$DRY_RUN" \
  python3 - "$LOG_PATH" "$STALL_THRESHOLD" "$STALL_WINDOW_SEC" "$PROJECT_ROOT" "$WORLD_DIR" <<'PY'
import sys, re, json, os
from datetime import datetime, timedelta

log_path, thr_s, win_s, proj_root, world_dir = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], sys.argv[5]
dry_run = os.environ.get("SHA_DRY_RUN") == "true"  # --dry-run: report a would-be append, never make it
# Field tolerance here is load-bearing, not defensive padding. stop-hook.sh has
# TWO BLOCK writers with DIFFERENT shapes: the main path emits
# `BLOCK sid=... agent=... runner_token=...` and the worker-net gate (added
# 2026-08-04 by ) emits `BLOCK gate=worker-net sid=... agent=...`
# (:484 and :388 as of 2026-08-10 — cites drift; grep `BLOCK ` in stop-hook.sh).
# A pattern requiring `sid=` immediately after `BLOCK` matched zero of the latter
# — measured on a fleet box 2026-08-06: 3 BLOCK rows in the log, 0 matched, while a
# synthetic old-format row matched fine. That blindness is one-directional and
# therefore worse than a plain parse miss: pat_allow below tolerates intervening
# fields, so a worker-net ALLOW could CLEAR a streak that worker-net BLOCKs could
# never BUILD, and the analyzer kept printing "no loop stalls detected" — byte-
# identical to its healthy-fleet output. It ran 2 days unnoticed.
#
#  widened the one-optional-`gate=`-field special case to arbitrary
# intervening fields, because the writer side is under active development (the
# worker-net gate broke this consumer within 2 days of being added) and ANY
# second, third, or differently-named field restored the same asymmetry.
# `(?:\S+ )*?` consumes WHOLE space-separated fields. That is deliberately NOT
# pat_allow's `.*?`: a lazy `.*?` can halt mid-field on an embedded `sid=`
# substring, so on `BLOCK reason=missing-sid=x sid=S1 agent=alpha` it captures
# sid='x' — the wrong value, silently. rb-7110 is the general form (anchor on the
# discriminating MARKER — here the literal `BLOCK` token after the timestamp —
# never on a field that siblings also emit). Widening verified per guard-2201 on
# ONE snapshot of the live 484-line log: OLD 294 / NEW 294, REMOVED set empty,
# captures unchanged. Regression pin: core/scripts/tests/test_stop_hook_analyze_patterns.py
pat_block = re.compile(
    r"^(?P<ts>\S+) BLOCK (?:\S+ )*?sid=(?P<sid>\S+)(?: \S+)*? agent=(?P<agent>\S+)"
)
# DO NOT simplify pat_allow to drop the `sid=...` capture. Observer sessions
# produce ALLOW lines with `agent=X` but a different sid than the runner.
# Clearing the runner's streak on an observer ALLOW would hide real stalls.
pat_allow = re.compile(r"^(?P<ts>\S+) ALLOW .*?sid=(?P<sid>\S+).*? agent=(?P<agent>\S+)")

# A whole-field `gate=` tag marks a BLOCK written by one of stop-hook.sh's gate
# branches (worker-net, stop-unfinished). Every one of them `exit 0`s BEFORE the
# trailing-text detector runs, so the detections ledger read below can never hold
# a row for it. The one untagged writer (the main path) is the only BLOCK the
# ledger can vouch for. Pinned by test_stop_hook_analyze_gated_streaks.py ().
pat_gate = re.compile(r"\sgate=(?P<gate>\S+)")

# The main path's detector verdict (): stop-hook.sh writes ONE `TTD` line after the trailing-text
# detector returns, `<ts> TTD sid=S agent=A verdict=tool|text|unknown`. `tool` is the only POSITIVE evidence that
# the turn ended on a tool call (a sleep-cycle); `text` is a text-end; `unknown` is a detector that was absent,
# timed out or failed. Its own token, never BLOCK/ALLOW: the stop-hook's streak counters match those two words.
pat_ttd = re.compile(r"^(?P<ts>\S+) TTD sid=(?P<sid>\S+) agent=(?P<agent>\S+) verdict=(?P<verdict>\S+)")

streaks = {}  # agent -> the OPEN streak {sid, count, first_ts, last_ts, gates, main, tool}. Scoped by sid.
# EVERY streak that reached the threshold, keyed (agent, sid, first_ts) so two incidents inside one freshness
# window are both reported (they used to overwrite each other, one report per agent per run). The value is the
# same dict the open streak mutates, so a TTD line that arrives after its BLOCK still reaches it.
warnings = {}

rows, newest = 0, None  # --dry-run reports both: the input its verdict rests on (see DRY_RUN_INPUT below)
with open(log_path, "r", errors="replace") as f:
    for line in f:
        if dry_run:
            try:
                ts_any = datetime.fromisoformat(line.split(" ", 1)[0])
            except ValueError:
                ts_any = None
            if ts_any is not None:
                rows += 1
                if newest is None or ts_any > newest:
                    newest = ts_any
        m = pat_block.match(line)
        if m:
            agent, sid, ts_s = m.group("agent"), m.group("sid"), m.group("ts")
            try:
                ts = datetime.fromisoformat(ts_s)
            except ValueError:
                continue
            gate = pat_gate.search(line)
            s = streaks.get(agent)
            if s and s["sid"] == sid and (ts - s["first_ts"]) <= timedelta(seconds=win_s):
                s["count"] += 1
                s["last_ts"] = ts
                if gate:
                    s["gates"].add(gate.group("gate"))
                else:
                    s["main"] += 1
            else:
                s = {"sid": sid, "count": 1, "first_ts": ts, "last_ts": ts,
                     "gates": {gate.group("gate")} if gate else set(),
                     "main": 0 if gate else 1, "tool": 0}
            streaks[agent] = s
            if s["count"] >= thr_s:
                warnings[(agent, sid, s["first_ts"])] = s
            continue
        m = pat_ttd.match(line)
        if m:
            s = streaks.get(m.group("agent"))
            if s and s["sid"] == m.group("sid") and m.group("verdict") == "tool":
                s["tool"] += 1
            continue
        m = pat_allow.match(line)
        if m:
            agent, allow_sid = m.group("agent"), m.group("sid")
            # Only clear if the ALLOW sid matches the sid we're tracking.
            # A sid-mismatch ALLOW is an observer session, not the runner.
            s = streaks.get(agent)
            if s and s["sid"] == allow_sid:
                streaks.pop(agent, None)

# Freshness gate — only warn on stalls whose last block is recent (within
# FRESHNESS_SEC of now). Prevents rediscovery of days-old streaks from a
# long-lived .stop-hook-log. Observed 2026-04-20: a warning with
# detected_at=2026-04-20T08:31 referenced first_block_ts=2026-04-17T12:30,
# three days stale. Default 43200s (12h); set FRESHNESS_SEC=0 to disable.
#
# The window has to COVER the caller's cadence, or the gap between two runs is
# blind (): the only caller, , runs every 2.67h, so the former
# 1h default observed 37.5% of the timeline. 12h is 4.5 intervals, so a run or two
# lost to scheduling still overlaps. Re-reading a streak is harmless: the write
# below dedupes on (sid, first_block_ts).
freshness_sec = int(os.environ.get("FRESHNESS_SEC", "43200"))
if freshness_sec > 0:
    now_dt = datetime.now()
    for key in list(warnings.keys()):
        age_sec = (now_dt - warnings[key]["last_ts"]).total_seconds()
        if age_sec > freshness_sec:
            del warnings[key]

# False-positive suppression (, evidence source replaced by ): a main-path BLOCK streak is
# a sleep-cycle (the turn ended on an interruptible-sleep.sh tool call, NOT text) or a text-end stall, and the two
# look identical in BLOCK lines alone. stop-hook.sh runs the trailing-text detector AFTER writing the BLOCK and then
# writes a `TTD verdict=...` line (pat_ttd); only `verdict=tool` is positive evidence of a sleep-cycle. The old
# source, a missing row in world/loop-death-detections.jsonl, was silence, and silence is also what an absent,
# timed-out or failed detector leaves. A gate-tagged BLOCK (worker-net, stop-unfinished) exits before the detector
# and can carry no verdict, so its streak is always reported (: 374 of 374 BLOCKs gate=worker-net, 7 of 7
# streaks suppressed). The suppressor must fail toward visibility: it discards only what the hook vouched for.
#
# Bravo session 67 canonical incident: 17 BLOCKs in 35min during sleep-cycle
# (execution-diary had 0 phase entries 18:17:29-18:52:47), filed  as
# spurious Unblock goal. Without this gate, every B7 backoff session reaches
# the streak threshold (3 BLOCKs/300s matches normal idle-tick cadence) and
# accumulates false-positive Unblock goals.
# The ledger (world/loop-death-detections.jsonl) is no longer read here (). A MISSING row was read as
# "sleep-cycle", but it is also what a detector that was absent, timed out (2 s), failed open, or saw a text-end
# below its admission bar (severity medium, marker none) leaves, so silence proved nothing. The evidence is the
# main path's own `TTD verdict=tool` line, written after the detector returned (see pat_ttd).

for key, latest in sorted(warnings.items(), key=lambda kv: kv[1]["first_ts"]):
    agent = key[0]
    # Phase 2.5.D: agent dirs live under agents/ parent — was previously
    # os.path.join(proj_root, agent, "session") which resolved to a
    # non-existent path → every warning skipped with "no session dir".
    # : segment constant-routed via the env (guard-604 + guard-165).
    agent_dir = os.path.join(
        proj_root, os.environ["AGENTS_PARENT_DIR"], agent, "session")
    if not os.path.isdir(agent_dir):
        print(f"stop-hook-analyze: no session dir for {agent}, skipping", file=sys.stderr)
        continue

    # Suppression check (, inverted by ): a streak is a sleep-cycle, and is skipped with a
    # noop line, ONLY on positive evidence: it holds no gate-tagged BLOCK (those writers exit before the
    # detector and can carry no verdict) AND every one of its main-path BLOCKs is followed by a
    # `TTD verdict=tool` line from the detector. A missing line (an old log, an absent, timed-out or failed
    # detector) or a verdict of text or unknown leaves the streak REPORTED: the suppressor discards only what the
    # hook itself vouched for.
    if not latest["gates"] and latest["main"] > 0 and latest["tool"] >= latest["main"]:
        print(
            f"stop-hook-analyze: SUPPRESSED false-positive for {agent} "
            f"(count={latest['count']}, window {latest['first_ts'].isoformat()}..{latest['last_ts'].isoformat()}): "
            f"all {latest['main']} BLOCKs carry a TTD verdict=tool line: tool-ending turns, sleep-cycle BLOCKs, not text-end stalls (g-001-18)"
        )
        continue

    out_path = os.path.join(agent_dir, "loop-stall-warnings.jsonl")
    warning = {
        "type": "loop_stall",
        "detected_at": datetime.now().isoformat(timespec="seconds"),
        "sid": latest["sid"],
        "consecutive_blocks": latest["count"],
        "first_block_ts": latest["first_ts"].isoformat(),
        "last_block_ts": latest["last_ts"].isoformat(),
        "threshold": thr_s,
        "window_sec": win_s,
        "note": "Agent turn ended with text output repeatedly. Check most recent sub-skill for missing Return Protocol terminal call.",
    }
    if latest["gates"]:
        # Which stop-hook gate wrote the streak's BLOCKs; absent on a main-path warning.
        warning["gates"] = sorted(latest["gates"])
    # Dedupe on (sid, first_block_ts) against EVERY recorded row, not the last one: a run now writes several
    # streaks, so the last row no longer stands for the rest.
    if os.path.exists(out_path):
        try:
            with open(out_path, "r", errors="replace") as f:
                for row in f:
                    try:
                        seen = json.loads(row)
                    except ValueError:
                        continue
                    if seen.get("sid") == warning["sid"] and seen.get("first_block_ts") == warning["first_block_ts"]:
                        print(f"stop-hook-analyze: warning for {agent} already recorded, skipping")
                        raise StopIteration
        except StopIteration:
            continue
        except OSError:
            pass
    if dry_run:
        print(f"stop-hook-analyze: [dry-run] would write warning for {agent} (count={latest['count']}) -> {out_path}")
        print(f"WOULD_WRITE_AGENT: {agent}")
        continue
    with open(out_path, "a") as f:
        f.write(json.dumps(warning) + "\n")
    print(f"stop-hook-analyze: warning written for {agent} (count={latest['count']}) -> {out_path}")
    # Machine-readable marker consumed by --and-file below. Prefix is intentional
    # so grep stays tight even if the human-readable line format changes.
    print(f"WROTE_AGENT: {agent}")

if not warnings:
    print("stop-hook-analyze: no loop stalls detected")
if dry_run:
    # The input this verdict rests on, for 's VACUITY CHECK: a clean pass over a log the stop hook
    # stopped writing is no pass. Every timestamped line counts, an unbound session's ALLOW too, because any
    # line proves the hook still writes on this box. newest_age_sec is -1 only when no line has a timestamp.
    age = max(0, int((datetime.now() - newest).total_seconds())) if newest else -1
    print(f"DRY_RUN_INPUT: rows={rows} newest_age_sec={age} freshness_sec={freshness_sec}")
PY
)

# Echo back to the user so behavior is identical to the pre --and-file script.
if [ -n "$ANALYZE_OUT" ]; then
    printf '%s\n' "$ANALYZE_OUT"
fi

if [ "$AND_FILE" = true ]; then
    # Invoke the filer once per agent that received a NEW warning in this run.
    # The WROTE_AGENT: prefix (WOULD_WRITE_AGENT: under --dry-run) is emitted by the Python heredoc for each new
    # write (skips dedup-hit entries). Sort -u guards against duplicates if
    # the same agent got multiple warnings in one pass (currently impossible,
    # but cheap insurance).
    agents=$(printf '%s\n' "$ANALYZE_OUT" | awk '/^(WROTE|WOULD_WRITE)_AGENT: / {print $2}' | sort -u)
    # REACH FIX (). WROTE_AGENT names only agents that got a NEW
    # warning on THIS run, but the population this sweep exists to drain is
    # every agent holding an UNPROCESSED row. stall-goal-filer.py skips a
    # rate-limited entry WITHOUT setting goal_filed, so that row stays
    # unprocessed — and if the agent never stalls again, --and-file never
    # names it again and the row sits forever. The recurring 4h cadence buys
    # nothing for that population because it only ever reaches the filer
    # through the WROTE_AGENT path.
    # reclaim-routed-work.md rule 7: a reclaim predicate must not be narrower
    # than the gate that creates the population, or the gate's CORRECT
    # operation fills the blind spot and the sweep reports clean forever.
    # This widens REACH ONLY. The filer's per-agent 24h rate limit is
    # untouched: a still-rate-limited agent is re-invoked and skips again,
    # which is cheap and idempotent.
    # The glob routes through AGENTS_PARENT_DIR, never a hardcoded "agents/*"
    # — a depth-1 redrift here would silently scan NOTHING and is invisible to
    # every audit grep (CLAUDE.md "Agent-dir Resolution").
    backlog=$(python3 "$CORE_ROOT/scripts/stall_backlog_agents.py" \
        "$(agents_root)")
    if [ -n "$backlog" ]; then
        echo "stop-hook-analyze: --and-file backlog reach adds: $(printf '%s' "$backlog" | tr '\n' ' ')"
    fi
    agents=$(printf '%s\n%s\n' "$agents" "$backlog" | awk 'NF' | sort -u)
    # --dry-run reaches the filer too, so the whole --and-file chain stays read-only.
    FILER_FLAG=""
    if [ "$DRY_RUN" = true ]; then FILER_FLAG="--dry-run"; fi
    if [ -n "$agents" ]; then
        while IFS= read -r a; do
            [ -z "$a" ] && continue
            echo "stop-hook-analyze: --and-file invoking stall-goal-filer for $a"
            MIND_AGENT="$a" bash "$CORE_ROOT/scripts/stall-goal-filer.sh" ${FILER_FLAG:+"$FILER_FLAG"} || \
                echo "stop-hook-analyze: filer failed for $a (non-fatal)" >&2
        done <<< "$agents"
    fi
fi
