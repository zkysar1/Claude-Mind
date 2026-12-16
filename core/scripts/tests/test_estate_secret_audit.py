"""Pins for core/scripts/estate-secret-audit.sh ().

The driver runs both scanner modes (--scan-head, --scan-password-class) in every repo the
estate enumerator lists, prints one line per repo and exits with the worst rc (2 outranks
1 outranks 0). Every credential-shaped literal is assembled at runtime from fragments so
this file does not trip the scanner it drives (guard-3518); the values are filler.

Each negative case rides beside a known positive in the same estate: a driver that scanned
nothing would pass a bare clean case and prove nothing.
"""

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _runtime_bash import BASH  # noqa: E402  guard-580

DRIVER = Path(__file__).resolve().parents[1] / "estate-secret-audit.sh"

TOKEN = "ghp" + "_" + "a1B2" * 9           # token class, caught by --scan-head
PASSWORD = "Ab1!" + "cdefghij"             # rich literal, caught by --scan-password-class


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)


def _repo(tmp_path, name, files):
    r = tmp_path / name
    r.mkdir()
    _git(tmp_path, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "t")
    for rel, body in files.items():
        p = r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "fixture")
    return r


CLEAN = {"src/app.js": "const answer = 42;\n"}


def _run(paths, env_extra=None):
    env = os.environ.copy()
    env["STORAGE_BACKEND"] = "local"
    env["ESTATE_SECRET_AUDIT_LIST_CMD"] = "printf '%s\\n' " + " ".join("'%s'" % p for p in paths)
    if env_extra:
        env.update(env_extra)
    return subprocess.run([BASH, DRIVER.as_posix()], capture_output=True, text=True, check=False, env=env)


def _line(out, path):
    return [ln for ln in out.splitlines() if ln.startswith(str(path) + " ")]


def test_clean_estate_exits_0_and_prints_the_denominator(tmp_path):
    a = _repo(tmp_path, "a", CLEAN)
    b = _repo(tmp_path, "b", CLEAN)
    r = _run([a, b])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "head=0" in _line(r.stdout, a)[0] and "password=0" in _line(r.stdout, a)[0]
    assert "2 path(s) from the enumerator; 2 scanned" in r.stdout
    assert "rc=0 CLEAN" in r.stdout


def test_token_hit_exits_1_beside_a_clean_repo(tmp_path):
    clean = _repo(tmp_path, "clean", CLEAN)
    tok = _repo(tmp_path, "tok", {"src/app.js": "const answer = 42;\n", "src/k.js": 'const k = "%s";\n' % TOKEN})
    r = _run([clean, tok])
    assert r.returncode == 1, r.stdout + r.stderr
    assert "head=1" in _line(r.stdout, tok)[0]
    assert "head=0" in _line(r.stdout, clean)[0]


def test_password_class_hit_exits_1_and_the_value_is_never_printed(tmp_path):
    clean = _repo(tmp_path, "clean", CLEAN)
    pw = _repo(tmp_path, "pw", {"scripts/c.js": 'const password = "%s";\n' % PASSWORD})
    r = _run([clean, pw])
    assert r.returncode == 1, r.stdout + r.stderr
    line = _line(r.stdout, pw)[0]
    assert "password=1" in line and "likely=1" in line
    assert PASSWORD not in r.stdout + r.stderr


def test_a_directory_that_is_not_a_repo_is_its_own_line_and_does_not_hide_a_hit(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    pw = _repo(tmp_path, "pw", {"scripts/c.js": 'const password = "%s";\n' % PASSWORD})
    r = _run([plain, pw])
    assert r.returncode == 1, r.stdout + r.stderr
    assert "NOT-A-REPO" in _line(r.stdout, plain)[0]
    assert "1 not a repo" in r.stdout


def test_a_listed_path_that_does_not_exist_is_unscannable_rc_2(tmp_path):
    pw = _repo(tmp_path, "pw", {"scripts/c.js": 'const password = "%s";\n' % PASSWORD})
    r = _run([tmp_path / "gone", pw])
    assert r.returncode == 2, r.stdout + r.stderr
    assert "UNSCANNABLE" in _line(r.stdout, tmp_path / "gone")[0]


def test_a_broken_awk_makes_the_run_inconclusive_never_clean(tmp_path):
    clean = _repo(tmp_path, "clean", CLEAN)
    # a function through BASH_ENV and not a stub on PATH: Git Bash on Windows puts its own awk ahead of the inherited PATH
    broken = tmp_path / "broken-awk.sh"
    broken.write_bytes(b"awk() { return 127; }\n")
    ok = _run([clean])
    assert ok.returncode == 0, ok.stdout + ok.stderr   # positive control: same repo, real awk
    r = _run([clean], env_extra={"BASH_ENV": broken.as_posix()})
    assert r.returncode == 2, r.stdout + r.stderr
    assert "INCONCLUSIVE" in r.stdout


def test_an_unreadable_enumerator_is_inconclusive_with_an_unknown_denominator(tmp_path):
    r = _run([], env_extra={"ESTATE_SECRET_AUDIT_LIST_CMD": "exit 3"})
    assert r.returncode == 2, r.stdout + r.stderr
    assert "DENOMINATOR: unknown" in r.stdout
