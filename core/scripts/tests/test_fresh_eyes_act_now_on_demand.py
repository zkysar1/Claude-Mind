"""The fresh-eyes act_now branch loads on demand (LLM-reduction item 552).

fresh-eyes-review and fresh-eyes-program Phase 5.5 each carried the act_now
branch text (the Self or Program edit, the evolution-complete.sh finalize and,
for the program, the not-implemented pre-ack note) on every load, though
self-assess-and-decide.sh rarely returns act_now. The text moved word for word
to core/config/fresh-eyes-act-now.md; each skill keeps a one-bullet pointer
that names its section, its --latest-stub target and guard-4140. The other
branches and the paragraphs around them stay in the skills.

Each section of the reference file is pinned whole against the text the merge of
PR 791 (4d3db44458) removed from the skills, so deleting or rewording any moved
line turns a test red (a peer reviewer's note: phrase checks stayed green when a
moved line was deleted).
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
REF = ROOT / "core" / "config" / "fresh-eyes-act-now.md"
REVIEW = ROOT / ".claude" / "skills" / "fresh-eyes-review" / "SKILL.md"
PROGRAM = ROOT / ".claude" / "skills" / "fresh-eyes-program" / "SKILL.md"

# The "-" lines of `git diff 4d3db44458^1 4d3db44458 -- .claude/skills/`, block by block.
MOVED_REVIEW_ACT_NOW = """\
- **`act_now`** — apply the Self edit inline via the existing autonomous
  edit path (Edit tool on `agents/<agent>/self.md`). The Phase 2 hooks
  (`evolution-prepare.sh` → `evolution-record.sh`) write a stub;
  invoke `bash core/scripts/evolution-complete.sh --latest-stub
  agent_self --reasoning "<≥80-char rationale citing fresh-eyes briefing
  signals + Phase 3 evidence>" --signal-source fresh-eyes-review
  --signal-evidence '[{"type":"fresh-eyes-review","id":"<briefing-id>"}]'` to
  finalize (a material change exits 6 without one evidence element). The
  finalize itself posts the decisions-board entry and, for a material Self
  edit, emails the owner (`guard-380`): never hand-post (`guard-4140`)."""
MOVED_PROGRAM_PARAGRAPH = """\
For fresh-eyes-program, an `act_now` decision applies the `world/program.md`
edit inline and it finalizes IMMEDIATELY (status=final), then posts a
`program-change` entry to the `decisions` board for POST-HOC partner review —
the guard-380 "notify after, revert if wrong" model. Partners read the
decisions-board post during `/prime` Phase 2 and revert via git if they
disagree. NOTE: the cross-agent *pre-ack* flow documented in
world/conventions/self-program-evolution.md Phase 6 (propose → partners
ack/reject → finalize) is **DESIGNED BUT NOT IMPLEMENTED** (g-115-1619 verified
2026-06-23: `program-change-propose.py` + `program-ack-sweep.py` were never
built). Do NOT assume an `act_now` Program edit sits in `awaiting_acks` — it is
live the moment `evolution-complete.sh` finalizes it. The LLM applies the Edit;
`evolution-complete.sh` finalizes it AND posts the `program-change` entry to the
decisions board itself. Do NOT post it by hand: a second post duplicates the
entry partners review (guard-4140). Read the decisions board and confirm the
entry is there instead. (Corrected 2026-12-19: this said the script does not post.)"""
MOVED_PROGRAM_ACT_NOW = """\
- **`act_now`** — apply the Program edit inline via Edit on
  `world/program.md`. The Phase 2 hooks
  (`evolution-prepare.sh` → `evolution-record.sh`) capture as a
  program-evolution stub; invoke `bash
  core/scripts/evolution-complete.sh --latest-stub program --reasoning
  "<≥80-char rationale citing fresh-eyes-program briefing signals + Phase
  3 evidence>" --signal-source fresh-eyes-program` to finalize. For
  material classification, `evolution-complete.py` finalizes the edit
  immediately and posts a `program-change` entry to the `decisions` board
  for post-hoc partner review (guard-380 model). The D2 cross-agent pre-ack
  flow (`program-change-propose.py` → `awaiting_acks` → `program-ack-sweep.py`)
  is **NOT IMPLEMENTED** (g-115-1619) — the edit is live on finalize, not
  pending ack."""


def _phase55(path):
    return path.read_text(encoding="utf-8").split("## Phase 5.5")[1].split("## Phase 5.6")[0]


def _section(name):
    ref = REF.read_text(encoding="utf-8")
    return ref.split(f"## {name}\n", 1)[1].split("\n## ", 1)[0]


def test_reference_file_header_names_both_callers():
    first = REF.read_text(encoding="utf-8").splitlines()[0]
    assert first.startswith("<!-- fresh-eyes act_now branch:") and first.endswith("-->")
    assert "fresh-eyes-review/SKILL.md" in first and "fresh-eyes-program/SKILL.md" in first


def test_review_act_now_points_to_its_section():
    phase = _phase55(REVIEW)
    flat = " ".join(phase.split())
    assert "- **`act_now`** (rare) — Read `core/config/fresh-eyes-act-now.md` § fresh-eyes-review" in flat
    assert "--latest-stub agent_self" in flat and "guard-4140" in flat
    moved = ('--signal-evidence \'[{"type":"fresh-eyes-review","id":"<briefing-id>"}]\'',
             "(a material change exits 6 without one evidence element)",
             "Edit tool on `agents/<agent>/self.md`")
    assert _section("fresh-eyes-review").strip("\n") == MOVED_REVIEW_ACT_NOW
    for m in moved:
        assert m not in flat, f"{m!r} is back in fresh-eyes-review Phase 5.5"
    for kept in ("- **`act_later`**", "escalation-target.sh", "- **`no_change`**", "program.do",
                 "ALWAYS log the decision"):
        assert kept in phase, kept


def test_program_act_now_points_to_its_section():
    phase = _phase55(PROGRAM)
    flat = " ".join(phase.split())
    assert "- **`act_now`** (rare) — Read `core/config/fresh-eyes-act-now.md` § fresh-eyes-program" in flat
    assert "--latest-stub program" in flat and "guard-4140" in flat
    moved = ("**DESIGNED BUT NOT IMPLEMENTED**", "(Corrected 2026-12-19: this said the script does not post.)",
             "--signal-source fresh-eyes-program` to finalize",
             "is **NOT IMPLEMENTED** (g-115-1619) — the edit is live on finalize, not pending ack.")
    assert _section("fresh-eyes-program").strip("\n") == MOVED_PROGRAM_PARAGRAPH + "\n\n" + MOVED_PROGRAM_ACT_NOW
    for m in moved:
        assert m not in flat, f"{m!r} is back in fresh-eyes-program Phase 5.5"
    assert "No escalation to the user — the agent decides and proceeds autonomously." in flat
    for kept in ("- **`act_later`**", "escalation-target.sh", "- **`no_change`**", "program.do",
                 "ALWAYS log the decision"):
        assert kept in phase, kept
