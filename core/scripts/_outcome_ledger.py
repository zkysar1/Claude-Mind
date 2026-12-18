#!/usr/bin/env python3
"""_outcome_ledger.py -- the ONE reader of the outcome ledger (world/knowledge/outcomes.yaml).

The ledger names what the fleet must DEMONSTRATE -- a capability proved at a
stated level -- rather than what it must finish. Schema, proof levels, consumers
and editing rules: core/config/conventions/outcome-ledger.md.

Every consumer reads through this module and none parses the file itself:
  * goal-selector.py         outcome_alignment criterion (proving lane raised,
                             gated lane lowered, while an outcome is OPEN)
  * gates/outcome_proof.py   the close gate every aspiration-completion path calls
  * outcome-ledger.py        status / why / validate

Contract: load() never raises. An ABSENT file is inert (present=False, no
outcomes). An unreadable one reports `error` and yields no outcomes, so each
consumer picks its own fail direction from one signal. Reads no env; every path
is an explicit argument, so the daemon can call it.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import yaml

LEDGER_FILENAME = "outcomes.yaml"
# Beside knowledge/beliefs.yaml: an existing world dir, so creating the ledger is not a
# new top-level world entry (the path-resolution L1 gate reserves those for the owner).
LEDGER_RELPATH = "knowledge/" + LEDGER_FILENAME
# Proof levels, weakest first. An outcome is OPEN while level < required_level.
LEVELS = ("unproven", "assumed", "instructed", "organic", "sustained")
LEVEL_RANK = {name: i for i, name in enumerate(LEVELS)}
OUTCOME_ID_RE = re.compile(r"^oc-\d{3,}$")
ASP_ID_RE = re.compile(r"^asp-\d+$")
LIVE_GOAL_STATUSES = frozenset({"pending", "in-progress"})
# : the goal field naming the outcome a goal exists to raise.
LINK_FIELD = "serves_outcome"
# : the queue a lane entry belongs to. The ledger is fleet-wide state
# (world/knowledge/outcomes.yaml), so an entry with no stated queue is a WORLD
# entry; an agent-queue aspiration that shares a bare id is then NOT gated by it.
DEFAULT_QUEUE = "world"
# Queue tokens the close gate accepts (an unknown token is rejected by it, so a
# typo never silently widens or narrows a lane).
VALID_QUEUES = frozenset({"world", "agent"})


class DuplicateLedgerKeyError(ValueError):
    """A YAML mapping repeated the same key — load() reports it, never swallows
    it: a duplicate key silently drops one of the two values (g-391-25)."""


class _DupKeyLoader(yaml.SafeLoader):
    """SafeLoader that RAISES on a duplicate mapping key instead of letting the
    last one overwrite the first (finding alpha-fec-schema-slips-quietly-ungate)."""


def _dup_key_construct_mapping(loader, node, deep=False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise DuplicateLedgerKeyError(
                f"duplicate ledger key {key!r} near line {key_node.start_mark.line + 1}: "
                f"a duplicated key silently drops one of the two values")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_DupKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _dup_key_construct_mapping)


def ledger_path(world_dir) -> Path:
    return Path(world_dir) / LEDGER_RELPATH


def _id_list(value) -> List[str]:
    """A list field as clean strings; a bare string counts as one entry."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [str(v).strip() for v in value
            if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v).strip()]


def level_rank(level) -> int:
    """Rank of a stated level. Unknown or missing counts as unproven (0)."""
    if level is None:
        return 0
    return LEVEL_RANK.get(str(level).strip().lower(), 0)


def required_rank(level) -> int:
    """Rank of a required level. Unknown or missing counts as the TOP level, so a
    typo keeps the outcome open (the conservative side) and validate names it."""
    top = len(LEVELS) - 1
    if level is None:
        return top
    return LEVEL_RANK.get(str(level).strip().lower(), top)


