"""Split-Repo Registry shared-parse coverage ().

The lift exists because ONE defect lived in TWO consumers and only one was
fixed: work merged to `origin/dev` on a registry-listed repo read as STRANDED
when containment was asked against the default branch. `completed-not-committed
-sweep.py` was fixed in g-115-9040; `gates/uncommitted_work.py` was left
registry-blind. Both now share `core/scripts/_split_repo.py`.

What these tests pin, in priority order:
  1. FAIL-CLOSED. Every input that does not yield a registry table yields the
     EMPTY set, so every caller falls through to its default-branch behaviour.
     Widening on a registry we could not read would turn a close gate into a
     rubber stamp, silently, in the dangerous direction — so this is the
     invariant with the most cases. It holds for three different failures, and
     each has its own test under its own name (g-115-9795: a test called
     "unreadable" that built an ABSENT registry stood in for the UNDECODABLE
     one, and that is what hid the escape):
       ABSENT       there is no world or no file: nothing to open.
       UNDECODABLE  the file is there and its bytes are not UTF-8. The one that
                    escaped, because UnicodeDecodeError is a ValueError and
                    not an OSError.
       UNPARSEABLE  it decodes and holds no registry table to read.
     The same invariant bounds the table (it ends at the next heading of ANY
     level) and the cell (Split? counts only when it is exactly yes): a loose
     reading of either widens, and widening is the dangerous direction.
  2. NO DRIFT BETWEEN CONSUMERS. The sweep's published `split_repo_names` and
     the shared parse must agree. That agreement IS the lift; if it can drift,
     nothing was fixed.
  3. THE GATE ACTUALLY READS IT (guard-6374: a helper is not wired until the
     consumer predicate reads it), exercised through the literal production
     argument shape — a `Path`, positionally, with no injected registry
     (guard-920).
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "core" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from _split_repo import is_split_repo, split_repo_names  # noqa: E402


def _load_by_path(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_registry(root: Path, body: str) -> Path:
    conv = root / "conventions"
    conv.mkdir(parents=True, exist_ok=True)
    (conv / "sdlc-environments.md").write_text(body, encoding="utf-8")
    return root


# ─── 1. fail-closed ──────────────────────────────────────────────────────────

def test_no_world_path_returns_empty(monkeypatch):
    monkeypatch.delenv("WORLD_PATH", raising=False)
    assert split_repo_names() == frozenset()


def test_nonexistent_world_returns_empty():
    assert split_repo_names("/nonexistent/definitely/not/here") == frozenset()


def test_missing_section_returns_empty(tmp_path):
    _write_registry(tmp_path, "# Doc\n\n## Some Other Heading\n\n| A | YES |\n")
    assert split_repo_names(str(tmp_path)) == frozenset()


def test_unparseable_table_returns_empty(tmp_path):
    _write_registry(tmp_path, "## Split-Repo Registry\n\nprose, no table rows\n")
    assert split_repo_names(str(tmp_path)) == frozenset()


# ABSENT, UNDECODABLE and UNPARSEABLE are three different failures, and each has
# its own test. ABSENT and UNPARSEABLE always did; UNDECODABLE had none, and it
# was the one that escaped (): UnicodeDecodeError subclasses
# ValueError, not OSError, so a registry that EXISTS but is not UTF-8 raised out
# of split_repo_names instead of returning the empty set.
_SHAPED = "\n".join([
    "# Doc",
    "",
    "## Split-Repo Registry",
    "",
    "| Repo | Split? | Since | Notes |",
    "|---|---|---|---|",
    "| `Alpha-App` | **YES** | 2026-01-01 | a dev lane @@NOTE@@ |",
    "| `Beta-App` | no | 2026-01-01 | single-branch flow stands |",
    "",
    "## Next Section",
    "",
])
# Not UTF-8: a cp1252 save turns smart quotes into lone 0x93 / 0x94 bytes, which
# is how a markdown convention acquires them.
_NOT_UTF8 = b"\x93smart\x94"


def _shaped_registry_bytes(note: bytes) -> bytes:
    """The registry in the live shape (four columns, a bold YES cell) with
    `note` spliced into the Alpha-App row's notes cell, as raw bytes."""
    head, tail = _SHAPED.split("@@NOTE@@")
    return head.encode("utf-8") + note + tail.encode("utf-8")


def _write_registry_bytes(root: Path, raw: bytes) -> Path:
    conv = root / "conventions"
    conv.mkdir(parents=True, exist_ok=True)
    (conv / "sdlc-environments.md").write_bytes(raw)
    return root


