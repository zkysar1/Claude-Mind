#!/usr/bin/env python3
"""Tests for the embedded-block hand-roll predicate, gate, and detective.

g-115-6228 — the tool-layer closure of guard-2222 after a third recurrence
across a third agent. Each POSITIVE case below is a real measured incident
shape, not an invented one; the incident id is named in the case.
"""
import json
import os
import random
import subprocess
import sys

import pytest

SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SCRIPTS)

import _embedded_block_predicate as pred  # noqa: E402
from _embedded_block_predicate import advisory_text, detect  # noqa: E402
from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never bare "bash")

PROJECT_ROOT = os.path.dirname(SCRIPTS)
GATE = os.path.join(SCRIPTS, "embedded-block-extraction-gate.sh")
AUDIT = os.path.join(SCRIPTS, "embedded-block-hand-roll-audit.sh")

# --- the three measured incidents --------------------------------------------
FOXTROT = (  # , 2026-08-01
    "start=$(grep -nF 'python3 - <<' efs-session-classify.sh | cut -d: -f1)\n"
    "end=$(awk -v s=\"$start\" 'NR>s && /^PYEOF/{print NR; exit}' f.sh)\n"
    "sed -n \"${start},${end}p\" f.sh\n"
)
BRAVO = (  # , 2026-08-09 -- bounds from an earlier read, no grep here
    "sed -n '377,1494p' world/scripts/usage-liveness-sweep.sh | python3"
)
ECHO = (  # , 2026-08-14
    "START=$(grep -nF 'CSTATS=$(timeout 120 bash' cycle.sh | cut -d: -f1)\n"
    "END=$(awk -v s=\"$START\" 'NR>s && $0==\")\" {print NR; exit}' cycle.sh)\n"
    "sed -n \"${START},${END}p\" cycle.sh\n"
)
# Two line numbers found into two variables, an opener and a closer: what form A
# needs before a computed slice counts (2026-12-19, ). Both incidents of
# form A had them; every command in the replay that derived a line derived one.
TWO_LINES = 's=$(grep -n OPEN h.sh | cut -d: -f1); e=$(grep -n CLOSE h.sh | cut -d: -f1); '


@pytest.mark.parametrize("name,cmd", [
    ("foxtrot-g-005-31", FOXTROT),
    ("bravo-g-335-1035", BRAVO),
    ("echo-g-326-220", ECHO),
])
def test_every_measured_incident_fires(name, cmd):
    assert detect(cmd) is not None, f"{name} must be detected"


def test_bravo_is_the_slice_interpret_form():
    """Bravo's bounds came from an EARLIER read, so no line-number source
    appears in the command at all. Requiring both halves in one command -- the
    obvious design -- would miss it entirely."""
    f = detect(BRAVO)
    assert f["form"] == "slice+interpret"
    assert f["line_number_source"] is None


@pytest.mark.parametrize("cmd,interpreter", [
    ("sed -n '377,1494p' host.sh | python3 -", "| python3"),
    ("sed -n '10,40p' host.sh | cut -c5- | py -3", "| py -3"),
    ("sed -n '10,40p' host.sh | bash -n", "| bash -n"),
    ("sed -n '1,5p;9,12p' host.sh | python3 2>&1", "| python3"),
    ("awk 'NR>=10 && NR<=40' host.sh | python3 -I", "| python3 -I"),
    ("head -n 40 host.sh | tail -n 12 | python3", "| python3"),
    ("sed -n '10,40p' host.sh | python3 -c \"import ast,sys; ast.parse(sys.stdin.read())\"", "| python3 -c"),
    ("sed -n '10,40p' host.sh | python3 -m py_compile /dev/stdin", "| python3 -m py_compile"),
    # one harness hands the gate every command wrapped in bash -c
    ("export A=b; bash -c 'sed -n '\\''377,1494p'\\'' host.sh | python3'", "| python3"),
])
def test_a_slice_that_is_an_interpreters_program_fires(cmd, interpreter):
    f = detect(cmd)
    assert f is not None and f["form"] == "slice+interpret"
    assert f["interpreter"] == interpreter


