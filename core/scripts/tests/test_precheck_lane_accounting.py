""" -- the `precheck-end` summary accounts for LANES, not only decisions.

Before this goal a `precheck-end` row could say `sweeps_dropped: 0` over a run that had
asked the meter about a fraction of the tier table's lanes. The row carried neither the
denominator nor the names of the lanes that never asked, so "nothing was dropped" read
as "everything ran" (guard-2832: the meter can only count a sweep that asks it).

These tests drive the REAL bash meter against a tmp agent dir (MIND_AGENT_DIR, the
documented test-only seam), because a mocked meter would test this file's idea of the
meter. The lane universe is derived from the tier table through `parse_tier_table`, never
a hardcoded count (the table grows). Bulk decision rows are written into the open
window's state file instead of through 130 subprocess calls; that shortcut is pinned to
the real `check` / `executed` ops by test_injected_rows_have_the_real_ops_shape, so the
fixture cannot drift from what the meter writes.

THE LOAD-BEARING CASES are the two guard-5163 fixture pairs:
test_the_discriminator_is_not_vacuous (two runs the OLD counters cannot tell apart) and
test_never_offered_and_offered_then_dropped_are_different_buckets (the two ways a lane
fails to execute, which the goal says must stop reading alike).
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

_SCRIPTS = Path(__file__).resolve().parent.parent
_METER = _SCRIPTS / "aspirations-precheck-budget-meter.sh"


def _load(stem, filename):
    spec = importlib.util.spec_from_file_location(stem, _SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(_SCRIPTS))
    spec.loader.exec_module(mod)
    return mod


io_mod = _load("iteration_open_for_lane_accounting", "iteration-open.py")
db = _load("precheck_deferrable_battery_for_lane_accounting", "precheck-deferrable-battery.py")

TABLE = io_mod.parse_tier_table()
NAMES = [r["sweep"] for r in TABLE]
TIER = {r["sweep"]: r["tier"] for r in TABLE}
# The rows the meter cannot see by design, read from the registry that implements it.
UNMETERED = sorted({n for lane in db.LANES if not lane["meter_name"] for n in lane["covers"]})
METERED = [n for n in NAMES if n not in UNMETERED]

# The keys a `precheck-end` row carried before this goal, in their written order.
OLD_KEYS = [
    "ts", "event", "total_elapsed_ms", "cap_ms", "zone", "sweeps_ran", "sweeps_dropped",
    "always_run_count", "tail_considered", "tail_reached", "sweeps_executed", "tail_executed",
]
OLD_COUNTERS = ("zone", "sweeps_ran", "sweeps_dropped", "always_run_count",
                "tail_considered", "sweeps_executed", "tail_executed")

# Deferrable and NOT retrospection-class, so a tight-zone drop is a genuine zone drop and
# not a reserve override (test_precheck_budget_meter_live_zone.py explains the same pick).
DROPPABLE = ("locus-sweep", "phantom-goal-audit")


# -- the harness ---------------------------------------------------------------

def _meter(agent_dir, *args, env_extra=None):
    env = dict(os.environ)
    env["MIND_AGENT_DIR"] = str(agent_dir)
    env.pop("BODY_ROLE", None)
    env.update(env_extra or {})
    r = subprocess.run(
        # guard-581: .as_posix(), never str(Path) -- bash strips the backslashes.
        [BASH, _METER.as_posix(), *args],
        capture_output=True, text=True, timeout=120, env=env,
        cwd=str(_SCRIPTS.parent.parent),
    )
    return r.returncode, r.stdout.strip()


def _agent(tmp_path, name):
    d = tmp_path / name
    (d / "session").mkdir(parents=True)
    return d


def _rows(agent_dir):
    log = Path(agent_dir) / "session" / "precheck-drops.jsonl"
    if not log.is_file():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()
            if line.strip() and '"precheck-end"' in line]


def _window(agent_dir, tight=False):
    """Open a real meter window. A tight sensor is written BEFORE `start`, so its mtime
    is behind start_ms and the snapshot governs (the live-zone refresh does not apply)."""
    if tight:
        (agent_dir / "session" / "context-budget.json").write_text(
            json.dumps({"zone": "tight", "used_pct": 80}), encoding="utf-8")
    rc, _ = _meter(agent_dir, "start")
    assert rc == 0


def _row(decision, lane):
    """A state row in the shape the real ops write (pinned by the shape test)."""
    row = {"sweep": lane, "tier": TIER[lane], "decision": decision,
           "reason": "lane-completed" if decision == "executed" else "test-fixture"}
    if decision != "executed":
        row["elapsed_ms"] = 0
    return row


def _inject(agent_dir, offered=(), executed=(), refused=()):
    path = agent_dir / "session" / "precheck-budget-state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["sweeps"] += [_row("run", n) for n in offered]
    state["sweeps"] += [_row("drop", n) for n in refused]
    state["sweeps"] += [_row("executed", n) for n in executed]
    path.write_text(json.dumps(state), encoding="utf-8")


def _run(agent_dir, offered=(), executed=(), refused=(), tight=False, env_extra=None):
    _window(agent_dir, tight)
    _inject(agent_dir, offered, executed, refused)
    rc, out = _meter(agent_dir, "end", env_extra=env_extra)
    rows = _rows(agent_dir)
    assert rc == 0 and len(rows) == 1, (rc, out, rows)
    return rows[0], out


# -- the discriminators --------------------------------------------------------

def test_full_coverage_and_a_dark_run_both_read_sweeps_dropped_zero(tmp_path):
    """The goal's headline, asserted rather than described: the meter's own drop counter
    is blind to lanes that never asked, and the new fields are not."""
    dark = METERED[:20]
    full, _ = _run(_agent(tmp_path, "full"), offered=METERED, executed=METERED)
    part, _ = _run(_agent(tmp_path, "part"), offered=METERED[20:], executed=METERED[20:])

    assert full["sweeps_dropped"] == part["sweeps_dropped"] == 0      # the defect
    assert full["lanes_not_executed"] == 0 and full["lanes_never_offered"] == 0
    assert full["lanes_executed"] == len(METERED)
    assert part["lanes_not_executed"] == part["lanes_never_offered"] == len(dark)
    assert part["lanes_never_offered_names"] == dark
    assert part["lanes_executed"] == len(METERED) - len(dark)


def test_the_discriminator_is_not_vacuous(tmp_path):
    """guard-5163: a discriminator that takes the SAME value on the states it exists to
    separate is decoration. These two runs have IDENTICAL pre-existing counters and
    cover different lanes; only the new fields can say which lanes went dark."""
    deferrable = [n for n in METERED if TIER[n] == "deferrable"]
    left, right = deferrable[:10], deferrable[10:20]
    a, _ = _run(_agent(tmp_path, "a"), offered=left, executed=left)
    b, _ = _run(_agent(tmp_path, "b"), offered=right, executed=right)

    assert {k: a[k] for k in OLD_COUNTERS} == {k: b[k] for k in OLD_COUNTERS}
    assert a["lanes_executed"] == b["lanes_executed"] == 10
    assert a["lanes_never_offered_names"] != b["lanes_never_offered_names"]
    assert not set(left) & set(a["lanes_never_offered_names"])
    assert set(left) <= set(b["lanes_never_offered_names"])


def test_never_offered_and_offered_then_dropped_are_different_buckets(tmp_path):
    """Outcome 1. Both leave a lane unexecuted; only one is a drop. The real tight-zone
    drop path produces the second, so a 'drop' here is a decision and not a fail-open."""
    rest = [n for n in METERED if n not in DROPPABLE]

    zone = _agent(tmp_path, "zone")
    _window(zone, tight=True)
    for lane in DROPPABLE:
        assert _meter(zone, "check", lane)[1] == "drop", lane
    _inject(zone, offered=rest, executed=rest)
    _meter(zone, "end")
    z = _rows(zone)[0]

    n, _ = _run(_agent(tmp_path, "dark"), offered=rest, executed=rest)

    assert z["lanes_not_executed"] == n["lanes_not_executed"] == len(DROPPABLE)
    assert (z["lanes_offered_dropped"], z["lanes_never_offered"]) == (len(DROPPABLE), 0)
    assert (n["lanes_offered_dropped"], n["lanes_never_offered"]) == (0, len(DROPPABLE))
    assert (z["sweeps_dropped"], n["sweeps_dropped"]) == (len(DROPPABLE), 0)
    assert z["zone"] == "tight" and n["zone"] != "tight"


def test_every_metered_lane_is_in_exactly_one_bucket(tmp_path):
    ex, granted, refused = METERED[0:10], METERED[10:15], METERED[15:18]
    never = METERED[18:]
    row, _ = _run(_agent(tmp_path, "mix"), offered=ex + granted, executed=ex, refused=refused)

    assert row["lanes_executed"] == len(ex)
    assert row["lanes_granted_not_executed"] == len(granted)
    assert row["lanes_offered_dropped"] == len(refused)
    assert row["lanes_never_offered"] == len(never)
    assert row["lanes_never_offered_names"] == never
    assert row["lanes_not_executed"] == (
        row["lanes_offered_dropped"] + row["lanes_granted_not_executed"]
        + row["lanes_never_offered"])
    assert row["lanes_executed"] + row["lanes_not_executed"] == len(METERED)
    assert row["lanes_total"] == len(NAMES)


def test_a_lane_dropped_then_executed_counts_as_executed(tmp_path):
    """The buckets are exclusive, tested in order: evidence of execution wins."""
    lane = METERED[0]
    row, _ = _run(_agent(tmp_path, "both"), refused=[lane], executed=[lane])
    assert row["lanes_executed"] == 1
    assert row["lanes_offered_dropped"] == 0
    assert lane not in row["lanes_never_offered_names"]


def test_a_lane_that_executed_without_asking_is_not_never_offered(tmp_path):
    """The hand-run case (, branch (i)): the lane ran and reported, but nobody
    asked the meter for permission. It executed; calling it 'never offered' would blame
    the wrong lane for a gap that is not there."""
    lane = METERED[0]
    row, _ = _run(_agent(tmp_path, "unasked"), executed=[lane])
    assert row["lanes_executed"] == 1
    assert lane not in row["lanes_never_offered_names"]
    assert row["lanes_never_offered"] == len(METERED) - 1
    assert row["sweeps_ran"] == 0                  # the old counter never saw it


def test_lanes_are_counted_by_distinct_name_not_by_report(tmp_path):
    """sweeps_executed counts invocations, so a lane that reports five times adds five
    (the unreconciled tail_executed 54 over tail_considered 53 in the g-115-8001 reading)."""
    lane = "defer-recheck"
    row, _ = _run(_agent(tmp_path, "dup"), offered=[lane], executed=[lane] * 5)
    assert row["sweeps_executed"] == 5
    assert row["lanes_executed"] == 1


# -- the universe and the by-design exclusion -----------------------------------

def test_the_universe_is_the_tier_table_not_a_constant(tmp_path):
    row, _ = _run(_agent(tmp_path, "empty"))        # nothing ever asked
    assert row["lanes_total"] == len(NAMES)
    assert row["lanes_executed"] == 0
    assert row["lanes_not_executed"] == len(METERED)
    assert row["lanes_never_offered_names"] == METERED      # table order, minus unmetered
    assert set(row["lanes_never_offered_names"]) <= set(NAMES)


def test_the_table_is_read_at_run_time(tmp_path):
    """A three-row table gives three lanes. A baked-in universe would still say 74."""
    table = tmp_path / "table.md"
    table.write_text(
        "| Phase | Sweep name | Tier | Invocation |\n|---|---|---|---|\n"
        "| 1 | tree-debt-gate | always-run | x |\n"
        "| 2 | defer-recheck | medium | y |\n"
        f"| 3 | {UNMETERED[0]} | deferrable | same cadence battery |\n",
        encoding="utf-8")
    a = _agent(tmp_path, "tiny")
    row, _ = _run(a, offered=["tree-debt-gate"], executed=["tree-debt-gate"],
                  env_extra={"PRECHECK_TIER_TABLE_MD": str(table)})
    assert row["lanes_total"] == 3
    assert row["lanes_unmetered"] == 1
    assert row["lanes_executed"] == 1
    assert row["lanes_never_offered_names"] == ["defer-recheck"]


def test_the_meters_unmetered_list_is_the_battery_registrys_unmetered_cover():
    text = _METER.read_text(encoding="utf-8")
    m = re.search(r'^UNMETERED_BY_DESIGN="([^"]*)"', text, re.M)
    assert m, "UNMETERED_BY_DESIGN not found in the meter"
    assert sorted(m.group(1).split()) == UNMETERED
    assert set(UNMETERED) <= set(NAMES), sorted(set(UNMETERED) - set(NAMES))
    assert UNMETERED, "the registry reports no unmetered lane; the exclusion has no subject"


def test_unmetered_rows_are_their_own_bucket_and_not_never_offered(tmp_path):
    row, _ = _run(_agent(tmp_path, "um"), offered=METERED, executed=METERED)
    assert row["lanes_unmetered"] == len(UNMETERED)
    assert row["lanes_never_offered"] == 0 and row["lanes_never_offered_names"] == []
    assert row["lanes_executed"] + row["lanes_unmetered"] == row["lanes_total"]


def test_an_unmetered_row_that_reaches_the_meter_counts_as_the_lane_it_is(tmp_path):
    """A hand-run fallback invocation of a cadence row is evidence; it is not ignored."""
    lane = UNMETERED[0]
    row, _ = _run(_agent(tmp_path, "hand"), offered=METERED + [lane], executed=METERED + [lane])
    assert row["lanes_unmetered"] == len(UNMETERED) - 1
    assert row["lanes_executed"] == len(METERED) + 1
    assert row["lanes_total"] == len(NAMES)


# -- what must NOT change --------------------------------------------------------

def test_the_new_fields_are_appended_after_every_old_one(tmp_path):
    row, _ = _run(_agent(tmp_path, "order"), offered=METERED[:3], executed=METERED[:3])
    keys = list(row)
    assert keys[:len(OLD_KEYS)] == OLD_KEYS
    assert all(k.startswith("lanes_") for k in keys[len(OLD_KEYS):]), keys[len(OLD_KEYS):]


def test_drop_semantics_are_unchanged(tmp_path):
    """Outcome 3. Always-run never drops, the tight-zone rule drops the deferrable tier,
    and `end` neither changes a verdict nor adds a drop path."""
    a = _agent(tmp_path, "sem")
    _window(a, tight=True)
    assert _meter(a, "check", "tree-debt-gate")[1] == "run"
    assert _meter(a, "check", DROPPABLE[0])[1] == "drop"
    assert _meter(a, "check", "defer-recheck")[1] == "run"
    _meter(a, "end")
    row = _rows(a)[0]
    assert (row["sweeps_ran"], row["sweeps_dropped"]) == (2, 1)
    assert row["lanes_offered_dropped"] == 1 and row["lanes_granted_not_executed"] == 2


def test_injected_rows_have_the_real_ops_shape(tmp_path):
    """Pins the shortcut every bulk test above relies on."""
    a = _agent(tmp_path, "shape")
    _window(a, tight=True)
    _meter(a, "check", "tree-debt-gate")
    _meter(a, "check", DROPPABLE[0])
    _meter(a, "executed", "tree-debt-gate")
    state = json.loads((a / "session" / "precheck-budget-state.json").read_text(encoding="utf-8"))
    real = {r["decision"]: set(r) for r in state["sweeps"]}
    assert set(real) == {"run", "drop", "executed"}, real
    for decision, keys in real.items():
        assert set(_row(decision, "tree-debt-gate")) == keys, decision


def test_the_existing_shortfall_classifier_still_reads_the_new_row(tmp_path):
    """classify_shortfall is the one consumer that reads the tail counters; additive keys
    must not disturb it."""
    row, _ = _run(_agent(tmp_path, "cls"), offered=METERED[:6], executed=METERED[:4])
    battery = {"executed_count": 4, "dropped": [], "blind": [], "witness_failed": []}
    out = db.classify_shortfall(row, battery)
    assert "error" not in out, out
    assert out["shortfall"] == row["tail_considered"] - row["tail_executed"]


# -- failing to read the table is loud, never zero --------------------------------

def test_an_unreadable_table_nulls_the_lane_fields_and_says_why(tmp_path):
    a = _agent(tmp_path, "gone")
    _window(a)
    rc, out = _meter(a, "end", env_extra={"PRECHECK_TIER_TABLE_MD": str(tmp_path / "absent.md")})
    row = _rows(a)[0]
    assert rc == 0
    assert row["sweeps_ran"] == 0                       # the old fields are untouched
    lane_keys = [k for k in row if k.startswith("lanes_") and k != "lanes_error"]
    assert lane_keys and all(row[k] is None for k in lane_keys), row
    assert "FileNotFoundError" in row["lanes_error"]
    assert "LANES UNAVAILABLE" in out


def test_a_table_with_zero_rows_is_an_error_and_not_an_empty_universe(tmp_path):
    empty = tmp_path / "empty.md"
    empty.write_text("# no table here\n", encoding="utf-8")
    a = _agent(tmp_path, "zero")
    row, out = _run(a, env_extra={"PRECHECK_TIER_TABLE_MD": str(empty)})
    assert row["lanes_total"] is None and row["lanes_never_offered"] is None
    assert "zero rows" in row["lanes_error"]
    assert "LANES UNAVAILABLE" in out


# -- the reader of the summary alone ----------------------------------------------

def test_end_prints_the_lane_line_even_when_nothing_is_missing(tmp_path):
    """Outcome 2, on the path a person reads. A clean run says how much it covered."""
    row, out = _run(_agent(tmp_path, "clean"), offered=METERED, executed=METERED)
    want = (f"LANES: {len(METERED)} of {len(METERED)} metered tier-table lanes executed; "
            f"0 did not (0 never offered, 0 offered and dropped, 0 granted but not executed); "
            f"{len(UNMETERED)} unmetered by design.")
    assert want in out, out
    assert "Never offered" not in out


def test_the_printed_names_are_capped_but_the_row_is_not(tmp_path):
    row, out = _run(_agent(tmp_path, "cap"))
    printed = out.split("Never offered: ")[1].split(" (+")[0].split(", ")
    assert printed == METERED[:12]
    assert f"(+{len(METERED) - 12} more, all named in the row)" in out
    assert row["lanes_never_offered_names"] == METERED
