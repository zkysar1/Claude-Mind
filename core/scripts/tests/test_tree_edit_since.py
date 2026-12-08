"""test_tree_edit_since.py — regression tests for tree-edit-since.py authorship
attribution (g-115-3245).

The detector answers "did I encode to the knowledge tree this iteration?" for
iteration-close.sh's TREE_UPDATED auto-promotion. Before g-115-3245 it answered
the weaker "did the tree change?", which in a multi-agent own-cloud fleet is
satisfied by a PARTNER's encoding syncing down mid-iteration — silently
disabling the encoding-drift counter while reporting green (g-115-3115).

Two contracts are pinned here:
  1. `_tree.yaml` alone never satisfies the detector. It is a shared index with
     no front matter, so it cannot carry authorship even in principle.
  2. A candidate .md must carry `session:` matching $MIND_SID, or carry no
     attribution at all (fail-open for the ~4% of legacy nodes without a
     session stamp).

COLLECTION-SAFETY: every case drives the script as a SUBPROCESS against a tmp
MIND_WORLD. No module-level env pins, no sys.path inserts, no imports of the
script under test — so pytest's shared-process collection cannot be poisoned
(the g-115-2487 / guard-1165 class). STORAGE_BACKEND=local is pinned per
subprocess per guard-955: the child does os.environ.copy() and would otherwise
inherit own-cloud, whose _s3_key ignores the MIND_WORLD tmp override.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tree-edit-since.py"
SELF_SID = "1111aaaa-0000-4000-8000-000000000001"
PARTNER_SID = "2222bbbb-0000-4000-8000-000000000002"

CUTOFF = datetime(2026, 7, 26, 10, 0, 0)
CUTOFF_ISO = CUTOFF.isoformat()
AFTER = CUTOFF.timestamp() + 60.0
BEFORE = CUTOFF.timestamp() - 60.0


def _node(text: str) -> str:
    return text.lstrip("\n")


SELF_NODE = _node(
    """
---
topic: "a node this session encoded"
last_updated: '2026-07-26'
last_update_trigger:
  type: tree_growth
  session: %s
---

# Body
"""
    % SELF_SID
)

PARTNER_NODE = _node(
    """
---
topic: "a node a partner encoded, synced down mid-iteration"
last_updated: '2026-07-26'
last_update_trigger:
  type: tree_growth
  session: %s
---

# Body
"""
    % PARTNER_SID
)

UNSTAMPED_NODE = _node(
    """
---
topic: "a legacy node carrying no session attribution"
last_updated: '2026-07-26'
---

