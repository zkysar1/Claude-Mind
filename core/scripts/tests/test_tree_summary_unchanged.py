"""Item 359: an unchanged tree-summary rebuild leaves the file and the tracker alone.

Most `_tree.yaml` writes are counter bumps (`tree-update.sh --increment ... retrieval_count`,
utilization feedback), and no field `_tree_summary.py` projects carries a counter, so the
rebuilt `_summary.json` is byte for byte the old one. The loader used to rewrite it and call
`context-reads.py invalidate` every time, so the model re-read up to ~196 KB it already held.

Three layers, each tested here:

- `_tree_summary.py --out`: exit 3 and leave the bytes and the inode alone (mtime advanced, so the
  loader's `-nt` test goes quiet) when they match; exit 0 and rename a new file in when they differ;
  exit 1 and touch nothing on unparseable input.
- `check-file --stamp` / `invalidate --keep-if-stamped`: the entry survives only while the file is
  still the copy handed to this session (same sha256 and inode). Equal bytes alone do not prove it:
  another agent on the box shares `_summary.json` but not this session's tracker.
- `load-tree-summary.sh` end to end, in a scratch project with a stub `tree-read.sh` (the real one is
  daemon-only): unchanged rebuild -> no path printed, same file, entry kept; changed rebuild -> path
  printed, new file, entry dropped; a rewrite by another writer -> re-read even when the bytes match.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
for p in (str(SCRIPTS), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import _tree_summary as ts  # noqa: E402
import context_reads as cr  # noqa: E402
import hook_dispatch as hd  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

SID = "5a9e0c1d-3590-4359-8359-000000000359"


def _payload(summary="alpha node", retrieval_count=0, extra_node=False):
    """A generator payload shaped like `tree-read.sh --summary` (mind_api tree_read.py)."""
    nodes = {
        "root": {"file": "world/knowledge/tree/root.md", "summary": "the root", "depth": 0,
                 "capability_level": "", "confidence": None, "last_updated": "2026-12-01",
                 "article_count": 2, "retrieval_count": retrieval_count, "utility_ratio": None,
                 "children": ["alpha"]},
        "alpha": {"file": "world/knowledge/tree/alpha.md", "summary": summary, "depth": 1,
                  "capability_level": "competent", "confidence": 0.7, "last_updated": "2026-12-02",
                  "article_count": 1, "retrieval_count": retrieval_count * 3,
                  "utility_ratio": 0.5, "children": []},
    }
    if extra_node:
        nodes["beta"] = {"file": "world/knowledge/tree/beta.md", "summary": "new", "depth": 1,
                         "capability_level": "", "confidence": None, "last_updated": "2026-12-20",
                         "article_count": 0, "retrieval_count": 0, "utility_ratio": None,
                         "children": []}
    return {"nodes": nodes, "total": len(nodes)}


def _write_src(tmp_path, obj, name="gen.json"):
    src = tmp_path / name
    src.write_text(json.dumps(obj), encoding="utf-8")
    return src


# ---------------------------------------------------------------------------
# _tree_summary.py --out
# ---------------------------------------------------------------------------

def test_out_writes_a_new_file_and_exits_0(tmp_path, capsys):
    out = tmp_path / "_summary.json"
    assert ts.main([str(_write_src(tmp_path, _payload())), "--out", str(out)]) == 0
    assert capsys.readouterr().out == ""                      # nothing on stdout with --out
    obj = json.loads(out.read_text(encoding="utf-8"))
    assert set(obj["nodes"]) == {"root", "alpha"}
    assert not list(tmp_path.glob("_summary.json.*.tmp"))       # the temp file was renamed, not left


def test_counter_only_change_exits_3_and_leaves_bytes_and_inode(tmp_path):
    out = tmp_path / "_summary.json"
    assert ts.main([str(_write_src(tmp_path, _payload(retrieval_count=0))), "--out", str(out)]) == 0
    before = out.read_bytes()
    st = out.stat()
    old = st.st_mtime_ns - 10 ** 10                           # 10 s back, so an advance is visible
    os.utime(out, ns=(old, old))
    rc = ts.main([str(_write_src(tmp_path, _payload(retrieval_count=7))), "--out", str(out)])
    assert rc == ts.UNCHANGED == 3
    after = out.stat()
    assert out.read_bytes() == before
    assert after.st_ino == st.st_ino                          # not rewritten: same file
    assert after.st_mtime_ns > old                            # touched, so `-nt` stops re-triggering


@pytest.mark.parametrize("change", [dict(summary="alpha node, revised"), dict(extra_node=True)])
def test_a_projected_change_exits_0_with_new_bytes_and_a_new_inode(tmp_path, change):
    out = tmp_path / "_summary.json"
    assert ts.main([str(_write_src(tmp_path, _payload())), "--out", str(out)]) == 0
    before, ino = out.read_bytes(), out.stat().st_ino
    assert ts.main([str(_write_src(tmp_path, _payload(**change))), "--out", str(out)]) == 0
    assert out.read_bytes() != before
    assert out.stat().st_ino != ino                           # renamed in: what --keep-if-stamped keys on


def test_unparseable_input_exits_1_and_leaves_the_file(tmp_path):
    out = tmp_path / "_summary.json"
    assert ts.main([str(_write_src(tmp_path, _payload())), "--out", str(out)]) == 0
    before, st = out.read_bytes(), out.stat()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert ts.main([str(bad), "--out", str(out)]) == 1
    assert out.read_bytes() == before and out.stat().st_mtime_ns == st.st_mtime_ns


def test_a_truncated_file_is_rewritten(tmp_path):
    out = tmp_path / "_summary.json"
    assert ts.main([str(_write_src(tmp_path, _payload())), "--out", str(out)]) == 0
    good = out.read_bytes()
    out.write_bytes(good[:40])                                # truncated by hand
    assert ts.main([str(_write_src(tmp_path, _payload())), "--out", str(out)]) == 0
    assert out.read_bytes() == good


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_the_rewrite_keeps_the_file_mode(tmp_path):
    out = tmp_path / "_summary.json"
    assert ts.main([str(_write_src(tmp_path, _payload())), "--out", str(out)]) == 0
    os.chmod(out, 0o640)
    assert ts.main([str(_write_src(tmp_path, _payload(summary="x"))), "--out", str(out)]) == 0
    assert out.stat().st_mode & 0o777 == 0o640                 # mkstemp's 0600 is not left behind


def test_without_out_stdout_is_byte_identical_to_the_file(tmp_path):
    src = _write_src(tmp_path, _payload())
    out = tmp_path / "_summary.json"
    assert ts.main([str(src), "--out", str(out)]) == 0
    proc = subprocess.run([sys.executable, str(SCRIPTS / "_tree_summary.py"), str(src)],
                          capture_output=True, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    assert proc.returncode == 0 and proc.stdout == out.read_bytes()


# ---------------------------------------------------------------------------
# check-file --stamp / invalidate --keep-if-stamped (engine, in process)
# ---------------------------------------------------------------------------

def _scope(tmp_path):
    root, world = tmp_path / "proj", tmp_path / "world"
    agent = root / "agents" / "a1"
    (agent / "sessions" / SID).mkdir(parents=True)
    (world / "knowledge" / "tree").mkdir(parents=True)
    scope = cr.Scope(root, world, agent, "a1", ())
    summary = world / "knowledge" / "tree" / "_summary.json"
    summary.write_text('{"nodes": {}}', encoding="utf-8")
    return scope, cr.normalize_path(summary), summary


def _handed_and_read(scope, norm):
    """What the loader and the model do: check-file --stamp prints the path, the model Reads it."""
    rc, out, _ = cr.run_check_file(scope, [norm], session_id=SID, stamp=True)
    assert (rc, out) == (0, norm + "\n")
    cr.run_record(scope, norm, session_id=SID)
    assert norm in cr.read_tracker(scope, session_id=SID)


def _replace(path, data):
    """A writer that renames a new file into place, as _tree_summary.write_if_changed does."""
    tmp = path.with_name(path.name + ".other.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def test_keep_if_stamped_keeps_the_entry_while_the_file_is_the_handed_copy(tmp_path):
    scope, norm, summary = _scope(tmp_path)
    _handed_and_read(scope, norm)
    os.utime(summary)                                          # the unchanged-rebuild touch
    assert cr.run_invalidate(scope, norm, session_id=SID, keep_if_stamped=True) == cr.PASS
    assert norm in cr.read_tracker(scope, session_id=SID)
    assert cr.run_check_file(scope, [norm], session_id=SID, stamp=True)[1] == ""


@pytest.mark.parametrize("rewrite", ["other bytes", "same bytes, new file", "in place"])
def test_keep_if_stamped_drops_the_entry_once_the_file_is_not_the_handed_copy(tmp_path, rewrite):
    scope, norm, summary = _scope(tmp_path)
    _handed_and_read(scope, norm)
    if rewrite == "other bytes":
        _replace(summary, b'{"nodes": {"b": 1}}')            # another agent's rebuild, its own tracker
    elif rewrite == "same bytes, new file":
        _replace(summary, summary.read_bytes())               # e.g. an A-B-A: the model may hold B
    else:
        summary.write_bytes(b'{"nodes": {"c": 1}}')           # edited by hand
    cr.run_invalidate(scope, norm, session_id=SID, keep_if_stamped=True)
    assert norm not in cr.read_tracker(scope, session_id=SID)
    assert cr.run_check_file(scope, [norm], session_id=SID)[1] == norm + "\n"


@pytest.mark.parametrize("stamps", ["missing", "corrupt", "another session"])
def test_any_doubt_about_the_stamp_invalidates(tmp_path, stamps):
    scope, norm, summary = _scope(tmp_path)
    _handed_and_read(scope, norm)
    sp = cr.stamp_path(scope, SID)
    assert sp.parent == (scope.agent_dir / "sessions" / SID) and sp.exists()
    if stamps == "missing":
        sp.unlink()
    elif stamps == "corrupt":
        sp.write_text("{trunc", encoding="utf-8")
    else:
        data = json.loads(sp.read_text(encoding="utf-8"))
        data["session"] = "someone-else"
        sp.write_text(json.dumps(data), encoding="utf-8")
    cr.run_invalidate(scope, norm, session_id=SID, keep_if_stamped=True)
    assert norm not in cr.read_tracker(scope, session_id=SID)


def test_plain_invalidate_and_check_file_are_unchanged(tmp_path):
    scope, norm, summary = _scope(tmp_path)
    assert cr.run_check_file(scope, [norm], session_id=SID) == (0, norm + "\n", "")
    assert not cr.stamp_path(scope, SID).exists()              # no --stamp, no stamps file
    cr.run_record(scope, norm, session_id=SID)                 # a whole Read stamps the copy it handed over
    stamped = cr.stamp_path(scope, SID).read_bytes()
    summary.write_bytes(b'{"nodes": {"x": 1}}')                # so that a stamp taken now would differ
    assert cr.run_check_file(scope, [norm], session_id=SID, stamp=True)[1] == ""  # prints nothing,
    assert cr.stamp_path(scope, SID).read_bytes() == stamped   # so stamps nothing
    cr.run_invalidate(scope, norm, session_id=SID)             # no flag: removes as before
    assert norm not in cr.read_tracker(scope, session_id=SID)


# ---------------------------------------------------------------------------
# load-tree-summary.sh end to end
# ---------------------------------------------------------------------------

STAGED = ("load-tree-summary.sh", "_paths.sh", "_platform.sh", "_tree_summary.py", "context-reads.py",
          "context_reads.py", "_context_reads_fast.py", "_paths.py", "_path_roots.py")
STUB_TREE_READ = '#!/usr/bin/env bash\nset -euo pipefail\ncat "$TREE_SUMMARY_FIXTURE"\n'


@pytest.fixture
def staged(tmp_path):
    if not str(tmp_path).isascii():
        pytest.skip("a scratch path the bash reader does not serve")
    root, world = tmp_path / "proj", tmp_path / "world"
    scripts = root / "core" / "scripts"
    scripts.mkdir(parents=True)
    (root / "core" / "config" / "conventions").mkdir(parents=True)
    for name in STAGED:
        shutil.copyfile(SCRIPTS / name, scripts / name)
    (scripts / "tree-read.sh").write_text(STUB_TREE_READ, encoding="utf-8", newline="")
    agent = root / "agents" / "a1"
    (agent / "sessions" / SID).mkdir(parents=True)
    (agent / "local-paths.conf").write_text("WORLD_PATH=%s\nMETA_PATH=%s\n" % (
        world.as_posix(), (tmp_path / "meta").as_posix()), encoding="utf-8", newline="")
    tree = world / "knowledge" / "tree"
    tree.mkdir(parents=True)
    (tmp_path / "meta").mkdir()
    (tree / "_tree.yaml").write_text("nodes: {}\n", encoding="utf-8")
    fixture = tmp_path / "fixture.json"
    own = ("WORLD_DIR", "META_DIR", "AGENT_DIR", "PROJECT_ROOT", "CORE_ROOT")
    env = {k: v for k, v in os.environ.items()
           if k not in hd.PATH_ENV_NAMES + own and not k.startswith(("MIND_", "HOOK_"))}
    env.update(STORAGE_BACKEND="local", MIND_AGENT="a1", MIND_SID=SID,
               TREE_SUMMARY_FIXTURE=str(fixture), PYTHONPATH=str(SCRIPTS))

    class Staged:
        summary = tree / "_summary.json"
        source = fixture

        def gen(self, **kw):
            fixture.write_text(json.dumps(_payload(**kw)), encoding="utf-8")

        def tree_written(self):
            """A `_tree.yaml` write: newer than the summary, as `-nt` sees it."""
            t = time.time()
            if self.summary.exists():
                os.utime(self.summary, (t - 100, t - 100))
            os.utime(tree / "_tree.yaml", (t - 50, t - 50))

        def load(self):
            return subprocess.run([BASH, (scripts / "load-tree-summary.sh").as_posix()], env=env,
                                  capture_output=True, text=True, timeout=120)

        def read(self):
            """The model's Read of the path, as the PostToolUse record hook files it."""
            done = subprocess.run([sys.executable, str(scripts / "context-reads.py"), "record",
                                   "--session-id", SID, str(self.summary)],
                                  env=env, capture_output=True, text=True, timeout=120)
            assert done.returncode == 0, done.stderr

        def tracked(self):
            tracker = agent / "sessions" / SID / "body-context-reads.txt"
            text = tracker.read_text(encoding="utf-8") if tracker.exists() else ""
            return cr.normalize_path(self.summary) in text.splitlines()

    return Staged()


