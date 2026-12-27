#!/usr/bin/env python3
"""Record one Program-alignment verdict: the board post plus the streak bookkeeping.

aspirations-select's Self-Alignment Check asks the model, in-turn, whether the
top-ranked goal serves world/program.md. That judgment stays with the model.
What followed it was bookkeeping the model did by hand in up to five calls:
post `goal=...; aligned=...; note=...` to the findings board, read
program_misalignment_streak, add one or reset to zero, write it back, and at
three in a row set boost_generative_sparks and reset the streak. This script
does all of it from the verdict.

    bash core/scripts/program-alignment-record.sh --goal g-1-01 --aligned false --note "..."

Slots written (working memory, via wm-set.sh):
  program_misalignment_streak  0 on an aligned verdict; +1 on a misaligned one,
                               back to 0 once it reaches --threshold (default 3)
  boost_generative_sparks      true when the streak reaches --threshold; the
                               spark phase is its consumer and clears it
A missing streak slot (wm-read prints null) counts as 0. An unreadable one is
NOT treated as 0: the streak is left alone and the summary says why, since a
guessed zero would silently restart the count (rb-353).

The board post failing does not stop the streak update, and the reverse; each
is reported in the printed JSON summary. Always exits 0. --dry-run computes
everything and writes nothing.

After a verdict that is not --dry-run, one row goes to
agents/<agent>/program-alignment-features.jsonl: the verdict and note with the
sha of the world/program.md it was judged against and, when the scorer's
verdict sidecar names this goal as its top pick, its score and top five (item
517, training data for a later model; nothing reads it yet). A failed log is one
stderr line and changes no output, write or exit code.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

STREAK = "program_misalignment_streak"
BOOST = "boost_generative_sparks"
DEFAULT_THRESHOLD = 3
# agents/<agent>/: one row per verdict, with what it was judged against (item 517).
# Nothing reads it yet.
FEATURES_NAME = "program-alignment-features.jsonl"
NOTE_CHARS = 1000


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def parse_bool(text):
    t = str(text).strip().lower()
    if t in ("true", "yes", "1", "aligned"):
        return True
    if t in ("false", "no", "0", "misaligned"):
        return False
    raise argparse.ArgumentTypeError("--aligned must be true or false, got %r" % text)


def parse_streak(raw):
    """Return the current streak from wm-read output, or raise ValueError."""
    val = json.loads(raw.strip() or "null")
    if val is None:
        return 0
    if isinstance(val, bool):
        raise ValueError("streak slot holds a boolean: %r" % val)
    return int(val)


def next_state(current, aligned, threshold):
    """(new_streak, boost_fired) for one verdict."""
    if aligned:
        return 0, False
    nxt = current + 1
    if nxt >= threshold:
        return 0, True
    return nxt, False


def board_body(goal, aligned, note):
    note = " ".join(str(note).split())
    return "goal=%s; aligned=%s; note=%s" % (goal, "true" if aligned else "false", note)


def record(goal, aligned, note, threshold=DEFAULT_THRESHOLD, dry_run=False, run=default_run):
    out = {"goal": goal, "aligned": aligned, "dry_run": dry_run}
    body = board_body(goal, aligned, note)

    if dry_run:
        out["board"] = {"would_post": body}
    else:
        rc, so, se = run(_bash("core/scripts/board-post.sh", "--channel", "findings",
                               "--type", "finding", "--tags", "program-alignment"), body)
        out["board"] = ({"posted": True, "id": so.strip()} if rc == 0 else
                        {"posted": False, "error": (se or so).strip()[-200:]})

    if aligned:
        current = None              # an aligned verdict resets without reading
    else:
        rc, so, se = run(_bash("core/scripts/wm-read.sh", STREAK, "--json"))
        try:
            if rc != 0:
                raise ValueError((se or so).strip()[-200:] or "wm-read rc %d" % rc)
            current = parse_streak(so)
        except ValueError as exc:
            out["streak"] = {"updated": False, "error": "unreadable streak: %s" % exc}
            return out
    new, boost = next_state(current or 0, aligned, threshold)
    out["streak"] = {"before": current, "after": new}
    out["boost_fired"] = boost

    if dry_run:
        return out
    writes = []
    if boost:
        writes.append((BOOST, "true"))
    writes.append((STREAK, str(new)))
    errors = []
    for slot, value in writes:
        rc, so, se = run(_bash("core/scripts/wm-set.sh", slot), value)
        if rc != 0:
            errors.append("%s: %s" % (slot, (se or so).strip()[-200:] or "rc %d" % rc))
    out["streak"]["updated"] = not errors
    if errors:
        out["streak"]["errors"] = errors
    return out


def _sidecar(agent_dir, goal):
    """(state, verdict) of the scorer's verdict sidecar: matched (its top pick is
    this goal), other_goal, absent or unreadable. Read in-process, never through
    `run`."""
    from _paths import SESSION_DIRNAME
    path = Path(agent_dir) / SESSION_DIRNAME / "scorer-verdict.json"
    if not path.exists():
        return "absent", None
    try:
        verdict = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unreadable", None
    if not isinstance(verdict, dict):
        return "unreadable", None
    return ("matched" if verdict.get("top_goal_id") == goal else "other_goal"), verdict


def feature_row(goal, aligned, note):
    """The row for one verdict. program_sha and program_chars are null when
    world/program.md is unreadable, never a guessed value; top_score and top_5
    are null unless the sidecar's top pick is this goal. The note is checked
    whole and then capped; one holding a key-shaped token or a 41-character
    hex run is withheld by name."""
    import hashlib
    from datetime import datetime
    import _judgment_log as jl
    from _paths import AGENT_DIR, WORLD_DIR
    try:
        program = (Path(WORLD_DIR) / "program.md").read_bytes()
    except (OSError, TypeError):
        program = None
    state, verdict = _sidecar(AGENT_DIR, goal) if AGENT_DIR else ("absent", None)
    matched = state == "matched"
    row = jl.withhold({
        "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "agent": AGENT_DIR.name if AGENT_DIR else None,
        "goal_id": goal, "aligned": aligned, "note": " ".join(str(note).split()),
        # 16 hex characters, under the 41-character withhold rule
        "program_sha": None if program is None else hashlib.sha256(program).hexdigest()[:16],
        "program_chars": None if program is None else len(program.decode("utf-8", "replace")),
        "sidecar": state, "sidecar_ts": verdict.get("ts") if verdict else None,
        "top_score": verdict.get("top_score") if matched else None,
        "top_5": verdict.get("top_5") if matched else None,
    }, ("note",))
    row["note"] = jl.clip(row["note"], NOTE_CHARS)
    return row


def log_features(goal, aligned, note):
    """Append the verdict's row. Never raises: why nothing was logged, or None."""
    try:
        import _judgment_log as jl
        import body_manners
        if body_manners.body_present():
            return None  # a member's home: the rows never leave it, and the erase misses them
        from _paths import AGENT_DIR
        path, why = jl.store(AGENT_DIR, FEATURES_NAME)
        if path is None:
            return why
        row = feature_row(goal, aligned, note)
        return jl.append(path, [row],
                         lambda r: (r.get("goal_id"), r.get("sidecar_ts") or r.get("ts")))
    except Exception as exc:  # noqa: BLE001 - fail-open: this script's report stands
        return "%s: %s" % (type(exc).__name__, str(exc)[:200])


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--goal", required=True, help="the top-ranked goal id the verdict is about")
    ap.add_argument("--aligned", required=True, type=parse_bool)
    ap.add_argument("--note", default="", help="brief justification or dissent")
    ap.add_argument("--threshold", type=int, default=DEFAULT_THRESHOLD)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    print(json.dumps(record(args.goal, args.aligned, args.note, max(1, args.threshold),
                            args.dry_run, run)))
    if not args.dry_run:
        # Item 517: the verdict's training row, after the board post and the
        # streak writes. Fail-open: a failed log is one stderr line and changes
        # no output, write or exit code.
        problem = log_features(args.goal, args.aligned, args.note)
        if problem:
            print("[program-alignment-record] features NOT LOGGED (%s); "
                  "the verdict above stands" % problem, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
