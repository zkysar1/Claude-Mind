#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# productivity-stop-gate.sh — script-gated self-stop when productivity is low.
#
# Invoked by iteration-close.sh --phase productivity-check at the end of every
# iteration. Reads loop_state from working memory, computes a composite
# productivity score, and if the score is below threshold AND the session has
# run at least `min_iterations` goals, sets `stop-requested` (after writing
# `stop-target-mode` per the /stop skill's invariant).
#
# This is the "inverse of can't escape work" — prevents padding sessions with
# ritual routine work. Per rule exception in .claude/rules/stop-hook-compliance.md
# (dated 2026-04-18 for productivity-stop-gate): this is the only authorized
# caller of session-signal-set.sh stop-requested outside /stop.
#
# Composite productivity score (0.0 clean routine to 1.0 all-deep-encoded).
# UNITS, per term (): a "close" is one goal-completion event.
# goals_completed_this_session counts CLOSES (bumped on every close by both
# loop-state-bump-counters.py and recurring-loop-state-mutate.py);
# goals_completed counts DISTINCT goals (once per goal_id per session).
#   routine_ratio  = min(1, routine_count_total / closes)
#     numerator PER-CLOSE (every routine close), denominator CLOSES —
#     goals_completed_this_session, falling back to distinct
#     goals_completed when the field is absent (legacy loop_state).
#      FIX: this term was routine_count_total / goals_completed —
#     a per-close numerator over a DISTINCT denominator, which inflated the
#     term toward its clamp whenever recurring goals re-fired (zeta
#     2026-09-28: 21/25 = 0.84 vs the per-close 21/60 = 0.35). The clamp is
#     retained for legacy sessions that carry no per-close field and read >1
#     (2026-05-11 bravo, the clamp's original case: routine=28,
#     completed=13 — without it (1 - routine_ratio) goes negative and the
#     score stays sub-threshold no matter how much productive work follows).
#   encoding_ratio = min(1, weighted_artifacts / closes)
#     numerator SESSION-scoped (artifacts since session_start), denominator
#     CLOSES. DECISION (): switched from distinct — a
#     session-scoped numerator over a distinct denominator had the same
#     unit-mismatch bias in the OPPOSITE direction (re-fires producing no
#     new artifacts inflated the term and suppressed the stop signal).
#     where weighted_artifacts = sum(count[k] * weight[k]) across the
#     per-key counts emitted by session_artifacts_count.py — keys are the
#     ARTIFACT_KEYS tuple below (single source of truth; do not list them
#     twice in a comment that drifts every time a new axis lands).
#     Weights live in productivity_gate.artifact_weights (aspirations.yaml);
#     the config block documents the value hierarchy, exclusions, and the
#     bravo session-56 calibration that motivated Fix D (2026-04-22).
#     Adding a new artifact kind requires coordinated edits to THREE places:
#       1. session_artifacts_count.py — counter output
#       2. aspirations.yaml artifact_weights — weight
#       3. ARTIFACT_KEYS tuple in this file — contract
#     Missing any of the three causes a KeyError on config load and a
#     fail-open exit (no silent unweighted fallback, by design).
#   deep_ratio     = min(1, productive_goals / goals_completed)
#     numerator DISTINCT (productive_goals is a distinct-goal counter),
#     denominator DISTINCT — consistent by construction; UNCHANGED by
#     . Clamped for symmetry; productive_goals should be <=
#     goals_completed by definition.
#   score = (1 - routine_ratio) * 0.4 + encoding_ratio * 0.3 + deep_ratio * 0.3
#
# The ratio terms are computed by core/scripts/productivity_gate_ratios.py
# (productivity_ratios) — the single source of truth for these units (its
# docstring states each numerator/denominator unit and the 
# decisions). This header and that module must not drift: a unit change goes
# to the module first, then here.
#
# stop_threshold DECISION (): KEPT at the configured value (0.25 in
# core/config/aspirations.yaml). The denominator change only RAISES scores,
# only in sessions with re-fires (closes == distinct elsewhere), and only in
# the direction this fix argues was wrong — no re-calibration required.
#
# Trigger: goals_completed >= min_iterations AND score < stop_threshold
#          AND no stop-requested already pending (idempotent).
#
# Degraded evaluation (). A counter that times out
# (productivity_gate.counter_timeout_seconds) or fails leaves the encoding term
# UNKNOWN: the gate says DEGRADED and writes the snapshot with null score and
# counts. A degraded score below threshold never stops or cools down the agent.
# Each of these also writes one fail_open ledger row: an unknown encoding term,
# a suppressed stop, an unreadable config or working memory, a malformed
# loop_state and any uncaught error. 7-day count:
#   bash core/scripts/gate-stats.sh --gate productivity-stop-gate --days 7
#
# Cool-down ladder (Fix E, 2026-04-22): when the score first drops below
# threshold, write blocked_sleep_until (reuses Phase -0.5e's sleep-wake
# machinery) and increment productivity_cooldown_streak instead of firing
# stop-requested. Stop only fires after the streak saturates the ladder
# (default: 3 sub-threshold reads across 30m/1h/2h cool-downs). A single
# recovery iteration (score >= threshold) resets the streak to 0.
# Ladder durations live in productivity_gate.cooldown_ladder.ladder_seconds
# in aspirations.yaml. Other parameters live in core/config/aspirations.yaml
# § productivity_gate.

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"
cd "$PROJECT_ROOT"