def test_undecodable_registry_returns_empty(tmp_path):
    raw = _shaped_registry_bytes(_NOT_UTF8)
    # The isolating precondition: the file really cannot be decoded.
    with pytest.raises(UnicodeDecodeError):
        raw.decode("utf-8")
    # Control: the same table with the bytes made valid parses to its YES row, so
    # the empty set below is the decode failure and not a fixture that parses to
    # nothing.
    clean = _write_registry_bytes(tmp_path / "clean", _shaped_registry_bytes(b"ok"))
    assert split_repo_names(str(clean)) == frozenset({"Alpha-App"})
    # And not errors="replace": that would half-parse the mangled table into the
    # very set the control returned and call it a registry.
    corrupt = _write_registry_bytes(tmp_path / "corrupt", raw)
    assert split_repo_names(str(corrupt)) == frozenset()


# ─── 2. the parse itself ─────────────────────────────────────────────────────

def test_parses_yes_rows_only_and_stops_at_next_heading(tmp_path):
    _write_registry(tmp_path, "\n".join([
        "## Split-Repo Registry",
        "| Repo | Split? |",
        "| --- | --- |",
        "| `Alpha-App` | YES |",
        "| `Beta-App` | no |",
        "| (placeholder) | YES |",
        "",
        "## Next Section",
        "| `Gamma-App` | YES |",
    ]))
    assert split_repo_names(str(tmp_path)) == frozenset({"Alpha-App"})


# The registry table ends at the NEXT HEADING OF ANY LEVEL, not only at an h2. The
# live convention keeps `###` sub-sections below the table, and the parser used to
# read on to the next `##`, so any row there marked YES joined the split set and
# widened what counts as landed (). Levels 1-6 are all here; h2 is the
# control that always ended it.
@pytest.mark.parametrize(
    "marker", ["#", "##", "###", "####", "#####", "######"],
    ids=["h1", "h2", "h3", "h4", "h5", "h6"])
def test_table_ends_at_a_heading_of_any_level(tmp_path, marker):
    _write_registry(tmp_path, "\n".join([
        "## Split-Repo Registry",
        "| Repo | Split? |",
        "| --- | --- |",
        "| `Alpha-App` | YES |",
        "",
        f"{marker} Below the registry",
        "| Repo | Split? |",
        "| --- | --- |",
        "| `Decoy-App` | YES |",
    ]))
    assert split_repo_names(str(tmp_path)) == frozenset({"Alpha-App"})


# The Split? cell must BE yes: any case, any whitespace around it, and the bold
# markers the live table wraps it in. A substring test reads `NOT YES` as yes, the
# one comparison shape that can only widen, in a module whose whole contract is
# that a doubt narrows ().
@pytest.mark.parametrize(
    "cell", ["**YES**", "YES", "yes", "**Yes**", "*YES*", "  **YES**  "],
    ids=["bold", "plain", "lower", "bold-title", "italic", "padded"])
def test_a_cell_that_is_yes_admits_the_repo(tmp_path, cell):
    _write_registry(tmp_path, "\n".join([
        "## Split-Repo Registry",
        "| Repo | Split? |",
        "| --- | --- |",
        f"| `Alpha-App` | {cell} |",
    ]))
    assert split_repo_names(str(tmp_path)) == frozenset({"Alpha-App"})


@pytest.mark.parametrize(
    "cell",
    ["NOT YES", "WAS YES, now NO", "YES (pending)", "**YES** (pending)",
     "**NOT YES**"],
    ids=["not-yes", "was-yes", "yes-pending", "bold-yes-pending", "bold-not-yes"])
def test_a_cell_that_is_not_exactly_yes_does_not_admit_the_repo(tmp_path, cell):
    _write_registry(tmp_path, "\n".join([
        "## Split-Repo Registry",
        "| Repo | Split? |",
        "| --- | --- |",
        "| `Alpha-App` | **YES** |",  # control: the table parses and this row is admitted
        f"| `Beta-App` | {cell} |",
    ]))
    assert split_repo_names(str(tmp_path)) == frozenset({"Alpha-App"})


# ─── 3. membership ───────────────────────────────────────────────────────────

def test_is_split_repo_injected_membership():
    names = frozenset({"Vinheim-Web-App"})
    assert is_split_repo("/x/y/Vinheim-Web-App", names) is True
    assert is_split_repo("/x/y/other-repo", names) is False


