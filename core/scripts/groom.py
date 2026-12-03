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

WHERE THE AUDIT BLOCK GOES. A verdict that leaves the goal OPEN (promote, and the
drain) writes its block to progress_note, appended in the same status write; every
terminal verdict (merge, close-moot, rb-route) keeps writing outcome_note. The
completed-not-closed slate admits any open goal with a non-empty outcome_note, so a
promote that wrote one made every promoted goal read as finished work (g-115-12984).
The groomer's text stays in the §5 row too, as evidence.progress_note.

A PROMOTE NAMES WHY THE GOAL IS NEEDED (owner 2026-11-13: "make it harder to move things
from candidates into goals ... only make actual goals that we think we actually need"). A
non-HIGH promote carries --necessity, one class from NECESSITY_CLASSES, and --cites, the ids
that show it. The list has no class for nice-to-have work on purpose: that stays a candidate
(keep), folds into a live goal (merge), or closes (close-moot). The class and the ids ride the
promote's progress_note block as one NECESSITY line, so the §5 row's evidence.progress_note
carries them too and a reader counts promotes by class without a schema change. HIGH is exempt,
as it is from the cap (owner 2026-10-28: HIGH is never parked).

DEMOTE IS THE ONE WAY BACK, AND IT IS LEDGERED. §2's table had no pending -> candidate row and
the write path ledgers only a transition OUT of candidate, so every earlier move back was
recorded in nothing but its writer's own notes (rb-100525). `demote` parks ONE pending goal and
appends its own §5 row (verdict demote, from pending), the way keep appends its row. It refuses
every goal the routing gate would never have parked: a HIGH, recurring or resolve goal, a goal
on a detection or owner lane (exempt_origins, I3), a goal that waits on the owner, a goal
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
  1  error    daemon unreachable, unreadable config, unexpected failure
"""

import argparse
import datetime
import hashlib
import importlib.util
import json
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
from _dt import parse_naive_iso  # noqa: E402
from _paths import AGENT_NAME, META_DIR, WORLD_DIR  # noqa: E402
from _sweep_write_guard import PROV_AUTHORITATIVE, PROV_LOCAL_MIRROR, stale_candidate_reason  # noqa: E402
from gates import candidate_transition as ct  # noqa: E402
from gates import intake_route  # noqa: E402
import intake_pressure  # noqa: E402
import _focus_scope  # noqa: E402  (a scoped focus lane relieves only its covered goals)
import recheck_marker as rm  # noqa: E402  (the repeat-detection predicate the selector's floor reads)

RC_OK, RC_ERROR, RC_STALE, RC_CAP, RC_INVALID, RC_PARTIAL = 0, 1, 4, 5, 6, 7

#: §6 — the aspiration that involuntarily played inbox. Its NON-recurring goals
#: drain out move-on-touch; its recurring goals never move.
LEGACY_INBOX_ASP = "asp-115"
VERDICTS = ("promote", "merge", "rb-route", "close-moot", "keep")
#: verdict -> the status update-goal writes (keep writes no status)
VERDICT_STATUS = {"promote": "pending", "merge": "superseded",
                  "rb-route": "skipped", "close-moot": "skipped"}
#: statuses a verdict writes that leave the goal OPEN; their block goes to
#: progress_note, a terminal status keeps outcome_note (). A demote
#: writes candidate, which is open too.
OPEN_AFTER = ("pending", "candidate")
#: the necessity test on a non-HIGH promote (see the module docstring)
NECESSITY_CLASSES = {
    "owner": "the owner asked for it, or it delivers an outcome the owner named",
    "blocker": "a live open goal cannot finish without it (cite that goal)",
    "defect": "a measured defect that reaches users, money, security, safety or data",
    "closing": "remaining work of an aspiration being closed (cite the aspiration)",
    "detection": "restores or adds detection of a failure we cannot see today",
}
#: what --cites accepts: goal, aspiration, board-message, rb and guard ids
CITE_RE = re.compile(r"(g-\d+-\d+(?:-[a-z0-9]+)*|asp-\d+"
                     r"|msg-\d{8}-\d{6}-[a-z][a-z0-9-]*-\d+|rb-\d+|guard-\d+)\Z")
#: the one status a demote moves a goal from
DEMOTE_FROM = "pending"
#: §8 values, used only while the candidate_tier block is absent (B2 adds it).
#: promote_window_hours has its own default and no fallback to touch_stale_hours:
#: a fallback would let a change to the re-entry timer move the budget ().
SPEC_DEFAULTS = {"groom_bite": 20, "promote_cap_per_firing": 3,
                 "touch_stale_hours": 20, "promote_window_hours": 20}
CONFIG_PATH = SCRIPT_DIR.parent / "config" / "aspirations.yaml"
#: the selector's own owned-redetection knobs (aspirations.yaml owned_redetection): what counts
#: as a repeat-detection is decided once. test_goal_selector_owned_redetection pins this equal
#: to the selector's _OWNED_REDETECTION_DEFAULTS.
OWNED_REDETECTION_DEFAULTS = {"enabled": True, "min_agents": rm.DEFAULT_MIN_AGENTS,
                              "window_days": rm.DEFAULT_WINDOW_DAYS}
#: the `kind` of the relief candidate_relief returns for a repeat-detected owner (a focus-lane
#: verdict's kind is "closing" or "open")
LIFT_RELIEF = "owned_redetection"
#: §4 starvation fail-safe rows, §9 kill-switch drain rows and the priority-raise
#: rows (a HIGH priority write on a candidate, ) are not grooming
#: promotes, so none spends a groomer's cap. Separate stamps, not one: metric (e)
#: reads the starvation stamp alone, and a drain stamped as one would corrupt it.
STARVATION_PROMOTER = "starvation-failsafe"
DRAIN_PROMOTER = "kill-switch-drain"
UNCAPPED_PROMOTERS = (STARVATION_PROMOTER, DRAIN_PROMOTER, ct.PRIORITY_PROMOTER)
TERMINAL_GOAL = ("completed", "skipped", "expired", "superseded")
DEAD_ASP = ("completed", "retired")
#: the ledger reader's page when --limit is not passed: the newest N matching rows
LEDGER_DEFAULT_LIMIT = 50
#: GitDriftProbe (agent-watchdog.py) files one snapshot goal per BOX, and only that box's own probe can
#: retire it, so the coverage census counts it apart. Either marker names one: the signal is the prefix
#: of the probe's _origin_signal, the title is what a groomer reads.
BOX_LOCAL_SNAPSHOT_SIGNAL = "investigate:git-drift-detected-"
BOX_LOCAL_SNAPSHOT_TITLE = "git/capacity drift"
TIER_NAMES = {0: "intended_agent", 1: "role_top_class", 2: "hash_partition"}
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
    None while pressure is off, else {"state", "cap", "depth_days", "reason", "cfg"}. While
    `pressured`, a non-HIGH promote is capped at `cap`
    (promote_cap_under_pressure); a HIGH one is never capped, and neither is a
    candidate of a relieved focus lane (`cfg` carries the relief knobs)."""
    pcfg = intake_pressure.load_config(SCRIPT_DIR.parent.parent)
    if not pcfg["enabled"]:
        return None
    st = intake_pressure.current_state(WORLD_DIR, pcfg, now)
    return {"state": st["state"], "cap": pcfg["promote_cap_under_pressure"],
            "depth_days": st.get("depth_days"), "reason": st.get("reason"), "cfg": pcfg}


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


def relief_verdicts(asps, pressure, now, lanes=None):
    """{lane: verdict} (intake_pressure.focus_verdicts) for the focus lanes among `asps`,
    limited to `lanes` when given; {} while the queue is not pressured or relief is off.
    The one fail-open edge: a focus or a predicate that cannot be read leaves the
    queue-wide cap in force, which is how it stood before relief existed (I1)."""
    cfg = (pressure or {}).get("cfg") or {}
    if not _pressured(pressure) or not (cfg.get("focus_lane_relief") or {}).get("enabled"):
        return {}
    try:
        focus, scope = focus_directive()
        wanted = set(focus)
        if lanes is not None:
            wanted &= set(lanes)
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


def candidate_relief(asps, holder, goal, pressure, now):
    """The relief that lifts the pressure cap off this candidate, else None: its focus lane's
    verdict, else {"kind": LIFT_RELIEF, "why"} when its own progress_note carries an
    owned-redetection lift. A HIGH candidate is never capped, so it never asks."""
    if not _pressured(pressure) or str(goal.get("priority") or "").upper() == "HIGH":
        return None
    verdict = relief_verdicts(asps, pressure, now, lanes=[holder]).get(holder)
    asp = next((a for a in asps if a.get("id") == holder), None)
    if asp is not None and intake_pressure.relieves(verdict, asp, goal):
        return verdict
    knobs = owned_redetection_knobs()
    state = repeat_detection(goal, now, knobs)
    return {"kind": LIFT_RELIEF, "why": _lift_why(state, knobs)} if state else None


def promote_budget(cfg, agent, now, pressure=None, relief=None):
    rows, malformed = read_ledger()
    since = now - datetime.timedelta(hours=cfg["promote_window_hours"])
    used = promotes_in_window(rows, agent, since)
    cap = cfg["promote_cap_per_firing"]
    # A HIGH candidate promotes whatever `remaining` reads (owner 2026-10-28: HIGH is
    # never hidden for budget); its promotes still count in `used`.
    out = {"cap": cap, "used": used, "remaining": max(0, cap - used),
           "window_hours": cfg["promote_window_hours"], "since": _stamp(since),
           "high_uncapped": True, "ledger_malformed_rows": malformed}
    if _pressured(pressure):
        # every non-HIGH candidate gets the lower cap
        low = min(cap, pressure["cap"])
        out["pressure"] = {"depth_days": pressure["depth_days"], "non_high_cap": low,
                           "non_high_remaining": max(0, low - used),
                           "reason": pressure["reason"]}
        if relief:
            # a relieved lane's candidates meet `remaining`, the firing's own cap, not `low`
            out["pressure"]["focus_lane_relief"] = relief
    return out


def _age(goal):
    """What the bite orders on. Goal records carry created_at; `created` is read only
    for a record that predates it. None when the candidate is undated."""
    return goal.get("created_at") or goal.get("created")


def build_bite(asps, agent, roster, mults, cfg, now, relief=None, focus=(), scope=None,
               lift=None, pressured=False, touches=None):
    """`lift` is the owned_redetection knobs (None: no repeat-detection lane); `pressured` is
    whether intake pressure holds, which decides which lane rows carry `lift_relief`. `touches`
    is {goal id: newest keep/demote ledger stamp} (ledger_touches); a goal's touch is the later
    of that and its legacy groom_touched_at field."""
    stale_before = now - datetime.timedelta(hours=cfg["touch_stale_hours"])
    focus = set(focus)

    def in_focus(asp, goal):  # a scoped lane (asp-NNN[tag:x]) leads with its covered goals only
        return _focus_scope.covers(asp.get("id"), goal.get("tags"), focus, scope)
    picked, total, visible, touched, in_flight = [], 0, 0, 0, 0
    for asp in asps:
        for goal in asp.get("goals") or []:
            if not isinstance(goal, dict) or goal.get("status") != "candidate":
                continue
            total += 1
            tier = affinity_tier(goal, agent, mults, roster)
            if tier is None:
                continue
            visible += 1
            touched_at = parse_naive_iso(goal.get("groom_touched_at"))  # legacy goal-field stamp
            led = (touches or {}).get(goal.get("id"))
            if led is not None and (touched_at is None or led > touched_at):
                touched_at = led
            if touched_at is not None and touched_at > stale_before:
                touched += 1  # another groomer (or this one) holds it this firing
                continue
            if verdict_refusal(goal, PROV_AUTHORITATIVE):
                in_flight += 1  # the verdict door exits 4 and stamps nothing: it would lead every bite
                continue
            # "~" sorts after every digit: an undated candidate is never "oldest". A stamp that
            # outlived the fence marks a kept goal, and False sorts first, so unread leads.
            repeat = repeat_detection(goal, now, lift) if lift else None
            picked.append((not in_focus(asp, goal), touched_at is not None, tier,
                           str(_age(goal) or "~"), str(goal.get("id")), asp, goal, repeat))
    # focus lane first, then unread before kept (above tier: below it the key would only break
    # ties inside one tier), then tier, age, id
    picked.sort(key=itemgetter(0, 1, 2, 3, 4))
    # : a candidate whose own progress_note carries an owned-redetection lift leads the
    # bite, whatever that order leaves behind the cut: the selector's floor never sees a candidate
    # owner, so the groomer is the only reader that can. The lane ADDS rows (at most groom_bite of
    # them, most agents first) and displaces none.
    leading = sorted((p for p in picked if p[7]),
                     key=lambda p: (-len(p[7]["agents_in_window"]), p[4]))[:cfg["groom_bite"]]
    led = {p[4] for p in leading}
    cut = leading + [p for p in picked[:cfg["groom_bite"]] if p[4] not in led]
    rows = []
    for _rest, _kept, tier, _created, _gid, asp, goal, repeat in cut:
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
        lane = (relief or {}).get(asp.get("id"))
        if intake_pressure.relieves(lane, asp, goal):
            row["lane_relief"] = lane["why"]  # a non-HIGH promote passes the pressure cap
        if repeat:
            row["recheck_lift"] = {"agents_in_window": repeat["agents_in_window"],
                                   "latest": repeat["latest"]}
            if (pressured and "lane_relief" not in row
                    and str(goal.get("priority") or "").upper() != "HIGH"):
                row["lift_relief"] = _lift_why(repeat, lift)  # the same pass, by repeat-detection
        rows.append(row)
    # §5: promote picks product_outcome-bearing candidates first
    promote_order = ([r["goal_id"] for r in rows if r["product_outcome"]]
                     + [r["goal_id"] for r in rows if not r["product_outcome"]])
    return {"bite": rows, "promote_order": promote_order, "candidates_total": total,
            "visible_to_agent": visible, "skipped_fresh_touch": touched,
            "skipped_in_flight": in_flight}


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
    out.update(build_bite(asps, agent, roster, mults, cfg, now, relief, focus, scope,
                          lift=lift if lift["enabled"] else None, pressured=_pressured(pressure),
                          touches=ledger_touches(read_ledger()[0])))
    out["owned_redetection"] = dict(lift, lane_rows=sum("recheck_lift" in r for r in out["bite"]))
    out["promote_budget"] = promote_budget(cfg, agent, now, pressure, relief)
    print(json.dumps(out, indent=2))
    return RC_OK


# --- ledger -----------------------------------------------------------------

def ledger_path():
    return ct.ledger_path(Path(WORLD_DIR))


def read_ledger():
    """(rows, malformed_count) — every parseable §5 row, in file order."""
    rows, malformed = [], 0
    try:
        with open(ledger_path(), encoding="utf-8") as f:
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


def ledger_touches(rows):
    """{goal id: newest touch} from keep and demote rows, which carry the stamp that the goal's
    groom_touched_at field used to hold (g-115-12913); the row's own ts when the stamp is absent."""
    touches = {}
    for row in rows:
        if row.get("verdict") not in ("keep", "demote"):
            continue
        at = parse_naive_iso((row.get("evidence") or {}).get("groom_touched_at") or row.get("ts"))
        gid = row.get("goal_id")
        if at is not None and gid and (gid not in touches or at > touches[gid]):
            touches[gid] = at
    return touches


def promotes_in_window(rows, agent, since):
    """This agent's grooming promotes at or after `since`. A row whose ts does
    not parse COUNTS — the cap fails closed, never open."""
    used = 0
    for row in rows:
        if row.get("verdict") != "promote" or _agent_part(row.get("agent")) != _agent_part(agent):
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


def plan_rehome(asps, holder, goal, verdict, rehome_to):
    """None when nothing moves; else {"to": asp-id, "lane": how} or
    {"deferred": why}. Move-on-touch (I6) is for a NON-keep verdict on a
    NON-recurring goal currently in the legacy inbox — nothing else moves."""
    movable = (verdict != "keep" and holder == LEGACY_INBOX_ASP
               and not goal.get("recurring"))
    if not movable:
        if rehome_to:
            raise GroomError(RC_INVALID, f"--rehome-to applies only to a non-keep verdict "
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


def promote_lock_path(agent):
    return Path(WORLD_DIR) / f"candidate-grooming-promote-{_agent_part(agent)}.lock"


def check_necessity(goal, necessity, cites, asps):
    """The NECESSITY line a promote carries, or None for a HIGH goal that names no class.
    Raises INVALID when a non-HIGH promote names no class, a class outside the list, no
    cite or a malformed one, or cites the goal itself; a blocker must cite a live open
    goal, and a closing promote a live aspiration."""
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
    ids = [c.strip() for c in (cites or "").split(",") if c.strip()]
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
    if necessity == "blocker" and not any(
            g.get("status") in ("pending", "in-progress", "blocked")
            for c in ids if c.startswith("g-") for _a, g in live_copies(asps, c)):
        raise GroomError(RC_INVALID, "--necessity blocker cites at least one live open goal "
                                     "(pending, in-progress or blocked) in this store that "
                                     "cannot finish without this one")
    if necessity == "closing":
        live = {a.get("id") for a in asps
                if a.get("status") not in DEAD_ASP and not a.get("archived")}
        if not any(c in live for c in ids):
            raise GroomError(RC_INVALID, "--necessity closing cites the live aspiration "
                                         "being closed")
    return f"NECESSITY {necessity} cites {','.join(ids)}"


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

    goal, provenance = reread(source, goal_id)
    if provenance == PROV_LOCAL_MIRROR:  # a plumbing fault, not a stale bite (guard-5093)
        raise GroomError(RC_ERROR, f"{goal_id}: store of record unreachable; the local "
                                   f"mirror cannot prove the goal is still a candidate")
    why = verdict_refusal(goal, provenance)
    if why:
        raise GroomError(RC_STALE, f"{goal_id}: {why}")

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
    necessity = (check_necessity(goal, args.necessity, args.cites, asps)
                 if verdict == "promote" else None)
    if necessity:
        evidence = f"{necessity}. {evidence}"
    move = plan_rehome(asps, holder, goal, verdict, args.rehome_to)

    now = _now()
    ts = _stamp(now)
    result = {"goal_id": goal_id, "verdict": verdict, "agent": agent, "from_asp": holder,
              "config_source": cfg_source, "rehome": move, "dry_run": args.dry_run,
              "warnings": []}
    if necessity:
        result["necessity"] = necessity

    if verdict == "keep":
        # A keep changes nothing on the goal, so it writes no goal field: its ledger row carries
        # the touch stamp the bite reads (). The goal-field stamp was a whole-store
        # rewrite under the fleet-wide store lock, and a 20-verdict sweep held that lock about
        # half the time (2026-11-22, 15 of its 20 verdicts were keeps).
        if not args.dry_run and not ct.append_ledger(
                Path(WORLD_DIR), goal_id=goal_id, new_status="candidate", agent=agent,
                verdict="keep", evidence={"groom_touched_at": ts, "note": evidence}):
            raise GroomError(RC_ERROR, f"{goal_id}: the keep's ledger row was not appended, so "
                                       f"no touch is recorded; run the verdict again")
        return _finish(result)

    block = note_block(verdict, agent, ts, evidence, args.survivor, args.rb_id)
    if verdict == "promote":
        result["product_outcome"] = bool(goal.get("product_outcome"))
        pressure = pressure_state(now)
        _promote(cfg, agent, now, goal_id, source, goal, block, move, result, args.dry_run,
                 pressure, candidate_relief(asps, holder, goal, pressure, now))
    elif not args.dry_run:
        _move_then_write(goal_id, source, goal, VERDICT_STATUS[verdict], block, move, verdict, result)
    if args.dry_run:
        return _finish(result)

    if verdict == "merge":
        ok, detail = append_survivor_pointer(args.survivor, source, goal, evidence, ts)
        if not ok:
            result["warnings"].append(f"survivor pointer on {args.survivor} not confirmed: {detail}")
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


def _promote(cfg, agent, now, goal_id, source, goal, block, move, result, dry_run,
             pressure=None, relief=None):
    """The HARD cap: count, move and write under one per-agent lock, so the
    count a promote is admitted on is the count it is written against. Under
    intake pressure a non-HIGH candidate's cap is promote_cap_under_pressure,
    unless `relief` (candidate_relief: a focus lane's verdict, or an owned-redetection
    lift) lifts it: then only the firing's own cap binds. A HIGH candidate is never
    capped (owner 2026-10-28), but its promote still counts against the cap every
    other candidate meets."""
    from _fileops import acquire_lock, release_lock
    lock = promote_lock_path(agent)
    acquire_lock(str(lock), timeout=60, stale_seconds=120)
    try:
        rows, _malformed = read_ledger()
        since = now - datetime.timedelta(hours=cfg["promote_window_hours"])
        used = promotes_in_window(rows, agent, since)
        cap = cfg["promote_cap_per_firing"]
        high = str(goal.get("priority") or "").upper() == "HIGH"
        held = _pressured(pressure) and not high and not relief
        by_lift = bool(relief) and relief.get("kind") == LIFT_RELIEF
        if held:
            cap = min(cap, pressure["cap"])
        result["promote_budget"] = {"cap": cap, "used_before": used,
                                    "window_hours": cfg["promote_window_hours"],
                                    "since": _stamp(since)}
        if held:
            result["promote_budget"]["pressure"] = pressure["reason"]
        if relief:
            result["promote_budget"]["owned_redetection_relief" if by_lift
                                     else "focus_lane_relief"] = relief["why"]
        if high:
            result["promote_budget"]["high_uncapped"] = True
        if used >= cap and not high:
            why = ""
            if held:
                depth = pressure["depth_days"]
                queued = (f"{depth} days of work queued" if depth is not None
                          else "unbounded: nothing completed in the window")
                why = (f"; intake pressure ({queued}): a non-HIGH candidate promotes "
                       f"at most {cap} per firing")
            elif relief:
                what = (f"owned-redetection relief ({relief['why']})" if by_lift
                        else f"focus-lane relief ({relief['lane']}: {relief['why']})")
                why = (f"; {what} lifted the intake-pressure cap, so only this firing's own "
                       f"cap binds")
            raise GroomError(RC_CAP, f"promote cap reached: {used}/{cap} promotes by "
                                     f"{agent} since {_stamp(since)} (this firing){why}")
        if not dry_run:
            if relief:  # rides the goal's progress_note AND the §5 row's evidence.progress_note
                block = (f"{block} Owned-redetection relief ({relief['why']})." if by_lift
                         else f"{block} Focus-lane relief ({relief['lane']}): {relief['why']}.")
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
    if "user" in (goal.get("participants") or []):
        return "it waits on the owner, and an owner's goal is not parked"
    gid = goal.get("id")
    waiting = sorted({str(g.get("id")) for a in asps for g in (a.get("goals") or [])
                      if isinstance(g, dict) and g.get("id") != gid
                      and g.get("status") in ("pending", "in-progress", "blocked")
                      and gid in (list(g.get("blocked_by") or [])
                                  + list(g.get("depends_on") or []))})
    if waiting:
        return (f"open goal(s) {', '.join(waiting[:5])} wait on it, and would then wait on a "
                f"goal no selector can see (I7)")
    return None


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
    v.add_argument("--evidence", help="required for every verdict except keep")
    v.add_argument("--survivor", help="merge: the live goal this candidate folds into")
    v.add_argument("--rb-id", dest="rb_id", help="rb-route: the reasoning-bank entry")
    v.add_argument("--rehome-to", dest="rehome_to",
                   help="move-on-touch lane target (default: the Triage Inbox)")
    v.add_argument("--necessity", choices=sorted(NECESSITY_CLASSES),
                   help="promote: why the goal is needed now (required unless HIGH)")
    v.add_argument("--cites", help="promote: comma-separated goal, aspiration, board-message, "
                                   "rb or guard ids that show the need")
    v.add_argument("--source", default="world", choices=("world", "agent"))
    v.add_argument("--dry-run", action="store_true")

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
               "drain": cmd_drain, "demote": cmd_demote}[args.cmd]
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
