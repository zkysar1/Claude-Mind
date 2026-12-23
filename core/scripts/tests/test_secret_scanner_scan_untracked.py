"""Regression pins for `check-no-hardcoded-secrets.sh --scan-untracked` ().

The untracked mode scans the GITIGNORED surface `agents/*/temp/` by NAME shape,
never by content. Before g-374-61 it had two defects and no tests at all:

  1. It globbed the LOCAL tree. `agents/<agent>/temp` is an own-cloud
     read-through-cached surface, so one box saw a small part of the fleet's
     dotfile population (the goal record measured 17 of 187, 9%). It now also
     has a STORE lane that enumerates the authoritative store through the
     sibling lister's `list` subcommand and nothing else.
  2. The bare `session` token in the credential-name predicate flagged live
     cadence state (`.current-session-log`, `.notify-session-143-end.md`).

The scanner copies and runs the way production does -- as a script beside its
lister -- inside a throwaway git repo, with a stub lister that serves canned
listings and LOGS EVERY CALL. Expected values are constants written here or are
computed from the fixture lists, never read back from the code under test
(guard-1220), and every absence claim has a positive control in the same test
(guard-4166). One contract test runs the REAL lister so the stub is not the only
producer the scanner has ever been checked against (guard-920).

The names below are literal fixtures. No file content is read by the scanner or
by these tests; the files they create hold one byte.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv[0]

SCRIPTS = Path(__file__).resolve().parents[1]
SCANNER_SRC = SCRIPTS / "check-no-hardcoded-secrets.sh"
REAL_LISTER = SCRIPTS / "backend-cat.sh"

STUB = """#!/usr/bin/env bash
# Stub lister for scan-untracked tests. Serves canned listings, logs every call.
echo "$*" >> "{store}/calls.log"
[ "${{1:-}}" = "list" ] || {{ echo "stub: only list is implemented (got: $*)" >&2; exit 2; }}
key="${{2//\\//__}}"
if [ -f "{store}/$key.txt" ]; then cat "{store}/$key.txt"; exit 0; fi
if [ -f "{store}/$key.err" ]; then cat "{store}/$key.err" >&2; exit 1; fi
echo "backend-cat: empty or absent in stub store: $2" >&2
exit 1
"""

# Names the predicate must flag / must leave alone. Constants, not derived from
# the regex under test.
FLAGGED = [".tok", ".probe-pw", ".session-token", ".aws-session-key", ".api_key"]
NOT_FLAGGED = [
    ".current-session-log", ".notify-session-143-end.md", ".last-selector-path",
    ".cadence-ts", ".fe-ts",
]


class Box:
    """A throwaway repo that holds a copy of the scanner, a stub lister and a store."""

    def __init__(self, root: Path):
        self.repo = root / "r"
        self.store = root / "store"
        self.tmpdir = root / "tmpdir"
        for d in (self.repo / "core" / "scripts", self.store, self.tmpdir):
            d.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, capture_output=True)
        self.scanner = self.repo / "core" / "scripts" / "check-no-hardcoded-secrets.sh"
        shutil.copy2(SCANNER_SRC, self.scanner)
        self.lister = self.repo / "core" / "scripts" / "backend-cat.sh"
        self.lister.write_text(STUB.format(store=self.store))

    # -- fixtures -----------------------------------------------------------
    def local(self, agent: str, *names: str, size: int = 1):
        d = self.repo / "agents" / agent / "temp"
        d.mkdir(parents=True, exist_ok=True)
        for n in names:
            (d / n).write_bytes(b"x" * size)

    def store_listing(self, path: str, names):
        key = path.replace("/", "__")
        (self.store / (key + ".err")).unlink(missing_ok=True)      # a path serves a listing OR an error, never both
        (self.store / (key + ".txt")).write_text("".join(n + "\n" for n in names))

    def store_error(self, path: str, text: str):
        key = path.replace("/", "__")
        (self.store / (key + ".txt")).unlink(missing_ok=True)
        (self.store / (key + ".err")).write_text(text + "\n")

    def calls(self):
        log = self.store / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    # -- run ----------------------------------------------------------------
    def scan(self, *, cwd=None, script=None, backend="own-cloud", env_extra=None, raw=False):
        # raw=True returns BYTES: text=True runs universal-newline translation, which
        # turns a CRLF into LF before an assertion can see it (, B5).
        env = os.environ.copy()
        env.pop("ALLOW_SECRETS_IN_COMMIT", None)
        env["TMPDIR"] = str(self.tmpdir)
        if backend is None:
            env.pop("STORAGE_BACKEND", None)
        else:
            env["STORAGE_BACKEND"] = backend
        env.update(env_extra or {})
        return subprocess.run(
            [BASH, script or str(self.scanner), "--scan-untracked"],
            cwd=str(cwd or self.repo), capture_output=True, text=not raw, check=False, env=env,
        )


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


ROW = re.compile(
    r"^\s+(?P<agent>[\w.-]+): (?P<dots>\d+) dot-name\(s\) of (?P<tot>\d+) depth-1 entr(?:y|ies)"
    r"; (?P<nondot>\d+) non-dot name\(s\), (?P<nondot_readable>\d+) readable on this box for the content lane$",
    re.M,
)
# The content lane reads a scanned file's CONTENT (only to COUNT key-shape lines,
# never to print them). The name-lane vacuity guard below must still flag anything
# that could PRINT a byte of a scanned file's content.
#
# A grep is judged by whether it can PRINT a scanned file's content. Two forms are
# exempt: (a) it is PIPED (`... | grep ...`), so it reads a listing STRING, not a file
# on disk — every name-lane grep is this shape; or (b) it carries a flag that suppresses
# matched-line output — -c (count only), -q / -Iq (quiet). The content lane's
# `grep -c -I -E` and the binary probe's `grep -Iq ''` are both (b) even though they take
# a file path. A grep with neither a pipe before it nor such a flag is a leak and stays
# flagged. The positive controls below pin both ends so the exemption cannot widen into a
# hole; the behavioural no-leak tests (the KEY literal absent from every stream) are the
# runtime guard.
_GREP = r"(^|[^a-z_-])(?<!\| )grep (?!(?:-\S*)*[cIq])(?![^\n]*\|\s*grep)[^\n]*\S"
CONTENT_READERS = re.compile(
    r"(^|[^a-z_-])(cat|head|awk|sed|od|strings)([^a-z_-]|$)|git |\$\(<"
    r"|" + _GREP
)
# Per-file content-lane report rows ().
KEY_SHAPES = re.compile(r"^  KEY-SHAPES (?P<path>agents/\S+?)\|(?P<count>\d+) key-shape line\(s\).*$", re.M)
SKIP_ROW = re.compile(r"^  (?P<verdict>SKIP-OVER-CAP|SKIP-BINARY|SKIP-ERROR) (?P<path>agents/\S+?)\|.*$", re.M)
HIT = re.compile(r"^  (?P<verdict>CRED-SHAPED|EMPTY-CRED-NAME) (?P<path>agents/\S+?)\|(?P<rest>.*)$", re.M)


def _fleet_fixture(box):
    """alpha + bravo have a temp subtree in the store; charlie and a stray file name do not."""
    box.store_listing("agents", ["alpha", "bravo", "charlie", "notes.jsonl"])
    alpha = [".gitkeep", ".cadence-ts", ".tok", ".last-selector-path", "a.md", "b.json"]
    bravo = [".gitkeep", ".probe-pw", "x.json"]
    box.store_listing("agents/alpha/temp", alpha)
    box.store_listing("agents/bravo/temp", bravo)
    return {"alpha": alpha, "bravo": bravo}


# ── outcome 1: the store lane enumerates the fleet, and the count is independent ──

def test_store_lane_counts_match_an_independent_listing(box):
    fleet = _fleet_fixture(box)
    box.local("alpha", ".gitkeep")
    r = box.scan()
    rows = {m["agent"]: (int(m["dots"]), int(m["tot"])) for m in ROW.finditer(r.stdout)}
    # Expected values come from the fixture lists, not from the scanner.
    expected = {a: (sum(n.startswith(".") for n in names), len(names)) for a, names in fleet.items()}
    assert expected == {"alpha": (4, 6), "bravo": (2, 3)}   # the fixture itself is what we think it is
    assert rows == expected, r.stdout
    assert "across 2 agent temp dir(s)" in r.stdout
    assert "6 dot-name(s)" in r.stdout            # 4 + 2, the fleet figure


def test_store_lane_finds_known_credential_names_not_an_empty_set(box):
    _fleet_fixture(box)
    box.local("alpha", ".gitkeep")
    r = box.scan()
    flagged = {m["path"] for m in HIT.finditer(r.stdout)}
    assert flagged == {"agents/alpha/temp/.tok", "agents/bravo/temp/.probe-pw"}, r.stdout
    assert r.returncode == 1


def test_a_crlf_listing_still_reads_every_agent(box):
    """The real lister prints with CRLF on Windows (). Written as bytes,
    so the CR reaches the scanner on every platform: a kept CR turned each
    agents/<name>/temp lookup into an absence, and the run still read CLEAN."""
    (box.store / "agents.txt").write_bytes(b"alpha\r\nbravo\r\n")
    (box.store / "agents__alpha__temp.txt").write_bytes(b".gitkeep\r\n.tok\r\n")
    (box.store / "agents__bravo__temp.txt").write_bytes(b".probe-pw\r\nx.json\r\n")
    box.local("alpha", ".gitkeep")
    r = box.scan()
    flagged = {m["path"] for m in HIT.finditer(r.stdout)}
    assert flagged == {"agents/alpha/temp/.tok", "agents/bravo/temp/.probe-pw"}, r.stdout
    assert "across 2 agent temp dir(s)" in r.stdout


def test_agents_without_a_temp_subtree_are_named_not_counted(box):
    _fleet_fixture(box)
    box.local("alpha", ".gitkeep")
    out = box.scan().stdout
    line = [ln for ln in out.splitlines() if "NO ENTRIES UNDER temp IN THE STORE" in ln]
    assert len(line) == 1, out
    assert line[0].rstrip().endswith("charlie, notes.jsonl")
    assert not ROW.search("\n".join(ln for ln in out.splitlines() if "charlie" in ln and "dot-name" in ln))


def test_clean_run_cites_the_fleet_count_beside_the_box_count(box):
    box.store_listing("agents", ["alpha"])
    box.store_listing("agents/alpha/temp", [".gitkeep", ".cadence-ts", ".last-selector-path", ".fe-ts", "n.md"])
    box.local("alpha", ".gitkeep")
    r = box.scan()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "CLEAN" in r.stdout
    # check 2: both numbers and the ratio are on one line (4 store dot-names, 1 local = 25%).
    assert "Fleet vs box: the store lane saw 4 dot-name(s); this box's local lane scanned 1 (25% of that figure)" in r.stdout


# ── outcome 2: each surface states the fields it can supply ──

@pytest.mark.parametrize("shape", ["hits", "clean", "inconclusive"])
def test_report_states_fields_per_surface_in_every_outcome(box, shape):
    box.local("alpha", ".gitkeep")
    if shape == "hits":
        box.store_listing("agents", ["alpha"])
        box.store_listing("agents/alpha/temp", [".tok"])
    elif shape == "clean":
        box.store_listing("agents", ["alpha"])
        box.store_listing("agents/alpha/temp", [".cadence-ts"])
    else:
        box.lister.unlink()          # store lane unavailable
    r = box.scan()
    assert {"hits": 1, "clean": 0, "inconclusive": 2}[shape] == r.returncode, r.stdout + r.stderr
    assert "local lane : path, size, mode, mtime" in r.stdout
    assert "store lane : path ONLY" in r.stdout
    assert "no size, no mode, no mtime" in r.stdout


def test_local_hit_row_keeps_all_four_fields_and_store_hit_row_claims_only_the_path(box):
    box.local("alpha", ".gitkeep", ".tok", size=7)
    box.store_listing("agents", ["alpha"])
    box.store_listing("agents/alpha/temp", [".gitkeep", ".probe-pw"])
    out = box.scan().stdout
    hits = {m["path"]: m["rest"] for m in HIT.finditer(out)}
    assert re.fullmatch(r"7B\|mode \d{3,4}\|mtime \d{4}-\d{2}-\d{2}", hits["agents/alpha/temp/.tok"]), hits
    assert hits["agents/alpha/temp/.probe-pw"] == "path only (store lane)"


def test_store_lane_never_produces_the_size_based_empty_verdict(box):
    """A store name has no size. A default of 0 would trip EMPTY-CRED-NAME on every
    store hit, so the lane keeps its own loop: positive control = the LOCAL lane,
    given a real zero-byte file of the same name, does produce it."""
    box.local("alpha", ".gitkeep", ".tok2", size=0)
    box.store_listing("agents", ["alpha"])
    box.store_listing("agents/alpha/temp", [".gitkeep", ".tok2", ".probe-pw"])
    out = box.scan().stdout
    verdicts = [(m["verdict"], m["rest"].startswith("path only")) for m in HIT.finditer(out)]
    assert ("EMPTY-CRED-NAME", False) in verdicts, out              # local lane, size 0: the control fires
    store_verdicts = [v for v, path_only in verdicts if path_only]
    assert store_verdicts == ["CRED-SHAPED", "CRED-SHAPED"], out    # .tok2 and .probe-pw, never EMPTY


# ── outcome 3: the scan never opens a scanned file ──

def test_store_lane_uses_list_only_on_the_agents_root_and_each_temp_dir(box):
    _fleet_fixture(box)
    box.local("alpha", ".gitkeep")
    box.scan()
    calls = box.calls()
    assert calls, "the stub was never called -- the store lane did not run"
    assert {c.split()[0] for c in calls} == {"list"}, calls
    assert sorted(calls) == sorted(
        ["list agents"] + [f"list agents/{a}/temp" for a in ("alpha", "bravo", "charlie", "notes.jsonl")]
    )


def _untracked_block():
    text = SCANNER_SRC.read_text().splitlines()
    start = next(i for i, ln in enumerate(text) if ln.startswith('if [[ "$MODE" == "untracked" ]]'))
    end = next(i for i, ln in enumerate(text) if i > start and ln.startswith("# ─── Override path"))
    return text[start:end], text[:start] + text[end:]


def test_untracked_block_has_no_command_that_could_read_a_scanned_file():
    block, rest = _untracked_block()
    code = [ln for ln in block if not ln.strip().startswith("#")]
    assert code, "extracted an empty block -- the extraction is broken, not the scanner clean"
    # Every grep in the block is a form that cannot print a matched line: the content
    # lane's `grep -c -I -E` (count only), the binary probe's `grep -Iq ''` (quiet),
    # the name lanes' `grep -qiE` (quiet), and the store-lane `grep -c .` / `grep -v`
    # (count / listing-filter, never a scanned file). A leak-shaped grep is caught.
    offenders = [ln for ln in code if CONTENT_READERS.search(ln)]
    assert offenders == [], offenders
    # Positive control 1: the same pattern DOES fire on the rest of the script, whose staged and
    # head modes read content by design. A pattern that matched nothing anywhere proves nothing.
    assert any(CONTENT_READERS.search(ln) for ln in rest if not ln.strip().startswith("#"))
    # Positive control 2: the exemption is narrow — grep forms that PRINT matches are caught.
    assert CONTENT_READERS.search("x=$(grep -E 'pat' f)")
    assert CONTENT_READERS.search("x=$(grep -n 'pat' f)")
    assert not CONTENT_READERS.search("x=$(grep -c -I -E 'pat' f)")
    assert not CONTENT_READERS.search("x=$(grep -Iq '' f)")


def test_every_lister_call_in_the_block_is_a_list_call():
    block, _ = _untracked_block()
    # The existence test `[[ ! -f "$store_lister" ]]` mentions the lister but invokes nothing.
    sites = [
        ln for ln in block
        if '"$store_lister"' in ln and '-f "$store_lister"' not in ln and not ln.strip().startswith("#")
    ]
    assert len(sites) >= 1, sites           # the single _store_list helper is the one door
    assert all('"$store_lister" list ' in ln for ln in sites), sites


# ── : the content lane for NON-dot names ──
#
# Both name lanes judge a depth-1 entry by its NAME, and `agents/*/temp/` is dominated
# by NON-dot names (measured 0.72% dot-names of 25,184 store entries). A credential in
# a non-dot file was structurally invisible. The content lane reads content ONLY to
# COUNT key-shape lines and prints NO matched text. These tests pin: the count, the
# no-leak guarantee, the judged-vs-present coverage line, and that an un-judgeable file
# is NAMED skipped and never folded into a clean count.

# A realistic classic-PAT shape, built in the test (never a real credential). The
# literal must not appear in any scanner output — the no-leak assertion checks exactly
# this string.
KEY = "ghp_" + "A1b2C3d4" * 5          # ghp_ + 40 chars -> matches ghp_[A-Za-z0-9]{20,}


def _content_local(box, agent="alpha", *files):
    """Write (name, bytes) pairs into agents/<agent>/temp and return the names."""
    d = box.repo / "agents" / agent / "temp"
    d.mkdir(parents=True, exist_ok=True)
    for name, data in files:
        (d / name).write_bytes(data)
    return [n for n, _ in files]


def test_a_non_dot_file_with_one_key_shape_line_is_counted_and_the_text_never_leaks(box):
    """Outcome 1, positive: a non-dot file holding ONE key-shape line is reported with
    count 1, and the matched token appears NOWHERE in stdout or stderr."""
    _fleet_fixture(box)
    box.local("alpha", ".gitkeep")
    _content_local(box, "alpha", ("notes.txt", b"config line\nTOKEN=%s\nmore\n" % KEY.encode()))
    r = box.scan()
    # rc 1: the name lane already hit .tok/.probe-pw, and the content lane adds a file.
    assert r.returncode == 1, (r.stdout, r.stderr)
    ks = {m["path"]: int(m["count"]) for m in KEY_SHAPES.finditer(r.stdout)}
    assert ks == {"agents/alpha/temp/notes.txt": 1}, r.stdout
    assert "KEY-SHAPES agents/alpha/temp/notes.txt|1 key-shape line(s)" in r.stdout
    # No-leak: the matched token is absent from both streams.
    assert KEY not in r.stdout and KEY not in r.stderr, "the matched token leaked into output"
    assert "COUNT ONLY" in r.stdout


def test_a_non_dot_file_without_key_shapes_is_not_reported(box):
    """Outcome 1, control: the same file WITHOUT a key-shape line produces no KEY-SHAPES
    row — the count is not invented for a clean file."""
    _fleet_fixture(box)
    box.local("alpha", ".gitkeep")
    _content_local(box, "alpha", ("clean.txt", b"just a normal line\nnothing secret\n"))
    r = box.scan()
    assert KEY_SHAPES.findall(r.stdout) == [], r.stdout
    assert "KEY-SHAPES" not in r.stdout


def test_an_over_cap_file_is_named_skipped_and_never_counted_clean(box):
    """Outcome 3: a file above the per-file size cap is named SKIP-OVER-CAP with its
    size, and is NOT folded into the judged/clean count."""
    _fleet_fixture(box)
    box.local("alpha", ".gitkeep")
    _content_local(box, "alpha", ("big.txt", b"x" * 500))
    r = box.scan(env_extra={"SECRET_SCAN_UNTRACKED_MAX_BYTES": "64"})
    skips = {m["verdict"]: m["path"] for m in SKIP_ROW.finditer(r.stdout)}
    assert skips == {"SKIP-OVER-CAP": "agents/alpha/temp/big.txt"}, r.stdout
    assert "SKIP-OVER-CAP agents/alpha/temp/big.txt|500B|over the 64B cap" in r.stdout
    assert "NOT judged, not clean" in r.stdout
    # It is not counted as judged: the coverage line shows it among the skipped, not judged.
    assert "over-cap 1" in r.stdout


def test_a_binary_file_is_named_skipped_and_never_counted_clean(box):
    """Outcome 3: a binary file (NUL bytes) is named SKIP-BINARY, not judged, not clean."""
    _fleet_fixture(box)
    box.local("alpha", ".gitkeep")
    _content_local(box, "alpha", ("blob.bin", b"\x00\x01\x02binary\x00" + KEY.encode() + b"\n"))
    r = box.scan()
    skips = {m["verdict"]: m["path"] for m in SKIP_ROW.finditer(r.stdout)}
    assert skips == {"SKIP-BINARY": "agents/alpha/temp/blob.bin"}, r.stdout
    assert "SKIP-BINARY agents/alpha/temp/blob.bin" in r.stdout
    assert "NOT judged, not clean" in r.stdout
    assert "binary 1" in r.stdout
    # Even a binary file carrying a key line must not leak it.
    assert KEY not in r.stdout and KEY not in r.stderr


def test_coverage_line_states_judged_versus_present_for_the_content_lane(box):
    """Outcome 2: the report carries a per-lane judged-vs-present line for the content
    lane, readable as a coverage share."""
    _fleet_fixture(box)
    box.local("alpha", ".gitkeep")
    _content_local(
        box, "alpha",
        ("a.txt", b"one line\n"),
        ("b.txt", b"two lines\n"),
    )
    r = box.scan()
    cov = [ln for ln in r.stdout.splitlines() if ln.startswith("  Content lane")]
    assert len(cov) == 1, r.stdout
    assert "judged 2 of 2 depth-1 file(s)" in cov[0], cov[0]
    assert "key-shape files 0" in cov[0]
    assert "skipped 0" in cov[0]


def test_a_content_hit_outranks_an_inconclusive_store_lane(box):
    """A content-lane hit is a real finding: it drives rc 1 even when the store lane
    is unavailable (the hits branch outranks INCONCLUSIVE, as for a name hit)."""
    _fleet_fixture(box)
    box.local("alpha", ".gitkeep")
    _content_local(box, "alpha", ("notes.txt", b"TOKEN=%s\n" % KEY.encode()))
    box.lister.unlink()          # store lane unavailable -> would be INCONCLUSIVE alone
    r = box.scan()
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert {m["path"] for m in KEY_SHAPES.finditer(r.stdout)} == {"agents/alpha/temp/notes.txt"}
    assert "content lane" in r.stdout


def test_content_lane_judged_nothing_while_non_dot_present_is_inconclusive(box):
    """Outcome 1, the vacuity arm: if the content lane could not judge ANY non-dot file
    while some were present, the run is INCONCLUSIVE, never CLEAN — a blind instrument
    is not an all-clear. The fixture carries NO credential-shaped NAME (only benign dot
    names), so the only way to a non-zero content population is the over-cap skip."""
    box.store_listing("agents", ["alpha"])
    box.store_listing("agents/alpha/temp", [".gitkeep", ".cadence-ts"])   # benign dot names only
    box.local("alpha", ".gitkeep")
    _content_local(box, "alpha", ("only.txt", b"line\n"))
    # Over-cap with a 0-byte limit: the one non-dot file is present but NOT judged.
    r = box.scan(env_extra={"SECRET_SCAN_UNTRACKED_MAX_BYTES": "0"})
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert "INCONCLUSIVE" in r.stderr and "NOT a clean result" in r.stderr
    assert "content lane judged 0 of 1 non-dot depth-1 file(s)" in r.stderr
    assert "CLEAN" not in r.stdout + r.stderr


def test_store_lane_reports_non_dot_coverage_per_agent(box):
    """The store lane enumerates non-dot names too and reports how many are readable on
    this box for the content lane — coverage, not a content count it cannot supply."""
    _fleet_fixture(box)          # alpha temp: a.md, b.json non-dot; bravo: x.json
    box.local("alpha", ".gitkeep", "a.md")   # a.md readable on this box
    r = box.scan()
    rows = {m["agent"]: m for m in ROW.finditer(r.stdout)}
    assert int(rows["alpha"]["nondot"]) == 2, r.stdout     # a.md + b.json in the store listing
    assert int(rows["alpha"]["nondot_readable"]) == 1, r.stdout  # only a.md exists locally
    assert int(rows["bravo"]["nondot"]) == 1, r.stdout
    assert int(rows["bravo"]["nondot_readable"]) == 0, r.stdout
    assert "Store-lane non-dot coverage:" in r.stdout


# ── outcome 4: the bare `session` token, both directions, on both lanes ──

@pytest.mark.parametrize("lane", ["local", "store"])
def test_session_token_no_longer_flags_cadence_state_but_compound_names_still_match(box, lane):
    names = FLAGGED + NOT_FLAGGED
    if lane == "local":
        box.local("alpha", ".gitkeep", *names)
        box.store_listing("agents", ["alpha"])
        box.store_listing("agents/alpha/temp", [".gitkeep", ".cadence-ts"])   # keep the store lane benign
    else:
        box.local("alpha", ".gitkeep")
        box.store_listing("agents", ["alpha"])
        box.store_listing("agents/alpha/temp", [".gitkeep", *names])
    out = box.scan().stdout
    flagged = {Path(m["path"]).name for m in HIT.finditer(out)}
    assert flagged == set(FLAGGED), (lane, out)
    assert not flagged & set(NOT_FLAGGED)


# ── fail-visible: a scan that could not see the population never reads as clean ──

def test_unavailable_store_lane_is_inconclusive_and_says_the_run_covers_one_box(box):
    box.local("alpha", ".gitkeep", ".cadence-ts")
    box.lister.unlink()
    r = box.scan()
    assert r.returncode == 2
    assert "INCONCLUSIVE" in r.stderr and "NOT a clean result" in r.stderr
    assert "Store lane — UNAVAILABLE" in r.stdout and "covers THIS BOX only" in r.stdout
    assert "CLEAN" not in r.stdout + r.stderr


def test_a_local_hit_outranks_an_unavailable_store_lane(box):
    box.local("alpha", ".gitkeep", ".tok")
    box.lister.unlink()
    r = box.scan()
    assert r.returncode == 1
    assert "Store lane — UNAVAILABLE" in r.stdout


def test_a_listing_error_is_named_unreadable_and_never_folded_into_absence(box):
    _fleet_fixture(box)
    box.store_listing("agents/alpha/temp", [".cadence-ts"])              # benign, so only the error decides
    box.store_error("agents/bravo/temp", "botocore.exceptions.ClientError: AccessDenied")
    box.local("alpha", ".gitkeep")
    r = box.scan()
    assert r.returncode == 2, r.stdout + r.stderr
    unreadable = [ln for ln in r.stdout.splitlines() if "UNREADABLE" in ln]
    assert len(unreadable) == 1 and "bravo" in unreadable[0] and "AccessDenied" in unreadable[0]
    absent = [ln for ln in r.stdout.splitlines() if "NO ENTRIES UNDER temp" in ln][0]
    assert "bravo" not in absent and "charlie" in absent        # positive control: real absences still land here


def test_a_store_that_lists_no_dot_name_anywhere_is_not_clean(box):
    box.store_listing("agents", ["alpha"])
    box.store_listing("agents/alpha/temp", ["a.md", "b.json"])
    box.local("alpha", ".gitkeep")
    r = box.scan()
    assert r.returncode == 2, r.stdout + r.stderr
    assert "found no dot-name in any of them" in r.stderr


def test_nothing_enumerated_in_either_lane_is_a_broken_scan(box):
    (box.repo / "agents" / "alpha" / "temp").mkdir(parents=True)         # a local temp dir with no dotfile
    box.store_listing("agents", ["alpha"])                               # and an agent with nothing under temp
    r = box.scan()
    assert r.returncode == 2
    assert "FOUND NO DOTFILES AT ALL" in r.stderr


@pytest.mark.parametrize(
    "backend, expect",
    [
        ("own-cloud", "(backend: own-cloud)"),
        (None, "backend: not identified (STORAGE_BACKEND is unset in this shell"),
        ("local", "the store IS this box's filesystem"),
    ],
)
def test_the_report_names_the_backend_without_assuming_one(box, backend, expect):
    box.store_listing("agents", ["alpha"])
    box.store_listing("agents/alpha/temp", [".gitkeep", ".cadence-ts"])
    box.local("alpha", ".gitkeep")
    r = box.scan(backend=backend)
    assert r.returncode == 0, r.stdout + r.stderr
    assert expect in r.stdout


# ──  B4: a store lane that reads ABSENT where this box holds entries is blind ──
#
# CLEAN used to need only `store_scanned > 0`. An agent whose store temp read "empty or
# absent" was NAMED but never weighed, so N-1 blind agents still read CLEAN "across 1
# agent temp dir(s)" -- a fleet sentence that names no agent (guard-4093: a zero with ANY
# blind lane is unreachable, not empty). The cross-check is this box's own view of the
# same agent: absent in the store while populated here means one of the two is wrong.

def _b4_fixture(box, local_shape):
    """The goal's falsifier: store agents alpha + bravo; alpha's temp reads absent (the
    stub's default for an unlisted path: rc 1 plus the absence marker); bravo's is a
    valid benign listing. `local_shape` is what THIS box holds under agents/alpha/temp."""
    box.store_listing("agents", ["alpha", "bravo"])
    box.store_listing("agents/bravo/temp", [".gitkeep", ".cadence-ts"])
    if local_shape == "populated":
        box.local("alpha", ".gitkeep", ".cadence-ts", "notes.md")
    elif local_shape == "gitkeep-only":
        box.local("alpha", ".gitkeep")
    # "absent": no local agents/alpha/temp at all


@pytest.mark.parametrize(
    "local_shape, rc, clean",
    [
        ("populated", 2, False),       # the falsifier: the store says nothing, this box holds entries
        ("gitkeep-only", 0, True),     # control: the normal shape of an agent with no residue
        ("absent", 0, True),           # control: no local temp dir at all (a peer's agent dir)
    ],
)
def test_store_absent_while_local_temp_is_populated_is_inconclusive_not_clean(box, local_shape, rc, clean):
    _b4_fixture(box, local_shape)
    r = box.scan()
    assert r.returncode == rc, (local_shape, r.stdout, r.stderr)
    assert ("CLEAN" in r.stdout) is clean, (local_shape, r.stdout, r.stderr)
    if not clean:
        assert "INCONCLUSIVE" in r.stderr and "NOT a clean result" in r.stderr
        reason = r.stderr.splitlines()[0]
        assert "alpha" in reason and "bravo" not in reason, reason        # names the blind agent, and only it
        blind = [ln for ln in r.stdout.splitlines() if "STORE READ NOTHING BUT THIS BOX HOLDS ENTRIES" in ln]
        assert len(blind) == 1 and blind[0].rstrip().endswith("alpha"), r.stdout


def test_n_minus_one_blind_agents_no_longer_read_as_a_one_agent_clean(box):
    box.store_listing("agents", ["alpha", "bravo", "echo"])
    box.store_listing("agents/echo/temp", [".gitkeep", ".cadence-ts"])
    box.local("alpha", ".gitkeep", "a.md")
    box.local("bravo", ".gitkeep", "b.md")
    r = box.scan()
    assert r.returncode == 2, (r.stdout, r.stderr)
    reason = r.stderr.splitlines()[0]
    assert "alpha, bravo" in reason and "echo" not in reason, reason
    assert "CLEAN" not in r.stdout + r.stderr


def test_a_hit_outranks_the_blind_lane_and_the_report_still_names_it(box):
    box.store_listing("agents", ["alpha", "bravo", "echo"])
    box.store_listing("agents/echo/temp", [".gitkeep", ".tok"])           # a real hit on the one agent the store did read
    box.local("alpha", ".gitkeep", "a.md")
    box.local("bravo", "b.md")
    r = box.scan()
    assert r.returncode == 1, (r.stdout, r.stderr)                         # hits outrank INCONCLUSIVE, as for an unreadable lane
    blind = [ln for ln in r.stdout.splitlines() if "STORE READ NOTHING BUT THIS BOX HOLDS ENTRIES" in ln]
    assert len(blind) == 1 and blind[0].rstrip().endswith("alpha, bravo"), r.stdout
    assert {m["path"] for m in HIT.finditer(r.stdout)} == {"agents/echo/temp/.tok"}


def test_the_clean_line_names_the_agents_whose_temp_dirs_were_read(box):
    box.store_listing("agents", ["alpha", "bravo", "charlie"])
    box.store_listing("agents/alpha/temp", [".gitkeep", ".cadence-ts"])
    box.store_listing("agents/bravo/temp", [".gitkeep"])
    box.local("alpha", ".gitkeep")                  # charlie: absent in the store AND here, a normal absence
    r = box.scan()
    assert r.returncode == 0, (r.stdout, r.stderr)
    clean = r.stdout.splitlines()[0]
    expected = ("CLEAN: 3 dot-name(s) in the authoritative store across 2 agent temp dir(s) "
                "(alpha, bravo) and 1 on THIS BOX's mirror")
    assert expected in clean, clean
    assert "charlie" not in clean                   # control: an agent the store reads as absent is not claimed as read


# ──  B5: a Windows stderr must not leave its CR in the INCONCLUSIVE text ──

@pytest.mark.parametrize("site", ["agents", "agents/bravo/temp"])
def test_a_windows_stderr_leaves_no_carriage_return_in_the_inconclusive_text(box, site):
    """The CR strip covered stdout only; the two stderr reads kept the CR of a CRLF
    stderr inside the text. Bytes in, bytes out: text=True would normalise the very
    character under test, which is how the first contract test missed it."""
    err = b"botocore.exceptions.ClientError: AccessDenied\r\n"
    if site == "agents":
        (box.store / "agents.err").write_bytes(err)
    else:
        box.store_listing("agents", ["alpha", "bravo"])
        box.store_listing("agents/alpha/temp", [".cadence-ts"])
        (box.store / "agents__bravo__temp.err").write_bytes(err)
    box.local("alpha", ".gitkeep")
    assert b"\r" in err                             # control: the fixture really carries a CR
    r = box.scan(raw=True)
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert b"AccessDenied" in r.stdout + r.stderr   # the error text itself still arrives
    assert b"\r" not in r.stdout + r.stderr, (r.stdout, r.stderr)


# ── mechanics ──

def test_a_relative_invocation_from_another_directory_still_finds_the_lister(box):
    """SCRIPT_DIR is resolved BEFORE the scanner cds to the repo root; resolved after, a
    relative ${BASH_SOURCE[0]} would point nowhere and the store lane would be UNAVAILABLE."""
    box.store_listing("agents", ["alpha"])
    box.store_listing("agents/alpha/temp", [".gitkeep", ".cadence-ts"])
    box.local("alpha", ".gitkeep")
    r = box.scan(cwd=box.repo / "core" / "scripts", script="check-no-hardcoded-secrets.sh")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Store lane — authoritative store" in r.stdout and "UNAVAILABLE" not in r.stdout


@pytest.mark.parametrize("shape", ["hits", "clean", "inconclusive"])
def test_scanner_leaves_no_temp_residue_on_any_exit_path(box, shape):
    box.local("alpha", ".gitkeep")
    box.store_listing("agents", ["alpha"])
    box.store_listing("agents/alpha/temp", {"hits": [".tok"], "clean": [".cadence-ts"], "inconclusive": ["a.md"]}[shape])
    r = box.scan()
    assert r.returncode == {"hits": 1, "clean": 0, "inconclusive": 2}[shape]
    assert list(box.tmpdir.iterdir()) == []


# ── contract: the stub is only trustworthy if the REAL lister behaves the way it assumes ──

def test_real_lister_prints_one_name_per_line_and_the_absence_marker_the_scanner_reads(tmp_path):
    present = tmp_path / "present"
    present.mkdir()
    for n in (".b", ".a", "c.md"):
        (present / n).write_bytes(b"x")
    env = {**os.environ, "STORAGE_BACKEND": "local"}      # guard-955: never the box's own-cloud
    ok = subprocess.run([BASH, str(REAL_LISTER), "list", str(present)], capture_output=True, text=True, env=env)
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.splitlines() == sorted(os.listdir(present))     # expected from the filesystem, not the lister

    gone = subprocess.run([BASH, str(REAL_LISTER), "list", str(tmp_path / "absent")],
                          capture_output=True, text=True, env=env)
    assert gone.returncode == 1
    marker = "backend-cat: empty or absent"
    assert marker in gone.stderr
    # Both ends of the contract name the same string: the lister emits it, the scanner reads it.
    assert marker in REAL_LISTER.read_text() and marker in SCANNER_SRC.read_text()


# A Windows interpreter writes "\r\n" for every print(). This emulates that on any OS: a
# sitecustomize, active only for the lister's own `python3 -` (stdin program) so the
# bash preamble's `python3 -c` probes are untouched, rewraps stdout and stderr with
# newline="\r\n" before the lister's code runs (, B5 producer half).
_CRLF_SITECUSTOMIZE = (
    "import io, sys\n"
    "if sys.argv[:1] == ['-']:\n"
    "    for _n in ('stdout', 'stderr'):\n"
    "        setattr(sys, _n, io.TextIOWrapper(getattr(sys, _n).detach(), encoding='utf-8',\n"
    "                                          newline='\\r\\n', write_through=True))\n"
)


def _crlf_env(tmp_path):
    shim = tmp_path / "crlf-shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(_CRLF_SITECUSTOMIZE)
    return {**os.environ, "STORAGE_BACKEND": "local",             # guard-955: never the box's own-cloud
            "PYTHONPATH": str(shim) + os.pathsep + os.environ.get("PYTHONPATH", "")}


def test_real_lister_emits_lf_where_the_platform_text_mode_would_emit_crlf(tmp_path):
    """Outcome 3. The consumer-side strip covers stdout only and a bare shell consumer
    keeps the CR, so the producer is pinned: bytes are read WITHOUT text=True, because the
    universal-newline translation of text=True is exactly what hid this the first time."""
    env = _crlf_env(tmp_path)
    present = tmp_path / "present"
    present.mkdir()
    for n in (".b", ".a", "c.md"):
        (present / n).write_bytes(b"x")

    # Positive control: the emulation really produces a CR on this interpreter, so a clean
    # result below is the lister overriding it and not the emulation being inert.
    # python3 through bash, as the lister runs it: Windows gives CreateProcess no python3 to find
    ctrl = subprocess.run([BASH, "-c", "python3 -"], input=b"print('x')\n", capture_output=True, env=env)
    assert ctrl.returncode == 0 and ctrl.stdout == b"x\r\n", (ctrl.stdout, ctrl.stderr)
    plain = subprocess.run([BASH, "-c", "python3 -c \"print('x')\""], capture_output=True, env=env)
    assert plain.stdout == b"x" + os.linesep.encode()  # control: the shim stays out of every other interpreter

    ok = subprocess.run([BASH, str(REAL_LISTER), "list", str(present)], capture_output=True, env=env)
    assert ok.returncode == 0, ok.stderr
    assert b"\r" not in ok.stdout, ok.stdout
    assert ok.stdout == b"".join(n.encode() + b"\n" for n in sorted(os.listdir(present)))

    gone = subprocess.run([BASH, str(REAL_LISTER), "list", str(tmp_path / "absent")],
                          capture_output=True, env=env)
    assert gone.returncode == 1
    assert b"backend-cat: empty or absent" in gone.stderr             # the marker the scanner reads
    assert b"\r" not in gone.stderr, gone.stderr
    assert b"\r" not in gone.stdout
