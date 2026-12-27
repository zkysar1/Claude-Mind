"""session-scratch-sweep.py - hermetic unit tests (; one temp home 2026-11-09).

Every path is injected: a throw-away project under tmp_path stands in for the
repo, its world dir and its agents dir. `now` is moved 40 days into the future so
files created by the test are old by ctime (which cannot be back-dated; on Windows
it is the creation time) and an entry is made "young" by setting its mtime to one
day before that `now`. Env's scratch is the one home, temp/scratch/<SID>; the
retired homes have their own tests.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_session_scratch_sweep.py -q
"""
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import _paths  # noqa: E402


def load_mod():
    spec = importlib.util.spec_from_file_location(
        "session_scratch_sweep", SCRIPT_DIR / "session-scratch-sweep.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


SW = load_mod()
NOW = time.time() + 40 * 86400
# A live scan exists: /proc on Linux, psutil on Windows.
HAVE_LIVE = os.path.isdir("/proc/self") or (os.name == "nt" and importlib.util.find_spec("psutil") is not None)
NOFOLLOW = os.utime in os.supports_follow_symlinks
LABEL = "temp/scratch/sid-aaa"


def _touch(p, t):
    if NOFOLLOW:
        os.utime(p, (t, t), follow_symlinks=False)
    elif not os.path.islink(p):         # Windows: utime would follow the link, so leave links alone
        os.utime(p, (t, t))


def set_age(path, days_ago):
    """mtime/atime of path and everything in it -> NOW - days_ago."""
    t = NOW - days_ago * 86400
    for root, dirs, files in os.walk(path):
        for n in dirs + files:
            _touch(os.path.join(root, n), t)
    _touch(path, t)


class Env:
    def __init__(self, tmp_path):
        self.root = tmp_path / "proj"
        self.world = self.root / "world"
        self.agents = self.root / "agents"
        self.adir = self.agents / "alpha"
        self.sessions = self.adir / "sessions"
        self.temp = self.adir / "temp"
        self.scratch = self.temp / "scratch" / "sid-aaa"
        self.graveyard = self.root / "core" / "logs" / "scratch-graveyard"
        for d in (self.world, self.scratch):
            d.mkdir(parents=True)
        (self.world / "aspirations.jsonl").write_text(
            json.dumps({"id": "asp-001", "note": "seed"}) + "\n", encoding="utf-8")

    def roots(self, sids=None):
        return SW.discover(self.adir, self.sessions, self.adir / "session", sids)

    def archives(self):
        """Every archive run the sweep made, wherever it put them: the box-local home, one folder per agent."""
        base = self.root / "core" / "logs" / "scratch-archive"
        return [p for a in (sorted(base.iterdir()) if base.is_dir() else []) if a.is_dir()
                for p in sorted(a.iterdir()) if p.name.startswith("scratch-archive-")]

    def archive_dir(self):
        runs = [p for p in self.archives() if p.parent.name == "alpha"]
        assert len(runs) == 1
        return runs[0]

    def deletions(self):
        p = self.temp / ".temp-decisions.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def entry(self, name, files=None, days_old=20):
        d = self.scratch / name
        d.mkdir()
        for rel, data in (files or {"out.log": "x" * 100}).items():
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(data, encoding="utf-8")
        set_age(d, days_old)
        return d

    def cite(self, text, store="aspirations.jsonl"):
        with open(self.world / store, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"id": "g-1", "outcome_note": text}) + "\n")

    def patch(self, monkeypatch):
        # main() runs `from _paths import ...` at call time, which resolves through sys.modules. A sibling
        # test that purged _paths leaves a fresh module there, and patching this file's collection-time
        # binding alone then misses it (13 of 26 red inside a one-process leg, green solo; guard-1415).
        monkeypatch.setitem(sys.modules, "_paths", _paths)
        monkeypatch.setattr(_paths, "PROJECT_ROOT", self.root)
        monkeypatch.setattr(_paths, "WORLD_DIR", self.world)
        monkeypatch.setattr(_paths, "agents_root", lambda: self.agents)
        monkeypatch.setattr(_paths, "agent_sessions_root", lambda name: self.agents / name / "sessions")

    def run(self, monkeypatch, *argv):
        self.patch(monkeypatch)
        return SW.main(["--agent", "alpha", *argv], now=NOW)


def tree_state(root):
    out = {}
    for r, dirs, files in os.walk(root):
        for n in dirs + files:
            p = os.path.join(r, n)
            out[os.path.relpath(p, root)] = (os.path.islink(p), os.path.getsize(p) if os.path.isfile(p) else -1)
    return out


def verdicts(capsys_out):
    rows = {}
    for line in capsys_out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0] in ("delete", "delete-rebuildable", "archive-then-delete", "hold-then-delete", "keep-young",
                                           "keep-live", "keep-cited-no-archive", "keep-symlink", "keep-pinned"):
            rows[parts[0]] = int(parts[1])
    return rows


# -- dry run ------------------------------------------------------------------