# A booked run works until its booked time is up: while the booking holds, this gate
# neither cools down nor stops (core/config/conventions/booked-run.md).
if BOOKED_UNTIL="$(bash "$SCRIPT_DIR/booked-run.sh" active-until 2>/dev/null)"; then
    echo "[productivity-gate] held: booked run until $BOOKED_UNTIL (no cool-down sleep, no stop)"
    exit 0
fi

AGENT="${MIND_AGENT:-}"
if [[ -z "$AGENT" ]]; then
    # No agent bound — can't read WM, nothing to do.
    exit 0
fi
AGENT_DIR="$(agent_dir "$AGENT")"

# Idempotent: if stop-requested already set, no-op.
if bash "$SCRIPT_DIR/session-signal-exists.sh" stop-requested 2>/dev/null; then
    exit 0
fi

# Delegate the math + state read to Python (simpler than bash arithmetic).
python3 - <<'PYEOF'
import json, os, subprocess, sys, traceback
from pathlib import Path
sys.path.insert(0, 'core/scripts')
import _paths
from _gate_log import log as gate_log
from _yaml_load import safe_load as yaml_safe_load
from productivity_gate_ratios import productivity_ratios

agent = os.environ.get("MIND_AGENT", "")
if not agent:
    sys.exit(0)
agent_dir = _paths.agent_dir(agent)

def _log_skip(reason, **extra):
    """One ledger row for an evaluation the gate could not finish (g-115-15280)."""
    gate_log("productivity-stop-gate", "fail_open", gate_error=reason, extra=extra or None)

def _report_uncaught(exc_type, exc, tb):
    # : a traceback is not a verdict. Name the failure on one line and
    # ledger it. The exit status stays 1, so iteration-close still warns.
    where = ""
    if tb is not None:
        last = traceback.extract_tb(tb)[-1]
        where = f" at {Path(last.filename).name}:{last.lineno}"
    reason = " ".join(f"{exc_type.__name__}{where}: {exc}".split())
    print("[productivity-gate] *** DEGRADED — productivity evaluation did not finish: "
          f"{reason}", file=sys.stderr)
    _log_skip(reason)

sys.excepthook = _report_uncaught

# Artifact keys — explicit contract between this gate, session_artifacts_count.py,
# and the config's artifact_weights block. Adding a new artifact kind requires
# updating all three together (by design — the gate should never silently
# revert to unweighted when config drifts).
ARTIFACT_KEYS = (
    "tree_writes", "guards", "rb", "patsigs",
    "hyp_created", "hyp_resolved", "experience", "forges",
    "structural_progress",  # Lane D Magic Wand #1 (2026-05-08): credit tree-maintain ops + work_class=framework goals
)

# Slot name hardcoded — must match the session_signals initializer in
# .claude/skills/aspirations/SKILL.md Phase -0.5. Not a tunable: making it
# configurable would let config and SKILL.md drift silently.
COOLDOWN_SLOT = "productivity_cooldown_streak"

# Load parameters. Missing required config keys raise KeyError; caught below
# and treated as fail-open (exit without stopping). Single source of truth:
# all thresholds and weights live in core/config/aspirations.yaml.
try:
    with open(_paths.CONFIG_DIR / "aspirations.yaml", encoding="utf-8") as f:
        cfg = yaml_safe_load(f) or {}
    pg = cfg["productivity_gate"]
    min_iterations = int(pg["min_iterations"])
    stop_threshold = float(pg["stop_threshold"])
    counter_timeout_s = float(pg.get("counter_timeout_seconds", 60))
    weights_cfg = pg["artifact_weights"]
    weights = {k: float(weights_cfg[k]) for k in ARTIFACT_KEYS}
    # Cool-down ladder (Fix E). Sub-threshold iterations first trigger a
    # sleep via blocked_sleep_until; stop-requested only fires after the
    # streak saturates the ladder.
    cd_cfg = pg["cooldown_ladder"]
    cooldown_ladder = list(cd_cfg["ladder_seconds"])
