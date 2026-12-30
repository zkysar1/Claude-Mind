#!/usr/bin/env python3
"""groom.py — the candidate-tier grooming engine (, B4).

Implements world/conventions/goal-intake-management.md §5-6 (BINDING) and the §9
kill switch. Four subcommands, each fronted by a thin wrapper:

  bite     groom-bite.sh     the <= groom_bite candidates this agent owns, focus
                             lanes first, then unread before kept, then oldest;
                             repeat-detected owners lead (g-115-12442, below)
  verdict  groom-verdict.sh  ONE ledgered verdict on ONE candidate
  ledger   groom-ledger.sh   read / sample the §5 verdict ledger (oversight, I4); --coverage
                             counts the HIGH candidates it holds no row for (g-353-253, below)
  drain    drain-candidates-to-pending.sh
                             the §9 kill switch: every candidate -> pending
  demote   groom-demote.sh   park ONE pending goal back in the tier, ledgered

I4 — the LLM chooses verdicts; this script enforces every bound:
  * the promote cap is counted HERE, from the §5 ledger, never taken from the
    caller;
  * a verdict lands only on a goal that is still a live `candidate` at the
    store of record, so a stale bite never writes;
  * a merge survivor, an rb-route id and a re-home target are validated live
    BEFORE anything is written.

ONE LEDGER. gates/candidate_transition.py (B1c) owns the §5 ledger: the
update-goal write path appends a row for every COMMITTED candidate transition
(promote / merge / close-moot). Status therefore goes through update-goal, and
this engine appends only `keep` rows itself — keep is not a transition, so
nothing else would record it — through that module's own append_ledger. An
rb-route row carries the write path's documented default label, close-moot,
with the rb-id in its outcome_note evidence (candidate_transition.py).

THE FIRING WINDOW IS DERIVED, NEVER SUPPLIED. A caller-supplied firing id
would let a caller mint a fresh promote budget — the honor system §5 forbids
("enforced by the promote script, not honor"). A firing is the trailing
promote_window_hours span: while the grooming interval is longer, each firing
gets exactly one budget and no argument can reset it. A shorter interval starts
a firing with part of its budget already spent (g-353-199: 16-18h firings
promoted 3, 0, 2, 1, 1 against a cap of 3), which is why the window is its own
key and not touch_stale_hours, the bite's re-entry timer. Count-then-write runs
under a per-agent lock, so two Bodies of one agent cannot both spend the last
slot.

FOCUS-LANE RELIEF (g-115-13618). Intake pressure caps a non-HIGH promote on the
WHOLE queue's depth, so a deep pile in one lane held the candidates of the lanes
the owner boosts exactly as hard as its own. While pressured, a candidate of a
focus lane (an aspiration strategic_focus names) is judged on its lane's own
queue instead (intake_pressure.focus_verdicts): it promotes past the pressure
cap while its lane is starved or shallow, and is held only while the lane is
full AND deep. A closing lane relieves its closing work and nothing else. The
firing's own cap still binds a relieved promote, and a focus that cannot be read
leaves the queue-wide cap in force.

FOCUS LANES FIRST IN THE BITE. Relief lifts a cap, but a candidate only meets a
cap once it is in a bite, and an oldest-first bite of 20 showed a focus lane's
newer candidates to no groomer while hundreds of older ones queued ahead of them
(a live bite held 0 of 20 while three focus lanes parked 93). So the bite sorts a
focus lane's candidates first, then tier, age and id as before, pressured or not.
Each row says whether it is a focus-lane row and the bite names the lanes it read.
A focus that cannot be read leaves the old order, with one stderr line.

REPEAT-DETECTED OWNERS (g-115-12442). The selector's owned-redetection floor hoists an
owner goal that >= min_agents DISTINCT agents re-detected within window_days (recheck
markers in its progress_note, recheck_marker.lift_for), but it reads PENDING goals only, so
an owner at `candidate` met no reader: on 2026-11-14, 13 of 2,659 candidates met the lift,
none inside any groomer's first 20 rows, and a promote of one was refused by the pressure
cap. Two gates held them, so this engine opens both. The bite LEADS with them (at most
groom_bite rows, most agents first, added to the old bite and displacing none of it; a row
carries recheck_lift), and while pressured a non-HIGH promote of one passes the
intake-pressure cap as a relieved focus-lane candidate does (the row carries lift_relief;
the promote names it in its note and its budget). Still required: a non-HIGH promote's
--necessity and --cites, and the firing's own cap. The knobs are the selector's own
(owned_redetection in aspirations.yaml); a config that cannot be read switches the lane and
its relief off with one stderr line, so the pressure cap stays in force.

UNREAD BEFORE KEPT IN THE BITE (g-353-13514). A keep leaves the goal a candidate, and the sweeps
run every 24 h, so every goal a groomer kept had left the 20 h touch fence by its next claim and
sorted back to the front by age: on 2026-11-07, 99 of 100 bite rows at the next claim already
carried a stamp while 89% of the candidates had never been read, and a first read left the tier
61.8% of the time against 13.1% for a re-read. So, inside the focus-lane split, a candidate
with no touch sorts ahead of one that has it, above tier, age and id (a touch is the newest keep
or demote ledger row's stamp, or a legacy groom_touched_at field; g-115-12913). The focus lane
stays the first key: a lane the owner boosts is shown first, kept rows included. A candidate
the verdict door refuses as in flight (verdict_refusal: a claim held, a close stamped) is left
out and counted in skipped_in_flight: it can never take a stamp, so unread-first would pin it
to the front of every bite.

CANDIDATES THAT HOLD OTHER WORK LEAD THE BITE (g-353-13625). A candidate holds work no other reader
can release in two ways, and the focus-first order left both behind every focus-lane candidate: on
2026-11-29, 86 of the 95 candidates of the four non-focus aspirations consolidation-health calls
nearly done had no ledger row, and three candidates sat in a live goal's blocked_by, a wait no
selector ends because no selector sees a candidate. So after the repeat-detected owners, and inside
the same groom_bite cap, the bite leads with (1) a candidate an open goal waits on (waiters()), then
(2) a non-recurring candidate of a live aspiration consolidation-health calls nearly done (its own
threshold and ratio, loaded from that script, never re-typed) that has at most
closing_tail_max_open open non-recurring goals. Inside each kind unread leads (in kind (2) the
aspiration with the fewest open goals first), then the one touched longest ago, whatever its
aspiration, so a kept row comes back in turn instead of the same rows leading every firing. Each
such row carries `holds` and the bite reports `holding_lane`.
The order changes, and while intake pressure holds one gate with it: a promote of one still names
its necessity (blocker, citing a waiter; closing, citing the aspiration) and spends the firing's
cap, and meets the pressure cap unless the relief below lifts it.
closing_tail_max_open 0, or a consolidation-health that cannot be loaded (one stderr line), turns
kind (2) off.

HOLDING-LANE RELIEF (g-353-13625, 2026-11-30). The lane moved a candidate in front of a groomer and
the pressure cap then held its promote (0 per firing for a non-HIGH goal while intake is pressured),
so the work the lane exists to release waited on the queue's depth like any other. A non-HIGH promote
of a candidate the lane flags passes the pressure cap when it names the necessity its hold proves:
blocker, citing a HIGH or in-progress goal that waits on it (needed_by); closing, citing the
aspiration that holds it, for a closing_tail hold. An open goal that is neither HIGH nor being
worked on can wait, and so can what it waits on: read again blind on 2026-12-26, both blocker
promotes that were needed now held a HIGH goal, and the five that could wait held a MEDIUM or a
finished one. A closing tail passes only while its aspiration's own queue lets it: the focus-lane test
(relief_verdicts of the holder, whole; intake_pressure.focus_verdicts) relieves it while the holder
holds fewer than lane_floor executable goals or is under target_depth_days deep and holds it while the
holder is full AND deep, so a nearly done aspiration that already queues more than it completes is held
like any other lane. That half rides focus_lane_relief and goes off with it; the waits-on half reads
no lane. Any other necessity is held as before. Only the pressure cap is lifted: the firing's own cap
and the necessity test still bind, a HIGH promote asks for nothing, a focus-lane or repeat-detection
relief is named first, and a hold or a lane reading that cannot be made leaves the pressure cap in
force (one stderr line). The bite marks each such row (hold_relief: the necessity classes that pass,
a closing tail's only where its holder's queue lets it) and counts them in
promote_budget.pressure.hold_relief_rows; a verdict
names the relief in promote_budget.holding_lane_relief and ends its progress_note block with
"Holding-lane relief (...)." on the goal and on the §5 row.

WHERE THE AUDIT BLOCK GOES. A verdict that leaves the goal OPEN (promote, and the
drain) writes its block to progress_note, appended in the same status write; every
terminal verdict (merge, close-moot, rb-route) keeps writing outcome_note. The
completed-not-closed slate admits any open goal with a non-empty outcome_note, so a
promote that wrote one made every promoted goal read as finished work (g-115-12984).
The groomer's text stays in the §5 row too, as evidence.progress_note.

A PROMOTE NAMES WHY THE GOAL IS NEEDED (owner 2026-11-13: "make it harder to move things
from candidates into goals ... only make actual goals that we think we actually need"). A
non-HIGH promote carries --necessity, one class from NECESSITY_CLASSES, and --cites, the ids
that show it. The question every class answers is: IF NOBODY DOES THIS IN THE NEXT TWO WEEKS,
IS SOMEBODY OUTSIDE THE FLEET HURT, OR CAN A NAMED PIECE OF WORK THAT MATTERS NOT FINISH? "Is it
true and ready to do" is not the question: 111 goals that passed on that reading in the 72 h to
2026-12-26 were read again blind, and 23 were needed now; of the 43 that touched only the fleet
itself, none was, and of the 34 that passed as new detection 4 were, so that class is gone. A
blocker is no claim either: the goal it cites records the wait. Taken on trust, 1 of the 8 whose two
goals were both still open on 2026-12-27 was recorded, so no selector knew of the other seven. The
list has no class for nice-to-have work on purpose: that stays a candidate (keep), folds into a
live goal (merge), or closes (close-moot). The class and the ids ride the
promote's progress_note block as one NECESSITY line, so the §5 row's evidence.progress_note
carries them too and a reader counts promotes by class without a schema change. HIGH is exempt,
as it is from the cap (owner 2026-10-28: HIGH is never parked).

A CITE NAMES A RECORD THAT EXISTS (g-353-13765). The shape rule alone took a made-up goal id, so
the door resolves every cited id before it counts a slot: a goal or aspiration in the live or the
archived queue, a board message in a channel, an rb or guard id in its live store or its archive
(live_cite_resolver). An id that resolves nowhere exits 6 and is named. A store that could not be
read, or an id older than the board's live files, exits 1: a read that could not look is no
verdict. That proves the id EXISTS, not that the record shows the need; the class tests above
decide that. check_necessity takes resolve= and stays shape-only without one, so precheck-eval's
supply test is unchanged.

A FUTURE-DEFERRED CANDIDATE IS NOT PROMOTED (g-353-13519). The selector leaves a goal out while
now < deferred_until (_deferred_until.has_future_deferred_until), so promoting such a candidate
spends a promote slot on a pending goal nothing can collect before the date. The verdict door
refuses it (exit 8) before any cap is counted; --override-deferred "<why>" passes it, and the
reason rides the promote's progress_note block. Each decision is logged as gate
groom-promote-deferred. keep, merge, close-moot and rb-route are unaffected. The bite still lists
the candidate, with deferred_until on its row, and leaves it out of promote_order.

DEMOTE IS THE ONE WAY BACK, AND IT IS LEDGERED. §2's table had no pending -> candidate row and
the write path ledgers only a transition OUT of candidate, so every earlier move back was
recorded in nothing but its writer's own notes (rb-100525). `demote` parks ONE pending goal and
appends its own §5 row (verdict demote, from pending), the way keep appends its row. It refuses
every goal the routing gate would never have parked: a HIGH, recurring or resolve goal, a goal
on an exempt lane (exempt_origins, I3), a goal that waits on the owner, a goal
someone has claimed, and a goal another open goal waits on (it would wait on a goal no selector
can see, I7). It refuses outright while the tier is switched off, because then nothing grooms a
candidate and the goal would be hidden for good (I1).

A LEDGER READ IS NEVER SILENTLY PARTIAL (g-353-253). The reader returns the newest --limit rows (50
when not passed) beside `matched`, so a census built on one page read a goal ruled long ago as never
ruled. The JSON now carries `truncated` (fewer rows returned than matched, whatever the limit) and,
unless the short page is a --sample, one stderr line names --limit. `ledger --coverage` is that census
with its safe shape fixed: every agent's rows, no page limit, `rows == matched` asserted, an old-id
control (the window's oldest row, looked up in the page the count is built on), a queue control
(`candidates_read`: the queue read returned candidates of some priority, so an empty read cannot pass
as a zero), and the box-local GitDriftProbe snapshots counted apart. A control that does not read
exits 1: that count is not a finding.

THE DRAIN (§9) IS NOT A VERDICT AND CARRIES NO CAP. Switching
candidate_tier.enabled off stops NEW candidates, but the ones already filed stay
selector-invisible (§2) and reachable only through the groomers' capped promotes,
so the flag alone does not restore the status quo. `drain` promotes every
candidate in one pass through the same status write a grooming promote uses. Each
§5 row is stamped promoted_by=kill-switch-drain: promotes_in_window excludes that
stamp, so a drain cannot spend a groomer's budget, and it is NOT the starvation
stamp, which metric (e) counts. A dry run unless --apply; it never edits the
flag, and it reads the flag back so the operator is told when it is still on.

Exit codes. Clear of python's 1 and argparse's 2 (guard-5093); an unconfirmed
follow-up leg is distinct from success (guard-946):
  0  applied (or would apply, under --dry-run)
  4  STALE    not a live candidate at the store of record — re-bite
  5  CAP      this firing's promote budget is spent
  6  INVALID  an argument failed live validation; nothing was written
  7  PARTIAL  the verdict landed, a follow-up leg (survivor pointer,
              re-home, keep ledger row, a progress_note block an older
              daemon did not store) did not confirm; drain: a
              candidate is still there after the pass
  8  DEFERRED a promote of a candidate whose deferred_until is later than now;
              nothing was written
  1  error    daemon unreachable, unreadable config, unexpected failure
"""

import argparse
import datetime
import hashlib
import importlib.util
import json
import math
import re
import shlex
import subprocess
import sys
from operator import itemgetter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import _rt  # noqa: E402  canonical Python -> daemon client
from _deferred_until import has_future_deferred_until  # noqa: E402  (the selector's own predicate)
from _dt import parse_naive_iso  # noqa: E402
from _goal_source import owner_asked  # noqa: E402
from _gate_log import log as _gate_log  # noqa: E402
from _paths import AGENT_NAME, META_DIR, WORLD_DIR  # noqa: E402
from _sweep_write_guard import PROV_AUTHORITATIVE, PROV_LOCAL_MIRROR, stale_candidate_reason  # noqa: E402
from gates import candidate_transition as ct  # noqa: E402
from gates import deferred_outcomes  # noqa: E402
from gates import intake_route  # noqa: E402
import intake_pressure  # noqa: E402
import _focus_scope  # noqa: E402  (a scoped focus lane relieves only its covered goals)
import recheck_marker as rm  # noqa: E402  (the repeat-detection predicate the selector's floor reads)

