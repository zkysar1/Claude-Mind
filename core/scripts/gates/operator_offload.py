"""Operator-offload gate — the Layer-B backstop for gh-005.

Fires ONLY when a goal being filed is RECURRING (``recurring: true`` or a
present ``interval_hours``). A recurring goal is a standing claim on LLM
iterations at its stated frequency, so the pipeline requires evidence that
the operator-offload test (meta/aspiration-generation-strategy.yaml gh-005)
was run: deterministic + clocked + checkable work belongs on the
Ayoai-Operator as a scheduled job with a low-frequency Mind PULL goal, not
on the LLM loop.

The test is satisfied by an ``offload_decision`` field on the goal body —
a short free-text justification of why the goal stays on the LLM loop (or
names the home that runs it instead). Examples:

    "stays-mind: judgement/retrieval-heavy (tree curation)"
    "stays-mind: mind-box-local state (reads own transcripts)"
    "stays-mind: web research"
    "operator-pull: reads InboxWatch audit rows, escalates on NEW"
    "timer: lock-hold-watch"

Two values are checked beyond "non-empty" (g-390-12). Box-local state rules
out the operator, not the wall-clock detection-monitor timer, so:

- ``timer: <monitor-id>`` must name an id listed in
  ``<world>/conventions/detection-monitors.yaml``. An unknown id blocks; a
  registry that cannot be read passes, and the result says it was not checked.
- a ``stays-mind: mind-box-local state`` reason that gives no other ground
  (judgement, retrieval, research) must say why a timer cannot run it, in a
  ``not timer: <why>`` clause.

Non-recurring goals never fire this gate. gh-005 covers the generation
flow; this gate covers the direct-file path (aspirations-add-goal.sh and
aspiration-creation with embedded goals) so the ramp is enforced at every
goal-creation chokepoint, not just the generated one.

Public API:
    evaluate(goal: dict, *, override_offload=None,
             meta_dir=None, agent_name=None, world_dir=None) -> dict

Return shape (mirrors sibling blocking gates):
    {"would_block": bool, "fired": bool, "reason": str,
     "offload_decision": str|None, "override": str|None}

Daemon safety: no env reads. The only I/O is the monitor registry under the
caller's ``world_dir`` (read only for a ``timer:`` decision) and best-effort
telemetry via _gate_log (never raises).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Optional

import yaml

from _gate_log import log as _gate_log  # type: ignore

GATE_ID = "operator-offload-gate"

_BLOCK_MESSAGE = (
    "Recurring goal filed without an operator-offload decision (gh-005). "
    "A recurring goal burns a full LLM iteration every cycle; if the work is "
    "(1) deterministic, (2) clocked, and (3) checkable, it belongs on the "
    "Ayoai-Operator as a scheduled job (/build-operator-job: TaskVerticleBase "
    "subclass + TaskRegistry entry + pure-static test) with a low-frequency "
    "PULL goal reading the audit trail — token cost then scales with events, "
    "not frequency (proven: InboxWatch cutover, ~80-120K tokens/day; see "
    "world/conventions/operator-ramp.md + rb-3281). To file this goal, add an "
    "'offload_decision' field stating why it stays on the LLM loop, e.g. "
    "\"stays-mind: judgement/retrieval-heavy (<what>)\", \"stays-mind: "
    "mind-box-local state (<what>); not timer: <why>\", \"stays-mind: web "
    "research\", \"operator-pull: reads <JobName> audit rows\", or "
    "\"timer: <monitor-id>\" (a script world/conventions/detection-monitors.yaml "
    "already runs on a wall clock). To bypass with justification: "
    "--override-offload \"<reason>\"."
)

_UNKNOWN_TIMER_MESSAGE = (
    "offload_decision names a timer that is not in "
    "world/conventions/detection-monitors.yaml: '{monitor}'. Use an id listed "
    "there, or add the monitor to that file first. To bypass with "
    "justification: --override-offload \"<reason>\"."
)

_BOX_LOCAL_ALONE_MESSAGE = (
    "Box-local state rules out the Ayoai-Operator, not the detection-monitor "
    "timer (world/conventions/detection-monitors.yaml, g-390-12). If the "
    "procedure is one deterministic script, add it there and set "
    "offload_decision to \"timer: <monitor-id>\". Otherwise say why a timer "
    "cannot run it: \"stays-mind: mind-box-local state (<what>); not timer: "
    "<why>\". To bypass with justification: --override-offload \"<reason>\"."
)

_TIMER_RE = re.compile(r"^\s*timer\s*:\s*([^\s,;()]*)", re.I)
_BOX_LOCAL_LEAD_RE = re.compile(
    r"^\s*stays-mind\s*:\s*(?:mind-)?box[- ]local", re.I)
_OTHER_GROUND_RE = re.compile(r"judge?ment|judging|retrieval|research|not[- ]timer\s*:", re.I)


def _monitor_ids(world_dir) -> Optional[set]:
    """Ids in the world's monitor registry; None when it cannot be read."""
    if world_dir is None:
        return None
    path = Path(world_dir) / "conventions" / "detection-monitors.yaml"
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        ids = {str(m["id"]) for m in doc["monitors"]}
    except Exception as exc:  # fail open, loudly
        print(f"[{GATE_ID}] monitor registry unreadable ({type(exc).__name__}): "
              f"{path}; timer id NOT checked", file=sys.stderr)
        return None
    return ids or None


