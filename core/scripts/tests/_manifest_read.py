"""Read a sync manifest the way its readers see it: the base file plus the journal beside it.

The base file alone is no longer the manifest (2026-11-23): a writer appends the entries it
changes to owncloud-sync-manifest.journal, and only a fold rewrites the base. A test that reads
the base file with json.loads misses every entry written since the last fold.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import owncloud_sync as _ocs  # noqa: E402


def read_manifest(base_path, missing=FileNotFoundError):
    """The manifest whose base file is `base_path` (.../owncloud-sync-manifest.json). When
    neither the base nor its journal exists: raises FileNotFoundError, or returns `missing`
    when a value is given (read_manifest(p, {}) for "absent is empty")."""
    rt = str(Path(base_path).parent)
    old = os.environ.get("RUNTIME_DIR")
    os.environ["RUNTIME_DIR"] = rt
    try:
        if not _ocs._manifest_path().exists() and not _ocs._journal_path().exists():
            if missing is FileNotFoundError:
                raise FileNotFoundError(str(base_path))
            return missing
        return _ocs._load_manifest_strict()
    finally:
        if old is None:
            os.environ.pop("RUNTIME_DIR", None)
        else:
            os.environ["RUNTIME_DIR"] = old