RC_OK, RC_ERROR, RC_STALE, RC_CAP, RC_INVALID, RC_PARTIAL, RC_DEFERRED = 0, 1, 4, 5, 6, 7, 8
DEFERRED_GATE_ID = "groom-promote-deferred"  # core/config/gates.yaml

#: §6 — the aspiration that involuntarily played inbox. Its NON-recurring goals
#: drain out move-on-touch; its recurring goals never move.
LEGACY_INBOX_ASP = "asp-115"
VERDICTS = ("promote", "merge", "rb-route", "close-moot", "keep", "shelve")
#: the verdicts that write only their ledger row and leave the goal a candidate: a keep holds it in
#: tier 2, a shelve puts it in tier 3. Owner 2026-12-09: tier 1 (the committed work) is harshly
#: selected and does not grow, tier 2 (the work right behind it) is bigger but stable, and tier 3
#: "can almost be like infinite", because those ideas "are easy to recreate". A shelve closes
#: nothing (guard-7567: a goal's age is never a reason to close it); the bite offers a shelved
#: candidate after every unread and kept one, and a later keep or demote takes it off the shelf.
LEDGER_ONLY = ("keep", "shelve")
#: verdict -> the status update-goal writes (keep and shelve write no status)
VERDICT_STATUS = {"promote": "pending", "merge": "superseded",
                  "rb-route": "skipped", "close-moot": "skipped"}
#: statuses a verdict writes that leave the goal OPEN; their block goes to
#: progress_note, a terminal status keeps outcome_note (). A demote
#: writes candidate, which is open too.
OPEN_AFTER = ("pending", "candidate")
#: the necessity test on a non-HIGH promote (see the module docstring)
NECESSITY_CLASSES = {
    "owner": "the owner asked for it, or it delivers an outcome the owner named",
    "blocker": "a live goal that is HIGH or in progress cannot finish without it, and its "
               "blocked_by says so (cite that goal)",
    "defect": "a measured defect that hurts somebody outside the fleet, or costs money, security, "
              "safety or data, within two weeks if nobody fixes it. A check we do not have yet is no "
              "defect, and a flaw in the fleet's own tools is one only when it does that harm",
    "closing": "remaining work of an aspiration being closed (cite the aspiration)",
    "supply": "the queue is short of ready work right now (cite the goal's aspiration). While it is "
              "full, only a parked worker's own pull takes one",
}
#: SUPPLY (owner 2026-12-09: promote earlier when workers run out). Measured that day: the fleet
#: completed about 100 goals a day while automatic grooming promoted about 10, because good work
#: that fits none of the other classes is kept, and workers parked beside a full candidate tier.
#: A supply promote cites a board message (msg ids carry their UTC time and author) no older
#: than this, so the class switches itself off once the parks stop.
SUPPLY_PARK_MAX_AGE_HOURS = 6
_MSG_AT_RE = re.compile(r"msg-(\d{8})-(\d{6})-([a-z][a-z0-9-]*)-\d+\Z")
#: what --cites accepts: goal, aspiration, board-message, rb and guard ids
CITE_RE = re.compile(r"(g-\d+-\d+(?:-[a-z0-9]+)*|asp-\d+"
                     r"|msg-\d{8}-\d{6}-[a-z][a-z0-9-]*-\d+|rb-\d+|guard-\d+)\Z")
#: a board channel keeps its last 10 days in live files and moves the rest to its archive
#: (board-segments-retain.py). A JSON read of the archive tail cannot say whether it covered the id
#: asked for, so a miss on an id older than this is unread, never unresolved ()
BOARD_LIVE_DAYS = 9
#: the channels a cited message is looked for in first, so a park post is found on the first read
_BOARD_FIRST = ("coordination", "findings", "general", "decisions", "events", "reasoning", "turn")
#: the one status a demote moves a goal from
DEMOTE_FROM = "pending"
#: §8 values, used only while the candidate_tier block is absent (B2 adds it).
#: promote_window_hours has its own default and no fallback to touch_stale_hours:
#: a fallback would let a change to the re-entry timer move the budget ().
#: closing_tail_max_open is the holding lane's knob (), not a §8 value.
#: steal_after_hours is the work-stealing window (): 0 leaves the tier off, so a caller that
#: builds its own cfg is unchanged; core/config/aspirations.yaml turns it on.
SPEC_DEFAULTS = {"groom_bite": 20, "promote_cap_per_firing": 3,
                 "touch_stale_hours": 20, "promote_window_hours": 20,
                 "closing_tail_max_open": 80, "steal_after_hours": 0}
CONFIG_PATH = SCRIPT_DIR.parent / "config" / "aspirations.yaml"
#: the selector's own owned-redetection knobs (aspirations.yaml owned_redetection): what counts
#: as a repeat-detection is decided once. test_goal_selector_owned_redetection pins this equal
#: to the selector's _OWNED_REDETECTION_DEFAULTS.
OWNED_REDETECTION_DEFAULTS = {"enabled": True, "min_agents": rm.DEFAULT_MIN_AGENTS,
                              "window_days": rm.DEFAULT_WINDOW_DAYS}
#: the `kind` of the relief candidate_relief returns for a repeat-detected owner (a focus-lane
#: verdict's kind is "closing" or "open")
LIFT_RELIEF = "owned_redetection"
#: the `kind` of the relief hold_relief returns for a candidate that holds other work, and, for each
#: kind of hold hold_reasons writes, the one necessity class whose promote that hold proves
HOLD_RELIEF = "holding_lane"
HOLD_NECESSITY = {"needed_by": "blocker", "closing_tail": "closing"}
#: §4 starvation fail-safe rows, §9 kill-switch drain rows and the priority-raise
#: rows (a HIGH priority write on a candidate, ) are not grooming
#: promotes, so none spends a groomer's cap. Separate stamps, not one: metric (e)
#: reads the starvation stamp alone, and a drain stamped as one would corrupt it.
STARVATION_PROMOTER = "starvation-failsafe"
DRAIN_PROMOTER = "kill-switch-drain"
UNCAPPED_PROMOTERS = (STARVATION_PROMOTER, DRAIN_PROMOTER, ct.PRIORITY_PROMOTER)
TERMINAL_GOAL = ("completed", "skipped", "expired", "superseded")
DEAD_ASP = ("completed", "retired")
#: an open goal in one of these statuses that names another goal as a wait holds it (I7)
WAITING_STATUSES = ("pending", "in-progress", "blocked")
#: a goal in none of these is work its aspiration still owes; a decomposed parent's is its children's
NOT_OPEN = TERMINAL_GOAL + ("decomposed",)
#: the ledger reader's page when --limit is not passed: the newest N matching rows
LEDGER_DEFAULT_LIMIT = 50
#: GitDriftProbe (agent-watchdog.py) files one snapshot goal per BOX, and only that box's own probe can
#: retire it, so the coverage census counts it apart. Either marker names one: the signal is the prefix
#: of the probe's _origin_signal, the title is what a groomer reads.
BOX_LOCAL_SNAPSHOT_SIGNAL = "investigate:git-drift-detected-"
BOX_LOCAL_SNAPSHOT_TITLE = "git/capacity drift"
#: Tier 3 is not an affinity. It is the work-stealing tier (steal_after_hours, ): the label of
#: an unread candidate that has waited past the window and that no lane of this agent owns.
STEAL_TIER = 3
TIER_NAMES = {0: "intended_agent", 1: "role_top_class", 2: "hash_partition", STEAL_TIER: "steal"}
#: update-goal refusals that mean "the goal moved under you", not a fault
STALE_REFUSALS = ("candidate_transition_forbidden", "invalid_status_transition",
                  "field_shrink_blocked")
#: A candidate's filer can stamp outcome_class at intake (relay filings do). Alone it is
#: not a close: candidate -> completed is forbidden, so no completion landed on the row.
#: Any of these beside it means a close did write, and the sweep guard's refusal stands.
CLOSE_STAMPS = ("completed_by", "completed_by_sid", "completed_at", "completed_date",
                "verify_verdict", "verified_at", "outcome_note")


class GroomError(Exception):
    def __init__(self, rc, message):
        super().__init__(message)
        self.rc = rc


def _now():
    return datetime.datetime.now()


