"""History vacuum: budget, bucket resolution and loud failure ().

- The graveyard bucket resolves the way the storage backend resolves it (launch env,
  then .env.local, then the environment registry), and nothing from that resolution
  stays in the process env. An unresolvable bucket is a loud failure, never a skip.
- A failed vacuum does NOT advance the tick's stamp. It exits 1 in SYNC mode and writes
  .history/.vacuum-last-failure, a dated failed line in the log and a `!!` stderr line.
  It is not retried until failure_retry_hours have passed, and a later success clears
  the marker.
- The per-run budget (objects / bytes) archives and deletes a prefix of the payloads in
  graveyard-key order, leaves the rest untouched, resumes on the next run, always takes
  the first payload, and archives before anything is removed.
- Retention drop-manifests are rewritten by the run that finds them, while their
  deferred payloads stay on disk until a later run archives them.
- The S3 archiver asks for a SHA-256 on every PUT, verifies size AND checksum at the
  destination, and stops at the first failed PUT.
- main() exits 1 on an aborted run and dates its verdict line.
"""

import base64
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import _history_store as hs  # noqa: E402
import history_vacuum_archive as hva  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare 'bash' on win32)

TICK = str(SCRIPT_DIR / "history-vacuum-tick.sh")
ENTRY = str(SCRIPT_DIR / "history_vacuum_archive.py")
PREFIX = "p/graveyard/history"


def _ctx(run_id):
    return {"box_id": "testbox", "run_id": run_id, "created_at": "2026-11-23T00:00:00"}


def _world(tmp_path):
    base = tmp_path / "world"
    base.mkdir()
    return base


def _orphans(base, n, size=2048):
    """n orphan blobs of incompressible content, as archive items sorted by gkey."""
    for i in range(n):
        manifest = hs.save(base / f"f{i}.bin", os.urandom(size), base, agent="alpha")
        Path(manifest).unlink()  # manifest gone -> its blob is unreachable
    items = hva.normalize_items(hva.enumerate_vacuum_targets(base))
    assert len(items) == n
    return sorted(items, key=lambda it: it["gkey"])


def _archived_gkeys(grave):
    # grave/<box>/<run>/<gkey>
    return sorted(p.relative_to(grave).as_posix().split("/", 2)[2]
                  for p in grave.rglob("*.gz"))


# --------------------------------------------------------------------------- #
# Budget
# --------------------------------------------------------------------------- #

def test_budget_by_objects_takes_a_prefix_and_the_next_run_resumes(tmp_path):
    base = _world(tmp_path)
    items = _orphans(base, 5)
    grave = tmp_path / "grave"
    arch = hva.LocalDirArchiver(grave)

    r1 = hva.run(base, archiver=arch, apply=True, run_ctx=_ctx("r1"), max_objects=2)
    assert r1["status"] == "deleted"
    assert (r1["selected_objects"], r1["deferred_objects"]) == (2, 3)
    for it in items[:2]:
        assert not Path(it["path"]).exists()
        assert (grave / "testbox" / "r1" / it["gkey"]).exists()
    for it in items[2:]:
        assert Path(it["path"]).exists()  # deferred: untouched
    receipt = json.loads((grave / "testbox" / "r1" / "receipt.json").read_text())
    assert receipt["budget"]["deferred_objects"] == 3
    assert receipt["enumeration"]["total_objects"] == 2

    r2 = hva.run(base, archiver=arch, apply=True, run_ctx=_ctx("r2"), max_objects=2)
    assert (r2["selected_objects"], r2["deferred_objects"]) == (2, 1)
    r3 = hva.run(base, archiver=arch, apply=True, run_ctx=_ctx("r3"), max_objects=2)
    assert (r3["selected_objects"], r3["deferred_objects"]) == (1, 0)
    assert not any(Path(it["path"]).exists() for it in items)
    # every payload archived exactly once across the three runs
    assert _archived_gkeys(grave) == sorted(it["gkey"] for it in items)
    receipt3 = json.loads((grave / "testbox" / "r3" / "receipt.json").read_text())
    assert receipt3["budget"] is None


def test_budget_by_bytes_and_the_first_payload_is_always_taken(tmp_path):
    base = _world(tmp_path)
    items = _orphans(base, 4, size=4096)
    sizes = [it["size_bytes"] for it in items]
    grave = tmp_path / "grave"

    cap = sizes[0] + sizes[1]  # admits exactly the first two payloads
    r1 = hva.run(base, archiver=hva.LocalDirArchiver(grave), apply=True,
                 run_ctx=_ctx("r1"), max_bytes=cap)
    assert (r1["selected_objects"], r1["selected_bytes"]) == (2, cap)
    assert r1["deferred_bytes"] == sum(sizes[2:])

    # a cap below any single payload still takes one, so the drain cannot stall
    r2 = hva.run(base, archiver=hva.LocalDirArchiver(grave), apply=True,
                 run_ctx=_ctx("r2"), max_bytes=1)
    assert (r2["selected_objects"], r2["deferred_objects"]) == (1, 1)


