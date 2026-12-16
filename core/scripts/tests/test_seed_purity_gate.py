"""seed-purity-gate.py: a plant may not leave MORE domain vocabulary in the seed than the
destination's HEAD already holds.

Every term in this file is synthetic. The file ships in the seed and the real gate counts it, so
a real blocklist term typed here would itself be a new mention at the next plant. The one
production-shaped test reads its term from the source blocklist at run time for that reason.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (never a bare "bash")

GATE_PY = CORE_SCRIPTS / "seed-purity-gate.py"
GATE_SH = CORE_SCRIPTS / "seed-purity-gate.sh"
TRANSPLANT_SH = CORE_SCRIPTS / "seed-transplant.sh"
PLANT_MARKER = "core/scripts/seed-transplant.sh"
EXEMPT_TOKEN = "domain-leak" + "-exempt:"      # assembled, so this file carries no marker itself

BLOCKLIST = """\
# synthetic vocabulary
Widgetron
Acme-World
Acme-Depot
Yield
grain silo
Gizmobase
# seed-purity-gate: keep-case Gizmobase
"""
REGISTRY = {
    "local.yaml": "environment_id: local\nbackend: local\n",
    "acme-mind.yaml": "environment_id: acme-mind\nbackend: local\npublic_name: true\n",
    "hush-mind.yaml": "environment_id: hush-mind\nbackend: local\n",
}


def _git(repo, *args, check=True):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check)


def _write(root: Path, rel: str, body) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    # bytes as given: write_text would turn each "\n" into "\r\n" on Windows, so a test's line endings
    # would not be the ones it wrote
    p.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))


def _remove(path: Path) -> None:
    """Delete a file or a tree. Git writes its objects read-only, which Windows will not delete."""
    for p in [path, *path.rglob("*")] if path.is_dir() else [path]:
        os.chmod(p, os.stat(p).st_mode | stat.S_IWRITE)
    shutil.rmtree(path) if path.is_dir() else path.unlink()


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    for name, body in REGISTRY.items():
        _write(root, f"core/config/environments/{name}", body)
    _write(root, "core/config/domain-term-blocklist.txt", BLOCKLIST)
    return root


def _repo(path: Path, files: dict, *, planted: bool = True, commit: bool = True) -> Path:
    """A destination repository whose HEAD holds FILES, plus the plant marker unless planted=False."""
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "purity-test@example.invalid")
    _git(path, "config", "user.name", "purity-test")
    files = dict(files)
    if planted:
        files.setdefault(PLANT_MARKER, "#!/bin/sh\n")
    for rel, body in files.items():
        _write(path, rel, body)
    if commit:
        _git(path, "add", "-A")
        _git(path, "commit", "-q", "--no-verify", "-m", "baseline")
    return path


def _gate(tree: Path, source: Path, *, wrapper: bool = False, gate_mode: bool = False, baseline: str = None,
          timeout: float = None):
    extra = ["--baseline", baseline] if baseline else []
    if wrapper:
        cmd = bash_cmd(GATE_SH, *(["--gate"] if gate_mode else []), tree.as_posix(), "--source", source.as_posix(),
                       *extra)
    else:
        cmd = [sys.executable, str(GATE_PY), str(tree), "--source", str(source), *extra]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout + r.stderr


def _gate_module():
    """The gate loaded in this process, for the failures only a monkeypatch can stage (tests run
    as root on some boxes, where a chmod denies nothing)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("seed_purity_gate_under_test", GATE_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _add_terms(source: Path, *lines: str) -> None:
    p = source / "core/config/domain-term-blocklist.txt"
    p.write_text(p.read_text(encoding="utf-8") + "".join(f"{t}\n" for t in lines), encoding="utf-8")


# ---------------------------------------------------------------- the ratchet
def test_unchanged_tree_passes(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"docs/a.md": "Widgetron and Widgetron\n"})
    rc, out = _gate(dest, source)
    assert rc == 0, out
    assert "PASS: no domain term grew" in out
    assert "Widgetron" in out and "+0" in out


def test_a_new_mention_blocks_and_names_the_file(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"docs/a.md": "Widgetron\n"})
    _write(dest, "docs/a.md", "Widgetron\nWidgetron again\n")
    rc, out = _gate(dest, source)
    assert rc == 3, out
    assert "BLOCKED: 1 term(s) grew" in out
    assert "Widgetron (1 -> 2):" in out
    assert "docs/a.md  1 -> 2 (+1)" in out


