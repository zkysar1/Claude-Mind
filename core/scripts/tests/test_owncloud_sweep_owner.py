"""test_owncloud_sweep_owner.py -- one own-cloud sweeper per governed root per box ().

THE DEFECT. Two daemons on one box that both sweep a governed root each read the other's
PUT as a store move against their OWN manifest baseline, so every hot append-only file is
pushed once per daemon per tick: 677 versions of one key in 12.3 h (g-374-1385).

What is pinned, and where a pin can fail on its own:

  1. The gate (owncloud_sweep_owner.SweepOwnerGate): one live owner per root and store; a
     different store, a dead pid, an expired or unreadable lock, a read-only root and any
     exception all resolve to "sweep" (the fail-safe direction), and only a fresh lock held
     by another live token stands a daemon down.
  2. THE TWO-DAEMON SWEEP, on the real sweep() against a fake store with the REAL union
     handler: two daemons with separate manifests append-and-tick on one root. WITHOUT the
     gate the hot file is pushed about twice per round (the control, so the gate's effect is
     measured and not assumed); WITH it exactly once per round, by the daemon that owns the
     root, while the pilot still pushes its OWN agents/ dir.
  3. A hard-killed owner (a real child process, SIGKILL) frees the root on the next tick.
  4. The lock file's name stays out of the sync and out of git, and the kill switch parses.
  5. The writer stamp: a fresh whole-object PUT carries writer-machine / writer-clone /
     writer-pid, beside the codec's own keys and never displacing them.

File basename starts with ``test_`` so domain-leak-check.sh skips it.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
sys.path.insert(0, str(SCRIPT_DIR))
PROJECT_ROOT = SCRIPT_DIR.parents[2]

pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
import owncloud_sweep_owner as owner  # noqa: E402
import owncloud_sync as _mod  # noqa: E402
from test_owncloud_sync_merge_lanes import MergeBackend, _jl  # noqa: E402

STORE = "http://store.invalid:9000|test-bucket|test-env"
OTHER_STORE = "http://other.invalid:9000|test-bucket|test-env"


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    for name in ("MACHINE_MULTI", "OWNERSHIP_STALE_SECONDS", "STORAGE_BACKEND",
                 "OWNCLOUD_SWEEP_OWNER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt-default"))


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _gate(store=STORE, *, clock=None, alive=None, host="box-1", pid=1001, clone="primary",
          interval_s=120, log=None, port=19007, on=True):
    return owner.SweepOwnerGate(
        store=store, interval_s=interval_s, clone=clone, machine="m-1", host=host, pid=pid,
        pid_alive=alive, port=(lambda: port), clock=clock or Clock(),
        log=(log if log is not None else (lambda m: None)), on=on)


def _lock_file(root, store=STORE):
    return owner.lock_path(root, store)


# --- 1. the gate ------------------------------------------------------------------------------
def test_first_claim_writes_a_lock_naming_the_owner(tmp_path):
    g = _gate()
    v = g.check(tmp_path)
    assert v.owned and v.reason == "claimed" and v.owner is None
    rec = json.loads(_lock_file(tmp_path).read_text(encoding="utf-8"))
    assert (rec["pid"], rec["port"], rec["clone"], rec["machine"], rec["host"]) == (
        1001, 19007, "primary", "m-1", "box-1")
    assert rec["token"] == g.token and rec["interval_s"] == 120 and rec["beat"] == rec["claimed_at"]


def test_a_live_owner_stands_a_second_daemon_down_and_names_itself(tmp_path):
    a, b = _gate(clone="primary", pid=1), _gate(clone="pilot", pid=2)
    assert a.check(tmp_path).owned
    v = b.check(tmp_path)
    assert not v.owned and v.reason == "owner-live"
    assert (v.owner["clone"], v.owner["pid"], v.owner["token"]) == ("primary", 1, a.token)
    # the lock is still the owner's: standing down writes nothing
    assert json.loads(_lock_file(tmp_path).read_text(encoding="utf-8"))["token"] == a.token


def test_a_different_store_does_not_contend(tmp_path):
    a, b = _gate(STORE), _gate(OTHER_STORE)
    assert a.check(tmp_path).owned and b.check(tmp_path).owned
    assert _lock_file(tmp_path, STORE) != _lock_file(tmp_path, OTHER_STORE)


def test_the_owner_renews_its_heartbeat_and_keeps_the_root(tmp_path):
    clk = Clock()
    a = _gate(clock=clk)
    a.check(tmp_path)
    first = json.loads(_lock_file(tmp_path).read_text(encoding="utf-8"))
    clk.t += 120
    v = a.check(tmp_path)
    again = json.loads(_lock_file(tmp_path).read_text(encoding="utf-8"))
    assert v.owned and v.reason == "held"
    assert again["beat"] == first["beat"] + 120 and again["claimed_at"] == first["claimed_at"]


def test_an_expired_heartbeat_is_taken_over_and_the_old_owner_then_yields(tmp_path):
    clk = Clock()
    a, b = _gate(clock=clk, pid=1, clone="primary"), _gate(clock=clk, pid=2, clone="pilot")
    assert a.check(tmp_path).owned
    clk.t += owner.ttl_for(120) - 1
    assert not b.check(tmp_path).owned          # not yet expired: still the owner's
    clk.t += 2
    v = b.check(tmp_path)
    assert v.owned and v.reason.startswith("took-over:expired")
    back = a.check(tmp_path)                    # the old owner wakes and finds a live successor
    assert not back.owned and back.owner["token"] == b.token


def test_a_dead_pid_on_this_host_frees_the_root_at_once(tmp_path):
    clk = Clock()
    a = _gate(clock=clk, pid=7, host="box-1")
    b = _gate(clock=clk, pid=8, host="box-1", alive=lambda pid: pid != 7)
    a.check(tmp_path)
    clk.t += 5                                   # far inside the TTL: only the pid probe can say dead
    v = b.check(tmp_path)
    assert v.owned and v.reason == "took-over:owner-pid-dead"


def test_a_pid_on_another_host_is_never_probed(tmp_path):
    a = _gate(pid=7, host="box-1")
    probed = []
    b = _gate(pid=8, host="box-2", alive=lambda pid: probed.append(pid) or False)
    a.check(tmp_path)
    assert not b.check(tmp_path).owned           # judged by its fresh heartbeat alone
    assert probed == []


@pytest.mark.parametrize("probe", [lambda pid: None, lambda pid: (_ for _ in ()).throw(OSError("no")),
                                   None], ids=["unknown", "raises", "absent"])
def test_liveness_that_cannot_be_told_is_not_dead(tmp_path, probe):
    a, b = _gate(pid=7), _gate(pid=8, alive=probe)
    a.check(tmp_path)
    assert not b.check(tmp_path).owned


@pytest.mark.parametrize("text", ["", "{", "[]", "null", '"x"', "\x00\x01", '{"token": 5}'],
                         ids=["empty", "torn", "list", "null", "string", "binary", "no-beat"])
def test_an_unreadable_or_headless_lock_is_claimed(tmp_path, text):
    _lock_file(tmp_path).write_text(text, encoding="utf-8")
    v = _gate().check(tmp_path)
    assert v.owned


def test_a_future_dated_heartbeat_does_not_pin_the_root(tmp_path):
    clk = Clock()
    a = _gate(clock=clk, pid=1)
    a.check(tmp_path)
    clk.t -= owner.TTL_CEIL_S + 60               # a clock that jumped back: the lock reads far-future
    assert _gate(clock=clk, pid=2).check(tmp_path).owned


def test_the_ttl_follows_the_owners_declared_interval():
    assert owner.ttl_for(120) == owner.TTL_FLOOR_S
    assert owner.ttl_for(86400) == owner.TTL_CEIL_S          # a parked daemon cannot pin a root for a day
    assert owner.ttl_for(200) == owner.TTL_INTERVALS * 200
    assert owner.ttl_for(None) == owner.ttl_for("x") == owner.ttl_for(float("nan")) == owner.TTL_FLOOR_S


def test_a_failing_claim_fails_open_and_says_so(tmp_path, monkeypatch):
    seen = []
    g = _gate(log=seen.append)
    monkeypatch.setattr(owner.os, "replace", lambda *a, **k: (_ for _ in ()).throw(PermissionError("ro")))
    assert g.allows(tmp_path, "world") is True
    assert seen and "error:PermissionError" in seen[0]
    assert not list(tmp_path.glob("*.tmp"))        # no half-written claim left behind


def test_a_disabled_gate_or_a_missing_root_never_touches_the_disk(tmp_path):
    assert _gate(on=False).check(tmp_path).reason == "disabled"
    assert _gate().check(tmp_path / "absent").reason == "no-root"
    assert list(tmp_path.iterdir()) == []


def test_release_removes_only_the_locks_this_gate_still_owns(tmp_path):
    clk = Clock()
    a, b = _gate(clock=clk, pid=1), _gate(clock=clk, pid=2)
    mine, theirs = tmp_path / "mine", tmp_path / "theirs"
    mine.mkdir(), theirs.mkdir()
    a.check(mine)
    a.check(theirs)
    clk.t += owner.ttl_for(120) + 1
    assert b.check(theirs).owned                   # b took theirs over
    a.release()
    assert not _lock_file(mine).exists()
    assert json.loads(_lock_file(theirs).read_text(encoding="utf-8"))["token"] == b.token


def test_ownership_is_logged_when_it_changes_not_every_tick(tmp_path):
    lines = []
    clk = Clock()
    a = _gate(clock=clk, pid=1, log=lines.append)
    b = _gate(clock=clk, pid=2, clone="pilot", log=lines.append)
    for _ in range(5):
        a.allows(tmp_path, "world")
        b.allows(tmp_path, "world")
        clk.t += 120
    assert len(lines) == 2                        # one per daemon, however many ticks
    assert "this daemon sweeps it (claimed)" in lines[0]
    assert "swept by another live daemon (pid 1, port 19007, clone primary" in lines[1]


def test_the_kill_switch_is_off_only_for_an_explicit_off():
    assert [owner.enabled(v) for v in (None, "", "1", "on", "true", "yes")] == [True] * 6
    assert [owner.enabled(v) for v in ("0", "off", "OFF", " false ", "no", "disabled")] == [False] * 6


def test_the_store_id_names_endpoint_bucket_and_environment():
    class Be:
        s3_endpoint_url, bucket, env_id = "http://s:9000", "b", "e"
    assert owner.store_id(Be()) == "http://s:9000|b|e"
    assert owner.store_id(object()) == "||"


# --- 2. the two-daemon sweep --------------------------------------------------------------------
class Daemon:
    """One daemon's private state: its own manifest dir, its own gate (or none), its own
    agents root, over a store and a world/meta tree shared with its neighbour."""

    def __init__(self, name, tmp_path, be, gate, agents_root):
        self.name, self.be, self.gate = name, be, gate
        self.rt = tmp_path / f"rt-{name}"
        self.agents = agents_root

    def tick(self, monkeypatch):
        monkeypatch.setenv("RUNTIME_DIR", str(self.rt))
        return _mod.sweep(self.be, only_root=None, dry_run=False, use_manifest=True, full=False,
                          root_gate=self.gate.allows if self.gate else None)


def _two_daemons(tmp_path, *, gated):
    world, meta = tmp_path / "world", tmp_path / "meta"
    agents_a, agents_b = tmp_path / "primary-agents", tmp_path / "pilot-agents"
    for d in (world, meta, agents_a / "alpha", agents_b / "alpha"):
        d.mkdir(parents=True)
    (world / "stable.md").write_bytes(b"settled")
    (agents_a / "alpha" / "self.md").write_bytes(b"primary identity")
    (agents_b / "alpha" / "self.md").write_bytes(b"pilot identity")
    be_a = MergeBackend([(world, "world"), (meta, "meta"), (agents_a, "agents")])
    be_b = MergeBackend([(world, "world"), (meta, "meta"), (agents_b, "agents")])
    be_b.s3, be_b.puts, be_b.merge_puts = be_a.s3, be_a.puts, be_a.merge_puts   # one shared store
    clk = Clock()
    ga = _gate(clock=clk, pid=os.getpid(), clone="primary") if gated else None
    gb = _gate(clock=clk, pid=os.getpid(), clone="pilot") if gated else None
    return (Daemon("primary", tmp_path, be_a, ga, agents_a),
            Daemon("pilot", tmp_path, be_b, gb, agents_b), meta / "evolution-log.jsonl", clk)


def _append(path, n):
    with open(path, "ab") as f:
        f.write(_jl({"date": "2026-11-11", "event": f"append-{n}", "details": "x"}))
    t = 1_700_000_000_000_000_000 + n * 1_000_000_000      # a strictly increasing mtime, whatever the clock
    os.utime(path, ns=(t, t))


def _pushes_of(daemons, hot):
    be = daemons[0].be
    return [p for p in be.puts + be.merge_puts if p == str(hot)]


ROUNDS = 6


def _run_rounds(daemons, hot, clk, monkeypatch):
    a, b = daemons
    last_b = None
    for n in range(ROUNDS):
        _append(hot, 2 * n)
        a.tick(monkeypatch)
        _append(hot, 2 * n + 1)
        last_b = b.tick(monkeypatch)
        clk.t += 120
    return last_b


def test_without_the_gate_two_daemons_push_the_hot_file_about_twice_per_round(tmp_path, monkeypatch):
    """The control: the doubling is real in this model, so the next test measures a cure."""
    a, b, hot, clk = _two_daemons(tmp_path, gated=False)
    _run_rounds((a, b), hot, clk, monkeypatch)
    assert len(_pushes_of((a, b), hot)) >= 2 * ROUNDS - 1


def test_with_the_gate_exactly_one_daemon_pushes_the_shared_roots(tmp_path, monkeypatch):
    a, b, hot, clk = _two_daemons(tmp_path, gated=True)
    last_b = _run_rounds((a, b), hot, clk, monkeypatch)
    assert len(_pushes_of((a, b), hot)) == ROUNDS                       # one per round, the owner's
    assert sorted(last_b["roots_pull_only"]) == ["meta", "world"]       # the pilot stood down on both
    assert last_b["scanned"] == 1                                       # ...and walked only its own agents/
    # the pilot pushed its OWN agents root, and the owner pushed its own
    assert str(b.agents / "alpha" / "self.md") in a.be.puts
    assert str(a.agents / "alpha" / "self.md") in a.be.puts


def test_a_stood_down_daemon_makes_no_store_call_on_the_roots_it_does_not_own(tmp_path, monkeypatch):
    a, b, hot, clk = _two_daemons(tmp_path, gated=True)
    a.tick(monkeypatch)
    stats_calls = []
    real_stat = b.be.stat
    b.be.stat = lambda p: stats_calls.append(str(p)) or real_stat(p)
    b.tick(monkeypatch)
    roots = (str(tmp_path / "world"), str(tmp_path / "meta"))
    assert stats_calls and not [p for p in stats_calls if p.startswith(roots)]


def test_a_stood_down_daemon_keeps_the_conflict_streaks_of_the_roots_it_skipped(tmp_path, monkeypatch):
    a, b, hot, clk = _two_daemons(tmp_path, gated=True)
    a.tick(monkeypatch)
    streaks = b.rt / "owncloud-conflict-streaks.json"
    b.rt.mkdir(parents=True, exist_ok=True)
    skipped_key = str(tmp_path / "world" / "wedged.md")
    streaks.write_text(json.dumps({skipped_key: 7}), encoding="utf-8")
    b.tick(monkeypatch)
    assert json.loads(streaks.read_text(encoding="utf-8")).get(skipped_key) == 7


def test_a_skipped_agents_root_gets_no_carrier_or_temp_move_pass(tmp_path, monkeypatch):
    """The two post-walk passes act on the agents root (the sid carrier push, the temp/ move
    propagation), so a daemon that stood down on that root runs neither. The control is the same
    sweep with the root allowed, where both run: without it a pass that never ran at all would
    read as a pass that was correctly skipped."""
    a, b, hot, clk = _two_daemons(tmp_path, gated=False)
    calls = []
    monkeypatch.setattr(_mod, "_owned_agents", lambda be=None: {"alpha"})
    monkeypatch.setattr(_mod, "_holder_since_map", lambda be=None: {})
    monkeypatch.setattr(_mod, "_own_sid_carrier_path", lambda be: calls.append("carrier"))
    monkeypatch.setattr(_mod, "propagate_temp_moves", lambda *a, **k: calls.append("temp-moves") or {})
    monkeypatch.setenv("RUNTIME_DIR", str(a.rt))

    def sweep(gate):
        calls.clear()
        return _mod.sweep(a.be, only_root=None, dry_run=False, use_manifest=True, full=False, root_gate=gate)

    stats = sweep(lambda root, prefix: True)
    assert stats["roots_pull_only"] == [] and calls == ["carrier", "temp-moves"]       # the control
    stats = sweep(lambda root, prefix: prefix != "agents")
    assert stats["roots_pull_only"] == ["agents"] and calls == []
    stats = sweep(lambda root, prefix: prefix == "agents")                              # world/meta stood down
    assert sorted(stats["roots_pull_only"]) == ["meta", "world"] and calls == ["carrier", "temp-moves"]


def test_sweep_without_a_gate_is_unchanged(tmp_path, monkeypatch):
    a, b, hot, clk = _two_daemons(tmp_path, gated=False)
    stats = a.tick(monkeypatch)
    # two files exist before the first append: world/stable.md and agents/alpha/self.md
    assert stats["roots_pull_only"] == [] and stats["scanned"] == 2
    assert {str(tmp_path / "world" / "stable.md"), str(a.agents / "alpha" / "self.md")} <= set(a.be.puts)


def test_a_gate_that_raises_means_sweep(tmp_path, monkeypatch):
    a, b, hot, clk = _two_daemons(tmp_path, gated=False)
    monkeypatch.setenv("RUNTIME_DIR", str(a.rt))
    stats = _mod.sweep(a.be, only_root=None, dry_run=False, use_manifest=True, full=False,
                       root_gate=lambda root, prefix: (_ for _ in ()).throw(RuntimeError("boom")))
    assert stats["roots_pull_only"] == [] and stats["scanned"] == 2
    assert str(tmp_path / "world" / "stable.md") in a.be.puts          # the gated root was swept anyway


def test_a_pull_only_root_is_not_an_interesting_sweep_row():
    assert "roots_pull_only" in _mod._BORING_STATS


# --- 3. a hard-killed owner ---------------------------------------------------------------------
@pytest.mark.skipif(os.name == "nt", reason="the pid probe is injected; this test uses POSIX kill(0)")
def test_a_sigkilled_owner_frees_the_root_on_the_next_tick(tmp_path):
    child_src = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(SCRIPT_DIR.parent)!r})
        import owncloud_sweep_owner as o
        g = o.SweepOwnerGate(store={STORE!r}, interval_s=120, clone="primary", machine="m-1")
        print("owned" if g.allows({str(tmp_path)!r}, "world") else "not-owned", flush=True)
        time.sleep(600)
    """)
    child = subprocess.Popen([sys.executable, "-I", "-c", child_src], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "owned"

        def alive(pid):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
            return True

        survivor = owner.SweepOwnerGate(store=STORE, interval_s=120, clone="pilot", machine="m-1",
                                        pid_alive=alive)
        assert not survivor.check(tmp_path).owned            # the child is alive: it owns the root
        child.kill()
        child.wait(timeout=30)
        v = survivor.check(tmp_path)                         # seconds later, far inside the TTL
        assert v.owned and v.reason == "took-over:owner-pid-dead"
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=30)
        child.stdout.close()


