#!/usr/bin/env python3
"""Assistant-turn liveness probe for recovery-gate Path D ().

Reports whether the bound agent's runner session emitted an assistant turn
recently, read from the Claude Code session transcript at
``~/.claude/projects/<dashified-project-root>/<sid>.jsonl`` — or, when that is
absent and the runner is a zakcode session, from the zakcode session document
``<zakcode-home>/sessions/<sid>.json`` (see ``zakcode_session_doc``; the sid is
the same in both stores). Absence in BOTH is the off-box case below.

WHY THIS SIGNAL AND NOT ANOTHER (evidence: board msg-20260814-154537-alpha-5088,
investigation g-115-6242 -- do not re-derive). Path D has false-fired 5 times
across 4 agents, and three successive narrowings (g-328-25 threshold
calibration, g-328-45 runner-age gate, g-115-5227 liveness veto) were EACH
followed by another firing. NO DIARY-DERIVED FIX CAN REACH THIS: a live user
conversation emits ZERO execution-diary writes BY CONSTRUCTION, because the
diary records loop phases and findings, not conversational turns. Measured on
foxtrot 2026-08-14 from the store of record: last diary write 08:33:58, then
5h35m of total diary silence while the heartbeat stayed fresh. The g-115-5227
liveness veto did not malfunction -- there genuinely was no diary activity. So
"wedged" and "alive-but-off-loop" are IDENTICAL in diary+heartbeat space, and
every future diary-based refinement misses the same way. The transcript is
independent of BOTH the diary and the heartbeat, which is the whole point.

WHY NOT A STALE-HEARTBEAT DISCRIMINATOR: Paths A and C already require one.
Path D exists precisely because that requirement let the 2026-07-04 fleet-wedge
through. Adding it here would be a DELETION of Path D, not a weakening.

DIRECTION CHECK (guard-3802). That guardrail warns that a suppression predicate
evaluated over a window whose LENGTH IS the severity metric silences the worst
cases most reliably -- the canonical case being ``_has_session_gap``, which asks
"was there ever a >= T gap inside the window" where the window is the overrun
itself, so P(suppress) rises monotonically with severity. This predicate is NOT
that shape: it is point-freshness against a FIXED threshold ("is the newest
assistant turn younger than N minutes"), so as a wedge grows longer the newest
assistant turn only gets OLDER and P(suppress) DECREASES monotonically with
severity. The alarm gets louder exactly where it matters more. Per that
guardrail's remedy clause the verdict also CARRIES the age it measured, so a
suppression is never a bare silence -- the severity it suppressed is
re-derivable downstream from the JSON.

ABSENT IS NOT EVIDENCE OF LIVENESS -- the load-bearing distinction, and the one
that keeps Path D alive rather than deleting it. Measured on a fleet box 2026-08-15:
of five fleet agents only the box-RESIDENT one has a ``running-session-id`` and
a transcript here; the other four have neither. So "no transcript" must mean
"this probe has nothing to say", never "a turn happened". Only a transcript that
EXISTS and cannot be READ is an error (rc=2), and only that case inherits
guard-487's fail-closed-as-suppressed. This mirrors the runner-token gate's own
reasoning in recovery-gate.sh: an undeterminable signal must not silently
disable the genuine-wedge path, which is the costlier failure.

TAIL FIRST, never a full parse. Measured on one box: a 400 KB tail of a 281 MB
live transcript resolves the newest assistant timestamp in 1.6 ms (another box
measured 21 ms on a 60 MB file), which is well inside a SessionStart hook
budget. Parsing the whole file is not. When that tail holds no assistant row
the scan goes on backwards, but never past MAX_SCAN_BYTES (see there).

Exit codes (recovery-gate Path D gates on these):
  0  = a recent assistant turn EXISTS  -> SUPPRESS Path D (no recovery)
  1  = no recent assistant turn, or this probe has nothing to say
       (no running-session-id / no transcript) -> do NOT suppress
  2  = error (transcript present but unreadable) -> caller SUPPRESSES
       (guard-487 fail-closed-as-suppressed; agrees with this script family's
       documented fail-open-to-no-recovery contract, so the two rules do not
       conflict here)
JSON verdict on stdout in all cases.
"""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _paths import AGENT_DIR, PROJECT_ROOT  # noqa: E402
from _dt import parse_naive_iso  # noqa: E402 -- guard-1398 SSOT, never raises