def normalize(raw: Dict[str, Any]) -> Dict[str, Any]:
    o = {
        "id": str(raw.get("id") or "").strip(),
        "statement": str(raw.get("statement") or "").strip(),
        "serves": str(raw.get("serves") or "").strip(),
        "required_level": raw.get("required_level"),
        "level": raw.get("level"),
        "acceptance": str(raw.get("acceptance") or "").strip(),
        "proven_by": _id_list(raw.get("proven_by")),
        "gates": _id_list(raw.get("gates")),
        "depends_on": _id_list(raw.get("depends_on")),
        "evidence": raw.get("evidence") if isinstance(raw.get("evidence"), list) else [],
        "updated": raw.get("updated"),
        # : the queue this entry's lanes live in. Absent = "world": the
        # ledger is world/knowledge/outcomes.yaml, fleet-wide state, so a bare
        # asp-NNN means the WORLD queue until an entry says otherwise.
        "queue": str(raw.get("queue") or "").strip().lower() or DEFAULT_QUEUE,
        # Per-entry schema flags (): load() records lane items that fail
        # ASP_ID_RE and an invalid queue instead of letting a comma string, an
        # upper-cased id or a typo pass the close gate silently. The close gate
        # surfaces them as warnings; validate() keeps its own full report.
        "flagged": [],
    }
    o["level_rank"] = level_rank(o["level"])
    o["required_rank"] = required_rank(o["required_level"])
    o["open"] = o["level_rank"] < o["required_rank"]
    for key in ("proven_by", "gates"):
        for item in _id_list(raw.get(key)):
            if not ASP_ID_RE.match(item):
                o["flagged"].append(
                    f"{key}: {item!r} is not an aspiration id (asp-NNN) — the lane is "
                    f"ungated by it until the id is fixed")
    if o["queue"] not in VALID_QUEUES:
        o["flagged"].append(
            f"queue: {o['queue']!r} is not one of {sorted(VALID_QUEUES)} — the entry's "
            f"lanes are counted in no queue until the queue is fixed")
    return o


def held_wait_outcomes(goal: Dict[str, Any], led: Dict[str, Any]) -> List[Dict[str, Any]]:
    """: the OPEN outcomes this goal WAITS on that are still below the
    level it asked for — a gate that survives the blocker's completion.

    A goal may name one or more outcomes it waits on (`wait_outcome`: an id string
    or list of oc-NNN) and the level it waits for (`wait_level`: a proof level;
    absent means the outcome's own `required_level`). The edge holds while the
    ledger reads the outcome BELOW that level, and clears the moment the outcome
    reaches it — regardless of whether any GOAL closes. This is the machine
    reader's answer to the lapse where a `blocked_by` edge on a proof goal
    released when the proof goal closed NOT PROVEN (rb-1526/guard-4609): a
    blocked_by edge clears on a blocker's completion whatever its result, so a
    gate written against a goal can lapse while the capability is still
    unproven. A wait-outcome edge does not.

    Returns the blocking entries (each with id, level, required_level, and the
    `wanted` level this goal asked for). An unknown outcome id is reported so a
    caller can hold the goal (the safe direction); an absent ledger yields [].
    A goal with no wait_outcome yields [].
    """
    wait = _id_list(goal.get("wait_outcome"))
    if not wait:
        return []
    if not led.get("present") or led.get("error"):
        return []
    by_id = {o["id"]: o for o in led.get("outcomes", []) if isinstance(o, dict)}
    asked = goal.get("wait_level")
    held: List[Dict[str, Any]] = []
    for oid in wait:
        o = by_id.get(oid)
        if o is None:
            # Unknown outcome: hold the goal (fail-safe). The caller words it.
            held.append({"id": oid, "level": None, "required_level": None,
                         "wanted": None, "unknown": True, "open": True})
            continue
        wanted = required_rank(asked) if (asked is not None
                                           and str(asked).strip().lower() in LEVEL_RANK) \
            else o["required_rank"]
        if o["open"] and o["level_rank"] < wanted:
            held.append({"id": o["id"], "level": o["level"],
                         "required_level": o["required_level"], "wanted": asked,
                         "unknown": False, "open": True})
    return held


def empty_ledger_advisory(led: Dict[str, Any]) -> Optional[str]:
    """One-line advisory when a PRESENT ledger holds zero outcomes ().

    An empty, comment-only, `outcomes:` (null) or `outcomes: []` ledger parses as
    present with no outcomes, which used to make every consumer a silent no-op
    (finding alpha-fec-empty-or-truncated-ledger-silently-inert): an empty
    owner-authored ledger is more likely damage than intent. Returns the advisory
    text, or None when the ledger is absent, unreadable or holds outcomes.
    """
    if not led.get("present") or led.get("error") or led.get("outcomes"):
        return None
    return (f"outcome ledger at {led.get('path')} is PRESENT but holds ZERO outcomes — "
            f"the proving/gating lanes are empty (an empty ledger is more likely damage "
            f"than intent; check it: bash core/scripts/outcome-ledger.sh validate)")