@pytest.mark.parametrize("cmd", [
    "sed -n '1,9p' run.log | cut -c1-330 | python3 scripts/mask-output.py mask 2>&1 | grep -v '^masked:'",
    "bash -n host.sh && echo SYNTAX-OK; sed -n '1,30p' host.sh",
    "awk 'NR>=336 && NR<=358' f.py; python3 -m py_compile f.py && echo COMPILE_OK",
    "python3 -c \"import ast; ast.parse(open('f.py').read())\" && sed -n 36,100p f.py",
    "gh run view 1 --json jobs | python3 -c 'import sys,json; json.load(sys.stdin)'; sed -n '90,175p' conf.yaml",
    "sed -n '5,9p' rows.jsonl | python3 -c 'import sys,json; [json.loads(l) for l in sys.stdin]'",
    "sed -n '5,9p' rows.txt | python3 -c \"import re,sys; p=re.compile('x'); print([l for l in sys.stdin if p.search(l)])\"",
    "sed -n '10,40p' host.sh | bash -n other.sh",
    # the slice is DATA for a program of the command's own
    "sed -n 10,40p host.sh | bash run.sh",
    "sed -n 10,40p urls.txt | bash -c 'while read u; do echo $u; done'",
    "sed -n '3,9p' f | python3 -W ignore mask.py",
    'python3 x.py "$(sed -n 2,5p list.txt)"',
    "bash run.sh <(sed -n 1,5p f)",
    "diff <(sed -n 1,5p a) <(sed -n 1,5p b)",
    "x=$(sed -n '3,9p' f)",
    "for u in $(sed -n 1,3p list); do echo $u; done",
    "echo 'note; bash -n <(sed -n 1,5p f)'",
    "sed -n 3,9p f\npython3 -",
    "{ sed -n 3,9p f | wc -l; } | python3 -",
    # a file that the later step does not run
    "sed -n '10,40p' a.log > part.log; python3 analyze.py part.log",
    "sed -n '1,5p' in.txt > out.txt && bash run.sh out.txt",
    "bash x.sh; sed -n '1,5p' f > x.sh",
    "sed -n '1,30p' host.sh 2>&1; bash -n host.sh",
    "sed -n 10,40p h 2> b.sh; bash b.sh",             # 2> writes stderr, not the slice
    "sed -n 10,40p h > b.txt; bash -s < other.sh",    # the program comes from another file
    "sed -n 10,40p h > b.sh; bash -o pipefail run.sh b.sh",
    # a slice in front of a group that opens after a keyword is not in it
    'sed -n 1,5p f > out.txt; for i in 1 2; do { echo "print($i)"; } | python3 -; done',
    'sed -n 1,5p f > out.txt; if true; then { echo "print(1)"; } | python3 -; fi',
    '{ sed -n 1,5p f > out.txt; echo "print(1)"; } | python3 -',  # written to a file inside the group
    # a comment and a quoted string are not commands
    "printf '%s' 'x' # sed -n 1,5p f | bash\nls",
    "echo 'sed -n 1,2p f | python3'",
    "ssh box ls; echo 'sed -n 1,2p f | python3'",
    "eval \"$x\"; echo 'sed -n 1,2p f | python3'",
    "ssh box \"sed -n '10,40p' host.sh\" | python3 x.py",  # the local reader takes it as data
    "sed -n '/^start/,/^end/p' notes.md | grep x",
    "sed -n 's/a,b/c/p' f.txt | python3 -",
])
def test_an_interpreter_the_slice_does_not_feed_stays_silent(cmd):
    """Until 2026-12-19 form B took any slice in a command that named an
    interpreter anywhere. All 17 of its firings in a replay of 50,467 real
    commands were the first five shapes: a script that filters the slice as
    data, or a check of the WHOLE file beside a printed range. The rows after
    them hand the slice as data to a program of the command's own, or write it
    to a file that the later step does not run. The last rows are the third
    review's: a stale slice in front of a do { or then { group, a slice written
    to a file inside the group, and the shape in a comment or a quoted string."""
    assert detect(cmd) is None


