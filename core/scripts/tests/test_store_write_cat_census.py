"""Census test for : the store-write-cat gate's recall.

STORE_WRITE_WRAPPERS (core/scripts/_store_write_cat_predicate.py) is the SSOT the
gate (Layer A) and the audit (Layer C) both read. This test closes the recall gap the
g-115-4790 relay measured: a core/scripts wrapper that posts a value to a non-read
daemon endpoint must be EITHER listed OR pinned in the exempt set with a reason. A
sabotage that drops a listed writer from the list turns this red (mutation proof).

The mechanical predicate here is the SAME shape the census used (write verb + value
surface, first 6000 chars), so the test and the census agree by construction.
"""

import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))

from _store_write_cat_predicate import STORE_WRITE_WRAPPERS  # noqa: E402

# A daemon write verb: rt_call POST/PUT/PATCH/DELETE, curl -X POST/..., requests.post/...
_WRITE_CALL = re.compile(
    r"(rt_call\s+(POST|PUT|PATCH|DELETE)\b"
    r"|curl[^\n]*-X\s*(POST|PUT|PATCH|DELETE)"
    r"|--request\s*(POST|PUT|PATCH|DELETE)"
    r"|requests\.(post|put|patch|delete)\s*\(|"
    r"urlopen\([^)]*method\s*=\s*['\"](POST|PUT|PATCH|DELETE))",
    re.IGNORECASE,
)
# A value/payload surface: the wrapper accepts free text or a file to post.
_VALUE_FLAG = re.compile(
    r"(--value|--value-file|--description|--message|--text|--note|--body|--content"
    r"|--json|--payload|--data|-d\s|--field|--set\b|value-file)",
    re.IGNORECASE,
)

# The six enum/ID writers the 2026-12-19 census matched mechanically but classified
# EXEMPT: their payload is an enum or a numeric, so a stale-payload $(cat FILE) carries
# no free-text value that could land stale in a shared record. Pinned here with the
# reason so a future edit cannot drop them silently (and so the test fails if one of
# them is ever listed without removing it from this set, or vice versa).
EXEMPT_WRITERS = {
    "experience-retire.sh": "payload is id= + reason= (enum reason), no --body-string",
    "pipeline-move.sh": "payload is id= + stage= (enum stage); BODY defaults to '{}'",
    "spark-questions-increment.sh": "BODY machine-built from --field (enum); QUERY is rec_id= + field=",
    "team-state-in-flight.sh": "--query is agent/sid keys; --field is a fixed store path",
    "tree-propagate.sh": "POST /v1/tree/write with node key + numeric confidence",
    "tree-reconcile-capabilities.sh": "POST /v1/tree/write recomputes capability_level from numerics",
}


def _mechanical_writer(path: Path) -> bool:
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:6000]
    except OSError:
        return False
    return bool(_WRITE_CALL.search(head)) and bool(_VALUE_FLAG.search(head))


def _matching_writers():
    return sorted(p.name for p in SCRIPT_DIR.glob("*.sh") if _mechanical_writer(p))


def test_every_mechanical_writer_is_listed_or_exempt():
    """A core/scripts wrapper that posts a value to a non-read daemon endpoint must be
    listed in STORE_WRITE_WRAPPERS OR pinned in EXEMPT_WRITERS with a reason."""
    matching = _matching_writers()
    unaccounted = [n for n in matching if n not in STORE_WRITE_WRAPPERS and n not in EXEMPT_WRITERS]
    assert not unaccounted, (
        f"{len(unaccounted)} mechanical writer(s) are neither listed nor exempted: "
        f"{unaccounted}"
    )


def test_the_eleven_gap_writers_are_now_listed():
    """The 11 free-text writers the census added must be in the list (the fix landed)."""
    gap = [
        "aspirations-complete-intent.sh", "experience-archive-goal.sh",
        "experience-update-fields.sh", "journal-merge.sh", "meta-dead-ends.sh",
        "meta-experiment.sh", "meta-transfer.sh", "skill-evaluate.sh",
        "skill-relations.sh", "strategy-apply.sh", "wm-drain-goals.sh",
    ]
    missing = [n for n in gap if n not in STORE_WRITE_WRAPPERS]
    assert not missing, f"gap writers not listed: {missing}"


def test_exempt_set_is_not_also_listed():
    """An exempt writer must NOT be in the list: the two sets are disjoint by design."""
    both = sorted(set(EXEMPT_WRITERS) & set(STORE_WRITE_WRAPPERS))
    assert not both, f"exempt writers also listed: {both}"


def test_sabotage_dropping_a_listed_writer_turns_it_red():
    """MUTATION PROOF: with a listed writer removed from the list (simulating a recall
    gap), the census test must fail on it. This asserts the test is not a tautology."""
    matching = _matching_writers()
    # Drop one real listed writer from a copy of the list and re-run the census predicate.
    victim = "board-post.sh"
    assert victim in STORE_WRITE_WRAPPERS, "victim must be listed for the proof to hold"
    sabotaged = set(STORE_WRITE_WRAPPERS) - {victim}
    unaccounted = [n for n in matching if n not in sabotaged and n not in EXEMPT_WRITERS]
    assert victim in unaccounted, (
        f"sabotage did not surface: dropping {victim} left no unaccounted writer"
    )


def test_sabotage_on_a_gap_writer_turns_it_red():
    """MUTATION PROOF on a census-added writer: dropping it from the list must surface
    it as unaccounted (the test catches the exact regression the fix closed)."""
    matching = _matching_writers()
    victim = "wm-drain-goals.sh"
    assert victim in STORE_WRITE_WRAPPERS
    sabotaged = set(STORE_WRITE_WRAPPERS) - {victim}
    unaccounted = [n for n in matching if n not in sabotaged and n not in EXEMPT_WRITERS]
    assert victim in unaccounted, (
        f"sabotage did not surface: dropping {victim} left no unaccounted writer"
    )