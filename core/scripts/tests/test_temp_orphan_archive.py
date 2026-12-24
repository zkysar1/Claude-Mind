"""temp-orphan-archive.py - hermetic unit tests ().

Every path is injected: a throw-away project under tmp_path stands in for the
repo, its world dir and its agents dir. `now` is moved into the future so files
created by the test are old by ctime; an item is made "young" by back-dating.
The claim guard (claim_verdict) is PURE: its four no-act conditions and the
one act condition are tested by injecting (owned, provenance, remote_holder,
backend_kind) - no backend, no DDB, no monkeypatch of the ownership module.
The stay-put classes and the move path go through select_candidates() and
run_agent() against a real temp/ dir.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_temp_orphan_archive.py -q
"""
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import _paths  # noqa: E402


def load_mod():
    spec = importlib.util.spec_from_file_location(
        "temp_orphan_archive", SCRIPT_DIR / "temp-orphan-archive.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


TOA = load_mod()
# build_pending() measures freshness with its OWN now=time.time() against
# age_min=120 minutes, so the injected now must be REAL wall-clock or a
# back-dated item reads as 'fresh' to build_pending while the lane gate (which
# takes now=NOW) sees it as old. Back-dating mtime relative to real now keeps
# both gates in agreement; ctime cannot be back-dated, but the age gate's
# max(mtime, ctime) still reads old once mtime is pushed back.
NOW = time.time()
NOFOLLOW = os.utime in os.supports_follow_symlinks


def _touch(p, t):
    if NOFOLLOW:
        os.utime(p, (t, t), follow_symlinks=False)
    elif not os.path.islink(p):
        os.utime(p, (t, t))


def set_age(path, days_ago):
    """mtime/atime of path and everything in it -> NOW - days_ago. ctime cannot
    be back-dated on any OS, so an item is only 'old' by ctime once real time
    has passed; here `now` is NOW (40d ahead) and the age gate compares against
    newest_mtime, which for a freshly created file is max(mtime, ctime)=ctime
    (creation = real now, 40d in the past relative to NOW). So a file made now
    is already 'old' by the gate unless its mtime is pushed forward."""
    t = NOW - days_ago * 86400
    if os.path.isdir(path) and not os.path.islink(path):
        for root, dirs, files in os.walk(path):
            for n in dirs + files:
                _touch(os.path.join(root, n), t)
    _touch(path, t)


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.root = tmp_path / "proj"
        self.world = self.root / "world"
        self.agents = self.root / "agents"
        self.adir = self.agents / "alpha"
        self.temp = self.adir / "temp"
        self.archive = self.root / "core" / "logs" / "temp-archive"
        self.temp.mkdir(parents=True)
        self.world.mkdir(parents=True)
        (self.world / "aspirations.jsonl").write_text(
            json.dumps({"id": "asp-001", "note": "seed"}) + "\n", encoding="utf-8")
        # Redirect the module-level path roots to this throwaway project so a
        # main()-level run touches the tmp tree, not the live checkout.
        monkeypatch.setattr(_paths, "PROJECT_ROOT", self.root)
        monkeypatch.setattr(_paths, "WORLD_DIR", self.world)
        monkeypatch.setattr(_paths, "agents_root", lambda: self.agents)
        monkeypatch.setattr(_paths, "agent_dir",
                            lambda name: self.agents / name)
        # build_pending calls cited_index(), which spawns temp-citation-ratchet.py
        # against the REAL stores. A unit test must not carry a live-store
        # dependency (and the citation ratchet reads the live tree, so a tmp-env
        # file would never surface as a candidate). Stub it to an empty index:
        # nothing is cited, so the cited stay-put class is exercised by its own
        # injected case instead.
        monkeypatch.setattr(TOA.temp_decisions, "cited_index", lambda: {})
        import temp_decisions as td
        monkeypatch.setattr(td, "cited_index", lambda: {})

    def make_file(self, name, content="x", days_old=10):
        p = self.temp / name
        p.write_text(content, encoding="utf-8")
        set_age(p, days_old)
        return p

    def make_dir(self, name, days_old=10, files=("a.txt",)):
        d = self.temp / name
        d.mkdir()
        for f in files:
            (d / f).write_text("data", encoding="utf-8")
        set_age(d, days_old)
        return d


# -- the claim guard: the four no-act conditions + the one act condition -------

def test_local_backend_never_acts():
    may, why = TOA.claim_verdict("alpha", owned=set(), provenance="live-claims",
                                 remote_holder=True, backend_kind="local")
    assert not may and "local backend" in why


def test_transient_error_never_acts_even_with_empty_owned():
    # THE TRAP: 'transient-error' returns an EMPTY owned set; reading empty as
    # 'not mine' would move the main box's own files.
    may, why = TOA.claim_verdict("alpha", owned=set(), provenance="transient-error",
                                 remote_holder=True, backend_kind="own-cloud")
    assert not may and "never acts" in why


def test_unknown_machine_never_acts():
    may, why = TOA.claim_verdict("alpha", owned=set(), provenance="unknown-machine",
                                 remote_holder=True, backend_kind="own-cloud")
    assert not may and "never acts" in why


def test_claim_holding_box_never_acts():
    # This machine IS the main box for alpha: it holds the claim.
    may, why = TOA.claim_verdict("alpha", owned={"alpha"}, provenance="live-claims",
                                 remote_holder=True, backend_kind="own-cloud")
    assert not may and "main box" in why


def test_agent_running_nowhere_never_acts():
    # Claim read proven, this box does not hold it, but no OTHER machine runs it.
    may, why = TOA.claim_verdict("alpha", owned=set(), provenance="live-claims",
                                 remote_holder=False, backend_kind="own-cloud")
    assert not may and "running nowhere" in why


def test_orphan_acts_when_all_four_hold():
    may, why = TOA.claim_verdict("alpha", owned=set(), provenance="live-claims",
                                 remote_holder=True, backend_kind="own-cloud")
    assert may and "fresh RUNNING claim" in why


# -- remote_running_holder: fail-closed on any read failure ------------------

class _Claim:
    def __init__(self, agent, machine, state, hb):
        self.agent, self.machine_id, self.agent_state, self.heartbeat_at = agent, machine, state, hb


def test_remote_holder_true_for_fresh_running_peer(monkeypatch):
    claims = [_Claim("alpha", "machine-A", "RUNNING", time.time() - 100)]
    import types
    be = types.SimpleNamespace(list_runner_claims=lambda: claims)
    monkeypatch.setattr("storage_backend.get_backend", lambda: be)
    ok, why = TOA.remote_running_holder("alpha", me="machine-B", stale_seconds=3900)
    assert ok and "machine-A" in why


def test_remote_holder_false_when_peer_stale(monkeypatch):
    claims = [_Claim("alpha", "machine-A", "RUNNING", time.time() - 99999)]
    import types
    be = types.SimpleNamespace(list_runner_claims=lambda: claims)
    monkeypatch.setattr("storage_backend.get_backend", lambda: be)
    ok, why = TOA.remote_running_holder("alpha", me="machine-B", stale_seconds=3900)
    assert not ok


def test_remote_holder_false_when_own_machine(monkeypatch):
    # The row for THIS machine is not 'another machine'.
    claims = [_Claim("alpha", "machine-B", "RUNNING", time.time() - 10)]
    import types
    be = types.SimpleNamespace(list_runner_claims=lambda: claims)
    monkeypatch.setattr("storage_backend.get_backend", lambda: be)
    ok, why = TOA.remote_running_holder("alpha", me="machine-B", stale_seconds=3900)
    assert not ok


def test_remote_holder_false_on_read_failure(monkeypatch):
    def boom():
        raise RuntimeError("ddb down")
    import types
    be = types.SimpleNamespace(list_runner_claims=boom)
    monkeypatch.setattr("storage_backend.get_backend", lambda: be)
    ok, why = TOA.remote_running_holder("alpha", me="machine-B", stale_seconds=3900)
    assert not ok and "unreadable" in why


# -- select_candidates: stay-put classes (outcome 3) -------------------------

def test_fresh_item_stays(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    p = env.make_file("fresh.txt", days_old=1)   # 1 day old < 7-day gate
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert [c["name"] for c in cands] == []


def test_week_old_uncited_file_is_a_candidate(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_file("old.txt", days_old=10)
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert [c["name"] for c in cands] == ["old.txt"]


def test_decision_in_force_keeps_item(tmp_path, monkeypatch):
    # A 'keep' decision in force: build_pending excludes it, so it is not a candidate.
    # The fp must be the item's real fingerprint or the row reads as
    # 'changed-since-decision' (still pending) instead of 'keep in force'.
    import temp_decisions as td
    env = Env(tmp_path, monkeypatch)
    env.make_file("kept.txt", days_old=10)
    fp = "sha256:" + td.file_sha256(str(env.temp / "kept.txt"))
    td.append_rows(str(env.temp), [{"ts": TOA.utc_stamp(NOW), "item": "kept.txt",
                                    "kind": "file", "decision": "keep", "why": "reviewer",
                                    "fp": fp, "by": "test", "host": "h"}])
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert [c["name"] for c in cands] == []


def test_dotfile_stays(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_file(".hidden", days_old=10)
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert [c["name"] for c in cands] == []


def test_drained_dir_stays(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_dir("drained", days_old=10)
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert "drained" not in [c["name"] for c in cands]


def test_scratch_dir_stays(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_dir("scratch", days_old=10)
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert "scratch" not in [c["name"] for c in cands]


def test_receipted_dir_stays(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    d = env.make_dir("receipted", days_old=10)
    (d / "RECEIPT.md").write_text("# receipt", encoding="utf-8")
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert "receipted" not in [c["name"] for c in cands]


# Both record sets readable, so a stub reaches the per-item guards instead of the refusal for an
# unreadable set. Each stubbed test also lists an old, free control item that must stay a candidate,
# so its assertion fails if the guard it is named for is removed.
LOOKUPS_OK = {"cited_lookup": "ok", "tracked_lookup": "ok"}
FREE_FILE = {"name": "free.txt", "kind": "file", "cited": False, "why_pending": "undecided"}


def test_cited_item_stays(tmp_path, monkeypatch):
    # build_pending marks cited items; select_candidates skips cited.
    env = Env(tmp_path, monkeypatch)
    env.make_file("cited.txt", days_old=10)
    env.make_file("free.txt", days_old=10)
    monkeypatch.setattr(TOA.temp_decisions, "build_pending",
                        lambda *a, **k: ([{"name": "cited.txt", "kind": "file", "cited": True,
                                           "why_pending": "undecided"}, FREE_FILE], LOOKUPS_OK))
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert [c["name"] for c in cands] == ["free.txt"]


def test_dirty_git_dir_stays(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_dir("gitdir", days_old=10)
    env.make_file("free.txt", days_old=10)
    monkeypatch.setattr(TOA.temp_decisions, "build_pending",
                        lambda *a, **k: ([{"name": "gitdir", "kind": "dir", "cited": False,
                                           "git": {"unpushed": False, "dirty": True},
                                           "why_pending": "undecided"}, FREE_FILE], LOOKUPS_OK))
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert [c["name"] for c in cands] == ["free.txt"]


def test_unpushed_git_dir_stays(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_dir("gitdir", days_old=10)
    env.make_file("free.txt", days_old=10)
    monkeypatch.setattr(TOA.temp_decisions, "build_pending",
                        lambda *a, **k: ([{"name": "gitdir", "kind": "dir", "cited": False,
                                           "git": {"unpushed": True, "dirty": False},
                                           "why_pending": "undecided"}, FREE_FILE], LOOKUPS_OK))
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert [c["name"] for c in cands] == ["free.txt"]


def test_held_item_stays(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_file("held.txt", days_old=10)
    # Inject a live-process hold.
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0,
                                     live_holds={"held.txt": [99999]})
    assert [c["name"] for c in cands] == []


# -- run_agent: the move path (outcome 1) ------------------------------------

def _force_orphan(monkeypatch, owned=None):
    """Make _owned_for_box report an orphan: live-claims, this box holds no
    claim, backend own-cloud."""
    monkeypatch.setattr(TOA, "_owned_for_box",
                        lambda: (owned if owned is not None else set(), "live-claims", "own-cloud"))
    monkeypatch.setattr(TOA, "remote_running_holder",
                        lambda *a, **k: (True, "machine-A holds a fresh RUNNING claim"))


def test_dry_run_moves_nothing(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_file("old.txt", days_old=10)
    _force_orphan(monkeypatch)
    rec = TOA.run_agent("alpha", env.adir, apply=False, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    assert rec["acted"] and [m["name"] for m in rec["moved"]] == ["old.txt"]
    assert rec["moved"][0]["outcome"] == "would-move"
    assert (env.temp / "old.txt").exists()          # untouched in dry run


def test_apply_moves_item_and_verifies(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    src = env.make_file("old.txt", content="payload-abc", days_old=10)
    before_sha = TOA.sha_file(str(src))
    _force_orphan(monkeypatch)
    rec = TOA.run_agent("alpha", env.adir, apply=True, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    assert rec["acted"] and rec["moved"][0]["outcome"] == "moved"
    assert not (env.temp / "old.txt").exists()      # original removed
    # The archive holds the same bytes.
    adir = Path(rec["archive_dir"])
    archived = adir / "old.txt"
    assert archived.exists()
    assert TOA.sha_file(str(archived)) == before_sha
    # temp/ plus archive hold the same files as before: the item is in the archive.
    assert (adir / "RECEIPT.md").exists()
    # A decision-log row was written.
    ledger = env.temp / ".temp-decisions.jsonl"
    rows = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert any(r.get("item") == "old.txt" and r.get("lane") == "orphan-archive" for r in rows)


def test_apply_never_overwrites_existing_archive_path(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_file("old.txt", days_old=10)
    _force_orphan(monkeypatch)
    # Pre-create the archive folder with the item's name already in it.
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(NOW))
    adir = env.archive / "alpha" / ("temp-archive-" + stamp)
    adir.mkdir(parents=True)
    (adir / "old.txt").write_text("something else", encoding="utf-8")
    rec = TOA.run_agent("alpha", env.adir, apply=True, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    assert rec["acted"]
    left = [r for r in rec["left"] if r["name"] == "old.txt"]
    assert left and "never overwrite" in left[0]["outcome"]
    assert (env.temp / "old.txt").exists()          # original stays
    assert (adir / "old.txt").read_text(encoding="utf-8") == "something else"


def test_local_backend_run_agent_never_acts(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_file("old.txt", days_old=10)
    monkeypatch.setattr(TOA, "_owned_for_box", lambda: (None, "local-backend", "local"))
    rec = TOA.run_agent("alpha", env.adir, apply=True, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    assert not rec["acted"]
    assert (env.temp / "old.txt").exists()


def test_claim_holding_box_run_agent_never_acts(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_file("old.txt", days_old=10)
    _force_orphan(monkeypatch, owned={"alpha"})     # this box holds the claim
    rec = TOA.run_agent("alpha", env.adir, apply=True, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    assert not rec["acted"]
    assert (env.temp / "old.txt").exists()


def test_running_nowhere_run_agent_never_acts(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_file("old.txt", days_old=10)
    monkeypatch.setattr(TOA, "_owned_for_box", lambda: (set(), "live-claims", "own-cloud"))
    monkeypatch.setattr(TOA, "remote_running_holder", lambda *a, **k: (False, "no peer"))
    rec = TOA.run_agent("alpha", env.adir, apply=True, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    assert not rec["acted"]
    assert (env.temp / "old.txt").exists()


def test_failed_claim_read_never_acts(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    env.make_file("old.txt", days_old=10)
    def boom():
        raise RuntimeError("claim table down")
    monkeypatch.setattr(TOA, "_owned_for_box", boom)
    rec = TOA.run_agent("alpha", env.adir, apply=True, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    assert not rec["acted"] and "claim read failed" in rec["error"]
    assert (env.temp / "old.txt").exists()


# -- the move primitives ------------------------------------------------------

def test_copy_verify_roundtrip(tmp_path):
    src = tmp_path / "src.txt"
    src.write_text("hello", encoding="utf-8")
    dst = tmp_path / "dst.txt"
    rec = TOA.copy_item(str(src), str(dst))
    ver = TOA.verify_item(str(dst), rec)
    assert ver["ok"] and ver["files"] == 1


def test_verify_detects_corruption(tmp_path):
    src = tmp_path / "src.txt"
    src.write_text("hello", encoding="utf-8")
    dst = tmp_path / "dst.txt"
    rec = TOA.copy_item(str(src), str(dst))
    dst.write_text("CORRUPTED", encoding="utf-8")   # tamper after copy
    ver = TOA.verify_item(str(dst), rec)
    assert not ver["ok"]


def test_copy_tree_roundtrip(tmp_path):
    src = tmp_path / "tree"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("a", encoding="utf-8")
    (src / "sub" / "b.txt").write_text("bb", encoding="utf-8")
    dst = tmp_path / "dst"
    rec = TOA.copy_item(str(src), str(dst))
    ver = TOA.verify_item(str(dst), rec)
    assert ver["ok"] and ver["files"] == 2


def test_remove_original_tree(tmp_path):
    src = tmp_path / "tree"
    (src / "sub").mkdir(parents=True)
    (src / "a.txt").write_text("a", encoding="utf-8")
    (src / "sub" / "b.txt").write_text("bb", encoding="utf-8")
    errs = TOA.remove_original(str(src))
    assert not errs and not src.exists()


def test_a_file_written_after_the_copy_is_never_deleted(tmp_path, monkeypatch):
    """remove_original deleted the whole tree, not the files it had copied and verified, so a
    file written between the verify and the removal was deleted with no archive copy. Only what
    the copy recorded is removed now; the new file stays in temp/ and the item is reported left."""
    env = Env(tmp_path, monkeypatch)
    item = env.make_dir("proj", days_old=10, files=("a.txt",))
    _force_orphan(monkeypatch)
    real_verify = TOA.verify_item

    def verify_then_write(dst, rec):
        out = real_verify(dst, rec)
        (item / "late.txt").write_text("written after the copy", encoding="utf-8")
        return out

    monkeypatch.setattr(TOA, "verify_item", verify_then_write)
    rec = TOA.run_agent("alpha", env.adir, apply=True, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    assert (item / "late.txt").read_text(encoding="utf-8") == "written after the copy"
    assert not (item / "a.txt").exists()                        # the copied file did go
    assert (Path(rec["archive_dir"]) / "proj" / "a.txt").exists()
    assert not rec["moved"] and rec["left"][0]["outcome"].startswith("left:")


def test_the_sums_are_on_disk_before_the_original_goes(tmp_path, monkeypatch):
    """The sums were written only after a clean removal. A removal that stopped part-way (a file it
    may not delete, a kill) left files that exist only in the archive with no line in SHA256SUMS,
    and the item's row did not say where its copy is."""
    env = Env(tmp_path, monkeypatch)
    item = env.make_dir("proj", days_old=10, files=("a.txt", "b.txt"))
    _force_orphan(monkeypatch)
    real_unlink, real_remove = os.unlink, TOA.remove_original
    sums_at_removal = []

    def guarded_unlink(path, *a, **k):
        if str(path) == str(item / "b.txt"):
            raise PermissionError(13, "Permission denied", str(path))
        return real_unlink(path, *a, **k)

    def look_then_remove(path, copied=None):
        sums_at_removal.append(next(env.archive.rglob("SHA256SUMS")).read_text(encoding="utf-8"))
        return real_remove(path, copied)

    monkeypatch.setattr(TOA, "remove_original", look_then_remove)
    monkeypatch.setattr(TOA.os, "unlink", guarded_unlink)
    rec = TOA.run_agent("alpha", env.adir, apply=True, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    monkeypatch.setattr(TOA.os, "unlink", real_unlink)
    adir = Path(rec["archive_dir"])
    assert [p.name for p in item.iterdir()] == ["b.txt"]        # a.txt is only in the archive now
    want = ["%s  %s" % (TOA.sha_file(str(adir / n)), n) for n in ("proj/a.txt", "proj/b.txt")]
    assert sums_at_removal[0].splitlines() == want
    assert (adir / "SHA256SUMS").read_text(encoding="utf-8").splitlines() == want
    row = json.loads((adir / "results.jsonl").read_text(encoding="utf-8"))
    assert row["outcome"].startswith("left: original removal failed")
    assert row["archived_to"] == str(adir / "proj")


def test_a_copy_that_fails_leaves_no_partial_copy_and_is_recorded(tmp_path, monkeypatch):
    """A file the lane cannot read made copy_item fail part-way: the half-made copy stayed in the
    archive (one more on every run, since the item stays pending), the receipt said COMPLETE and
    "left: 1 (see results.jsonl)", and results.jsonl held no row for it. The partial copy is now
    removed (the original never left temp/) and every item, moved or left, gets a row."""
    import builtins
    env = Env(tmp_path, monkeypatch)
    item = env.make_dir("proj", days_old=10, files=("a.txt", "b.txt"))
    _force_orphan(monkeypatch)
    real_open = builtins.open

    def guarded_open(path, mode="r", *a, **k):
        if str(path) == str(item / "b.txt") and "r" in mode:
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded_open)
    rec = TOA.run_agent("alpha", env.adir, apply=True, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    monkeypatch.setattr(builtins, "open", real_open)
    adir = Path(rec["archive_dir"])
    assert (item / "a.txt").exists() and (item / "b.txt").exists()     # nothing left temp/
    assert rec["left"][0]["outcome"].startswith("left: copy failed")
    assert not (adir / "proj").exists(), "a partial copy stayed in the archive"
    rows = [json.loads(l) for l in (adir / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(r["name"], r["outcome"][:16]) for r in rows] == [("proj", "left: copy faile")]


def test_take_lock_mutual_exclusion(tmp_path):
    lock = tmp_path / "temp-archive.lock"
    assert TOA.take_lock(lock, 60) is None          # first run takes it
    held = TOA.take_lock(lock, 60)
    assert held is not None and held["held_for_s"] is not None   # second is refused
    lock.unlink()                                    # release
    assert TOA.take_lock(lock, 60) is None          # taken again after release

def _lock(env):
    return env.archive.parent / "temp-archive.lock"


def test_a_long_apply_keeps_its_lock_fresh(tmp_path, monkeypatch, capsys):
    """The run lock reads stale after the time budget, 60 s by default, and was never refreshed,
    so a second run could take it while the first was still copying. Each item now refreshes it."""
    env = Env(tmp_path, monkeypatch)
    env.make_file("one.txt", days_old=10)
    env.make_file("two.txt", days_old=10)
    _force_orphan(monkeypatch)
    real_copy = TOA.copy_item
    ages = []

    def copy_then_age_the_lock(src, dst):
        lock = _lock(env)
        ages.append(time.time() - lock.stat().st_mtime)
        old = time.time() - 120
        os.utime(lock, (old, old))          # this item took two minutes
        return real_copy(src, dst)

    monkeypatch.setattr(TOA, "copy_item", copy_then_age_the_lock)
    rc = TOA.main(["--agent", "alpha", "--apply", "--format", "json"], now=NOW)
    capsys.readouterr()
    assert rc == 0 and len(ages) == 2
    assert ages[1] < 60, "the lock read %.0f s old when the second item started" % ages[1]


def test_a_run_never_removes_a_lock_another_run_holds(tmp_path, monkeypatch, capsys):
    """When a second run took the lock as stale, the first run's finally unlinked it, leaving the
    second run unguarded. A run removes the lock only while it still holds it."""
    env = Env(tmp_path, monkeypatch)
    env.make_file("one.txt", days_old=10)
    _force_orphan(monkeypatch)
    real_run_agent = TOA.run_agent

    def run_then_lose_the_lock(*a, **k):
        out = real_run_agent(*a, **k)
        _lock(env).write_text("99999 another-run\n", encoding="utf-8")
        return out

    monkeypatch.setattr(TOA, "run_agent", run_then_lose_the_lock)
    rc = TOA.main(["--agent", "alpha", "--apply", "--format", "json"], now=NOW)
    capsys.readouterr()
    assert rc == 0
    assert _lock(env).read_text(encoding="utf-8") == "99999 another-run\n"


def test_a_finished_apply_removes_its_own_lock(tmp_path, monkeypatch, capsys):
    env = Env(tmp_path, monkeypatch)
    env.make_file("one.txt", days_old=10)
    _force_orphan(monkeypatch)
    assert TOA.main(["--agent", "alpha", "--apply", "--format", "json"], now=NOW) == 0
    capsys.readouterr()
    assert not _lock(env).exists()


# -- regressions: a dry run writes nothing; unknown records and git work stay ----

def test_dry_run_writes_no_archive_folder(tmp_path, monkeypatch):
    # The docstring promises a dry run changes nothing: no archive folder, no
    # receipt, no copies of the candidates.
    env = Env(tmp_path, monkeypatch)
    env.make_file("old.txt", days_old=10)
    env.make_dir("olddir", days_old=10, files=("a.txt", "b.txt"))
    _force_orphan(monkeypatch)
    rec = TOA.run_agent("alpha", env.adir, apply=False, min_age_days=7.0, cap_gib=2.0,
                        now=NOW, deadline=None, clock=time.monotonic, archive_root=env.archive)
    assert sorted(m["name"] for m in rec["moved"]) == ["old.txt", "olddir"]
    assert all(m["outcome"] == "would-move" for m in rec["moved"])
    assert not env.archive.exists()
    assert (env.temp / "old.txt").exists() and (env.temp / "olddir" / "a.txt").exists()


def test_unknown_cited_set_moves_nothing(tmp_path, monkeypatch):
    # cited_index() returns None when the citation scan fails: then no item can
    # be shown uncited, so nothing is a candidate (lane R refuses the same way).
    import temp_decisions as td
    env = Env(tmp_path, monkeypatch)
    env.make_file("old.txt", days_old=10)
    monkeypatch.setattr(td, "cited_index", lambda: None)
    cands, summary = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert cands == [] and "cited" in summary.get("skipped", "")


def test_unreadable_tracked_set_moves_nothing(tmp_path, monkeypatch):
    # tracked_names() returns None when git cannot say which files it tracks: a
    # git-tracked file would then read as pending, so nothing is a candidate.
    import temp_decisions as td
    env = Env(tmp_path, monkeypatch)
    env.make_file("old.txt", days_old=10)
    monkeypatch.setattr(td, "tracked_names", lambda temp_dir: None)
    cands, summary = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert cands == [] and "tracked" in summary.get("skipped", "")


GITC = ["-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false"]


def _git(cwd, *args):
    import subprocess
    subprocess.run(["git", *GITC, *args], cwd=str(cwd), check=True, capture_output=True, text=True)


def _pushed_clone(origin, dest, name):
    """A clone of `origin` at `dest` whose one commit is pushed: clean, nothing to lose."""
    _git(dest.parent, "clone", str(origin), dest.name)
    (dest / "f.txt").write_text(name, encoding="utf-8")
    _git(dest, "add", "f.txt")
    _git(dest, "commit", "-m", name)
    _git(dest, "push", "origin", "HEAD")


@pytest.mark.skipif(__import__("shutil").which("git") is None, reason="git is not installed")
def test_untracked_stashed_detached_and_nested_git_work_stays(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(origin))
    for name in ("pushed", "untracked", "stashed", "detached"):
        _pushed_clone(origin, env.temp / name, name)
    (env.temp / "untracked" / "new-notes.md").write_text("never added", encoding="utf-8")
    (env.temp / "stashed" / "f.txt").write_text("work in progress", encoding="utf-8")
    _git(env.temp / "stashed", "stash")
    _git(env.temp / "detached", "checkout", "--detach")
    (env.temp / "detached" / "f.txt").write_text("on no branch", encoding="utf-8")
    _git(env.temp / "detached", "commit", "-am", "detached work")
    (env.temp / "nested").mkdir()
    _pushed_clone(origin, env.temp / "nested" / "repo", "nested")
    (env.temp / "nested" / "repo" / "new-notes.md").write_text("never added", encoding="utf-8")
    for name in ("pushed", "untracked", "stashed", "detached", "nested"):
        set_age(env.temp / name, 10)
    cands, _ = TOA.select_candidates(env.adir, now=NOW, min_age_days=7.0)
    assert [c["name"] for c in cands] == ["pushed"]
