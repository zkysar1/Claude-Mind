"""tree-repo-path-check.py — reference extraction, attribution, and verdict polarity.

Same asymmetry as the drift scanner's suite. A MISSED dangling reference costs
one stale citation; a FALSE confirmed finding costs the report's credibility.
So the confirmed tier is pinned to positive evidence in history (rename,
delete), and most of the pins below are shapes that must NOT become a finding:
prose, dotted symbols, placeholders, runtime paths, another repo's path.

The fixture is a real git history — a rename, a rename chain, a deletion, a
moved directory, a tag and a .gitignore — because every verdict is read from
`git log` / `git ls-tree`, and a mocked history would test the mock.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_tree_repo_path_check.py -q
"""

import importlib.util
import pathlib
import subprocess

import pytest

_MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "tree-repo-path-check.py"
_spec = importlib.util.spec_from_file_location("tree_repo_path_check", str(_MOD_PATH))
rpc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rpc)

STAT_KEYS = ("refs_total", "exempt", "ok", "renamed", "deleted", "unknown", "branch_url",
             "pinned", "ignored", "unanchored", "ambiguous", "unresolved")


def _run(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, encoding="utf-8").stdout.strip()


def _write(repo, rel, text):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _repo(path, url, files):
    path.mkdir(parents=True)
    _run(path, "init", "-q", "-b", "main")
    _run(path, "config", "user.email", "fixture@example.invalid")
    _run(path, "config", "user.name", "fixture")
    _run(path, "remote", "add", "origin", url)
    for rel, text in files.items():
        _write(path, rel, text)
    _run(path, "add", "-A")
    _run(path, "commit", "-q", "-m", "base")
    return path


def _step(repo, message, *git_args):
    _run(repo, *git_args)
    _run(repo, "commit", "-q", "-m", message)
    return _run(repo, "rev-parse", "--short", "HEAD")


def _publish(repo):
    """Stand-in for a fetch: point origin/main at the local tip."""
    _run(repo, "update-ref", "refs/remotes/origin/main", "HEAD")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("repo-path-check")
    body = "distinct content for rename detection, line {}\n"
    widgets = _repo(tmp / "widgets", "https://github.com/acme/widgets.git", {
        ".gitignore": "*.log\nruntime/\n",
        "docs/keep.md": body.format("keep"),
        "docs/old.md": body.format("old"),
        "docs/chain-a.md": body.format("chain"),
        "docs/gone.md": body.format("gone"),
        "docs/rewritten.md": body.format("before the rewrite"),
        "docs/hop.md": body.format("hop"),
        "src/README.md": body.format("src stays tracked after the move"),
        "src/mod/x.py": body.format("x"),
        "src/mod/y.py": body.format("y"),
        "src/mod/z.py": body.format("z"),
    })
    _run(widgets, "tag", "v1.0")
    shas = {
        "rename": _step(widgets, "rename old", "mv", "docs/old.md", "docs/new.md"),
        "chain1": _step(widgets, "chain hop 1", "mv", "docs/chain-a.md", "docs/chain-b.md"),
        "chain2": _step(widgets, "chain hop 2", "mv", "docs/chain-b.md", "docs/chain-c.md"),
        "delete": _step(widgets, "drop gone", "rm", "-q", "docs/gone.md"),
    }
    # A move git cannot pair: the content is rewritten in the same commit.
    _run(widgets, "rm", "-q", "docs/rewritten.md")
    _write(widgets, "guide/rewritten.md", "entirely new text, nothing in common\n")
    _run(widgets, "add", "guide/rewritten.md")
    _run(widgets, "commit", "-q", "-m", "move and rewrite")
    shas["moved"] = _run(widgets, "rev-parse", "--short", "HEAD")
    # An inferred move, then a git-paired rename: the chain's LAST hop is
    # `renamed`, so only the inferred flag says the trail rests on a name match.
    _run(widgets, "rm", "-q", "docs/hop.md")
    _write(widgets, "guide/hop.md", "rewritten as well, nothing shared\n")
    _run(widgets, "add", "guide/hop.md")
    _run(widgets, "commit", "-q", "-m", "move and rewrite hop")
    shas["hop_renamed"] = _step(widgets, "rename hop", "mv", "guide/hop.md", "guide/hop2.md")
    (widgets / "lib").mkdir()  # git mv needs the destination's parent
    shas["dirmove"] = _step(widgets, "move src/mod", "mv", "src/mod", "lib/mod")
    _publish(widgets)
    (widgets / "runtime").mkdir()  # untracked + ignored, but a top-level entry on disk
    other = _repo(tmp / "other", "https://github.com/acme/other.git",
                  {"docs/elsewhere.md": body.format("elsewhere")})
    _publish(other)
    clones = rpc.discover_clones([tmp])
    return {"tmp": tmp, "clones": clones, "shas": shas}