except Exception as e:
    # Config read/schema failure — fail-open (don't stop). Loud stderr so
    # the operator sees config drift; silent exit would mask the problem.
    print(f"[productivity-gate] config invalid or missing keys ({e}) — fail-open", file=sys.stderr)
    _log_skip(f"config invalid or missing keys: {e}")
    sys.exit(0)

# Read loop_state directly from working-memory.yaml — avoids wm-read.sh
# subprocess (bash+python startup on Windows was hitting the 10s timeout;
# see , fixed iter 54). WM file is <10KB and YAML-parseable inline.
wm_file = agent_dir / "session" / "working-memory.yaml"
try:
    if not wm_file.exists():
        sys.exit(0)  # no WM yet
    with open(wm_file, encoding="utf-8") as f:
        wm = yaml_safe_load(f) or {}
    # Slots live under wm['slots']; loop_state is stored as a dict directly.
    slots = wm.get("slots") or {}
    loop_state = slots.get("loop_state")
    if loop_state is None or loop_state == "null":
        sys.exit(0)  # no loop_state yet — first iteration
    if isinstance(loop_state, str):
        # Schema-shape race: loop_state is supposed to be a YAML mapping, but
        # under concurrent writers (or if a writer truncated the slot) we may
        # observe it as a string — empty, "null", or a JSON-encoded form.
        # All three should fail-open cleanly. The bare json.loads here was
        # the source of the iter-107/108 noise documented in .
        s = loop_state.strip()
        if not s or s == "null":
            sys.exit(0)  # empty/null string — race-safe early exit
        try:
            loop_state = json.loads(s)
        except json.JSONDecodeError:
            # Instrumentation per : log size + first 32 chars so the
            # next occurrence has enough evidence to identify the writer.
            try:
                wm_size = wm_file.stat().st_size
            except Exception:
                wm_size = -1
            print(
                f"[productivity-gate] loop_state malformed string "
                f"(len={len(s)}, prefix={s[:32]!r}, wm_file_size={wm_size}) — "
                f"fail-open this iter; cooldown evaluation skipped",
                file=sys.stderr,
            )
            _log_skip("loop_state malformed string")
            sys.exit(0)
except Exception as e:
    # Instrumentation: include file size + first 32 bytes so the next
    # iter-107-style failure has evidence pointing at the offending writer.
    try:
        wm_size = wm_file.stat().st_size if wm_file.exists() else -1
        with open(wm_file, "rb") as _diag:
            _prefix = _diag.read(32)
    except Exception:
        wm_size = -1
        _prefix = b""
    print(
        f"[productivity-gate] wm read failed: {e} "
        f"(wm_file_size={wm_size}, prefix={_prefix!r})",
        file=sys.stderr,
    )
    _log_skip(f"wm read failed: {e}")
    sys.exit(0)

def _to_int_count(v, default=0):
    """Handle schema variance: `goals_completed` ships as either an int counter
    or a list of completed goal IDs (different sessions have used both shapes).
    Accept both; fail-open to `default` on anything else. Prior behavior
    (plain `int(v)`) crashed with TypeError every iteration when v was a list,
    silently skipping the productivity-gate evaluation for the entire session
    (g-115-171, rb-428 bash-consolidation-drift family). Fix: normalize here."""
    if isinstance(v, list):
        return len(v)
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str):
        try:
            return int(v)
        except (ValueError, TypeError):
            return default
    return default

goals_completed = _to_int_count(loop_state.get("goals_completed"), 0)
productive_goals = _to_int_count(loop_state.get("productive_goals"), 0)
signals = loop_state.get("signals", {}) or {}
routine_count_total = _to_int_count(signals.get("routine_count_total"), 0)
# Per-close close count — bumped on EVERY close by loop-state-bump-counters.py
# and recurring-loop-state-mutate.py (both owners, see the header). This is
# the routine/encoding ratios' denominator (); the distinct-goal
# goals_completed above stays the min-iterations trigger and the deep_ratio
# denominator (distinct over distinct).
goals_completed_this_session = _to_int_count(
    loop_state.get("goals_completed_this_session"), 0
)

# Min-iterations gate
if goals_completed < min_iterations:
    sys.exit(0)

# encoding_ratio: session-total artifacts / goals_completed. Invokes
# session_artifacts_count.py directly (NOT via bash wrapper) — same
# Windows bash-avoidance pattern used for session.py / board.py below
# (see ). Helper exits 2 when session_start is unset; we treat
# that as 0 artifacts (starvation direction) — correct for a stop gate.
# The unset case should not happen in practice because /start seeds
# session_start on every session entry; if it does, the stderr from the
# helper surfaces the real issue.
artifact_py = _paths.CORE_ROOT / "scripts" / "session_artifacts_count.py"
# : a timeout is a failed count, handled below like a nonzero exit.
try:
    ar = subprocess.run(
        [sys.executable, str(artifact_py)],
        capture_output=True, text=True, timeout=counter_timeout_s,
    )