# Body
"""
)


def _make_tree(tmp_path: Path) -> Path:
    tree = tmp_path / "knowledge" / "tree"
    (tree / "system").mkdir(parents=True)
    return tree


def _write(path: Path, text: str, mtime: float) -> None:
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))


def _run(tmp_path: Path, iso: str = CUTOFF_ISO, sid: str | None = SELF_SID):
    env = os.environ.copy()
    env["MIND_WORLD"] = str(tmp_path)
    env["STORAGE_BACKEND"] = "local"
    if sid is None:
        env.pop("MIND_SID", None)
    else:
        env["MIND_SID"] = sid
    return subprocess.run(
        [sys.executable, str(SCRIPT), iso],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_tree_yaml_alone_does_not_satisfy(tmp_path):
    """EDIT 1 — the shared index is not evidence of THIS agent's encoding.

    This is the exact g-115-3115 shape: the index moves (sync, or any agent's
    write) while no attributable node did.
    """
    tree = _make_tree(tmp_path)
    _write(tree / "_tree.yaml", "root: {}\n", AFTER)
    res = _run(tmp_path)
    assert res.returncode == 1, (
        "_tree.yaml modified after the cutoff must NOT report an encoding; "
        f"got rc={res.returncode} stdout={res.stdout!r}"
    )


def test_self_authored_node_detected(tmp_path):
    tree = _make_tree(tmp_path)
    _write(tree / "system" / "mine.md", SELF_NODE, AFTER)
    res = _run(tmp_path)
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "mine.md" in res.stdout


def test_partner_authored_node_not_detected(tmp_path):
    """EDIT 2 — a partner encoding that synced down must not satisfy the gate."""
    tree = _make_tree(tmp_path)
    _write(tree / "system" / "theirs.md", PARTNER_NODE, AFTER)
    res = _run(tmp_path)
    assert res.returncode == 1, (
        "a node stamped with another session must not count as this agent's "
        f"encoding; got rc={res.returncode} stdout={res.stdout!r}"
    )
    assert "another session" in res.stderr


def test_partner_node_does_not_mask_self_node(tmp_path):
    """Both present — the self-authored node still wins.

    Guards the scan order: the old first-hit short-circuit would exit on
    whichever file rglob yielded first.
    """
    tree = _make_tree(tmp_path)
    _write(tree / "system" / "aaa-theirs.md", PARTNER_NODE, AFTER)
    _write(tree / "system" / "zzz-mine.md", SELF_NODE, AFTER)
    res = _run(tmp_path)
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "zzz-mine.md" in res.stdout


def test_unstamped_node_fails_open(tmp_path):
    """The ~4% of nodes with no session stamp keep the  behavior."""
    tree = _make_tree(tmp_path)
    _write(tree / "system" / "legacy.md", UNSTAMPED_NODE, AFTER)
    res = _run(tmp_path)
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"


def test_unset_sid_falls_back_to_any_edit(tmp_path):
    """No binding => authorship is unknowable; do not report "never encoded"."""
    tree = _make_tree(tmp_path)
    _write(tree / "system" / "theirs.md", PARTNER_NODE, AFTER)
    res = _run(tmp_path, sid=None)
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"


def test_node_older_than_cutoff_not_detected(tmp_path):
    tree = _make_tree(tmp_path)
    _write(tree / "system" / "mine.md", SELF_NODE, BEFORE)
    res = _run(tmp_path)
    assert res.returncode == 1


@pytest.mark.parametrize("bad", ["not-a-timestamp", ""])
def test_bad_timestamp_fails_open(tmp_path, bad):
    tree = _make_tree(tmp_path)
    _write(tree / "system" / "mine.md", SELF_NODE, AFTER)
    res = _run(tmp_path, iso=bad)
    assert res.returncode == 1, f"stdout={res.stdout!r} stderr={res.stderr!r}"


def test_missing_tree_dir_fails_open(tmp_path):
    res = _run(tmp_path)
    assert res.returncode == 1
    assert "no tree dir" in res.stderr


# --- unreadable node must not count as an encoding () -------------
# Contract 3, the complement of contract 2 above. _front_matter used to return
# '' on OSError, which is the SAME value it returns for a readable node with no
# front matter — so an unread node took the deliberate legacy fail-open branch
# and was credited as this session's encoding. The realistic trigger is not the
# contrived directory below but the sync race: a node removed between the stat
# that enumerated it and the open, which is exactly this scan's churn window.


def test_unreadable_node_is_not_credited_as_encoding(tmp_path):
    """A node that cannot be READ is not evidence of anything. Before the fix
    this exited 0 and printed `detected system/trap.md` — reporting an encoding
    for an entry it never opened."""
    tree = _make_tree(tmp_path)
    # A DIRECTORY named *.md: rglob("*.md") yields it, stat() succeeds, and
    # open() raises IsADirectoryError (an OSError subclass).
    (tree / "system" / "trap.md").mkdir()
    res = _run(tmp_path)
    assert res.returncode == 1, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "detected" not in res.stdout, res.stdout


def test_unreadable_node_is_diagnosed_not_swallowed(tmp_path):
    """Silence in the OSError handlers is what made this invisible."""
    tree = _make_tree(tmp_path)
    (tree / "system" / "trap.md").mkdir()
    res = _run(tmp_path)
    assert "unreadable node" in res.stderr, res.stderr
    assert "trap.md" in res.stderr, res.stderr


def test_unstamped_node_still_fails_open(tmp_path):
    """The legacy fail-open MUST survive the fix. This is the case the '' vs
    None split exists to keep distinct — regressing it would silently disable
    attribution for the ~4% of nodes with no session stamp."""
    tree = _make_tree(tmp_path)
    _write(tree / "system" / "plain.md", UNSTAMPED_NODE, AFTER)
    res = _run(tmp_path)
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "detected" in res.stdout


def test_unreadable_node_does_not_mask_a_real_self_encoding(tmp_path):
    """An unreadable sibling must not suppress a genuine hit — the fix must
    skip the unread node, not abort the scan."""
    tree = _make_tree(tmp_path)
    (tree / "system" / "trap.md").mkdir()
    _write(tree / "system" / "mine.md", SELF_NODE, AFTER)
    res = _run(tmp_path)
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "mine.md" in res.stdout


def test_list_mode_writes_no_carriage_return_even_on_a_translating_stdout(tmp_path):
    """: on Windows sys.stdout turns every "\\n" into "\\r\\n", and a shell capture
    (NODES=$(...)) strips only the LAST CR LF, so every inner --list line kept a CR and
    encode-readback.sh probed each node path with it. The fix is at the producer. This runs the real
    script with a stdout that translates exactly as Windows does (so it has teeth on Linux) and reads the
    BYTES: a text-mode read would translate the CRs away again and read clean (rb-100942)."""
    tree = _make_tree(tmp_path)
    _write(tree / "system" / "one.md", SELF_NODE, AFTER)
    _write(tree / "system" / "two.md", SELF_NODE, AFTER)
    env = os.environ.copy()
    env["MIND_WORLD"] = str(tmp_path)
    env["STORAGE_BACKEND"] = "local"
    env["MIND_SID"] = SELF_SID
    driver = (
        "import io, runpy, sys\n"
        "sys.stdout = io.TextIOWrapper(sys.stdout.buffer, newline='\\r\\n', write_through=True)\n"
        "sys.argv = [sys.argv[1], sys.argv[2], '--list']\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    res = subprocess.run([sys.executable, "-c", driver, str(SCRIPT), CUTOFF_ISO],
                         env=env, capture_output=True, timeout=120)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert b"one.md" in res.stdout and b"two.md" in res.stdout, res.stdout
    assert b"\r" not in res.stdout, res.stdout


# --- a node past the Windows path limit (guard-507) -------------------------
# On the desktop box 115 nodes (absolute paths of 261 to 348 characters) were
# skipped as "unstattable" (2026-12-06): a plain stat fails past MAX_PATH, and
# encode-readback.sh discards this script's stderr, so its read-back never saw
# them. The walk now starts from the extended-length spelling of the root.


def _long_io(path: Path) -> Path:
    """The extended-length spelling the TEST needs to create a file past
    MAX_PATH on Windows. Built here, not imported: COLLECTION-SAFETY above keeps
    core/scripts off this module's import path."""
    if os.name == "nt":
        return Path("\\\\?\\" + os.path.abspath(str(path)))
    return path


def test_node_past_the_windows_path_limit_is_listed(tmp_path):
    """Off Windows a 280-character path is ordinary and this holds trivially; on
    Windows it fails when the walk stats nodes through their plain spelling."""
    tree = _make_tree(tmp_path)
    base = tree / "system"
    # Only the FILE path has to pass 260; the directory is kept near 200.
    deep_dir = base / ("d" * max(1, 200 - len(str(base)) - 1))
    _long_io(deep_dir).mkdir()
    deep = deep_dir / ("n" * 80 + ".md")
    assert len(str(deep)) > 260, len(str(deep))
    _write(_long_io(deep), SELF_NODE, AFTER)
    env = os.environ.copy()
    env["MIND_WORLD"] = str(tmp_path)
    env["STORAGE_BACKEND"] = "local"
    env["MIND_SID"] = SELF_SID
    res = subprocess.run([sys.executable, str(SCRIPT), CUTOFF_ISO, "--list"],
                         env=env, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert "unstattable" not in res.stderr, res.stderr
    assert str(deep.relative_to(tree)) in res.stdout.splitlines(), res.stdout
