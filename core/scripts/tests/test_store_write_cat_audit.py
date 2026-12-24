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


def _unreadable_lines(r):
    return [ln for ln in r.stdout.splitlines() if ": UNREADABLE: " in ln]


def test_paths_that_cannot_be_read_are_named_counted_and_fail_the_run(tmp_path):
    """, guard-5126: the summary counts files READ. Two paths that do not
    exist used to print '0 hit(s) across 2 file(s) scanned' and exit 0, under
    --exit-on-hits too, so a typo in a sweep's path list read as a clean corpus."""
    gone = [tmp_path / "gone-a.sh", tmp_path / "gone-b.sh"]
    for flags in ((), ("--exit-on-hits",)):
        r = _audit(tmp_path, *flags, *gone)
        assert r.returncode == 3, (flags, r.stdout, r.stderr)
        assert len(_unreadable_lines(r)) == 2
        for p in gone:
            assert f"{p}: UNREADABLE: " in r.stdout
        assert r.stdout.splitlines()[-1] == _summary(0, 0) + ", 2 unreadable"


def test_one_unreadable_path_fails_a_batch_whose_other_files_read_clean(tmp_path):
    """guard-5348: readability is judged per path, not in total. Files that read clean
    must not lend their count to a path that was never opened."""
    ok = _file(tmp_path, "ok.sh", ASSERTED)
    r = _audit(tmp_path, ok, tmp_path / "gone.sh")
    assert r.returncode == 3
    assert r.stdout.splitlines()[-1] == _summary(0, 1) + ", 1 unreadable"


def test_a_hit_and_an_unreadable_path_are_both_reported_and_the_unread_one_sets_the_code(tmp_path):
    hit = _file(tmp_path, "hit.sh", HIT)
    r = _audit(tmp_path, "--exit-on-hits", hit, tmp_path / "gone.sh")
    assert r.returncode == 3
    (line,) = [ln for ln in _hit_lines(r) if ": UNREADABLE: " not in ln]
    assert line.startswith(str(hit) + ":")
    assert len(_unreadable_lines(r)) == 1
    assert r.stdout.splitlines()[-1] == _summary(1, 1) + ", 1 unreadable"


def test_a_directory_and_a_dangling_symlink_are_unreadable_not_clean(tmp_path):
    """The other two unreadable inputs guard-5126 measured a fail-open tool counting as read."""
    d = tmp_path / "adir"
    d.mkdir()
    dangling = tmp_path / "dangling.sh"
    try:
        dangling.symlink_to(tmp_path / "nowhere")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")
    r = _audit(tmp_path, d, dangling)
    assert r.returncode == 3
    assert len(_unreadable_lines(r)) == 2
    assert r.stdout.splitlines()[-1] == _summary(0, 0) + ", 2 unreadable"


def test_the_framework_scripts_are_clean_and_every_one_was_read():
    """The executing caller of this detective (). The gate reads only the text of
    a Bash tool call, so a framework script that passes a cat-substituted file to a store
    writer without asserting it is invisible to the gate; this run is what sees it. The
    count is checked against the files handed over: a run that read fewer than it was
    given must fail here, not read as a smaller clean corpus (guard-3252)."""
    names = sorted(p.name for p in SCRIPT_DIR.glob("*.sh"))
    assert names, "the glob matched no framework script, so this test would measure nothing"
    read = 0
    for i in range(0, len(names), 200):  # chunked: one long argv overruns a Windows command line
        r = subprocess.run(
            [sys.executable, str(AUDIT), "--exit-on-hits", *names[i:i + 200]],
            capture_output=True, text=True, cwd=SCRIPT_DIR)
        assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-500:]
        m = re.fullmatch(r"\[store-write-cat-audit\] 0 hit\(s\) across (\d+) file\(s\) scanned",
                         r.stdout.splitlines()[-1])
        assert m, r.stdout[-500:]
        read += int(m.group(1))
    assert read == len(names)


def test_no_shipped_page_prints_a_store_write_that_the_gate_refuses(tmp_path):
    """An agent copies a code block of a skill, a rule or a page into one Bash call, and the gate judges that call alone.
    So each block is audited as a file of its own: a check in an earlier block of the page doesn't count for a later one."""
    root = SCRIPT_DIR.parents[1]
    pages = [root / "CLAUDE.md"] + [p for d in (".claude/skills", ".claude/rules", "core/config")
                                    for p in sorted((root / d).rglob("*.md"))]
    fence = re.compile(r"^[ \t]*(`{3,})[^\n]*\n(.*?)^[ \t]*\1[ \t]*$", re.S | re.M)
    where = {}
    for page in pages:
        text = page.read_text(encoding="utf-8", errors="replace")
        for m in fence.finditer(text):
            name = f"{len(where)}.txt"
            _file(tmp_path, name, m.group(2))
            where[name] = f"{page.relative_to(root).as_posix()}:{text.count(chr(10), 0, m.start()) + 1}"
    assert where, "no code block was found, so this test would measure nothing"
    names, refused = list(where), []
    for i in range(0, len(names), 1000):  # chunked: one long argv overruns a Windows command line
        chunk = names[i:i + 1000]
        r = _audit(tmp_path, *chunk)
        refused += [where[ln.split(":", 1)[0]] for ln in _hit_lines(r)]
        assert r.stdout.splitlines()[-1].endswith(f" across {len(chunk)} file(s) scanned"), r.stdout[-500:]
    assert refused == []
