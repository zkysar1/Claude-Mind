"""test_capability_gate_defer_structured_hint.py: the defer-path refusal names the structured form.

A NARRATIVE defer_reason that keyword-matches a capability is refused on the defer path. Many of
those defers wait on a named gate that is not the user's (another agent's step, a merge turn, a
deploy), and the worker loop's form for such a wait is the structured prefix
"precondition_unmet: <the gate>", which the daemon never sends through the keyword scan
(gates.defer_classifier.is_narrative_defer). The refusal used to name only "invoke that
capability", --force-defer and the user-only substrings, and writers spent 12 to 102 minutes
hunting the matched skill (11 refusals on 3 worker Bodies, measured 2026-11-27).

Pinned here, on a hermetic world (one fixture skill, an empty skills dir), so the match does not
depend on the live registry:
  - on the defer path the reason names the structured form AND says a wait on the user stays
    narrative (the half that keeps the hint from reading as a way around the gate, guard-5593);
  - on the create-blocker path the reason carries no such hint (that path files a blocker,
    it writes no defer_reason);
  - the decision itself is unchanged: both paths still block.

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_capability_gate_defer_structured_hint.py -q
"""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from gates.capability import evaluate  # noqa: E402
from gates.defer_classifier import is_narrative_defer  # noqa: E402

_WIDGET_FORGED = (
    "skills:\n"
    "  widgetflux-tool:\n"
    "    triggers:\n"
    "      - widgetflux\n"
    "    companion_scripts: []\n"
)
_REASON = "the widgetflux step of another agent has not run yet"
_FORM = 'precondition_unmet: <the gate>'
_USER_HALF = "A wait on the user stays a narrative defer and must pass this gate."


def _world(tmp_path: Path) -> tuple[Path, Path]:
    world = tmp_path / "world"
    world.mkdir()
    (world / "forged-skills.yaml").write_text(_WIDGET_FORGED, encoding="utf-8")
    skills = tmp_path / "skills"
    skills.mkdir()
    return world, skills


def test_defer_refusal_names_the_structured_form_and_the_user_half(tmp_path):
    world, skills = _world(tmp_path)
    r = evaluate(_REASON, intended_participants="user", caller_context="defer",
                 world_dir=world, skills_dir=skills)
    assert r["match_count"] >= 1, "the fixture skill must match"
    assert r["would_block"] is True
    assert _FORM in r["reason"]
    assert _USER_HALF in r["reason"]
    assert '--force-defer "<justification>"' in r["reason"]


def test_create_blocker_refusal_carries_no_defer_hint(tmp_path):
    world, skills = _world(tmp_path)
    r = evaluate(_REASON, intended_participants="user", caller_context="create-blocker",
                 world_dir=world, skills_dir=skills)
    assert r["would_block"] is True
    assert "precondition_unmet" not in r["reason"]


def test_the_named_form_is_one_the_daemon_skips():
    # The hint is only worth giving if the form it names really bypasses the keyword scan.
    assert is_narrative_defer("defer_reason", "precondition_unmet: the merge turn for one PR") is False
    assert is_narrative_defer("defer_reason", _REASON) is True
