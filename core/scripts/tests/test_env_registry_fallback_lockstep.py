"""Lockstep guard for the environment-registry fallback in _env.sh and env.py
(g-115-16295).

THE BUG.  ``_env.sh`` and ``env.py`` historically parsed ONLY ``.env.local``,
so a box configured the registry-native way — ``ENVIRONMENT_ID`` only, which the
registry header and the daemon's deprecation line both instruct — left every
shell reader that sources ``_env.sh`` and every Python reader that calls
``env-read.sh value`` with the five storage vars UNSET.

THE FIX.  Both files now setdefault the five keys from the environment registry
using the SAME canonical map (``storage_backend.REGISTRY_KEY_TO_ENV``), held in
lockstep by this test rather than by a shared import — the shell file cannot
import a Python dict, and the Python file must not re-declare a divergent copy.

These tests parse the source of each file to confirm it imports the map from
``storage_backend`` and does NOT re-declare its own dict literal.  A regression
that copies the map instead of importing it fails here, while the existing
``test_storage_backend_registry_fallback.py`` tests keep passing.
"""
import ast
import re
import sys
from pathlib import Path

import pytest

from _frontier_world import requires_world_path
from _paths import WORLD_DIR

PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_SH = Path(WORLD_DIR) / "scripts" / "_env.sh"
ENV_PY = PROJECT_ROOT / "core" / "scripts" / "env.py"
STORAGE_BACKEND = PROJECT_ROOT / "core" / "scripts" / "storage_backend.py"

_WORLD_ENV_SH = requires_world_path("scripts/_env.sh", "_env.sh is a file of the world, not of this repo")


@_WORLD_ENV_SH
def test_env_sh_imports_map_from_storage_backend():
    """_env.sh must import REGISTRY_KEY_TO_ENV from storage_backend, not re-declare it.

    The shell file embeds a python3 -c shim that reads the registry.  That shim
    must ``from storage_backend import REGISTRY_KEY_TO_ENV`` — the canonical map
    — rather than hard-coding a dict literal.  If it re-declares the map, a
    future change to the canonical map (e.g. adding a sixth key) would silently
    diverge here.
    """
    assert ENV_SH.is_file(), f"_env.sh not found at {ENV_SH}"
    src = ENV_SH.read_text(encoding="utf-8")

    # The shim must import from storage_backend.
    assert "from storage_backend import REGISTRY_KEY_TO_ENV" in src, (
        "_env.sh must import REGISTRY_KEY_TO_ENV from storage_backend — "
        "re-declaring the map is a third divergent copy"
    )

    # The shim must NOT contain a dict literal that looks like the map.
    # (A dict literal with 'backend': 'STORAGE_BACKEND' etc. would be a
    # re-declaration.  We check for the pattern '"backend":' or "'backend':"
    # followed by a storage var name.)
    re_decl_pattern = re.compile(
        r"""['"]backend['"]\s*:\s*['"]STORAGE_BACKEND['"]""")
    assert not re_decl_pattern.search(src), (
        "_env.sh must not re-declare REGISTRY_KEY_TO_ENV — "
        "import it from storage_backend instead"
    )


def test_env_py_imports_map_from_storage_backend():
    """env.py must import REGISTRY_KEY_TO_ENV from storage_backend, not re-declare it.

    The _registry_env_value helper must ``from storage_backend import
    REGISTRY_KEY_TO_ENV`` — the canonical map — rather than hard-coding a dict
    literal.  If it re-declares the map, a future change to the canonical map
    would silently diverge here.
    """
    assert ENV_PY.is_file(), f"env.py not found at {ENV_PY}"
    src = ENV_PY.read_text(encoding="utf-8")

    # The helper must import from storage_backend.
    assert "from storage_backend import REGISTRY_KEY_TO_ENV" in src, (
        "env.py must import REGISTRY_KEY_TO_ENV from storage_backend — "
        "re-declaring the map is a third divergent copy"
    )

    # The helper must NOT contain a dict literal that looks like the map.
    re_decl_pattern = re.compile(
        r"""['"]backend['"]\s*:\s*['"]STORAGE_BACKEND['"]""")
    assert not re_decl_pattern.search(src), (
        "env.py must not re-declare REGISTRY_KEY_TO_ENV — "
        "import it from storage_backend instead"
    )


def test_storage_backend_map_still_canonical():
    """The canonical map in storage_backend.py must still be the five-key dict.

    This is a control: if the map itself changes shape (e.g. a key is renamed),
    the two files above must be updated to match.  This test ensures the map
    is still present and has the expected keys.
    """
    assert STORAGE_BACKEND.is_file(), f"storage_backend.py not found at {STORAGE_BACKEND}"
    src = STORAGE_BACKEND.read_text(encoding="utf-8")

    # Parse the dict literal.
    map_pattern = re.compile(
        r"REGISTRY_KEY_TO_ENV\s*=\s*\{([^}]+)\}", re.DOTALL)
    m = map_pattern.search(src)
    assert m, "REGISTRY_KEY_TO_ENV dict literal not found in storage_backend.py"

    body = m.group(1)
    # Check for the five expected keys.
    for key in ("backend", "bucket", "sessions_table", "lock_table", "region"):
        assert f'"{key}"' in body or f"'{key}'" in body, (
            f"registry key {key!r} missing from REGISTRY_KEY_TO_ENV")

    # Check for the five expected env vars.
    for var in ("STORAGE_BACKEND", "STORAGE_S3_BUCKET", "STORAGE_DDB_SESSIONS_TABLE",
                "STORAGE_DDB_LOCK_TABLE", "AWS_DEFAULT_REGION"):
        assert f'"{var}"' in body or f"'{var}'" in body, (
            f"env var {var!r} missing from REGISTRY_KEY_TO_ENV")


def test_env_py_helper_exists():
    """env.py must define _registry_env_value — the helper that reads the registry.

    This is a control: if the helper is removed or renamed, the lockstep test
    above would still pass (the import line is still there) but the fallback
    would be dead code.  This test ensures the helper is present.
    """
    assert ENV_PY.is_file(), f"env.py not found at {ENV_PY}"
    src = ENV_PY.read_text(encoding="utf-8")

    assert "def _registry_env_value" in src, (
        "env.py must define _registry_env_value — the helper that reads the "
        "registry and returns a value for a given env var"
    )


@_WORLD_ENV_SH
def test_env_sh_has_code_root_resolution():
    """_env.sh must resolve _CODE_ROOT independently of _PROJECT_ROOT.

    The registry and the map live in the CODE root (where core/ lives), which is
    NOT necessarily the ENV root that holds .env.local.  A scratch-cwd test
    carries a fake .env.local while the real core/ lives in the repo.  This test
    ensures _env.sh resolves _CODE_ROOT by walking up from the script's own
    directory or using known anchors, rather than relying solely on _PROJECT_ROOT.
    """
    assert ENV_SH.is_file(), f"_env.sh not found at {ENV_SH}"
    src = ENV_SH.read_text(encoding="utf-8")

    assert "_CODE_ROOT" in src, (
        "_env.sh must resolve _CODE_ROOT independently of _PROJECT_ROOT")
    assert "core/scripts/storage_backend.py" in src, (
        "_env.sh must check for core/scripts/storage_backend.py to find the code root")