# 60, deliberately EQUAL to runner_heartbeat.stale_minutes and strictly BELOW
# runner_heartbeat.wedge_stale_minutes (65).
#
# INVARIANT: assistant_turn_fresh_minutes < wedge_stale_minutes. WHY: Path D
# only reaches this probe once a phase_start has been unclosed for longer than
# wedge_stale (65). If this window were >= that, an assistant turn from the very
# START of the wedge window -- plausibly the turn that WEDGED -- would suppress
# the recovery of its own wedge. Keeping it strictly below guarantees the
# suppressing turn is strictly MORE RECENT than the oldest part of the wedge
# window, so a suppression always rests on activity that post-dates the wedge
# beginning. Guarded by
# test_assistant_turn_freshness.py::test_config_invariant_fresh_below_wedge_stale.
#
# 60 rather than a fourth independent constant: it reuses the fleet's existing
# "how long may a healthy thing go quiet" value (stale_minutes), and a live
# human conversation that has gone a full hour without an assistant turn is not
# meaningfully distinguishable from an absent one.
# Env override: ASSISTANT_TURN_FRESH_MINUTES.
DEFAULT_FRESH_MINUTES = 60.0

# 400 KB. Sized from measurement, not guessed: a 400 KB tail of the live 281 MB
# transcript on a fleet box held 67 assistant rows -- two orders of magnitude more
# than the one needed. A tail that captured ZERO assistant rows would read as
# "no recent turn" and fail toward RECOVERY, so the margin is deliberate.
TAIL_BYTES = 400_000

# TAIL_BYTES is the FIRST window, not the whole reach. Measured 2026-11-28 on a
# reducer's 1.97 GB transcript: right after an autocompact the newest rows are
# the summary and the re-attached files (about 0.6 MB), then a 5.4 MB
# data-flow-records line, so the 400 KB tail held ZERO assistant rows and Path D
# recovered the live, just-compacted reducer to IDLE (recovery-yank-reverse put
# it back ten minutes later). When the window holds no credible assistant row the
# scan continues backwards in _STEP_BYTES reads up to this many bytes from the
# end. It still returns on the first credible row, so a healthy transcript costs
# what it did; only a tail with no assistant row pays for the longer reach.
MAX_SCAN_BYTES = 32 * 2**20
_STEP_BYTES = 2**20