def test_a_new_mention_paid_for_by_a_removal_passes(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "Widgetron\n", "b.md": "Widgetron\n"})
    _write(dest, "a.md", "Widgetron Widgetron\n")
    _write(dest, "b.md", "gone\n")
    rc, out = _gate(dest, source)
    assert rc == 0, out


def test_a_renamed_file_is_counted_once(tmp_path, source):
    """A pure rename, with nothing else changed: a gate that counted the file at both its old
    path (still in the index) and its new one (untracked) would see 1 -> 2 and refuse it. Kept
    apart from the deletion test, whose drop in the total would hide that double count."""
    dest = _repo(tmp_path / "dest", {"old/a.md": "Widgetron\n"})
    (dest / "new").mkdir()
    os.replace(dest / "old" / "a.md", dest / "new" / "a.md")    # untracked at its new path
    rc, out = _gate(dest, source)
    assert rc == 0, out
    assert "Widgetron" in out and "+0" in out, out


def test_a_deleted_file_passes(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "Widgetron\n", "b.md": "Widgetron\n"})
    (dest / "b.md").unlink()                                     # still listed by the index
    rc, out = _gate(dest, source)
    assert rc == 0, out
    assert "Widgetron" in out and "-1" in out, out


def test_baseline_option_compares_with_the_named_commit(tmp_path, source):
    """promote-to-upstream --pr names the commit its branch forked from: a commit that reached
    the branch without a plant must count as growth, not as backlog."""
    dest = _repo(tmp_path / "dest", {"a.md": "Widgetron\n"})
    fork = _git(dest, "rev-parse", "HEAD").stdout.strip()
    _write(dest, "a.md", "Widgetron Widgetron\n")
    _git(dest, "commit", "-q", "--no-verify", "-am", "a commit no plant made")
    rc, out = _gate(dest, source)
    assert rc == 0, out                       # against HEAD, the hand commit is tolerated backlog
    rc, out = _gate(dest, source, baseline=fork)
    assert rc == 3 and "Widgetron (1 -> 2):" in out, out
    assert f"against the baseline {fork[:12]}" in out
    rc, out = _gate(dest, source, baseline="no-such-rev")
    assert rc == 4 and "names no commit" in out, out


def test_the_baseline_does_not_count_the_vocabulary_files_either(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"core/config/domain-term-blocklist.txt": "Widgetron\n", "a.md": "x\n"})
    _write(dest, "a.md", "Widgetron\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "Widgetron (0 -> 1):" in out, out


def test_a_submodule_entry_in_the_baseline_is_not_read_as_a_blob(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "Widgetron\n"})
    _git(dest, "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},vendored")
    _git(dest, "commit", "-q", "--no-verify", "-m", "a submodule entry")
    rc, out = _gate(dest, source)
    assert rc == 0, out


def test_an_embedded_repository_is_not_read_as_a_file(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _repo(dest / "inner", {"notes.md": "Widgetron\n"}, planted=False)
    rc, out = _gate(dest, source)
    assert rc == 0, out                       # `git add -A` stages it as a submodule entry, not its files


# ---------------------------------------------------------------- what counts
def test_public_deployment_name_counts_in_any_case(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "see acme-mind\n"})
    _write(dest, "a.md", "see acme-mind\nand ACME-MIND\n")
    rc, out = _gate(dest, source)
    assert rc == 3, out
    assert "acme-mind (1 -> 2):" in out