@pytest.mark.parametrize("cmd", [
    # a plain shell reads its program from the pipe too
    "sed -n 10,40p host.sh | bash",
    "sed -n 10,40p host.sh | sh",
    "sed -n 10,40p host.sh | bash -s -- a b",
    "sed -n 10,40p host.sh | bash -euo pipefail",
    "sed -n 10,40p host.sh | sudo bash",
    "sed -n '3,9p' f | env python3 -",
    "sed -n '3,9p' f | time python3",
    "sed -n '3,9p' f | python3 -X dev -",
    "sed -n '3,9p' f | python3 -W ignore",
    "sed -n '3,9p' f | python3 -c 'import ast,sys; ast.parse(open(0).read())'",
    # the reader on the next line, with a backslash or without, and |&
    "sed -n 3,9p f |\n python3 -",
    "sed -n 3,9p f |\r\n python3 -",
    "sed -n 3,9p f | \\\n python3 -",
    "sed -n 3,9p f |& python3 -",
    # a group piped as a whole hands on the slice inside it
    "{ echo 'import os'; sed -n '10,40p' h.py; } | python3 -",
    # a substitution standing where the program goes
    "bash <(sed -n 10,40p host.sh)",
    "bash -n <(sed -n 10,40p host.sh)",
    "source <(sed -n 10,40p host.sh)",
    ". <(sed -n 10,40p host.sh)",
    "python3 <(sed -n 10,40p host.sh)",
    'eval "$(sed -n "${a},${b}p" host.sh)"',
    'bash -c "$(sed -n 10,40p host.sh)"',
    "if bash -n <(sed -n 10,40p host.sh); then echo ok; fi",
    # a file that a later step of the same command runs or checks
    "sed -n '10,40p' host.sh > block.py; python3 -m py_compile block.py",
    "sed -n 10,40p host.sh > x; bash -n x",
    "sed -n '10,40p' host.sh > /tmp/b.sh && chmod +x /tmp/b.sh && /tmp/b.sh",
    'sed -n "${a},${b}p" f >"$out"; bash "$out"',
    "head -n 40 host.sh | tail -n 12 > b.sh; sh ./b.sh",
    # the third review (2026-12-19): a group that opens after a keyword, a comment
    # line, the string another shell runs, and slices spelled other ways
    "if true; then { sed -n 3,9p f; } | python3 -; fi",
    "{ sed -n 3,9p f; echo x; } | python3 -",
    "# what's in host\nsed -n '10,40p' host.sh | python3 -",
    "ssh box \"sed -n '10,40p' host.sh | python3 -\"",
    'bash scripts/remote-ssh.sh "sed -n \'10,40p\' host.sh | python3 -"',
    'eval "sed -n 10,40p host.sh | python3 -"',
    "bash -c \"bash -c 'sed -n 10,40p host.sh | python3 -'\"",
    "sed -n '/^start/,/^end/p' host.sh | bash",
    "sed -n '10,40'p host.sh | python3 -",
    "sed -En '10,40p' host.sh | python3 -",
    "sed --quiet '10,40p' host.sh | python3 -",
    "head -40 host.sh | tail -31 | bash",
    "head -$n host.sh | tail -n 12 | bash",
    "awk '$1 && NR>=10 && NR<=40' host.sh | python3 -",
    # form C by path, by ., on stdin, after -o and through 1>
    "sed -n 10,40p h > /tmp/blk && chmod +x /tmp/blk && /tmp/blk",
    "sed -n 10,40p h > blk; . blk",
    "sed -n 10,40p h > /tmp/blk; bash -s < /tmp/blk",
    "sed -n 10,40p h > b.py; python3 < b.py",
    "sed -n 10,40p h > b.sh; bash -o pipefail b.sh",
    "sed -n 10,40p h 1> b.sh; bash b.sh",
    "sed -n '/^start/,/^end/p' host.sh > b.sh; bash b.sh",
])
def test_every_way_a_slice_becomes_a_program_fires(cmd):
    """The review of the 2026-12-19 narrowing () found these shapes
    dropped or never read: a plain shell as the pipe's reader, a pipe that ends
    its line, a group piped as a whole, a substitution standing where the
    program goes, and a slice written to a file that a later step runs. The
    third review added the rows after the comment in the table."""
    f = detect(cmd)
    assert f is not None and f["form"] == "slice+interpret", cmd


@pytest.mark.parametrize("slice_", [
    'sed -n "${s},${e}p" h.sh',          # braced
    'sed -n "$s,$e p" h.sh',             # bare var
    'sed -n "12,${e}p" h.sh',            # one computed bound is enough
    'sed -n "$((s+1)),$((e-1))p" h.sh',  # arithmetic: the body between two markers
    'sed -n "${s},\\$p" h.sh',           # to the last line
    # spellings the third review found unread (2026-12-19)
    'sed -n "$s,$e"p h.sh',              # the quote closes before the p
    'sed -n "${s},${e}"p h.sh',
    'sed -n "$s","$e"p h.sh',            # each bound quoted alone
    'sed -n "$s,$e{p;}" h.sh',           # the p in braces
    'sed -En "$s,$e p" h.sh',            # -n bundled after another flag
    'sed --quiet "$s,$e p" h.sh',
])
def test_sed_variable_bounds_in_every_shell_form(slice_):
    """REGRESSION (caught by this module's own positive control on first run).

    The bounds class was originally `[\\$\\{]?[\\w\\}]+`, which accepts `}` but
    not `{` -- so `${start}`, the single most common way a script carries a
    computed bound, never matched. The bug hid because the other cases' slice
    half was being satisfied by the `awk NR>` alternative instead. A unit test
    drawn from the implementation would not have found this; the control did.
    Each row stands behind TWO_LINES: one found line is not a block."""
    f = detect(TWO_LINES + slice_)
    assert f is not None and f["form"] == "derive+slice", slice_


