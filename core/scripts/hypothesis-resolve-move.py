#!/usr/bin/env python3
"""Build a resolved hypothesis's merge record and move it to `resolved`.

/review-hypotheses Mode 1 Step 4.1 had the model type the resolution merge by
hand: the outcome fields it judged, plus a fixed block of defaults that depend
only on the record's horizon (replay_metadata, context_quality, the
dual-classification pair copied "VERBATIM" from a helper, reflected: false), and
Step 4.2 piped it to `pipeline-move.sh <id> resolved`. A hand-typed template
drops fields, and the move cannot backfill them: over the 81 resolved records
measured 2026-08-09, 41 carried neither dual-classification shape
(core/config/rationale/dual-classification-shape.md). This script writes the
fixed part; the model supplies only what it judged.

  echo '<json>' | hypothesis-resolve-move.sh <id> [--dry-run]

STDIN (the model's part, one JSON object):
  outcome          CONFIRMED | CORRECTED (required)
  outcome_detail   the resolution summary (required, non-empty)
  node_verdict     survived | refuted | revised | unknown; only on a record with
                   tests_node, and required there on CORRECTED (guard-2728)
  anything else the step built (source_validation, context_consulted,
  reconciliation_candidates, evidence_override, outcome_date, ...) passes through.

WRITTEN BY THE SCRIPT, so refused on stdin: horizon, process_score,
dual_classification, process_quality, replay_metadata, context_quality,
reflected, reflected_date, stage. `surprise` is dropped with a note: the daemon
derives it from outcome and confidence on every write (g-115-3801).

  horizon short/long (or absent): replay_metadata {last_replayed: null,
      replay_count: 0, encoding_score: null, reconsolidation_updates: []},
      context_quality {usefulness: pending, the rest null}, and the pair from
      `reflect-bookkeeping.sh dual-classification` (guard-1604: never by hand),
      written FLAT, the canonical shape, and under process_score as well,
      because goal-selector's dual score reads only the nested copy.
      An absent horizon is written as "short".
  horizon session: none of those three blocks.
  every horizon: reflected false, reflected_date null.

The move goes through `pipeline-move.sh <id> resolved`, so its calibration
capture still fires. The record that wrapper prints is the read-back.

Exit 0 moved (prints a summary: id, stage, horizon, the pair, the derived
surprise, outcome_date); 1 the move was refused (prints the daemon's error, for
example resolution_evidence_required); 2 refused before writing (bad input, an
unreadable record, a missing node_verdict, a read that gave no answer in time);
3 moved, but the printed record lacks or changed a field the script sent, or the
move gave no answer in time and may have landed: read the record before running it
again. --dry-run prints the merge and writes nothing.

  hypothesis-resolve-move.sh <id> --expire 2.6a|4.0 [--dry-run]     (no stdin)

EXPIRY, Mode 1 Steps 2.6a and 4.0 (LLM-reduction item 438). The model still decides
everything that leads to the call: that the outcome is undetermined and, for 2.6a,
that the resolution attempt completed with the channel empty. The script decides
only whether resolves_by has passed, with hypothesis-due-list.py's past_resolves_by
(imported, never restated: any form truncated to its date, strictly before today,
naive UTC; why it is that rule is in that function's docstring), and writes the
merge resolve.md gave for that step:
  2.6a (stage measurement-pending only): {"outcome": "EXPIRED", "outcome_date":
      <today>, "outcome_detail": "Measurement-pending expired: past resolves_by
      (<resolves_by>); channel never produced data (gap_subtype:
      <measurement_gap_subtype>). Auto-expired by Mode 1 Step 2.6a."}, a non-string
      value rendered as JSON (a missing subtype reads null);
  4.0  (stage active or measurement-pending): {"outcome": "EXPIRED"}.
It moves the record with `pipeline-move.sh <id> archived` and checks that the
printed record is archived and carries every field sent. Expiry is one-way:
archived records leave the accuracy stats and Mode 2 for good
(core/config/rationale/hypothesis-expiry.md).
Exit 0 answered: "expired": true (moved, or the merge under --dry-run) or false
(resolves_by is today or later; nothing written); 2 refused, nothing written: an
unreadable record, a stage the step does not expire, or a resolves_by that is
missing or does not parse (never read as passed); 1 and 3 as above.
"""

