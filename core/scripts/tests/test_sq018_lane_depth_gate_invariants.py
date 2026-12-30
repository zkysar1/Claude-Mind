"""Pin the sq-018 lane-depth gate invariants in aspirations-spark/SKILL.md.

WHY THIS FILE EXISTS
--------------------
g-115-3936 (commits 4791b0dbf, 68e51d4a6) shipped six behavioural fixes to the
sq-018 handler's lane-depth gate. Every one was proven by hand against the live
asp-115 queue. None was pinned, so any later edit to that SKILL.md could revert
them silently.

That is not a hypothetical. The four original defects survived SIX drain rounds
across four agents precisely because nothing in the suite could fail on them.
Same shape as g-318-85: a gate improvement disarmed its own downstream consumer
and the suite could not notice.

ROUTING: sq-018 step 2.1's Q2 sent this here rather than to /verify-learning.
Measured 2026-07-31 — zero test files referenced the lane-depth gate, but eight
referenced aspirations-spark, and test_pending_phase_6_spark_sentinel.py already
asserts on SKILL.md body text. So core/scripts/tests/ owns SKILL.md-text
invariants in this family. A grep-based check would also be strictly weaker: the
load-bearing invariant (c) is a NEGATIVE assertion, which a grep cannot express.

MUTATION SENSITIVITY IS THE POINT, NOT PRESENCE
-----------------------------------------------
A test that passes on both the fixed and the broken text is worthless here — it
is exactly the failure mode of the six silent rounds. So every predicate below
is a pure function tested TWICE: once against the live SKILL.md (must hold) and
once against `PRE_FIX_REGION`, an inline fixture carrying the defective forms
(must be rejected). If someone weakens a predicate into a tautology, its
rejection test fails. The fixture is inline rather than read from git history so
the guarantee survives a shallow clone.

Source: g-115-3936 spark, sq-018 step 2.1 routing. Related: g-115-3790 (defect
(b), closed by the same commit), rb-5977, guard-1802.

MOVED TO A SCRIPT (LLM-reduction item 319): the census, the route and the drain append
left the handler for core/scripts/sq018-lane.py. The invariants that were code literals
inside Markdown (the counter, the recency window, the per-world read) are now pinned by
BEHAVIOUR against that script's functions, with the pre-fix forms kept as negative goal
fixtures: a predicate reverted to its defective form changes a route, which these tests
see whatever the wording. The handler keeps its branch heads, the date-stamped signal and
the route order, and those stay text-pinned here.
"""

import datetime as dt
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

from _bash_helpers import BASH

TESTS_DIR = Path(__file__).resolve().parent          # core/scripts/tests
CORE_SCRIPTS = TESTS_DIR.parent                      # core/scripts
PROJECT_ROOT = CORE_SCRIPTS.parent.parent            # core/scripts -> core -> repo root
# The sq-018 handler moved out of aspirations-spark/SKILL.md into its own file,
# read only when sq-018 fires (LLM-reduction item 26); the name is kept.
SPARK_SKILL_MD = PROJECT_ROOT / "core" / "config" / "spark-handlers" / "sq-018.md"

LANE_SCRIPT = CORE_SCRIPTS / "sq018-lane.py"

ROUTE_MARKER = "2.1. ROUTE BEFORE YOU FILE"
GATE_MARKER = "2.5. LANE-DEPTH GATE"
FILE_STEP_MARKER = "3. FILE the check as a Maintain-style goal"


# --------------------------------------------------------------------------
# Region extraction
# --------------------------------------------------------------------------


def _skill_body() -> str:
    assert SPARK_SKILL_MD.exists(), f"the sq-018 handler not found at {SPARK_SKILL_MD}"
    return SPARK_SKILL_MD.read_text(encoding="utf-8")


def _slice(body: str, start: str, end: str) -> str:
    i = body.find(start)
    j = body.find(end, i + 1) if i >= 0 else -1
    assert i >= 0, f"marker not found in SKILL.md: {start!r}"
    assert j > i, f"end marker {end!r} not found after {start!r}"
    return body[i:j]


