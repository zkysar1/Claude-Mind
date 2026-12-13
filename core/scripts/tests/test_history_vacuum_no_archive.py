"""archiver=none: old file versions past the retention window are deleted with no remote
copy (owner rule 2026-12-12, g-353-13713); the receipt is written box-local."""
import json
import sys
import types
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import _history_store as hs  # noqa: E402
import history_vacuum_archive as hva  # noqa: E402


def _ctx(run_id="run1"):
    return {"box_id": "testbox", "run_id": run_id, "created_at": "2026-12-12T00:00:00"}


def _with_orphan(tmp_path):
    base = tmp_path / "world"
    base.mkdir()
    hs.save(base / "keep.txt", b"KEEP-reachable\n", base, agent="alpha")
    m2 = hs.save(base / "gone.txt", b"ORPHAN-unique\n", base, agent="alpha")
    Path(m2).unlink()
    t = hva.enumerate_vacuum_targets(base)
    return base, Path(t["orphan_blobs"][0]["path"])


def test_none_archiver_deletes_the_orphan_and_writes_a_local_receipt(tmp_path):
    base, orphan = _with_orphan(tmp_path)
    receipts = tmp_path / "receipts"
    res = hva.run(base, archiver=hva.NoArchiver(receipts), apply=True, run_ctx=_ctx())
    assert res["status"] == "deleted"
    assert not orphan.exists()
    # the reachable blob survives (positive control)
    assert len(list((base / ".history" / "blobs").rglob("*.gz"))) == 1
    rec_path = Path(res["receipt"])
    assert rec_path.parent == receipts
    rec = json.loads(rec_path.read_text(encoding="utf-8"))
    assert rec["archive"].startswith("none")
    assert rec["enumeration"]["total_objects"] == 1
    assert "no copy" in rec["restore_instructions"]


def test_none_archiver_dry_run_deletes_nothing(tmp_path):
    base, orphan = _with_orphan(tmp_path)
    res = hva.run(base, archiver=hva.NoArchiver(tmp_path / "r"), apply=False, run_ctx=_ctx())
    assert res["status"] == "dry_run" and orphan.exists()
    assert not (tmp_path / "r").exists()


def test_make_archiver_builds_the_none_archiver(tmp_path, monkeypatch):
    monkeypatch.setenv("HISTORY_VACUUM_RECEIPT_DIR", str(tmp_path / "r"))
    args = types.SimpleNamespace(archiver=None, local_graveyard_dir=None,
                                 graveyard_bucket=None, graveyard_prefix=None)
    arch = hva._make_archiver({"archiver": "none", "graveyard_bucket": "",
                               "graveyard_prefix": ""}, args)
    assert isinstance(arch, hva.NoArchiver)
    assert arch.root == tmp_path / "r"


def test_only_the_newest_receipts_are_kept(tmp_path):
    import os
    import time
    arch = hva.NoArchiver(tmp_path / "r")
    arch.RECEIPTS_KEPT = 3
    for i in range(5):
        p = Path(arch.write_receipt({"enumeration": {}}, _ctx(f"run{i}")))
        past = time.time() - 100 + i
        os.utime(p, (past, past))
    left = sorted(p.name for p in (tmp_path / "r").glob("*.json"))
    assert left == ["testbox-run2.json", "testbox-run3.json", "testbox-run4.json"]


def test_the_receipt_just_written_survives_a_skewed_clock(tmp_path):
    import os
    import time
    arch = hva.NoArchiver(tmp_path / "r")
    arch.RECEIPTS_KEPT = 2
    for i in range(3):                      # older receipts stamped in the future
        p = Path(arch.write_receipt({"enumeration": {}}, _ctx(f"old{i}")))
        future = time.time() + 1000 + i
        os.utime(p, (future, future))
    newest = Path(arch.write_receipt({"enumeration": {}}, _ctx("new")))
    assert newest.exists()
    assert len(list((tmp_path / "r").glob("*.json"))) == 2
