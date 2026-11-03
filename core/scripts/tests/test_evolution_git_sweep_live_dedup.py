"""evolution-git-sweep live-dedup — (file_path, after_hash) skip against
existing stream entries (g-115-2567; investigation g-115-2566).

Pins: (1) a committed live-captured edit is NOT re-appended as a git-sweep
entry, so backfill counts measure real capture misses; (2) live_dedup=False
(--no-live-dedup) restores the pre-g-115-2567 behavior; (3) the skip chains
previous_revision_id to the matched existing entry; (4) null-after_hash
entries and deleted-file blobs never match; (5) the join key normalizes
backslash path drift; (6) any-signal_source entries participate, last-seen
revision_id wins; (7) rows the store-hygiene rotation moved into
<stem>-archive.jsonl still count as recorded, read through the storage backend
(g-115-13766).

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_evolution_git_sweep_live_dedup.py -q
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))


def load_mod():
    spec = importlib.util.spec_from_file_location(
        "evo_git_sweep", SCRIPT_DIR / "evolution-git-sweep.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _write_stream(world_dir, fname, rows):
    p = Path(world_dir) / fname
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return p


# ---------------------------------------------------------------- unit layer

def test_load_existing_after_hashes_any_source_last_seen_wins_null_excluded():
    m = load_mod()
    with tempfile.TemporaryDirectory() as d:
        _write_stream(d, "skill-evolution.jsonl", [
            {"revision_id": "skill-sweep-1", "file_path": ".claude/skills/a/SKILL.md",
             "after_hash": "sha256:aaa", "signal_source": "git-sweep"},
            {"revision_id": "skill-live-1", "file_path": ".claude/skills/a/SKILL.md",
             "after_hash": "sha256:aaa", "signal_source": None},
            {"revision_id": "skill-live-2", "file_path": ".claude/skills/b/SKILL.md",
             "after_hash": None, "signal_source": None},
        ])
        out = m.load_existing_after_hashes(d)
        # last-seen wins (live entry appended after the sweep entry)
        assert out["skill_edit"][(".claude/skills/a/SKILL.md", "sha256:aaa")] == "skill-live-1"
        # null after_hash never enters the map
        assert not any(k[0] == ".claude/skills/b/SKILL.md" for k in out["skill_edit"])


def test_live_dedup_match_hash_path_and_none_semantics():
    m = load_mod()
    content = "# T\n\n## Steps\n\nbody\n"
    ah = m.body_hash(content)
    pair = {(".claude/skills/a/SKILL.md", ah): "skill-live-9"}
    # exact match
    assert m.live_dedup_match(".claude/skills/a/SKILL.md", content, pair) == "skill-live-9"
    # backslash path drift normalizes to the posix key
    assert m.live_dedup_match(".claude\\skills\\a\\SKILL.md", content, pair) == "skill-live-9"
    # CRLF variant of the same body hashes identically (body_hash normalization)
    assert m.live_dedup_match(".claude/skills/a/SKILL.md",
                              content.replace("\n", "\r\n"), pair) == "skill-live-9"
    # same content under a DIFFERENT file never matches (file_path in the key)
    assert m.live_dedup_match(".claude/skills/b/SKILL.md", content, pair) is None
    # deleted blob (None) never matches
    assert m.live_dedup_match(".claude/skills/a/SKILL.md", None, pair) is None


# ---------------------------------------------------------- integration layer

def _git(repo, *args, date=None):
    env = os.environ.copy()
    env.update({"GIT_AUTHOR_NAME": "Test User", "GIT_AUTHOR_EMAIL": "t@example.com",
                "GIT_COMMITTER_NAME": "Test User", "GIT_COMMITTER_EMAIL": "t@example.com"})
    if date:
        # Distinct author dates matter: sweep_file_kind sorts commits by %aI
        # ascending, and two commits in the same second sort in git-log order
        # (newest first) — breaking chain assertions.
        env.update({"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})
    r = subprocess.run(["git"] + list(args), cwd=str(repo), capture_output=True,
                       text=True, env=env)
    assert r.returncode == 0, f"git {args} failed: {r.stderr}"
    return r.stdout


def _mk_repo_with_skill(d, content):
    repo = Path(d) / "repo"
    (repo / ".claude" / "skills" / "tskill").mkdir(parents=True)
    _git(repo, "init", "-q")
    skill = repo / ".claude" / "skills" / "tskill" / "SKILL.md"
    skill.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "add tskill", date="2026-07-18T01:00:00+00:00")
    return repo


def _sweep(m, world, live_dedup):
    return m.sweep_file_kind(
        "skill_edit", [".claude/skills/**/SKILL.md"], None, None, world,
        dry_run=True, verbose=False, live_dedup=live_dedup)


def test_sweep_skips_live_captured_commit_and_flag_restores():
    m = load_mod()
    content = "# tskill\n\n## Steps\n\ndo the thing\n"
    with tempfile.TemporaryDirectory() as d:
        repo = _mk_repo_with_skill(d, content)
        world = Path(d) / "world"
        world.mkdir()
        m.PROJECT_ROOT = repo  # module global consulted at call time

        # a live entry already records this exact content-state
        _write_stream(world, "skill-evolution.jsonl", [
            {"revision_id": "skill-20260718T000000-zeta-ab12",
             "file_path": ".claude/skills/tskill/SKILL.md",
             "after_hash": m.body_hash(content), "signal_source": None},
        ])

        new, skipped, skipped_live = _sweep(m, world, live_dedup=True)
        assert new == [], "live-captured commit must not re-enter as a sweep entry"
        assert skipped_live == 1 and skipped == 0

        # forensic escape restores the old behavior
        new2, skipped2, skipped_live2 = _sweep(m, world, live_dedup=False)
        assert len(new2) == 1 and skipped_live2 == 0


def test_sweep_chains_previous_revision_id_across_live_skip():
    m = load_mod()
    v1 = "# tskill\n\n## Steps\n\nv1\n"
    v2 = "# tskill\n\n## Steps\n\nv2\n"
    with tempfile.TemporaryDirectory() as d:
        repo = _mk_repo_with_skill(d, v1)
        skill = repo / ".claude" / "skills" / "tskill" / "SKILL.md"
        skill.write_text(v2, encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "edit tskill v2", date="2026-07-18T02:00:00+00:00")
        world = Path(d) / "world"
        world.mkdir()
        m.PROJECT_ROOT = repo

        live_rid = "skill-20260718T000001-zeta-cd34"
        _write_stream(world, "skill-evolution.jsonl", [
            {"revision_id": live_rid,
             "file_path": ".claude/skills/tskill/SKILL.md",
             "after_hash": m.body_hash(v1), "signal_source": None},
        ])

        new, skipped, skipped_live = _sweep(m, world, live_dedup=True)
        # commit1 (v1) live-skipped; commit2 (v2) appended, chained to the live rid
        assert skipped_live == 1
        assert len(new) == 1
        assert new[0]["after_hash"] == m.body_hash(v2)
        assert new[0]["previous_revision_id"] == live_rid


def test_sweep_no_match_appends_normally():
    m = load_mod()
    content = "# tskill\n\n## Steps\n\nunique\n"
    with tempfile.TemporaryDirectory() as d:
        repo = _mk_repo_with_skill(d, content)
        world = Path(d) / "world"
        world.mkdir()
        m.PROJECT_ROOT = repo
        _write_stream(world, "skill-evolution.jsonl", [
            {"revision_id": "skill-x", "file_path": ".claude/skills/tskill/SKILL.md",
             "after_hash": "sha256:doesnotmatch", "signal_source": None},
        ])
        new, skipped, skipped_live = _sweep(m, world, live_dedup=True)
        assert len(new) == 1 and skipped_live == 0


# ------------------------------------------------ rotation-sink layer ()
# store-hygiene rotation moves the oldest live rows into <stem>-archive.jsonl. A
# loader that reads the live file alone reports every rotated commit as `new`, and
# --apply re-appends it.

SINK = "skill-evolution-archive.jsonl"
SKILL_PATH = ".claude/skills/tskill/SKILL.md"


def test_sink_path_follows_the_hygiene_engine_naming_rule():
    m = load_mod()
    assert m._sink_path(Path("w") / "skill-evolution.jsonl") == Path("w") / SINK


def test_loaders_read_the_rotation_sink_and_live_wins_on_a_shared_key():
    m = load_mod()
    with tempfile.TemporaryDirectory() as d:
        _write_stream(d, SINK, [
            {"revision_id": "skill-arch-1", "file_path": ".claude/skills/a/SKILL.md",
             "after_hash": "sha256:aaa"},
            {"revision_id": "skill-arch-2", "file_path": ".claude/skills/b/SKILL.md",
             "after_hash": "sha256:bbb"},
        ])
        _write_stream(d, "skill-evolution.jsonl", [
            {"revision_id": "skill-live-1", "file_path": ".claude/skills/a/SKILL.md",
             "after_hash": "sha256:aaa"},
        ])
        assert m.load_existing_revision_ids(d)["skill_edit"] == {
            "skill-arch-1", "skill-arch-2", "skill-live-1"}
        pairs = m.load_existing_after_hashes(d)["skill_edit"]
        # a content-state held only by the sink is present ...
        assert pairs[(".claude/skills/b/SKILL.md", "sha256:bbb")] == "skill-arch-2"
        # ... and one held by both resolves to the live (newer) row
        assert pairs[(".claude/skills/a/SKILL.md", "sha256:aaa")] == "skill-live-1"
        # a stream with no sink is read as before
        assert m.load_existing_revision_ids(d)["rule_edit"] == set()


def test_a_non_dict_row_is_skipped_and_does_not_end_the_read():
    m = load_mod()
    with tempfile.TemporaryDirectory() as d:
        Path(d, "skill-evolution.jsonl").write_text(
            json.dumps({"revision_id": "skill-1"}) + "\n"
            + json.dumps("not a row") + "\n"
            + json.dumps({"revision_id": "skill-2"}) + "\n", encoding="utf-8")
        assert m.load_existing_revision_ids(d)["skill_edit"] == {"skill-1", "skill-2"}


def _new_row_for_the_commit(m, world):
    """Sweep a world that has no record of the commit and return the row it would write."""
    new, skipped, skipped_live = _sweep(m, world, live_dedup=True)
    assert len(new) == 1 and skipped == 0 and skipped_live == 0
    return new[0]


def test_sweep_treats_a_rotated_out_commit_as_existing_not_new():
    m = load_mod()
    content = "# tskill\n\n## Steps\n\nrotated out\n"
    with tempfile.TemporaryDirectory() as d:
        repo = _mk_repo_with_skill(d, content)
        world = Path(d) / "world"
        world.mkdir()
        m.PROJECT_ROOT = repo
        # control: a commit absent from both the stream and the sink IS new
        row = _new_row_for_the_commit(m, world)
        # the row has since been rotated out of the live stream into the sink
        _write_stream(world, SINK, [row])
        new, skipped, skipped_live = _sweep(m, world, live_dedup=True)
        assert new == [] and skipped == 1 and skipped_live == 0
        # the id check is not the live-dedup flag's to turn off
        new2, skipped2, _ = _sweep(m, world, live_dedup=False)
        assert new2 == [] and skipped2 == 1


def test_sweep_matches_an_archived_row_with_a_pre_suffix_id_by_content_state():
    m = load_mod()
    content = "# tskill\n\n## Steps\n\npre-suffix id\n"
    with tempfile.TemporaryDirectory() as d:
        repo = _mk_repo_with_skill(d, content)
        world = Path(d) / "world"
        world.mkdir()
        m.PROJECT_ROOT = repo
        row = _new_row_for_the_commit(m, world)
        # rows written before make_revision_id gained its file-path segment carry the id without it
        old_id = row["revision_id"].rsplit("-", 1)[0]
        assert old_id != row["revision_id"]
        _write_stream(world, SINK, [
            {"revision_id": old_id, "file_path": SKILL_PATH, "after_hash": m.body_hash(content)}])
        new, skipped, skipped_live = _sweep(m, world, live_dedup=True)
        assert new == [] and skipped == 0 and skipped_live == 1


def test_apply_does_not_reappend_a_row_that_only_the_sink_holds():
    m = load_mod()
    content = "# tskill\n\n## Steps\n\napply\n"
    with tempfile.TemporaryDirectory() as d:
        repo = _mk_repo_with_skill(d, content)
        m.PROJECT_ROOT = repo
        bare, rotated = Path(d) / "bare", Path(d) / "rotated"
        bare.mkdir()
        rotated.mkdir()
        row = _new_row_for_the_commit(m, bare)

        def apply(world):
            live = world / "skill-evolution.jsonl"
            live.write_text(json.dumps({"revision_id": "skill-other"}) + "\n", encoding="utf-8")
            before = live.read_bytes()
            new, _, _ = m.sweep_file_kind(
                "skill_edit", [".claude/skills/**/SKILL.md"], None, None, world,
                dry_run=False, verbose=False, live_dedup=True)
            return live.read_bytes() != before, len(new)

        # control: with no sink the apply writes the commit
        assert apply(bare) == (True, 1)
        # with the row in the sink, the live stream is left alone
        _write_stream(rotated, SINK, [row])
        assert apply(rotated) == (False, 0)


def test_sink_is_read_through_the_backend_not_the_local_mirror(monkeypatch):
    """A box whose local copy of the sink lags the store must still see the store's rows."""
    import storage_backend
    m = load_mod()
    mirror = {"revision_id": "skill-in-mirror", "file_path": SKILL_PATH, "after_hash": "sha256:m"}
    store_only = {"revision_id": "skill-store-only", "file_path": SKILL_PATH, "after_hash": "sha256:s"}

    class LaggingMirror:
        def read_authoritative_bytes(self, path):
            return ((json.dumps(mirror) + "\n" + json.dumps(store_only) + "\n").encode("utf-8"))

    monkeypatch.setattr(storage_backend, "get_backend", lambda: LaggingMirror())
    with tempfile.TemporaryDirectory() as d:
        _write_stream(d, SINK, [mirror])  # the stale local copy: a strict prefix of the store's
        assert "skill-store-only" in m.load_existing_revision_ids(d)["skill_edit"]
        assert ((SKILL_PATH, "sha256:s") in m.load_existing_after_hashes(d)["skill_edit"])