@pytest.mark.parametrize("cmd", [
    "sed -n '138,178p' core/scripts/goal-field-census-ratchet.py",  # bare read
    'grep -n "X" f.py',                                             # bare grep
    "sed -i 's/a/b/' f.txt",                                        # no range
    "sed '1,5d' f.txt",                                             # no -n
    "git log --oneline -1",
    "grep -c foo bar.txt | wc -l",
])
def test_ordinary_commands_stay_silent(cmd):
    """A false positive here is not free: it trains the reader to ignore the
    advisory, which is how guard-2222 reached times_noise 9 to begin with."""
    assert detect(cmd) is None


# --- printing a literal range is reading (2026-12-19, ) --------------
@pytest.mark.parametrize("cmd", [
    "grep -n M h.sh; sed -n '12,40p' h.sh",                  # locate, then show
    "grep -n M h.sh | sed -n '1,5p'; sed -n '12,40p' h.sh",  # a page, then a range
    "grep -n M h.sh | sed -n '12,40p' h.sh",                 # sed names a file
    "grep -n M h.sh; cat h.sh | sed -n '12,40p'",
    "sed -n '214,355p' h.ts | grep -n 'rec\\.' | cut -c1-170",  # the grep reads the SLICE
    "grep -n M h.sh; head -n 40 h.sh | tail -n 12",
    "grep -n M h.py | cut -c1-200; awk 'NR>=336 && NR<=358 {printf \"%d: %s\\n\", NR, $0}' h.py",
    # the two-file idiom compares NR with FNR and slices nothing
    "awk 'END{print NR+0}' new.env; awk -v k=\"$N\" 'NR==FNR { a[++n]=$0; next } $0 != a[++m]' old.env new.env",
    'sed -n "1,12p" SKILL.md | cut -c1-400; grep -n "companion_scripts" -A6 SKILL.md | head -12',
    "grep -n foo f; awk 'NR>=10' \"$f\"",   # a variable FILE name is not a bound
])
def test_printing_a_literal_range_is_reading(cmd):
    """A literal bound cannot be a line number derived in the same command, so the
    grep beside it feeds the slice nothing: the reader is locating a region and
    showing it. In a replay of 50,467 real Bash commands from one box, 250 of the
    268 firings were this and none was a block pulled out to run or check. The
    first four rows were positives until then."""
    assert detect(cmd) is None


# --- a window around a found line is reading (2026-12-19, ) -----------
@pytest.mark.parametrize("slice_", [
    'sed -n "$((s)),$((s+40))p" c.md | cut -c1-200',
    'sed -n "$s,$((s+40))p" c.md',
    'sed -n "$((s-3)),$((s+5))p" c.md',
    'sed -n "${s},+5p" c.md',
    'sed -n "$s,$((s+0x28))p" c.md',     # a hex constant is a number, not a second name
    'awk -v a="$s" "NR>=a && NR<a+60" c.md | cut -c1-200',
    'head -n "$s" h.sh | tail -n 12',
])
def test_a_window_around_a_found_line_is_reading(slice_):
    """Both ends of the range are ONE derived line give or take constants: a fixed
    number of lines around a line that was found, which is how a section under a
    heading is read. In the replay of 50,467 real Bash commands every command
    that derived a line and sliced by it was this (8 of 8). Two lines are
    derived here, so only the window rule keeps these silent."""
    assert detect(TWO_LINES + slice_) is None


@pytest.mark.parametrize("cmd", [
    's=$(grep -n A h.sh|cut -d: -f1); e=$(grep -n B h.sh|cut -d: -f1); sed -n "$((s+1)),$((e-1))p" h.sh',
    TWO_LINES + 'sed -n "$s,$((s+len))p" h.sh',                       # a derived length
    TWO_LINES + 'awk -v a="$s" -v b="$e" \'NR>=a && NR<=b\' h.sh',
    TWO_LINES + 'awk -v a="$s" -v b="$e" \'NR<=b && NR>=a\' h.sh',    # the NR test after the program's own &&
    TWO_LINES + 'awk "NR>=$((s+1)) && NR<=$((e-1))" h.sh',
    TWO_LINES + "awk 'NR>='$s h.sh",                                  # spliced in after the quote
    TWO_LINES + "awk -v a=1 -v b=2 'NR>=a+b' h.sh",                   # held against a sum
    TWO_LINES + 'head -n "$e" h.sh | tail -n +"$s"',
    TWO_LINES + 'head -$e h.sh | tail -n +$s',                        # head's count in its short spelling
    TWO_LINES + 'head -n "$e" h.sh | tail --lines=$((e-s))',
    TWO_LINES + 'head -n 40 h.sh | tail -n "$k"',
    'a=$(rg -n A f|cut -d: -f1); b=$(rg -n B f|cut -d: -f1); sed -n "$a,$b p" f',  # rg -n
    TWO_LINES + 'echo hi\nsed -n "$x,$y p" b.txt',                    # nothing checks that the one feeds the other
])
def test_a_range_between_two_derived_lines_still_fires(cmd):
    """Positive controls for the window table: two different names bound a block,
    and so does one name against a literal. The last row is the known width of
    form A: the variables that take the line numbers need not be the ones in the
    range."""
    f = detect(cmd)
    assert f is not None and f["form"] == "derive+slice", cmd