except subprocess.TimeoutExpired:
    ar = None
if ar is not None and ar.stderr:
    sys.stderr.write(ar.stderr)
counts = {k: 0 for k in ARTIFACT_KEYS}
total_artifacts = 0  # unweighted sum, kept for logging
# : a counter FAILURE is not a measurement of ZERO. Previously, a
# nonzero exit (e.g. ONE tree node with malformed YAML front matter — the whole
# shared tree is one bad node away from this) left `counts` all-zero and the gate
# went on to print `encoding_ratio=0.00` as if it had measured something. That is
# a FALSE MEASUREMENT THAT READS AS REAL: it tells an agent it encoded nothing
# when it encoded plenty, and because encoding_ratio carries weight 0.3, it can
# drag a healthy score below stop_threshold and FALSELY STOP THE AGENT. Track the
# degradation explicitly and refuse to stop on it (see the stop branch below).
encoding_degraded = ""
counter_unknown = False  # no count came back at all (timeout or failure)
if ar is not None and ar.returncode == 0 and ar.stdout.strip():
    payload = json.loads(ar.stdout.strip())
    for k in ARTIFACT_KEYS:
        counts[k] = int(payload.get(k, 0))
    total_artifacts = int(payload.get("total", sum(counts.values())))
    _bad = payload.get("fm_parse_errors") or []
    if _bad:
        # Counts are a LOWER BOUND — some tree nodes could not be read.
        encoding_degraded = (f"{len(_bad)} tree node(s) have unparseable front "
                             f"matter (counts are a LOWER BOUND): "
                             f"{', '.join(str(b) for b in _bad[:3])}")
else:
    counter_unknown = True
    _why = (f"TIMED OUT after {counter_timeout_s:g}s" if ar is None
            else f"FAILED (rc={ar.returncode})")
    encoding_degraded = (f"session_artifacts_count.py {_why} "
                         f"— the encoding term is UNKNOWN, not zero")

# Weighted sum — tree_writes dominates, hyp_* / experience half-weighted.
# See header comment for the value hierarchy and bravo session-56 calibration.
weighted_artifacts = sum(counts[k] * weights[k] for k in ARTIFACT_KEYS)

# Compute composite score — goals_completed >= min_iterations per the
# gate above, so the denominators here are always positive. The three ratio
# TERMS come from productivity_gate_ratios.productivity_ratios (
# single source of truth for their UNITS): routine and encoding divide by
# closes (goals_completed_this_session, falling back to distinct when the
# field is absent), deep stays distinct over distinct. The SCORE weights stay
# here — they are config-free presentation, not units.
_ratios = productivity_ratios(
    routine_count_total=routine_count_total,
    weighted_artifacts=weighted_artifacts,
    productive_goals=productive_goals,
    goals_completed=goals_completed,
    goals_completed_this_session=goals_completed_this_session,
)
routine_ratio = _ratios["routine_ratio"]
encoding_ratio = _ratios["encoding_ratio"]
deep_ratio = _ratios["deep_ratio"]
score = (1 - routine_ratio) * 0.4 + encoding_ratio * 0.3 + deep_ratio * 0.3

# Per-key breakdown in the log line makes stop-gate decisions auditable
# without re-running session_artifacts_count.py. Short keys keep the line
# under terminal width. KEEP IN SYNC WITH ARTIFACT_KEYS — every key in
# ARTIFACT_KEYS must appear here or its contribution disappears from the
# breakdown log even though it is still weighted into the score.
# Mapping: tw=tree_writes gd=guards rb=rb pt=patsigs hc=hyp_created
#          hr=hyp_resolved ex=experience fg=forges sp=structural_progress
breakdown = (f"tw={counts['tree_writes']} gd={counts['guards']} "
             f"rb={counts['rb']} pt={counts['patsigs']} "
             f"hc={counts['hyp_created']} hr={counts['hyp_resolved']} "
             f"ex={counts['experience']} fg={counts['forges']} "
             f"sp={counts['structural_progress']}")
print(f"[productivity-gate] score={score:.2f} routine_ratio={routine_ratio:.2f} "
      f"encoding_ratio={encoding_ratio:.2f} "
      f"(weighted={weighted_artifacts:.2f}, raw_total={total_artifacts}, {breakdown}) "
      f"deep_ratio={deep_ratio:.2f} goals={goals_completed} threshold={stop_threshold}")
if encoding_degraded:
    # Loud + ATTRIBUTED. The prior failure mode printed a bare `encoding_ratio=0.00`
    # next to an unattributed YAML traceback, which reads as "you encoded nothing"
    # rather than "I could not count". Never let a broken counter masquerade as a
    # measurement ( / guard-1090).
    print(f"[productivity-gate] *** ENCODING SIGNAL DEGRADED — encoding_ratio above is "
          f"NOT a measurement *** {encoding_degraded}", file=sys.stderr)
    if counter_unknown or score < stop_threshold:
        _log_skip(encoding_degraded, threshold_decided=score >= stop_threshold)

