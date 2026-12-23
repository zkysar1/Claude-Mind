"""tree-series-cap-plan: /fresh-eyes-tree's standing cap step as one read.

plan() is pure and takes the chars-per-token ratio and cap, so most tests use
small numbers. main() runs on temp files with the real thresholds.
"""
import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

CMD_PY = SCRIPTS / "tree-series-cap-plan.py"
CMD_SH = SCRIPTS / "tree-series-cap-plan.sh"
SKILL = REPO / ".claude" / "skills" / "fresh-eyes-tree" / "SKILL.md"

spec = importlib.util.spec_from_file_location("tree_series_cap_plan", CMD_PY)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def node(n_entries, entry_chars=100, preamble="---\ntopic: x\n---\n# X\n\n"):
    entries = []
    for i in range(n_entries):
        head = "### entry %02d\n" % i
        entries.append(head + "y" * (entry_chars - len(head) - 1) + "\n")
    return preamble + "".join(entries)


def test_split_entries_round_trips():
    text = node(4)
    pre, entries = m.split_entries(text)
    assert pre + "".join(entries) == text and len(entries) == 4
    assert entries[0].startswith("### entry 00")


def test_under_the_high_mark_moves_nothing():
    text = node(5)                       # ~530 chars
    p = m.plan(text, cpt=1.0, cap=1000)  # 53%
    assert p["verdict"] == "under" and "move" not in p


def test_over_high_archives_oldest_until_under_low():
    text = node(8)                       # ~830 chars -> 83% of 1000
    p = m.plan(text, cpt=1.0, cap=1000, high=70, low=50, keep=3)
    assert p["verdict"] == "archive"
    assert [x["heading"] for x in p["move"]] == ["### entry 00", "### entry 01", "### entry 02",
                                               "### entry 03"]
    assert p["pct_after"] <= 50


def test_the_newest_entries_always_stay():
    text = node(8)
    p = m.plan(text, cpt=1.0, cap=1000, high=70, low=10, keep=3)
    assert p["verdict"] == "cannot-reach-low"
    assert len(p["move"]) == 5 and all("05" not in x["heading"] for x in p["move"])


def test_over_the_read_cap_routes_to_split():
    assert m.plan(node(12), cpt=1.0, cap=1000)["verdict"] == "split-overcap"


def test_tokens_use_the_ratio_not_bytes():
    text = node(8)
    assert m.plan(text, cpt=2.0, cap=1000)["verdict"] == "under"     # 41.5%
    assert m.plan(text, cpt=1.0, cap=1000)["verdict"] == "archive"   # 83%


def test_archive_name_is_a_dated_half():
    assert m.archive_name("s", date(2026, 3, 1)) == "s-archive-2026-H1"
    assert m.archive_name("s", date(2026, 12, 19)) == "s-archive-2026-H2"


def test_main_reads_real_thresholds_and_usage(tmp_path, capsys):
    f = tmp_path / "series.md"
    f.write_text(node(3), encoding="utf-8")
    assert m.main([str(f)]) == 0
    assert capsys.readouterr().out.startswith("VERDICT: under")
    assert m.main([str(f), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["verdict"] == "under" and data["archive_name"].startswith("series-archive-")
    assert m.main([str(tmp_path / "missing.md")]) == 2
    assert m.main([str(tmp_path)]) == 2
    assert m.main([str(f), "--low", "80", "--high", "70"]) == 2


def test_wrapper_runs_help():
    proc = subprocess.run([BASH, str(CMD_SH), "--help"], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and "--keep" in proc.stdout


def test_skill_cap_step_calls_the_planner():
    text = SKILL.read_text(encoding="utf-8")
    step = text[text.index("### Cap enforcement"):text.index("## Phase 6")]
    assert "bash core/scripts/tree-series-cap-plan.sh" in step
    assert "from tree import CHARS_PER_TOKEN" not in step