def _gate_region(body: str) -> str:
    """The step-2.5 lane-depth gate body."""
    return _slice(body, GATE_MARKER, FILE_STEP_MARKER)


def _route_region(body: str) -> str:
    """The step-2.1 routing body."""
    return _slice(body, ROUTE_MARKER, GATE_MARKER)


# --------------------------------------------------------------------------
# Pure predicates — each returns True when the invariant HOLDS
# --------------------------------------------------------------------------


def lane_is_measured_by_the_script(region: str) -> bool:
    """The census runs in sq018-lane.sh, never as a program inside the handler.

    The six rounds of defects (a)-(f) were each a predicate fix inside prose. With the
    census in a script, the behavioural tests below pin the predicates; this pins that
    the handler calls the script and carries no inline copy that could drift from it.
    """
    calls_script = "bash core/scripts/sq018-lane.sh route" in region
    no_inline_program = "py -3 -c" not in region and "lane=[g for g in" not in region
    return calls_script and no_inline_program


def append_goes_through_the_script(region: str) -> bool:
    """The append branch never hand-rewrites the drain goal's description.

    The old branch read the description and re-set it whole through
    aspirations-update-goal.sh: the addendum-clobber shape guard-5228 measured four
    times in one session. sq018-lane.sh append writes through goal-field-append.sh.
    """
    via_script = "sq018-lane.sh append --drain <DRAIN_GOAL> --from <goal.id>" in region
    no_hand_set = not re.search(r"aspirations-update-goal\.sh[^\n]*description", region)
    return via_script and no_hand_set


def origin_signal_is_datestamped(region: str) -> bool:
    """(c) The drain origin_signal is DATE-templated, never depth-templated.

    LANE_DEPTH is non-monotonic — it drops on each drain and re-climbs — so a
    depth-templated signal regenerates identically at every repeat depth and
    origin_signal_completed refuses it forever. The negative half of this
    assertion is the load-bearing one.
    """
    datestamped = "maintain:drain-verify-learning-check-lane-<YYYYMMDD>" in region
    not_depth_templated = "check-lane-<LANE_DEPTH>" not in region
    return datestamped and not_depth_templated


def threshold_is_15(region: str) -> bool:
    """(d) The singleton/consolidate threshold is 15, judged on LANE_DEPTH (the
    title-proposes-a-check count, the only count that branches).

    8 was calibrated against the narrow counter's ~6 and is meaningless once
    the counter is text-based. The handler once also said "15 on the WIDE count";
    the code never branched on the wide count, so that sentence was dropped.
    """
    return "IF LANE_DEPTH < 15:" in region and "IF LANE_DEPTH < 8:" not in region


def append_branch_precedes_decline(region: str) -> bool:
    """Branch ORDER: append-to-open-drain must be tried BEFORE declining.

    When a drain goal is open, appending KEEPS the proposed check; declining
    DISCARDS it. So the decline branch is only correct when there is nowhere
    to put the check. Inverting these two silently throws away checks at
    exactly the moment one has somewhere useful to go.

    This ordering was introduced backwards during the g-115-3936 fix and was
    caught only by running the live probe — both branch conditions were
    non-empty simultaneously, which a reading of the pseudocode does not
    surface. That is why it is pinned.
    """
    i_append = region.find("ELIF DRAIN_GOAL is non-empty:")
    i_decline = region.find("ELIF DRAIN_RECENT is non-empty:")
    return 0 <= i_append < i_decline


def route_step_precedes_gate(body: str) -> bool:
    """(e) A routing step exists UPSTREAM of the lane-depth counter.

    Step 2.5 can only choose HOW to file, so it can never reduce arrivals.
    Only an upstream step that ends the spark with nothing can do that.
    """
    i_route = body.find(ROUTE_MARKER)
    i_gate = body.find(GATE_MARKER)
    return 0 <= i_route < i_gate