def test_no_cap_takes_everything(tmp_path):
    base = _world(tmp_path)
    _orphans(base, 3)
    r = hva.run(base, archiver=hva.LocalDirArchiver(tmp_path / "grave"), apply=True,
                run_ctx=_ctx("r1"), max_bytes=0, max_objects=0)
    assert (r["selected_objects"], r["deferred_objects"]) == (3, 0)


class _RecordingVerifyFail(hva.LocalDirArchiver):
    def __init__(self, root):
        super().__init__(root)
        self.archived_sets, self.verified_sets = [], []

    def archive(self, items, run_ctx):
        self.archived_sets.append([it["hash_id"] for it in items])
        return super().archive(items, run_ctx)

    def verify(self, items, run_ctx):
        self.verified_sets.append([it["hash_id"] for it in items])
        return {"verified": [], "missing": [(items[0]["hash_id"], "gone")]}


def test_budget_archives_only_the_selection_and_a_failed_verify_removes_nothing(tmp_path):
    base = _world(tmp_path)
    items = _orphans(base, 3)
    arch = _RecordingVerifyFail(tmp_path / "grave")
    r = hva.run(base, archiver=arch, apply=True, run_ctx=_ctx("r1"), max_objects=2)
    assert (r["status"], r["reason"]) == ("aborted", "verify_failed")
    assert arch.archived_sets == [[it["hash_id"] for it in items[:2]]]
    assert arch.verified_sets == arch.archived_sets
    assert all(Path(it["path"]).exists() for it in items)  # nothing removed


def test_retention_drops_are_rewritten_at_once_and_deferred_payloads_stay_on_disk(tmp_path):
    base = _world(tmp_path)
    manifests = [Path(hs.save(base / f"old{i}.bin", os.urandom(2048), base, agent="alpha"))
                 for i in range(3)]
    stale = time.time() - 10 * 86400
    for m in manifests:
        os.utime(m, (stale, stale))
    grave = tmp_path / "grave"

    r1 = hva.run(base, archiver=hva.LocalDirArchiver(grave), apply=True,
                 run_ctx=_ctx("r1"), metadata_only_after_days=7, max_objects=1)
    assert r1["status"] == "deleted"
    assert r1["drop_manifests"] == 3
    assert (r1["selected_objects"], r1["deferred_objects"]) == (1, 2)
    assert all(hs._read_manifest(m)["encoding"] == "dropped" for m in manifests)
    left = hva.normalize_items(hva.enumerate_vacuum_targets(base, 7))
    assert len(left) == 2 and all(Path(it["path"]).exists() for it in left)

    r2 = hva.run(base, archiver=hva.LocalDirArchiver(grave), apply=True,
                 run_ctx=_ctx("r2"), metadata_only_after_days=7, max_objects=5)
    assert (r2["selected_objects"], r2["deferred_objects"]) == (2, 0)
    assert hva.normalize_items(hva.enumerate_vacuum_targets(base, 7)) == []
    assert len(_archived_gkeys(grave)) == 3


# --------------------------------------------------------------------------- #
# Bucket resolution: the storage backend's single source
# --------------------------------------------------------------------------- #

class _Args:
    archiver = "s3"
    graveyard_bucket = ""
    graveyard_prefix = ""
    local_graveyard_dir = None


def _cfg():
    return {"archiver": "s3", "graveyard_bucket": "", "graveyard_prefix": PREFIX}


def _env_root(tmp_path, env_local_lines, registry=None):
    root = tmp_path / "root"
    envs = root / "core" / "config" / "environments"
    envs.mkdir(parents=True)
    (root / ".env.local").write_text("\n".join(env_local_lines) + "\n", encoding="utf-8")
    if registry is not None:
        env_id, text = registry
        (envs / f"{env_id}.yaml").write_text(text, encoding="utf-8")
    return root


@pytest.fixture
def built(monkeypatch):
    """Let the backend's env bootstrap run under pytest, against a tmp root only."""
    monkeypatch.setenv("ENV_BOOTSTRAP_ALLOW_PYTEST", "1")
    for key in ("STORAGE_S3_BUCKET", "ENVIRONMENT_ID", "SECRET_FROM_ENV_LOCAL"):
        monkeypatch.delenv(key, raising=False)
    made = []

    class _Recorder:
        def __init__(self, bucket, prefix, **kw):
            self.bucket, self.prefix = bucket, prefix
            made.append(self)

    monkeypatch.setattr(hva, "S3Archiver", _Recorder)
    return made


