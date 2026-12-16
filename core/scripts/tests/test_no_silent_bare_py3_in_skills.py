#!/usr/bin/env python3
"""No SILENT bare `py -3` in a SKILL.md command line.

`py` is the Windows Python launcher. A POSIX box has one only when somebody
ran core/scripts/provision-py-launcher.sh on it. Without it a bare `py -3`
dies rc=127.

In a SKILL.md that is usually LOUD: the model types the line, reads "command
not found" and runs it again with python3. It is SILENT in one shape, the
fire-and-forget line that throws the command's stderr away and forgives its
exit code:

    VAR=x py -3 -c '...' >/dev/null 2>&1 || true

There the step never runs and nothing says so. Measured 2026-12-15 on a fresh
Linux box that had joined the fleet without the launcher: all 8 session
telemetry writes (write_open, write_crash, write_close) in start, stop and
aspirations-graceful-stop had this shape, so an observer or assistant session
started there opened no telemetry record, and one stopped there was never
closed. Two more lines had it too: the late body-manifest close in
aspirations-graceful-stop, and the cross_agent_owner read in
aspirations-execute, which then came back empty. core/scripts/*.sh lost this
class in g-115-11431 (test_no_bare_py3_in_scripts.py). This is the same class
in skill text.

THE FIX FOR A SILENT LINE is the resolver that start/SKILL.md Step 0.6 already
uses, in command position:

    VAR=x $(command -v py >/dev/null && echo "py -3" || echo python3) -c '...' >/dev/null 2>&1 || true

py first where it exists (a Windows `python3` can be the Store stub,
guard-335), python3 where it does not.

WHAT COUNTS AS SILENT: a bare launcher call, and AFTER it in the same command
BOTH a stderr discard (`2>/dev/null`, `>/dev/null 2>&1`, `&>/dev/null`) AND
a forgiven exit (`|| true`, `|| :`, `|| echo ...`). A discard BEFORE the
launcher belongs to an earlier command and does not count. A loud bare
`py -3` (stderr kept, or exit code kept) is not this test's business: those
lines work on every provisioned box and say so on any other.

LIMIT: one command is one line, or a `py -3 -c "` opener whose body runs to a
closing quote at the start of a later line (the text after that quote is then
read as the command's tail). No other multi-line shape is followed.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILLS = REPO / ".claude" / "skills"

RESOLVER = '$(command -v py >/dev/null && echo "py -3" || echo python3)'

# A launcher CALL: py -3 followed by an interpreter flag or a script path. The
# lookbehind keeps out a quoted mention (the resolver's own echo "py -3") and a
# path that ends in py (/usr/local/bin/py -3).
CALL = re.compile(
    r"""(?<![\w"'/.$-])py -3\s+(?:(?P<flag>-[A-Za-z])\b|["']?[\w$./{}-]+\.py\b)""")
STDERR_GONE = re.compile(r"2>\s*/dev/null|>\s*/dev/null\s+2>&1|&>\s*/dev/null")
EXIT_FORGIVEN = re.compile(r"\|\|\s*(?:true\b|:(?=\s|$|[`)])|echo\b)")


def _tail(lines, i, m):
    """What the shell reads after this launcher call as part of the same command."""
    rest = lines[i][m.end():]
    if m.group("flag") == "-c":
        q = re.match(r"\s*([\"'])", rest)
        if q and rest.count(q.group(1)) == 1:  # the -c body runs on to a later line
            for later in lines[i + 1:i + 400]:
                s = later.lstrip()
                if s.startswith(q.group(1)):
                    return s[1:]
            return ""
    return rest


def silent_sites(text):
    """Yield the 1-based line number of every silent bare launcher call."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        for m in CALL.finditer(line):
            tail = _tail(lines, i, m)
            if STDERR_GONE.search(tail) and EXIT_FORGIVEN.search(tail):
                yield i + 1
                break


class NoSilentBarePy3InSkills(unittest.TestCase):

    def test_no_skill_line_hides_a_missing_launcher(self):
        files = sorted(SKILLS.glob("*/SKILL.md"))
        self.assertGreater(len(files), 0, f"no SKILL.md under {SKILLS}: nothing was scanned")
        hits = []
        for f in files:
            text = f.read_text(encoding="utf-8", errors="replace")
            hits += [f"{f.relative_to(REPO).as_posix()}:{n}" for n in silent_sites(text)]
        self.assertEqual(
            hits, [],
            "SILENT bare py -3 in a SKILL.md line. On a POSIX box without the py "
            "launcher the command dies rc=127, its stderr is discarded and its exit "
            "code forgiven, so the step never runs and nothing says so. Put the "
            "resolver in command position instead:  " + RESOLVER + " -c '...'  "
            "(start/SKILL.md Step 0.6). Sites: " + ", ".join(hits))

    def test_detector_flags_the_measured_shape(self):
        line = ("   Bash: `TSID=\"$SID\" TAGENT=\"a\" py -3 -c 'import os' "
                ">/dev/null 2>&1 || true`")
        self.assertEqual(list(silent_sites(line)), [1])
        self.assertEqual(list(silent_sites("x\n" + line.replace(">/dev/null 2>&1", "2>/dev/null"))), [2])
        self.assertEqual(list(silent_sites("v=$(py -3 tools/x.py list 2>/dev/null || echo '[]')")), [1])

    def test_detector_flags_a_multi_line_body(self):
        block = "   A=1 py -3 -c \"\n   import json\n   print(1)\n   \" >/dev/null 2>&1 || true"
        self.assertEqual(list(silent_sites(block)), [1])
        self.assertEqual(list(silent_sites(block.replace(" >/dev/null 2>&1 || true", ""))), [])

    def test_detector_passes_the_resolver_and_the_loud_shapes(self):
        fixed = ("   Bash: `TSID=\"$SID\" " + RESOLVER + " -c 'import os' "
                 ">/dev/null 2>&1 || true`")
        self.assertEqual(list(silent_sites(fixed)), [])
        for loud in (
            "Bash: `py -3 tools/x.py --agent a || true`",          # stderr kept
            "Bash: `py -3 -c 'print(1)' 2>/dev/null`",             # exit code kept
            "Bash: S=$(cat f 2>/dev/null | tr -d '\\r'); [ -n \"$S\" ] && py -3 tools/x.py --sid \"$S\" || true",
            "# single-quoted. `py -3` (Bash-tool context). Fire-and-forget (|| true).",
            "/usr/local/bin/py -3 -c 'print(1)' >/dev/null 2>&1 || true",  # an absolute path is not bare
        ):
            self.assertEqual(list(silent_sites(loud)), [], loud)


if __name__ == "__main__":
    unittest.main()
