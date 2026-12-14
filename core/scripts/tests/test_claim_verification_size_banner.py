"""test_claim_verification_size_banner.py -- the claim banner's read-surface size
counts the verification block (g-353-13715).

Bug shape: the READ-SURFACE banner in aspirations-claim.sh summed description +
progress_note + outcome_note against a byte cap, but the claim response also carries
the goal's whole verification block, and stored waits pile up in it. g-370-09 carried
19 of them in a 39,514-byte block (measured 2026-12-12), so a claim of it handed the
claimer 78,944 bytes of record while the banner, counting the 39,430 bytes of its three
narrative fields, stayed under the 62,500-byte cap and silent.

What this pins:
  * a record shaped like g-370-09's (narrative fields under the cap, a ~39 KB block of
    18 command waits and 1 goal_completed_after) fires READ-SURFACE OVER CAP, prints the
    total that includes the block, names verification in the per-field breakdown and says
    what share of the total the block is;
  * the SAME narrative fields with a small verification block stay under the cap, so the
    fire is the block's doing and not the narrative's;
  * the share hint starts at exactly a quarter of the total, and not below it;
  * a verification block alone can trip the cap, and odd shapes (null, a string, a list,
    a lone surrogate in a wait's text) fail open: the claim banner must never cost a claim;
  * stdout stays empty (it is the goal JSON every caller parses, guard-3189) and the line
    reaches the caller through the REAL claim wrapper;
  * the in-memory mutation control: with the verification term taken out of the total, the
    shaped record no longer fires. No file is ever sabotaged by this test.

Run: py -3 -m pytest core/scripts/tests/test_claim_verification_size_banner.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from test_claim_closed_pipe_effects import GOAL  # noqa: E402  (imported, not copied: a second stub set would drift)
from test_claim_release_history_banner import (  # noqa: E402  (the harness that cuts the REAL snippet out of the script)
    CLAIM_SH, banner, claim, extract_snippet, goal, run_snippet,
)

FIELDS = ("description", "progress_note", "outcome_note")
TERM = "total = sum(sizes.values()) + vsize"
CAP = int(re.search(r"^CAP = (\d+)", extract_snippet(CLAIM_SH.read_text(encoding="utf-8")), re.M).group(1))


def compact_size(obj) -> int:
    """The banner's own measure of a block: compact JSON, UTF-8 bytes."""
    return len(json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8", "replace"))


def wait(i: int) -> dict:
    """One stored wait shaped like the ones  piled up: a command gate (about 2 KB)
    with the long prose a releasing Body writes into its description."""
    return {
        "id": "pc-gate-%02d" % i,
        "type": "command_succeeds",
        "command": "bash core/scripts/probe-gate.sh --gate %02d " % i + "x" * 640,
        "timeout_seconds": 60,
        "cache_ttl_minutes": 30,
        "description": "Wait %02d, stored by a Body that released the goal not due: " % i + "y" * 1330,
    }


def pile(n_waits: int = 18) -> dict:
    """A verification block shaped like 's: outcomes and checks, then the pile."""
    pre = [wait(i) for i in range(n_waits)]
    pre.append({"id": "pc-after-sibling", "type": "goal_completed_after",
                "goal_id": "g-370-12287", "after": "2026-12-01T00:00:00"})
    return {"outcomes": ["o1"], "checks": [], "preconditions": pre}


def narrative(description=18500, progress=19500, outcome=1300) -> dict:
    """The three narrative fields at  measured sizes: 18,527 + 19,564 + 1,339 bytes."""
    return {"description": "d" * description, "progress_note": "p" * progress, "outcome_note": "o" * outcome}


def shaped() -> dict:
    return goal(None, verification=pile(), **narrative())


def narrative_bytes(g: dict) -> int:
    return sum(len((g.get(f) or "").encode("utf-8")) for f in FIELDS)


def test_the_fixture_is_shaped_like_the_record_that_slipped_past():
    g = shaped()
    vsize = compact_size(g["verification"])
    assert 38 * 1024 <= vsize <= 41 * 1024, vsize      # : 39,514 bytes
    assert len(g["verification"]["preconditions"]) == 19
    assert narrative_bytes(g) < CAP                    # all the old banner counted: under the cap
    assert narrative_bytes(g) + vsize >= CAP           # what the claim response actually carried


def test_a_record_shaped_like_g_370_09_fires_the_over_cap_banner():
    g = shaped()
    vsize = compact_size(g["verification"])
    total = narrative_bytes(g) + vsize
    err = banner(g)
    assert "READ-SURFACE OVER CAP" in err
    assert "across description+notes+verification" in err
    head = re.search(r"carries (\d+\.\d) KB across", err)
    assert head and abs(float(head.group(1)) - total / 1024.0) <= 0.05, err      # the total includes the block
    line = re.search(r"description (\d+\.\d) KB \| progress_note (\d+\.\d) KB \| outcome_note (\d+\.\d) KB \| verification (\d+\.\d) KB", err)
    assert line, err
    assert abs(float(line.group(4)) - vsize / 1024.0) <= 0.05, err
    share = re.search(r"verification is (\d+)% of it", err)
    assert share and int(share.group(1)) == round(100.0 * vsize / total), err
    assert "--retire-id" in err                        # the hint names the way out
    assert "Traceback" not in err


def test_the_same_notes_with_a_small_verification_block_stay_under_the_cap():
    """Control: the narrative alone is what the old banner counted, and it is under the cap."""
    g = goal(None, verification={"outcomes": ["o1"], "checks": [], "preconditions": [wait(0)]}, **narrative())
    err = banner(g)
    assert "READ-SURFACE OVER CAP" not in err
    assert "READ THESE BEFORE ANALYSING" in err        # the notes banner still speaks, unchanged
    assert "verification is" not in err


def test_a_goal_with_no_notes_and_a_small_block_stays_silent():
    assert banner(goal(None, verification={"outcomes": ["o1"], "checks": [], "preconditions": []})) == ""


def test_a_verification_block_alone_can_trip_the_cap():
    ver = pile(n_waits=32)
    assert compact_size(ver) >= CAP
    err = banner(goal(None, verification=ver))
    assert "READ-SURFACE OVER CAP" in err
    share = re.search(r"verification is (\d+)% of it", err)
    assert share and int(share.group(1)) >= 95, err


@pytest.mark.parametrize("extra, hinted", [(0, True), (1, False)])
def test_the_share_hint_starts_at_exactly_a_quarter_of_the_total(extra, hinted):
    ver = {"preconditions": [{"id": "pc-x", "type": "command_succeeds", "command": "true", "description": ""}]}
    ver["preconditions"][0]["description"] = "v" * (20000 - compact_size(ver))
    assert compact_size(ver) == 20000
    g = goal(None, verification=ver, description="n" * (3 * 20000 + extra))
    err = banner(g)
    assert "READ-SURFACE OVER CAP" in err              # 80,000 and 80,001 are both over the cap
    assert ("verification is 25% of it" in err) is hinted, err
    assert ("verification is" in err) is hinted, err


def test_a_narrative_heavy_record_over_the_cap_gets_no_share_hint():
    g = goal(None, verification={"outcomes": ["o1"], "checks": [], "preconditions": [wait(0)]},
             **narrative(description=70000, progress=0, outcome=0))
    err = banner(g)
    assert "READ-SURFACE OVER CAP" in err
    assert "verification is" not in err


@pytest.mark.parametrize("junk", [None, "oops", ["x", 7], {"preconditions": "x"}, 0, False])
def test_an_odd_verification_shape_fails_open(junk):
    err = banner(goal(None, verification=junk, progress_note="prior work"))
    assert "READ THESE BEFORE ANALYSING" in err
    assert "Traceback" not in err and "READ-SURFACE OVER CAP" not in err


def test_a_lone_surrogate_in_a_wait_does_not_cost_the_banner():
    g = goal(None, verification={"outcomes": ["bad \ud800 text"]}, progress_note="prior work")
    err = banner(g)
    assert "READ THESE BEFORE ANALYSING" in err and "Traceback" not in err


def test_sabotage_is_detected():
    """In-memory mutation control: the assertions above must be able to go red."""
    text = CLAIM_SH.read_text(encoding="utf-8")
    assert text.count(TERM) == 1
    broken = text.replace(TERM, "total = sum(sizes.values())", 1)
    assert broken != text
    _, err = run_snippet(extract_snippet(broken), shaped())
    assert "READ-SURFACE OVER CAP" not in err           # the old banner was blind to the pile
    assert "READ THESE BEFORE ANALYSING" in err         # and said only this
    _, err = run_snippet(extract_snippet(text), shaped())
    assert "READ-SURFACE OVER CAP" in err               # same record, the shipped text


class TestThroughTheRealClaim:
    """The whole wrapper: the banner runs inside _post_claim_effects, its output is
    captured, and _claim_emit prints it on stderr after the goal JSON on stdout."""

    def test_the_shaped_record_prints_the_over_cap_banner_and_stdout_stays_the_goal_json(self, tmp_path):
        record = {k: v for k, v in shaped().items() if k in FIELDS + ("verification",)}
        proc, _logs = claim(tmp_path, record)
        assert proc.returncode == 0, proc.stderr
        assert "READ-SURFACE OVER CAP" in proc.stderr
        assert re.search(r"verification \d+\.\d KB", proc.stderr), proc.stderr
        goal_out = json.loads(proc.stdout)
        assert (goal_out["id"], goal_out["claimed_by"]) == (GOAL, "alpha")
        assert "READ-SURFACE" not in proc.stdout

    def test_the_wrapper_without_the_verification_term_stays_under_the_cap(self, tmp_path):
        """Sensitivity: same record, same harness, only the term differs."""
        record = {k: v for k, v in shaped().items() if k in FIELDS + ("verification",)}
        text = CLAIM_SH.read_text(encoding="utf-8").replace(TERM, "total = sum(sizes.values())", 1)
        proc, _logs = claim(tmp_path, record, text=text)
        assert proc.returncode == 0, proc.stderr
        assert "READ-SURFACE OVER CAP" not in proc.stderr
        assert "READ THESE BEFORE ANALYSING" in proc.stderr
        assert json.loads(proc.stdout)["id"] == GOAL
