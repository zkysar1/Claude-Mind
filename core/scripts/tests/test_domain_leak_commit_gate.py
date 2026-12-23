"""Tests for core/scripts/domain-leak-commit-gate.py + core/githooks/commit-msg Gate M3 ().

The gate's whole value is SCOPE: it must refuse a domain term on a line the
commit ADDS while never refusing one that was already there. The tree carries a
large pre-existing backlog (238 files for one term alone), so a gate that keys
on file contents instead of the staged diff would fail every subsequent commit
for every agent on the shared tree — the exact failure guard-1426 names. So the
load-bearing pins are the polarity pair: `test_added_term_is_refused_naming_file_line_term`
and `test_pre_existing_line_never_blocks`. Either one alone proves nothing;
together they pin that the gate reads the DIFF.

The second load-bearing pin is `test_bare_prose_mention_of_the_marker_does_not_exempt`.
The scanner's own marker-honor filter is an unanchored substring test
(guard-6989 / g-115-10246), so a file that merely MENTIONS the exemption token
exempts itself from the whole wall. Inherited into a BLOCKING gate that is not a
quirk, it IS the bypass — one line of prose would clear any commit. This gate
anchors the predicate to the token OPENING A COMMENT, and that test is what
keeps it anchored.

Two shapes, matching test_hot_path_size_gate.py:
  - PURE: parse_override(), in_scope(), the marker regex, and a drift detector
    that parses domain-leak-check.sh rather than trusting this module's copy of
    its scope constants.
  - PRODUCTION-SHAPE: a tmp git repo whose `core/scripts` is a SYMLINK to the
    real one (so the gate imports `_paths`/`_fileops` exactly as in production)
    and whose `core/githooks/commit-msg` is a byte copy of the real hook, wired
    via `core.hooksPath`. Commits are made with real `git commit`, so what is
    pinned is the hook contract itself. MIND_WORLD/MIND_META point at tmp dirs
    and STORAGE_BACKEND=local (guard-955), so the override audit record lands in
    tmp and never touches the real store.

The blocklist used by the repo tests is SYNTHETIC ("Widgetron", "Acme Gateway").
Pinning against the real blocklist would couple these tests to a file that other
goals are actively growing, and would make a failure here ambiguous between "the
gate broke" and "someone edited the blocklist".
"""
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent
_ROOT = _SCRIPTS.parent.parent
SCRIPT = _SCRIPTS / "domain-leak-commit-gate.py"
SCANNER = _SCRIPTS / "domain-leak-check.sh"
HOOK = _ROOT / "core" / "githooks" / "commit-msg"
sys.path.insert(0, str(_SCRIPTS))

BLOCKLIST = "# synthetic test blocklist\nWidgetron\nAcme Gateway\n"
TERM = "Widgetron"
# The box-hostname class (). Built from parts so no literal machine name sits in this
# file; HOST_SERIES is the pattern the gate reports it under.
HOST = "cc" + "-07"
HOST2 = "zc" + "-12"
HOST_SERIES = "cc-[0-9][0-9]"
GATE_WARN = "[domain-leak-commit-gate] WARN"   # other gates in the hook chain print their own WARN lines


