"""test_experience_reconcile_respond_template.py -- the interaction-note template of the
respond skill must be registrable by the relay lane.

respond Sub-step 7.5c writes an `exp-interaction-*.md` note and then indexes it with
experience-add.sh. On a box that does not hold the runner claim of the agent the index
call answers `no_claim`, so the FILE is all that travels: the claim holder registers it
from its front matter, once, at its next integrate (core/config/conventions/experience.md,
"Registering a Relayed Record").

Until 2026-12-17 the front matter of the template carried type, date and agent_state, and
no category. It has no goal_id line either, so both category
sources of the reconciler (front matter, goal index) were empty and the lane deferred the
note as `category unrecoverable`. It never examines a deferred arrival again. Measured
that day at origin/main bef1053fae: three `exp-interaction-*.md` files in the fleet
(alpha 2, bravo 1), none indexed, and no user_interaction row in any live index.

The producer is prose in a SKILL.md and the consumer is experience-reconcile.py, so nothing
else holds the two together: this test reads the template out of the skill file and runs
it through the real code path of reconcile_agent.
"""
from __future__ import annotations

import importlib.util
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "respond" / "SKILL.md"

_SPEC = importlib.util.spec_from_file_location(
    "experience_reconcile",
    Path(__file__).resolve().parents[1] / "experience-reconcile.py",
)
reconcile = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reconcile)

SECTION = "### Sub-step 7.5c"
FILLS = {
    "{today}": "2026-01-02",
    "{RUNNING|IDLE}": "IDLE",
    "{relevant category}": "framework-architecture",
    "{brief topic}": "a fixture topic",
}


def _section() -> str:
    text = SKILL.read_text(encoding="utf-8")
    start = text.index(SECTION)
    return text[start:text.index("### Sub-step", start + len(SECTION))]


def _template() -> str:
    """The markdown block of Sub-step 7.5c, dedented, as the skill prints it."""
    section = _section()
    body_start = section.index("\n", section.index("```markdown")) + 1
    return textwrap.dedent(section[body_start:section.index("```", body_start)])


def _filled() -> str:
    md = _template()
    for placeholder, value in FILLS.items():
        md = md.replace(placeholder, value)
    return md


def _reconcile_one(tmp_path, monkeypatch, md: str) -> dict:
    """One orphan note in a throwaway agent dir, through reconcile_agent (dry run)."""
    agent_dir = tmp_path / "agents" / "testagent"
    (agent_dir / "experience").mkdir(parents=True)
    (agent_dir / "experience.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "experience" / "exp-interaction-2026-01-02-fixture.md").write_text(
        md, encoding="utf-8")
    monkeypatch.setattr(reconcile, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(reconcile, "_agent_dir", lambda name: agent_dir)
    monkeypatch.setattr(reconcile, "load_goal_index", lambda: {})
    return reconcile.reconcile_agent("testagent", apply=False)["actions"]


def test_the_template_is_found_and_is_a_user_interaction_note():
    fm, _body = reconcile.parse_front_matter(_template())
    assert fm.get("type") == "user_interaction", "the 7.5c template was not found"


def test_the_front_matter_carries_the_category_of_the_index_json():
    """The file and the index row must name one category: the line the lane reads."""
    fm, _body = reconcile.parse_front_matter(_template())
    assert fm.get("category"), "no category line in the 7.5c front matter"
    assert '"category": "%s"' % fm["category"] in _section()


def test_a_note_written_from_the_template_is_registered_by_the_lane(tmp_path, monkeypatch):
    actions = _reconcile_one(tmp_path, monkeypatch, _filled())
    assert actions["jsonl_records_backfilled"] == 1
    assert actions["deferred"] == 0


def test_the_same_note_without_its_category_line_is_deferred(tmp_path, monkeypatch):
    """Negative control and the reason the line exists: the note the template produced
    before 2026-12-17."""
    md = "\n".join(ln for ln in _filled().splitlines() if not ln.startswith("category:")) + "\n"
    fm, _body = reconcile.parse_front_matter(md)
    assert fm.get("type") == "user_interaction" and not fm.get("category")
    actions = _reconcile_one(tmp_path, monkeypatch, md)
    assert actions["jsonl_records_backfilled"] == 0
    assert actions["deferred"] == 1