import argparse
import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _confidence_ledger import VERDICTS  # noqa: E402

# The SHARED PREDICATE lives in hypothesis-due-list.py; load it, never copy it, so the
# due list's PAST_RESOLVES_BY flag and the expiry write cannot disagree.
_DUE_SPEC = importlib.util.spec_from_file_location("hypothesis_due_list",
                                                   SCRIPT_DIR / "hypothesis-due-list.py")
_DUE = importlib.util.module_from_spec(_DUE_SPEC)
_DUE_SPEC.loader.exec_module(_DUE)
past_resolves_by = _DUE.past_resolves_by
resolves_by_date = _DUE.resolves_by_date

OUTCOMES = ("CONFIRMED", "CORRECTED")
SCRIPT_OWNED = ("horizon", "process_score", "dual_classification", "process_quality",
                "replay_metadata", "context_quality", "reflected", "reflected_date", "stage")
EXPIRE_STAGES = {"2.6a": ("measurement-pending",), "4.0": ("active", "measurement-pending")}


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


RUN_TIMEOUT_S = 120


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=RUN_TIMEOUT_S)
    return proc.returncode, proc.stdout, proc.stderr


class Refused(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _tail(rc, so, se):
    return ((se or "").strip() or (so or "").strip())[-600:] or "rc %d" % rc


def _json_obj(text, what):
    try:
        val = json.loads(text)
    except ValueError as exc:
        raise Refused(2, "%s is not JSON (%s)" % (what, exc))
    if not isinstance(val, dict):
        raise Refused(2, "%s is a %s, not a JSON object" % (what, type(val).__name__))
    return val


def _has_tests_node(rec):
    link = rec.get("tests_node")
    return isinstance(link, dict) and isinstance(link.get("key"), str) and bool(link["key"].strip())


def check_supplied(supplied, notes):
    owned = [k for k in SCRIPT_OWNED if k in supplied]
    if owned:
        raise Refused(2, "the script writes %s; leave it out of stdin" % ", ".join(owned))
    if "surprise" in supplied:
        supplied = {k: v for k, v in supplied.items() if k != "surprise"}
        notes.append("surprise dropped: the daemon derives it from outcome and confidence (g-115-3801)")
    if supplied.get("outcome") not in OUTCOMES:
        raise Refused(2, "outcome must be CONFIRMED or CORRECTED, got %r (EXPIRED goes through Step 4.0)"
                      % supplied.get("outcome"))
    detail = supplied.get("outcome_detail")
    if not isinstance(detail, str) or not detail.strip():
        raise Refused(2, "outcome_detail (the resolution summary) is required")
    return supplied


def read_record(run, rec_id):
    rc, so, se = run(_bash("core/scripts/pipeline-read.sh", "--id", rec_id))
    if rc != 0:
        raise Refused(2, "pipeline-read.sh --id %s failed: %s" % (rec_id, _tail(rc, so, se)))
    return _json_obj(so, "pipeline-read.sh --id %s output" % rec_id)


def check_against_record(supplied, rec):
    verdict = supplied.get("node_verdict")
    if _has_tests_node(rec):
        if verdict is None and supplied["outcome"] == "CORRECTED":
            raise Refused(2, "the record carries tests_node and the outcome is CORRECTED: give node_verdict "
                             "(%s); a bare CORRECTED records the node as unknown (guard-2728)" % " | ".join(VERDICTS))
        if verdict is not None and verdict not in VERDICTS:
            raise Refused(2, "node_verdict must be one of %s, got %r" % (", ".join(VERDICTS), verdict))
    elif verdict is not None:
        raise Refused(2, "node_verdict is only for a record with tests_node; this record has none")


def dual_classification(run, outcome, confidence):
    try:
        if isinstance(confidence, bool):
            raise ValueError
        confidence = float(confidence)
    except (TypeError, ValueError):
        raise Refused(2, "the record's confidence is %r, not a number" % (confidence,))
    rc, so, se = run(_bash("core/scripts/reflect-bookkeeping.sh", "dual-classification",
                           "--outcome", outcome, "--confidence", str(confidence)))
    if rc != 0:
        raise Refused(2, "reflect-bookkeeping.sh dual-classification failed: %s" % _tail(rc, so, se))
    out = _json_obj(so, "dual-classification output")
    if not out.get("dual_classification") or out.get("process_quality") is None:
        raise Refused(2, "dual-classification output lacks its two values: %s" % so.strip()[-300:])
    return out["dual_classification"], out["process_quality"]


def build_merge(run, supplied, rec):
    merge = dict(supplied)
    horizon = rec.get("horizon") or "short"
    if not rec.get("horizon"):
        merge["horizon"] = horizon
    if horizon != "session":
        cls, quality = dual_classification(run, supplied["outcome"], rec.get("confidence"))
        merge["replay_metadata"] = {"last_replayed": None, "replay_count": 0,
                                    "encoding_score": None, "reconsolidation_updates": []}
        merge["context_quality"] = {"usefulness": "pending", "most_valuable_source": None,
                                    "least_valuable_source": None, "chain_note": None}
        merge["dual_classification"] = cls
        merge["process_quality"] = quality
        merge["process_score"] = {"dual_classification": cls, "process_quality": quality}
    merge["reflected"] = False
    merge["reflected_date"] = None
    return merge, horizon


def move(run, rec_id, merge):
    return _pipeline_move(run, _bash("core/scripts/pipeline-move.sh", rec_id, "resolved"), rec_id,
                          "resolved", merge)


def expire_move(run, rec_id, merge):
    return _pipeline_move(run, _bash("core/scripts/pipeline-move.sh", rec_id, "archived"), rec_id,
                          "archived", merge)


def _pipeline_move(run, cmd, rec_id, stage, merge):
    try:
        rc, so, se = run(cmd, stdin=json.dumps(merge, ensure_ascii=False))
    except subprocess.TimeoutExpired:
        raise Refused(3, "pipeline-move.sh %s %s gave no answer in %d s and may have landed: read the "
                         "record (pipeline-read.sh --id %s) before running this again"
                      % (rec_id, stage, RUN_TIMEOUT_S, rec_id))
    if rc != 0:
        raise Refused(1, "pipeline-move.sh %s %s refused the move: %s" % (rec_id, stage, _tail(rc, so, se)))
    try:
        written = json.loads(so)
    except ValueError:
        written = None
    if not isinstance(written, dict):
        raise Refused(3, "moved, but pipeline-move.sh printed no JSON record to read back: %s"
                      % (so or "").strip()[-300:])
    return written


def read_back_gaps(merge, written):
    """Keys the script sent that the printed record lacks or holds differently."""
    return sorted(k for k, v in merge.items() if k not in written or written[k] != v)


def run_move(rec_id, stdin_text, dry_run=False, run=default_run):
    """(exit code, printed object). Writes only through pipeline-move.sh."""
    notes = []
    try:
        supplied = check_supplied(_json_obj(stdin_text, "stdin"), notes)
        rec = read_record(run, rec_id)
        check_against_record(supplied, rec)
        merge, horizon = build_merge(run, supplied, rec)
        if dry_run:
            return 0, {"id": rec_id, "dry_run": True, "merge": merge, "notes": notes}
        written = move(run, rec_id, merge)
        gaps = read_back_gaps(merge, written)
        out = {"id": rec_id, "stage": written.get("stage"), "horizon": horizon,
               "dual_classification": written.get("dual_classification"),
               "process_quality": written.get("process_quality"),
               "surprise": written.get("surprise"), "outcome_date": written.get("outcome_date"),
               "notes": notes}
        if gaps:
            out["read_back_missing"] = gaps
            return 3, out
        return 0, out
    except Refused as exc:
        return exc.code, {"id": rec_id, "error": str(exc), "notes": notes}
    except subprocess.TimeoutExpired:  # a read: move() handles the one write
        return 2, {"id": rec_id, "error": "a read gave no answer in %d s; nothing written" % RUN_TIMEOUT_S,
                   "notes": notes}


def _as_text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def build_expiry_merge(step, rec, today):
    """The merge resolve.md gave for this step, field for field."""
    if step == "4.0":
        return {"outcome": "EXPIRED"}
    return {"outcome": "EXPIRED", "outcome_date": today.isoformat(),
            "outcome_detail": "Measurement-pending expired: past resolves_by (%s); channel never produced "
                              "data (gap_subtype: %s). Auto-expired by Mode 1 Step 2.6a."
                              % (_as_text(rec.get("resolves_by")), _as_text(rec.get("measurement_gap_subtype")))}


def run_expire(rec_id, step, dry_run=False, run=default_run, today=None):
    """(exit code, printed object) for --expire. Writes only through pipeline-move.sh <id> archived,
    and only when past_resolves_by says the deadline has passed."""
    today = today or date.today()
    try:
        rec = read_record(run, rec_id)
        stage = rec.get("stage")
        if stage not in EXPIRE_STAGES[step]:
            raise Refused(2, "Step %s expires a %s record; this one is %r: nothing written"
                          % (step, " or ".join(EXPIRE_STAGES[step]), stage))
        rb = rec.get("resolves_by")
        if rb is None or rb == "":
            raise Refused(2, "the record has no resolves_by, so there is no deadline to pass: not expired, "
                             "nothing written")
        if resolves_by_date(rec) is None:
            raise Refused(2, "resolves_by %r does not parse as a date: not expired, nothing written" % (rb,))
        base = {"id": rec_id, "step": step, "resolves_by": rb, "today": today.isoformat()}
        if not past_resolves_by(rec, today):
            return 0, dict(base, expired=False,
                           reason="resolves_by is today or later (it means the end of its day): nothing written")
        merge = build_expiry_merge(step, rec, today)
        if dry_run:
            return 0, dict(base, expired=True, dry_run=True, merge=merge)
        written = expire_move(run, rec_id, merge)
        gaps = read_back_gaps(merge, written) + (["stage"] if written.get("stage") != "archived" else [])
        out = dict(base, expired=True, stage=written.get("stage"), outcome=written.get("outcome"))
        if gaps:
            out["read_back_missing"] = gaps
            return 3, out
        return 0, out
    except Refused as exc:
        return exc.code, {"id": rec_id, "step": step, "error": str(exc)}
    except subprocess.TimeoutExpired:  # the read: expire_move handles the one write
        return 2, {"id": rec_id, "step": step,
                   "error": "a read gave no answer in %d s; nothing written" % RUN_TIMEOUT_S}


def read_stdin_bounded(timeout_s=10.0):
    """All of stdin, or "" on a tty or an open pipe that never reaches EOF.

    A backgrounded call inherits a stdin nobody writes to, and a bare read
    then blocks for the tool's whole timeout (experience.py
    _read_optional_stdin, g-115-1232). A thread, because select() does not
    work on Windows pipes. "" then fails as "stdin is not JSON", exit 2.
    """
    if sys.stdin.isatty():
        return ""
    import threading
    box = {"data": ""}

    def _reader():
        try:
            box["data"] = sys.stdin.read()
        except Exception:
            pass

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    t.join(timeout_s)
    return "" if t.is_alive() else box["data"]


def main(argv=None, run=default_run, stdin=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rec_id")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--expire", choices=sorted(EXPIRE_STAGES),
                    help="Mode 1 Step 2.6a or 4.0: expire the record if resolves_by has passed (no stdin)")
    args = ap.parse_args(argv)
    if args.expire:
        code, out = run_expire(args.rec_id, args.expire, args.dry_run, run)
    else:
        text = read_stdin_bounded() if stdin is None else stdin
        code, out = run_move(args.rec_id, text, args.dry_run, run)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
