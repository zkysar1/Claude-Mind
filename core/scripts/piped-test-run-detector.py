#!/usr/bin/env python3
"""Flag verify-learning registry checks that pipe a pytest run and never capture its exit code.

A pipe's exit status is the LAST stage's, so `pytest ... | grep -oE '[0-9]+ passed'` hides a
failing test behind a passing grep (guard-776, guard-626, rb-1376). The registry is the
live check corpus, so this reads core/config/verify-learning-checks.jsonl, not SKILL.md
(g-115-13737 defect 3).

Exit 0 = no uncaptured piped pytest check; 1 = at least one; 2 = cannot check (registry
unreadable, zero records scanned, or the built-in positive/negative controls misbehaved).
Prints one JSON line.
"""

import json
import re
import sys
from pathlib import Path

REGISTRY = Path(__file__).resolve().parents[1] / "config" / "verify-learning-checks.jsonl"
KINDS = ("bash_named", "check")
CAPTURE_MARKERS = ("rc=$?", "PIPESTATUS", "pipefail")
# A command segment ends at && ; || or a newline; a bare | inside it is a pipe.
_SEGMENT_END = re.compile(r"&&|;|\|\||\n")
_BARE_PIPE = re.compile(r"(?<!\|)\|(?!\|)")


def is_piped_uncaptured(raw):
    """True when RAW runs pytest into a pipe and never reads pytest's own exit status."""
    if any(m in raw for m in CAPTURE_MARKERS):
        return False
    for m in re.finditer(r"pytest", raw):
        segment = _SEGMENT_END.split(raw[m.end():], maxsplit=1)[0]
        if _BARE_PIPE.search(segment):
            return True
    return False


_PLANTED_BAD = "   Bash (planted): N=$(py -3 -m pytest t.py -o addopts= 2>&1 | grep -oE '[0-9]+ passed' | head -1) && echo PASS || echo FAIL\n"
_PLANTED_GOOD = "   Bash (planted): O=$(py -3 -m pytest t.py -o addopts= 2>&1); rc=$?; [ \"$rc\" -eq 0 ] && echo PASS || echo FAIL\n"
_PLANTED_OR = "   Bash (planted): py -3 -m pytest t.py -o addopts= || echo FAIL\n"


def selftest():
    """The detector must flag a planted piped check and pass the two safe shapes."""
    return (is_piped_uncaptured(_PLANTED_BAD)
            and not is_piped_uncaptured(_PLANTED_GOOD)
            and not is_piped_uncaptured(_PLANTED_OR))


def scan(path):
    scanned, flagged = 0, []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            d = json.loads(line)
            if d.get("k") not in KINDS:
                continue
            scanned += 1
            if is_piped_uncaptured(d.get("raw", "")):
                flagged.append(d.get("i") or "<unnamed check>")
    return scanned, flagged


def main(argv):
    path = Path(argv[1]) if len(argv) > 1 else REGISTRY
    try:
        scanned, flagged = scan(path)
    except (OSError, ValueError) as exc:
        print(json.dumps({"verdict": "CANNOT_CHECK", "reason": str(exc)}))
        return 2
    ok = selftest()
    if not ok or scanned == 0:
        print(json.dumps({"verdict": "CANNOT_CHECK", "selftest": ok, "records_scanned": scanned}))
        return 2
    print(json.dumps({"verdict": "FLAGGED" if flagged else "CLEAN", "records_scanned": scanned,
                      "flagged": flagged, "selftest": ok}))
    return 1 if flagged else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