def _stamp(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _agent_part(name):
    return str(name or "").split("@", 1)[0].strip().lower()


def _agent():
    if not AGENT_NAME:
        raise GroomError(RC_ERROR, "no agent bound (MIND_AGENT unset)")
    return AGENT_NAME


# --- config -----------------------------------------------------------------

def load_config():
    """(knobs, source). Falls back to §8 values ONLY while the candidate_tier
    block is absent, and every output names the source — never silent."""
    try:
        import yaml
        with open(CONFIG_PATH, encoding="utf-8") as f:
            doc = yaml.safe_load(f) or {}
    except Exception as e:  # noqa: BLE001 — an unreadable config is loud
        raise GroomError(RC_ERROR, f"cannot read {CONFIG_PATH}: {e}")
    block = doc.get("candidate_tier") if isinstance(doc, dict) else None
    if not isinstance(block, dict):
        return dict(SPEC_DEFAULTS), "spec-defaults (candidate_tier block absent)"
    cfg = {}
    for key, default in SPEC_DEFAULTS.items():
        val = block.get(key, default)
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise GroomError(RC_ERROR, f"candidate_tier.{key} must be a "
                                       f"non-negative integer, got {val!r}")
        cfg[key] = val
    return cfg, "core/config/aspirations.yaml"


# --- store reads (seams: tests patch these) ---------------------------------

def read_aspirations(source):
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as e:
        raise GroomError(RC_ERROR, f"{source} aspirations read failed: {e.body or e}")
    data = _rt.tolerant_decode_aggregate(source, raw)
    if data is None:
        return []
    asps = data.get("aspirations") if isinstance(data, dict) else data
    return [a for a in (asps or []) if isinstance(a, dict)]


def reread(source, goal_id):
    """(goal, provenance) from the STORE OF RECORD, not the local mirror."""
    from _sweep_write_guard import reread_goal_authoritative
    from _team_state import _is_owncloud_backend
    return reread_goal_authoritative(source, goal_id, read_aspirations=read_aspirations,
                                     is_owncloud=_is_owncloud_backend, label="groom")


def verdict_refusal(goal, provenance):
    """Why a verdict on this candidate exits 4 (STALE), else None. The one judgment the verdict
    door and the bite both use, so the bite never offers a row the door refuses. An
    intake-stamped outcome_class alone made every verdict, keep included, exit 4 on that id;
    it is masked unless a close stamp stands beside it (g-353-177, it332)."""
    view = goal
    if (goal and goal.get("status") == "candidate" and goal.get("outcome_class")
            and not any(goal.get(f) for f in CLOSE_STAMPS)):
        view = {k: v for k, v in goal.items() if k != "outcome_class"}
    return stale_candidate_reason(view, provenance, open_statuses=("candidate",))


def live_copies(asps, goal_id):
    """(aspiration, goal) for every non-superseded copy of goal_id — a rehome
    leaves a superseded pointer under the same id, and the pointer is not the
    goal."""
    return [(a, g) for a in asps for g in (a.get("goals") or [])
            if isinstance(g, dict) and g.get("id") == goal_id
            and g.get("status") != "superseded"]


def load_role_multipliers():
    try:
        import yaml
        with open(Path(META_DIR) / "goal-selection-strategy.yaml", encoding="utf-8") as f:
            val = (yaml.safe_load(f) or {}).get("agent_role_multipliers")
    except Exception as e:  # noqa: BLE001 — degrade to no class tier, loudly
        print(f"[groom] role multipliers unreadable ({e}): class tier disabled",
              file=sys.stderr)
        return {}
    return val if isinstance(val, dict) else {}


# --- bite -------------------------------------------------------------------

def top_classes(mults):
    """Work classes at an agent's highest multiplier. A tie keeps every tied
    class; `unclassified` is never a top class."""
    vals = {}
    for key, val in (mults or {}).items():
        if key == "unclassified" or isinstance(val, bool):
            continue
        try:
            vals[key] = float(val)
        except (TypeError, ValueError):
            continue
    if not vals:
        return set()
    top = max(vals.values())
    return {k for k, v in vals.items() if v == top}


def partition_owner(goal_id, roster):
    """hash(goal_id) % live roster with sha1 — never Python's salted hash() —
    so every agent on every box computes the same owner."""
    digest = hashlib.sha1(str(goal_id).encode("utf-8")).hexdigest()
    return roster[int(digest, 16) % len(roster)]


def affinity_tier(goal, agent, mults, roster):
    """0 intended_agent match, 1 role top-class match, 2 hash partition,
    None when another agent owns it (by intent, by class, or by partition).
    "either" is the capability router's no-opinion value, not a pin: it falls
    through to the class and partition tiers like an unset field."""
    intended = goal.get("intended_agent")
    if intended and intended != "either":
        return 0 if _agent_part(intended) == _agent_part(agent) else None
    work_class = goal.get("work_class")
    if work_class and work_class in top_classes(mults.get(agent)):
        return 1
    if work_class and any(work_class in top_classes(mults.get(a))
                          for a in roster if a != agent):
        return None
    if roster and agent in roster and partition_owner(goal.get("id"), roster) == agent:
        return 2
    return None


def pressure_state(now):
    """The intake-pressure state this firing obeys (intake_pressure.py; spec §3a):
    None while pressure is off, else {"state", "depth_days", "reason", "cfg",
    "completions_per_day", "executable", "computed_at"}. While `pressured` the queue holds its target
    of ready work, so no non-HIGH candidate is promoted; a HIGH one always may be, and so
    may a candidate of a relieved focus lane (`cfg` carries the relief knobs)."""
    pcfg = intake_pressure.load_config(SCRIPT_DIR.parent.parent)
    if not pcfg["enabled"]:
        return None
    st = intake_pressure.current_state(WORLD_DIR, pcfg, now)
    return {"state": st["state"], "depth_days": st.get("depth_days"),
            "reason": st.get("reason"), "cfg": pcfg,
            "completions_per_day": st.get("completions_per_day"),
            "executable": st.get("executable"), "computed_at": st.get("computed_at")}


def _pressured(pressure):
    return bool(pressure) and pressure["state"] == intake_pressure.PRESSURED


def focus_lanes():
    """The aspirations strategic_focus names, the set the selector boosts. A mapping only: the
    selector's load_strategic_focus() reads nothing else, so a string focus boosts nothing and
    names no lane here. The extraction is directive_mix_check's own (guard-7207). Asked for
    JSON (`json`, mind_api team_state.read): the default answers a dict as YAML and a string
    as bare text, and YAML would read prose as structure. Raises when the focus cannot be
    read: relief_verdicts() is the fail-open edge."""
    return focus_directive()[0]


def focus_directive():
    """(lanes, scope): focus_lanes() plus the lane scope the prose writes as asp-NNN[tag:x]
    (_focus_scope, the selector's parser): a scoped lane covers only its tagged goals."""
    from directive_mix_check import focus_directive as _focus
    raw = _rt.rt_call("GET", "/v1/team-state/read",
                      query={"field": "strategic_focus", "json": "1"})
    focus = json.loads(raw)
    if not isinstance(focus, dict):
        return [], {}
    lanes, scope, _text = _focus({"strategic_focus": focus})
    return lanes, scope


def relief_verdicts(asps, pressure, now, lanes=None, whole=False):
    """{lane: verdict} (intake_pressure.focus_verdicts) for the focus lanes among `asps`,
    limited to `lanes` when given; with `whole`, for exactly `lanes` whether or not the
    directive names them, which is how a holder is judged on its own queue (hold_relief, the
    bite). {} while the queue is not pressured or relief is off. The one fail-open edge: a
    focus or a predicate that cannot be read leaves the queue-wide cap in force, which is
    how it stood before relief existed (I1)."""
    cfg = (pressure or {}).get("cfg") or {}
    if not _pressured(pressure) or not (cfg.get("focus_lane_relief") or {}).get("enabled"):
        return {}
    try:
        focus, scope = focus_directive()
        wanted = set(focus)
        if lanes is not None:
            wanted = set(lanes) if whole else wanted & set(lanes)
        if not wanted:
            return {}
        ready, active, terminal_dt = intake_pressure.predicates()
        return intake_pressure.focus_verdicts(sorted(wanted), asps, now=now, cfg=cfg, ready=ready,
                                              active=active, terminal_dt=terminal_dt, scope=scope)
    except Exception as e:  # noqa: BLE001 - relief is the extension; the cap is the base
        print(f"[groom] focus-lane relief unavailable ({type(e).__name__}: {e}): the "
              f"queue-wide pressure cap holds", file=sys.stderr)
        return {}


def owned_redetection_knobs():
    """The selector's owned_redetection knobs, read through its own overlay and coerced as its
    loader coerces them (goal-selector.load_owned_redetection_config), so the bite, the promote
    door and the floor agree on what a repeat-detection is. An absent block runs on the defaults,
    as the selector's does. A config that cannot be read switches the lane and its relief OFF and
    says so: the selector's loader fails open to its floor, but here relief is the extension and
    the pressure cap the base."""
    try:
        import _config_overlay
        block = _config_overlay.merged_config("aspirations.yaml").get("owned_redetection", {})
        knobs = dict(OWNED_REDETECTION_DEFAULTS)
        if isinstance(block, dict):
            for key, default in OWNED_REDETECTION_DEFAULTS.items():
                if block.get(key) is not None:
                    knobs[key] = type(default)(block[key])
        return knobs
    except Exception as e:  # noqa: BLE001 - relief is the extension; the cap is the base
        print(f"[groom] owned_redetection config unreadable ({type(e).__name__}: {e}): the "
              f"repeat-detection lane and its relief are off", file=sys.stderr)
        return dict(OWNED_REDETECTION_DEFAULTS, enabled=False)


def repeat_detection(goal, now, knobs):
    """The recheck_marker state of this goal's progress_note when it carries an owned-redetection
    lift (at least min_agents DISTINCT agents re-detected it within window_days), else None. The
    selector's floor reads the same predicate on a PENDING owner and never reaches a candidate
    (collect_candidates keeps pending only), so a candidate owner meets the groomer or no one
    (g-115-12442)."""
    note = goal.get("progress_note")
    if not knobs["enabled"] or not isinstance(note, str):
        return None
    state = rm.lift_for(note, now=now.date(), min_agents=knobs["min_agents"],
                        window_days=knobs["window_days"])
    return state if state["lift"] else None


def _lift_why(state, knobs):
    return f"{', '.join(state['agents_in_window'])} re-detected within {knobs['window_days']} d"


def lane_relief(asps, holder, goal, verdicts):
    """The verdict of `holder`'s own queue (relief_verdicts) when it lets `goal` past the pressure
    cap, else None: the one question the candidate tier and the holding lane's closing half ask of a
    lane, so the two cannot disagree on a lane the focus-lane test holds."""
    asp = next((a for a in asps if a.get("id") == holder), None)
    verdict = verdicts.get(holder)
    return verdict if asp is not None and intake_pressure.relieves(verdict, asp, goal) else None


def candidate_relief(asps, holder, goal, pressure, now):
    """The relief that lifts the pressure cap off this candidate, else None: its focus lane's
    verdict, else {"kind": LIFT_RELIEF, "why"} when its own progress_note carries an
    owned-redetection lift. A HIGH candidate is never capped, so it never asks."""
    if not _pressured(pressure) or str(goal.get("priority") or "").upper() == "HIGH":
        return None
    verdict = lane_relief(asps, holder, goal, relief_verdicts(asps, pressure, now, lanes=[holder]))
    if verdict:
        return verdict
    knobs = owned_redetection_knobs()
    state = repeat_detection(goal, now, knobs)
    return {"kind": LIFT_RELIEF, "why": _lift_why(state, knobs)} if state else None


def hold_relief(asps, holder, goal, pressure, necessity, cites, cfg, now):
    """The relief that lifts the pressure cap off a promote of a candidate that holds other work
    (hold_reasons), else None. It asks what the hold proves: a HIGH or in-progress goal that waits on
    the candidate passes a promote of necessity blocker that cites that waiter (needed_by), and the
    tail of a nearly done aspiration passes necessity closing citing the aspiration that holds it,
    while that aspiration's own queue lets it past: the tail proves the aspiration is nearly done,
    not that it queues little, so the holder is judged as a focus lane is (lane_relief of its
    whole-lane verdict). Any other necessity meets the pressure cap as before, a HIGH candidate is
    never capped so it never asks, and a hold or a lane reading that cannot be made leaves the cap in
    force (one stderr line): relief is the extension, the cap is the base."""
    if (not _pressured(pressure) or str(goal.get("priority") or "").upper() == "HIGH"
            or necessity not in HOLD_NECESSITY.values()):
        return None
    try:
        why = hold_reasons(asps, closing_tail_knobs(cfg))[0].get(str(goal.get("id"))) or {}
        ids = _cite_ids(cites)
        if necessity == HOLD_NECESSITY["needed_by"]:
            named = [c for c in ids if c in why.get("needed_by", ())]
            if named:
                return {"kind": HOLD_RELIEF, "why": f"waited on by {', '.join(named)}"}
        if necessity == HOLD_NECESSITY["closing_tail"] and "closing_tail" in why and holder in ids:
            lane = lane_relief(asps, holder, goal,
                               relief_verdicts(asps, pressure, now, lanes=[holder], whole=True))
            if lane:
                tail = why["closing_tail"]
                return {"kind": HOLD_RELIEF,
                        "why": (f"closing tail of {holder} at ratio {tail['aspiration_ratio']} "
                                f"with {tail['open_goals']} open; {lane['why']}")}
    except Exception as e:  # noqa: BLE001 - relief is the extension; the cap is the base
        print(f"[groom] holding-lane relief unavailable ({type(e).__name__}: {e}): the "
              f"queue-wide pressure cap holds", file=sys.stderr)
    return None


def queue_short(pressure, rows):
    """How many ready goals the queue is short of its target now: target_depth_days of work at the
    fleet's completion rate, less the ready goals the intake-pressure reading counted, less every
    promote since that reading (`rows`, the ledger). None when there is no usable reading, which
    is not a short queue (guard-3024)."""
    reading = pressure or {}
    rate, ready = reading.get("completions_per_day"), reading.get("executable")
    taken = parse_naive_iso(reading.get("computed_at"))
    if (isinstance(rate, bool) or not isinstance(rate, (int, float))
            or not math.isfinite(rate) or rate <= 0
            or isinstance(ready, bool) or not isinstance(ready, int) or taken is None):
        return None
    since = sum(1 for r in rows if r.get("verdict") == "promote"
                and (parse_naive_iso(r.get("ts")) or taken) >= taken)
    return max(0, math.ceil(rate * reading["cfg"]["target_depth_days"]) - ready - since)


def flow_cap(cfg, pressure, rows, used):
    """(cap, flow) for a firing that has promoted `used`. promote_cap_per_firing is the floor;
    while the queue is short of its target (queue_short) the firing may fill the gap as well. So
    the limit still follows the goal flow and grows with the fleet (owner 2026-12-09), and goals
    filed straight into the queue use the room up. Until 2026-12-26 it was the completions
    alone: every goal finished licensed a promote while the filings had already replaced it,
    which is growth by design. No usable reading leaves the floor and flow None, so an unknown
    queue fails toward fewer promotes (guard-3024). Each agent counts under its own lock, so two
    agents promoting at once can each overrun the gap by the promote in flight."""
    floor = cfg["promote_cap_per_firing"]
    short = queue_short(pressure, rows)
    if short is None:
        return floor, None
    return max(floor, used + short), {"completions_per_day": pressure["completions_per_day"],
                                      "executable": pressure["executable"],
                                      "short_of_target": short}


def promote_budget(cfg, agent, now, pressure=None, relief=None, hold_rows=0):
    rows, malformed = read_promote_ledger()
    since = now - datetime.timedelta(hours=cfg["promote_window_hours"])
    used = promotes_in_window(rows, agent, since)
    cap, flow = flow_cap(cfg, pressure, rows, used)
    # A HIGH candidate promotes whatever `remaining` reads (owner 2026-10-28: HIGH is
    # never hidden for budget); its promotes still count in `used`.
    out = {"cap": cap, "used": used, "remaining": max(0, cap - used),
           "window_hours": cfg["promote_window_hours"], "since": _stamp(since),
           "high_uncapped": True, "ledger_malformed_rows": malformed}
    if flow:
        out["flow"] = flow
    if _pressured(pressure):
        # the queue holds its target: no non-HIGH candidate is promoted without a relief
        out["pressure"] = {"depth_days": pressure["depth_days"], "non_high_cap": 0,
                           "non_high_remaining": 0, "reason": pressure["reason"]}
        if relief:
            # a relieved lane's candidates meet `remaining`, the firing's own cap, instead
            out["pressure"]["focus_lane_relief"] = relief
        if hold_rows:
            # a row carrying hold_relief meets `remaining`, the firing's own cap, too: its promote
            # must name what the hold proves
            out["pressure"]["hold_relief_rows"] = hold_rows
    return out


def _age(goal):
    """What the bite orders on. Goal records carry created_at; `created` is read only
    for a record that predates it. None when the candidate is undated."""
    return goal.get("created_at") or goal.get("created")


def needed_now(goal):
    """An open goal that makes what it waits on needed now: it is HIGH, or somebody is working on it."""
    return goal.get("status") in WAITING_STATUSES and (
        goal.get("status") == "in-progress" or str(goal.get("priority") or "").upper() == "HIGH")


def waiters(asps, only=None):
    """{goal id: the sorted ids of the open goals (WAITING_STATUSES) that wait on it}: the one reading
    of "waits on" for the demote refusal (I7) and the bite's holding lane; `only` narrows whose waits
    count (needed_now). A wait can live in four fields (tree node dependency-edge-fields-reader-coverage)
    and this reads three: blocked_by, a string depends_on entry, and the goal_id of a
    goal_completed_after precondition (the selector's second sequencing edge, g-115-11884). A
    depends_on dict passes output and is no wait (guard-4554); an id in defer_reason prose is not parsed."""
    out = {}
    for asp in asps:
        for g in asp.get("goals") or []:
            if not isinstance(g, dict) or g.get("status") not in WAITING_STATUSES:
                continue
            if only is not None and not only(g):
                continue
            gid = str(g.get("id"))
            named = []
            for field in ("blocked_by", "depends_on"):
                value = g.get(field)
                named += value if isinstance(value, list) else [value]
            verification = g.get("verification")
            rows = verification.get("preconditions") if isinstance(verification, dict) else None
            named += [r.get("goal_id") for r in (rows if isinstance(rows, list) else ())
                      if isinstance(r, dict) and r.get("type") == "goal_completed_after"]
            for target in named:
                if isinstance(target, str) and target and target != gid:
                    out.setdefault(target, set()).add(gid)
    return {k: sorted(v) for k, v in out.items()}


_CH = None


def _consolidation_health():
    """consolidation-health.py, loaded once by path (the filename is hyphenated): the bite calls its
    nearly-done threshold and ratio instead of re-typing them, so the bite and the
    consolidation_health slot cannot disagree on which aspirations are nearly done."""
    global _CH
    if _CH is None:
        spec = importlib.util.spec_from_file_location(
            "_consolidation_health", SCRIPT_DIR / "consolidation-health.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _CH = mod
    return _CH


def closing_tail_knobs(cfg):
    """The closing-tail kind of the holding lane: consolidation-health's near_complete threshold and
    _completion_ratio (the stored progress ratio), and candidate_tier.closing_tail_max_open. Off,
    with the reason, when that knob is 0 or the predicate cannot be loaded (one stderr line): the
    order is the extension, the old order the base. The waits-on kind needs neither."""
    if not cfg["closing_tail_max_open"]:
        return {"enabled": False, "why": "candidate_tier.closing_tail_max_open is 0"}
    try:
        ch = _consolidation_health()
        return {"enabled": True, "threshold": ch._load_thresholds()[0],
                "max_open": cfg["closing_tail_max_open"], "ratio": ch._completion_ratio}
    except Exception as e:  # noqa: BLE001 - the order is the extension; the old order the base
        print(f"[groom] consolidation-health unavailable ({type(e).__name__}: {e}): the bite's "
              f"closing-tail lane is off", file=sys.stderr)
        return {"enabled": False, "why": f"consolidation-health unavailable: {type(e).__name__}"}


def hold_reasons(asps, closing=None):
    """({candidate id: why it holds other work}, [the nearly done aspirations holding a candidate]).
    `waited_on_by` lists the open goals that wait on the candidate (waiters()) and `needed_by` those
    of them that are needed_now; `closing_tail` marks a non-recurring candidate of a live aspiration
    whose closing["ratio"] reaches closing["threshold"] with at most closing["max_open"] open
    non-recurring goals. `closing` None or off: no closing_tail."""
    waits, needed = waiters(asps), waiters(asps, needed_now)
    on = bool(closing and closing.get("enabled"))
    out, tails = {}, []
    for asp in asps:
        goals = [g for g in asp.get("goals") or [] if isinstance(g, dict)]
        tail = None
        if on and asp.get("status") not in DEAD_ASP and not asp.get("archived"):
            ratio = closing["ratio"](asp)
            open_goals = sum(1 for g in goals
                             if not g.get("recurring") and g.get("status") not in NOT_OPEN)
            if ratio >= closing["threshold"] and open_goals <= closing["max_open"]:
                tail = {"aspiration_ratio": round(ratio, 3), "open_goals": open_goals}
        held = 0
        for g in goals:
            if g.get("status") != "candidate":
                continue
            gid = str(g.get("id"))
            why = {"waited_on_by": waits[gid]} if waits.get(gid) else {}
            if needed.get(gid):
                why["needed_by"] = needed[gid]
            if tail and not g.get("recurring"):
                why["closing_tail"] = tail
                held += 1
            if why:
                out[gid] = why
        if held:
            tails.append(dict(id=asp.get("id"), candidates=held, **tail))
    return out, tails


def build_bite(asps, agent, roster, mults, cfg, now, relief=None, focus=(), scope=None,
               lift=None, pressured=False, touches=None, closing=None, holder_test=None,
               shelved=None):
    """`lift` is the owned_redetection knobs (None: no repeat-detection lane); `pressured` is
    whether intake pressure holds, which decides which rows carry hold_relief and which
    lane rows carry `lift_relief`; `holder_test(asp, goal)` is whether the aspiration's own queue
    lets a closing-tail candidate past the pressure cap (None: it never does, so no row claims
    the closing relief). `touches`
    is {goal id: newest keep/demote ledger stamp} (ledger_touches); a goal's touch is the later
    of that and its legacy groom_touched_at field. `closing` is closing_tail_knobs() (None: the
    holding lane's closing-tail kind is off; its waits-on kind needs no knob). `shelved` is
    {goal id: shelve stamp} (ledger_shelved): a goal shelved at or after its newest touch is tier 3
    and is offered after every unread and kept candidate, the focus lane's included.
    A candidate no lane of this agent owns (affinity_tier is None) is offered as the "steal" tier when it
    is unread (no touch stamp) and has waited cfg["steal_after_hours"] (0: off): after every owned unread
    row, before every kept one, in a per-agent hash order, so a silent lane, a lane over its capacity and
    a pin to an agent outside the roster each reach a reader without a liveness input (g-353-13691)."""
    stale_before = now - datetime.timedelta(hours=cfg["touch_stale_hours"])
    steal_hours = cfg.get("steal_after_hours") or 0  # 0, or a cfg that predates the knob: tier off
    steal_before = now - datetime.timedelta(hours=steal_hours) if steal_hours else None
    focus = set(focus)

    def in_focus(asp, goal):  # a scoped lane (asp-NNN[tag:x]) leads with its covered goals only
        return _focus_scope.covers(asp.get("id"), goal.get("tags"), focus, scope)
    picked, total, visible, touched, in_flight, stealable = [], 0, 0, 0, 0, 0
    touch_of = {}  # goal id -> its touch stamp: the holding lane brings kept rows back oldest first
    for asp in asps:
        for goal in asp.get("goals") or []:
            if not isinstance(goal, dict) or goal.get("status") != "candidate":
                continue
            total += 1
            tier = affinity_tier(goal, agent, mults, roster)
            born = parse_naive_iso(_age(goal)) if tier is None and steal_before is not None else None
            if tier is None and (born is None or born > steal_before):
                continue
            stolen = tier is None  # no lane of this agent owns it, and it has waited the steal window
            if stolen:
                tier = STEAL_TIER
            else:
                visible += 1
            touched_at = parse_naive_iso(goal.get("groom_touched_at"))  # legacy goal-field stamp
            led = (touches or {}).get(goal.get("id"))
            if led is not None and (touched_at is None or led > touched_at):
                touched_at = led
            if stolen and touched_at is not None:
                continue  # only an unread row is stolen: a kept or shelved one returns by its own lane's timer
            if touched_at is not None and touched_at > stale_before:
                touched += 1  # another groomer (or this one) holds it this firing
                continue
            if verdict_refusal(goal, PROV_AUTHORITATIVE):
                in_flight += 1  # the verdict door exits 4 and stamps nothing: it would lead every bite
                continue
            # "~" sorts after every digit: an undated candidate is never "oldest". A stamp that
            # outlived the fence marks a kept goal, and False sorts first, so unread leads. A goal
            # shelved at or after its newest touch is tier 3: rank 2 puts it after every other row.
            repeat = repeat_detection(goal, now, lift) if lift and not stolen else None
            touch_of[str(goal.get("id"))] = touched_at
            shelved_at = (shelved or {}).get(goal.get("id"))
            on_shelf = shelved_at is not None and (touched_at is None or shelved_at >= touched_at)
            # a stolen row sorts by a per-agent hash, not by age: peers that steal in the same window
            # would otherwise all take the same oldest rows and groom each of them once per peer
            order = (hashlib.sha1(f"{agent}:{goal.get('id')}".encode("utf-8")).hexdigest() if stolen
                     else str(_age(goal) or "~"))
            stealable += stolen
            picked.append((2 if on_shelf else int(not in_focus(asp, goal)), touched_at is not None, tier,
                           order, str(goal.get("id")), asp, goal, repeat))
    # focus lane first, then unread before kept (above tier: below it the key would only break
    # ties inside one tier), then tier, age, id; a shelved candidate after all of them
    picked.sort(key=itemgetter(0, 1, 2, 3, 4))
    # : a candidate whose own progress_note carries an owned-redetection lift leads the
    # bite, whatever that order leaves behind the cut: the selector's floor never sees a candidate
    # owner, so the groomer is the only reader that can. The lane ADDS rows (at most groom_bite of
    # them, most agents first) and displaces none.
    leading = sorted((p for p in picked if p[7]),
                     key=lambda p: (-len(p[7]["agents_in_window"]), p[4]))[:cfg["groom_bite"]]
    # : then a candidate that holds other work, one an open goal waits on before one in
    # the tail of a nearly done aspiration. Inside each kind unread leads (the aspiration with the
    # fewest open goals first), then the row touched longest ago, whatever its aspiration: led by
    # the aspiration instead, the kept rows of the fewest-open aspiration would take the front of
    # every firing and starve the rest (rb-12972, rb-8680). These rows share the lift's groom_bite
    # and displace none.
    holds, tails = hold_reasons(asps, closing)
    room = max(0, cfg["groom_bite"] - len(leading))
    lifted = {p[4] for p in leading}

    def hold_key(p):
        why = holds[p[4]]
        kind = 0 if "waited_on_by" in why else 1
        return (kind, touch_of.get(p[4]) or datetime.datetime.min,
                why["closing_tail"]["open_goals"] if kind else 0, p[2], p[3], p[4])
    holding = sorted((p for p in picked if p[4] in holds and p[4] not in lifted and p[2] != STEAL_TIER),
                     key=hold_key)[:room]
    leading = leading + holding
    led = {p[4] for p in leading}
    cut = leading + [p for p in picked[:cfg["groom_bite"]] if p[4] not in led]
    rows = []
    for rank, _kept, tier, _created, _gid, asp, goal, repeat in cut:
        row = {
            "goal_id": goal.get("id"),
            "aspiration_id": asp.get("id"),
            "title": str(goal.get("title") or "")[:160],
            "work_class": goal.get("work_class"),
            "intended_agent": goal.get("intended_agent"),
            "created": _age(goal),  # the stamp the bite sorted on
            "tier": TIER_NAMES[tier],
            "focus_lane": in_focus(asp, goal),
            "product_outcome": bool(goal.get("product_outcome")),
            "recurring": bool(goal.get("recurring")),
            "moves_on_touch": (asp.get("id") == LEGACY_INBOX_ASP
                               and not goal.get("recurring")),
        }
        if goal.get("deferred_until"):
            row["deferred_until"] = goal["deferred_until"]
        owed = owed_outcomes(goal)
        if owed:
            row["owes"] = [f"{e.get('from_goal')}: {str(e.get('text') or '')[:160]}" for e in owed]
        if rank == 2:
            row["shelved"] = True  # tier 3: offered only when nothing unread or kept is left
        lane = (relief or {}).get(asp.get("id"))
        if intake_pressure.relieves(lane, asp, goal):
            row["lane_relief"] = lane["why"]  # a non-HIGH promote passes the pressure cap
        if repeat:
            row["recheck_lift"] = {"agents_in_window": repeat["agents_in_window"],
                                   "latest": repeat["latest"]}
            if (pressured and "lane_relief" not in row
                    and str(goal.get("priority") or "").upper() != "HIGH"):
                row["lift_relief"] = _lift_why(repeat, lift)  # the same pass, by repeat-detection
        if str(goal.get("id")) in holds:
            row["holds"] = holds[str(goal.get("id"))]
            if (pressured and "lane_relief" not in row and "lift_relief" not in row
                    and str(goal.get("priority") or "").upper() != "HIGH"):
                # the necessity classes a non-HIGH promote of it can name to pass the pressure cap:
                # a closing tail's only while its aspiration's own queue lets it past (holder_test)
                needs = [need for kind, need in HOLD_NECESSITY.items() if kind in row["holds"]
                         and (kind != "closing_tail" or (holder_test and holder_test(asp, goal)))]
                if needs:
                    row["hold_relief"] = needs
        rows.append(row)
    # §5: promote picks product_outcome-bearing candidates first. One whose deferred_until is still
    # ahead is left out, because the verdict door refuses its promote (); it stays in the
    # bite for a keep or a close.
    ready = [r for r in rows if not has_future_deferred_until(r, now)]
    promote_order = ([r["goal_id"] for r in ready if r["product_outcome"]]
                     + [r["goal_id"] for r in ready if not r["product_outcome"]])
    qualified = [p[4] for p in picked if p[4] in holds and p[2] != STEAL_TIER]
    shown = [p[4] for p in holding]

    def counts(kind):  # a row may hold both ways and then counts in both
        return {"qualified": sum(kind in holds[g] for g in qualified),
                "leading": sum(kind in holds[g] for g in shown)}
    tail_lane = (dict(counts("closing_tail"), enabled=True, threshold=closing["threshold"],
                      max_open=closing["max_open"], aspirations=tails)
                 if closing and closing.get("enabled")
                 else {"enabled": False, "why": (closing or {}).get("why", "not asked")})
    return {"bite": rows, "promote_order": promote_order, "candidates_total": total,
            "visible_to_agent": visible, "skipped_fresh_touch": touched,
            "skipped_in_flight": in_flight, "stealable": stealable,
            "holding_lane": {"room": room, "waits_on": counts("waited_on_by"),
                             "closing_tail": tail_lane}}


def cmd_bite(args):
    cfg, cfg_source = load_config()
    agent = _agent()
    now = _now()
    mults = load_role_multipliers()
    if args.roster:
        roster = [a.strip() for a in args.roster.split(",") if a.strip()]
    else:
        roster = sorted(mults)
    out = {"agent": agent, "source": args.source, "config": cfg,
           "config_source": cfg_source, "roster": roster,
           "in_roster": agent in roster,
           "top_classes": sorted(top_classes(mults.get(agent)))}
    asps = read_aspirations(args.source)
    pressure = pressure_state(now)
    relief = relief_verdicts(asps, pressure, now)
    try:
        focus, scope = focus_directive()
    except Exception as e:  # noqa: BLE001 - the order is the extension; the old order the base
        print(f"[groom] focus lanes unreadable ({type(e).__name__}: {e}): the bite orders "
              f"by tier then age", file=sys.stderr)
        focus, scope = [], {}
    out["focus_lanes"] = sorted(focus)
    out["focus_scope"] = {k: sorted(v) for k, v in scope.items()}
    lift = owned_redetection_knobs()
    own = {}  # holder -> its whole-lane verdicts, read once per holder

    def holder_test(asp, goal):
        lane = asp.get("id")
        if lane not in own:
            own[lane] = relief_verdicts(asps, pressure, now, lanes=[lane], whole=True)
        return lane_relief(asps, lane, goal, own[lane]) is not None
    ledger_rows = read_ledger()[0]
    out.update(build_bite(asps, agent, roster, mults, cfg, now, relief, focus, scope,
                          lift=lift if lift["enabled"] else None, pressured=_pressured(pressure),
                          touches=ledger_touches(ledger_rows), shelved=ledger_shelved(ledger_rows),
                          closing=closing_tail_knobs(cfg), holder_test=holder_test))
    out["owned_redetection"] = dict(lift, lane_rows=sum("recheck_lift" in r for r in out["bite"]))
    out["promote_budget"] = promote_budget(cfg, agent, now, pressure, relief,
                                           sum("hold_relief" in r for r in out["bite"]))
    print(json.dumps(out, indent=2))
    return RC_OK


# --- ledger -----------------------------------------------------------------

def ledger_path():
    return ct.ledger_path(Path(WORLD_DIR))


def read_ledger():
    """(rows, malformed_count) — every parseable §5 row of the world store, in file order: the
    single file, then its day segments (ct.ledger_paths)."""
    rows, malformed = [], 0
    for path in ct.ledger_paths(Path(WORLD_DIR)):
        part, bad = _read_ledger_file(path)
        rows += part
        malformed += bad
    return rows, malformed


def _read_ledger_file(path):
    rows, malformed = [], 0
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    malformed += 1
                    continue
                if isinstance(row, dict):
                    rows.append(row)
                else:
                    malformed += 1
    except FileNotFoundError:
        return [], 0
    return rows, malformed


def read_promote_ledger():
    """(rows, malformed_count) the promote caps count: the world ledger, then every agent-store
    ledger. A promote made with --source agent is ledgered by the daemon in the agent's own store
    (agents/<name>/candidate-grooming-ledger.jsonl), so a cap reading the world file alone counted
    none of an agent's promotes into its own queue (finding 2026-12-09 evening, item 2)."""
    from _paths import agents_root
    rows, malformed = read_ledger()
    rows = list(rows)
    for path in sorted(agents_root().glob("*/" + ct.LEDGER_NAME)):
        agent_rows, agent_malformed = _read_ledger_file(path)
        rows += agent_rows
        malformed += agent_malformed
    return rows, malformed


def ledger_touches(rows):
    """{goal id: newest touch} from keep, shelve and demote rows, which carry the stamp that the goal's
    groom_touched_at field used to hold (g-115-12913); the row's own ts when the stamp is absent."""
    touches = {}
    for row in rows:
        if row.get("verdict") not in LEDGER_ONLY + ("demote",):
            continue
        at = parse_naive_iso((row.get("evidence") or {}).get("groom_touched_at") or row.get("ts"))
        gid = row.get("goal_id")
        if at is not None and gid and (gid not in touches or at > touches[gid]):
            touches[gid] = at
    return touches


def ledger_shelved(rows):
    """{goal id: shelve stamp} for each goal whose newest keep, shelve or demote row is a shelve: tier 3
    (owner 2026-12-09). Of two rows with one stamp the later in the file wins."""
    newest = {}
    for row in rows:
        if row.get("verdict") not in LEDGER_ONLY + ("demote",):
            continue
        at = parse_naive_iso((row.get("evidence") or {}).get("groom_touched_at") or row.get("ts"))
        gid = row.get("goal_id")
        if at is not None and gid and (gid not in newest or at >= newest[gid][0]):
            newest[gid] = (at, row.get("verdict"))
    return {gid: at for gid, (at, verdict) in newest.items() if verdict == "shelve"}


def promotes_in_window(rows, agent, since):
    """This agent's grooming promotes at or after `since` (every agent's when `agent` is
    None). A row whose ts does not parse COUNTS — the cap fails closed, never open."""
    used = 0
    for row in rows:
        if row.get("verdict") != "promote" or (
                agent is not None and _agent_part(row.get("agent")) != _agent_part(agent)):
            continue
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        if evidence.get("promoted_by") in UNCAPPED_PROMOTERS:
            continue
        ts = parse_naive_iso(row.get("ts"))
        if ts is None or ts >= since:
            used += 1
    return used


def _row_digest(row):
    return hashlib.sha1(json.dumps(row, sort_keys=True).encode("utf-8")).hexdigest()


def sample_rows(rows, n):
    """A deterministic sample: the n rows with the lowest sha1 of their
    canonical JSON, so two readers of one ledger draw the same sample."""
    return sorted(rows, key=_row_digest)[:n]


def _parse_since(value):
    since = parse_naive_iso(value) if value else None
    if value and since is None:
        raise GroomError(RC_INVALID, f"--since {value!r} is not an ISO timestamp")
    return since


def matching_rows(rows, agent=None, verdict=None, since=None):
    """The ledger rows one read matches: the single definition of `matched`, shared by the reader
    and the coverage census so the two can never count a different population."""
    picked = []
    for row in rows:
        if agent and _agent_part(row.get("agent")) != _agent_part(agent):
            continue
        if verdict and row.get("verdict") != verdict:
            continue
        if since is not None:
            ts = parse_naive_iso(row.get("ts"))
            if ts is None or ts < since:
                continue
        picked.append(row)
    return picked


def ledger_page(picked, sample, limit):
    """The rows one read returns: a deterministic sample, else the newest `limit`."""
    return sample_rows(picked, sample) if sample else picked[-limit:]


def cmd_ledger(args):
    if args.coverage:
        return cmd_coverage(args)
    rows, malformed = read_ledger()
    picked = matching_rows(rows, args.agent, args.verdict, _parse_since(args.since))
    counts = {}
    for row in picked:
        counts[row.get("verdict")] = counts.get(row.get("verdict"), 0) + 1
    limit = LEDGER_DEFAULT_LIMIT if args.limit is None else args.limit
    page = ledger_page(picked, args.sample, limit)
    # : a page shorter than `matched` is a PARTIAL read, and nothing on the payload said so:
    # the default page and an explicit --limit below matched both cut the OLDEST rows, and a census
    # built on the page read ruled goals as never ruled. Mark it in the JSON and, unless the short
    # page was asked for as a sample, say so on stderr, where a caller that never reads `matched` sees it.
    truncated = len(page) < len(picked)
    out = {"ledger": str(ledger_path()), "total_rows": len(rows),
           "malformed_rows": malformed, "matched": len(picked), "truncated": truncated,
           "verdict_counts": counts, "rows": page}
    if truncated and not args.sample:
        print(f"[groom] ledger: {len(page)} of {len(picked)} matched rows returned (the newest "
              f"{limit}; the older rows are cut): pass --limit {len(picked)} or more to read them all",
              file=sys.stderr)
    print(json.dumps(out, indent=2))
    return RC_OK


def _box_local_snapshot(goal):
    """True for a goal GitDriftProbe filed for ONE box (BOX_LOCAL_SNAPSHOT_*)."""
    return (str(goal.get("origin_signal") or "").startswith(BOX_LOCAL_SNAPSHOT_SIGNAL)
            or BOX_LOCAL_SNAPSHOT_TITLE in str(goal.get("title") or ""))


def cmd_coverage(args):
    """The coverage census in one call (): how many HIGH candidates hold no ledger row in the
    window. The shape that made the hand-rolled count safe is fixed here, not chosen by the caller:
    every agent's rows (an --agent filter read 52 zero-row where the fleet read 40), the page limit
    lifted, `rows == matched` asserted, an old-id control (the window's oldest row, looked up in the
    page the count is built on), and a queue control: the queue read returned candidates of SOME
    priority, since an empty read would otherwise print a confident zero. A control that does not
    read makes the verdict UNCONTROLLED and the exit 1: that count is not a finding. A box-local
    snapshot is counted apart, not dropped."""
    for flag, given in (("--agent", args.agent), ("--verdict", args.verdict),
                        ("--sample", args.sample), ("--limit", args.limit)):
        if given:
            raise GroomError(RC_INVALID, f"--coverage fixes the safe shape (every agent's rows, "
                                         f"no page limit): drop {flag}")
    since = _parse_since(args.since)
    rows, malformed = read_ledger()
    window = matching_rows(rows, since=since)
    page = ledger_page(window, 0, len(window))
    have = {str(r.get("goal_id")) for r in page}
    dated = [(ts, r) for ts, r in ((parse_naive_iso(r.get("ts")), r) for r in window) if ts is not None]
    control = {"ok": False, "reason": "no dated ledger row in the window to control with"}
    if dated:
        oldest = min(dated, key=itemgetter(0))[1]
        control = {"goal_id": str(oldest.get("goal_id")), "ts": oldest.get("ts"),
                   "ok": str(oldest.get("goal_id")) in have}
    high, seen, candidates = [], set(), set()
    for asp in read_aspirations(args.source):
        for goal in asp.get("goals") or []:
            if isinstance(goal, dict) and goal.get("status") == "candidate" and goal.get("id"):
                candidates.add(goal["id"])
                if str(goal.get("priority") or "").upper() == "HIGH" and goal["id"] not in seen:
                    seen.add(goal["id"])
                    high.append(goal)
    zero = [g for g in high if str(g["id"]) not in have]
    local = sorted(str(g["id"]) for g in zero if _box_local_snapshot(g))
    other = sorted(str(g["id"]) for g in zero if not _box_local_snapshot(g))
    # the queue-side control: read_aspirations answers [] for an EMPTY body (_rt.tolerant_decode_aggregate
    # maps it to None, "valid state, not a source error"), so "no HIGH candidate" is a finding only
    # when the same read returned candidates of SOME priority
    failed = [name for name, ok in (("rows_equal_matched", len(page) == len(window)),
                                    ("old_id_control", control["ok"]),
                                    ("candidates_read", bool(candidates))) if not ok]
    controlled = not failed
    out = {"census": "HIGH candidates with no ledger row", "source": args.source,
           "scope": "every agent's rows", "since": args.since, "ledger": str(ledger_path()),
           "total_rows": len(rows), "malformed_rows": malformed, "matched": len(window),
           "rows_read": len(page), "rows_equal_matched": len(page) == len(window),
           "old_id_control": control, "candidates_read": len(candidates),
           "high_candidates": len(high), "zero_row": len(zero),
           "zero_row_box_local": len(local), "zero_row_ids": other, "zero_row_box_local_ids": local,
           "verdict": "CONTROLLED" if controlled else "UNCONTROLLED",
           "summary": (f"{len(zero)} of {len(high)} HIGH candidates have no ledger row"
                       f"{f' since {args.since}' if args.since else ''} "
                       f"({len(local)} of them box-local snapshots; candidates read, any priority: "
                       f"{len(candidates)})"
                       f"{'' if controlled else ' - UNCONTROLLED, not a finding'}")}
    print(json.dumps(out, indent=2))
    if not controlled:
        print(f"[groom] coverage: control(s) did not hold ({', '.join(failed)}), so the count "
              f"above is NOT a finding", file=sys.stderr)
        return RC_ERROR
    return RC_OK


# --- verdict ----------------------------------------------------------------

def validate_survivor(asps, survivor, goal_id):
    if survivor == goal_id:
        raise GroomError(RC_INVALID, "a candidate cannot merge into itself")
    copies = live_copies(asps, survivor)
    if not copies:
        raise GroomError(RC_INVALID, f"survivor {survivor} has no live copy in this store")
    status = copies[0][1].get("status")
    if status in TERMINAL_GOAL:
        raise GroomError(RC_INVALID, f"survivor {survivor} is {status}: merge folds into "
                                     f"a LIVE goal; a candidate whose work is already "
                                     f"done is close-moot")


def validate_rb(rb_id):
    """The rb entry must EXIST: a constructed id is refused ()."""
    if not re.fullmatch(r"rb-\d+", rb_id or ""):
        raise GroomError(RC_INVALID, f"--rb-id {rb_id!r} is not an rb-NNN id")
    try:
        rec = json.loads(_rt.rt_call("GET", "/v1/rb/read", query="id=" + rb_id))
    except _rt.RtError as e:
        if e.status == 404:
            raise GroomError(RC_INVALID, f"{rb_id} is not in the reasoning bank — "
                                         f"encode it first, then route")
        raise GroomError(RC_ERROR, f"reasoning-bank read failed: {e.body or e}")
    if not (isinstance(rec, dict) and rec.get("id") == rb_id):
        raise GroomError(RC_INVALID, f"reasoning-bank read did not return {rb_id}")


# --- cite resolution () ---------------------------------------------
# check_necessity proves a cite's SHAPE; the promote door hands it live_cite_resolver, which proves the
# id names a stored row. Each helper returns (unresolved, unread): unresolved ids no store holds, unread
# (id, why) pairs for ids a store could not be read to answer. A store that could not be read is never
# a verdict, because a channel-incomplete read gives a confident wrong "never existed" ().

def _queue_ids(asps):
    """Every aspiration id and goal id in a queue read, a superseded pointer included: a pointer
    is a row the id was real in."""
    ids = set()
    for a in asps:
        ids.add(a.get("id"))
        ids.update(g.get("id") for g in (a.get("goals") or []) if isinstance(g, dict))
    return ids


def _read_queue_archive(source):
    """A queue's archived aspirations: a bare list, where the live read is an envelope. A goal inside a
    completed, archived aspiration is absent from every live read (guard-1555). An empty answer is an
    unreadable store, not an empty archive, so it raises. json.loads, because tolerant_decode_* exits
    the process on bad JSON."""
    try:
        raw = _rt.aspirations_read(source=source, archive=True)
    except _rt.RtError as e:
        raise GroomError(RC_ERROR, f"{source} archive read failed: {e.body or e}")
    data = json.loads(raw)
    asps = data.get("aspirations") if isinstance(data, dict) else data
    asps = [a for a in (asps or []) if isinstance(a, dict)]
    if not asps:
        raise GroomError(RC_ERROR, f"{source} archive read returned no aspirations")
    return asps


def _resolve_queue_ids(ids, source, asps):
    """(unresolved, unread) for goal and aspiration ids: the live queue the door already read, then the
    other queue live, then each queue's archive, each read only while an id is still unplaced. A goal id
    in one agent's queue can repeat in another's, so this proves an id names SOME row, not which."""
    other = "agent" if source == "world" else "world"
    left = [i for i in ids if i not in _queue_ids(asps)]
    failed = []
    for label, load in ((f"{other} queue", lambda: read_aspirations(other)),
                        (f"{source} archive", lambda: _read_queue_archive(source)),
                        (f"{other} archive", lambda: _read_queue_archive(other))):
        if not left:
            break
        try:
            known = _queue_ids(load())
        except (GroomError, ValueError) as e:
            failed.append(f"{label}: {e}")
            continue
        left = [i for i in left if i not in known]
    if failed:
        return [], [(i, "; ".join(failed)) for i in left]
    return left, []


def _board_channels():
    """The board's real channels, the ones a post sits in: its channel list less the read-tracking
    sidecars and the archives (a read of a channel reaches that channel's own archive when its window
    calls for it). The channels a cite is usually on come first."""
    body = json.loads(_rt.rt_call("GET", "/v1/board/channels"))
    names = [c.get("name") for c in body["channels"] if isinstance(c, dict)]
    real = [n for n in names if n and not re.search(r"-(reads|archive)$", n)]
    first = [n for n in _BOARD_FIRST if n in real]
    return first + sorted(set(real) - set(first))


def _board_row_ids(body):
    """(ids, rows, readable) for one channel read: the id of each JSONL row. The daemon answers a
    channel with no live file in prose ("Channel 'x' is empty or does not exist."), which is zero
    rows; any other line that is not a JSON object makes the read unreadable."""
    ids, rows = set(), 0
    for line in str(body).splitlines():
        line = line.strip()
        if not line or line.startswith("Channel '"):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            return ids, rows, False
        if not isinstance(row, dict):
            return ids, rows, False
        rows += 1
        ids.add(row.get("id"))
    return ids, rows, True


def _resolve_board_ids(ids, now):
    """(unresolved, unread) for board message ids. An id carries its UTC time, so one read per channel
    from a little before the oldest cited id finds them all. A miss is a verdict only when every real
    channel read, the board answered with rows at all, and the id is younger than BOARD_LIVE_DAYS."""
    at = {}
    for i in ids:
        m = _MSG_AT_RE.match(i)
        try:
            at[i] = datetime.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
        except (AttributeError, ValueError):
            at[i] = None       # not a real time, so no post can carry this id
    unresolved = [i for i, t in at.items() if t is None]
    want = {i: t for i, t in at.items() if t is not None}
    if not want:
        return unresolved, []
    hours = max(3, math.ceil((now - min(want.values())).total_seconds() / 3600) + 3)
    try:
        channels = _board_channels()
    except (_rt.RtError, ValueError, KeyError, TypeError) as e:
        why = f"the board channel list could not be read: {getattr(e, 'body', None) or e}"
        return unresolved, [(i, why) for i in want]
    found, failed, rows = set(), [], 0
    for channel in channels:
        if not set(want) - found:
            break
        try:
            body = _rt.rt_call("GET", "/v1/board/read",
                               query={"channel": channel, "since": f"{hours}h", "json": "1"})
        except _rt.RtError as e:
            if e.status != 400:      # 400 is a name no post can be made in: nothing sits there
                failed.append(channel)
            continue
        got, n, readable = _board_row_ids(body)
        if not readable:
            failed.append(channel)
            continue
        rows += n
        found |= got & set(want)
    unread = []
    for i, t in want.items():
        if i in found:
            continue
        if failed:
            unread.append((i, f"{len(failed)} board channel read(s) failed"))
        elif not rows:
            unread.append((i, "the board read returned no rows at all"))
        elif now - t > datetime.timedelta(days=BOARD_LIVE_DAYS):
            unread.append((i, f"older than {BOARD_LIVE_DAYS} days, past the board's live files"))
        else:
            unresolved.append(i)
    return unresolved, unread


#: the live reader and the archive shard of each id kind the door resolves from a store of its own
_RECORD_STORES = {"rb": ("/v1/rb/read", "reasoning-bank-archive.jsonl"),
                  "guard": ("/v1/guard/read", "guardrails-archive.jsonl")}


def _read_archive_rows(name):
    """The rows of a world archive shard, the store copy refreshed first. The canonical readers answer
    not_found for an archived id (rb-7159), so an id the live read misses is looked up here."""
    from _fresh_read import read_jsonl_fresh
    return read_jsonl_fresh(Path(WORLD_DIR) / name, label="groom")


def _resolve_records(ids):
    """(unresolved, unread) for rb and guard ids: the live store by id, and on a 404 the archive shard.
    An empty shard cannot tell an absent id from a store that did not load, so that is unread."""
    unresolved, unread, shards = [], [], {}
    for i in ids:
        path, shard = _RECORD_STORES[i.split("-", 1)[0]]
        try:
            rec = json.loads(_rt.rt_call("GET", path, query="id=" + i))
        except _rt.RtError as e:
            if e.status != 404:
                unread.append((i, f"the store read failed: {e.body or e}"))
                continue
            if shard not in shards:
                try:
                    shards[shard] = _read_archive_rows(shard)
                except OSError:
                    shards[shard] = []
            if not shards[shard]:
                unread.append((i, f"{shard} read returned no rows"))
            elif not any(isinstance(r, dict) and r.get("id") == i for r in shards[shard]):
                unresolved.append(i)
            continue
        except ValueError:
            unread.append((i, "the store read did not parse"))
            continue
        if not (isinstance(rec, dict) and rec.get("id") == i):
            unresolved.append(i)
    return unresolved, unread


def live_cite_resolver(source, asps, now=None):
    """The resolver the promote door gives check_necessity: resolve(ids) -> (unresolved, unread).
    Goal and aspiration ids resolve in the queues, a message id on the board, an rb or guard id in its
    store or archive. asps is the live queue the door already read, so a live goal costs no read."""
    def resolve(ids):
        ids = list(dict.fromkeys(ids))
        queue = [i for i in ids if i.startswith(("g-", "asp-"))]
        board = [i for i in ids if i.startswith("msg-")]
        records = [i for i in ids if i.startswith(("rb-", "guard-"))]
        parts = (_resolve_queue_ids(queue, source, asps) if queue else ([], []),
                 _resolve_board_ids(board, now or _now()) if board else ([], []),
                 _resolve_records(records) if records else ([], []))
        bad = {i for unresolved, _ in parts for i in unresolved}
        why = {i: w for _, unread in parts for i, w in unread}
        return [i for i in ids if i in bad], [(i, why[i]) for i in ids if i in why]
    return resolve


def plan_rehome(asps, holder, goal, verdict, rehome_to):
    """None when nothing moves; else {"to": asp-id, "lane": how} or
    {"deferred": why}. Move-on-touch (I6) is for a verdict that writes the goal
    (not keep or shelve) on a NON-recurring goal currently in the legacy inbox —
    nothing else moves."""
    movable = (verdict not in LEDGER_ONLY and holder == LEGACY_INBOX_ASP
               and not goal.get("recurring"))
    if not movable:
        if rehome_to:
            raise GroomError(RC_INVALID, f"--rehome-to applies only to a verdict that writes the goal "
                                         f"on a non-recurring {LEGACY_INBOX_ASP} goal "
                                         f"(this one: {holder}, verdict {verdict})")
        return None
    live = {a.get("id"): a for a in asps
            if a.get("status") not in DEAD_ASP and not a.get("archived")}
    if rehome_to:
        if rehome_to == LEGACY_INBOX_ASP or rehome_to not in live:
            raise GroomError(RC_INVALID, f"--rehome-to {rehome_to} is not a live aspiration "
                                         f"other than {LEGACY_INBOX_ASP}")
        return {"to": rehome_to, "lane": "lane-matched"}
    inboxes = sorted(aid for aid, a in live.items() if a.get("triage_inbox") is True)
    if not inboxes:
        return {"deferred": "no-triage-inbox"}
    return {"to": inboxes[0], "lane": "triage-inbox"}


def note_block(verdict, agent, ts, evidence, survivor=None, rb_id=None):
    head = f"GROOM {verdict} ({ts}, {agent})"
    if verdict == "merge":
        return f"{head}: merged into survivor {survivor}. {evidence}"
    if verdict == "rb-route":
        return f"{head}: routed to {rb_id}. {evidence}"
    return f"{head}: {evidence}"


def _refusal_kind(err):
    try:
        body = json.loads(err.body) if isinstance(err.body, str) else (err.body or {})
    except ValueError:
        body = {}
    return body.get("error") if isinstance(body, dict) else None


_GFA = None


def _gfa():
    """goal-field-append.py's pure helpers (sentinel_for, has_sentinel_line),
    loaded once by path: imported, not re-typed, so the sentinel line this
    module writes and the one a retry looks for cannot fork. The filename is
    hyphenated, so it is not importable by name (store-field-append.py loads
    it the same way)."""
    global _GFA
    if _GFA is None:
        spec = importlib.util.spec_from_file_location(
            "_goal_field_append", SCRIPT_DIR / "goal-field-append.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _GFA = mod
    return _GFA


def write_status(goal_id, source, goal, new_status, block, verdict=None, evidence=None,
                 marker=None):
    """Status and note land in ONE write (the update-goal companion body), so
    a refusal leaves neither. Returns the warnings of a leg that did not confirm.

    WHERE THE NOTE GOES turns on whether the status leaves the goal open. A goal
    that stays open (promote, drain: -> pending) sends `block` as a progress_note
    companion, APPENDED in that write above the sentinel line `marker` names; its
    outcome_note is left alone, because the completed-not-closed slate admits any
    open goal with a non-empty one (g-115-12984). A terminal status keeps the
    outcome_note companion, which APPENDS too — the field-shrink guard refuses a
    note that would drop prior text (guard-5228).

    A daemon without the progress_note key ignores it and answers 200
    (guard-5505), so the stored goal in the answer is read back for the sentinel
    line. When it is missing the block goes in a second write, which is NOT atomic
    with the status: if that write fails the verdict stands, the failure returns
    as a warning (rc 7) carrying the retry command, and no §5 row holds the
    groomer's text either, so that retry is the only copy.

    `verdict` names the §5 ledger label when it is not the table default for
    this status (rb-route lands as `skipped`, whose default is close-moot); it
    rides the same body as ledger_verdict (g-353-166). `evidence` rides it as
    ledger_evidence: the drain stamps its promoted_by that way."""
    to_progress = new_status in OPEN_AFTER
    body = {"value": new_status}
    if to_progress:
        if not marker:
            raise GroomError(RC_ERROR, f"{goal_id}: no marker for the progress_note block")
        sentinel = _gfa().sentinel_for(marker)
        body["progress_note"] = f"{block}\n{sentinel}"
    else:
        prior = goal.get("outcome_note") or ""
        body["outcome_note"] = f"{prior}\n\n{block}" if prior else block
    if verdict and verdict != ct.ALLOWED_TRANSITIONS.get(new_status):
        body["ledger_verdict"] = verdict
    if evidence:
        body["ledger_evidence"] = evidence
    try:
        resp = _rt.aspirations_update_goal(goal_id, "status", body, source=source)
    except _rt.RtError as e:
        if _refusal_kind(e) in STALE_REFUSALS:
            raise GroomError(RC_STALE, f"{goal_id}: the write path refused {new_status} "
                                       f"({_refusal_kind(e)}) — re-bite")
        raise GroomError(RC_ERROR, f"{goal_id}: update-goal failed: {e.body or e}")
    stored = (resp or {}).get("goal") if isinstance(resp, dict) else None
    landed = (stored or {}).get("status")
    if landed != new_status:
        raise GroomError(RC_ERROR, f"{goal_id}: update-goal answered but the stored "
                                   f"status reads {landed!r}, not {new_status!r}")
    if not to_progress:
        return []
    kept = (stored or {}).get("progress_note")
    if isinstance(kept, str) and _gfa().has_sentinel_line(kept, sentinel):
        return []
    print(f"[groom] NOTE {goal_id}: the daemon did not store the progress_note companion "
          f"(older code; restart it with mind-api-start.sh --restart). Appending the block "
          f"in a second write.", file=sys.stderr)
    ok, detail = append_progress_block(source, goal_id, marker, block)
    if ok:
        return []
    return [f"progress_note block for {goal_id} not stored ({detail}); the verdict stands. "
            f"Retry, idempotent by marker: bash core/scripts/goal-field-append.sh --source "
            f"{source} {goal_id} progress_note {marker} {shlex.quote(block)}"]


def append_progress_block(source, goal_id, marker, text):
    """Append `text` to a goal's progress_note through goal-field-append (read,
    compose above the marker's sentinel, write, verify), idempotent per marker.
    Returns (ok, detail)."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "goal-field-append.py"), "--source", source,
         goal_id, "progress_note", marker, text],
        capture_output=True, text=True, cwd=str(SCRIPT_DIR.parent.parent))
    return proc.returncode == 0, (proc.stderr or proc.stdout or "").strip()[-300:]


def append_survivor_pointer(survivor, source, goal, evidence, ts):
    """I5 — the survivor gains an evidence pointer (idempotent per candidate)."""
    text = (f"MERGED IN by grooming ({ts}): candidate {goal.get('id')} "
            f"({str(goal.get('title') or '')[:120]}) folds into this goal. "
            f"Evidence: {evidence}")
    return append_progress_block(source, survivor, f"groom-merge-{goal.get('id')}", text)


def owed_outcomes(goal):
    """The outcomes other goals pushed into this one that it has not answered (goal-schemas.md,
    Deferred Outcomes)."""
    entries = goal.get(deferred_outcomes.FIELD)
    return [e for e in (entries if isinstance(entries, list) else [])
            if isinstance(e, dict) and not e.get("disposition")]


def hand_on_owed(survivor, source, goal):
    """A merged candidate's owed outcomes go to its survivor, which then answers them at its own
    close. Returns the warnings: a survivor that holds one already refuses it, and that is said."""
    warnings = []
    for entry in owed_outcomes(goal):
        fresh = {k: v for k, v in entry.items() if k not in deferred_outcomes.ANSWER_KEYS}
        try:
            _rt.aspirations_update_goal(survivor, deferred_outcomes.FIELD,
                                        {deferred_outcomes.APPEND_KEY: fresh}, source=source)
        except _rt.RtError as e:
            warnings.append(f"owed outcome of {entry.get('from_goal')} not handed to {survivor}: "
                            f"{e.body or e}")
    return warnings


def promote_lock_path(agent):
    return Path(WORLD_DIR) / f"candidate-grooming-promote-{_agent_part(agent)}.lock"


def _cite_ids(cites):
    """The ids --cites names, in order, blanks dropped."""
    return [c.strip() for c in (cites or "").split(",") if c.strip()]


def _blocker_refusal(goal_id, ids, asps):
    """Why a blocker promote is refused. A cited goal that is needed now and records no wait is named
    with the blocked_by it has, because a write of that field replaces the list."""
    for cite in ids:
        for _a, g in live_copies(asps, cite):
            if needed_now(g):
                return (f"--necessity blocker: {cite} does not record that it waits for {goal_id} "
                        f"(its blocked_by is {json.dumps(g.get('blocked_by') or [])}). If it cannot "
                        f"finish without {goal_id}, write that list with {goal_id} added (a write "
                        f"replaces it) and promote again; then no selector offers {cite} until "
                        f"{goal_id} is done")
    return ("--necessity blocker cites at least one live goal in this store that is HIGH or in "
            "progress and waits for this one. What a goal that can wait is waiting for can wait too")


def check_necessity(goal, necessity, cites, asps, now=None, resolve=None, short=False):
    """The NECESSITY line a promote carries, or None for a HIGH goal that names no class.
    Raises INVALID when a non-HIGH promote names no class, a class outside the list, no
    cite or a malformed one, or cites the goal itself; a blocker must cite a live goal that is
    needed_now and records that it waits for this one (waiters), and a closing promote a live
    aspiration. A supply promote's goal is not reducer-only, it cites a park post no older than
    SUPPLY_PARK_MAX_AGE_HOURS, and a goal routed to an agent needs a park post by that agent; while
    the queue is `short` of ready work (queue_short) it needs no park post, so a groomer fills the
    gap before a worker parks. With resolve (live_cite_resolver at the promote door, g-353-13765)
    every class also needs each cited id to name a stored record: an id that resolves nowhere raises
    INVALID naming it, and an id a store could not be read to answer raises ERROR. Without resolve
    the check is shape-only, which precheck-eval's supply test and the direct callers rely on."""
    if not necessity:
        if str(goal.get("priority") or "").upper() == "HIGH":
            return None
        listing = "; ".join(f"{k}: {v}" for k, v in NECESSITY_CLASSES.items())
        raise GroomError(RC_INVALID, f"a promote names why the goal is needed now: --necessity "
                                     f"<class> --cites <ids>. Classes: {listing}. Work that fits "
                                     f"none of them is nice-to-have: keep it, merge it into a "
                                     f"live goal, or close it moot")
    if necessity not in NECESSITY_CLASSES:
        raise GroomError(RC_INVALID, f"--necessity {necessity!r} is not one of "
                                     f"{', '.join(NECESSITY_CLASSES)}")
    ids = _cite_ids(cites)
    if not ids:
        raise GroomError(RC_INVALID, f"--cites is required with --necessity {necessity}: name "
                                     f"the goal, aspiration, board message, rb or guard id that "
                                     f"shows the need")
    bad = [c for c in ids if not CITE_RE.match(c)]
    if bad:
        raise GroomError(RC_INVALID, f"--cites {bad} are not goal, aspiration, board-message, "
                                     f"rb or guard ids")
    if goal.get("id") in ids:
        raise GroomError(RC_INVALID, "a promote cannot cite the goal it promotes")
    if necessity == "blocker":
        goal_id = str(goal.get("id"))
        if not set(ids) & set(waiters(asps, needed_now).get(goal_id, ())):
            raise GroomError(RC_INVALID, _blocker_refusal(goal_id, ids, asps))
    if necessity == "closing":
        live = {a.get("id") for a in asps
                if a.get("status") not in DEAD_ASP and not a.get("archived")}
        if not any(c in live for c in ids):
            raise GroomError(RC_INVALID, "--necessity closing cites the live aspiration "
                                         "being closed")
    if (necessity == "supply"
            and str(goal.get("executable_by_role") or "").strip().lower() == "reducer"):
        raise GroomError(RC_INVALID, "--necessity supply: the goal declares "
                                     "executable_by_role=reducer, so no worker can take it")
    if necessity == "supply" and not short:
        now = now or _now()
        window = datetime.timedelta(hours=SUPPLY_PARK_MAX_AGE_HOURS)
        parked = set()
        for c in ids:
            m = _MSG_AT_RE.match(c)
            if m:
                at = datetime.datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
                if datetime.timedelta(0) <= now - at <= window:
                    parked.add(m.group(3))
        if not parked:
            raise GroomError(RC_INVALID, f"--necessity supply cites a worker Body's park post "
                                         f"(a board message id) from the last "
                                         f"{SUPPLY_PARK_MAX_AGE_HOURS} h: the queue is not short "
                                         f"of ready work")
        routed = str(goal.get("intended_agent") or "").strip().lower()
        if routed not in ("", "either", "any") and routed not in parked:
            raise GroomError(RC_INVALID, f"--necessity supply: the goal is routed to {routed} "
                                         f"and no cited park post is that agent's")
    if resolve is not None:
        unresolved, unread = resolve(ids)
        if unread:
            raise GroomError(RC_ERROR, "--cites could not be checked against the stores: "
                                       + "; ".join(f"{i} ({why})" for i, why in unread)
                                       + ". Nothing was written; run the promote again")
        if unresolved:
            raise GroomError(RC_INVALID, f"--cites {unresolved} name no stored record in this world: "
                                         f"goal and aspiration ids are looked up in the live and "
                                         f"archived queues, board messages in every channel, rb and "
                                         f"guard ids in their store and its archive. A cite shows the "
                                         f"need, so it names a record that exists")
    return f"NECESSITY {necessity} cites {','.join(ids)}"


def deferred_gate(goal, goal_id, override, dry_run, now):
    """The promote door's date test (). A candidate whose deferred_until is later than
    `now` is refused with RC_DEFERRED unless `override` gives a reason; returns the sentence that
    records an override, else None. The predicate is the selector's own, so the door refuses exactly
    what the selector would not offer (an unparseable or timezone-aware value holds nothing there
    either). A dry run is judged the same and logs nothing."""
    until = goal.get("deferred_until")
    why = (override or "").strip()
    held = has_future_deferred_until(goal, now)
    if not dry_run:
        _gate_log(DEFERRED_GATE_ID, ("override" if why else "block") if held else "noop",
                  caller="groom.py verdict",
                  trigger_matched=f"deferred_until {until}" if held else None,
                  override_reason=why if held and why else None, extra={"goal_id": goal_id})
    if not held:
        return None
    if not why:
        raise GroomError(RC_DEFERRED,
                         f"{goal_id}: deferred_until {until} is later than now, so no selector "
                         f"collects the goal before then: a promote would spend a slot on nothing. "
                         f'Keep it (the date is its flip), or pass --override-deferred "<why>".')
    return f"Deferred-date override (deferred_until {until}): {why}."


def cmd_verdict(args):
    cfg, cfg_source = load_config()
    agent = _agent()
    verdict, goal_id, source = args.verdict, args.goal, args.source
    evidence = (args.evidence or "").strip()
    if verdict != "keep" and not evidence:
        raise GroomError(RC_INVALID, f"--evidence is required for {verdict} (I5)")
    if (verdict == "merge") != bool(args.survivor):
        raise GroomError(RC_INVALID, "--survivor is required for merge, and only merge")
    if (verdict == "rb-route") != bool(args.rb_id):
        raise GroomError(RC_INVALID, "--rb-id is required for rb-route, and only rb-route")
    if verdict != "promote" and (args.necessity or args.cites):
        raise GroomError(RC_INVALID, "--necessity and --cites apply only to promote")
    if args.override_deferred is not None and (verdict != "promote" or not args.override_deferred.strip()):
        raise GroomError(RC_INVALID, "--override-deferred applies only to promote and needs a reason")

    goal, provenance = reread(source, goal_id)
    if provenance == PROV_LOCAL_MIRROR:  # a plumbing fault, not a stale bite (guard-5093)
        raise GroomError(RC_ERROR, f"{goal_id}: store of record unreachable; the local "
                                   f"mirror cannot prove the goal is still a candidate")
    why = verdict_refusal(goal, provenance)
    if why:
        raise GroomError(RC_STALE, f"{goal_id}: {why}")
    if verdict == "shelve" and str(goal.get("priority") or "").upper() == "HIGH":
        raise GroomError(RC_INVALID, f"{goal_id}: a HIGH candidate is never shelved (tier 3 is the "
                                     f"work with no near-term need); promote it, merge it or close "
                                     f"it with evidence")
    # : below the read guards above (a mirror or stale read proves nothing about the date),
    # and above every check that counts or writes, so a refused promote spends no slot.
    deferred_note = (deferred_gate(goal, goal_id, args.override_deferred, args.dry_run, _now())
                     if verdict == "promote" else None)

    if verdict in ("merge", "close-moot", "rb-route"):
        # : a protect_class goal is not closed moot by a groom verdict (only the goal's own
        # executor may close it). Refused BEFORE the re-home below, which would otherwise move it first.
        from gates.protected_close import evaluate as _protect_eval
        protected = _protect_eval(goal, VERDICT_STATUS[verdict])
        if protected:
            raise GroomError(RC_INVALID, protected["message"])

    asps = read_aspirations(source)
    copies = live_copies(asps, goal_id)
    holder = copies[0][0].get("id") if copies else None
    if verdict == "merge":
        validate_survivor(asps, args.survivor, goal_id)
    if verdict == "rb-route":
        validate_rb(args.rb_id)
    now = _now()
    pressure = pressure_state(now) if verdict == "promote" else None
    necessity = (check_necessity(goal, args.necessity, args.cites, asps, now,
                                 resolve=live_cite_resolver(source, asps),
                                 short=bool(queue_short(pressure, read_promote_ledger()[0])))
                 if verdict == "promote" else None)
    if necessity:
        evidence = f"{necessity}. {evidence}"
    move = plan_rehome(asps, holder, goal, verdict, args.rehome_to)

    ts = _stamp(now)
    result = {"goal_id": goal_id, "verdict": verdict, "agent": agent, "from_asp": holder,
              "config_source": cfg_source, "rehome": move, "dry_run": args.dry_run,
              "warnings": []}
    if necessity:
        result["necessity"] = necessity

    if verdict in LEDGER_ONLY:
        # A keep or a shelve changes nothing on the goal, so it writes no goal field: its ledger row
        # carries the touch stamp the bite reads (). The goal-field stamp was a whole-store
        # rewrite under the fleet-wide store lock, and a 20-verdict sweep held that lock about
        # half the time (2026-11-22, 15 of its 20 verdicts were keeps).
        if not args.dry_run and not ct.append_ledger(
                Path(WORLD_DIR), goal_id=goal_id, new_status="candidate", agent=agent,
                verdict=verdict, evidence={"groom_touched_at": ts, "note": evidence}):
            raise GroomError(RC_ERROR, f"{goal_id}: the {verdict}'s ledger row was not appended, so "
                                       f"no touch is recorded; run the verdict again")
        return _finish(result)

    block = note_block(verdict, agent, ts, evidence, args.survivor, args.rb_id)
    if verdict == "promote":
        if deferred_note:  # the override rides the progress_note and the §5 row's evidence
            block = f"{block} {deferred_note}"
            result["deferred_override"] = deferred_note
        result["product_outcome"] = bool(goal.get("product_outcome"))
        _promote(cfg, agent, now, goal_id, source, goal, block, move, result, args.dry_run,
                 pressure, candidate_relief(asps, holder, goal, pressure, now)
                 or hold_relief(asps, holder, goal, pressure, args.necessity, args.cites, cfg, now))
    elif not args.dry_run:
        _move_then_write(goal_id, source, goal, VERDICT_STATUS[verdict], block, move, verdict, result)
    if args.dry_run:
        return _finish(result)

    if verdict == "merge":
        ok, detail = append_survivor_pointer(args.survivor, source, goal, evidence, ts)
        if not ok:
            result["warnings"].append(f"survivor pointer on {args.survivor} not confirmed: {detail}")
        result["warnings"].extend(hand_on_owed(args.survivor, source, goal))
    return _finish(result)


def _move_then_write(goal_id, source, goal, new_status, block, move, verdict, result):
    """MOVE FIRST, then write the verdict onto the moved copy. The other order
    cannot work for merge: the verdict makes the candidate `superseded`, and a
    rehome moves only a live copy. Writing after the move is safe because
    every write-path lookup prefers the non-superseded copy over the pointer
    the move leaves behind (aspirations_write._find_goal). A failed move is a
    warning, not a refusal — the verdict still lands, in place."""
    if move and move.get("to"):
        try:
            moved = _rt.aspirations_rehome_goal(goal_id, move["to"], source=source,
                                                reason=f"move-on-touch on {verdict} (g-353-65)")
            move["result"] = moved
            if not (isinstance(moved, dict) and moved.get("ok")):
                result["warnings"].append(f"re-home to {move['to']} not confirmed: {moved}")
        except _rt.RtError as e:
            result["warnings"].append(f"re-home to {move['to']} failed: {e.body or e}")
    result["warnings"].extend(write_status(goal_id, source, goal, new_status, block, verdict,
                                           marker=f"groom-{verdict}-{goal_id}"))


def _relief_words(relief):
    """(the promote_budget key, the phrase a refusal names the relief by, the sentence a promote's
    note ends with) of the relief candidate_relief or hold_relief returned."""
    why, kind = relief["why"], relief.get("kind")
    if kind == LIFT_RELIEF:
        return ("owned_redetection_relief", f"owned-redetection relief ({why})",
                f"Owned-redetection relief ({why}).")
    if kind == HOLD_RELIEF:
        return ("holding_lane_relief", f"holding-lane relief ({why})",
                f"Holding-lane relief ({why}).")
    return ("focus_lane_relief", f"focus-lane relief ({relief['lane']}: {why})",
            f"Focus-lane relief ({relief['lane']}): {why}.")


def _promote(cfg, agent, now, goal_id, source, goal, block, move, result, dry_run,
             pressure=None, relief=None):
    """The HARD cap: count, move and write under one per-agent lock, so the
    count a promote is admitted on is the count it is written against. While the
    queue holds its target of ready work a non-HIGH candidate's cap is 0,
    unless `relief` (candidate_relief: a focus lane's verdict, or an owned-redetection
    lift; hold_relief: a hold the promote's necessity proves) lifts it: then only the firing's
    own cap binds. A HIGH candidate is never
    capped (owner 2026-10-28), but its promote still counts against the cap every
    other candidate meets."""
    from _fileops import acquire_lock, release_lock
    lock = promote_lock_path(agent)
    acquire_lock(str(lock), timeout=60, stale_seconds=120)
    try:
        rows, _malformed = read_promote_ledger()
        since = now - datetime.timedelta(hours=cfg["promote_window_hours"])
        used = promotes_in_window(rows, agent, since)
        cap, flow = flow_cap(cfg, pressure, rows, used)
        high = str(goal.get("priority") or "").upper() == "HIGH"
        held = _pressured(pressure) and not high and not relief
        words = _relief_words(relief) if relief else None
        if held:
            cap = 0
        result["promote_budget"] = {"cap": cap, "used_before": used,
                                    "window_hours": cfg["promote_window_hours"],
                                    "since": _stamp(since)}
        if flow:
            result["promote_budget"]["flow"] = flow
        if held:
            result["promote_budget"]["pressure"] = pressure["reason"]
        if relief:
            result["promote_budget"][words[0]] = relief["why"]
        if high:
            result["promote_budget"]["high_uncapped"] = True
        if used >= cap and not high:
            why = ""
            if held:
                depth = pressure["depth_days"]
                queued = (f"{depth} days of work queued" if depth is not None
                          else "unbounded: nothing completed in the window")
                target = pressure["cfg"]["target_depth_days"]
                why = (f"; the queue already holds its target of ready work ({queued}, target "
                       f"{target:g}): keep it parked. {intake_route.HIGH_MEANS}")
            elif relief:
                why = (f"; {words[1]} lifted the intake-pressure cap, so only this firing's own "
                       f"cap binds")
            raise GroomError(RC_CAP, f"promote cap reached: {used}/{cap} promotes by "
                                     f"{agent} since {_stamp(since)} (this firing){why}")
        if not dry_run:
            if relief:  # rides the goal's progress_note AND the §5 row's evidence.progress_note
                block = f"{block} {words[2]}"
            _move_then_write(goal_id, source, goal, "pending", block, move, "promote", result)
    finally:
        release_lock(str(lock))


def _finish(result):
    print(json.dumps(result, indent=2))
    if result["warnings"]:
        for w in result["warnings"]:
            print(f"[groom] WARN {w}", file=sys.stderr)
        return RC_PARTIAL
    return RC_OK


# --- demote -----------------------------------------------------------------

def demote_refusal(goal, asps, exempt_origins):
    """Why this goal may not be demoted, else None. Pure on its inputs."""
    if not goal:
        return "not found at the store of record"
    if goal.get("status") != DEMOTE_FROM:
        return f"status is {goal.get('status')!r}: only a pending goal is demoted"
    if goal.get("claimed_by"):
        return f"claimed by {goal.get('claimed_by')}: a goal someone holds is not parked"
    if str(goal.get("priority") or "").upper() == "HIGH":
        return "priority HIGH: a HIGH goal is never parked (§3a, owner 2026-10-28)"
    if goal.get("recurring"):
        return "recurring: a recurring goal never moves"
    if (goal.get("hypothesis_id")
            or str(goal.get("skill") or "").split()[:1] == ["/review-hypotheses"]):
        return "a resolve goal stays visible (g-353-185)"
    head = str(goal.get("origin_signal") or "").split(":")[0].strip()
    if head in exempt_origins:
        return f"origin {head!r} is a lane the routing gate never parks (I3)"
    if owner_asked(goal):
        return "it holds a piece of what the owner asked for, and nobody picks a parked goal up"
    if "user" in (goal.get("participants") or []):
        return "it waits on the owner, and an owner's goal is not parked"
    waiting = waiters(asps).get(str(goal.get("id")))
    if waiting:
        return (f"open goal(s) {', '.join(waiting[:5])} wait on it, and would then wait on a "
                f"goal no selector can see (I7)")
    return None


# --- the three tiers (owner 2026-12-09) ---------------------------------------

#: the statuses of tier 1, the committed open work (a recurring goal is a standing duty, in no tier)
COMMITTED_OPEN = ("pending", "in-progress", "blocked")
#: --list name -> the census key it lists
TIER_LISTS = {"tier2": "tier2_kept", "tier3": "tier3_shelved", "unread": "unread"}


def tier_census(asps, rows, now):
    """(counts, members) over one store's live goals. Tier 1 is the committed open work, tier 2 a
    candidate whose newest keep, shelve or demote row is a keep or a demote (or that carries only the
    legacy groom_touched_at stamp), tier 3 one whose newest such row is a shelve, and unread a
    candidate no groomer has touched. A tier is a groomer's verdict and never an age (guard-7567).
    Beside them, the ledger's verdicts of the last 24 h and 7 d by class."""
    shelved, touches = ledger_shelved(rows), ledger_touches(rows)
    counts = {"tier1_committed_open": 0, "tier2_kept": 0, "tier3_shelved": 0, "unread": 0,
              "candidates_total": 0}
    members = {key: [] for key in TIER_LISTS.values()}
    for asp in asps:
        for goal in asp.get("goals") or []:
            if not isinstance(goal, dict):
                continue
            status = goal.get("status")
            if status in COMMITTED_OPEN and not goal.get("recurring"):
                counts["tier1_committed_open"] += 1
                continue
            if status != "candidate":
                continue
            counts["candidates_total"] += 1
            gid = str(goal.get("id"))
            legacy = parse_naive_iso(goal.get("groom_touched_at"))
            at = shelved.get(gid)
            if at is not None and (legacy is None or at >= legacy):
                key = "tier3_shelved"
            elif legacy is not None or gid in touches:
                key = "tier2_kept"
            else:
                key = "unread"
            counts[key] += 1
            members[key].append({"goal_id": gid, "aspiration_id": asp.get("id"),
                                 "priority": goal.get("priority"),
                                 "title": str(goal.get("title") or "")[:120]})
    flows = {"24h": {}, "7d": {}}
    undated = 0
    for row in rows:
        ts = parse_naive_iso(row.get("ts"))
        if ts is None:
            undated += 1
            continue
        for name, hours in (("24h", 24), ("7d", 168)):
            if now - datetime.timedelta(hours=hours) <= ts <= now:
                kind = str(row.get("verdict") or "?")
                flows[name][kind] = flows[name].get(kind, 0) + 1
    counts["verdicts"] = flows
    counts["ledger_rows_undated"] = undated
    return counts, members


def cmd_tiers(args):
    """Read-only. The sprint-planning tier lane reads it (owner 2026-12-09)."""
    try:
        import yaml
        with open(CONFIG_PATH, encoding="utf-8") as f:
            block = (yaml.safe_load(f) or {}).get("candidate_tier")
    except Exception as e:  # noqa: BLE001 - an unreadable config is loud
        raise GroomError(RC_ERROR, f"cannot read {CONFIG_PATH}: {e}")
    budget = block.get("tier2_budget") if isinstance(block, dict) else None
    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, int) or budget <= 0):
        raise GroomError(RC_ERROR, f"candidate_tier.tier2_budget must be a positive integer, got {budget!r}")
    asps = read_aspirations(args.source)
    if not asps:
        raise GroomError(RC_ERROR, f"the {args.source} store read returned no aspiration: an empty "
                                   f"read is not an empty tier")
    now = _now()
    rows, malformed = read_ledger()
    out, members = tier_census(asps, rows, now)
    out.update({"source": args.source, "now": _stamp(now), "ledger_rows": len(rows),
                "ledger_malformed": malformed, "tier2_budget": budget,
                "tier2_over_budget_by": (max(0, out["tier2_kept"] - budget) if budget else None)})
    if args.list:
        rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
        rows_ = sorted(members[TIER_LISTS[args.list]],
                       key=lambda r: (rank.get(str(r["priority"] or "").upper(), 3),
                                      str(r["aspiration_id"]), r["goal_id"]))
        out["list"] = {"tier": args.list, "shown": min(len(rows_), args.limit), "of": len(rows_),
                       "rows": rows_[:args.limit]}
    print(json.dumps(out, indent=2))
    return RC_OK


def _demote_resume_row(goal, goal_id, evidence):
    """True when a demote's status write already landed but its §5 row never did.

    A client timeout on a demote that committed leaves the goal a candidate
    carrying its own demote sentinel and no ledger row; the retry then answers
    rc 4 because demote_refusal admits only a pending goal (g-353-13565). This
    branch completes that row instead: the ledger row IS the groom_touched_at
    stamp, so no second goal-field write is owed (g-115-12913). Returns True only
    when a resume row was appended or already present — a parked goal carrying a
    DIFFERENT marker is still refused."""
    if not goal or goal.get("status") != "candidate":
        return False
    marker = f"groom-demote-{goal_id}"
    if not _gfa().has_sentinel_line(goal.get("progress_note") or "",
                                    _gfa().sentinel_for(marker)):
        return False
    rows, _ = read_ledger()
    if any(r.get("goal_id") == goal_id and r.get("verdict") == "demote" for r in rows):
        return False  # the row already exists; a plain refusal is the honest answer
    agent = _agent()
    if not ct.append_ledger(Path(WORLD_DIR), goal_id=goal_id, new_status="candidate",
                            agent=agent, verdict="demote", from_status=DEMOTE_FROM,
                            evidence={"note": evidence, "groom_touched_at": _stamp(_now()),
                                      "resumed": "g-353-13565"}):
        raise GroomError(RC_ERROR, f"{goal_id}: the resume ledger row was not appended")
    print(json.dumps({"goal_id": goal_id, "verdict": "demote", "agent": agent,
                      "resumed": True,
                      "note": "the status write had already landed; the §5 row is completed here"}))
    return True


def cmd_demote(args):
    """Park ONE pending goal back in the candidate tier, with its own §5 row."""
    agent = _agent()
    goal_id, source = args.goal, args.source
    evidence = (args.evidence or "").strip()
    if not evidence:
        raise GroomError(RC_INVALID, "--evidence is required for demote (I5): say why the "
                                     "goal is not needed now")
    route_cfg = intake_route.load_config(SCRIPT_DIR.parent.parent)
    if not route_cfg["enabled"]:
        raise GroomError(RC_INVALID, "candidate_tier.enabled is false: nothing grooms a "
                                     "candidate while the tier is off, so a demote would hide "
                                     "the goal for good (I1)")
    goal, provenance = reread(source, goal_id)
    if provenance == PROV_LOCAL_MIRROR:
        raise GroomError(RC_ERROR, f"{goal_id}: store of record unreachable; the local mirror "
                                   f"cannot prove the goal is still pending")
    asps = read_aspirations(source)
    # : a demote whose status write landed but whose §5 row never did (a
    # client timeout between the two) is completed here instead of answering rc 4.
    if _demote_resume_row(goal, goal_id, evidence):
        return RC_OK
    why = demote_refusal(goal, asps, route_cfg.get("exempt_origins") or frozenset())
    if why:
        stale = bool(goal) and goal.get("status") != DEMOTE_FROM
        raise GroomError(RC_STALE if stale else RC_INVALID, f"{goal_id}: {why}")
    copies = live_copies(asps, goal_id)
    ts = _stamp(_now())
    result = {"goal_id": goal_id, "verdict": "demote", "agent": agent,
              "aspiration_id": copies[0][0].get("id") if copies else None,
              "dry_run": args.dry_run, "warnings": []}
    if args.dry_run:
        return _finish(result)
    block = note_block("demote", agent, ts, evidence)
    marker = f"groom-demote-{goal_id}"
    try:
        result["warnings"].extend(write_status(goal_id, source, goal, "candidate", block,
                                               marker=marker))
    except GroomError as e:
        # Unlike a promote, whose §5 row the write path appends server-side, a demote's row
        # is appended HERE, so a transport timeout on a write that committed would leave the
        # goal parked with no row (measured 2026-11-13 on ). Read it back: the
        # write landed only if the goal is a candidate carrying this demote's sentinel line.
        if e.rc != RC_ERROR:
            raise
        landed, _prov = reread(source, goal_id)
        if not (landed and landed.get("status") == "candidate"
                and _gfa().has_sentinel_line(landed.get("progress_note") or "",
                                             _gfa().sentinel_for(marker))):
            raise
        result["warnings"].append(f"the status write answered with an error but read back "
                                  f"as landed ({e}); the stamp and the row follow")
    # a just-judged goal sorts with the kept ones, not ahead of the unread (): the
    # ledger row's stamp marks it, with no second store write ()
    if not ct.append_ledger(Path(WORLD_DIR), goal_id=goal_id, new_status="candidate",
                            agent=agent, verdict="demote", from_status=DEMOTE_FROM,
                            evidence={"note": evidence, "groom_touched_at": ts}):
        result["warnings"].append("demote ledger row was not appended")
    return _finish(result)


# --- drain ------------------------------------------------------------------

def _candidates(source):
    """[(aspiration id, goal)] for every candidate-status goal, from one live read."""
    return [(asp.get("id"), goal) for asp in read_aspirations(source)
            for goal in asp.get("goals") or []
            if isinstance(goal, dict) and goal.get("status") == "candidate"]


def cmd_drain(args):
    """§9 kill switch: every candidate -> pending in one pass, under no cap.

    Every queue is read BEFORE the first write, so an unreadable one leaves
    nothing half-drained. A write the store refuses is listed, not fatal, and the
    verdict is a FRESH read after the pass: exit 0 only when no candidate is left
    (one another groomer already moved is not left)."""
    agent = _agent()
    sources = ("world", "agent") if args.source == "all" else (args.source,)
    found = {source: _candidates(source) for source in sources}
    flag_on = bool(intake_route.load_config(SCRIPT_DIR.parent.parent)["enabled"])
    ts = _stamp(_now())
    result = {"agent": agent, "dry_run": not args.apply, "sources": list(sources),
              "flag_enabled": flag_on, "candidates": sum(map(len, found.values())),
              "by_aspiration": {}, "warnings": []}
    for source, rows in found.items():
        for asp_id, _goal in rows:
            key = f"{source}:{asp_id}"
            result["by_aspiration"][key] = result["by_aspiration"].get(key, 0) + 1
    if flag_on:
        print("[groom] NOTE candidate_tier.enabled is still true: new candidates keep "
              "arriving, so a drain now is a flush, not the kill switch. Set it false "
              "in core/config/aspirations.yaml first, then drain again.", file=sys.stderr)
    if not args.apply:
        result["would_promote"] = [g.get("id") for rows in found.values() for _a, g in rows]
        return _finish(result)

    result.update(promoted=[], refused=[], remaining=[])
    block = (f"KILL-SWITCH DRAIN ({ts}, {agent}): candidate_tier was switched off; "
             f"promoted to pending with no grooming verdict (§9)")
    for source, rows in found.items():
        for _asp_id, goal in rows:
            try:
                result["warnings"].extend(write_status(
                    goal.get("id"), source, goal, "pending", block, "promote",
                    {"promoted_by": DRAIN_PROMOTER}, marker=f"groom-drain-{goal.get('id')}"))
                result["promoted"].append(goal.get("id"))
            except GroomError as e:
                result["refused"].append({"goal_id": goal.get("id"), "rc": e.rc,
                                          "reason": str(e)})
    try:
        result["remaining"] = [g.get("id") for s in sources for _a, g in _candidates(s)]
    except GroomError as e:
        result["warnings"].append(f"verification read failed, drain not proven complete: {e}")
    if result["remaining"]:
        result["warnings"].append(
            f"{len(result['remaining'])} candidate(s) remain after the pass: "
            f"{', '.join(map(str, result['remaining'][:10]))}")
    return _finish(result)


# --- cli --------------------------------------------------------------------

def build_parser():
    ap = argparse.ArgumentParser(prog="groom.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("bite", help="this agent's grooming slice")
    b.add_argument("--source", default="world", choices=("world", "agent"))
    b.add_argument("--roster", help="comma-separated live roster (default: the "
                                    "agent_role_multipliers keys)")

    v = sub.add_parser("verdict", help="apply ONE ledgered verdict to ONE candidate")
    v.add_argument("--goal", required=True)
    v.add_argument("--verdict", required=True, choices=VERDICTS)
    v.add_argument("--evidence", help="required for every verdict except keep; a shelve's says what "
                                      "the goal asks for and what need would bring it back")
    v.add_argument("--survivor", help="merge: the live goal this candidate folds into")
    v.add_argument("--rb-id", dest="rb_id", help="rb-route: the reasoning-bank entry")
    v.add_argument("--rehome-to", dest="rehome_to",
                   help="move-on-touch lane target (default: the Triage Inbox)")
    v.add_argument("--necessity", choices=sorted(NECESSITY_CLASSES),
                   help="promote: why the goal is needed now (required unless HIGH)")
    v.add_argument("--cites", help="promote: comma-separated goal, aspiration, board-message, "
                                   "rb or guard ids that show the need")
    v.add_argument("--override-deferred", metavar="WHY",
                   help="promote: promote a candidate whose deferred_until is still ahead; the "
                        "reason is recorded on the goal")
    v.add_argument("--source", default="world", choices=("world", "agent"))
    v.add_argument("--dry-run", action="store_true")

    tr = sub.add_parser("tiers", help="read-only: the committed work, the kept, shelved and unread "
                                      "candidates, and the ledger's verdicts by class (owner 2026-12-09)")
    tr.add_argument("--source", default="world", choices=("world", "agent"))
    tr.add_argument("--list", choices=sorted(TIER_LISTS), help="also list one tier's goals")
    tr.add_argument("--limit", type=int, default=20, help="--list: the most goals shown")

    dm = sub.add_parser("demote", help="park ONE pending goal back in the candidate tier")
    dm.add_argument("--goal", required=True)
    dm.add_argument("--evidence", help="required: why the goal is not needed now")
    dm.add_argument("--source", default="world", choices=("world", "agent"))
    dm.add_argument("--dry-run", action="store_true")

    lg = sub.add_parser("ledger", help="read / sample the §5 verdict ledger; --coverage counts the "
                                       "HIGH candidates it holds no row for")
    lg.add_argument("--agent")
    lg.add_argument("--verdict", choices=VERDICTS + ("demote",))
    lg.add_argument("--since", help="ISO timestamp lower bound")
    lg.add_argument("--sample", type=int, default=0,
                    help="deterministic sample of N matching rows (oversight, I4)")
    lg.add_argument("--limit", type=int, default=None,
                    help=f"without --sample: the most recent N matching rows (default "
                         f"{LEDGER_DEFAULT_LIMIT}); `truncated` is true when fewer than `matched` "
                         f"come back")
    lg.add_argument("--coverage", action="store_true",
                    help="count the HIGH candidates with no ledger row in the --since window: every "
                         "agent's rows, no page limit, rows == matched asserted, an old-id control, a "
                         "queue control (takes no --agent, --verdict, --sample or --limit)")
    lg.add_argument("--source", default="world", choices=("world", "agent"),
                    help="--coverage: the queue whose candidates are counted")

    dr = sub.add_parser("drain", help="§9 kill switch: every candidate -> pending "
                                      "(a dry run unless --apply)")
    dr.add_argument("--apply", action="store_true", help="write; without it, only report")
    dr.add_argument("--source", default="all", choices=("world", "agent", "all"))
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    handler = {"bite": cmd_bite, "verdict": cmd_verdict, "ledger": cmd_ledger,
               "drain": cmd_drain, "demote": cmd_demote, "tiers": cmd_tiers}[args.cmd]
    try:
        return handler(args)
    except GroomError as e:
        print(json.dumps({"error": str(e), "rc": e.rc}), file=sys.stderr)
        return e.rc
    except _rt.RtError as e:
        print(json.dumps({"error": f"daemon: {e.body or e}", "rc": RC_ERROR}), file=sys.stderr)
        return RC_ERROR


if __name__ == "__main__":
    sys.exit(main())