def load(path) -> Dict[str, Any]:
    """{path, present, error, raw_text, outcomes}. Never raises.

    Parses with a duplicate-key-REJECTING loader (a repeated mapping key is
    reported as `error`, not silently overwritten — g-391-25). Each normalized
    entry carries its `queue` (world by default) and a `flagged` list of lane
    items that fail ASP_ID_RE or an invalid queue.
    """
    p = Path(path)
    res: Dict[str, Any] = {"path": str(p), "present": False, "error": None,
                           "raw_text": "", "outcomes": []}
    try:
        if not p.is_file():
            return res
        res["present"] = True
        res["raw_text"] = p.read_text(encoding="utf-8")
        data = yaml.load(res["raw_text"], Loader=_DupKeyLoader)
    except Exception as e:  # unreadable, unparseable or duplicate key: caller picks direction
        res["error"] = f"{type(e).__name__}: {e}"
        if not res["raw_text"]:
            # Undecodable bytes (a UTF-16 save from a shell redirect, a cp1252 smart quote)
            # leave no text, so the close gate's hold-what-the-ledger-names rule would match
            # nothing and pass every close. Keep a lossy copy for mentions() only (validate()
            # returns on the error first); dropping NULs lets a UTF-16 file's ASCII ids through.
            try:
                res["raw_text"] = p.read_bytes().decode("utf-8", errors="replace").replace(chr(0), "")
            except OSError:
                pass  # the read itself failed; the error above already says why
        return res
    if data is None:
        return res  # an empty file holds no outcomes
    if not isinstance(data, dict) or not isinstance(data.get("outcomes") or [], list):
        res["error"] = "top level must be a mapping holding an 'outcomes' list"
        return res
    res["outcomes"] = [normalize(e) for e in (data.get("outcomes") or []) if isinstance(e, dict)]
    return res


