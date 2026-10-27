"""Land one world file in the own-cloud store and read it back (shared by
tree-add-child-node.py, world_move.py and decision-rule-retire.py; moved out of
tree-add-child-node.py). Pass the plain path: the store key derives from it, so a
long_path() result breaks the read-back (_long_path's own warning).

push() sends the file through the PostToolUse hook route, which lands what the bare
admin route refuses (rb-10818). An rc=0 push is not proof (guard-7080), so land()
reads the store back until the md5 matches, allowing for a fresh write that reads
back stale for a while (guard-6433). Callers pass their own state/push so their tests
can stand them in.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
STORE_READBACKS = 4


def push(path) -> str:
    """One file through the PostToolUse hook route, fed the hook payload on stdin."""
    from _paths import PROJECT_ROOT
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    payload = json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(path)}})
    r = subprocess.run(bash_cmd("core/scripts/owncloud-push-on-write.sh"), input=payload,
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120, cwd=str(PROJECT_ROOT))
    return (r.stdout + r.stderr).strip()


def _is_local_backend(b) -> bool:
    # Same predicate as tree-body-presence-audit.py _is_local_backend.
    name = getattr(b, "name", "") or ""
    return type(b).__name__ == "LocalBackend" or (isinstance(name, str)
                                                  and name.lower().startswith("local"))


def store_state(path, data=None) -> str:
    """'local' (the disk is the store), 'absent', 'present' (data None), 'match' or 'differs'."""
    from storage_backend import get_backend
    b = get_backend()
    if _is_local_backend(b):
        return "local"
    st = b.stat(path)
    if st is None:
        return "absent"
    if data is None:
        return "present"
    from _owncloud_codec import content_matches
    same = content_matches(getattr(st, "version", None), getattr(st, "plain_md5", None),
                           hashlib.md5(data).hexdigest())
    return "match" if same else "differs"


def land(path, data, *, state=None, push_fn=None, readbacks=STORE_READBACKS, wait=5.0) -> str:
    """Push `path`, then read the store back. A one-line verdict, never an exception:
    it starts "in the store" or "local backend" when the bytes are where they belong."""
    state = state or store_state
    push_fn = push_fn or push
    try:
        if state(path) == "local":
            return "local backend: the file on disk is the store"
        hook = push_fn(path)
        seen = "unread"
        for attempt in range(readbacks):
            seen = state(path, data)
            if seen == "match":
                return "in the store (read back, md5 match)"
            if attempt + 1 < readbacks:
                time.sleep(wait)
    except Exception as e:  # noqa: BLE001 - the write already landed locally
        return ("store not verified: %s. Check: bash core/scripts/backend-cat.sh head '%s' "
                "--exit-on-drift" % (e, path))
    return ("NOT in the store yet (%s after the push; the push hook said: %s). Check: "
            "bash core/scripts/backend-cat.sh head '%s' --exit-on-drift" % (seen, hook[-300:], path))