# --- one found line is not a block (2026-12-19, ) ---------------------
@pytest.mark.parametrize("cmd", [
    # live, the day the window rule was installed: one found line behind two awk names
    'n=$(grep -n "per_step" c.md | head -1 | cut -d: -f1); awk -v a="$((n-6))" -v b="$((n+22))" "NR>=a && NR<=b" c.md | cut -c1-330',
    'n=$(grep -n H f|cut -d: -f1); s=$((n-3)); e=$((n+5)); sed -n "${s},${e}p" f',  # through arithmetic
    'n=$(grep -n H f | cut -d: -f1); sed -n "$n,\\$p" f | head -60',                # to the end of the file
    'n=$(grep -n H f | cut -d: -f1); awk -v s="$n" \'NR>=s\' f | head -60',
    "n=$(grep -n H f | cut -d: -f1); awk -v s=$n 'NR==s' f",
    'n=$(grep -n H f|cut -d: -f1); head -n $((n+12)) f | tail -n +$((n-3))',        # a length that moves with it
    'n=$(grep -n H f|cut -d: -f1); head -n "$n" f | tail -n "$LINES_AROUND"',
    'n=$(grep -n A f|cut -d: -f1); n=$(grep -n B f|cut -d: -f1); sed -n "$n,$m p" f',  # the same name twice
    'n=$(grep -n A h.sh|cut -d: -f1); sed -n "$n,$((n+len))p" h.sh',               # a derived length
    'grep -n M h.sh; sed -n "${start},${end}p" h.sh',                                # a grep that feeds no variable
    'a=$(wc -l < f); b=$(wc -l < g); grep -n X f; sed -n "$a,$b p" f',              # counts, not found lines
    "awk 'END{print NR}' f; sed -n \"$a,$b p\" g",
    "awk '{print NR, $0}' f | sed -n \"$a,${b}p\"",                                  # a numbered listing
    'for n in $(grep -n X f | cut -d: -f1); do sed -n "$n,$((n+3))p" f; done',
    "git commit -m 'doc: grep -n then sed -n \"$a,$b p\" is the shape'",
])
def test_one_found_line_is_not_a_block(cmd):
    """Form A needs two variables that each take a line number (2026-12-19). The
    window rule alone fired the day it was installed, on the first row: one found
    line behind two awk names. The other rows are the third review's: a read from
    one found line to the end of the file, a length that moves with the line, a
    count or a numbered listing as the only source, and the shape in prose."""
    assert detect(cmd) is None


# --- paging grep's own output is not a file slice (2026-11-24) ----------------
PAGED_GREP_INCIDENT = (  # : fired, then the Body called the helper 376 times
    "grep -n \"archive\\|both moved\" /opt/ayoai-mind/core/scripts/world_move.py"
    " | sed -n '1,40p'"
)


@pytest.mark.parametrize("cmd", [
    PAGED_GREP_INCIDENT,                                    # an escaped pipe in the pattern
    "grep -nE 'archive|both moved' w.py | sed -n '1,40p'",  # a QUOTED bare pipe
    'grep -n "a;b" f.py | sed -n \'1,9p\'',                  # a QUOTED separator
    "grep -rn foo core/scripts | sed -n '1,20p'",
    "n=$(grep -n X f.sh | sed -n '1,3p')",
    "grep -n X f.py 2>&1 | sed -n '1,40p'",        # a redirection, not a separator
])
def test_paging_grep_output_is_not_a_file_slice(cmd):
    """`grep -n PAT f | sed -n '1,40p'` keeps the first 40 MATCH lines, like
    `| head -40`: no byte range of any file is cut. 94 of ~575 advisories in 72 h
    on 11 worker Bodies were this shape, and after one of them a Body sent 376
    helper calls at a Python file (375 "not found") and lost hours on its goal."""
    assert detect(cmd) is None


