#!/usr/bin/env python3
"""Backpressure gate for meta-strategy changes.

Monitors meta-strategy changes and auto-reverts when performance regresses.
Inspired by AutoContext's backpressure gate system.

Subcommands:
  monitor   — create a new monitor for a meta-strategy change
  check     — check all active monitors against a new learning_value
  graduate  — stop monitoring a change (performance sustained)
  status    — list all active monitors and rollback history
"""

import argparse
import copy
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

try:
    import yaml
except ImportError:
    print("PyYAML required: pip install pyyaml", file=sys.stderr)
    sys.exit(1)

from _paths import META_DIR, CONFIG_DIR, WORLD_DIR, PROJECT_ROOT
from _runtime_bash import bash_cmd  # : Windows-safe bash resolution


def read_yaml(path):
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data if data is not None else {}


def write_yaml(path, data):
    """Atomically write YAML with locking and history."""
    from _fileops import locked_write_yaml
    locked_write_yaml(path, data)


def load_config():
    """Load backpressure config from core/config/meta.yaml."""
    meta_config = CONFIG_DIR / "meta.yaml"
    if not meta_config.exists():
        return {
            "regression_window": 5,
            "graduation_window": 15,
            "baseline_tolerance": -0.10,
            "max_active_monitors": 5,
        }
    with open(meta_config, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    return config.get("strategy_schemas", {}).get("backpressure", {
        "regression_window": 5,
        "graduation_window": 15,
        "baseline_tolerance": -0.10,
        "max_active_monitors": 5,
    })


BP_PATH = META_DIR / "backpressure.yaml"


def ensure_state():
    """Ensure backpressure.yaml exists with valid structure."""
    data = read_yaml(BP_PATH)
    if "version" not in data:
        data = {
            "version": 1,
            "active_monitors": [],
            "rollback_history": [],
        }
        write_yaml(BP_PATH, data)
    return data


def cmd_monitor(args):
    """Create a new monitor for a meta-strategy change."""
    config = load_config()
    data = ensure_state()

    monitors = data.get("active_monitors", [])

    # Enforce max_active_monitors
    if len(monitors) >= config.get("max_active_monitors", 5):
        evicted_id = monitors[0].get("meta_change_id", "?")
        monitors.pop(0)
        print(f"BACKPRESSURE: Evicted oldest monitor {evicted_id} (cap reached)", file=sys.stderr)

    monitor = {
        "meta_change_id": args.change_id,
        "strategy_file": args.file,
        "field": args.field,
        "old_value": _parse_value(args.old),
        "new_value": _parse_value(args.new),
        "baseline_imp_k": float(args.baseline),
        "goals_since_change": 0,
        "imp_k_samples": [],
        "consecutive_below_baseline": 0,
        "consecutive_above_baseline": 0,
        "status": "monitoring",
        "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }

    monitors.append(monitor)
    data["active_monitors"] = monitors
    write_yaml(BP_PATH, data)

    print(json.dumps({"status": "created", "meta_change_id": args.change_id}))


# Characters that end an allowlisted base key and begin a sub-part of it:
# `[` (indexed element), `.` (dotpath child), `_` (suffixed sibling note).
# MUST stay a tuple, not a string — `"" in "[._"` is True under substring
# semantics, which would make every prefix match and swallow the whole file.
_AUDIT_FIELD_BOUNDARY = ("[", ".", "_")

# Index wildcard for an allowlist key (): `[*]` stands for ONE element
# index, so `selection_heuristics[*].times_applied` covers every heuristic without
# naming each index. A literal key is the common case and is matched first-class
# below; only a key carrying this token takes the pattern path.
_AUDIT_FIELD_INDEX_WILDCARD = "[*]"


def _audit_wildcard_regex(key):
    """Regex source for an allowlist key that carries `[*]` ().

    DO NOT INLINE. Must match mind_api/src/meta/meta_backpressure.py
    ::_audit_wildcard_regex exactly (guard-130).

    Every literal stretch is escaped, so the only metacharacters in the result are
    the ones added here: `[*]` becomes ONE non-negative integer index. That is the
    only index shape meta-set can write (meta_yaml._navigate refuses `[-1]`,
    `[]` and an unsubstituted placeholder), so a non-digit index never matches.
    """
    return r"\[[0-9]+\]".join(
        re.escape(part) for part in key.split(_AUDIT_FIELD_INDEX_WILDCARD))


def _is_audit_only_field(field, allowlist):
    """True when `field` is an allowlisted append-only key, or a sub-part of one.

    The allowlist names BASE keys (`roi_history`); monitors register the shape
    actually written. Measured on the live store (g-115-4552): indexed elements
    (`roi_history[81]`), and suffixed sibling notes (`roi_history_note`,
    `roi_history_note_20260716`). The former exact-match test matched NONE of
    them — `audit_only_skips` sat at 0 for the 99 days between the allowlist
    shipping (2026-04-25) and this fix, while 4 append-only ROI records were
    rolled back and destroyed. Stripping a trailing `[N]` would have caught the
    2 indexed shapes and still missed the 2 suffixed ones.

    The prefix must end ON a boundary character, so an allowlisted
    `step_attribution` does not swallow a hypothetical `step_attributions`.

    An allowlist key may carry the index wildcard `[*]` (g-115-11564): it matches
    one `[<digits>]` element index, then follows the same exact-or-boundary-prefix
    rule as a literal key. `selection_heuristics[*].times_applied` therefore covers
    `selection_heuristics[3].times_applied` and not `selection_heuristics[3].description`.

    Erring toward matching is deliberate and asymmetric: an over-match declines
    a rollback and RECORDS the decision in `audit_only_skips` (visible, and the
    monitor's `new_value`/`old_value` are both preserved), while an under-match
    silently destroys observability data that is recoverable only from
    `rollback_history` and only if someone notices.
    """
    # Type-guard before any startswith ( fresh-eyes). The predicate this
    # replaced was `field in file_audit`, which returns False for a non-str field
    # and never raises. startswith raises AttributeError on a non-str field and
    # TypeError on a non-str key, and cmd_check has no try/except around the call —
    # so ONE malformed monitor would abort the whole check and skip EVERY other
    # monitor, including legitimate rollbacks. backpressure.yaml is a shared
    # own-cloud store with a merge handler, so a null field is reachable. Fail
    # toward False: identical behavior to the old predicate for malformed input.
    if not isinstance(field, str):
        return False
    for key in allowlist:
        if not isinstance(key, str) or not key:
            # An empty key would also over-match: field.startswith("") is True for
            # everything, so any field beginning with a boundary char would match.
            continue
        if _AUDIT_FIELD_INDEX_WILDCARD in key:
            match = re.match(_audit_wildcard_regex(key), field)
            if match and (match.end() == len(field)
                          or field[match.end()] in _AUDIT_FIELD_BOUNDARY):
                return True
            continue
        if field == key:
            return True
        if (field.startswith(key)
                and field[len(key):len(key) + 1] in _AUDIT_FIELD_BOUNDARY):
            return True
    return False


def _audit_allowlist_basename(path):
    """Last path segment of `path`, splitting on BOTH separators.

    DO NOT INLINE. Must match mind_api/src/meta/meta_backpressure.py
    ::_audit_allowlist_basename exactly (guard-130).

    Both separators, because this repo runs on Linux and Windows and
    `strategy_file` is whatever string the caller typed — os.path.basename on
    POSIX does not split a backslash.
    """
    if not isinstance(path, str):
        return ""
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _audit_allowlist_for(strategy_file, audit_only_fields):
    """The audit-only allowlist for `strategy_file`, matched by BASENAME.

    DO NOT INLINE. Must match mind_api/src/meta/meta_backpressure.py
    ::_audit_allowlist_for exactly (guard-130; the two files may not import
    each other — core/BOUNDARY.md).

    WHY (g-115-6413, measured 2026-08-17 on a fleet box). `strategy_file` is stored
    VERBATIM from the caller: the CLI writes `args.file` (cmd_monitor) and the
    daemon writes `body["file"]` (register) with no normalization anywhere. The
    live registrar is `meta-yaml.py::cmd_set`, which gates on a SUBSTRING test
    (`any(s in args.file for s in [...])`) and then forwards `args.file`
    unchanged — so `meta-yaml.py set --file meta/reflection-strategy.yaml ...`
    registers a monitor keyed `meta/reflection-strategy.yaml`.

    The lookup this replaces was an EXACT dict `.get()`, so that monitor missed
    the allowlist entirely and every field it protects — roi_history, the
    original wk-001 systematic_bias field (rb-504) — silently became
    rollback-eligible again, with `audit_only_skips` staying at 0.

    Not hypothetical: the live `rollback_history` carries BOTH spellings for one
    file — `meta/goal-selection-strategy.yaml` (mc-001, mc-002) and
    `goal-selection-strategy.yaml` (mc-003 onward, 7 more). Two keys, one file.

    This is the same silent-allowlist-bypass class g-115-4552 (field match) and
    g-115-5305 (CLI/daemon divergence) each fixed one expression away, surviving
    in the FILE half of the same lookup.

    Scope is its two arguments and nothing else — no path resolution, no
    globals, no root (guard-2601: a predicate's name states the condition, never
    the scope of the data it reads).

    Exact match is tried FIRST, so a config whose keys already match a monitor
    behaves byte-for-byte as before; the basename scan is reached only where the
    old code returned the `[]` default. An unmatched `strategy_file` still yields
    `[]` — identical to the previous `.get(..., []) or []`, so this adds no new
    failure direction.

    The `isinstance(str)` guard is NOT decoration and must precede the `.get()`:
    an unhashable `strategy_file` (list/dict) raises TypeError inside `.get`,
    which cmd_check does not catch, so ONE malformed monitor would abort the
    whole cycle and skip every other monitor — including legitimate rollbacks.
    backpressure.yaml is a shared own-cloud store with a merge handler, so a
    malformed value is reachable. The pre-existing `.get(mon[...], [])` had this
    same hole; the guard closes it rather than preserving it. Same reachability
    argument as `_is_audit_only_field`'s type guard (g-115-4552 fresh-eyes).
    """
    if not isinstance(audit_only_fields, dict) or not isinstance(strategy_file, str):
        return []
    exact = audit_only_fields.get(strategy_file)
    if isinstance(exact, list):
        return exact
    base = _audit_allowlist_basename(strategy_file)
    if not base:
        return []
    for key, val in audit_only_fields.items():
        if isinstance(val, list) and _audit_allowlist_basename(key) == base:
            return val
    return []


def _place(mon):
    """`file:dotted.field.` of a monitor, whichever way an index was spelled ([2] or .2)."""
    return "{}:{}.".format(_audit_allowlist_basename(mon.get("strategy_file")),
                           re.sub(r"\[(\d+)\]", r".\1", str(mon.get("field"))))


def _made_on_top_of(mon, undone):
    """The change this check has just rolled back that `mon`'s was made on top of, else None.

    DO NOT INLINE. Must match mind_api/src/meta/meta_backpressure.py
    ::_made_on_top_of exactly (guard-130).

    `undone` holds the monitors whose changes this check takes back. That undo overwrites a
    later change to the same field or to a part of it (`rules[6]` and `rules[6].text`), whose
    old value is the value just rejected, or a part of it. So the later one goes back along
    with it. Watched on, it would write that value back, or write it into whatever stands at
    that place by then.
    """
    here = _place(mon)
    return next((m["meta_change_id"] for m in undone if here.startswith(_place(m))), None)


def _forget(rejected, later):
    """Take a rejected value out of the old value of a `later` change that stays.

    DO NOT INLINE. Must match mind_api/src/meta/meta_backpressure.py
    ::_forget exactly (guard-130).

    A later change to a block around the field stays, and so does one to the field itself when
    the applier leaves the rejected value standing. Its own rollback would bring that value
    back, so what stood before the rejected change takes its place.
    """
    here, inside = _place(later), _place(rejected)
    if not inside.startswith(here):
        return
    holder, key = later, "old_value"
    try:
        for step in inside[len(here):].split(".")[:-1]:
            holder = holder[key]
            key = int(step) if isinstance(holder, list) else step
        if holder[key] != rejected["new_value"]:
            was, had = rejected["new_value"], rejected["old_value"]
            if isinstance(was, dict) and isinstance(had, dict):
                # A block that was changed in part since it was set: take it back key by key.
                for part in was:
                    _forget({**rejected, "field": f"{rejected['field']}.{part}",
                             "new_value": was[part], "old_value": had.get(part)}, later)
            return
    except (IndexError, KeyError, TypeError, ValueError):
        return  # the block held nothing there
    if rejected["old_value"] in (None, "None", "null") and holder is not later:
        del holder[key]
    else:
        holder[key] = copy.deepcopy(rejected["old_value"])


def _can_be_undone(mon, watched, regression_window):
    """Whether the applier (state-update-audit.py cmd_backpressure) can undo `mon`'s change.

    DO NOT INLINE. Must match mind_api/src/meta/meta_backpressure.py
    ::_can_be_undone exactly (guard-130).

    It leaves standing what it has no type-safe value for: a new text, switch or block, and
    a block that replaced a single value. An added list element goes out only from the end of
    its list, and only while it stands there. So one that was added since, behind it or at its
    place, has to go out in this check too. No later change goes back along with one that
    stays: it may be the correction.
    """
    old, new = mon.get("old_value"), mon.get("new_value")
    if old not in (None, "None", "null"):
        return isinstance(old, (dict, list)) or not isinstance(new, (dict, list))
    if new is None or not re.search(r"\[\d+\]$", str(mon.get("field"))):
        return isinstance(new, (int, float)) and not isinstance(new, bool)
    in_list, _, index = _place(mon)[:-1].rpartition(".")
    for other in watched[watched.index(mon) + 1:]:
        other_list, _, behind = _place(other)[:-1].rpartition(".")
        if (other_list == in_list and behind.isdigit() and int(behind) >= int(index)
                and other.get("old_value") is None
                and other["consecutive_below_baseline"] < regression_window):
            return False
    return True


def cmd_check(args):
    """Check all active monitors against a new learning_value.

    Returns JSON with any rollback actions needed.
    """
    config = load_config()
    data = ensure_state()

    learning_value = float(args.learning_value)
    regression_window = config.get("regression_window", 5)
    graduation_window = config.get("graduation_window", 15)
    baseline_tolerance = config.get("baseline_tolerance", -0.10)

    rollback_actions = []
    graduated = []
    audit_only_skipped = []
    owner_mandated_skipped = []
    monitors = data.get("active_monitors", [])
    watched = []
    undone = []
    rejected = []  # `undone` and those the applier leaves standing

    #  / rb-504: per-strategy-file allowlist of append-only audit
    # fields. cmd_check refuses to produce rollback_actions for these — the
    # rollback would erase observability without changing system behavior.
    # See core/config/meta.yaml backpressure.audit_only_fields. Missing or
    # empty config → empty dict → legacy unconditional-rollback behavior.
    audit_only_fields = config.get("audit_only_fields", {}) or {}
    # : a SECOND allowlist with an orthogonal criterion — admitted by
    # PROVENANCE (an explicit owner instruction), not by behavioural inertness.
    # Reuses the same matcher/basename helpers deliberately: they take the
    # allowlist as a parameter, so no helper changes and guard-130's
    # byte-equivalence mirror with mind_api/src/meta/ is untouched.
    owner_mandated_fields = config.get("owner_mandated_fields", {}) or {}

    for monitor in monitors:
        if monitor["status"] != "monitoring":
            continue
        # Evolution monitors (skill/self/program/rule) share active_monitors but
        # carry a disjoint schema (monitor_kind/revision_id/metric_samples, NOT
        # goals_since_change/imp_k_samples/strategy_file). They are checked by
        # cmd_evolution_check, NOT here. Without this skip, cmd_check raises
        # KeyError on the first evolution monitor (). Symmetric to the
        # "if kind not in EVOLUTION_KINDS: continue" filter in cmd_evolution_check.
        if monitor.get("monitor_kind") in EVOLUTION_KINDS:
            continue
        watched.append(monitor)

        monitor["goals_since_change"] += 1
        monitor["imp_k_samples"].append(learning_value)

        if learning_value < monitor["baseline_imp_k"] + baseline_tolerance:
            monitor["consecutive_below_baseline"] += 1
            monitor["consecutive_above_baseline"] = 0
        else:
            monitor["consecutive_below_baseline"] = 0
            monitor["consecutive_above_baseline"] += 1

    for monitor in watched:  # all are counted: one change's undo can hang on a later one
        baseline = monitor["baseline_imp_k"]
        # Check for regression → rollback
        regressed = monitor["consecutive_below_baseline"] >= regression_window
        on_top_of = _made_on_top_of(monitor, undone)
        if not on_top_of:
            for earlier in reversed(rejected):
                _forget(earlier, monitor)
        if regressed or on_top_of:
            # BASENAME-matched, not an exact dict lookup (): the
            # stored strategy_file is whatever string the registrar was handed.
            file_audit = _audit_allowlist_for(monitor["strategy_file"], audit_only_fields)
            if _is_audit_only_field(monitor["field"], file_audit):
                # Audit-only field: skip rollback, mark monitor closed, record
                # the skip for parity with rollback_history. Removed from the
                # active list in the post-loop filter so the same monitor does
                # not re-trigger the skip path on every subsequent check call.
                monitor["status"] = "audit_only_skipped"
                skip = {
                    "meta_change_id": monitor["meta_change_id"],
                    "strategy_file": monitor["strategy_file"],
                    "field": monitor["field"],
                    "would_have_rolled_back_to": monitor["old_value"],
                    "failed_value": monitor["new_value"],
                    "skipped_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                    "reason": (
                        f"audit_only_field — backpressure refused to roll back "
                        f"append-only audit log "
                        f"({monitor['strategy_file']}::{monitor['field']}); "
                        f"see meta.yaml backpressure.audit_only_fields and "
                        f"rb-504 / g-115-204"
                    ),
                    "imp_k_at_check": learning_value,
                    "goals_measured": monitor["goals_since_change"],
                }
                audit_only_skipped.append(skip)
                data.setdefault("audit_only_skips", []).append(skip)
            elif _is_audit_only_field(
                monitor["field"],
                _audit_allowlist_for(monitor["strategy_file"], owner_mandated_fields),
            ):
                # OWNER-MANDATED value: an explicit human instruction set this, so an
                # automatic mechanism may not silently undo it. Distinct status and
                # distinct skip key from audit_only_* on purpose — the two refusals
                # have different REASONS and collapsing them would hide which fired.
                monitor["status"] = "owner_mandated_skipped"
                skip = {
                    "meta_change_id": monitor["meta_change_id"],
                    "strategy_file": monitor["strategy_file"],
                    "field": monitor["field"],
                    "would_have_rolled_back_to": monitor["old_value"],
                    "failed_value": monitor["new_value"],
                    "skipped_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                    "reason": (
                        f"owner_mandated_field — backpressure refused to roll back a "
                        f"value set by explicit owner instruction "
                        f"({monitor['strategy_file']}::{monitor['field']}); "
                        f"see meta.yaml backpressure.owner_mandated_fields and "
                        f"g-115-8149"
                    ),
                    "imp_k_at_check": learning_value,
                    "goals_measured": monitor["goals_since_change"],
                }
                owner_mandated_skipped.append(skip)
                data.setdefault("owner_mandated_skips", []).append(skip)
            else:
                monitor["status"] = "rolled_back"
                # Count total goals for cooldown tracking
                vel = read_yaml(META_DIR / "improvement-velocity.yaml")
                total_goals_now = len(vel.get("entries", []))
                rollback = {
                    "meta_change_id": monitor["meta_change_id"],
                    "strategy_file": monitor["strategy_file"],
                    "field": monitor["field"],
                    "rollback_to": monitor["old_value"],
                    "failed_value": monitor["new_value"],  # the value that caused regression
                    "rolled_back_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                    "reason": f"{monitor['consecutive_below_baseline']} consecutive goals below baseline ({baseline:.4f} + tolerance {baseline_tolerance})",
                    "imp_k_at_rollback": learning_value,
                    "goals_measured": monitor["goals_since_change"],
                    "total_goals_at_rollback": total_goals_now,
                }
                if not regressed:
                    rollback["undone_with"] = on_top_of
                    rollback["reason"] = f"made on top of {on_top_of}, which is rolled back"
                if _can_be_undone(monitor, watched, regression_window):
                    undone.append(monitor)
                rejected.append(monitor)
                rollback_actions.append(rollback)
                data.setdefault("rollback_history", []).append(rollback)

        # Check for graduation → sustained improvement
        elif monitor["consecutive_above_baseline"] >= graduation_window:
            monitor["status"] = "graduated"
            graduated.append(monitor["meta_change_id"])

    # Remove rolled-back, audit-only-skipped, and graduated monitors from active list
    data["active_monitors"] = [m for m in monitors if m["status"] == "monitoring"]
    write_yaml(BP_PATH, data)

    # Only report dead end candidates for fields that were JUST rolled back in
    # this check run. Avoids repeated registration on every subsequent call.
    # audit_only_skipped fields intentionally excluded — they are not failures.
    #
    #  — checked for base-vs-indexed assumptions; DELIBERATELY left
    # keying on the FULL field name, here and in _check_dead_end_candidates.
    # Only the allowlist match test needed base-awareness. Reasons:
    #  1. Both sides of the dead-end comparison derive the key identically from
    #     the same `field` string (this set from rollback_actions, the Counter
    #     from rollback_history), so they are always in the same namespace and
    #     a base-vs-indexed MISMATCH is structurally impossible.
    #  2. The `field` recorded at the skip/rollback sites above is the RECOVERY
    #     SOURCE — restoring roi_history idx 81/82 was only possible because
    #     rollback_history carried the exact indexed name next to failed_value.
    #     Base-normalizing the record would have made that repair ambiguous.
    #  3. Base-normalizing only the dead-end key WOULD change behavior
    #     (roi_history[81] + roi_history[82] would count as 2 rollbacks of one
    #     field), and is moot for allowlisted fields anyway — after the fix they
    #     never enter rollback_actions, so they never reach the dead-end check.
    #  4. For tunables the per-element keying is right: selection_heuristics[3]
    #     .description and .source are genuinely different knobs.
    newly_rolled_fields = {f"{a['strategy_file']}:{a['field']}" for a in rollback_actions
                           if not a.get("undone_with")}
    dead_end_candidates = _check_dead_end_candidates(data, newly_rolled_fields) if newly_rolled_fields else []

    result = {
        "rollback_actions": rollback_actions,
        "graduated": graduated,
        "dead_end_candidates": dead_end_candidates,
        "audit_only_skipped": audit_only_skipped,
        "owner_mandated_skipped": owner_mandated_skipped,
        "active_monitors_count": len(data["active_monitors"]),
    }
    print(json.dumps(result, ensure_ascii=False, default=str))


