"""Tests for core/scripts/domain-leak-marker-growth-gate.py + core/githooks/commit-msg
Gate M4 (g-115-10050 outcome 2).

THE WHOLE VALUE IS THE DELTA. The gate refuses a commit that RAISES the number
of files claiming the domain-leak-exempt marker under the shipped tier, and
allows every commit that does not — including commits that REMOVE or SWAP
opt-outs (the ratchet can only go down, guard-1426). So the load-bearing pins
are the polarity pair: `test_added_marker_file_is_refused` and
`test_pre_existing_marker_never_blocks`. Either one alone proves nothing;
together they pin that the gate reads the staged-index-vs-HEAD delta, not file
contents. `test_removed_marker_allows` and `test_net_zero_swap_allows` pin the
downside and the sideways, which a count-the-lines gate (rather than
count-the-files) would both get wrong.

THE ANCHORING PIN is `test_bare_prose_mention_does_not_count`: a file that
merely NAMES the token in prose does not claim the exemption (guard-6989 /
g-115-10246), so it does not count toward the population and cannot move the
gate. The predicate is read from _domain_leak_marker, the single source of
truth every consumer imports.

THE SCOPE CONSTANT. `SCOPE_ROOTS` is the shipped tier (core/ .claude/ mind_api/
CLAUDE.md), the SAME scope the unit-1 census counts so the gate and the
meta/audit-baselines.yaml ratchet baseline cannot disagree on what a marked
file is. Two pins hold it: test_scope_roots_is_the_shipped_tier fixes the
constant to the expected tier (so the two files cannot drift together), and
test_scope_roots_matches_the_census parses _domain_leak_marker_census.py and
asserts equality (so neither can drift from the other). The placement gate's
prose-class scope (core/scripts and core/config) is a deliberate subset of this
tier and is not compared here.

Two shapes, matching test_domain_leak_commit_gate.py:
  - PURE: parse_override() and the scope constant.
  - PRODUCTION-SHAPE: a tmp git repo whose `core/scripts` is a SYMLINK to the
    real one (so the gate imports `_domain_leak_marker`/`_paths`/`_fileops`
    exactly as in production) and whose `core/githooks/commit-msg` is a byte
    copy of the real hook, wired via `core.hooksPath`. Commits are made with
    real `git commit`, so what is pinned is the hook contract itself — including
    that M4 runs IN the chain after M1-M3 and does not disturb them. MIND_WORLD
    / MIND_META point at tmp dirs and STORAGE_BACKEND=local (guard-955), so the
    override audit record lands in tmp and never touches the real store.
    MIND_SID is unset so Gate M2 (goal-claim) abstains and the marker tests
    exercise M4 alone.
"""
import ast
import importlib.util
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
SCRIPT = _SCRIPTS / "domain-leak-marker-growth-gate.py"
HOOK = _ROOT / "core" / "githooks" / "commit-msg"
CENSUS = _SCRIPTS / "_domain_leak_marker_census.py"
sys.path.insert(0, str(_SCRIPTS))

# Synthetic blocklist so Gate M3 (domain-term) stays quiet while M4 fires. The
# marker token is fixed (domain-leak-exempt:) — it is the subject of this gate.
BLOCKLIST = "# synthetic test blocklist\nWidgetron\nAcme Gateway\n"
MARKER = "# domain-leak-exempt: functional fixture"


