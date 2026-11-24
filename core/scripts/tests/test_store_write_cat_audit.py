"""Behavioural tests for store-write-cat-audit.py, the Layer C detective of the
store-write-cat triad (g-115-4790, guard-2455).

The script had no test: the carrier drain's verify and post-merge gates both read
UNMEASURED on it (g-306-284 occurrence 426), because a changed file that no test
references cannot be scored. The audit's whole interface is a printed report and an
exit code, so these run it the way a sweep runs it -- a real process, real files --
and read the report and the code, not an import (guard-1451, as in
test_store_write_cat_gate.py).

Pinned here: the report line, the one-line summary that carries the denominator, the
exit code in BOTH modes (guard-4194: the default mode reports only and is not the audit
mode), whole-file reading from both sides (an assertion on an earlier line, a hit on a
later line), that the report never writes, and that the audit and the gate decide through
ONE predicate. Fixtures use the measured incident shape (guard-2455): a cat-substitution
of a payload file passed to a store-write wrapper.
"""

import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))

AUDIT = SCRIPT_DIR / "store-write-cat-audit.py"

HIT = 'bash core/scripts/wm-set.sh k "$(cat x.txt)"\n'
ASSERTED = (
    "test -s x.txt || exit 1\n"
    "grep -q SENTINEL-ONE x.txt || exit 1\n"
    'bash core/scripts/wm-set.sh k "$(cat x.txt)"\n'
)
SIZE_ONLY = (
    "test -s x.txt || exit 1\n"
    'bash core/scripts/wm-set.sh k "$(cat x.txt)"\n'
)
PLAIN = 'echo "$(cat x.txt)"\n'
LATE_HIT = "echo preparing\n" + HIT


def _file(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def _audit(tmp_path, *args):
    return subprocess.run(
        [sys.executable, str(AUDIT), *map(str, args)],
        capture_output=True, text=True, cwd=tmp_path)


def _summary(hits, files):
    return f"[store-write-cat-audit] {hits} hit(s) across {files} file(s) scanned"


def _hit_lines(r):
    """Every report line: the one-line summary is the only line that is not a hit."""
    return [ln for ln in r.stdout.splitlines() if not ln.startswith("[store-write-cat-audit]")]


def test_a_hit_is_reported_with_its_path_and_reason(tmp_path):
    f = _file(tmp_path, "hit.sh", HIT)
    r = _audit(tmp_path, f)
    (line,) = _hit_lines(r)
    assert re.match(
        rf"{re.escape(str(f))}:\d+: REFUSED: \$\(cat x\.txt\) is passed to wm-set\.sh", line), line
    assert r.stdout.splitlines()[-1] == _summary(1, 1)


def test_a_file_that_asserts_its_payload_first_is_clean(tmp_path):
    f = _file(tmp_path, "asserted.sh", ASSERTED)
    r = _audit(tmp_path, f)
    assert r.returncode == 0
    assert _hit_lines(r) == []
    assert r.stdout.splitlines()[-1] == _summary(0, 1)


def test_exit_on_hits_is_the_only_thing_that_makes_a_hit_nonzero(tmp_path):
    hit = _file(tmp_path, "hit.sh", HIT)
    clean = _file(tmp_path, "clean.sh", ASSERTED)
    assert _audit(tmp_path, hit).returncode == 0
    assert _audit(tmp_path, "--exit-on-hits", hit).returncode == 1
    assert _audit(tmp_path, "--exit-on-hits", clean).returncode == 0


def test_a_mixed_batch_names_only_the_offender_and_counts_every_file(tmp_path):
    hit = _file(tmp_path, "hit.sh", HIT)
    ok = _file(tmp_path, "ok.sh", ASSERTED)
    plain = _file(tmp_path, "plain.sh", PLAIN)
    r = _audit(tmp_path, "--exit-on-hits", ok, hit, plain)
    assert r.returncode == 1
    (line,) = _hit_lines(r)
    assert line.startswith(str(hit) + ":")
    assert r.stdout.splitlines()[-1] == _summary(1, 3)


def test_no_paths_still_prints_the_denominator(tmp_path):
    r = _audit(tmp_path)
    assert r.returncode == 0
    assert r.stdout.strip() == _summary(0, 0)


def test_a_size_test_alone_is_still_a_hit(tmp_path):
    f = _file(tmp_path, "size_only.sh", SIZE_ONLY)
    r = _audit(tmp_path, "--exit-on-hits", f)
    assert r.returncode == 1
    assert len(_hit_lines(r)) == 1


def test_the_whole_file_is_read_so_a_hit_on_a_later_line_is_found(tmp_path):
    f = _file(tmp_path, "late.sh", LATE_HIT)
    assert len(_hit_lines(_audit(tmp_path, f))) == 1


def test_the_report_never_modifies_what_it_scans(tmp_path):
    f = _file(tmp_path, "hit.sh", HIT)
    before = (f.read_bytes(), sorted(p.name for p in tmp_path.iterdir()))
    _audit(tmp_path, "--exit-on-hits", f)
    assert (f.read_bytes(), sorted(p.name for p in tmp_path.iterdir())) == before


@pytest.mark.parametrize("text", [
    HIT,
    ASSERTED,
    SIZE_ONLY,
    PLAIN,
    LATE_HIT,
    "grep -q SENT x.txt\n" + HIT,
    'bash core/scripts/meta-set.sh k "$(<x.txt)"\n',
    "bash core/scripts/meta-set.sh k `cat x.txt`\n",
    "bash core/scripts/aspirations-update-goal.sh g-1 status pending\n",
])
def test_the_audit_and_the_gate_decide_through_one_predicate(tmp_path, text):
    from _store_write_cat_predicate import decide
    reason = decide(text)
    r = _audit(tmp_path, _file(tmp_path, "case.sh", text))
    if reason:
        assert reason in r.stdout
    else:
        assert _hit_lines(r) == []