def _check_dead_end_candidates(data, newly_rolled_fields):
    """Check if a newly-rolled-back field has been rolled back 2+ times total."""
    # A change that only went back along with an earlier one is no evidence against its value.
    history = [rb for rb in data.get("rollback_history", []) if not rb.get("undone_with")]
    from collections import Counter
    field_rollbacks = Counter()
    for rb in history:
        key = f"{rb['strategy_file']}:{rb['field']}"
        field_rollbacks[key] += 1

    candidates = []
    for key in newly_rolled_fields:
        count = field_rollbacks.get(key, 0)
        if count >= 2:
            file_part, field_part = key.split(":", 1)
            evidence = [rb["meta_change_id"] for rb in history
                        if f"{rb['strategy_file']}:{rb['field']}" == key]
            failed_values = [rb.get("failed_value") for rb in history
                             if f"{rb['strategy_file']}:{rb['field']}" == key
                             and rb.get("failed_value") is not None]
            candidates.append({
                "strategy_file": file_part,
                "field": field_part,
                "rollback_count": count,
                "evidence": evidence,
                "failed_values": failed_values,
            })
    return candidates


def cmd_graduate(args):
    """Graduate a monitor — stop monitoring."""
    data = ensure_state()
    monitors = data.get("active_monitors", [])

    found = False
    for monitor in monitors:
        # active_monitors mixes weight-monitors (meta_change_id) with evolution
        # monitors (monitor_kind/revision_id, NO meta_change_id). .get() skips
        # the latter, mirroring cmd_check's EVOLUTION_KINDS skip ();
        # graduate was the sibling that fix missed — an unguarded subscript
        # KeyError'd the whole endpoint on any co-resident evolution monitor,
        # breaking graduate fleet-wide ().
        if monitor.get("meta_change_id") == args.change_id:
            monitor["status"] = "graduated"
            found = True
            break

    if not found:
        print(json.dumps({"error": f"Monitor {args.change_id} not found"}))
        return

    data["active_monitors"] = [m for m in monitors if m["status"] == "monitoring"]
    write_yaml(BP_PATH, data)
    print(json.dumps({"status": "graduated", "meta_change_id": args.change_id}))


