"""predicate must refresh a governed world script before the evaluator runs it.

REGRESSION PIN for g-378-19967.

`_eval_command_succeeds` rewrites `bash world/X` to the local WORLD_DIR path and
runs it without refreshing that script from the store. On an own-cloud box the
local tree is a read-through cache, so a box can hold an OLD wake script while
the store holds the reducer's edit: the gate passes on the stale copy, the
selector offers the goal a day early, and the Body claims and releases it
(measured 2026-12-21T22:29Z, g-374-17030; the store held the reducer's 22:22Z
edit while this box still ran the 2026-12-10T15:00Z copy).

The pin plants a stale local mirror whose store copy differs, patches the
storage backend so refresh() pulls the store copy over the mirror (exactly what
the real own-cloud backend's read-through pull does), and asserts the evaluator
runs the STORE copy. On the old code the refresh never happens, the stale
mirror runs and the gate fails: this test goes RED. With the fix the store copy
runs and the gate passes: GREEN.
"""

import subprocess
import sys
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare 'bash' argv[0]

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT / "core" / "scripts"))

import predicate  # noqa: E402


class _StoreBackend:
    """A stand-in for the own-cloud backend: refresh() pulls the store copy of
    `path` over the local mirror, as storage_backend.StorageBackend.refresh does
    on a real own-cloud box. The local backend's refresh is a no-op, so this
    class is only what makes the stale-mirror scenario reachable in a test."""

    def __init__(self, store_copy: Path):
        self._store_copy = store_copy

    def refresh(self, path):
        Path(path).write_bytes(self._store_copy.read_bytes())

    def ensure_local(self, path):  # the real backend's registry reads call this
        return None


def test_stale_mirror_really_exits_one(tmp_path):
    """Positive control: the planted stale mirror is a real failure, so a red
    pin cannot be a green by accident (the same shape as
    test_predicate_command_succeeds_shell.py's bare-shell control)."""
    stale = tmp_path / "stale.sh"
    stale.write_text("#!/bin/bash\nexit 1\n")
    out = subprocess.run([BASH, str(stale)], capture_output=True, timeout=30)
    assert out.returncode == 1, (
        "the planted stale mirror must exit 1, else the pin below proves nothing"
    )


def test_evaluator_runs_store_copy_not_stale_local_mirror(tmp_path, monkeypatch):
    """The pin: a world wake script whose local mirror is older than the store
    copy must be refreshed before the evaluator runs it, so the gate verdict is
    the STORE copy's, not the stale mirror's."""
    world_dir = tmp_path / "world"
    (world_dir / "scripts").mkdir(parents=True)
    wake = world_dir / "scripts" / "wake.sh"
    wake.write_text("#!/bin/bash\nexit 1\n")  # STALE local mirror

    store_copy = tmp_path / "store-wake.sh"
    store_copy.write_text("#!/bin/bash\nexit 0\n")  # the reducer's fresh edit

    monkeypatch.setattr(predicate, "WORLD_DIR", str(world_dir))

    import owncloud_sync
    import storage_backend
    monkeypatch.setattr(storage_backend, "get_backend", lambda: _StoreBackend(store_copy))
    monkeypatch.setattr(owncloud_sync, "refresh_would_clobber", lambda be, path: False)

    res = predicate._eval_command_succeeds(
        {"id": "g-378-19967-pin", "command": "bash world/scripts/wake.sh",
         "timeout_seconds": 30}
    )
    assert res.passed is True, (
        "evaluator ran the STALE local mirror instead of the store copy: "
        f"observed={res.observed_value} reason={res.reason}"
    )
