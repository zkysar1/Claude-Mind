"""Tests for cross-session-scan.py (/boot Step 5C's cross-session window).

Every store is a fixture served by an injected runner; nothing reads a live
journal, aspiration queue or pipeline.
"""

import importlib.util
import io
import json
import re
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "core" / "scripts" / "cross-session-scan.py"
WRAPPER = ROOT / "core" / "scripts" / "cross-session-scan.sh"
BOOT = ROOT / ".claude" / "skills" / "boot" / "SKILL.md"

spec = importlib.util.spec_from_file_location("cross_session_scan", SCRIPT)
css = importlib.util.module_from_spec(spec)
spec.loader.exec_module(css)


def goal(gid, category, status="completed"):
    return {"id": gid, "category": category, "status": status}


def asp(aid, *goals):
    return {"id": aid, "status": "active", "goals": list(goals)}


def session(n, date, *gids):
    return {"session": n, "date": date, "goals_completed": list(gids)}


def hyp(hid, category, outcome, resolved_at=None, stage="resolved", outcome_date=None):
    r = {"id": hid, "category": category, "outcome": outcome, "stage": stage}
    if resolved_at:
        r["resolved_at"] = resolved_at
    if outcome_date:
        r["outcome_date"] = outcome_date
    return r


def fake_run(journal, world_live=(), world_arch=(), agent_live=(), agent_arch=(),
             stages=None, calls=None, fail=None):
    """A runner keyed on the wrapper name and its flag; `fail` maps a key to (rc, out, err)."""
    stages = stages or {}
    table = {
        ("journal-read.sh", "--recent"): journal,
        ("aspirations-read.sh", "--active-compact"): list(world_live),
        ("aspirations-read.sh", "--archive"): list(world_arch),
        ("agent-aspirations-read.sh", "--active-compact"): list(agent_live),
        ("agent-aspirations-read.sh", "--archive"): list(agent_arch),
    }

    def run(cmd):
        script = next(Path(c).name for c in cmd if str(c).endswith(".sh"))
        args = cmd[cmd.index(next(c for c in cmd if str(c).endswith(".sh"))) + 1:]
        if calls is not None:
            calls.append((script, list(args)))
        if script == "pipeline-read.sh":
            key = ("pipeline-read.sh", args[1])
            if fail and key in fail:
                return fail[key]
            return 0, json.dumps(stages.get(args[1], [])), ""
        key = (script, args[0])
        if fail and key in fail:
            return fail[key]
        return 0, json.dumps(table[key]), ""
    return run