@pytest.mark.parametrize("cmd", [
    TWO_LINES + 'grep -n M h.sh | sed -n \'1,5p\'; sed -n "${s},${e}p" h.sh',  # a computed slice beside a page
    's=$(grep -n M h.sh | sed -n \'1,1p\' | cut -d: -f1); e=$(grep -n N h.sh | cut -d: -f1); awk -v a="$s" -v b="$e" \'NR>=a && NR<=b\' h.sh',  # the page FEEDS the slice
    TWO_LINES + 'grep -n M h.sh | sed -n "${s},${e}p"',                        # a page with computed bounds
])
def test_a_computed_slice_still_fires_beside_a_paged_grep(cmd):
    """Positive controls for the two silent tables above: what they let through
    is a literal range, and a variable in the range still fires."""
    f = detect(cmd)
    assert f is not None and f["form"] == "derive+slice"


@pytest.mark.parametrize("cmd", [
    'bash core/scripts/extract-embedded-block.sh --file f.sh --open-marker X',
    'bash core/scripts/extract-embedded-block.sh --file f.sh | sed -n "1,5p"',
])
def test_never_advises_against_the_helper_itself(cmd):
    assert detect(cmd) is None


def test_partial_match_skips_rather_than_swallows():
    """guard-2655: a scanner whose OPENER matches but CLOSER does not must SKIP.
    A slice with neither a derive nor an interpreter is an ordinary file read."""
    assert detect("sed -n '1,50p' host.sh") is None
    assert detect("grep -n MARKER host.sh") is None


# --- the fast exit: no slice command word, no full predicate ------------------
@pytest.mark.parametrize("cmd", [
    TWO_LINES + 'sed -n "${s},${e}p" h.sh',
    TWO_LINES + "awk -v a=\"$s\" -v b=\"$e\" 'NR>a && NR<b' h.sh",
    TWO_LINES + 'head -n "$e" h.sh | tail -n +"$s"',
])
def test_each_slice_command_word_still_reaches_the_full_predicate(cmd):
    """One planted positive per slice alternative, each holding only its own
    command word: a fast exit that forgot a word would read as a clean corpus."""
    f = detect(cmd)
    assert f is not None and f["form"] == "derive+slice"


def test_the_fast_exit_names_every_word_a_slice_opens_on():
    """detect() returns at once for a text that holds no slice command word. That
    is sound only while every slice opens on a word the fast exit names.
    _slices() tags each slice with the word it opened on, so a new alternative
    needs a sample here and fails until the fast exit names its word."""
    samples = [FOXTROT, BRAVO, ECHO, "awk 'NR>=10 && NR<=40' h.sh", "head -n 40 h.sh | tail -n 12"]
    opened_on = {word for text in samples for *_rest, word in pred._slices(text)}
    assert opened_on == set(pred._SLICE_WORDS)
    assert pred._SLICE_COMMAND_WORD.pattern == r"\b(?:%s)\b" % "|".join(pred._SLICE_WORDS)


def test_a_text_with_no_slice_command_word_skips_the_full_predicate(monkeypatch):
    """The corpus audit calls detect() once per line of the repo. Until 2026-12-17
    every one of those windows went through the heredoc strip, the pipeline scan
    and the regexes: the audit's test below took 449 s alone on a Windows desktop
    and ran past the suite's limit of 600 s per test when the box was busy."""
    reached = []
    real = pred._strip_heredoc_bodies
    monkeypatch.setattr(pred, "_strip_heredoc_bodies",
                        lambda text: reached.append(text) or real(text))
    # parsed, used, header and ahead hold sed and head inside a longer word.
    assert detect("n=$(grep -n MARK host.sh)\necho parsed used header ahead | python3\n") is None
    assert reached == []
    assert detect(FOXTROT) is not None  # CONTROL: a slice word goes all the way
    assert len(reached) == 1


def test_advisory_names_the_helper_and_the_guardrail():
    text = advisory_text(detect(ECHO))
    assert "extract-embedded-block.sh" in text
    assert "guard-2222" in text
    assert "ADVISORY ONLY" in text


def test_advisory_sends_a_reader_to_the_read_tool():
    """The helper extracts embedded EXECUTABLE blocks only. A reader told only to
    use it gets "not found" on an ordinary function (g-378-15632: 375 in a row)."""
    text = advisory_text(detect(ECHO))
    assert "Read tool" in text and "offset" in text
    assert '"not found"' in text