def cmd_status(args):
    """List all active monitors, rollback history, and audit-only skips."""
    data = ensure_state()
    result = {
        "active_monitors": data.get("active_monitors", []),
        "rollback_history": data.get("rollback_history", []),
        "audit_only_skips": data.get("audit_only_skips", []),
        "active_count": len(data.get("active_monitors", [])),
        "total_rollbacks": len(data.get("rollback_history", [])),
        "total_audit_only_skips": len(data.get("audit_only_skips", [])),
    }
    print(json.dumps(result, ensure_ascii=False, default=str))


def cmd_cooldown_check(args):
    """Check if a field is in cooldown (rolled back within last N goals)."""
    data = ensure_state()
    history = data.get("rollback_history", [])
    cooldown_window = int(args.window) if args.window else 20

    vel = read_yaml(META_DIR / "improvement-velocity.yaml")
    total_goals = len(vel.get("entries", []))

    in_cooldown = []
    for rb in history:
        rollback_at = rb.get("total_goals_at_rollback")
        if rollback_at is None:
            continue  # legacy record without tracking — skip
        goals_since_rollback = total_goals - rollback_at
        if goals_since_rollback < cooldown_window:
            in_cooldown.append({
                "strategy_file": rb["strategy_file"],
                "field": rb["field"],
                "rolled_back_at": rb["rolled_back_at"],
                "goals_since_rollback": goals_since_rollback,
            })

    result = {
        "in_cooldown": in_cooldown,
        "cooldown_window": cooldown_window,
    }
    print(json.dumps(result, ensure_ascii=False, default=str))