def open_outcomes(outcomes: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [o for o in outcomes if o.get("open")]


def proving(outcomes, asp_id: str, only_open: bool = True) -> List[Dict[str, Any]]:
    """Outcomes whose proven_by lists asp_id."""
    return [o for o in outcomes if asp_id in o["proven_by"] and (o["open"] or not only_open)]


def gating(outcomes, asp_id: str, only_open: bool = True) -> List[Dict[str, Any]]:
    """Outcomes whose gates list asp_id."""
    return [o for o in outcomes if asp_id in o["gates"] and (o["open"] or not only_open)]


def queue_of_source(source) -> str:
    """The ledger queue a selector candidate's `source` reads lanes in.

    "world" and "agent" are themselves; "cross-agent:<owner>" (a sibling's goal
    routed to this runner) is "agent", as aspirations-select Phase 2.95 maps it;
    anything else is "world", as the close gate (gates/outcome_proof.py) treats
    an unknown source. Case and surrounding spaces are ignored."""
    s = str(source or "").strip().lower()
    if s.startswith("cross-agent:"):
        return "agent"
    return s if s in VALID_QUEUES else DEFAULT_QUEUE


def lane_maps(outcomes, queue: str) -> Dict[str, Dict[str, List[str]]]:
    """{"prove": {asp: [oc ids]}, "gate": {asp: [oc ids]}} over OPEN outcomes only,
    for the entries in `queue` (world|agent), which the caller must name. As in
    the close gate (gates/outcome_proof.py, g-391-25), an entry with no stated
    queue is a world entry and one with an invalid queue is in no queue. Case
    and surrounding spaces are ignored on both sides, so a hand-built entry
    that skipped normalize() still lands in its queue."""
    queue = str(queue or "").strip().lower()
    prove: Dict[str, List[str]] = {}
    gate: Dict[str, List[str]] = {}
    for o in open_outcomes(outcomes):
        if str(o.get("queue") or DEFAULT_QUEUE).strip().lower() != queue:
            continue
        for a in o["proven_by"]:
            prove.setdefault(a, []).append(o["id"])
        for a in o["gates"]:
            gate.setdefault(a, []).append(o["id"])
    return {"prove": prove, "gate": gate}


def mentions(raw_text: str, asp_id: str) -> bool:
    """True when the raw ledger text names asp_id as a whole token (asp-12 does
    not match asp-123). Used only when the file cannot be parsed."""
    if not raw_text or not asp_id:
        return False
    pat = r"(?<![A-Za-z0-9_-])" + re.escape(asp_id) + r"(?![A-Za-z0-9_])"
    return re.search(pat, raw_text) is not None


def live_goal_count(asp: Dict[str, Any]) -> int:
    return sum(1 for g in (asp.get("goals") or [])
               if isinstance(g, dict) and g.get("status") in LIVE_GOAL_STATUSES)


def _parse_when(value) -> Optional[datetime]:
    if isinstance(value, datetime):
        # YAML parses a timestamp with a zone as aware; store times are naive UTC.
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    s = str(value or "").strip()
    for cand in (s[:19], s[:10]):
        if not cand:
            continue
        try:
            return datetime.fromisoformat(cand)
        except ValueError:
            continue
    return None


def _newest_evidence(evidence) -> Optional[Tuple[Dict[str, Any], datetime]]:
    """(entry, its date) for the latest-dated evidence entry; of two on one date,
    the later in the list. An entry with no readable date is skipped."""
    best = None
    for item in evidence:
        if not isinstance(item, dict):
            continue
        when = _parse_when(item.get("date"))
        if when is not None and (best is None or when >= best[1]):
            best = (item, when)
    return best


def _has_successor(outcome_id: str, lanes, since: datetime) -> bool:
    """True when a live goal in these aspirations names the outcome in LINK_FIELD
    and was filed at or after `since` (a date-only entry reads as its midnight, so
    a goal filed that day counts). A goal with no readable created_at does not."""
    for asp in lanes:
        for g in asp.get("goals") or []:
            if not isinstance(g, dict) or g.get("status") not in LIVE_GOAL_STATUSES:
                continue
            filed = _parse_when(g.get("created_at"))
            if outcome_id in _id_list(g.get(LINK_FIELD)) and filed is not None and filed >= since:
                return True
    return False


def census(outcomes, aspirations, *, now: Optional[datetime] = None,
           premature_days: int = 7) -> List[Dict[str, Any]]:
    """Per outcome: level against required, live (pending/in-progress) goal counts
    per proven_by and gates lane, ORPHANED (open with zero live proving goals),
    NO SUCCESSOR (open, newest evidence entry below required_level, and no live
    proving goal filed since names the outcome in LINK_FIELD) and PREMATURE (goals
    in a gates lane completed within premature_days while the outcome is open).
    `aspirations` is every queue the caller loaded; an id held by several queues
    counts in each."""
    now = now or datetime.now()
    by_id: Dict[str, List[Dict[str, Any]]] = {}
    for a in aspirations or []:
        if isinstance(a, dict) and a.get("id"):
            by_id.setdefault(a["id"], []).append(a)
    rows = []
    for o in outcomes:
        prove_live = {a: sum(live_goal_count(r) for r in by_id.get(a, [])) for a in o["proven_by"]}
        gate_live = {a: sum(live_goal_count(r) for r in by_id.get(a, [])) for a in o["gates"]}
        no_successor = None
        newest = _newest_evidence(o["evidence"]) if o["open"] else None
        if newest and level_rank(newest[0].get("level")) < o["required_rank"]:
            entry, when = newest
            proving_lanes = [r for a in o["proven_by"] for r in by_id.get(a, [])]
            if not _has_successor(o["id"], proving_lanes, when):
                no_successor = {"ref": str(entry.get("ref")), "date": str(entry.get("date")),
                                "level": entry.get("level")}
        premature: List[str] = []
        if o["open"]:
            for a in o["gates"]:
                for r in by_id.get(a, []):
                    for g in r.get("goals") or []:
                        if not isinstance(g, dict) or g.get("status") != "completed":
                            continue
                        t = _parse_when(g.get("completed_at"))
                        if t is not None and (now - t).total_seconds() <= premature_days * 86400:
                            premature.append(str(g.get("id")))
        rows.append({
            "id": o["id"], "statement": o["statement"],
            "level": o["level"], "required_level": o["required_level"], "open": o["open"],
            "proven_by_live": prove_live, "gates_live": gate_live,
            "orphaned": bool(o["open"] and sum(prove_live.values()) == 0),
            "no_successor": no_successor,
            "premature": premature,
        })
    return rows


def _cycles(graph: Dict[str, List[str]]) -> List[List[str]]:
    white, grey, black = 0, 1, 2
    color = {n: white for n in graph}
    stack: List[str] = []
    found: List[List[str]] = []
    seen = set()

    def visit(n):
        color[n] = grey
        stack.append(n)
        for m in graph.get(n, []):
            if color.get(m, white) == grey:
                cyc = stack[stack.index(m):] + [m]
                key = frozenset(cyc)
                if key not in seen:
                    seen.add(key)
                    found.append(cyc)
            elif color.get(m, white) == white:
                visit(m)
        stack.pop()
        color[n] = black

    for n in sorted(graph):
        if color[n] == white:
            visit(n)
    return found


def validate(led: Dict[str, Any], known_asp_ids: Optional[set] = None) -> List[Dict[str, Any]]:
    """Schema issues as [{severity, outcome, message}]; severity error|warning.
    `known_asp_ids` (live + archived, world + every agent queue) turns an
    unknown aspiration id into an error; None skips that check."""
    issues: List[Dict[str, Any]] = []

    def add(sev, where, msg):
        issues.append({"severity": sev, "outcome": where, "message": msg})

    if led.get("error"):
        add("error", None, f"ledger unreadable: {led['error']}")
        return issues
    if not led.get("present"):
        return issues
    data = yaml.safe_load(led.get("raw_text") or "") or {}
    if not isinstance(data, dict) or "outcomes" not in data:
        add("error", None, "no top-level 'outcomes' key")
        return issues
    entries = data.get("outcomes") or []
    seen = set()
    for i, e in enumerate(entries):
        if not isinstance(e, dict):
            add("error", f"#{i}", "entry is not a mapping")
            continue
        oid = str(e.get("id") or "").strip()
        where = oid or f"#{i}"
        if not OUTCOME_ID_RE.match(oid):
            add("error", where, "id must look like oc-NNN")
        elif oid in seen:
            add("error", where, "duplicate id")
        seen.add(oid)
        if not str(e.get("statement") or "").strip():
            add("error", where, "statement is empty")
        if not str(e.get("serves") or "").strip():
            add("warning", where, "serves is empty (outcome-ledger.sh why prints it)")
        if not str(e.get("acceptance") or "").strip():
            add("warning", where, "acceptance is empty (the close gate quotes it)")
        for key in ("level", "required_level"):
            v = e.get(key)
            if v is None or str(v).strip().lower() not in LEVEL_RANK:
                add("error", where, f"{key} must be one of {', '.join(LEVELS)} (got {v!r})")
        for key in ("proven_by", "gates", "depends_on", "evidence"):
            v = e.get(key)
            if v is not None and not isinstance(v, list):
                add("error", where, f"{key} must be a list")
        for key in ("proven_by", "gates"):
            for a in _id_list(e.get(key)):
                if not ASP_ID_RE.match(a):
                    add("error", where, f"{key}: {a!r} is not an aspiration id (asp-NNN)")
                elif known_asp_ids is not None and a not in known_asp_ids:
                    add("error", where, f"{key}: unknown aspiration {a} (in no live or archived queue)")
        both = set(_id_list(e.get("proven_by"))) & set(_id_list(e.get("gates")))
        if both:
            add("error", where, f"in both proven_by and gates: {', '.join(sorted(both))}")
        ev = e.get("evidence") if isinstance(e.get("evidence"), list) else []
        for j, item in enumerate(ev):
            if not isinstance(item, dict):
                add("error", where, f"evidence[{j}] is not a mapping")
                continue
            for req in ("date", "ref", "level"):
                if not str(item.get(req) or "").strip():
                    add("error", where, f"evidence[{j}] lacks {req}")
            lv = item.get("level")
            if lv is not None and str(lv).strip().lower() not in LEVEL_RANK:
                add("error", where, f"evidence[{j}].level {lv!r} is not a proof level")
        stated = level_rank(e.get("level"))
        if stated > 0 and not any(isinstance(it, dict) and level_rank(it.get("level")) >= stated
                                  for it in ev):
            add("warning", where, f"level {e.get('level')} has no evidence entry at that level")
    ids = {str(e.get("id")).strip() for e in entries if isinstance(e, dict) and e.get("id")}
    graph: Dict[str, List[str]] = {}
    for e in entries:
        if not isinstance(e, dict):
            continue
        oid = str(e.get("id") or "").strip()
        deps = _id_list(e.get("depends_on"))
        for d in deps:
            if d == oid:
                add("error", oid, "depends_on itself")
            elif d not in ids:
                add("error", oid, f"depends_on unknown outcome {d}")
        # Union, never overwrite: a duplicate id must not hide its twin's edges.
        graph.setdefault(oid, []).extend(d for d in deps if d in ids and d != oid)
    for cyc in _cycles(graph):
        add("error", cyc[0], "depends_on cycle: " + " -> ".join(cyc))
    return issues