def _scan(world, text, home="acme/home", l1=frozenset({"intelligence"}), cites=None):
    stats = dict.fromkeys(STAT_KEYS, 0)
    findings, citing, repo_info = rpc.scan([("node-a", text)], world["clones"], home, set(l1),
                                           stats, cites)
    return findings, stats, citing


def _one(findings):
    assert len(findings) == 1, findings
    return findings[0]


URL = "https://github.com/acme/widgets/blob/main/"


# ---------------------------------------------------------------------------
# 1. Clone discovery
# ---------------------------------------------------------------------------
class TestDiscovery:
    def test_one_clone_per_origin_keyed_by_owner_repo(self, world):
        assert set(world["clones"]) == {"acme/widgets", "acme/other"}

    def test_origin_key_parses_https_and_ssh(self):
        assert rpc.origin_key("https://github.com/Acme/Widgets.git") == "acme/widgets"
        assert rpc.origin_key("git@github.com:acme/widgets.git") == "acme/widgets"
        assert rpc.origin_key("") is None


# ---------------------------------------------------------------------------
# 2. URL verdicts
# ---------------------------------------------------------------------------
class TestUrl:
    def test_present_is_ok_and_not_a_finding(self, world):
        findings, stats, _ = _scan(world, f"see {URL}docs/keep.md")
        assert findings == [] and stats["ok"] == 1

    def test_renamed_forwards_to_current_path(self, world):
        f = _one(_scan(world, f"see {URL}docs/old.md")[0])
        assert (f["verdict"], f["confidence"], f["forward_to"]) == ("renamed", "confirmed", "docs/new.md")
        assert f["history"][0]["commit"] == world["shas"]["rename"]

    def test_rename_chain_is_followed_to_the_end(self, world):
        f = _one(_scan(world, f"see {URL}docs/chain-a.md")[0])
        assert f["forward_to"] == "docs/chain-c.md"
        assert [h["commit"] for h in f["history"]] == [world["shas"]["chain1"], world["shas"]["chain2"]]

    def test_unpaired_move_in_one_commit_forwards_as_moved(self, world):
        """Delete + add of the same file name in one commit, content rewritten
        past git's similarity bar: still a move, labelled as inferred."""
        f = _one(_scan(world, f"see {URL}docs/rewritten.md")[0])
        assert (f["verdict"], f["forward_to"]) == ("renamed", "guide/rewritten.md")
        assert (f["history"][0]["kind"], f["history"][0]["commit"]) == ("moved", world["shas"]["moved"])
        assert f["inferred"] is True

    def test_inferred_hop_marks_the_finding_when_the_last_hop_is_git_paired(self, world):
        """fresh-eyes F3: the human line shows the LAST hop, here `renamed`, so the
        flag is the only sign that the trail rests on a file-name match."""
        f = _one(_scan(world, f"see {URL}docs/hop.md")[0])
        assert f["forward_to"] == "guide/hop2.md"
        assert [h["kind"] for h in f["history"]] == ["moved", "renamed"]
        assert f["inferred"] is True

    def test_git_paired_rename_is_not_marked_inferred(self, world):
        assert "inferred" not in _one(_scan(world, f"see {URL}docs/old.md")[0])

    def test_deleted_is_confirmed_and_cites_the_commit(self, world):
        f = _one(_scan(world, f"see {URL}docs/gone.md.")[0])
        assert (f["verdict"], f["confidence"]) == ("deleted", "confirmed")
        assert f["history"][0]["commit"] == world["shas"]["delete"]

    def test_never_existed_is_only_a_lead(self, world):
        """No history = no positive evidence; a stale clone looks exactly like this."""
        f = _one(_scan(world, f"see {URL}docs/typo.md")[0])
        assert (f["verdict"], f["confidence"]) == ("unknown", "lead")

    def test_url_is_not_anchored_by_parent_directory(self, world):
        """A URL names its repo exactly: a missing path is a broken link even when
        its directory is absent too (that rule is for bare paths only)."""
        f = _one(_scan(world, f"see {URL}nowhere/x.md")[0])
        assert f["verdict"] == "unknown"

    def test_sha_and_tag_are_pinned_not_checked(self, world):
        findings, stats, _ = _scan(world, "https://github.com/acme/widgets/blob/0123abc/docs/gone.md "
                                          "https://github.com/acme/widgets/blob/v1.0/docs/gone.md")
        assert findings == [] and stats["pinned"] == 2

    def test_branch_url_is_a_lead_forwarding_to_the_default_branch(self, world):
        f = _one(_scan(world, "https://github.com/acme/widgets/blob/feat/topic/docs/keep.md")[0])
        assert (f["verdict"], f["confidence"], f["path"]) == ("branch_url", "lead", "docs/keep.md")
        assert f["forward_to"] == URL + "docs/keep.md"

    def test_repo_without_a_clone_is_unresolved_not_a_finding(self, world):
        findings, stats, _ = _scan(world, "https://github.com/acme/absent/blob/main/x.md")
        assert findings == [] and stats["unresolved"] == 1

    def test_ignored_runtime_path_is_not_a_finding(self, world):
        findings, stats, _ = _scan(world, f"tail {URL}server.log")
        assert findings == [] and stats["ignored"] == 1


