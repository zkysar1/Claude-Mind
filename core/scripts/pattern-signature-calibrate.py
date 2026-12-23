#!/usr/bin/env python3
"""Pattern-signature calibration rules in one call (aspirations-evolve).

    bash core/scripts/pattern-signature-calibrate.sh [--json]
    bash core/scripts/pattern-signature-calibrate.sh --input FILE --session-count N

aspirations-evolve's "Pattern Signature Calibration" sub-phase used to have the
model read every active signature (73 of them on 2026-08-10) and apply three
rules by hand. This script applies the rules and prints only the signatures a
rule flags, with the counts behind each flag. It decides nothing and writes
nothing: proposing a condition change, running the guard-4715 history check and
setting validation_status stay with the caller.

The rules (live schema: outcome_stats.{confirmed,total,accuracy}):

  tighten   last_matched is not None AND accuracy < 0.80 AND total >= 3
  stale     last_matched is not None AND total == 0
            AND sessions_since_creation > 10
  graduate  confirmed >= 5 AND accuracy >= 0.90 AND not yet validated

Why each reads as it does (moved here from the skill, where it was HTML comments):

* The `last_matched is not None` gate on tighten and stale (g-115-3516 SITE 2,
  2026-08-10). `last_matched` is the recorder's own unconditional stamp, so it
  proves the pattern was ever measured. Without it a calibration pass flagged
  sig-49 for TIGHTENING when it had never been measured at all. Non-null on 50
  of 94 records that day. guard-1641 is the general class. Signatures the gate
  skips are counted in the output, not hidden.

* sessions_since_creation is session_count (aspirations meta) minus the
  record's `created_session`. A record with no `created_session`, or a run where
  the meta cannot be read, cannot be measured; it is listed as
  `stale_unmeasured`, never flagged and never silently dropped. The threshold is
  strict `> 10`, as aspirations-evolve has always written it (reflect-maintain's
  retirement sweep uses `>= 10` for its own, different question).

* GRADUATE is exposed to seeded counters, and the proposed fix is refuted.
  A seeder setting total=5 and confirmed=5 reaches graduate with zero
  independent tests. Gating on `total > sample_size` was surveyed and fails:
  sample_size is present on 17 of 94 records, and not consistently a
  formation count (sig-12: sample_size=81 against total=3). The durable fix is
  stopping `add` from seeding counters (SITE 1), which needs a create-only
  validation hook that does not exist (guard-2475: the shared spec validates the
  whole record on set_field too, so refusing seeded counters there would freeze
  the 55 of 94 records that already have total > 0). Until then the guard-4715
  history check before graduating is the protection.

* The old fourth rule, `utilization.retrieval_count >= 10 AND total < 2`, stays
  retired (g-029-82). It was first retired as unmeasurable; on 2026-08-10, 86 of
  94 records did carry `utilization.retrieval_count`, so it is now measurable
  but UNSAFE: it would prune patterns whose low total is missing outcome
  tracking (14 of 19 active patterns were unwired on 2026-06-14, g-115-1441),
  not failure. Never prune on a low total unless outcome-recording is wired for
  that pattern (guard-575, or a sig-NNN auto-probe). A right conclusion resting
  on a falsified premise fails in exactly that direction (guard-1922).

Exit codes: 0 = rules applied (including a genuine zero flags). 2 = the store or
an input could not be read; nothing is printed on stdout, so an unreadable store
never reads as a clean one.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _paths import PROJECT_ROOT  # type: ignore  # noqa: E402
from _runtime_bash import BASH  # type: ignore  # noqa: E402  # guard-580

TIGHTEN_ACCURACY = 0.80
TIGHTEN_MIN_TOTAL = 3
STALE_SESSIONS = 10
GRADUATE_CONFIRMED = 5
GRADUATE_ACCURACY = 0.90


class ReadError(Exception):
    pass


def _run_wrapper(name, *argv):
    script = Path(PROJECT_ROOT) / "core" / "scripts" / name
    try:
        cp = subprocess.run([BASH, script.as_posix(), *argv], capture_output=True,
                            text=True, encoding="utf-8", timeout=180, cwd=str(PROJECT_ROOT))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReadError(f"{name}: {type(exc).__name__}") from None
    if cp.returncode != 0:
        raise ReadError(f"{name} rc={cp.returncode}: {cp.stderr.strip()[:160]}")
    return cp.stdout


def _parse_list(text, where):
    try:
        data = json.loads(text)
    except ValueError:
        raise ReadError(f"{where} printed {len(text)} bytes that are not JSON") from None
    if not isinstance(data, list):
        raise ReadError(f"{where} is not a JSON list")
    return data


def load_records(input_path):
    if input_path:
        try:
            text = Path(input_path).read_text(encoding="utf-8")
        except OSError as exc:
            raise ReadError(f"{input_path}: {type(exc).__name__}") from None
        return _parse_list(text, input_path)
    return _parse_list(_run_wrapper("pattern-signatures-read.sh", "--active"),
                       "pattern-signatures-read.sh --active")


def load_session_count():
    """Current session_count, or None when the meta cannot be read."""
    try:
        meta = json.loads(_run_wrapper("aspirations-read.sh", "--meta"))
    except (ReadError, ValueError):
        return None
    value = meta.get("session_count") if isinstance(meta, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def calibrate(records, session_count):
    out = {"active": 0, "session_count": session_count,
           "tighten": [], "stale": [], "graduate": [],
           "stale_unmeasured": [], "schema_missing": [], "skipped_unmatched": 0}
    for rec in records:
        if not isinstance(rec, dict) or rec.get("status") != "active":
            continue
        out["active"] += 1
        sid = str(rec.get("id", "?"))
        stats = rec.get("outcome_stats")
        stats = stats if isinstance(stats, dict) else {}
        acc, total, confirmed = (_num(stats.get(k)) for k in ("accuracy", "total", "confirmed"))
        if acc is None or total is None or confirmed is None:
            out["schema_missing"].append(sid)
            continue
        row = {"id": sid, "name": rec.get("name", ""), "accuracy": acc, "total": total,
               "confirmed": confirmed, "validation_status": rec.get("validation_status")}
        matched = rec.get("last_matched") is not None
        would_tighten = acc < TIGHTEN_ACCURACY and total >= TIGHTEN_MIN_TOTAL
        if matched and would_tighten:
            out["tighten"].append(row)
        if total == 0 and matched:
            created = _num(rec.get("created_session"))
            if created is None or session_count is None:
                out["stale_unmeasured"].append(sid)
            elif session_count - created > STALE_SESSIONS:
                out["stale"].append(dict(row, sessions_since_creation=session_count - created))
        if not matched and (would_tighten or total == 0):
            out["skipped_unmatched"] += 1
        if (confirmed >= GRADUATE_CONFIRMED and acc >= GRADUATE_ACCURACY
                and rec.get("validation_status") != "validated"):
            out["graduate"].append(row)
    return out


def _line(row):
    extra = (f" sessions_since_creation={row['sessions_since_creation']}"
             if "sessions_since_creation" in row else "")
    return (f"  {row['id']} {row['name']}: accuracy={row['accuracy']} "
            f"confirmed={row['confirmed']}/{row['total']} "
            f"validation_status={row['validation_status']}{extra}")


def render(res):
    sc = res["session_count"]
    lines = [f"active signatures: {res['active']}  session_count: "
             f"{sc if sc is not None else 'unreadable'}"]
    labels = (("tighten", "TIGHTEN (accuracy < 0.80, total >= 3)"),
              ("stale", "STALE, consider loosening (total == 0, > 10 sessions old)"),
              ("graduate", "GRADUATE to validated (confirmed >= 5, accuracy >= 0.90)"))
    for key, label in labels:
        lines.append(f"{label}: {len(res[key])}")
        lines.extend(_line(r) for r in res[key])
    if res["stale_unmeasured"]:
        lines.append("never recorded, age unmeasurable (no created_session or no "
                     "session_count), not flagged: " + ", ".join(res["stale_unmeasured"]))
    if res["skipped_unmatched"]:
        lines.append(f"skipped by the last_matched gate (never measured): "
                     f"{res['skipped_unmatched']}")
    if res["schema_missing"]:
        lines.append("outcome_stats incomplete, not evaluated: " + ", ".join(res["schema_missing"]))
    if res["tighten"] or res["stale"] or res["graduate"]:
        lines.append("Before acting on any flag, run the guard-4715 history check.")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Apply the pattern-signature calibration rules.")
    ap.add_argument("--input", help="JSON list of signature records (default: the live store)")
    ap.add_argument("--session-count", type=int, help="current session_count (default: aspirations meta)")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    try:
        records = load_records(args.input)
    except ReadError as exc:
        print(f"[pattern-signature-calibrate] cannot read signatures: {exc}", file=sys.stderr)
        return 2
    sc = args.session_count if args.session_count is not None else load_session_count()
    res = calibrate(records, sc)
    print(json.dumps(res, indent=2) if args.json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