def test_explicit_empty_set_is_honoured_and_reads_no_disk(monkeypatch):
    """An explicitly-empty registry means 'nothing is split'. Only None triggers
    a read — otherwise an injected empty set would silently re-read the world
    and the injection point would be untestable."""
    monkeypatch.setenv("WORLD_PATH", "/nonexistent/should/not/be/read")
    assert is_split_repo("/x/y/Vinheim-Web-App", frozenset()) is False


# ─── 4. no drift between the two consumers (the reason the lift exists) ──────

def test_sweep_wrapper_agrees_with_shared_parse(tmp_path, monkeypatch):
    _write_registry(tmp_path, "\n".join([
        "## Split-Repo Registry",
        "| Repo | Split? |",
        "| --- | --- |",
        "| `Alpha-App` | YES |",
    ]))
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    sweep = _load_by_path(
        "cnc_sweep", SCRIPTS / "completed-not-committed-sweep.py")
    assert sweep.split_repo_names() == split_repo_names(str(tmp_path))
    assert sweep.split_repo_names() == frozenset({"Alpha-App"})


# ─── 5. the gate reads it, in the production arg shape ───────────────────────

def _git(repo: Path, *args):
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True, timeout=30)


@pytest.fixture
def repo_with_dev(tmp_path):
    """A real git repo carrying refs/remotes/origin/{main,dev}."""
    repo = tmp_path / "Alpha-App"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "f.txt").write_text("x", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c1")
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    for ref in ("refs/remotes/origin/main", "refs/remotes/origin/dev"):
        _git(repo, "update-ref", ref, head)
    return repo


def test_gate_landing_ref_prefers_dev_for_registry_listed(
        repo_with_dev, tmp_path, monkeypatch):
    _write_registry(tmp_path, "\n".join([
        "## Split-Repo Registry",
        "| Repo | Split? |",
        "| --- | --- |",
        "| `Alpha-App` | YES |",
    ]))
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    uw = _load_by_path("uw_gate", SCRIPTS / "gates" / "uncommitted_work.py")
    # PRODUCTION ARG SHAPE (guard-920): a Path, positional, no injected registry.
    assert uw._repo_landing_ref(repo_with_dev) == "refs/remotes/origin/dev"


def test_gate_landing_ref_falls_back_when_not_listed(
        repo_with_dev, tmp_path, monkeypatch):
    _write_registry(tmp_path, "\n".join([
        "## Split-Repo Registry",
        "| Repo | Split? |",
        "| --- | --- |",
        "| `Some-Other-Repo` | YES |",
    ]))
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    uw = _load_by_path("uw_gate2", SCRIPTS / "gates" / "uncommitted_work.py")
    got = uw._repo_landing_ref(repo_with_dev)
    assert got == uw._repo_default_ref(repo_with_dev)
    assert got != "refs/remotes/origin/dev"


def test_gate_landing_ref_falls_back_when_registry_absent(
        repo_with_dev, monkeypatch):
    """Fail-closed end to end: an ABSENT registry (there is no world directory
    to open) must leave the gate behaving exactly as it did before this change.
    A registry that is present and not UTF-8 is the next test: a different
    failure, and the one that used to raise."""
    monkeypatch.setenv("WORLD_PATH", "/nonexistent/definitely/not/here")
    uw = _load_by_path("uw_gate3", SCRIPTS / "gates" / "uncommitted_work.py")
    assert uw._repo_landing_ref(repo_with_dev) == uw._repo_default_ref(
        repo_with_dev)


def test_gate_landing_ref_falls_back_when_registry_undecodable(
        repo_with_dev, tmp_path, monkeypatch):
    """Fail-closed end to end for a registry that is PRESENT and not UTF-8
    (g-115-9795). The gate catches only what a git probe can raise, so before the
    shared parse caught UnicodeDecodeError this call raised. The repair belongs in
    _split_repo, not in a second `except` here: the sweep reads the same parse and
    has no `except` at all."""
    world = tmp_path / "world"
    monkeypatch.setenv("WORLD_PATH", str(world))
    uw = _load_by_path("uw_gate4", SCRIPTS / "gates" / "uncommitted_work.py")
    default = uw._repo_default_ref(repo_with_dev)
    assert default != "refs/remotes/origin/dev"  # the two outcomes differ
    # Control: decodable, the registry lists the repo and the gate lands on dev.
    _write_registry_bytes(world, _shaped_registry_bytes(b"ok"))
    assert uw._repo_landing_ref(repo_with_dev) == "refs/remotes/origin/dev"
    # The same table with bytes that are not UTF-8: the default ref, and no raise.
    _write_registry_bytes(world, _shaped_registry_bytes(_NOT_UTF8))
    assert uw._repo_landing_ref(repo_with_dev) == default


# ─── 6. a linked worktree is its main checkout; the world path is an argument ─
#  / . The registry is matched on a checkout's directory
# name, and a linked worktree's name is arbitrary, so every worktree of a split
# repo read origin/main while its main checkout read origin/dev. Separately the
# registry came ONLY from the WORLD_PATH env var although every production
# caller already holds the world dir.

DEV = "refs/remotes/origin/dev"


def _alpha_registry(root: Path, *names: str) -> Path:
    rows = [f"| `{n}` | YES |" for n in names]
    return _write_registry(root, "\n".join(
        ["## Split-Repo Registry", "| Repo | Split? |", "| --- | --- |", *rows]))


def _add_worktree(repo: Path, path: Path, branch: str) -> Path:
    r = _git(repo, "worktree", "add", "-q", str(path), "-b", branch)
    assert r.returncode == 0, r.stderr
    assert (path / ".git").is_file()  # the structural fact the gate tests
    return path


def test_gate_landing_ref_judges_a_linked_worktree_by_its_main_checkout(
        repo_with_dev, tmp_path, monkeypatch):
    _alpha_registry(tmp_path, "Alpha-App")
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    wt = _add_worktree(repo_with_dev, tmp_path / "wt-feature", "feature")
    uw = _load_by_path("uw_gate_wt", SCRIPTS / "gates" / "uncommitted_work.py")
    assert uw._repo_landing_ref(repo_with_dev) == DEV  # positive control
    assert uw._repo_landing_ref(wt) == DEV


def test_gate_landing_ref_worktree_of_an_unlisted_repo_keeps_the_default(
        repo_with_dev, tmp_path, monkeypatch):
    """The fix recognises the worktree's MAIN checkout, not 'any worktree'."""
    _alpha_registry(tmp_path, "Some-Other-Repo")
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    wt = _add_worktree(repo_with_dev, tmp_path / "wt-feature", "feature")
    uw = _load_by_path("uw_gate_wt2", SCRIPTS / "gates" / "uncommitted_work.py")
    got = uw._repo_landing_ref(wt)
    assert got == uw._repo_default_ref(wt)
    assert got != DEV


def test_gate_landing_ref_nested_directory_does_not_borrow_the_enclosing_repo(
        repo_with_dev, tmp_path, monkeypatch):
    """guard-5267: `git -C <dir>` searches ANCESTORS, so a plain directory
    inside a split repo must not inherit that repo's name. Only a checkout
    whose `.git` is a FILE is resolved through git."""
    _alpha_registry(tmp_path, "Alpha-App")
    monkeypatch.setenv("WORLD_PATH", str(tmp_path))
    nested = repo_with_dev / "build" / "out"
    nested.mkdir(parents=True)
    assert not (nested / ".git").exists()
    uw = _load_by_path("uw_gate_wt3", SCRIPTS / "gates" / "uncommitted_work.py")
    assert uw._repo_landing_ref(nested) != DEV


def test_gate_landing_ref_reads_the_registry_from_the_world_dir_it_is_given(
        repo_with_dev, tmp_path, monkeypatch):
    world = tmp_path / "world"
    _alpha_registry(world, "Alpha-App")
    monkeypatch.delenv("WORLD_PATH", raising=False)
    uw = _load_by_path("uw_gate_wd", SCRIPTS / "gates" / "uncommitted_work.py")
    default = uw._repo_default_ref(repo_with_dev)
    # No env and no world dir: the registry is unreadable, so fail closed.
    assert uw._repo_landing_ref(repo_with_dev) == default
    # The same call handing the world dir over, the env still unset.
    assert uw._repo_landing_ref(repo_with_dev, world_dir=world) == DEV
    # Explicit means explicit: an env naming a DIFFERENT registry does not win...
    other = tmp_path / "other-world"
    _alpha_registry(other, "Some-Other-Repo")
    monkeypatch.setenv("WORLD_PATH", str(other))
    assert uw._repo_landing_ref(repo_with_dev, world_dir=world) == DEV
    # ...and an unreadable world dir fails closed instead of falling back to
    # an env that WOULD have listed the repo.
    monkeypatch.setenv("WORLD_PATH", str(world))
    assert uw._repo_landing_ref(
        repo_with_dev, world_dir=tmp_path / "missing") == default