# ---------------------------------------------------------------------------
# 3. Bare paths: extraction and attribution
# ---------------------------------------------------------------------------
class TestBare:
    def test_unique_owner_resolves(self, world):
        findings, stats, _ = _scan(world, "the module `lib/mod/x.py` does it")
        assert findings == [] and stats["ok"] == 1

    def test_directory_move_forwards_to_the_new_prefix(self, world):
        f = _one(_scan(world, "everything under `src/mod/`")[0])
        assert (f["verdict"], f["forward_to"], f["moved"]) == ("renamed", "lib/mod/", "3/3")
        assert "inferred" not in f  # every file hop was paired by git

    def test_shared_first_segment_absent_everywhere_is_ambiguous(self, world):
        """`docs/` exists in two clones: absent with no history may be a third repo's path."""
        findings, stats, _ = _scan(world, "see docs/typo.md")
        assert findings == [] and stats["ambiguous"] == 1

    def test_shared_first_segment_present_in_either_clone_is_ok(self, world):
        findings, stats, _ = _scan(world, "see docs/elsewhere.md and docs/keep.md")
        assert findings == [] and stats["ok"] == 2

    def test_shared_first_segment_with_history_is_reported_from_home(self, world):
        f = _one(_scan(world, "see docs/gone.md", home="acme/widgets")[0])
        assert (f["verdict"], f["repo"]) == ("deleted", "acme/widgets")

    def test_shared_first_segment_history_in_another_owner_is_reported(self, world):
        """The home clone has `docs/` but no history for the path; the delete
        recorded in the other owner is still positive evidence, not ambiguity."""
        f = _one(_scan(world, "see docs/gone.md", home="acme/other")[0])
        assert (f["verdict"], f["confidence"], f["repo"]) == ("deleted", "confirmed", "acme/widgets")

    def test_runtime_shapes_are_unanchored_not_leads(self, world):
        text = "lib/mod/state.jsonl and lib/nowhere/x.py and lib/data/"
        findings, stats, _ = _scan(world, text)
        assert findings == [] and stats["unanchored"] == 3

    def test_gitignored_directory_is_ignored(self, world):
        findings, stats, _ = _scan(world, "runtime/cache.json")
        assert findings == [] and stats["ignored"] == 1

    @pytest.mark.parametrize("text", [
        "and/or", "memory/persistence", "lib/mod",          # extension-less prose
        "lib/episode.run_episode", "lib/Handler.Place",      # dotted symbols
        "lib/1.0",                                           # version number
        "/c/Users/x.txt", "/c/...", "lib/...", "lib/mod/\u2026",  # drive paths, placeholders
        "C:/Repos/widgets/lib/mod/x.py",                     # absolute path
        "intelligence/x.md", "world/conventions/x.md", "agents/a/x.md",  # tree / per-box
    ])
    def test_non_references_are_not_counted(self, world, text):
        findings, stats, _ = _scan(world, text)
        assert findings == [] and stats["refs_total"] == 0, (text, stats)

    def test_url_interior_is_not_reread_as_a_bare_path(self, world):
        _, stats, _ = _scan(world, f"{URL}lib/mod/x.py")
        assert stats["refs_total"] == 1 and stats["ok"] == 1