# --- Routine-streak surface ( / US-08) -------------------------------
# Make the auto-deep flip counter visible at iteration close so the agent
# catches the silent flip BEFORE it fires. The flip itself lives in
# aspirations-loop-digest.md Phase 4.1 Block C (routine_streak_global >=
# routine_streak_global_ceiling -> the outcome is reclassified deep). This is
# the close-side twin of aspirations-precheck Phase 0-pre.0b's boredom surface,
# which shows the same counter at iteration START. Reuses the loop_state /
# signals / cfg already loaded above (no extra read). The ceiling is read with
# a .get() default OUTSIDE the critical config block (lines 103-120) so a
# missing `recurring` key never fail-opens the stop gate itself — at worst the
# surface falls back to the documented default of 5.
routine_streak_global = _to_int_count(signals.get("routine_streak_global"), 0)
rs_ceiling = int((cfg.get("recurring") or {}).get("routine_streak_global_ceiling", 5))
routine_streaks = loop_state.get("routine_streaks", {}) or {}
_rs_top = sorted(
    ((g, int(n)) for g, n in routine_streaks.items()
     if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0),
    key=lambda kv: kv[1], reverse=True,
)[:3]
_rs_per_goal = ", ".join(f"{g}={n}" for g, n in _rs_top) or "none"
# Near-threshold warning fires within 2 of the ceiling (matches the ceiling-5
# default to a 1-iteration heads-up before the flip; relative so it tracks any
# retuned ceiling). Plain ASCII -- no em-dash on the Windows stdout path.
if rs_ceiling > 0 and routine_streak_global >= rs_ceiling - 2:
    print(f"[routine-streak] WARN global={routine_streak_global}/{rs_ceiling} -- "
          f"auto-deep flip at {rs_ceiling}: pick a deep goal next or let the flip "
          f"carry you | per-goal: {_rs_per_goal}")
else:
    print(f"[routine-streak] global={routine_streak_global}/{rs_ceiling} "
          f"(auto-deep at {rs_ceiling}) | per-goal: {_rs_per_goal}")

# --- G4: Productivity-score persistence (per world/conventions/self-program-evolution.md) ---
# Append one line per iteration's productivity evaluation to
# world/productivity-snapshots.jsonl. Signal #15 of the Self/Program evolution
# metric vector (§7.1) reads this file — "productivity composite over rolling
# window" tracks whether the agent's score is trending up or down after a
# Self/Program edit (downtrend within tolerance = monitor regression).
#
# Fail-silent observability. The decision field captures gate intent based on
# the current observation; the actual outcome (persisted wm state, stop-requested
# signal) may differ if downstream writes fail, but those failures are logged
# separately to stderr. This file's role is "what did the math compute and
# what was the gate about to do?"
try:
    from datetime import datetime as _dt_g4
    _g4_pending_streak = int(signals.get(COOLDOWN_SLOT, 0))
    _g4_cd_len = len(cooldown_ladder)
    if score >= stop_threshold:
        _g4_decision = "above_threshold"
    elif encoding_degraded:
        _g4_decision = "degraded_no_stop"
    elif _g4_pending_streak < _g4_cd_len:
        _g4_decision = f"cooldown_pending_level_{_g4_pending_streak + 1}_of_{_g4_cd_len}"
    else:
        _g4_decision = "stop_will_fire"
    snapshot = {
        "ts": _dt_g4.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "agent": agent,
        "score": round(score, 4),
        "threshold": stop_threshold,
        "decision": _g4_decision,
        "breakdown": {
            "routine_ratio": round(routine_ratio, 4),
            "encoding_ratio": round(encoding_ratio, 4),
            "deep_ratio": round(deep_ratio, 4),
            "weighted_artifacts": round(weighted_artifacts, 4),
            "raw_total_artifacts": total_artifacts,
            "counts": {k: int(counts[k]) for k in ARTIFACT_KEYS},
        },
        "goals_completed": goals_completed,
        "productive_goals": productive_goals,
        "routine_count_total": routine_count_total,
        # : which denominator the routine/encoding ratios used.
        # The snapshot already carries both counters, but the ratio terms
        # alone cannot show WHICH one divided them once the fallback exists —
        # a trend reader over the rolling window must not misread a legacy
        # session's distinct-over-distinct routine term as the per-close one.
        "routine_encoding_denominator": _ratios["denominator"],
        "closes": _ratios["closes"],
        "current_streak": _g4_pending_streak,
        "cooldown_ladder_len": _g4_cd_len,
    }
    if counter_unknown:
        # : a counter that gave no answer measured nothing. Readers
        # skip nulls; a zero would enter their averages as a measurement.
        snapshot["score"] = None
        snapshot["breakdown"].update(encoding_ratio=None, weighted_artifacts=None,
                                     raw_total_artifacts=None, counts=None)
    if encoding_degraded:
        snapshot["encoding_degraded"] = encoding_degraded
    # : segmented store + locked append. `store_name()` is the ONE
    # writer rule (today's date segment when PRODUCTIVITY_SNAPSHOTS_SEGMENTED is
    # on, the legacy file otherwise); `snapshot_paths()` is the one reader rule.
    # Both live in _productivity_snapshots so the writer's filename and the
    # readers' matcher cannot drift — when they do, the failure is silent: the
    # writer keeps emitting files the readers do not recognise and consumers
    # report a short window as the full history.
    #
    # WHY THE LOCKED APPEND replaced a bare open(...,"a"): under own-cloud S3 has
    # no append primitive, so every append PUT the WHOLE object. Measured
    # 2026-09-04 — the unrotated legacy file was 7,417,337 B taking ~662
    # appends/24h fleet-wide, transferring ~4.7 GB/24h to add ~250 KB of content
    # (86.9% of the August S3 bill). Segmenting bounds each PUT to the current
    # day, and locked_append_jsonl routes the write through the backend so it
    # reaches S3 at all. Both names sit in _fileops._SNAPSHOT_BLACKLIST so the
    # locked path's save_history() cannot convert that saving into .history
    # churn (guard-2415). Serialization is unchanged (LocalBackend performs the
    # identical json.dumps(ensure_ascii=True) append), so the append-only
    # line-union merge handler keeps its byte-identical dedup identity.
    from _fileops import locked_append_jsonl
    import _productivity_snapshots as _ps
    snap_path = _paths.WORLD_DIR / _ps.store_name()
    locked_append_jsonl(snap_path, snapshot)