def _load():
    spec = importlib.util.spec_from_file_location("dlmgg", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def gate():
    return _load()


# ─── PURE ────────────────────────────────────────────────────────────────────

def test_parse_override_accepts_rejects_and_ignores_comments(gate):
    j, note = gate.parse_override("subject\n\ndomain-leak-marker-override: the opt-out is a literal fixture file")
    assert j == "the opt-out is a literal fixture file" and note == ""
    # too short -> not an override, and the note explains why
    j, note = gate.parse_override("subject\n\ndomain-leak-marker-override: nope")
    assert j is None and "too short" in note
    # git has not stripped comments yet when the hook runs
    j, _ = gate.parse_override("subject\n# domain-leak-marker-override: a commented-out justification")
    assert j is None
    # no trailer at all is the quiet case
    assert gate.parse_override("just a subject line") == (None, "")
    # the M3 trailer must NOT satisfy M4 (different gate, different bypass)
    j, _ = gate.parse_override("subject\n\ndomain-leak-override: a term override does not clear the marker gate")
    assert j is None


def test_scope_roots_is_the_shipped_tier(gate):
    """SCOPE mirrors the unit-1 census scope (shipped tier as git sees it) so
    the gate's population equals the ratchet baseline's. This pins the constant
    itself, with an anti-vacuity guard; the cross-file comparison against the
    census is test_scope_roots_matches_the_census."""
    expected = ("core", ".claude", "mind_api", "CLAUDE.md")
    # anti-vacuity: a broken read returning empty would pass the equality below
    # against an empty constant (guard-5501).
    assert len(gate.SCOPE_ROOTS) == len(expected), gate.SCOPE_ROOTS
    assert tuple(gate.SCOPE_ROOTS) == expected, (
        f"scope drift: gate={tuple(gate.SCOPE_ROOTS)} census-shipped-tier={expected}")


def _literal_scope_roots(source):
    """The module-level SCOPE_ROOTS literal of `source`, parsed and never
    imported, so a refactor to a computed scope fails loudly instead of being
    read as empty."""
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "SCOPE_ROOTS" for t in targets):
            value = ast.literal_eval(node.value)
            assert isinstance(value, tuple) and value and all(isinstance(v, str) for v in value), (
                f"SCOPE_ROOTS must be a non-empty tuple of str, got {value!r}")
            return value
    raise AssertionError("no module-level SCOPE_ROOTS literal found")


def test_scope_roots_matches_the_census(gate):
    """DRIFT DETECTOR ( outcome 2). The gate counts marked files over
    its SCOPE_ROOTS and the ratchet baseline counts them over the census's; if
    the two differ, the commit-time ratchet and the reported baseline measure
    different populations. Parse the census rather than trusting a copy, as
    test_domain_leak_commit_gate.py::test_scope_matches_scanner does. The census
    module travels with this test: a missing file fails here on purpose, because
    a skip would switch the detector off without anyone noticing."""
    assert CENSUS.is_file(), f"{CENSUS} is missing: the census module must ship with the gate test"
    census = _literal_scope_roots(CENSUS.read_text(encoding="utf-8"))
    assert tuple(gate.SCOPE_ROOTS) == census, (
        f"scope drift: gate={tuple(gate.SCOPE_ROOTS)} census={census}")


def test_scope_parser_can_fire():
    """Anti-vacuity for the drift detector (guard-5501): the parser returns the
    value it is given, a different source gives a different value, and a scope
    that is not a plain literal tuple is refused instead of read as empty."""
    assert _literal_scope_roots('SCOPE_ROOTS = ("a", "b")\n') == ("a", "b")
    assert _literal_scope_roots('SCOPE_ROOTS: tuple = ("a",)\n') == ("a",)
    assert _literal_scope_roots('SCOPE_ROOTS = ("a", "b")\n') != _literal_scope_roots('SCOPE_ROOTS = ("a",)\n')
    with pytest.raises(AssertionError):
        _literal_scope_roots("X = 1\n")                        # no such constant
    with pytest.raises(AssertionError):
        _literal_scope_roots("SCOPE_ROOTS = ()\n")             # empty is not a scope
    with pytest.raises((AssertionError, ValueError)):
        _literal_scope_roots("SCOPE_ROOTS = tuple(roots())\n")  # computed, not a literal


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
    # exercise M4 rather than a claim backstop.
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


def _out(r):
    return r.stdout + r.stderr