def _printed(done):
    assert done.returncode == 0, (done.returncode, done.stderr[-600:])
    return done.stdout.strip()


def test_loader_unchanged_rebuild_leaves_file_and_tracker_alone(staged):
    staged.gen(retrieval_count=0)
    assert _printed(staged.load()) == cr.normalize_path(staged.summary)
    staged.read()
    assert _printed(staged.load()) == ""                       # dedup, as before
    before, ino = staged.summary.read_bytes(), staged.summary.stat().st_ino

    staged.gen(retrieval_count=9)                              # a counter-only tree write
    staged.tree_written()
    assert _printed(staged.load()) == ""                       # no re-read asked for
    assert staged.summary.read_bytes() == before and staged.summary.stat().st_ino == ino
    assert staged.tracked()

    # The touch quietened `-nt`: the next call does not run the generator at all (it would fail).
    staged.source.unlink()
    assert _printed(staged.load()) == ""


def test_loader_changed_rebuild_updates_file_and_tracker(staged):
    staged.gen()
    staged.load()
    staged.read()
    before, ino = staged.summary.read_bytes(), staged.summary.stat().st_ino

    staged.gen(summary="alpha node, corrected")                # a projected field changed
    staged.tree_written()
    assert _printed(staged.load()) == cr.normalize_path(staged.summary)
    assert staged.summary.read_bytes() != before and staged.summary.stat().st_ino != ino
    assert not staged.tracked()                                # invalidated, so the model re-reads
    assert b"alpha node, corrected" in staged.summary.read_bytes()