def fresh_threshold_minutes():
    """Env override wins; else aspirations.yaml
    runner_heartbeat.assistant_turn_fresh_minutes; else DEFAULT_FRESH_MINUTES.
    Any error falls back to the default (never raises)."""
    env = os.environ.get("ASSISTANT_TURN_FRESH_MINUTES")
    if env:
        try:
            return float(env)
        except (ValueError, TypeError):
            pass
    try:
        import yaml  # local import keeps module load light + optional
        cfg = SCRIPT_DIR.parent / "config" / "aspirations.yaml"
        with open(cfg, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        val = (data.get("runner_heartbeat") or {}).get("assistant_turn_fresh_minutes")
        if val is not None:
            return float(val)
    except Exception:
        pass
    return DEFAULT_FRESH_MINUTES


def default_transcripts_dir(project_root):
    """``~/.claude/projects/<dashified-project-root>``.

    Claude Code dashifies the absolute project path (``/opt/ayoai-mind`` ->
    ``-opt-ayoai-mind``). Same convention aspirations-rejection-audit.py uses;
    kept as a local helper rather than imported because that module's filename
    is hyphenated and importing it by path to reach one 3-line function would
    cost more than it saves.
    """
    dashified = str(project_root).replace("/", "-").replace("\\", "-")
    return Path(os.path.expanduser("~/.claude/projects")) / dashified


def zakcode_session_doc(sid, project_root, zakcode_home=None):
    """The zakcode session document for ``sid`` when the runner is a zakcode session, else None.

    zakcode keeps ONE JSON document per session (not JSONL) under
    ``$ZAKCODE_HOME/sessions`` (``~/.zakcode/sessions`` when unset) or, for a served
    workspace, ``<workspace>/.zakcode/sessions`` (ADR-0032); its id IS the Mind's
    ``running-session-id``. Measured 2026-08-30 on a zakcode box (coach): the
    Claude Code transcript is absent there BY CONSTRUCTION, so this probe said
    ``no_transcript`` for a reducer that was mid-select with a fresh heartbeat, and
    Path D recovered it to IDLE — the "absent is not liveness" rule, correct for a
    runner on ANOTHER box, read a resident runner's different store as absence. The
    zakcode document is the same kind of evidence the transcript is: independent of
    the diary and of the heartbeat, written by the runner itself.
    """
    homes = []
    override = (zakcode_home or os.environ.get("ZAKCODE_HOME", "")).strip()
    if override:
        homes.append(Path(override))
    homes.append(Path(os.path.expanduser("~/.zakcode")))
    homes.append(Path(project_root) / ".zakcode")
    for home in homes:
        doc = home / "sessions" / ("%s.json" % sid)
        if doc.is_file():
            return doc
    return None


def newest_assistant_timestamp_zakcode(doc_path, now):
    """Newest CREDIBLE assistant-message ``created_at`` in a zakcode session document, or None.

    The document is one JSON object (``messages[].role`` / ``created_at``), so it is
    parsed whole — zakcode compacts it in place, which keeps it small (measured on the
    box above: 100 KB–2 MB with eight sessions live). Credibility rules match the
    transcript scan: non-dict rows skipped, unparseable or future-dated stamps ignored,
    tz-aware stamps normalised by ``parse_naive_iso``. Raises on an unreadable file so
    the caller's present-but-unreadable branch (rc=2, suppress) applies unchanged.
    """
    with open(doc_path, "r", encoding="utf-8") as f:
        doc = json.load(f)
    newest = None
    messages = doc.get("messages") if isinstance(doc, dict) else None
    for m in messages or []:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        ts = parse_naive_iso(m.get("created_at"))
        if ts is None or ts > now:
            continue
        if newest is None or ts > newest:
            newest = ts
    return newest


def newest_assistant_timestamp(transcript_path, now, tail_bytes=TAIL_BYTES,
                               max_bytes=MAX_SCAN_BYTES):
    """Newest CREDIBLE assistant-turn timestamp in the tail, or None.

    Scans backwards from the end and returns on the first match. The first read
    is ``tail_bytes``; while no credible assistant row has turned up the scan
    reads further back, never past ``max(tail_bytes, max_bytes)`` bytes from
    the end, so cost is bounded by that reach and independent of file size.

    Every row-level hazard here is the one phase-wedge-check.py's
    ``last_diary_activity`` documents, re-checked against THIS store rather than
    inherited (the two stores have different writers and different shapes):

    - A line cut by a read's left edge is never parsed half: a byte-offset
      seek lands mid-line, and half a JSON object is not a row. Its bytes are
      carried into the next (earlier) read, and a line still open when the
      reach runs out is dropped.
    - Non-dict rows are skipped -- a bare JSON scalar/array raises
      ``AttributeError`` on ``.get`` otherwise.
    - Rows timestamped AFTER ``now`` are ignored. A future-dated row is not
      evidence anything is alive, and admitting one would permanently suppress
      Path D for this agent.
    - Timestamps are parsed with ``parse_naive_iso`` (guard-1398 SSOT), which is
      load-bearing HERE in a way it is not for the diary: transcript rows are
      tz-AWARE (``2026-08-15T03:49:22.637Z``) while the diary's are naive, so a
      hand-rolled ``fromisoformat`` + naive ``now`` comparison raises
      ``TypeError: can't compare offset-naive and offset-aware`` -- the exact
      regression the diary veto shipped and had to fix. Verified on this box:
      the helper returns UTC-naive for ``Z``, ``+00:00`` and offset forms alike.
    """
    transcript_path = Path(transcript_path)
    size = transcript_path.stat().st_size
    reach = min(size, max(tail_bytes, max_bytes))
    start = size                   # the scanned region is [start, size)
    carry = b""                    # a line cut by the previous read's left edge
    step = tail_bytes
    with open(transcript_path, "rb") as f:
        while size - start < reach:
            n = min(step, reach - (size - start))
            start -= n
            f.seek(start)
            lines = (f.read(n) + carry).split(b"\n")
            # Above the start of the file the first piece may be cut: carry it.
            carry = lines.pop(0) if start > 0 else b""
            for raw in reversed(lines):
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    e = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if not isinstance(e, dict):
                    continue
                if e.get("type") != "assistant":
                    continue
                ts = parse_naive_iso(e.get("timestamp"))
                if ts is None or ts > now:
                    continue       # unparseable, or future-dated -> not credible
                return ts
            step = _STEP_BYTES
    return None


def check(agent_dir=None, transcripts_dir=None, now=None, threshold=None, zakcode_home=None):
    """Return (verdict_dict, exit_code). Never raises."""
    agent_dir = Path(agent_dir) if agent_dir else Path(AGENT_DIR)
    now = now or datetime.now()
    threshold = fresh_threshold_minutes() if threshold is None else float(threshold)
    out = {"threshold_minutes": threshold, "suppress": False,
           "newest_assistant_at": None, "age_minutes": None}

    sid_file = agent_dir / "session" / "running-session-id"
    try:
        sid = sid_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        sid = ""
    if not sid:
        # Nothing to say -- NOT an error, and NOT evidence of a turn.
        out["verdict"] = "no_running_session_id"
        return out, 1
    out["session_id"] = sid

    tdir = Path(transcripts_dir) if transcripts_dir else default_transcripts_dir(PROJECT_ROOT)
    transcript = tdir / ("%s.jsonl" % sid)
    reader = newest_assistant_timestamp
    if not transcript.is_file():
        # A zakcode runner keeps its transcript in a different store on THIS box;
        # only when that is absent too is the runner not here.
        zdoc = zakcode_session_doc(sid, PROJECT_ROOT, zakcode_home)
        if zdoc is None:
            # The common cross-box case: this agent's runner is not on this machine.
            # Absence is not liveness -- do NOT suppress (see module docstring).
            out["verdict"] = "no_transcript"
            out["transcript"] = str(transcript)
            return out, 1
        transcript = zdoc
        reader = newest_assistant_timestamp_zakcode
        out["transcript_kind"] = "zakcode"
    out["transcript"] = str(transcript)

    try:
        ts = reader(transcript, now)
    except Exception as exc:
        # Present but unreadable -> guard-487 fail-closed-as-suppressed.
        out["verdict"] = "unreadable"
        out["error"] = "%s: %s" % (type(exc).__name__, exc)
        return out, 2

    if ts is None:
        out["verdict"] = "no_assistant_turn_in_tail"
        return out, 1

    age = (now - ts).total_seconds() / 60.0
    out["newest_assistant_at"] = ts.isoformat()
    out["age_minutes"] = round(age, 2)
    if age <= threshold:
        out["verdict"] = "recent_assistant_turn"
        out["suppress"] = True
        return out, 0
    out["verdict"] = "no_recent_assistant_turn"
    return out, 1


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--agent-dir", default=None, help="override bound agent dir (tests)")
    ap.add_argument("--transcripts-dir", default=None, help="override projects dir (tests)")
    ap.add_argument("--now", default=None, help="override now, naive ISO (tests)")
    ap.add_argument("--threshold-minutes", default=None, type=float)
    ap.add_argument("--zakcode-home", default=None,
                    help="override $ZAKCODE_HOME for the zakcode session store (tests)")
    args = ap.parse_args()
    now = parse_naive_iso(args.now) if args.now else None
    try:
        verdict, rc = check(agent_dir=args.agent_dir,
                            transcripts_dir=args.transcripts_dir,
                            now=now, threshold=args.threshold_minutes,
                            zakcode_home=args.zakcode_home)
    except Exception as exc:   # belt-and-braces: this probe must never traceback
        verdict, rc = {"verdict": "unreadable", "suppress": False,
                       "error": "%s: %s" % (type(exc).__name__, exc)}, 2
    print(json.dumps(verdict))
    return rc


if __name__ == "__main__":
    sys.exit(main())
