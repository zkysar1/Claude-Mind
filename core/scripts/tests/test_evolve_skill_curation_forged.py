"""aspirations-evolve Step 9.5 takes forged membership from the script.

`skill-evaluate.sh underperforming` reports `forged` on each record (from
world/forged-skills.yaml), so the curation loop no longer reads the whole
registry once per underperforming skill to decide retire/improve versus a
base-skill alert.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "aspirations-evolve" / "SKILL.md"


def _curation_step():
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("### Skill Curation (Step 9.5")
    end = text.index("# Quality bar tightening", start)
    return text[start:end]


def test_curation_loop_reads_the_forged_flag():
    step = _curation_step()
    assert "skill-evaluate.sh underperforming" in step
    assert "skill-curation-plan.sh" in step
    # the retire/improve versus base decision reads the record's own flag
    plan = (ROOT / "core" / "scripts" / "skill-curation-plan.py").read_text(encoding="utf-8")
    assert 'bool(rec.get("forged"))' in plan


def test_curation_loop_has_no_per_skill_registry_read():
    step = _curation_step()
    assert "world-cat.sh forged-skills.yaml" not in step


def test_both_emitters_set_the_flag():
    cli = (ROOT / "core" / "scripts" / "skill-evaluate.py").read_text(encoding="utf-8")
    daemon = (ROOT / "mind_api" / "src" / "meta" / "skill_evaluate.py").read_text(encoding="utf-8")
    for src in (cli, daemon):
        assert '"forged": name in forged' in src
        assert '"forged-skills.yaml"' in src