# ---------------------------------------------------------------------------
# Evolution-monitor dispatch (per world/conventions/self-program-evolution.md)
# ---------------------------------------------------------------------------

EVOLUTION_KINDS = {"self_evolution", "program_evolution", "skill_evolution", "rule_evolution"}

_KIND_TO_SNAPSHOT = {
    "self_evolution": "agent_self",
    "program_evolution": "program",
    "skill_evolution": "skill_edit",
    "rule_evolution": "rule_edit",
}

_KIND_TO_STREAM = {
    "self_evolution": "self-evolution.jsonl",
    "program_evolution": "program-evolution.jsonl",
    "skill_evolution": "skill-evolution.jsonl",
    "rule_evolution": "rule-evolution.jsonl",
}

_FILE_KIND_TO_ROLLBACK_BOARD_TYPE = {
    "agent_self": "self-rollback",
    "program": "program-rollback",
    "skill_edit": "skill-rollback",
    "rule_edit": "rule-rollback",
}


def load_evolution_config():
    """Load self_program_backpressure config block. Falls back to defaults if missing."""
    meta_config = CONFIG_DIR / "meta.yaml"
    defaults = {
        "max_active_monitors": 15,
        "aggregation": {
            "worst_case_floor": 0.15,
            "majority_threshold": 0.10,
            "majority_count_self": 8,
            "majority_count_program": 11,
            "majority_count_skill": 6,
            "majority_count_rule": 5,
        },
        "per_kind": {
            "self_evolution": {"regression_window": 8, "graduation_window": 25, "signal_count": 15},
            "program_evolution": {"regression_window": 6, "graduation_window": 50, "signal_count": 21},
            "skill_evolution": {"regression_window": 6, "graduation_window": 15, "signal_count": 10},
            "rule_evolution": {"regression_window": 6, "graduation_window": 20, "signal_count": 9},
        },
        "dead_end_threshold": 3,
        "dead_end_window_days": 60,
    }
    if not meta_config.exists():
        return defaults
    with open(meta_config, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    return cfg.get("strategy_schemas", {}).get("self_program_backpressure", defaults)


def _majority_count(kind, ev_cfg):
    """Look up majority_count for this monitor_kind."""
    agg = ev_cfg.get("aggregation", {})
    if kind == "self_evolution":
        return agg.get("majority_count_self", 8)
    if kind == "program_evolution":
        return agg.get("majority_count_program", 11)
    if kind == "skill_evolution":
        return agg.get("majority_count_skill", 6)
    if kind == "rule_evolution":
        return agg.get("majority_count_rule", 5)
    return 999  # unreachable; degrades to "never vote regression"


def _aggregate_vote(baseline, current, kind, ev_cfg):
    """Apply §7.2 + §14.4 aggregation: worst-case OR majority test, binary outcome.

    Binary per bible §7.2 ("Above tolerance × 25 → graduated") — an iteration is
    either below tolerance (regression vote) or above (graduation progress). No
    gray-zone "neutral" state; a single intermediate drop must not stall the
    graduation counter indefinitely.

    Returns dict {"vote": "below"|"above", "worst_signal": str|None,
    "worst_drop": float, "majority_below": int}.
    """
    agg = ev_cfg.get("aggregation", {})
    worst_floor = float(agg.get("worst_case_floor", 0.15))
    majority_threshold = float(agg.get("majority_threshold", 0.10))
    majority_count = _majority_count(kind, ev_cfg)

    worst_drop = 0.0
    worst_signal = None
    majority_below = 0

    for name, b in (baseline or {}).items():
        try:
            b_val = float(b)
            c_val = float(current.get(name, b_val))
        except (TypeError, ValueError):
            continue
        drop = b_val - c_val
        if drop > worst_drop:
            worst_drop = drop
            worst_signal = name
        if drop >= majority_threshold:
            majority_below += 1

    is_below = worst_drop >= worst_floor or majority_below >= majority_count
    vote = "below" if is_below else "above"

    return {
        "vote": vote,
        "worst_signal": worst_signal,
        "worst_drop": round(worst_drop, 4),
        "majority_below": majority_below,
    }


def _sample_vector(kind, file_path, agent):
    """Invoke evolution-snapshot-metrics.py and return parsed JSON dict."""
    import subprocess
    snap_file_kind = _KIND_TO_SNAPSHOT.get(kind)
    if not snap_file_kind:
        return {}
    script = Path(__file__).parent / "evolution-snapshot-metrics.py"
    cmd = [sys.executable, str(script), "--file-kind", snap_file_kind]
    if file_path:
        cmd += ["--file-path", file_path]
    env = os.environ.copy()
    if agent:
        env["MIND_AGENT"] = agent
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        print(f"WARN: snapshot subprocess failed: {exc}", file=sys.stderr)
        return {}
    if result.returncode == 64:
        # F3: snapshot-metrics is an INTENTIONAL unimplemented placeholder
        # (sentinel rc=64). Known disabled state — return empty vector
        # quietly (no monitor), not a runtime error.
        print("INFO: backpressure vector unavailable — snapshot-metrics "
              "intentionally unimplemented (F3 design goal pending).",
              file=sys.stderr)
        return {}
    if result.returncode != 0:
        print(f"WARN: snapshot script exited {result.returncode}: {result.stderr.strip()}", file=sys.stderr)
        return {}
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        print(f"WARN: snapshot JSON decode failed: {exc}", file=sys.stderr)
        return {}


def _evolution_rollback(monitor, ev_cfg, current_vector, vote):
    """Execute rollback: restore history snapshot + append rollback entry to stream.

    Returns rollback record dict.
    """
    import subprocess
    history_snapshot = monitor.get("history_snapshot")
    file_path = monitor.get("file_path")
    kind = monitor["monitor_kind"]
    rolled_back = False
    rollback_error = None

    if history_snapshot and file_path:
        snapshot_path = Path(history_snapshot)
        version_name = snapshot_path.name
        history_script = Path(__file__).parent / "history.py"
        try:
            result = subprocess.run(
                [sys.executable, str(history_script), "restore", file_path, version_name],
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode == 0:
                rolled_back = True
            else:
                rollback_error = result.stderr.strip()
        except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
            rollback_error = str(exc)
    else:
        rollback_error = "history_snapshot or file_path missing on monitor"

    rollback = {
        "revision_id": monitor.get("revision_id"),
        "monitor_kind": kind,
        "file_path": file_path,
        "agent": monitor.get("agent"),
        "history_snapshot": history_snapshot,
        "rolled_back": rolled_back,
        "rollback_error": rollback_error,
        "rolled_back_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "worst_signal": vote.get("worst_signal"),
        "worst_drop": vote.get("worst_drop"),
        "majority_below": vote.get("majority_below"),
        "consecutive_below": monitor.get("consecutive_below_baseline", 0),
        "current_vector": current_vector,
        "baseline_vector": monitor.get("baseline"),
    }

    stream_name = _KIND_TO_STREAM.get(kind)
    if stream_name and rolled_back:
        try:
            from _fileops import locked_append_jsonl
            entry = {
                "revision_id": f"{monitor.get('revision_id')}-rollback",
                "previous_revision_id": monitor.get("revision_id"),
                "ts": rollback["rolled_back_at"],
                "file_kind": _KIND_TO_SNAPSHOT.get(kind),
                "file_path": file_path,
                "agent": monitor.get("agent"),
                "change_class": "rollback",
                "before_hash": None,
                "after_hash": None,
                "history_snapshot": history_snapshot,
                "signal_source": "backpressure-rollback",
                "signal_evidence": [{
                    "type": "metric_vector",
                    "worst_signal": vote.get("worst_signal"),
                    "worst_drop": vote.get("worst_drop"),
                    "majority_below": vote.get("majority_below"),
                }],
                "reasoning": (
                    f"Auto-rollback: {monitor.get('consecutive_below_baseline')} consecutive "
                    f"degraded windows; worst signal {vote.get('worst_signal')} dropped "
                    f"{vote.get('worst_drop')}; {vote.get('majority_below')} signals below threshold."
                ),
                "status": "final",
            }
            locked_append_jsonl(WORLD_DIR / stream_name, entry)
            # Phase 5.3: board post + email notification on rollback
            rollback["board_post_id"] = _post_rollback_board(entry)
            rollback["user_notify_ref"] = _email_rollback(entry)
        except Exception as exc:
            rollback["stream_append_error"] = str(exc)

    return rollback


def _post_rollback_board(rollback_entry):
    """Post a decisions-channel entry for an auto-rollback. Returns msg ID or None."""
    import subprocess
    file_kind = rollback_entry.get("file_kind", "")
    board_type = _FILE_KIND_TO_ROLLBACK_BOARD_TYPE.get(file_kind, "evolution-rollback")
    file_path = rollback_entry.get("file_path") or "?"
    revision_id = rollback_entry.get("revision_id") or "?"
    agent = rollback_entry.get("agent") or os.environ.get("MIND_AGENT", "")
    reasoning = (rollback_entry.get("reasoning") or "").strip()

    body = (
        f"**{board_type}** — `{file_path}`\n\n"
        f"- rollback revision: `{revision_id}`\n"
        f"- previous revision: `{rollback_entry.get('previous_revision_id')}`\n"
        f"- agent: {agent}\n\n"
        f"{reasoning}"
    )
    tags = ",".join(t for t in (agent, Path(file_path).stem, "rollback") if t)
    # Call board.py directly (rb-370 — bypass bash shim on Windows).
    bp_script = str(Path(__file__).parent / "board.py")
    env = os.environ.copy()
    if agent:
        env["MIND_AGENT"] = agent
    try:
        result = subprocess.run(
            [sys.executable, bp_script, "post", "--channel", "decisions",
             "--type", board_type, "--tags", tags],
            input=body, capture_output=True, text=True, env=env, timeout=20,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        print(f"WARN: rollback board-post failed: {exc}", file=sys.stderr)
        return None
    if result.returncode != 0:
        print(f"WARN: rollback board-post returned {result.returncode}: {result.stderr.strip()}", file=sys.stderr)
        return None
    msg_id = result.stdout.strip().splitlines()[-1].strip() if result.stdout.strip() else None
    if not msg_id or not msg_id.startswith("msg-"):
        return None
    return msg_id


def _email_rollback(rollback_entry):
    """Send user-notification email about an auto-rollback. Returns notify ref or None.

    Honors MIND_EVOLUTION_NOTIFY_DRYRUN=1 (skips subprocess, returns dry-run sentinel).
    """
    import subprocess
    import json as _json
    file_kind = rollback_entry.get("file_kind", "")
    file_path = rollback_entry.get("file_path") or "?"
    revision_id = rollback_entry.get("revision_id") or "?"
    agent = rollback_entry.get("agent") or os.environ.get("MIND_AGENT", "")
    reasoning = (rollback_entry.get("reasoning") or "").strip()

    subject = f"Auto-rollback: {file_kind} {file_path}"
    body = (
        f"Backpressure auto-rolled back a recent edit to {file_path}.\n\n"
        f"Rollback revision: {revision_id}\n"
        f"Previous revision: {rollback_entry.get('previous_revision_id')}\n"
        f"Agent: {agent}\n\n"
        f"{reasoning}\n\n"
        f"This is a post-rollback notification. The original edit is preserved in the event "
        f"stream for audit; the file has been restored to its pre-edit state from .history/."
    )

    if os.environ.get("MIND_EVOLUTION_NOTIFY_DRYRUN", "").strip() in ("1", "true", "yes"):
        print(f"NOTIFY DRY-RUN: would email rollback ({subject})", file=sys.stderr)
        return f"dry-run:rollback:{revision_id}"

    # Notification-routing gate (). An auto-rollback is a `completion`:
    # backpressure DETECTED the regression and ALREADY restored the file, which
    # is verbatim the class the 2026-08-10 directive names -- "if there is an
    # error, you handle it, i do not need to know". The gate still SENDS when the
    # subject or body names a human-only class, so a rollback that touched a
    # credential or a billing path is not silenced by this.
    _nrg = None
    try:
        import notification_routing_gate as _nrg  # type: ignore
        label, gate_reason, _dest = _nrg.decide_and_log(
            "completion", subject, body,
            caller="meta-backpressure.py:_email_rollback")
    except Exception as exc:  # noqa: BLE001 - inverted fail-safe: send
        label, gate_reason = ("send",
                              "routing gate unimportable (%s) — inverted "
                              "fail-safe sends" % type(exc).__name__)
    if label == "suppress":
        ok, detail = _nrg.post_suppression_breadcrumb(
            subject, body, caller="meta-backpressure.py:_email_rollback",
            reason=gate_reason, tags=["auto-rollback", file_kind or "unknown"])
        if ok:
            return f"suppressed:rollback:{revision_id}"
        # The breadcrumb did NOT land, so suppressing now would DELETE the
        # notification rather than re-route it (). Fall through and
        # send: the user getting an email he did not need is the cheap error.
        print(f"WARN: suppression breadcrumb failed ({detail}) — sending instead",
              file=sys.stderr)

    payload = {
        "InfoType": "Self-Program-Evolution-Rollback",
        "Title": subject,
        "InfoMessage": subject,
        "Body": body,
        # Provenance stamp — email-send.sh refuses payloads without it ().
        "XPayloadProvenance": "meta-backpressure/v1",
    }
    email_script = (WORLD_DIR / "scripts" / "email-send.sh").as_posix()
    env = os.environ.copy()
    if agent:
        env["MIND_AGENT"] = agent
    try:
        result = subprocess.run(
            bash_cmd(email_script),
            input=_json.dumps(payload), capture_output=True, text=True,
            env=env, timeout=30,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        print(f"WARN: rollback email-send failed: {exc}", file=sys.stderr)
        return None
    if result.returncode != 0:
        print(f"WARN: rollback email-send returned {result.returncode}: {result.stderr.strip()}", file=sys.stderr)
        return None
    return f"email:rollback:{revision_id}"


def cmd_evolution_monitor(args):
    """Create a new evolution monitor (Self/Program/Skill/Rule edit).

    Stores in the SAME meta/backpressure.yaml file as meta_strategy monitors,
    keyed by revision_id (unique by construction).
    """
    ev_cfg = load_evolution_config()
    data = ensure_state()
    monitors = data.get("active_monitors", [])

    # Enforce max_active_monitors (raised to 15 per D4)
    cap = ev_cfg.get("max_active_monitors", 15)
    if len(monitors) >= cap:
        # Evict oldest evolution monitor (preserve meta_strategy monitors)
        for i, m in enumerate(monitors):
            if m.get("monitor_kind") in EVOLUTION_KINDS:
                evicted_id = m.get("revision_id", "?")
                monitors.pop(i)
                print(f"BACKPRESSURE: Evicted oldest evolution monitor {evicted_id} (cap reached)",
                      file=sys.stderr)
                break

    try:
        baseline = json.loads(args.baseline_vector) if args.baseline_vector else {}
    except json.JSONDecodeError as exc:
        print(f"ERROR: --baseline-vector must be JSON: {exc}", file=sys.stderr)
        sys.exit(2)

    monitor = {
        "monitor_kind": args.monitor_kind,
        "revision_id": args.revision_id,
        "file_path": args.file_path,
        "agent": args.agent,
        "history_snapshot": args.history_snapshot,
        "baseline": baseline,
        "metric_samples": [],
        "consecutive_below_baseline": 0,
        "consecutive_above_baseline": 0,
        "status": "monitoring",
        "created": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
    }
    monitors.append(monitor)
    data["active_monitors"] = monitors
    write_yaml(BP_PATH, data)

    print(json.dumps({
        "status": "created",
        "monitor_kind": args.monitor_kind,
        "revision_id": args.revision_id,
        "signal_count": len(baseline),
    }))


def cmd_evolution_check(args):
    """Re-sample metric vector for all active evolution monitors and update counters.

    Fires rollback when consecutive_below_baseline >= regression_window.
    Fires graduation when consecutive_above_baseline >= graduation_window.

    Returns JSON with rollback_actions, graduated, and active_monitors_count.
    """
    ev_cfg = load_evolution_config()
    data = ensure_state()
    monitors = data.get("active_monitors", [])
    per_kind = ev_cfg.get("per_kind", {})

    rollback_actions = []
    graduated = []

    for monitor in monitors:
        kind = monitor.get("monitor_kind")
        if kind not in EVOLUTION_KINDS:
            continue
        if monitor.get("status") != "monitoring":
            continue

        kind_cfg = per_kind.get(kind, {})
        regression_window = kind_cfg.get("regression_window", 6)
        graduation_window = kind_cfg.get("graduation_window", 15)

        # Sample current vector
        current = _sample_vector(kind, monitor.get("file_path"), monitor.get("agent"))
        if not current:
            # Sampling failed — skip this iteration; do NOT count against the monitor.
            continue
        monitor["metric_samples"].append({
            "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "vector": current,
        })
        # Keep only last graduation_window+regression_window samples (prevent unbounded growth)
        keep = graduation_window + regression_window + 5
        monitor["metric_samples"] = monitor["metric_samples"][-keep:]

        vote = _aggregate_vote(monitor.get("baseline", {}), current, kind, ev_cfg)
        if vote["vote"] == "below":
            monitor["consecutive_below_baseline"] += 1
            monitor["consecutive_above_baseline"] = 0
        else:  # "above" — binary opposite of "below" per §7.2
            monitor["consecutive_above_baseline"] += 1
            monitor["consecutive_below_baseline"] = 0

        if monitor["consecutive_below_baseline"] >= regression_window:
            monitor["status"] = "rolled_back"
            rollback = _evolution_rollback(monitor, ev_cfg, current, vote)
            rollback_actions.append(rollback)
            data.setdefault("rollback_history", []).append(rollback)
        elif monitor["consecutive_above_baseline"] >= graduation_window:
            monitor["status"] = "graduated"
            graduated.append({
                "revision_id": monitor.get("revision_id"),
                "monitor_kind": kind,
                "file_path": monitor.get("file_path"),
                "samples_collected": len(monitor["metric_samples"]),
            })

    # Drop non-monitoring entries (rolled_back, graduated)
    data["active_monitors"] = [m for m in monitors
                               if m.get("status") == "monitoring"
                               or m.get("monitor_kind") not in EVOLUTION_KINDS]
    write_yaml(BP_PATH, data)

    print(json.dumps({
        "rollback_actions": rollback_actions,
        "graduated": graduated,
        "active_monitors_count": len([m for m in data["active_monitors"]
                                       if m.get("monitor_kind") in EVOLUTION_KINDS]),
    }, ensure_ascii=False, default=str))


def _parse_value(raw):
    """Auto-detect type from string."""
    if raw == "null":
        return None
    if raw == "true":
        return True
    if raw == "false":
        return False
    try:
        return int(raw)
    except (ValueError, TypeError):
        pass
    try:
        return float(raw)
    except (ValueError, TypeError):
        pass
    return raw


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description="Backpressure gate for meta-strategy changes")
    sub = parser.add_subparsers(dest="command", required=True)

    p_mon = sub.add_parser("monitor", help="Create a new monitor")
    p_mon.add_argument("--change-id", required=True, help="Meta change ID (mc-NNN)")
    p_mon.add_argument("--file", required=True, help="Strategy file (relative to meta/)")
    p_mon.add_argument("--field", required=True, help="Dot-notation field path")
    p_mon.add_argument("--old", required=True, help="Old value before change")
    p_mon.add_argument("--new", required=True, help="New value after change")
    p_mon.add_argument("--baseline", required=True, help="Current imp@k baseline")

    p_check = sub.add_parser("check", help="Check monitors against a learning value")
    p_check.add_argument("--learning-value", required=True, help="Learning value from Step 8.8")

    p_grad = sub.add_parser("graduate", help="Graduate a monitor")
    p_grad.add_argument("--change-id", required=True, help="Meta change ID to graduate")

    sub.add_parser("status", help="List monitors and rollback history")

    p_cool = sub.add_parser("cooldown-check", help="Check if fields are in cooldown")
    p_cool.add_argument("--window", default="20", help="Cooldown window in goals (default: 20)")

    # Evolution-monitor commands (per world/conventions/self-program-evolution.md)
    p_evmon = sub.add_parser("evolution-monitor",
                              help="Create a monitor for Self/Program/Skill/Rule edit")
    p_evmon.add_argument("--monitor-kind", required=True,
                          choices=sorted(EVOLUTION_KINDS),
                          help="Edit kind to monitor")
    p_evmon.add_argument("--revision-id", required=True,
                          help="Unique revision ID from <kind>-evolution.jsonl")
    p_evmon.add_argument("--file-path", required=True,
                          help="Edited file path (relative or absolute)")
    p_evmon.add_argument("--agent", default=os.environ.get("MIND_AGENT", "").strip() or None,
                          help="Editing agent (defaults to MIND_AGENT env)")
    p_evmon.add_argument("--history-snapshot", required=True,
                          help="Absolute path to .history/ snapshot file for rollback")
    p_evmon.add_argument("--baseline-vector", required=True,
                          help="JSON dict of signal_name → 0..1 float (from evolution-snapshot-metrics.py)")

    sub.add_parser("evolution-check",
                    help="Re-sample evolution monitors and update counters (fires rollback/graduation)")

    return parser


DISPATCH = {
    "monitor": cmd_monitor,
    "check": cmd_check,
    "graduate": cmd_graduate,
    "status": cmd_status,
    "cooldown-check": cmd_cooldown_check,
    "evolution-monitor": cmd_evolution_monitor,
    "evolution-check": cmd_evolution_check,
}


def main():
    parser = build_parser()
    args = parser.parse_args()
    DISPATCH[args.command](args)


if __name__ == "__main__":
    main()
