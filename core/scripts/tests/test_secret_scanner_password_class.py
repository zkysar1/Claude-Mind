"""Pins for `check-no-hardcoded-secrets.sh --scan-password-class` ().

The scanner's token shapes are all PREFIX-anchored, so a plaintext password matches
none of them. This mode adds that class as an AUDIT, and these tests pin the four
properties that make it safe to run on a schedule:

  * it FINDS the class (one positive control per sub-class);
  * it never PRINTS the value (the redaction pin: the report is stored in logs and
    transcripts, so a report that echoed the matched line would re-expose it);
  * it keeps noise OFF the exit code (tiers: only LIKELY exits 1);
  * it cannot report a clean result it did not earn (an empty population, an
    unreadable HEAD, or a broken classifier all exit 2, never 0).

Every credential-shaped literal is assembled at runtime from fragments, so this
file does not trip the scanner it tests and needs no allowlist entry (guard-3518).
The values are filler, not credentials.

Each "this must NOT be reported" case rides in a repo that ALSO holds a known
positive. A scanner that found nothing at all would pass a bare negative control
and prove nothing; the positive in the same repo is what shows the scan was live.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv[0]

SCANNER = Path(__file__).resolve().parents[1] / "check-no-hardcoded-secrets.sh"

# Assembled at runtime -- see module docstring. Both are rich: 10+ chars, 3+ classes.
V = "Ab1!" + "cdefghij"
W = "Zq9#" + "wXyVuTsR"


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)


def _make_repo(tmp_path, files, name="r", commit=True):
    """A git repo whose HEAD holds `files` ({relpath: text or bytes})."""
    r = tmp_path / name
    r.mkdir()
    _git(tmp_path, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "t")
    for rel, body in files.items():
        p = r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            p.write_bytes(body)
        else:
            p.write_text(body)
    if commit:
        _git(r, "add", "-A")
        _git(r, "commit", "-q", "-m", "fixture")
    return r


def _scan(repo, *args, env_extra=None):
    env = os.environ.copy()
    env.pop("ALLOW_SECRETS_IN_COMMIT", None)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [BASH, str(SCANNER), *(args or ("--scan-password-class",))],
        cwd=str(repo), capture_output=True, text=True, check=False, env=env,
    )


POSITIVE = "scripts/pos.js"
POSITIVE_LINE = 'const password = "%s";\n' % V

# (id, relpath, line, sub-class reported)
CONTROLS = [
    ("assign-js",      "scripts/c.js",   'const password = "%s";' % V,                                   "assign"),
    ("assign-yaml",    "config/c.yaml",  'password: "%s"' % V,                                           "assign"),
    ("assign-kwarg",   "src/c.py",       "connect(host=h, password='%s')" % V,                           "assign"),
    ("fallback-nullish", "scripts/c.mjs", "const PASSWORD = process.env.SMOKE_PASSWORD ?? '%s';" % V,    "fallback"),
    ("fallback-or-or", "scripts/c.js",   'const PASSWORD = process.env.X_PASSWORD || "%s";' % V,         "fallback"),
    ("fallback-py-or", "src/c.py",       'pw = os.environ.get("X_PASSWORD") or "%s"' % V,                "fallback"),
    ("default-getenv", "src/c.py",       'pw = os.getenv("DB_PASSWORD", "%s")' % V,                      "default"),
    ("default-shell",  "ops/c.sh",       'echo "${DB_PASSWORD:-%s}"' % V,                                "default"),
    ("url-userinfo",   "src/c.js",       'const u = "postgres://svc:%s@db.invalid/app";' % V,            "url"),
    ("conn-string",    "src/c.cs",       'var c = "Server=h;Database=d;Password=%s;";' % V,              "conn"),
]


# -- it FINDS the class, and never prints the value -----------------------------

@pytest.mark.parametrize("cid,rel,line,sub", CONTROLS, ids=[c[0] for c in CONTROLS])
def test_each_subclass_is_found_and_the_value_is_never_printed(tmp_path, cid, rel, line, sub):
    r = _make_repo(tmp_path, {rel: line + "\n"})
    res = _scan(r)
    both = res.stdout + res.stderr
    assert res.returncode == 1, both
    assert "LIKELY - each fails the audit" in res.stdout, both
    assert "%s:1 [%s]" % (rel, sub) in res.stdout, both
    # redaction: the positive assertions above prove a report WAS produced, so these
    # absences are meaningful. Neither the value nor any slice of the matched line.
    assert V not in both
    assert V[4:] not in both and V[:6] not in both
    assert line not in both


def test_report_carries_only_derived_fields(tmp_path):
    r = _make_repo(tmp_path, {POSITIVE: POSITIVE_LINE})
    out = _scan(r).stdout
    assert "%s:1 [assign] len=%d classes=lUds" % (POSITIVE, len(V)) in out


# -- noise stays off the exit code (tiers) --------------------------------------

def test_test_paths_are_listed_but_never_fail_the_audit(tmp_path):
    r = _make_repo(tmp_path, {"__tests__/a.test.ts": POSITIVE_LINE, "src/ok.js": "const x = 1;\n"})
    res = _scan(r)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "test-path - listed, does not fail the audit" in res.stdout
    assert "__tests__/a.test.ts:1 [assign]" in res.stdout
    assert "LIKELY - each fails" not in res.stdout


def test_placeholder_hits_are_counted_not_listed(tmp_path):
    r = _make_repo(tmp_path, {"src/a.js": 'const password = "changeme-please";\n'})
    res = _scan(r)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "placeholder=1" in res.stdout
    assert "src/a.js" not in res.stdout


def test_a_rich_literal_containing_a_placeholder_word_is_still_likely(tmp_path):
    """A weak REAL password often contains a dictionary word ("admin"); demoting it
    on the word alone would hide exactly the credentials worth finding."""
    r = _make_repo(tmp_path, {"src/a.js": 'const password = "Admin-%s";\n' % V})
    res = _scan(r)
    assert res.returncode == 1, res.stdout + res.stderr
    assert "src/a.js:1 [assign]" in res.stdout


def test_a_plain_short_literal_is_possible_not_likely(tmp_path):
    r = _make_repo(tmp_path, {"src/a.js": 'const password = "abcdefgh";\n'})
    res = _scan(r)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "possible - listed, does not fail the audit" in res.stdout
    assert "src/a.js:1 [assign] len=8 classes=l" in res.stdout


def test_likely_is_never_capped_but_the_other_listings_are(tmp_path):
    files = {"scripts/l%02d.js" % i: POSITIVE_LINE for i in range(30)}
    files.update({"__tests__/t%02d.test.js" % i: POSITIVE_LINE for i in range(30)})
    out = _scan(_make_repo(tmp_path, files)).stdout
    likely_rows = [ln for ln in out.splitlines() if ln.startswith("    scripts/l")]
    test_rows = [ln for ln in out.splitlines() if ln.startswith("    __tests__/t")]
    assert len(likely_rows) == 30, "a LIKELY hit must never be dropped by the listing cap"
    assert len(test_rows) == 25
    assert "(+5 more not listed)" in out
    assert "LIKELY=30" in out and "test-path=30" in out


def test_a_line_matching_two_subclasses_counts_once(tmp_path):
    """`password = "<lit>" || "<lit>"` is both an assignment and a fallback."""
    r = _make_repo(tmp_path, {"src/a.js": 'const password = "%s" || "%s";\n' % (V, W)})
    out = _scan(r).stdout
    assert "LIKELY=1" in out, out


# -- negatives: each rides beside a positive so the scan is demonstrably live ---

NEGATIVES = [
    ("env-lookup-no-literal", "scripts/n.js", "const password = process.env.DB_PASSWORD;"),
    ("template-syntax",       "scripts/n.js", 'const password = "${DB_PASSWORD}";'),
    ("angle-placeholder",     "scripts/n.yaml", "password: <your-password-here>"),
    ("too-short",             "scripts/n.js", 'const password = "abc";'),
    ("empty",                 "scripts/n.js", 'const password = "";'),
    ("whitespace-in-literal", "scripts/n.js", 'const password = "correct horse battery staple";'),
    ("not-a-password-name",   "scripts/n.js", 'const apiKey = "%s";' % V),
    ("printf-format",         "scripts/n.py", 'msg = "password: %s"'),
]


@pytest.mark.parametrize("nid,rel,line", NEGATIVES, ids=[n[0] for n in NEGATIVES])
def test_negative_controls_are_not_reported(tmp_path, nid, rel, line):
    r = _make_repo(tmp_path, {POSITIVE: POSITIVE_LINE, rel: line + "\n"})
    res = _scan(r)
    assert res.returncode == 1, res.stdout + res.stderr
    assert POSITIVE in res.stdout, "the scan was not live: no report for the known positive"
    assert rel not in res.stdout, "%s was reported but must not be:\n%s" % (nid, res.stdout)


# -- scope ----------------------------------------------------------------------

def test_prose_and_data_files_are_out_of_scope(tmp_path):
    files = {POSITIVE: POSITIVE_LINE}
    for rel in ("notes.md", "data.jsonl", "plain.txt", "rows.csv", "app.log", "package-lock.json"):
        files[rel] = POSITIVE_LINE
    out = _scan(_make_repo(tmp_path, files)).stdout
    assert POSITIVE in out
    for rel in ("notes.md", "data.jsonl", "plain.txt", "rows.csv", "app.log", "package-lock.json"):
        assert rel not in out


def test_scope_is_an_exclusion_list_so_a_new_file_type_is_scanned(tmp_path):
    out = _scan(_make_repo(tmp_path, {"app/page.vue": POSITIVE_LINE})).stdout
    assert "app/page.vue:1 [assign]" in out


def test_population_counts_files_in_scope_not_files_with_hits(tmp_path):
    files = {"a.js": "x\n", "b.py": "y\n", "c.sh": "z\n", "notes.md": "doc\n", "d.jsonl": "{}\n"}
    out = _scan(_make_repo(tmp_path, files)).stdout
    assert "scanned 3 in-scope text file(s)" in out
    assert "CLEAN" in out


def test_binary_blobs_are_ignored_like_the_other_audit(tmp_path):
    files = {POSITIVE: POSITIVE_LINE, "blob.bin": b"\x00\x01" + POSITIVE_LINE.encode() + b"\x00"}
    out = _scan(_make_repo(tmp_path, files)).stdout
    assert POSITIVE in out
    assert "blob.bin" not in out


# -- bypasses: per-line and per-file apply, the per-commit one does not ---------

def test_per_line_skip_marker_is_honored_and_counted(tmp_path):
    r = _make_repo(tmp_path, {"src/a.js": 'const password = "%s"; // secret-scanner: skip\n' % V, "src/ok.js": "1\n"})
    res = _scan(r)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "1 marked 'secret-scanner: skip'" in res.stdout


def test_per_file_allowlist_is_honored_and_counted(tmp_path):
    r = _make_repo(tmp_path, {"core/scripts/tests/fixtures/f.js": POSITIVE_LINE, "src/ok.js": "1\n"})
    res = _scan(r)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "1 hit(s) allowlisted by path" in res.stdout


def test_per_commit_override_does_not_silence_the_audit(tmp_path):
    r = _make_repo(tmp_path, {POSITIVE: POSITIVE_LINE})
    assert _scan(r, env_extra={"ALLOW_SECRETS_IN_COMMIT": "x"}).returncode == 1


# -- it cannot report a clean result it did not earn ----------------------------

def test_empty_population_is_inconclusive_not_clean(tmp_path):
    r = _make_repo(tmp_path, {"README.md": "# only prose\n"})
    res = _scan(r)
    assert res.returncode == 2
    assert "INCONCLUSIVE" in res.stderr
    assert "CLEAN" not in res.stdout + res.stderr


def test_unreadable_head_is_inconclusive_not_clean(tmp_path):
    r = _make_repo(tmp_path, {"a.js": "x\n"}, commit=False)
    res = _scan(r)
    assert res.returncode == 2, res.stdout + res.stderr
    assert "INCONCLUSIVE" in res.stderr
    # the empty-population guard would also exit 2 here; pin the DIAGNOSIS so the
    # operator is told the real cause (no commit to read), not "nothing in scope"
    assert "could not read HEAD" in res.stderr, res.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX shell shim for awk")
def test_a_broken_classifier_fails_the_self_check_instead_of_reporting_clean(tmp_path):
    """The silent-zero failure this mode exists to end, applied to the mode itself:
    an awk that reads its input and prints nothing must exit 2, not 0."""
    shim = tmp_path / "bin"
    shim.mkdir()
    fake = shim / "awk"
    fake.write_text("#!/bin/sh\ncat >/dev/null\n")
    fake.chmod(0o755)
    r = _make_repo(tmp_path, {POSITIVE: POSITIVE_LINE})
    res = _scan(r, env_extra={"PATH": str(shim) + os.pathsep + os.environ["PATH"]})
    assert res.returncode == 2, res.stdout + res.stderr
    assert "self-check" in res.stderr
    assert POSITIVE not in res.stdout


# -- the other modes are untouched ----------------------------------------------

def test_gate_8_is_not_armed_with_this_class(tmp_path):
    """DECISION PIN (). Staged mode must keep ignoring password-class strings.
    Arming Gate 8 with this class needs the conditions in
    core/config/rationale/secret-scanner-password-class.md; change this test
    deliberately, together with them, never as a side effect."""
    r = _make_repo(tmp_path, {"src/ok.js": "1\n"})
    (r / "src" / "new.js").write_text(POSITIVE_LINE)
    _git(r, "add", "src/new.js")
    env = os.environ.copy()
    env.pop("ALLOW_SECRETS_IN_COMMIT", None)
    # no argument = staged mode, exactly the way core/githooks/pre-commit calls it
    res = subprocess.run([BASH, str(SCANNER)], cwd=str(r), capture_output=True, text=True, check=False, env=env)
    assert res.returncode == 0, res.stdout + res.stderr


def test_scan_head_still_ignores_the_password_class(tmp_path):
    r = _make_repo(tmp_path, {POSITIVE: POSITIVE_LINE})
    res = _scan(r, "--scan-head")
    assert res.returncode == 0, res.stdout + res.stderr


def test_help_documents_the_mode_and_the_unknown_argument_error_lists_it(tmp_path):
    r = _make_repo(tmp_path, {"a.js": "x\n"})
    helped = _scan(r, "--help")
    assert helped.returncode == 0
    assert "--scan-password-class" in helped.stdout
    assert "scan-head" in helped.stdout
    bad = _scan(r, "--bogus")
    assert bad.returncode == 2
    assert "--scan-password-class" in bad.stderr