def decline_path_does_not_book_keep_a_spark(region: str) -> bool:
    """(f) The step-2.1 decline path must not credit sq-018 with a spark.

    Step 4's log template asserts a check was proposed (false on a decline)
    and step 5 counts sq-018 as fired (spark-record's --fired), inflating the yield_rate the
    retire/promote review reads. Step 1's scope-filter SKIP already says not
    to increment; the decline path must agree with its sibling.
    """
    forbids_increment = "do NOT increment sparks_generated" in region
    no_blanket_continue = "and continue to steps 4-5." not in region
    return forbids_increment and no_blanket_continue


# --------------------------------------------------------------------------
# The pre-fix fixture — carries every defective form, compactly
# --------------------------------------------------------------------------

PRE_FIX_REGION = """
2.5. LANE-DEPTH GATE — make this producer self-limiting.
   Bash: bash core/scripts/aspirations-read.sh --source world --id asp-115 | py -3 -c "
   open_=[g for g in goals if g.get('status') in ('pending','in-progress')]
   lane=[g for g in open_ if (g.get('origin_signal') or '').startswith('maintain:sq-018')]
   isdrain=lambda g:(g.get('origin_signal') or '').startswith('maintain:drain-verify-learning-check-lane')
   drain=[g for g in open_ if isdrain(g)]
   print('LANE_DEPTH=%d' % len(lane))
   print('DRAIN_GOAL=%s' % (drain[0]['id'] if drain else ''))
   "
   IF LANE_DEPTH < 8:
       Proceed to step 3 — file a normal singleton.
   ELIF DRAIN_GOAL is non-empty:
       Read the drain goal's current description, then append a dated block:
       Bash: bash core/scripts/aspirations-update-goal.sh --source world <DRAIN_GOAL> description "<existing description>
   ELSE:
       File a drain goal with origin_signal
       maintain:drain-verify-learning-check-lane-<LANE_DEPTH>
"""

PRE_FIX_ROUTE_REGION = """
   If Q1 is yes, or Q2 routes elsewhere: SKIP steps 2.5 and 3 entirely. Log
   "sq-018: no spark", and continue to steps 4-5. Do NOT file.
"""

# The self-introduced ordering defect, isolated: decline placed above append.
INVERTED_ORDER_REGION = """
   IF LANE_DEPTH < 15:
       Proceed to step 3.
   ELIF DRAIN_RECENT is non-empty:
       Decline to file an (N+1)th drain round.
   ELIF DRAIN_GOAL is non-empty:
       Append to the open drain goal.
"""


# --------------------------------------------------------------------------
# Live-text tests — the invariant must HOLD in the shipped SKILL.md
# --------------------------------------------------------------------------

GATE_PREDICATES = [
    lane_is_measured_by_the_script,
    append_goes_through_the_script,
    origin_signal_is_datestamped,
    threshold_is_15,
    append_branch_precedes_decline,
]


@pytest.mark.parametrize("predicate", GATE_PREDICATES, ids=lambda p: p.__name__)
def test_gate_invariant_holds_in_live_skill_md(predicate):
    region = _gate_region(_skill_body())
    assert predicate(region), (
        f"sq-018 lane-depth gate invariant {predicate.__name__} no longer holds in "
        f"{SPARK_SKILL_MD}. See the predicate docstring for the defect it prevents."
    )


def test_route_step_precedes_gate_in_live_skill_md():
    assert route_step_precedes_gate(_skill_body()), (
        "step 2.1 (ROUTE BEFORE YOU FILE) must appear upstream of step 2.5; only an "
        "upstream step can reduce lane ARRIVALS rather than re-route them."
    )


def test_decline_path_does_not_book_keep_a_spark_in_live_skill_md():
    assert decline_path_does_not_book_keep_a_spark(_route_region(_skill_body())), (
        "the step 2.1 decline path must forbid incrementing sparks_generated and must "
        "not blanket-forward to steps 4-5 (whose log template asserts a check was proposed)."
    )


