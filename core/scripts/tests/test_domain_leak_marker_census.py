"""Pins core/scripts/_domain_leak_marker_census.py ( outcome 1).

The population is built in a throwaway git repo, so each test states exactly what
is tracked, what is only on disk, and what sits outside the scope roots. The
marker token is only ever imported, never typed, so this file claims nothing and
mentions nothing under the predicate it tests.

THE VOID TESTS ARE THE LOAD-BEARING ONES. A census that cannot read its
population has to say so: a bare zero would read as "no opt-outs left", the best
possible number, and a ratchet seeded from it would pin the floor under every
honest reading that follows.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _domain_leak_marker_census as mc  # noqa: E402
from _domain_leak_marker import MARKER_TOKEN  # noqa: E402

CENSUS_PY = SCRIPTS / "_domain_leak_marker_census.py"


def _git(root, *args):
    # hooksPath is pinned off so a global hook setting can never run inside a fixture repo.
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True)


def _repo(tmp_path, tracked, untracked=None, commit=False):
    """A git repo holding `tracked` (staged) and `untracked` (on disk only)."""
    _git(tmp_path, "init", "-q")
    for group, files in ((True, tracked), (False, untracked or {})):
        for rel, text in files.items():
            path = tmp_path / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        if group:
            _git(tmp_path, "add", "-A")
    if commit:
        _git(tmp_path, "commit", "-q", "-m", "fixture")
    return tmp_path


def _claim(prefix="# ", why=" functional regex"):
    return prefix + MARKER_TOKEN + why + "\n"


def test_counts_only_comment_opening_markers_inside_tracked_scope(tmp_path):
    root = _repo(
        tmp_path,
        tracked={
            "core/scripts/a.py": "import re\n" + _claim(),
            "core/config/b.md": "# Title\n\n<!-- " + MARKER_TOKEN + " a worked example -->\n",
            ".claude/skills/x/SKILL.md": "---\nname: x\n" + _claim("# ", " front matter rationale") + "---\n",
            "core/scripts/mention.py": 'print("' + MARKER_TOKEN + '")\nprose about the ' + MARKER_TOKEN + " marker\n",
            "docs/outside.py": _claim(),
            "core/scripts/plain.py": "x = 1\n",
        },
        untracked={"core/scripts/scratch.py": _claim()},
    )
    c = mc.census(root)
    assert c["marked_files"] == 3, "tracked in-scope claims only: a.py, b.md, SKILL.md"
    assert c["marker_lines"] == 3
    assert c["mention_only_files"] == 1, "a prose or quoted mention claims nothing and is reported apart"
    assert c["empty_rationale"] == 0
    assert c["scope_files"] == 5, "five tracked files under the scope roots; docs/ is outside"
    assert c["by_dir"] == {".claude/skills/x": 1, "core/config": 1, "core/scripts": 1}
    paths = {e["path"] for e in c["files"]}
    assert paths == {"core/scripts/a.py", "core/config/b.md", ".claude/skills/x/SKILL.md"}
    by_path = {e["path"]: e["lines"] for e in c["files"]}
    assert by_path["core/scripts/a.py"] == [{"line": 2, "rationale": "functional regex"}]
    assert by_path["core/config/b.md"] == [{"line": 3, "rationale": "a worked example"}], \
        "the closing --> of a markdown marker is not part of the rationale"


def test_an_empty_rationale_is_counted(tmp_path):
    root = _repo(tmp_path, tracked={"core/scripts/a.py": "# " + MARKER_TOKEN + "\n"})
    c = mc.census(root)
    assert c["marked_files"] == 1
    assert c["empty_rationale"] == 1


def test_void_when_the_directory_is_not_a_git_repo(tmp_path):
    (tmp_path / "core" / "scripts").mkdir(parents=True)
    (tmp_path / "core" / "scripts" / "a.py").write_text(_claim(), encoding="utf-8")
    with pytest.raises(mc.CensusVoid):
        mc.census(tmp_path)


def test_void_when_nothing_in_scope_is_tracked(tmp_path):
    empty, populated = tmp_path / "empty", tmp_path / "populated"
    empty.mkdir()
    populated.mkdir()
    with pytest.raises(mc.CensusVoid):
        mc.census(_repo(empty, tracked={"docs/readme.md": "nothing here\n"}))
    # POSITIVE CONTROL: a repo with one tracked in-scope file is NOT void, so the
    # raise above is about the population and not about the repo shape.
    assert mc.census(_repo(populated, tracked={"core/scripts/a.py": "x = 1\n"}))["marked_files"] == 0


def test_void_when_the_predicate_disagrees_with_its_own_fixtures(tmp_path, monkeypatch):
    root = _repo(tmp_path, tracked={"core/scripts/a.py": _claim()})
    assert mc.census(root)["marked_files"] == 1
    monkeypatch.setattr(mc, "line_claims_exemption", lambda line: False)
    assert mc.predicate_alive() is False
    with pytest.raises(mc.CensusVoid):
        mc.census(root)


def test_provenance_names_the_commit_and_the_dirty_in_scope_files(tmp_path):
    root = _repo(tmp_path, tracked={"core/scripts/a.py": _claim(), "docs/b.md": "x\n"}, commit=True)
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                          check=True, capture_output=True, text=True).stdout.strip()
    assert mc.provenance(root) == {"head": head, "dirty": 0}
    (root / "core" / "scripts" / "a.py").write_text("x = 2\n", encoding="utf-8")
    (root / "docs" / "b.md").write_text("changed outside the scope\n", encoding="utf-8")
    assert mc.provenance(root)["dirty"] == 1, "only the edited file under a scope root counts"


def test_render_has_the_directory_table_and_the_total():
    c = {"scope": "s", "scope_files": 9, "unreadable_files": 0, "marked_files": 3, "marker_lines": 4,
         "empty_rationale": 1, "mention_only_files": 2, "by_dir": {"core/scripts": 2, "core/config": 1},
         "files": [{"path": "core/scripts/a.py", "lines": [{"line": 2, "rationale": ""}]}]}
    text = mc.render(c, listing=True)
    assert "       2  core/scripts" in text and "       1  core/config" in text
    assert "core/scripts/a.py:2: (no rationale)" in text
    assert text.splitlines()[-1] == "TOTAL: 3 marked file(s)"
    assert "core/scripts/a.py:2" not in mc.render(c, listing=False)


def test_the_real_tree_census_is_not_void_and_the_instrument_exempts_nothing():
    try:
        c = mc.census()
    except mc.CensusVoid as exc:  # a tree with no git checkout cannot run this control
        pytest.skip("needs a git checkout: %s" % exc)
    assert c["scope_files"] > 1000, "the census read the shipped tier, not an empty slice"
    assert c["marked_files"] > 0 and c["marked_files"] == len(c["files"])
    marked = {e["path"] for e in c["files"]}
    for own in ("core/scripts/_domain_leak_marker_census.py", "core/scripts/domain-leak-marker-ratchet.py",
                "core/scripts/_domain_leak_marker.py", "core/scripts/tests/test_domain_leak_marker_census.py"):
        assert own not in marked, "%s claims the exemption it measures (guard-6087)" % own


def test_cli_json_and_list_agree_with_the_engine():
    out = subprocess.run([sys.executable, str(CENSUS_PY), "--json"], capture_output=True, text=True)
    if out.returncode == 2:
        pytest.skip("needs a git checkout: %s" % out.stderr.strip())
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["marked_files"] == len(data["files"]) == sum(data["by_dir"].values())
    listed = subprocess.run([sys.executable, str(CENSUS_PY), "--list"], capture_output=True, text=True)
    assert listed.returncode == 0
    rows = [ln for ln in listed.stdout.splitlines() if ln.startswith("    ") and ":" in ln and "/" in ln]
    assert len(rows) == data["marker_lines"], "--list prints every marker line, once"
    assert listed.stdout.splitlines()[-1] == "TOTAL: %d marked file(s)" % data["marked_files"]