def test_brand_stem_counts_inside_longer_tokens(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.py": "x = 1\n"})
    _write(dest, "a.py", "ACMEWIDGET_TOKEN = 1\n")
    rc, out = _gate(dest, source)
    assert rc == 3, out
    assert "1 brand stem(s)" in out
    assert "acme (0 -> 1):" in out


def test_shared_prefix_is_no_stem_without_a_public_name_it_opens(tmp_path, source):
    (source / "core/config/environments/acme-mind.yaml").unlink()
    dest = _repo(tmp_path / "dest", {"a.py": "x = 1\n"})
    _write(dest, "a.py", "ACMEWIDGET_TOKEN = 1\n")
    rc, out = _gate(dest, source)
    assert rc == 0, out
    assert "0 brand stem(s)" in out


def test_a_prefix_only_one_static_term_carries_is_no_stem(tmp_path, source):
    _add_terms(source, "Solo-World")
    _write(source, "core/config/environments/solo-mind.yaml",
           "environment_id: solo-mind\nbackend: local\npublic_name: true\n")
    dest = _repo(tmp_path / "dest", {"a.py": "x = 1\n"})
    _write(dest, "a.py", "SOLOWIDGET_TOKEN = 1\n")
    rc, out = _gate(dest, source)
    assert rc == 0 and "1 brand stem(s)" in out, out


def test_the_bare_brand_in_the_blocklist_does_not_narrow_the_stem(tmp_path, source):
    _add_terms(source, "Acme")
    dest = _repo(tmp_path / "dest", {"a.py": "x = 1\n"})
    _write(dest, "a.py", "ACMEWIDGET_TOKEN = 1\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "acme (0 -> 1):" in out, out


def test_a_public_name_only_the_destination_declares_counts(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"core/config/environments/zeta-mind.yaml":
                                     "environment_id: zeta-mind\nbackend: local\npublic_name: true\n",
                                     "a.md": "x\n"})
    _write(dest, "a.md", "zeta-mind\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "zeta-mind (" in out and "a.md  0 -> 1 (+1)" in out, out


def test_an_environment_id_unlike_its_file_name_counts_too(tmp_path, source):
    _write(source, "core/config/environments/beta-mind.yaml",
           "environment_id: beta-prod\nbackend: local\npublic_name: true\n")
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", "beta-prod\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "beta-prod (0 -> 1):" in out, out


def test_whole_word_terms_need_a_boundary(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", "Widgetrons WidgetronX xWidgetron Widgetron_v2 Widgetron2 2Widgetron grain-silo\n")
    rc, out = _gate(dest, source)
    assert rc == 0, out


def test_a_capitalized_non_ascii_term_matches_as_spelled(tmp_path, source):
    _add_terms(source, "ÉCLAIRON")
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", "the ÉCLAIRON and the Éclairon\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "ÉCLAIRON (0 -> 2):" in out, out


def test_a_byte_order_mark_does_not_hide_the_first_term(tmp_path, source):
    p = source / "core/config/domain-term-blocklist.txt"
    p.write_bytes(b"\xef\xbb\xbfBomterm\n" + p.read_bytes())
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", "Bomterm\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "Bomterm (0 -> 1):" in out, out


def test_multi_word_term_counts(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", "the Grain Silo\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "grain silo (0 -> 1):" in out, out


@pytest.mark.parametrize("gap", ["\n", "  ", "\t", "\r\n", "\u00a0", " \n  "],
                         ids=["line-break", "two-spaces", "tab", "crlf", "nbsp", "wrapped-indent"])
def test_multi_word_term_counts_across_any_run_of_whitespace(tmp_path, source, gap):
    """Hard-wrapped markdown splits a multi-word term across a line break; it still ships."""
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", f"a Grain{gap}silo here\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "grain silo (0 -> 1):" in out, out


@pytest.mark.parametrize("text", [
    "a Grain\u2002silo", "a Grain\u2009silo", "a Grain\u202fsilo", "a Grain\u3000silo",
    "a Grain\u200bsilo", "a Grain\ufeffsilo", "a Grain&nbsp;silo", "a Grain&#160;silo",
    "a Grain-\nsilo", "# a Grain\n# silo", "> a Grain\n> silo", "> > a Grain\n> > silo",
    "// a Grain\n// silo", " * a Grain\n * silo", "-- a Grain\n-- silo", "a **Grain** silo",
    "a Grain **silo**", "a `Grain silo`", "a Grain  \n   silo", "a Grain\rsilo", "a Grain\r\r\nsilo",
], ids=["en-space", "thin-space", "narrow-nbsp", "ideographic-space", "zero-width-space", "zero-width-nbsp",
        "nbsp-entity", "nbsp-numeric-entity", "hyphen-wrap", "hash-comment-wrap", "blockquote-wrap",
        "nested-blockquote-wrap", "slash-comment-wrap", "star-comment-wrap", "dash-comment-wrap",
        "bold-first-word", "bold-second-word", "code-span", "trailing-spaces-wrap", "bare-cr",
        "cr-before-crlf"])
def test_multi_word_term_counts_across_what_renders_as_one_space(tmp_path, source, text):
    """Unicode spaces, an HTML space entity, a hyphen at a line's end, a wrap inside a comment or a
    quote, and emphasis around a word all still render the term as two words side by side."""
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", text + " here\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "grain silo (0 -> 1):" in out, out


@pytest.mark.parametrize("text", [
    "grain\n\nsilo", "grain\n  \nsilo", "# grain\n#\n# silo", "> grain\n>\n> silo", "grain-silo",
    "grain_silo", "grain\u200b\n\nsilo", "grain\r\rsilo", "grain\r\n\r\nsilo",
], ids=["blank-line", "blank-line-with-spaces", "blank-comment-line", "blank-quote-line", "hyphen-no-wrap",
        "underscore", "zero-width-then-blank-line", "bare-cr-blank-line", "crlf-blank-line"])
def test_two_words_in_different_paragraphs_are_not_the_term(tmp_path, source, text):
    """A blank line ends a paragraph: words on either side of one are not the phrase, so a plant
    that adds them must not be blocked."""
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", text + "\n")
    rc, out = _gate(dest, source)
    assert rc == 0, out


def test_a_long_run_of_spaces_after_a_word_does_not_stall_the_gate(tmp_path, source):
    """The gap between a term's words must split a run of spaces one way only: an ambiguous gap
    backtracks quadratically, and one padded file would hang the plant with no verdict."""
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", "grain" + " " * 100_000 + "x\n" + "grain\n" + "*" * 100_000 + "x\n")
    rc, out = _gate(dest, source, timeout=60)
    assert rc == 0, out


def test_multi_word_term_still_needs_its_words_whole(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", "grainsilo, grain\n\nsiloed, migrain silo\n")
    rc, out = _gate(dest, source)
    assert rc == 0, out


def test_keyword_spelled_term_keeps_its_case(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.py": "def f():\n    return 1\n"})
    _write(dest, "a.py", "def f():\n    yield 1\n")
    rc, out = _gate(dest, source)
    assert rc == 0, out                     # the lowercase spelling is ordinary code
    _write(dest, "a.py", "def f():\n    yield 1\n# Yield, the product\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "Yield (0 -> 1):" in out, out


def test_keep_case_term_counts_only_as_spelled(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.py": "x = 1\n"})
    _write(dest, "a.py", 'x = client("gizmobase")\n')
    rc, out = _gate(dest, source)
    assert rc == 0, out                     # the lowercase spelling is the code's own identifier
    _write(dest, "a.py", 'x = client("gizmobase")\n# Gizmobase, the product\n')
    rc, out = _gate(dest, source)
    assert rc == 3 and "Gizmobase (0 -> 1):" in out, out


def test_exemption_marker_does_not_hide_a_file(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.sh": f"#!/bin/sh\n# {EXEMPT_TOKEN} fixture\n"})
    _write(dest, "a.sh", f"#!/bin/sh\n# {EXEMPT_TOKEN} fixture\necho Widgetron\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "a.sh  0 -> 1 (+1)" in out, out


def test_every_file_type_counts(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"README": "x\n"})
    _write(dest, "data.json", '{"k": "Widgetron"}\n')
    _write(dest, ".gitattributes", "*.md merge=Widgetron\n")
    _write(dest, "NOEXT", "Widgetron\n")
    rc, out = _gate(dest, source)
    assert rc == 3, out
    for rel in ("data.json", ".gitattributes", "NOEXT"):
        assert f"{rel}  0 -> 1 (+1)" in out, out


def test_files_holding_a_nul_byte_are_read_both_ways(tmp_path, source):
    """No binary skip: a NUL byte made a file look binary to the first version of this gate, and
    a UTF-16 text file holds one in every ASCII character."""
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "blob.bin", b"\x00\x01Widgetron\x00")
    _write(dest, "notes-le.txt", "Widgetron\n".encode("utf-16-le"))
    _write(dest, "notes-be.txt", "﻿Widgetron\n".encode("utf-16-be"))
    rc, out = _gate(dest, source)
    assert rc == 3, out
    for rel in ("blob.bin", "notes-le.txt", "notes-be.txt"):
        assert f"{rel}  0 -> 1 (+1)" in out, out
    assert "3 holding a NUL byte also read as UTF-16" in out


def test_a_file_name_counts_as_well_as_its_text(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "widgetron-docs/guide.md", "no mention in the text\n")
    rc, out = _gate(dest, source)
    assert rc == 3 and "widgetron-docs/guide.md  0 -> 1 (+1)" in out, out


def test_vocabulary_files_are_not_counted(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"core/config/domain-term-blocklist.txt": "x\n",
                                     "core/config/seed-manifest.yaml": "x: 1\n"})
    _write(dest, "core/config/domain-term-blocklist.txt", "Widgetron\nYield\n")
    _write(dest, "core/config/seed-manifest.yaml", "words: [Widgetron, acme-mind]\n")
    rc, out = _gate(dest, source)
    assert rc == 0, out


def test_ignored_files_do_not_count_and_untracked_ones_do(tmp_path, source):
    dest = _repo(tmp_path / "dest", {".gitignore": "scratch/\n"})
    _write(dest, "scratch/notes.md", "Widgetron\n")
    rc, out = _gate(dest, source)
    assert rc == 0, out
    _write(dest, "notes.md", "Widgetron\n")         # `git add -A` would stage this one
    rc, out = _gate(dest, source)
    assert rc == 3 and "notes.md  0 -> 1 (+1)" in out, out


def test_symlink_counts_its_target_text(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    try:
        os.symlink("Widgetron/target", dest / "link")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this box")
    rc, out = _gate(dest, source)
    assert rc == 3 and "link  0 -> 1 (+1)" in out, out


def test_a_public_name_only_the_baseline_declares_still_counts(tmp_path, source):
    """A plant that deletes the registry entry for a name only the destination declared must not
    stop that name being counted on both sides: the baseline's registry is read too."""
    dest = _repo(tmp_path / "dest", {
        "core/config/environments/dest-only.yaml": "environment_id: dest-only\npublic_name: true\n",
        "a.md": "dest-only\n"})
    (dest / "core/config/environments/dest-only.yaml").unlink()
    _write(dest, "a.md", "dest-only\n" * 40)
    rc, out = _gate(dest, source)
    assert rc == 3 and "dest-only (3 -> 40):" in out, out


def test_a_public_name_deleted_before_the_baseline_still_counts(tmp_path, source):
    """Deleting the entry in an ordinary commit before the plant must not stop its name being
    counted: every version of the baseline's registry history is read, not only its last tree."""
    dest = _repo(tmp_path / "dest", {
        "core/config/environments/dest-only.yaml": "environment_id: dest-only\npublic_name: true\n",
        "a.md": "dest-only\n"})
    _git(dest, "rm", "-q", "core/config/environments/dest-only.yaml")
    _git(dest, "commit", "-q", "--no-verify", "-m", "an ordinary commit drops the entry")
    _write(dest, "a.md", "dest-only\n" * 40)
    rc, out = _gate(dest, source)
    assert rc == 3 and "dest-only (1 -> 40):" in out, out


def test_a_name_made_private_before_the_baseline_still_counts(tmp_path, source):
    """Flipping public_name off, then deleting the entry, still leaves the public version in the
    history, so the name still counts."""
    entry = "core/config/environments/dest-only.yaml"
    dest = _repo(tmp_path / "dest", {entry: "environment_id: dest-only\npublic_name: true\n", "a.md": "dest-only\n"})
    _write(dest, entry, "environment_id: dest-only\n")
    _git(dest, "commit", "-qa", "--no-verify", "-m", "made private")
    _git(dest, "rm", "-q", entry)
    _git(dest, "commit", "-q", "--no-verify", "-m", "dropped")
    _write(dest, "a.md", "dest-only\n" * 40)
    rc, out = _gate(dest, source)
    assert rc == 3 and "dest-only (1 -> 40):" in out, out


def test_a_shallow_destination_cannot_show_its_registry_history_so_could_not_run(tmp_path, source):
    origin = _repo(tmp_path / "origin", {
        "core/config/environments/dest-only.yaml": "environment_id: dest-only\npublic_name: true\n",
        "a.md": "dest-only\n"})
    _git(origin, "rm", "-q", "core/config/environments/dest-only.yaml")
    _git(origin, "commit", "-q", "--no-verify", "-m", "dropped")
    dest = tmp_path / "dest"
    subprocess.run(["git", "clone", "-q", "--depth", "1", origin.resolve().as_uri(), str(dest)],
                   check=True, capture_output=True)
    _write(dest, "a.md", "dest-only\n" * 40)
    rc, out = _gate(dest, source)
    assert rc == 4 and "shallow" in out, out


def test_an_unreadable_baseline_registry_entry_could_not_run(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"core/config/environments/bad.yaml": "{not: [yaml\n", "a.md": "x\n"})
    (dest / "core/config/environments/bad.yaml").unlink()
    rc, out = _gate(dest, source)
    assert rc == 4 and "baseline registry entry bad.yaml is unreadable" in out, out


@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
def test_an_entry_git_add_will_not_restage_counts_from_the_index(tmp_path, source, flag):
    """`git add -A` stages neither the deletion nor an edit of a skip-worktree (sparse checkout)
    or assume-unchanged entry, so the commit keeps the index's copy: that copy is what ships."""
    dest = _repo(tmp_path / "dest", {"gone.md": "Widgetron\n" * 30, "kept.md": "Widgetron\n", "a.md": "x\n"})
    _write(dest, "a.md", "Widgetron\n" * 30)                   # 30 new mentions...
    _git(dest, "update-index", flag, "gone.md", "kept.md")
    (dest / "gone.md").unlink()                                  # ...paid for by a removal git will not stage
    _write(dest, "kept.md", "edited away\n")                    # ...and an edit git will not stage either
    rc, out = _gate(dest, source)
    assert rc == 3 and "Widgetron (31 -> 61):" in out, out


def test_protected_registry_name_is_left_to_the_confidentiality_scan(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "a.md", "hush-mind hush-mind\n")
    rc, out = _gate(dest, source)
    assert rc == 0, out
    assert "hush-mind" not in out, "a protected (non-public) name must never be printed"


# ---------------------------------------------------------------- no baseline
def test_no_commit_yet_has_no_baseline(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "Widgetron\n"}, commit=False)
    rc, out = _gate(dest, source)
    assert rc == 0, out
    assert "PASS (NO BASELINE): the destination has no commit yet" in out


def test_head_that_never_received_a_plant_has_no_baseline(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"README.md": "hello\n"}, planted=False)
    _write(dest, "a.md", "Widgetron\n")
    rc, out = _gate(dest, source)
    assert rc == 0, out
    assert "PASS (NO BASELINE)" in out and "never received a plant" in out


def test_a_head_that_lost_the_plant_marker_is_still_a_baseline(tmp_path, source):
    """A destination planted before keeps its baseline when HEAD alone lacks the marker (a hand
    removal, or a rename of the plant engine): the history shows it was planted."""
    dest = _repo(tmp_path / "dest", {"a.md": "Widgetron\n"})
    _git(dest, "rm", "-q", PLANT_MARKER)
    _git(dest, "commit", "-q", "--no-verify", "-m", "the marker removed by hand")
    _write(dest, "a.md", "Widgetron\n" * 50)
    rc, out = _gate(dest, source)
    assert rc == 3 and "Widgetron (1 -> 50):" in out, out
    assert "NO BASELINE" not in out


def test_a_baseline_rev_that_lost_the_plant_marker_is_still_a_baseline(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "Widgetron\n"})
    _git(dest, "rm", "-q", PLANT_MARKER)
    _git(dest, "commit", "-q", "--no-verify", "-m", "the marker removed by hand")
    base = _git(dest, "rev-parse", "HEAD").stdout.strip()
    _write(dest, PLANT_MARKER, "#!/bin/sh\n")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "--no-verify", "-m", "the marker back")
    _write(dest, "a.md", "Widgetron\n" * 50)
    rc, out = _gate(dest, source, baseline=base)
    assert rc == 3 and "Widgetron (1 -> 50):" in out, out


def test_a_shallow_destination_that_cannot_prove_it_was_never_planted_could_not_run(tmp_path, source):
    """With the history cut, a HEAD without the marker cannot tell "never planted" from "planted,
    then lost the marker", and only the first may pass."""
    origin = _repo(tmp_path / "origin", {"a.md": "Widgetron\n"})
    _git(origin, "rm", "-q", PLANT_MARKER)
    _git(origin, "commit", "-q", "--no-verify", "-m", "the marker removed by hand")
    dest = tmp_path / "dest"
    subprocess.run(["git", "clone", "-q", "--depth", "1", origin.resolve().as_uri(), str(dest)],
                   check=True, capture_output=True)
    _write(dest, "a.md", "Widgetron\n" * 50)
    rc, out = _gate(dest, source)
    assert rc == 4 and "shallow" in out, out


# ---------------------------------------------------------------- could not run
def _break_blocklist_missing(source, dest):
    (source / "core/config/domain-term-blocklist.txt").unlink()


def _break_blocklist_empty(source, dest):
    (source / "core/config/domain-term-blocklist.txt").write_text("# nothing\n\n", encoding="utf-8")


def _break_keep_case_unlisted(source, dest):
    p = source / "core/config/domain-term-blocklist.txt"
    p.write_text(p.read_text(encoding="utf-8") + "# seed-purity-gate: keep-case Unlisted\n", encoding="utf-8")


def _break_registry_entry(source, dest):
    (source / "core/config/environments/acme-mind.yaml").write_text("a: [unclosed\n", encoding="utf-8")


def _break_registry_missing(source, dest):
    shutil.rmtree(source / "core/config/environments")


def _break_not_a_repo(source, dest):
    _remove(dest / ".git")


@pytest.mark.parametrize("breaker, said", [
    (_break_blocklist_missing, "blocklist unreadable"),
    (_break_blocklist_empty, "names no term"),
    (_break_keep_case_unlisted, "does not list: Unlisted"),
    (_break_registry_entry, "is unreadable"),
    (_break_registry_missing, "registry directory not found"),
    (_break_not_a_repo, "not a git repository root"),
])
def test_unknown_verdicts_could_not_run(tmp_path, source, breaker, said):
    dest = _repo(tmp_path / "dest", {"a.md": "Widgetron\n"})
    breaker(source, dest)
    rc, out = _gate(dest, source)
    assert rc == 4, out
    assert "COULD-NOT-RUN" in out and said in out, out


def test_a_tree_with_no_file_could_not_run(tmp_path, source):
    dest = _repo(tmp_path / "dest", {})
    (dest / PLANT_MARKER).unlink()                  # still listed by the index, gone from the tree
    rc, out = _gate(dest, source)
    assert rc == 4 and "read nothing" in out, out


def test_an_unreadable_baseline_blob_could_not_run(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "Widgetron\n"})
    sha = _git(dest, "rev-parse", "HEAD:a.md").stdout.strip()
    _remove(dest / ".git" / "objects" / sha[:2] / sha[2:])
    rc, out = _gate(dest, source)
    assert rc == 4 and "could not be read" in out, out


def test_a_registry_that_cannot_be_listed_could_not_run(tmp_path, source, monkeypatch, capsys):
    gate = _gate_module()
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    real_listdir = os.listdir

    def listdir(p):
        if Path(p).name == "environments":
            raise PermissionError(13, "Permission denied", str(p))
        return real_listdir(p)

    monkeypatch.setattr(gate.os, "listdir", listdir)
    rc = gate.main([str(dest), "--source", str(source)])
    assert rc == 4 and "cannot be listed" in capsys.readouterr().err


def test_an_unreadable_planted_file_could_not_run(tmp_path, source, monkeypatch, capsys):
    gate = _gate_module()
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    real_read_bytes = Path.read_bytes

    def read_bytes(self):
        if self.name == "a.md":
            raise PermissionError(13, "Permission denied", str(self))
        return real_read_bytes(self)

    monkeypatch.setattr(gate.Path, "read_bytes", read_bytes)
    rc = gate.main([str(dest), "--source", str(source)])
    assert rc == 4 and "cannot read a.md" in capsys.readouterr().err


def test_a_report_the_console_cannot_encode_still_gives_the_verdict(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "x\n"})
    _write(dest, "naïve-notes.md", "Widgetron\n")
    r = subprocess.run([sys.executable, str(GATE_PY), str(dest), "--source", str(source)],
                       capture_output=True, text=True, env={**os.environ, "PYTHONIOENCODING": "ascii"})
    assert r.returncode == 3, r.stdout + r.stderr
    assert "na\\xefve-notes.md  0 -> 1 (+1)" in r.stdout, r.stdout


# ---------------------------------------------------------------- the wrapper
def test_wrapper_maps_codes_only_in_gate_mode(tmp_path, source):
    dest = _repo(tmp_path / "dest", {"a.md": "Widgetron\n"})
    assert _gate(dest, source, wrapper=True, gate_mode=True)[0] == 0
    _write(dest, "a.md", "Widgetron Widgetron\n")
    assert _gate(dest, source, wrapper=True)[0] == 3
    assert _gate(dest, source, wrapper=True, gate_mode=True)[0] == 14
    (source / "core/config/domain-term-blocklist.txt").unlink()
    assert _gate(dest, source, wrapper=True)[0] == 4
    assert _gate(dest, source, wrapper=True, gate_mode=True)[0] == 15
    usage = subprocess.run(bash_cmd(GATE_SH, "--gate"), capture_output=True, text=True)
    assert usage.returncode == 15, "a usage error must refuse in gate mode, never pass"


# ---------------------------------------------------------------- production shape
def _first_real_term() -> str:
    """A term from the REAL source blocklist, read now rather than typed here (module docstring)."""
    import keyword
    for line in (PROJECT_ROOT / "core/config/domain-term-blocklist.txt").read_text(encoding="utf-8").splitlines():
        t = line.strip()
        if t and not t.startswith("#") and not keyword.iskeyword(t.lower()):
            return t
    pytest.skip("the source blocklist names no term")


def _plant(dest: Path, manifest: Path, *extra: str):
    return subprocess.run(
        bash_cmd(TRANSPLANT_SH, dest.as_posix(), "--force", "--commit", "--no-backup",
                 "--manifest", manifest.as_posix(), "--skip-preflight",
                 "test fixture: source publishability is orthogonal to the purity gate under test", *extra),
        capture_output=True, text=True)


def _first_plant(tmp_path: Path) -> tuple:
    """A destination whose HEAD holds one real plant, and the manifest that made it. The plant
    hardcodes --source "$PROJECT_ROOT", so the terms are the real ones. Growth goes into agents/,
    a path the plant preserves (its orphan sweep archives and deletes every other unmanifested
    file) and `git add -A` stages, so it is the only thing that grows."""
    dest = tmp_path / "dest"
    dest.mkdir()
    _git(dest, "init", "-q")
    _git(dest, "config", "user.email", "purity-test@example.invalid")
    _git(dest, "config", "user.name", "purity-test")
    _write(dest, ".gitignore", ".seed-backup-*/\n")      # as at the staging repo
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "--no-verify", "-m", "pre-existing head")
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "include:\n"
        "  - path: .claude/rules/first-principles.md\n    type: file\n"
        "  - path: core/scripts/check-prerequisites.sh\n    type: file\n"
        f"  - path: {PLANT_MARKER}\n    type: file\n"
        "transformations: []\n", encoding="utf-8")

    first = _plant(dest, manifest)
    assert first.returncode == 0, (first.stdout + first.stderr)[-3000:]
    assert "never received a plant" in first.stdout + first.stderr
    return dest, manifest


