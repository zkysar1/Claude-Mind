#!/usr/bin/env python3
"""goal-deferred-outcome-append: add ONE deferred_outcomes entry to a carrier goal ().

    goal-deferred-outcome-append.sh [--source world|agent] <carrier-goal-id> --from-goal <goal-id>
        [--outcome-index N] (--text <text> | --text-file <path> | --text-stdin)
        [--deferred-by <name>] [--deferred-at <timestamp>]

A goal that closes with an outcome it could not measure pushes that outcome into a later goal, the
CARRIER. The carrier owes it: it cannot close while the entry has no disposition (goal-schemas.md,
"Deferred Outcomes"). This is the writer for the DEFERRING side. The carrier's own closer answers
entries with aspirations-update-goal.sh, never with this script.

WHY IT SENDS {"append": <entry>} AND NEVER THE WHOLE LIST. Adding an entry by reading the list and
writing it back whole is a read-modify-write across two calls with nothing holding the goal between
them. A peer that appends in that window is overwritten, and a closer that answers an entry in it has
its answer reverted: the write-path check refuses a list that DROPS an entry, and cannot see an answer
that went back to unanswered. The append form is composed by the write path itself while it holds the
goal lock (gates.deferred_outcomes.resolve_append), so concurrent appenders all land and no answer is
touched. There is no retry loop here because there is nothing to retry: the lock is the daemon's.

REFUSED, WITH NOTHING WRITTEN: a malformed entry, an entry carrying an answer (disposition, evidence,
re_deferred_to, addressed_by, addressed_at), a repeat of an obligation the carrier already holds (the
same from_goal and outcome_index, or the same text when there is no index), and a carrier whose field
is not a list. The entry rules have ONE home, gates/deferred_outcomes.py: this script checks the entry
with it before it sends anything, and the write path checks it again under the lock.

VERIFIED BY AN INDEPENDENT READ, never by the write's echo (rb-2648): the carrier is read back and
must hold exactly one entry with this deferral. The wrapper's exit code is not the store of record
either, so a nonzero exit over an entry that did land is reported as landed.

EXIT CODES (the family goal-field-append.py shares)
  0  landed and verified
  2  usage: a bad argument, an unreadable --text-file, a first argument that is not a goal id
  5  the entry was refused and NOTHING was written (the problems are named)
  6  the write failed and the carrier does not show the entry
  7  the write returned but the entry could not be confirmed. Read the carrier before retrying: a
     retry of an entry that did land is refused as a repeat
"""
from __future__ import annotations

import argparse
import datetime as _dt
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from _path_helpers import normalize_msys_path  # noqa: E402  (a /c/... --text-file, rb-12388)
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580/581: never bare "bash")
from gates.closure_evidence import CARRIER_ID_RE  # noqa: E402  (the goal-id grammar has one home)
from gates.deferred_outcomes import APPEND_KEY, FIELD, REQUIRED_KEYS, append_problems  # noqa: E402


