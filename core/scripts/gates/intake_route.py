"""Intake routing gate (, B2) — goal-intake-management.md §3 + §8.

The candidate tier's front door. A NEW goal is PARKED (status `candidate`,
groomed under spec §5) unless something says it is needed now: it is HIGH, or a
row below names a fact. Owner, 2026-12-26: "only commit to it if we actually need
it right, but the ideas should still go to parked and not committed". Until that
day an origin head this gate did not list was committed, so the label decided and
78 of 100 filings went straight into the work queue. Measured over the 72 h before
it: of the MEDIUM and LOW goals committed at filing 35 percent were done and 62
percent still sat in the queue, against 68 and 27 for HIGH. Of 150 of them read
blind, 60 were needed now, and this table commits 56 of those.

It is a MUTATOR in the daemon add-goal
battery, slotted right AFTER the origin-signal gate (whose Layer-D
auto-derive may have just filled origin_signal), at both write sites:

  - mind_api/src/endpoints/aspirations_write.py :: _run_add_goal_pipeline
  - mind_api/src/endpoints/aspirations_write.py :: add (per goal of a batch)

Every other site that appends a new goal calls it through _route_new_goal
(aspirations_write.py, and its CLI twin in aspirations.py).

THE TABLE (§3, BINDING):

  flag off                            -> the filer's status, else pending
  world-source user context           -> pending    (the owner never queues)
  owner_ask_provenance kind none      -> candidate  (P7: an owner label nothing backs,
                                                     HIGH included; the stamp is written
                                                     just before this gate, _goal_source)
  filed already over (completed, ...) -> as filed   (a record, never queue work)
  head in exempt_origins              -> pending    (a blocker, an alert from outside, a
                                                     waiting review; an owner head only when
                                                     the stamp shows the owner's own words; a
                                                     decomposition only of a goal that is, or
                                                     is being, split)
  a part or a leftover of a goal the owner asked for (decomposition:,
  residual:, successor:<goal>)        -> pending    (still the owner's ask: apply() marks it
                                                     kind inherited, _goal_source)
  HIGH                                -> pending    (owner 2026-10-28: HIGH is never parked)
  a resolve goal (hypothesis_id, or skill /review-hypotheses as its first
  token), or a recurring goal         -> pending    (g-353-185: time-gated; the tier has
                                                     no verdict for a cadence)
  `user` in participants              -> pending    (it waits on the owner, who cannot
                                                     answer what is out of sight)
  a seed of a NEW aspiration whose head is not in candidate_origins
                                      -> pending    (the aspiration passed its own gates and
                                                     its seeds are its plan)
  anything else                       -> candidate

The queue's load is not read here any more: parking is the default, so there is
nothing left for intake pressure to park. groom.py still reads it before a promote.

ONLY `candidate` CHANGES A GOAL. apply() writes the verdict back only when it
is "candidate"; every other verdict leaves the filer's status exactly as it
arrived (I2: creation is never refused, only routed). With the flag off no
verdict is ever "candidate", so nothing is written at all, which is what makes
flag-off byte-identical to the battery without this step. A goal filed as
`candidate` stays parked whatever the verdict: the filer asked for that.

CONFIG (§8): the `candidate_tier` block of core/config/aspirations.yaml is the
only source of the flag and of the two origin lists. A missing file, block or
`enabled` key reads as OFF, silently (rb-1918: a gate that ships before its flag
is turned on must read the missing key as False). A config that cannot be USED
also reads as OFF but says so on stderr, so it is not byte-identical to a flag
that is off (I1 fails open; guard-424, rb-6115): a file that cannot be read or
parsed, a document that is not a mapping, or an `enabled: true` whose origin
lists are not lists. Only a literal `enabled: true` turns the gate on.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional

import body_manners
from _goal_source import INHERITED, inherit_owner_ask, owner_label_unproven
from gates.closure_evidence import CARRIER_ID_RE  # the goal-id grammar has one home
from gates.origin_signal import world_user_context
# load_config parses the whole 214 KB core/config/aspirations.yaml on every add-goal:
# 0.564 s pure-Python against 0.038 s through libyaml, identical objects (measured
# 2026-10-28, ). _yaml_load says why it falls back.
from _yaml_load import safe_load as _yaml_safe_load  # type: ignore

CANDIDATE = "candidate"

#: a goal filed in one of these is a record of something over: parking it would reopen it.
#: "in-progress" is not here: nobody holds a goal that is being filed, and the no-claim sweep
#: turns such a goal into pending work minutes later, so the word would walk past this door
KEPT_STATUSES = frozenset({"completed", "skipped", "expired", "superseded", "decomposed"})

#: what the filer's word HIGH says, because HIGH is the one word that commits a goal here
#: (CLAUDE.md and cognitive-primitives-digest.md say it in the same words; a test holds them to it)
HIGH_MEANS = ("HIGH means needed now: somebody outside the fleet is being hurt, money, security or "
              "data is at risk, the owner asked for it, or work in flight cannot finish without it. "
              "The fleet's own tools: only when they have stopped work.")

#: owner heads: exempt only with a stamp that shows the owner's own words behind the label
#: (_goal_source.owner_label_unproven). A person at the session is not one who asked for this
#: goal: 278 of 278 such labels were accepted in the 72 h to 2026-12-26, and 7 of 34 read by
#: hand pointed to anything the owner had said. A label the stamp does not know
#: ("user_directive:<x>") has none, so it exempts nothing.
OWNER_HEADS = frozenset({"user_directive", "user_directed", "user-directed", "chat-goal"})

OFF: Dict[str, Any] = {
    "enabled": False,
    "candidate_origins": frozenset(),
    "exempt_origins": frozenset(),
}


def _degraded(cfg_path: Path, why: str) -> Dict[str, Any]:
    """OFF, with one stderr line saying why. The gate fails open (I1), but a config it
    could not use must not be byte-identical to a flag that is simply off (guard-424,
    rb-6115): once B6 flips the flag, a broken file would otherwise read as a kill
    switch nobody pulled."""
    print(f"[intake-route] WARN: {cfg_path.name} {why}: the candidate tier reads OFF "
          f"(I1, fail open)", file=sys.stderr)
    return dict(OFF)


def load_config(project_root, world_dir=None) -> Dict[str, Any]:
    """The `candidate_tier` block of core/config/aspirations.yaml, or OFF.

    OFF as well in a Mind with a body (g-386-07): a candidate waits for a groom pass, and
    there a goal its resident filed for itself was never offered (measured 2026-12-22)."""
    if body_manners.body_present(project_root):
        return dict(OFF)
    cfg_path = Path(project_root) / "core" / "config" / "aspirations.yaml"
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            doc = _yaml_safe_load(f)
    except FileNotFoundError:
        return dict(OFF)   # a config that predates the block: the documented dark default
    except Exception as exc:  # noqa: BLE001 - OSError, YAMLError, UnicodeDecodeError: all OFF
        return _degraded(cfg_path, f"cannot be read ({type(exc).__name__})")
    # This runs on EVERY add-goal, to read the flag, so a document that is not a
    # mapping (a list, a scalar) must read as OFF too and never raise (I1).
    if doc is not None and not isinstance(doc, dict):
        return _degraded(cfg_path, f"is a {type(doc).__name__}, not a mapping")
    block = (doc or {}).get("candidate_tier")
    if not isinstance(block, dict) or block.get("enabled") is not True:
        return dict(OFF)
    cand = block.get("candidate_origins")
    exempt = block.get("exempt_origins")
    if not isinstance(cand, list) or not isinstance(exempt, list):
        return _degraded(cfg_path, "enables the tier but its origin lists are not lists")
    cfg = {
        "enabled": True,
        "candidate_origins": frozenset(str(x) for x in cand),
        "exempt_origins": frozenset(str(x) for x in exempt),
        "world_dir": str(world_dir) if world_dir is not None else None,
    }
    return cfg


def _is_resolve_goal(goal: Dict[str, Any]) -> bool:
    """A resolve goal is time-gated by its own window: a candidate sits past
    resolves_by with no reviewer (g-353-185). The sq-009 handler files `skill`
    WITH args ("/review-hypotheses --hypothesis <id>"; 21 of 21 candidates on
    2026-10-06), so match its first token, never the whole string."""
    skill = str(goal.get("skill") or "").split()
    return bool(goal.get("hypothesis_id")) or skill[:1] == ["/review-hypotheses"]


def _is_high(goal: Dict[str, Any]) -> bool:
    return str(goal.get("priority") or "").upper() == "HIGH"


DECOMPOSITION_HEAD = "decomposition"
#: what a closed goal left open: the head names that goal, and often a word more. A worker's
#: `successor:<goal>` is the same thing; `successor:<asp>` names no goal
LEFTOVER_HEADS = ("residual", "successor")
UNREADABLE_PARENT = "unreadable"
#: a committed goal while /decompose splits it: the skill files the parts first and marks their
#: parent `decomposed` last, so that is the status the door sees
SPLITTING = frozenset({"pending", "in-progress", "blocked"})
_PART_ID = re.compile(r"-[a-z]$")


def _parent_id(goal: Dict[str, Any]) -> str:
    """The goal a `decomposition:<goal>` origin or a leftover's names, or "" for any other
    head."""
    head, _, rest = str(goal.get("origin_signal") or "").partition(":")
    if head == DECOMPOSITION_HEAD:
        return rest.strip()
    named = CARRIER_ID_RE.match(rest.strip()) if head in LEFTOVER_HEADS else None
    return named.group(0) if named else ""


def parent_goal(parent_id: str, config: Dict[str, Any], agent_name) -> Dict[str, Any]:
    """The record of `parent_id` in the world queue, then the agent's own, or {} when
    neither queue holds it or a read fails (a parent nobody can read earns no exemption
    and passes nothing on). A part of a part (`g-1-1-a`) was never filed: the goal
    it was cut from answers for it. Reads only for the heads that name a parent."""
    import json
    ids = [parent_id]
    while _PART_ID.search(ids[-1]):
        ids.append(ids[-1][:-2])
    paths = []
    if config.get("world_dir"):
        paths.append(Path(config["world_dir"]) / "aspirations.jsonl")
    if agent_name:
        try:
            from _paths import agent_dir  # type: ignore
            paths.append(Path(agent_dir(str(agent_name))) / "aspirations.jsonl")
        except Exception:  # noqa: BLE001 - an unresolvable agent dir reads as no queue
            pass
    for path in paths:
        found = {}
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    if ids[-1] not in line:   # cheap skip: most rows never name the parent
                        continue
                    try:
                        asp = json.loads(line)
                    except ValueError:
                        continue
                    for g in asp.get("goals", []) or []:
                        held = found.get(g.get("id"))
                        # a re-homed goal is stored twice: the copy that is not superseded is it
                        if g.get("id") in ids and (held is None or held.get("status") == "superseded"):
                            found[g["id"]] = g
        except Exception:  # noqa: BLE001 - fail closed on the exemption, never on the filing
            continue
        for one in ids:
            if one in found:
                return found[one]
    return {}


def _is_exempt(goal: Dict[str, Any], head: str, prov, parent_status: Optional[str],
               config: Dict[str, Any]) -> bool:
    if head not in config["exempt_origins"]:
        return False
    if head == DECOMPOSITION_HEAD:
        # parent_goal is what decompose-stamp.py writes on every part. A label typed by hand has
        # none (18 of the 21 such goals of December 2026) and commits nothing by itself.
        return parent_status in (None, "decomposed") or (
            parent_status in SPLITTING and goal.get("parent_goal") == _parent_id(goal))
    return head not in OWNER_HEADS or (isinstance(prov, dict) and not owner_label_unproven(prov))


def route_intake(goal: Dict[str, Any], *, config: Dict[str, Any],
                 user_context: bool, parent_status: Optional[str] = None,
                 seed: bool = False) -> str:
    """The status `goal` should be filed with: the §3 pseudocode, row for row.
    `parent_status` is the status of a decomposition: goal's parent. None means it was
    not read and keeps the label exempt; so does "decomposed", and a SPLITTING status when
    /decompose stamped the part. Any other takes the label away and the filing routes like
    any other (g-115-16777 item 4). `seed` marks a goal filed with the new aspiration
    that holds it."""
    status = goal.get("status")
    if not config.get("enabled"):
        return status or "pending"
    if user_context:
        return "pending"
    head = str(goal.get("origin_signal") or "").split(":")[0]
    if status in KEPT_STATUSES:
        return status
    # P7 (enforced 2026-12-01): a loop that writes an owner label nothing backs is parked
    # whatever its priority, because priority is the filer's word as much as the label is.
    prov = goal.get("owner_ask_provenance")
    kind = prov.get("kind") if isinstance(prov, dict) else None
    if kind == "none":
        return CANDIDATE
    if (kind == INHERITED or _is_exempt(goal, head, prov, parent_status, config) or _is_high(goal)
            or _is_resolve_goal(goal) or goal.get("recurring")
            or "user" in (goal.get("participants") or [])):
        return "pending"
    if seed and head not in config["candidate_origins"]:
        return "pending"
    return CANDIDATE


def way_back(goal_id: str, source: str = "world") -> str:
    """How a parked goal joins the queue when other work waits for it. The wait is a record that
    groom.py check_necessity reads, so this names no reason that is only words (guard-5593)."""
    queue = "" if source == "world" else f" --source {source}"
    return ("If work under way in this queue cannot finish without it, add it to the blocked_by of the "
            "goal that waits (a write replaces the list, so keep the ids in it), then promote it: "
            f"bash core/scripts/groom-verdict.sh{queue} --goal {goal_id} --verdict promote "
            "--necessity blocker --cites <that goal> --evidence \"<why>\".")


def parked_notice(goal: Dict[str, Any], source: str = "world") -> str:
    """What add-goal tells the filer of a goal it parked. The id is assigned after this."""
    if owner_label_unproven(goal.get("owner_ask_provenance")):
        return ("intake: parked as a candidate. Its label says the owner asked, but it quotes "
                "nothing the owner typed in this session and cites nothing that shows it. If they "
                "did ask, put their own words in the goal and promote it.")
    return ("intake: parked as a candidate. Nothing in it says it is needed now, so it is kept "
            "for grooming and not queued. If it is a step of a goal you hold, do it there. "
            + way_back("<its id>", source))


def apply(goal: Dict[str, Any], *, config: Dict[str, Any], source,
          agent_name, seed: bool = False) -> str:
    """Route one goal in place and return the verdict. Three things are written: the status
    "candidate"; the priority in capitals ("high" passes this door as HIGH, but the
    selector ranks a word it does not know as MEDIUM); and, on a part or a leftover of a goal
    the owner asked for, the mark that says so (_goal_source.inherit_owner_ask). The mark commits
    it here, and the residual-work gate and groom.py's demote read it later."""
    word = str(goal.get("priority") or "").strip().upper()
    if word in ("HIGH", "MEDIUM", "LOW"):
        goal["priority"] = word
    parent_status = None
    parent_id = _parent_id(goal)
    if parent_id and config.get("enabled"):
        parent = parent_goal(parent_id, config, agent_name)
        parent_status = str(parent.get("status") or UNREADABLE_PARENT)
        inherit_owner_ask(goal, parent, "a part or a leftover of")
    verdict = route_intake(goal, config=config,
                           user_context=world_user_context(source, agent_name),
                           parent_status=parent_status, seed=seed)
    if verdict == CANDIDATE:
        goal["status"] = CANDIDATE
    return verdict