# --------------------------------------------------------------------------
# Mutation-sensitivity tests — each predicate must REJECT the broken form.
# Without these, a predicate weakened into a tautology passes forever.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "predicate",
    [
        lane_is_measured_by_the_script,
        append_goes_through_the_script,
        origin_signal_is_datestamped,
        threshold_is_15,
    ],
    ids=lambda p: p.__name__,
)
def test_gate_predicate_rejects_pre_fix_text(predicate):
    assert not predicate(PRE_FIX_REGION), (
        f"{predicate.__name__} PASSED against the known-defective pre-fix text. The "
        f"predicate has been weakened into a tautology and can no longer catch a "
        f"regression — which is the exact failure mode this file exists to prevent."
    )


def test_append_before_decline_predicate_rejects_inverted_order():
    assert not append_branch_precedes_decline(INVERTED_ORDER_REGION), (
        "append_branch_precedes_decline PASSED against a region where the decline "
        "branch sits above the append branch — the ordering defect that would discard "
        "proposed checks whenever a drain goal is open."
    )


def test_route_predicate_rejects_body_without_route_step():
    body_without_route = "preamble\n" + GATE_MARKER + "\nbody\n"
    assert not route_step_precedes_gate(body_without_route), (
        "route_step_precedes_gate PASSED on a body with no step 2.1 at all."
    )


def test_decline_predicate_rejects_pre_fix_route_text():
    assert not decline_path_does_not_book_keep_a_spark(PRE_FIX_ROUTE_REGION), (
        "decline_path_does_not_book_keep_a_spark PASSED against the pre-fix decline "
        "path, which forwarded to steps 4-5 and credited a phantom spark."
    )


# --------------------------------------------------------------------------
# Region extraction must not silently degrade to an empty/whole-file slice —
# a vacuous region would make every live-text assertion above meaningless
# (rb-245: verify the denominator before believing a result).
# --------------------------------------------------------------------------


def test_gate_region_is_non_vacuous_and_bounded():
    body = _skill_body()
    region = _gate_region(body)
    assert len(region) > 800, f"gate region suspiciously small ({len(region)} chars)"
    assert len(region) < len(body), "gate region must be a proper slice, not the whole file"
    assert ROUTE_MARKER not in region, "gate region leaked upstream into step 2.1"


def test_route_region_is_non_vacuous_and_bounded():
    body = _skill_body()
    region = _route_region(body)
    assert len(region) > 400, f"route region suspiciously small ({len(region)} chars)"
    assert GATE_MARKER not in region, "route region leaked downstream into step 2.5"


# --------------------------------------------------------------------------
#  — the lane aspiration is resolved per world, never a literal id
# --------------------------------------------------------------------------
#
# Both the lane read (step 2.5) and the filing (step 3) once named one deployment's
# aspiration id. A world without that aspiration answered 404 on the read -- the
# `2>/dev/null` hid it -- and on the add, so the lane went unmeasured and the check
# was never filed (191 refused reads over 62 fleet runs). The id now comes from
# escalation-target.sh, the resolver the framework canaries file through; the dev
# world resolves to the same aspiration, so its behaviour is unchanged.

FILING_END_MARKER = "4. Log:"

# The two halves of escalation-target.sh's documented caller pattern
# (`_et="$(bash core/scripts/escalation-target.sh)"`, then split on the space). A call
# that merely COMPUTES the answer but builds its argument from something else passes a
# bare "escalation-target.sh in the line" check, so the argument itself is pinned.
RESOLVED_SOURCE = '--source "${_et##* }"'
RESOLVED_ID = '"${_et%% *}"'


def _filing_region(body: str) -> str:
    """Step 3, the filing call."""
    return _slice(body, FILE_STEP_MARKER, FILING_END_MARKER)


def lane_read_resolves_its_aspiration(region: str) -> bool:
    """The step reads the lane only through sq018-lane.sh route, which resolves its
    aspiration with _escalation_target.resolve() (behaviour pinned by
    test_route_reads_the_resolved_target_and_keeps_its_stderr); the region holds no
    aspirations-read.sh call of its own, so no literal id or discarded stderr can return
    there."""
    return ("bash core/scripts/sq018-lane.sh route" in region
            and "aspirations-read.sh" not in region
            and not re.search(r"--id\s+\"?asp-\d+", region))