def test_swept_streams_declare_no_archive_override():
    """_sink_path assumes the default <stem>-archive<suffix> sink. A registry entry that gives a
    swept stream an `archive_path` moves its sink to where the sweep does not look."""
    import jsonl_hygiene
    m = load_mod()
    swept = set(m._STREAM_FILENAME.values())
    entries = [e for e in jsonl_hygiene._load_registry().get("stores") or []
               if isinstance(e, dict) and Path(str(e.get("path", ""))).name in swept]
    # positive control: the registry loads and names the stream this fix is about
    assert any(Path(e["path"]).name == "skill-evolution.jsonl" for e in entries)
    for e in entries:
        assert not e.get("archive_path"), (
            f"{e['path']} overrides its rotation sink; teach evolution-git-sweep._sink_path")


def test_a_sink_that_cannot_be_read_degrades_loudly_and_the_live_rows_still_count(monkeypatch, capsys):
    """An unexpected sink read error must not stop the sweep, must say so on stderr, and must
    leave the live rows counted. The stderr line is the proof the branch ran (guard-2536)."""
    import _fresh_read
    m = load_mod()

    def unreachable(path, *, label):
        raise RuntimeError("store unreachable")

    monkeypatch.setattr(_fresh_read, "read_text_for_membership", unreachable)
    with tempfile.TemporaryDirectory() as d:
        _write_stream(d, SINK, [{"revision_id": "skill-arch-1", "file_path": SKILL_PATH, "after_hash": "sha256:a"}])
        _write_stream(d, "skill-evolution.jsonl", [
            {"revision_id": "skill-live-1", "file_path": SKILL_PATH, "after_hash": "sha256:b"}])
        ids = m.load_existing_revision_ids(d)["skill_edit"]
    assert ids == {"skill-live-1"}  # the live row is read; the sink's row is not counted
    assert "rotation sink read failed for skill-evolution-archive.jsonl: store unreachable" in capsys.readouterr().err