def test_bucket_resolves_from_the_environment_registry_and_the_env_is_restored(tmp_path, built):
    root = _env_root(tmp_path, ["ENVIRONMENT_ID=test-env", "SECRET_FROM_ENV_LOCAL=do-not-leak"],
                     ("test-env", "backend: own-cloud\nbucket: registry-bucket\n"))
    before = dict(os.environ)
    arch = hva._make_archiver(_cfg(), _Args(), env_root=root)
    assert (arch.bucket, arch.prefix) == ("registry-bucket", PREFIX)
    assert dict(os.environ) == before  # nothing from .env.local or the registry stays


def test_bucket_resolves_from_env_local_and_the_launch_env_wins(tmp_path, built, monkeypatch):
    root = _env_root(tmp_path, ["STORAGE_S3_BUCKET=envlocal-bucket"])
    assert hva._make_archiver(_cfg(), _Args(), env_root=root).bucket == "envlocal-bucket"
    monkeypatch.setenv("STORAGE_S3_BUCKET", "launch-bucket")
    assert hva._make_archiver(_cfg(), _Args(), env_root=root).bucket == "launch-bucket"


def test_an_unresolvable_bucket_is_a_loud_failure(tmp_path, built):
    root = _env_root(tmp_path, ["ENVIRONMENT_ID=test-env"], ("test-env", "backend: own-cloud\n"))
    with pytest.raises(SystemExit) as exc:
        hva._make_archiver(_cfg(), _Args(), env_root=root)
    assert "STORAGE_S3_BUCKET" in str(exc.value)
    assert built == []


# --------------------------------------------------------------------------- #
# Loud failure through the tick (SYNC mode, tmp base, tmp log)
# --------------------------------------------------------------------------- #

def _tick_env(tmp_path, **extra):
    env = dict(os.environ)
    env["STORAGE_BACKEND"] = "local"
    env["HISTORY_VACUUM_TICK_SYNC"] = "1"
    env["HISTORY_VACUUM_TICK_LOG"] = str(tmp_path / "tick.log")
    env["HISTORY_VACUUM_RECEIPT_DIR"] = str(tmp_path / "receipts")  # archiver none writes here
    env.pop("STORAGE_S3_BUCKET", None)
    # The backend's .env.local bootstrap skips itself under pytest, and the entry
    # inherits that signal, so no real deployment config reaches these runs.
    assert env.get("PYTEST_CURRENT_TEST")
    env.update(extra)
    return env


def _hist(tmp_path):
    base = tmp_path / "world"
    for d in ("snapshots", "blobs", "patches"):
        (base / ".history" / d).mkdir(parents=True)
    return base, base / ".history"


def _tick(base, env):
    return subprocess.run([BASH, TICK, str(base)], env=env, capture_output=True,
                          text=True, timeout=180)


def _unreadable_manifest(base):
    """A manifest the vacuum cannot parse, and no blob. The run aborts whatever archiver
    the config names: since 2026-12-12 production names none (g-353-13713), so a missing
    bucket no longer fails it. Returns the manifest; removing it leaves an empty store."""
    manifest = Path(hs.save(base / "a.txt", b"aaa-content\n", base, agent="alpha"))
    manifest.write_text("encoding: bogus\nhash: deadbeef\n")
    for blob in (base / ".history" / "blobs").rglob("*"):
        if blob.is_file():
            blob.unlink()
    return manifest


def test_a_failed_vacuum_keeps_the_stamp_and_says_so_three_ways(tmp_path):
    base, hist = _hist(tmp_path)
    _unreadable_manifest(base)
    r = _tick(base, _tick_env(tmp_path))
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert not (hist / ".vacuum-last-run").exists()  # stamp NOT advanced
    assert not (hist / ".vacuum.lock.d").exists()  # lock released
    mark = json.loads((hist / ".vacuum-last-failure").read_text())
    assert (mark["status"], mark["rc"]) == ("failed", 1)
    log = (tmp_path / "tick.log").read_text()
    assert '"status": "aborted"' in log  # the entry's own verdict, kept
    failed = [json.loads(line) for line in log.splitlines() if '"status": "failed"' in line]
    assert failed and failed[-1]["stamp_advanced"] is False and failed[-1]["ts"]
    assert "!! history-vacuum FAILED rc=1" in r.stderr


