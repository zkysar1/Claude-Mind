#!/usr/bin/env python3
"""meta-guarded-set — a meta-strategy write behind its two guards, in one call.

/aspirations-evolve Step 0.7 and the Step 9.5 quality-bar tightening had the
model guard each meta-strategy write by hand: read the backpressure cooldown
list and test `{dotpath} in cooldown_fields`, then call a `check_dead_ends()`
that is defined nowhere, matching the dead-end list by eye, then increment the
match or run meta-set.sh. Two of those reads were also wrong: the cooldown list
holds records keyed by strategy_file AND field, so a bare dotpath test ignored
the file; and `meta-dead-ends.sh read --active` returns active dead ends only,
while a `reviewed` one must still block (meta-dead-ends.py cmd_check).

  meta-guarded-set.sh <file> <dotpath> <value> --reason "<r>" [--window N] [--dry-run]
      1. meta-backpressure.sh cooldown-check --window N: blocked when an entry
         names this file AND this field;
      2. meta-dead-ends.sh check --file --field --value (active and reviewed,
         value_range and value_pattern): blocked on a match, and the first
         match's times_matched is incremented once;
      3. otherwise meta-set.sh <file> <dotpath> <value> --reason <r>.
  meta-guarded-set.sh --bump <file> <dotpath> [--reason "<r>"]
      reads the integer (absent = 0) and sets it +1 (evaluation_count).

Prints one line (set | blocked-cooldown ... | blocked-dead-end <id>: <pattern>
| check-unreadable ... | set-failed rc=N), then the JSON. Always exits 0 except
2 for bad arguments. A check that cannot be read fails CLOSED: nothing is
written (guard-487: a suppression gate fails closed). Whether to change a value,
and which value, stays the model's call.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 120


def _run(script, *args):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=TIMEOUT)
    return p.returncode, p.stdout, p.stderr


def _json(rc, out):
    if rc != 0 or not (out or "").strip():
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def guarded_set(file, dotpath, value, reason, window=20, dry_run=False, run=None):
    run = run or _run
    rc, out, err = run("meta-backpressure.sh", "cooldown-check", "--window", str(window))
    cd = _json(rc, out)
    if not isinstance(cd, dict) or not isinstance(cd.get("in_cooldown"), list):
        return {"result": "check-unreadable", "check": "cooldown", "rc": rc,
                "detail": (err or out or "").strip()[:200]}
    hit = next((c for c in cd["in_cooldown"] if isinstance(c, dict)
                and c.get("strategy_file") == file and c.get("field") == dotpath), None)
    if hit:
        return {"result": "blocked-cooldown", "goals_since_rollback": hit.get("goals_since_rollback"),
                "cooldown_window": cd.get("cooldown_window", window), "entry": hit}
    rc, out, err = run("meta-dead-ends.sh", "check", "--file", file, "--field", dotpath, "--value", str(value))
    de = _json(rc, out)
    if not isinstance(de, dict) or "blocked" not in de:
        return {"result": "check-unreadable", "check": "dead-ends", "rc": rc,
                "detail": (err or out or "").strip()[:200]}
    if de["blocked"]:
        m = (de.get("matches") or [{}])[0]
        res = {"result": "blocked-dead-end", "dead_end": m.get("id"),
               "failure_pattern": m.get("failure_pattern"), "matches": de.get("matches")}
        if not dry_run and m.get("id"):
            irc, _o, ierr = run("meta-dead-ends.sh", "increment", m["id"])
            res["incremented"] = irc == 0
            if irc != 0:
                res["increment_error"] = (ierr or "").strip()[:200]
        return res
    if dry_run:
        return {"result": "would-set", "file": file, "dotpath": dotpath, "value": value}
    src, out, err = run("meta-set.sh", file, dotpath, str(value), "--reason", reason)
    if src != 0:
        return {"result": "set-failed", "rc": src, "detail": (err or out or "").strip()[:200]}
    return {"result": "set", "file": file, "dotpath": dotpath, "value": value}


def bump(file, dotpath, reason=None, run=None):
    run = run or _run
    rc, out, err = run("meta-read.sh", file, "--field", dotpath, "--json")
    if rc != 0:
        if "field_not_found" in (err or "") + (out or ""):
            cur = 0
        else:
            return {"result": "check-unreadable", "check": "read", "rc": rc,
                    "detail": (err or out or "").strip()[:200]}
    else:
        try:
            cur = int(json.loads(out))
        except (ValueError, TypeError):
            return {"result": "check-unreadable", "check": "read", "detail": f"not an integer: {out.strip()[:80]}"}
    args = [file, dotpath, str(cur + 1)] + (["--reason", reason] if reason else [])
    src, sout, serr = run("meta-set.sh", *args)
    if src != 0:
        return {"result": "set-failed", "rc": src, "detail": (serr or sout or "").strip()[:200]}
    return {"result": "set", "file": file, "dotpath": dotpath, "value": cur + 1, "was": cur}


def line(res):
    r = res["result"]
    if r == "blocked-cooldown":
        return f"blocked-cooldown (goals_since_rollback={res.get('goals_since_rollback')}/{res.get('cooldown_window')})"
    if r == "blocked-dead-end":
        return f"blocked-dead-end {res.get('dead_end')}: {res.get('failure_pattern')}"
    if r == "check-unreadable":
        return f"check-unreadable ({res.get('check')}): nothing written"
    if r == "set-failed":
        return f"set-failed rc={res.get('rc')}"
    if r == "set":
        return f"set {res['file']} {res['dotpath']} = {res['value']}"
    return r


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="meta-guarded-set.sh",
        description="Set a meta-strategy value behind its backpressure-cooldown and dead-end guards "
                    "(or --bump an integer). Prints one line, then JSON.")
    ap.add_argument("--bump", action="store_true", help="read the integer at <dotpath> and set it +1")
    ap.add_argument("file")
    ap.add_argument("dotpath")
    ap.add_argument("value", nargs="?")
    ap.add_argument("--reason")
    ap.add_argument("--window", type=int, default=20)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.bump:
        if a.value is not None:
            print("meta-guarded-set: --bump takes no value", file=sys.stderr)
            return 2
        res = bump(a.file, a.dotpath, a.reason)
    else:
        if a.value is None or not (a.reason or "").strip():
            print("meta-guarded-set: a set needs <value> and --reason", file=sys.stderr)
            return 2
        res = guarded_set(a.file, a.dotpath, a.value, a.reason.strip(), a.window, a.dry_run)
    print(line(res))
    print(json.dumps(res, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