def filing_target_is_resolved(region: str) -> bool:
    """The filing CALL (the line that invokes aspirations-add-goal.sh with a --source,
    not a comment that names it) takes its source and its aspiration from the
    escalation-target.sh answer and names no literal aspiration id; the region computes
    that answer."""
    calls = [ln for ln in region.splitlines()
             if "aspirations-add-goal.sh" in ln and "--source" in ln
             and not ln.lstrip().startswith("#")]
    return (bool(calls)
            and "escalation-target.sh" in region
            and all(RESOLVED_SOURCE in ln and RESOLVED_ID in ln
                    and not re.search(r"\basp-\d+\b", ln) for ln in calls))


# Inline fixtures (not read from git history, so the guarantee survives a shallow clone).
RESOLVED_READ = (
    '   Bash: _et="$(bash core/scripts/escalation-target.sh)"; '
    'bash core/scripts/aspirations-read.sh --source "${_et##* }" --id "${_et%% *}" '
    '| py -3 -c "\n'
)
SCRIPT_READ = "   Bash: bash core/scripts/sq018-lane.sh route\n"

PRE_FIX_FILING = """
3. FILE the check as a Maintain-style goal under asp-115 (framework hygiene).
   echo '{"title":"Maintain: add verify-learning check for <file>"}' \\
     | bash core/scripts/aspirations-add-goal.sh --source world asp-115
"""
RESOLVED_FILING = """
3. FILE the check as a Maintain-style goal under this world's aspiration.
   _et="$(bash core/scripts/escalation-target.sh)"
   echo '{"title":"Maintain: add verify-learning check for <file>"}' \\
     | bash core/scripts/aspirations-add-goal.sh --source "${_et##* }" "${_et%% *}"
"""
UNRESOLVED_FILING = RESOLVED_FILING.replace('"${_et%% *}"', '"$ASP"')
COMMENT_ONLY_FILING = """
3. FILE the check as a Maintain-style goal under the aspiration step 2.5 resolved.
   # aspirations-add-goal.sh reads JSON from STDIN; positional JSON args are discarded.
   _et="$(bash core/scripts/escalation-target.sh)"
"""


def test_lane_read_resolves_its_aspiration_in_live_skill_md():
    assert lane_read_resolves_its_aspiration(_gate_region(_skill_body())), (
        f"the sq-018 lane read in {SPARK_SKILL_MD} names a literal aspiration id, discards "
        "its stderr, or no longer resolves through escalation-target.sh. A world without "
        "that aspiration answers 404 and the lane goes unmeasured (g-374-600)."
    )


def test_filing_target_is_resolved_in_live_skill_md():
    assert filing_target_is_resolved(_filing_region(_skill_body())), (
        f"the sq-018 filing call in {SPARK_SKILL_MD} names a literal aspiration id or no "
        "longer resolves the target through escalation-target.sh (g-374-600)."
    )


def test_lane_read_predicate_accepts_the_script_and_rejects_the_defective_ones():
    assert lane_read_resolves_its_aspiration(SCRIPT_READ)
    assert not lane_read_resolves_its_aspiration(PRE_FIX_REGION)            # literal id
    assert not lane_read_resolves_its_aspiration(RESOLVED_READ)             # an inline read again
    assert not lane_read_resolves_its_aspiration(SCRIPT_READ + RESOLVED_READ)
    assert not lane_read_resolves_its_aspiration("no read call here")       # vacuous region


def test_filing_predicate_accepts_the_resolved_form_and_rejects_the_literal_id():
    assert filing_target_is_resolved(RESOLVED_FILING)
    assert not filing_target_is_resolved(PRE_FIX_FILING)
    assert not filing_target_is_resolved(UNRESOLVED_FILING)                 # target not from the resolver
    assert not filing_target_is_resolved(COMMENT_ONLY_FILING)               # a comment is not the call
    assert not filing_target_is_resolved("no add call here")