def _load_gfa():
    # goal-field-append.py owns the full-record read rules (exactly one live copy, never a projected
    # record, guard-1251) and the store-wrapper runner; reuse them rather than keep a second copy.
    spec = importlib.util.spec_from_file_location("goal_field_append", SCRIPTS / "goal-field-append.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_gfa = _load_gfa()

RC_OK = _gfa.RC_OK
RC_USAGE = _gfa.RC_USAGE
RC_VALUE_SHAPE = _gfa.RC_VALUE_SHAPE
RC_WRITE_FAILED = _gfa.RC_WRITE_FAILED
RC_VERIFY_FAILED = _gfa.RC_VERIFY_FAILED

# A daemon that predates the append form hands {"append": ...} to the whole-list check, which says this.
STALE_DAEMON = "must be a list of entry objects, got dict"
_BODY_START = re.compile(r"(?m)^\{")


def _die(code: int, msg: str, **extra):
    print(json.dumps({"ok": False, "rc": code, "error": msg, **extra}, indent=2, ensure_ascii=False),
          file=sys.stderr)
    sys.exit(code)


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _text_from(args) -> str:
    """The outcome text, however it was handed over. Surrounding whitespace is not part of it."""
    if args.text is not None:
        raw = args.text
    elif args.text_file is not None:
        try:
            # Under MSYS_NO_PATHCONV=1 a Git Bash caller's /c/... path reaches Windows python unconverted,
            # which reads it as C:\c\... (rb-12388); normalize_msys_path converts it only when C:/... exists.
            raw = Path(normalize_msys_path(args.text_file)).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            _die(RC_USAGE, f"cannot read --text-file {args.text_file}: {exc}")
    else:
        if sys.stdin.isatty():
            _die(RC_USAGE, "--text-stdin was passed but stdin is a terminal, so there is nothing to read. "
                           "Pipe the text in or use --text-file (refusing rather than blocking, guard-3173)")
        try:
            raw = sys.stdin.buffer.read().decode("utf-8")
        except UnicodeDecodeError as exc:
            _die(RC_USAGE, f"--text-stdin is not UTF-8: {exc}")
    return raw.replace("\r\n", "\n").strip()


def gate_problems(output: str):
    """The problems the carrier's gate named in a refusal, or None when the refusal was not the gate's."""
    for match in _BODY_START.finditer(output):
        try:
            body = json.JSONDecoder().raw_decode(output[match.start():])[0]
        except ValueError:
            continue
        if isinstance(body, dict) and body.get("error") == "deferred_outcomes_invalid":
            problems = body.get("problems")
            return [str(p) for p in problems] if isinstance(problems, list) and problems else [str(body.get("detail"))]
    return None


def _deferral(entry: dict) -> dict:
    """What the deferring side wrote. The carrier's closer may have answered the entry since, so the
    answer keys are not compared."""
    return {key: entry.get(key) for key in REQUIRED_KEYS + ("outcome_index",)}


def held_once(entries, entry: dict) -> bool:
    """True when the list holds exactly one entry carrying this deferral."""
    if not isinstance(entries, list):
        return False
    want = _deferral(entry)
    return sum(1 for e in entries if isinstance(e, dict) and _deferral(e) == want) == 1


def _stored_entries(goal_id: str, source: str):
    """The carrier's list as an independent read shows it, or None when the read cannot be made."""
    try:
        value = _gfa.read_goal(goal_id, source).get(FIELD)
    except SystemExit:
        return None
    return value if isinstance(value, list) else []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="goal-deferred-outcome-append.py", allow_abbrev=False,
        description="Add ONE deferred_outcomes entry to a carrier goal, under the goal lock.")
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    ap.add_argument("goal_id", help="the CARRIER: the goal the outcome is deferred TO")
    ap.add_argument("--from-goal", required=True, help="the goal that defers the outcome")
    ap.add_argument("--outcome-index", type=int, default=None,
                    help="which of that goal's verification outcomes this is (1-based); without it the text is the identity")
    given = ap.add_mutually_exclusive_group(required=True)
    given.add_argument("--text", help="the outcome as the deferring goal wrote it")
    given.add_argument("--text-file", help="read the text from this UTF-8 file")
    given.add_argument("--text-stdin", action="store_true", help="read the text from stdin")
    ap.add_argument("--deferred-by", default=None, help="who defers it (default: $MIND_AGENT)")
    ap.add_argument("--deferred-at", default=None, help="when (default: now, naive UTC)")
    args = ap.parse_args(argv)

    if not CARRIER_ID_RE.fullmatch(args.goal_id):
        _die(RC_USAGE, f"{args.goal_id!r} is not a goal id: the first argument is the CARRIER, the goal the "
                       "outcome is deferred to")

    entry = {"from_goal": args.from_goal}
    if args.outcome_index is not None:
        entry["outcome_index"] = args.outcome_index
    entry["text"] = _text_from(args)
    entry["deferred_at"] = args.deferred_at or _now()
    entry["deferred_by"] = args.deferred_by or os.environ.get("MIND_AGENT") or ""

    # The same check the write path runs under the lock, here before anything is sent. The stored list is
    # unknown at this point, so a repeat is the write path's to find.
    problems = append_problems(entry, None)
    if problems:
        _die(RC_VALUE_SHAPE, "refusing to write, nothing was written: " + "; ".join(problems), problems=problems)

    res = _gfa._run(bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", args.source, "--value-stdin",
                             args.goal_id, FIELD), input=json.dumps({APPEND_KEY: entry}))
    output = (res.stdout or "") + (res.stderr or "")

    if res.returncode != 0:
        named = gate_problems(output)
        if named is not None:
            hint = ""
            if any(STALE_DAEMON in p for p in named):
                hint = (" This daemon predates the append form (g-115-15631): restart it with "
                        "bash core/scripts/mind-api-start.sh --restart")
            _die(RC_VALUE_SHAPE, "the carrier refused the entry, nothing was written: " + "; ".join(named) + hint,
                 problems=named)

    echo = None
    if res.returncode == 0:
        try:
            echo = _gfa._parse_json_tail(res.stdout).get(FIELD)
        except Exception:  # noqa: BLE001 - the echo is one signal of two; the read below decides
            echo = None
    landed_echo = held_once(echo, entry) if isinstance(echo, list) else None
    stored = _stored_entries(args.goal_id, args.source)
    landed_read = held_once(stored, entry) if stored is not None else None

    if res.returncode != 0 and landed_read is not True:
        # [_paths] warnings print ahead of the daemon's error body and could fill the whole cut ().
        detail = "\n".join(ln for ln in output.splitlines()
                           if not ln.startswith("[_paths] WARN")).strip() or output.strip()
        _die(RC_WRITE_FAILED, f"write failed (rc={res.returncode}) and an independent read of the carrier does "
                              f"not show the entry: {detail[:400]}{' [cut]' if len(detail) > 400 else ''}")
    if landed_echo is not True and landed_read is not True:
        _die(RC_VERIFY_FAILED, "the write returned but the carrier could not be confirmed to hold exactly one "
                               "entry with this deferral. Read the carrier's deferred_outcomes before retrying: a "
                               "retry of an entry that did land is refused as a repeat")

    if landed_read is True and landed_echo is True:
        confirm = "agreed"
    elif landed_read is True:
        confirm = "agreed (the write's own reply did not show the entry; the independent read does)"
    elif landed_read is None:
        confirm = "unavailable: the confirmation read could not be made"
    else:
        confirm = "LAGGING: the independent read does not yet show the entry (own-cloud lag, guard-1122)"
    entries = stored if stored is not None else echo
    print(json.dumps({"ok": True, "changed": True, "goal_id": args.goal_id, "field": FIELD, "source": args.source,
                      "entry": entry, "entry_count": len(entries), "confirm_read": confirm}, indent=2,
                     ensure_ascii=False))
    return RC_OK


if __name__ == "__main__":
    sys.exit(main())