# --- one long line must not stall the hook (review of ) --------------
LONG_LINES = [
    '"grep -n x f; " + "sed -n " * 28000',
    '"grep -n x f; " + "sed -n 1," * 25000',
    '"grep -n x f; " + "head -n " * 25000',
    '"awk " * 50000',
    '"sed -n 1,5p f " + "| x " * 60000 + "| python3"',
    '"sed -n 1,5p f |" + "\\n" * 100000 + " python3"',
    '"eval " + "$(sed " * 30000',
    '"sed -n 1,5p f > x;" * 10000 + " bash x"',
    # one pipeline of many slices, written to a file: 14 s at 158,000 characters
    # before form C found the write once per pipeline (third review)
    '"echo a > f; python3 f; sed -n " + "1,2p " * 20000',
    '"echo a > f; python3 f; " + "head -n 5 | tail -n 3 | " * 8000 + "cat"',
    '"ssh " * 50000 + "| python3 && sed -n 1,2p f"',
    '"eval " * 50000 + "sed -n 1,2p f | cat | python3 x"',
    '"{ " * 20000 + "sed -n 1,2p f; " + "} | python3 x; " * 20000',
    '"# \'" * 50000 + "\\nsed -n 1,2p f | cat"',
    '"sed -n /" + "a" * 100000 + " | python3"',
]


@pytest.mark.parametrize("expr", LONG_LINES)
def test_a_long_line_is_read_in_linear_time(expr):
    """REGRESSION (review of , 2026-12-19). Each slice pattern was one
    regex that scanned on from every command word to the end of its line: 10 s
    on a 5,000-character line of "sed -n ", and no answer inside 20 s on any of
    the first four rows here. The gate runs before every Bash call that names
    sed, awk or head, under a 15 s limit. Each row is now read in under a second;
    the child process turns a return of the old cost into a failure in 20 s."""
    code = ("import sys; sys.path.insert(0, %r); "
            "from _embedded_block_predicate import detect; detect(%s)" % (SCRIPTS, expr))
    subprocess.run([sys.executable, "-c", code], check=True, timeout=20, cwd=PROJECT_ROOT)


def test_detect_never_raises_on_broken_shell_text():
    """The gate fails open, so a predicate that raises is silent on every command
    it raises on. Fixed seed: 10,000 texts stitched from the pieces the patterns
    read, in no sensible order."""
    pieces = ["sed -n ", "'3,9p'", '"$a,$b p"', '"${a},$((a+4))p"', "awk ", "'NR>=s && NR<e'",
              "head -n ", "tail -n ", "grep -n x f", "| ", "|& ", "; ", "&& ", "|| ", "\n", "\r\n",
              "\\\n", "python3 ", "bash ", "-n ", "-c ", "- ", "<(", "$(", "`", ")", "{ ", "} ",
              "> out.py", "2>&1 ", "eval ", "source ", "'", '"', "\\", "$", "${", "$((", "f.sh ",
              "<<EOF\n", "EOF\n", "bash <<EOF\n", "x=", "env ", "if ", "then ", "NR==FNR", "+5p",
              "\\$p", ",", "p", " ",
              # the third review's spellings, and two derivations so the shape can form
              "# ", "ssh b ", "x-ssh.sh ", "/a/,/b/p", '"$a,$b"p', "-En ", "head -40 ", "rg -n x f",
              "1> ", "< ", "{p;}", ". ", "/tmp/x ", "do { ", "-o pipefail ", "bash -c ",
              "s=$(grep -n x f); ", "e=$(grep -n y f); "]
    rnd = random.Random(20261219)
    fired = 0
    for _ in range(10000):
        text = "".join(rnd.choice(pieces) for _ in range(rnd.randint(1, 14)))
        found = detect(text)
        assert found is None or found["form"] in ("derive+slice", "slice+interpret"), text
        if found:
            fired += 1
            assert "ADVISORY ONLY" in advisory_text(found)
    assert fired, "the pieces must be able to form the shape, or this test reads nothing"


# --- the gate, end to end through the real wrapper ----------------------------
def _run_gate(payload):
    return subprocess.run(
        bash_cmd(GATE), input=json.dumps(payload), capture_output=True,
        text=True, cwd=PROJECT_ROOT, timeout=60)


def test_gate_advises_but_never_denies():
    r = _run_gate({"tool_name": "Bash", "tool_input": {"command": BRAVO}})
    assert r.returncode == 0
    hso = json.loads(r.stdout)["hookSpecificOutput"]
    assert hso["permissionDecision"] == "allow", "advisory must NEVER deny"
    # allow+reason alone does not reach the model (); the delivering
    # field is additionalContext, so assert that field specifically.
    assert "extract-embedded-block.sh" in hso["additionalContext"]