def test_dry_run_changes_nothing_and_counts_verdicts(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("old-uncited")
    env.entry("fresh", days_old=1)
    before = tree_state(env.root)
    assert env.run(monkeypatch) == 0
    out = capsys.readouterr().out
    assert "DRY RUN (nothing changed)" in out
    assert verdicts(out) == {"delete": 1, "keep-young": 1}
    assert tree_state(env.root) == before


def test_a_young_entry_named_by_a_store_carries_its_cited_by_on_a_dry_run(tmp_path, monkeypatch, capsys):
    """: a keep-young row that a durable store names must show what the first armed
    run will copy — cited_by populated, and the dry-run report saying so. A young row used to
    fall out of annotate() with cited_by [] and git_risk None, so a dry run could not tell
    whether its first armed run would copy it (the archive cap then decides)."""
    env = Env(tmp_path)
    env.entry("old-uncited")                                    # an old entry exists: the corpus is read at all
    env.entry("young-named", days_old=1)
    env.cite("scratch notes about young-named/out.log")          # a durable store names the young entry
    assert env.run(monkeypatch) == 0
    out = capsys.readouterr().out
    assert verdicts(out) == {"delete": 1, "keep-young": 1}       # old-uncited deletes, young-named is kept
    assert "young-named" in out and "keep-young" in out          # the report names the entry
    env.run(monkeypatch, "--format", "json")
    doc = json.loads(capsys.readouterr().out)
    young = [e for e in doc["entries"] if e["verdict"] == "keep-young"]
    assert len(young) == 1
    assert young[0]["cited_by"], "a keep-young row named by a durable store must carry its cited_by"


def test_the_report_flags_a_young_named_row_over_the_copy_thresholds(tmp_path, monkeypatch, capsys):
    """: the dry run must name a young row a durable store cites when it holds over
    50,000 files or over 1 GiB, so the arming review sees what the first armed run will copy."""
    env = Env(tmp_path)
    env.entry("old-uncited")
    env.entry("young-big", {"blob.bin": "x"}, days_old=1)
    env.cite("scratch notes about young-big/blob.bin")
    monkeypatch.setattr(SW, "GIB", 64)                  # the 100-byte blob is now "over 1 GiB"; cap 2.0*64 B still fits it
    assert env.run(monkeypatch) == 0
    out = capsys.readouterr().out
    assert "young entries named by a durable store: 1" in out
    assert "over 50,000 files or 1 GiB" in out and "young-big" in out
    # With GIB patched to 64 the whole tree also exceeds the cap, so the OVER CAP line is expected
    # here; the point of the test is that the big-row line names young-big.


def test_age_gate_uses_newest_touch_in_the_tree(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("mostly-old", {"a.txt": "a", "sub/b.txt": "b"})
    os.utime(d / "sub" / "b.txt", (NOW - 86400, NOW - 86400))      # one fresh file keeps the whole entry
    assert env.run(monkeypatch) == 0
    assert verdicts(capsys.readouterr().out) == {"keep-young": 1}


def test_ctime_keeps_a_copy_that_preserved_old_mtimes(tmp_path):
    p = tmp_path / "copied"
    p.mkdir()
    (p / "f").write_text("x")
    set_age(p, 365)                                   # mtime a year old, ctime is real "now"
    w = SW.walk_entry(str(p))
    assert w["newest"] >= time.time() - 5             # ctime wins: the copy is NOT old
    assert w["newest_mtime"] < time.time() - 300 * 86400


# -- citations ----------------------------------------------------------------

def test_cited_entry_is_archived_only_while_the_archive_home_is_usable(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("it559")
    env.cite("evidence in agents/alpha/temp/scratch/x/it559/out.log")
    assert env.run(monkeypatch) == 0
    assert verdicts(capsys.readouterr().out) == {"archive-then-delete": 1}
    monkeypatch.setattr(SW, "dest_check", lambda *a: "archive destination is not writable")
    assert env.run(monkeypatch) == 0
    out = capsys.readouterr().out
    assert verdicts(out) == {"hold-then-delete": 1} and "archive: UNAVAILABLE" in out    # moved aside whole, not left to grow


def test_token_match_is_whole_token_only(tmp_path):
    env = Env(tmp_path)
    env.cite("see scratch/loop25/x and scratch/myloop2/y and scratch/loop2.")
    plan = SW.corpus_plan(env.world, env.agents)
    cited, stats = SW.scan_citations({"loop2", "loop25", "loop"}, plan, "asp-001")
    assert set(cited) == {"loop2", "loop25"}          # loop2 via the trailing period, not via loop25 or myloop2
    assert stats["control_ok"] is True


def test_loose_stores_need_the_word_scratch_on_the_line(tmp_path):
    env = Env(tmp_path)
    (env.world / "notes.md").write_text("run it559 again\nsee scratch/it560/log\n", encoding="utf-8")
    cited, _ = SW.scan_citations({"it559", "it560"}, SW.corpus_plan(env.world, env.agents), "asp-001")
    assert set(cited) == {"it560"}


def test_plain_stores_count_any_token_hit(tmp_path):
    env = Env(tmp_path)
    env.cite("it559 produced the numbers")                      # no 'scratch' on the line, aspirations is plain
    cited, _ = SW.scan_citations({"it559"}, SW.corpus_plan(env.world, env.agents), "asp-001")
    assert "it559" in cited and cited["it559"]["sources"] == ["world/aspirations.jsonl"]


def test_unverified_corpus_fails_closed(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    (env.world / "aspirations.jsonl").unlink()                  # no control token can be found
    d = env.entry("old-uncited")
    assert env.run(monkeypatch) == 0
    out = capsys.readouterr().out
    assert verdicts(out) == {"archive-then-delete": 1}          # every old entry counts as cited ...
    assert "citation scan not verified" in out
    assert env.run(monkeypatch, "--apply") == 3                 # ... and --apply is refused outright
    assert "citation scan could not be verified" in capsys.readouterr().err and d.exists()


def test_the_temp_decision_log_never_counts_as_a_citation(tmp_path):
    env = Env(tmp_path)
    (env.temp / ".temp-decisions.jsonl").write_text(json.dumps(
        {"item": "temp/scratch/sid-old/w2", "event": "deleted", "lane": "scratch"}) + "\n", encoding="utf-8")
    (env.temp / "report.md").write_text("see temp/scratch/sid-aaa/w3/out.log\n", encoding="utf-8")
    cited, _ = SW.scan_citations({"w2", "w3"}, SW.corpus_plan(env.world, env.agents), "asp-001")
    assert set(cited) == {"w3"}                       # a temp working doc cites; the sweep's own log does not


def test_names_the_token_regex_cannot_see_use_substring_fallback(tmp_path):
    env = Env(tmp_path)
    env.cite("kept scratch/my dir/file")
    cited, _ = SW.scan_citations({"my dir"}, SW.corpus_plan(env.world, env.agents), "asp-001")
    assert "my dir" in cited


@pytest.mark.parametrize("shape", ["world-deep-dir", "world-long-file", "agent-deep-dir"])
def test_a_citation_in_a_file_past_max_path_counts(tmp_path, shape):
    # Tree nodes sit past MAX_PATH (260) on a Windows box. A plain walk skips a dir it cannot list
    # without a word and cannot open a long file it does list, so the citation never counted.
    env = Env(tmp_path)
    if shape.startswith("world"):
        base, label = env.world / "knowledge" / "tree", os.path.join("world/knowledge", "tree")
    else:
        base, label = env.adir / "journal", os.path.join("agents/alpha", "journal")
    if shape == "world-long-file":
        rel = "n" * (275 - len(str(base)) - 4) + ".md"          # the dir is short, the file is not
    else:
        rel = deep_rel(base, 280)                                # the deepest dirs are past 260 too
    os.makedirs(os.path.dirname(xp(base / rel)), exist_ok=True)
    with open(xp(base / rel), "w", encoding="utf-8") as fh:
        fh.write("evidence in scratch/it559/out.log\n")
    cited, stats = SW.scan_citations({"it559"}, SW.corpus_plan(env.world, env.agents), "asp-001")
    assert cited.get("it559", {}).get("sources") == [os.path.join(label, rel)]
    assert stats["unreadable"] == 0 and stats["control_ok"] is True


# -- live holders, symlinks, kinds -------------------------------------------

@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_running_process_inside_an_entry_keeps_it(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("held")
    env.entry("free")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=str(d))
    try:
        time.sleep(1.0)
        assert env.run(monkeypatch) == 0
        assert verdicts(capsys.readouterr().out) == {"keep-live": 1, "delete": 1}
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.skipif(os.name != "nt", reason="MSYS spellings exist only on Windows")
def test_norm_reads_msys_and_case_variants_as_one_path():
    # A made-up folder name. A real workspace name is rewritten by the seed transform in
    # only one of its spellings, so the plant would ship the other and the two sides differ.
    assert SW._norm("/c/Work/X/y") == SW._norm("C:\\work\\x\\Y")


def try_symlink(target, link):
    """True when the link was made; Windows without the privilege cannot make one."""
    try:
        os.symlink(target, link)
        return True
    except (OSError, NotImplementedError):
        return False


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_top_level_symlink_is_never_followed(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious").write_text("keep me")
    if not try_symlink(outside, env.scratch / "link"):
        pytest.skip("symlinks unavailable here")
    assert env.run(monkeypatch, "--apply") == 0
    assert "keep-symlink" in capsys.readouterr().out
    assert (outside / "precious").read_text() == "keep me" and os.path.islink(env.scratch / "link")


def test_kinds_snapshot_root_git_checkout_and_plain_dir(tmp_path):
    env = Env(tmp_path)
    snap = env.entry("snap", {"repo/core/scripts/m%d.py" % i: "x" for i in range(SW.SNAPSHOT_PY_MIN)})
    gitd = env.entry("co", {"repo/.git/HEAD": "ref: refs/heads/main\n", "repo/a.txt": "a"})
    plain = env.entry("plain", {"a.txt": "a"})
    kinds = {n: SW.kind_of(str(p), SW.walk_entry(str(p))) for n, p in
             (("snap", snap), ("co", gitd), ("plain", plain))}
    assert kinds == {"snap": "snapshot-root", "co": "git-checkout", "plain": "iteration-dir"}


@pytest.mark.skipif(os.name == "nt", reason="scandir reports st_nlink 0 on Windows; disk bytes over-count there")
def test_hard_links_count_files_twice_but_disk_once(tmp_path):
    d = tmp_path / "hl"
    d.mkdir()
    (d / "a").write_text("y" * 8192)
    os.link(d / "a", d / "b")
    w = SW.walk_entry(str(d))
    assert w["files"] == 2 and w["bytes"] == 2 * 8192
    one = SW._disk(os.stat(d / "a"))
    assert w["disk_bytes"] == one


# -- the junction predicate, on every platform --------------------------------
# stat.IO_REPARSE_TAG_MOUNT_POINT exists only on Windows. _junction named it before it knew the lstat
# result carried a tag, so off Windows every walk, discover and main call died with AttributeError
# (measured 2026-11-12 on a Linux box: the sweep never reached its dry run). These tests stand in for
# the lstat result and for the constant, so each branch runs on whichever platform runs the suite.

MOUNT_POINT_TAG = 0xA0000003        # what Windows reports for a directory junction
SYMLINK_TAG = 0xA000000C


class _Lstat:
    """An lstat result cut down to the one field _junction reads; with no tag the field is left
    off, as it is on every platform but Windows."""
    def __init__(self, tag=None):
        if tag is not None:
            self.st_reparse_tag = tag


def test_junction_is_false_without_a_reparse_tag_even_when_the_constant_is_absent(monkeypatch):
    monkeypatch.delattr(SW.stat, "IO_REPARSE_TAG_MOUNT_POINT", raising=False)
    assert SW._junction(_Lstat()) is False


def test_junction_is_false_for_a_real_lstat_of_a_file_and_a_directory(tmp_path):
    f = tmp_path / "plain.txt"
    f.write_text("x")
    assert SW._junction(os.lstat(f)) is False and SW._junction(os.lstat(tmp_path)) is False


def test_junction_is_true_only_for_the_mount_point_tag(monkeypatch):
    monkeypatch.setattr(SW.stat, "IO_REPARSE_TAG_MOUNT_POINT", MOUNT_POINT_TAG, raising=False)
    assert SW._junction(_Lstat(MOUNT_POINT_TAG)) is True
    assert SW._junction(_Lstat(SYMLINK_TAG)) is False       # a symlink is _is_link's S_ISLNK branch
    assert SW._junction(_Lstat(0)) is False                 # a Windows file that is no reparse point


# -- the layout names come from _paths () -----------------------------------

def test_the_corpus_plan_reads_the_layout_names_from_the_constants(tmp_path, monkeypatch):
    """Rename the layout in _paths and the sweep follows it. AGENT_SKIP_DIRS is computed at
    import, so the module is loaded fresh after the patch. The old spellings stop being
    layout: scratch under a new session dir is never read, and a dir that only carries an old
    name is an ordinary one."""
    monkeypatch.setattr(_paths, "SESSIONS_DIRNAME", "runs")
    monkeypatch.setattr(_paths, "SESSION_DIRNAME", "state")
    sw = load_mod()
    agents = tmp_path / "agents"
    for rel in ("a1/runs/sid1/wm.yaml",              # a session dir's own top-level file: live state
                "a1/runs/sid1/scratch/deep.md",      # scratch: never read
                "a1/state/note.md",                  # the cross-session dir: live state
                "a1/sessions/old.md"):               # no longer a layout dir: read like any other
        p = agents / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    labels = {label.replace("\\", "/") for _, _, label in sw.corpus_plan(None, agents)}
    assert {"agents/a1/runs/sid1/wm.yaml", "agents/a1/state/note.md",
            "agents/a1/sessions/old.md"} <= labels
    assert "agents/a1/runs/sid1/scratch/deep.md" not in labels


# -- junctions (Windows) ------------------------------------------------------
# Python reports a junction as a plain directory (S_ISDIR, os.path.islink false), so os.walk descends
# into one even with followlinks=False. Before the fix the walk counted a junction's target as the
# entry's own and the graveyard delete emptied it (measured 2026-11-10 on the desktop box).

WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="directory junctions exist only on Windows")


def make_junction(target, link):
    """A junction at `link` -> `target`. Unlike a symlink it needs no privilege, so every Windows
    box can make one; the target must exist when it is made."""
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


def outside_dir(tmp_path):
    """A directory outside every scratch root, holding two files a sweep must never touch."""
    out = tmp_path / "outside"
    (out / "sub").mkdir(parents=True)
    (out / "t1.txt").write_text("precious")
    (out / "sub" / "t2.txt").write_text("precious")
    return out


def intact(out):
    return (out / "t1.txt").read_text() == "precious" and (out / "sub" / "t2.txt").read_text() == "precious"


def junction_entry(env, tmp_path, name="jx"):
    """An old entry holding one real file, a junction to outside_dir and a dangling junction. The
    junctions come after the entry is aged, since set_age walks into a junction; their own times
    (the real now) are 40 days before NOW, so the entry stays old."""
    out = outside_dir(tmp_path)
    d = env.entry(name, {"real.txt": "entry data"})
    make_junction(out, d / "link")
    gone = tmp_path / "gone"
    gone.mkdir()
    make_junction(gone, d / "gone")
    gone.rmdir()                                    # leaves d/gone dangling
    return d, out


@WINDOWS_ONLY
def test_a_junction_counts_as_one_link_and_never_as_its_target(tmp_path):
    env = Env(tmp_path)
    d, _ = junction_entry(env, tmp_path)
    w = SW.walk_entry(str(d))
    # walked into, the dangling one was also unreadable, which held its entry back for good
    assert (w["files"], w["bytes"], w["other"], w["unreadable"]) == (1, 10, 2, 0)


@WINDOWS_ONLY
def test_remove_tree_removes_a_junction_and_never_its_target(tmp_path):
    env = Env(tmp_path)
    d, out = junction_entry(env, tmp_path)
    assert SW.remove_tree(str(d)) == []
    assert not os.path.lexists(d) and intact(out)
    make_junction(out, tmp_path / "bare")           # a junction handed over as the tree itself
    assert SW.remove_tree(str(tmp_path / "bare")) == []
    assert not os.path.lexists(tmp_path / "bare") and intact(out)


def _read_only_like_git(path):
    """A file the way git leaves its objects: read-only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    os.chmod(path, stat.S_IREAD)


def _windows_refuses_read_only(monkeypatch):
    """Windows will not unlink a read-only file (WinError 5). Say so on every OS, so these tests have
    teeth on Linux too: a platform branch the Linux suite never takes hides its defects."""
    real = os.unlink

    def unlink(p, *a, **k):
        if not os.lstat(p).st_mode & stat.S_IWRITE:
            raise PermissionError(13, "[WinError 5] Access is denied", p)
        return real(p, *a, **k)
    monkeypatch.setattr(os, "unlink", unlink)


def test_remove_tree_deletes_a_read_only_file_such_as_a_git_object(tmp_path, monkeypatch):
    # git writes .git/objects/* read-only. A scratch entry holding a checkout could never be deleted, and
    # its graveyard run never drained (5,995 errors across 5 runs, measured 2026-11-30)
    _read_only_like_git(tmp_path / "repo" / ".git" / "objects" / "1b" / "e17ae9c9b9985092")
    _windows_refuses_read_only(monkeypatch)
    assert SW.remove_tree(str(tmp_path / "repo")) == []
    assert not (tmp_path / "repo").exists()


def test_graveyard_gc_drains_a_run_that_holds_a_git_checkout(tmp_path, monkeypatch):
    base = tmp_path / "gy"
    run = base / ("scratch-sweep-alpha-" + time.strftime("%Y%m%dT%H%M%S", time.gmtime(NOW - 8 * 86400)))
    _read_only_like_git(run / "tombstones" / "sessions" / "s" / "scratch" / "rv1" / "repo" / ".git" / "objects" / "1b" / "e17a")
    _windows_refuses_read_only(monkeypatch)
    done = SW.gc_graveyard(base, NOW, 7, apply=True)
    assert (done["runs"], done["errors"]) == (1, 0)
    assert not run.exists()


def test_remove_tree_never_clears_the_read_only_bit_of_a_link(tmp_path, monkeypatch):
    """The retry chmods the file it could not delete, and chmod follows a link to its target: a link
    must never get it. A regular file stands in for the link, so no symlink privilege is needed."""
    f = tmp_path / "tree" / "link"
    _read_only_like_git(f)
    _windows_refuses_read_only(monkeypatch)
    monkeypatch.setattr(SW, "_is_link", lambda p: os.path.basename(p) == "link")
    errors = SW.remove_tree(str(tmp_path / "tree"))
    assert any("Access is denied" in e for e in errors)
    assert f.exists() and not f.stat().st_mode & stat.S_IWRITE


@WINDOWS_ONLY
def test_a_junction_root_is_never_swept_and_a_top_level_junction_is_never_walked(tmp_path):
    env = Env(tmp_path)
    out = outside_dir(tmp_path)
    make_junction(out, env.temp / "scratch" / "sid-jjj")      # where a <SID> root would be
    make_junction(out, env.scratch / "toplink")                # a top-level entry
    assert "temp/scratch/sid-jjj" not in [label for label, _ in env.roots()]
    got = {(e["session"], e["name"]): (e["kind"], e["files"]) for e in SW.enumerate_entries(env.roots())}
    assert got == {("temp/scratch", "sid-jjj"): ("symlink", 0), (LABEL, "toplink"): ("symlink", 0)}


@WINDOWS_ONLY
def test_a_junction_temp_is_never_swept(tmp_path):
    adir, elsewhere = tmp_path / "agent", tmp_path / "elsewhere"
    (elsewhere / "scratch" / "sid-q").mkdir(parents=True)
    adir.mkdir()
    make_junction(elsewhere, adir / "temp")
    assert SW.discover(adir, adir / "sessions", adir / "session") == []


@WINDOWS_ONLY
@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_an_archived_entry_records_its_junctions_and_the_graveyard_never_empties_a_target(
        tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d, out = junction_entry(env, tmp_path)
    env.cite("evidence in scratch/jx/real.txt")
    assert env.run(monkeypatch, "--apply") == 0
    assert "applied: 1 of 1 planned entries moved to the graveyard" in capsys.readouterr().out
    adir = env.archive_dir()
    assert sorted(os.listdir(adir / LABEL / "jx")) == ["real.txt"]     # recorded, not copied
    assert sums_ok(adir)
    receipt = (adir / "RECEIPT.md").read_text()
    assert "status: COMPLETE" in receipt and "jx/link -> " in receipt and "jx/gone -> " in receipt
    run = only_run_dir(env.graveyard)
    res = [json.loads(x) for x in (run / "results.jsonl").read_text().splitlines()]
    assert res[0]["outcome"] == "deleted" and sorted(res[0]["archive"]["junctions"]) == ["gone", "link"]
    gc = SW.gc_graveyard(env.graveyard, NOW + 8 * 86400, 7, apply=True)  # the tombstone's link is live
    assert (gc["runs"], gc["errors"]) == (1, 0) and not run.exists() and intact(out)


# -- git risk -----------------------------------------------------------------

def _git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, env=env)


def test_git_risk_dirty_unpushed_and_clean(tmp_path):
    bare = tmp_path / "remote.git"
    bare.mkdir()
    _git(bare, "init", "-q", "--bare", "-b", "main")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "f").write_text("1")
    _git(repo, "add", "f")
    _git(repo, "commit", "-q", "-m", "one")
    assert SW.git_risk(str(repo)) == "unpushed-commits"          # no remote ref contains the commit
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-q", "origin", "main")
    assert SW.git_risk(str(repo)) is None
    (repo / "f").write_text("2")
    assert SW.git_risk(str(repo)) == "uncommitted-changes"
    assert SW.git_risk(str(tmp_path / "not-a-repo")) == "git-status-failed"


def _pushed_clone(tmp_path, name, files=None):
    """A standalone clone whose one commit is on a remote ref: git_risk reads it clean."""
    bare = tmp_path / (name + "-remote.git")
    bare.mkdir()
    _git(bare, "init", "-q", "--bare", "-b", "main")
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for rel, data in (files or {"f": "1"}).items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "one")
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-q", "origin", "main")
    return repo


def test_git_risk_reads_a_detached_head_commit_and_a_stash(tmp_path):
    # `git log --branches` walks refs/heads only: both states read clean there (guard-7903)
    repo = _pushed_clone(tmp_path, "worktree-lookalike")      # .git is a directory: a clone, whatever its name
    assert SW.git_risk(str(repo)) is None
    (repo / "f").write_text("2")
    _git(repo, "stash", "push", "-q")                         # the tree is clean again; the work sits in refs/stash
    assert SW.git_risk(str(repo)) == "unpushed-commits"
    _git(repo, "stash", "drop", "-q")
    assert SW.git_risk(str(repo)) is None                     # the stash was the cause
    _git(repo, "checkout", "-q", "--detach")
    (repo / "f").write_text("3")
    _git(repo, "commit", "-q", "-am", "work on no branch")
    assert SW.git_risk(str(repo)) == "unpushed-commits"


def test_git_risk_of_a_linked_worktree_is_its_own_not_the_shared_clones(tmp_path):
    base = _pushed_clone(tmp_path, "base")
    _git(base, "checkout", "-q", "-b", "side")
    (base / "f").write_text("side")
    _git(base, "commit", "-q", "-am", "unpushed work on another branch")
    _git(base, "checkout", "-q", "main")
    assert SW.git_risk(str(base)) == "unpushed-commits"       # the shared clone holds it
    wt = tmp_path / "clone-lookalike"
    _git(base, "worktree", "add", "-q", "--detach", str(wt), "main")
    assert (wt / ".git").is_file()                            # a linked worktree: .git is a file
    assert SW.git_risk(str(wt)) is None                       # the worktree does not: its HEAD is on a remote ref
    (wt / "f").write_text("dirty")
    assert SW.git_risk(str(wt)) == "uncommitted-changes"
    _git(wt, "commit", "-q", "-am", "work on a detached HEAD")
    assert SW.git_risk(str(wt)) == "unpushed-commits"
    on_branch = tmp_path / "wt-branch"
    _git(base, "worktree", "add", "-q", "-b", "feature", str(on_branch), "main")
    assert SW.git_risk(str(on_branch)) is None
    (on_branch / "f").write_text("feature")
    _git(on_branch, "commit", "-q", "-am", "work on its own branch")
    assert SW.git_risk(str(on_branch)) == "unpushed-commits"


def test_git_risk_reads_every_branch_of_a_submodule_checkout(tmp_path):
    # A submodule's .git is a file too, but its git dir is its own: nothing else holds its branches, so
    # it is judged like a clone. Only a worktree whose git dir is not the common dir is judged by its HEAD.
    _pushed_clone(tmp_path, "mod-src")
    sup = _pushed_clone(tmp_path, "super")
    _git(sup, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
         str(tmp_path / "mod-src-remote.git"), "mod")
    _git(sup, "commit", "-q", "-m", "add the submodule")
    mod = sup / "mod"
    assert (mod / ".git").is_file() and SW.git_risk(str(mod)) is None
    _git(mod, "checkout", "-q", "-b", "side")
    (mod / "f").write_text("side")
    _git(mod, "commit", "-q", "-am", "unpushed work on a branch that is not checked out")
    _git(mod, "checkout", "-q", "main")
    assert SW.git_risk(str(mod)) == "unpushed-commits"


def test_git_risk_fails_closed_when_git_cannot_say_where_its_dirs_are(tmp_path, monkeypatch):
    repo = _pushed_clone(tmp_path, "repo")
    real = subprocess.run

    def no_rev_parse(cmd, *a, **kw):                          # the repo vanishes between `status` and `rev-parse`
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="fatal: not a git repository")
        return real(cmd, *a, **kw)
    monkeypatch.setattr(SW.subprocess, "run", no_rev_parse)
    assert SW.git_risk(str(repo)) == "git-log-failed"         # kept, never read as clean and never a crash


def test_dirty_git_checkout_is_archived_even_when_uncited(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("co", {"a.txt": "a"})
    _git(d, "init", "-q", "-b", "main")
    (d / "a.txt").write_text("changed")
    set_age(d, 20)
    assert env.run(monkeypatch) == 0
    assert verdicts(capsys.readouterr().out) == {"archive-then-delete": 1}


def _refs(repo):
    """Every ref's object name: the list main() reads from the primary checkout."""
    return subprocess.run(["git", "-C", str(repo), "for-each-ref", "--format=%(objectname)"],
                          check=True, capture_output=True, text=True).stdout.split()


def _release_tag_clone(primary, remote, dest):
    """Give `primary` a release tag on a commit no branch holds, push the tag to `remote` and clone `remote`
    into `dest`: a clone fetches tags, and no remote-tracking ref holds that commit (rb-101776)."""
    _git(primary, "checkout", "-q", "-b", "release")
    (primary / "f").write_text("release")
    _git(primary, "commit", "-q", "-am", "the release commit")
    _git(primary, "tag", "-a", "-m", "release", "v1")
    _git(primary, "checkout", "-q", "main")
    _git(primary, "branch", "-q", "-D", "release")
    _git(primary, "push", "-q", "origin", "v1")
    _git(dest.parent, "clone", "-q", str(remote), str(dest))
    return dest


def test_git_risk_reads_a_fetched_release_tag_the_primary_holds_as_clean(tmp_path):
    primary = _pushed_clone(tmp_path, "primary")
    clone = _release_tag_clone(primary, tmp_path / "primary-remote.git", tmp_path / "clone")
    assert SW.git_risk(str(clone)) == "unpushed-commits"            # the tag's commit is on no remote-tracking ref
    assert SW.git_risk(str(clone), held=_refs(primary)) is None    # the primary holds it: the move loses nothing
    absent = "0123456789abcdef0123456789abcdef01234567"            # git refuses a missing object outright
    assert SW.git_risk(str(clone), held=[absent] + _refs(primary)) is None
    assert SW.git_risk(str(clone), held=[absent]) == "unpushed-commits"


def test_git_risk_still_reads_a_commit_only_a_local_tag_holds(tmp_path):
    primary = _pushed_clone(tmp_path, "primary")
    clone = _release_tag_clone(primary, tmp_path / "primary-remote.git", tmp_path / "clone")
    _git(clone, "checkout", "-q", "--detach")
    (clone / "f").write_text("local")
    _git(clone, "commit", "-q", "-am", "tagged here and nowhere else")
    _git(clone, "tag", "local-only")
    _git(clone, "checkout", "-q", "main")                           # only the local tag holds that commit now
    assert SW.git_risk(str(clone), held=_refs(primary)) == "unpushed-commits"


def test_main_deletes_a_clean_clone_whose_tag_the_primary_checkout_holds(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)                                             # PROJECT_ROOT is env.root: make it the primary
    remote = tmp_path / "proj-remote.git"
    remote.mkdir()
    _git(remote, "init", "-q", "--bare", "-b", "main")
    _git(env.root, "init", "-q", "-b", "main")
    (env.root / "f").write_text("1")
    _git(env.root, "add", "f")
    _git(env.root, "commit", "-q", "-m", "one")
    _git(env.root, "remote", "add", "origin", str(remote))
    _git(env.root, "push", "-q", "origin", "main")
    d = env.entry("co", {"a.txt": "a"})
    _release_tag_clone(env.root, remote, d / "repo")
    set_age(d, 20)
    assert env.run(monkeypatch) == 0
    assert verdicts(capsys.readouterr().out) == {"delete": 1}       # not archive-then-delete


# -- destination checks -------------------------------------------------------

def test_dest_check_refusals(tmp_path):
    scratch = tmp_path / "s"
    scratch.mkdir()
    ok = tmp_path / "dest"
    ok.mkdir()
    assert SW.dest_check(tmp_path / "missing", [str(scratch)], 10).startswith("archive destination")
    assert SW.dest_check(ok, [str(scratch)], 10) is None
    inner = scratch / "inner"
    inner.mkdir()
    assert "inside a scratch dir" in SW.dest_check(inner, [str(scratch)], 10)
    assert "GiB free" in SW.dest_check(ok, [str(scratch)], 10 ** 18)


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_without_a_usable_archive_home_cited_entries_are_held_whole_and_the_rest_move(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    cited = env.entry("it559")
    plain = env.entry("old-uncited")
    env.cite("scratch/it559")
    monkeypatch.setattr(SW, "dest_check", lambda *a: "archive destination is not writable")
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    assert not cited.exists() and not plain.exists()
    assert not env.archives()                                    # nothing was copied
    hold = [p for p in env.graveyard.iterdir() if p.name.startswith("scratch-hold-alpha-")]
    sweep = [p for p in env.graveyard.iterdir() if p.name.startswith("scratch-sweep-alpha-")]
    assert len(hold) == 1 and len(sweep) == 1
    assert (hold[0] / "tombstones" / LABEL / "it559" / "out.log").is_file()
    assert (sweep[0] / "tombstones" / LABEL / "old-uncited" / "out.log").is_file()
    assert "status: COMPLETE" in (hold[0] / "RECEIPT.md").read_text(encoding="utf-8")
    why = {r["item"]: r["why"] for r in env.deletions()}
    assert "deleted after 30 days" in why[LABEL + "/it559"] and "deleted after 7 days" in why[LABEL + "/old-uncited"]


def test_archive_cap_keeps_what_does_not_fit(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    for name, days in (("big-a", 30), ("big-b", 20)):
        d = env.scratch / name
        d.mkdir()
        (d / "blob.bin").write_bytes(os.urandom(64 * 1024))    # random: no filesystem compresses it away
        set_age(d, days)
    env.cite("scratch/big-a and scratch/big-b")
    one = SW.walk_entry(str(env.scratch / "big-a"))["disk_bytes"]
    assert env.run(monkeypatch, "--format", "json", "--archive-cap-gib", str(1.5 * one / SW.GIB)) == 0
    doc = json.loads(capsys.readouterr().out)
    v = {e["name"]: e["verdict"] for e in doc["entries"]}
    assert v == {"big-a": "archive-then-delete", "big-b": "keep-cited-no-archive"}   # oldest first
    assert "archive cap" in [e for e in doc["entries"] if e["name"] == "big-b"][0]["reason"]


def test_an_over_cap_entry_does_not_stall_the_younger_cited_entries_behind_it(tmp_path, monkeypatch, capsys):
    # : the cap loop added a row's bytes to the running total BEFORE testing them, so a refused row
    # stayed in the total and every younger row after it was refused too, on every tick (a head-of-line stall).
    env = Env(tmp_path)
    for name, size, days in (("huge", 256 * 1024, 30), ("small-a", 32 * 1024, 20), ("small-b", 32 * 1024, 16)):
        d = env.scratch / name
        d.mkdir()
        (d / "blob.bin").write_bytes(os.urandom(size))          # random: no filesystem compresses it away
        set_age(d, days)
    env.cite("scratch/huge and scratch/small-a and scratch/small-b")
    small = SW.walk_entry(str(env.scratch / "small-a"))["disk_bytes"]
    cap = 3 * small                                             # holds both small rows, never the huge one
    assert SW.walk_entry(str(env.scratch / "huge"))["disk_bytes"] > cap
    assert env.run(monkeypatch, "--format", "json", "--archive-cap-gib", str(cap / SW.GIB)) == 0
    doc = json.loads(capsys.readouterr().out)
    v = {e["name"]: e["verdict"] for e in doc["entries"]}
    # the huge entry can never fit one run's cap, so it is moved aside whole instead of staying for good
    assert v == {"huge": "hold-then-delete", "small-a": "archive-then-delete", "small-b": "archive-then-delete"}
    assert "archive cap" in [e for e in doc["entries"] if e["name"] == "huge"][0]["reason"]


# -- roots: the one home and the retired ones ---------------------------------

def test_discover_finds_every_root_with_its_label(tmp_path):
    env = Env(tmp_path)
    (env.temp / "scratch" / "sid-bbb").mkdir()
    (env.sessions / "sid-old" / "scratch").mkdir(parents=True)
    (env.sessions / "sid-none").mkdir()                       # a session dir without scratch is no root
    (env.adir / "session" / "scratch").mkdir(parents=True)
    assert [label for label, _ in env.roots()] == [
        "temp/scratch/sid-aaa", "temp/scratch/sid-bbb", "temp/scratch",
        "sessions/sid-old/scratch", "session/scratch"]
    assert [label for label, _ in env.roots(["sid-old", "sid-aaa"])] == [
        "temp/scratch/sid-aaa", "sessions/sid-old/scratch"]


def test_loose_files_in_the_home_are_entries_but_sid_dirs_are_not(tmp_path):
    env = Env(tmp_path)
    (env.temp / "scratch" / "stray.log").write_text("x")
    entries = SW.enumerate_entries(env.roots())
    assert [(e["session"], e["name"]) for e in entries] == [("temp/scratch", "stray.log")]


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_retired_homes_are_drained_into_the_graveyard(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    old_sess = env.sessions / "sid-old" / "scratch" / "w2"
    old_state = env.adir / "session" / "scratch" / "probe"
    for d in (old_sess, old_state):
        d.mkdir(parents=True)
        (d / "x.log").write_text("x")
        set_age(d, 20)
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    assert not old_sess.exists() and not old_state.exists()
    tomb = only_run_dir(env.graveyard) / "tombstones"
    assert (tomb / "sessions" / "sid-old" / "scratch" / "w2" / "x.log").exists()
    assert (tomb / "session" / "scratch" / "probe" / "x.log").exists()
    assert sorted(r["item"] for r in env.deletions()) == ["session/scratch/probe", "sessions/sid-old/scratch/w2"]


def test_graveyard_gc_deletes_only_runs_older_than_the_window(tmp_path):
    base = tmp_path / "gy"

    def run(t):
        d = base / ("scratch-sweep-alpha-" + time.strftime("%Y%m%dT%H%M%S", time.gmtime(t)))
        (d / "tombstones").mkdir(parents=True)
        (d / "tombstones" / "f").write_text("x" * 10)
        return d
    old, young = run(NOW - 8 * 86400), run(NOW - 2 * 86400)
    other = base / "not-a-run"
    other.mkdir()
    dry = SW.gc_graveyard(base, NOW, 7, apply=False)
    assert (dry["runs"], dry["files"]) == (1, 1) and old.exists()
    done = SW.gc_graveyard(base, NOW, 7, apply=True)
    assert (done["runs"], done["errors"]) == (1, 0)
    assert not old.exists() and young.exists() and other.exists()


# -- apply --------------------------------------------------------------------

def xp(p):
    """p in the \\\\?\\ form on Windows, so the test itself reaches past MAX_PATH (260). Its own
    copy on purpose: a broken helper in the code under test must not also blind the checks."""
    s = os.path.abspath(os.fspath(p))
    return "\\\\?\\" + s if os.name == "nt" else s


def sums_ok(run_dir):
    raw = (run_dir / "SHA256SUMS").read_bytes()
    assert b"\r" not in raw                       # sha256sum -c reads a CR as part of the file name
    for line in raw.decode("utf-8").splitlines():
        sha, rel = line.split("  ", 1)
        with open(xp(run_dir / rel), "rb") as fh:                # an archived file can be past MAX_PATH
            assert hashlib.sha256(fh.read()).hexdigest() == sha
    return True


def only_run_dir(base):
    runs = [p for p in base.iterdir() if p.name.startswith("scratch-sweep-")]
    assert len(runs) == 1
    return runs[0]


def deep_rel(base, length):
    """A relative file path that puts its file about `length` characters deep under `base`."""
    segs = []
    while len(os.path.join(str(base), *segs, "d00000000", "f.txt")) <= length:
        segs.append("d%08d" % len(segs))
    return os.path.join(*segs, "f.txt")


def long_name(env):
    """An entry name that puts its tombstone (about 290 characters) and its archive copy (the
    graveyard spells an entry 62 characters longer, the archive 37) past MAX_PATH (260), while
    the entry itself stays inside the 248 a directory may have."""
    parent = env.graveyard / "scratch-sweep-alpha-20261110T000000" / "tombstones" / LABEL
    return "n" * max(8, 290 - len(str(parent)) - 1)


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_apply_archives_cited_entry_verifies_then_moves_it_aside(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("it559", {"a.txt": "alpha", "sub/b.bin": "b" * 5000, "sub/deeper/c.txt": "c"})
    os.makedirs(d / "empty-dir")
    have_link = try_symlink("a.txt", d / "link")
    set_age(d, 20)
    env.cite("evidence in scratch/it559/a.txt")
    assert env.run(monkeypatch, "--apply") == 0
    out = capsys.readouterr().out
    assert "applied: 1 of 1 planned entries moved to the graveyard" in out
    assert not d.exists()
    adir = env.archive_dir()
    arch = adir / LABEL / "it559"
    assert (arch / "a.txt").read_text() == "alpha" and (arch / "sub" / "b.bin").stat().st_size == 5000
    assert (arch / "empty-dir").is_dir() and (not have_link or os.readlink(arch / "link") == "a.txt")
    assert sums_ok(adir) and "status: COMPLETE" in (adir / "RECEIPT.md").read_text()
    assert not list(adir.rglob("*.partial"))
    run = only_run_dir(env.graveyard)
    assert (run / "tombstones" / LABEL / "it559" / "a.txt").read_text() == "alpha"
    assert "status: COMPLETE" in (run / "RECEIPT.md").read_text()
    res = [json.loads(x) for x in (run / "results.jsonl").read_text().splitlines()]
    assert res[0]["outcome"] == "deleted" and res[0]["archive"]["ok"] is True and res[0]["logged"] is True
    man = [json.loads(x) for x in (run / "manifest.jsonl").read_text().splitlines()]
    assert man[0]["name"] == "it559" and man[0]["verdict"] == "archive-then-delete"
    rows = env.deletions()
    assert [(r["item"], r["lane"], r["event"]) for r in rows] == [(LABEL + "/it559", "scratch", "deleted")]
    assert "archived to" in rows[0]["why"]


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_apply_moves_uncited_entries_aside_and_logs_each(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    old = env.entry("old-uncited")
    fresh = env.entry("fresh", days_old=1)
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    assert not old.exists() and fresh.exists()
    run = only_run_dir(env.graveyard)
    man = [json.loads(x) for x in (run / "manifest.jsonl").read_text().splitlines()]
    assert [m["name"] for m in man] == ["old-uncited"] and man[0]["files"] == 1 and man[0]["bytes"] == 100
    assert (run / "tombstones" / LABEL / "old-uncited" / "out.log").stat().st_size == 100
    assert (run / "RECEIPT.md").is_file()
    assert [r["item"] for r in env.deletions()] == [LABEL + "/old-uncited"]
    assert not env.archives()                                               # none needed


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_json_mode_prints_one_document_with_the_apply_summary(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("old-uncited")
    assert env.run(monkeypatch, "--apply", "--format", "json") == 0
    doc = json.loads(capsys.readouterr().out)                 # stdout holds exactly one document
    assert (doc["apply"]["moved"], doc["apply"]["unlogged"], doc["apply"]["not_moved"]) == (1, 0, [])
    assert doc["meta"]["live"]["available"] is True and doc["meta"]["archive"]["ok"] is True


@pytest.mark.skipif(os.name != "nt", reason="Windows refuses to move a dir holding an open file; Linux does not")
def test_an_open_file_makes_windows_refuse_the_move_and_the_entry_stays(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("busy")
    with open(d / "out.log", "rb"):                           # held open; the psutil scan does not list files
        assert env.run(monkeypatch, "--apply") == 4
    out = capsys.readouterr().out
    assert "kept: move refused" in out and (d / "out.log").exists() and env.deletions() == []


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
@pytest.mark.parametrize("long", [False, True], ids=["short-name", "long-name"])
def test_failed_read_back_moves_the_entry_back(tmp_path, monkeypatch, capsys, long):
    env = Env(tmp_path)
    name = long_name(env) if long else "it559"              # long: the move back starts past MAX_PATH
    d = env.entry(name, {"a.txt": "alpha"})
    env.cite("scratch/" + name)
    real = SW.copy_hash

    def corrupting(src, dst):
        sha, n = real(src, dst)
        with open(dst, "ab") as fh:
            fh.write(b"!")                                    # the archive no longer equals the source
        return sha, n
    monkeypatch.setattr(SW, "copy_hash", corrupting)
    assert env.run(monkeypatch, "--apply") == 4
    out = capsys.readouterr().out
    assert "archive-failed (read-back mismatch): entry moved back" in out
    assert (d / "a.txt").read_text() == "alpha"
    adir = env.archive_dir()
    assert os.path.isdir(xp(adir / LABEL / (name + ".FAILED"))) and not os.path.lexists(xp(adir / LABEL / name))
    assert "status: PARTIAL" in (only_run_dir(env.graveyard) / "RECEIPT.md").read_text()
    assert env.deletions() == []


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_a_copy_short_of_the_enumeration_is_refused_and_the_entry_moved_back(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("it559", {"a.txt": "alpha", "sub/b.txt": "bravo"})
    env.cite("scratch/it559")
    real = SW.copy_tree

    def skipping(src, dst):           # what os.walk does with a directory it cannot list: leaves it out
        rec = real(src, dst)
        gone = os.path.join("sub", "b.txt")
        os.remove(os.path.join(xp(dst), gone))
        del rec["files"][gone]
        return rec                    # so the read-back, which checks the copy against rec, agrees
    monkeypatch.setattr(SW, "copy_tree", skipping)
    assert env.run(monkeypatch, "--apply") == 4
    out = capsys.readouterr().out
    assert "archive-failed (copy holds 1 files, 5 bytes; enumerated 2, 10): entry moved back" in out
    assert (d / "sub" / "b.txt").read_text() == "bravo"
    adir = env.archive_dir()
    assert (adir / LABEL / "it559.FAILED").is_dir() and not (adir / LABEL / "it559").exists()
    assert env.deletions() == []


# -- regenerable dependency trees () ---------------------------------
# The archive lands in temp/, which syncs off the box. One clean worktree held 153,238 of its 153,636
# files in node_modules, so copying it whole put 1.4 GB there for a tree `npm install` rebuilds.

DEP_FILES = 100_000 if os.name != "nt" else 10_000        # creating files is slow on Windows; the property is the same


def dep_tree(root, files=DEP_FILES, per_dir=1000):
    """A generated dependency tree at `root`: `files` empty files over `files // per_dir` packages and one
    index.js with bytes in it. Returns (file count, byte count) of the whole tree."""
    for i in range(files // per_dir):
        d = os.path.join(root, "pkg%04d" % i, "lib")
        os.makedirs(d)
        for j in range(per_dir):
            os.close(os.open(os.path.join(d, "f%04d.js" % j), os.O_CREAT | os.O_WRONLY))
    body = b"module.exports = 1;\n"
    (Path(root) / "pkg0000" / "lib" / "index.js").write_bytes(body)
    return files + 1, len(body)


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_a_clean_worktree_is_archived_without_its_dependency_tree(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    base = _pushed_clone(tmp_path, "base", {"package.json": "{}", ".gitignore": "node_modules/\n",
                                            "src/app.js": "app"})
    wt = env.scratch / "wt"
    _git(base, "worktree", "add", "-q", "--detach", str(wt), "main")
    n, nbytes = dep_tree(wt / "node_modules")         # generated and ignored, never checked in: the worktree is clean
    assert (wt / ".git").is_file() and SW.git_risk(str(wt)) is None
    env.cite("evidence in scratch/wt/src/app.js")     # what archives it: a durable store names it
    assert env.run(monkeypatch, "--apply") == 0
    assert "applied: 1 of 1 planned entries moved to the graveyard" in capsys.readouterr().out
    adir = env.archive_dir()
    arch = adir / LABEL / "wt"
    assert not os.path.lexists(arch / "node_modules")                     # red while the tree is copied whole
    assert sorted(os.listdir(arch)) == [".git", ".gitignore", "package.json", "src"]
    run = only_run_dir(env.graveyard)
    tomb = run / "tombstones" / LABEL / "wt" / "node_modules"
    assert sum(len(f) for _, _, f in os.walk(tomb)) == n                  # nothing is lost: the tombstone holds it
    res = [json.loads(x) for x in (run / "results.jsonl").read_text().splitlines()]
    assert res[0]["outcome"] == "deleted" and res[0]["archive"]["ok"] is True
    assert res[0]["archive"]["not_copied"] == {"node_modules": {"files": n, "bytes": nbytes}}
    receipt = (adir / "RECEIPT.md").read_text()
    assert "node_modules (%d files" % n in receipt and "not copied" in receipt
    assert "archived: 1 entries, 4 files, " in receipt and "are not copied" in receipt     # what the archive holds
    assert "regenerable dependency trees" in (run / "RECEIPT.md").read_text()
    assert sums_ok(adir)


def test_copy_tree_sets_dependency_trees_aside_and_walk_entry_counts_the_same_ones(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    files = {"package.json": "{}", "src/app.js": "app",
             "node_modules/dep/index.js": "dep",                          # a manifest beside it: set aside
             ".next/cache/blob": "next",
             "sub/package.json": "{}", "sub/node_modules/d2/i.js": "d2",  # at any depth
             "sub/venv/pyvenv.cfg": "home = /usr", "sub/venv/lib/x.py": "x",   # a virtualenv, by its pyvenv.cfg
             ".venv/pyvenv.cfg": "home = /usr", ".venv/lib/y.py": "y",
             "keep/venv/mod.py": "m",             # a source package called venv has no pyvenv.cfg: copied
             "orphan/node_modules/o.js": "o",     # nothing beside it can rebuild it: copied
             "sub/also/package.json": "{}"}
    for rel, data in files.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data, encoding="utf-8")
    have_link = try_symlink(str(src / "node_modules"), src / "sub" / "also" / "node_modules")
    aside = sorted(os.path.normpath(r) for r in ("node_modules", ".next", "sub/node_modules", "sub/venv", ".venv"))
    w = SW.walk_entry(str(src))
    rec = SW.copy_tree(str(src), str(dst))
    assert sorted(w["regen"]) == sorted(rec["pruned"]) == aside
    assert not any(os.path.lexists(dst / r) for r in aside)
    assert sorted(rec["files"]) == sorted(
        os.path.normpath(r) for r in files if not any(os.path.normpath(r).startswith(a + os.sep) for a in aside))
    assert w["files"] == len(files)                    # the entry's own totals still count everything
    assert w["files"] - sum(v["files"] for v in w["regen"].values()) == len(rec["files"])
    assert w["bytes"] - sum(v["bytes"] for v in w["regen"].values()) == sum(v[1] for v in rec["files"].values())
    if have_link:                                      # a symlink is recorded as one, never set aside or followed
        assert rec["links"][os.path.normpath("sub/also/node_modules")] == str(src / "node_modules")


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_the_whole_copy_check_takes_the_dependency_tree_out_of_the_count(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("it559", {"package.json": "{}", "a.txt": "alpha", "sub/b.txt": "bravo",
                            "node_modules/dep/i.js": "dep"})
    env.cite("scratch/it559")
    real = SW.copy_tree

    def skipping(src, dst):           # a walk that loses a file OUTSIDE the dependency tree
        rec = real(src, dst)
        gone = os.path.join("sub", "b.txt")
        os.remove(os.path.join(xp(dst), gone))
        del rec["files"][gone]
        return rec
    monkeypatch.setattr(SW, "copy_tree", skipping)
    assert env.run(monkeypatch, "--apply") == 4
    out = capsys.readouterr().out
    assert ("archive-failed (copy holds 2 files, 7 bytes; enumerated 4, 15 less 1, 3 in dependency trees set "
            "aside): entry moved back") in out
    assert (d / "sub" / "b.txt").read_text() == "bravo" and (d / "node_modules" / "dep" / "i.js").is_file()


def test_the_archive_cap_counts_what_is_copied_not_the_dependency_tree(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    for name, days in (("wt-a", 30), ("wt-b", 20)):
        d = env.scratch / name
        (d / "node_modules").mkdir(parents=True)
        (d / "package.json").write_text("{}")
        (d / "node_modules" / "blob.bin").write_bytes(os.urandom(256 * 1024))
        set_age(d, days)
    env.cite("scratch/wt-a and scratch/wt-b")
    whole = SW.walk_entry(str(env.scratch / "wt-a"))["disk_bytes"]        # the 256 KiB blob and the manifest
    assert env.run(monkeypatch, "--format", "json", "--archive-cap-gib", str(0.5 * whole / SW.GIB)) == 0
    doc = json.loads(capsys.readouterr().out)
    assert {e["name"]: e["verdict"] for e in doc["entries"]} == {"wt-a": "archive-then-delete",
                                                                 "wt-b": "archive-then-delete"}


def test_the_dry_run_reports_a_dependency_tree_as_moved_outright_not_archived(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.scratch / "wt"
    (d / "node_modules").mkdir(parents=True)
    (d / "package.json").write_text("{}")
    (d / "node_modules" / "blob.bin").write_bytes(os.urandom(256 * 1024))
    set_age(d, 30)
    env.cite("scratch/wt")
    w = SW.walk_entry(str(d))
    tree = w["regen"]["node_modules"]["disk_bytes"]
    monkeypatch.setattr(SW, "GIB", 1 << 20)                  # a "GiB" of one MiB, so a 256 KiB tree shows in the line
    assert env.run(monkeypatch) == 0
    want = "to move aside now: %.2f GiB outright + %.2f GiB archived first" % (
        tree / SW.GIB, (w["disk_bytes"] - tree) / SW.GIB)
    assert want in capsys.readouterr().out and want.startswith("to move aside now: 0.25 GiB outright")


def test_the_free_space_gate_counts_what_is_copied_not_the_dependency_tree(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.scratch / "wt"
    (d / "node_modules").mkdir(parents=True)
    (d / "package.json").write_text("{}")
    (d / "node_modules" / "blob.bin").write_bytes(os.urandom(256 * 1024))
    set_age(d, 30)
    env.cite("scratch/wt")
    whole = SW.walk_entry(str(d))["disk_bytes"]
    free = 64 * SW.MIB + whole // 2                  # room for the copy (the manifest), not for the whole entry
    monkeypatch.setattr(SW.shutil, "disk_usage", lambda p: types.SimpleNamespace(free=free))
    assert env.run(monkeypatch, "--format", "json") == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["meta"]["archive"]["ok"] is True and doc["entries"][0]["verdict"] == "archive-then-delete"


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
@pytest.mark.parametrize("long", [False, True], ids=["short-name", "long-name"])
def test_a_copy_that_raises_leaves_no_partial_and_moves_the_entry_back(tmp_path, monkeypatch, capsys, long):
    env = Env(tmp_path)
    name = long_name(env) if long else "it559"              # long: the half copy sits past MAX_PATH
    d = env.entry(name, {"a.txt": "alpha", "b.txt": "bravo"})
    env.cite("scratch/" + name)
    real, calls = SW.copy_hash, []

    def dying(src, dst):              # the second file fails mid-copy, as a long path did live
        calls.append(src)
        if len(calls) == 2:
            raise FileNotFoundError(3, "The system cannot find the path specified", dst)
        return real(src, dst)
    monkeypatch.setattr(SW, "copy_hash", dying)
    assert env.run(monkeypatch, "--apply") == 4
    out = capsys.readouterr().out
    assert "partial copy renamed %s.FAILED; entry moved back" % name in out
    assert (d / "a.txt").read_text() == "alpha" and (d / "b.txt").read_text() == "bravo"
    adir = env.archive_dir()
    assert not os.path.lexists(xp(adir / LABEL / (name + ".partial")))
    assert os.path.isdir(xp(adir / LABEL / (name + ".FAILED")))
    assert env.deletions() == []


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
@pytest.mark.parametrize("shape", ["deep-tree", "long-name"])
def test_an_entry_whose_graveyard_and_archive_paths_pass_max_path_is_archived_whole(
        tmp_path, monkeypatch, capsys, shape):
    # The graveyard spells an entry 62 characters longer than its scratch dir does, the archive 45.
    # Each shape sits inside MAX_PATH (260) where it is and passes it there; on Windows the live
    # copy died of exactly that (WinError 3, 2026-11-10). Off Windows this proves the round trip.
    env = Env(tmp_path)
    if shape == "deep-tree":
        name = "deep"
        files = {"a.txt": "alpha", deep_rel(env.scratch / name, 240): "the deepest file"}
    else:
        name, files = long_name(env), {"a.txt": "alpha"}
    d = env.entry(name, files)
    env.cite("evidence in scratch/%s/a.txt" % name)
    assert env.run(monkeypatch, "--apply") == 0
    out = capsys.readouterr().out
    assert "applied: 1 of 1 planned entries moved to the graveyard" in out and not d.exists()
    adir = env.archive_dir()
    for rel, data in files.items():
        with open(xp(adir / LABEL / name / rel), encoding="utf-8") as fh:
            assert fh.read() == data
    assert sums_ok(adir) and [p.name for p in (adir / LABEL).iterdir()] == [name]   # no .partial, no .FAILED


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_an_entry_past_max_path_where_it_sits_is_read_moved_and_its_graveyard_run_removed(
        tmp_path, monkeypatch, capsys):
    # On Windows a walk that cannot read past MAX_PATH made such an entry keep-unreadable for
    # good, and the graveyard delete would stop at the same depth. Off Windows: the round trip.
    env = Env(tmp_path)
    d = env.entry("deeper", {"a.txt": "alpha"})
    rel = deep_rel(d, 300)
    deep = xp(d / rel)
    os.makedirs(os.path.dirname(deep))
    with open(deep, "w", encoding="utf-8") as fh:
        fh.write("deep")
    set_age(xp(d), 20)
    assert env.run(monkeypatch) == 0
    assert verdicts(capsys.readouterr().out) == {"delete": 1}
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    run = only_run_dir(env.graveyard)
    with open(xp(run / "tombstones" / LABEL / "deeper" / rel), encoding="utf-8") as fh:
        assert fh.read() == "deep"
    gc = SW.gc_graveyard(env.graveyard, NOW + 30 * 86400, 7, apply=True)
    assert (gc["runs"], gc["errors"]) == (1, 0) and not os.path.lexists(xp(run))


def test_entry_changed_after_enumeration_is_not_moved(tmp_path):
    env = Env(tmp_path)
    d = env.entry("racy", {"a.txt": "one"})
    entries = SW.enumerate_entries(env.roots(["sid-aaa"]))
    SW.annotate(entries, now=NOW, min_age_days=7, keep=set(), archive_ok=False, cited={}, cited_ok=True,
                holders={}, live_ok=True, git_check=None)
    assert entries[0]["verdict"] == "delete"
    (d / "a.txt").write_text("two-and-longer")                # a writer arrived after the listing
    os.utime(d / "a.txt", (NOW, NOW))
    run_dir, results, adir = SW.run_apply(entries, agent="alpha", min_age_days=7, graveyard=env.graveyard,
                                          archive_base=None, temp_dir=env.temp, limit=None,
                                          now_fn=lambda: NOW)
    assert results[0]["outcome"] == "kept: changed since enumeration" and d.exists() and adir is None


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_limit_entries_takes_the_oldest_first(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("newer", days_old=16)
    env.entry("oldest", days_old=30)
    env.entry("middle", days_old=20)
    assert env.run(monkeypatch, "--apply", "--limit-entries", "2") == 0
    capsys.readouterr()
    assert sorted(p.name for p in env.scratch.iterdir()) == ["newer"]


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_keep_flag_pins_an_entry(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("pinned")
    assert env.run(monkeypatch, "--apply", "--keep", "pinned") == 0
    assert "keep-pinned" in capsys.readouterr().out and (env.scratch / "pinned").exists()


def test_apply_refuses_when_the_live_scan_is_unavailable(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    old = env.entry("old-uncited")
    monkeypatch.setattr(SW, "live_holders", lambda roots: ({}, {"available": False, "scanned": 0, "unreadable": 0}))
    assert env.run(monkeypatch, "--apply") == 3
    assert "live-process scan is unavailable" in capsys.readouterr().err and old.exists()


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_single_file_entry_roundtrip(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    f = env.scratch / "notes.txt"
    f.write_text("single")
    set_age(f, 20)
    env.cite("scratch/notes.txt")
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    adir = env.archive_dir()
    assert not f.exists() and (adir / LABEL / "notes.txt").read_text() == "single" and sums_ok(adir)
    assert env.deletions()[0]["kind"] == "file"


# -- every agent, one pass; the time budget; what is kept and for how long ----

def _add_entry(root, name, days_old=20, files=None):
    d = root / name
    d.mkdir(parents=True)
    for rel, data in (files or {"out.log": "x" * 100}).items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(data, encoding="utf-8")
    set_age(d, days_old)
    return d


def _mk_run(base, name, status="COMPLETE"):
    d = base / name
    (d / "tombstones").mkdir(parents=True)
    (d / "tombstones" / "x.txt").write_text("x")
    (d / "RECEIPT.md").write_text("# RECEIPT\n\nstatus: %s\n" % status, encoding="utf-8")
    return d


def _stamp(days_ago):
    return time.strftime("%Y%m%dT%H%M%S", time.gmtime(NOW - days_ago * 86400))


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_all_agents_reads_the_corpus_and_the_process_table_once_and_sweeps_every_agent(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    mine = env.entry("old-a")
    cited = env.entry("it559")
    env.cite("scratch/it559")
    other = _add_entry(env.agents / "bravo" / "session" / "scratch", "old-b")   # a retired home, and no temp/ at all
    (env.agents / "empty-agent").mkdir()                                      # an agent with no scratch adds nothing
    calls = {"scan": 0, "live": 0}
    real_scan, real_live = SW.scan_citations, SW.live_holders

    def scan(*a, **k):
        calls["scan"] += 1
        return real_scan(*a, **k)

    def live(*a, **k):
        calls["live"] += 1
        return real_live(*a, **k)
    monkeypatch.setattr(SW, "scan_citations", scan)
    monkeypatch.setattr(SW, "live_holders", live)
    env.patch(monkeypatch)
    assert SW.main(["--all-agents", "--apply", "--format", "json"], now=NOW) == 0
    doc = json.loads(capsys.readouterr().out)
    assert calls == {"scan": 1, "live": 1}
    assert doc["meta"]["agents"] == ["alpha", "bravo"] and doc["meta"]["agent"] == "*"
    assert not mine.exists() and not cited.exists() and not other.exists()
    assert sorted(doc["agents"]) == ["alpha", "bravo"] and doc["agents"]["bravo"]["apply"]["moved"] == 1
    assert sorted(p.name.rsplit("-", 1)[0] for p in env.graveyard.iterdir()) == ["scratch-sweep-alpha", "scratch-sweep-bravo"]
    assert env.archive_dir().parent.name == "alpha"                             # alpha's cited entry; bravo had none
    assert (env.agents / "bravo" / "temp" / ".temp-decisions.jsonl").is_file()  # the log is made where temp/ was missing
    assert doc["apply"]["moved"] == 3 and doc["apply"]["unlogged"] == 0


def test_all_agents_dry_run_lists_each_agent_and_changes_nothing(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("old-a")
    _add_entry(env.agents / "bravo" / "temp" / "scratch" / "sid-bbb", "old-b")
    before = tree_state(env.root)
    env.patch(monkeypatch)
    assert SW.main(["--all-agents"], now=NOW) == 0
    out = capsys.readouterr().out
    assert "agent=* (alpha,bravo)" in out and "alpha " in out and "bravo:" in out
    assert tree_state(env.root) == before


def test_without_an_agent_or_all_agents_the_sweep_refuses(monkeypatch, capsys):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    assert SW.main([]) == 3
    assert "no --agent" in capsys.readouterr().err


def test_nothing_old_reads_neither_the_corpus_nor_the_process_table(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("fresh", days_old=1)

    def boom(*a, **k):
        raise AssertionError("a scan ran with nothing old enough to judge")
    monkeypatch.setattr(SW, "scan_citations", boom)
    monkeypatch.setattr(SW, "live_holders", boom)
    assert env.run(monkeypatch, "--apply", "--format", "json") == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["meta"]["corpus"]["skipped"] and doc["meta"]["live"]["skipped"]
    assert (env.scratch / "fresh").exists() and doc["totals"]["keep-young"]["entries"] == 1
    assert doc["apply"]["planned"] == 0


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_the_time_budget_stops_new_entries_and_the_next_run_finishes(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    for i in range(5):
        env.entry("old%d" % i, days_old=30 - i)
    env.patch(monkeypatch)
    monkeypatch.setattr(SW, "MIN_APPLY_S", 0.0)     # this test is about the budget itself
    ticks = iter(range(1000))                       # a clock that moves one second per reading
    rc = SW.main(["--agent", "alpha", "--apply", "--format", "json", "--time-budget-s", "3"], now=NOW,
                 clock=lambda: next(ticks))
    doc = json.loads(capsys.readouterr().out)
    moved, deferred = doc["apply"]["moved"], doc["apply"]["deferred"]      # how many fit depends on how often the code reads the clock
    assert rc == 4 and 0 < moved < 5 and moved + deferred == 5
    assert sorted(p.name for p in env.scratch.iterdir()) == ["old%d" % i for i in range(moved, 5)]   # the youngest wait
    assert "status: PARTIAL" in (only_run_dir(env.graveyard) / "RECEIPT.md").read_text(encoding="utf-8")
    assert env.run(monkeypatch, "--apply") == 0     # the next run, with no budget, finishes the job
    assert not env.scratch.exists()                 # and the emptied idle root goes with it


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
@pytest.mark.parametrize("window, moved", [(120.0, 5), (0.0, 0)])
def test_a_slow_scan_still_leaves_the_apply_phase_a_window(tmp_path, monkeypatch, capsys, window, moved):
    """The scans used the whole 1 s budget. With MIN_APPLY_S the run still moves its entries; with none
    (the control) it would defer all of them, and every later run would too."""
    env = Env(tmp_path)
    for i in range(5):
        env.entry("old%d" % i, days_old=30 - i)
    env.patch(monkeypatch)
    monkeypatch.setattr(SW, "MIN_APPLY_S", window)
    ticks = iter(range(1000))
    rc = SW.main(["--agent", "alpha", "--apply", "--format", "json", "--time-budget-s", "1"], now=NOW,
                 clock=lambda: next(ticks))
    doc = json.loads(capsys.readouterr().out)
    assert doc["apply"]["moved"] == moved and doc["apply"]["deferred"] == 5 - moved
    assert rc == (0 if moved == 5 else 4)


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_archives_are_box_local_and_never_land_in_temp(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("it559")
    env.cite("scratch/it559")
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    adir = env.archive_dir()
    assert adir.is_relative_to(env.root / "core" / "logs" / "scratch-archive")
    assert not [p for p in env.temp.iterdir() if p.name.startswith("scratch-archive-")]
    assert "box-local" in (adir / "RECEIPT.md").read_text(encoding="utf-8")
    assert "30 days" in (adir / "RECEIPT.md").read_text(encoding="utf-8")


def test_graveyard_gc_keeps_a_hold_run_for_the_retention_and_an_interrupted_run_longer(tmp_path):
    base = tmp_path / "gy"
    base.mkdir()
    sweep = _mk_run(base, "scratch-sweep-alpha-" + _stamp(10))
    hold_young = _mk_run(base, "scratch-hold-alpha-" + _stamp(10))
    hold_old = _mk_run(base, "scratch-hold-alpha-" + _stamp(31))
    dead = _mk_run(base, "scratch-sweep-bravo-" + _stamp(10), "IN-PROGRESS")   # its sweep died mid-run
    gc = SW.gc_graveyard(base, NOW, 7, apply=True)
    assert not sweep.exists() and hold_young.exists() and not hold_old.exists() and dead.exists()
    assert (gc["runs"], gc["in_progress_kept"]) == (2, 1)
    later = SW.gc_graveyard(base, NOW + 60 * 86400, 7, apply=True)           # 70 days old: past the interrupted-run grace
    assert not dead.exists() and later["in_progress_kept"] == 0


def test_graveyard_gc_leaves_a_lane_x_tomb_alone_unless_it_is_given_a_retire_age(tmp_path):
    """Lane X's tombs (scratch-retire-*) are not the sweep's runs: with no retire_days nothing deletes one."""
    base = tmp_path / "gy"
    base.mkdir()
    ancient = _mk_run(base, "scratch-retire-alpha-" + _stamp(400))
    for apply in (False, True):
        gc = SW.gc_graveyard(base, NOW, 7, apply=apply)
        assert ancient.exists() and gc["runs"] == 0
        assert gc["retire_tombs"] == {"enabled": False, "waiting": 1}
    assert SW.gc_graveyard(tmp_path / "absent", NOW, 7, apply=True)["retire_tombs"] == {"enabled": False, "waiting": 0}


def test_graveyard_gc_gives_a_lane_x_tomb_its_own_window_and_leaves_the_sweep_windows_alone(tmp_path):
    base = tmp_path / "gy"
    base.mkdir()
    receipt = "RETIRED (moved aside, not deleted)"                      # the status scratch-archive-retire.py writes
    old = _mk_run(base, "scratch-retire-alpha-" + _stamp(20), receipt)
    mid = _mk_run(base, "scratch-retire-alpha-" + _stamp(10), receipt)
    dead = _mk_run(base, "scratch-retire-bravo-" + _stamp(20), "IN-PROGRESS")
    sweep = _mk_run(base, "scratch-sweep-alpha-" + _stamp(10))           # past the sweep's 7 days, inside the tomb window
    nameless = base / "scratch-retire-notes"                              # not named like a tomb: left alone
    nameless.mkdir()
    dry = SW.gc_graveyard(base, NOW, 7, apply=False, retire_days=14)
    assert (dry["runs"], dry["retire_tombs"]["runs"]) == (1, 1)
    assert old.exists() and sweep.exists()
    done = SW.gc_graveyard(base, NOW, 7, apply=True, retire_days=14)
    tombs = done["retire_tombs"]
    assert (done["runs"], tombs["runs"], tombs["errors"], tombs["in_progress_kept"]) == (1, 1, 0, 1)
    assert (tombs["enabled"], tombs["keep_days"]) == (True, 14)
    assert not old.exists() and not sweep.exists()
    assert mid.exists() and dead.exists() and nameless.exists()


def test_main_expires_lane_x_tombs_only_when_asked_with_retire_tomb_days(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("fresh", days_old=1)                                        # nothing old enough to judge: no scan runs
    env.graveyard.mkdir(parents=True)
    tomb = _mk_run(env.graveyard, "scratch-retire-alpha-" + _stamp(10), "RETIRED (moved aside, not deleted)")
    assert env.run(monkeypatch, "--format", "json", "--retire-tomb-days", "7") == 0       # a dry run counts and keeps
    dry = json.loads(capsys.readouterr().out)["meta"]["graveyard"]["retire_tombs"]
    assert tomb.exists() and (dry["enabled"], dry["runs"], dry["applied"]) == (True, 1, False)
    assert env.run(monkeypatch, "--apply", "--format", "json") == 0                        # the flag is the only way in
    off = json.loads(capsys.readouterr().out)["meta"]["graveyard"]["retire_tombs"]
    assert tomb.exists() and off == {"enabled": False, "waiting": 1}
    assert env.run(monkeypatch, "--apply", "--format", "json", "--retire-tomb-days", "7") == 0
    on = json.loads(capsys.readouterr().out)["meta"]["graveyard"]["retire_tombs"]
    assert not tomb.exists() and (on["enabled"], on["keep_days"], on["runs"], on["errors"]) == (True, 7, 1, 0)


def test_archives_are_deleted_after_the_retention_and_never_while_in_progress(tmp_path):
    base = tmp_path / "arch"
    a = base / "alpha"
    a.mkdir(parents=True)
    young = _mk_run(a, "scratch-archive-" + _stamp(10))
    old = _mk_run(a, "scratch-archive-" + _stamp(31))
    dead = _mk_run(a, "scratch-archive-" + _stamp(40), "IN-PROGRESS")
    odd = a / "notes"
    odd.mkdir()                                                              # not named like an archive: left alone
    dry = SW.gc_archives(base, NOW, 30, apply=False)
    assert dry["runs"] == 1 and old.exists()
    gc = SW.gc_archives(base, NOW, 30, apply=True)
    assert young.exists() and not old.exists() and dead.exists() and odd.exists()
    assert (gc["runs"], gc["in_progress_kept"]) == (1, 1)


def _far_archives(env, tmp_path):
    """core/logs/scratch-archive as a link to a folder on another drive, the way a machine short of space keeps it."""
    far, home = tmp_path / "second-drive" / "scratch-archive", env.root / "core" / "logs" / "scratch-archive"
    (far / "alpha").mkdir(parents=True)
    home.parent.mkdir(parents=True)
    if not try_symlink(far, home):
        pytest.skip("no symlink privilege here")
    return far, home


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_an_archive_home_behind_a_link_is_written_to_and_expired(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    far, home = _far_archives(env, tmp_path)
    old = _mk_run(far / "alpha", "scratch-archive-" + _stamp(31))
    young = _mk_run(far / "alpha", "scratch-archive-" + _stamp(10))
    env.entry("it559")
    env.cite("scratch/it559")
    assert env.run(monkeypatch, "--apply") == 0
    assert "archives: 1 older than 30 days deleted" in capsys.readouterr().out
    assert home.is_symlink() and not old.exists() and young.exists()
    new = [p for p in (far / "alpha").iterdir() if p != young]
    assert len(new) == 1 and sums_ok(new[0]) and (new[0] / LABEL / "it559" / "out.log").stat().st_size == 100


def test_a_link_inside_the_archive_home_is_never_followed(tmp_path):
    base, far = tmp_path / "arch", tmp_path / "far"
    kept = _mk_run(far, "scratch-archive-" + _stamp(31))
    (base / "bravo").mkdir(parents=True)
    if not (try_symlink(far, base / "alpha") and try_symlink(kept, base / "bravo" / kept.name)):
        pytest.skip("no symlink privilege here")
    assert SW.gc_archives(base, NOW, 30, apply=True)["runs"] == 0
    assert (kept / "tombstones" / "x.txt").is_file()


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_an_archive_home_whose_drive_is_gone_holds_cited_entries_whole(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    far, home = _far_archives(env, tmp_path)
    (far / "alpha").rmdir()
    far.rmdir()
    env.entry("it559")
    env.cite("scratch/it559")
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    assert home.is_symlink() and not far.exists()                # nothing was written where the drive should be
    hold = [p for p in env.graveyard.iterdir() if p.name.startswith("scratch-hold-alpha-")]
    assert len(hold) == 1 and (hold[0] / "tombstones" / LABEL / "it559" / "out.log").is_file()


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_an_empty_idle_root_is_removed_and_a_young_or_occupied_one_is_not(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    home = env.temp / "scratch"
    old_empty, young_empty, occupied = home / "sid-old", home / "sid-young", home / "sid-busy"
    for d in (old_empty, young_empty, occupied):
        d.mkdir()
    (occupied / "fresh.txt").write_text("x")
    set_age(old_empty, 20)
    set_age(young_empty, 1)
    set_age(occupied, 1)
    assert env.run(monkeypatch, "--apply", "--format", "json") == 0
    doc = json.loads(capsys.readouterr().out)
    assert not old_empty.exists() and young_empty.exists() and occupied.exists() and home.is_dir()
    assert "alpha:temp/scratch/sid-old" in doc["apply"]["empty_roots_removed"]


def test_a_root_a_process_stands_in_is_never_removed(tmp_path):
    root = tmp_path / "scratch" / "sid-x"
    root.mkdir(parents=True)
    set_age(root, 20)
    assert SW.remove_empty_roots([(LABEL, str(root))], {(LABEL, ""): [123]}, NOW - 86400) == [] and root.exists()
    assert SW.remove_empty_roots([(LABEL, str(root))], {}, NOW - 86400) == [LABEL] and not root.exists()


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_live_holders_reports_a_process_standing_in_the_root_itself(tmp_path):
    root = tmp_path / "scratch" / "sid-x"
    root.mkdir(parents=True)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=str(root))
    try:
        time.sleep(1.0)
        holders, stats = SW.live_holders([(("alpha", LABEL), str(root))])
        assert proc.pid in holders.get((("alpha", LABEL), ""), []) and stats["available"]
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.parametrize("mode", ["plain", "loose"])
def test_a_token_and_a_scratch_line_that_straddle_a_read_block_are_still_found(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(SW, "SCAN_BLOCK", 16)
    f = tmp_path / "notes.txt"
    f.write_text("0123456789\n" * 3 + "see scratch/it559/out.log here\n" + "tail\n", encoding="utf-8")
    cited, stats = SW.scan_citations({"it559"}, [(f, mode, "notes.txt")], None)
    assert cited["it559"]["sources"] == ["notes.txt"] and stats["files"] == 1


def test_the_threaded_scan_gives_the_same_answer_as_a_single_thread(tmp_path):
    plan = []
    for i in range(40):
        f = tmp_path / ("f%d.md" % i)
        f.write_text("scratch w%d and scratch w%d\n" % (i, i + 1), encoding="utf-8")
        plan.append((f, "loose", "f%d.md" % i))
    names = {"w%d" % i for i in range(41)}
    one, s1 = SW.scan_citations(names, plan, None, workers=1)
    many, s8 = SW.scan_citations(names, plan, None, workers=8)
    assert one == many and len(one) == 41 and s1["files"] == s8["files"] == 40


# -- CLI safety ---------------------------------------------------------------

def test_help_is_safe_and_unknown_flags_are_refused():
    script = str(SCRIPT_DIR / "session-scratch-sweep.py")
    ok = subprocess.run([sys.executable, script, "--help"], capture_output=True, text=True)
    assert ok.returncode == 0 and "Dry run unless --apply" in ok.stdout
    bad = subprocess.run([sys.executable, script, "--bogus"], capture_output=True, text=True)
    assert bad.returncode == 2


# -- the idle window and pins () -----------------------------------

def _doc(env, monkeypatch, capsys, *argv):
    """The sweep's one JSON document; a dry run unless argv carries --apply."""
    assert env.run(monkeypatch, "--format", "json", "--top", "100", *argv) == 0
    return json.loads(capsys.readouterr().out)


def _by_name(doc):
    return {e["name"]: e for e in doc["entries"]}


def _pin(env, name, days_old=20):
    marker = env.scratch / (".pin-" + name)               # the documented marker name (temp-store.md), spelled out
    marker.write_text("", encoding="utf-8")
    set_age(marker, days_old)
    return marker


def test_the_default_idle_window_is_14_days(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("ten-days", days_old=10)
    env.entry("sixteen-days", days_old=16)
    doc = _doc(env, monkeypatch, capsys)                 # no --min-age-days: the default decides
    got = _by_name(doc)
    assert doc["meta"]["min_age_days"] == 14.0
    assert got["ten-days"]["verdict"] == "keep-young" and got["sixteen-days"]["verdict"] == "delete"


def test_an_explicit_min_age_days_still_overrides_the_default(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("ten-days", days_old=10)
    doc = _doc(env, monkeypatch, capsys, "--min-age-days", "7")
    assert doc["meta"]["min_age_days"] == 7.0 and _by_name(doc)["ten-days"]["verdict"] == "delete"


def test_a_pin_marker_keeps_its_entry_and_itself_while_an_unpinned_one_goes(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("notes")
    _pin(env, "notes")
    env.entry("other")
    got = _by_name(_doc(env, monkeypatch, capsys))
    assert got["notes"]["verdict"] == "keep-pinned" and got[".pin-notes"]["verdict"] == "keep-pinned"
    assert got["notes"]["reason"] == "pinned by .pin-notes beside it"
    assert got[".pin-notes"]["reason"] == "the pin marker of notes"
    assert got["other"]["verdict"] == "delete"


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_a_pinned_entry_survives_every_run(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    kept = env.entry("notes")
    marker = _pin(env, "notes")
    gone = env.entry("other")
    for _ in range(2):                                   # the second run finds the pin still honored
        assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    assert kept.exists() and marker.exists() and not gone.exists()


def test_removing_the_marker_lets_the_entry_go(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("notes")
    marker = _pin(env, "notes")
    marker.unlink()
    assert _by_name(_doc(env, monkeypatch, capsys))["notes"]["verdict"] == "delete"


def test_a_marker_with_no_entry_is_an_ordinary_old_entry(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _pin(env, "vanished")
    assert _by_name(_doc(env, monkeypatch, capsys))[".pin-vanished"]["verdict"] == "delete"


def test_a_pin_holds_only_in_its_own_root(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _pin(env, "notes")                                   # beside no "notes" of its own root
    _add_entry(env.temp / "scratch" / "sid-bbb", "notes")
    verdict = {(e["session"], e["name"]): e["verdict"] for e in _doc(env, monkeypatch, capsys)["entries"]}
    assert verdict[("temp/scratch/sid-bbb", "notes")] == "delete"
    assert verdict[("temp/scratch/sid-aaa", ".pin-notes")] == "delete"


def test_a_pin_holds_for_a_loose_file_in_the_home_too(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    home = env.temp / "scratch"
    for name in ("loose.txt", ".pin-loose.txt", "loose-other.txt"):
        (home / name).write_text("x", encoding="utf-8")
        set_age(home / name, 20)
    verdict = {e["name"]: e["verdict"] for e in _doc(env, monkeypatch, capsys)["entries"]
               if e["session"] == SW.LOOSE_LABEL}
    assert verdict == {"loose.txt": "keep-pinned", ".pin-loose.txt": "keep-pinned", "loose-other.txt": "delete"}


def test_a_name_that_only_ends_like_an_entry_pins_nothing(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("notes")
    env.entry("data-notes")                              # not a marker: it does not start with the marker prefix
    got = _by_name(_doc(env, monkeypatch, capsys))
    assert got["notes"]["verdict"] == "delete" and got["data-notes"]["verdict"] == "delete"


def test_a_bare_pin_prefix_is_no_marker(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("x")
    (env.scratch / ".pin-").write_text("", encoding="utf-8")
    set_age(env.scratch / ".pin-", 20)
    got = _by_name(_doc(env, monkeypatch, capsys))
    assert got["x"]["verdict"] == "delete" and got[".pin-"]["verdict"] == "delete"


# -- : entries the sweep could not archive -------------------------

@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs POSIX named pipes")
def test_an_entry_holding_a_named_pipe_is_archived_and_the_pipe_is_recorded(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("it226", {"out.log": "x" * 50, "ws/note.txt": "n"})
    os.mkfifo(d / "ws" / "world")
    set_age(d, 20)
    env.cite("evidence in scratch/it226/out.log")
    assert env.run(monkeypatch, "--apply") == 0
    assert "applied: 1 of 1 planned entries moved to the graveyard" in capsys.readouterr().out
    assert not d.exists()
    adir = env.archive_dir()
    assert sums_ok(adir)
    final = adir / LABEL / "it226"
    assert not (adir / LABEL / "it226.FAILED").exists()
    assert (final / "out.log").is_file() and not (final / "ws" / "world").exists()   # left out of the copy
    rec = (adir / LABEL / "it226.special.tsv").read_text(encoding="utf-8")
    assert rec == "fifo\tws/world\n"                                                   # path and type
    res = [json.loads(x) for x in (only_run_dir(env.graveyard) / "results.jsonl").read_text().splitlines()]
    assert res[0]["outcome"] == "deleted" and res[0]["archive"]["special"] == {"ws/world": "fifo"}


@pytest.mark.skipif(os.name == "nt", reason="a non-UTF-8 file name needs a byte-name file system")
def test_an_entry_with_a_non_utf8_file_name_is_archived_with_a_complete_ledger(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("review-v5", {"ok.txt": "fine"})
    bad = os.path.join(os.fsencode(str(d)), b"bad-\xff-name.txt")
    try:
        with open(bad, "wb") as fh:
            fh.write(b"payload")
    except OSError:
        pytest.skip("this file system refuses a non-UTF-8 name")
    set_age(d, 20)
    env.cite("evidence in scratch/review-v5/ok.txt")
    assert env.run(monkeypatch, "--apply") == 0
    assert "applied: 1 of 1 planned entries moved to the graveyard" in capsys.readouterr().out
    adir = env.archive_dir()
    assert not (adir / LABEL / "review-v5.FAILED").exists()
    ledger = (adir / "SHA256SUMS").read_bytes()
    assert b"review-v5/bad-\xff-name.txt" in ledger and b"review-v5/ok.txt" in ledger   # original bytes round-trip
    assert len(ledger.splitlines()) == 2                                                  # the ledger covers the copy
    assert os.path.exists(os.path.join(os.fsencode(str(adir / LABEL / "review-v5")), b"bad-\xff-name.txt"))


def test_a_ledger_that_cannot_be_written_leaves_no_published_copy(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("g-1")
    env.cite("evidence in scratch/g-1/out.log")

    class Boom:
        def write(self, data):
            raise OSError("ledger write refused")

        def flush(self):
            pass

        def fileno(self):
            return 0

        def close(self):
            pass
    real = SW.open if hasattr(SW, "open") else open
    monkeypatch.setattr(SW, "open", lambda p, *a, **k: Boom() if Path(str(p)).name == "SHA256SUMS" else real(p, *a, **k),
                        raising=False)
    assert env.run(monkeypatch, "--apply") == 4
    out = capsys.readouterr().out
    assert "g-1: error: ledger write refused" in out and "entry moved back" in out
    adir = env.archive_dir()
    assert not (adir / LABEL / "g-1").exists() and (adir / LABEL / "g-1.FAILED").exists()   # no live copy without its ledger
    assert d.exists()


def test_a_move_back_does_not_restart_the_age_clock(tmp_path):
    d = tmp_path / "entry"
    d.mkdir()
    old = time.time() - 30 * 86400                    # set_age counts from the shifted NOW; this test reads the real clock
    os.utime(d, (old, old))
    aside = tmp_path / "tombstone"
    os.rename(d, aside)                               # the tombstone move ...
    os.rename(aside, d)                               # ... and the move back: the directory's ctime is now
    assert os.lstat(d).st_ctime >= time.time() - 5
    w = SW.walk_entry(str(d))
    assert w["newest"] < time.time() - 20 * 86400     # judged by its contents, not its own ctime


# -- rebuildable copies, the size budget and listings of scratch () --------------------------------
# One agent's scratch reached 66 GiB on one box: 24 GiB of it copies a kit could rebuild, nothing bounded the
# rest, and a 130 MB listing of scratch paths made 613 of 690 entries look named by a durable store.

def _copy(entry_dir, rel, days_old=3, files=None, marker=True):
    """A directory inside entry_dir the way a kit leaves one: its content, then the marker file; all idle days_old."""
    d = entry_dir / rel
    d.mkdir(parents=True)
    for name, data in (files or {"f.txt": "x" * 50}).items():
        (d / name).parent.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(data, encoding="utf-8")
    if marker:
        (d / SW.REBUILD_MARKER).write_text("", encoding="utf-8")
    set_age(d, days_old)
    return d


def _only_run(base, kind):
    runs = [p for p in base.iterdir() if p.name.startswith("scratch-%s-" % kind)]
    assert len(runs) == 1
    return runs[0]


def _sized(env, name, mib, days_old):
    return env.entry(name, {"data.bin": "x" * (mib * 1024 * 1024)}, days_old=days_old)


def _gib(mib):
    """A --budget-gib or --archive-cap-gib value for mib MiB."""
    return repr(mib / 1024)


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_an_idle_marked_copy_goes_and_the_entry_it_sat_in_stays(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("groom", {"notes.md": "n" * 10}, days_old=0.5)
    _copy(d, "v/one", days_old=3, files={"f.txt": "x" * 50, "sub/g.txt": "y" * 30})
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    assert (d / "notes.md").is_file() and not (d / "v" / "one").exists()
    run = _only_run(env.graveyard, "rebuild")
    moved = run / "tombstones" / LABEL / "groom" / "v" / "one"
    assert (moved / "f.txt").read_text() == "x" * 50 and (moved / "sub" / "g.txt").read_text() == "y" * 30
    assert (moved / SW.REBUILD_MARKER).is_file()                 # moved whole: a restore is a move back
    assert [r["item"] for r in env.deletions()] == [LABEL + "/groom/v/one"]
    assert not env.archives()                                    # a copy is never archived
    assert "rebuildable copies" in (run / "RECEIPT.md").read_text(encoding="utf-8")
    assert not [p for p in env.graveyard.iterdir() if p.name.startswith(("scratch-sweep-", "scratch-hold-"))]


def test_a_copy_that_goes_leaves_the_row_of_the_entry_it_sat_in(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("groom", {"notes.md": "n" * 10}, days_old=0.5)
    _copy(d, "v/one", days_old=3, files={"f.txt": "x" * 50, "sub/g.txt": "y" * 30})
    assert env.run(monkeypatch) == 0                              # the human report names the new verdict
    assert verdicts(capsys.readouterr().out) == {"delete-rebuildable": 1, "keep-young": 1}
    doc = _doc(env, monkeypatch, capsys)
    got = _by_name(doc)
    assert (got["groom"]["verdict"], got["groom"]["files"], got["groom"]["bytes"]) == ("keep-young", 1, 10)
    row = got["groom/v/one"]
    assert (row["verdict"], row["kind"], row["files"], row["bytes"]) == (
        "delete-rebuildable", "rebuildable-copy", 3, 80)          # the marker counts as a file; nothing is counted twice
    assert doc["totals"]["delete-rebuildable"]["files"] == 3 and doc["totals"]["keep-young"]["files"] == 1
    assert (d / "v" / "one" / "f.txt").is_file()                  # a dry run moves nothing


def test_a_copy_touched_within_the_day_stays_and_one_idle_a_day_goes(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("groom", {"notes.md": "n"}, days_old=0.25)
    _copy(d, "v/fresh", days_old=0.5)
    _copy(d, "v/idle", days_old=2)
    doc = _doc(env, monkeypatch, capsys)
    got = _by_name(doc)
    assert doc["meta"]["rebuild_age_days"] == 1.0
    assert "groom/v/fresh" not in got and got["groom/v/idle"]["verdict"] == "delete-rebuildable"


def test_the_marker_and_the_copy_directory_never_count_as_use(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("groom", {"notes.md": "n"}, days_old=0.5)
    c = _copy(d, "v/one", days_old=3)
    os.utime(c / SW.REBUILD_MARKER, (NOW, NOW))                   # a marker written just now ...
    os.utime(c, (NOW, NOW))                                       # ... and the directory it marks touched
    row = _by_name(_doc(env, monkeypatch, capsys)).get("groom/v/one")
    assert row is not None and row["verdict"] == "delete-rebuildable" and row["age_days"] == 3.0


def test_a_copy_directory_touched_just_now_does_not_make_its_old_entry_young(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("big", {"notes.md": "n"}, days_old=20)
    c = _copy(d, "v/one", days_old=20)
    os.utime(c / SW.REBUILD_MARKER, (NOW, NOW))
    os.utime(c, (NOW, NOW))                                       # what a backfilled marker does to the directory
    got = _by_name(_doc(env, monkeypatch, capsys))
    assert got["big"]["verdict"] == "delete" and got["big"]["age_days"] == 20.0


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_a_copy_a_process_stands_in_stays(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("groom", {"notes.md": "n"}, days_old=0.5)
    held = _copy(d, "v/held", days_old=3)
    _copy(d, "v/free", days_old=3)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=str(held))
    try:
        time.sleep(1.0)
        got = _by_name(_doc(env, monkeypatch, capsys))
        assert got["groom/v/free"]["verdict"] == "delete-rebuildable" and "groom/v/held" not in got
    finally:
        proc.kill()
        proc.wait()


def test_a_copy_inside_a_pinned_entry_stays(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("groom", {"notes.md": "n"}, days_old=0.5)
    _copy(d, "v/one", days_old=3)
    _pin(env, "groom", days_old=0.5)
    got = _by_name(_doc(env, monkeypatch, capsys))
    assert got["groom"]["verdict"] == "keep-pinned" and "groom/v/one" not in got


def test_a_copy_holding_unsaved_git_work_stays(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("groom", {"notes.md": "n"}, days_old=0.5)
    c = _copy(d, "v/one", days_old=3)
    repo = c / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "f").write_text("1")
    _git(repo, "add", "f")
    _git(repo, "commit", "-q", "-m", "one")                       # a commit no remote holds
    set_age(c, 3)
    assert "groom/v/one" not in _by_name(_doc(env, monkeypatch, capsys))
    got = _by_name(_doc(env, monkeypatch, capsys, "--no-git-check"))
    assert got["groom/v/one"]["verdict"] == "delete-rebuildable"  # the git check, and nothing else, kept it


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_a_marked_entry_goes_within_the_window_even_when_cited_and_is_never_archived(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    snap = env.entry("snap", {"f.txt": "x" * 50}, days_old=2)     # under the 14 days, over the 1
    (snap / SW.REBUILD_MARKER).write_text("", encoding="utf-8")
    set_age(snap, 2)
    fresh = env.entry("newsnap", {"f.txt": "x" * 50}, days_old=0.5)
    (fresh / SW.REBUILD_MARKER).write_text("", encoding="utf-8")
    set_age(fresh, 0.5)
    env.entry("old-cited")
    env.cite("scratch/old-cited scratch/snap")
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    assert not snap.exists() and fresh.exists() and not (env.scratch / "old-cited").exists()
    assert (_only_run(env.graveyard, "rebuild") / "tombstones" / LABEL / "snap" / "f.txt").is_file()
    adir = env.archive_dir()
    assert (adir / LABEL / "old-cited").is_dir() and not (adir / LABEL / "snap").exists()


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_an_old_cited_entry_is_archived_without_the_rebuildable_copy_inside_it(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("work", {"keep.txt": "k" * 40}, days_old=20)
    _copy(d, "v/one", days_old=20, files={"big.bin": "z" * 5000})
    env.cite("scratch/work")
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    adir = env.archive_dir()
    assert (adir / LABEL / "work" / "keep.txt").read_text() == "k" * 40 and sums_ok(adir)
    assert not (adir / LABEL / "work" / "v" / "one").exists()     # not copied ...
    run = only_run_dir(env.graveyard)
    assert (run / "tombstones" / LABEL / "work" / "v" / "one" / "big.bin").is_file()    # ... and moved whole
    rec = json.loads((run / "results.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert rec["archive"]["not_copied"] == {os.path.join("v", "one"): {"files": 2, "bytes": 5000}}


def test_graveyard_gc_keeps_a_rebuild_run_two_days_and_the_other_runs_longer(tmp_path):
    base = tmp_path / "gy"
    old_rebuild = _mk_run(base, "scratch-rebuild-alpha-" + _stamp(3))
    new_rebuild = _mk_run(base, "scratch-rebuild-alpha-" + _stamp(1))
    sweep = _mk_run(base, "scratch-sweep-alpha-" + _stamp(3))
    hold = _mk_run(base, "scratch-hold-alpha-" + _stamp(3))
    stuck = _mk_run(base, "scratch-rebuild-beta-" + _stamp(5), "IN-PROGRESS")      # its sweep died: left alone
    done = SW.gc_graveyard(base, NOW, SW.GRAVEYARD_DAYS, apply=True)
    assert (done["runs"], done["errors"], done["in_progress_kept"]) == (1, 0, 1)
    assert not old_rebuild.exists() and new_rebuild.exists() and sweep.exists() and hold.exists() and stuck.exists()


def test_rebuild_age_zero_turns_the_copies_off(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("groom", {"notes.md": "n"}, days_old=0.5)
    _copy(d, "v/one", days_old=3)
    snap = env.entry("snap", {"f.txt": "x"}, days_old=2)
    (snap / SW.REBUILD_MARKER).write_text("", encoding="utf-8")
    set_age(snap, 2)

    def boom(*a, **k):
        raise AssertionError("a scan ran with nothing to judge")
    monkeypatch.setattr(SW, "scan_citations", boom)
    monkeypatch.setattr(SW, "live_holders", boom)
    doc = _doc(env, monkeypatch, capsys, "--rebuild-age-days", "0")
    assert "delete-rebuildable" not in doc["totals"] and doc["totals"]["keep-young"]["entries"] == 2
    assert doc["meta"]["live"]["skipped"] and (d / "v" / "one").is_dir()


def test_walk_entry_reads_a_marked_copy_as_a_tree_with_a_clock_of_its_own(tmp_path):
    env = Env(tmp_path)
    d = env.entry("groom", {"notes.md": "n", "package.json": "{}"}, days_old=1)
    c = _copy(d, "v/one", days_old=6)
    nm = d / "node_modules"
    nm.mkdir()
    (nm / "x.js").write_text("1")
    set_age(nm, 2)
    os.utime(c / SW.REBUILD_MARKER, (NOW, NOW))
    os.utime(c, (NOW, NOW))                                       # neither the marker nor its directory is use
    w = SW.walk_entry(str(d))
    key = os.path.join("v", "one")
    assert set(w["regen"]) == {key, "node_modules"} and w["marked"] is False
    assert w["regen"][key]["marked"] is True and w["regen"]["node_modules"]["marked"] is False
    assert w["regen"][key]["files"] == 2 and abs((NOW - w["regen"][key]["newest"]) / 86400 - 6) < 0.01
    assert abs((NOW - w["newest"]) / 86400 - 1) < 0.01            # the entry is judged by notes.md, not the copy's directory


def test_a_marked_copy_with_nothing_in_it_is_as_old_as_its_own_directory(tmp_path):
    env = Env(tmp_path)
    d = env.entry("groom", {"notes.md": "n"}, days_old=1)
    c = d / "v" / "empty"
    c.mkdir(parents=True)
    (c / SW.REBUILD_MARKER).write_text("", encoding="utf-8")
    set_age(c, 0.1)                                               # a copy that was only just begun
    r = SW.walk_entry(str(d))["regen"][os.path.join("v", "empty")]
    assert abs((NOW - r["newest"]) / 86400 - 0.1) < 0.01          # never taken for an idle one


def test_a_marked_entry_is_read_by_what_it_holds(tmp_path):
    env = Env(tmp_path)
    snap = env.entry("snap", {"f.txt": "x"}, days_old=5)
    (snap / SW.REBUILD_MARKER).write_text("", encoding="utf-8")
    set_age(snap, 5)
    os.utime(snap / SW.REBUILD_MARKER, (NOW, NOW))
    w = SW.walk_entry(str(snap))
    assert w["marked"] is True and abs((NOW - w["newest"]) / 86400 - 5) < 0.01


# -- the size budget ----------------------------------------------------------------------------------------

def test_over_its_budget_the_largest_idle_entries_go_first_until_the_rest_fits(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _sized(env, "big", 3, 5)
    _sized(env, "mid", 2, 4)
    _sized(env, "small", 1, 6)
    _sized(env, "fresh", 1, 1)                                    # inside the pressure window: never taken
    doc = _doc(env, monkeypatch, capsys, "--budget-gib", _gib(4.5))
    got = _by_name(doc)
    assert got["big"]["verdict"] == "delete" and got["big"]["reason"].startswith("scratch over its budget")
    assert {n: got[n]["verdict"] for n in ("mid", "small", "fresh")} == {
        "mid": "keep-young", "small": "keep-young", "fresh": "keep-young"}
    b = doc["agents"]["alpha"]["budget"]
    assert b["pressed"] == 1 and b["after_bytes"] <= b["budget_bytes"] < b["disk_bytes"]
    assert not doc["meta"]["corpus"].get("skipped")               # nothing was 14 days old: the budget alone read the corpus


def test_under_its_budget_nothing_is_pressed(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _sized(env, "big", 3, 5)
    _sized(env, "mid", 2, 4)
    doc = _doc(env, monkeypatch, capsys)                          # the default budget is 10 GiB
    assert {e["verdict"] for e in doc["entries"]} == {"keep-young"}
    assert doc["agents"]["alpha"]["budget"]["pressed"] == 0 and doc["meta"]["corpus"]["skipped"]


def test_a_budget_of_zero_is_no_budget(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _sized(env, "big", 3, 5)
    _sized(env, "mid", 2, 4)
    doc = _doc(env, monkeypatch, capsys, "--budget-gib", "0")
    assert {e["verdict"] for e in doc["entries"]} == {"keep-young"} and doc["agents"]["alpha"]["budget"]["pressed"] == 0


def test_an_entry_touched_inside_the_pressure_window_is_never_taken(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _sized(env, "a", 3, 2)
    _sized(env, "b", 2, 1)
    assert env.run(monkeypatch, "--budget-gib", _gib(1)) == 0
    out = capsys.readouterr().out
    assert verdicts(out) == {"keep-young": 2}
    assert "budget alpha:" in out and "STILL OVER" in out         # the report says what the budget could not reach


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_a_held_entry_is_not_taken_by_the_budget(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    big = _sized(env, "big", 3, 5)
    _sized(env, "mid", 2, 4)
    _sized(env, "small", 1, 6)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=str(big))
    try:
        time.sleep(1.0)
        got = _by_name(_doc(env, monkeypatch, capsys, "--budget-gib", _gib(3.5)))
        assert got["big"]["verdict"] == "keep-young"              # it could not move, and every run would spend itself on it
        assert got["mid"]["verdict"] == "delete" and got["small"]["verdict"] == "delete"
    finally:
        proc.kill()
        proc.wait()


def test_a_pinned_entry_is_not_taken_by_the_budget(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _sized(env, "big", 3, 5)
    _sized(env, "mid", 2, 4)
    _sized(env, "small", 1, 6)
    _pin(env, "big", days_old=5)
    got = _by_name(_doc(env, monkeypatch, capsys, "--budget-gib", _gib(3.5)))
    assert got["big"]["verdict"] == "keep-pinned" and got["mid"]["verdict"] == "delete"


def test_what_already_leaves_is_counted_out_before_the_budget_presses(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _sized(env, "gone", 3, 20)                                    # old and uncited: leaves whatever the budget says
    _sized(env, "idle", 2, 5)
    _sized(env, "other", 1, 5)
    doc = _doc(env, monkeypatch, capsys, "--budget-gib", _gib(3.5))   # 6 MiB in all, 3 of them leave anyway
    got = _by_name(doc)
    assert got["gone"]["verdict"] == "delete" and got["idle"]["verdict"] == "keep-young" and got["other"]["verdict"] == "keep-young"
    assert doc["agents"]["alpha"]["budget"]["pressed"] == 0


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_a_pressed_entry_a_store_names_is_archived_before_it_goes(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _sized(env, "big", 3, 5)
    _sized(env, "small", 1, 5)
    env.cite("scratch/big")
    assert env.run(monkeypatch, "--apply", "--budget-gib", _gib(2)) == 0
    capsys.readouterr()
    assert not (env.scratch / "big").exists() and (env.scratch / "small").exists()
    adir = env.archive_dir()
    assert (adir / LABEL / "big" / "data.bin").stat().st_size == 3 * 1024 * 1024 and sums_ok(adir)


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_the_budget_report_counts_what_the_archive_cap_leaves_in_place(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _sized(env, "a", 3, 6)
    _sized(env, "b", 2, 5)
    _sized(env, "c", 1, 5)
    env.cite("scratch/a scratch/b")
    doc = _doc(env, monkeypatch, capsys, "--budget-gib", _gib(1.5), "--archive-cap-gib", _gib(3.5))
    got = _by_name(doc)
    assert got["a"]["verdict"] == "archive-then-delete" and got["b"]["verdict"] == "keep-cited-no-archive"
    b = doc["agents"]["alpha"]["budget"]
    stays = sum(e["disk_bytes"] for e in doc["entries"] if e["verdict"] not in SW.MOVED)
    assert b["after_bytes"] == stays and stays > b["budget_bytes"]    # b waits for the next run's cap: still over


def test_the_free_space_asked_for_the_archive_is_what_can_be_archived_not_the_cap(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    _sized(env, "big", 3, 5)
    _sized(env, "small", 1, 5)
    seen = []
    real = SW.dest_check

    def spy(dest, scratch_dirs, need):
        seen.append(need)
        return real(dest, scratch_dirs, need)
    monkeypatch.setattr(SW, "dest_check", spy)
    _doc(env, monkeypatch, capsys, "--budget-gib", _gib(2))
    assert seen == [4 * 1024 * 1024]                              # the two idle entries, not the 2 GiB cap


# -- a listing of scratch is not a citation -------------------------------------------------------------------

def _listing(env, names, rel="notes/listing.txt"):
    p = env.world / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join("temp/scratch/sid-aaa/%s/out.log" % n for n in names) + "\n", encoding="utf-8")
    return p


def test_a_loose_file_naming_a_hundred_entries_cites_none_of_them(tmp_path):
    env = Env(tmp_path)
    names = ["e%03d" % i for i in range(SW.LISTING_MIN_NAMES)]
    _listing(env, names)
    cited, stats = SW.scan_citations(set(names), SW.corpus_plan(env.world, env.agents), "asp-001")
    assert cited == {} and stats["control_ok"] is True
    assert stats["listings"] == 1 and stats["listing_files"] == ["world/notes/listing.txt"]


def test_one_name_short_of_a_listing_still_cites(tmp_path):
    env = Env(tmp_path)
    names = ["e%03d" % i for i in range(SW.LISTING_MIN_NAMES - 1)]
    _listing(env, names)
    cited, stats = SW.scan_citations(set(names), SW.corpus_plan(env.world, env.agents), "asp-001")
    assert set(cited) == set(names) and stats["listings"] == 0


def test_the_same_names_in_a_narrative_store_still_cite_them(tmp_path):
    env = Env(tmp_path)
    names = ["e%03d" % i for i in range(SW.LISTING_MIN_NAMES + 20)]
    env.cite("scratch/" + " scratch/".join(names))                # aspirations.jsonl is plain: many records name many entries
    cited, stats = SW.scan_citations(set(names), SW.corpus_plan(env.world, env.agents), "asp-001")
    assert set(cited) == set(names) and stats["listings"] == 0


@pytest.mark.skipif(not HAVE_LIVE, reason="needs /proc or psutil")
def test_an_old_entry_named_only_by_a_listing_is_deleted_and_a_real_reference_still_archives(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    names = ["e%03d" % i for i in range(SW.LISTING_MIN_NAMES + 20)]
    for n in names:
        env.entry(n)
    _listing(env, names)
    (env.world / "notes" / "ref.txt").write_text("the numbers are in scratch/e007\n", encoding="utf-8")
    doc = _doc(env, monkeypatch, capsys, "--top", "500")
    got = _by_name(doc)
    assert got["e007"]["verdict"] == "archive-then-delete" and got["e007"]["cited_by"] == ["world/notes/ref.txt"]
    assert {got[n]["verdict"] for n in names if n != "e007"} == {"delete"}
    assert doc["meta"]["corpus"]["listings"] == 1 and doc["meta"]["corpus"]["listing_files"] == ["world/notes/listing.txt"]