def test_loader_re_hands_a_file_another_writer_replaced_even_when_the_bytes_now_match(staged):
    staged.gen()
    staged.load()
    staged.read()
    # Another agent on the box rebuilt the shared file after a real change (its own tracker only).
    staged.gen(extra_node=True)
    assert ts.main([str(staged.source), "--out", str(staged.summary)]) == 0
    staged.tree_written()                                      # then a counter-only write here
    assert _printed(staged.load()) == cr.normalize_path(staged.summary)   # bytes equal the disk, yet re-handed
    assert not staged.tracked()


def test_loader_generator_failure_keeps_file_and_tracker(staged):
    staged.gen()
    staged.load()
    staged.read()
    before = staged.summary.read_bytes()
    staged.source.write_text("{broken", encoding="utf-8")
    staged.tree_written()
    assert staged.load().returncode != 0
    assert staged.summary.read_bytes() == before and staged.tracked()
    staged.source.unlink()                                     # the generator itself fails
    staged.tree_written()
    assert staged.load().returncode != 0
    assert staged.summary.read_bytes() == before and staged.tracked()


def test_loader_deleted_summary_is_rebuilt_and_handed(staged):
    staged.gen()
    staged.load()
    staged.read()
    staged.summary.unlink()
    assert _printed(staged.load()) == cr.normalize_path(staged.summary)
    assert staged.summary.exists() and not staged.tracked()
