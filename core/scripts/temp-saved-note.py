#!/usr/bin/env python3
"""temp-saved-note.py — mark a temp/ note a script has already saved, and move it out.

WHY THIS EXISTS
---------------
A closer writes its closure note to agents/<agent>/temp/<file> and hands it to
`iteration-close.sh --summary-file` or `goal-field-append.sh --value-file`. The
text then lives in the goal record, but the file stays in temp/ undecided, so
/drain-temp spends a model review on each one to conclude what a read-back can
show: the record already holds it. Fresh-eyes briefings were the one kind
already moved out by a script (fresh-eyes-program Phase 8 Step 1.5); this does
the same for every note a script has saved.

TWO STEPS, ON PURPOSE
---------------------
  record        called by the two writers right after a write that succeeded.
                Checks that FILE is a top-level item of the bound agent's temp/
                and that the goal record now holds FILE's text verbatim (CR
                dropped, ends trimmed), then records an `encode` decision with
                where = the goal id through temp-decisions.sh. It does NOT move
                the file: a refused close is re-run with the same --summary-file,
                and a moved file would turn that retry into "not found".
  move-decided  called by /drain-temp before its census. Moves into temp/drained/
                each file whose decision in force is an `encode` written by
                `record` (its why starts with WHY_PREFIX), whose content still
                matches that decision and which is out of flight (untouched for
                the review's 120 minutes). No-clobber: a same-named file already
                in drained/ that is identical gets a `discard` decision instead,
                and one that differs is moved under a dated name.

The decision log stays the one record (temp_decisions.py); this script only
writes to it through `decide`, so every check that command makes still holds.

FAIL-OPEN. `record` never fails its caller: any error prints one line to stderr
and exits 0, and the file simply stays for the review, which is today's path.

CLI (through temp-saved-note.sh so _paths.sh resolves python3)
---
  record --file PATH --goal ID [--caller NAME] [--temp-dir PATH]
  move-decided [--dry-run] [--json] [--temp-dir PATH]
  --selftest
"""
import argparse
import filecmp
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import temp_decisions as td  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash" argv[0])

WHY_PREFIX = "saved verbatim into goal "
GOAL_ID = re.compile(r"^g-\d+-\d+$")


def _norm(text):
    return text.replace("\r", "").strip()