def test_clean_commit_passes(repo):
    """A commit that touches no marker-claiming file leaves the count flat."""
    _write(repo, ".claude/rules/clean.md", "a generic service talks to remote storage\n")
    r = _commit(repo, "add a clean rule")
    assert r.returncode == 0, _out(r)


def test_added_marker_file_is_refused_naming_file(repo):
    _write(repo, ".claude/rules/newopt.md", f"{MARKER}: the term is a fixture\nplain line\n")
    r = _commit(repo, "add a newly marked file")
    assert r.returncode != 0, _out(r)
    out = _out(r)
    assert "REFUSED" in out
    assert ".claude/rules/newopt.md" in out
    assert "domain-leak-marker-override:" in out
    # a refusal is not a reset: the index survives so the author can fix and retry
    staged = _git(repo["root"], "diff", "--cached", "--name-only", env=repo["env"]).stdout
    assert ".claude/rules/newopt.md" in staged


def test_pre_existing_marker_never_blocks(repo):
    """THE guard-1426 PROPERTY for the growth gate. Land a marker file, then
    touch a DIFFERENT line of it with no trailer. The marker is still there in
    the file at HEAD; only the staged-vs-HEAD delta decides, and the count did
    not rise, so the commit must pass."""
    _write(repo, ".claude/rules/legacy.md", f"{MARKER}: pre-existing fixture\nsecond line\n")
    r = _commit(repo, "seed a marked file\n\ndomain-leak-marker-override: justified pre-existing opt-out for the test")
    assert r.returncode == 0, _out(r)

    _write(repo, ".claude/rules/legacy.md", f"{MARKER}: pre-existing fixture\nsecond line edited\n")
    r = _commit(repo, "edit an unrelated line of a marked file")
    assert r.returncode == 0, ("a pre-existing marker blocked a commit that did not add one:\n"
                               + _out(r))


def test_removed_marker_allows(repo):
    """Downside: removing the last marker from a file lowers the count (delta
    negative). A gate that blocked on 'file still carries a marker' would fail
    this; the growth gate must allow it."""
    _write(repo, ".claude/rules/opt.md", f"{MARKER}: to be removed\n")
    r = _commit(repo, "seed a marked file\n\ndomain-leak-marker-override: temporary opt-out for the removal test")
    assert r.returncode == 0, _out(r)

    _write(repo, ".claude/rules/opt.md", "no marker here any more\n")
    r = _commit(repo, "drop the marker")
    assert r.returncode == 0, _out(r)


def test_net_zero_swap_allows(repo):
    """Sideways: add one marked file and remove another in the same commit. The
    distinct-file count is unchanged (delta 0), so the ratchet does not move. A
    gate that counted marker LINES instead of files, or that blocked on any
    newly-appearing marker without netting, would refuse this."""
    _write(repo, ".claude/rules/out.md", f"{MARKER}: will be removed in the swap\n")
    r = _commit(repo, "seed the file the swap removes\n\ndomain-leak-marker-override: pre-existing opt-out for the swap test")
    assert r.returncode == 0, _out(r)

    # add a new marker AND remove the old one, in one commit, no trailer
    _write(repo, ".claude/rules/in.md", f"{MARKER}: the replacement opt-out\n")
    (repo["root"] / ".claude" / "rules" / "out.md").unlink()
    r = _commit(repo, "swap one opt-out for another")
    assert r.returncode == 0, ("a net-zero marker swap was refused:\n" + _out(r))