def test_a_failed_base_waits_out_the_backoff_then_a_success_clears_the_marker(tmp_path):
    base, hist = _hist(tmp_path)
    manifest = _unreadable_manifest(base)
    assert _tick(base, _tick_env(tmp_path)).returncode == 1
    mark = hist / ".vacuum-last-failure"
    first = mark.stat().st_mtime
    log = tmp_path / "tick.log"
    lines = log.read_text().count("\n")

    r = _tick(base, _tick_env(tmp_path))  # inside the back-off: no run at all
    assert r.returncode == 0, r.stderr
    assert mark.stat().st_mtime == first
    assert log.read_text().count("\n") == lines

    old = time.time() - 7 * 3600  # past failure_retry_hours
    os.utime(mark, (old, old))
    manifest.unlink()  # the cause removed
    r = _tick(base, _tick_env(tmp_path))
    assert r.returncode == 0, r.stderr  # empty store: a clean run, no remote call
    assert (hist / ".vacuum-last-run").exists()
    assert not mark.exists()


def test_main_exits_nonzero_on_an_aborted_run_and_dates_its_verdict(tmp_path):
    base = _world(tmp_path)
    manifest = Path(hs.save(base / "a.txt", b"aaa-content\n", base, agent="alpha"))
    manifest.write_text("encoding: bogus\nhash: deadbeef\n")
    env = dict(os.environ, STORAGE_BACKEND="local")
    cmd = [sys.executable, ENTRY, "--base-dir", str(base), "--archiver", "local",
           "--local-graveyard-dir", str(tmp_path / "grave"), "--apply"]
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 1, r.stderr
    verdict = json.loads(r.stdout.strip().splitlines()[0])
    assert verdict["status"] == "aborted" and verdict["ts"]

    manifest.unlink()  # the corrupt manifest gone: the run succeeds and exits 0
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr


def test_the_config_ships_the_budget_and_the_probe_prints_the_backoff():
    cfg = hva.load_config()
    for key in ("max_archive_bytes_per_run", "max_archive_objects_per_run",
                "failure_retry_hours"):
        assert isinstance(cfg[key], int), key
    r = subprocess.run([sys.executable, ENTRY, "--config-probe"], capture_output=True,
                       text=True, timeout=60, env=dict(os.environ, STORAGE_BACKEND="local"))
    fields = r.stdout.split()
    assert len(fields) == 4 and fields[0] in ("true", "false"), r.stdout
    assert all(f.isdigit() for f in fields[1:]), r.stdout


# --------------------------------------------------------------------------- #
# S3 archiver, through a stubbed client (no network)
# --------------------------------------------------------------------------- #

def _stubbed():
    boto3 = pytest.importorskip("boto3")
    from botocore.stub import Stubber
    client = boto3.client("s3", region_name="us-east-1", aws_access_key_id="x",
                          aws_secret_access_key="y")
    return client, Stubber(client)


def test_s3_archiver_asks_for_sha256_and_stops_at_the_first_failed_put(tmp_path):
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    from botocore.stub import ANY
    client, stub = _stubbed()
    items = _orphans(_world(tmp_path), 3)
    arch = hva.S3Archiver("example-bucket", PREFIX, s3_client=client)
    ctx = _ctx("r1")
    stub.add_response("put_object", {}, {"Bucket": "example-bucket",
                                         "Key": arch._key(items[0], ctx), "Body": ANY,
                                         "ChecksumAlgorithm": "SHA256"})
    stub.add_client_error("put_object", service_error_code="SlowDown",
                          http_status_code=503)
    with stub:
        out = arch.archive(items, ctx)
    assert out["archived"] == [items[0]["hash_id"]]
    assert [h for h, _ in out["failed"]] == [items[1]["hash_id"]]
    stub.assert_no_pending_responses()  # the third PUT was never attempted


def test_s3_archiver_verifies_size_and_sha256_at_the_destination(tmp_path):
    client, stub = _stubbed()
    items = _orphans(_world(tmp_path), 3)
    arch = hva.S3Archiver("example-bucket", PREFIX, s3_client=client)
    ctx = _ctx("r1")

    def sha(it):
        return base64.b64encode(hashlib.sha256(Path(it["path"]).read_bytes()).digest()).decode()

    good, wrong_sum, wrong_size = items
    for it, length, digest in ((good, good["size_bytes"], sha(good)),
                               (wrong_sum, wrong_sum["size_bytes"], sha(good)),
                               (wrong_size, wrong_size["size_bytes"] + 1, sha(wrong_size))):
        stub.add_response("head_object", {"ContentLength": length, "ChecksumSHA256": digest},
                          {"Bucket": "example-bucket", "Key": arch._key(it, ctx),
                           "ChecksumMode": "ENABLED"})
    with stub:
        out = arch.verify(items, ctx)
    assert out["verified"] == [good["hash_id"]]
    assert [h for h, _ in out["missing"]] == [wrong_sum["hash_id"], wrong_size["hash_id"]]
