"""Four predicates answer "is this path session scratch?" and each was written alone ().

  P1  _fileops.is_session_scratch_path     the changelog skip; a path relative to an agent dir
  P2  owncloud_sync.refresh_would_clobber  the sync policy: a dir the walk prunes, or a machine-local file
  P3  gates.closure_evidence.session_path_re   the closure-note scan for a cited per-session path
  P4  _path_roots.retired_scratch_redirect the L1 write hooks; a path that starts at agents/

Their domains differ, so they need not agree on every path. They must agree where they overlap,
and each split must be one somebody chose. This file feeds ONE path list through all four and pins
every predicate's answer on every row, with the reason for each row they split on. A fifth spelling
of a home, or a layout rename that reaches three of the four, turns it red. The rows are built from
the _paths layout constants, so a rename is seen at the predicate that still spells the old name.
test_changelog_scratch_skip.py pins P1 against P4's pattern alone.
"""
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]  # core/scripts
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _fileops  # noqa: E402
import _path_roots  # noqa: E402
import _paths  # noqa: E402
import owncloud_sync  # noqa: E402
from gates import closure_evidence  # noqa: E402

S = _paths.SESSIONS_DIRNAME     # the per-session dirs: scratch there is a retired home
T = _paths.SESSION_DIRNAME      # the cross-session dir: scratch there is a retired home too
SID = "0a1b2c3d"                # hex, because closure_evidence reads a session id only when it is hex

# rel (relative to an agent dir), then the answer of P1, P2, P3, P4, then why they split.
# None = not pinned for that predicate. The reason is required when two pinned answers differ.
ROWS = [
    # the one home
    (f"temp/scratch/{SID}/x.json", True, True, True, False,
     "P4 names only the homes that were retired"),
    ("temp/scratch/probe.json", True, True, False, False,
     "P3 reads a per-session dir and this file has none; P4 as above"),
    ("temp/scratch", True, False, False, False,
     "the bare dir: P1 names the home, P2 decides per file, P3 needs a session dir"),
    # the two retired homes
    (f"{S}/{SID}/scratch/x.log", True, True, True, True, None),
    (f"{T}/scratch/probe.json", True, True, False, True,
     "P3 reads a per-session dir and the cross-session dir has none"),
    # state that sits beside them and is not scratch
    (f"{S}/{SID}/working-memory.yaml", False, True, True, False,
     "P2 never syncs anything under the per-session dir; P3 reads any file under one"),
    (f"{S}/{SID}/scratchy/x.md", False, True, True, False,
     "a near miss by name: the same two reasons"),
    (f"{T}/agent-state", False, None, False, False,
     "P2 reads the session manifest for this file: not pinned"),
    ("temp/briefing.md", False, False, False, False, None),
    ("temp/scratch-archive-run1/RECEIPT.md", False, False, False, False, None),
    ("temp/scratchpad/x.md", False, False, False, False, None),
    ("aspirations.jsonl", False, False, False, False, None),
    ("self.md", False, False, False, False, None),
    # spellings
    (f"temp\\scratch\\{SID}\\x.json", True, None, True, False,
     "a backslash path: P2 reads a path object, whose separator is the platform's"),
    (f"{S}\\{SID}\\scratch\\x.log", True, None, True, True,
     "as above"),
    (f"{S.title()}/{SID}/Scratch/x.log", False, None, False, True,
     "P4 ignores case, as a write on a case-folding disk needs; the others compare exactly"),
]


def _p1(rel):
    return _fileops.is_session_scratch_path(rel)


def _p2(agents_root, rel):
    class _Be:
        _roots = [(agents_root, "agents")]

    return owncloud_sync.refresh_would_clobber(_Be(), agents_root / "alpha" / rel)


_P3 = closure_evidence.session_path_re(S)


def _p3(rel):
    return _P3.search("agents/alpha/" + rel) is not None


def _p4(rel):
    return _path_roots.retired_scratch_redirect("agents/alpha/" + rel, SID) is not None


@pytest.fixture
def agents_root(tmp_path):
    return tmp_path.resolve() / "agents"


@pytest.mark.parametrize("rel, p1, p2, p3, p4, why", ROWS, ids=[r[0] for r in ROWS])
def test_the_four_predicates_answer_as_pinned(agents_root, rel, p1, p2, p3, p4, why):
    got = {"P1": _p1(rel), "P2": _p2(agents_root, rel), "P3": _p3(rel), "P4": _p4(rel)}
    want = {"P1": p1, "P2": p2, "P3": p3, "P4": p4}
    for name, w in want.items():
        if w is not None:
            assert got[name] is w, f"{name} on {rel!r}: pinned {w}, got {got[name]}"
    if len({w for w in want.values() if w is not None}) > 1:
        assert why, f"the predicates split on {rel!r} and no reason is written down"


def test_no_predicate_is_pinned_to_a_constant_answer():
    """Control: a predicate that answers the same on every row proves nothing about itself."""
    for col, name in ((1, "P1"), (2, "P2"), (3, "P3"), (4, "P4")):
        pinned = [r[col] for r in ROWS if r[col] is not None]
        assert True in pinned and False in pinned, f"{name} is pinned True or False throughout"


def test_a_redirected_write_lands_where_the_other_three_call_scratch(agents_root):
    """P4's redirect is where a refused write is retried, so P1, P2 and P3 must all call that
    path scratch: a home added to one predicate and not the others breaks the retry."""
    retired = [r[0] for r in ROWS if r[4]]
    assert len(retired) >= 2
    for rel in retired:
        out = _path_roots.retired_scratch_redirect("agents/alpha/" + rel, SID)
        assert out is not None and out.startswith("agents/alpha/"), (rel, out)
        back = out[len("agents/alpha/"):]
        assert _p1(back) and _p2(agents_root, back) and _p3(back), (rel, out)
        assert _path_roots.retired_scratch_redirect(out, SID) is None, f"{out} redirects again"
