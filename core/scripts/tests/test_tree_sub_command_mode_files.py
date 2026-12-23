"""/tree decompose, distill, split-overcap, reparent and rename load their bodies on demand.

LLM-reduction item 414 moved each of those five sub-command bodies out of
`.claude/skills/tree/SKILL.md` into `core/config/tree-modes/<sub>.md`, as item 68
did for `/tree maintain`, so a /tree load carries only the body of the
sub-command it runs. The skill keeps each `## Sub-Command:` heading with one
pointer to its file. These tests pin both halves: the skill points at a file
that exists, and that file still holds the body (its heading and the anchors
other checks and tests read there).
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "tree" / "SKILL.md"
MODES = REPO / "core" / "config" / "tree-modes"

# sub-command -> (its heading line, anchors its body must still hold)
MOVED = {
    "decompose": ("## Sub-Command: /tree decompose <key>",
                  ["# 5-8. Atomically convert parent", '"field": "node_type", "value": "interior"']),
    "distill": ("## Sub-Command: /tree distill <key>",
                ["tree-distill-apply.sh", "tree-shape-fork.sh", "COHERENCE GATE", "Do NOT distill"]),
    "split-overcap": ('## Sub-Command: /tree split-overcap <key> --boundaries "{##-heading}|{##-heading}|..."',
                      ["tree-split-verify.py", "# 0. PATH FORK"]),
    "reparent": ("## Sub-Command: /tree reparent <node> <new-parent>",
                 ["tree-update.sh --reparent", "world-move.sh"]),
    "rename": ("## Sub-Command: /tree rename <node> <new-key>",
               ["tree-update.sh --rename", "world-move.sh"]),
}


def _skill_section(heading):
    text = SKILL.read_text(encoding="utf-8")
    start = text.index(heading + "\n")
    end = text.index("\n## ", start + len(heading))
    return text[start:end]


def test_each_heading_in_the_skill_points_at_its_mode_file():
    for sub, (heading, _) in MOVED.items():
        sec = _skill_section(heading)
        assert f"`core/config/tree-modes/{sub}.md`" in sec, f"/tree {sub} lost its pointer"
        assert "Read that file and follow it as if it stood here." in " ".join(sec.split()), sub
        if sub != "rename":  # the mode gate does not list rename
            assert "After Step 0 and the mode gate" in " ".join(sec.split()), f"/tree {sub} skips the mode gate"


def test_the_skill_no_longer_carries_the_moved_bodies():
    for sub, (heading, anchors) in MOVED.items():
        sec = _skill_section(heading)
        for a in anchors:
            assert a not in sec, f"/tree {sub} body text {a!r} is back in the skill"


def test_each_mode_file_holds_the_body_under_its_heading():
    for sub, (heading, anchors) in MOVED.items():
        f = MODES / f"{sub}.md"
        assert f.is_file(), f"{f} is missing: /tree {sub} has no procedure"
        lines = f.read_text(encoding="utf-8").splitlines()
        assert lines[0].startswith(f"<!-- /tree {sub}:") and lines[0].endswith("-->"), sub
        assert lines[2] == heading, f"{sub}.md does not open with the skill's heading"
        body = "\n".join(lines[2:])
        for a in anchors:
            assert a in body, f"{sub}.md lost {a!r}"


def test_distill_shape_fork_header_still_precedes_the_apply_call():
    lines = (MODES / "distill.md").read_text(encoding="utf-8").splitlines()
    fork = [i for i, l in enumerate(lines) if re.match(r"^#\s*1\.6\.\s*SHAPE FORK", l)]
    apply_ = [i for i, l in enumerate(lines) if "bash core/scripts/tree-distill-apply.sh" in l]
    assert len(fork) == 1 and apply_, (fork, apply_)
    assert fork[0] < apply_[0], "the SHAPE FORK must come before the destructive distill call"


def test_every_tree_modes_pointer_in_the_skill_names_a_file_that_exists():
    named = set(re.findall(r"core/config/tree-modes/([a-z-]+)\.md", SKILL.read_text(encoding="utf-8")))
    assert set(MOVED) | {"maintain"} <= named
    for sub in named:
        assert (MODES / f"{sub}.md").is_file(), sub


def test_maintain_mode_file_names_the_files_it_calls_into():
    head = (MODES / "maintain.md").read_text(encoding="utf-8").splitlines()[0]
    assert "(distill, split-overcap, reparent) are the same-named files beside this one" in head
    for sub in ("distill", "split-overcap", "reparent"):
        assert (MODES / f"{sub}.md").is_file(), sub


def test_path_convention_and_durable_markers_load_on_demand():
    # LLM-reduction item 478: the path convention and the durable-marker reference
    # moved verbatim to tree-modes/reference.md; /tree set and the constraint keep a pointer.
    skill = SKILL.read_text(encoding="utf-8")
    sec = _skill_section("## Sub-Command: /tree set <key> <field> <value>")
    assert "read `core/config/tree-modes/reference.md` before setting one" in " ".join(sec.split())
    assert "- Path construction always computed from parent `file` field — never hardcoded" in skill
    ref = (MODES / "reference.md").read_text(encoding="utf-8")
    lines = ref.splitlines()
    assert lines[0].startswith("<!-- /tree reference:") and lines[0].endswith("-->")
    for a in ("## File Path Convention", "Path construction rule:", "### Durable per-node judgment markers",
              "| `saturated_topics` (list of phrases) |", "tree-update.sh --set <key> saturated_topics",
              "(g-115-4703, guard-2437)."):
        assert a in ref, f"reference.md lost {a!r}"
        assert a not in skill, f"{a!r} is back in the skill"
