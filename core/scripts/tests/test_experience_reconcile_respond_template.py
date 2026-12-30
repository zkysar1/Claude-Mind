"""test_experience_reconcile_respond_template.py -- the interaction-note template of the
respond skill must be registrable by the relay lane.

respond Sub-step 7.5c writes an `exp-interaction-*.md` note and then indexes it with
experience-add.sh. On a box that does not hold the runner claim of the agent the index
call answers `no_claim` and relays the record to the claim holder. A note that reaches the
holder as a FILE through git is registered from its front matter instead, once, at its next
integrate (core/config/conventions/experience.md, "Registering a Relayed Record"), and this
module tests that lane.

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
import io
import shlex
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
# Sub-step 7.5c lives in the on-demand digest that respond/SKILL.md Step 7.5 loads.
SKILL = REPO / "core" / "config" / "respond-interaction-learning-digest.md"

_SPEC = importlib.util.spec_from_file_location(
    "experience_reconcile",
    Path(__file__).resolve().parents[1] / "experience-reconcile.py",
)
reconcile = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reconcile)

# Since LLM-reduction item 337 the sub-step makes one experience-record.sh call: the script
# writes the front matter (type and category among it) above the body the skill prints in a
# heredoc. So the note the lane receives is what that script writes from the skill's call.
_RSPEC = importlib.util.spec_from_file_location(
    "experience_record",
    Path(__file__).resolve().parents[1] / "experience-record.py",
)
record = importlib.util.module_from_spec(_RSPEC)
_RSPEC.loader.exec_module(record)

SECTION = "### Sub-step 7.5c"
FILLS = {
    "{brief topic}": "a fixture topic",
    "{relevant category}": "framework-architecture",
    "{what was learned}": "a fixture lesson",
    "{nodes consulted in Step 4}": "node-a",
}


def _section() -> str:
    text = SKILL.read_text(encoding="utf-8")
    start = text.index(SECTION)
    return text[start:text.index("### Sub-step", start + len(SECTION))]


def _call_and_body() -> tuple[list, str]:
    """The experience-record.sh argv and the heredoc body of Sub-step 7.5c, filled."""
    section = _section()
    for placeholder, value in FILLS.items():
        section = section.replace(placeholder, value)
    block = section[section.index("```bash") + len("```bash"):]
    block = block[:block.index("```")]
    head, _, rest = block.partition("<<'EXP'\n")
    body = rest[:rest.index("\nEXP")]
    argv = shlex.split(head.replace("\\\n", " "))
    assert " ".join(argv[:2]) == "bash core/scripts/experience-record.sh", argv
    return argv[2:], body


def _flag(argv, name):
    return argv[argv.index(name) + 1]


def _write_note(tmp_path) -> Path:
    """Run the skill's call through experience-record (the add answers no_claim, so only
    the .md is left, as on a box without the runner claim) and return the note."""
    agent_dir = tmp_path / "agents" / "testagent"
    agent_dir.mkdir(parents=True)
    (agent_dir / "experience.jsonl").write_text("", encoding="utf-8")
    argv, body = _call_and_body()

    def run(script, args, stdin=None):
        assert script == "experience-add.sh"
        return 1, "", "no_claim: this box does not hold the live runner claim"

    rc = record.main(argv, run=run, stdin=io.StringIO(body),
                     now=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
                     agent_dir=agent_dir, project_root=tmp_path)
    assert rc == 4
    (note,) = (agent_dir / "experience").glob("exp-interaction-*.md")
    return note


def _reconcile(tmp_path, monkeypatch) -> dict:
    agent_dir = tmp_path / "agents" / "testagent"
    monkeypatch.setattr(reconcile, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(reconcile, "_agent_dir", lambda name: agent_dir)
    monkeypatch.setattr(reconcile, "load_goal_index", lambda: {})
    return reconcile.reconcile_agent("testagent", apply=False)["actions"]


def test_the_sub_step_calls_the_writer_as_a_user_interaction_with_a_category():
    argv, _body = _call_and_body()
    assert _flag(argv, "--type") == "user_interaction", "the 7.5c call was not found"
    assert _flag(argv, "--category") == "framework-architecture"


def test_the_note_front_matter_carries_type_and_category(tmp_path, capsys):
    fm, _body = reconcile.parse_front_matter(_write_note(tmp_path).read_text(encoding="utf-8"))
    assert fm.get("type") == "user_interaction"
    assert fm.get("category") == "framework-architecture"


def test_a_note_written_from_the_template_is_registered_by_the_lane(tmp_path, monkeypatch, capsys):
    _write_note(tmp_path)
    actions = _reconcile(tmp_path, monkeypatch)
    assert actions["jsonl_records_backfilled"] == 1
    assert actions["deferred"] == 0


def test_the_same_note_without_its_category_line_is_deferred(tmp_path, monkeypatch, capsys):
    """Negative control and the reason the line exists: the note the template produced
    before 2026-12-17."""
    note = _write_note(tmp_path)
    md = "\n".join(ln for ln in note.read_text(encoding="utf-8").splitlines()
                   if not ln.startswith("category:")) + "\n"
    note.write_text(md, encoding="utf-8")
    fm, _body = reconcile.parse_front_matter(md)
    assert fm.get("type") == "user_interaction" and not fm.get("category")
    actions = _reconcile(tmp_path, monkeypatch)
    assert actions["jsonl_records_backfilled"] == 0
    assert actions["deferred"] == 1
