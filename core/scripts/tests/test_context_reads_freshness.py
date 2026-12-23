"""A tracked entry refuses a re-read only while the file is still the copy that was read ().

Only the model's own Edit or Write runs the invalidate hook. A script, a merge or another agent's write changes a tree node or a
convention with the entry still standing, and the gate then refused the Read that would have shown the new bytes. record now stamps
the copy every whole Read hands over, and the gate lets a Read through once the file no longer has those bytes.
"""
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import context_reads as cr  # noqa: E402

SID = "1814718a-0000-4000-8000-000000018147"


def _node(tmp_path):
    """A scope over a scratch project and world, and one tree node in it."""
    root, world = tmp_path / "proj", tmp_path / "world"
    agent = root / "agents" / "a1"
    (agent / "sessions" / SID).mkdir(parents=True)
    (world / "knowledge" / "tree").mkdir(parents=True)
    node = world / "knowledge" / "tree" / "node.md"
    node.write_bytes(b"alpha\n")
    return cr.Scope(root, world, agent, "a1", ()), node


def _read(scope, node, partial=False):
    cr.run_record(scope, str(node), session_id=SID, partial=partial)


def _gate(scope, node):
    return cr.run_gate(scope, str(node), session_id=SID)[0]


def _rename_in(node, data):
    """A writer that renames a new file into place, as a merge or a daemon write does."""
    tmp = node.with_name(node.name + ".new")
    tmp.write_bytes(data)
    os.replace(tmp, node)


@pytest.mark.parametrize("rewrite", ["appended", "renamed in", "deleted"])
def test_a_file_rewritten_after_the_read_can_be_read_again(tmp_path, rewrite):
    scope, node = _node(tmp_path)
    _read(scope, node)
    assert _gate(scope, node) == 2
    if rewrite == "appended":                        # tree-add-child-node.sh and the like
        with open(node, "ab") as f:
            f.write(b"beta\n")
    elif rewrite == "renamed in":
        _rename_in(node, b"gamma\n")
    else:
        node.unlink()
    assert _gate(scope, node) == 0


def test_the_new_copy_is_refused_again_once_it_is_read(tmp_path):
    scope, node = _node(tmp_path)
    _read(scope, node)
    _rename_in(node, b"beta\n")
    assert _gate(scope, node) == 0
    _read(scope, node)                               # the Read the gate let through
    assert _gate(scope, node) == 2


def test_a_file_with_the_same_bytes_is_still_refused(tmp_path):
    scope, node = _node(tmp_path)
    _read(scope, node)
    os.utime(node, (1, 1))                           # a new mtime alone
    _rename_in(node, node.read_bytes())              # and a new file with the same bytes
    assert _gate(scope, node) == 2


def test_a_ranged_read_of_the_new_copy_does_not_stamp_it(tmp_path):
    scope, node = _node(tmp_path)
    _read(scope, node)
    _rename_in(node, b"beta\n")
    _read(scope, node, partial=True)                 # part of the new copy is not the whole of it
    assert _gate(scope, node) == 0


def test_an_entry_with_no_stamp_is_refused_as_before(tmp_path):
    scope, node = _node(tmp_path)
    cr.append_tracker(scope, cr.normalize_path(node), session_id=SID)    # recorded, never stamped
    _rename_in(node, b"beta\n")
    assert _gate(scope, node) == 2


def test_a_record_does_not_make_a_torn_down_session_folder_again(tmp_path):
    scope, node = _node(tmp_path)
    (scope.agent_dir / "sessions" / SID).rmdir()     # no session folder and no agent-wide one
    _read(scope, node)
    assert not (scope.agent_dir / "session").exists() and not (scope.agent_dir / "sessions" / SID).exists()