except Exception as _g4_e:
    # Best-effort: never crash the gate on telemetry-write failure.
    print(f"[productivity-gate] G4 snapshot write failed: {_g4_e}", file=sys.stderr)

# --- Cool-down ladder (Fix E, 2026-04-22) -----------------------------------
# Read current streak from loop_state.signals (same container as B7's
# consecutive_blocked_sleeps). Missing = 0, which is the correct starting
# point for a session that never hit sub-threshold before.
current_streak = int(signals.get(COOLDOWN_SLOT, 0))
wm_py = _paths.CORE_ROOT / "scripts" / "wm.py"

def _persist_loop_state(new_streak):
    """Merge new_streak into loop_state.signals and persist via wm.py.

    Returns True on success. False on WM write failure — callers MUST
    abort cooldown logic on False (silently proceeding would desynchronize
    the on-disk streak from what the gate thinks it wrote, and the ladder
    never escalates).

    DO NOT replace this with a direct YAML write to working-memory.yaml —
    bypassing wm.py skips slot_meta.updated_at and accessed_at bookkeeping,
    which WM pruning relies on.
    """
    merged = dict(loop_state)
    sig = dict(signals)
    sig[COOLDOWN_SLOT] = new_streak
    merged["signals"] = sig
    r = subprocess.run(
        [sys.executable, str(wm_py), "set", "loop_state"],
        input=json.dumps(merged), text=True,
        capture_output=True, timeout=10,
    )
    if r.returncode != 0:
        print(f"[productivity-gate] loop_state write failed (rc={r.returncode}): "
              f"{r.stderr.strip()}", file=sys.stderr)
        return False
    return True

def _set_wm_slot(slot, value):
    """Set a single WM slot. Returns True on success."""
    r = subprocess.run(
        [sys.executable, str(wm_py), "set", slot],
        input=json.dumps(value), text=True,
        capture_output=True, timeout=10,
    )
    if r.returncode != 0:
        print(f"[productivity-gate] {slot} write failed (rc={r.returncode}): "
              f"{r.stderr.strip()}", file=sys.stderr)
        return False
    return True


