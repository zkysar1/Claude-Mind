"""aspirations-spark reads its lesson-creation templates on demand (LLM-reduction item 413).

Phase 6.5's four creation bodies (the reasoning bank and guardrail field templates,
the extraction prompts, the poignancy rubric and the journal lines) moved word for
word to core/config/spark-lesson-digest.md, read only when a lesson is being
written. Everything that decides WHETHER a lesson is written stays in the skill:
both IF gates, the gotcha signal list, the PLACEMENT CHECK, every dedup probe and
the strengthen and retire branches. This pins both halves: the gates and probes
stay inline and each pointer sits after its probe, and the moved literals live in
the digest and not in the always-loaded skill. A pointer naming a section the
digest lacks fails here, so the pointer cannot rot silently.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / ".claude" / "skills" / "aspirations-spark" / "SKILL.md"
DIGEST_REL = "core/config/spark-lesson-digest.md"
DIGEST = ROOT / DIGEST_REL
POINTER = re.compile(r"Read " + re.escape(DIGEST_REL) + r" § (.+?) and follow it\.")
SECTION = re.compile(r"^## § (.+)$", re.M)

RB_GATE = "IF goal outcome revealed a reusable reasoning pattern"
GUARD_GATE = "IF goal outcome revealed a safety hazard"
GOTCHA_HEAD = "# ── Operational Gotcha Auto-Detection (MANDATORY)"
GOTCHA_GATE = "IF any gotcha signal detected in execution context:"
FORGE_HEAD = "# Forge awareness:"


def skill_text():
    return SKILL.read_text(encoding="utf-8")


def digest_text():
    return DIGEST.read_text(encoding="utf-8")


def missing_sections(skill, digest):
    """Sections the skill's pointers name that the digest does not carry."""
    have = set(SECTION.findall(digest))
    return sorted(set(POINTER.findall(skill)) - have)


def test_every_pointer_names_a_section_the_digest_carries_once():
    skill, digest = skill_text(), digest_text()
    named = POINTER.findall(skill)
    assert named == ["reasoning-bank", "guardrail", "gotcha guardrail", "gotcha reasoning-bank"], named
    sections = SECTION.findall(digest)
    assert sorted(sections) == sorted(named), sections
    assert len(sections) == len(set(sections)), "a digest section is doubled"
    assert missing_sections(skill, digest) == []


def test_each_section_names_every_field_its_writer_requires():
    """The writers refuse a record that lacks one of these; the script sets id itself."""
    registry = (ROOT / "mind_api" / "src" / "store_registry.py").read_text(encoding="utf-8")
    need = {name: set(re.findall(r'"(\w+)"', re.search(name + r" = \{([^}]*)\}", registry).group(1))) - {"id"}
            for name in ("RB_REQUIRED_FIELDS", "GUARD_REQUIRED_FIELDS")}
    assert "applies_to" in need["RB_REQUIRED_FIELDS"] and "source" in need["GUARD_REQUIRED_FIELDS"]
    parts = SECTION.split(digest_text())
    for name, body in zip(parts[1::2], parts[2::2]):
        fields = need["GUARD_REQUIRED_FIELDS" if name.endswith("guardrail") else "RB_REQUIRED_FIELDS"]
        assert [f for f in sorted(fields) if not re.search(r"(?m)^\s*%s:" % f, body)] == [], name


def test_a_superseding_lesson_is_written_before_the_old_one_is_retired():
    """Retiring first loses both when the digest cannot be read."""
    skill = skill_text()
    for kind in ("entry", "guardrail"):
        assert re.search(r"Create the new %s first \(supersedes old\)\.\n +Retire old:" % kind, skill), kind


def test_missing_section_check_can_fail():
    """Positive control: a pointer to a section the digest lacks is reported."""
    skill = "        Create it: Read %s § no-such-section and follow it.\n" % DIGEST_REL
    assert missing_sections(skill, "## § reasoning-bank\n") == ["no-such-section"]


def test_gates_probes_and_branches_stay_inline_and_each_pointer_follows_its_probe():
    skill = skill_text()
    rb, guard = skill.index(RB_GATE), skill.index(GUARD_GATE)
    gotcha, forge = skill.index(GOTCHA_HEAD), skill.index(FORGE_HEAD)
    assert rb < guard < gotcha < forge
    assert "PLACEMENT CHECK (before creating ANY guardrail or rb entry below)" in skill[:rb]
    blocks = {"reasoning-bank": skill[rb:guard], "guardrail": skill[guard:gotcha]}
    gotcha_block = skill[gotcha:forge]
    for token in ("error_then_fix", "explicit_gotcha", "environment_issue", GOTCHA_GATE,
                  "IF lesson matches prescriptive pattern", "guardrails-increment.sh",
                  "reasoning-bank-increment.sh"):
        assert token in gotcha_block, f"the gotcha block lost {token}"
    assert gotcha_block.count("lesson-dedup-probe.sh") == 2
    for name, block in blocks.items():
        assert block.count("lesson-dedup-probe.sh") == 1, name
        assert "Strengthen existing:" in block and "Retire old:" in block, name
        ptr = block.index("§ %s and follow it." % name)
        assert ptr > block.index("lesson-dedup-probe.sh"), f"the {name} pointer precedes its probe"
        assert ptr > block.index("Retire old:"), f"the {name} pointer precedes the retire branch"
    for name in ("gotcha guardrail", "gotcha reasoning-bank"):
        ptr = gotcha_block.index("§ %s and follow it." % name)
        assert ptr > gotcha_block.index(GOTCHA_GATE), name


def test_moved_literals_live_in_the_digest_and_not_in_the_skill():
    skill, digest = skill_text(), digest_text()
    for token in ("EXTRACT-VALIDATED-STRATEGIES", "EXTRACT-COUNTERFACTUAL-PITFALLS",
                  "poignancy", "source_reflection_id", "Immediate learning: created",
                  "Immediate guardrail: created", "OPS GOTCHA (guardrail)",
                  "OPS GOTCHA (reasoning bank)", '"ops-gotcha"'):
        assert token in digest, f"the lesson digest lost {token}"
        assert token not in skill, f"{token} is back in spark's always-loaded text"
    # both creation templates still carry source_reflection_id (checklist items 24-25)
    for name in ("reasoning-bank", "guardrail"):
        body = digest[digest.index("## § %s\n" % name):]
        body = body[: body.index("\n## ", 1)] if "\n## " in body[1:] else body
        assert "source_reflection_id" in body, name