def test_gate_silent_on_ordinary_command():
    r = _run_gate({"tool_name": "Bash",
                   "tool_input": {"command": "sed -n '1,25p' README.md"}})
    assert r.returncode == 0
    assert r.stdout.strip() == ""


@pytest.mark.parametrize("payload", [
    {}, {"tool_name": "Bash"}, {"tool_name": "Bash", "tool_input": None},
    {"tool_name": "Bash", "tool_input": {"command": None}},
    {"tool_name": "Edit", "tool_input": {"command": BRAVO}},
])
def test_gate_fails_open_on_every_malformed_shape(payload):
    """A hook that breaks must never break the Bash tool (guard-591)."""
    r = _run_gate(payload)
    assert r.returncode == 0
    assert r.stdout.strip() == ""


def test_gate_wrapper_never_propagates_python_rc():
    """guard-591: the bash wrapper MUST always exit 0, never `exit $RC`."""
    body = open(GATE, encoding="utf-8").read()
    assert "exit $RC" not in body
    assert body.rstrip().endswith("exit 0")


# --- the detective ------------------------------------------------------------
def test_audit_reports_a_positive_control_and_a_count():
    r = subprocess.run(bash_cmd(AUDIT, "--json"), capture_output=True,
                       text=True, cwd=PROJECT_ROOT, timeout=900)
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    # A zero from a scanner that is not scanning is indistinguishable from a
    # clean corpus (guard-2298). The control is what makes the count readable.
    assert d["positive_control"] == "PASS"
    assert d["files_scanned"] > 0
    assert d["count"] == len(d["findings"])


def test_audit_reports_broken_rather_than_a_reassuring_zero():
    """The control gate is the load-bearing half: the script must exit non-zero
    and say BROKEN when the predicate cannot fire, never print a clean 0."""
    src = open(os.path.join(SCRIPTS, "embedded-block-hand-roll-audit.py"),
               encoding="utf-8").read()
    assert "BROKEN" in src
    assert "return 2" in src


# --- heredoc bodies: data vs execution (found LIVE, not by inspection) --------
def test_written_heredoc_prose_does_not_fire():
    """REGRESSION, measured in production .

    Minutes after the gate was wired, it fired on `cat > record.md <<'EOF'`
    whose PROSE described the hand-rolled shape -- an experience record about
    this very defect. Docs, guardrail text and commit messages all discuss the
    shape by quoting it, so without heredoc-body stripping the gate accuses
    every document that explains it. guard-2222 already carries times_noise 9;
    an advisory that cries wolf is ignored inside a day, which would retire the
    whole deliverable. This is the gate-side counterpart of the prose filtering
    guard-319 mandates for corpus scanners -- the detective got _prose_filter
    and the gate originally got nothing."""
    cmd = (
        "cat > rec.md <<'MDEOF'\n"
        "The invariant: a line number is obtained via grep -n and the file is\n"
        "then sliced by it. The awk NR> variant and sed -n \"${start},${end}p\"\n"
        "are the commonest computed-bound forms.\n"
        "MDEOF\n"
        "echo done"
    )
    assert detect(cmd) is None


def test_shell_heredoc_that_executes_the_shape_still_fires():
    """The exception that keeps the stripping honest: a body fed to bash IS
    executed, so it is real code and must still be caught."""
    cmd = ("bash <<'EOF'\n"
           "start=$(grep -n MARKER h.sh | cut -d: -f1)\n"
           "end=$(grep -n CLOSE h.sh | cut -d: -f1)\n"
           "sed -n \"${start},${end}p\" h.sh\n"
           "EOF")
    assert detect(cmd) is not None


def test_python_heredoc_body_is_data_not_shell():
    """A `python3 - <<EOF` body is PYTHON; a shell-shaped string inside it is a
    literal, not an execution -- the same distinction the detective draws for
    .py files. Keeping python bodies made the gate fire on its own harness."""
    cmd = ("py -3 - <<'PYEOF'\n"
           "CASES = [\"grep -n M h.sh\", \"sed -n '1,9p' h.sh\"]\n"
           "PYEOF")
    assert detect(cmd) is None


def test_unterminated_written_heredoc_strips_to_end():
    """Direction-of-error is deliberate. guard-2655 says a scanner must SKIP
    rather than SWALLOW, but that governs ACCUSING; here swallowing produces
    FEWER accusations. For an advisory a false negative is a missed reminder,
    while a false positive is noise that retires the gate -- so strip
    generously when the closing delimiter never arrives."""
    cmd = "cat > x.md <<'EOF'\ngrep -n M h.sh then sed -n '1,9p' h.sh"
    assert detect(cmd) is None
