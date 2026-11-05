"""session-scratch-sweep.py - hermetic unit tests ().

Every path is injected: a throw-away project under tmp_path stands in for the
repo, its world dir and its agents dir. `now` is moved 40 days into the future so
files created by the test are old by ctime (which cannot be back-dated) and an
entry is made "young" by setting its mtime to one day before that `now`.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_session_scratch_sweep.py -q
"""
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import time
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
HAVE_PROC = os.path.isdir("/proc/self")


def set_age(path, days_ago):
    """mtime/atime of path and everything in it -> NOW - days_ago."""
    t = NOW - days_ago * 86400
    for root, dirs, files in os.walk(path):
        for n in dirs + files:
            os.utime(os.path.join(root, n), (t, t), follow_symlinks=False)
    os.utime(path, (t, t), follow_symlinks=False)


class Env:
    def __init__(self, tmp_path):
        self.root = tmp_path / "proj"
        self.world = self.root / "world"
        self.agents = self.root / "agents"
        self.sessions = self.agents / "alpha" / "sessions"
        self.scratch = self.sessions / "sid-aaa" / "scratch"
        self.archive = tmp_path / "archive"
        for d in (self.world, self.scratch, self.archive):
            d.mkdir(parents=True)
        (self.world / "aspirations.jsonl").write_text(
            json.dumps({"id": "asp-001", "note": "seed"}) + "\n", encoding="utf-8")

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
        if len(parts) >= 3 and parts[0] in ("delete", "archive-then-delete", "keep-young", "keep-live",
                                           "keep-cited-no-archive", "keep-symlink", "keep-pinned"):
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

