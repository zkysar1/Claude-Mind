"""test_owncloud_class_a_on_demand.py — LLM-reduction item 511.

/reconcile-owncloud-conflicts carried its whole class (a) hand procedure (a1-a6,
the dry-run skeleton, the Protocol caveats, guard-5186) on every load, although
core/scripts/reconcile-tree-wedge.sh already runs it. The procedure moved word for
word to core/config/rationale/owncloud-class-a-fenced-repair.md; the skill keeps
the tells, "Cheapest first", the helper call, what to do with each exit, the pointer
to the file, and the guard-5369 read-back rule, which applies to the helper's own
read-back too.

These tests pin that split, and pin the exit codes and verdicts the skill names to
the helper's own constants so the two cannot drift apart silently.
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "reconcile-owncloud-conflicts" / "SKILL.md"
MOVED_REL = "core/config/rationale/owncloud-class-a-fenced-repair.md"
MOVED = REPO / MOVED_REL
HELPER = REPO / "core" / "scripts" / "reconcile_tree_wedge.py"


def _class_a(body):
    start = body.index("## Class (a) — merge-registered path: the fenced repair")
    end = body.index("## Procedure — class (b)", start)
    return body[start:end]


def _flat(text):
    return " ".join(line.strip() for line in text.splitlines())


def test_skill_calls_the_helper_and_points_at_the_file():
    section = _class_a(SKILL.read_text(encoding="utf-8"))
    flat = _flat(section)
    assert "bash core/scripts/reconcile-tree-wedge.sh --path <node>" in section
    assert "bash core/scripts/reconcile-tree-wedge.sh --path <node> --apply" in section
    assert MOVED_REL in flat
    # The pointer sits after the call whose result sends the model there.
    assert section.index("reconcile-tree-wedge.sh --path <node>") < section.index(MOVED_REL)
    for literal in ("**Exit 0:**", "**Exit 2:**", "**Exit 3:**", "`NO_STORE_OBJECT` (exit 4)",
                    "**Any other exit 4**", "**exit 5**", "or no script:",
                    "`NOT_CLASS_A` is class (b)", "`NOT_OWN_CLOUD`", "`applied: false` wrote nothing"):
        assert literal in flat, literal


def test_skill_keeps_the_rules_that_apply_when_the_helper_runs():
    flat = _flat(_class_a(SKILL.read_text(encoding="utf-8")))
    # guard-5369: the helper's read-back can read pre-write bytes; never re-push on one miss.
    assert "NEVER conclude the push failed from a single negative read** (guard-5369)" in flat
    assert "only a corroborated mismatch licenses another push" in flat
    # archive-before-delete: what --apply does before it overwrites.
    assert "archives the side it overwrites" in flat and "archive-before-delete.md" in flat
    # ADOPT would undo a deliberate carve or rollup.
    assert "a carve or rollup comes back" in flat
    # The tells, the union-route fact and the cheapest-first step stay inline.
    assert "Frozen for reader reconciliation -- no write attempted." in flat
    assert "A fenced `mirror_put` is the one write that bypasses it." in flat
    assert "**Cheapest first.**" in flat


def test_moved_file_holds_the_hand_procedure():
    text = MOVED.read_text(encoding="utf-8")
    for literal in (
        "**a1 — a `---` on ONE side only",
        "**a2 — read the authoritative side and its ETag in ONE call.**",
        "**a3 — name the conflict, then pick the repair.**",
        "**a4 — the abort predicate, over the EXACT payload bytes (guard-1074).**",
        "**a5 — the fenced put.**",
        "**a6 — verify four ways; the write echo proves nothing.**",
        "**The skeleton for a2–a6.**",
        "ALLOWED_STORE_ONLY = set()",
        "be.mirror_put(P, payload, expected_version=etag, local_is_source=(payload == local))",
        "Four things that are not on the `StorageBackend` Protocol",
        "**Before any hand-union, `cmp` the store side against your PRE-EDIT copy**",
        "- **CARVE/ROLLUP** when the store holds sections the payload removed on purpose:",
    ):
        assert literal in text, literal
    assert ".claude/skills/reconcile-owncloud-conflicts/SKILL.md" in text  # names its caller
    assert "guard-5369" in text  # and where the read-back rule lives


def test_skill_no_longer_carries_the_procedure():
    body = SKILL.read_text(encoding="utf-8")
    for literal in ("**a2 — read the authoritative side", "ALLOWED_STORE_ONLY",
                    "**The skeleton for a2–a6.**", "Four things that are not on the `StorageBackend`",
                    "**Before any hand-union, `cmp`"):
        assert literal not in body, literal


def test_named_exits_and_verdicts_match_the_helper():
    src = HELPER.read_text(encoding="utf-8")
    m = re.search(r"^EXIT_OK, EXIT_USAGE, EXIT_NOT_APPLICABLE, EXIT_HAND, EXIT_FAILED = (.+)$", src, re.M)
    assert m and [int(x) for x in m.group(1).split(",")] == [0, 2, 3, 4, 5]
    flat = _flat(_class_a(SKILL.read_text(encoding="utf-8")))
    for verdict in ("IN_SYNC", "ADOPT", "ADOPT_VERSION", "LOCAL_WINS", "UNION",
                    "NOT_CLASS_A", "NOT_OWN_CLOUD", "NO_STORE_OBJECT"):
        assert f'"{verdict}"' in src or f"'{verdict}'" in src, verdict
        assert verdict in flat, verdict
    assert 'verdict="NO_STORE_OBJECT", exit=EXIT_HAND' in src