def _judge(decision: str, world_dir) -> tuple:
    """(block message or None, reason when it passes)."""
    timer = _TIMER_RE.match(decision)
    if timer:
        monitor = timer.group(1)
        ids = _monitor_ids(world_dir)
        if not monitor or (ids is not None and monitor not in ids):
            return _UNKNOWN_TIMER_MESSAGE.format(monitor=monitor), None
        if ids is None:
            return None, "offload-decision-recorded-timer-unchecked"
    elif _BOX_LOCAL_LEAD_RE.match(decision) and not _OTHER_GROUND_RE.search(decision):
        return _BOX_LOCAL_ALONE_MESSAGE, None
    return None, "offload-decision-recorded"


def _is_recurring(goal: dict) -> bool:
    """A goal is recurring if it says so or carries an interval."""
    if not isinstance(goal, dict):
        return False
    if goal.get("recurring") is True:
        return True
    return goal.get("interval_hours") is not None


def evaluate(goal: dict, *, override_offload: Optional[str] = None,
             meta_dir=None, agent_name=None, world_dir=None) -> dict:
    """Run the gate. See module docstring for the contract."""
    if not _is_recurring(goal):
        # Not recurring — the gate does not apply. No telemetry: this is
        # the no-op hot path for every ordinary goal add.
        return {"would_block": False, "fired": False,
                "reason": "not-recurring", "offload_decision": None,
                "override": None}

    decision_field = goal.get("offload_decision") if isinstance(goal, dict) else None
    has_decision = isinstance(decision_field, str) and decision_field.strip() != ""

    if override_offload:
        _gate_log(GATE_ID, "override",
                  caller="aspirations-add-goal",
                  payload={"goal_title": (goal.get("title") or "")[:120]},
                  override_reason=override_offload,
                  meta_dir=meta_dir, agent_name=agent_name)
        return {"would_block": False, "fired": True,
                "reason": "override", "offload_decision": decision_field,
                "override": override_offload}

    if has_decision:
        refusal, passed_as = _judge(decision_field, world_dir)
        if refusal:
            _gate_log(GATE_ID, "block",
                      caller="aspirations-add-goal",
                      payload={"goal_title": (goal.get("title") or "")[:120],
                               "offload_decision": decision_field[:160]},
                      meta_dir=meta_dir, agent_name=agent_name)
            return {"would_block": True, "fired": True, "reason": refusal,
                    "offload_decision": decision_field, "override": None}
        _gate_log(GATE_ID, "pass",
                  caller="aspirations-add-goal",
                  payload={"goal_title": (goal.get("title") or "")[:120],
                           "offload_decision": decision_field[:160]},
                  meta_dir=meta_dir, agent_name=agent_name)
        return {"would_block": False, "fired": True,
                "reason": passed_as,
                "offload_decision": decision_field, "override": None}

    _gate_log(GATE_ID, "block",
              caller="aspirations-add-goal",
              payload={"goal_title": (goal.get("title") or "")[:120],
                       "interval_hours": goal.get("interval_hours")},
              meta_dir=meta_dir, agent_name=agent_name)
    return {"would_block": True, "fired": True,
            "reason": _BLOCK_MESSAGE, "offload_decision": None,
            "override": None}