# ---------------------------------------------------------------------------
# 4. Exemption, inbound mode, positive control
# ---------------------------------------------------------------------------
class TestReport:
    def test_exempt_marker_suppresses_a_confirmed_finding(self, world):
        text = "<!-- ref-drift-exempt: historical -->\nwas at " + URL + "docs/gone.md"
        findings, stats, _ = _scan(world, text)
        assert findings == [] and stats["exempt"] == 1

    def test_exempt_mention_does_not_hide_a_later_live_mention(self, world):
        """fresh-eyes F1: an exempt history mention first, then the same path
        presented as current below the marker's reach. The live one must report."""
        text = ("<!-- ref-drift-exempt: historical -->\nwas " + URL + "docs/gone.md\n"
                + "\n" * 6 + "Open " + URL + "docs/gone.md now.\n")
        findings, stats, _ = _scan(world, text)
        assert _one(findings)["verdict"] == "deleted"
        assert (stats["refs_total"], stats["exempt"]) == (1, 0)

    def test_every_occurrence_exempt_counts_one_exempt_reference(self, world):
        mention = "<!-- ref-drift-exempt: historical -->\nwas " + URL + "docs/gone.md\n"
        findings, stats, _ = _scan(world, mention + "\n" * 6 + mention)
        assert findings == [] and (stats["refs_total"], stats["exempt"]) == (1, 1)

    def test_cites_lists_every_reference_to_a_path_or_under_it(self, world):
        text = f"{URL}lib/mod/x.py and lib/mod/y.py and docs/keep.md"
        _, _, citing = _scan(world, text, cites="lib/mod")
        assert sorted(c["ref"].rsplit("/", 1)[-1] for c in citing) == ["x.py", "y.py"]

    def test_zero_resolved_is_not_interpretable(self, world):
        """THE LOAD-BEARING PIN (guard-1641): with nothing verified present, a
        finding count of 0 is a dark instrument, not a clean corpus."""
        findings, stats, _ = _scan(world, "nothing here resolves: docs/typo.md")
        assert findings == [] and stats["ok"] == 0
        control = rpc.positive_control(stats, {})
        assert control["interpretable"] is False and control["why"].startswith("ZERO")

    def test_unread_history_is_reported_not_a_silent_lead(self, world, monkeypatch):
        """fresh-eyes F2: a failed `git log` is not an empty history. The deleted
        path degrades to a lead, so the control must name the repo and refuse
        to call the run interpretable."""
        real = rpc._git
        monkeypatch.setattr(rpc, "_git", lambda cwd, *a: None
                            if a[:1] == ("log",) and "--diff-filter=ADR" in a else real(cwd, *a))
        stats = dict.fromkeys(STAT_KEYS, 0)
        _, _, repo_info = rpc.scan([("node-a", f"{URL}docs/keep.md and {URL}docs/gone.md")],
                                   world["clones"], "acme/home", {"intelligence"}, stats)
        assert (stats["ok"], stats["deleted"], stats["unknown"]) == (1, 0, 1)
        control = rpc.positive_control(stats, repo_info)
        assert control["history_unread"] == ["acme/widgets"]
        assert control["interpretable"] is False

    def test_read_history_keeps_the_run_interpretable(self, world):
        stats = dict.fromkeys(STAT_KEYS, 0)
        _, _, repo_info = rpc.scan([("node-a", f"{URL}docs/keep.md and {URL}docs/gone.md")],
                                   world["clones"], "acme/home", {"intelligence"}, stats)
        assert (stats["ok"], stats["deleted"]) == (1, 1)
        control = rpc.positive_control(stats, repo_info)
        assert control["history_unread"] == [] and control["interpretable"] is True