def test_filing_region_is_non_vacuous_and_bounded():
    region = _filing_region(_skill_body())
    assert len(region) > 600, f"filing region suspiciously small ({len(region)} chars)"
    assert "aspirations-add-goal.sh --source" in region
    assert GATE_MARKER not in region, "filing region leaked upstream into step 2.5"


# --------------------------------------------------------------------------
# Behaviour of core/scripts/sq018-lane.py (LLM-reduction item 319). Injected
# resolver and runner: no daemon, no store. The pre-fix forms are goal fixtures
# here, so a predicate reverted to its defective form changes a route.
# --------------------------------------------------------------------------

NOW = dt.datetime(2026, 12, 20, 12, 0, 0)


def _lane_module():
    spec = importlib.util.spec_from_file_location("sq018_lane", LANE_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LANE = _lane_module()


def _goal(gid, title="Maintain: tidy a thing", status="pending", **kw):
    return {"id": gid, "title": title, "status": status, **kw}


def _proposing(n, start=1):
    return [_goal(f"g-9-{i}", f"Maintain: add verify-learning check for file{i}.py")
            for i in range(start, start + n)]


def _drain(gid, status="pending", hours_ago=None,
           signal="maintain:drain-verify-learning-check-lane-20261201"):
    g = _goal(gid, "Drain the stuck verify-learning check lane", status, origin_signal=signal)
    if hours_ago is not None:
        g["completed_at"] = (NOW - dt.timedelta(hours=hours_ago)).isoformat()
    return g


# The defective populations, as goals.
NARROW_ONLY = _goal("g-8-1", "Maintain: tighten the retry loop", origin_signal="maintain:sq-018-retry")
WIDE_ONLY = _goal("g-8-2", "Maintain: tidy the selector",
                  description="mentions verify-learning in passing")
FIX_EXISTING = _goal("g-8-3", "Fix: verify-learning check for X is permanently RED")


def test_counter_counts_only_titles_that_propose_adding_a_check():
    """(a) Neither the narrow origin_signal proxy nor the wide any-mention driver counts."""
    c = LANE.census(_proposing(2) + [NARROW_ONLY, WIDE_ONLY, FIX_EXISTING], NOW)
    assert c["lane_depth"] == 2
    assert c["lane_narrow"] == 1                       # reported, never branched on
    assert c["lane_wide"] == 4                         # 2 proposing + WIDE_ONLY + FIX_EXISTING
    assert c["lane_ids"] == ["g-9-1", "g-9-2"]


def test_the_wide_driver_population_cannot_reach_the_drain_route():
    """: 67 goals that merely mention verify-learning are not a batchable lane."""
    goals = [_goal(f"g-7-{i}", f"Maintain: tidy {i}", description="see verify-learning")
             for i in range(67)]
    c = LANE.census(goals, NOW)
    assert (c["lane_wide"], c["lane_depth"]) == (67, 0)
    assert LANE.choose_route(c) == "singleton"


def test_a_parked_check_and_a_parked_drain_are_in_the_lane():
    """A check and a drain are MEDIUM, so the door parks them as candidates. Counting only
    pending goals, the lane read empty for ever, and at 15 every close would have filed
    another drain beside the parked one."""
    parked = [dict(g, status="candidate") for g in _proposing(15)]
    c = LANE.census(parked, NOW)
    assert c["lane_depth"] == 15 and LANE.choose_route(c) == "drain"
    c = LANE.census(parked + [_drain("g-6-1", "candidate")], NOW)
    assert c["drain_goal"] == "g-6-1" and LANE.choose_route(c) == "append"


def test_closed_goals_are_not_in_the_lane():
    c = LANE.census(_proposing(3) + [_goal("g-9-99", "Maintain: add verify-learning check for z",
                                           status="completed")], NOW)
    assert c["lane_depth"] == 3


@pytest.mark.parametrize("hours_ago,recent", [(47, True), (49, False)])
def test_a_drain_completed_within_48h_is_visible(hours_ago, recent):
    """(b) An open-only probe cannot see a drain that worked; the window can."""
    c = LANE.census(_proposing(15) + [_drain("g-6-1", "completed", hours_ago)], NOW)
    assert c["drain_goal"] == ""
    assert (c["drain_recent"] == ["g-6-1"]) is recent
    assert LANE.choose_route(c) == ("decline" if recent else "drain")


def test_the_drain_probe_matches_both_prefixes():
    """(e) The open drain that existed carried the older prefix ()."""
    legacy = _drain("g-115-5920", signal="maintain:verify-learning-checkproposal-batch-20260811")
    c = LANE.census(_proposing(15) + [legacy], NOW)
    assert c["drain_goal"] == "g-115-5920"
    assert LANE.choose_route(c) == "append"


@pytest.mark.parametrize("depth,route", [(14, "singleton"), (15, "drain")])
def test_the_threshold_is_15_on_lane_depth(depth, route):
    assert LANE.THRESHOLD == 15
    assert LANE.choose_route(LANE.census(_proposing(depth), NOW)) == route


def test_append_is_chosen_before_decline():
    """Open drain AND a recent drain: appending keeps the check; declining would drop it."""
    c = LANE.census(_proposing(16) + [_drain("g-6-2"), _drain("g-6-3", "completed", 2)], NOW)
    assert c["drain_goal"] == "g-6-2" and c["drain_recent"] == ["g-6-3"]
    assert LANE.choose_route(c) == "append"


class _Res:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def _read_runner(goals, rc=0, err="", raw=None):
    calls = []

    def run(argv, stdin_text=None):
        calls.append(list(argv))
        body = raw if raw is not None else "banner\n" + json.dumps({"id": "asp-7", "goals": goals})
        return _Res(rc, body if rc == 0 else "", err)
    return run, calls


def _route(capsys, goals=(), json_out=True, resolver=lambda: ("asp-7", "agent"), **kw):
    runner, calls = _read_runner(list(goals), **kw)
    argv = ["route", "--json"] if json_out else ["route"]
    rc = LANE.main(argv, runner=runner, resolver=resolver, now=NOW)
    out, err = capsys.readouterr()
    return rc, out, err, calls


def test_route_reads_the_resolved_target_and_keeps_its_stderr(capsys):
    """(f) The id and source come from the resolver; the read's stderr is passed through."""
    rc, out, err, calls = _route(capsys, _proposing(3), err="a daemon warning\n")
    assert rc == 0
    assert len(calls) == 1 and calls[0][-4:] == ["--source", "agent", "--id", "asp-7"]
    assert calls[0][-5].endswith("aspirations-read.sh")
    assert "a daemon warning" in err
    payload = json.loads(out)
    assert payload["route"] == "singleton"
    assert payload["target"] == {"asp": "asp-7", "source": "agent"}
    assert (payload["threshold"], payload["recent_hours"]) == (15, 48)
    assert "lane_ids" not in payload and "origin_signal" not in payload


def test_the_drain_route_prints_a_date_stamped_signal_and_the_siblings(capsys):
    """(c) A date, never the depth, so round N is never refused as round N-1."""
    rc, out, _, _ = _route(capsys, _proposing(15))
    payload = json.loads(out)
    assert rc == 0 and payload["route"] == "drain"
    assert payload["origin_signal"] == "maintain:drain-verify-learning-check-lane-20261220"
    assert "15" not in payload["origin_signal"]
    assert payload["lane_ids"] == [f"g-9-{i}" for i in range(1, 16)]


def test_plain_output_names_every_signal(capsys):
    rc, out, _, _ = _route(capsys, _proposing(15) + [_drain("g-6-4")], json_out=False)
    assert rc == 0
    assert out.splitlines() == ["LANE_DEPTH=15", "LANE_WIDE=16", "LANE_NARROW=0",
                                "DRAIN_GOAL=g-6-4", "DRAIN_RECENT=", "ROUTE=append",
                                "TARGET=asp-7 agent"]


@pytest.mark.parametrize("kw", [{"rc": 1, "err": '{"error": "aspiration_not_found"}'},
                                {"raw": "no json here"},
                                {"raw": '{"goals": "not a list"}'}])
def test_a_failed_read_exits_2_with_no_route(capsys, kw):
    rc, out, err, _ = _route(capsys, **kw)
    assert rc == 2 and out == ""
    assert "no route" in err
    if "err" in kw:
        assert "aspiration_not_found" in err


def test_a_resolver_failure_exits_2_without_reading(capsys):
    def broken():
        raise RuntimeError("resolver exploded")
    rc, out, err, calls = _route(capsys, resolver=broken)
    assert rc == 2 and out == "" and calls == []
    assert "resolver exploded" in err


def _append_store():
    """A stand-in for goal-field-append.sh: one description, marker-keyed idempotency."""
    store = {"description": "Drain the lane.", "calls": []}

    def run(argv, stdin_text=None):
        store["calls"].append((list(argv), stdin_text))
        marker = argv[argv.index("description") + 1]
        sentinel = f"[appended:{marker}]"
        if sentinel in store["description"].splitlines():
            return _Res(0, json.dumps({"ok": True, "changed": False}))
        store["description"] += "\n\n" + stdin_text + "\n" + sentinel
        return _Res(0, json.dumps({"ok": True, "changed": True}))
    return store, run


APPEND_ARGV = ["append", "--drain", "g-6-5", "--from", "g-1-2", "--check", "asserts X",
               "--why", "catches Y", "--agent", "kilo"]


def test_append_twice_with_the_same_from_writes_once(capsys):
    store, run = _append_store()
    resolver = lambda: ("asp-7", "agent")  # noqa: E731
    assert LANE.main(APPEND_ARGV, runner=run, resolver=resolver, now=NOW) == 0
    first = json.loads(capsys.readouterr().out)
    assert LANE.main(APPEND_ARGV, runner=run, resolver=resolver, now=NOW) == 0
    second = json.loads(capsys.readouterr().out)
    assert (first["status"], second["status"]) == ("landed", "already_present")
    assert store["description"].count("-- ADDENDUM") == 1
    assert ("-- ADDENDUM (kilo, 2026-12-20, sq-018 spark on g-1-2) --\n"
            "CHECK TO ADD: asserts X\nWHY: catches Y") in store["description"]
    argv, _ = store["calls"][0]
    assert argv[-7].endswith("goal-field-append.sh")
    assert argv[-6:] == ["--source", "agent", "g-6-5", "description", "sq018-g-1-2", "--value-stdin"]


def test_an_append_the_wrapper_refuses_exits_3_and_names_its_verdict(capsys):
    def refuse(argv, stdin_text=None):
        return _Res(9, "", '{"ok": false, "rc": 9, "error": "concurrent modification"}')
    rc = LANE.main(APPEND_ARGV, runner=refuse, resolver=lambda: ("asp-7", "world"), now=NOW)
    verdict = json.loads(capsys.readouterr().out)
    assert rc == 3
    assert verdict["status"] == "not_landed" and verdict["wrapper_rc"] == 9
    assert "concurrent modification" in verdict["wrapper_stderr"]


def test_an_append_with_unreadable_wrapper_output_is_not_reported_as_landed(capsys):
    rc = LANE.main(APPEND_ARGV, runner=lambda argv, stdin_text=None: _Res(0, "garbled"),
                   resolver=lambda: ("asp-7", "world"), now=NOW)
    assert rc == 3
    assert json.loads(capsys.readouterr().out)["status"] == "not_landed"


def test_the_wrapper_is_a_thin_exec_of_the_script():
    sh = (CORE_SCRIPTS / "sq018-lane.sh").read_text(encoding="utf-8")
    assert 'exec python3 "$CORE_ROOT/scripts/sq018-lane.py" "$@"' in sh
    res = subprocess.run([BASH, str(CORE_SCRIPTS / "sq018-lane.sh"), "--help"],
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0 and "route" in res.stdout and "append" in res.stdout
