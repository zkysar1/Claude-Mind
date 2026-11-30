""": a negated deferral is not a residual-work marker; a real one still is."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gates.residual_work import RESIDUAL_MARKERS  # noqa: E402


def _deferred_to(text):
    rx = dict(RESIDUAL_MARKERS)["deferred_to"]
    return rx.search(text) is not None


def test_negated_deferral_does_not_match():
    for text in ("Deferred to none.", "deferred to nobody", "Deferred to nothing.",
                 "deferred to no one"):
        assert not _deferred_to(text), text


def test_real_deferral_still_matches():
    for text in ("Deferred to g-374-001 for the follow-up.", "deferred to alpha",
                 "Deferred to nonexistent-goal"):
        assert _deferred_to(text), text
