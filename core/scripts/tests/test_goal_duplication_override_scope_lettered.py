r"""The scoped override must read a lettered goal id WHOLE (guard-7875, guard-2414).

_override_scope names the matches a --override-duplication justification cites.
The old literal r"\bg-\d+-\d+\b" read a decomposition child such as g-370-12419-a
as its PARENT g-370-12419, so a lettered match could never be named and a
carefully cited override was always refused (g-115-12485, skipped unfixed;
hit again 2026-12-18 filing an owner chat goal). The production function is
called directly (guard-4323).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates.goal_duplication import _override_named_ids, _override_scope  # noqa: E402


def _failing(*ids):
    return [{"name": "pending_queue", "passed": False,
             "matches": [{"goal_id": i, "title": "title " + i} for i in ids]}]


def test_lettered_ids_named_whole_clear_the_scope():
    sc = _override_scope(_failing("g-370-12419-a", "g-370-12419-b", "g-370-12420"),
                         "Read g-370-12419-a, g-370-12419-b and g-370-12420: distinct.")
    assert sc["mode"] == "scoped"
    assert sc["named_matches"] == ["g-370-12419-a", "g-370-12419-b", "g-370-12420"]
    assert sc["unnamed_matches"] == []
    assert sc["blocks"] is False


def test_naming_the_parent_does_not_name_the_child():
    sc = _override_scope(_failing("g-370-12419-a", "g-370-12420"),
                         "Read g-370-12419 and g-370-12420.")
    assert sc["mode"] == "scoped"
    assert [u["goal_id"] for u in sc["unnamed_matches"]] == ["g-370-12419-a"]
    assert sc["blocks"] is True


def test_naming_some_still_blocks():
    sc = _override_scope(_failing("g-115-2", "g-115-3-b"), "Only g-115-2 was read.")
    assert sc["blocks"] is True
    assert [u["goal_id"] for u in sc["unnamed_matches"]] == ["g-115-3-b"]


def test_no_id_named_stays_legacy():
    sc = _override_scope(_failing("g-115-3-b"), "Every match described by subject.")
    assert sc["mode"] == "legacy"
    assert sc["blocks"] is False


def test_prose_after_a_plain_id_is_not_a_suffix():
    # '-style' is the plain id followed by prose, not a child id.
    sc = _override_scope(_failing("g-115-7992"), "A g-115-7992-style refusal.")
    assert sc["named_matches"] == ["g-115-7992"]
    assert sc["blocks"] is False


def test_named_ids_helper_reads_every_id_whole():
    # Both call sites (the scope and the detector-repeat survivor check) read ids
    # through this helper: a findall on the pattern returns the suffix alone.
    assert _override_named_ids("g-370-12419-a, g-370-12420 and a g-115-7992-style one") == {
        "g-370-12419-a", "g-370-12420", "g-115-7992"}
    assert _override_named_ids(None) == set()