def _strings(value):
    """Every string inside a goal record, at any depth."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def read_goal(goal_id):
    """The goal's record from aspirations-query.sh --full, or None. The same
    single-goal query closure-evidence-write.sh uses (no --source: the endpoint
    reads both queues)."""
    try:
        out = subprocess.run(
            bash_cmd(SCRIPT_DIR / "aspirations-query.sh", "--goal-field", "id", goal_id, "--full"),
            capture_output=True, text=True, encoding="utf-8", timeout=60).stdout
        rows = json.loads(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    for row in rows or []:
        if isinstance(row, dict) and row.get("id") == goal_id:
            return row
    return None


def decide(temp_dir, records):
    """Record decisions through temp_decisions.py decide. Returns (ok, detail)."""
    try:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT_DIR / "temp_decisions.py"), "--temp-dir", str(temp_dir), "decide"],
            input=json.dumps(records), capture_output=True, text=True, encoding="utf-8", timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return proc.returncode == 0, (proc.stdout.strip() or proc.stderr.strip())


def cmd_record(args, reader=read_goal):
    temp_dir = td.resolve_temp_dir(args.temp_dir)
    if temp_dir is None or not GOAL_ID.match(args.goal or ""):
        return 0
    try:
        path = Path(args.file).resolve()
        if path.parent != temp_dir.resolve() or not path.is_file():
            return 0  # not a staged temp note: nothing to do, and nothing to say
    except OSError:
        return 0
    name = path.name
    if not td.valid_item_name(name):
        return 0
    try:
        text = _norm(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return 0
    if not text:
        return 0
    record = reader(args.goal)
    if record is None:
        print(f"[temp-saved-note] {name}: could not read {args.goal} back; left for review", file=sys.stderr)
        return 0
    if not any(text in _norm(s) for s in _strings(record)):
        print(f"[temp-saved-note] {name}: {args.goal}'s record does not hold its text; left for review",
              file=sys.stderr)
        return 0
    why = f"{WHY_PREFIX}{args.goal} by {args.caller}; the record read back with its text"
    ok, detail = decide(temp_dir, [{"item": name, "decision": "encode", "where": args.goal, "why": why}])
    if ok:
        print(f"[temp-saved-note] {name}: recorded encode (where={args.goal}); /drain-temp moves it out",
              file=sys.stderr)
    else:
        print(f"[temp-saved-note] {name}: decision not recorded ({detail[:200]}); left for review",
              file=sys.stderr)
    return 0


def _move(src, dst):
    """No-clobber move: link then unlink, so an existing dst is never replaced."""
    os.link(src, dst)
    os.unlink(src)


def cmd_move_decided(args):
    temp_dir = td.resolve_temp_dir(args.temp_dir)
    if temp_dir is None or not temp_dir.is_dir():
        print("temp-saved-note: the bound agent's temp/ could not be resolved", file=sys.stderr)
        return 2
    items, _summary = td.build_pending(temp_dir, detail=False)
    drained = temp_dir / "drained"
    moved, discards, skipped = [], [], []
    for it in items:
        last = it.get("last_decision") or {}
        if (it.get("kind") != "file" or it.get("why_pending") != "decided-not-executed"
                or last.get("decision") != "encode" or not str(last.get("why", "")).startswith(WHY_PREFIX)):
            continue
        name = it["name"]
        src = temp_dir / name
        dst = drained / name
        if args.dry_run:
            moved.append(name)
            continue
        try:
            drained.mkdir(exist_ok=True)
            if dst.exists():
                if filecmp.cmp(src, dst, shallow=False):
                    discards.append({"item": name, "decision": "discard",
                                     "why": f"identical to drained/{name}"})
                    continue
                dst = drained / f"{src.stem}-{time.strftime('%Y%m%dT%H%M%S')}{src.suffix}"
            _move(src, dst)
            moved.append(name if dst.name == name else f"{name} -> {dst.name}")
        except OSError as exc:
            skipped.append(f"{name}: {exc}")
    if discards:
        ok, detail = decide(temp_dir, discards)
        if not ok:
            skipped.extend(f"{d['item']}: discard not recorded ({detail[:120]})" for d in discards)
            discards = []
    result = {"moved": moved, "identical_discarded": [d["item"] for d in discards],
              "skipped": skipped, "dry_run": bool(args.dry_run)}
    if args.json:
        print(json.dumps(result, indent=1))
    else:
        verb = "would move" if args.dry_run else "moved"
        print(f"temp-saved-note: {verb} {len(moved)} saved note(s) to drained/, "
              f"{len(discards)} identical discarded, {len(skipped)} skipped")
        for line in skipped:
            print(f"  skipped {line}")
    return 0


def selftest():
    failures = []

    def check(cond, label):
        if not cond:
            failures.append(label)

    with tempfile.TemporaryDirectory() as base:
        temp_dir = Path(base) / "temp"
        temp_dir.mkdir()
        note = temp_dir / "g-1-2-close.md"
        note.write_text("OUTCOME 1: MET — 3 rows.\r\nResult line.\n", encoding="utf-8")
        other = Path(base) / "outside.md"
        other.write_text("x", encoding="utf-8")
        holds = {"id": "g-1-2", "outcome_note": "[appended:m]\nOUTCOME 1: MET — 3 rows.\nResult line."}
        lacks = {"id": "g-1-2", "outcome_note": "something else"}
        ns = argparse.Namespace

        calls = []
        real_decide = globals()["decide"]

        def fake_decide(t, recs):
            calls.append(recs)
            return real_decide(t, recs)

        globals()["decide"] = fake_decide
        try:
            # outside temp/: no read, no decision
            cmd_record(ns(file=str(other), goal="g-1-2", caller="t", temp_dir=str(temp_dir)),
                       reader=lambda g: failures.append("read for an outside file"))
            check(calls == [], "outside file decided")
            # bad goal id: nothing
            cmd_record(ns(file=str(note), goal="x", caller="t", temp_dir=str(temp_dir)), reader=lambda g: holds)
            check(calls == [], "bad goal id decided")
            # record lacks the text: nothing
            cmd_record(ns(file=str(note), goal="g-1-2", caller="t", temp_dir=str(temp_dir)), reader=lambda g: lacks)
            check(calls == [], "decided though the record lacks the text")
            # unreadable record: nothing, exit 0
            rc = cmd_record(ns(file=str(note), goal="g-1-2", caller="t", temp_dir=str(temp_dir)),
                            reader=lambda g: None)
            check(rc == 0 and calls == [], "unreadable record not fail-open")
            # record holds it (CR dropped): one encode decision
            rc = cmd_record(ns(file=str(note), goal="g-1-2", caller="t", temp_dir=str(temp_dir)),
                            reader=lambda g: holds)
            check(rc == 0 and len(calls) == 1 and calls[0][0]["decision"] == "encode"
                  and calls[0][0]["where"] == "g-1-2", "encode not recorded")
            rows, _bad = td.read_ledger(temp_dir)
            check(any(r.get("item") == note.name and r.get("decision") == "encode" for r in rows),
                  "ledger lacks the encode row")
            check(note.exists(), "record moved the file (a retry would break)")
        finally:
            globals()["decide"] = real_decide

        # in flight: not moved yet
        move_ns = ns(temp_dir=str(temp_dir), dry_run=False, json=False)
        cmd_move_decided(move_ns)
        check(note.exists(), "moved an in-flight file")
        # age it past the review's 120 minutes
        old = time.time() - 3 * 3600
        os.utime(note, (old, old))
        cmd_move_decided(ns(temp_dir=str(temp_dir), dry_run=True, json=False))
        check(note.exists(), "dry run moved the file")
        cmd_move_decided(move_ns)
        check(not note.exists() and (temp_dir / "drained" / note.name).exists(), "aged file not moved")

        # a model-written encode (other why) is left for the review's own Phase 5
        manual = temp_dir / "design.md"
        manual.write_text("notes", encoding="utf-8")
        os.utime(manual, (old, old))
        ok, _ = real_decide(temp_dir, [{"item": "design.md", "decision": "encode", "where": "node-x",
                                        "why": "encoded into node-x"}])
        check(ok, "manual decide failed")
        cmd_move_decided(move_ns)
        check(manual.exists(), "moved an encode this script did not record")

        # changed after the decision: pending again, not moved
        note2 = temp_dir / "g-1-3-close.md"
        note2.write_text("text two", encoding="utf-8")
        cmd_record(ns(file=str(note2), goal="g-1-3", caller="t", temp_dir=str(temp_dir)),
                   reader=lambda g: {"id": "g-1-3", "outcome_note": "text two"})
        note2.write_text("text two, edited", encoding="utf-8")
        os.utime(note2, (old, old))
        cmd_move_decided(move_ns)
        check(note2.exists(), "moved a file edited after its decision")

        # identical copy already in drained/: discard, not a second copy
        note3 = temp_dir / "g-1-2-close.md"
        note3.write_text("OUTCOME 1: MET — 3 rows.\r\nResult line.\n", encoding="utf-8")
        cmd_record(ns(file=str(note3), goal="g-1-2", caller="t", temp_dir=str(temp_dir)), reader=lambda g: holds)
        os.utime(note3, (old, old))
        cmd_move_decided(move_ns)
        # A discard, unless decide refuses it (with no world the cited set is unknown,
        # so decide refuses every discard): either way never a second copy.
        cur = td.current_decisions(td.read_ledger(temp_dir)[0])
        check(note3.exists() and len(list((temp_dir / "drained").iterdir())) == 1
              and cur.get(note3.name, {}).get("decision") in ("discard", "encode"),
              "identical drained copy moved again")

    if failures:
        for f in failures:
            print(f"SELFTEST FAIL: {f}")
        return 1
    print("temp-saved-note selftest OK")
    return 0


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["--selftest"]:
        return selftest()
    ap = argparse.ArgumentParser(prog="temp-saved-note")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--file", required=True)
    r.add_argument("--goal", required=True)
    r.add_argument("--caller", default="a script")
    r.add_argument("--temp-dir")
    m = sub.add_parser("move-decided")
    m.add_argument("--dry-run", action="store_true")
    m.add_argument("--json", action="store_true")
    m.add_argument("--temp-dir")
    args = ap.parse_args(argv)
    if args.cmd == "record":
        try:
            return cmd_record(args)
        except Exception as exc:  # fail-open by contract: never break the writer
            print(f"[temp-saved-note] record skipped: {exc}", file=sys.stderr)
            return 0
    return cmd_move_decided(args)


if __name__ == "__main__":
    sys.exit(main())