def _write_blocked_sleep_until(seconds):
    """Write blocked_sleep_until = now + seconds AND mark cooldown_active=true.

    Returns ISO string or None on failure.

    Sentinel reused from B7 backoff — safe because B7 runs at selector-empty
    (no goal executed) and this gate runs at iteration-close (after a goal
    completes). The two paths are mutually exclusive per iteration, so the
    shared slot is never concurrently written.

    g-251-08: also sets `cooldown_active` sibling WM slot to true so the
    light-precheck handler in blocked-sleep-recovery-digest.md can
    distinguish a productivity-cooldown wake from a real B7 backoff wake.
    Without this flag, a wake during cooldown that finds any unresolved
    known_blocker fires a "still blocked" proactive_escalation notification
    at the user — even though the actual reason for the sleep was the
    productivity gate, not a blocker. The digest skips the notification
    block when cooldown_active is true. Cleared on all blocked_sleep_until
    cleanup paths in the digest.

    Write order: blocked_sleep_until FIRST, then cooldown_active. If the
    timestamp write fails we bail without setting the flag (clean state).
    If the flag write fails AFTER the timestamp succeeds, the wake will
    fall through to the legacy notification path — accurate-but-noisy
    rather than silently swallowed. Same fail-loud principle as the
    streak/timestamp ordering above.
    """
    from datetime import datetime, timedelta
    wake_at = (datetime.now() + timedelta(seconds=seconds)).isoformat(timespec="seconds")
    if not _set_wm_slot("blocked_sleep_until", wake_at):
        return None
    if not _set_wm_slot("cooldown_active", True):
        # Timestamp landed but flag did not. Don't fail the cooldown — the
        # legacy notify path is accurate, just noisy. Log loudly so drift is
        # visible.
        print("[productivity-gate] WARN: cooldown_active flag write failed — "
              "wake may emit spurious 'still blocked' notification (g-251-08).",
              file=sys.stderr)
    return wake_at

if score >= stop_threshold:
    # Session is productive. Reset streak so prior cool-down pressure
    # doesn't accumulate across recovery. A single recovering iteration
    # fully clears the ladder — the ladder IS the hysteresis.
    if current_streak > 0:
        if _persist_loop_state(0):
            print(f"[productivity-gate] streak reset 0 (was {current_streak}) — score recovered")
    sys.exit(0)

# : below threshold — but is the score TRUSTWORTHY? encoding_ratio carries
# weight 0.3, so a failed/degraded counter can subtract up to 0.30 from the score and
# push a genuinely-productive agent under stop_threshold. Stopping an agent because a
# YAML parse error in ONE shared tree node blinded the counter is a catastrophic
# false positive. Fail OPEN: never stop on an untrustworthy signal. The DEGRADED
# banner above already names the cause loudly so it gets fixed rather than tolerated.
if encoding_degraded:
    print(f"[productivity-gate] STOP SUPPRESSED — score={score:.2f} is below "
          f"threshold={stop_threshold} but the encoding term is DEGRADED, so the "
          f"score is not trustworthy. Fix the cause, do not tolerate it: "
          f"{encoding_degraded}", file=sys.stderr)
    sys.exit(0)

# Below threshold. If the streak has not yet saturated the ladder, sleep
# instead of stopping.
if current_streak < len(cooldown_ladder):
    sleep_seconds = int(cooldown_ladder[current_streak])
    # Write order: streak FIRST, then blocked_sleep_until. If the streak
    # write fails we bail without scheduling sleep — next iteration re-reads
    # score and tries the same level. If the sleep write fails AFTER streak
    # succeeds, next iteration runs immediately at level+1 (slightly more
    # conservative). Either failure mode is recoverable; the reverse order
    # can produce a stuck level-0 loop (sleep scheduled, streak not
    # advanced, wake fires gate again at level 0).
    if not _persist_loop_state(current_streak + 1):
        sys.exit(0)
    wake_at = _write_blocked_sleep_until(sleep_seconds)
    if not wake_at:
        sys.exit(0)
    print(f"[productivity-gate] COOLDOWN level {current_streak + 1}/{len(cooldown_ladder)} "
          f"— sleeping {sleep_seconds}s (until {wake_at}). "
          f"Stop fires on next sub-threshold read once ladder saturates.")
    from datetime import datetime
    now_ts = datetime.now()
    jpath = agent_dir / "journal" / now_ts.strftime("%Y") / now_ts.strftime("%m") / f"{now_ts:%Y-%m-%d}.md"
    jpath.parent.mkdir(parents=True, exist_ok=True)
    with open(jpath, "a", encoding="utf-8") as f:
        f.write(f"\n## {now_ts:%H:%M} — Productivity cool-down level {current_streak + 1}\n"
                f"Score {score:.2f} < {stop_threshold}. Sleeping {sleep_seconds}s (until {wake_at}).\n"
                f"Breakdown: {breakdown}. Stop fires if {len(cooldown_ladder)} consecutive sub-threshold reads.\n")
    sys.exit(0)

# Ladder saturated. Reset streak and fall through to the existing stop
# path. Reset happens BEFORE stop so a future re-armed session starts
# fresh rather than at ladder-max. Reset failure is non-fatal here — we're
# stopping anyway; next session initializes fresh via aspirations/SKILL.md
# Phase -0.5.
if current_streak > 0:
    _persist_loop_state(0)
    print(f"[productivity-gate] ladder saturated at level {current_streak} — proceeding to hard stop")