def test_plant_refuses_a_new_mention_and_stages_nothing(tmp_path):
    """seed-transplant.sh Step 12.45, as promote-to-upstream reaches it."""
    dest, manifest = _first_plant(tmp_path)
    head = _git(dest, "rev-parse", "HEAD").stdout.strip()
    _write(dest, "agents/fixture-notes.md", f"mentions {_first_real_term()}\n")
    second = _plant(dest, manifest)
    out = second.stdout + second.stderr
    assert second.returncode == 14, out[-3000:]
    assert "seed-purity-gate BLOCKED" in out
    assert "agents/fixture-notes.md  0 -> 1 (+1)" in out, out[-3000:]
    assert _git(dest, "rev-parse", "HEAD").stdout.strip() == head, "a refused plant must not commit"
    assert _git(dest, "diff", "--cached", "--quiet", check=False).returncode == 0, \
        "a refused plant must leave nothing staged"


def test_plant_is_held_to_the_purity_baseline_it_is_given(tmp_path):
    """--purity-baseline, as promote-to-upstream --pr passes it: a mention committed without a
    plant passes against HEAD and is refused against the commit that predates it."""
    dest, manifest = _first_plant(tmp_path)
    base = _git(dest, "rev-parse", "HEAD").stdout.strip()
    _write(dest, "agents/fixture-notes.md", f"mentions {_first_real_term()}\n")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "--no-verify", "-m", "a commit no plant made")
    against_head = _plant(dest, manifest)
    assert against_head.returncode == 0, (against_head.stdout + against_head.stderr)[-3000:]
    head = _git(dest, "rev-parse", "HEAD").stdout.strip()
    held = _plant(dest, manifest, "--purity-baseline", base)
    out = held.stdout + held.stderr
    assert held.returncode == 14, out[-3000:]
    assert "agents/fixture-notes.md  0 -> 1 (+1)" in out, out[-3000:]
    assert _git(dest, "rev-parse", "HEAD").stdout.strip() == head, "a refused plant must not commit"
