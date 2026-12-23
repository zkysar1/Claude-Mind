"""The worker-loop skill's rare branches live in a convention file one `Read:` step away ().

The skill keeps each branch's CONDITION and replaces its body with a `Read:` step naming a section of
core/config/conventions/worker-loop-rare-branches.md. A worker model runs a `Read:` step but ignores a
prose pointer, so these tests pin the steps themselves: each branch still reads its section, each
named section exists, no section is orphaned, a branch that ends the turn says so at its call site
(guard-153), and no moved text is left behind as a second copy.
"""
import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = SCRIPTS.parent.parent
RARE = "core/config/conventions/worker-loop-rare-branches.md"
SKILL = (ROOT / ".claude" / "skills" / "worker-loop" / "SKILL.md").read_text(encoding="utf-8")
CONV = (ROOT / RARE).read_text(encoding="utf-8")
READ_STEP = re.compile(r'Read: ' + re.escape(RARE) + r'\s+# run its (?:"(?P<quoted>[^"]+)" section|(?P<bare>THE PARK SEQUENCE))')

# (phase anchor, next phase anchor, the branch condition, the section it reads)
BRANCHES = (
    ("# THE PREAMBLE", "# Phase -0.5 ", "IF the last line carries escalation=yes:", "Merge escalation"),
    ("# THE PREAMBLE", "# Phase -0.5 ", "IF PARK:", "THE PARK SEQUENCE"),
    ("# THE PREAMBLE", "# Phase -0.5 ", "IF MANUAL:", "The preamble by hand"),
    ("# Phase 1 — SELECT", "# Phase 2 ", "IF no goal: PARK AWAITING SUPPLY", "Park awaiting supply"),
    ("# Phase 3.4 ", "# CAPTURE LANES", "IF rc 0 (NOT YOURS ANY MORE", "Claim lost mid-unit"),
    ("# Phase 3.65 ", "# Phase 3.66 ", "IF it did:", "Hypothesis-evidence capture"),
)


def _read_steps():
    """(line index, section name) for every Read step of the convention in the skill."""
    out = []
    for i, ln in enumerate(SKILL.splitlines()):
        m = READ_STEP.search(ln)
        if m:
            out.append((i, m.group("quoted") or m.group("bare")))
        else:
            assert RARE not in ln, f"a line names the convention but is not a Read step: {ln!r}"
    return out


def _sections():
    return [h[3:].split(" (")[0] for h in CONV.splitlines() if h.startswith("## ")]


def test_every_read_step_names_a_section_that_exists():
    steps = _read_steps()
    assert len(steps) == len(BRANCHES), steps
    for _, name in steps:
        assert name in _sections(), f"the skill reads a section the convention does not have: {name!r}"


def test_each_rare_branch_reads_its_section_inside_its_own_phase():
    for start, end, condition, name in BRANCHES:
        lo, hi = SKILL.find(start), SKILL.find(end)
        assert -1 < lo < hi, (start, end)
        phase = SKILL[lo:hi]
        cond_at = phase.find(condition)
        assert cond_at > -1, f"{start!r} lost its branch condition {condition!r}"
        step = [ln for ln in phase[cond_at:].splitlines() if READ_STEP.search(ln)]
        assert step and (READ_STEP.search(step[0]).group("quoted") or "THE PARK SEQUENCE") == name, (
            f"{start!r}: the branch no longer reads its {name!r} section")


def test_every_section_is_reached_by_a_read_step():
    named = {name for _, name in _read_steps()}
    for section in _sections():
        assert section in named, f"no Read step reaches the convention's {section!r} section"


def test_the_park_branches_return_at_their_call_sites():
    """guard-153: an extracted branch that ends the turn must say so where it is called, or the
    model runs on into the next phase after the yield."""
    lines = SKILL.splitlines()
    for i, name in _read_steps():
        if name in ("THE PARK SEQUENCE", "Park awaiting supply"):
            nxt = lines[i + 1].strip()
            assert nxt.startswith("RETURN:") and "ENDS THE TURN" in nxt, (name, nxt)


def test_the_park_prompt_has_one_home_and_it_is_the_skill():
    """A parked Body re-arms the prompt on every re-entry, so it stays in the skill; the moved
    sequence points back at it rather than carrying a second copy that could drift."""
    assert SKILL.count('THE PARK PROMPT: "Parked worker Body: re-enter') == 1
    assert "Parked worker Body" not in CONV
    assert "ScheduleWakeup(prompt=<THE PARK PROMPT, in the skill's Phase 0.5>," in CONV


def test_the_dirty_defer_branch_splits_shared_store_paths_from_clear_leftovers():
    """: worker-own-merge.sh clear-leftovers REFUSES the whole call on any
    agents/* or .mind-data/* path (_is_shared_store_path: 'escalate it, never clear it')
    and clears NOTHING, so the dirty-defer branch must route shared-store leftovers to
    the pathspec-limited commit remedy (msg-20261212-185724-zeta-1586 route) and scope
    clear-leftovers to non-store paths only."""
    lines = CONV.splitlines()
    start = next(i for i, ln in enumerate(lines) if "Split it by class" in ln)
    end = next(i for i, ln in enumerate(lines) if i > start and ln.strip().startswith("IF not resolved above"))
    block = "\n".join(lines[start:end])
    assert "SHARED STORES" in block, block
    # The shared-store route: commit exactly those paths, then start again.
    assert "commit exactly those paths, then run start again" in block, block
    # clear-leftovers is scoped to non-store paths, not "those paths" wholesale.
    assert "clear-leftovers <those non-store paths>" in block, block
    # The old all-paths instruction is gone (mutation: reverting to it reddens this).
    assert "clear-leftovers <those paths>" not in block, block


def test_the_start_step_names_the_dirty_overlap_precondition_and_its_remedy_by_path_class():
    """: worker-own-merge.sh start refuses (rc=1) while an edit or an untracked file sits on a path the
    incoming range changes, and under a conflict streak nothing else clears it. The start step of the Merge
    escalation must name that precondition and the remedy by path class, not route every rc=1 refusal other than
    tree-lock to a board post."""
    lines = CONV.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip() == "Bash: bash core/scripts/worker-own-merge.sh start")
    end = next(i for i, ln in enumerate(lines) if i > start and ln.strip().startswith("# rc=2 RESOLVE"))
    block = "\n".join(lines[start:end])
    # The refusal as start prints it, so a reader can match what they saw.
    assert "uncommitted local changes overlap" in block, block
    # The precondition, and why nothing else clears the paths under a streak.
    assert "dirty-tree overlap" in block and "start needs those paths clean" in block, block
    # The remedy by path class, the split the dirty-defer branch makes.
    assert "pathspec-limited" in block and "self-heal subject" in block, block
    assert "no driver wired" in block and "never committed or cleared" in block, block
    assert "clear-leftovers" in block, block


def test_no_moved_text_is_left_behind_in_the_skill():
    for moved in ("worker-own-merge.sh start", "body-manifest.py park --sid", "rejoin-wait",
                  "--path worker-body-parked", "--path worker-park-expired",
                  'touch "agents/$MIND_AGENT/sessions/$MIND_SID/body-closing"', "wm-append.sh hyp_capture",
                  "park --supply-gap"):
        assert moved not in SKILL, f"a copy of moved text is still in the skill: {moved!r}"
        assert CONV.count(moved) == 1, f"the convention should carry {moved!r} exactly once"