# ORDER CRITICAL — /stop Phase -1.4 reads stop-target-mode with no fallback;
# the file MUST exist before stop-requested is set. Do NOT reorder these
# two writes. Same invariant as the /stop skill (.claude/skills/stop/SKILL.md
# step 1 "Write target mode ALWAYS").
mode_file = agent_dir / "session" / "stop-target-mode"
mode_file.parent.mkdir(parents=True, exist_ok=True)
mode_file.write_text("assistant", encoding="utf-8")

# Windows-bash path handling (): the original call was
# `subprocess.run(["bash", str(_paths.CORE_ROOT / ...))])` which failed on
# Windows because subprocess.run(["bash", ...]) invokes
# C:\Windows\System32\bash.exe (WSL bash), whose filesystem view is
# /mnt/c/... — neither the backslash form nor the forward-slash C:/ form
# resolves. Bypass the shell entirely: session.py is Python; call it
# through sys.executable (the exact interpreter currently running) so
# there's no bash-dialect translation layer.
session_py = (_paths.CORE_ROOT / "scripts" / "session.py")
result = subprocess.run(
    [sys.executable, str(session_py), "signal", "set", "stop-requested"],
    capture_output=True, text=True,
)

# If session-signal-set failed, clean up the dangling stop-target-mode file
# rather than leaving the /stop Phase -1.4 invariant broken. The file should
# only exist when a stop is actually in progress.
if result.returncode != 0:
    print(
        f"[productivity-gate] session-signal-set.sh failed "
        f"(rc={result.returncode}): {result.stderr.strip()}. "
        f"Reverting stop-target-mode to keep invariant intact.",
        file=sys.stderr,
    )
    try:
        mode_file.unlink()
    except OSError:
        pass
    sys.exit(0)

msg = f"Self-stop: productivity score {score:.2f} < {stop_threshold} after {goals_completed} iterations"
print(f"[productivity-gate] TRIGGERED — {msg}")

# Board post — type=status (documented vocabulary in board.py), tag=self-stop
# for filtering. board.py documents: claim, complete, blocked, encoding,
# finding, status — `self-stop` is not a documented type, so use status + tag.
try:
    # Same bash-avoidance as above — board.py is Python, call via sys.executable.
    board_py = (_paths.CORE_ROOT / "scripts" / "board.py")
    subprocess.run(
        [sys.executable, str(board_py), "post",
         "--channel", "coordination", "--type", "status", "--tags", "self-stop"],
        input=msg, text=True, capture_output=True, timeout=15,
    )
except Exception:
    pass

# User-visible notification path (, user directive 2026-08-15).
#
# This block previously carried a comment declaring: "No separate notify-user
# call — that skill is LLM-invoked, not shell-callable". BOTH of its premises
# were wrong, which is why it is corrected here in the instrument rather than
# only in a goal record (guard-2462):
#   1. The transport IS shell/CLI-callable — notify-build-payload.py piped to
#      world/scripts/email-send.sh, which is exactly what the recorder below
#      invokes. world/scripts/notify-from-file.sh has done this since 2026-05-11.
#   2. "The board post is read by the next LLM turn" fails in precisely THIS
#      case: after this stop there is no next turn on this box, and /start is
#      user-only. So the board post is written where nobody will read it until
#      a human independently notices the box is quiet.
# That gap is what the user experienced as the loop going quiet unnoticed.
#
# Called via sys.executable for the same reason as the session.py call above:
# subprocess.run(["bash", ...]) resolves to System32/WSL bash on Windows. The
# recorder always exits 0, so it can never block this stop.
try:
    _rec = subprocess.run(
        [sys.executable,
         str(_paths.CORE_ROOT / "scripts" / "stop-reason-record.py"),
         "--path", "productivity-stop-gate", "--reason", msg, "--agent", agent],
        capture_output=True, text=True, timeout=90,
    )
    # guard-1673 / guard-3737: forward the recorder's own before/verdict/failure
    # lines into THIS script's log. Without them, "notified the user", "transport
    # refused with a reason" and "never ran" are byte-identical from here.
    if _rec.stderr.strip():
        print(_rec.stderr.strip(), file=sys.stderr)
except Exception as exc:
    print(f"[productivity-gate] CRITICAL: stop-reason recorder did not run "
          f"({type(exc).__name__}: {exc}) — stopping ANYWAY, and nobody has "
          f"been told this box is going IDLE.", file=sys.stderr)

# Journal append — the permanent local audit trail.
from datetime import datetime
now = datetime.now()
jpath = agent_dir / "journal" / now.strftime("%Y") / now.strftime("%m") / f"{now:%Y-%m-%d}.md"
jpath.parent.mkdir(parents=True, exist_ok=True)
with open(jpath, "a", encoding="utf-8") as f:
    f.write(f"\n## {now:%H:%M} — Productivity self-stop\n{msg}\n")
PYEOF