def test_two_real_processes_settle_on_exactly_one_owner(tmp_path):
    """Two OS processes claim one root at the same moment (the documented one-tick race on a
    simultaneous first claim). Whatever the interleaving, their SECOND ask, made while both are
    still alive, has exactly one owner: the lock holds one token, a live holder renews it and a
    live non-holder yields. This is the multi-process leg of "two daemons on one root, exactly
    one pusher"; the per-round push counts are measured on the real sweep() above."""
    child_src = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(SCRIPT_DIR.parent)!r})
        import owncloud_sweep_owner as o
        g = o.SweepOwnerGate(store={STORE!r}, interval_s=120, clone=sys.argv[1], machine="m-1")
        for _ in range(2):
            print("owned" if g.allows({str(tmp_path)!r}, "world") else "yielded", flush=True)
            time.sleep(0.25)
        time.sleep(600)
    """)
    kids = [subprocess.Popen([sys.executable, "-I", "-c", child_src, clone], stdout=subprocess.PIPE, text=True)
            for clone in ("primary", "pilot")]
    try:
        asks = [[k.stdout.readline().strip(), k.stdout.readline().strip()] for k in kids]
        assert all(a[0] in ("owned", "yielded") and a[1] in ("owned", "yielded") for a in asks), asks
        assert [a[1] for a in asks].count("owned") == 1, asks
        holder = json.loads(owner.lock_path(tmp_path, STORE).read_text(encoding="utf-8"))
        assert holder["clone"] == ("primary", "pilot")[[a[1] for a in asks].index("owned")]
    finally:
        for k in kids:
            if k.poll() is None:
                k.kill()
            k.wait(timeout=30)
            k.stdout.close()


# --- 4. the lock file stays out of the sync and out of git ----------------------------------------
def test_the_lock_and_its_temp_are_machine_local_to_the_sync(tmp_path):
    lock = _lock_file(tmp_path)
    tmp = lock.with_name(lock.name + ".123.abcd1234.tmp")
    for prefix in ("world", "meta", "agents"):
        assert _mod._is_machine_local(lock.name, prefix)
        assert _mod._is_machine_local(tmp.name, prefix)


def test_a_claimed_root_is_still_swept_without_pushing_its_own_lock(tmp_path, monkeypatch):
    a, b, hot, clk = _two_daemons(tmp_path, gated=True)
    a.tick(monkeypatch)
    assert any(owner.LOCK_PREFIX in p for p in map(str, tmp_path.rglob("*")))     # the locks exist
    assert not [p for p in a.be.puts + a.be.merge_puts if owner.LOCK_PREFIX in p]


@pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")
def test_the_lock_is_ignored_by_git():
    name = owner.lock_path(Path("agents"), STORE).as_posix()
    r = subprocess.run(["git", "-C", str(PROJECT_ROOT), "check-ignore", "-q", name])
    assert r.returncode == 0, f"{name} is not git-ignored; the agents root is a tracked tree"


# --- 5. the writer stamp --------------------------------------------------------------------------
from test_owncloud_composite_read_g358202 import (  # noqa: E402,F401  (the S3 doubles are shared)
    BUCKET, ENV_ID, _backend, _isolate, _legacy, _mutated, _records, _setup, s3,
)

STAMP_KEYS = {"writer-machine", "writer-clone", "writer-pid"}


def test_a_fresh_put_carries_the_writer_stamp(s3, tmp_path):
    be = _backend(tmp_path, s3)
    p = tmp_path / "world" / "reasoning-bank.jsonl"
    key = be._s3_key(p)
    be.write_bytes(p, b'{"id": "rb-1"}\n')
    meta = s3.head_object(Bucket=BUCKET, Key=key)["Metadata"]
    assert set(meta) == STAMP_KEYS
    assert meta["writer-machine"] == "m1"
    assert meta["writer-clone"] == PROJECT_ROOT.name                 # the clone's basename, never its path
    assert meta["writer-pid"] == str(os.getpid())


def test_the_stamp_rides_beside_the_codec_keys_and_never_displaces_them(s3, tmp_path, monkeypatch):
    monkeypatch.setenv("OWNCLOUD_GZIP_STORES", ENV_ID)
    be = _backend(tmp_path, s3)
    p = tmp_path / "meta" / "gate-firings.jsonl"                      # an allowlisted gzip store
    key = be._s3_key(p)
    be.write_bytes(p, b'{"gate": 1}\n' * 20)
    h = s3.head_object(Bucket=BUCKET, Key=key)
    assert h["ContentEncoding"] == "gzip"
    assert {"plain-md5", "codec"} <= set(h["Metadata"]) and STAMP_KEYS <= set(h["Metadata"])
    # a key the caller sets wins over the stamp
    assert be._stamped({"Body": b"x", "Metadata": {"writer-pid": "kept"}})["Metadata"]["writer-pid"] == "kept"


def test_a_composite_head_carries_the_stamp_beside_its_plain_md5(s3, tmp_path, monkeypatch):
    """The head is the one object a composite store re-PUTs on every write, so it is the key whose
    versions the churn alarm lists: it carries the stamp too, beside the md5 of the JOINED bytes."""
    import _owncloud_composite as comp  # noqa: PLC0415
    monkeypatch.setenv("OWNCLOUD_COMPOSITE_STORES", ENV_ID)
    monkeypatch.setattr(comp, "MIN_RAW_BYTES", 1)
    be, p, key = _setup(tmp_path, s3)
    old = _legacy(_records())
    s3.put_object(Bucket=BUCKET, Key=key, Body=old)
    assert be.read_bytes(p, force_fresh=True) == old                   # the fence a flagged write finds
    new = _legacy(_mutated())
    be.write_bytes(p, new)
    stored = s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()
    assert comp.is_head(stored), "the write did not take the composite path: this test would prove nothing"
    meta = s3.head_object(Bucket=BUCKET, Key=key)["Metadata"]
    assert STAMP_KEYS <= set(meta) and meta["plain-md5"] == hashlib.md5(new).hexdigest()
    assert meta["writer-clone"] == PROJECT_ROOT.name and meta["writer-pid"] == str(os.getpid())


def test_a_partial_backend_or_an_empty_stamp_changes_nothing():
    kw = {"Body": b"x", "Metadata": {"plain-md5": "a"}}
    from owncloud_backend import OwnCloudBackend  # noqa: PLC0415
    bare = OwnCloudBackend.__new__(OwnCloudBackend)                    # no __init__, no stamp
    assert bare._stamped(kw) is kw
    bare._writer_stamp = {}                                            # an empty stamp stamps nothing either
    assert bare._stamped(kw) is kw


def test_the_stamp_is_ascii_and_bounded():
    import owncloud_backend as be  # noqa: PLC0415
    s = be._make_writer_stamp("café-" + "x" * 200)
    assert s["writer-machine"].isascii() and len(s["writer-machine"]) == 64
    assert be._make_writer_stamp("")["writer-clone"] == PROJECT_ROOT.name
    assert "writer-machine" not in be._make_writer_stamp("")


# --- 6. the start-time refusal () -------------------------------------------------
def _refusal(roots, *, clock=None, alive=lambda pid: True, host="box-1", pid=2002, store=STORE):
    return owner.start_refusal(roots, store, pid_alive=alive, host=host, pid=pid,
                               clock=clock or Clock())


def test_a_live_owner_on_this_host_refuses_the_start_and_names_itself(tmp_path):
    _gate(pid=7, host="box-1").check(tmp_path)
    got = _refusal([tmp_path])
    assert got and got["root"] == str(tmp_path) and got["owner"]["pid"] == 7


def test_the_refusal_covers_the_second_root_when_only_it_is_owned(tmp_path):
    world, meta = tmp_path / "w", tmp_path / "m"
    world.mkdir(), meta.mkdir()
    _gate(pid=7, host="box-1").check(meta)
    got = _refusal([world, meta])
    assert got and got["root"] == str(meta)


def test_no_lock_means_start(tmp_path):
    assert _refusal([tmp_path, None, tmp_path / "absent"]) is None


@pytest.mark.parametrize("case", ["own-pid", "dead-pid", "other-host", "expired", "other-store",
                                  "unknown-probe", "raising-probe"])
def test_every_doubt_resolves_to_start(tmp_path, case):
    clk = Clock()
    _gate(pid=7, host="box-1", clock=clk).check(tmp_path)
    kw = {"clock": clk}
    if case == "own-pid":
        kw["pid"] = 7
    elif case == "dead-pid":
        kw["alive"] = lambda pid: False
    elif case == "other-host":
        kw["host"] = "box-2"
    elif case == "expired":
        clk.t += 10_000
    elif case == "other-store":
        kw["store"] = OTHER_STORE
    elif case == "unknown-probe":
        kw["alive"] = lambda pid: None
    else:
        kw["alive"] = lambda pid: (_ for _ in ()).throw(OSError("no"))
    assert _refusal([tmp_path], **kw) is None


@pytest.mark.parametrize("text", ["", "{", "[]", '{"pid": 7}', '{"pid": true, "host": "box-1", "beat": 1}'])
def test_an_unreadable_or_headless_lock_never_refuses(tmp_path, text):
    _lock_file(tmp_path).write_text(text, encoding="utf-8")
    assert _refusal([tmp_path]) is None


def test_a_restart_after_the_previous_owner_died_starts(tmp_path):
    clk = Clock()
    _gate(pid=7, host="box-1", clock=clk).check(tmp_path)    # the previous daemon's lock stays on disk
    assert _refusal([tmp_path], clock=clk, alive=lambda pid: pid != 7) is None


def test_with_no_store_named_a_live_owner_of_any_store_refuses(tmp_path):
    # store=None is a daemon that syncs no store (any backend but own-cloud). It still writes
    # the shared mirror, so a live owner of ANY store refuses it (guard-7940, rb-102369).
    _gate(store=OTHER_STORE, pid=7, host="box-1").check(tmp_path)
    got = _refusal([tmp_path], store=None)
    assert got and got["owner"]["pid"] == 7
    assert got["lock"] == str(_lock_file(tmp_path, OTHER_STORE))


@pytest.mark.parametrize("case", ["own-pid", "dead-pid", "other-host", "expired", "no-lock"])
def test_with_no_store_named_every_doubt_still_resolves_to_start(tmp_path, case):
    clk = Clock()
    if case != "no-lock":
        _gate(store=OTHER_STORE, pid=7, host="box-1", clock=clk).check(tmp_path)
    kw = {"clock": clk, "store": None}
    if case == "own-pid":
        kw["pid"] = 7
    elif case == "dead-pid":
        kw["alive"] = lambda pid: False
    elif case == "other-host":
        kw["host"] = "box-2"
    elif case == "expired":
        clk.t += 10_000
    assert _refusal([tmp_path], **kw) is None


def test_off_own_cloud_the_daemon_start_check_refuses_on_an_owner_of_any_store(tmp_path, monkeypatch):
    # A local-backend daemon syncs no store but writes the shared mirror (rb-102369): a live
    # owner of any store refuses its start; with no owner, or with the switch off, it starts.
    # The project root is an empty tmp dir, so only the env names roots here.
    sys.path.insert(0, str(PROJECT_ROOT))
    from mind_api.src import __main__ as dmain  # noqa: PLC0415
    world = tmp_path / "w"
    world.mkdir()
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.setenv("MIND_META", str(tmp_path / "m-absent"))
    monkeypatch.setattr(dmain.lifecycle, "is_pid_alive", lambda pid: True)
    assert dmain._live_sweep_owner_refusal(tmp_path) is None
    owner_pid = os.getpid() + 1
    _gate(store=OTHER_STORE, pid=owner_pid, host=__import__("socket").gethostname()).check(world)
    got = dmain._live_sweep_owner_refusal(tmp_path)
    assert got and got["root"] == str(world) and got["owner"]["pid"] == owner_pid
    monkeypatch.setenv("OWNCLOUD_SWEEP_OWNER", "off")
    assert dmain._live_sweep_owner_refusal(tmp_path) is None
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    assert dmain._live_sweep_owner_refusal(tmp_path) is None


def test_the_daemon_check_reads_the_roots_its_resolver_serves_when_the_env_names_none(tmp_path, monkeypatch):
    # A spawning shell that exported no roots must not blind the check (rb-12123): the daemon
    # serves what its resolver reads from an agent's local-paths.conf, so the check reads it too.
    sys.path.insert(0, str(PROJECT_ROOT))
    from mind_api.src import __main__ as dmain  # noqa: PLC0415
    repo, world, meta = tmp_path / "repo", tmp_path / "w", tmp_path / "m"
    world.mkdir()
    meta.mkdir()
    conf = repo / "agents" / "agent-x" / "local-paths.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text(f"WORLD_PATH={world.as_posix()}\nMETA_PATH={meta.as_posix()}\n", encoding="utf-8")
    for name in ("MIND_WORLD", "WORLD_PATH", "MIND_META", "META_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setattr(dmain.lifecycle, "is_pid_alive", lambda pid: True)
    assert dmain._live_sweep_owner_refusal(repo) is None
    _gate(store=OTHER_STORE, pid=os.getpid() + 1, host=__import__("socket").gethostname()).check(meta)
    got = dmain._live_sweep_owner_refusal(repo)
    assert got and os.path.samefile(got["root"], meta)


def test_the_daemon_start_check_refuses_on_a_live_lock_and_starts_when_it_cannot_decide(tmp_path, monkeypatch):
    sys.path.insert(0, str(PROJECT_ROOT))
    from mind_api.src import __main__ as dmain  # noqa: PLC0415
    import storage_backend  # noqa: PLC0415
    world = tmp_path / "w"
    world.mkdir()
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setenv("MIND_WORLD", str(world))
    monkeypatch.setenv("MIND_META", str(tmp_path / "m-absent"))
    _gate(pid=os.getpid() + 1, host=__import__("socket").gethostname()).check(world)
    monkeypatch.setattr(storage_backend, "get_backend", lambda: type("B", (), {
        "s3_endpoint_url": "http://store.invalid:9000", "bucket": "test-bucket", "env_id": "test-env"})())
    monkeypatch.setattr(dmain.lifecycle, "is_pid_alive", lambda pid: True)
    got = dmain._live_sweep_owner_refusal(PROJECT_ROOT)
    assert got and got["root"] == str(world)
    monkeypatch.setattr(storage_backend, "get_backend", lambda: (_ for _ in ()).throw(RuntimeError("no creds")))
    assert dmain._live_sweep_owner_refusal(PROJECT_ROOT) is None