def test_cited_entry_needs_an_archive_destination(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("it559")
    env.cite("evidence in agents/alpha/sessions/x/scratch/it559/out.log")
    assert env.run(monkeypatch) == 0
    assert verdicts(capsys.readouterr().out) == {"keep-cited-no-archive": 1}
    assert env.run(monkeypatch, "--archive-to", str(env.archive), "--allow-same-device") == 0
    assert verdicts(capsys.readouterr().out) == {"archive-then-delete": 1}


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
    env.entry("old-uncited")
    assert env.run(monkeypatch) == 0
    out = capsys.readouterr().out
    assert verdicts(out) == {"keep-cited-no-archive": 1}
    assert "citation scan not verified" in out


def test_names_the_token_regex_cannot_see_use_substring_fallback(tmp_path):
    env = Env(tmp_path)
    env.cite("kept scratch/my dir/file")
    cited, _ = SW.scan_citations({"my dir"}, SW.corpus_plan(env.world, env.agents), "asp-001")
    assert "my dir" in cited


# -- live holders, symlinks, kinds -------------------------------------------

@pytest.mark.skipif(not HAVE_PROC, reason="needs /proc")
def test_running_process_inside_an_entry_keeps_it(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("held")
    env.entry("free")
    proc = subprocess.Popen(["sleep", "30"], cwd=str(d))
    try:
        time.sleep(0.3)
        assert env.run(monkeypatch) == 0
        assert verdicts(capsys.readouterr().out) == {"keep-live": 1, "delete": 1}
    finally:
        proc.kill()
        proc.wait()


def test_top_level_symlink_is_never_followed(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious").write_text("keep me")
    os.symlink(outside, env.scratch / "link")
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


def test_hard_links_count_files_twice_but_disk_once(tmp_path):
    d = tmp_path / "hl"
    d.mkdir()
    (d / "a").write_text("y" * 8192)
    os.link(d / "a", d / "b")
    w = SW.walk_entry(str(d))
    assert w["files"] == 2 and w["bytes"] == 2 * 8192
    one = os.stat(d / "a").st_blocks * 512
    assert w["disk_bytes"] == one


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


def test_dirty_git_checkout_is_archived_even_when_uncited(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("co", {"a.txt": "a"})
    _git(d, "init", "-q", "-b", "main")
    (d / "a.txt").write_text("changed")
    set_age(d, 20)
    assert env.run(monkeypatch, "--archive-to", str(env.archive), "--allow-same-device") == 0
    assert verdicts(capsys.readouterr().out) == {"archive-then-delete": 1}


# -- destination checks -------------------------------------------------------

def test_dest_check_refusals(tmp_path):
    scratch = tmp_path / "s"
    scratch.mkdir()
    ok = tmp_path / "dest"
    ok.mkdir()
    assert SW.dest_check(tmp_path / "missing", [str(scratch)], 10, True).startswith("archive destination")
    assert "same device" in SW.dest_check(ok, [str(scratch)], 10, False)
    assert SW.dest_check(ok, [str(scratch)], 10, True) is None
    inner = scratch / "inner"
    inner.mkdir()
    assert "inside a scratch dir" in SW.dest_check(inner, [str(scratch)], 10, True)
    assert "GiB free" in SW.dest_check(ok, [str(scratch)], 10 ** 18, True)


def test_main_refuses_a_bad_destination_before_touching_anything(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("old-uncited")
    before = tree_state(env.root)
    assert env.run(monkeypatch, "--apply", "--archive-to", str(tmp_path / "nope")) == 3
    assert "REFUSED" in capsys.readouterr().err and tree_state(env.root) == before


# -- apply --------------------------------------------------------------------

def sums_ok(run_dir):
    for line in (run_dir / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        sha, rel = line.split("  ", 1)
        assert hashlib.sha256((run_dir / rel).read_bytes()).hexdigest() == sha
    return True


def only_run_dir(base):
    runs = [p for p in base.iterdir() if p.name.startswith("scratch-sweep-")]
    assert len(runs) == 1
    return runs[0]


def test_apply_archives_cited_entry_verifies_then_deletes(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("it559", {"a.txt": "alpha", "sub/b.bin": "b" * 5000, "sub/deeper/c.txt": "c"})
    os.makedirs(d / "empty-dir")
    os.symlink("a.txt", d / "link")
    set_age(d, 20)
    env.cite("evidence in scratch/it559/a.txt")
    assert env.run(monkeypatch, "--apply", "--archive-to", str(env.archive), "--allow-same-device") == 0
    out = capsys.readouterr().out
    assert "applied: 1 of 1 planned entries deleted" in out
    assert not d.exists()
    run = only_run_dir(env.archive)
    arch = run / "sid-aaa" / "it559"
    assert (arch / "a.txt").read_text() == "alpha" and (arch / "sub" / "b.bin").stat().st_size == 5000
    assert os.readlink(arch / "link") == "a.txt" and (arch / "empty-dir").is_dir()
    assert sums_ok(run)
    assert "status: COMPLETE" in (run / "RECEIPT.md").read_text()
    res = [json.loads(x) for x in (run / "results.jsonl").read_text().splitlines()]
    assert res[0]["outcome"] == "deleted" and res[0]["archive"]["ok"] is True
    man = [json.loads(x) for x in (run / "manifest.jsonl").read_text().splitlines()]
    assert man[0]["name"] == "it559" and man[0]["verdict"] == "archive-then-delete"
    assert not list(run.rglob("*.partial"))


def test_apply_deletes_uncited_entries_after_writing_the_manifest(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    old = env.entry("old-uncited")
    fresh = env.entry("fresh", days_old=1)
    assert env.run(monkeypatch, "--apply") == 0
    capsys.readouterr()
    assert not old.exists() and fresh.exists()
    run = only_run_dir(env.root / "core" / "logs" / "session-scratch-sweep")
    man = [json.loads(x) for x in (run / "manifest.jsonl").read_text().splitlines()]
    assert [m["name"] for m in man] == ["old-uncited"] and man[0]["files"] == 1 and man[0]["bytes"] == 100
    assert (run / "RECEIPT.md").is_file()


def test_failed_read_back_keeps_the_source(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    d = env.entry("it559", {"a.txt": "alpha"})
    env.cite("scratch/it559")
    real = SW.copy_hash

    def corrupting(src, dst):
        sha, n = real(src, dst)
        with open(dst, "ab") as fh:
            fh.write(b"!")                                    # the archive no longer equals the source
        return sha, n
    monkeypatch.setattr(SW, "copy_hash", corrupting)
    assert env.run(monkeypatch, "--apply", "--archive-to", str(env.archive), "--allow-same-device") == 4
    out = capsys.readouterr().out
    assert "archive-failed: source kept" in out
    assert (d / "a.txt").read_text() == "alpha"
    run = only_run_dir(env.archive)
    assert (run / "sid-aaa" / "it559.FAILED").is_dir() and not (run / "sid-aaa" / "it559").exists()
    assert "status: PARTIAL" in (run / "RECEIPT.md").read_text()


def test_entry_changed_after_enumeration_is_not_deleted(tmp_path):
    env = Env(tmp_path)
    d = env.entry("racy", {"a.txt": "one"})
    roots = SW.discover(env.sessions, None)
    entries = SW.enumerate_entries(roots)
    SW.annotate(entries, now=NOW, min_age_days=7, keep=set(), archive_ok=False, cited={}, cited_ok=True,
                holders={}, live_ok=True, git_check=None)
    assert entries[0]["verdict"] == "delete"
    (d / "a.txt").write_text("two-and-longer")                # a writer arrived after the listing
    os.utime(d / "a.txt", (NOW, NOW))
    run_dir, results = SW.run_apply(entries, agent="alpha", min_age_days=7, archive_to=None,
                                    log_base=env.root / "logs", limit=None, now_fn=lambda: NOW)
    assert results[0]["outcome"] == "kept: changed since enumeration" and d.exists()


def test_limit_entries_takes_the_oldest_first(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    env.entry("newer", days_old=10)
    env.entry("oldest", days_old=30)
    env.entry("middle", days_old=20)
    assert env.run(monkeypatch, "--apply", "--limit-entries", "2") == 0
    capsys.readouterr()
    assert sorted(p.name for p in env.scratch.iterdir()) == ["newer"]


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


def test_single_file_entry_roundtrip(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path)
    f = env.scratch / "notes.txt"
    f.write_text("single")
    set_age(f, 20)
    env.cite("scratch/notes.txt")
    assert env.run(monkeypatch, "--apply", "--archive-to", str(env.archive), "--allow-same-device") == 0
    capsys.readouterr()
    run = only_run_dir(env.archive)
    assert not f.exists() and (run / "sid-aaa" / "notes.txt").read_text() == "single" and sums_ok(run)


# -- CLI safety ---------------------------------------------------------------

def test_help_is_safe_and_unknown_flags_are_refused():
    script = str(SCRIPT_DIR / "session-scratch-sweep.py")
    ok = subprocess.run([sys.executable, script, "--help"], capture_output=True, text=True)
    assert ok.returncode == 0 and "Dry run unless --apply" in ok.stdout
    bad = subprocess.run([sys.executable, script, "--bogus"], capture_output=True, text=True)
    assert bad.returncode == 2
