"""journal-cluster: consolidate Step 0.65's journal split and grouping, by script.

Pins the entry split on `## HH:MM — title`, the goal-id pick (the trailing
`(g-NNN-NN)` first, never the `g-` inside a `msg-` id), grouping by goal-id
family, the token merge that crosses aspirations but does not snowball, the
under-4 linear fallback, the session window, the error JSON, and that Step 0.65
calls the script. The working-memory read is never reached: every CLI call
passes --since or the window is checked in-process.
"""

import datetime as dt
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("jc", SCRIPTS / "journal-cluster.py")
jc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jc)

DAY = dt.date(2026, 12, 19)


def entry(time, title, body=""):
    return f"## {time} — {title}\n{body}\n"


def test_split_and_goal_id_pick():
    text = ("\n" + entry("00:59", "Goal: OUTCOME 1: MET, see msg-20261130-044437-bravo-1807 (g-115-10181)")
            + entry("02:40", "Goal: report built", "Detail cites g-374-1 in passing.\nTrace (g-001-04)")
            + entry("05:45", "Execution Reflection: review of g-370-58 and g-115-2")
            + entry("09:17", "Micro-Hypothesis Batch", "no goal here"))
    es = jc.split_entries(text, DAY)
    assert [e["time"] for e in es] == ["00:59", "02:40", "05:45", "09:17"]
    assert [e["goal_id"] for e in es] == ["g-115-10181", "g-001-04", "g-370-58", None]
    assert [e["family"] for e in es] == ["g-115", "g-001", "g-370", None]


def test_family_grouping_and_no_snowball():
    text = "".join([
        entry("01:00", "Goal: sweep (g-115-1)", "vessel persona sweep armed monitor"),
        entry("02:00", "Goal: sweep again (g-115-2)", "vessel persona sweep armed monitor"),
        entry("03:00", "Goal: report (g-001-04)", "ledger coverage digest marker"),
        entry("04:00", "Goal: report again (g-001-05)", "ledger coverage digest marker"),
        entry("05:00", "fresh-eyes-decision", "persona sweep armed monitor vessel"),
        entry("06:00", "Maintenance", "tidy unrelated words entirely different"),
        entry("07:00", "Goal: grade (g-374-9)", "grading runway checkpoint letters"),
        entry("08:00", "Goal: grade more (g-374-8)", "grading runway checkpoint letters"),
        entry("09:00", "Goal: misc (g-200-1)", "alpha beta gamma delta"),
        entry("10:00", "Goal: misc2 (g-201-1)", "epsilon zeta theta iota"),
    ])
    cl = jc.cluster(jc.split_entries(text, DAY))
    by_time = {e["time"]: c["label"] for c in cl for e in c["entries"]}
    assert by_time["01:00"] == by_time["02:00"] == by_time["05:00"]   # family + token merge
    assert by_time["03:00"] == by_time["04:00"] != by_time["01:00"]
    assert by_time["07:00"] == by_time["08:00"]
    assert by_time["06:00"] not in (by_time["01:00"], by_time["03:00"], by_time["07:00"])
    assert len(cl) >= 5
    assert cl[0]["entries"][0]["time"] == "01:00"   # clusters in first-entry order


def test_under_four_entries_is_one_linear_cluster():
    es = jc.split_entries(entry("01:00", "a (g-1-1)") + entry("02:00", "b (g-2-1)"), DAY)
    cl = jc.cluster(es)
    assert len(cl) == 1 and cl[0]["label"] == "session" and len(cl[0]["entries"]) == 2


def _cli(*args):
    return subprocess.run([sys.executable, str(SCRIPTS / "journal-cluster.py"), *args],
                          capture_output=True, text=True, timeout=30)


def test_cli_window_and_output(tmp_path):
    f = tmp_path / "2026-12-19.md"
    f.write_text("".join(entry(f"{h:02d}:00", f"Goal: t{h} (g-115-{h})", "x") for h in range(1, 7)), encoding="utf-8")
    r = _cli("--date", "2026-12-19", "--since", "2026-12-19T03:00:00", "--journal", str(f))
    assert r.returncode == 0, r.stderr
    d = json.loads(r.stdout)
    assert d["since_source"] == "flag" and d["entries_in_day"] == 6 and d["entries"] == 4
    assert d["linear"] is False and d["cluster_count"] == 1
    assert [e["time"] for e in d["clusters"][0]["entries"]] == ["03:00", "04:00", "05:00", "06:00"]
    assert d["clusters"][0]["label"] == "asp-115"


def test_cli_unreadable_journal_exits_2(tmp_path):
    r = _cli("--date", "2026-12-19", "--since", "2026-12-19T00:00:00", "--journal", str(tmp_path / "none.md"))
    assert r.returncode == 2 and "error" in json.loads(r.stdout)


def test_step_065_calls_the_script():
    skill = (REPO / ".claude" / "skills" / "aspirations-consolidate" / "SKILL.md").read_text(encoding="utf-8")
    step = skill.split("0.65. Cluster-Then-Summarize", 1)[1].split("0.7. Operational Gotcha Sweep", 1)[0]
    assert "journal-cluster.sh" in step
    assert "clusters = group entries into topical clusters" not in step
    assert "wm-set.sh journal_cluster_summaries" in step