def _load():
    spec = importlib.util.spec_from_file_location("dlcg", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def gate():
    return _load()


# ─── PURE ────────────────────────────────────────────────────────────────────

def test_parse_override_accepts_rejects_and_ignores_comments(gate):
    j, note = gate.parse_override("subject\n\ndomain-leak-override: the term is a literal fixture value")
    assert j == "the term is a literal fixture value" and note == ""
    # too short -> not an override, and the note explains why rather than
    # silently reading as "no trailer supplied"
    j, note = gate.parse_override("subject\n\ndomain-leak-override: nope")
    assert j is None and "too short" in note
    # git has not stripped comments yet when the hook runs
    j, _ = gate.parse_override("subject\n# domain-leak-override: a commented-out justification")
    assert j is None
    # no trailer at all is the quiet case: no justification AND no note
    assert gate.parse_override("just a subject line") == (None, "")


def test_marker_predicate_is_anchored_to_a_comment(gate):
    """guard-6989: documenting the opt-out must not TAKE the opt-out.

    The scanner's unanchored predicate would return True for every string
    below. This gate must accept only the ones where the token OPENS a comment.
    """
    rx = gate.MARKER_ANCHORED_RX
    for ok in ("# domain-leak-exempt: functional regex",
               "   # domain-leak-exempt: indented",
               "<!-- domain-leak-exempt: markdown -->",
               "// domain-leak-exempt: c-style",
               "-- domain-leak-exempt: sql/lua style"):
        assert rx.match(ok), ok
    for bad in ('        "         # domain-leak-exempt: <why>",',
                "the domain-leak-exempt: marker is explained below",
                "See domain-leak-exempt: for details",
                'print("domain-leak-exempt:")'):
        assert not rx.match(bad), bad


def test_in_scope_covers_the_framework_and_nothing_else(gate):
    assert gate.in_scope("core/scripts/foo.py")
    assert gate.in_scope(".claude/rules/bar.md")
    assert gate.in_scope("mind_api/src/x.py")
    assert not gate.in_scope("world/conventions/x.md")      # domain home, not framework
    assert not gate.in_scope("agents/alpha/journal.jsonl")  # per-agent state
    assert not gate.in_scope("core/scripts/foo.json")       # extension not scanned
    assert not gate.in_scope("README.md")                   # outside every scan dir


def test_scope_matches_scanner(gate):
    """DRIFT DETECTOR. This module mirrors domain-leak-check.sh's scan scope, so
    the two could silently disagree — a file the scanner audits but the gate does
    not is a hole, and the reverse is a surprise refusal. Parse the bash rather
    than trusting the copy."""
    text = SCANNER.read_text(encoding="utf-8", errors="replace")
    block = re.search(r"SCAN_DIRS=\((.*?)\n\)", text, re.S)
    assert block, "could not locate SCAN_DIRS=( ... ) in domain-leak-check.sh"
    dirs = set(re.findall(r"\$PROJECT_ROOT/([^\"\s)]+)", block.group(1)))
    for line in text.splitlines():
        if "SCAN_DIRS+=(" in line:
            dirs |= set(re.findall(r"\$PROJECT_ROOT/([^\"\s)]+)", line))
    exts = set(re.findall(r'--include="\*(\.[a-z]+)"', text))
    # anti-vacuity: a broken regex returning empty sets would make the equality
    # below pass against an empty mirror (guard-5501 — prove it can fire).
    assert len(dirs) >= 3 and len(exts) >= 3, f"parser returned too little: {dirs} {exts}"
    assert set(gate.SCAN_DIRS) == dirs, f"scope drift: gate={set(gate.SCAN_DIRS)} scanner={dirs}"
    assert set(gate.EXTS) == exts, f"extension drift: gate={set(gate.EXTS)} scanner={exts}"


def test_hostname_patterns_match_scanner(gate):
    """DRIFT DETECTOR for the box-hostname class (). The gate mirrors
    HOSTNAME_PATTERNS from domain-leak-check.sh, so the two could silently
    disagree: a series the scanner counts but the gate lets in is a hole, and the
    reverse is a surprise refusal. Parse the bash rather than trusting the copy."""
    text = SCANNER.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^HOSTNAME_PATTERNS=\((.*?)\)[ \t]*$", text, re.M)
    assert m, "could not locate HOSTNAME_PATTERNS=( ... ) in domain-leak-check.sh"
    pats = tuple(re.findall(r"'([^']+)'", m.group(1)))
    # anti-vacuity: a broken regex returning an empty tuple would make the equality
    # below pass against an empty mirror (guard-5501 — prove it can fire).
    assert len(pats) >= 2, f"parser returned too little: {pats}"
    assert tuple(gate.HOSTNAME_PATTERNS) == pats, (
        f"hostname series drift: gate={gate.HOSTNAME_PATTERNS} scanner={pats}")


def test_every_hostname_series_fires_on_its_own_sample_and_on_no_other(gate):
    """A planted positive control per series (guard-6233): a series nothing can
    match would be an unfalsifiable term. Each sample is built from the series
    itself, so adding a series to HOSTNAME_PATTERNS extends this test for free."""
    for p in gate.HOSTNAME_PATTERNS:
        sample = p.replace("[0-9][0-9]", "07")
        assert sample != p, f"series {p!r} has no two-digit tail to sample"
        assert gate.hostname_series(f"ran on {sample} today") == [p], p


@pytest.mark.parametrize("text,hit", [
    (f"a run on {HOST} today", True),
    (f"({HOST})", True),
    (f"{HOST}'s checkout", True),
    (f"{HOST}, then {HOST2}", True),
    (f"x{HOST}", False),              # preceded by a word character
    (f"{HOST}1", False),              # a third digit: not this series
    (f"{HOST}_x", False),             # an underscore is a word character
    (HOST.upper(), False),            # case-sensitive, like the scanner
    (HOST[:-1], False),               # one digit
    ("the cc-NN series", False),      # the placeholder spelling is not a name
    ("the cc-[0-9][0-9] pattern", False),
])
def test_hostname_match_is_whole_word_and_case_sensitive(gate, text, hit):
    assert bool(gate.hostname_series(text)) is hit, text


# ─── PRODUCTION SHAPE ────────────────────────────────────────────────────────

def _git(repo, *args, env=None, check=True):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed rc={r.returncode}\n{r.stdout}\n{r.stderr}")
    return r


@pytest.fixture()
def repo(tmp_path):
    if not hasattr(os, "symlink"):
        pytest.skip("symlink unavailable")
    root = tmp_path / "repo"
    (root / "core" / "githooks").mkdir(parents=True)
    (root / "core" / "config").mkdir(parents=True)
    (root / ".claude" / "rules").mkdir(parents=True)
    try:
        os.symlink(_SCRIPTS, root / "core" / "scripts", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("cannot symlink core/scripts into the tmp repo")
    shutil.copyfile(HOOK, root / "core" / "githooks" / "commit-msg")
    os.chmod(root / "core" / "githooks" / "commit-msg", 0o755)
    (root / "core" / "config" / "domain-term-blocklist.txt").write_text(BLOCKLIST, encoding="utf-8")

    world = tmp_path / "world"
    meta = tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("GIT_"):
            env.pop(k)
    env.update({
        "STORAGE_BACKEND": "local",
        "MIND_WORLD": str(world),
        "MIND_META": str(meta),
        "MIND_AGENT": "gatetest",
        "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig-empty"),
        "GIT_CONFIG_NOSYSTEM": "1",
    })
    # Gate M2 abstains on an unset session id; keep it unset so these tests
    # exercise M3 rather than a claim backstop.
    env.pop("MIND_SID", None)
    (tmp_path / "gitconfig-empty").write_text("", encoding="utf-8")

    _git(root, "init", "-q", "-b", "main", env=env)
    _git(root, "config", "user.name", "gate test", env=env)
    _git(root, "config", "user.email", "gate@test.local", env=env)
    _git(root, "config", "commit.gpgsign", "false", env=env)
    _git(root, "config", "core.hooksPath", "core/githooks", env=env)

    (root / "b.txt").write_text("b\n", encoding="utf-8")
    (root / ".gitignore").write_text("core/scripts\n", encoding="utf-8")
    _git(root, "add", "-A", env=env)
    _git(root, "commit", "-q", "-m", "seed", env=env)
    return {"root": root, "env": env, "world": world, "meta": meta}


def _write(repo, rel, text):
    p = repo["root"] / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _commit(repo, msg, *pathspec):
    _git(repo["root"], "add", "-A", env=repo["env"])
    args = ["commit", "-q", "-m", msg]
    if pathspec:
        args += ["--", *pathspec]
    return _git(repo["root"], *args, env=repo["env"], check=False)


def test_clean_commit_passes(repo):
    _write(repo, ".claude/rules/clean.md", "a generic service talks to remote storage\n")
    r = _commit(repo, "add a clean rule")
    assert r.returncode == 0, r.stdout + r.stderr


def test_added_term_is_refused_naming_file_line_term(repo):
    _write(repo, ".claude/rules/leak.md", f"line one\nline two mentions {TERM} here\n")
    r = _commit(repo, "add a leaking rule")
    assert r.returncode != 0, r.stdout + r.stderr
    out = r.stdout + r.stderr
    assert "REFUSED" in out
    # file:line:term — the line number must be the SECOND line, not the first
    assert f".claude/rules/leak.md:2:{TERM}" in out, out
    assert "domain-leak-override:" in out
    # a refusal is not a reset: the index survives so the author can fix and retry
    staged = _git(repo["root"], "diff", "--cached", "--name-only", env=repo["env"]).stdout
    assert ".claude/rules/leak.md" in staged


def test_pre_existing_line_never_blocks(repo):
    """THE guard-1426 PROPERTY. Land a term with an override, then touch a
    DIFFERENT line of the same file with no trailer at all. The pre-existing
    term is still right there in the file; only the diff decides."""
    _write(repo, ".claude/rules/legacy.md", f"a line about {TERM}\nsecond line\n")
    r = _commit(repo, f"seed legacy\n\ndomain-leak-override: pre-existing content for the scope test")
    assert r.returncode == 0, r.stdout + r.stderr

    _write(repo, ".claude/rules/legacy.md", f"a line about {TERM}\nsecond line edited\n")
    r = _commit(repo, "edit an unrelated line")
    assert r.returncode == 0, ("a pre-existing term blocked a commit that did not add it:\n"
                               + r.stdout + r.stderr)


def test_override_trailer_allows_and_writes_an_audit_record(repo):
    _write(repo, ".claude/rules/fixture.md", f"the {TERM} token is a literal fixture\n")
    r = _commit(repo, "add fixture\n\ndomain-leak-override: the term is a literal test fixture value")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OVERRIDE accepted" in (r.stdout + r.stderr)

    led = repo["world"] / "override-bypass-ledger.jsonl"
    assert led.is_file(), "override accepted but nothing was audited"
    rows = [json.loads(l) for l in led.read_text(encoding="utf-8").splitlines() if l.strip()]
    mine = [x for x in rows if x.get("gate") == "domain-leak-commit-gate"]
    assert len(mine) == 1, rows
    rec = mine[0]
    assert rec["justification"].startswith("the term is a literal test fixture")
    assert rec["agent"] == "gatetest"
    assert TERM in rec["context"]["terms"]
    assert rec["context"]["sites"] == [f".claude/rules/fixture.md:1:{TERM}"]


def test_short_justification_still_refuses(repo):
    _write(repo, ".claude/rules/short.md", f"{TERM} appears\n")
    r = _commit(repo, "try a weak override\n\ndomain-leak-override: why")
    assert r.returncode != 0, r.stdout + r.stderr
    assert "too short" in (r.stdout + r.stderr)


def test_anchored_marker_exempts_the_file(repo):
    """M3 pins the EXEMPTION: an anchored marker clears the file from the
    domain-term scan. Since g-115-10050, committing a NEW marker-claiming file
    is itself gated by Gate M4 (marker growth), chained after M3 in the real
    hook — so the fixture commit carries the M4 override trailer. The trailer
    only lets the file land so M3's exemption is observable; it does not change
    what this test pins."""
    _write(repo, ".claude/rules/functional.md",
           f"<!-- domain-leak-exempt: the token is matched literally here -->\n{TERM} pattern\n")
    r = _commit(repo, "add a genuinely exempt file\n"
                    "\n"
                    "domain-leak-marker-override: the anchored marker is the subject of this M3 anchor test")
    assert r.returncode == 0, r.stdout + r.stderr


def test_bare_prose_mention_of_the_marker_does_not_exempt(repo):
    """THE BYPASS PIN (guard-6989). Under the scanner's unanchored predicate this
    file is exempt from the entire wall. A blocking gate that inherited that
    could be cleared by one line of prose, so it must still refuse."""
    _write(repo, ".claude/rules/sneaky.md",
           f"This document explains what domain-leak-exempt: means.\n{TERM} appears below.\n")
    r = _commit(repo, "mention the marker in prose")
    assert r.returncode != 0, ("a bare prose mention of the marker exempted the file — "
                               "the blocking gate is bypassable:\n" + r.stdout + r.stderr)
    assert f".claude/rules/sneaky.md:2:{TERM}" in (r.stdout + r.stderr)


def test_out_of_scope_paths_are_not_gated(repo):
    _write(repo, "notes.md", f"{TERM} in a repo-root file\n")
    _write(repo, "core/scripts_docs/x.md", f"{TERM} outside every scan dir\n")
    r = _commit(repo, "add out-of-scope files")
    assert r.returncode == 0, r.stdout + r.stderr


def test_merge_commit_is_not_gated(repo):
    """Merges combine already-gated commits; re-gating them would refuse a merge
    for a term its own side already justified. Same posture as Gate M1."""
    env = repo["env"]
    _git(repo["root"], "checkout", "-q", "-b", "side", env=env)
    _write(repo, ".claude/rules/side.md", f"{TERM} on the side branch\n")
    r = _commit(repo, "side work\n\ndomain-leak-override: justified on the side branch")
    assert r.returncode == 0, r.stdout + r.stderr
    _git(repo["root"], "checkout", "-q", "main", env=env)
    _write(repo, "other.txt", "main-side change\n")
    assert _commit(repo, "main work").returncode == 0
    r = _git(repo["root"], "merge", "--no-ff", "-m", "merge side", "side", env=env, check=False)
    assert r.returncode == 0, ("the merge was gated:\n" + r.stdout + r.stderr)


# ─── BOX-HOSTNAME CLASS () ────────────────────────────────────────
# Two shapes. The SHIPPED mode is "warn", so the real hook is exercised end to end for the warn
# contract; the "block" contract runs in-process through run_gate() with HOSTNAME_MODE patched,
# because the mode is a module constant and not an environment switch.

def _stage(repo):
    _git(repo["root"], "add", "-A", env=repo["env"])


def _run_gate(gate, repo, message="a commit"):
    msg = repo["root"].parent / "COMMIT_MSG_probe"
    msg.write_text(message + "\n", encoding="utf-8")
    out = io.StringIO()
    rc = gate.run_gate(repo["root"], str(msg), out=out)
    return rc, out.getvalue()


def test_shipped_mode_is_warn(gate):
    """The shipped default. Flipping it is a deliberate one-line change that must
    also update this pin, after reading the replay the gate's docstring names."""
    assert gate.HOSTNAME_MODE == "warn"


def test_added_hostname_warns_and_allows_in_the_shipped_mode(repo):
    _write(repo, ".claude/rules/host.md", f"line one\nran on {HOST} yesterday\n")
    r = _commit(repo, "add a rule that names a box")
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert GATE_WARN in out and "REFUSED" not in out, out
    # file:line:series — the line number must be the SECOND line, not the first
    assert ".claude/rules/host.md:2:" + HOST_SERIES in out, out
    assert "a fleet box" in out, "the advisory does not say what to write instead"
    landed = _git(repo["root"], "show", "--name-only", "--format=", "HEAD", env=repo["env"]).stdout
    assert ".claude/rules/host.md" in landed


def test_pre_existing_hostname_never_warns(repo):
    """The guard-1426 PROPERTY for the hostname class: only the diff decides."""
    _write(repo, ".claude/rules/legacy-host.md", f"ran on {HOST}\nsecond line\n")
    first = _commit(repo, "seed legacy")
    assert first.returncode == 0 and GATE_WARN in (first.stdout + first.stderr)
    _write(repo, ".claude/rules/legacy-host.md", f"ran on {HOST}\nsecond line edited\n")
    r = _commit(repo, "edit an unrelated line")
    assert r.returncode == 0, r.stdout + r.stderr
    assert GATE_WARN not in (r.stdout + r.stderr), ("a pre-existing hostname was reported on a "
                                                  "commit that did not add it:\n" + r.stdout + r.stderr)


def test_hostname_advisory_does_not_hide_a_blocklisted_term_in_the_same_commit(repo):
    _write(repo, ".claude/rules/both.md", f"ran on {HOST}\nand {TERM} too\n")
    r = _commit(repo, "a term and a hostname together")
    out = r.stdout + r.stderr
    assert r.returncode != 0, out
    assert f".claude/rules/both.md:2:{TERM}" in out, out
    assert GATE_WARN in out and ".claude/rules/both.md:1:" + HOST_SERIES in out, out


def test_hostname_in_test_files_and_out_of_scope_paths_is_not_reported(repo):
    _write(repo, "mind_api/tests/test_probe.py", f'HOST = "{HOST}"\n')
    _write(repo, "notes.md", f"{HOST} in a repo-root file\n")
    r = _commit(repo, "add exempt and out-of-scope files that name a box")
    assert r.returncode == 0 and GATE_WARN not in (r.stdout + r.stderr), r.stdout + r.stderr


def test_anchored_marker_exempts_the_hostname_class_too(repo):
    _write(repo, ".claude/rules/functional-host.md",
           f"<!-- domain-leak-exempt: the hostname is matched literally here -->\n{HOST} pattern\n")
    r = _commit(repo, "add a genuinely exempt file\n"
                    "\n"
                    "domain-leak-marker-override: the anchored marker is the subject of this hostname anchor test")
    assert r.returncode == 0 and GATE_WARN not in (r.stdout + r.stderr), r.stdout + r.stderr


def test_block_mode_refuses_an_added_hostname_naming_file_line_series(repo, gate, monkeypatch):
    monkeypatch.setattr(gate, "HOSTNAME_MODE", "block")
    _write(repo, ".claude/rules/host.md", f"line one\nran on {HOST} yesterday\n")
    _stage(repo)
    rc, out = _run_gate(gate, repo)
    assert rc == 1, out
    assert "REFUSED" in out and ".claude/rules/host.md:2:" + HOST_SERIES in out, out
    assert "a fleet box" in out and "domain-leak-override:" in out


def test_block_mode_override_trailer_allows_and_records_the_series(repo, gate, monkeypatch):
    monkeypatch.setattr(gate, "HOSTNAME_MODE", "block")
    seen = []
    monkeypatch.setattr(gate, "write_ledger", lambda r, v, j, m: seen.append((v, j)) or "")
    _write(repo, ".claude/rules/host-fixture.md", f"the {HOST} token is a literal fixture value\n")
    _stage(repo)
    rc, out = _run_gate(gate, repo, "add fixture\n\ndomain-leak-override: the hostname is a literal test fixture value")
    assert rc == 0, out
    assert "OVERRIDE accepted" in out
    assert len(seen) == 1
    violations, just = seen[0]
    assert [(v["path"], v["line"], v["term"], v["class"]) for v in violations] == [
        (".claude/rules/host-fixture.md", 1, HOST_SERIES, "hostname")]
    assert just.startswith("the hostname is a literal test fixture")


def test_block_mode_still_checks_when_the_blocklist_has_no_terms(repo, gate, monkeypatch):
    """The class does not read the blocklist, so an empty one must not switch it
    off (the removed early return in evaluate())."""
    monkeypatch.setattr(gate, "HOSTNAME_MODE", "block")
    (repo["root"] / "core" / "config" / "domain-term-blocklist.txt").write_text(
        "# no terms at all\n", encoding="utf-8")
    _write(repo, ".claude/rules/host-empty-list.md", f"ran on {HOST}\n")
    _stage(repo)
    rc, out = _run_gate(gate, repo)
    assert rc == 1 and ".claude/rules/host-empty-list.md:1:" + HOST_SERIES in out, out


def test_block_mode_pre_existing_hostname_never_blocks(repo, gate, monkeypatch):
    _write(repo, ".claude/rules/legacy-host.md", f"ran on {HOST}\nsecond line\n")
    assert _commit(repo, "seed legacy").returncode == 0     # warn mode lands it
    monkeypatch.setattr(gate, "HOSTNAME_MODE", "block")
    _write(repo, ".claude/rules/legacy-host.md", f"ran on {HOST}\nsecond line edited\n")
    _stage(repo)
    rc, out = _run_gate(gate, repo)
    assert rc == 0 and GATE_WARN not in out and "REFUSED" not in out, out


def test_check_mode_reports_a_hostname_as_an_advisory_and_exits_zero(repo, gate, capsys):
    """--check / --staged-report share the commit-time evaluation: in the shipped mode an added
    hostname is shown (file:line:series) but never turns the exit status non-zero."""
    _write(repo, ".claude/rules/host.md", f"line one\nran on {HOST} yesterday\n")
    _stage(repo)
    for flag in ("--check", "--staged-report"):
        rc = gate.main(["--repo", str(repo["root"]), flag])
        out = capsys.readouterr().out
        assert rc == 0, (flag, out)
        assert GATE_WARN in out and ".claude/rules/host.md:2:" + HOST_SERIES in out, (flag, out)
        assert "CLEAN" not in out, (flag, out)


def test_check_mode_prints_clean_only_when_nothing_at_all_was_added(repo, gate, capsys):
    _write(repo, ".claude/rules/plain.md", "nothing to see\n")
    _stage(repo)
    rc = gate.main(["--repo", str(repo["root"]), "--check"])
    out = capsys.readouterr().out
    assert rc == 0 and "CLEAN" in out and GATE_WARN not in out, out


def test_block_mode_check_exits_one_and_staged_report_exits_zero(repo, gate, monkeypatch, capsys):
    monkeypatch.setattr(gate, "HOSTNAME_MODE", "block")
    _write(repo, ".claude/rules/host.md", f"line one\nran on {HOST} yesterday\n")
    _stage(repo)
    rc = gate.main(["--repo", str(repo["root"]), "--check"])
    out = capsys.readouterr().out
    assert rc == 1 and "REFUSED" in out and ".claude/rules/host.md:2:" + HOST_SERIES in out, out
    rc = gate.main(["--repo", str(repo["root"]), "--staged-report"])
    out = capsys.readouterr().out
    assert rc == 0 and "REFUSED" in out, out


# ─── STORAGE PIN () ───────────────────────────────────────────────
# A sitecustomize on PYTHONPATH runs in every python child of the hook chain. It records the process
# and any own-cloud backend import, and refuses the import, so no run of this test reaches a store.

_BACKEND_PROBE = """import json, os, sys
def _record(row):
    with open(os.environ["BACKEND_PROBE_LOG"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\\n")
_record({"start": " ".join(getattr(sys, "orig_argv", []))})
def _audit(event, args):
    if event == "import" and args[0] == "owncloud_backend":
        _record({"own_cloud": " ".join(getattr(sys, "orig_argv", [])), "backend": os.environ.get("STORAGE_BACKEND")})
        raise ImportError("own-cloud backend refused by the storage pin test")
sys.addaudithook(_audit)
"""


def test_pinned_commit_never_selects_the_own_cloud_backend(repo, tmp_path):
    """This file's commits run pinned to local storage (guard-955). They stay on it even where the
    checkout's .env.local declares own-cloud, which a `set -a` loader in the hook chain would let
    override the pin (guard-4096)."""
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "sitecustomize.py").write_text(_BACKEND_PROBE, encoding="utf-8")
    log = tmp_path / "backend-probe.log"
    _write(repo, ".env.local", "STORAGE_BACKEND=own-cloud\n")
    _write(repo, ".gitignore", "core/scripts\n.env.local\n")
    env = {k: v for k, v in repo["env"].items() if not k.startswith(("AWS_", "MIND_AWS_"))}
    env["BACKEND_PROBE_LOG"] = str(log)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(probe), env.get("PYTHONPATH")) if p)
    repo = {**repo, "env": env}

    # The override trailer takes the path that writes the audit ledger through the storage layer.
    _write(repo, ".claude/rules/fixture.md", f"the {TERM} token is a literal fixture\n")
    r = _commit(repo, "add fixture\n\ndomain-leak-override: the term is a literal test fixture value")

    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert any("domain-leak-commit-gate.py" in x.get("start", "") for x in rows), rows  # probe reached the gate
    assert not [x for x in rows if "own_cloud" in x], rows
    assert r.returncode == 0, r.stdout + r.stderr