def test_override_trailer_allows_and_writes_an_audit_record(repo):
    _write(repo, ".claude/rules/fixture.md", f"{MARKER}: the marker is a literal test fixture\n")
    r = _commit(repo, "add a marked fixture\n\ndomain-leak-marker-override: the marker is a literal test fixture value")
    assert r.returncode == 0, _out(r)
    assert "OVERRIDE accepted" in _out(r)

    led = repo["world"] / "override-bypass-ledger.jsonl"
    assert led.is_file(), "override accepted but nothing was audited"
    rows = [json.loads(l) for l in led.read_text(encoding="utf-8").splitlines() if l.strip()]
    mine = [x for x in rows if x.get("gate") == "domain-leak-marker-growth-gate"]
    assert len(mine) == 1, rows
    rec = mine[0]
    assert rec["justification"].startswith("the marker is a literal test fixture")
    assert rec["agent"] == "gatetest"
    assert rec["context"]["newly_added"] == [".claude/rules/fixture.md"]
    assert rec["context"]["staged_count"] == rec["context"]["head_count"] + 1


def test_short_justification_still_refuses(repo):
    _write(repo, ".claude/rules/short.md", f"{MARKER}: short override\n")
    r = _commit(repo, "try a weak override\n\ndomain-leak-marker-override: why")
    assert r.returncode != 0, _out(r)
    assert "too short" in _out(r)


def test_bare_prose_mention_does_not_count(repo):
    """THE ANCHORING PIN (guard-6989). A file that only MENTIONS the token in
    prose claims no exemption, so it is not part of the population and cannot
    move the gate. Under an unanchored predicate this file would count as a new
    opt-out and the commit would be refused — which is the bypass this pins
    closed, in the other direction (a false REFUSAL, not a false allowance)."""
    _write(repo, ".claude/rules/prose.md",
           "This document explains what the domain-leak-exempt marker means.\n"
           "A second line of prose that names the token too.\n")
    r = _commit(repo, "mention the marker in prose")
    assert r.returncode == 0, ("a bare prose mention of the marker was counted as a new opt-out:\n"
                               + _out(r))


def test_out_of_scope_paths_are_not_gated(repo):
    """Markers outside the shipped tier (repo root, world/) do not count toward
    the population the census and the ratchet baseline track."""
    _write(repo, "notes.md", f"{MARKER}: a repo-root file\n")
    (repo["root"] / "world").mkdir(parents=True, exist_ok=True)
    _write(repo, "world/conventions/x.md", f"{MARKER}: a domain-home file\n")
    r = _commit(repo, "add out-of-scope marked files")
    assert r.returncode == 0, _out(r)


def test_merge_commit_is_not_gated(repo):
    """Merges combine already-gated commits; re-gating them would refuse a merge
    whose side already justified a new opt-out. Same posture as M1 and M3."""
    env = repo["env"]
    _git(repo["root"], "checkout", "-q", "-b", "side", env=env)
    _write(repo, ".claude/rules/side.md", f"{MARKER}: justified on the side branch\n")
    r = _commit(repo, "side work\n\ndomain-leak-marker-override: justified new opt-out on the side branch")
    assert r.returncode == 0, _out(r)
    _git(repo["root"], "checkout", "-q", "main", env=env)
    _write(repo, "other.txt", "main-side change\n")
    assert _commit(repo, "main work").returncode == 0
    r = _git(repo["root"], "merge", "--no-ff", "-m", "merge side", "side", env=env, check=False)
    assert r.returncode == 0, ("the merge was gated:\n" + _out(r))


def test_cli_check_reports_delta(repo):
    """The `--check` CLI shape (used by the ratchet and pre-checks) reports the
    staged-vs-HEAD delta and exits 1 on growth, 0 otherwise."""
    _write(repo, ".claude/rules/clichk.md", f"{MARKER}: cli probe\n")
    _git(repo["root"], "add", "-A", env=repo["env"])
    r = subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo["root"]), "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "REFUSED" in r.stdout and "net + 1" in r.stdout
    # unstage -> delta back to 0 -> clean
    _git(repo["root"], "reset", "-q", "--", ".claude", env=repo["env"])
    r2 = subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo["root"]), "--check"],
                        capture_output=True, text=True)
    assert r2.returncode == 0, r2.stdout + r2.stderr
    assert "CLEAN" in r2.stdout
