"""F8 of  is REFUTED, and this test pins why. The suspicion: a push-on-write stamp that lands between
pull_continuity's manifest read and the commit of its baseline drop makes the drop a silent no-op
(_merge_manifest_changes never erases an entry rewritten after the writer loaded) while the per-file line still
says 'dropping manifest baseline'. Measured: a stamp records the md5 of the bytes the mirror holds when it lands,
so the mirror is AT that baseline and _overwrite_decision lets the pull install the store's bytes; the adopt
completes. Only a local edit made AFTER the stamp is kept (no_clobber), which is the protection, not a defect.
Harness: test_owncloud_adopt_store_fence_g375226.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owncloud_sync as o  # noqa: E402
from test_owncloud_adopt_store_fence_g375226 import (  # noqa: E402,F401
    BASE, PEER, STAMPED, WM, _adopt, _baseline_md5, _box, _fenced_box_with_a_stamped_mirror, _md5,
    _default_machine_id, _isolate_sync_manifest, _no_history_snapshot, aws_env, cloud, _store_write)


def test_a_stamp_landing_before_the_drop_commit_is_not_a_silent_no_op(cloud, monkeypatch):
    be, wm = _fenced_box_with_a_stamped_mirror(cloud)
    _store_write(cloud, be, wm, PEER)                       # the store moved on
    real_commit = o._commit_manifest

    def _stamp_lands_then_commit(new, base):
        cur = o._load_manifest_strict()
        cur[be._rel(wm)] = {"mtime": wm.stat().st_mtime_ns + 1, "md5": _md5(STAMPED)}   # a push-on-write stamp
        o._save_manifest(cur)
        return real_commit(new, base)

    monkeypatch.setattr(o, "_commit_manifest", _stamp_lands_then_commit)
    stats = _adopt(be)

    assert stats["errors"] == 0 and stats.get("adopted") == [WM]
    assert wm.read_text() == PEER, "the adopt claimed success and installed nothing"
