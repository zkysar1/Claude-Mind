"""The BSD `stat -f %m` mtime fallback can never reach arithmetic ().

`stat -f %m FILE` is BSD for "the mtime of FILE". On GNU stat (Linux, Git Bash)
`-f` means --file-system and `%m` is read as a second FILE operand, so for an
existing FILE it prints a multi-line report opening `  File: "..."` and exits 1.
Whenever `stat -c %Y` failed while the file existed, the old
`$(stat -c %Y X || stat -f %m X || echo 0)` captured that report, and the next
`$(( now - v ))` aborted the wrapper under `set -u` ("File: unbound variable").
Measured twice on the daemon spawn lock while several sessions raced it
(2026-09-29 and 2026-10-29). When BOTH forms failed (the lock vanished
mid-check), `|| echo 0` made the lock look 45+ s stale, and the wrapper removed
a lock another session had just taken.

Three layers, each against the live files:
  1. every core/scripts stat call given a BSD `-f` format, in any spelling, is
     the canonical capture (no fallback) followed by a `case` that rejects
     anything non-numeric, or is declared in NOT_A_CAPTURE with its reason;
  2. each site's own two lines, run under `set -u` against a stat that fails
     the way GNU fails, do not abort and leave the value UNREADABLE_MEANS
     declares for that site: now (fresh), 0 (due or stale), or empty;
  3. both spawn locks, run whole: an unreadable lock is FRESH, so it is never
     removed, and a readable stale lock is still broken.
The positive control runs the OLD idiom through the same fake stat and must
abort, which proves the fake reproduces the race the sites are tested against.

THE FAKE MUST BE PUT ON PATH FROM INSIDE THE SCRIPT. Git for Windows' bash.exe
launcher puts /mingw64/bin and /usr/bin AHEAD of the PATH it inherits, so a fake
prepended from Python is shadowed by the real stat and every test passes
without ever exercising a failure (measured while writing this file). Every
target also carries an old mtime, so "the fake answered" and "the real stat
answered" give different values, and `_FAKE_LIVE` checks interception in the
same shell before anything is asserted.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
RUNTIME_SH = CORE_SCRIPTS / "_runtime.sh"
MIND_API_START = CORE_SCRIPTS / "mind-api-start.sh"
OLD_MTIME = 1_000_000_000  # 2001: no fallback value can equal it

# What an UNREADABLE mtime must mean at each site. Declared here, never read
# back from the site's own `case` line, so a fallback flipped between fresh and
# stale fails instead of being re-derived as correct:
#   "now"   the lock just appeared: fresh, never broken
#   "zero"  epoch: the stamp is due, the audit and the hold read as stale
#   "empty" left empty, for the caller to report as UNKNOWN
UNREADABLE_MEANS = {
    ("_runtime.sh", "lock_mtime"): "now",
    ("mind-api-start.sh", "lock_mtime"): "now",
    ("aspirations-evict-tick.sh", "lock_mtime"): "now",
    ("composite-gc-tick.sh", "lock_mtime"): "now",
    ("intake-pressure-tick.sh", "lock_mtime"): "now",
    ("stalled-goal-ratchet-tick.sh", "lock_mtime"): "now",
    ("aspirations-evict-tick.sh", "last"): "zero",
    ("composite-gc-tick.sh", "last"): "zero",
    ("intake-pressure-tick.sh", "last"): "zero",
    ("stalled-goal-ratchet-tick.sh", "last"): "zero",
    ("hook-fire-audit.sh", "mtime"): "zero",
    ("_daemon_host_hold.sh", "mtime"): "zero",
    ("stop-complete-check.sh", "SMTIME"): "empty",
    ("stop-complete-check.sh", "MMTIME"): "empty",
}

# The canonical capture: no `|| echo 0` / `|| date` tail, so a failure is EMPTY.
CAPTURE_RE = re.compile(
    r'^\s*(?P<var>\w+)="?\$\(stat -c (?P<fmt>[\x27"]?%[^\s\x27"]*[\x27"]?) (?P<arg>"[^"]+") 2>/dev/null'
    r' \|\| stat -f %m (?P=arg) 2>/dev/null\)"?\s*$'
)

# Any stat call given a BSD `-f` FORMAT, in any spelling. Discovery keys on that
# behaviour, not on one spelling of it (guard-5611): `-f '%m'` hands GNU the
# same argv as `-f %m`, and `-f%m` fails GNU's option parser and reads as 0.
BSD_FORMAT_RE = re.compile(r"""\bstat\b[^|;&]*\s-[A-Za-z]*f\s*['"]?%""")

# BSD-format calls that are deliberately not the mtime capture, each checked by
# hand. _paths.sh cap_log_file: GNU rejects `-f%z` at option parsing ("unknown
# option -- %", empty stdout, measured 2026-10-29), so `|| echo 0` yields a
# number, and the caller compares with a fail-open `[ -gt ] 2>/dev/null`.
# validate-paths.sh _vp_disk: the number of the disk that a folder is on, only ever compared with another
# answer of the same call. For a folder that is there GNU has answered `-c %d` by then.
NOT_A_CAPTURE = {("_paths.sh", "size"), ("validate-paths.sh", "disk")}

# `-c` fails for a matching path; in race mode `-f` prints GNU's filesystem
# report for it and exits 1, in gone mode both fail silently. Everything else,
# and every call with FAKE_STAT_MODE=off, reaches the real stat.
FAKE_STAT = r'''#!/usr/bin/env bash
target="${!#}"
if [ "${FAKE_STAT_MODE:-off}" != off ] && [[ "$target" == *"$FAKE_STAT_MATCH"* ]]; then
  if [ "$1" = -f ] && [ "$FAKE_STAT_MODE" = race ]; then
    printf '  File: "%s"\n    ID: 2dfa0f5a00000000 Namelen: 255     Type: ntfs\n' "$target"
    echo "stat: cannot read file system information for '%m': No such file or directory" >&2
  fi
  exit 1
fi
exec /usr/bin/stat "$@"
'''


class Site:
    def __init__(self, path: Path, lineno: int, capture: str, validator: str, var: str, arg: str):
        self.path, self.lineno = path, lineno
        self.capture, self.validator = capture, validator
        self.var, self.arg = var, arg

    @property
    def means(self) -> str:
        return UNREADABLE_MEANS.get((self.path.name, self.var), "undeclared")

    def __repr__(self) -> str:
        return f"{self.path.name}:{self.lineno}"


def _sites() -> tuple[list[Site], list[str], set]:
    """Every non-comment BSD-format stat line under core/scripts: the guarded
    captures, the shape violations, and the NOT_A_CAPTURE entries seen."""
    sites, bad, exempt = [], [], set()
    for sh in sorted(CORE_SCRIPTS.rglob("*.sh")):
        if "tests" in sh.relative_to(CORE_SCRIPTS).parts:
            continue
        lines = sh.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            if not BSD_FORMAT_RE.search(line) or line.lstrip().startswith("#"):
                continue
            where = f"{sh.relative_to(CORE_SCRIPTS)}:{i + 1}"
            m = CAPTURE_RE.match(line)
            if not m:
                lhs = re.match(r"\s*(?:local\s+)?(\w+)=", line)
                if lhs and (sh.name, lhs.group(1)) in NOT_A_CAPTURE:
                    exempt.add((sh.name, lhs.group(1)))
                    continue
                bad.append(f"{where}: not the canonical capture: {line.strip()}")
                continue
            var = m.group("var")
            following = [ln for ln in lines[i + 1:i + 3] if ln.strip()]
            validator = next((ln for ln in following
                              if f'case "${var}" in' in ln and "*[!0-9]*)" in ln), None)
            if validator is None:
                bad.append(f"{where}: ${var} is used without a non-numeric `case` guard")
                continue
            sites.append(Site(sh, i + 1, line, validator, var, m.group("arg")))
    return sites, bad, exempt


SITES, SHAPE_VIOLATIONS, EXEMPT_SEEN = _sites()


@pytest.fixture
def fake_stat(tmp_path: Path) -> Path:
    d = tmp_path / "fakebin"
    d.mkdir()
    p = d / "stat"
    p.write_text(FAKE_STAT, encoding="utf-8", newline="\n")
    p.chmod(0o755)
    return d


def _prelude(fake_dir: Path) -> str:
    # `cd && pwd` yields the form this shell's PATH needs (/c/... under MSYS).
    return f'PATH="$(cd {shlex.quote(fake_dir.as_posix())} && pwd):$PATH"'


def _fake_live(target: Path) -> str:
    """A line that prints FAKE_NOT_USED unless the fake intercepts `target`."""
    return f'stat -c %Y {shlex.quote(target.as_posix())} >/dev/null 2>&1 && echo FAKE_NOT_USED'


def _env(mode: str, match: str, **extra: str) -> dict:
    return {**os.environ, "FAKE_STAT_MODE": mode, "FAKE_STAT_MATCH": match, **extra}


def _bash(script: str, env: dict, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True,
                          env=env, timeout=timeout)


def _age(path: Path, mtime: float) -> None:
    os.utime(path, (mtime, mtime))


# --------------------------------------------------------------------------- #
# Layer 1 — shape
# --------------------------------------------------------------------------- #
def test_every_site_is_found_and_guarded():
    assert not SHAPE_VIOLATIONS, "\n".join(SHAPE_VIOLATIONS)
    # Positive control on the discovery itself: a scan that finds nothing must
    # not pass, and a new site must declare what an unreadable mtime means.
    found = {(s.path.name, s.var) for s in SITES}
    assert found == set(UNREADABLE_MEANS), (
        f"undeclared: {sorted(found - set(UNREADABLE_MEANS))}; "
        f"declared but not found: {sorted(set(UNREADABLE_MEANS) - found)}")
    assert EXEMPT_SEEN == NOT_A_CAPTURE, EXEMPT_SEEN


def test_discovery_sees_every_spelling_of_the_bsd_format():
    """guard-5611: a spelling the scan cannot see is a site nothing checks."""
    for fmt in ("%m", "'%m'", '"%m"', "%Sm"):
        line = f'    v=$(stat -c %Y "$F" 2>/dev/null || stat -f {fmt} "$F" 2>/dev/null)'
        assert BSD_FORMAT_RE.search(line), line
    for line in ('    v=$(stat -c %Y "$F" 2>/dev/null || stat -f%m "$F" 2>/dev/null || echo 0)',
                 '    v=$(stat -L -f %m "$F" 2>/dev/null)', '    v=$(stat -Lf %m "$F")'):
        assert BSD_FORMAT_RE.search(line), line
        assert not CAPTURE_RE.match(line), line
    assert not BSD_FORMAT_RE.search('    v=$(stat -c %Y "$F" 2>/dev/null)')
    assert not BSD_FORMAT_RE.search('    df -f %m')


def test_shape_check_rejects_the_old_idiom():
    """The lint must fail the idiom it exists to forbid."""
    old = '    v=$(stat -c %Y "$F" 2>/dev/null || stat -f %m "$F" 2>/dev/null || echo 0)'
    unguarded = '    v=$(stat -c %Y "$F" 2>/dev/null || stat -f %m "$F" 2>/dev/null)'
    assert not CAPTURE_RE.match(old)
    m = CAPTURE_RE.match(unguarded)
    assert m and m.group("var") == "v"


# --------------------------------------------------------------------------- #
# Layer 2 — each site's own lines, from the live file
# --------------------------------------------------------------------------- #
def _run_site(site: Site, mode: str, tmp_path: Path, fake_dir: Path):
    # The fake matches on this directory name, so only the target is affected.
    base = tmp_path / "statefake"
    base.mkdir(exist_ok=True)
    m = re.fullmatch(r'"\$(\w+)(/[^"]*)?"', site.arg)
    assert m, f"{site}: unexpected stat argument {site.arg}"
    name, suffix = m.group(1), m.group(2) or ""
    if suffix:
        target = base / suffix.lstrip("/")
        assign = f"{name}={shlex.quote(base.as_posix())}"
    else:
        target = base / "target"
        assign = f"{name}={shlex.quote(target.as_posix())}"
    target.write_text("x\n", encoding="utf-8")
    _age(target, OLD_MTIME)
    use = "" if site.means == "empty" else f": $(( {site.var} + 0 )); echo ARITH_OK"
    script = "\n".join(["set -u", _prelude(fake_dir), _fake_live(target),
                        "now=$(date +%s)", assign, site.capture, site.validator,
                        f'printf "VALUE=[%s]\\n" "${site.var}"', use])
    r = _bash(script, _env(mode, "statefake"))
    value = re.search(r"VALUE=\[(.*?)\]", r.stdout, re.S)
    return r, (value.group(1) if value else None)


@pytest.mark.parametrize("site", SITES, ids=repr)
@pytest.mark.parametrize("mode", ["race", "gone"])
def test_site_survives_a_failed_stat_under_set_u(site, mode, tmp_path, fake_stat):
    r, value = _run_site(site, mode, tmp_path, fake_stat)
    assert "FAKE_NOT_USED" not in r.stdout, "the fake stat was shadowed — nothing was tested"
    assert r.returncode == 0, f"{site} aborted ({mode}): {r.stderr}"
    assert "unbound variable" not in r.stderr, r.stderr
    assert "syntax error" not in r.stderr, r.stderr
    assert value is not None, r.stdout
    assert value != str(OLD_MTIME), f"{site}: read the real mtime, so the failure never reached it"
    if site.means == "empty":
        assert value == "", f"{site} ({mode}) kept {value!r}"
        return
    assert re.fullmatch(r"\d+", value), f"{site} ({mode}) kept {value!r}"
    assert "ARITH_OK" in r.stdout, r.stdout
    if site.means == "zero":
        assert value == "0", f"{site} ({mode}): unreadable must read as epoch, got {value}"
    else:
        assert site.means == "now", f"{site}: not declared in UNREADABLE_MEANS"
        assert abs(int(value) - time.time()) < 300, f"{site} ({mode}): unreadable must read as fresh, got {value}"


@pytest.mark.parametrize("site", SITES, ids=repr)
def test_site_still_reads_a_real_mtime(site, tmp_path, fake_stat):
    """Control: with stat working, each site gets the file's real mtime, so the
    guard is not passing by making every value a constant."""
    r, value = _run_site(site, "off", tmp_path, fake_stat)
    assert r.returncode == 0, r.stderr
    assert "FAKE_NOT_USED" in r.stdout  # the interception check itself is live
    assert value == str(OLD_MTIME), (value, r.stderr)


def _old_idiom(target: Path, fake_dir: Path) -> str:
    return "\n".join([
        "set -u", _prelude(fake_dir),
        f"F={shlex.quote(target.as_posix())}",
        'v=$(stat -c %Y "$F" 2>/dev/null || stat -f %m "$F" 2>/dev/null || echo 0)',
        ": $(( 1 - v ))",
        "echo SURVIVED",
    ])


def test_positive_control_the_old_idiom_aborts_on_the_race(tmp_path, fake_stat):
    target = tmp_path / "statefake" / "target"
    target.parent.mkdir()
    target.write_text("x\n", encoding="utf-8")
    r = _bash(_old_idiom(target, fake_stat), _env("race", "statefake"))
    assert "SURVIVED" not in r.stdout, r.stdout
    assert r.returncode != 0
    assert "File" in r.stderr, r.stderr
    # ...and only the race does it: the same script with stat working survives.
    ok = _bash(_old_idiom(target, fake_stat), _env("off", "statefake"))
    assert "SURVIVED" in ok.stdout, (ok.stdout, ok.stderr)


# --------------------------------------------------------------------------- #
# Layer 3 — both spawn locks, run whole
# --------------------------------------------------------------------------- #
def _lock_script(impl: str, rt: Path, fake_dir: Path) -> str:
    pre = f"{_prelude(fake_dir)}\n{_fake_live(rt / 'daemon.wrapper.lock')}\n"
    if impl == "runtime":
        return (f"{pre}source {shlex.quote(RUNTIME_SH.as_posix())}\nset -u\n"
                'rt_acquire_spawn_lock; echo "rc=$?"')
    src = MIND_API_START.read_text(encoding="utf-8")
    func = re.search(r"^_acquire_spawn_lock\(\) \{\n.*?^\}\n", src, re.M | re.S)
    assert func, "mind-api-start.sh: _acquire_spawn_lock not found"
    return (f"{pre}{func.group(0)}\nset -u\nRT_DIR={shlex.quote(rt.as_posix())}\n"
            '_acquire_spawn_lock; echo "rc=$?"')


def _held_lock(tmp_path: Path) -> tuple[Path, Path]:
    rt = tmp_path / "rt"
    rt.mkdir()
    lock = rt / "daemon.wrapper.lock"
    lock.write_text("999:123\n", encoding="utf-8")
    # An hour old: a stat that WORKS reads this lock as stale and breaks it, so
    # the unreadable cases below can only pass if the failure reached the code.
    _age(lock, lock.stat().st_mtime - 3600)
    return rt, lock


@pytest.mark.parametrize("impl", ["runtime", "mind-api-start"])
@pytest.mark.parametrize("mode", ["race", "gone"])
def test_spawn_lock_with_unreadable_mtime_is_never_broken(impl, mode, tmp_path, fake_stat):
    rt, lock = _held_lock(tmp_path)
    # The lock waits 40 fixed iterations, each forking two fake-stat bash
    # scripts, so its wall time is fork cost, not the 2 s bound: ~38 s solo, and
    # past 120 s with three pytest runs beside the live fleet (measured 2026-10-29).
    r = _bash(_lock_script(impl, rt, fake_stat),
              _env(mode, "daemon.wrapper.lock", RT_DIR=rt.as_posix()), timeout=480)
    assert "FAKE_NOT_USED" not in r.stdout, "the fake stat was shadowed — nothing was tested"
    assert "unbound variable" not in r.stderr, r.stderr
    # It waited out its bound and gave up: the holder's lock is untouched.
    assert "rc=1" in r.stdout, (r.stdout, r.stderr)
    assert lock.read_text(encoding="utf-8") == "999:123\n"


@pytest.mark.parametrize("impl", ["runtime", "mind-api-start"])
def test_spawn_lock_still_breaks_a_readable_stale_lock(impl, tmp_path, fake_stat):
    """Control: the fix must not make every lock fresh."""
    rt, lock = _held_lock(tmp_path)
    r = _bash(_lock_script(impl, rt, fake_stat),
              _env("off", "daemon.wrapper.lock", RT_DIR=rt.as_posix()))
    assert "rc=0" in r.stdout, (r.stdout, r.stderr)
    assert lock.read_text(encoding="utf-8") != "999:123\n"