def main(run, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = css.main(list(argv), run=run)
    return rc, out.getvalue(), err.getvalue()


JOURNAL = [  # newest first, as journal-read.sh --recent returns it
    session(5, "2026-12-19", "g-010-05"),
    session(4, "2026-12-18", "g-010-04", "g-020-01"),
    session(3, "2026-12-17", "g-010-03"),
    session(2, "2026-12-16", "g-020-02"),
    session(1, "2026-12-15", "g-010-01"),
]
WORLD = [asp("asp-010", goal("g-010-01", "billing"), goal("g-010-03", "billing"),
             goal("g-010-04", "billing"), goal("g-010-05", "billing"),
             goal("g-010-09", "billing", "pending")),
         asp("asp-020", goal("g-020-01", "search"), goal("g-020-02", "search"),
             goal("g-020-07", "onboarding", "pending"),
             goal("g-020-08", "onboarding", "completed"))]
BILLING = ([hyp("b%d" % i, "billing", o, "2026-12-%02dT10:00:00" % (1 + i))
            for i, o in enumerate(["CONFIRMED", "CONFIRMED", "CORRECTED", "CORRECTED", "CORRECTED"])]
           + [hyp("n%d" % i, "billing", o, "2026-12-%02dT09:00:00" % (16 + i))
              for i, o in enumerate(["CONFIRMED", "CORRECTED", "CORRECTED", "CORRECTED"])])


def test_repeated_category_lists_both_accuracy_rates():
    rc, out, _ = main(fake_run(JOURNAL, WORLD, stages={"resolved": BILLING}))
    assert rc == 0
    rep = json.loads(out)["repeated"]
    assert [r["category"] for r in rep] == ["billing"]
    b = rep[0]
    assert b["sessions_touched"] == 4 and b["sessions"] == [1, 3, 4, 5]
    assert b["before"] == {"confirmed": 2, "total": 5, "pct": 40.0}
    assert b["inside"] == {"confirmed": 1, "total": 4, "pct": 25.0}
    assert b["improved"] is False


def test_window_since_is_earliest_session_date():
    rc, out, _ = main(fake_run(JOURNAL, WORLD))
    w = json.loads(out)["window"]
    assert w["since"] == "2026-12-15" and w["sessions"] == [1, 2, 3, 4, 5]


def test_below_min_sessions_is_touched_not_repeated():
    rc, out, _ = main(fake_run(JOURNAL, WORLD))
    rep = json.loads(out)
    assert "search" not in [r["category"] for r in rep["repeated"]]
    assert {"category": "search", "sessions_touched": 2} in rep["touched"]
    rc, out, _ = main(fake_run(JOURNAL, WORLD), "--min-sessions", "2")
    assert "search" in [r["category"] for r in json.loads(out)["repeated"]]


def test_active_category_in_no_session_is_untouched():
    rc, out, _ = main(fake_run(JOURNAL, WORLD))
    un = json.loads(out)["untouched"]
    assert un == [{"category": "onboarding", "goals": 2, "open_goals": 1}]


def test_only_the_top_untouched_categories_print_and_the_total_is_stated():
    """A live queue has hundreds of categories: printing them all buried the rest."""
    asp = [{"id": "asp-%03d" % k, "status": "active",
            "goals": [goal("g-%03d-%02d" % (k, j), "cat-%02d" % k, "pending") for j in range(1, k + 1)]}
           for k in range(1, 31)]
    rc, out, _ = main(fake_run([], asp), "--top", "3")
    rep = json.loads(out)
    assert rc == 0 and rep["untouched_total"] == 30
    assert [u["category"] for u in rep["untouched"]] == ["cat-30", "cat-29", "cat-28"]
    rc, out, _ = main(fake_run([], asp))
    assert len(json.loads(out)["untouched"]) == 15


def test_archive_only_goal_maps_and_unknown_goal_is_unmapped():
    journal = [session(2, "2026-12-19", "g-030-01", "g-099-99"), session(1, "2026-12-18", "g-030-01")]
    arch = [{"id": "asp-030", "status": "completed", "goals": [goal("g-030-01", "infra")]}]
    rc, out, _ = main(fake_run(journal, world_arch=arch))
    rep = json.loads(out)
    assert {"category": "infra", "sessions_touched": 2} in rep["touched"]
    assert rep["unmapped_goal_ids"] == ["g-099-99"]
    assert rep["untouched"] == []  # an archived aspiration is not active


def test_id_reused_across_queues_under_two_categories_is_ambiguous():
    journal = [session(1, "2026-12-19", "g-001-01")]
    rc, out, _ = main(fake_run(journal, world_live=[asp("asp-001", goal("g-001-01", "domain"))],
                               agent_live=[asp("asp-001", goal("g-001-01", "reflection"))]))
    rep = json.loads(out)
    assert rep["ambiguous_goal_ids"] == [{"goal_id": "g-001-01", "categories": ["domain", "reflection"]}]
    assert rep["touched"] == []


def test_goal_id_inside_text_is_used():
    journal = [session(1, "2026-12-19", "g-010-01 fixed the invoice rounding")]
    rc, out, _ = main(fake_run(journal, WORLD))
    assert json.loads(out)["touched"] == [{"category": "billing", "sessions_touched": 1}]


def test_undated_hypothesis_is_unplaceable_and_archive_copy_wins():
    journal = [session(n, "2026-12-%02d" % (15 + n), "g-010-01") for n in (3, 2, 1)]
    live = hyp("h1", "billing", "CORRECTED", "2026-12-17T10:00:00")
    arch = hyp("h1", "billing", "CONFIRMED", "2026-12-17T10:00:00", stage="archived")
    rc, out, _ = main(fake_run(journal, WORLD, stages={
        "resolved": [live, hyp("u1", "billing", "CONFIRMED")], "archived": [arch]}))
    b = json.loads(out)["repeated"][0]
    assert b["inside"] == {"confirmed": 1, "total": 1, "pct": 100.0}
    assert b["unplaceable"] == 1 and b["improved"] is None


def test_reads_every_source_with_the_window_size():
    calls = []
    main(fake_run(JOURNAL, WORLD, calls=calls), "--sessions", "7")
    assert ("journal-read.sh", ["--recent", "7"]) in calls
    for key in css.ASPIRATION_READS:
        assert (key[1], [key[2]]) in calls
    assert sorted(a[1] for s, a in calls if s == "pipeline-read.sh") == sorted(css.pd.STAGES)


def test_empty_journal_is_a_report():
    rc, out, _ = main(fake_run([], WORLD))
    rep = json.loads(out)
    assert rc == 0 and rep["window"]["since"] is None and rep["repeated"] == []
    assert {u["category"] for u in rep["untouched"]} == {"billing", "search", "onboarding"}


def test_unreadable_source_exits_2_with_no_output():
    cases = [
        {("journal-read.sh", "--recent"): (1, "", "daemon down")},
        {("journal-read.sh", "--recent"): (0, "not json", "")},
        {("journal-read.sh", "--recent"): (0, "{}", "")},
        {("agent-aspirations-read.sh", "--archive"): (1, "", "agent_unset")},
        {("pipeline-read.sh", "archived"): (1, "", "boom")},
    ]
    for fail in cases:
        rc, out, err = main(fake_run(JOURNAL, WORLD, fail=fail))
        assert rc == 2 and out == "" and "cannot read" in err, fail
    rc, out, err = main(fake_run([{"session": 1, "goals_completed": []}], WORLD))
    assert rc == 2 and out == ""


def test_bad_arguments_exit_2():
    rc, out, _ = main(fake_run(JOURNAL, WORLD), "--sessions", "0")
    assert rc == 2 and out == ""


def test_wrapper_follows_repo_pattern():
    text = WRAPPER.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text
    assert 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"' in text
    assert 'cd "$PROJECT_ROOT"' in text
    assert 'source "$CORE_ROOT/scripts/_platform.sh"' in text
    assert text.rstrip().endswith('exec python3 "$CORE_ROOT/scripts/cross-session-scan.py" "$@"')


def test_boot_step_5c_calls_the_scan_and_drops_the_two_dead_items():
    text = BOOT.read_text(encoding="utf-8")
    step = re.search(r"## Step 5C: Cross-Session Reflection\n(.*?)\n## Step 6", text, re.S).group(1)
    assert "cross-session-scan.sh" in step
    assert "Cross-Session Insights" in step
    assert "overflow-queue.yaml" not in step and "triggered 3+" not in step
    assert "encoding-select" in step
